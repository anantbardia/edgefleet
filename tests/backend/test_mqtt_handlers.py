"""Tests for MQTT message routing and schema ingestion."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device
from app.models.telemetry import TelemetryReading
from app.mqtt import handlers


@pytest.mark.asyncio
async def test_handle_telemetry_ingestion(db_session: AsyncSession, test_esp32_device):
    # Store IDs as local variables before any async session operations
    dev_id = test_esp32_device.device_id
    dev_pk = test_esp32_device.id

    payload = {
        "schema_version": "1.0",
        "timestamp": "2026-10-19T22:00:00Z",
        "firmware_version": "1.0.0",
        "readings": {"temperature": 25.4, "humidity": 60.1},
    }

    await handlers.handle_telemetry(dev_id, payload)

    # Query in fresh transaction using dev_pk string
    res = await db_session.execute(
        select(TelemetryReading).where(TelemetryReading.device_id == dev_pk)
    )
    reading = res.scalar_one_or_none()
    assert reading is not None
    assert reading.readings["temperature"] == 25.4


@pytest.mark.asyncio
async def test_handle_status_offline_lwt(db_session: AsyncSession, test_esp32_device):
    dev_id = test_esp32_device.device_id

    payload = {
        "status": "offline",
        "uptime_seconds": 120,
    }

    await handlers.handle_status(dev_id, payload)

    # Query in fresh transaction using dev_id string
    res = await db_session.execute(
        select(Device.is_online).where(Device.device_id == dev_id)
    )
    is_online = res.scalar_one()
    assert is_online is False


@pytest.mark.asyncio
async def test_handle_status_and_telemetry_multiple_aliases_no_crash(db_session: AsyncSession):
    """Regression test: multiple ESP32 alias rows must not cause MultipleResultsFound."""
    d1 = Device(device_id="esp32-c3-mini", name="Mini", mcu_family="esp32", board_variant="ESP32-C3", is_online=False)
    d2 = Device(device_id="esp32-c3-01", name="C3-01", mcu_family="esp32", board_variant="ESP32-C3", is_online=False)
    db_session.add_all([d1, d2])
    await db_session.commit()

    await handlers.handle_status("esp32-c3-mini", {"status": "online", "ip_address": "10.25.24.209", "firmware_version": "1.1.0"})
    await handlers.handle_telemetry("esp32-c3-mini", {"firmware_version": "1.1.0", "readings": {"temperature": 31.5}})

    db_session.expire_all()
    res = await db_session.execute(select(Device).where(Device.device_id == "esp32-c3-mini"))
    updated = res.scalar_one()
    assert updated.is_online is True
    assert updated.ip_address == "10.25.24.209"
    assert updated.firmware_version == "1.1.0"

    # Also verify brand-new device auto-registers on online status
    await handlers.handle_status("esp32-brand-new", {"status": "online", "firmware_version": "1.0.0"})
    new_res = await db_session.execute(select(Device).where(Device.device_id == "esp32-brand-new"))
    new_dev = new_res.scalar_one_or_none()
    assert new_dev is not None
    assert new_dev.is_online is True
