"""Google Gemini（AI Studio / Vertex AI）一体型プロバイダー実装。

既存の ai_client.py / audio_processor.py の動作・エラー分類・モック境界を
100% 維持したまま SoapProvider インターフェースへ適合させるアダプター。
"""

from __future__ import annotations

from enum import Enum
import os
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import httpx
from google import genai
from google.auth import exceptions as google_auth_exceptions
from google.genai import errors, types

from app_logger import PrivacySanitizingFilter
from model_catalog import (
    compare_configured_and_actual_model,
    extract_model_version,
    resolve_temperature_for_model,
)
from providers.base import PipelineType, SoapGenerationRequest, SoapProvider
from providers.credentials import CredentialSlot, ProfileCredentialStore

PROD_ALLOWED_GEMINI_REGIONS = ("asia-northeast1", "asia-northeast2")


def run_gemini_audio_inference(
    *,
    sdk_client: Any,
    model_name: str,
    audio_bytes: bytes,
    mime_type: str,
    system_instruction: str,
    user_prompt: str,
    wav_filepath: str = "",
    catalog_data: Optional[dict[str, Any]] = None,
    catalog_status: Optional[str] = None,
    progress_callback: Optional[Callable[[str, str], None]] = None,
) -> tuple[dict[str, Any], Optional[float]]:
    """Gemini SDK クライアントを用いて圧縮音声から SOAP 下書きを生成する共通実処理。

    戻り値: (AudioProcessor 互換の結果辞書, 送信した temperature 値または None)
    ※例外（APIError / TimeoutException / RequestError / GoogleAuthError 等）は
      呼び出し元で統一分類できるようそのまま送出する。
    """

    def _notify(phase: str, msg: str) -> None:
        if progress_callback:
            try:
                progress_callback(phase, msg)
            except Exception:
                pass

    inline_audio = types.Part.from_bytes(
        data=audio_bytes,
        mime_type=mime_type,
    )
    contents = (
        [user_prompt, inline_audio]
        if user_prompt and user_prompt.strip()
        else [inline_audio]
    )

    _notify("cloud_waiting", "クラウドAIへ送信・推論待機中...")

    temp_val, temp_reason = resolve_temperature_for_model(
        model_name,
        catalog_data=catalog_data,
        catalog_status=catalog_status,
    )
    gen_config = (
        types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="text/plain",
            temperature=temp_val,
        )
        if temp_val is not None
        else types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="text/plain",
        )
    )

    response = sdk_client.models.generate_content(
        model=model_name,
        contents=contents,
        config=gen_config,
    )

    actual_model = extract_model_version(response)
    model_match_status = compare_configured_and_actual_model(model_name, actual_model)

    candidates = getattr(response, "candidates", None) if response else None
    finish_reason = None
    if candidates and len(candidates) > 0:
        raw_finish_reason = getattr(candidates[0], "finish_reason", None)
        finish_reason = (
            raw_finish_reason.value
            if isinstance(raw_finish_reason, Enum)
            else raw_finish_reason
        )

    source_retained = os.path.exists(wav_filepath) if wav_filepath else False

    if not candidates or len(candidates) == 0:
        return (
            {
                "success": False,
                "text": "",
                "finish_reason": None,
                "message": "AI モデルから候補（candidates）が返されませんでした。",
                "detail": "応答に生成候補が含まれていません。元音声は安全に保持されています。",
                "error_code": "API_ERROR",
                "error_type": "APIError",
                "source_retained": source_retained,
            },
            temp_val,
        )

    if finish_reason != "STOP":
        return (
            {
                "success": False,
                "text": "",
                "finish_reason": finish_reason,
                "message": f"AI モデルの生成が完了しませんでした（finish_reason: {finish_reason}）。",
                "detail": f"AI生成の中断理由が '{finish_reason}' のため、SOAP下書きの反映を取り消しました。元音声は安全に保持されています。",
                "error_code": "API_ERROR",
                "error_type": "APIError",
                "source_retained": source_retained,
            },
            temp_val,
        )

    try:
        raw_response_text = getattr(response, "text", None) if response else None
    except Exception:
        raw_response_text = None
    response_text = (
        raw_response_text.strip()
        if (raw_response_text and isinstance(raw_response_text, str))
        else ""
    )

    if not response_text:
        return (
            {
                "success": False,
                "text": "",
                "finish_reason": finish_reason,
                "message": "AI モデルから空の応答が返されました。",
                "detail": "生成されたテキストが空でした。元音声は安全に保持されています。",
                "error_code": "API_ERROR",
                "error_type": "APIError",
                "source_retained": source_retained,
            },
            temp_val,
        )

    _notify("completed", "AI応答受領・完了処理中...")

    return (
        {
            "success": True,
            "text": response_text,
            "finish_reason": finish_reason,
            "bytes_sent": len(audio_bytes),
            "mime_type": mime_type,
            "source_retained": source_retained,
            "actual_model": actual_model,
            "model_match_status": model_match_status,
            "temperature_sent": temp_val,
            "temperature_reason": temp_reason,
        },
        temp_val,
    )


class GeminiSoapProvider(SoapProvider):
    """Google AI Studio / Vertex AI 用の SoapProvider 実装。"""

    pipeline_type = PipelineType.SINGLE_STAGE

    def __init__(
        self,
        profile: Any,
        *,
        api_key: Optional[str] = None,
        timeout_ms: Optional[int] = 300 * 1000,
        credential_store: Optional[ProfileCredentialStore] = None,
        adc_loader: Optional[Callable[[], Any]] = None,
        genai_client_factory: Optional[Callable[..., Any]] = None,
        error_classifier: Optional[Callable[..., dict[str, Any]]] = None,
        adc_exception_checker: Optional[Callable[[BaseException], bool]] = None,
        adc_guidance_formatter: Optional[Callable[[str], str]] = None,
    ):
        self.profile = profile
        self._override_api_key = api_key
        self._timeout_ms = timeout_ms
        self._credential_store = credential_store or ProfileCredentialStore()
        self._adc_loader = adc_loader
        self._genai_client_factory = genai_client_factory or genai.Client
        self._error_classifier = error_classifier
        self._adc_exception_checker = adc_exception_checker
        self._adc_guidance_formatter = adc_guidance_formatter

        self.validate_profile()
        self.client = self._initialize_client()

    def validate_profile(self) -> None:
        if self.profile.environment == "TEST":
            if self.profile.provider == "google_ai_studio":
                if self.profile.auth_type != "api_key":
                    raise ValueError("TEST環境(Google AI Studio)は API Key の組み合わせのみ許可されています。")
            elif self.profile.provider == "vertex_ai":
                if self.profile.auth_type != "adc":
                    raise ValueError("TEST環境(Vertex AI)は ADC 認証の組み合わせのみ許可されています。")
                if not self.profile.project_id:
                    raise ValueError("TEST環境(Vertex AI)では GCP プロジェクトID の指定が必須です。")
            else:
                raise ValueError(f"TEST環境のプロバイダーが無効です: {self.profile.provider}")
        elif self.profile.environment == "PRODUCTION":
            if self.profile.provider != "vertex_ai" or self.profile.auth_type != "adc":
                raise ValueError("PRODUCTION環境は Vertex AI と ADC の組み合わせのみ許可されています。")
            if self.profile.region not in PROD_ALLOWED_GEMINI_REGIONS:
                raise ValueError(
                    f"PRODUCTION環境のRegionは国内(東京/大阪)のみ許可されています。指定値: {self.profile.region}"
                )
            if not self.profile.project_id:
                raise ValueError("PRODUCTION環境(Vertex AI)では GCP プロジェクトID の指定が必須です。")
        else:
            raise ValueError(f"不明な環境設定です: {self.profile.environment}")

        if not str(getattr(self.profile, "model", "") or "").strip():
            raise ValueError("モデル名が設定されていません。接続設定画面からモデルを選択してください。")

    def _initialize_client(self) -> Any:
        http_opts = {"timeout": self._timeout_ms} if self._timeout_ms else None
        if self.profile.provider == "google_ai_studio":
            # API Key strictly from keyring unless overridden during in-memory testing. NO fallback to os.environ.
            api_key = self._credential_store.get_secret(
                self.profile.credential_ref,
                CredentialSlot.PRIMARY,
                override=self._override_api_key,
            )
            if not api_key:
                raise ValueError("APIキーが設定されていません。設定画面から入力してください。")
            PrivacySanitizingFilter.register_secret(api_key)
            return self._genai_client_factory(api_key=api_key, http_options=http_opts)

        if self.profile.provider == "vertex_ai":
            location = self.profile.region if self.profile.region else "asia-northeast1"
            if self._adc_loader is None:
                raise RuntimeError("ADC ローダーが設定されていません。")
            creds = self._adc_loader()
            return self._genai_client_factory(
                vertexai=True,
                project=self.profile.project_id,
                location=location,
                http_options=http_opts,
                credentials=creds,
            )

        raise ValueError(f"未対応の Gemini プロバイダーです: {self.profile.provider}")

    def get_actual_endpoint(self) -> str:
        try:
            if hasattr(self, "client") and self.client and hasattr(self.client, "_api_client"):
                opts = self.client._api_client.get_read_only_http_options()
                base_url = opts.get("base_url") if isinstance(opts, dict) else None
                if base_url:
                    host = urlparse(base_url).netloc
                    if host:
                        return host
        except Exception:
            pass
        if self.profile.provider == "vertex_ai":
            region = self.profile.region or "asia-northeast1"
            return f"{region}-aiplatform.googleapis.com"
        return "generativelanguage.googleapis.com"

    def get_connection_info(self) -> dict[str, Any]:
        actual_endpoint = self.get_actual_endpoint()
        region = self.profile.region if self.profile.provider == "vertex_ai" else None
        return {
            "provider": self.profile.provider,
            "endpoint": actual_endpoint,
            "region": region,
            "model": self.profile.model,
            "environment": self.profile.environment,
        }

    def test_connection(self) -> dict[str, Any]:
        temp_val, _ = resolve_temperature_for_model(self.profile.model)
        try:
            call_kwargs: dict[str, Any] = {
                "model": self.profile.model,
                "contents": "hello",
            }
            if temp_val is not None:
                call_kwargs["config"] = types.GenerateContentConfig(temperature=temp_val)

            response = self.client.models.generate_content(**call_kwargs)
            actual_model = extract_model_version(response)
            match_status = compare_configured_and_actual_model(self.profile.model, actual_model)
            actual_disp = actual_model if actual_model else "実処理モデル未確認"
            return {
                "success": True,
                "message": "接続テスト成功",
                "detail": (
                    f"Provider: {self.profile.provider}\n"
                    f"Model: {self.profile.model}\n"
                    f"ActualModel: {actual_disp}\n"
                    f"Region: {self.profile.region}\n"
                    f"Project: {self.profile.project_id}"
                ),
                "actual_model": actual_model,
                "model_match_status": match_status,
            }
        except errors.APIError as e:
            if self._error_classifier is not None:
                classified = self._error_classifier(
                    e,
                    model_name=self.profile.model,
                    provider=self.profile.provider,
                    temp_val=temp_val,
                    context="test",
                )
            else:
                classified = {
                    "error_code": "API_ERROR",
                    "message": "AI通信エラー",
                    "detail": f"エラー：API通信エラー\n{PrivacySanitizingFilter.sanitize_text(str(e))}",
                    "error_type": "APIError",
                }
            res_err: dict[str, Any] = {
                "success": False,
                "message": classified["message"],
                "detail": classified["detail"],
                "error_type": classified["error_type"],
                "error_code": classified["error_code"],
                "error_category": (
                    "CONFIG_ERROR"
                    if classified["error_code"] == "TEMPERATURE_UNSUPPORTED"
                    else "API_ERROR"
                ),
            }
            if "status_code" in classified:
                res_err["status_code"] = classified["status_code"]
            return res_err
        except (httpx.TimeoutException, google_auth_exceptions.TimeoutError):
            return {
                "success": False,
                "message": "AI通信タイムアウト",
                "detail": (
                    "エラー：タイムアウト\n"
                    "AIサーバーからの応答待機時間が上限を超えました。インターネット接続やネットワーク環境をご確認のうえ、再度お試しください。"
                ),
                "error_code": "TIMEOUT",
                "error_type": "TimeoutException",
                "error_category": "NETWORK_ERROR",
            }
        except (httpx.RequestError, google_auth_exceptions.TransportError):
            return {
                "success": False,
                "message": "ネットワーク接続エラー",
                "detail": (
                    "エラー：ネットワーク接続失敗\n"
                    "AIサーバーへのネットワーク接続を確立できませんでした。PCのインターネット接続状態や院内プロキシ設定をご確認ください。"
                ),
                "error_code": "NETWORK_ERROR",
                "error_type": "RequestError",
                "error_category": "NETWORK_ERROR",
            }
        except Exception as e:
            if (
                self.profile.provider == "vertex_ai"
                and self._adc_exception_checker is not None
                and self._adc_exception_checker(e)
            ):
                guidance = (
                    self._adc_guidance_formatter("test")
                    if self._adc_guidance_formatter
                    else "ADC 認証を再度実行してください。"
                )
                return {
                    "success": False,
                    "message": "ADC認証エラー（再認証が必要）",
                    "detail": "エラー：ADC認証エラー\n" + guidance,
                    "error_type": type(e).__name__,
                    "error_code": "ADC_AUTH_ERROR",
                    "error_category": "AUTH_ERROR",
                }
            raw_status = getattr(e, "code", getattr(e, "status_code", None))
            return {
                "success": False,
                "message": "Connection Error",
                "detail": f"エラー：接続エラー（{type(e).__name__}）\n{PrivacySanitizingFilter.sanitize_text(str(e))}",
                "error_type": type(e).__name__,
                "error_code": "SYSTEM_ERROR",
                **({"status_code": raw_status} if isinstance(raw_status, int) else {}),
            }

    def generate_soap_from_audio(self, request: SoapGenerationRequest) -> dict[str, Any]:
        result, _ = run_gemini_audio_inference(
            sdk_client=self.client,
            model_name=self.profile.model,
            audio_bytes=request.audio_bytes,
            mime_type=request.mime_type,
            system_instruction=request.system_instruction,
            user_prompt=request.user_prompt,
            wav_filepath=request.wav_filepath,
            catalog_data=request.catalog_data,
            catalog_status=request.catalog_status,
            progress_callback=request.progress_callback,
        )
        return result
