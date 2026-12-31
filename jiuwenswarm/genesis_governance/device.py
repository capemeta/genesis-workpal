"""Login device snapshot collector (whitelist projection only).

Only runs after a verified real new login under an approved managed release
profile. Collectors are chosen from the approved field list first; unapproved
fields are never read. Slow sources are bounded and failures become explicit
``missing`` reasons instead of fabricated defaults.
"""

from __future__ import annotations

import datetime as _dt
import ipaddress
import locale as _locale
import logging
import os
import platform
import socket
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jiuwenswarm.genesis_governance.config import (
    LoginProfileConfig,
    NESTED_FIELD_MODELS,
    missing_path_allowed,
)

logger = logging.getLogger(__name__)

_MAX_STR = 128
_MAX_HOSTNAME = 253
_MAX_INTERFACES = 8
_MAX_ADDRESSES = 4
_MAX_GPUS = 4
_MAX_DISPLAYS = 8
_MAX_MISSING = 96
_INT64_MAX = (1 << 63) - 1

_STR_FIELDS = frozenset(
    {
        "display_version",
        "native_version",
        "edition",
        "package_type",
        "install_scope",
        "electron_version",
        "python_version",
        "os_username",
        "os_domain",
        "manufacturer",
        "model",
        "chassis",
        "virtualization",
        "os_name",
        "os_version",
        "os_build",
        "kernel",
        "distribution",
        "os_arch",
        "process_arch",
        "locale",
        "timezone",
        "cpu_vendor",
        "cpu_model",
        "cpu_arch",
        "asset_tag",
        "serial_number",
        "bios_version",
    }
)

_MISSING_FIELD_ORDER: tuple[str, ...] = (
    "platform",
    "target_key",
    "build_no",
    "display_version",
    "native_version",
    "edition",
    "package_type",
    "install_scope",
    "electron_version",
    "python_version",
    "hostname",
    "os_username",
    "os_domain",
    "manufacturer",
    "model",
    "chassis",
    "virtualization",
    "local_ip",
    "interfaces",
    "os_name",
    "os_version",
    "os_build",
    "kernel",
    "distribution",
    "os_arch",
    "process_arch",
    "locale",
    "timezone",
    "cpu_vendor",
    "cpu_model",
    "cpu_arch",
    "sockets",
    "physical_cores",
    "logical_cores",
    "max_mhz",
    "memory_total_bytes",
    "memory_available_bytes",
    "swap_total_bytes",
    "system_disk_total_bytes",
    "system_disk_free_bytes",
    "data_disk_total_bytes",
    "data_disk_free_bytes",
    "same_volume",
    "gpus",
    "displays",
    "asset_tag",
    "serial_number",
    "bios_version",
)


class DeviceCollectionError(RuntimeError):
    """Raised when required installation identity cannot be established."""


@dataclass
class DeviceCollection:
    snapshot: dict[str, Any]
    missing: list[dict[str, str]] = field(default_factory=list)
    sampled_at: _dt.datetime = field(default_factory=lambda: _dt.datetime.now(_dt.timezone.utc))
    duration_ms: int = 0


def snapshot_field_present(snapshot: dict[str, Any], field: str) -> bool:
    """Return True if a top-level or nested ``parent[].sub`` field has a present value."""
    if "[]." in field:
        parent, _, sub = field.partition("[].")
        items = snapshot.get(parent)
        if not isinstance(items, list):
            return False
        for item in items:
            if not isinstance(item, dict):
                continue
            raw = item.get(sub)
            if raw is None:
                continue
            if isinstance(raw, str) and not raw.strip():
                continue
            if isinstance(raw, list) and not raw:
                continue
            return True
        return False
    if field not in snapshot:
        return False
    raw = snapshot.get(field)
    if raw is None:
        return False
    if isinstance(raw, str):
        return bool(raw.strip())
    return True


def _now_utc() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _sanitize_text(value: Any, *, max_length: int = _MAX_STR) -> tuple[str | None, bool]:
    if value is None:
        return None, False
    if not isinstance(value, str):
        value = str(value)
    cleaned = "".join(ch if ord(ch) >= 32 and ord(ch) != 127 else " " for ch in value).strip()
    if not cleaned:
        return None, False
    if len(cleaned) > max_length:
        return cleaned[:max_length], True
    return cleaned, False


def _byte_string(value: int | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if parsed < 0 or parsed > _INT64_MAX:
        return None
    return str(parsed)


def _platform_key() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


class _Collector:
    def __init__(self, profile: LoginProfileConfig) -> None:
        self.profile = profile
        self.allowed = set(profile.allowed_fields)
        self.snapshot: dict[str, Any] = {}
        self.missing: list[dict[str, str]] = []
        self._missing_seen: set[str] = set()
        self._truncated_fields: set[str] = set()

    def wants(self, name: str) -> bool:
        return name in self.allowed

    def wants_any(self, *names: str) -> bool:
        return any(name in self.allowed for name in names)

    def mark_missing(self, field: str, reason: str) -> None:
        if field in self._missing_seen or len(self.missing) >= _MAX_MISSING:
            return
        if not missing_path_allowed(field, self.profile):
            return
        self._missing_seen.add(field)
        self.missing.append({"field": field, "reason": reason})

    def put_text(self, field: str, value: Any, *, max_length: int = _MAX_STR) -> None:
        if not self.wants(field):
            return
        cleaned, truncated = _sanitize_text(value, max_length=max_length)
        if cleaned is None:
            self.mark_missing(field, "unavailable")
            return
        self.snapshot[field] = cleaned
        if truncated:
            self._truncated_fields.add(field)
            self.mark_missing(field, "truncated")

    def put_value(self, field: str, value: Any, *, missing_reason: str = "unavailable") -> None:
        if not self.wants(field):
            return
        if value is None:
            self.mark_missing(field, missing_reason)
            return
        self.snapshot[field] = value

    def put_bytes(self, field: str, value: Any, *, missing_reason: str = "unavailable") -> None:
        if not self.wants(field):
            return
        parsed = _byte_string(value)
        if parsed is None:
            self.mark_missing(field, missing_reason)
            return
        self.snapshot[field] = parsed


def _read_installed_identity(
    identity: Any | None,
) -> dict[str, Any]:
    if identity is None:
        from jiuwenswarm.genesis_updates.identity import load_installed_identity

        identity = load_installed_identity()
    status = getattr(identity, "status", "missing")
    if status != "verified":
        raise DeviceCollectionError("INSTALL_IDENTITY_UNVERIFIED")
    target_key = str(getattr(identity, "target_key", "") or "").strip()
    build_no = getattr(identity, "build_no", 0)
    if not target_key or not isinstance(build_no, int) or isinstance(build_no, bool) or build_no < 1:
        raise DeviceCollectionError("INSTALL_IDENTITY_INVALID")
    return {
        "platform": _platform_key(),
        "target_key": target_key,
        "build_no": int(build_no),
        "display_version": getattr(identity, "display_version", None),
        "native_version": getattr(identity, "native_version", None),
        "edition": getattr(identity, "edition", None),
        "package_type": getattr(identity, "package_type", None),
        "install_scope": getattr(identity, "install_scope", None),
    }


def _collect_release(c: _Collector, identity_data: dict[str, Any]) -> None:
    c.snapshot["platform"] = identity_data["platform"]
    c.snapshot["target_key"] = identity_data["target_key"]
    c.snapshot["build_no"] = identity_data["build_no"]
    for name in (
        "display_version",
        "native_version",
        "edition",
        "package_type",
        "install_scope",
    ):
        if c.wants(name):
            value = identity_data.get(name)
            if value is None:
                c.mark_missing(name, "unsupported")
            else:
                c.put_text(name, value)
    if c.wants("python_version"):
        c.put_text("python_version", platform.python_version())
    if c.wants("electron_version"):
        env_value = os.environ.get("WORKPAL_ELECTRON_VERSION", "").strip()
        if env_value:
            c.put_text("electron_version", env_value)
        else:
            c.mark_missing("electron_version", "unsupported")


def _collect_system(c: _Collector) -> None:
    if c.wants("hostname"):
        try:
            c.put_text("hostname", socket.gethostname(), max_length=_MAX_HOSTNAME)
        except OSError:
            c.mark_missing("hostname", "unavailable")
    if c.wants("os_username"):
        try:
            import getpass

            c.put_text("os_username", getpass.getuser())
        except Exception:  # noqa: BLE001
            c.mark_missing("os_username", "denied")
    if c.wants("os_domain"):
        domain = os.environ.get("USERDOMAIN", "").strip() if os.name == "nt" else ""
        if not domain:
            try:
                hostname = socket.gethostname()
                fqdn = socket.getfqdn()
                domain = fqdn[: -len(hostname) - 1] if fqdn != hostname and fqdn.endswith("." + hostname) else ""
            except OSError:
                domain = ""
        c.put_text("os_domain", domain or None)
    system_name = platform.system()
    forced_os = os.environ.get("WORKPAL_OS_NAME", "").strip()
    if c.wants("os_name"):
        mapping = {"Windows": "Windows", "Linux": "Linux", "Darwin": "macOS"}
        c.put_text("os_name", forced_os or mapping.get(system_name, system_name or None))
    if c.wants("os_version"):
        value = platform.version() or platform.release()
        if system_name == "Linux":
            try:
                release = platform.release()
                value = f"{release}" if not value else release
            except OSError:
                pass
        c.put_text("os_version", value or None)
    if c.wants("os_build"):
        c.put_text("os_build", _os_build(system_name) or None)
    if c.wants("kernel"):
        c.put_text("kernel", platform.release() or None)
    if c.wants("distribution"):
        c.put_text("distribution", _distribution(system_name) or None)
    if c.wants("os_arch"):
        c.put_text("os_arch", platform.machine() or None)
    if c.wants("process_arch"):
        bits = struct.calcsize("P") * 8
        machine = platform.machine() or "unknown"
        c.put_text("process_arch", f"{bits}bit:{machine}")
    if c.wants("locale"):
        try:
            lang, encoding = _locale.getlocale()
            locale_text = ".".join(part for part in (lang or "", encoding or "") if part) or os.environ.get("LANG", "")
        except Exception:  # noqa: BLE001
            locale_text = os.environ.get("LANG", "")
        c.put_text("locale", locale_text or None)
    if c.wants("timezone"):
        c.put_text("timezone", _timezone_name() or None)


def _os_build(system_name: str) -> str:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
                current_build, _ = winreg.QueryValueEx(key, "CurrentBuildNumber")
                return str(current_build)
        except Exception:  # noqa: BLE001
            return ""
    return platform.release()


def _distribution(system_name: str) -> str:
    if system_name == "Linux":
        try:
            for line in Path("/etc/os-release").read_text(encoding="utf-8", errors="ignore").splitlines()[:40]:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
        except OSError:
            return ""
    if system_name == "Darwin":
        release = platform.mac_ver()[0]
        return f"macOS {release}".strip()
    if system_name == "Windows":
        try:
            return f"Windows {platform.release()}".strip()
        except OSError:
            return "Windows"
    return platform.system()


def _timezone_name() -> str:
    try:
        tz_env = os.environ.get("TZ", "").strip()
        if tz_env:
            return tz_env
        if os.name != "nt":
            tzfile = Path("/etc/timezone")
            if tzfile.is_file():
                value = tzfile.read_text(encoding="utf-8", errors="ignore").strip()
                if value:
                    return value
            link = Path("/etc/localtime")
            if link.is_symlink():
                target = os.readlink(link)
                marker = "/zoneinfo/"
                if marker in target:
                    return target.split(marker, 1)[1]
    except OSError:
        pass
    try:
        return _dt.datetime.now().astimezone().tzname() or ""
    except Exception:  # noqa: BLE001
        return ""


def _collect_cpu_memory_storage(c: _Collector) -> None:
    want_cpu = c.wants_any(
        "cpu_vendor",
        "cpu_model",
        "cpu_arch",
        "sockets",
        "physical_cores",
        "logical_cores",
        "max_mhz",
    )
    want_mem = c.wants_any("memory_total_bytes", "memory_available_bytes", "swap_total_bytes")
    want_disk = c.wants_any(
        "system_disk_total_bytes",
        "system_disk_free_bytes",
        "data_disk_total_bytes",
        "data_disk_free_bytes",
        "same_volume",
    )
    if not (want_cpu or want_mem or want_disk):
        return
    try:
        import psutil  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        psutil = None  # type: ignore[assignment]

    if want_cpu:
        if c.wants("cpu_model"):
            c.put_text("cpu_model", _cpu_model() or None)
        if c.wants("cpu_vendor"):
            c.put_text("cpu_vendor", _cpu_vendor() or None)
        if c.wants("cpu_arch"):
            c.put_text("cpu_arch", platform.machine() or None)
        if psutil is None:
            for name in ("sockets", "physical_cores", "logical_cores", "max_mhz"):
                if c.wants(name):
                    c.mark_missing(name, "unsupported")
        else:
            try:
                logical = psutil.cpu_count(logical=True)
                physical = psutil.cpu_count(logical=False)
            except Exception:  # noqa: BLE001
                logical = physical = None
            if c.wants("logical_cores"):
                c.put_value("logical_cores", int(logical) if logical and logical > 0 else None)
            if c.wants("physical_cores"):
                c.put_value("physical_cores", int(physical) if physical and physical > 0 else None)
            if c.wants("sockets"):
                sockets = _cpu_sockets(physical)
                c.put_value("sockets", sockets)
            if c.wants("max_mhz"):
                try:
                    freq = psutil.cpu_freq(percpu=False)
                except Exception:  # noqa: BLE001
                    freq = None
                max_mhz = int(round(freq.max)) if freq is not None and freq.max and freq.max > 0 else None
                c.put_value("max_mhz", max_mhz)

    if want_mem:
        if psutil is None:
            for name in ("memory_total_bytes", "memory_available_bytes", "swap_total_bytes"):
                if c.wants(name):
                    c.mark_missing(name, "unsupported")
        else:
            try:
                mem = psutil.virtual_memory()
                c.put_bytes("memory_total_bytes", mem.total)
                c.put_bytes("memory_available_bytes", mem.available)
            except Exception:  # noqa: BLE001
                c.mark_missing("memory_total_bytes", "unavailable")
                c.mark_missing("memory_available_bytes", "unavailable")
            if c.wants("swap_total_bytes"):
                swap_total = _windows_swap_total_bytes() if os.name == "nt" else None
                if swap_total is not None:
                    c.put_bytes("swap_total_bytes", swap_total)
                else:
                    try:
                        swap = psutil.swap_memory()
                        c.put_bytes("swap_total_bytes", swap.total)
                    except Exception:  # noqa: BLE001
                        c.mark_missing("swap_total_bytes", "unavailable")

    if want_disk:
        if psutil is None:
            for name in (
                "system_disk_total_bytes",
                "system_disk_free_bytes",
                "data_disk_total_bytes",
                "data_disk_free_bytes",
                "same_volume",
            ):
                if c.wants(name):
                    c.mark_missing(name, "unsupported")
        else:
            system_root = _system_disk_root()
            try:
                usage = psutil.disk_usage(system_root)
                c.put_bytes("system_disk_total_bytes", usage.total)
                c.put_bytes("system_disk_free_bytes", usage.free)
            except Exception:  # noqa: BLE001
                c.mark_missing("system_disk_total_bytes", "unavailable")
                c.mark_missing("system_disk_free_bytes", "unavailable")
            if c.wants_any("data_disk_total_bytes", "data_disk_free_bytes", "same_volume"):
                data_root = _data_disk_root()
                try:
                    same = os.stat(system_root).st_dev == os.stat(data_root).st_dev
                    c.put_value("same_volume", bool(same))
                except OSError:
                    same = None
                    c.mark_missing("same_volume", "unavailable")
                if same is True:
                    try:
                        usage = psutil.disk_usage(system_root)
                        c.put_bytes("data_disk_total_bytes", usage.total)
                        c.put_bytes("data_disk_free_bytes", usage.free)
                    except Exception:  # noqa: BLE001
                        c.mark_missing("data_disk_total_bytes", "unavailable")
                        c.mark_missing("data_disk_free_bytes", "unavailable")
                elif same is False:
                    try:
                        usage = psutil.disk_usage(data_root)
                        c.put_bytes("data_disk_total_bytes", usage.total)
                        c.put_bytes("data_disk_free_bytes", usage.free)
                    except Exception:  # noqa: BLE001
                        c.mark_missing("data_disk_total_bytes", "unavailable")
                        c.mark_missing("data_disk_free_bytes", "unavailable")
                else:
                    c.mark_missing("data_disk_total_bytes", "unavailable")
                    c.mark_missing("data_disk_free_bytes", "unavailable")


def _windows_swap_total_bytes() -> int | None:
    """Read Windows total swap bytes via GlobalMemoryStatusEx without slow PDH counters."""
    try:
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return max(0, int(status.ullTotalPageFile) - int(status.ullTotalPhys))
    except Exception:  # noqa: BLE001
        return None


def _system_disk_root() -> str:
    if os.name == "nt":
        drive = os.environ.get("SystemDrive", "C:")
        return f"{drive}\\"
    return "/"


def _data_disk_root() -> str:
    try:
        from jiuwenswarm.common.paths import get_user_workspace_dir

        return str(get_user_workspace_dir())
    except Exception:  # noqa: BLE001
        return str(Path.home())


def _cpu_model() -> str:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                return str(value).strip()
        except Exception:  # noqa: BLE001
            return platform.processor()
    if sys.platform.startswith("linux"):
        try:
            raw = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore")[:8192]
            for line in raw.splitlines():
                if line.lower().startswith("model name") or line.lower().startswith("hardware"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor()


def _cpu_vendor() -> str:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                value, _ = winreg.QueryValueEx(key, "VendorIdentifier")
                return str(value).strip()
        except Exception:  # noqa: BLE001
            return ""
    if sys.platform.startswith("linux"):
        try:
            raw = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore")[:8192]
            for line in raw.splitlines():
                if line.lower().startswith("vendor_id"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    if sys.platform == "darwin":
        return "Apple"
    return ""


def _cpu_sockets(physical_cores: int | None) -> int | None:
    if sys.platform.startswith("linux"):
        try:
            raw = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore")
            physical_ids = {
                line.split(":", 1)[1].strip()
                for line in raw.splitlines()
                if line.lower().startswith("physical id")
            }
            if physical_ids:
                return len(physical_ids)
        except OSError:
            pass
    if physical_cores and physical_cores > 0:
        return 1
    return None


def _classify_interface(name: str) -> str:
    lowered = name.lower()
    if lowered in {"lo", "loopback"} or lowered.startswith("lo"):
        return "loopback"
    if lowered.startswith(("wl", "wifi", "wlan")) or "wireless" in lowered:
        return "wifi"
    if lowered.startswith(("tun", "tap", "ppp", "wg")) or "vpn" in lowered:
        return "vpn"
    if lowered.startswith(("docker", "veth", "br-", "virbr", "vmnet", "vethernet", "hyper-v")) or "virtual" in lowered:
        return "virtual"
    if lowered.startswith(("eth", "en", "em", "eno", "ens", "enp")) or "ethernet" in lowered:
        return "ethernet"
    return "other"


def _parse_prefix_len(parsed: ipaddress.IPv4Address | ipaddress.IPv6Address, raw_netmask: Any) -> int | None:
    """Parse integer prefix length or full bitmask into a valid prefix_len without fabricating defaults."""
    if raw_netmask is None:
        return None
    text = str(raw_netmask).strip()
    if not text:
        return None
    if text.startswith("/"):
        text = text[1:].strip()
    max_bits = 32 if isinstance(parsed, ipaddress.IPv4Address) else 128
    if text.isdigit():
        prefix = int(text)
        return prefix if 0 <= prefix <= max_bits else None
    try:
        if isinstance(parsed, ipaddress.IPv4Address):
            mask_int = int(ipaddress.IPv4Address(text))
        else:
            mask_int = int(ipaddress.IPv6Address(text))
    except ValueError:
        return None
    # Verify contiguous leading 1-bits followed by 0-bits.
    all_ones = (1 << max_bits) - 1
    inv = all_ones ^ mask_int
    if (inv & (inv + 1)) != 0:
        return None
    return mask_int.bit_count()


def _collect_network(c: _Collector) -> None:
    if not c.wants_any("local_ip", "interfaces"):
        return
    try:
        import psutil  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        c.mark_missing("local_ip", "unsupported")
        c.mark_missing("interfaces", "unsupported")
        return
    try:
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
    except Exception:  # noqa: BLE001
        c.mark_missing("local_ip", "unavailable")
        c.mark_missing("interfaces", "unavailable")
        return

    include_mac = c.profile.asset_fields_enabled and c.wants("interfaces")
    collected_ifaces: list[tuple[dict[str, Any], bool]] = []
    loopback_ifaces: list[tuple[dict[str, Any], bool]] = []
    local_ip: str | None = None
    af_link = getattr(psutil, "AF_LINK", object())

    for name in list(stats.keys()):
        stat = stats.get(name)
        if stat is None:
            continue
        kind = _classify_interface(name)
        up = bool(getattr(stat, "isup", False))
        iface: dict[str, Any] = {"type": kind, "up": up, "addresses": []}
        iface_unparseable_prefix = False
        speed = getattr(stat, "speed", 0)
        if type(speed) is int and speed > 0:
            iface["speed_mbps"] = min(speed, 9007199254740991)
        for entry in addrs.get(name, []) or []:
            if len(iface["addresses"]) >= _MAX_ADDRESSES:
                break
            family = getattr(entry, "family", None)
            if family not in (socket.AF_INET, socket.AF_INET6):
                continue
            raw = str(getattr(entry, "address", "") or "").strip()
            if not raw:
                continue
            # Strip IPv6 zone identifier (e.g. fe80::1%eth0) before validating IP literal.
            if "%" in raw:
                raw = raw.split("%", 1)[0].strip()
            try:
                parsed = ipaddress.ip_address(raw)
            except ValueError:
                continue
            prefix = _parse_prefix_len(parsed, getattr(entry, "netmask", None))
            if prefix is None:
                iface_unparseable_prefix = True
                continue
            iface["addresses"].append({"address": str(parsed), "prefix_len": prefix})
            if local_ip is None and up and kind != "loopback" and not parsed.is_loopback and not parsed.is_link_local:
                local_ip = str(parsed)
        if include_mac:
            try:
                for entry in addrs.get(name, []) or []:
                    if getattr(entry, "family", None) == af_link:
                        mac_clean, _ = _sanitize_text(getattr(entry, "address", ""), max_length=32)
                        if mac_clean:
                            iface["mac"] = mac_clean
                        break
            except Exception:  # noqa: BLE001
                pass
        if up and kind != "loopback":
            if len(collected_ifaces) < _MAX_INTERFACES:
                collected_ifaces.append((iface, iface_unparseable_prefix))
        elif kind == "loopback" and len(loopback_ifaces) < 2:
            loopback_ifaces.append((iface, iface_unparseable_prefix))

    final_pairs = (collected_ifaces if collected_ifaces else loopback_ifaces)[:_MAX_INTERFACES]
    final_ifaces = [pair[0] for pair in final_pairs]
    kept_has_speed = any("speed_mbps" in item for item in final_ifaces)
    kept_has_address = any(bool(item.get("addresses")) for item in final_ifaces)
    kept_unparseable_prefix = any(pair[1] for pair in final_pairs)
    if c.wants("local_ip"):
        if local_ip:
            c.snapshot["local_ip"] = local_ip
        else:
            c.mark_missing("local_ip", "unavailable")
    if c.wants("interfaces"):
        if final_ifaces:
            c.snapshot["interfaces"] = final_ifaces
        else:
            c.mark_missing("interfaces", "unavailable")
        if final_ifaces and not kept_has_speed:
            c.mark_missing("interfaces[].speed_mbps", "unavailable")
        if final_ifaces and kept_unparseable_prefix:
            # Partial addresses retained (e.g. Windows IPv4 kept while IPv6 lacks netmask)
            # must use "truncated" rather than "unavailable" to match platform validation.
            c.mark_missing(
                "interfaces[].addresses",
                "truncated" if kept_has_address else "unavailable",
            )


def _read_text_files(paths: list[Path], *, max_bytes: int = 256) -> str | None:
    for path in paths:
        try:
            if path.is_file():
                value = path.read_text(encoding="utf-8", errors="ignore").strip()
                if value:
                    return value[:max_bytes]
        except OSError:
            continue
    return None


def _collect_hardware(c: _Collector, electron_info: dict[str, Any] | None) -> None:
    want_hw = c.wants_any(
        "manufacturer",
        "model",
        "chassis",
        "virtualization",
        "gpus",
        "displays",
        "asset_tag",
        "serial_number",
        "bios_version",
    )
    if not want_hw:
        return
    if c.wants("manufacturer"):
        c.put_text("manufacturer", _hardware_vendor())
    if c.wants("model"):
        c.put_text("model", _hardware_model())
    if c.wants("chassis"):
        c.put_text("chassis", _hardware_chassis())
    if c.wants("virtualization"):
        c.put_text("virtualization", _virtualization())
    if c.wants("asset_tag"):
        if c.profile.asset_fields_enabled:
            c.put_text("asset_tag", _hardware_asset_tag())
    if c.wants("serial_number"):
        if c.profile.asset_fields_enabled:
            c.put_text("serial_number", _hardware_serial())
    if c.wants("bios_version"):
        if c.profile.asset_fields_enabled:
            c.put_text("bios_version", _bios_version())
    gpus = electron_info.get("gpus") if isinstance(electron_info, dict) else None
    if c.wants("gpus"):
        if isinstance(gpus, list) and gpus:
            cleaned: list[dict[str, Any]] = []
            for item in gpus[:_MAX_GPUS]:
                if not isinstance(item, dict):
                    continue
                entry: dict[str, Any] = {}
                for key in ("vendor", "model", "driver_version"):
                    text, _ = _sanitize_text(item.get(key))
                    if text:
                        entry[key] = text
                vram = _byte_string(item.get("vram_bytes"))
                if vram:
                    entry["vram_bytes"] = vram
                if entry:
                    cleaned.append(entry)
            c.snapshot["gpus"] = cleaned
        else:
            c.mark_missing("gpus", "unsupported")
    displays = electron_info.get("displays") if isinstance(electron_info, dict) else None
    if c.wants("displays"):
        if isinstance(displays, list) and displays:
            cleaned_d: list[dict[str, Any]] = []
            for item in displays[:_MAX_DISPLAYS]:
                if not isinstance(item, dict):
                    continue
                try:
                    width = int(item.get("width_px"))
                    height = int(item.get("height_px"))
                    scale = int(item.get("scale_percent", 100))
                    primary = bool(item.get("primary", False))
                except (TypeError, ValueError):
                    continue
                if width <= 0 or height <= 0 or not 25 <= scale <= 1000:
                    continue
                cleaned_d.append(
                    {
                        "width_px": width,
                        "height_px": height,
                        "scale_percent": scale,
                        "primary": primary,
                    }
                )
            c.snapshot["displays"] = cleaned_d
        else:
            c.mark_missing("displays", "unsupported")


def _hardware_vendor() -> str | None:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                value, _ = winreg.QueryValueEx(key, "SystemManufacturer")
                return str(value)
        except Exception:  # noqa: BLE001
            return None
    return _read_text_files([Path("/sys/class/dmi/id/sys_vendor")])


def _hardware_model() -> str | None:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                value, _ = winreg.QueryValueEx(key, "SystemProductName")
                return str(value)
        except Exception:  # noqa: BLE001
            return None
    return _read_text_files([Path("/sys/class/dmi/id/product_name")])


def _hardware_chassis() -> str | None:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\SystemInformation") as key:
                value, _ = winreg.QueryValueEx(key, "SystemProductName")
                return str(value)
        except Exception:  # noqa: BLE001
            return None
    return _read_text_files([Path("/sys/class/dmi/id/chassis_type")])


def _virtualization() -> str | None:
    if sys.platform.startswith("linux"):
        for path in (Path("/sys/class/dmi/id/product_name"), Path("/sys/class/dmi/id/sys_vendor")):
            text = _read_text_files([path])
            if text:
                lowered = text.lower()
                for marker in ("vmware", "virtualbox", "kvm", "qemu", "hyper-v", "xen", "bochs"):
                    if marker in lowered:
                        return marker
        return "none"
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                values = []
                for name in ("SystemManufacturer", "SystemProductName"):
                    try:
                        value, _ = winreg.QueryValueEx(key, name)
                        values.append(str(value).lower())
                    except OSError:
                        pass
                joined = " ".join(values)
                for marker in ("vmware", "virtualbox", "kvm", "qemu", "microsoft corporation", "xen"):
                    if marker in joined:
                        return marker
                return "none"
        except Exception:  # noqa: BLE001
            return None
    return None


def _hardware_asset_tag() -> str | None:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                value, _ = winreg.QueryValueEx(key, "SystemSKU")
                return str(value)
        except Exception:  # noqa: BLE001
            return None
    return _read_text_files([Path("/sys/class/dmi/id/product_sku")])


def _hardware_serial() -> str | None:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                value, _ = winreg.QueryValueEx(key, "SystemSerialNumber")
                return str(value)
        except Exception:  # noqa: BLE001
            return None
    return _read_text_files([Path("/sys/class/dmi/id/product_serial")])


def _bios_version() -> str | None:
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                value, _ = winreg.QueryValueEx(key, "BIOSVersion")
                if isinstance(value, list):
                    return " ".join(str(item) for item in value)
                return str(value)
        except Exception:  # noqa: BLE001
            return None
    return _read_text_files([Path("/sys/class/dmi/id/bios_version")])


_DEVICE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gov-device")

_SYSTEM_FIELDS = (
    "hostname",
    "os_username",
    "os_domain",
    "os_name",
    "os_version",
    "os_build",
    "kernel",
    "distribution",
    "os_arch",
    "process_arch",
    "locale",
    "timezone",
)
_CPU_MEM_STORAGE_FIELDS = (
    "cpu_vendor",
    "cpu_model",
    "cpu_arch",
    "sockets",
    "physical_cores",
    "logical_cores",
    "max_mhz",
    "memory_total_bytes",
    "memory_available_bytes",
    "swap_total_bytes",
    "system_disk_total_bytes",
    "system_disk_free_bytes",
    "data_disk_total_bytes",
    "data_disk_free_bytes",
    "same_volume",
)
_NETWORK_FIELDS = ("local_ip", "interfaces")
_HARDWARE_FIELDS = (
    "manufacturer",
    "model",
    "chassis",
    "virtualization",
    "gpus",
    "displays",
    "asset_tag",
    "serial_number",
    "bios_version",
)


def _run_isolated_group(
    profile: LoginProfileConfig,
    fn: Any,
    *args: Any,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Run one collector group into its own isolated collector so late threads never mutate sealed state."""
    local = _Collector(profile)
    fn(local, *args)
    return dict(local.snapshot), list(local.missing)


def _merge_partial(
    target: _Collector,
    partial_snapshot: dict[str, Any],
    partial_missing: list[dict[str, str]],
) -> None:
    for key, value in partial_snapshot.items():
        if key in target.allowed and value is not None:
            target.snapshot[key] = value
    for item in partial_missing:
        field = str(item.get("field") or "")
        reason = str(item.get("reason") or "")
        if field and reason:
            target.mark_missing(field, reason)


def collect_device_snapshot(
    profile: LoginProfileConfig,
    *,
    identity: Any | None = None,
    electron_info: dict[str, Any] | None = None,
    budget_s: float = 2.0,
    group_budget_s: float = 0.5,
) -> DeviceCollection:
    """Collect an approved whitelist snapshot with one shared monotonic deadline.

    All potentially slow groups run on a shared bounded 2-worker executor into
    isolated read-only partial results. Late threads never mutate the returned
    snapshot. Raises :class:`DeviceCollectionError` when required install
    identity is unavailable.
    """
    started = time.monotonic()
    total_budget = max(0.05, float(budget_s))
    per_group_cap = max(0.02, min(float(group_budget_s), total_budget))
    deadline = started + total_budget
    identity_data = _read_installed_identity(identity)
    collector = _Collector(profile)
    _collect_release(collector, identity_data)

    # Prepare only groups that have at least one approved field.
    groups: list[tuple[str, tuple[str, ...], Any, tuple[Any, ...]]] = [
        ("system", _SYSTEM_FIELDS, _collect_system, ()),
        ("cpu_mem_storage", _CPU_MEM_STORAGE_FIELDS, _collect_cpu_memory_storage, ()),
        ("network", _NETWORK_FIELDS, _collect_network, ()),
        ("hardware", _HARDWARE_FIELDS, _collect_hardware, (electron_info,)),
    ]
    active_groups = [
        (name, [f for f in fields if collector.wants(f)], fn, args)
        for name, fields, fn, args in groups
        if any(collector.wants(f) for f in fields)
    ]

    # Run at most 2 groups in parallel (bounded by _DEVICE_EXECUTOR max_workers=2),
    # strictly respecting both the per-group budget and the single shared deadline.
    idx = 0
    while idx < len(active_groups):
        remaining_total = deadline - time.monotonic()
        if remaining_total <= 0.005:
            for _, fields, _, _ in active_groups[idx:]:
                for fname in fields:
                    collector.mark_missing(fname, "timeout")
            break
        pair = active_groups[idx : idx + 2]
        idx += len(pair)
        submitted = [
            (name, fields, _DEVICE_EXECUTOR.submit(_run_isolated_group, profile, fn, *args))
            for name, fields, fn, args in pair
        ]
        pair_deadline = min(deadline, time.monotonic() + per_group_cap)
        for name, fields, fut in submitted:
            wait_s = max(0.0, pair_deadline - time.monotonic())
            try:
                part_snap, part_missing = fut.result(timeout=wait_s)
                _merge_partial(collector, part_snap, part_missing)
            except TimeoutError:
                for fname in fields:
                    if fname not in collector.snapshot:
                        collector.mark_missing(fname, "timeout")
            except Exception:  # noqa: BLE001
                logger.debug("%s collection degraded", name, exc_info=True)
                for fname in fields:
                    if fname not in collector.snapshot and fname not in collector._missing_seen:
                        collector.mark_missing(fname, "unavailable")

    # Mark allowed top-level fields that were never produced as unavailable.
    for name in _MISSING_FIELD_ORDER:
        if not collector.wants(name):
            continue
        if name in collector.snapshot:
            continue
        if name in collector._missing_seen:
            continue
        if name in ("asset_tag", "serial_number", "bios_version") and not profile.asset_fields_enabled:
            continue
        if name in NESTED_FIELD_MODELS:
            collector.mark_missing(name, "unavailable")
        elif name in ("platform", "target_key", "build_no"):
            raise DeviceCollectionError("INSTALL_IDENTITY_INVALID")
        elif name in _STR_FIELDS or name in (
            "local_ip",
            "sockets",
            "physical_cores",
            "logical_cores",
            "max_mhz",
            "memory_total_bytes",
            "memory_available_bytes",
            "swap_total_bytes",
            "system_disk_total_bytes",
            "system_disk_free_bytes",
            "data_disk_total_bytes",
            "data_disk_free_bytes",
            "same_volume",
        ):
            collector.mark_missing(name, "unavailable")

    # Enforce DTO whitelist: approved keys only, no nulls; missing deduped & capped at 96.
    snapshot = {key: value for key, value in collector.snapshot.items() if key in collector.allowed and value is not None}
    missing = [
        item
        for item in collector.missing
        if not (snapshot_field_present(snapshot, item["field"]) and item["reason"] != "truncated")
    ][:_MAX_MISSING]
    duration_ms = int((time.monotonic() - started) * 1000)
    return DeviceCollection(
        snapshot=snapshot,
        missing=missing,
        sampled_at=_now_utc(),
        duration_ms=duration_ms,
    )
