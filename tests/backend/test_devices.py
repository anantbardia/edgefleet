"""Tests for device inventory and management."""

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_list_devices(client: AsyncClient, test_esp32_device, viewer_headers):
    resp = await client.get("/api/devices", headers=viewer_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] >= 1
    assert any(d["device_id"] == "esp32-test-01" for d in data["items"])


@pytest.mark.asyncio
async def test_get_device_detail(client: AsyncClient, test_esp32_device, viewer_headers):
    resp = await client.get(f"/api/devices/{test_esp32_device.device_id}", headers=viewer_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["device_id"] == test_esp32_device.device_id
    assert data["mcu_family"] == "esp32"


@pytest.mark.asyncio
async def test_register_device_admin(client: AsyncClient, admin_headers):
    payload = {
        "device_id": "esp32-created",
        "name": "Created ESP32",
        "mcu_family": "esp32",
        "board_variant": "esp32-c3-devkitm-1",
    }
    resp = await client.post("/api/devices", json=payload, headers=admin_headers)
    assert resp.status_code == 201
    data = resp.json()
    assert data["device_id"] == "esp32-created"


@pytest.mark.asyncio
async def test_update_device_metadata(client: AsyncClient, test_esp32_device, operator_headers):
    payload = {"name": "Renamed Node"}
    resp = await client.patch(
        f"/api/devices/{test_esp32_device.device_id}",
        json=payload,
        headers=operator_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Renamed Node"


@pytest.mark.asyncio
async def test_list_devices_with_legacy_dict_sensor_types(client: AsyncClient, db_session, viewer_headers):
    """Regression test: legacy dict sensor_types in DB must not 500 GET /api/devices."""
    from app.models.device import Device

    legacy_dev = Device(
        device_id="esp32-legacy-dict",
        name="Legacy Seeded Node",
        mcu_family="esp32",
        board_variant="esp32-c3-super-mini",
        sensor_types={"temperature": "float", "humidity": "float"},
        firmware_version="1.0.0",
        is_online=True,
    )
    db_session.add(legacy_dev)
    await db_session.commit()

    resp = await client.get("/api/devices", headers=viewer_headers)
    assert resp.status_code == 200
    items = resp.json()["items"]
    matched = next(d for d in items if d["device_id"] == "esp32-legacy-dict")
    assert matched["sensor_types"] == ["temperature", "humidity"]

    detail_resp = await client.get("/api/devices/esp32-legacy-dict", headers=viewer_headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["sensor_types"] == ["temperature", "humidity"]


@pytest.mark.asyncio
async def test_clear_serial_port_and_delete_device_cascade(
    client: AsyncClient, db_session, test_uno_device, admin_headers, operator_headers
):
    """Verify clearing serial_port to null and deleting a device with related records."""
    from app.models.alert import Alert
    from app.models.telemetry import TelemetryReading

    # Clear serial_port
    patch_resp = await client.patch(
        f"/api/devices/{test_uno_device.device_id}",
        json={"serial_port": None},
        headers=operator_headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["serial_port"] is None

    # Attach dependent telemetry + alert rows and verify delete cascades cleanly
    db_session.add(TelemetryReading(device_id=test_uno_device.id, readings={"vcc_mv": 5000}))
    db_session.add(Alert(device_id=test_uno_device.id, alert_type="test", severity="info", message="hi"))
    await db_session.commit()

    del_resp = await client.delete(f"/api/devices/{test_uno_device.device_id}", headers=admin_headers)
    assert del_resp.status_code == 204
