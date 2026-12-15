"""Tests for run_mesa.bat encoding safety, safe venv lookup, and cmd.exe execution."""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest


class TestRunMesaBat(unittest.TestCase):
    def setUp(self):
        self.repo_root = pathlib.Path(__file__).resolve().parent.parent
        self.bat_path = self.repo_root / "run_mesa.bat"

    def test_run_mesa_bat_is_pure_ascii_crlf_without_chcp_65001(self):
        raw = self.bat_path.read_bytes()
        # Must use CRLF line endings exclusively
        self.assertGreater(raw.count(b"\r\n"), 0)
        self.assertEqual(raw.count(b"\n") - raw.count(b"\r\n"), 0)

        # Must be pure 7-bit ASCII (100% immune to CP932 0x5C/0x7C & UTF-8 chcp 65001 cmd.exe bugs)
        text = raw.decode("ascii", errors="strict")
        self.assertNotIn("chcp 65001", text.lower())
        self.assertNotIn("第2期", text)
        self.assertIn("MESA_VENV", text)
        self.assertIn(".venv\\Scripts\\python.exe", text)
        self.assertIn(".venv_build\\Scripts\\python.exe", text)

    def test_cmd_exe_parses_and_fails_closed_when_no_venv_exists(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = pathlib.Path(td)
            tmp_bat = tmp_dir / "run_mesa.bat"
            shutil.copy2(self.bat_path, tmp_bat)
            (tmp_dir / "main.py").write_text("print('dummy')\n", encoding="utf-8")

            env = os.environ.copy()
            env.pop("MESA_VENV", None)

            res = subprocess.run(
                ["cmd.exe", "/c", str(tmp_bat), "--no-pause"],
                cwd=tmp_dir,
                env=env,
                capture_output=True,
                text=True,
            )

            self.assertEqual(res.returncode, 1)
            self.assertEqual(res.stderr.strip(), "")
            self.assertIn("[ERROR] No MeSA Python virtual environment was found.", res.stdout)
            self.assertIn("pip install -r requirements.txt", res.stdout)

    def test_cmd_exe_launches_mesa_venv_when_valid(self):
        # Verify MESA_VENV lookup + dependency check + main.py launch using current venv if Py3.14 x64
        if sys.version_info[:2] != (3, 14) or sys.maxsize <= 2**32:
            self.skipTest("Requires Python 3.14 64-bit")

        with tempfile.TemporaryDirectory() as td:
            tmp_dir = pathlib.Path(td)
            tmp_bat = tmp_dir / "run_mesa.bat"
            shutil.copy2(self.bat_path, tmp_bat)
            (tmp_dir / "main.py").write_text("print('MESA_LAUNCH_OK')\n", encoding="utf-8")

            venv_root = pathlib.Path(sys.executable).resolve().parent.parent
            env = os.environ.copy()
            env["MESA_VENV"] = str(venv_root)

            res = subprocess.run(
                ["cmd.exe", "/c", str(tmp_bat), "--no-pause"],
                cwd=tmp_dir,
                env=env,
                capture_output=True,
                text=True,
            )

            self.assertEqual(res.returncode, 0, msg=res.stderr + "\n" + res.stdout)
            self.assertIn("Venv Source : MESA_VENV", res.stdout)
            self.assertIn("MESA_LAUNCH_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
