"""recording_key_store.py の包括的単体テスト。"""

from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from recording_key_store import (
    DEK_ACCOUNT_PREFIX,
    DEK_BYTE_LENGTH,
    DEK_SCHEMA_VERSION,
    ENV_PROD,
    ENV_TEST,
    EnumeratedCredentialEntry,
    InMemoryDekStore,
    RecordingKeyBackendError,
    RecordingKeyCorruptError,
    RecordingKeyRecord,
    RecordingKeySchemaError,
    RecordingKeyStoreError,
    WindowsKeyringDekStore,
    _CREDENTIALW,
    extract_dek_rec_ids_from_entries,
    format_dek_account_name,
    generate_rec_id_hex,
    normalize_recording_env,
    parse_dek_account_name,
    validate_rec_id_hex,
)


class _FakeKeyring:
    """WinVaultKeyring の単一/複合エントリ挙動を模倣するテスト用インメモリ keyring。"""

    def __init__(self) -> None:
        # (service, account) -> raw_value
        self.store: dict[tuple[str, str], str] = {}
        self.latest_account_by_service: dict[str, str] = {}
        self.fail_get = False
        self.fail_set = False
        self.fail_delete = False
        self.corrupt_on_read_once = False

    def get_password(self, service: str, account: str):
        if self.fail_get:
            raise OSError("Simulated Win32 Credential Manager read error")
        if self.corrupt_on_read_once:
            self.corrupt_on_read_once = False
            return '{"v":1,"rec_id":"00000000000000000000000000000000","env":"PROD","dek":"' + ("00" * 32) + '","created_utc_ms":1}'
        return self.store.get((service, account))

    def set_password(self, service: str, account: str, value: str) -> None:
        if self.fail_set:
            raise OSError("Simulated Win32 Credential Manager write error")
        self.store[(service, account)] = value
        self.latest_account_by_service[service] = account

    def delete_password(self, service: str, account: str) -> None:
        if self.fail_delete:
            raise OSError("Simulated Win32 Credential Manager delete error")
        if (service, account) not in self.store:
            err = OSError("Element not found")
            err.winerror = 1168  # type: ignore[attr-defined]
            raise err
        del self.store[(service, account)]
        if self.latest_account_by_service.get(service) == account:
            del self.latest_account_by_service[service]

    def enumerate_entries(self, filter_pattern: str) -> list[EnumeratedCredentialEntry]:
        """WinVaultKeyring と同じ規則（最新は TargetName=service、他は account@service）で列挙する。"""
        entries: list[EnumeratedCredentialEntry] = []
        for (svc, acct) in self.store.keys():
            if self.latest_account_by_service.get(svc) == acct:
                target = svc
            else:
                target = f"{acct}@{svc}"
            entry = EnumeratedCredentialEntry(cred_type=1, target_name=target, user_name=acct)
            if filter_pattern.endswith("*"):
                if target.startswith(filter_pattern[:-1]):
                    entries.append(entry)
            else:
                if target == filter_pattern:
                    entries.append(entry)
        return entries


def _write_dummy_mesaenc_header(path: str, rec_id_hex: str, env_tag: int = 1, version: int = 1) -> None:
    hdr = struct.pack(
        "<4sHBB16sqIHH8s",
        b"MSEN",
        version,
        env_tag,
        0,
        bytes.fromhex(rec_id_hex),
        1_700_000_000_000,
        16000,
        1,
        16,
        b"\x11" * 8,
    )
    with open(path, "wb") as fh:
        fh.write(hdr)


class TestRecordingKeyStoreHelpers(unittest.TestCase):
    def test_validate_and_parse_account_name(self) -> None:
        rid = generate_rec_id_hex()
        self.assertEqual(len(rid), 32)
        self.assertEqual(validate_rec_id_hex(rid), rid)
        acct = format_dek_account_name(rid)
        self.assertEqual(acct, f"{DEK_ACCOUNT_PREFIX}{rid}")
        self.assertEqual(parse_dek_account_name(acct), rid)

        # 不正なアカウント名はすべて None / ValueError
        for bad in (
            None,
            "",
            "cred_1234567890abcdef1234567890abcdef",
            "mesa_audio_vault_primary",
            "mesa_audio_vault_backup",
            f"{DEK_ACCOUNT_PREFIX}{rid.upper()}",  # 大文字不可
            f"{DEK_ACCOUNT_PREFIX}{rid[:-1]}",     # 31文字
            f"{DEK_ACCOUNT_PREFIX}{rid}0",         # 33文字
            f"{DEK_ACCOUNT_PREFIX}zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz",
        ):
            self.assertIsNone(parse_dek_account_name(bad))

        with self.assertRaises(ValueError):
            validate_rec_id_hex(rid.upper())
        with self.assertRaises(ValueError):
            validate_rec_id_hex("not-hex")

    def test_normalize_env(self) -> None:
        self.assertEqual(normalize_recording_env("PROD"), ENV_PROD)
        self.assertEqual(normalize_recording_env("production"), ENV_PROD)
        self.assertEqual(normalize_recording_env("test"), ENV_TEST)
        with self.assertRaises(ValueError):
            normalize_recording_env("STAGING")

    def test_record_repr_redacts_dek(self) -> None:
        rid = generate_rec_id_hex()
        dek = bytes(range(DEK_BYTE_LENGTH))
        rec = RecordingKeyRecord(
            version=DEK_SCHEMA_VERSION,
            rec_id=rid,
            env=ENV_PROD,
            dek=dek,
            created_utc_ms=123456,
        )
        text = repr(rec)
        self.assertNotIn(dek.hex(), text)
        self.assertIn("<redacted:32B>", text)

    def test_win32_credentialw_struct_layout_on_64bit(self) -> None:
        if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            # WinCred.h 64-bit Windows ABI: sizeof(CREDENTIALW) == 80, offsetof(UserName) == 72
            self.assertEqual(ctypes.sizeof(_CREDENTIALW), 80)
            self.assertEqual(_CREDENTIALW.TargetName.offset, 8)
            self.assertEqual(_CREDENTIALW.UserName.offset, 72)


class TestInMemoryDekStore(unittest.TestCase):
    def test_crud_and_duplicate_rejection(self) -> None:
        store = InMemoryDekStore()
        rid = generate_rec_id_hex()
        rec = store.create_key(rid, "PRODUCTION", created_utc_ms=1_700_000_000_000)
        self.assertEqual(rec.env, ENV_PROD)
        self.assertEqual(len(rec.dek), 32)

        loaded = store.get_key(rid)
        self.assertEqual(loaded, rec)
        self.assertEqual(store.list_key_ids(), [rid])

        # 既存 rec_id の上書きは拒否
        with self.assertRaises(RecordingKeyStoreError):
            store.create_key(rid, ENV_PROD)

        self.assertTrue(store.delete_key(rid))
        self.assertFalse(store.delete_key(rid))
        self.assertIsNone(store.get_key(rid))
        self.assertEqual(store.list_key_ids(), [])

    def test_schema_and_corrupt_payload_validation(self) -> None:
        store = InMemoryDekStore()
        rid = generate_rec_id_hex()

        # 未知バージョンは前方互換保護として RecordingKeySchemaError
        store.put_raw_for_test(
            rid,
            json.dumps({
                "v": 99,
                "rec_id": rid,
                "env": "PROD",
                "dek": "aa" * 32,
                "created_utc_ms": 1,
            }),
        )
        with self.assertRaises(RecordingKeySchemaError):
            store.get_key(rid)

        # bool を int と誤認しないこと (type(v) is not int)
        store.put_raw_for_test(
            rid,
            json.dumps({
                "v": True,
                "rec_id": rid,
                "env": "PROD",
                "dek": "aa" * 32,
                "created_utc_ms": 1,
            }),
        )
        with self.assertRaises(RecordingKeyCorruptError):
            store.get_key(rid)

        # created_utc_ms に bool を拒否
        store.put_raw_for_test(
            rid,
            json.dumps({
                "v": 1,
                "rec_id": rid,
                "env": "PROD",
                "dek": "aa" * 32,
                "created_utc_ms": True,
            }),
        )
        with self.assertRaises(RecordingKeyCorruptError):
            store.get_key(rid)

        # ペイロード内 rec_id 不一致は破損扱い
        other_id = generate_rec_id_hex()
        store.put_raw_for_test(
            rid,
            json.dumps({
                "v": 1,
                "rec_id": other_id,
                "env": "PROD",
                "dek": "aa" * 32,
                "created_utc_ms": 1,
            }),
        )
        with self.assertRaises(RecordingKeyCorruptError):
            store.get_key(rid)


class TestWindowsKeyringDekStore(unittest.TestCase):
    def test_windows_store_crud_and_isolation_from_other_credentials(self) -> None:
        fake_kr = _FakeKeyring()
        svc = "MedicalSOAPAssistant"

        # 既存の API キーや HMAC 鍵が同居している状態を再現
        fake_kr.set_password(svc, "mesa_audio_vault_primary", "hmac-primary-secret")
        fake_kr.set_password(svc, "mesa_audio_vault_backup", "hmac-backup-secret")
        fake_kr.set_password(svc, "cred_profile_1:stt", "amivoice-secret")
        fake_kr.set_password(svc, "cred_profile_1:llm", "bedrock-secret")
        fake_kr.set_password("OtherVendorApp", f"{DEK_ACCOUNT_PREFIX}{'a' * 32}", "foreign-secret")

        store = WindowsKeyringDekStore(
            service_name=svc,
            keyring_module=fake_kr,
            credential_enumerator=fake_kr.enumerate_entries,
        )

        rid1 = generate_rec_id_hex()
        rid2 = generate_rec_id_hex()
        rec1 = store.create_key(rid1, ENV_PROD)
        rec2 = store.create_key(rid2, ENV_TEST)

        self.assertEqual(store.get_key(rid1), rec1)
        self.assertEqual(store.get_key(rid2), rec2)

        # list_key_ids は当該サービスの mesa_rec_dek:<32hex> のみを返す（最新スロット + 複合名の両方）
        self.assertEqual(store.list_key_ids(), sorted([rid1, rid2]))

        # 孤児清掃しても既存 API キー / HMAC 鍵 / 他社アプリ鍵には一切触れない
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_dummy_mesaenc_header(os.path.join(tmpdir, "rec_20261229_001.mesaenc"), rid1, env_tag=1)
            res = store.cleanup_orphan_keys(tmpdir)
            self.assertFalse(res.aborted)
            self.assertEqual(res.deleted_rec_ids, (rid2,))
            self.assertIsNotNone(store.get_key(rid1))
            self.assertIsNone(store.get_key(rid2))

        self.assertEqual(fake_kr.get_password(svc, "mesa_audio_vault_primary"), "hmac-primary-secret")
        self.assertEqual(fake_kr.get_password(svc, "mesa_audio_vault_backup"), "hmac-backup-secret")
        self.assertEqual(fake_kr.get_password(svc, "cred_profile_1:stt"), "amivoice-secret")
        self.assertEqual(fake_kr.get_password(svc, "cred_profile_1:llm"), "bedrock-secret")
        self.assertEqual(
            fake_kr.get_password("OtherVendorApp", f"{DEK_ACCOUNT_PREFIX}{'a' * 32}"),
            "foreign-secret",
        )

    def test_extract_dek_rec_ids_strict_filtering(self) -> None:
        svc = "MedicalSOAPAssistant"
        rid_compound = "1" * 32
        rid_latest = "2" * 32
        rid_other_svc = "3" * 32
        rid_wrong_type = "4" * 32

        entries = [
            # 正常: 退避形式
            EnumeratedCredentialEntry(1, f"{DEK_ACCOUNT_PREFIX}{rid_compound}@{svc}", f"{DEK_ACCOUNT_PREFIX}{rid_compound}"),
            # 正常: 最新スロット形式
            EnumeratedCredentialEntry(1, svc, f"{DEK_ACCOUNT_PREFIX}{rid_latest}"),
            # 除外: 他サービス
            EnumeratedCredentialEntry(1, f"{DEK_ACCOUNT_PREFIX}{rid_other_svc}@OtherApp", f"{DEK_ACCOUNT_PREFIX}{rid_other_svc}"),
            # 除外: CRED_TYPE_GENERIC (1) 以外
            EnumeratedCredentialEntry(2, f"{DEK_ACCOUNT_PREFIX}{rid_wrong_type}@{svc}", f"{DEK_ACCOUNT_PREFIX}{rid_wrong_type}"),
            # 除外: API キー・HMAC 鍵
            EnumeratedCredentialEntry(1, f"cred_abc@{svc}", "cred_abc"),
            EnumeratedCredentialEntry(1, svc, "mesa_audio_vault_primary"),
            # 除外: TargetName の rec_id と UserName の rec_id が食い違う
            EnumeratedCredentialEntry(1, f"{DEK_ACCOUNT_PREFIX}{'9' * 32}@{svc}", f"{DEK_ACCOUNT_PREFIX}{'8' * 32}"),
        ]
        extracted = extract_dek_rec_ids_from_entries(entries, svc)
        self.assertEqual(extracted, [rid_compound, rid_latest])

    def test_read_back_mismatch_rolls_back_dek(self) -> None:
        fake_kr = _FakeKeyring()
        store = WindowsKeyringDekStore(
            service_name="MedicalSOAPAssistant",
            keyring_module=fake_kr,
            credential_enumerator=fake_kr.enumerate_entries,
        )
        rid = generate_rec_id_hex()
        fake_kr.corrupt_on_read_once = True
        with self.assertRaises(RecordingKeyStoreError):
            store.create_key(rid, ENV_PROD)
        # ロールバックにより残留していないこと
        self.assertNotIn(("MedicalSOAPAssistant", format_dek_account_name(rid)), fake_kr.store)

    def test_insecure_default_backend_rejected_fail_closed(self) -> None:
        class _DummyPlaintextBackend:
            pass

        store = WindowsKeyringDekStore(service_name="MedicalSOAPAssistant")
        with patch("recording_key_store.keyring.get_keyring", return_value=_DummyPlaintextBackend()):
            with self.assertRaises(RecordingKeyBackendError):
                store.create_key(generate_rec_id_hex(), ENV_PROD)
            with self.assertRaises(RecordingKeyBackendError):
                store.get_key(generate_rec_id_hex())
            with self.assertRaises(RecordingKeyBackendError):
                store.delete_key(generate_rec_id_hex())
            with self.assertRaises(RecordingKeyBackendError):
                store.list_key_ids()


class TestOrphanCleanupSafety(unittest.TestCase):
    def test_protects_finalized_temp_and_active_recordings(self) -> None:
        store = InMemoryDekStore()
        rid_final = generate_rec_id_hex()
        rid_temp = generate_rec_id_hex()
        rid_active = generate_rec_id_hex()
        rid_future_ver = generate_rec_id_hex()
        rid_orphan = generate_rec_id_hex()

        for rid in (rid_final, rid_temp, rid_active, rid_future_ver, rid_orphan):
            store.create_key(rid, ENV_PROD)

        with tempfile.TemporaryDirectory() as tmpdir:
            _write_dummy_mesaenc_header(os.path.join(tmpdir, "rec_20261229_120000.mesaenc"), rid_final)
            _write_dummy_mesaenc_header(os.path.join(tmpdir, "temp_recording_20261229_120100.mesaenc"), rid_temp)
            # 未知バージョン (v2) の .mesaenc でもヘッダから rec_id が読める限り DEK は保護される
            _write_dummy_mesaenc_header(os.path.join(tmpdir, "future_v2.mesaenc"), rid_future_ver, version=2)
            # 0 バイトの壊れた残骸ファイルがあってもクラッシュせず skipped に記録される
            with open(os.path.join(tmpdir, "empty_remnant.mesaenc"), "wb") as fh:
                fh.write(b"")

            result = store.cleanup_orphan_keys(tmpdir, protected_rec_ids=[rid_active])
            self.assertFalse(result.aborted)
            self.assertEqual(result.deleted_rec_ids, (rid_orphan,))
            self.assertEqual(result.skipped_unparseable_files, ("empty_remnant.mesaenc",))

            for kept in (rid_final, rid_temp, rid_active, rid_future_ver):
                self.assertIsNotNone(store.get_key(kept))
            self.assertIsNone(store.get_key(rid_orphan))

    def test_fail_closed_when_records_dir_missing_or_unreadable(self) -> None:
        store = InMemoryDekStore()
        rid = generate_rec_id_hex()
        store.create_key(rid, ENV_PROD)

        res_missing = store.cleanup_orphan_keys(r"C:\nonexistent_mesa_records_dir_xyz_999999")
        self.assertTrue(res_missing.aborted)
        self.assertEqual(res_missing.deleted_rec_ids, ())
        self.assertIsNotNone(store.get_key(rid))

        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "locked.mesaenc")
            _write_dummy_mesaenc_header(fpath, rid)
            # ファイルオープンが OSError を返す場合は Fail-Closed で 1 件も削除しない
            with patch("builtins.open", side_effect=PermissionError("locked by AV")):
                res_locked = store.cleanup_orphan_keys(tmpdir)
            self.assertTrue(res_locked.aborted)
            self.assertIn("file_unreadable", res_locked.aborted_reason or "")
            self.assertEqual(res_locked.deleted_rec_ids, ())
            self.assertIsNotNone(store.get_key(rid))

    def test_fail_closed_when_list_key_ids_fails(self) -> None:
        store = InMemoryDekStore()
        rid = generate_rec_id_hex()
        store.create_key(rid, ENV_PROD)
        store.fail_on_list = True

        with tempfile.TemporaryDirectory() as tmpdir:
            res = store.cleanup_orphan_keys(tmpdir)
            self.assertTrue(res.aborted)
            self.assertEqual(res.deleted_rec_ids, ())

        store.fail_on_list = False
        self.assertIsNotNone(store.get_key(rid))


if __name__ == "__main__":
    unittest.main()
