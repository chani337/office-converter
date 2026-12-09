"""자동 업데이트 검사: 버전 비교·릴리즈 파싱·펼치기·덮어쓰기·적용."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import updater


class VersionTests(unittest.TestCase):
    def test_parse_and_compare(self):
        self.assertTrue(updater.is_newer('v1.2.0', '1.1.9'))
        self.assertTrue(updater.is_newer('1.10.0', '1.9.0'))
        self.assertFalse(updater.is_newer('v1.1.0', '1.1.0'))
        self.assertFalse(updater.is_newer('v1.0.0', '1.1.0'))
        self.assertTrue(updater.is_newer('2024.3', '2024.2'))

    def test_current_version_file_exists(self):
        self.assertNotEqual(updater.current_version(), '0')


def fake_response(payload):
    class R:
        def __init__(s): s.headers = {}
        def __enter__(s): return s
        def __exit__(s, *a): return False
        def read(s): return json.dumps(payload).encode('utf-8')
    return R()


class CheckTests(unittest.TestCase):
    def test_newer_release_with_asset(self):
        payload = {'tag_name': 'v9.9.9', 'name': '큰 업데이트', 'body': '사진 변환 추가',
                   'html_url': 'https://x/releases/v9.9.9',
                   'assets': [{'name': 'office-converter.zip', 'browser_download_url': 'https://x/a.zip'}],
                   'zipball_url': 'https://x/zip'}
        with patch('urllib.request.urlopen', return_value=fake_response(payload)):
            info = updater.check()
        self.assertEqual(info['version'], 'v9.9.9')
        self.assertEqual(info['zip'], 'https://x/a.zip')
        self.assertEqual(info['notes'], '사진 변환 추가')

    def test_zipball_fallback(self):
        payload = {'tag_name': 'v9.9.9', 'assets': [], 'zipball_url': 'https://x/zip'}
        with patch('urllib.request.urlopen', return_value=fake_response(payload)):
            info = updater.check()
        self.assertEqual(info['zip'], 'https://x/zip')

    def test_same_or_older_returns_none(self):
        for tag in ('v1.1.0', 'v0.0.1'):
            with patch.object(updater, 'current_version', return_value='1.1.0'):
                with patch('urllib.request.urlopen', return_value=fake_response({'tag_name': tag})):
                    self.assertIsNone(updater.check())

    def test_draft_ignored(self):
        payload = {'tag_name': 'v9.9.9', 'draft': True}
        with patch('urllib.request.urlopen', return_value=fake_response(payload)):
            self.assertIsNone(updater.check())

    def test_network_error_returns_none(self):
        with patch('urllib.request.urlopen', side_effect=OSError('offline')):
            self.assertIsNone(updater.check())


class StageApplyTests(unittest.TestCase):
    def _make_release_zip(self, path, version='2.0.0'):
        with zipfile.ZipFile(path, 'w') as z:
            top = 'chani337-office-converter-abc123/'
            z.writestr(top + 'app/version.txt', version)
            z.writestr(top + 'app/ui.py', '# new ui\n')
            z.writestr(top + '설치.bat', '@echo new\n')
            z.writestr(top + 'PDF로 바꾸기/split.py', '# new split\n')
            z.writestr(top + 'PDF로 바꾸기/변환할 파일/.gitkeep', '')

    def test_stage_finds_program_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            zp = tmp / 'r.zip'; self._make_release_zip(zp)
            root = updater.stage(zp, tmp / 'out')
            self.assertTrue((root / 'app' / 'version.txt').is_file())
            self.assertTrue((root / '설치.bat').is_file())

    def test_merge_preserves_user_data_and_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            install = tmp / 'install'
            # 기존 설치: 사용자 데이터·설정·로그·venv
            (install / 'app').mkdir(parents=True)
            (install / 'app' / 'ui.py').write_text('# old ui\n')
            (install / 'app' / 'settings.json').write_text('{"page":"hwp"}')
            (install / 'app' / 'version.txt').write_text('1.0.0')
            (install / 'PDF로 바꾸기' / '변환할 파일').mkdir(parents=True)
            (install / 'PDF로 바꾸기' / '변환할 파일' / '내문서.pdf').write_bytes(b'user data')
            (install / 'PDF로 바꾸기' / '.venv').mkdir()
            (install / 'PDF로 바꾸기' / '.venv' / 'python').write_text('bin')
            (install / 'PDF로 바꾸기' / '실행기록.log').write_text('old log')
            # 새 릴리즈 펼친 것
            zp = tmp / 'r.zip'; self._make_release_zip(zp, '2.0.0')
            staged = updater.stage(zp, tmp / 'out')
            updater.merge_over(staged, install)
            # 프로그램 파일은 새 것으로
            self.assertEqual((install / 'app' / 'ui.py').read_text(), '# new ui\n')
            self.assertEqual((install / 'app' / 'version.txt').read_text(), '2.0.0')
            self.assertEqual((install / 'PDF로 바꾸기' / 'split.py').read_text(), '# new split\n')
            # 사용자 데이터·설정·venv·로그는 그대로
            self.assertEqual((install / 'PDF로 바꾸기' / '변환할 파일' / '내문서.pdf').read_bytes(), b'user data')
            self.assertEqual((install / 'app' / 'settings.json').read_text(), '{"page":"hwp"}')
            self.assertTrue((install / 'PDF로 바꾸기' / '.venv' / 'python').is_file())
            self.assertEqual((install / 'PDF로 바꾸기' / '실행기록.log').read_text(), 'old log')

    def test_apply_non_windows_copies_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            install = tmp / 'install'; (install / 'app').mkdir(parents=True)
            (install / 'app' / 'ui.py').write_text('old')
            zp = tmp / 'r.zip'; self._make_release_zip(zp)
            staged = updater.stage(zp, tmp / 'out')
            with patch.object(updater, 'ROOT', install), patch.object(updater, 'IS_WINDOWS', False):
                result = updater.apply(staged)
            self.assertIsNone(result)
            self.assertEqual((install / 'app' / 'ui.py').read_text(), '# new ui\n')


if __name__ == '__main__':
    unittest.main()
