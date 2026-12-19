// The one line a pass and a refusal both print.
//
// Why this is its own module: a refusal used to say "refusing to report a pass: <sentence>"
// while a pass printed counts in a different shape, so a caller comparing two runs had to
// parse two vocabularies. The verdict differs; the fields should not. Keeping the field list
// here, and printing from it, is what makes that checkable by execution rather than by
// reading — tests/test_verify.py invokes this module directly with PASS and REFUSED and
// requires the label sequence to be identical.
//
// FIELD_ORDER is the contract. Adding a field to one path and not the other is the defect
// this file exists to make visible.

export const FIELD_ORDER = Object.freeze(['file', 'as_of', 'groups', 'entries', 'pins', 'retired', 'spec']);

export function verdictLine(verdict, fields) {
  const missing = FIELD_ORDER.filter((key) => !(key in fields));
  if (missing.length) throw new Error(`verdict line missing field(s): ${missing.join(', ')}`);
  const body = FIELD_ORDER.map((key) => `${key} ${fields[key]}`).join('; ');
  return `${verdict}: ${body}`;
}
