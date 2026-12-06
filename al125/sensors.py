"""AL125 超轻量多源硬件传感器采集模块（CPU 频率/占用/温度 + GPU 温度/占用）。

采集策略（极低开销、零第三方常驻软件强依赖）：
- GPU 温度 & GPU 占用：优先通过 ctypes 直调系统 nvml.dll（NVIDIA 官方驱动，免管理员、耗时 <1ms）；
  若无 NVIDIA 显卡则回退至 LibreHardwareMonitor / 共享内存。
- CPU 频率 & CPU 占用：优先通过 ctypes 直调 pdh.dll 英文不变计数器（与任务管理器睿频/负载一致，
  免管理员、零子进程）；若 LibreHardwareMonitor 助手提供实时核心最高睿频也可采用。
- CPU 温度多源优先级链（自动回退）：
  1) 内嵌轻量开源助手 vendor/lhm/al125_sensor_helper.exe（LibreHardwareMonitorLib + PawnIO）
  2) AIDA64 共享内存（AIDA64_SensorValues，普通权限直读）
  3) HWiNFO64 共享内存（Global\\HWiNFO_SENS_SM2，普通权限直读）
  4) Core Temp 共享内存（CoreTempMappingObject，普通权限直读）
  若上述源均暂未就绪，返回 None（界面显示 "--°C"，绝不使用恒定的 ACPI 假温度）。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import logging
import mmap
from pathlib import Path
import re
import struct
import subprocess
import threading
import time
from typing import Any

from .config import PROJECT_ROOT

logger = logging.getLogger(__name__)

DEFAULT_LHM_HELPER = PROJECT_ROOT / "vendor" / "lhm" / "al125_sensor_helper.exe"


@dataclass
class SensorSnapshot:
    """单次传感器采集快照。"""

    cpu_freq_mhz: int | None = None
    cpu_load_pct: int | None = None
    cpu_temp_c: int | None = None
    gpu_temp_c: int | None = None
    gpu_load_pct: int | None = None
    cpu_temp_source: str = "none"
    gpu_source: str = "none"
    timestamp: float = 0.0


# =====================================================================
# 1. NVIDIA NVML 直读（GPU 温度 & GPU 占用，零依赖免管理员）
# =====================================================================
class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class NvmlReader:
    """通过 ctypes 直接调用 nvml.dll 读取 NVIDIA 显卡温度与占用率。"""

    def __init__(self, device_index: int = 0) -> None:
        self._index = device_index
        self._dll: Any = None
        self._handle = ctypes.c_void_p()
        self._ready = False
        self._init()

    def _init(self) -> None:
        for dll_name in ("nvml.dll", r"C:\Windows\System32\nvml.dll"):
            try:
                dll = ctypes.WinDLL(dll_name)
                dll.nvmlInit_v2.restype = ctypes.c_int
                dll.nvmlShutdown.restype = ctypes.c_int
                dll.nvmlDeviceGetHandleByIndex_v2.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
                dll.nvmlDeviceGetHandleByIndex_v2.restype = ctypes.c_int
                dll.nvmlDeviceGetTemperature.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
                dll.nvmlDeviceGetTemperature.restype = ctypes.c_int
                dll.nvmlDeviceGetUtilizationRates.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NvmlUtilization)]
                dll.nvmlDeviceGetUtilizationRates.restype = ctypes.c_int

                if dll.nvmlInit_v2() != 0:
                    continue
                handle = ctypes.c_void_p()
                if dll.nvmlDeviceGetHandleByIndex_v2(self._index, ctypes.byref(handle)) != 0:
                    dll.nvmlShutdown()
                    continue
                self._dll = dll
                self._handle = handle
                self._ready = True
                logger.info("NVML 显卡传感器初始化成功（设备索引 %d）", self._index)
                return
            except Exception:
                continue

    @property
    def ready(self) -> bool:
        return self._ready

    def read(self) -> tuple[int | None, int | None]:
        """返回 `(gpu_temp_c, gpu_load_pct)`。"""
        if not self._ready or self._dll is None:
            return None, None
        temp_val: int | None = None
        load_val: int | None = None
        try:
            temp = ctypes.c_uint()
            if self._dll.nvmlDeviceGetTemperature(self._handle, 0, ctypes.byref(temp)) == 0:
                temp_val = int(temp.value)
            util = _NvmlUtilization()
            if self._dll.nvmlDeviceGetUtilizationRates(self._handle, ctypes.byref(util)) == 0:
                load_val = max(0, min(100, int(util.gpu)))
        except Exception as exc:
            logger.debug("NVML 读取异常: %s", exc)
        return temp_val, load_val

    def close(self) -> None:
        if self._ready and self._dll is not None:
            try:
                self._dll.nvmlShutdown()
            except Exception:
                pass
        self._ready = False
        self._dll = None


# =====================================================================
# 2. Windows PDH 性能计数器直读（CPU 实时睿频与占用，免管理员）
# =====================================================================
PDH_FMT_DOUBLE = 0x00000200


class _PdhFmtCounterValueUnion(ctypes.Union):
    _fields_ = [
        ("longValue", ctypes.c_long),
        ("doubleValue", ctypes.c_double),
        ("largeValue", ctypes.c_longlong),
        ("AnsiStringValue", ctypes.c_char_p),
        ("WideStringValue", ctypes.c_wchar_p),
    ]


class _PdhFmtCounterValue(ctypes.Structure):
    _fields_ = [
        ("CStatus", wintypes.DWORD),
        ("union", _PdhFmtCounterValueUnion),
    ]


class _GroupAffinity(ctypes.Structure):
    _fields_ = [
        ("Mask", ctypes.c_size_t),
        ("Group", wintypes.WORD),
        ("Reserved", wintypes.WORD * 3),
    ]


CPU_FREQ_SOURCES: tuple[str, ...] = ("pdh_pcore", "pdh", "lhm_max")


def _detect_pcore_pdh_instances() -> list[str]:
    """检测混合架构 CPU 的 P-Core（性能核）PDH 逻辑处理器实例名（如 '0,0'）。

    通过 Win32 GetLogicalProcessorInformationEx(RelationProcessorCore) 读取各物理核心的
    EfficiencyClass（能效等级）：
    - 在 Intel 12/13/14 代等大小核架构上，性能核（P-Core）的 EfficiencyClass 高于能效核（E-Core），
      返回所有最高 EfficiencyClass 核心对应的 PDH 实例名列表。
    - 在非混合架构 CPU（所有核心 EfficiencyClass 相同）上返回空列表，直接复用 _Total 计数器即可。
    """
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetLogicalProcessorInformationEx.argtypes = [
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetLogicalProcessorInformationEx.restype = wintypes.BOOL

        relation_processor_core = 0
        buf_size = wintypes.DWORD(0)
        kernel32.GetLogicalProcessorInformationEx(relation_processor_core, None, ctypes.byref(buf_size))
        if buf_size.value == 0:
            return []

        buf = ctypes.create_string_buffer(buf_size.value)
        if not kernel32.GetLogicalProcessorInformationEx(relation_processor_core, buf, ctypes.byref(buf_size)):
            return []

        raw = buf.raw
        ga_size = ctypes.sizeof(_GroupAffinity)
        mask_bits = ctypes.sizeof(ctypes.c_size_t) * 8
        cores: list[tuple[int, list[str]]] = []

        offset = 0
        while offset + 32 <= buf_size.value:
            rel, rec_size = struct.unpack_from("<II", raw, offset)
            if rec_size < 32 or offset + rec_size > buf_size.value:
                break
            if rel == relation_processor_core:
                _flags, eff_class = struct.unpack_from("<BB", raw, offset + 8)
                group_count = struct.unpack_from("<H", raw, offset + 30)[0]
                instances: list[str] = []
                for g_idx in range(group_count):
                    ga_off = offset + 32 + g_idx * ga_size
                    if ga_off + ga_size > offset + rec_size:
                        break
                    ga = _GroupAffinity.from_buffer_copy(raw, ga_off)
                    for bit in range(mask_bits):
                        if (ga.Mask >> bit) & 1:
                            instances.append(f"{ga.Group},{bit}")
                if instances:
                    cores.append((eff_class, instances))
            offset += rec_size

        if not cores:
            return []

        eff_classes = {eff for eff, _ in cores}
        # 仅混合架构（存在多种 EfficiencyClass）时单独筛选性能核，传统全大核直接复用 _Total
        if len(eff_classes) <= 1:
            return []

        max_eff = max(eff_classes)
        pcore_instances: list[str] = []
        for eff, insts in cores:
            if eff == max_eff:
                pcore_instances.extend(insts)
        return pcore_instances
    except Exception as exc:
        logger.debug("检测 P-Core 处理器拓扑失败，将回退全核 _Total: %s", exc)
        return []


class PdhCpuReader:
    """通过 ctypes 直调 pdh.dll 英文不变计数器，实时获取 CPU 睿频频率（支持全核与 P-Core 性能核平均）与占用率。"""

    def __init__(self) -> None:
        self._pdh: Any = None
        self._query = ctypes.c_void_p()
        self._c_base_freq = ctypes.c_void_p()
        self._c_perf_pct = ctypes.c_void_p()
        self._c_util_pct = ctypes.c_void_p()
        self._c_time_pct = ctypes.c_void_p()
        self._pcore_counters: list[tuple[ctypes.c_void_p, ctypes.c_void_p]] = []
        self._ready = False
        self._primed = False
        self._init()

    def _init(self) -> None:
        try:
            pdh = ctypes.WinDLL("pdh.dll")
            pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
            pdh.PdhOpenQueryW.restype = wintypes.DWORD
            pdh.PdhAddEnglishCounterW.argtypes = [
                ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)
            ]
            pdh.PdhAddEnglishCounterW.restype = wintypes.DWORD
            pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
            pdh.PdhCollectQueryData.restype = wintypes.DWORD
            pdh.PdhGetFormattedCounterValue.argtypes = [
                ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(_PdhFmtCounterValue),
            ]
            pdh.PdhGetFormattedCounterValue.restype = wintypes.DWORD
            pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
            pdh.PdhCloseQuery.restype = wintypes.DWORD

            query = ctypes.c_void_p()
            if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
                return

            pdh.PdhAddEnglishCounterW(
                query, r"\Processor Information(_Total)\Processor Frequency", 0, ctypes.byref(self._c_base_freq)
            )
            pdh.PdhAddEnglishCounterW(
                query, r"\Processor Information(_Total)\% Processor Performance", 0, ctypes.byref(self._c_perf_pct)
            )
            pdh.PdhAddEnglishCounterW(
                query, r"\Processor Information(_Total)\% Processor Utility", 0, ctypes.byref(self._c_util_pct)
            )
            pdh.PdhAddEnglishCounterW(
                query, r"\Processor(_Total)\% Processor Time", 0, ctypes.byref(self._c_time_pct)
            )

            # 混合架构下额外挂载 P-Core 逻辑核频率计数器（同一次 PdhCollectQueryData 一并采样，开销极低）
            pcore_instances = _detect_pcore_pdh_instances()
            pcore_counters: list[tuple[ctypes.c_void_p, ctypes.c_void_p]] = []
            for inst in pcore_instances:
                c_bf = ctypes.c_void_p()
                c_pp = ctypes.c_void_p()
                s1 = pdh.PdhAddEnglishCounterW(
                    query, rf"\Processor Information({inst})\Processor Frequency", 0, ctypes.byref(c_bf)
                )
                s2 = pdh.PdhAddEnglishCounterW(
                    query, rf"\Processor Information({inst})\% Processor Performance", 0, ctypes.byref(c_pp)
                )
                if s1 == 0 and s2 == 0:
                    pcore_counters.append((c_bf, c_pp))
            self._pcore_counters = pcore_counters

            # 首次采样预热（PDH 差值类计数器需采样两次后才出有效值）
            pdh.PdhCollectQueryData(query)

            self._pdh = pdh
            self._query = query
            self._ready = True
            if self._pcore_counters:
                logger.info("PDH CPU 频率与占用计数器初始化成功（已识别 %d 个 P-Core 逻辑处理器）", len(self._pcore_counters))
            else:
                logger.info("PDH CPU 频率与占用计数器初始化成功")
        except Exception as exc:
            logger.warning("PDH 初始化失败: %s", exc)

    def _get_double(self, counter: ctypes.c_void_p) -> float | None:
        if not counter or not self._pdh:
            return None
        val = _PdhFmtCounterValue()
        ctype = wintypes.DWORD()
        status = self._pdh.PdhGetFormattedCounterValue(
            counter, PDH_FMT_DOUBLE, ctypes.byref(ctype), ctypes.byref(val)
        )
        if status == 0 and val.CStatus in (0, 1):
            return float(val.union.doubleValue)
        return None

    def read(self, pcore_only: bool = False) -> tuple[int | None, int | None]:
        """返回 `(cpu_freq_mhz, cpu_load_pct)`。

        当 `pcore_only=True` 且本机为混合大小核架构时，仅对 P-Core（性能核）逻辑处理器的实时动态频率求均值，
        避免被低频 E-Core（能效核）拉低；非混合架构或读取异常时自动回退至 `_Total`。
        """
        if not self._ready or not self._pdh:
            return None, None
        try:
            if not self._primed:
                time.sleep(0.12)
                self._primed = True
            if self._pdh.PdhCollectQueryData(self._query) != 0:
                return None, None

            base_mhz = self._get_double(self._c_base_freq)
            perf_pct = self._get_double(self._c_perf_pct)
            util_pct = self._get_double(self._c_util_pct)
            time_pct = self._get_double(self._c_time_pct)

            freq_mhz: int | None = None
            if pcore_only and self._pcore_counters:
                pcore_freqs: list[float] = []
                for c_bf, c_pp in self._pcore_counters:
                    bf = self._get_double(c_bf)
                    pp = self._get_double(c_pp)
                    if bf is not None and bf > 100:
                        if pp is not None and pp > 5:
                            pcore_freqs.append(bf * pp / 100.0)
                        else:
                            pcore_freqs.append(bf)
                if pcore_freqs:
                    freq_mhz = int(round(sum(pcore_freqs) / len(pcore_freqs)))

            if freq_mhz is None and base_mhz is not None and base_mhz > 100:
                if perf_pct is not None and perf_pct > 5:
                    freq_mhz = int(round(base_mhz * perf_pct / 100.0))
                else:
                    freq_mhz = int(round(base_mhz))

            load_pct: int | None = None
            # 优先使用 % Processor Time（更贴合散热器/官方软件显示，不易超 100%），不可用则回退 % Processor Utility
            raw_load = time_pct if time_pct is not None else util_pct
            if raw_load is not None:
                load_pct = max(0, min(100, int(round(raw_load))))

            return freq_mhz, load_pct
        except Exception as exc:
            logger.debug("PDH 读取异常: %s", exc)
            return None, None

    def close(self) -> None:
        if self._ready and self._pdh and self._query:
            try:
                self._pdh.PdhCloseQuery(self._query)
            except Exception:
                pass
        self._ready = False
        self._pdh = None


# =====================================================================
# 3. 轻量开源 LibreHardwareMonitorLib 采集助手子进程客户端
# =====================================================================
class LhmHelperClient:
    """管理 vendor/lhm/al125_sensor_helper.exe 后台子进程并缓存最新 JSON 读数。"""

    def __init__(self, helper_path: Path = DEFAULT_LHM_HELPER, interval_ms: int = 1000) -> None:
        self._path = helper_path
        self._interval_ms = max(300, int(interval_ms))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._latest: dict[str, Any] = {}
        self._latest_ts: float = 0.0
        self._last_error: str = ""
        self._restart_requested: bool = False

    @property
    def available(self) -> bool:
        return self._path.exists()

    def start(self) -> bool:
        if not self.available:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="al125-lhm-helper",
                daemon=True,
            )
            self._thread.start()
            return True

    def _run_loop(self) -> None:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        backoff = 2.0
        while not self._stop_event.is_set():
            if not self._path.exists():
                time.sleep(5.0)
                continue
            proc: subprocess.Popen[str] | None = None
            try:
                proc = subprocess.Popen(
                    [str(self._path), "--interval", str(self._interval_ms)],
                    cwd=str(self._path.parent),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    creationflags=creation_flags,
                )
                with self._lock:
                    self._proc = proc
                logger.info("已启动轻量 LHM 传感器助手 (PID=%d)", proc.pid)

                assert proc.stdout is not None
                for line in proc.stdout:
                    if self._stop_event.is_set():
                        break
                    line = line.strip()
                    if not line or not line.startswith("{"):
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    with self._lock:
                        if data.get("ok"):
                            self._latest = data
                            self._latest_ts = time.monotonic()
                            self._last_error = ""
                            backoff = 2.0
                        else:
                            self._last_error = str(data.get("error", "LHM 初始化失败"))
                            logger.warning("LHM 传感器助手报错: %s", self._last_error)
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
                logger.warning("LHM 传感器助手运行异常: %s", exc)
            finally:
                with self._lock:
                    self._proc = None
                if proc is not None:
                    try:
                        if proc.stdin:
                            proc.stdin.close()
                    except Exception:
                        pass
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass

            if not self._stop_event.is_set():
                with self._lock:
                    fast_restart = self._restart_requested
                    self._restart_requested = False
                if fast_restart:
                    backoff = 2.0
                    continue
                self._stop_event.wait(timeout=backoff)
                backoff = min(30.0, backoff * 2.0)

    def set_interval_ms(self, interval_ms: int) -> None:
        """动态更新 LHM 助手采样间隔；若正在运行则平滑重启子进程使新间隔生效。"""
        new_interval = max(300, int(interval_ms))
        proc_to_restart: subprocess.Popen[str] | None = None
        with self._lock:
            if new_interval == self._interval_ms:
                return
            self._interval_ms = new_interval
            if self._proc is not None and not self._stop_event.is_set():
                self._restart_requested = True
                proc_to_restart = self._proc
        if proc_to_restart is not None:
            try:
                if proc_to_restart.stdin:
                    proc_to_restart.stdin.close()
            except Exception:
                pass
            try:
                proc_to_restart.terminate()
            except Exception:
                pass

    def get_reading(self, max_age_sec: float = 5.0) -> dict[str, Any] | None:
        with self._lock:
            if not self._latest or (time.monotonic() - self._latest_ts) > max_age_sec:
                return None
            return dict(self._latest)

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass


# =====================================================================
# 4. 免费兼容的共享内存读取器（AIDA64 / HWiNFO64 / Core Temp，免管理员）
# =====================================================================
def _read_shared_memory_bytes(name: str, max_bytes: int) -> bytes | None:
    """安全只读打开已存在的 Windows 命名共享内存（不存在则返回 None，不创建新段）。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenFileMappingW.restype = wintypes.HANDLE
    kernel32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    kernel32.UnmapViewOfFile.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    FILE_MAP_READ = 0x0004
    handle = kernel32.OpenFileMappingW(FILE_MAP_READ, False, name)
    if not handle:
        return None
    try:
        ptr = kernel32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, max_bytes)
        if not ptr:
            return None
        try:
            return ctypes.string_at(ptr, max_bytes)
        finally:
            kernel32.UnmapViewOfFile(ptr)
    finally:
        kernel32.CloseHandle(handle)


def read_aida64_cpu_temp() -> int | None:
    """读取 AIDA64 共享内存中的 CPU 封装/核心温度（无需管理员）。"""
    raw = _read_shared_memory_bytes("AIDA64_SensorValues", 65536)
    if not raw:
        return None
    text = raw.split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
    if "<temp>" not in text:
        return None
    # 按优先级查找 TCPUPKG -> TCPU -> TCC-1-1
    for sensor_id in ("TCPUPKG", "TCPU", "TCC-1-1", "TCC-1-2"):
        m = re.search(
            rf"<temp>\s*<id>{re.escape(sensor_id)}</id>.*?<value>([0-9.]+)</value>\s*</temp>",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if m:
            val = float(m.group(1))
            if 0 < val < 130:
                return int(round(val))
    return None


def read_hwinfo_cpu_temp() -> int | None:
    """读取 HWiNFO64 共享内存中的 CPU Package / Core 温度（无需管理员）。"""
    header = _read_shared_memory_bytes(r"Global\HWiNFO_SENS_SM2", 64)
    if not header or len(header) < 44:
        return None
    sig, _ver, _rev, _poll, _off_s, _sz_s, _num_s, off_r, sz_r, num_r = struct.unpack_from("<IIIqIIIIII", header, 0)
    if sig != 0x53695748 or num_r == 0 or sz_r < 280 or num_r > 4096:
        return None
    total_size = off_r + sz_r * num_r
    if total_size > 4 * 1024 * 1024:
        return None
    buf = _read_shared_memory_bytes(r"Global\HWiNFO_SENS_SM2", total_size)
    if not buf or len(buf) < total_size:
        return None

    fallback: float | None = None
    for idx in range(num_r):
        base = off_r + idx * sz_r
        r_type = struct.unpack_from("<I", buf, base)[0]
        if r_type != 1:  # 1 = SENSOR_TYPE_TEMP
            continue
        label = buf[base + 12 : base + 140].split(b"\x00", 1)[0].decode("mbcs", errors="ignore")
        value = struct.unpack_from("<d", buf, base + 284)[0]
        if not (0 < value < 130):
            continue
        low = label.lower()
        if "cpu package" in low or "tctl/tdie" in low:
            return int(round(value))
        if fallback is None and ("core max" in low or "cpu (" in low or "core #0" in low):
            fallback = value
    return int(round(fallback)) if fallback is not None else None


def read_coretemp_cpu_temp() -> int | None:
    """读取 Core Temp 共享内存温度（无需管理员）。"""
    raw = _read_shared_memory_bytes("CoreTempMappingObject", 2048)
    if not raw or len(raw) < 1548:
        return None
    # Core Temp struct: uiLoad[256] (1024B) + uiTjMax[128] (512B) + uiCoreCnt (4B) + uiCPUCnt (4B) + fTemp[256]
    core_cnt = struct.unpack_from("<I", raw, 1536)[0]
    if core_cnt == 0 or core_cnt > 128:
        return None
    temps = struct.unpack_from(f"<{min(core_cnt, 32)}f", raw, 1544)
    valid = [t for t in temps if 0 < t < 130]
    if not valid:
        return None
    return int(round(sum(valid) / len(valid)))


# =====================================================================
# 5. 统一传感器管理器
# =====================================================================
class SystemSensors:
    """聚合所有传感器后端，提供线程安全、极低开销的实时读数接口。"""

    def __init__(
        self,
        poll_interval_ms: int = 1000,
        enable_lhm_helper: bool = True,
        cpu_temp_mode: str = "core_average",
        cpu_freq_source: str = "pdh_pcore",
    ) -> None:
        self._nvml = NvmlReader()
        self._pdh = PdhCpuReader()
        self._lhm = LhmHelperClient(interval_ms=poll_interval_ms)
        self._cpu_temp_mode = cpu_temp_mode if cpu_temp_mode in ("core_average", "package", "core_max") else "core_average"
        self._cpu_freq_source = cpu_freq_source if cpu_freq_source in CPU_FREQ_SOURCES else "pdh_pcore"
        if enable_lhm_helper and self._lhm.available:
            self._lhm.start()

    @property
    def lhm_helper_available(self) -> bool:
        return self._lhm.available

    @property
    def cpu_temp_mode(self) -> str:
        return self._cpu_temp_mode

    @property
    def cpu_freq_source(self) -> str:
        return self._cpu_freq_source

    def set_cpu_temp_mode(self, mode: str) -> None:
        if mode in ("core_average", "package", "core_max"):
            self._cpu_temp_mode = mode

    def set_cpu_freq_source(self, source: str) -> None:
        if source in CPU_FREQ_SOURCES:
            self._cpu_freq_source = source

    def set_poll_interval_ms(self, interval_ms: int) -> None:
        """动态调整后台 LHM 助手的采样间隔。"""
        self._lhm.set_interval_ms(interval_ms)

    def set_lhm_enabled(self, enabled: bool) -> None:
        """动态启用或停用内嵌 LHM 传感器助手。"""
        if enabled:
            if self._lhm.available:
                self._lhm.start()
        else:
            self._lhm.stop()

    def _pick_lhm_cpu_temp(self, lhm_data: dict[str, Any]) -> tuple[int | None, str]:
        """按用户偏好点位从 LHM 快照中挑选 CPU 温度并自动回退。"""
        mode_order = {
            "core_average": (
                ("cpu_temp_core_avg", "lhm:core_avg"),
                ("cpu_temp_package", "lhm:package"),
                ("cpu_temp", "lhm"),
            ),
            "package": (
                ("cpu_temp_package", "lhm:package"),
                ("cpu_temp_core_max", "lhm:core_max"),
                ("cpu_temp", "lhm"),
            ),
            "core_max": (
                ("cpu_temp_core_max", "lhm:core_max"),
                ("cpu_temp_package", "lhm:package"),
                ("cpu_temp", "lhm"),
            ),
        }
        for key, label in mode_order.get(self._cpu_temp_mode, mode_order["core_average"]):
            raw = lhm_data.get(key)
            if isinstance(raw, (int, float)) and 0 < raw < 130:
                return int(round(raw)), label
        return None, "none"

    def read(self) -> SensorSnapshot:
        """采集当前 CPU/GPU 实时指标快照。"""
        cpu_freq, cpu_load = self._pdh.read(pcore_only=(self._cpu_freq_source == "pdh_pcore"))
        gpu_temp, gpu_load = self._nvml.read()
        gpu_src = "nvml" if (gpu_temp is not None or gpu_load is not None) else "none"

        cpu_temp: int | None = None
        cpu_temp_src = "none"

        # 1. 优先读取内嵌开源 LibreHardwareMonitorLib 采集助手
        lhm_data = self._lhm.get_reading()
        if lhm_data is not None:
            cpu_temp, cpu_temp_src = self._pick_lhm_cpu_temp(lhm_data)
            # 默认保留 PDH 实时动态频率（避免 Intel 多核取 Max 长期钉死在最高睿频），仅在 PDH 无值或显式选 lhm_max 时采用 LHM 频率
            raw_clk = lhm_data.get("cpu_freq_mhz")
            if isinstance(raw_clk, (int, float)) and raw_clk > 200:
                if self._cpu_freq_source == "lhm_max" or cpu_freq is None:
                    cpu_freq = int(round(raw_clk))
            if cpu_load is None:
                raw_ld = lhm_data.get("cpu_load")
                if isinstance(raw_ld, (int, float)):
                    cpu_load = max(0, min(100, int(round(raw_ld))))
            if gpu_temp is None and isinstance(lhm_data.get("gpu_temp"), (int, float)):
                gpu_temp = int(round(lhm_data["gpu_temp"]))
                gpu_src = "lhm"
            if gpu_load is None and isinstance(lhm_data.get("gpu_load"), (int, float)):
                gpu_load = max(0, min(100, int(round(lhm_data["gpu_load"]))))
                gpu_src = "lhm"

        # 2. 若 LHM 未就绪，自动尝试免管理员共享内存（AIDA64 / HWiNFO / Core Temp）
        if cpu_temp is None:
            t = read_aida64_cpu_temp()
            if t is not None:
                cpu_temp = t
                cpu_temp_src = "aida64"
        if cpu_temp is None:
            t = read_hwinfo_cpu_temp()
            if t is not None:
                cpu_temp = t
                cpu_temp_src = "hwinfo"
        if cpu_temp is None:
            t = read_coretemp_cpu_temp()
            if t is not None:
                cpu_temp = t
                cpu_temp_src = "coretemp"

        return SensorSnapshot(
            cpu_freq_mhz=cpu_freq,
            cpu_load_pct=cpu_load,
            cpu_temp_c=cpu_temp,
            gpu_temp_c=gpu_temp,
            gpu_load_pct=gpu_load,
            cpu_temp_source=cpu_temp_src,
            gpu_source=gpu_src,
            timestamp=time.time(),
        )

    def close(self) -> None:
        self._lhm.stop()
        self._pdh.close()
        self._nvml.close()
