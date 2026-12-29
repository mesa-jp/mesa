"""
tests/test_hardening_round3.py
Hardening Round 3 回帰テストスイート:
- audio_processor.py (一時ファイル削除リトライ/警告サニタイズ、入力サイズ上限、FFmpeg -nostdin/DEVNULL/abspath/stderrサニタイズ、早期return error_code と main.py ALLOWED_CODES 整合、汎用タイムアウト文言、DEFAULT_SYSTEM_INSTRUCTION)
- audio_provenance_validator.py (fmtチャンク厳格検証、data〜mesa隣接一致検証、PCM内 "mesa" 誤検知回避、current_env Fail-Closed)
- storage_utils.py (os.replace 短時間リトライ、読み取り専用一時ファイル削除時の chmod、allow_nan=False、ログパスのサニタイズ・ロガー名整合)
"""

import ast
import logging
import os
import shutil
import stat
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

import app_paths
import storage_utils
from audio_processor import (
    DEFAULT_SYSTEM_INSTRUCTION,
    MAX_INPUT_AUDIO_FILE_BYTES,
    AudioConversionError,
    AudioProcessor,
    _remove_temp_file_safe,
)
from audio_provenance_validator import (
    MESA_TOTAL_CHUNK_LEN,
    AudioProvenanceValidator,
    ProvenanceStatus,
)
from safe_wave_writer import SafeWaveWriter


def _extract_allowed_codes_from_main() -> set[str]:
    main_path = Path(__file__).resolve().parent.parent / "main.py"
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "ALLOWED_CODES":
                    return set(ast.literal_eval(node.value))
    raise AssertionError("ALLOWED_CODES not found in main.py")


def _build_wav_bytes(
    pcm: bytes,
    *,
    fmt_chunk_size: int = 16,
    audio_format: int = 1,
    channels: int = 1,
    samplerate: int = 16000,
    bitspersample: int = 16,
) -> bytes:
    block_align = max(channels, 1) * (bitspersample // 8)
    byte_rate = samplerate * block_align
    data_size = len(pcm)
    riff_size = 36 + data_size
    header = (
        b"RIFF"
        + struct.pack("<I", riff_size)
        + b"WAVE"
        + b"fmt "
        + struct.pack("<I", fmt_chunk_size)
        + struct.pack("<HHIIHH", audio_format, channels, samplerate, byte_rate, block_align, bitspersample)
        + b"data"
        + struct.pack("<I", data_size)
    )
    return header + pcm


class TestAudioProcessorHardeningRound3(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r3_ap_")
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir
        self.mock_client = MagicMock()
        self.mock_client.profile.model = "gemini-3.8-flash"
        self.processor = AudioProcessor(self.mock_client)
        self.dummy_key = b"\x11" * 32
        self.dummy_key_id = b"\x22" * 8
        self.validator = AudioProvenanceValidator(self.dummy_key, self.dummy_key_id)

    def tearDown(self):
        if self.orig_localapp is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _create_signed_wav(self, filename: str = "20261220_100000-20261220_100005_TEST_00112233.wav") -> str:
        wav_path = os.path.join(self.temp_dir, filename)
        writer = SafeWaveWriter(wav_path, channels=1, samplerate=16000, sampwidth=2)
        writer.write_frames(b"\x00\x00" * 1600)
        writer.close(
            env="TEST",
            key_info={"hmac_key": self.dummy_key, "key_id": self.dummy_key_id},
        )
        return wav_path

    def test_remove_temp_file_safe_retries_and_succeeds(self):
        tmp_path = os.path.join(self.temp_dir, "locked_temp.ogg")
        with open(tmp_path, "wb") as f:
            f.write(b"OggS")

        real_remove = os.remove
        calls = {"n": 0}

        def flaky_remove(path):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("temporary lock")
            return real_remove(path)

        with patch("audio_processor.os.remove", side_effect=flaky_remove), patch(
            "audio_processor.time.sleep"
        ) as mock_sleep:
            ok = _remove_temp_file_safe(tmp_path)

        self.assertTrue(ok)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(mock_sleep.call_count, 2)
        self.assertFalse(os.path.exists(tmp_path))

    def test_remove_temp_file_safe_logs_sanitized_warning_on_persistent_failure(self):
        tmp_path = os.path.join(self.temp_dir, "stuck_temp.ogg")
        with open(tmp_path, "wb") as f:
            f.write(b"OggS")

        fake_logger = MagicMock()
        err = PermissionError(r"Access denied: C:\Users\DoctorTanaka\AppData\Local\MedicalSOAPAssistant\temp\stuck_temp.ogg")
        with patch("audio_processor.os.remove", side_effect=err), patch(
            "audio_processor.time.sleep"
        ), patch("audio_processor._get_logger", return_value=fake_logger):
            ok = _remove_temp_file_safe(tmp_path, max_attempts=3)

        self.assertFalse(ok)
        fake_logger.warning.assert_called_once()
        warn_msg = fake_logger.warning.call_args[0][0]
        self.assertNotIn("DoctorTanaka", warn_msg)

    def test_input_file_size_cap_rejects_before_read(self):
        wav_path = self._create_signed_wav()
        with patch("audio_processor.os.path.getsize", return_value=MAX_INPUT_AUDIO_FILE_BYTES + 1), patch(
            "builtins.open", side_effect=AssertionError("open() should not be called when size exceeds cap")
        ):
            res = self.processor.process_audio(
                wav_path,
                validator=self.validator,
                current_env="TEST",
            )

        self.assertFalse(res["success"])
        self.assertEqual(res["error_code"], "SIZE_EXCEEDED")
        self.assertTrue(res["source_retained"])

    def test_ffmpeg_uses_nostdin_devnull_abspath_and_sanitizes_stderr(self):
        import io
        ext_path = os.path.join(self.temp_dir, "sample.m4a")
        with open(ext_path, "wb") as f:
            f.write(b"fake-m4a")

        fake_proc = MagicMock()
        fake_proc.stdout = io.BytesIO(b"")
        fake_proc.stderr = io.BytesIO(
            rb"Error opening C:\Users\AliceSmith\Desktop\sample.m4a: invalid data"
        )
        fake_proc.returncode = 1
        fake_proc.poll.return_value = 1
        fake_proc.wait.return_value = 1

        with patch("audio_processor.shutil.which", return_value="ffmpeg"), patch(
            "audio_processor.subprocess.Popen", return_value=fake_proc
        ) as mock_popen:
            with self.assertRaises(AudioConversionError) as ctx:
                self.processor._decode_external_to_pcm_in_memory(ext_path, is_external=True)

        called_cmd = mock_popen.call_args[0][0]
        called_kwargs = mock_popen.call_args[1]
        self.assertIn("-nostdin", called_cmd)
        self.assertIn("pipe:1", called_cmd)
        self.assertEqual(called_cmd[called_cmd.index("-i") + 1], os.path.abspath(ext_path))
        self.assertIs(called_kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertNotIn("AliceSmith", str(ctx.exception))

    def test_early_return_error_codes_match_main_allowed_codes(self):
        allowed_codes = _extract_allowed_codes_from_main()
        wav_path = self._create_signed_wav()

        missing_res = self.processor.process_audio(os.path.join(self.temp_dir, "nope.wav"), validator=self.validator)
        env_res = self.processor.process_audio(wav_path, validator=self.validator, current_env="STAGING")
        val_none_res = self.processor.process_audio(wav_path, validator=None, current_env="TEST")
        bad_val_res = self.processor.process_audio(wav_path, validator=object(), current_env="TEST")

        exc_val = MagicMock()
        exc_val.validate_in_memory.side_effect = RuntimeError(r"fail C:\Users\BobJones\secret.wav")
        exc_val.is_transmission_permitted.return_value = True
        val_exc_res = self.processor.process_audio(wav_path, validator=exc_val, current_env="TEST")
        self.assertNotIn("BobJones", val_exc_res["detail"])

        bad_tuple_val = MagicMock()
        bad_tuple_val.validate_in_memory.return_value = ("only-one",)
        bad_tuple_val.is_transmission_permitted.return_value = True
        bad_tuple_res = self.processor.process_audio(wav_path, validator=bad_tuple_val, current_env="TEST")

        bad_status_val = MagicMock()
        bad_status_val.validate_in_memory.return_value = ("NOT_AN_ENUM", {})
        bad_status_val.is_transmission_permitted.return_value = True
        bad_status_res = self.processor.process_audio(wav_path, validator=bad_status_val, current_env="TEST")

        bad_details_val = MagicMock()
        bad_details_val.validate_in_memory.return_value = (ProvenanceStatus.VERIFIED_TEST, "not-a-dict")
        bad_details_val.is_transmission_permitted.return_value = True
        bad_details_res = self.processor.process_audio(wav_path, validator=bad_details_val, current_env="TEST")

        perm_exc_val = MagicMock()
        perm_exc_val.validate_in_memory.return_value = (ProvenanceStatus.VERIFIED_TEST, {"verified_pcm": b"\x00\x00", "samplerate": 16000, "channels": 1})
        perm_exc_val.is_transmission_permitted.side_effect = RuntimeError(r"denied C:\Users\CarolLee\x.wav")
        perm_exc_res = self.processor.process_audio(wav_path, validator=perm_exc_val, current_env="TEST")
        self.assertNotIn("CarolLee", perm_exc_res["detail"])

        deny_val = MagicMock()
        deny_val.validate_in_memory.return_value = (ProvenanceStatus.TAMPERED, {"reason": "bad"})
        deny_val.is_transmission_permitted.return_value = False
        deny_res = self.processor.process_audio(wav_path, validator=deny_val, current_env="TEST")

        bad_pcm_val = MagicMock()
        bad_pcm_val.validate_in_memory.return_value = (ProvenanceStatus.VERIFIED_TEST, {"verified_pcm": b"", "samplerate": 16000, "channels": 1})
        bad_pcm_val.is_transmission_permitted.return_value = True
        bad_pcm_res = self.processor.process_audio(wav_path, validator=bad_pcm_val, current_env="TEST")

        missing_pcm_val = MagicMock()
        missing_pcm_val.validate_in_memory.return_value = (ProvenanceStatus.VERIFIED_TEST, {})
        missing_pcm_val.is_transmission_permitted.return_value = True
        missing_pcm_res = self.processor.process_audio(wav_path, validator=missing_pcm_val, current_env="TEST")

        ext_denied_path = os.path.join(self.temp_dir, "external_denied.wav")
        with open(ext_denied_path, "wb") as f:
            f.write(_build_wav_bytes(b"\x00\x00" * 100))
        ext_denied_val = MagicMock()
        ext_denied_val.validate_in_memory.return_value = (ProvenanceStatus.UNSIGNED_UNKNOWN, {})
        ext_denied_val.is_transmission_permitted.return_value = True
        ext_denied_res = self.processor.process_audio(
            ext_denied_path, is_external=True, validator=ext_denied_val, current_env="TEST", user_consented=False
        )

        expected_pairs = [
            (missing_res, "FILE_NOT_FOUND"),
            (env_res, "INVALID_ENVIRONMENT"),
            (val_none_res, "VALIDATOR_MISSING"),
            (bad_val_res, "INVALID_VALIDATOR"),
            (val_exc_res, "VALIDATION_EXCEPTION"),
            (bad_tuple_res, "INVALID_VALIDATION_RESULT"),
            (bad_status_res, "UNKNOWN_STATUS"),
            (bad_details_res, "INVALID_DETAILS"),
            (perm_exc_res, "PERMISSION_CHECK_EXCEPTION"),
            (deny_res, "PROVENANCE_REJECTED"),
            (bad_pcm_res, "INVALID_PCM_PAYLOAD"),
            (missing_pcm_res, "PCM_PAYLOAD_MISSING"),
            (ext_denied_res, "COMPRESSION_DENIED"),
        ]
        for res, code in expected_pairs:
            self.assertFalse(res["success"])
            self.assertEqual(res.get("error_code"), code)
            self.assertIn(code, allowed_codes)

    def test_timeout_message_is_generic_and_system_instruction_constant_exported(self):
        wav_path = self._create_signed_wav()
        with patch("audio_processor.run_gemini_audio_inference", side_effect=httpx.ReadTimeout("timeout")):
            res = self.processor.process_audio(wav_path, validator=self.validator, current_env="TEST")
        self.assertEqual(res["error_code"], "TIMEOUT")
        self.assertNotIn("5分", res["detail"])
        self.assertIn("絶対遵守事項", DEFAULT_SYSTEM_INSTRUCTION)


class TestProvenanceValidatorHardeningRound3(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r3_prov_")
        self.key = b"\x33" * 32
        self.key_id = b"\x44" * 8
        self.validator = AudioProvenanceValidator(self.key, self.key_id)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _signed_bytes(self, env: str = "PROD") -> tuple[bytes, int]:
        wav_path = os.path.join(self.temp_dir, f"signed_{env}.wav")
        pcm = b"\x01\x00" * 800
        writer = SafeWaveWriter(wav_path, channels=1, samplerate=16000, sampwidth=2)
        writer.write_frames(pcm)
        writer.close(env=env, key_info={"hmac_key": self.key, "key_id": self.key_id})
        return Path(wav_path).read_bytes(), len(pcm)

    def test_extra_bytes_between_data_and_mesa_detected_as_tampered(self):
        raw, pcm_len = self._signed_bytes("PROD")
        self.assertEqual(len(raw), 44 + pcm_len + MESA_TOTAL_CHUNK_LEN)
        injected = raw[: 44 + pcm_len] + b"\x00\x00" + raw[44 + pcm_len :]

        status, details = self.validator.validate_in_memory(injected, filename="signed_PROD.wav")
        self.assertEqual(status, ProvenanceStatus.TAMPERED)
        self.assertIn("余剰バイト", details.get("reason", ""))

    def test_mesa_bytes_inside_unsigned_pcm_are_not_false_positive_tampered(self):
        pcm = b"\x00\x00" * 100 + b"mesa" + b"\x00\x00" * 100
        raw = _build_wav_bytes(pcm)
        status, _ = self.validator.validate_in_memory(raw, filename="external_sample.wav", is_external=True)
        self.assertEqual(status, ProvenanceStatus.UNSIGNED_UNKNOWN)

        status_int, _ = self.validator.validate_in_memory(raw, filename="plain_sample.wav", is_external=False)
        self.assertEqual(status_int, ProvenanceStatus.UNSIGNED_UNKNOWN)

    def test_invalid_fmt_chunk_size_channels_samplerate_rejected(self):
        pcm = b"\x00\x00" * 100
        bad_cases = [
            _build_wav_bytes(pcm, fmt_chunk_size=18),
            _build_wav_bytes(pcm, channels=0),
            _build_wav_bytes(pcm, channels=3),
            _build_wav_bytes(pcm, samplerate=0),
        ]
        for raw in bad_cases:
            status, _ = self.validator.validate_in_memory(raw, filename="bad.wav", is_external=False)
            self.assertEqual(status, ProvenanceStatus.INVALID_WAV)

    def test_unknown_empty_or_none_env_fail_closed(self):
        for bad_env in (None, "", "   ", "STAGING", "PRODUCTION_EXTRA", "TESTING", "UNKNOWN"):
            for status in (
                ProvenanceStatus.VERIFIED_PROD,
                ProvenanceStatus.VERIFIED_TEST,
                ProvenanceStatus.UNSIGNED_UNKNOWN,
                ProvenanceStatus.UNSIGNED_LEGACY,
                ProvenanceStatus.UNSIGNED_FAULT_RECORDING,
            ):
                self.assertFalse(
                    self.validator.is_transmission_permitted(status, current_env=bad_env, user_consented=True),
                    msg=f"Expected False for env={bad_env!r}, status={status}",
                )
                self.assertFalse(
                    self.validator.requires_user_consent(status, current_env=bad_env),
                    msg=f"Expected False consent for env={bad_env!r}, status={status}",
                )


class TestStorageUtilsHardeningRound3(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r3_storage_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_os_replace_retries_on_transient_permission_error(self):
        target = os.path.join(self.temp_dir, "settings.json")
        storage_utils.atomic_write_text(target, "OLD")

        real_replace = os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError(5, "Access denied")
            return real_replace(src, dst)

        with patch("storage_utils.os.replace", side_effect=flaky_replace), patch(
            "storage_utils.time.sleep"
        ) as mock_sleep:
            storage_utils.atomic_write_text(target, "NEW")

        self.assertEqual(calls["n"], 3)
        self.assertEqual(mock_sleep.call_count, 2)
        self.assertEqual(Path(target).read_text(encoding="utf-8"), "NEW")

    def test_cleanup_retries_with_chmod_for_readonly_temp_file(self):
        target = os.path.join(self.temp_dir, "ro_test.txt")
        created_tmps = []
        real_remove = os.remove

        def fail_replace_after_readonly(src, dst):
            created_tmps.append(src)
            os.chmod(src, stat.S_IREAD)
            raise OSError("forced replace failure")

        calls = {"chmod": 0, "remove": 0}
        real_chmod = os.chmod

        def tracked_chmod(path, mode):
            if path in created_tmps and mode == stat.S_IWRITE:
                calls["chmod"] += 1
            return real_chmod(path, mode)

        def tracked_remove(path):
            if path in created_tmps:
                calls["remove"] += 1
                if calls["remove"] == 1:
                    raise PermissionError("read-only temp file")
            return real_remove(path)

        with patch("storage_utils.os.replace", side_effect=fail_replace_after_readonly), patch(
            "storage_utils.os.chmod", side_effect=tracked_chmod
        ), patch("storage_utils.os.remove", side_effect=tracked_remove):
            with self.assertRaises(OSError):
                storage_utils.atomic_write_text(target, "CONTENT")

        self.assertEqual(len(created_tmps), 1)
        self.assertGreaterEqual(calls["chmod"], 1)
        self.assertFalse(os.path.exists(created_tmps[0]))

    def test_atomic_write_json_rejects_nan_and_infinity(self):
        target = os.path.join(self.temp_dir, "bad.json")
        for bad_val in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                storage_utils.atomic_write_json(target, {"v": bad_val})
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_logger_name_follows_service_name_and_sanitizes_warning_path(self):
        orig_override = app_paths._OVERRIDE_KEYRING_SERVICE_NAME
        app_paths._OVERRIDE_KEYRING_SERVICE_NAME = "MeSA_CustomSvc"
        try:
            lg = storage_utils._get_logger()
            self.assertEqual(lg.name, "MeSA_CustomSvc.storage_utils")
        finally:
            app_paths._OVERRIDE_KEYRING_SERVICE_NAME = orig_override

        fake_logger = MagicMock()
        target = os.path.join(self.temp_dir, "warn.txt")
        with patch("storage_utils.os.replace", side_effect=OSError("replace boom")), patch(
            "storage_utils.os.remove", side_effect=PermissionError(r"Denied C:\Users\EveAdmin\secret.tmp")
        ), patch("storage_utils.os.chmod"), patch("storage_utils._get_logger", return_value=fake_logger):
            with self.assertRaises(OSError):
                storage_utils.atomic_write_text(target, "DATA")

        fake_logger.warning.assert_called_once()
        warn_msg = fake_logger.warning.call_args[0][0]
        self.assertNotIn("EveAdmin", warn_msg)


if __name__ == "__main__":
    unittest.main()
