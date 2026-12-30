"""
MeSA Open Beta (OB-DOC-01 / OB-UI-02):
利用規約全文の同梱・初回同意・再同意・拒否時クリーン終了・監査ログ記録の単体テスト
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ["MESA_TEST_MODE"] = "1"

import customtkinter as ctk

from config_manager import AppSettingsCorruptionError, CURRENT_TERMS_VERSION, ConfigManager
from main import MeSAPrototypeApp
from terms_consent import TermsConsentDialog, TermsViewerDialog, load_full_terms_text


class TestOBUI02TermsConsent(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_ob_ui02_")
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir
        self.records_dir = os.path.join(self.temp_dir, "records")
        os.makedirs(self.records_dir, exist_ok=True)
        self.repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        elif "LOCALAPPDATA" in os.environ:
            del os.environ["LOCALAPPDATA"]
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. 利用規約全文と PyInstaller spec 同梱確認
    # ------------------------------------------------------------------

    def test_01_terms_doc_finalized_bundled_in_spec_and_loadable(self):
        """USER_TERMS_AND_DISCLAIMER.md が Open Beta 適用版であり spec に含まれ読み込めること"""
        text, resolved = load_full_terms_text()
        self.assertIsNotNone(resolved)
        self.assertTrue(os.path.isfile(resolved))
        self.assertEqual(CURRENT_TERMS_VERSION, "open-beta-v18")
        self.assertIn(CURRENT_TERMS_VERSION, text)
        self.assertNotIn("DRAFT", text)
        self.assertIn("第4条（安全利用 6 条件および医師の確認責任）", text)

        spec_path = os.path.join(self.repo_root, "MedicalSOAPAssistant.spec")
        with open(spec_path, "r", encoding="utf-8") as f:
            spec_text = f.read()
        self.assertIn("docs/USER_TERMS_AND_DISCLAIMER.md", spec_text)

    # ------------------------------------------------------------------
    # 2. ConfigManager: 同意保存・再読込・版数判定・破損 Fail-Closed
    # ------------------------------------------------------------------

    def test_02_config_manager_consent_persistence_and_version_check(self):
        """app_settings.json への同意保存・既存設定保持・旧版数検知を確認"""
        cfg = ConfigManager()

        ok, reason, rec = cfg.get_terms_consent_state()
        self.assertFalse(ok)
        self.assertEqual(reason, "missing")
        self.assertIsNone(rec)

        cfg.save_mic_settings("Test Mic", "WASAPI", [])
        saved = cfg.save_terms_consent(version=CURRENT_TERMS_VERSION, accepted_at="2026-12-11T23:55:00+09:00")
        self.assertEqual(saved["accepted"], True)
        self.assertEqual(saved["version"], CURRENT_TERMS_VERSION)
        self.assertEqual(saved["accepted_at"], "2026-12-11T23:55:00+09:00")

        cfg2 = ConfigManager()
        ok2, reason2, rec2 = cfg2.get_terms_consent_state()
        self.assertTrue(ok2)
        self.assertEqual(reason2, "valid")
        self.assertEqual(rec2["version"], CURRENT_TERMS_VERSION)

        # 既存設定保持と個人情報非保存の確認
        raw = cfg2.load_app_settings()
        self.assertEqual(raw["input_device"], "Test Mic")
        self.assertEqual(set(raw["terms_consent"].keys()), {"accepted", "version", "accepted_at"})

        # 旧版数 (open-beta-v17 含む) -> version_mismatch で再同意を要求すること
        raw["terms_consent"]["version"] = "open-beta-v17"
        cfg2.save_app_settings(raw)
        ok3, reason3, _ = cfg2.get_terms_consent_state()
        self.assertFalse(ok3)
        self.assertEqual(reason3, "version_mismatch")

        # accepted=False -> not_accepted
        raw["terms_consent"]["accepted"] = False
        cfg2.save_app_settings(raw)
        ok4, reason4, _ = cfg2.get_terms_consent_state()
        self.assertFalse(ok4)
        self.assertEqual(reason4, "not_accepted")

        # 不正構造 -> invalid
        raw["terms_consent"] = "corrupt_string"
        cfg2.save_app_settings(raw)
        ok5, reason5, _ = cfg2.get_terms_consent_state()
        self.assertFalse(ok5)
        self.assertEqual(reason5, "invalid")

    def test_03_config_manager_corrupt_app_settings_blocks_consent_save_fail_closed(self):
        """app_settings.json 破損時は settings_corrupt を返し同意保存を Fail-Closed で拒否すること"""
        cfg = ConfigManager()
        with open(cfg.app_settings_path, "w", encoding="utf-8") as f:
            f.write("{broken json")

        ok, reason, details = cfg.get_terms_consent_state()
        self.assertFalse(ok)
        self.assertEqual(reason, "settings_corrupt")
        self.assertIn("backup_path", details)

        with self.assertRaises(AppSettingsCorruptionError):
            cfg.save_terms_consent()

    # ------------------------------------------------------------------
    # 3. UI: TermsConsentDialog / TermsViewerDialog の動作検証
    # ------------------------------------------------------------------

    def test_04_terms_consent_dialog_checkbox_viewer_and_decline(self):
        """1画面で重要ポイント＋規約全文が整形表示され、チェック前は同意ボタン無効、同意・拒否が正しく判定されること"""
        root = ctk.CTk()
        root.withdraw()
        try:
            dlg = TermsConsentDialog(parent=root, reason="missing", view_only=False)
            self.assertIsNone(dlg.banner_frame)
            self.assertFalse(bool(dlg.chk_var.get()))
            self.assertEqual(dlg.btn_accept.cget("state"), "disabled")

            # 同意ダイアログ本体に冒頭ハイライト＋全文が直接整形表示されていること
            full_body = dlg.summary_box.get("1.0", "end-1c")
            self.assertIn("▌ ご利用前の重要ポイント（必ずご確認ください）", full_body)
            self.assertIn("▌ 第1条（本ソフトウェアの目的と位置づけ）", full_body)
            self.assertIn("▌ 第3条（動作モードの区分：テスト環境と本番環境）", full_body)
            self.assertIn("▌ 第4条（安全利用 6 条件および医師の確認責任）", full_body)
            self.assertIn("【重要】", full_body)
            self.assertEqual(full_body.count("【重要注意】"), 1)
            self.assertNotIn("## ", full_body)
            self.assertNotIn("**", full_body)
            self.assertNotIn("[!IMPORTANT]", full_body)
            self.assertNotIn("PRODUCTION", full_body)

            # チェックなしのまま呼んでも accepted にならない
            dlg._on_accept()
            self.assertFalse(dlg.accepted)
            self.assertTrue(dlg.winfo_exists())

            # チェックすると同意ボタン有効化
            dlg.chk_var.set(True)
            dlg._on_toggle_agree()
            self.assertEqual(dlg.btn_accept.cget("state"), "normal")

            dlg._on_accept()
            self.assertTrue(dlg.accepted)

            # 拒否ボタンは accepted=False で閉じる（版数不一致時はバナー表示あり）
            dlg2 = TermsConsentDialog(parent=root, reason="version_mismatch", existing_consent={"version": "v14"}, view_only=False)
            self.assertIsNotNone(dlg2.banner_frame)
            dlg2.chk_var.set(True)
            dlg2._on_decline()
            self.assertFalse(dlg2.accepted)
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 4. 起動ゲート統合: 同意/拒否/版数改訂/保存失敗/破損 + ログ出力
    # ------------------------------------------------------------------

    def test_05_startup_consent_gate_accept_saves_and_logs_audit(self):
        """起動時同意で同意すると app_settings.json 保存＋監査ログ記録され、次回以降はスキップされること"""
        fake_dlg = MagicMock(accepted=True)
        with patch("main.TermsConsentDialog", return_value=fake_dlg) as mock_cls, \
             patch.object(MeSAPrototypeApp, "wait_window"):
            app = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=True)
            self.assertTrue(app.terms_consent_granted)
            mock_cls.assert_called_once()
            _, kwargs = mock_cls.call_args
            self.assertEqual(kwargs["reason"], "missing")
            self.assertFalse(kwargs["view_only"])

            log_path = os.path.join(self.temp_dir, "MedicalSOAPAssistant", "logs", "app.log")
            with open(log_path, "r", encoding="utf-8") as lf:
                log_text = lf.read()
            self.assertIn(f"[監査ログ] 利用規約への同意完了: 版数={CURRENT_TERMS_VERSION}", log_text)
            self.assertIn("同意日時=", log_text)

            app1_state = {}

            def _check_app1_visible():
                app1_state["state"] = app.state()
                app1_state["viewable"] = app.winfo_viewable()
                try:
                    app._finalize_and_destroy()
                except Exception:
                    pass

            app.after(50, _check_app1_visible)
            app.mainloop()
            self.assertEqual(app1_state.get("state"), "normal")
            self.assertEqual(app1_state.get("viewable"), 1)

        # 2回目起動では同意画面を出さず通過し、mainloop 進入後も非表示(withdrawn)にならず可視表示されること
        with patch("main.TermsConsentDialog") as mock_cls_2:
            app2 = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=True)
            self.assertTrue(app2.terms_consent_granted)
            mock_cls_2.assert_not_called()
            observed_state = {}

            def _check_visible_and_quit():
                observed_state["state"] = app2.state()
                observed_state["viewable"] = app2.winfo_viewable()
                try:
                    app2._finalize_and_destroy()
                except Exception:
                    pass

            app2.after(50, _check_visible_and_quit)
            app2.mainloop()
            self.assertEqual(observed_state.get("state"), "normal")
            self.assertEqual(observed_state.get("viewable"), 1)

    def test_06_startup_consent_gate_decline_exits_cleanly_and_allows_retry(self):
        """同意拒否時は利用不可・設定未保存・Mutex解放で終了し、次回起動時は再び同意画面へ誘導されること"""
        mock_locker = MagicMock()
        mock_locker.is_locked = True
        fake_decline = MagicMock(accepted=False)

        with patch("main.TermsConsentDialog", return_value=fake_decline), \
             patch.object(MeSAPrototypeApp, "wait_window"):
            app = MeSAPrototypeApp(
                records_dir=self.records_dir,
                single_instance_locker=mock_locker,
                require_terms_consent=True,
            )
            self.assertFalse(app.terms_consent_granted)
            mock_locker.release.assert_called_once()

        cfg = ConfigManager()
        ok, reason, _ = cfg.get_terms_consent_state()
        self.assertFalse(ok)
        self.assertEqual(reason, "missing")

        log_path = os.path.join(self.temp_dir, "MedicalSOAPAssistant", "logs", "app.log")
        with open(log_path, "r", encoding="utf-8") as lf:
            self.assertIn("[監査ログ] 利用規約未同意により起動を終了", lf.read())

        # 次回起動で同意すれば通常利用可能
        fake_accept = MagicMock(accepted=True)
        with patch("main.TermsConsentDialog", return_value=fake_accept), \
             patch.object(MeSAPrototypeApp, "wait_window"):
            app_retry = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=True)
            self.assertTrue(app_retry.terms_consent_granted)
            try:
                app_retry._finalize_and_destroy()
            except Exception:
                pass

    def test_07_startup_consent_gate_version_mismatch_save_failure_and_corrupt_settings(self):
        """版数不一致時の再同意、保存失敗時の起動拒否、および設定破損時の Fail-Closed 停止を確認"""
        cfg = ConfigManager()
        cfg.save_terms_consent(version="open-beta-v14", accepted_at="2026-11-25T10:00:00+09:00")

        # 1) 版数不一致で再同意要求し、保存に失敗した場合は起動拒否
        fake_accept = MagicMock(accepted=True)
        with patch("main.TermsConsentDialog", return_value=fake_accept) as mock_cls, \
             patch.object(MeSAPrototypeApp, "wait_window"), \
             patch.object(ConfigManager, "save_terms_consent", side_effect=OSError("disk full")), \
             patch("ctk_messagebox.show_error") as mock_err:
            app_fail = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=True)
            self.assertFalse(app_fail.terms_consent_granted)
            self.assertEqual(mock_cls.call_args.kwargs["reason"], "version_mismatch")
            mock_err.assert_called_once()
            self.assertIn("同意記録の保存エラー", mock_err.call_args[0][0])

        # 2) app_settings.json 破損時はダイアログすら通過させず Fail-Closed 停止
        with open(cfg.app_settings_path, "w", encoding="utf-8") as f:
            f.write("{broken")

        with patch("main.TermsConsentDialog") as mock_cls_corrupt, \
             patch("ctk_messagebox.show_error") as mock_err_corrupt:
            app_corrupt = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=True)
            self.assertFalse(app_corrupt.terms_consent_granted)
            mock_cls_corrupt.assert_not_called()
            mock_err_corrupt.assert_called_once()
            self.assertIn("利用規約同意の確認エラー", mock_err_corrupt.call_args[0][0])

    def test_08_main_window_review_terms_button_opens_view_only_dialog(self):
        """メイン画面左下の「利用規約・免責事項」リンクから同意済み情報付きで閲覧専用画面を開けること"""
        cfg = ConfigManager()
        saved = cfg.save_terms_consent(version=CURRENT_TERMS_VERSION, accepted_at="2026-12-11T23:58:00+09:00")

        app = MeSAPrototypeApp(records_dir=self.records_dir)
        app.withdraw()
        self.assertEqual(len(app.settings_buttons), 5)
        self.assertEqual(app.btn_terms_info.cget("text"), "利用規約・免責事項")
        self.assertIn("MeSA v", app.lbl_app_version_footer.cget("text"))

        with patch("main.TermsConsentDialog") as mock_cls, \
             patch.object(app, "wait_window"):
            app._on_open_terms_dialog()
            mock_cls.assert_called_once()
            kwargs = mock_cls.call_args.kwargs
            self.assertTrue(kwargs["view_only"])
            self.assertEqual(kwargs["existing_consent"], saved)

        try:
            app._finalize_and_destroy()
        except Exception:
            pass


if __name__ == "__main__":
    unittest.main()
