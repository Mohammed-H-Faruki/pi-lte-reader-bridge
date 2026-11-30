#!/usr/bin/env python3
"""Raspberry Pi 4B Dual-Uplink Failover Manager.

Manages primary cellular LTE connectivity (Quectel EG800AK-CN in either
USB CDC-ECM/RNDIS Ethernet mode or ModemManager GSM/QMI/AT mode) and
automated failover to a 2.4 GHz captive setup AP / client Wi-Fi hotspot.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_ENV_PATH = "/etc/pi-lte-reader-bridge/bridge.env"
LOCK_STALE_SECONDS = 120
PORTAL_SERVICE_NAME = "wifi-portal.service"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("uplink-manager")


@dataclass(frozen=True)
class BridgeConfig:
    """Runtime settings loaded from bridge.env and process environment."""

    pi_hostname: str = "pi3"
    ap_ssid: str = "Pi3-Setup"
    ap_con_name: str = "pi-setup-ap"
    ap_ip_cidr: str = "192.168.4.1/24"
    wifi_interface: str = "wlan0"
    wifi_route_metric: int = 600
    eth_interface: str = "eth0"
    eth_con_name: str = "reader-eth0"
    eth_static_ip: str = "192.168.1.10/24"
    reader_ips: str = "192.168.1.116,192.168.1.117,192.168.1.118,192.168.1.119"
    reader_port: int = 9090
    tailscale_routes: str = "192.168.1.117/32"
    lte_apn: str = ""
    lte_route_metric: int = 50
    lte_usb_con_name: str = "lte-usb"
    lte_gsm_con_name: str = "lte-gsm"
    lte_boot_wait_seconds: int = 25
    lte_failover_seconds: int = 45
    monitor_interval_seconds: int = 15
    healthcheck_host: str = "1.1.1.1"
    healthcheck_fallback_host: str = ""
    ping_timeout_seconds: int = 3
    wifi_connect_timeout_seconds: int = 60
    wifi_radio_wait_seconds: int = 30
    portal_host: str = "0.0.0.0"
    portal_port: int = 80
    state_dir: str = "/run/pi-lte-reader-bridge"

    @property
    def ap_ip(self) -> str:
        return self.ap_ip_cidr.split("/", 1)[0].strip() or "192.168.4.1"

    @property
    def lock_file(self) -> Path:
        return Path(self.state_dir) / "connecting.lock"

    @property
    def status_file(self) -> Path:
        return Path(self.state_dir) / "uplink_state.json"

    @property
    def scan_cache_file(self) -> Path:
        return Path(self.state_dir) / "wifi_scan.json"

    @property
    def connect_result_file(self) -> Path:
        return Path(self.state_dir) / "last_connect_result.json"


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE pairs from an env file without shell evaluation."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values

    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def load_config(env_path: str | None = None) -> BridgeConfig:
    """Load BridgeConfig from env file with process env overrides."""
    candidate = Path(
        env_path
        or os.environ.get("BRIDGE_ENV_FILE")
        or DEFAULT_ENV_PATH
    )
    if not candidate.is_file():
        repo_fallback = Path(__file__).resolve().parent.parent / "config" / "bridge.env"
        if repo_fallback.is_file():
            candidate = repo_fallback

    file_env = parse_env_file(candidate)

    def get_str(key: str, default: str) -> str:
        if key in os.environ and os.environ[key] != "":
            return os.environ[key]
        return file_env.get(key, default)

    def get_int(key: str, default: int) -> int:
        raw = get_str(key, str(default)).strip()
        try:
            return int(raw)
        except ValueError:
            log.warning("Invalid integer for %s=%r; using %d", key, raw, default)
            return default

    return BridgeConfig(
        pi_hostname=get_str("PI_HOSTNAME", "pi3"),
        ap_ssid=get_str("AP_SSID", "Pi3-Setup"),
        ap_con_name=get_str("AP_CON_NAME", "pi-setup-ap"),
        ap_ip_cidr=get_str("AP_IP_CIDR", "192.168.4.1/24"),
        wifi_interface=get_str("WIFI_INTERFACE", "wlan0"),
        wifi_route_metric=get_int("WIFI_ROUTE_METRIC", 600),
        eth_interface=get_str("ETH_INTERFACE", "eth0"),
        eth_con_name=get_str("ETH_CON_NAME", "reader-eth0"),
        eth_static_ip=get_str("ETH_STATIC_IP", "192.168.1.10/24"),
        reader_ips=get_str("READER_IPS", "192.168.1.116,192.168.1.117,192.168.1.118,192.168.1.119"),
        reader_port=get_int("READER_PORT", 9090),
        tailscale_routes=get_str("TAILSCALE_ROUTES", "192.168.1.117/32"),
        lte_apn=get_str("LTE_APN", ""),
        lte_route_metric=get_int("LTE_ROUTE_METRIC", 50),
        lte_usb_con_name=get_str("LTE_USB_CON_NAME", "lte-usb"),
        lte_gsm_con_name=get_str("LTE_GSM_CON_NAME", "lte-gsm"),
        lte_boot_wait_seconds=get_int("LTE_BOOT_WAIT_SECONDS", 25),
        lte_failover_seconds=get_int("LTE_FAILOVER_SECONDS", 45),
        monitor_interval_seconds=get_int("MONITOR_INTERVAL_SECONDS", 15),
        healthcheck_host=get_str("HEALTHCHECK_HOST", "1.1.1.1"),
        healthcheck_fallback_host=get_str("HEALTHCHECK_FALLBACK_HOST", ""),
        ping_timeout_seconds=get_int("PING_TIMEOUT_SECONDS", 3),
        wifi_connect_timeout_seconds=get_int("WIFI_CONNECT_TIMEOUT_SECONDS", 60),
        wifi_radio_wait_seconds=get_int("WIFI_RADIO_WAIT_SECONDS", 30),
        portal_host=get_str("PORTAL_HOST", "0.0.0.0"),
        portal_port=get_int("PORTAL_PORT", 80),
        state_dir=get_str("STATE_DIR", "/run/pi-lte-reader-bridge"),
    )


def run_cmd(args: list[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
    """Execute a subprocess safely without a shell and never raise on timeout."""
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log.warning("Command timed out after %ds: %s", timeout, " ".join(args))
        return subprocess.CompletedProcess(args, returncode=124, stdout="", stderr="timeout")
    except OSError as exc:
        log.warning("Command failed to execute (%s): %s", exc, " ".join(args))
        return subprocess.CompletedProcess(args, returncode=127, stdout="", stderr=str(exc))


def split_nmcli_terse(line: str) -> list[str]:
    """Split an nmcli -t line on unescaped ':' while preserving '\\:' and '\\\\'."""
    fields: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in line:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            fields.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    fields.append("".join(buf))
    return fields


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON payload to path inside state_dir."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    except OSError as exc:
        log.warning("Failed writing state file %s: %s", path, exc)
        try:
            os.unlink(tmp_name)
        except OSError:
            pass


def is_pid_alive(pid: int) -> bool:
    """Return True if a Linux process with pid currently exists."""
    if pid <= 0:
        return False
    if Path("/proc").is_dir():
        return Path(f"/proc/{pid}").exists()
    if os.name != "posix":
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def is_portal_connecting(cfg: BridgeConfig) -> bool:
    """Check whether wifi_portal.py is currently attempting a Wi-Fi connection."""
    lock_path = cfg.lock_file
    if not lock_path.exists():
        return False

    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        started_at = float(data.get("started_at", 0.0))
        pid = int(data.get("pid", 0))
    except (OSError, ValueError, TypeError):
        lock_path.unlink(missing_ok=True)
        return False

    age = time.time() - started_at
    if age > LOCK_STALE_SECONDS or not is_pid_alive(pid):
        log.warning("Removing stale portal lock (age=%.1fs, pid=%d)", age, pid)
        lock_path.unlink(missing_ok=True)
        return False

    return True


def list_nm_devices() -> list[dict[str, str]]:
    """Return NetworkManager devices as dicts with device, type, state, connection."""
    res = run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev"], timeout=10)
    if res.returncode != 0:
        return []
    devices: list[dict[str, str]] = []
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = split_nmcli_terse(line)
        if len(parts) < 4:
            continue
        devices.append(
            {
                "device": parts[0],
                "type": parts[1],
                "state": parts[2],
                "connection": parts[3],
            }
        )
    return devices


def get_wifi_device_state(wifi_iface: str) -> tuple[str, str]:
    """Return (state, active_connection_name) for wlan0."""
    for dev in list_nm_devices():
        if dev["device"] == wifi_iface:
            con = dev["connection"]
            return dev["state"], ("" if con in ("", "--") else con)
    return "missing", ""


def is_connection_active(con_name: str) -> bool:
    """Return True if an NM connection with con_name is currently active."""
    res = run_cmd(["nmcli", "-t", "-f", "NAME", "con", "show", "--active"], timeout=10)
    if res.returncode != 0:
        return False
    for line in res.stdout.splitlines():
        if split_nmcli_terse(line)[0] == con_name:
            return True
    return False


def disable_client_wifi_autoconnect(ap_con_name: str) -> None:
    """Disable connection.autoconnect on all saved client Wi-Fi profiles on boot."""
    res = run_cmd(["nmcli", "-t", "-f", "UUID,NAME,TYPE", "con", "show"], timeout=10)
    if res.returncode != 0:
        log.warning("Unable to enumerate NM connections: %s", res.stderr.strip())
        return

    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = split_nmcli_terse(line)
        if len(parts) < 3:
            continue
        uuid, name, con_type = parts[0], parts[1], parts[2]
        if con_type != "802-11-wireless" or name == ap_con_name:
            continue

        cur = run_cmd(["nmcli", "-g", "connection.autoconnect", "con", "show", "uuid", uuid], timeout=8)
        if cur.returncode == 0 and cur.stdout.strip().lower() == "no":
            continue

        mod = run_cmd(["nmcli", "con", "modify", "uuid", uuid, "connection.autoconnect", "no"], timeout=10)
        if mod.returncode == 0:
            log.info("Disabled autoconnect on saved Wi-Fi profile %r (%s)", name, uuid)
        else:
            log.warning("Failed disabling autoconnect on %r: %s", name, mod.stderr.strip())


def ensure_wifi_powersave_off(wifi_iface: str) -> None:
    """Disable 802.11 power save on wlan0 so mobile hotspots stay responsive."""
    if not Path(f"/sys/class/net/{wifi_iface}").exists():
        return
    run_cmd(["iw", "dev", wifi_iface, "set", "power_save", "off"], timeout=5)


def apply_udp_gro_optimization(iface: str) -> None:
    """Enable rx-udp-gro-forwarding on an interface for optimal Tailscale throughput."""
    if not iface or iface == "lo" or not Path(f"/sys/class/net/{iface}").exists():
        return
    res = run_cmd(["ethtool", "-K", iface, "rx-udp-gro-forwarding", "on", "rx-gro-list", "off"], timeout=5)
    if res.returncode != 0:
        run_cmd(["ethtool", "-K", iface, "rx-udp-gro-forwarding", "on"], timeout=5)


def init_wifi_radio(cfg: BridgeConfig) -> bool:
    """Unblock rfkill, ensure wlan0 is managed, and wait up to 30s until ready."""
    run_cmd(["rfkill", "unblock", "all"], timeout=8)
    run_cmd(["nmcli", "radio", "wifi", "on"], timeout=8)
    run_cmd(["nmcli", "dev", "set", cfg.wifi_interface, "managed", "yes"], timeout=8)

    deadline = time.monotonic() + cfg.wifi_radio_wait_seconds
    connecting_seen_at: float | None = None

    while time.monotonic() < deadline:
        state, _ = get_wifi_device_state(cfg.wifi_interface)
        base_state = state.split(" ", 1)[0].strip()
        if base_state in ("disconnected", "connected"):
            ensure_wifi_powersave_off(cfg.wifi_interface)
            return True

        # If NM started connecting to an old profile prior to boot cleanup, clear it.
        if base_state == "connecting":
            if connecting_seen_at is None:
                connecting_seen_at = time.monotonic()
            elif time.monotonic() - connecting_seen_at >= 6 and not is_portal_connecting(cfg):
                log.info("Clearing stale %s connection attempt (%s)", cfg.wifi_interface, state)
                run_cmd(["nmcli", "dev", "disconnect", cfg.wifi_interface], timeout=10)

        time.sleep(1)

    log.warning("Timed out waiting %ds for %s radio initialization", cfg.wifi_radio_wait_seconds, cfg.wifi_interface)
    return False


def cache_wifi_scan(cfg: BridgeConfig) -> None:
    """Scan nearby SSIDs while wlan0 is in station mode before enabling AP mode."""
    state, con_name = get_wifi_device_state(cfg.wifi_interface)
    if con_name == cfg.ap_con_name or not state.startswith("disconnected"):
        return

    run_cmd(["nmcli", "dev", "wifi", "rescan", "ifname", cfg.wifi_interface], timeout=10)
    time.sleep(2)
    res = run_cmd(
        ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "ifname", cfg.wifi_interface],
        timeout=10,
    )
    if res.returncode != 0:
        return

    by_ssid: dict[str, dict[str, Any]] = {}
    for line in res.stdout.splitlines():
        parts = split_nmcli_terse(line)
        if len(parts) < 3:
            continue
        ssid = parts[0].strip()
        if not ssid or ssid == cfg.ap_ssid:
            continue
        try:
            signal_pct = int(parts[1])
        except ValueError:
            signal_pct = 0
        security = parts[2].strip() or "Open"
        prev = by_ssid.get(ssid)
        if prev is None or signal_pct > prev["signal"]:
            by_ssid[ssid] = {"ssid": ssid, "signal": signal_pct, "security": security}

    networks = sorted(by_ssid.values(), key=lambda item: item["signal"], reverse=True)
    atomic_write_json(
        cfg.scan_cache_file,
        {"updated_at": time.time(), "networks": networks},
    )


def ensure_portal_service_running() -> None:
    """Ensure wifi-portal.service is active on 0.0.0.0:80."""
    check = run_cmd(["systemctl", "is-active", "--quiet", PORTAL_SERVICE_NAME], timeout=8)
    if check.returncode != 0:
        log.info("Starting %s", PORTAL_SERVICE_NAME)
        res = run_cmd(["systemctl", "start", PORTAL_SERVICE_NAME], timeout=15)
        if res.returncode != 0:
            log.warning("Failed starting %s: %s", PORTAL_SERVICE_NAME, res.stderr.strip())


def activate_ap(cfg: BridgeConfig) -> bool:
    """Initialize Wi-Fi radio and bring up the 2.4 GHz pi-setup-ap hotspot."""
    if is_portal_connecting(cfg):
        log.info("Deferring AP activation because portal Wi-Fi connection is in progress")
        return False

    ensure_portal_service_running()

    if is_connection_active(cfg.ap_con_name):
        return True

    if not init_wifi_radio(cfg):
        return False

    state, con_name = get_wifi_device_state(cfg.wifi_interface)
    if state.startswith("connected") and con_name and con_name != cfg.ap_con_name:
        log.info("Client Wi-Fi %r is already connected; keeping active failover link", con_name)
        return False

    cache_wifi_scan(cfg)
    log.info("Activating fallback setup hotspot %r (%s)", cfg.ap_ssid, cfg.ap_con_name)
    res = run_cmd(["nmcli", "--wait", "20", "con", "up", cfg.ap_con_name], timeout=25)
    if res.returncode != 0:
        log.error("Failed bringing up %s: %s", cfg.ap_con_name, res.stderr.strip() or res.stdout.strip())
        return False

    ensure_wifi_powersave_off(cfg.wifi_interface)
    return True


def teardown_fallback_wifi(cfg: BridgeConfig) -> None:
    """Tear down pi-setup-ap and any fallback client Wi-Fi connection when LTE is online."""
    if is_portal_connecting(cfg):
        log.info("Portal connection attempt in progress; deferring Wi-Fi teardown until next cycle")
        return

    if is_connection_active(cfg.ap_con_name):
        log.info("Tearing down %s", cfg.ap_con_name)
        res = run_cmd(["nmcli", "con", "down", cfg.ap_con_name], timeout=15)
        if res.returncode != 0:
            log.warning("Failed bringing down %s: %s", cfg.ap_con_name, res.stderr.strip())

    state, con_name = get_wifi_device_state(cfg.wifi_interface)
    base_state = state.split(" ", 1)[0].strip()
    if base_state in ("connected", "connecting"):
        log.info("Disconnecting fallback Wi-Fi connection %r on %s", con_name or "<unknown>", cfg.wifi_interface)
        res = run_cmd(["nmcli", "dev", "disconnect", cfg.wifi_interface], timeout=15)
        if res.returncode != 0:
            log.warning("Failed disconnecting %s: %s", cfg.wifi_interface, res.stderr.strip())


def is_usb_ethernet_lte_iface(iface: str, eth_interface: str) -> bool:
    """Identify USB CDC-ECM/RNDIS/WWAN network interfaces (excluding onboard eth0)."""
    if not iface or iface == eth_interface or iface == "lo":
        return False
    if iface.startswith(("usb", "enx", "wwan", "wwx")):
        return True

    sys_dev = Path(f"/sys/class/net/{iface}/device")
    try:
        resolved = str(sys_dev.resolve())
    except OSError:
        return False
    return "/usb" in resolved


def get_nm_property(args: list[str]) -> str:
    """Run an nmcli -g query and return trimmed stdout or empty string."""
    res = run_cmd(args, timeout=8)
    if res.returncode != 0:
        return ""
    return res.stdout.strip()


def ensure_connection_metric(con_name: str, iface: str, metric: int) -> None:
    """Ensure the active NM connection enforces the configured LTE route metric."""
    if not con_name or con_name == "--":
        return

    cur_v4 = get_nm_property(["nmcli", "-g", "ipv4.route-metric", "con", "show", "id", con_name])
    cur_v6 = get_nm_property(["nmcli", "-g", "ipv6.route-metric", "con", "show", "id", con_name])
    target = str(metric)
    if cur_v4 == target and cur_v6 == target:
        return

    log.info("Enforcing LTE route metric %d on connection %r (%s)", metric, con_name, iface)
    mod = run_cmd(
        [
            "nmcli", "con", "modify", "id", con_name,
            "ipv4.route-metric", target,
            "ipv6.route-metric", target,
        ],
        timeout=10,
    )
    if mod.returncode == 0 and iface:
        reapply = run_cmd(["nmcli", "dev", "reapply", iface], timeout=10)
        if reapply.returncode != 0:
            run_cmd(["nmcli", "con", "up", "id", con_name], timeout=15)


def get_iface_ipv4(iface: str) -> str | None:
    """Return the first IPv4 address on iface, or None."""
    if not iface or not Path(f"/sys/class/net/{iface}").exists():
        return None
    res = run_cmd(["ip", "-4", "-o", "addr", "show", "dev", iface], timeout=5)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    for token in res.stdout.split():
        if "/" in token and token.count(".") == 3:
            return token.split("/", 1)[0]
    return None


def ping_via_interface(iface: str, target: str, timeout_s: int) -> bool:
    """Send a single ICMP echo bound explicitly to iface."""
    if not iface or not target:
        return False
    res = run_cmd(
        ["ping", "-I", iface, "-c", "1", "-W", str(timeout_s), target],
        timeout=timeout_s + 3,
    )
    return res.returncode == 0


def discover_and_check_lte(cfg: BridgeConfig) -> tuple[bool, str | None, str | None]:
    """Detect EG800AK-CN (USB Ethernet or ModemManager GSM), enforce metric 50, and ping check."""
    devices = list_nm_devices()
    usb_eth_devices = [
        d for d in devices
        if d["type"] == "ethernet" and is_usb_ethernet_lte_iface(d["device"], cfg.eth_interface)
    ]
    gsm_devices = [d for d in devices if d["type"] == "gsm"]

    candidates: list[tuple[str, str, str]] = []  # (ip_iface, mode, nm_con_name)
    usb_eth_connected = False

    for dev in usb_eth_devices:
        iface = dev["device"]
        state = dev["state"].split(" ", 1)[0].strip()
        con_name = "" if dev["connection"] in ("", "--") else dev["connection"]

        if state == "disconnected":
            log.info("Activating USB LTE Ethernet interface %s via %s", iface, cfg.lte_usb_con_name)
            up = run_cmd(["nmcli", "--wait", "10", "con", "up", cfg.lte_usb_con_name], timeout=15)
            if up.returncode != 0:
                run_cmd(["nmcli", "--wait", "10", "dev", "connect", iface], timeout=15)
            state, con_name = _refresh_device_state(iface)

        if state == "connected":
            usb_eth_connected = True
            if con_name:
                ensure_connection_metric(con_name, iface, cfg.lte_route_metric)
            apply_udp_gro_optimization(iface)
            candidates.append((iface, "usb-ethernet", con_name))

    for dev in gsm_devices:
        ctrl_dev = dev["device"]
        state = dev["state"].split(" ", 1)[0].strip()
        con_name = "" if dev["connection"] in ("", "--") else dev["connection"]

        # Avoid PPP/AT dialing collisions if USB CDC-ECM/RNDIS Ethernet is already up.
        if state == "disconnected" and not usb_eth_connected:
            log.info("Activating ModemManager GSM LTE connection %s on %s", cfg.lte_gsm_con_name, ctrl_dev)
            if cfg.lte_apn:
                run_cmd(["nmcli", "con", "modify", cfg.lte_gsm_con_name, "gsm.apn", cfg.lte_apn], timeout=8)
            run_cmd(["nmcli", "--wait", "20", "con", "up", cfg.lte_gsm_con_name], timeout=25)
            state, con_name = _refresh_device_state(ctrl_dev)

        if state == "connected":
            ip_iface = get_nm_property(["nmcli", "-g", "GENERAL.IP-IFACE", "dev", "show", ctrl_dev])
            if not ip_iface:
                ip_iface = _find_fallback_wwan_iface()
            if ip_iface:
                if con_name:
                    ensure_connection_metric(con_name, ctrl_dev, cfg.lte_route_metric)
                apply_udp_gro_optimization(ip_iface)
                candidates.append((ip_iface, "modemmanager-gsm", con_name))

    # Fallback: check unmanaged/raw wwan0 or ppp0 interfaces if not already listed
    seen_ifaces = {c[0] for c in candidates}
    for net_path in sorted(Path("/sys/class/net").glob("*")):
        name = net_path.name
        if name in seen_ifaces or not name.startswith(("wwan", "ppp", "usb", "enx")):
            continue
        if name == cfg.eth_interface:
            continue
        if get_iface_ipv4(name):
            candidates.append((name, "kernel-netdev", ""))

    for ip_iface, mode, _ in candidates:
        if not get_iface_ipv4(ip_iface):
            continue
        if ping_via_interface(ip_iface, cfg.healthcheck_host, cfg.ping_timeout_seconds):
            return True, ip_iface, mode
        if cfg.healthcheck_fallback_host and ping_via_interface(
            ip_iface, cfg.healthcheck_fallback_host, cfg.ping_timeout_seconds
        ):
            return True, ip_iface, mode

    first_iface = candidates[0][0] if candidates else None
    first_mode = candidates[0][1] if candidates else None
    return False, first_iface, first_mode


def _refresh_device_state(device_name: str) -> tuple[str, str]:
    for dev in list_nm_devices():
        if dev["device"] == device_name:
            con = dev["connection"]
            return dev["state"].split(" ", 1)[0].strip(), ("" if con in ("", "--") else con)
    return "unknown", ""


def _find_fallback_wwan_iface() -> str | None:
    for prefix in ("wwan", "ppp", "usb"):
        for path in sorted(Path("/sys/class/net").glob(f"{prefix}*")):
            if get_iface_ipv4(path.name):
                return path.name
    return None


def send_wifi_keepalive(cfg: BridgeConfig) -> None:
    """Send a gentle gateway ping only when wlan0 is connected to a client hotspot."""
    if is_portal_connecting(cfg):
        return

    state, con_name = get_wifi_device_state(cfg.wifi_interface)
    if not state.startswith("connected") or not con_name or con_name == cfg.ap_con_name:
        return

    ensure_wifi_powersave_off(cfg.wifi_interface)
    gateway = get_nm_property(["nmcli", "-g", "IP4.GATEWAY", "dev", "show", cfg.wifi_interface])
    if not gateway:
        route = run_cmd(["ip", "-4", "route", "show", "default", "dev", cfg.wifi_interface], timeout=5)
        tokens = route.stdout.split()
        if "via" in tokens:
            idx = tokens.index("via")
            if idx + 1 < len(tokens):
                gateway = tokens[idx + 1]

    if gateway and gateway != "--":
        run_cmd(["ping", "-I", cfg.wifi_interface, "-c", "1", "-W", "2", gateway], timeout=5)


def get_tailscale_ip() -> str | None:
    """Return the host Tailscale IPv4 address if available."""
    res = run_cmd(["tailscale", "ip", "-4"], timeout=5)
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        ip = line.strip()
        if ip:
            return ip
    return None


def publish_status(
    cfg: BridgeConfig,
    mode: str,
    lte_online: bool,
    lte_iface: str | None,
    lte_mode: str | None,
    offline_seconds: float,
) -> None:
    """Write live state machine status for wifi_portal.py /status endpoint."""
    wifi_state, wifi_con = get_wifi_device_state(cfg.wifi_interface)
    atomic_write_json(
        cfg.status_file,
        {
            "mode": mode,
            "lte_online": lte_online,
            "lte_interface": lte_iface,
            "lte_mode": lte_mode,
            "lte_offline_seconds": round(offline_seconds, 1),
            "wifi_state": wifi_state,
            "wifi_connection": wifi_con or None,
            "ap_active": is_connection_active(cfg.ap_con_name),
            "portal_connecting": is_portal_connecting(cfg),
            "tailscale_ip": get_tailscale_ip(),
            "updated_at": time.time(),
        },
    )


class UplinkManager:
    """Coordinates LTE primary monitoring and Wi-Fi captive portal failover."""

    def __init__(self, cfg: BridgeConfig) -> None:
        self.cfg = cfg
        self.stop_event = threading.Event()
        self.lte_offline_since: float | None = None

    def stop(self, *_args: Any) -> None:
        log.info("Received shutdown signal; stopping uplink manager")
        self.stop_event.set()

    def run(self) -> int:
        Path(self.cfg.state_dir).mkdir(parents=True, exist_ok=True)
        disable_client_wifi_autoconnect(self.cfg.ap_con_name)
        ensure_wifi_powersave_off(self.cfg.wifi_interface)
        apply_udp_gro_optimization(self.cfg.eth_interface)

        lte_online, lte_iface, lte_mode = self._boot_wait_for_lte()

        if lte_online:
            log.info("Boot check passed: LTE online via %s (%s)", lte_iface, lte_mode)
            teardown_fallback_wifi(self.cfg)
            publish_status(self.cfg, "lte_online", True, lte_iface, lte_mode, 0.0)
        else:
            log.warning(
                "No LTE connectivity after %ds boot window; evaluating Wi-Fi fallback",
                self.cfg.lte_boot_wait_seconds,
            )
            self.lte_offline_since = time.monotonic() - self.cfg.lte_failover_seconds
            self._handle_lte_offline(lte_iface, lte_mode)

        while not self.stop_event.wait(self.cfg.monitor_interval_seconds):
            self._tick()

        return 0

    def _boot_wait_for_lte(self) -> tuple[bool, str | None, str | None]:
        log.info("Waiting up to %ds for EG800AK-CN LTE uplink...", self.cfg.lte_boot_wait_seconds)
        publish_status(self.cfg, "boot", False, None, None, 0.0)
        deadline = time.monotonic() + self.cfg.lte_boot_wait_seconds
        last_iface: str | None = None
        last_mode: str | None = None

        while not self.stop_event.is_set():
            online, iface, mode = discover_and_check_lte(self.cfg)
            last_iface, last_mode = iface, mode
            if online:
                return True, iface, mode
            if time.monotonic() >= deadline:
                break
            self.stop_event.wait(2)

        return False, last_iface, last_mode

    def _tick(self) -> None:
        lte_online, lte_iface, lte_mode = discover_and_check_lte(self.cfg)

        if lte_online:
            if self.lte_offline_since is not None:
                log.info("LTE connectivity restored on %s (%s)", lte_iface, lte_mode)
            self.lte_offline_since = None

            wifi_state, wifi_con = get_wifi_device_state(self.cfg.wifi_interface)
            if is_connection_active(self.cfg.ap_con_name) or wifi_state.startswith(("connected", "connecting")):
                log.info("Recovery: tearing down fallback Wi-Fi (%s) to prioritize LTE", wifi_con or self.cfg.ap_con_name)
                teardown_fallback_wifi(self.cfg)

            publish_status(self.cfg, "lte_online", True, lte_iface, lte_mode, 0.0)
            return

        self._handle_lte_offline(lte_iface, lte_mode)

    def _handle_lte_offline(self, lte_iface: str | None, lte_mode: str | None) -> None:
        if self.lte_offline_since is None:
            self.lte_offline_since = time.monotonic()
            log.warning("LTE healthcheck failed (iface=%s, mode=%s); starting failover timer", lte_iface, lte_mode)

        offline_elapsed = time.monotonic() - self.lte_offline_since

        if is_portal_connecting(self.cfg):
            log.info("Portal Wi-Fi connection attempt in progress; skipping AP/keep-alive actions")
            publish_status(self.cfg, "portal_connecting", False, lte_iface, lte_mode, offline_elapsed)
            return

        wifi_state, wifi_con = get_wifi_device_state(self.cfg.wifi_interface)
        if wifi_state.startswith("connected") and wifi_con and wifi_con != self.cfg.ap_con_name:
            apply_udp_gro_optimization(self.cfg.wifi_interface)
            send_wifi_keepalive(self.cfg)
            publish_status(self.cfg, "wifi_client_failover", False, lte_iface, lte_mode, offline_elapsed)
            return

        if is_connection_active(self.cfg.ap_con_name):
            ensure_wifi_powersave_off(self.cfg.wifi_interface)
            ensure_portal_service_running()
            publish_status(self.cfg, "ap_fallback", False, lte_iface, lte_mode, offline_elapsed)
            return

        if offline_elapsed >= self.cfg.lte_failover_seconds:
            log.warning("LTE offline for %.0fs (>= %ds); activating fallback AP", offline_elapsed, self.cfg.lte_failover_seconds)
            activate_ap(self.cfg)
            publish_status(self.cfg, "ap_fallback", False, lte_iface, lte_mode, offline_elapsed)
        else:
            remaining = max(0.0, self.cfg.lte_failover_seconds - offline_elapsed)
            log.info("LTE offline for %.0fs; fallback AP in %.0fs if unrecovered", offline_elapsed, remaining)
            publish_status(self.cfg, "lte_degraded", False, lte_iface, lte_mode, offline_elapsed)


def main() -> int:
    cfg = load_config()
    manager = UplinkManager(cfg)
    signal.signal(signal.SIGTERM, manager.stop)
    signal.signal(signal.SIGINT, manager.stop)
    return manager.run()


if __name__ == "__main__":
    sys.exit(main())
