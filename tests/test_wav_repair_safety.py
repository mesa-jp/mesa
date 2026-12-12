"""
Unit Tests for SafeWaveWriter WAV Repair and Header Safety (MeSA v5.1).
Tests crash recovery, verifies that healthy signed WAV files are byte-for-byte unmodified,
and ensures MESA chunks are never swallowed into PCM data.
"""

import unittest
import os
import struct
import tempfile
import shutil
import hashlib

from safe_wave_writer import SafeWaveWriter


def make_standard_riff_header(pcm_len: int, extra_chunk_len: int = 0) -> bytes:
    total_size = 44 + pcm_len + extra_chunk_len
    return struct.pack(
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
        pcm_len,
    )


class TestWavRepairSafety(unittest.TestCase):
    """Verifies SafeWaveWriter repair safety against the v5.1 specification."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_healthy_signed_wav_unmodified_by_repair(self):
        """A healthy signed WAV file must remain 100% byte-for-byte identical after repair_wav_header."""
        pcm = b"\x01\x00\x02\x00" * 100  # 400 bytes
        mesa_chunk = struct.pack("<4sI", b"mesa", 112) + (b"X" * 112)
        riff = make_standard_riff_header(pcm_len=len(pcm), extra_chunk_len=len(mesa_chunk))

        wav_path = os.path.join(self.test_dir, "healthy_signed.wav")
        full_content = riff + pcm + mesa_chunk
        with open(wav_path, "wb") as f:
            f.write(full_content)

        orig_hash = hashlib.sha256(full_content).hexdigest()

        # Run repair
        repaired = SafeWaveWriter.repair_wav_header(wav_path)

        with open(wav_path, "rb") as f:
            new_content = f.read()

        new_hash = hashlib.sha256(new_content).hexdigest()
        self.assertEqual(orig_hash, new_hash, "Healthy signed WAV must NOT be altered by repair")
        # Should return False (no repair was needed)
        self.assertFalse(repaired)

    def test_02_crash_before_close_repaired_preserving_mesa(self):
        """When recording crashed after appending MESA chunk but before header finalization, repair preserves MESA."""
        pcm = b"\x01\x00\x02\x00" * 100  # 400 bytes
        mesa_chunk = struct.pack("<4sI", b"mesa", 112) + (b"MESA" + b"\x00" * 108)

        # Header has 0 data_size (as written at initialization)
        corrupted_hdr = make_standard_riff_header(pcm_len=0, extra_chunk_len=0)

        wav_path = os.path.join(self.test_dir, "crashed_with_mesa.wav")
        with open(wav_path, "wb") as f:
            f.write(corrupted_hdr)
            f.write(pcm)
            f.write(mesa_chunk)

        # Expected PCM size should be: total_size (44 + 400 + 120 = 564) - 44 - 120 = 400
        repaired = SafeWaveWriter.repair_wav_header(wav_path)
        self.assertTrue(repaired)

        with open(wav_path, "rb") as f:
            hdr = f.read(44)
            data_size = struct.unpack("<I", hdr[40:44])[0]
            riff_size = struct.unpack("<I", hdr[4:8])[0]
            f.seek(44 + 400)
            tail = f.read(120)

        self.assertEqual(data_size, 400, "data chunk size must be exactly the PCM size, NOT including MESA")
        self.assertEqual(riff_size, 36 + 400 + 120, "RIFF size must include the 120B MESA chunk")
        self.assertEqual(tail[:4], b"mesa", "MESA chunk must be preserved at tail")

    def test_03_crash_during_recording_standard_wav_repaired(self):
        """When recording crashed before MESA chunk was written, repairs as standard WAV."""
        pcm = b"\x05\x00\x06\x00" * 150  # 600 bytes
        corrupted_hdr = make_standard_riff_header(pcm_len=0, extra_chunk_len=0)

        wav_path = os.path.join(self.test_dir, "crashed_no_mesa.wav")
        with open(wav_path, "wb") as f:
            f.write(corrupted_hdr)
            f.write(pcm)

        repaired = SafeWaveWriter.repair_wav_header(wav_path)
        self.assertTrue(repaired)

        with open(wav_path, "rb") as f:
            hdr = f.read(44)
            data_size = struct.unpack("<I", hdr[40:44])[0]

        self.assertEqual(data_size, 600)

    def test_04_non_mesa_unknown_riff_preserved_without_blind_rewrite(self):
        """Files that do not match MeSA's 44-byte format are not blindly overwritten."""
        wav_path = os.path.join(self.test_dir, "unknown_format.wav")
        # File with irregular header (e.g., 'fmt ' has extra bytes, or non-RIFF)
        weird_content = b"RIFF\x50\x00\x00\x00WAVExxxx\x14\x00\x00\x00" + b"\x00" * 50
        with open(wav_path, "wb") as f:
            f.write(weird_content)

        orig_hash = hashlib.sha256(weird_content).hexdigest()
        repaired = SafeWaveWriter.repair_wav_header(wav_path)

        with open(wav_path, "rb") as f:
            after_content = f.read()

        self.assertFalse(repaired)
        self.assertEqual(orig_hash, hashlib.sha256(after_content).hexdigest(), "Irregular files must be preserved without rewriting")


if __name__ == "__main__":
    unittest.main()
