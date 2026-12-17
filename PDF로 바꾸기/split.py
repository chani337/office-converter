"""Windows 한글 문서 → 임시 PDF → 전체 PDF 및 페이지별 JPG/PDF. 원본 보존."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import converter
import logging
from logging.handlers import RotatingFileHandler
from runtime import exclusive_lock, AlreadyRunning, emit, flat_name, publish_flat

BASE = Path(__file__).resolve().parent

def log(message):
    logging.getLogger('pdfsplit').info(message)

def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()

FLAT_FOLDER = 'PDF만 모아보기'
EXTRA_OUTPUTS = ('pages', 'jpg')  # 페이지별 PDF, 페이지별 JPG. 전체 PDF는 항상 만든다.


def open_pdf(path):
    """PDF를 연다. 깨진 PDF는 MuPDF가 예외 안에 파일 핸들을 쥔 채로 실패해, 예외가 전파되는 동안
    Windows에서 임시 폴더를 지우지 못한다(WinError 32, '.작업-' 폴더가 남고 원래 오류도 가려짐).
    예외를 놓아 핸들을 닫은 뒤 원래 내용을 담은 ValueError로 다시 알린다."""
    import gc
    import pymupdf
    try:
        return pymupdf.open(path)
    except Exception as exc:
        message = str(exc)
    gc.collect()
    raise ValueError('손상되었거나 PDF가 아닌 파일입니다. ' + message)


def render(pdf, folder, stem, dpi=200, pdf_folder=None):
    """페이지별 JPG(folder)와 페이지별 PDF(pdf_folder). None인 출력은 만들지 않는다."""
    import pymupdf
    names = []
    with open_pdf(pdf) as doc:
        if not doc.is_pdf or doc.needs_pass or not len(doc):
            raise ValueError('암호가 있거나 페이지가 없는 PDF입니다.')
        for number, page in enumerate(doc, 1):
            name = f'{stem}_{number:03d}.jpg'
            if folder is not None:
                pixels = page.rect.width * page.rect.height * (dpi / 72) ** 2
                if pixels > 80_000_000:
                    raise ValueError('페이지가 너무 큽니다. --dpi 값을 낮춰 다시 실행하세요.')
                page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False).save(
                    folder / name, jpg_quality=95)
            if pdf_folder is not None:
                with pymupdf.open() as single:
                    single.insert_pdf(doc, from_page=number - 1, to_page=number - 1)
                    single.save(pdf_folder / f'{stem}_{number:03d}.pdf', garbage=4, deflate=True)
            names.append(name)
    return names


def _nonempty(path):
    return path.is_file() and path.stat().st_size > 0


def _safe_names(values, suffix=''):
    return (isinstance(values, list) and values
            and all(isinstance(n, str) and n and Path(n).name == n and n.endswith(suffix) for n in values))


def _manifests(relative, dirs):
    """같은 원본의 완료 기록들: (기록 파일, 내용, 결과 폴더 이름). 최신 기록부터."""
    found = []
    # 버전 5: 전체 PDF 폴더. 버전 4(이전 판): 페이지별 JPG 폴더.
    for root in (dirs['full'], dirs['jpg']):
        if not root.is_dir():
            continue
        for candidate in root.iterdir():
            manifest = candidate / '.complete.json'
            try:
                data = json.loads(manifest.read_text(encoding='utf-8'))
                if isinstance(data, dict) and data.get('source') == relative.as_posix():
                    found.append((manifest.stat().st_mtime_ns, manifest, data, candidate.name))
            except (OSError, ValueError):
                continue
    found.sort(key=lambda item: item[0], reverse=True)
    return [item[1:] for item in found]


def _usable(data, name, stem, fingerprint, dpi, outputs, dirs):
    try:
        if data.get('hash') != fingerprint:
            return False
        if data.get('version') == 5:
            stems = data['pages']
            recorded = set(data['outputs'])
            if not _safe_names(stems) or not outputs <= recorded:
                return False
        elif data.get('version') == 4:
            if not _safe_names(data['pages'], '.jpg'):
                return False
            stems = [n[:-4] for n in data['pages']]
        else:
            return False
        if 'jpg' in outputs and data['dpi'] != dpi:
            return False
        if not _nonempty(dirs['full'] / name / (stem + '.pdf')):
            return False
        if 'pages' in outputs and not all(_nonempty(dirs['pages'] / name / (s + '.pdf')) for s in stems):
            return False
        if 'jpg' in outputs and not all(_nonempty(dirs['jpg'] / name / (s + '.jpg')) for s in stems):
            return False
        return len(stems)
    except (OSError, KeyError, TypeError, AttributeError):
        return False


def _flat_target(src, dirs, previous):
    ext = src.suffix.lower().lstrip('.')
    return flat_name(dirs['flat'], src.stem, '.pdf', ext, previous)


def process(src, watch, output, engine, dpi=200, outputs=EXTRA_OUTPUTS):
    outputs = set(outputs)
    relative = src.relative_to(watch)
    events = output.parent
    # 확장자를 포함한 원본 이름별 폴더 → 같은 이름의 HWP/HWPX/PDF도 충돌하지 않음.
    dirs = {'full': output / '전체 PDF' / relative.parent,
            'pages': output / '페이지별 PDF' / relative.parent,
            'jpg': output / '페이지별 JPG' / relative.parent,
            'flat': output / FLAT_FOLDER / relative.parent}
    dirs['full'].mkdir(parents=True, exist_ok=True)
    for key in outputs:
        dirs[key].mkdir(parents=True, exist_ok=True)
    fingerprint = digest(src)
    previous_flat = None
    for manifest, data, name in _manifests(relative, dirs):
        flat = data.get('flat')
        if previous_flat is None and isinstance(flat, str) and Path(flat).name == flat:
            previous_flat = flat
        pages = _usable(data, name, src.stem, fingerprint, dpi, outputs, dirs)
        if not pages:
            continue
        flat_path = dirs['flat'] / flat if isinstance(flat, str) else None
        if flat is None:
            # 이전 판으로 만든 결과도 모아보기에 한 번 채워 둔다. 사용자가 지운 사본은 다시 만들지 않는다.
            try:
                target = _flat_target(src, dirs, previous_flat)
                flat_path = publish_flat(dirs['full'] / name / (src.stem + '.pdf'), dirs['flat'], target)
                data['flat'] = target
                manifest.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            except OSError as exc:
                log(f'모아보기 저장 보류: {src.name} — {exc}')
        emit(events, 'skip', engine='pdf', source=relative.as_posix(), pages=pages,
             result=str(dirs['full'] / name / (src.stem + '.pdf')),
             flat=str(flat_path) if flat_path and flat_path.is_file() else None)
        return False
    log('변환 중: ' + str(relative))
    emit(events, 'start', engine='pdf', source=relative.as_posix())
    import shutil
    with tempfile.TemporaryDirectory(prefix='.작업-', dir=dirs['full']) as tmp:
        tmp = Path(tmp)
        source_dir = tmp / 'source'
        source_dir.mkdir()
        snapshot = source_dir / ('input' + src.suffix.lower())
        copy_snapshot(src, snapshot)
        if digest(snapshot) != fingerprint:
            raise RuntimeError('복사 중 원본이 변경되었습니다. 다시 시도합니다.')
        pdf = tmp / 'intermediate.pdf'
        engine.convert(str(snapshot), str(pdf))
        staged = {'full': tmp / 'full_pdf', 'pages': tmp / 'pdf_pages', 'jpg': tmp / 'pages'}
        for key in ('full', *sorted(outputs)):
            staged[key].mkdir()
        names = render(pdf, staged['jpg'] if 'jpg' in outputs else None, src.stem, dpi,
                       staged['pages'] if 'pages' in outputs else None)
        pdf.rename(staged['full'] / (src.stem + '.pdf'))
        if digest(src) != fingerprint:
            raise RuntimeError('변환 중 원본이 변경되었습니다. 다시 시도합니다.')
        destination = src.name
        index = 1
        while any((dirs[key] / destination).exists() for key in ('full', 'pages', 'jpg')):
            destination = f'{src.name} ({index})'
            index += 1
        published = []
        flat_created = None
        try:
            for key in sorted(outputs):
                staged[key].rename(dirs[key] / destination)
                published.append(dirs[key] / destination)
            record = {'source': relative.as_posix(), 'hash': fingerprint, 'version': 5,
                      'dpi': dpi, 'pages': [n[:-4] for n in names], 'outputs': sorted(outputs)}
            flat_path = None
            try:
                target = _flat_target(src, dirs, previous_flat)
                existed = (dirs['flat'] / target).exists()
                flat_path = publish_flat(staged['full'] / (src.stem + '.pdf'), dirs['flat'], target)
                flat_created = None if existed else flat_path
                record['flat'] = target
            except OSError as exc:
                # PDF 보기 프로그램이 이전 사본을 열고 있으면 교체할 수 없다. 다음 확인 때 다시 시도.
                log(f'모아보기 저장 보류: {src.name} — {exc}')
            # 완료 기록이 든 전체 PDF 폴더를 마지막에 게시한다.
            (staged['full'] / '.complete.json').write_text(
                json.dumps(record, ensure_ascii=False), encoding='utf-8')
            staged['full'].rename(dirs['full'] / destination)
        except BaseException:
            # 이번 실행에서 게시한 폴더만 되돌린다.
            for final in reversed(published):
                shutil.rmtree(final)
            if flat_created is not None:
                flat_created.unlink(missing_ok=True)
            raise
    made = ['전체 PDF 1개']
    if 'pages' in outputs:
        made.append(f'페이지별 PDF {len(names)}개')
    if 'jpg' in outputs:
        made.append(f'JPG {len(names)}장')
    log(f'완료: {relative} → ' + ' + '.join(made) + f' ({destination})')
    emit(events, 'done', engine='pdf', source=relative.as_posix(), pages=len(names),
         result=str(dirs['full'] / destination / (src.stem + '.pdf')),
         flat=str(flat_path) if flat_path else None)
    return True

def copy_snapshot(src, dst):
    """Windows에서는 쓰기 중인 입력을 열지 않는다."""
    if os.name != 'nt':
        import shutil
        shutil.copy2(src, dst)
        return
    import win32file
    import win32con
    handle = win32file.CreateFile(str(src), win32con.GENERIC_READ,
        win32con.FILE_SHARE_READ, None, win32con.OPEN_EXISTING,
        win32con.FILE_ATTRIBUTE_NORMAL, None)
    try:
        with dst.open('wb') as stream:
            while True:
                _, block = win32file.ReadFile(handle, 1024 * 1024)
                if not block:
                    break
                stream.write(block)
    finally:
        handle.Close()


def setup_logging():
    import sys
    logger = logging.getLogger('pdfsplit')
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    stream = logging.StreamHandler(sys.stdout) if sys.stdout is not None else None
    logfile = RotatingFileHandler(BASE / '실행기록.log', maxBytes=2_000_000,
                                  backupCount=2, encoding='utf-8')
    for handler in ([stream] if stream is not None else []) + [logfile]:
        handler.setFormatter(logging.Formatter('[%(asctime)s] %(message)s', '%H:%M:%S'))
        logger.addHandler(handler)


def signature(path):
    st = path.stat()
    return (st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def scan_files(watch):
    # 링크를 통한 폴더 외부 입력이나 순환 경로는 따라가지 않는다.
    for root, dirs, files in os.walk(watch):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.')
                         and not (Path(root) / d).is_symlink())
        for name in sorted(files):
            path = Path(root) / name
            if (path.suffix.lower() in converter.SUPPORTED_EXTS
                    and not name.startswith(('~', '.')) and not path.is_symlink()):
                yield path


def run(watch, output, args):
    observations = {}
    completed = {}
    retries = {}
    failed = set()
    first_seen = {}
    initial = set(scan_files(watch)) if args.once else None
    cfg = {'convert_timeout_sec': args.timeout}
    with converter.Converter(cfg, log=log) as engine:
        while True:
            if (BASE / '.stop-request').exists():
                log('종료 요청을 받아 감시를 종료했습니다.')
                return 0
            pending = False
            live = set()
            for src in scan_files(watch):
                if (BASE / '.stop-request').exists():
                    log('현재 파일 처리를 마치고 종료했습니다.')
                    return 0
                if initial is not None and src not in initial:
                    continue
                live.add(src)
                try:
                    sig = signature(src)
                    now = time.monotonic()
                    first_seen.setdefault(src, now)
                    old_sig, since = observations.get(src, (None, now))
                    if sig != old_sig:
                        observations[src] = (sig, now)
                        retries.pop(src, None)
                        completed.pop(src, None)
                        failed.discard(src)
                        since = now
                    # 3초 동안 크기와 수정 시간이 모두 그대로인 파일만 처리.
                    if now - since < 3:
                        if args.once and now - first_seen[src] > 60:
                            failed.add(src)
                            log(f'건너뜀: {src.name} — 60초 동안 복사가 완료되지 않았습니다.')
                            continue
                        pending = True
                        continue
                    attempts, next_try = retries.get(src, (0, 0))
                    if attempts >= 3:
                        continue
                    if now < next_try:
                        pending = True
                        continue
                    if src in completed and now < completed[src]:
                        continue
                    if not sig[0]:
                        raise ValueError('비어 있는 파일입니다.')
                    process(src, watch, output, engine, args.dpi,
                            getattr(args, 'outputs', EXTRA_OUTPUTS))
                    # 기존 파일을 매 2초마다 다시 해시/대기하지 않는다.
                    # 결과 삭제 여부는 30초마다 재확인한다.
                    completed[src] = time.monotonic() + 30
                    retries.pop(src, None)
                    failed.discard(src)
                except converter.ConversionTimeout as exc:
                    retries[src] = (3, 0)
                    failed.add(src)
                    log(f'변환 중지: {src.name} — {exc}')
                    emit(output.parent, 'fail', engine='pdf', source=src.relative_to(watch).as_posix(),
                         error=str(exc), final=True)
                except Exception as exc:
                    count = retries.get(src, (0, 0))[0] + 1
                    retries[src] = (3 if args.once else count, time.monotonic() + 30)
                    failed.add(src)
                    action = '파일 수정 또는 프로그램 재실행 필요' if args.once or count >= 3 else '30초 후 재시도'
                    log(f'실패 ({count}/3): {src.name} — {exc} / {action}')
                    emit(output.parent, 'fail', engine='pdf', source=src.relative_to(watch).as_posix(),
                         error=str(exc), final=args.once or count >= 3)
                    if not args.once and count < 3:
                        pending = True
            for cache in (observations, completed, retries, first_seen):
                for missing in set(cache) - live:
                    cache.pop(missing, None)
            failed.intersection_update(live)
            if args.once and not pending:
                log(f'일괄 처리 종료. 실패 {len(failed)}건. 자세한 내용: 실행기록.log')
                emit(output.parent, 'batch-end', engine='pdf', failed=len(failed))
                return 2 if failed else 0
            time.sleep(1 if args.once else 2)


def main():
    parser = argparse.ArgumentParser(description='한글/PDF → 페이지별 JPG/PDF 자동 추출')
    parser.add_argument('--background-worker', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--once', action='store_true', help='현재 파일만 처리 후 종료')
    parser.add_argument('--dpi', type=int, default=200)
    parser.add_argument('--timeout', type=int, default=300, help='문서 변환 대기 한도(초)')
    parser.add_argument('--no-page-pdf', action='store_true', help='페이지별 PDF를 만들지 않음')
    parser.add_argument('--no-jpg', action='store_true', help='페이지별 JPG를 만들지 않음')
    args = parser.parse_args()
    args.outputs = tuple(key for key, off in (('pages', args.no_page_pdf), ('jpg', args.no_jpg)) if not off)
    if not 72 <= args.dpi <= 600 or not 10 <= args.timeout <= 3600:
        parser.error('DPI는 72~600, 대기 한도는 10~3600초로 지정하세요.')
    import pymupdf
    watch, output = BASE / '변환할 파일', BASE / 'PDF 변환 완료'
    watch.mkdir(exist_ok=True)
    output.mkdir(exist_ok=True)
    for name in (FLAT_FOLDER, '전체 PDF', '페이지별 PDF', '페이지별 JPG'):
        (output / name).mkdir(exist_ok=True)
    with exclusive_lock(BASE / '.running.lock'):
        if not args.background_worker:
            (BASE / '.stop-request').unlink(missing_ok=True)
        setup_logging()
        log('자동 추출 시작. 종료: Ctrl+C. 문서 원본은 유지됩니다.')
        log('입력: ' + str(watch))
        try:
            return run(watch, output, args)
        except KeyboardInterrupt:
            log('종료했습니다.')
            return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        print('실행 오류: ' + str(exc), flush=True)
        raise SystemExit(1)
