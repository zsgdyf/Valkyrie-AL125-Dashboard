"""暗室专用 MS9132 B5/B6 GPIO 寄存器门控交互式探测工具。

用途：
  当在全黑暗室复测发现标准关屏指令（A6 05 00 + A6 07 00）后屏幕仍存在极微弱灰背光时，
  可使用本工具安全探测 MS9132 的 B5（读寄存器）/ B6（写寄存器）门控方案（如 0xFB07 / 0xF037 / 0xF005）。

安全保护：
  - 每次写入寄存器前，自动使用 B5 读取并备份原始值。
  - 支持随时一键恢复全部修改过的寄存器并重新点亮屏幕。
  - 捕获 Ctrl+C 退出信号，提示并自动恢复已修改寄存器。
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

# 将项目根目录加入模块搜索路径
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from al125.config import load_config, setup_logging
from al125.hid_controller import MS9132Controller

# 已知与背光 / GPIO / 电源门控高度相关的候选寄存器地址
CANDIDATE_REGS = [
    (0xFB07, "常见背光 / GPIO 控制寄存器候选 1"),
    (0xF037, "常见 GPIO / 电源门控寄存器候选 2"),
    (0xF005, "常见功能 / 电源控制寄存器候选 3"),
    (0xF000, "芯片状态/ID 参考寄存器（仅建议只读）"),
    (0xF001, "芯片状态/ID 参考寄存器（仅建议只读）"),
]


def parse_hex_int(text: str) -> int:
    """解析十六进制或十进制整数输入。"""
    cleaned = text.strip()
    if cleaned.lower().startswith("0x"):
        return int(cleaned, 16)
    return int(cleaned, 16)


def print_registers(ctrl: MS9132Controller, addrs: list[tuple[int, str]]) -> None:
    """批量读取并打印候选寄存器当前值。"""
    print("\n--- 当前 MS9132 寄存器快照 (B5 只读) ---")
    for addr, desc in addrs:
        try:
            val, raw4 = ctrl.read_register(addr)
            print(f"  0x{addr:04X} = 0x{val:02X} (bin={val:08b}, 连续4字节={raw4.hex(' ').upper()})  # {desc}")
        except Exception as exc:
            print(f"  0x{addr:04X} 读取失败: {exc}")
    print("----------------------------------------\n")


def restore_all(ctrl: MS9132Controller, backups: dict[int, int]) -> None:
    """还原所有已备份的寄存器原值并恢复亮屏。"""
    if backups:
        print("\n正在还原已修改的寄存器...")
        for addr, orig_val in list(backups.items()):
            ok = ctrl.write_register(addr, orig_val)
            status = "成功" if ok else "失败"
            print(f"  还原 0x{addr:04X} -> 0x{orig_val:02X} [{status}]")
        backups.clear()
    print("发送标准唤醒开屏指令（A6 07 01 + A6 05 01）...")
    ctrl.screen_on(reason="GPIO探测结束恢复")
    print("已恢复。\n")


def main() -> int:
    cfg = load_config()
    setup_logging(cfg, console=False)
    ctrl = MS9132Controller(cfg)

    state = ctrl.probe_device()
    if not state.connected:
        print("错误：未检测到 MS9132 (VID=0x345F, PID=0x9132) 设备，请检查 USB 连接。")
        return 1

    print("=" * 60)
    print("  瓦尔基里 AL125 (MS9132) 暗室 B5/B6 GPIO 寄存器探测工具")
    print(f"  已连接设备：{state.product_name or 'MS9132'} (SN: {state.serial_number or '未知'})")
    print("=" * 60)

    # 记录首次修改前的寄存器原值 {addr: original_byte}
    backups: dict[int, int] = {}
    # 记录用户在本次探测中确认有效的写入 {addr: test_byte}
    applied_off: dict[int, int] = {}

    try:
        while True:
            print(
                "请选择操作：\n"
                "  [1] 发送标准关屏（A6 05 00 + A6 07 00）作为暗室对比基线\n"
                "  [2] 读取候选寄存器当前值（B5 只读，安全无副作用）\n"
                "  [3] 读取任意指定地址寄存器（B5 只读）\n"
                "  [4] 测试写入单个寄存器（B6 写入，自动备份原值，可随时还原）\n"
                "  [5] 交互式逐位试探候选寄存器（0xFB07 / 0xF037 / 0xF005 清零或置 0xFF 测试）\n"
                "  [6] 导出当前已生效的 config.json 片段\n"
                "  [7] 还原全部已改寄存器并恢复开屏\n"
                "  [0] 退出（若有未还原寄存器将自动询问/还原）"
            )
            choice = input("输入编号并回车: ").strip()

            if choice == "1":
                ok = ctrl.screen_off(reason="暗室基线对比")
                print("标准关屏发送" + ("成功，请在暗室观察是否仍有残余灰背光。" if ok else "失败！"))
            elif choice == "2":
                print_registers(ctrl, CANDIDATE_REGS)
            elif choice == "3":
                raw_addr = input("请输入 16 位寄存器十六进制地址（如 FB07 或 0xF037）: ").strip()
                try:
                    addr = parse_hex_int(raw_addr)
                    val, raw4 = ctrl.read_register(addr)
                    print(f"  0x{addr:04X} = 0x{val:02X} (bin={val:08b}, 连续4字节={raw4.hex(' ').upper()})\n")
                except Exception as exc:
                    print(f"读取失败: {exc}\n")
            elif choice == "4":
                raw_addr = input("请输入目标寄存器地址（十六进制，如 FB07）: ").strip()
                raw_val = input("请输入要写入的单字节值（十六进制，如 00 或 FF）: ").strip()
                try:
                    addr = parse_hex_int(raw_addr)
                    new_val = parse_hex_int(raw_val) & 0xFF
                    orig_val, _ = ctrl.read_register(addr)
                    if addr not in backups:
                        backups[addr] = orig_val
                    print(f"已备份原值 0x{addr:04X} = 0x{backups[addr]:02X}，准备写入 0x{new_val:02X}...")
                    if ctrl.write_register(addr, new_val):
                        after_val, _ = ctrl.read_register(addr)
                        print(f"写入完成，回读 0x{addr:04X} = 0x{after_val:02X}。")
                        keep = input("暗室观察：是否有效并记录到导出列表？(y=保留并记录 / n=立刻还原该寄存器): ").strip().lower()
                        if keep == "y":
                            applied_off[addr] = new_val
                            print(f"已记录 0x{addr:04X} = 0x{new_val:02X}。\n")
                        else:
                            ctrl.write_register(addr, orig_val)
                            print(f"已立刻还原 0x{addr:04X} -> 0x{orig_val:02X}。\n")
                except Exception as exc:
                    print(f"操作失败: {exc}\n")
            elif choice == "5":
                print("\n准备先执行标准关屏，然后逐个候选寄存器尝试写入 0x00 与 0xFF（每步都可立刻还原）。")
                ctrl.screen_off(reason="候选GPIO试探基线")
                for addr, desc in CANDIDATE_REGS[:3]:
                    orig_val, _ = ctrl.read_register(addr)
                    if addr not in backups:
                        backups[addr] = orig_val
                    print(f"\n>>> 测试寄存器 0x{addr:04X} ({desc})，当前原值 = 0x{orig_val:02X}")
                    for test_val in (0x00, 0xFF):
                        if test_val == orig_val:
                            continue
                        ans = input(f"  按回车写入 0x{test_val:02X}，输入 s 跳过，输入 q 结束试探: ").strip().lower()
                        if ans == "q":
                            break
                        if ans == "s":
                            continue
                        ctrl.write_register(addr, test_val)
                        after_val, _ = ctrl.read_register(addr)
                        print(f"  已写入 0x{test_val:02X}（回读=0x{after_val:02X}），请观察暗室背光变化！")
                        verdict = input("  是否彻底消除了残余背光？(y=记录有效 / 回车=还原原值继续): ").strip().lower()
                        if verdict == "y":
                            applied_off[addr] = test_val
                            print(f"  已记录有效项：0x{addr:04X} -> 0x{test_val:02X}")
                            break
                        ctrl.write_register(addr, orig_val)
                        print(f"  已还原 0x{addr:04X} -> 0x{orig_val:02X}")
                    else:
                        continue
                    break
                print()
            elif choice == "6":
                if not applied_off:
                    print("当前尚未记录任何有效 GPIO 写入项。\n")
                else:
                    snippet = {
                        "gpio_off_writes": [
                            {"addr": f"0x{addr:04X}", "value": f"0x{val:02X}"}
                            for addr, val in applied_off.items()
                        ],
                        "gpio_on_writes": [
                            {"addr": f"0x{addr:04X}", "value": f"0x{backups.get(addr, 0):02X}"}
                            for addr in applied_off
                        ],
                    }
                    print("\n可将以下字段合并到 config.json 中：")
                    print(json.dumps(snippet, ensure_ascii=False, indent=2))
                    print()
            elif choice == "7":
                restore_all(ctrl, backups)
                applied_off.clear()
            elif choice == "0":
                break
            else:
                print("无效输入，请重新选择。\n")
    except KeyboardInterrupt:
        print("\n收到中断信号 (Ctrl+C)...")
    finally:
        if backups:
            restore_all(ctrl, backups)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
