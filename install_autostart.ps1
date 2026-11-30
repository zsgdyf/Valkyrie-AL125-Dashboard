# 一键配置瓦尔基里 AL125 自动休眠工具开机自启并立即后台启动（普通用户权限）
$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$EntryScript = Join-Path $ProjectDir "al125_auto_sleep.pyw"

if (-not (Test-Path $EntryScript)) {
    Write-Error "未找到主脚本: $EntryScript"
    exit 1
}

# 1. 写入当前用户开机自启注册表项
& python $EntryScript --install-autostart
if ($LASTEXITCODE -ne 0) {
    Write-Error "写入开机自启项失败"
    exit $LASTEXITCODE
}

# 2. 使用 pythonw.exe 静默拉起后台常驻托盘（内置单实例锁，重复执行不会多开）
$PythonExe = (Get-Command python).Source
$PythonW = Join-Path (Split-Path -Parent $PythonExe) "pythonw.exe"
if (-not (Test-Path $PythonW)) {
    $PythonW = $PythonExe
}

Start-Process -FilePath $PythonW -ArgumentList "`"$EntryScript`"" -WorkingDirectory $ProjectDir
Write-Host "已启动 AL125 后台托盘服务（若此前已在运行，单实例锁会自动防重）。" -ForegroundColor Green
