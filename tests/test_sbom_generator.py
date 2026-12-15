"""Unit tests for tools/generate_sbom.py."""

import hashlib
import json
import pathlib
import tempfile
import unittest

import tools.generate_sbom as generate_sbom


class TestSBOMGenerator(unittest.TestCase):
    def setUp(self):
        self.repo_root = pathlib.Path(__file__).resolve().parent.parent
        self.app_ver = generate_sbom.load_app_version(self.repo_root)

    def test_enrich_sbom_filters_build_tools_and_adds_native_dlls(self):
        raw_cdx = {
            "bomFormat": "CycloneDX",
            "specVersion": "1.6",
            "serialNumber": "urn:uuid:12345678-1234-5678-1234-567812345678",
            "version": 1,
            "components": [
                {"type": "library", "bom-ref": "pkg:pypi/google-genai@2.31.0", "name": "google-genai", "version": "2.31.0"},
                {"type": "library", "bom-ref": "pkg:pypi/customtkinter@6.0.0", "name": "customtkinter", "version": "6.0.0"},
                {"type": "library", "bom-ref": "pkg:pypi/pyinstaller@6.22.3", "name": "pyinstaller", "version": "6.22.3"},
                {"type": "library", "bom-ref": "pkg:pypi/setuptools@84.0.0", "name": "setuptools", "version": "84.0.0"},
                {"type": "library", "bom-ref": "pkg:pypi/cyclonedx-bom@7.0.0", "name": "cyclonedx-bom", "version": "7.0.0"},
            ],
            "dependencies": [
                {"ref": "pkg:pypi/google-genai@2.31.0", "dependsOn": ["pkg:pypi/setuptools@84.0.0"]},
                {"ref": "pkg:pypi/pyinstaller@6.22.3", "dependsOn": []},
            ],
        }

        with tempfile.TemporaryDirectory() as td:
            fake_zip = pathlib.Path(td) / f"MeSA-v{self.app_ver}-win64.zip"
            fake_zip.write_bytes(b"zip-bytes")
            expected_zip_sha = hashlib.sha256(b"zip-bytes").hexdigest()

            sbom = generate_sbom.enrich_sbom(
                raw_cdx=raw_cdx,
                repo_root=self.repo_root,
                app_version=self.app_ver,
                zip_path=fake_zip,
            )

        self.assertEqual(sbom["bomFormat"], "CycloneDX")
        self.assertEqual(sbom["specVersion"], "1.6")
        self.assertEqual(sbom["metadata"]["component"]["version"], self.app_ver)
        self.assertEqual(sbom["metadata"]["component"]["hashes"][0]["content"], expected_zip_sha)

        names = {c["name"].lower() for c in sbom["components"]}
        self.assertIn("google-genai", names)
        self.assertIn("customtkinter", names)
        self.assertIn("libogg.dll", names)
        self.assertIn("opus.dll", names)
        self.assertIn("opusenc.dll", names)
        self.assertNotIn("pyinstaller", names)
        self.assertNotIn("setuptools", names)
        self.assertNotIn("cyclonedx-bom", names)

        # Verify excluded ref stripped from dependency edges too
        dep_map = {d["ref"]: d["dependsOn"] for d in sbom["dependencies"]}
        self.assertNotIn("pkg:pypi/pyinstaller@6.22.3", dep_map)
        self.assertEqual(dep_map["pkg:pypi/google-genai@2.31.0"], [])
        root_ref = sbom["metadata"]["component"]["bom-ref"]
        self.assertIn("native-libogg", dep_map[root_ref])
        self.assertIn("native-libopus", dep_map[root_ref])
        self.assertIn("native-libopusenc", dep_map[root_ref])

        # Verify native DLL SHA-256 matches actual file in repo
        ogg_comp = next(c for c in sbom["components"] if c["name"] == "libogg.dll")
        actual_ogg_sha = hashlib.sha256((self.repo_root / "lib" / "libogg.dll").read_bytes()).hexdigest()
        self.assertEqual(ogg_comp["hashes"][0]["content"], actual_ogg_sha)

    def test_validate_sbom_rejects_leaked_build_package(self):
        bad = {
            "bomFormat": "CycloneDX",
            "metadata": {"component": {"version": self.app_ver}},
            "components": [
                {"name": "pyinstaller"},
                {"name": "libogg.dll"},
                {"name": "opus.dll"},
                {"name": "opusenc.dll"},
            ],
        }
        with self.assertRaises(ValueError):
            generate_sbom.validate_sbom(bad, expected_version=self.app_ver)


if __name__ == "__main__":
    unittest.main()
