"""문서변환기 화면 뒤의 동작 검사. PDF 입력으로 실제 변환 프로세스를 실행한다."""
import dataclasses
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engines

ENGINE = engines.ROOT / 'PDF로 바꾸기'


def make_pdf(path, pages=2):
    import pymupdf
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        for i in range(pages):
            doc.new_page().insert_text((40, 40), f'p{i}')
        doc.save(path)
    return path


class ControllerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        engine = self.root / 'PDF로 바꾸기'
        engine.mkdir()
        for name in ('split.py', 'converter.py', 'runtime.py'):
            shutil.copy2(ENGINE / name, engine / name)
        self.spec = dataclasses.replace(engines.SPECS['pdf'], root=self.root)
        # Windows에서는 엔진 폴더에 .venv가 있어야 '설치됨'으로 본다. 임시 폴더에는 없으므로
        # 테스트를 실행한 Python(필요 패키지가 설치된 환경)으로 엔진을 돌린다.
        if engines.IS_WINDOWS:
            patcher = mock.patch.object(type(self.spec), 'python', new_callable=mock.PropertyMock,
                                        return_value=Path(sys.executable))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.controller = engines.Controller({'pdf': self.spec})
        self.picked = self.root / '바탕화면'

    def wait(self, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.controller.poll()
            if all(i.finished for i in self.controller.items) and not self.controller.busy('pdf'):
                return
            time.sleep(0.1)
        self.fail('시간 초과: ' + repr(self.controller.items))

    def test_supported_extensions_match_engine(self):
        sys.path.insert(0, str(ENGINE))
        try:
            import converter
            self.assertEqual(set(converter.SUPPORTED_EXTS), set(self.spec.exts))
        finally:
            sys.path.remove(str(ENGINE))

    def test_convert_three_files_into_one_flat_folder(self):
        files = [make_pdf(self.picked / f'문서{i}.pdf', i + 1) for i in range(3)]
        (self.picked / '메모.txt').write_text('x')
        self.controller.options['pdf'] = ['--no-jpg', '--no-page-pdf']
        items, skipped = self.controller.add([*files, self.picked / '메모.txt'], 'pdf')
        self.assertEqual(len(items), 3)
        self.assertEqual([p.name for p in skipped], ['메모.txt'])
        self.wait()
        self.assertEqual([i.status for i in items], ['done'] * 3)
        self.assertEqual([i.pages for i in items], [1, 2, 3])
        flat = sorted(p.name for p in self.spec.flat_dir.iterdir() if p.suffix == '.pdf')
        self.assertEqual(flat, ['문서0.pdf', '문서1.pdf', '문서2.pdf'])
        self.assertTrue(all(i.output and i.output.parent == self.spec.flat_dir for i in items))
        self.assertFalse(list((self.spec.output_dir / '페이지별 JPG').rglob('*.jpg')))
        self.assertEqual(self.controller.counts('pdf')['done'], 3)
        self.assertEqual(self.controller.counts('pdf')['pages'], 6)
        # 원본은 그대로.
        self.assertTrue(all(f.is_file() for f in files))
        # 같은 파일을 다시 넣으면 다시 변환하지 않는다.
        again, _ = self.controller.add([files[0]], 'pdf')
        self.wait()
        self.assertEqual(again[0].status, 'skip')
        self.assertEqual(again[0].output, items[0].output)

    def test_same_name_from_two_folders(self):
        a = make_pdf(self.picked / 'a' / '보고서.pdf', 1)
        b = make_pdf(self.picked / 'b' / '보고서.pdf', 2)
        items, _ = self.controller.add([a, b], 'pdf')
        self.assertEqual([i.name for i in items], ['보고서.pdf', '보고서 (2).pdf'])
        self.wait()
        self.assertEqual([i.status for i in items], ['done', 'done'])

    def test_broken_file_fails_others_succeed(self):
        good = make_pdf(self.picked / 'ok.pdf')
        bad = self.picked / 'bad.pdf'
        bad.write_bytes(b'not a pdf')
        items, _ = self.controller.add([bad, good], 'pdf')
        self.wait()
        self.assertEqual({i.name: i.status for i in items}, {'bad.pdf': 'fail', 'ok.pdf': 'done'})
        self.assertTrue(items[0].error)

    def test_folder_drop_and_events_from_elsewhere(self):
        make_pdf(self.picked / '폴더' / '하위' / 'x.pdf')
        items, _ = self.controller.add([self.picked / '폴더'], 'pdf')
        self.assertEqual(len(items), 1)
        self.wait()
        # 자동 감시처럼 다른 곳에서 처리된 파일도 목록에 나타난다.
        with (self.spec.base / '.events.jsonl').open('a', encoding='utf-8') as f:
            f.write(json.dumps({'event': 'done', 'source': 'sub/y.pdf', 'pages': 4, 'time': time.time()}) + '\n')
        self.controller.poll()
        self.assertEqual(self.controller.items[-1].name, 'y.pdf')
        self.assertEqual(self.controller.counts('pdf')['pages'], 2 + 4)


    def test_photo_to_pdf_through_app(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('PIL 없음')
        pic = self.picked / '여행' / '바다.jpg'
        pic.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (1200, 800), (90, 140, 200)).save(pic)
        items, skipped = self.controller.add([pic], 'pdf')
        self.assertEqual(len(items), 1)
        self.wait()
        self.assertEqual(items[0].status, 'done')
        self.assertTrue((self.spec.flat_dir / '바다.pdf').is_file())

if __name__ == '__main__':
    unittest.main()
