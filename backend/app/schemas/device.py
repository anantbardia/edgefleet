"""Device schemas."""

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


def _normalize_sensor_types(v: Any) -> Optional[List[str]]:
    """Normalize sensor_types from dict, JSON string, CSV string, or list into List[str]."""
    if v is None:
        return None
    if isinstance(v, list):
        return [str(item) for item in v if item is not None and str(item).strip()]
    if isinstance(v, dict):
        return [str(k) for k in v.keys() if k is not None and str(k).strip()]
    if isinstance(v, str):
        raw = v.strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            return _normalize_sensor_types(parsed)
        except Exception:
            return [part.strip() for part in raw.split(",") if part.strip()]
    return [str(v)]


class DeviceCreate(BaseModel):
    """Register a new device."""
    device_id: str = Field(min_length=1, max_length=128, pattern="^[a-zA-Z0-9_-]+$")
    name: str = Field(max_length=255, default="")
    mcu_family: str = Field(pattern="^(esp32|arduino_uno)$")
    board_variant: str = Field(max_length=100, default="")
    sensor_types: Optional[List[str]] = None
    serial_port: Optional[str] = None
    description: str = Field(max_length=1000, default="")

    @field_validator("sensor_types", mode="before")
    @classmethod
    def coerce_sensor_types(cls, v: Any) -> Optional[List[str]]:
        return _normalize_sensor_types(v)


class DeviceUpdate(BaseModel):
    """Update device metadata."""
    device_id: Optional[str] = Field(None, min_length=1, max_length=128, pattern="^[a-zA-Z0-9_-]+$")
    name: Optional[str] = Field(None, max_length=255)
    board_variant: Optional[str] = Field(None, max_length=100)
    sensor_types: Optional[List[str]] = None
    serial_port: Optional[str] = None
    description: Optional[str] = Field(None, max_length=1000)

    @field_validator("sensor_types", mode="before")
    @classmethod
    def coerce_sensor_types(cls, v: Any) -> Optional[List[str]]:
        return _normalize_sensor_types(v)


class DeviceResponse(BaseModel):
    """Device details response."""
    id: str
    device_id: str
    name: str
    mcu_family: str
    board_variant: str
    sensor_types: Optional[List[str]] = None
    firmware_version: Optional[str] = None
    is_online: bool
    last_seen: Optional[datetime] = None
    uptime_seconds: Optional[int] = None
    ip_address: Optional[str] = None
    serial_port: Optional[str] = None
    registered_at: datetime
    description: str
    is_mock: bool

    @field_validator("sensor_types", mode="before")
    @classmethod
    def coerce_sensor_types(cls, v: Any) -> Optional[List[str]]:
        return _normalize_sensor_types(v)

    model_config = {"from_attributes": True}


class DeviceStatusUpdate(BaseModel):
    """MQTT-driven device status update."""
    schema_version: str = "1.0"
    device_id: str
    status: str = Field(pattern="^(online|offline)$")
    firmware_version: Optional[str] = None
    uptime_seconds: Optional[int] = None
    ip_address: Optional[str] = None
    reset_reason: Optional[str] = None


class DeviceSummary(BaseModel):
    """Summary statistics for device inventory."""
    total: int
    online: int
    offline: int
    by_mcu_family: Dict[str, int]
