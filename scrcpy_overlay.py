# -*- coding: utf-8 -*-
"""
Windows 11 原生 DWM / Win32 视觉增强组件（零第三方依赖）：
1. AcrylicBackdropWindow：紧贴受管 scrcpy 窗口正下方的伴生亚克力磨砂玻璃层，
   支持 Windows 11 实时亚克力模糊、原生抗锯齿圆角、1px 浅亮微光边与无透明环境平稳降级；
   严禁绘制任何文字、电量或图标。
2. BorderEditorWindow：镂空原生边框编辑代理窗口，彻底绕开 SDL3 WM_NCCALCSIZE 吞边框限制，
   支持拖动标题栏移动与拖四边缩放并实时同步目标 scrcpy 窗口。
"""

import ctypes
from ctypes import wintypes
import sys
import time
import winreg
from typing import Callable, Optional, Tuple

sys.dont_write_bytecode = True

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
dwmapi = ctypes.windll.dwmapi

# Win32 / DWM 常量
WS_POPUP = 0x80000000
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000

WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SW_SHOW = 5

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_HIDEWINDOW = 0x0080

LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002

WM_DESTROY = 0x0002
WM_SIZE = 0x0005
WM_SETFOCUS = 0x0007
WM_CLOSE = 0x0010
WM_ERASEBKGND = 0x0014
WM_SETFONT = 0x0030
WM_PAINT = 0x000F
WM_WINDOWPOSCHANGED = 0x0047
WM_NCHITTEST = 0x0084
WM_KEYDOWN = 0x0100
WM_CHAR = 0x0102
WM_CTLCOLOREDIT = 0x0133
WM_MOVING = 0x0216
WM_SIZING = 0x0214
EM_SETCUEBANNER = 0x1501

WS_CHILD = 0x40000000
ES_AUTOHSCROLL = 0x0080
GWLP_WNDPROC = -4
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B

HTTRANSPARENT = -1

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_DEFAULT = 0
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2
DWMWA_COLOR_NONE = 0xFFFFFFFE

WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4

COLORKEY_MAGENTA = 0x00FF00FF  # BGR: (255, 0, 255)

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HICON),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),
        ("AnimationId", ctypes.c_int),
    ]


class WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", wintypes.BYTE * 32),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", wintypes.BYTE),
        ("BlendFlags", wintypes.BYTE),
        ("SourceConstantAlpha", wintypes.BYTE),
        ("AlphaFormat", wintypes.BYTE),
    ]


SRCCOPY = 0x00CC0020
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01


# 64-bit safe 签名
user32.DefWindowProcW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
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
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetClientRect.restype = wintypes.BOOL
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ClientToScreen.restype = wintypes.BOOL
user32.AdjustWindowRectEx.argtypes = [
    ctypes.POINTER(wintypes.RECT),
    wintypes.DWORD,
    wintypes.BOOL,
    wintypes.DWORD,
]
user32.AdjustWindowRectEx.restype = wintypes.BOOL
user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wintypes.HDC
user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.EndPaint.restype = wintypes.BOOL
user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
user32.FillRect.restype = ctypes.c_int
user32.SetLayeredWindowAttributes.argtypes = [
    wintypes.HWND,
    wintypes.COLORREF,
    wintypes.BYTE,
    wintypes.DWORD,
]
user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = wintypes.HICON

user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]
user32.InvalidateRect.restype = wintypes.BOOL
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.CallWindowProcW.argtypes = [
    ctypes.c_void_p,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.CallWindowProcW.restype = ctypes.c_ssize_t
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
user32.SetWindowTextW.restype = wintypes.BOOL
user32.SetFocus.argtypes = [wintypes.HWND]
user32.SetFocus.restype = wintypes.HWND
user32.GetFocus.argtypes = []
user32.GetFocus.restype = wintypes.HWND
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.MoveWindow.argtypes = [
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.BOOL,
]
user32.MoveWindow.restype = wintypes.BOOL

gdi32.CreateFontW.argtypes = [
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPCWSTR,
]
gdi32.CreateFontW.restype = wintypes.HFONT
gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
gdi32.SetTextColor.restype = wintypes.COLORREF
gdi32.SetBkColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
gdi32.SetBkColor.restype = wintypes.COLORREF

gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
gdi32.CreatePen.restype = wintypes.HPEN
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.Ellipse.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.Ellipse.restype = wintypes.BOOL
gdi32.Polygon.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.c_int]
gdi32.Polygon.restype = wintypes.BOOL
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.GetStockObject.restype = wintypes.HGDIOBJ
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.c_void_p,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.BitBlt.argtypes = [
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.DWORD,
]
gdi32.BitBlt.restype = wintypes.BOOL
gdi32.CreateRoundRectRgn.argtypes = [
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
]
gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
user32.SetWindowRgn.restype = ctypes.c_int
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND,
    wintypes.HDC,
    ctypes.POINTER(wintypes.POINT),
    ctypes.POINTER(wintypes.SIZE),
    wintypes.HDC,
    ctypes.POINTER(wintypes.POINT),
    wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION),
    wintypes.DWORD,
]
user32.UpdateLayeredWindow.restype = wintypes.BOOL

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

dwmapi.DwmSetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(MARGINS)]
dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long

try:
    _SetWindowCompositionAttribute = user32.SetWindowCompositionAttribute
    _SetWindowCompositionAttribute.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(WINDOWCOMPOSITIONATTRIBDATA),
    ]
    _SetWindowCompositionAttribute.restype = wintypes.BOOL
except AttributeError:
    _SetWindowCompositionAttribute = None


def parse_hex_rgb(hex_str: str, default: Tuple[int, int, int] = (20, 23, 30)) -> Tuple[int, int, int]:
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        except ValueError:
            pass
    return default


def rgb_to_colorref(r: int, g: int, b: int) -> int:
    return (b << 16) | (g << 8) | r


def get_window_alpha(hwnd: int) -> Optional[int]:
    """查询窗口当前实际生效的分层透明度；若未启用 WS_EX_LAYERED 返回 None。"""
    ex_style = user32.GetWindowLongPtrW(hwnd, -20)
    if not (ex_style & WS_EX_LAYERED):
        return None
    alpha = wintypes.BYTE()
    flags = wintypes.DWORD()
    if not user32.GetLayeredWindowAttributes(hwnd, None, ctypes.byref(alpha), ctypes.byref(flags)):
        return None
    if not (flags.value & LWA_ALPHA):
        return None
    return int(alpha.value)


user32.GetLayeredWindowAttributes.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.COLORREF),
    ctypes.POINTER(wintypes.BYTE),
    ctypes.POINTER(wintypes.DWORD),
]
user32.GetLayeredWindowAttributes.restype = wintypes.BOOL


_transparency_cache = (0.0, True)


def is_windows_transparency_enabled() -> bool:
    """缓存系统透明开关查询（10s TTL），避免动画每帧访问注册表造成卡顿。"""
    global _transparency_cache
    now = time.monotonic()
    if now - _transparency_cache[0] < 10.0:
        return _transparency_cache[1]
    val = True
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            v, _ = winreg.QueryValueEx(key, "EnableTransparency")
            val = bool(v)
    except Exception:
        val = True
    _transparency_cache = (now, val)
    return val


def apply_dwm_rounded_corners(hwnd: int, enabled: bool = True) -> bool:
    """使用 Windows 11 原生 DWM 圆角，确保前景投屏窗口与伴生层严丝合缝。"""
    pref = ctypes.c_int(DWMWCP_ROUND if enabled else DWMWCP_DONOTROUND)
    hr = dwmapi.DwmSetWindowAttribute(
        hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
    )
    return hr == 0


def apply_dwm_border_color(hwnd: int, colorref: int) -> bool:
    """设置 Windows 11 原生 DWM 边框色；传 DWMWA_COLOR_NONE 可彻底移除默认浅色边线。"""
    val = ctypes.c_uint32(colorref)
    hr = dwmapi.DwmSetWindowAttribute(
        hwnd, DWMWA_BORDER_COLOR, ctypes.byref(val), ctypes.sizeof(val)
    )
    return hr == 0


class AcrylicBackdropWindow:
    """
    受管手机专属伴生亚克力磨砂玻璃窗口（按设备独立实例化，支持多机并行互不干扰）：
    - 始终无焦点、鼠标穿透、不进任务栏，Z 序严格紧贴对应投屏窗口正下方；
    - 支持 Windows 11 清亮冷白亚克力模糊、硬件抗锯齿圆角、彻底无白边（DWMWA_COLOR_NONE + AccentFlags=0）；
    - 系统关闭透明时平稳降级为清透浅白半透明底色；
    - 严格零文字、零时间、零电量/充电图标。
    """

    _CLASS_NAME = "ScrcpyAcrylicBackdropWindowClass_v51"
    _class_registered = False
    _wndproc_ref = None
    _instances: dict = {}

    def __init__(self, logger, device_key: str = "default"):
        self.logger = logger
        self.device_key = device_key
        self.hwnd: Optional[int] = None
        self.visible: bool = False
        self.degraded: bool = False
        self.click_through: bool = True
        self._last_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_mode: Optional[str] = None
        self._last_abgr: Optional[int] = None
        self._last_border_color: Optional[int] = None
        self._last_fallback_alpha: Optional[int] = None
        self._last_rounded: Optional[bool] = None
        self._last_topmost: Optional[bool] = None
        self._ensure_window()

    @classmethod
    def _ensure_class_registered(cls) -> None:
        if cls._class_registered:
            return

        def _wndproc(hwnd, msg, wparam, lparam):
            inst = cls._instances.get(hwnd)
            if msg == WM_NCHITTEST:
                if inst is None or inst.click_through:
                    return HTTRANSPARENT
                return 1  # HTCLIENT: 胶囊条常态可被 WindowFromPoint 命中以支持顶层遮挡校验
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                rc = wintypes.RECT()
                user32.GetClientRect(hwnd, ctypes.byref(rc))
                user32.FillRect(hdc, ctypes.byref(rc), gdi32.GetStockObject(4))  # BLACK_BRUSH
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_DESTROY:
                cls._instances.pop(hwnd, None)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        cls._wndproc_ref = WNDPROC(_wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = cls._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
        wc.hbrBackground = gdi32.GetStockObject(4)  # BLACK_BRUSH
        wc.lpszClassName = cls._CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))
        cls._class_registered = True

    def _ensure_window(self) -> None:
        self._ensure_class_registered()
        hinst = kernel32.GetModuleHandleW(None)
        ex_style = WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT
        hwnd = user32.CreateWindowExW(
            ex_style,
            self._CLASS_NAME,
            "",
            WS_POPUP,
            0,
            0,
            100,
            100,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            self.logger.error("创建伴生亚克力窗口失败")
            return
        self.hwnd = hwnd
        self._instances[hwnd] = self
        # 扩展 DWM 帧到整个客户区，使亚克力模糊与原生圆角/无白边生效
        margins = MARGINS(-1, -1, -1, -1)
        dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))

    def set_click_through(self, enabled: bool) -> None:
        """胶囊条常态关闭穿透以支持顶层遮挡校验；视频窗在上方时开启穿透。"""
        if not self.hwnd or self.click_through == enabled:
            return
        self.click_through = enabled
        ex_style = user32.GetWindowLongPtrW(self.hwnd, -20)
        if enabled:
            if not (ex_style & WS_EX_TRANSPARENT):
                user32.SetWindowLongPtrW(self.hwnd, -20, ex_style | WS_EX_TRANSPARENT)
        else:
            if ex_style & WS_EX_TRANSPARENT:
                user32.SetWindowLongPtrW(self.hwnd, -20, ex_style & ~WS_EX_TRANSPARENT)

    def _apply_blur_policy(self, accent_state: int, abgr: int) -> bool:
        if not self.hwnd or not _SetWindowCompositionAttribute:
            return False
        policy = ACCENT_POLICY()
        policy.AccentState = accent_state
        policy.AccentFlags = 0
        policy.GradientColor = abgr
        policy.AnimationId = 0

        data = WINDOWCOMPOSITIONATTRIBDATA()
        data.Attribute = WCA_ACCENT_POLICY
        data.Data = ctypes.cast(ctypes.byref(policy), ctypes.c_void_p)
        data.SizeOfData = ctypes.sizeof(policy)
        return bool(_SetWindowCompositionAttribute(self.hwnd, ctypes.byref(data)))

    def _apply_fallback_alpha(self, alpha: int) -> None:
        if not self.hwnd:
            return
        ex_style = user32.GetWindowLongPtrW(self.hwnd, -20)
        if not (ex_style & WS_EX_LAYERED):
            user32.SetWindowLongPtrW(self.hwnd, -20, ex_style | WS_EX_LAYERED)
        user32.SetLayeredWindowAttributes(self.hwnd, 0, max(1, min(255, alpha)), LWA_ALPHA)

    def sync(
        self,
        target_hwnd: Optional[int],
        rect: Tuple[int, int, int, int],
        visibility: float,
        hovered: bool,
        acrylic_cfg: dict,
        force_zorder: bool = False,
        hover_amount: Optional[float] = None,
        topmost: bool = False,
        rounded_override: Optional[bool] = None,
        is_animating: bool = False,
    ) -> None:
        """同步伴生层的位置、尺寸、Z 序、清亮玻璃材质与无伪影边框属性。"""
        if not self.hwnd:
            return

        if not acrylic_cfg.get("enabled", True) or visibility <= 0.02:
            self.hide()
            return

        x, y, w, h = rect
        # 胶囊条与展开窗口统一使用 rounded_corners (DWMWCP_ROUND)，保证四角弧度完全一致；
        # 配合 pill_height_px=24 避免 Win11 在 <24px 扁条上裂开阴影贴图
        if rounded_override is not None:
            rounded = bool(rounded_override)
        else:
            rounded = bool(acrylic_cfg.get("rounded_corners", True))

        if self._last_rounded != rounded:
            apply_dwm_rounded_corners(self.hwnd, rounded)
            self._last_rounded = rounded

        # 动画拉伸纯几何帧：跳过冗余 DWM 边框/亚克力属性调用，最大限度降低合成器卡顿
        if not (is_animating and self.visible and not force_zorder):
            t_hover = (1.0 if hovered else 0.0) if hover_amount is None else max(0.0, min(1.0, float(hover_amount)))

            if acrylic_cfg.get("border_glow_enabled", False):
                sr, sg, sb = parse_hex_rgb(
                    acrylic_cfg.get("border_color_sleep_hex", "DCEBFF"), (220, 235, 255)
                )
                hr, hg, hb = parse_hex_rgb(
                    acrylic_cfg.get("border_color_hover_hex", "FFFFFF"), (255, 255, 255)
                )
                br = sr + (hr - sr) * t_hover
                bg = sg + (hg - sg) * t_hover
                bb = sb + (hb - sb) * t_hover
                scale = max(0.3, min(1.0, visibility))
                border_color = rgb_to_colorref(int(br * scale), int(bg * scale), int(bb * scale))
            else:
                border_color = DWMWA_COLOR_NONE

            if self._last_border_color != border_color:
                apply_dwm_border_color(self.hwnd, border_color)
                self._last_border_color = border_color

            mode = str(acrylic_cfg.get("backdrop_mode", "acrylic")).strip().lower()
            accent_state = ACCENT_ENABLE_BLURBEHIND if mode == "blur" else ACCENT_ENABLE_ACRYLICBLURBEHIND

            use_dwm_blur = is_windows_transparency_enabled() and (_SetWindowCompositionAttribute is not None)
            if use_dwm_blur:
                r, g, b = parse_hex_rgb(acrylic_cfg.get("tint_hex", "F4F9FF"), (244, 249, 255))
                sleep_a = float(acrylic_cfg.get("sleep_tint_alpha", 26))
                hover_a = float(acrylic_cfg.get("hover_tint_alpha", 72))
                base_alpha = sleep_a + (hover_a - sleep_a) * t_hover
                cur_alpha = max(1, min(180, int(round(base_alpha * visibility))))
                abgr = (cur_alpha << 24) | (b << 16) | (g << 8) | r
                if self._last_abgr != abgr or self._last_mode != mode or self.degraded:
                    if self.degraded:
                        ex_style = user32.GetWindowLongPtrW(self.hwnd, -20)
                        if ex_style & WS_EX_LAYERED:
                            user32.SetWindowLongPtrW(self.hwnd, -20, ex_style & ~WS_EX_LAYERED)
                    ok = self._apply_blur_policy(accent_state, abgr)
                    if ok:
                        self._last_abgr = abgr
                        self._last_mode = mode
                        self.degraded = False
                    else:
                        use_dwm_blur = False

            if not use_dwm_blur:
                if not self.degraded:
                    self.logger.info("系统关闭透明效果或模糊接口不可用，伴生玻璃层平稳降级为清透浅白半透明底色")
                    self.degraded = True
                    self._last_abgr = None
                    self._last_mode = None
                base_fb = 48.0 + (82.0 - 48.0) * t_hover
                fb_alpha = max(1, min(180, int(round(base_fb * visibility))))
                if self._last_fallback_alpha != fb_alpha:
                    self._apply_fallback_alpha(fb_alpha)
                    self._last_fallback_alpha = fb_alpha

        # Z 序定位：动画期间仅做纯几何更新（SWP_NOZORDER | SWP_NOCOPYBITS）
        need_pos = force_zorder or (not self.visible) or (self._last_rect != rect) or (self._last_topmost != topmost)
        if need_pos:
            if is_animating and self.visible and not force_zorder and self._last_topmost == topmost:
                flags = SWP_NOACTIVATE | SWP_NOZORDER | 0x0100  # SWP_NOCOPYBITS
                user32.SetWindowPos(self.hwnd, None, x, y, w, h, flags)
            else:
                flags = SWP_NOACTIVATE | SWP_SHOWWINDOW | 0x0100
                if target_hwnd:
                    insert_after = target_hwnd
                else:
                    insert_after = ctypes.c_void_p(-1) if topmost else ctypes.c_void_p(-2)
                user32.SetWindowPos(self.hwnd, insert_after, x, y, w, h, flags)
                self._last_topmost = topmost
            self._last_rect = rect
            self.visible = True

    def raise_above_desktop(self, topmost: bool = False) -> None:
        if not self.hwnd or not self.visible:
            return
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, flags)
        if not topmost:
            user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, flags)

    def hide(self) -> None:
        if self.hwnd and self.visible:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self.visible = False

    def destroy(self) -> None:
        if self.hwnd:
            self._instances.pop(self.hwnd, None)
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
            self.visible = False


class AcrylicBackdropManager:
    """多设备伴生亚克力层管理器：按 device_key 独立维护实例，避免双机互相覆盖或争抢 Z 序。"""

    def __init__(self, logger):
        self.logger = logger
        self._items: dict = {}

    def get(self, device_key: str) -> Optional[AcrylicBackdropWindow]:
        return self._items.get(device_key)

    def get_or_create(self, device_key: str) -> AcrylicBackdropWindow:
        bd = self._items.get(device_key)
        if bd is None:
            bd = AcrylicBackdropWindow(self.logger, device_key=device_key)
            self._items[device_key] = bd
        return bd

    def hide(self, device_key: str) -> None:
        bd = self._items.get(device_key)
        if bd:
            bd.hide()

    def hide_all(self) -> None:
        for bd in self._items.values():
            bd.hide()

    def cleanup_inactive(self, active_keys) -> list:
        removed = []
        for dk in list(self._items.keys()):
            if dk not in active_keys:
                self._items.pop(dk).destroy()
                removed.append(dk)
        return removed

    def destroy_all(self) -> None:
        for dk in list(self._items.keys()):
            self._items.pop(dk).destroy()


class TriStateSwitchWindow:
    """
    同款清透亚克力“三态循环”单开关控制条（不抢焦点、无白边、圆角）：
    - 状态 0（默认）：自动收起（5 秒无操作缩回底边胶囊条） -> 极简空心小圆环 ○
    - 状态 1（仅固定）：固定展开但不置顶 -> 柔和实心小圆点 ●
    - 状态 2（固定且置顶）：HWND_TOPMOST 置顶且固定展开 -> 清亮小三角 ▲
    """

    _CLASS_NAME = "ScrcpyTriStateSwitchWindowClass_v51"
    _class_registered = False
    _wndproc_ref = None
    _instances: dict = {}

    def __init__(self, logger, device_key: str):
        self.logger = logger
        self.device_key = device_key
        self.hwnd: Optional[int] = None
        self.visible: bool = False
        self.pin_mode: int = 0  # 0=auto, 1=pin, 2=pin+topmost
        self._last_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_render_key: Optional[Tuple[int, int, int, int, int, int, int]] = None
        self._last_topmost: Optional[bool] = None
        self._ensure_window()

    @classmethod
    def _ensure_class_registered(cls) -> None:
        if cls._class_registered:
            return

        def _wndproc(hwnd, msg, wparam, lparam):
            inst = cls._instances.get(hwnd)
            if msg == WM_NCHITTEST:
                return 1  # HTCLIENT: 确保开关区域 100% 可被 WindowFromPoint 命中
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                rc = wintypes.RECT()
                user32.GetClientRect(hwnd, ctypes.byref(rc))
                if inst is not None:
                    inst._paint_symbol(hdc, rc.right - rc.left, rc.bottom - rc.top)
                else:
                    user32.FillRect(hdc, ctypes.byref(rc), gdi32.GetStockObject(4))
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_DESTROY:
                cls._instances.pop(hwnd, None)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        cls._wndproc_ref = WNDPROC(_wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = cls._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32649))  # IDC_HAND
        wc.hbrBackground = gdi32.GetStockObject(4)
        wc.lpszClassName = cls._CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))
        cls._class_registered = True

    def _render_layered(self, x: int, y: int, w: int, h: int, bg_r: int, bg_g: int, bg_b: int, bg_a: int) -> None:
        """
        使用 WS_EX_LAYERED + UpdateLayeredWindow 绘制 32 位预乘 ARGB 抗锯齿圆角胶囊与三态图标：
        彻底规避 Win11 DWM 小尺寸圆角九宫格阴影重叠造成的十字形暗痕，同时保证图标在所有版本下清晰显示。
        """
        if not self.hwnd or w <= 0 or h <= 0:
            return

        buf = bytearray(w * h * 4)
        cx = (w - 1) * 0.5
        cy = (h - 1) * 0.5
        rad = min(h * 0.5 - 0.5, 9.0)
        hx = max(0.0, w * 0.5 - rad - 0.5)
        hy = max(0.0, h * 0.5 - rad - 0.5)

        # 1. 抗锯齿圆角胶囊背景 + 极淡 1px 柔光描边
        for py in range(h):
            dy = abs(py - cy) - hy
            qy = dy if dy > 0.0 else 0.0
            row_off = py * w * 4
            for px in range(w):
                dx = abs(px - cx) - hx
                qx = dx if dx > 0.0 else 0.0
                # 圆角矩形有向距离场（内部 < 0，边缘 = 0）
                out_d = (qx * qx + qy * qy) ** 0.5
                in_d = min(max(dx, dy), 0.0)
                sdf = out_d + in_d - rad
                cov = max(0.0, min(1.0, 0.5 - sdf))
                if cov <= 0.0:
                    continue
                # 边缘 1px 极淡白色描边提亮轮廓
                border_w = max(0.0, min(1.0, 1.0 - abs(sdf + 0.6)))
                a_f = (bg_a / 255.0) * cov
                b_a_f = 0.22 * border_w * cov
                out_a = a_f + b_a_f * (1.0 - a_f)
                if out_a <= 0.0:
                    continue
                # 预乘合成（底色 + 白色描边）
                pm_r = (bg_r / 255.0) * a_f + 1.0 * b_a_f * (1.0 - a_f)
                pm_g = (bg_g / 255.0) * a_f + 1.0 * b_a_f * (1.0 - a_f)
                pm_b = (bg_b / 255.0) * a_f + 1.0 * b_a_f * (1.0 - a_f)
                idx = row_off + px * 4
                buf[idx] = max(0, min(255, int(round(pm_b * 255))))
                buf[idx + 1] = max(0, min(255, int(round(pm_g * 255))))
                buf[idx + 2] = max(0, min(255, int(round(pm_r * 255))))
                buf[idx + 3] = max(0, min(255, int(round(out_a * 255))))

        def _blend_icon_px(px: int, py: int, cr: int, cg: int, cb: int, cov: float) -> None:
            if cov <= 0.0 or px < 0 or py < 0 or px >= w or py >= h:
                return
            sa = max(0.0, min(1.0, cov))
            idx = (py * w + px) * 4
            db = buf[idx] / 255.0
            dg = buf[idx + 1] / 255.0
            dr = buf[idx + 2] / 255.0
            da = buf[idx + 3] / 255.0
            inv = 1.0 - sa
            out_b = (cb / 255.0) * sa + db * inv
            out_g = (cg / 255.0) * sa + dg * inv
            out_r = (cr / 255.0) * sa + dr * inv
            out_a = sa + da * inv
            buf[idx] = max(0, min(255, int(round(out_b * 255))))
            buf[idx + 1] = max(0, min(255, int(round(out_g * 255))))
            buf[idx + 2] = max(0, min(255, int(round(out_r * 255))))
            buf[idx + 3] = max(0, min(255, int(round(out_a * 255))))

        # 2. 叠加抗锯齿三态图标
        if self.pin_mode == 0:
            # 状态 0：清透空心小圆环 ○（自动收起）
            cr, cg, cb = 240, 248, 255
            r_mid = 5.0
            half_thick = 0.95
            for py in range(h):
                dy = py - cy
                if abs(dy) > r_mid + half_thick + 1.2:
                    continue
                for px in range(w):
                    dx = px - cx
                    if abs(dx) > r_mid + half_thick + 1.2:
                        continue
                    dist = abs((dx * dx + dy * dy) ** 0.5 - r_mid)
                    cov = max(0.0, min(1.0, (half_thick + 0.65 - dist) / 1.1))
                    if cov > 0.0:
                        _blend_icon_px(px, py, cr, cg, cb, cov)
        elif self.pin_mode == 1:
            # 状态 1：柔和实心圆点 ●（仅固定不置顶）
            cr, cg, cb = 96, 178, 255
            r_dot = 5.2
            for py in range(h):
                dy = py - cy
                if abs(dy) > r_dot + 1.2:
                    continue
                for px in range(w):
                    dx = px - cx
                    if abs(dx) > r_dot + 1.2:
                        continue
                    dist = (dx * dx + dy * dy) ** 0.5
                    cov = max(0.0, min(1.0, (r_dot + 0.55 - dist) / 1.1))
                    if cov > 0.0:
                        _blend_icon_px(px, py, cr, cg, cb, cov)
        else:
            # 状态 2：清亮向上小三角 ▲（固定且置顶），2x2 超采样抗锯齿
            cr, cg, cb = 255, 255, 255
            ax, ay = cx, cy - 5.6
            bx, by = cx - 6.0, cy + 4.8
            px2, py2 = cx + 6.0, cy + 4.8
            sub = (-0.25, 0.25)

            def _in_tri(tx: float, ty: float) -> bool:
                d1 = (tx - bx) * (ay - by) - (ax - bx) * (ty - by)
                d2 = (tx - px2) * (by - py2) - (bx - px2) * (ty - py2)
                d3 = (tx - ax) * (py2 - ay) - (px2 - ax) * (ty - ay)
                has_neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
                has_pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
                return not (has_neg and has_pos)

            y0 = max(0, int(ay) - 1)
            y1 = min(h, int(by) + 2)
            x0 = max(0, int(bx) - 1)
            x1 = min(w, int(px2) + 2)
            for py in range(y0, y1):
                for px in range(x0, x1):
                    hits = 0
                    for sy in sub:
                        for sx in sub:
                            if _in_tri(px + sx, py + sy):
                                hits += 1
                    if hits > 0:
                        _blend_icon_px(px, py, cr, cg, cb, hits / 4.0)

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0

        bits_ptr = ctypes.c_void_p()
        mem_dc = gdi32.CreateCompatibleDC(None)
        if not mem_dc:
            return
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            gdi32.DeleteDC(mem_dc)
            return
        old_bmp = gdi32.SelectObject(mem_dc, hbmp)
        ctypes.memmove(bits_ptr.value, bytes(buf), len(buf))

        pt_dst = wintypes.POINT(x, y)
        pt_src = wintypes.POINT(0, 0)
        sz = wintypes.SIZE(w, h)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        user32.UpdateLayeredWindow(
            self.hwnd,
            None,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(mem_dc)

    def _paint_symbol(self, hdc: int, w: int, h: int) -> None:
        return

    def _ensure_window(self) -> None:
        self._ensure_class_registered()
        hinst = kernel32.GetModuleHandleW(None)
        ex_style = WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED
        hwnd = user32.CreateWindowExW(
            ex_style,
            self._CLASS_NAME,
            "",
            WS_POPUP,
            0,
            0,
            44,
            26,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            self.logger.error("创建三态开关窗口失败 [%s]", self.device_key)
            return
        self.hwnd = hwnd
        self._instances[hwnd] = self
        # 禁用 DWM 系统圆角与边框，完全由 UpdateLayeredWindow 32 位 ARGB 绘制圆角胶囊，零九宫格阴影暗痕
        apply_dwm_rounded_corners(hwnd, False)
        apply_dwm_border_color(hwnd, DWMWA_COLOR_NONE)

    def sync(
        self,
        rect: Tuple[int, int, int, int],
        pin_mode: int,
        hovered: bool,
        acrylic_cfg: dict,
        topmost: bool,
        force_zorder: bool = False,
    ) -> None:
        if not self.hwnd:
            return
        self.pin_mode = pin_mode

        r, g, b = parse_hex_rgb(acrylic_cfg.get("tint_hex", "F4F9FF"), (244, 249, 255))
        base_a = 68 if pin_mode == 0 else (92 if pin_mode == 1 else 120)
        if hovered:
            base_a = min(168, base_a + 36)

        x, y, w, h = rect
        render_key = (w, h, pin_mode, r, g, b, base_a)
        need_pos = force_zorder or (not self.visible) or (self._last_rect != rect) or (self._last_topmost != topmost)
        if (self._last_render_key != render_key) or (self._last_rect != rect) or (not self.visible):
            self._render_layered(x, y, w, h, r, g, b, base_a)
            self._last_render_key = render_key

        if need_pos:
            if not self.visible or force_zorder:
                user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1), x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
                if not topmost:
                    user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            else:
                insert_after = ctypes.c_void_p(-1) if topmost else ctypes.c_void_p(-2)
                user32.SetWindowPos(self.hwnd, insert_after, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
            self._last_rect = rect
            self._last_topmost = topmost
            self.visible = True

    def raise_above_desktop(self, topmost: bool = False) -> None:
        if not self.hwnd or not self.visible:
            return
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, flags)
        if not topmost:
            user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, flags)

    def hide(self) -> None:
        if self.hwnd and self.visible:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self.visible = False

    def destroy(self) -> None:
        if self.hwnd:
            self._instances.pop(self.hwnd, None)
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
            self.visible = False


class TriStateSwitchManager:
    """多设备三态单开关管理器。"""

    def __init__(self, logger):
        self.logger = logger
        self._items: dict = {}

    def get(self, device_key: str) -> Optional[TriStateSwitchWindow]:
        return self._items.get(device_key)

    def get_or_create(self, device_key: str) -> TriStateSwitchWindow:
        sw = self._items.get(device_key)
        if sw is None:
            sw = TriStateSwitchWindow(self.logger, device_key)
            self._items[device_key] = sw
        return sw

    def hide(self, device_key: str) -> None:
        sw = self._items.get(device_key)
        if sw:
            sw.hide()

    def hide_all(self) -> None:
        for sw in self._items.values():
            sw.hide()

    def cleanup_inactive(self, active_keys) -> None:
        for dk in list(self._items.keys()):
            if dk not in active_keys:
                self._items.pop(dk).destroy()

    def destroy_all(self) -> None:
        for dk in list(self._items.keys()):
            self._items.pop(dk).destroy()


class AcrylicInputBarWindow:
    """
    高对比度浅底纯黑锐利大字 Win11 原生圆角浮窗卡片（PC 中文输入条）：
    - 彻底去除 GDI-on-Acrylic 全窗亚克力，根治文字发灰透底，确保小狼毫打字选词清晰锐利；
    - 采用 Win11 原生 DWMWCP_ROUND 圆角 + 柔和浅灰边线（高度 38-42px 无十字阴影伪影）；
    - 平时彻底隐藏；点击手机输入框（或中键兜底）时自动出现在点击坐标旁并获焦；
    - Enter 发送中文至手机后清空并自动隐藏（兼容小狼毫组词态）；Esc 清空并立即隐藏。
    """

    _CLASS_NAME = "ScrcpyAcrylicInputBarClass_v51"
    _class_registered = False
    _wndproc_ref = None
    _instances: dict = {}
    _edit_instances: dict = {}

    def __init__(
        self,
        logger,
        device_key: str,
        on_submit: Callable[[str, str], None],
        on_cancel: Callable[[str], None],
    ):
        self.logger = logger
        self.device_key = device_key
        self.on_submit = on_submit
        self.on_cancel = on_cancel
        self.hwnd: Optional[int] = None
        self.edit_hwnd: Optional[int] = None
        self.visible: bool = False
        self.shown_at: float = 0.0
        self._last_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_topmost: Optional[bool] = None
        self._orig_edit_proc = None
        self._edit_proc_ref = None
        self._font = None
        self._font_px: int = 20
        # 浅底纯黑锐利高对比度配色（#F8FAFC 背景 + #0F172A 纯黑文字 + #CBD5E1 柔和卡片边）
        self._card_bg_color = rgb_to_colorref(248, 250, 252)
        self._edit_fg_color = rgb_to_colorref(15, 23, 42)
        self._border_color = rgb_to_colorref(203, 213, 225)
        self._card_bg_brush = gdi32.CreateSolidBrush(self._card_bg_color)
        self._ensure_window()

    @classmethod
    def _ensure_class_registered(cls) -> None:
        if cls._class_registered:
            return

        def _wndproc(hwnd, msg, wparam, lparam):
            inst = cls._instances.get(hwnd)
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                rc = wintypes.RECT()
                user32.GetClientRect(hwnd, ctypes.byref(rc))
                brush = inst._card_bg_brush if inst else gdi32.GetStockObject(0)
                user32.FillRect(hdc, ctypes.byref(rc), brush)
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_SIZE and inst and inst.edit_hwnd:
                inst._layout_edit()
                return 0
            if msg == WM_SETFOCUS and inst and inst.edit_hwnd:
                user32.SetFocus(inst.edit_hwnd)
                return 0
            if msg == WM_CTLCOLOREDIT and inst:
                hdc = wintypes.HDC(wparam)
                gdi32.SetTextColor(hdc, inst._edit_fg_color)
                gdi32.SetBkColor(hdc, inst._card_bg_color)
                return inst._card_bg_brush
            if msg == WM_DESTROY:
                cls._instances.pop(hwnd, None)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        cls._wndproc_ref = WNDPROC(_wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = cls._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32513))  # IDC_IBEAM
        wc.hbrBackground = gdi32.CreateSolidBrush(rgb_to_colorref(248, 250, 252))
        wc.lpszClassName = cls._CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))
        cls._class_registered = True

    def _apply_font(self, font_px: int) -> None:
        font_px = max(14, min(28, int(font_px)))
        if self._font and self._font_px == font_px:
            return
        if self._font:
            gdi32.DeleteObject(self._font)
            self._font = None
        self._font_px = font_px
        self._font = gdi32.CreateFontW(
            -font_px, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI"
        )
        if self._font and self.edit_hwnd:
            user32.SendMessageW(self.edit_hwnd, WM_SETFONT, self._font, 1)

    def _ensure_window(self) -> None:
        self._ensure_class_registered()
        hinst = kernel32.GetModuleHandleW(None)
        # 故意不加 WS_EX_NOACTIVATE，允许点击/弹出后直接获焦调用小狼毫中文输入法
        hwnd = user32.CreateWindowExW(
            WS_EX_TOOLWINDOW,
            self._CLASS_NAME,
            "",
            WS_POPUP,
            0,
            0,
            360,
            42,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            self.logger.error("创建高对比度中文输入条失败 [%s]", self.device_key)
            return
        self.hwnd = hwnd
        self._instances[hwnd] = self

        # Win11 原生圆角卡片（不开启全窗亚克力，彻底避免 GDI Alpha 冲淡发灰）
        apply_dwm_rounded_corners(hwnd, True)
        apply_dwm_border_color(hwnd, self._border_color)

        edit_hwnd = user32.CreateWindowExW(
            0,
            "EDIT",
            "",
            WS_CHILD | WS_VISIBLE | ES_AUTOHSCROLL,
            12,
            8,
            336,
            26,
            hwnd,
            None,
            hinst,
            None,
        )
        if edit_hwnd:
            self.edit_hwnd = edit_hwnd
            self._edit_instances[edit_hwnd] = self
            self._apply_font(20)
            cue = ctypes.create_unicode_buffer("直接输入中文，回车发送 (Esc 关闭)")
            user32.SendMessageW(edit_hwnd, EM_SETCUEBANNER, 1, ctypes.addressof(cue))

            def _edit_wndproc(ehwnd, msg, wparam, lparam):
                if msg in (WM_KEYDOWN, WM_CHAR):
                    if wparam == VK_RETURN:
                        text = self.get_text().strip()
                        self.clear_text()
                        self.hide()
                        if text:
                            self.on_submit(self.device_key, text)
                        return 0
                    if wparam == VK_ESCAPE:
                        self.clear_text()
                        self.hide()
                        self.on_cancel(self.device_key)
                        return 0
                    if msg == WM_CHAR and wparam == 0x0A:
                        return 0
                return user32.CallWindowProcW(self._orig_edit_proc, ehwnd, msg, wparam, lparam)

            self._edit_proc_ref = WNDPROC(_edit_wndproc)
            proc_ptr = ctypes.cast(self._edit_proc_ref, ctypes.c_void_p).value
            self._orig_edit_proc = user32.SetWindowLongPtrW(edit_hwnd, GWLP_WNDPROC, proc_ptr)

    def _layout_edit(self) -> None:
        if not self.hwnd or not self.edit_hwnd:
            return
        rc = wintypes.RECT()
        user32.GetClientRect(self.hwnd, ctypes.byref(rc))
        cw = max(40, rc.right - rc.left)
        ch = max(24, rc.bottom - rc.top)
        pad_x = 12
        eh = min(ch - 8, max(22, self._font_px + 6))
        ey = max(4, (ch - eh) // 2)
        user32.MoveWindow(self.edit_hwnd, pad_x, ey, max(20, cw - pad_x * 2), eh, True)

    def get_text(self) -> str:
        if not self.edit_hwnd:
            return ""
        n = user32.GetWindowTextLengthW(self.edit_hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(self.edit_hwnd, buf, n + 1)
        return buf.value

    def clear_text(self) -> None:
        if self.edit_hwnd:
            user32.SetWindowTextW(self.edit_hwnd, "")

    def is_focused(self) -> bool:
        if not self.hwnd or not self.visible:
            return False
        fg = user32.GetForegroundWindow()
        if fg == self.hwnd or (self.edit_hwnd and fg == self.edit_hwnd):
            return True
        foc = user32.GetFocus()
        return bool(foc and (foc == self.hwnd or foc == self.edit_hwnd))

    def show_at(
        self,
        rect: Tuple[int, int, int, int],
        topmost: bool = False,
        focus: bool = True,
        font_px: int = 20,
    ) -> None:
        """在目标坐标弹出高对比度圆角卡片输入条并自动获焦（兼容显露桌面层级）。"""
        if not self.hwnd:
            return
        self._apply_font(font_px)
        x, y, w, h = rect
        user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1), x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
        if not topmost:
            user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        self._last_rect = rect
        self._last_topmost = topmost
        self.visible = True
        self.shown_at = time.monotonic()
        self._layout_edit()
        user32.InvalidateRect(self.hwnd, None, True)

        if focus:
            prev_fg = user32.GetForegroundWindow()
            cur_tid = kernel32.GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(prev_fg, None) if prev_fg else 0
            attached = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                user32.SetForegroundWindow(self.hwnd)
                if self.edit_hwnd:
                    user32.SetFocus(self.edit_hwnd)
            finally:
                if attached:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)

    def raise_above_desktop(self, topmost: bool = False) -> None:
        if not self.hwnd or not self.visible:
            return
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, flags)
        if not topmost:
            user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, flags)

    def hide(self) -> None:
        if self.hwnd and self.visible:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self.visible = False

    def destroy(self) -> None:
        if self.edit_hwnd:
            self._edit_instances.pop(self.edit_hwnd, None)
            self.edit_hwnd = None
        if self.hwnd:
            self._instances.pop(self.hwnd, None)
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
            self.visible = False
        if self._font:
            gdi32.DeleteObject(self._font)
            self._font = None
        if self._card_bg_brush:
            gdi32.DeleteObject(self._card_bg_brush)
            self._card_bg_brush = None


class AcrylicInputBarManager:
    """多设备高对比度圆角卡片 PC 中文输入条管理器。"""

    def __init__(
        self,
        logger,
        on_submit: Callable[[str, str], None],
        on_cancel: Callable[[str], None],
    ):
        self.logger = logger
        self.on_submit = on_submit
        self.on_cancel = on_cancel
        self._items: dict = {}

    def get(self, device_key: str) -> Optional[AcrylicInputBarWindow]:
        return self._items.get(device_key)

    def get_or_create(self, device_key: str) -> AcrylicInputBarWindow:
        bar = self._items.get(device_key)
        if bar is None:
            bar = AcrylicInputBarWindow(self.logger, device_key, self.on_submit, self.on_cancel)
            self._items[device_key] = bar
        return bar

    def hide(self, device_key: str) -> None:
        bar = self._items.get(device_key)
        if bar:
            bar.hide()

    def hide_all(self) -> None:
        for bar in self._items.values():
            bar.hide()

    def handle_key_message(self, msg_hwnd: int, vk: int) -> bool:
        """在主消息循环 PreTranslate 阶段处理输入条的 Enter/Esc，兼容小狼毫 IME（组词态为 VK_PROCESSKEY 不误触发）。"""
        for bar in self._items.values():
            if not bar.visible:
                continue
            if msg_hwnd == bar.hwnd or (bar.edit_hwnd and msg_hwnd == bar.edit_hwnd):
                if vk == VK_RETURN:
                    text = bar.get_text().strip()
                    bar.clear_text()
                    bar.hide()
                    if text:
                        bar.on_submit(bar.device_key, text)
                    return True
                if vk == VK_ESCAPE:
                    bar.clear_text()
                    bar.hide()
                    bar.on_cancel(bar.device_key)
                    return True
        return False

    def cleanup_inactive(self, active_keys) -> None:
        for dk in list(self._items.keys()):
            if dk not in active_keys:
                self._items.pop(dk).destroy()

    def destroy_all(self) -> None:
        for dk in list(self._items.keys()):
            self._items.pop(dk).destroy()


class BorderEditorWindow:
    """
    镂空原生边框编辑代理窗口：
    解决 SDL3 --window-borderless 在 WM_NCCALCSIZE 吞掉标题栏的问题。
    客户区使用色键镂空透出实时手机画面，外围提供标准 Windows 标题栏与四边缩放框。
    """

    _CLASS_NAME = "ScrcpyBorderEditorWindowClass_v51"
    _class_registered = False
    _wndproc_ref = None
    _instances: dict = {}

    def __init__(
        self,
        dev_key: str,
        title: str,
        hotkey_label: str,
        client_rect: Tuple[int, int, int, int],
        on_rect_changed: Callable[[str, int, int, int, int], None],
        on_closed: Callable[[str], None],
        aspect_ratio: Optional[float] = None,
    ):
        self.dev_key = dev_key
        self.on_rect_changed = on_rect_changed
        self.on_closed = on_closed
        self.aspect_ratio: Optional[float] = (
            float(aspect_ratio) if (aspect_ratio and aspect_ratio > 0.05) else None
        )
        self.hwnd: Optional[int] = None
        self._closing = False
        self._nc_w: int = 0
        self._nc_h: int = 0
        self._key_brush = gdi32.CreateSolidBrush(COLORKEY_MAGENTA)
        self._create(title, hotkey_label, client_rect)

    @classmethod
    def _ensure_class_registered(cls) -> None:
        if cls._class_registered:
            return

        def _wndproc(hwnd, msg, wparam, lparam):
            inst = cls._instances.get(hwnd)
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                rc = wintypes.RECT()
                user32.GetClientRect(hwnd, ctypes.byref(rc))
                if inst:
                    user32.FillRect(hdc, ctypes.byref(rc), inst._key_brush)
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_SIZING:
                if inst and not inst._closing and inst.aspect_ratio:
                    inst._enforce_sizing_aspect(int(wparam), lparam)
                res = user32.DefWindowProcW(hwnd, msg, wparam, lparam)
                if inst and not inst._closing:
                    inst._notify_client_rect()
                return res
            if msg in (WM_WINDOWPOSCHANGED, WM_MOVING):
                res = user32.DefWindowProcW(hwnd, msg, wparam, lparam)
                if inst and not inst._closing:
                    inst._notify_client_rect()
                return res
            if msg == WM_CLOSE:
                if inst and not inst._closing:
                    inst._closing = True
                    inst.on_closed(inst.dev_key)
                return 0
            if msg == WM_DESTROY:
                cls._instances.pop(hwnd, None)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        cls._wndproc_ref = WNDPROC(_wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = cls._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
        wc.hbrBackground = gdi32.CreateSolidBrush(COLORKEY_MAGENTA)
        wc.lpszClassName = cls._CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))
        cls._class_registered = True

    def _create(
        self, title: str, hotkey_label: str, client_rect: Tuple[int, int, int, int]
    ) -> None:
        self._ensure_class_registered()
        cx, cy, cw, ch = client_rect
        rc = wintypes.RECT(cx, cy, cx + cw, cy + ch)
        style = WS_OVERLAPPEDWINDOW | WS_VISIBLE
        ex_style = WS_EX_LAYERED
        user32.AdjustWindowRectEx(ctypes.byref(rc), style, False, ex_style)
        self._nc_w = (rc.right - rc.left) - cw
        self._nc_h = (rc.bottom - rc.top) - ch

        hinst = kernel32.GetModuleHandleW(None)
        caption = f"[微调模式 - 按 {hotkey_label} 保存] {title}"
        hwnd = user32.CreateWindowExW(
            ex_style,
            self._CLASS_NAME,
            caption,
            style,
            rc.left,
            rc.top,
            rc.right - rc.left,
            rc.bottom - rc.top,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            return
        self.hwnd = hwnd
        self._instances[hwnd] = self
        user32.SetLayeredWindowAttributes(hwnd, COLORKEY_MAGENTA, 0, LWA_COLORKEY)

    def _enforce_sizing_aspect(self, edge: int, lparam: int) -> None:
        """在 WM_SIZING 阶段强制锁定客户区宽高比，拖拽任意边或角均严格等比缩放。"""
        ratio = self.aspect_ratio
        if not ratio or ratio <= 0.05:
            return
        rc = ctypes.cast(lparam, ctypes.POINTER(wintypes.RECT)).contents
        cw = max(180, (rc.right - rc.left) - self._nc_w)
        ch = max(180, (rc.bottom - rc.top) - self._nc_h)

        # WMSZ_LEFT=1, RIGHT=2, TOP=3, TOPLEFT=4, TOPRIGHT=5, BOTTOM=6, BOTTOMLEFT=7, BOTTOMRIGHT=8
        if edge in (3, 6):  # 上边/下边：以高定宽
            new_ch = ch
            new_cw = max(180, int(round(new_ch * ratio)))
            if new_cw == 180:
                new_ch = max(180, int(round(new_cw / ratio)))
            rc.right = rc.left + new_cw + self._nc_w
            if edge == 3:
                rc.top = rc.bottom - (new_ch + self._nc_h)
            else:
                rc.bottom = rc.top + new_ch + self._nc_h
        else:  # 左边/右边/四角：以宽定高
            new_cw = cw
            new_ch = max(180, int(round(new_cw / ratio)))
            if new_ch == 180:
                new_cw = max(180, int(round(new_ch * ratio)))
            if edge in (1, 4, 7):
                rc.left = rc.right - (new_cw + self._nc_w)
            else:
                rc.right = rc.left + new_cw + self._nc_w
            if edge in (4, 5):
                rc.top = rc.bottom - (new_ch + self._nc_h)
            else:
                rc.bottom = rc.top + new_ch + self._nc_h
        user32.ShowWindow(hwnd, SW_SHOW)

    def _notify_client_rect(self) -> None:
        if not self.hwnd:
            return
        rc = wintypes.RECT()
        if not user32.GetClientRect(self.hwnd, ctypes.byref(rc)):
            return
        pt = wintypes.POINT(rc.left, rc.top)
        if not user32.ClientToScreen(self.hwnd, ctypes.byref(pt)):
            return
        cw = rc.right - rc.left
        ch = rc.bottom - rc.top
        if cw > 100 and ch > 100:
            self.on_rect_changed(self.dev_key, pt.x, pt.y, cw, ch)

    def destroy(self) -> None:
        self._closing = True
        if self.hwnd:
            self._instances.pop(self.hwnd, None)
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None

    def get_client_screen_rect(self) -> Optional[Tuple[int, int, int, int]]:
        if not self.hwnd:
            return None
        rc = wintypes.RECT()
        if not user32.GetClientRect(self.hwnd, ctypes.byref(rc)):
            return None
        pt = wintypes.POINT(rc.left, rc.top)
        if not user32.ClientToScreen(self.hwnd, ctypes.byref(pt)):
            return None
        return pt.x, pt.y, rc.right - rc.left, rc.bottom - rc.top
