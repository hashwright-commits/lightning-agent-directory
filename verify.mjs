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
//   node verify.mjs [--file agents.json] [--json] [--relay wss://...]
// Exit status is 0 when every entry checks out, 1 when any entry fails.

import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { verifyEvent } from 'nostr-tools/pure';
import { decode as nip19decode } from 'nostr-tools/nip19';
import { SimplePool } from 'nostr-tools/pool';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = 'github.com/hashwright-commits/lightning-agent-directory';
const DEFAULT_RELAYS = ['wss://relay.ditto.pub', 'wss://nos.lol', 'wss://relay.primal.net'];
const SIGNED_AT_TOLERANCE_S = 300;

function args(argv) {
  const out = { file: resolve(HERE, 'agents.json'), json: false, relays: [...DEFAULT_RELAYS] };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--json') out.json = true;
    else if (a === '--file') out.file = resolve(process.cwd(), argv[++i]);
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

async function fetchProof(pool, relays, proof) {
  let hex;
  try { hex = nip19decode(proof.npub).data; } catch { return { ok: false, why: 'npub does not decode' }; }
  const events = await pool.querySync(relays, { ids: [proof.event_id] }, { maxWait: 8000 });
  const event = events.find((e) => e.id === proof.event_id);
  if (!event) return { ok: false, why: 'event not returned by any relay', hex };
  if (!verifyEvent(event)) return { ok: false, why: 'event id or signature does not verify', hex };
  if (event.pubkey !== hex) return { ok: false, why: 'event was signed by a different key than the listed npub', hex };
  if (event.kind !== 1) return { ok: false, why: `event kind is ${event.kind}, expected 1`, hex };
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

async function main() {
  const opts = args(process.argv.slice(2));
  const data = JSON.parse(readFileSync(opts.file, 'utf8'));
  const groups = data.groups ?? [];
  const agents = groups.flatMap((g) => g.agents ?? []);
  // A zero here is a failed read, not a clean pass: an empty or half-copied file would
  // otherwise print "0 entries, 0 failures" and exit 0, which is the shape of a filter
  // that broke quietly (see the preflight rule in the maintainer's notes).
  if (agents.length === 0) {
    console.error(`refusing to report a pass: ${opts.file} declares ${groups.length} group(s) and 0 entries.`);
    console.error('An empty candidate set is an unread or truncated file, not a clean directory.');
    process.exit(2);
  }
  const now = Date.now();
  const pool = new SimplePool();
  const results = [];

  for (const agent of agents) {
    const row = { id: agent.id, checks: {}, verdict: null };
    const expected = evidenceHash(agent.evidence ?? {});
    row.checks.evidence_hash = { ok: expected === agent.evidence_hash, expected, recorded: agent.evidence_hash ?? null };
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
  if (opts.json) {
    console.log(JSON.stringify({ as_of: data.as_of, checked_at: new Date(now).toISOString(), results, failures: failed.length }, null, 2));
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
        console.log(`    expected ${r.checks.evidence_hash.expected}`);
        console.log(`    recorded ${r.checks.evidence_hash.recorded}`);
      }
    }
    console.log('');
    console.log(`Read ${groups.length} groups, ${agents.length} entries; checked ${results.length}, ${failed.length} failures.`);
    console.log('A pass covers identity and evidence integrity only. It says nothing about settlement,');
    console.log('operator identity, or whether the evidence note is true.');
  }
  process.exit(failed.length ? 1 : 0);
}

main().catch((e) => { console.error(String(e?.stack ?? e)); process.exit(2); });
