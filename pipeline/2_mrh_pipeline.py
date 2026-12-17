"""MRH hospital BI prototype: the whole data pipeline in ONE file.

What it does, in order:
  1. Generates synthetic raw register exports (messy, like hand-copied hospital registers) into ./raw_data
  2. Extracts them, cleans them (duplicates, dates, spellings, missing values) and builds the star schema
  3. Loads everything into PostgreSQL (schema bi)

Before running: run 1_mrh_database_setup.sql on an empty PostgreSQL database.
Install once:   pip install pandas numpy pyyaml sqlalchemy psycopg2-binary
Run:            python 2_mrh_pipeline.py
All data is synthetic. Settings are in CONFIG_YAML below; every value is tagged with its source or "assumption".
"""
import getpass, hashlib, json, math, os, secrets, sys, uuid
from pathlib import Path
import numpy as np
import pandas as pd
import yaml
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent

CONFIG_YAML = r"""
# All parameters for the synthetic data generator.
# Every value is tagged with its source. "assumption" means I chose it and
# can defend it, but the hospital is made up.
#
# Sources used for calibration:
#   [S1] Siamisang, Tlhakanelo and Mhaladi (2020), emergency department
#        at Princess Marina Hospital, Botswana.
#   [M]  Scenario assumption: total beds.
#   [B]  Scenario assumption: nursing ratios.

seed: 20261121                 # fixed so every run reproduces the same data

period:
  start: "2024-10-01"          # first day of the extract
  end: "2026-10-31"            # last day of the extract
warmup_days: 60                # simulated before the period so wards start full
extract_end: "2026-10-31 23:59"  # patients still admitted at this moment have no discharge

patient_pool_size: 250000      # assumption: pool of synthetic patient references

departments:
  AE:
    name: "Accident and Emergency"
    beds: 32                   # assumption: resus and observation bays
    inpatient: false
  MED:
    name: "Medical Ward"
    beds: 160                  # assumption (the total and the split are scenario choices)
    inpatient: true
    target_occupancy: 1.12     # assumption: the scenario hospital runs over capacity
    los_median_days: 7.0       # assumption
    los_sigma: 0.70            # assumption
    mortality: 0.055           # assumption
  SURG:
    name: "Surgical Ward"
    beds: 130
    inpatient: true
    target_occupancy: 1.05
    los_median_days: 6.0
    los_sigma: 0.80
    mortality: 0.025
  PAED:
    name: "Paediatric Ward"
    beds: 80
    inpatient: true
    target_occupancy: 0.95
    los_median_days: 4.0
    los_sigma: 0.60
    mortality: 0.020
  MAT:
    name: "Maternity Ward"
    beds: 90
    inpatient: true
    target_occupancy: 1.02
    los_median_days: 2.5
    los_sigma: 0.40
    mortality: 0.003
  ICU:
    name: "Intensive Care Unit"
    beds: 40
    inpatient: true
    target_occupancy: 0.90
    los_median_days: 5.0
    los_sigma: 0.90
    mortality: 0.200

ae:
  base_daily_arrivals: 55      # assumption
  annual_growth: 0.03          # assumption
  # Monday..Sunday
  dow_factor: [1.12, 1.05, 1.00, 1.00, 1.03, 0.95, 0.90]       # assumption
  # January..December. Slight winter (Jun-Aug) respiratory peak and December
  # trauma bump. Assumption, not a published Botswana pattern.
  month_factor: [1.00, 0.98, 1.00, 1.00, 1.03, 1.08, 1.10, 1.06, 1.00, 1.00, 1.00, 1.04]
  # Share of arrivals by hour 0..23. Assumption: late-morning and evening peaks.
  hour_share: [0.020, 0.015, 0.013, 0.012, 0.012, 0.016, 0.026, 0.040,
               0.055, 0.066, 0.072, 0.072, 0.068, 0.062, 0.057, 0.054,
               0.054, 0.056, 0.058, 0.056, 0.050, 0.040, 0.030, 0.026]
  # South African Triage Scale colours: red, orange, yellow, green. Assumption.
  triage_share: [0.04, 0.14, 0.32, 0.50]
  # Outcome by triage colour: discharged, admitted, referred, lwbs, died. Assumption.
  outcome_by_triage:
    red:    [0.15, 0.62, 0.08, 0.00, 0.15]
    orange: [0.40, 0.45, 0.12, 0.01, 0.02]
    yellow: [0.66, 0.20, 0.10, 0.03, 0.01]
    green:  [0.80, 0.05, 0.09, 0.05, 0.01]
  # [S1] median wait, triage to medical officer review: 4.45 hours
  target_median_wait_min: 267
  # [S1] median ED length of stay 9.60 hours, 72.5% staying longer than 6 hours
  target_median_los_min: 576
  los_sigma: 0.786             # solved so that P(LOS > 6h) = 72.5% given the median above
  los_cap_min: 2880            # assumption: ED stays are capped at 48 hours
  # Outcome multipliers on length of stay: discharged, admitted, referred, lwbs, died. Assumption.
  los_outcome_mult: [0.90, 1.25, 1.00, 1.00, 0.60]
  # Mean wait as a fraction of length of stay, by triage colour. Assumption.
  wait_fraction_mean: [0.05, 0.25, 0.45, 0.55]
  wait_fraction_concentration: 6.0
  # Built-in relationship (declared in the data card): waits rise at busy hours.
  wait_load_sensitivity: 0.30
  triage_delay_median_min: 11  # assumption: arrival to triage
  triage_delay_sigma: 0.60
  lwbs_wait_median_min: 180    # assumption
  lwbs_wait_sigma: 0.60
  diagnosis_share:             # assumption
    "Injury and trauma": 0.26
    "Respiratory": 0.17
    "Infectious and parasitic": 0.15
    "Circulatory": 0.08
    "Digestive": 0.10
    "Other": 0.24
  # Ward an admitted A&E patient goes to, by diagnosis. Assumption.
  ward_by_diagnosis:
    "Injury and trauma": {SURG: 0.75, ICU: 0.08, MED: 0.17}
    "Respiratory": {MED: 0.70, PAED: 0.20, ICU: 0.10}
    "Infectious and parasitic": {MED: 0.55, PAED: 0.40, ICU: 0.05}
    "Circulatory": {MED: 0.85, ICU: 0.15}
    "Digestive": {SURG: 0.50, MED: 0.50}
    "Other": {MED: 0.45, SURG: 0.30, PAED: 0.25}

inpatient:
  direct_dow_factor: [1.05, 1.05, 1.00, 1.00, 1.00, 0.90, 0.90]   # assumption: fewer elective weekend admissions
  referral_share: 0.04                    # assumption: transferred out
  readmission_repeat_share: 0.07          # assumption: share of direct admissions that are a repeat within 30 days
  diagnosis_by_dept:                      # assumption
    MED:
      "Circulatory": 0.25
      "Respiratory": 0.20
      "Infectious and parasitic": 0.25
      "Digestive": 0.12
      "Neoplasms": 0.08
      "Other": 0.10
    SURG:
      "Injury and trauma": 0.30
      "Digestive": 0.30
      "Neoplasms": 0.12
      "Other": 0.28
    PAED:
      "Respiratory": 0.35
      "Infectious and parasitic": 0.30
      "Perinatal and neonatal": 0.10
      "Injury and trauma": 0.10
      "Other": 0.15
    MAT:
      "Maternal and obstetric": 0.93
      "Other": 0.07
    ICU:
      "Respiratory": 0.30
      "Circulatory": 0.25
      "Injury and trauma": 0.25
      "Infectious and parasitic": 0.20

staffing:
  # Patients per nurse by shift on general wards. [B] reports 1:30 for general inpatient nursing.
  patients_per_nurse: {morning: 30, afternoon: 32, night: 40}
  patients_per_nurse_sd: 3.0
  icu_patients_per_nurse: 3    # [B] reports 1:3 for critical care
  ae_nurses: {morning: 7, afternoon: 7, night: 5}      # assumption
  ae_doctors: {morning: 3, afternoon: 3, night: 2}     # assumption
  ward_doctor_patients_each: 40                        # assumption
  # Built-in relationship (declared in the data card): overtime rises with occupancy.
  overtime_base_hours: 2.0
  overtime_per_occupancy_over_100pct: 18.0

# Data defects injected into the RAW files, simulating the transcription errors
# found when one clinical event is copied by hand five times. Rates are shares of rows.
defects:
  duplicate_rows: 0.015
  mixed_timestamp_format: 0.08
  missing_seen_time: 0.020
  missing_outcome: 0.015
  departure_before_arrival: 0.004
  implausible_wait: 0.003
  missing_discharge_time: 0.010
  roster_bad_value: 0.020
  roster_negative_overtime: 0.003

"""

# ============================================================ 1. GENERATE RAW DATA



CATS = ["red", "orange", "yellow", "green"]
OUTCOMES = ["discharged", "admitted", "referred", "lwbs", "died"]
SHIFTS = ["morning", "afternoon", "night"]
ISO = "%Y-%m-%d %H:%M"
UK = "%d/%m/%Y %H:%M"

# Messy spellings, as they appear in handwritten registers. The canonical
# value is always one of the choices, so some rows are already clean.
DEPT_VARIANTS = {
    "AE": ["A&E", "AE", "Accident & Emergency", "a&e", "A & E", "Accident and Emergency"],
    "MED": ["Medical", "MED", "Med Ward", "medical ward", "Medical Ward"],
    "SURG": ["Surgical", "SURG", "Surgical Ward", "surgery", "Surg"],
    "PAED": ["Paediatric", "PAED", "Paeds", "paediatrics", "Peds Ward"],
    "MAT": ["Maternity", "MAT", "Maternity Ward", "maternity ward"],
    "ICU": ["ICU", "Intensive Care", "Intensive Care Unit", "icu"],
}
TRIAGE_VARIANTS = {
    "red": ["Red", "RED", "red", "R", "Red "],
    "orange": ["Orange", "ORANGE", "orange", "O", "Orange "],
    "yellow": ["Yellow", "YELLOW", "yellow", "Y", "Yellow "],
    "green": ["Green", "GREEN", "green", "G", "Green "],
}
OUTCOME_VARIANTS = {
    "discharged": ["Discharged", "discharged home", "DISCHARGED", "Disch"],
    "admitted": ["Admitted", "admit", "ADMITTED", "Admission"],
    "referred": ["Referred", "Referral", "REFERRED", "Transferred"],
    "lwbs": ["LWBS", "Left without being seen", "left w/o being seen", "Absconded"],
    "died": ["Died", "Deceased", "DIED", "Dead"],
    "in_hospital": ["In hospital", "Still admitted", "IN HOSPITAL"],
}
DIAG_VARIANTS = {
    "Infectious and parasitic": ["Infection", "Infectious disease", "Infectious and parasitic", "Gastroenteritis/infection"],
    "Respiratory": ["Respiratory", "Resp infection", "Pneumonia/resp", "Chest"],
    "Circulatory": ["Circulatory", "Cardiac", "Hypertension/CVS", "Cardiovascular"],
    "Injury and trauma": ["Injury", "Trauma", "Injury/Trauma", "Fracture/injury", "RTA"],
    "Digestive": ["Digestive", "GIT", "Abdominal", "Gastro"],
    "Maternal and obstetric": ["Maternal", "Obstetric", "Delivery", "Maternal and obstetric"],
    "Perinatal and neonatal": ["Neonatal", "Perinatal", "Newborn", "Perinatal and neonatal"],
    "Neoplasms": ["Cancer", "Neoplasm", "Oncology", "Neoplasms"],
    "Other": ["Other", "Other medical", "Misc", "General"],
}


def ln_mean(median: float, sigma: float) -> float:
    """Mean of a lognormal distribution given its median and sigma."""
    return median * math.exp(sigma ** 2 / 2)


def _pick(rng, pool: list, n: int) -> np.ndarray:
    """Take n distinct row positions out of pool (mutates pool), so defect sets never overlap."""
    n = min(n, len(pool))
    chosen = rng.choice(len(pool), size=n, replace=False)
    out = np.array([pool[i] for i in chosen])
    for i in sorted(chosen, reverse=True):
        pool.pop(i)
    return out


def _vary(rng, values: pd.Series, variants: dict) -> pd.Series:
    """Replace each canonical value with a random messy spelling."""
    out = values.astype(object).copy()
    for canon, options in variants.items():
        idx = np.where(values.values == canon)[0]
        if len(idx):
            out.iloc[idx] = rng.choice(options, size=len(idx))
    return out


# ------------------------------------------------------------------ A&E

def _generate_ae(cfg: dict, rng: np.random.Generator, sim_days: pd.DatetimeIndex) -> pd.DataFrame:
    a = cfg["ae"]
    period_start = pd.Timestamp(cfg["period"]["start"])
    years = np.asarray((sim_days - period_start).days) / 365.25
    lam = (
        a["base_daily_arrivals"]
        * (1 + a["annual_growth"]) ** years
        * np.array(a["dow_factor"])[sim_days.dayofweek]
        * np.array(a["month_factor"])[sim_days.month - 1]
    )
    counts = rng.poisson(lam)
    n = int(counts.sum())

    day_idx = np.repeat(np.arange(len(sim_days)), counts)
    hour_p = np.array(a["hour_share"]) / np.sum(a["hour_share"])
    hours = rng.choice(24, size=n, p=hour_p)
    minutes = rng.integers(0, 60, size=n)
    base = sim_days.values.astype("datetime64[m]")[day_idx]
    arrival = base + (hours * 60 + minutes).astype("timedelta64[m]")
    order = np.argsort(arrival)
    arrival, hours = arrival[order], hours[order]

    cat_idx = rng.choice(4, size=n, p=a["triage_share"])
    matrix = np.array([a["outcome_by_triage"][c] for c in CATS])[cat_idx]
    out_idx = np.minimum((rng.random(n)[:, None] > np.cumsum(matrix, axis=1)).sum(axis=1), 4)
    lwbs = out_idx == 3

    # Length of stay (minutes): lognormal, scaled to hit the published median.
    los = rng.lognormal(0, a["los_sigma"], n) * np.array(a["los_outcome_mult"])[out_idx]
    los = los * a["target_median_los_min"] / np.median(los[~lwbs])
    los = np.clip(los, 60, a["los_cap_min"])

    # Wait from triage to clinician: a fraction of the stay, higher at busy hours.
    load = hour_p[hours] * 24
    mult = 1 + a["wait_load_sensitivity"] * (load - 1)
    m = np.array(a["wait_fraction_mean"])[cat_idx]
    c = a["wait_fraction_concentration"]
    wait = rng.beta(m * c, (1 - m) * c) * los * mult
    wait = wait * a["target_median_wait_min"] / np.median(wait[~lwbs])

    delay = np.clip(rng.lognormal(math.log(a["triage_delay_median_min"]), a["triage_delay_sigma"], n), 1, 120)
    wait = np.maximum(np.minimum(wait, los - delay - 10), 1)
    los = np.maximum(los, delay + wait + 10)

    lwbs_wait = np.clip(rng.lognormal(math.log(a["lwbs_wait_median_min"]), a["lwbs_wait_sigma"], n), 15, 720)
    wait = np.where(lwbs, lwbs_wait, wait)

    triage_ts = arrival + np.round(delay).astype("timedelta64[m]")
    seen_ts = triage_ts + np.round(wait).astype("timedelta64[m]")
    departure = np.where(lwbs, seen_ts, arrival + np.round(los).astype("timedelta64[m]"))
    seen_ts = np.where(lwbs, np.datetime64("NaT", "m"), seen_ts)

    groups = list(a["diagnosis_share"].keys())
    diag = rng.choice(groups, size=n, p=list(a["diagnosis_share"].values()))
    pids = rng.integers(0, cfg["patient_pool_size"], size=n)

    df = pd.DataFrame({
        "encounter_id": [f"AE-{i + 1:06d}" for i in range(n)],
        "patient_ref": [f"P{p:07d}" for p in pids],
        "department": "AE",
        "start_ts": arrival,
        "triage_ts": triage_ts,
        "seen_ts": seen_ts,
        "end_ts": departure,
        "triage": np.array(CATS)[cat_idx],
        "diagnosis": diag,
        "outcome": np.array(OUTCOMES)[out_idx],
    })
    return df


# ------------------------------------------------------------------ inpatients

def _ip_los_minutes(rng, dept_cfg: dict, n: int) -> np.ndarray:
    median = dept_cfg["los_median_days"] * 1440
    return np.clip(rng.lognormal(math.log(median), dept_cfg["los_sigma"], n), 120, 90 * 1440)


def _generate_ip(cfg: dict, rng: np.random.Generator, ae: pd.DataFrame, sim_days: pd.DatetimeIndex) -> pd.DataFrame:
    depts = {k: v for k, v in cfg["departments"].items() if v["inpatient"]}
    a = cfg["ae"]
    ip_cfg = cfg["inpatient"]
    rows = []

    # 1. Inpatient episodes that begin in A&E.
    adm = ae[ae["outcome"] == "admitted"].copy()
    ward = np.empty(len(adm), dtype=object)
    for diag, mix in a["ward_by_diagnosis"].items():
        idx = np.where(adm["diagnosis"].values == diag)[0]
        if len(idx):
            ward[idx] = rng.choice(list(mix.keys()), size=len(idx), p=list(mix.values()))
    adm["department"] = ward
    ae_origin = pd.DataFrame({
        "patient_ref": adm["patient_ref"].values,
        "department": adm["department"].values,
        "start_ts": adm["end_ts"].values,
        "diagnosis": adm["diagnosis"].values,
        "origin": "ae",
        "source_encounter_id": adm["encounter_id"].values,
    })
    rows.append(ae_origin)

    # 2. Direct admissions (elective, maternity, referrals), sized so each ward
    #    reaches its target occupancy: admissions/day = census / mean stay.
    n_days = len(sim_days)
    dow = np.array(ip_cfg["direct_dow_factor"])[sim_days.dayofweek]
    dow = dow / dow.mean()
    for code, d in depts.items():
        mean_los_days = ln_mean(d["los_median_days"], d["los_sigma"])
        required = d["target_occupancy"] * d["beds"] / mean_los_days
        from_ae = (ae_origin["department"] == code).sum() / n_days
        lam = max(required - from_ae, 0.0) * dow
        counts = rng.poisson(lam)
        k = int(counts.sum())
        day_idx = np.repeat(np.arange(n_days), counts)
        start = sim_days.values.astype("datetime64[m]")[day_idx] + rng.integers(0, 1440, size=k).astype("timedelta64[m]")
        mix = ip_cfg["diagnosis_by_dept"][code]
        diag = rng.choice(list(mix.keys()), size=k, p=list(mix.values()))
        rows.append(pd.DataFrame({
            "patient_ref": [f"P{p:07d}" for p in rng.integers(0, cfg["patient_pool_size"], size=k)],
            "department": code,
            "start_ts": start,
            "diagnosis": diag,
            "origin": "direct",
            "source_encounter_id": None,
        }))

    ip = pd.concat(rows, ignore_index=True)
    ip = ip.sort_values("start_ts").reset_index(drop=True)

    # 3. Length of stay and outcome by ward.
    n = len(ip)
    los = np.zeros(n)
    died = np.zeros(n, dtype=bool)
    for code, d in depts.items():
        idx = np.where(ip["department"].values == code)[0]
        los[idx] = _ip_los_minutes(rng, d, len(idx))
        died[idx] = rng.random(len(idx)) < d["mortality"]
    los = np.where(died, los * 0.7, los)
    referred = (~died) & (rng.random(n) < ip_cfg["referral_share"])
    ip["end_ts"] = ip["start_ts"] + pd.to_timedelta(np.round(los), unit="m")
    ip["outcome"] = np.where(died, "died", np.where(referred, "referred", "discharged"))

    # Patients still in hospital when the extract is taken have no discharge yet.
    extract_end = pd.Timestamp(cfg["extract_end"])
    still_in = ip["end_ts"] > extract_end
    ip.loc[still_in, "end_ts"] = pd.NaT
    ip.loc[still_in, "outcome"] = "in_hospital"

    ip = _apply_readmissions(ip, rng, ip_cfg["readmission_repeat_share"])
    ip["encounter_id"] = [f"IP-{i + 1:06d}" for i in range(len(ip))]
    return ip


def _apply_readmissions(ip: pd.DataFrame, rng: np.random.Generator, share: float) -> pd.DataFrame:
    """Make a share of direct admissions a repeat of someone discharged alive in the previous 30 days."""
    start = ip["start_ts"].values.astype("datetime64[m]")
    end = ip["end_ts"].values.astype("datetime64[m]")
    eligible = np.where(~np.isnat(end) & (ip["outcome"].values != "died"))[0]
    eligible = eligible[np.argsort(end[eligible])]
    el_end = end[eligible]
    pid = ip["patient_ref"].values.copy()
    window = np.timedelta64(30 * 24 * 60, "m")
    wants = np.where((ip["origin"].values == "direct") & (rng.random(len(ip)) < share))[0]
    for i in wants:
        lo = np.searchsorted(el_end, start[i] - window)
        hi = np.searchsorted(el_end, start[i])
        if hi > lo:
            pid[i] = pid[eligible[rng.integers(lo, hi)]]
    ip["patient_ref"] = pid
    return ip


# ------------------------------------------------------------------ staffing

def _generate_roster(cfg: dict, rng: np.random.Generator, ae: pd.DataFrame, ip: pd.DataFrame) -> pd.DataFrame:
    st = cfg["staffing"]
    period = pd.date_range(cfg["period"]["start"], cfg["period"]["end"], freq="D")
    rows = []

    # Daily census per ward (end of day), from the clean inpatient episodes.
    census = {}
    for code, d in cfg["departments"].items():
        if not d["inpatient"]:
            continue
        sub = ip[ip["department"] == code]
        s = sub["start_ts"].dt.normalize().value_counts()
        e = sub["end_ts"].dropna().dt.normalize().value_counts()
        idx = pd.date_range(min(period.min(), sub["start_ts"].min().normalize()), period.max(), freq="D")
        delta = s.reindex(idx, fill_value=0) - e.reindex(idx, fill_value=0)
        census[code] = delta.cumsum().reindex(period)

    # A&E arrivals per shift, for the A&E overtime load.
    hour = ae["start_ts"].dt.hour
    shift_of = np.where((hour >= 7) & (hour < 15), "morning", np.where((hour >= 15) & (hour < 23), "afternoon", "night"))
    ae_day = ae["start_ts"].dt.normalize().where(hour >= 7, ae["start_ts"].dt.normalize() - pd.Timedelta(days=1))
    ae_counts = pd.crosstab(ae_day, shift_of)
    ae_mean = ae_counts.mean().mean()

    for code, d in cfg["departments"].items():
        for shift in SHIFTS:
            if d["inpatient"]:
                cen = census[code].values.astype(float)
                ratio = st["icu_patients_per_nurse"] if code == "ICU" else st["patients_per_nurse"][shift]
                sd = 0.3 if code == "ICU" else st["patients_per_nurse_sd"]
                nurses = np.maximum(1, np.round(cen / np.maximum(1, rng.normal(ratio, sd, len(period)))))
                doctors = np.maximum(1, np.ceil(cen / st["ward_doctor_patients_each"]) + rng.integers(-1, 2, len(period)))
                over_ratio = cen / d["beds"]
            else:
                nurses = np.maximum(1, st["ae_nurses"][shift] + rng.integers(-1, 2, len(period)))
                doctors = np.maximum(1, st["ae_doctors"][shift] + rng.integers(-1, 2, len(period)))
                counts = ae_counts[shift].reindex(period).fillna(ae_mean).values if shift in ae_counts else np.full(len(period), ae_mean)
                over_ratio = counts / ae_mean
            overtime = np.maximum(0, rng.normal(
                st["overtime_base_hours"] + st["overtime_per_occupancy_over_100pct"] * np.maximum(0, over_ratio - 1), 2.0))
            rows.append(pd.DataFrame({
                "roster_date": period, "shift": shift, "department": code,
                "nurses_on_duty": nurses.astype(int), "doctors_on_duty": doctors.astype(int),
                "overtime_hours": np.round(overtime, 1),
            }))
    return pd.concat(rows, ignore_index=True)


# ------------------------------------------------------------------ defects and writing

def _fmt(ts: pd.Series, use_uk: np.ndarray) -> pd.Series:
    iso = ts.dt.strftime(ISO)
    uk = ts.dt.strftime(UK)
    return pd.Series(np.where(use_uk, uk, iso), index=ts.index).fillna("")


def _build_raw_ae(cfg, rng, ae: pd.DataFrame, truth: dict) -> pd.DataFrame:
    d = cfg["defects"]
    df = ae.copy().reset_index(drop=True)
    n = len(df)

    # Defects are applied to disjoint sets of rows so each can be counted exactly.
    pool = list(range(n))
    seen_pool = [i for i in pool if df.at[i, "outcome"] != "lwbs"]
    lwbs_rows = set(np.where(df["outcome"] == "lwbs")[0])
    k = lambda rate: int(round(n * rate))
    pool_nolwbs = list(seen_pool)

    missing_seen = _pick(rng, pool_nolwbs, k(d["missing_seen_time"]))
    missing_outcome = _pick(rng, pool_nolwbs, k(d["missing_outcome"]))
    implausible = _pick(rng, pool_nolwbs, k(d["implausible_wait"]))
    dep_before = _pick(rng, pool_nolwbs, k(d["departure_before_arrival"]))
    use_uk = rng.random(n) < d["mixed_timestamp_format"]

    df.loc[missing_seen, "seen_ts"] = pd.NaT
    df.loc[implausible, "seen_ts"] = df.loc[implausible, "seen_ts"] + pd.to_timedelta(rng.integers(3 * 1440, 9 * 1440, len(implausible)), unit="m")
    df.loc[dep_before, "end_ts"] = df.loc[dep_before, "start_ts"] - pd.to_timedelta(rng.integers(60, 360, len(dep_before)), unit="m")

    out = pd.DataFrame({
        "reg_no": df["encounter_id"],
        "patient_ref": df["patient_ref"],
        "national_id": [f"SYN-{x:09d}" for x in (pd.util.hash_pandas_object(df["patient_ref"], index=False).values % 10**9)],
        "dept_text": _vary(rng, df["department"], DEPT_VARIANTS),
        "arrival_time": _fmt(df["start_ts"], use_uk),
        "triage_time": _fmt(df["triage_ts"], use_uk),
        "seen_time": _fmt(df["seen_ts"], use_uk),
        "departure_time": _fmt(df["end_ts"], use_uk),
        "triage_cat": _vary(rng, df["triage"], TRIAGE_VARIANTS),
        "diagnosis_text": _vary(rng, df["diagnosis"], DIAG_VARIANTS),
        "outcome_text": _vary(rng, df["outcome"], OUTCOME_VARIANTS),
    })
    out.loc[missing_outcome, "outcome_text"] = ""

    truth["triage_register"] = {
        "rows_clean": int(n),
        "missing_seen_time": int(len(missing_seen)),
        "missing_outcome": int(len(missing_outcome)),
        "implausible_wait": int(len(implausible)),
        "departure_before_arrival": int(len(dep_before)),
        "mixed_timestamp_format": int(use_uk.sum()),
    }
    dups = out.sample(n=k(d["duplicate_rows"]), random_state=int(rng.integers(0, 2**31 - 1)))
    truth["triage_register"]["duplicate_rows"] = int(len(dups))
    out = pd.concat([out, dups], ignore_index=True).sample(frac=1, random_state=1).reset_index(drop=True)
    return out


def _build_raw_ip(cfg, rng, ip: pd.DataFrame, truth: dict) -> pd.DataFrame:
    d = cfg["defects"]
    df = ip.copy().reset_index(drop=True)
    n = len(df)
    closed = [i for i in range(n) if df.at[i, "outcome"] != "in_hospital"]
    k = lambda rate: int(round(n * rate))

    missing_discharge = _pick(rng, closed, k(d["missing_discharge_time"]))
    missing_outcome = _pick(rng, closed, k(d["missing_outcome"]))
    dis_before = _pick(rng, closed, k(d["departure_before_arrival"]))
    use_uk = rng.random(n) < d["mixed_timestamp_format"]

    df.loc[missing_discharge, "end_ts"] = pd.NaT
    df.loc[dis_before, "end_ts"] = df.loc[dis_before, "start_ts"] - pd.to_timedelta(rng.integers(1440, 5 * 1440, len(dis_before)), unit="m")

    out = pd.DataFrame({
        "adm_no": df["encounter_id"],
        "patient_ref": df["patient_ref"],
        "national_id": [f"SYN-{x:09d}" for x in (pd.util.hash_pandas_object(df["patient_ref"], index=False).values % 10**9)],
        "ward_text": _vary(rng, df["department"], DEPT_VARIANTS),
        "admit_time": _fmt(df["start_ts"], use_uk),
        "discharge_time": _fmt(df["end_ts"], use_uk),
        "diagnosis_text": _vary(rng, df["diagnosis"], DIAG_VARIANTS),
        "outcome_text": _vary(rng, df["outcome"], OUTCOME_VARIANTS),
        "source_reg_no": df["source_encounter_id"].fillna(""),
    })
    out.loc[missing_outcome, "outcome_text"] = ""

    truth["ipms_admissions"] = {
        "rows_clean": int(n),
        "missing_discharge_time": int(len(missing_discharge)),
        "missing_outcome": int(len(missing_outcome)),
        "departure_before_arrival": int(len(dis_before)),
        "mixed_timestamp_format": int(use_uk.sum()),
        "open_episodes": int((df["outcome"] == "in_hospital").sum()),
    }
    dups = out.sample(n=k(d["duplicate_rows"]), random_state=int(rng.integers(0, 2**31 - 1)))
    truth["ipms_admissions"]["duplicate_rows"] = int(len(dups))
    out = pd.concat([out, dups], ignore_index=True).sample(frac=1, random_state=2).reset_index(drop=True)
    return out


def _build_raw_roster(cfg, rng, roster: pd.DataFrame, truth: dict) -> pd.DataFrame:
    d = cfg["defects"]
    n = len(roster)
    out = pd.DataFrame({
        "roster_date": roster["roster_date"].dt.strftime("%Y-%m-%d"),
        "shift": roster["shift"],
        "ward_text": _vary(rng, roster["department"], DEPT_VARIANTS),
        "nurses_on_duty": roster["nurses_on_duty"].astype(object),
        "doctors_on_duty": roster["doctors_on_duty"].astype(object),
        "overtime_hours": roster["overtime_hours"].astype(object),
    })
    pool = list(range(n))
    bad = _pick(rng, pool, int(round(n * d["roster_bad_value"])))
    neg = _pick(rng, pool, int(round(n * d["roster_negative_overtime"])))
    cols = np.array(["nurses_on_duty", "doctors_on_duty", "overtime_hours"])
    for i in bad:
        c = rng.choice(cols)
        out.at[i, c] = rng.choice(["N/A", "", "n/a", "-"])
    for i in neg:
        out.at[i, "overtime_hours"] = -abs(float(roster.at[i, "overtime_hours"])) - 1
    truth["staff_roster"] = {
        "rows_clean": int(n),
        "bad_value": int(len(bad)),
        "negative_overtime": int(len(neg)),
    }
    return out


def generate(config_path: str | Path, out_dir: str | Path) -> dict:
    """Write the raw files and return the truth counts."""
    cfg = yaml.safe_load(CONFIG_YAML)
    rng = np.random.default_rng(cfg["seed"])
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    start = pd.Timestamp(cfg["period"]["start"])
    sim_start = start - pd.Timedelta(days=cfg["warmup_days"])
    sim_days = pd.date_range(sim_start, cfg["period"]["end"], freq="D")

    ae_all = _generate_ae(cfg, rng, sim_days)
    ip_all = _generate_ip(cfg, rng, ae_all, sim_days)

    # Keep what a real extract for the period would contain.
    ae = ae_all[ae_all["start_ts"] >= start].reset_index(drop=True)
    ip = ip_all[ip_all["end_ts"].isna() | (ip_all["end_ts"] >= start)].reset_index(drop=True)
    # Inpatient episodes that began in a warm-up A&E visit lose their source link.
    ip.loc[~ip["source_encounter_id"].isin(ae["encounter_id"]), "source_encounter_id"] = None

    roster = _generate_roster(cfg, rng, ae, ip)

    truth: dict = {"seed": cfg["seed"]}
    raw_ae = _build_raw_ae(cfg, rng, ae, truth)
    raw_ip = _build_raw_ip(cfg, rng, ip, truth)
    raw_roster = _build_raw_roster(cfg, rng, roster, truth)
    beds = pd.DataFrame([
        {"dept_code": c, "dept_name": d["name"], "beds": d["beds"], "is_inpatient": d["inpatient"]}
        for c, d in cfg["departments"].items()
    ])

    raw_ae.to_csv(out_dir / "triage_register.csv", index=False)
    raw_ip.to_csv(out_dir / "ipms_admissions.csv", index=False)
    raw_roster.to_csv(out_dir / "staff_roster.csv", index=False)
    beds.to_csv(out_dir / "ward_beds.csv", index=False)
    (out_dir / "_injected_defects.json").write_text(json.dumps(truth, indent=2))
    return truth




# ============================================================ 2. CLEAN AND SHAPE



DEPT_MAP = {
    "AE": ["a&e", "ae", "accident & emergency", "a & e", "accident and emergency"],
    "MED": ["medical", "med", "med ward", "medical ward"],
    "SURG": ["surgical", "surg", "surgical ward", "surgery"],
    "PAED": ["paediatric", "paed", "paeds", "paediatrics", "peds ward", "paediatric ward"],
    "MAT": ["maternity", "mat", "maternity ward"],
    "ICU": ["icu", "intensive care", "intensive care unit"],
}
DEPT_LOOKUP = {v: k for k, vs in DEPT_MAP.items() for v in vs}

TRIAGE_LOOKUP = {"red": "red", "r": "red", "orange": "orange", "o": "orange",
                 "yellow": "yellow", "y": "yellow", "green": "green", "g": "green"}

OUTCOME_LOOKUP = {
    "discharged": "discharged", "discharged home": "discharged", "disch": "discharged",
    "admitted": "admitted", "admit": "admitted", "admission": "admitted",
    "referred": "referred", "referral": "referred", "transferred": "referred",
    "lwbs": "left_without_being_seen", "left without being seen": "left_without_being_seen",
    "left w/o being seen": "left_without_being_seen", "absconded": "left_without_being_seen",
    "died": "died", "deceased": "died", "dead": "died",
    "in hospital": "in_hospital", "still admitted": "in_hospital",
}

DIAG_LOOKUP = {}
for group, words in {
    "Infectious and parasitic": ["infection", "infectious disease", "infectious and parasitic", "gastroenteritis/infection"],
    "Respiratory": ["respiratory", "resp infection", "pneumonia/resp", "chest"],
    "Circulatory": ["circulatory", "cardiac", "hypertension/cvs", "cardiovascular"],
    "Injury and trauma": ["injury", "trauma", "injury/trauma", "fracture/injury", "rta"],
    "Digestive": ["digestive", "git", "abdominal", "gastro"],
    "Maternal and obstetric": ["maternal", "obstetric", "delivery", "maternal and obstetric"],
    "Perinatal and neonatal": ["neonatal", "perinatal", "newborn", "perinatal and neonatal"],
    "Neoplasms": ["cancer", "neoplasm", "oncology", "neoplasms"],
    "Other": ["other", "other medical", "misc", "general"],
}.items():
    for w in words:
        DIAG_LOOKUP[w] = group

SHIFT_BOUNDS = [(7, 15, "morning"), (15, 23, "afternoon")]
MAX_PLAUSIBLE_WAIT_MIN = 48 * 60
MAX_AE_STAY_HOURS = 72


class Issues:
    def __init__(self):
        self.rows: list[dict] = []

    def add(self, table, issue, n, action):
        self.rows.append({"table_name": table, "issue_type": issue, "rows_affected": int(n), "action_taken": action})

    def frame(self):
        return pd.DataFrame(self.rows)


def parse_ts(s: pd.Series) -> tuple[pd.Series, int]:
    """Parse the two formats found in the registers. Returns the series and the count in day-first format."""
    s = s.str.strip()
    iso = pd.to_datetime(s, format="%Y-%m-%d %H:%M", errors="coerce")
    uk = pd.to_datetime(s, format="%d/%m/%Y %H:%M", errors="coerce")
    n_uk = int((iso.isna() & uk.notna()).sum())
    return iso.fillna(uk), n_uk


def hash_ref(ref: pd.Series, salt: str) -> pd.Series:
    if not salt:
        raise ValueError("MRH_BI_SALT is not set. Refusing to hash without a secret salt.")
    return ref.map(lambda r: hashlib.sha256((salt + r.strip()).encode()).hexdigest())


def norm_text(s: pd.Series) -> pd.Series:
    return s.str.strip().str.lower().str.replace(r"\s+", " ", regex=True)


def map_values(s: pd.Series, lookup: dict, default: str) -> tuple[pd.Series, int]:
    mapped = norm_text(s).map(lookup)
    unmapped = int(mapped.isna().sum())
    return mapped.fillna(default), unmapped


def shift_of(hour: pd.Series) -> pd.Series:
    out = pd.Series("night", index=hour.index)
    for lo, hi, name in SHIFT_BOUNDS:
        out[(hour >= lo) & (hour < hi)] = name
    return out


def clean_triage(raw: pd.DataFrame, salt: str, issues: Issues) -> pd.DataFrame:
    t = "triage_register"
    df = raw.copy()
    n0 = len(df)

    dups = int(df.duplicated().sum())
    df = df.drop_duplicates()
    issues.add(t, "exact duplicate rows", dups, "removed")
    dup_ids = int(df["reg_no"].duplicated().sum())
    if dup_ids:
        df = df.drop_duplicates("reg_no")
        issues.add(t, "duplicate reg_no with differing content", dup_ids, "kept first")

    n_uk = 0
    for col in ["arrival_time", "triage_time", "seen_time", "departure_time"]:
        df[col], k = parse_ts(df[col])
        n_uk += k
    issues.add(t, "timestamps in day-first format", n_uk, "parsed to ISO")

    df["department"], bad = map_values(df["dept_text"], DEPT_LOOKUP, "UNMAPPED")
    issues.add(t, "department spelling variants", int((norm_text(df["dept_text"]) != "a&e").sum()), "mapped to AE")
    df["triage"], bad_t = map_values(df["triage_cat"], TRIAGE_LOOKUP, "UNMAPPED")
    issues.add(t, "triage colour spelling variants", int((~df["triage_cat"].isin(["Red", "Orange", "Yellow", "Green"])).sum()), "mapped to red/orange/yellow/green")
    if bad_t:
        issues.add(t, "triage colour not recognised", bad_t, "row removed")
        df = df[df["triage"] != "UNMAPPED"]
    df["diagnosis"], bad_d = map_values(df["diagnosis_text"], DIAG_LOOKUP, "Unclassified")
    if bad_d:
        issues.add(t, "diagnosis not recognised", bad_d, "set to Unclassified")

    blank = df["outcome_text"].str.strip() == ""
    df["disposition"], _ = map_values(df["outcome_text"], OUTCOME_LOOKUP, "unknown")
    df.loc[blank, "disposition"] = "unknown"
    issues.add(t, "missing outcome", blank.sum(), "set to unknown")

    # Timestamp logic
    bad_dep = df["departure_time"].notna() & (df["departure_time"] < df["arrival_time"])
    issues.add(t, "departure before arrival", bad_dep.sum(), "departure time set to NULL; row kept")
    df.loc[bad_dep, "departure_time"] = pd.NaT

    lwbs = df["disposition"] == "left_without_being_seen"
    miss_seen = df["seen_time"].isna() & ~lwbs
    issues.add(t, "missing clinician-seen time (patient was seen)", miss_seen.sum(), "wait left NULL; excluded from wait KPIs")

    wait = (df["seen_time"] - df["triage_time"]).dt.total_seconds() / 60
    implausible = (wait > MAX_PLAUSIBLE_WAIT_MIN) | (wait < 0)
    issues.add(t, "implausible wait (<0 or >48 h)", implausible.sum(), "wait set to NULL; excluded from wait KPIs")
    wait = wait.where(~implausible)
    df["wait_minutes"] = wait.round(1)
    df.loc[lwbs, "wait_minutes"] = np.nan  # waited, but was never seen: not a wait to clinician

    los = (df["departure_time"] - df["arrival_time"]).dt.total_seconds() / 3600
    long_stay = los > MAX_AE_STAY_HOURS
    issues.add(t, f"A&E stay over {MAX_AE_STAY_HOURS} h", long_stay.sum(), "length of stay set to NULL")
    df["length_of_stay_hours"] = los.where(~long_stay).round(2)

    df["patient_hash"] = hash_ref(df["patient_ref"], salt)
    issues.add(t, "direct identifiers (patient_ref, national_id)", n0, "replaced by salted hash; originals not loaded")

    out = df.rename(columns={"reg_no": "encounter_id", "arrival_time": "start_ts", "triage_time": "triage_ts",
                             "seen_time": "seen_ts", "departure_time": "end_ts"})
    out["encounter_type"] = "AE"
    out["source_encounter_id"] = None
    out["readmitted_30d"] = None
    return out[["encounter_id", "encounter_type", "patient_hash", "department", "start_ts", "triage_ts", "seen_ts",
                "end_ts", "triage", "diagnosis", "disposition", "wait_minutes", "length_of_stay_hours",
                "readmitted_30d", "source_encounter_id"]]


def clean_ipms(raw: pd.DataFrame, salt: str, issues: Issues) -> pd.DataFrame:
    t = "ipms_admissions"
    df = raw.copy()
    n0 = len(df)
    dups = int(df.duplicated().sum())
    df = df.drop_duplicates()
    issues.add(t, "exact duplicate rows", dups, "removed")

    n_uk = 0
    for col in ["admit_time", "discharge_time"]:
        df[col], k = parse_ts(df[col])
        n_uk += k
    issues.add(t, "timestamps in day-first format", n_uk, "parsed to ISO")

    df["department"], _ = map_values(df["ward_text"], DEPT_LOOKUP, "UNMAPPED")
    canon = {"Medical Ward", "Surgical Ward", "Paediatric Ward", "Maternity Ward", "ICU"}
    issues.add(t, "ward spelling variants", int((~df["ward_text"].isin(canon)).sum()), "mapped to ward codes")
    unm = int((df["department"] == "UNMAPPED").sum())
    if unm:
        issues.add(t, "ward not recognised", unm, "row removed")
        df = df[df["department"] != "UNMAPPED"]
    df["diagnosis"], bad_d = map_values(df["diagnosis_text"], DIAG_LOOKUP, "Unclassified")
    if bad_d:
        issues.add(t, "diagnosis not recognised", bad_d, "set to Unclassified")

    blank = df["outcome_text"].str.strip() == ""
    df["disposition"], _ = map_values(df["outcome_text"], OUTCOME_LOOKUP, "unknown")
    df.loc[blank, "disposition"] = "unknown"
    issues.add(t, "missing outcome", blank.sum(), "set to unknown")

    bad_dep = df["discharge_time"].notna() & (df["discharge_time"] < df["admit_time"])
    issues.add(t, "discharge before admission", bad_dep.sum(), "discharge time set to NULL; row kept; excluded from census")
    df.loc[bad_dep, "discharge_time"] = pd.NaT

    # A closed episode with no discharge time cannot be counted as occupying a bed forever.
    open_unexplained = df["discharge_time"].isna() & (df["disposition"] != "in_hospital")
    issues.add(t, "closed episode with no discharge time", open_unexplained.sum(),
               "kept; excluded from bed census and length of stay")
    df["census_eligible"] = ~open_unexplained

    los = (df["discharge_time"] - df["admit_time"]).dt.total_seconds() / 3600
    df["length_of_stay_hours"] = los.round(2)
    df["patient_hash"] = hash_ref(df["patient_ref"], salt)
    issues.add(t, "direct identifiers (patient_ref, national_id)", n0, "replaced by salted hash; originals not loaded")

    # 30-day readmission: same patient, previous stay ended alive within 30 days before this admission.
    df = df.sort_values("admit_time").reset_index(drop=True)
    prev = df.loc[df["discharge_time"].notna() & ~df["disposition"].isin(["died", "unknown"]),
                  ["patient_hash", "discharge_time"]].sort_values("discharge_time")
    cand = df[["patient_hash", "admit_time"]].reset_index().sort_values("admit_time")
    m = pd.merge_asof(cand, prev.rename(columns={"discharge_time": "prev_dis"}), left_on="admit_time",
                      right_on="prev_dis", by="patient_hash", tolerance=pd.Timedelta(days=30),
                      direction="backward", allow_exact_matches=False)
    readm = m.set_index("index")["prev_dis"].notna()
    df["readmitted_30d"] = readm.reindex(df.index).fillna(False)

    out = df.rename(columns={"adm_no": "encounter_id", "admit_time": "start_ts", "discharge_time": "end_ts",
                             "source_reg_no": "source_encounter_id"})
    out["encounter_type"] = "IP"
    out["triage_ts"] = pd.NaT
    out["seen_ts"] = pd.NaT
    out["triage"] = None
    out["wait_minutes"] = np.nan
    out["source_encounter_id"] = out["source_encounter_id"].replace("", None)
    return out[["encounter_id", "encounter_type", "patient_hash", "department", "start_ts", "triage_ts", "seen_ts",
                "end_ts", "triage", "diagnosis", "disposition", "wait_minutes", "length_of_stay_hours",
                "readmitted_30d", "source_encounter_id", "census_eligible"]]


def clean_roster(raw: pd.DataFrame, issues: Issues) -> pd.DataFrame:
    t = "staff_roster"
    df = raw.copy()
    df["roster_date"] = pd.to_datetime(df["roster_date"], errors="coerce")
    df["department"], _ = map_values(df["ward_text"], DEPT_LOOKUP, "UNMAPPED")
    df["shift"] = norm_text(df["shift"])
    issues.add(t, "ward spelling variants", int((df["ward_text"].str.strip().str.lower() != df["department"].str.lower()).sum()), "mapped to codes")

    bad_total = 0
    for col in ["nurses_on_duty", "doctors_on_duty", "overtime_hours"]:
        num = pd.to_numeric(df[col], errors="coerce")
        bad = num.isna()
        bad_total += int(bad.sum())
        df[col] = num
    issues.add(t, "non-numeric value in numeric field (N/A, blank, -)", bad_total, "imputed with department-shift median")
    neg = df["overtime_hours"] < 0
    issues.add(t, "negative overtime hours", neg.sum(), "set to missing then imputed with department-shift median")
    df.loc[neg, "overtime_hours"] = np.nan
    for col in ["nurses_on_duty", "doctors_on_duty", "overtime_hours"]:
        med = df.groupby(["department", "shift"])[col].transform("median")
        df[col] = df[col].fillna(med)
    df["nurses_on_duty"] = df["nurses_on_duty"].round().astype(int)
    df["doctors_on_duty"] = df["doctors_on_duty"].round().astype(int)
    df["overtime_hours"] = df["overtime_hours"].round(1)
    return df[["roster_date", "shift", "department", "nurses_on_duty", "doctors_on_duty", "overtime_hours"]]


def build_daily_activity(enc: pd.DataFrame, beds: pd.DataFrame, days: pd.DatetimeIndex) -> pd.DataFrame:
    rows = []
    bed_cap = beds.set_index("dept_code")["beds"].astype(int).to_dict()
    for code, cap in bed_cap.items():
        sub = enc[enc["department"] == code]
        arrivals = sub["start_ts"].dt.normalize().value_counts().reindex(days, fill_value=0)
        departures = sub["end_ts"].dropna().dt.normalize().value_counts().reindex(days, fill_value=0)
        if code == "AE":
            occ = pd.Series(np.nan, index=days); avail = pd.Series(np.nan, index=days)
        else:
            elig = sub[sub["census_eligible"]]
            s = elig["start_ts"].dt.normalize()
            e = elig["end_ts"].dt.normalize()
            idx = pd.date_range(min(days.min(), s.min()), days.max(), freq="D")
            net = s.value_counts().reindex(idx, fill_value=0) - e.dropna().value_counts().reindex(idx, fill_value=0)
            occ = net.cumsum().reindex(days)
            avail = pd.Series(cap, index=days)
        rows.append(pd.DataFrame({"date": days, "department": code, "arrivals": arrivals.values,
                                  "departures": departures.values, "occupied_beds": occ.values, "available_beds": avail.values}))
    return pd.concat(rows, ignore_index=True)


def build_ae_shift_load(ae: pd.DataFrame) -> pd.DataFrame:
    d = ae["start_ts"].dt.normalize()
    s = shift_of(ae["start_ts"].dt.hour)
    return ae.assign(d=d, s=s).groupby(["d", "s"]).size().rename("n").reset_index()


def build_dim_date(start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    d = pd.date_range(start, end, freq="D")
    return pd.DataFrame({
        "date_key": d.strftime("%Y%m%d").astype(int), "date": d.date, "year": d.year, "quarter": d.quarter,
        "month": d.month, "month_name": d.strftime("%B"), "year_month": d.strftime("%Y-%m"),
        "week": d.isocalendar().week.astype(int).values, "day_of_week": d.dayofweek + 1,
        "day_name": d.strftime("%A"), "is_weekend": d.dayofweek >= 5,
    })


# ============================================================ 3. LOAD



def _log(conn, run_id, step, rows_in, rows_out, notes=""):
    conn.execute(text("INSERT INTO bi.etl_run_log (run_id, step, rows_in, rows_out, notes) VALUES (:r,:s,:i,:o,:n)"),
                 {"r": run_id, "s": step, "i": rows_in, "o": rows_out, "n": notes})


def load_all(engine, dim_date, beds, enc, daily, staffing, issues, run_id=None, origin="synthetic"):
    run_id = run_id or str(uuid.uuid4())
    with engine.begin() as c:
        c.execute(text("TRUNCATE bi.fact_staffing, bi.fact_daily_activity, bi.fact_encounter, "
                       "bi.dim_department, bi.dim_date RESTART IDENTITY CASCADE"))
        dim_date.to_sql("dim_date", c, schema="bi", if_exists="append", index=False, method="multi", chunksize=2000)
        _log(c, run_id, "load dim_date", len(dim_date), len(dim_date))

        dep = pd.DataFrame({"department_code": beds["dept_code"], "department_name": beds["dept_name"],
                            "bed_capacity": beds["beds"].astype(int),
                            "is_inpatient": beds["is_inpatient"].str.lower() == "true"})
        dep.to_sql("dim_department", c, schema="bi", if_exists="append", index=False)
        dkey = dict(c.execute(text("SELECT department_code, department_key FROM bi.dim_department")).all())
        tkey = dict(c.execute(text("SELECT category, triage_key FROM bi.dim_triage_category")).all())
        gkey = dict(c.execute(text("SELECT diagnosis_group, diagnosis_key FROM bi.dim_diagnosis_group")).all())
        okey = dict(c.execute(text("SELECT disposition, disposition_key FROM bi.dim_disposition")).all())
        _log(c, run_id, "load dim_department", len(beds), len(dep))

        f = pd.DataFrame({
            "encounter_id": enc["encounter_id"], "encounter_type": enc["encounter_type"],
            "patient_hash": enc["patient_hash"], "department_key": enc["department"].map(dkey),
            "start_date_key": enc["start_ts"].dt.strftime("%Y%m%d").astype(int), "start_ts": enc["start_ts"],
            "triage_ts": enc["triage_ts"], "seen_ts": enc["seen_ts"], "end_ts": enc["end_ts"],
            "triage_key": enc["triage"].map(tkey).astype("Int64"),
            "diagnosis_key": enc["diagnosis"].map(gkey), "disposition_key": enc["disposition"].map(okey),
            "wait_minutes": enc["wait_minutes"], "length_of_stay_hours": enc["length_of_stay_hours"],
            "readmitted_30d": enc["readmitted_30d"].astype("object").where(enc["readmitted_30d"].notna(), None),
            "is_carry_over": enc["is_carry_over"], "source_encounter_id": enc["source_encounter_id"],
            "data_origin": origin,
        })
        for col in ["triage_ts", "seen_ts", "end_ts"]:
            f[col] = f[col].astype(object).where(f[col].notna(), None)
        f.to_sql("fact_encounter", c, schema="bi", if_exists="append", index=False, method="multi", chunksize=2000)
        _log(c, run_id, "load fact_encounter", len(enc), len(f))

        d = daily.copy()
        d["date_key"] = d["date"].dt.strftime("%Y%m%d").astype(int)
        d["department_key"] = d["department"].map(dkey)
        d["data_origin"] = origin
        d["occupied_beds"] = d["occupied_beds"].astype("Int64")
        d["available_beds"] = d["available_beds"].astype("Int64")
        d[["date_key", "department_key", "arrivals", "departures", "occupied_beds", "available_beds", "data_origin"]] \
            .to_sql("fact_daily_activity", c, schema="bi", if_exists="append", index=False, method="multi", chunksize=2000)
        _log(c, run_id, "load fact_daily_activity", len(daily), len(d))

        s = staffing.copy()
        s["date_key"] = s["roster_date"].dt.strftime("%Y%m%d").astype(int)
        s["department_key"] = s["department"].map(dkey)
        s["data_origin"] = origin
        s[["date_key", "shift", "department_key", "nurses_on_duty", "doctors_on_duty", "overtime_hours",
           "patients_covered", "data_origin"]].to_sql("fact_staffing", c, schema="bi", if_exists="append",
                                                      index=False, method="multi", chunksize=2000)
        _log(c, run_id, "load fact_staffing", len(staffing), len(s))

        if len(issues):
            issues = issues.assign(run_id=run_id)
            issues.to_sql("dq_issue_log", c, schema="bi", if_exists="append", index=False)
    return run_id








def transform_all(raw: dict, salt: str):
    issues = Issues()
    ae = clean_triage(raw["triage"], salt, issues)
    ip = clean_ipms(raw["ipms"], salt, issues)
    roster = clean_roster(raw["roster"], issues)
    beds = raw["beds"]

    days = pd.date_range(roster["roster_date"].min(), roster["roster_date"].max(), freq="D")
    period_start = days.min()

    ae["census_eligible"] = True
    enc = pd.concat([ae, ip], ignore_index=True)
    enc["is_carry_over"] = enc["start_ts"] < period_start
    enc = enc[enc["start_ts"] <= days.max() + pd.Timedelta(days=1)]

    daily = build_daily_activity(enc, beds, days)

    # patients_covered: ward census that day; A&E arrivals in the shift
    load = build_ae_shift_load(ae)
    census = daily.set_index(["date", "department"])["occupied_beds"]
    staff = roster.copy()
    key = list(zip(staff["roster_date"], staff["department"]))
    staff["patients_covered"] = [int(census.get(k, 0)) if not pd.isna(census.get(k, float("nan"))) else 0 for k in key]
    ae_n = load.set_index(["d", "s"])["n"]
    is_ae = staff["department"] == "AE"
    staff.loc[is_ae, "patients_covered"] = [int(ae_n.get((d, s), 0)) for d, s in
                                            zip(staff.loc[is_ae, "roster_date"], staff.loc[is_ae, "shift"])]
    dim_date = build_dim_date(min(enc["start_ts"].min().normalize(), period_start), days.max())
    return dim_date, beds, enc, daily, staff, issues.frame()




# ============================================================ 4. REAL BENCHMARK DATA + KAGGLE DRILL-THROUGH
import urllib.request

REAL_AE_URLS = {
    "england": "https://raw.githubusercontent.com/HorridTom/AE-data/main/data/AE_Data_England.csv",
    "scotland": "https://raw.githubusercontent.com/HorridTom/AE-data/main/data/AE_Data_Scotland.csv",
}
KAGGLE_SLUGS = ["prasad22/healthcare-dataset", "kanakbaghel/hospital-management-dataset"]
MRH_CODE = "MRH-SIM"


def fetch_real_ae(raw_dir):
    """Download the real NHS England and Public Health Scotland A&E files (Open Government Licence v3.0)."""
    folder = Path(raw_dir) / "real"
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, url in REAL_AE_URLS.items():
        dest = folder / f"AE_Data_{name}.csv"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mrh-bi-prototype"})
            with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
                f.write(r.read())
        except Exception as e:
            if not dest.exists():
                raise RuntimeError(f"Could not download {url}: {e}")
            print(f"  (download failed for {name}, using the copy already in {folder})")
        out[name] = pd.read_csv(dest)
    return out["england"], out["scotland"]


def clean_real_ae(eng, sco, issues):
    """Clean the real files and return (providers, monthly facts). Every fix is logged."""
    t = "real_ae_england"
    e = eng.copy()
    e["month"] = pd.to_datetime(e["Month_Start"], errors="coerce")
    bad_month = e["month"].isna()
    issues.add(t, "unreadable month", bad_month.sum(), "row removed")
    e = e[~bad_month]
    dup = e.duplicated(["Prov_Code", "month"])
    issues.add(t, "duplicate provider-month", dup.sum(), "kept first")
    e = e[~dup]
    miss = e["Att_All"].isna()
    issues.add(t, "missing attendance count", miss.sum(), "row removed")
    e = e[~miss]
    zero = e["Att_All"] == 0
    issues.add(t, "zero attendances (site not reporting activity that month)", zero.sum(), "row removed")
    e = e[~zero]
    no_br = e["Att_All_Br"].isna()
    issues.add(t, "4-hour breach count missing", no_br.sum(), "left NULL; excluded from % within 4 hours")
    impossible = e["Att_All_Br"] > e["Att_All"]
    issues.add(t, "breaches greater than attendances", impossible.sum(), "breach count set to NULL")
    e.loc[impossible, "Att_All_Br"] = np.nan
    e = e.sort_values("month")
    names_changed = int((e.groupby("Prov_Code")["Prov_Name"].nunique() > 1).sum())
    issues.add(t, "providers whose name changed over time", names_changed, "latest name used")
    regions_changed = int((e.groupby("Prov_Code")["Region"].nunique() > 1).sum())
    issues.add(t, "providers whose region label changed (NHS reorganisations)", regions_changed, "latest region used")
    latest = e.groupby("Prov_Code").tail(1).set_index("Prov_Code")
    prov_e = pd.DataFrame({
        "provider_code": latest.index, "provider_name": latest["Prov_Name"].fillna("Unknown").str.strip().values,
        "region": latest["Region"].str.strip().values, "country": "England", "source": "nhs_england", "is_simulated": False})
    fe = pd.DataFrame({
        "provider_code": e["Prov_Code"], "month": e["month"],
        "attendances_all": e["Att_All"], "attendances_type1": e["Att_Typ1"],
        "breaches_4h": e["Att_All_Br"], "breaches_4h_type1": e["Att_Typ1_Br"],
        "emergency_admissions": e["E_Adm_All_ED"], "dta_waits_4h": e["E_Adm_4hBr_D"], "dta_waits_12h": e["E_Adm_12hBr_D"],
        "breaches_12h_arrival": np.nan, "data_origin": "nhs_england"})

    t = "real_ae_scotland"
    s = sco.copy()
    s["Week_End"] = pd.to_datetime(s["Week_End"], errors="coerce")
    issues.add(t, "unreadable week", s["Week_End"].isna().sum(), "row removed")
    s = s.dropna(subset=["Week_End"])
    s["month"] = s["Week_End"].dt.to_period("M").dt.to_timestamp()
    g = s.groupby(["Prov_Code", "month"]).agg(attendances_all=("Att_All", "sum"), breaches_4h=("Att_4hr_Br", "sum"),
                                              breaches_12h_arrival=("Att_12hr_Br", "sum"), weeks=("Week_End", "nunique")).reset_index()
    issues.add(t, "weekly rows combined into provider-months", len(s), f"aggregated to {len(g)} monthly rows")
    partial = g["weeks"] < 4
    issues.add(t, "partial months (fewer than 4 weeks of data, at the edges of the series)", partial.sum(), "removed")
    g = g[~partial]
    overlap = set(g["Prov_Code"]) & set(prov_e["provider_code"])
    issues.add(t, "provider codes that clash with England", len(overlap), "Scottish rows for those codes removed")
    g = g[~g["Prov_Code"].isin(overlap)]
    latest_s = s.sort_values("Week_End").groupby("Prov_Code").tail(1).set_index("Prov_Code")
    latest_s = latest_s.loc[latest_s.index.isin(g["Prov_Code"])]
    prov_s = pd.DataFrame({"provider_code": latest_s.index, "provider_name": latest_s["Prov_Name"].str.strip().values,
                           "region": latest_s["Board_Name"].str.strip().values, "country": "Scotland",
                           "source": "phs_scotland", "is_simulated": False})
    fs = pd.DataFrame({"provider_code": g["Prov_Code"], "month": g["month"], "attendances_all": g["attendances_all"],
                       "attendances_type1": np.nan, "breaches_4h": g["breaches_4h"], "breaches_4h_type1": np.nan,
                       "emergency_admissions": np.nan, "dta_waits_4h": np.nan, "dta_waits_12h": np.nan,
                       "breaches_12h_arrival": g["breaches_12h_arrival"], "data_origin": "phs_scotland"})
    return pd.concat([prov_e, prov_s], ignore_index=True), pd.concat([fe, fs], ignore_index=True)


def mrh_monthly(enc):
    """Aggregate the simulated MRH A&E encounters to the same monthly columns as the real files."""
    ae = enc[(enc["encounter_type"] == "AE") & enc["length_of_stay_hours"].notna()].copy()
    ae["month"] = ae["start_ts"].dt.to_period("M").dt.to_timestamp()
    g = ae.groupby("month").agg(
        attendances_all=("encounter_id", "size"),
        breaches_4h=("length_of_stay_hours", lambda x: int((x > 4).sum())),
        breaches_12h_arrival=("length_of_stay_hours", lambda x: int((x > 12).sum())),
        emergency_admissions=("disposition", lambda x: int((x == "admitted").sum()))).reset_index()
    g["provider_code"] = MRH_CODE
    g["data_origin"] = "simulated_mrh"
    # MRH is a referral hospital with a major A&E, so it is compared with the NHS "Type 1" (major) departments.
    g["attendances_type1"] = g["attendances_all"]
    g["breaches_4h_type1"] = g["breaches_4h"]
    for c in ["dta_waits_4h", "dta_waits_12h"]:
        g[c] = np.nan
    prov = pd.DataFrame([{"provider_code": MRH_CODE, "provider_name": "Motswere Referral Hospital (simulated)",
                          "region": "Botswana (simulated)", "country": "Botswana", "source": "simulated_mrh", "is_simulated": True}])
    return prov, g


# ---- Kaggle drill-through tables (optional). Column names follow the two datasets used in the industrial attachment.
def _find_csv(root, name):
    hits = [p for p in Path(root).rglob("*.csv") if p.name.lower() == name.lower()]
    return hits[0] if hits else None


def get_kaggle_frames():
    """Download both Kaggle datasets straight from Kaggle. Returns None if it can't."""
    try:
        import kagglehub
    except ImportError:
        print("  kagglehub not installed: skipping Kaggle tables (pip install kagglehub)")
        return None
    try:
        folders = [Path(kagglehub.dataset_download(slug)) for slug in KAGGLE_SLUGS]
    except Exception as e:
        print(f"  Kaggle download failed ({type(e).__name__}: {e}). Skipping Kaggle tables.")
        return None
    return read_kaggle_folders(folders)


def read_kaggle_folders(folders):
    names = {"healthcare": "healthcare_dataset.csv", "appointments": "appointments.csv", "doctors": "doctors.csv"}
    out = {}
    for key, fname in names.items():
        found = None
        for f in folders:
            found = found or _find_csv(f, fname)
        if not found:
            print(f"  Kaggle file {fname} not found: skipping Kaggle tables")
            return None
        out[key] = pd.read_csv(found, dtype=str, keep_default_na=False)
    return out


def _title(s):
    return s.fillna("").astype(str).str.strip().str.replace(r"\s+", " ", regex=True).str.title()


def clean_kaggle(frames, salt, issues):
    """Clean the Kaggle admissions, appointments and doctors. Names, contacts and billing are never loaded."""
    t = "kaggle_healthcare"
    h = frames["healthcare"].copy()
    h.columns = h.columns.str.strip().str.replace(" ", "_").str.lower()
    n0 = len(h)
    d = h.duplicated().sum()
    h = h.drop_duplicates()
    issues.add(t, "exact duplicate rows", d, "removed")
    h["name_clean"] = _title(h["name"]).str.replace(r"\b(Mr|Mrs|Ms|Dr|Md|Phd|Dds|Dvm|Jr|Sr)\b\.?", "", regex=True).str.strip()
    issues.add(t, "names with inconsistent capitalisation or titles", int((h["name"].str.strip() != h["name_clean"]).sum()),
               "standardised, then replaced by a hash")
    h["admit"] = pd.to_datetime(h["date_of_admission"], errors="coerce")
    h["disch"] = pd.to_datetime(h["discharge_date"], errors="coerce")
    bad_dt = h["admit"].isna() | h["disch"].isna()
    issues.add(t, "unreadable admission or discharge date", bad_dt.sum(), "row removed")
    h = h[~bad_dt]
    neg = h["disch"] < h["admit"]
    issues.add(t, "discharge before admission", neg.sum(), "row removed")
    h = h[~neg]
    h["room"] = pd.to_numeric(h["room_number"], errors="coerce")
    issues.add(t, "room number missing or not numeric", h["room"].isna().sum(), "left NULL")
    h["hospital_name"] = _title(h["hospital"]).str.replace(r"^(And|Ltd|Sons|Inc|Llc|Plc)\s+", "", regex=True).str.replace(r",\s*$", "", regex=True)
    issues.add(t, "personal and financial columns (name, doctor, insurance, billing)", n0, "not loaded; patient replaced by hash")
    key = h["name_clean"].str.lower() + "|" + h["gender"].str.strip().str.lower() + "|" + h["blood_type"].str.strip().str.upper()
    h["patient_hash"] = [hashlib.sha256((salt + k).encode()).hexdigest() for k in key]
    h = h.sort_values("admit").reset_index(drop=True)
    prev = h[["patient_hash", "disch"]].sort_values("disch").rename(columns={"disch": "prev_dis"})
    cand = h[["patient_hash", "admit"]].reset_index().sort_values("admit")
    m = pd.merge_asof(cand, prev, left_on="admit", right_on="prev_dis", by="patient_hash",
                      tolerance=pd.Timedelta(days=30), direction="backward", allow_exact_matches=False)
    h["readmitted_30d"] = m.set_index("index")["prev_dis"].notna().reindex(h.index).fillna(False)
    adm = pd.DataFrame({
        "patient_hash": h["patient_hash"], "hospital_name": h["hospital_name"],
        "medical_condition": _title(h["medical_condition"]), "admission_type": _title(h["admission_type"]),
        "test_result": _title(h["test_results"]), "room_number": h["room"].astype("Int64"),
        "admit_date": h["admit"].dt.normalize(), "discharge_date": h["disch"].dt.normalize(),
        "length_of_stay_days": (h["disch"] - h["admit"]).dt.days, "readmitted_30d": h["readmitted_30d"].astype(bool)})

    t = "kaggle_doctors"
    dr = frames["doctors"].copy()
    dr.columns = dr.columns.str.strip().str.lower()
    d = dr.duplicated("doctor_id").sum()
    dr = dr.drop_duplicates("doctor_id")
    issues.add(t, "duplicate doctor_id", d, "kept first")
    issues.add(t, "personal columns (names, phone, email)", len(dr), "not loaded")
    doctors = pd.DataFrame({"doctor_id": dr["doctor_id"].str.strip(), "specialization": _title(dr["specialization"]),
                            "years_experience": pd.to_numeric(dr["years_experience"], errors="coerce").astype("Int64"),
                            "hospital_branch": _title(dr["hospital_branch"])})

    t = "kaggle_appointments"
    ap = frames["appointments"].copy()
    ap.columns = ap.columns.str.strip().str.lower()
    d = ap.duplicated("appointment_id").sum()
    ap = ap.drop_duplicates("appointment_id")
    issues.add(t, "duplicate appointment_id", d, "kept first")
    ap["dt"] = pd.to_datetime(ap["appointment_date"], errors="coerce")
    issues.add(t, "unreadable appointment date", ap["dt"].isna().sum(), "row removed")
    ap = ap.dropna(subset=["dt"])
    ap["tm"] = pd.to_datetime(ap["appointment_time"], format="%H:%M:%S", errors="coerce").dt.time
    unknown_doc = ~ap["doctor_id"].isin(doctors["doctor_id"])
    issues.add(t, "appointments with a doctor_id not in the doctors file", unknown_doc.sum(), "doctor left NULL")
    appts = pd.DataFrame({"appointment_id": ap["appointment_id"].str.strip(),
                          "doctor_id": ap["doctor_id"].where(~unknown_doc), "date": ap["dt"].dt.normalize(),
                          "appointment_time": ap["tm"], "reason_for_visit": _title(ap["reason_for_visit"]),
                          "status": _title(ap["status"])})
    return {"admissions": adm, "doctors": doctors, "appointments": appts}


def load_extra(engine, run_id, providers, fact_ae, kaggle, issues_df):
    """Load the benchmark and Kaggle tables. Runs after load_all (which created dim_date)."""
    with engine.begin() as c:
        c.execute(text("TRUNCATE bi.fact_ae_monthly, bi.fact_appointment, bi.fact_kaggle_admission, "
                       "bi.dim_doctor, bi.dim_provider RESTART IDENTITY CASCADE"))
        providers.to_sql("dim_provider", c, schema="bi", if_exists="append", index=False)
        pkey = dict(c.execute(text("SELECT provider_code, provider_key FROM bi.dim_provider")).all())
        f = fact_ae.copy()
        f["provider_key"] = f["provider_code"].map(pkey)
        f["month_date_key"] = f["month"].dt.strftime("%Y%m%d").astype(int)
        cols = ["attendances_all", "attendances_type1", "breaches_4h", "breaches_4h_type1", "emergency_admissions",
                "dta_waits_4h", "dta_waits_12h", "breaches_12h_arrival"]
        for col in cols:
            f[col] = f[col].round().astype("Int64")
        f[["provider_key", "month_date_key"] + cols + ["data_origin"]].to_sql(
            "fact_ae_monthly", c, schema="bi", if_exists="append", index=False, method="multi", chunksize=2000)
        _log(c, run_id, "load dim_provider and fact_ae_monthly", len(fact_ae), len(f), "real NHS England and Scotland plus simulated MRH")
        if kaggle:
            kaggle["doctors"].to_sql("dim_doctor", c, schema="bi", if_exists="append", index=False)
            dkey = dict(c.execute(text("SELECT doctor_id, doctor_key FROM bi.dim_doctor")).all())
            a = kaggle["appointments"].copy()
            a["doctor_key"] = a["doctor_id"].map(dkey).astype("Int64")
            a["date_key"] = a["date"].dt.strftime("%Y%m%d").astype(int)
            a[["appointment_id", "doctor_key", "date_key", "appointment_time", "reason_for_visit", "status"]].to_sql(
                "fact_appointment", c, schema="bi", if_exists="append", index=False, method="multi", chunksize=2000)
            k = kaggle["admissions"].copy()
            k["admit_date_key"] = k["admit_date"].dt.strftime("%Y%m%d").astype(int)
            k["discharge_date_key"] = k["discharge_date"].dt.strftime("%Y%m%d").astype(int)
            k[["patient_hash", "hospital_name", "medical_condition", "admission_type", "test_result", "room_number",
               "admit_date_key", "discharge_date_key", "length_of_stay_days", "readmitted_30d"]].to_sql(
                "fact_kaggle_admission", c, schema="bi", if_exists="append", index=False, method="multi", chunksize=5000)
            _log(c, run_id, "load Kaggle drill-through tables", len(k) + len(a), len(k) + len(a), "synthetic Kaggle data")
        if len(issues_df):
            issues_df.assign(run_id=run_id).to_sql("dq_issue_log", c, schema="bi", if_exists="append", index=False)


def extend_dim_date(dim_date, *date_series):
    lo = pd.Timestamp(dim_date["date"].min())
    hi = pd.Timestamp(dim_date["date"].max())
    for s in date_series:
        s = pd.to_datetime(s).dropna()
        if len(s):
            lo, hi = min(lo, s.min().normalize()), max(hi, s.max().normalize())
    return build_dim_date(lo, hi)


# ============================================================ RUN
def extract(raw_dir):
    names = {"triage": "triage_register.csv", "ipms": "ipms_admissions.csv",
             "roster": "staff_roster.csv", "beds": "ward_beds.csv"}
    return {k: pd.read_csv(Path(raw_dir) / f, dtype=str, keep_default_na=False) for k, f in names.items()}


def get_connection_url():
    url = os.environ.get("MRH_BI_DB_URL")
    if url:
        return url
    from urllib.parse import quote_plus
    print("Database connection (press Enter to accept the default in brackets)")
    host = input("  host [localhost]: ") or "localhost"
    port = input("  port [5432]: ") or "5432"
    db = input("  database [mrh_bi_proto]: ") or "mrh_bi_proto"
    user = input("  user [postgres]: ") or "postgres"
    pw = getpass.getpass("  password: ")
    return f"postgresql+psycopg2://{user}:{quote_plus(pw)}@{host}:{port}/{db}"


def kaggle_download(slug):
    """Download a Kaggle dataset straight from Kaggle and show what is in it.
    Needs:  pip install kagglehub
    Public datasets usually download with no login. If Kaggle asks for credentials, create a free API token
    (Kaggle > Settings > API) and set KAGGLE_USERNAME and KAGGLE_KEY.
    Usage:  python 2_mrh_pipeline.py --kaggle owner/dataset-name
    """
    import shutil
    import kagglehub
    src = Path(kagglehub.dataset_download(slug))
    dest = ROOT / "kaggle_data"
    dest.mkdir(exist_ok=True)
    print(f"Downloaded {slug} to {src}\n")
    for f in sorted(src.rglob("*.csv")):
        shutil.copy2(f, dest / f.name)
        df = pd.read_csv(f, nrows=5)
        n = sum(1 for _ in open(f, encoding="utf-8", errors="ignore")) - 1
        print(f"FILE {f.name}: {n:,} rows")
        print("  columns:", ", ".join(df.columns))
        print(df.head(3).to_string(index=False), "\n")
    print(f"CSV copies saved in {dest}. Licence: open the dataset's Kaggle page and copy the licence name into your references.")


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--kaggle":
        return kaggle_download(sys.argv[2])
    use_kaggle = "--no-kaggle" not in sys.argv
    salt = os.environ.get("MRH_BI_SALT")
    if not salt:
        salt = secrets.token_hex(32)
        print("No MRH_BI_SALT set: using a random salt for this run.")
    engine = create_engine(get_connection_url())
    raw_dir = ROOT / "raw_data"

    print("1/5 Generating the simulated MRH registers ...")
    generate(None, raw_dir)
    print("2/5 Cleaning the simulated registers ...")
    dim_date, beds, enc, daily, staff, issues = transform_all(extract(raw_dir), salt)
    extra = Issues()

    print("3/5 Downloading and cleaning the REAL NHS England and Scotland A&E files ...")
    eng, sco = fetch_real_ae(raw_dir)
    prov_real, fact_real = clean_real_ae(eng, sco, extra)
    prov_mrh, fact_mrh = mrh_monthly(enc)
    providers = pd.concat([prov_real, prov_mrh], ignore_index=True)
    fact_ae = pd.concat([fact_real, fact_mrh], ignore_index=True)

    kaggle = None
    if use_kaggle:
        print("4/5 Downloading the Kaggle drill-through datasets (optional) ...")
        frames = get_kaggle_frames()
        if frames:
            kaggle = clean_kaggle(frames, salt, extra)
    else:
        print("4/5 Skipping Kaggle (--no-kaggle)")

    dates = [fact_ae["month"]]
    if kaggle:
        dates += [kaggle["admissions"]["admit_date"], kaggle["admissions"]["discharge_date"], kaggle["appointments"]["date"]]
    dim_date = extend_dim_date(dim_date, *dates)

    print("5/5 Loading into PostgreSQL ...")
    run_id = load_all(engine, dim_date, beds, enc, daily, staff, issues)
    load_extra(engine, run_id, providers, fact_ae, kaggle, extra.frame())
    print(f"\nDone. Run {run_id}.")
    print(f"  Simulated MRH encounters : {len(enc):,}")
    print(f"  Real + simulated A&E provider-months : {len(fact_ae):,} ({providers['provider_code'].nunique()} providers)")
    if kaggle:
        print(f"  Kaggle admissions : {len(kaggle['admissions']):,}   appointments : {len(kaggle['appointments']):,}")
    print("\nWhat the cleaning steps found and fixed:")
    print(pd.concat([issues, extra.frame()], ignore_index=True).to_string(index=False))


if __name__ == "__main__":
    main()
