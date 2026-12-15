"""Unit tests for Phase 1 #5 (SOAP unclear highlights) and #6 (5s silence mic warning)."""

import os
import queue
import shutil
import tempfile
import unittest
from unittest.mock import patch

from main import (
    CLIPPING_VOL_THRESHOLD,
    INITIAL_CREDO_TEXT,
    SILENCE_VOL_THRESHOLD,
    SILENCE_WARNING_SECONDS,
    MeSAPrototypeApp,
    find_unclear_highlight_spans,
    offsets_to_tk_ranges,
)


class TestUnclearHighlightHelpers(unittest.TestCase):
    def test_two_tier_detection_and_shosai_fumei_exclusion(self):
        sample = (
            "S) 昨日から発熱。\n"
            "O) 血圧 142/88（不明瞭部分あり要確認）、体温 詳細不明。\n"
            "A) 胃腸炎疑い。家族の服用薬名は聞き取り困難。\n"
            "P) パモジナン(要確認)を継続、用量 要確認。\n"
        )
        res = find_unclear_highlight_spans(sample)
        paren_texts = [sample[s:e] for s, e in res["paren"]]
        fallback_texts = [sample[s:e] for s, e in res["fallback"]]

        self.assertEqual(paren_texts, ["（不明瞭部分あり要確認）", "(要確認)"])
        self.assertEqual(fallback_texts, ["聞き取り困難", "要確認"])
        self.assertEqual(res["total_count"], 4)
        self.assertNotIn("詳細不明", "".join(paren_texts + fallback_texts))

    def test_offsets_to_tk_ranges_with_newlines_and_emoji(self):
        text = "1行目 ⚠️\n2行目 血圧（不明瞭）"
        res = find_unclear_highlight_spans(text)
        ranges = offsets_to_tk_ranges(text, res["paren"])
        self.assertEqual(len(ranges), 1)
        start_idx, end_idx = ranges[0]
        # Line 2: '2'(0), '行'(1), '目'(2), ' '(3), '血'(4), '圧'(5), '（'(6) ... '）'(10) -> end=11
        self.assertEqual(start_idx, "2.6")
        self.assertEqual(end_idx, "2.11")


class TestPhase1SafetyUxGUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orig_localapp = os.environ.get("LOCALAPPDATA")
        cls.test_dir = tempfile.mkdtemp(prefix="test_phase1_ux_")
        os.environ["LOCALAPPDATA"] = cls.test_dir
        cls.records_dir = os.path.join(cls.test_dir, "records")
        os.makedirs(cls.records_dir, exist_ok=True)
        cls.app = MeSAPrototypeApp(records_dir=cls.records_dir)
        cls.app.update()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app._finalize_and_destroy()
        except Exception:
            pass
        if cls.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = cls.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def test_soap_highlights_badge_and_credo_isolation(self):
        app = self.app
        # 初期理念テキストでは要確認バッジは出ない
        app.text_result.delete("1.0", "end")
        app._populate_sample_soap()
        self.assertEqual(app.lbl_unclear_badge.cget("text"), "")
        self.assertEqual(app.text_result._textbox.tag_ranges("unclear_paren"), ())

        # SOAP テキスト挿入時に2段階ハイライトと件数バッジが付与されること
        soap = (
            "S) 頭痛あり。家族歴は詳細不明。\n"
            "O) 血圧 142/88（不明瞭部分あり要確認）\n"
            "A) 片頭痛疑い。要確認\n"
        )
        app.text_result.delete("1.0", "end")
        app.text_result.insert("1.0", soap)
        count = app._apply_soap_highlights()
        self.assertEqual(count, 2)
        self.assertEqual(app.lbl_unclear_badge.cget("text"), "⚠️ 要確認箇所: 2 件")

        tb = app.text_result._textbox
        paren_ranges = tb.tag_ranges("unclear_paren")
        fallback_ranges = tb.tag_ranges("unclear_keyword")
        self.assertEqual(len(paren_ranges), 2)
        self.assertEqual(len(fallback_ranges), 2)
        self.assertEqual(
            tb.get(paren_ranges[0], paren_ranges[1]),
            "（不明瞭部分あり要確認）",
        )
        self.assertEqual(
            tb.get(fallback_ranges[0], fallback_ranges[1]),
            "要確認",
        )
        # initial_credo タグは除去され、色ハイライトのみでフォントサイズ変更は行わないこと
        self.assertEqual(tb.tag_ranges("initial_credo"), ())
        self.assertEqual(tb.tag_cget("unclear_paren", "font"), "")
        self.assertEqual(tb.tag_cget("unclear_keyword", "font"), "")

        # 医師が確認・修正して不明瞭語句を消すと件数・タグが 0 に戻ること
        app.text_result.delete("1.0", "end")
        app.text_result.insert("1.0", "S) 頭痛あり。\nO) 血圧 142/88\n")
        self.assertEqual(app._apply_soap_highlights(), 0)
        self.assertEqual(app.lbl_unclear_badge.cget("text"), "")
        self.assertEqual(tb.tag_ranges("unclear_paren"), ())
        self.assertEqual(tb.tag_ranges("unclear_keyword"), ())

        # コピー用プレーンテキストは装飾混入せずそのまま取得できること
        app._on_copy_soap()
        self.assertEqual(
            app.clipboard_get().strip(),
            "S) 頭痛あり。\nO) 血圧 142/88",
        )

    def test_silence_warning_threshold_reset_and_clipping_priority(self):
        app = self.app
        app._silence_started_at = None
        app.lbl_volume_warning.configure(text="")

        # 0秒〜4.9秒未満は警告を出さない
        app._update_volume_warning(0.0, now=100.0)
        self.assertEqual(app.lbl_volume_warning.cget("text"), "")
        app._update_volume_warning(SILENCE_VOL_THRESHOLD * 0.5, now=104.9)
        self.assertEqual(app.lbl_volume_warning.cget("text"), "")

        # 5.0秒継続で無音・ミュート警告が出る
        app._update_volume_warning(0.0, now=100.0 + SILENCE_WARNING_SECONDS)
        warn_text = app.lbl_volume_warning.cget("text")
        self.assertIn("音声が入力されていません", warn_text)
        self.assertIn("ミュート", warn_text)

        # 通常音量が戻ったら無音タイマーと警告が消える
        app._update_volume_warning(0.05, now=106.0)
        self.assertIsNone(app._silence_started_at)
        self.assertEqual(app.lbl_volume_warning.cget("text"), "")

        # 再度5秒無音になったあと、クリッピング音量が来たらクリッピング警告が優先される
        app._update_volume_warning(0.0, now=200.0)
        app._update_volume_warning(0.0, now=205.5)
        self.assertIn("音声が入力されていません", app.lbl_volume_warning.cget("text"))
        app._update_volume_warning(CLIPPING_VOL_THRESHOLD + 0.03, now=206.0)
        self.assertIn("クリッピング警告", app.lbl_volume_warning.cget("text"))
        self.assertIsNone(app._silence_started_at)

    def test_poll_vu_queue_and_cleanup_reset_silence_state(self):
        app = self.app
        app.is_recording = True
        app._silence_started_at = None
        while not app.recorder.vu_queue.empty():
            try:
                app.recorder.vu_queue.get_nowait()
            except queue.Empty:
                break

        with patch.object(app.recorder, "check_stream_health", return_value=True), \
             patch("main.time.monotonic", side_effect=[1000.0, 1005.2]):
            app.recorder.vu_queue.put_nowait(0.0)
            app._poll_vu_queue()
            self.assertEqual(app.lbl_volume_warning.cget("text"), "")
            app.recorder.vu_queue.put_nowait(0.0)
            app._poll_vu_queue()
            self.assertIn("音声が入力されていません", app.lbl_volume_warning.cget("text"))

        # 録音UIクリーンアップでタイマー・警告が初期化されること
        app.is_recording = False
        app._cleanup_recording_ui_on_cancel()
        self.assertIsNone(app._silence_started_at)
        self.assertEqual(app.lbl_volume_warning.cget("text"), "")
        # INITIAL_CREDO_TEXT 定義の健全性も維持されていること
        self.assertIn("Make the facts", INITIAL_CREDO_TEXT)


if __name__ == "__main__":
    unittest.main()
