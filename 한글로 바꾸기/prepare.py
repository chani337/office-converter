"""PDF 분석/OCR/편집용 DOCX. OCR 결과는 원문으로 보정하거나 추측하지 않는다."""
from collections import Counter
import functools
import hashlib
import io
import json
import os
from pathlib import Path
import re
import unicodedata
import pymupdf

BASE = Path(__file__).resolve().parent
# OCR 글자 상자의 한글 잉크 폭은 실제 글자 크기의 약 87%다(실측 0.83~0.90).
INK_RATIO = 0.87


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


def lighten_shading(gray):
    """표 머리글 같은 회색 음영 영역의 배경만 흰색으로 바꾸고 글자/테두리는 남긴다.
    음영을 그대로 두면 선 제거 단계가 영역 전체를 '굵은 선'으로 보고 글자째 지운다.
    반환: (밝힌 이미지, [(x, y, w, h, 배경밝기)] 픽셀 단위)."""
    import cv2
    import numpy as np
    size = max(4, gray.shape[1] // 300)  # A4 300dpi 기준 8px(약 0.7mm)보다 두꺼운 칠
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    solid = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (size, size)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(solid)
    light = gray.copy()
    shades = []
    for i in range(1, count):
        x, y, w, h, _ = stats[i]
        if w < size * 6 or h < size * 2:
            continue
        region = light[y:y+h, x:x+w]
        inside = labels[y:y+h, x:x+w] == i
        background = int(np.median(region[inside]))
        if background < 90:  # 검게 칠한 영역이나 굵은 글씨: 음영이 아님
            continue
        # 배경과 비슷한 밝기만 흰색으로. 글자와 테두리는 배경보다 충분히 어둡다.
        region[inside & (region >= background - 35)] = 255
        shades.append((int(x), int(y), int(w), int(h), background))
    return light, shades


def page_layout(page, dpi=150):
    """스캔본의 긴 수평/수직 선과 음영 영역 검출. 복잡한 병합 표의 완전 복원은 보장하지 않음.
    반환: (선 목록 [((x0,y0),(x1,y1))], 음영 목록 [(Rect, 밝기 0~1)]) 포인트 단위."""
    import cv2
    import numpy as np
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    pixels, shaded = lighten_shading(pixels)
    ink = cv2.threshold(pixels, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    scale = 72 / dpi
    shades = [(pymupdf.Rect(x*scale, y*scale, (x+w)*scale, (y+h)*scale), bg/255) for x, y, w, h, bg in shaded]
    return _lines(ink, pix, dpi), shades


def grid_lines(page, dpi=150):
    return page_layout(page, dpi)[0]


def _lines(ink, pix, dpi):
    import cv2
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


def char_em(glyphs):
    """한 줄의 글자 크기(1em, 포인트) 추정. OCR 줄 높이는 잡글자 조각이 합쳐지면 부풀기 때문에
    (11pt 줄이 16pt로) 높이 대신 한글 음절 폭(=1em)을 쓴다. 한글이 없으면 영문 평균 폭으로 추정."""
    def median(values):
        values = sorted(values)
        return values[len(values) // 2] if values else 0
    heights = median(b[3] - b[1] for _, b in glyphs)
    if not heights:
        return 0
    hangul = median(b[2] - b[0] for v, b in glyphs if '가' <= v <= '힣' and b[2] > b[0])
    # 잉크 폭은 실제 글자 크기보다 조금 작지만, 키우면 위아래 줄이 겹쳐 pdf2docx가 줄을 버린다.
    em = hangul or median(b[2] - b[0] for _, b in glyphs if b[2] > b[0]) / 0.55
    return min(em, heights * 1.1) if em > 0 else heights


def ink_band(ink, box, scale, em):
    """OCR 줄 상자는 실제 글자보다 2배 가까이 높게 나와(9pt 글자에 16~22pt) 위아래 줄과 겹친다.
    상자 안의 실제 잉크(글자) 행에서 가장 진한 띠의 위아래만 돌려준다. 한글 자모 사이의
    작은 틈(0.3em 이하)은 같은 띠로 본다."""
    import numpy as np
    height, width = ink.shape
    x0, x1 = max(0, int(box[0] * scale)), min(width, int(box[2] * scale) + 1)
    y0, y1 = max(0, int(box[1] * scale)), min(height, int(box[3] * scale) + 1)
    if x1 - x0 < 1 or y1 - y0 < 2:
        return box[1], box[3]
    profile = ink[y0:y1, x0:x1].sum(axis=1)
    filled = np.flatnonzero(profile)
    if not len(filled):
        return box[1], box[3]
    merge = max(2, em * scale * 0.3)
    bands, start, prev = [], filled[0], filled[0]
    for row in filled[1:]:
        if row - prev > merge:
            bands.append((start, prev))
            start = row
        prev = row
    bands.append((start, prev))
    top, bottom = max(bands, key=lambda b: profile[b[0]:b[1] + 1].sum())
    return (y0 + top) / scale, (y0 + bottom + 1) / scale


def hangul_pitch(chars):
    """이웃한 한글 음절 왼쪽 끝 사이 거리의 중앙값(없으면 0). Tesseract가 글자 상자를 잉크에 딱 맞게
    주는 줄은 음절 폭이 실제 글자 크기의 65% 정도라, 띄어쓰기 기준은 폭보다 글자 간격으로 잡아야 한다."""
    hangul = lambda v: '가' <= v <= '힣'
    visible = [(v, b) for v, b in chars if v.strip()]
    steps = sorted(b2[0] - b1[0] for (v1, b1), (v2, b2) in zip(visible, visible[1:])
                   if hangul(v1) and hangul(v2) and b2[0] > b1[0])
    return steps[len(steps) // 2] if len(steps) >= 3 else 0


def spaced_lines(raw, gap_ratio=0.5, ink=None, scale=300 / 72):
    """MuPDF의 OCR 텍스트층에는 단어 사이 공백 문자가 없다(예: '본 문서는' → '본문서는').
    Tesseract가 남긴 글자 간격으로 단어를 나눈다. ink(OCR에 넣은 이미지의 글자 마스크)가 있으면
    줄 상자의 높이를 실제 글자 위치로 줄인다. 반환: 줄마다 [(단어, bbox, 글자크기)]."""
    lines = []
    for block in raw.get('blocks', []):
        for line in block.get('lines', []):
            chars = [(unicodedata.normalize('NFC', c['c']).replace('\x00', ''), c['bbox'])
                     for span in line['spans'] for c in span['chars']]
            em = char_em([(v, b) for v, b in chars if v.strip()])
            if not em:
                continue
            # MuPDF는 OCR 줄 마지막 글자의 상자를 줄 끝까지 늘리기도 한다('운' 폭 11pt → 45pt).
            # 그대로 두면 옆 단어와 겹쳐 잡글자로 오인되므로 글자 한 개 폭으로 자른다.
            chars = [(v, (b[0], b[1], b[0] + em * (1.0 if '\uac00' <= v <= '\ud7a3' else 0.7), b[3])
                      if b[2] - b[0] > em * 1.5 else b) for v, b in chars]
            if ink is not None:
                visible = [b for v, b in chars if v.strip()]
                top, bottom = ink_band(ink, (min(b[0] for b in visible), min(b[1] for b in visible),
                                             max(b[2] for b in visible), max(b[3] for b in visible)), scale, em)
                chars = [(v, (b[0], top, b[2], bottom)) for v, b in chars]
            limit = gap_ratio * max(em, min(hangul_pitch(chars), em * 1.6))
            words, current, prev = [], [], None
            for value, bbox in chars:
                if not value.strip():
                    if current:
                        words.append(current)
                        current = []
                    continue
                if current and prev is not None and bbox[0] - prev[2] > limit:
                    words.append(current)
                    current = []
                current.append((value, bbox))
                prev = bbox
            if current:
                words.append(current)
            line_words = []
            for word in words:
                text = ''.join(v for v, _ in word)
                box = (min(b[0] for _, b in word), min(b[1] for _, b in word),
                       max(b[2] for _, b in word), max(b[3] for _, b in word))
                # 표 선이 남아 읽힌 '|' 같은 폭 없는 잡글자는 버린다.
                if set(text) <= set('|¦│') and box[2] - box[0] < em * 0.3:
                    continue
                line_words.append((text, box, em))
            if line_words:
                lines.append(line_words)
    kept = {id(w) for w in drop_fragments([w for line in lines for w in line])}
    return rows([[w for w in line if id(w) in kept] for line in lines])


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


def rows(lines):
    """같은 높이의 OCR 줄을 한 줄로 모은다. MuPDF는 단어를 각각 별도 줄로 돌려주기도 하고
    ('Tour' / 'API' / '장소'), Tesseract는 같은 글자를 두 번 읽기도 한다('매일 매일').
    글자가 많은 줄부터 배치하고, 이미 배치된 단어와 가로로 겹치는 단어(중복 읽기)는 버린다."""
    def collide(a, b):
        cross = min(a[2], b[2]) - max(a[0], b[0])
        return cross > 0.5 * max(1e-6, min(a[2] - a[0], b[2] - b[0]))
    placed = []
    for line in sorted((l for l in lines if l), key=lambda l: -sum(len(w[0]) for w in l)):
        top, bottom = min(w[1][1] for w in line), max(w[1][3] for w in line)
        target = None
        for row in placed:
            overlap = min(bottom, row['band'][1]) - max(top, row['band'][0])
            if overlap >= 0.5 * min(bottom - top, row['band'][1] - row['band'][0]):
                target = row
                break
        if target is None:
            placed.append({'band': (top, bottom), 'words': list(line)})
            continue
        for word in line:
            if not any(collide(word[1], other[1]) for other in target['words']):
                target['words'].append(word)
    placed.sort(key=lambda r: (r['band'][0] + r['band'][1]) / 2)
    return [sorted(row['words'], key=lambda w: w[1][0]) for row in placed]


def segments(words, gap_ratio=1.5, walls=()):
    """한 줄의 단어를 띄어쓰기로 이은 구간으로 묶는다. 글자 높이의 gap_ratio배보다 먼 간격(단 구분)이나
    표의 세로선(walls: (x, y0, y1))이 사이에 있으면 구간을 나눈다. 반환: [(문자열, bbox, 글자크기)]."""
    sizes = sorted(s for _, _, s in words)
    limit = sizes[len(sizes) // 2] * gap_ratio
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
             sorted(s for _, _, s in g)[len(g) // 2]) for g in groups]


@functools.lru_cache(maxsize=1)
def ocr_font():
    """OCR 글자를 넣을 글꼴. DOCX와 한글에서는 돋움으로 보이므로 중간 PDF도 돋움 폭이어야
    pdf2docx가 잡는 여백·들여쓰기와 실제 줄 길이가 맞는다(Droid는 공백·영문이 좁아 줄 끝 단어가 넘쳤다).
    돋움이 없는 환경에서는 PyMuPDF 내장 한글 글꼴(Droid Sans Fallback)을 쓴다."""
    try:
        from fontTools.ttLib import TTCollection
        fonts = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts' / 'gulim.ttc'
        for face in TTCollection(str(fonts), lazy=True).fonts:
            if face['name'].getDebugName(1) == 'Dotum':
                # 한글은 돋움 공백을 글꼴 파일의 0.334em이 아니라 0.5em으로 그린다(실측). 다른 글자는 파일과 같다.
                space = face.getBestCmap()[32]
                face['hmtx'][space] = (face['head'].unitsPerEm // 2, face['hmtx'][space][1])
                data = io.BytesIO()
                face.save(data)
                return pymupdf.Font(fontbuffer=data.getvalue())
    except Exception:
        pass
    return pymupdf.Font('korea')


def fitted_sizes(pieces, snap=(0.8, 1.25), tolerance=0.92, rooms=None):
    """OCR 구간마다 글자 크기를 정한다. 본문 크기와 비슷한 구간은 본문 크기로 맞춰
    줄마다 글자 크기가 들쭉날쭉하지 않게 하고, 쓸 수 있는 폭(rooms, 없으면 원래 폭)을 넘치면 줄인다."""
    font = ocr_font()
    rooms = rooms or [0] * len(pieces)
    if not pieces:
        return []
    weighted = sorted((size, len(value)) for value, _, size in pieces)
    half, seen, body = sum(n for _, n in weighted) / 2, 0, weighted[-1][0]
    for size, n in weighted:
        seen += n
        if seen >= half:
            body = size
            break
    # 글자 폭으로 잰 크기는 OCR이 글자마다 띄어 읽은 줄에서 크게 어긋나지만 줄 높이는 안정적이다.
    # 높이가 본문 줄과 비슷하면 크기가 튀어도 본문으로 본다.
    heights = sorted(box[3] - box[1] for _, box, size in pieces if snap[0] * body <= size <= snap[1] * body)
    body_height = heights[len(heights) // 2] if heights else 0
    planned = []
    for (value, box, size), room in zip(pieces, rooms):
        if snap[0] * body <= size <= snap[1] * body or (
                body_height and abs((box[3] - box[1]) / body_height - 1) <= 0.12):
            size = body
        advance = font.text_length(value, fontsize=size)
        ratio = min(1, max(1, box[2] - box[0], room) / advance) if advance > 0 else 1
        planned.append((value, box, size, ratio, size == body, room))
    ratios = sorted(r for _, _, _, r, is_body, _ in planned if is_body)
    common = ratios[len(ratios) // 2] if ratios else 1
    result = []
    for value, box, size, ratio, is_body, room in planned:
        # 본문 구간은 같은 비율로 줄여 크기를 통일한다. 표 칸 밖은 약간의 넘침을 허용하지만,
        # 표 칸 안에서 칸 선이나 다음 구간을 넘으면 pdf2docx가 넘친 글자를 버린다.
        if is_body and ratio >= common * tolerance:
            ratio = min(common, ratio) if room else common
        result.append((value, box, max(2, size * ratio)))
    return result


def cell_room(pieces, walls, gap=2):
    """표 칸 안의 구간이 오른쪽 칸 선(또는 다음 구간)까지 쓸 수 있는 폭. 표 밖은 0(원래 폭 유지).
    원본 글꼴보다 넓은 글꼴로 OCR 상자 폭에 억지로 맞추면 칸 글자가 5pt대로 작아진다."""
    rooms = []
    for line in pieces:
        for i, (_, (x0, y0, x1, y1), _) in enumerate(line):
            right = [x for x, top, bottom in walls if x >= x1 - 1 and top < y1 and bottom > y0]
            if not right:
                rooms.append(0)
                continue
            if i + 1 < len(line):
                right.append(line[i + 1][1][0])
            rooms.append(max(0, min(right) - x0 - gap))
    return rooms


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
        gray,_=lighten_shading(cv2.cvtColor(pixels,cv2.COLOR_RGB2GRAY))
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
        ocr_lines = spaced_lines(rp.get_text('rawdict', textpage=tp, sort=True),
                                 ink=clean < 128, scale=image.width / page.rect.width)
        lines, shades = page_layout(page)
        walls = [(s[0], min(s[1], e[1]), max(s[1], e[1])) for s, e in lines if abs(s[0] - e[0]) < 1]
        # 단어를 하나씩 넣으면 pdf2docx가 단어 사이를 탭으로 바꾼다.
        # 보통 띄어쓰기는 한 문자열로 묶고, 표 칸처럼 크게 떨어진 곳에서만 나눈다.
        pieces = [segments(words, walls=walls) for words in ocr_lines]
        text = '\n'.join('  '.join(s for s, _, _ in line) for line in pieces)
        if not text.strip():
            target.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
            warnings.append('OCR에서 글자를 찾지 못해 원본 페이지 모양을 유지했습니다. 편집 가능한 글자는 없습니다.')
            return text, 0
        dest = target.new_page(width=rp.rect.width, height=rp.rect.height)
        # 내장 이름 'korea'로 넣으면 영문·숫자·공백까지 1em 고정폭이 되어 계획한 폭과 어긋난다.
        # 글꼴을 파일로 넣어야 글자별 실제 폭이 PDF에 기록된다.
        dest.insert_font(fontname='ocrkr', fontbuffer=ocr_font().buffer)
        for rect, brightness in shades:
            dest.draw_rect(rect, color=None, fill=(brightness,)*3, width=0)
        # 처음부터 원래 크기로 넣는다(잉크 폭 → 글자 크기). 작게 넣으면 pdf2docx가 여백과 들여쓰기를
        # 좁은 줄에 맞춰 잡아, 나중에 글자를 키우면 줄 끝 단어가 넘친다.
        flat = [(v, b, size / INK_RATIO) for line in pieces for v, b, size in line]
        for value, (x0, y0, x1, y1), size in fitted_sizes(flat, rooms=cell_room(pieces, walls)):
            baseline = min(y1, y0 + (y1-y0)*0.85)
            dest.insert_text((max(0,x0), baseline), value, fontname='ocrkr', fontsize=size)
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
    seen = set()
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                # 병합된 칸은 python-docx가 칸 수만큼 반복해 돌려준다. 한 번만 센다.
                # id()는 임시 객체끼리 재사용될 수 있어 요소 자체를 보관해 비교한다.
                if cell._tc not in seen:
                    seen.add(cell._tc)
                    texts.append(cell.text)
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
