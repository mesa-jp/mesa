"""
Unit Tests for Unsigned and External Audio Handling Policy (MeSA v5.1 / Phase 3B Modified Policy).
Tests warning consent requirements for all unsigned audio (UNSIGNED_UNKNOWN, UNSIGNED_FAULT_RECORDING, UNSIGNED_LEGACY)
in TEST mode, strict prohibition in PROD mode, and refusal to downgrade broken/unknown MESA to unsigned.
"""

import unittest
from unittest.mock import MagicMock
import struct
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


def make_clean_standard_wav(pcm_len: int = 400) -> bytes:
    """Creates a standard 16-bit PCM WAV without any MESA chunk."""
    pcm = b"\x00\x05\x00\x06" * (pcm_len // 4)
    total_size = 44 + len(pcm)
    riff_hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        total_size - 8,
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
        len(pcm),
    )
    return riff_hdr + pcm


class TestUnsignedExternalAudio(unittest.TestCase):
    """Verifies policies for unsigned audio across environments and consent states."""

    def setUp(self):
        self.key = b"test_secret_key_32_bytes_len!!"
        self.key_id = b"KEY12345"
        self.clean_wav = make_clean_standard_wav(400)

    def test_01_unsigned_audio_requires_consent_in_test_mode(self):
        """All unsigned audio types require explicit user consent before sending in TEST mode."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)

        for status in (
            ProvenanceStatus.UNSIGNED_UNKNOWN,
            ProvenanceStatus.UNSIGNED_FAULT_RECORDING,
            ProvenanceStatus.UNSIGNED_LEGACY,
        ):
            # Requires consent in TEST mode
            self.assertTrue(validator.requires_user_consent(status, current_env="TEST"))
            # Cannot be sent without consent
            self.assertFalse(validator.is_transmission_permitted(status, current_env="TEST", user_consented=False))
            # Permitted in TEST mode once user explicitly consents
            self.assertTrue(validator.is_transmission_permitted(status, current_env="TEST", user_consented=True))

    def test_02_unsigned_audio_strictly_prohibited_in_prod_mode(self):
        """In PRODUCTION mode, unsigned audio can NEVER be sent, even with consent."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)

        for status in (
            ProvenanceStatus.UNSIGNED_UNKNOWN,
            ProvenanceStatus.UNSIGNED_FAULT_RECORDING,
            ProvenanceStatus.UNSIGNED_LEGACY,
        ):
            # PROD mode does not permit unsigned audio even if user_consented=True
            permitted = validator.is_transmission_permitted(status, current_env="PRODUCTION", user_consented=True)
            self.assertFalse(permitted, f"{status} must be prohibited in PRODUCTION mode")

    def test_03_standard_wav_parses_as_unsigned_unknown(self):
        """A clean standard WAV without MESA parses as UNSIGNED_UNKNOWN."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, details = validator.validate_in_memory(self.clean_wav)
        self.assertEqual(status, ProvenanceStatus.UNSIGNED_UNKNOWN)

    def test_04_tampered_or_unknown_key_audio_never_treated_as_unsigned(self):
        """Audio with broken MESA or unknown KeyID cannot be sent, and is never downgraded to unsigned."""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)

        for bad_status in (
            ProvenanceStatus.TAMPERED,
            ProvenanceStatus.UNVERIFIABLE_KEY_ID,
            ProvenanceStatus.INVALID_WAV,
        ):
            # Does not prompt for consent (not eligible for consent flow)
            self.assertFalse(validator.requires_user_consent(bad_status, current_env="TEST"))
            # Transmission denied even if consent is passed
            self.assertFalse(validator.is_transmission_permitted(bad_status, current_env="TEST", user_consented=True))
            self.assertFalse(validator.is_transmission_permitted(bad_status, current_env="PRODUCTION", user_consented=True))

    def test_05_external_audio_formats_parse_as_unsigned_unknown(self):
        """外部音声 (MP3, メタデータ付きWAV等) は MESA チャンクがなければ UNSIGNED_UNKNOWN と判定される"""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)

        # 1. 外部 MP3 ダミーバイナリ
        mp3_dummy = b"ID3\x03\x00\x00\x00\x00\x00\x20TIT2\x00\x00\x00\x05\x00\x00\x00Hello" + b"\xff\xfb\x90d" * 50
        status_mp3, details_mp3 = validator.validate_in_memory(mp3_dummy, is_external=True)
        self.assertEqual(status_mp3, ProvenanceStatus.UNSIGNED_UNKNOWN)
        self.assertTrue(validator.is_transmission_permitted(status_mp3, current_env="TEST", user_consented=True))
        self.assertFalse(validator.is_transmission_permitted(status_mp3, current_env="PRODUCTION", user_consented=True))

        # 内部録音として同じバイト列を渡した場合は INVALID_WAV として拒否されること
        status_internal, _ = validator.validate_in_memory(mp3_dummy, is_external=False)
        self.assertEqual(status_internal, ProvenanceStatus.INVALID_WAV)

        # 2. メタデータ (JUNK チャンク) を含む外部 WAV
        junk_wav = (
            b"RIFF" + struct.pack("<I", 100) + b"WAVE"
            + b"JUNK" + struct.pack("<I", 16) + (b"\x00" * 16)
            + b"fmt " + struct.pack("<I", 16) + struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
            + b"data" + struct.pack("<I", 40) + (b"\x00" * 40)
        )
        status_wav, _ = validator.validate_in_memory(junk_wav, is_external=True)
        self.assertEqual(status_wav, ProvenanceStatus.UNSIGNED_UNKNOWN)

    def test_06_external_audio_with_prod_mesa_still_detected_as_prod(self):
        """外部音声選択であっても PROD 署名付き WAV は VERIFIED_PROD として検知され TEST 送信禁止"""
        if not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: audio_provenance_validator モジュール未作成")

        from tests.test_audio_tamper_detection import create_signed_wav_bytes
        prod_signed = create_signed_wav_bytes(self.key, self.key_id, env=1)

        validator = AudioProvenanceValidator(active_key=self.key, active_key_id=self.key_id)
        status, _ = validator.validate_in_memory(prod_signed, is_external=True)
        self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)
        # PROD署名付き音声は is_external=True であっても TEST環境へ送信不可
        self.assertFalse(validator.is_transmission_permitted(status, current_env="TEST", is_external=True))
        # PROD環境であれば許可
        self.assertTrue(validator.is_transmission_permitted(status, current_env="PRODUCTION", is_external=True))



if __name__ == "__main__":
    unittest.main()
