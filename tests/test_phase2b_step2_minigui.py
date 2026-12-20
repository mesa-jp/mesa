"""Unit tests for Phase 2B Step 2 miniGUI window."""

from __future__ import annotations

import unittest

from unittest.mock import patch

import customtkinter as ctk

import mini_gui_window_ctk as minigui


class TestMiniGuiHelpers(unittest.TestCase):
    def test_env_palette_and_counts_formatting(self) -> None:
        prod = minigui.get_env_palette("PRODUCTION")
        self.assertEqual(prod.label, "本番")
        test_p = minigui.get_env_palette("TEST")
        self.assertEqual(test_p.label, "テスト")
        unset = minigui.get_env_palette("UNCONFIGURED")
        self.assertEqual(unset.label, "未設定")

        self.assertEqual(
            minigui.format_counts_text(3, 5, compact=False),
            "本番 3件 / テスト 5件",
        )
        self.assertEqual(
            minigui.format_counts_text(3, 5, compact=True),
            "本3/テ5",
        )
        self.assertEqual(
            minigui.format_counts_text(-1, -2, compact=False),
            "本番 0件 / テスト 0件",
        )

    def test_clamp_window_position_keeps_window_on_screen(self) -> None:
        self.assertEqual(
            minigui.clamp_window_position(-100, -50, 300, 140, 1920, 1080),
            (8, 8),
        )
        self.assertEqual(
            minigui.clamp_window_position(2500, 1500, 300, 140, 1920, 1080),
            (1612, 932),
        )
        self.assertEqual(
            minigui.clamp_window_position(500, 300, 300, 140, 1920, 1080),
            (500, 300),
        )

    def test_volume_bar_color_states(self) -> None:
        self.assertEqual(
            minigui.get_volume_bar_color("clipping", is_recording=True),
            "#d32f2f",
        )
        self.assertEqual(
            minigui.get_volume_bar_color("silent", is_recording=True),
            "#f59e0b",
        )
        self.assertEqual(
            minigui.get_volume_bar_color("normal", is_recording=True),
            "#2e7d32",
        )


class TestMiniGuiWindowWidget(unittest.TestCase):
    def setUp(self) -> None:
        self.root = ctk.CTk()
        self.root.withdraw()
        self.events: list[str] = []
        self.positions: list[tuple[int, int]] = []

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass

    def test_vertical_horizontal_switch_state_updates_and_close_restores(self) -> None:
        with (
            patch.object(minigui.MiniGuiWindow, "attributes") as mock_attrs,
            patch.object(minigui.MiniGuiWindow, "lift"),
        ):
            win = minigui.MiniGuiWindow(
                self.root,
                on_start_record=lambda: self.events.append("start"),
                on_stop_record=lambda: self.events.append("stop"),
                on_restore=lambda: self.events.append("restore"),
                on_position_change=lambda x, y: self.positions.append((x, y)),
                layout="vertical",
                topmost=True,
                initial_pos={"x": 100, "y": 100},
            )
            win.withdraw()

            self.assertEqual(win.layout_mode, "vertical")
            self.assertTrue(win.is_topmost)
            mock_attrs.assert_any_call("-topmost", True)

            win.update_state(
                environment="PRODUCTION",
                prod_count=3,
                test_count=5,
                is_recording=True,
                elapsed_text="02:15",
                volume_level=0.65,
                warning_state="normal",
            )
            self.assertIn("本番", win._lbl_env.cget("text"))
            self.assertIn("REC", win._lbl_env.cget("text"))
            self.assertEqual(win._lbl_counts.cget("text"), "本番 3件 / テスト 5件")
            self.assertEqual(win._lbl_timer.cget("text"), "02:15")
            self.assertEqual(win._btn_start.cget("state"), "disabled")
            self.assertEqual(win._btn_stop.cget("state"), "normal")

            # Live switch to horizontal layout preserves state
            win.set_layout("horizontal")
            self.assertEqual(win.layout_mode, "horizontal")
            self.assertEqual(win._lbl_counts.cget("text"), "本3/テ5")
            self.assertEqual(win._lbl_timer.cget("text"), "02:15")
            self.assertEqual(win._btn_stop.cget("state"), "normal")

            # Stopping recording does NOT trigger restore automatically
            win._handle_stop_click()
            self.assertEqual(self.events, ["stop"])

            # Topmost toggle works
            win.set_topmost(False)
            self.assertFalse(win.is_topmost)
            mock_attrs.assert_any_call("-topmost", False)

            # Clicking close (X) triggers restore callback, not app quit
            win._handle_restore_click()
            self.assertEqual(self.events, ["stop", "restore"])
            self.assertTrue(len(self.positions) >= 1)

            win.close()


if __name__ == "__main__":
    unittest.main()
