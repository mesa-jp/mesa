"""
Step 3 (Dark Mode via ui_theme.py) regression & contrast verification tests.
"""

import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import customtkinter as ctk

import config_manager
import mini_gui_window_ctk
import settings_transfer
import terms_consent
import ui_theme
from audio_provenance_validator import ProvenanceStatus
from main import MeSAPrototypeApp


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))


def _relative_luminance(hex_color: str) -> float:
    def _chan(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_to_rgb(hex_color)
    return 0.2126 * _chan(r) + 0.7152 * _chan(g) + 0.0722 * _chan(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


class TestUiThemeCore(unittest.TestCase):
    def tearDown(self):
        ui_theme.apply_appearance_mode("light")

    def test_normalize_appearance_mode(self):
        self.assertEqual(ui_theme.normalize_appearance_mode("system"), "system")
        self.assertEqual(ui_theme.normalize_appearance_mode(" LIGHT "), "light")
        self.assertEqual(ui_theme.normalize_appearance_mode("Dark"), "dark")
        self.assertEqual(ui_theme.normalize_appearance_mode("invalid"), "system")
        self.assertEqual(ui_theme.normalize_appearance_mode(None), "system")
        self.assertEqual(ui_theme.normalize_appearance_mode(123, default="light"), "light")

    def test_resolve_color_light_and_dark(self):
        self.assertEqual(ui_theme.resolve_color(ui_theme.BG_WINDOW, mode="light"), "#f5f6f8")
        self.assertEqual(ui_theme.resolve_color(ui_theme.BG_WINDOW, mode="dark"), "#11161d")
        self.assertEqual(ui_theme.resolve_color("#123456", mode="dark"), "#123456")

    def test_apply_ttk_theme_skips_when_no_default_root(self):
        with patch.object(ui_theme.tk, "_default_root", None), \
             patch.object(ui_theme.ttk, "Style") as mock_style:
            ui_theme.apply_ttk_theme("dark")
            mock_style.assert_not_called()

    def test_clinical_tokens_light_compat_and_dark_wcag_contrast(self):
        # Exact light-mode compatibility for critical banners/buttons/badges
        self.assertEqual(ui_theme.resolve_color(ui_theme.ENV_PROD_BANNER_BG, "light"), "#c8e6c9")
        self.assertEqual(ui_theme.resolve_color(ui_theme.ENV_TEST_BANNER_BG, "light"), "#ffe082")
        self.assertEqual(ui_theme.resolve_color(ui_theme.ENV_PROD_BADGE_BG, "light"), "#e8f5e9")
        self.assertEqual(ui_theme.resolve_color(ui_theme.ENV_TEST_BADGE_BG, "light"), "#fff8e1")
        self.assertEqual(ui_theme.resolve_color(ui_theme.REC_BTN_UNAVAILABLE_BG, "light"), "#fff3e0")
        self.assertEqual(ui_theme.resolve_color(ui_theme.REC_BTN_UNAVAILABLE_TEXT, "light"), "#e65100")
        self.assertEqual(ui_theme.resolve_color(ui_theme.STATUS_MISMATCH, "light"), "#8e24aa")

        # Distinct PROD vs TEST in dark mode
        self.assertNotEqual(
            ui_theme.resolve_color(ui_theme.ENV_PROD_BANNER_BG, "dark"),
            ui_theme.resolve_color(ui_theme.ENV_TEST_BANNER_BG, "dark"),
        )
        # miniGUI active recording badge must not sink on dark PROD green
        self.assertNotEqual(
            ui_theme.resolve_color(ui_theme.MINIGUI_REC_BADGE_BG, "dark"),
            ui_theme.resolve_color(ui_theme.ENV_PROD_BADGE_BG, "dark"),
        )

        # WCAG AA (>= 4.5:1) contrast checks on critical dark-mode pairs
        dark_pairs = [
            ("header status text on dark PROD", ui_theme.TEXT_PRIMARY, ui_theme.ENV_PROD_BANNER_BG),
            ("header status text on dark TEST", ui_theme.TEXT_PRIMARY, ui_theme.ENV_TEST_BANNER_BG),
            ("PROD banner text on dark PROD", ui_theme.ENV_PROD_BANNER_TEXT, ui_theme.ENV_PROD_BANNER_BG),
            ("TEST banner text on dark TEST", ui_theme.ENV_TEST_BANNER_TEXT, ui_theme.ENV_TEST_BANNER_BG),
            ("miniGUI REC badge text on bg", ui_theme.MINIGUI_REC_BADGE_TEXT, ui_theme.MINIGUI_REC_BADGE_BG),
            ("credo text on dark input", ui_theme.CREDO_TEXT, ui_theme.BG_INPUT),
            ("credo acrostic on dark input", ui_theme.CREDO_ACROSTIC, ui_theme.BG_INPUT),
            ("terms quote_warn text on bg", ui_theme.MD_QUOTE_WARN_FG, ui_theme.MD_QUOTE_WARN_BG),
            ("SOAP unclear paren highlight", ui_theme.SOAP_UNCLEAR_PAREN_FG, ui_theme.SOAP_UNCLEAR_PAREN_BG),
            ("SOAP unclear keyword highlight", ui_theme.SOAP_UNCLEAR_KW_FG, ui_theme.SOAP_UNCLEAR_KW_BG),
            ("SOAP timestamp link on dark input", ui_theme.SOAP_TIMESTAMP_LINK, ui_theme.BG_INPUT),
            ("REC unavailable btn text on bg", ui_theme.REC_BTN_UNAVAILABLE_TEXT, ui_theme.REC_BTN_UNAVAILABLE_BG),
            ("Plan B primary btn dark", ui_theme.BTN_PRIMARY_TEXT, ui_theme.BTN_PRIMARY_BG),
            ("Plan B success btn dark", ui_theme.BTN_SUCCESS_TEXT, ui_theme.BTN_SUCCESS_BG),
            ("Plan B danger btn dark", ui_theme.BTN_DANGER_TEXT, ui_theme.BTN_DANGER_BG),
            ("Plan B warning btn dark", ui_theme.BTN_WARNING_TEXT, ui_theme.BTN_WARNING_BG),
            ("Plan B orange btn dark", ui_theme.BTN_ORANGE_TEXT, ui_theme.BTN_ORANGE_BG),
            ("Delete btn dark text on bg", ui_theme.BTN_DELETE_TEXT, ui_theme.REC_BTN_READY_BG),
        ]
        # Delete button dark text matches record button brightness (#fecaca)
        self.assertEqual(
            ui_theme.resolve_color(ui_theme.BTN_DELETE_TEXT, "dark"),
            ui_theme.resolve_color(ui_theme.REC_BTN_READY_TEXT, "dark"),
        )
        self.assertEqual(ui_theme.resolve_color(ui_theme.BTN_DELETE_TEXT, "light"), "#c62828")
        for label, fg_tok, bg_tok in dark_pairs:
            ratio = _contrast_ratio(
                ui_theme.resolve_color(fg_tok, "dark"),
                ui_theme.resolve_color(bg_tok, "dark"),
            )
            self.assertGreaterEqual(ratio, 4.5, f"Low dark contrast for {label}: {ratio:.2f}:1")

    def test_no_hardcoded_hex_colors_in_gui_modules(self):
        repo_root = Path(__file__).resolve().parent.parent
        gui_files = [
            "main.py",
            "profile_dialog_ctk.py",
            "dict_dialog_ctk.py",
            "mic_dialog_ctk.py",
            "prompt_dialog_ctk.py",
            "other_settings_dialog_ctk.py",
            "mini_gui_window_ctk.py",
            "terms_consent.py",
            "ctk_messagebox.py",
        ]
        hex_re = re.compile(r"#[0-9a-fA-F]{6}\b")
        for fn in gui_files:
            content = (repo_root / fn).read_text(encoding="utf-8")
            hits = hex_re.findall(content)
            self.assertEqual(hits, [], f"Hardcoded hex colors remain in {fn}: {hits[:5]}")


class TestAppearanceModePersistenceAndTransfer(unittest.TestCase):
    def setUp(self):
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        self.tmp_dir = tempfile.mkdtemp(prefix="test_dark_cfg_")
        os.environ["LOCALAPPDATA"] = self.tmp_dir
        self.cm = config_manager.ConfigManager()

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_default_appearance_mode_is_system_and_persists(self):
        prefs = self.cm.get_ui_preferences()
        self.assertEqual(prefs["appearance_mode"], "system")

        self.cm.save_ui_preferences(appearance_mode="dark")
        prefs2 = self.cm.get_ui_preferences()
        self.assertEqual(prefs2["appearance_mode"], "dark")

    def test_invalid_appearance_mode_falls_back_safely(self):
        settings_path = Path(self.cm.app_settings_path)
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps({"appearance_mode": "neon_purple", "minigui_layout": "vertical"}),
            encoding="utf-8",
        )
        prefs = self.cm.get_ui_preferences()
        self.assertEqual(prefs["appearance_mode"], "system")

    def test_settings_transfer_roundtrip_and_invalid_rejection(self):
        self.cm.save_ui_preferences(appearance_mode="dark")
        payload = settings_transfer.build_settings_backup(self.cm)
        self.assertEqual(payload["sections"]["general_settings"]["appearance_mode"], "dark")

        backup_path = Path(self.tmp_dir) / "backup.json"
        backup_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        parsed = settings_transfer.parse_and_validate_backup(str(backup_path))
        self.assertEqual(parsed.general_settings["appearance_mode"], "dark")

        # Apply into a fresh ConfigManager
        target_dir = tempfile.mkdtemp(prefix="test_dark_target_")
        try:
            os.environ["LOCALAPPDATA"] = target_dir
            target_cm = config_manager.ConfigManager()
            self.assertEqual(target_cm.get_ui_preferences()["appearance_mode"], "system")
            applied = settings_transfer.apply_settings_backup(
                target_cm,
                parsed,
                apply_prompt=False,
                apply_dictionary=False,
                apply_general_settings=True,
            )
            self.assertIn("general_settings", applied)
            self.assertEqual(target_cm.get_ui_preferences()["appearance_mode"], "dark")
        finally:
            os.environ["LOCALAPPDATA"] = self.tmp_dir
            shutil.rmtree(target_dir, ignore_errors=True)

        # Invalid appearance_mode in backup must be rejected
        bad_payload = json.loads(json.dumps(payload))
        bad_payload["sections"]["general_settings"]["appearance_mode"] = "midnight"
        bad_path = Path(self.tmp_dir) / "bad_backup.json"
        bad_path.write_text(json.dumps(bad_payload, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(settings_transfer.SettingsTransferError):
            settings_transfer.parse_and_validate_backup(str(bad_path))


class TestMiniGuiAndTermsDarkMode(unittest.TestCase):
    def tearDown(self):
        ui_theme.apply_appearance_mode("light")

    def test_minigui_dark_palette_and_recording_badge_anti_sink(self):
        prod_dark = mini_gui_window_ctk.get_env_palette("PRODUCTION", mode="dark")
        test_dark = mini_gui_window_ctk.get_env_palette("TEST", mode="dark")
        self.assertEqual(prod_dark.bg, ui_theme.resolve_color(ui_theme.ENV_PROD_BADGE_BG, "dark"))
        self.assertEqual(test_dark.bg, ui_theme.resolve_color(ui_theme.ENV_TEST_BADGE_BG, "dark"))
        self.assertEqual(
            mini_gui_window_ctk.get_volume_bar_color("clipping", is_recording=True, mode="dark"),
            ui_theme.resolve_color(ui_theme.VOL_CLIPPING, "dark"),
        )

        # Verify _apply_state_to_widgets switches to dark-red recording badge in dark mode
        ui_theme.apply_appearance_mode("dark")
        win = mini_gui_window_ctk.MiniGuiWindow.__new__(mini_gui_window_ctk.MiniGuiWindow)
        win._closed = False
        win.winfo_exists = MagicMock(return_value=True)
        win._environment = "PRODUCTION"
        win._prod_count = 1
        win._test_count = 0
        win._is_recording = True
        win._elapsed_text = "00:12"
        win._volume_level = 0.4
        win._warning_state = "normal"
        win._can_start = False
        win._layout = "vertical"
        win._env_badge = MagicMock()
        win._lbl_env = MagicMock()
        win._lbl_counts = MagicMock()
        win._lbl_timer = MagicMock()
        win._volume_bar = MagicMock()
        win._btn_start = MagicMock()
        win._btn_stop = MagicMock()

        win._apply_state_to_widgets()
        win._env_badge.configure.assert_called_with(
            fg_color=ui_theme.resolve_color(ui_theme.MINIGUI_REC_BADGE_BG, "dark"),
            border_color=ui_theme.resolve_color(ui_theme.MINIGUI_REC_BADGE_BORDER, "dark"),
        )
        win._lbl_env.configure.assert_called_with(
            text="● REC 本番",
            text_color=ui_theme.resolve_color(ui_theme.MINIGUI_REC_BADGE_TEXT, "dark"),
        )

    def test_terms_markdown_tags_resolve_dark_quote_warn(self):
        ui_theme.apply_appearance_mode("dark")
        root = ctk.CTk()
        root.withdraw()
        try:
            tb = ctk.CTkTextbox(root)
            terms_consent.render_markdown_to_textbox(tb, "> [!WARNING]\n> テスト警告\n")
            inner = tb._textbox
            self.assertEqual(
                inner.tag_cget("quote_warn", "background"),
                ui_theme.resolve_color(ui_theme.MD_QUOTE_WARN_BG, "dark"),
            )
            self.assertEqual(
                inner.tag_cget("quote_warn", "foreground"),
                ui_theme.resolve_color(ui_theme.MD_QUOTE_WARN_FG, "dark"),
            )
        finally:
            root.destroy()


class TestMainWindowLiveThemeSwitch(unittest.TestCase):
    def setUp(self):
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        self.tmp_dir = tempfile.mkdtemp(prefix="test_dark_main_")
        os.environ["LOCALAPPDATA"] = self.tmp_dir
        self.records_dir = os.path.join(self.tmp_dir, "records")
        os.makedirs(self.records_dir, exist_ok=True)
        ui_theme.apply_appearance_mode("light")

    def tearDown(self):
        ui_theme.apply_appearance_mode("light")
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_live_switch_dark_and_back_to_light_updates_all_dynamic_widgets(self):
        app = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=False)
        app.withdraw()
        try:
            # In test automation mode with unspecified appearance_mode, starts in light
            self.assertEqual(app._current_appearance_mode, "light")
            self.assertEqual(ui_theme.get_effective_mode(), "light")

            # Seed an active PROD profile so header banner colors are testable
            app.update_header(
                {
                    "id": "p_prod_dark",
                    "name": "本番ZDR",
                    "environment": "PRODUCTION",
                    "provider": "amivoice_bedrock",
                    "model": "jp.anthropic.claude-sonnet-4-6",
                    "region": "ap-northeast-1",
                    "auth_type": "dual_api_key",
                    "is_active": True,
                    "api_verification_status": "verified",
                }
            )
            self.assertEqual(app.header_frame.cget("fg_color"), "#c8e6c9")
            self.assertEqual(app.lbl_status_text.cget("text_color"), "#212121")

            # Open miniGUI too to confirm live theme refresh on miniGUI
            app._enter_mini_gui()
            self.assertIsNotNone(app.mini_gui)

            # Switch live to dark
            app.apply_ui_appearance_mode("dark")
            app.update_idletasks()
            self.assertEqual(app._current_appearance_mode, "dark")
            self.assertEqual(ui_theme.get_effective_mode(), "dark")

            # Force PROD header update in dark mode
            app.update_header(
                {
                    "id": "p_prod_dark",
                    "name": "本番ZDR",
                    "environment": "PRODUCTION",
                    "provider": "amivoice_bedrock",
                    "model": "jp.anthropic.claude-sonnet-4-6",
                    "region": "ap-northeast-1",
                    "auth_type": "dual_api_key",
                    "is_active": True,
                    "api_verification_status": "verified",
                }
            )
            self.assertEqual(
                app.header_frame.cget("fg_color"),
                ui_theme.resolve_color(ui_theme.ENV_PROD_BANNER_BG, "dark"),
            )
            self.assertEqual(
                app.lbl_status_text.cget("text_color"),
                ui_theme.resolve_color(ui_theme.TEXT_PRIMARY, "dark"),
            )
            self.assertEqual(
                app.status_canvas.cget("bg"),
                ui_theme.resolve_color(ui_theme.ENV_PROD_BANNER_BG, "dark"),
            )
            self.assertEqual(
                app.main_mic_canvas.cget("bg"),
                ui_theme.resolve_color(ui_theme.BG_WINDOW, "dark"),
            )
            self.assertEqual(
                app.listbox.cget("bg"),
                ui_theme.resolve_color(ui_theme.BG_INPUT, "dark"),
            )
            self.assertEqual(
                app.text_result._textbox.tag_cget("initial_credo", "foreground"),
                ui_theme.resolve_color(ui_theme.CREDO_TEXT, "dark"),
            )
            self.assertEqual(
                app.text_result._textbox.tag_cget("unclear_paren", "background"),
                ui_theme.resolve_color(ui_theme.SOAP_UNCLEAR_PAREN_BG, "dark"),
            )
            _, prod_dark_fg = app._format_record_item(
                "20261221_100000-20261221_100100_PROD_12345678.wav",
                "PROD",
                60.0,
                prov_status=ProvenanceStatus.VERIFIED_PROD,
            )
            self.assertEqual(prod_dark_fg, ui_theme.resolve_color(ui_theme.LIST_PROD_VERIFIED, "dark"))

            # Switch back to light and verify restoration
            app.apply_ui_appearance_mode("light")
            app.update_idletasks()
            self.assertEqual(ui_theme.get_effective_mode(), "light")
            self.assertEqual(app.listbox.cget("bg"), "#ffffff")
            self.assertEqual(app.main_mic_canvas.cget("bg"), "#f5f6f8")
        finally:
            if app.mini_gui is not None:
                try:
                    app.mini_gui.close()
                except Exception:
                    pass
                app.mini_gui = None
            try:
                app.destroy()
            except Exception:
                pass

    def test_startup_honors_explicit_dark_mode_in_app_settings(self):
        cm = config_manager.ConfigManager()
        cm.save_ui_preferences(appearance_mode="dark")

        app = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=False)
        app.withdraw()
        try:
            self.assertEqual(app._current_appearance_mode, "dark")
            self.assertEqual(ui_theme.get_effective_mode(), "dark")
        finally:
            try:
                app.destroy()
            except Exception:
                pass

    def test_dark_to_system_syncs_immediately_without_stale_dark_widgets(self):
        from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import (
            AppearanceModeTracker,
        )

        app = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=False)
        app.withdraw()
        try:
            # First switch to dark mode
            app.apply_ui_appearance_mode("dark")
            self.assertEqual(ui_theme.get_effective_mode(), "dark")
            self.assertEqual(app.listbox.cget("bg"), ui_theme.resolve_color(ui_theme.BG_INPUT, "dark"))
            self.assertEqual(app.main_mic_canvas.cget("bg"), ui_theme.resolve_color(ui_theme.BG_WINDOW, "dark"))

            # Simulate Windows OS being in Light mode (0) and switch Dark -> System
            with patch.object(AppearanceModeTracker, "detect_appearance_mode", return_value=0):
                app.apply_ui_appearance_mode("system")

            # Must synchronously resolve to Light (no leftover dark tk/resolve_color widgets)
            self.assertEqual(app._current_appearance_mode, "system")
            self.assertEqual(ui_theme.get_effective_mode(), "light")
            self.assertEqual(app.listbox.cget("bg"), "#ffffff")
            self.assertEqual(app.main_mic_canvas.cget("bg"), "#f5f6f8")
            self.assertEqual(app.text_result._textbox.tag_cget("initial_credo", "foreground"), "#546e7a")
            self.assertEqual(app.status_label.cget("text_color"), "#374151")

            # Simulate live OS switch Light -> Dark callback while app is open in system mode
            with patch.object(ui_theme, "get_effective_mode", return_value="dark"):
                app._set_appearance_mode("Dark")
            self.assertEqual(app.listbox.cget("bg"), ui_theme.resolve_color(ui_theme.BG_INPUT, "dark"))
            self.assertEqual(app.main_mic_canvas.cget("bg"), ui_theme.resolve_color(ui_theme.BG_WINDOW, "dark"))
        finally:
            try:
                app.destroy()
            except Exception:
                pass

    def test_sending_ui_state_grayout_and_restore_and_appearance_guards(self):
        app = MeSAPrototypeApp(records_dir=self.records_dir, require_terms_consent=False)
        app.withdraw()
        try:
            app.apply_ui_appearance_mode("dark")
            app.current_env = "TEST"

            # Enter sending state: all locked buttons must use unified muted disabled style
            app._set_sending_ui_state(True)
            locked_buttons = [
                app.btn_start_record,
                app.btn_play_selected,
                app.btn_delete_selected,
                app.btn_test_send_keep,
                app.btn_send_external,
                app.btn_copy,
                app.btn_open_minigui,
                *app.settings_buttons,
            ]
            for btn in locked_buttons:
                self.assertEqual(btn.cget("state"), "disabled")
                self.assertEqual(btn.cget("fg_color"), ui_theme.BTN_DISABLED_BG)
                self.assertEqual(btn.cget("border_color"), ui_theme.BTN_DISABLED_BORDER)
                self.assertEqual(btn.cget("text_color"), ui_theme.BTN_DISABLED_TEXT)
                self.assertEqual(btn.cget("border_width"), ui_theme.BTN_DISABLED_BORDER_WIDTH)

            # Cancel button remains the only active accented button
            self.assertEqual(app.btn_cancel_send.cget("state"), "normal")
            self.assertEqual(app.btn_cancel_send.cget("fg_color"), ui_theme.BTN_DANGER_BG)
            self.assertEqual(app.btn_cancel_send.cget("border_color"), ui_theme.BTN_DANGER_BORDER)

            # Cancel clicked -> also grays out cleanly
            app._on_cancel_send_clicked()
            self.assertEqual(app.btn_cancel_send.cget("state"), "disabled")
            self.assertEqual(app.btn_cancel_send.cget("fg_color"), ui_theme.BTN_DISABLED_BG)
            self.assertEqual(app.btn_cancel_send.cget("border_width"), 1)

            # Exit sending state: colors and border widths are restored
            app._set_sending_ui_state(False)
            self.assertEqual(app.btn_send_selected.cget("state"), "normal")
            self.assertEqual(app.btn_send_selected.cget("fg_color"), ui_theme.BTN_PRIMARY_BG)
            self.assertEqual(app.btn_send_selected.cget("border_width"), 2)
            self.assertEqual(app.btn_copy.cget("state"), "normal")
            self.assertEqual(app.btn_copy.cget("fg_color"), ui_theme.BTN_SUCCESS_BG)
            self.assertEqual(app.btn_copy.cget("border_width"), 2)
            self.assertEqual(app.btn_delete_selected.cget("state"), "normal")
            self.assertEqual(app.btn_delete_selected.cget("text_color"), ui_theme.BTN_DELETE_TEXT)
            self.assertEqual(app.btn_start_record.cget("state"), "normal")
            self.assertIsInstance(app.btn_start_record.cget("fg_color"), str)
            self.assertEqual(app.btn_start_record.cget("border_width"), 2)
            self.assertEqual(app.btn_test_send_keep.cget("fg_color"), ui_theme.TINT_ORANGE_BG)
            self.assertEqual(app.btn_send_external.cget("fg_color"), ui_theme.TINT_TEAL_BG)
            self.assertEqual(app.btn_open_minigui.cget("fg_color"), ui_theme.BG_SURFACE_SUBTLE)
            for btn in app.settings_buttons:
                self.assertEqual(btn.cget("state"), "normal")
                self.assertEqual(btn.cget("border_width"), 2)

            # Guard: _set_appearance_mode skips refresh when winfo_exists() returns False
            with patch.object(app, "winfo_exists", return_value=False), \
                 patch.object(app, "_refresh_theme_widgets") as mock_refresh:
                app._set_appearance_mode("Light")
                mock_refresh.assert_not_called()

            # Standalone MiniGuiWindow._set_appearance_mode self-refreshes when open and skips when closed
            mg = mini_gui_window_ctk.MiniGuiWindow.__new__(mini_gui_window_ctk.MiniGuiWindow)
            mg._closed = False
            mg.winfo_exists = MagicMock(return_value=True)
            mg.refresh_theme = MagicMock()
            with patch.object(ctk.CTkToplevel, "_set_appearance_mode"):
                mg._set_appearance_mode("Dark")
            mg.refresh_theme.assert_called_once()

            mg._closed = True
            mg.refresh_theme.reset_mock()
            with patch.object(ctk.CTkToplevel, "_set_appearance_mode"):
                mg._set_appearance_mode("Light")
            mg.refresh_theme.assert_not_called()
        finally:
            try:
                app.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
