# 一键移除瓦尔基里 AL125 自动休眠工具开机自启并停止后台实例
$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$EntryScript = Join-Path $ProjectDir "al125_auto_sleep.pyw"

# 1. 移除当前用户开机自启注册表项
if (Test-Path $EntryScript) {
    & python $EntryScript --uninstall-autostart
}

# 2. 查找并结束当前运行中的 al125_auto_sleep.pyw 进程
$Targets = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -match "^pythonw?\.exe$") -and ($_.CommandLine -like "*al125_auto_sleep.pyw*")
}

if ($Targets) {
    foreach ($proc in $Targets) {
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "已停止后台实例 (PID=$($proc.ProcessId))。" -ForegroundColor Yellow
    }
} else {
    Write-Host "未检测到正在运行的 AL125 后台实例。"
}
