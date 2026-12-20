"""Unit tests for tools/check_secrets.py using synthetic dummy strings only."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_secrets  # noqa: E402


class TestCheckSecrets(unittest.TestCase):
    def test_detects_google_and_aws_and_bedrock_prefixes(self) -> None:
        # Build synthetic tokens dynamically so this file stays clean even under --include-tests
        samples = [
            ("Google API Key", "AIza" + "SyDummyTestKey1234567890"),
            ("Google Auth Key", "AQ." + "SyntheticAuthKeyValue1234"),
            ("Google OAuth", "ya29." + "a0SyntheticOAuthToken1234"),
            ("Bedrock ABSK", "ABSK" + "SyntheticTokenValue123456"),
            ("Bedrock Named Key", "BedrockAPIKey-" + "abcd1234"),
            ("AWS Access Key", "AKIA" + "IOSFODNN7EXAMPLE"),
            ("AWS Secret Key", "AWS_SECRET_ACCESS_KEY = '" + ("w" * 40) + "'"),
            ("Anthropic Key", "sk-ant-" + "api03-SyntheticValue12345"),
            ("OpenAI Key", "sk-" + "proj-" + ("a" * 30)),
            ("GitHub Token", "ghp_" + ("1" * 24)),
            ("Private Key", "-----BEGIN " + "RSA PRIVATE KEY-----"),
            ("AmiVoice u param", "u=" + ("a1b2c3d4" * 4)),
            ("AmiVoice assign", 'AMIVOICE_API_KEY = "' + ("01234567" * 4) + '"'),
        ]
        for label, line in samples:
            with self.subTest(label=label):
                findings = check_secrets.scan_text(line, "sample.py", check_bare_hex=False)
                self.assertTrue(findings, f"Expected finding for {label}")
                # Ensure full dummy token is never echoed verbatim in the masked output
                self.assertNotIn(line.strip(), findings[0].format())

    def test_detects_prefixless_bare_hex_amivoice_style_key(self) -> None:
        fake_hex = "a9b8c7d6e5f40312" * 3  # 48 hex chars
        findings = check_secrets.scan_text(
            f"# accidentally pasted note: {fake_hex}",
            "notes.md",
        )
        self.assertEqual(len(findings), 1)
        self.assertIn("Bare Hex", findings[0].rule)
        self.assertNotIn(fake_hex, findings[0].format())

    def test_allowlisted_public_hex_and_inline_marker_pass(self) -> None:
        known_hash = next(iter(check_secrets.KNOWN_PUBLIC_HEX))
        self.assertEqual(
            check_secrets.scan_text(f"SHA-256: `{known_hash}`", "THIRD_PARTY_NOTICES.md"),
            [],
        )

        fake_hex = "deadbeef" * 6
        self.assertEqual(
            check_secrets.scan_text(
                f'digest = "{fake_hex}"  # check-secrets: allow',
                "example.py",
            ),
            [],
        )

    def test_should_scan_path_includes_env_and_excludes_binaries(self) -> None:
        self.assertTrue(check_secrets.should_scan_path(".env"))
        self.assertTrue(check_secrets.should_scan_path("config/.env.production"))
        self.assertTrue(check_secrets.should_scan_path("providers/amivoice.py"))
        self.assertFalse(check_secrets.should_scan_path("assets/icon.png"))
        self.assertFalse(check_secrets.should_scan_path("bin/opus.dll"))

    def test_current_repository_is_clean(self) -> None:
        findings = check_secrets.scan_repository(ROOT)
        self.assertEqual(
            findings,
            [],
            msg="Unexpected secret matches:\n" + "\n".join(f.format() for f in findings),
        )


if __name__ == "__main__":
    unittest.main()
