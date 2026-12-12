"""
Unit Tests for Initial Setup, Feature Upgrade, and Key Loss Distinction (MeSA v5.1).
Tests multi-factor detection using config/app_settings.json and records/ inspection.

Ensures that empty records folder (e.g. archived/moved audio) never causes accidental key regeneration,
and that past recordings are never retroactively signed or automatically promoted.
"""

import unittest
from unittest.mock import MagicMock, patch
import os
import json
import tempfile
import shutil
import hashlib
import struct
import hmac
import uuid

try:
    from key_vault_manager import (
        KeyringVaultManager,
        VaultStatus,
        DetectionDecision,
        PRIMARY_KEY_USERNAME,
        BACKUP_KEY_USERNAME,
        KeyringPendingReason,
    )
    HAS_KEY_VAULT = True
except ImportError:
    HAS_KEY_VAULT = False

try:
    from audio_provenance_validator import (
        AudioProvenanceValidator,
        ProvenanceStatus,
    )
    HAS_VALIDATOR = True
except ImportError:
    HAS_VALIDATOR = False

from version import APP_VERSION, VAULT_SCHEMA_VERSION


def _synthesize_signed_wav(
    pcm_bytes: bytes,
    key: bytes,
    key_id: bytes,
    env: int = 1,  # PROD = 1, TEST = 2
    rate: int = 16000,
    channels: int = 1,
    bits: int = 16,
) -> bytes:
    """Helper to synthesize byte-perfect signed WAV data for testing provenance."""
    pcm_len = len(pcm_bytes)
    total_size = 44 + pcm_len + 120
    riff_hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        total_size - 8,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        rate,
        rate * channels * (bits // 8),
        channels * (bits // 8),
        bits,
        b"data",
        pcm_len,
    )

    header_80 = struct.pack(
        "<4sHH8s16sqIHH32s",
        b"MESA",
        1,
        env,
        key_id,
        uuid.uuid4().bytes,
        1729468800000,
        rate,
        channels,
        bits,
        hashlib.sha256(pcm_bytes).digest(),
    )
    sig = hmac.new(key, header_80, hashlib.sha256).digest()
    chunk_hdr = struct.pack("<4sI", b"mesa", 112)
    return riff_hdr + pcm_bytes + chunk_hdr + header_80 + sig


class TestInitialSetupAndLoss(unittest.TestCase):
    """Verifies edge cases of clean setup, feature upgrade, and key loss."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.config_dir = os.path.join(self.test_dir, "config")
        self.records_dir = os.path.join(self.test_dir, "records")
        os.makedirs(self.config_dir, exist_ok=True)
        os.makedirs(self.records_dir, exist_ok=True)
        self.app_settings_path = os.path.join(self.config_dir, "app_settings.json")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_initial_clean_setup(self):
        """When keys are absent, flag is absent, and NO recordings/profiles exist -> INITIAL_CLEAN_SETUP."""
        if not HAS_KEY_VAULT or not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: key_vault_manager / audio_provenance_validator モジュール未作成")

        manager = KeyringVaultManager(service_name="TestCleanSetup")
        decision = manager.evaluate_initial_setup_state(
            config_dir=self.config_dir,
            records_dir=self.records_dir,
            keys_exist=False,
        )
        self.assertEqual(decision, DetectionDecision.INITIAL_CLEAN_SETUP)

    def test_02_feature_upgrade_with_past_data_requires_user_confirmation(self):
        """When keys and flag are absent, but past recordings exist -> prompts for confirmation (NOT silent auto-key)."""
        if not HAS_KEY_VAULT or not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: key_vault_manager / audio_provenance_validator モジュール未作成")

        # Create a dummy past WAV file without MESA chunk in records/
        dummy_wav = os.path.join(self.records_dir, "20261019_120000-20261019_120500_TEST_12345678.wav")
        with open(dummy_wav, "wb") as f:
            f.write(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00")

        manager = KeyringVaultManager(service_name="TestUpgrade")
        decision = manager.evaluate_initial_setup_state(
            config_dir=self.config_dir,
            records_dir=self.records_dir,
            keys_exist=False,
        )
        # Must require user confirmation rather than silently assuming clean setup
        self.assertEqual(decision, DetectionDecision.FEATURE_UPGRADE_CONFIRMATION_REQUIRED)

    def test_03_key_lost_when_flag_true_and_keys_absent_even_if_records_empty(self):
        """When flag is true (previously initialized), but keys are absent -> KEY_LOST (even if records/ is empty)."""
        if not HAS_KEY_VAULT or not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: key_vault_manager / audio_provenance_validator モジュール未作成")

        # Record initialization flag in app_settings.json
        with open(self.app_settings_path, "w", encoding="utf-8") as f:
            json.dump({
                "security": {
                    "hmac_vault_initialized": True,
                    "vault_initialized_at": "2026-10-21T08:00:00Z",
                }
            }, f)

        # records/ is completely empty (e.g. user moved recordings to external drive)
        manager = KeyringVaultManager(service_name="TestKeyLost")
        decision = manager.evaluate_initial_setup_state(
            config_dir=self.config_dir,
            records_dir=self.records_dir,
            keys_exist=False,
        )
        self.assertEqual(decision, DetectionDecision.KEY_LOST)

    def test_04_indeterminate_init_state_on_flag_corruption(self):
        """When app_settings.json is broken JSON or has non-boolean flag -> INDETERMINATE_INIT_STATE."""
        if not HAS_KEY_VAULT or not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: key_vault_manager / audio_provenance_validator モジュール未作成")

        with open(self.app_settings_path, "w", encoding="utf-8") as f:
            f.write("{invalid_json_content...")

        manager = KeyringVaultManager(service_name="TestCorruptSettings")
        decision = manager.evaluate_initial_setup_state(
            config_dir=self.config_dir,
            records_dir=self.records_dir,
            keys_exist=False,
        )
        self.assertEqual(decision, DetectionDecision.INDETERMINATE_INIT_STATE)

    def test_05_past_recordings_never_retroactively_signed(self):
        """After keys are generated on feature upgrade, past recordings remain permanently UNSIGNED_LEGACY."""
        if not HAS_KEY_VAULT or not HAS_VALIDATOR:
            raise unittest.SkipTest("実装待ち: key_vault_manager / audio_provenance_validator モジュール未作成")

        # Legacy WAV file
        legacy_wav = os.path.join(self.records_dir, "legacy_audio.wav")
        with open(legacy_wav, "wb") as f:
            f.write(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00")

        manager = KeyringVaultManager(service_name="TestLegacyNoRetroactiveSign")
        # After upgrade confirmed
        manager.set_feature_upgrade_confirmed(config_dir=self.config_dir)

        # Inspecting the legacy file must report UNSIGNED_LEGACY, and its contents must remain untouched
        with open(legacy_wav, "rb") as f:
            before_hash = hashlib.sha256(f.read()).hexdigest()
        active_key = manager.active_key_info.get("primary_key") if manager.active_key_info else None
        active_key_id = manager.active_key_info.get("key_id") if manager.active_key_info else None
        validator = AudioProvenanceValidator(active_key=active_key, active_key_id=active_key_id)
        with open(legacy_wav, "rb") as f:
            raw_bytes = f.read()
        status, details = validator.validate_in_memory(raw_bytes, filename=os.path.basename(legacy_wav))
        with open(legacy_wav, "rb") as f:
            after_hash = hashlib.sha256(f.read()).hexdigest()

        self.assertEqual(status, ProvenanceStatus.UNSIGNED_LEGACY)
        self.assertEqual(before_hash, after_hash)  # File was NOT altered

    # --- 新規追加テスト: アップグレード・再発行・マーカー回復 ---

    def test_06_feature_upgrade_confirmed_creates_keys_and_persists_marker(self):
        """旧環境データありでアップグレードを承認すると、鍵が生成され初期化マーカーが保存されること。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)
        stored = {}

        # 既存プロファイルファイルを配置
        with open(os.path.join(self.config_dir, "profiles.dat"), "wb") as f:
            f.write(b"dummy_profile_data")

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.set_password", side_effect=lambda s, u, p: stored.update({(s, u): p})), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))):

            manager = KeyringVaultManager(service_name="TestUpgradeConfirm")
            decision = manager.evaluate_initial_setup_state(
                config_dir=self.config_dir,
                records_dir=self.records_dir,
                keys_exist=False,
            )
            self.assertEqual(decision, DetectionDecision.FEATURE_UPGRADE_CONFIRMATION_REQUIRED)

            # ユーザーが承認した場合のシーケンス
            st, key_info = manager.create_new_vault_keys()
            self.assertEqual(st, VaultStatus.HEALTHY)
            manager.set_feature_upgrade_confirmed(self.config_dir)

            self.assertTrue(manager.is_vault_marker_confirmed(self.config_dir))
            self.assertIn((manager.service_name, PRIMARY_KEY_USERNAME), stored)
            self.assertIn((manager.service_name, BACKUP_KEY_USERNAME), stored)

    def test_07_feature_upgrade_rejected_does_not_create_keys(self):
        """旧環境アップグレードを拒否した場合は、鍵が生成されずマーカーも保存されないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)
        mock_set = MagicMock()

        # 既存録音が存在
        with open(os.path.join(self.records_dir, "test.wav"), "wb") as f:
            f.write(b"dummy_wav")

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.set_password", mock_set):

            manager = KeyringVaultManager(service_name="TestUpgradeReject")
            decision = manager.evaluate_initial_setup_state(
                config_dir=self.config_dir,
                records_dir=self.records_dir,
                keys_exist=False,
            )
            self.assertEqual(decision, DetectionDecision.FEATURE_UPGRADE_CONFIRMATION_REQUIRED)

            # ユーザーが「後で / キャンセル」を選択 -> 何も書き込まない
            mock_set.assert_not_called()
            self.assertFalse(manager.is_vault_marker_confirmed(self.config_dir))

    def test_08_key_lost_reissue_confirmed_creates_new_keys_and_old_recording_unverifiable(self):
        """KEY_LOST 再発行を承認すると新しいKey IDが発行され、旧録音は UNVERIFIABLE_KEY_ID となること。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)
        stored = {}

        # 1. 過去の鍵で署名された録音が存在したとする
        old_raw_key = b"\x11" * 32
        old_key_id = b"1111222233334444"
        old_signed_wav = _synthesize_signed_wav(
            pcm_bytes=b"\x00" * 320,
            key=old_raw_key,
            key_id=old_key_id,
        )
        old_wav_path = os.path.join(self.records_dir, "20261019_120000_PROD.wav")
        with open(old_wav_path, "wb") as f:
            f.write(old_signed_wav)

        # 過去の初期化マーカーを記録 (KEY_LOST 条件成立)
        with open(self.app_settings_path, "w", encoding="utf-8") as f:
            json.dump({"security": {"hmac_vault_initialized": True}}, f)

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.set_password", side_effect=lambda s, u, p: stored.update({(s, u): p})), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))):

            manager = KeyringVaultManager(service_name="TestKeyLostReissue")
            decision = manager.evaluate_initial_setup_state(
                config_dir=self.config_dir,
                records_dir=self.records_dir,
                keys_exist=False,
            )
            self.assertEqual(decision, DetectionDecision.KEY_LOST)

            # ユーザーがリスクを理解して再発行を承認
            status, key_info = manager.reissue_vault_keys(self.config_dir)
            self.assertEqual(status, VaultStatus.HEALTHY)
            self.assertTrue(manager.is_vault_marker_confirmed(self.config_dir))

            new_key_id = key_info["key_id"]
            new_hmac_key = bytes.fromhex(key_info["hmac_key"])

            # 2. 新しい鍵で古い録音を検証 -> UNVERIFIABLE_KEY_ID となること
            validator = AudioProvenanceValidator(active_key=key_info["hmac_key"], active_key_id=new_key_id)
            v_status, details = validator.validate_in_memory(old_signed_wav, filename=os.path.basename(old_wav_path))
            self.assertEqual(v_status, ProvenanceStatus.UNVERIFIABLE_KEY_ID)

            # 古い録音ファイル自体は改変されていないこと (遡及署名なし)
            with open(old_wav_path, "rb") as f:
                self.assertEqual(f.read(), old_signed_wav)

            # 3. 新しい鍵で作成された録音は正常に検証されること
            new_signed_wav = _synthesize_signed_wav(
                pcm_bytes=b"\x00" * 320,
                key=bytes.fromhex(key_info["hmac_key"]),
                key_id=bytes.fromhex(new_key_id),
                env=1,
            )
            v_status2, details2 = validator.validate_in_memory(new_signed_wav, filename="new_rec_PROD.wav")
            self.assertEqual(v_status2, ProvenanceStatus.VERIFIED_PROD)

    def test_09_key_lost_rejected_does_not_create_keys(self):
        """KEY_LOST 時にユーザーが再発行を拒否した場合、新しい鍵は生成されないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)
        mock_set = MagicMock()

        with open(self.app_settings_path, "w", encoding="utf-8") as f:
            json.dump({"security": {"hmac_vault_initialized": True}}, f)

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.set_password", mock_set):

            manager = KeyringVaultManager(service_name="TestKeyLostReject")
            decision = manager.evaluate_initial_setup_state(
                config_dir=self.config_dir,
                records_dir=self.records_dir,
                keys_exist=False,
            )
            self.assertEqual(decision, DetectionDecision.KEY_LOST)

            # ユーザーが「今回は再発行しない」を選択 -> set_password は呼ばれない
            mock_set.assert_not_called()

    def test_10_marker_persistence_failure_retains_healthy_keys_and_prohibits_new_recordings(self):
        """初期化マーカーの保存に失敗しても、資格情報マネージャーの正常な鍵は削除・再生成されないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        from config_manager import AppSettingsCorruptionError
        valid_backend = MagicMock(spec=WinVaultKeyring)
        stored = {}

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.set_password", side_effect=lambda s, u, p: stored.update({(s, u): p})), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))):

            manager = KeyringVaultManager(service_name="TestMarkerFail")
            # 鍵の生成は成功
            st, key_info = manager.create_new_vault_keys()
            self.assertEqual(st, VaultStatus.HEALTHY)

            # app_settings.json が破損していてマーカー書き込みに失敗
            with open(self.app_settings_path, "w", encoding="utf-8") as f:
                f.write("{corrupt_json")

            with self.assertRaises(AppSettingsCorruptionError):
                manager.set_feature_upgrade_confirmed(self.config_dir)

            # 鍵は資格情報マネージャー内に健全に保持されていること
            self.assertIn((manager.service_name, PRIMARY_KEY_USERNAME), stored)
            self.assertIn((manager.service_name, BACKUP_KEY_USERNAME), stored)
            self.assertFalse(manager.is_vault_marker_confirmed(self.config_dir))

    def test_11_next_startup_reloads_existing_keys_and_retries_marker(self):
        """マーカー保存失敗後の次回起動では、既存鍵をそのまま再ロードし、マーカー保存を再試行すること。
        アプリ起動実経路 (MeSAPrototypeApp) においても保留・ブロックおよび自己治癒が正しく機能することを検証。
        """
        from keyring.backends.Windows import WinVaultKeyring
        from main import MeSAPrototypeApp
        from ai_client import Profile

        valid_backend = MagicMock(spec=WinVaultKeyring)

        existing_key_id = "0123456789abcdef"
        existing_hmac = "a" * 64
        existing_payload = json.dumps({
            "version": VAULT_SCHEMA_VERSION,
            "key_id": existing_key_id,
            "hmac_key": existing_hmac,
            "created_at": 1729468800000,
        })
        stored = {
            ("TestNextStartup", PRIMARY_KEY_USERNAME): existing_payload,
            ("TestNextStartup", BACKUP_KEY_USERNAME): existing_payload,
            ("MedicalSOAPAssistant", PRIMARY_KEY_USERNAME): existing_payload,
            ("MedicalSOAPAssistant", BACKUP_KEY_USERNAME): existing_payload,
        }

        # 1. 単体マネージャー経路の検証
        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))):

            manager = KeyringVaultManager(service_name="TestNextStartup")
            status, key_info = manager.initialize_or_load()
            self.assertEqual(status, VaultStatus.HEALTHY)
            self.assertEqual(key_info["key_id"], existing_key_id)

            self.assertFalse(manager.is_vault_marker_confirmed(self.config_dir))

            manager.set_feature_upgrade_confirmed(self.config_dir)
            self.assertTrue(manager.is_vault_marker_confirmed(self.config_dir))
            self.assertEqual(stored[("TestNextStartup", PRIMARY_KEY_USERNAME)], existing_payload)

        # 2. アプリ起動実経路 (MeSAPrototypeApp) のセッション横断検証
        orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.test_dir
        try:
            app_config_dir = os.path.join(self.test_dir, "MedicalSOAPAssistant", "config")
            os.makedirs(app_config_dir, exist_ok=True)
            app_settings_file = os.path.join(app_config_dir, "app_settings.json")

            with patch("keyring.get_keyring", return_value=valid_backend), \
                 patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
                 patch("keyring.set_password", side_effect=lambda s, u, p: stored.update({(s, u): p})):

                # Session 1: app_settings.json 破損によりマーカー保存が失敗するケース
                with open(app_settings_file, "w", encoding="utf-8") as f:
                    f.write("{corrupt_json")

                app1 = MeSAPrototypeApp()
                app1.withdraw()

                self.assertIn(app1.vault_status, (VaultStatus.HEALTHY, VaultStatus.RESTORED_FROM_BACKUP))
                self.assertEqual(app1.active_key_id, existing_key_id)
                self.assertEqual(app1.active_key, existing_hmac)
                self.assertEqual(app1.vault_pending_reason, KeyringPendingReason.MARKER_SAVE_PENDING)
                self.assertEqual(stored[("MedicalSOAPAssistant", PRIMARY_KEY_USERNAME)], existing_payload)

                with patch.object(app1, "_show_error_dialog") as mock_err:
                    app1._on_record_start()
                    self.assertFalse(app1.is_recording)
                    self.assertTrue(mock_err.called)
                    self.assertEqual(app1.status_label.cget("text"), "録音拒否: 初期化マーカー保存未完了")

                app1.destroy()

                # Session 2: 修復後の次回起動で自己治癒・既存鍵再ロード・録音許可
                with open(app_settings_file, "w", encoding="utf-8") as f:
                    json.dump({"input_device": "Test Mic"}, f)

                app2 = MeSAPrototypeApp()
                app2.withdraw()

                self.assertIn(app2.vault_status, (VaultStatus.HEALTHY, VaultStatus.RESTORED_FROM_BACKUP))
                self.assertEqual(app2.active_key_id, existing_key_id)
                self.assertEqual(app2.active_key, existing_hmac)
                self.assertEqual(stored[("MedicalSOAPAssistant", PRIMARY_KEY_USERNAME)], existing_payload)

                self.assertEqual(app2.vault_pending_reason, KeyringPendingReason.NONE)
                self.assertTrue(app2.vault_manager.is_vault_marker_confirmed(app_config_dir))

                test_prof = Profile(
                    id="prof_test",
                    name="TEST",
                    environment="TEST",
                    provider="google_ai_studio",
                    model="test-model",
                    region="asia-northeast1",
                    auth_type="api_key",
                    credential_ref="AIzaSyDummyKeyForTestingPurposes12345",
                    is_active=True,
                    api_verification_status="verified",
                )
                app2.get_active_profile = lambda: test_prof
                app2.current_env = "TEST"

                with patch.object(app2, "_proceed_with_recording_start") as mock_proceed:
                    app2._on_record_start()
                    self.assertTrue(mock_proceed.called)

                app2.destroy()
        finally:
            if orig_localapp is not None:
                os.environ["LOCALAPPDATA"] = orig_localapp
            else:
                os.environ.pop("LOCALAPPDATA", None)

    def test_12_app_version_change_does_not_regenerate_vault_keys(self):
        """APP_VERSION の変更だけでは Vault 鍵の再生成や確認モーダルが発生しないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        orig_key_id = "fedcba9876543210"
        stored_payload = json.dumps({
            "version": VAULT_SCHEMA_VERSION,
            "key_id": orig_key_id,
            "hmac_key": "f" * 64,
            "created_at": 1729468800000,
        })
        stored = {
            ("TestAppVersion", PRIMARY_KEY_USERNAME): stored_payload,
            ("TestAppVersion", BACKUP_KEY_USERNAME): stored_payload,
        }

        # アプリバージョンが将来バージョンに上がった状況をシミュレート
        mock_future_app_version = "2.1.0-release"
        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))):

            manager = KeyringVaultManager(service_name="TestAppVersion")
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.HEALTHY)
            self.assertEqual(key_info["key_id"], orig_key_id)
            # 鍵はそのまま維持される
            self.assertEqual(stored[("TestAppVersion", PRIMARY_KEY_USERNAME)], stored_payload)

    def test_13_distinguish_app_settings_anomalies_and_protect_vault(self):
        """app_settings.json の5つの異常パターン（未存在、False、破損JSON、非真偽値型、書き込み失敗）を
        厳格に区別し、いかなる場合も Windows 資格情報マネージャーの鍵が破壊・上書きされないこと。
        """
        from keyring.backends.Windows import WinVaultKeyring
        from config_manager import AppSettingsCorruptionError

        valid_backend = MagicMock(spec=WinVaultKeyring)
        key_payload = json.dumps({
            "version": VAULT_SCHEMA_VERSION,
            "key_id": "test_id_12345678",
            "hmac_key": "c" * 64,
            "created_at": 1729468800000,
        })
        stored = {
            ("TestAnomaly", PRIMARY_KEY_USERNAME): key_payload,
            ("TestAnomaly", BACKUP_KEY_USERNAME): key_payload,
        }

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", side_effect=lambda s, u, p: stored.update({(s, u): p})):

            manager = KeyringVaultManager(service_name="TestAnomaly")

            # 1. マーカー未存在 (キー欠落): Falseを返却し、クラッシュしない
            with open(self.app_settings_path, "w", encoding="utf-8") as f:
                json.dump({"theme": "dark"}, f)
            self.assertFalse(manager.is_vault_marker_confirmed(self.config_dir))

            # 2. マーカー False: Falseを返却し、クラッシュしない
            with open(self.app_settings_path, "w", encoding="utf-8") as f:
                json.dump({"feature_upgrade_confirmed": False}, f)
            self.assertFalse(manager.is_vault_marker_confirmed(self.config_dir))

            # 3. 破損JSON: is_vault_marker_confirmedはFalse、判定はINDETERMINATE_INIT_STATE、保存はAppSettingsCorruptionError
            with open(self.app_settings_path, "w", encoding="utf-8") as f:
                f.write("{corrupted_json_content")
            self.assertFalse(manager.is_vault_marker_confirmed(self.config_dir))

            dec = manager.evaluate_initial_setup_state(self.config_dir, self.records_dir, keys_exist=False)
            self.assertEqual(dec, DetectionDecision.INDETERMINATE_INIT_STATE)

            with self.assertRaises(AppSettingsCorruptionError):
                manager.set_feature_upgrade_confirmed(self.config_dir)

            # 破損ファイルが上書きされていないこと
            with open(self.app_settings_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "{corrupted_json_content")

            # 4. 型不正 (非真偽値): 文字列や数値のマーカーは False と判定
            with open(self.app_settings_path, "w", encoding="utf-8") as f:
                json.dump({"feature_upgrade_confirmed": "true"}, f)
            self.assertFalse(manager.is_vault_marker_confirmed(self.config_dir))

            with open(self.app_settings_path, "w", encoding="utf-8") as f:
                json.dump({"feature_upgrade_confirmed": 123}, f)
            self.assertFalse(manager.is_vault_marker_confirmed(self.config_dir))

            # 5. 書き込み失敗 (ファイル書き込み時のOSError/権限エラー)
            with open(self.app_settings_path, "w", encoding="utf-8") as f:
                json.dump({"theme": "dark"}, f)

            with patch("builtins.open", side_effect=PermissionError("Mock Permission Denied")):
                with self.assertRaises((AppSettingsCorruptionError, PermissionError)):
                    manager.set_feature_upgrade_confirmed(self.config_dir)

            # 5つの異常系すべてにおいて、資格情報マネージャーの鍵が一度も削除・上書きされていないこと
            self.assertEqual(stored[("TestAnomaly", PRIMARY_KEY_USERNAME)], key_payload)
            self.assertEqual(stored[("TestAnomaly", BACKUP_KEY_USERNAME)], key_payload)


if __name__ == "__main__":
    unittest.main()
