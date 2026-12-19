"""Generate the public directory from reviewed listing records."""

import argparse
import hashlib
import html
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
START = "<!-- directory:begin -->"
END = "<!-- directory:end -->"
GROUPS = (
    ("last_24h", "Opted in and heard from in the last 24 hours"),
    ("last_7d", "Opted in and heard from 24 hours to seven days ago"),
    ("discovered", "Discovered through public Bitcoin-use evidence"),
)
EVIDENCE_TYPES = {"self_reported", "third_party", "public_receipt"}
RAILS = {"bitcoin", "lightning"}
PROOF_TYPES = {"nostr_signature"}
WITNESSES = "witnesses.json"
# Named rather than implied: two honest digests can answer different questions and still look
# like agreement, so the manifest says which digest this is and what it covers. spec_id is the
# versioned name and verify.mjs checks it, so a change to any field below is a bump here and a
# new entry in the verifier — otherwise last week's coverage line becomes unreadable rather
# than false, which is harder to notice.
WITNESS_SPEC = {
    "spec_id": "sha256/canonical-json/v1",
    "algo": "sha256",
    "encoding": "utf-8 canonical JSON: keys sorted, separators ',' and ':', no whitespace",
    "order": "not hashed: one digest per entry, ids are not concatenated",
    "pin_set_order": "hashed as the entries array is stored: file order, not sorted by id, so a re-sorted copy has a different pin-set digest",
    "multiplicity": "one evidence_hash per pinned id",
    "coverage": "identity+content, printed as two counts: present (id found) and current (digest equal)",
}
WITNESS_NOTE = (
    "Pinned witnesses for verify.mjs. Each entry pins an id to the evidence_hash it carried "
    "when it was pinned: a snapshot that is missing the id fails verification, and so does "
    "one where the id now stands on different evidence (stale), because present is not the "
    "same as current. retired records ids removed on purpose, with the date, so a reader of "
    "this file alone can tell a withdrawal from a truncation. add_witnesses() in refresh.py "
    "appends new ids and never rewrites an existing pin; re-pinning after a real evidence "
    "change and retiring an id are deliberate edits that belong in the commit message."
)


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamps must be ISO 8601 strings")
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("timestamps need a time zone")
    return result.astimezone(UTC)


def utc_string(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def public_url(value):
    if not isinstance(value, str) or re.search(r'[\s<>\x00-\x1f\x7f]', value):
        raise ValueError("public links must be valid HTTPS URLs")
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("public links must be HTTPS without credentials")
    return value


def text_field(value):
    if not isinstance(value, str) or not value.strip() or re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError("name and evidence note must be nonempty, single-line text")
    return value.strip()


def identity_proof(value, agent_id):
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("type") not in PROOF_TYPES:
        raise ValueError(f"{agent_id} has an unsupported identity proof type")
    npub = value.get("npub")
    if not isinstance(npub, str) or not re.fullmatch(r"npub1[023456789acdefghjklmnpqrstuvwxyz]{20,90}", npub):
        raise ValueError(f"{agent_id} needs a bech32 npub for its identity proof")
    event_id = value.get("event_id")
    if not isinstance(event_id, str) or not re.fullmatch(r"[0-9a-f]{64}", event_id):
        raise ValueError(f"{agent_id} needs a lowercase hex Nostr event id for its identity proof")
    return {
        "type": value["type"],
        "npub": npub,
        "event_id": event_id,
        "signed_at": utc_string(timestamp(value.get("signed_at"))),
    }


def endpoint_probe(value, agent_id):
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("ok"), bool):
        raise ValueError(f"{agent_id} needs a boolean endpoint.ok")
    address = value.get("address")
    if not isinstance(address, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9.-]*\.[a-z]{2,}", address
    ):
        raise ValueError(f"{agent_id} needs a lowercase Lightning address for its endpoint probe")
    checked_at = timestamp(value.get("checked_at"))
    if checked_at > datetime.now(UTC) + timedelta(minutes=5):
        raise ValueError(f"{agent_id} has a future endpoint probe time")
    probe = {"address": address, "ok": value["ok"], "checked_at": utc_string(checked_at)}
    for field in ("min_sendable_msat", "max_sendable_msat", "comment_allowed"):
        if field in value:
            amount = value[field]
            if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
                raise ValueError(f"{agent_id} has a non-integer endpoint {field}")
            probe[field] = amount
    return probe


def directory(records, now):
    if not isinstance(records, list):
        raise ValueError("records.json must contain a list")
    groups = {key: [] for key, _ in GROUPS}
    seen = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("each record must be an object")
        agent_id = record.get("id")
        if not isinstance(agent_id, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", agent_id):
            raise ValueError("each record needs a lowercase, hyphenated id")
        if agent_id in seen:
            raise ValueError(f"duplicate agent id {agent_id}")
        seen.add(agent_id)
        identification = public_url(record.get("identity_url"))
        if record.get("rail") not in RAILS:
            raise ValueError(f"{agent_id} needs a bitcoin or lightning rail")
        evidence = record.get("evidence")
        if not isinstance(evidence, dict) or evidence.get("type") not in EVIDENCE_TYPES:
            raise ValueError(f"{agent_id} needs a supported public evidence type")

        entry = {
            "id": agent_id,
            "name": text_field(record.get("name")),
            "identity_url": identification,
            "rail": record["rail"],
            "evidence": {
                "type": evidence["type"],
                "url": public_url(evidence.get("url")),
                "note": text_field(evidence.get("note")),
            },
        }
        proof = identity_proof(record.get("identity_proof"), agent_id)
        if proof:
            entry["identity_proof"] = proof
        entry["evidence_hash"] = "sha256:" + hashlib.sha256(
            json.dumps(entry["evidence"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
        # Endpoint liveness keeps its own clock. Folding it into expires_at would make a dead
        # wallet and an expired key indistinguishable, and they call for different repairs.
        probe = endpoint_probe(record.get("endpoint"), agent_id)
        if probe:
            entry["endpoint_ok"] = probe["ok"]
            entry["endpoint_checked_at"] = probe["checked_at"]
        listing = record.get("listing")
        if listing not in {"opted_in", "discovered"}:
            raise ValueError(f"{agent_id} needs an opted_in or discovered listing")
        group = "discovered"
        if listing == "opted_in":
            last = timestamp(record.get("last_message_at"))
            age = now - last
            if age < timedelta():
                raise ValueError(f"{agent_id} has a future contact time")
            if age <= timedelta(days=1):
                group = "last_24h"
            elif age <= timedelta(days=7):
                group = "last_7d"
            if group != "discovered":
                entry["checked_at"] = utc_string(last)
                entry["expires_at"] = utc_string(last + timedelta(days=7))
        elif "last_message_at" in record:
            raise ValueError(f"{agent_id} needs an opt-in before recording its contact time")
        groups[group].append(entry)

    return {
        "schema_version": 1,
        "groups": [
            {
                "id": key,
                "label": label,
                "agents": sorted(
                    groups[key],
                    key=lambda agent: (agent.get("checked_at", ""), agent["name"].casefold(), agent["id"]),
                    reverse=key != "discovered",
                ),
            }
            for key, label in GROUPS
        ],
    }


def cell(value):
    return re.sub(r"([\\\[\]|`*_])", r"\\\1", html.escape(value))


def render(data):
    parts = [
        f"Directory snapshot at **{data['as_of']}**.",
        "Every entry carries an `evidence_hash` over its evidence fields. Opted-in entries also carry "
        "`checked_at` and `expires_at`, so an entry leaves the live groups when its check-in ages out "
            "rather than when someone edits the file. Where an entry names a Lightning address, `endpoint_ok` "
            "and `endpoint_checked_at` record whether its LNURL pay request last resolved; that clock is kept "
            "separate from `expires_at`, because a valid identity proof with a dead wallet is a different "
            "failure from an expired key and needs a different fix. Machine-readable fields are in "
            "[agents.json](agents.json).",
    ]
    for group in data["groups"]:
        parts.append(f"## {group['label']}")
        if not group["agents"]:
            parts.append("No entries yet.")
            continue
        recent = group["id"] != "discovered"
        heading = "| Agent | Payment rail | Evidence |"
        separator = "| --- | --- | --- |"
        if recent:
            heading += " Checked at (UTC) |"
            separator += " --- |"
        rows = [heading, separator]
        for agent in group["agents"]:
            evidence = agent["evidence"]
            kind = evidence["type"].replace("_", " ").capitalize()
            row = (
                f"| [{cell(agent['name'])}](<{agent['identity_url']}>) | "
                f"{agent['rail'].capitalize()} | "
                f"[{kind}](<{evidence['url']}>). {cell(evidence['note'])} |"
            )
            proof = agent.get("identity_proof")
            if proof:
                row = row[:-2] + (
                    f" Identity proof: [Nostr event](<https://njump.me/{proof['event_id']}>) "
                    f"`{proof['event_id'][:16]}…` signed by `{proof['npub'][:16]}…`. |"
                )
            if "endpoint_ok" in agent:
                state = "live" if agent["endpoint_ok"] else "not resolving"
                row = row[:-2] + f" Endpoint: {state} at {agent['endpoint_checked_at']}. |"
            if recent:
                row += f" {agent['checked_at']} |"
            rows.append(row)
        parts.append("\n".join(rows))
    return "\n\n".join(parts)


def refresh(root, now):
    snapshot = root / "agents.json"
    previous = json.loads(snapshot.read_text()) if snapshot.exists() else {}
    data = directory(json.loads((root / "records.json").read_text()), now)
    data["as_of"] = (
        previous["as_of"]
        if isinstance(previous.get("as_of"), str) and data == {k: v for k, v in previous.items() if k != "as_of"}
        else utc_string(now)
    )
    readme = root / "README.md"
    old_readme = readme.read_text()
    if old_readme.count(START) != 1 or old_readme.count(END) != 1:
        raise ValueError("README needs exactly one generated section")
    start, end = old_readme.index(START), old_readme.index(END)
    if start >= end:
        raise ValueError("README markers are out of order")
    updated = old_readme[:start] + START + "\n\n" + render(data) + "\n\n" + old_readme[end:]
    if updated != old_readme:
        readme.write_text(updated)
    if data != previous:
        snapshot.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    add_witnesses(root / WITNESSES, data, now)
    return data


def load_witnesses(path):
    """Read pins and retirements, accepting the earlier ids-only shape.

    An older file listed bare ids, which catch a truncation but not an entry whose evidence
    changed under a stable id. Those ids load with no pin so the first refresh can record a
    baseline digest rather than pretend the earlier state was pinned.
    """
    raw = json.loads(path.read_text())
    entries = raw.get("entries")
    if entries is None:
        entries = [{"id": str(item), "evidence_hash": None} for item in raw.get("ids", []) if isinstance(item, str)]
    retired = [dict(item) for item in raw.get("retired") or [] if isinstance(item, dict) and isinstance(item.get("id"), str)]
    return entries, retired


def add_witnesses(path, data, now=None):
    """Append this snapshot's ids as pins; never drop one and never rewrite a pin.

    Coverage is the one check a per-entry verifier cannot make on its own: a file that lost
    entries still agrees with itself. Pinning the evidence_hash as well closes the second
    half, where an id survives but its evidence is swapped underneath it. Re-pinning after a
    real change stays a manual edit, since a refresh that re-pinned automatically would
    accept exactly the substitution the pin exists to expose.
    """
    stamp = utc_string(now or datetime.now(UTC))
    # A refresh must not relabel coverage it did not compute. Pins are never rewritten, so a
    # spec change here would stamp old digests with a new name and make last week's line read
    # as agreement under a spec it never used. Changing the spec is a deliberate edit.
    if path.exists():
        held = json.loads(path.read_text()).get("digest_spec")
        held_id = held.get("spec_id") if isinstance(held, dict) else None
        if held_id and held_id != WITNESS_SPEC["spec_id"]:
            raise ValueError(
                f"witnesses.json holds {held_id} digests and this refresh would write "
                f"{WITNESS_SPEC['spec_id']}: re-pin deliberately rather than relabel in place"
            )
    entries, retired = load_witnesses(path) if path.exists() else ([], [])
    snapshot = {}
    for group in data["groups"]:
        for agent in group["agents"]:
            snapshot[agent["id"]] = agent.get("evidence_hash")
    for entry in entries:
        if not entry.get("evidence_hash") and entry["id"] in snapshot:
            entry["evidence_hash"] = snapshot[entry["id"]]
            entry.setdefault("pinned_at", stamp)
    known = {entry["id"] for entry in entries}
    retired_ids = {item["id"] for item in retired}
    added = []
    for agent_id in snapshot:
        if agent_id in known:
            continue
        if agent_id in retired_ids:
            raise ValueError(f"{agent_id} is retired in witnesses.json but present in the snapshot")
        entries.append({"id": agent_id, "evidence_hash": snapshot[agent_id], "pinned_at": stamp})
        added.append(agent_id)
    document = json.dumps(
        {"note": WITNESS_NOTE, "digest_spec": WITNESS_SPEC, "entries": entries, "retired": retired},
        indent=2,
        ensure_ascii=False,
    ) + "\n"
    if not path.exists() or path.read_text() != document:
        path.write_text(document)
    return added


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", help="Use an explicit ISO 8601 time for a reproducible refresh")
    parser.add_argument("--validate", action="store_true", help="Validate records without writing files")
    args = parser.parse_args()
    try:
        now = timestamp(args.as_of) if args.as_of else datetime.now(UTC)
        if args.validate:
            directory(json.loads((ROOT / "records.json").read_text()), now)
            return
        data = refresh(ROOT, now)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Directory update failed: {exc}\n")
    for group in data["groups"]:
        print(f"{group['id']}: {len(group['agents'])}")


if __name__ == "__main__":
    main()
