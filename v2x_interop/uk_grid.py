"""UK Electricity System, ENA G99/G100 DNO Feeder Envelopes, DSO Flex Products & 2 GW CESM Extrapolation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

__all__ = [
    "UKSeasonArchetype",
    "DSOProductType",
    "UKSeasonalHalfHourlyProfile",
    "DNOFeederSpec",
    "G100AllocationResult",
    "DSOFlexContract",
    "DSOFlexSettlement",
    "UKDNOGroupShare",
    "UK_DNO_GROUPS_2030",
    "build_uk_seasonal_day",
    "apply_g100_feeder_envelope",
    "settle_dso_flex_window",
    "extrapolate_uk_2gw_target",
]

UKSeasonArchetype = Literal["winter_peak", "summer_solar", "autumn_wind", "storm_outage"]
DSOProductType = Literal["Sustain", "Secure", "Dynamic", "Restore"]


@dataclass(frozen=True)
class UKSeasonalHalfHourlyProfile:
    """48 half-hourly settlement periods (00:00–24:00 UK time) for a representative UK day."""

    season: UKSeasonArchetype
    ambient_temp_c: float
    import_price_gbp_per_kwh: tuple[float, ...]
    export_price_gbp_per_kwh: tuple[float, ...]
    carbon_intensity_gco2_per_kwh: tuple[float, ...]
    pv_cf_per_kwp: tuple[float, ...]
    domestic_load_kw_per_home: tuple[float, ...]
    dso_flex_window_sp: tuple[int, int]  # inclusive start SP, exclusive end SP (e.g. 32..38 = 16:00..19:00)


def build_uk_seasonal_day(season: UKSeasonArchetype = "winter_peak") -> UKSeasonalHalfHourlyProfile:
    """Construct realistic 48-settlement-period UK tariff, carbon, solar, and demand curves."""
    sp = np.arange(48, dtype=float)
    hour = sp * 0.5

    if season == "winter_peak":
        # Cold January day: heat-pump morning + sharp 16:00–19:00 evening peak, Agile/DFS spike, gas margin
        imp = 0.14 + 0.08 * np.exp(-0.5 * ((hour - 8.0) / 1.4) ** 2) + 0.58 * np.exp(-0.5 * ((hour - 17.5) / 1.2) ** 2)
        imp[1:10] = 0.09  # 00:30–05:00 overnight EV cheap window
        exp = np.maximum(0.08, 0.78 * imp)
        exp[32:38] = np.maximum(exp[32:38], 0.62)  # NESO DFS / DSO Secure winter peak export incentive
        carbon = (
            155.0 + 35.0 * np.exp(-0.5 * ((hour - 8.0) / 1.8) ** 2) + 115.0 * np.exp(-0.5 * ((hour - 17.5) / 1.5) ** 2)
        )
        pv = np.maximum(0.0, 0.22 * np.exp(-0.5 * ((hour - 12.2) / 1.6) ** 2))
        pv[(hour < 8.0) | (hour > 16.0)] = 0.0
        load = 0.65 + 0.85 * np.exp(-0.5 * ((hour - 7.8) / 1.4) ** 2) + 1.55 * np.exp(-0.5 * ((hour - 18.0) / 1.7) ** 2)
        temp_c = 2.0
    elif season == "summer_solar":
        # Sunny June day: abundant midday rooftop PV, afternoon G100 export pressure, mild evening peak
        imp = 0.16 - 0.11 * np.exp(-0.5 * ((hour - 13.0) / 2.2) ** 2) + 0.22 * np.exp(-0.5 * ((hour - 18.0) / 1.4) ** 2)
        exp = np.maximum(0.04, 0.72 * imp)
        carbon = (
            130.0 - 65.0 * np.exp(-0.5 * ((hour - 13.0) / 2.6) ** 2) + 55.0 * np.exp(-0.5 * ((hour - 19.0) / 1.6) ** 2)
        )
        pv = np.maximum(0.0, 0.82 * np.exp(-0.5 * ((hour - 13.0) / 3.1) ** 2))
        pv[(hour < 5.0) | (hour > 20.5)] = 0.0
        load = 0.40 + 0.35 * np.exp(-0.5 * ((hour - 8.0) / 1.3) ** 2) + 0.75 * np.exp(-0.5 * ((hour - 18.5) / 1.6) ** 2)
        temp_c = 20.0
    elif season == "autumn_wind":
        # Windy October day: negative overnight Agile plunge pricing, high wind share, evening ramp
        imp = 0.15 + 0.26 * np.exp(-0.5 * ((hour - 17.5) / 1.4) ** 2)
        imp[2:10] = -0.04  # Negative plunge pricing 01:00–05:00
        exp = np.maximum(0.02, 0.75 * np.maximum(0.0, imp))
        exp[32:38] = 0.34
        carbon = 55.0 + 95.0 * np.exp(-0.5 * ((hour - 17.5) / 1.7) ** 2)
        pv = np.maximum(0.0, 0.42 * np.exp(-0.5 * ((hour - 12.5) / 2.2) ** 2))
        pv[(hour < 7.0) | (hour > 18.0)] = 0.0
        load = 0.52 + 0.55 * np.exp(-0.5 * ((hour - 8.0) / 1.4) ** 2) + 1.15 * np.exp(-0.5 * ((hour - 18.0) / 1.6) ** 2)
        temp_c = 11.0
    else:
        # Storm outage day: rural/suburban feeder fault 15:00–20:00 (SP 30..40) + DSO Restore premium
        base = build_uk_seasonal_day("winter_peak")
        exp_arr = np.array(base.export_price_gbp_per_kwh, dtype=float)
        exp_arr[30:40] = 0.95  # DSO Restore / resilience value of lost load proxy
        return UKSeasonalHalfHourlyProfile(
            season="storm_outage",
            ambient_temp_c=3.5,
            import_price_gbp_per_kwh=base.import_price_gbp_per_kwh,
            export_price_gbp_per_kwh=tuple(np.round(exp_arr, 4)),
            carbon_intensity_gco2_per_kwh=base.carbon_intensity_gco2_per_kwh,
            pv_cf_per_kwp=base.pv_cf_per_kwp,
            domestic_load_kw_per_home=base.domestic_load_kw_per_home,
            dso_flex_window_sp=(30, 40),
        )

    return UKSeasonalHalfHourlyProfile(
        season=season,
        ambient_temp_c=temp_c,
        import_price_gbp_per_kwh=tuple(np.round(imp, 4)),
        export_price_gbp_per_kwh=tuple(np.round(exp, 4)),
        carbon_intensity_gco2_per_kwh=tuple(np.round(carbon, 2)),
        pv_cf_per_kwp=tuple(np.round(pv, 4)),
        domestic_load_kw_per_home=tuple(np.round(load, 4)),
        dso_flex_window_sp=(32, 38),
    )


@dataclass(frozen=True)
class DNOFeederSpec:
    """UK LV feeder & ENA G99/G100 constraints (statutory BS EN 50160 / ESQCR 230 V +10 % / -6 %)."""

    feeder_id: str = "LV-TX-01"
    transformer_rating_kva: float = 250.0
    power_factor: float = 0.98
    g100_import_limit_kw: float | None = None
    g100_export_limit_kw: float | None = None
    nominal_line_to_neutral_v: float = 230.0
    max_voltage_rise_pu: float = 0.10  # UK statutory +10 % (253.0 V)
    max_voltage_drop_pu: float = 0.06  # UK statutory -6 % (216.2 V)
    thevenin_r_ohm: float = 0.14  # Equivalent 3-phase LV feeder resistance seen at load cluster


@dataclass(frozen=True)
class G100AllocationResult:
    """Result of ENA G100 Customer Export/Import Limiting & LV statutory voltage/thermal check."""

    approved_ev_powers_kw: dict[str, float]
    curtailed_kw: float
    net_feeder_import_kw: float
    estimated_voltage_pu: float
    estimated_voltage_v: float
    within_statutory_limits: bool


def apply_g100_feeder_envelope(
    feeder: DNOFeederSpec,
    *,
    passive_net_load_kw: float,
    requested_ev_powers_kw: dict[str, float],
) -> G100AllocationResult:
    """Enforce UK DNO transformer thermal, ENA G100 import/export, and +10%/-6% voltage limits proportionally.

    ``passive_net_load_kw`` is building demand minus local PV generation (+import / -export).
    ``requested_ev_powers_kw`` maps ``evse_id -> kW`` (+charging / -V2X discharging).
    """
    tx_active_kw = feeder.transformer_rating_kva * feeder.power_factor
    # Convert statutory voltage bounds into active-power bounds on 3-phase LV equivalent (V_3ph = 400 V):
    # Delta_V_pu ~= (R_ohm * P_total_W) / (3 * V_ln^2)
    v_denom_kw = (3.0 * (feeder.nominal_line_to_neutral_v**2)) / (max(1e-6, feeder.thevenin_r_ohm) * 1000.0)
    v_max_import_kw = feeder.max_voltage_drop_pu * v_denom_kw
    v_max_export_kw = feeder.max_voltage_rise_pu * v_denom_kw

    max_imp_kw = min(tx_active_kw, v_max_import_kw)
    if feeder.g100_import_limit_kw is not None:
        max_imp_kw = min(max_imp_kw, max(0.0, feeder.g100_import_limit_kw))

    max_exp_kw = min(tx_active_kw, v_max_export_kw)
    if feeder.g100_export_limit_kw is not None:
        max_exp_kw = min(max_exp_kw, max(0.0, feeder.g100_export_limit_kw))

    chg_sum = sum(p for p in requested_ev_powers_kw.values() if p > 0.0)
    dis_sum = sum(-p for p in requested_ev_powers_kw.values() if p < 0.0)
    net_req = float(passive_net_load_kw) + chg_sum - dis_sum

    approved = dict(requested_ev_powers_kw)
    curtailed_kw = 0.0

    if net_req > max_imp_kw + 1e-6 and chg_sum > 1e-6:
        excess = net_req - max_imp_kw
        cut = min(chg_sum, excess)
        scale = max(0.0, (chg_sum - cut) / chg_sum)
        for k, p in approved.items():
            if p > 0.0:
                approved[k] = p * scale
        curtailed_kw = cut
    elif -net_req > max_exp_kw + 1e-6 and dis_sum > 1e-6:
        excess = (-net_req) - max_exp_kw
        cut = min(dis_sum, excess)
        scale = max(0.0, (dis_sum - cut) / dis_sum)
        for k, p in approved.items():
            if p < 0.0:
                approved[k] = p * scale
        curtailed_kw = cut

    net_final_kw = float(passive_net_load_kw) + sum(approved.values())
    # Positive net import drops voltage; negative net import (export) raises voltage
    dv_pu = -net_final_kw / v_denom_kw
    v_pu = 1.0 + dv_pu
    ok = (
        net_final_kw <= max_imp_kw + 1e-5
        and -net_final_kw <= max_exp_kw + 1e-5
        and (1.0 - feeder.max_voltage_drop_pu - 1e-5) <= v_pu <= (1.0 + feeder.max_voltage_rise_pu + 1e-5)
    )
    return G100AllocationResult(
        approved_ev_powers_kw=approved,
        curtailed_kw=curtailed_kw,
        net_feeder_import_kw=net_final_kw,
        estimated_voltage_pu=round(v_pu, 5),
        estimated_voltage_v=round(v_pu * feeder.nominal_line_to_neutral_v, 3),
        within_statutory_limits=ok,
    )


@dataclass(frozen=True)
class DSOFlexContract:
    """Standardized UK DSO Flexibility Service contract (UKPN / NGED / SSEN / SPEN style)."""

    product: DSOProductType = "Secure"
    contracted_flex_kw: float = 50.0
    availability_gbp_per_mw_h: float = 12.5
    utilisation_gbp_per_mwh: float = 300.0
    full_payment_delivery_ratio: float = 0.95
    minimum_threshold_ratio: float = 0.60


@dataclass(frozen=True)
class DSOFlexSettlement:
    """Financial and reliability settlement of one UK DSO flexibility dispatch window."""

    product: DSOProductType
    contracted_kwh: float
    delivered_kwh: float
    delivery_ratio: float
    performance_factor: float
    availability_payment_gbp: float
    utilisation_payment_gbp: float
    under_delivery_penalty_gbp: float
    net_revenue_gbp: float


def settle_dso_flex_window(
    contract: DSOFlexContract,
    *,
    baseline_import_kw: list[float] | np.ndarray,
    metered_import_kw: list[float] | np.ndarray,
    dt_s: float = 1800.0,
) -> DSOFlexSettlement:
    """Settle delivered flexibility against baseline using UK DSO performance-factor rules."""
    base = np.asarray(baseline_import_kw, dtype=float)
    met = np.asarray(metered_import_kw, dtype=float)
    if base.shape != met.shape or base.size == 0:
        raise ValueError("baseline_import_kw and metered_import_kw must be non-empty arrays of equal shape")
    dt_h = float(dt_s) / 3600.0
    window_h = base.size * dt_h
    flex_kw = np.maximum(0.0, base - met)
    delivered_kwh = float(np.sum(flex_kw) * dt_h)
    contracted_kwh = max(1e-6, float(contract.contracted_flex_kw) * window_h)
    ratio = delivered_kwh / contracted_kwh

    if ratio >= contract.full_payment_delivery_ratio:
        perf = 1.0
        penalty = 0.0
    elif ratio >= contract.minimum_threshold_ratio:
        # Linear taper between minimum threshold (60 %) and full payment threshold (95 %)
        span = max(1e-6, contract.full_payment_delivery_ratio - contract.minimum_threshold_ratio)
        perf = 0.5 + 0.5 * ((ratio - contract.minimum_threshold_ratio) / span)
        penalty = 0.0
    else:
        perf = 0.0
        # Clawback penalty when delivery falls below 60 % firm threshold
        shortfall_mwh = max(0.0, (contract.minimum_threshold_ratio * contracted_kwh - delivered_kwh)) / 1000.0
        penalty = 0.5 * shortfall_mwh * contract.utilisation_gbp_per_mwh

    avail_gbp = (contract.contracted_flex_kw / 1000.0) * window_h * contract.availability_gbp_per_mw_h * perf
    capped_deliv_mwh = min(delivered_kwh, 1.2 * contracted_kwh) / 1000.0
    util_gbp = capped_deliv_mwh * contract.utilisation_gbp_per_mwh * perf
    net = avail_gbp + util_gbp - penalty

    return DSOFlexSettlement(
        product=contract.product,
        contracted_kwh=round(contracted_kwh, 4),
        delivered_kwh=round(delivered_kwh, 4),
        delivery_ratio=round(ratio, 4),
        performance_factor=round(perf, 4),
        availability_payment_gbp=round(avail_gbp, 4),
        utilisation_payment_gbp=round(util_gbp, 4),
        under_delivery_penalty_gbp=round(penalty, 4),
        net_revenue_gbp=round(net, 4),
    )


@dataclass(frozen=True)
class UKDNOGroupShare:
    """Projected 2030 GB EV distribution across the 6 UK DNO licence groups."""

    code: str
    name: str
    ev_share: float


UK_DNO_GROUPS_2030: tuple[UKDNOGroupShare, ...] = (
    UKDNOGroupShare("UKPN", "UK Power Networks (East, London, South East)", 0.28),
    UKDNOGroupShare("NGED", "National Grid Electricity Distribution (Midlands, SW, Wales)", 0.24),
    UKDNOGroupShare("SSEN", "Scottish & Southern Electricity Networks (North Scotland, Central Southern)", 0.14),
    UKDNOGroupShare("NPg", "Northern Powergrid (North East, Yorkshire)", 0.13),
    UKDNOGroupShare("SPEN", "SP Energy Networks (Central/South Scotland, Manweb)", 0.11),
    UKDNOGroupShare("ENWL", "Electricity North West", 0.10),
)


def extrapolate_uk_2gw_target(
    per_ev_peak_flex_kw_samples: list[float] | np.ndarray,
    *,
    target_gw: float = 2.0,
    projected_uk_2030_bev_parc: int = 9_500_000,
    plugged_in_concurrency: float = 0.62,
    driver_opt_in_rate: float = 0.85,
    interop_availability: float = 0.98,
    seed: int = 42,
) -> dict[str, Any]:
    """Extrapolate trial/co-simulation per-EV winter-peak flexibility to UKRI's 2 GW by 2030 CESM target.

    Computes ``P50`` (median) and ``P90`` (10th-percentile firm) kW per plugged-in EV, applies concurrency,
    opt-in, and multiparty protocol availability deratings, and reports the required V2X-enabled UK fleet size
    and regional DNO MW breakdown.
    """
    arr = np.asarray(per_ev_peak_flex_kw_samples, dtype=float).ravel()
    if arr.size == 0:
        raise ValueError("per_ev_peak_flex_kw_samples must be non-empty")

    p50_plugged_kw = float(np.percentile(arr, 50.0))
    p90_plugged_kw = float(np.percentile(arr, 10.0))
    mean_plugged_kw = float(np.mean(arr))

    rng = np.random.default_rng(seed)
    boots = rng.choice(arr, size=(400, arr.size), replace=True)
    ci_low_kw, ci_high_kw = np.percentile(np.mean(boots, axis=1), [2.5, 97.5])

    derate = max(1e-6, float(plugged_in_concurrency) * float(driver_opt_in_rate) * float(interop_availability))
    firm_kw_per_enrolled_ev = max(0.05, p90_plugged_kw * derate)
    expected_kw_per_enrolled_ev = max(0.05, p50_plugged_kw * derate)

    target_kw = float(target_gw) * 1_000_000.0
    evs_needed_firm_p90 = int(np.ceil(target_kw / firm_kw_per_enrolled_ev))
    evs_needed_expected_p50 = int(np.ceil(target_kw / expected_kw_per_enrolled_ev))

    return {
        "mission_target_gw": round(float(target_gw), 3),
        "plugged_in_peak_kw_per_ev": {
            "mean": round(mean_plugged_kw, 3),
            "p50_median": round(p50_plugged_kw, 3),
            "p90_firm": round(p90_plugged_kw, 3),
            "mean_95ci": [round(float(ci_low_kw), 3), round(float(ci_high_kw), 3)],
        },
        "portfolio_derating_factors": {
            "plugged_in_concurrency": round(float(plugged_in_concurrency), 3),
            "driver_opt_in_rate": round(float(driver_opt_in_rate), 3),
            "interop_availability": round(float(interop_availability), 3),
            "combined_factor": round(derate, 4),
        },
        "effective_kw_per_enrolled_ev": {
            "p50_expected_kw": round(expected_kw_per_enrolled_ev, 3),
            "p90_firm_kw": round(firm_kw_per_enrolled_ev, 3),
        },
        "uk_2030_scale_up": {
            "projected_uk_bev_parc_2030": int(projected_uk_2030_bev_parc),
            "enrolled_v2x_evs_for_target_p90_firm": evs_needed_firm_p90,
            "enrolled_v2x_evs_for_target_p50_expected": evs_needed_expected_p50,
            "share_of_2030_uk_bev_parc_p90_pct": round(
                100.0 * evs_needed_firm_p90 / max(1, projected_uk_2030_bev_parc), 2
            ),
            "share_of_2030_uk_bev_parc_p50_pct": round(
                100.0 * evs_needed_expected_p50 / max(1, projected_uk_2030_bev_parc), 2
            ),
        },
        "dno_regional_allocation": [
            {
                "dno_code": dno.code,
                "dno_name": dno.name,
                "firm_flex_mw": round(float(target_gw) * 1000.0 * dno.ev_share, 1),
                "enrolled_evs_p90": int(np.ceil(evs_needed_firm_p90 * dno.ev_share)),
            }
            for dno in UK_DNO_GROUPS_2030
        ],
    }
