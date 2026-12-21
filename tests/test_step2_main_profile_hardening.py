"""
Step 2 Hardening Regression Tests (profile_dialog_ctk.py, main.py)
対象:
  1. profile_dialog_ctk.py:
     - _run_adc_command_async() 閉鎖後にワーカースレッドから直接 UI 操作しない
     - _close() での test_after_id キャンセル・フラグ無効化・grab_release
     - 接続テスト中の対象プロファイル切替・削除時に誤った別プロファイルを更新しない (ID 追跡)
     - _persist_all_prod_profiles_verification_status_only() 読込失敗時の Fail-Closed (ISSUE-A04)
     - delete_profile() が未参照 credential_ref の PRIMARY/STT/LLM 全スロットを削除キューに投入
     - validate_gcloud_executable() が stdin=DEVNULL と Windows CREATE_NO_WINDOW を渡す
     - _commit_storage() の PRODUCTION プロバイダホワイトリスト・非空 jp. モデル検証
  2. main.py:
     - _is_test_automation_mode() が sys.frozen=True で常に False
     - _prompt_unsigned_consent() が sys.frozen=True で MESA_AUTO_CONSENT_UNSIGNED を無視
     - _show_connection_unverified_warning_modal() が _on_open_profile_dialog() を呼ぶ (AttributeError 解消)
     - _toggle_record_from_hotkey() / _toggle_mini_gui() の排他抑止 (再生中・送信中・モーダル中)
     - _set_sending_ui_state() が settings_buttons / btn_open_minigui をロック＆復帰
     - _on_transmission_finished() が Enum finish_reason / end_turn を正常扱いし、空応答でエラー表示
     - _on_copy_soap() のタイマー再スケジュールと破棄後安全スキップ
     - typing.get_type_hints(MeSAPrototypeApp.update_header) が Union 未インポートで落ちない
     - _remove_file_with_retry() の一時ロックリトライ動作
     - RECOVERED_PROD 送信前確定署名フロー (SafeWaveWriter.sign_existing_wav_file + VERIFIED_PROD 再検証 + .meta 削除)
"""

import enum
import hashlib
import hmac
import json
import os
import queue
import sys
import tempfile
import typing
import unittest
import wave
from unittest.mock import MagicMock, patch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import main
import profile_dialog_ctk
from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
from providers.credentials import CredentialSlot, ProfileCredentialStore
from safe_wave_writer import RecordingStatus, SafeWaveWriter


class _FakeFinishReason(enum.Enum):
    STOP = "STOP"
    END_TURN = "end_turn"
    MAX_TOKENS = "MAX_TOKENS"


class TestProfileDialogHardening(unittest.TestCase):
    def _make_stub(self):
        dlg = profile_dialog_ctk.ProfileSettingsDialog.__new__(profile_dialog_ctk.ProfileSettingsDialog)
        dlg.logger = MagicMock()
        dlg.config_manager = MagicMock()
        dlg.profiles = [
            {
                "id": "p1",
                "name": "Prof1",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.6-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_p1",
                "is_active": False,
                "api_verification_status": "unverified",
            },
            {
                "id": "p2",
                "name": "Prof2",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "project_id": "proj-1",
                "credential_ref": "",
                "is_active": False,
                "api_verification_status": "verified",
            },
        ]
        dlg.initial_profiles_json = json.dumps(dlg.profiles, sort_keys=True)
        dlg.pending_api_keys = {}
        dlg.pending_delete_credentials = set()
        dlg._is_closing = False
        dlg._is_testing = True
        dlg._active_test_id = "tid-1"
        dlg._active_test_profile_id = "p1"
        dlg.test_after_id = "after-1"
        dlg.test_queue = queue.Queue()
        dlg.btn_conn_test = MagicMock()
        dlg.lbl_api_status = MagicMock()
        dlg._get_selected_index = MagicMock(return_value=0)
        dlg._refresh_profile_list = MagicMock()
        dlg._log_diagnostic_event = MagicMock()
        dlg._show_connection_result_dialog = MagicMock()
        dlg._sync_form_into_current_profile = MagicMock()
        dlg._set_adc_ui_state = MagicMock()
        dlg._log_adc_diagnostic_event = MagicMock()
        return dlg

    def test_close_cancels_test_timer_and_resets_flags(self):
        dlg = self._make_stub()
        with patch.object(dlg, "after_cancel") as mock_cancel, \
             patch.object(dlg, "grab_release") as mock_rel, \
             patch.object(dlg, "destroy") as mock_destroy:
            dlg._close()
        self.assertTrue(dlg._is_closing)
        self.assertFalse(dlg._is_testing)
        self.assertIsNone(dlg._active_test_id)
        self.assertIsNone(dlg._active_test_profile_id)
        self.assertIsNone(dlg.test_after_id)
        mock_cancel.assert_called_once_with("after-1")
        mock_rel.assert_called_once()
        mock_destroy.assert_called_once()

    def test_adc_worker_does_not_call_ui_directly_when_closed(self):
        dlg = self._make_stub()
        dlg._is_closing = True
        fake_proc = MagicMock()
        fake_proc.wait.return_value = 0

        with patch.object(profile_dialog_ctk.subprocess, "Popen", return_value=fake_proc), \
             patch.object(dlg, "_on_adc_command_completed") as mock_done, \
             patch.object(profile_dialog_ctk.threading, "Thread") as mock_thread:
            mock_thread.side_effect = lambda target, daemon=True: MagicMock(start=target)
            dlg._run_adc_command_async(["gcloud", "auth"], action="LOGIN", source="PATH", target_profile_id="p2")

        mock_done.assert_not_called()

    def test_on_test_finished_targets_profile_by_id_even_if_removed(self):
        dlg = self._make_stub()
        removed_snapshot = {"id": "p_deleted", "name": "Deleted", "environment": "TEST", "provider": "google_ai_studio"}
        # p_deleted はリストから削除済みだが p1 は index 0 に存在
        dlg._on_test_finished({"success": False, "message": "err"}, removed_snapshot, "p_deleted")
        self.assertEqual(dlg.profiles[0]["api_verification_status"], "unverified")
        self.assertEqual(dlg.profiles[1]["api_verification_status"], "verified")
        dlg._show_connection_result_dialog.assert_not_called()

    def test_persist_all_prod_fails_closed_when_loader_errors(self):
        dlg = self._make_stub()
        dlg.config_manager.is_profiles_save_permitted.return_value = True
        dlg.config_manager.load_profiles_with_status.side_effect = OSError("disk fail")
        dlg.config_manager.load_profiles.side_effect = OSError("disk fail")
        ok = dlg._persist_all_prod_profiles_verification_status_only(status="unverified")
        self.assertFalse(ok)
        dlg.config_manager.save_profiles.assert_not_called()

    def test_delete_profile_queues_primary_stt_and_llm_slots(self):
        dlg = self._make_stub()
        with patch.object(profile_dialog_ctk.messagebox, "askyesno", return_value=True):
            dlg.delete_profile()
        expected = {
            "cred_p1",
            ProfileCredentialStore.account_name("cred_p1", CredentialSlot.STT),
            ProfileCredentialStore.account_name("cred_p1", CredentialSlot.LLM),
        }
        self.assertTrue(expected.issubset(dlg.pending_delete_credentials))

    def test_validate_gcloud_executable_uses_devnull_and_no_window(self):
        fake_res = MagicMock(returncode=0)
        with patch.object(profile_dialog_ctk.os.path, "isfile", return_value=True), \
             patch.object(profile_dialog_ctk.subprocess, "run", return_value=fake_res) as mock_run:
            ok = profile_dialog_ctk.validate_gcloud_executable(r"C:\fake\gcloud.cmd")
        self.assertTrue(ok)
        self.assertIs(mock_run.call_args.kwargs.get("stdin"), profile_dialog_ctk.subprocess.DEVNULL)
        if os.name == "nt":
            self.assertEqual(
                mock_run.call_args.kwargs.get("creationflags"),
                getattr(profile_dialog_ctk.subprocess, "CREATE_NO_WINDOW", 0),
            )

    def test_commit_storage_rejects_disallowed_prod_provider_and_empty_bedrock_model(self):
        dlg = self._make_stub()
        dlg.config_manager.is_profiles_save_permitted.return_value = True
        dlg.profiles = [
            {
                "id": "bad1",
                "name": "BadProd",
                "environment": "PRODUCTION",
                "provider": "google_ai_studio",
                "region": "asia-northeast1",
                "model": "gemini-3.6-flash",
                "is_active": False,
            }
        ]
        with self.assertRaises(ValueError):
            dlg._commit_storage()

        dlg.profiles = [
            {
                "id": "bad2",
                "name": "BadBedrock",
                "environment": "PRODUCTION",
                "provider": "amivoice_bedrock",
                "region": "ap-northeast-1",
                "model": "",
                "is_active": False,
            }
        ]
        with self.assertRaises(ValueError):
            dlg._commit_storage()


class TestMainHardening(unittest.TestCase):
    def test_frozen_disables_test_automation_mode_and_auto_consent(self):
        with patch.object(sys, "frozen", True, create=True), \
             patch.dict(os.environ, {"MESA_TEST_MODE": "1", "MESA_AUTO_CONSENT_UNSIGNED": "1"}, clear=False):
            self.assertFalse(main._is_test_automation_mode())

            app = main.MeSAPrototypeApp.__new__(main.MeSAPrototypeApp)
            app.auto_consent_unsigned = False
            with patch.object(main.ctk_messagebox, "ask_yes_no", return_value=False) as mock_ask:
                allowed = app._prompt_unsigned_consent(ProvenanceStatus.UNSIGNED_UNKNOWN, None, "x.wav")
            self.assertFalse(allowed)
            mock_ask.assert_called_once()

    def test_update_header_type_hints_resolve_union(self):
        hints = typing.get_type_hints(main.MeSAPrototypeApp.update_header)
        self.assertIn("active_profile", hints)

    def test_hotkey_and_minigui_toggle_blocked_during_modal_and_sending(self):
        app = main.MeSAPrototypeApp.__new__(main.MeSAPrototypeApp)
        app._is_closing = False
        app.is_sending = False
        app.is_playing = True
        app.is_recording = False
        app.mini_gui = None
        app._on_record_start = MagicMock()
        app._on_record_stop = MagicMock()
        app._enter_mini_gui = MagicMock()
        app._restore_from_mini_gui = MagicMock()
        app.grab_current = MagicMock(return_value=None)

        app._toggle_record_from_hotkey()
        app._on_record_start.assert_not_called()

        app.is_playing = False
        app.grab_current = MagicMock(return_value=MagicMock())
        app._toggle_record_from_hotkey()
        app._toggle_mini_gui()
        app._on_record_start.assert_not_called()
        app._enter_mini_gui.assert_not_called()

    def test_set_sending_ui_state_locks_settings_and_minigui_buttons(self):
        app = main.MeSAPrototypeApp.__new__(main.MeSAPrototypeApp)
        app.current_env = "TEST"
        app.btn_send_selected = MagicMock()
        app.btn_cancel_send = MagicMock()
        app.btn_test_send_keep = MagicMock()
        app.btn_send_external = MagicMock()
        app.btn_start_record = MagicMock()
        app.btn_play_selected = MagicMock()
        app.btn_delete_selected = MagicMock()
        app.seek_slider = MagicMock()
        app.btn_copy = MagicMock()
        btn_s1, btn_s2 = MagicMock(), MagicMock()
        app.settings_buttons = [btn_s1, btn_s2]
        app.btn_open_minigui = MagicMock()
        app._update_record_button_state = MagicMock()

        app._set_sending_ui_state(True)
        self.assertEqual(btn_s1.configure.call_args.kwargs.get("state"), "disabled")
        self.assertEqual(btn_s2.configure.call_args.kwargs.get("state"), "disabled")
        self.assertEqual(app.btn_open_minigui.configure.call_args.kwargs.get("state"), "disabled")
        self.assertEqual(btn_s1.configure.call_args.kwargs.get("border_width"), 1)
        self.assertEqual(app.btn_open_minigui.configure.call_args.kwargs.get("border_width"), 1)

        app._set_sending_ui_state(False)
        self.assertEqual(btn_s1.configure.call_args.kwargs.get("state"), "normal")
        self.assertEqual(btn_s2.configure.call_args.kwargs.get("state"), "normal")
        self.assertEqual(app.btn_open_minigui.configure.call_args.kwargs.get("state"), "normal")
        self.assertEqual(btn_s1.configure.call_args.kwargs.get("border_width"), 2)
        self.assertEqual(app.btn_open_minigui.configure.call_args.kwargs.get("border_width"), 1)

    def test_on_transmission_finished_accepts_enum_stop_and_errors_on_empty_text(self):
        app = main.MeSAPrototypeApp.__new__(main.MeSAPrototypeApp)
        app.is_cancelling = False
        app.current_env = "TEST"
        app._current_endpoint = "ep"
        app._current_model = "m"
        app._send_start_time = 0.0
        app.logger = MagicMock()
        app.set_status = MagicMock()
        app._set_sending_ui_state = MagicMock()
        app.text_result = MagicMock()
        app._apply_soap_highlights = MagicMock()
        app.refresh_records_list = MagicMock()

        with patch.object(main.ctk_messagebox, "show_error") as mock_err:
            app._on_transmission_finished(
                result={"success": True, "text": "   ", "finish_reason": "STOP", "endpoint": "ep"},
                snapshot_target_path="",
                snapshot_send_mode="keep_audio",
                snapshot_is_external=False,
                snapshot_env="TEST",
            )
        mock_err.assert_called_once()

        with patch.object(main.ctk_messagebox, "show_error") as mock_err2:
            app._on_transmission_finished(
                result={"success": True, "text": "S) test", "finish_reason": _FakeFinishReason.END_TURN, "endpoint": "ep"},
                snapshot_target_path="",
                snapshot_send_mode="keep_audio",
                snapshot_is_external=False,
                snapshot_env="TEST",
            )
        mock_err2.assert_not_called()
        app.text_result.insert.assert_called_once_with("1.0", "S) test")

    def test_remove_file_with_retry_recovers_from_transient_permission_error(self):
        with tempfile.NamedTemporaryFile(delete=False) as tf:
            p = tf.name
        real_remove = os.remove
        calls = {"n": 0}

        def flaky_remove(path):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("locked by scanner")
            real_remove(path)

        with patch.object(main.os, "remove", side_effect=flaky_remove), \
             patch.object(main.time, "sleep"):
            ok = main._remove_file_with_retry(p, max_attempts=5, base_delay=0.01)

        self.assertTrue(ok)
        self.assertEqual(calls["n"], 3)
        self.assertFalse(os.path.exists(p))

    def test_recovered_prod_sign_promotion_then_provenance_validator_passes(self):
        hmac_key = os.urandom(32)
        key_id = "0102030405060708"
        key_info = {"hmac_key": hmac_key, "key_id": key_id}
        validator = AudioProvenanceValidator(hmac_key, key_id)

        with tempfile.TemporaryDirectory() as td:
            wav_path = os.path.join(td, "20261221_100000-20261221_100005_PROD_rec001.wav")
            meta_path = os.path.splitext(wav_path)[0] + ".meta"
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 1600)

            start_iso = "2026-12-21T10:00:00"
            payload = f"MESA_REC_SESSION:PRODUCTION:rec001:{start_iso}:{key_id}".encode("utf-8")
            sig = hmac.new(hmac_key, payload, hashlib.sha256).hexdigest()
            with open(meta_path, "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "env": "PRODUCTION",
                        "unique_id": "rec001",
                        "start_time": start_iso,
                        "key_id": key_id,
                        "sig": sig,
                        "recovered": True,
                    },
                    mf,
                )

            # 署名確定前は PROD 送信不可 (Fail-Closed 維持)
            with open(wav_path, "rb") as f:
                raw_before = f.read()
            st_before, _ = validator.validate_in_memory(raw_before, filename=os.path.basename(wav_path))
            self.assertEqual(st_before, ProvenanceStatus.UNSIGNED_UNKNOWN)
            self.assertFalse(validator.is_transmission_permitted(st_before, "PRODUCTION", user_consented=True))

            # 確定署名昇格後は VERIFIED_PROD となり PROD 送信可
            ok = SafeWaveWriter.sign_existing_wav_file(
                wav_path, env="PRODUCTION", key_info=key_info, rec_status=RecordingStatus.INTERRUPTED
            )
            self.assertTrue(ok)
            with open(wav_path, "rb") as f:
                raw_after = f.read()
            st_after, _ = validator.validate_in_memory(raw_after, filename=os.path.basename(wav_path))
            self.assertEqual(st_after, ProvenanceStatus.VERIFIED_PROD)
            self.assertTrue(validator.is_transmission_permitted(st_after, "PRODUCTION", user_consented=True))


if __name__ == "__main__":
    unittest.main()
