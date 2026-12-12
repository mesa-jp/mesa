import httpx
import keyring
from google import genai
from google.auth import exceptions as google_auth_exceptions
from google.genai import errors, types

from model_catalog import (
    compare_configured_and_actual_model,
    extract_model_version,
    is_temperature_unsupported_api_error,
    resolve_temperature_for_model,
)

PROD_ALLOWED_REGIONS = ("asia-northeast1", "asia-northeast2")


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
                "新しい世代のモデル（例：gemini-3.6-flash）へ変更するか、モデル設定を見直してください。"
            )
        else:
            msg_title = "モデル設定エラー（パラメータ非対応）"
            user_detail = (
                f"エラー：{code_disp}（temperature 非対応）\n"
                "現在設定されているモデルでは詳細パラメータ（temperature）が非対応のため通信できませんでした。\n\n"
                "「AI接続設定」を開き、新しい世代のモデル（例：gemini-3.6-flash）へ変更するか、モデル設定を見直してください。"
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
        with open(target_path, "r", encoding="utf-8") as f:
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
        self.provider = provider        # 'google_ai_studio' or 'vertex_ai'
        self.model = model
        self.region = region            # e.g., 'asia-northeast1', 'asia-northeast2'
        self.auth_type = auth_type      # 'api_key', 'adc'
        self.credential_ref = credential_ref # Unique UUID based ref
        self.project_id = project_id
        self.is_active = is_active
        self.api_verification_status = api_verification_status  # 'unset', 'unverified', 'verified', 'failed'
        self.last_actual_model = kwargs.get("last_actual_model", "") or ""
        self.model_match_status = kwargs.get("model_match_status", "") or ""


DEFAULT_INFERENCE_TIMEOUT_MS: int = 300 * 1000  # 5分 (300,000 ms)


class AIClient:
    def __init__(self, profile: Profile, api_key: str = None, timeout_ms: int = DEFAULT_INFERENCE_TIMEOUT_MS):
        self.profile = profile
        self._override_api_key = api_key
        self._timeout_ms = timeout_ms
        self._validate_profile()
        self.client = self._initialize_client()

    def _validate_profile(self):
        """Strict validation of environment and parameters to prevent accidental misconfiguration."""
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
            if self.profile.region not in PROD_ALLOWED_REGIONS:
                raise ValueError(f"PRODUCTION環境のRegionは国内(東京/大阪)のみ許可されています。指定値: {self.profile.region}")
            if not self.profile.project_id:
                raise ValueError("PRODUCTION環境(Vertex AI)では GCP プロジェクトID の指定が必須です。")
        else:
            raise ValueError(f"不明な環境設定です: {self.profile.environment}")

    def _initialize_client(self):
        http_opts = {"timeout": self._timeout_ms} if self._timeout_ms else None
        if self.profile.provider == "google_ai_studio":
            # API Key strictly from keyring unless overridden during in-memory testing. NO fallback to os.environ.
            from app_paths import get_keyring_service_name
            api_key = self._override_api_key or keyring.get_password(get_keyring_service_name(), self.profile.credential_ref)
            if not api_key:
                raise ValueError("APIキーが設定されていません。設定画面から入力してください。")
            return genai.Client(api_key=api_key, http_options=http_opts)

        elif self.profile.provider == "vertex_ai":
            # Vertex AI with ADC (explicit credential injection)
            location = self.profile.region if self.profile.region else "asia-northeast1"
            creds = _load_authorized_user_credentials()
            return genai.Client(
                vertexai=True, 
                project=self.profile.project_id, 
                location=location,
                http_options=http_opts,
                credentials=creds
            )

    def get_actual_endpoint(self) -> str:
        """SDKクライアントの設定から解決された実際の接続先エンドポイントホストを返却"""
        try:
            if hasattr(self, "client") and self.client and hasattr(self.client, "_api_client"):
                opts = self.client._api_client.get_read_only_http_options()
                base_url = opts.get("base_url") if isinstance(opts, dict) else None
                if base_url:
                    from urllib.parse import urlparse
                    host = urlparse(base_url).netloc
                    if host:
                        return host
        except Exception:
            pass
        if self.profile.provider == "vertex_ai":
            return f"{self.profile.region}-aiplatform.googleapis.com"
        return "generativelanguage.googleapis.com"

    def get_connection_info(self):
        """Returns safe connection endpoint metadata for auditing (excluding secrets/PII)."""
        actual_endpoint = self.get_actual_endpoint()
        region = self.profile.region if self.profile.provider == "vertex_ai" else None
        return {
            "provider": self.profile.provider,
            "endpoint": actual_endpoint,
            "region": region,
            "model": self.profile.model,
            "environment": self.profile.environment
        }

    def test_connection(self):
        """
        Sends a minimal text request to verify that Provider/Model/Region/Auth are correctly configured.
        """
        temp_val, _ = resolve_temperature_for_model(self.profile.model)
        try:
            call_kwargs = {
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
            classified = classify_gemini_api_error(
                e,
                model_name=self.profile.model,
                provider=self.profile.provider,
                temp_val=temp_val,
                context="test",
            )
            res_err = {
                "success": False,
                "message": classified["message"],
                "detail": classified["detail"],
                "error_type": classified["error_type"],
                "error_code": classified["error_code"],
                "error_category": "CONFIG_ERROR" if classified["error_code"] == "TEMPERATURE_UNSUPPORTED" else "API_ERROR",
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
            if self.profile.provider == "vertex_ai" and is_adc_auth_exception(e):
                return {
                    "success": False,
                    "message": "ADC認証エラー（再認証が必要）",
                    "detail": "エラー：ADC認証エラー\n" + format_adc_reauth_guidance("test"),
                    "error_type": type(e).__name__,
                    "error_code": "ADC_AUTH_ERROR",
                    "error_category": "AUTH_ERROR",
                }
            return {
                "success": False,
                "message": "Connection Error",
                "detail": f"エラー：接続エラー（{type(e).__name__}）\n{str(e)}",
                "error_type": type(e).__name__,
                **({"status_code": getattr(e, "code", getattr(e, "status_code", None))} if isinstance(getattr(e, "code", getattr(e, "status_code", None)), int) else {})
            }
