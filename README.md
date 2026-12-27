# 瓦尔基里 (Valkyrie) AL125 独立 240×240 监控仪表盘与屏幕控制工具

面向瓦尔基里 AL125 散热器屏幕（宏晶微 MS9132 主控，`VID=0x345F, PID=0x9132`，240×240 分辨率）的 Windows 超轻量级开源替代控制中心。**彻底摆脱臃肿的官方 `Myth.Cool` 客户端**，直接通过原生 USB 通道（`MI_00` HID 控制 + `MI_03` `libusb0` Bulk OUT 画面推流）1:1 复刻黑金机甲风实时硬件监控仪表盘，同时保留一键开关屏与 S3 睡眠唤醒自动重连推流能力。

> 关于本项目早期的 S3 睡眠供电切轨排查、备选方案对比与完整实验复盘，请参阅 [项目复盘文档（al125.md）](./al125.md)。
>
> **v2.0.0 重大演进**：
> - 此前依赖官方 `Myth.Cool` 推帧时，主板在 S3 睡眠切轨瞬间冷重启芯片后，唤醒时屏幕会停留在默认 Logo 且因 Windows UIPI/UAC 限制难以自动唤起官方软件。
> - 现在接入独立 MS9132 推流引擎后，**无需安装或运行 `Myth.Cool`**，系统从 S3 唤醒后程序会自动执行 76 条冷启动初始化并重新推送实时监控仪表盘，且全程支持普通用户权限静默运行。
> - *(注：若主板在进入 S3 瞬间存在 `+5V → +5VSB` 供电切轨导致芯片冷重启亮 Logo，S3 睡眠期间彻底黑屏仍需依靠真隔离 SATA 供电 USB Hub 物理断电，参见 [al125.md](./al125.md)。)*

## 目录

- [实际显示效果预览](#实际显示效果预览240240-原生渲染)
- [核心特性](#核心特性)
- [目录结构](#目录结构)
- [快速部署与使用](#快速部署与使用)
  - [方式 A（推荐，免 Python）：直接下载绿色便携版](#方式-a推荐免-python直接下载绿色便携版)
  - [方式 B：从源码运行或自行打包](#方式-b从源码运行或自行打包)
- [常用配置项（`config.json`）](#常用配置项configjson)
- [技术原理剖析](#技术原理剖析)
- [⚠️ 硬件安全与防死机警示（二开必读）](#硬件安全与防死机警示二开必读)
- [二次开发与自定义指南](#二次开发与自定义指南)
- [不会写代码？让你的 AI Agent 帮你定制](#不会写代码让你的-ai-agent-帮你定制)
- [致谢与许可证](#致谢-acknowledgments)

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
- **完整电源监听、断线自愈与原生 Win32 轻量托盘**：
  - `PBT_APMSUSPEND`（S3 睡眠）与 `WM_ENDSESSION`（关机/注销）：先暂停推流并释放 Bulk 句柄，再同步下发 `Video Off (A6 05 00)` + `Power Off (A6 07 00)`。
  - `PBT_APMRESUMEAUTOMATIC` / `PBT_APMRESUMESUSPEND`（唤醒）：自动延迟重连并执行 MS9132 76 条冷启动初始化，立即恢复仪表盘画面。
  - **断线自愈与防日志刷屏**：检测到 HID 连续写失败（芯片无响应）或 Bulk 传输异常时提前中止并同步切换托盘为琥珀橙离线告警，自动进入指数退避（`1.5s → 30s`）与同类故障日志节流；在 `WM_DEVICECHANGE` 检测到 USB 重新上线或手动点击重连时立即重置退避并恢复推流。
  - 原生 Win32 系统托盘：四色状态图标、悬停实时展示 CPU/GPU 温频、左键双击一键开/关屏、右键分层菜单可随时调整画面旋转/镜像/刷新间隔、一键切换 CPU 温度点位与频率来源、热重载配置或强制重连刷屏。

## 目录结构

```text
Valkyrie-AL125-Dashboard/
├── .github/workflows/release.yml # GitHub Actions 推送 v* 标签自动打包并发布 Release
├── AGENTS.md                     # 面向 AI 编程助手的仓库架构与硬件防死机红线规范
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

前往本仓库 **[GitHub Releases](https://github.com/zsgdyf/Valkyrie-AL125-Dashboard/releases)** 下载最新版 `Valkyrie_AL125_Dashboard_v*_win64.zip` 并解压到任意目录：
1. 完全退出官方 `Myth.Cool`（并取消其开机自启）。
2. （推荐）双击 `2_一键安装PawnIO温度驱动(可选).bat` 安装微软签名的开源驱动，用于免第三方软件直读 Intel/AMD CPU 真实温度。
3. 双击 `1_一键配置开机自启(推荐).bat` 确认一次 UAC，即刻点亮 240×240 监控仪表盘并启用开机零弹窗自启（若仅临时试用可直接双击 `AL125_Dashboard.exe`）。

---

### 方式 B：从源码运行或自行打包

#### 1. 安装 Python 依赖

```powershell
python -m pip install -r .\requirements.txt
```

#### 2. 部署开源 CPU 温度采集助手（推荐）

由于 Windows 不允许普通进程直接读取 Intel/AMD CPU 封装温度 MSR 寄存器，执行以下脚本即可自动下载 `LibreHardwareMonitor v0.9.6`、编译极简采集助手，并拉起微软签名开源驱动 **PawnIO** 安装程序（仅需安装一次）：

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\setup_lhm_sensor.ps1 -InstallPawnIO
```

> 若你平时已常驻 **AIDA64**（需在设置中开启“共享内存”）、**HWiNFO64**（开启 Shared Memory）或 **Core Temp**，不安装 PawnIO 也可自动读取其共享内存中的实时 CPU 温度。

#### 3. 退出官方 `Myth.Cool` 并启动后台常驻服务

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

#### 4. 命令行调试子命令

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
- `cpu_freq_source`（默认 `"pdh_pcore"`）：CPU 频率采集来源，可选 `"pdh_pcore"`（性能核 P-Core 平均频率，推荐）、`"pdh"`（Windows 全核实时动态频率，与任务管理器一致）或 `"lhm_max"`（单核最高睿频），支持托盘右键菜单一键实时切换。
- `wake_resume_dashboard_delay_sec`（默认 `2.0`）：S3 唤醒后自动冷启动重连推流的延迟秒数。

---

## 技术原理剖析

整套程序本质是一条每秒运转一次的超轻量级流水线（单帧耗时约 **5–10 ms**，稳态内存仅约 **30 MB**）：

```text
[1. 采集硬件数据] ──▶ [2. 2× 超采样绘制画面] ──▶ [3. 转 UYVY422 像素流] ──▶ [4. USB 双通道推流]
  (al125/sensors.py)      (al125/dashboard.py)     (al125/ms9132_display.py)   (MI_00 HID + MI_03 Bulk)
```

### 1. 怎么把图片推送到屏幕？（MS9132 USB 双通道协议）
AL125 屏幕搭载 **宏晶微 MS9132**（`VID=0x345F, PID=0x9132`）USB 显示桥接芯片，通过主板 USB 2.0 9 针接口向 Windows 暴露两条分工不同的通道：
- **控制通道 `MI_00`（HID）** — [al125/hid_controller.py](./al125/hid_controller.py)
  走 Windows 原生免驱 HID 接口收发 9 字节 Feature Report（`0x00` + 8 字节载荷）。冷启动或 S3 唤醒后需按顺序发送 **76 条初始化指令**（加载面板 Gamma 曲线、设置 `A6 01` 像素格式 `0x22` 与 `A6 02` 视频模式 `VIC=156`、开启显存冻结 `mem freeze`），同时开关屏（`A6 05` / `A6 07`）也共用此通道并在同一把线程锁下串行执行，避免冲突。
- **画面通道 `MI_03`（`MS USB Display`，Bulk OUT 端点 `0x04`）** — [al125/ms9132_display.py](./al125/ms9132_display.py)
  官方驱动底层本身即基于 `libusb0.sys`（`libusb-win32`），退出官方软件后可用 `pyusb` 直接接管，免 Zadig 换驱动。每帧通过 `NumPy` 向量化将 RGB 转为 **BT.601 studio swing YUV 4:2:2（UYVY，`U Y0 V Y1`，2 字节/像素）**，封装为固定 **115,216 字节** 写入端点 `0x04`：
  - `8 字节帧头`：`FF 00 00 00 00 0F 00 F0`（`width/16=0x0F`，`height=240=0x00F0`）
  - `115,200 字节像素`：`240 × 240 × 2` 字节 UYVY
  - `8 字节帧尾`：`FF C0 00 00 00 00 00 00`
- **首帧解冻与保活**：推完第 1 帧后必须立刻向 `MI_00` 发送 4 条 `POST_FRAME_SEQUENCE` 关闭 `mem freeze` 并打开视频输出，屏幕才会从默认 Logo 切换到自定义画面；之后每推 30 帧补发一条 `B5 00 32` 保活心跳。

### 2. 怎么超轻量获取系统信息？（三路原生采集）
为彻底摆脱庞大的 Electron 与第三方常驻监控软件，[al125/sensors.py](./al125/sensors.py) 采用三路极低开销方案：
- **GPU 温度 / 占用**：`ctypes` 直调 NVIDIA 驱动自带的 `nvml.dll`，免管理员、零子进程、耗时 <1 ms。
- **CPU 实时频率 / 占用**：`ctypes` 直调 Windows `pdh.dll` 英文不变性能计数器（`\Processor Information(_Total)\Processor Frequency × % Processor Performance` 及 `% Processor Time`），与任务管理器一致且免管理员。
- **CPU 真实温度**：Intel/AMD CPU 片内温度位于 **MSR 特权寄存器**，普通进程无法直读。项目内置仅约 260 行 C# 的极简采集助手 [tools/sensor_helper.cs](./tools/sensor_helper.cs)，调用开源 `LibreHardwareMonitorLib` 与微软 WHQL 签名的开源内核驱动 **PawnIO**（仅开启 CPU 传感器，内存 <10 MB），每秒通过管道向 Python 同步输出 `cpu_temp_package`（封装热点）与 `cpu_temp_core_avg`（核心平均），支持托盘一键无缝切换；同时免费自动兼容读取 AIDA64 / HWiNFO64 / Core Temp 共享内存。

### 3. 仪表盘图片是怎么生成的？（2× 超采样 + 静态底板缓存）
[al125/dashboard.py](./al125/dashboard.py) 纯代码使用 **Pillow (`PIL`)** 绘制，零浏览器/Web 引擎开销：
- **2× 超采样抗锯齿**：所有几何图形与字体均在 `480×480`（2 倍画布）上绘制，最后用 `LANCZOS` 滤波缩放到 `240×240`，斜切边、双翼徽标和圆环边缘极其锐利。
- **静态底板预渲染缓存**：启动时将背景、4 个切角卡片、斑马斜纹、翼标及固定文字预渲染缓存为 `_base_canvas`；每秒刷新时只需浅拷贝底板并重绘 5 个动态数字和 2 个动态圆环，单帧渲染仅需 ~3.7 ms。

---

## 硬件安全与防死机警示（二开必读）

> [!CAUTION]
> **1. 严禁对 MS9132 调用 `usb.core.Device.reset()`（USB 总线复位）！**
> MS9132 固件收到 USB Bus Reset 后会**直接假死锁死**，设备管理器中变成「未知 USB 设备（设备描述符请求失败）/`USB\VID_0000&PID_0005`」，且**拔插数据线、整机断电往往都无法恢复**。
> - **代码规范**：释放或重连 `MI_03` 时只允许使用 `usb.util.dispose_resources(dev)`（见 `al125/ms9132_display.py`）。
> - **万一误触后的救砖方法**：用管理员 PowerShell 查找并重启报错设备的父级 USB 集线器：
>   ```powershell
>   pnputil /restart-device "USB\VID_0000&PID_0005\你的设备实例ID"
>   ```

> [!CAUTION]
> **2. 严禁盲猜并写入未验证的 `B6` XDATA 寄存器或尝试任何固件擦写指令！**
> `B5` 指令为只读探测，而 `B6` 指令会直接修改芯片内部 XDATA 寄存器。随意写入未知地址可能导致背光锁死、异常发热甚至损坏配置。除非明确知道寄存器含义并用 `tools/gpio_probe.py` 做好原始值备份，否则不要往 `config.json` 的 `gpio_off_writes` 或 HID 序列里乱填字节。

> [!WARNING]
> **3. 严禁随意改动核心视频协议参数（`0x22` / `VIC=156` / 帧头格式）**
> - **像素格式码固定为 `0x22`（UYVY422）**：改成 `0x11`（RGB888）会导致固件按 720 字节/行错位解析，屏幕出现横向重复 3 次且下半截黑屏的花屏现象。
> - **240×240 面板的 `VIC` 固定为 `156`**：`VIC` 是面板内部时序编号而非分辨率本身，填错会导致持续黑屏或异常频闪（仅更换其他尺寸 MS9132 面板时才需按官方 `WinUsbDisplay` UTF-16 LE 日志核对新的 `VIC`）。
> - **帧头中仅 `x` 和 `width` 除以 16，`height` 为真实像素数（`240 = 0x00F0`）**，写错会导致画面只显示顶部一小条。

> [!WARNING]
> **4. 其他常见致黑屏/失联操作避坑**
> - **禁止双进程同时推流**：推流前务必彻底退出官方 `Myth.Cool`，也不要绕过单实例锁同时跑两个推流程序，否则会互相踢掉 `MI_03` 句柄导致画面闪烁或设备失联。
> - **切勿误删 `MS USB Display`（`libusb0`）驱动**：卸载官方软件不会破坏驱动，但若使用驱动清理工具卸载了 `MI_03` 驱动，需用 **Zadig** 将 `Interface 3` 重新绑定为 **`libusb-win32`**（注意：不是 `WinUSB`）。
> - **避免无意义极限刷帧**：仪表盘推荐 `0.5s ~ 1.0s` 刷新，动图/GIF 建议控制在 `<= 10~15 FPS`，避免长期满载占用 USB 带宽或导致小屏不必要发热。
> - **连续 S3 睡眠后芯片“软假死”排障**：若设备管理器仍显示 `MS USB Display` 正常，但屏幕黑屏、托盘变为琥珀橙未连接且日志出现 `HID Feature Report 返回长度异常: -1` 或 `libusb0: 连到系统上的设备没有发挥作用`，说明 MS9132 固件状态机卡死。优先以管理员 PowerShell 执行 `pnputil /restart-device "<MS9132或其父级USB Hub的实例ID>"`（程序会在 USB 重新上线后自动秒级重连恢复）；若仍无效，请关机并断开主机交流电源 15~30 秒彻底放电冷复位。
> - **`pythonw.exe` 无控制台坑**：后台常驻路径中禁止依赖裸 `print()`（无控制台时 `sys.stdout` 为 `None` 会抛异常退出），统一使用 `logging` 记录日志。

---

## 二次开发与自定义指南

你可以根据自己的动手能力，按以下 4 个层次由浅入深地定制这块屏幕：

### 层次 1：零代码换背景图 / 调方向（改 `config.json`）
在同目录 `config.json` 中填入任意正方形图片路径（程序会自动叠一层半透明暗色遮罩保证数字清晰）并重启：
```json
{
  "dashboard_bg_image": "D:/Pictures/my_wallpaper.png",
  "dashboard_rotation": 0,
  "dashboard_hot_temp": 80
}
```

### 层次 2：换配色主题、字体与字号（改几行常量）
打开 [al125/dashboard.py](./al125/dashboard.py)：
- 修改顶部第 `22~34` 行的 RGB 色彩常量（例如把 `COL_ACCENT` 从金橙 `(245, 162, 24)` 改成赛博青 `(0, 229, 255)` 或 ROG 红 `(255, 42, 68)`）。
- 修改第 `37~46` 行的字体路径以及 `ValkyrieDashboardRenderer.__init__` 中的 6 个字号（画布为 2× 超采样 `480×480`，填写物理目标字号的 2 倍）。
- **零硬件秒级调样式**：改完后无需连屏幕、无需重启托盘，直接运行以下命令 1 秒出预览图：
  ```powershell
  python .\al125_auto_sleep.pyw --preview test.png
  ```

### 层次 3：重排页面布局或新增监控指标（如内存 / 网速 / 时间）
- **调整布局**：在 `al125/dashboard.py` 中，`_build_static_base()` 负责绘制静态边框与固定标签，`render(snap)` 负责绘制动态数值与圆环，直接在 `480×480` 坐标系内修改坐标即可。
- **新增指标**：在 `al125/sensors.py` 的 `SensorSnapshot` 中新增字段并补充采集逻辑（如需主板风扇转速，可在 `tools/sensor_helper.cs` 开启 `IsMotherboardEnabled = true` 并重新运行 `tools/setup_lhm_sensor.ps1` 编译），再在 `render(snap)` 中画出新文字即可。

### 层次 4：彻底显示其他内容（图片相框 / GIF 动图 / 像素时钟 / 天气 / 股票）
由于底层推流与上层渲染完全解耦，你有两种方式将屏幕变成通用 `240×240` 画布：
1. **接入完整托盘与 S3 唤醒自愈**：只需把 `al125/streamer.py` 中的 `self._renderer` 替换为任意实现了 `.render(snap) -> PIL.Image` 的类（例如循环返回 GIF 帧、或绘制当前时间/天气/自定义 API 数据）。
2. **极简 10 行脚本直接推任意 `PIL.Image`**：
   ```python
   import time
   from PIL import Image
   from al125.config import load_config
   from al125.hid_controller import MS9132Controller
   from al125.ms9132_display import MS9132Display

   cfg = load_config()
   ctrl = MS9132Controller(cfg)
   disp = MS9132Display(ctrl, vid=cfg.vid, pid=cfg.pid)
   img = Image.open("my_photo.jpg")  # 任意尺寸均可，底层自动缩放到 240×240 并转 UYVY

   disp.connect()
   try:
       while True:
           disp.push_image(img)      # 每帧耗时仅 ~5ms
           time.sleep(0.5)
   finally:
       disp.close()                  # 安全释放，绝不触发 USB reset
   ```

---

## 不会写代码？让你的 AI Agent 帮你定制

本仓库根目录已内置专门写给 AI 编程助手的规范文件 **[AGENTS.md](./AGENTS.md)**（涵盖架构地图、所有防死机硬件红线与安全测试流程）。即使你完全不会写代码，也可以按以下 3 步让自己的 AI 助手（Antigravity、Cursor、Claude Code、Codex、Windsurf、Copilot 等）安全地帮你改成想要的样子：

### 操作步骤
1. 把本仓库下载/克隆到本地文件夹，并用你的 AI 编程工具打开该文件夹。
2. 告诉 AI：**「先阅读仓库根目录的 `AGENTS.md`，严格遵守里面的 MS9132 硬件安全红线，再按我的需求修改」**。
3. 让 AI 改完后先运行 `python .\al125_auto_sleep.pyw --preview preview.png` 把预览图发给你确认，满意后再重启托盘或运行 `tools\build_release.ps1` 打包新 exe。

### 可直接复制的提示词（Prompt）模板

**模板 A（推荐）：直接发一张参考图 / 主题截图，让 AI 1:1 照着画出来**
> *(在对话框里直接拖入/上传一张你喜欢的副屏主题截图、UI 设计稿或手绘草图，然后发送以下提示词：)*
>
> 请先阅读本仓库的 `AGENTS.md`（严禁修改 `ms9132_display.py` 协议字节，严禁调用 `dev.reset()`）。
> 请帮我把上传的这张参考图 **1:1 复刻**到 `al125/dashboard.py` 中（240×240 物理屏，保持 480×480 2× 超采样抗锯齿和静态底板缓存架构）：
> 1. 先提取参考图的配色、背景氛围、卡片/边框/图标风格、排版比例，并将图里的监控指标映射到 `al125/sensors.py` 的实时数据（若参考图包含目前没有的指标如时间/内存占用，请一并在 `sensors.py` 中补齐）；
> 2. 改完后先运行 `python .\al125_auto_sleep.pyw --preview preview.png`，同时额外渲染一张极值测试图（`100%`、`98°C`、`5600 MHz`）；
> 3. **请你直接读取生成的预览图，并与我上传的参考图逐项对比**，确认布局还原、中文不糊、数字不重叠越界后再把效果图发给我确认；确认满意前不要擅自改动正在运行的后台服务。

**模板 B：一键换主题配色 / 换风格**
> 请先阅读本仓库的 `AGENTS.md`（严禁触碰 `ms9132_display.py` 协议字节，严禁调用 `dev.reset()`）。
> 帮我把 `al125/dashboard.py` 改成「赛博朋克霓虹蓝紫」配色风格，保留当前 5 项监控数据，并把中央 CPU 温度字号再稍微放大一点。
> 改完后先运行 `python .\al125_auto_sleep.pyw --preview preview.png` 并把预览图展示给我确认效果，不要擅自重启正在运行的后台进程。

**模板 C：重新排版并新增内存占用 / 当前时间**
> 请先阅读 `AGENTS.md` 并严格遵守硬件安全规范。
> 我想重新排布 240×240 画面：顶部显示当前时间（HH:MM），中间大字显示 CPU 温度和 GPU 温度，底部显示 CPU 占用和内存占用百分比。
> 请在 `al125/sensors.py` 中增加内存占用采集（优先用原生 Win32 `GlobalMemoryStatusEx` 零额外依赖），修改 `al125/dashboard.py` 完成 2× 超采样排版，并生成 `preview.png`（同时测一下 100% / 98°C 极值不重叠）给我看。

**模板 D：改造成循环播放本地 GIF 动图（或叠加温度水印）**
> 请先阅读 `AGENTS.md`（注意严禁 `dev.reset()` 且帧率不要超过 10 FPS）。
> 请帮我给项目增加一个可选的 GIF 动图播放模式：在 `config.json` 中新增 `display_mode`（`"dashboard"` / `"gif"`）和 `gif_path`，当开启 `"gif"` 模式时循环裁切缩放到 240×240 播放指定 GIF（帧率限制在 10 FPS 以内），同时保留原本的托盘开关屏和 S3 唤醒自动重连功能。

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
