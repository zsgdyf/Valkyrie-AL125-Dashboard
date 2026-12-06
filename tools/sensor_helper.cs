// 瓦尔基里 AL125 轻量级开源 CPU/GPU 传感器采集助手
// 基于 LibreHardwareMonitorLib (MPL 2.0) + PawnIO，无需常驻任何第三方 GUI 软件。
// 编译命令（使用 Windows 自带 .NET Framework 4.x csc.exe）：
//   csc /nologo /target:exe /optimize+ /reference:LibreHardwareMonitorLib.dll /out:al125_sensor_helper.exe sensor_helper.cs

using System;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using LibreHardwareMonitor.Hardware;

internal static class Program
{
    private static volatile bool _stop = false;

    private static int Main(string[] args)
    {
        Console.OutputEncoding = Encoding.UTF8;
        int intervalMs = 1000;
        bool enableGpu = false;
        bool runOnce = false;

        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "--interval" && i + 1 < args.Length)
            {
                int parsed;
                if (int.TryParse(args[i + 1], out parsed))
                {
                    intervalMs = Math.Max(250, Math.Min(10000, parsed));
                }
                i++;
            }
            else if (args[i] == "--gpu")
            {
                enableGpu = true;
            }
            else if (args[i] == "--once")
            {
                runOnce = true;
            }
        }

        // 后台线程监听标准输入关闭：父进程退出或断开管道时立即优雅退出，防止僵尸进程残留
        if (!runOnce && Console.IsInputRedirected)
        {
            Thread stdinWatcher = new Thread(() =>
            {
                try
                {
                    while (Console.In.ReadLine() != null)
                    {
                        // 忽略任意心跳输入
                    }
                }
                catch
                {
                }
                _stop = true;
            });
            stdinWatcher.IsBackground = true;
            stdinWatcher.Start();
        }

        Computer computer = new Computer
        {
            IsCpuEnabled = true,
            IsGpuEnabled = enableGpu,
            IsMemoryEnabled = false,
            IsMotherboardEnabled = false,
            IsControllerEnabled = false,
            IsNetworkEnabled = false,
            IsStorageEnabled = false,
            IsBatteryEnabled = false,
            IsPsuEnabled = false
        };

        try
        {
            computer.Open();
        }
        catch (Exception ex)
        {
            string msg = EscapeJson(ex.Message);
            Console.WriteLine("{\"ok\":false,\"error\":\"" + msg + "\"}");
            Console.Out.Flush();
            return 2;
        }

        try
        {
            while (!_stop)
            {
                double? cpuTemp = null;
                double? cpuTempPackage = null;
                double? cpuTempCoreAvg = null;
                double? cpuTempCoreMax = null;
                double? cpuTempFallback = null;
                double coreTempSum = 0.0;
                int coreTempCount = 0;
                double? cpuMaxClock = null;
                double? cpuLoad = null;
                double? gpuTemp = null;
                double? gpuLoad = null;
                string cpuTempName = "";

                foreach (IHardware hw in computer.Hardware)
                {
                    if (hw.HardwareType == HardwareType.Cpu)
                    {
                        hw.Update();
                        foreach (ISensor s in hw.Sensors)
                        {
                            if (!s.Value.HasValue) continue;
                            double val = s.Value.Value;

                            if (s.SensorType == SensorType.Temperature && val > 0 && val < 130)
                            {
                                string name = s.Name ?? "";
                                if (name.IndexOf("Distance", StringComparison.OrdinalIgnoreCase) >= 0)
                                {
                                    continue;
                                }

                                if (name.Equals("CPU Package", StringComparison.OrdinalIgnoreCase) ||
                                    name.IndexOf("Package", StringComparison.OrdinalIgnoreCase) >= 0)
                                {
                                    cpuTempPackage = val;
                                    cpuTempName = name;
                                }
                                else if (name.IndexOf("Core Average", StringComparison.OrdinalIgnoreCase) >= 0)
                                {
                                    cpuTempCoreAvg = val;
                                }
                                else if (name.IndexOf("Core Max", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                         name.IndexOf("Tctl", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                         name.IndexOf("Tdie", StringComparison.OrdinalIgnoreCase) >= 0)
                                {
                                    cpuTempCoreMax = val;
                                }
                                else if (name.IndexOf("Core #", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                         name.IndexOf("P-Core", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                         name.IndexOf("E-Core", StringComparison.OrdinalIgnoreCase) >= 0)
                                {
                                    coreTempSum += val;
                                    coreTempCount++;
                                }

                                if (!cpuTempFallback.HasValue)
                                {
                                    cpuTempFallback = val;
                                    if (string.IsNullOrEmpty(cpuTempName)) cpuTempName = name;
                                }
                            }
                            else if (s.SensorType == SensorType.Clock && val > 100 && val < 10000)
                            {
                                string name = s.Name ?? "";
                                // 忽略总线基频 Bus Speed (~100 MHz)，取实时最高核心睿频
                                if (name.IndexOf("Bus", StringComparison.OrdinalIgnoreCase) < 0 &&
                                    name.IndexOf("Core", StringComparison.OrdinalIgnoreCase) >= 0)
                                {
                                    if (!cpuMaxClock.HasValue || val > cpuMaxClock.Value)
                                    {
                                        cpuMaxClock = val;
                                    }
                                }
                            }
                            else if (s.SensorType == SensorType.Load)
                            {
                                string name = s.Name ?? "";
                                if (name.Equals("CPU Total", StringComparison.OrdinalIgnoreCase))
                                {
                                    cpuLoad = val;
                                }
                            }
                        }
                    }
                    else if (enableGpu &&
                             (hw.HardwareType == HardwareType.GpuNvidia ||
                              hw.HardwareType == HardwareType.GpuAmd ||
                              hw.HardwareType == HardwareType.GpuIntel))
                    {
                        hw.Update();
                        foreach (ISensor s in hw.Sensors)
                        {
                            if (!s.Value.HasValue) continue;
                            double val = s.Value.Value;
                            string name = s.Name ?? "";
                            if (s.SensorType == SensorType.Temperature &&
                                name.IndexOf("Core", StringComparison.OrdinalIgnoreCase) >= 0 &&
                                val > 0 && val < 130)
                            {
                                gpuTemp = val;
                            }
                            else if (s.SensorType == SensorType.Load &&
                                     name.IndexOf("Core", StringComparison.OrdinalIgnoreCase) >= 0)
                            {
                                gpuLoad = val;
                            }
                        }
                    }
                }

                // 若驱动未单独提供 Core Average，则用全部物理核心温度实时求均值
                if (!cpuTempCoreAvg.HasValue && coreTempCount > 0)
                {
                    cpuTempCoreAvg = coreTempSum / coreTempCount;
                }

                cpuTemp = cpuTempPackage ?? cpuTempCoreAvg ?? cpuTempCoreMax ?? cpuTempFallback;

                StringBuilder sb = new StringBuilder(256);
                sb.Append("{\"ok\":true");
                AppendNullable(sb, "cpu_temp", cpuTemp);
                AppendNullable(sb, "cpu_temp_package", cpuTempPackage);
                AppendNullable(sb, "cpu_temp_core_avg", cpuTempCoreAvg);
                AppendNullable(sb, "cpu_temp_core_max", cpuTempCoreMax);
                AppendNullable(sb, "cpu_freq_mhz", cpuMaxClock);
                AppendNullable(sb, "cpu_load", cpuLoad);
                AppendNullable(sb, "gpu_temp", gpuTemp);
                AppendNullable(sb, "gpu_load", gpuLoad);
                sb.Append(",\"cpu_temp_sensor\":\"").Append(EscapeJson(cpuTempName)).Append("\"}");

                Console.WriteLine(sb.ToString());
                Console.Out.Flush();

                if (runOnce) break;

                int slept = 0;
                while (!_stop && slept < intervalMs)
                {
                    int step = Math.Min(100, intervalMs - slept);
                    Thread.Sleep(step);
                    slept += step;
                }
            }
        }
        finally
        {
            try { computer.Close(); } catch { }
        }

        return 0;
    }

    private static void AppendNullable(StringBuilder sb, string key, double? val)
    {
        sb.Append(",\"").Append(key).Append("\":");
        if (val.HasValue && !double.IsNaN(val.Value) && !double.IsInfinity(val.Value))
        {
            sb.Append(val.Value.ToString("0.0", CultureInfo.InvariantCulture));
        }
        else
        {
            sb.Append("null");
        }
    }

    private static string EscapeJson(string s)
    {
        if (string.IsNullOrEmpty(s)) return "";
        return s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", " ").Replace("\n", " ");
    }
}
