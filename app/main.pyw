"""문서변환기 실행 파일. 바탕화면 바로가기 또는 상위 폴더의 '문서변환기 실행.bat'으로 연다."""
import os
from pathlib import Path
import sys
import time
import traceback

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))


def main():
    if os.name == 'nt':
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 고해상도 화면에서 흐리지 않게
        except Exception:
            pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('OfficeConverter.App')
        except Exception:
            pass
    from ui import App
    App().run()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        (APP / '화면오류.log').open('a', encoding='utf-8').write(
            time.strftime('%Y-%m-%d %H:%M:%S\n') + traceback.format_exc() + '\n')
        try:
            from tkinter import messagebox
            messagebox.showerror('문서변환기', '프로그램을 시작하지 못했습니다.\n자세한 내용: app/화면오류.log')
        except Exception:
            pass
        raise SystemExit(1)
