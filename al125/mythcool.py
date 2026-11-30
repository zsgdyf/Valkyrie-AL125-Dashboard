"""Myth.Cool 进程检测、普通权限窗口唤醒刷帧与可选重启自愈模块。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import subprocess
import time

from .config import AppConfig

logger = logging.getLogger(__name__)

MYTHCOOL_IMAGE_NAME = "MythCool.exe"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008

SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWNOACTIVATE = 4
SW_SHOW = 5
SW_MINIMIZE = 6
SW_SHOWMINNOACTIVE = 7
SW_RESTORE = 9

RDW_INVALIDATE = 0x0001
RDW_ALLCHILDREN = 0x0080
RDW_UPDATENOW = 0x0100

# 常见安装路径兜底列表
COMMON_MYTHCOOL_PATHS = [
    Path(r"D:\Program Files (x86)\Myth.Cool\MythCool.exe"),
    Path(r"C:\Program Files (x86)\Myth.Cool\MythCool.exe"),
    Path(r"D:\Program Files\Myth.Cool\MythCool.exe"),
    Path(r"C:\Program Files\Myth.Cool\MythCool.exe"),
]

# Win32 窗口操作 API 绑定（64 位安全）
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindow.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.RedrawWindow.argtypes = [wintypes.HWND, wintypes.LPVOID, wintypes.HRGN, wintypes.UINT]
_user32.RedrawWindow.restype = wintypes.BOOL


@dataclass
class RestartResult:
    """Myth.Cool 唤醒或重启执行结果。"""

    ok: bool
    message: str
    needs_elevation: bool = False


@dataclass
class _WindowCandidate:
    """候选 Myth.Cool 窗口描述。"""

    hwnd: int
    pid: int
    class_name: str
    title: str
    visible: bool
    iconic: bool
    width: int
    height: int
    score: int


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


def get_mythcool_pids() -> set[int]:
    """获取当前系统中所有 MythCool.exe 的进程 ID 集合。"""
    pids: set[int] = set()
    try:
        proc = _run_hidden(
            ["tasklist", "/FI", f"IMAGENAME eq {MYTHCOOL_IMAGE_NAME}", "/FO", "CSV", "/NH"],
            timeout=5.0,
        )
        for line in (proc.stdout or "").splitlines():
            parts = [p.strip().strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == MYTHCOOL_IMAGE_NAME.lower():
                try:
                    pids.add(int(parts[1]))
                except ValueError:
                    pass
    except Exception as exc:
        logger.warning("获取 MythCool.exe PID 失败: %s", exc)
    return pids


def is_mythcool_running() -> bool:
    """检查当前系统中是否有 MythCool.exe 进程存活。"""
    return bool(get_mythcool_pids())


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

    # 尝试从当前运行进程中读取路径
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


def _find_mythcool_main_window(pids: set[int]) -> _WindowCandidate | None:
    """枚举当前交互桌面中属于 MythCool.exe 的主界面窗口（按特征评分择优）。"""
    if not pids:
        return None

    candidates: list[_WindowCandidate] = []
    cls_buf = ctypes.create_unicode_buffer(256)
    title_buf = ctypes.create_unicode_buffer(256)

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids:
            return True

        _user32.GetClassNameW(hwnd, cls_buf, 256)
        _user32.GetWindowTextW(hwnd, title_buf, 256)
        cls_name = cls_buf.value
        title = title_buf.value
        visible = bool(_user32.IsWindowVisible(hwnd))
        iconic = bool(_user32.IsIconic(hwnd))

        rect = wintypes.RECT()
        width = height = 0
        if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            width = max(0, rect.right - rect.left)
            height = max(0, rect.bottom - rect.top)

        # 过滤纯系统辅助/消息隐藏类窗口
        cls_lower = cls_name.lower()
        if cls_lower in ("ime", "msctfime ui", "tooltips_class32", "chrome_widgetwin_0"):
            return True

        score = 0
        if cls_lower == "chrome_widgetwin_1":
            score += 50
        if any(kw in title.lower() for kw in ("myth", "valkyrie", "瓦尔基里", "水冷定制监控")):
            score += 40
        elif title.strip():
            score += 15
        if width >= 300 and height >= 200:
            score += 25
        elif width > 0 and height > 0:
            score += 5
        if visible:
            score += 10

        if score > 0:
            candidates.append(
                _WindowCandidate(
                    hwnd=hwnd,
                    pid=pid.value,
                    class_name=cls_name,
                    title=title,
                    visible=visible,
                    iconic=iconic,
                    width=width,
                    height=height,
                    score=score,
                )
            )
        return True

    _user32.EnumWindows(_WNDENUMPROC(_enum_cb), 0)
    if not candidates:
        return None
    candidates.sort(key=lambda item: item.score, reverse=True)
    return candidates[0]


def open_mythcool(cfg: AppConfig) -> RestartResult:
    """像双击桌面快捷方式一样直接打开 Myth.Cool（用于唤醒后快速恢复画面）。"""
    exe_path = find_mythcool_executable(cfg)
    if exe_path is None:
        msg = "未找到 MythCool.exe 安装路径，请在 config.json 中手动配置 mythcool_path"
        logger.warning(msg)
        return RestartResult(ok=False, message=msg)

    try:
        os.startfile(str(exe_path))
        msg = f"已请求打开 Myth.Cool ({exe_path.name})"
        logger.info(msg)
        return RestartResult(ok=True, message=msg)
    except OSError as exc:
        msg = f"打开 Myth.Cool 失败: {exc}"
        logger.error(msg)
        return RestartResult(ok=False, message=msg)


def _launch_mythcool_signal(exe_path: Path, args: list[str], minimized: bool = False) -> None:
    """以普通用户权限启动 MythCool.exe（若已运行则触发其单实例 second-instance 唤醒主窗口）。"""
    startupinfo = subprocess.STARTUPINFO()
    if minimized:
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = SW_SHOWMINNOACTIVE

    subprocess.Popen(
        [str(exe_path), *args],
        cwd=str(exe_path.parent),
        startupinfo=startupinfo,
        creationflags=DETACHED_PROCESS,
        close_fds=True,
    )


def poke_mythcool_window(cfg: AppConfig) -> RestartResult:
    """普通权限温和自愈：直接唤起已运行的 Myth.Cool 主窗口触发刷帧，停留片刻后自动收回后台。

    注意：
    - 严禁在已找到主窗口时重复拉起 MythCool.exe（否则会触发 Myth.Cool 启动时的 UAC 提权弹窗，
      且 UAC 确认后会晚于收回倒计时把窗口再次弹回桌面）。
    - 纯 Win32 API（ShowWindow / RedrawWindow）操作普通权限主窗口，零 UAC 弹窗。
    """
    prev_fg = _user32.GetForegroundWindow()
    pids = get_mythcool_pids()
    win = _find_mythcool_main_window(pids)

    if win is None:
        if not pids:
            msg = "当前未检测到 Myth.Cool 运行，跳过无感唤起刷帧（避免触发 UAC）"
        else:
            msg = "Myth.Cool 正在运行但未找到可唤起的主界面窗口，请手动打开一次 Myth.Cool"
        logger.warning(msg)
        return RestartResult(ok=False, message=msg)

    was_visible = win.visible
    was_iconic = win.iconic

    logger.info(
        "找到 Myth.Cool 主窗口 (HWND=0x%X, PID=%d, class=%s, title=%r, visible=%s, iconic=%s)，正在唤起触发刷帧",
        win.hwnd,
        win.pid,
        win.class_name,
        win.title,
        win.visible,
        win.iconic,
    )

    if win.iconic:
        _user32.ShowWindow(win.hwnd, SW_RESTORE)
    elif not win.visible:
        _user32.ShowWindow(win.hwnd, SW_SHOWNORMAL)
    else:
        _user32.ShowWindow(win.hwnd, SW_SHOW)

    _user32.RedrawWindow(win.hwnd, None, None, RDW_INVALIDATE | RDW_UPDATENOW | RDW_ALLCHILDREN)

    now_visible = bool(_user32.IsWindowVisible(win.hwnd))
    if not now_visible:
        msg = (
            f"未能唤起 Myth.Cool 主窗口 (PID={win.pid})：目标进程为管理员权限，"
            "当前普通权限被 Windows UIPI 拦截；如需无 UAC 弹窗自动唤起刷帧，请以最高权限计划任务运行本工具"
        )
        logger.warning(msg)
        return RestartResult(ok=False, message=msg, needs_elevation=True)

    hold_sec = max(0.5, float(cfg.mythcool_poke_hold_sec))
    logger.info("保持 Myth.Cool 窗口就绪 %.1f 秒以完成刷帧（visible=%s）...", hold_sec, now_visible)
    time.sleep(hold_sec)

    # 仅在原本窗口不是正常前台可见状态时自动收回，避免打断用户自己手动打开的操作
    if _user32.IsWindow(win.hwnd):
        if not was_visible or was_iconic:
            if cfg.mythcool_hide_mode == "minimize" or (was_visible and was_iconic):
                _user32.ShowWindow(win.hwnd, SW_MINIMIZE)
                logger.info("已将 Myth.Cool 窗口自动最小化收回 (HWND=0x%X)", win.hwnd)
            else:
                _user32.ShowWindow(win.hwnd, SW_HIDE)
                still_vis = bool(_user32.IsWindowVisible(win.hwnd))
                if still_vis:
                    _user32.ShowWindow(win.hwnd, SW_MINIMIZE)
                    logger.info("SW_HIDE 后窗口仍可见，已降级为最小化收回 (HWND=0x%X)", win.hwnd)
                else:
                    logger.info("已将 Myth.Cool 窗口自动隐藏回后台 (HWND=0x%X)", win.hwnd)

        # 尽量归还原本的前台焦点窗口
        if prev_fg and prev_fg != win.hwnd and _user32.IsWindow(prev_fg) and _user32.IsWindowVisible(prev_fg):
            _user32.SetForegroundWindow(prev_fg)

    msg = "已自动唤起 Myth.Cool 窗口触发刷帧并收回后台"
    logger.info(msg)
    return RestartResult(ok=True, message=msg)


def restart_mythcool(cfg: AppConfig) -> RestartResult:
    """尝试安全重启 Myth.Cool；若因权限拒绝访问，给出清晰诊断而非静默失败。"""
    exe_path = find_mythcool_executable(cfg)
    if exe_path is None:
        msg = "未找到 MythCool.exe 安装路径，请在 config.json 中手动配置 mythcool_path"
        logger.warning(msg)
        return RestartResult(ok=False, message=msg)

    was_running = is_mythcool_running()
    if was_running:
        logger.info("检测到 Myth.Cool 正在运行，尝试温和结束进程...")
        try:
            _run_hidden(["taskkill", "/IM", MYTHCOOL_IMAGE_NAME], timeout=6.0)
            time.sleep(1.2)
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
                            "Myth.Cool 以更高权限运行，当前普通权限无法结束它；"
                            "建议改用温和唤起刷帧模式，或以管理员身份运行本工具"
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
        _launch_mythcool_signal(exe_path, cfg.mythcool_args, minimized=cfg.mythcool_launch_minimized)
        msg = f"已重新启动 Myth.Cool ({exe_path.name})"
        logger.info(msg)
        return RestartResult(ok=True, message=msg)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740:
            msg = "Myth.Cool 要求管理员权限启动，当前普通权限无法直接静默拉起"
            logger.warning(msg)
            return RestartResult(ok=False, message=msg, needs_elevation=True)
        msg = f"启动 Myth.Cool 失败: {exc}"
        logger.error(msg)
        return RestartResult(ok=False, message=msg)


def heal_mythcool_on_wake(cfg: AppConfig) -> RestartResult | None:
    """按配置执行 S3 唤醒后的 Myth.Cool 自愈策略。"""
    action = cfg.mythcool_wake_action
    if action == "none":
        return None
    if action == "restart":
        return restart_mythcool(cfg)
    return poke_mythcool_window(cfg)
