"""MeSA セッション中メモリ専用 SOAP キャッシュ（Step 2C）。

【セキュリティ・設計原則】
1. メモリ（RAM）限定・ディスク書き出しゼロ:
   - 送信済み音声ごとの SOAP 下書き（医師の手直し後を含む）・タイムスタンプ対応表・
     状態（`sent` / `copied`）をアプリ起動中のメモリ上のみで保持し、ディスクへ一切保存しない。
2. 確実な解放とメモリ上限:
   - 最大保持件数（既定 100 件）を超過した場合は、古い `[コピー済]` エントリから優先的に解放する
     （全件未コピーの場合のみ最古の `[送信済]` を解放）。
   - 手動削除時は対象エントリを即削除し、アプリ終了時は `clear()` で全件破棄する。
3. 終了時自動削除対象の厳格分離:
   - `auto_delete_on_exit=True` は「モード A（一時保持）の通常送信（`send_mode="normal"`）かつ
     内部録音（`is_external=False`）」のみに限定する。
   - テスト環境の明示的な `⚡ 音声を残して送信`（`is_test_keep_mode=True`）および外部音声
     （`is_external=True`）は終了時自動削除対象から確実に除外する。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import os
import time
from typing import Optional

DEFAULT_MAX_CACHE_ENTRIES = 100
STATUS_SENT = "sent"
STATUS_COPIED = "copied"


def normalize_cache_key(filepath: str) -> str:
    """ファイルパスをプラットフォーム正規化済みキーへ変換する。"""
    if not filepath or not isinstance(filepath, str):
        return ""
    return os.path.normcase(os.path.abspath(filepath))


@dataclass
class SessionSoapEntry:
    """1 件の送信済み録音に紐づくセッション中オンメモリ SOAP 情報。"""

    filepath: str
    display_label: str
    soap_text: str
    status: str = STATUS_SENT
    timestamp_map: dict[str, float] = field(default_factory=dict)
    has_timestamps: bool = False
    env: str = "TEST"
    is_test_keep_mode: bool = False
    is_external: bool = False
    auto_delete_on_exit: bool = False
    rec_id: Optional[str] = None
    updated_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if self.status not in (STATUS_SENT, STATUS_COPIED):
            self.status = STATUS_SENT
        if self.is_external or self.is_test_keep_mode:
            # 外部音声およびテスト検証用の明示保持は終了時自動削除対象にしない
            self.auto_delete_on_exit = False
        self.timestamp_map = dict(self.timestamp_map or {})


class SessionSoapCache:
    """起動中セッション限定（RAM のみ）の SOAP 下書き・状態・タイムスタンプ管理ストア。"""

    def __init__(self, *, max_entries: int = DEFAULT_MAX_CACHE_ENTRIES) -> None:
        if not isinstance(max_entries, int) or isinstance(max_entries, bool) or max_entries < 1:
            raise ValueError("max_entries は 1 以上の整数である必要があります。")
        self._max_entries = max_entries
        self._entries: OrderedDict[str, SessionSoapEntry] = OrderedDict()

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def __len__(self) -> int:
        return len(self._entries)

    def _evict_if_needed(self) -> None:
        while len(self._entries) > self._max_entries:
            # 古い [コピー済] エントリを優先的に解放し、未コピーの作業中下書きを守る
            evict_key: Optional[str] = None
            for k, entry in self._entries.items():
                if entry.status == STATUS_COPIED:
                    evict_key = k
                    break
            if evict_key is None:
                evict_key = next(iter(self._entries))
            self._entries.pop(evict_key, None)

    def put(self, entry: SessionSoapEntry) -> SessionSoapEntry:
        key = normalize_cache_key(entry.filepath)
        if not key:
            raise ValueError("filepath が空のためセッションキャッシュへ登録できません。")
        entry.filepath = os.path.abspath(entry.filepath)
        entry.updated_at = time.time()
        if key in self._entries:
            self._entries.move_to_end(key)
        self._entries[key] = entry
        self._evict_if_needed()
        return entry

    def get(self, filepath: Optional[str]) -> Optional[SessionSoapEntry]:
        if not filepath:
            return None
        key = normalize_cache_key(filepath)
        return self._entries.get(key)

    def contains(self, filepath: Optional[str]) -> bool:
        return self.get(filepath) is not None

    def get_status(self, filepath: Optional[str]) -> Optional[str]:
        entry = self.get(filepath)
        return entry.status if entry is not None else None

    def remove(self, filepath: Optional[str]) -> Optional[SessionSoapEntry]:
        if not filepath:
            return None
        key = normalize_cache_key(filepath)
        return self._entries.pop(key, None)

    def update_text(
        self,
        filepath: Optional[str],
        soap_text: str,
        *,
        mark_unsaved_if_changed: bool = False,
    ) -> bool:
        entry = self.get(filepath)
        if entry is None:
            return False
        changed = entry.soap_text != soap_text
        entry.soap_text = soap_text
        entry.updated_at = time.time()
        if changed and mark_unsaved_if_changed and entry.status == STATUS_COPIED:
            entry.status = STATUS_SENT
        key = normalize_cache_key(entry.filepath)
        if key in self._entries:
            self._entries.move_to_end(key)
        return True

    def mark_copied(self, filepath: Optional[str]) -> bool:
        entry = self.get(filepath)
        if entry is None:
            return False
        entry.status = STATUS_COPIED
        entry.updated_at = time.time()
        return True

    def get_uncopied_entries(self) -> list[SessionSoapEntry]:
        return [e for e in self._entries.values() if e.status != STATUS_COPIED]

    def has_uncopied_entries(self) -> bool:
        return any(e.status != STATUS_COPIED for e in self._entries.values())

    def get_auto_delete_on_exit_paths(self) -> list[str]:
        """アプリ通常終了時に自動削除すべきモード A 一時保持音声のパス一覧を返す。"""
        return [
            e.filepath
            for e in self._entries.values()
            if e.auto_delete_on_exit and not e.is_external and not e.is_test_keep_mode
        ]

    def clear(self) -> None:
        """メモリ上の全 SOAP テキスト・タイムスタンプ対応表を解放する。"""
        for entry in self._entries.values():
            entry.soap_text = ""
            entry.timestamp_map.clear()
        self._entries.clear()
