"""Shared domain types for the DWH -> ThetaRay gateway."""
from typing import Required, TypedDict


class MonitoringRow(TypedDict):
    """One row from v_dailymonitoring, serialized to JSON-safe Python types."""

    record_key: str
    day: str            # ISO date string: "YYYY-MM-DD"
    client_id: int
    client_name: str
    tx_count: int
    tx_sum: float
    login_count: int
    unique_devices_count: int
    devices: list[str]


class ApiResult(TypedDict, total=False):
    """Response item returned by the ThetaRay API for a single record."""

    record_key: Required[str]
    status: Required[str]
    id: int             # external ID (primary field)
    external_id: int    # alias used by some API versions
