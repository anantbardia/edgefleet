#!/usr/bin/env bash
set -euo pipefail

# EdgeFleet Gateway Safe Update Script
# Backs up database, pulls latest code (if git repo), installs dependencies, migrates DB, and verifies health.

INSTALL_DIR="/opt/edgefleet"
BACKUP_DIR="/var/lib/edgefleet/backups"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)

echo "=== EdgeFleet Update: Starting ==="

if [[ $EUID -ne 0 ]]; then
   echo "Error: Must be run as root." >&2
   exit 1
fi

echo "[1/6] Backing up current database..."
mkdir -p "$BACKUP_DIR"
if [[ -f "$INSTALL_DIR/backend/edgefleet.db" ]]; then
    cp "$INSTALL_DIR/backend/edgefleet.db" "$BACKUP_DIR/edgefleet_db_backup_$TIMESTAMP.db"
    echo "Database snapshot saved to $BACKUP_DIR/edgefleet_db_backup_$TIMESTAMP.db"
fi

echo "[2/6] Stopping EdgeFleet services..."
systemctl stop edgefleet-backend.service || true

if [[ -d "$INSTALL_DIR/.git" ]]; then
    echo "[3/6] Pulling latest code from Git..."
    git -C "$INSTALL_DIR" pull --ff-only
else
    echo "[3/6] Skipping git pull ($INSTALL_DIR is not a git clone)."
fi

# Ensure shell scripts keep LF endings and executable permissions
find "$INSTALL_DIR" -maxdepth 3 -name "*.sh" -type f -exec sed -i 's/\r$//' {} + -exec chmod +x {} +
ln -sf "$INSTALL_DIR/start-tunnel.sh" /usr/local/bin/starttunnel.sh
ln -sf "$INSTALL_DIR/start-tunnel.sh" /usr/local/bin/start-tunnel.sh

echo "[4/6] Updating Python packages..."
"$INSTALL_DIR/.venv/bin/pip" install --timeout 100 --retries 10 -r "$INSTALL_DIR/backend/requirements.txt"

echo "[5/6] Running Alembic migrations as edgefleet user..."
chown -R edgefleet:edgefleet "$INSTALL_DIR"
cd "$INSTALL_DIR/backend"
if [[ -f "$INSTALL_DIR/backend/edgefleet.db" ]]; then
    HAS_USERS=$(sqlite3 "$INSTALL_DIR/backend/edgefleet.db" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='users';" 2>/dev/null || echo "0")
    HAS_ALEMBIC=$(sqlite3 "$INSTALL_DIR/backend/edgefleet.db" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='alembic_version';" 2>/dev/null || echo "0")
    if [[ "$HAS_USERS" == "1" && "$HAS_ALEMBIC" == "0" ]]; then
        sudo -u edgefleet "$INSTALL_DIR/.venv/bin/alembic" stamp 001_initial_schema
    fi
fi
sudo -u edgefleet "$INSTALL_DIR/.venv/bin/alembic" upgrade head

echo "Ensuring default prototype devices and demo releases exist..."
sudo -u edgefleet "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/scripts/seed_default_devices.py" || true

echo "[6/6] Syncing service configs, restarting, and verifying health..."
cp "$INSTALL_DIR/deploy/raspberry-pi/edgefleet-backend.service" /etc/systemd/system/
cp "$INSTALL_DIR/deploy/raspberry-pi/nginx-edgefleet.conf" /etc/nginx/sites-available/edgefleet.conf
ln -sf /etc/nginx/sites-available/edgefleet.conf /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx
systemctl daemon-reload
systemctl start edgefleet-backend.service
sleep 3

HEALTH=$(curl -s --retry 4 --retry-connrefused --retry-delay 1 http://127.0.0.1/api/health || echo "FAILED")
echo "Health status response: $HEALTH"

echo "=== EdgeFleet Update: Finished Successfully ==="
