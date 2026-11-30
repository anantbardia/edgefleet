#!/usr/bin/env bash
set -euo pipefail

# EdgeFleet Raspberry Pi 4 Gateway Installer
# Target: Raspberry Pi OS 64-bit / 32-bit (Debian Bookworm/Bullseye)

echo "=== EdgeFleet Gateway Installation ==="

if [[ $EUID -ne 0 ]]; then
   echo "Error: This script must be run as root (e.g. sudo bash install.sh)" >&2
   exit 1
fi

INSTALL_DIR="/opt/edgefleet"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
FIRMWARE_DIR="/var/lib/edgefleet/firmware"
BACKUP_DIR="/var/lib/edgefleet/backups"
LOG_DIR="/var/log/edgefleet"

echo "[1/8] Updating apt repositories and installing system dependencies..."
apt-get update -y
apt-get install -y --no-install-recommends \
    python3 \
    python3-venv \
    python3-pip \
    nginx \
    mosquitto \
    mosquitto-clients \
    avrdude \
    jq \
    curl \
    ca-certificates \
    openssl \
    sqlite3 \
    openssh-client \
    rsync

echo "[2/8] Creating edgefleet system user..."
if ! id "edgefleet" &>/dev/null; then
    useradd -r -s /bin/false -d "$INSTALL_DIR" -G dialout edgefleet
    echo "Created user 'edgefleet' with 'dialout' serial permissions."
else
    usermod -a -G dialout edgefleet || true
fi

echo "[3/8] Syncing EdgeFleet codebase and setting up directories..."
mkdir -p "$INSTALL_DIR"
mkdir -p "$FIRMWARE_DIR"
mkdir -p "$BACKUP_DIR"
mkdir -p "$LOG_DIR"

if [[ "$REPO_ROOT" != "$INSTALL_DIR" ]]; then
    echo "Copying repository from $REPO_ROOT to $INSTALL_DIR..."
    rsync -a \
        --exclude='.git' \
        --exclude='.venv' \
        --exclude='node_modules' \
        --exclude='.env' \
        --exclude='*.db' \
        --exclude='*.db-wal' \
        --exclude='*.db-shm' \
        --exclude='firmware_storage' \
        --exclude='__pycache__' \
        --exclude='.pytest_cache' \
        "$REPO_ROOT/" "$INSTALL_DIR/"
fi

mkdir -p "$INSTALL_DIR/backend"
mkdir -p "$INSTALL_DIR/frontend/dist"

# Ensure LF line endings and executable bit on all shell scripts
find "$INSTALL_DIR" -maxdepth 3 -name "*.sh" -type f -exec sed -i 's/\r$//' {} + -exec chmod +x {} +

# Make starttunnel.sh / start-tunnel.sh runnable from anywhere (e.g. RaspController)
ln -sf "$INSTALL_DIR/start-tunnel.sh" /usr/local/bin/starttunnel.sh
ln -sf "$INSTALL_DIR/start-tunnel.sh" /usr/local/bin/start-tunnel.sh
if [[ -f "$INSTALL_DIR/start-demo.sh" ]]; then
    ln -sf "$INSTALL_DIR/start-demo.sh" /usr/local/bin/start-demo.sh
fi

echo "[4/8] Deploying Python virtual environment..."
if [[ ! -d "$INSTALL_DIR/.venv" ]]; then
    python3 -m venv "$INSTALL_DIR/.venv"
fi

# Use PyPI with high timeout/retries to prevent piwheels.org stalls or dropped connections
"$INSTALL_DIR/.venv/bin/pip" install --timeout 100 --retries 10 --upgrade pip || true
if [[ -f "$INSTALL_DIR/backend/requirements.txt" ]]; then
    "$INSTALL_DIR/.venv/bin/pip" install --timeout 100 --retries 10 -r "$INSTALL_DIR/backend/requirements.txt"
else
    echo "Error: $INSTALL_DIR/backend/requirements.txt not found!" >&2
    exit 1
fi

echo "[5/8] Configuring environment and udev hardware rules..."
SECRET=$(openssl rand -hex 32 2>/dev/null || date +%s | sha256sum | head -c 64)
if [[ ! -f "$INSTALL_DIR/.env" ]]; then
    cat <<EOF > "$INSTALL_DIR/.env"
APP_NAME=EdgeFleet Gateway
APP_VERSION=0.1.0
ENVIRONMENT=production
DEBUG=false
LOG_LEVEL=INFO
SECRET_KEY=$SECRET

DATABASE_URL=sqlite+aiosqlite:///$INSTALL_DIR/backend/edgefleet.db

MQTT_HOST=127.0.0.1
MQTT_PORT=1883
MQTT_USERNAME=
MQTT_PASSWORD=
MQTT_CLIENT_ID=edgefleet-gateway-backend

ACCESS_TOKEN_EXPIRE_MINUTES=60
REFRESH_TOKEN_EXPIRE_DAYS=7
ADMIN_EMAIL=admin@edgefleet.local

FIRMWARE_STORAGE_PATH=$FIRMWARE_DIR
MAX_UPLOAD_SIZE_MB=32

CORS_ORIGINS=http://localhost,http://127.0.0.1,http://localhost:8000,http://127.0.0.1:8000

TELEMETRY_RETENTION_DAYS=30
HEARTBEAT_TIMEOUT_SECONDS=90

DEPLOYMENT_CONCURRENCY_LIMIT=1
DEPLOYMENT_TIMEOUT_SECONDS=300

AVRDUDE_PATH=/usr/bin/avrdude
ARDUINO_SERIAL_PORT_PATTERNS=/dev/ttyACM*,/dev/ttyUSB*
ESP32_SERIAL_PORT_PATTERNS=/dev/ttyUSB*,/dev/ttyACM*
ESP32_SERIAL_BAUD_RATE=460800
ESP32_SERIAL_APP_OFFSET=0x10000
ESP32_SERIAL_CHIP=auto
ESP32_SERIAL_TELEMETRY_BAUD=115200

CLOUD_ENABLED=false
CLOUD_API_URL=
CLOUD_API_KEY=
CLOUD_SYNC_INTERVAL_SECONDS=60
MOCK_MODE=false
EOF
else
    sed -i "s/CHANGE_ME_GENERATE_A_STRONG_SECRET/$SECRET/g" "$INSTALL_DIR/.env" || true
fi
chmod 600 "$INSTALL_DIR/.env"

# Deploy udev rules for USB serial access (ESP32 & Arduino Uno)
cat << 'EOF' > /etc/udev/rules.d/99-edgefleet.rules
# Silicon Labs CP2102 / CP2104 (ESP32)
SUBSYSTEM=="tty", ATTRS{idVendor}=="10c4", ATTRS{idProduct}=="ea60", MODE="0666", GROUP="dialout"
# WCH CH340 / CH341 (ESP32 / Arduino clones)
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="7523", MODE="0666", GROUP="dialout"
# Espressif Native USB-JTAG/Serial CDC
SUBSYSTEM=="tty", ATTRS{idVendor}=="303a", MODE="0666", GROUP="dialout"
# Arduino Uno
SUBSYSTEM=="tty", ATTRS{idVendor}=="2341", MODE="0666", GROUP="dialout"
EOF
udevadm control --reload-rules || true
udevadm trigger || true

chown -R edgefleet:edgefleet "$INSTALL_DIR" "$FIRMWARE_DIR" "$BACKUP_DIR" "$LOG_DIR"

echo "[6/8] Initializing database and admin credentials..."
cd "$INSTALL_DIR/backend"
DB_FILE="$INSTALL_DIR/backend/edgefleet.db"

# If database was created previously without Alembic tracking, stamp baseline safely before upgrading
if [[ -f "$DB_FILE" ]]; then
    HAS_USERS=$(sqlite3 "$DB_FILE" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='users';" 2>/dev/null || echo "0")
    HAS_ALEMBIC=$(sqlite3 "$DB_FILE" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='alembic_version';" 2>/dev/null || echo "0")
    if [[ "$HAS_USERS" == "1" && "$HAS_ALEMBIC" == "0" ]]; then
        sudo -u edgefleet "$INSTALL_DIR/.venv/bin/alembic" stamp 001_initial_schema
    fi
fi

sudo -u edgefleet "$INSTALL_DIR/.venv/bin/alembic" upgrade head

USER_COUNT=$(sqlite3 "$DB_FILE" "SELECT count(*) FROM users;" 2>/dev/null || echo "0")
if [[ "$USER_COUNT" == "0" ]]; then
    echo "Creating default admin account (admin@edgefleet.local / adminpassword123)..."
    sudo -u edgefleet "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/scripts/create_admin.py" \
        --email admin@edgefleet.local \
        --password adminpassword123
fi

# Seed default prototype devices (Arduino Uno & ESP32-C3 Mini) & demo firmware
echo "Seeding default prototype devices (Arduino Uno cable & ESP32-C3 Mini Wi-Fi OTA)..."
sudo -u edgefleet "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/scripts/seed_default_devices.py" || true

chown -R edgefleet:edgefleet "$INSTALL_DIR"

echo "[7/8] Installing cloudflared & configuring Mosquitto, Nginx, and Systemd..."
if ! command -v cloudflared >/dev/null 2>&1; then
    DEB_ARCH=$(dpkg --print-architecture 2>/dev/null || uname -m)
    case "$DEB_ARCH" in
        arm64|aarch64) CF_PKG="cloudflared-linux-arm64.deb" ;;
        armhf)         CF_PKG="cloudflared-linux-armhf.deb" ;;
        armel|arm)     CF_PKG="cloudflared-linux-arm.deb" ;;
        *)             CF_PKG="cloudflared-linux-amd64.deb" ;;
    esac
    if curl -fsSL --connect-timeout 10 -o /tmp/cloudflared.deb "https://github.com/cloudflare/cloudflared/releases/latest/download/${CF_PKG}"; then
        dpkg -i /tmp/cloudflared.deb || apt-get install -f -y
        rm -f /tmp/cloudflared.deb
    else
        echo "Warning: Could not pre-install cloudflared (offline?). starttunnel.sh will retry automatically."
    fi
fi

# Deploy systemd units
cp "$INSTALL_DIR/deploy/raspberry-pi/edgefleet-backend.service" /etc/systemd/system/
cp "$INSTALL_DIR/deploy/raspberry-pi/edgefleet-sync.service" /etc/systemd/system/

# Deploy Mosquitto config
mkdir -p /var/log/mosquitto /var/run/mosquitto /var/lib/mosquitto
chown -R mosquitto:mosquitto /var/log/mosquitto /var/run/mosquitto /var/lib/mosquitto 2>/dev/null || true
cp "$INSTALL_DIR/deploy/raspberry-pi/mosquitto-edgefleet.conf" /etc/mosquitto/conf.d/
systemctl daemon-reload
systemctl enable mosquitto
systemctl restart mosquitto || {
    echo "Notice: mosquitto restart had a warning, reloading..."
    systemctl reload mosquitto || true
}

# Deploy Nginx config
cp "$INSTALL_DIR/deploy/raspberry-pi/nginx-edgefleet.conf" /etc/nginx/sites-available/edgefleet.conf
ln -sf /etc/nginx/sites-available/edgefleet.conf /etc/nginx/sites-enabled/default
nginx -t
systemctl enable nginx
systemctl restart nginx

echo "[8/8] Enabling and starting EdgeFleet Backend..."
systemctl enable edgefleet-backend.service
systemctl restart edgefleet-backend.service

sleep 2
HTTP_CODE=$(curl -s --retry 5 --retry-connrefused --retry-delay 1 -o /dev/null -w "%{http_code}" http://127.0.0.1/api/health || echo "000")
echo ""
echo "=========================================================="
echo " EdgeFleet Installation Complete! (Health HTTP: $HTTP_CODE)"
echo "=========================================================="
echo " Local URL   : http://$(hostname -I | awk '{print $1}')"
echo " Cloud Tunnel: run 'starttunnel.sh' (works from RaspController)"
echo " Status check: bash $INSTALL_DIR/deploy/raspberry-pi/health-check.sh"
echo "=========================================================="
