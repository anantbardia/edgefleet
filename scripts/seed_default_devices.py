"""Seed default prototype devices (Arduino Uno cable & ESP32-C3 Wi-Fi OTA) and demo firmware."""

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

from sqlalchemy import select
from app.config import settings
from app.database.session import async_session_factory, close_db, init_db
from app.models.device import Device
from app.models.firmware import FirmwareRelease
from app.models.user import User


async def seed_default_devices():
    """Register default Arduino Uno and ESP32-C3 devices and baseline firmware."""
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

            # ── 1. Default Devices ──────────────────────────────────────────────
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
                    ip_address=None,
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

            # ── 2. Demo Firmware Releases ────────────────────────────────────────
            demo_files = [
                {
                    "src": project_root / "demo_firmware" / "uno_demo_pin9_blink_v2.0.0.hex",
                    "dest_name": "uno_demo_pin9_blink_v2.0.0.hex",
                    "version": "2.0.0",
                    "mcu_family": "arduino_uno",
                    "target_boards": ["atmega328p", "*"],
                    "notes": "Pin 9 heartbeat blink + light sensor and internal VCC voltage telemetry stream.",
                },
                {
                    "src": project_root / "demo_firmware" / "esp32_c3_demo_blink_v1.1.0.bin",
                    "dest_name": "esp32_c3_demo_blink_v1.1.0.bin",
                    "version": "1.1.0",
                    "mcu_family": "esp32",
                    "target_boards": ["ESP32-C3", "esp32-c3-super-mini", "*"],
                    "notes": "Wireless Wi-Fi OTA firmware with 500ms LED blink (GPIO 8) and MQTT telemetry.",
                },
            ]

            for f_info in demo_files:
                src_path = f_info["src"]
                if not src_path.exists():
                    continue

                content = src_path.read_bytes()
                sha256 = hashlib.sha256(content).hexdigest()
                dest_path = storage_dir / f_info["dest_name"]

                # Copy binary into active firmware storage if not there
                if not dest_path.exists() or dest_path.stat().st_size != len(content):
                    shutil.copy2(src_path, dest_path)

                res = await db.execute(
                    select(FirmwareRelease).where(
                        FirmwareRelease.mcu_family == f_info["mcu_family"],
                        FirmwareRelease.version == f_info["version"],
                    )
                )
                existing_rel = res.scalar_one_or_none()
                if not existing_rel:
                    rel = FirmwareRelease(
                        id=str(uuid.uuid4()),
                        version=f_info["version"],
                        mcu_family=f_info["mcu_family"],
                        target_boards=f_info["target_boards"],
                        file_path=str(dest_path.resolve()),
                        file_size=len(content),
                        sha256=sha256,
                        build_id=f"demo-{f_info['version']}",
                        release_notes=f_info["notes"],
                        is_approved=True,
                        created_by=admin_id,
                        original_filename=f_info["dest_name"],
                    )
                    db.add(rel)
                    print(f"[✓] Added approved demo firmware: {f_info['mcu_family']} v{f_info['version']}")
                else:
                    # Ensure existing release points to valid file
                    existing_rel.file_path = str(dest_path.resolve())
                    existing_rel.is_approved = True

            await db.commit()
            print("Default devices and firmware releases successfully seeded!")
    finally:
        await close_db()


if __name__ == "__main__":
    asyncio.run(seed_default_devices())
