"""OCPP 2.0.1 / 2.1 Bidirectional Smart Charging & TransactionEvent wire codec."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from v2x_interop.iso15118_20 import BPTDynamicControlEnvelope, clamp_bpt_setpoint_kw

__all__ = [
    "OperationMode",
    "ChargingProfilePurpose",
    "ChargingSchedulePeriod",
    "ChargingSchedule",
    "ChargingProfile",
    "SetChargingProfileRequest",
    "SampledValue",
    "MeterValue",
    "TransactionEventRequest",
    "bpt_setpoint_to_ocpp21_profile",
    "ocpp21_profile_effective_power_kw",
]

OperationMode = Literal[
    "CentralSetpoint",
    "ExternalSetpoint",
    "ExternalLimits",
    "CentralFrequency",
    "LocalLoadBalancing",
    "Idle",
]

ChargingProfilePurpose = Literal[
    "ChargingStationExternalConstraints",
    "ChargingStationMaxProfile",
    "TxDefaultProfile",
    "TxProfile",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChargingSchedulePeriod(_Model):
    """OCPP 2.1 ``ChargingSchedulePeriodType`` with bidirectional V2X extensions."""

    start_period_s: int = Field(ge=0)
    limit_w: float = Field(ge=0.0, description="Upper import limit in Watts.")
    discharge_limit_w: float = Field(
        default=0.0,
        le=0.0,
        description="OCPP 2.1 negative bound for V2X export power in Watts (e.g. -7400.0).",
    )
    setpoint_w: float | None = Field(
        default=None,
        description="OCPP 2.1 CentralSetpoint active power target (+charge / -discharge in Watts).",
    )
    setpoint_reactive_var: float | None = None
    operation_mode: OperationMode = "CentralSetpoint"
    number_phases: int = Field(default=1, ge=1, le=3)

    def to_ocpp_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "startPeriod": self.start_period_s,
            "limit": round(self.limit_w, 2),
            "dischargeLimit": round(self.discharge_limit_w, 2),
            "operationMode": self.operation_mode,
            "numberPhases": self.number_phases,
        }
        if self.setpoint_w is not None:
            out["setpoint"] = round(self.setpoint_w, 2)
        if self.setpoint_reactive_var is not None:
            out["setpointReactive"] = round(self.setpoint_reactive_var, 2)
        return out

    @classmethod
    def from_ocpp_dict(cls, data: dict[str, Any]) -> ChargingSchedulePeriod:
        return cls(
            start_period_s=int(data["startPeriod"]),
            limit_w=float(data["limit"]),
            discharge_limit_w=float(data.get("dischargeLimit", 0.0)),
            setpoint_w=float(data["setpoint"]) if "setpoint" in data and data["setpoint"] is not None else None,
            setpoint_reactive_var=(
                float(data["setpointReactive"])
                if "setpointReactive" in data and data["setpointReactive"] is not None
                else None
            ),
            operation_mode=data.get("operationMode", "CentralSetpoint"),
            number_phases=int(data.get("numberPhases", 1)),
        )


class ChargingSchedule(_Model):
    """OCPP 2.1 ``ChargingScheduleType``."""

    id: int = 1
    duration_s: int | None = None
    charging_rate_unit: Literal["W"] = "W"
    min_charging_rate_w: float | None = None
    periods: list[ChargingSchedulePeriod] = Field(min_length=1)

    def to_ocpp_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "chargingRateUnit": self.charging_rate_unit,
            "chargingSchedulePeriod": [p.to_ocpp_dict() for p in self.periods],
        }
        if self.duration_s is not None:
            out["duration"] = self.duration_s
        if self.min_charging_rate_w is not None:
            out["minChargingRate"] = round(self.min_charging_rate_w, 2)
        return out

    @classmethod
    def from_ocpp_dict(cls, data: dict[str, Any]) -> ChargingSchedule:
        return cls(
            id=int(data.get("id", 1)),
            duration_s=int(data["duration"]) if data.get("duration") is not None else None,
            charging_rate_unit=data.get("chargingRateUnit", "W"),
            min_charging_rate_w=(float(data["minChargingRate"]) if data.get("minChargingRate") is not None else None),
            periods=[ChargingSchedulePeriod.from_ocpp_dict(p) for p in data["chargingSchedulePeriod"]],
        )


class ChargingProfile(_Model):
    """OCPP 2.1 ``ChargingProfileType``."""

    id: int = 1
    stack_level: int = Field(default=10, ge=0)
    charging_profile_purpose: ChargingProfilePurpose = "TxProfile"
    charging_profile_kind: Literal["Absolute", "Recurring", "Relative"] = "Relative"
    transaction_id: str | None = None
    schedules: list[ChargingSchedule] = Field(min_length=1)

    def to_ocpp_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "stackLevel": self.stack_level,
            "chargingProfilePurpose": self.charging_profile_purpose,
            "chargingProfileKind": self.charging_profile_kind,
            "chargingSchedule": [s.to_ocpp_dict() for s in self.schedules],
        }
        if self.transaction_id is not None:
            out["transactionId"] = self.transaction_id
        return out

    @classmethod
    def from_ocpp_dict(cls, data: dict[str, Any]) -> ChargingProfile:
        return cls(
            id=int(data.get("id", 1)),
            stack_level=int(data.get("stackLevel", 10)),
            charging_profile_purpose=data.get("chargingProfilePurpose", "TxProfile"),
            charging_profile_kind=data.get("chargingProfileKind", "Relative"),
            transaction_id=data.get("transactionId"),
            schedules=[ChargingSchedule.from_ocpp_dict(s) for s in data["chargingSchedule"]],
        )


class SetChargingProfileRequest(_Model):
    """OCPP 2.1 ``SetChargingProfileRequest`` message."""

    evse_id: int = Field(ge=0)
    charging_profile: ChargingProfile

    def to_ocpp_json(self) -> dict[str, Any]:
        return {
            "evseId": self.evse_id,
            "chargingProfile": self.charging_profile.to_ocpp_dict(),
        }

    @classmethod
    def from_ocpp_json(cls, data: dict[str, Any]) -> SetChargingProfileRequest:
        return cls(
            evse_id=int(data["evseId"]),
            charging_profile=ChargingProfile.from_ocpp_dict(data["chargingProfile"]),
        )


class SampledValue(_Model):
    """OCPP 2.1 ``SampledValueType``."""

    value: float
    measurand: Literal[
        "Energy.Active.Import.Register",
        "Energy.Active.Export.Register",
        "Power.Active.Import",
        "Power.Active.Export",
        "SoC",
        "Temperature",
    ]
    unit: Literal["Wh", "kWh", "W", "kW", "Percent", "Celsius"]


class MeterValue(_Model):
    """OCPP 2.1 ``MeterValueType``."""

    timestamp_s: float
    sampled_values: list[SampledValue] = Field(min_length=1)


class TransactionEventRequest(_Model):
    """OCPP 2.1 ``TransactionEventRequest`` carrying bidirectional V2X meter telemetry."""

    event_type: Literal["Started", "Updated", "Ended"]
    timestamp_s: float
    trigger_reason: str = "MeterValuePeriodic"
    seq_no: int = Field(default=0, ge=0)
    evse_id: int = Field(default=1, ge=1)
    transaction_id: str
    meter_values: list[MeterValue] = Field(default_factory=list)


def bpt_setpoint_to_ocpp21_profile(
    envelope: BPTDynamicControlEnvelope,
    requested_power_kw: float,
    *,
    evse_id: int = 1,
    transaction_id: str | None = None,
    duration_s: int = 60,
    profile_id: int = 1,
    stack_level: int = 10,
) -> SetChargingProfileRequest:
    """Project a kW setpoint onto ``envelope`` and emit a valid OCPP 2.1 ``SetChargingProfileRequest``."""
    safe_kw = clamp_bpt_setpoint_kw(envelope, requested_power_kw, dt_s=float(duration_s))
    phases = 3 if envelope.transfer_mode == "AC_three_phase" else 1
    mode: OperationMode = "Idle" if abs(safe_kw) <= 1e-6 else "CentralSetpoint"
    period = ChargingSchedulePeriod(
        start_period_s=0,
        limit_w=envelope.ev_max_charge_power_w,
        discharge_limit_w=-envelope.ev_max_discharge_power_w,
        setpoint_w=safe_kw * 1000.0,
        operation_mode=mode,
        number_phases=phases,
    )
    schedule = ChargingSchedule(
        id=1,
        duration_s=duration_s,
        charging_rate_unit="W",
        min_charging_rate_w=envelope.ev_min_charge_power_w,
        periods=[period],
    )
    profile = ChargingProfile(
        id=profile_id,
        stack_level=stack_level,
        charging_profile_purpose="TxProfile",
        charging_profile_kind="Relative",
        transaction_id=transaction_id or f"tx-{envelope.vehicle_id}",
        schedules=[schedule],
    )
    return SetChargingProfileRequest(evse_id=evse_id, charging_profile=profile)


def ocpp21_profile_effective_power_kw(req: SetChargingProfileRequest, elapsed_s: float = 0.0) -> float:
    """Evaluate active kW target (+charge / -discharge) from an OCPP 2.1 ``SetChargingProfileRequest``."""
    sched = req.charging_profile.schedules[0]
    active = sched.periods[0]
    for period in sched.periods:
        if period.start_period_s <= elapsed_s:
            active = period
        else:
            break
    if active.operation_mode == "Idle":
        return 0.0
    if active.setpoint_w is not None:
        clamped_w = min(active.limit_w, max(active.discharge_limit_w, active.setpoint_w))
        return clamped_w / 1000.0
    return active.limit_w / 1000.0
