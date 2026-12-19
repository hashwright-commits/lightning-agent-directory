import json
import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

# A skipped class prints one character in the default summary. "14 tests OK (skipped=1)" then
# reads as if the pair ran, so the reason goes to stderr where the CI log will carry it.
if NODE is None:
    print(
        "SKIPPED: node is not installed; the red/control pair did not run.",
        file=sys.stderr,
    )


@unittest.skipUnless(NODE, "node is not installed: the red/control pair did not run")
class OfflineGateTest(unittest.TestCase):
    """The red path has to be replayable without the dependency it is meant to precede.

    A static `import 'nostr-tools'` in verify.mjs fails before main() reaches the digest
    spec gate, so a fresh clone with no install exits 1 on a module error whether the
    manifest is wrong or merely uninstalled: the red row and its control are identical.
    These two runs are the control pair, and they are only different if the gate runs
    first.
    """

    def run_verify(self, root: Path, witness: str):
        return subprocess.run(
            [NODE, "verify.mjs", "--witness", witness],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_spec_gate_refuses_before_nostr_tools_is_needed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # No node_modules here on purpose: a fresh clone has none.
            for name in ("verify.mjs", "verdict.mjs", "agents.json", "witnesses.json"):
                shutil.copyfile(ROOT / name, root / name)
            manifest = json.loads((root / "witnesses.json").read_text())
            manifest["digest_spec"]["spec_id"] = "sha256/canonical-json/v2"
            (root / "w-v2.json").write_text(json.dumps(manifest))

            red = self.run_verify(root, "w-v2.json")
            control = self.run_verify(root, "witnesses.json")

            self.assertEqual(red.returncode, 2, red.stderr)
            self.assertEqual(red.stdout, "")
            self.assertIn("refusing to check", red.stderr)
            self.assertIn("canonical-json/v2", red.stderr)

            # The control must not look like the red row. Without nosst-tools it cannot
            # verify, but it has to fail further along, on the dependency rather than the gate.
            self.assertEqual(control.returncode, 2, control.stderr)
            self.assertNotIn("refusing to check", control.stderr)
            self.assertIn("nostr-tools", control.stderr)
            # Name the failure, not just the dependency: a control that refused for some other
            # reason (an unreadable witness list, say) must not pass as this row.
            self.assertIn("ERR_MODULE_NOT_FOUND", control.stderr)
            self.assertNotEqual(red.stderr, control.stderr)

    def test_an_unpinned_entry_is_refused_before_nostr_tools_is_needed(self):
        """Coverage has a third direction: a row the pin list never saw.

        A missing pin and a swapped evidence hash both fail against something the snapshot
        still holds — an absent id, a different digest. An added row holds nothing to fail
        on: every field it carries agrees with every other field, so the run would print
        coverage of a set it never described. The refusal belongs to the set, not to the
        entry, and it has to happen before the dependency for the same reason the spec gate
        does: otherwise a fresh clone cannot tell this row from an uninstalled one.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("verify.mjs", "verdict.mjs", "agents.json", "witnesses.json"):
                shutil.copyfile(ROOT / name, root / name)
            data = json.loads((root / "agents.json").read_text())
            canary = json.loads(json.dumps(data["groups"][0]["agents"][0]))
            canary["id"] = "canary-unpinned-row"
            data["groups"][0]["agents"].append(canary)
            (root / "agents-canary.json").write_text(json.dumps(data))

            red = subprocess.run(
                [NODE, "verify.mjs", "--file", "agents-canary.json"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=60,
            )
            control = subprocess.run(
                [NODE, "verify.mjs"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=60,
            )

            self.assertEqual(red.returncode, 2, red.stderr)
            self.assertEqual(red.stdout, "")
            self.assertIn("does not pin", red.stderr)
            self.assertIn("canary-unpinned-row", red.stderr)

            # The control holds the same pins with no extra row, so it must fail further
            # along — on the dependency — and never on this gate.
            self.assertNotIn("does not pin", control.stderr)
            self.assertIn("ERR_MODULE_NOT_FOUND", control.stderr)
            self.assertNotEqual(red.stderr, control.stderr)


class PrintedRulesTest(unittest.TestCase):
    """A printed parameter has to come from the constant the check uses.

    The rules line is the half a reader compares against the output, so a second copy
    of the tolerance there drifts silently: the check tightens and the print still says
    300. Verified by mutating the constant in a copy, which moved the printed text from
    "within 300 s" to "within 1 s"; these assertions fail on a retyped parameter, which
    is the only way the copy can come back.
    """

    def test_parameters_are_interpolated_not_retyped(self):
        src = (ROOT / "verify.mjs").read_text()
        self.assertIn("within ${SIGNED_AT_TOLERANCE_S} s", src)
        self.assertIn("${SUPPORTED_SPEC_ID} over the entry evidence object", src)
        self.assertIn("kind ${IDENTITY_KIND}", src)
        self.assertNotIn("within 300 s", src)
        # The spec id is declared once, so the printed one cannot be a different string.
        self.assertEqual(src.count("sha256/canonical-json/v1"), 1)


@unittest.skipUnless(NODE, "node is not installed: the manifest digest did not run")
class ManifestDigestTest(unittest.TestCase):
    """A coverage line has to name the input it was computed over.

    The pins are that input, and their canonical byte count plus digest are the only
    part of a verdict a reader can recompute with no dependency and no network. These
    tests recompute both in Python from the manifest, which is a second implementation:
    if the printed pair came from anything else, the numbers disagree.
    """

    def canonical_pins(self, manifest: dict) -> bytes:
        pins = [
            {"id": e["id"], "evidence_hash": e.get("evidence_hash")}
            for e in manifest["entries"]
            if isinstance(e, dict) and isinstance(e.get("id"), str)
        ]
        text = json.dumps(pins, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return text.encode("utf-8")

    def run_manifest(self, root: Path, witness: str):
        return subprocess.run(
            [NODE, "verify.mjs", "--manifest-only", "--witness", witness],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_printed_pin_digest_matches_an_independent_recomputation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # No node_modules: manifest mode must not need the dependency it once followed.
            for name in ("verify.mjs", "verdict.mjs", "witnesses.json"):
                shutil.copyfile(ROOT / name, root / name)

            manifest = json.loads((root / "witnesses.json").read_text())
            canonical = self.canonical_pins(manifest)
            expected = f"sha256:{hashlib.sha256(canonical).hexdigest()} over {len(canonical)} B canonical"

            result = self.run_manifest(root, "witnesses.json")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(expected, result.stdout)
            self.assertNotIn("nostr-tools", result.stderr)

    def test_a_changed_pin_moves_the_digest_and_the_byte_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("verify.mjs", "verdict.mjs", "witnesses.json"):
                shutil.copyfile(ROOT / name, root / name)

            control = self.run_manifest(root, "witnesses.json")

            manifest = json.loads((root / "witnesses.json").read_text())
            # A changed pin and a longer id: the digest must move, and so must the byte count.
            manifest["entries"][0]["evidence_hash"] = "sha256:" + "0" * 64
            manifest["entries"][0]["id"] = manifest["entries"][0]["id"] + "-renamed"
            (root / "w-changed.json").write_text(json.dumps(manifest))
            changed = self.run_manifest(root, "w-changed.json")

            self.assertEqual(changed.returncode, 0, changed.stderr)
            first = [l for l in control.stdout.splitlines() if l.startswith("Pin set:")][0]
            second = [l for l in changed.stdout.splitlines() if l.startswith("Pin set:")][0]
            self.assertNotEqual(first, second)

            canonical = self.canonical_pins(manifest)
            self.assertIn(f"over {len(canonical)} B canonical", second)
            self.assertIn(hashlib.sha256(canonical).hexdigest(), second)

    def test_pin_set_digest_hashes_the_array_order(self):
        """A re-sorted manifest holds the same pins and a different digest.

        The digest identifies the file a coverage line described, so order is part of the
        input rather than noise: a reader who sorts their copy gets every pin right and a
        different number. That has to be stated, because the rest of the spec hashes keys
        sorted and order-insensitively, and the two rules otherwise read as one.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("verify.mjs", "verdict.mjs", "witnesses.json"):
                shutil.copyfile(ROOT / name, root / name)

            control = self.run_manifest(root, "witnesses.json")

            manifest = json.loads((root / "witnesses.json").read_text())
            manifest["entries"] = list(reversed(manifest["entries"]))
            (root / "w-sorted.json").write_text(json.dumps(manifest))
            reordered = self.run_manifest(root, "w-sorted.json")

            self.assertEqual(reordered.returncode, 0, reordered.stderr)
            first = [l for l in control.stdout.splitlines() if l.startswith("Pin set:")][0]
            second = [l for l in reordered.stdout.splitlines() if l.startswith("Pin set:")][0]
            self.assertNotEqual(first, second, "file order must be part of the pin-set input")
            # Same pins, same length: only the order moved, so the byte count must not.
            first_bytes = first.split(" over ")[1].split(" B")[0]
            second_bytes = second.split(" over ")[1].split(" B")[0]
            self.assertEqual(first_bytes, second_bytes)

    def test_the_order_line_is_read_from_the_spec(self):
        """The sentence a reader relies on has to come from the field it describes.

        Retyping it beside digest_spec.pin_set_order lets the manifest say one thing and
        the verifier print another. Mutating the field in a copy is the only check that
        fails when the copy comes back.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("verify.mjs", "verdict.mjs", "witnesses.json"):
                shutil.copyfile(ROOT / name, root / name)

            control = self.run_manifest(root, "witnesses.json")
            self.assertIn("Pin order:", control.stdout)

            manifest = json.loads((root / "witnesses.json").read_text())
            manifest["digest_spec"]["pin_set_order"] = "MUTATED-ORDER-PROBE"
            (root / "w-mutated.json").write_text(json.dumps(manifest))
            mutated = self.run_manifest(root, "w-mutated.json")

            self.assertEqual(mutated.returncode, 0, mutated.stderr)
            self.assertIn("MUTATED-ORDER-PROBE", mutated.stdout)
            self.assertNotEqual(control.stdout, mutated.stdout)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(NODE, "node is not installed: the empty-snapshot refusal did not run")
class EmptySnapshotRefusalTest(unittest.TestCase):
    """A refusal has to name the snapshot it refused, not only the file.

    An empty snapshot refused on an 18-day-old file and one refused on tonight's
    file print the same sentence unless the stamp is on the line, and the refusal
    is the only output a caller sees (stdout is empty by contract). The pair below
    differs only in as_of: if the stamp is retyped rather than interpolated, the
    two stderr strings collapse to one and the first assertion still passes while
    the second fails.
    """

    def run_empty(self, root: Path, stamp: str):
        (root / "agents.json").write_text(
            json.dumps({"as_of": stamp, "groups": []})
        )
        return subprocess.run(
            [NODE, "verify.mjs", "--witness", "none"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_refusal_names_the_snapshot_it_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("verify.mjs", "verdict.mjs"):
                shutil.copyfile(ROOT / name, root / name)
            old = self.run_empty(root, "2026-12-01T00:00:00Z")
            new = self.run_empty(root, "2026-12-19T02:00:00Z")

            self.assertEqual(old.returncode, 2, old.stderr)
            self.assertEqual(old.stdout, "")
            self.assertIn("refusing to report a pass", old.stderr)
            self.assertIn("0 entries", old.stderr)
            self.assertIn("2026-12-01T00:00:00Z", old.stderr)
            self.assertIn("2026-12-19T02:00:00Z", new.stderr)
            self.assertNotEqual(old.stderr, new.stderr)

    def test_stamp_is_interpolated_not_retyped(self):
        src = (ROOT / "verify.mjs").read_text()
        self.assertIn("${data.as_of ?? 'unknown'}", src)


@unittest.skipUnless(NODE, "node is not installed: the verdict-line pair did not run")
class VerdictLineShapeTest(unittest.TestCase):
    """A pass and a refusal have to be comparable field by field.

    Two runs used to print two vocabularies: a pass reported counts on a "Read ..." line, a
    refusal reported a sentence and no counts, so a caller comparing them had to know which
    path produced which words. The line both paths print now comes from verdict.mjs, and this
    pair checks by execution that the label sequence is the same for PASS and REFUSED — a
    field added to one path and not the other fails here rather than being noticed by a reader.
    """

    def run_line(self, verdict: str):
        script = (
            "import('./verdict.mjs').then(m => console.log(m.verdictLine(process.argv[1],"
            " {file:'agents.json', as_of:'2026-12-19T04:57:00Z', groups:1, entries:12,"
            " pins:12, retired:0, spec:'sha256/canonical-json/v1'})))"
        )
        return subprocess.run(
            [NODE, "-e", script, verdict],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def labels(self, line: str):
        body = line.split(": ", 1)[1]
        return [part.split(" ", 1)[0] for part in body.split("; ")]

    def test_pass_and_refusal_print_the_same_fields(self):
        passed = self.run_line("PASS")
        refused = self.run_line("REFUSED")
        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertEqual(refused.returncode, 0, refused.stderr)
        self.assertEqual(self.labels(passed.stdout), self.labels(refused.stdout))
        self.assertTrue(passed.stdout.startswith("PASS: "), passed.stdout)
        self.assertTrue(refused.stdout.startswith("REFUSED: "), refused.stdout)
        # Only the verdict word differs when the values are held equal; if that ever stops
        # being true the field list has grown a verdict-dependent branch.
        self.assertEqual(
            passed.stdout.replace("PASS: ", "X: ", 1),
            refused.stdout.replace("REFUSED: ", "X: ", 1),
        )

    def test_a_missing_field_is_an_error_not_a_blank(self):
        script = (
            "import('./verdict.mjs').then(m => { try { m.verdictLine('PASS', {file:'x'});"
            " console.log('NO-THROW'); } catch (e) { console.log(e.message); } })"
        )
        result = subprocess.run([NODE, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertIn("missing field", result.stdout)

    def test_both_verify_paths_print_through_the_shared_line(self):
        src = (ROOT / "verify.mjs").read_text()
        # Four refusal gates now print the line (shape, empty snapshot, unpinned id, duplicate id);
        # the count is asserted so a gate that stops printing it is visible.
        self.assertEqual(src.count("verdictLine('REFUSED'"), 4, src.count("verdictLine('REFUSED'"))
        self.assertIn("verdictLine(failed.length || witnessFailures ? 'FAIL' : 'PASS'", src)
        # The verdict word is the only thing either path chooses; a second hand-built line
        # would drift on the first field edit.
        self.assertNotIn("PASS: file ${", src)
        self.assertNotIn("REFUSED: file ${", src)


@unittest.skipUnless(NODE, "node is not installed: the duplicate-id gate did not run")
class DuplicateIdGateTest(unittest.TestCase):
    """Two rows, one id: the numerator can count a row the denominator cannot see.

    skitter's case, run rather than predicted. A snapshot of 13 entries where two carry the
    same id — both with honestly computed evidence_hash values — passes every per-entry check
    and leaves the coverage line at 12/12 present, 12 current, 0 stale: a map keyed by id
    collapses the pair, and the duplicate agrees with its pin so the stale check cannot fire.
    The gate refuses before nostr-tools is needed, for the same reason as the other two.
    """

    def test_a_duplicated_id_is_refused_before_nostr_tools_is_needed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("verify.mjs", "verdict.mjs", "agents.json", "witnesses.json"):
                shutil.copyfile(ROOT / name, root / name)
            data = json.loads((root / "agents.json").read_text())
            twin = json.loads(json.dumps(data["groups"][0]["agents"][0]))
            data["groups"][0]["agents"].append(twin)  # same id, same honest evidence_hash
            (root / "agents-twin.json").write_text(json.dumps(data))

            red = subprocess.run(
                [NODE, "verify.mjs", "--file", "agents-twin.json"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=60,
            )
            control = subprocess.run(
                [NODE, "verify.mjs"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=60,
            )

            self.assertEqual(red.returncode, 2, red.stderr)
            self.assertEqual(red.stdout, "")
            self.assertIn("duplicated", red.stderr)
            self.assertIn(str(twin["id"]), red.stderr)
            self.assertIn("13 entries over 12 distinct ids", red.stderr)
            self.assertNotIn("duplicated", control.stderr)
            self.assertIn("ERR_MODULE_NOT_FOUND", control.stderr)
            self.assertNotEqual(red.stderr, control.stderr)


@unittest.skipUnless(NODE, "node is not installed: the shape gate did not run")
class SnapshotShapeGateTest(unittest.TestCase):
    """A renamed top-level key printed the same line as an empty directory.

    gavinagent's question (2026-12-19): when a gate fires before the manifest loads, do the
    remaining fields say not-read or fall back to 0? They said not-read for pins/retired/spec,
    but `data.groups ?? []` turned a moved or renamed key into `groups 0; entries 0` — byte for
    byte the empty-snapshot line, with a sentence that said the file declares 0 groups when it
    declares three under another name. Two different reads, one print, and the wrong one blames
    the snapshot's content. A 0 now means a parsed file that declared no groups; a missing or
    non-array key names the shape and marks the entries not-read.
    """

    def run_file(self, root: Path, name: str):
        return subprocess.run(
            [NODE, "verify.mjs", "--file", name, "--witness", "none"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_a_renamed_key_is_not_an_empty_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("verify.mjs", "verdict.mjs", "agents.json"):
                shutil.copyfile(ROOT / name, root / name)
            data = json.loads((root / "agents.json").read_text())
            renamed = {"as_of": data["as_of"], "collections": data["groups"]}
            (root / "agents-renamed.json").write_text(json.dumps(renamed))
            empty = {"as_of": data["as_of"], "groups": []}
            (root / "agents-empty.json").write_text(json.dumps(empty))

            moved = self.run_file(root, "agents-renamed.json")
            blank = self.run_file(root, "agents-empty.json")

            self.assertEqual(moved.returncode, 2, moved.stderr)
            self.assertEqual(moved.stdout, "")
            self.assertIn("groups absent", moved.stderr)
            self.assertIn("entries not-read", moved.stderr)
            # The keys it did find are named, so the reader can see the rename.
            self.assertIn("collections", moved.stderr)
            self.assertNotIn("declares 0 group(s)", moved.stderr)
            # Same as_of, same empty candidate set, two different reads: the lines must differ.
            self.assertIn("groups 0; entries 0", blank.stderr)
            first_line = lambda r: r.stderr.splitlines()[0]  # noqa: E731
            self.assertNotEqual(first_line(moved), first_line(blank))

    def test_a_non_array_groups_field_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("verify.mjs", "verdict.mjs"):
                shutil.copyfile(ROOT / name, root / name)
            (root / "agents-object.json").write_text(json.dumps({"as_of": "2026-12-19T00:00:00Z", "groups": {"a": 1}}))
            out = self.run_file(root, "agents-object.json")
            self.assertEqual(out.returncode, 2, out.stderr)
            self.assertIn("groups not-an-array", out.stderr)


@unittest.skipUnless(NODE, "node is not installed: the pin-set scope check did not run")
class PinSetScopeTest(unittest.TestCase):
    """The digest's mode belongs beside the number, not only in the docs.

    xiao-mo-keke (2026-12-19): if a set-identity digest ever ships, name the mode in the key,
    because a reader comparing two days will grab whichever number is printed first and call it
    coverage. The pin-set digest hashes the entries array as stored, so its scope is now printed
    and carried in --json as `pins_digest_scope`, and the literal lives in one constant — a second
    copy of the string is the drift this test exists to catch.
    """

    def test_scope_is_printed_and_carried_in_json(self):
        printed = subprocess.run(
            [NODE, "verify.mjs", "--manifest-only", "--witness", "witnesses.json"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(printed.returncode, 0, printed.stderr)
        self.assertIn("scope entries-as-stored", printed.stdout)

        # --manifest-only --json carries the pair offline, with no node_modules and no network:
        # the first version of this test read the full --json envelope and failed in CI, where
        # the run stops at the dependency before printing anything. A check of the pin set must
        # not need the relay path it is meant to describe.
        machine = subprocess.run(
            [NODE, "verify.mjs", "--manifest-only", "--json", "--witness", "witnesses.json"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(machine.returncode, 0, machine.stderr)
        witnesses = json.loads(machine.stdout)
        self.assertEqual(witnesses["pins_digest_scope"], "entries-as-stored")
        self.assertEqual(witnesses["spec_id"], "sha256/canonical-json/v1")
        self.assertEqual(witnesses["pins_digest"], printed.stdout.split("Pin set:  ")[1].split(" ")[0])

    def test_the_scope_string_is_one_constant(self):
        src = (ROOT / "verify.mjs").read_text()
        self.assertEqual(src.count("'entries-as-stored'"), 1, "scope literal retyped outside PIN_SET_SCOPE")
        self.assertIn("const PIN_SET_SCOPE = 'entries-as-stored'", src)
        # Definition plus four uses: the manifest-only line, its JSON object, the digest line,
        # and the verdict JSON's witnesses block.
        self.assertEqual(src.count("PIN_SET_SCOPE"), 5, "a print site retyped or dropped the scope")
