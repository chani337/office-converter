"""문서변환기 화면. 표준 tkinter만 사용하고, 끌어다 놓기는 tkinterdnd2가 있을 때만 켠다."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox

import engines
import updater
from engines import SPECS, Controller

APP = Path(__file__).resolve().parent
SETTINGS = APP / 'settings.json'
SETTINGS_VERSION = 2


def migrate_settings(saved):
    """예전 설정 파일을 현재 형식으로 바꾼다. 예전 판은 기본값까지 모두 저장해서, 직접 고른 값과
    예전 기본값(OCR 'kor')을 구분할 수 없다. 버전 표시가 없는 파일의 'kor'는 새 기본값
    'kor+eng'로 한 번만 바꾼다(한국어 전용 OCR은 영문 약어·제품명을 깨뜨린다)."""
    saved = dict(saved) if isinstance(saved, dict) else {}
    if saved.get('settings_version', 1) < 2 and saved.get('lang') == 'kor':
        saved['lang'] = 'kor+eng'
    saved['settings_version'] = SETTINGS_VERSION
    return saved

# ---------------------------------------------------------------- 디자인 토큰
BG = '#F6F7F9'
SURFACE = '#FFFFFF'
BORDER = '#E7E8EE'
LINE = '#F0F1F4'
TEXT = '#1B1D29'
MUTED = '#6B7080'
SUBTLE = '#9AA0AE'
ACCENT = '#6D5BD0'
ACCENT_HOVER = '#5A48BF'
ACCENT_SOFT = '#EFECFC'
ACCENT_TEXT = '#5B4BC4'

PILL = {
    'copying': ('#F1F2F5', '#6B7080'), 'queued': ('#F1F2F5', '#6B7080'),
    'running': (ACCENT_SOFT, ACCENT_TEXT), 'watch': (ACCENT_SOFT, ACCENT_TEXT),
    'done': ('#E6F6EC', '#25834A'), 'skip': ('#E8F0FD', '#2F62C8'),
    'retry': ('#FFF4DB', '#9A6400'), 'stopped': ('#FFF4DB', '#9A6400'),
    'fail': ('#FDECEC', '#C23B3B'),
    'on': ('#E6F6EC', '#25834A'), 'off': ('#F1F2F5', '#6B7080'), 'warn': ('#FFF4DB', '#9A6400'),
}
KIND_COLOR = {
    'HWP': ('#E8F0FD', '#2F62C8'), 'HWPX': ('#E8F0FD', '#2F62C8'),
    'DOC': ('#E8F0FD', '#2B579A'), 'DOCX': ('#E8F0FD', '#2B579A'), 'RTF': ('#E8F0FD', '#2B579A'),
    'ODT': ('#E8F0FD', '#2B579A'),
    'PPT': ('#FDEEE8', '#C4502A'), 'PPTX': ('#FDEEE8', '#C4502A'),
    'XLS': ('#E6F6EC', '#217346'), 'XLSX': ('#E6F6EC', '#217346'),
    'PDF': ('#FDECEC', '#C23B3B'),
}

ICON_FONTS = ('Segoe Fluent Icons', 'Segoe MDL2 Assets')
ICONS = {  # (Segoe 아이콘, 대체 문자)
    'pdf': ('', '▤'), 'hwp': ('', '✎'), 'results': ('', '▦'),
    'settings': ('', '⚙'), 'upload': ('', '⇪'), 'folder': ('', '▭'),
    'open': ('', '↗'), 'info': ('', 'i'), 'search': ('', '⌕'),
    'refresh': ('', '↻'),
}


FONT_DIR = APP / 'fonts'


def load_bundled_fonts():
    """프로그램에 들어 있는 Pretendard를 설치 없이 이 프로그램 안에서만 쓰도록 등록한다(Windows)."""
    if not engines.IS_WINDOWS or not FONT_DIR.is_dir():
        return
    import ctypes
    for path in sorted(FONT_DIR.glob('*.ttf')):
        try:
            ctypes.windll.gdi32.AddFontResourceExW(str(path), 0x10, 0)  # FR_PRIVATE
        except Exception:
            pass


def readable_size(size):
    """작은 한글이 깨지지 않게: 11~12px는 13px로, 13~15px는 1px 키운다(크기 차이는 유지)."""
    if size <= 12:
        return 13
    if size <= 15:
        return size + 1
    return size


class Theme:
    def __init__(self, root):
        self.root = root
        load_bundled_fonts()
        try:
            self.scale = max(1.0, root.winfo_fpixels('1i') / 96)
        except tk.TclError:
            self.scale = 1.0
        families = set(tkfont.families(root))
        self.family = next((f for f in ('Pretendard', 'Pretendard Variable', 'Malgun Gothic', '맑은 고딕',
                                        'Noto Sans CJK KR', 'Noto Sans KR', 'Apple SD Gothic Neo')
                            if f in families), 'TkDefaultFont')
        self.icon_family = next((f for f in ICON_FONTS if f in families), None)
        self.fonts = {}

    def px(self, value):
        return int(round(value * self.scale))

    def font(self, size, weight='normal', icon=False):
        if not icon:
            size = readable_size(size)
        key = (size, weight, icon)
        if key not in self.fonts:
            family = (self.icon_family or self.family) if icon else self.family
            self.fonts[key] = tkfont.Font(self.root, family=family, size=-self.px(size), weight=weight)
        return self.fonts[key]

    def icon(self, name):
        glyph, fallback = ICONS[name]
        return glyph if self.icon_family else fallback


T = None  # Theme, App 시작 때 설정


def round_points(x1, y1, x2, y2, r):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    return (x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
            x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1)


def pill_shape(canvas, x1, y1, x2, y2, color):
    """양 끝이 완전히 둥근 막대."""
    h = y2 - y1
    canvas.create_oval(x1, y1, x1 + h, y2, fill=color, outline=color)
    canvas.create_oval(x2 - h, y1, x2, y2, fill=color, outline=color)
    canvas.create_rectangle(x1 + h / 2, y1, x2 - h / 2, y2, fill=color, outline=color)


# ---------------------------------------------------------------- 기본 부품
class Card(tk.Canvas):
    """둥근 모서리의 흰 카드. body 안에 내용을 넣는다. fill=True면 카드 크기에 body를 맞춘다."""

    def __init__(self, parent, fill=False, pad=18, radius=12, color=SURFACE, border=BORDER, **kw):
        bg = parent.cget('bg')
        kw.setdefault('width', 10)
        kw.setdefault('height', 10)
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0, **kw)
        self.fill_mode, self.pad, self.radius = fill, T.px(pad), T.px(radius)
        self.color, self.border = color, border
        self.body = tk.Frame(self, bg=color)
        self.window = self.create_window(self.pad, self.pad, window=self.body, anchor='nw')
        self.bind('<Configure>', self._layout)
        if not fill:
            self.body.bind('<Configure>', self._fit)
            self.after_idle(self._fit)

    def _fit(self, event=None):
        height = self.body.winfo_reqheight() + 2 * self.pad
        if int(float(self.cget('height'))) != height:
            self.configure(height=height)

    def _layout(self, event):
        self.delete('shape')
        self.create_polygon(round_points(1, 1, event.width - 1, event.height - 1, self.radius),
                            smooth=True, fill=self.color, outline=self.border, tags='shape')
        self.tag_lower('shape')
        self.itemconfigure(self.window, width=max(1, event.width - 2 * self.pad))
        if self.fill_mode:
            self.itemconfigure(self.window, height=max(1, event.height - 2 * self.pad))


class Button(tk.Canvas):
    STYLES = {
        'primary': (ACCENT, ACCENT_HOVER, '#FFFFFF', None),
        'secondary': (SURFACE, '#F6F6FA', TEXT, BORDER),
        'soft': (ACCENT_SOFT, '#E4DFFA', ACCENT_TEXT, None),
        'ghost': (None, ACCENT_SOFT, ACCENT_TEXT, None),
        'danger': (SURFACE, '#FDF2F2', '#C23B3B', '#F3C9C9'),
    }

    def __init__(self, parent, text, command=None, style='secondary', size=13, icon=None, padx=14, height=34):
        bg = parent.cget('bg')
        fill, hover, fg, border = self.STYLES[style]
        self.fill, self.hover, self.fg, self.border = fill or bg, hover, fg, border
        self.command, self.enabled = command, True
        f = T.font(size, 'bold' if style in ('primary', 'soft') else 'normal')
        icon_text = T.icon(icon) + '  ' if icon else ''
        width = f.measure(text) + 2 * T.px(padx) + (T.font(size, icon=True).measure(icon_text) if icon else 0)
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0, width=width, height=T.px(height),
                         cursor='hand2')
        self.shape = self.create_polygon(round_points(1, 1, width - 1, T.px(height) - 1, T.px(8)), smooth=True,
                                         fill=self.fill, outline=border or self.fill)
        x = T.px(padx)
        if icon:
            self.create_text(x, T.px(height) / 2, text=T.icon(icon), font=T.font(size, icon=True), fill=fg,
                             anchor='w', tags='label')
            x += T.font(size, icon=True).measure(icon_text)
        self.create_text(x, T.px(height) / 2, text=text, font=f, fill=fg, anchor='w', tags='label')
        self.bind('<Enter>', lambda e: self.enabled and self.itemconfigure(self.shape, fill=self.hover))
        self.bind('<Leave>', lambda e: self.itemconfigure(self.shape, fill=self.fill))
        self.bind('<ButtonRelease-1>', self._click)

    def _click(self, event):
        if self.enabled and self.command and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            self.command()

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.itemconfigure('label', fill=self.fg if enabled else SUBTLE)
        self.configure(cursor='hand2' if enabled else '')


class Pill(tk.Canvas):
    def __init__(self, parent, text, colors, size=12):
        bg = parent.cget('bg')
        f = T.font(size, 'bold')
        width, height = f.measure(text) + T.px(18), T.px(22)
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0, width=width, height=height)
        pill_shape(self, 0, 0, width, height, colors[0])
        self.create_text(width / 2, height / 2, text=text, font=f, fill=colors[1])


class Toggle(tk.Canvas):
    def __init__(self, parent, value=False, command=None, enabled=True):
        bg = parent.cget('bg')
        self.w, self.h = T.px(38), T.px(22)
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0, width=self.w, height=self.h,
                         cursor='hand2' if enabled else '')
        self.value, self.command, self.enabled = value, command, enabled
        self.bind('<Button-1>', self._click)
        self._draw()

    def _draw(self):
        self.delete('all')
        on = self.value
        track = (ACCENT if self.enabled else '#B9B1E8') if on else '#D9DBE3'
        pill_shape(self, 0, 0, self.w, self.h, track)
        r = self.h / 2 - T.px(3)
        cx = self.w - self.h / 2 if on else self.h / 2
        self.create_oval(cx - r, self.h / 2 - r, cx + r, self.h / 2 + r, fill='#FFFFFF', outline='#FFFFFF')

    def _click(self, event):
        if not self.enabled:
            return
        self.value = not self.value
        self._draw()
        if self.command:
            self.command(self.value)


class Segmented(tk.Frame):
    """작은 선택 버튼 묶음(참고 화면의 30일/90일/1년)."""

    def __init__(self, parent, options, value, command=None, size=12):
        super().__init__(parent, bg='#F1F2F5', padx=T.px(3), pady=T.px(3))
        self.value, self.command, self.labels = value, command, {}
        for key, text in options:
            label = tk.Label(self, text=text, font=T.font(size, 'bold'), padx=T.px(10), pady=T.px(3),
                             cursor='hand2', bd=0)
            label.pack(side='left', padx=(0, T.px(2)))
            label.bind('<Button-1>', lambda e, k=key: self.set(k, notify=True))
            self.labels[key] = label
        self.set(value)

    def set(self, key, notify=False):
        self.value = key
        for k, label in self.labels.items():
            active = k == key
            label.configure(bg=ACCENT if active else '#F1F2F5', fg='#FFFFFF' if active else MUTED)
        if notify and self.command:
            self.command(key)


def label(parent, text='', size=13, weight='normal', color=TEXT, **kw):
    return tk.Label(parent, text=text, font=T.font(size, weight), fg=color, bg=parent.cget('bg'),
                    anchor='w', justify='left', bd=0, **kw)


def link(parent, text, command, size=12):
    widget = label(parent, text, size, 'bold', ACCENT_TEXT, cursor='hand2')
    widget.bind('<Button-1>', lambda e: command())
    widget.bind('<Enter>', lambda e: widget.configure(fg=ACCENT_HOVER, font=T.font(size, 'bold')))
    widget.bind('<Leave>', lambda e: widget.configure(fg=ACCENT_TEXT))
    return widget


def link_white(parent, text, command, size=12):
    widget = label(parent, text, size, 'bold', '#FFFFFF', cursor='hand2')
    widget.configure(bg=parent.cget('bg'))
    widget.bind('<Button-1>', lambda e: command())
    widget.bind('<Enter>', lambda e: widget.configure(fg='#EFECFC'))
    widget.bind('<Leave>', lambda e: widget.configure(fg='#FFFFFF'))
    return widget


def human_size(size):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return f'{size:.0f} {unit}' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024


class Scroll(tk.Frame):
    """세로 스크롤 영역. inner에 내용을 넣는다."""

    def __init__(self, parent, bg=SURFACE):
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, width=10, height=10)
        self.bar = tk.Scrollbar(self, orient='vertical', command=self.canvas.yview, width=T.px(10))
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.window = self.canvas.create_window(0, 0, window=self.inner, anchor='nw')
        self.canvas.configure(yscrollcommand=self._bar)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.inner.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(self.window, width=e.width))
        for widget in (self.canvas, self.inner):
            widget.bind('<Enter>', lambda e: self.bind_all('<MouseWheel>', self._wheel))
            widget.bind('<Leave>', lambda e: self.unbind_all('<MouseWheel>'))

    def _bar(self, first, last):
        if float(first) <= 0 and float(last) >= 1:
            self.bar.pack_forget()
        else:
            self.bar.pack(side='right', fill='y')
        self.bar.set(first, last)

    def _wheel(self, event):
        if self.inner.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), 'units')


# ---------------------------------------------------------------- 화면
class ConvertPage(tk.Frame):
    TEXT = {
        'pdf': ('PDF로 바꾸기', '한글·Word·PowerPoint·Excel 문서와 사진을 PDF로 만들어요.',
                'HWP · HWPX · DOC · DOCX · PPT · PPTX · XLS · XLSX · 사진(JPG·PNG 등) · PDF',
                '변환한 PDF는 모두 [PDF만 모아보기] 폴더 한 곳에 모여요. 파일마다 폴더를 찾아 들어갈 필요가 없어요.'),
        'hwp': ('한글로 바꾸기', 'PDF를 편집할 수 있는 한글(.hwp) 문서로 되살려요.',
                'PDF',
                '편집용 복원이라 표·글꼴·줄바꿈이 원본과 다를 수 있어요. 완성된 한글 파일은 [한글만 모아보기]에 모여요.'),
    }

    def __init__(self, parent, app, key):
        super().__init__(parent, bg=BG)
        self.app, self.key, self.spec = app, key, SPECS[key]
        title, subtitle, formats, notice = self.TEXT[key]
        self.kpi = {}
        self.signature = None

        head = tk.Frame(self, bg=BG)
        head.pack(fill='x', pady=(0, T.px(16)))
        label(head, title, 22, 'bold').pack(side='left')
        label(head, '   ' + subtitle, 13, color=MUTED).pack(side='left', pady=(T.px(6), 0))
        self.watch_pill = tk.Frame(head, bg=BG)
        self.watch_pill.pack(side='right')

        # KPI 카드
        row = tk.Frame(self, bg=BG)
        row.pack(fill='x')
        names = [('done', '오늘 변환한 파일', '개'),
                 ('pages', '오늘 만든 쪽수' if key == 'pdf' else '오늘 복원한 쪽수', '쪽'),
                 ('active', '진행 중', '개'), ('fail', '확인 필요', '개')]
        for column, (name, caption, unit) in enumerate(names):
            card = Card(row, pad=16)
            card.grid(row=0, column=column, sticky='ew', padx=(0 if column == 0 else T.px(12), 0))
            row.columnconfigure(column, weight=1, uniform='kpi')
            label(card.body, caption, 12, color=MUTED).pack(anchor='w')
            line = tk.Frame(card.body, bg=SURFACE)
            line.pack(anchor='w', pady=(T.px(6), 0))
            number = label(line, '0', 26, 'bold')
            number.pack(side='left')
            label(line, ' ' + unit, 13, color=MUTED).pack(side='left', anchor='s', pady=(0, T.px(5)))
            self.kpi[name] = number

        # 끌어다 놓기 + 옵션
        middle = tk.Frame(self, bg=BG)
        middle.pack(fill='x', pady=(T.px(14), 0))
        middle.columnconfigure(0, weight=5)
        middle.columnconfigure(1, weight=3)
        drop = Card(middle, pad=14)
        drop.grid(row=0, column=0, sticky='nsew')
        self.zone = tk.Canvas(drop.body, bg=SURFACE, highlightthickness=0, height=T.px(160), width=10)
        self.zone.pack(fill='x')
        self.zone.bind('<Configure>', lambda e: self._draw_zone())
        self.zone_active = False
        inner = tk.Frame(self.zone, bg=SURFACE)
        self.zone_inner = inner
        self.zone_window = self.zone.create_window(0, 0, window=inner)
        badge = tk.Label(inner, text=T.icon('upload'), font=T.font(22, icon=True), fg=ACCENT,
                         bg=ACCENT_SOFT, width=3, height=1)
        badge.pack()
        label(inner, '파일을 여기로 끌어다 놓으세요', 16, 'bold').pack(pady=(T.px(10), T.px(2)))
        hint = '여러 개를 한 번에, 폴더째 넣어도 돼요' if app.dnd else '아래 버튼으로 파일을 고르세요 (여러 개 선택 가능)'
        label(inner, hint, 12, color=MUTED).pack()
        buttons = tk.Frame(inner, bg=SURFACE)
        buttons.pack(pady=(T.px(12), 0))
        Button(buttons, '파일 선택', self.pick_files, 'primary', icon='open').pack(side='left')
        Button(buttons, '폴더 선택', self.pick_folder, 'secondary').pack(side='left', padx=(T.px(8), 0))
        support = label(drop.body, '지원 형식  ' + formats, 11, color=SUBTLE, wraplength=T.px(520))
        support.pack(fill='x', pady=(T.px(10), 0))
        support.bind('<Configure>', lambda e: support.configure(wraplength=max(200, e.width - 4)))

        options = Card(middle, pad=18)
        options.grid(row=0, column=1, sticky='nsew', padx=(T.px(14), 0))
        label(options.body, '만들 파일' if key == 'pdf' else '변환 옵션', 14, 'bold').pack(anchor='w')
        self.options_body = tk.Frame(options.body, bg=SURFACE)
        self.options_body.pack(fill='x', pady=(T.px(8), 0))
        (self._pdf_options if key == 'pdf' else self._hwp_options)(self.options_body)

        # 안내 띠(참고 화면의 AI 인사이트)
        banner = Card(self, pad=0)
        banner.pack(fill='x', pady=(T.px(14), 0))
        strip = tk.Frame(banner.body, bg=SURFACE)
        strip.pack(fill='x')
        tk.Frame(strip, bg=ACCENT, width=T.px(4)).pack(side='left', fill='y')
        text = tk.Frame(strip, bg=SURFACE, padx=T.px(16), pady=T.px(12))
        text.pack(side='left', fill='x', expand=True)
        top = tk.Frame(text, bg=SURFACE)
        top.pack(fill='x')
        Pill(top, '안내', (ACCENT, '#FFFFFF'), 11).pack(side='left')
        label(top, '  결과는 한곳에서', 12, 'bold', MUTED).pack(side='left')
        self.notice = label(text, notice, 13, wraplength=T.px(560))
        self.notice.pack(fill='x', pady=(T.px(6), T.px(4)))
        self.notice.bind('<Configure>', lambda e: self.notice.configure(wraplength=max(200, e.width - 8)))
        links = tk.Frame(text, bg=SURFACE)
        links.pack(fill='x')
        flat_name = Path(self.spec.flat).name
        link(links, f'{flat_name} 열기 →', lambda: self.app.open_folder(self.spec.flat_dir)).pack(side='left')
        link(links, '   입력 폴더 열기', lambda: self.app.open_folder(self.spec.watch_dir)).pack(side='left')

        # 작업 목록
        table = Card(self, fill=True, pad=18)
        table.pack(fill='both', expand=True, pady=(T.px(14), 0))
        top = tk.Frame(table.body, bg=SURFACE)
        top.pack(fill='x')
        label(top, '작업 목록', 15, 'bold').pack(side='left')
        self.state_text = label(top, '', 12, color=MUTED)
        self.state_text.pack(side='left', padx=(T.px(10), 0))
        link(top, '모아보기 →', lambda: self.app.show('results', key)).pack(side='right')
        link(top, '완료 항목 지우기   ', self.clear).pack(side='right')
        self.stop_button = Button(top, '멈추기', lambda: self.app.controller.stop(key), 'danger', size=12,
                                  height=28, padx=10)
        self.scroll = Scroll(table.body)
        self.scroll.pack(fill='both', expand=True, pady=(T.px(10), 0))
        self.grid_frame = self.scroll.inner
        self.refresh()

    # --- 옵션
    def _option_row(self, parent, title, caption, value, command, enabled=True):
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill='x', pady=T.px(5))
        text = tk.Frame(row, bg=SURFACE)
        text.pack(side='left', fill='x', expand=True)
        label(text, title, 13, 'bold').pack(anchor='w')
        label(text, caption, 11, color=MUTED).pack(anchor='w')
        Toggle(row, value, command, enabled).pack(side='right')
        return row

    def _pdf_options(self, parent):
        o = self.app.settings
        self._option_row(parent, '전체 PDF', '항상 만들어요 · 모아보기에 저장', True, None, False)
        self._option_row(parent, '페이지별 PDF', '한 쪽씩 나눈 PDF', o['pdf_pages'],
                         lambda v: self.app.set_option('pdf_pages', v))
        self._option_row(parent, '페이지별 JPG', '쪽마다 사진 파일', o['pdf_jpg'],
                         lambda v: self.app.set_option('pdf_jpg', v))
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill='x', pady=(T.px(6), 0))
        label(row, 'JPG 화질', 12, color=MUTED).pack(side='left')
        Segmented(row, [(150, '보통'), (200, '좋음'), (300, '최고')], o['dpi'],
                  lambda v: self.app.set_option('dpi', v)).pack(side='right')

    def _hwp_options(self, parent):
        o = self.app.settings
        label(parent, '글자 인식(OCR)', 12, color=MUTED).pack(anchor='w')
        Segmented(parent, [('auto', '필요할 때만'), ('always', '모든 쪽')], o['ocr'],
                  lambda v: self.app.set_option('ocr', v)).pack(anchor='w', pady=(T.px(4), T.px(10)))
        label(parent, '문서 언어', 12, color=MUTED).pack(anchor='w')
        Segmented(parent, [('kor', '한국어'), ('kor+eng', '한국어+영어'), ('eng', '영어')], o['lang'],
                  lambda v: self.app.set_option('lang', v)).pack(anchor='w', pady=(T.px(4), T.px(10)))
        label(parent, '스캔 문서는 OCR 때문에 시간이 걸려요.', 11, color=SUBTLE).pack(anchor='w')

    def _draw_zone(self):
        z = self.zone
        w, h = z.winfo_width(), z.winfo_height()
        z.delete('frame')
        color = ACCENT if self.zone_active else '#CFCBEA'
        fill = '#F7F5FE' if self.zone_active else '#FBFBFE'
        z.create_polygon(round_points(2, 2, w - 2, h - 2, T.px(10)), smooth=True, fill=fill, outline='',
                         tags='frame')
        z.create_line(*round_points(2, 2, w - 2, h - 2, T.px(10)), 2 + T.px(10), 2, smooth=True, fill=color,
                      dash=(6, 4), width=max(1, T.px(1.5)), tags='frame')
        z.tag_lower('frame')
        self.zone_inner.configure(bg=fill)
        for child in self._descendants(self.zone_inner):
            try:
                if child.cget('bg') in (SURFACE, '#FBFBFE', '#F7F5FE'):
                    child.configure(bg=fill)
            except tk.TclError:
                pass
        z.coords(self.zone_window, w / 2, h / 2)

    def _descendants(self, widget):
        for child in widget.winfo_children():
            yield child
            yield from self._descendants(child)

    def highlight(self, active):
        self.zone_active = active
        self._draw_zone()

    # --- 동작
    def pick_files(self):
        if self.key == 'pdf':
            types = [('지원하는 문서', ' '.join('*' + e for e in sorted(self.spec.exts))), ('모든 파일', '*.*')]
        else:
            types = [('PDF', '*.pdf'), ('모든 파일', '*.*')]
        paths = filedialog.askopenfilenames(parent=self, title='변환할 파일 선택', filetypes=types)
        if paths:
            self.app.add(paths, self.key)

    def pick_folder(self):
        path = filedialog.askdirectory(parent=self, title='변환할 폴더 선택 (하위 폴더 포함)')
        if path:
            self.app.add([path], self.key)

    def clear(self):
        self.app.controller.clear_finished()
        self.refresh()

    # --- 갱신
    def refresh(self):
        c = self.app.controller
        counts = c.counts(self.key)
        for name, widget in self.kpi.items():
            widget.configure(text=f'{counts[name]:,}', fg='#C23B3B' if name == 'fail' and counts[name] else TEXT)
        busy = c.busy(self.key)
        if busy:
            self.stop_button.pack(side='right', padx=(0, T.px(12)))
            self.state_text.configure(text='변환 중 · ' + (c.last_line[self.key].split('] ', 1)[-1][:60]))
        else:
            self.stop_button.pack_forget()
            self.state_text.configure(text='')
        items = [i for i in c.items if i.engine == self.key]
        signature = tuple((id(i), i.status, i.pages, i.error) for i in items)
        if signature == self.signature:
            return
        self.signature = signature
        self._render(items)

    def update_watch(self, running):
        for child in self.watch_pill.winfo_children():
            child.destroy()
        if running:
            Pill(self.watch_pill, '● 자동 감시 켜짐', PILL['on']).pack()
        else:
            Pill(self.watch_pill, '자동 감시 꺼짐', PILL['off']).pack()

    def _render(self, items):
        g = self.grid_frame
        for child in g.winfo_children():
            child.destroy()
        headers = ['파일 이름', '형식', '상태', '쪽수', '']
        widths = [0, 70, 120, 60, 170]
        for column, (text, width) in enumerate(zip(headers, widths)):
            g.columnconfigure(column, weight=1 if column == 0 else 0, minsize=T.px(width))
            label(g, text, 12, color=SUBTLE).grid(row=0, column=column, sticky='w', padx=T.px(6),
                                                 pady=(0, T.px(8)))
        tk.Frame(g, bg=LINE, height=1).grid(row=1, column=0, columnspan=5, sticky='ew')
        if not items:
            empty = tk.Frame(g, bg=SURFACE)
            empty.grid(row=2, column=0, columnspan=5, pady=T.px(28))
            label(empty, '아직 변환한 파일이 없어요', 14, 'bold', MUTED).pack()
            label(empty, '위 상자에 파일을 넣으면 여기에서 진행 상황을 볼 수 있어요.', 12, color=SUBTLE).pack(
                pady=(T.px(4), 0))
            self.app.register_drop(g)
            return
        for index, item in enumerate(reversed(items)):
            r = 2 + index * 2
            name = tk.Frame(g, bg=SURFACE)
            name.grid(row=r, column=0, sticky='ew', padx=T.px(6), pady=T.px(9))
            label(name, item.name, 13, 'bold').pack(anchor='w')
            sub = item.error if item.status in ('fail', 'retry') and item.error else item.origin
            if item.status == 'watch':
                sub = '백그라운드 자동 감시가 처리하고 있어요'
            if sub:
                label(name, sub[:110], 11, color='#C23B3B' if item.status == 'fail' else SUBTLE).pack(anchor='w')
            Pill(g, item.kind, KIND_COLOR.get(item.kind, PILL['queued']), 11).grid(row=r, column=1, sticky='w',
                                                                               padx=T.px(6))
            text = item.label + (' ···' if item.status == 'running' else '')
            Pill(g, text, PILL.get(item.status, PILL['queued'])).grid(row=r, column=2, sticky='w', padx=T.px(6))
            label(g, f'{item.pages:,}' if item.pages else '–', 13, color=MUTED).grid(row=r, column=3, sticky='w',
                                                                                    padx=T.px(6))
            actions = tk.Frame(g, bg=SURFACE)
            actions.grid(row=r, column=4, sticky='e', padx=T.px(6))
            output = item.output
            if output:
                Button(actions, '열기', lambda p=output: self.app.open_file(p), 'soft', 12, height=28,
                       padx=12).pack(side='left')
                Button(actions, '위치', lambda p=output: engines.reveal(p), 'secondary', 12, height=28,
                       padx=12).pack(side='left', padx=(T.px(6), 0))
            elif item.status == 'fail':
                Button(actions, '자세히', lambda i=item: self.app.show_error(i), 'danger', 12, height=28,
                       padx=12).pack(side='left')
            elif item.status == 'stopped' and item.origin:
                Button(actions, '다시 시작', lambda i=item: self.app.add([i.origin], self.key), 'soft', 12,
                       height=28, padx=12).pack(side='left')
            tk.Frame(g, bg=LINE, height=1).grid(row=r + 1, column=0, columnspan=5, sticky='ew')
        self.app.register_drop(g)


class ResultsPage(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=BG)
        self.app, self.key = app, 'pdf'
        head = tk.Frame(self, bg=BG)
        head.pack(fill='x', pady=(0, T.px(16)))
        label(head, '결과 모아보기', 22, 'bold').pack(side='left')
        label(head, '   폴더를 열지 않고 완성된 파일을 바로 열어요.', 13, color=MUTED).pack(side='left', pady=(T.px(6), 0))

        card = Card(self, fill=True, pad=18)
        card.pack(fill='both', expand=True)
        top = tk.Frame(card.body, bg=SURFACE)
        top.pack(fill='x')
        self.tabs = Segmented(top, [('pdf', 'PDF'), ('hwp', '한글')], 'pdf', self.switch, 13)
        self.tabs.pack(side='left')
        search = tk.Frame(top, bg='#F4F5F8', padx=T.px(10), pady=T.px(5))
        search.pack(side='left', padx=(T.px(14), 0))
        tk.Label(search, text=T.icon('search'), font=T.font(12, icon=True), bg='#F4F5F8', fg=SUBTLE).pack(side='left')
        self.query = tk.StringVar()
        entry = tk.Entry(search, textvariable=self.query, font=T.font(13), bd=0, bg='#F4F5F8', fg=TEXT,
                         width=24, insertbackground=TEXT, highlightthickness=0)
        entry.pack(side='left', padx=(T.px(6), 0))
        self.query.trace_add('write', lambda *a: self.refresh())
        Button(top, '폴더 열기', lambda: self.app.open_folder(SPECS[self.key].flat_dir), 'secondary', 12,
               icon='folder', height=30).pack(side='right')
        Button(top, '새로 고침', self.refresh, 'secondary', 12, icon='refresh', height=30).pack(
            side='right', padx=(0, T.px(8)))
        self.summary = label(card.body, '', 12, color=MUTED)
        self.summary.pack(anchor='w', pady=(T.px(12), 0))
        self.scroll = Scroll(card.body)
        self.scroll.pack(fill='both', expand=True, pady=(T.px(8), 0))

    def switch(self, key):
        self.key = key
        self.refresh()

    def refresh(self):
        self.tabs.set(self.key)
        spec = SPECS[self.key]
        files = engines.results(spec)
        query = self.query.get().strip().lower()
        if query:
            files = [p for p in files if query in p.name.lower()]
        total = sum(p.stat().st_size for p in files)
        self.summary.configure(text=f'{spec.flat_dir.name} · {len(files):,}개 · {human_size(total)}')
        g = self.scroll.inner
        for child in g.winfo_children():
            child.destroy()
        for column, (text, width) in enumerate(zip(['파일 이름', '크기', '만든 시각', ''], [0, 90, 150, 170])):
            g.columnconfigure(column, weight=1 if column == 0 else 0, minsize=T.px(width))
            label(g, text, 12, color=SUBTLE).grid(row=0, column=column, sticky='w', padx=T.px(6), pady=(0, T.px(8)))
        tk.Frame(g, bg=LINE, height=1).grid(row=1, column=0, columnspan=4, sticky='ew')
        if not files:
            empty = tk.Frame(g, bg=SURFACE)
            empty.grid(row=2, column=0, columnspan=4, pady=T.px(36))
            label(empty, '아직 완성된 파일이 없어요' if not query else '찾는 파일이 없어요', 14, 'bold', MUTED).pack()
            return
        for index, path in enumerate(files[:500]):
            r = 2 + index * 2
            stat = path.stat()
            name = tk.Frame(g, bg=SURFACE)
            name.grid(row=r, column=0, sticky='ew', padx=T.px(6), pady=T.px(9))
            label(name, path.name, 13, 'bold').pack(anchor='w')
            folder = path.parent.relative_to(spec.flat_dir).as_posix()
            if folder != '.':
                label(name, folder, 11, color=SUBTLE).pack(anchor='w')
            label(g, human_size(stat.st_size), 13, color=MUTED).grid(row=r, column=1, sticky='w', padx=T.px(6))
            label(g, time.strftime('%Y-%m-%d %H:%M', time.localtime(stat.st_mtime)), 13, color=MUTED).grid(
                row=r, column=2, sticky='w', padx=T.px(6))
            actions = tk.Frame(g, bg=SURFACE)
            actions.grid(row=r, column=3, sticky='e', padx=T.px(6))
            Button(actions, '열기', lambda p=path: self.app.open_file(p), 'soft', 12, height=28, padx=12).pack(
                side='left')
            Button(actions, '위치', lambda p=path: engines.reveal(p), 'secondary', 12, height=28, padx=12).pack(
                side='left', padx=(T.px(6), 0))
            tk.Frame(g, bg=LINE, height=1).grid(row=r + 1, column=0, columnspan=4, sticky='ew')


class SettingsPage(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=BG)
        self.app = app
        head = tk.Frame(self, bg=BG)
        head.pack(fill='x', pady=(0, T.px(16)))
        label(head, '설정', 22, 'bold').pack(side='left')
        self.content = tk.Frame(self, bg=BG)
        self.content.pack(fill='both', expand=True)

    def refresh(self):
        for child in self.content.winfo_children():
            child.destroy()
        watch = Card(self.content, pad=20)
        watch.pack(fill='x')
        label(watch.body, '자동 감시', 15, 'bold').pack(anchor='w')
        label(watch.body, '켜 두면 이 창을 닫아도 입력 폴더에 넣은 파일을 알아서 변환해요.', 12, color=MUTED).pack(
            anchor='w', pady=(T.px(2), T.px(10)))
        for key, spec in SPECS.items():
            row = tk.Frame(watch.body, bg=SURFACE)
            row.pack(fill='x', pady=T.px(6))
            running = engines.is_running(spec) and not self.app.controller.busy(key)
            label(row, spec.title, 13, 'bold').pack(side='left')
            Pill(row, '실행 중' if running else '꺼짐', PILL['on' if running else 'off']).pack(
                side='left', padx=(T.px(10), 0))
            if running:
                Button(row, '끄기', lambda s=spec: self.app.background(s, 'stop'), 'secondary', 12,
                       height=30).pack(side='right')
            else:
                Button(row, '켜기', lambda s=spec: self.app.background(s, 'start'), 'soft', 12,
                       height=30).pack(side='right')
            auto = tk.Frame(row, bg=SURFACE)
            auto.pack(side='right', padx=(0, T.px(18)))
            label(auto, '로그인할 때 자동 시작  ', 12, color=MUTED).pack(side='left')
            Toggle(auto, engines.autostart_enabled(spec),
                   lambda v, s=spec: self.app.background(s, 'enable' if v else 'disable'),
                   engines.IS_WINDOWS).pack(side='left')

        install = Card(self.content, pad=20)
        install.pack(fill='x', pady=(T.px(14), 0))
        label(install.body, '설치 상태', 15, 'bold').pack(anchor='w')
        label(install.body, '설치.bat 하나로 Python과 필요한 프로그램을 모두 설치해요. 문제가 생기면 다시 실행하세요.',
              12, color=MUTED).pack(anchor='w', pady=(T.px(2), T.px(10)))
        for key, spec in SPECS.items():
            row = tk.Frame(install.body, bg=SURFACE)
            row.pack(fill='x', pady=T.px(6))
            label(row, spec.title, 13, 'bold').pack(side='left')
            ok = spec.installed
            Pill(row, '설치됨' if ok else '설치 필요', PILL['on' if ok else 'warn']).pack(side='left',
                                                                                    padx=(T.px(10), 0))
            link(row, '실행기록 열기', lambda s=spec: self.app.open_file(s.base / '실행기록.log')).pack(side='right')
            if key == 'hwp':
                link(row, '한글 호환성 점검   ', lambda s=spec: self.app.run_bat(s.base / '한글 호환성 점검.bat')
                     ).pack(side='right')
        row = tk.Frame(install.body, bg=SURFACE)
        row.pack(fill='x', pady=(T.px(12), 0))
        Button(row, '설치 / 복구 실행', lambda: self.app.run_bat(engines.ROOT / '설치.bat'), 'secondary', 12,
               height=30).pack(side='left')
        Button(row, '프로그램 폴더 열기', lambda: self.app.open_folder(engines.ROOT), 'secondary', 12, icon='folder',
               height=30).pack(side='left', padx=(T.px(8), 0))

        update = Card(self.content, pad=20)
        update.pack(fill='x', pady=(T.px(14), 0))
        label(update.body, '업데이트', 15, 'bold').pack(anchor='w')
        label(update.body, f'현재 버전 {updater.current_version()}. 프로그램을 켤 때 새 버전이 있으면 알려 드려요.',
              12, color=MUTED).pack(anchor='w', pady=(T.px(2), T.px(10)))
        row = tk.Frame(update.body, bg=SURFACE)
        row.pack(fill='x', pady=T.px(4))
        label(row, '켤 때 자동으로 업데이트 확인', 13, 'bold').pack(side='left')
        Toggle(row, self.app.settings.get('auto_update', True),
               lambda v: self.app.set_option('auto_update', v)).pack(side='right')
        row2 = tk.Frame(update.body, bg=SURFACE)
        row2.pack(fill='x', pady=(T.px(10), 0))
        Button(row2, '지금 업데이트 확인', self.app.manual_update_check, 'secondary', 12, icon='refresh',
               height=30).pack(side='left')
        link(row2, '릴리즈 페이지 열기  ', lambda: self.app.open_file(updater.RELEASES_PAGE)).pack(side='right')

        about = Card(self.content, pad=20)
        about.pack(fill='x', pady=(T.px(14), 0))
        label(about.body, '알아 두기', 15, 'bold').pack(anchor='w')
        for text in ('원본 파일은 지우거나 바꾸지 않아요. 입력 폴더에는 사본이 들어가요.',
                     '같은 파일을 다시 넣으면 이미 변환된 결과를 바로 보여 줘요.',
                     '한글·Word·PowerPoint·Excel 변환에는 해당 프로그램이 PC에 설치되어 있어야 해요.'):
            label(about.body, '·  ' + text, 12, color=MUTED).pack(anchor='w', pady=(T.px(4), 0))


# ---------------------------------------------------------------- 앱
class App:
    DEFAULTS = {'pdf_pages': True, 'pdf_jpg': True, 'dpi': 200, 'ocr': 'auto', 'lang': 'kor+eng',
                'page': 'pdf', 'auto_update': True, 'skip_version': '', 'settings_version': SETTINGS_VERSION}

    def __init__(self):
        global T
        self.dnd = False
        try:
            from tkinterdnd2 import TkinterDnD
            self.root = TkinterDnD.Tk()
            self.dnd = True
        except Exception:
            self.root = tk.Tk()
        T = Theme(self.root)
        self.root.title('문서변환기')
        self.root.configure(bg=BG)
        width = min(T.px(1240), self.root.winfo_screenwidth() - 40)
        height = min(T.px(860), self.root.winfo_screenheight() - 80)
        self.root.geometry(f'{width}x{height}')
        self.root.minsize(min(T.px(1000), width), min(T.px(660), height))
        self._set_icon()
        self.settings = dict(self.DEFAULTS)
        try:
            saved = json.loads(SETTINGS.read_text(encoding='utf-8'))
            self.settings.update(migrate_settings(saved))
            if saved != self.settings:
                self.save_settings()
        except (OSError, ValueError):
            pass
        self.controller = Controller()
        self.apply_options()
        self.watching = {}

        self.sidebar = tk.Frame(self.root, bg=SURFACE, width=T.px(232))
        self.sidebar.pack(side='left', fill='y')
        self.sidebar.pack_propagate(False)
        tk.Frame(self.root, bg=BORDER, width=1).pack(side='left', fill='y')
        self.main = tk.Frame(self.root, bg=BG, padx=T.px(28), pady=T.px(24))
        self.main.pack(side='left', fill='both', expand=True)
        # 업데이트 안내 띠. 평소에는 비어서 높이가 0이고, 새 버전이 있으면 내용을 채운다.
        self.banner_host = tk.Frame(self.main, bg=BG)
        self.banner_host.pack(side='top', fill='x')
        self.update_info = None
        self.updating = False

        brand = tk.Frame(self.sidebar, bg=SURFACE, padx=T.px(20), pady=T.px(22))
        brand.pack(fill='x')
        # 바로가기·작업표시줄 아이콘(icon.png)과 같은 모양. 그림을 줄이면 글자가 뭉개져 직접 그린다.
        size = T.px(28)
        self._logo_font = tkfont.Font(self.root, family=T.family, size=-T.px(11), weight='bold')
        logo = tk.Canvas(brand, width=size, height=size, bg=SURFACE, highlightthickness=0)
        logo.create_polygon(round_points(0, 0, size, size, T.px(7)), smooth=True, fill=ACCENT, outline='')
        logo.create_text(size / 2, size / 2, text='PDF', font=self._logo_font, fill='#FFFFFF')
        logo.pack(side='left')
        label(brand, '  문서변환기', 16, 'bold').pack(side='left')

        self.nav = {}
        self._section('변환')
        self._nav('pdf', 'PDF로 바꾸기', 'pdf', '한글·Office → PDF')
        self._nav('hwp', '한글로 바꾸기', 'hwp', 'PDF → 한글')
        self._section('결과')
        self._nav('results', '결과 모아보기', 'results')
        self._section('설정')
        self._nav('settings', '설정', 'settings')
        foot = tk.Frame(self.sidebar, bg=SURFACE, padx=T.px(20), pady=T.px(18))
        foot.pack(side='bottom', fill='x')
        label(foot, '원본은 그대로 두고\n사본으로 변환해요.', 11, color=SUBTLE).pack(anchor='w')

        self.pages = {
            'pdf': ConvertPage(self.main, self, 'pdf'),
            'hwp': ConvertPage(self.main, self, 'hwp'),
            'results': ResultsPage(self.main, self),
            'settings': SettingsPage(self.main, self),
        }
        self.current = None
        self.toast_widget = None
        for page in ('pdf', 'hwp'):
            self.register_drop(self.pages[page])
        self.root.bind_all('<Control-o>', lambda e: self.current in ('pdf', 'hwp') and self.pages[self.current].pick_files())
        self.show(self.settings.get('page', 'pdf') if self.settings.get('page') in ('pdf', 'hwp') else 'pdf')
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.after(300, self.tick)
        self.root.after(200, self.check_watch)
        if self.settings.get('auto_update', True):
            self.root.after(1200, self.start_update_check)
        if engines.IS_WINDOWS:
            # 작업표시줄 아이콘: 앱 ID가 붙은 시작 메뉴 바로가기를 만들어 둔다(다음 실행부터 적용).
            import threading
            import winshell
            threading.Thread(target=winshell.ensure_shortcuts, daemon=True).start()

    # --- 사이드바
    def _section(self, text):
        label(self.sidebar, text, 11, 'bold', SUBTLE).pack(anchor='w', padx=T.px(22), pady=(T.px(14), T.px(4)))

    def _nav(self, key, text, icon, caption=None):
        row = tk.Frame(self.sidebar, bg=SURFACE, cursor='hand2')
        row.pack(fill='x', padx=T.px(12), pady=T.px(1))
        bar = tk.Frame(row, bg=SURFACE, width=T.px(3))
        bar.pack(side='left', fill='y')
        inner = tk.Frame(row, bg=SURFACE, padx=T.px(10), pady=T.px(8))
        inner.pack(side='left', fill='x', expand=True)
        glyph = tk.Label(inner, text=T.icon(icon), font=T.font(14, icon=True), bg=SURFACE, fg=MUTED, width=2)
        glyph.pack(side='left')
        texts = tk.Frame(inner, bg=SURFACE)
        texts.pack(side='left', padx=(T.px(6), 0))
        title = tk.Label(texts, text=text, font=T.font(13), bg=SURFACE, fg=TEXT, anchor='w')
        title.pack(anchor='w')
        widgets = [row, inner, glyph, texts, title]
        if caption:
            small = tk.Label(texts, text=caption, font=T.font(11), bg=SURFACE, fg=SUBTLE, anchor='w')
            small.pack(anchor='w')
            widgets.append(small)
        for widget in widgets:
            widget.bind('<Button-1>', lambda e: self.show(key))
            widget.bind('<Enter>', lambda e: self._paint_nav(key, hover=True))
            widget.bind('<Leave>', lambda e: self._paint_nav(key))
        self.nav[key] = (bar, widgets, glyph, title)

    def _paint_nav(self, key, hover=False):
        bar, widgets, glyph, title = self.nav[key]
        active = key == self.current
        bg = ACCENT_SOFT if active else ('#F6F6FA' if hover else SURFACE)
        for widget in widgets[1:]:
            widget.configure(bg=bg)
        widgets[0].configure(bg=SURFACE)
        bar.configure(bg=ACCENT if active else SURFACE)
        glyph.configure(fg=ACCENT if active else MUTED)
        title.configure(fg=ACCENT_TEXT if active else TEXT, font=T.font(13, 'bold' if active else 'normal'))

    def show(self, key, tab=None):
        if self.current:
            self.pages[self.current].pack_forget()
        self.current = key
        page = self.pages[key]
        page.pack(fill='both', expand=True)
        if key == 'results':
            if tab:
                page.key = tab
            page.refresh()
        elif key == 'settings':
            page.refresh()
        else:
            page.refresh()
            self.settings['page'] = key
            self.save_settings()
        for name in self.nav:
            self._paint_nav(name)

    # --- 끌어다 놓기
    def register_drop(self, widget):
        if not self.dnd:
            return
        from tkinterdnd2 import DND_FILES
        stack = [widget]
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            try:
                w.drop_target_register(DND_FILES)
                w.dnd_bind('<<DropEnter>>', self._drop_enter)
                w.dnd_bind('<<DropLeave>>', self._drop_leave)
                w.dnd_bind('<<Drop>>', self._drop)
            except (tk.TclError, AttributeError):
                pass

    def _drop_enter(self, event):
        if self.current in ('pdf', 'hwp'):
            self.pages[self.current].highlight(True)
        return event.action

    def _drop_leave(self, event):
        if self.current in ('pdf', 'hwp'):
            self.pages[self.current].highlight(False)
        return event.action

    def _drop(self, event):
        if self.current in ('pdf', 'hwp'):
            self.pages[self.current].highlight(False)
            self.add(self.root.tk.splitlist(event.data), self.current)
        return event.action

    # --- 동작
    def add(self, paths, key):
        spec = SPECS[key]
        if not spec.installed:
            messagebox.showwarning('설치 필요', f'{spec.title} 기능이 아직 설치되지 않았어요.\n'
                                   '프로그램 폴더의 설치.bat을 먼저 실행하세요.', parent=self.root)
            return
        try:
            items, skipped = self.controller.add(paths, key)
        except OSError as exc:
            messagebox.showerror('추가 실패', str(exc), parent=self.root)
            return
        if items:
            text = f'{len(items)}개 파일을 추가했어요'
            if skipped:
                text += f' · 지원하지 않는 파일 {len(skipped)}개 제외'
            self.toast(text)
        elif skipped:
            other = 'hwp' if key == 'pdf' else 'pdf'
            hint = ''
            if any(Path(p).suffix.lower() in SPECS[other].exts for p in skipped):
                hint = f'\n[{SPECS[other].title}] 메뉴에서 넣어 보세요.'
            self.toast('이 메뉴에서 바꿀 수 없는 파일이에요.' + hint, error=True)
        else:
            self.toast('변환할 파일을 찾지 못했어요.', error=True)
        self.pages[key].refresh()

    def set_option(self, name, value):
        self.settings[name] = value
        self.save_settings()
        self.apply_options()

    def apply_options(self):
        s = self.settings
        pdf = ['--dpi', str(s['dpi'])]
        if not s['pdf_pages']:
            pdf.append('--no-page-pdf')
        if not s['pdf_jpg']:
            pdf.append('--no-jpg')
        self.controller.options['pdf'] = pdf
        self.controller.options['hwp'] = ['--ocr', s['ocr'], '--language', s['lang']]

    def save_settings(self):
        try:
            SETTINGS.write_text(json.dumps(self.settings, ensure_ascii=False), encoding='utf-8')
        except OSError:
            pass

    def open_file(self, path):
        try:
            engines.open_path(path)
        except OSError as exc:
            messagebox.showerror('열 수 없음', f'{path}\n\n{exc}', parent=self.root)

    def open_folder(self, path):
        Path(path).mkdir(parents=True, exist_ok=True)
        self.open_file(path)

    def run_bat(self, path):
        if not engines.IS_WINDOWS:
            self.toast('Windows에서만 실행할 수 있어요.', error=True)
            return
        subprocess.Popen(['cmd', '/c', 'start', '', str(path)], cwd=str(Path(path).parent),
                         creationflags=engines.NO_WINDOW)

    def background(self, spec, command):
        try:
            engines.background(spec, command)
        except Exception as exc:
            messagebox.showerror('자동 감시', str(exc), parent=self.root)
        self.root.after(800, self.check_watch)
        if self.current == 'settings':
            self.root.after(900, self.pages['settings'].refresh)

    def show_error(self, item):
        log = SPECS[item.engine].base / '실행기록.log'
        if messagebox.askyesno('변환 실패', f'{item.name}\n\n{item.error or "원인을 알 수 없어요."}\n\n'
                               '실행기록을 열어 볼까요?', parent=self.root) and log.exists():
            self.open_file(log)

    def toast(self, text, error=False):
        if self.toast_widget is not None:
            self.toast_widget.destroy()
        box = tk.Frame(self.root, bg='#2A2C3A' if not error else '#B23636', padx=T.px(16), pady=T.px(10))
        tk.Label(box, text=text, font=T.font(13, 'bold'), fg='#FFFFFF', bg=box.cget('bg'), justify='left').pack()
        box.place(relx=1.0, rely=1.0, x=-T.px(28), y=-T.px(24), anchor='se')
        self.toast_widget = box
        self.root.after(3200, lambda: box.destroy() if self.toast_widget is box else None)

    # --- 주기적 갱신
    def tick(self):
        try:
            self.controller.poll()
            if self.current in ('pdf', 'hwp'):
                self.pages[self.current].refresh()
        finally:
            self.root.after(400, self.tick)

    def check_watch(self):
        for key in ('pdf', 'hwp'):
            running = engines.is_running(SPECS[key]) and not self.controller.busy(key)
            if self.watching.get(key) != running:
                self.watching[key] = running
                self.pages[key].update_watch(running)
        self.root.after(3000, self.check_watch)

    def close(self):
        busy = [SPECS[k].title for k in ('pdf', 'hwp') if self.controller.busy(k)]
        if busy and not messagebox.askyesno(
                '변환 중', ', '.join(busy) + ' 작업이 진행 중이에요.\n창을 닫아도 지금 파일까지는 마저 변환해요. 닫을까요?',
                parent=self.root):
            return
        for key in busy:
            self.controller.stop(key)
        self.root.destroy()

    # --- 자동 업데이트
    def start_update_check(self):
        import threading
        self._update_found = None
        def work():
            try:
                self._update_found = updater.check(timeout=6) or False
            except Exception:
                self._update_found = False
        threading.Thread(target=work, daemon=True).start()
        self.root.after(600, self._poll_update_check)

    def _poll_update_check(self):
        if self._update_found is None:
            return self.root.after(600, self._poll_update_check)
        info = self._update_found
        if info and info.get('version') and info['version'] != self.settings.get('skip_version'):
            self.update_info = info
            self.show_update_banner(info)

    def manual_update_check(self):
        """설정에서 직접 '지금 확인'을 눌렀을 때. 결과를 반드시 알려 준다."""
        self.toast('업데이트 확인 중…')
        import threading
        self._manual_found = None
        def work():
            try:
                self._manual_found = updater.check(timeout=8) or False
            except Exception:
                self._manual_found = False
        threading.Thread(target=work, daemon=True).start()
        self.root.after(500, self._poll_manual_check)

    def _poll_manual_check(self):
        if getattr(self, '_manual_found', None) is None:
            return self.root.after(500, self._poll_manual_check)
        info = self._manual_found
        if info and info.get('version'):
            self.update_info = info
            self.settings['skip_version'] = ''
            self.save_settings()
            self.show_update_banner(info)
            self.toast(f"새 버전 {info['version']}이 있어요.")
        else:
            self.toast(f'이미 최신 버전이에요. (현재 {updater.current_version()})')

    def _clear_banner(self):
        for child in self.banner_host.winfo_children():
            child.destroy()

    def show_update_banner(self, info):
        self._clear_banner()
        card = Card(self.banner_host, pad=0, color=ACCENT, border=ACCENT)
        card.pack(fill='x', pady=(0, T.px(14)))
        row = tk.Frame(card.body, bg=ACCENT, padx=T.px(18), pady=T.px(14))
        row.pack(fill='x')
        text = tk.Frame(row, bg=ACCENT)
        text.pack(side='left', fill='x', expand=True)
        head = tk.Frame(text, bg=ACCENT)
        head.pack(anchor='w')
        tk.Label(head, text=T.icon('refresh') + '  새 버전이 나왔어요', font=T.font(15, 'bold', icon=False),
                 bg=ACCENT, fg='#FFFFFF').pack(side='left')
        tk.Label(text, text=f"{info.get('name') or info['version']}  ·  지금 {updater.current_version()} → {info['version']}",
                 font=T.font(12), bg=ACCENT, fg='#EFECFC').pack(anchor='w', pady=(T.px(3), 0))
        buttons = tk.Frame(row, bg=ACCENT)
        buttons.pack(side='right')
        if (info.get('notes') or '').strip():
            link_white(buttons, '변경 내용', lambda: self.show_update_notes(info)).pack(side='left', padx=(0, T.px(12)))
        Button(buttons, '나중에', self.dismiss_update, 'soft', 12, height=34).pack(side='left')
        Button(buttons, '지금 업데이트', self.do_update, 'secondary', 13, height=34, padx=16).pack(
            side='left', padx=(T.px(8), 0))

    def dismiss_update(self):
        if self.update_info:
            self.settings['skip_version'] = self.update_info['version']
            self.save_settings()
        self._clear_banner()

    def show_update_notes(self, info):
        messagebox.showinfo(f"{info['version']} 변경 내용",
                            (info.get('notes') or '자세한 내용은 릴리즈 페이지를 확인하세요.')[:4000],
                            parent=self.root)

    def do_update(self):
        if self.updating or not self.update_info:
            return
        self.updating = True
        self._clear_banner()
        card = Card(self.banner_host, pad=0, color=ACCENT, border=ACCENT)
        card.pack(fill='x', pady=(0, T.px(14)))
        row = tk.Frame(card.body, bg=ACCENT, padx=T.px(18), pady=T.px(14))
        row.pack(fill='x')
        self._progress_label = tk.Label(row, text='업데이트 내려받는 중…', font=T.font(13, 'bold'),
                                        bg=ACCENT, fg='#FFFFFF')
        self._progress_label.pack(side='left')
        self._progress = None
        self._update_done = None
        import threading
        def work():
            try:
                def on_progress(got, total):
                    self._progress = (got, total)
                proc = updater.download_and_apply(self.update_info, progress=on_progress, pid=os.getpid())
                self._update_done = ('ok', proc)
            except Exception as exc:
                self._update_done = ('fail', str(exc))
        threading.Thread(target=work, daemon=True).start()
        self.root.after(300, self._poll_update_apply)

    def _poll_update_apply(self):
        if self._progress and getattr(self, '_progress_label', None):
            got, total = self._progress
            if total:
                self._progress_label.configure(text=f'업데이트 내려받는 중…  {got * 100 // total}%')
        if self._update_done is None:
            return self.root.after(300, self._poll_update_apply)
        kind, payload = self._update_done
        if kind == 'ok':
            if engines.IS_WINDOWS:
                # 적용기가 프로그램 종료를 기다렸다가 덮어쓰고 다시 실행한다.
                self._progress_label.configure(text='적용하고 다시 시작할게요…')
                for key in ('pdf', 'hwp'):
                    if self.controller.busy(key):
                        self.controller.stop(key)
                self.root.after(700, self.root.destroy)
            else:
                self.updating = False
                self._clear_banner()
                self.toast('업데이트를 적용했어요. 프로그램을 다시 시작하세요.')
        else:
            self.updating = False
            self._clear_banner()
            messagebox.showwarning('자동 업데이트 실패',
                                   f"자동 적용에 실패했어요.\n{payload}\n\n릴리즈 페이지를 열어 직접 내려받아 주세요.",
                                   parent=self.root)
            self.open_file(self.update_info['page'])

    def _set_icon(self):
        """창·작업표시줄 아이콘.

        Windows 작업표시줄은 창의 '큰 아이콘'을 쓰는데 Tk가 이를 확실히 바꿔 주지 않아
        파이썬 아이콘이 남는다. 그래서 Tk 설정과 별도로, 창이 뜬 뒤 Windows에 큰·작은
        아이콘을 직접 지정한다(WM_SETICON). Store 파이썬은 이것만으로 안 돼 창에 앱 ID도 붙인다.
        """
        ico, png = APP / 'icon.ico', APP / 'icon.png'
        if png.is_file():
            try:
                self._icon_image = tk.PhotoImage(file=str(png))
                self.root.iconphoto(True, self._icon_image)
            except tk.TclError:
                pass
        if engines.IS_WINDOWS and ico.is_file():
            # Tk의 iconbitmap은 PNG가 섞인 .ico를 못 읽어 쓰지 않는다. Windows가 직접 읽게 한다.
            # 최상위 창은 창이 처음 화면에 나올 때 생긴다. 화면 구성이 오래 걸리면 시간 예약(after)이
            # 그보다 먼저 돌아 지정이 빠지므로, 창이 나온 때(<Map>) 지정하고 Tk가 되돌릴 때를 대비해 한 번 더 한다.
            self._win_icons = []

            def on_map(event):
                if event.widget is self.root and not self._win_icons:
                    self._set_win_icon(ico)
                    self.root.after(500, lambda: self._set_win_icon(ico))
            self.root.bind('<Map>', on_map, add='+')

    def _set_win_icon(self, ico):
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetParent.restype = wintypes.HWND
            user32.GetParent.argtypes = [wintypes.HWND]
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                          ctypes.c_int, ctypes.c_int, wintypes.UINT]
            user32.SendMessageW.restype = ctypes.c_ssize_t
            user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            frame = self.root.winfo_id()
            wrapper = user32.GetParent(frame)   # Tk 창을 감싼 실제 최상위 창. 창이 처음 그려진 뒤에 생긴다.
            hwnd = wrapper or frame
            if wrapper:
                import winshell
                winshell.tag_window(wrapper)
            for which, metric in ((1, 11), (0, 49)):  # ICON_BIG/SM_CXICON, ICON_SMALL/SM_CXSMICON
                size = user32.GetSystemMetrics(metric) or (32 if which else 16)
                handle = user32.LoadImageW(None, str(ico), 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
                if handle:
                    self._win_icons.append(handle)   # 창이 있는 동안 해제하지 않는다
                    user32.SendMessageW(hwnd, 0x80, which, handle)  # WM_SETICON
        except Exception:
            pass

    def run(self):
        self.root.mainloop()
