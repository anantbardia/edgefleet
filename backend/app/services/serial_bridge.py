"""Serial Telemetry Bridge for reading USB/cable telemetry from ESP32 & Arduino."""

import asyncio
import json
import logging
from typing import Any, Dict, Optional

from datetime import datetime, timezone
from sqlalchemy import select
from app.config import settings
from app.database.session import async_session_factory
from app.device_adapters.serial_manager import get_port_lock, list_available_ports
from app.models.device import Device
from app.services.telemetry_service import telemetry_service
from app.websocket.manager import ws_manager

logger = logging.getLogger("edgefleet.serial_bridge")


class SerialTelemetryBridge:
    """Async background bridge that reads incoming JSON telemetry lines over USB serial cable."""

    def __init__(self):
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._current_port: Optional[str] = None
        self._active_port: Optional[str] = None
        self._paused_ports: set[str] = set()
        self._port_released_event = asyncio.Event()
        self._port_released_event.set()

    async def pause_port(self, port: str, timeout: float = 3.0) -> None:
        """Pause telemetry reading on a port and wait until its OS serial handle is closed."""
        normalized = port.strip()
        self._paused_ports.add(normalized)
        if self._active_port == normalized:
            logger.info("Pause requested on %s; waiting for serial handle release...", normalized)
            try:
                await asyncio.wait_for(self._port_released_event.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                logger.warning("Timed out waiting for serial bridge to release %s", normalized)
            # Allow OS serial driver a brief settling window before avrdude/esptool opens port
            await asyncio.sleep(0.15)

    def resume_port(self, port: str) -> None:
        """Resume telemetry reading on a previously paused port."""
        self._paused_ports.discard(port.strip())

    def start(self, port: Optional[str] = None):
        """Start reading telemetry from specified port or auto-detected ESP port."""
        if self._running:
            return
        self._running = True
        self._current_port = port
        self._task = asyncio.create_task(self._read_loop())
        logger.info("Serial telemetry bridge started on port: %s", port or "auto")

    def stop(self):
        """Stop serial bridge."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
        logger.info("Serial telemetry bridge stopped.")

    async def _read_loop(self):
        """Main non-blocking async serial reading loop."""
        try:
            import serial
        except ImportError:
            logger.warning("pyserial not installed; serial telemetry bridge disabled.")
            self._running = False
            return

        baud = settings.ESP32_SERIAL_TELEMETRY_BAUD

        while self._running:
            target_port = self._current_port
            if not target_port:
                ports = list_available_ports()
                usb_ports = [
                    p for p in ports
                    if not p["port"].startswith(("/dev/ttyAMA", "/dev/ttyS"))
                ]
                candidates = [
                    p["port"] for p in usb_ports
                    if p.get("is_esp_candidate") or p.get("is_arduino_candidate")
                ] or [p["port"] for p in usb_ports]
                available_unpaused = [c for c in candidates if c.strip() not in self._paused_ports]
                if available_unpaused:
                    target_port = available_unpaused[0]

            if not target_port:
                # No unpaused ports connected yet, retry in 2 seconds
                await asyncio.sleep(2.0)
                continue

            normalized_port = target_port.strip()
            port_lock = get_port_lock(normalized_port)

            # Only read when port is not locked or paused by an active flash operation
            if port_lock.locked() or normalized_port in self._paused_ports:
                await asyncio.sleep(0.5)
                continue

            ser = None
            try:
                # Open serial port with short read timeout so pause/flash handoff is fast (<300ms)
                ser = serial.Serial(normalized_port, baud, timeout=0.25)
                self._active_port = normalized_port
                self._port_released_event.clear()
                logger.info("Connected to serial port %s at %d baud for telemetry ingestion", normalized_port, baud)

                # Immediately mark associated cable device (e.g. uno-001) as active upon physical connection
                try:
                    async with async_session_factory() as db:
                        res = await db.execute(
                            select(Device).where(
                                (Device.serial_port == normalized_port) |
                                ((Device.mcu_family == "arduino_uno") & (Device.device_id == "uno-001"))
                            )
                        )
                        cable_dev = res.scalars().first()
                        if cable_dev:
                            now = datetime.now(timezone.utc)
                            cable_dev.is_online = True
                            cable_dev.last_seen = now
                            cable_dev.serial_port = normalized_port
                            await db.commit()
                            await ws_manager.broadcast_device_status(device_id=cable_dev.device_id, is_online=True)
                            logger.info("Device %s marked ACTIVE on physical cable connection (%s)", cable_dev.device_id, normalized_port)
                except Exception as c_exc:
                    logger.debug("Notice: Initial serial cable device lookup: %s", c_exc)

                # Send query command to trigger immediate response if device is running edgefleet firmware
                try:
                    ser.write(b"INFO\n")
                except Exception:
                    pass

                while self._running:
                    # If flashing starts, release the serial port immediately so esptool/avrdude can flash
                    if port_lock.locked() or normalized_port in self._paused_ports:
                        logger.info("Flash lock/pause requested on %s, releasing serial port", normalized_port)
                        break

                    # Read a line from serial (in thread pool to prevent blocking asyncio loop)
                    line_bytes = await asyncio.to_thread(ser.readline)
                    if not line_bytes:
                        continue

                    line_str = line_bytes.decode("utf-8", errors="replace").strip()
                    if not line_str:
                        continue

                    # Look for JSON formatted telemetry
                    if line_str.startswith("{") and line_str.endswith("}"):
                        try:
                            data = json.loads(line_str)
                            device_id = data.get("device_id")
                            if device_id:
                                async with async_session_factory() as db:
                                    res = await db.execute(select(Device).where(Device.device_id == device_id))
                                    dev = res.scalar_one_or_none()
                                    now = datetime.now(timezone.utc)
                                    fw_ver = str(data.get("firmware_version") or data.get("version") or "1.0.0")

                                    if not dev:
                                        mcu = "arduino_uno" if "uno" in device_id.lower() else "esp32"
                                        dev = Device(
                                            device_id=device_id,
                                            name=device_id,
                                            mcu_family=mcu,
                                            board_variant="ATmega328P" if "uno" in device_id.lower() else "ESP32",
                                            firmware_version=fw_ver,
                                            serial_port=normalized_port,
                                            is_online=True,
                                            last_seen=now,
                                        )
                                        db.add(dev)
                                        await db.commit()
                                    else:
                                        dev.is_online = True
                                        dev.last_seen = now
                                        dev.serial_port = normalized_port
                                        await db.commit()

                                    # Extract metrics
                                    readings = data.get("readings")
                                    if not readings or not isinstance(readings, dict):
                                        readings = {k: v for k, v in data.items() if k not in ("schema_version", "device_id", "timestamp", "firmware_version", "event", "version", "baud")}

                                    await telemetry_service.ingest_reading(
                                        db=db,
                                        device_id=device_id,
                                        readings=readings,
                                        firmware_version=fw_ver,
                                    )
                                    await ws_manager.broadcast_device_status(device_id=device_id, is_online=True)
                                    logger.debug("Ingested cable telemetry for %s: %s", device_id, readings)
                        except json.JSONDecodeError:
                            logger.debug("Non-JSON serial line received: %s", line_str)
                        except Exception as exc:
                            logger.warning("Error ingesting serial telemetry: %s", exc)

            except Exception as exc:
                # Device unplugged or port inaccessible: mark device offline immediately
                logger.debug("Serial port %s disconnected or inaccessible: %s", normalized_port, exc)
                try:
                    async with async_session_factory() as db:
                        res = await db.execute(select(Device).where(Device.serial_port == normalized_port))
                        dev = res.scalar_one_or_none()
                        if dev and dev.is_online:
                            dev.is_online = False
                            await db.commit()
                            await ws_manager.broadcast_device_status(device_id=dev.device_id, is_online=False)
                            logger.info("Device %s marked OFFLINE on serial cable disconnect (%s)", dev.device_id, normalized_port)
                except Exception as db_exc:
                    logger.debug("Notice on serial disconnect cleanup: %s", db_exc)
                await asyncio.sleep(2.0)
            finally:
                if ser is not None:
                    try:
                        if ser.is_open:
                            ser.close()
                    except Exception:
                        pass
                if self._active_port == normalized_port:
                    self._active_port = None
                self._port_released_event.set()
                if normalized_port in self._paused_ports or port_lock.locked():
                    await asyncio.sleep(0.5)


serial_bridge = SerialTelemetryBridge()
