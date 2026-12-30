"""Windows API の薄いラッパー（ウィンドウ一覧・モニター・ホットキー・スリープ抑止）"""
import ctypes
import os
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
    ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumDisplayMonitors.argtypes = [
    wintypes.HDC, ctypes.c_void_p, MONITORENUMPROC, wintypes.LPARAM]


def set_dpi_aware():
    """座標を実ピクセルで扱う。Tk を作る前に呼ぶこと。"""
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except AttributeError:
        pass
    user32.SetProcessDPIAware()


def list_windows():
    """録画対象にできるウィンドウを [(hwnd, title)] で返す。自分自身は除く。"""
    found = []
    me = os.getpid()

    @WNDENUMPROC
    def visit(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == me:
            return True
        cloaked = ctypes.c_int(0)
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return True
        if not user32.IsIconic(hwnd):
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            if r.right - r.left < 120 or r.bottom - r.top < 90:
                return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if buf.value != "Program Manager":
            found.append((int(hwnd), buf.value))
        return True

    user32.EnumWindows(visit, 0)
    return found


def window_rect(hwnd):
    """影を除いた、見た目どおりの外枠 (左, 上, 右, 下)"""
    r = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def child_rects(hwnd):
    """見えている子ウィンドウの、親の左上を基準にした範囲"""
    x, y, _r, _b = window_rect(hwnd)
    found = set()

    @WNDENUMPROC
    def visit(child, _):
        if user32.IsWindowVisible(child):
            r = wintypes.RECT()
            user32.GetWindowRect(child, ctypes.byref(r))
            if r.right - r.left >= 64 and r.bottom - r.top >= 64:
                found.add((r.left - x, r.top - y, r.right - x, r.bottom - y))
        return True

    user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
    user32.EnumChildWindows(hwnd, visit, 0)
    return list(found)[:200]


def monitor_of(rect):
    """rect と最も広く重なるモニターの範囲"""
    left, top, right, bottom = rect

    def shared(m):
        return (max(0, min(right, m[2]) - max(left, m[0]))
                * max(0, min(bottom, m[3]) - max(top, m[1])))
    return max(list_monitors(), key=shared)


def make_overlay(widget_id):
    """クリックを通し、フォーカスを奪わず、録画に写らない窓にする。写らない設定ができたら True。"""
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetLayeredWindowAttributes.argtypes = [
        wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
    hwnd = user32.GetAncestor(widget_id, 2)
    style = user32.GetWindowLongPtrW(hwnd, -20)
    # LAYERED | TRANSPARENT | NOACTIVATE | TOOLWINDOW
    user32.SetWindowLongPtrW(hwnd, -20, style | 0x80000 | 0x20 | 0x8000000 | 0x80)
    user32.SetLayeredWindowAttributes(hwnd, 0, 255, 2)
    return bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))


def is_window(hwnd):
    return bool(user32.IsWindow(hwnd))


def is_minimized(hwnd):
    return bool(user32.IsIconic(hwnd))


def list_monitors():
    """[(left, top, right, bottom)]。順序は録画ライブラリの番号（1始まり）と同じ。"""
    rects = []

    @MONITORENUMPROC
    def visit(_m, _dc, rect, _):
        r = rect.contents
        rects.append((r.left, r.top, r.right, r.bottom))
        return True

    user32.EnumDisplayMonitors(None, None, visit, 0)
    return rects


def virtual_screen():
    """全モニターを合わせた領域 (x, y, 幅, 高さ)"""
    return tuple(user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))


def restore_window(hwnd):
    """最小化されたウィンドウを、操作中の画面を奪わずに元へ戻す"""
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow(hwnd, 4)


def keep_awake(on):
    """録画中のスリープと画面オフを防ぐ。呼んだスレッドが生きている間だけ有効。"""
    flags = 0x80000000 | (0x1 | 0x2 if on else 0)
    kernel32.SetThreadExecutionState(ctypes.c_uint(flags))


_mutex = None


def claim_single_instance(name):
    """二重起動の防止。インストーラーもこの名前で起動中かどうかを判定する。"""
    global _mutex
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    ctypes.set_last_error(0)
    _mutex = kernel32.CreateMutexW(None, False, name)
    return ctypes.get_last_error() != 183


class HotKey(threading.Thread):
    """Ctrl+Alt+F9 が押されたら callback を呼ぶ（別スレッドから）。"""

    def __init__(self, callback):
        super().__init__(daemon=True)
        self.callback = callback
        self.ok = None
        self.ready = threading.Event()

    def run(self):
        self.ok = bool(user32.RegisterHotKey(None, 1, 0x1 | 0x2 | 0x4000, 0x78))
        self.ready.set()
        if not self.ok:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:
                self.callback()
