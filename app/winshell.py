"""Windows 바로가기 정리: 작업표시줄에 파이썬 대신 문서변환기 아이콘이 보이게 한다.

Windows 작업표시줄은 창 아이콘보다 '앱 ID(AppUserModelID)'를 먼저 본다. 같은 앱 ID가
붙은 시작 메뉴 바로가기가 있어야 그 바로가기의 아이콘(icon.ico)을 쓰고, 없으면 실행
파일(pythonw.exe)의 파이썬 아이콘을 쓴다. 그래서 켤 때마다 시작 메뉴 바로가기를 만들거나
고치고, 바탕화면 바로가기가 있으면 같은 앱 ID를 붙인다. Windows 외에서는 아무것도 하지 않는다.

Microsoft Store에서 받은 파이썬은 패키지 앱이라 위 방법으로도 파이썬 아이콘이 남는다.
그래서 창 자체에도 앱 ID를 붙인다(tag_window).
"""
import os
from pathlib import Path
import sys
import time
import traceback

APP = Path(__file__).resolve().parent
APP_ID = 'OfficeConverter.App'   # main.pyw의 SetCurrentProcessExplicitAppUserModelID와 같아야 한다
NAME = '문서변환기'
DESCRIPTION = '한글·Office ↔ PDF 변환'
LOG = APP / '바로가기기록.log'


def _pythonw():
    exe = Path(sys.executable)
    candidate = exe.with_name('pythonw.exe')
    return candidate if candidate.is_file() else exe


def shortcut_places():
    """앱 ID를 붙일 바로가기 위치: 시작 메뉴(항상 만듦), 바탕화면(이미 있을 때만 고침)."""
    places = []
    appdata = os.environ.get('APPDATA')
    if appdata:
        places.append((Path(appdata) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / (NAME + '.lnk'), True))
    try:
        from win32com.shell import shell, shellcon
        desktop = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
    except Exception:
        desktop = Path(os.environ.get('USERPROFILE', '')) / 'Desktop'
    places.append((desktop / (NAME + '.lnk'), False))
    return places


def _write_shortcut(path, target, arguments, workdir, icon):
    import pythoncom
    from win32com.shell import shell
    from win32com.propsys import propsys, pscon
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                      shell.IID_IShellLink)
    link.SetPath(str(target))
    link.SetArguments(arguments)
    link.SetWorkingDirectory(str(workdir))
    link.SetIconLocation(str(icon), 0)
    link.SetDescription(DESCRIPTION)
    store = link.QueryInterface(propsys.IID_IPropertyStore)
    store.SetValue(pscon.PKEY_AppUserModel_ID, _app_id_value())
    store.Commit()
    path.parent.mkdir(parents=True, exist_ok=True)
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), 0)


def _app_id_value():
    import pythoncom
    from win32com.propsys import propsys
    try:
        return propsys.PROPVARIANTType(APP_ID, pythoncom.VT_LPWSTR)
    except Exception:
        return propsys.PROPVARIANTType(APP_ID)


def tag_window(hwnd):
    """창(hwnd)에 앱 ID를 붙여 작업표시줄이 창 아이콘을 쓰게 한다. 실패해도 프로그램은 그대로 쓴다.

    Store 파이썬으로 실행하면 프로세스가 파이썬 패키지 소속이 되어, 프로세스 앱 ID와 창 아이콘을
    지정해도 작업표시줄은 패키지의 파이썬 아이콘을 쓴다. 창에 붙인 앱 ID는 이보다 우선한다.
    """
    if os.name != 'nt':
        return False
    try:
        from win32com.propsys import propsys, pscon
        store = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        store.SetValue(pscon.PKEY_AppUserModel_ID, _app_id_value())
        store.Commit()
        return True
    except Exception:
        _log('창에 앱 ID를 붙이지 못했습니다.\n' + traceback.format_exc())
        return False


def ensure_shortcuts():
    """시작 메뉴·바탕화면 바로가기에 앱 ID와 아이콘을 맞춘다. 실패해도 프로그램은 그대로 쓴다."""
    if os.name != 'nt':
        return False
    icon, main = APP / 'icon.ico', APP / 'main.pyw'
    if not icon.is_file() or not main.is_file():
        return False
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        _log('pywin32를 불러오지 못했습니다.\n' + traceback.format_exc())
        return False
    done = False
    try:
        for path, create in shortcut_places():
            if not create and not path.exists():
                continue
            try:
                _write_shortcut(path, _pythonw(), f'"{main}"', APP, icon)
                done = True
            except Exception:
                _log(f'{path} 바로가기를 고치지 못했습니다.\n' + traceback.format_exc())
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
    return done


def _log(text):
    try:
        with LOG.open('a', encoding='utf-8') as stream:
            stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + text + '\n')
    except OSError:
        pass
