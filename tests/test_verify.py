import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed")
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
            for name in ("verify.mjs", "agents.json", "witnesses.json"):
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
            self.assertNotEqual(red.stderr, control.stderr)


if __name__ == "__main__":
    unittest.main()
