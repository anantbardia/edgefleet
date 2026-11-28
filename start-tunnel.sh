#!/usr/bin/env bash
# ==============================================================================
# EdgeFleet — Instant Cloud & Local Tunnel Launcher (RaspController-ready)
# Usage:
#   ./start-tunnel.sh            # Start background tunnel & print live URL
#   ./start-tunnel.sh --fg       # Run tunnel in foreground
#   ./start-tunnel.sh status     # Check running tunnel status & URL
#   ./start-tunnel.sh stop       # Stop running tunnel
#   ./start-tunnel.sh logs       # Show tunnel logs
# ==============================================================================

set -u

# Resolve canonical script directory (even when invoked via symlink in /usr/local/bin)
_resolve_script() {
    local src="${BASH_SOURCE[0]}"
    if command -v readlink >/dev/null 2>&1; then
        local resolved
        resolved="$(readlink -f "$src" 2>/dev/null || true)"
        if [ -n "$resolved" ]; then
            echo "$resolved"
            return
        fi
    fi
    while [ -L "$src" ]; do
        local dir
        dir="$(cd -P "$(dirname "$src")" && pwd)"
        src="$(readlink "$src")"
        [[ "$src" != /* ]] && src="$dir/$src"
    done
    echo "$(cd -P "$(dirname "$src")" && pwd)/$(basename "$src")"
}

SCRIPT_PATH="$(_resolve_script)"
SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"

# Per-UID runtime directory avoids Debian Bookworm fs.protected_regular errors in /tmp
RUN_DIR="${TMPDIR:-/tmp}/edgefleet-tunnel-$(id -u)"
mkdir -p "$RUN_DIR"
chmod 700 "$RUN_DIR" 2>/dev/null || true

PID_FILE="$RUN_DIR/tunnel.pid"
LOG_FILE="$RUN_DIR/tunnel.log"
URL_FILE="$RUN_DIR/tunnel.url"
CF_EMPTY_CFG="$RUN_DIR/empty-cf.yml"
BACKEND_PID_FILE="$RUN_DIR/backend.pid"
BACKEND_LOG_FILE="$RUN_DIR/backend.log"

export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"

run_priv() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
        return $?
    elif command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
        sudo -n "$@"
        return $?
    fi
    return 1
}

is_pid_running() {
    local pid="$1"
    [ -n "$pid" ] && kill -0 "$pid" >/dev/null 2>&1
}

stop_existing_tunnel() {
    if [ -f "$PID_FILE" ]; then
        local old_pid
        old_pid="$(cat "$PID_FILE" 2>/dev/null || true)"
        if is_pid_running "$old_pid"; then
            kill "$old_pid" >/dev/null 2>&1 || true
            local i=0
            while is_pid_running "$old_pid" && [ "$i" -lt 10 ]; do
                sleep 0.3
                i=$((i + 1))
            done
            if is_pid_running "$old_pid"; then
                kill -9 "$old_pid" >/dev/null 2>&1 || true
            fi
        fi
        rm -f "$PID_FILE"
    fi
    rm -f "$URL_FILE"

    # Also clean up any stray quick-tunnel cloudflared owned by current user
    if command -v pkill >/dev/null 2>&1; then
        pkill -u "$(id -u)" -f "cloudflared tunnel .*--url http://127\.0\.0\.1:" >/dev/null 2>&1 || true
    fi
}

MODE="${1:-start}"

case "$MODE" in
    stop|--stop)
        stop_existing_tunnel
        echo "[✓] EdgeFleet cloud tunnel stopped."
        exit 0
        ;;
    status|--status)
        if [ -f "$PID_FILE" ] && is_pid_running "$(cat "$PID_FILE" 2>/dev/null || true)"; then
            echo "[✓] EdgeFleet tunnel is RUNNING (PID: $(cat "$PID_FILE"))"
            if [ -f "$URL_FILE" ]; then
                echo "    Public URL: $(cat "$URL_FILE")"
            fi
            exit 0
        else
            echo "[!] EdgeFleet tunnel is NOT running."
            exit 1
        fi
        ;;
    logs|--logs)
        if [ -f "$LOG_FILE" ]; then
            cat "$LOG_FILE"
        else
            echo "[!] No tunnel log found at $LOG_FILE"
        fi
        exit 0
        ;;
    start|restart|--bg|-d|--daemon|--fg|fg)
        ;;
    -h|--help|help)
        echo "Usage: $(basename "$0") [start|--fg|status|stop|logs]"
        exit 0
        ;;
    *)
        echo "Unknown option: $MODE"
        echo "Usage: $(basename "$0") [start|--fg|status|stop|logs]"
        exit 1
        ;;
esac

FOREGROUND=0
if [ "$MODE" = "--fg" ] || [ "$MODE" = "fg" ]; then
    FOREGROUND=1
fi

echo "=========================================================="
echo "          EdgeFleet — Gateway & Cloud Launcher            "
echo "=========================================================="

# 1. Display Current Network & Local Access Info
CURRENT_IPS="$(hostname -I 2>/dev/null || true)"
PRIMARY_IP="$(echo "$CURRENT_IPS" | awk '{print $1}')"
[ -z "$PRIMARY_IP" ] && PRIMARY_IP="127.0.0.1"
HOST_NAME="$(hostname 2>/dev/null || echo "raspberrypi")"

echo "[*] Local Gateway IP Address : http://${PRIMARY_IP}"
echo "[*] Zero-Config Local URL    : http://${HOST_NAME}.local"
echo "----------------------------------------------------------"

# 2. Detect & ensure healthy EdgeFleet API + frontend (/api/health == 200)
probe_health() {
    local target_port="$1"
    if command -v curl >/dev/null 2>&1; then
        local code
        code="$(curl -s --connect-timeout 2 --max-time 3 -o /dev/null -w "%{http_code}" "http://127.0.0.1:${target_port}/api/health" 2>/dev/null || echo "000")"
        [ "$code" = "200" ]
        return $?
    elif command -v python3 >/dev/null 2>&1; then
        python3 -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:${target_port}/api/health', timeout=2); exit(0 if r.status == 200 else 1)" >/dev/null 2>&1
        return $?
    fi
    return 1
}

detect_healthy_port() {
    if probe_health 80; then
        echo "80"
        return 0
    elif probe_health 8000; then
        echo "8000"
        return 0
    fi
    return 1
}

PORT=""
if ! PORT="$(detect_healthy_port)"; then
    echo "[!] Local EdgeFleet backend is not responding yet. Attempting auto-start..."

    # Try systemd services first (standard Raspberry Pi setup)
    if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files 2>/dev/null | grep -q "edgefleet-backend.service"; then
        run_priv systemctl start mosquitto >/dev/null 2>&1 || true
        run_priv systemctl start edgefleet-backend >/dev/null 2>&1 || true
        run_priv systemctl start nginx >/dev/null 2>&1 || true

        wait_i=0
        while [ "$wait_i" -lt 15 ]; do
            if PORT="$(detect_healthy_port)"; then
                break
            fi
            sleep 1
            wait_i=$((wait_i + 1))
        done
    fi

    # Fallback: start local uvicorn directly if running from cloned repo without systemd
    if [ -z "$PORT" ] && [ -d "$SCRIPT_DIR/backend/app" ]; then
        PY_BIN=""
        if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
            PY_BIN="$SCRIPT_DIR/.venv/bin/python"
        elif [ -x "/opt/edgefleet/.venv/bin/python" ]; then
            PY_BIN="/opt/edgefleet/.venv/bin/python"
        elif command -v python3 >/dev/null 2>&1; then
            PY_BIN="$(command -v python3)"
        fi

        if [ -n "$PY_BIN" ] && "$PY_BIN" -c "import uvicorn, fastapi" >/dev/null 2>&1; then
            echo "[*] Starting local EdgeFleet backend on 127.0.0.1:8000..."
            (
                cd "$SCRIPT_DIR/backend" || exit 1
                nohup "$PY_BIN" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 >"$BACKEND_LOG_FILE" 2>&1 </dev/null &
                echo $! >"$BACKEND_PID_FILE"
            )
            wait_i=0
            while [ "$wait_i" -lt 15 ]; do
                if probe_health 8000; then
                    PORT="8000"
                    break
                fi
                sleep 1
                wait_i=$((wait_i + 1))
            done
        fi
    fi
fi

if [ -z "$PORT" ]; then
    echo "[-] ERROR: EdgeFleet service is NOT healthy on port 80 or 8000."
    echo "    Run diagnostics before starting the public tunnel:"
    if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files 2>/dev/null | grep -q "edgefleet-backend.service"; then
        echo "      sudo systemctl status edgefleet-backend nginx mosquitto"
        echo "      sudo journalctl -u edgefleet-backend -n 30 --no-pager"
        if run_priv true >/dev/null 2>&1; then
            echo "--- Recent edgefleet-backend logs ---"
            run_priv journalctl -u edgefleet-backend -n 15 --no-pager 2>/dev/null || true
        fi
    elif [ -f "$BACKEND_LOG_FILE" ]; then
        echo "--- Recent backend log ($BACKEND_LOG_FILE) ---"
        tail -n 20 "$BACKEND_LOG_FILE" || true
    fi
    exit 1
fi

echo "[✓] Local EdgeFleet API & UI healthy on http://127.0.0.1:${PORT}"

# 3. Check system clock & DNS (Raspberry Pi has no RTC; skewed clocks break TLS)
SYS_YEAR="$(date +%Y 2>/dev/null || echo "2026")"
if [ "${SYS_YEAR:-2026}" -lt 2025 ]; then
    echo "[!] System clock looks behind (year=$SYS_YEAR); syncing NTP for TLS..."
    run_priv timedatectl set-ntp true >/dev/null 2>&1 || true
    sleep 2
fi

if ! getent hosts api.trycloudflare.com >/dev/null 2>&1; then
    echo "[!] DNS lookup for api.trycloudflare.com failed."
    if run_priv true >/dev/null 2>&1; then
        echo "[*] Applying public DNS fallback (1.1.1.1 / 8.8.8.8)..."
        printf "nameserver 1.1.1.1\nnameserver 8.8.8.8\n" | run_priv tee /etc/resolv.conf >/dev/null 2>&1 || true
    else
        echo "[!] Check Pi internet / DNS connectivity."
    fi
fi

# 4. Ensure cloudflared is installed (supports arm64, 32-bit armhf, armel, amd64, rootless fallback)
install_cloudflared() {
    local deb_arch=""
    if command -v dpkg >/dev/null 2>&1; then
        deb_arch="$(dpkg --print-architecture 2>/dev/null || true)"
    fi

    local arch
    arch="$(uname -m)"

    local pkg_name=""
    local bin_name=""
    case "${deb_arch:-$arch}" in
        arm64|aarch64)
            pkg_name="cloudflared-linux-arm64.deb"
            bin_name="cloudflared-linux-arm64"
            ;;
        armhf)
            pkg_name="cloudflared-linux-armhf.deb"
            bin_name="cloudflared-linux-armhf"
            ;;
        armv7l|armv6l|armel|arm)
            # On non-Debian or soft-float ARM; prefer armhf on armv7l if hard-float
            if [ "$arch" = "armv7l" ] && [ -e /lib/ld-linux-armhf.so.3 ]; then
                pkg_name="cloudflared-linux-armhf.deb"
                bin_name="cloudflared-linux-armhf"
            else
                pkg_name="cloudflared-linux-arm.deb"
                bin_name="cloudflared-linux-arm"
            fi
            ;;
        amd64|x86_64)
            pkg_name="cloudflared-linux-amd64.deb"
            bin_name="cloudflared-linux-amd64"
            ;;
        *)
            pkg_name="cloudflared-linux-amd64.deb"
            bin_name="cloudflared-linux-amd64"
            ;;
    esac

    local base_url="https://github.com/cloudflare/cloudflared/releases/latest/download"
    echo "[*] Downloading cloudflared (${bin_name})..."

    # Try apt/dpkg install if privileged and dpkg exists
    if command -v dpkg >/dev/null 2>&1 && command -v curl >/dev/null 2>&1 && run_priv true >/dev/null 2>&1; then
        local deb_tmp="$RUN_DIR/cloudflared.deb"
        if curl -fsSL --connect-timeout 10 --max-time 120 -o "$deb_tmp" "${base_url}/${pkg_name}"; then
            if run_priv dpkg -i "$deb_tmp" >/dev/null 2>&1 || { run_priv apt-get update -y >/dev/null 2>&1 && run_priv apt-get install -f -y >/dev/null 2>&1; }; then
                rm -f "$deb_tmp"
                if command -v cloudflared >/dev/null 2>&1; then
                    echo "[✓] cloudflared installed via package (${pkg_name})."
                    return 0
                fi
            fi
            rm -f "$deb_tmp"
        fi
    fi

    # Rootless / portable static binary fallback
    if command -v curl >/dev/null 2>&1; then
        local target_dir="$HOME/.local/bin"
        if [ "$(id -u)" -eq 0 ] || [ -w /usr/local/bin ]; then
            target_dir="/usr/local/bin"
        fi
        mkdir -p "$target_dir"
        if curl -fsSL --connect-timeout 10 --max-time 120 -o "$target_dir/cloudflared" "${base_url}/${bin_name}"; then
            chmod +x "$target_dir/cloudflared"
            echo "[✓] cloudflared binary installed to $target_dir/cloudflared."
            return 0
        fi
    fi
    return 1
}

if ! command -v cloudflared >/dev/null 2>&1; then
    echo "[!] cloudflared not found in PATH. Installing..."
    install_cloudflared || echo "[!] Could not install cloudflared automatically; will try SSH fallback."
fi

# 5. Launch Tunnel
stop_existing_tunnel

launch_detached() {
    local logfile="$1"
    shift
    if command -v setsid >/dev/null 2>&1; then
        nohup setsid "$@" >"$logfile" 2>&1 </dev/null &
    else
        nohup "$@" >"$logfile" 2>&1 </dev/null &
    fi
    echo $! >"$PID_FILE"
}

extract_cf_url() {
    grep -oE 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "$LOG_FILE" 2>/dev/null | head -n1 || true
}

extract_pinggy_url() {
    grep -oE 'https://[a-zA-Z0-9.-]+\.(a\.free\.pinggy\.link|pinggy\.link|pinggy\.io)' "$LOG_FILE" 2>/dev/null | head -n1 || true
}

start_cloudflared_detached() {
    local extra_args=("$@")
    # Isolate any pre-existing ~/.cloudflared/config.yml so quick tunnels never fail on named ingress rules
    printf "{}\n" >"$CF_EMPTY_CFG"
    : >"$LOG_FILE"

    launch_detached "$LOG_FILE" \
        cloudflared tunnel \
        --no-autoupdate \
        --config "$CF_EMPTY_CFG" \
        --url "http://127.0.0.1:${PORT}" \
        "${extra_args[@]}"

    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"

    local url=""
    local url_seen_at=-1
    local i=0
    while [ "$i" -lt 60 ]; do
        if ! is_pid_running "$pid"; then
            return 1
        fi

        if [ -z "$url" ]; then
            url="$(extract_cf_url)"
            if [ -n "$url" ]; then
                url_seen_at="$i"
            fi
        fi

        if [ -n "$url" ]; then
            if grep -q "Registered tunnel connection" "$LOG_FILE" 2>/dev/null; then
                break
            fi
            # Wait up to 8s (16 * 0.5s) after URL appears for edge tunnel registration
            if [ "$url_seen_at" -ge 0 ] && [ $((i - url_seen_at)) -ge 16 ]; then
                break
            fi
        fi

        sleep 0.5
        i=$((i + 1))
    done

    if [ -n "$url" ] && is_pid_running "$pid"; then
        echo "$url" >"$URL_FILE"
        return 0
    fi

    # Process hung or failed without producing URL
    stop_existing_tunnel
    return 1
}

if command -v cloudflared >/dev/null 2>&1; then
    if [ "$FOREGROUND" -eq 1 ]; then
        echo "[✓] Starting Cloudflare Tunnel in foreground (Ctrl+C to stop)..."
        printf "{}\n" >"$CF_EMPTY_CFG"
        exec cloudflared tunnel --no-autoupdate --config "$CF_EMPTY_CFG" --edge-ip-version 4 --protocol http2 --url "http://127.0.0.1:${PORT}"
    fi

    echo "[*] Starting Cloudflare Quick Tunnel (IPv4 + HTTP/2 for Pi stability)..."
    TUNNEL_OK=0

    # Attempt 1: HTTP/2 + IPv4 (resilient on mobile hotspots / CGNAT / Pi networks blocking QUIC UDP 7844)
    if start_cloudflared_detached --edge-ip-version 4 --protocol http2; then
        TUNNEL_OK=1
    else
        echo "[!] HTTP/2 attempt did not connect. Retrying with auto protocol & no-prechecks..."
        if start_cloudflared_detached --no-prechecks; then
            TUNNEL_OK=1
        fi
    fi

    if [ "$TUNNEL_OK" -eq 1 ]; then
        PUBLIC_URL="$(cat "$URL_FILE")"
        TUNNEL_PID="$(cat "$PID_FILE")"
        echo ""
        echo "=========================================================="
        echo "  [✓] EDGEFLEET CLOUDFLARE TUNNEL IS LIVE!"
        echo "=========================================================="
        echo "  Public URL : ${PUBLIC_URL}"
        echo "  Target     : http://127.0.0.1:${PORT}"
        echo "  Local LAN  : http://${PRIMARY_IP}$([ "$PORT" != "80" ] && echo ":${PORT}")"
        echo "  PID        : ${TUNNEL_PID} (runs safely in background)"
        echo "=========================================================="
        echo "  You can close RaspController or switch to your browser;"
        echo "  the tunnel stays active. To stop: starttunnel.sh stop"
        echo "=========================================================="
        exit 0
    fi

    echo "[!] Cloudflare Tunnel failed to establish. Recent log:"
    tail -n 15 "$LOG_FILE" 2>/dev/null || true
    echo ""
    echo "[*] Falling back to zero-cert SSH Tunnel (Pinggy)..."
fi

# 6. Pinggy SSH Fallback (non-interactive safe, backgrounded for RaspController)
if command -v ssh >/dev/null 2>&1; then
    if [ "$FOREGROUND" -eq 1 ]; then
        exec ssh -p 443 -o StrictHostKeyChecking=no -o ServerAliveInterval=30 -R0:127.0.0.1:${PORT} qr@a.pinggy.io
    fi

    : >"$LOG_FILE"
    launch_detached "$LOG_FILE" \
        ssh -p 443 \
        -o StrictHostKeyChecking=no \
        -o UserKnownHostsFile=/dev/null \
        -o BatchMode=yes \
        -o ExitOnForwardFailure=yes \
        -o ServerAliveInterval=30 \
        -T -R0:127.0.0.1:${PORT} qr@a.pinggy.io

    PID_PINGGY="$(cat "$PID_FILE" 2>/dev/null || true)"
    PINGGY_URL=""
    i=0
    while [ "$i" -lt 30 ]; do
        if ! is_pid_running "$PID_PINGGY"; then
            break
        fi
        PINGGY_URL="$(extract_pinggy_url)"
        if [ -n "$PINGGY_URL" ]; then
            echo "$PINGGY_URL" >"$URL_FILE"
            echo ""
            echo "=========================================================="
            echo "  [✓] EDGEFLEET FALLBACK TUNNEL IS LIVE!"
            echo "=========================================================="
            echo "  Public URL : ${PINGGY_URL}"
            echo "  PID        : ${PID_PINGGY} (background)"
            echo "=========================================================="
            exit 0
        fi
        sleep 0.5
        i=$((i + 1))
    done

    stop_existing_tunnel
    echo "[-] ERROR: Both Cloudflare and Pinggy tunnels failed."
    tail -n 15 "$LOG_FILE" 2>/dev/null || true
    exit 1
fi

echo "[-] ERROR: Neither cloudflared nor ssh is available."
exit 1
