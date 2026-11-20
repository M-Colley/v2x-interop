"""ISO 15118-20 Bidirectional Power Transfer (BPT) Dynamic and Scheduled control envelopes."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "BPTControlMode",
    "TransferMode",
    "PowerScheduleEntry",
    "PriceRuleEntry",
    "BPTDynamicControlEnvelope",
    "BPTScheduledControlEnvelope",
    "build_bpt_dynamic_envelope",
    "clamp_bpt_setpoint_kw",
]

BPTControlMode = Literal["dynamic", "scheduled"]
TransferMode = Literal["AC_single_phase", "AC_three_phase", "DC"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PowerScheduleEntry(_Model):
    """One interval in an ISO 15118-20 ``PowerSchedule``."""

    duration_s: float = Field(gt=0.0)
    power_w: float = Field(description="Positive = EV charging from EVSE; negative = EV discharging (BPT).")


class PriceRuleEntry(_Model):
    """One price tier/interval in an ISO 15118-20 ``AbsolutePriceSchedule``."""

    start_time_s: float = Field(ge=0.0)
    duration_s: float = Field(gt=0.0)
    energy_fee_gbp_per_kwh: float
    export_credit_gbp_per_kwh: float | None = None


class BPTDynamicControlEnvelope(_Model):
    """ISO 15118-20 ``BPT_Dynamic_AC/DC_ClReqControlMode`` request parameters."""

    vehicle_id: str
    transfer_mode: TransferMode = "AC_single_phase"
    timestamp_s: float = 0.0
    departure_time_s: float = Field(ge=0.0, description="Relative seconds until requested departure.")
    current_soc: float = Field(ge=0.0, le=1.0)
    minimum_soc: float = Field(default=0.20, ge=0.0, le=1.0)
    target_soc: float = Field(default=0.80, ge=0.0, le=1.0)
    maximum_soc: float = Field(default=0.95, ge=0.0, le=1.0)
    usable_capacity_wh: float = Field(gt=0.0)
    ev_target_energy_request_wh: float
    ev_minimum_energy_request_wh: float
    ev_maximum_energy_request_wh: float
    ev_max_charge_power_w: float = Field(ge=0.0)
    ev_min_charge_power_w: float = Field(default=0.0, ge=0.0)
    ev_max_discharge_power_w: float = Field(ge=0.0)
    ev_min_discharge_power_w: float = Field(default=0.0, ge=0.0)
    v2x_energy_request_wh: float = Field(
        default=0.0,
        ge=0.0,
        description="Energy buffer available for bidirectional cycling without violating minimum_soc.",
    )
    charge_efficiency: float = Field(default=0.94, gt=0.0, le=1.0)
    discharge_efficiency: float = Field(default=0.94, gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> BPTDynamicControlEnvelope:
        if not (self.minimum_soc <= self.target_soc <= self.maximum_soc):
            raise ValueError("Expected minimum_soc <= target_soc <= maximum_soc")
        if self.ev_min_charge_power_w > self.ev_max_charge_power_w + 1e-6:
            raise ValueError("ev_min_charge_power_w cannot exceed ev_max_charge_power_w")
        if self.ev_min_discharge_power_w > self.ev_max_discharge_power_w + 1e-6:
            raise ValueError("ev_min_discharge_power_w cannot exceed ev_max_discharge_power_w")
        return self

    def to_iso15118_payload(self) -> dict[str, object]:
        """Serialize to canonical ISO 15118-20 V2G message field names."""
        return {
            "MessageType": "BPT_Dynamic_ClReqControlMode",
            "TransferMode": self.transfer_mode,
            "VehicleID": self.vehicle_id,
            "DepartureTime": round(self.departure_time_s, 3),
            "EVTargetEnergyRequest": round(self.ev_target_energy_request_wh, 2),
            "EVMinimumEnergyRequest": round(self.ev_minimum_energy_request_wh, 2),
            "EVMaximumEnergyRequest": round(self.ev_maximum_energy_request_wh, 2),
            "EVMaximumChargePower": round(self.ev_max_charge_power_w, 2),
            "EVMinimumChargePower": round(self.ev_min_charge_power_w, 2),
            "EVMaximumDischargePower": round(self.ev_max_discharge_power_w, 2),
            "EVMinimumDischargePower": round(self.ev_min_discharge_power_w, 2),
            "EVMaximumV2XEnergyRequest": round(self.v2x_energy_request_wh, 2),
            "DisplayParameters": {
                "PresentSOC": round(self.current_soc * 100.0, 2),
                "MinimumSOC": round(self.minimum_soc * 100.0, 2),
                "TargetSOC": round(self.target_soc * 100.0, 2),
                "MaximumSOC": round(self.maximum_soc * 100.0, 2),
            },
        }


class BPTScheduledControlEnvelope(_Model):
    """ISO 15118-20 ``BPT_Scheduled_SEReqControlMode`` negotiated schedule."""

    vehicle_id: str
    transfer_mode: TransferMode = "AC_single_phase"
    departure_time_s: float = Field(ge=0.0)
    entries: list[PowerScheduleEntry] = Field(default_factory=list)
    price_rules: list[PriceRuleEntry] = Field(default_factory=list)

    @property
    def net_energy_wh(self) -> float:
        return sum(e.power_w * (e.duration_s / 3600.0) for e in self.entries)


def build_bpt_dynamic_envelope(
    *,
    vehicle_id: str,
    current_soc: float,
    usable_capacity_kwh: float,
    max_charge_kw: float,
    max_discharge_kw: float,
    departure_in_s: float,
    minimum_soc: float = 0.20,
    target_soc: float = 0.80,
    maximum_soc: float = 0.95,
    transfer_mode: TransferMode = "AC_single_phase",
    min_regulation_kw: float | None = None,
    charge_efficiency: float = 0.94,
    discharge_efficiency: float = 0.94,
    timestamp_s: float = 0.0,
) -> BPTDynamicControlEnvelope:
    """Construct an ISO 15118-20 Dynamic BPT envelope from BMS state and mobility target.

    Automatically enforces high-SoC charge taper, low-SoC V2G discharge cut-off, IEC 61851 / ISO 15118-20
    minimum regulation current on AC modes (default 1.38 kW = 6 A at 230 V single-phase, 4.14 kW 3-phase),
    and departure-trajectory protection (disables V2G discharge when remaining dwell time requires continuous
    charging to reach ``target_soc``).
    """
    soc = min(1.0, max(0.0, float(current_soc)))
    min_soc = min(1.0, max(0.0, float(minimum_soc)))
    max_soc = min(1.0, max(min_soc, float(maximum_soc)))
    tgt_soc = min(max_soc, max(min_soc, float(target_soc)))

    cap_wh = float(usable_capacity_kwh) * 1000.0
    # Positive = energy EV needs at the plug; negative = energy EV can export before hitting bound.
    target_req_wh = (
        ((tgt_soc - soc) * cap_wh) / charge_efficiency
        if tgt_soc >= soc
        else ((tgt_soc - soc) * cap_wh * discharge_efficiency)
    )
    min_req_wh = (
        ((min_soc - soc) * cap_wh) / charge_efficiency
        if min_soc >= soc
        else ((min_soc - soc) * cap_wh * discharge_efficiency)
    )
    max_req_wh = max(0.0, ((max_soc - soc) * cap_wh) / charge_efficiency)

    # CC-CV high-SoC taper above 85 % SoC
    taper = 1.0 if soc <= 0.85 else max(0.15, (1.0 - soc) / 0.15)
    avail_chg_w = 0.0 if soc >= max_soc - 1e-6 else float(max_charge_kw) * 1000.0 * taper

    # Departure-trajectory protection: how much energy can still be charged after a 60 s control horizon?
    rem_h = max(0.0, float(departure_in_s)) / 3600.0
    max_deliverable_cell_wh = float(max_charge_kw) * 1000.0 * charge_efficiency * rem_h
    cell_deficit_to_target_wh = max(0.0, (tgt_soc - soc) * cap_wh)
    headroom_cell_wh = max(0.0, (soc - min_soc) * cap_wh)
    # Only permit V2G if there is dwell slack beyond reaching target_soc
    slack_cell_wh = max(0.0, max_deliverable_cell_wh - cell_deficit_to_target_wh)
    cyclable_cell_wh = min(headroom_cell_wh, 0.5 * slack_cell_wh)
    avail_dis_w = 0.0 if (soc <= min_soc + 1e-6 or cyclable_cell_wh <= 1.0) else float(max_discharge_kw) * 1000.0

    if min_regulation_kw is None:
        if transfer_mode == "AC_single_phase":
            default_min_w = 1380.0  # 6 A * 230 V
        elif transfer_mode == "AC_three_phase":
            default_min_w = 4140.0  # 3 * 6 A * 230 V
        else:
            default_min_w = 0.0  # DC BPT supports continuous regulation down to 0 W
    else:
        default_min_w = max(0.0, float(min_regulation_kw) * 1000.0)

    min_chg_w = min(avail_chg_w, default_min_w) if avail_chg_w > 0.0 else 0.0
    min_dis_w = min(avail_dis_w, default_min_w) if avail_dis_w > 0.0 else 0.0

    return BPTDynamicControlEnvelope(
        vehicle_id=vehicle_id,
        transfer_mode=transfer_mode,
        timestamp_s=timestamp_s,
        departure_time_s=max(0.0, float(departure_in_s)),
        current_soc=soc,
        minimum_soc=min_soc,
        target_soc=tgt_soc,
        maximum_soc=max_soc,
        usable_capacity_wh=cap_wh,
        ev_target_energy_request_wh=target_req_wh,
        ev_minimum_energy_request_wh=min_req_wh,
        ev_maximum_energy_request_wh=max_req_wh,
        ev_max_charge_power_w=avail_chg_w,
        ev_min_charge_power_w=min_chg_w,
        ev_max_discharge_power_w=avail_dis_w,
        ev_min_discharge_power_w=min_dis_w,
        v2x_energy_request_wh=cyclable_cell_wh * discharge_efficiency,
        charge_efficiency=charge_efficiency,
        discharge_efficiency=discharge_efficiency,
    )


def clamp_bpt_setpoint_kw(
    envelope: BPTDynamicControlEnvelope,
    requested_power_kw: float,
    *,
    dt_s: float = 60.0,
    urgent_departure_boost: bool = False,
) -> float:
    """Project an external kW setpoint (+charge / -discharge) onto the ISO 15118-20 BPT dynamic envelope.

    Enforces:
    1. Urgent-departure / below-``minimum_soc`` mandatory recovery charging.
    2. Departure-trajectory minimum charging floor so ``target_soc`` remains reachable.
    3. ``[ev_min_charge_power_w, ev_max_charge_power_w]`` and ``[-ev_max_discharge_power_w, -ev_min_discharge_power_w]``
       deadband hysteresis (snapping sub-minimum requests cleanly to 0.0 kW unless recovery charging is required).
    4. Single-step energy clipping against ``maximum_soc`` and ``minimum_soc``.
    """
    dt_h = max(1e-6, float(dt_s) / 3600.0)
    max_chg_kw = envelope.ev_max_charge_power_w / 1000.0
    min_chg_kw = envelope.ev_min_charge_power_w / 1000.0
    max_dis_kw = envelope.ev_max_discharge_power_w / 1000.0
    min_dis_kw = envelope.ev_min_discharge_power_w / 1000.0

    # Energy-step limits so a discrete control interval never overshoots maximum_soc or minimum_soc
    step_max_chg_kw = max(0.0, (envelope.ev_maximum_energy_request_wh / 1000.0) / dt_h)
    max_chg_kw = min(max_chg_kw, step_max_chg_kw)
    if envelope.current_soc > envelope.minimum_soc:
        avail_export_kwh = (
            (envelope.current_soc - envelope.minimum_soc)
            * (envelope.usable_capacity_wh / 1000.0)
            * envelope.discharge_efficiency
        )
        max_dis_kw = min(max_dis_kw, avail_export_kwh / dt_h)
    else:
        max_dis_kw = 0.0

    if urgent_departure_boost or envelope.current_soc < envelope.minimum_soc - 1e-6:
        return max_chg_kw

    # Minimum charge floor if departure window is tight
    rem_after_step_h = max(0.0, (envelope.departure_time_s - dt_s) / 3600.0)
    if envelope.ev_target_energy_request_wh > 0.0 and max_chg_kw > 0.0:
        later_capacity_kwh = (envelope.ev_max_charge_power_w / 1000.0) * rem_after_step_h
        must_charge_now_kwh = max(0.0, (envelope.ev_target_energy_request_wh / 1000.0) - later_capacity_kwh)
        floor_chg_kw = min(max_chg_kw, must_charge_now_kwh / dt_h)
    else:
        floor_chg_kw = 0.0

    p_kw = max(float(requested_power_kw), floor_chg_kw if floor_chg_kw > 1e-6 else float(requested_power_kw))

    if p_kw > 1e-6:
        p_kw = min(p_kw, max_chg_kw)
        if p_kw < min_chg_kw:
            p_kw = min_chg_kw if floor_chg_kw > 1e-6 and min_chg_kw <= max_chg_kw else 0.0
        return p_kw
    if p_kw < -1e-6:
        mag = min(-p_kw, max_dis_kw)
        if mag < min_dis_kw:
            return 0.0
        return -mag
    return 0.0
