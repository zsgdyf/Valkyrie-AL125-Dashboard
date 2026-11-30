"""瓦尔基里 AL125 散热器屏幕自动休眠与系统托盘主入口。

默认无参数运行时：
  启动后台常驻服务（单实例互斥锁 + 顶层隐藏窗口电源监听 + 系统托盘图标），
  推荐通过 pythonw.exe 静默运行或开机自启。

命令行辅助参数（适合调试与脚本调用）：
  --status               显示设备在线状态、Myth.Cool 状态与配置摘要
  --off                  立即执行一次关屏并退出
  --on                   立即执行一次开屏并退出
  --poke-mythcool        普通权限唤起 Myth.Cool 窗口触发刷帧后自动收回
  --restart-mythcool     手动触发一次 Myth.Cool 重启并退出
  --install-autostart    写入当前用户注册表开机自启项
  --uninstall-autostart  移除当前用户注册表开机自启项
"""

from __future__ import annotations

import argparse
import logging
import sys

from al125 import __version__
from al125.autostart import disable_autostart, enable_autostart, is_autostart_enabled
from al125.config import DEFAULT_CONFIG_PATH, DEFAULT_LOG_FILE, load_config, setup_logging
from al125.hid_controller import MS9132Controller
from al125.mythcool import (
    find_mythcool_executable,
    is_mythcool_running,
    poke_mythcool_window,
    restart_mythcool,
)
from al125.win32_tray import SingleInstanceMutex, TrayWatcherApp


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(
        prog="al125_auto_sleep.pyw",
        description="瓦尔基里 AL125 (MS9132) Windows S3 睡眠自动熄屏与托盘工具",
    )
    parser.add_argument("--version", action="version", version=f"al125_auto_sleep {__version__}")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="查看设备、Myth.Cool 与自启状态")
    group.add_argument("--off", action="store_true", help="立即执行一次关屏并退出")
    group.add_argument("--on", action="store_true", help="立即执行一次开屏并退出")
    group.add_argument("--poke-mythcool", action="store_true", help="普通权限唤起 Myth.Cool 窗口触发刷帧后自动收回")
    group.add_argument("--restart-mythcool", action="store_true", help="立即尝试重启 Myth.Cool")
    group.add_argument("--install-autostart", action="store_true", help="启用当前用户开机自启")
    group.add_argument("--uninstall-autostart", action="store_true", help="禁用当前用户开机自启")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = load_config(DEFAULT_CONFIG_PATH)

    is_cli_mode = any([
        args.status,
        args.off,
        args.on,
        args.poke_mythcool,
        args.restart_mythcool,
        args.install_autostart,
        args.uninstall_autostart,
    ])
    logger = setup_logging(cfg, log_file=DEFAULT_LOG_FILE, console=is_cli_mode)
    controller = MS9132Controller(cfg)

    if args.install_autostart:
        cmd = enable_autostart()
        print(f"已启用当前用户开机自启：{cmd}")
        return 0

    if args.uninstall_autostart:
        removed = disable_autostart()
        print("已移除当前用户开机自启。" if removed else "当前未启用开机自启，无需移除。")
        return 0

    if args.status:
        st = controller.probe_device()
        myth_path = find_mythcool_executable(cfg)
        print(f"版本：{__version__}")
        print(f"设备状态：{st.status_summary()}")
        if st.connected:
            print(f"设备名称：{st.product_name or 'MS9132'} (SN: {st.serial_number or '未知'})")
            print(f"设备路径：{st.device_path}")
        wake_mode_map = {
            "poke": "自动唤起窗口刷帧 (poke)",
            "restart": "重启进程 (restart)",
            "none": "关闭 (none)",
        }
        print(f"Myth.Cool 运行中：{'是' if is_mythcool_running() else '否'}")
        print(f"Myth.Cool 路径：{myth_path or '未自动找到'}")
        print(f"唤醒后 Myth.Cool 自愈：{wake_mode_map.get(cfg.mythcool_wake_action, cfg.mythcool_wake_action)}")
        print(f"开机自动启动（当前用户）：{'开启' if is_autostart_enabled() else '关闭'}")
        print(f"配置文件：{DEFAULT_CONFIG_PATH}")
        print(f"日志文件：{DEFAULT_LOG_FILE}")
        return 0

    if args.off:
        ok = controller.screen_off(reason="命令行手动关屏")
        print("关屏指令发送成功。" if ok else "关屏指令发送失败，请查看日志。")
        return 0 if ok else 1

    if args.on:
        ok = controller.screen_on(reason="命令行手动开屏")
        print("开屏指令发送成功。" if ok else "开屏指令发送失败，请查看日志。")
        return 0 if ok else 1

    if args.poke_mythcool:
        res = poke_mythcool_window(cfg)
        print(res.message)
        return 0 if res.ok else 1

    if args.restart_mythcool:
        res = restart_mythcool(cfg)
        print(res.message)
        return 0 if res.ok else 1

    # 默认后台常驻模式：先获取单实例互斥锁，防止重复启动
    mutex = SingleInstanceMutex()
    if not mutex.acquire():
        logger.info("检测到已有 AL125 监听实例正在运行，本次启动自动退出。")
        return 0

    try:
        app = TrayWatcherApp(cfg, controller)
        return app.run()
    except Exception:
        logger.exception("AL125 后台服务发生未捕获异常")
        return 1
    finally:
        mutex.release()


if __name__ == "__main__":
    raise SystemExit(main())
