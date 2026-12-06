#!/usr/bin/env bash
# One-time setup: env vars, persistent config, SSH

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
ROOT_DIR="${EZ_HA_ROOT_DIR:-/root}"
HA_ENV_FILE="${EZ_HA_ENV_FILE:-/etc/profile.d/ha-env.sh}"
PASSWD_FILE="${EZ_HA_PASSWD_FILE:-/etc/passwd}"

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

# ---------------------------------------------------------------------------
# Persist Claude Code config (auth, settings) across container restarts
#
# Claude Code stores credentials at $CLAUDE_CONFIG_DIR/.credentials.json
# (plaintext file on Linux, keychain on macOS). By pointing CLAUDE_CONFIG_DIR
# at /data (which HA addons persist), auth survives addon restarts.
# ---------------------------------------------------------------------------
mkdir -p "${DATA_DIR}/claude-config"
if [ -d "${ROOT_DIR}/.claude" ] && [ ! -L "${ROOT_DIR}/.claude" ]; then
    cp -a "${ROOT_DIR}/.claude/." "${DATA_DIR}/claude-config/" 2>/dev/null || true
fi
rm -rf "${ROOT_DIR}/.claude"
mkdir -p "${ROOT_DIR}"
ln -sf "${DATA_DIR}/claude-config" "${ROOT_DIR}/.claude"

# ---------------------------------------------------------------------------
# Build /etc/profile.d/ha-env.sh (overwrite each start — mode 0600, root-only)
# ---------------------------------------------------------------------------
mkdir -p "$(dirname "$HA_ENV_FILE")"
(
    umask 077
    : > "$HA_ENV_FILE"
    chmod 600 "$HA_ENV_FILE"
    printf 'export %s=%q\n' \
        HOME "${ROOT_DIR}" \
        CLAUDE_CONFIG_DIR "${DATA_DIR}/claude-config" \
        HA_URL "http://supervisor/core" \
        HA_TOKEN "${SUPERVISOR_TOKEN:-}" \
        SUPERVISOR_TOKEN "${SUPERVISOR_TOKEN:-}" \
        IS_SANDBOX "1" \
        >> "$HA_ENV_FILE"
)

# Anthropic API key (from addon options)
api_key=$(bashio::config 'anthropic_api_key' '')
if [ -n "$api_key" ]; then
    printf 'export %s=%q\n' ANTHROPIC_API_KEY "$api_key" >> "$HA_ENV_FILE"
fi

# ---------------------------------------------------------------------------
# Migrate legacy SSH keys out of shared /config/.ssh into addon-private /data/.ssh
# ---------------------------------------------------------------------------
if [ -f "${CONFIG_DIR}/.ssh/id_ed25519" ] && [ ! -f "${DATA_DIR}/.ssh/id_ed25519" ]; then
    install -d -m 700 "${DATA_DIR}/.ssh"
    mv "${CONFIG_DIR}/.ssh/id_ed25519" "${DATA_DIR}/.ssh/id_ed25519"
    chmod 600 "${DATA_DIR}/.ssh/id_ed25519"
    if [ -f "${CONFIG_DIR}/.ssh/id_ed25519.pub" ]; then
        mv "${CONFIG_DIR}/.ssh/id_ed25519.pub" "${DATA_DIR}/.ssh/id_ed25519.pub"
        chmod 644 "${DATA_DIR}/.ssh/id_ed25519.pub"
    fi
    rmdir "${CONFIG_DIR}/.ssh" 2>/dev/null || true
    bashio::log.info "Migrated SSH key pair from ${CONFIG_DIR}/.ssh to ${DATA_DIR}/.ssh"
fi

# ---------------------------------------------------------------------------
# SSH setup (optional — only if user configured ssh_host)
# ---------------------------------------------------------------------------
ssh_host=$(bashio::config 'ssh_host' '')
if [ -n "$ssh_host" ]; then
    ssh_port=$(bashio::config 'ssh_port' '22')
    ssh_user=$(bashio::config 'ssh_username' 'root')

    if ! [[ "$ssh_port" =~ ^[0-9]+$ ]] || [ "$ssh_port" -lt 1 ] || [ "$ssh_port" -gt 65535 ]; then
        bashio::log.error "Invalid ssh_port '${ssh_port}' — must be an integer between 1 and 65535; skipping SSH setup"
    else
        install -d -m 700 "${DATA_DIR}/.ssh"
        install -d -m 700 "${ROOT_DIR}/.ssh"

        # Generate SSH key pair if none exists (persisted in addon-private /data/.ssh/)
        if [ ! -f "${DATA_DIR}/.ssh/id_ed25519" ]; then
            ssh-keygen -t ed25519 -f "${DATA_DIR}/.ssh/id_ed25519" -N "" -C "ez-ha-addon" >/dev/null
            chmod 600 "${DATA_DIR}/.ssh/id_ed25519"
            chmod 644 "${DATA_DIR}/.ssh/id_ed25519.pub"
            bashio::log.info "Generated SSH key pair. Add this public key to your SSH addon's authorized_keys:"
            bashio::log.info "$(cat "${DATA_DIR}/.ssh/id_ed25519.pub")"
        fi

        # Copy key into root's .ssh directory
        cp "${DATA_DIR}/.ssh/id_ed25519" "${ROOT_DIR}/.ssh/id_ed25519"
        chmod 600 "${ROOT_DIR}/.ssh/id_ed25519"
        if [ -f "${DATA_DIR}/.ssh/id_ed25519.pub" ]; then
            cp "${DATA_DIR}/.ssh/id_ed25519.pub" "${ROOT_DIR}/.ssh/id_ed25519.pub"
            chmod 644 "${ROOT_DIR}/.ssh/id_ed25519.pub"
        fi

        if [ -f "${DATA_DIR}/.ssh/id_rsa" ]; then
            cp "${DATA_DIR}/.ssh/id_rsa" "${ROOT_DIR}/.ssh/id_rsa"
            chmod 600 "${ROOT_DIR}/.ssh/id_rsa"
        fi

        ssh_key_path="${DATA_DIR}/.ssh/id_ed25519"
        ssh_known_hosts="${DATA_DIR}/.ssh/known_hosts"
        ssh_key_sq=${ssh_key_path//\'/\'\\\'\'}
        ssh_kh_sq=${ssh_known_hosts//\'/\'\\\'\'}

        {
            printf 'export %s=%q\n' \
                HA_SSH_HOST "$ssh_host" \
                HA_SSH_PORT "$ssh_port" \
                HA_SSH_USER "$ssh_user"
            printf '%s\n' "alias ssh-ha='ssh -i ${ssh_key_sq} -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=${ssh_kh_sq} -p \"\${HA_SSH_PORT}\" -- \"\${HA_SSH_USER}@\${HA_SSH_HOST}\"'"
        } >> "$HA_ENV_FILE"
    fi
fi

# Browser profile — persist HA login session across restarts
printf 'export %s=%q\n' AGENT_BROWSER_PROFILE "${DATA_DIR}/browser-profile" >> "$HA_ENV_FILE"

# HA browser credentials (optional — for auto-login to HA frontend)
ha_user=$(bashio::config 'ha_username' '')
ha_pass=$(bashio::config 'ha_password' '')
if [ -n "$ha_user" ] && [ -n "$ha_pass" ]; then
    printf 'export %s=%q\n' \
        HA_BROWSER_USER "$ha_user" \
        HA_BROWSER_PASS "$ha_pass" \
        >> "$HA_ENV_FILE"
fi

# cc alias — claude with no permission prompts
printf '%s\n' "alias cc='claude --dangerously-skip-permissions'" >> "$HA_ENV_FILE"

chmod 600 "$HA_ENV_FILE"

# ---------------------------------------------------------------------------
# Copy CLAUDE.md into /config if not already there
# ---------------------------------------------------------------------------
mkdir -p "${CONFIG_DIR}"
if [ ! -f "${CONFIG_DIR}/CLAUDE.md" ] && [ -f "${ROOT_DIR}/CLAUDE.md" ]; then
    cp "${ROOT_DIR}/CLAUDE.md" "${CONFIG_DIR}/CLAUDE.md"
fi

# ---------------------------------------------------------------------------
# Zsh setup: persistent history, default shell
# ---------------------------------------------------------------------------
touch "${DATA_DIR}/zsh_history"
if [ -f "$PASSWD_FILE" ] && [ -w "$PASSWD_FILE" ]; then
    sed -i 's|^root:.*:/bin/ash$|root:x:0:0:root:/root:/bin/zsh|' "$PASSWD_FILE" 2>/dev/null || true
fi

bashio::log.info "ez-ha Claude Agent setup complete"
