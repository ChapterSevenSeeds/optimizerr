from __future__ import annotations

import sys

import psutil
import pynvml

from optimizerr.protocol import DeviceStats, WorkerStats

# What Linux calls the temperature sensors of Intel, AMD and ARM CPUs.
CPU_SENSORS = ("coretemp", "k10temp", "cpu_thermal")


def read_stats() -> WorkerStats:
    """Measure the load of this machine, which takes a second."""
    memory = psutil.virtual_memory()
    cpu = DeviceStats(
        percent=psutil.cpu_percent(interval=1),
        temperature=_cpu_temperature(),
        memory_used_bytes=memory.used,
        memory_total_bytes=memory.total,
    )
    return WorkerStats(cpu=cpu, gpu=_nvidia_stats())


def _cpu_temperature() -> float | None:
    if sys.platform != "linux":
        return None  # Windows and macOS only tell it to drivers and administrators.
    sensors = psutil.sensors_temperatures()
    for name in CPU_SENSORS:
        if name in sensors:
            return sensors[name][0].current  # The first one is for the whole CPU.
    return None


def _nvidia_stats() -> DeviceStats | None:
    """The first NVIDIA GPU, or None without one."""
    try:
        pynvml.nvmlInit()  # Does nothing when it is already initialized.
        gpu = pynvml.nvmlDeviceGetHandleByIndex(0)
        memory = pynvml.nvmlDeviceGetMemoryInfo(gpu)
        return DeviceStats(
            percent=float(pynvml.nvmlDeviceGetUtilizationRates(gpu).gpu),
            temperature=pynvml.nvmlDeviceGetTemperature(gpu, pynvml.NVML_TEMPERATURE_GPU),
            memory_used_bytes=int(memory.used),
            memory_total_bytes=int(memory.total),
        )
    except pynvml.NVMLError:
        return None
