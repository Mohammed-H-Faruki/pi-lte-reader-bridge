#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Raspberry Pi 4B Remote Reader Bridge Uninstaller
# Cleanly removes bridge services, NetworkManager profiles, and system configs.
# ==============================================================================

INSTALL_DIR="/opt/pi-lte-reader-bridge"
CONFIG_DIR="/etc/pi-lte-reader-bridge"
STATE_DIR="/run/pi-lte-reader-bridge"
SYSTEMD_DIR="/etc/systemd/system"
NM_CONF_DIR="/etc/NetworkManager/conf.d"
NM_DNSMASQ_DIR="/etc/NetworkManager/dnsmasq-shared.d"
NM_DISPATCHER_DIR="/etc/NetworkManager/dispatcher.d"

NON_INTERACTIVE=0
LOGOUT_TAILSCALE=0

usage() {
  cat <<'EOF'
Usage: sudo ./uninstall.sh [OPTIONS]

Options:
  --yes, -y            Proceed without confirmation prompt
  --logout-tailscale   Also disconnect/logout Tailscale node
  -h, --help           Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes|-y|--non-interactive)
      NON_INTERACTIVE=1; shift ;;
    --logout-tailscale)
      LOGOUT_TAILSCALE=1; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1 ;;
  esac
done

if [[ "${EUID}" -ne 0 ]]; then
  echo "Error: Please run as root (e.g., sudo ./uninstall.sh)." >&2
  exit 1
fi

if [[ "${NON_INTERACTIVE}" -eq 0 && -t 0 ]]; then
  read -r -p "Remove pi-lte-reader-bridge services, NM profiles, and configs? [y/N]: " confirm
  if [[ ! "${confirm}" =~ ^[Yy]$ ]]; then
    echo "Uninstall cancelled."
    exit 0
  fi
fi

AP_CON_NAME="pi-setup-ap"
ETH_CON_NAME="reader-eth0"
LTE_USB_CON_NAME="lte-usb"
LTE_GSM_CON_NAME="lte-gsm"

if [[ -f "${CONFIG_DIR}/bridge.env" ]]; then
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    line="${raw_line#"${raw_line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"
    val="${line#*=}"
    val="${val#\"}"
    val="${val%\"}"
    case "$key" in
      AP_CON_NAME|ETH_CON_NAME|LTE_USB_CON_NAME|LTE_GSM_CON_NAME)
        printf -v "$key" '%s' "$val"
        ;;
    esac
  done < "${CONFIG_DIR}/bridge.env"
fi

echo "[uninstall] Stopping and disabling systemd services..."
for svc in uplink-manager.service wifi-portal.service; do
  systemctl stop "${svc}" 2>/dev/null || true
  systemctl disable "${svc}" 2>/dev/null || true
  rm -f "${SYSTEMD_DIR}/${svc}"
done
systemctl daemon-reload

echo "[uninstall] Removing NetworkManager profiles..."
for con in "${AP_CON_NAME}" "${LTE_USB_CON_NAME}" "${LTE_GSM_CON_NAME}" "${ETH_CON_NAME}"; do
  nmcli connection down "${con}" >/dev/null 2>&1 || true
  nmcli connection delete "${con}" >/dev/null 2>&1 || true
done

# Re-enable default Wired connection 1 if present so eth0 can obtain DHCP again
if nmcli connection show "Wired connection 1" >/dev/null 2>&1; then
  nmcli connection modify "Wired connection 1" connection.autoconnect yes >/dev/null 2>&1 || true
  nmcli connection up "Wired connection 1" >/dev/null 2>&1 || true
fi

echo "[uninstall] Removing NetworkManager and sysctl drop-ins..."
rm -f "${NM_DNSMASQ_DIR}/captive.conf"
rm -f "${NM_CONF_DIR}/wifi-powersave-off.conf"
rm -f "${NM_DISPATCHER_DIR}/90-tailscale-udp-gro"
rm -f /etc/sysctl.d/99-tailscale-router.conf
sysctl --system >/dev/null 2>&1 || true
nmcli general reload >/dev/null 2>&1 || systemctl reload NetworkManager >/dev/null 2>&1 || true

echo "[uninstall] Removing installed files..."
rm -rf "${INSTALL_DIR}" "${CONFIG_DIR}" "${STATE_DIR}"

if [[ "${LOGOUT_TAILSCALE}" -eq 1 ]] && command -v tailscale >/dev/null 2>&1; then
  echo "[uninstall] Logging out of Tailscale..."
  tailscale logout || true
fi

echo "[uninstall] Removal complete. Note: apt packages (tailscale, modemmanager, etc.) were left installed."
