"""설정 파일 이전 검사."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ui


class MigrateSettingsTests(unittest.TestCase):
    def test_old_default_korean_only_becomes_korean_english(self):
        saved = {'ocr': 'auto', 'lang': 'kor', 'dpi': 200}
        self.assertEqual(ui.migrate_settings(saved)['lang'], 'kor+eng')
        self.assertEqual(ui.migrate_settings(saved)['settings_version'], ui.SETTINGS_VERSION)

    def test_choice_after_migration_is_kept(self):
        saved = {'lang': 'kor', 'settings_version': ui.SETTINGS_VERSION}
        self.assertEqual(ui.migrate_settings(saved)['lang'], 'kor')

    def test_other_languages_untouched(self):
        for lang in ('eng', 'kor+eng'):
            self.assertEqual(ui.migrate_settings({'lang': lang})['lang'], lang)

    def test_broken_file(self):
        self.assertEqual(ui.migrate_settings(['x']), {'settings_version': ui.SETTINGS_VERSION})


if __name__ == '__main__':
    unittest.main()
