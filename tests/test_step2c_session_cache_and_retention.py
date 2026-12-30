"""Step 2C: session_soap_cache・保持モード切替・main.py セッション統合テスト。

検証対象:
1. SessionSoapCache（RAM限定・最大件数超過時の [コピー済] 優先解放・終了時自動削除対象の厳格分離・clear()）
2. ConfigManager & settings_transfer.py での `audio_retention_mode` 保存・検証・エクスポート/インポート往復
3. main.py 統合:
   - モード A（既定・一時保持）送信後の `.mesaenc` 保持・`[送信済]` バッジ・`lbl_soap_target` 更新
   - コピー後の `[コピー済]` 遷移、およびコピー後の再編集による `[送信済]`（未コピー）復帰
   - 未送信録音クリック時の右ペイン維持、別の送信済録音クリック時の未コピー確認・編集保持・切替
   - 送信済録音の再送信時上書き確認ダイアログ
   - モード A -> モード B ライブ切替時に既存の一時保持音声を即削除しないこと
   - 手動削除時のキャッシュ破棄および表示中 SOAP クリア
   - 終了時シーケンス（モード A 通常送信 PROD/TEST 自動削除、TEST `keep_audio` 保持、ロック時 Fail-Safe 警告、RAM キャッシュ全消去）
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import app_paths
from audio_provenance_validator import RecordingStatus
from audio_retention_policy import AudioRetentionMode, DeletionOutcome
from config_manager import ConfigManager
from encrypted_audio_container import EncryptedAudioWriter
import main
from main import MeSAPrototypeApp
from recording_key_store import ENV_PROD, ENV_TEST, InMemoryDekStore
from session_soap_cache import (
    STATUS_COPIED,
    STATUS_SENT,
    SessionSoapCache,
    SessionSoapEntry,
)
import settings_transfer


def _make_pcm(seconds: float = 1.0, sample_rate: int = 16000) -> bytes:
    n = int(round(seconds * sample_rate))
    buf = bytearray(n * 2)
    for i in range(n):
        struct.pack_into("<h", buf, i * 2, ((i * 73) % 24000) - 12000)
    return bytes(buf)


def _create_mesaenc(filepath: str, env: str, dek_store: InMemoryDekStore) -> str:
    writer = EncryptedAudioWriter(
        filepath,
        env=env,
        key_store=dek_store,
        sample_rate=16000,
        channels=1,
        chunk_seconds=0.5,
    )
    rec_id = writer.rec_id
    writer.write_pcm(_make_pcm(1.0))
    writer.close(rec_status=RecordingStatus.COMPLETED)
    return rec_id


class TestSessionSoapCacheUnit(unittest.TestCase):
    def test_lru_eviction_prefers_oldest_copied_and_clear_wipes_ram(self) -> None:
        cache = SessionSoapCache(max_entries=3)
        e1 = cache.put(SessionSoapEntry(filepath="C:/tmp/a.mesaenc", display_label="A", soap_text="SOAP A", status=STATUS_SENT))
        e2 = cache.put(SessionSoapEntry(filepath="C:/tmp/b.mesaenc", display_label="B", soap_text="SOAP B", status=STATUS_COPIED))
        e3 = cache.put(SessionSoapEntry(filepath="C:/tmp/c.mesaenc", display_label="C", soap_text="SOAP C", status=STATUS_SENT))
        # 4件目追加 -> 最古の [コピー済] (B) が優先解放され、未コピーの A/C は守られる
        cache.put(SessionSoapEntry(filepath="C:/tmp/d.mesaenc", display_label="D", soap_text="SOAP D", status=STATUS_SENT))

        self.assertEqual(len(cache), 3)
        self.assertIsNotNone(cache.get("C:/tmp/a.mesaenc"))
        self.assertIsNone(cache.get("C:/tmp/b.mesaenc"))
        self.assertIsNotNone(cache.get("C:/tmp/c.mesaenc"))
        self.assertIsNotNone(cache.get("C:/tmp/d.mesaenc"))

        # 全件未コピーの状態で 5件目追加 -> 最古の A が解放される
        cache.put(SessionSoapEntry(filepath="C:/tmp/e.mesaenc", display_label="E", soap_text="SOAP E", status=STATUS_SENT))
        self.assertIsNone(cache.get("C:/tmp/a.mesaenc"))
        self.assertEqual(len(cache), 3)

        # clear() で全エントリとテキスト・マップを解放
        e3.timestamp_map["00:05"] = 5.0
        cache.clear()
        self.assertEqual(len(cache), 0)
        self.assertEqual(e3.soap_text, "")
        self.assertEqual(e3.timestamp_map, {})
        self.assertIsNotNone(e1)
        self.assertIsNotNone(e2)

    def test_auto_delete_on_exit_strictly_excludes_test_keep_and_external(self) -> None:
        cache = SessionSoapCache()
        cache.put(
            SessionSoapEntry(
                filepath="C:/tmp/prod_normal.mesaenc",
                display_label="PROD",
                soap_text="S) prod",
                env="PRODUCTION",
                auto_delete_on_exit=True,
            )
        )
        cache.put(
            SessionSoapEntry(
                filepath="C:/tmp/test_normal.mesaenc",
                display_label="TEST",
                soap_text="S) test",
                env="TEST",
                auto_delete_on_exit=True,
            )
        )
        e_keep = cache.put(
            SessionSoapEntry(
                filepath="C:/tmp/test_keep.mesaenc",
                display_label="TEST KEEP",
                soap_text="S) keep",
                env="TEST",
                is_test_keep_mode=True,
                auto_delete_on_exit=True,  # 強制的に False へ正規化されること
            )
        )
        e_ext = cache.put(
            SessionSoapEntry(
                filepath="C:/tmp/external.wav",
                display_label="EXT",
                soap_text="S) ext",
                env="TEST",
                is_external=True,
                auto_delete_on_exit=True,  # 強制的に False へ正規化されること
            )
        )
        self.assertFalse(e_keep.auto_delete_on_exit)
        self.assertFalse(e_ext.auto_delete_on_exit)

        targets = [os.path.basename(p) for p in cache.get_auto_delete_on_exit_paths()]
        self.assertEqual(targets, ["prod_normal.mesaenc", "test_normal.mesaenc"])


class TestRetentionModeConfigAndTransfer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._orig_override = app_paths._OVERRIDE_APP_DATA_ROOT
        app_paths._OVERRIDE_APP_DATA_ROOT = Path(self.tmp.name)

    def tearDown(self) -> None:
        app_paths._OVERRIDE_APP_DATA_ROOT = self._orig_override
        self.tmp.cleanup()

    def test_config_manager_defaults_saves_and_validates_retention_mode(self) -> None:
        cm = ConfigManager()
        prefs = cm.get_ui_preferences()
        self.assertEqual(prefs["audio_retention_mode"], ConfigManager.DEFAULT_AUDIO_RETENTION_MODE)
        self.assertEqual(prefs["audio_retention_mode"], AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT.value)

        cm.save_ui_preferences(audio_retention_mode=AudioRetentionMode.DELETE_ON_SOAP_RECEIPT.value)
        self.assertEqual(
            cm.get_ui_preferences()["audio_retention_mode"],
            AudioRetentionMode.DELETE_ON_SOAP_RECEIPT.value,
        )

        # 不正値は保存時に ValueError で拒否（Fail-Closed）
        with self.assertRaises(ValueError):
            cm.save_ui_preferences(audio_retention_mode="invalid_mode")

    def test_settings_transfer_round_trip_and_invalid_rejection(self) -> None:
        cm = ConfigManager()
        cm.save_ui_preferences(audio_retention_mode=AudioRetentionMode.DELETE_ON_SOAP_RECEIPT.value)
        backup_file = Path(self.tmp.name) / "backup.json"
        payload = settings_transfer.export_settings_backup(cm, backup_file)
        self.assertEqual(
            payload["sections"]["general_settings"]["audio_retention_mode"],
            AudioRetentionMode.DELETE_ON_SOAP_RECEIPT.value,
        )

        cm.save_ui_preferences(audio_retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT.value)
        parsed = settings_transfer.parse_and_validate_backup(backup_file)
        self.assertIsNotNone(parsed.general_settings)
        applied = settings_transfer.apply_settings_backup(
            cm,
            parsed,
            apply_prompt=False,
            apply_dictionary=False,
            apply_general_settings=True,
        )
        self.assertEqual(applied, ["general_settings"])
        self.assertEqual(
            cm.get_ui_preferences()["audio_retention_mode"],
            AudioRetentionMode.DELETE_ON_SOAP_RECEIPT.value,
        )

        # 不正値はインポート検証で拒否される
        bad_payload = json.loads(json.dumps(payload))
        bad_payload["sections"]["general_settings"]["audio_retention_mode"] = "bogus"
        bad_file = Path(self.tmp.name) / "bad_backup.json"
        bad_file.write_text(json.dumps(bad_payload, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(settings_transfer.SettingsTransferError):
            settings_transfer.parse_and_validate_backup(bad_file)


class TestMainStep2CSessionIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root_path = Path(self.tmp_root.name)
        self.records_dir = self.root_path / "records"
        self.records_dir.mkdir(parents=True, exist_ok=True)
        self._orig_override = app_paths._OVERRIDE_APP_DATA_ROOT
        app_paths._OVERRIDE_APP_DATA_ROOT = self.root_path
        self._p_ctk = patch("customtkinter.windows.ctk_tk.CTk._windows_set_titlebar_color")
        self._p_top = patch("customtkinter.windows.ctk_toplevel.CTkToplevel._windows_set_titlebar_color")
        self._p_ctk.start()
        self._p_top.start()

        self.dek_store = InMemoryDekStore()
        self.app: MeSAPrototypeApp | None = None

    def tearDown(self) -> None:
        if self.app is not None:
            try:
                self.app._clear_playback_buffer()
                self.app.destroy()
            except Exception:
                pass
            self.app = None
        self._p_top.stop()
        self._p_ctk.stop()
        app_paths._OVERRIDE_APP_DATA_ROOT = self._orig_override
        try:
            self.tmp_root.cleanup()
        except Exception:
            pass

    def _start_app(self, *, retention_mode: AudioRetentionMode | None = AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT) -> MeSAPrototypeApp:
        app = MeSAPrototypeApp(
            records_dir=str(self.records_dir),
            require_terms_consent=False,
            dek_store=self.dek_store,
            retention_mode=retention_mode,
        )
        app.withdraw()
        self.app = app
        return app

    @staticmethod
    def _ok_result(text: str, *, ts_map: dict[str, float] | None = None) -> dict:
        return {
            "success": True,
            "text": text,
            "finish_reason": "STOP",
            "endpoint": "mock://amivoice-bedrock",
            "is_mock": True,
            "timestamp_map": ts_map or {},
            "has_timestamps": bool(ts_map),
        }

    def test_mode_a_retain_badges_copy_reedit_and_switching_rules(self) -> None:
        p1 = str(self.records_dir / "20261230_100000-20261230_100005_PROD_11111111.mesaenc")
        p2 = str(self.records_dir / "20261230_101000-20261230_101005_PROD_22222222.mesaenc")
        p_unsent = str(self.records_dir / "20261230_102000-20261230_102005_PROD_33333333.mesaenc")
        rid1 = _create_mesaenc(p1, ENV_PROD, self.dek_store)
        rid2 = _create_mesaenc(p2, ENV_PROD, self.dek_store)
        _create_mesaenc(p_unsent, ENV_PROD, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)

        # 1. p1 送信成功 -> モード A のためファイル＆DEK は保持され、[送信済] と対象ラベルが付く
        app._on_transmission_finished(
            result=self._ok_result("[00:05] | \t咳が3日前から持続", ts_map={"00:05": 5.0}),
            snapshot_target_path=p1,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )
        self.assertTrue(os.path.exists(p1))
        self.assertIsNotNone(self.dek_store.get_key(rid1))
        self.assertEqual(app.session_soap_cache.get_status(p1), STATUS_SENT)
        self.assertIn("11111111", app.lbl_soap_target.cget("text"))
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        p1_item = [x for x in items if "11111111" in x][0]
        self.assertTrue(p1_item.startswith("[送信済]"))

        # 2. コピー -> [コピー済] に更新され、has_unsaved_soap=False
        app._on_copy_soap()
        self.assertFalse(app.has_unsaved_soap)
        self.assertEqual(app.session_soap_cache.get_status(p1), STATUS_COPIED)
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        self.assertTrue([x for x in items if "11111111" in x][0].startswith("[コピー済]"))

        # 3. コピー後に医師が手直し -> [送信済]（未コピー）に戻る
        app.text_result.insert("end", "\nP) 鎮咳薬処方")
        app._on_soap_text_modified()
        self.assertTrue(app.has_unsaved_soap)
        self.assertEqual(app.session_soap_cache.get_status(p1), STATUS_SENT)
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        self.assertTrue([x for x in items if "11111111" in x][0].startswith("[送信済]"))

        # 4. 未送信録音 (p_unsent) をクリック -> 右ペインは p1 のまま維持され確認ダイアログは出ない
        with patch.object(main.ctk_messagebox, "ask_yes_no") as mock_ask:
            app._select_listbox_entry_by_filepath(p_unsent, trigger_select=True)
            mock_ask.assert_not_called()
        self.assertEqual(app._displayed_soap_filepath, os.path.abspath(p1))
        self.assertIn("鎮咳薬処方", app.text_result.get("1.0", "end-1c"))

        # 5. p2 も送信してキャッシュへ登録
        app._on_transmission_finished(
            result=self._ok_result("S) 頭痛あり"),
            snapshot_target_path=p2,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )
        self.assertTrue(os.path.exists(p2))
        self.assertIsNotNone(self.dek_store.get_key(rid2))
        self.assertEqual(app._displayed_soap_filepath, os.path.abspath(p2))

        # 6. p2 未コピー状態で p1 をクリック -> 確認ダイアログでキャンセルすると p2 に留まる
        with patch.object(main.ctk_messagebox, "ask_yes_no", return_value=False) as mock_ask:
            app._select_listbox_entry_by_filepath(p1, trigger_select=True)
            mock_ask.assert_called_once()
        self.assertEqual(app._displayed_soap_filepath, os.path.abspath(p2))
        self.assertIn("頭痛あり", app.text_result.get("1.0", "end-1c"))

        # 7. 確認ダイアログで「切り替える」を選択 -> p1 の手直し済み SOAP が復元される
        with patch.object(main.ctk_messagebox, "ask_yes_no", return_value=True) as mock_ask:
            app._select_listbox_entry_by_filepath(p1, trigger_select=True)
            mock_ask.assert_called_once()
        self.assertEqual(app._displayed_soap_filepath, os.path.abspath(p1))
        self.assertIn("鎮咳薬処方", app.text_result.get("1.0", "end-1c"))
        self.assertIn("11111111", app.lbl_soap_target.cget("text"))

    def test_resend_confirmation_and_mode_switch_does_not_delete_existing(self) -> None:
        p1 = str(self.records_dir / "20261230_110000-20261230_110005_TEST_44444444.mesaenc")
        p2 = str(self.records_dir / "20261230_110500-20261230_110505_TEST_55555555.mesaenc")
        rid1 = _create_mesaenc(p1, ENV_TEST, self.dek_store)
        rid2 = _create_mesaenc(p2, ENV_TEST, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("S) 1回目"),
            snapshot_target_path=p1,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        app._on_copy_soap()

        # 送信済み p1 の再送信 -> 上書き確認でキャンセルすると送信開始されない
        app._select_listbox_entry_by_filepath(p1, trigger_select=False)
        with patch.object(main.ctk_messagebox, "ask_yes_no", return_value=False) as mock_ask, \
                patch.object(app, "_start_transmission_thread") as mock_tx:
            app._on_send_selected("normal")
            mock_ask.assert_called_once()
            self.assertIn("再送信", mock_ask.call_args.args[0])
            mock_tx.assert_not_called()

        # モード A -> モード B へ設定切替しても、既に一時保持済みの p1 は即削除されない
        app._on_other_settings_saved({"audio_retention_mode": AudioRetentionMode.DELETE_ON_SOAP_RECEIPT.value})
        self.assertEqual(app.retention_policy.mode, AudioRetentionMode.DELETE_ON_SOAP_RECEIPT)
        self.assertTrue(os.path.exists(p1))
        self.assertIsNotNone(self.dek_store.get_key(rid1))

        # 切替後の新規送信 (p2) はモード B どおり受領直後に即時削除される
        app._on_transmission_finished(
            result=self._ok_result("S) モードB"),
            snapshot_target_path=p2,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        self.assertFalse(os.path.exists(p2))
        self.assertIsNone(self.dek_store.get_key(rid2))
        self.assertTrue(os.path.exists(p1))

    def test_manual_delete_clears_cache_and_displayed_soap(self) -> None:
        p1 = str(self.records_dir / "20261230_120000-20261230_120005_PROD_66666666.mesaenc")
        rid1 = _create_mesaenc(p1, ENV_PROD, self.dek_store)
        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("S) 削除対象SOAP"),
            snapshot_target_path=p1,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )

        app._select_listbox_entry_by_filepath(p1, trigger_select=False)
        with patch.object(main.ctk_messagebox, "ask_yes_no", return_value=True):
            app._on_delete_selected()

        self.assertFalse(os.path.exists(p1))
        self.assertIsNone(self.dek_store.get_key(rid1))
        self.assertFalse(app.session_soap_cache.contains(p1))
        self.assertIsNone(app._displayed_soap_filepath)
        self.assertEqual(app.text_result.get("1.0", "end-1c").strip(), "")
        self.assertEqual(app.lbl_soap_target.cget("text"), "")
        self.assertFalse(app.has_unsaved_soap)

    def test_exit_auto_deletes_mode_a_keeps_test_keep_and_clears_ram_cache(self) -> None:
        p_prod = str(self.records_dir / "20261230_130000-20261230_130005_PROD_77777777.mesaenc")
        p_test = str(self.records_dir / "20261230_130500-20261230_130505_TEST_88888888.mesaenc")
        p_keep = str(self.records_dir / "20261230_131000-20261230_131005_TEST_99999999.mesaenc")
        rid_prod = _create_mesaenc(p_prod, ENV_PROD, self.dek_store)
        rid_test = _create_mesaenc(p_test, ENV_TEST, self.dek_store)
        rid_keep = _create_mesaenc(p_keep, ENV_TEST, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("S) prod"),
            snapshot_target_path=p_prod,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )
        app._on_copy_soap()
        app._on_transmission_finished(
            result=self._ok_result("S) test"),
            snapshot_target_path=p_test,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        app._on_copy_soap()
        app._on_transmission_finished(
            result=self._ok_result("S) keep"),
            snapshot_target_path=p_keep,
            snapshot_send_mode="keep_audio",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        app._on_copy_soap()

        # 全件コピー済で通常終了 -> モード A 通常送信の PROD/TEST は自動削除、TEST keep_audio は残存
        app.on_close_requested()
        self.app = None  # destroy 済み

        self.assertFalse(os.path.exists(p_prod))
        self.assertIsNone(self.dek_store.get_key(rid_prod))
        self.assertFalse(os.path.exists(p_test))
        self.assertIsNone(self.dek_store.get_key(rid_test))
        # TEST「音声を残して送信」は絶対に自動削除されない
        self.assertTrue(os.path.exists(p_keep))
        self.assertIsNotNone(self.dek_store.get_key(rid_keep))
        # メモリ上のキャッシュも全消去されている
        self.assertEqual(len(app.session_soap_cache), 0)

    def test_exit_failsafe_warning_when_mode_a_file_is_locked(self) -> None:
        p_prod = str(self.records_dir / "20261230_140000-20261230_140005_PROD_aaaaaaaa.mesaenc")
        rid_prod = _create_mesaenc(p_prod, ENV_PROD, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("S) locked"),
            snapshot_target_path=p_prod,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )
        app._on_copy_soap()

        locked_outcome = DeletionOutcome(
            file_deleted=False,
            dek_deleted=False,
            meta_deleted=False,
            rec_id=rid_prod,
            error="file_locked_or_undeletable",
        )
        with patch.object(app, "_delete_recording_file", return_value=locked_outcome), \
                patch.object(main.ctk_messagebox, "ask_yes_no", return_value=True) as mock_ask, \
                patch.object(app, "_finalize_and_destroy") as mock_destroy:
            app.on_close_requested()
            mock_ask.assert_called_once()
            self.assertIn("残存リスク", mock_ask.call_args.args[0])
            mock_destroy.assert_not_called()

        # 「戻る」を選んだため終了が中断され、ファイル・DEK とも整合保全されている
        self.assertFalse(app._is_closing)
        self.assertTrue(os.path.exists(p_prod))
        self.assertIsNotNone(self.dek_store.get_key(rid_prod))


if __name__ == "__main__":
    unittest.main()
