"""AI 接続プロファイル用 API キー保管ヘルパー（Windows 資格情報マネージャー / keyring）。

注意:
- 録音 WAV の HMAC 改ざん検知署名鍵は key_vault_manager.py 専用であり、本モジュールとは完全に分離する。
- 単一キー型（Google AI Studio）は既存の credential_ref をそのままアカウント名として維持し 100% 後方互換とする。
- 複数キー型（AmiVoice + Bedrock、将来のオンプレ STT + LLM 等）は
  "{credential_ref}:stt" / "{credential_ref}:llm" のスロット形式で安全に分離保存する。
"""

from __future__ import annotations

from enum import Enum
import sys
from typing import Iterable, Optional

import keyring

from app_paths import get_keyring_service_name

# Windows 資格情報マネージャー (CredWriteW) の 1 エントリ上限 2,560 バイト (UTF-16LE: 1,280 文字) 対策。
# Amazon Bedrock 短期 API キー (ABSK... 約 1,300〜2,000 文字超) を安全に分割保存・復元する。
CHUNKED_SECRET_PREFIX = "__MESA_CHUNKED_V1__:"
MAX_SINGLE_ENTRY_UTF16_BYTES = 2048  # 1,024 ASCII 文字相当（2,560B 上限に対し安全余裕）
CHUNK_MAX_UTF16_BYTES = 1800         # 1 チャンクあたり最大 900 ASCII 文字相当
MAX_SECRET_CHUNKS = 64


def _split_secret_for_windows_keyring(secret: str, max_utf16_bytes: int = CHUNK_MAX_UTF16_BYTES) -> list[str]:
    """UTF-16LE バイト長が max_utf16_bytes 以下になるよう文字列を安全に分割する。"""
    chunks: list[str] = []
    buf: list[str] = []
    buf_bytes = 0
    for ch in secret:
        ch_bytes = len(ch.encode("utf-16-le"))
        if buf and buf_bytes + ch_bytes > max_utf16_bytes:
            chunks.append("".join(buf))
            buf = [ch]
            buf_bytes = ch_bytes
        else:
            buf.append(ch)
            buf_bytes += ch_bytes
    if buf:
        chunks.append("".join(buf))
    return chunks


class CredentialSlot(str, Enum):
    """プロファイル内の資格情報スロット種別。"""

    PRIMARY = "primary"  # 既存単一キー（Google AI Studio 等: account = credential_ref）
    STT = "stt"          # 2段階型 STT キー（AmiVoice API キー等: account = "{credential_ref}:stt"）
    LLM = "llm"          # 2段階型 LLM キー（Amazon Bedrock API キー等: account = "{credential_ref}:llm"）


class ProfileCredentialStore:
    """AI 接続プロファイルの秘密鍵を keyring で読み書きするヘルパー。"""

    def __init__(
        self,
        service_name: Optional[str] = None,
        keyring_module=None,
    ):
        self._service_name = service_name
        self._keyring = keyring_module if keyring_module is not None else keyring

    @property
    def service_name(self) -> str:
        return self._service_name if self._service_name else get_keyring_service_name()

    @staticmethod
    def account_name(credential_ref: str, slot: CredentialSlot = CredentialSlot.PRIMARY) -> str:
        """credential_ref とスロットから keyring 用のアカウント名を解決する。"""
        ref = (credential_ref or "").strip()
        if not ref:
            raise ValueError("credential_ref が空です。")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in ref) or ":part" in ref.lower():
            raise ValueError("credential_ref に不正な制御文字または予約サフィックスが含まれています。")
        if slot == CredentialSlot.PRIMARY:
            return ref
        return f"{ref}:{slot.value}"

    def _ensure_secure_default_backend(self) -> None:
        """本番デフォルト keyring 利用時 (Windows) に WinVaultKeyring 以外への平文保存を防止する。"""
        if self._keyring is not keyring or sys.platform != "win32":
            return
        try:
            backend = self._keyring.get_keyring()
            from keyring.backends.Windows import WinVaultKeyring
            if not isinstance(backend, WinVaultKeyring):
                raise RuntimeError(
                    f"安全でない keyring バックエンド ({type(backend).__name__}) のため API キー保存を拒否しました。"
                )
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(
                f"Windows 資格情報マネージャーの検証に失敗したため API キー保存を拒否しました: {exc}"
            ) from exc

    def _read_existing_chunk_count(self, acct: str) -> int:
        try:
            existing = self._keyring.get_password(self.service_name, acct)
            return self._parse_chunk_count(existing)
        except Exception:
            return 0

    def _cleanup_chunk_range(self, acct: str, start_idx: int, end_idx_exclusive: int) -> None:
        for idx in range(max(0, start_idx), max(0, end_idx_exclusive)):
            try:
                self._keyring.delete_password(self.service_name, self._chunk_account_name(acct, idx))
            except Exception:
                pass

    def _cleanup_orphan_chunks(self, acct: str) -> None:
        """破損マーカーまたはエントリ不在時でも :part0 から連続残存する旧チャンクを掃除する。"""
        for idx in range(MAX_SECRET_CHUNKS):
            part_acct = self._chunk_account_name(acct, idx)
            try:
                exists = self._keyring.get_password(self.service_name, part_acct)
            except Exception:
                exists = None
            if exists is None:
                break
            try:
                self._keyring.delete_password(self.service_name, part_acct)
            except Exception:
                pass

    @staticmethod
    def _chunk_account_name(account: str, index: int) -> str:
        return f"{account}:part{index}"

    @staticmethod
    def _parse_chunk_count(raw_value: Optional[str]) -> int:
        if not isinstance(raw_value, str):
            return 0
        stripped = raw_value.strip()
        if not stripped.startswith(CHUNKED_SECRET_PREFIX):
            return 0
        try:
            count = int(stripped[len(CHUNKED_SECRET_PREFIX):])
        except ValueError:
            return -1
        if 1 <= count <= MAX_SECRET_CHUNKS:
            return count
        return -1

    def get_account_secret(self, account: str) -> Optional[str]:
        """アカウント名を指定して秘密値を取得する（長尺キーの自動チャンク復元対応）。"""
        acct = (account or "").strip()
        if not acct:
            return None
        val = self._keyring.get_password(self.service_name, acct)
        if not isinstance(val, str) or not val.strip():
            return None
        stripped = val.strip()
        chunk_count = self._parse_chunk_count(stripped)
        if chunk_count < 0:
            # 破損マーカーは Fail-Closed
            return None
        if chunk_count == 0:
            return stripped

        parts: list[str] = []
        for idx in range(chunk_count):
            part_val = self._keyring.get_password(self.service_name, self._chunk_account_name(acct, idx))
            if not isinstance(part_val, str) or not part_val:
                # いずれかのチャンク欠損時は不完全なキーを返さず Fail-Closed
                return None
            parts.append(part_val)
        combined = "".join(parts).strip()
        return combined or None

    def set_account_secret(self, account: str, secret: str) -> list[str]:
        """アカウント名を指定して秘密値を保存し、実際に書き込んだ keyring アカウント名一覧を返す。

        短尺キー (UTF-16LE 2,048B 以下) は従来どおり単一エントリに保存し、
        長尺キー (Amazon Bedrock 短期キー等) は Windows CredWrite 上限 (2,560B) を回避するため自動分割保存する。
        """
        acct = (account or "").strip()
        if not acct:
            raise ValueError("account が空です。")
        cleaned = (secret or "").strip()
        if not cleaned:
            self.delete_account_secret(acct)
            return []

        utf16_len = len(cleaned.encode("utf-16-le"))
        self._ensure_secure_default_backend()
        old_chunk_count = self._read_existing_chunk_count(acct)

        if utf16_len <= MAX_SINGLE_ENTRY_UTF16_BYTES and not cleaned.startswith(CHUNKED_SECRET_PREFIX):
            self._keyring.set_password(self.service_name, acct, cleaned)
            # 旧長尺保存時のオーファンチャンク残留を防止（新値の保存成功後に掃除）
            if old_chunk_count > 0:
                self._cleanup_chunk_range(acct, 0, old_chunk_count)
            elif old_chunk_count < 0:
                self._cleanup_orphan_chunks(acct)
            return [acct]

        chunks = _split_secret_for_windows_keyring(cleaned, CHUNK_MAX_UTF16_BYTES)
        if len(chunks) > MAX_SECRET_CHUNKS:
            raise ValueError(f"秘密値が長すぎるため保存できません (chunks={len(chunks)}).")

        # 注: Windows CredWrite に複数エントリ横断のトランザクションはないため、
        # 新マーカー書込成功後にのみ縮小分の旧チャンクを削除する。
        # 途中失敗時は新規書込分をロールバックし、読出側は破損検知で Fail-Closed とする。
        written: list[str] = []
        try:
            for idx, chunk in enumerate(chunks):
                part_acct = self._chunk_account_name(acct, idx)
                self._keyring.set_password(self.service_name, part_acct, chunk)
                written.append(part_acct)
            marker = f"{CHUNKED_SECRET_PREFIX}{len(chunks)}"
            self._keyring.set_password(self.service_name, acct, marker)
            written.append(acct)
        except Exception:
            for w_acct in reversed(written):
                try:
                    self._keyring.delete_password(self.service_name, w_acct)
                except Exception:
                    pass
            raise

        if old_chunk_count > len(chunks):
            self._cleanup_chunk_range(acct, len(chunks), old_chunk_count)
        elif old_chunk_count < 0:
            # 破損マーカーで以前の長さが不明な場合、新チャンク範囲外に残る断片を掃除
            for idx in range(len(chunks), MAX_SECRET_CHUNKS):
                part_acct = self._chunk_account_name(acct, idx)
                try:
                    exists = self._keyring.get_password(self.service_name, part_acct)
                except Exception:
                    exists = None
                if exists is None:
                    break
                try:
                    self._keyring.delete_password(self.service_name, part_acct)
                except Exception:
                    pass
        return written

    def delete_account_secret(self, account: str, *, raise_on_error: bool = False) -> bool:
        """アカウント名を指定して秘密値を削除する（分割保存・破損マーカー・孤立チャンクも含めて削除）。"""
        acct = (account or "").strip()
        if not acct:
            return False

        parsed = self._read_existing_chunk_count(acct)
        if parsed > 0:
            self._cleanup_chunk_range(acct, 0, parsed)
        else:
            # 破損マーカー (parsed < 0) またはメイン不在時でも孤立チャンク断片を掃除
            self._cleanup_orphan_chunks(acct)

        try:
            self._keyring.delete_password(self.service_name, acct)
            return True
        except Exception:
            if raise_on_error:
                raise
            return False

    def get_secret(
        self,
        credential_ref: str,
        slot: CredentialSlot = CredentialSlot.PRIMARY,
        *,
        override: Optional[str] = None,
    ) -> Optional[str]:
        """指定スロットの秘密値を取得する（override 優先、os.environ へのフォールバックなし）。"""
        if override is not None:
            stripped = override.strip()
            if stripped:
                return stripped
        ref = (credential_ref or "").strip()
        if not ref:
            return None
        acct = self.account_name(ref, slot)
        return self.get_account_secret(acct)

    def set_secret(
        self,
        credential_ref: str,
        secret: str,
        slot: CredentialSlot = CredentialSlot.PRIMARY,
    ) -> None:
        """指定スロットに秘密値を保存する。空文字指定時は削除扱いとする。"""
        acct = self.account_name(credential_ref, slot)
        cleaned = (secret or "").strip()
        if not cleaned:
            self.delete_secret(credential_ref, slot)
            return
        self.set_account_secret(acct, cleaned)

    def delete_secret(
        self,
        credential_ref: str,
        slot: CredentialSlot = CredentialSlot.PRIMARY,
    ) -> bool:
        """指定スロットの秘密値を削除する（未登録時は例外を握りつぶして False を返す）。"""
        ref = (credential_ref or "").strip()
        if not ref:
            return False
        acct = self.account_name(ref, slot)
        return self.delete_account_secret(acct, raise_on_error=False)

    def delete_all_for_profile(self, credential_ref: str) -> None:
        """プロファイル削除時に全スロット（primary / stt / llm）を漏れなく削除する。"""
        for slot in (CredentialSlot.PRIMARY, CredentialSlot.STT, CredentialSlot.LLM):
            self.delete_secret(credential_ref, slot)

    def has_secret(
        self,
        credential_ref: str,
        slot: CredentialSlot = CredentialSlot.PRIMARY,
    ) -> bool:
        """指定スロットに秘密値が保存されているかを返す（値自体は露出しない）。"""
        try:
            return bool(self.get_secret(credential_ref, slot))
        except Exception:
            return False

    def collect_secrets_for_refs(
        self,
        credential_refs: Iterable[str],
        slots: Iterable[CredentialSlot] = (
            CredentialSlot.PRIMARY,
            CredentialSlot.STT,
            CredentialSlot.LLM,
        ),
    ) -> list[str]:
        """ログ完全一致マスク用に、保存済み秘密値一覧を安全に収集する。"""
        found: list[str] = []
        seen: set[str] = set()
        for ref in credential_refs:
            if not ref or not isinstance(ref, str):
                continue
            for slot in slots:
                try:
                    val = self.get_secret(ref, slot)
                except Exception:
                    val = None
                if val and val not in seen:
                    seen.add(val)
                    found.append(val)
        return found
