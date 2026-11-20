"""Unit tests for v2x-interop standards, multiparty arbitration, SOH attribution, and UK DNO/2GW analytics."""

from __future__ import annotations

import numpy as np
import pytest

from v2x_interop import (
    BatterySOHTracker,
    BPTScheduledControlEnvelope,
    DNOFeederSpec,
    DSOFlexContract,
    OpenADR3Event,
    OpenADR3Interval,
    PowerScheduleEntry,
    SetChargingProfileRequest,
    apply_g100_feeder_envelope,
    arbitrate_multiparty_setpoint,
    bpt_setpoint_to_ocpp21_profile,
    build_bpt_dynamic_envelope,
    build_uk_seasonal_day,
    clamp_bpt_setpoint_kw,
    extrapolate_uk_2gw_target,
    ocpp21_profile_effective_power_kw,
    resolve_openadr3_signals,
    run_task53_interop_matrix,
    settle_dso_flex_window,
    sign_aggregator_command,
    verify_aggregator_command,
)


def test_iso15118_20_dynamic_envelope_deadband_and_departure_guard() -> None:
    env = build_bpt_dynamic_envelope(
        vehicle_id="ev1",
        current_soc=0.70,
        usable_capacity_kwh=60.0,
        max_charge_kw=7.4,
        max_discharge_kw=7.4,
        departure_in_s=6 * 3600.0,
        minimum_soc=0.25,
        target_soc=0.80,
        maximum_soc=0.95,
        transfer_mode="AC_single_phase",
    )
    payload = env.to_iso15118_payload()
    assert payload["MessageType"] == "BPT_Dynamic_ClReqControlMode"
    assert env.ev_min_charge_power_w == pytest.approx(1380.0)
    # Sub-6A AC request snaps to 0.0 kW
    assert clamp_bpt_setpoint_kw(env, -0.5, dt_s=60.0) == 0.0
    # Valid -5.5 kW V2G request passes through
    assert clamp_bpt_setpoint_kw(env, -5.5, dt_s=60.0) == pytest.approx(-5.5)

    # Tight departure window (30 min left, SoC=0.60, target=0.80) blocks V2G and forces charging
    tight = build_bpt_dynamic_envelope(
        vehicle_id="ev1",
        current_soc=0.60,
        usable_capacity_kwh=60.0,
        max_charge_kw=7.4,
        max_discharge_kw=7.4,
        departure_in_s=1800.0,
        minimum_soc=0.25,
        target_soc=0.80,
    )
    assert tight.ev_max_discharge_power_w == 0.0
    assert clamp_bpt_setpoint_kw(tight, -6.0, dt_s=300.0) > 5.0

    sched = BPTScheduledControlEnvelope(
        vehicle_id="ev1",
        departure_time_s=3600.0,
        entries=[
            PowerScheduleEntry(duration_s=1800.0, power_w=-4000.0),
            PowerScheduleEntry(duration_s=1800.0, power_w=6000.0),
        ],
    )
    assert sched.net_energy_wh == pytest.approx(1000.0)


def test_ocpp21_bidirectional_wire_roundtrip() -> None:
    env = build_bpt_dynamic_envelope(
        vehicle_id="ev2",
        current_soc=0.75,
        usable_capacity_kwh=64.0,
        max_charge_kw=11.0,
        max_discharge_kw=11.0,
        departure_in_s=5 * 3600.0,
        transfer_mode="AC_three_phase",
    )
    req = bpt_setpoint_to_ocpp21_profile(env, -8.5, evse_id=2, duration_s=60)
    wire = req.to_ocpp_json()
    assert wire["evseId"] == 2
    period = wire["chargingProfile"]["chargingSchedule"][0]["chargingSchedulePeriod"][0]
    assert period["dischargeLimit"] < -10000.0
    assert period["setpoint"] == pytest.approx(-8500.0)
    assert period["numberPhases"] == 3

    parsed = SetChargingProfileRequest.from_ocpp_json(wire)
    assert ocpp21_profile_effective_power_kw(parsed) == pytest.approx(-8.5)


def test_openadr3_signal_priority_and_islanding() -> None:
    events = [
        OpenADR3Event(
            event_id="e-tariff",
            signal_type="PRICE",
            priority=2,
            intervals=[OpenADR3Interval(start_s=0.0, duration_s=3600.0, value=0.28)],
        ),
        OpenADR3Event(
            event_id="e-dfs",
            target_zone="ukpn_east",
            signal_type="PRICE",
            priority=0,
            intervals=[OpenADR3Interval(start_s=1800.0, duration_s=1800.0, value=0.85)],
        ),
        OpenADR3Event(
            event_id="e-island",
            target_zone="ukpn_east",
            signal_type="ALERT_ISLANDED",
            priority=0,
            intervals=[OpenADR3Interval(start_s=2400.0, duration_s=600.0, value=1.0)],
        ),
    ]
    s_early = resolve_openadr3_signals(events, 900.0, zone="ukpn_east")
    assert s_early.import_price_gbp_per_kwh == pytest.approx(0.28)
    assert not s_early.islanded

    s_island = resolve_openadr3_signals(events, 2500.0, zone="ukpn_east")
    assert s_island.import_price_gbp_per_kwh == pytest.approx(0.85)
    assert s_island.islanded is True
    assert s_island.import_limit_kw == 0.0


def test_multiparty_hmac_and_full_iea_task53_matrix() -> None:
    secret = b"ukri-v2x-secret"
    cmd = sign_aggregator_command(
        session_id="sess-9", seq_no=5, issued_at_s=100.0, requested_power_kw=-6.0, secret_key=secret, ttl_s=60.0
    )
    ok, detail = verify_aggregator_command(cmd, secret_key=secret, now_s=120.0, last_seq_no=4)
    assert ok and detail == "ok"
    ok_exp, detail_exp = verify_aggregator_command(cmd, secret_key=secret, now_s=200.0, last_seq_no=4)
    assert not ok_exp and detail_exp == "expired_command_ttl"

    matrix = run_task53_interop_matrix()
    assert matrix["total_cases"] == 12
    assert matrix["passed_cases"] == 12
    assert matrix["pass_rate_pct"] == 100.0

    # Confirm G100 import clamp cannot be bypassed even when recovery charging triggers
    low_env = build_bpt_dynamic_envelope(
        vehicle_id="ev-low",
        current_soc=0.15,
        usable_capacity_kwh=60.0,
        max_charge_kw=7.4,
        max_discharge_kw=7.4,
        departure_in_s=3600.0,
        minimum_soc=0.25,
        transfer_mode="DC",
    )
    res = arbitrate_multiparty_setpoint(
        envelope=low_env,
        evse_max_charge_kw=7.4,
        evse_max_discharge_kw=7.4,
        dso_import_limit_kw=2.5,
        command=cmd,
        secret_key=secret,
        now_s=110.0,
    )
    assert res.approved_power_kw == pytest.approx(2.5)


def test_battery_soh_attribution_nmc_vs_lfp_and_calendar_benefit() -> None:
    nmc = BatterySOHTracker.from_chemistry("ev-nmc", 60.0, "NMC811")
    lfp = BatterySOHTracker.from_chemistry("ev-lfp", 60.0, "LFP")

    for _ in range(20):
        nmc.step(1800.0, soc=0.65, cell_power_kw=-7.0, activity="v2x_discharge", ambient_temp_c=15.0)
        nmc.step(1800.0, soc=0.55, cell_power_kw=7.0, activity="charge", ambient_temp_c=15.0)
        lfp.step(1800.0, soc=0.65, cell_power_kw=-7.0, activity="v2x_discharge", ambient_temp_c=15.0)
        lfp.step(1800.0, soc=0.55, cell_power_kw=7.0, activity="charge", ambient_temp_c=15.0)

    s_nmc = nmc.snapshot()
    s_lfp = lfp.snapshot()
    assert s_nmc.v2x_discharge_fade_pct > 0.0
    assert s_nmc.charge_cycle_fade_pct > 0.0
    assert s_nmc.driving_cycle_fade_pct == 0.0
    assert s_lfp.total_fade_pct < s_nmc.total_fade_pct
    assert nmc.marginal_v2x_wear_gbp_per_kwh(power_kw=7.0, soc=0.6) > lfp.marginal_v2x_wear_gbp_per_kwh(
        power_kw=7.0, soc=0.6
    )

    # Holding 95% SoC overnight causes strictly more calendar fade than holding 50% SoC
    high_dwell = BatterySOHTracker.from_chemistry("high", 60.0, "NMC811")
    mid_dwell = BatterySOHTracker.from_chemistry("mid", 60.0, "NMC811")
    high_dwell.step(12 * 3600.0, soc=0.95, cell_power_kw=0.0, ambient_temp_c=20.0)
    mid_dwell.step(12 * 3600.0, soc=0.50, cell_power_kw=0.0, ambient_temp_c=20.0)
    assert high_dwell.calendar_fade_pct > 1.5 * mid_dwell.calendar_fade_pct


def test_uk_seasonal_profiles_g100_feeder_dso_settlement_and_2gw_scaling() -> None:
    for season in ("winter_peak", "summer_solar", "autumn_wind", "storm_outage"):
        prof = build_uk_seasonal_day(season)  # type: ignore[arg-type]
        assert len(prof.import_price_gbp_per_kwh) == 48
        assert len(prof.carbon_intensity_gco2_per_kwh) == 48

    feeder = DNOFeederSpec(
        transformer_rating_kva=100.0,
        g100_import_limit_kw=60.0,
        g100_export_limit_kw=40.0,
    )
    alloc = apply_g100_feeder_envelope(
        feeder,
        passive_net_load_kw=-10.0,  # 10 kW rooftop solar export already on feeder
        requested_ev_powers_kw={"h1": -25.0, "h2": -25.0},  # -50 kW additional V2G -> -60 kW > -40 kW G100 export cap
    )
    assert alloc.within_statutory_limits
    assert alloc.net_feeder_import_kw == pytest.approx(-40.0)
    assert alloc.curtailed_kw == pytest.approx(20.0)

    settlement = settle_dso_flex_window(
        DSOFlexContract(product="Secure", contracted_flex_kw=40.0),
        baseline_import_kw=[80.0, 85.0, 90.0, 80.0],
        metered_import_kw=[38.0, 42.0, 48.0, 38.0],
        dt_s=1800.0,
    )
    assert settlement.performance_factor == 1.0
    assert settlement.net_revenue_gbp > 0.0

    rng = np.random.default_rng(7)
    samples = rng.normal(loc=5.4, scale=0.6, size=120).clip(2.0, 7.4)
    extrap = extrapolate_uk_2gw_target(samples, target_gw=2.0)
    assert extrap["uk_2030_scale_up"]["enrolled_v2x_evs_for_target_p90_firm"] > 100_000
    assert sum(d["firm_flex_mw"] for d in extrap["dno_regional_allocation"]) == pytest.approx(2000.0, abs=0.5)
