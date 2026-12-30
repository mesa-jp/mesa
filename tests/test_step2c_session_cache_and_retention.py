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
            result=self._ok_result("[00:05]\t咳が3日前から持続", ts_map={"[00:05]": 5.0}),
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

        # 全件コピー済で通常終了 -> 終了確認ダイアログで「削除して終了」を選ぶと
        # モード A 通常送信の PROD/TEST (2件) は自動削除、TEST keep_audio は残存
        with patch.object(main.ctk_messagebox, "ask_yes_no", return_value=True) as mock_ask:
            app.on_close_requested()
            mock_ask.assert_called_once()
            self.assertEqual(mock_ask.call_args.args[0], "終了確認（送信済み音声の削除）")
            self.assertIn("2 件", mock_ask.call_args.args[1])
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
        # 1回目: 終了確認（「削除して終了」= True）、2回目: ロック警告（「戻る（再試行）」= True）
        with patch.object(app, "_delete_recording_file", return_value=locked_outcome), \
                patch.object(main.ctk_messagebox, "ask_yes_no", side_effect=[True, True]) as mock_ask, \
                patch.object(app, "_finalize_and_destroy") as mock_destroy:
            app.on_close_requested()
            self.assertEqual(mock_ask.call_count, 2)
            self.assertEqual(mock_ask.call_args_list[0].args[0], "終了確認（送信済み音声の削除）")
            self.assertIn("残存リスク", mock_ask.call_args_list[1].args[0])
            mock_destroy.assert_not_called()

        # 「戻る」を選んだため終了が中断され、ファイル・DEK とも整合保全されている
        self.assertFalse(app._is_closing)
        self.assertTrue(os.path.exists(p_prod))
        self.assertIsNotNone(self.dek_store.get_key(rid_prod))

    def test_mode_b_auto_delete_with_leftover_mode_a_sent_does_not_prompt_or_overwrite_soap(self) -> None:
        """回帰1(⑥): モード A の [送信済] が残る状態でモード B 自動削除しても未コピー切替確認が出ず SOAP が維持される"""
        p_mode_a = str(self.records_dir / "20261230_150000-20261230_150005_TEST_b1111111.mesaenc")
        p_mode_b = str(self.records_dir / "20261230_150500-20261230_150505_TEST_b2222222.mesaenc")
        rid_a = _create_mesaenc(p_mode_a, ENV_TEST, self.dek_store)
        rid_b = _create_mesaenc(p_mode_b, ENV_TEST, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("S) モードAの過去SOAP"),
            snapshot_target_path=p_mode_a,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        self.assertTrue(os.path.exists(p_mode_a))

        # モード B へ切替（p_mode_a は一覧に残存し、p_mode_b 削除後に先頭インデックス 0 になる）
        app._on_other_settings_saved({"audio_retention_mode": AudioRetentionMode.DELETE_ON_SOAP_RECEIPT.value})
        with patch.object(main.ctk_messagebox, "ask_yes_no") as mock_ask:
            app._on_transmission_finished(
                result=self._ok_result("S) モードBで新規生成したSOAP"),
                snapshot_target_path=p_mode_b,
                snapshot_send_mode="normal",
                snapshot_is_external=False,
                snapshot_env="TEST",
            )
            mock_ask.assert_not_called()

        self.assertFalse(os.path.exists(p_mode_b))
        self.assertIsNone(self.dek_store.get_key(rid_b))
        self.assertTrue(os.path.exists(p_mode_a))
        self.assertIsNotNone(self.dek_store.get_key(rid_a))
        self.assertIn("モードBで新規生成したSOAP", app.text_result.get("1.0", "end-1c"))
        self.assertIsNone(app._displayed_soap_filepath)
        self.assertTrue(app.has_unsaved_soap)

    def test_theme_switch_with_unsaved_mode_b_soap_does_not_prompt_or_overwrite_soap(self) -> None:
        """回帰2(⑥潜在バグ): 未コピーのモード B SOAP 表示中に外観モードを切り替えても切替確認が出ず SOAP が維持される"""
        p_mode_a = str(self.records_dir / "20261230_151000-20261230_151005_TEST_c1111111.mesaenc")
        p_mode_b = str(self.records_dir / "20261230_151500-20261230_151505_TEST_c2222222.mesaenc")
        _create_mesaenc(p_mode_a, ENV_TEST, self.dek_store)
        _create_mesaenc(p_mode_b, ENV_TEST, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("S) モードAの過去SOAP"),
            snapshot_target_path=p_mode_a,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        app._on_other_settings_saved({"audio_retention_mode": AudioRetentionMode.DELETE_ON_SOAP_RECEIPT.value})
        app._on_transmission_finished(
            result=self._ok_result("S) テーマ切替中も維持されるべきSOAP"),
            snapshot_target_path=p_mode_b,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )

        with patch.object(main.ctk_messagebox, "ask_yes_no") as mock_ask:
            app.apply_ui_appearance_mode("dark")
            app.apply_ui_appearance_mode("light")
            mock_ask.assert_not_called()

        self.assertIn("テーマ切替中も維持されるべきSOAP", app.text_result.get("1.0", "end-1c"))
        self.assertIsNone(app._displayed_soap_filepath)
        self.assertTrue(app.has_unsaved_soap)

    def test_exit_confirmation_back_is_nondestructive_for_mixed_and_mode_a_only(self) -> None:
        """回帰3(⑤): 未送信PROD+送信済混在・送信済のみの両ケースで『戻る』が1ファイルも削除せず、『削除して終了』で適切に一括削除される"""
        # --- Subcase A: 未送信 PROD + モード A 送信済 + TEST keep_audio の混在 ---
        p_unsent_prod = str(self.records_dir / "20261230_160000-20261230_160005_PROD_d1111111.mesaenc")
        p_sent_prod = str(self.records_dir / "20261230_160500-20261230_160505_PROD_d2222222.mesaenc")
        p_keep_test = str(self.records_dir / "20261230_161000-20261230_161005_TEST_d3333333.mesaenc")
        rid_unsent = _create_mesaenc(p_unsent_prod, ENV_PROD, self.dek_store)
        rid_sent = _create_mesaenc(p_sent_prod, ENV_PROD, self.dek_store)
        rid_keep = _create_mesaenc(p_keep_test, ENV_TEST, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("S) sent prod"),
            snapshot_target_path=p_sent_prod,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )
        app._on_copy_soap()
        app._on_transmission_finished(
            result=self._ok_result("S) keep test"),
            snapshot_target_path=p_keep_test,
            snapshot_send_mode="keep_audio",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        app._on_copy_soap()

        with patch.object(main, "_is_test_automation_mode", return_value=False):
            # 1回目終了要求 -> 統合確認モーダルが表示され、この時点では 1 件も削除されていない
            app.on_close_requested()
            modal = getattr(app, "_active_exit_cleanup_modal", None)
            self.assertIsNotNone(modal)
            self.assertIn("未送信の本番録音（1 件）", modal._headline_text)
            self.assertIn("送信済み音声（1 件）", modal._headline_text)
            self.assertTrue(os.path.exists(p_unsent_prod))
            self.assertTrue(os.path.exists(p_sent_prod))
            self.assertTrue(os.path.exists(p_keep_test))

            # 「戻る」を選択 -> 未送信・送信済みともに 1 ファイルも削除されず作業画面へ戻る
            modal._on_cancel()
            self.assertFalse(app._is_closing)
            self.assertTrue(os.path.exists(p_unsent_prod))
            self.assertIsNotNone(self.dek_store.get_key(rid_unsent))
            self.assertTrue(os.path.exists(p_sent_prod))
            self.assertIsNotNone(self.dek_store.get_key(rid_sent))
            self.assertTrue(os.path.exists(p_keep_test))
            self.assertIsNotNone(self.dek_store.get_key(rid_keep))

            # 2回目終了要求 -> 「削除して終了」を選択 -> 未送信 PROD + モード A 送信済の両方を削除し、TEST keep は保護
            app.on_close_requested()
            modal2 = getattr(app, "_active_exit_cleanup_modal", None)
            self.assertIsNotNone(modal2)
            modal2._on_delete_and_exit()
            self.app = None  # destroy 済み

        self.assertFalse(os.path.exists(p_unsent_prod))
        self.assertIsNone(self.dek_store.get_key(rid_unsent))
        self.assertFalse(os.path.exists(p_sent_prod))
        self.assertIsNone(self.dek_store.get_key(rid_sent))
        self.assertTrue(os.path.exists(p_keep_test))
        self.assertIsNotNone(self.dek_store.get_key(rid_keep))
        self.assertEqual(len(app.session_soap_cache), 0)

        # --- Subcase B: 未送信 PROD なし・モード A 送信済のみ + TEST keep_audio ---
        p_sent2 = str(self.records_dir / "20261230_162000-20261230_162005_TEST_d4444444.mesaenc")
        rid_sent2 = _create_mesaenc(p_sent2, ENV_TEST, self.dek_store)
        app2 = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app2._on_transmission_finished(
            result=self._ok_result("S) sent only"),
            snapshot_target_path=p_sent2,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        app2._on_copy_soap()

        # 「戻る」(False) -> 削除せず終了キャンセル
        with patch.object(main.ctk_messagebox, "ask_yes_no", return_value=False) as mock_ask:
            app2.on_close_requested()
            mock_ask.assert_called_once()
            self.assertEqual(mock_ask.call_args.args[0], "終了確認（送信済み音声の削除）")
            self.assertIn("1 件", mock_ask.call_args.args[1])
        self.assertFalse(app2._is_closing)
        self.assertTrue(os.path.exists(p_sent2))
        self.assertIsNotNone(self.dek_store.get_key(rid_sent2))
        self.assertTrue(app2.session_soap_cache.contains(p_sent2))

        # 「削除して終了」(True) -> p_sent2 のみ削除し、p_keep_test は保持
        with patch.object(main.ctk_messagebox, "ask_yes_no", return_value=True) as mock_ask:
            app2.on_close_requested()
            mock_ask.assert_called_once()
        self.app = None
        self.assertFalse(os.path.exists(p_sent2))
        self.assertIsNone(self.dek_store.get_key(rid_sent2))
        self.assertTrue(os.path.exists(p_keep_test))
        self.assertIsNotNone(self.dek_store.get_key(rid_keep))

        # --- Subcase C: TEST keep_audio のみ残存（削除対象 0 件） -> 確認なしで終了しファイル保持 ---
        app3 = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app3._on_transmission_finished(
            result=self._ok_result("S) keep only"),
            snapshot_target_path=p_keep_test,
            snapshot_send_mode="keep_audio",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        app3._on_copy_soap()
        with patch.object(main.ctk_messagebox, "ask_yes_no") as mock_ask:
            app3.on_close_requested()
            mock_ask.assert_not_called()
        self.app = None
        self.assertTrue(os.path.exists(p_keep_test))
        self.assertIsNotNone(self.dek_store.get_key(rid_keep))

    def test_test_keep_audio_badges_distinguish_from_normal_mode_a(self) -> None:
        """回帰4(②): テスト環境の保持送信は [送信済・保持]/[コピー済・保持]、通常送信は [送信済]/[コピー済] と区別表示される"""
        p_normal = str(self.records_dir / "20261230_170000-20261230_170005_TEST_e1111111.mesaenc")
        p_keep = str(self.records_dir / "20261230_170500-20261230_170505_TEST_e2222222.mesaenc")
        _create_mesaenc(p_normal, ENV_TEST, self.dek_store)
        _create_mesaenc(p_keep, ENV_TEST, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)

        # 1. 通常送信 -> [送信済] -> コピー後 [コピー済]
        app._on_transmission_finished(
            result=self._ok_result("S) normal test"),
            snapshot_target_path=p_normal,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        norm_item = [x for x in items if "e1111111" in x][0]
        self.assertTrue(norm_item.startswith("[送信済]"))
        self.assertFalse(norm_item.startswith("[送信済・保持]"))

        app._on_copy_soap()
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        norm_item = [x for x in items if "e1111111" in x][0]
        self.assertTrue(norm_item.startswith("[コピー済]"))
        self.assertFalse(norm_item.startswith("[コピー済・保持]"))

        # 2. 保持送信 (keep_audio) -> [送信済・保持] -> コピー後 [コピー済・保持] -> 再編集後 [送信済・保持]
        app._on_transmission_finished(
            result=self._ok_result("S) keep test"),
            snapshot_target_path=p_keep,
            snapshot_send_mode="keep_audio",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        keep_item = [x for x in items if "e2222222" in x][0]
        self.assertTrue(keep_item.startswith("[送信済・保持]"))

        app._on_copy_soap()
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        keep_item = [x for x in items if "e2222222" in x][0]
        self.assertTrue(keep_item.startswith("[コピー済・保持]"))

        # コピー後の手直しで [送信済・保持] に戻る（[送信済] へ化けたり二重付与されないこと）
        app.text_result.insert("end", "\nP) 追記")
        app._on_soap_text_modified()
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        keep_item = [x for x in items if "e2222222" in x][0]
        self.assertTrue(keep_item.startswith("[送信済・保持]"))
        self.assertEqual(keep_item.count("[送信済"), 1)

        # refresh_records_list 後も両者の区別が維持される
        app.refresh_records_list(trigger_select=False)
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        self.assertTrue([x for x in items if "e1111111" in x][0].startswith("[コピー済]"))
        self.assertFalse([x for x in items if "e1111111" in x][0].startswith("[コピー済・保持]"))
        self.assertTrue([x for x in items if "e2222222" in x][0].startswith("[送信済・保持]"))

    def _simulate_new_recording_stop(self, app: MeSAPrototypeApp, filepath: str, env: str) -> str:
        """起動後に新規録音→停止（_on_record_stop）して一覧先頭へ追加される実機フローを再現する。"""
        rid = _create_mesaenc(filepath, env, self.dek_store)
        app.is_recording = True
        mock_result = {
            "filepath": filepath,
            "filename": os.path.basename(filepath),
            "duration": 1.0,
            "status": RecordingStatus.COMPLETED,
        }
        with patch.object(app.recorder, "stop_recording", return_value=mock_result):
            app._on_record_stop()
        return rid

    def test_newly_recorded_audio_shows_sent_badge_immediately_without_refresh(self) -> None:
        """回帰5(現象①): 起動後に新規録音→送信しても refresh_records_list なしで即 [送信済]/[送信済・保持] が表示される"""
        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        self.assertEqual(app.listbox.size(), 0)
        self.assertEqual(len(app._listbox_paths), 0)

        # 1. 新規本番録音 -> 通常送信 -> 再走査なしで即 [送信済] が付く
        p_prod = str(self.records_dir / "20261230_180000-20261230_180005_PROD_f1111111.mesaenc")
        self._simulate_new_recording_stop(app, p_prod, ENV_PROD)
        self.assertEqual(app.listbox.size(), 1)
        self.assertEqual(len(app._listbox_paths), 1)
        self.assertEqual(os.path.abspath(app._listbox_paths[0]), os.path.abspath(p_prod))

        with patch.object(app, "refresh_records_list") as mock_refresh:
            app._on_transmission_finished(
                result=self._ok_result("S) 本番VertexAI新規録音"),
                snapshot_target_path=p_prod,
                snapshot_send_mode="normal",
                snapshot_is_external=False,
                snapshot_env="PRODUCTION",
            )
            mock_refresh.assert_not_called()
        self.assertTrue(app.listbox.get(0).startswith("[送信済]"))
        self.assertIn("f1111111", app.listbox.get(0))

        # 2. 新規テスト録音 -> keep_audio 送信 -> 再走査なしで即 [送信済・保持] が付く
        p_keep = str(self.records_dir / "20261230_180500-20261230_180505_TEST_f2222222.mesaenc")
        self._simulate_new_recording_stop(app, p_keep, ENV_TEST)
        self.assertEqual(app.listbox.size(), 2)
        self.assertEqual(len(app._listbox_paths), 2)

        with patch.object(app, "refresh_records_list") as mock_refresh:
            app._on_transmission_finished(
                result=self._ok_result("S) テスト保持新規録音"),
                snapshot_target_path=p_keep,
                snapshot_send_mode="keep_audio",
                snapshot_is_external=False,
                snapshot_env="TEST",
            )
            mock_refresh.assert_not_called()
        self.assertTrue(app.listbox.get(0).startswith("[送信済・保持]"))
        self.assertIn("f2222222", app.listbox.get(0))
        self.assertTrue(app.listbox.get(1).startswith("[送信済]"))
        self.assertIn("f1111111", app.listbox.get(1))

    def test_editing_copied_soap_after_new_recording_never_badges_unsent_recording(self) -> None:
        """回帰6(現象③重大): コピー済み録音A表示中に新規録音Uを追加し、U選択状態でAのSOAPを編集・コピーしてもUに誤バッジが付かない"""
        p_a = str(self.records_dir / "20261230_181000-20261230_181005_PROD_f3333333.mesaenc")
        _create_mesaenc(p_a, ENV_PROD, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("[00:02]\t咳と痰あり", ts_map={"[00:02]": 2.0}),
            snapshot_target_path=p_a,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )
        app._on_copy_soap()
        self.assertTrue(app.listbox.get(0).startswith("[コピー済]"))

        # 新規未送信録音 U を追加（index 0 = U, index 1 = A になる）
        p_u = str(self.records_dir / "20261230_181500-20261230_181505_PROD_f4444444.mesaenc")
        self._simulate_new_recording_stop(app, p_u, ENV_PROD)
        self.assertEqual(app.listbox.size(), 2)
        self.assertIn("f4444444", app.listbox.get(0))
        self.assertIn("f3333333", app.listbox.get(1))
        self.assertEqual(app._displayed_soap_filepath, os.path.abspath(p_a))

        # U (index 0) を選択した状態で A の SOAP を編集 -> U には絶対にバッジが付かず、A (index 1) のみ [送信済] に戻る
        app._select_listbox_entry_by_filepath(p_u, trigger_select=True)
        app.text_result.insert("end", "\nP) 鎮咳薬追加")
        app._on_soap_text_modified()

        row0 = app.listbox.get(0)
        row1 = app.listbox.get(1)
        self.assertIn("f4444444", row0)
        self.assertFalse(row0.startswith("[送信済]"))
        self.assertFalse(row0.startswith("[コピー済]"))
        self.assertIn("f3333333", row1)
        self.assertTrue(row1.startswith("[送信済]"))
        self.assertFalse(app.session_soap_cache.contains(p_u))

        # そのままコピー -> U は未送信のまま、A (index 1) のみ [コピー済] になる
        app._on_copy_soap()
        row0 = app.listbox.get(0)
        row1 = app.listbox.get(1)
        self.assertIn("f4444444", row0)
        self.assertFalse(row0.startswith("[送信済]"))
        self.assertFalse(row0.startswith("[コピー済]"))
        self.assertIn("f3333333", row1)
        self.assertTrue(row1.startswith("[コピー済]"))

        # U 選択状態から A のタイムスタンプをクリック -> A (index 1) が再生され、一覧選択も A (index 1) に戻る
        with patch.object(app, "play_from_seconds", return_value=True) as mock_play:
            started = app._on_timestamp_clicked("[00:02]")
            self.assertTrue(started)
            mock_play.assert_called_once()
            self.assertEqual(os.path.abspath(mock_play.call_args.kwargs["filepath"]), os.path.abspath(p_a))
        self.assertEqual(app.listbox.curselection(), (1,))

        # 第2層防御確認: 万が一 _listbox_paths が1行ズレても実テキスト照合で自己修復し U を汚さない
        app._listbox_paths.pop(0)
        app.text_result.insert("end", "\nP) さらに追記")
        app._on_soap_text_modified()
        self.assertFalse(app.listbox.get(0).startswith("[送信済]"))
        self.assertTrue(app.listbox.get(1).startswith("[送信済]"))
        self.assertEqual(len(app._listbox_paths), 2)

    def test_record_start_and_stop_preserves_unsaved_soap_without_discard_modal(self) -> None:
        """回帰7(現象②): 未コピー SOAP 表示中に新規録音を開始・停止しても警告破棄されず SOAP が完全維持される"""
        p1 = str(self.records_dir / "20261230_182000-20261230_182005_PROD_f5555555.mesaenc")
        _create_mesaenc(p1, ENV_PROD, self.dek_store)

        app = self._start_app(retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        app._on_transmission_finished(
            result=self._ok_result("S) 維持されるべき未コピーSOAP"),
            snapshot_target_path=p1,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )
        self.assertTrue(app.has_unsaved_soap)
        self.assertIn("f5555555", app.lbl_soap_target.cget("text"))

        # 未コピー SOAP がある状態で録音開始 -> 警告・削除なしで録音開始し SOAP を完全維持
        fake_profile = MagicMock()
        fake_profile.api_verification_status = "verified"
        with patch.object(app, "_check_recording_readiness", return_value=(True, "", "", "")), \
                patch.object(app, "get_active_profile", return_value=fake_profile), \
                patch.object(app.recorder, "start_recording", return_value=True), \
                patch.object(app, "_update_timer"), \
                patch.object(app, "_poll_vu_queue"), \
                patch.object(main.ctk_messagebox, "ask_yes_no") as mock_ask:
            app._on_record_start()
            mock_ask.assert_not_called()

        self.assertTrue(app.is_recording)
        self.assertTrue(app.has_unsaved_soap)
        self.assertIn("維持されるべき未コピーSOAP", app.text_result.get("1.0", "end-1c"))
        self.assertEqual(app._displayed_soap_filepath, os.path.abspath(p1))
        self.assertIn("f5555555", app.lbl_soap_target.cget("text"))

        # そのまま録音停止して新規録音 p2 を追加しても、右ペインの p1 SOAP は切り替わらず維持される
        p2 = str(self.records_dir / "20261230_182500-20261230_182505_PROD_f6666666.mesaenc")
        with patch.object(main.ctk_messagebox, "ask_yes_no") as mock_ask:
            self._simulate_new_recording_stop(app, p2, ENV_PROD)
            mock_ask.assert_not_called()

        self.assertFalse(app.is_recording)
        self.assertTrue(app.has_unsaved_soap)
        self.assertIn("維持されるべき未コピーSOAP", app.text_result.get("1.0", "end-1c"))
        self.assertEqual(app._displayed_soap_filepath, os.path.abspath(p1))
        self.assertIn("f6666666", app.listbox.get(0))
        self.assertTrue(app.listbox.get(1).startswith("[送信済]"))
        self.assertIn("f5555555", app.listbox.get(1))


if __name__ == "__main__":
    unittest.main()
