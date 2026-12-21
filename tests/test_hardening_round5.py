"""
tests/test_hardening_round5.py
Hardening Round 5 回帰テストスイート:
- hotkey_manager.py (register()例外時の安全な失敗返却、poll_hotkey_ids()のMAX_POLL_MESSAGES上限)
- mini_gui_window_ctk.py (破棄後update_state()安全無視、_notify_position()重複抑止、volume_level NaN/Infクランプ)
- other_settings_dialog_ctk.py (メールコピー直後閉鎖でのTclError防止、_close()統一、SettingsTransferErrorサニタイズ、インポート後ホットキー状態ラベル更新、WinError 1155でのnotepadフォールバック)
- terms_consent.py (規約ファイル不在・読込失敗時のFail-Closed同意禁止、TermsViewerDialog._on_close()の条件付きgrab_set、utf-8-sig BOM付き見出し処理、小型画面での高さクランプ)
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ["MESA_TEST_MODE"] = "1"

import customtkinter as ctk

import app_paths
import config_manager
import hotkey_manager
import mini_gui_window_ctk as minigui
import other_settings_dialog_ctk as other_dlg
import terms_consent
from settings_transfer import SettingsTransferError


class _RaisingRegisterBackend:
    supported = True

    def register(self, hotkey_id: int, modifiers: int, vk: int):
        raise OSError("simulated register failure")

    def unregister(self, hotkey_id: int) -> bool:
        return True

    def poll_hotkey_ids(self) -> list[int]:
        return []


class TestHotkeyManagerHardeningRound5(unittest.TestCase):
    def test_apply_enabled_catches_register_exception(self) -> None:
        mgr = hotkey_manager.HotkeyManager(backend=_RaisingRegisterBackend())
        results = mgr.apply_enabled(
            {
                hotkey_manager.ACTION_RECORD_TOGGLE: True,
                hotkey_manager.ACTION_MINIGUI_TOGGLE: False,
            }
        )
        rec = results[hotkey_manager.ACTION_RECORD_TOGGLE]
        self.assertTrue(rec.enabled)
        self.assertFalse(rec.registered)
        self.assertEqual(rec.error_code, -1)
        self.assertIn("OSError", rec.message)
        self.assertFalse(results[hotkey_manager.ACTION_MINIGUI_TOGGLE].registered)

    @unittest.skipUnless(sys.platform == "win32", "Win32HotkeyBackend only")
    def test_poll_hotkey_ids_respects_max_poll_messages(self) -> None:
        backend = hotkey_manager.Win32HotkeyBackend()
        total = hotkey_manager.MAX_POLL_MESSAGES + 10
        for i in range(total):
            backend._hit_queue.put_nowait(0x4D01 + (i % 2))
        hits = backend.poll_hotkey_ids()
        self.assertEqual(len(hits), hotkey_manager.MAX_POLL_MESSAGES)
        remaining = backend.poll_hotkey_ids()
        self.assertEqual(len(remaining), 10)

    @unittest.skipUnless(sys.platform == "win32", "Win32HotkeyBackend only")
    def test_dedicated_thread_delivers_wm_hotkey_and_closes_cleanly(self) -> None:
        backend = hotkey_manager.Win32HotkeyBackend()
        try:
            self.assertTrue(backend._ensure_thread())
            tid = backend._thread_id
            self.assertIsNotNone(tid)
            posted = bool(backend._user32.PostThreadMessageW(tid, hotkey_manager.WM_HOTKEY, 0x4D01, 0))
            self.assertTrue(posted)
            # Wait briefly for worker thread to enqueue WM_HOTKEY
            import time
            deadline = time.monotonic() + 2.0
            hits = []
            while time.monotonic() < deadline and not hits:
                hits = backend.poll_hotkey_ids()
                if not hits:
                    time.sleep(0.01)
            self.assertEqual(hits, [0x4D01])
        finally:
            backend.close()
        self.assertIsNone(backend._thread)
        self.assertIsNone(backend._thread_id)


class TestMiniGuiHardeningRound5(unittest.TestCase):
    def setUp(self) -> None:
        self.root = ctk.CTk()
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass

    def test_destroyed_update_dedup_position_and_nonfinite_volume(self) -> None:
        positions: list[tuple[int, int]] = []
        with (
            patch.object(minigui.MiniGuiWindow, "attributes"),
            patch.object(minigui.MiniGuiWindow, "lift"),
        ):
            win = minigui.MiniGuiWindow(
                self.root,
                on_start_record=lambda: None,
                on_stop_record=lambda: None,
                on_restore=lambda: win.close(),
                on_position_change=lambda x, y: positions.append((x, y)),
                initial_pos={"x": 120, "y": 140},
            )
            win.withdraw()

            # NaN / Infinity should clamp safely to 0.0
            for bad_vol in (float("nan"), float("inf"), float("-inf")):
                win.update_state(volume_level=bad_vol)
                self.assertEqual(win._volume_level, 0.0)
                self.assertEqual(win._volume_bar.get(), 0.0)

            # Restore -> close() must not notify the exact same coordinates twice
            with patch.object(win, "get_current_position", return_value=(120, 140)):
                win._handle_restore_click()
            self.assertEqual(positions, [(120, 140)])

            # Simulate widget destroyed while _closed is still False
            win._closed = False
            with patch.object(win, "winfo_exists", return_value=False):
                win.update_state(elapsed_text="09:59", volume_level=0.5)


class TestOtherSettingsDialogHardeningRound5(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root_dir = Path(self._tmp.name)
        app_paths.set_override_app_data_root(self._root_dir)
        self.cm = config_manager.ConfigManager()
        self.root = ctk.CTk()
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass
        app_paths.set_override_app_data_root(None)
        self._tmp.cleanup()

    def test_copy_email_close_cancels_timer_and_reset_callback_is_safe(self) -> None:
        dlg = other_dlg.OtherSettingsDialog(
            parent=self.root,
            config_manager=self.cm,
            hotkey_results={},
        )
        dlg.withdraw()

        dlg._on_copy_email()
        after_id = dlg._copy_reset_after_id
        self.assertIsNotNone(after_id)

        with patch.object(dlg, "after_cancel") as mock_cancel:
            dlg._close()
            mock_cancel.assert_called_once_with(after_id)

        # Calling reset callback after destroy must not raise TclError
        dlg._reset_copy_email_label()

    def test_import_sanitizes_transfer_error_and_updates_hotkey_status_labels(self) -> None:
        dlg = other_dlg.OtherSettingsDialog(
            parent=self.root,
            config_manager=self.cm,
            hotkey_results={},
            on_backup_imported=lambda _applied: {
                hotkey_manager.ACTION_RECORD_TOGGLE: hotkey_manager.HotkeyRegistrationResult(
                    action=hotkey_manager.ACTION_RECORD_TOGGLE,
                    display="Ctrl+Alt+R",
                    enabled=True,
                    registered=True,
                    message="Ctrl+Alt+R 有効",
                ),
                hotkey_manager.ACTION_MINIGUI_TOGGLE: hotkey_manager.HotkeyRegistrationResult(
                    action=hotkey_manager.ACTION_MINIGUI_TOGGLE,
                    display="Ctrl+Alt+M",
                    enabled=True,
                    registered=False,
                    error_code=1409,
                    message="競合",
                ),
            },
        )
        dlg.withdraw()

        try:
            with (
                patch.object(other_dlg.filedialog, "askopenfilename", return_value="dummy.json"),
                patch.object(
                    other_dlg,
                    "parse_and_validate_backup",
                    side_effect=SettingsTransferError(r"Invalid file: C:\Users\DoctorZoe\backup.json"),
                ),
                patch.object(other_dlg.messagebox, "show_error") as mock_err,
            ):
                dlg._on_import_settings()
            err_msg = mock_err.call_args[0][1]
            self.assertNotIn("DoctorZoe", err_msg)

            fake_parsed = MagicMock()
            fake_parsed.describe_for_confirmation.return_value = "確認"
            with (
                patch.object(other_dlg.filedialog, "askopenfilename", return_value="dummy.json"),
                patch.object(other_dlg, "parse_and_validate_backup", return_value=fake_parsed),
                patch.object(other_dlg.messagebox, "ask_yes_no", return_value=True),
                patch.object(other_dlg, "apply_settings_backup", return_value=["general_settings"]),
                patch.object(other_dlg.messagebox, "show_info"),
            ):
                dlg._on_import_settings()

            self.assertIn("登録済み", dlg.lbl_hk_record_status.cget("text"))
            self.assertIn("未登録", dlg.lbl_hk_minigui_status.cget("text"))
        finally:
            dlg._close()

    @unittest.skipUnless(sys.platform == "win32", "Windows WinError 1155 fallback only")
    def test_open_local_path_safely_falls_back_to_notepad_on_winerror_1155(self) -> None:
        md_file = self._root_dir / "THIRD_PARTY_NOTICES.md"
        md_file.write_text("# Notices\n", encoding="utf-8")
        no_assoc = OSError("No application is associated")
        no_assoc.winerror = 1155

        with (
            patch("other_settings_dialog_ctk.os.startfile", side_effect=no_assoc),
            patch("other_settings_dialog_ctk.subprocess.Popen") as mock_popen,
        ):
            other_dlg.open_local_path_safely(md_file)
        mock_popen.assert_called_once_with(["notepad.exe", str(md_file.resolve())])


class TestTermsConsentHardeningRound5(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r5_terms_")
        self.root = ctk.CTk()
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_missing_terms_file_disables_consent_fail_closed(self) -> None:
        missing_path = os.path.join(self.temp_dir, "does_not_exist.md")
        with (
            patch.object(terms_consent.TermsConsentDialog, "lift"),
            patch.object(terms_consent.TermsConsentDialog, "focus_force"),
            patch.object(terms_consent.TermsConsentDialog, "grab_set"),
        ):
            dlg = terms_consent.TermsConsentDialog(
                parent=self.root,
                reason="missing",
                view_only=False,
                terms_path=missing_path,
            )
            try:
                self.assertTrue(dlg._terms_unavailable)
                self.assertIsNotNone(dlg.banner_frame)
                self.assertEqual(dlg.chk_agree.cget("state"), "disabled")
                self.assertEqual(dlg.btn_accept.cget("state"), "disabled")

                dlg.chk_var.set(True)
                dlg._on_toggle_agree()
                self.assertFalse(bool(dlg.chk_var.get()))
                self.assertEqual(dlg.btn_accept.cget("state"), "disabled")

                dlg.chk_var.set(True)
                dlg._on_accept()
                self.assertFalse(dlg.accepted)
                self.assertTrue(dlg.winfo_exists())
            finally:
                dlg._on_decline()

    def test_terms_viewer_only_restores_grab_when_parent_had_grab(self) -> None:
        with (
            patch.object(terms_consent.TermsViewerDialog, "lift"),
            patch.object(terms_consent.TermsViewerDialog, "focus_force"),
            patch.object(terms_consent.TermsViewerDialog, "grab_set"),
            patch.object(terms_consent.TermsViewerDialog, "grab_current", return_value=None),
            patch.object(self.root, "grab_set") as mock_parent_grab,
            patch.object(self.root, "lift"),
            patch.object(self.root, "focus_force"),
        ):
            viewer = terms_consent.TermsViewerDialog(parent=self.root, terms_text="# Hello")
            viewer._on_close()
            mock_parent_grab.assert_not_called()

    def test_bom_markdown_heading_and_small_screen_clamp(self) -> None:
        bom_md = os.path.join(self.temp_dir, "bom_terms.md")
        Path(bom_md).write_bytes("\ufeff# テスト見出し\n本文".encode("utf-8"))
        text, resolved = terms_consent.load_full_terms_text(terms_path=bom_md)
        self.assertEqual(resolved, bom_md)
        self.assertTrue(text.startswith("# テスト見出し"))

        tb = ctk.CTkTextbox(self.root)
        terms_consent.render_markdown_to_textbox(tb, text)
        self.assertIn("h1", tb._textbox.tag_names("1.0"))

        dummy_win = MagicMock()
        dummy_win.winfo_screenwidth.return_value = 1280
        dummy_win.winfo_screenheight.return_value = 720
        eff_w, eff_h = terms_consent._clamp_dialog_size(dummy_win, 800, 680)
        self.assertEqual(eff_w, 800)
        self.assertLessEqual(eff_h, 720 - 72)


if __name__ == "__main__":
    unittest.main()
