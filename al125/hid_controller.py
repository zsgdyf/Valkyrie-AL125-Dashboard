"""宏晶微 MS9132 (VID=0x345F, PID=0x9132) HID 屏幕控制驱动模块。"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import threading
import time
from typing import Callable, Iterable

import hid

from .config import AppConfig

logger = logging.getLogger(__name__)

# 已实测通过的 8 字节控制载荷（发送时需在头部拼接 1 字节 Report ID 0x00）
CMD_VIDEO_OFF = bytes([0xA6, 0x05, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
CMD_POWER_OFF = bytes([0xA6, 0x07, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
CMD_POWER_ON = bytes([0xA6, 0x07, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00])
CMD_VIDEO_ON = bytes([0xA6, 0x05, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00])

REPORT_ID = 0x00
EXPECTED_REPORT_LEN = 9


@dataclass
class DeviceState:
    """AL125 屏幕与 HID 通道当前状态快照。"""

    connected: bool = False
    screen_state: str = "unknown"  # "on" | "off" | "unknown"
    device_path: str = ""
    product_name: str = ""
    serial_number: str = ""
    last_action: str = "尚未操作"
    last_error: str = ""
    last_update_ts: float = 0.0

    def status_summary(self) -> str:
        """生成适合托盘菜单与悬停提示的简短中文摘要。"""
        conn_text = "已连接" if self.connected else "未连接"
        screen_map = {
            "on": "亮屏",
            "off": "已熄屏",
            "unknown": "状态未知",
        }
        screen_text = screen_map.get(self.screen_state, "状态未知")
        return f"AL125：{conn_text} / {screen_text}"


def build_b5_read_cmd(addr: int) -> bytes:
    """构造 MS9132 读 XDATA 寄存器（B5）8 字节载荷。"""
    hi = (addr >> 8) & 0xFF
    lo = addr & 0xFF
    return bytes([0xB5, hi, lo, 0x00, 0x00, 0x00, 0x00, 0x00])


def build_b6_write_cmd(addr: int, value: int) -> bytes:
    """构造 MS9132 写 XDATA 寄存器（B6）8 字节载荷。"""
    hi = (addr >> 8) & 0xFF
    lo = addr & 0xFF
    return bytes([0xB6, hi, lo, value & 0xFF, 0x00, 0x00, 0x00, 0x00])


def parse_gpio_writes(entries: list[dict[str, str]]) -> list[bytes]:
    """将配置中的 B6 GPIO 寄存器写入项转换为 8 字节载荷列表。"""
    cmds: list[bytes] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        try:
            addr_raw = item.get("addr", "")
            val_raw = item.get("value", "")
            addr = int(addr_raw, 0) if isinstance(addr_raw, str) else int(addr_raw)
            val = int(val_raw, 0) if isinstance(val_raw, str) else int(val_raw)
            cmds.append(build_b6_write_cmd(addr, val))
        except (ValueError, TypeError) as exc:
            logger.warning("忽略无效的 GPIO 写入配置 %r: %s", item, exc)
    return cmds


class MS9132Controller:
    """MS9132 HID 屏幕控制器（线程安全，支持自动重连与唤醒竞态取消）。"""

    def __init__(
        self,
        cfg: AppConfig,
        on_state_change: Callable[[DeviceState], None] | None = None,
    ) -> None:
        self._cfg = cfg
        self._lock = threading.RLock()
        self._state = DeviceState()
        self._on_state_change = on_state_change
        # 用于取消过期的唤醒恢复异步线程，避免与后续关屏操作冲突
        self._wake_generation = 0
        self._wake_cancel_event = threading.Event()
        self._last_wake_ts = 0.0

    @property
    def state(self) -> DeviceState:
        """返回当前状态的副本。"""
        with self._lock:
            return DeviceState(**self._state.__dict__)

    def set_state_callback(self, callback: Callable[[DeviceState], None] | None) -> None:
        """注册或替换状态变更回调。"""
        with self._lock:
            self._on_state_change = callback

    def _notify_state_change(self) -> None:
        cb = self._on_state_change
        if cb is not None:
            try:
                cb(self.state)
            except Exception as exc:
                logger.debug("状态变更回调执行异常: %s", exc)

    def _find_target_device(self) -> dict | None:
        """按优先级查找 MS9132 的 MI_00 Vendor-Defined HID 接口。"""
        devices = hid.enumerate(self._cfg.vid, self._cfg.pid)
        if not devices:
            return None

        # 优先匹配 MI_00 且 usage_page >= 0xFF00 的控制通道
        for dev in devices:
            path_bytes = dev.get("path", b"")
            path_str = path_bytes.decode("utf-8", errors="ignore").lower() if isinstance(path_bytes, bytes) else str(path_bytes).lower()
            if dev.get("usage_page", 0) >= 0xFF00 and (
                dev.get("interface_number") == 0 or "mi_00" in path_str
            ):
                return dev

        # 其次匹配任意 usage_page >= 0xFF00 的接口
        for dev in devices:
            if dev.get("usage_page", 0) >= 0xFF00:
                return dev

        return devices[0]

    def probe_device(self) -> DeviceState:
        """探测设备当前是否在线并刷新状态快照（只读，不改变屏幕开关）。"""
        with self._lock:
            target = self._find_target_device()
            now = time.time()
            if target is None:
                self._state.connected = False
                self._state.device_path = ""
                self._state.last_update_ts = now
                self._state.last_error = "未检测到 MS9132 HID 控制通道"
                logger.info("设备探测：未找到 VID=0x%04X PID=0x%04X", self._cfg.vid, self._cfg.pid)
            else:
                path_raw = target.get("path", b"")
                path_str = path_raw.decode("utf-8", errors="ignore") if isinstance(path_raw, bytes) else str(path_raw)
                self._state.connected = True
                self._state.device_path = path_str
                self._state.product_name = (target.get("product_string") or "").strip()
                self._state.serial_number = (target.get("serial_number") or "").strip()
                self._state.last_update_ts = now
                self._state.last_error = ""
                logger.info(
                    "设备探测：在线 (%s, SN=%s)",
                    self._state.product_name or "MS9132",
                    self._state.serial_number or "未知",
                )
        self._notify_state_change()
        return self.state

    def cancel_pending_wake(self) -> None:
        """取消正在等待重试的异步唤醒恢复任务。"""
        with self._lock:
            self._wake_generation += 1
            self._wake_cancel_event.set()

    def mark_screen_on(self, action_label: str = "仪表盘推流") -> None:
        """由外部画面推流冷启动成功后同步标记屏幕已亮屏。"""
        with self._lock:
            self._state.connected = True
            self._state.screen_state = "on"
            self._state.last_action = action_label
            self._state.last_error = ""
            self._state.last_update_ts = time.time()
        self._notify_state_change()

    def mark_disconnected(self, error_msg: str, action_label: str | None = None) -> None:
        """由外部推流通道检测到设备无响应或断联时同步标记未连接。"""
        with self._lock:
            changed = (
                self._state.connected
                or self._state.last_error != error_msg
                or (action_label is not None and self._state.last_action != action_label)
            )
            self._state.connected = False
            if action_label:
                self._state.last_action = action_label
            self._state.last_error = error_msg
            self._state.last_update_ts = time.time()
        if changed:
            self._notify_state_change()

    def send_commands(self, cmds: Iterable[bytes], action_label: str = "HID 控制") -> bool:
        """向 MS9132 控制通道发送一组 8 字节载荷，失败时自动重新枚举并重试。"""
        cmd_list = [bytes(c) for c in cmds]
        if not cmd_list:
            return True

        attempts = max(1, self._cfg.hid_retry_count + 1)
        last_exc: Exception | None = None

        with self._lock:
            for attempt in range(1, attempts + 1):
                target = self._find_target_device()
                if target is None:
                    self._state.connected = False
                    self._state.device_path = ""
                    self._state.last_error = "未找到 AL125 设备"
                    self._state.last_update_ts = time.time()
                    if attempt < attempts:
                        time.sleep(0.2)
                        continue
                    logger.warning("[%s] 未找到 MS9132 设备", action_label)
                    self._notify_state_change()
                    return False

                path_raw = target["path"]
                path_str = path_raw.decode("utf-8", errors="ignore") if isinstance(path_raw, bytes) else str(path_raw)
                dev = hid.device()
                try:
                    dev.open_path(path_raw)
                    for idx, payload in enumerate(cmd_list):
                        report = bytes([REPORT_ID]) + payload
                        written = dev.send_feature_report(report)
                        logger.info(
                            "[%s] 发送 %s -> 返回 %s 字节",
                            action_label,
                            payload.hex(" ").upper(),
                            written,
                        )
                        if written < EXPECTED_REPORT_LEN:
                            raise OSError(f"HID Feature Report 返回长度异常: {written}")
                        if idx < len(cmd_list) - 1 and self._cfg.cmd_interval_sec > 0:
                            time.sleep(self._cfg.cmd_interval_sec)

                    self._state.connected = True
                    self._state.device_path = path_str
                    self._state.product_name = (target.get("product_string") or "").strip()
                    self._state.serial_number = (target.get("serial_number") or "").strip()
                    self._state.last_action = action_label
                    self._state.last_error = ""
                    self._state.last_update_ts = time.time()
                    self._notify_state_change()
                    return True
                except Exception as exc:
                    last_exc = exc
                    logger.warning(
                        "[%s] 第 %d/%d 次 HID 发送失败: %s",
                        action_label,
                        attempt,
                        attempts,
                        exc,
                    )
                    if attempt < attempts:
                        time.sleep(0.25)
                finally:
                    try:
                        dev.close()
                    except Exception:
                        pass

            self._state.connected = False
            self._state.last_error = str(last_exc) if last_exc else "HID 发送失败"
            self._state.last_update_ts = time.time()
            logger.error("[%s] 重试耗尽仍失败: %s", action_label, self._state.last_error)

        self._notify_state_change()
        return False

    def read_register(self, addr: int) -> tuple[int, bytes]:
        """使用 B5 指令读取 MS9132 的 16 位 XDATA 寄存器（返回目标字节与连续 4 字节切片）。"""
        with self._lock:
            target = self._find_target_device()
            if target is None:
                raise RuntimeError("未找到 MS9132 HID 控制通道")

            dev = hid.device()
            try:
                dev.open_path(target["path"])
                req = bytes([REPORT_ID]) + build_b5_read_cmd(addr)
                written = dev.send_feature_report(req)
                if written < EXPECTED_REPORT_LEN:
                    raise OSError(f"发送 B5 读指令失败，返回 {written}")
                time.sleep(0.02)
                resp = dev.get_feature_report(REPORT_ID, EXPECTED_REPORT_LEN)
                if len(resp) < EXPECTED_REPORT_LEN:
                    raise OSError(f"读取 B5 回包长度异常: {len(resp)}")
                data = bytes(resp)
                if data[1] != 0xB5:
                    logger.warning("B5 回包指令码异常: %s", data.hex(" ").upper())
                return data[4], data[4:8]
            finally:
                try:
                    dev.close()
                except Exception:
                    pass

    def write_register(self, addr: int, value: int) -> bool:
        """使用 B6 指令写入 MS9132 的 16 位 XDATA 寄存器。"""
        cmd = build_b6_write_cmd(addr, value)
        return self.send_commands([cmd], action_label=f"写寄存器 0x{addr:04X}=0x{value & 0xFF:02X}")

    def run_feature_sequence(
        self,
        sequence: Iterable[tuple[bytes, bool]],
        action_label: str = "HID 序列",
        tolerate_read_error: bool = True,
        max_consecutive_errors: int = 0,
        log_errors: bool = True,
    ) -> tuple[int, int]:
        """在单次打开的 MI_00 会话中批量执行 `(payload8, need_read)` 序列。

        参数:
            max_consecutive_errors: 连续写失败达到该阈值时提前中止剩余指令（0 表示不提前中止）。
            log_errors: 是否以 WARNING 级别记录单条指令写失败明细（节流重连时可关闭以防刷屏）。

        返回 `(实际尝试条数, 写失败条数)`；未找到设备时抛出 RuntimeError。
        """
        items = [(bytes(p[:8]), bool(need_read)) for p, need_read in sequence]
        if not items:
            return 0, 0

        with self._lock:
            target = self._find_target_device()
            if target is None:
                self._state.connected = False
                self._state.device_path = ""
                self._state.last_error = "未找到 MS9132 HID 控制通道"
                self._state.last_update_ts = time.time()
                self._notify_state_change()
                raise RuntimeError("未找到 MS9132 HID 控制通道")

            path_raw = target["path"]
            path_str = path_raw.decode("utf-8", errors="ignore") if isinstance(path_raw, bytes) else str(path_raw)
            dev = hid.device()
            attempted = 0
            succeeded = 0
            errors = 0
            consecutive_errors = 0
            try:
                dev.open_path(path_raw)
                for payload, need_read in items:
                    attempted += 1
                    report = bytes([REPORT_ID]) + payload.ljust(8, b"\x00")[:8]
                    try:
                        written = dev.send_feature_report(report)
                        if written < EXPECTED_REPORT_LEN:
                            raise OSError(f"HID Feature Report 返回长度异常: {written}")
                        if need_read:
                            try:
                                dev.get_feature_report(REPORT_ID, EXPECTED_REPORT_LEN)
                            except Exception as read_exc:
                                if not tolerate_read_error:
                                    raise read_exc
                        succeeded += 1
                        consecutive_errors = 0
                    except Exception as exc:
                        errors += 1
                        consecutive_errors += 1
                        if log_errors and errors <= 3:
                            logger.warning(
                                "[%s] 命令 %s 执行失败: %s",
                                action_label,
                                payload[:3].hex(" ").upper(),
                                exc,
                            )
                        if max_consecutive_errors > 0 and consecutive_errors >= max_consecutive_errors:
                            if log_errors:
                                logger.warning(
                                    "[%s] 连续 %d 条写失败，提前中止剩余 %d 条指令",
                                    action_label,
                                    consecutive_errors,
                                    len(items) - attempted,
                                )
                            break

                self._state.device_path = path_str
                self._state.product_name = (target.get("product_string") or "").strip()
                self._state.serial_number = (target.get("serial_number") or "").strip()
                self._state.last_action = action_label
                if succeeded == 0:
                    # 全部写入失败说明固件/HID 通道无响应，不可标记为已连接
                    self._state.connected = False
                    self._state.last_error = f"{action_label} 全部写失败 ({errors}/{attempted})"
                else:
                    self._state.connected = True
                    self._state.last_error = "" if errors == 0 else f"{action_label} 失败 {errors} 条"
                self._state.last_update_ts = time.time()
            finally:
                try:
                    dev.close()
                except Exception:
                    pass

        self._notify_state_change()
        return attempted, errors

    def screen_off(self, reason: str = "手动关屏") -> bool:
        """关闭视频输出并执行主控软断电（若有配置则追加 B6 GPIO 熄屏写入）。"""
        # 关屏前立即取消任何尚未完成的异步唤醒恢复任务
        self.cancel_pending_wake()
        logger.info("执行关屏操作（原因：%s）", reason)

        cmds = [CMD_VIDEO_OFF, CMD_POWER_OFF]
        extra_gpio = parse_gpio_writes(self._cfg.gpio_off_writes)
        if extra_gpio:
            logger.info("附加 %d 条自定义 GPIO 熄屏指令", len(extra_gpio))
            cmds.extend(extra_gpio)

        ok = self.send_commands(cmds, action_label=f"关屏({reason})")
        if ok:
            with self._lock:
                self._state.screen_state = "off"
            self._notify_state_change()
        return ok

    def screen_on(self, reason: str = "手动开屏") -> bool:
        """执行主控软通电并开启视频输出（若有配置则先执行 B6 GPIO 恢复写入）。"""
        logger.info("执行开屏操作（原因：%s）", reason)

        cmds: list[bytes] = []
        extra_gpio = parse_gpio_writes(self._cfg.gpio_on_writes)
        if extra_gpio:
            logger.info("前置 %d 条自定义 GPIO 唤醒恢复指令", len(extra_gpio))
            cmds.extend(extra_gpio)
        cmds.extend([CMD_POWER_ON, CMD_VIDEO_ON])

        ok = self.send_commands(cmds, action_label=f"开屏({reason})")
        if ok:
            with self._lock:
                self._state.screen_state = "on"
            self._notify_state_change()
        return ok

    def trigger_wake_recovery_async(
        self,
        source: str,
        on_recovered: Callable[[bool], None] | None = None,
    ) -> bool:
        """带去重防抖与竞态取消的异步唤醒恢复流程。"""
        now = time.monotonic()
        with self._lock:
            if now - self._last_wake_ts < self._cfg.wake_debounce_sec:
                logger.debug("忽略冷却窗口内的重复唤醒事件 (%s)", source)
                return False
            self._last_wake_ts = now
            self._wake_generation += 1
            generation = self._wake_generation
            cancel_event = threading.Event()
            self._wake_cancel_event = cancel_event

        delays = list(self._cfg.wake_retry_delays) or [1.5, 2.0, 3.0]

        def _worker() -> None:
            logger.info("启动唤醒恢复任务（来源：%s，重试间隔：%s 秒）", source, delays)
            for idx, delay in enumerate(delays, start=1):
                # 可中断等待：如果期间再次进入睡眠或手动关屏，立刻退出
                if cancel_event.wait(timeout=max(0.1, float(delay))):
                    logger.info("唤醒恢复任务已取消（被更新的电源或手动指令取代）")
                    return
                with self._lock:
                    if generation != self._wake_generation:
                        logger.info("唤醒恢复任务已过期，停止执行")
                        return

                logger.info("唤醒恢复第 %d/%d 次尝试发送开屏指令", idx, len(delays))
                if self.screen_on(reason=f"唤醒恢复-{source}"):
                    logger.info("唤醒恢复成功")
                    if on_recovered is not None:
                        try:
                            on_recovered(True)
                        except Exception as exc:
                            logger.error("唤醒后回调执行异常: %s", exc)
                    return

            logger.warning("唤醒后重试全部结束，仍未成功唤醒 AL125 设备")
            if on_recovered is not None:
                try:
                    on_recovered(False)
                except Exception as exc:
                    logger.error("唤醒失败回调执行异常: %s", exc)

        threading.Thread(
            target=_worker,
            name=f"al125-wake-{generation}",
            daemon=True,
        ).start()
        return True
