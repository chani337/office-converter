"""문서변환기 자동 업데이트: GitHub 릴리즈 확인·내려받기·적용.

화면(tkinter)에 의존하지 않는다. 적용은 다음 순서로 안전하게 처리한다.
  1) 릴리즈 ZIP을 임시 폴더에 내려받아 펼친다(staging).
  2) 이 모듈의 사본을 임시 폴더로 복사해, 프로그램을 덮어써도 지워지지 않는 '적용기'로 삼는다.
  3) 적용기를 창 없이 실행하고 프로그램을 닫는다. 적용기는 프로그램이 끝나길 기다렸다가
     프로그램 파일만 덮어쓰고(사용자 데이터·설정·.venv는 보존) 다시 실행한다.
"""
import argparse
import filecmp
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

APP = Path(__file__).resolve().parent
ROOT = APP.parent
IS_WINDOWS = os.name == 'nt'
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

REPO = 'chani337/office-converter'
API = f'https://api.github.com/repos/{REPO}/releases/latest'
RELEASES_PAGE = f'https://github.com/{REPO}/releases'
UA = 'office-converter-updater'

# 덮어쓰지 않을(사용자) 파일 이름. 데이터 폴더는 릴리즈 ZIP에 빈 채로만 들어 있어
# 덮어쓰기를 해도 사용자 파일이 지워지지 않지만, 설정·기록은 명시적으로 건너뛴다.
SKIP_NAMES = {'.git', 'settings.json', '.events.jsonl', '.events.jsonl.old',
              '.running.lock', '.launcher.lock', '.control.lock', '.stop-request'}
# 덮어쓸 파일을 다른 프로그램(대개 함께 열려 있던 다른 문서변환기 창)이 놓기를 기다리는 시간(초).
WAIT_FOR_FILES = 20


def current_version():
    try:
        return (APP / 'version.txt').read_text(encoding='utf-8').strip() or '0'
    except OSError:
        return '0'


def parse_version(tag):
    nums = re.findall(r'\d+', tag or '')
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def is_newer(latest, current):
    a, b = parse_version(latest), parse_version(current)
    size = max(len(a), len(b))
    a += (0,) * (size - len(a))   # 1.2 와 1.2.0 을 같게 본다
    b += (0,) * (size - len(b))
    return a > b


def clean_tag(tag):
    """'v1.1.1' 같은 태그에서 version.txt에 쓸 '1.1.1' 꼴을 뽑는다."""
    return re.sub(r'^[vV]\s*', '', (tag or '').strip())


def stamp_version(root, version):
    """업데이트로 받은 릴리즈 태그를 version.txt에 확정 기록해 같은 버전 재알림을 막는다."""
    tag = clean_tag(version)
    if not tag:
        return
    try:
        (Path(root) / 'app' / 'version.txt').write_text(tag + '\n', encoding='utf-8')
    except OSError:
        pass


def check(timeout=6):
    """최신 릴리즈가 현재보다 새로우면 정보를, 아니면 None. 실패(오프라인·릴리즈 없음)는 조용히 None."""
    try:
        request = urllib.request.Request(API, headers={
            'User-Agent': UA, 'Accept': 'application/vnd.github+json'})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode('utf-8'))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    tag = (data.get('tag_name') or '').strip()
    if not tag or data.get('draft') or not is_newer(tag, current_version()):
        return None
    zip_url = None
    for asset in data.get('assets') or []:
        name = str(asset.get('name', '')).lower()
        if name.endswith('.zip') and asset.get('browser_download_url'):
            zip_url = asset['browser_download_url']
            break
    zip_url = zip_url or data.get('zipball_url')
    notes = (data.get('body') or '').strip()
    return {
        'version': tag,
        'name': (data.get('name') or tag).strip(),
        'notes': notes,
        'page': data.get('html_url') or RELEASES_PAGE,
        'zip': zip_url,
    }


def download(url, dest, progress=None, timeout=120):
    request = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        total = int(response.headers.get('Content-Length') or 0)
        got = 0
        with open(dest, 'wb') as stream:
            while True:
                block = response.read(262144)
                if not block:
                    break
                stream.write(block)
                got += len(block)
                if progress:
                    progress(got, total)
    return dest


def _program_root(staged):
    """펼친 ZIP 안에서 프로그램 최상위 폴더(app/ 또는 설치.bat이 있는 곳)를 찾는다."""
    candidates = [staged] + [p for p in staged.iterdir() if p.is_dir()]
    for candidate in candidates:
        if (candidate / 'app').is_dir() or (candidate / '설치.bat').is_file():
            return candidate
    directories = [p for p in staged.iterdir() if p.is_dir()]
    return directories[0] if directories else staged


def stage(zip_path, work):
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(work)
    return _program_root(Path(work))


def _locked(path):
    """덮어쓸 수 없는 상태면 True. 앱이 불러온 화면 글꼴처럼 Windows가 쓰기 공유 없이 연 파일은 열리지 않는다."""
    try:
        with open(path, 'r+b'):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _changes(staged, root):
    """덮어쓸 (원본, 대상) 목록. 사용자 파일·로그·바이트코드와 내용이 같은 파일은 뺀다."""
    for item in Path(staged).iterdir():
        if item.name in SKIP_NAMES:
            continue
        target = Path(root) / item.name
        if item.is_dir():
            yield from _changes(item, target)
        elif item.name.endswith('.log') or item.name.endswith('.pyc'):
            continue
        elif not (target.is_file() and filecmp.cmp(item, target, shallow=False)):
            yield item, target


def merge_over(staged, root, wait=None):
    """staged의 파일을 root 위에 덮어쓴다. 아무것도 지우지 않아 사용자 데이터는 보존된다.

    바뀐 파일만 쓴다. 쓸 파일을 다른 프로그램이 쓰고 있으면 wait초(기본 WAIT_FOR_FILES)까지 기다리고,
    그래도 안 풀리면 아무것도 쓰지 않고 실패한다. 중간에 멈춰 일부만 바뀐 설치가 되지 않게 한다.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    copies = list(_changes(Path(staged), root))
    deadline = time.time() + (WAIT_FOR_FILES if wait is None else wait)
    while True:
        busy = [target for _, target in copies if _locked(target)]
        if not busy:
            break
        if time.time() >= deadline:
            raise RuntimeError(f"다른 프로그램이 '{busy[0].relative_to(root)}' 파일을 쓰고 있어 업데이트하지 않았어요. "
                               '문서변환기 창을 모두 닫고 다시 업데이트하세요.')
        time.sleep(0.5)
    for source, target in copies:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _tell_user(message):
    """적용기는 창 없는 프로세스라, 실패를 알리지 않으면 다음 실행 때 같은 업데이트 안내만 다시 뜬다."""
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        # 경고 아이콘 · 앞으로 가져오기 · 맨 위
        ctypes.windll.user32.MessageBoxW(None, message, '문서변환기 업데이트', 0x30 | 0x10000 | 0x40000)
    except Exception:
        pass


def _alive(pid):
    if pid <= 0:
        return False
    if IS_WINDOWS:
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _venv_pythonw(root):
    for feature in ('PDF로 바꾸기', '한글로 바꾸기'):
        base = Path(root) / feature / '.venv' / ('Scripts' if IS_WINDOWS else 'bin')
        for name in (('pythonw.exe', 'python.exe') if IS_WINDOWS else ('python',)):
            candidate = base / name
            if candidate.is_file():
                return candidate
    return None


def apply(staged, pid=None, relaunch=True, version=None):
    """프로그램을 덮어쓴다. Windows에서는 프로그램이 닫힌 뒤 적용하도록 별도 프로세스를 띄운다.

    Windows에서는 호출한 프로그램이 곧바로 종료되어야 한다(적용기가 종료를 기다린다).
    반환값이 있으면 적용기 프로세스다. None이면 현재 프로세스에서 바로 적용을 마친 것.
    """
    staged, root = Path(staged), ROOT
    if not IS_WINDOWS:
        merge_over(staged, root)
        stamp_version(root, version)
        return None
    runner = Path(tempfile.mkdtemp(prefix='oc-update-')) / 'apply.py'
    shutil.copy2(__file__, runner)
    command = [sys.executable, str(runner), '--run-update',
               '--pid', str(pid or os.getpid()), '--staged', str(staged), '--root', str(root)]
    if version:
        command += ['--version', str(version)]
    if not relaunch:
        command.append('--no-relaunch')
    return subprocess.Popen(command, cwd=str(root), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)


def _run_update(args):
    """적용기 프로세스 본체. 프로그램 종료를 기다린 뒤 덮어쓰고 다시 실행한다."""
    deadline = time.time() + 120
    while _alive(args.pid) and time.time() < deadline:
        time.sleep(0.3)
    time.sleep(0.5)
    log = Path(args.root) / 'app' / '업데이트기록.log'
    try:
        merge_over(Path(args.staged), Path(args.root))
        stamp_version(Path(args.root), args.version)
        ok = True
        message = time.strftime('%Y-%m-%d %H:%M:%S ') + '업데이트 적용 완료'
    except Exception as exc:
        ok = False
        reason = str(exc)
        message = time.strftime('%Y-%m-%d %H:%M:%S ') + '업데이트 적용 실패: ' + reason
    try:
        with log.open('a', encoding='utf-8') as stream:
            stream.write(message + '\n')
    except OSError:
        pass
    if not ok:
        _tell_user('업데이트를 적용하지 못했어요. 프로그램은 이전 버전 그대로예요.\n\n' + reason)
    shutil.rmtree(Path(args.staged).parent, ignore_errors=True)
    if ok and not args.no_relaunch:
        pythonw = _venv_pythonw(args.root)
        main = Path(args.root) / 'app' / 'main.pyw'
        if pythonw and main.is_file():
            try:
                subprocess.Popen([str(pythonw), str(main)], cwd=str(Path(args.root) / 'app'),
                                 creationflags=NO_WINDOW)
            except OSError:
                pass
    try:
        shutil.rmtree(Path(__file__).resolve().parent, ignore_errors=True)
    except OSError:
        pass
    return 0 if ok else 1


def download_and_apply(info, progress=None, pid=None, relaunch=True):
    """내려받기 → 펼치기 → 적용. 성공 시 Windows에서는 적용기 프로세스를 돌려준다."""
    if not info or not info.get('zip'):
        raise RuntimeError('내려받을 파일 주소가 없습니다.')
    work = Path(tempfile.mkdtemp(prefix='oc-download-'))
    zip_path = work / 'update.zip'
    download(info['zip'], zip_path, progress=progress)
    staged = stage(zip_path, work / 'unpacked')
    return apply(staged, pid=pid, relaunch=relaunch, version=info.get('version'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-update', action='store_true')
    parser.add_argument('--pid', type=int, default=0)
    parser.add_argument('--staged', default='')
    parser.add_argument('--root', default=str(ROOT))
    parser.add_argument('--version', default='')
    parser.add_argument('--no-relaunch', action='store_true')
    args = parser.parse_args()
    if args.run_update:
        return _run_update(args)
    found = check()
    print(json.dumps(found, ensure_ascii=False) if found else '최신 버전입니다.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
