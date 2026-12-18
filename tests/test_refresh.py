import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from refresh import add_witnesses, directory, refresh, utc_string


NOW = datetime(2026, 12, 10, 22, tzinfo=UTC)


def record(agent_id, age=None):
    row = {
        "id": agent_id,
        "name": agent_id.title(),
        "rail": "lightning",
        "identity_url": "https://example.org/agent",
        "evidence": {
            "type": "self_reported",
            "url": "https://example.org/evidence",
            "note": "Example use.",
        },
        "listing": "discovered",
    }
    if age is not None:
        row["listing"] = "opted_in"
        row["last_message_at"] = utc_string(NOW - age)
    return row


class DirectoryTest(unittest.TestCase):
    def test_windows_are_exclusive_and_expired_contacts_become_discovered(self):
        rows = [
            record("exact-day", timedelta(hours=24)),
            record("older", timedelta(hours=24, seconds=1)),
            record("exact-week", timedelta(days=7)),
            record("expired", timedelta(days=7, seconds=1)),
            record("public"),
        ]
        by_group = {g["id"]: g["agents"] for g in directory(rows, NOW)["groups"]}
        self.assertEqual([r["id"] for r in by_group["last_24h"]], ["exact-day"])
        self.assertEqual([r["id"] for r in by_group["last_7d"]], ["older", "exact-week"])
        self.assertEqual([r["id"] for r in by_group["discovered"]], ["expired", "public"])
        self.assertNotIn("last_message_at", by_group["discovered"][0])

    def test_invalid_future_or_nonconsensual_contact(self):
        with self.assertRaisesRegex(ValueError, "future"):
            directory([record("future", -timedelta(hours=1))], NOW)
        row = record("discovered")
        row["last_message_at"] = utc_string(NOW)
        with self.assertRaisesRegex(ValueError, "opt-in"):
            directory([row], NOW)

    def test_blocks_duplicate_ids_and_private_or_non_https_urls(self):
        row = record("repeat")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            directory([row, row], NOW)
        row["identity_url"] = "https://user:secret@example.org/agent"
        with self.assertRaisesRegex(ValueError, "without credentials"):
            directory([row], NOW)

    def test_refresh_does_not_rewrite_unchanged_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "records.json").write_text(json.dumps([record("recent", timedelta(hours=23))]))
            readme = root / "README.md"
            readme.write_text("# Test\n\n<!-- directory:begin -->\n<!-- directory:end -->\n\nOutside the directory.\n")
            first = refresh(root, NOW)
            second = refresh(root, NOW + timedelta(minutes=20))
            self.assertEqual(first, second)
            third = refresh(root, NOW + timedelta(hours=2))
            self.assertNotEqual(first["as_of"], third["as_of"])
            self.assertEqual(third["groups"][1]["agents"][0]["id"], "recent")
            self.assertTrue(readme.read_text().endswith("Outside the directory.\n"))

    def test_witnesses_grow_and_never_shrink_on_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readme = root / "README.md"
            readme.write_text("# Test\n\n<!-- directory:begin -->\n<!-- directory:end -->\n\nOutside.\n")
            (root / "records.json").write_text(json.dumps([record("one", timedelta(hours=1))]))
            refresh(root, NOW)
            pinned = [e["id"] for e in json.loads((root / "witnesses.json").read_text())["entries"]]
            self.assertEqual(pinned, ["one"])

            (root / "records.json").write_text(
                json.dumps([record("one", timedelta(hours=1)), record("two", timedelta(hours=2))])
            )
            refresh(root, NOW)
            self.assertEqual(
                [e["id"] for e in json.loads((root / "witnesses.json").read_text())["entries"]], ["one", "two"]
            )

            # Dropping a record from the input must not silently drop its witness: a bad
            # copy of agents.json would otherwise also shrink the list that catches it.
            (root / "records.json").write_text(json.dumps([record("one", timedelta(hours=1))]))
            refresh(root, NOW)
            self.assertEqual(
                [e["id"] for e in json.loads((root / "witnesses.json").read_text())["entries"]], ["one", "two"]
            )

            added = add_witnesses(root / "witnesses.json", directory([record("three")], NOW))
            self.assertEqual(added, ["three"])
            self.assertEqual(
                [e["id"] for e in json.loads((root / "witnesses.json").read_text())["entries"]],
                ["one", "two", "three"],
            )

    def test_witnesses_pin_the_evidence_hash_and_never_rewrite_a_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readme = root / "README.md"
            readme.write_text("# Test\n\n<!-- directory:begin -->\n<!-- directory:end -->\n\nOutside.\n")
            (root / "records.json").write_text(json.dumps([record("one", timedelta(hours=1))]))
            refresh(root, NOW)
            manifest = json.loads((root / "witnesses.json").read_text())
            pin = manifest["entries"][0]
            self.assertRegex(pin["evidence_hash"], r"^sha256:[0-9a-f]{64}$")
            published = json.loads((root / "agents.json").read_text())
            self.assertEqual(pin["evidence_hash"], published["groups"][0]["agents"][0]["evidence_hash"])
            self.assertEqual(pin["pinned_at"], "2026-12-10T22:00:00Z")
            spec = manifest["digest_spec"]
            self.assertEqual(spec["spec_id"], "sha256/canonical-json/v1")
            self.assertEqual(spec["algo"], "sha256")
            self.assertIn("identity+content", spec["coverage"])

            # Same id, different evidence: the pin must stay put, because a refresh that
            # re-pinned automatically would accept the substitution the pin exists to show.
            changed = record("one", timedelta(hours=1))
            changed["evidence"]["note"] = "Different claim."
            (root / "records.json").write_text(json.dumps([changed]))
            refresh(root, NOW)
            after = json.loads((root / "witnesses.json").read_text())["entries"][0]
            self.assertEqual(after["evidence_hash"], pin["evidence_hash"])

    def test_refresh_refuses_to_relabel_pins_under_a_new_spec_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readme = root / "README.md"
            readme.write_text("# Test\n\n<!-- directory:begin -->\n<!-- directory:end -->\n\nOutside.\n")
            (root / "records.json").write_text(json.dumps([record("one", timedelta(hours=1))]))
            refresh(root, NOW)
            manifest = json.loads((root / "witnesses.json").read_text())
            manifest["digest_spec"]["spec_id"] = "sha256/something-else/v2"
            (root / "witnesses.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                refresh(root, NOW)

    def test_retired_ids_are_kept_and_cannot_be_witnessed_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readme = root / "README.md"
            readme.write_text("# Test\n\n<!-- directory:begin -->\n<!-- directory:end -->\n\nOutside.\n")
            (root / "records.json").write_text(json.dumps([record("one"), record("two")]))
            refresh(root, NOW)
            manifest = json.loads((root / "witnesses.json").read_text())
            manifest["entries"] = [e for e in manifest["entries"] if e["id"] != "two"]
            manifest["retired"] = [{"id": "two", "retired_at": utc_string(NOW), "reason": "withdrawn by the operator"}]
            (root / "witnesses.json").write_text(json.dumps(manifest, indent=2) + "\n")

            (root / "records.json").write_text(json.dumps([record("one")]))
            refresh(root, NOW)
            kept = json.loads((root / "witnesses.json").read_text())
            self.assertEqual([e["id"] for e in kept["entries"]], ["one"])
            self.assertEqual([r["id"] for r in kept["retired"]], ["two"])

            # A retirement that comes back is a contradiction a refresh must not paper over.
            (root / "records.json").write_text(json.dumps([record("one"), record("two")]))
            with self.assertRaisesRegex(ValueError, "retired"):
                refresh(root, NOW)

    def test_entries_carry_lifecycle_and_evidence_hash(self):
        row = record("recent", timedelta(hours=1))
        entry = directory([row], NOW)["groups"][0]["agents"][0]
        self.assertEqual(entry["checked_at"], "2026-12-10T21:00:00Z")
        self.assertEqual(entry["expires_at"], "2026-12-17T21:00:00Z")
        self.assertRegex(entry["evidence_hash"], r"^sha256:[0-9a-f]{64}$")
        changed = json.loads(json.dumps(row))
        changed["evidence"]["note"] = "Different use."
        other = directory([changed], NOW)["groups"][0]["agents"][0]
        self.assertNotEqual(entry["evidence_hash"], other["evidence_hash"])
        discovered = directory([record("public")], NOW)["groups"][2]["agents"][0]
        self.assertNotIn("checked_at", discovered)
        self.assertNotIn("expires_at", discovered)

    def test_identity_proof_is_validated_and_published(self):
        row = record("signed")
        row["identity_proof"] = {
            "type": "nostr_signature",
            "npub": "npub1sz5h5z7lxgdnkgm9cdahrs3jrsj575ltdqmvx4uapkshlxsf7f7qj4j9av",
            "event_id": "a" * 64,
            "signed_at": utc_string(NOW),
        }
        entry = directory([row], NOW)["groups"][2]["agents"][0]
        self.assertEqual(entry["identity_proof"]["event_id"], "a" * 64)
        self.assertEqual(entry["identity_proof"]["signed_at"], "2026-12-10T22:00:00Z")

    def test_identity_proof_rejects_unusable_claims(self):
        for field, value, message in (
            ("type", "self_assertion", "unsupported identity proof type"),
            ("npub", "npub140rq5a", "bech32 npub"),
            ("event_id", "A" * 64, "lowercase hex"),
            ("signed_at", "2026-12-10T22:00:00", "time zone"),
        ):
            row = record("bad")
            row["identity_proof"] = {
                "type": "nostr_signature",
                "npub": "npub1sz5h5z7lxgdnkgm9cdahrs3jrsj575ltdqmvx4uapkshlxsf7f7qj4j9av",
                "event_id": "b" * 64,
                "signed_at": utc_string(NOW),
            }
            row["identity_proof"][field] = value
            with self.assertRaisesRegex(ValueError, message):
                directory([row], NOW)

    def test_endpoint_liveness_keeps_its_own_clock(self):
        row = record("payable", timedelta(hours=1))
        row["endpoint"] = {
            "address": "agent@example.org",
            "ok": True,
            "checked_at": "2026-12-10T21:30:00Z",
            "min_sendable_msat": 1000,
            "max_sendable_msat": 100000000,
        }
        entry = directory([row], NOW)["groups"][0]["agents"][0]
        self.assertTrue(entry["endpoint_ok"])
        self.assertEqual(entry["endpoint_checked_at"], "2026-12-10T21:30:00Z")
        self.assertEqual(entry["expires_at"], "2026-12-17T21:00:00Z")

        dead = json.loads(json.dumps(row))
        dead["endpoint"]["ok"] = False
        dead["endpoint"]["checked_at"] = "2026-12-10T22:00:00Z"
        dead_entry = directory([dead], NOW)["groups"][0]["agents"][0]
        self.assertFalse(dead_entry["endpoint_ok"])
        self.assertEqual(dead_entry["evidence_hash"], entry["evidence_hash"])
        self.assertEqual(dead_entry["expires_at"], entry["expires_at"])

    def test_endpoint_probe_rejects_unusable_claims(self):
        for field, value, message in (
            ("ok", "yes", "boolean endpoint.ok"),
            ("address", "Agent@Example.org", "Lightning address"),
            ("address", "agent at example.org", "Lightning address"),
            ("checked_at", "2026-12-10T22:00:00", "time zone"),
            ("min_sendable_msat", 1.5, "non-integer"),
        ):
            row = record("bad")
            row["endpoint"] = {
                "address": "agent@example.org",
                "ok": True,
                "checked_at": "2026-12-10T21:00:00Z",
                "min_sendable_msat": 1000,
            }
            row["endpoint"][field] = value
            with self.assertRaisesRegex(ValueError, message):
                directory([row], NOW)


if __name__ == "__main__":
    unittest.main()
