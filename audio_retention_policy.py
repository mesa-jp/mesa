"""MeSA 録音音声の保持・削除ポリシーおよび「ファイル＋DEK 同期破棄」モジュール。

【設計目的】
1. 削除タイミング判定の分離（ステップ 2 将来拡張への布石）:
   - ステップ 1（現行）では `DELETE_ON_SOAP_RECEIPT`（SOAP 受領時削除／未送信で終了時削除）を既定とし、
     将来の `KEEP_UNTIL_CONFIRM_OR_EXIT`（医師の確認完了時またはアプリ終了時に鍵ごと破棄）へ
     UI・設定トグルだけで安全に切り替えられる構造を用意する。
2. ファイル削除と DEK 破棄の一体実行（全削除経路の単一窓口）:
   - 手動削除・SOAP 受領後自動削除・終了時パージ・起動時空クラッシュ清掃など、
     すべての削除経路を `delete_recording_with_dek()` に集約する。
   - `.mesaenc` 削除時は **削除前に 48B ヘッダから `rec_id` を読み取り**、
     ファイル削除が成功した場合（または既にファイル不在の場合）にのみ対応する DEK を即座に破棄する。
   - ファイルが他プロセスにロックされ削除失敗した場合は DEK を先に消さず整合性を保全する
     （残存ファイルが鍵不在のゾンビ化する事故を防ぎ、ユーザーへ残存警告を出す）。
   - 旧 `.wav` 削除時は従来どおり `.wav` および同名 `.meta` のみを削除し、DEK ストアには触れない。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import os
import time
from typing import Callable, Optional

from encrypted_audio_container import (
    MESAENC_EXTENSION,
    MESAENC_MAGIC,
    parse_mesaenc_header_file,
)
from recording_key_store import RecordingKeyStore, RecordingKeyStoreError


class AudioRetentionMode(str, Enum):
    """録音音声の保持・自動削除モード。"""

    DELETE_ON_SOAP_RECEIPT = "delete_on_soap_receipt"
    KEEP_UNTIL_CONFIRM_OR_EXIT = "keep_until_confirm_or_exit"


@dataclass(frozen=True)
class RetentionDecision:
    """送信完了後などの削除可否判定結果。"""

    should_delete: bool
    reason: str
    policy_mode: AudioRetentionMode


@dataclass(frozen=True)
class DeletionOutcome:
    """1 件の録音ファイル削除（および付随 DEK / 旧 .meta 破棄）の実行結果。"""

    file_deleted: bool
    dek_deleted: bool
    meta_deleted: bool = True
    rec_id: Optional[str] = None
    error: Optional[str] = None


def _default_remove_file_with_retry(
    path: str,
    max_attempts: int = 5,
    base_delay: float = 0.05,
) -> bool:
    """Windows Defender 等の一時ロック耐性を持たせたファイル削除ヘルパー。"""
    if not path or not os.path.exists(path):
        return True
    for attempt in range(max_attempts):
        try:
            os.remove(path)
            return not os.path.exists(path)
        except FileNotFoundError:
            return True
        except OSError:
            if attempt + 1 < max_attempts:
                time.sleep(base_delay * (attempt + 1))
    return not os.path.exists(path)


def _extract_rec_id_if_mesaenc(filepath: str) -> Optional[str]:
    """対象ファイルが `.mesaenc`（または先頭 `b"MSEN"`）の場合に 48B ヘッダから `rec_id` を取得する。"""
    if not filepath or not os.path.exists(filepath):
        return None
    is_mesaenc_ext = filepath.lower().endswith(MESAENC_EXTENSION)
    try:
        with open(filepath, "rb") as fh:
            head = fh.read(24)
    except OSError:
        return None

    if len(head) >= 24 and head[:4] == MESAENC_MAGIC:
        # 未知フォーマットバージョンでも rec_id (8..24) を安全に取得して DEK 破棄に使えるようにする
        return head[8:24].hex()

    if is_mesaenc_ext:
        header, _, _ = parse_mesaenc_header_file(filepath)
        if header is not None:
            return header.rec_id
    return None


def delete_recording_with_dek(
    filepath: str,
    key_store: Optional[RecordingKeyStore] = None,
    *,
    remove_file_fn: Optional[Callable[[str], bool]] = None,
    known_rec_id: Optional[str] = None,
) -> DeletionOutcome:
    """録音ファイル (`.mesaenc` / 旧 `.wav`) と付随データ（DEK または `.meta`）を一体削除する。

    - `.mesaenc`: 削除前にヘッダから `rec_id` を読み取り、ファイル削除成功後にのみ `key_store.delete_key(rec_id)` を実行。
    - 旧 `.wav`: ファイル削除成功後に同名 `.meta` も削除（DEK ストアには触れない）。
    - ファイル削除がロック等で失敗した場合は `file_deleted=False, dek_deleted=False` を返し、
      DEK を先に消して残存ファイルが復号不能になる事故を防ぐ。
    """
    if not filepath or not isinstance(filepath, str):
        return DeletionOutcome(
            file_deleted=False,
            dek_deleted=False,
            meta_deleted=False,
            error="invalid_filepath",
        )

    remover = remove_file_fn if remove_file_fn is not None else _default_remove_file_with_retry
    rec_id = known_rec_id or _extract_rec_id_if_mesaenc(filepath)

    # 1. 本体ファイルの削除
    file_existed = os.path.exists(filepath)
    if file_existed:
        try:
            file_deleted = bool(remover(filepath))
        except Exception as exc:
            return DeletionOutcome(
                file_deleted=False,
                dek_deleted=False,
                meta_deleted=False,
                rec_id=rec_id,
                error=str(exc),
            )
    else:
        file_deleted = True

    if not file_deleted:
        # ファイルが残存している状態で DEK だけ先に消すことはしない（整合性保全）
        return DeletionOutcome(
            file_deleted=False,
            dek_deleted=False,
            meta_deleted=False,
            rec_id=rec_id,
            error="file_locked_or_undeletable",
        )

    # 2. 付随 DEK の同期破棄 (.mesaenc)
    dek_deleted = True
    dek_err: Optional[str] = None
    if rec_id and key_store is not None:
        try:
            key_store.delete_key(rec_id)
            dek_deleted = True
        except RecordingKeyStoreError as exc:
            dek_deleted = False
            dek_err = str(exc)
        except Exception as exc:
            dek_deleted = False
            dek_err = str(exc)

    # 3. レガシー .meta サイドカーの削除 (.wav 互換)
    meta_deleted = True
    if not filepath.lower().endswith(MESAENC_EXTENSION):
        meta_path = os.path.splitext(filepath)[0] + ".meta"
        if os.path.exists(meta_path):
            try:
                meta_deleted = bool(remover(meta_path))
            except Exception:
                meta_deleted = False

    return DeletionOutcome(
        file_deleted=True,
        dek_deleted=dek_deleted,
        meta_deleted=meta_deleted,
        rec_id=rec_id,
        error=dek_err,
    )


class AudioRetentionPolicy:
    """録音音声の保持・削除タイミングを判定するポリシーエンジン（Fail-Closed ホワイトリスト方式）。"""

    def __init__(self, mode: AudioRetentionMode = AudioRetentionMode.DELETE_ON_SOAP_RECEIPT) -> None:
        if not isinstance(mode, AudioRetentionMode):
            raise ValueError(f"未対応の保持モードです: {mode!r}")
        self.mode = mode

    @staticmethod
    def is_soap_receipt_deletion_allowed_by_whitelist(
        env: str,
        send_mode: str,
        is_external: bool,
    ) -> bool:
        """既存 B04 ホワイトリストと完全一致する削除許可判定（未知・型不正・外部音声はすべて False）。"""
        try:
            if is_external is not False:
                return False
            if not isinstance(env, str) or not isinstance(send_mode, str):
                return False
            if env == "PRODUCTION" and send_mode == "normal":
                return True
            if env == "TEST" and send_mode == "normal":
                return True
            return False
        except Exception:
            return False

    def should_delete_after_soap(
        self,
        *,
        env: str,
        send_mode: str,
        is_external: bool,
    ) -> RetentionDecision:
        """SOAP 下書き受領・画面表示成功直後に元音声を自動削除すべきか判定する。"""
        if is_external is not False:
            return RetentionDecision(
                should_delete=False,
                reason="external_audio_protected",
                policy_mode=self.mode,
            )
        if not self.is_soap_receipt_deletion_allowed_by_whitelist(env, send_mode, is_external):
            return RetentionDecision(
                should_delete=False,
                reason="keep_mode_or_not_whitelisted",
                policy_mode=self.mode,
            )
        if self.mode == AudioRetentionMode.DELETE_ON_SOAP_RECEIPT:
            return RetentionDecision(
                should_delete=True,
                reason="delete_on_soap_receipt",
                policy_mode=self.mode,
            )
        return RetentionDecision(
            should_delete=False,
            reason="deferred_until_confirm_or_exit",
            policy_mode=self.mode,
        )

    def should_purge_on_exit(self, *, is_prod_recording: bool) -> bool:
        """アプリ終了時に残存する本番録音の削除確認・パージ対象とすべきか判定する。"""
        return bool(is_prod_recording)
