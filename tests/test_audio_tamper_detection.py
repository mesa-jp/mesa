"""
Unit Tests for Audio Tamper Detection and Verification Precedence (MeSA v5.1).
Tests PCM modification, OriginEnv tampering, KeyID mismatch, and verifies
that any broken MESA chunk is classified as TAMPERED and NEVER downgraded to unsigned.
"""

import unittest
from unittest.mock import MagicMock
import struct
import hmac
import hashlib
import uuid
import tempfile
import os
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


def create_signed_wav_bytes(
    key: bytes,
    key_id: bytes,
    env: int = 1,
    pcm_bytes: bytes = b"\x00\x10\x00\x20" * 50,
    rate: int = 16000,
    channels: int = 1,
    bits: int = 16,
) -> bytes:
    """Helper to synthesize byte-perfect signed WAV data."""
    pcm_len = len(pcm_bytes)
    total_size = 44 + pcm_len + 120
    riff_hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        total_size - 8,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        rate,
        rate * channels * (bits // 8),
        channels * (bits // 8),
        bits,
        b"data",
        pcm_len,
    )

    header_80 = struct.pack(
        MESA_HEADER_FORMAT,
        b"MESA",
        1,
        env,
        key_id,
        uuid.uuid4().bytes,
        1729468800000,
        rate,
        channels,
        bits,
        hashlib.sha256(pcm_bytes).digest(),
    )
    sig = hmac.new(key, header_80, hashlib.sha256).digest()
    chunk_hdr = struct.pack("<4sI", b"mesa", 112)
    return riff_hdr + pcm_bytes + chunk_hdr + header_80 + sig


class TestAudioTamperDetection(unittest.TestCase):
    """Verifies strict fail-closed tamper detection."""

    def setUp(self):
        self.key = b"test_secret_key_32_bytes_len!!"
        self.key_id = hashlib.sha256(self.key).digest()[:8]

    def test_01_pcm_data_single_byte_tamper(self):
        """Modifying 1 byte in the PCM body causes SHA-256 mismatch -> TAMPERED."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        raw_wav = bytearray(create_signed_wav_bytes(self.key, self.key_id, env=1))
        # Tamper 1 byte in PCM data (offset 44)
        raw_wav[44] ^= 0xFF

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(bytes(raw_wav))
        self.assertEqual(status, ProvenanceStatus.TAMPERED)
        self.assertIn("PCM SHA-256 mismatch", details.get("reason", ""))

    def test_02_origin_env_tamper_prod_to_unsigned(self):
        """Tampering OriginEnv from 1 (PROD) to 0 (UNSIGNED) in header causes HMAC failure -> TAMPERED."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        raw_wav = bytearray(create_signed_wav_bytes(self.key, self.key_id, env=1))
        # OriginEnv is at offset 0x06 in the payload (which starts at 44 + pcm_len + 8 + 6)
        # Find offset of b"mesa"
        mesa_offset = raw_wav.rfind(b"mesa")
        env_offset = mesa_offset + 8 + 6
        raw_wav[env_offset : env_offset + 2] = struct.pack("<H", 0)  # Changed to 0 (UNSIGNED)

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(bytes(raw_wav))
        # Crucial: Must be TAMPERED, NEVER downgraded to UNSIGNED!
        self.assertEqual(status, ProvenanceStatus.TAMPERED)
        self.assertIn("HMAC signature mismatch", details.get("reason", ""))

    def test_03_origin_env_tamper_prod_to_test(self):
        """Tampering OriginEnv from 1 (PROD) to 2 (TEST) causes HMAC failure -> TAMPERED."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        raw_wav = bytearray(create_signed_wav_bytes(self.key, self.key_id, env=1))
        mesa_offset = raw_wav.rfind(b"mesa")
        env_offset = mesa_offset + 8 + 6
        raw_wav[env_offset : env_offset + 2] = struct.pack("<H", 2)  # Changed to 2 (TEST)

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(bytes(raw_wav))
        self.assertEqual(status, ProvenanceStatus.TAMPERED)

    def test_04_key_id_mismatch_classified_as_unverifiable(self):
        """When KeyID in header does not match active KeyID -> UNVERIFIABLE_KEY_ID."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        other_key = b"other_old_key_32_bytes_long!!!!"
        other_key_id = hashlib.sha256(other_key).digest()[:8]
        raw_wav = create_signed_wav_bytes(other_key, other_key_id, env=1)

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(raw_wav)
        self.assertEqual(status, ProvenanceStatus.UNVERIFIABLE_KEY_ID)

    def test_05_tampered_audio_never_falls_back_to_external(self):
        """Tampered audio cannot be sent even via external audio sending path."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        raw_wav = bytearray(create_signed_wav_bytes(self.key, self.key_id, env=1))
        raw_wav[45] ^= 0x55  # Tamper PCM

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(bytes(raw_wav))
        self.assertEqual(status, ProvenanceStatus.TAMPERED)
        # Even with is_external=True, cannot be permitted!
        self.assertFalse(validator.is_transmission_permitted(status, current_env="TEST", is_external=True))
        self.assertFalse(validator.is_transmission_permitted(status, current_env="PROD", is_external=False))


if __name__ == "__main__":
    unittest.main()
