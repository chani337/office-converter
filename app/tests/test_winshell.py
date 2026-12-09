"""바로가기 정리: Windows 외에서는 아무것도 하지 않고, 시작 메뉴 위치는 항상 만든다."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import winshell


class WinShellTests(unittest.TestCase):
    def test_noop_outside_windows(self):
        with patch.object(winshell.os, 'name', 'posix'):
            self.assertFalse(winshell.ensure_shortcuts())

    def test_start_menu_always_created_desktop_only_if_present(self):
        with patch.dict(os.environ, {'APPDATA': '/tmp/appdata', 'USERPROFILE': '/tmp/user'}):
            places = winshell.shortcut_places()
        start, create = places[0]
        self.assertTrue(create)
        self.assertEqual(start.name, '문서변환기.lnk')
        self.assertIn('Programs', start.parts)
        self.assertFalse(places[-1][1])

    def test_app_id_matches_main(self):
        main = (Path(winshell.__file__).with_name('main.pyw')).read_text(encoding='utf-8')
        self.assertIn(f"SetCurrentProcessExplicitAppUserModelID('{winshell.APP_ID}')", main)


if __name__ == '__main__':
    unittest.main()
