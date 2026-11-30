#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Raspberry Pi 4B Remote Reader Bridge Installer
# Idempotent setup for Quectel EG800AK-CN LTE + Wi-Fi Captive Portal + Tailscale
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="/opt/pi-lte-reader-bridge"
CONFIG_DIR="/etc/pi-lte-reader-bridge"
ENV_DEST="${CONFIG_DIR}/bridge.env"
SYSTEMD_DIR="/etc/systemd/system"
NM_CONF_DIR="/etc/NetworkManager/conf.d"
NM_DNSMASQ_DIR="/etc/NetworkManager/dnsmasq-shared.d"
NM_DISPATCHER_DIR="/etc/NetworkManager/dispatcher.d"

NON_INTERACTIVE=0
SKIP_TAILSCALE=0
CUSTOM_ENV_FILE=""

CLI_HOSTNAME=""
CLI_AP_SSID=""
CLI_ROUTES=""
CLI_APN=""
CLI_APN_SET=0
CLI_AUTH_KEY=""
AUTH_KEY_UPDATED=0
CLI_ETH_IP=""
CLI_WIFI_COUNTRY=""
CLI_OPERATOR=""

usage() {
  cat <<'EOF'
Usage: sudo ./install.sh [OPTIONS]

Options:
  --hostname <name>       Pi hostname (e.g., pi3)
  --ap-ssid <ssid>        Setup hotspot SSID (e.g., Pi3-Setup)
  --routes <cidrs>        Comma-separated /32 reader routes (e.g., 192.168.1.117/32)
  --apn <apn>             Optional LTE APN for ModemManager GSM (blank = auto-APN)
  --auth-key <tskey>      Optional Tailscale auth key (tskey-auth-...) for headless setup
  --eth-ip <cidr>         Static reader LAN IP on eth0 (default: 192.168.1.10/24)
  --wifi-country <cc>     2-letter Wi-Fi regulatory country code (default: US)
  --operator <user>       Linux user granted Tailscale operator access
  --env-file <path>       Load defaults from an existing bridge.env file
  --non-interactive, -y   Run without prompts using CLI flags, env file, or defaults
  --skip-tailscale        Install packages/configs without running 'tailscale up'
  -h, --help              Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --hostname)
      CLI_HOSTNAME="${2:-}"; shift 2 ;;
    --ap-ssid)
      CLI_AP_SSID="${2:-}"; shift 2 ;;
    --routes)
      CLI_ROUTES="${2:-}"; shift 2 ;;
    --apn)
      CLI_APN="${2:-}"; CLI_APN_SET=1; shift 2 ;;
    --auth-key)
      CLI_AUTH_KEY="${2:-}"; AUTH_KEY_UPDATED=1; shift 2 ;;
    --eth-ip)
      CLI_ETH_IP="${2:-}"; shift 2 ;;
    --wifi-country)
      CLI_WIFI_COUNTRY="${2:-}"; shift 2 ;;
    --operator)
      CLI_OPERATOR="${2:-}"; shift 2 ;;
    --env-file)
      CUSTOM_ENV_FILE="${2:-}"; shift 2 ;;
    --non-interactive|-y|--yes)
      NON_INTERACTIVE=1; shift ;;
    --skip-tailscale)
      SKIP_TAILSCALE=1; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1 ;;
  esac
done

if [[ "${EUID}" -ne 0 ]]; then
  echo "Error: Please run as root (e.g., sudo ./install.sh)." >&2
  exit 1
fi

log() {
  printf '\n[install] %s\n' "$*"
}

warn() {
  printf '[install][WARN] %s\n' "$*" >&2
}

capitalize_first() {
  local s="$1"
  if [[ -z "$s" ]]; then
    echo "Pi3"
  else
    printf '%s%s' "$(printf '%s' "${s:0:1}" | tr '[:lower:]' '[:upper:]')" "${s:1}"
  fi
}

load_env_safe() {
  local file="$1"
  [[ -f "$file" ]] || return 0
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    local line
    line="${raw_line#"${raw_line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    local key="${line%%=*}"
    local val="${line#*=}"
    key="${key// /}"
    val="${val#\"}"
    val="${val%\"}"
    val="${val#\'}"
    val="${val%\'}"
    case "$key" in
      PI_HOSTNAME|AP_SSID|AP_CON_NAME|AP_IP_CIDR|AP_CHANNEL|WIFI_INTERFACE|WIFI_COUNTRY|WIFI_ROUTE_METRIC|\
      ETH_INTERFACE|ETH_CON_NAME|ETH_STATIC_IP|READER_IPS|READER_PORT|TAILSCALE_ROUTES|TAILSCALE_AUTH_KEY|\
      TAILSCALE_OPERATOR|LTE_APN|LTE_ROUTE_METRIC|LTE_USB_CON_NAME|LTE_GSM_CON_NAME|\
      LTE_BOOT_WAIT_SECONDS|LTE_FAILOVER_SECONDS|MONITOR_INTERVAL_SECONDS|HEALTHCHECK_HOST|\
      HEALTHCHECK_FALLBACK_HOST|PING_TIMEOUT_SECONDS|WIFI_CONNECT_TIMEOUT_SECONDS|WIFI_RADIO_WAIT_SECONDS|\
      PORTAL_HOST|PORTAL_PORT|STATE_DIR)
        printf -v "$key" '%s' "$val"
        ;;
    esac
  done < "$file"
}

validate_ipv4_cidr() {
  local cidr="$1"
  if [[ ! "$cidr" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/([0-9]|[12][0-9]|3[0-2])$ ]]; then
    return 1
  fi
  local ip="${cidr%/*}"
  local IFS='.'
  read -r o1 o2 o3 o4 <<< "$ip"
  for oct in "$o1" "$o2" "$o3" "$o4"; do
    (( oct >= 0 && oct <= 255 )) || return 1
  done
  return 0
}

validate_routes_csv() {
  local csv="$1"
  [[ -n "$csv" ]] || return 1
  local IFS=','
  local route
  for route in $csv; do
    route="${route// /}"
    validate_ipv4_cidr "$route" || return 1
  done
  return 0
}

# Defaults from example -> repo bridge.env -> installed bridge.env -> custom env file
load_env_safe "${SCRIPT_DIR}/config/bridge.env.example"
load_env_safe "${SCRIPT_DIR}/config/bridge.env"
load_env_safe "${ENV_DEST}"
if [[ -n "${CUSTOM_ENV_FILE}" ]]; then
  if [[ ! -f "${CUSTOM_ENV_FILE}" ]]; then
    echo "Error: Env file not found: ${CUSTOM_ENV_FILE}" >&2
    exit 1
  fi
  load_env_safe "${CUSTOM_ENV_FILE}"
fi

CURRENT_SYS_HOST="$(hostname -s 2>/dev/null || echo pi3)"
if [[ -z "${PI_HOSTNAME:-}" ]]; then
  PI_HOSTNAME="${CURRENT_SYS_HOST:-pi3}"
fi

DEFAULT_TARGET_USER="${TAILSCALE_OPERATOR:-${SUDO_USER:-}}"
if [[ -z "${DEFAULT_TARGET_USER}" || "${DEFAULT_TARGET_USER}" == "root" ]]; then
  DEFAULT_TARGET_USER="$(id -un 1000 2>/dev/null || echo root)"
fi
TAILSCALE_OPERATOR="${CLI_OPERATOR:-${DEFAULT_TARGET_USER}}"
TARGET_USER="${TAILSCALE_OPERATOR}"

# Apply CLI overrides
[[ -n "${CLI_HOSTNAME}" ]] && PI_HOSTNAME="${CLI_HOSTNAME}"
if [[ -n "${CLI_AP_SSID}" ]]; then
  AP_SSID="${CLI_AP_SSID}"
elif [[ -n "${CLI_HOSTNAME}" ]]; then
  AP_SSID="$(capitalize_first "${PI_HOSTNAME}")-Setup"
fi
[[ -n "${CLI_ROUTES}" ]] && TAILSCALE_ROUTES="${CLI_ROUTES}"
[[ "${CLI_APN_SET}" -eq 1 ]] && LTE_APN="${CLI_APN}"
[[ -n "${CLI_AUTH_KEY}" ]] && TAILSCALE_AUTH_KEY="${CLI_AUTH_KEY}"
[[ -n "${CLI_ETH_IP}" ]] && ETH_STATIC_IP="${CLI_ETH_IP}"
[[ -n "${CLI_WIFI_COUNTRY}" ]] && WIFI_COUNTRY="${CLI_WIFI_COUNTRY}"

if [[ "${NON_INTERACTIVE}" -eq 0 && -t 0 ]]; then
  echo "======================================================================"
  echo " Raspberry Pi 4B Dual-Uplink Reader Bridge Setup"
  echo "======================================================================"

  read -r -p "Pi Hostname [${PI_HOSTNAME}]: " input_host
  if [[ -n "${input_host}" ]]; then
    if [[ "${input_host}" != "${PI_HOSTNAME}" && -z "${CLI_AP_SSID}" ]]; then
      AP_SSID="$(capitalize_first "${input_host}")-Setup"
    fi
    PI_HOSTNAME="${input_host}"
  fi

  DEFAULT_AP_SSID="${AP_SSID:-$(capitalize_first "${PI_HOSTNAME}")-Setup}"
  read -r -p "Setup Wi-Fi Hotspot SSID [${DEFAULT_AP_SSID}]: " input_ssid
  AP_SSID="${input_ssid:-${DEFAULT_AP_SSID}}"

  while true; do
    read -r -p "Comma-separated Reader /32 Tailscale routes [${TAILSCALE_ROUTES}]: " input_routes
    candidate_routes="${input_routes:-${TAILSCALE_ROUTES}}"
    candidate_routes="${candidate_routes// /}"
    if validate_routes_csv "${candidate_routes}"; then
      TAILSCALE_ROUTES="${candidate_routes}"
      break
    fi
    echo "Invalid CIDR route list. Example: 192.168.1.117/32 or 192.168.1.116/32,192.168.1.117/32"
  done

  read -r -p "Optional LTE APN (leave blank for auto-APN) [${LTE_APN:-auto}]: " input_apn
  if [[ -n "${input_apn}" ]]; then
    if [[ "${input_apn}" == "auto" ]]; then
      LTE_APN=""
    else
      LTE_APN="${input_apn}"
    fi
  fi

  if [[ -n "${TAILSCALE_AUTH_KEY:-}" ]]; then
    read -r -s -p "Tailscale Auth Key (press Enter to keep existing, or paste new tskey-auth-...): " input_tskey
    echo
    if [[ -n "${input_tskey}" ]]; then
      TAILSCALE_AUTH_KEY="${input_tskey}"
      AUTH_KEY_UPDATED=1
    fi
  else
    read -r -s -p "Optional Tailscale Auth Key (tskey-auth-..., blank for interactive login): " input_tskey
    echo
    if [[ -n "${input_tskey}" ]]; then
      TAILSCALE_AUTH_KEY="${input_tskey}"
      AUTH_KEY_UPDATED=1
    fi
  fi
fi

TAILSCALE_ROUTES="${TAILSCALE_ROUTES// /}"
if ! validate_routes_csv "${TAILSCALE_ROUTES}"; then
  echo "Error: Invalid TAILSCALE_ROUTES: ${TAILSCALE_ROUTES}" >&2
  exit 1
fi
if ! validate_ipv4_cidr "${ETH_STATIC_IP}"; then
  echo "Error: Invalid ETH_STATIC_IP: ${ETH_STATIC_IP}" >&2
  exit 1
fi
if ! validate_ipv4_cidr "${AP_IP_CIDR}"; then
  echo "Error: Invalid AP_IP_CIDR: ${AP_IP_CIDR}" >&2
  exit 1
fi
AP_IP="${AP_IP_CIDR%/*}"

log "Installing system dependencies..."
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  dnsmasq-base \
  python3-flask \
  modemmanager \
  usb-modeswitch \
  ethtool \
  curl \
  network-manager \
  rfkill \
  iw

# Prevent standalone dnsmasq.service (if previously installed) from fighting NetworkManager's shared dnsmasq.
if systemctl list-unit-files dnsmasq.service >/dev/null 2>&1; then
  if systemctl is-enabled --quiet dnsmasq.service 2>/dev/null || systemctl is-active --quiet dnsmasq.service 2>/dev/null; then
    log "Disabling standalone dnsmasq.service so NetworkManager manages AP DNS cleanly..."
    systemctl disable --now dnsmasq.service || true
  fi
fi

if ! command -v tailscale >/dev/null 2>&1; then
  log "Installing Tailscale..."
  curl -fsSL https://tailscale.com/install.sh | sh
fi

systemctl enable --now NetworkManager
systemctl enable --now ModemManager
systemctl enable --now tailscaled

log "Configuring hostname (${PI_HOSTNAME}) and Wi-Fi country (${WIFI_COUNTRY})..."
if [[ "$(hostname -s 2>/dev/null || true)" != "${PI_HOSTNAME}" ]]; then
  hostnamectl set-hostname "${PI_HOSTNAME}"
fi
if grep -qE '^127\.0\.1\.1[[:space:]]' /etc/hosts; then
  sed -i -E "s|^127\.0\.1\.1[[:space:]].*|127.0.1.1\t${PI_HOSTNAME}|" /etc/hosts
else
  printf '127.0.1.1\t%s\n' "${PI_HOSTNAME}" >> /etc/hosts
fi

rfkill unblock all || true
iw reg set "${WIFI_COUNTRY}" 2>/dev/null || true
if command -v raspi-config >/dev/null 2>&1; then
  raspi-config nonint do_wifi_country "${WIFI_COUNTRY}" >/dev/null 2>&1 || true
fi

log "Deploying bridge application and configuration..."
install -d -m 0755 "${INSTALL_DIR}/src" "${CONFIG_DIR}"
install -m 0755 "${SCRIPT_DIR}/src/uplink_manager.py" "${INSTALL_DIR}/src/uplink_manager.py"
install -m 0755 "${SCRIPT_DIR}/src/wifi_portal.py" "${INSTALL_DIR}/src/wifi_portal.py"

TMP_ENV="$(mktemp)"
cat > "${TMP_ENV}" <<EOF
# Managed by pi-lte-reader-bridge install.sh
PI_HOSTNAME=${PI_HOSTNAME}
AP_SSID=${AP_SSID}
AP_CON_NAME=${AP_CON_NAME}
AP_IP_CIDR=${AP_IP_CIDR}
AP_CHANNEL=${AP_CHANNEL}
WIFI_INTERFACE=${WIFI_INTERFACE}
WIFI_COUNTRY=${WIFI_COUNTRY}
WIFI_ROUTE_METRIC=${WIFI_ROUTE_METRIC}
ETH_INTERFACE=${ETH_INTERFACE}
ETH_CON_NAME=${ETH_CON_NAME}
ETH_STATIC_IP=${ETH_STATIC_IP}
READER_IPS=${READER_IPS}
READER_PORT=${READER_PORT}
TAILSCALE_ROUTES=${TAILSCALE_ROUTES}
TAILSCALE_AUTH_KEY=${TAILSCALE_AUTH_KEY}
TAILSCALE_OPERATOR=${TARGET_USER}
LTE_APN=${LTE_APN}
LTE_ROUTE_METRIC=${LTE_ROUTE_METRIC}
LTE_USB_CON_NAME=${LTE_USB_CON_NAME}
LTE_GSM_CON_NAME=${LTE_GSM_CON_NAME}
LTE_BOOT_WAIT_SECONDS=${LTE_BOOT_WAIT_SECONDS}
LTE_FAILOVER_SECONDS=${LTE_FAILOVER_SECONDS}
MONITOR_INTERVAL_SECONDS=${MONITOR_INTERVAL_SECONDS}
HEALTHCHECK_HOST=${HEALTHCHECK_HOST}
HEALTHCHECK_FALLBACK_HOST=${HEALTHCHECK_FALLBACK_HOST}
PING_TIMEOUT_SECONDS=${PING_TIMEOUT_SECONDS}
WIFI_CONNECT_TIMEOUT_SECONDS=${WIFI_CONNECT_TIMEOUT_SECONDS}
WIFI_RADIO_WAIT_SECONDS=${WIFI_RADIO_WAIT_SECONDS}
PORTAL_HOST=${PORTAL_HOST}
PORTAL_PORT=${PORTAL_PORT}
STATE_DIR=${STATE_DIR}
EOF
install -m 0600 -o root -g root "${TMP_ENV}" "${ENV_DEST}"
rm -f "${TMP_ENV}"

log "Enabling IPv4/IPv6 forwarding and Tailscale UDP GRO optimization..."
cat > /etc/sysctl.d/99-tailscale-router.conf <<'EOF'
net.ipv4.ip_forward = 1
net.ipv6.conf.all.forwarding = 1
EOF
sysctl -p /etc/sysctl.d/99-tailscale-router.conf >/dev/null

install -d -m 0755 "${NM_CONF_DIR}" "${NM_DNSMASQ_DIR}" "${NM_DISPATCHER_DIR}"

cat > "${NM_CONF_DIR}/wifi-powersave-off.conf" <<'EOF'
[connection]
wifi.powersave = 2
EOF

cat > "${NM_DNSMASQ_DIR}/captive.conf" <<EOF
address=/#/${AP_IP}
EOF

cat > "${NM_DISPATCHER_DIR}/90-tailscale-udp-gro" <<'EOF'
#!/usr/bin/env bash
IFACE="${1:-}"
ACTION="${2:-}"
if [[ "${ACTION}" == "up" && -n "${IFACE}" && "${IFACE}" != "lo" ]]; then
  ethtool -K "${IFACE}" rx-udp-gro-forwarding on rx-gro-list off 2>/dev/null \
    || ethtool -K "${IFACE}" rx-udp-gro-forwarding on 2>/dev/null \
    || true
fi
EOF
chown root:root "${NM_DISPATCHER_DIR}/90-tailscale-udp-gro"
chmod 0755 "${NM_DISPATCHER_DIR}/90-tailscale-udp-gro"

# Apply UDP GRO immediately on existing eth0 and active default route device
ethtool -K "${ETH_INTERFACE}" rx-udp-gro-forwarding on rx-gro-list off 2>/dev/null \
  || ethtool -K "${ETH_INTERFACE}" rx-udp-gro-forwarding on 2>/dev/null || true
DEFAULT_DEV="$(ip -o route show default 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}' || true)"
if [[ -n "${DEFAULT_DEV}" && "${DEFAULT_DEV}" != "lo" ]]; then
  ethtool -K "${DEFAULT_DEV}" rx-udp-gro-forwarding on rx-gro-list off 2>/dev/null \
    || ethtool -K "${DEFAULT_DEV}" rx-udp-gro-forwarding on 2>/dev/null || true
fi

nmcli general reload || systemctl reload NetworkManager || true
iw dev "${WIFI_INTERFACE}" set power_save off 2>/dev/null || true

if [[ "${SKIP_TAILSCALE}" -eq 0 ]]; then
  log "Configuring Tailscale subnet router (operator=${TARGET_USER}, routes=${TAILSCALE_ROUTES})..."
  TS_STATE="$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("BackendState",""))' 2>/dev/null || true)"
  if [[ -n "${TAILSCALE_AUTH_KEY:-}" ]] && [[ "${AUTH_KEY_UPDATED}" -eq 1 || "${TS_STATE}" != "Running" ]]; then
    tailscale up \
      --authkey="${TAILSCALE_AUTH_KEY}" \
      --advertise-routes="${TAILSCALE_ROUTES}" \
      --operator="${TARGET_USER}" \
      --hostname="${PI_HOSTNAME}"
  else
    tailscale up \
      --advertise-routes="${TAILSCALE_ROUTES}" \
      --operator="${TARGET_USER}" \
      --hostname="${PI_HOSTNAME}"
  fi
else
  warn "Skipped 'tailscale up' (--skip-tailscale)."
fi

log "Configuring NetworkManager profiles..."

# 1. Setup 2.4 GHz AP profile (pi-setup-ap)
nmcli connection delete "${AP_CON_NAME}" >/dev/null 2>&1 || true
nmcli connection add \
  type wifi \
  ifname "${WIFI_INTERFACE}" \
  con-name "${AP_CON_NAME}" \
  autoconnect no \
  ssid "${AP_SSID}" \
  802-11-wireless.mode ap \
  802-11-wireless.band bg \
  802-11-wireless.channel "${AP_CHANNEL}" \
  ipv4.method shared \
  ipv4.addresses "${AP_IP_CIDR}" \
  ipv6.method disabled

# 2. Disable autoconnect on any pre-existing saved Wi-Fi client profiles
while IFS= read -r line; do
  [[ -z "${line}" ]] && continue
  UUID="${line%%:*}"
  REST="${line#*:}"
  CON_TYPE="${REST##*:}"
  NAME="${REST%:*}"
  if [[ "${CON_TYPE}" == "802-11-wireless" && "${NAME}" != "${AP_CON_NAME}" ]]; then
    nmcli connection modify uuid "${UUID}" connection.autoconnect no >/dev/null 2>&1 || true
  fi
done < <(nmcli -t -f UUID,NAME,TYPE connection show)

# 3. Quectel EG800AK-CN USB CDC-ECM / RNDIS Ethernet profile (metric 50)
nmcli connection delete "${LTE_USB_CON_NAME}" >/dev/null 2>&1 || true
nmcli connection add \
  type ethernet \
  ifname "*" \
  con-name "${LTE_USB_CON_NAME}" \
  autoconnect yes \
  connection.autoconnect-priority 100 \
  ipv4.method auto \
  ipv4.route-metric "${LTE_ROUTE_METRIC}" \
  ipv6.method auto \
  ipv6.route-metric "${LTE_ROUTE_METRIC}" >/dev/null

if ! nmcli connection modify "${LTE_USB_CON_NAME}" match.interface-name "usb*,enx*" >/dev/null 2>&1; then
  nmcli connection delete "${LTE_USB_CON_NAME}" >/dev/null 2>&1 || true
  nmcli connection add \
    type ethernet \
    ifname usb0 \
    con-name "${LTE_USB_CON_NAME}" \
    autoconnect yes \
    connection.autoconnect-priority 100 \
    ipv4.method auto \
    ipv4.route-metric "${LTE_ROUTE_METRIC}" \
    ipv6.method auto \
    ipv6.route-metric "${LTE_ROUTE_METRIC}" >/dev/null
fi

# 4. Quectel EG800AK-CN ModemManager GSM/QMI/AT profile (metric 50)
nmcli connection delete "${LTE_GSM_CON_NAME}" >/dev/null 2>&1 || true
nmcli connection add \
  type gsm \
  ifname "*" \
  con-name "${LTE_GSM_CON_NAME}" \
  autoconnect yes \
  connection.autoconnect-priority 90 \
  ipv4.method auto \
  ipv4.route-metric "${LTE_ROUTE_METRIC}" \
  ipv6.method auto \
  ipv6.route-metric "${LTE_ROUTE_METRIC}" >/dev/null
if [[ -n "${LTE_APN:-}" ]]; then
  nmcli connection modify "${LTE_GSM_CON_NAME}" gsm.apn "${LTE_APN}"
fi

# 5. Local Reader Network on eth0 (192.168.1.10/24, never default gateway)
while IFS= read -r line; do
  [[ -z "${line}" ]] && continue
  UUID="${line%%:*}"
  REST="${line#*:}"
  CON_TYPE="${REST##*:}"
  NAME="${REST%:*}"
  if [[ "${CON_TYPE}" == "802-3-ethernet" && "${NAME}" != "${ETH_CON_NAME}" && "${NAME}" != "${LTE_USB_CON_NAME}" ]]; then
    BIND_IF="$(nmcli -g connection.interface-name connection show uuid "${UUID}" 2>/dev/null || true)"
    if [[ -z "${BIND_IF}" || "${BIND_IF}" == "${ETH_INTERFACE}" ]]; then
      nmcli connection modify uuid "${UUID}" connection.autoconnect no >/dev/null 2>&1 || true
    fi
  fi
done < <(nmcli -t -f UUID,NAME,TYPE connection show)

nmcli connection delete "${ETH_CON_NAME}" >/dev/null 2>&1 || true
nmcli connection add \
  type ethernet \
  ifname "${ETH_INTERFACE}" \
  con-name "${ETH_CON_NAME}" \
  autoconnect yes \
  connection.autoconnect-priority 100 \
  connection.autoconnect-retries 0 \
  ipv4.method manual \
  ipv4.addresses "${ETH_STATIC_IP}" \
  ipv4.never-default yes \
  ipv4.ignore-auto-dns yes \
  ipv6.method ignore >/dev/null

log "Installing and starting systemd services..."
install -m 0644 "${SCRIPT_DIR}/systemd/wifi-portal.service" "${SYSTEMD_DIR}/wifi-portal.service"
install -m 0644 "${SCRIPT_DIR}/systemd/uplink-manager.service" "${SYSTEMD_DIR}/uplink-manager.service"
systemctl daemon-reload
systemctl enable wifi-portal.service uplink-manager.service
systemctl restart wifi-portal.service uplink-manager.service

ETH_IS_DEFAULT=0
if ip -4 route show default dev "${ETH_INTERFACE}" 2>/dev/null | grep -q "default"; then
  ETH_IS_DEFAULT=1
fi

log "Activating ${ETH_CON_NAME} (${ETH_STATIC_IP}, never-default=yes) on ${ETH_INTERFACE}..."
if [[ "${ETH_IS_DEFAULT}" -eq 1 ]]; then
  warn "${ETH_INTERFACE} currently holds your default route. Switching it to static ${ETH_STATIC_IP} (never-default) may disconnect an active eth0 SSH session."
fi
nmcli connection up "${ETH_CON_NAME}" >/dev/null 2>&1 || true

TS_IP="$(tailscale ip -4 2>/dev/null | head -n1 || echo 'pending')"
cat <<EOF

======================================================================
 Installation Complete
======================================================================
 Hostname        : ${PI_HOSTNAME}
 Setup AP SSID   : ${AP_SSID} (${AP_IP_CIDR})
 Reader LAN      : ${ETH_INTERFACE} -> ${ETH_STATIC_IP} (never-default)
 LTE Profiles    : ${LTE_USB_CON_NAME} + ${LTE_GSM_CON_NAME} (metric ${LTE_ROUTE_METRIC})
 LTE APN         : ${LTE_APN:-<auto>}
 Tailscale IP    : ${TS_IP}
 Advertised Route: ${TAILSCALE_ROUTES}
 Operator User   : ${TARGET_USER}

 Next Steps:
  1. In Tailscale Admin Console -> Machines -> ${PI_HOSTNAME}:
     - Edit route settings and approve: ${TAILSCALE_ROUTES}
     - Disable key expiry so field units stay connected permanently.
  2. Check service logs:
     sudo journalctl -u uplink-manager -u wifi-portal -f
  3. Health endpoint:
     curl -s http://127.0.0.1/status
======================================================================
EOF
