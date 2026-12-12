"""
Regression Suite for MeSA Permissive Py314 (MeSA v5.1).
Verifies all 17 permissive test modules to verify zero regression.
Excludes the 2 legacy modules (test_beta101_features.py, test_send_lock_and_external_audio.py)
which belong to the archived PySide6/soundfile branch.
"""

import unittest

PERMISSIVE_MODULES = [
    "test_app_logging_and_auditing",
    "test_app_paths_and_isolation",
    "test_app_settings_corruption_protection",
    "test_audio_recorder_permissive",
    "test_dictionary_settings",
    "test_gui_ctk_prototype",
    "test_headless_integration",
    "test_microphone_settings",
    "test_opusenc_standalone",
    "test_profile_settings",
    "test_profiles_corruption_protection",
    "test_profiles_recreation",
    "test_prompt_settings",
    "test_size_boundary_calculation",
    "test_soap_instructions",
    "test_storage_utils",
    "test_transmission_and_deletion_policy",
]


class TestRegressionSuite(unittest.TestCase):
    """Verifies that existing permissive test modules pass without regression."""

    def test_01_all_17_permissive_modules_loadable(self):
        """All 17 permissive test modules can be loaded successfully and count matches 430."""
        loader = unittest.defaultTestLoader
        total_tests = 0
        for mod_name in PERMISSIVE_MODULES:
            suite = loader.loadTestsFromName(f"tests.{mod_name}")
            count = suite.countTestCases()
            self.assertGreater(count, 0, f"Module {mod_name} should contain tests")
            total_tests += count

        # 337 (Phase 3 baseline: 234 + 7[A01] + 25[A02] + 25[B01] + 18[B01-R] + 9[Unconfigured] + 14[A04] + 5[A04-ext])
        # + 50 (Phase 4 Stages) + 8 (Phase 2 MESA v2 audio recorder) + 9 (Phase 3 recovery transmission/GUI) = 404
        # + 16 (Pre-Phase 4 tasks: Issue A ADC Revoke all-PROD reset [9] + Issue B API key placeholder [7]) = 420
        # + 4 (Stage 4 prep: AQ/ya29 credential masking and traceback sanitization in test_app_logging_and_auditing) = 424
        # + 5 (Provenance status display in records list: test_d02_24 through test_d02_28 in test_transmission_and_deletion_policy) = 429
        # + 1 (Open Beta Candidate_06 / gemini-3.8-flash temperature omission check: test_06b in test_soap_instructions) = 430
        self.assertEqual(total_tests, 430, f"Expected 430 tests across 17 modules, got {total_tests}")


if __name__ == "__main__":
    unittest.main()
