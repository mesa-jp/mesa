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
        val = self._keyring.get_password(self.service_name, acct)
        return val.strip() if isinstance(val, str) and val.strip() else None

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
        self._keyring.set_password(self.service_name, acct, cleaned)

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
        try:
            self._keyring.delete_password(self.service_name, acct)
            return True
        except Exception:
            return False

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
