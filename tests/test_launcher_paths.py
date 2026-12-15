"""Check repeated connect calls with different launch paths in one private home."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless((ROOT.parent / "Picklimation" / "connect.py").is_file(), "requires pinned Picklimation")
class LauncherPaths(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cellar = self.root / "Cellar" / "python" / "bin" / "python3"
        self.opt = self.root / "opt" / "python" / "bin" / "python3"
        self.cellar.parent.mkdir(parents=True)
        self.cellar.symlink_to(sys.executable)
        self.opt.parents[2].mkdir()
        self.opt.parents[1].symlink_to(self.cellar.parents[1], target_is_directory=True)
        self.fragment = self.root / ".bothub" / "bothub.omp.json"

    def prepare(self, python: Path, expected: int = 0) -> None:
        result = subprocess.run(
            [str(python), "-B", str(ROOT / "bothub.py"), "connect", "--prepare", "--only", "pickle"],
            cwd=self.root, env={"HOME": str(self.root), "LC_ALL": "C.UTF-8"},
            capture_output=True, stdin=subprocess.DEVNULL, timeout=15,
        )
        self.assertEqual(result.returncode, expected, result.stderr.decode())

    def test_same_python_via_cellar_then_opt_preserves_launcher_settings(self) -> None:
        self.prepare(self.cellar)
        original = json.loads(self.fragment.read_bytes())
        # macOS framework builds can canonicalize both invocations to the same path.
        # Retain the spelling that an earlier launcher wrote on disk.
        launch = original["mcpServers"]["bothub"]
        self.assertTrue(self.cellar.samefile(launch["command"]))
        launch["command"] = str(self.cellar)
        self.fragment.write_text(json.dumps(original, ensure_ascii=False, indent=2) + "\n")
        expected = subprocess.check_output(
            [str(self.opt), "-B", str(ROOT / "bothub.py"), "omp"],
            cwd=self.root, env={"HOME": str(self.root), "LC_ALL": "C.UTF-8"}, timeout=10,
        )
        new_command = json.loads(expected)["mcpServers"]["bothub"]["command"]
        self.assertNotEqual(launch["command"], new_command)
        self.assertTrue(self.cellar.samefile(new_command))
        self.prepare(self.opt)
        self.assertEqual(json.loads(self.fragment.read_bytes()), original)
        self.assertEqual(list(self.fragment.parent.glob("bothub.omp.json.*.bak")), [])

    def test_different_command_and_changed_options_are_preserved_on_refusal(self) -> None:
        self.prepare(self.cellar)
        original = self.fragment.read_bytes()
        for field, value in (("command", "/bin/sh"), ("command", "python3"),
                             ("command", str(self.root / "missing")), ("args", ["-B", str(ROOT / "bothub.py"), "up"])):
            with self.subTest(field=field, value=value):
                edited = json.loads(original)
                edited["mcpServers"]["bothub"]["command"] = str(self.opt)
                edited["mcpServers"]["bothub"][field] = value
                saved = (json.dumps(edited, ensure_ascii=False, indent=2) + "\n").encode()
                self.fragment.write_bytes(saved)
                self.prepare(self.cellar, expected=1)
                self.assertEqual(self.fragment.read_bytes(), saved)
                self.assertEqual(list(self.fragment.parent.glob("bothub.omp.json.*.bak")), [])
