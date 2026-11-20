# `v2x-interop`

Standalone, zero-simulator-dependency Python library for **multiparty interoperable bidirectional EV charging (V2X)**, **EV battery State-of-Health (SOH) wear attribution**, and **UK distribution network / flexibility market modelling** (aligned with **ISO 15118-20**, **OCPP 2.1**, **OpenADR 3.0**, **ENA G99/G100**, **IEA Task 53**, and **UKRI Clean Energy Superpower Mission / Consumer-Led Flexibility** requirements).

## Features

- **`v2x_interop.iso15118_20`** — ISO 15118-20 Bidirectional Power Transfer (`BPT_Dynamic` & `BPT_Scheduled`) control envelopes with IEC 61851 AC 6 A deadband handling, CC-CV high-SoC taper, `MinimumSOC` V2G cut-off, and departure-trajectory feasibility protection.
- **`v2x_interop.ocpp21`** — OCPP 2.0.1 / 2.1 bidirectional `SetChargingProfileRequest` (`CentralSetpoint`, `dischargeLimit`, `Idle`) and `TransactionEventRequest` wire codecs.
- **`v2x_interop.openadr3`** — OpenADR 3.0 / UK DSO dynamic price, capacity-limit, carbon-intensity, and islanding event resolution.
- **`v2x_interop.multiparty`** — Five-party safety & cybersecurity arbitrator (`Driver` $\leftrightarrow$ `OEM BMS` $\leftrightarrow$ `EVSE` $\leftrightarrow$ `CPO CSMS` $\leftrightarrow$ `Aggregator` $\leftrightarrow$ `DSO`) with HMAC-SHA256 schedule authentication, anti-replay sequence checks, autonomous WAN-loss fallback, and the 12-scenario **IEA Task 53 Interoperability Matrix** (`run_task53_interop_matrix()`).
- **`v2x_interop.soh`** — Semi-empirical `NMC811` & `LFP` battery State-of-Health (`BatterySOHTracker`) separating **Arrhenius calendar fade**, **driving cycle fade**, **charging fade**, and **V2X discharge fade**, plus marginal cell-wear pricing (`£/kWh`) for MILP / MPC / RL controllers.
- **`v2x_interop.uk_grid`** — UK seasonal half-hourly tariff & carbon curves, **ENA G99/G100** Customer Export/Import Limiting with UK statutory **BS EN 50160 / ESQCR** voltage bounds (`230 V +10% / -6%`), **UK DSO Flexibility Product** settlement (`Sustain`, `Secure`, `Dynamic`, `Restore`), and Monte Carlo `P50`/`P90` extrapolation to the **UK 2030 2 GW Consumer-Led Flexibility** target across all 6 UK DNO groups.

## Installation

```bash
pip install git+https://github.com/M-Colley/v2x-interop.git
```

## Quick Example

```python
from v2x_interop import (
    BatterySOHTracker,
    arbitrate_multiparty_setpoint,
    build_bpt_dynamic_envelope,
    run_task53_interop_matrix,
    sign_aggregator_command,
)

env = build_bpt_dynamic_envelope(
    vehicle_id="ev-01",
    current_soc=0.72,
    usable_capacity_kwh=60.0,
    max_charge_kw=7.4,
    max_discharge_kw=7.4,
    departure_in_s=6 * 3600,
)
cmd = sign_aggregator_command(
    session_id="tx-01",
    seq_no=1,
    issued_at_s=0.0,
    requested_power_kw=-6.0,
    secret_key=b"shared-csms-fsp-secret",
)
res = arbitrate_multiparty_setpoint(
    envelope=env,
    evse_max_charge_kw=7.4,
    evse_max_discharge_kw=7.4,
    dso_export_limit_kw=5.0,
    command=cmd,
    secret_key=b"shared-csms-fsp-secret",
    now_s=5.0,
)
assert res.approved_power_kw == -5.0  # Clamped by ENA G100 export cap

soh = BatterySOHTracker.from_chemistry("ev-01", 60.0, "NMC811")
snap = soh.step(1800.0, soc=0.70, cell_power_kw=-5.0, activity="v2x_discharge")
report = run_task53_interop_matrix()
assert report["pass_rate_pct"] == 100.0
```
