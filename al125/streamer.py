"""AL125 独立仪表盘后台推流守护服务（支持断线自愈、熄屏暂停与 S3 唤醒自动重连）。"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import threading
import time
from typing import Callable

from .config import AppConfig
from .dashboard import ValkyrieDashboardRenderer
from .hid_controller import MS9132Controller
from .ms9132_display import MS9132Display
from .sensors import SensorSnapshot, SystemSensors

logger = logging.getLogger(__name__)


@dataclass
class StreamerStatus:
    """推流服务状态快照，供托盘菜单与悬停提示展示。"""

    enabled: bool = False
    paused: bool = False
    streaming: bool = False
    frames_sent: int = 0
    last_frame_ms: float = 0.0
    last_error: str = ""
    last_snapshot: SensorSnapshot | None = None

    def short_summary(self) -> str:
        if not self.enabled:
            return "仪表盘推流：已关闭"
        if self.paused:
            return "仪表盘推流：已暂停"
        if self.streaming:
            return f"仪表盘推流：运行中 ({self.last_frame_ms:.0f}ms)"
        return "仪表盘推流：等待连接设备..."

    def metrics_summary(self) -> str:
        s = self.last_snapshot
        if s is None:
            return "监控数据：等待采样..."
        ct = f"{s.cpu_temp_c}°C" if s.cpu_temp_c is not None else "--°C"
        cf = f"{s.cpu_freq_mhz}MHz" if s.cpu_freq_mhz is not None else "--MHz"
        gt = f"{s.gpu_temp_c}°C" if s.gpu_temp_c is not None else "--°C"
        gl = f"{s.gpu_load_pct}%" if s.gpu_load_pct is not None else "--%"
        src_hint = "" if s.cpu_temp_c is not None else " (缺温度源)"
        return f"CPU {ct} · {cf} | GPU {gt} · {gl}{src_hint}"


class DashboardStreamer:
    """后台低占用仪表盘推流器，与 MS9132Controller 协同处理关屏与 S3 唤醒恢复。"""

    def __init__(
        self,
        cfg: AppConfig,
        controller: MS9132Controller,
        on_status_change: Callable[[StreamerStatus], None] | None = None,
    ) -> None:
        self._cfg = cfg
        self._ctrl = controller
        self._on_status_change = on_status_change

        self._display = MS9132Display(
            hid_controller=controller,
            vid=cfg.vid,
            pid=cfg.pid,
            width=240,
            height=240,
            rotation=cfg.dashboard_rotation,
            flip_h=cfg.dashboard_flip_h,
            flip_v=cfg.dashboard_flip_v,
        )
        self._renderer = ValkyrieDashboardRenderer(
            width=240,
            height=240,
            background_image=cfg.dashboard_bg_image or None,
            hot_temp_threshold=cfg.dashboard_hot_temp,
        )
        self._sensors: SystemSensors | None = None

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._enabled = bool(cfg.dashboard_enabled)
        self._paused = False
        self._force_reconnect = False
        self._reset_backoff = False
        self._resume_not_before = 0.0
        self._status = StreamerStatus(enabled=self._enabled)

    @property
    def status(self) -> StreamerStatus:
        with self._lock:
            return StreamerStatus(
                enabled=self._status.enabled,
                paused=self._status.paused,
                streaming=self._status.streaming,
                frames_sent=self._status.frames_sent,
                last_frame_ms=self._status.last_frame_ms,
                last_error=self._status.last_error,
                last_snapshot=self._status.last_snapshot,
            )

    def set_status_callback(self, callback: Callable[[StreamerStatus], None] | None) -> None:
        with self._lock:
            self._on_status_change = callback

    def _notify(self) -> None:
        cb = self._on_status_change
        if cb is not None:
            try:
                cb(self.status)
            except Exception as exc:
                logger.debug("推流状态回调异常: %s", exc)

    def start(self) -> None:
        """启动后台推流守护线程（即使当前为 paused/disabled 也可随时恢复）。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            if self._sensors is None:
                interval_ms = int(max(300, self._cfg.dashboard_refresh_sec * 1000))
                self._sensors = SystemSensors(
                    poll_interval_ms=interval_ms,
                    enable_lhm_helper=self._cfg.enable_lhm_helper,
                    cpu_temp_mode=self._cfg.cpu_temp_mode,
                    cpu_freq_source=self._cfg.cpu_freq_source,
                )
            self._thread = threading.Thread(
                target=self._loop,
                name="al125-dashboard-streamer",
                daemon=True,
            )
            self._thread.start()
            logger.info(
                "AL125 仪表盘推流守护线程已启动（启用=%s，刷新间隔=%.2fs）",
                self._enabled,
                self._cfg.dashboard_refresh_sec,
            )

    def stop(self) -> None:
        """彻底停止推流线程并释放所有 USB / 传感器资源。"""
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self._display.close()
        if self._sensors is not None:
            self._sensors.close()
            self._sensors = None
        with self._lock:
            self._status.streaming = False
        logger.info("AL125 仪表盘推流守护线程已安全停止")

    def set_enabled(self, enabled: bool) -> None:
        """切换仪表盘推流总开关。"""
        with self._lock:
            self._enabled = bool(enabled)
            self._status.enabled = self._enabled
            if self._enabled:
                self._paused = False
                self._status.paused = False
                self._force_reconnect = True
                self._reset_backoff = True
            else:
                self._status.streaming = False
        if not enabled:
            self._display.close()
        self._wake_event.set()
        self._notify()

    def pause_for_screen_off(self, reason: str = "关屏") -> None:
        """在执行关屏或进入 S3 睡眠前立即暂停推流并释放 MI_03 句柄。"""
        with self._lock:
            self._paused = True
            self._status.paused = True
            self._status.streaming = False
        self._display.close()
        self._wake_event.set()
        logger.info("已暂停仪表盘推流并释放 Bulk 句柄（原因：%s）", reason)
        self._notify()

    def resume_streaming(self, delay_sec: float = 0.0, force_reconnect: bool = True, reason: str = "恢复") -> None:
        """恢复仪表盘推流（常用于手动开屏或 S3 唤醒后自动冷启动重连）。"""
        with self._lock:
            if not self._enabled:
                return
            self._paused = False
            self._status.paused = False
            if force_reconnect:
                self._force_reconnect = True
            self._reset_backoff = True
            self._resume_not_before = time.monotonic() + max(0.0, float(delay_sec))
        self._wake_event.set()
        logger.info("已请求恢复仪表盘推流（原因：%s，延迟=%.1fs，强制重连=%s）", reason, delay_sec, force_reconnect)
        self._notify()

    def set_cpu_temp_mode(self, mode: str) -> None:
        """实时切换 CPU 温度传感器点位（下一帧即生效，无需重启）。"""
        with self._lock:
            self._cfg.cpu_temp_mode = mode
            if self._sensors is not None:
                self._sensors.set_cpu_temp_mode(mode)
        self._wake_event.set()
        self._notify()

    def set_cpu_freq_source(self, source: str) -> None:
        """实时切换 CPU 频率采集来源（P-Core 性能核平均 / PDH 全核动态频率 / LHM 单核最高睿频）。"""
        if source not in ("pdh_pcore", "pdh", "lhm_max"):
            return
        with self._lock:
            self._cfg.cpu_freq_source = source
            if self._sensors is not None:
                self._sensors.set_cpu_freq_source(source)
        self._wake_event.set()
        self._notify()

    def set_orientation(self, rotation: int, flip_h: bool, flip_v: bool) -> None:
        """实时更新画面旋转角度与镜像状态，并立即触发重绘推帧。"""
        rot = int(rotation) % 360
        if rot not in (0, 90, 180, 270):
            rot = 0
        with self._lock:
            self._cfg.dashboard_rotation = rot
            self._cfg.dashboard_flip_h = bool(flip_h)
            self._cfg.dashboard_flip_v = bool(flip_v)
            self._display.set_orientation(rotation=rot, flip_h=flip_h, flip_v=flip_v)
        self._wake_event.set()
        self._notify()

    def set_refresh_sec(self, refresh_sec: float) -> None:
        """实时更新推流刷新间隔（安全下限 0.25s），并同步调整 LHM 采样周期。"""
        sec = max(0.25, float(refresh_sec))
        with self._lock:
            self._cfg.dashboard_refresh_sec = sec
            if self._sensors is not None:
                self._sensors.set_poll_interval_ms(int(max(300, sec * 1000)))
        self._wake_event.set()
        self._notify()

    def apply_config(self, new_cfg: AppConfig) -> None:
        """热应用从 config.json 重新加载的配置，原地同步所有模块引用并立即刷新画面。"""
        with self._lock:
            old_enabled = self._enabled
            # 原地更新共享 AppConfig 实例，使 Controller / Streamer / Tray 同步感知最新配置
            self._cfg.__dict__.update(new_cfg.__dict__)
            rot = int(self._cfg.dashboard_rotation) % 360
            if rot not in (0, 90, 180, 270):
                rot = 0
                self._cfg.dashboard_rotation = 0
            self._display.set_orientation(
                rotation=rot,
                flip_h=self._cfg.dashboard_flip_h,
                flip_v=self._cfg.dashboard_flip_v,
            )
            self._renderer.update_style(
                background_image=self._cfg.dashboard_bg_image or None,
                hot_temp_threshold=self._cfg.dashboard_hot_temp,
            )
            if self._sensors is not None:
                self._sensors.set_cpu_temp_mode(self._cfg.cpu_temp_mode)
                self._sensors.set_cpu_freq_source(self._cfg.cpu_freq_source)
                self._sensors.set_poll_interval_ms(int(max(300, self._cfg.dashboard_refresh_sec * 1000)))
                self._sensors.set_lhm_enabled(self._cfg.enable_lhm_helper)

            target_enabled = bool(self._cfg.dashboard_enabled)

        if target_enabled != old_enabled:
            self.set_enabled(target_enabled)
        else:
            self._wake_event.set()
            self._notify()

    def request_reconnect(self) -> None:
        """立即触发一次冷启动重连并刷新画面。"""
        with self._lock:
            self._paused = False
            self._status.paused = False
            self._force_reconnect = True
            self._reset_backoff = True
            self._resume_not_before = 0.0
        self._wake_event.set()
        self._notify()

    def _wait_interruptible(self, seconds: float) -> None:
        if seconds <= 0:
            return
        self._wake_event.wait(timeout=seconds)
        self._wake_event.clear()

    def _loop(self) -> None:
        initial_backoff = 1.5
        max_backoff = 30.0
        retry_backoff = initial_backoff
        consecutive_failures = 0
        last_error_key = ""
        last_notify_ts = 0.0

        def _handle_failure(stage_label: str, exc: Exception) -> None:
            nonlocal retry_backoff, consecutive_failures, last_error_key
            err_msg = str(exc)
            err_key = f"{stage_label}:{err_msg}"
            if err_key != last_error_key:
                last_error_key = err_key
                consecutive_failures = 1
            else:
                consecutive_failures += 1

            # 释放用户态句柄（绝不调用 USB reset）并同步托盘离线告警状态
            self._display.close()
            self._ctrl.mark_disconnected(err_msg, action_label=stage_label)
            with self._lock:
                self._status.streaming = False
                self._status.last_error = err_msg
                self._force_reconnect = True
            self._notify()

            # 对持续同类故障执行日志节流，避免长时间无响应时刷满轮转日志
            if consecutive_failures <= 3:
                logger.warning("%s（%.1fs 后重试）: %s", stage_label, retry_backoff, err_msg)
            elif consecutive_failures % 10 == 0:
                logger.warning(
                    "%s已连续失败 %d 次（%.1fs 后继续后台重试；若持续黑屏请尝试重启 USB 设备或断电冷复位）: %s",
                    stage_label,
                    consecutive_failures,
                    retry_backoff,
                    err_msg,
                )
            else:
                logger.debug(
                    "%s（连续第 %d 次失败，%.1fs 后重试）: %s",
                    stage_label,
                    consecutive_failures,
                    retry_backoff,
                    err_msg,
                )

            self._wait_interruptible(retry_backoff)
            retry_backoff = min(max_backoff, retry_backoff * 1.6)

        while not self._stop_event.is_set():
            with self._lock:
                enabled = self._enabled
                paused = self._paused
                force_reconn = self._force_reconnect
                wait_until = self._resume_not_before
                if self._reset_backoff:
                    self._reset_backoff = False
                    retry_backoff = initial_backoff
                    consecutive_failures = 0
                    last_error_key = ""

            if not enabled or paused:
                if self._display.is_connected:
                    self._display.close()
                self._wait_interruptible(0.5)
                continue

            now_mono = time.monotonic()
            if wait_until > now_mono:
                self._wait_interruptible(min(0.5, wait_until - now_mono))
                continue

            # 若需要冷启动重连（首次启动 / S3 唤醒 / 手动重连 / 断线恢复）
            if force_reconn or not self._display.is_connected:
                with self._lock:
                    self._force_reconnect = False
                try:
                    # 连续多次失败后静默 HID 单条明细，防止日志刷屏
                    self._display.connect(log_hid_errors=(consecutive_failures < 3))
                except Exception as exc:
                    _handle_failure("MS9132 推流连接失败", exc)
                    continue

            # 采集实时传感器并渲染推送一帧
            t_start = time.perf_counter()
            try:
                assert self._sensors is not None
                snap = self._sensors.read()
                img = self._renderer.render(snap)
                dt = self._display.push_image(img, timeout_ms=2000)

                was_streaming = self._status.streaming
                if consecutive_failures > 0:
                    logger.info("MS9132 推流已恢复正常（此前连续失败 %d 次）", consecutive_failures)
                # 仅在真正成功推完一帧后重置指数退避并标记托盘为绿色亮屏
                retry_backoff = initial_backoff
                consecutive_failures = 0
                last_error_key = ""
                if not was_streaming:
                    self._ctrl.mark_screen_on("仪表盘冷启动推流")

                with self._lock:
                    self._status.streaming = True
                    self._status.frames_sent += 1
                    self._status.last_frame_ms = dt * 1000.0
                    self._status.last_error = ""
                    self._status.last_snapshot = snap

                # 状态切换时立即通知托盘；稳态下每 5 秒刷新一次托盘悬停温度
                if (not was_streaming) or (time.monotonic() - last_notify_ts >= 5.0):
                    last_notify_ts = time.monotonic()
                    self._notify()
            except Exception as exc:
                _handle_failure("推流帧发送异常，准备安全重连", exc)
                continue

            elapsed = time.perf_counter() - t_start
            interval = max(0.25, float(self._cfg.dashboard_refresh_sec))
            rest = interval - elapsed
            if rest > 0:
                self._wait_interruptible(rest)
