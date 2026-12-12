import unittest
from size_validator import (
    calculate_base64_encoded_size,
    estimate_total_request_payload_size,
    validate_audio_transmission_size,
    INTERNAL_HTTP_PAYLOAD_CEILING_BYTES,
    MAX_RAW_OPUS_FILE_BYTES
)

class TestSizeBoundaryCalculation(unittest.TestCase):
    def test_base64_calculation_accuracy(self):
        """Verify mathematical precision of Base64 expansion."""
        self.assertEqual(calculate_base64_encoded_size(0), 0)
        self.assertEqual(calculate_base64_encoded_size(1), 4)
        self.assertEqual(calculate_base64_encoded_size(2), 4)
        self.assertEqual(calculate_base64_encoded_size(3), 4)
        self.assertEqual(calculate_base64_encoded_size(4), 8)

        # 15,000,000 bytes -> 20,000,000 bytes Base64 string exactly
        self.assertEqual(calculate_base64_encoded_size(15_000_000), 20_000_000)

        # 14,000,000 bytes -> 18,666,668 bytes Base64 string
        self.assertEqual(calculate_base64_encoded_size(14_000_000), 18_666_668)

    def test_boundary_safe_within_limits(self):
        """Values under 14 MB with typical prompt must pass cleanly."""
        # 10 MB audio + 2KB prompt
        is_ok, reason, payload = validate_audio_transmission_size(
            opus_bytes_len=10_000_000,
            prompt_text="診療記録の作成補助指示"
        )
        self.assertTrue(is_ok)
        self.assertEqual(reason, "OK")
        self.assertLess(payload, INTERNAL_HTTP_PAYLOAD_CEILING_BYTES)

        # Exactly 14,000,000 bytes (our conservative ceiling) with short prompt
        is_ok_exact, _, payload_exact = validate_audio_transmission_size(
            opus_bytes_len=MAX_RAW_OPUS_FILE_BYTES,
            prompt_text="短文指示"
        )
        self.assertTrue(is_ok_exact)
        self.assertLess(payload_exact, INTERNAL_HTTP_PAYLOAD_CEILING_BYTES)

    def test_boundary_exceeded_raw_ceiling(self):
        """Values just 1 byte above 14 MB raw ceiling must be rejected."""
        is_ok, reason, _ = validate_audio_transmission_size(
            opus_bytes_len=MAX_RAW_OPUS_FILE_BYTES + 1,
            prompt_text="短文指示"
        )
        self.assertFalse(is_ok)
        self.assertIn("内部上限", reason)
        self.assertIn("保護しました", reason)

    def test_boundary_15mb_raw_rejected(self):
        """15,000,000 bytes raw must be rejected because Base64 alone reaches 20,000,000 bytes."""
        is_ok, reason, payload = validate_audio_transmission_size(
            opus_bytes_len=15_000_000,
            prompt_text="指示"
        )
        self.assertFalse(is_ok)
        self.assertGreater(payload, INTERNAL_HTTP_PAYLOAD_CEILING_BYTES)

    def test_massive_prompt_rejection_boundary(self):
        """If audio is near raw limit (e.g. 13.9 MB) but massive prompt causes total payload to exceed 20MB, must reject."""
        # Audio = 13.5 MB -> Base64 ~ 18.0 MB
        # Prompt = 2.5 MB text -> Total payload > 20 MB
        huge_prompt = "診察メモ " * 500_000 # ~2.5 MB UTF-8 text
        is_ok, reason, payload = validate_audio_transmission_size(
            opus_bytes_len=13_500_000,
            prompt_text=huge_prompt
        )
        self.assertFalse(is_ok)
        self.assertIn("HTTPペイロード上限", reason)

if __name__ == "__main__":
    unittest.main()
