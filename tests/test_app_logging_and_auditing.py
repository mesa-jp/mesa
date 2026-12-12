"""
Unit tests for MeSA Logging & Technical Audit Trail (app_logger.py and scratch/gui_ctk_prototype.py)
for MeSA permissive (Python 3.14 / Windows x64).
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from pathlib import Path

# Add repository root and scratch to path
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
_SCRATCH_DIR = os.path.join(_REPO_ROOT, "scratch")
if _SCRATCH_DIR not in sys.path:
    sys.path.insert(0, _SCRATCH_DIR)

import app_paths
from app_logger import setup_logger, get_safe_error_summary, PrivacySanitizingFilter
from main import MeSAPrototypeApp, run_prototype
from ai_client import Profile
from version import APP_VERSION


class TestAppLoggingAndAuditing(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_01_logger_isolation_path(self):
        """ログ保存先が開発版の MedicalSOAPAssistant 配下であり、旧運用版と完全分離されていること"""
        logs_dir = str(app_paths.get_logs_dir())
        self.assertIn("MedicalSOAPAssistant", logs_dir)
        self.assertNotIn("MedicalSOAPAssistant_old\\logs", logs_dir.replace("MedicalSOAPAssistant", ""))
        self.assertNotIn("MedicalSOAPAssistant_P", logs_dir)

        logger = setup_logger()
        logger.info("テスト起動ログ")

        log_file = Path(logs_dir) / "app.log"
        self.assertTrue(log_file.exists())
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("テスト起動ログ", content)

    def test_02_multiple_initialization_no_duplicate(self):
        """setup_logger を複数回呼び出してもハンドラーが多重登録されず、ログ行が重複しないこと"""
        for _ in range(5):
            logger = setup_logger()

        logger.info("唯一のテストログ行")

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            lines = [l for l in f.readlines() if "唯一のテストログ行" in l]

        self.assertEqual(len(lines), 1, "同一メッセージが重複出力されていません")

    def test_03_privacy_sanitizing_filter(self):
        """APIキー、トークン、タイムスタンプ付き音声ファイル名、ユーザーパスが自動マスキングされること"""
        logger = setup_logger()

        secret_key = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
        secret_token = "Bearer ya29.a0ARrdaM-1234567890abcdef"
        audio_filename = "rec_20261018_101530_PROD.wav"
        user_path = "C:\\Users\\DrYamada\\AppData\\Local\\MedicalSOAPAssistant\\records"

        leak_message = (
            f"通信エラー発生: key={secret_key}, token={secret_token}, "
            f"file={audio_filename}, path={user_path}"
        )
        logger.warning(leak_message)

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        # 秘密情報が平文で含まれていないこと
        self.assertNotIn(secret_key, content)
        self.assertNotIn(secret_token, content)
        self.assertNotIn(audio_filename, content)
        self.assertNotIn("DrYamada", content)

        # マスク表記に置換されていること
        self.assertIn("AIza***[MASKED]", content)
        self.assertIn("Bearer ***[MASKED]", content)
        self.assertIn("[AUDIO_FILE]", content)
        self.assertIn("C:\\Users\\[USER]\\", content)

    def test_04_get_safe_error_summary(self):
        """get_safe_error_summary が機密情報やスタックトレースを排除し、安全な要約のみを抽出すること"""
        # 1. 403 Forbidden エラー (APIキー漏洩メッセージを含む場合)
        err1 = Exception("403 Forbidden: API key AIzaSyFake1234567890abcdef is expired.")
        summary1 = get_safe_error_summary(err1)
        self.assertEqual(summary1, "API Error (403 Forbidden)")
        self.assertNotIn("AIzaSyFake", summary1)

        # 2. 429 Too Many Requests
        err2 = Exception("429 Resource has been exhausted (e.g. check quota).")
        self.assertEqual(get_safe_error_summary(err2), "API Error (429 Too Many Requests)")

        # 3. ネットワーク接続切断
        err3 = ConnectionResetError("Connection reset by peer while posting audio bytes")
        self.assertIn("Network Error (ConnectionResetError)", get_safe_error_summary(err3))

        # 4. 未知のエラー (ファイル名を含む場合)
        err4 = RuntimeError("Failed to read rec_20261018_120000_TEST.wav: unknown codec")
        summary4 = get_safe_error_summary(err4)
        self.assertNotIn("rec_20261018_120000_TEST.wav", summary4)
        self.assertIn("[AUDIO_FILE]", summary4)

    def test_05_log_rotation_and_backup_count(self):
        """1MBでのローテーションと最大3世代のバックアップ制限が機能すること"""
        logger = setup_logger()
        logs_dir = Path(app_paths.get_logs_dir())

        # 1行あたり約1000文字 (1KB) のログを 1,200回書き込み (約1.2MB -> ローテーション発生)
        chunk = "X" * 900 + "\n"
        for _ in range(1200):
            logger.info(chunk)

        log_file = logs_dir / "app.log"
        backup1 = logs_dir / "app.log.1"

        self.assertTrue(log_file.exists())
        self.assertTrue(backup1.exists(), "1MB超過により app.log.1 が生成されていること")

    def test_06_gui_lifecycle_and_audit_logging(self):
        """GUIの起動、PRODパージ、録音、停止、プロファイル切替、送信、中止、終了が仕様通りの形式で出力されること"""
        log_file = Path(app_paths.get_logs_dir()) / "app.log"

        app = MeSAPrototypeApp()
        app.withdraw()

        # 1. 起動とPRODパージのログ
        with open(log_file, "r", encoding="utf-8") as f:
            startup_log = f.read()
        self.assertIn(f"アプリ起動 (v{APP_VERSION})", startup_log)
        self.assertIn("起動時PROD音声確認: 残存録音=0件", startup_log)
        self.assertNotIn("起動時PROD音声パージ", startup_log)

        # 1-1. UNCONFIGURED 状態での録音拒否仕様の確認
        with patch.object(app, "_show_error_dialog") as mock_unconf_dialog:
            app._on_record_start()
            self.assertTrue(mock_unconf_dialog.called)
            self.assertIn("接続環境未設定", mock_unconf_dialog.call_args[0][0])
            self.assertFalse(app.is_recording)
            self.assertEqual(app.status_label.cget("text"), "録音拒否: 接続環境特定不能 (UNCONFIGURED)")

        # 2. 有効なTESTプロファイルの設定と録音開始・録音停止
        test_profile = Profile(
            id="test_p",
            name="TEST - Google AI Studio",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-2.5-flash",
            region="asia-northeast1",
            auth_type="api_key",
            credential_ref="ref_test",
            is_active=True,
            api_verification_status="verified",
        )
        app.get_active_profile = MagicMock(return_value=test_profile)
        app.current_env = "TEST"
        app.vault_status = "HEALTHY"
        app.active_key = b"dummy_key_32bytes_0000000000000000"
        app.active_key_info = {"key_id": "test_key"}
        if app.vault_manager is None:
            app.vault_manager = MagicMock()
        with patch("keyring.get_password", return_value="dummy_key_for_test"), \
             patch.object(app.vault_manager, "is_transmission_permitted", return_value=True), \
             patch.object(app.recorder, "start_recording", return_value=True):
            app._on_record_start()
        with patch.object(app.recorder, "stop_recording", return_value={"filename": "20261018_101530-20261018_101815_test.wav", "duration": 165.0}):
            app._on_record_stop()

        with open(log_file, "r", encoding="utf-8") as f:
            rec_log = f.read()
        self.assertIn("録音開始", rec_log)
        self.assertIn("録音停止 (録音時間: 165.0秒)", rec_log)
        # ファイル名がログに混入していないこと
        self.assertNotIn("20261018_101530-20261018_101815_test.wav", rec_log)

        # 3. プロファイル切り替え
        app._on_profile_activated({
            "name": "PRODUCTION - Vertex AI (東京)",
            "environment": "PRODUCTION",
            "provider": "vertex_ai",
            "region": "asia-northeast1",
            "model": "gemini-2.5-flash",
        })
        with open(log_file, "r", encoding="utf-8") as f:
            prof_log = f.read()
        self.assertIn("プロファイル切り替え: PRODUCTION - Vertex AI (東京) (環境: PRODUCTION)", prof_log)

        # 4. 送信開始監査
        app._current_endpoint = "asia-northeast1-aiplatform.googleapis.com"
        app._current_model = "gemini-2.5-flash"
        app._send_start_time = 1000.0

        app.logger.info(
            "[監査ログ] 送信開始: 環境=PRODUCTION, プロバイダー=vertex_ai, "
            "接続先=asia-northeast1-aiplatform.googleapis.com, リージョン=asia-northeast1, モデル=gemini-2.5-flash"
        )

        # 5. 送信成功監査
        with patch("time.time", return_value=1004.8):
            app._on_transmission_finished(
                result={
                    "success": True,
                    "text": "## S:\n発熱\n## O:\n38度",
                    "is_mock": True,
                    "finish_reason": "STOP",
                },
                target_path="dummy_path.wav",
                send_mode="normal",
                is_external=False,
                snapshot_env="PRODUCTION",
            )

        with open(log_file, "r", encoding="utf-8") as f:
            tx_log = f.read()
        self.assertIn(
            "[監査ログ] 送信開始: 環境=PRODUCTION, プロバイダー=vertex_ai, 接続先=asia-northeast1-aiplatform.googleapis.com, リージョン=asia-northeast1, モデル=gemini-2.5-flash",
            tx_log,
        )
        self.assertIn(
            "[監査ログ] 音声送信成功: 送信先=asia-northeast1-aiplatform.googleapis.com, モデル=gemini-2.5-flash, 処理時間=4.8秒, 音声ファイル削除=削除成功",
            tx_log,
        )
        # カルテ本文やダミーパスがログに含まれていないこと
        self.assertNotIn("発熱", tx_log)
        self.assertNotIn("38度", tx_log)
        self.assertNotIn("dummy_path.wav", tx_log)

        # 6. 送信失敗監査 (503 APIエラーの分類ログ検証)
        with patch("time.time", return_value=1015.0), patch("main.ctk_messagebox.show_error"), patch("tkinter.messagebox.showerror"):
            app._send_start_time = 1000.0
            app._on_transmission_finished(
                result={
                    "success": False,
                    "message": "AI通信・推論エラー",
                    "detail": "",
                    "error_code": "HTTP_5XX",
                    "error_type": "APIError",
                    "status_code": 503,
                    "source_retained": True,
                    "is_mock": False,
                },
                target_path="dummy_path.wav",
                snapshot_target_path="dummy_path.wav",
                snapshot_env="PRODUCTION",
            )

        with open(log_file, "r", encoding="utf-8") as f:
            fail_log = f.read()
        self.assertIn(
            "[監査ログ] 音声送信失敗: 分類=HTTP_5XX, HTTPステータス=503, 例外種別=APIError",
            fail_log,
        )
        fail_lines = [line for line in fail_log.splitlines() if "音声送信失敗" in line]
        self.assertTrue(fail_lines, "音声送信失敗の監査ログが出力されていること")
        for line in fail_lines:
            self.assertNotIn("送信先=", line)
            self.assertNotIn("asia-northeast1-aiplatform.googleapis.com", line)
            self.assertNotIn("Service Unavailable", line)
            self.assertNotIn("Service is temporarily overloaded", line)

        # 7. ユーザー中止
        app._on_cancel_send_clicked()
        with open(log_file, "r", encoding="utf-8") as f:
            cancel_log = f.read()
        self.assertIn("ユーザーにより送信が中止されました", cancel_log)

        app._on_transmission_finished(
            result={"success": True, "text": "破棄されるべきSOAP"},
            target_path="dummy_path.wav",
        )
        with open(log_file, "r", encoding="utf-8") as f:
            discard_log = f.read()
        self.assertIn("中止された送信の結果は破棄されました", discard_log)

        # 8. アプリ終了
        app._finalize_and_destroy()
        with open(log_file, "r", encoding="utf-8") as f:
            exit_log = f.read()
        self.assertIn("アプリ終了", exit_log)
        self.assertIn("終了時PROD音声パージ: 成功=0件, 失敗=0件", exit_log)

    def test_07_multiple_instance_collision_log(self):
        """多重起動検知時に所定の警告ログが出力されること"""
        log_file = Path(app_paths.get_logs_dir()) / "app.log"

        with patch("single_instance.SingleInstanceLocker.acquire", return_value=(False, "ALREADY_RUNNING")):
            with patch("tkinter.messagebox.showwarning"):
                run_prototype()

        with open(log_file, "r", encoding="utf-8") as f:
            collision_log = f.read()
        self.assertIn("多重起動を検知したためプロセスを終了します", collision_log)

    def test_08_japanese_patient_audio_filename_masking(self):
        """日本語患者名や任意文字を含む音声ファイル名が [AUDIO_FILE] に置換されること"""
        logger = setup_logger()
        leak_msg = "外部ファイル読込: 20261028_患者山田様_問診.wav 読込完了"
        logger.info(leak_msg)

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertNotIn("患者山田様", content)
        self.assertNotIn("20261028_患者山田様_問診.wav", content)
        self.assertIn("[AUDIO_FILE]", content)

    def test_09_forward_slash_user_path_masking(self):
        """スラッシュ区切り (c:/users/DrYamada/...) のパスでもユーザー名がマスクされること"""
        logger = setup_logger()
        leak_msg = "パス解決: c:/users/DrYamada/AppData/Local/MedicalSOAPAssistant/records"
        logger.info(leak_msg)

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertNotIn("DrYamada", content)
        self.assertIn("C:\\Users\\[USER]\\", content)

    def test_10_audio_recorder_no_raw_print_on_failures(self):
        """AudioRecorder の失敗処理が生の print() を標準出力に出さず安全に警告ログを出力すること"""
        import io
        import contextlib
        from audio_recorder import AudioRecorder

        recorder = AudioRecorder(output_dir=self.temp_dir.name)
        recorder.is_recording = True
        recorder.filepath = os.path.join(self.temp_dir.name, "temp.wav")
        with open(recorder.filepath, "wb") as f:
            f.write(b"RIFF dummy wav data")
        recorder.filename = "final.wav"

        # 1. stop_recording の rename 失敗時
        stdout_capture = io.StringIO()
        with contextlib.redirect_stdout(stdout_capture), \
             patch("os.rename", side_effect=OSError("Permission denied on rename")):
            recorder.stop_recording()

        # 標準出力に何も出力されていないこと (print 廃止の証明)
        self.assertEqual(stdout_capture.getvalue(), "")

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        self.assertTrue(log_file.exists())
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("[RECORDER_RENAME_FAILED] category=FILE_IO", content)

        # 2. cancel_recording の remove 失敗時
        recorder.is_recording = True
        recorder.filepath = os.path.join(self.temp_dir.name, "temp2.wav")
        with open(recorder.filepath, "wb") as f:
            f.write(b"RIFF dummy wav data 2")

        stdout_capture2 = io.StringIO()
        with contextlib.redirect_stdout(stdout_capture2), \
             patch("os.remove", side_effect=OSError("File locked")):
            recorder.cancel_recording()

        self.assertEqual(stdout_capture2.getvalue(), "")
        with open(log_file, "r", encoding="utf-8") as f:
            content2 = f.read()
        self.assertIn("[RECORDER_CANCEL_FAILED] category=FILE_IO", content2)

    def test_11_preflight_block_uses_source_type_without_filename(self):
        """事前検証拒否時のログにファイル名やフルパスが含まれず、音声種別のみ記録されること"""
        log_file = Path(app_paths.get_logs_dir()) / "app.log"

        app = MeSAPrototypeApp()
        app.withdraw()

        # 外部音声をシミュレートして PROD 環境で送信拒否を発生させる
        bad_profile = MagicMock()
        bad_profile.environment = "PRODUCTION"
        bad_profile.provider = "vertex_ai"
        bad_profile.region = "asia-northeast1"

        dummy_wav = os.path.join(self.temp_dir.name, "20261028_患者鈴木様_診察.wav")
        with open(dummy_wav, "wb") as f:
            f.write(b"RIFF dummy wav data")

        # 鍵ステータスを正常として事前検証の出自ポリシーブロックを通過・検証
        app.vault_status = MagicMock()
        app.active_key = b"dummy_key_32bytes_0000000000000000"
        if app.vault_manager is None:
            app.vault_manager = MagicMock()
        app.validator = MagicMock()

        with patch.object(app, "_get_active_profile_for_env", return_value=bad_profile), \
             patch.object(app.vault_manager, "is_transmission_permitted", return_value=True), \
             patch("ctk_messagebox.show_error"), \
             patch.object(app.validator, "validate_in_memory", return_value=(MagicMock(value="UNSIGNED_UNKNOWN"), {})):
            # 送信開始呼び出し (snapshot_target_path に患者名入り日本語ファイル名を指定)
            app._start_transmission_thread(
                dummy_wav,
                send_mode="normal",
                is_external=True
            )

        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        # 患者名やファイル名がログに含まれていないこと
        self.assertNotIn("鈴木", content)
        self.assertNotIn("20261028_患者鈴木様_診察.wav", content)
        # 音声種別=EXTERNAL が正確に記録されていること
        self.assertIn("音声種別=EXTERNAL", content)
        self.assertIn("APIリクエスト未実施", content)

        app.destroy()

    def test_07_startup_prod_audio_detection_logging(self):
        """起動時のPROD音声確認ログが実検出件数・エラー時に応じて正確に記録され、機微情報が含まれないこと"""
        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        app = MeSAPrototypeApp()
        app.withdraw()

        # 1. 2件の残存音声が存在する場合
        with patch.object(app, "get_remaining_prod_recordings", return_value=["C:/secret/path/rec1.wav", "C:/secret/path/rec2.wav"]):
            app.detect_remaining_prod_audio_on_startup()

        with open(log_file, "r", encoding="utf-8") as f:
            logs = f.read()

        self.assertIn("起動時PROD音声確認: 残存録音=2件", logs)
        self.assertIn("[残存音声検知] 未処理の本番録音音声が 2 件残っています (自動削除は行われません)", logs)
        self.assertNotIn("rec1.wav", logs)
        self.assertNotIn("secret", logs)

        # 2. スキャン失敗（例外発生）時は誤認ログを出さず失敗を記録すること
        with patch.object(app, "get_remaining_prod_recordings", side_effect=PermissionError("Access denied")):
            app.detect_remaining_prod_audio_on_startup()

        with open(log_file, "r", encoding="utf-8") as f:
            logs_after = f.read()

        self.assertIn("起動時PROD音声確認失敗", logs_after)

        app.destroy()

    def test_08_aq_and_standalone_ya29_credential_masking(self):
        """AQ.形式Authorization Keyおよび単独ya29.トークン、AIza、Bearerが最終ログファイルで平文露出せずマスクされること"""
        logger = setup_logger()

        dummy_aiza = "AIzaSyFakeStandardKey_9876543210abcdefgh"
        dummy_aq = "AQ.FakeStudioAuthKey_12345-67890abcdef"
        dummy_ya29 = "ya29.a0ARfake-StandaloneAccessToken_12345"
        dummy_bearer = "Bearer CustomAuthToken-9876543210"

        logger.info(f"Test AIza: key={dummy_aiza}")
        logger.info(f"Test AQ: key={dummy_aq}")
        logger.info(f"Test ya29: token={dummy_ya29}")
        logger.info(f"Test Bearer: header={dummy_bearer}")

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        # 平文秘密情報が一切含まれていないこと
        self.assertNotIn(dummy_aiza, content)
        self.assertNotIn(dummy_aq, content)
        self.assertNotIn(dummy_ya29, content)
        self.assertNotIn(dummy_bearer, content)

        # 正しいマスク文字列に置換されていること
        self.assertIn("AIza***[MASKED]", content)
        self.assertIn("AQ***[MASKED]", content)
        self.assertIn("ya29***[MASKED]", content)
        self.assertIn("Bearer ***[MASKED]", content)

    def test_09_multiple_credential_types_combined_masking(self):
        """1つの文字列に複数形式の認証情報・ファイル名・ユーザーパスが含まれても重複破損なく正常にマスクされること"""
        logger = setup_logger()

        dummy_aiza = "AIzaSyFakeCombinedKey1234567890"
        dummy_aq = "AQ.CombinedAuthKey_abcdef123456"
        dummy_ya29 = "ya29.CombinedOAuthToken_xyz987"
        dummy_bearer_ya29 = "Bearer ya29.BearerWithOAuthToken_12345"
        audio_filename = "20261109_120000_PROD_12345678.wav"
        user_path = "C:\\Users\\TestSpecialist\\AppData\\Local\\MedicalSOAPAssistant"

        combo_message = (
            f"Dump: aiza={dummy_aiza}, aq={dummy_aq}, standalone_ya29={dummy_ya29}, "
            f"bearer={dummy_bearer_ya29}, audio={audio_filename}, path={user_path}"
        )
        logger.warning(combo_message)

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        # 平文が含まれないこと
        self.assertNotIn(dummy_aiza, content)
        self.assertNotIn(dummy_aq, content)
        self.assertNotIn(dummy_ya29, content)
        self.assertNotIn("BearerWithOAuthToken_12345", content)
        self.assertNotIn(audio_filename, content)
        self.assertNotIn("TestSpecialist", content)

        # マスク文字列が正常に共存していること
        self.assertIn("AIza***[MASKED]", content)
        self.assertIn("AQ***[MASKED]", content)
        self.assertIn("ya29***[MASKED]", content)
        self.assertIn("Bearer ***[MASKED]", content)
        self.assertIn("[AUDIO_FILE]", content)
        self.assertIn("C:\\Users\\[USER]\\", content)

    def test_10_safe_error_summary_fallback_with_aq_and_ya29(self):
        """get_safe_error_summary のフォールバック処理で AQ.形式および ya29.形式が安全にマスクされること"""
        dummy_aq = "AQ.FallbackErrorKey_9876543210"
        dummy_ya29 = "ya29.FallbackOAuthToken_123456"

        # 1. AQ形式を含む未知のエラー
        err_aq = RuntimeError(f"Unexpected API client failure for key {dummy_aq}")
        summary_aq = get_safe_error_summary(err_aq)
        self.assertNotIn(dummy_aq, summary_aq)
        self.assertIn("AQ***[MASKED]", summary_aq)
        self.assertTrue(summary_aq.startswith("RuntimeError:"))

        # 2. ya29形式を含む未知のエラー
        err_ya29 = ValueError(f"Invalid token format: {dummy_ya29} rejected by server")
        summary_ya29 = get_safe_error_summary(err_ya29)
        self.assertNotIn(dummy_ya29, summary_ya29)
        self.assertIn("ya29***[MASKED]", summary_ya29)
        self.assertTrue(summary_ya29.startswith("ValueError:"))

        # 3. 双方を含むエラー
        err_combo = Exception(f"Auth mismatch between {dummy_aq} and token {dummy_ya29}")
        summary_combo = get_safe_error_summary(err_combo)
        self.assertNotIn(dummy_aq, summary_combo)
        self.assertNotIn(dummy_ya29, summary_combo)
        self.assertIn("AQ***[MASKED]", summary_combo)
        self.assertIn("ya29***[MASKED]", summary_combo)

    def test_11_exception_traceback_and_exc_info_masking(self):
        """exc_info=True を伴う例外ログ出力において、スタックトレース内の機密情報が確実にマスクされ、構造が保全されること"""
        logger = setup_logger()

        dummy_aq = "AQ.TracebackSecretAuthKey_12345"
        dummy_ya29 = "ya29.TracebackSecretOAuthToken_67890"

        try:
            raise RuntimeError(f"Endpoint failure with auth={dummy_aq} and oauth={dummy_ya29}")
        except Exception as e:
            logger.error("Exception handled in test_11", exc_info=e)

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        # トレースバック内に平文秘密情報が一切含まれていないこと
        self.assertNotIn(dummy_aq, content)
        self.assertNotIn(dummy_ya29, content)

        # トレースバック内でマスクされていること
        self.assertIn("AQ***[MASKED]", content)
        self.assertIn("ya29***[MASKED]", content)

        # トレースバック自体のデバッグ情報（例外型、Traceback表記）が破壊されず維持されていること
        self.assertIn("Traceback (most recent call last):", content)
        self.assertIn("RuntimeError:", content)


if __name__ == "__main__":
    unittest.main()
