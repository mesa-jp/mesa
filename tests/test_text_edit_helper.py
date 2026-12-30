"""Step 2A 単体テスト: text_edit_helper.py（日本語 IME ON 時ショートカット・右クリック・伏字保護・Undo）。"""

from __future__ import annotations

import os
import types
import unittest

import customtkinter as ctk

from text_edit_helper import (
    VK_A,
    VK_C,
    VK_V,
    VK_X,
    VK_Y,
    VK_Z,
    TextEditingController,
    is_masked_secret_widget,
    setup_text_editing,
)


def _fake_key_event(*, keycode: int, keysym: str = "??", state: int = 0x0004):
    """Windows 日本語 IME ON 相当（keysym='??'、Control 押下、物理 keycode 指定）の疑似イベント。"""
    return types.SimpleNamespace(keycode=keycode, keysym=keysym, state=state)


class TestTextEditHelper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["MESA_TEST_MODE"] = "1"
        ctk.set_appearance_mode("light")
        cls.root = ctk.CTk()
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    def _set_clip(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _get_clip(self) -> str:
        return self.root.clipboard_get()

    def test_textbox_ime_on_copy_cut_paste_select_all_and_undo_redo(self):
        tb = ctk.CTkTextbox(self.root, wrap="word")
        tb.pack()
        self.addCleanup(tb.destroy)

        modified_calls: list[int] = []
        ctrl = setup_text_editing(
            tb,
            enable_undo=True,
            on_text_modified=lambda: modified_calls.append(1),
        )
        self.assertIsInstance(ctrl, TextEditingController)
        # 冪等性チェック（2 回呼んでも同一コントローラを返す）
        self.assertIs(setup_text_editing(tb, enable_undo=True), ctrl)

        tb.insert("1.0", "S) 昨夜から発熱あり\nO) 38.2℃")
        tb._textbox.edit_reset()

        # 日本語 IME ON 想定（keysym='??'）での Ctrl+A → 全選択（末尾の Tk 暗黙改行を含めない）
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_A, keysym="??", state=0x0004))
        self.assertEqual(res, "break")
        self.assertEqual(tb._textbox.get("sel.first", "sel.last"), "S) 昨夜から発熱あり\nO) 38.2℃")

        # 日本語 IME ON 想定での Ctrl+C → クリップボードへコピー
        self._set_clip("old")
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_C, keysym="??", state=0x0004))
        self.assertEqual(res, "break")
        self.assertEqual(self._get_clip(), "S) 昨夜から発熱あり\nO) 38.2℃")

        # 1 行目のみ選択して Ctrl+X（切り取り）
        tb._textbox.tag_remove("sel", "1.0", "end")
        tb._textbox.tag_add("sel", "1.0", "1.end")
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_X, keysym="??", state=0x0004))
        self.assertEqual(res, "break")
        self.assertEqual(self._get_clip(), "S) 昨夜から発熱あり")
        self.assertEqual(tb.get("1.0", "end-1c"), "\nO) 38.2℃")
        self.assertGreaterEqual(len(modified_calls), 1)

        # Ctrl+Z（元に戻す）で切り取り前へ戻る
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_Z, keysym="??", state=0x0004))
        self.assertEqual(res, "break")
        self.assertEqual(tb.get("1.0", "end-1c"), "S) 昨夜から発熱あり\nO) 38.2℃")

        # Ctrl+Y（やり直し）で再び切り取り状態へ
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_Y, keysym="??", state=0x0004))
        self.assertEqual(res, "break")
        self.assertEqual(tb.get("1.0", "end-1c"), "\nO) 38.2℃")

        # Ctrl+V（貼り付け・CRLF 正規化）
        self._set_clip("S) 追記\r\nテスト")
        tb._textbox.mark_set("insert", "1.0")
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_V, keysym="??", state=0x0004))
        self.assertEqual(res, "break")
        self.assertEqual(tb.get("1.0", "end-1c"), "S) 追記\nテスト\nO) 38.2℃")

    def test_copy_transform_hook_strips_prefix_on_ctrl_c(self):
        tb = ctk.CTkTextbox(self.root)
        tb.pack()
        self.addCleanup(tb.destroy)

        ctrl = setup_text_editing(
            tb,
            enable_undo=True,
            copy_transform=lambda s: s.replace("[01:23] | ", ""),
        )
        tb.insert("1.0", "[01:23] | 咳嗽が3日前から持続")
        ctrl.select_all()
        self.assertTrue(ctrl.copy())
        self.assertEqual(self._get_clip(), "咳嗽が3日前から持続")

    def test_alt_ctrl_combination_is_not_hijacked_and_numlock_still_works(self):
        """Ctrl+Alt+C は横取りせず None を返し、Windows の NumLock ON (0x0008) では Ctrl+C が正常動作すること。"""
        tb = ctk.CTkTextbox(self.root)
        tb.pack()
        self.addCleanup(tb.destroy)
        ctrl = setup_text_editing(tb, enable_undo=True)
        tb.insert("1.0", "NumLockテスト")
        ctrl.select_all()
        # Alt (0x20000) 併用は横取りしない
        self.assertIsNone(ctrl._on_key_press(_fake_key_event(keycode=VK_C, keysym="c", state=0x0004 | 0x20000)))
        # Windows では 0x0008 は NumLock ビットのため、Ctrl+C が正常に発火すること
        self._set_clip("old")
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_C, keysym="??", state=0x0004 | 0x0008))
        self.assertEqual(res, "break")
        self.assertEqual(self._get_clip(), "NumLockテスト")

    def test_masked_api_key_entry_blocks_copy_and_cut_but_allows_single_line_paste(self):
        entry = ctk.CTkEntry(self.root, show="*", placeholder_text="APIキーを入力")
        entry.pack()
        self.addCleanup(entry.destroy)

        modified_calls: list[int] = []
        ctrl = setup_text_editing(
            entry,
            allow_copy=False,
            on_text_modified=lambda: modified_calls.append(1),
        )
        # プレースホルダー表示中でも伏字入力欄として判定され、コピー不可
        self.assertTrue(is_masked_secret_widget(entry, entry._entry, allow_copy=True))
        self.assertTrue(is_masked_secret_widget(entry, entry._entry, allow_copy=False))

        # 改行入り API キーを貼り付けてもプレースホルダーが解除され改行除去された 1 行で入る
        self._set_clip("secret-token-value\r\n")
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_V, keysym="??", state=0x0004))
        self.assertEqual(res, "break")
        self.assertEqual(entry.get(), "secret-token-value")
        self.assertEqual(len(modified_calls), 1)

        # 全選択後に Ctrl+C / Ctrl+X を押してもクリップボードへ漏洩せず内容も消えない
        self._set_clip("sentinel-clipboard")
        ctrl.select_all()
        self.assertEqual(ctrl._on_key_press(_fake_key_event(keycode=VK_C, keysym="??", state=0x0004)), "break")
        self.assertEqual(self._get_clip(), "sentinel-clipboard")
        self.assertEqual(ctrl._on_key_press(_fake_key_event(keycode=VK_X, keysym="??", state=0x0004)), "break")
        self.assertEqual(self._get_clip(), "sentinel-clipboard")
        self.assertEqual(entry.get(), "secret-token-value")

        # 右クリックメニュー上もコピー・切り取りが disabled であること
        menu = ctrl._build_context_menu()
        self.assertEqual(menu.entrycget("コピー (Ctrl+C)", "state"), "disabled")
        self.assertEqual(menu.entrycget("切り取り (Ctrl+X)", "state"), "disabled")
        self.assertEqual(menu.entrycget("貼り付け (Ctrl+V)", "state"), "normal")

    def test_toggleable_masked_entry_follows_show_option_dynamically(self):
        """プロジェクトID欄のように show='*' と show='' を切り替える欄で動的に追従すること。"""
        entry = ctk.CTkEntry(self.root, show="*")
        entry.pack()
        self.addCleanup(entry.destroy)
        ctrl = setup_text_editing(entry)  # allow_copy=True（動的 show 判定）

        entry.insert(0, "my-gcp-project")
        ctrl.select_all()
        self._set_clip("before")
        # 伏字中はコピー抑止
        self.assertFalse(ctrl.copy())
        self.assertEqual(self._get_clip(), "before")

        # 「表示」切替（show=""）でコピー許可
        entry.configure(show="")
        ctrl.select_all()
        self.assertTrue(ctrl.copy())
        self.assertEqual(self._get_clip(), "my-gcp-project")

    def test_context_menu_items_for_editable_textbox(self):
        tb = ctk.CTkTextbox(self.root)
        tb.pack()
        self.addCleanup(tb.destroy)
        ctrl = setup_text_editing(tb, enable_undo=True)
        tb.insert("1.0", "テスト文")
        tb._textbox.tag_add("sel", "1.0", "1.3")
        self._set_clip("clip")

        menu = ctrl._build_context_menu()
        self.assertEqual(menu.entrycget("元に戻す (Ctrl+Z)", "state"), "normal")
        self.assertEqual(menu.entrycget("やり直し (Ctrl+Y)", "state"), "normal")
        self.assertEqual(menu.entrycget("切り取り (Ctrl+X)", "state"), "normal")
        self.assertEqual(menu.entrycget("コピー (Ctrl+C)", "state"), "normal")
        self.assertEqual(menu.entrycget("貼り付け (Ctrl+V)", "state"), "normal")
        self.assertEqual(menu.entrycget("すべて選択 (Ctrl+A)", "state"), "normal")

        # 無効化時は切り取り・貼り付け・Undo/Redo が disabled になること
        tb.configure(state="disabled")
        menu_dis = ctrl._build_context_menu()
        self.assertEqual(menu_dis.entrycget("切り取り (Ctrl+X)", "state"), "disabled")
        self.assertEqual(menu_dis.entrycget("貼り付け (Ctrl+V)", "state"), "disabled")
        self.assertEqual(menu_dis.entrycget("元に戻す (Ctrl+Z)", "state"), "disabled")


if __name__ == "__main__":
    unittest.main()
