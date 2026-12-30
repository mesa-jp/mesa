"""Step 2D: 左揃えタイムスタンプ表示・クリック再生・患者取り違え防止・全コピー経路除去テスト。

検証対象:
1. 左揃えハンギングインデント（`tabs`/`lmargin2` 動的計測）・`ts_link` / `ts_sep` / `ts_line` タグ付与、
   見出し行保護、未登録時刻のリンク抑止、要確認ハイライト共存、ライト／ダーク切替追従、60分超対応
2. 単クリック（移動量 4px 以内かつ未選択）のみ 1.5 秒手前再生（0 秒下限クランプ）、
   ドラッグ（> 4px）や選択範囲あり時は再生抑止、カーソル切替（`hand2` / `xterm`）、編集時の安全解除
3. 患者取り違え防止: 一覧で別録音（未送信録音）を選択した状態でタイムスタンプを押しても
   必ず表示中 SOAP の元録音を再生し、一覧選択も該当録音へ戻すこと。ファイル不在時は再生せず案内すること
4. 全コピー経路（「クリップボードへコピー」ボタン・`Ctrl+C`・右クリック相当 `copy()`）での
   タイムスタンプ自動除去（本文中の医療時刻は保護、画面およびキャッシュ上のタイムスタンプは保持）と、
   `Ctrl+X`（画面内行移動向け）でのタイムスタンプ保持
"""

from __future__ import annotations

import os
from pathlib import Path
import struct
import tempfile
import types
import unittest
from unittest.mock import patch

import app_paths
from audio_provenance_validator import RecordingStatus
from audio_retention_policy import AudioRetentionMode
from encrypted_audio_container import EncryptedAudioWriter
import main
from main import MeSAPrototypeApp
from recording_key_store import ENV_PROD, InMemoryDekStore
from text_edit_helper import VK_C, VK_X
import ui_theme


def _make_pcm(seconds: float = 1.0, sample_rate: int = 16000) -> bytes:
    n = int(round(seconds * sample_rate))
    buf = bytearray(n * 2)
    for i in range(n):
        struct.pack_into("<h", buf, i * 2, ((i * 53) % 20000) - 10000)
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


def _fake_key_event(*, keycode: int, keysym: str = "??", state: int = 0x0004):
    return types.SimpleNamespace(keycode=keycode, keysym=keysym, state=state)


class TestStep2DTimestampUiAndClipboard(unittest.TestCase):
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
        ui_theme.apply_appearance_mode("light")
        self._p_top.stop()
        self._p_ctk.stop()
        app_paths._OVERRIDE_APP_DATA_ROOT = self._orig_override
        try:
            self.tmp_root.cleanup()
        except Exception:
            pass

    def _start_app(self) -> MeSAPrototypeApp:
        app = MeSAPrototypeApp(
            records_dir=str(self.records_dir),
            require_terms_consent=False,
            dek_store=self.dek_store,
            retention_mode=AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT,
        )
        app.withdraw()
        self.app = app
        return app

    @staticmethod
    def _ok_result(text: str, ts_map: dict[str, float]) -> dict:
        return {
            "success": True,
            "text": text,
            "finish_reason": "STOP",
            "endpoint": "mock://amivoice-bedrock",
            "is_mock": True,
            "timestamp_map": ts_map,
            "has_timestamps": bool(ts_map),
        }

    def test_hanging_indent_tags_unclear_coexistence_and_theme_sync(self) -> None:
        p1 = str(self.records_dir / "20261230_150000-20261230_150015_PROD_1111aaaa.mesaenc")
        _create_mesaenc(p1, ENV_PROD, self.dek_store)
        app = self._start_app()

        soap_text = (
            "S)\n"
            "[00:05]\t咳と痰が3日前から持続（不明瞭部分あり要確認）\n"
            "[99:99]\t未登録タイムスタンプの行\n"
            "O)\n"
            "[105:09]\t60分超の長時間診察の所見（10:30 に検温 37.8℃）"
        )
        ts_map = {"[00:05]": 5.0, "[105:09]": 6309.0}
        app._on_transmission_finished(
            result=self._ok_result(soap_text, ts_map),
            snapshot_target_path=p1,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )

        tb = app.text_result._textbox
        # 0. 日本語長文がタブ直下で改行されないよう wrap="char" であること
        self.assertEqual(str(tb.cget("wrap")), "char")

        # 0.5 対象録音ラベルが【SOAP プレビュー・編集】と同一行 (row=0, col=1) に短縮表示され、長文は末尾…省略されること
        self.assertEqual(int(app.lbl_soap_target.grid_info()["row"]), 0)
        self.assertEqual(int(app.lbl_soap_target.grid_info()["column"]), 1)
        self.assertEqual(int(app.lbl_unclear_badge.grid_info()["row"]), 0)
        self.assertEqual(int(app.lbl_unclear_badge.grid_info()["column"]), 2)
        self.assertEqual(app.lbl_soap_target.cget("text"), "対象: 12/30 15:00 (1111aaaa)")
        app._update_soap_target_label("外部: very_long_consultation_recording_filename_20261230.wav")
        truncated = app.lbl_soap_target.cget("text")
        self.assertTrue(truncated.startswith("対象: 外部: "))
        self.assertTrue(truncated.endswith("…"))
        self.assertLessEqual(len(truncated), 30)

        # 1. ハンギングインデント (tabs & lmargin2) と 1px 縦罫線オーバーレイが 60 分超幅で配置されている
        lmargin2 = int(tb.tag_cget("ts_line", "lmargin2"))
        tabs_val = tb.tag_cget("ts_line", "tabs")
        self.assertGreaterEqual(lmargin2, 56)
        self.assertTrue(str(lmargin2) in str(tabs_val))
        self.assertEqual(app._ts_margin_rule.winfo_manager(), "place")
        rule_x_long = int(float(app._ts_margin_rule.place_info()["x"]))
        self.assertGreater(rule_x_long, 0)
        self.assertLess(rule_x_long, lmargin2 + 10)

        # 60 分未満のみの SOAP では縦罫線 X 座標とインデントが標準幅へ詰まること
        indent_std, rule_x_std = app._compute_timestamp_layout(tb, max_ts_chars=7)
        indent_long, rule_x_long_calc = app._compute_timestamp_layout(tb, max_ts_chars=8)
        self.assertGreater(rule_x_long_calc, rule_x_std)
        self.assertGreater(indent_long, indent_std)

        # 2. タイムスタンプ付き SOAP では、見出し行 S) / O) にも ts_body_indent (lmargin1=lmargin2=indent_px) が付き文頭が揃う
        self.assertNotIn("ts_line", tb.tag_names("1.0"))
        self.assertIn("ts_body_indent", tb.tag_names("1.0"))
        self.assertNotIn("ts_line", tb.tag_names("4.0"))
        self.assertIn("ts_body_indent", tb.tag_names("4.0"))
        self.assertEqual(int(tb.tag_cget("ts_body_indent", "lmargin1")), lmargin2)
        self.assertEqual(int(tb.tag_cget("ts_body_indent", "lmargin2")), lmargin2)

        # 3. 有効な [00:05]・[105:09] のみ ts_link、未登録 [99:99] は ts_link なし
        #    ベース ts_body_indent が全文に敷かれ、接頭辞のみ上位タグ ts_line で上書きされること
        self.assertIn("ts_link", tb.tag_names("2.0"))
        self.assertIn("ts_line", tb.tag_names("2.0"))
        self.assertIn("ts_body_indent", tb.tag_names("2.8"))
        self.assertNotIn("ts_line", tb.tag_names("2.8"))
        self.assertNotIn("ts_link", tb.tag_names("3.0"))
        self.assertIn("ts_line", tb.tag_names("3.0"))
        self.assertIn("ts_link", tb.tag_names("5.0"))

        # 3.5 本文途中での改行（タグ再計算なし）でも 0ms で ts_body_indent が引き継がれ ts_line は付かないこと
        tb.insert("2.10", "\n")
        self.assertIn("ts_body_indent", tb.tag_names("3.0"))
        self.assertNotIn("ts_line", tb.tag_names("3.0"))
        tb.delete("2.10", "2.11")
        app._apply_soap_highlights()

        # 4. 要確認ハイライトと共存していること
        self.assertTrue(bool(tb.tag_ranges("unclear_paren")))
        self.assertIn("1 件", app.lbl_unclear_badge.cget("text"))

        # 5. ダーク／ライト切替で ts_link・1px 縦罫線の色が自動追従すること
        app.apply_ui_appearance_mode("dark")
        self.assertEqual(
            tb.tag_cget("ts_link", "foreground"),
            ui_theme.resolve_color(ui_theme.SOAP_TIMESTAMP_LINK, "dark"),
        )
        self.assertEqual(
            app._ts_margin_rule.cget("bg"),
            ui_theme.resolve_color(ui_theme.SOAP_TIMESTAMP_SEP, "dark"),
        )
        app.apply_ui_appearance_mode("light")
        self.assertEqual(
            tb.tag_cget("ts_link", "foreground"),
            ui_theme.resolve_color(ui_theme.SOAP_TIMESTAMP_LINK, "light"),
        )
        self.assertEqual(
            app._ts_margin_rule.cget("bg"),
            ui_theme.resolve_color(ui_theme.SOAP_TIMESTAMP_SEP, "light"),
        )

        # 6. 医師が [00:05]\t を削って通常テキストへ編集したら再適用で安全に ts_link 解除される
        tb.delete("2.0", "2.8")
        app._apply_soap_highlights()
        self.assertNotIn("ts_link", tb.tag_names("2.0"))
        self.assertNotIn("ts_line", tb.tag_names("2.0"))
        # 他行にタイムスタンプが残っているため、本文開始位置へ揃い縦罫線も維持
        self.assertIn("ts_body_indent", tb.tag_names("2.0"))
        self.assertEqual(app._ts_margin_rule.winfo_manager(), "place")

        # 7. タイムスタンプを含まない SOAP（Gemini 経路やモード B 相当）では左余白・縦罫線とも非表示
        app.text_result.delete("1.0", "end")
        app.text_result.insert("1.0", "S)\n咳が続く\nO)\n呼吸音清")
        app._apply_soap_highlights()
        self.assertNotIn("ts_body_indent", tb.tag_names("1.0"))
        self.assertNotIn("ts_body_indent", tb.tag_names("2.0"))
        self.assertNotIn("ts_line", tb.tag_names("2.0"))
        self.assertEqual(app._ts_margin_rule.winfo_manager(), "")

    def test_click_vs_drag_vs_selection_and_patient_mixup_prevention(self) -> None:
        p_a = str(self.records_dir / "20261230_160000-20261230_160020_PROD_aaaa1111.mesaenc")
        p_b_unsent = str(self.records_dir / "20261230_161000-20261230_161020_PROD_bbbb2222.mesaenc")
        _create_mesaenc(p_a, ENV_PROD, self.dek_store)
        _create_mesaenc(p_b_unsent, ENV_PROD, self.dek_store)
        app = self._start_app()

        soap_text = (
            "S)\n"
            "[00:01]\t冒頭の発話（0秒クランプ確認）\n"
            "[00:12]\t12秒付近の症状説明"
        )
        ts_map = {"[00:01]": 1.0, "[00:12]": 12.0}
        app._on_transmission_finished(
            result=self._ok_result(soap_text, ts_map),
            snapshot_target_path=p_a,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )

        # 患者取り違え防止シナリオ: 中央一覧で「未送信の別録音 B」を選択した状態にする
        app._select_listbox_entry_by_filepath(p_b_unsent, trigger_select=True)
        self.assertIn("bbbb2222", app.selected_record)

        # 1. 単クリック (移動量 2px, 選択なし) -> 別録音 B ではなく必ず元録音 A を 10.5秒から再生し、一覧選択も A へ戻す
        with patch.object(app, "_extract_ts_label_at_xy", return_value="[00:12]"), \
                patch.object(app, "play_from_seconds", return_value=True) as mock_play:
            app._on_soap_mouse_press(types.SimpleNamespace(x=10, y=20))
            app._on_soap_mouse_release(types.SimpleNamespace(x=12, y=21))
            mock_play.assert_called_once_with(10.5, filepath=os.path.abspath(p_a))
        self.assertIn("aaaa1111", app.selected_record)

        # 2. 1.5 秒未満のタイムスタンプ [00:01] -> 0.0 秒に安全クランプ
        with patch.object(app, "play_from_seconds", return_value=True) as mock_play:
            self.assertTrue(app._on_timestamp_clicked("[00:01]"))
            mock_play.assert_called_once_with(0.0, filepath=os.path.abspath(p_a))

        # 3. ドラッグ (移動量 12px > 4px) -> 再生しない
        with patch.object(app, "_extract_ts_label_at_xy", return_value="[00:12]"), \
                patch.object(app, "play_from_seconds") as mock_play:
            app._on_soap_mouse_press(types.SimpleNamespace(x=10, y=20))
            app._on_soap_mouse_release(types.SimpleNamespace(x=22, y=20))
            mock_play.assert_not_called()

        # 4. 選択範囲あり状態でのクリック -> 再生しない
        tb = app.text_result._textbox
        tb.tag_add("sel", "2.0", "2.5")
        with patch.object(app, "_extract_ts_label_at_xy", return_value="[00:12]"), \
                patch.object(app, "play_from_seconds") as mock_play:
            app._on_soap_mouse_press(types.SimpleNamespace(x=10, y=20))
            app._on_soap_mouse_release(types.SimpleNamespace(x=10, y=20))
            mock_play.assert_not_called()
        tb.tag_remove("sel", "1.0", "end")

        # 5. カーソル切替確認 (hand2 <-> xterm)
        app._on_ts_link_enter()
        self.assertEqual(tb.cget("cursor"), "hand2")
        app._on_ts_link_leave()
        self.assertEqual(tb.cget("cursor"), "xterm")

        # 6. 元ファイルが外部から削除されていた場合 -> 再生せず安全に警告案内
        os.remove(p_a)
        with patch.object(app, "play_from_seconds") as mock_play, \
                patch.object(main.ctk_messagebox, "show_warning") as mock_warn:
            self.assertFalse(app._on_timestamp_clicked("[00:12]"))
            mock_play.assert_not_called()
            mock_warn.assert_called_once()
            self.assertIn("不在", mock_warn.call_args.args[0])

    def test_all_copy_paths_strip_timestamps_and_cut_preserves_for_reordering(self) -> None:
        p1 = str(self.records_dir / "20261230_170000-20261230_170010_PROD_cccc3333.mesaenc")
        _create_mesaenc(p1, ENV_PROD, self.dek_store)
        app = self._start_app()

        soap_text = (
            "S)\n"
            "[00:05]\t10:30 に解熱薬を内服し [10:30] 時点で 37.5℃\n"
            "[01:23]\t咳と痰が持続"
        )
        ts_map = {"[00:05]": 5.0, "[01:23]": 83.0}
        app._on_transmission_finished(
            result=self._ok_result(soap_text, ts_map),
            snapshot_target_path=p1,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )

        expected_clean = (
            "S)\n"
            "10:30 に解熱薬を内服し [10:30] 時点で 37.5℃\n"
            "咳と痰が持続"
        )

        # 1. 「クリップボードへコピー」ボタン -> タイムスタンプ除去＆本文医療時刻保護＆画面/キャッシュはタイムスタンプ維持
        app._on_copy_soap()
        self.assertEqual(app.clipboard_get(), expected_clean)
        self.assertIn("[00:05]\t", app.text_result.get("1.0", "end-1c"))
        cached = app.session_soap_cache.get(p1)
        self.assertIsNotNone(cached)
        self.assertIn("[01:23]\t", cached.soap_text)

        # 2. Ctrl+C（日本語 IME ON 想定 keysym='??'）-> タイムスタンプ自動除去
        ctrl = app._soap_text_edit_ctrl
        self.assertIsNotNone(ctrl)
        ctrl.select_all()
        app.clipboard_clear()
        app.clipboard_append("sentinel")
        res = ctrl._on_key_press(_fake_key_event(keycode=VK_C, keysym="??", state=0x0004))
        self.assertEqual(res, "break")
        self.assertEqual(app.clipboard_get(), expected_clean)

        # 3. 右クリック「コピー」相当 (ctrl.copy()) -> 1行選択でもタイムスタンプ自動除去
        tb = app.text_result._textbox
        tb.tag_remove("sel", "1.0", "end")
        tb.tag_add("sel", "3.0", "3.end")
        self.assertTrue(ctrl.copy())
        self.assertEqual(app.clipboard_get(), "咳と痰が持続")

        # 4. Ctrl+X（画面内での行移動用途）-> タイムスタンプ付きのまま保持して移動・貼り付け可能
        tb.tag_remove("sel", "1.0", "end")
        tb.tag_add("sel", "3.0", "3.end")
        res_x = ctrl._on_key_press(_fake_key_event(keycode=VK_X, keysym="??", state=0x0004))
        self.assertEqual(res_x, "break")
        self.assertEqual(app.clipboard_get(), "[01:23]\t咳と痰が持続")

    def test_timestamp_prefix_edit_guard_backspace_delete_typing_paste_and_selection(self) -> None:
        p1 = str(self.records_dir / "20261230_180000-20261230_180010_PROD_dddd4444.mesaenc")
        _create_mesaenc(p1, ENV_PROD, self.dek_store)
        app = self._start_app()

        soap_text = (
            "S)\n"
            "[02:37]\t1週間以内に再診\n"
            "[03:10]\t咳は軽快傾向"
        )
        ts_map = {"[02:37]": 157.0, "[03:10]": 190.0}
        app._on_transmission_finished(
            result=self._ok_result(soap_text, ts_map),
            snapshot_target_path=p1,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )

        tb = app.text_result._textbox
        ctrl = app._soap_text_edit_ctrl
        self.assertIsNotNone(ctrl)

        def _key(keysym: str, char: str = "", state: int = 0x0008):
            # Windows 実機で NumLock ON のときに常に立つ 0x0008 を既定に含めて検証
            return types.SimpleNamespace(keysym=keysym, char=char, state=state, keycode=0)

        # 1. 本文先頭（\t 直後: 2.8）で本文が残っているときの BackSpace
        #    -> 直前改行＋[02:37]\t を 1 塊で削除して直前行 (S)) へ結合＆Ctrl+Z 1 回でタイムスタンプ＆リンクごと復元
        tb.mark_set("insert", "2.8")
        res = app._on_soap_key_press(_key("BackSpace"))
        self.assertEqual(res, "break")
        self.assertEqual(tb.get("1.0", "1.end"), "S)1週間以内に再診")
        self.assertTrue(ctrl.undo())
        self.assertEqual(tb.get("2.0", "2.end"), "[02:37]\t1週間以内に再診")
        self.assertIn("ts_link", tb.tag_names("2.0"))

        # 1b. 直前が空行のときの本文先頭 BackSpace -> 空行だけ消え、タイムスタンプごと 1 行上へ詰まる
        tb.insert("1.end", "\n")
        app._apply_soap_highlights()
        self.assertEqual(tb.get("2.0", "2.end"), "")
        self.assertEqual(tb.get("3.0", "3.end"), "[02:37]\t1週間以内に再診")
        tb.mark_set("insert", "3.8")
        self.assertEqual(app._on_soap_key_press(_key("BackSpace")), "break")
        self.assertEqual(tb.get("2.0", "2.end"), "[02:37]\t1週間以内に再診")

        # 2. 接頭辞内部（2.3）での BackSpace / Delete -> 壁として抑止
        tb.mark_set("insert", "2.3")
        self.assertEqual(app._on_soap_key_press(_key("BackSpace")), "break")
        self.assertEqual(app._on_soap_key_press(_key("Delete")), "break")
        self.assertEqual(tb.get("2.0", "2.end"), "[02:37]\t1週間以内に再診")

        # 3. 接頭辞内部（2.2）での文字入力・IME開始・Ctrl+V 貼り付け -> 自動で本文先頭 (2.8) へ退避
        tb.mark_set("insert", "2.2")
        self.assertIsNone(app._on_soap_key_press(_key("a", char="a")))
        self.assertEqual(tb.index("insert"), "2.8")

        tb.mark_set("insert", "2.1")
        self.assertIsNone(app._on_soap_key_press(_key("??", char="")))
        self.assertEqual(tb.index("insert"), "2.8")

        tb.mark_set("insert", "2.4")
        app.clipboard_clear()
        app.clipboard_append("約")
        self.assertTrue(ctrl.paste())
        self.assertEqual(tb.get("2.0", "2.end"), "[02:37]\t約1週間以内に再診")

        # 4. 前行末尾（2.end）で Delete -> 次行の \n[03:10]\t を 1 塊で削除して結合＆Ctrl+Z 1 回で復元
        tb.mark_set("insert", "2.end")
        self.assertEqual(app._on_soap_key_press(_key("Delete")), "break")
        self.assertEqual(tb.get("2.0", "2.end"), "[02:37]\t約1週間以内に再診咳は軽快傾向")
        self.assertTrue(ctrl.undo())
        self.assertEqual(tb.get("3.0", "3.end"), "[03:10]\t咳は軽快傾向")
        self.assertIn("ts_link", tb.tag_names("3.0"))

        # 4b. 空行での Delete -> 空行だけ消えて次行のタイムスタンプが保持される
        tb.insert("2.end", "\n")
        app._apply_soap_highlights()
        tb.mark_set("insert", "3.0")
        self.assertEqual(tb.get("3.0", "3.end"), "")
        self.assertEqual(app._on_soap_key_press(_key("Delete")), "break")
        self.assertEqual(tb.get("3.0", "3.end"), "[03:10]\t咳は軽快傾向")

        # 5. 本文を空にした `[02:37]\t` のみの行で BackSpace -> 接頭辞＋直前改行ごと 1 塊で削除＆Undo 1 回で復元
        tb.delete("2.8", "2.end")
        tb.mark_set("insert", "2.8")
        self.assertEqual(tb.get("2.0", "2.end"), "[02:37]\t")
        self.assertEqual(app._on_soap_key_press(_key("BackSpace")), "break")
        self.assertEqual(tb.get("1.0", "end-1c"), "S)\n[03:10]\t咳は軽快傾向")
        # Undo 1 回で `[02:37]\t` 行が丸ごと復元される
        self.assertTrue(ctrl.undo())
        self.assertEqual(tb.get("1.0", "end-1c"), "S)\n[02:37]\t\n[03:10]\t咳は軽快傾向")

        # 6. 範囲選択の端が接頭辞途中に掛かった状態での BackSpace / Ctrl+X -> 断片を残さず安全補正
        # 6a. 単一行で `37]\t咳は` (3.4 .. 3.10) を選択して BackSpace -> [03:10]\t を保護し本文 `咳は` のみ削除
        tb.insert("2.8", "再診予定")
        tb.tag_remove("sel", "1.0", "end")
        tb.tag_add("sel", "3.4", "3.10")
        self.assertEqual(app._on_soap_key_press(_key("BackSpace")), "break")
        self.assertEqual(tb.get("3.0", "3.end"), "[03:10]\t軽快傾向")

        # 6b. 複数行で 2 行目本文途中 (2.10) から 3 行目接頭辞途中 (3.4) まで選択して Delete
        #     -> 3 行目接頭辞終端まで自動補正して綺麗に結合（中途半端な `10]\t` が残らない）
        tb.tag_remove("sel", "1.0", "end")
        tb.tag_add("sel", "2.10", "3.4")
        self.assertEqual(app._on_soap_key_press(_key("Delete")), "break")
        self.assertEqual(tb.get("2.0", "2.end"), "[02:37]\t再診軽快傾向")
        self.assertNotIn("10]", tb.get("1.0", "end-1c"))

        # 6c. 接頭辞の一部だけ選択 (`[02:` = 2.0 .. 2.4) して Ctrl+X -> 断片を残さず接頭辞全体を一括切り取り
        tb.tag_remove("sel", "1.0", "end")
        tb.tag_add("sel", "2.0", "2.4")
        self.assertTrue(ctrl.cut())
        self.assertEqual(tb.get("2.0", "2.end"), "再診軽快傾向")
        self.assertEqual(app.clipboard_get(), "[02:37]\t")


if __name__ == "__main__":
    unittest.main()
