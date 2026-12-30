"""
Safe settings backup export/import logic for MeSA (Phase 2B).

Strictly scopes transfers to non-sensitive user preferences:
  - User SOAP prompt instructions (soap_instructions.txt)
  - Auxiliary medical dictionary (dictionary.json)
  - Allowlisted general UI/hotkey preferences from app_settings.json

Explicitly EXCLUDES and REJECTS:
  - API keys / tokens / credentials / profiles.dat
  - Device-specific audio settings (input_device, input_hostapi, test_history)
  - Terms consent history (terms_consent) and security markers (security)
  - Screen-coordinate state (minigui_pos) and recordings / patient data
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from storage_utils import atomic_write_json
from version import APP_VERSION

BACKUP_FORMAT = "mesa_settings_backup"
BACKUP_SCHEMA_VERSION = 1
MAX_BACKUP_BYTES = 2 * 1024 * 1024  # 2 MiB safety cap
MAX_SCAN_DEPTH = 32

# Strict allowlist of transferable app_settings.json keys
EXPORTABLE_GENERAL_SETTING_KEYS: tuple[str, ...] = (
    "include_consultation_time",
    "hotkey_record_enabled",
    "hotkey_minigui_enabled",
    "minigui_topmost",
    "minigui_layout",
    "appearance_mode",
    "audio_retention_mode",
)

VALID_MINIGUI_LAYOUTS = ("vertical", "horizontal")
VALID_APPEARANCE_MODES = ("system", "light", "dark")
VALID_AUDIO_RETENTION_MODES = ("keep_until_confirm_or_exit", "delete_on_soap_receipt")

# Forbidden key fragments anywhere inside the JSON payload (case-insensitive)
FORBIDDEN_KEY_FRAGMENTS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "appkey",
    "amivoice_key",
    "bedrock_key",
    "access_key",
    "secret",
    "token",
    "password",
    "credential",
    "profiles",
    "profile_id",
    "terms_consent",
    "security",
    "endpoint",
    "hmac",
)

GENERAL_SETTING_LABELS: Dict[str, str] = {
    "include_consultation_time": "診察時間の自動追記",
    "hotkey_record_enabled": "録音ショートカット（Ctrl+Alt+R）",
    "hotkey_minigui_enabled": "miniGUI 切替ショートカット（Ctrl+Alt+M）",
    "minigui_topmost": "miniGUI 最前面固定",
    "minigui_layout": "miniGUI レイアウト（縦長/横長）",
    "appearance_mode": "外観テーマ（システム/ライト/ダーク）",
    "audio_retention_mode": "送信後の音声の扱い（一時保持/即時削除）",
}


class SettingsTransferError(ValueError):
    """Raised when a settings backup file fails format or safety validation."""


@dataclass(frozen=True)
class ParsedSettingsBackup:
    """Validated backup payload ready for confirmation and selective import."""

    source_path: str
    app_version: str
    exported_at: str
    prompt: Optional[str]
    dictionary: Optional[dict]
    general_settings: Optional[dict]

    @property
    def dictionary_term_count(self) -> int:
        if not isinstance(self.dictionary, dict):
            return 0
        terms = self.dictionary.get("terms")
        return len(terms) if isinstance(terms, list) else 0

    def available_sections(self) -> List[str]:
        sections: List[str] = []
        if self.prompt is not None:
            sections.append("prompt")
        if self.dictionary is not None:
            sections.append("dictionary")
        if self.general_settings is not None:
            sections.append("general_settings")
        return sections

    def describe_for_confirmation(self) -> str:
        """Build a concise Japanese summary for the import confirmation dialog."""
        lines: List[str] = []
        if self.exported_at or self.app_version:
            meta_parts: List[str] = []
            if self.app_version:
                meta_parts.append(f"MeSA v{self.app_version}")
            if self.exported_at:
                meta_parts.append(self.exported_at)
            lines.append(f"作成元: {' / '.join(meta_parts)}")
            lines.append("")

        lines.append("以下の項目を現在の設定へ上書きインポートします：")
        if self.prompt is not None:
            lines.append(f"・ユーザープロンプト（{len(self.prompt)} 文字）")
        if self.dictionary is not None:
            enabled_txt = "有効" if self.dictionary.get("enabled", True) else "無効"
            lines.append(f"・補助辞書（{self.dictionary_term_count} 件 / {enabled_txt}）")
        if self.general_settings is not None:
            labels = [
                GENERAL_SETTING_LABELS.get(k, k)
                for k in EXPORTABLE_GENERAL_SETTING_KEYS
                if k in self.general_settings
            ]
            lines.append(f"・一般設定（{len(labels)} 項目: {'、'.join(labels)}）")

        lines.append("")
        lines.append("※ API キー・接続プロファイル・録音データ・利用規約同意履歴は")
        lines.append("   このファイルに含まれておらず、変更されません。")
        return "\n".join(lines)


def _scan_for_forbidden_keys(obj: Any, path: str = "$", *, _depth: int = 0) -> None:
    if _depth > MAX_SCAN_DEPTH:
        raise SettingsTransferError(
            f"バックアップファイルの階層が深すぎます（上限 {MAX_SCAN_DEPTH} 階層）。"
        )
    if isinstance(obj, dict):
        for raw_key, value in obj.items():
            key_str = str(raw_key)
            key_lower = key_str.lower()
            for frag in FORBIDDEN_KEY_FRAGMENTS:
                if frag in key_lower:
                    raise SettingsTransferError(
                        f"安全のため、認証情報や禁止キー（{key_str}）を含むバックアップは読み込めません。"
                    )
            _scan_for_forbidden_keys(value, f"{path}.{key_str}", _depth=_depth + 1)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_for_forbidden_keys(item, f"{path}[{idx}]", _depth=_depth + 1)


def _validate_dictionary_section(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise SettingsTransferError("補助辞書データの形式が不正です（JSON オブジェクトが必要）。")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise SettingsTransferError("補助辞書の enabled が真偽値ではありません。")
    instruction = raw.get("instruction", "")
    if not isinstance(instruction, str):
        raise SettingsTransferError("補助辞書の instruction が文字列ではありません。")
    terms = raw.get("terms", [])
    if not isinstance(terms, list):
        raise SettingsTransferError("補助辞書の terms が配列ではありません。")

    cleaned_terms: List[dict] = []
    for idx, entry in enumerate(terms):
        if not isinstance(entry, dict):
            raise SettingsTransferError(f"補助辞書の項目 #{idx + 1} が不正です。")
        canonical = entry.get("canonical")
        readings = entry.get("readings", [])
        category = entry.get("category", "")
        if not isinstance(canonical, str) or not canonical.strip():
            raise SettingsTransferError(f"補助辞書の項目 #{idx + 1} に有効な canonical がありません。")
        if not isinstance(readings, list) or not all(isinstance(r, str) for r in readings):
            raise SettingsTransferError(f"補助辞書の項目 #{idx + 1} の readings が不正です。")
        if not isinstance(category, str):
            raise SettingsTransferError(f"補助辞書の項目 #{idx + 1} の category が不正です。")
        cleaned_terms.append(
            {
                "canonical": canonical.strip(),
                "readings": [r.strip() for r in readings if r.strip()],
                "category": category.strip(),
            }
        )

    return {
        "enabled": enabled,
        "instruction": instruction,
        "terms": cleaned_terms,
    }


def _validate_general_settings_section(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise SettingsTransferError("一般設定データの形式が不正です（JSON オブジェクトが必要）。")

    cleaned: dict = {}
    for key in EXPORTABLE_GENERAL_SETTING_KEYS:
        if key not in raw:
            continue
        value = raw[key]
        if key == "minigui_layout":
            if value not in VALID_MINIGUI_LAYOUTS:
                raise SettingsTransferError(f"一般設定 minigui_layout の値が不正です: {value}")
            cleaned[key] = value
        elif key == "appearance_mode":
            norm_mode = value.strip().lower() if isinstance(value, str) else ""
            if norm_mode not in VALID_APPEARANCE_MODES:
                raise SettingsTransferError(f"一般設定 appearance_mode の値が不正です: {value}")
            cleaned[key] = norm_mode
        elif key == "audio_retention_mode":
            norm_ret = value.strip().lower() if isinstance(value, str) else ""
            if norm_ret not in VALID_AUDIO_RETENTION_MODES:
                raise SettingsTransferError(f"一般設定 audio_retention_mode の値が不正です: {value}")
            cleaned[key] = norm_ret
        else:
            if not isinstance(value, bool):
                raise SettingsTransferError(f"一般設定 {key} が真偽値ではありません。")
            cleaned[key] = value

    if not cleaned:
        raise SettingsTransferError("一般設定に有効な設定項目が含まれていません。")
    return cleaned


def build_settings_backup(
    config_manager: Any,
    *,
    include_prompt: bool = True,
    include_dictionary: bool = True,
    include_general_settings: bool = True,
    app_version: str = APP_VERSION,
) -> dict:
    """Build a sanitized, API-key-free settings backup payload."""
    sections: Dict[str, Any] = {}

    if include_prompt:
        sections["prompt"] = str(config_manager.load_soap_instructions())

    if include_dictionary:
        raw_dict = config_manager.load_dictionary()
        sections["dictionary"] = _validate_dictionary_section(raw_dict)

    if include_general_settings:
        current_settings = config_manager.load_app_settings()
        exported_general: Dict[str, Any] = {}
        for key in EXPORTABLE_GENERAL_SETTING_KEYS:
            if key in current_settings:
                exported_general[key] = current_settings[key]
        sections["general_settings"] = _validate_general_settings_section(exported_general)

    if not sections:
        raise SettingsTransferError("エクスポート対象が 1 つも選択されていません。")

    payload = {
        "format": BACKUP_FORMAT,
        "schema_version": BACKUP_SCHEMA_VERSION,
        "app_version": str(app_version),
        "exported_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "sections": sections,
    }
    _scan_for_forbidden_keys(payload)
    return payload


def export_settings_backup(
    config_manager: Any,
    out_path: str | Path,
    *,
    include_prompt: bool = True,
    include_dictionary: bool = True,
    include_general_settings: bool = True,
) -> dict:
    """Atomically write a sanitized settings backup JSON file."""
    payload = build_settings_backup(
        config_manager,
        include_prompt=include_prompt,
        include_dictionary=include_dictionary,
        include_general_settings=include_general_settings,
    )
    atomic_write_json(str(out_path), payload, indent=2, ensure_ascii=False)
    return payload


def parse_and_validate_backup(file_path: str | Path) -> ParsedSettingsBackup:
    """Read and strictly validate a MeSA settings backup JSON file."""
    path = Path(file_path)
    if not path.is_file():
        raise SettingsTransferError(f"ファイルが見つかりません: {path}")

    size = path.stat().st_size
    if size <= 0:
        raise SettingsTransferError("バックアップファイルが空です。")
    if size > MAX_BACKUP_BYTES:
        raise SettingsTransferError("バックアップファイルのサイズが大きすぎます（上限 2 MB）。")

    try:
        # Windows メモ帳等で保存された UTF-8 (BOM 付き) バックアップにも対応
        raw_text = path.read_text(encoding="utf-8-sig")
        data = json.loads(raw_text)
    except Exception as exc:
        raise SettingsTransferError(f"JSON ファイルとして読み込めませんでした: {exc}") from exc

    if not isinstance(data, dict):
        raise SettingsTransferError("バックアップファイルのルート構造が不正です。")

    _scan_for_forbidden_keys(data)

    if data.get("format") != BACKUP_FORMAT:
        raise SettingsTransferError("MeSA の設定バックアップファイルではありません。")

    schema_ver = data.get("schema_version")
    if isinstance(schema_ver, bool) or schema_ver != BACKUP_SCHEMA_VERSION:
        raise SettingsTransferError(f"未対応のバックアップ形式バージョンです: {schema_ver}")

    sections = data.get("sections")
    if not isinstance(sections, dict) or not sections:
        raise SettingsTransferError("バックアップファイル内に有効な設定データがありません。")

    prompt: Optional[str] = None
    if "prompt" in sections and sections["prompt"] is not None:
        if not isinstance(sections["prompt"], str):
            raise SettingsTransferError("プロンプトデータが文字列ではありません。")
        prompt = sections["prompt"]

    dictionary: Optional[dict] = None
    if "dictionary" in sections and sections["dictionary"] is not None:
        dictionary = _validate_dictionary_section(sections["dictionary"])

    general_settings: Optional[dict] = None
    if "general_settings" in sections and sections["general_settings"] is not None:
        general_settings = _validate_general_settings_section(sections["general_settings"])

    if prompt is None and dictionary is None and general_settings is None:
        raise SettingsTransferError("インポート可能な項目が 1 つも含まれていません。")

    raw_app_version = data.get("app_version")
    raw_exported_at = data.get("exported_at")
    app_version = raw_app_version.strip() if isinstance(raw_app_version, str) else ""
    exported_at = raw_exported_at.strip() if isinstance(raw_exported_at, str) else ""

    return ParsedSettingsBackup(
        source_path=str(path),
        app_version=app_version,
        exported_at=exported_at,
        prompt=prompt,
        dictionary=dictionary,
        general_settings=general_settings,
    )


def apply_settings_backup(
    config_manager: Any,
    backup: ParsedSettingsBackup,
    *,
    apply_prompt: bool = True,
    apply_dictionary: bool = True,
    apply_general_settings: bool = True,
) -> List[str]:
    """Apply validated backup sections selectively without touching keys or device state."""
    applied: List[str] = []

    # 半適用防止: 一般設定を書き込む前に読み込み・保存可否を先回り検証する
    preloaded_settings: Optional[dict] = None
    if apply_general_settings and backup.general_settings is not None:
        if (
            hasattr(config_manager, "is_app_settings_save_permitted")
            and not config_manager.is_app_settings_save_permitted()
        ):
            raise SettingsTransferError(
                "app_settings.json が破損または読み込み不能な状態のため、インポートを中止しました。"
            )
        preloaded_settings = config_manager.load_app_settings()
        if not isinstance(preloaded_settings, dict):
            raise SettingsTransferError("現在の一般設定を読み込めなかったため、インポートを中止しました。")

    if apply_prompt and backup.prompt is not None:
        config_manager.save_soap_instructions(backup.prompt)
        applied.append("prompt")

    if apply_dictionary and backup.dictionary is not None:
        config_manager.save_dictionary(backup.dictionary)
        applied.append("dictionary")

    if apply_general_settings and backup.general_settings is not None and preloaded_settings is not None:
        for key in EXPORTABLE_GENERAL_SETTING_KEYS:
            if key in backup.general_settings:
                preloaded_settings[key] = backup.general_settings[key]
        config_manager.save_app_settings(preloaded_settings)
        applied.append("general_settings")

    return applied
