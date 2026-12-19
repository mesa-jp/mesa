"""MeSA AI Provider 抽象化パッケージ（Phase 2A 基盤）。

既存の単一送信型（Google AI Studio / Vertex AI）に加え、
2段階 ZDR 型（AmiVoice + Amazon Bedrock）、将来の拠点内 LAN オンプレミス型
（OpenAI 互換 STT + LLM）、および院内ゲートウェイ型（MeSArver）を
共通インターフェースで差し替え可能にするためのパッケージ。
"""

from providers.base import (
    LlmProvider,
    LlmResult,
    PipelineType,
    ProgressCallback,
    SoapGenerationRequest,
    SoapProvider,
    SttProvider,
    SttResult,
)
from providers.credentials import (
    CredentialSlot,
    ProfileCredentialStore,
)
from providers.gemini_provider import (
    GeminiSoapProvider,
    run_gemini_audio_inference,
)
from providers.two_stage import (
    TwoStageSoapProvider,
    adapt_system_instruction_for_transcript,
    adapt_user_prompt_for_transcript,
)

__all__ = [
    "CredentialSlot",
    "GeminiSoapProvider",
    "LlmProvider",
    "LlmResult",
    "PipelineType",
    "ProfileCredentialStore",
    "ProgressCallback",
    "SoapGenerationRequest",
    "SoapProvider",
    "SttProvider",
    "SttResult",
    "TwoStageSoapProvider",
    "adapt_system_instruction_for_transcript",
    "adapt_user_prompt_for_transcript",
    "run_gemini_audio_inference",
]
