"""Integration tests for Phase 2B Step 3 (OtherSettingsDialog + main.py wiring)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_paths
import config_manager
import hotkey_manager
import main as mesa_main
import mini_gui_window_ctk as minigui
import other_settings_dialog_ctk as other_dlg


class FakeBackend:
    supported = True

    def __init__(self) -> None:
        self.registered: set[int] = set()
        self.queue: list[int] = []

    def register(self, hotkey_id: int, modifiers: int, vk: int):
        self.registered.add(hotkey_id)
        return True, None

    def unregister(self, hotkey_id: int) -> bool:
        self.registered.discard(hotkey_id)
        return True

    def poll_hotkey_ids(self) -> list[int]:
        out = list(self.queue)
        self.queue.clear()
        return out


class TestPhase2BStep3Integration(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["MESA_TEST_MODE"] = "1"
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        app_paths.set_override_app_data_root(self._root)
        app_paths.set_override_keyring_service_name("MeSA_Test_Phase2B_Step3")
        app_paths.set_override_mutex_name("MeSA_Test_Phase2B_Step3_Mutex")
        self.app = mesa_main.MeSAPrototypeApp(
            records_dir=str(self._root / "records"),
            require_terms_consent=False,
        )
        self.app.withdraw()

    def tearDown(self) -> None:
        try:
            self.app._unregister_hotkeys()
            if self.app.mini_gui is not None:
                self.app.mini_gui.close()
                self.app.mini_gui = None
            logger = getattr(self.app, "logger", None)
            if logger is not None:
                for h in list(logger.handlers):
                    try:
                        h.close()
                    except Exception:
                        pass
                    logger.removeHandler(h)
            self.app.destroy()
        except Exception:
            pass
        app_paths.set_override_app_data_root(None)
        app_paths.set_override_keyring_service_name(None)
        app_paths.set_override_mutex_name(None)
        self._tmp.cleanup()

    def test_left_pane_buttons_and_footer_links_exist(self) -> None:
        self.assertEqual(len(self.app.settings_buttons), 5)
        self.assertIn("その他設定", self.app.settings_buttons[4].cget("text"))
        self.assertEqual(self.app.btn_open_minigui.cget("text"), "ミニ表示")
        self.assertEqual(self.app.btn_official_site.cget("text"), "公式サイト")

    def test_minigui_enter_sync_restore_and_hotkey_toggle(self) -> None:
        self.app.hotkey_manager = hotkey_manager.HotkeyManager(backend=FakeBackend())
        self.app._apply_hotkey_preferences(
            {"hotkey_record_enabled": True, "hotkey_minigui_enabled": True}
        )

        # Enter miniGUI quietly (prevent test window from popping to foreground)
        with (
            patch.object(minigui.MiniGuiWindow, "attributes") as mock_attrs,
            patch.object(minigui.MiniGuiWindow, "lift"),
            patch.object(self.app, "deiconify") as mock_deiconify,
            patch.object(self.app, "lift") as mock_lift,
            patch.object(self.app, "focus_force") as mock_focus,
        ):
            self.app._enter_mini_gui()
            self.assertIsNotNone(self.app.mini_gui)
            self.app.mini_gui.withdraw()
            mock_attrs.assert_any_call("-topmost", True)

            self.app._last_prod_count = 2
            self.app._last_test_count = 4
            self.app.current_env = "PRODUCTION"
            self.app._sync_mini_gui()
            self.assertEqual(
                self.app.mini_gui._lbl_counts.cget("text"),
                "本番 2件 / テスト 4件",
            )

            # Simulate OtherSettingsDialog saving horizontal layout + topmost off
            self.app._on_other_settings_saved(
                {
                    "hotkey_record_enabled": False,
                    "hotkey_minigui_enabled": True,
                    "minigui_topmost": False,
                    "minigui_layout": "horizontal",
                }
            )
            self.assertEqual(self.app.mini_gui.layout_mode, "horizontal")
            self.assertFalse(self.app.mini_gui.is_topmost)
            mock_attrs.assert_any_call("-topmost", False)
            self.assertFalse(
                self.app.hotkey_manager.last_results[hotkey_manager.ACTION_RECORD_TOGGLE].registered
            )

            # Restore via toggle (verified via mocks without flashing main window)
            self.app._toggle_mini_gui()
            self.assertIsNone(self.app.mini_gui)
            mock_deiconify.assert_called_once()
            mock_lift.assert_called_once()
            mock_focus.assert_called_once()

    def test_other_settings_dialog_save_and_copy_email_no_mailto(self) -> None:
        saved_holder: list[dict] = []
        dlg = other_dlg.OtherSettingsDialog(
            parent=self.app,
            config_manager=self.app.config_manager,
            hotkey_results={},
            on_settings_saved=lambda p: saved_holder.append(p),
        )
        dlg.withdraw()

        self.assertEqual(other_dlg.AUTHOR_COPYRIGHT, "© MZCMYK")
        self.assertEqual(other_dlg.AUTHOR_CONTACT_EMAIL, "mzcmyk@gmail.com")
        dlg._on_copy_email()
        self.assertEqual(dlg.clipboard_get(), "mzcmyk@gmail.com")

        dlg.var_layout.set("horizontal")
        dlg.var_topmost.set(False)
        dlg.var_hk_record.set(False)
        dlg._on_save_and_close()

        self.assertEqual(len(saved_holder), 1)
        self.assertEqual(saved_holder[0]["minigui_layout"], "horizontal")
        self.assertFalse(saved_holder[0]["minigui_topmost"])
        self.assertFalse(saved_holder[0]["hotkey_record_enabled"])

    def test_official_site_link_opens_expected_url(self) -> None:
        with patch("webbrowser.open") as mock_open:
            self.app._on_open_official_site()
            mock_open.assert_called_once_with(config_manager.MESA_OFFICIAL_HOMEPAGE_URL)


if __name__ == "__main__":
    unittest.main()
