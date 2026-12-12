import os
import sys
import time
import math
import wave
import struct
import tempfile
import shutil
import unittest
from unittest.mock import MagicMock, patch

# Ensure truststore is injected into ssl
import truststore
truststore.inject_into_ssl()

from tests.test_opusenc_standalone import encode_wav_to_opus_safe, DLL_DIR
import numpy as np

# Specification constants
from size_validator import (
    validate_audio_transmission_size,
    INTERNAL_HTTP_PAYLOAD_CEILING_BYTES,
    MAX_RAW_OPUS_FILE_BYTES
)

class AudioSizeExceededError(ValueError):
    """Raised when compressed Opus file exceeds the designated transmission threshold."""
    pass

class AudioConversionError(RuntimeError):
    """Raised when audio conversion to Ogg Opus fails."""
    pass

class HeadlessAudioPipeline:
    def __init__(
        self,
        temp_dir: str,
        records_dir: str,
        max_opus_bytes: int = MAX_RAW_OPUS_FILE_BYTES,
        max_payload_ceiling: int = INTERNAL_HTTP_PAYLOAD_CEILING_BYTES,
        env: str = "TEST"
    ):
        self.temp_dir = temp_dir
        self.records_dir = records_dir
        self.max_opus_bytes = max_opus_bytes
        self.max_payload_ceiling = max_payload_ceiling
        self.env = env # "TEST" or "PRODUCTION"
        os.makedirs(self.temp_dir, exist_ok=True)
        os.makedirs(self.records_dir, exist_ok=True)

    def write_safe_wav(self, filename: str, duration_sec: float, sample_rate: int = 16000, channels: int = 1) -> str:
        """Simulates SafeWaveWriter recording output into records_dir."""
        out_path = os.path.join(self.records_dir, filename)
        num_frames = int(sample_rate * duration_sec)
        with wave.open(out_path, "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            t = np.linspace(0, duration_sec, num_frames, endpoint=False)
            sine_wave = (np.sin(2 * np.pi * 440 * t) * 16383).astype(np.int16)
            if channels == 1:
                wf.writeframes(sine_wave.tobytes())
            else:
                stereo = np.column_stack((sine_wave, sine_wave))
                wf.writeframes(stereo.tobytes())
        return out_path

    def convert_to_opus_unified(self, wav_path: str, prompt_text: str = "") -> tuple[bytes, str]:
        """
        UNIFIED SPECIFICATION:
        - ALL audio is converted to Ogg Opus before transmission.
        - NEVER falls back to direct WAV transmission.
        - Input WAV is strictly read-only; never overwritten or deleted.
        - Enforces size limit threshold via size_validator.
        Returns: (opus_bytes, temp_opus_path)
        """
        if not os.path.exists(wav_path):
            raise FileNotFoundError(f"Source WAV not found: {wav_path}")

        temp_opus = os.path.join(self.temp_dir, f"transient_{os.path.splitext(os.path.basename(wav_path))[0]}.opus")

        try:
            encode_wav_to_opus_safe(wav_path, temp_opus)
        except Exception as e:
            if os.path.exists(temp_opus):
                try:
                    os.remove(temp_opus)
                except Exception:
                    pass
            raise AudioConversionError(f"Ogg Opus conversion failed: {e}") from e

        # Validate size threshold via size_validator
        opus_size = os.path.getsize(temp_opus)
        is_valid, reason, estimated_payload = validate_audio_transmission_size(
            opus_bytes_len=opus_size,
            prompt_text=prompt_text,
            max_payload_ceiling=self.max_payload_ceiling,
            max_raw_opus_ceiling=self.max_opus_bytes
        )

        if not is_valid:
            try:
                os.remove(temp_opus)
            except Exception:
                pass
            raise AudioSizeExceededError(reason)

        with open(temp_opus, "rb") as f:
            opus_bytes = f.read()

        return opus_bytes, temp_opus

    def send_to_gemini(
        self,
        wav_path: str,
        client,
        model: str,
        prompt: str = "Analyze audio",
        is_external_audio: bool = False
    ) -> dict:
        """
        End-to-end send pipeline:
        1. Always convert to Ogg Opus (MIME type 'audio/ogg').
        2. Size limit check.
        3. Transmit via google-genai client.
        4. Guarantee source WAV retention on failure / cancellation.
        5. Purge internal recording WAV ONLY in PRODUCTION mode on success.
        """
        temp_opus = None
        try:
            opus_bytes, temp_opus = self.convert_to_opus_unified(wav_path, prompt_text=prompt)
            
            from google.genai import types
            part = types.Part.from_bytes(data=opus_bytes, mime_type="audio/ogg")
            response = client.models.generate_content(
                model=model,
                contents=[part, prompt]
            )

            # Success condition
            res_text = response.text if hasattr(response, "text") else ""

            # Retention policy on success:
            # - External audio: NEVER delete
            # - TEST: keep in records/
            # - PRODUCTION: auto-purge internal recording
            if self.env == "PRODUCTION" and not is_external_audio:
                if os.path.exists(wav_path):
                    try:
                        os.remove(wav_path)
                    except Exception:
                        pass

            return {
                "success": True,
                "mime_type": "audio/ogg",
                "bytes_sent": len(opus_bytes),
                "text": res_text,
                "source_retained": os.path.exists(wav_path)
            }

        except Exception as e:
            # On ANY error, original WAV must remain 100% retained
            return {
                "success": False,
                "error": str(e),
                "error_type": type(e).__name__,
                "mime_type": "audio/ogg",
                "source_retained": os.path.exists(wav_path)
            }
        finally:
            # Clean up transient Opus file
            if temp_opus and os.path.exists(temp_opus):
                try:
                    os.remove(temp_opus)
                except Exception:
                    pass


class TestHeadlessUnifiedIntegration(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.records_dir = os.path.join(self.test_dir, "records")
        self.temp_dir = os.path.join(self.test_dir, "Temp")
        self.pipeline = HeadlessAudioPipeline(
            temp_dir=self.temp_dir,
            records_dir=self.records_dir,
            max_opus_bytes=50_000, # 50 KB threshold for testing size exceeding logic
            env="TEST"
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_all_audio_converted_to_opus(self):
        """NEW SPEC: Even small 1-second audio is converted to Ogg Opus (audio/ogg). No direct WAV."""
        wav_path = self.pipeline.write_safe_wav("tiny_1s.wav", duration_sec=1.0, sample_rate=16000, channels=1)
        with open(wav_path, "rb") as f:
            orig_wav_bytes = f.read()

        opus_bytes, temp_path = self.pipeline.convert_to_opus_unified(wav_path)

        # 1. Output must be Ogg Opus
        self.assertEqual(opus_bytes[:4], b"OggS")
        self.assertIn(b"OpusHead", opus_bytes[:128])
        # 2. Input WAV must not be touched or altered
        with open(wav_path, "rb") as f:
            self.assertEqual(f.read(), orig_wav_bytes)
        # 3. Clean up
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)

    def test_size_limit_exceeded_aborts_cleanly(self):
        """When compressed Opus exceeds threshold, aborts with AudioSizeExceededError and retains WAV."""
        # 10 seconds of 16kHz mono = ~75KB Opus > 50KB test threshold
        wav_path = self.pipeline.write_safe_wav("exceeds_threshold.wav", duration_sec=10.0, sample_rate=16000, channels=1)
        with open(wav_path, "rb") as f:
            orig_wav_bytes = f.read()

        mock_client = MagicMock()
        result = self.pipeline.send_to_gemini(
            wav_path=wav_path,
            client=mock_client,
            model="gemini-2.5-flash"
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "AudioSizeExceededError")
        self.assertTrue(result["source_retained"])
        self.assertTrue(os.path.exists(wav_path))
        with open(wav_path, "rb") as f:
            self.assertEqual(f.read(), orig_wav_bytes)
        mock_client.models.generate_content.assert_not_called()

    def test_corrupted_wav_conversion_failure_retention(self):
        """Corrupted WAV causes conversion failure; original file is untouched and no leak occurs."""
        corrupted_wav = os.path.join(self.records_dir, "broken.wav")
        with open(corrupted_wav, "wb") as f:
            f.write(b"RIFF\x20\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\xff\xff\xff\x7f")

        mock_client = MagicMock()
        result = self.pipeline.send_to_gemini(
            wav_path=corrupted_wav,
            client=mock_client,
            model="gemini-2.5-flash"
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "AudioConversionError")
        self.assertTrue(result["source_retained"])
        self.assertTrue(os.path.exists(corrupted_wav))
        # Temp dir has no lingering files
        self.assertEqual(len(os.listdir(self.temp_dir)), 0)

    def test_network_failure_and_cancellation_retention(self):
        """Network error or timeout strictly preserves original recording in records/."""
        wav_path = self.pipeline.write_safe_wav("patient_vital_audio.wav", duration_sec=2.0)
        with open(wav_path, "rb") as f:
            orig_wav_bytes = f.read()

        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = TimeoutError("API Gateway Timeout")

        result = self.pipeline.send_to_gemini(
            wav_path=wav_path,
            client=mock_client,
            model="gemini-2.5-flash"
        )

        self.assertFalse(result["success"])
        self.assertTrue(result["source_retained"])
        self.assertTrue(os.path.exists(wav_path))
        with open(wav_path, "rb") as f:
            self.assertEqual(f.read(), orig_wav_bytes)
        self.assertEqual(len(os.listdir(self.temp_dir)), 0)

    def test_production_vs_test_retention_policy(self):
        """In PROD, internal audio is purged on success; in TEST, audio is kept."""
        # 1. TEST mode
        wav_test = self.pipeline.write_safe_wav("test_run.wav", duration_sec=2.0)
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value.text = "SOAP draft created"

        res_test = self.pipeline.send_to_gemini(wav_path=wav_test, client=mock_client, model="gemini-2.5-flash")
        self.assertTrue(res_test["success"])
        self.assertTrue(os.path.exists(wav_test), "TEST audio must be kept after success")

        # 2. PRODUCTION mode
        prod_pipeline = HeadlessAudioPipeline(
            temp_dir=self.temp_dir,
            records_dir=self.records_dir,
            max_opus_bytes=500_000,
            env="PRODUCTION"
        )
        wav_prod = prod_pipeline.write_safe_wav("prod_run.wav", duration_sec=2.0)
        res_prod = prod_pipeline.send_to_gemini(wav_path=wav_prod, client=mock_client, model="gemini-2.5-flash")
        self.assertTrue(res_prod["success"])
        self.assertFalse(os.path.exists(wav_prod), "PROD internal audio must be purged after verified success")

        # 3. PRODUCTION with external audio (must never be purged)
        wav_ext = prod_pipeline.write_safe_wav("external_file.wav", duration_sec=2.0)
        res_ext = prod_pipeline.send_to_gemini(wav_path=wav_ext, client=mock_client, model="gemini-2.5-flash", is_external_audio=True)
        self.assertTrue(res_ext["success"])
        self.assertTrue(os.path.exists(wav_ext), "External audio must NEVER be purged in PROD")

    def test_live_vertex_ai_unified_opus(self):
        """End-to-end live test verifying Vertex AI (ADC / asia-northeast1) with unified Opus transmission."""
        if os.environ.get("MESA_RUN_LIVE_VERTEX_AI_TESTS") != "1":
            self.skipTest("Live Vertex AI integration test disabled (set MESA_RUN_LIVE_VERTEX_AI_TESTS=1 to run)")

        try:
            from google import genai
            client = genai.Client(vertexai=True, project="project-feca85e3-dfd5-4bb5-942", location="asia-northeast1")
        except Exception as e:
            self.skipTest(f"Vertex AI ADC not available: {e}")

        # Set realistic size limit for live test
        self.pipeline.max_opus_bytes = MAX_RAW_OPUS_FILE_BYTES
        wav_path = self.pipeline.write_safe_wav("live_unified.wav", duration_sec=2.0)

        result = self.pipeline.send_to_gemini(
            wav_path=wav_path,
            client=client,
            model="gemini-3.5-flash",
            prompt="Reply with exactly 'OPUS_OK' if you hear this tone."
        )

        if not result["success"] and "429" in str(result.get("error")):
            self.skipTest(f"Vertex AI API rate limit (429 RESOURCE_EXHAUSTED): {result.get('error')}")
        self.assertTrue(result["success"], f"Live Vertex AI failed: {result.get('error')}")
        self.assertEqual(result["mime_type"], "audio/ogg")
        self.assertTrue(result["source_retained"])
        print(f"\n[Vertex AI Live Unified Opus Response]: {result['text'].strip()}")

if __name__ == "__main__":
    unittest.main()
