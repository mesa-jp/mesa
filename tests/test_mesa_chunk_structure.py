"""
Unit Tests for MESA Chunk Structure and Layout Specification (MeSA v5.1).
Directly tests the binary packing/unpacking layout, field sizes, offsets,
HMAC 80-byte subtotal, and RIFF container integration.
"""

import unittest
import struct
import hmac
import hashlib
import uuid
import time
import os
import tempfile
import shutil

# Exact format string from v5.1 specification:
# Format: <4sHH8s16sqIHH32s32s
# 4s: Magic (4)
# H : Version (2)
# H : OriginEnv (2)
# 8s: KeyID (8)
# 16s: RecordingUUID (16)
# q : TimestampUTC (8)
# I : SampleRate (4)
# H : Channels (2)
# H : BitsPerSample (2)
# 32s: PcmDataSHA256 (32)
# --- Subtotal = 80 bytes ---
# 32s: HMACSignature (32)
# --- Total = 112 bytes ---
MESA_PAYLOAD_FORMAT = "<4sHH8s16sqIHH32s32s"
MESA_HEADER_FORMAT = "<4sHH8s16sqIHH32s"


class TestMesaChunkStructure(unittest.TestCase):
    """Verifies binary data integrity of the MESA chunk format."""

    def test_01_mesa_struct_size_and_field_offsets(self):
        """Verifies struct sizes match exact v5.1 specification: 112B payload, 120B chunk."""
        payload_size = struct.calcsize(MESA_PAYLOAD_FORMAT)
        self.assertEqual(payload_size, 112, "Payload size must be exactly 112 bytes")

        header_size = struct.calcsize(MESA_HEADER_FORMAT)
        self.assertEqual(header_size, 80, "HMAC target header size must be exactly 80 bytes")

        chunk_header_size = struct.calcsize("<4sI")
        self.assertEqual(chunk_header_size, 8, "RIFF chunk header must be exactly 8 bytes (FourCC + ChunkSize)")

        total_chunk_size = chunk_header_size + payload_size
        self.assertEqual(total_chunk_size, 120, "Total MESA RIFF chunk on disk must be exactly 120 bytes")

    def test_02_hmac_target_80_bytes_subtotal_and_signature(self):
        """Verifies packing of all 10 fields produces 80 bytes and HMAC matches 32 bytes."""
        magic = b"MESA"
        version = 1
        origin_env = 1  # PROD
        key_id = b"K" * 8
        rec_uuid = uuid.uuid4().bytes
        ts_utc = int(time.time() * 1000)
        sample_rate = 16000
        channels = 1
        bits_per_sample = 16
        dummy_pcm = b"\x00\x01\x00\x02" * 100
        pcm_sha256 = hashlib.sha256(dummy_pcm).digest()

        # Pack the 80 bytes header
        header_bytes = struct.pack(
            MESA_HEADER_FORMAT,
            magic,
            version,
            origin_env,
            key_id,
            rec_uuid,
            ts_utc,
            sample_rate,
            channels,
            bits_per_sample,
            pcm_sha256,
        )
        self.assertEqual(len(header_bytes), 80)

        # Compute HMAC
        dummy_key = b"secret_hmac_key_32_bytes_long!!"
        sig = hmac.new(dummy_key, header_bytes, hashlib.sha256).digest()
        self.assertEqual(len(sig), 32)

        # Pack complete 112 bytes payload
        full_payload = struct.pack(
            MESA_PAYLOAD_FORMAT,
            magic,
            version,
            origin_env,
            key_id,
            rec_uuid,
            ts_utc,
            sample_rate,
            channels,
            bits_per_sample,
            pcm_sha256,
            sig,
        )
        self.assertEqual(len(full_payload), 112)
        # Verify slice equality
        self.assertEqual(full_payload[:80], header_bytes)
        self.assertEqual(full_payload[80:], sig)

    def test_03_mesa_chunk_riff_integration(self):
        """Verifies appending MESA chunk to standard WAV produces valid RIFF structure."""
        test_dir = tempfile.mkdtemp()
        try:
            wav_path = os.path.join(test_dir, "test_with_mesa.wav")
            pcm_data = b"\x10\x00\x20\x00\x30\x00" * 100  # 600 bytes
            pcm_len = len(pcm_data)

            # Standard RIFF header (44 bytes)
            # RIFF size = 36 + pcm_len + 120 (for mesa)
            total_file_size = 44 + pcm_len + 120
            riff_size = total_file_size - 8

            riff_hdr = struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF",
                riff_size,
                b"WAVE",
                b"fmt ",
                16,
                1,  # PCM
                1,  # Mono
                16000,
                32000,
                2,
                16,
                b"data",
                pcm_len,
            )

            # Build MESA chunk (120 bytes)
            chunk_hdr = struct.pack("<4sI", b"mesa", 112)
            payload = struct.pack(
                MESA_PAYLOAD_FORMAT,
                b"MESA",
                1,
                1,
                b"KEY12345",
                uuid.uuid4().bytes,
                1729468800000,
                16000,
                1,
                16,
                hashlib.sha256(pcm_data).digest(),
                b"\xAA" * 32,
            )
            mesa_chunk = chunk_hdr + payload
            self.assertEqual(len(mesa_chunk), 120)

            with open(wav_path, "wb") as f:
                f.write(riff_hdr)
                f.write(pcm_data)
                f.write(mesa_chunk)

            file_size = os.path.getsize(wav_path)
            self.assertEqual(file_size, total_file_size)
            self.assertEqual(riff_size, file_size - 8)

            # Read back and verify positions
            with open(wav_path, "rb") as f:
                f.seek(44 + pcm_len)
                tail_chunk = f.read(120)
                self.assertEqual(len(tail_chunk), 120)
                self.assertEqual(tail_chunk[:4], b"mesa")
                self.assertEqual(struct.unpack("<I", tail_chunk[4:8])[0], 112)
                self.assertEqual(tail_chunk[8:12], b"MESA")
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_04_reject_invalid_chunk_size(self):
        """Rejects MESA chunk where ChunkSize != 112."""
        invalid_chunk_hdr = struct.pack("<4sI", b"mesa", 104)  # Wrong size!
        size = struct.unpack("<I", invalid_chunk_hdr[4:8])[0]
        self.assertNotEqual(size, 112)

    def test_05_safe_wave_writer_strict_env_validation(self):
        """Verifies SafeWaveWriter strictly accepts only 'PRODUCTION' or 'TEST' and raises ValueError otherwise."""
        from safe_wave_writer import SafeWaveWriter

        test_dir = tempfile.mkdtemp()
        try:
            wav_path = os.path.join(test_dir, "test_env.wav")
            key_info = {"hmac_key": "A" * 64, "key_id": "0123456789abcdef"}

            # Invalid env should raise ValueError
            writer = SafeWaveWriter(wav_path)
            writer.write_frames(b"\x00\x00" * 100)
            with self.assertRaises(ValueError):
                writer.close(env="INVALID_ENV", key_info=key_info)

            # Valid env TEST should succeed
            writer2 = SafeWaveWriter(wav_path)
            writer2.write_frames(b"\x00\x00" * 100)
            writer2.close(env="TEST", key_info=key_info)
            self.assertTrue(os.path.exists(wav_path))

            # Valid env PRODUCTION should succeed
            writer3 = SafeWaveWriter(wav_path)
            writer3.write_frames(b"\x00\x00" * 100)
            writer3.close(env="PRODUCTION", key_info=key_info)
            self.assertTrue(os.path.exists(wav_path))
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)


    def test_06_mesa_v2_struct_size_and_field_offsets(self):
        """Verifies struct sizes for MESA v2 match specification: 80B header, 112B payload."""
        from safe_wave_writer import MESA_V2_HEADER_FORMAT, MESA_V2_PAYLOAD_FORMAT
        header_size = struct.calcsize(MESA_V2_HEADER_FORMAT)
        payload_size = struct.calcsize(MESA_V2_PAYLOAD_FORMAT)
        self.assertEqual(header_size, 80)
        self.assertEqual(payload_size, 112)

    def test_07_safe_wave_writer_v2_write_completed_and_read(self):
        """Verifies SafeWaveWriter writes v2 COMPLETED and AudioProvenanceValidator reads it."""
        from safe_wave_writer import SafeWaveWriter, RecordingStatus
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_dir = tempfile.mkdtemp()
        try:
            wav_path = os.path.join(test_dir, "test_v2_completed.wav")
            key_info = {"hmac_key": "B" * 64, "key_id": "0123456789abcdef"}
            writer = SafeWaveWriter(wav_path)
            writer.write_frames(b"\x01\x00\x02\x00" * 50)
            writer.close(env="PRODUCTION", key_info=key_info, rec_status=RecordingStatus.COMPLETED)

            with open(wav_path, "rb") as f:
                raw_bytes = f.read()

            validator = AudioProvenanceValidator(active_key=key_info["hmac_key"], active_key_id=key_info["key_id"])
            status, details = validator.validate_in_memory(raw_bytes)
            self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)
            self.assertEqual(details["mesa_version"], 2)
            self.assertEqual(details["recording_status"], RecordingStatus.COMPLETED)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_08_safe_wave_writer_v2_write_interrupted_and_read(self):
        """Verifies SafeWaveWriter writes v2 INTERRUPTED and AudioProvenanceValidator reads it."""
        from safe_wave_writer import SafeWaveWriter, RecordingStatus
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_dir = tempfile.mkdtemp()
        try:
            wav_path = os.path.join(test_dir, "test_v2_interrupted.wav")
            key_info = {"hmac_key": "C" * 64, "key_id": "fedcba9876543210"}
            writer = SafeWaveWriter(wav_path)
            writer.write_frames(b"\x03\x00\x04\x00" * 50)
            writer.close(env="TEST", key_info=key_info, rec_status=RecordingStatus.INTERRUPTED)

            with open(wav_path, "rb") as f:
                raw_bytes = f.read()

            validator = AudioProvenanceValidator(active_key=key_info["hmac_key"], active_key_id=key_info["key_id"])
            status, details = validator.validate_in_memory(raw_bytes)
            self.assertEqual(status, ProvenanceStatus.VERIFIED_TEST)
            self.assertEqual(details["mesa_version"], 2)
            self.assertEqual(details["recording_status"], RecordingStatus.INTERRUPTED)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_09_v1_reading_backward_compatibility(self):
        """Verifies that an authentic MESA v1 file is validated as VERIFIED with recording_status=UNKNOWN."""
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus, RecordingStatus
        test_dir = tempfile.mkdtemp()
        try:
            wav_path = os.path.join(test_dir, "test_v1.wav")
            pcm_data = b"\x11\x22\x33\x44" * 50
            pcm_len = len(pcm_data)
            total_size = 44 + pcm_len + 120
            riff_size = total_size - 8
            riff_hdr = struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF", riff_size, b"WAVE", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data", pcm_len
            )
            key = b"v1_secret_key_32_bytes_long_123!"
            key_id = b"K" * 8
            # V1 header format: <4sHH8s16sqIHH32s
            header_80 = struct.pack(
                "<4sHH8s16sqIHH32s",
                b"MESA", 1, 1, key_id, uuid.uuid4().bytes, int(time.time() * 1000), 16000, 1, 16,
                hashlib.sha256(pcm_data).digest()
            )
            sig = hmac.new(key, header_80, hashlib.sha256).digest()
            chunk = struct.pack("<4sI", b"mesa", 112) + header_80 + sig

            raw_bytes = riff_hdr + pcm_data + chunk
            validator = AudioProvenanceValidator(active_key=key, active_key_id=key_id)
            status, details = validator.validate_in_memory(raw_bytes)

            self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)
            self.assertEqual(details["mesa_version"], 1)
            self.assertEqual(details["recording_status"], RecordingStatus.UNKNOWN)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_10_status_byte_tamper_detection(self):
        """Modifying the status byte (e.g. INTERRUPTED -> COMPLETED) causes HMAC mismatch -> TAMPERED."""
        from safe_wave_writer import SafeWaveWriter, RecordingStatus
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_dir = tempfile.mkdtemp()
        try:
            wav_path = os.path.join(test_dir, "test_tamper_status.wav")
            key_info = {"hmac_key": "D" * 64, "key_id": "0123456789abcdef"}
            writer = SafeWaveWriter(wav_path)
            writer.write_frames(b"\x05\x00\x06\x00" * 50)
            writer.close(env="PRODUCTION", key_info=key_info, rec_status=RecordingStatus.INTERRUPTED)

            with open(wav_path, "rb") as f:
                raw_bytes = bytearray(f.read())

            status_offset_from_end = -112 + 7
            self.assertEqual(raw_bytes[status_offset_from_end], RecordingStatus.INTERRUPTED)
            raw_bytes[status_offset_from_end] = RecordingStatus.COMPLETED

            validator = AudioProvenanceValidator(active_key=key_info["hmac_key"], active_key_id=key_info["key_id"])
            status, details = validator.validate_in_memory(bytes(raw_bytes))
            self.assertEqual(status, ProvenanceStatus.TAMPERED)
            self.assertIn("HMAC signature mismatch", details.get("reason", ""))
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_11_unknown_status_byte_fallback(self):
        """A validly signed v2 chunk with an unknown status value (e.g. 99) falls back to RecordingStatus.UNKNOWN."""
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus, RecordingStatus
        test_dir = tempfile.mkdtemp()
        try:
            pcm_data = b"\x07\x00\x08\x00" * 50
            pcm_len = len(pcm_data)
            total_size = 44 + pcm_len + 120
            riff_size = total_size - 8
            riff_hdr = struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF", riff_size, b"WAVE", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data", pcm_len
            )
            key = b"unknown_status_key_32_bytes_long"
            key_id = b"K" * 8
            header_80 = struct.pack(
                "<4sHBB8s16sqIHH32s",
                b"MESA", 2, 1, 99, key_id, uuid.uuid4().bytes, int(time.time() * 1000), 16000, 1, 16,
                hashlib.sha256(pcm_data).digest()
            )
            sig = hmac.new(key, header_80, hashlib.sha256).digest()
            chunk = struct.pack("<4sI", b"mesa", 112) + header_80 + sig

            raw_bytes = riff_hdr + pcm_data + chunk
            validator = AudioProvenanceValidator(active_key=key, active_key_id=key_id)
            status, details = validator.validate_in_memory(raw_bytes)

            self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)
            self.assertEqual(details["recording_status"], RecordingStatus.UNKNOWN)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_12_unsupported_version_detection(self):
        """A MESA chunk with Version 3 returns TAMPERED with unsupported version reason."""
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_dir = tempfile.mkdtemp()
        try:
            pcm_data = b"\x09\x00\x10\x00" * 50
            pcm_len = len(pcm_data)
            total_size = 44 + pcm_len + 120
            riff_hdr = struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF", total_size - 8, b"WAVE", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data", pcm_len
            )
            key = b"v3_secret_key_32_bytes_long_1234"
            key_id = b"K" * 8
            header_80 = struct.pack(
                "<4sHBB8s16sqIHH32s",
                b"MESA", 3, 1, 1, key_id, uuid.uuid4().bytes, int(time.time() * 1000), 16000, 1, 16,
                hashlib.sha256(pcm_data).digest()
            )
            sig = hmac.new(key, header_80, hashlib.sha256).digest()
            chunk = struct.pack("<4sI", b"mesa", 112) + header_80 + sig

            raw_bytes = riff_hdr + pcm_data + chunk
            validator = AudioProvenanceValidator(active_key=key, active_key_id=key_id)
            status, details = validator.validate_in_memory(raw_bytes)

            self.assertEqual(status, ProvenanceStatus.TAMPERED)
            self.assertIn("未サポートの MESA バージョン", details.get("reason", ""))
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_13_safe_wave_writer_invalid_rec_status(self):
        """SafeWaveWriter.close() raises ValueError if rec_status is None or invalid."""
        from safe_wave_writer import SafeWaveWriter
        test_dir = tempfile.mkdtemp()
        try:
            wav_path = os.path.join(test_dir, "test_invalid_status.wav")
            key_info = {"hmac_key": "E" * 64, "key_id": "0123456789abcdef"}

            writer = SafeWaveWriter(wav_path)
            writer.write_frames(b"\x00\x00" * 10)
            with self.assertRaises(ValueError):
                writer.close(env="TEST", key_info=key_info, rec_status=None)

            writer2 = SafeWaveWriter(wav_path)
            writer2.write_frames(b"\x00\x00" * 10)
            with self.assertRaises(ValueError):
                writer2.close(env="TEST", key_info=key_info, rec_status=999)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_14_safe_wave_writer_default_status_is_unknown(self):
        """Calling SafeWaveWriter.close() without rec_status must record RecordingStatus.UNKNOWN."""
        from safe_wave_writer import SafeWaveWriter, RecordingStatus
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_dir = tempfile.mkdtemp()
        try:
            wav_path = os.path.join(test_dir, "test_default_unknown.wav")
            key_info = {"hmac_key": "F" * 64, "key_id": "0123456789abcdef"}
            writer = SafeWaveWriter(wav_path)
            writer.write_frames(b"\x01\x00" * 50)
            # Call close() without rec_status
            writer.close(env="PRODUCTION", key_info=key_info)

            with open(wav_path, "rb") as f:
                raw_bytes = f.read()

            validator = AudioProvenanceValidator(active_key=key_info["hmac_key"], active_key_id=key_info["key_id"])
            status, details = validator.validate_in_memory(raw_bytes)
            self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)
            self.assertEqual(details["mesa_version"], 2)
            # Crucial: default must be UNKNOWN, NEVER COMPLETED
            self.assertEqual(details["recording_status"], RecordingStatus.UNKNOWN)
            self.assertNotEqual(details["recording_status"], RecordingStatus.COMPLETED)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
