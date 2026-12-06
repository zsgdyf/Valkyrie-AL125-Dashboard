"""Windows 开机自启管理模块（兼容当前用户注册表与最高权限计划任务）。

- 普通权限模式：通过注册表 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run 写入静默启动项，
  无需管理员权限即可在托盘菜单中随时切换。
- 推荐提权模式：通过 install_elevated_autostart.ps1 注册登录计划任务 Valkyrie_AL125_Dashboard，
  模块可自动识别该计划任务状态，防止托盘重复写入注册表造成双自启冲突。
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path
import shutil
import subprocess
import sys
import time
import winreg

from .config import PROJECT_ROOT

logger = logging.getLogger(__name__)

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "ValkyrieAL125AutoSleep"
ELEVATED_TASK_NAME = "Valkyrie_AL125_Dashboard"
ENTRY_SCRIPT = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else (PROJECT_ROOT / "al125_auto_sleep.pyw")

_TASK_CACHE_TS: float = 0.0
_TASK_CACHE_VAL: bool = False


def find_pythonw_executable() -> Path:
    """查找当前 Python 环境对应的 pythonw.exe（无控制台窗口解释器）。"""
    current = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return current
    if current.name.lower() == "pythonw.exe" and current.is_file():
        return current

    sibling = current.with_name("pythonw.exe")
    if sibling.is_file():
        return sibling

    found = shutil.which("pythonw")
    if found:
        return Path(found)

    return current


def build_autostart_command(script_path: Path = ENTRY_SCRIPT) -> str:
    """构造写入注册表的静默启动命令行（兼容 PyInstaller 打包 exe 与源码 .pyw）。"""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    pythonw = find_pythonw_executable()
    return f'"{pythonw}" "{script_path.resolve()}"'


def get_autostart_command() -> str | None:
    """读取当前已注册的自启命令行；未启用则返回 None。"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return str(val)
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("读取开机自启注册表项失败: %s", exc)
        return None


def is_autostart_enabled(script_path: Path = ENTRY_SCRIPT) -> bool:
    """判断当前开机自启是否已启用且指向本脚本。"""
    current_val = get_autostart_command()
    if not current_val:
        return False
    return str(script_path.resolve()).lower() in current_val.lower()


def enable_autostart(script_path: Path = ENTRY_SCRIPT) -> str:
    """启用当前用户开机自启，返回写入的命令行。"""
    cmd = build_autostart_command(script_path)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, cmd)
    logger.info("已启用开机自启: %s", cmd)
    return cmd


def disable_autostart() -> bool:
    """禁用当前用户开机自启；若原本不存在则返回 False。"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
        logger.info("已禁用开机自启")
        return True
    except FileNotFoundError:
        return False


def set_autostart(enabled: bool, script_path: Path = ENTRY_SCRIPT) -> bool:
    """按目标状态切换开机自启，返回切换后的实际状态。"""
    if enabled:
        enable_autostart(script_path)
        return True
    disable_autostart()
    return False


def is_scheduled_task_enabled(
    task_name: str = ELEVATED_TASK_NAME,
    cache_ttl_sec: float = 30.0,
    force_refresh: bool = False,
) -> bool:
    """无黑框查询推荐的最高权限登录计划任务是否已注册且处于启用状态。"""
    global _TASK_CACHE_TS, _TASK_CACHE_VAL

    now = time.monotonic()
    if (
        not force_refresh
        and task_name == ELEVATED_TASK_NAME
        and _TASK_CACHE_TS > 0.0
        and (now - _TASK_CACHE_TS) < cache_ttl_sec
    ):
        return _TASK_CACHE_VAL

    enabled = False
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(
            ["schtasks", "/Query", "/TN", task_name, "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="ignore",
            timeout=2.0,
            creationflags=creation_flags,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            # CSV 格式通常为: "\Valkyrie_AL125_Dashboard","N/A","Running"
            rows = list(csv.reader(proc.stdout.strip().splitlines()))
            if rows and rows[0]:
                status = rows[0][-1].strip().lower()
                enabled = status not in ("disabled", "已禁用")
            else:
                enabled = True
    except Exception as exc:
        logger.debug("查询开机计划任务 %s 状态失败: %s", task_name, exc)
        enabled = False

    if task_name == ELEVATED_TASK_NAME:
        _TASK_CACHE_TS = now
        _TASK_CACHE_VAL = enabled
    return enabled


def get_autostart_mode(
    script_path: Path = ENTRY_SCRIPT,
    force_refresh: bool = False,
) -> str:
    """返回当前生效的自启模式：'scheduled_task' | 'registry' | 'none'。"""
    if is_scheduled_task_enabled(force_refresh=force_refresh):
        return "scheduled_task"
    if is_autostart_enabled(script_path):
        return "registry"
    return "none"
