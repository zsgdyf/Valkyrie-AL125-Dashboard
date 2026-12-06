"""瓦尔基里 AL125 独立 240x240 监控仪表盘与自动休眠系统托盘主入口。

默认无参数运行时：
  启动后台常驻服务（单实例互斥锁 + 独立 240x240 仪表盘推流 + 顶层隐藏窗口电源监听 + 系统托盘图标），
  完全无需安装或运行官方 Myth.Cool，推荐通过 pythonw.exe 静默运行或开机自启。

命令行辅助参数（适合调试与脚本调用）：
  --status                     显示设备在线状态、传感器状态与配置摘要
  --sensors                    打印一次实时 CPU/GPU 传感器读数与来源
  --preview [PNG路径]          按当前实时传感器渲染一张 240x240 预览图并保存
  --dashboard-test [秒数]      前台实机推流测试 N 秒（默认 15 秒，Ctrl+C 可提前停止）
  --off                        立即执行一次关屏并退出
  --on                         立即执行一次开屏并退出
  --install-autostart          写入当前用户注册表开机自启项
  --uninstall-autostart        移除当前用户注册表开机自启项
"""

from __future__ import annotations

import argparse
import ctypes
import os
from pathlib import Path
import sys
import time

from al125 import __version__
from al125.autostart import disable_autostart, enable_autostart, get_autostart_mode
from al125.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_LOG_FILE,
    load_config,
    save_config,
    setup_logging,
)
from al125.dashboard import ValkyrieDashboardRenderer
from al125.hid_controller import MS9132Controller
from al125.ms9132_display import MS9132Display
from al125.mythcool import (
    find_mythcool_executable,
    is_mythcool_running,
    poke_mythcool_window,
    restart_mythcool,
)
from al125.sensors import DEFAULT_LHM_HELPER, SystemSensors
from al125.streamer import DashboardStreamer
from al125.win32_tray import SingleInstanceMutex, TrayWatcherApp


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(
        prog="al125_auto_sleep.pyw",
        description="瓦尔基里 AL125 (MS9132) 独立 240x240 硬件监控仪表盘与自动熄屏工具",
    )
    parser.add_argument("--version", action="version", version=f"al125_dashboard {__version__}")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="查看设备、传感器与自启状态")
    group.add_argument("--sensors", action="store_true", help="打印一次实时 CPU/GPU 传感器读数与来源")
    group.add_argument(
        "--preview",
        nargs="?",
        const="al125_preview.png",
        metavar="PNG_PATH",
        help="渲染当前仪表盘并保存为 PNG 预览图（默认 al125_preview.png）",
    )
    group.add_argument(
        "--dashboard-test",
        nargs="?",
        const=15.0,
        type=float,
        metavar="SECONDS",
        help="前台实机推流测试指定秒数（默认 15 秒）",
    )
    group.add_argument("--off", action="store_true", help="立即执行一次关屏并退出")
    group.add_argument("--on", action="store_true", help="立即执行一次开屏并退出")
    group.add_argument("--poke-mythcool", action="store_true", help="兼容旧命令：唤起 Myth.Cool 窗口触发刷帧")
    group.add_argument("--restart-mythcool", action="store_true", help="兼容旧命令：重启 Myth.Cool")
    group.add_argument("--install-autostart", action="store_true", help="启用当前用户开机自启")
    group.add_argument("--uninstall-autostart", action="store_true", help="禁用当前用户开机自启")
    return parser.parse_args(argv)


def _attach_parent_console_if_needed() -> None:
    """在 PyInstaller --noconsole 冻结模式下执行 CLI 参数时，挂载父控制台或安全回退空设备。"""
    if not getattr(sys, "frozen", False):
        return
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # ATTACH_PARENT_PROCESS = 0xFFFFFFFF
        if kernel32.AttachConsole(0xFFFFFFFF):
            if sys.stdout is None:
                sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
            if sys.stderr is None:
                sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
            return
    except Exception:
        pass
    # 无父控制台时（如 CI 管道或双击带参），回退到 os.devnull 避免 argparse 写 stdout 崩溃
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    raw_argv = argv if argv is not None else sys.argv[1:]
    if raw_argv:
        _attach_parent_console_if_needed()
    args = parse_args(argv)
    cfg = load_config(DEFAULT_CONFIG_PATH)

    is_cli_mode = any([
        args.status,
        args.sensors,
        args.preview is not None,
        args.dashboard_test is not None,
        args.off,
        args.on,
        args.poke_mythcool,
        args.restart_mythcool,
        args.install_autostart,
        args.uninstall_autostart,
    ])
    logger = setup_logging(cfg, log_file=DEFAULT_LOG_FILE, console=is_cli_mode and sys.stderr is not None)
    controller = MS9132Controller(cfg)

    if args.install_autostart:
        cmd = enable_autostart()
        print(f"已启用当前用户开机自启：{cmd}")
        return 0

    if args.uninstall_autostart:
        removed = disable_autostart()
        print("已移除当前用户开机自启。" if removed else "当前未启用开机自启，无需移除。")
        return 0

    if args.sensors:
        sensors = SystemSensors(
            enable_lhm_helper=cfg.enable_lhm_helper,
            cpu_temp_mode=cfg.cpu_temp_mode,
            cpu_freq_source=cfg.cpu_freq_source,
        )
        try:
            if cfg.enable_lhm_helper and sensors.lhm_helper_available:
                time.sleep(1.3)
            snap = sensors.read()
            print(f"CPU 频率：{snap.cpu_freq_mhz} MHz")
            print(f"CPU 占用：{snap.cpu_load_pct}%")
            print(f"CPU 温度：{snap.cpu_temp_c}°C (来源: {snap.cpu_temp_source})")
            print(f"GPU 温度：{snap.gpu_temp_c}°C (来源: {snap.gpu_source})")
            print(f"GPU 占用：{snap.gpu_load_pct}%")
            if snap.cpu_temp_c is None:
                print("提示：尚未读取到 CPU 封装温度。请运行 tools\\setup_lhm_sensor.ps1 -InstallPawnIO 安装开源签名驱动 PawnIO。")
        finally:
            sensors.close()
        return 0

    if args.preview is not None:
        sensors = SystemSensors(
            enable_lhm_helper=cfg.enable_lhm_helper,
            cpu_temp_mode=cfg.cpu_temp_mode,
            cpu_freq_source=cfg.cpu_freq_source,
        )
        try:
            if cfg.enable_lhm_helper and sensors.lhm_helper_available:
                time.sleep(1.3)
            snap = sensors.read()
            renderer = ValkyrieDashboardRenderer(
                background_image=cfg.dashboard_bg_image or None,
                hot_temp_threshold=cfg.dashboard_hot_temp,
            )
            img = renderer.render(snap)
            out_path = Path(args.preview).resolve()
            img.save(out_path)
            print(f"已生成 240x240 仪表盘预览图：{out_path}")
        finally:
            sensors.close()
        return 0

    if args.dashboard_test is not None:
        duration = max(1.0, float(args.dashboard_test))
        sensors = SystemSensors(
            enable_lhm_helper=cfg.enable_lhm_helper,
            cpu_temp_mode=cfg.cpu_temp_mode,
            cpu_freq_source=cfg.cpu_freq_source,
        )
        renderer = ValkyrieDashboardRenderer(
            background_image=cfg.dashboard_bg_image or None,
            hot_temp_threshold=cfg.dashboard_hot_temp,
        )
        disp = MS9132Display(
            hid_controller=controller,
            vid=cfg.vid,
            pid=cfg.pid,
            rotation=cfg.dashboard_rotation,
            flip_h=cfg.dashboard_flip_h,
            flip_v=cfg.dashboard_flip_v,
        )
        try:
            disp.connect()
            deadline = time.monotonic() + duration
            idx = 0
            print(f"正在向 AL125 实时推送监控仪表盘（持续 {duration:.0f} 秒，按 Ctrl+C 停止）...")
            while time.monotonic() < deadline:
                snap = sensors.read()
                img = renderer.render(snap)
                dt = disp.push_image(img)
                idx += 1
                print(
                    f"[{idx:02d}] CPU {snap.cpu_temp_c}°C({snap.cpu_temp_source}) "
                    f"{snap.cpu_freq_mhz}MHz {snap.cpu_load_pct}% | "
                    f"GPU {snap.gpu_temp_c}°C {snap.gpu_load_pct}% | {dt*1000:.1f}ms",
                    flush=True,
                )
                time.sleep(max(0.25, cfg.dashboard_refresh_sec))
        except KeyboardInterrupt:
            print("用户中断测试。")
        finally:
            disp.close()
            sensors.close()
        return 0

    if args.status:
        st = controller.probe_device()
        myth_path = find_mythcool_executable(cfg)
        print(f"版本：{__version__}")
        print(f"设备状态：{st.status_summary()}")
        if st.connected:
            print(f"设备名称：{st.product_name or 'MS9132'} (SN: {st.serial_number or '未知'})")
            print(f"设备路径：{st.device_path}")
        print(f"独立仪表盘推流：{'开启' if cfg.dashboard_enabled else '关闭'}（刷新间隔 {cfg.dashboard_refresh_sec}s，旋转 {cfg.dashboard_rotation}°）")
        print(f"开源 LHM 温度助手：{'已部署' if DEFAULT_LHM_HELPER.exists() else '未部署（运行 tools\\setup_lhm_sensor.ps1）'}")
        print(f"Myth.Cool 运行中：{'是（注意：会占用 MI_03 画面通道）' if is_mythcool_running() else '否（MI_03 通道空闲）'}")
        print(f"Myth.Cool 路径：{myth_path or '未找到'}")
        autostart_mode = get_autostart_mode(force_refresh=True)
        autostart_text = {
            "scheduled_task": "开启（最高权限计划任务）",
            "registry": "开启（当前用户注册表）",
            "none": "关闭",
        }[autostart_mode]
        print(f"开机自动启动：{autostart_text}")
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

    # 将可能新增的默认配置字段平滑补写到 config.json，便于用户查阅修改
    try:
        save_config(cfg, DEFAULT_CONFIG_PATH)
    except Exception:
        pass

    try:
        streamer = DashboardStreamer(cfg, controller)
        app = TrayWatcherApp(cfg, controller, streamer=streamer)
        return app.run()
    except Exception:
        logger.exception("AL125 后台服务发生未捕获异常")
        return 1
    finally:
        mutex.release()


if __name__ == "__main__":
    raise SystemExit(main())
