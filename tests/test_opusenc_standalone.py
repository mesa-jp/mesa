import os
import sys
import math
import struct
import wave
import tempfile
import shutil
import unittest
import ctypes

# Setup DLL directory
_CANDIDATE_DLL_DIRS = [
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "lib")),
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scratch", "opus_test", "pyogg")),
]
DLL_DIR = next((d for d in _CANDIDATE_DLL_DIRS if os.path.exists(os.path.join(d, "opusenc.dll"))), _CANDIDATE_DLL_DIRS[0])
if hasattr(os, "add_dll_directory") and os.path.exists(DLL_DIR):
    os.add_dll_directory(DLL_DIR)

libogg = ctypes.CDLL(os.path.join(DLL_DIR, "libogg.dll"))
libopus = ctypes.CDLL(os.path.join(DLL_DIR, "opus.dll"))
libopusenc = ctypes.CDLL(os.path.join(DLL_DIR, "opusenc.dll"))

class OpeComments(ctypes.Structure): pass
class OpeEncoder(ctypes.Structure): pass

OpeComments_p = ctypes.POINTER(OpeComments)
OpeEncoder_p = ctypes.POINTER(OpeEncoder)

libopusenc.ope_comments_create.restype = OpeComments_p
libopusenc.ope_comments_create.argtypes = []

libopusenc.ope_comments_add.restype = ctypes.c_int
libopusenc.ope_comments_add.argtypes = [OpeComments_p, ctypes.c_char_p, ctypes.c_char_p]

libopusenc.ope_comments_destroy.restype = None
libopusenc.ope_comments_destroy.argtypes = [OpeComments_p]

libopusenc.ope_encoder_create_file.restype = OpeEncoder_p
libopusenc.ope_encoder_create_file.argtypes = [ctypes.c_char_p, OpeComments_p, ctypes.c_int32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]

libopusenc.ope_encoder_write.restype = ctypes.c_int
libopusenc.ope_encoder_write.argtypes = [OpeEncoder_p, ctypes.POINTER(ctypes.c_short), ctypes.c_int]

libopusenc.ope_encoder_drain.restype = ctypes.c_int
libopusenc.ope_encoder_drain.argtypes = [OpeEncoder_p]

libopusenc.ope_encoder_destroy.restype = None
libopusenc.ope_encoder_destroy.argtypes = [OpeEncoder_p]

libopusenc.ope_strerror.restype = ctypes.c_char_p
libopusenc.ope_strerror.argtypes = [ctypes.c_int]

def encode_wav_to_opus_safe(wav_path: str, opus_path: str) -> int:
    """
    Safely encodes 16-bit PCM WAV to Ogg Opus using libopusenc v0.2.1.
    Guarantees:
    - Never mutates or deletes the input WAV file.
    - If encoding fails, cleans up any incomplete output file.
    """
    if not os.path.exists(wav_path):
        raise FileNotFoundError(f"Input WAV not found: {wav_path}")
    
    # Read standard WAV header & PCM data via standard library
    with wave.open(wav_path, "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        if sampwidth != 2:
            raise ValueError(f"Only 16-bit PCM WAV is supported, got {sampwidth * 8} bits")
        if channels not in (1, 2):
            raise ValueError(f"Only mono (1) or stereo (2) WAV is supported, got {channels} channels")
        if framerate not in (8000, 12000, 16000, 24000, 48000):
            raise ValueError(f"Unsupported sample rate for Opus encoder: {framerate} Hz")
        raw_pcm = wf.readframes(nframes)

    comments = libopusenc.ope_comments_create()
    libopusenc.ope_comments_add(comments, b"ENCODER", b"MeSA-Permissive-Audio")

    err = ctypes.c_int(0)
    enc = libopusenc.ope_encoder_create_file(
        opus_path.encode("utf-8"),
        comments,
        framerate,
        channels,
        0, # mapping family 0 (mono/stereo)
        ctypes.byref(err)
    )
    if not enc or err.value != 0:
        err_msg = libopusenc.ope_strerror(err.value).decode() if libopusenc.ope_strerror(err.value) else "Unknown"
        libopusenc.ope_comments_destroy(comments)
        raise RuntimeError(f"libopusenc initialization failed (code {err.value}): {err_msg}")

    try:
        total_samples = nframes * channels
        pcm_array = (ctypes.c_short * total_samples).from_buffer_copy(raw_pcm)
        res = libopusenc.ope_encoder_write(enc, pcm_array, nframes)
        if res != 0:
            raise RuntimeError(f"ope_encoder_write failed with error code: {res}")
        libopusenc.ope_encoder_drain(enc)
    except Exception:
        if os.path.exists(opus_path):
            try:
                os.remove(opus_path)
            except Exception:
                pass
        raise
    finally:
        libopusenc.ope_encoder_destroy(enc)
        libopusenc.ope_comments_destroy(comments)

    return os.path.getsize(opus_path)


class TestOpusencStandalone(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _generate_synthetic_wav(self, path: str, duration_sec: float, sample_rate: int = 16000, channels: int = 1):
        num_frames = int(sample_rate * duration_sec)
        with wave.open(path, "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(2) # 16-bit
            wf.setframerate(sample_rate)
            raw = bytearray()
            for i in range(num_frames):
                # 440 Hz tone + harmonics
                t = float(i) / sample_rate
                val = int(16000.0 * (0.6 * math.sin(2.0 * math.pi * 440.0 * t) + 0.3 * math.sin(2.0 * math.pi * 880.0 * t)))
                val = max(-32767, min(32767, val))
                sample_bytes = struct.pack("<h", val)
                for _ in range(channels):
                    raw.extend(sample_bytes)
            wf.writeframes(raw)

    def test_short_audio_conversion(self):
        """2-second 16kHz mono WAV conversion to Ogg Opus."""
        wav_path = os.path.join(self.test_dir, "short_2s.wav")
        opus_path = os.path.join(self.test_dir, "short_2s.opus")
        self._generate_synthetic_wav(wav_path, duration_sec=2.0, sample_rate=16000, channels=1)

        wav_size = os.path.getsize(wav_path)
        self.assertEqual(wav_size, 44 + 2 * 16000 * 2) # header + 64000 bytes

        encoded_size = encode_wav_to_opus_safe(wav_path, opus_path)
        self.assertTrue(os.path.exists(opus_path))
        self.assertGreater(encoded_size, 0)
        self.assertLess(encoded_size, wav_size * 0.3) # At least 70% compression

        # Verify headers
        with open(opus_path, "rb") as f:
            header = f.read(128)
            self.assertEqual(header[:4], b"OggS")
            self.assertIn(b"OpusHead", header)

    def test_30s_audio_conversion(self):
        """30-second 16kHz mono WAV conversion."""
        wav_path = os.path.join(self.test_dir, "test_30s.wav")
        opus_path = os.path.join(self.test_dir, "test_30s.opus")
        self._generate_synthetic_wav(wav_path, duration_sec=30.0, sample_rate=16000, channels=1)

        wav_size = os.path.getsize(wav_path)
        self.assertEqual(wav_size, 44 + 30 * 16000 * 2) # ~960,044 bytes

        encoded_size = encode_wav_to_opus_safe(wav_path, opus_path)
        self.assertTrue(os.path.exists(opus_path))
        # 30s @ default ~64kbps VBR is roughly 200KB - 250KB vs 960KB WAV (~75% reduction)
        self.assertLess(encoded_size, 300000)
        self.assertGreater(encoded_size, 40000)

        # Check Ogg packet structure
        with open(opus_path, "rb") as f:
            data = f.read(512)
            self.assertEqual(data[:4], b"OggS")
            self.assertIn(b"OpusHead", data)
            self.assertIn(b"OpusTags", data)

    def test_multi_minute_audio_conversion(self):
        """120-second (2 minutes) 48kHz stereo WAV conversion."""
        wav_path = os.path.join(self.test_dir, "test_120s.wav")
        opus_path = os.path.join(self.test_dir, "test_120s.opus")
        self._generate_synthetic_wav(wav_path, duration_sec=120.0, sample_rate=48000, channels=2)

        wav_size = os.path.getsize(wav_path)
        # 120s * 48000 frames/s * 2ch * 2bytes = 23,040,000 bytes (~23MB)
        self.assertGreater(wav_size, 23000000)

        import time
        start = time.perf_counter()
        encoded_size = encode_wav_to_opus_safe(wav_path, opus_path)
        elapsed = time.perf_counter() - start

        self.assertTrue(os.path.exists(opus_path))
        # Compression ratio: ~23MB WAV should compress to < 2MB Opus (~90%+ reduction)
        self.assertLess(encoded_size, 2500000)
        print(f"\n[Performance] 120s 48kHz Stereo WAV ({wav_size / (1024*1024):.2f} MB) -> Opus ({encoded_size / 1024:.2f} KB) in {elapsed:.2f}s")

    def test_corrupted_wav_error_handling(self):
        """Ensure corrupted or truncated WAV raises error without touching source file."""
        wav_path = os.path.join(self.test_dir, "corrupted.wav")
        opus_path = os.path.join(self.test_dir, "corrupted.opus")
        
        # Write corrupted WAV (broken chunk)
        with open(wav_path, "wb") as f:
            f.write(b"RIFF\x20\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\xff\xff\xff\x7f")

        with open(wav_path, "rb") as f:
            orig_wav_bytes = f.read()
        
        with self.assertRaises(Exception):
            encode_wav_to_opus_safe(wav_path, opus_path)

        # 1. Source file must remain completely untouched
        with open(wav_path, "rb") as f:
            current_wav_bytes = f.read()
        self.assertEqual(current_wav_bytes, orig_wav_bytes)
        # 2. Incomplete destination file must not linger
        self.assertFalse(os.path.exists(opus_path))

if __name__ == "__main__":
    unittest.main()
