"""Semi-empirical Li-ion EV battery State-of-Health (SOH), warranty & wear-attribution ledger.

Supports NMC and LFP chemistries and separates calendar aging (Arrhenius temperature + high-SoC storage stress)
from driving cycle wear, charging wear, and V2X discharge wear — directly addressing UKRI Competition 2613's
battery SOH monitoring and driver/OEM confidence requirements.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "BatteryChemistry",
    "ChemistryParams",
    "NMC811_PARAMS",
    "LFP_PARAMS",
    "SOHSnapshot",
    "BatterySOHTracker",
]

BatteryChemistry = Literal["NMC811", "LFP"]
StepActivity = Literal["idle", "driving", "charge", "v2x_discharge"]

_GAS_CONST = 8.314462618  # J / (mol * K)
_T_REF_K = 298.15  # 25 degC


@dataclass(frozen=True)
class ChemistryParams:
    """Semi-empirical calendar + throughput fade coefficients calibrated around 25 degC."""

    chemistry: BatteryChemistry
    # Calendar fade (% capacity loss per sqrt(day) at 25 degC and 50% SoC, scaled smoothly per hour)
    calendar_fade_pct_per_year_25c_50soc: float
    calendar_ea_j_per_mol: float
    calendar_soc_slope: float  # exp(calendar_soc_slope * (soc - 0.5))
    # Cycle fade (% capacity loss per Equivalent Full Cycle at 0.5C, 25 degC, mid-SoC)
    cycle_fade_pct_per_efc_ref: float
    cycle_c_rate_alpha: float
    cycle_high_soc_penalty: float
    resistance_to_fade_ratio: float
    eol_fade_pct: float = 20.0
    warranty_years: float = 8.0
    warranty_efc: float = 1500.0
    pack_cost_gbp_per_kwh: float = 115.0


NMC811_PARAMS = ChemistryParams(
    chemistry="NMC811",
    calendar_fade_pct_per_year_25c_50soc=1.35,
    calendar_ea_j_per_mol=24500.0,
    calendar_soc_slope=1.35,
    cycle_fade_pct_per_efc_ref=0.0115,  # ~17.25 % over 1,500 EFC at reference conditions
    cycle_c_rate_alpha=0.38,
    cycle_high_soc_penalty=0.55,
    resistance_to_fade_ratio=1.6,
    eol_fade_pct=20.0,
    warranty_years=8.0,
    warranty_efc=1500.0,
    pack_cost_gbp_per_kwh=120.0,
)

LFP_PARAMS = ChemistryParams(
    chemistry="LFP",
    calendar_fade_pct_per_year_25c_50soc=0.85,
    calendar_ea_j_per_mol=21000.0,
    calendar_soc_slope=0.65,
    cycle_fade_pct_per_efc_ref=0.0055,  # ~16.5 % over 3,000 EFC at reference conditions
    cycle_c_rate_alpha=0.25,
    cycle_high_soc_penalty=0.25,
    resistance_to_fade_ratio=1.2,
    eol_fade_pct=20.0,
    warranty_years=8.0,
    warranty_efc=3000.0,
    pack_cost_gbp_per_kwh=95.0,
)


@dataclass(frozen=True)
class SOHSnapshot:
    """Immutable telemetry record of EV battery health and wear attribution."""

    vehicle_id: str
    chemistry: BatteryChemistry
    nominal_capacity_kwh: float
    available_capacity_kwh: float
    soh_pct: float
    total_fade_pct: float
    calendar_fade_pct: float
    driving_cycle_fade_pct: float
    charge_cycle_fade_pct: float
    v2x_discharge_fade_pct: float
    resistance_growth_pct: float
    equivalent_full_cycles: float
    v2x_discharged_kwh: float
    driving_consumed_kwh: float
    charged_kwh: float
    warranty_throughput_remaining_pct: float


class BatterySOHTracker:
    """Per-vehicle Li-ion State-of-Health monitor with separated calendar/driving/charge/V2X fade."""

    def __init__(
        self,
        vehicle_id: str,
        nominal_capacity_kwh: float,
        *,
        params: ChemistryParams = NMC811_PARAMS,
        initial_soh_pct: float = 100.0,
    ) -> None:
        if nominal_capacity_kwh <= 0.0:
            raise ValueError("nominal_capacity_kwh must be > 0")
        if not (0.0 < initial_soh_pct <= 100.0):
            raise ValueError("initial_soh_pct must be in (0, 100]")
        self.vehicle_id = vehicle_id
        self.nominal_capacity_kwh = float(nominal_capacity_kwh)
        self.params = params
        self._initial_fade_pct = 100.0 - float(initial_soh_pct)
        self.calendar_fade_pct = 0.0
        self.driving_cycle_fade_pct = 0.0
        self.charge_cycle_fade_pct = 0.0
        self.v2x_discharge_fade_pct = 0.0
        self.throughput_kwh = 0.0
        self.v2x_discharged_kwh = 0.0
        self.driving_consumed_kwh = 0.0
        self.charged_kwh = 0.0
        self.elapsed_s = 0.0

    @classmethod
    def from_chemistry(
        cls,
        vehicle_id: str,
        nominal_capacity_kwh: float,
        chemistry: BatteryChemistry = "NMC811",
        initial_soh_pct: float = 100.0,
    ) -> BatterySOHTracker:
        prm = LFP_PARAMS if chemistry == "LFP" else NMC811_PARAMS
        return cls(vehicle_id, nominal_capacity_kwh, params=prm, initial_soh_pct=initial_soh_pct)

    @property
    def total_fade_pct(self) -> float:
        return min(
            99.0,
            self._initial_fade_pct
            + self.calendar_fade_pct
            + self.driving_cycle_fade_pct
            + self.charge_cycle_fade_pct
            + self.v2x_discharge_fade_pct,
        )

    @property
    def soh_pct(self) -> float:
        return max(1.0, 100.0 - self.total_fade_pct)

    @property
    def available_capacity_kwh(self) -> float:
        return self.nominal_capacity_kwh * (self.soh_pct / 100.0)

    @property
    def equivalent_full_cycles(self) -> float:
        return self.throughput_kwh / (2.0 * self.nominal_capacity_kwh)

    def _arrhenius(self, temp_c: float) -> float:
        t_k = max(233.15, float(temp_c) + 273.15)
        return math.exp((self.params.calendar_ea_j_per_mol / _GAS_CONST) * ((1.0 / _T_REF_K) - (1.0 / t_k)))

    def _cycle_stress_multiplier(self, abs_power_kw: float, soc: float, temp_c: float) -> float:
        c_rate = max(0.05, abs_power_kw / self.nominal_capacity_kwh)
        c_factor = (c_rate / 0.5) ** self.params.cycle_c_rate_alpha
        soc_clamped = min(1.0, max(0.0, float(soc)))
        # U-shaped electrode stress at extreme high (>0.80) or very low (<0.15) SoC
        extreme = max(0.0, soc_clamped - 0.80) / 0.20 + max(0.0, 0.15 - soc_clamped) / 0.15
        soc_factor = 1.0 + self.params.cycle_high_soc_penalty * extreme
        # Mild thermal acceleration above 25 degC and lithium-plating stress below 5 degC
        temp_factor = 1.0 + 0.015 * max(0.0, temp_c - 25.0) + 0.025 * max(0.0, 5.0 - temp_c)
        return c_factor * soc_factor * temp_factor

    def step(
        self,
        dt_s: float,
        *,
        soc: float,
        cell_power_kw: float = 0.0,
        activity: StepActivity | None = None,
        ambient_temp_c: float = 15.0,
    ) -> SOHSnapshot:
        """Advance battery health by ``dt_s`` seconds.

        Args:
            dt_s: Step duration in seconds.
            soc: Mean State of Charge in ``[0, 1]`` during the step.
            cell_power_kw: Signed battery-side power (+charging cells, -discharging cells).
            activity: Explicit attribution label; inferred from ``cell_power_kw`` if ``None``.
            ambient_temp_c: Ambient/pack temperature in Celsius (default 15 degC UK mean).
        """
        if dt_s <= 0.0:
            return self.snapshot()
        dt_h = float(dt_s) / 3600.0
        dt_yr = float(dt_s) / (365.25 * 86400.0)
        soc_c = min(1.0, max(0.0, float(soc)))

        # 1. Calendar aging (scales with Arrhenius temperature and high-SoC storage potential)
        cal_stress = self._arrhenius(ambient_temp_c) * math.exp(self.params.calendar_soc_slope * (soc_c - 0.5))
        self.calendar_fade_pct += self.params.calendar_fade_pct_per_year_25c_50soc * cal_stress * dt_yr

        # 2. Throughput / cycle aging
        abs_p = abs(float(cell_power_kw))
        if abs_p > 1e-6:
            energy_kwh = abs_p * dt_h
            self.throughput_kwh += energy_kwh
            d_efc = energy_kwh / (2.0 * self.nominal_capacity_kwh)
            # Internal Joule self-heating proxy (~2 degC per 0.5C)
            cell_temp_c = ambient_temp_c + 4.0 * (abs_p / self.nominal_capacity_kwh)
            mult = self._cycle_stress_multiplier(abs_p, soc_c, cell_temp_c)
            d_fade = self.params.cycle_fade_pct_per_efc_ref * mult * d_efc

            resolved: StepActivity
            if activity is not None:
                resolved = activity
            elif cell_power_kw > 0.0:
                resolved = "charge"
            else:
                resolved = "v2x_discharge"

            if resolved == "driving":
                self.driving_cycle_fade_pct += d_fade
                self.driving_consumed_kwh += energy_kwh
            elif resolved == "v2x_discharge":
                self.v2x_discharge_fade_pct += d_fade
                self.v2x_discharged_kwh += energy_kwh
            elif resolved == "charge":
                self.charge_cycle_fade_pct += d_fade
                self.charged_kwh += energy_kwh

        self.elapsed_s += float(dt_s)
        return self.snapshot()

    def marginal_v2x_wear_gbp_per_kwh(
        self,
        *,
        power_kw: float = 7.4,
        soc: float = 0.60,
        ambient_temp_c: float = 15.0,
    ) -> float:
        """Marginal battery wear cost (£/kWh round-trip throughput) for economic V2X dispatch.

        Prices both the discharge half-cycle and the subsequent recharge half-cycle against pack replacement value
        at ``eol_fade_pct`` (default 20 % fade).
        """
        abs_p = max(0.5, abs(float(power_kw)))
        # 1 kWh discharged + 1 kWh recharged = 2 kWh cell throughput = 1 / nominal_capacity_kwh EFC
        efc_per_kwh_cycled = 1.0 / self.nominal_capacity_kwh
        mult = self._cycle_stress_multiplier(abs_p, soc, ambient_temp_c + 4.0 * (abs_p / self.nominal_capacity_kwh))
        fade_pct_per_kwh = self.params.cycle_fade_pct_per_efc_ref * mult * efc_per_kwh_cycled
        pack_value_gbp = self.nominal_capacity_kwh * self.params.pack_cost_gbp_per_kwh
        return pack_value_gbp * (fade_pct_per_kwh / self.params.eol_fade_pct)

    def snapshot(self) -> SOHSnapshot:
        rem_efc_pct = max(0.0, 100.0 * (1.0 - self.equivalent_full_cycles / self.params.warranty_efc))
        return SOHSnapshot(
            vehicle_id=self.vehicle_id,
            chemistry=self.params.chemistry,
            nominal_capacity_kwh=self.nominal_capacity_kwh,
            available_capacity_kwh=self.available_capacity_kwh,
            soh_pct=self.soh_pct,
            total_fade_pct=self.total_fade_pct,
            calendar_fade_pct=self.calendar_fade_pct,
            driving_cycle_fade_pct=self.driving_cycle_fade_pct,
            charge_cycle_fade_pct=self.charge_cycle_fade_pct,
            v2x_discharge_fade_pct=self.v2x_discharge_fade_pct,
            resistance_growth_pct=self.total_fade_pct * self.params.resistance_to_fade_ratio,
            equivalent_full_cycles=self.equivalent_full_cycles,
            v2x_discharged_kwh=self.v2x_discharged_kwh,
            driving_consumed_kwh=self.driving_consumed_kwh,
            charged_kwh=self.charged_kwh,
            warranty_throughput_remaining_pct=rem_efc_pct,
        )
