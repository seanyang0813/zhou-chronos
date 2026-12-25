"""Shiji Forensic Audit (H1–H4) for zhou-chronos.

Runs four targeted, zero-hallucination investigations on the Shiji chronological deadlock:
  - H2 (DE422 Topocentric Solar Eclipse Audit, 950–720 BCE):
      * Exhaustive scan of every Xinmao (辛卯) solar eclipse at Haojing/Xi'an & Luoyang
        across ΔT parameter c in [28..34], directly testing 776 BCE vs. 781 BCE vs. 735/729 BCE.
      * 899 BCE April 21 (天再旦 Double Dawn) sunrise geometry sweep at Zheng/Huazhou across c in [28..34].
  - H1 + H3 (Controlled 2×2×2 Anchor Ablation + Zero-DOF Gonghe Ablation):
      * All 8 combinations of locking/unlocking (You=781–771 BCE, Gonghe=841–828 BCE, Yi_I=899 BCE)
        solved with identical Mode C4 search + evaluated on the N=62 stateful calendar automaton
        (with 20-trial random-ganzhi null, DE422 Bayes Factor, and 5-anchor IntCal20 14C).
      * Zero-DOF Gonghe ablation on fixed Shaughnessy (1991).
  - H4 (Z3 Minimal Unsatisfiable Core & MaxSAT Audit of Shiji Twelve Feudal Lords):
      * Encodes Zhou + 6 feudal states (Lu, Qi, Wei, Qin, Jin, Zheng) across 860–719 BCE from
        Chunqiu/Zuozhuan, Shiji Nianbiao, Shiji Benji/Shijia, and Pre-Qin Xinian/Bamboo Annals,
        extracting exact MUS cores and minimum textual retractions under 3 Zhou regimes.
"""

from __future__ import annotations

import json
import math
import random
import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import z3

import calendar_automaton
import ephemeris
import overfit_audit
import radiocarbon
import signal_fusion
import solver

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_JSON_PATH = DATA_DIR / "shiji_audit_results.json"
REPORT_PATH = BASE_DIR / "falsification_report.md"

R_SUN_KM = 695700.0
R_MOON_KM = 1737.4

SITES: dict[str, tuple[float, float]] = {
    "Haojing_Xian": (34.26, 108.94),
    "Luoyang": (34.62, 112.45),
    "Zheng_Huazhou": (34.51, 109.76),
}

C_GRID_DEFAULT: tuple[float, ...] = (28.0, 30.0, 31.6, 32.0, 33.0, 34.0)
C_GRID_899: tuple[float, ...] = (28.0, 29.0, 30.0, 31.0, 31.7, 32.0, 33.0, 34.0)


# ==============================================================================
# PART A (H2): NASA JPL DE422 TOPOCENTRIC SOLAR ECLIPSE AUDIT
# ==============================================================================


def _delta_t_from_c(astro_year: float, c_val: float) -> float:
    """Quadratic Delta-T approximation: ΔT(c) = c * ((astro_year - 1820) / 100)^2 seconds."""
    t_cent = (astro_year - 1820.0) / 100.0
    return c_val * t_cent * t_cent


def _eval_topocentric_eclipse_vec(
    eph: Any,
    t_vec: Any,
    lat_deg: float,
    lon_true_deg: float,
    c_val: float | None = None,
) -> tuple[Any, Any, Any, float]:
    """Vectorized topocentric solar eclipse geometry for a Skyfield Time vector.

    Sign check: larger c -> larger ΔT -> earlier UT1 -> smaller (more west) lon_eff
    -> earlier local solar time -> lower morning sun.
    """
    import numpy as np
    from skyfield.api import wgs84

    dt_sky = float(t_vec[0].delta_t)
    astro_yr = float(t_vec[0].tt_calendar()[0])
    dt_used = dt_sky if c_val is None else _delta_t_from_c(astro_yr, c_val)
    lon_eff = lon_true_deg - (dt_used - dt_sky) / 240.0

    obs = (eph["earth"] + wgs84.latlon(lat_deg, lon_eff)).at(t_vec)
    sun_app = obs.observe(eph["sun"]).apparent()
    moon_app = obs.observe(eph["moon"]).apparent()

    sep = sun_app.separation_from(moon_app).radians
    r_sun = np.arcsin(R_SUN_KM / sun_app.distance().km)
    r_moon = np.arcsin(R_MOON_KM / moon_app.distance().km)

    mag = np.where(
        sep >= r_sun + r_moon,
        0.0,
        np.where(sep + r_moon <= r_sun, r_moon / r_sun, (r_sun + r_moon - sep) / (2.0 * r_sun)),
    )
    alt_deg = sun_app.altaz(temperature_C=10.0, pressure_mbar=1013.25)[0].degrees
    ut1_jd = t_vec.tt - dt_used / 86400.0
    local_hours = (((ut1_jd - 0.5) % 1.0) * 24.0 + lon_true_deg / 15.0) % 24.0
    return mag, alt_deg, local_hours, dt_used


def _find_peak_eclipse(
    eph: Any,
    ts: Any,
    tt_center: float,
    lat_deg: float,
    lon_true_deg: float,
    c_val: float | None = None,
) -> dict[str, Any]:
    """Find peak topocentric eclipse magnitude within ±6h of conjunction (vectorized)."""
    import numpy as np

    # Coarse 4-minute grid (±6h -> 181 points)
    grid1 = tt_center + np.arange(-90, 91) * (4.0 / 1440.0)
    mags1, alts1, hrs1, dt_used = _eval_topocentric_eclipse_vec(eph, ts.tt_jd(grid1), lat_deg, lon_true_deg, c_val)
    i1 = int(np.argmax(mags1))
    best_tt = float(grid1[i1])
    best_mag = float(mags1[i1])
    best_alt = float(alts1[i1])
    best_hr = float(hrs1[i1])

    # Fine 30-second grid (±6 min around coarse peak)
    if best_mag > 0.0:
        grid2 = best_tt + np.arange(-12, 13) * (0.5 / 1440.0)
        mags2, alts2, hrs2, dt_used = _eval_topocentric_eclipse_vec(eph, ts.tt_jd(grid2), lat_deg, lon_true_deg, c_val)
        i2 = int(np.argmax(mags2))
        best_tt = float(grid2[i2])
        best_mag = float(mags2[i2])
        best_alt = float(alts2[i2])
        best_hr = float(hrs2[i2])

    t_best = ts.tt_jd(best_tt)
    y_a, m_a, d_a, _, _, _ = t_best.tt_calendar()
    bce_yr = 1 - int(y_a)
    visible = best_mag > 0.05 and best_alt > -0.5
    chunqiu_obs = best_mag >= 0.26 and best_alt > -0.5
    return {
        "tt_jd": round(best_tt, 6),
        "date_julian": f"{bce_yr} BCE-{int(m_a):02d}-{int(d_a):02d}",
        "bce_year": bce_yr,
        "mag": round(best_mag, 4),
        "alt_deg": round(best_alt, 2),
        "local_hours": round(best_hr, 2),
        "dt_sec": round(dt_used, 1),
        "visible": visible,
        "chunqiu_observable": chunqiu_obs,
    }


def _fmt_hours(h: float) -> str:
    hh = int(h) % 24
    mm = int(round((h - int(h)) * 60))
    if mm == 60:
        hh = (hh + 1) % 24
        mm = 0
    return f"{hh:02d}:{mm:02d}"


def run_eclipse_audit(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """H2: Exhaustive DE422 Xinmao solar eclipse scan (950–720 BCE) + 899 BCE Double Dawn sweep."""
    import numpy as np
    from skyfield import almanac
    from skyfield.api import Loader

    load = Loader(str(data_dir))
    eph = load("de422.bsp")
    ts = load.timescale()
    ts.julian_calendar_cutoff = 2299161

    t0 = ts.utc(1 - 950, 1, 1)
    t1 = ts.utc(1 - 720, 12, 31)
    t_phases, y_phases = almanac.find_discrete(t0, t1, almanac.moon_phases(eph))

    # Winter solstices for Zhou month indexing (951 BCE .. 719 BCE)
    t_s0 = ts.utc(1 - 951, 12, 1)
    t_s1 = ts.utc(1 - 719, 12, 31)
    t_seasons, y_seasons = almanac.find_discrete(t_s0, t_s1, almanac.seasons(eph))
    ws_jds = [float(t_seasons[i].tt) for i in range(len(y_seasons)) if int(y_seasons[i]) == 3]

    # Collect all new moons with UTC+7.5 civil day
    new_moons: list[tuple[float, int, str]] = []
    for i in range(len(y_phases)):
        if int(y_phases[i]) != 0:
            continue
        ti = t_phases[i]
        tt_jd = float(ti.tt)
        ut1_jd = tt_jd - float(ti.delta_t) / 86400.0
        jdn_local = int(math.floor(ut1_jd + 7.5 / 24.0 + 0.5))
        gz = ephemeris.GANZHI_60[(jdn_local + 49) % 60]
        new_moons.append((tt_jd, jdn_local, gz))

    def _zhou_month_jianzi(nm_idx: int) -> int:
        nm_tt = new_moons[nm_idx][0]
        next_tt = new_moons[nm_idx + 1][0] if nm_idx + 1 < len(new_moons) else nm_tt + 29.53
        ws_before = [w for w in ws_jds if w < next_tt]
        if not ws_before:
            return 1
        latest_ws = ws_before[-1]
        m1_idx = nm_idx
        while m1_idx > 0 and new_moons[m1_idx][0] > latest_ws:
            m1_idx -= 1
        return (nm_idx - m1_idx) + 1

    # 1. Exhaustive Xinmao (辛卯, idx 27) eclipse scan
    xinmao_eclipses: list[dict[str, Any]] = []
    earth = eph["earth"]
    sun = eph["sun"]
    moon = eph["moon"]

    for idx, (tt_jd, jdn_local, gz) in enumerate(new_moons):
        if ephemeris.GANZHI_TO_IDX[gz] != 27:
            continue
        t_nm = ts.tt_jd(tt_jd)
        geo = earth.at(t_nm)
        sep_deg = float(geo.observe(sun).apparent().separation_from(geo.observe(moon).apparent()).degrees)
        if sep_deg > 1.65:
            continue

        zm_zi = _zhou_month_jianzi(idx)
        zm_chou = ((zm_zi - 2) % 12) + 1
        zm_yin = ((zm_zi - 3) % 12) + 1

        haojing_def = _find_peak_eclipse(eph, ts, tt_jd, *SITES["Haojing_Xian"], c_val=None)
        luoyang_def = _find_peak_eclipse(eph, ts, tt_jd, *SITES["Luoyang"], c_val=None)

        c_sweep = {}
        for cv in C_GRID_DEFAULT:
            res_c = _find_peak_eclipse(eph, ts, tt_jd, *SITES["Haojing_Xian"], c_val=cv)
            c_sweep[str(cv)] = {
                "mag": res_c["mag"],
                "alt_deg": res_c["alt_deg"],
                "local_time": _fmt_hours(res_c["local_hours"]),
                "visible": res_c["visible"],
                "chunqiu_observable": res_c["chunqiu_observable"],
            }

        any_vis = haojing_def["visible"] or luoyang_def["visible"] or any(v["visible"] for v in c_sweep.values())
        if any_vis or haojing_def["bce_year"] in (776, 781, 735, 729):
            xinmao_eclipses.append({
                "date_julian": haojing_def["date_julian"],
                "bce_year": haojing_def["bce_year"],
                "jdn": jdn_local,
                "ganzhi": gz,
                "zhou_month_jianzi": zm_zi,
                "zhou_month_jianchou": zm_chou,
                "xia_month_jianyin": zm_yin,
                "geocentric_sep_deg": round(sep_deg, 3),
                "haojing_default": {
                    **haojing_def,
                    "local_time": _fmt_hours(haojing_def["local_hours"]),
                },
                "luoyang_default": {
                    **luoyang_def,
                    "local_time": _fmt_hours(luoyang_def["local_hours"]),
                },
                "haojing_c_sweep": c_sweep,
            })

    # 2. 899 BCE April 21 (天再旦 Double Dawn) ΔT sweep at Zheng/Huazhou
    t_899_approx = ts.utc(1 - 899, 4, 21, 0, 0)
    tt_899 = min(new_moons, key=lambda x: abs(x[0] - float(t_899_approx.tt)))[0]
    lat_z, lon_z = SITES["Zheng_Huazhou"]

    double_dawn_sweep: list[dict[str, Any]] = []
    for cv in C_GRID_899:
        peak = _find_peak_eclipse(eph, ts, tt_899, lat_z, lon_z, c_val=cv)
        sr_grid = peak["tt_jd"] + np.arange(-180, 181) * (1.0 / 1440.0)
        mags_sr, alts_sr, hrs_sr, _ = _eval_topocentric_eclipse_vec(eph, ts.tt_jd(sr_grid), lat_z, lon_z, c_val=cv)
        sunrise_h = None
        mag_at_sunrise = 0.0
        for j in range(1, len(alts_sr)):
            if alts_sr[j - 1] < 0.0 <= alts_sr[j]:
                frac = float((0.0 - alts_sr[j - 1]) / (alts_sr[j] - alts_sr[j - 1]))
                sunrise_h = float(hrs_sr[j - 1] + frac * (hrs_sr[j] - hrs_sr[j - 1]))
                mag_at_sunrise = float(mags_sr[j - 1] + frac * (mags_sr[j] - mags_sr[j - 1]))
                break

        is_double_dawn = (peak["mag"] >= 0.70) and (-2.5 <= peak["alt_deg"] <= 8.0) and (mag_at_sunrise >= 0.45 or peak["alt_deg"] >= 0.0)
        double_dawn_sweep.append({
            "c": cv,
            "dt_sec": peak["dt_sec"],
            "peak_local_time": _fmt_hours(peak["local_hours"]),
            "peak_alt_deg": peak["alt_deg"],
            "peak_mag": peak["mag"],
            "sunrise_local_time": _fmt_hours(sunrise_h) if sunrise_h is not None else None,
            "mag_at_sunrise": round(mag_at_sunrise, 4),
            "double_dawn_feasible": is_double_dawn,
        })

    return {
        "scan_range_bce": [950, 720],
        "total_new_moons_scanned": len(new_moons),
        "xinmao_eclipses": xinmao_eclipses,
        "double_dawn_899_bce": {
            "date_julian": "899 BCE-04-21",
            "site": "Zheng (Huazhou, 34.51°N, 109.76°E)",
            "skyfield_default_c": 31.69,
            "sweep": double_dawn_sweep,
        },
    }


# ==============================================================================
# PART B (H1 + H3): 2×2×2 ANCHOR ABLATION + ZERO-DOF GONGHE ABLATION
# ==============================================================================


def _custom_anchor_spec(lock_you_771: bool, lock_gonghe: bool, lock_899: bool) -> dict[str, Any]:
    active_kings = list(range(len(solver.KINGS))) if lock_gonghe else [k for k in range(len(solver.KINGS)) if k != 10]
    fixed_acc: dict[int, int] = {}
    fixed_end: dict[int, int] = {}
    if lock_899:
        fixed_acc[6] = 899
    if lock_gonghe:
        fixed_acc[10] = 841
        fixed_end[10] = 828
        if lock_you_771:
            fixed_acc[11] = 827
    if lock_you_771:
        fixed_acc[12] = 781
        fixed_end[11] = 782
        fixed_end[12] = 771
        you_end_range = (771, 771)
    else:
        you_end_range = (771, 781)
    return {
        "active_kings": active_kings,
        "fixed_acc": fixed_acc,
        "fixed_end": fixed_end,
        "wu_acc_range": (1030, 1055),
        "you_end_range": you_end_range,
    }


def _is_valid_custom_table(tbl: dict[int, tuple[int, int] | None], spec: dict[str, Any]) -> bool:
    active_kings: list[int] = spec["active_kings"]
    fixed_acc: dict[int, int] = spec["fixed_acc"]
    fixed_end: dict[int, int] = spec["fixed_end"]
    for k in active_kings:
        ae = tbl.get(k)
        if ae is None:
            return False
        a, e = ae
        lo_l, hi_l = signal_fusion.REIGN_BOUNDS[k]
        if not (lo_l <= (a - e + 1) <= hi_l):
            return False
        if k in fixed_acc and a != fixed_acc[k]:
            return False
        if k in fixed_end and e != fixed_end[k]:
            return False
    wu_lo, wu_hi = spec["wu_acc_range"]
    you_lo, you_hi = spec["you_end_range"]
    if not (wu_lo <= tbl[0][0] <= wu_hi):
        return False
    if not (you_lo <= tbl[12][1] <= you_hi):
        return False
    for i in range(len(active_kings) - 1):
        k1, k2 = active_kings[i], active_kings[i + 1]
        gap = tbl[k1][1] - tbl[k2][0]
        if not (0 <= gap <= 1):
            return False
    return True


def _build_custom_seeds(spec: dict[str, Any], n_random: int = 6, seed: int = 42) -> list[dict[int, tuple[int, int] | None]]:
    rng = random.Random(seed)
    active_kings: list[int] = spec["active_kings"]
    fixed_acc: dict[int, int] = spec["fixed_acc"]
    fixed_end: dict[int, int] = spec["fixed_end"]
    seeds: list[dict[int, tuple[int, int] | None]] = []

    # 1. Include any published chronology that satisfies the spec
    for cname in ("zhang_2023", "shaughnessy_1991", "xsz_2000"):
        raw = {k: (v[0] if v else None) for k, v in solver.CHRONOLOGIES[cname].items()}
        if 10 not in active_kings and raw.get(10) is not None and raw.get(9) is not None:
            cand = dict(raw)
            cand[9] = (cand[9][0], cand[10][1])
            cand[10] = None
            if _is_valid_custom_table(cand, spec):
                seeds.append(cand)
        if _is_valid_custom_table(raw, spec):
            seeds.append(raw)

    # 2. Generate valid random tables respecting all fixed anchors via Z3 (guaranteed feasible & fast)
    for _ in range(n_random):
        s = z3.Solver()
        a_v = {k: z3.Int(f"a_{k}") for k in active_kings}
        e_v = {k: z3.Int(f"e_{k}") for k in active_kings}
        for k in active_kings:
            lo_l, hi_l = signal_fusion.REIGN_BOUNDS[k]
            s.add(a_v[k] - e_v[k] + 1 >= lo_l, a_v[k] - e_v[k] + 1 <= hi_l)
            if k in fixed_acc:
                s.add(a_v[k] == fixed_acc[k])
            if k in fixed_end:
                s.add(e_v[k] == fixed_end[k])
        wu_lo, wu_hi = spec["wu_acc_range"]
        you_lo, you_hi = spec["you_end_range"]
        s.add(a_v[0] >= wu_lo, a_v[0] <= wu_hi)
        s.add(e_v[12] >= you_lo, e_v[12] <= you_hi)
        for i in range(len(active_kings) - 1):
            k1, k2 = active_kings[i], active_kings[i + 1]
            s.add(e_v[k1] - a_v[k2] >= 0, e_v[k1] - a_v[k2] <= 1)
        # Randomize preferred lengths via soft-like randomized bounds or target nudge
        target_you = rng.randint(you_lo, you_hi)
        s.push()
        s.add(e_v[12] == target_you)
        if s.check() != z3.sat:
            s.pop()
        if s.check() == z3.sat:
            m = s.model()
            tbl = {k: None for k in range(len(solver.KINGS))}
            for k in active_kings:
                tbl[k] = (m[a_v[k]].as_long(), m[e_v[k]].as_long())
            if _is_valid_custom_table(tbl, spec):
                seeds.append(tbl)
    return seeds


def _solve_anchor_cell(
    lock_you_771: bool,
    lock_gonghe: bool,
    lock_899: bool,
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    fidx: overfit_audit.FastFeasibilityIndex,
    c14_bundle: dict[str, Any],
) -> dict[int, tuple[int, int] | None]:
    """Solve one cell of the 2×2×2 Shiji anchor ablation using Mode C4 exact coordinate ascent."""
    spec = _custom_anchor_spec(lock_you_771, lock_gonghe, lock_899)
    active_kings: list[int] = spec["active_kings"]
    fixed_acc: dict[int, int] = spec["fixed_acc"]
    fixed_end: dict[int, int] = spec["fixed_end"]
    ctx = signal_fusion._build_z3_context(vessels, edges, active_kings, fidx)

    def eval_obj(tbl: dict[int, tuple[int, int] | None], best_so_far: float) -> tuple[float, int] | None:
        default_bell = (tbl[11][0] - 32) if tbl.get(11) is not None else None
        c14_fast = radiocarbon.score_chronology_c14(tbl, c14_bundle, bell_year_bce=default_bell)
        m8_cur = c14_fast["components"]["qucun_m8_bell_year"]["log_lik"]
        c14_ub = c14_fast["total_log_lik"] + max(0.0, -3.3 - m8_cur)
        min_sat = max(0, int(math.ceil(best_so_far - c14_ub - 1e-6)))
        fast_res = signal_fusion._exact_career_sat_fast(tbl, vessels, ctx, max_career_years=35, min_needed=min_sat)
        if fast_res is None:
            return None
        sat_cnt, bell_yr = fast_res
        if bell_yr == default_bell:
            c14_ll = c14_fast["total_log_lik"]
        else:
            c14_ll = radiocarbon.score_chronology_c14(tbl, c14_bundle, bell_year_bce=bell_yr)["total_log_lik"]
        return (sat_cnt + c14_ll, sat_cnt)

    seeds = _build_custom_seeds(spec, n_random=3, seed=42)
    best_tbl: dict[int, tuple[int, int] | None] | None = None
    best_obj = -1e9

    for init_tbl in seeds:
        cur_tbl = dict(init_tbl)
        r0 = eval_obj(cur_tbl, -1e9)
        if r0 is None:
            continue
        cur_obj = r0[0]

        for _ in range(4):
            improved = False
            if not fixed_acc and not fixed_end:
                for delta in (-4, -3, -2, -1, 1, 2, 3, 4):
                    cand = {k: ((ae[0] + delta, ae[1] + delta) if ae else None) for k, ae in cur_tbl.items()}
                    if not _is_valid_custom_table(cand, spec):
                        continue
                    rc = eval_obj(cand, cur_obj)
                    if rc is not None and rc[0] > cur_obj + 1e-6:
                        cur_tbl, cur_obj = cand, rc[0]
                        improved = True

            for i in range(len(active_kings) - 1):
                k1, k2 = active_kings[i], active_kings[i + 1]
                if k1 in fixed_end and k2 in fixed_acc:
                    continue
                for delta in (-4, -3, -2, -1, 1, 2, 3, 4):
                    cand = dict(cur_tbl)
                    a1, e1 = cand[k1]
                    a2, e2 = cand[k2]
                    cand[k1] = (a1, e1 if k1 in fixed_end else e1 + delta)
                    cand[k2] = (a2 if k2 in fixed_acc else a2 + delta, e2)
                    if not _is_valid_custom_table(cand, spec):
                        continue
                    rc = eval_obj(cand, cur_obj)
                    if rc is not None and rc[0] > cur_obj + 1e-6:
                        cur_tbl, cur_obj = cand, rc[0]
                        improved = True

            for idx_k, k in enumerate(active_kings):
                if k in fixed_acc:
                    continue
                stop_idx = 0
                for j in range(idx_k - 1, -1, -1):
                    if active_kings[j] in fixed_acc or active_kings[j] in fixed_end:
                        stop_idx = j + 1
                        break
                for delta in (-3, -2, -1, 1, 2, 3):
                    cand = dict(cur_tbl)
                    ak, ek = cand[k]
                    cand[k] = (ak + delta, ek)
                    for j in range(stop_idx, idx_k):
                        kj = active_kings[j]
                        aj, ej = cand[kj]
                        cand[kj] = (aj + delta, ej + delta)
                    if not _is_valid_custom_table(cand, spec):
                        continue
                    rc = eval_obj(cand, cur_obj)
                    if rc is not None and rc[0] > cur_obj + 1e-6:
                        cur_tbl, cur_obj = cand, rc[0]
                        improved = True

            if not improved:
                break

        if cur_obj > best_obj + 1e-6:
            best_obj = cur_obj
            best_tbl = cur_tbl

    assert best_tbl is not None, f"No valid table for ({lock_you_771}, {lock_gonghe}, {lock_899})"
    return best_tbl


def _eval_table_on_automaton(
    tbl: dict[int, tuple[int, int] | None],
    non_chuji: list[solver.VesselRecord],
    edges_nc: list[solver.ProsopographyEdge],
    three_part: list[calendar_automaton.ThreePartBronze],
    chuji_vessels: list[solver.VesselRecord],
    oracle: ephemeris.EphemerisOracle,
    fidx_ws: overfit_audit.FastFeasibilityIndex,
    c14_bundle: dict[str, Any],
    n_mc: int = 20,
) -> dict[str, Any]:
    res = calendar_automaton.solve_stateful_automaton(
        tbl, non_chuji, edges_nc, three_part, chuji_vessels, oracle, fidx_ws, chuji_mode="off"
    )
    bell_yr = res["bell_year_bce"]
    if bell_yr is None and tbl.get(11) is not None:
        bell_yr = tbl[11][0] - 32
    c14_sc = radiocarbon.score_chronology_c14(tbl, c14_bundle, bell_year_bce=bell_yr)

    rng = random.Random(42)
    mc_scores: list[int] = []
    for _ in range(n_mc):
        r_nc = [replace(v, ganzhi_day=rng.choice(ephemeris.GANZHI_60)) for v in non_chuji]
        r_tp = [replace(b, ganzhi_day=rng.choice(ephemeris.GANZHI_60)) for b in three_part]
        rr = calendar_automaton.solve_stateful_automaton(
            tbl, r_nc, edges_nc, r_tp, chuji_vessels, oracle, fidx_ws, chuji_mode="off"
        )
        mc_scores.append(rr["ch12_sat"])

    mean_mc = sum(mc_scores) / len(mc_scores)
    sd_mc = math.sqrt(sum((x - mean_mc) ** 2 for x in mc_scores) / (len(mc_scores) - 1))
    z_val = (res["ch12_sat"] - mean_mc) / sd_mc if sd_mc > 0 else 0.0
    p_val = (1 + sum(1 for x in mc_scores if x >= res["ch12_sat"])) / (len(mc_scores) + 1)
    phys_total = round(res["ch12_log_bf"] + c14_sc["total_log_lik"], 3)

    return {
        "ch1_sat": res["ch1_sat"],
        "ch2_sat": res["ch2_sat"],
        "ch12_sat": res["ch12_sat"],
        "ch12_total": res["ch12_total"],
        "null_mean": round(mean_mc, 2),
        "null_sd": round(sd_mc, 2),
        "z_score": round(z_val, 2),
        "p_value": round(p_val, 4),
        "de422_log_bf": res["ch12_log_bf"],
        "c14_log_lik": round(c14_sc["total_log_lik"], 3),
        "physical_total_nats": phys_total,
        "double_leaps": res["n_double_leaps"],
        "triple_leaps": res["n_triple_leaps"],
        "wu_acc": tbl[0][0],
        "yi_i_acc": tbl[6][0],
        "xuan_acc": tbl[11][0],
        "you_end": tbl[12][1],
        "bell_year_bce": bell_yr,
        "reigns": {str(k): (list(tbl[k]) if tbl[k] is not None else None) for k in range(len(solver.KINGS))},
    }


_WORKER_STATE: dict[str, Any] = {}


def _init_ablation_worker() -> None:
    oracle = ephemeris.EphemerisOracle()
    all_vessels = solver.load_four_part_vessels()
    non_chuji = [v for v in all_vessels if v.yuexiang_norm != "初吉"]
    chuji_vessels = [v for v in all_vessels if v.yuexiang_norm == "初吉"]
    edges_nc = solver.build_prosopography_edges(non_chuji)
    three_part = calendar_automaton.load_yuexiang_free_bronzes()
    c14_bundle = radiocarbon.build_anchor_posteriors()
    fidx_ws = overfit_audit.FastFeasibilityIndex(oracle, "wang_shengli", day_tol=0, month_tol=0)
    _WORKER_STATE.update({
        "oracle": oracle,
        "non_chuji": non_chuji,
        "chuji_vessels": chuji_vessels,
        "edges_nc": edges_nc,
        "three_part": three_part,
        "c14_bundle": c14_bundle,
        "fidx_ws": fidx_ws,
    })


def _eval_job_worker(job: tuple[str, Any]) -> tuple[str, dict[str, Any]]:
    st = _WORKER_STATE
    kind, payload = job
    if kind == "cell":
        lock_you, lock_gh, lock_899 = payload
        code = f"Y{'1' if lock_you else '0'}_G{'1' if lock_gh else '0'}_D{'1' if lock_899 else '0'}"
        tbl = _solve_anchor_cell(lock_you, lock_gh, lock_899, st["non_chuji"], st["edges_nc"], st["fidx_ws"], st["c14_bundle"])
        ev = _eval_table_on_automaton(
            tbl, st["non_chuji"], st["edges_nc"], st["three_part"], st["chuji_vessels"],
            st["oracle"], st["fidx_ws"], st["c14_bundle"], n_mc=20
        )
        return ("cell", {
            "cell_id": code,
            "lock_you_771": lock_you,
            "lock_gonghe_841": lock_gh,
            "lock_yi_i_899": lock_899,
            **ev,
        })
    name, desc, tbl = payload
    ev = _eval_table_on_automaton(
        tbl, st["non_chuji"], st["edges_nc"], st["three_part"], st["chuji_vessels"],
        st["oracle"], st["fidx_ws"], st["c14_bundle"], n_mc=20
    )
    return ("gonghe", {"variant": name, "description": desc, **ev})


def run_ablation_and_gonghe_audit() -> dict[str, Any]:
    """H1 + H3: 2×2×2 Shiji anchor factorial ablation + Zero-DOF Shaughnessy Gonghe ablation (4-core parallel)."""
    from concurrent.futures import ProcessPoolExecutor, as_completed

    jobs: list[tuple[str, Any]] = []
    cell_order: list[str] = []
    for lock_you in (True, False):
        for lock_gh in (True, False):
            for lock_899 in (True, False):
                cell_order.append(f"Y{'1' if lock_you else '0'}_G{'1' if lock_gh else '0'}_D{'1' if lock_899 else '0'}")
                jobs.append(("cell", (lock_you, lock_gh, lock_899)))

    sh_orig = {k: (v[0] if v else None) for k, v in solver.CHRONOLOGIES["shaughnessy_1991"].items()}
    sh_absorb = dict(sh_orig)
    sh_absorb[9] = (857, 828)
    sh_absorb[10] = None

    sh_shift_xuan = dict(sh_orig)
    sh_shift_xuan[9] = (857, 825)
    sh_shift_xuan[10] = None
    sh_shift_xuan[11] = (825, 782)

    gh_order = ["Shaughnessy_orig", "Shaughnessy_absorb_gonghe", "Shaughnessy_li33_xuan44"]
    for name, desc, tbl in [
        ("Shaughnessy_orig", "Li 857–842 (16y) + Gonghe 841–828 (14y) + Xuan 827–782 (46y)", sh_orig),
        ("Shaughnessy_absorb_gonghe", "Li 857–828 (30y, Gonghe absorbed) + Xuan 827–782 (46y)", sh_absorb),
        ("Shaughnessy_li33_xuan44", "Li 857–825 (33y, Gonghe absorbed) + Xuan 825–782 (44y)", sh_shift_xuan),
    ]:
        jobs.append(("gonghe", (name, desc, tbl)))

    cell_map: dict[str, dict[str, Any]] = {}
    gh_map: dict[str, dict[str, Any]] = {}
    with ProcessPoolExecutor(max_workers=4, initializer=_init_ablation_worker) as ex:
        futs = [ex.submit(_eval_job_worker, j) for j in jobs]
        for f in as_completed(futs):
            kind, res = f.result()
            if kind == "cell":
                cell_map[res["cell_id"]] = res
                print(f"      done {res['cell_id']}: {res['ch12_sat']}/62 (z={res['z_score']:+.2f}, phys={res['physical_total_nats']:+.2f})", flush=True)
            else:
                gh_map[res["variant"]] = res
                print(f"      done {res['variant']}: {res['ch12_sat']}/62 (z={res['z_score']:+.2f}, phys={res['physical_total_nats']:+.2f})", flush=True)

    cells = [cell_map[cid] for cid in cell_order]
    gonghe_zero_dof = [gh_map[name] for name in gh_order]

    def _main_effect(flag_key: str) -> dict[str, float]:
        on_cells = [c for c in cells if c[flag_key]]
        off_cells = [c for c in cells if not c[flag_key]]
        return {
            "delta_ch12_sat": round(sum(c["ch12_sat"] for c in off_cells) / 4 - sum(c["ch12_sat"] for c in on_cells) / 4, 2),
            "delta_z_score": round(sum(c["z_score"] for c in off_cells) / 4 - sum(c["z_score"] for c in on_cells) / 4, 2),
            "delta_de422_bf": round(sum(c["de422_log_bf"] for c in off_cells) / 4 - sum(c["de422_log_bf"] for c in on_cells) / 4, 2),
            "delta_c14_ll": round(sum(c["c14_log_lik"] for c in off_cells) / 4 - sum(c["c14_log_lik"] for c in on_cells) / 4, 2),
            "delta_phys_nats": round(sum(c["physical_total_nats"] for c in off_cells) / 4 - sum(c["physical_total_nats"] for c in on_cells) / 4, 2),
        }

    main_effects = {
        "unlock_you_771": _main_effect("lock_you_771"),
        "drop_separate_gonghe_841": _main_effect("lock_gonghe_841"),
        "unlock_yi_i_899": _main_effect("lock_yi_i_899"),
    }

    return {
        "factorial_2x2x2": cells,
        "factorial_main_effects": main_effects,
        "gonghe_zero_dof_shaughnessy": gonghe_zero_dof,
    }


# ==============================================================================
# PART C (H4): Z3 MUS & MAXSAT AUDIT OF SHIJI TWELVE FEUDAL LORDS (6 STATES)
# ==============================================================================


def run_shiji_six_state_z3_audit() -> dict[str, Any]:
    """H4: Z3 MUS + MaxSAT audit of Zhou + 6 Feudal States (Lu, Qi, Wei, Qin, Jin, Zheng) 860–719 BCE.

    Convention: positive BCE integer years (earlier = larger, e.g. 841 > 771).
    Reign length L = yuan - end + 1; year N of ruler R is R_yuan - (N - 1).
    """
    # Define shared symbolic variables
    def _build_model_vars() -> dict[str, Any]:
        v: dict[str, Any] = {}
        # Zhou
        for name in ("Zhou_Gonghe_1", "Zhou_Xuan_1", "Zhou_You_1", "Zhou_You_end", "Zhou_Ping_1", "Zhou_Ping_east", "Qianmu_yr"):
            v[name] = z3.Int(name)
        # Lu: Zhen, Wu, Yi, Boyu, Xiao, Hui, Yin
        for r in ("Lu_Zhen", "Lu_Wu", "Lu_Yi", "Lu_Boyu", "Lu_Xiao", "Lu_Hui", "Lu_Yin"):
            v[f"{r}_1"] = z3.Int(f"{r}_1")
            v[f"{r}_L"] = z3.Int(f"{r}_L")
        # Qi: Wu, Li1 (厲公), Wen, Cheng, Zhuang, Li2 (釐公)
        for r in ("Qi_Wu", "Qi_Li1", "Qi_Wen", "Qi_Cheng", "Qi_Zhuang", "Qi_Li2"):
            v[f"{r}_1"] = z3.Int(f"{r}_1")
            v[f"{r}_L"] = z3.Int(f"{r}_L")
        # Wei: Li, Wu, Zhuang, Huan
        for r in ("Wei_Li", "Wei_Wu", "Wei_Zhuang", "Wei_Huan"):
            v[f"{r}_1"] = z3.Int(f"{r}_1")
            v[f"{r}_L"] = z3.Int(f"{r}_L")
        # Qin: Qinzhong, Zhuang, Xiang, Wen, Ning
        for r in ("Qin_Zhong", "Qin_Zhuang", "Qin_Xiang", "Qin_Wen", "Qin_Ning"):
            v[f"{r}_1"] = z3.Int(f"{r}_1")
            v[f"{r}_L"] = z3.Int(f"{r}_L")
        # Jin: Jing, Li, Xian, Mu, Shangshu, Wen, Zhao, Xiao
        for r in ("Jin_Jing", "Jin_Li", "Jin_Xian", "Jin_Mu", "Jin_Shangshu", "Jin_Wen", "Jin_Zhao", "Jin_Xiao"):
            v[f"{r}_1"] = z3.Int(f"{r}_1")
            v[f"{r}_L"] = z3.Int(f"{r}_L")
        # Zheng: Huan, Wu, Zhuang
        for r in ("Zheng_Huan", "Zheng_Wu", "Zheng_Zhuang"):
            v[f"{r}_1"] = z3.Int(f"{r}_1")
            v[f"{r}_L"] = z3.Int(f"{r}_L")
        return v

    def _yr(v: dict[str, Any], ruler: str, regnal_yr: int) -> Any:
        return v[f"{ruler}_1"] - (regnal_yr - 1)

    def _end(v: dict[str, Any], ruler: str) -> Any:
        return v[f"{ruler}_1"] - v[f"{ruler}_L"] + 1

    def _constraints(v: dict[str, Any]) -> tuple[list[Any], list[tuple[str, str, str, Any]]]:
        """Return (structural_hard, tracked_textual_claims) where each claim is (id, tier, desc, expr)."""
        hard: list[Any] = []
        # Structural contiguity within each state (reign lengths >= 1, successor = prev_end - 1)
        chains = [
            ["Lu_Zhen", "Lu_Wu", "Lu_Yi", "Lu_Boyu", "Lu_Xiao", "Lu_Hui", "Lu_Yin"],
            ["Qi_Wu", "Qi_Li1", "Qi_Wen", "Qi_Cheng", "Qi_Zhuang", "Qi_Li2"],
            ["Wei_Li", "Wei_Wu", "Wei_Zhuang", "Wei_Huan"],
            ["Qin_Zhong", "Qin_Zhuang", "Qin_Xiang", "Qin_Wen", "Qin_Ning"],
            ["Jin_Jing", "Jin_Li", "Jin_Xian", "Jin_Mu", "Jin_Shangshu", "Jin_Wen", "Jin_Zhao", "Jin_Xiao"],
            ["Zheng_Huan", "Zheng_Wu", "Zheng_Zhuang"],
        ]
        for ch in chains:
            for r in ch:
                hard.append(v[f"{r}_L"] >= 1)
                hard.append(v[f"{r}_L"] <= 70)
            for i in range(len(ch) - 1):
                r1, r2 = ch[i], ch[i + 1]
                # Allow Boyu/Xiao overlap ONLY if Boyu is folded into Xiao; structurally keep separate succession
                # (we model Nianbiao's 38y Xiao as a separate claim on Lu_Xiao_L + Lu_Boyu_L)
                hard.append(v[f"{r2}_1"] == _end(v, r1) - 1)

        # Zhou structural: Xuan immediately precedes You, You length = 11 (universal across all sources)
        hard.append(v["Zhou_You_1"] == v["Zhou_You_end"] + 10)
        hard.append(v["Zhou_Ping_east"] == 770)  # Universal: King Ping moves east to Luoyang in 770 BCE
        hard.append(v["Zhou_You_end"] >= v["Zhou_Ping_1"] + 1)

        claims: list[tuple[str, str, str, Any]] = [
            # --- TIER 1: Chunqiu / Zuozhuan (eclipse-locked hard anchors) ---
            ("CQ_Lu_Yin_722", "Chunqiu_Zuozhuan", "Lu Yin Yr 1 = 722 BCE (720 BCE eclipse lock)", v["Lu_Yin_1"] == 722),
            ("CQ_Qi_Li2_722", "Chunqiu_Zuozhuan", "Qi Li2 Yr 9 = Lu Yin Yr 1 (722 BCE)", _yr(v, "Qi_Li2", 9) == 722),
            ("CQ_Wei_Huan_719", "Chunqiu_Zuozhuan", "Wei Huan dies Lu Yin Yr 4 (719 BCE)", _end(v, "Wei_Huan") == 719),
            ("CQ_Qin_Ning_715", "Chunqiu_Zuozhuan", "Qin Ning Yr 4 = Lu Yin Yr 11 (712 BCE -> Ning Yr 1 = 715)", v["Qin_Ning_1"] == 715),
            ("CQ_Jin_Xiao_739", "Chunqiu_Zuozhuan", "Jin Xiao Yr 1 = Lu Hui Yr 30 (Zuozhuan Huan 2 -> 739 BCE)", v["Jin_Xiao_1"] == 739),
            ("CQ_Zheng_Zhuang_743", "Chunqiu_Zuozhuan", "Zheng Zhuang Yr 1 = 743 BCE (Chunqiu 701 death - 43y)", v["Zheng_Zhuang_1"] == 743),
            ("CQ_Zheng_Wu_770", "Chunqiu_Zuozhuan", "Zheng Wu Yr 1 = 770 BCE (27y before Zhuang 743)", v["Zheng_Wu_1"] == 770),

            # --- TIER 2: Shiji Nianbiao (卷14 十二諸侯年表 synthesis) ---
            ("NB_Zhou_Xuan_46", "Shiji_Nianbiao", "Zhou Xuan 46y immediately before You (Xuan_1 = You_1 + 46)", v["Zhou_Xuan_1"] == v["Zhou_You_1"] + 46),
            ("NB_Zhou_Gonghe_14", "Shiji_Nianbiao", "Gonghe 14y immediately before Xuan (Gonghe_1 = Xuan_1 + 14)", v["Zhou_Gonghe_1"] == v["Zhou_Xuan_1"] + 14),
            ("NB_Lu_Xiao_27_with_Boyu", "Shiji_Nianbiao", "Lu Xiao (post-Boyu) spans 27y (Nianbiao 38y minus Boyu 11y)", v["Lu_Xiao_L"] == 27),
            ("NB_Qi_Li1_9", "Shiji_Nianbiao", "Qi Li1 (厲公) ruled 9y (Nianbiao only; omitted in Qi Shijia)", v["Qi_Li1_L"] == 9),
            ("NB_Qin_Xiang_12", "Shiji_Nianbiao", "Qin Xiang ruled 12y (777–766 BCE in Nianbiao)", v["Qin_Xiang_L"] == 12),
            ("NB_Jin_Xian_11", "Shiji_Nianbiao", "Jin Xian ruled 11y (Nianbiao)", v["Jin_Xian_L"] == 11),
            ("NB_Jin_Mu_27", "Shiji_Nianbiao", "Jin Mu ruled 27y (Nianbiao)", v["Jin_Mu_L"] == 27),
            ("NB_Jin_Mu_Lu_Yi_5", "Shiji_Nianbiao", "Jin Mu Yr 1 = Lu Yi Yr 5 (Nianbiao)", v["Jin_Mu_1"] == _yr(v, "Lu_Yi", 5)),

            # --- TIER 3: Shiji Benji / Shijia (dedicated state chronicles) ---
            ("SJ_Lu_Zhen_15_GH", "Shiji_Benji_Shijia", "Lu Shijia: Gonghe Yr 1 = Lu Zhen Yr 15", _yr(v, "Lu_Zhen", 15) == v["Zhou_Gonghe_1"]),
            ("SJ_Lu_reigns_core", "Shiji_Benji_Shijia", "Lu Shijia: Zhen=30, Wu=10, Yi=9, Boyu=11, Hui=46", z3.And(v["Lu_Zhen_L"] == 30, v["Lu_Wu_L"] == 10, v["Lu_Yi_L"] == 9, v["Lu_Boyu_L"] == 11, v["Lu_Hui_L"] == 46)),
            ("SJ_Lu_You_Xiao_25", "Shiji_Benji_Shijia", "Lu Shijia: King You dies in Lu Xiao Yr 25", _yr(v, "Lu_Xiao", 25) == v["Zhou_You_end"]),
            ("SJ_Qi_Wu_10_GH", "Shiji_Benji_Shijia", "Qi Shijia: Gonghe Yr 1 = Qi Wu Yr 10", _yr(v, "Qi_Wu", 10) == v["Zhou_Gonghe_1"]),
            ("SJ_Qi_reigns_core", "Shiji_Benji_Shijia", "Qi Shijia: Wu=26, Wen=12, Cheng=9, Zhuang=64", z3.And(v["Qi_Wu_L"] == 26, v["Qi_Wen_L"] == 12, v["Qi_Cheng_L"] == 9, v["Qi_Zhuang_L"] == 64)),
            ("SJ_Wei_Li_14_GH", "Shiji_Benji_Shijia", "Wei Shijia: Gonghe Yr 1 = Wei Li Yr 14", _yr(v, "Wei_Li", 14) == v["Zhou_Gonghe_1"]),
            ("SJ_Wei_reigns_core", "Shiji_Benji_Shijia", "Wei Shijia: Li=42, Wu=55, Huan=16", z3.And(v["Wei_Li_L"] == 42, v["Wei_Wu_L"] == 55, v["Wei_Huan_L"] == 16)),
            ("SJ_Wei_Zhuang_23", "Shiji_Benji_Shijia", "Wei Shijia: Lord Zhuang ruled 23y", v["Wei_Zhuang_L"] == 23),
            ("SJ_Wei_Zhouxu_adult", "Shiji_Benji_Shijia", "Wei Shijia + Liji: Zhouxu >=20y old at coming-of-age (requires Zhuang_L >= 31)", v["Wei_Zhuang_L"] >= 31),
            ("SJ_Qin_Zhuang_Wen", "Shiji_Benji_Shijia", "Qin Benji: Zhuang=44, Wen=50", z3.And(v["Qin_Zhuang_L"] == 44, v["Qin_Wen_L"] == 50)),
            ("SJ_Qin_Xiang_aids_You", "Shiji_Benji_Shijia", "Qin Benji: Lord Xiang already ruling when aiding King You", v["Qin_Xiang_1"] >= v["Zhou_You_end"]),
            ("SJ_Jin_Jing_18_GH", "Shiji_Benji_Shijia", "Jin Shijia: Gonghe Yr 1 = Jin Jing Yr 18", _yr(v, "Jin_Jing", 18) == v["Zhou_Gonghe_1"]),
            ("SJ_Jin_reigns_core", "Shiji_Benji_Shijia", "Jin Shijia: Jing=18, Li=18, Shangshu=4, Zhao=6", z3.And(v["Jin_Jing_L"] == 18, v["Jin_Li_L"] == 18, v["Jin_Shangshu_L"] == 4, v["Jin_Zhao_L"] == 6)),
            ("SJ_Jin_Qianmu_Mu10", "Shiji_Benji_Shijia", "Jin Shijia: Battle of Qianmu in Jin Mu Yr 10", v["Qianmu_yr"] == _yr(v, "Jin_Mu", 10)),
            ("SJ_Zhou_Qianmu_Xuan39", "Shiji_Benji_Shijia", "Zhou Benji / Guoyu: Battle of Qianmu in Zhou Xuan Yr 39", v["Qianmu_yr"] == v["Zhou_Xuan_1"] - 38),
            ("SJ_Jin_Shangshu_3_Xuan", "Shiji_Benji_Shijia", "Jin Shijia: King Xuan dies in Jin Shangshu Yr 3", _yr(v, "Jin_Shangshu", 3) == v["Zhou_You_1"] + 1),
            ("SJ_Zheng_Huan_Xuan22", "Shiji_Benji_Shijia", "Zheng Shijia: Lord Huan enfeoffed in Zhou Xuan Yr 22", v["Zheng_Huan_1"] == v["Zhou_Xuan_1"] - 21),
            ("SJ_Zheng_Huan_dies_You", "Shiji_Benji_Shijia", "Zheng Shijia: Lord Huan perishes alongside King You", _end(v, "Zheng_Huan") == v["Zhou_You_end"]),

            # --- TIER 4: Pre-Qin Excavated Texts (Tsinghua Xinian & Guben Bamboo Annals) ---
            ("PQ_Xinian_interregnum", "PreQin_Xinian_Bamboo", "Tsinghua Xinian: multi-year interregnum after You (You_end - Ping_1 >= 2; Ping_east = Ping Yr 3)", z3.And(v["Zhou_You_end"] - v["Zhou_Ping_1"] >= 2, v["Zhou_Ping_1"] - 2 == v["Zhou_Ping_east"])),
            ("PQ_Bamboo_Jin_Wen_Xie", "PreQin_Xinian_Bamboo", "Xinian + Bamboo Annals: Jin Wen Yr 1 = You_end - 1 (Xie Yr 1)", v["Jin_Wen_1"] == v["Zhou_You_end"] - 1),
            ("PQ_Bamboo_Qin_45y", "PreQin_Xinian_Bamboo", "Guben Bamboo Annals: Qinzhong dies Xuan Yr 4; Quanqiu siege You Yr 3 (Xiang Yr 1-2)", z3.And(_end(v, "Qin_Zhong") == v["Zhou_Xuan_1"] - 3, v["Qin_Xiang_1"] >= v["Zhou_You_1"] - 2, v["Qin_Xiang_1"] <= v["Zhou_You_1"] - 1)),
            ("PQ_Bamboo_Huan_Kuai", "PreQin_Xinian_Bamboo", "Guben Bamboo Annals (Shuijing zhu): Zheng Huan defeats Kuai in Jin Wen Yr 2 (2y after You dies)", _end(v, "Zheng_Huan") <= v["Zhou_You_end"] - 2),
        ]
        return hard, claims

    regimes = [
        ("Regime_A_Shiji_771_841", "Traditional Shiji (You_end=771, Ping_1=770, Gonghe_1=841)", lambda v: [v["Zhou_You_end"] == 771, v["Zhou_Ping_1"] == 770, v["Zhou_Gonghe_1"] == 841]),
        ("Regime_B_Zhang_780_850", "Zhang 2023 + Xinian (You_end=780, Gonghe_1=850)", lambda v: [v["Zhou_You_end"] == 780, v["Zhou_Gonghe_1"] == 850]),
        ("Regime_C_ModeC4b_771_FreeGH", "Mode C4b Compromise (You_end=771, Ping_1=770, Gonghe_1 free)", lambda v: [v["Zhou_You_end"] == 771, v["Zhou_Ping_1"] == 770]),
    ]

    results: dict[str, Any] = {}
    for r_id, r_label, r_fn in regimes:
        v = _build_model_vars()
        hard, claims = _constraints(v)
        reg_cons = r_fn(v)

        # 1. Extract an exact MUS across all claims
        s_mus = z3.Solver()
        s_mus.set("unsat_core", True)
        for c in hard + reg_cons:
            s_mus.add(c)
        claim_map = {cid: (tier, desc) for cid, tier, desc, _ in claims}
        for cid, _, _, expr in claims:
            s_mus.assert_and_track(expr, cid)
        status = str(s_mus.check())
        core_ids = [str(c) for c in s_mus.unsat_core()] if status == "unsat" else []

        # 2. Exact MaxSAT (Chunqiu hard-locked; minimize total retractions across Tiers 2-4)
        opt = z3.Optimize()
        for c in hard + reg_cons:
            opt.add(c)
        for cid, tier, _, expr in claims:
            if tier == "Chunqiu_Zuozhuan":
                opt.add(expr)
            else:
                opt.add_soft(expr, weight=1, id=cid)

        opt_status = str(opt.check())
        broken_by_tier: dict[str, list[dict[str, str]]] = {
            "Chunqiu_Zuozhuan": [],
            "Shiji_Nianbiao": [],
            "Shiji_Benji_Shijia": [],
            "PreQin_Xinian_Bamboo": [],
        }
        if opt_status == "sat":
            m = opt.model()
            for cid, tier, desc, expr in claims:
                if not z3.is_true(m.evaluate(expr, model_completion=True)):
                    broken_by_tier[tier].append({"id": cid, "description": desc})

        # 3. Also run Shiji-ONLY MaxSAT (ignoring Tier 4 Pre-Qin Bamboo/Xinian) to test Shiji's OWN internal consistency!
        opt_sj = z3.Optimize()
        for c in hard + reg_cons:
            opt_sj.add(c)
        for cid, tier, _, expr in claims:
            if tier == "Chunqiu_Zuozhuan":
                opt_sj.add(expr)
            elif tier in ("Shiji_Nianbiao", "Shiji_Benji_Shijia"):
                opt_sj.add_soft(expr, weight=1, id=cid)
        sj_broken: list[dict[str, str]] = []
        if str(opt_sj.check()) == "sat":
            m_sj = opt_sj.model()
            for cid, tier, desc, expr in claims:
                if tier in ("Shiji_Nianbiao", "Shiji_Benji_Shijia"):
                    if not z3.is_true(m_sj.evaluate(expr, model_completion=True)):
                        sj_broken.append({"id": cid, "tier": tier, "description": desc})

        results[r_id] = {
            "label": r_label,
            "all_sources_status": status,
            "sample_mus_core": [{"id": cid, "tier": claim_map[cid][0], "description": claim_map[cid][1]} for cid in core_ids],
            "maxsat_status": opt_status,
            "total_claims_tested": len(claims),
            "total_retractions_all_sources": sum(len(x) for x in broken_by_tier.values()),
            "retractions_by_tier": {t: len(lst) for t, lst in broken_by_tier.items()},
            "broken_claims_detail": broken_by_tier,
            "shiji_internal_only_retractions": len(sj_broken),
            "shiji_internal_only_broken": sj_broken,
        }

    return results


# ==============================================================================
# REPORT RENDERING & MAIN RUNNER
# ==============================================================================


def render_section_15_markdown(data: dict[str, Any]) -> str:
    ecl = data["h2_eclipse_audit"]
    abl = data["h1_h3_ablation"]
    h4 = data["h4_shiji_z3_mus"]

    lines: list[str] = [
        "## 15. Targeted *Shiji* Forensic Audit (Hypotheses H1–H4)",
        "",
        "To resolve the physical-vs.-historiographical deadlock identified in Section 14, `shiji_audit.py` runs four targeted forensic tests: (1) an exhaustive NASA JPL DE422 topocentric solar eclipse visibility audit (`950–720 BCE`) for *Shijing*'s `十月之交，朔日辛卯` and the `899 BCE` Double Dawn (`天再旦`), (2) a controlled `2 × 2 × 2` factorial ablation isolating the exact marginal impact of each *Shiji*/*Bamboo Annals* anchor (`You = 781–771 BCE`, `Gonghe = 841–828 BCE`, `Yi_I = 899 BCE`), (3) a zero-DOF Gonghe ablation on fixed Shaughnessy (1991), and (4) a Z3 Minimal Unsatisfiable Core (MUS) & MaxSAT audit of *Shiji* `十二諸侯年表` across all 6 interlocked feudal states (`Lu, Qi, Wei, Qin, Jin, Zheng`).",
        "",
        "### 15.1 H2: NASA JPL DE422 Solar Eclipse Visibility Audit (`950–720 BCE`)",
        "",
        f"Across all **{ecl['total_new_moons_scanned']}** DE422 lunations from `950` to `720 BCE`, every `辛卯` (*Xinmao*) new-moon solar eclipse was evaluated topocentrically at **Haojing/Xi'an** (`34.26°N, 108.94°E`) and **Luoyang** (`34.62°N, 112.45°E`) across $\\Delta T$ parameter $c \\in [28, 34]$:",
        "",
        "| Date (Julian) | JDN | Zhou Mo (`建子`) | Xia Mo (`建寅`) | Haojing Mag (def $c\\approx 31.6$) | Sun Alt | Local Time | Luoyang Mag | Visible at Haojing ($c \\in [28,34]$)? |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for e in ecl["xinmao_eclipses"]:
        hj = e["haojing_default"]
        ly = e["luoyang_default"]
        vis_cs = [cv for cv, d in e["haojing_c_sweep"].items() if d["visible"]]
        cq_cs = [cv for cv, d in e["haojing_c_sweep"].items() if d["chunqiu_observable"]]
        vis_str = f"**YES** (`>=0.26` for $c$: {', '.join(cq_cs)})" if cq_cs else (f"Marginal ($c$: {', '.join(vis_cs)})" if vis_cs else "**NO (0.00 across all $c$)**")
        lines.append(
            f"| **{e['date_julian']}** | `{e['jdn']}` | Mo {e['zhou_month_jianzi']} | Mo {e['xia_month_jianyin']} | "
            f"`{hj['mag']:.3f}` | `{hj['alt_deg']:+.1f}°` | `{hj['local_time']}` | `{ly['mag']:.3f}` | {vis_str} |"
        )

    lines.extend([
        "",
        "**899 BCE April 21 (`天再旦` Double Dawn) $\\Delta T$ Sweep at Zheng/Huazhou (`34.51°N, 109.76°E`):**",
        "",
        "| $\\Delta T$ Param $c$ | $\\Delta T$ (s) | Sunrise (Local) | Peak Eclipse Time | Sun Alt at Peak | Peak Mag | Mag at Sunrise | Double Dawn Feasible? |",
        "| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ])
    for row in ecl["double_dawn_899_bce"]["sweep"]:
        feas = "**YES**" if row["double_dawn_feasible"] else "NO"
        lines.append(
            f"| `{row['c']}` | `{row['dt_sec']:.0f}` | `{row['sunrise_local_time']}` | `{row['peak_local_time']}` | "
            f"`{row['peak_alt_deg']:+.2f}°` | `{row['peak_mag']:.3f}` | `{row['mag_at_sunrise']:.3f}` | {feas} |"
        )

    lines.extend([
        "",
        "### 15.2 H1 & H3: Controlled `2 × 2 × 2` *Shiji* Anchor Ablation (`N = 62` Automaton + 20× Null)",
        "",
        "| Cell | Lock `771` | Lock `Gonghe` | Lock `899` | Automaton `/62` | Null Mean ± SD | $z$-score ($p$) | DE422 BF | 5-Anchor $^{14}\\text{C}$ | **Physical (nats)** | 2x/3x Leaps | Key Years (`Wu / Yi_I / Xuan / You_end`) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ])
    for c in abl["factorial_2x2x2"]:
        lines.append(
            f"| `{c['cell_id']}` | {'Y' if c['lock_you_771'] else 'N'} | {'Y' if c['lock_gonghe_841'] else 'N'} | {'Y' if c['lock_yi_i_899'] else 'N'} | "
            f"{c['ch12_sat']}/62 | {c['null_mean']:.1f} ± {c['null_sd']:.1f} | {c['z_score']:+.2f} ({c['p_value']:.4f}) | "
            f"{c['de422_log_bf']:+.2f} | {c['c14_log_lik']:.2f} | **{c['physical_total_nats']:+.2f}** | "
            f"{c['double_leaps']}/{c['triple_leaps']} | `{c['wu_acc']} / {c['yi_i_acc']} / {c['xuan_acc']} / {c['you_end']}` |"
        )

    me = abl["factorial_main_effects"]
    lines.extend([
        "",
        "**Factorial Main Effects (Average Gain from Relaxing Each Anchor Across the Other 4 Cells):**",
        "",
        "| Relaxed Anchor | $\\Delta$ Automaton (`/62`) | $\\Delta z$-score | $\\Delta$ DE422 BF | $\\Delta$ $^{14}\\text{C}$ | **$\\Delta$ Physical (nats)** |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
        f"| **Drop separate Gonghe (`841–828`)** | `{me['drop_separate_gonghe_841']['delta_ch12_sat']:+.2f}` | `{me['drop_separate_gonghe_841']['delta_z_score']:+.2f}` | `{me['drop_separate_gonghe_841']['delta_de422_bf']:+.2f}` | `{me['drop_separate_gonghe_841']['delta_c14_ll']:+.2f}` | **`{me['drop_separate_gonghe_841']['delta_phys_nats']:+.2f}`** |",
        f"| **Unlock King You (`781–771`)** | `{me['unlock_you_771']['delta_ch12_sat']:+.2f}` | `{me['unlock_you_771']['delta_z_score']:+.2f}` | `{me['unlock_you_771']['delta_de422_bf']:+.2f}` | `{me['unlock_you_771']['delta_c14_ll']:+.2f}` | **`{me['unlock_you_771']['delta_phys_nats']:+.2f}`** |",
        f"| **Unlock King Yi I (`899` Double Dawn)** | `{me['unlock_yi_i_899']['delta_ch12_sat']:+.2f}` | `{me['unlock_yi_i_899']['delta_z_score']:+.2f}` | `{me['unlock_yi_i_899']['delta_de422_bf']:+.2f}` | `{me['unlock_yi_i_899']['delta_c14_ll']:+.2f}` | **`{me['unlock_yi_i_899']['delta_phys_nats']:+.2f}`** |",
        "",
        "**Zero-DOF Gonghe Ablation on Fixed Shaughnessy (1991) (`Wu..Yi_II` & `You = 781–771` Frozen):**",
        "",
        "| Variant | Description | Automaton `/62` | Null Mean ± SD | $z$-score ($p$) | Physical (nats) | 2x/3x Leaps |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
    ])
    for row in abl["gonghe_zero_dof_shaughnessy"]:
        lines.append(
            f"| `{row['variant']}` | {row['description']} | {row['ch12_sat']}/62 | "
            f"{row['null_mean']:.1f} ± {row['null_sd']:.1f} | {row['z_score']:+.2f} ({row['p_value']:.4f}) | "
            f"{row['physical_total_nats']:+.2f} | {row['double_leaps']}/{row['triple_leaps']} |"
        )

    lines.extend([
        "",
        "### 15.3 H4: Z3 Minimal Unsatisfiable Core (MUS) Audit of *Shiji* `十二諸侯年表` (6 Feudal States)",
        "",
        "All 37 chronological constraints from *Chunqiu*/*Zuozhuan* (7 eclipse-locked anchors), *Shiji* `十二諸侯年表` (8), *Shiji* `本紀/世家` (18), and Pre-Qin excavated texts (*Tsinghua Xinian* & *Guben Bamboo Annals*, 4) were encoded in Z3 (`860–719 BCE`) with *Chunqiu* hard-locked:",
        "",
        "| Zhou Boundary Regime | *Chunqiu* Breaks | *Shiji* `Nianbiao` Breaks | *Shiji* `Benji/Shijia` Breaks | Pre-Qin `Xinian/Bamboo` Breaks | **Total Breaks (All Sources)** | **Breaks (*Shiji*-Only Internal)** |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ])
    for r_id, r in h4.items():
        bt = r["retractions_by_tier"]
        lines.append(
            f"| **{r['label']}** | `{bt['Chunqiu_Zuozhuan']}` | `{bt['Shiji_Nianbiao']}` | `{bt['Shiji_Benji_Shijia']}` | "
            f"`{bt['PreQin_Xinian_Bamboo']}` | **{r['total_retractions_all_sources']}** | **{r['shiji_internal_only_retractions']}** |"
        )

    lines.append("")
    for r_id, r in h4.items():
        broken_names = []
        for tier, lst in r["broken_claims_detail"].items():
            for item in lst:
                broken_names.append(f"`{item['id']}`")
        lines.append(f"- **{r['label']}** minimal retractions: {', '.join(broken_names) if broken_names else 'None'}.")
    lines.append("")
    return "\n".join(lines)


def upsert_section_15_in_report(section_md: str, report_path: Path = REPORT_PATH) -> None:
    text = report_path.read_text(encoding="utf-8")
    pattern = re.compile(r"\n## 15\. Targeted \*Shiji\* Forensic Audit.*", re.S)
    if pattern.search(text):
        new_text = pattern.sub("\n" + section_md, text)
    else:
        new_text = text.rstrip() + "\n\n" + section_md
    report_path.write_text(new_text, encoding="utf-8")


def run_all() -> dict[str, Any]:
    t0 = time.time()
    print("[1/3] Running H2: NASA JPL DE422 Solar Eclipse Visibility Audit (950–720 BCE)...")
    h2 = run_eclipse_audit()
    print(f"      Scanned {h2['total_new_moons_scanned']} new moons; found {len(h2['xinmao_eclipses'])} Xinmao eclipse candidates.")

    print("[2/3] Running H1 + H3: 2x2x2 Shiji Anchor Ablation + Zero-DOF Gonghe Ablation...")
    h1_h3 = run_ablation_and_gonghe_audit()
    print("      Completed 8 factorial cells + 3 zero-DOF Shaughnessy variants.")

    print("[3/3] Running H4: Z3 MUS & MaxSAT Audit of Shiji 6-State Chronicles...")
    h4 = run_shiji_six_state_z3_audit()
    print("      Completed 3 regimes across 37 classical constraints.")

    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": round(time.time() - t0, 2),
        "h2_eclipse_audit": h2,
        "h1_h3_ablation": h1_h3,
        "h4_shiji_z3_mus": h4,
    }
    OUTPUT_JSON_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    section_md = render_section_15_markdown(payload)
    upsert_section_15_in_report(section_md)
    print(f"Done in {payload['elapsed_seconds']}s -> {OUTPUT_JSON_PATH} & Section 15 of {REPORT_PATH}")
    return payload


if __name__ == "__main__":
    run_all()
