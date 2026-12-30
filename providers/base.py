"""MeSA AI Provider 共通契約（インターフェース・結果データ型）。

このモジュールは外部ネットワーク SDK（google-genai / httpx 等）に依存しない
純粋な抽象定義のみを保持する。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

# 進捗コールバック型: (phase_key: str, status_message: str) -> None
ProgressCallback = Callable[[str, str], None]


class PipelineType(str, Enum):
    """プロバイダーの処理方式分類。"""

    SINGLE_STAGE = "single_stage"  # 音声を直接 SOAP 化する一体型（Gemini AI Studio / Vertex AI）
    TWO_STAGE = "two_stage"        # STT（文字起こし）→ LLM（SOAP化）の 2 段階型（AmiVoice+Bedrock / 将来オンプレ）
    GATEWAY = "gateway"            # 将来の院内中継サーバー型（MeSArver）


class ProviderApiError(RuntimeError):
    """プロバイダー固有の HTTP / API エラーを統一形式で上位へ伝播する例外。"""

    def __init__(
        self,
        *,
        provider: str,
        message: str,
        detail: str,
        error_code: str = "API_ERROR",
        error_type: str = "ProviderApiError",
        error_category: str = "API_ERROR",
        status_code: Optional[int] = None,
    ):
        super().__init__(detail or message)
        self.provider = provider
        self.message = message
        self.detail = detail
        self.error_code = error_code
        self.error_type = error_type
        self.error_category = error_category
        self.status_code = status_code


@dataclass(frozen=True)
class UtteranceSegment:
    """STT ステージで抽出されたタイムスタンプ付き発話セグメント（Step 2B）。"""

    index: int
    text: str
    start_ms: Optional[int] = None
    end_ms: Optional[int] = None
    speaker: str = ""


@dataclass(frozen=True)
class SttResult:
    """音声文字起こし（STT）ステージの統一結果。"""

    text: str
    raw_text: str = ""
    speakers: tuple[str, ...] = ()
    labeled_token_count: int = 0
    total_token_count: int = 0
    engine: str = ""
    provider: str = ""
    elapsed_sec: float = 0.0
    segments: tuple[UtteranceSegment, ...] = ()


@dataclass(frozen=True)
class LlmResult:
    """テキスト→SOAP 生成（LLM）ステージの統一結果。"""

    text: str
    finish_reason: Optional[str] = None
    actual_model: str = ""
    model_match_status: str = ""
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    provider: str = ""
    elapsed_sec: float = 0.0
    temperature_sent: Optional[float] = None
    temperature_reason: str = ""


@dataclass
class SoapGenerationRequest:
    """AudioProcessor から SoapProvider へ渡す統一リクエスト。"""

    audio_bytes: bytes
    mime_type: str
    filename: str
    system_instruction: str
    user_prompt: str
    wav_filepath: str = ""
    dictionary_data: Optional[dict[str, Any]] = None
    catalog_data: Optional[dict[str, Any]] = None
    catalog_status: Optional[str] = None
    progress_callback: Optional[ProgressCallback] = None
    enable_timestamps: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


class SttProvider(ABC):
    """音声文字起こしプロバイダー抽象基底クラス（AmiVoice / 将来オンプレ Whisper 等）。"""

    @abstractmethod
    def validate_config(self) -> None:
        """設定・エンドポイント・ZDR 制約の事前検証（不正時は ValueError）。"""

    @abstractmethod
    def get_endpoint_info(self) -> dict[str, Any]:
        """監査・ログ表示用の安全な接続先メタデータ（秘密値を含めない）。"""

    @abstractmethod
    def transcribe(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
        filename: str = "audio.ogg",
        dictionary_data: Optional[dict[str, Any]] = None,
        progress_callback: Optional[ProgressCallback] = None,
    ) -> SttResult:
        """音声バイト列を文字起こしして SttResult を返却する。"""

    def test_connection(self) -> Optional[dict[str, Any]]:
        """任意実装: STT 側の疎通・認証確認を行う。未対応プロバイダーは None を返す。"""
        return None


class LlmProvider(ABC):
    """テキスト→SOAP 生成 LLM プロバイダー抽象基底クラス（Amazon Bedrock / 将来オンプレ Ollama 等）。"""

    @abstractmethod
    def validate_config(self) -> None:
        """設定・リージョン・モデル ID 制約の事前検証（不正時は ValueError）。"""

    @abstractmethod
    def get_endpoint_info(self) -> dict[str, Any]:
        """監査・ログ表示用の安全な接続先メタデータ（秘密値を含めない）。"""

    @abstractmethod
    def test_connection(self) -> dict[str, Any]:
        """最小リクエストで認証・リージョン・モデル疎通を確認し統一結果辞書を返す。"""

    @abstractmethod
    def generate_soap(
        self,
        transcript_text: str,
        *,
        system_instruction: str,
        user_prompt: str,
        dictionary_data: Optional[dict[str, Any]] = None,
        progress_callback: Optional[ProgressCallback] = None,
    ) -> LlmResult:
        """文字起こしテキストから SOAP 下書きを生成し LlmResult を返却する。"""


class SoapProvider(ABC):
    """音声バイト列から SOAP 下書きを生成する最上位プロバイダー抽象基底クラス。

    一体型（Gemini）、2段階型（TwoStageSoapProvider）、将来の院内ゲートウェイ型（MeSArver）
    のいずれもこのインターフェースを実装する。
    """

    pipeline_type: PipelineType = PipelineType.SINGLE_STAGE

    @abstractmethod
    def validate_profile(self) -> None:
        """環境・プロバイダー・リージョン・認証方式の厳格検証（不正時は ValueError）。"""

    @abstractmethod
    def get_actual_endpoint(self) -> str:
        """監査ログ用の接続先エンドポイントホスト（複合経路はカンマ区切り等）を返す。"""

    @abstractmethod
    def get_connection_info(self) -> dict[str, Any]:
        """秘密値・PII を含まない接続メタデータ辞書を返す。"""

    @abstractmethod
    def test_connection(self) -> dict[str, Any]:
        """設定画面の「接続テスト」用の結果辞書を返す。"""

    @abstractmethod
    def generate_soap_from_audio(self, request: SoapGenerationRequest) -> dict[str, Any]:
        """圧縮済み音声バイト列から SOAP 生成を実行し、AudioProcessor 互換の結果辞書を返す。"""
