import math

# MeSA Internal Transmission Size Specification Constants
# NOTE: These are MeSA internal safety ceilings, NOT to be confused with Google's formal service quotas.
INTERNAL_HTTP_PAYLOAD_CEILING_BYTES = 20_000_000 # 20 MB (decimal, 20,000,000 bytes)
JSON_AND_PROMPT_SAFETY_MARGIN_BYTES = 262_144    # 256 KiB buffer for JSON syntax, prompts, headers

# Mathematical derivation:
# Base64 string length for N binary bytes = 4 * ceil(N / 3)
# To ensure: Base64_length + Margin <= INTERNAL_HTTP_PAYLOAD_CEILING_BYTES
# 4 * ceil(N / 3) <= 20,000,000 - 262,144 = 19,737,856 bytes
# ceil(N / 3) <= 4,934,464 => N <= 14,803,392 bytes.
# We establish a conservative raw Opus file limit of 14,000,000 bytes (14 MB),
# which provides ~1.2 MB of safety cushion below the 20 MB HTTP payload limit.
MAX_RAW_OPUS_FILE_BYTES = 14_000_000 # 14 MB (14,000,000 bytes)

def calculate_base64_encoded_size(raw_bytes_len: int) -> int:
    """Calculates exact byte length of Base64 ASCII string for given raw binary length."""
    if raw_bytes_len <= 0:
        return 0
    return 4 * ((raw_bytes_len + 2) // 3)

def estimate_total_request_payload_size(opus_bytes_len: int, prompt_text: str = "", extra_json_overhead: int = 2048) -> int:
    """
    Estimates total HTTP POST JSON payload size:
    - Base64 string representation of Opus audio
    - UTF-8 byte length of prompt text
    - JSON structural overhead (keys, formatting, content type wrappers)
    """
    b64_len = calculate_base64_encoded_size(opus_bytes_len)
    prompt_bytes_len = len(prompt_text.encode("utf-8")) if prompt_text else 0
    return b64_len + prompt_bytes_len + extra_json_overhead

def validate_audio_transmission_size(
    opus_bytes_len: int,
    prompt_text: str = "",
    max_payload_ceiling: int = INTERNAL_HTTP_PAYLOAD_CEILING_BYTES,
    max_raw_opus_ceiling: int = MAX_RAW_OPUS_FILE_BYTES
) -> tuple[bool, str, int]:
    """
    Validates whether an audio transmission request stays safely within MeSA internal limits.
    Returns:
        (is_allowed: bool, reason: str, estimated_payload_bytes: int)
    """
    if opus_bytes_len <= 0:
        return False, "Audio data is empty (0 bytes).", 0

    estimated_payload = estimate_total_request_payload_size(opus_bytes_len, prompt_text)

    # 1. Check raw Opus file threshold
    if opus_bytes_len > max_raw_opus_ceiling:
        return (
            False,
            f"圧縮後音声サイズ ({opus_bytes_len:,} bytes) が内部上限 ({max_raw_opus_ceiling:,} bytes) を超過しています。"
            f"通信を中止し、元の録音音声を保護しました。",
            estimated_payload
        )

    # 2. Check estimated total HTTP payload threshold
    if estimated_payload > max_payload_ceiling:
        return (
            False,
            f"推定リクエスト総容量 ({estimated_payload:,} bytes) がHTTPペイロード上限 ({max_payload_ceiling:,} bytes) を超過しています。"
            f"通信を中止し、元の録音音声を保護しました。",
            estimated_payload
        )

    return True, "OK", estimated_payload
