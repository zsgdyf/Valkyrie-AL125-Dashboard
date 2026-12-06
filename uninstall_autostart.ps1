# 一键移除瓦尔基里 AL125 仪表盘与自动休眠工具开机自启（含注册表项与高权限计划任务）并停止后台实例
$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$EntryScript = Join-Path $ProjectDir "al125_auto_sleep.pyw"
$TaskName = "Valkyrie_AL125_Dashboard"

# 1. 移除当前用户开机自启注册表项
if (Test-Path $EntryScript) {
    & python $EntryScript --uninstall-autostart
}

# 2. 若存在高权限计划任务，则一并移除（需要管理员权限）
$ExistingTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($ExistingTask) {
    try {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
        Write-Host "已移除计划任务：$TaskName" -ForegroundColor Yellow
    } catch {
        Write-Host "检测到高权限计划任务 $TaskName，请以管理员身份运行本脚本以移除它。" -ForegroundColor Red
    }
}

# 3. 查找并结束当前运行中的 al125_auto_sleep.pyw 及传感器助手进程
$Targets = Get-CimInstance Win32_Process | Where-Object {
    (($_.Name -match "^pythonw?\.exe$") -and ($_.CommandLine -like "*al125_auto_sleep.pyw*")) -or
    ($_.Name -eq "al125_sensor_helper.exe")
}

if ($Targets) {
    foreach ($proc in $Targets) {
        try {
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
            Write-Host "已停止后台实例 $($proc.Name) (PID=$($proc.ProcessId))。" -ForegroundColor Yellow
        } catch {
            Write-Host "停止 $($proc.Name) (PID=$($proc.ProcessId)) 失败（可能需要管理员权限）。" -ForegroundColor Red
        }
    }
} else {
    Write-Host "未检测到正在运行的 AL125 后台实例。"
}
