"""Exercise the exact import-free guest harness embedded by the runtime."""
from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = (ROOT / "runtime/text-agent.wasm").read_bytes()
HARNESS = (ROOT / "runtime/guest.mjs").read_text()


class GuestTests(unittest.TestCase):
    def invoke(self, blob, data=b"scoped step", phase="prepare", digest=None):
        with tempfile.TemporaryDirectory() as folder:
            module = Path(folder) / "agent.wasm"
            module.write_bytes(blob)
            return subprocess.run(
                ["node", "--wasm-max-mem-pages=32", "--wasm-max-table-size=1024",
                 "--input-type=module", "-e", HARNESS, "--", str(module),
                 digest or sha256(blob).hexdigest(), phase],
                input=data, capture_output=True, timeout=5)

    def test_reference_agent(self):
        for phase in ("prepare", "finish"):
            self.assertEqual(self.invoke(MODULE, phase=phase).stdout, b"scoped step")

    def test_integrity_and_output_bounds(self):
        for result in (self.invoke(MODULE, digest="0"*64), self.invoke(MODULE, b"A"*32001),
                       self.invoke(MODULE, b"\xff"), self.invoke(MODULE, phase="unknown")):
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")

    def test_host_import_denied(self):
        # Add one unused, immutable i32 global import to the working reference guest.
        # Its memory, function signatures and exports remain identical.
        after_types = 8 + 2 + MODULE[9]
        host_global = bytes.fromhex("020a0103656e760178037f00")
        module = MODULE[:after_types] + host_global + MODULE[after_types:]
        self.assertNotEqual(self.invoke(module).returncode, 0)


if __name__ == "__main__":
    unittest.main()
