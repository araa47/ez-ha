#!/usr/bin/env bash
# ExpressVPN (OpenVPN) setup — only runs if enabled in addon config

if [ -z "${EZ_HA_CONTENV_LOADED:-}" ]; then
    if [ -x /usr/bin/with-contenv ] && [ -x /usr/bin/bashio ]; then
        export EZ_HA_CONTENV_LOADED=1
        exec /usr/bin/with-contenv /usr/bin/bashio "$0" "$@"
    elif [ -x /command/with-contenv ] && [ -x /usr/bin/bashio ]; then
        export EZ_HA_CONTENV_LOADED=1
        exec /command/with-contenv /usr/bin/bashio "$0" "$@"
    fi
fi

set -euo pipefail

DATA_DIR="${EZ_HA_DATA_DIR:-/data}"
CONFIG_DIR="${EZ_HA_CONFIG_DIR:-/config}"
RUN_OPENVPN_DIR="${EZ_HA_RUN_OPENVPN_DIR:-/run/openvpn}"
TUN_DEV="${EZ_HA_TUN_DEV:-/dev/net/tun}"

if ! declare -f bashio::config >/dev/null 2>&1; then
    bashio::config() {
        local key="$1"
        local default="${2:-}"
        local opts_file="${EZ_HA_OPTIONS_FILE:-${DATA_DIR}/options.json}"
        if [ ! -f "$opts_file" ]; then
            printf '%s' "$default"
            return 0
        fi
        python3 - "$opts_file" "$key" "$default" <<'PY'
import json
import sys

opts_path, key, default = sys.argv[1], sys.argv[2], sys.argv[3]
with open(opts_path, encoding="utf-8") as fh:
    data = json.load(fh)
val = data.get(key)
if val is None or val == "":
    sys.stdout.write(default)
elif isinstance(val, bool):
    sys.stdout.write("true" if val else "false")
else:
    sys.stdout.write(str(val))
PY
    }
    bashio::log.info() { printf '[INFO] %s\n' "$*" >&2; }
    bashio::log.warning() { printf '[WARN] %s\n' "$*" >&2; }
    bashio::log.error() { printf '[ERROR] %s\n' "$*" >&2; }
fi

vpn_enabled=$(bashio::config 'expressvpn_enabled' 'false')
if [ "$vpn_enabled" != "true" ]; then
    bashio::log.info "ExpressVPN disabled — skipping VPN setup"
    exit 0
fi

vpn_user=$(bashio::config 'expressvpn_username' '')
vpn_pass=$(bashio::config 'expressvpn_password' '')
vpn_config=$(bashio::config 'expressvpn_config' '')

# ---------------------------------------------------------------------------
# Validate required fields
# ---------------------------------------------------------------------------
if [ -z "$vpn_user" ] || [ -z "$vpn_pass" ]; then
    bashio::log.error "ExpressVPN enabled but username/password not set — skipping VPN"
    exit 0
fi

# ---------------------------------------------------------------------------
# Resolve and validate the .ovpn config file (reject path traversal / symlinks)
# ---------------------------------------------------------------------------
VPN_DIR="${CONFIG_DIR}/expressvpn"
ovpn_file=""
if [ -n "$vpn_config" ]; then
    if [[ "$vpn_config" == *"/"* ]] || [[ "$vpn_config" == *".."* ]] || [ "$(basename -- "$vpn_config")" != "$vpn_config" ]; then
        bashio::log.error "Invalid expressvpn_config '${vpn_config}' — path traversal is not allowed"
        exit 1
    fi
    ovpn_file="${VPN_DIR}/${vpn_config}"
else
    ovpn_file=$(find "$VPN_DIR" -maxdepth 1 -name '*.ovpn' -type f 2>/dev/null | head -1 || true)
fi

if [ -z "$ovpn_file" ] || [ ! -f "$ovpn_file" ]; then
    bashio::log.error "No .ovpn config found in ${VPN_DIR}/ — skipping VPN"
    bashio::log.error "Download .ovpn files from https://www.expressvpn.com/setup#manual"
    exit 0
fi

resolved_vpn_dir=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$VPN_DIR")
resolved_ovpn=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$ovpn_file")
if [[ "$resolved_ovpn" != "${resolved_vpn_dir}/"* ]]; then
    bashio::log.error "Invalid VPN config '${ovpn_file}' — resolved path escapes ${VPN_DIR}/"
    exit 1
fi

bashio::log.info "Using VPN config: ${resolved_ovpn}"

# ---------------------------------------------------------------------------
# Write auth credentials file (mode 0600, no shell interpolation)
# ---------------------------------------------------------------------------
install -d -m 700 "$RUN_OPENVPN_DIR"
(
    umask 077
    printf '%s\n%s\n' "$vpn_user" "$vpn_pass" > "${RUN_OPENVPN_DIR}/auth.txt"
    chmod 600 "${RUN_OPENVPN_DIR}/auth.txt"
    printf '%s\n' "$resolved_ovpn" > "${RUN_OPENVPN_DIR}/config_path"
)

# ---------------------------------------------------------------------------
# Create tun device if missing
# ---------------------------------------------------------------------------
if [ "${EZ_HA_SKIP_TUN_SETUP:-0}" != "1" ] && [ ! -c "$TUN_DEV" ]; then
    mkdir -p "$(dirname "$TUN_DEV")"
    mknod "$TUN_DEV" c 10 200
    chmod 600 "$TUN_DEV"
fi

bashio::log.info "ExpressVPN setup complete — VPN service will start"
