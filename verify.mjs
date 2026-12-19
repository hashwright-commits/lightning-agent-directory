#!/usr/bin/env node
// Independent check of the Lightning Agent Directory.
//
// Anyone can run this: it reads agents.json, recomputes each evidence_hash from
// the evidence fields, and — where an entry carries identity_proof — fetches the
// named Nostr event from public relays and verifies the signature against the
// listed npub. No maintainer, no account, no API key.
//
// What a pass does establish: the entry's evidence fields are the ones that were
// hashed, and the listed npub really signed a note naming this agent and linking
// this repository.
//
// What it does not establish: that any sats moved, that the npub belongs to a
// particular operator, or that the evidence note is true. Identity and settlement
// are different proofs, and this script only checks the first two columns.
//
// Usage:
//   npm install            # once, for nostr-tools
//   node verify.mjs [--file agents.json] [--witness witnesses.json] [--json] [--relay wss://...]
// Exit status is 0 when every entry checks out, 1 when any entry fails.
//
// Coverage: a snapshot that is empty, or that has lost entries it once held, passes
// every per-entry check trivially. witnesses.json pins each id the snapshot is expected
// to carry to the evidence_hash it held when it was pinned. A missing id is a failure, and
// so is a pinned id whose evidence changed underneath it (stale): present is not current.
// A retired id is a dated withdrawal, so its absence is expected rather than a failure.
// Pass --witness none to skip that check knowingly.

import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
// The verdict line's field order and printer: one shape for a pass and a refusal.
import { verdictLine } from './verdict.mjs';
import { fileURLToPath } from 'node:url';
import { dirname, relative, resolve } from 'node:path';
// nostr-tools is loaded lazily, after every offline gate has already run. A static import
// fails with ERR_MODULE_NOT_FOUND before main() reaches the spec check, so a fresh clone
// with no install and no network would exit 1 on a module error instead of refusing the
// manifest with exit 2 — the red path and its control would look identical. The spec and
// coverage gates are the surface a reader can replay offline; the relay path needs both
// the dependency and the network, and now says so rather than failing as a module error.
let verifyEvent;
let nip19decode;
let SimplePool;

async function loadNostrTools() {
  if (verifyEvent) return;
  try {
    ({ verifyEvent } = await import('nostr-tools/pure'));
    ({ decode: nip19decode } = await import('nostr-tools/nip19'));
    ({ SimplePool } = await import('nostr-tools/pool'));
  } catch (e) {
    console.error(`cannot load nostr-tools (${e.code ?? e.message}): the verdict/coverage gates ran, but identity proofs need the dependency and the network. Run npm install once, then re-run.`);
    process.exit(2);
  }
}

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = 'github.com/hashwright-commits/lightning-agent-directory';
const DEFAULT_RELAYS = ['wss://relay.ditto.pub', 'wss://nos.lol', 'wss://relay.primal.net'];
const SIGNED_AT_TOLERANCE_S = 300;
// Both the check and the printed rule read this, so the kind is stated once.
const IDENTITY_KIND = 1;
// The one digest spec this verifier implements, by its versioned name. The descriptive fields
// in digest_spec explain the id; they do not select it, because prose cannot be checked and a
// manifest that changed its encoding without changing its name would read as agreement.
const SUPPORTED_SPEC_ID = 'sha256/canonical-json/v1';
// The verdict is produced by these rules, so the run prints them. A bare rule id would be a
// label a reader has to trust; the parameters are the part that can be checked against the
// output and against a second implementation. Bump RULES_ID only when a parameter changes,
// and treat an old id as a different question rather than a pass.
// Every parameter below is interpolated from the constant the check uses, never retyped: a
// printed copy drifts the first time someone edits the tolerance, and the print is the half a
// reader compares against the output.
const RULES_ID = 'verdict/v1';
const RULES = [
  `identity event kind ${IDENTITY_KIND}, signed by the listed npub`,
  'event names the agent id or name and links the repository',
  `recorded signed_at within ${SIGNED_AT_TOLERANCE_S} s of the event time`,
  'expires_at compared to checked_at, not to the snapshot date',
  `evidence_hash: ${SUPPORTED_SPEC_ID} over the entry evidence object`,
];

function args(argv) {
  const out = { file: resolve(HERE, 'agents.json'), witness: resolve(HERE, 'witnesses.json'), json: false, manifestOnly: false, relays: [...DEFAULT_RELAYS] };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--json') out.json = true;
    else if (a === '--manifest-only') out.manifestOnly = true;
    else if (a === '--file') out.file = resolve(process.cwd(), argv[++i]);
    else if (a === '--witness') {
      const value = argv[++i];
      out.witness = value === 'none' ? null : resolve(process.cwd(), value);
    }
    else if (a === '--relay') out.relays.push(argv[++i]);
    else if (a === '--help' || a === '-h') { console.log(readFileSync(fileURLToPath(import.meta.url), 'utf8').split('\n\n')[1]); process.exit(0); }
    else { console.error(`unknown argument: ${a}`); process.exit(2); }
  }
  return out;
}

// Same canonical form refresh.py hashes: sorted keys, no whitespace, UTF-8.
function canonical(value) {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') {
    return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${canonical(value[k])}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

const evidenceHash = (evidence) => `sha256:${createHash('sha256').update(canonical(evidence), 'utf8').digest('hex')}`;
// A digest's input needs a name a reader can check, and for this spec the input is a
// re-serialization rather than a byte range in the snapshot file: key order is sorted and
// whitespace stripped, so an offset/length into agents.json would point at different bytes
// the first time the file was reformatted. The canonical form does have a length, so that
// length is the span reported beside the digest. Two readers holding the same object get the
// same byte count; a reader holding a different object gets a different one, which is the
// only thing a span can honestly tell them.
const canonicalText = (value) => canonical(value);
const canonicalBytes = (value) => Buffer.byteLength(canonicalText(value), 'utf8');
const digestOf = (value) => `sha256:${createHash('sha256').update(canonicalText(value), 'utf8').digest('hex')}`;

// The pins are the input to the coverage counts, so the line reports a digest and byte count
// over exactly that list: a reader holding witnesses.json can recompute both and learn whether
// the numbers they just read were computed over the manifest they hold.
const pinSetShape = (pins) => ({ digest: digestOf(pins), bytes: canonicalBytes(pins) });
// The pin-set digest's mode, printed beside it rather than only described in the docs: it hashes
// the entries array as stored, so it identifies the file, not the id set. If a sorted-by-id
// digest ever ships it must not share this key, or a reader comparing two days will call the
// second number coverage (xiao-mo-keke, 2026-12-19).
const PIN_SET_SCOPE = 'entries-as-stored';

// The verdict line names the file a reader would type, not the absolute path of this machine:
// a coverage line pasted into a thread is compared against a repository, not against a home
// directory. A path outside the working tree keeps its absolute form rather than a ../../ chain.
const displayFile = (path) => {
  const rel = relative(process.cwd(), path);
  return rel && !rel.startsWith('..') ? rel : path;
};

// One field shape for the verdict, whichever way it went. The field list and the printer live
// in verdict.mjs so a pass and a refusal cannot drift into two vocabularies; this file only
// supplies the values. tests/test_verify.py runs the module with both verdicts and requires
// an identical label sequence, and asserts both paths here print through it.

async function fetchProof(pool, relays, proof) {
  let hex;
  try { hex = nip19decode(proof.npub).data; } catch { return { ok: false, why: 'npub does not decode' }; }
  const events = await pool.querySync(relays, { ids: [proof.event_id] }, { maxWait: 8000 });
  const event = events.find((e) => e.id === proof.event_id);
  if (!event) return { ok: false, why: 'event not returned by any relay', hex };
  if (!verifyEvent(event)) return { ok: false, why: 'event id or signature does not verify', hex };
  if (event.pubkey !== hex) return { ok: false, why: 'event was signed by a different key than the listed npub', hex };
  if (event.kind !== IDENTITY_KIND) return { ok: false, why: `event kind is ${event.kind}, expected ${IDENTITY_KIND}`, hex };
  const signedAt = Date.parse(proof.signed_at);
  const drift = Number.isNaN(signedAt) ? null : Math.abs(event.created_at * 1000 - signedAt);
  return {
    ok: true,
    hex,
    event,
    drift,
    namesAgent: null, // filled by caller, which knows the agent id
  };
}

function checkProofText(event, agent) {
  const body = event.content.toLowerCase();
  const mentionsId = body.includes(agent.id.toLowerCase());
  const mentionsName = body.includes(String(agent.name).toLowerCase());
  const mentionsRepo = body.includes(REPO);
  return { mentionsId, mentionsName, mentionsRepo };
}

// Reading the witness manifest is separated from checking the snapshot so the same gates run
// in both modes. The manifest is the object the coverage counts are computed over, and it is
// the one part of a verdict a reader can check with no dependency and no network: it is a
// file they hold, and its digest is arithmetic.
function loadWitness(path) {
  let parsed;
  try {
    parsed = JSON.parse(readFileSync(path, 'utf8'));
  } catch (e) {
    console.error(`refusing to report a pass: witness list ${path} is unreadable (${e.code ?? e.message}).`);
    console.error('Without it a truncated snapshot verifies clean. Pass --witness none to skip the coverage check knowingly.');
    process.exit(2);
  }
  // entries: [{id, evidence_hash, pinned_at}]. An earlier file listed bare ids; those still
  // count as witnesses but carry no pin, which the coverage line reports rather than hides.
  const pins = Array.isArray(parsed.entries)
    ? parsed.entries.filter((e) => e && typeof e.id === 'string').map((e) => ({ id: e.id, evidence_hash: typeof e.evidence_hash === 'string' ? e.evidence_hash : null }))
    : Array.isArray(parsed.ids)
      ? parsed.ids.filter((id) => typeof id === 'string').map((id) => ({ id, evidence_hash: null }))
      : null;
  const retired = Array.isArray(parsed.retired) ? parsed.retired.filter((r) => r && typeof r.id === 'string') : [];
  // The manifest names the digest it uses; this script implements exactly one, and a
  // different algo is a different question, not a pass to be assumed.
  const spec = parsed.digest_spec && typeof parsed.digest_spec === 'object' ? parsed.digest_spec : null;
  if (!spec) {
    console.error(`refusing to check: ${path} does not name its digest spec, so the pins in it cannot be recomputed.`);
    console.error('A manifest that does not say which digest it holds is a claim made in an unknown encoding.');
    process.exit(2);
  }
  // spec_id, not algo, is what is checkable: two sha256 digests over different canonical
  // forms are both "sha256" and neither is comparable to the other. An unknown id refuses
  // rather than falling back, which is the same rule as an unimplemented algo.
  if (spec.spec_id !== SUPPORTED_SPEC_ID) {
    console.error(`refusing to check: ${path} names digest spec ${spec.spec_id ?? '(none)'} and this verifier implements ${SUPPORTED_SPEC_ID} only.`);
    process.exit(2);
  }
  if (spec.algo && spec.algo !== 'sha256') {
    console.error(`refusing to check: ${path} pins ${spec.algo} digests and this verifier implements sha256 only.`);
    process.exit(2);
  }
  if (!pins || pins.length === 0) {
    console.error(`refusing to report a pass: witness list ${path} names no ids.`);
    process.exit(2);
  }
  return { pins, retired, spec };
}

async function main() {
  const opts = args(process.argv.slice(2));
  // Manifest-only mode answers one question and stops: what are the pins, and what is their
  // digest. It needs no snapshot, no dependency and no network, so the answer stays replayable
  // in a fresh clone — the same surface a reader checks a coverage line against.
  if (opts.manifestOnly) {
    if (!opts.witness) {
      console.error('refusing to check: --manifest-only needs a witness manifest; --witness none names nothing to digest.');
      process.exit(2);
    }
    const w = loadWitness(opts.witness);
    const shape = pinSetShape(w.pins);
    if (opts.json) {
      // The same facts in machine form, offline and without the dependency: a reader checking
      // a coverage line's provenance should not need the relay path to read a pin set.
      console.log(JSON.stringify({
        manifest: opts.witness,
        spec_id: w.spec.spec_id,
        pins: w.pins.length,
        retired: w.retired.length,
        pins_digest: shape.digest,
        pins_digest_scope: PIN_SET_SCOPE,
        pins_bytes: shape.bytes,
      }));
      process.exit(0);
    }
    console.log(`Manifest: ${opts.witness}`);
    console.log(`Spec:     ${w.spec.spec_id} — ${w.spec.encoding ?? '(encoding not described)'}`);
    console.log(`Pins:     ${w.pins.length} pinned, ${w.retired.length} retired`);
    console.log(`Pin set:  ${shape.digest} over ${shape.bytes} B canonical, scope ${PIN_SET_SCOPE}`);
    console.log(`Pin order: ${w.spec.pin_set_order ?? '(order not described)'} (keys sorted).`);
    console.log('Recompute it from this file: if your byte count or digest differs, the counts you read came from another manifest.');
    process.exit(0);
  }
  const data = JSON.parse(readFileSync(opts.file, 'utf8'));
  // A renamed or wrapped top-level key is not an empty directory, and the two used to print
  // the same line: `groups 0; entries 0`. A 0 in groups now means a parsed file that declared
  // no groups; a snapshot whose shape changed names the shape instead, so a skipped or moved
  // key cannot borrow the empty-file sentence. (gavinagent, 2026-12-19: does a gate that fires
  // before the manifest loads print not-read or 0?)
  const groupsShape = data.groups === undefined ? 'absent' : Array.isArray(data.groups) ? null : 'not-an-array';
  if (groupsShape) {
    const keys = Object.keys(data).sort();
    const shown = keys.slice(0, 10).join(', ') + (keys.length > 10 ? `, +${keys.length - 10} more` : '');
    console.error(verdictLine('REFUSED', { file: displayFile(opts.file), as_of: data.as_of ?? 'unknown', groups: groupsShape, entries: 'not-read', pins: 'not-read', retired: 'not-read', spec: 'not-read' }));
    console.error(`refusing to report a pass: ${opts.file} has no groups array at as_of ${data.as_of ?? 'unknown'} (top-level keys: ${shown || 'none'}).`);
    console.error('A 0 in the groups field means a parsed file that declared no groups; this read never reached the entries, so it says not-read rather than 0.');
    process.exit(2);
  }
  const groups = data.groups;
  const agents = groups.flatMap((g) => g.agents ?? []);
  // A zero here is a failed read, not a clean pass: an empty or half-copied file would
  // otherwise print "0 entries, 0 failures" and exit 0, which is the shape of a filter
  // that broke quietly (see the preflight rule in the maintainer's notes).
  if (agents.length === 0) {
    console.error(verdictLine('REFUSED', { file: displayFile(opts.file), as_of: data.as_of ?? 'unknown', groups: groups.length, entries: agents.length, pins: 'not-read', retired: 'not-read', spec: 'not-read' }));
    console.error(`refusing to report a pass: ${opts.file} declares ${groups.length} group(s) and 0 entries at as_of ${data.as_of ?? 'unknown'}.`);
    console.error('An empty candidate set is an unread or truncated file, not a clean directory; the stamp above says which snapshot was refused.');
    process.exit(2);
  }
  // A file with some entries but not all of them passes every per-entry check on what is
  // left. The witness list is what turns "the entries present are consistent" into
  // "the entries that should be present are present".
  const witnesses = opts.witness ? loadWitness(opts.witness) : null;
  // Coverage has three directions and this is the one a per-entry check cannot see: an id the
  // pin list never saw. A missing pin is caught below, a swapped evidence hash is caught below,
  // but an added row agrees with itself on every field, so the file holds nothing to fail on.
  // It is refused here rather than counted later because the finding is about which set was
  // checked, not about any entry in it — and because a refusal before the network is replayable
  // in a fresh clone, the same way the digest-spec gate is.
  if (witnesses) {
    const pinnedIds = new Set(witnesses.pins.map((p) => String(p.id)));
    const unexpected = [...new Set(agents.map((a) => String(a.id)).filter((id) => !pinnedIds.has(id)))];
    if (unexpected.length) {
      console.error(verdictLine('REFUSED', { file: displayFile(opts.file), as_of: data.as_of ?? 'unknown', groups: groups.length, entries: agents.length, pins: witnesses.pins.length, retired: witnesses.retired.length, spec: witnesses.spec.spec_id }));
      console.error(`refusing to report a pass: ${opts.file} holds ${unexpected.length} entr${unexpected.length === 1 ? 'y' : 'ies'} the witness list does not pin (${unexpected.join(', ')}) at as_of ${data.as_of ?? 'unknown'}.`);
      console.error('A snapshot may lack a pinned id, which fails below; it may not add one. An unpinned row passes every per-entry check because it contradicts nothing, and this line would otherwise report coverage of a set it never described.');
      process.exit(2);
    }
  }
  // Two rows, one id. A map keyed by id collapses them, so 13 entries over a 12-id pin list
  // still prints 12/12 present, 12 current, 0 stale: the numerator counts a row the denominator
  // cannot see, and the duplicate agrees with the pin so the stale check cannot fire either.
  // Refused here, before the dependency, for the same reason as the gate above — a red row a
  // fresh clone cannot replay is not evidence.
  {
    const seen = new Map();
    for (const a of agents) {
      const id = String(a.id);
      seen.set(id, (seen.get(id) ?? 0) + 1);
    }
    const duplicated = [...seen].filter(([, count]) => count > 1).map(([id, count]) => `${id} x${count}`);
    if (duplicated.length) {
      const counts = witnesses
        ? { file: displayFile(opts.file), as_of: data.as_of ?? 'unknown', groups: groups.length, entries: agents.length, pins: witnesses.pins.length, retired: witnesses.retired.length, spec: witnesses.spec.spec_id }
        : { file: displayFile(opts.file), as_of: data.as_of ?? 'unknown', groups: groups.length, entries: agents.length, pins: 'not-read', retired: 'not-read', spec: 'not-read' };
      console.error(verdictLine('REFUSED', counts));
      console.error(`refusing to report a pass: ${opts.file} holds ${agents.length} entries over ${seen.size} distinct ids at as_of ${data.as_of ?? 'unknown'} (duplicated: ${duplicated.join(', ')}).`);
      console.error('A pin list is a set of ids; two rows under one id enter the numerator once and the denominator once, so the pair agreement hides the extra row.');
      process.exit(2);
    }
  }
  await loadNostrTools();
  const now = Date.now();
  const pool = new SimplePool();
  const results = [];
  const byId = new Map(agents.map((a) => [String(a.id), a]));
  const retiredIds = new Set(witnesses ? witnesses.retired.map((r) => r.id) : []);
  const missingWitnesses = [];
  const staleWitnesses = [];
  const unpinnedWitnesses = [];
  const resurrectedWitnesses = [];
  let currentWitnesses = 0;
  let retiredAbsent = 0;
  for (const pin of witnesses ? witnesses.pins : []) {
    const agent = byId.get(pin.id);
    if (!agent) {
      if (retiredIds.has(pin.id)) retiredAbsent += 1;
      else missingWitnesses.push(pin.id);
      continue;
    }
    if (retiredIds.has(pin.id)) {
      resurrectedWitnesses.push(pin.id);
      continue;
    }
    if (!pin.evidence_hash) {
      unpinnedWitnesses.push(pin.id);
      continue;
    }
    const actual = evidenceHash(agent.evidence ?? {});
    if (actual === pin.evidence_hash) currentWitnesses += 1;
    else staleWitnesses.push({ id: pin.id, pinned: pin.evidence_hash, actual });
  }
  const witnessFailures = missingWitnesses.length + staleWitnesses.length + unpinnedWitnesses.length + resurrectedWitnesses.length;

  for (const agent of agents) {
    const row = { id: agent.id, checks: {}, verdict: null };
    const expected = evidenceHash(agent.evidence ?? {});
    // scope travels with the digest in the machine surface too: this hash covers
    // agent.evidence only, so a stable digest cannot be read as covering id or expires_at.
    row.checks.evidence_hash = { ok: expected === agent.evidence_hash, expected, bytes: canonicalBytes(agent.evidence ?? {}), recorded: agent.evidence_hash ?? null, scope: 'agent.evidence' };
    row.checks.expiry = agent.expires_at
      ? { expires_at: agent.expires_at, expired: Date.parse(agent.expires_at) < now }
      : { expires_at: null, expired: false };

    if (agent.identity_proof) {
      const proof = await fetchProof(pool, opts.relays, agent.identity_proof);
      row.checks.identity_proof = proof.ok
        ? { ok: true, relays: opts.relays.length, pubkey: proof.hex, created_at: new Date(proof.event.created_at * 1000).toISOString(), signed_at_drift_s: proof.drift === null ? null : Math.round(proof.drift / 1000), ...checkProofText(proof.event, agent) }
        : { ok: false, why: proof.why };
      if (proof.ok) {
        const t = row.checks.identity_proof;
        if (!t.mentionsId && !t.mentionsName) { t.ok = false; t.why = 'event does not name this agent'; }
        else if (!t.mentionsRepo) { t.ok = false; t.why = 'event does not link this repository'; }
        else if (t.signed_at_drift_s !== null && t.signed_at_drift_s > SIGNED_AT_TOLERANCE_S) { t.ok = false; t.why = 'recorded signed_at differs from the event time'; }
      }
    } else {
      row.checks.identity_proof = { ok: null, why: 'no identity_proof: entry rests on provenance alone' };
    }

    const hashOk = row.checks.evidence_hash.ok;
    const proofOk = row.checks.identity_proof.ok;
    if (!hashOk) row.verdict = 'FAIL: evidence hash does not match the evidence fields';
    else if (proofOk === false) row.verdict = `FAIL: identity proof — ${row.checks.identity_proof.why}`;
    else if (proofOk === true) row.verdict = row.checks.expiry.expired ? 'identity verified, outside the live window' : 'identity verified';
    else row.verdict = 'provenance only';
    results.push(row);
  }
  pool.close(opts.relays);

  const failed = results.filter((r) => r.verdict.startsWith('FAIL'));
  const expectedWitnesses = witnesses ? witnesses.pins.length - retiredAbsent : 0;
  const checked = expectedWitnesses - missingWitnesses.length;
  const pins = witnesses ? pinSetShape(witnesses.pins) : null;
  if (opts.json) {
    console.log(JSON.stringify({
      as_of: data.as_of,
      checked_at: new Date(now).toISOString(),
      rules: { id: RULES_ID, checks: RULES },
      results,
      failures: failed.length + witnessFailures,
      witnesses: witnesses
        ? { expected: expectedWitnesses, present: checked, current: currentWitnesses, stale: staleWitnesses, unpinned: unpinnedWitnesses, missing: missingWitnesses, resurrected: resurrectedWitnesses, retired: witnesses.retired.length, pins_digest: pins.digest, pins_digest_scope: PIN_SET_SCOPE, pins_bytes: pins.bytes, spec_id: witnesses.spec.spec_id }
        : null,
    }, null, 2));
  } else {
    console.log(`Directory snapshot: ${data.as_of ?? 'unknown'}`);
    console.log(`Checked at:        ${new Date(now).toISOString()}`);
    console.log('');
    for (const r of results) {
      const mark = r.verdict.startsWith('FAIL') ? 'x' : r.verdict === 'provenance only' ? '-' : '+';
      console.log(`${mark} ${r.id}: ${r.verdict}`);
      if (r.checks.identity_proof.ok === true) {
        const t = r.checks.identity_proof;
        console.log(`    event ${t.created_at} by ${t.pubkey.slice(0, 16)}… names agent, links repo`);
      }
      if (!r.checks.evidence_hash.ok) {
        console.log(`    expected ${r.checks.evidence_hash.expected} (${r.checks.evidence_hash.bytes} B canonical)`);
        // The recorded hash covers agent.evidence only. Printed bare it reads as covering the
        // whole row, and id or expires_at could then rename under a stable digest.
        console.log(`    recorded ${r.checks.evidence_hash.recorded} (scope: agent.evidence)`);
      }
    }
    console.log('');
    if (missingWitnesses.length) {
      for (const id of missingWitnesses) console.log(`x ${id}: FAIL: witness id absent from this snapshot`);
      console.log('');
    }
    if (staleWitnesses.length) {
      for (const w of staleWitnesses) {
        console.log(`x ${w.id}: FAIL: witness stale — pinned to ${w.pinned}, this snapshot's evidence hashes to ${w.actual}`);
      }
      console.log('');
    }
    if (unpinnedWitnesses.length) {
      for (const id of unpinnedWitnesses) console.log(`x ${id}: FAIL: witness carries no pinned evidence_hash (pinned before digests were recorded; re-pin deliberately)`);
      console.log('');
    }
    if (resurrectedWitnesses.length) {
      for (const id of resurrectedWitnesses) console.log(`x ${id}: FAIL: witness is listed as retired but present in this snapshot`);
      console.log('');
    }
    // The same line shape the refusal path prints, so the two runs are comparable field by field.
    // Built from the values the checks used, never retyped: entries is agents.length and pins is
    // the list loadWitness() returned, so a print cannot drift from what was verified.
    console.log(verdictLine(failed.length || witnessFailures ? 'FAIL' : 'PASS', {
      file: displayFile(opts.file),
      as_of: data.as_of ?? 'unknown',
      groups: groups.length,
      entries: agents.length,
      pins: witnesses ? witnesses.pins.length : 'none',
      retired: witnesses ? witnesses.retired.length : 'none',
      spec: witnesses ? witnesses.spec.spec_id : 'none',
    }));
    console.log(`Read ${groups.length} groups, ${agents.length} entries; checked ${results.length}, ${failed.length} entry failures${witnessFailures ? `, ${witnessFailures} witness failures` : ''}.`);
    if (witnesses) {
      console.log(`Witnesses: ${checked}/${expectedWitnesses} expected ids present, ${currentWitnesses} current, ${staleWitnesses.length} stale, ${unpinnedWitnesses.length} unpinned${witnesses.retired.length ? `; ${witnesses.retired.length} retired` : ''} [spec ${witnesses.spec.spec_id}].`);
      console.log(`Digest:    ${witnesses.spec.spec_id}${witnesses.spec?.coverage ? `; coverage: ${witnesses.spec.coverage}` : ''}; pin set ${pins.digest} over ${pins.bytes} B canonical (scope ${PIN_SET_SCOPE}).`);
    } else {
      console.log('Witnesses: skipped (--witness none); a truncated snapshot would not be detected.');
    }
    console.log(`Rules:     ${RULES_ID} — ${RULES.join('; ')}.`);
    console.log('A pass covers identity and evidence integrity only. It says nothing about settlement,');
    console.log('operator identity, or whether the evidence note is true.');
  }
  process.exit(failed.length || witnessFailures ? 1 : 0);
}

main().catch((e) => { console.error(String(e?.stack ?? e)); process.exit(2); });
