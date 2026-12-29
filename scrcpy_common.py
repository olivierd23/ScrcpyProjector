# -*- coding: utf-8 -*-
"""公共工具模块：路径解析、配置读写、ADB 静默调用、互斥锁与运行时状态。"""

import ctypes
import json
import logging
import logging.handlers
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.dont_write_bytecode = True
# 使用 libusb 后端，避免 adb 37.0.4 默认 WinUSB 在 realme Q3 Pro (VID_22D9&PID_2769) 上触发 BOS Error 31 丢设备或卡 offline
os.environ.setdefault("ADB_LIBUSB", "1")

BASE_DIR = Path(__file__).resolve().parent
SCRCPY_EXE = BASE_DIR / "scrcpy.exe"
ADB_EXE = BASE_DIR / "adb.exe"
CONFIG_PATH = BASE_DIR / "scrcpy_config.json"

# 日志与易变运行时状态放在本机临时目录，避免污染 OneDrive 同步目录
RUNTIME_DIR = Path(tempfile.gettempdir()) / "scrcpy_suite"
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
RUNTIME_STATE_PATH = RUNTIME_DIR / "runtime_state.json"
LOG_PATH = RUNTIME_DIR / "scrcpy_suite.log"

CREATE_NO_WINDOW = 0x08000000
COMPUTER_NAME = os.environ.get("COMPUTERNAME") or socket.gethostname() or "DEFAULT"

_config_lock = threading.Lock()
_runtime_lock = threading.Lock()


def setup_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    handler = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=256 * 1024, backupCount=1, encoding="utf-8"
    )
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s] %(message)s")
    handler.setFormatter(fmt)
    logger.addHandler(handler)
    return logger


class SingleInstanceMutex:
    """基于 Win32 Named Mutex 的单实例互斥锁。"""

    ERROR_ALREADY_EXISTS = 183

    def __init__(self, mutex_name: str):
        self.mutex_name = mutex_name
        self.handle = None

    def acquire(self) -> bool:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.GetLastError.restype = ctypes.c_uint32

        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        if not handle:
            return False
        if kernel32.GetLastError() == self.ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self.handle = handle
        return True

    def release(self) -> None:
        if self.handle:
            ctypes.windll.kernel32.CloseHandle(self.handle)
            self.handle = None


def enable_per_monitor_dpi_aware() -> None:
    """启用 Per-Monitor DPI Aware V2，确保 Win32 坐标与 scrcpy v5.1 物理像素一致。"""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def load_config() -> Dict[str, Any]:
    with _config_lock:
        if not CONFIG_PATH.exists():
            return {"settings": {}, "devices": {}, "window_layouts": {}}
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"settings": {}, "devices": {}, "window_layouts": {}}


def save_config(cfg: Dict[str, Any]) -> None:
    with _config_lock:
        tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, CONFIG_PATH)


def is_valid_device_rect(cfg: Dict[str, Any], device_key: str, x: int, y: int, w: int, h: int) -> bool:
    """校验窗口坐标与尺寸是否符合该设备的横竖屏方向与合法宽高比，防止写入变形/正方形脏数据。"""
    if w < 180 or h < 180 or x < -10000 or y < -10000:
        return False
    dev_cfg = cfg.get("devices", {}).get(device_key, {})
    orient = str(dev_cfg.get("orientation", "")).strip().lower()
    ratio = w / max(1, h)
    if orient == "portrait" and w >= h:
        return False
    if orient == "landscape" and h >= w:
        return False
    a_min = float(dev_cfg.get("aspect_min", 0.25))
    a_max = float(dev_cfg.get("aspect_max", 4.0))
    return a_min <= ratio <= a_max


def get_window_rect_config(cfg: Dict[str, Any], device_key: str) -> Dict[str, int]:
    layouts = cfg.get("window_layouts", {})
    pc_layout = layouts.get(COMPUTER_NAME, {})
    default_rect = cfg.get("devices", {}).get(device_key, {}).get("default_rect", {})
    rect = pc_layout.get(device_key, default_rect)
    x = int(rect.get("x", 0))
    y = int(rect.get("y", 0))
    w = int(rect.get("w", 0))
    h = int(rect.get("h", 0))
    # 若保存的布局尺寸不符合设备方向/比例，自动回退到 default_rect
    if (w > 0 or h > 0) and not is_valid_device_rect(cfg, device_key, x, y, w, h):
        x = int(default_rect.get("x", 0))
        y = int(default_rect.get("y", 0))
        w = int(default_rect.get("w", 0))
        h = int(default_rect.get("h", 0))
    return {"x": x, "y": y, "w": w, "h": h}


def update_window_rect_config(device_key: str, x: int, y: int, w: int, h: int) -> bool:
    """按当前计算机名 + 设备标识保存物理像素位置和尺寸；非法变形尺寸或无变化时跳过写盘。"""
    with _config_lock:
        if not CONFIG_PATH.exists():
            return False
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            return False

        if not is_valid_device_rect(cfg, device_key, int(x), int(y), int(w), int(h)):
            return False

        layouts = cfg.setdefault("window_layouts", {})
        pc_layout = layouts.setdefault(COMPUTER_NAME, {})
        old = pc_layout.get(device_key)
        new_rect = {"x": int(x), "y": int(y), "w": int(w), "h": int(h)}
        if old == new_rect:
            return False

        pc_layout[device_key] = new_rect
        tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, CONFIG_PATH)
        return True


def read_runtime_state() -> Dict[str, Any]:
    with _runtime_lock:
        if not RUNTIME_STATE_PATH.exists():
            return {}
        try:
            with RUNTIME_STATE_PATH.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}


def set_runtime_device_state(device_key: str, data: Optional[Dict[str, Any]]) -> None:
    """写入或清除单个设备的当前运行态（active_serial、pid、title 等）。"""
    with _runtime_lock:
        state: Dict[str, Any] = {}
        if RUNTIME_STATE_PATH.exists():
            try:
                with RUNTIME_STATE_PATH.open("r", encoding="utf-8") as f:
                    state = json.load(f)
            except Exception:
                state = {}

        if data is None:
            state.pop(device_key, None)
        else:
            state[device_key] = data

        tmp_path = RUNTIME_STATE_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, RUNTIME_STATE_PATH)


def run_adb(args: List[str], timeout: float = 5.0) -> subprocess.CompletedProcess:
    cmd = [str(ADB_EXE)] + args
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


_ADB_DAEMON_ERROR_KEYWORDS = (
    "protocol fault",
    "connection reset",
    "cannot connect to daemon",
    "failed to check server version",
)


def is_adb_server_healthy(timeout: float = 4.0) -> bool:
    """检测本地 ADB daemon 是否处于协议层僵死状态。"""
    try:
        res = run_adb(["devices"], timeout=timeout)
    except Exception:
        return False
    if res.returncode == 0:
        return True
    err_text = f"{res.stdout}\n{res.stderr}".lower()
    return not any(kw in err_text for kw in _ADB_DAEMON_ERROR_KEYWORDS)


def heal_stuck_adb_server(logger: Optional[logging.Logger] = None) -> bool:
    """
    仅当当前没有任何活跃投屏会话时，重启协议层卡死的 ADB daemon，
    避免影响另一台正在运行的设备（如家里电脑的无线一加 13T）。
    """
    if read_runtime_state():
        if logger:
            logger.info("当前存在活跃投屏会话，跳过 ADB daemon 重启")
        return False
    if logger:
        logger.warning("检测到 ADB daemon 协议异常/僵死且无活跃投屏，自动执行 kill-server + start-server 自愈")
    try:
        run_adb(["kill-server"], timeout=5.0)
    except Exception:
        pass
    time.sleep(1.0)
    try:
        res = run_adb(["start-server"], timeout=10.0)
        ok = res.returncode == 0
        if logger:
            logger.info("ADB daemon 自愈重启完成: ok=%s", ok)
        return ok
    except Exception as exc:
        if logger:
            logger.warning("ADB daemon 自愈重启异常: %s", exc)
        return False


def list_adb_devices(timeout: float = 4.0) -> List[Dict[str, Any]]:
    """解析 adb devices -l 输出。"""
    try:
        res = run_adb(["devices", "-l"], timeout=timeout)
    except Exception:
        return []
    if res.returncode != 0:
        return []

    devices: List[Dict[str, Any]] = []
    for raw_line in res.stdout.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial = parts[0]
        state = parts[1]
        meta: Dict[str, str] = {}
        for token in parts[2:]:
            if ":" in token:
                k, v = token.split(":", 1)
                meta[k] = v
        devices.append(
            {
                "serial": serial,
                "state": state,
                "is_tcp": ":" in serial,
                "model": meta.get("model", ""),
                "product": meta.get("product", ""),
                "device": meta.get("device", ""),
            }
        )
    return devices


def is_tcp_reachable(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


_WAKEFULNESS_RE = re.compile(r"mWakefulness\s*=\s*(\w+)")
_INTERACTIVE_RE = re.compile(r"\b(?:mInteractive|isInteractive)\s*=\s*(true|false)", re.IGNORECASE)
_INPUT_SHOWN_RE = re.compile(r"\bmInputShown\s*=\s*(true|false)", re.IGNORECASE)
_WM_OVERRIDE_SIZE_RE = re.compile(r"Override\s+size:\s*(\d+)x(\d+)", re.IGNORECASE)
_WM_PHYSICAL_SIZE_RE = re.compile(r"Physical\s+size:\s*(\d+)x(\d+)", re.IGNORECASE)


def query_device_physical_size(serial: str, timeout: float = 3.0) -> Optional[tuple]:
    """通过 adb shell wm size 获取设备真实分辨率 (w, h)，优先 Override size，其次 Physical size。"""
    try:
        res = run_adb(["-s", serial, "shell", "wm", "size"], timeout=timeout)
    except Exception:
        return None
    if res.returncode != 0 or not res.stdout:
        return None
    for pat in (_WM_OVERRIDE_SIZE_RE, _WM_PHYSICAL_SIZE_RE):
        m = pat.search(res.stdout)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            if w > 0 and h > 0:
                return (w, h)
    return None


def query_device_locked(serial: str, timeout: float = 2.5) -> Optional[bool]:
    """
    通过 dumpsys window policy 查询设备是否处于锁屏状态（KeyguardServiceDelegate showing && !occluded）。
    返回: True(锁屏未解锁) / False(已解锁) / None(查询失败)
    """
    try:
        res = run_adb(["-s", serial, "shell", "dumpsys", "window", "policy"], timeout=timeout)
    except Exception:
        return None
    if res.returncode != 0 or not res.stdout:
        return None

    in_delegate = False
    showing: Optional[bool] = None
    occluded: Optional[bool] = None
    for raw in res.stdout.splitlines():
        line = raw.strip()
        if line.startswith("KeyguardServiceDelegate"):
            in_delegate = True
            continue
        if in_delegate:
            if line.startswith("showing="):
                showing = line.split("=", 1)[1].strip().lower() == "true"
            elif line.startswith("occluded="):
                occluded = line.split("=", 1)[1].strip().lower() == "true"
            elif showing is not None and occluded is not None:
                break
    if showing is not None:
        return bool(showing and not occluded)

    m = re.search(r"\bmShowingLockscreen\s*=\s*(true|false)", res.stdout, re.IGNORECASE)
    if m:
        return m.group(1).strip().lower() == "true"
    return None


def query_device_secure_screen(serial: str, timeout: float = 2.5) -> Optional[bool]:
    """
    通过 dumpsys window windows 检测当前是否存在可见的 FLAG_SECURE 窗口
    （如锁屏密码输入界面 Bouncer、密码管理器、银行 App 等会导致 scrcpy 黑屏的界面）。
    锁屏壁纸界面不带 SECURE，因此可正常显示锁屏壁纸供用户上滑。
    返回: True(存在可见 SECURE 窗口) / False(无) / None(查询失败)
    """
    try:
        res = run_adb(["-s", serial, "shell", "dumpsys", "window", "windows"], timeout=timeout)
    except Exception:
        return None
    if res.returncode != 0 or not res.stdout:
        return None

    in_win = False
    has_secure = False
    is_visible = False
    for raw in res.stdout.splitlines():
        line = raw.strip()
        if line.startswith("Window #"):
            if in_win and has_secure and is_visible:
                return True
            in_win = True
            has_secure = False
            is_visible = False
            continue
        if not in_win:
            continue
        if line.startswith("fl=") and re.search(r"\bSECURE\b", line):
            has_secure = True
        elif line == "isVisible=true":
            is_visible = True
    if in_win and has_secure and is_visible:
        return True
    return False


def query_device_ime_shown(serial: str, timeout: float = 2.5) -> Optional[bool]:
    """
    通过 dumpsys input_method 精准查询手机当前是否处于软键盘/输入法激活输入态。
    实测 OnePlus 13T (Android 17) 与 realme Q3 Pro (Android 13) 均以 mInputShown 为准
    （Android 17 上 mIsInputViewShown 在未弹出键盘时也可能滞留为 true，故严禁误用）。
    """
    try:
        res = run_adb(["-s", serial, "shell", "dumpsys", "input_method"], timeout=timeout)
    except Exception:
        return None
    if res.returncode != 0 or not res.stdout:
        return None
    m = _INPUT_SHOWN_RE.search(res.stdout)
    if m:
        return m.group(1).strip().lower() == "true"
    return None


def query_device_awake(serial: str, timeout: float = 3.0) -> Optional[bool]:
    """
    通过 dumpsys power 查询手机真实的系统唤醒交互状态。
    严禁使用物理屏幕亮灭（Display Power state=OFF）判断，以免与 --turn-screen-off 冲突。
    返回: True(唤醒) / False(休眠未唤醒) / None(查询失败)
    """
    try:
        res = run_adb(["-s", serial, "shell", "dumpsys", "power"], timeout=timeout)
    except Exception:
        return None
    if res.returncode != 0 or not res.stdout:
        return None

    m = _WAKEFULNESS_RE.search(res.stdout)
    if m:
        val = m.group(1).strip().lower()
        if val == "awake":
            return True
        if val in ("asleep", "dozing", "dreaming"):
            return False

    m2 = _INTERACTIVE_RE.search(res.stdout)
    if m2:
        return m2.group(1).strip().lower() == "true"

    return None


def query_physical_display_power_mode(serial: str, timeout: float = 3.0) -> Optional[str]:
    """
    通过 dumpsys SurfaceFlinger 精准查询物理主屏的 powerMode（严格排除 scrcpy 虚拟屏）。
    返回: "On" / "Off" / "Doze" / ... 或 None(查询失败)
    """
    try:
        res = run_adb(["-s", serial, "shell", "dumpsys", "SurfaceFlinger"], timeout=timeout)
    except Exception:
        return None
    if res.returncode != 0 or not res.stdout:
        return None
    lines = res.stdout.splitlines()
    for i, ln in enumerate(lines):
        if "powerMode=" not in ln:
            continue
        ctx = "\n".join(lines[max(0, i - 4) : i + 1])
        if "Virtual Display" in ctx or 'name="scrcpy"' in ctx:
            continue
        m = re.search(r"powerMode\s*=\s*(\w+)", ln)
        if m:
            return m.group(1).strip()
    return None


def send_device_wakeup(serial: str, timeout: float = 3.0) -> bool:
    """
    向设备发送仅唤醒不关屏的 KEYCODE_WAKEUP (224)，避免使用 KEYCODE_POWER (26) 误熄屏。
    """
    try:
        res = run_adb(["-s", serial, "shell", "input", "keyevent", "224"], timeout=timeout)
        return res.returncode == 0
    except Exception:
        return False


def find_pythonw() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return str(exe)
    candidate = exe.with_name("pythonw.exe")
    if candidate.exists():
        return str(candidate)
    return "pythonw.exe"


def wait_until(predicate, timeout: float, interval: float = 0.4) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False
