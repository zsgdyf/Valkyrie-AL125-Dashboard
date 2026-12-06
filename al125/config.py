"""配置管理与日志轮转初始化模块。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
from typing import Any


def get_app_root() -> Path:
    """获取程序根目录：PyInstaller 冻结模式取 exe 所在目录，源码模式取仓库根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


# 项目/程序根目录（保证打包为 exe 后 config.json、logs/、vendor/ 均落在 exe 同级目录）
PROJECT_ROOT = get_app_root()
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
DEFAULT_LOG_DIR = PROJECT_ROOT / "logs"
DEFAULT_LOG_FILE = DEFAULT_LOG_DIR / "al125_sleep.log"


@dataclass
class AppConfig:
    """应用持久化配置项。"""

    # MS9132 USB 设备标识
    vid: int = 0x345F
    pid: int = 0x9132

    # 唤醒后重试等待间隔序列（秒），用于等待 USB 重新枚举完成
    wake_retry_delays: list[float] = field(default_factory=lambda: [1.5, 2.0, 3.0, 5.0])
    # 唤醒事件去重冷却时间（秒），防止 PBT_APMRESUMEAUTOMATIC 与 PBT_APMRESUMESUSPEND 重复触发
    wake_debounce_sec: float = 5.0
    # 单条 HID 指令之间的间隔（秒）
    cmd_interval_sec: float = 0.05
    # 单次 HID 操作异常时的立即重试次数
    hid_retry_count: int = 2

    # S3 唤醒后对 Myth.Cool 的自愈模式：
    # "none"    = 关闭（默认，避免普通权限下因 Myth.Cool 主进程提权触发 Windows UIPI 拦截提示）
    # "poke"    = 唤起 Myth.Cool 窗口触发刷帧后自动收回（需与 Myth.Cool 同为管理员权限时生效）
    # "restart" = 唤醒后完整重启 Myth.Cool（需与 Myth.Cool 同为管理员权限时生效）
    mythcool_wake_action: str = "none"
    # 兼容旧版布尔开关（若配置中未显式指定 mythcool_wake_action 且本项为 True，将映射为 "restart"）
    restart_mythcool_on_wake: bool = False
    # 屏幕恢复指令成功后再等待多少秒触发 Myth.Cool 唤起/重启
    mythcool_restart_delay_sec: float = 2.5
    # 唤起 Myth.Cool 窗口后停留多少秒供其重连并推帧，随后自动收回
    mythcool_poke_hold_sec: float = 2.5
    # 刷帧完成后自动收回窗口的方式："hide"（原不可见则隐藏，原最小化则最小化）或 "minimize"（统一最小化）
    mythcool_hide_mode: str = "hide"
    # Myth.Cool 可执行文件路径，留空时自动探测常见安装目录
    mythcool_path: str = ""
    # 启动 Myth.Cool 时附带的命令行参数列表
    mythcool_args: list[str] = field(default_factory=list)
    # 启动时是否隐藏/最小化 Myth.Cool 窗口（仅作用于 restart 模式新拉起进程）
    mythcool_launch_minimized: bool = True

    # 可选高级配置：暗室排查确认有效后，可在此追加 MS9132 B6 GPIO 寄存器写入列表
    # 格式示例：[{"addr": "0xFB07", "value": "0x00"}]
    gpio_off_writes: list[dict[str, str]] = field(default_factory=list)
    gpio_on_writes: list[dict[str, str]] = field(default_factory=list)

    # ---- 独立 AL125 240x240 硬件监控仪表盘推流配置（无需 Myth.Cool） ----
    dashboard_enabled: bool = True
    # 推流刷新间隔（秒），默认 1.0s（兼顾实时性与极低 CPU 占用）
    dashboard_refresh_sec: float = 1.0
    # 画面顺时针旋转角度：0 / 90 / 180 / 270
    dashboard_rotation: int = 0
    # 画面水平/垂直镜像开关
    dashboard_flip_h: bool = False
    dashboard_flip_v: bool = False
    # 可选自定义背景图路径（留空使用官方同款哑光深炭底色）
    dashboard_bg_image: str = ""
    # 高温告警变色阈值（°C）
    dashboard_hot_temp: int = 80
    # 是否启用内嵌开源 LibreHardwareMonitorLib 助手采集 Intel CPU 真实封装温度
    enable_lhm_helper: bool = True
    # CPU 温度传感器点位偏好："core_average"（核心平均，贴近游戏加加）| "package"（封装热点）| "core_max"（最高核心）
    cpu_temp_mode: str = "core_average"
    # CPU 频率来源："pdh_pcore"（性能核平均，默认，不被 E-Core 拉低）| "pdh"（全核综合，与任务管理器一致）| "lhm_max"（LHM 单核最高睿频）
    cpu_freq_source: str = "pdh_pcore"
    # S3 唤醒后等待 USB 枚举稳定再自动冷启动重连推流的延迟（秒）
    wake_resume_dashboard_delay_sec: float = 2.0

    # 日志轮转配置
    log_level: str = "INFO"
    log_max_bytes: int = 1024 * 1024  # 单文件 1 MB
    log_backup_count: int = 3         # 最多保留 3 个历史归档

    # 托盘通知偏好
    show_tray_notifications: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        """从字典构建配置对象，自动忽略未知字段并容错处理类型。"""
        defaults = asdict(cls())
        merged: dict[str, Any] = {}
        for key, default_val in defaults.items():
            val = data.get(key, default_val)
            if isinstance(default_val, bool):
                merged[key] = bool(val)
            elif isinstance(default_val, int):
                try:
                    merged[key] = int(val, 0) if isinstance(val, str) else int(val)
                except (ValueError, TypeError):
                    merged[key] = default_val
            elif isinstance(default_val, float):
                try:
                    merged[key] = float(val)
                except (ValueError, TypeError):
                    merged[key] = default_val
            elif isinstance(default_val, list):
                merged[key] = val if isinstance(val, list) else list(default_val)
            elif isinstance(default_val, str):
                merged[key] = str(val) if val is not None else default_val
            else:
                merged[key] = val
        cfg = cls(**merged)
        # 兼容旧配置：仅当旧版显式开启 restart_mythcool_on_wake 且未设置新版字段时，沿用 restart
        if "mythcool_wake_action" not in data and cfg.restart_mythcool_on_wake:
            cfg.mythcool_wake_action = "restart"
        if cfg.mythcool_wake_action not in ("poke", "restart", "none"):
            cfg.mythcool_wake_action = "none"
        if cfg.mythcool_hide_mode not in ("hide", "minimize"):
            cfg.mythcool_hide_mode = "hide"
        if cfg.cpu_temp_mode not in ("core_average", "package", "core_max"):
            cfg.cpu_temp_mode = "core_average"
        if cfg.cpu_freq_source not in ("pdh_pcore", "pdh", "lhm_max"):
            cfg.cpu_freq_source = "pdh_pcore"
        cfg.restart_mythcool_on_wake = (cfg.mythcool_wake_action == "restart")
        return cfg

    def to_dict(self) -> dict[str, Any]:
        """导出为可序列化的字典。"""
        return asdict(self)


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    """加载配置文件；若不存在则自动写入默认配置。"""
    if not config_path.exists():
        cfg = AppConfig()
        save_config(cfg, config_path)
        return cfg

    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("配置文件根节点必须是 JSON 对象")
        return AppConfig.from_dict(raw)
    except Exception as exc:
        logging.getLogger(__name__).warning("读取配置失败，已回退默认配置: %s", exc)
        return AppConfig()


def save_config(cfg: AppConfig, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    """持久化保存配置文件（原子替换避免中途损坏）。"""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = config_path.with_suffix(".json.tmp")
    content = json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2) + "\n"
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(config_path)


def setup_logging(
    cfg: AppConfig,
    log_file: Path = DEFAULT_LOG_FILE,
    console: bool = False,
) -> logging.Logger:
    """初始化带大小轮转的全局日志系统。"""
    log_file.parent.mkdir(parents=True, exist_ok=True)

    level = getattr(logging, cfg.log_level.upper(), logging.INFO)
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    # 避免重复添加 Handler
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        filename=str(log_file),
        maxBytes=max(64 * 1024, cfg.log_max_bytes),
        backupCount=max(1, cfg.log_backup_count),
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    if console:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)

    return logging.getLogger("al125")
