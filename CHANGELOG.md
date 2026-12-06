# Changelog

## 0.0.10

- **Security:** Bind `ttyd` strictly to loopback (`127.0.0.1:18099`) behind a local Supervisor Ingress allowlist TCP proxy on port `8099` (`172.30.32.2` and loopback only)
- **Security:** Shell-quote all exported environment values in `/etc/profile.d/ha-env.sh` (`chmod 600`) and validate `ssh_port`
- **Security:** Store and migrate generated SSH keys in addon-private `/data/.ssh/` instead of `/config/.ssh/`, and use `StrictHostKeyChecking=accept-new` with persistent `known_hosts`
- **Security:** Mask `anthropic_api_key`, `ha_password`, and `expressvpn_password` as `password?` in addon schema and reject `expressvpn_config` path traversal
- **Fix:** Escape template and URL parameters in `ha` CLI (`areas` and `history`) and declare `niquests[socks]` and `rich` dependencies

## 0.0.9

- **New:** zsh as default shell with starship prompt, eza, fzf, syntax highlighting, autosuggestions, and history substring search
- **New:** Full Catppuccin Mocha color palette in ttyd terminal (was only bg/fg)
- **New:** Persistent zsh history across container restarts
- **New:** Addon icon and logo for HA addon store
- **Fix:** Logo now uses transparent background

## 0.0.7

- **Fix:** Claude Code auth (OAuth login) no longer lost on addon restart — set `CLAUDE_CONFIG_DIR=/data/claude-config` so credentials are written directly to persistent storage instead of relying on `$HOME` resolving to the symlinked path. Also export `HOME=/root` explicitly for consistency.

## 0.0.6

- **Fix:** `ha` CLI 401 Unauthorized — `SUPERVISOR_TOKEN` only works via the Supervisor proxy, not direct to `http://homeassistant:8123`. Changed `HA_URL` from `http://homeassistant:8123` to `http://supervisor/core` so API calls go through the Supervisor proxy where the token is valid.
- **New:** `browser-login` helper — authenticates agent-browser for HA dashboard access. Session persists in `/data/browser-profile` across restarts via `AGENT_BROWSER_PROFILE` env var.
- **New:** `ha_username` / `ha_password` addon config options for browser auth. Create a dedicated HA user without 2FA for the agent.
- Removed BETA label from the addon

## 0.0.5

- **Fix:** `cc` alias (`claude --dangerously-skip-permissions`) now works as root — set `IS_SANDBOX=1` since the addon container is a sandbox
- **Fix:** Terminal now opens in `/root` (home dir) instead of `/config`
- **Fix:** Claude Code auth (subscription login) now persists across addon restarts — improved `~/.claude` symlink handling to `/data/claude-config`

## 0.0.4

- **Fix:** Use Alpine's `chromium` package instead of Chrome for Testing (glibc) — fixes Docker build failure on Alpine/musl
- Set `AGENT_BROWSER_EXECUTABLE_PATH` and `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` env vars so both tools find chromium automatically
- Chromium + font/rendering deps now baked into the image (no more `install-browser` needed)

## 0.0.3

- **New skill:** `ez-ssh` — teaches agents how to SSH to the HA host, common paths, and host commands
- **New skill:** `ez-ui` — teaches agents how to access the HA web UI and use browser automation
- **New:** `agent-browser` pre-installed for headless browser automation
- **New:** `cc` alias — runs `claude --dangerously-skip-permissions`
- **New:** Auto-generate SSH key pair on first start; logs public key for easy setup with the SSH addon
- Renamed SSH env vars to `HA_SSH_HOST` / `HA_SSH_PORT` / `HA_SSH_USER` to avoid conflicts

## 0.0.2

- Add ExpressVPN support
- Rename addon to ez-ha

## 0.0.1

- Initial release — Home Assistant addon with Claude Code web terminal
