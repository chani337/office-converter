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

    def test_tag_window_noop_outside_windows(self):
        with patch.object(winshell.os, 'name', 'posix'):
            self.assertFalse(winshell.tag_window(123))

    @unittest.skipUnless(os.name == 'nt', 'Windows 창 속성')
    def test_tag_window_sets_app_id_on_window(self):
        # Microsoft Store 파이썬(패키지 앱)은 프로세스 앱 ID와 창 아이콘을 지정해도 작업표시줄에
        # 파이썬 아이콘이 뜬다. 창 자체에 앱 ID가 붙어 있어야 창 아이콘(PDF)이 쓰인다.
        import ctypes
        from ctypes import wintypes
        import tkinter as tk
        try:
            from win32com.propsys import propsys, pscon
        except ImportError:
            self.skipTest('pywin32 없음')
        root = tk.Tk()
        try:
            root.withdraw()
            root.update_idletasks()
            user32 = ctypes.windll.user32
            user32.GetParent.restype = wintypes.HWND
            user32.GetParent.argtypes = [wintypes.HWND]
            hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
            self.assertTrue(winshell.tag_window(hwnd))
            store = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
            self.assertEqual(store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue(), winshell.APP_ID)
        finally:
            root.destroy()

    def test_ui_tags_its_window(self):
        ui = (Path(winshell.__file__).with_name('ui.py')).read_text(encoding='utf-8')
        self.assertTrue('winshell.tag_window(' in ui, 'ui.py가 창에 앱 ID를 붙이지 않는다')

    def test_app_id_matches_main(self):
        main = (Path(winshell.__file__).with_name('main.pyw')).read_text(encoding='utf-8')
        self.assertIn(f"SetCurrentProcessExplicitAppUserModelID('{winshell.APP_ID}')", main)


if __name__ == '__main__':
    unittest.main()
