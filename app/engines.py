"""문서변환기 화면과 두 변환 기능을 잇는 부분. 화면(tkinter)에 의존하지 않는다.

- 사용자가 고른 파일을 각 기능의 입력 폴더로 복사한다(원본은 그대로).
- 백그라운드 감시가 꺼져 있으면 `split.py --once`를 창 없이 실행한다.
- 각 기능이 남기는 `.events.jsonl`을 읽어 파일별 진행 상태를 갱신한다.
"""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent.parent
IS_WINDOWS = os.name == 'nt'
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0


@dataclass(frozen=True)
class Spec:
    key: str
    title: str
    folder: str
    watch: str
    output: str
    flat: str
    result_ext: str
    exts: frozenset
    root: Path = ROOT

    @property
    def base(self):
        return self.root / self.folder

    @property
    def watch_dir(self):
        return self.base / self.watch

    @property
    def output_dir(self):
        return self.base / self.output

    @property
    def flat_dir(self):
        return self.base / self.flat

    @property
    def python(self):
        venv = self.base / '.venv' / ('Scripts/python.exe' if IS_WINDOWS else 'bin/python')
        if venv.is_file():
            return venv
        # 개발용(Windows 외): 현재 Python으로 실행.
        return None if IS_WINDOWS else Path(sys.executable)

    @property
    def installed(self):
        return self.python is not None


SPECS = {
    'pdf': Spec('pdf', 'PDF로 바꾸기', 'PDF로 바꾸기', '변환할 파일', 'PDF 변환 완료',
                'PDF 변환 완료/PDF만 모아보기', '.pdf',
                frozenset({'.hwp', '.hwpx', '.doc', '.docx', '.rtf', '.odt', '.ppt', '.pptx',
                           '.xls', '.xlsx', '.pdf',
                           '.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tif', '.tiff'})),
    'hwp': Spec('hwp', '한글로 바꾸기', '한글로 바꾸기', '변환할 PDF', '한글 변환 완료',
                '한글만 모아보기', '.hwp', frozenset({'.pdf'})),
}

# 화면에 보이는 상태 이름
STATUS = {
    'copying': '준비 중', 'queued': '대기', 'running': '변환 중', 'done': '완료',
    'skip': '이미 변환됨', 'retry': '다시 시도 대기', 'fail': '실패', 'watch': '자동 감시 처리 중',
    'stopped': '멈춤',
}


@dataclass
class Item:
    engine: str
    source: str               # 입력 폴더 기준 상대 경로(posix)
    name: str
    origin: str = ''          # 사용자가 고른 원래 위치
    status: str = 'queued'
    pages: int = None
    result: str = None        # 결과 폴더 안의 파일
    flat: str = None          # 모아보기 폴더의 사본
    error: str = None
    added: float = field(default_factory=time.time)
    run: int = 0              # 포함된 실행 번호(0: 아직 실행 전)

    @property
    def kind(self):
        return Path(self.name).suffix.lstrip('.').upper() or '-'

    @property
    def label(self):
        return STATUS.get(self.status, self.status)

    @property
    def output(self):
        """열기 버튼이 여는 파일: 모아보기 사본이 있으면 그것, 없으면 결과 폴더의 파일."""
        for path in (self.flat, self.result):
            if path and Path(path).is_file():
                return Path(path)
        return None

    @property
    def finished(self):
        return self.status in ('done', 'skip', 'fail', 'stopped')


def is_running(spec):
    """백그라운드 감시(또는 다른 실행)가 기능 폴더의 실행 잠금을 쥐고 있는지."""
    path = spec.base / '.running.lock'
    if not path.exists():
        return False
    try:
        handle = open(path, 'a+b')
    except OSError:
        return True
    try:
        handle.seek(0)
        try:
            if IS_WINDOWS:
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle, fcntl.LOCK_UN)
        except OSError:
            return True
        return False
    finally:
        handle.close()


def collect(paths, spec):
    """끌어다 놓은 파일·폴더에서 지원하는 파일만 고른다. 숨김/임시 파일은 제외."""
    found, skipped = [], []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            for root, dirs, files in os.walk(path):
                dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
                for name in sorted(files):
                    candidate = Path(root) / name
                    if candidate.suffix.lower() in spec.exts and not name.startswith(('~', '.')):
                        found.append(candidate)
        elif path.is_file():
            if path.suffix.lower() in spec.exts and not path.name.startswith(('~', '.')):
                found.append(path)
            else:
                skipped.append(path)
    return found, skipped


def same_file(a, b):
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        with a.open('rb') as x, b.open('rb') as y:
            while True:
                block = x.read(1024 * 1024)
                if block != y.read(1024 * 1024):
                    return False
                if not block:
                    return True
    except OSError:
        return False


def plan_copy(path, spec, claimed):
    """입력 폴더 안의 저장 위치. claimed: 이번 화면에서 이미 다른 원본이 쓰고 있는 이름 → 원래 위치."""
    path = Path(path).resolve()
    watch = spec.watch_dir.resolve()
    try:
        return path.relative_to(watch).as_posix(), None  # 이미 입력 폴더 안에 있음
    except ValueError:
        pass
    name = path.name
    stem, suffix = path.stem, path.suffix
    number = 2
    while name in claimed and claimed[name] != str(path):
        name = f'{stem} ({number}){suffix}'
        number += 1
    return name, watch / name


def tail_events(path, offset):
    """offset 이후에 추가된 진행 기록. 파일이 교체되었으면 처음부터 읽는다."""
    try:
        size = path.stat().st_size
    except OSError:
        return [], 0
    if size < offset:
        offset = 0
    if size == offset:
        return [], offset
    events = []
    with path.open('rb') as stream:
        stream.seek(offset)
        data = stream.read()
    end = data.rfind(b'\n') + 1  # 쓰는 중인 마지막 줄은 다음에 읽는다
    for line in data[:end].splitlines():
        try:
            events.append(json.loads(line.decode('utf-8')))
        except (ValueError, UnicodeDecodeError):
            continue
    return events, offset + end


class Controller:
    """화면 스레드에서 poll()을 주기적으로 부른다. 무거운 작업은 내부 스레드에서 처리."""

    def __init__(self, specs=SPECS):
        self.specs = specs
        self.items = []
        self.messages = queue.Queue()
        self.claimed = {key: {} for key in specs}
        self.process = {key: None for key in specs}
        self.run_number = {key: 0 for key in specs}
        self.last_line = {key: '' for key in specs}
        self.options = {key: [] for key in specs}
        self.stopping = {key: False for key in specs}
        self.today = {key: {'done': 0, 'pages': 0, 'fail': 0} for key in specs}
        self.offsets = {}
        start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        for key, spec in specs.items():
            events, self.offsets[key] = tail_events(spec.base / '.events.jsonl', 0)
            for event in events:
                if event.get('time', 0) >= start:
                    self._count(key, event)

    # ---------- 외부에서 부르는 동작 ----------
    def add(self, paths, key):
        """파일을 대기 목록에 넣고, 입력 폴더 복사는 별도 스레드에서 진행한다."""
        spec = self.specs[key]
        files, skipped = collect(paths, spec)
        spec.watch_dir.mkdir(parents=True, exist_ok=True)
        jobs = []
        for path in files:
            source, target = plan_copy(path, spec, self.claimed[key])
            if target is not None:
                self.claimed[key][Path(source).name] = str(Path(path).resolve())
            item = self.find(key, source)
            if item is None or item.finished:
                item = Item(key, source, Path(source).name, origin=str(path))
                self.items.append(item)
            item.status = 'copying' if target is not None else 'queued'
            item.error = item.result = item.flat = None
            item.run = 0
            jobs.append((item, Path(path), target))
        if jobs:
            threading.Thread(target=self._copy, args=(jobs,), daemon=True).start()
        return [job[0] for job in jobs], skipped

    def stop(self, key):
        """지금 파일을 마친 뒤 멈춘다. 남은 파일은 '멈춤'으로 표시."""
        if self.process[key] is not None:
            self.stopping[key] = True
            (self.specs[key].base / '.stop-request').touch()
        for item in self.items:
            if item.engine == key and item.status in ('copying', 'queued') and item.run == 0:
                item.status = 'stopped'

    def busy(self, key):
        return self.process[key] is not None

    def clear_finished(self):
        self.items = [item for item in self.items if not item.finished]

    def find(self, key, source):
        for item in reversed(self.items):
            if item.engine == key and item.source == source:
                return item
        return None

    # ---------- 주기적 갱신 ----------
    def poll(self):
        changed = False
        while True:
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                break
            changed = True
            if kind == 'copied':
                item = payload
                if item.status == 'copying' and item.run == 0:
                    item.status = 'queued'
            elif kind == 'copy-failed':
                item, error = payload
                item.status, item.error = 'fail', '복사 실패: ' + error
            elif kind == 'line':
                key, line = payload
                self.last_line[key] = line
            elif kind == 'exit':
                key, number, code = payload
                self._finish_run(key, number, code)
        for key, spec in self.specs.items():
            events, self.offsets[key] = tail_events(spec.base / '.events.jsonl', self.offsets[key])
            for event in events:
                self._apply(key, event)
                changed = True
            changed |= self._schedule(key)
        return changed

    # ---------- 내부 ----------
    def _copy(self, jobs):
        for item, path, target in jobs:
            try:
                if target is not None and not (target.exists() and same_file(path, target)):
                    temp = target.with_name('.' + target.name + '.copying')
                    shutil.copy2(path, temp)
                    os.replace(temp, target)
                self.messages.put(('copied', item))
            except OSError as exc:
                self.messages.put(('copy-failed', (item, str(exc))))

    def _schedule(self, key):
        spec = self.specs[key]
        waiting = [i for i in self.items if i.engine == key and i.status == 'queued' and i.run == 0]
        if not waiting or self.process[key] is not None:
            return False
        if is_running(spec):
            # 백그라운드 감시가 켜져 있으면 입력 폴더에 넣는 것만으로 처리된다.
            for item in waiting:
                item.status, item.run = 'watch', -1
            return True
        python = spec.python
        if python is None:
            for item in waiting:
                item.status, item.error = 'fail', '설치가 필요합니다. 설치.bat을 실행하세요.'
            return True
        self.run_number[key] += 1
        number = self.run_number[key]
        for item in waiting:
            item.run = number
        (spec.base / '.stop-request').unlink(missing_ok=True)
        command = [str(python), '-u', str(spec.base / 'split.py'), '--once', *self.options[key]]
        env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        try:
            process = subprocess.Popen(command, cwd=spec.base, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       creationflags=NO_WINDOW, env=env)
        except OSError as exc:
            for item in waiting:
                item.status, item.error = 'fail', '실행하지 못했습니다: ' + str(exc)
            return True
        self.process[key] = process
        threading.Thread(target=self._read, args=(key, number, process), daemon=True).start()
        return True

    def _read(self, key, number, process):
        for raw in process.stdout:
            line = raw.decode('utf-8', 'replace').strip()
            if line:
                self.messages.put(('line', (key, line)))
        process.stdout.close()
        self.messages.put(('exit', (key, number, process.wait())))

    def _finish_run(self, key, number, code):
        self.process[key] = None
        # 진행 기록을 마저 읽은 뒤 판단한다.
        spec = self.specs[key]
        events, self.offsets[key] = tail_events(spec.base / '.events.jsonl', self.offsets[key])
        for event in events:
            self._apply(key, event)
        stopped, self.stopping[key] = self.stopping[key], False
        (spec.base / '.stop-request').unlink(missing_ok=True)
        for item in self.items:
            if item.engine == key and item.run == number and not item.finished:
                if stopped:
                    item.status = 'stopped'   # 다시 넣으면 이어서 처리
                else:
                    item.status = 'fail'
                    line = self.last_line[key]
                    if not ('오류' in line or '실패:' in line):
                        line = '변환 결과를 확인하지 못했어요. 실행기록.log를 확인하세요.'
                    item.error = item.error or line

    def _count(self, key, event):
        kind = event.get('event')
        if kind == 'done':
            self.today[key]['done'] += 1
            self.today[key]['pages'] += event.get('pages') or 0
        elif kind == 'fail' and event.get('final'):
            self.today[key]['fail'] += 1

    def _apply(self, key, event):
        kind, source = event.get('event'), event.get('source')
        self._count(key, event)
        if not source:
            return
        item = self.find(key, source)
        if item is None or (item.finished and kind == 'start'):
            if kind not in ('start', 'done', 'fail'):
                return
            # 폴더에 직접 넣었거나 자동 감시가 처리한 파일도 목록에 보여 준다.
            item = Item(key, source, Path(source).name, run=-1)
            self.items.append(item)
        if kind == 'start':
            item.status, item.error = 'running', None
        elif kind in ('done', 'skip'):
            item.status = kind
            item.pages = event.get('pages')
            item.result, item.flat = event.get('result'), event.get('flat')
            item.error = None
        elif kind == 'fail':
            item.status = 'fail' if event.get('final', True) else 'retry'
            item.error = event.get('error')

    def counts(self, key):
        items = [i for i in self.items if i.engine == key]
        return {
            'active': sum(i.status in ('copying', 'queued', 'running', 'watch', 'retry') for i in items),
            **self.today[key],
        }


def open_path(path):
    path = str(path)
    if IS_WINDOWS:
        os.startfile(path)
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', path])
    else:
        subprocess.Popen(['xdg-open', path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def reveal(path):
    """탐색기에서 파일을 선택한 상태로 연다."""
    path = Path(path)
    if IS_WINDOWS and path.is_file():
        subprocess.Popen(['explorer', '/select,', str(path)])
    else:
        open_path(path if path.is_dir() else path.parent)


def background(spec, command):
    """기능 폴더의 background.pyw 실행: start / stop / enable / disable (안내창 없이)."""
    if not IS_WINDOWS:
        raise RuntimeError('자동 감시는 Windows에서만 사용할 수 있습니다.')
    python = spec.python
    if python is None:
        raise RuntimeError('먼저 설치.bat을 실행하세요.')
    pythonw = python.with_name('pythonw.exe')
    return subprocess.run([str(pythonw), str(spec.base / 'background.pyw'), command, '--silent'],
                          cwd=spec.base, timeout=30, creationflags=NO_WINDOW).returncode


def autostart_enabled(spec):
    if not IS_WINDOWS:
        return False
    name = 'PDFSplitBackground.lnk' if spec.key == 'pdf' else 'PDFToHangulBackground.lnk'
    startup = Path(os.environ.get('APPDATA', '')) / 'Microsoft/Windows/Start Menu/Programs/Startup'
    return (startup / name).is_file()


def results(spec):
    """모아보기 폴더의 결과 파일(최근 순)."""
    folder = spec.flat_dir
    if not folder.is_dir():
        return []
    files = [p for p in folder.rglob('*' + spec.result_ext)
             if p.is_file() and not p.name.startswith('.')]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)
