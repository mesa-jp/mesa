"""
Unit Tests for Environment Isolation and Transmission Bypass Prevention (MeSA v5.1).
Tests that PROD audio is strictly rejected in TEST environment across all pathways,
including renaming tricks and external audio file selection.
"""

import unittest
from unittest.mock import MagicMock
import struct
import hmac
import hashlib
import uuid
import os
import tempfile
import shutil

try:
    from audio_provenance_validator import (
        AudioProvenanceValidator,
        ProvenanceStatus,
    )
    HAS_VALIDATOR = True
except ImportError:
    HAS_VALIDATOR = False

MESA_PAYLOAD_FORMAT = "<4sHH8s16sqIHH32s32s"
MESA_HEADER_FORMAT = "<4sHH8s16sqIHH32s"


def make_signed_wav(key: bytes, key_id: bytes, env: int) -> bytes:
    pcm = b"\x00\x10\x00\x20" * 40
    pcm_len = len(pcm)
    riff_hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        44 + pcm_len + 120 - 8,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        16000,
        32000,
        2,
        16,
        b"data",
        pcm_len,
    )
    hdr_80 = struct.pack(
        MESA_HEADER_FORMAT,
        b"MESA",
        1,
        env,
        key_id,
        uuid.uuid4().bytes,
        1729468800000,
        16000,
        1,
        16,
        hashlib.sha256(pcm).digest(),
    )
    sig = hmac.new(key, hdr_80, hashlib.sha256).digest()
    chunk_hdr = struct.pack("<4sI", b"mesa", 112)
    return riff_hdr + pcm + chunk_hdr + hdr_80 + sig


class TestEnvIsolationAndBypass(unittest.TestCase):
    """Verifies that PROD audio is never transmitted to TEST environment."""

    def setUp(self):
        self.key = b"test_secret_key_32_bytes_len!!"
        self.key_id = hashlib.sha256(self.key).digest()[:8]
        self.prod_wav_bytes = make_signed_wav(self.key, self.key_id, env=1)  # 1 = PROD
        self.test_wav_bytes = make_signed_wav(self.key, self.key_id, env=2)  # 2 = TEST

    def test_01_verified_prod_blocked_in_test_environment(self):
        """VERIFIED_PROD audio cannot be transmitted in TEST environment."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(self.prod_wav_bytes)
        self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)

        # Transmission in TEST mode must be denied!
        permitted = validator.is_transmission_permitted(status, current_env="TEST", is_external=False)
        self.assertFalse(permitted)

        # Transmission in PROD mode is permitted
        permitted_prod = validator.is_transmission_permitted(status, current_env="PRODUCTION", is_external=False)
        self.assertTrue(permitted_prod)

    def test_02_verified_test_blocked_in_prod_environment(self):
        """VERIFIED_TEST audio cannot be transmitted in PRODUCTION environment."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(self.test_wav_bytes)
        self.assertEqual(status, ProvenanceStatus.VERIFIED_TEST)

        # Denied in PROD
        self.assertFalse(validator.is_transmission_permitted(status, current_env="PRODUCTION", is_external=False))
        # Permitted in TEST
        self.assertTrue(validator.is_transmission_permitted(status, current_env="TEST", is_external=False))

    def test_03_renamed_prod_file_blocked_by_internal_signature(self):
        """Renaming a PROD file to have _TEST_ in its filename is detected and rejected in TEST mode."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        # Filename says TEST, but internal MESA signature says PROD!
        tricky_filename = "20261021_120000-20261021_120500_TEST_99999999.wav"

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        # Even when filename is passed, internal signature takes precedence
        status, details = validator.validate_in_memory(self.prod_wav_bytes, filename=tricky_filename)
        self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)
        self.assertFalse(validator.is_transmission_permitted(status, current_env="TEST", is_external=False))

    def test_04_external_selection_of_prod_file_blocked(self):
        """Selecting a PROD file via '外部音声ファイルを選択して送信' is detected and rejected in TEST mode."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(self.prod_wav_bytes)
        self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)

        # External audio pathway in TEST mode must still reject PROD audio!
        permitted = validator.is_transmission_permitted(status, current_env="TEST", is_external=True)
        self.assertFalse(permitted, "PROD audio must never be sent to TEST even via external file selection")


if __name__ == "__main__":
    unittest.main()
