# Raspberry Pi 4B Remote Reader Bridge (`pi-lte-reader-bridge`)

Production-ready **dual-uplink cellular LTE + Wi-Fi captive portal failover** bridge for remote industrial RFID/IP readers over **Tailscale**, built for **Raspberry Pi 4B** running **Raspberry Pi OS Lite (64-bit, Bookworm / Trixie with NetworkManager)**.

---

## Architecture & Failover Overview

```text
  +-------------------------------------------------------------------+
  |                   Remote Server / Tailscale Client                |
  |             Connects to Reader IP e.g. 192.168.1.117:9090         |
  +---------------------------------+---------------------------------+
                                    |
                            Tailscale WireGuard
                      (--advertise-routes=192.168.1.117/32)
                                    |
  +---------------------------------v---------------------------------+
  |                    Raspberry Pi 4B (NetworkManager)               |
  |   IPv4/IPv6 Forwarding + ethtool rx-udp-gro-forwarding enabled    |
  |                                                                   |
  |  [PRIMARY UPLINK: Metric 50]       [FAILOVER UPLINK: Metric 600]  |
  |  Quectel EG800AK-CN LTE Cat 1      wlan0 (2.4 GHz, power_save off)|
  |   - Mode 1: USB CDC-ECM / RNDIS    - AP Mode: Pi3-Setup           |
  |     (usb0 / enx* via DHCP)           192.168.4.1/24 + wildcard DNS|
  |   - Mode 2: ModemManager GSM       - Flask Portal on 0.0.0.0:80   |
  |     (wwan0 / ppp0 via nmcli)       - Client Mode: Phone Hotspot   |
  |                                                                   |
  |  [LOCAL READER LAN: ipv4.never-default yes]                       |
  |  eth0 -> Static 192.168.1.10/24                                   |
  +---------------------------------+---------------------------------+
                                    |
                          Industrial Switch / PoE
                                    |
         +--------------------+-----+-----+--------------------+
         |                    |           |                    |
   192.168.1.116        192.168.1.117   192.168.1.118    192.168.1.119
     (TCP 9090)           (TCP 9090)      (TCP 9090)       (TCP 9090)
```

### Failover State Machine (`uplink_manager.py`)

```text
  [Boot: Wait <= 25s for EG800AK-CN + ping -I <lte_iface> 1.1.1.1]
         |                                           |
     LTE Online                               LTE Missing / Failed
         |                                           |
         v                                           v
  +--------------+  LTE offline > 45s       +----------------------+
  |   STATE A    | -----------------------> |       STATE B        |
  |  LTE Online  |                          |  AP Fallback Active  |
  | (Metric 50)  | <----------------------- | Pi3-Setup + Port 80  |
  +--------------+   LTE recovers (auto     +----------+-----------+
         ^           teardown AP & Wi-Fi)              |
         |                                    User submits hotspot
         |                                    credentials in portal
         |                                             |
         |           LTE recovers (auto                v
         |           teardown client Wi-Fi) +----------------------+
         +--------------------------------- | Wi-Fi Client Active  |
                                            | Phone Hotspot (M:600)|
                                            | + Gentle GW Keepalive|
                                            +----------------------+
```

---

## Repository Structure

```text
pi-lte-reader-bridge/
├── README.md
├── install.sh
├── uninstall.sh
├── config/
│   └── bridge.env.example
├── src/
│   ├── uplink_manager.py
│   └── wifi_portal.py
└── systemd/
    ├── uplink-manager.service
    └── wifi-portal.service
```

---

## Key Features & Edge Cases Handled

- **Dual EG800AK-CN Mode Support:** Works out-of-the-box whether the Quectel EG800AK-CN is configured in **USB CDC-ECM / RNDIS Ethernet mode** (`usb0` / `enx*`) or **ModemManager QMI / AT serial mode** (`gsm` / `wwan0` / `ppp0`), enforcing **route metric `50`** so cellular always outranks Wi-Fi (`metric 600`).
- **Race-Free Wi-Fi Radio Initialization:** Always executes `rfkill unblock all`, `nmcli radio wifi on`, and `nmcli dev set wlan0 managed yes`, polling `nmcli -t -f DEVICE,STATE dev` for up to 30 seconds before activating `pi-setup-ap`. Disables `connection.autoconnect` on all client Wi-Fi profiles at boot.
- **2.4 GHz Captive Portal (`Pi3-Setup`):** Explicitly sets `802-11-wireless.band bg`, `channel 6`, `ipv4.method shared`, `192.168.4.1/24`, and `/etc/NetworkManager/dnsmasq-shared.d/captive.conf` (`address=/#/192.168.4.1`) so iOS and Android devices pop up the setup portal automatically.
- **Explicit WPA2 Profile Creation:** Avoids `nmcli dev wifi connect` scan-cache failures after AP mode; deletes stale SSID profiles, adds an explicit `wpa-psk` profile with `connection.autoconnect no`, rescans, and retries `nmcli con up` for up to 60 seconds.
- **Coordinated Keep-Alive & Power Save Off:** Configures `/etc/NetworkManager/conf.d/wifi-powersave-off.conf` (`wifi.powersave = 2`) and `iw dev wlan0 set power_save off`. Gentle gateway keep-alive pings run inside `uplink_manager.py` **only** when `wlan0` is connected to a client hotspot and no portal connection transition is active.
- **Tailscale Subnet Router + UDP GRO:** Enables IPv4/IPv6 forwarding and installs a NetworkManager dispatcher hook (`/etc/NetworkManager/dispatcher.d/90-tailscale-udp-gro`) so `ethtool -K <iface> rx-udp-gro-forwarding on rx-gro-list off` persists across reboots and modem hotplugs.

---

## Quick Start

### 1. Prerequisites
- Raspberry Pi 4B imaged with **Raspberry Pi OS Lite (64-bit, Bookworm or Trixie)**.
- `eth0` connected to the local RFID/IP reader switch (`192.168.1.116`–`192.168.1.119`).
- Quectel EG800AK-CN USB LTE modem connected (with active data SIM).

### 2. Clone & Install

```bash
git clone https://github.com/Mohammed-H-Faruki/pi-lte-reader-bridge.git ~/pi-lte-reader-bridge && cd ~/pi-lte-reader-bridge && chmod +x install.sh uninstall.sh && sudo ./install.sh
```

During interactive setup, `install.sh` prompts for:
1. **Pi Hostname** & **Setup AP SSID** (e.g., `pi3` -> `Pi3-Setup`)
2. **Comma-separated Reader `/32` routes** (e.g., `192.168.1.117/32`)
3. **Optional LTE APN** (leave blank for auto-APN)
4. **Optional Tailscale Auth Key** (`tskey-auth-...` for unattended setup, or leave blank for interactive `tailscale up` login)

> **Note for `eth0` SSH Installs:** If your initial SSH session is running over DHCP on `eth0`, `install.sh` installs packages, deploys configs, and finishes `tailscale up` *before* switching `eth0` to static `192.168.1.10/24` (`ipv4.never-default yes`) at the very end so package downloads and Tailscale login succeed without interruption.

### 3. Headless Multi-Pi Provisioning

Use CLI flags (or pre-populate a `bridge.env` file with `--env-file`) and a Tailscale Auth Key:

```bash
sudo ./install.sh \
  --non-interactive \
  --hostname pi3 \
  --ap-ssid Pi3-Setup \
  --routes 192.168.1.117/32 \
  --apn "" \
  --auth-key "tskey-auth-xxxxxxxxxxxx"
```

---

## Tailscale Admin Console Setup (Required)

After `install.sh` completes, open the [Tailscale Admin Console](https://login.tailscale.com/admin/machines):

1. Locate the device (e.g., `pi3`).
2. **Approve Subnet Routes:** Open the machine menu (`...`) -> **Edit route settings** -> enable the advertised `/32` route(s) (e.g., `192.168.1.117/32`).
3. **Disable Key Expiry:** Open the machine menu (`...`) -> **Disable key expiry** so remote field units do not disconnect after 180 days.

---

## Multi-Pi Deployment Rules (Critical)

> [!CAUTION]
> **NEVER advertise the same reader `/32` IP from two Raspberry Pis simultaneously on the same Tailnet.**
>
> For example, if `pi3` advertises `192.168.1.117/32`, **no other Pi** in the Tailnet may advertise `192.168.1.117/32` at the same time. Duplicate `/32` advertisements cause Tailscale subnet routing conflicts, intermittent timeouts, or traffic blackholing.

Recommended multi-Pi allocation pattern:

| Pi Hostname | Setup AP SSID | `eth0` IP | Advertised Route(s) | Reader Target |
| :--- | :--- | :--- | :--- | :--- |
| `pi1` | `Pi1-Setup` | `192.168.1.10/24` | `192.168.1.116/32` | Reader 1 (`TCP 9090`) |
| `pi2` | `Pi2-Setup` | `192.168.1.10/24` | `192.168.1.117/32` | Reader 2 (`TCP 9090`) |
| `pi3` | `Pi3-Setup` | `192.168.1.10/24` | `192.168.1.118/32` | Reader 3 (`TCP 9090`) |
| `pi4` | `Pi4-Setup` | `192.168.1.10/24` | `192.168.1.119/32` | Reader 4 (`TCP 9090`) |

- If you replace a failed Pi in the field, remove or unapprove the old Pi's route in the Tailscale Admin Console before enabling the replacement Pi's route.
- Give every Pi a unique `--hostname` and `--ap-ssid` (`Pi1-Setup`, `Pi2-Setup`, ...) so technicians in proximity can identify the right device.

---

## iPhone Personal Hotspot Failover (Field Guide)

When the EG800AK-CN LTE modem is missing or loses data connectivity for **>45 seconds** (or fails the 25-second boot check):

1. The Pi automatically enables the open 2.4 GHz hotspot **`Pi3-Setup`** (`192.168.4.1`).
2. On your iPhone, open **Settings -> Wi-Fi** and join **`Pi3-Setup`**.
3. The captive portal page pops up automatically (if not, open Safari and browse to `http://192.168.4.1`).
4. Select a scanned SSID or **type your iPhone's hotspot name manually** in **Network Name (SSID)**, enter your Personal Hotspot password, and tap **Connect to Hotspot**.
5. Immediately after seeing the confirmation page:
   - Leave `Pi3-Setup` / turn **Wi-Fi off** on your iPhone if needed.
   - Open **Settings -> Personal Hotspot** and turn **Allow Others to Join** **ON**.
   - On iPhone 12 and newer, enable **Maximize Compatibility** for 2.4 GHz visibility.
   - **Keep the Personal Hotspot screen open for 30–60 seconds** while the Pi scans and retries connecting.
6. Once connected, Tailscale automatically switches over to `wlan0` and gentle gateway pings keep the hotspot active.
7. As soon as cellular LTE recovers, `uplink_manager.py` automatically disconnects Wi-Fi / tears down `Pi3-Setup` and returns traffic to LTE (`metric 50`).

---

## Configuration Reference (`/etc/pi-lte-reader-bridge/bridge.env`)

See [`config/bridge.env.example`](config/bridge.env.example) for all supported keys, including `LTE_APN`, `LTE_BOOT_WAIT_SECONDS` (`25`), `LTE_FAILOVER_SECONDS` (`45`), `MONITOR_INTERVAL_SECONDS` (`15`), `HEALTHCHECK_HOST` (`1.1.1.1`), and `WIFI_CONNECT_TIMEOUT_SECONDS` (`60`). After editing `/etc/pi-lte-reader-bridge/bridge.env`, restart services:

```bash
sudo systemctl restart uplink-manager wifi-portal
```

---

## Verification & Troubleshooting

```bash
# 1. Watch live failover manager & captive portal logs
sudo journalctl -u uplink-manager -u wifi-portal -f

# 2. Check JSON health endpoint
curl -s http://127.0.0.1/status | python3 -m json.tool

# 3. Verify route priorities (LTE metric 50 < Wi-Fi metric 600, eth0 never-default)
ip route

# 4. Inspect Quectel EG800AK-CN USB & ModemManager status
lsusb | grep -i quectel
mmcli -L
nmcli dev status

# 5. Verify UDP GRO optimization & Tailscale status
ethtool -k eth0 | grep -E 'rx-udp-gro-forwarding|rx-gro-list'
tailscale status
```

### Uninstall

```bash
sudo ./uninstall.sh
```

Add `--logout-tailscale` if you also want to log the Pi out of your Tailnet.
