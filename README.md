# ScrcpyProjector

基于 **scrcpy v5.1** 与 **Python 3.12（仅标准库 + ctypes Win32/DWM API）** 的 Windows 11 多机静默投屏与桌面守护方案。

## 核心特性

- **多机静默守护与断连自愈**：支持有线 / 无线（TCP/IP）多设备并发管理，冷启动错峰防竞态、无窗口僵尸进程自愈、v5.1 断连滞留自动重启（`ADB_LIBUSB=1`）。
- **底部清透亚克力胶囊条交互**：常态收起为 24px 无白边圆角清透亚克力胶囊条；点击后平滑向上延伸展开（约 520ms 缓动），离开 5 秒自动收起。
- **同款亚克力三态单开关**：支持 `默认自动收起` / `固定展开不置顶` / `固定且置顶 (HWND_TOPMOST)` 循环切换。
- **防误触与桌面保护**：`WindowFromPoint` + `GetAncestor(GA_ROOT)` 顶层遮挡校验；支持“显露桌面”不最小化，移除 `WS_MINIMIZEBOX` 杜绝展开后自动最小化。
- **熄屏控制与物理屏闭环**：支持按设备独立配置熄屏控制（`turn_screen_off`）与 `SurfaceFlinger` 物理主屏 `powerMode=Off` 自动补关校验；休眠时以清透亚克力替代纯黑画面。
- **多机布局记忆与微调**：按计算机名（`COMPUTERNAME`）分区保存物理像素坐标与尺寸；支持 `Ctrl+Alt+左键拖动`、`Ctrl+Alt+滚轮等比缩放`、`Ctrl+Alt+B` 代理边框微调。

## 文件说明

- `scrcpy_manager.py`：多机后台守护与断线永续等待管理器（`--profile home` / `--profile work`）
- `scrcpy_guard.py`：桌面守护进程（胶囊条状态机、显露桌面保护、鼠标钩子、熄屏校验、布局保存）
- `scrcpy_overlay.py`：Win11 原生 DWM / Win32 伴生亚克力层、三态单开关、镂空代理边框窗口
- `scrcpy_common.py`：公共配置读写、ADB 静默封装、互斥锁与运行时状态
- `scrcpy_config.json`：设备与视觉/交互参数配置
- `start_home.vbs` / `start_work.vbs` / `stop_all.vbs`：无黑框后台启动与停止入口

## 使用方法

1. 从 [Genymobile/scrcpy Releases](https://github.com/Genymobile/scrcpy/releases) 下载 `scrcpy-win64-v5.1.zip` 并解压到本目录。
2. 按需在 `scrcpy_config.json` 中修改设备序列号、无线 IP 与窗口默认布局。
3. 双击 `start_home.vbs`（或 `start_work.vbs`）即可无黑框常驻后台运行，也可将其快捷方式放入 `shell:startup` 实现开机自启。
