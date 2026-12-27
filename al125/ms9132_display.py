"""宏晶微 MS9132 (VID=0x345F, PID=0x9132) 240x240 画面推流底层驱动。

协议参考与致谢：
- 初始化序列与帧格式参考自开源项目 hogancv/valkyrie-240-lcd (MIT)、
  itsmylife44/LcdFusion (MIT) 与 Linux DRM 驱动 rhgndf/ms912x，
  并已与本机 WinUsbDisplay 官方驱动日志实测逐字节核对一致：
  240x240, color=0x22 (YUV422 UYVY), VIC=156 (0x9C), 帧长=115216 字节。

安全铁律：
- 严禁对 MS9132 调用 usb.core.Device.reset()，否则会导致芯片固件假死为
  USB\\VID_0000&PID_0005 设备描述符请求失败。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any

import numpy as np
from PIL import Image

from .config import PROJECT_ROOT
from .hid_controller import MS9132Controller

logger = logging.getLogger(__name__)

# ---- 硬件与帧协议常量 ----
DEFAULT_WIDTH = 240
DEFAULT_HEIGHT = 240
DEFAULT_VIC = 156          # 240x240 对应 VIC 156 (0x9C)
PIXFMT_YUV422 = 0x22       # UYVY 2 字节/像素

INTERFACE_BULK = 3         # MI_03: MS USB Display (libusb0.sys)
EP_OUT = 0x04              # Bulk OUT 端点地址

FRAME_HEADER_LEN = 8
FRAME_FOOTER_LEN = 8
FRAME_FOOTER = bytes([0xFF, 0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])

# 每推送 COMMIT_EVERY 帧发送一次 HID 帧间保活读取
COMMIT_EVERY = 30

# VIC 模式表（分辨率 -> VIC 编号）
VIC_TABLE: dict[tuple[int, int], int] = {
    (240, 240): 156,
    (320, 240): 148,
    (240, 320): 147,
    (480, 480): 143,
    (480, 272): 159,
    (360, 960): 160,
}


def pack_cmd(*heads: int) -> bytes:
    """将若干字节补齐为 8 字节 MS9132 HID 命令载荷。"""
    buf = bytearray(8)
    n = min(len(heads), 8)
    buf[:n] = bytes(heads[:n])
    return bytes(buf)


def build_frame_header(width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT) -> bytes:
    """构造 8 字节全屏刷新帧头：FF 00 | x/16 | y(BE16) | width/16 | height(BE16)。"""
    return bytes([
        0xFF,
        0x00,
        0x00,                                  # x / 16
        0x00,
        0x00,                                  # y (BE16)
        (width // 16) & 0xFF,                  # width / 16
        (height >> 8) & 0xFF,
        height & 0xFF,                         # height 像素数 (BE16)
    ])


def build_init_sequence(
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    vic: int | None = None,
    mode: int = PIXFMT_YUV422,
) -> list[tuple[bytes, bool]]:
    """构造 MS9132 76 条冷启动初始化 HID 命令序列，元素为 `(payload8, need_read)`。"""
    resolved_vic = vic if vic is not None else VIC_TABLE.get((width, height))
    if resolved_vic is None:
        raise ValueError(f"不支持的屏幕分辨率 {width}x{height}，请显式指定 VIC")

    seq: list[tuple[bytes, bool]] = []

    def cmd(need_read: bool, *heads: int) -> None:
        seq.append((pack_cmd(*heads), need_read))

    # 1. 传输模式与屏闸设置
    cmd(False, 0xA6, 0x03, 0x03)
    cmd(True,  0xB5, 0xC5, 0x58)
    cmd(False, 0xB6, 0xDE, 0xEE, 0x01)
    cmd(False, 0xA6, 0x07, 0x01, 0x02)
    cmd(True,  0xB5, 0xC4, 0x54)
    cmd(False, 0xA6, 0x05, 0x00)
    cmd(True,  0xB5, 0xC5, 0x55)
    cmd(True,  0xB5, 0xF0, 0x04)
    cmd(False, 0xB6, 0xF0, 0x04, 0x6D)     # 对应官方日志 addr 0xf004 = 0x6d

    # 2. 面板控制器寄存器与 Gamma 斜坡加载（缺此段将持续黑屏）
    for addr in (0xE0, 0xE8, 0xF0, 0xF8):
        cmd(True, 0xF5, 0x00, 0x1F, addr)
    cmd(True, 0xB5, 0xC4, 0x24)
    cmd(True, 0xB5, 0xC6, 0x50)
    cmd(True, 0xB5, 0xC3, 0x0F)
    cmd(True, 0xB5, 0xFF, 0x00)
    cmd(True, 0xB5, 0xF0, 0x00)
    cmd(True, 0xB5, 0x00, 0x31)
    cmd(True, 0xB5, 0x00, 0x30)
    cmd(True, 0xB5, 0x00, 0x32)
    cmd(True, 0xB5, 0x00, 0x32)
    for val in range(0x00, 0x7D, 0x04):
        cmd(True, 0xB5, 0xC0, val)
    for addr in (0xE0, 0xE8, 0xF0, 0xF8):
        cmd(True, 0xF5, 0x00, 0x1F, addr)
    cmd(True, 0xB5, 0x00, 0x32)

    # 3. 几何参数与视频模式使能（A6 01 像素格式 + A6 02 VIC）
    cmd(False, 0xA6, 0x05, 0x00)
    cmd(True,  0xB5, 0xC5, 0x55)
    cmd(True,  0xB5, 0xF5, 0x07)
    cmd(False, 0xB6, 0xF5, 0x07, 0x02)     # mem freeze 开（对应官方日志 0xf507 = 0x2）
    cmd(False, 0xA6, 0x04, 0x00)
    cmd(True,  0xB5, 0xC5, 0x55)
    cmd(True,  0xB5, 0x00, 0x32)
    cmd(False, 0xA6, 0x03, 0x03)
    cmd(True,  0xB5, 0xC5, 0x58)

    cmd(
        False,
        0xA6, 0x01,
        (width >> 8) & 0xFF, width & 0xFF,
        (height >> 8) & 0xFF, height & 0xFF,
        mode, 0x00,
    )
    cmd(True, 0xB5, 0xC5, 0x55)

    cmd(
        True,
        0xA6, 0x02,
        resolved_vic & 0xFF, 0x00,
        (width >> 8) & 0xFF, width & 0xFF,
        (height >> 8) & 0xFF, height & 0xFF,
    )

    # 4. 收尾：打开视频通路，等待首帧到达后由 POST_FRAME_SEQUENCE 解除 mem freeze
    cmd(False, 0xA6, 0x04, 0x01, 0x00)
    cmd(True,  0xB5, 0xC5, 0x55)
    cmd(False, 0xB6, 0xF2, 0x4E, 0x00)
    cmd(True,  0xB5, 0x00, 0x32)
    cmd(True,  0xB5, 0xF2, 0x42, 0x00)
    return seq


# 首帧推入 Bulk 通道后必须紧跟以下 4 条 HID 指令解除 mem freeze 并点亮输出
POST_FRAME_SEQUENCE: tuple[tuple[bytes, bool], ...] = (
    (pack_cmd(0xB5, 0xF5, 0x07), True),
    (pack_cmd(0xB6, 0xF5, 0x07, 0x00), False),  # mem freeze 关（0xf507 = 0x0）
    (pack_cmd(0xA6, 0x05, 0x01, 0x00), False),  # Video On
    (pack_cmd(0xB5, 0xC5, 0x55), True),
)

# 帧间保活指令
COMMIT_SEQUENCE: tuple[tuple[bytes, bool], ...] = (
    (pack_cmd(0xB5, 0x00, 0x32), True),
)


def image_to_uyvy(
    image: Image.Image,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    rotation: int = 0,
    flip_h: bool = False,
    flip_v: bool = False,
) -> bytes:
    """将 PIL.Image 转换为 MS9132 所需的 BT.601 studio swing UYVY 字节流。"""
    if width % 2 != 0:
        raise ValueError(f"UYVY422 宽度必须为偶数，当前为 {width}")

    img = image.convert("RGB")
    if img.size != (width, height):
        img = img.resize((width, height), Image.Resampling.LANCZOS)

    # 应用用户配置的屏幕方向修正（顺时针角度：0 / 90 / 180 / 270）
    rot = rotation % 360
    if rot == 90:
        img = img.transpose(Image.Transpose.ROTATE_270)
    elif rot == 180:
        img = img.transpose(Image.Transpose.ROTATE_180)
    elif rot == 270:
        img = img.transpose(Image.Transpose.ROTATE_90)

    if flip_h:
        img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if flip_v:
        img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

    rgb = np.asarray(img, dtype=np.float32)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]

    # BT.601 studio swing（Y ∈ [16, 235], UV ∈ [16, 240]），与官方软件色域一致
    y = np.clip(0.257 * r + 0.504 * g + 0.098 * b + 16.0, 0, 255).astype(np.uint8)
    u = np.clip(-0.148 * r - 0.291 * g + 0.439 * b + 128.0, 0, 255).astype(np.uint16)
    v = np.clip(0.439 * r - 0.368 * g - 0.071 * b + 128.0, 0, 255).astype(np.uint16)

    u2 = ((u[:, 0::2] + u[:, 1::2]) >> 1).astype(np.uint8)
    v2 = ((v[:, 0::2] + v[:, 1::2]) >> 1).astype(np.uint8)

    out = np.empty((height, width // 2, 4), dtype=np.uint8)
    out[..., 0] = u2
    out[..., 1] = y[:, 0::2]
    out[..., 2] = v2
    out[..., 3] = y[:, 1::2]
    return out.tobytes()


class MS9132Display:
    """MS9132 240x240 画面推流客户端（复用 MS9132Controller 的 HID 通道 + libusb0 Bulk OUT）。"""

    def __init__(
        self,
        hid_controller: MS9132Controller,
        vid: int = 0x345F,
        pid: int = 0x9132,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        vic: int = DEFAULT_VIC,
        rotation: int = 0,
        flip_h: bool = False,
        flip_v: bool = False,
    ) -> None:
        self._hid = hid_controller
        self.vid = vid
        self.pid = pid
        self.width = width
        self.height = height
        self.vic = vic
        self.rotation = rotation
        self.flip_h = flip_h
        self.flip_v = flip_v

        self._header = build_frame_header(width, height)
        self._init_seq = build_init_sequence(width, height, vic=vic)
        self._lock = threading.RLock()
        self._dev: Any = None
        self._connected = False
        self._first_frame_done = False
        self._frame_index = 0

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._connected and self._dev is not None

    def set_orientation(self, rotation: int = 0, flip_h: bool = False, flip_v: bool = False) -> None:
        """动态更新画面旋转与镜像设置。"""
        with self._lock:
            self.rotation = rotation % 360
            self.flip_h = bool(flip_h)
            self.flip_v = bool(flip_v)

    def connect(self, *, log_hid_errors: bool = True) -> None:
        """执行 HID 76 条冷启动初始化并打开 MI_03 libusb0 Bulk OUT 通道。"""
        import usb.core
        from usb.backend import libusb0

        with self._lock:
            self.close()

            # 显式探测 libusb0.dll 路径，避免 PyInstaller 冻结模式下 find_library 失效
            def _find_libusb0(name: str) -> str | None:
                candidates = [
                    PROJECT_ROOT / "libusb0.dll",
                    PROJECT_ROOT / "_internal" / "libusb0.dll",
                    Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "libusb0.dll",
                ]
                for p in candidates:
                    if p.is_file():
                        return str(p)
                return None

            backend = libusb0.get_backend(find_library=_find_libusb0) or libusb0.get_backend()
            if backend is None:
                raise RuntimeError("未加载到 libusb0 后端（请确认已安装官方 MS USB Display 驱动或 libusb-win32）")

            # 1. 先执行 MI_00 HID 冷启动初始化（76 条），顺序与实测通过的参考驱动保持一致
            #    若连续 5 条写失败则提前中止并判定芯片无响应，避免继续盲发剩余指令或误判已就绪
            attempted, errors = self._hid.run_feature_sequence(
                self._init_seq,
                action_label="MS9132 画面冷启动初始化",
                tolerate_read_error=True,
                max_consecutive_errors=5,
                log_errors=log_hid_errors,
            )
            if attempted > 0 and errors >= attempted:
                raise OSError(
                    f"MS9132 HID 控制通道无响应（冷启动初始化写入全部失败：{errors}/{attempted}）"
                )
            logger.info("MS9132 HID 初始化完成：%d 条，写失败 %d 条", attempted, errors)

            # 2. 再打开 MI_03 Bulk 端点（注意：绝不调用 dev.reset()！）
            dev = usb.core.find(idVendor=self.vid, idProduct=self.pid, backend=backend)
            if dev is None:
                raise RuntimeError(
                    "未找到 MS9132 Bulk 画面通道 (MI_03)。请确认：\n"
                    "1) 官方 Myth.Cool 已完全退出；\n"
                    "2) 设备管理器中 MS USB Display (MI_03) 驱动为 libusb0。"
                )

            try:
                dev.set_configuration()
            except Exception as exc:
                logger.debug("set_configuration 忽略非致命异常: %s", exc)
            try:
                dev.clear_halt(EP_OUT)
            except Exception as exc:
                logger.debug("clear_halt 忽略非致命异常: %s", exc)
            try:
                dev.set_interface_altsetting(interface=INTERFACE_BULK, alternate_setting=0)
            except Exception as exc:
                logger.debug("set_interface_altsetting 忽略非致命异常: %s", exc)

            self._dev = dev
            self._connected = True
            self._first_frame_done = False
            self._frame_index = 0
            logger.info(
                "MS9132 Bulk 推流通道已就绪 (%dx%d, VIC=%d, EP=0x%02X)",
                self.width,
                self.height,
                self.vic,
                EP_OUT,
            )

    def close(self) -> None:
        """安全释放用户态 USB 句柄（严禁调用 dev.reset()）。"""
        with self._lock:
            dev = self._dev
            self._dev = None
            self._connected = False
            self._first_frame_done = False
            if dev is not None:
                try:
                    import usb.util
                    usb.util.dispose_resources(dev)
                except Exception:
                    for fn in ("finalize", "_finalize"):
                        if hasattr(dev, fn):
                            try:
                                getattr(dev, fn)()
                                break
                            except Exception:
                                continue

    def push_image(self, image: Image.Image, timeout_ms: int = 2000) -> float:
        """将一帧 PIL.Image 转换并推送到屏幕，返回本帧耗时（秒）。"""
        t0 = time.perf_counter()
        payload = image_to_uyvy(
            image,
            width=self.width,
            height=self.height,
            rotation=self.rotation,
            flip_h=self.flip_h,
            flip_v=self.flip_v,
        )
        frame = self._header + payload + FRAME_FOOTER

        with self._lock:
            if not self._connected or self._dev is None:
                raise RuntimeError("MS9132 推流通道尚未连接")

            written = self._dev.write(EP_OUT, frame, timeout=timeout_ms)
            if written != len(frame):
                raise OSError(f"Bulk 帧写入不完整: {written}/{len(frame)} 字节")

            if not self._first_frame_done:
                post_attempted, post_errors = self._hid.run_feature_sequence(
                    POST_FRAME_SEQUENCE,
                    action_label="MS9132 首帧解冻与开输出",
                    tolerate_read_error=True,
                )
                if post_attempted > 0 and post_errors >= post_attempted:
                    raise OSError(
                        f"MS9132 首帧解冻 HID 指令全部写入失败（{post_errors}/{post_attempted}）"
                    )
                self._first_frame_done = True
            elif self._frame_index > 0 and self._frame_index % COMMIT_EVERY == 0:
                self._hid.run_feature_sequence(
                    COMMIT_SEQUENCE,
                    action_label="MS9132 帧间保活",
                    tolerate_read_error=True,
                )

            self._frame_index += 1

        return time.perf_counter() - t0
