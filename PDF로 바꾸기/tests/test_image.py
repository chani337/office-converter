"""사진 → PDF 변환 검사."""
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pymupdf
import converter
import split


def make_image(path, w=1200, h=800, ext=None, orientation=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image
        im = Image.new('RGB', (w, h), (180, 200, 220))
        if orientation:
            ex = im.getexif(); ex[274] = orientation
            im.save(path, exif=ex)
        else:
            im.save(path)
    except ImportError:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h))
        pix.clear_with(200); pix.save(path)
    return path


class ImageTests(unittest.TestCase):
    def test_extensions_registered(self):
        for e in ('.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tif', '.tiff'):
            self.assertIn(e, converter.SUPPORTED_EXTS)
            self.assertEqual(converter.KINDS[e], 'image')

    def test_convert_png_and_jpg(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            engine = converter.Converter()
            for ext in ('.png', '.jpg'):
                src = make_image(tmp / ('사진' + ext))
                dst = tmp / ('out' + ext + '.pdf')
                engine.convert(src, dst)
                with pymupdf.open(dst) as doc:
                    self.assertEqual(len(doc), 1)
                    self.assertGreater(doc[0].rect.width, 0)

    def test_exif_rotation_applied(self):
        try:
            from PIL import Image  # noqa
        except ImportError:
            self.skipTest('PIL 없음')
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = make_image(tmp / 'rot.jpg', 1000, 600, orientation=6)
            dst = tmp / 'rot.pdf'
            converter.Converter().convert(src, dst)
            with pymupdf.open(dst) as doc:
                self.assertGreater(doc[0].rect.height, doc[0].rect.width)

    def test_through_split_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            watch = tmp / '변환할 파일'; watch.mkdir()
            out = tmp / 'PDF 변환 완료'
            src = make_image(watch / '여행사진.jpg')
            engine = converter.Converter()
            self.assertTrue(split.process(src, watch, out, engine, outputs=('jpg',)))
            flat = out / split.FLAT_FOLDER / '여행사진.pdf'
            self.assertTrue(flat.is_file())
            with pymupdf.open(out / '전체 PDF' / '여행사진.jpg' / '여행사진.pdf') as doc:
                self.assertEqual(len(doc), 1)
            self.assertTrue(src.is_file())

    def test_broken_image_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bad = tmp / 'bad.png'; bad.write_bytes(b'not an image')
            with self.assertRaises(converter.ConversionError):
                converter.Converter().convert(bad, tmp / 'x.pdf')


if __name__ == '__main__':
    unittest.main()
