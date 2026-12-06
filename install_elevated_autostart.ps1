<#
.SYNOPSIS
    一键注册最高权限 Windows 登录计划任务（开机零 UAC 弹窗），直读 PawnIO CPU 真实温度并立即启动 AL125 仪表盘托盘服务。
.DESCRIPTION
    1. 若当前非管理员权限，自动触发一次 UAC 提权以注册任务计划程序。
    2. 清理旧版普通用户注册表自启项并结束旧后台实例，避免冲突。
    3. 创建登录自启计划任务 "Valkyrie_AL125_Dashboard"（RunLevel=Highest，无时间限制，不随电池策略终止）。
    4. 立即启动该计划任务，直接在当前交互式桌面会话挂载系统托盘并点亮 240x240 监控仪表盘。
#>

$ErrorActionPreference = "Stop"

# 若非管理员权限，自动请求一次 UAC 提权重新执行自身
$CurrentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
$CurrentPrincipal = New-Object Security.Principal.WindowsPrincipal($CurrentIdentity)
if (-not $CurrentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "正在请求管理员权限以创建零 UAC 弹窗开机计划任务..." -ForegroundColor Yellow
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", "`"$PSCommandPath`""
    )
    exit 0
}

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$EntryScript = Join-Path $ProjectDir "al125_auto_sleep.pyw"
$TaskName = "Valkyrie_AL125_Dashboard"

if (-not (Test-Path $EntryScript)) {
    Write-Error "未找到主脚本：$EntryScript"
    exit 1
}

# 定位 pythonw.exe
$PythonCmd = Get-Command python -ErrorAction Stop
$PythonExe = $PythonCmd.Source
$PythonW = Join-Path (Split-Path -Parent $PythonExe) "pythonw.exe"
if (-not (Test-Path $PythonW)) {
    $PythonW = $PythonExe
}

Write-Host "[1/4] 清理旧版注册表自启项并停止已有后台实例..." -ForegroundColor Cyan
try { & $PythonExe $EntryScript --uninstall-autostart | Out-Null } catch {}

Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -like "*al125_auto_sleep.pyw*" -or $_.Name -eq "al125_sensor_helper.exe"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 600

# 若 tools\sensor_helper.cs 有更新，自动重新编译 al125_sensor_helper.exe（耗时 <0.5 秒）
$CsFile = Join-Path $ProjectDir "tools\sensor_helper.cs"
$LhmDll = Join-Path $ProjectDir "vendor\lhm\LibreHardwareMonitorLib.dll"
$HelperExe = Join-Path $ProjectDir "vendor\lhm\al125_sensor_helper.exe"
$CscPath = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if ((Test-Path $CsFile) -and (Test-Path $LhmDll) -and (Test-Path $CscPath)) {
    $NeedBuild = (-not (Test-Path $HelperExe)) -or ((Get-Item $CsFile).LastWriteTime -gt (Get-Item $HelperExe).LastWriteTime)
    if ($NeedBuild) {
        Write-Host "    检测到 sensor_helper.cs 已更新，正在重新编译 al125_sensor_helper.exe..." -ForegroundColor Cyan
        & $CscPath /nologo /platform:x64 /target:exe /optimize+ "/reference:$LhmDll" "/out:$HelperExe" "$CsFile"
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "重新编译 sensor_helper.cs 失败，将继续沿用现有版本。"
        }
    }
}

Write-Host "[2/4] 正在注册最高权限登录自启计划任务 ($TaskName)..." -ForegroundColor Cyan
$Action = New-ScheduledTaskAction `
    -Execute $PythonW `
    -Argument "`"$EntryScript`"" `
    -WorkingDirectory $ProjectDir

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentIdentity.Name

$Principal = New-ScheduledTaskPrincipal `
    -UserId $CurrentIdentity.Name `
    -LogonType Interactive `
    -RunLevel Highest

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Principal $Principal `
    -Settings $Settings `
    -Description "瓦尔基里 AL125 独立 240x240 监控仪表盘与自动熄屏服务（免 Myth.Cool，支持 PawnIO 温度直读）" `
    -Force | Out-Null

Write-Host "[3/4] 立即启动 $TaskName 服务..." -ForegroundColor Cyan
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3

Write-Host "[4/4] 验证传感器与服务状态..." -ForegroundColor Cyan
$HelperExe = Join-Path $ProjectDir "vendor\lhm\al125_sensor_helper.exe"
if (Test-Path $HelperExe) {
    $Sample = & $HelperExe --once
    Write-Host "    PawnIO 实测采样：$Sample" -ForegroundColor Green
}

Write-Host "`n全部部署完成！右下角系统托盘与 AL125 屏幕应已点亮完整监控仪表盘。" -ForegroundColor Green
Write-Host "按任意键关闭此窗口..." -ForegroundColor Gray
$null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
