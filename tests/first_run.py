"""A first run that cannot start says why, in one sentence, instead of printing a traceback.

Three things go wrong for a new downloader: the archive lost its execute bits, the engine is
built for another machine, or a Flywheel from an earlier attempt still holds the console port.
Each case must end in a plain sentence that names the fix.
"""
from pathlib import Path
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
IGNORE = shutil.ignore_patterns(".git", "target", ".flywheel", "node_modules", "__pycache__")


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.copy = Path(self.temp.name) / "flywheel"
        shutil.copytree(ROOT, self.copy, ignore=IGNORE)
        self.binary = self.copy / "bin" / ("flywheel.exe" if os.name == "nt" else "flywheel")

    def launch(self):
        return subprocess.run(
            [sys.executable, str(self.copy / "scripts/dev.py"),
             "--hub-port", str(port()), "--local-port", str(port()), "--adapter-port", str(port())],
            cwd=self.copy, env=dict(os.environ, HOME=self.temp.name),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180,
        )

    def test_engine_without_execute_permission_explains_the_quarantine_fix(self):
        self.binary.parent.mkdir(parents=True, exist_ok=True)
        self.binary.write_bytes(b"\x7fELF placeholder")
        self.binary.chmod(0o644)
        result = self.launch()
        output = result.stdout
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", output)
        self.assertIn("not executable", output)
        self.assertIn("xattr -dr com.apple.quarantine", output)
        self.assertIn("README.md", output)

    def test_engine_for_another_platform_names_the_archive_to_download(self):
        self.binary.parent.mkdir(parents=True, exist_ok=True)
        self.binary.write_bytes(b"\xcf\xfa\xed\xfe not an executable for this machine\n")
        self.binary.chmod(0o755)
        result = self.launch()
        output = result.stdout
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", output)
        self.assertIn("Flywheel cannot run", output)
        self.assertIn("macos-arm64", output)
        self.assertIn("README.md", output)


if __name__ == "__main__":
    unittest.main()
