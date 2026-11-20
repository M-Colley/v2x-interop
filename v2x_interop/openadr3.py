"""OpenADR 3.0 & UK DSO dynamic flexibility event codec."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "OpenADR3SignalType",
    "OpenADR3Interval",
    "OpenADR3Event",
    "ResolvedGridSignals",
    "resolve_openadr3_signals",
]

OpenADR3SignalType = Literal[
    "PRICE",
    "EXPORT_PRICE",
    "IMPORT_CAPACITY_LIMIT",
    "EXPORT_CAPACITY_LIMIT",
    "DISPATCH_SETPOINT",
    "CARBON_INTENSITY",
    "ALERT_ISLANDED",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OpenADR3Interval(_Model):
    """Single timed payload interval inside an OpenADR 3.0 event."""

    start_s: float = Field(ge=0.0)
    duration_s: float = Field(gt=0.0)
    value: float

    @property
    def end_s(self) -> float:
        return self.start_s + self.duration_s


class OpenADR3Event(_Model):
    """OpenADR 3.0 VEN/VTN event targeting a feeder, zone, or site."""

    event_id: str
    program_id: str = "UK-DSO-FLEX"
    target_zone: str = "*"
    signal_type: OpenADR3SignalType
    priority: int = Field(default=1, ge=0)
    intervals: list[OpenADR3Interval] = Field(min_length=1)


@dataclass(frozen=True)
class ResolvedGridSignals:
    """Active OpenADR 3.0 / DSO signals resolved at a simulation timestamp for one zone."""

    import_price_gbp_per_kwh: float | None = None
    export_price_gbp_per_kwh: float | None = None
    import_limit_kw: float | None = None
    export_limit_kw: float | None = None
    dispatch_setpoint_kw: float | None = None
    carbon_intensity_gco2_per_kwh: float | None = None
    islanded: bool = False


def resolve_openadr3_signals(
    events: list[OpenADR3Event],
    t_s: float,
    zone: str = "*",
) -> ResolvedGridSignals:
    """Resolve highest-priority active OpenADR 3.0 intervals for ``zone`` at ``t_s``."""
    picked: dict[OpenADR3SignalType, tuple[int, float]] = {}
    for ev in events:
        if ev.target_zone not in ("*", zone):
            continue
        for iv in ev.intervals:
            if iv.start_s <= t_s < iv.end_s:
                prev = picked.get(ev.signal_type)
                if prev is None or ev.priority <= prev[0]:
                    picked[ev.signal_type] = (ev.priority, iv.value)
    island = picked.get("ALERT_ISLANDED")
    return ResolvedGridSignals(
        import_price_gbp_per_kwh=picked["PRICE"][1] if "PRICE" in picked else None,
        export_price_gbp_per_kwh=picked["EXPORT_PRICE"][1] if "EXPORT_PRICE" in picked else None,
        import_limit_kw=0.0
        if (island and island[1] > 0.5)
        else (picked["IMPORT_CAPACITY_LIMIT"][1] if "IMPORT_CAPACITY_LIMIT" in picked else None),
        export_limit_kw=picked["EXPORT_CAPACITY_LIMIT"][1] if "EXPORT_CAPACITY_LIMIT" in picked else None,
        dispatch_setpoint_kw=picked["DISPATCH_SETPOINT"][1] if "DISPATCH_SETPOINT" in picked else None,
        carbon_intensity_gco2_per_kwh=picked["CARBON_INTENSITY"][1] if "CARBON_INTENSITY" in picked else None,
        islanded=bool(island and island[1] > 0.5),
    )
