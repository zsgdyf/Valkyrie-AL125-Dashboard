<#
.SYNOPSIS
    一键部署 LibreHardwareMonitorLib (v0.9.6) 并编译极简 CPU 温度采集助手，同时可选安装开源签名驱动 PawnIO。
.DESCRIPTION
    1. 下载开源 LibreHardwareMonitor v0.9.6 官方发布包，仅提取所需的 LibreHardwareMonitorLib.dll 及配套依赖至 vendor\lhm\。
    2. 使用 Windows 内置 .NET Framework 4.x 编译器 (csc.exe) 编译 tools\sensor_helper.cs 为 vendor\lhm\al125_sensor_helper.exe。
    3. 检查本机是否已安装开源微软签名驱动 PawnIO；若未安装且传入 -InstallPawnIO，则下载并运行官方安装程序。
#>

param(
    [switch]$InstallPawnIO,
    [switch]$ForceRedownload,
    [switch]$SkipSelfTest
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VendorDir = Join-Path $ProjectRoot "vendor\lhm"
$LhmZipUrl = "https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases/download/v0.9.6/LibreHardwareMonitor.zip"
$PawnIoUrl = "https://github.com/namazso/PawnIO.Setup/releases/download/2.2.0/PawnIO_setup.exe"

New-Item -ItemType Directory -Force -Path $VendorDir | Out-Null

$LhmDll = Join-Path $VendorDir "LibreHardwareMonitorLib.dll"
if ($ForceRedownload -or -not (Test-Path $LhmDll)) {
    Write-Host "[1/3] 正在下载开源 LibreHardwareMonitor v0.9.6..." -ForegroundColor Cyan
    $TmpZip = Join-Path $VendorDir "lhm_tmp.zip"
    $TmpExtract = Join-Path $VendorDir "_extract"
    Invoke-WebRequest -Uri $LhmZipUrl -OutFile $TmpZip -UseBasicParsing
    if (Test-Path $TmpExtract) { Remove-Item -Recurse -Force $TmpExtract }
    Expand-Archive -Path $TmpZip -DestinationPath $TmpExtract -Force

    # 仅保留运行 LibreHardwareMonitorLib.dll 所需的最小 DLL 集合
    Get-ChildItem -Path $TmpExtract -Filter "*.dll" | ForEach-Object {
        Copy-Item -Path $_.FullName -Destination $VendorDir -Force
    }
    Remove-Item -Force $TmpZip
    Remove-Item -Recurse -Force $TmpExtract
    Write-Host "    已提取 LibreHardwareMonitorLib.dll 至 $VendorDir" -ForegroundColor Green
} else {
    Write-Host "[1/3] 已存在 LibreHardwareMonitorLib.dll，跳过下载。" -ForegroundColor Green
}

Write-Host "[2/3] 正在编译轻量级传感器采集助手 al125_sensor_helper.exe..." -ForegroundColor Cyan
$CscPath = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $CscPath)) {
    throw "未找到 Windows 内置 .NET Framework 编译器：$CscPath"
}

$CsFile = Join-Path $PSScriptRoot "sensor_helper.cs"
$OutExe = Join-Path $VendorDir "al125_sensor_helper.exe"
& $CscPath /nologo /platform:x64 /target:exe /optimize+ "/reference:$LhmDll" "/out:$OutExe" "$CsFile"
if ($LASTEXITCODE -ne 0) {
    throw "编译 sensor_helper.cs 失败，退出码：$LASTEXITCODE"
}
Write-Host "    编译成功：$OutExe" -ForegroundColor Green

Write-Host "[3/3] 正在检查开源内核驱动 PawnIO 状态..." -ForegroundColor Cyan
$PawnService = Get-Service -Name "PawnIO" -ErrorAction SilentlyContinue
if ($PawnService) {
    Write-Host "    检测到 PawnIO 已安装（状态：$($PawnService.Status)）。" -ForegroundColor Green
} else {
    Write-Host "    本机尚未安装 PawnIO 驱动。" -ForegroundColor Yellow
    $PawnInstaller = Join-Path $VendorDir "PawnIO_setup.exe"
    if ($InstallPawnIO) {
        if (-not (Test-Path $PawnInstaller)) {
            Write-Host "    正在下载官方 PawnIO v2.2.0 安装程序..." -ForegroundColor Cyan
            Invoke-WebRequest -Uri $PawnIoUrl -OutFile $PawnInstaller -UseBasicParsing
        }
        Write-Host "    正在拉起 PawnIO 安装程序（请在弹出的 UAC 窗口中确认）..." -ForegroundColor Yellow
        Start-Process -FilePath $PawnInstaller -Wait
    } else {
        Write-Host "    如需不依赖 AIDA64/HWiNFO 直接读取 Intel CPU 真实封装温度，请执行：" -ForegroundColor Yellow
        Write-Host "    powershell -ExecutionPolicy Bypass -File .\tools\setup_lhm_sensor.ps1 -InstallPawnIO" -ForegroundColor White
    }
}

if (-not $SkipSelfTest) {
    Write-Host "`n部署完成！正在执行一次快速自检..." -ForegroundColor Cyan
    & $OutExe --once
} else {
    Write-Host "`n部署与编译完成（已跳过硬件自检）。" -ForegroundColor Green
}
