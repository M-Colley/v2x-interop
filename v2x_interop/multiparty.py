"""Multiparty V2X session arbitration, schedule authentication, and IEA Task 53 conformance matrix.

Models the five-party UK V2X control chain:
``Driver`` <-> ``OEM BMS (ISO 15118-20)`` <-> ``EVSE`` <-> ``CPO CSMS (OCPP 2.1)``
<-> ``FSP Aggregator`` <-> ``DSO / ENA G100``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any, Literal

from v2x_interop.iso15118_20 import BPTDynamicControlEnvelope, build_bpt_dynamic_envelope, clamp_bpt_setpoint_kw
from v2x_interop.ocpp21 import SetChargingProfileRequest, bpt_setpoint_to_ocpp21_profile

__all__ = [
    "ArbitrationReason",
    "SignedAggregatorCommand",
    "MultipartyArbitrationResult",
    "Task53ScenarioResult",
    "sign_aggregator_command",
    "verify_aggregator_command",
    "arbitrate_multiparty_setpoint",
    "run_task53_interop_matrix",
]

ArbitrationReason = Literal[
    "accepted_aggregator_setpoint",
    "driver_urgent_boost_override",
    "fallback_untrusted_signature",
    "fallback_comms_loss_or_stale",
    "clamped_by_dso_g100_limit",
    "clamped_by_evse_hardware",
    "clamped_by_iso15118_bms_envelope",
]


@dataclass(frozen=True)
class SignedAggregatorCommand:
    """Authenticated flexibility setpoint sent from FSP/Aggregator to CSMS/EVSE."""

    session_id: str
    seq_no: int
    issued_at_s: float
    ttl_s: float
    requested_power_kw: float
    signature_hex: str

    def canonical_payload(self) -> bytes:
        body = {
            "issued_at_s": round(self.issued_at_s, 3),
            "requested_power_kw": round(self.requested_power_kw, 4),
            "seq_no": int(self.seq_no),
            "session_id": self.session_id,
            "ttl_s": round(self.ttl_s, 3),
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_aggregator_command(
    *,
    session_id: str,
    seq_no: int,
    issued_at_s: float,
    requested_power_kw: float,
    secret_key: bytes,
    ttl_s: float = 120.0,
) -> SignedAggregatorCommand:
    """Create an HMAC-SHA256 authenticated V2X dispatch command."""
    unsigned = SignedAggregatorCommand(
        session_id=session_id,
        seq_no=seq_no,
        issued_at_s=issued_at_s,
        ttl_s=ttl_s,
        requested_power_kw=requested_power_kw,
        signature_hex="",
    )
    digest = hmac.new(secret_key, unsigned.canonical_payload(), hashlib.sha256).hexdigest()
    return SignedAggregatorCommand(
        session_id=session_id,
        seq_no=seq_no,
        issued_at_s=issued_at_s,
        ttl_s=ttl_s,
        requested_power_kw=requested_power_kw,
        signature_hex=digest,
    )


def verify_aggregator_command(
    cmd: SignedAggregatorCommand,
    *,
    secret_key: bytes,
    now_s: float,
    last_seq_no: int = -1,
    max_clock_skew_s: float = 10.0,
) -> tuple[bool, str]:
    """Verify cryptographic authenticity, anti-replay monotonic sequence, and TTL freshness."""
    expected = hmac.new(secret_key, cmd.canonical_payload(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, cmd.signature_hex):
        return False, "invalid_hmac_signature"
    if cmd.seq_no <= last_seq_no:
        return False, "replay_or_out_of_order_seq_no"
    if cmd.issued_at_s > now_s + max_clock_skew_s:
        return False, "future_timestamp_exceeds_clock_skew"
    if now_s > cmd.issued_at_s + cmd.ttl_s:
        return False, "expired_command_ttl"
    return True, "ok"


@dataclass(frozen=True)
class MultipartyArbitrationResult:
    """Outcome of multiparty safety & standards arbitration for one EVSE control interval."""

    approved_power_kw: float
    reason: ArbitrationReason
    auth_detail: str
    ocpp21_request: SetChargingProfileRequest
    iso15118_payload: dict[str, object]


def arbitrate_multiparty_setpoint(
    *,
    envelope: BPTDynamicControlEnvelope,
    evse_max_charge_kw: float,
    evse_max_discharge_kw: float,
    dso_import_limit_kw: float | None = None,
    dso_export_limit_kw: float | None = None,
    command: SignedAggregatorCommand | None = None,
    secret_key: bytes | None = None,
    now_s: float = 0.0,
    last_seq_no: int = -1,
    comms_online: bool = True,
    telemetry_age_s: float = 0.0,
    max_telemetry_age_s: float = 90.0,
    driver_urgent_boost: bool = False,
    dt_s: float = 60.0,
    evse_id: int = 1,
) -> MultipartyArbitrationResult:
    """Arbitrate across DSO G100, EVSE hardware, OEM BMS ISO 15118-20, Driver override, and Aggregator setpoint.

    Priority hierarchy (highest to lowest):
    1. ``DSO / ENA G100`` import & export connection limits (grid protection).
    2. ``EVSE`` physical power limits.
    3. ``OEM BMS ISO 15118-20`` SoC, taper, deadband & departure feasibility bounds.
    4. ``Driver`` urgent-departure boost override (or autonomous fallback on comms loss / bad signature).
    5. ``Aggregator`` authenticated dispatch setpoint.
    """
    reason: ArbitrationReason = "accepted_aggregator_setpoint"
    auth_detail = "ok"

    # Upper/lower physical + grid bounds before BMS projection
    upper_kw = float(evse_max_charge_kw)
    lower_kw = -float(evse_max_discharge_kw)
    if dso_import_limit_kw is not None:
        upper_kw = min(upper_kw, max(0.0, float(dso_import_limit_kw)))
    if dso_export_limit_kw is not None:
        lower_kw = max(lower_kw, -max(0.0, float(dso_export_limit_kw)))

    if driver_urgent_boost:
        raw_req_kw = upper_kw
        reason = "driver_urgent_boost_override"
    elif not comms_online or telemetry_age_s > max_telemetry_age_s or command is None:
        # Autonomous local ISO 15118-20 fail-safe: never export when WAN is lost; only recover toward target/min SoC
        raw_req_kw = 0.0
        reason = "fallback_comms_loss_or_stale"
        auth_detail = "comms_offline_or_stale"
    else:
        if secret_key is not None:
            ok, auth_detail = verify_aggregator_command(
                command, secret_key=secret_key, now_s=now_s, last_seq_no=last_seq_no
            )
            if not ok:
                raw_req_kw = 0.0
                reason = "fallback_untrusted_signature"
            else:
                raw_req_kw = command.requested_power_kw
        else:
            raw_req_kw = command.requested_power_kw

    # Apply DSO G100 and EVSE limits
    dso_clamped_kw = raw_req_kw
    if dso_import_limit_kw is not None and dso_clamped_kw > max(0.0, float(dso_import_limit_kw)) + 1e-6:
        dso_clamped_kw = max(0.0, float(dso_import_limit_kw))
        if reason == "accepted_aggregator_setpoint":
            reason = "clamped_by_dso_g100_limit"
    if dso_export_limit_kw is not None and dso_clamped_kw < -max(0.0, float(dso_export_limit_kw)) - 1e-6:
        dso_clamped_kw = -max(0.0, float(dso_export_limit_kw))
        if reason == "accepted_aggregator_setpoint":
            reason = "clamped_by_dso_g100_limit"

    hw_clamped_kw = min(float(evse_max_charge_kw), max(-float(evse_max_discharge_kw), dso_clamped_kw))
    if abs(hw_clamped_kw - dso_clamped_kw) > 1e-6 and reason == "accepted_aggregator_setpoint":
        reason = "clamped_by_evse_hardware"

    # Project onto ISO 15118-20 BMS dynamic envelope, then re-enforce DSO/EVSE upper cap if recovery charging kicked in
    bms_kw = clamp_bpt_setpoint_kw(
        envelope,
        hw_clamped_kw,
        dt_s=dt_s,
        urgent_departure_boost=driver_urgent_boost,
    )
    final_kw = min(upper_kw, max(lower_kw, bms_kw))
    # Re-check AC minimum regulation current if DSO Import cap pushed charging into the deadband
    min_chg_kw = envelope.ev_min_charge_power_w / 1000.0
    min_dis_kw = envelope.ev_min_discharge_power_w / 1000.0
    if 0.0 < final_kw < min_chg_kw - 1e-6:
        final_kw = 0.0
    elif -min_dis_kw + 1e-6 < final_kw < 0.0:
        final_kw = 0.0

    if abs(final_kw - hw_clamped_kw) > 1e-6 and reason == "accepted_aggregator_setpoint":
        reason = "clamped_by_iso15118_bms_envelope"

    ocpp_req = bpt_setpoint_to_ocpp21_profile(
        envelope,
        final_kw,
        evse_id=evse_id,
        transaction_id=command.session_id if command is not None else f"tx-{envelope.vehicle_id}",
        duration_s=max(1, int(round(dt_s))),
    )
    return MultipartyArbitrationResult(
        approved_power_kw=final_kw,
        reason=reason,
        auth_detail=auth_detail,
        ocpp21_request=ocpp_req,
        iso15118_payload=envelope.to_iso15118_payload(),
    )


@dataclass(frozen=True)
class Task53ScenarioResult:
    """Single conformance check in the IEA Task 53 multiparty interoperability test suite."""

    scenario_id: str
    category: str
    passed: bool
    approved_power_kw: float
    reason: ArbitrationReason
    summary: str


def run_task53_interop_matrix() -> dict[str, Any]:
    """Execute 12 standardized IEA Task 53 multiparty V2X interoperability & cyber/fault test cases."""
    key = b"task53-interop-shared-test-key"
    cases: list[Task53ScenarioResult] = []

    def _env(
        soc: float = 0.70,
        dep_s: float = 6 * 3600.0,
        mode: Literal["AC_single_phase", "AC_three_phase", "DC"] = "AC_single_phase",
        max_chg_kw: float = 7.4,
        max_dis_kw: float = 7.4,
    ) -> BPTDynamicControlEnvelope:
        return build_bpt_dynamic_envelope(
            vehicle_id="ev-uk-01",
            current_soc=soc,
            usable_capacity_kwh=60.0,
            max_charge_kw=max_chg_kw,
            max_discharge_kw=max_dis_kw,
            departure_in_s=dep_s,
            minimum_soc=0.25,
            target_soc=0.80,
            maximum_soc=0.95,
            transfer_mode=mode,
        )

    # 1. Nominal AC V2G export
    c1 = sign_aggregator_command(session_id="s1", seq_no=1, issued_at_s=100.0, requested_power_kw=-6.0, secret_key=key)
    r1 = arbitrate_multiparty_setpoint(
        envelope=_env(), evse_max_charge_kw=7.4, evse_max_discharge_kw=7.4, command=c1, secret_key=key, now_s=105.0
    )
    cases.append(
        Task53ScenarioResult(
            "T53-01",
            "nominal_v2g",
            abs(r1.approved_power_kw - (-6.0)) < 1e-6,
            r1.approved_power_kw,
            r1.reason,
            "Authenticated 6.0 kW AC single-phase V2G export accepted end-to-end.",
        )
    )

    # 2. Nominal DC V2H low-power modulation (0.8 kW below AC 6A deadband works on DC)
    c2 = sign_aggregator_command(session_id="s2", seq_no=1, issued_at_s=100.0, requested_power_kw=-0.8, secret_key=key)
    r2 = arbitrate_multiparty_setpoint(
        envelope=_env(mode="DC", max_chg_kw=11.0, max_dis_kw=11.0),
        evse_max_charge_kw=11.0,
        evse_max_discharge_kw=11.0,
        command=c2,
        secret_key=key,
        now_s=105.0,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-02",
            "dc_v2h_fine_modulation",
            abs(r2.approved_power_kw - (-0.8)) < 1e-6,
            r2.approved_power_kw,
            r2.reason,
            "DC BPT fine-grain -0.8 kW home-load following without AC 6 A deadband.",
        )
    )

    # 3. ENA G100 DSO export cap curtailment
    c3 = sign_aggregator_command(session_id="s3", seq_no=1, issued_at_s=100.0, requested_power_kw=-7.0, secret_key=key)
    r3 = arbitrate_multiparty_setpoint(
        envelope=_env(),
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        dso_export_limit_kw=3.68,
        command=c3,
        secret_key=key,
        now_s=105.0,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-03",
            "dso_g100_curtailment",
            abs(r3.approved_power_kw - (-3.68)) < 1e-6 and r3.reason == "clamped_by_dso_g100_limit",
            r3.approved_power_kw,
            r3.reason,
            "G100 Customer Export Limit clamps -7.0 kW request to -3.68 kW (16 A).",
        )
    )

    # 4. Driver "Boost Now" urgent departure override
    r4 = arbitrate_multiparty_setpoint(
        envelope=_env(soc=0.55),
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        command=c1,
        secret_key=key,
        now_s=105.0,
        driver_urgent_boost=True,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-04",
            "driver_urgent_override",
            r4.approved_power_kw > 7.0 and r4.reason == "driver_urgent_boost_override",
            r4.approved_power_kw,
            r4.reason,
            "Driver Boost override supersedes aggregator V2G export immediately.",
        )
    )

    # 5. WAN communications dropout -> zero export autonomous safe fallback
    r5 = arbitrate_multiparty_setpoint(
        envelope=_env(soc=0.70),
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        command=c1,
        secret_key=key,
        now_s=105.0,
        comms_online=False,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-05",
            "wan_comms_loss_fallback",
            r5.approved_power_kw >= 0.0 and r5.reason == "fallback_comms_loss_or_stale",
            r5.approved_power_kw,
            r5.reason,
            "WAN loss halts V2G export and enters local ISO 15118-20 safe mode.",
        )
    )

    # 6. Tampered HMAC signature rejected
    tampered = SignedAggregatorCommand(
        session_id="s1",
        seq_no=2,
        issued_at_s=100.0,
        ttl_s=120.0,
        requested_power_kw=-7.4,
        signature_hex="00" * 32,
    )
    r6 = arbitrate_multiparty_setpoint(
        envelope=_env(),
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        command=tampered,
        secret_key=key,
        now_s=105.0,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-06",
            "cyber_tampered_hmac",
            r6.approved_power_kw == 0.0 and r6.reason == "fallback_untrusted_signature",
            r6.approved_power_kw,
            r6.reason,
            "Tampered aggregator schedule rejected by HMAC-SHA256 verification.",
        )
    )

    # 7. Replay attack (reused seq_no) rejected
    r7 = arbitrate_multiparty_setpoint(
        envelope=_env(),
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        command=c1,
        secret_key=key,
        now_s=105.0,
        last_seq_no=1,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-07",
            "cyber_replay_protection",
            r7.approved_power_kw == 0.0 and r7.auth_detail == "replay_or_out_of_order_seq_no",
            r7.approved_power_kw,
            r7.reason,
            "Replayed sequence number rejected cleanly.",
        )
    )

    # 8. Stale BMS/EVSE telemetry timeout
    r8 = arbitrate_multiparty_setpoint(
        envelope=_env(),
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        command=c1,
        secret_key=key,
        now_s=105.0,
        telemetry_age_s=180.0,
        max_telemetry_age_s=90.0,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-08",
            "stale_telemetry_guard",
            r8.approved_power_kw >= 0.0 and r8.reason == "fallback_comms_loss_or_stale",
            r8.approved_power_kw,
            r8.reason,
            "Stale SoC telemetry (>90 s) suspends V2X export.",
        )
    )

    # 9. IEC 61851 / ISO 15118-20 AC 6 A (1.38 kW) minimum regulation deadband
    c9 = sign_aggregator_command(session_id="s9", seq_no=1, issued_at_s=100.0, requested_power_kw=-0.6, secret_key=key)
    r9 = arbitrate_multiparty_setpoint(
        envelope=_env(), evse_max_charge_kw=7.4, evse_max_discharge_kw=7.4, command=c9, secret_key=key, now_s=105.0
    )
    cases.append(
        Task53ScenarioResult(
            "T53-09",
            "ac_6a_deadband_snap",
            r9.approved_power_kw == 0.0,
            r9.approved_power_kw,
            r9.reason,
            "Sub-6A (-0.6 kW) AC setpoint snaps cleanly to 0.0 kW Idle rather than oscillating.",
        )
    )

    # 10. Low-SoC BMS floor blocks V2G export and initiates recovery
    r10 = arbitrate_multiparty_setpoint(
        envelope=_env(soc=0.20),
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        command=c1,
        secret_key=key,
        now_s=105.0,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-10",
            "low_soc_bms_floor_recovery",
            r10.approved_power_kw > 0.0,
            r10.approved_power_kw,
            r10.reason,
            "Below MinimumSOC (20 % < 25 %), V2G export is blocked and recovery charging engages.",
        )
    )

    # 11. Tight departure window protects TargetSOC (80 %) against V2G drain
    r11 = arbitrate_multiparty_setpoint(
        envelope=_env(soc=0.65, dep_s=45 * 60.0),
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        command=c1,
        secret_key=key,
        now_s=105.0,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-11",
            "departure_target_protection",
            r11.approved_power_kw > 0.0,
            r11.approved_power_kw,
            r11.reason,
            "With 45 min until departure and SoC=65% (<80% target), BMS forces charging instead of V2G.",
        )
    )

    # 12. Islanded V2B outage operation (DSO import limit = 0 kW, export allowed up to building critical load)
    c12 = sign_aggregator_command(
        session_id="s12", seq_no=1, issued_at_s=100.0, requested_power_kw=-5.0, secret_key=key
    )
    r12 = arbitrate_multiparty_setpoint(
        envelope=_env(soc=0.75, mode="DC", max_chg_kw=11.0, max_dis_kw=11.0),
        evse_max_charge_kw=11.0,
        evse_max_discharge_kw=11.0,
        dso_import_limit_kw=0.0,
        dso_export_limit_kw=6.0,
        command=c12,
        secret_key=key,
        now_s=105.0,
    )
    cases.append(
        Task53ScenarioResult(
            "T53-12",
            "islanded_v2b_resilience",
            abs(r12.approved_power_kw - (-5.0)) < 1e-6,
            r12.approved_power_kw,
            r12.reason,
            "Islanded building microgrid (0 kW grid import) sustains 5.0 kW V2B supply within envelope.",
        )
    )

    passed = sum(1 for c in cases if c.passed)
    return {
        "standard_suite": "IEA-Task53-UKRI2613-v1",
        "total_cases": len(cases),
        "passed_cases": passed,
        "pass_rate_pct": round(100.0 * passed / len(cases), 2),
        "cases": [
            {
                "scenario_id": c.scenario_id,
                "category": c.category,
                "passed": c.passed,
                "approved_power_kw": round(c.approved_power_kw, 3),
                "reason": c.reason,
                "summary": c.summary,
            }
            for c in cases
        ],
    }
