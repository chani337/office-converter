"""PDF만 모아보기 · 출력 선택 · 진행 기록 검사."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pymupdf
import split
import converter


def make_pdf(path, count=2, label='Page'):
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        for i in range(count):
            doc.new_page().insert_text((40, 40), f'{label} {i+1}')
        doc.save(path)
    return path


class CollectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.watch = self.root / '변환할 파일'
        self.watch.mkdir()
        self.out = self.root / 'PDF 변환 완료'
        self.engine = converter.Converter()
        self.flat = self.out / split.FLAT_FOLDER

    def process(self, src, **kw):
        return split.process(src, self.watch, self.out, self.engine, **kw)

    def events(self):
        path = self.root / '.events.jsonl'
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]

    def test_flat_folder_holds_only_full_pdfs(self):
        for name in ('가.pdf', '나.pdf', '다.pdf'):
            self.assertTrue(self.process(make_pdf(self.watch / name, 3)))
        self.assertEqual(sorted(p.name for p in self.flat.iterdir()), ['가.pdf', '나.pdf', '다.pdf'])
        with pymupdf.open(self.flat / '나.pdf') as doc:
            self.assertEqual(len(doc), 3)

    def test_same_stem_different_extension(self):
        fixture = make_pdf(self.root / 'fixture.pdf', 1)
        def convert(src, dst):
            shutil.copyfile(fixture, dst)
        with patch.object(self.engine, 'convert', side_effect=convert):
            (self.watch / '보고서.hwp').write_bytes(b'hwp')
            (self.watch / '보고서.docx').write_bytes(b'docx')
            self.process(self.watch / '보고서.hwp')
            self.process(self.watch / '보고서.docx')
        self.assertEqual(sorted(p.name for p in self.flat.iterdir()), ['보고서 (docx).pdf', '보고서.pdf'])

    def test_changed_source_replaces_flat_copy(self):
        src = make_pdf(self.watch / '계획.pdf', 1, 'old')
        self.process(src)
        make_pdf(src, 2, 'new')
        self.assertTrue(self.process(src))
        self.assertEqual([p.name for p in self.flat.iterdir()], ['계획.pdf'])
        with pymupdf.open(self.flat / '계획.pdf') as doc:
            self.assertEqual(len(doc), 2)
        # 이전 판 결과는 그대로 보존.
        self.assertEqual(len(list((self.out / '전체 PDF').iterdir())), 2)

    def test_deleted_flat_copy_is_not_recreated(self):
        src = make_pdf(self.watch / 'a.pdf')
        self.process(src)
        (self.flat / 'a.pdf').unlink()
        self.assertFalse(self.process(src))
        self.assertFalse((self.flat / 'a.pdf').exists())

    def test_full_pdf_only(self):
        src = make_pdf(self.watch / '요약.pdf', 4)
        self.assertTrue(self.process(src, outputs=()))
        self.assertFalse(list((self.out / '페이지별 JPG').rglob('*.jpg')))
        self.assertFalse(list((self.out / '페이지별 PDF').rglob('*.pdf')))
        self.assertTrue((self.flat / '요약.pdf').is_file())
        self.assertFalse(self.process(src, outputs=()))
        # 나중에 JPG를 원하면 새로 만든다.
        self.assertTrue(self.process(src, outputs=('jpg',)))
        self.assertEqual(len(list((self.out / '페이지별 JPG').rglob('*.jpg'))), 4)
        self.assertFalse(self.process(src, outputs=()))

    def test_previous_version_manifest_is_reused_and_flat_backfilled(self):
        src = make_pdf(self.watch / '옛날.pdf', 2)
        self.process(src)
        # 버전 4 결과 배치를 흉내 낸다: 완료 기록이 페이지별 JPG 폴더에 있고 모아보기는 없다.
        record = json.loads((self.out / '전체 PDF' / src.name / '.complete.json').read_text(encoding='utf-8'))
        (self.out / '전체 PDF' / src.name / '.complete.json').unlink()
        shutil.rmtree(self.flat)
        legacy = {'source': record['source'], 'hash': record['hash'], 'version': 4, 'dpi': 200,
                  'pages': [n + '.jpg' for n in record['pages']]}
        (self.out / '페이지별 JPG' / src.name / '.complete.json').write_text(json.dumps(legacy), encoding='utf-8')
        self.assertFalse(self.process(src))
        self.assertTrue((self.flat / '옛날.pdf').is_file())
        self.assertFalse(self.process(src))
        self.assertEqual(len(list((self.out / '전체 PDF').iterdir())), 1)

    def test_events(self):
        src = make_pdf(self.watch / 'sub' / 'e.pdf', 2)
        self.process(src)
        self.process(src)
        kinds = [(e['event'], e['source']) for e in self.events()]
        self.assertEqual(kinds, [('start', 'sub/e.pdf'), ('done', 'sub/e.pdf'), ('skip', 'sub/e.pdf')])
        done = self.events()[1]
        self.assertEqual(done['pages'], 2)
        self.assertTrue(Path(done['flat']).is_file())
        self.assertEqual(Path(done['flat']).parent, self.flat / 'sub')


if __name__ == '__main__':
    unittest.main()
