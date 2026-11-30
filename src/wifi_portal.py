#!/usr/bin/env python3
"""Raspberry Pi 4B Wi-Fi Captive Portal & Health Endpoint.

Serves a mobile-first captive portal on 0.0.0.0:80 for field failover onto
iPhone/Android Personal Hotspots and exposes a /status JSON health endpoint.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, redirect, render_template_string, request

import uplink_manager as um


log = logging.getLogger("wifi-portal")

RESERVED_PROFILE_NAMES = frozenset({"lo"})

PORTAL_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>{{ cfg.pi_hostname }} Reader Bridge &middot; Wi-Fi Setup</title>
  <style>
    :root {
      --bg: #f1f5f9;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --accent: #2563eb;
      --accent-hover: #1d4ed8;
      --ok-bg: #dcfce7;
      --ok-fg: #166534;
      --warn-bg: #fef3c7;
      --warn-fg: #92400e;
      --err-bg: #fee2e2;
      --err-fg: #991b1b;
      --info-bg: #dbeafe;
      --info-fg: #1e40af;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .wrap {
      max-width: 520px;
      margin: 8px auto 32px;
    }
    .card {
      background: var(--card);
      border-radius: 16px;
      padding: 20px;
      box-shadow: 0 10px 28px rgba(15, 23, 42, 0.08);
      border: 1px solid rgba(226, 232, 240, 0.8);
      margin-bottom: 16px;
    }
    .header {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 12px;
      margin-bottom: 14px;
    }
    h1 {
      font-size: 1.2rem;
      margin: 0 0 4px;
      letter-spacing: -0.01em;
    }
    .subtitle {
      font-size: 0.86rem;
      color: var(--muted);
      margin: 0;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 600;
      white-space: nowrap;
    }
    .badge-ok { background: var(--ok-bg); color: var(--ok-fg); }
    .badge-warn { background: var(--warn-bg); color: var(--warn-fg); }
    .badge-err { background: var(--err-bg); color: var(--err-fg); }
    .badge-info { background: var(--info-bg); color: var(--info-fg); }
    .dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: currentColor;
    }
    .status-grid {
      display: grid;
      grid-template-columns: 1fr;
      gap: 10px;
      margin-top: 12px;
    }
    .status-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 10px 12px;
      border-radius: 12px;
      background: #f8fafc;
      border: 1px solid var(--border);
      gap: 8px;
    }
    .status-label {
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--text);
    }
    .status-detail {
      font-size: 0.78rem;
      color: var(--muted);
      text-align: right;
      word-break: break-word;
    }
    .alert {
      border-radius: 12px;
      padding: 12px 14px;
      font-size: 0.88rem;
      margin-bottom: 14px;
      border: 1px solid transparent;
    }
    .alert-err { background: var(--err-bg); color: var(--err-fg); border-color: #fecaca; }
    .alert-ok { background: var(--ok-bg); color: var(--ok-fg); border-color: #bbf7d0; }
    .alert-info { background: var(--info-bg); color: var(--info-fg); border-color: #bfdbfe; }
    label {
      display: block;
      font-size: 0.85rem;
      font-weight: 600;
      margin: 14px 0 6px;
    }
    select, input[type="text"], input[type="password"] {
      width: 100%;
      padding: 11px 12px;
      border-radius: 11px;
      border: 1px solid #cbd5e1;
      font-size: 1rem;
      background: #fff;
      color: var(--text);
      outline: none;
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }
    select:focus, input:focus {
      border-color: var(--accent);
      box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.15);
    }
    .pw-wrap {
      position: relative;
      display: flex;
      align-items: center;
    }
    .pw-wrap input {
      padding-right: 68px;
    }
    .pw-toggle {
      position: absolute;
      right: 8px;
      background: #f1f5f9;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 5px 10px;
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--text);
      cursor: pointer;
    }
    .hint {
      font-size: 0.78rem;
      color: var(--muted);
      margin-top: 5px;
    }
    .btn-row {
      display: flex;
      gap: 10px;
      margin-top: 18px;
    }
    .btn {
      flex: 1;
      padding: 12px 16px;
      border-radius: 12px;
      border: none;
      font-size: 0.96rem;
      font-weight: 600;
      cursor: pointer;
      text-align: center;
      text-decoration: none;
    }
    .btn-primary {
      background: var(--accent);
      color: #fff;
      box-shadow: 0 4px 12px rgba(37, 99, 235, 0.25);
    }
    .btn-primary:hover { background: var(--accent-hover); }
    .btn-secondary {
      flex: 0 0 auto;
      background: #f1f5f9;
      color: var(--text);
      border: 1px solid var(--border);
    }
    .tip-box {
      background: #f8fafc;
      border-radius: 12px;
      padding: 12px 14px;
      border: 1px solid var(--border);
      font-size: 0.83rem;
      color: #334155;
    }
    .tip-box strong { color: var(--text); }
    .footer-links {
      text-align: center;
      font-size: 0.78rem;
      color: var(--muted);
    }
    .footer-links a { color: var(--accent); text-decoration: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <div class="header">
        <div>
          <h1>{{ cfg.pi_hostname }} Reader Bridge</h1>
          <p class="subtitle">Failover Setup Portal ({{ cfg.ap_ssid }})</p>
        </div>
        {% if status.lte.online %}
          <span class="badge badge-ok"><span class="dot"></span>LTE Online</span>
        {% elif status.wifi.ap_active %}
          <span class="badge badge-warn"><span class="dot"></span>AP Fallback</span>
        {% elif status.wifi.state == 'connected' %}
          <span class="badge badge-info"><span class="dot"></span>Hotspot Active</span>
        {% else %}
          <span class="badge badge-err"><span class="dot"></span>Uplink Offline</span>
        {% endif %}
      </div>

      <div class="status-grid">
        <div class="status-row">
          <div>
            <div class="status-label">EG800AK-CN LTE</div>
            <div class="status-detail" style="text-align:left;">
              {% if status.lte.online %}
                {{ status.lte.interface }} ({{ status.lte.mode or 'lte' }}) &middot; {{ status.lte.ip or 'DHCP' }}
              {% elif status.lte.interface %}
                Detected ({{ status.lte.interface }}) &middot; No data
              {% else %}
                Not detected / Offline
              {% endif %}
            </div>
          </div>
          {% if status.lte.online %}
            <span class="badge badge-ok">Primary</span>
          {% else %}
            <span class="badge badge-err">Offline</span>
          {% endif %}
        </div>

        <div class="status-row">
          <div>
            <div class="status-label">Reader LAN ({{ status.eth0.interface }})</div>
            <div class="status-detail" style="text-align:left;">
              {{ status.eth0.ip or cfg.eth_static_ip }} &middot; Routes: {{ cfg.tailscale_routes }}
            </div>
          </div>
          {% if status.eth0.link_up %}
            <span class="badge badge-ok">Link Up</span>
          {% else %}
            <span class="badge badge-warn">No Carrier</span>
          {% endif %}
        </div>

        <div class="status-row">
          <div>
            <div class="status-label">Tailscale Tunnel</div>
            <div class="status-detail" style="text-align:left;">
              {{ status.tailscale.ip or 'Not connected' }}
              {% if status.tailscale.backend_state %}
                ({{ status.tailscale.backend_state }})
              {% endif %}
            </div>
          </div>
          {% if status.tailscale.online %}
            <span class="badge badge-ok">Connected</span>
          {% else %}
            <span class="badge badge-warn">Waiting</span>
          {% endif %}
        </div>
      </div>
    </div>

    <div class="card">
      <h1 style="font-size:1.08rem;margin-bottom:4px;">Connect to Field Wi-Fi Hotspot</h1>
      <p class="subtitle">Use your phone's Personal Hotspot when LTE cellular signal is unavailable.</p>

      {% if error_msg %}
        <div class="alert alert-err" style="margin-top:12px;">{{ error_msg }}</div>
      {% endif %}

      {% if status.portal_connecting %}
        <div class="alert alert-info" style="margin-top:12px;">
          A Wi-Fi connection attempt is currently in progress. Please wait up to 60 seconds.
        </div>
      {% elif last_result and not last_result.success %}
        <div class="alert alert-err" style="margin-top:12px;">
          Last attempt to join <strong>{{ last_result.ssid }}</strong> failed:
          {{ last_result.error or 'Timed out waiting for hotspot.' }}
        </div>
      {% elif last_result and last_result.success %}
        <div class="alert alert-ok" style="margin-top:12px;">
          Last connected to <strong>{{ last_result.ssid }}</strong> ({{ last_result.ip or 'connected' }}).
        </div>
      {% endif %}

      <form method="post" action="/connect" autocomplete="off">
        <label for="ssid_select">Scanned Wi-Fi Networks{% if scan_cached %} (cached before AP start){% endif %}</label>
        <select id="ssid_select" name="ssid_select">
          <option value="">-- Select a scanned network or type below --</option>
          {% for net in networks %}
            <option value="{{ net.ssid }}">{{ net.ssid }} ({{ net.signal }}% &middot; {{ net.security }})</option>
          {% endfor %}
        </select>

        <label for="ssid_manual">Network Name (SSID)</label>
        <input id="ssid_manual" name="ssid_manual" type="text" maxlength="32"
               placeholder="e.g. iPhone Hotspot Name" value="{{ prefill_ssid or '' }}">
        <div class="hint">
          iPhone hotspots often stay hidden until you open <strong>Settings &rarr; Personal Hotspot</strong>.
          Typing the SSID manually works even if it is not yet in the list.
        </div>

        <label for="password">Wi-Fi Password (WPA2)</label>
        <div class="pw-wrap">
          <input id="password" name="password" type="password" maxlength="64"
                 placeholder="Leave blank only for open Wi-Fi">
          <button type="button" class="pw-toggle" onclick="togglePw()">Show</button>
        </div>

        <div class="btn-row">
          <button type="submit" class="btn btn-primary">Connect to Hotspot</button>
          <a href="/?rescan=1" class="btn btn-secondary">Refresh</a>
        </div>
      </form>
    </div>

    <div class="tip-box">
      <strong>iPhone Field Tip:</strong> After tapping <em>Connect to Hotspot</em>, disable Wi-Fi (or leave
      <code>{{ cfg.ap_ssid }}</code>), open <strong>Settings &rarr; Personal Hotspot</strong>, enable
      <strong>Allow Others to Join</strong> + <strong>Maximize Compatibility</strong>, and stay on that screen for 30&ndash;60 seconds.
    </div>

    <p class="footer-links">
      <a href="/status">JSON Health (/status)</a>
    </p>
  </div>

  <script>
    (function () {
      var sel = document.getElementById("ssid_select");
      var inp = document.getElementById("ssid_manual");
      if (sel && inp) {
        sel.addEventListener("change", function () {
          if (sel.value) { inp.value = sel.value; }
        });
      }
    })();
    function togglePw() {
      var pw = document.getElementById("password");
      var btn = document.querySelector(".pw-toggle");
      if (!pw || !btn) return;
      if (pw.type === "password") {
        pw.type = "text";
        btn.textContent = "Hide";
      } else {
        pw.type = "password";
        btn.textContent = "Show";
      }
    }
  </script>
</body>
</html>
"""

PORTAL_CONNECTING_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>Connecting to {{ ssid }}</title>
  <style>
    body {
      margin: 0;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: #f1f5f9;
      color: #0f172a;
      line-height: 1.55;
    }
    .card {
      max-width: 520px;
      margin: 16px auto;
      background: #fff;
      border-radius: 16px;
      padding: 22px;
      box-shadow: 0 10px 28px rgba(15, 23, 42, 0.08);
      border: 1px solid #e2e8f0;
    }
    h1 { font-size: 1.2rem; margin: 0 0 8px; }
    p { font-size: 0.94rem; color: #334155; margin: 0 0 12px; }
    .pill {
      display: inline-block;
      background: #dbeafe;
      color: #1e40af;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.8rem;
      font-weight: 600;
      margin-bottom: 12px;
    }
    ol {
      margin: 8px 0 14px;
      padding-left: 20px;
      color: #1e293b;
      font-size: 0.92rem;
    }
    li { margin-bottom: 8px; }
    .note {
      background: #fef3c7;
      color: #92400e;
      border-radius: 12px;
      padding: 12px 14px;
      font-size: 0.86rem;
      border: 1px solid #fde68a;
    }
  </style>
</head>
<body>
  <div class="card">
    <span class="pill">Applying Wi-Fi Configuration</span>
    <h1>Connecting {{ cfg.pi_hostname }} to &ldquo;{{ ssid }}&rdquo;</h1>
    <p>
      The setup hotspot <strong>{{ cfg.ap_ssid }}</strong> will turn off in ~2 seconds while the Raspberry Pi
      retries connecting to your hotspot for up to {{ cfg.wifi_connect_timeout_seconds }} seconds.
    </p>

    <strong>Next Steps for iPhone Personal Hotspot:</strong>
    <ol>
      <li>Disconnect from <strong>{{ cfg.ap_ssid }}</strong> (or wait for it to disappear automatically) and turn off your iPhone's Wi-Fi if it tries to stay on local Wi-Fi.</li>
      <li>Open <strong>Settings &rarr; Personal Hotspot</strong> on your iPhone.</li>
      <li>Turn <strong>Allow Others to Join</strong> <strong>ON</strong>.</li>
      <li>On iPhone 12 or newer, turn <strong>Maximize Compatibility</strong> <strong>ON</strong> for reliable 2.4 GHz discovery.</li>
      <li><strong>Keep the Personal Hotspot settings screen open</strong> for 30&ndash;60 seconds until the blue status bar / hotspot indicator shows 1 connection.</li>
    </ol>

    <div class="note">
      <strong>Automatic Recovery:</strong> If the Pi cannot reach <strong>{{ ssid }}</strong> within
      {{ cfg.wifi_connect_timeout_seconds }} seconds (or if cellular LTE is not restored),
      <strong>{{ cfg.ap_ssid }}</strong> will automatically come back up so you can retry.
    </div>
  </div>
</body>
</html>
"""


def get_eth_status(cfg: um.BridgeConfig) -> dict[str, Any]:
    """Read local reader Ethernet interface status without touching reader TCP ports."""
    iface = cfg.eth_interface
    sys_net = Path(f"/sys/class/net/{iface}")
    link_up = False
    operstate = "missing"
    if sys_net.exists():
        try:
            operstate = (sys_net / "operstate").read_text(encoding="utf-8").strip()
        except OSError:
            operstate = "unknown"
        try:
            carrier = (sys_net / "carrier").read_text(encoding="utf-8").strip()
            link_up = carrier == "1"
        except OSError:
            link_up = operstate == "up"

    ip_cidr = None
    res = um.run_cmd(["ip", "-4", "-o", "addr", "show", "dev", iface], timeout=5)
    if res.returncode == 0:
        for tok in res.stdout.split():
            if "/" in tok and tok.count(".") == 3:
                ip_cidr = tok
                break

    never_default = um.get_nm_property(["nmcli", "-g", "ipv4.never-default", "con", "show", "id", cfg.eth_con_name])
    return {
        "interface": iface,
        "link_up": link_up,
        "operstate": operstate,
        "ip": ip_cidr,
        "never_default": never_default.lower() == "yes" if never_default else None,
        "reader_ips": [ip.strip() for ip in cfg.reader_ips.split(",") if ip.strip()],
        "reader_port": cfg.reader_port,
    }


def get_tailscale_status(cfg: um.BridgeConfig) -> dict[str, Any]:
    """Query Tailscale backend state, IPv4 address, and advertised routes."""
    routes = [r.strip() for r in cfg.tailscale_routes.split(",") if r.strip()]
    res = um.run_cmd(["tailscale", "status", "--json"], timeout=5)
    if res.returncode == 0 and res.stdout.strip():
        try:
            data = json.loads(res.stdout)
            backend_state = data.get("BackendState") or "Unknown"
            self_info = data.get("Self") or {}
            ips = self_info.get("TailscaleIPs") or []
            ipv4 = next((ip for ip in ips if ":" not in ip), None)
            return {
                "online": backend_state == "Running" and bool(ipv4),
                "backend_state": backend_state,
                "ip": ipv4,
                "advertised_routes": routes,
            }
        except (ValueError, TypeError):
            pass

    ipv4 = um.get_tailscale_ip()
    return {
        "online": bool(ipv4),
        "backend_state": "Running" if ipv4 else "Unavailable",
        "ip": ipv4,
        "advertised_routes": routes,
    }


def read_json_file(path: Path) -> dict[str, Any] | None:
    """Safely read a JSON file if it exists and is valid."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def get_lte_summary(cfg: um.BridgeConfig) -> dict[str, Any]:
    """Return latest LTE status from uplink_manager state file or NM inspection."""
    state_data = read_json_file(cfg.status_file)
    if state_data and (time.time() - float(state_data.get("updated_at", 0.0))) <= 45:
        iface = state_data.get("lte_interface")
        return {
            "online": bool(state_data.get("lte_online")),
            "interface": iface,
            "mode": state_data.get("lte_mode"),
            "ip": um.get_iface_ipv4(iface) if iface else None,
            "offline_seconds": state_data.get("lte_offline_seconds", 0.0),
        }

    # Fallback when uplink_manager state file is stale or absent.
    for dev in um.list_nm_devices():
        if dev["type"] == "ethernet" and um.is_usb_ethernet_lte_iface(dev["device"], cfg.eth_interface):
            ip = um.get_iface_ipv4(dev["device"])
            return {
                "online": dev["state"].startswith("connected") and bool(ip),
                "interface": dev["device"],
                "mode": "usb-ethernet",
                "ip": ip,
                "offline_seconds": 0.0,
            }
        if dev["type"] == "gsm":
            ip_iface = um.get_nm_property(["nmcli", "-g", "GENERAL.IP-IFACE", "dev", "show", dev["device"]])
            ip = um.get_iface_ipv4(ip_iface) if ip_iface else None
            return {
                "online": dev["state"].startswith("connected") and bool(ip),
                "interface": ip_iface or dev["device"],
                "mode": "modemmanager-gsm",
                "ip": ip,
                "offline_seconds": 0.0,
            }

    return {"online": False, "interface": None, "mode": None, "ip": None, "offline_seconds": 0.0}


def build_status_payload(cfg: um.BridgeConfig) -> dict[str, Any]:
    """Assemble full diagnostic payload for /status and the web UI."""
    wifi_state, wifi_con = um.get_wifi_device_state(cfg.wifi_interface)
    ap_active = um.is_connection_active(cfg.ap_con_name)
    state_data = read_json_file(cfg.status_file) or {}
    return {
        "ok": True,
        "hostname": cfg.pi_hostname,
        "ap_ssid": cfg.ap_ssid,
        "uplink_state": state_data.get("mode", "unknown"),
        "portal_connecting": um.is_portal_connecting(cfg),
        "lte": get_lte_summary(cfg),
        "eth0": get_eth_status(cfg),
        "wifi": {
            "interface": cfg.wifi_interface,
            "state": wifi_state.split(" ", 1)[0],
            "connection": wifi_con or None,
            "ap_active": ap_active,
            "ip": um.get_iface_ipv4(cfg.wifi_interface),
        },
        "tailscale": get_tailscale_status(cfg),
        "last_connect_result": read_json_file(cfg.connect_result_file),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def scan_wifi_networks(cfg: um.BridgeConfig, force_rescan: bool = False) -> tuple[list[dict[str, Any]], bool]:
    """Return available Wi-Fi networks merged with pre-AP scan cache."""
    ap_active = um.is_connection_active(cfg.ap_con_name)
    if force_rescan and not ap_active and not um.is_portal_connecting(cfg):
        um.init_wifi_radio(cfg)
        um.run_cmd(["nmcli", "dev", "wifi", "rescan", "ifname", cfg.wifi_interface], timeout=10)
        time.sleep(1.5)

    by_ssid: dict[str, dict[str, Any]] = {}
    from_cache = False

    res = um.run_cmd(
        ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "ifname", cfg.wifi_interface],
        timeout=8,
    )
    if res.returncode == 0:
        for line in res.stdout.splitlines():
            parts = um.split_nmcli_terse(line)
            if len(parts) < 3:
                continue
            ssid = parts[0].strip()
            if not ssid or ssid == cfg.ap_ssid:
                continue
            try:
                sig = int(parts[1])
            except ValueError:
                sig = 0
            sec = parts[2].strip() or "Open"
            prev = by_ssid.get(ssid)
            if prev is None or sig > prev["signal"]:
                by_ssid[ssid] = {"ssid": ssid, "signal": sig, "security": sec}

    if not by_ssid:
        cached = read_json_file(cfg.scan_cache_file)
        if cached and isinstance(cached.get("networks"), list):
            from_cache = True
            for item in cached["networks"]:
                if isinstance(item, dict) and item.get("ssid") and item["ssid"] != cfg.ap_ssid:
                    by_ssid[item["ssid"]] = {
                        "ssid": str(item["ssid"]),
                        "signal": int(item.get("signal", 0)),
                        "security": str(item.get("security") or "Open"),
                    }

    networks = sorted(by_ssid.values(), key=lambda x: x["signal"], reverse=True)
    return networks, from_cache


def validate_wifi_submission(cfg: um.BridgeConfig, ssid: str, password: str) -> str | None:
    """Validate submitted SSID and optional WPA2 passphrase."""
    if not ssid:
        return "Please select or type a Wi-Fi network name (SSID)."
    if any(ch in ssid for ch in ("\n", "\r", "\x00")):
        return "Network name (SSID) contains invalid control characters."
    if len(ssid.encode("utf-8")) > 32:
        return "Network name (SSID) cannot exceed 32 bytes."

    forbidden = RESERVED_PROFILE_NAMES | {
        cfg.ap_ssid,
        cfg.ap_con_name,
        cfg.eth_con_name,
        cfg.lte_usb_con_name,
        cfg.lte_gsm_con_name,
    }
    if ssid in forbidden:
        return f"'{ssid}' is a reserved bridge connection name."

    if password:
        if any(ch in password for ch in ("\n", "\r", "\x00")):
            return "Password contains invalid control characters."
        if len(password) < 8 or len(password) > 64:
            return "WPA2 Wi-Fi password must be between 8 and 64 characters (or leave blank for an open network)."

    return None


def acquire_connecting_lock(cfg: um.BridgeConfig, ssid: str) -> bool:
    """Atomically create connecting.lock so uplink_manager defers during Wi-Fi transition."""
    um.is_portal_connecting(cfg)  # Clears any stale lock before O_EXCL creation.
    Path(cfg.state_dir).mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"pid": os.getpid(), "started_at": time.time(), "ssid": ssid})
    try:
        fd = os.open(str(cfg.lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        return True
    except FileExistsError:
        return False
    except OSError as exc:
        log.warning("Could not create connecting lock: %s", exc)
        return False


def release_connecting_lock(cfg: um.BridgeConfig) -> None:
    """Remove connecting.lock when Wi-Fi switch finishes."""
    cfg.lock_file.unlink(missing_ok=True)


def delete_existing_wifi_profiles(cfg: um.BridgeConfig, ssid: str) -> None:
    """Delete any existing client Wi-Fi profiles matching ssid (preserving pi-setup-ap)."""
    res = um.run_cmd(["nmcli", "-t", "-f", "UUID,NAME,TYPE", "con", "show"], timeout=10)
    if res.returncode != 0:
        return

    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = um.split_nmcli_terse(line)
        if len(parts) < 3:
            continue
        uuid, name, con_type = parts[0], parts[1], parts[2]
        if con_type != "802-11-wireless" or name == cfg.ap_con_name:
            continue

        profile_ssid = um.get_nm_property(["nmcli", "-g", "802-11-wireless.ssid", "con", "show", "uuid", uuid])
        if name == ssid or profile_ssid == ssid:
            log.info("Deleting existing Wi-Fi profile %r (%s)", name, uuid)
            um.run_cmd(["nmcli", "con", "delete", "uuid", uuid], timeout=10)


def create_explicit_wifi_profile(cfg: um.BridgeConfig, ssid: str, password: str) -> tuple[str | None, str]:
    """Create a fresh NM Wi-Fi profile with explicit WPA2 settings and autoconnect=no."""
    cmd = [
        "nmcli", "con", "add",
        "type", "wifi",
        "ifname", cfg.wifi_interface,
        "con-name", ssid,
        "ssid", ssid,
        "connection.autoconnect", "no",
        "ipv4.route-metric", str(cfg.wifi_route_metric),
        "ipv6.route-metric", str(cfg.wifi_route_metric),
    ]
    if password:
        cmd.extend([
            "802-11-wireless-security.key-mgmt", "wpa-psk",
            "802-11-wireless-security.psk", password,
        ])

    res = um.run_cmd(cmd, timeout=12)
    if res.returncode != 0:
        err = res.stderr.strip() or res.stdout.strip() or "Failed creating NetworkManager Wi-Fi profile."
        return None, err

    list_res = um.run_cmd(["nmcli", "-t", "-f", "UUID,NAME,TYPE", "con", "show"], timeout=8)
    for line in list_res.stdout.splitlines():
        parts = um.split_nmcli_terse(line)
        if len(parts) >= 3 and parts[1] == ssid and parts[2] == "802-11-wireless":
            return parts[0], ""
    return None, ""


def wait_for_wlan_disconnected(cfg: um.BridgeConfig, timeout_s: int = 15) -> None:
    """Wait briefly after tearing down pi-setup-ap until wlan0 reaches disconnected."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        state, _ = um.get_wifi_device_state(cfg.wifi_interface)
        if state.split(" ", 1)[0] == "disconnected":
            return
        time.sleep(0.5)


def connect_worker(cfg: um.BridgeConfig, ssid: str, password: str) -> None:
    """Switch wlan0 from pi-setup-ap to the submitted hotspot, retrying up to 60s."""
    last_error = "Timed out waiting for hotspot."
    try:
        # Allow HTTP response to complete over the setup AP before tearing it down.
        time.sleep(2.0)

        if not um.init_wifi_radio(cfg):
            raise RuntimeError("Wi-Fi radio did not initialize within timeout.")

        if um.is_connection_active(cfg.ap_con_name):
            log.info("Bringing down %s to connect to %r", cfg.ap_con_name, ssid)
            um.run_cmd(["nmcli", "con", "down", cfg.ap_con_name], timeout=15)
            wait_for_wlan_disconnected(cfg, timeout_s=15)

        delete_existing_wifi_profiles(cfg, ssid)
        uuid, create_err = create_explicit_wifi_profile(cfg, ssid, password)
        if create_err:
            raise RuntimeError(create_err)

        um.run_cmd(["nmcli", "dev", "wifi", "rescan", "ifname", cfg.wifi_interface], timeout=10)
        time.sleep(2.0)

        target_ref = ["uuid", uuid] if uuid else ["id", ssid]
        deadline = time.monotonic() + cfg.wifi_connect_timeout_seconds
        attempt = 0

        while time.monotonic() < deadline:
            attempt += 1
            log.info("Attempt %d connecting %s to %r", attempt, cfg.wifi_interface, ssid)
            up = um.run_cmd(["nmcli", "--wait", "15", "con", "up", *target_ref], timeout=20)
            wifi_state, wifi_con = um.get_wifi_device_state(cfg.wifi_interface)
            wifi_ip = um.get_iface_ipv4(cfg.wifi_interface)

            if up.returncode == 0 and wifi_state.startswith("connected") and wifi_con == ssid:
                um.ensure_wifi_powersave_off(cfg.wifi_interface)
                um.apply_udp_gro_optimization(cfg.wifi_interface)
                log.info("Successfully connected %s to %r (IP=%s)", cfg.wifi_interface, ssid, wifi_ip)
                um.atomic_write_json(
                    cfg.connect_result_file,
                    {
                        "success": True,
                        "ssid": ssid,
                        "ip": wifi_ip,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    },
                )
                return

            last_error = up.stderr.strip() or up.stdout.strip() or f"nmcli exited with status {up.returncode}"
            if time.monotonic() >= deadline:
                break

            if attempt % 2 == 1:
                um.run_cmd(["nmcli", "dev", "wifi", "rescan", "ifname", cfg.wifi_interface], timeout=10)
            time.sleep(3.0)

        # Connection did not succeed within 60s; clean up and restore setup AP if LTE is offline.
        um.run_cmd(["nmcli", "dev", "disconnect", cfg.wifi_interface], timeout=10)
        if uuid:
            um.run_cmd(["nmcli", "con", "modify", "uuid", uuid, "connection.autoconnect", "no"], timeout=8)
        raise RuntimeError(last_error)

    except Exception as exc:
        log.warning("Wi-Fi connection to %r failed: %s", ssid, exc)
        um.atomic_write_json(
            cfg.connect_result_file,
            {
                "success": False,
                "ssid": ssid,
                "error": str(exc),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
        lte_online, _, _ = um.discover_and_check_lte(cfg)
        if not lte_online:
            log.info("Restoring %s after failed Wi-Fi attempt", cfg.ap_con_name)
            if um.init_wifi_radio(cfg):
                um.run_cmd(["nmcli", "--wait", "20", "con", "up", cfg.ap_con_name], timeout=25)
                um.ensure_wifi_powersave_off(cfg.wifi_interface)
    finally:
        release_connecting_lock(cfg)


def create_app(cfg: um.BridgeConfig | None = None) -> Flask:
    """Create and configure the Flask captive portal application."""
    config = cfg or um.load_config()
    app = Flask(__name__)

    @app.get("/")
    def index() -> Response | str:
        force_rescan = request.args.get("rescan") == "1"
        networks, scan_cached = scan_wifi_networks(config, force_rescan=force_rescan)
        status = build_status_payload(config)
        return render_template_string(
            PORTAL_INDEX_HTML,
            cfg=config,
            status=status,
            networks=networks,
            scan_cached=scan_cached,
            last_result=status.get("last_connect_result"),
            error_msg=None,
            prefill_ssid="",
        )

    @app.get("/status")
    def status_endpoint() -> Response:
        return jsonify(build_status_payload(config))

    @app.post("/connect")
    def connect() -> tuple[str, int] | str:
        manual_ssid = (request.form.get("ssid_manual") or "").strip()
        selected_ssid = (request.form.get("ssid_select") or "").strip()
        ssid = manual_ssid or selected_ssid
        password = request.form.get("password") or ""

        validation_error = validate_wifi_submission(config, ssid, password)
        if validation_error:
            networks, scan_cached = scan_wifi_networks(config, force_rescan=False)
            status = build_status_payload(config)
            html = render_template_string(
                PORTAL_INDEX_HTML,
                cfg=config,
                status=status,
                networks=networks,
                scan_cached=scan_cached,
                last_result=status.get("last_connect_result"),
                error_msg=validation_error,
                prefill_ssid=ssid,
            )
            return html, 400

        if not acquire_connecting_lock(config, ssid):
            networks, scan_cached = scan_wifi_networks(config, force_rescan=False)
            status = build_status_payload(config)
            html = render_template_string(
                PORTAL_INDEX_HTML,
                cfg=config,
                status=status,
                networks=networks,
                scan_cached=scan_cached,
                last_result=status.get("last_connect_result"),
                error_msg="Another Wi-Fi connection attempt is already running. Please wait up to 60 seconds.",
                prefill_ssid=ssid,
            )
            return html, 409

        worker = threading.Thread(
            target=connect_worker,
            args=(config, ssid, password),
            daemon=True,
        )
        worker.start()

        return render_template_string(PORTAL_CONNECTING_HTML, cfg=config, ssid=ssid)

    # Captive portal detection endpoints for iOS, macOS, Android, Windows, and Firefox.
    @app.get("/hotspot-detect.html")
    @app.get("/library/test/success.html")
    @app.get("/generate_204")
    @app.get("/gen_204")
    @app.get("/connecttest.txt")
    @app.get("/ncsi.txt")
    @app.get("/canonical.html")
    @app.get("/success.txt")
    @app.get("/redirect")
    def captive_probe() -> Response:
        return redirect(f"http://{config.ap_ip}/", code=302)

    @app.route("/<path:_subpath>", methods=["GET", "POST"])
    def catch_all(_subpath: str) -> Response:
        return redirect(f"http://{config.ap_ip}/", code=302)

    return app


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    cfg = um.load_config()
    Path(cfg.state_dir).mkdir(parents=True, exist_ok=True)
    app = create_app(cfg)
    log.info("Starting Wi-Fi captive portal on %s:%d", cfg.portal_host, cfg.portal_port)
    app.run(host=cfg.portal_host, port=cfg.portal_port, threaded=True, use_reloader=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
