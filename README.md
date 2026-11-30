# 瓦尔基里 (Valkyrie) AL125 散热器屏幕 S3 睡眠自动熄屏工具

在 Windows 下保留 **S3 睡眠**（支持键鼠随时唤醒）的前提下，通过纯软件 HID 控制协议解决瓦尔基里 AL125（宏晶微 MS9132 主控，`VID=0x345F, PID=0x9132`）在系统睡眠或关机后屏幕仍常亮的问题。

> 关于本项目的问题根因分析、备选方案对比（BIOS ErP / 硬件隔离 / 纯软件协议）与完整实验复盘，请参阅 [项目复盘文档（al125.md）](./al125.md)。
>
> **实机 S3 睡眠边界提示（重要）**：在实机环境（主板：`ASUS ROG STRIX B760-G GAMING WIFI`）中验证发现：
> - **开机日常一键开/关屏**：完全有效且稳定（与 `Myth.Cool` 共存无冲突，可长期保持黑屏）。
> - **S3 睡眠实测现象**：点击睡眠后脚本会第一时间成功熄灭 AL125 屏幕；但几秒后待机箱风扇完全停转、主板切入 S3 瞬间，内置 USB 2.0 9 针从主 `+5V` 切换至待机 `+5VSB` 会触发 MS9132 芯片冷重启（Power-On Reset），清空软断电状态并重新点亮瓦尔基里默认开机 Logo；且键鼠唤醒后屏幕仍停留在 Logo，需手动打开或重启 `Myth.Cool` 才恢复自定义画面。
> - **解决建议**：若你的主板同样存在 S3 切轨导致芯片冷重启的现象，**纯软件无法在 CPU 进入 S3 冻结后再次熄屏**，需通过**真隔离型 SATA 供电内置 USB 2.0 9 针 Hub（断开上行 5V、改接 SATA 主 +5V）**从物理供电层彻底熄屏，并可继续使用本工具实现开机日常一键开关屏与唤醒后恢复。

## 核心特性

- **零额外 GUI 依赖**：仅依赖 Python 标准库 + `hidapi`，全部系统托盘图标、右键菜单、单实例互斥锁与电源消息监听均基于原生 **Win32 API (`ctypes`)** 实现。
- **与 `Myth.Cool` 共存无冲突**：已实机验证 `MythCool.exe` 运行期间向 `MI_00` 控制通道发送 9 字节 HID Feature Report 稳定返回 `9` 字节（单次耗时约 100ms），不破坏 `MI_03` 画面传输通道。
- **完整电源与热插拔事件监听**：
  - `PBT_APMSUSPEND`（S3 睡眠）与 `WM_ENDSESSION`（关机/注销）：同步执行 `Video Off (A6 05 00)` + `Power Off (A6 07 00)`。
  - `PBT_APMRESUMEAUTOMATIC` / `PBT_APMRESUMESUSPEND`（唤醒）：带防抖与竞态取消机制的异步延迟重试恢复（`Power On (A6 07 01)` + `Video On (A6 05 01)`）。
  - `WM_DEVICECHANGE`：USB 热插拔/重枚举时自动刷新设备状态与托盘图标。
  - `TaskbarCreated`：Windows 资源管理器重启后自动重建托盘图标。
- **轻量系统托盘交互**：
  - 状态可视化图标：**绿色**（在线亮屏）、**深灰红灯**（已熄屏）、**天蓝**（在线待机）、**橙黄**（设备离线）。
  - **左键双击**：快捷一键切换开/关屏。
  - **右键菜单**：查看实时状态、手动开/关屏、切换「唤醒后自动唤起 Myth.Cool 刷帧」（默认开启）、切换「唤醒后重启 Myth.Cool（强力模式）」、切换「开机自动启动（当前用户）」、立即唤起/重启 Myth.Cool、重新检测设备、打开日志目录、退出。
- **工程化防护**：
  - Win32 命名互斥锁（`Local\Valkyrie_AL125_AutoSleep_Mutex`）防止重复启动。
  - 日志按单文件 `1 MB` 自动轮转（`logs/al125_sleep.log`，保留 3 份归档）。
  - 预留 `B5/B6` GPIO 寄存器门控配置扩展与专用暗室探测工具。

## 目录结构

```text
Valkyrie_AL125_CloseScreen/
├── al125_auto_sleep.pyw      # 主入口（支持托盘常驻及命令行子命令）
├── config.json               # 自动生成的持久化配置文件
├── logs/                     # 自动轮转日志目录
├── al125/
│   ├── config.py             # 配置读写与日志轮转初始化
│   ├── hid_controller.py     # MS9132 HID 协议控制与重连逻辑
│   ├── mythcool.py           # Myth.Cool 检测与可选唤醒自愈重启
│   ├── autostart.py          # 当前用户注册表开机自启管理
│   └── win32_tray.py         # 原生 Win32 隐藏窗口、单实例锁与系统托盘
├── tools/
│   └── gpio_probe.py         # 暗室专用 MS9132 B5/B6 GPIO 寄存器探测脚本
├── install_autostart.ps1     # 一键启用开机自启并后台启动
├── uninstall_autostart.ps1   # 一键取消开机自启并结束后台实例
├── al125.md                  # 项目背景、方案推演与实测复盘文档
└── LICENSE                   # MIT 开源许可证
```

## 快速使用

### 1. 直接启动后台托盘（静默无黑框）

```powershell
pythonw.exe .\al125_auto_sleep.pyw
```

### 2. 一键设置开机自启并立即启动

```powershell
powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1
```

如需卸载自启并停止后台服务：

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall_autostart.ps1
```

### 3. 命令行调试子命令

```powershell
python .\al125_auto_sleep.pyw --status               # 查看设备、Myth.Cool、自启状态
python .\al125_auto_sleep.pyw --off                  # 手动立即关屏
python .\al125_auto_sleep.pyw --on                   # 手动立即开屏
python .\al125_auto_sleep.pyw --poke-mythcool        # 普通权限唤起 Myth.Cool 触发刷帧后自动收回
python .\al125_auto_sleep.pyw --restart-mythcool     # 手动测试重启 Myth.Cool
python .\al125_auto_sleep.pyw --install-autostart    # 写入当前用户开机自启
python .\al125_auto_sleep.pyw --uninstall-autostart  # 移除当前用户开机自启
```

## 关于 `Myth.Cool` 唤醒自动刷帧与重启说明

- **默认开启普通权限温和自愈（`mythcool_wake_action = "poke"`）**：针对 S3 唤醒后屏幕停在瓦尔基里默认 Logo、需手动打开 `Myth.Cool` 才恢复画面的现象，本工具会在唤醒延迟后（默认 `2.5` 秒）以普通用户权限自动唤起 `Myth.Cool` 主窗口触发刷帧，停留 `2.5` 秒后再自动隐藏/最小化收回并归还前台焦点（不杀进程、无 UAC 弹窗）。
- **强力重启模式（`mythcool_wake_action = "restart"`）**：如果极端情况下唤起窗口仍无法恢复画面，可在托盘菜单切换为「唤醒后重启 Myth.Cool（强力模式）」，或通过「立即唤起 / 立即重启」手动触发。
- 实测 `MythCool.exe` 清单权限为 `asInvoker`，普通用户权限即可直接唤起或重启；如在特殊提权环境下遇到权限拒绝，程序会通过日志与托盘气泡给出提示。

## 暗室复测残余背光排查（B5/B6 GPIO 寄存器）

如果在全黑暗室下发现 `A6 07 00` 仍有极微弱灰背光，可运行交互式安全探测工具：

```powershell
python .\tools\gpio_probe.py
```

该工具在写入任意寄存器前都会先通过 `B5` 读取并备份原始值，支持随时还原并导出可直接写入 `config.json` 的 `gpio_off_writes` / `gpio_on_writes` 片段。

## 致谢 (Acknowledgments)

本项目的协议分析与实现离不开以下开源项目的贡献：

- [codehz/msdisplay](https://github.com/codehz/msdisplay) — 提供了宏晶微 MS 系列显示芯片的关键 HID 控制指令与寄存器文档（如 `A6 05` / `A6 07` 视频与电源开关控制，以及 `B5` / `B6` XDATA 寄存器访问与 `0xFB07` / `0xF037` / `0xF000` 等地址资料）。
- [hogancv/valkyrie-240-lcd](https://github.com/hogancv/valkyrie-240-lcd)（MIT License）— 瓦尔基里 240×240（MS9132）副屏的开源协议实现，为设备识别与通信方向提供了重要参考。
- [trezor/cython-hidapi](https://github.com/trezor/cython-hidapi) & [libusb/hidapi](https://github.com/libusb/hidapi) — 提供跨平台 HID 通信能力，使程序在 Windows 原生驱动下即可与控制通道交互。
- 同时感谢 [itsmylife44/LcdFusion](https://github.com/itsmylife44/LcdFusion) 与 [ZGMFX01A/MythCool-Lite](https://github.com/ZGMFX01A/MythCool-Lite) 在瓦尔基里屏幕社区生态中的先行探索。

## 免责声明

本项目为非官方社区自制工具，与瓦尔基里（Valkyrie / Myth.Cool）及宏晶微（MacroSilicon）无任何官方关联。使用 `tools/gpio_probe.py` 进行寄存器级探索存在硬件兼容性风险，请谨慎操作并自行承担风险。

## 许可证（License）

本项目基于 [MIT License](./LICENSE) 开源。
