"""Myth.Cool 进程检测与唤醒后可选重启（自愈）模块。"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import subprocess
import time

from .config import AppConfig

logger = logging.getLogger(__name__)

MYTHCOOL_IMAGE_NAME = "MythCool.exe"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
SW_SHOWMINNOACTIVE = 7

# 常见安装路径兜底列表
COMMON_MYTHCOOL_PATHS = [
    Path(r"D:\Program Files (x86)\Myth.Cool\MythCool.exe"),
    Path(r"C:\Program Files (x86)\Myth.Cool\MythCool.exe"),
    Path(r"D:\Program Files\Myth.Cool\MythCool.exe"),
    Path(r"C:\Program Files\Myth.Cool\MythCool.exe"),
]


@dataclass
class RestartResult:
    """Myth.Cool 重启执行结果。"""

    ok: bool
    message: str
    needs_elevation: bool = False


def _run_hidden(args: list[str], timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
    """静默执行子进程，不弹出控制台窗口。"""
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="mbcs",
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def is_mythcool_running() -> bool:
    """检查当前系统中是否有 MythCool.exe 进程存活。"""
    try:
        proc = _run_hidden(
            ["tasklist", "/FI", f"IMAGENAME eq {MYTHCOOL_IMAGE_NAME}", "/FO", "CSV", "/NH"],
            timeout=5.0,
        )
        output = (proc.stdout or "").lower()
        return MYTHCOOL_IMAGE_NAME.lower() in output
    except Exception as exc:
        logger.warning("检测 MythCool.exe 进程失败: %s", exc)
        return False


def find_mythcool_executable(cfg: AppConfig) -> Path | None:
    """定位 MythCool.exe 可执行文件路径。"""
    if cfg.mythcool_path:
        custom = Path(cfg.mythcool_path)
        if custom.is_file():
            return custom
        logger.warning("配置的 mythcool_path 不存在: %s", custom)

    for candidate in COMMON_MYTHCOOL_PATHS:
        if candidate.is_file():
            return candidate

    # 尝试从当前运行进程中读取路径（普通权限下仅当目标进程同权时可读）
    try:
        proc = _run_hidden(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-Process MythCool -ErrorAction SilentlyContinue | Where-Object {$_.Path} | Select-Object -First 1 -ExpandProperty Path)",
            ],
            timeout=5.0,
        )
        found = (proc.stdout or "").strip()
        if found and Path(found).is_file():
            return Path(found)
    except Exception as exc:
        logger.debug("通过进程探测 MythCool 路径失败: %s", exc)

    return None


def restart_mythcool(cfg: AppConfig) -> RestartResult:
    """尝试安全重启 Myth.Cool；若因提权进程拒绝访问，给出清晰诊断而非静默失败。"""
    exe_path = find_mythcool_executable(cfg)
    if exe_path is None:
        msg = "未找到 MythCool.exe 安装路径，请在 config.json 中手动配置 mythcool_path"
        logger.warning(msg)
        return RestartResult(ok=False, message=msg)

    was_running = is_mythcool_running()
    if was_running:
        logger.info("检测到 Myth.Cool 正在运行，尝试温和结束进程...")
        try:
            # 第一阶段：先尝试温和关闭
            _run_hidden(["taskkill", "/IM", MYTHCOOL_IMAGE_NAME], timeout=6.0)
            time.sleep(1.2)
            # 第二阶段：若仍有残留子进程，再尝试强制结束进程树
            if is_mythcool_running():
                force_res = _run_hidden(
                    ["taskkill", "/IM", MYTHCOOL_IMAGE_NAME, "/T", "/F"],
                    timeout=6.0,
                )
                time.sleep(0.8)
                combined_err = f"{force_res.stdout}\n{force_res.stderr}".lower()
                if is_mythcool_running():
                    if "拒绝访问" in combined_err or "access is denied" in combined_err:
                        msg = (
                            "Myth.Cool 以管理员权限运行，当前普通权限无法结束它；"
                            "如需自动重启，请以管理员身份运行本工具，或手动重启 Myth.Cool"
                        )
                        logger.warning(msg)
                        return RestartResult(ok=False, message=msg, needs_elevation=True)
                    msg = f"结束 Myth.Cool 进程失败: {(force_res.stderr or force_res.stdout).strip()}"
                    logger.warning(msg)
                    return RestartResult(ok=False, message=msg)
        except Exception as exc:
            msg = f"结束 Myth.Cool 过程出现异常: {exc}"
            logger.error(msg)
            return RestartResult(ok=False, message=msg)

    try:
        cmd = [str(exe_path), *cfg.mythcool_args]
        startupinfo = subprocess.STARTUPINFO()
        if cfg.mythcool_launch_minimized:
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = SW_SHOWMINNOACTIVE

        subprocess.Popen(
            cmd,
            cwd=str(exe_path.parent),
            startupinfo=startupinfo,
            creationflags=DETACHED_PROCESS,
            close_fds=True,
        )
        msg = f"已重新启动 Myth.Cool ({exe_path.name})"
        logger.info(msg)
        return RestartResult(ok=True, message=msg)
    except OSError as exc:
        # 740 = ERROR_ELEVATION_REQUIRED（目标程序清单强制要求管理员权限）
        if getattr(exc, "winerror", None) == 740:
            msg = "Myth.Cool 要求管理员权限启动，当前普通权限无法直接静默拉起"
            logger.warning(msg)
            return RestartResult(ok=False, message=msg, needs_elevation=True)
        msg = f"启动 Myth.Cool 失败: {exc}"
        logger.error(msg)
        return RestartResult(ok=False, message=msg)
