"""공유 실행 잠금. 잠긴 파일을 쓰지 않고 첫 바이트만 잠근다."""
import os
from contextlib import contextmanager

class AlreadyRunning(RuntimeError):
    pass

@contextmanager
def exclusive_lock(path):
    handle = open(path, 'a+b')
    try:
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise AlreadyRunning('이미 실행 중입니다. 기존 실행 창을 확인하세요.') from exc
        yield
    finally:
        handle.close()


@contextmanager
def hwp_session():
    """두 프로그램의 한글 COM 작업이 겹치지 않도록 사용자 임시 폴더에서 공유 잠금."""
    import tempfile
    import time
    from pathlib import Path
    path=Path(tempfile.gettempdir())/'pdf_tools_hwp_session.lock'
    deadline=time.monotonic()+240
    while True:
        ctx=exclusive_lock(path)
        try:
            ctx.__enter__()
            break
        except AlreadyRunning:
            if time.monotonic()>deadline:
                raise RuntimeError('다른 PDF 변환의 한글 작업을 기다리다 시간이 초과되었습니다.')
            time.sleep(0.5)
    try:
        yield
    finally:
        ctx.__exit__(None,None,None)


EVENTS_NAME = '.events.jsonl'


def emit(base, event, **fields):
    """문서변환기 화면이 읽는 진행 기록. 실패해도 변환에는 영향을 주지 않는다."""
    import json
    import time
    from pathlib import Path
    path = Path(base) / EVENTS_NAME
    try:
        if path.exists() and path.stat().st_size > 1_000_000:
            path.replace(path.with_name(EVENTS_NAME + '.old'))
        line = json.dumps(dict(fields, event=event, time=time.time()), ensure_ascii=False)
        with path.open('a', encoding='utf-8') as stream:
            stream.write(line + '\n')
    except OSError:
        pass


def flat_name(folder, stem, suffix, ext, previous=None):
    """모아보기 폴더의 파일 이름. 같은 원본은 이전 이름을 다시 쓰고, 다른 원본과는 겹치지 않게 한다."""
    if previous:
        return previous
    candidates = [stem + suffix, f'{stem} ({ext}){suffix}']
    for name in candidates:
        if not (folder / name).exists():
            return name
    number = 2
    while (folder / f'{stem} ({ext}) ({number}){suffix}').exists():
        number += 1
    return f'{stem} ({ext}) ({number}){suffix}'


def publish_flat(result, folder, name):
    """결과 사본을 모아보기 폴더에 원자적으로 저장(같은 원본의 이전 판은 교체)."""
    import os
    import shutil
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / ('.' + name + '.tmp')
    shutil.copy2(result, temp)
    try:
        os.replace(temp, folder / name)
    except OSError:
        temp.unlink(missing_ok=True)
        raise
    return folder / name
