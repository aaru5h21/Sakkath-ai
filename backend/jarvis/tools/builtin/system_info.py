"""``get_system_information`` — read-only machine summary (psutil).

Degrades honestly: if psutil is missing, only ``platform`` stdlib facts are
reported and ``psutil_available`` is false — nothing is invented.
"""

from __future__ import annotations

import platform
import shutil
import sys
import time
from typing import Any

from jarvis.tools.registry import ToolRegistry
from jarvis.tools.types import PermissionLevel, ToolContext, ToolResult, ToolSpec


async def _get_system_information(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    detail = str(args.get("detail", "standard"))
    data: dict[str, Any] = {
        "hostname": platform.node(),
        "system": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "processor": platform.processor() or platform.machine(),
        "python": sys.version.split()[0],
        "psutil_available": False,
    }

    try:
        import psutil
    except ImportError:
        data["detail"] = "psutil not installed; limited information"
        return ToolResult.success(data)

    data["psutil_available"] = True
    data["boot_time"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(psutil.boot_time()))
    vm = psutil.virtual_memory()
    data["cpu_percent"] = psutil.cpu_percent(interval=0.1)
    data["cpu_count"] = psutil.cpu_count(logical=True)
    data["memory"] = {"total_gb": round(vm.total / 1e9, 2),
                      "available_gb": round(vm.available / 1e9, 2),
                      "percent": vm.percent}
    disk = shutil.disk_usage("/")
    data["disk"] = {"total_gb": round(disk.total / 1e9, 2),
                    "free_gb": round(disk.free / 1e9, 2),
                    "percent": round(100 * (disk.used / disk.total), 1)}
    try:
        battery = psutil.sensors_battery()
        if battery is not None:
            data["battery"] = {"percent": battery.percent, "plugged": battery.power_plugged}
    except (AttributeError, NotImplementedError):  # platforms without batteries
        pass
    data["processes"] = len(psutil.pids())

    if detail == "full":
        top = sorted(psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]),
                     key=lambda p: (p.info.get("cpu_percent") or 0.0), reverse=True)[:8]
        data["top_processes"] = [
            {"pid": p.info["pid"], "name": p.info["name"],
             "cpu": p.info.get("cpu_percent"), "mem": p.info.get("memory_percent")}
            for p in top if p.info.get("name")
        ]

    return ToolResult.success(data)


SPEC = ToolSpec(
    name="get_system_information",
    description="Report CPU, memory, disk, battery and OS information for this machine.",
    parameters={
        "type": "object",
        "properties": {
            "detail": {"type": "string", "enum": ["standard", "full"],
                       "description": "'full' adds top processes by CPU."},
        },
        "required": [],
        "additionalProperties": False,
    },
    handler=_get_system_information,
    permission=PermissionLevel.READ,
    risk=10,
    requires_confirmation=False,
    timeout_s=15.0,
    tags=["system", "read"],
)


def register(registry: ToolRegistry) -> None:
    registry.register(SPEC)
