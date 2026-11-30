"""Seed default prototype devices (Arduino Uno cable & ESP32-C3 Wi-Fi OTA) and clean demo firmware."""

import asyncio
import hashlib
import os
import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

# Always run from project root
project_root = Path(__file__).resolve().parent.parent
os.chdir(str(project_root))

# Add backend directory to sys.path
backend_path = project_root / "backend"
sys.path.insert(0, str(backend_path))

from sqlalchemy import delete, select
from app.config import settings
from app.database.session import async_session_factory, close_db, init_db
from app.models.deployment import DeploymentAudit, DeploymentJob
from app.models.device import Device
from app.models.firmware import FirmwareRelease
from app.models.user import User


async def seed_default_devices():
    """Register default Arduino Uno and ESP32-C3 devices and clean demo firmware."""
    print("Checking database schema...")
    await init_db()

    storage_dir = Path(settings.FIRMWARE_STORAGE_PATH)
    storage_dir.mkdir(parents=True, exist_ok=True)

    try:
        async with async_session_factory() as db:
            # Find default admin user ID for firmware attribution
            admin_res = await db.execute(select(User).where(User.role == "admin").limit(1))
            admin = admin_res.scalar_one_or_none()
            admin_id = admin.id if admin else str(uuid.uuid4())

            now = datetime.now(timezone.utc)

            # ── 1. Clear Old Test Firmware Releases & Old Jobs ───────────────────
            print("Cleaning up old test firmware releases and deployment logs...")
            await db.execute(delete(DeploymentAudit))
            await db.execute(delete(DeploymentJob))
            await db.execute(delete(FirmwareRelease))
            await db.commit()

            # Clean disk storage of previous test artifacts
            if storage_dir.exists():
                for old_f in storage_dir.iterdir():
                    if old_f.is_file():
                        try:
                            old_f.unlink()
                        except Exception:
                            pass

            # ── 2. Default Devices ──────────────────────────────────────────────
            default_devices = [
                Device(
                    id=str(uuid.uuid4()),
                    device_id="uno-001",
                    name="Arduino Uno (Cable)",
                    mcu_family="arduino_uno",
                    board_variant="atmega328p",
                    sensor_types=["light_lux", "vcc_mv", "loop_count"],
                    firmware_version="1.0.0",
                    is_online=False,
                    last_seen=None,
                    serial_port="/dev/ttyACM0",
                    registered_at=now,
                    metadata_extra={"baud": 115200, "interface": "usb_serial"},
                    description="Arduino Uno connected via USB cable to Raspberry Pi gateway.",
                    is_mock=False,
                ),
                Device(
                    id=str(uuid.uuid4()),
                    device_id="esp32-c3-mini",
                    name="ESP32-C3 SuperMini (Wi-Fi OTA)",
                    mcu_family="esp32",
                    board_variant="ESP32-C3",
                    sensor_types=["temperature", "wifi_rssi", "free_heap", "uptime_seconds"],
                    firmware_version="1.0.0",
                    is_online=False,
                    last_seen=None,
                    ip_address="10.235.58.199",
                    registered_at=now,
                    metadata_extra={"fota": "wi-fi_http_mqtt", "board": "esp32-c3-super-mini"},
                    description="ESP32-C3 SuperMini connected over Wi-Fi with wireless OTA flashing.",
                    is_mock=False,
                ),
            ]

            for d in default_devices:
                res = await db.execute(select(Device).where(Device.device_id == d.device_id))
                existing = res.scalar_one_or_none()
                if not existing:
                    db.add(d)
                    print(f"[✓] Added default device: {d.name} ({d.device_id})")
                else:
                    print(f"[*] Device already exists: {existing.name} ({existing.device_id})")

            # ── 3. Four Clean Production Demo Firmware Releases ─────────────────
            demo_files = [
                # ESP32-C3 Releases (for Wi-Fi OTA updates)
                {
                    "src": project_root / "firmware" / "esp32_c3_static_led.bin",
                    "dest_name": "esp32_c3_static_led.bin",
                    "version": "2.0.0",
                    "mcu_family": "esp32",
                    "target_boards": ["ESP32-C3", "esp32-c3-super-mini", "*"],
                    "notes": "ESP32-C3 Firmware v2.0.0: Holds onboard blue LED SOLID ON continuously via Wi-Fi OTA.",
                },
                {
                    "src": project_root / "firmware" / "esp32_c3_high_low_high.bin",
                    "dest_name": "esp32_c3_high_low_high.bin",
                    "version": "2.1.0",
                    "mcu_family": "esp32",
                    "target_boards": ["ESP32-C3", "esp32-c3-super-mini", "*"],
                    "notes": "ESP32-C3 Firmware v2.1.0: Pulses blue LED in HIGH-LOW-HIGH rhythm via Wi-Fi OTA.",
                },
                # Arduino Uno Releases (for USB cable flashing via avrdude)
                {
                    "src": project_root / "firmware" / "uno_static_led.hex",
                    "dest_name": "uno_static_led.hex",
                    "version": "2.0.0",
                    "mcu_family": "arduino_uno",
                    "target_boards": ["atmega328p", "*"],
                    "notes": "Arduino Uno Firmware v2.0.0: Holds Pin 13 onboard LED SOLID ON + real-time sensor telemetry.",
                },
                {
                    "src": project_root / "firmware" / "uno_high_low_high.hex",
                    "dest_name": "uno_high_low_high.hex",
                    "version": "2.1.0",
                    "mcu_family": "arduino_uno",
                    "target_boards": ["atmega328p", "*"],
                    "notes": "Arduino Uno Firmware v2.1.0: Pulses Pin 13 LED in HIGH-LOW-HIGH rhythm + sensor telemetry.",
                },
            ]

            for f_info in demo_files:
                src_path = f_info["src"]
                if not src_path.exists():
                    print(f"[!] Warning: File {src_path} not found.")
                    continue

                content = src_path.read_bytes()
                sha256 = hashlib.sha256(content).hexdigest()
                dest_path = storage_dir / f_info["dest_name"]

                shutil.copy2(src_path, dest_path)

                rel = FirmwareRelease(
                    id=str(uuid.uuid4()),
                    version=f_info["version"],
                    mcu_family=f_info["mcu_family"],
                    target_boards=f_info["target_boards"],
                    file_path=str(dest_path.resolve()),
                    file_size=len(content),
                    sha256=sha256,
                    build_id=f"{f_info['mcu_family']}-{f_info['version']}",
                    release_notes=f_info["notes"],
                    is_approved=True,
                    created_by=admin_id,
                    original_filename=f_info["dest_name"],
                )
                db.add(rel)
                print(f"[✓] Registered clean approved firmware: {f_info['mcu_family']} v{f_info['version']} ({f_info['dest_name']})")

            await db.commit()
            print("Successfully cleaned old versions and seeded fresh prototype releases!")

    finally:
        await close_db()


if __name__ == "__main__":
    asyncio.run(seed_default_devices())
