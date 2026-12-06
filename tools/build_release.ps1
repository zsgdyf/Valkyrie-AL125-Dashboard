<#
.SYNOPSIS
    将瓦尔基里 AL125 独立仪表盘打包为免 Python 的 Windows 绿色便携版 (.exe + .zip)。
.DESCRIPTION
    本脚本同时适用于本机打包与 GitHub Actions 自动发布流水线：
    1. 自动生成黑金机甲图标 assets\al125.ico；
    2. 确保 vendor\lhm\al125_sensor_helper.exe 与 LibreHardwareMonitorLib.dll 已就绪；
    3. 使用 PyInstaller (--onedir --noconsole) 打包 AL125_Dashboard.exe；
    4. 组装绿色便携发布目录（含小白一键 BAT/PS1 脚本、中文使用说明、开源许可证）；
    5. 压缩为 release_out\Valkyrie_AL125_Dashboard_v<Version>_win64.zip 并生成 .sha256。
#>

param(
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

if ([string]::IsNullOrWhiteSpace($Version)) {
    $Version = (& python -c "import al125; print(al125.__version__)").Trim()
}
$VersionTag = if ($Version.StartsWith("v")) { $Version } else { "v$Version" }
$ReleaseName = "Valkyrie_AL125_Dashboard_${VersionTag}_win64"

Write-Host "=== 开始构建 $ReleaseName ===" -ForegroundColor Cyan

# 1. 生成应用程序图标
Write-Host "[1/5] 生成应用图标 assets\al125.ico..." -ForegroundColor Cyan
& python ".\tools\make_icon.py"
if ($LASTEXITCODE -ne 0) { throw "生成图标失败" }

# 2. 确保开源 LHM 温度助手已构建（若当前已存在且未锁则复用；若缺失则自动下载并编译）
$HelperExe = Join-Path $ProjectRoot "vendor\lhm\al125_sensor_helper.exe"
$LhmDll = Join-Path $ProjectRoot "vendor\lhm\LibreHardwareMonitorLib.dll"
if (-not (Test-Path $HelperExe) -or -not (Test-Path $LhmDll)) {
    Write-Host "[2/5] 未检测到 LHM 温度助手，正在自动部署编译..." -ForegroundColor Cyan
    & powershell -ExecutionPolicy Bypass -File ".\tools\setup_lhm_sensor.ps1"
    if ($LASTEXITCODE -ne 0) { throw "部署 LHM 温度助手失败" }
} else {
    Write-Host "[2/5] 已检测到 vendor\lhm\al125_sensor_helper.exe，直接复用。" -ForegroundColor Green
}

# 3. 执行 PyInstaller 打包（--onedir 启动秒开且大幅降低杀毒误报）
Write-Host "[3/5] 正在运行 PyInstaller 打包 AL125_Dashboard.exe..." -ForegroundColor Cyan
if (Test-Path ".\build") { Remove-Item -Recurse -Force ".\build" }
if (Test-Path ".\dist") { Remove-Item -Recurse -Force ".\dist" }

& python -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --noconsole `
    --name "AL125_Dashboard" `
    --icon ".\assets\al125.ico" `
    --hidden-import "usb.backend.libusb0" `
    --hidden-import "usb.backend.libusb1" `
    --hidden-import "hid" `
    --collect-submodules "usb" `
    --collect-binaries "hid" `
    --exclude-module "tkinter" `
    --exclude-module "matplotlib" `
    --exclude-module "scipy" `
    --exclude-module "pytest" `
    ".\al125_auto_sleep.pyw"

if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败" }

# 4. 组装开箱即用的便携发布文件夹
Write-Host "[4/5] 组装便携绿色发布目录..." -ForegroundColor Cyan
$OutRoot = Join-Path $ProjectRoot "release_out"
$StageDir = Join-Path $OutRoot $ReleaseName
if (Test-Path $StageDir) { Remove-Item -Recurse -Force $StageDir }
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null

# 复制 PyInstaller 产物（AL125_Dashboard.exe + _internal）
Copy-Item -Path ".\dist\AL125_Dashboard\*" -Destination $StageDir -Recurse -Force

# 复制开源 LHM 传感器助手及所需 DLL（不打包 PawnIO_setup.exe 避免杀毒误报，改由一键脚本在线拉取官方版）
$StageLhm = Join-Path $StageDir "vendor\lhm"
New-Item -ItemType Directory -Force -Path $StageLhm | Out-Null
Get-ChildItem -Path (Join-Path $ProjectRoot "vendor\lhm") | Where-Object {
    $_.Extension -in @(".dll", ".exe") -and $_.Name -ne "PawnIO_setup.exe"
} | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination $StageLhm -Force
}

# 复制开源协议文件
Copy-Item -Path ".\LICENSE" -Destination (Join-Path $StageDir "LICENSE.txt") -Force

# 生成面向最终用户的便携版辅助脚本（免 Python，双击可用）
$ElevatedPs1 = @'
# 一键注册最高权限登录计划任务（开机零 UAC 弹窗），直读 PawnIO CPU 真实温度并立即启动 AL125_Dashboard.exe
$ErrorActionPreference = "Stop"

$CurrentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
$CurrentPrincipal = New-Object Security.Principal.WindowsPrincipal($CurrentIdentity)
if (-not $CurrentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "正在请求管理员权限以创建开机零弹窗计划任务..." -ForegroundColor Yellow
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`""
    )
    exit 0
}

$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppExe = Join-Path $AppDir "AL125_Dashboard.exe"
$TaskName = "Valkyrie_AL125_Dashboard"

if (-not (Test-Path $AppExe)) {
    Write-Error "未找到主程序：$AppExe"
    exit 1
}

Write-Host "[1/3] 停止已有后台实例..." -ForegroundColor Cyan
Get-Process -Name "AL125_Dashboard", "al125_sensor_helper" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

Write-Host "[2/3] 注册最高权限登录自启计划任务 ($TaskName)..." -ForegroundColor Cyan
$Action = New-ScheduledTaskAction -Execute $AppExe -WorkingDirectory $AppDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentIdentity.Name
$Principal = New-ScheduledTaskPrincipal -UserId $CurrentIdentity.Name -LogonType Interactive -RunLevel Highest
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings `
    -Description "瓦尔基里 AL125 独立 240x240 监控仪表盘（免 Myth.Cool）" -Force | Out-Null

Write-Host "[3/3] 立即启动 AL125 仪表盘服务..." -ForegroundColor Cyan
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 2

Write-Host "`n部署完成！右下角系统托盘与 AL125 屏幕应已亮起实时监控仪表盘。" -ForegroundColor Green
Write-Host "提示：若 CPU 温度显示为 --°C，请先运行「一键安装PawnIO温度驱动.bat」。" -ForegroundColor Yellow
Write-Host "按任意键关闭此窗口..." -ForegroundColor Gray
$null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
'@
[System.IO.File]::WriteAllText((Join-Path $StageDir "install_autostart_elevated.ps1"), $ElevatedPs1, [System.Text.UTF8Encoding]::new($true))

$Utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$InstallBat = "@echo off`r`nchcp 65001 >nul`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0install_autostart_elevated.ps1`"`r`n"
[System.IO.File]::WriteAllText((Join-Path $StageDir "1_一键配置开机自启(推荐).bat"), $InstallBat, $Utf8NoBom)

$UninstallPs1 = @'
# 一键移除 AL125_Dashboard 开机计划任务、注册表自启项并停止后台实例
$ErrorActionPreference = "Stop"

$CurrentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
$CurrentPrincipal = New-Object Security.Principal.WindowsPrincipal($CurrentIdentity)
if (-not $CurrentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`""
    )
    exit 0
}

$TaskName = "Valkyrie_AL125_Dashboard"
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "已移除计划任务：$TaskName" -ForegroundColor Yellow
}

Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "ValkyrieAL125AutoSleep" -ErrorAction SilentlyContinue
Get-Process -Name "AL125_Dashboard", "al125_sensor_helper" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Write-Host "已停止 AL125 后台服务并清理全部自启项。" -ForegroundColor Green
Write-Host "按任意键关闭..." -ForegroundColor Gray
$null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
'@
[System.IO.File]::WriteAllText((Join-Path $StageDir "uninstall_autostart.ps1"), $UninstallPs1, [System.Text.UTF8Encoding]::new($true))

$UninstallBat = "@echo off`r`nchcp 65001 >nul`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0uninstall_autostart.ps1`"`r`n"
[System.IO.File]::WriteAllText((Join-Path $StageDir "3_一键卸载开机自启.bat"), $UninstallBat, $Utf8NoBom)

$PawnPs1 = @'
# 下载并启动官方微软签名开源驱动 PawnIO（用于免第三方软件直读 Intel/AMD CPU 真实温度）
$ErrorActionPreference = "Stop"
$PawnUrl = "https://github.com/namazso/PawnIO.Setup/releases/latest/download/PawnIO_setup.exe"
$TmpExe = Join-Path $env:TEMP "PawnIO_setup.exe"

$Svc = Get-Service -Name "PawnIO" -ErrorAction SilentlyContinue
if ($Svc) {
    Write-Host "本机已安装 PawnIO 驱动（状态：$($Svc.Status)），无需重复安装！" -ForegroundColor Green
} else {
    Write-Host "正在从 GitHub 官方发布页下载 PawnIO 驱动安装程序..." -ForegroundColor Cyan
    Invoke-WebRequest -Uri $PawnUrl -OutFile $TmpExe -UseBasicParsing
    Write-Host "正在启动 PawnIO 安装向导，请在弹出的窗口中完成安装..." -ForegroundColor Yellow
    Start-Process -FilePath $TmpExe -Wait
    Write-Host "PawnIO 安装流程结束！请再运行「1_一键配置开机自启(推荐).bat」即可显示 CPU 温度。" -ForegroundColor Green
}
Write-Host "按任意键关闭..." -ForegroundColor Gray
$null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
'@
[System.IO.File]::WriteAllText((Join-Path $StageDir "install_pawnio.ps1"), $PawnPs1, [System.Text.UTF8Encoding]::new($true))

$PawnBat = "@echo off`r`nchcp 65001 >nul`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0install_pawnio.ps1`"`r`n"
[System.IO.File]::WriteAllText((Join-Path $StageDir "2_一键安装PawnIO温度驱动(可选).bat"), $PawnBat, $Utf8NoBom)

$GuideTxt = @"
============================================================
  瓦尔基里 (Valkyrie) AL125 独立 240x240 监控仪表盘 $VersionTag
  免 Python · 免官方 Myth.Cool · 绿色便携版
============================================================

【适用硬件】
- 瓦尔基里 AL125 等采用宏晶微 MS9132 主控（VID=0x345F, PID=0x9132）的 240x240 散热器屏幕。
- 无需替换驱动：只要系统里已有官方 MS USB Display 驱动（底层为 libusb0）即可直接运行；
  若从未装过驱动，请先用 Zadig 将 "MS USB Display (Interface 3)" 绑定为 libusb-win32。

【快速上手 3 步】
1. 完全退出官方 Myth.Cool（并取消其开机自启），避免占用 USB 画面通道。
2. （推荐）双击运行「2_一键安装PawnIO温度驱动(可选).bat」安装微软签名的开源 PawnIO 驱动，
   用于不依赖任何第三方监控软件直接读取 Intel/AMD CPU 真实温度。
   * 如果你平时常驻 AIDA64（开启共享内存）、HWiNFO64 或 Core Temp，也可跳过此步。
3. 双击运行「1_一键配置开机自启(推荐).bat」确认一次 UAC：
   - 会创建零 UAC 弹窗开机计划任务并立即启动；
   - 屏幕立刻亮起 240x240 黑金机甲监控仪表盘，右下角出现托盘图标。
   * 如仅想临时试用（普通权限），直接双击 AL125_Dashboard.exe 即可。

【常用操作】
- 左键双击托盘图标：一键开屏 / 关屏。
- 右键托盘图标：
  · 一键切换「CPU 温度点位：核心平均 / 封装热点」（默认核心平均，贴近游戏加加等软件）；
  · 随时暂停/恢复仪表盘推流，或手动重连刷新画面；
  · S3 睡眠唤醒后约 2 秒自动重连并恢复监控画面。
- 修改个性化设置（刷新间隔、画面旋转 0/90/180/270°、自定义背景图、高温变色阈值等）：
  编辑同目录下的 config.json 后重启即可。

【卸载方法】
- 双击运行「3_一键卸载开机自启.bat」，然后直接删除本文件夹即可，零系统残留。

项目开源主页：https://github.com/zsgdyf/Valkyrie_AL125_CloseScreen
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "使用说明.txt"), $GuideTxt, [System.Text.UTF8Encoding]::new($true))

$ThirdPartyTxt = @"
第三方开源组件与许可证声明 (Third-Party Licenses)
============================================================

1. LibreHardwareMonitorLib (https://github.com/LibreHardwareMonitor/LibreHardwareMonitor)
   - License: Mozilla Public License 2.0 (MPL-2.0)
   - 用途：由本包内 vendor\lhm\al125_sensor_helper.exe 动态调用，用于采集 CPU/GPU 硬件传感器。

2. PawnIO (https://pawnio.eu / https://github.com/namazso/PawnIO.Setup)
   - 用于安全访问底层硬件温度传感器（由用户按需单独安装）。

3. 协议参考致谢：
   - hogancv/valkyrie-240-lcd (MIT License)
   - itsmylife44/LcdFusion (MIT License)
   - rhgndf/ms912x (GPL-2.0-only, 仅作开源帧头协议参考，未包含其源码)
   - codehz/msdisplay

4. Python 依赖组件：
   - Pillow (HPND / MIT-CMU)
   - NumPy (BSD-3-Clause)
   - PyUSB (BSD-3-Clause)
   - cython-hidapi / hidapi (BSD / GPLv3 / HIDAPI)
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "THIRD_PARTY_LICENSES.txt"), $ThirdPartyTxt, [System.Text.UTF8Encoding]::new($true))

# 5. 打包 ZIP 并生成 SHA256 校验值
Write-Host "[5/5] 正在压缩生成发布包与 SHA256 校验..." -ForegroundColor Cyan
$ZipPath = Join-Path $OutRoot "$ReleaseName.zip"
$ShaPath = "$ZipPath.sha256"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path $StageDir -DestinationPath $ZipPath -CompressionLevel Optimal

$Hash = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
[System.IO.File]::WriteAllText($ShaPath, "$Hash  $ReleaseName.zip`n", [System.Text.UTF8Encoding]::new($false))

$ZipSizeMB = [math]::Round((Get-Item $ZipPath).Length / 1MB, 2)
Write-Host "`n构建成功！" -ForegroundColor Green
Write-Host "  便携目录：$StageDir"
Write-Host "  发布压缩包：$ZipPath ($ZipSizeMB MB)"
Write-Host "  SHA256：$Hash"
