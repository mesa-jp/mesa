"""MeSA AI Provider 抽象化パッケージ（Phase 2A 基盤）。

既存の単一送信型（Google AI Studio / Vertex AI）に加え、
2段階 ZDR 型（AmiVoice + Amazon Bedrock）、将来の拠点内 LAN オンプレミス型
（OpenAI 互換 STT + LLM）、および院内ゲートウェイ型（MeSArver）を
共通インターフェースで差し替え可能にするためのパッケージ。
"""

from providers.amivoice_stt import (
    AMIVOICE_NOLOG_URL,
    DEFAULT_AMIVOICE_ENGINE,
    AmiVoiceSttProvider,
    build_amivoice_multipart_body,
    classify_amivoice_http_error,
    convert_dictionary_to_profile_words,
    format_amivoice_transcript,
)
from providers.base import (
    LlmProvider,
    LlmResult,
    PipelineType,
    ProgressCallback,
    ProviderApiError,
    SoapGenerationRequest,
    SoapProvider,
    SttProvider,
    SttResult,
    UtteranceSegment,
)
from providers.bedrock_llm import (
    BEDROCK_ALLOWED_REGIONS,
    DEFAULT_BEDROCK_MODEL,
    DEFAULT_BEDROCK_REGION,
    BedrockLlmProvider,
    classify_bedrock_http_error,
)
from providers.credentials import (
    CredentialSlot,
    ProfileCredentialStore,
)
from providers.gemini_provider import (
    GeminiSoapProvider,
    run_gemini_audio_inference,
)
from providers.timestamp_mapper import (
    TimestampMappingResult,
    build_timestamp_prompt_instruction,
    format_ms_to_timestamp,
    format_numbered_transcript,
    has_usable_timestamps,
    map_utterance_refs_to_timestamps,
    strip_timestamps_for_clipboard,
)
from providers.two_stage import (
    TwoStageSoapProvider,
    adapt_system_instruction_for_transcript,
    adapt_user_prompt_for_transcript,
)

__all__ = [
    "AMIVOICE_NOLOG_URL",
    "AmiVoiceSttProvider",
    "BEDROCK_ALLOWED_REGIONS",
    "BedrockLlmProvider",
    "CredentialSlot",
    "DEFAULT_AMIVOICE_ENGINE",
    "DEFAULT_BEDROCK_MODEL",
    "DEFAULT_BEDROCK_REGION",
    "GeminiSoapProvider",
    "LlmProvider",
    "LlmResult",
    "PipelineType",
    "ProfileCredentialStore",
    "ProgressCallback",
    "ProviderApiError",
    "SoapGenerationRequest",
    "SoapProvider",
    "SttProvider",
    "SttResult",
    "TimestampMappingResult",
    "TwoStageSoapProvider",
    "UtteranceSegment",
    "adapt_system_instruction_for_transcript",
    "adapt_user_prompt_for_transcript",
    "build_amivoice_multipart_body",
    "build_timestamp_prompt_instruction",
    "classify_amivoice_http_error",
    "classify_bedrock_http_error",
    "convert_dictionary_to_profile_words",
    "format_amivoice_transcript",
    "format_ms_to_timestamp",
    "format_numbered_transcript",
    "has_usable_timestamps",
    "map_utterance_refs_to_timestamps",
    "run_gemini_audio_inference",
    "strip_timestamps_for_clipboard",
]
