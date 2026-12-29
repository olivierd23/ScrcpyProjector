# -*- coding: utf-8 -*-
"""
scrcpy v5.1 桌面守护与视觉增强模块（capsule_dock 架构，单实例常驻，pythonw.exe 无黑框运行）
核心能力：
1. 严格设备强隔离：按精确窗口标题 + runtime_state 子进程 PID 绑定，绝不跨设备兜底；
   写盘前严格校验横竖屏方向与宽高比，杜绝正方形/变形脏数据污染配置；
2. 严格顶层遮挡校验（WindowFromPoint + GetAncestor(GA_ROOT)）：
   只有鼠标正下方最顶层可见窗口确系本套件受管窗口（胶囊条 / 三态开关 / 对应投屏窗）时，
   才响应悬停、点击、展开、唤醒或拖动；被浏览器/文档等遮挡时一律静默忽略；
3. 底部清透亚克力胶囊条 + 点击向上延伸展开（约 520ms 缓动）：
   - 常态收起为底边对齐、无白边清透冷白（#F4F9FF）小胶囊条，视频窗隐藏不占桌面干扰；
   - 悬停胶囊条约 520ms 柔和呼吸变微不透明（不自动展开）；
   - 点击胶囊条后纯亚克力面板平滑向上延伸至目标竖屏/横屏尺寸，到位后：
     * OnePlus 13T 静默发送 KEYCODE_WAKEUP(224)（保持实体屏熄灭）并平滑淡入画面；
     * realme Q3 Pro 直接平滑淡入常亮时钟画面（不发送唤醒指令）；
   - 离开 5 秒（collapse_delay_ms=5000）自动淡出视频并向下缩回底边胶囊条；
   - OnePlus 13T 展开/固定期间若手机休眠，绝不保留纯黑画面，自动淡出回清透亚克力面板；
     再次未被遮挡地左键点击该亚克力面板时补发 KEYCODE_WAKEUP(224) 并淡入；
4. 同款亚克力三态循环单开关（每台独立）：
   - 0（默认）：自动收起（普通层级，离开 5 秒缩回胶囊条）
   - 1（仅固定）：固定展开但不置顶（普通层级）
   - 2（固定且置顶）：HWND_TOPMOST 置顶且固定展开
5. 底边锚点微调：Ctrl+Alt+左键拖动、Ctrl+Alt+滚轮等比缩放（锁底边）、Ctrl+Alt+B 代理边框调整。
"""

import ctypes
from ctypes import wintypes
import math
import sys
import threading
import time
from typing import Dict, List, Optional, Set, Tuple

sys.dont_write_bytecode = True

from scrcpy_common import (
    COMPUTER_NAME,
    SingleInstanceMutex,
    enable_per_monitor_dpi_aware,
    get_window_rect_config,
    is_valid_device_rect,
    load_config,
    query_device_awake,
    query_device_ime_shown,
    query_device_locked,
    query_device_physical_size,
    query_device_secure_screen,
    query_physical_display_power_mode,
    read_runtime_state,
    send_device_wakeup,
    setup_logger,
    update_window_rect_config,
)
from scrcpy_uhid import UhidSidecarManager
from scrcpy_overlay import (
    AcrylicBackdropManager,
    AcrylicInputBarManager,
    BorderEditorWindow,
    DWMWA_COLOR_NONE,
    TriStateSwitchManager,
    apply_dwm_border_color,
    apply_dwm_rounded_corners,
    get_window_alpha,
)

logger = setup_logger("guard")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
winmm = ctypes.windll.winmm

# Win32 常量
EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A

GA_ROOT = 2
HWND_TOPMOST = ctypes.c_void_p(-1)
HWND_NOTOPMOST = ctypes.c_void_p(-2)

SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWNOACTIVATE = 4
SW_RESTORE = 9

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040

GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_MINIMIZEBOX = 0x00020000
WS_MINIMIZE = 0x20000000
WS_EX_LAYERED = 0x00080000
LWA_ALPHA = 0x00000002

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", KEYBDINPUT),
        ("pad", ctypes.c_byte * 32),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", INPUT_UNION),
    ]

SW_SHOWMINIMIZED = 2
SW_MINIMIZE = 6
SW_SHOWMINNOACTIVE = 7


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]

WM_HOTKEY = 0x0312
WM_TIMER = 0x0113

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

VK_LBUTTON = 0x01
VK_CONTROL = 0x11
VK_MENU = 0x12

HOTKEY_TOGGLE_BORDER = 1001
TIMER_TICK = 2001
TIMER_RAISE_DELAY_1 = 2002
TIMER_RAISE_DELAY_2 = 2003

SPI_GETWORKAREA = 0x0030
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
DESKTOP_CLASSES = {"WorkerW", "Progman"}


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


WINEVENTPROC = ctypes.WINFUNCTYPE(
    None,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.HWND,
    wintypes.LONG,
    wintypes.LONG,
    wintypes.DWORD,
    wintypes.DWORD,
)
HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
ENUMWINDOWSPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

# 64-bit safe Win32 签名
user32.SetWinEventHook.argtypes = [
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HMODULE,
    WINEVENTPROC,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
]
user32.SetWinEventHook.restype = ctypes.c_void_p
user32.UnhookWinEvent.argtypes = [ctypes.c_void_p]
user32.UnhookWinEvent.restype = wintypes.BOOL
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_uint,
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL
user32.SetLayeredWindowAttributes.argtypes = [
    wintypes.HWND,
    wintypes.COLORREF,
    wintypes.BYTE,
    wintypes.DWORD,
]
user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, ctypes.c_uint, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
user32.KillTimer.restype = wintypes.BOOL
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
user32.GetWindowPlacement.restype = wintypes.BOOL
user32.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
user32.SetWindowPlacement.restype = wintypes.BOOL
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
user32.SetClipboardData.restype = ctypes.c_void_p
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
kernel32.GlobalFree.restype = ctypes.c_void_p
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.GetLastError.restype = ctypes.c_uint32


def _send_key_input(vk: int, scan: int, key_up: bool = False) -> None:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = scan
    inp.u.ki.dwFlags = KEYEVENTF_KEYUP if key_up else 0
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _clipboard_read_unicode() -> Tuple[bool, str]:
    """安全读取当前 Windows 剪贴板文本；返回 (是否存在文本, 文本内容)。"""
    for _ in range(5):
        if user32.OpenClipboard(None):
            try:
                hdata = user32.GetClipboardData(CF_UNICODETEXT)
                if not hdata:
                    return False, ""
                ptr = kernel32.GlobalLock(hdata)
                if not ptr:
                    return False, ""
                try:
                    return True, ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(hdata)
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return False, ""


def _clipboard_write_unicode(text: Optional[str]) -> bool:
    """安全写入 Windows 剪贴板文本；传 None 表示清空剪贴板。"""
    for _ in range(5):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                if text is None:
                    return True
                raw = (text + "\0").encode("utf-16-le")
                hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
                if not hmem:
                    return False
                ptr = kernel32.GlobalLock(hmem)
                if not ptr:
                    kernel32.GlobalFree(hmem)
                    return False
                try:
                    ctypes.memmove(ptr, raw, len(raw))
                finally:
                    kernel32.GlobalUnlock(hmem)
                if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                    kernel32.GlobalFree(hmem)
                    return False
                return True
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return False


def get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    n = user32.GetClassNameW(hwnd, buf, 128)
    return buf.value[:n] if n > 0 else ""


def get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def get_window_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    rc = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rc)):
        return None
    return rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top


def set_window_alpha(hwnd: int, alpha: int) -> None:
    alpha = max(1, min(255, int(alpha)))
    ex_style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    if not (ex_style & WS_EX_LAYERED):
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_LAYERED)
    user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)


def parse_hotkey(spec: str) -> Tuple[int, int, str]:
    tokens = [t.strip().lower() for t in (spec or "ctrl+alt+b").split("+") if t.strip()]
    mods = MOD_NOREPEAT
    vk = ord("B")
    pretty: List[str] = []
    for tok in tokens:
        if tok in ("ctrl", "control"):
            mods |= MOD_CONTROL
            pretty.append("Ctrl")
        elif tok == "alt":
            mods |= MOD_ALT
            pretty.append("Alt")
        elif tok == "shift":
            mods |= MOD_SHIFT
            pretty.append("Shift")
        elif tok in ("win", "super"):
            mods |= MOD_WIN
            pretty.append("Win")
        elif len(tok) == 1 and tok.isalnum():
            vk = ord(tok.upper())
            pretty.append(tok.upper())
        elif tok.startswith("f") and tok[1:].isdigit():
            fnum = int(tok[1:])
            if 1 <= fnum <= 12:
                vk = 0x6F + fnum
                pretty.append(tok.upper())
    return mods, vk, "+".join(pretty) if pretty else "Ctrl+Alt+B"


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    inv = 1.0 - t
    return 1.0 - inv * inv * inv


_SPRING_END = 1.0 - math.exp(-6.0) * math.cos(1.65 * math.pi)


def ease_out_spring(t: float) -> float:
    """物理欠阻尼弹簧曲线：展开时在顶部轻微过冲 (~2.5%) 后柔和回弹停稳。"""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    val = 1.0 - math.exp(-6.0 * t) * math.cos(1.65 * math.pi * t)
    return val / _SPRING_END


def ease_in_out(current: float, target: float, dt: float, duration_sec: float) -> float:
    if duration_sec <= 0.01:
        return target
    diff = target - current
    if abs(diff) < 0.004:
        return target
    step = dt / duration_sec
    factor = 1.0 - (0.04 ** step)
    nxt = current + diff * factor
    if abs(target - nxt) < 0.004:
        return target
    return nxt


def get_top_root_hwnd_at(x: int, y: int) -> Optional[int]:
    """获取屏幕坐标 (x, y) 正下方最顶层可见根窗口，用于严格防遮挡误触校验。"""
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    if not hwnd:
        return None
    root = user32.GetAncestor(hwnd, GA_ROOT)
    return int(root or hwnd)


class ScrcpyDesktopGuard:
    """
    设备状态机：
      collapsed  -> 常态收起为底边亚克力胶囊条（视频窗隐藏）
      expanding  -> 点击后亚克力面板从底边向上平滑延伸（约 520ms）
      expanded   -> 已展开到位（视频窗淡入；若 OnePlus 13T 休眠则自动淡出回同尺寸亚克力）
      collapsing -> 离开满 5 秒：先淡出视频至亚克力，再向下平滑缩回底边胶囊条
    """

    def __init__(self):
        self.cfg = load_config()
        self.title_to_key: Dict[str, str] = {}
        self.device_wakeup_on_click: Dict[str, bool] = {}
        self.device_re_off_after_wake: Dict[str, bool] = {}
        self._reload_config_cache()

        self.stop_event = threading.Event()
        self.state_lock = threading.Lock()
        self.awake_state: Dict[str, Optional[bool]] = {}
        self.keyguard_state: Dict[str, Optional[bool]] = {}
        self.secure_state: Dict[str, Optional[bool]] = {}
        self.lockscreen_swiped: Dict[str, bool] = {}
        self.lock_swipe_progress: Dict[str, float] = {}
        self._lock_drag_anchor: Optional[Tuple[str, int, int, float]] = None
        self.true_aspect_ratios: Dict[str, float] = {}
        self._pending_aspect_snap: Set[str] = set()
        self.wake_grace_until: Dict[str, float] = {}
        self.last_wakeup_send: Dict[str, float] = {}

        # 每台设备独立的胶囊展开状态机 + 基于 perf_counter 的真实时间动画状态
        self.phase: Dict[str, str] = {}          # collapsed / expanding / expanded / collapsing
        self.expand_p: Dict[str, float] = {}     # 0.0(胶囊条) -> 1.0(全展开)
        self.anim_start_ts: Dict[str, float] = {}
        self.anim_start_p: Dict[str, float] = {}
        self.anim_target_p: Dict[str, float] = {}
        self.anim_frames: Dict[str, int] = {}
        self.post_expand_guard_until: Dict[str, float] = {}
        self.post_expand_started_ts: Dict[str, float] = {}
        self.video_alpha_f: Dict[str, float] = {}
        self.hover_f: Dict[str, float] = {}
        self.pin_mode: Dict[str, int] = {}       # 0=默认5s收起, 1=固定不置顶, 2=固定且置顶
        self.leave_since: Dict[str, Optional[float]] = {}
        self.target_rects: Dict[str, Tuple[int, int, int, int]] = {}  # (x, y, w, h)
        self.applied_alpha: Dict[int, int] = {}
        self.applied_rounded: Dict[int, bool] = {}
        self.applied_topmost: Dict[int, bool] = {}
        self.video_visible: Dict[str, bool] = {}

        # 低频缓存（避免 60fps 定时器反复读盘与 EnumWindows 造成卡顿）
        self._runtime_cache: dict = {}
        self._runtime_cache_ts: float = 0.0
        self._last_enum_ts: float = 0.0

        self.backdrops = AcrylicBackdropManager(logger)
        self.switches = TriStateSwitchManager(logger)
        self.input_bars = AcrylicInputBarManager(
            logger,
            on_submit=self._on_input_bar_submit,
            on_cancel=self._on_input_bar_cancel,
        )
        self.editors: Dict[str, BorderEditorWindow] = {}
        self.editor_dirty_rect: Dict[str, Tuple[int, int, int, int]] = {}
        self.stripped_minbox: Set[int] = set()
        self.last_screen_off_check: Dict[str, float] = {}
        self.uhid_mgr = UhidSidecarManager(logger)
        self._uhid_unfocus_since: Dict[str, Optional[float]] = {}
        self._kbd_hook_handle = None
        self._kbd_hook_cb = HOOKPROC(self._low_level_kbd_proc)
        self._high_fps_active: bool = False
        self._tick_timer_id: Optional[int] = None

        # 拖动 / 滚轮 / 点击队列
        self.drag_device_key: Optional[str] = None
        self.drag_start_cursor: Tuple[int, int] = (0, 0)
        self.drag_start_rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
        self.aspect_ratios: Dict[str, float] = {}
        self.pending_clicks: List[Tuple[int, int]] = []
        self.pending_wheels: List[Tuple[int, int, int]] = []
        self.pending_screen_off: List[str] = []
        self.pending_ime_popups: List[Tuple[str, int, int]] = []
        self.pending_ime_hides: List[str] = []
        self._ime_probe_seq: Dict[str, int] = {}
        self._last_mclick: Dict[str, Tuple[float, int, int]] = {}
        self.input_lock = threading.Lock()
        self.debounced_save_due: Dict[str, float] = {}

        # 受管窗口快速查找表
        self.cached_windows: Dict[str, int] = {}
        self.last_config_reload = time.monotonic()
        self.last_tick_ts = time.monotonic()
        self.last_alpha_audit = time.monotonic()
        self.raise_timers: List[int] = []
        self.hotkey_label = "Ctrl+Alt+B"

        self._win_event_cb = WINEVENTPROC(self._on_win_event)
        self._mouse_hook_cb = HOOKPROC(self._on_mouse_ll)
        self._hook_handle = None
        self._mouse_hook_handle = None

    def _reload_config_cache(self) -> None:
        self.cfg = load_config()
        mapping: Dict[str, str] = {}
        wakeups: Dict[str, bool] = {}
        re_offs: Dict[str, bool] = {}
        for dev_key, dev_cfg in self.cfg.get("devices", {}).items():
            title = dev_cfg.get("title")
            if title:
                mapping[title] = dev_key
            wakeups[dev_key] = bool(dev_cfg.get("send_wakeup_on_click", False))
            re_offs[dev_key] = bool(dev_cfg.get("auto_re_off_after_wake", False))
        self.title_to_key = mapping
        self.device_wakeup_on_click = wakeups
        self.device_re_off_after_wake = re_offs

    def _settings(self) -> dict:
        return self.cfg.get("settings", {})

    def _acrylic_cfg(self) -> dict:
        return self._settings().get("acrylic", {})

    def _pill_height(self) -> int:
        return max(10, int(self._settings().get("pill_height_px", 18)))

    def _switch_size(self) -> Tuple[int, int]:
        return max(32, int(self._settings().get("switch_width_px", 44))), max(
            20, int(self._settings().get("switch_height_px", 26))
        )

    def _input_bar_enabled(self) -> bool:
        return bool(self._settings().get("input_bar_enabled", True))

    def _compute_input_bar_rect_at(self, dev_key: str, click_x: int, click_y: int) -> Tuple[int, int, int, int]:
        """根据点击坐标 (click_x, click_y) 计算输入条浮窗位置：优先正上方偏移 42px，靠顶改下方，严格限在工作区内不压任务栏。"""
        vx, _vy, vw, _vh = self._get_target_rect(dev_key)
        cfg_w = max(240, min(460, int(self._settings().get("input_bar_width_px", 360))))
        bw = min(cfg_w, max(240, vw - 16))
        bh = max(34, min(52, int(self._settings().get("input_bar_height_px", 42))))
        offset_y = max(12, int(self._settings().get("input_bar_offset_y_px", 42)))

        wa = wintypes.RECT()
        if not user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0):
            wa = wintypes.RECT(
                0,
                0,
                user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
                user32.GetSystemMetrics(SM_CYVIRTUALSCREEN) - 72,
            )

        # 水平居中于点击坐标，并尽量贴近手机窗口且不超出屏幕工作区
        bx = int(round(click_x - bw / 2.0))
        min_x = max(wa.left + 8, vx)
        max_x = min(wa.right - bw - 8, vx + vw - bw)
        if min_x <= max_x:
            bx = max(min_x, min(max_x, bx))
        else:
            bx = max(wa.left + 8, min(wa.right - bw - 8, bx))

        # 垂直优先放点击处正上方偏移 offset_y，若靠顶则改到点击处下方
        by = click_y - offset_y - bh
        if by < wa.top + 8:
            by = click_y + 18
        if by + bh > wa.bottom - 8:
            by = max(wa.top + 8, wa.bottom - bh - 8)
        return (bx, by, bw, bh)

    def _show_input_bar_at(self, dev_key: str, click_x: int, click_y: int, source: str = "ime") -> None:
        if not self._input_bar_enabled():
            return
        if self.phase.get(dev_key) != "expanded":
            return
        bar = self.input_bars.get_or_create(dev_key)
        rect = self._compute_input_bar_rect_at(dev_key, click_x, click_y)
        topmost = self.pin_mode.get(dev_key, 0) == 2
        font_px = max(16, min(26, int(self._settings().get("input_bar_font_px", 20))))
        self.leave_since[dev_key] = None
        bar.show_at(rect, topmost=topmost, focus=True, font_px=font_px)
        logger.info("弹出高对比度中文输入条 [%s] (%s): rect=%s", dev_key, source, rect)

    def _probe_ime_and_popup_async(self, dev_key: str, click_x: int, click_y: int) -> None:
        """后台异步短时探测手机 mInputShown 状态（绝不阻塞 UI 线程）。"""
        if not self._input_bar_enabled():
            return
        with self.input_lock:
            seq = self._ime_probe_seq.get(dev_key, 0) + 1
            self._ime_probe_seq[dev_key] = seq

        def _worker() -> None:
            serial = read_runtime_state().get(dev_key, {}).get("serial")
            if not serial:
                return
            for delay in (0.20, 0.30):
                time.sleep(delay)
                if self.stop_event.is_set() or self.phase.get(dev_key) != "expanded":
                    return
                with self.input_lock:
                    if self._ime_probe_seq.get(dev_key) != seq:
                        return
                shown = query_device_ime_shown(serial, timeout=2.0)
                if shown is True:
                    with self.input_lock:
                        if self._ime_probe_seq.get(dev_key) == seq:
                            self.pending_ime_popups.append((dev_key, click_x, click_y))
                    return
            # 两次探测均未处于输入态，若输入条正显示则自动隐藏
            with self.input_lock:
                if self._ime_probe_seq.get(dev_key) == seq:
                    self.pending_ime_hides.append(dev_key)

        threading.Thread(target=_worker, daemon=True).start()

    def _process_ime_popups(self) -> None:
        with self.input_lock:
            popups = list(self.pending_ime_popups)
            self.pending_ime_popups.clear()
            hides = list(self.pending_ime_hides)
            self.pending_ime_hides.clear()
        for dev_key in hides:
            bar = self.input_bars.get(dev_key)
            if bar and bar.visible and not bar.is_focused():
                bar.hide()
        for dev_key, cx, cy in popups:
            self._show_input_bar_at(dev_key, cx, cy, source="ime_auto")

    def _get_target_rect(self, dev_key: str) -> Tuple[int, int, int, int]:
        if dev_key in self.target_rects:
            return self.target_rects[dev_key]
        rc = get_window_rect_config(self.cfg, dev_key)
        rect = (int(rc["x"]), int(rc["y"]), int(rc["w"]), int(rc["h"]))
        if rect[2] < 180 or rect[3] < 180:
            drc = self.cfg.get("devices", {}).get(dev_key, {}).get("default_rect", {})
            rect = (int(drc.get("x", 100)), int(drc.get("y", 100)), int(drc.get("w", 500)), int(drc.get("h", 900)))
        self.target_rects[dev_key] = rect
        self.aspect_ratios[dev_key] = rect[2] / max(1, rect[3])
        return rect

    def _get_pill_rect(self, dev_key: str) -> Tuple[int, int, int, int]:
        x, y, w, h = self._get_target_rect(dev_key)
        ph = self._pill_height()
        return (x, y + h - ph, w, ph)

    def _get_switch_rect(self, dev_key: str) -> Tuple[int, int, int, int]:
        x, y, w, h = self._get_target_rect(dev_key)
        sw, sh = self._switch_size()
        # 放置在投屏窗口右上角外侧上方，不遮挡手机画面；若靠屏幕顶边则放到右侧外边
        sy = y - sh - 6
        sx = x + w - sw
        if sy < 4:
            sy = y + 8
            sx = x + w + 6
        return (sx, sy, sw, sh)

    def _get_interp_rect(self, dev_key: str, progress: float) -> Tuple[int, int, int, int]:
        x, y, w, h = self._get_target_rect(dev_key)
        ph = self._pill_height()
        cur_h = max(ph, int(round(ph + (h - ph) * max(0.0, min(1.0, progress)))))
        cur_y = y + h - cur_h  # 严格锁定底边向上延伸/向下收起
        return (x, cur_y, w, cur_h)

    def _get_runtime_cached(self) -> dict:
        now = time.monotonic()
        if now - self._runtime_cache_ts > 0.6:
            self._runtime_cache = read_runtime_state()
            self._runtime_cache_ts = now
        return self._runtime_cache

    def find_managed_windows(self) -> Dict[str, int]:
        """严格设备强隔离：按精确窗口标题 + runtime_state PID 绑定，包含当前隐藏中的受管 scrcpy 窗口。"""
        runtime = self._get_runtime_cached()
        pid_by_key = {k: int(v.get("pid", 0)) for k, v in runtime.items() if isinstance(v, dict)}
        title_candidates: Dict[str, List[Tuple[int, int]]] = {}

        def _enum_cb(hwnd, _lparam):
            title = get_window_title(hwnd)
            dev_key = self.title_to_key.get(title)
            if not dev_key:
                return True
            if get_window_class(hwnd) != "SDL_app":
                return True
            title_candidates.setdefault(dev_key, []).append((hwnd, get_window_pid(hwnd)))
            return True

        cb = ENUMWINDOWSPROC(_enum_cb)
        user32.EnumWindows(cb, 0)

        found: Dict[str, int] = {}
        for dev_key, cands in title_candidates.items():
            expected_pid = pid_by_key.get(dev_key, 0)
            chosen = None
            if expected_pid > 0:
                chosen = next((h for h, p in cands if p == expected_pid), None)
            if chosen is None and len(cands) == 1:
                chosen = cands[0][0]
            if chosen:
                found[dev_key] = chosen
        return found

    def _hit_managed_part(self, x: int, y: int) -> Tuple[Optional[str], Optional[str]]:
        """
        严格顶层遮挡校验：只有鼠标坐标 (x, y) 正下方最顶层可见根窗口
        确系本套件受管的胶囊条、三态开关或对应投屏窗口时，才返回 (device_key, part)。
        被任何浏览器/文档/微信等遮挡时一律返回 (None, None)。
        """
        top_hwnd = get_top_root_hwnd_at(x, y)
        if not top_hwnd:
            return None, None
        for dev_key in self.cached_windows.keys():
            bar = self.input_bars.get(dev_key)
            if bar and bar.visible and (bar.hwnd == top_hwnd or (bar.edit_hwnd and bar.edit_hwnd == top_hwnd)):
                return dev_key, "input_bar"
            sw = self.switches.get(dev_key)
            if sw and sw.visible and sw.hwnd == top_hwnd:
                return dev_key, "switch"
            bd = self.backdrops.get(dev_key)
            if bd and bd.visible and bd.hwnd == top_hwnd:
                return dev_key, "pill" if self.phase.get(dev_key, "collapsed") == "collapsed" else "panel"
            vid = self.cached_windows.get(dev_key)
            if vid and self.video_visible.get(dev_key, False) and vid == top_hwnd:
                return dev_key, "video"
        return None, None

    def _get_device_aspect_ratio(self, dev_key: str) -> float:
        """优先返回通过 adb wm size 获取的设备真实宽高比，禁止被变形尺寸覆盖。"""
        with self.state_lock:
            true_r = self.true_aspect_ratios.get(dev_key)
        if true_r and true_r > 0.05:
            return true_r
        r = self.aspect_ratios.get(dev_key)
        if r and r > 0.05:
            return r
        rect = self._get_target_rect(dev_key)
        return rect[2] / max(1, rect[3])

    def _snap_rect_to_aspect(self, dev_key: str, x: int, y: int, w: int, h: int) -> Tuple[int, int, int, int]:
        """按设备真实宽高比修正窗口整数尺寸（锁定底边，消除 1~4px 比例误差引起的黑边）。"""
        ratio = self._get_device_aspect_ratio(dev_key)
        if ratio <= 0.05:
            return (x, y, w, h)
        # 比较固定高算宽 vs 固定宽算高，选择误差更小的组合
        w_by_h = max(180, int(round(h * ratio)))
        h_by_w = max(180, int(round(w / ratio)))
        err1 = abs((w_by_h / max(1, h)) - ratio)
        err2 = abs((w / max(1, h_by_w)) - ratio)
        if err1 <= err2:
            nw, nh = w_by_h, h
        else:
            nw, nh = w, h_by_w
        if nw == w and nh == h:
            return (x, y, w, h)
        bottom = y + h
        center_x = x + w / 2.0
        nx = int(round(center_x - nw / 2.0))
        ny = bottom - nh
        return (nx, ny, nw, nh)

    def _is_instant_acrylic_shield(self, dev_key: str) -> bool:
        """
        判断是否需要 0ms 瞬切清透亚克力屏（跳过 520ms 慢淡出，彻底消灭密码盘/黑屏闪烁）：
        1. 锁屏壁纸界面检测到用户鼠标上滑或按键呼出密码盘（lockscreen_swiped=True 且尚未解锁）；
        2. 检测到任意可见 FLAG_SECURE 窗口。
        """
        if not self.device_wakeup_on_click.get(dev_key, False):
            return False
        with self.state_lock:
            is_secure = self.secure_state.get(dev_key) is True
            is_kg = self.keyguard_state.get(dev_key) is True
            swiped = self.lockscreen_swiped.get(dev_key, False)
        return is_secure or (is_kg and swiped)

    def _is_device_sleeping(self, dev_key: str) -> bool:
        """
        判断是否应保持 scrcpy alpha=1 + 顶层 click_through 清透亚克力覆盖：
        - 休眠 (Asleep) -> 覆盖透明亚克力
        - 锁屏壁纸尚未上滑 -> 返回 False，正常显示锁屏画面供直观上滑
        - 锁屏上滑呼出密码盘 / 可见 FLAG_SECURE 窗口 -> 0ms 瞬切覆盖透明亚克力
        """
        if not self.device_wakeup_on_click.get(dev_key, False):
            return False
        if self._is_instant_acrylic_shield(dev_key):
            return True
        with self.state_lock:
            grace_until = self.wake_grace_until.get(dev_key, 0.0)
            is_awake = self.awake_state.get(dev_key, True)
        if time.monotonic() < grace_until:
            return False
        return is_awake is False

    def _trigger_adb_wakeup(self, dev_key: str) -> None:
        if not self.device_wakeup_on_click.get(dev_key, False):
            return
        with self.state_lock:
            already_awake = self.awake_state.get(dev_key) is True
        if already_awake:
            # 场景 (b)：手机原本已亮屏，点击胶囊条直接接管时，跳过重复 KEYCODE_WAKEUP，
            # 但必须检查物理主屏 powerMode，若仍亮屏则自动补发仅熄屏 (LAlt+O)
            if self.device_re_off_after_wake.get(dev_key, False):
                self._schedule_physical_screen_off_check(dev_key, initial_delay=0.25)
            return
        grace = float(self._settings().get("click_wake_grace_sec", 4.0))
        with self.state_lock:
            self.wake_grace_until[dev_key] = time.monotonic() + grace
        now = time.monotonic()
        if now - self.last_wakeup_send.get(dev_key, 0.0) > 1.2:
            self.last_wakeup_send[dev_key] = now
            threading.Thread(target=self._send_wakeup_async, args=(dev_key,), daemon=True).start()

    def _schedule_physical_screen_off_check(self, dev_key: str, initial_delay: float = 0.25) -> None:
        now = time.monotonic()
        if now - self.last_screen_off_check.get(dev_key, 0.0) < 0.8:
            return
        self.last_screen_off_check[dev_key] = now
        threading.Thread(
            target=self._ensure_physical_screen_off_async,
            args=(dev_key, initial_delay),
            daemon=True,
        ).start()

    def _ensure_physical_screen_off_async(self, dev_key: str, initial_delay: float = 0.25) -> None:
        """
        基于 dumpsys SurfaceFlinger 精准查询物理主屏 powerMode（排除 scrcpy 虚拟屏）：
        只要手机已 Awake 且物理主屏 powerMode != Off，就排队用 SendInput(LAlt+O) 补关物理屏，
        并在 450ms 后复核一次（最多 2 次），彻底解决熄屏唤醒与亮屏接管均未熄屏问题。
        """
        if not self.device_re_off_after_wake.get(dev_key, False):
            return
        serial = read_runtime_state().get(dev_key, {}).get("serial")
        if not serial:
            return
        if initial_delay > 0:
            time.sleep(initial_delay)
        for attempt in range(2):
            if self.stop_event.is_set() or self.phase.get(dev_key) != "expanded":
                return
            awake = query_device_awake(serial, timeout=2.0)
            if awake is False:
                return
            pm = query_physical_display_power_mode(serial, timeout=2.5)
            if pm and pm.lower() == "off":
                logger.info("校验物理主屏 [%s] powerMode=%s (无需补发)", dev_key, pm)
                return
            logger.info(
                "检测到 [%s] 物理主屏 powerMode=%s，排队补发仅熄屏 (attempt=%d)",
                dev_key,
                pm,
                attempt + 1,
            )
            with self.input_lock:
                if dev_key not in self.pending_screen_off:
                    self.pending_screen_off.append(dev_key)
            time.sleep(0.55)
        pm_final = query_physical_display_power_mode(serial, timeout=2.5)
        logger.info("补关物理主屏复核 [%s]: powerMode=%s", dev_key, pm_final)

    def _low_level_kbd_proc(self, ncode: int, wparam: int, lparam: int):
        """
        WH_KEYBOARD_LL 低级键盘钩子：
        仅在目标 scrcpy 窗口处于展开态且为前台焦点、且 UHID 侧车已挂载时，
        将按键转为 UHID_INPUT 发送；始终放行注入按键与系统/全局热键。
        """
        if ncode >= 0 and wparam in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
            try:
                kb = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                flags = int(kb.flags)
                # 放行 SendInput 注入的按键（如 LAlt+O 仅熄屏指令）
                if not (flags & LLKHF_INJECTED):
                    fg_hwnd = user32.GetForegroundWindow()
                    target_dev: Optional[str] = None
                    if fg_hwnd:
                        for dk, hwnd in self.cached_windows.items():
                            if hwnd == fg_hwnd and self.phase.get(dk) == "expanded" and not self.editors.get(dk):
                                if self.uhid_mgr.is_mounted(dk):
                                    target_dev = dk
                                break
                    if target_dev is not None:
                        vk = int(kb.vkCode)
                        scan = int(kb.scanCode)
                        is_ext = bool(flags & LLKHF_EXTENDED)
                        is_up = wparam in (WM_KEYUP, WM_SYSKEYUP)

                        # 始终放行 Win 键（系统快捷键）
                        if vk in (0x5B, 0x5C):
                            return user32.CallNextHookEx(self._kbd_hook_handle, ncode, wparam, lparam)

                        ctrl_down = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
                        alt_down = bool(user32.GetAsyncKeyState(0x12) & 0x8000)

                        # 放行系统窗口切换、边框编辑热键与 scrcpy 原生 Alt+O 熄屏
                        if alt_down and vk in (0x09, 0x73, 0x1B, 0x4F):  # Alt+Tab / Alt+F4 / Alt+Esc / Alt+O
                            return user32.CallNextHookEx(self._kbd_hook_handle, ncode, wparam, lparam)
                        if ctrl_down and alt_down and vk in (0x42, 0x2E):  # Ctrl+Alt+B / Ctrl+Alt+Del
                            return user32.CallNextHookEx(self._kbd_hook_handle, ncode, wparam, lparam)

                        # 锁屏壁纸界面按下任意普通键/空格/回车呼出密码盘时，0ms 预判瞬切透明亚克力防闪现
                        if not is_up:
                            with self.state_lock:
                                if self.keyguard_state.get(target_dev) is True and not self.lockscreen_swiped.get(target_dev, False):
                                    self.lockscreen_swiped[target_dev] = True
                                    logger.info("检测到锁屏按键呼出密码盘 [%s]，0ms 瞬切清透亚克力遮罩", target_dev)

                        # 键盘活跃输入时重置 5 秒自动收起倒计时，防止鼠标移出窗口时打断打字/输密码
                        self.leave_since[target_dev] = None

                        # 修饰键（Ctrl/Shift/Alt）同步给 UHID 同时放行给 Windows，保证全局热键与组合拖动正常
                        if vk in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
                            self.uhid_mgr.send_key(target_dev, vk, scan, is_ext, is_up)
                            return user32.CallNextHookEx(self._kbd_hook_handle, ncode, wparam, lparam)

                        # 普通按键拦截并转为 UHID_INPUT 发送
                        if self.uhid_mgr.send_key(target_dev, vk, scan, is_ext, is_up):
                            return 1
            except Exception:
                pass
        return user32.CallNextHookEx(self._kbd_hook_handle, ncode, wparam, lparam)

    def _sync_uhid_hotplug(self, windows: Dict[str, int], now: float) -> None:
        """
        根据胶囊状态机与前台焦点动态热插拔 UHID 虚拟键盘：
        - expanded + 前台获焦 -> 挂载 UHID
        - collapsed / collapsing -> 立即热拔出 UHID
        - expanded + 失焦满 0.7s -> 防抖后热拔出 UHID
        """
        fg_hwnd = user32.GetForegroundWindow()
        rt_state = read_runtime_state() if (now - self._runtime_cache_ts > 0.8) else self._runtime_cache
        if rt_state is not self._runtime_cache:
            self._runtime_cache = rt_state
            self._runtime_cache_ts = now

        for dev_key, hwnd in windows.items():
            ph = self.phase.get(dev_key, "collapsed")
            in_editor = bool(self.editors.get(dev_key))
            if ph == "expanded" and (not in_editor) and fg_hwnd == hwnd:
                self._uhid_unfocus_since[dev_key] = None
                serial = rt_state.get(dev_key, {}).get("serial")
                if serial:
                    self.uhid_mgr.ensure_mounted_async(dev_key, serial)
            elif ph in ("collapsed", "collapsing") or in_editor:
                self._uhid_unfocus_since[dev_key] = None
                self.uhid_mgr.ensure_unmounted_async(dev_key)
            else:
                # 展开但失焦：防抖 0.7s 后热拔出
                since = self._uhid_unfocus_since.get(dev_key)
                if since is None:
                    self._uhid_unfocus_since[dev_key] = now
                elif (now - since) >= 0.7:
                    self.uhid_mgr.ensure_unmounted_async(dev_key)

    def _send_wakeup_async(self, dev_key: str) -> None:
        serial = read_runtime_state().get(dev_key, {}).get("serial")
        if not serial:
            return
        ok = send_device_wakeup(serial, timeout=3.0)
        logger.info("向 [%s](%s) 发送 KEYCODE_WAKEUP(224): ok=%s", dev_key, serial, ok)
        if not ok or not self.device_re_off_after_wake.get(dev_key, False):
            return
        # 等待手机真正进入 Awake 后，进入物理主屏 powerMode 校验与补关闭环
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and not self.stop_event.is_set():
            awake = query_device_awake(serial, timeout=2.0)
            if awake is True:
                with self.state_lock:
                    self.awake_state[dev_key] = True
                # 留足 350ms 给 ColorOS 完成亮屏上电，再检查物理主屏并补发 LAlt+O
                self._ensure_physical_screen_off_async(dev_key, initial_delay=0.35)
                return
            time.sleep(0.15)

    def _send_alt_chord_to_window(
        self, hwnd: int, vk: int, scan: int, restore_prev_fg: bool = True
    ) -> bool:
        """向目标 scrcpy 窗口安全发送 LAlt+<key>（使用 SendInput 硬件扫描码，确保无卡键）。"""
        prev_fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(prev_fg, None) if prev_fg else 0
        op_tid = user32.GetWindowThreadProcessId(hwnd, None)
        attached_fg = False
        attached_op = False
        sent = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if op_tid and op_tid != cur_tid and op_tid != fg_tid:
                attached_op = bool(user32.AttachThreadInput(cur_tid, op_tid, True))
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.06)
            if user32.GetForegroundWindow() == hwnd:
                _send_key_input(0xA4, 0x38, False)  # LAlt down
                time.sleep(0.02)
                _send_key_input(vk, scan, False)
                time.sleep(0.035)
                _send_key_input(vk, scan, True)
                time.sleep(0.02)
                _send_key_input(0xA4, 0x38, True)   # LAlt up
                sent = True
        finally:
            # 兜底确保修饰键与目标键彻底抬起，绝不卡键
            _send_key_input(vk, scan, True)
            _send_key_input(0xA4, 0x38, True)
            if restore_prev_fg and prev_fg and prev_fg != hwnd:
                prev_cls = get_window_class(prev_fg)
                if prev_cls not in DESKTOP_CLASSES:
                    user32.SetForegroundWindow(prev_fg)
            if attached_op:
                user32.AttachThreadInput(cur_tid, op_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return sent

    def _process_screen_off_queue(self) -> None:
        """向启用 auto_re_off_after_wake 的 scrcpy 窗口安全补发 SendInput(LAlt+O)（仅关物理屏）。"""
        with self.input_lock:
            items = list(self.pending_screen_off)
            self.pending_screen_off.clear()
        for dev_key in items:
            if self.phase.get(dev_key) != "expanded":
                continue
            hwnd = self.cached_windows.get(dev_key)
            if not hwnd or not user32.IsWindowVisible(hwnd):
                continue
            ok = self._send_alt_chord_to_window(hwnd, 0x4F, 0x18, restore_prev_fg=True)
            if ok:
                logger.info("已向 [%s] 补发仅熄屏指令 (SendInput LAlt+O)", dev_key)
            else:
                logger.warning("向 [%s] 补发仅熄屏指令时未能获取短暂焦点", dev_key)

    def _on_input_bar_submit(self, dev_key: str, text: str) -> None:
        """
        免快捷键中文输入条提交回调：
        1. 无损备份 Windows 原剪贴板文本；
        2. 写入待发 UTF-8 中文文本；
        3. 聚焦目标 scrcpy 窗口并通过 SendInput 发送 LAlt+V (MOD+v，不开启全局剪贴板自动同步)；
        4. 延迟 clipboard_restore_delay_ms 后异步原样还原 Windows 原剪贴板。
        """
        hwnd = self.cached_windows.get(dev_key)
        if not hwnd or not user32.IsWindowVisible(hwnd):
            return
        self.leave_since[dev_key] = None
        had_orig, orig_text = _clipboard_read_unicode()
        if not _clipboard_write_unicode(text):
            logger.warning("亚克力输入条 [%s] 写入临时剪贴板失败", dev_key)
            return
        ok = self._send_alt_chord_to_window(hwnd, 0x56, 0x2F, restore_prev_fg=False)
        logger.info(
            "亚克力输入条 [%s] 发送文本 (len=%d, LAlt+V ok=%s, 原剪贴板有文本=%s)",
            dev_key,
            len(text),
            ok,
            had_orig,
        )
        delay_ms = max(150, int(self._settings().get("clipboard_restore_delay_ms", 400)))

        def _restore_later() -> None:
            time.sleep(delay_ms / 1000.0)
            # 仅当剪贴板仍是我们刚写入的待发文本时才还原，避免覆盖用户在极短时间内手动复制的新内容
            cur_has, cur_txt = _clipboard_read_unicode()
            if cur_has and cur_txt == text:
                _clipboard_write_unicode(orig_text if had_orig else None)
                logger.info("亚克力输入条 [%s] 已无损还原 Windows 原剪贴板", dev_key)

        threading.Thread(target=_restore_later, daemon=True).start()

    def _on_input_bar_cancel(self, dev_key: str) -> None:
        hwnd = self.cached_windows.get(dev_key)
        if hwnd and user32.IsWindowVisible(hwnd):
            user32.SetForegroundWindow(hwnd)

    def _strip_minimize_box(self, hwnd: int) -> None:
        """移除受管 SDL_app 窗口的 WS_MINIMIZEBOX 样式位，根治显露桌面/系统事件将其自动最小化缩成任务栏图标。"""
        if hwnd in self.stripped_minbox:
            return
        style = user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
        if style & WS_MINIMIZEBOX:
            user32.SetWindowLongPtrW(hwnd, GWL_STYLE, style & ~WS_MINIMIZEBOX)
            user32.SetWindowPos(
                hwnd,
                None,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
        self.stripped_minbox.add(hwnd)

    def _apply_frame(self, hwnd: int, force: bool = False) -> None:
        self._strip_minimize_box(hwnd)
        rounded = bool(self._acrylic_cfg().get("rounded_corners", True))
        if force or self.applied_rounded.get(hwnd) != rounded:
            apply_dwm_rounded_corners(hwnd, rounded)
            apply_dwm_border_color(hwnd, DWMWA_COLOR_NONE)
            self.applied_rounded[hwnd] = rounded

    def _set_video_topmost(self, hwnd: int, topmost: bool, force: bool = False) -> None:
        if force or self.applied_topmost.get(hwnd) != topmost:
            flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
            user32.SetWindowPos(hwnd, HWND_TOPMOST if topmost else HWND_NOTOPMOST, 0, 0, 0, 0, flags)
            self.applied_topmost[hwnd] = topmost

    def _on_mouse_ll(self, n_code: int, wparam: int, lparam: int) -> int:
        if n_code >= 0:
            if wparam == WM_MOUSEMOVE:
                anchor = self._lock_drag_anchor
                if anchor is not None:
                    info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    dk, _, ay, _ = anchor
                    # 从开始上滑超过 16px 起触发 0.5s 平滑渐变到全透明，保留上滑动画
                    if ay - int(info.pt.y) >= 16:
                        self._lock_drag_anchor = None
                        with self.state_lock:
                            if not self.lockscreen_swiped.get(dk, False):
                                self.lockscreen_swiped[dk] = True
                                logger.info("检测到锁屏开始上滑 [%s]，启动 0.5s 平滑渐隐至清透亚克力", dk)
            elif wparam == WM_LBUTTONUP:
                self._lock_drag_anchor = None
            elif wparam == WM_LBUTTONDOWN:
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                px, py = int(info.pt.x), int(info.pt.y)
                dev_key, part = self._hit_managed_part(px, py)
                if dev_key and part:
                    if part == "video" and self.phase.get(dev_key) == "expanded":
                        with self.state_lock:
                            if self.keyguard_state.get(dev_key) is True and not self.lockscreen_swiped.get(dev_key, False):
                                _, _, _, rh = self._get_target_rect(dev_key)
                                # 上滑约 3/4 行程（窗口高度约 16%，约 210px）时完全变透明
                                full_px = max(120.0, min(220.0, rh * 0.16))
                                self._lock_drag_anchor = (dev_key, px, py, full_px)
                                self.lock_swipe_progress[dev_key] = 0.0
                    with self.input_lock:
                        self.pending_clicks.append((px, py))
                    # 吞掉开关与收起胶囊条的左键，避免误传给桌面或底图
                    if part in ("switch", "pill"):
                        return 1
            elif wparam == WM_MBUTTONDOWN and self._input_bar_enabled():
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                px, py = int(info.pt.x), int(info.pt.y)
                dev_key, part = self._hit_managed_part(px, py)
                if dev_key and part == "video" and self.phase.get(dev_key) == "expanded":
                    now_m = time.monotonic()
                    prev = self._last_mclick.get(dev_key)
                    if prev and (now_m - prev[0]) <= 0.38 and abs(px - prev[1]) <= 20 and abs(py - prev[2]) <= 20:
                        self._last_mclick.pop(dev_key, None)
                        with self.input_lock:
                            self.pending_ime_popups.append((dev_key, px, py))
                        return 1
                    self._last_mclick[dev_key] = (now_m, px, py)
                    # 单击中键放行给 scrcpy（保留原生返回手机桌面 HOME 功能）
            elif wparam == WM_MOUSEWHEEL:
                ctrl_down = bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
                alt_down = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
                if ctrl_down and alt_down:
                    info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    px, py = int(info.pt.x), int(info.pt.y)
                    dev_key, _ = self._hit_managed_part(px, py)
                    if dev_key:
                        delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                        with self.input_lock:
                            self.pending_wheels.append((px, py, int(delta)))
                        return 1
        return user32.CallNextHookEx(self._mouse_hook_handle, n_code, wparam, lparam)

    def _on_win_event(
        self, _hook, event, hwnd, _id_obj, _id_child, _event_thread, _event_time
    ) -> None:
        if event != EVENT_SYSTEM_FOREGROUND or not hwnd:
            return
        if get_window_class(hwnd) in DESKTOP_CLASSES:
            self.raise_managed_windows()
            t1 = user32.SetTimer(None, TIMER_RAISE_DELAY_1, 90, None)
            t2 = user32.SetTimer(None, TIMER_RAISE_DELAY_2, 240, None)
            self.raise_timers = [t for t in (t1, t2) if t]

    def _get_min_state(self, hwnd: int) -> Tuple[bool, bool, int]:
        """全面读取窗口最小化与放置状态: (IsIconic, WS_MINIMIZE, showCmd)。"""
        ico = bool(user32.IsIconic(hwnd))
        ws_min = bool((user32.GetWindowLongPtrW(hwnd, GWL_STYLE) & 0xFFFFFFFF) & WS_MINIMIZE)
        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        show_cmd = 1
        if user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            show_cmd = int(wp.showCmd)
        return ico, ws_min, show_cmd

    def _ensure_video_shown_at_target(
        self, dev_key: str, hwnd: int, topmost: bool, reason: str = "expand"
    ) -> None:
        """
        三层防最小化核心复位：
        同时检查 IsIconic、WS_MINIMIZE 与 WINDOWPLACEMENT.showCmd；
        发现任何最小化/隐藏放置标记时，先原子 SetWindowPlacement 复位为 SW_SHOWNOACTIVATE，
        再 ShowWindow + SetWindowPos 对齐目标坐标、尺寸与 Z 序。
        """
        rect = self._get_target_rect(dev_key)
        x, y, w, h = rect
        ico, ws_min, show_cmd = self._get_min_state(hwnd)
        abnormal = ico or ws_min or show_cmd in (0, SW_SHOWMINIMIZED, SW_MINIMIZE, SW_SHOWMINNOACTIVE)
        if abnormal:
            wp = WINDOWPLACEMENT()
            wp.length = ctypes.sizeof(WINDOWPLACEMENT)
            wp.flags = 0
            wp.showCmd = SW_SHOWNORMAL
            wp.rcNormalPosition = wintypes.RECT(x, y, x + w, y + h)
            user32.SetWindowPlacement(hwnd, ctypes.byref(wp))
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            logger.info(
                "强制复位 [%s] (%s): ico=%s WS_MIN=%s showCmd=%d -> SW_SHOWNORMAL",
                dev_key,
                reason,
                ico,
                ws_min,
                show_cmd,
            )
        # 先置顶显示再按需退回普通层级，确保在“显露桌面”模式下展开后也稳稳浮在桌面图标之上
        user32.SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            x,
            y,
            w,
            h,
            SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
        if not topmost:
            user32.SetWindowPos(
                hwnd,
                HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        self.video_visible[dev_key] = True

    def raise_managed_windows(self) -> None:
        """响应显露桌面：仅提回当前可见的胶囊条、已展开窗口与三态开关，严禁误触后台隐藏的视频窗。"""
        for dev_key, hwnd in self.cached_windows.items():
            topmost = self.pin_mode.get(dev_key, 0) == 2
            ph = self.phase.get(dev_key, "collapsed")
            flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
            try:
                if ph == "collapsed":
                    bd = self.backdrops.get(dev_key)
                    if bd and bd.visible:
                        bd.raise_above_desktop(topmost=topmost)
                elif ph in ("expanding", "collapsing"):
                    bd = self.backdrops.get(dev_key)
                    if bd and bd.visible:
                        bd.raise_above_desktop(topmost=topmost)
                else:
                    # 仅在已展开态恢复并提回视频窗
                    if user32.IsIconic(hwnd):
                        user32.ShowWindow(hwnd, SW_RESTORE)
                    if user32.IsWindowVisible(hwnd):
                        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
                        if not topmost:
                            user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags)
                    bd = self.backdrops.get(dev_key)
                    if bd and bd.visible:
                        rect = self._get_interp_rect(dev_key, self.expand_p.get(dev_key, 1.0))
                        bd.sync(
                            hwnd if user32.IsWindowVisible(hwnd) else None,
                            rect,
                            visibility=1.0,
                            hovered=False,
                            acrylic_cfg=self._acrylic_cfg(),
                            force_zorder=True,
                            hover_amount=self.hover_f.get(dev_key, 0.0),
                            topmost=topmost,
                        )
                    sw = self.switches.get(dev_key)
                    if sw and sw.visible:
                        sw.raise_above_desktop(topmost=topmost)
                    bar = self.input_bars.get(dev_key)
                    if bar and bar.visible:
                        bar.raise_above_desktop(topmost=topmost)
                    ed = self.editors.get(dev_key)
                    if ed and ed.hwnd:
                        user32.SetWindowPos(ed.hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
                        if not topmost:
                            user32.SetWindowPos(ed.hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags)
            except Exception as exc:
                logger.warning("显露桌面提层异常 [%s]: %s", dev_key, exc)

    def _begin_expand(self, dev_key: str) -> None:
        self.phase[dev_key] = "expanding"
        self.leave_since[dev_key] = None
        self.anim_start_ts[dev_key] = time.perf_counter()
        self.anim_start_p[dev_key] = self.expand_p.get(dev_key, 0.0)
        self.anim_target_p[dev_key] = 1.0
        self.anim_frames[dev_key] = 0
        logger.info("展开设备 [%s] (pin_mode=%d)", dev_key, self.pin_mode.get(dev_key, 0))

    def _begin_collapse(self, dev_key: str) -> None:
        self.phase[dev_key] = "collapsing"
        self.leave_since[dev_key] = None
        self.anim_start_ts[dev_key] = time.perf_counter()
        self.anim_start_p[dev_key] = self.expand_p.get(dev_key, 1.0)
        self.anim_target_p[dev_key] = 0.0
        self.anim_frames[dev_key] = 0
        self._lock_drag_anchor = None
        with self.state_lock:
            self.lockscreen_swiped[dev_key] = False
            self.lock_swipe_progress[dev_key] = 0.0
        logger.info("收起设备 [%s] 至底边胶囊条", dev_key)

    def _cycle_pin_mode(self, dev_key: str) -> None:
        cur = self.pin_mode.get(dev_key, 0)
        nxt = (cur + 1) % 3
        self.pin_mode[dev_key] = nxt
        self.leave_since[dev_key] = None
        hwnd = self.cached_windows.get(dev_key)
        topmost = nxt == 2
        if hwnd:
            self._set_video_topmost(hwnd, topmost, force=True)
        sw = self.switches.get(dev_key)
        if sw and sw.visible:
            sw.sync(
                self._get_switch_rect(dev_key),
                pin_mode=nxt,
                hovered=True,
                acrylic_cfg=self._acrylic_cfg(),
                topmost=topmost,
                force_zorder=True,
            )
        bar = self.input_bars.get(dev_key)
        if bar and bar.visible:
            bar.raise_above_desktop(topmost=topmost)
        bd = self.backdrops.get(dev_key)
        if bd and bd.visible:
            bd.sync(
                hwnd if self.video_visible.get(dev_key, False) else None,
                self._get_interp_rect(dev_key, self.expand_p.get(dev_key, 1.0)),
                visibility=1.0,
                hovered=False,
                acrylic_cfg=self._acrylic_cfg(),
                force_zorder=True,
                hover_amount=self.hover_f.get(dev_key, 0.0),
                topmost=topmost,
            )
        labels = {0: "自动收起(5s)", 1: "仅固定不置顶", 2: "固定且置顶"}
        logger.info("三态开关切换 [%s] -> %d (%s)", dev_key, nxt, labels[nxt])

    def _process_clicks(self) -> None:
        with self.input_lock:
            clicks = list(self.pending_clicks)
            self.pending_clicks.clear()
        for px, py in clicks:
            dev_key, part = self._hit_managed_part(px, py)
            if not dev_key or not part:
                continue
            # Ctrl+Alt+左键是拖动操作，不触发切换/展开
            if (user32.GetAsyncKeyState(VK_CONTROL) & 0x8000) and (user32.GetAsyncKeyState(VK_MENU) & 0x8000):
                continue
            if part == "input_bar":
                self.leave_since[dev_key] = None
                continue
            if part == "switch":
                self._cycle_pin_mode(dev_key)
                continue
            ph = self.phase.get(dev_key, "collapsed")
            if part == "pill" or ph in ("collapsed", "collapsing"):
                self._begin_expand(dev_key)
                continue
            # 已展开态点击：若一加 13T 当前处于休眠亚克力态，补发 KEYCODE_WAKEUP(224)；
            # 若已唤醒且点击落在手机视频窗内，异步探测 mInputShown，激活输入态时自动在点击处旁弹出输入条
            if self._is_device_sleeping(dev_key):
                self._trigger_adb_wakeup(dev_key)
            elif part == "video":
                self._probe_ime_and_popup_async(dev_key, px, py)
            self.leave_since[dev_key] = None

    def _schedule_debounced_save(self, dev_key: str, delay: float = 0.45) -> None:
        self.debounced_save_due[dev_key] = time.monotonic() + delay

    def _apply_wheel_scale(self, px: int, py: int, delta: int) -> None:
        dev_key, _ = self._hit_managed_part(px, py)
        if not dev_key or delta == 0:
            return
        x, y, w, h = self._get_target_rect(dev_key)
        ratio = self._get_device_aspect_ratio(dev_key)
        step = float(self._settings().get("wheel_scale_step", 0.06))
        min_edge = int(self._settings().get("min_window_edge_px", 180))
        max_w = max(400, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN) - 80)
        max_h = max(400, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN) - 80)

        scale = (1.0 + step) if delta > 0 else (1.0 / (1.0 + step))
        new_w = int(round(w * scale))
        new_h = int(round(new_w / ratio))
        if min(new_w, new_h) < min_edge:
            if ratio >= 1.0:
                new_h = min_edge
                new_w = int(round(new_h * ratio))
            else:
                new_w = min_edge
                new_h = int(round(new_w / ratio))
        if new_w > max_w or new_h > max_h:
            clamp = min(max_w / max(1, new_w), max_h / max(1, new_h))
            new_w = int(round(new_w * clamp))
            new_h = int(round(new_h * clamp))
        if not is_valid_device_rect(self.cfg, dev_key, x, y, new_w, new_h):
            return

        # 严格锁定底边基准线，使收起后胶囊条仍贴合原底边
        bottom = y + h
        center_x = x + w / 2.0
        new_x = int(round(center_x - new_w / 2.0))
        new_y = bottom - new_h
        self.target_rects[dev_key] = (new_x, new_y, new_w, new_h)

        hwnd = self.cached_windows.get(dev_key)
        if hwnd and self.video_visible.get(dev_key, False):
            user32.SetWindowPos(hwnd, None, new_x, new_y, new_w, new_h, SWP_NOZORDER | SWP_NOACTIVATE)
            self._apply_frame(hwnd, force=True)
        self._schedule_debounced_save(dev_key, 0.45)

    def _process_wheels(self) -> None:
        with self.input_lock:
            wheels = list(self.pending_wheels)
            self.pending_wheels.clear()
        if not wheels:
            return
        agg: Dict[Tuple[int, int], int] = {}
        for px, py, d in wheels:
            agg[(px, py)] = agg.get((px, py), 0) + d
        for (px, py), d in agg.items():
            self._apply_wheel_scale(px, py, d)

    def _handle_modifier_drag(self) -> None:
        ctrl_down = bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
        alt_down = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
        lbtn_down = bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))

        if self.drag_device_key is not None:
            dk = self.drag_device_key
            if lbtn_down and ctrl_down and alt_down:
                ox, oy, ow, oh = self.drag_start_rect
                nx = ox + (pt.x - self.drag_start_cursor[0])
                ny = oy + (pt.y - self.drag_start_cursor[1])
                self.target_rects[dk] = (nx, ny, ow, oh)
                hwnd = self.cached_windows.get(dk)
                if hwnd and self.video_visible.get(dk, False):
                    user32.SetWindowPos(hwnd, None, nx, ny, ow, oh, SWP_NOZORDER | SWP_NOACTIVATE)
            else:
                rect = self.target_rects.get(dk)
                if rect and update_window_rect_config(dk, *rect):
                    logger.info("拖动保存 [%s] 坐标 (%s): %s", dk, COMPUTER_NAME, rect)
                self.drag_device_key = None
            return

        if not (lbtn_down and ctrl_down and alt_down):
            return
        dev_key, part = self._hit_managed_part(pt.x, pt.y)
        if dev_key and part in ("pill", "panel", "video") and dev_key not in self.editors:
            self.drag_device_key = dev_key
            self.drag_start_cursor = (pt.x, pt.y)
            self.drag_start_rect = self._get_target_rect(dev_key)

    def _on_editor_rect_changed(self, dev_key: str, x: int, y: int, w: int, h: int) -> None:
        if not is_valid_device_rect(self.cfg, dev_key, x, y, w, h):
            return
        self.target_rects[dev_key] = (x, y, w, h)
        self.editor_dirty_rect[dev_key] = (x, y, w, h)
        hwnd = self.cached_windows.get(dev_key)
        if hwnd:
            user32.SetWindowPos(hwnd, None, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
            self._apply_frame(hwnd, force=True)
        self._schedule_debounced_save(dev_key, 0.5)

    def _close_editor(self, dev_key: str) -> None:
        editor = self.editors.pop(dev_key, None)
        if not editor:
            return
        final_rect = editor.get_client_screen_rect() or self.editor_dirty_rect.get(dev_key)
        editor.destroy()
        self.editor_dirty_rect.pop(dev_key, None)
        if final_rect and is_valid_device_rect(self.cfg, dev_key, *final_rect):
            final_rect = self._snap_rect_to_aspect(dev_key, *final_rect)
            self.target_rects[dev_key] = final_rect
            hwnd = self.cached_windows.get(dev_key)
            if hwnd:
                user32.SetWindowPos(hwnd, None, *final_rect, SWP_NOZORDER | SWP_NOACTIVATE)
                self._apply_frame(hwnd, force=True)
            update_window_rect_config(dev_key, *final_rect)
            logger.info("退出边框编辑 [%s]，已保存等比坐标 (%s): %s", dev_key, COMPUTER_NAME, final_rect)

    def _toggle_border_mode(self) -> None:
        if self.editors:
            for dk in list(self.editors.keys()):
                self._close_editor(dk)
            return
        if not self.cached_windows:
            return
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        target_key, _ = self._hit_managed_part(pt.x, pt.y)
        if not target_key:
            target_key = next(iter(self.cached_windows))
        if self.phase.get(target_key, "collapsed") == "collapsed":
            self.phase[target_key] = "expanded"
            self.expand_p[target_key] = 1.0
        rect = self._get_target_rect(target_key)
        title = self.cfg.get("devices", {}).get(target_key, {}).get("title", target_key)
        ed = BorderEditorWindow(
            dev_key=target_key,
            title=title,
            hotkey_label=self.hotkey_label,
            client_rect=rect,
            on_rect_changed=self._on_editor_rect_changed,
            on_closed=self._close_editor,
            aspect_ratio=self._get_device_aspect_ratio(target_key),
        )
        if ed.hwnd:
            self.editors[target_key] = ed
            logger.info("进入边框编辑模式 [%s] (代理HWND=%s, 初始=%s)", target_key, ed.hwnd, rect)

    def _sync_device(self, dev_key: str, hwnd: int, dt: float) -> None:
        settings = self._settings()
        acrylic_cfg = self._acrylic_cfg()
        fade_sec = float(settings.get("fade_duration_ms", 520)) / 1000.0
        expand_sec = float(settings.get("expand_duration_ms", 520)) / 1000.0
        collapse_delay_sec = float(settings.get("collapse_delay_ms", 5000)) / 1000.0
        awake_alpha = float(settings.get("awake_alpha", 255))

        if dev_key not in self.phase:
            # 确认 SDL3 已完成初始窗口创建（有效尺寸），再执行首次纯隐藏避免置入异常最小化状态
            cur_rect = get_window_rect(hwnd)
            if not cur_rect or cur_rect[2] < 100 or cur_rect[3] < 100:
                return
            self.phase[dev_key] = "collapsed"
            self.expand_p[dev_key] = 0.0
            self.video_alpha_f[dev_key] = 1.0
            self.hover_f[dev_key] = 0.0
            self.pin_mode[dev_key] = 0
            user32.ShowWindow(hwnd, SW_HIDE)
            self.video_visible[dev_key] = False
            self._apply_frame(hwnd, force=True)

        ph = self.phase[dev_key]
        topmost = self.pin_mode.get(dev_key, 0) == 2
        self._apply_frame(hwnd)

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        hit_key, hit_part = self._hit_managed_part(pt.x, pt.y)
        is_hovered = hit_key == dev_key

        bar = self.input_bars.get_or_create(dev_key) if self._input_bar_enabled() else None
        bar_focused = bool(bar and bar.is_focused())

        # 5 秒离开自动收起计时（仅在 pin_mode == 0 且无编辑/拖动/输入条打字时生效）
        if ph == "expanded":
            if (
                self.pin_mode.get(dev_key, 0) == 0
                and dev_key not in self.editors
                and self.drag_device_key != dev_key
                and not bar_focused
            ):
                if is_hovered:
                    self.leave_since[dev_key] = None
                else:
                    now = time.monotonic()
                    if self.leave_since.get(dev_key) is None:
                        self.leave_since[dev_key] = now
                    elif (now - self.leave_since[dev_key]) >= collapse_delay_sec:
                        self._begin_collapse(dev_key)
                        ph = "collapsing"
            else:
                self.leave_since[dev_key] = None

        bd = self.backdrops.get_or_create(dev_key)
        sw = self.switches.get_or_create(dev_key)

        if ph == "collapsed":
            self.expand_p[dev_key] = 0.0
            self.video_alpha_f[dev_key] = 1.0
            if user32.IsWindowVisible(hwnd):
                user32.ShowWindow(hwnd, SW_HIDE)
            self.video_visible[dev_key] = False
            sw.hide()
            if bar:
                bar.hide()
            target_h = 1.0 if (is_hovered and hit_part == "pill") else 0.0
            self.hover_f[dev_key] = ease_in_out(self.hover_f[dev_key], target_h, dt, fade_sec)
            bd.set_click_through(False)
            bd.sync(
                None,
                self._get_pill_rect(dev_key),
                visibility=1.0,
                hovered=is_hovered,
                acrylic_cfg=acrylic_cfg,
                hover_amount=self.hover_f[dev_key],
                topmost=topmost,
            )
            return

        if ph == "expanding":
            elapsed = time.perf_counter() - self.anim_start_ts.get(dev_key, time.perf_counter())
            t = min(1.0, elapsed / max(0.05, expand_sec))
            sp = self.anim_start_p.get(dev_key, 0.0)
            p = sp + (1.0 - sp) * ease_out_cubic(t)
            self.expand_p[dev_key] = p
            self.anim_frames[dev_key] = self.anim_frames.get(dev_key, 0) + 1
            # 延伸过程保持纯亚克力，纯几何更新不触发 DWM 属性重设
            if user32.IsWindowVisible(hwnd):
                user32.ShowWindow(hwnd, SW_HIDE)
            self.video_visible[dev_key] = False
            bd.set_click_through(False)
            bd.sync(
                None,
                self._get_interp_rect(dev_key, p),
                visibility=1.0,
                hovered=False,
                acrylic_cfg=acrylic_cfg,
                hover_amount=0.0,
                topmost=topmost,
                is_animating=(t < 1.0),
            )
            sw.hide()
            if bar:
                bar.hide()
            if t >= 1.0:
                self.expand_p[dev_key] = 1.0
                self.phase[dev_key] = "expanded"
                self.video_alpha_f[dev_key] = 1.0
                frames = self.anim_frames.get(dev_key, 0)
                logger.info("展开动画完成 [%s]: %.0fms / %d帧", dev_key, elapsed * 1000.0, frames)
                if self.device_wakeup_on_click.get(dev_key, False):
                    self._trigger_adb_wakeup(dev_key)
                rect = self._get_target_rect(dev_key)
                now_pf = time.perf_counter()
                self.post_expand_started_ts[dev_key] = now_pf
                self.post_expand_guard_until[dev_key] = now_pf + 0.45
                self._ensure_video_shown_at_target(dev_key, hwnd, topmost, reason="expand_complete")
                self._apply_frame(hwnd, force=True)
                set_window_alpha(hwnd, 1)
                self.applied_alpha[hwnd] = 1
                bd.set_click_through(True)
                bd.sync(
                    hwnd,
                    rect,
                    visibility=1.0,
                    hovered=False,
                    acrylic_cfg=acrylic_cfg,
                    force_zorder=True,
                    hover_amount=0.0,
                    topmost=topmost,
                )
            return

        if ph == "expanded":
            rect = self._get_target_rect(dev_key)
            instant_shield = self._is_instant_acrylic_shield(dev_key)
            sleeping = instant_shield or self._is_device_sleeping(dev_key)
            with self.state_lock:
                swipe_p = self.lock_swipe_progress.get(dev_key, 0.0)
            if sleeping:
                target_va = 1.0
                target_hover = 1.0 if is_hovered else 0.0
            else:
                target_va = awake_alpha
                target_hover = 0.0

            cur_va = self.video_alpha_f.get(dev_key, 1.0)
            if instant_shield:
                # 锁屏开始上滑或进入 FLAG_SECURE：0.8s 平滑渐变到全透明
                nxt_va = ease_in_out(cur_va, 1.0, dt, 0.80)
            else:
                nxt_va = ease_in_out(cur_va, target_va, dt, fade_sec)
            self.video_alpha_f[dev_key] = nxt_va
            int_va = int(round(nxt_va))

            self.hover_f[dev_key] = ease_in_out(self.hover_f[dev_key], target_hover, dt, fade_sec)

            # 展开后 450ms 短暂防回缩兜底：复查 IsIconic / WS_MINIMIZE / showCmd，若意外最小化立刻拉回
            ico, ws_min, show_cmd = self._get_min_state(hwnd)
            if (
                ico
                or ws_min
                or show_cmd in (0, SW_SHOWMINIMIZED, SW_MINIMIZE, SW_SHOWMINNOACTIVE)
                or not user32.IsWindowVisible(hwnd)
            ):
                in_guard = time.perf_counter() <= self.post_expand_guard_until.get(dev_key, 0.0)
                tag = "post_expand_guard" if in_guard else "expanded_recover"
                if in_guard:
                    delta_ms = (time.perf_counter() - self.post_expand_started_ts.get(dev_key, time.perf_counter())) * 1000.0
                    tag = f"post_expand_guard@{delta_ms:.0f}ms"
                self._ensure_video_shown_at_target(dev_key, hwnd, topmost, reason=tag)
            self._set_video_topmost(hwnd, topmost)

            if self.applied_alpha.get(hwnd) != int_va:
                set_window_alpha(hwnd, int_va)
                self.applied_alpha[hwnd] = int_va

            if sleeping or int_va < 254:
                bd.set_click_through(True)
                bd.sync(
                    hwnd,
                    rect,
                    visibility=1.0,
                    hovered=is_hovered if sleeping else False,
                    acrylic_cfg=acrylic_cfg,
                    hover_amount=self.hover_f[dev_key],
                    topmost=topmost,
                )
            else:
                bd.hide()

            sw.sync(
                self._get_switch_rect(dev_key),
                pin_mode=self.pin_mode.get(dev_key, 0),
                hovered=(is_hovered and hit_part == "switch"),
                acrylic_cfg=acrylic_cfg,
                topmost=topmost,
            )
            # 平时彻底隐藏；若输入条正在显示，切至其他 PC 窗口失焦（超过弹出宽限 0.45s）则自动隐藏
            if bar and bar.visible:
                if (time.monotonic() - bar.shown_at) > 0.45 and not bar.is_focused():
                    bar.hide()
            return

        if ph == "collapsing":
            sw.hide()
            if bar:
                bar.hide()
            rect = self._get_target_rect(dev_key)
            cur_va = self.video_alpha_f.get(dev_key, 255.0)
            if cur_va > 4.0:
                # 第 1 阶段：先将视频平滑淡出露出同尺寸清透亚克力，同时重置缩放动画起点
                self.anim_start_ts[dev_key] = time.perf_counter()
                self.anim_start_p[dev_key] = self.expand_p.get(dev_key, 1.0)
                self.anim_frames[dev_key] = 0
                bd.set_click_through(True)
                bd.sync(
                    hwnd,
                    rect,
                    visibility=1.0,
                    hovered=False,
                    acrylic_cfg=acrylic_cfg,
                    hover_amount=0.0,
                    topmost=topmost,
                )
                nxt_va = ease_in_out(cur_va, 1.0, dt, fade_sec)
                self.video_alpha_f[dev_key] = nxt_va
                int_va = int(round(nxt_va))
                if self.applied_alpha.get(hwnd) != int_va:
                    set_window_alpha(hwnd, int_va)
                    self.applied_alpha[hwnd] = int_va
            else:
                # 第 2 阶段：纯隐藏视频窗（绝不使用最小化），基于 perf_counter 平滑向下缩回底边胶囊条
                if user32.IsWindowVisible(hwnd):
                    user32.ShowWindow(hwnd, SW_HIDE)
                self.video_visible[dev_key] = False
                elapsed = time.perf_counter() - self.anim_start_ts.get(dev_key, time.perf_counter())
                t = min(1.0, elapsed / max(0.05, expand_sec))
                sp = self.anim_start_p.get(dev_key, 1.0)
                p = sp + (0.0 - sp) * ease_out_cubic(t)
                self.expand_p[dev_key] = p
                self.anim_frames[dev_key] = self.anim_frames.get(dev_key, 0) + 1
                bd.set_click_through(False)
                bd.sync(
                    None,
                    self._get_interp_rect(dev_key, p),
                    visibility=1.0,
                    hovered=False,
                    acrylic_cfg=acrylic_cfg,
                    hover_amount=0.0,
                    topmost=topmost,
                    is_animating=(t < 1.0),
                )
                if t >= 1.0:
                    self.expand_p[dev_key] = 0.0
                    self.phase[dev_key] = "collapsed"
                    logger.info(
                        "收起动画完成 [%s]: %.0fms / %d帧",
                        dev_key,
                        elapsed * 1000.0,
                        self.anim_frames.get(dev_key, 0),
                    )

    def _flush_saves(self) -> None:
        now = time.monotonic()
        for dev_key in list(self.debounced_save_due.keys()):
            if now >= self.debounced_save_due[dev_key]:
                self.debounced_save_due.pop(dev_key, None)
                rect = self.target_rects.get(dev_key)
                if rect and update_window_rect_config(dev_key, *rect):
                    logger.info("保存 [%s] 坐标尺寸 (%s): %s", dev_key, COMPUTER_NAME, rect)

    def _power_poll_worker(self) -> None:
        while not self.stop_event.is_set():
            base_interval = float(self._settings().get("power_poll_interval_sec", 1.2))
            runtime = read_runtime_state()
            fast_poll = False
            for dev_key, info in runtime.items():
                serial = info.get("serial")
                if not serial:
                    continue

                # 首次发现设备时拉取真实物理分辨率，锁定精确宽高比
                with self.state_lock:
                    has_true_ratio = dev_key in self.true_aspect_ratios
                if not has_true_ratio:
                    sz = query_device_physical_size(serial, timeout=3.0)
                    if sz:
                        pw, ph_px = sz
                        dev_cfg = self.cfg.get("devices", {}).get(dev_key, {})
                        orient = str(dev_cfg.get("orientation", "portrait")).strip().lower()
                        if orient == "landscape":
                            true_r = max(pw, ph_px) / max(1, min(pw, ph_px))
                        else:
                            true_r = min(pw, ph_px) / max(1, max(pw, ph_px))
                        with self.state_lock:
                            self.true_aspect_ratios[dev_key] = true_r
                            self._pending_aspect_snap.add(dev_key)
                        logger.info(
                            "获取设备 [%s](%s) 真实分辨率 %dx%d -> 锁定比例 %.6f (%s)",
                            dev_key,
                            serial,
                            pw,
                            ph_px,
                            true_r,
                            orient,
                        )

                if not self.device_wakeup_on_click.get(dev_key, False):
                    continue

                awake = query_device_awake(serial, timeout=2.5)
                kg_locked = query_device_locked(serial, timeout=2.5)
                secure = query_device_secure_screen(serial, timeout=2.5)
                with self.state_lock:
                    prev_awake = self.awake_state.get(dev_key)
                    prev_kg = self.keyguard_state.get(dev_key)
                    prev_secure = self.secure_state.get(dev_key)
                    if awake is not None:
                        self.awake_state[dev_key] = awake
                        if awake is False:
                            # 手机重新熄屏休眠后重置上滑标记，下次唤醒仍先显示锁屏壁纸
                            self.lockscreen_swiped[dev_key] = False
                            self.lock_swipe_progress[dev_key] = 0.0
                    if kg_locked is not None:
                        self.keyguard_state[dev_key] = kg_locked
                        if kg_locked is False:
                            # 解锁成功后清除上滑遮罩标记，允许平滑淡入桌面
                            self.lockscreen_swiped[dev_key] = False
                            self.lock_swipe_progress[dev_key] = 0.0
                    if secure is not None:
                        self.secure_state[dev_key] = secure
                    if self.phase.get(dev_key) in ("expanding", "expanded"):
                        fast_poll = True

                if awake is not None and prev_awake != awake:
                    logger.info(
                        "设备 [%s](%s) 唤醒状态变化 -> %s",
                        dev_key,
                        serial,
                        "Awake" if awake else "Asleep/Dozing",
                    )
                if kg_locked is not None and prev_kg != kg_locked:
                    logger.info(
                        "设备 [%s](%s) 锁屏状态变化 -> %s",
                        dev_key,
                        serial,
                        "Keyguard(锁屏壁纸)" if kg_locked else "Unlocked(已解锁)",
                    )
                if secure is not None and prev_secure != secure:
                    logger.info(
                        "设备 [%s](%s) 安全界面状态变化 -> %s",
                        dev_key,
                        serial,
                        "FLAG_SECURE(亚克力遮罩)" if secure else "Normal",
                    )
            self.stop_event.wait(0.28 if fast_poll else max(0.5, base_interval))

    def _set_high_fps(self, enabled: bool) -> None:
        """仅在动画/渐变期间临时开启 1ms 系统时钟精度与 8ms 定时器（~100-120 FPS），结束后立刻释放。"""
        if enabled == self._high_fps_active:
            return
        self._high_fps_active = enabled
        try:
            if enabled:
                winmm.timeBeginPeriod(1)
                if self._tick_timer_id is not None:
                    user32.SetTimer(None, self._tick_timer_id, 8, None)
            else:
                if self._tick_timer_id is not None:
                    user32.SetTimer(None, self._tick_timer_id, 16, None)
                winmm.timeEndPeriod(1)
        except Exception:
            pass

    def _on_tick(self) -> None:
        now = time.monotonic()
        dt = max(0.004, min(0.08, now - self.last_tick_ts))
        self.last_tick_ts = now

        if now - self.last_config_reload > 10.0:
            self._reload_config_cache()
            self.last_config_reload = now

        # 动画或透明度渐变期间启用高帧率时钟，平时回落 16ms 零额外功耗
        any_animating = any(p in ("expanding", "collapsing") for p in self.phase.values())
        any_fading = any(2.0 < va < 253.0 for va in self.video_alpha_f.values())
        self._set_high_fps(any_animating or any_fading)
        if (not any_animating) and (now - self._last_enum_ts > 0.35 or not self.cached_windows):
            windows = self.find_managed_windows()
            self.cached_windows = windows
            self._last_enum_ts = now
        else:
            windows = self.cached_windows
        active_keys = set(windows.keys())
        self.backdrops.cleanup_inactive(active_keys)
        self.switches.cleanup_inactive(active_keys)
        self.input_bars.cleanup_inactive(active_keys)
        for old_k in list(self.editors.keys()):
            if old_k not in active_keys:
                self.editors.pop(old_k).destroy()
        for old_k in list(self.phase.keys()):
            if old_k not in active_keys:
                self.phase.pop(old_k, None)
                self.video_visible.pop(old_k, None)
                self._uhid_unfocus_since.pop(old_k, None)
                self.uhid_mgr.close_device(old_k)

        if not windows:
            return

        self._process_clicks()
        self._process_ime_popups()
        self._process_wheels()
        self._process_screen_off_queue()
        self._handle_modifier_drag()
        for dev_key, hwnd in windows.items():
            # 若后台线程刚拉到设备真实分辨率，自动修正已保存布局使其严格贴合真实比例（消除边缘黑边）
            with self.state_lock:
                need_snap = dev_key in self._pending_aspect_snap
                if need_snap:
                    self._pending_aspect_snap.discard(dev_key)
            if need_snap and dev_key not in self.editors:
                old_r = self._get_target_rect(dev_key)
                new_r = self._snap_rect_to_aspect(dev_key, *old_r)
                if new_r != old_r and is_valid_device_rect(self.cfg, dev_key, *new_r):
                    self.target_rects[dev_key] = new_r
                    if self.video_visible.get(dev_key, False):
                        user32.SetWindowPos(hwnd, None, *new_r, SWP_NOZORDER | SWP_NOACTIVATE)
                        self._apply_frame(hwnd, force=True)
                    update_window_rect_config(dev_key, *new_r)
                    logger.info("按真实比例自动修正布局 [%s](%s): %s -> %s", dev_key, COMPUTER_NAME, old_r, new_r)
            self._sync_device(dev_key, hwnd, dt)
        self._sync_uhid_hotplug(windows, now)
        self._flush_saves()

    def _register_border_hotkey(self) -> None:
        spec = str(self._settings().get("border_toggle_hotkey", "ctrl+alt+b"))
        mods, vk, label = parse_hotkey(spec)
        if user32.RegisterHotKey(None, HOTKEY_TOGGLE_BORDER, mods, vk):
            self.hotkey_label = label
            logger.info("全局热键注册成功: %s (mods=0x%x, vk=0x%x)", label, mods, vk)
            return
        logger.warning("全局热键 %s 注册失败 (err=%d)，尝试备选 Ctrl+Alt+Shift+B", label, kernel32.GetLastError())
        if user32.RegisterHotKey(
            None, HOTKEY_TOGGLE_BORDER, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, ord("B")
        ):
            self.hotkey_label = "Ctrl+Alt+Shift+B"
            logger.info("备选全局热键注册成功: Ctrl+Alt+Shift+B")

    def run(self) -> None:
        enable_per_monitor_dpi_aware()
        logger.info("启动桌面守护进程 v3 capsule_dock (COMPUTERNAME=%s)", COMPUTER_NAME)

        self._hook_handle = user32.SetWinEventHook(
            EVENT_SYSTEM_FOREGROUND,
            EVENT_SYSTEM_FOREGROUND,
            None,
            self._win_event_cb,
            0,
            0,
            WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS,
        )
        hinst = kernel32.GetModuleHandleW(None)
        self._mouse_hook_handle = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_hook_cb, hinst, 0)
        if self._mouse_hook_handle:
            logger.info("WH_MOUSE_LL 低级鼠标钩子注册成功（含严格顶层遮挡校验）")
        else:
            logger.error("WH_MOUSE_LL 注册失败 (err=%d)", kernel32.GetLastError())

        self._kbd_hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_hook_cb, hinst, 0)
        if self._kbd_hook_handle:
            logger.info("WH_KEYBOARD_LL 低级键盘钩子注册成功（动态 UHID 热插拔转发）")
        else:
            logger.error("WH_KEYBOARD_LL 注册失败 (err=%d)", kernel32.GetLastError())

        self._register_border_hotkey()
        tick_timer = user32.SetTimer(None, TIMER_TICK, 16, None)
        self._tick_timer_id = tick_timer
        threading.Thread(target=self._power_poll_worker, daemon=True).start()

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                try:
                    if msg.message in (0x0100, 0x0102) and msg.wParam in (0x0D, 0x1B):  # WM_KEYDOWN / WM_CHAR: Enter / Esc
                        if self.input_bars.handle_key_message(msg.hWnd, msg.wParam):
                            continue
                    if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_TOGGLE_BORDER:
                        self._toggle_border_mode()
                    elif msg.message == WM_TIMER:
                        if msg.wParam == tick_timer:
                            self._on_tick()
                        elif msg.wParam in self.raise_timers:
                            user32.KillTimer(None, msg.wParam)
                            self.raise_timers = [t for t in self.raise_timers if t != msg.wParam]
                            self.raise_managed_windows()
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                except Exception:
                    logger.exception("桌面守护消息循环单帧异常")
        finally:
            self.stop_event.set()
            self._set_high_fps(False)
            if self._kbd_hook_handle:
                user32.UnhookWindowsHookEx(self._kbd_hook_handle)
            self.uhid_mgr.close_all()
            if tick_timer:
                user32.KillTimer(None, tick_timer)
            for t in self.raise_timers:
                user32.KillTimer(None, t)
            user32.UnregisterHotKey(None, HOTKEY_TOGGLE_BORDER)
            if self._mouse_hook_handle:
                user32.UnhookWindowsHookEx(self._mouse_hook_handle)
            if self._hook_handle:
                user32.UnhookWinEvent(self._hook_handle)
            self.backdrops.destroy_all()
            self.switches.destroy_all()
            self.input_bars.destroy_all()
            for ed in self.editors.values():
                ed.destroy()
            logger.info("桌面守护进程已退出")


def main() -> int:
    mutex = SingleInstanceMutex("Global\\ScrcpyDesktopGuard_v51")
    if not mutex.acquire():
        return 0
    try:
        ScrcpyDesktopGuard().run()
    finally:
        mutex.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
