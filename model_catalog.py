"""
MeSA モデル一覧・temperature 判定・実処理モデル (modelVersion) 比較モジュール (OB-MT-01)

【設計方針】
1. 同梱 `model_catalog.json` から接続方式ごとの推奨モデル候補および temperature 送信設定を読み込む。
2. `model_catalog.json` の欠損・破損時、またはカタログ未記載の手書きモデル指定時は、安全側として temperature を送信しない。
3. API 応答の `model_version`（`response.model_version`）を安全に抽出し、設定モデルとの一致/不一致/未確認を判定する。
   ※設定モデルの自動上書きは一切行わない。
"""

import json
import math
import os
from typing import Optional

from app_paths import get_asset_path

MODEL_CATALOG_FILENAME = "model_catalog.json"

FALLBACK_PROVIDER_CANDIDATES: dict[str, list[str]] = {
    "google_ai_studio": [
        "gemini-3.6-flash",
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
    ],
    "vertex_ai": [
        "gemini-3.5-flash",
        "gemini-3.8-flash",
    ],
    "amivoice_bedrock": [
        "jp.anthropic.claude-sonnet-4-6",
    ],
}

FALLBACK_VERIFIED_MODELS_NOTE: str = (
    "2026/12/19 疎通確認したモデル\n"
    "AI Studio: 3.6 / 3.8 / 4-hydro\n"
    "Vertex AI(東京): 3.5 / 3.8\n"
    "Bedrock(東京/JP): Sonnet 4.6"
)


def get_model_catalog_path() -> str:
    """model_catalog.json の解決パス文字列を返す。"""
    return str(get_asset_path(MODEL_CATALOG_FILENAME))


def _validate_catalog_schema(data: object) -> bool:
    """カタログ JSON の構造を検証する。不正なら False。"""
    if not isinstance(data, dict):
        return False
    providers = data.get("providers")
    models = data.get("models")
    if not isinstance(providers, dict) or not isinstance(models, dict):
        return False

    for prov_key in ("google_ai_studio", "vertex_ai"):
        cands = providers.get(prov_key)
        if not isinstance(cands, list) or not all(isinstance(m, str) and m.strip() for m in cands):
            return False

    # 拡張プロバイダー（amivoice_bedrock 等）が記載されている場合も型検証する（未記載の旧カタログも後方互換許容）
    for extra_key, extra_cands in providers.items():
        if extra_key in ("google_ai_studio", "vertex_ai"):
            continue
        if not isinstance(extra_cands, list) or not all(isinstance(m, str) and m.strip() for m in extra_cands):
            return False

    for model_key, entry in models.items():
        if not isinstance(model_key, str) or not model_key.strip():
            return False
        if not isinstance(entry, dict):
            return False
        send_temp = entry.get("send_temperature")
        if not isinstance(send_temp, bool):
            return False
        if send_temp and "temperature" in entry:
            temp_val = entry.get("temperature")
            if (
                isinstance(temp_val, bool)
                or not isinstance(temp_val, (int, float))
                or not math.isfinite(temp_val)
                or not (0.0 <= float(temp_val) <= 2.0)
            ):
                return False

    if "verified_models_note" in data and data["verified_models_note"] is not None:
        note = data["verified_models_note"]
        if not isinstance(note, str) or not note.strip():
            return False

    return True


def load_model_catalog_with_status(
    catalog_path: Optional[str] = None,
) -> tuple[dict, str, str]:
    """
    model_catalog.json を読み込み、(catalog_dict, status, error_detail) を返す。
    status: "ok" | "missing" | "corrupt"
    """
    target = catalog_path or get_model_catalog_path()
    fallback = {
        "providers": {k: list(v) for k, v in FALLBACK_PROVIDER_CANDIDATES.items()},
        "models": {},
    }

    if not target or not os.path.isfile(target):
        return fallback, "missing", "モデル一覧ファイルが見つかりません。"

    try:
        with open(target, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception:
        return fallback, "corrupt", "モデル一覧ファイルの読み込みまたはJSON解析に失敗しました。"

    if not _validate_catalog_schema(data):
        return fallback, "corrupt", "モデル一覧ファイルの形式が不正です。"

    return data, "ok", ""


def get_provider_model_candidates(
    provider: str,
    catalog_data: Optional[dict] = None,
) -> list[str]:
    """指定プロバイダーのドロップダウン候補一覧を返す（欠損時は内蔵候補へフォールバック）。"""
    if catalog_data is None:
        catalog_data, _, _ = load_model_catalog_with_status()
    providers = catalog_data.get("providers") if isinstance(catalog_data, dict) else None
    if isinstance(providers, dict):
        cands = providers.get(provider)
        if isinstance(cands, list) and len(cands) > 0 and all(isinstance(x, str) and x.strip() for x in cands):
            return [x.strip() for x in cands]
    return list(FALLBACK_PROVIDER_CANDIDATES.get(provider, FALLBACK_PROVIDER_CANDIDATES["google_ai_studio"]))


def get_verified_models_note(catalog_data: Optional[dict] = None) -> str:
    """接続設定画面の左ペインに表示する疎通確認済みモデルメモを返す。"""
    if catalog_data is None:
        catalog_data, _, _ = load_model_catalog_with_status()
    if isinstance(catalog_data, dict):
        note = catalog_data.get("verified_models_note")
        if isinstance(note, str) and note.strip():
            return note.strip()
    return FALLBACK_VERIFIED_MODELS_NOTE


def normalize_model_identifier(model_name: Optional[str]) -> str:
    """モデル文字列からリソースパス接頭辞（models/ 等）と前後空白を取り除く。"""
    if not isinstance(model_name, str):
        return ""
    s = model_name.strip()
    if not s:
        return ""
    if "/" in s:
        s = s.rsplit("/", 1)[-1].strip()
    return s


def resolve_temperature_for_model(
    model_name: Optional[str],
    catalog_data: Optional[dict] = None,
    catalog_status: Optional[str] = None,
    catalog_path: Optional[str] = None,
) -> tuple[Optional[float], str]:
    """
    指定モデルに temperature を送信するかどうかを判定する。

    戻り値: (temperature_value_or_None, reason_code)
    reason_code:
      - "catalog_unavailable": JSON 欠損・破損のため送信しない
      - "listed_send": カタログ定義により temperature を送信する
      - "listed_omit": カタログ定義により temperature を送信しない
      - "unlisted_omit": カタログ未記載（手書き未知モデル等）のため送信しない
    """
    if catalog_data is None or catalog_status is None:
        catalog_data, catalog_status, _ = load_model_catalog_with_status(catalog_path=catalog_path)

    if catalog_status != "ok":
        return None, "catalog_unavailable"

    norm_model = normalize_model_identifier(model_name)
    if not norm_model:
        return None, "unlisted_omit"

    models_map = catalog_data.get("models", {})
    if not isinstance(models_map, dict):
        return None, "catalog_unavailable"

    matched_entry = models_map.get(norm_model)
    if matched_entry is None:
        # 枝番付き (例: gemini-3.5-flash-001) の場合は最長一致する既知モデルルールを参照
        prefix_matches = [
            (k, v)
            for k, v in models_map.items()
            if isinstance(k, str) and norm_model.startswith(f"{k}-")
        ]
        if prefix_matches:
            prefix_matches.sort(key=lambda item: len(item[0]), reverse=True)
            matched_entry = prefix_matches[0][1]

    if not isinstance(matched_entry, dict):
        return None, "unlisted_omit"

    if matched_entry.get("send_temperature") is True:
        val = matched_entry.get("temperature", 0.0)
        if (
            isinstance(val, bool)
            or not isinstance(val, (int, float))
            or not math.isfinite(val)
            or not (0.0 <= float(val) <= 2.0)
        ):
            return None, "catalog_unavailable"
        return float(val), "listed_send"

    return None, "listed_omit"


def extract_model_version(response: object) -> Optional[str]:
    """API 応答オブジェクトから実処理モデル識別子 (model_version) を安全に抽出する。
    取得できない・空文字・非文字列（テストモック等含む）の場合は None を返す。
    """
    if response is None:
        return None
    mv = getattr(response, "model_version", None)
    if not isinstance(mv, str):
        return None
    norm = normalize_model_identifier(mv)
    return norm if norm else None


def compare_configured_and_actual_model(
    configured_model: Optional[str],
    actual_model: Optional[str],
) -> str:
    """
    設定モデルと API 応答の実処理モデルを比較し、状態を返す。
    戻り値:
      - "unconfirmed": 実処理モデルが取得不能
      - "match": 完全一致または同モデルの枝番表記 (<configured>-xxx)
      - "mismatch": 別モデル・別世代への自動切替または不一致
    """
    act = normalize_model_identifier(actual_model)
    if not act:
        return "unconfirmed"
    cfg = normalize_model_identifier(configured_model)
    if not cfg:
        return "unconfirmed"
    if act == cfg or act.startswith(f"{cfg}-"):
        return "match"
    return "mismatch"


def is_temperature_unsupported_api_error(
    exc: BaseException,
    status_code: Optional[int] = None,
) -> bool:
    """APIError (HTTP 400 等) が temperature パラメータ非対応に起因するかを判定する。"""
    code = status_code
    if code is None:
        raw_code = getattr(exc, "code", getattr(exc, "status_code", None))
        if isinstance(raw_code, int) and not isinstance(raw_code, bool):
            code = raw_code
    if code != 400:
        return False
    msg_parts = [
        str(getattr(exc, "message", "") or ""),
        str(exc),
    ]
    combined = " ".join(msg_parts).lower()
    return "temperature" in combined
