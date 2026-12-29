# -*- coding: utf-8 -*-
"""
纯 Python 3.12 标准库实现的 scrcpy v5.1 独立 UHID 键盘控制侧车（动态热插拔）。

设计目标：
- 主 scrcpy.exe 使用 --keyboard=disabled，只负责视频流与鼠标触控，绝不常驻虚拟物理键盘；
- 侧车复用同目录 scrcpy-server，以 video=false audio=false control=true 启动独立纯控制通道；
- 当投屏窗口展开且获得前台焦点时，发送 UHID_CREATE 挂载虚拟键盘，拦截按键发送 UHID_INPUT；
- 当胶囊收起、窗口失焦或守护进程退出时，先发全 0 释放报文防卡键，再立刻发 UHID_DESTROY 热拔出，
  让手机端恢复纯触屏输入（cyime 等输入法直接弹出触屏软键盘），且全程零剪贴板触碰。
"""

import logging
import os
import secrets
import socket
import struct
import subprocess
import threading
import time
from typing import Dict, List, Optional, Tuple

from scrcpy_common import ADB_EXE, BASE_DIR, CREATE_NO_WINDOW, run_adb

SCRCPY_SERVER_PATH = BASE_DIR / "scrcpy-server"
SCRCPY_SERVER_VERSION = "5.1"
DEVICE_SERVER_PATH = "/data/local/tmp/scrcpy-server.jar"

# 已从 scrcpy-server v5.1 classes.dex ControlMessage 精确核对的消息类型编号
SC_CONTROL_MSG_TYPE_UHID_CREATE = 12
SC_CONTROL_MSG_TYPE_UHID_INPUT = 13
SC_CONTROL_MSG_TYPE_UHID_DESTROY = 14

UHID_KEYBOARD_ID = 1

# 标准 USB HID Boot Keyboard Report Descriptor（8 字节报告：modifier + reserved + 6 keys）
HID_KEYBOARD_REPORT_DESC = bytes([
    0x05, 0x01,  # Usage Page (Generic Desktop)
    0x09, 0x06,  # Usage (Keyboard)
    0xA1, 0x01,  # Collection (Application)
    0x05, 0x07,  #   Usage Page (Key Codes)
    0x19, 0xE0,  #   Usage Minimum (224: Left Control)
    0x29, 0xE7,  #   Usage Maximum (231: Right GUI)
    0x15, 0x00,  #   Logical Minimum (0)
    0x25, 0x01,  #   Logical Maximum (1)
    0x75, 0x01,  #   Report Size (1)
    0x95, 0x08,  #   Report Count (8)
    0x81, 0x02,  #   Input (Data, Variable, Absolute) - Modifier byte
    0x95, 0x01,  #   Report Count (1)
    0x75, 0x08,  #   Report Size (8)
    0x81, 0x01,  #   Input (Constant) - Reserved byte
    0x95, 0x05,  #   Report Count (5)
    0x75, 0x01,  #   Report Size (1)
    0x05, 0x08,  #   Usage Page (LEDs)
    0x19, 0x01,  #   Usage Minimum (1)
    0x29, 0x05,  #   Usage Maximum (5)
    0x91, 0x02,  #   Output (Data, Variable, Absolute) - LED report
    0x95, 0x01,  #   Report Count (1)
    0x75, 0x03,  #   Report Size (3)
    0x91, 0x01,  #   Output (Constant) - LED report padding
    0x95, 0x06,  #   Report Count (6)
    0x75, 0x08,  #   Report Size (8)
    0x15, 0x00,  #   Logical Minimum (0)
    0x25, 0x65,  #   Logical Maximum (101)
    0x05, 0x07,  #   Usage Page (Key Codes)
    0x19, 0x00,  #   Usage Minimum (0)
    0x29, 0x65,  #   Usage Maximum (101)
    0x81, 0x00,  #   Input (Data, Array) - Key arrays (6 bytes)
    0xC0,        # End Collection
])

# Windows 修饰键 VK -> USB HID Modifier 位掩码
VK_TO_HID_MODIFIER: Dict[int, int] = {
    0xA2: 0x01,  # VK_LCONTROL -> Left Ctrl
    0x11: 0x01,  # VK_CONTROL  -> Left Ctrl (兜底)
    0xA0: 0x02,  # VK_LSHIFT   -> Left Shift
    0x10: 0x02,  # VK_SHIFT    -> Left Shift (兜底)
    0xA4: 0x04,  # VK_LMENU    -> Left Alt
    0x12: 0x04,  # VK_MENU     -> Left Alt (兜底)
    0x5B: 0x08,  # VK_LWIN     -> Left GUI
    0xA3: 0x10,  # VK_RCONTROL -> Right Ctrl
    0xA1: 0x20,  # VK_RSHIFT   -> Right Shift
    0xA5: 0x40,  # VK_RMENU    -> Right Alt
    0x5C: 0x80,  # VK_RWIN     -> Right GUI
}

# Windows 虚拟键码 (VK) -> USB HID Usage ID
VK_TO_HID_USAGE: Dict[int, int] = {
    # 字母 A-Z (0x41..0x5A -> 0x04..0x1D)
    **{0x41 + i: 0x04 + i for i in range(26)},
    # 主键盘数字 1-9, 0
    0x31: 0x1E, 0x32: 0x1F, 0x33: 0x20, 0x34: 0x21, 0x35: 0x22,
    0x36: 0x23, 0x37: 0x24, 0x38: 0x25, 0x39: 0x26, 0x30: 0x27,
    # 常用控制键
    0x0D: 0x28,  # VK_RETURN (主回车；扩展键 E0 时为小键盘回车 0x58)
    0x1B: 0x29,  # VK_ESCAPE
    0x08: 0x2A,  # VK_BACK
    0x09: 0x2B,  # VK_TAB
    0x20: 0x2C,  # VK_SPACE
    # 标点符号
    0xBD: 0x2D,  # VK_OEM_MINUS (- _)
    0xBB: 0x2E,  # VK_OEM_PLUS (= +)
    0xDB: 0x2F,  # VK_OEM_4 ([ {)
    0xDD: 0x30,  # VK_OEM_6 (] })
    0xDC: 0x31,  # VK_OEM_5 (\ |)
    0xBA: 0x33,  # VK_OEM_1 (; :)
    0xDE: 0x34,  # VK_OEM_7 (' ")
    0xC0: 0x35,  # VK_OEM_3 (` ~)
    0xBC: 0x36,  # VK_OEM_COMMA (, <)
    0xBE: 0x37,  # VK_OEM_PERIOD (. >)
    0xBF: 0x38,  # VK_OEM_2 (/ ?)
    # 功能键与锁定键
    0x14: 0x39,  # VK_CAPITAL (CapsLock)
    0x70: 0x3A, 0x71: 0x3B, 0x72: 0x3C, 0x73: 0x3D,  # F1-F4
    0x74: 0x3E, 0x75: 0x3F, 0x76: 0x40, 0x77: 0x41,  # F5-F8
    0x78: 0x42, 0x79: 0x43, 0x7A: 0x44, 0x7B: 0x45,  # F9-F12
    0x2C: 0x46,  # VK_SNAPSHOT (PrintScreen)
    0x91: 0x47,  # VK_SCROLL (ScrollLock)
    0x13: 0x48,  # VK_PAUSE
    # 导航与方向键
    0x2D: 0x49,  # VK_INSERT
    0x24: 0x4A,  # VK_HOME
    0x21: 0x4B,  # VK_PRIOR (PageUp)
    0x2E: 0x4C,  # VK_DELETE
    0x23: 0x4D,  # VK_END
    0x22: 0x4E,  # VK_NEXT (PageDown)
    0x27: 0x4F,  # VK_RIGHT
    0x25: 0x50,  # VK_LEFT
    0x28: 0x51,  # VK_DOWN
    0x26: 0x52,  # VK_UP
    # 小键盘
    0x90: 0x53,  # VK_NUMLOCK
    0x6F: 0x54,  # VK_DIVIDE (Keypad /)
    0x6A: 0x55,  # VK_MULTIPLY (Keypad *)
    0x6D: 0x56,  # VK_SUBTRACT (Keypad -)
    0x6B: 0x57,  # VK_ADD (Keypad +)
    0x61: 0x59, 0x62: 0x5A, 0x63: 0x5B,  # Numpad 1-3
    0x64: 0x5C, 0x65: 0x5D, 0x66: 0x5E,  # Numpad 4-6
    0x67: 0x5F, 0x68: 0x60, 0x69: 0x61,  # Numpad 7-9
    0x60: 0x62,  # Numpad 0
    0x6E: 0x63,  # VK_DECIMAL (Keypad .)
    0x5D: 0x65,  # VK_APPS (Menu)
}


def map_vk_to_hid(vk: int, scan: int, is_extended: bool) -> Tuple[int, int]:
    """
    将 Windows 低级键盘钩子事件 (vk, scan, is_extended) 映射为 (modifier_mask, usage_id)。
    返回 (mod_bit, 0) 表示修饰键，(0, usage_id) 表示普通键，(0, 0) 表示未映射。
    """
    # 区分左右 Ctrl/Alt（部分键盘驱动上报通用 VK_CONTROL/VK_MENU）
    if vk == 0x11:
        return (0x10 if is_extended else 0x01, 0)
    if vk == 0x12:
        return (0x40 if is_extended else 0x04, 0)
    if vk == 0x10:
        return (0x20 if scan == 0x36 else 0x02, 0)

    mod = VK_TO_HID_MODIFIER.get(vk, 0)
    if mod:
        return (mod, 0)

    # 扩展回车（E0 + 0x0D）映射为小键盘回车
    if vk == 0x0D and is_extended:
        return (0, 0x58)

    usage = VK_TO_HID_USAGE.get(vk, 0)
    return (0, usage)


def build_uhid_create_packet(
    uhid_id: int = UHID_KEYBOARD_ID,
    name: str = "scrcpy-uhid",
    vendor_id: int = 0x0000,
    product_id: int = 0x0000,
    report_desc: bytes = HID_KEYBOARD_REPORT_DESC,
) -> bytes:
    """构造 scrcpy v5.1 SC_CONTROL_MSG_TYPE_UHID_CREATE (12) 控制报文。"""
    name_bytes = name.encode("utf-8")[:127]
    return (
        struct.pack(
            ">BHHHB",
            SC_CONTROL_MSG_TYPE_UHID_CREATE,
            uhid_id,
            vendor_id,
            product_id,
            len(name_bytes),
        )
        + name_bytes
        + struct.pack(">H", len(report_desc))
        + report_desc
    )


def build_uhid_input_packet(report: bytes, uhid_id: int = UHID_KEYBOARD_ID) -> bytes:
    """构造 scrcpy v5.1 SC_CONTROL_MSG_TYPE_UHID_INPUT (13) 控制报文。"""
    return struct.pack(">BHH", SC_CONTROL_MSG_TYPE_UHID_INPUT, uhid_id, len(report)) + report


def build_uhid_destroy_packet(uhid_id: int = UHID_KEYBOARD_ID) -> bytes:
    """构造 scrcpy v5.1 SC_CONTROL_MSG_TYPE_UHID_DESTROY (14) 控制报文。"""
    return struct.pack(">BH", SC_CONTROL_MSG_TYPE_UHID_DESTROY, uhid_id)


class UhidSidecarSession:
    """单台设备的独立 scrcpy-server 纯控制侧车会话（支持热挂载/热拔出 UHID 键盘）。"""

    def __init__(self, dev_key: str, serial: str, logger: logging.Logger):
        self.dev_key = dev_key
        self.serial = serial
        self.logger = logger

        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._sock: Optional[socket.socket] = None
        self._local_port: Optional[int] = None
        self._socket_name: Optional[str] = None
        self._mounted: bool = False
        self._connecting: bool = False
        self._last_connect_fail_ts: float = 0.0

        # 当前按键状态（8 字节 HID 报告状态机）
        self._modifiers: int = 0
        self._pressed_keys: List[int] = []

    @property
    def is_mounted(self) -> bool:
        with self._lock:
            return self._mounted and self._sock is not None

    def _cleanup_transport_locked(self) -> None:
        self._mounted = False
        self._modifiers = 0
        self._pressed_keys.clear()
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._local_port is not None:
            try:
                run_adb(["-s", self.serial, "forward", "--remove", f"tcp:{self._local_port}"], timeout=2.5)
            except Exception:
                pass
            self._local_port = None
        self._socket_name = None

    def _connect_locked(self) -> bool:
        if self._sock is not None and self._proc is not None and self._proc.poll() is None:
            return True

        now = time.monotonic()
        if now - self._last_connect_fail_ts < 2.0:
            return False

        self._cleanup_transport_locked()
        if not SCRCPY_SERVER_PATH.exists():
            self.logger.error("未找到 scrcpy-server: %s", SCRCPY_SERVER_PATH)
            self._last_connect_fail_ts = time.monotonic()
            return False

        # 1. 推送 scrcpy-server 到手机临时目录
        try:
            push_res = run_adb(
                ["-s", self.serial, "push", str(SCRCPY_SERVER_PATH), DEVICE_SERVER_PATH],
                timeout=8.0,
            )
            if push_res.returncode != 0:
                self.logger.warning(
                    "UHID 侧车推送 scrcpy-server 失败 [%s]: %s",
                    self.dev_key,
                    (push_res.stderr or push_res.stdout).strip(),
                )
                self._last_connect_fail_ts = time.monotonic()
                return False
        except Exception as exc:
            self.logger.warning("UHID 侧车推送 scrcpy-server 异常 [%s]: %s", self.dev_key, exc)
            self._last_connect_fail_ts = time.monotonic()
            return False

        # 2. 生成独立 scid 与 adb forward 端口
        scid = secrets.randbits(31)
        scid_hex = f"{scid:08x}"
        socket_name = f"scrcpy_{scid_hex}"
        try:
            fwd_res = run_adb(
                ["-s", self.serial, "forward", "tcp:0", f"localabstract:{socket_name}"],
                timeout=4.0,
            )
            if fwd_res.returncode != 0:
                self.logger.warning(
                    "UHID 侧车 adb forward 失败 [%s]: %s",
                    self.dev_key,
                    (fwd_res.stderr or fwd_res.stdout).strip(),
                )
                self._last_connect_fail_ts = time.monotonic()
                return False
            local_port = int(fwd_res.stdout.strip().splitlines()[-1].strip())
        except Exception as exc:
            self.logger.warning("UHID 侧车 adb forward 异常 [%s]: %s", self.dev_key, exc)
            self._last_connect_fail_ts = time.monotonic()
            return False

        self._local_port = local_port
        self._socket_name = socket_name

        # 3. 启动纯控制通道 scrcpy-server（无视频、无音频、不碰剪贴板、不主动亮屏）
        server_cmd = (
            f"CLASSPATH={DEVICE_SERVER_PATH} app_process / com.genymobile.scrcpy.Server "
            f"{SCRCPY_SERVER_VERSION} "
            f"scid={scid_hex} "
            f"tunnel_forward=true "
            f"video=false "
            f"audio=false "
            f"control=true "
            f"send_device_meta=false "
            f"send_frame_meta=false "
            f"send_codec_meta=false "
            f"send_dummy_byte=true "
            f"clipboard_autosync=false "
            f"power_on=false "
            f"cleanup=false"
        )
        try:
            proc = subprocess.Popen(
                [str(ADB_EXE), "-s", self.serial, "shell", server_cmd],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW,
            )
            self._proc = proc
        except Exception as exc:
            self.logger.warning("UHID 侧车拉起 app_process 失败 [%s]: %s", self.dev_key, exc)
            self._cleanup_transport_locked()
            self._last_connect_fail_ts = time.monotonic()
            return False

        # 后台静默消费 stdout，避免管道阻塞
        def _drain() -> None:
            if not proc.stdout:
                return
            try:
                for _ in proc.stdout:
                    pass
            except Exception:
                pass

        threading.Thread(target=_drain, daemon=True).start()

        # 4. 轮询连接本地转发端口并读取 1 字节 dummy byte 确认握手完成
        deadline = time.monotonic() + 5.0
        sock: Optional[socket.socket] = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.8)
            try:
                s.connect(("127.0.0.1", local_port))
                dummy = s.recv(1)
                if len(dummy) == 1:
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    s.settimeout(2.0)
                    sock = s
                    break
                s.close()
            except Exception:
                try:
                    s.close()
                except Exception:
                    pass
                time.sleep(0.12)

        if sock is None:
            self.logger.warning("UHID 侧车控制通道握手超时 [%s](%s)", self.dev_key, self.serial)
            self._cleanup_transport_locked()
            self._last_connect_fail_ts = time.monotonic()
            return False

        self._sock = sock
        self.logger.info(
            "UHID 侧车控制通道已就绪 [%s](%s) port=%d scid=%s",
            self.dev_key,
            self.serial,
            local_port,
            scid_hex,
        )
        return True

    def _send_packet_locked(self, data: bytes) -> bool:
        if self._sock is None:
            return False
        try:
            self._sock.sendall(data)
            return True
        except Exception as exc:
            self.logger.warning("UHID 侧车发送报文失败 [%s]: %s", self.dev_key, exc)
            self._cleanup_transport_locked()
            return False

    def mount(self) -> bool:
        """热挂载虚拟 UHID 键盘（幂等）。"""
        with self._lock:
            if self._mounted and self._sock is not None:
                return True
            if not self._connect_locked():
                return False
            self._modifiers = 0
            self._pressed_keys.clear()
            pkt = build_uhid_create_packet(uhid_id=UHID_KEYBOARD_ID, name="scrcpy-uhid")
            if self._send_packet_locked(pkt):
                self._mounted = True
                self.logger.info("UHID 虚拟键盘已热挂载 [%s](%s)", self.dev_key, self.serial)
                return True
            return False

    def release_all_keys(self) -> None:
        """发送全 0 释放报文，防止失焦或热拔出时卡键。"""
        with self._lock:
            if not self._mounted or self._sock is None:
                self._modifiers = 0
                self._pressed_keys.clear()
                return
            self._modifiers = 0
            self._pressed_keys.clear()
            self._send_packet_locked(build_uhid_input_packet(bytes(8), uhid_id=UHID_KEYBOARD_ID))

    def unmount(self) -> None:
        """先发全 0 释放报文防卡键，再发送 UHID_DESTROY 热拔出虚拟键盘（幂等）。"""
        with self._lock:
            if not self._mounted:
                return
            self._modifiers = 0
            self._pressed_keys.clear()
            if self._sock is not None:
                self._send_packet_locked(build_uhid_input_packet(bytes(8), uhid_id=UHID_KEYBOARD_ID))
                self._send_packet_locked(build_uhid_destroy_packet(uhid_id=UHID_KEYBOARD_ID))
            self._mounted = False
            self.logger.info("UHID 虚拟键盘已热拔出 [%s](%s)", self.dev_key, self.serial)

    def send_key(self, vk: int, scan: int, is_extended: bool, is_up: bool) -> bool:
        """将单个 Windows 按键事件转为 8 字节 HID 报告并发送 UHID_INPUT。"""
        mod_bit, usage = map_vk_to_hid(vk, scan, is_extended)
        if not mod_bit and not usage:
            return False

        with self._lock:
            if not self._mounted or self._sock is None:
                return False

            if mod_bit:
                if is_up:
                    self._modifiers &= ~mod_bit
                else:
                    self._modifiers |= mod_bit
            elif usage:
                if is_up:
                    if usage in self._pressed_keys:
                        self._pressed_keys.remove(usage)
                else:
                    if usage not in self._pressed_keys:
                        if len(self._pressed_keys) >= 6:
                            self._pressed_keys.pop(0)
                        self._pressed_keys.append(usage)

            report = bytearray(8)
            report[0] = self._modifiers & 0xFF
            report[1] = 0x00
            for i, k in enumerate(self._pressed_keys[:6]):
                report[2 + i] = k & 0xFF
            return self._send_packet_locked(build_uhid_input_packet(bytes(report), uhid_id=UHID_KEYBOARD_ID))

    def close(self) -> None:
        with self._lock:
            self.unmount()
            self._cleanup_transport_locked()


class UhidSidecarManager:
    """多设备 UHID 侧车管理器：所有挂载/拔出操作均异步执行，绝不阻塞 UI 主线程。"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger
        self._lock = threading.RLock()
        self._sessions: Dict[str, UhidSidecarSession] = {}
        self._desired_mounted: Dict[str, bool] = {}

    def _get_or_create_session(self, dev_key: str, serial: str) -> UhidSidecarSession:
        with self._lock:
            sess = self._sessions.get(dev_key)
            if sess is not None and sess.serial == serial:
                return sess
            if sess is not None:
                try:
                    sess.close()
                except Exception:
                    pass
            sess = UhidSidecarSession(dev_key, serial, self.logger)
            self._sessions[dev_key] = sess
            return sess

    def is_mounted(self, dev_key: str) -> bool:
        with self._lock:
            sess = self._sessions.get(dev_key)
            return bool(sess and sess.is_mounted)

    def ensure_mounted_async(self, dev_key: str, serial: str) -> None:
        if not serial:
            return
        with self._lock:
            self._desired_mounted[dev_key] = True
            sess = self._sessions.get(dev_key)
            if sess is not None and sess.serial == serial and sess.is_mounted:
                return

        def _worker() -> None:
            sess_local = self._get_or_create_session(dev_key, serial)
            with self._lock:
                if not self._desired_mounted.get(dev_key, False):
                    return
            sess_local.mount()
            # 挂载期间如果状态已变为收起/失焦，立刻补发拔出
            with self._lock:
                if not self._desired_mounted.get(dev_key, False):
                    sess_local.unmount()

        threading.Thread(target=_worker, daemon=True).start()

    def ensure_unmounted_async(self, dev_key: str) -> None:
        with self._lock:
            self._desired_mounted[dev_key] = False
            sess = self._sessions.get(dev_key)
            if sess is None or not sess.is_mounted:
                return

        def _worker() -> None:
            sess.unmount()

        threading.Thread(target=_worker, daemon=True).start()

    def send_key(self, dev_key: str, vk: int, scan: int, is_extended: bool, is_up: bool) -> bool:
        with self._lock:
            sess = self._sessions.get(dev_key)
        if sess is None or not sess.is_mounted:
            return False
        return sess.send_key(vk, scan, is_extended, is_up)

    def close_device(self, dev_key: str) -> None:
        with self._lock:
            self._desired_mounted.pop(dev_key, None)
            sess = self._sessions.pop(dev_key, None)
        if sess is not None:
            threading.Thread(target=sess.close, daemon=True).start()

    def close_all(self) -> None:
        with self._lock:
            self._desired_mounted.clear()
            sessions = list(self._sessions.values())
            self._sessions.clear()
        threads: List[threading.Thread] = []
        for s in sessions:
            t = threading.Thread(target=s.close, daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join(timeout=1.5)
