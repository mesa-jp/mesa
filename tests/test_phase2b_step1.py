"""Unit tests for Phase 2B Step 1 pure-logic modules."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import List, Optional

import app_paths
import config_manager
import hotkey_manager
import settings_transfer


class FakeHotkeyBackend:
    """In-memory HotkeyBackend mock for deterministic testing."""

    def __init__(self, *, supported: bool = True, fail_ids: Optional[dict[int, int]] = None) -> None:
        self._supported = supported
        self._fail_ids = dict(fail_ids or {})
        self.registered: set[int] = set()
        self.queue: List[int] = []
        self.register_calls: List[int] = []
        self.unregister_calls: List[int] = []

    @property
    def supported(self) -> bool:
        return self._supported

    def register(self, hotkey_id: int, modifiers: int, vk: int) -> tuple[bool, Optional[int]]:
        self.register_calls.append(hotkey_id)
        if hotkey_id in self._fail_ids:
            return False, self._fail_ids[hotkey_id]
        self.registered.add(hotkey_id)
        return True, None

    def unregister(self, hotkey_id: int) -> bool:
        self.unregister_calls.append(hotkey_id)
        self.registered.discard(hotkey_id)
        return True

    def poll_hotkey_ids(self) -> List[int]:
        out = list(self.queue)
        self.queue.clear()
        return out


class TestPhase2BStep1(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        app_paths.set_override_app_data_root(self._root)
        app_paths.set_override_keyring_service_name("MeSA_Test_Phase2B_Step1")
        app_paths.set_override_mutex_name("MeSA_Test_Phase2B_Step1_Mutex")
        self.cm = config_manager.ConfigManager()

    def tearDown(self) -> None:
        app_paths.set_override_app_data_root(None)
        app_paths.set_override_keyring_service_name(None)
        app_paths.set_override_mutex_name(None)
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # app_paths.get_distribution_doc_path
    # ------------------------------------------------------------------
    def test_distribution_doc_path_resolves_and_blocks_traversal(self) -> None:
        notice_path = app_paths.get_distribution_doc_path("THIRD_PARTY_NOTICES.md")
        self.assertIsNotNone(notice_path)
        self.assertTrue(notice_path.is_file())
        self.assertIsNone(app_paths.get_distribution_doc_path("../secret.txt"))
        self.assertIsNone(app_paths.get_distribution_doc_path(""))
        self.assertIsNone(app_paths.get_distribution_doc_path("NO_SUCH_DOC_FILE.md"))

    # ------------------------------------------------------------------
    # config_manager Phase 2B UI preferences (backward compatibility)
    # ------------------------------------------------------------------
    def test_ui_preferences_defaults_and_legacy_file_compat(self) -> None:
        # Simulate an older v2.2.0 app_settings.json without Phase 2B keys
        legacy_settings = {
            "input_device": "USB Mic",
            "input_hostapi": "Windows DirectSound",
            "test_history": [],
            "include_consultation_time": False,
            "security": {"hmac_vault_initialized": True},
        }
        Path(self.cm.app_settings_path).write_text(
            json.dumps(legacy_settings, ensure_ascii=False), encoding="utf-8"
        )
        prefs = self.cm.get_ui_preferences()
        self.assertTrue(prefs["hotkey_record_enabled"])
        self.assertTrue(prefs["hotkey_minigui_enabled"])
        self.assertTrue(prefs["minigui_topmost"])
        self.assertEqual(prefs["minigui_layout"], "vertical")
        self.assertIsNone(prefs["minigui_pos"])

        # Update only Phase 2B settings; existing keys must stay intact
        updated = self.cm.save_ui_preferences(
            hotkey_record_enabled=False,
            minigui_layout="horizontal",
            minigui_topmost=False,
        )
        self.assertFalse(updated["hotkey_record_enabled"])
        self.assertTrue(updated["hotkey_minigui_enabled"])
        self.assertFalse(updated["minigui_topmost"])
        self.assertEqual(updated["minigui_layout"], "horizontal")

        self.cm.save_minigui_position(120, 240)
        reloaded = self.cm.load_app_settings()
        self.assertEqual(reloaded["input_device"], "USB Mic")
        self.assertFalse(reloaded["include_consultation_time"])
        self.assertEqual(reloaded["minigui_pos"], {"x": 120, "y": 240})

        with self.assertRaises(ValueError):
            self.cm.save_ui_preferences(minigui_layout="diagonal")

    # ------------------------------------------------------------------
    # hotkey_manager
    # ------------------------------------------------------------------
    def test_hotkey_manager_register_poll_toggle_and_unregister(self) -> None:
        backend = FakeHotkeyBackend()
        mgr = hotkey_manager.HotkeyManager(backend=backend)

        res = mgr.apply_enabled(
            {
                hotkey_manager.ACTION_RECORD_TOGGLE: True,
                hotkey_manager.ACTION_MINIGUI_TOGGLE: True,
            }
        )
        self.assertTrue(res[hotkey_manager.ACTION_RECORD_TOGGLE].registered)
        self.assertTrue(res[hotkey_manager.ACTION_MINIGUI_TOGGLE].registered)

        # Calling apply_enabled again with same flags should not duplicate register calls
        mgr.apply_enabled(
            {
                hotkey_manager.ACTION_RECORD_TOGGLE: True,
                hotkey_manager.ACTION_MINIGUI_TOGGLE: True,
            }
        )
        self.assertEqual(len(backend.register_calls), 2)

        backend.queue.extend([0x4D01, 0x9999, 0x4D02])
        self.assertEqual(
            mgr.poll(),
            [hotkey_manager.ACTION_RECORD_TOGGLE, hotkey_manager.ACTION_MINIGUI_TOGGLE],
        )

        # Disable one hotkey
        res2 = mgr.apply_enabled(
            {
                hotkey_manager.ACTION_RECORD_TOGGLE: False,
                hotkey_manager.ACTION_MINIGUI_TOGGLE: True,
            }
        )
        self.assertFalse(res2[hotkey_manager.ACTION_RECORD_TOGGLE].registered)
        self.assertTrue(res2[hotkey_manager.ACTION_MINIGUI_TOGGLE].registered)
        self.assertIn(0x4D01, backend.unregister_calls)

        mgr.unregister_all()
        self.assertEqual(backend.registered, set())

    def test_hotkey_manager_conflict_and_unsupported_os_do_not_raise(self) -> None:
        conflict_backend = FakeHotkeyBackend(
            fail_ids={0x4D01: hotkey_manager.ERROR_HOTKEY_ALREADY_REGISTERED}
        )
        mgr = hotkey_manager.HotkeyManager(backend=conflict_backend)
        res = mgr.apply_enabled(
            {
                hotkey_manager.ACTION_RECORD_TOGGLE: True,
                hotkey_manager.ACTION_MINIGUI_TOGGLE: True,
            }
        )
        self.assertFalse(res[hotkey_manager.ACTION_RECORD_TOGGLE].registered)
        self.assertIn("他のアプリ", res[hotkey_manager.ACTION_RECORD_TOGGLE].message)
        self.assertTrue(res[hotkey_manager.ACTION_MINIGUI_TOGGLE].registered)

        unsupported_mgr = hotkey_manager.HotkeyManager(backend=FakeHotkeyBackend(supported=False))
        ures = unsupported_mgr.apply_enabled({hotkey_manager.ACTION_RECORD_TOGGLE: True})
        self.assertFalse(ures[hotkey_manager.ACTION_RECORD_TOGGLE].registered)
        self.assertEqual(unsupported_mgr.poll(), [])

    # ------------------------------------------------------------------
    # settings_transfer
    # ------------------------------------------------------------------
    def test_settings_export_and_import_roundtrip_excludes_device_and_secrets(self) -> None:
        self.cm.save_soap_instructions("カスタムSOAP指示テキスト")
        self.cm.save_dictionary(
            {
                "enabled": True,
                "instruction": "辞書指示",
                "terms": [
                    {
                        "canonical": "レルベア",
                        "readings": ["れるべあ"],
                        "category": "薬剤名",
                    }
                ],
            }
        )
        self.cm.save_app_settings(
            {
                "input_device": "Source PC Mic",
                "input_hostapi": "Windows WASAPI",
                "test_history": [{"ok": True}],
                "include_consultation_time": False,
                "hotkey_record_enabled": False,
                "hotkey_minigui_enabled": True,
                "minigui_topmost": False,
                "minigui_layout": "horizontal",
                "minigui_pos": {"x": 500, "y": 300},
                "security": {"hmac_vault_initialized": True},
                "terms_consent": {"version": "open-beta-v17", "accepted_at": "2026-12-20T00:00:00+09:00"},
            }
        )

        backup_path = self._root / "mesa_backup.json"
        payload = settings_transfer.export_settings_backup(self.cm, backup_path)
        self.assertTrue(backup_path.is_file())
        general = payload["sections"]["general_settings"]
        self.assertNotIn("input_device", general)
        self.assertNotIn("minigui_pos", general)
        self.assertNotIn("terms_consent", general)
        self.assertNotIn("security", general)

        parsed = settings_transfer.parse_and_validate_backup(backup_path)
        summary = parsed.describe_for_confirmation()
        self.assertIn("ユーザープロンプト", summary)
        self.assertIn("補助辞書（1 件", summary)
        self.assertIn("API キー", summary)

        # Target PC has different mic, consent, and position; import must preserve them
        target_root = self._root / "target_pc"
        app_paths.set_override_app_data_root(target_root)
        target_cm = config_manager.ConfigManager()
        target_cm.save_app_settings(
            {
                "input_device": "Target PC Mic",
                "input_hostapi": "MME",
                "test_history": [],
                "include_consultation_time": True,
                "hotkey_record_enabled": True,
                "hotkey_minigui_enabled": True,
                "minigui_topmost": True,
                "minigui_layout": "vertical",
                "minigui_pos": {"x": 10, "y": 20},
                "security": {"hmac_vault_initialized": True},
                "terms_consent": {"version": "open-beta-v17", "accepted_at": "2026-12-20T12:00:00+09:00"},
            }
        )

        applied = settings_transfer.apply_settings_backup(target_cm, parsed)
        self.assertEqual(applied, ["prompt", "dictionary", "general_settings"])
        self.assertEqual(target_cm.load_soap_instructions(), "カスタムSOAP指示テキスト")
        self.assertEqual(target_cm.load_dictionary()["terms"][0]["canonical"], "レルベア")

        t_settings = target_cm.load_app_settings()
        self.assertEqual(t_settings["input_device"], "Target PC Mic")
        self.assertEqual(t_settings["minigui_pos"], {"x": 10, "y": 20})
        self.assertEqual(t_settings["terms_consent"]["accepted_at"], "2026-12-20T12:00:00+09:00")
        self.assertFalse(t_settings["include_consultation_time"])
        self.assertFalse(t_settings["hotkey_record_enabled"])
        self.assertFalse(t_settings["minigui_topmost"])
        self.assertEqual(t_settings["minigui_layout"], "horizontal")

    def test_settings_import_rejects_forbidden_keys_and_bad_format(self) -> None:
        bad_secret = self._root / "bad_secret.json"
        bad_secret.write_text(
            json.dumps(
                {
                    "format": settings_transfer.BACKUP_FORMAT,
                    "schema_version": 1,
                    "sections": {
                        "general_settings": {"minigui_topmost": True},
                        "api_key": "dummy",
                    },
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(settings_transfer.SettingsTransferError):
            settings_transfer.parse_and_validate_backup(bad_secret)

        bad_format = self._root / "bad_format.json"
        bad_format.write_text(json.dumps({"format": "other_app"}), encoding="utf-8")
        with self.assertRaises(settings_transfer.SettingsTransferError):
            settings_transfer.parse_and_validate_backup(bad_format)


if __name__ == "__main__":
    unittest.main()
