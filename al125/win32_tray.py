"""纯原生 Win32 API 后台常驻服务：单实例互斥锁、电源/热插拔监听与轻量系统托盘。

零第三方 GUI 依赖，直接复用顶层隐藏窗口消息循环处理：
- WM_POWERBROADCAST（S3 睡眠息屏 / 唤醒异步恢复）
- WM_ENDSESSION（关机/注销息屏）
- WM_DEVICECHANGE（USB 重枚举状态刷新）
- TaskbarCreated（资源管理器重启后自动恢复托盘图标）
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import logging
import os
import queue
import subprocess
import threading
import time

from .autostart import get_autostart_mode, is_autostart_enabled, is_scheduled_task_enabled, set_autostart
from .config import AppConfig, DEFAULT_CONFIG_PATH, DEFAULT_LOG_DIR, save_config
from .hid_controller import DeviceState, MS9132Controller
from .mythcool import heal_mythcool_on_wake
from .streamer import DashboardStreamer, StreamerStatus

logger = logging.getLogger(__name__)

# ---- Win32 常量定义 ----
ERROR_ALREADY_EXISTS = 183
MUTEX_NAME = "Local\\Valkyrie_AL125_AutoSleep_Mutex"

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_COMMAND = 0x0111
WM_TIMER = 0x0113
WM_POWERBROADCAST = 0x0218
WM_DEVICECHANGE = 0x0219
WM_APP = 0x8000

TIMER_TRAY_RETRY = 1
TRAY_RETRY_INTERVAL_MS = 3000
TRAY_MAX_RETRIES = 20

WM_TRAY_CALLBACK = WM_APP + 1
WM_APP_REFRESH_TRAY = WM_APP + 10
WM_APP_SHOW_BALLOON = WM_APP + 11

WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
DBT_DEVNODES_CHANGED = 0x0007

# 托盘图标常量
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001
NIIF_WARNING = 0x00000002

# 菜单常量
MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_CHECKED = 0x00000008
MF_POPUP = 0x00000010
MF_SEPARATOR = 0x00000800
MF_BYCOMMAND = 0x00000000
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_RETURNCMD = 0x0100

# GDI DIB 常量
BI_RGB = 0
DIB_RGB_COLORS = 0

# 右键菜单命令 ID（单选组保持连续编号以配合 CheckMenuRadioItem）
IDM_STATUS = 1001
IDM_METRICS = 1002
IDM_TEMP_SOURCE_INFO = 1003

IDM_TOGGLE_SCREEN = 1010
IDM_RECONNECT_DASHBOARD = 1011

IDM_ROT_0 = 1020
IDM_ROT_90 = 1021
IDM_ROT_180 = 1022
IDM_ROT_270 = 1023
IDM_FLIP_H = 1025
IDM_FLIP_V = 1026

IDM_REFRESH_05 = 1030
IDM_REFRESH_10 = 1031
IDM_REFRESH_20 = 1032

IDM_TEMP_CORE_AVG = 1040
IDM_TEMP_PACKAGE = 1041
IDM_TEMP_CORE_MAX = 1042
IDM_FREQ_PDH_PCORE = 1044
IDM_FREQ_PDH = 1045
IDM_FREQ_LHM_MAX = 1046
IDM_TOGGLE_DASHBOARD = 1049

IDM_TOGGLE_AUTOSTART = 1050
IDM_AUTOSTART_TASK_INFO = 1051
IDM_OPEN_CONFIG = 1052
IDM_RELOAD_CONFIG = 1053
IDM_OPEN_LOG_DIR = 1054

IDM_EXIT = 1099

_ROTATION_CMD_MAP: dict[int, int] = {
    IDM_ROT_0: 0,
    IDM_ROT_90: 90,
    IDM_ROT_180: 180,
    IDM_ROT_270: 270,
}
_REFRESH_CMD_MAP: dict[int, float] = {
    IDM_REFRESH_05: 0.5,
    IDM_REFRESH_10: 1.0,
    IDM_REFRESH_20: 2.0,
}
_TEMP_MODE_CMD_MAP: dict[int, tuple[str, str]] = {
    IDM_TEMP_CORE_AVG: ("core_average", "核心平均温度 (Core Average)"),
    IDM_TEMP_PACKAGE: ("package", "封装热点温度 (CPU Package)"),
    IDM_TEMP_CORE_MAX: ("core_max", "最高核心温度 (Core Max)"),
}
_FREQ_SRC_CMD_MAP: dict[int, tuple[str, str]] = {
    IDM_FREQ_PDH_PCORE: ("pdh_pcore", "性能核平均频率 (P-Core)"),
    IDM_FREQ_PDH: ("pdh", "全核动态频率 (PDH)"),
    IDM_FREQ_LHM_MAX: ("lhm_max", "单核最高睿频 (LHM)"),
}

# ---- 64 位安全的 Win32 类型与结构体声明 ----
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


# 必须使用 use_last_error=True，避免 ctypes 内部重置线程 LastError
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

# 绑定 API 函数签名（保证 64 位指针不被截断）
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
kernel32.ReleaseMutex.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
user32.UnregisterClassW.restype = wintypes.BOOL
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.RegisterWindowMessageW.restype = wintypes.UINT
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.CheckMenuRadioItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.CheckMenuRadioItem.restype = wintypes.BOOL
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.DestroyMenu.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.TrackPopupMenuEx.argtypes = [
    wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
]
user32.TrackPopupMenuEx.restype = wintypes.BOOL
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
user32.CreateIconIndirect.restype = wintypes.HICON
user32.DestroyIcon.argtypes = [wintypes.HICON]
user32.DestroyIcon.restype = wintypes.BOOL
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
user32.KillTimer.restype = wintypes.BOOL

gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, wintypes.LPVOID]
gdi32.CreateBitmap.restype = wintypes.HBITMAP
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL

shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


class SingleInstanceMutex:
    """基于 Win32 Named Mutex 的单实例防重锁。"""

    def __init__(self, name: str = MUTEX_NAME) -> None:
        self._name = name
        self._handle: wintypes.HANDLE | None = None

    def acquire(self) -> bool:
        """尝试获取单实例锁；若已有实例在运行则返回 False。"""
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, False, self._name)
        err = ctypes.get_last_error()
        if not handle:
            raise OSError(f"CreateMutexW 失败，Win32 错误码={err}")
        if err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        """释放并关闭互斥锁句柄。"""
        if self._handle:
            try:
                kernel32.ReleaseMutex(self._handle)
            except Exception:
                pass
            try:
                kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


def _create_monitor_icon(
    screen_rgb: tuple[int, int, int],
    bezel_rgb: tuple[int, int, int],
    led_rgb: tuple[int, int, int],
) -> wintypes.HICON:
    """使用纯 Win32 GDI 在内存中绘制 32x32 迷你显示器图标（无需外部 .ico 或 Pillow）。"""
    size = 32
    # 32 位 BGRA 像素缓冲区（自顶向下，biHeight 为负值）
    pixels = bytearray(size * size * 4)

    def set_px(x: int, y: int, rgb: tuple[int, int, int], alpha: int = 255) -> None:
        if 0 <= x < size and 0 <= y < size:
            idx = (y * size + x) * 4
            pixels[idx] = rgb[2]      # B
            pixels[idx + 1] = rgb[1]  # G
            pixels[idx + 2] = rgb[0]  # R
            pixels[idx + 3] = alpha   # A

    def fill_rect(x0: int, y0: int, x1: int, y1: int, rgb: tuple[int, int, int]) -> None:
        for yy in range(y0, y1):
            for xx in range(x0, x1):
                set_px(xx, yy, rgb, 255)

    # 1. 绘制圆角显示器外框 (x: 2..30, y: 4..24)
    fill_rect(3, 4, 29, 24, bezel_rgb)
    fill_rect(2, 5, 30, 23, bezel_rgb)

    # 2. 绘制屏幕内部区域 (x: 5..27, y: 7..20)
    fill_rect(5, 7, 27, 20, screen_rgb)

    # 3. 左上角加一道轻微高光，提升视觉辨识度
    hl = (
        min(255, screen_rgb[0] + 45),
        min(255, screen_rgb[1] + 45),
        min(255, screen_rgb[2] + 45),
    )
    fill_rect(6, 8, 13, 10, hl)

    # 4. 底部边框中央状态指示灯
    fill_rect(14, 21, 18, 23, led_rgb)

    # 5. 显示器支架与底座
    fill_rect(13, 24, 19, 27, bezel_rgb)
    fill_rect(9, 27, 23, 29, bezel_rgb)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = size
    bmi.bmiHeader.biHeight = -size  # 负高度表示 top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    bits_ptr = ctypes.c_void_p()
    hbm_color = gdi32.CreateDIBSection(
        None, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0
    )
    if not hbm_color or not bits_ptr.value:
        raise OSError("CreateDIBSection 创建托盘图标位图失败")

    ctypes.memmove(bits_ptr.value, (ctypes.c_ubyte * len(pixels)).from_buffer(pixels), len(pixels))
    # 显式传入全零 1bpp 掩码，避免未初始化内存导致高 DPI 下图标花点
    mask_bytes = (ctypes.c_ubyte * ((size * size) // 8))()
    hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, ctypes.byref(mask_bytes))

    icon_info = ICONINFO()
    icon_info.fIcon = True
    icon_info.hbmMask = hbm_mask
    icon_info.hbmColor = hbm_color

    hicon = user32.CreateIconIndirect(ctypes.byref(icon_info))
    gdi32.DeleteObject(hbm_color)
    if hbm_mask:
        gdi32.DeleteObject(hbm_mask)

    if not hicon:
        raise OSError("CreateIconIndirect 创建图标失败")
    return hicon


class TrayWatcherApp:
    """AL125 后台电源监听 + 系统托盘常驻主应用。"""

    WINDOW_CLASS = "ValkyrieAL125TrayWatcher"
    TRAY_UID = 1

    def __init__(
        self,
        cfg: AppConfig,
        controller: MS9132Controller,
        streamer: DashboardStreamer | None = None,
    ) -> None:
        self._cfg = cfg
        self._ctrl = controller
        self._streamer = streamer or DashboardStreamer(cfg, controller)
        self._hwnd: wintypes.HWND | None = None
        self._hinst: wintypes.HMODULE | None = None
        self._wndproc_ref: WNDPROC | None = None
        self._taskbar_created_msg: int = 0
        self._tray_added = False
        self._tray_retry_count = 0
        self._icons: dict[str, wintypes.HICON] = {}
        self._balloon_queue: queue.Queue[tuple[str, str, int]] = queue.Queue()
        self._device_change_timer: threading.Timer | None = None
        self._device_change_lock = threading.Lock()

        # 绑定控制器与推流器状态回调 -> 线程安全投递到 UI 线程刷新托盘
        self._ctrl.set_state_callback(self._on_device_state_changed)
        self._streamer.set_status_callback(self._on_streamer_status_changed)

    def _init_icons(self) -> None:
        """初始化 4 种状态的内存矢量图标。"""
        self._icons = {
            # 已连接且亮屏：青绿色屏幕 + 亮白指示灯
            "on": _create_monitor_icon((34, 197, 94), (45, 55, 72), (240, 253, 244)),
            # 已连接且已熄屏：暗黑屏幕 + 暗红待机灯
            "off": _create_monitor_icon((24, 24, 27), (100, 116, 139), (239, 68, 68)),
            # 已连接但尚未触发过开关：清爽天蓝色屏幕
            "unknown": _create_monitor_icon((56, 189, 248), (45, 55, 72), (224, 242, 254)),
            # 未检测到设备：琥珀橙告警配色
            "offline": _create_monitor_icon((245, 158, 11), (120, 53, 15), (254, 243, 199)),
        }

    def _destroy_icons(self) -> None:
        for hicon in self._icons.values():
            if hicon:
                user32.DestroyIcon(hicon)
        self._icons.clear()

    def _pick_icon(self, state: DeviceState) -> wintypes.HICON:
        if not state.connected:
            return self._icons["offline"]
        return self._icons.get(state.screen_state, self._icons["unknown"])

    def _build_tooltip(self, state: DeviceState) -> str:
        st_stream = self._streamer.status
        line2 = st_stream.metrics_summary() if st_stream.enabled else state.status_summary()
        tip = f"瓦尔基里 AL125 仪表盘\n{state.status_summary()}\n{line2}"
        return tip[:127]

    def _make_nid(self, flags: int, state: DeviceState | None = None) -> NOTIFYICONDATAW:
        st = state or self._ctrl.state
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = self.TRAY_UID
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY_CALLBACK
        nid.hIcon = self._pick_icon(st)
        nid.szTip = self._build_tooltip(st)
        return nid

    def _add_tray_icon(self) -> None:
        if not self._hwnd:
            return
        nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        ok = shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self._tray_added = bool(ok)
        if ok:
            self._tray_retry_count = 0
            user32.KillTimer(self._hwnd, TIMER_TRAY_RETRY)
            logger.info("系统托盘图标已挂载")
        else:
            err = ctypes.get_last_error()
            if self._tray_retry_count == 0:
                logger.warning("暂未挂载系统托盘图标（任务栏可能尚未就绪，Win32 错误码=%s），将自动重试", err)
            if self._tray_retry_count < TRAY_MAX_RETRIES:
                self._tray_retry_count += 1
                user32.SetTimer(self._hwnd, TIMER_TRAY_RETRY, TRAY_RETRY_INTERVAL_MS, None)
            else:
                user32.KillTimer(self._hwnd, TIMER_TRAY_RETRY)
                logger.warning("系统托盘图标重试 %d 次仍未成功，将等待 TaskbarCreated 事件自动恢复", TRAY_MAX_RETRIES)

    def _refresh_tray_icon(self) -> None:
        if not self._hwnd:
            return
        if not self._tray_added:
            self._add_tray_icon()
            return
        nid = self._make_nid(NIF_ICON | NIF_TIP)
        if not shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)):
            # 若任务栏重建导致旧句柄失效，重新添加
            self._add_tray_icon()

    def _remove_tray_icon(self) -> None:
        if not self._hwnd or not self._tray_added:
            return
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = self.TRAY_UID
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        self._tray_added = False

    def _flush_balloon_queue(self) -> None:
        if not self._hwnd or not self._tray_added:
            return
        while True:
            try:
                title, text, icon_flag = self._balloon_queue.get_nowait()
            except queue.Empty:
                break
            if not self._cfg.show_tray_notifications:
                continue
            nid = self._make_nid(NIF_INFO)
            nid.szInfoTitle = title[:63]
            nid.szInfo = text[:255]
            nid.dwInfoFlags = icon_flag
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def post_balloon(self, title: str, text: str, warning: bool = False) -> None:
        """线程安全地请求在系统托盘弹出气泡提示。"""
        if not self._cfg.show_tray_notifications:
            return
        self._balloon_queue.put((title, text, NIIF_WARNING if warning else NIIF_INFO))
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_APP_SHOW_BALLOON, 0, 0)

    def _on_device_state_changed(self, _state: DeviceState) -> None:
        """控制器状态更新时投递到主线程刷新托盘图标。"""
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_APP_REFRESH_TRAY, 0, 0)

    def _on_streamer_status_changed(self, _status: StreamerStatus) -> None:
        """推流器状态更新时投递到主线程刷新托盘提示。"""
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_APP_REFRESH_TRAY, 0, 0)

    def _probe_and_maybe_reconnect(self) -> None:
        """USB 设备变动后重新探测，若设备重新上线且推流处于等待状态则立即唤醒重连。"""
        state = self._ctrl.probe_device()
        stream_st = self._streamer.status
        if state.connected and stream_st.enabled and not stream_st.paused and not stream_st.streaming:
            logger.info("检测到 MS9132 设备重新上线，立即唤醒仪表盘重连")
            self._streamer.request_reconnect()

    def _schedule_device_probe(self, delay_sec: float = 1.0) -> None:
        """对高频 WM_DEVICECHANGE 做防抖合并后再探测设备。"""
        with self._device_change_lock:
            if self._device_change_timer is not None:
                self._device_change_timer.cancel()
            timer = threading.Timer(delay_sec, self._probe_and_maybe_reconnect)
            timer.daemon = True
            self._device_change_timer = timer
            timer.start()

    def _run_async(self, target, name: str) -> None:
        threading.Thread(target=target, name=name, daemon=True).start()

    def _handle_wake_recovered(self, ok: bool) -> None:
        """系统唤醒恢复完成后的后续处理（优先使用独立仪表盘自动冷启动重连推流）。"""
        if not ok:
            self.post_balloon("AL125 唤醒提示", "唤醒初次未检测到设备，推流器将继续自动重连。", warning=True)

        # 独立仪表盘启用时：无需 Myth.Cool，直接触发冷启动重连并重推监控画面
        if self._streamer.status.enabled:
            delay = max(0.5, float(self._cfg.wake_resume_dashboard_delay_sec))
            logger.info("独立仪表盘已启用，%.1f 秒后自动冷启动重连并恢复画面推流", delay)
            self._streamer.resume_streaming(delay_sec=delay, force_reconnect=True, reason="S3唤醒恢复")
            return

        action = self._cfg.mythcool_wake_action
        if action == "none":
            return

        delay = max(0.0, float(self._cfg.mythcool_restart_delay_sec))
        logger.info("已开启唤醒后 Myth.Cool 自愈（模式：%s），等待 %.1f 秒后执行...", action, delay)
        if delay > 0:
            time.sleep(delay)

        res = heal_mythcool_on_wake(self._cfg)
        if res is not None and not res.ok:
            self.post_balloon("Myth.Cool 唤醒自愈提示", res.message, warning=True)

    def _save_cfg_safely(self, label: str) -> None:
        """持久化保存当前配置，失败时记录日志但不中断交互。"""
        try:
            save_config(self._cfg, DEFAULT_CONFIG_PATH)
        except Exception as exc:
            logger.warning("保存%s配置失败: %s", label, exc)

    @staticmethod
    def _format_compact_status(state: DeviceState, stream_st: StreamerStatus) -> str:
        """生成紧凑版托盘菜单顶部状态行，避免撑宽右键菜单。"""
        if not state.connected:
            return "○ 未连接 · 等待设备..."
        if state.screen_state == "off":
            return "● 已熄屏 · 推流暂停" if stream_st.enabled else "● 已熄屏"
        if not stream_st.enabled:
            return "● 已连接 · 推流已关闭"
        if stream_st.paused:
            return "● 已连接 · 推流已暂停"
        if stream_st.streaming:
            return f"● 已连接 · 推流中 ({stream_st.last_frame_ms:.0f}ms)"
        return "● 已连接 · 正在连接推流..."

    @staticmethod
    def _format_temp_source(stream_st: StreamerStatus) -> str:
        """将当前传感器温度源映射为易懂的中文标签。"""
        snap = stream_st.last_snapshot
        src = snap.cpu_temp_source if snap is not None else "none"
        if not src or src == "none":
            return "温度源：未检测到（等待采样或需 PawnIO）"
        if src.startswith("lhm"):
            return "温度源：LHM / PawnIO"
        src_map = {
            "aida64": "温度源：AIDA64 共享内存",
            "hwinfo": "温度源：HWiNFO64 共享内存",
            "coretemp": "温度源：Core Temp 共享内存",
        }
        return src_map.get(src, f"温度源：{src}")

    def _show_context_menu(self) -> None:
        """在鼠标位置弹出精简分层后的系统托盘右键菜单。"""
        if not self._hwnd:
            return

        state = self._ctrl.state
        stream_st = self._streamer.status
        autostart_mode = get_autostart_mode()

        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return

        unattached_submenus: list[int] = []

        def make_submenu() -> int:
            sub = user32.CreatePopupMenu()
            if not sub:
                raise OSError("CreatePopupMenu 创建子菜单失败")
            unattached_submenus.append(sub)
            return sub

        def attach_submenu(parent: int, sub: int, label: str) -> None:
            user32.AppendMenuW(parent, MF_POPUP, int(sub), label)
            if sub in unattached_submenus:
                unattached_submenus.remove(sub)

        try:
            # 1. 顶部紧凑状态与实时温频摘要
            user32.AppendMenuW(hmenu, MF_STRING | MF_GRAYED, IDM_STATUS, self._format_compact_status(state, stream_st))
            user32.AppendMenuW(hmenu, MF_STRING | MF_GRAYED, IDM_METRICS, stream_st.metrics_summary())
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)

            # 2. 高频主操作：动态开/关屏 + 强制重连刷屏
            screen_toggle_label = (
                "开启屏幕（双击托盘可切换）"
                if state.screen_state == "off"
                else "关闭屏幕（双击托盘可切换）"
            )
            user32.AppendMenuW(hmenu, MF_STRING, IDM_TOGGLE_SCREEN, screen_toggle_label)
            user32.AppendMenuW(hmenu, MF_STRING, IDM_RECONNECT_DASHBOARD, "重新连接并刷新画面")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)

            # 3. 画面设置二级子菜单（旋转方向 / 镜像 / 刷新间隔）
            hmenu_display = make_submenu()

            hmenu_rot = make_submenu()
            user32.AppendMenuW(hmenu_rot, MF_STRING, IDM_ROT_0, "0°（默认）")
            user32.AppendMenuW(hmenu_rot, MF_STRING, IDM_ROT_90, "90°（顺时针）")
            user32.AppendMenuW(hmenu_rot, MF_STRING, IDM_ROT_180, "180°（倒置）")
            user32.AppendMenuW(hmenu_rot, MF_STRING, IDM_ROT_270, "270°（逆时针）")
            rot_to_id = {0: IDM_ROT_0, 90: IDM_ROT_90, 180: IDM_ROT_180, 270: IDM_ROT_270}
            active_rot_id = rot_to_id.get(int(self._cfg.dashboard_rotation) % 360, IDM_ROT_0)
            user32.CheckMenuRadioItem(hmenu_rot, IDM_ROT_0, IDM_ROT_270, active_rot_id, MF_BYCOMMAND)
            attach_submenu(hmenu_display, hmenu_rot, "旋转方向")

            user32.AppendMenuW(hmenu_display, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(
                hmenu_display,
                MF_STRING | (MF_CHECKED if self._cfg.dashboard_flip_h else 0),
                IDM_FLIP_H,
                "水平镜像",
            )
            user32.AppendMenuW(
                hmenu_display,
                MF_STRING | (MF_CHECKED if self._cfg.dashboard_flip_v else 0),
                IDM_FLIP_V,
                "垂直镜像",
            )
            user32.AppendMenuW(hmenu_display, MF_SEPARATOR, 0, None)

            hmenu_refresh = make_submenu()
            user32.AppendMenuW(hmenu_refresh, MF_STRING, IDM_REFRESH_05, "0.5 秒（流畅）")
            user32.AppendMenuW(hmenu_refresh, MF_STRING, IDM_REFRESH_10, "1.0 秒（推荐）")
            user32.AppendMenuW(hmenu_refresh, MF_STRING, IDM_REFRESH_20, "2.0 秒（低占用）")
            for cmd_id, target_sec in _REFRESH_CMD_MAP.items():
                if abs(float(self._cfg.dashboard_refresh_sec) - target_sec) < 0.05:
                    user32.CheckMenuRadioItem(hmenu_refresh, IDM_REFRESH_05, IDM_REFRESH_20, cmd_id, MF_BYCOMMAND)
                    break
            attach_submenu(hmenu_display, hmenu_refresh, "刷新间隔")
            attach_submenu(hmenu, hmenu_display, "画面设置")

            # 4. 监控设置二级子菜单（温度源显示 / CPU 温度点位 / CPU 频率来源 / 推流总开关）
            hmenu_monitor = make_submenu()
            user32.AppendMenuW(hmenu_monitor, MF_STRING | MF_GRAYED, IDM_TEMP_SOURCE_INFO, self._format_temp_source(stream_st))
            user32.AppendMenuW(hmenu_monitor, MF_SEPARATOR, 0, None)

            hmenu_temp = make_submenu()
            user32.AppendMenuW(hmenu_temp, MF_STRING, IDM_TEMP_CORE_AVG, "核心平均（贴近游戏加加）")
            user32.AppendMenuW(hmenu_temp, MF_STRING, IDM_TEMP_PACKAGE, "封装热点（Package）")
            user32.AppendMenuW(hmenu_temp, MF_STRING, IDM_TEMP_CORE_MAX, "最高核心（Core Max）")
            temp_to_id = {
                "core_average": IDM_TEMP_CORE_AVG,
                "package": IDM_TEMP_PACKAGE,
                "core_max": IDM_TEMP_CORE_MAX,
            }
            active_temp_id = temp_to_id.get(self._cfg.cpu_temp_mode, IDM_TEMP_CORE_AVG)
            user32.CheckMenuRadioItem(hmenu_temp, IDM_TEMP_CORE_AVG, IDM_TEMP_CORE_MAX, active_temp_id, MF_BYCOMMAND)
            attach_submenu(hmenu_monitor, hmenu_temp, "CPU 温度点位")

            hmenu_freq = make_submenu()
            user32.AppendMenuW(hmenu_freq, MF_STRING, IDM_FREQ_PDH_PCORE, "性能核平均（P-Core 推荐）")
            user32.AppendMenuW(hmenu_freq, MF_STRING, IDM_FREQ_PDH, "全核动态频率（PDH）")
            user32.AppendMenuW(hmenu_freq, MF_STRING, IDM_FREQ_LHM_MAX, "单核最高睿频（LHM）")
            freq_to_id = {
                "pdh_pcore": IDM_FREQ_PDH_PCORE,
                "pdh": IDM_FREQ_PDH,
                "lhm_max": IDM_FREQ_LHM_MAX,
            }
            active_freq_id = freq_to_id.get(self._cfg.cpu_freq_source, IDM_FREQ_PDH_PCORE)
            user32.CheckMenuRadioItem(hmenu_freq, IDM_FREQ_PDH_PCORE, IDM_FREQ_LHM_MAX, active_freq_id, MF_BYCOMMAND)
            attach_submenu(hmenu_monitor, hmenu_freq, "CPU 频率来源")

            user32.AppendMenuW(hmenu_monitor, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(
                hmenu_monitor,
                MF_STRING | (MF_CHECKED if stream_st.enabled else 0),
                IDM_TOGGLE_DASHBOARD,
                "启用实时仪表盘推流",
            )
            attach_submenu(hmenu, hmenu_monitor, "监控设置")

            # 5. 更多与维护二级子菜单（自启 / 编辑配置 / 重载配置 / 日志目录）
            hmenu_more = make_submenu()
            if autostart_mode == "scheduled_task":
                user32.AppendMenuW(
                    hmenu_more,
                    MF_STRING | MF_CHECKED | MF_GRAYED,
                    IDM_AUTOSTART_TASK_INFO,
                    "开机自启（计划任务已启用）",
                )
            else:
                auto_flags = MF_STRING | (MF_CHECKED if autostart_mode == "registry" else 0)
                user32.AppendMenuW(hmenu_more, auto_flags, IDM_TOGGLE_AUTOSTART, "开机自动启动（当前用户）")
            user32.AppendMenuW(hmenu_more, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu_more, MF_STRING, IDM_OPEN_CONFIG, "编辑配置文件 (config.json)")
            user32.AppendMenuW(hmenu_more, MF_STRING, IDM_RELOAD_CONFIG, "重新加载配置")
            user32.AppendMenuW(hmenu_more, MF_STRING, IDM_OPEN_LOG_DIR, "打开日志目录")
            attach_submenu(hmenu, hmenu_more, "更多与维护")

            # 6. 退出
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, IDM_EXIT, "退出")

            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            # 根据 Win32 托盘规范：先置前窗口，再弹出菜单，并在之后投递 WM_NULL
            user32.SetForegroundWindow(self._hwnd)
            cmd_id = user32.TrackPopupMenuEx(
                hmenu,
                TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_RETURNCMD,
                pt.x,
                pt.y,
                self._hwnd,
                None,
            )
            user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
            if cmd_id:
                self._handle_menu_command(int(cmd_id))
        finally:
            for orphan in unattached_submenus:
                user32.DestroyMenu(orphan)
            user32.DestroyMenu(hmenu)

    def _handle_menu_command(self, cmd_id: int) -> None:
        """处理托盘右键菜单命令。"""
        if cmd_id == IDM_TOGGLE_SCREEN:
            self._toggle_screen_quick(source="托盘菜单")

        elif cmd_id == IDM_RECONNECT_DASHBOARD:
            def _do_reconnect() -> None:
                self._ctrl.probe_device()
                if self._ctrl.state.screen_state == "off":
                    self._ctrl.screen_on(reason="托盘手动重连")
                if not self._streamer.status.enabled:
                    self._cfg.dashboard_enabled = True
                    self._save_cfg_safely("仪表盘开关")
                    self._streamer.set_enabled(True)
                else:
                    self._streamer.request_reconnect()
                self.post_balloon("AL125 画面刷新", "已触发 MS9132 冷启动重连与画面刷新。")
            self._run_async(_do_reconnect, "tray-reconnect")

        elif cmd_id in _ROTATION_CMD_MAP:
            new_rot = _ROTATION_CMD_MAP[cmd_id]
            self._streamer.set_orientation(new_rot, self._cfg.dashboard_flip_h, self._cfg.dashboard_flip_v)
            self._save_cfg_safely("画面旋转")
            self.post_balloon("画面方向已更新", f"当前旋转角度：{new_rot}°")

        elif cmd_id == IDM_FLIP_H:
            new_flip_h = not self._cfg.dashboard_flip_h
            self._streamer.set_orientation(self._cfg.dashboard_rotation, new_flip_h, self._cfg.dashboard_flip_v)
            self._save_cfg_safely("水平镜像")
            self.post_balloon("画面镜像已更新", "已开启水平镜像" if new_flip_h else "已关闭水平镜像")

        elif cmd_id == IDM_FLIP_V:
            new_flip_v = not self._cfg.dashboard_flip_v
            self._streamer.set_orientation(self._cfg.dashboard_rotation, self._cfg.dashboard_flip_h, new_flip_v)
            self._save_cfg_safely("垂直镜像")
            self.post_balloon("画面镜像已更新", "已开启垂直镜像" if new_flip_v else "已关闭垂直镜像")

        elif cmd_id in _REFRESH_CMD_MAP:
            new_sec = _REFRESH_CMD_MAP[cmd_id]
            self._streamer.set_refresh_sec(new_sec)
            self._save_cfg_safely("刷新间隔")
            self.post_balloon("刷新间隔已更新", f"当前刷新间隔：{new_sec:.1f} 秒")

        elif cmd_id in _TEMP_MODE_CMD_MAP:
            new_mode, mode_cn = _TEMP_MODE_CMD_MAP[cmd_id]
            self._streamer.set_cpu_temp_mode(new_mode)
            self._save_cfg_safely("CPU 温度点位")
            self.post_balloon("CPU 温度点位已切换", f"当前使用：{mode_cn}")

        elif cmd_id in _FREQ_SRC_CMD_MAP:
            new_src, src_cn = _FREQ_SRC_CMD_MAP[cmd_id]
            self._streamer.set_cpu_freq_source(new_src)
            self._save_cfg_safely("CPU 频率来源")
            self.post_balloon("CPU 频率来源已切换", f"当前使用：{src_cn}")

        elif cmd_id == IDM_TOGGLE_DASHBOARD:
            new_enabled = not self._streamer.status.enabled
            self._cfg.dashboard_enabled = new_enabled
            self._save_cfg_safely("仪表盘开关")
            self._streamer.set_enabled(new_enabled)
            self.post_balloon(
                "AL125 仪表盘推流",
                "已开启实时仪表盘推流" if new_enabled else "已暂停仪表盘推流（已释放 MI_03 通道）",
            )

        elif cmd_id == IDM_TOGGLE_AUTOSTART:
            try:
                if is_scheduled_task_enabled(force_refresh=True):
                    self.post_balloon(
                        "开机自启由计划任务托管",
                        "当前已通过最高权限计划任务自启，如需取消请运行 uninstall_autostart.ps1。",
                    )
                    return
                new_state = set_autostart(not is_autostart_enabled())
                self._refresh_tray_icon()
                self.post_balloon("开机自启已更新", "已开启当前用户开机自启" if new_state else "已关闭开机自启")
            except Exception as exc:
                logger.error("切换开机自启失败: %s", exc)
                self.post_balloon("开机自启设置失败", str(exc), warning=True)

        elif cmd_id == IDM_OPEN_CONFIG:
            try:
                if not DEFAULT_CONFIG_PATH.exists():
                    save_config(self._cfg, DEFAULT_CONFIG_PATH)
                try:
                    os.startfile(str(DEFAULT_CONFIG_PATH))
                except OSError:
                    subprocess.Popen(["notepad.exe", str(DEFAULT_CONFIG_PATH)])
            except Exception as exc:
                logger.warning("打开配置文件失败: %s", exc)
                self.post_balloon("打开配置文件失败", str(exc), warning=True)

        elif cmd_id == IDM_RELOAD_CONFIG:
            try:
                if not DEFAULT_CONFIG_PATH.exists():
                    save_config(self._cfg, DEFAULT_CONFIG_PATH)
                raw = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("配置文件根节点必须是 JSON 对象")
                new_cfg = AppConfig.from_dict(raw)
                self._streamer.apply_config(new_cfg)
                self._refresh_tray_icon()
                self.post_balloon(
                    "配置已重新加载",
                    f"旋转 {self._cfg.dashboard_rotation}° · 刷新 {self._cfg.dashboard_refresh_sec:.1f}s · 告警 {self._cfg.dashboard_hot_temp}°C",
                )
            except Exception as exc:
                logger.warning("重新加载配置失败: %s", exc)
                self.post_balloon("重新加载配置失败", f"请检查 config.json 格式：{exc}", warning=True)

        elif cmd_id == IDM_OPEN_LOG_DIR:
            try:
                DEFAULT_LOG_DIR.mkdir(parents=True, exist_ok=True)
                os.startfile(str(DEFAULT_LOG_DIR))
            except Exception as exc:
                logger.warning("打开日志目录失败: %s", exc)

        elif cmd_id == IDM_EXIT:
            logger.info("收到托盘退出指令，准备退出...")
            self._ctrl.cancel_pending_wake()
            self._streamer.stop()
            self._remove_tray_icon()
            if self._hwnd:
                user32.DestroyWindow(self._hwnd)

    def _toggle_screen_quick(self, source: str = "托盘双击") -> None:
        """快捷切换开/关屏（同步暂停或恢复仪表盘推流）。"""
        def _do_toggle() -> None:
            st = self._ctrl.state
            if st.screen_state == "off":
                if not self._ctrl.screen_on(reason=f"{source}开屏"):
                    self.post_balloon("AL125 开屏失败", "未检测到设备或 HID 发送失败，请查看日志。", warning=True)
                elif self._streamer.status.enabled:
                    self._streamer.resume_streaming(delay_sec=0.3, force_reconnect=True, reason=f"{source}开屏")
            else:
                self._streamer.pause_for_screen_off(reason=f"{source}关屏")
                if not self._ctrl.screen_off(reason=f"{source}关屏"):
                    self.post_balloon("AL125 关屏失败", "未检测到设备或 HID 发送失败，请查看日志。", warning=True)
        self._run_async(_do_toggle, "tray-toggle")

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_POWERBROADCAST:
            if wparam == PBT_APMSUSPEND:
                logger.info("收到 WM_POWERBROADCAST(PBT_APMSUSPEND)，先暂停推流再同步关闭 AL125 屏幕")
                self._streamer.pause_for_screen_off(reason="S3睡眠")
                self._ctrl.screen_off(reason="S3睡眠")
                return 1
            if wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
                src = "PBT_APMRESUMEAUTOMATIC" if wparam == PBT_APMRESUMEAUTOMATIC else "PBT_APMRESUMESUSPEND"
                logger.info("收到 WM_POWERBROADCAST(%s)，调度异步唤醒恢复与仪表盘重连", src)
                self._ctrl.trigger_wake_recovery_async(
                    source=src,
                    on_recovered=self._handle_wake_recovered,
                )
                return 1

        elif msg == WM_QUERYENDSESSION:
            return 1

        elif msg == WM_ENDSESSION:
            if wparam:
                logger.info("收到 WM_ENDSESSION，暂停推流并同步关闭 AL125 屏幕")
                self._streamer.pause_for_screen_off(reason="系统关机或注销")
                self._ctrl.screen_off(reason="系统关机或注销")
            return 0

        elif msg == WM_DEVICECHANGE:
            if wparam == DBT_DEVNODES_CHANGED:
                self._schedule_device_probe(delay_sec=1.0)
            return 1

        elif msg == WM_TRAY_CALLBACK:
            event = lparam & 0xFFFF
            if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_context_menu()
            elif event == WM_LBUTTONDBLCLK:
                self._toggle_screen_quick()
            return 0

        elif msg == WM_APP_REFRESH_TRAY:
            self._refresh_tray_icon()
            return 0

        elif msg == WM_APP_SHOW_BALLOON:
            self._flush_balloon_queue()
            return 0

        elif msg == WM_TIMER:
            if wparam == TIMER_TRAY_RETRY and not self._tray_added:
                self._add_tray_icon()
            return 0

        elif msg == self._taskbar_created_msg and self._taskbar_created_msg != 0:
            logger.info("检测到资源管理器任务栏重建，重新注册托盘图标")
            self._tray_added = False
            self._tray_retry_count = 0
            self._add_tray_icon()
            return 0

        elif msg == WM_DESTROY:
            user32.KillTimer(hwnd, TIMER_TRAY_RETRY)
            self._remove_tray_icon()
            user32.PostQuitMessage(0)
            return 0

        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def run(self) -> int:
        """创建顶层隐藏窗口、挂载托盘图标并运行 Win32 消息循环。"""
        self._init_icons()
        self._hinst = kernel32.GetModuleHandleW(None)
        self._wndproc_ref = WNDPROC(self._wnd_proc)
        self._taskbar_created_msg = int(user32.RegisterWindowMessageW("TaskbarCreated"))

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = self._hinst
        wc.lpszClassName = self.WINDOW_CLASS

        atom = user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            # 1410 = ERROR_CLASS_ALREADY_EXISTS
            if err != 1410:
                self._destroy_icons()
                raise OSError(f"RegisterClassW 失败，Win32 错误码={err}")

        # 必须是顶层隐藏窗口（父句柄为 None，不能用 HWND_MESSAGE），才能收到 WM_POWERBROADCAST
        self._hwnd = user32.CreateWindowExW(
            0,
            self.WINDOW_CLASS,
            "Valkyrie AL125 Auto Sleep",
            0,
            0, 0, 0, 0,
            None,
            None,
            self._hinst,
            None,
        )
        if not self._hwnd:
            err = ctypes.get_last_error()
            self._destroy_icons()
            raise OSError(f"CreateWindowExW 失败，Win32 错误码={err}")

        try:
            # 启动时先做一次只读设备探测，再挂载托盘并启动后台仪表盘推流守护线程
            self._ctrl.probe_device()
            self._add_tray_icon()
            self._streamer.start()
            # 后台预热计划任务状态缓存，避免首次右键弹出菜单时产生查询延迟
            self._run_async(lambda: is_scheduled_task_enabled(force_refresh=True), "tray-autostart-warmup")
            logger.info("AL125 独立仪表盘推流与系统电源监听已就绪")

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            return 0
        finally:
            self._streamer.stop()
            self._remove_tray_icon()
            self._destroy_icons()
            if self._hinst:
                user32.UnregisterClassW(self.WINDOW_CLASS, self._hinst)
            logger.info("AL125 后台服务已安全退出")
