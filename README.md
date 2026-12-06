# 瓦尔基里 (Valkyrie) AL125 独立 240×240 监控仪表盘与屏幕控制工具

面向瓦尔基里 AL125 散热器屏幕（宏晶微 MS9132 主控，`VID=0x345F, PID=0x9132`，240×240 分辨率）的 Windows 超轻量级开源替代控制中心。**彻底摆脱臃肿的官方 `Myth.Cool` 客户端**，直接通过原生 USB 通道（`MI_00` HID 控制 + `MI_03` `libusb0` Bulk OUT 画面推流）1:1 复刻黑金机甲风实时硬件监控仪表盘，同时保留一键开关屏与 S3 睡眠唤醒自动重连推流能力。

> 关于本项目早期的 S3 睡眠供电切轨排查、备选方案对比与完整实验复盘，请参阅 [项目复盘文档（al125.md）](./al125.md)。
>
> **v2.0.0 重大演进**：
> - 此前依赖官方 `Myth.Cool` 推帧时，主板在 S3 睡眠切轨瞬间冷重启芯片后，唤醒时屏幕会停留在默认 Logo 且因 Windows UIPI/UAC 限制难以自动唤起官方软件。
> - 现在接入独立 MS9132 推流引擎后，**无需安装或运行 `Myth.Cool`**，系统从 S3 唤醒后程序会自动执行 76 条冷启动初始化并重新推送实时监控仪表盘，且全程支持普通用户权限静默运行。
> - *(注：若主板在进入 S3 瞬间存在 `+5V → +5VSB` 供电切轨导致芯片冷重启亮 Logo，S3 睡眠期间彻底黑屏仍需依靠真隔离 SATA 供电 USB Hub 物理断电，参见 [al125.md](./al125.md)。)*

## 实际显示效果预览（240×240 原生渲染）

采用 2× 超采样（480×480 预渲染底板 → `LANCZOS` 锐利缩放）1:1 复刻黑金机甲视觉风格，兼顾大字号高可读性与动态环形负载指示器；温度达到阈值（默认 `80°C`）时自动切换醒目红橙告警配色：

| 日常监控态（黑金机甲风） | 高温告警态（≥ 80°C 自动变色） |
| :---: | :---: |
| ![日常监控仪表盘](./assets/dashboard_normal.png) | ![高温告警仪表盘](./assets/dashboard_hot.png) |

## 核心特性

- **彻底脱离 `Myth.Cool` 的 240×240 实时监控仪表盘**：
  - 1:1 复刻官方黑金机甲视觉风格（2× 超采样 480×480 预渲染静态底板 + LANCZOS 锐利缩放，单帧渲染 + UYVY422 转换 + Bulk 推送仅耗时 **~5–10 ms**，CPU 与内存占用极低）。
  - 实时显示 **CPU 温度（居中 C 位 + 高温自动变色告警）**、**CPU 实时睿频（MHz）**、**CPU 占用（含动态圆环仪表）**、**GPU 温度** 与 **GPU 占用（含动态圆环仪表）**。
  - 支持在 `config.json` 中自定义画面旋转角度（0° / 90° / 180° / 270°）、水平/垂直镜像、刷新频率与自定义背景图。
- **超轻量多源传感器采集（零第三方常驻软件强依赖）**：
  - **GPU 温度 / 占用**：纯 `ctypes` 直调 NVIDIA 官方 `nvml.dll`，免管理员、耗时 <1 ms。
  - **CPU 频率 / 占用**：纯 `ctypes` 直调 Windows `pdh.dll` 英文不变性能计数器，与任务管理器一致且免管理员。
  - **CPU 封装/核心温度**：内置极简开源采集助手（基于 `LibreHardwareMonitorLib v0.9.6` + 微软 WHQL 签名开源驱动 `PawnIO`），支持 **核心平均温度（`core_average`，贴近游戏加加等监控软件）** 与 **封装峰值热点（`package`）** 托盘一键实时切换，同时免费自动兼容读取 **AIDA64 / HWiNFO64 / Core Temp** 共享内存。
- **免换驱动直连（零 Zadig 风险）**：
  - 官方 `MS USB Display`（`MI_03`）底层驱动本身即使用 `libusb0.sys`，退出或卸载 `Myth.Cool` 后即可直接接管，无需使用 Zadig 替换驱动。
  - 严守 MS9132 安全铁律：释放句柄时**绝不调用 `usb.core.Device.reset()`**，杜绝固件锁死为 `VID_0000&PID_0005`。
- **完整电源监听与原生 Win32 轻量托盘**：
  - `PBT_APMSUSPEND`（S3 睡眠）与 `WM_ENDSESSION`（关机/注销）：先暂停推流并释放 Bulk 句柄，再同步下发 `Video Off (A6 05 00)` + `Power Off (A6 07 00)`。
  - `PBT_APMRESUMEAUTOMATIC` / `PBT_APMRESUMESUSPEND`（唤醒）：自动延迟重连并执行 MS9132 76 条冷启动初始化，立即恢复仪表盘画面。
  - 原生 Win32 系统托盘：四色状态图标、悬停实时展示 CPU/GPU 温频、左键双击一键开/关屏、右键菜单可随时暂停/恢复推流、一键切换 CPU 温度点位（核心平均 / 封装热点）或强制重连刷屏。

## 目录结构

```text
Valkyrie_AL125_CloseScreen/
├── .github/workflows/release.yml # GitHub Actions 推送 v* 标签自动打包并发布 Release
├── al125_auto_sleep.pyw          # 主入口（后台托盘常驻 + 命令行调试工具）
├── requirements.txt              # Python 依赖清单（hidapi / pyusb / Pillow / numpy）
├── assets/                       # README 仪表盘渲染效果图
├── config.json                   # 自动生成的持久化配置文件
├── logs/                         # 自动轮转日志目录（单文件 1 MB，保留 3 份）
├── vendor/lhm/                   # 运行部署脚本自动生成的 LHM DLL 与传感器助手（不入库）
├── al125/
│   ├── config.py                 # 配置读写与日志轮转初始化
│   ├── hid_controller.py         # MS9132 MI_00 HID 控制通道（线程安全 + 唤醒防抖）
│   ├── ms9132_display.py         # MS9132 MI_03 Bulk OUT 推流驱动与 BT.601 UYVY422 编码
│   ├── sensors.py                # 多源低开销硬件传感器采集（NVML / PDH / LHM / 共享内存）
│   ├── dashboard.py              # 240x240 黑金机甲仪表盘 2x 超采样渲染引擎
│   ├── streamer.py               # 后台推流守护线程（断线自愈、熄屏暂停、唤醒重连）
│   ├── mythcool.py               # 兼容旧版：Myth.Cool 检测与可选控制
│   ├── autostart.py              # 当前用户注册表开机自启管理
│   └── win32_tray.py             # 原生 Win32 隐藏窗口、单实例锁与系统托盘
├── tools/
│   ├── sensor_helper.cs          # 极简 C# 开源传感器采集助手源码（调用 LibreHardwareMonitorLib）
│   ├── setup_lhm_sensor.ps1      # 一键下载 LHM v0.9.6、编译助手并可选安装 PawnIO 驱动
│   ├── make_icon.py              # 生成黑金机甲风多尺寸应用图标 assets/al125.ico
│   ├── build_release.ps1         # 一键打包免 Python 的 Windows 绿色便携版 (.exe + .zip)
│   └── gpio_probe.py             # 暗室专用 MS9132 B5/B6 GPIO 寄存器探测脚本
├── install_elevated_autostart.ps1 # 一键注册最高权限零弹窗开机计划任务并立即启动（推荐）
├── install_autostart.ps1         # 普通用户权限注册表开机自启并后台启动
├── uninstall_autostart.ps1       # 一键移除自启项（含计划任务）并停止后台实例
├── al125.md                      # 早期 S3 睡眠排查与硬件协议复盘文档
└── LICENSE                       # MIT 开源许可证
```

## 快速部署与使用

### 方式 A（推荐，免 Python）：直接下载绿色便携版

前往本仓库 **[GitHub Releases](https://github.com/zsgdyf/Valkyrie_AL125_CloseScreen/releases)** 下载最新版 `Valkyrie_AL125_Dashboard_v*_win64.zip` 并解压到任意目录：
1. 完全退出官方 `Myth.Cool`（并取消其开机自启）。
2. （推荐）双击 `2_一键安装PawnIO温度驱动(可选).bat` 安装微软签名的开源驱动，用于免第三方软件直读 Intel/AMD CPU 真实温度。
3. 双击 `1_一键配置开机自启(推荐).bat` 确认一次 UAC，即刻点亮 240×240 监控仪表盘并启用开机零弹窗自启（若仅临时试用可直接双击 `AL125_Dashboard.exe`）。

---

### 方式 B：从源码运行或自行打包

#### 1. 安装 Python 依赖

```powershell
python -m pip install -r .\requirements.txt
```

### 2. 部署开源 CPU 温度采集助手（推荐）

由于 Windows 不允许普通进程直接读取 Intel/AMD CPU 封装温度 MSR 寄存器，执行以下脚本即可自动下载 `LibreHardwareMonitor v0.9.6`、编译极简采集助手，并拉起微软签名开源驱动 **PawnIO** 安装程序（仅需安装一次）：

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\setup_lhm_sensor.ps1 -InstallPawnIO
```

> 若你平时已常驻 **AIDA64**（需在设置中开启“共享内存”）、**HWiNFO64**（开启 Shared Memory）或 **Core Temp**，不安装 PawnIO 也可自动读取其共享内存中的实时 CPU 温度。

### 3. 退出官方 `Myth.Cool` 并启动后台常驻服务

请先完全退出官方 `Myth.Cool`（并取消其开机自启）。

**推荐（开启 PawnIO 真实 CPU 温度 + 开机零 UAC 弹窗静默自启）**：
右键 [install_elevated_autostart.ps1](./install_elevated_autostart.ps1) 选择「使用 PowerShell 运行」（或在终端运行以下命令并确认一次 UAC）：

```powershell
powershell -ExecutionPolicy Bypass -File .\install_elevated_autostart.ps1
```

该脚本会注册名为 `Valkyrie_AL125_Dashboard` 的最高权限登录计划任务并立即启动，之后每次开机无需确认 UAC 即可静默挂载托盘、通过 PawnIO 直读 Intel/AMD CPU 真实封装温度并实时推流。

若仅需普通权限启动（使用 AIDA64 / HWiNFO 共享内存或暂不需要 CPU 温度）：

```powershell
pythonw.exe .\al125_auto_sleep.pyw
# 或普通用户开机自启：
powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1
```

如需卸载自启并停止后台服务：

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall_autostart.ps1
```

### 4. 命令行调试子命令

```powershell
python .\al125_auto_sleep.pyw --status               # 查看设备、仪表盘、LHM 助手与自启状态
python .\al125_auto_sleep.pyw --sensors              # 打印一次实时 CPU/GPU 传感器读数与来源
python .\al125_auto_sleep.pyw --preview preview.png  # 渲染当前 240x240 仪表盘并保存为 PNG
python .\al125_auto_sleep.pyw --dashboard-test 20    # 前台实机推流测试 20 秒
python .\al125_auto_sleep.pyw --off                  # 手动立即关屏
python .\al125_auto_sleep.pyw --on                   # 手动立即开屏
python .\al125_auto_sleep.pyw --install-autostart    # 写入当前用户开机自启
python .\al125_auto_sleep.pyw --uninstall-autostart  # 移除当前用户开机自启
```

## 常用配置项（`config.json`）

首次运行后会在项目根目录自动生成 `config.json`，常用仪表盘参数如下：

- `dashboard_enabled`（默认 `true`）：是否启用独立仪表盘实时推流。
- `dashboard_refresh_sec`（默认 `1.0`）：刷新周期（秒），支持 `0.25` ~ `5.0`。
- `dashboard_rotation`（默认 `0`）：顺时针旋转角度，可选 `0` / `90` / `180` / `270`。
- `dashboard_flip_h` / `dashboard_flip_v`（默认 `false`）：水平/垂直镜像。
- `dashboard_bg_image`（默认 `""`）：自定义 240×240 背景底图路径（留空为黑金深炭底色）。
- `dashboard_hot_temp`（默认 `80`）：温度数字切换告警红橙色的阈值（°C）。
- `cpu_temp_mode`（默认 `"core_average"`）：CPU 温度传感器点位偏好，可选 `"core_average"`（全部物理核心平均，贴近游戏加加）、`"package"`（封装峰值热点）或 `"core_max"`（核心最高温），支持在托盘右键菜单一键实时切换。
- `cpu_freq_source`（默认 `"pdh"`）：CPU 频率采集来源，可选 `"pdh"`（Windows 实时动态频率，与任务管理器一致）或 `"lhm_max"`（单核最高睿频）。
- `wake_resume_dashboard_delay_sec`（默认 `2.0`）：S3 唤醒后自动冷启动重连推流的延迟秒数。

## 致谢 (Acknowledgments)

本项目的协议分析与实现离不开以下开源项目的贡献：

- [hogancv/valkyrie-240-lcd](https://github.com/hogancv/valkyrie-240-lcd)（MIT License）— 瓦尔基里 240×240（MS9132）副屏的开源推流协议实现（76 条 HID 初始化序列、BT.601 UYVY422 编码、帧结构与 VIC=156 表）。
- [itsmylife44/LcdFusion](https://github.com/itsmylife44/LcdFusion)（MIT License）— 提供了 MS9132 HID 初始化序列结构与多款水冷副屏驱动参考。
- [rhgndf/ms912x](https://github.com/rhgndf/ms912x) — Linux DRM 驱动，明确了 MS91xx 帧头布局与 `UYVY (0x22)` 像素格式定义。
- [codehz/msdisplay](https://github.com/codehz/msdisplay) — 提供了宏晶微 MS 系列显示芯片的 `A6 05` / `A6 07` 视频与电源开关控制以及 `B5` / `B6` XDATA 寄存器文档。
- [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor)（MPL 2.0）与 [PawnIO](https://pawnio.eu/) — 提供安全、开源、经微软签名的底层硬件温度传感器读取能力。
- [trezor/cython-hidapi](https://github.com/trezor/cython-hidapi) & [pyusb/pyusb](https://github.com/pyusb/pyusb) — 提供 Windows 下稳定的 HID 与 `libusb0` USB Bulk 通信能力。

## 免责声明

本项目为非官方社区自制工具，与瓦尔基里（Valkyrie / Myth.Cool）及宏晶微（MacroSilicon）无任何官方关联。使用底层 USB 推流或 `tools/gpio_probe.py` 存在一定硬件兼容性风险，请谨慎操作并自行承担风险。

## 许可证（License）

本项目基于 [MIT License](./LICENSE) 开源。
