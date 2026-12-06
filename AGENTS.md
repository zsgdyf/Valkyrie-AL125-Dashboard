# AGENTS.md — 瓦尔基里 AL125 独立仪表盘项目 AI 编程助手指南

本文件面向协助用户定制本仓库的 AI 编程助手（Antigravity、Cursor、Claude Code、Codex、Windsurf、GitHub Copilot 等）。在修改任何代码或向屏幕推流前，请严格阅读并遵守以下硬件安全红线与工程规范。

---

## 一、⚠️ 硬件安全绝对红线（严禁触碰）

本项目直接操作 **宏晶微 MS9132 (`VID=0x345F, PID=0x9132`)** USB 显示桥接芯片。违反以下任意一条都可能导致用户屏幕固件假死、黑屏或硬件异常：

1. **严禁调用 `usb.core.Device.reset()` 或任何 USB Bus Reset**：
   - MS9132 固件收到 USB 总线复位后会彻底挂死，设备管理器变成「未知 USB 设备（设备描述符请求失败）/`USB\VID_0000&PID_0005`」，拔线与断电通常无效（需管理员执行 `pnputil /restart-device` 重启父级 USB Hub 才能救回）。
   - 关闭或重连设备时，**只允许**调用 `usb.util.dispose_resources(dev)` 释放用户态句柄，详见 `al125/ms9132_display.py:MS9132Display.close()`。
2. **严禁随意修改或发送未验证的 `B6` XDATA 寄存器写入指令或固件擦写指令**：
   - `B5` 为只读寄存器探测，`B6` 会直接改写芯片内部 XDATA 寄存器。除 `al125/ms9132_display.py` 与 `al125/hid_controller.py` 中已验证的字节序列外，禁止盲猜寄存器地址写入，更禁止任何 Flash 写入/刷机相关操作。
3. **严禁擅自改动已验证的 240×240 协议参数**：
   - 76 条冷启动初始化序列、`POST_FRAME_SEQUENCE`（4 条首帧解冻指令）、帧头 `FF 00 00 00 00 0F 00 F0`、帧尾 `FF C0 00 00 00 00 00 00`、像素格式 `0x22`（YUV422 UYVY）与 `VIC=156` 均与官方驱动日志逐字节核对一致。
   - **切勿**将像素格式改为 `0x11`（RGB888，会导致横向重复 3 次花屏），**切勿**将帧头 `height` 改为 `height // 16`（仅 `width` 和 `x` 需要 `// 16`）。
4. **严禁绕过 `MS9132Controller` 锁或单实例互斥锁**：
   - `MI_00`（HID 控制）与 `MI_03`（`libusb0` Bulk OUT，端点 `0x04`）均不可并发争抢。
   - 测试实机推流前必须确认没有其他 `al125_auto_sleep.pyw`、`AL125_Dashboard.exe` 或官方 `MythCool.exe` 正在运行。
5. **严禁卸载或建议用户清理 `MS USB Display`（`libusb0`）驱动**：
   - 像素通道依赖 `libusb0.sys` / `libusb0.dll`（`libusb-win32`），不是 `WinUSB` 也不是 `libusb-1.0`。
6. **避免无意义的超高帧率满载刷屏**：
   - 仪表盘刷新建议保持 `0.5s ~ 1.0s`；动图/GIF 推流建议限制在 `<= 10~15 FPS`，防止长期占满 USB 2.0 带宽或增加屏幕发热。

---

## 二、仓库核心模块地图（改动前先看这里）

| 文件 | 职责 | 定制需求时是否应修改 |
| :--- | :--- | :--- |
| `al125/dashboard.py` | **240×240 画面渲染器**（2× 超采样 `480×480` → `LANCZOS` 缩放到 `240×240`，含静态底板缓存） | **最常修改**：换配色、换字体、重排布局、改样式、加图形 |
| `al125/sensors.py` | **多源硬件传感器采集**（NVML 显卡 + PDH CPU 频率/占用 + LHM 助手 + AIDA64/HWiNFO 共享内存） | **按需修改**：新增内存/网速/硬盘/时间等监控字段 |
| `tools/sensor_helper.cs` | **极简 C# 开源传感器助手**（调用 `LibreHardwareMonitorLib.dll` + PawnIO） | **按需修改**：需要主板风扇转速、主板温度等底层硬件读数时修改（修改后需用 `csc.exe` 重编译） |
| `al125/streamer.py` | **后台推流守护线程**（循环采数→渲染→推帧、熄屏暂停、S3 唤醒重连、断线自愈） | **按需修改**：切换为纯图片/GIF/轮播等新显示模式时修改 |
| `al125/config.py` | **持久化配置模型**（兼容 `sys.frozen` exe 路径） | 新增用户可配置项时修改 |
| `al125/win32_tray.py` | **纯原生 Win32 托盘、单实例锁与电源广播监听** | 新增托盘菜单开关时修改（注意 `HWND` 必须是顶层隐藏窗口，不可改为 `HWND_MESSAGE`） |
| `al125/ms9132_display.py` | **MS9132 底层协议与 UYVY 编码** | **非必要勿动**，已实机验证稳定 |
| `al125/hid_controller.py` | **MI_00 HID 线程安全控制与关屏/唤醒逻辑** | **非必要勿动**，已实机验证稳定 |

---

## 三、推荐的安全开发与验收工作流

协助用户自定义主题、排版或新增内容时，请严格遵循以下 4 步：

1. **优先零风险离线预览与视觉自纠（不碰 USB 硬件）**：
   - 修改 `al125/dashboard.py` 后，先执行：
     ```powershell
     python .\al125_auto_sleep.pyw --preview preview.png
     ```
   - 直接读取并检查生成的 `preview.png`（同时测试常规数值与 `100%` / `98°C` / `5600 MHz` 等极值宽字符，确认零重叠、零越界、字号在 1.54 寸 240×240 屏幕上足够清晰，中文建议等效 240 画布上不小于 11~12px）。
   - 若用户上传了**参考图/主题截图**要求 1:1 复刻：先拆解参考图的底色、主辅色、边框/装饰元素、字体比例与指标位置，保留 `480×480` 2× 超采样与静态底板缓存架构，渲染后必须**主动对比参考图与 `preview.png`**，自行完成对齐与字号微调后再呈现给用户。
2. **语法编译检查**：
   ```powershell
   python -m py_compile al125\*.py al125_auto_sleep.pyw
   ```
   - 如修改了 `tools/sensor_helper.cs`，请使用 `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe` 引用 `vendor\lhm\LibreHardwareMonitorLib.dll` 验证编译通过。
3. **无控制台兼容性检查**：
   - 主入口在日常后台通过 `pythonw.exe` 或 `--noconsole` exe 运行，**严禁在非 CLI 后台路径依赖 `print()`**（应统一使用 `logging`）。
   - 任何新路径必须基于 `al125.config.PROJECT_ROOT`，确保源码模式与 PyInstaller 冻结 exe 模式都能正确定位同级文件。
4. **上机验证与生效**：
   - 如用户正在运行常驻服务，先通过托盘退出或重新运行 `install_elevated_autostart.ps1` 生效，不要强行并发启动第二个推流进程。
   - 如用户需要重新打包便携 exe，直接运行 `powershell -ExecutionPolicy Bypass -File .\tools\build_release.ps1`。
