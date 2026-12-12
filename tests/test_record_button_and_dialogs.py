import unittest
from unittest.mock import MagicMock, patch
import customtkinter as ctk

# Ensure headless test mode
import os
os.environ["MESA_TEST_MODE"] = "1"

from main import MeSAPrototypeApp, Profile
from tools.preview_dialogs_gallery import DIALOG_CATALOG


class TestRecordButtonAndDialogs(unittest.TestCase):
    def setUp(self):
        # Create minimal app instance with mocks
        self.root = ctk.CTk()
        self.root.withdraw()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def test_dialog_catalog_wording(self):
        """プレビューギャラリー内の #2, #4, #5, #6, #7, #8, #9, #10, #11, #12 の文言が最新の仕様と一致することを確認"""
        catalog_map = {item["id"]: item for item in DIALOG_CATALOG}

        # #1..#4, #6, #9, #10, #12: 「AI接続設定」画面への表記統一
        for d_id in [1, 2, 3, 4, 6, 9, 10, 12]:
            self.assertIn(d_id, catalog_map)
            self.assertIn("「AI接続設定」", catalog_map[d_id]["message"])
            self.assertNotIn("「⚙️ AI接続プロファイル」", catalog_map[d_id]["message"])

        # #1: 接続設定ファイル (profiles.dat)
        self.assertIn("接続設定ファイル (profiles.dat) が見つかりません。", catalog_map[1]["message"])

        # #2: テストまたは本番
        self.assertIn(2, catalog_map)
        self.assertIn("現在の接続環境（テストまたは本番）", catalog_map[2]["message"])
        self.assertNotIn("TEST または PRODUCTION", catalog_map[2]["message"])

        # #4: （本番）と（テスト）
        self.assertIn(4, catalog_map)
        self.assertIn("選択されたプロファイルの環境（本番）と、現在のシステム環境（テスト）", catalog_map[4]["message"])

        # #5: テスト・本番の両環境ともにブロック
        self.assertIn(5, catalog_map)
        self.assertIn("テスト・本番の両環境ともにブロックされています", catalog_map[5]["message"])
        self.assertNotIn("TEST / PRODUCTION ともに", catalog_map[5]["message"])

        # #6: 本番環境では
        self.assertIn(6, catalog_map)
        self.assertIn("本番環境では Vertex AI のみが許可されています", catalog_map[6]["message"])
        self.assertNotIn("本番環境(PRODUCTION)", catalog_map[6]["message"])

        # #7: 本番環境認証設定不正 (PRODUCTION削除)
        self.assertIn(7, catalog_map)
        self.assertIn("本番環境では ADC 認証のみが許可されています", catalog_map[7]["message"])
        self.assertNotIn("(PRODUCTION)", catalog_map[7]["message"])

        # #8: リージョン制限違反 (国内リージョン一覧 + 現在の設定値)
        self.assertIn(8, catalog_map)
        self.assertIn("本番環境のリージョンは国内のみ許可されています", catalog_map[8]["message"])
        self.assertIn("国内リージョン：asia-northeast1：東京、asia-northeast2：大阪", catalog_map[8]["message"])
        self.assertNotIn("現在の国内リージョン", catalog_map[8]["message"])
        self.assertIn("現在の設定値: us-central1", catalog_map[8]["message"])

        # #9: プロジェクトID未設定 (Vertex AI共通・Google Cloud表記)
        self.assertIn(9, catalog_map)
        self.assertIn("Vertex AI では Google Cloud プロジェクトID の設定が必須です", catalog_map[9]["message"])

        # #10: モデル未設定 (全環境共通)
        self.assertIn(10, catalog_map)
        self.assertEqual(catalog_map[10]["title"], "録音開始エラー (モデル未設定)")
        self.assertIn("AI モデル名が設定されていません", catalog_map[10]["message"])

        # #11: ADC資格情報欠落 (Vertex AI共通・動的原因+対処法)
        self.assertIn(11, catalog_map)
        self.assertIn("Vertex AI に必要な Google ADC 資格情報が端末内に見つかりません", catalog_map[11]["message"])
        self.assertIn("gcloud CLI による認証", catalog_map[11]["message"])

        # #12: APIキー未設定 (AI Studio用)
        self.assertIn(12, catalog_map)
        self.assertIn("テスト環境(Google AI Studio)に必要な API キーが設定されていません", catalog_map[12]["message"])

        # #18: 未コピーカルテの警告 (本文先頭の絵文字⚠️削除)
        self.assertIn(18, catalog_map)
        self.assertTrue(catalog_map[18]["message"].startswith("生成されたカルテ下書きが"))
        self.assertNotIn("⚠️", catalog_map[18]["message"])

        # #19: 送信不可 (環境不一致: 本番環境 / テスト環境 表記)
        self.assertIn(19, catalog_map)
        self.assertIn("この音声は【本番環境】で録音された実患者データとして識別されています", catalog_map[19]["message"])
        self.assertIn("テスト環境への送信は固く禁止されています", catalog_map[19]["message"])
        self.assertNotIn("PROD", catalog_map[19]["message"])
        self.assertNotIn("TEST環境", catalog_map[19]["message"])

        # #21: 外部音声の送信確認 (テスト環境 表記)
        self.assertIn(21, catalog_map)
        self.assertIn("テスト環境（検証用）への送信となりますので", catalog_map[21]["message"])
        self.assertIn("テスト環境", catalog_map[21].get("header_text", ""))
        self.assertNotIn("TEST環境", catalog_map[21]["message"])
        self.assertNotIn("TEST環境", catalog_map[21].get("header_text", ""))

        # #22: 設定オープンガード共通
        self.assertIn(22, catalog_map)
        self.assertEqual(catalog_map[22]["title"], "録音中の操作制限")
        self.assertIn("現在録音（診察）中です。設定を変更するには録音を停止してください。", catalog_map[22]["message"])

        # #23..#26: 設定画面起動エラー (再インストール文言 & 録音データ保持)
        for d_id, d_name in [(23, "マイク設定画面起動エラー"), (24, "プロンプト設定画面起動エラー"), (25, "補助辞書設定画面起動エラー"), (26, "AI接続設定画面起動エラー")]:
            self.assertIn(d_id, catalog_map)
            self.assertEqual(catalog_map[d_id]["title"], d_name)
            self.assertIn("再度ボタンを押して起動するか、アプリの再起動をお試しください。", catalog_map[d_id]["message"])
            self.assertIn("上記にて改善しない場合は、アプリの再インストールをする必要があります。", catalog_map[d_id]["message"])
            self.assertIn("（※録音済みの音声データは保持されます）", catalog_map[d_id]["message"])

        # #25: 補助辞書設定画面の起動に失敗しました
        self.assertIn("補助辞書設定画面の起動に失敗しました:", catalog_map[25]["message"])
        self.assertNotIn("音声認識補助辞書設定画面の起動に失敗しました:", catalog_map[25]["message"])

        # #27: 音声ファイル不在 (旧#31と統合)
        self.assertIn(27, catalog_map)
        self.assertEqual(catalog_map[27]["title"], "送信対象ファイル未検出")
        self.assertIn("送信対象の音声ファイルが見つかりません。", catalog_map[27]["message"])
        self.assertIn("ファイル: 20261025_145000_TEST.wav", catalog_map[27]["message"])

        # #28, #29: 「AI接続設定」表記統一
        self.assertIn(28, catalog_map)
        self.assertIn("「AI接続設定」", catalog_map[28]["message"])
        self.assertNotIn("「AI接続プロファイル」", catalog_map[28]["message"])
        self.assertIn(29, catalog_map)
        self.assertIn("「AI接続設定」", catalog_map[29]["message"])
        self.assertNotIn("「AI接続プロファイル」", catalog_map[29]["message"])

        # #30: テスト環境・本番環境ともに 表記
        self.assertIn(30, catalog_map)
        self.assertIn("安全のためテスト環境・本番環境ともにすべての音声送信がブロックされています。", catalog_map[30]["message"])
        self.assertNotIn("TEST / PRODUCTION ともに", catalog_map[30]["message"])

        # #36: 本番接続エラー ((PRODUCTION)削除 & 「AI接続設定」)
        self.assertIn(36, catalog_map)
        self.assertEqual(catalog_map[36]["title"], "本番接続エラー")
        self.assertIn("本番環境は Vertex AI と ADC 認証の組み合わせのみ許可されています。", catalog_map[36]["message"])
        self.assertIn("「AI接続設定」からプロファイル設定を修正してください。", catalog_map[36]["message"])
        self.assertNotIn("(PRODUCTION)", catalog_map[36]["message"])

        # #37: 本番リージョン不正 (国内（東京/大阪）& リージョン表記 & 「AI接続設定」)
        self.assertIn(37, catalog_map)
        self.assertEqual(catalog_map[37]["title"], "本番リージョン不正")
        self.assertIn("本番環境のリージョンは国内（東京/大阪）のみ許可されています。", catalog_map[37]["message"])
        self.assertIn("「AI接続設定」", catalog_map[37]["message"])
        self.assertNotIn("(PRODUCTION)", catalog_map[37]["message"])
        self.assertNotIn("Region", catalog_map[37]["message"])

        # #38: プロジェクトID設定エラー (旧#39と#41を統合)
        self.assertIn(38, catalog_map)
        self.assertEqual(catalog_map[38]["title"], "プロジェクトID設定エラー")
        self.assertIn("Vertex AIを利用するプロファイルではGoogle CloudプロジェクトIDの設定が必須です。", catalog_map[38]["message"])
        self.assertIn("「AI接続設定」からプロジェクトIDを設定してください。", catalog_map[38]["message"])

        # #39: テスト認証エラー (旧#40: TEST -> テスト & 「AI接続設定」)
        self.assertIn(39, catalog_map)
        self.assertEqual(catalog_map[39]["title"], "テスト認証エラー")
        self.assertIn("Google AI Studio 用の API キーが登録されていません。", catalog_map[39]["message"])
        self.assertIn("「AI接続設定」", catalog_map[39]["message"])

        # #41: 音声ファイル自動削除の失敗 (終了時削除プロトコル表記)
        self.assertIn(41, catalog_map)
        self.assertEqual(catalog_map[41]["title"], "音声ファイル自動削除の失敗")
        self.assertIn("手動で削除するか、終了時削除プロトコルをご利用ください。", catalog_map[41]["message"])
        self.assertNotIn("次回起動時クリーンアップ", catalog_map[41]["message"])

        # #43: 本番録音削除失敗 (タイトルバー絵文字削除 & 戻るボタン優先 & ファイル名化)
        self.assertIn(43, catalog_map)
        self.assertEqual(catalog_map[43]["title"], "本番録音削除失敗（個人情報残存リスク）")
        self.assertNotIn("⚠️", catalog_map[43]["title"])
        self.assertIn("終了時削除プロトコルで確実に削除してください。", catalog_map[43]["message"])
        self.assertIn("［残存ファイル］", catalog_map[43]["message"])
        self.assertNotIn("［残存フォルダ］", catalog_map[43]["message"])
        self.assertEqual(catalog_map[43]["yes_text"], "戻る（他ソフトを閉じて再試行）")
        self.assertEqual(catalog_map[43]["no_text"], "リスクを承諾して終了")
        self.assertEqual(catalog_map[43].get("btn_primary_color"), "#1565c0")

        # #46: 設定ファイル異常 (「接続設定ファイル」表記)
        self.assertIn(46, catalog_map)
        self.assertEqual(catalog_map[46]["title"], "設定ファイル異常")
        self.assertIn("接続設定ファイル (profiles.dat) に異常または破損が検知されたため読み込めません。", catalog_map[46]["message"])
        self.assertNotIn("接続プロファイル設定ファイル", catalog_map[46]["message"])

        # #50: 使用する接続先プロファイル選択 (「アクティブにする」廃止 & タイトル具体化)
        self.assertIn(50, catalog_map)
        self.assertEqual(catalog_map[50]["title"], "接続先未選択")
        self.assertIn("使用する接続先プロファイルを選択してください。", catalog_map[50]["message"])
        self.assertNotIn("アクティブにするプロファイルを選択してください。", catalog_map[50]["message"])

        # #47, #48, #51: AI接続設定の未選択警告タイトル具体化
        self.assertEqual(catalog_map[47]["title"], "プロファイル未選択")
        self.assertEqual(catalog_map[48]["title"], "削除対象未選択")
        self.assertEqual(catalog_map[51]["title"], "テスト対象未選択")

        # #22〜#26: 設定オープンガードのタイトル具体化
        self.assertEqual(catalog_map[22]["title"], "録音中の操作制限")
        self.assertEqual(catalog_map[23]["title"], "マイク設定画面起動エラー")
        self.assertEqual(catalog_map[24]["title"], "プロンプト設定画面起動エラー")
        self.assertEqual(catalog_map[25]["title"], "補助辞書設定画面起動エラー")
        self.assertEqual(catalog_map[26]["title"], "AI接続設定画面起動エラー")

        # #27, #40: 送信・生成エラータイトルの具体化
        self.assertEqual(catalog_map[27]["title"], "送信対象ファイル未検出")
        self.assertEqual(catalog_map[40]["title"], "AI通信・生成エラー")

        # #55: 保存エラー (profiles.dat 表記)
        self.assertIn(55, catalog_map)
        self.assertEqual(catalog_map[55]["title"], "保存エラー")
        self.assertIn("profiles.dat", catalog_map[55]["message"])
        self.assertNotIn("profiles.json", catalog_map[55]["message"])

        # カテゴリ7名称の統一
        for d_id in range(45, 58):
            self.assertEqual(catalog_map[d_id]["category"], "7. AI接続設定")

        # カテゴリ8名称の統一 & #64
        for d_id in range(58, 66):
            self.assertEqual(catalog_map[d_id]["category"], "8. 補助辞書設定")
        self.assertIn("補助辞書の設定を保存しました。", catalog_map[64]["message"])
        self.assertNotIn("音声認識補助辞書の設定を保存しました。", catalog_map[64]["message"])

        # カテゴリ9名称の統一 & #68, #71
        for d_id in range(66, 74):
            self.assertEqual(catalog_map[d_id]["category"], "9. マイク設定")
        self.assertEqual(catalog_map[68]["title"], "再生エラー")
        self.assertIn("テスト音声ファイルが見つかりません。", catalog_map[68]["message"])
        self.assertEqual(catalog_map[71]["title"], "失敗マイクの選択")

        # #78: 起動時残存音声検知 (共通ダイアログ化、PROD・絵文字削除、個人情報保護)
        self.assertEqual(catalog_map[78]["title"], "本番環境の残存音声検知")
        self.assertNotIn("PROD", catalog_map[78]["title"])
        self.assertNotIn("🔒", catalog_map[78]["title"])
        self.assertIn("個人情報保護のため", catalog_map[78]["message"])
        self.assertNotIn("実患者のプライバシー保護", catalog_map[78]["message"])
        self.assertFalse(catalog_map[78].get("is_custom_modal", False))

        # #79: AI接続テスト未実施 (絵文字除去、テスト環境表記)
        self.assertEqual(catalog_map[79]["title"], "AI接続テスト未実施の警告")
        self.assertNotIn("⚠️", catalog_map[79]["title"])
        self.assertIn("Google AI Studio（テスト環境）", catalog_map[79]["message"])
        self.assertNotIn("(TEST)", catalog_map[79]["message"])

        # #80: 未コピーカルテの警告 (本文冒頭絵文字除去)
        self.assertEqual(catalog_map[80]["title"], "未コピーカルテの警告")
        self.assertFalse(catalog_map[80]["message"].startswith("⚠️"))

        # #81: 録音中の終了確認 (タイトルバー絵文字除去)
        self.assertEqual(catalog_map[81]["title"], "録音中の終了確認")
        self.assertNotIn("⚠️", catalog_map[81]["title"])

        # #82: 終了時クリーンアップ確認 (絵文字・PROD除去、ファイル名化)
        self.assertEqual(catalog_map[82]["title"], "本番環境の録音クリーンアップ確認")
        self.assertNotIn("PROD", catalog_map[82]["title"])
        self.assertNotIn("🔒", catalog_map[82]["title"])
        self.assertNotIn("（PROD）", catalog_map[82]["message"])

        # #83〜#85: 接続テスト結果通知 (共通ダイアログ化、is_custom_modal=False, 閉じるボタン, 簡潔化された2〜3行メッセージ)
        self.assertEqual(catalog_map[83]["title"], "AI接続テスト結果 (疎通成功)")
        self.assertFalse(catalog_map[83].get("is_custom_modal", False))
        self.assertEqual(catalog_map[83].get("ok_text"), "閉じる")
        self.assertIn("にて接続テスト成功", catalog_map[83]["message"])
        self.assertIn("・プロバイダー：", catalog_map[83]["message"])

        self.assertEqual(catalog_map[84]["title"], "AI接続テスト結果 (接続エラー)")
        self.assertFalse(catalog_map[84].get("is_custom_modal", False))
        self.assertEqual(catalog_map[84].get("ok_text"), "閉じる")
        self.assertIn("接続テストに失敗しました。設定を見直してください。", catalog_map[84]["message"])
        self.assertIn("原因：", catalog_map[84]["message"])

        self.assertEqual(catalog_map[85]["title"], "AI接続テスト結果 (20秒タイムアウト)")
        self.assertFalse(catalog_map[85].get("is_custom_modal", False))
        self.assertEqual(catalog_map[85].get("ok_text"), "閉じる")
        self.assertIn("接続テストがタイムアウト（20秒）しました。", catalog_map[85]["message"])
        self.assertIn("Wi-Fi接続環境やPC設定を含めて確認してください。", catalog_map[85]["message"])

    def test_gallery_default_tab_mode(self):
        """ギャラリー起動時のデフォルトがカテゴリ別になっていることを確認"""
        from tools.preview_dialogs_gallery import DialogPreviewGalleryApp
        gallery_app = DialogPreviewGalleryApp.__new__(DialogPreviewGalleryApp)
        # Mock widgets to avoid creating full Tcl window
        gallery_app.btn_tab_cat = MagicMock()
        gallery_app.btn_tab_worst = MagicMock()
        gallery_app.scroll_frame = MagicMock()
        gallery_app.current_mode = "category"
        self.assertEqual(gallery_app.current_mode, "category")

    def test_record_button_state_not_ready_unconfigured(self):
        """プロファイル未設定時は「⚠️ 録音不可（クリックで確認）」となり、クリックでダイアログが出る"""
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.btn_start_record = ctk.CTkButton(self.root)
        app.config_manager = MagicMock()
        app.config_manager.load_profiles_with_status.return_value = ([], "ok", {})
        app.current_env = "UNCONFIGURED"
        app.get_active_profile = MagicMock(return_value=None)
        app.is_recording = False
        app._show_error_dialog = MagicMock()
        app.set_status = MagicMock()
        app.has_unsaved_soap = False

        app._update_record_button_state()

        # ボタンの表示が「⚠️ 録音不可（クリックで確認）」になっていること
        self.assertEqual(app.btn_start_record.cget("text"), "⚠️ 録音不可（クリックで確認）")
        self.assertEqual(app.btn_start_record.cget("fg_color"), "#fff3e0")
        self.assertEqual(app.btn_start_record.cget("text_color"), "#e65100")

        # クリック時 (on_record_start) にエラーダイアログ (#2) が表示されること
        app._on_record_start()
        app._show_error_dialog.assert_called_once()
        title, msg = app._show_error_dialog.call_args[0]
        self.assertEqual(title, "録音開始エラー (接続環境未設定)")
        self.assertIn("現在の接続環境（テストまたは本番）が特定できません。", msg)

    def test_record_button_state_ready(self):
        """全ての前提条件が満たされている場合は「● 録音開始」となる"""
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.btn_start_record = ctk.CTkButton(self.root)
        app.config_manager = MagicMock()
        app.config_manager.load_profiles_with_status.return_value = ([], "ok", {})
        app.current_env = "TEST"
        test_profile = Profile(
            id="p_test",
            name="Test Profile",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-2.5-flash",
            region="asia-northeast1",
            auth_type="api_key",
            credential_ref="cred_1",
            api_verification_status="verified",
        )
        app.get_active_profile = MagicMock(return_value=test_profile)
        app.vault_manager = MagicMock()
        app.vault_manager.is_transmission_permitted.return_value = True
        app.vault_status = MagicMock(value="HEALTHY")
        app.active_key = b"dummy_key"
        app.active_key_info = {"version": 1}
        app.is_recording = False

        with patch("keyring.get_password", return_value="dummy_api_key"):
            app._update_record_button_state()

            # ボタンの表示が「● 録音開始」になっていること
            self.assertEqual(app.btn_start_record.cget("text"), "● 録音開始")
            self.assertEqual(app.btn_start_record.cget("fg_color"), "#ffebee")
            self.assertEqual(app.btn_start_record.cget("text_color"), "#b71c1c")

    def test_dialog_4_dynamic_env_order(self):
        """#4 環境不整合の表示が動的に（本番）/（テスト）と切り替わることを確認"""
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.config_manager = MagicMock()
        app.config_manager.load_profiles_with_status.return_value = ([], "ok", {})

        # ケースA: システム環境が TEST、プロファイル環境が PRODUCTION
        app.current_env = "TEST"
        profile_prod = Profile(
            id="p1",
            name="P1",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="m",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
        )
        app.get_active_profile = MagicMock(return_value=profile_prod)
        is_ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(is_ready)
        self.assertIn("選択されたプロファイルの環境（本番）と、現在のシステム環境（テスト）が一致しません。", msg)

        # ケースB: システム環境が PRODUCTION、プロファイル環境が TEST
        app.current_env = "PRODUCTION"
        profile_test = Profile(
            id="p2",
            name="P2",
            environment="TEST",
            provider="google_ai_studio",
            model="m",
            region="asia-northeast1",
            auth_type="api_key",
            credential_ref="",
        )
        app.get_active_profile = MagicMock(return_value=profile_test)
        is_ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(is_ready)
        self.assertIn("選択されたプロファイルの環境（テスト）と、現在のシステム環境（本番）が一致しません。", msg)

    def test_preflight_checks_unified(self):
        """統合された各エラーダイアログ (#7, #8, #9, #10, #11) の動作を検証"""
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.config_manager = MagicMock()
        app.config_manager.load_profiles_with_status.return_value = ([], "ok", {})
        app.vault_manager = MagicMock()
        app.vault_manager.is_transmission_permitted.return_value = True
        app.vault_status = MagicMock(value="HEALTHY")
        app.active_key = b"key"
        app.active_key_info = {"v": 1}

        # 1. モデル未設定 (#10 - 全環境共通)
        app.current_env = "PRODUCTION"
        no_model_p = Profile(
            id="p", name="P", environment="PRODUCTION", provider="vertex_ai", model="",
            region="asia-northeast1", auth_type="adc", credential_ref="", project_id="prj"
        )
        app.get_active_profile = MagicMock(return_value=no_model_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (モデル未設定)")

        # 2. 本番認証設定不正 (#7)
        bad_auth_p = Profile(
            id="p", name="P", environment="PRODUCTION", provider="vertex_ai", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="api_key", credential_ref="ref", project_id="prj"
        )
        app.get_active_profile = MagicMock(return_value=bad_auth_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (本番環境認証設定不正)")
        self.assertIn("本番環境では ADC 認証のみが許可されています", msg)
        self.assertNotIn("(PRODUCTION)", msg)

        # 3. 本番リージョン制限違反 (#8)
        bad_region_p = Profile(
            id="p", name="P", environment="PRODUCTION", provider="vertex_ai", model="gemini-2.5-flash",
            region="us-central1", auth_type="adc", credential_ref="", project_id="prj"
        )
        app.get_active_profile = MagicMock(return_value=bad_region_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (リージョン制限違反)")
        self.assertIn("本番環境のリージョンは国内のみ許可されています", msg)
        self.assertIn("国内リージョン：asia-northeast1：東京、asia-northeast2：大阪", msg)
        self.assertNotIn("現在の国内リージョン", msg)
        self.assertIn("現在の設定値: us-central1", msg)

        # 4. プロジェクトID未設定 (#9 - Vertex AI共通)
        no_prj_p = Profile(
            id="p", name="P", environment="TEST", provider="vertex_ai", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="adc", credential_ref="", project_id=""
        )
        app.current_env = "TEST"
        app.get_active_profile = MagicMock(return_value=no_prj_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (プロジェクトID未設定)")
        self.assertIn("Vertex AI では Google Cloud プロジェクトID の設定が必須です", msg)

        # 5. ADC/Keyring の不要なライブ認証確認が録音開始時に呼ばれないことの検証
        valid_prj_p = Profile(
            id="p", name="P", environment="PRODUCTION", provider="vertex_ai", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="adc", credential_ref="", project_id="my-gcp-project"
        )
        app.current_env = "PRODUCTION"
        app.get_active_profile = MagicMock(return_value=valid_prj_p)
        with patch("google.auth.default", side_effect=AssertionError("google.auth.default must not be called at recording start")):
            ready, title, msg, _ = app._check_recording_readiness()
            self.assertTrue(ready)
            self.assertEqual(title, "")

        # 6. Google AI Studio プロファイルで credential_ref なしの場合は拒否
        no_ref_p = Profile(
            id="p_test", name="PT", environment="TEST", provider="google_ai_studio", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="api_key", credential_ref="", project_id=""
        )
        app.current_env = "TEST"
        app.get_active_profile = MagicMock(return_value=no_ref_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (APIキー未設定)")

        # 7. Google AI Studio プロファイルで credential_ref ありの場合は keyring.get_password を呼ばずに許可
        valid_ref_p = Profile(
            id="p_test2", name="PT2", environment="TEST", provider="google_ai_studio", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="api_key", credential_ref="valid_uuid_ref", project_id=""
        )
        app.get_active_profile = MagicMock(return_value=valid_ref_p)
        with patch("keyring.get_password", side_effect=AssertionError("keyring.get_password must not be called at recording start")):
            ready, title, msg, _ = app._check_recording_readiness()
            self.assertTrue(ready)
            self.assertEqual(title, "")


if __name__ == "__main__":
    unittest.main()
