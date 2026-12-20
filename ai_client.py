import keyring
from google import genai
from google.auth import exceptions as google_auth_exceptions

from app_logger import PrivacySanitizingFilter
from model_catalog import is_temperature_unsupported_api_error
from providers.amivoice_stt import (
    AMIVOICE_NOLOG_URL,
    DEFAULT_AMIVOICE_ENGINE,
    AmiVoiceSttProvider,
)
from providers.base import SoapGenerationRequest, SoapProvider
from providers.bedrock_llm import (
    BEDROCK_ALLOWED_REGIONS,
    DEFAULT_BEDROCK_MODEL,
    DEFAULT_BEDROCK_REGION,
    BedrockLlmProvider,
)
from providers.credentials import CredentialSlot, ProfileCredentialStore
from providers.gemini_provider import GeminiSoapProvider
from providers.two_stage import TwoStageSoapProvider

PROD_ALLOWED_REGIONS = ("asia-northeast1", "asia-northeast2")
PROD_ALLOWED_BEDROCK_REGIONS = BEDROCK_ALLOWED_REGIONS


def is_two_stage_profile(profile_obj) -> bool:
    """プロファイルが 2 段階型（AmiVoice + Bedrock 等）かどうかを判定する。"""
    if isinstance(profile_obj, dict):
        return (
            profile_obj.get("provider") == "amivoice_bedrock"
            or profile_obj.get("auth_type") == "dual_api_key"
        )
    return (
        getattr(profile_obj, "provider", None) == "amivoice_bedrock"
        or getattr(profile_obj, "auth_type", None) == "dual_api_key"
    )


def is_adc_profile(profile_obj) -> bool:
    """プロファイルが Vertex AI / ADC 認証方式かどうかを判定する。"""
    if isinstance(profile_obj, dict):
        return (
            profile_obj.get("auth_type") == "adc"
            or profile_obj.get("provider") == "vertex_ai"
        )
    return (
        getattr(profile_obj, "auth_type", None) == "adc"
        or getattr(profile_obj, "provider", None) == "vertex_ai"
    )


def is_adc_auth_exception(exc: BaseException) -> bool:
    """Google Auth ライブラリの ADC 資格情報・トークン更新失効に関する例外かを判定する。
    ネットワーク到達障害 (TransportError / TimeoutError) は除外する。
    """
    return isinstance(
        exc,
        (
            google_auth_exceptions.RefreshError,
            google_auth_exceptions.OAuthError,
            google_auth_exceptions.UserAccessTokenError,
            google_auth_exceptions.DefaultCredentialsError,
        ),
    )


def is_adc_init_exception(exc: BaseException) -> bool:
    """AIClient 初期化時（Vertex AI）に発生した ADC 資格情報不足・破損例外かを判定する。"""
    if isinstance(exc, FileNotFoundError) or is_adc_auth_exception(exc):
        return True
    msg = str(exc)
    return "ADC" in msg or "authorized_user" in msg


def format_adc_reauth_guidance(context: str = "send") -> str:
    """ADC 認証切れ・資格情報不在時に利用者へ提示する統一再認証案内文を返す。"""
    if context == "test":
        return (
            "Google Cloud の ADC 認証が見つからないか、有効期限切れ・認証解除により失効している可能性があります。\n"
            "「ADC認証を開始」ボタンから再度ログインを実行したあと、もう一度「接続テスト」をお試しください。"
        )
    return (
        "Google Cloud の ADC 認証が見つからないか、有効期限切れ・認証解除により失効している可能性があります。\n\n"
        "画面上部の「AI接続設定」を開き、「ADC認証を開始」から再度ログインし、"
        "「接続テスト」成功後に再送信してください。"
    )


def classify_gemini_api_error(
    exc: BaseException,
    *,
    model_name: str = "",
    provider: str = "",
    temp_val: float | None = None,
    context: str = "send",
) -> dict:
    """Google GenAI APIError を利用者に分かりやすい日本語案内・安全分類コードへ統一分類する。"""
    raw_code = getattr(exc, "code", None)
    status_code = (
        raw_code
        if (isinstance(raw_code, int) and not isinstance(raw_code, bool) and 100 <= raw_code <= 599)
        else None
    )
    safe_model = str(model_name or "").strip()
    model_label = f"（{safe_model}）" if safe_model and len(safe_model) <= 64 else ""

    if status_code == 429:
        err_code = "HTTP_429"
        msg_title = "AIサービス利用制限"
        user_detail = (
            "エラー：429（利用制限・クォータ超過）\n"
            "AIサービスの利用制限（レート制限・1日あたりの回数上限や無料枠制限など）に達した可能性があります。\n"
            "少し時間をおいてから再度お試しいただくか、Google AI Studio / Cloud Console の利用枠・課金設定をご確認ください。"
        )
    elif temp_val is not None and is_temperature_unsupported_api_error(exc, status_code=status_code):
        err_code = "TEMPERATURE_UNSUPPORTED"
        code_disp = status_code if status_code is not None else 400
        if context == "test":
            msg_title = "モデル設定エラー（temperature非対応）"
            user_detail = (
                f"エラー：{code_disp}（temperature 非対応）\n"
                "現在設定されているモデルでは詳細パラメータ（temperature）が非対応のため通信できませんでした。\n\n"
                "新しい世代のモデル（例：gemini-3.6-flash / gemini-3.8-flash）へ変更するか、モデル設定を見直してください。"
            )
        else:
            msg_title = "モデル設定エラー（パラメータ非対応）"
            user_detail = (
                f"エラー：{code_disp}（temperature 非対応）\n"
                "現在設定されているモデルでは詳細パラメータ（temperature）が非対応のため通信できませんでした。\n\n"
                "「AI接続設定」を開き、新しい世代のモデル（例：gemini-3.6-flash / gemini-3.8-flash）へ変更するか、モデル設定を見直してください。"
            )
    elif status_code == 401:
        err_code = "HTTP_401"
        msg_title = "AI認証エラー"
        if provider == "vertex_ai":
            user_detail = "エラー：401（認証エラー）\nAIサービスへの認証情報が無効です。\n\n" + format_adc_reauth_guidance(context)
        else:
            user_detail = (
                "エラー：401（認証エラー）\n"
                "AIサービスへの認証情報が無効です。「AI接続設定」の APIキーまたは認証設定をご確認ください。"
            )
    elif status_code == 403:
        err_code = "HTTP_403"
        msg_title = "AI権限エラー"
        if provider == "vertex_ai":
            user_detail = (
                "エラー：403（アクセス権限エラー）\n"
                "Vertex AI へのアクセス権限がないか、Google Cloud プロジェクトで Vertex AI API や課金設定が有効になっていない可能性があります。"
                "「AI接続設定」のプロジェクトIDおよび権限設定をご確認ください。"
            )
        else:
            user_detail = (
                "エラー：403（アクセス権限エラー）\n"
                "AIサービスへのアクセス権限が確認できませんでした。「AI接続設定」の APIキー状態やプロジェクト設定をご確認ください。"
            )
    elif status_code == 404:
        err_code = "HTTP_404"
        msg_title = "モデル・接続先未検出エラー"
        user_detail = (
            "エラー：404（モデル未提供・接続先未検出）\n"
            f"指定されたモデル{model_label}が見つからないか、選択した接続先・リージョンでは提供されていない（または廃止・利用制限中の）可能性があります。\n"
            "「AI接続設定」でモデル名やリージョン設定を見直してください。"
        )
    elif status_code == 503:
        err_code = "HTTP_5XX"
        msg_title = "AIサービス一時障害"
        model_change_hint = (
            "別のモデルに変更するか、混雑していない時間帯に少し待ってから再度お試しください。"
            if context == "test"
            else "「AI接続設定」から別のモデルへ変更するか、混雑していない時間帯にしばらく待ってから再度お試しください。"
        )
        user_detail = (
            "エラー：503（モデル混雑・一時利用不可）\n"
            f"モデル{model_label}への接続を試みましたが、Google 側でのアクセス集中（混雑）を理由にエラーとなりました。設定自体の誤りではありません。\n"
            f"{model_change_hint}"
        )
    elif status_code in (500, 502, 504):
        err_code = "HTTP_5XX"
        msg_title = "AIサービス一時障害"
        user_detail = (
            f"エラー：{status_code}（Google 側の一時障害・応答遅延）\n"
            "Google 側の AI サービスで一時的な障害または高負荷が発生している可能性があります。しばらく待ってから再度お試しください。"
        )
    else:
        err_code = "API_ERROR"
        msg_title = "AI通信エラー"
        code_head = f"エラー：{status_code}（AI通信エラー）" if status_code is not None else "エラー：API通信エラー"
        user_detail = (
            f"{code_head}\n"
            "AIサービスとの通信中にエラーが発生しました。モデル名・接続設定および通信環境をご確認のうえ、再度お試しください。"
        )

    res = {
        "error_code": err_code,
        "message": msg_title,
        "detail": user_detail,
        "error_type": "APIError",
    }
    if status_code is not None:
        res["status_code"] = status_code
    return res


def get_standard_adc_path() -> str:
    r"""
    Resolves the Google Application Default Credentials (ADC) file path for Windows desktop environment.
    Search Priority:
      1. GOOGLE_APPLICATION_CREDENTIALS environment variable
      2. CLOUDSDK_CONFIG environment variable + application_default_credentials.json
      3. %APPDATA%\gcloud\application_default_credentials.json
    Raises RuntimeError if neither environment variable is set and APPDATA is unavailable.
    """
    import os

    # 1. First priority: GOOGLE_APPLICATION_CREDENTIALS
    env_creds = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if env_creds:
        return env_creds

    # 2. Second priority: CLOUDSDK_CONFIG
    cloudsdk_config = os.environ.get("CLOUDSDK_CONFIG", "").strip()
    if cloudsdk_config:
        return os.path.join(cloudsdk_config, "application_default_credentials.json")

    # 3. Standard Windows location: %APPDATA%\gcloud\application_default_credentials.json
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return os.path.join(appdata, "gcloud", "application_default_credentials.json")

    # Fallback error: APPDATA is missing and no explicit environment variables are set
    raise RuntimeError(
        "標準ADCパスを決定できません。環境変数 APPDATA または CLOUDSDK_CONFIG / GOOGLE_APPLICATION_CREDENTIALS を設定してください。"
    )


def _load_authorized_user_credentials():
    """
    Loads Google ADC credentials explicitly using google.oauth2.credentials.Credentials.from_authorized_user_info().
    Enforces 'authorized_user' type and prevents spawning gcloud CLI / google.auth.default().
    """
    import os
    import json
    from google.oauth2 import credentials

    # Determine target path
    target_path = get_standard_adc_path()

    if not os.path.isfile(target_path):
        raise FileNotFoundError(
            "Google Application Default Credentials (ADC) ファイルが見つかりません。"
            "設定画面または gcloud auth application-default login で認証を行ってください。"
        )

    try:
        with open(target_path, "r", encoding="utf-8-sig") as f:
            info = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError("ADCファイルのJSON解析に失敗しました。ファイルが破損している可能性があります。") from e
    except OSError as e:
        raise RuntimeError("ADCファイルの読み込みに失敗しました。アクセス権限を確認してください。") from e

    if not isinstance(info, dict):
        raise ValueError("ADCファイルの形式が無効です。JSONオブジェクト形式である必要があります。")

    # Strict type validation: only 'authorized_user' is supported in current Windows desktop release
    cred_type = info.get("type")
    if cred_type != "authorized_user":
        raise ValueError(
            f"未対応のADC資格情報形式です (type={cred_type!r})。現在のバージョンでは 'authorized_user' 形式のみ対応しています。"
        )

    # Verify required keys before constructing Credentials
    required_keys = ("refresh_token", "client_id", "client_secret")
    missing_keys = [k for k in required_keys if not info.get(k)]
    if missing_keys:
        raise ValueError(
            f"ADC資格情報に必要な項目が不足しています ({', '.join(missing_keys)})。再認証を行ってください。"
        )

    for secret_key in ("refresh_token", "client_secret"):
        secret_val = info.get(secret_key)
        if isinstance(secret_val, str) and secret_val.strip():
            PrivacySanitizingFilter.register_secret(secret_val)

    try:
        creds = credentials.Credentials.from_authorized_user_info(
            info,
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
    except Exception as e:
        raise ValueError("authorized_user資格情報の構築に失敗しました。") from e

    return creds


class Profile:
    def __init__(self, id, name, environment, provider, model, region, auth_type, credential_ref, project_id="", is_active=False, api_verification_status="unset", **kwargs):
        self.id = id
        self.name = name
        self.environment = environment  # 'TEST' or 'PRODUCTION'
        self.provider = provider        # 'google_ai_studio', 'vertex_ai', or future 'amivoice_bedrock' / 'onprem_lan' / 'mesarver'
        self.model = model
        self.region = region            # e.g., 'asia-northeast1', 'asia-northeast2', 'ap-northeast-1'
        self.auth_type = auth_type      # 'api_key', 'adc', or future 'dual_api_key'
        self.credential_ref = credential_ref # Unique UUID based ref
        self.project_id = project_id
        self.is_active = is_active
        self.api_verification_status = api_verification_status  # 'unset', 'unverified', 'verified', 'failed'
        self.last_actual_model = kwargs.get("last_actual_model", "") or ""
        self.model_match_status = kwargs.get("model_match_status", "") or ""
        # Phase 2A+ 拡張フィールド（既存プロファイル後方互換のため既定値あり）
        self.stt_provider = kwargs.get("stt_provider", "") or ""
        self.llm_provider = kwargs.get("llm_provider", "") or ""
        self.stt_engine = kwargs.get("stt_engine", "") or ""
        self.llm_model = kwargs.get("llm_model", "") or ""
        self.stt_endpoint = kwargs.get("stt_endpoint", "") or ""
        self.llm_endpoint = kwargs.get("llm_endpoint", "") or ""
        self.diarization_enabled = bool(kwargs.get("diarization_enabled", True))


DEFAULT_INFERENCE_TIMEOUT_MS: int = 300 * 1000  # 5分 (300,000 ms)


class AIClient:
    def __init__(
        self,
        profile: Profile,
        api_key: str = None,
        timeout_ms: int = DEFAULT_INFERENCE_TIMEOUT_MS,
        stt_api_key: str = None,
        llm_api_key: str = None,
    ):
        self.profile = profile
        self._override_api_key = api_key
        self._override_stt_api_key = stt_api_key
        self._override_llm_api_key = llm_api_key
        self._timeout_ms = timeout_ms
        self._provider: SoapProvider = self._build_provider()

    def _build_provider(self) -> SoapProvider:
        """Profile 設定に応じた SoapProvider 実装を生成する。"""
        cred_store = ProfileCredentialStore(keyring_module=keyring)

        if self.profile.provider in ("google_ai_studio", "vertex_ai"):
            return GeminiSoapProvider(
                self.profile,
                api_key=self._override_api_key,
                timeout_ms=self._timeout_ms,
                credential_store=cred_store,
                adc_loader=lambda: _load_authorized_user_credentials(),
                genai_client_factory=lambda **kw: genai.Client(**kw),
                error_classifier=classify_gemini_api_error,
                adc_exception_checker=is_adc_auth_exception,
                adc_guidance_formatter=format_adc_reauth_guidance,
            )

        if self.profile.provider == "amivoice_bedrock":
            if self.profile.environment not in ("TEST", "PRODUCTION"):
                raise ValueError(f"不明な環境設定です: {self.profile.environment}")
            if self.profile.auth_type != "dual_api_key":
                raise ValueError(
                    f"{self.profile.environment}環境(AmiVoice + Amazon Bedrock)は dual_api_key 認証のみ許可されています。"
                )

            stt_key = cred_store.get_secret(
                self.profile.credential_ref,
                CredentialSlot.STT,
                override=self._override_stt_api_key,
            )
            llm_key = cred_store.get_secret(
                self.profile.credential_ref,
                CredentialSlot.LLM,
                override=self._override_llm_api_key,
            )
            timeout_sec = (self._timeout_ms / 1000.0) if self._timeout_ms else 300.0

            stt_provider = AmiVoiceSttProvider(
                api_key=stt_key or "",
                engine=self.profile.stt_engine or DEFAULT_AMIVOICE_ENGINE,
                diarization_enabled=self.profile.diarization_enabled,
                endpoint_url=self.profile.stt_endpoint or AMIVOICE_NOLOG_URL,
                timeout_sec=timeout_sec,
            )
            llm_provider = BedrockLlmProvider(
                api_key=llm_key or "",
                model_id=self.profile.llm_model or self.profile.model or DEFAULT_BEDROCK_MODEL,
                region=self.profile.region or DEFAULT_BEDROCK_REGION,
                timeout_sec=timeout_sec,
            )
            return TwoStageSoapProvider(self.profile, stt_provider, llm_provider)

        # 未対応プロバイダーに対しても既存の環境別エラーメッセージを忠実に維持
        if self.profile.environment == "TEST":
            raise ValueError(f"TEST環境のプロバイダーが無効です: {self.profile.provider}")
        if self.profile.environment == "PRODUCTION":
            raise ValueError("PRODUCTION環境は Vertex AI と ADC の組み合わせのみ許可されています。")
        raise ValueError(f"不明な環境設定です: {self.profile.environment}")

    @property
    def provider_backend(self) -> SoapProvider:
        """内部の SoapProvider 実体を返す。"""
        return self._provider

    @property
    def client(self):
        """後方互換: Gemini SDK クライアント参照（テストでの差し替えにも対応）。"""
        return getattr(self._provider, "client", None)

    @client.setter
    def client(self, value):
        if hasattr(self._provider, "client"):
            self._provider.client = value

    def _validate_profile(self):
        """Strict validation of environment and parameters to prevent accidental misconfiguration."""
        self._provider.validate_profile()

    def get_actual_endpoint(self) -> str:
        """SDKクライアントの設定から解決された実際の接続先エンドポイントホストを返却"""
        return self._provider.get_actual_endpoint()

    def get_connection_info(self):
        """Returns safe connection endpoint metadata for auditing (excluding secrets/PII)."""
        return self._provider.get_connection_info()

    def test_connection(self):
        """
        Sends a minimal text request to verify that Provider/Model/Region/Auth are correctly configured.
        """
        return self._provider.test_connection()

    def generate_soap_from_audio(self, request: SoapGenerationRequest):
        """圧縮済み音声から SOAP 下書きを生成する統一エントリーポイント。"""
        return self._provider.generate_soap_from_audio(request)
