"""Windows 当前用户（普通权限）开机自启管理模块。

通过注册表 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run 写入 pythonw.exe 静默启动项，
无需管理员权限即可在托盘菜单中随时切换。
"""

from __future__ import annotations

import logging
from pathlib import Path
import shutil
import sys
import winreg

from .config import PROJECT_ROOT

logger = logging.getLogger(__name__)

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "ValkyrieAL125AutoSleep"
ENTRY_SCRIPT = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else (PROJECT_ROOT / "al125_auto_sleep.pyw")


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
