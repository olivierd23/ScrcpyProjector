# -*- coding: utf-8 -*-
"""
scrcpy v5.1 多机统一启动与断线永续等待管理器（无黑框常驻）
支持场景：
- --profile home : 家里电脑（realme Q3 Pro 有线 + 一加 13T 无线 192.168.3.239:5555）
- --profile work : 工作电脑（一加 13T 有线，插线后自动静默开启 5555 无线调试端口）
"""

import argparse
import ctypes
from ctypes import wintypes
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

from scrcpy_common import (
    BASE_DIR,
    COMPUTER_NAME,
    CREATE_NO_WINDOW,
    SCRCPY_EXE,
    SingleInstanceMutex,
    find_pythonw,
    get_window_rect_config,
    heal_stuck_adb_server,
    is_adb_server_healthy,
    is_tcp_reachable,
    list_adb_devices,
    load_config,
    run_adb,
    set_runtime_device_state,
    setup_logger,
    wait_until,
)

logger = setup_logger("manager")


def ensure_guard_running() -> None:
    """自动确保桌面守护进程已启动（由守护进程自身单实例互斥锁防止重复多开）。"""
    guard_script = BASE_DIR / "scrcpy_guard.py"
    if not guard_script.exists():
        logger.error("未找到桌面守护脚本: %s", guard_script)
        return
    pythonw = find_pythonw()
    try:
        subprocess.Popen(
            [pythonw, "-B", str(guard_script)],
            cwd=str(BASE_DIR),
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        logger.error("拉起桌面守护进程失败: %s", exc)


def match_usb_device(
    device_key: str, dev_cfg: Dict[str, Any], all_devices: List[Dict[str, Any]]
) -> Optional[str]:
    """
    严格匹配目标手机的 USB 序列号（仅匹配非 TCP/IP 的在线 USB 设备），
    彻底避免多设备（如无线一加 13T 同时在线）触发 Multiple ADB devices 冲突。
    """
    usb_online = [d for d in all_devices if not d["is_tcp"] and d["state"] == "device"]
    if not usb_online:
        return None

    known_serials = set(dev_cfg.get("usb_serials", []))
    keywords = [k.lower() for k in dev_cfg.get("usb_model_keywords", []) if k]

    # 1. 优先精确匹配已知序列号
    for d in usb_online:
        if d["serial"] in known_serials:
            return d["serial"]

    # 2. 次优匹配 model / product / device 关键词
    for d in usb_online:
        haystack = f"{d['model']} {d['product']} {d['device']}".lower()
        if any(kw in haystack for kw in keywords):
            return d["serial"]

    # 3. 兜底：若当前仅有一台 USB 设备，且不属于配置文件里其他已知设备的专属序列号/关键词，则允许匹配
    if len(usb_online) == 1:
        cfg = load_config()
        only = usb_online[0]
        haystack = f"{only['model']} {only['product']} {only['device']}".lower()
        for other_key, other_cfg in cfg.get("devices", {}).items():
            if other_key == device_key:
                continue
            if only["serial"] in set(other_cfg.get("usb_serials", [])):
                return None
            other_kws = [k.lower() for k in other_cfg.get("usb_model_keywords", []) if k]
            if any(kw in haystack for kw in other_kws):
                return None
        return only["serial"]

    return None


def ensure_tcpip_port_on_usb(serial: str, port: int) -> bool:
    """
    工作电脑有线模式：检测到一加 13T USB 接入后，静默确保手机已开启 5555 无线调试端口。
    先检查 service.adb.tcp.port，若已是 5555 则跳过重启 adbd；否则执行 adb tcpip 5555 并等待 USB 恢复。
    """
    try:
        prop = run_adb(["-s", serial, "shell", "getprop", "service.adb.tcp.port"], timeout=4.0)
        if prop.returncode == 0 and prop.stdout.strip() == str(port):
            logger.info("设备 %s 已处于 tcpip %d 模式，无需重复切换", serial, port)
            return True
    except Exception:
        pass

    logger.info("为 USB 设备 %s 静默开启无线调试端口 %d", serial, port)
    try:
        res = run_adb(["-s", serial, "tcpip", str(port)], timeout=6.0)
        if res.returncode != 0:
            logger.warning("adb tcpip %d 返回异常: %s", port, res.stderr.strip())
    except Exception as exc:
        logger.warning("执行 adb tcpip %d 失败: %s", port, exc)
        return False

    # adb tcpip 会触发 adbd 重启，短暂等待 USB 重新上线
    time.sleep(1.2)
    ok = wait_until(
        lambda: any(
            d["serial"] == serial and d["state"] == "device" for d in list_adb_devices()
        ),
        timeout=10.0,
        interval=0.6,
    )
    return ok


def build_scrcpy_command(device_key: str, serial: str) -> Tuple[List[str], str]:
    """构建符合 v5.1 规范且按设备独立控制的命令行参数。"""
    cfg = load_config()
    dev_cfg = cfg.get("devices", {}).get(device_key, {})
    title = dev_cfg.get("title", device_key)
    rect = get_window_rect_config(cfg, device_key)
    extra_args = [str(a) for a in dev_cfg.get("extra_args", [])]
    turn_screen_off = bool(dev_cfg.get("turn_screen_off", True))
    keyboard_mode = str(dev_cfg.get("keyboard_mode", "sdk")).strip().lower()

    cmd = [
        str(SCRCPY_EXE),
        "-s",
        serial,
        "--no-audio",
        "--no-clipboard-autosync",
        "--window-borderless",
        f"--window-title={title}",
    ]

    if turn_screen_off:
        cmd.append("--turn-screen-off")

    if keyboard_mode in ("sdk", "uhid", "aoa", "disabled"):
        cmd.append(f"--keyboard={keyboard_mode}")

    # 仅在坐标有效时传入（v5.1 按物理像素处理）
    if rect["x"] != 0 or rect["y"] != 0:
        cmd.extend([f"--window-x={rect['x']}", f"--window-y={rect['y']}"])
    if rect["w"] > 100 and rect["h"] > 100:
        cmd.extend([f"--window-width={rect['w']}", f"--window-height={rect['h']}"])

    cmd.extend(extra_args)
    return cmd, title


def _pid_has_sdl_window(target_pid: int) -> bool:
    """检查指定 scrcpy.exe 进程是否已成功创建 SDL_app 窗口，用于识别冷启动无窗口僵尸进程。"""
    u = ctypes.windll.user32
    found = [False]
    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == target_pid:
            buf = ctypes.create_unicode_buffer(64)
            n = u.GetClassNameW(hwnd, buf, 64)
            if n > 0 and buf.value[:n] == "SDL_app":
                found[0] = True
                return False
        return True

    try:
        u.EnumWindows(ENUMPROC(_cb), 0)
    except Exception:
        return True
    return found[0]


def run_scrcpy_session(
    device_key: str,
    serial: str,
    stop_event: threading.Event,
    offline_grace_checks: int = 3,
) -> None:
    """
    拉起单次 scrcpy v5.1 投屏会话并监控断连/无窗僵尸：
    - 后台消费 scrcpy stdout/stderr，检测到 Device disconnected 立刻收尾重启（根治 v5.1 断连滞留）；
    - 启动 15 秒后若仍未创建 SDL_app 窗口（冷启动无窗僵尸），主动终止并重试；
    - 连续确认 ADB 离线后主动终止进程并收尾。
    """
    cmd, title = build_scrcpy_command(device_key, serial)
    logger.info("启动投屏 [%s] (%s): %s", device_key, serial, " ".join(cmd))

    try:
        # 显式传入干净的 STARTUPINFO (SW_SHOWNORMAL)，防止 scrcpy.exe / SDL3 继承 start_home.vbs 的隐藏启动标志 wShowWindow=0
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 1  # SW_SHOWNORMAL
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            startupinfo=si,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        logger.error("启动 scrcpy 失败 [%s]: %s", device_key, exc)
        return

    disconnected_event = threading.Event()

    def _drain_output() -> None:
        if not proc.stdout:
            return
        try:
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                low = line.lower()
                if "device disconnected" in low:
                    logger.warning("检测到 scrcpy 断连日志 [%s]: %s", device_key, line)
                    disconnected_event.set()
                elif line.startswith("ERROR:") or "securityexception" in low:
                    logger.warning("scrcpy 输出异常 [%s]: %s", device_key, line)
        except Exception:
            pass

    threading.Thread(target=_drain_output, daemon=True).start()

    set_runtime_device_state(
        device_key,
        {
            "serial": serial,
            "pid": proc.pid,
            "title": title,
            "computer": COMPUTER_NAME,
            "started_at": time.time(),
        },
    )

    started_mono = time.monotonic()
    no_window_streak = 0
    offline_streak = 0
    try:
        while not stop_event.is_set():
            ret = proc.poll()
            if ret is not None:
                logger.info("投屏进程退出 [%s] (%s), exit_code=%s", device_key, serial, ret)
                break

            if disconnected_event.is_set():
                logger.info("设备 [%s] (%s) 会话已断连，主动终止滞留 scrcpy 进程并重连", device_key, serial)
                try:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                break

            # 无窗口僵尸探针：启动 15 秒后仍无 SDL_app 窗口则判定冷启动握手僵死，主动重启
            if (time.monotonic() - started_mono) > 15.0:
                if _pid_has_sdl_window(proc.pid):
                    no_window_streak = 0
                else:
                    no_window_streak += 1
                    if no_window_streak >= 2:
                        logger.warning(
                            "检测到 [%s] (pid=%d) 启动超 18s 仍无 SDL_app 窗口，主动终止僵尸进程重试",
                            device_key,
                            proc.pid,
                        )
                        try:
                            proc.terminate()
                            proc.wait(timeout=3.0)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        break

            # 定期核对 ADB 设备在线状态，兜底处理 v5.1 断连画面滞留
            devices = list_adb_devices(timeout=3.0)
            is_online = any(
                d["serial"] == serial and d["state"] == "device" for d in devices
            )
            if is_online:
                offline_streak = 0
            else:
                offline_streak += 1
                if offline_streak >= offline_grace_checks:
                    logger.info(
                        "检测到设备 [%s] (%s) 连续 %d 次离线，主动收尾 scrcpy 进程",
                        device_key,
                        serial,
                        offline_streak,
                    )
                    try:
                        proc.terminate()
                        proc.wait(timeout=3.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    break

            stop_event.wait(2.5)
    finally:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        set_runtime_device_state(device_key, None)


def usb_device_loop(
    device_key: str, enable_tcpip_port: Optional[int], stop_event: threading.Event
) -> None:
    """有线设备永续等待与守护循环（含冷启动加速探测、offline/失联自动自愈重连）。"""
    logger.info(
        "启动有线设备守护线程 [%s] (enable_tcpip=%s)", device_key, enable_tcpip_port
    )
    start_ts = time.monotonic()
    last_reconnect_ts = 0.0
    last_adb_heal_ts = 0.0
    last_warn_state: Optional[str] = None
    miss_count = 0
    while not stop_event.is_set():
        cfg = load_config()
        settings = cfg.get("settings", {})
        base_poll = float(settings.get("usb_poll_interval_sec", 2.5))
        # 开机冷启动前 45 秒缩短探测间隔，加速捕获延迟枚举的 USB 设备
        poll_interval = 1.5 if (time.monotonic() - start_ts) < 45.0 else base_poll
        grace_checks = int(settings.get("offline_grace_checks", 3))
        dev_cfg = cfg.get("devices", {}).get(device_key, {})

        devices = list_adb_devices()
        serial = match_usb_device(device_key, dev_cfg, devices)
        if not serial:
            miss_count += 1
            known_serials = set(dev_cfg.get("usb_serials", []))
            abnormal = next(
                (
                    d
                    for d in devices
                    if not d["is_tcp"] and d["serial"] in known_serials and d["state"] != "device"
                ),
                None,
            )
            now = time.monotonic()
            if abnormal:
                st = abnormal["state"]
                if st != last_warn_state:
                    logger.warning(
                        "检测到有线设备 [%s](%s) 状态异常: %s", device_key, abnormal["serial"], st
                    )
                    last_warn_state = st
                if st == "offline" and (now - last_reconnect_ts) > 12.0:
                    last_reconnect_ts = now
                    try:
                        res = run_adb(["reconnect", "offline"], timeout=5.0)
                        logger.info(
                            "执行 adb reconnect offline 自愈 [%s]: %s",
                            device_key,
                            (res.stdout or res.stderr).strip(),
                        )
                    except Exception as exc:
                        logger.warning("adb reconnect offline 异常: %s", exc)
            else:
                last_warn_state = None
                # 仅在确实没有其他活跃无线投屏受影响时执行自愈，严禁调用无参 adb reconnect 误断无线一加 13T
                if known_serials and miss_count >= 4 and (now - last_adb_heal_ts) > 45.0:
                    last_adb_heal_ts = now
                    if not is_adb_server_healthy():
                        heal_stuck_adb_server(logger)
                    else:
                        try:
                            run_adb(["reconnect", "offline"], timeout=5.0)
                            logger.info("有线设备 [%s] 持续未上线，已执行 adb reconnect offline 重新探测", device_key)
                        except Exception:
                            pass
            stop_event.wait(poll_interval)
            continue

        miss_count = 0
        last_warn_state = None
        # 工作电脑一加 13T 插线时，静默开启 5555 无线调试端口
        if enable_tcpip_port:
            ensure_tcpip_port_on_usb(serial, enable_tcpip_port)

        run_scrcpy_session(device_key, serial, stop_event, offline_grace_checks=grace_checks)
        # 断开或退出后短暂冷却再回到等待状态
        stop_event.wait(2.0)


def wifi_device_loop(device_key: str, stop_event: threading.Event) -> None:
    """无线设备（静态 IP:5555）低频探测与断线永续等待循环。"""
    logger.info("启动无线设备守护线程 [%s]", device_key)
    while not stop_event.is_set():
        cfg = load_config()
        settings = cfg.get("settings", {})
        poll_interval = float(settings.get("wifi_poll_interval_sec", 4.0))
        grace_checks = int(settings.get("offline_grace_checks", 3))
        dev_cfg = cfg.get("devices", {}).get(device_key, {})

        host = dev_cfg.get("wifi_host", "")
        port = int(dev_cfg.get("wifi_port", 5555))
        if not host:
            stop_event.wait(poll_interval)
            continue

        target = f"{host}:{port}"

        # 纯 TCP 轻量探测，端口不可达时不惊动 adb
        if not is_tcp_reachable(host, port, timeout=1.5):
            stop_event.wait(poll_interval)
            continue

        # 清理可能残留的 offline 僵尸连接
        devices = list_adb_devices()
        existing = next((d for d in devices if d["serial"] == target), None)
        if existing and existing["state"] != "device":
            try:
                run_adb(["disconnect", target], timeout=3.0)
            except Exception:
                pass
            existing = None

        if not existing:
            try:
                res = run_adb(["connect", target], timeout=5.0)
                logger.info("adb connect %s -> %s", target, res.stdout.strip())
            except Exception as exc:
                logger.warning("adb connect %s 异常: %s", target, exc)
                stop_event.wait(poll_interval)
                continue

            # 验证是否变为 device 状态
            ready = wait_until(
                lambda: any(
                    d["serial"] == target and d["state"] == "device"
                    for d in list_adb_devices()
                ),
                timeout=5.0,
                interval=0.5,
            )
            if not ready:
                stop_event.wait(poll_interval)
                continue

        run_scrcpy_session(device_key, target, stop_event, offline_grace_checks=grace_checks)

        # 断开后顺手清理无线僵尸会话，避免下次重连卡在 offline
        try:
            run_adb(["disconnect", target], timeout=3.0)
        except Exception:
            pass
        stop_event.wait(3.0)


def main() -> int:
    parser = argparse.ArgumentParser(description="scrcpy v5.1 多机后台管理器")
    parser.add_argument(
        "--profile",
        choices=["home", "work"],
        help="预设场景：home(家里电脑: Q3 Pro有线 + 一加13T无线) / work(工作电脑: 一加13T有线并开5555)",
    )
    parser.add_argument("--device", help="单设备调试模式下的设备键名")
    parser.add_argument("--mode", choices=["usb", "wifi"], help="单设备调试模式下的连接方式")
    args = parser.parse_args()

    if not args.profile and not (args.device and args.mode):
        parser.error("必须指定 --profile 或 (--device 与 --mode)")

    lock_tag = args.profile if args.profile else f"{args.device}_{args.mode}"
    mutex = SingleInstanceMutex(f"Global\\ScrcpyManager_{lock_tag}_v51")
    if not mutex.acquire():
        return 0

    stop_event = threading.Event()
    try:
        logger.info("启动管理器 (tag=%s, COMPUTERNAME=%s)", lock_tag, COMPUTER_NAME)
        # 提前单线程拉起 ADB server，避免双设备线程并发竞态触发 connection reset
        try:
            run_adb(["start-server"], timeout=8.0)
        except Exception as exc:
            logger.warning("预启动 adb server 异常: %s", exc)
        ensure_guard_running()

        threads: List[threading.Thread] = []
        if args.profile == "home":
            threads.append(
                threading.Thread(
                    target=usb_device_loop,
                    args=("realme_q3_pro", None, stop_event),
                    daemon=True,
                )
            )
            threads.append(
                threading.Thread(
                    target=wifi_device_loop,
                    args=("oneplus_13t", stop_event),
                    daemon=True,
                )
            )
        elif args.profile == "work":
            threads.append(
                threading.Thread(
                    target=usb_device_loop,
                    args=("oneplus_13t", 5555, stop_event),
                    daemon=True,
                )
            )
        else:
            if args.mode == "usb":
                tcpip_port = 5555 if args.device == "oneplus_13t" else None
                threads.append(
                    threading.Thread(
                        target=usb_device_loop,
                        args=(args.device, tcpip_port, stop_event),
                        daemon=True,
                    )
                )
            else:
                threads.append(
                    threading.Thread(
                        target=wifi_device_loop,
                        args=(args.device, stop_event),
                        daemon=True,
                    )
                )

        for idx, t in enumerate(threads):
            if idx > 0:
                # 冷启动错峰 1.5s 拉起第二台设备，避免双机并发握手抢占 adb 通道导致无窗僵尸进程
                time.sleep(1.5)
            t.start()

        while any(t.is_alive() for t in threads):
            time.sleep(1.0)
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        stop_event.set()
        mutex.release()
        logger.info("管理器已退出 (tag=%s)", lock_tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
