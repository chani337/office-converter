"""PDF 분석/OCR/편집용 DOCX. OCR 결과는 원문으로 보정하거나 추측하지 않는다."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata
import pymupdf

BASE = Path(__file__).resolve().parent


def normalized(text):
    return ''.join(c for c in unicodedata.normalize('NFC', text) if c.isalnum())


def text_coverage(source, target):
    a, b = Counter(normalized(source)), Counter(normalized(target))
    return sum((a & b).values()) / sum(a.values()) if a else 1.0


MODELS = ('kor.traineddata', 'eng.traineddata')


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def _ascii(path):
    try:
        str(path).encode('ascii')
        return True
    except UnicodeEncodeError:
        return False


def _ascii_tessdata(folder, manifest):
    """Tesseract(Windows)는 ASCII가 아닌 경로(예: '한글로 바꾸기')의 학습 데이터를 열지 못한다.
    검증된 학습 데이터를 ASCII 경로에 복사해 그 경로를 돌려준다."""
    if _ascii(folder):
        return folder
    tag = manifest['kor.traineddata']['sha256'][:12]
    roots = [os.environ.get('LOCALAPPDATA'), os.environ.get('TEMP'), os.environ.get('PUBLIC'),
             os.environ.get('PROGRAMDATA'), os.environ.get('SystemDrive', 'C:') + '\\']
    for root in roots:
        if not root or not _ascii(root):
            continue
        cache = Path(root) / 'pdf_tools_tessdata' / tag
        try:
            cache.mkdir(parents=True, exist_ok=True)
            for name in MODELS:
                dst = cache / name
                if dst.is_file() and dst.stat().st_size == (folder / name).stat().st_size \
                        and _sha256(dst) == manifest[name]['sha256']:
                    continue
                tmp = cache / (name + f'.{os.getpid()}.tmp')
                tmp.write_bytes((folder / name).read_bytes())
                os.replace(tmp, dst)
            return cache
        except OSError:
            continue
    raise RuntimeError('OCR 언어 데이터를 영문 경로에 준비하지 못했습니다. '
                       '프로그램 폴더를 영문 경로(예: C:\\office-converter)로 옮겨 다시 실행하세요.')


def verify_models():
    folder = BASE / 'tessdata'
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    for name in MODELS:
        if _sha256(folder / name) != manifest[name]['sha256']:
            raise RuntimeError('OCR 언어 데이터가 손상되었습니다. ZIP을 다시 압축 해제하세요: ' + name)
    return _ascii_tessdata(folder, manifest)


def open_pdf(path):
    """PDF를 연다. 깨진 PDF는 MuPDF가 예외 안에 파일 핸들을 쥔 채로 실패해, 예외가 전파되는 동안
    Windows에서 임시 폴더를 지우지 못한다(WinError 32, '.작업-' 폴더가 남고 원래 오류도 가려짐).
    예외를 놓아 핸들을 닫은 뒤 원래 내용을 담은 ValueError로 다시 알린다."""
    import gc
    try:
        return pymupdf.open(path)
    except Exception as exc:
        message = str(exc)
    gc.collect()
    raise ValueError('암호가 있거나 읽을 수 없는 PDF입니다. ' + message)


def needs_ocr(page, mode):
    if mode == 'always':
        return True
    text = page.get_text()
    bad = sum(c == '\ufffd' or 0xE000 <= ord(c) <= 0xF8FF for c in text)
    area = max(1, (page.rect.width * page.rect.height))
    images = page.get_image_info()
    image_area = sum(max(0, r.width) * max(0, r.height) for r in (pymupdf.Rect(im['bbox']) & page.rect for im in images))
    if bad > max(1, len(text) * 0.02):
        return True
    if image_area / area > 0.45:
        return True
    return not text.strip() and bool(images or page.get_drawings())


def grid_lines(page, dpi=150):
    """스캔본의 긴 수평/수직 선만 검출. 복잡한 병합 표의 완전 복원은 보장하지 않음."""
    import cv2
    import numpy as np
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    ink = cv2.threshold(pixels, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    result = []
    for horizontal in (True, False):
        length = max(35, (pix.width if horizontal else pix.height) // 25)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (length, 1) if horizontal else (1, length))
        mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if (horizontal and w >= length and h <= 12) or (not horizontal and h >= length and w <= 12):
                scale = 72 / dpi
                if horizontal:
                    result.append(((x*scale, (y+h/2)*scale), ((x+w)*scale, (y+h/2)*scale)))
                else:
                    result.append((((x+w/2)*scale, y*scale), ((x+w/2)*scale, (y+h)*scale)))
    return result[:2000]


def ocr_language():
    return os.environ.get('PDF_OCR_LANGUAGE', 'kor+eng')


def spaced_lines(raw, gap_ratio=0.5):
    """MuPDF의 OCR 텍스트층에는 단어 사이 공백 문자가 없다(예: '본 문서는' → '본문서는').
    Tesseract가 남긴 글자 간격으로 단어를 나눈다. 반환: 줄마다 [(단어, bbox, 글자크기)]."""
    result = []
    for block in raw.get('blocks', []):
        for line in block.get('lines', []):
            chars = [(unicodedata.normalize('NFC', c['c']).replace('\x00', ''), c['bbox'], span['size'])
                     for span in line['spans'] for c in span['chars']]
            heights = sorted(b[3] - b[1] for v, b, _ in chars if v.strip())
            if not heights:
                continue
            limit = heights[len(heights) // 2] * gap_ratio
            words, current, prev = [], [], None
            for value, bbox, size in chars:
                if not value.strip():
                    prev = None if current else prev
                    if current:
                        words.append(current)
                        current = []
                    continue
                if current and prev is not None and bbox[0] - prev[2] > limit:
                    words.append(current)
                    current = []
                current.append((value, bbox, size))
                prev = bbox
            if current:
                words.append(current)
            line_words = []
            for word in words:
                text = ''.join(v for v, _, _ in word)
                box = (min(b[0] for _, b, _ in word), min(b[1] for _, b, _ in word),
                       max(b[2] for _, b, _ in word), max(b[3] for _, b, _ in word))
                line_words.append((text, box, max(s for _, _, s in word)))
            result.extend(line_words)
    return rows(drop_fragments(result))


def drop_fragments(words):
    """Tesseract는 한글 줄의 위쪽 절반을 별도 줄로 한 번 더 읽어 잡글자('한글' 위의 '츠')를 만든다.
    더 큰 단어 상자 안에 대부분 들어가는 낮은 상자는 버린다."""
    def area(b):
        return max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    kept = []
    for word in words:
        _, b, _ = word
        h = b[3] - b[1]
        inside = False
        for other in words:
            o = other[1]
            if other is word or (o[3] - o[1]) < h * 1.3:
                continue
            cross = (max(0, min(b[2], o[2]) - max(b[0], o[0])) *
                     max(0, min(b[3], o[3]) - max(b[1], o[1])))
            if cross >= 0.6 * area(b):
                inside = True
                break
        if not inside:
            kept.append(word)
    return kept


def rows(words):
    """MuPDF는 OCR 단어를 각각 별도 줄로 돌려주기도 한다('Tour' / 'API' / '장소').
    세로로 절반 이상 겹치는 단어를 한 줄로 모으고 왼쪽부터 정렬한다."""
    lines = []
    for word in sorted(words, key=lambda w: ((w[1][1] + w[1][3]) / 2, w[1][0])):
        _, (x0, y0, x1, y1), _ = word
        for line in lines:
            top, bottom = line['band']
            overlap = min(bottom, y1) - max(top, y0)
            if overlap >= 0.5 * min(bottom - top, y1 - y0):
                line['words'].append(word)
                line['band'] = (min(top, y0), max(bottom, y1))
                break
        else:
            lines.append({'band': (y0, y1), 'words': [word]})
    return [sorted(line['words'], key=lambda w: w[1][0]) for line in lines]


def segments(words, gap_ratio=1.5, walls=()):
    """한 줄의 단어를 띄어쓰기로 이은 구간으로 묶는다. 글자 높이의 gap_ratio배보다 먼 간격(단 구분)이나
    표의 세로선(walls: (x, y0, y1))이 사이에 있으면 구간을 나눈다. 반환: [(문자열, bbox, 글자크기)]."""
    heights = sorted(b[3] - b[1] for _, b, _ in words)
    limit = heights[len(heights) // 2] * gap_ratio
    groups = [[words[0]]]
    for prev, word in zip(words, words[1:]):
        a, b = prev[1], word[1]
        wall = any(a[2] - 1 <= x <= b[0] + 1 and top < max(a[3], b[3]) and bottom > min(a[1], b[1])
                   for x, top, bottom in walls)
        if wall or b[0] - a[2] > limit:
            groups.append([])
        groups[-1].append(word)
    return [(' '.join(w for w, _, _ in g),
             (g[0][1][0], min(b[1] for _, b, _ in g), g[-1][1][2], max(b[3] for _, b, _ in g)),
             max(s for _, _, s in g)) for g in groups]


def ocr_page(page, target, tessdata, warnings):
    if (page.rect.width * page.rect.height) * (300 / 72) ** 2 > 60_000_000:
        raise ValueError('OCR 페이지가 너무 큽니다. A4/A3 크기의 사본으로 다시 시도하세요.')
    # 실제 보이는 방향으로 정규화하여 텍스트 좌표와 페이지 크기를 맞춘다.
    with pymupdf.open() as raster:
        image = page.get_pixmap(dpi=300, colorspace=pymupdf.csRGB, alpha=False)
        rp = raster.new_page(width=page.rect.width, height=page.rect.height)
        # 표 선이 문자를 가리지 않도록 OCR용 복사본에서 긴 선만 제거.
        import cv2
        import numpy as np
        pixels=np.frombuffer(image.samples,dtype=np.uint8).reshape(image.height,image.width,3)
        gray=cv2.cvtColor(pixels,cv2.COLOR_RGB2GRAY)
        ink=cv2.threshold(gray,0,255,cv2.THRESH_BINARY_INV+cv2.THRESH_OTSU)[1]
        horizontal=cv2.morphologyEx(ink,cv2.MORPH_OPEN,
            cv2.getStructuringElement(cv2.MORPH_RECT,(max(60,image.width//25),1)))
        vertical=cv2.morphologyEx(ink,cv2.MORPH_OPEN,
            cv2.getStructuringElement(cv2.MORPH_RECT,(1,max(60,image.height//25))))
        clean=gray.copy()
        clean[cv2.bitwise_or(horizontal,vertical)>0]=255
        ok,png=cv2.imencode('.png',clean)
        if not ok: raise RuntimeError('OCR 이미지 준비 실패')
        rp.insert_image(rp.rect,stream=png.tobytes())
        tp = rp.get_textpage_ocr(language=ocr_language(), dpi=300, full=True, tessdata=str(tessdata))
        ocr_lines = spaced_lines(rp.get_text('rawdict', textpage=tp, sort=True))
        lines = grid_lines(page)
        walls = [(s[0], min(s[1], e[1]), max(s[1], e[1])) for s, e in lines if abs(s[0] - e[0]) < 1]
        text = '\n'.join('  '.join(s for s, _, _ in segments(words, walls=walls)) for words in ocr_lines)
        if not text.strip():
            target.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
            warnings.append('OCR에서 글자를 찾지 못해 원본 페이지 모양을 유지했습니다. 편집 가능한 글자는 없습니다.')
            return text, 0
        dest = target.new_page(width=rp.rect.width, height=rp.rect.height)
        font = pymupdf.Font('korea')
        for words in ocr_lines:
            # 단어를 하나씩 넣으면 pdf2docx가 단어 사이를 탭으로 바꾼다.
            # 보통 띄어쓰기는 한 문자열로 묶고, 표 칸처럼 크게 떨어진 곳에서만 나눈다.
            for value, (x0, y0, x1, y1), span_size in segments(words, walls=walls):
                size = min(max(4, span_size), max(4, (y1-y0)*0.85))
                advance = font.text_length(value, fontsize=size)
                if advance > 0:
                    size *= min(1, max(1, x1-x0)/advance)
                baseline = min(y1, y0 + (y1-y0)*0.85)
                dest.insert_text((max(0,x0), baseline), value, fontname='korea', fontsize=max(2,size))
        for start, end in lines:
            dest.draw_line(start, end, color=(0,0,0), width=0.5)
        warnings.append('OCR 적용: 오인식·띄어쓰기·표 병합을 확인하세요. 사진/도장/손글씨/수식의 모양은 원본 PDF에서 확인하세요.')
        if lines:
            warnings.append('스캔 표의 선을 추정했습니다. 셀 구조가 원본과 다를 수 있습니다.')
        return text, len(lines)


def docx_text(path):
    from docx import Document
    doc = Document(path)
    texts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            texts.extend(cell.text for cell in row.cells)
    return '\n'.join(texts)


def prepare(pdf, output, mode='auto', log=print):
    from pdf2docx import Converter
    from docx_compat import normalize_docx
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    normalized_pdf = output / '.editable.pdf'
    docx_path = output / '편집용.docx'
    report = {'pages': [], 'warnings': [], 'ocr_mode': mode, 'ocr_language':ocr_language()}
    expected = []
    tessdata = None
    with open_pdf(pdf) as source, pymupdf.open() as target:
        if not source.is_pdf or source.needs_pass or not len(source):
            raise ValueError('암호가 있거나 읽을 수 없는 PDF입니다.')
        for i, page in enumerate(source):
            notes = []
            use_ocr = needs_ocr(page, mode)
            log(f'{i+1}/{len(source)}쪽: ' + ('한국어 OCR' if use_ocr else '원문 글자/표 추출'))
            if use_ocr:
                if tessdata is None:
                    tessdata = verify_models()
                text, lines = ocr_page(page, target, tessdata, notes)
            else:
                target.insert_pdf(source, from_page=i, to_page=i)
                text = page.get_text(sort=True)
                lines = 0
            expected.append(text)
            report['pages'].append({'page': i+1, 'ocr':use_ocr, 'characters':len(text), 'grid_lines':lines, 'warnings':notes})
        target.save(normalized_pdf)
    engine = Converter(str(normalized_pdf))
    try:
        engine.convert(str(docx_path), multi_processing=False, parse_stream_table=False,
                       ignore_page_error=False, raw_exceptions=True,
                       line_break_width_ratio=1.0)
    finally:
        engine.close()
    report['layout_repairs'] = normalize_docx(docx_path)
    if report['layout_repairs']['tables_unresolved']:
        report['warnings'].append('일부 표의 열 너비를 확정하지 못했습니다. 원본 표와 비교하세요.')
    extracted = '\n\n'.join(expected)
    (output / '추출문자.txt').write_text(extracted, encoding='utf-8-sig')
    report['docx_text_retention'] = round(text_coverage(extracted, docx_text(docx_path)),4)
    if report['docx_text_retention'] < 0.97:
        report['warnings'].append('추출 문자 일부가 편집용 문서에서 누락되었을 수 있습니다. 추출문자.txt와 비교하세요.')
    if any(p['ocr'] for p in report['pages']):
        report['warnings'].append('OCR 결과는 원본 대조가 필요합니다. 문자 보존 비율은 OCR 정확도를 의미하지 않습니다.')
    report['warnings'].append('PDF에서 복원한 문서이므로 줄바꿈/쪽수/표/수식/글꼴이 달라질 수 있습니다.')
    normalized_pdf.unlink(missing_ok=True)
    return docx_path, report
