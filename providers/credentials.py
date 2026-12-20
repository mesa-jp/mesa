"""AI 接続プロファイル用 API キー保管ヘルパー（Windows 資格情報マネージャー / keyring）。

注意:
- 録音 WAV の HMAC 改ざん検知署名鍵は key_vault_manager.py 専用であり、本モジュールとは完全に分離する。
- 単一キー型（Google AI Studio）は既存の credential_ref をそのままアカウント名として維持し 100% 後方互換とする。
- 複数キー型（AmiVoice + Bedrock、将来のオンプレ STT + LLM 等）は
  "{credential_ref}:stt" / "{credential_ref}:llm" のスロット形式で安全に分離保存する。
"""

from __future__ import annotations

from enum import Enum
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
        if slot == CredentialSlot.PRIMARY:
            return ref
        return f"{ref}:{slot.value}"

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
        if utf16_len <= MAX_SINGLE_ENTRY_UTF16_BYTES and not cleaned.startswith(CHUNKED_SECRET_PREFIX):
            self._keyring.set_password(self.service_name, acct, cleaned)
            return [acct]

        chunks = _split_secret_for_windows_keyring(cleaned, CHUNK_MAX_UTF16_BYTES)
        if len(chunks) > MAX_SECRET_CHUNKS:
            raise ValueError(f"秘密値が長すぎるため保存できません (chunks={len(chunks)}).")

        written: list[str] = []
        try:
            for idx, chunk in enumerate(chunks):
                part_acct = self._chunk_account_name(acct, idx)
                self._keyring.set_password(self.service_name, part_acct, chunk)
                written.append(part_acct)
            marker = f"{CHUNKED_SECRET_PREFIX}{len(chunks)}"
            self._keyring.set_password(self.service_name, acct, marker)
            written.append(acct)
            return written
        except Exception:
            for w_acct in reversed(written):
                try:
                    self._keyring.delete_password(self.service_name, w_acct)
                except Exception:
                    pass
            raise

    def delete_account_secret(self, account: str, *, raise_on_error: bool = False) -> bool:
        """アカウント名を指定して秘密値を削除する（分割保存時は全チャンクも含めて削除）。"""
        acct = (account or "").strip()
        if not acct:
            return False

        chunk_count = 0
        try:
            existing = self._keyring.get_password(self.service_name, acct)
            parsed = self._parse_chunk_count(existing)
            if parsed > 0:
                chunk_count = parsed
        except Exception:
            chunk_count = 0

        for idx in range(chunk_count):
            try:
                self._keyring.delete_password(self.service_name, self._chunk_account_name(acct, idx))
            except Exception:
                pass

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
