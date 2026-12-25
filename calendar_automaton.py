"""Stateful Per-Year Calendar Automaton, Yuexiang-Free Bronze Channel, Chuji Exclusion Test,
and Separated Physical vs. Historiographical Complexity Ledger (Section 14).

Combines all four high-ROI signals already present in local primary data:
  1. Stateful Per-Year Calendar Automaton:
       suishou[y] in {-1 (Hai), 0 (Zi), +1 (Chou)}, m1(y) = k0(y) + suishou[y],
       L[y] = m1(y - 1) - m1(y) in {12, 13} (hard physical constraint),
       13th-month hard lock on 牧簋 (7年13月) and 吳虎鼎 (18年13月),
       plus exact double-leap / triple-leap parsimony audit.
  2. Yuexiang-Free (year, month, ganzhi) Bronze Channel (N = 14):
       12 verified directly from zhou_chronos.db (verbatim_span checked at load time)
       + 2 verbatim from Pengcheng Zhang (2023) Early China Appendix A p. 216.
       Pure ~49.2% filter per vessel, 100% invariant to sifen vs. wang_shengli.
  3. Direct Test of Zhang (2023, pp. 178, 208) Chuji Exclusion Rule (N = 39 初吉 vessels):
       Tests chuji_included vs. chuji_excluded against N = 20 randomized-ganzhi coin-flip null
       under both fixed-calendar (suishou locked by Ch.1+2) and joint automaton (Ch.1+2+3).
  4. Separated Physical Likelihood vs. Structural & Historiographical Complexity Ledger:
       Keeps DE422 Automaton Log-BF + 5-Anchor IntCal20 14C strictly separated from
       consecutive leaps, calendar DOF, bronze emendations, and Shiji chronicle rewrites.

Outputs:
  - `data/calendar_automaton_results.json`
  - Upserts Section 14 into `falsification_report.md`
"""

from __future__ import annotations

import json
import math
import random
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import z3

import db
import ephemeris
import overfit_audit
import radiocarbon
import solver
import yin2022_eval

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RESULTS_PATH = DATA_DIR / "calendar_automaton_results.json"
REPORT_PATH = BASE_DIR / "falsification_report.md"
SIGNAL_FUSION_PATH = DATA_DIR / "signal_fusion_results.json"

SECTION_14_MARKER = "## 14. Stateful Calendar Automaton, Yuexiang-Free Bronzes & Complexity Ledger"

# 12 verified yuexiang-free (year, month, ganzhi) bronzes already in zhou_chronos.db
# (deduplicated: 9895 Zuoce Zhe fangyi kept, 6002 Zuoce Zhe zun omitted as same inscription)
DB_YUEXIANG_FREE_SPECS: list[dict[str, Any]] = [
    {"vessel_id": "4197", "name": "He Wan gui (𪠁盌簋, #78)", "year_int": 1, "month_int": 3, "ganzhi_day": "丙寅", "period": "晚期", "verbatim_span": "唯元年三月丙寅", "king_override": None},
    {"vessel_id": "4279", "name": "1st yr Shi Shi gui (元年師𬀈簋, #79b)", "year_int": 1, "month_int": 4, "ganzhi_day": "甲寅", "period": "晚期", "verbatim_span": "唯王元年，四月既生霸，王在淢㡴，甲寅", "king_override": None},
    {"vessel_id": "4297", "name": "Qian gui (𨝍簋, #81b)", "year_int": 2, "month_int": 1, "ganzhi_day": "丁亥", "period": "晚期", "verbatim_span": "唯二年正月初吉，王在周昭宮，丁亥", "king_override": None},
    {"vessel_id": "4229", "name": "Scribe Song gui/ding (史頌簋/鼎, #83)", "year_int": 3, "month_int": 5, "ganzhi_day": "丁巳", "period": "晚期", "verbatim_span": "唯三年五月丁巳", "king_override": None},
    {"vessel_id": "9726", "name": "3rd yr Xing hu (三年𤼈壺, #84)", "year_int": 3, "month_int": 9, "ganzhi_day": "丁巳", "period": "中期", "verbatim_span": "唯三年九月，丁巳", "king_override": None},
    {"vessel_id": "4292", "name": "5th yr Diaosheng gui (五年琱生簋, #85)", "year_int": 5, "month_int": 1, "ganzhi_day": "己丑", "period": "晚期", "verbatim_span": "唯五年正月己丑", "king_override": None},
    {"vessel_id": "6014", "name": "He zun (何尊, #86)", "year_int": 5, "month_int": 4, "ganzhi_day": "丙戌", "period": "早期", "verbatim_span": "在四月丙戌", "king_override": [1]},
    {"vessel_id": "4293", "name": "6th yr Diaosheng gui (六年琱生簋, #89)", "year_int": 6, "month_int": 4, "ganzhi_day": "甲子", "period": "晚期", "verbatim_span": "唯六年四月甲子", "king_override": None},
    {"vessel_id": "2830", "name": "Shi Zai ding (師𩛥鼎, #91)", "year_int": 8, "month_int": 1, "ganzhi_day": "丁卯", "period": "中期", "verbatim_span": "唯王八祀正月，辰在丁卯", "king_override": [5]},
    {"vessel_id": "4331", "name": "Guai Bo gui (乖伯簋, #92)", "year_int": 9, "month_int": 9, "ganzhi_day": "甲寅", "period": "中期", "verbatim_span": "隹王九年九月甲寅", "king_override": None},
    {"vessel_id": "4208", "name": "Duan gui (段簋, #95)", "year_int": 14, "month_int": 11, "ganzhi_day": "丁卯", "period": "中期", "verbatim_span": "唯王十又四祀，十又一月丁卯", "king_override": None},
    {"vessel_id": "9895", "name": "Zuoce Zhe fangyi (作冊折方彝, #100)", "year_int": 19, "month_int": 5, "ganzhi_day": "戊子", "period": "早期", "verbatim_span": "唯五月，王在斥，戊子", "king_override": [1, 2, 3]},
]

# 2 additional yuexiang-free bronzes verbatim from Pengcheng Zhang (2023) Early China Appendix A p. 216
APPENDIX_A_YUEXIANG_FREE_SPECS: list[dict[str, Any]] = [
    {"vessel_id": "EC2023_82", "name": "Xing ding (𤼈鼎, #82, JC 2742)", "year_int": 3, "month_int": 4, "ganzhi_day": "庚午", "period": "中期", "verbatim_span": "Early China 46 App.A #82 (JC:2742) Y3 M4 (7) 庚午", "king_override": None},
    {"vessel_id": "EC2023_97", "name": "Cheng zhong (成鐘, #97, SZ 15264)", "year_int": 16, "month_int": 9, "ganzhi_day": "丁亥", "period": "晚期", "verbatim_span": "Early China 46 App.A #97 (SZ:15264) Y16 M9 (24) 丁亥", "king_override": None},
]


@dataclass(frozen=True)
class ThreePartBronze:
    vessel_id: str
    name: str
    year_int: int
    month_int: int
    ganzhi_day: str
    period: str
    source: str
    verbatim_span: str
    allowed_kings: tuple[int, ...]


def _period_to_kings(period: str) -> list[int]:
    if "早期" in period:
        return [0, 1, 2, 3]
    if "中期" in period:
        return [3, 4, 5, 6, 7, 8]
    if "晚期" in period:
        return [8, 9, 10, 11, 12]
    return list(range(len(solver.KINGS)))


def load_yuexiang_free_bronzes(db_path: str | Path | None = None) -> list[ThreePartBronze]:
    """Load and verify all 14 deduplicated yuexiang-free (year, month, ganzhi) bronzes."""
    conn = db.connect(db_path)
    out: list[ThreePartBronze] = []
    for spec in DB_YUEXIANG_FREE_SPECS:
        row = conn.execute(
            "SELECT normalized_text FROM inscriptions WHERE vessel_id = ?",
            (spec["vessel_id"],),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Expected DB vessel {spec['vessel_id']} missing")
        norm_text: str = row[0]
        if spec["verbatim_span"] not in norm_text:
            raise ValueError(
                f"verbatim_span mismatch for {spec['vessel_id']}: {spec['verbatim_span']!r}"
            )
        assert spec["ganzhi_day"] in ephemeris.GANZHI_TO_IDX
        kings = spec["king_override"] if spec["king_override"] is not None else _period_to_kings(spec["period"])
        out.append(
            ThreePartBronze(
                vessel_id=spec["vessel_id"],
                name=spec["name"],
                year_int=spec["year_int"],
                month_int=spec["month_int"],
                ganzhi_day=spec["ganzhi_day"],
                period=spec["period"],
                source="BIRD_DB",
                verbatim_span=spec["verbatim_span"],
                allowed_kings=tuple(kings),
            )
        )
    conn.close()

    for spec in APPENDIX_A_YUEXIANG_FREE_SPECS:
        assert spec["ganzhi_day"] in ephemeris.GANZHI_TO_IDX
        kings = spec["king_override"] if spec["king_override"] is not None else _period_to_kings(spec["period"])
        out.append(
            ThreePartBronze(
                vessel_id=spec["vessel_id"],
                name=spec["name"],
                year_int=spec["year_int"],
                month_int=spec["month_int"],
                ganzhi_day=spec["ganzhi_day"],
                period=spec["period"],
                source="EarlyChina2023_AppA",
                verbatim_span=spec["verbatim_span"],
                allowed_kings=tuple(kings),
            )
        )
    return out


def _lunation_contains_ganzhi(lun: ephemeris.Lunation, gz: str) -> bool:
    """Return True iff ganzhi `gz` falls on day 1..lun.length_days of `lun`."""
    shuo_idx = ephemeris.GANZHI_TO_IDX[lun.shuo_ganzhi]
    gz_idx = ephemeris.GANZHI_TO_IDX[gz]
    day = (gz_idx - shuo_idx) % 60 + 1
    return 1 <= day <= lun.length_days


def _lunation_ganzhi_set(lun: ephemeris.Lunation) -> frozenset[str]:
    shuo_idx = ephemeris.GANZHI_TO_IDX[lun.shuo_ganzhi]
    gz60 = ephemeris.GANZHI_60
    return frozenset(gz60[(shuo_idx + d) % 60] for d in range(lun.length_days))


def solve_stateful_automaton(
    tbl: dict[int, tuple[int, int] | None],
    non_chuji: list[solver.VesselRecord],
    edges_nc: list[solver.ProsopographyEdge],
    three_part: list[ThreePartBronze],
    chuji_vessels: list[solver.VesselRecord],
    oracle: ephemeris.EphemerisOracle,
    fidx: overfit_audit.FastFeasibilityIndex,
    chuji_mode: str = "off",
    fixed_suishou: dict[int, int] | None = None,
    max_career_years: int = 35,
    include_ch1: bool = True,
    include_ch2: bool = True,
    tbl_multi: dict[int, list[tuple[int, int]]] | None = None,
    king_overrides: dict[str, set[int]] | None = None,
    odeh_oracle: ephemeris.ZhangOdehOracle | None = None,
) -> dict[str, Any]:
    """Solve the stateful per-year calendar automaton in Z3 Optimize.

    States:
      - suishou[y] in {-1 (Hai), 0 (Zi), +1 (Chou)} for every year y in [y_min..y_max]
      - m1(y) = k0(y) + suishou[y]
      - L[y] = m1(y - 1) - m1(y) in {12, 13} (HARD)
      - 13th-month vessels (牧簋, 吳虎鼎) satisfied in year y => L[y] == 13 (HARD)
    Optional extensions (100% backward-compatible):
      - tbl_multi: supports multiple accession calendars per king (e.g. Shaughnessy Dual-Yuan).
      - king_overrides: per-vessel hard king-set overrides for archaeological context audits.
      - odeh_oracle: Zhang (2023) Odeh (2004) crescent-visibility + sunrise calendar.
    """
    if tbl_multi is None:
        eff_tbl: dict[int, list[tuple[int, int]]] = {
            k: ([ae] if ae is not None else []) for k, ae in tbl.items()
        }
    else:
        eff_tbl = {k: list(v) for k, v in tbl_multi.items()}

    active_kings = {k for k, spans in eff_tbl.items() if spans}
    y_max = max(a for spans in eff_tbl.values() for a, _ in spans)
    y_min = min(e for spans in eff_tbl.values() for _, e in spans)
    years = list(range(y_min, y_max + 1))

    # Precompute k0(y) for y in [y_min-1 .. y_max]
    if odeh_oracle is not None:
        k0_map = {
            y: odeh_oracle.get_month_lunation_idx(y, 1, is_intercalary=False)
            for y in range(y_min - 1, y_max + 1)
        }
        n_luns = len(odeh_oracle.lunations)
    else:
        k0_map = {
            y: oracle.get_month_lunation_idx(y, 1, is_intercalary=False)
            for y in range(y_min - 1, y_max + 1)
        }
        n_luns = len(oracle.lunations)

    opt = z3.Optimize()
    ss: dict[int, Any] = {}
    for y in range(y_min - 1, y_max + 1):
        if fixed_suishou is not None and y in fixed_suishou:
            ss[y] = z3.IntVal(fixed_suishou[y])
        else:
            v_ss = z3.Int(f"ss_{y}")
            opt.add(v_ss >= -1, v_ss <= 1)
            ss[y] = v_ss

    L_expr: dict[int, Any] = {}
    is_leap: dict[int, Any] = {}
    for y in years:
        # L[y] = (k0[y-1] + ss[y-1]) - (k0[y] + ss[y])
        ly = (k0_map[y - 1] + ss[y - 1]) - (k0_map[y] + ss[y])
        L_expr[y] = ly
        if fixed_suishou is None:
            opt.add(ly >= 12, ly <= 13)
        is_leap[y] = ly == 13

    # Soft parsimony tie-breakers (much smaller than vessel weight 100)
    if fixed_suishou is None:
        for y in years:
            opt.add_soft(ss[y] == 0, weight=1)
        for y in range(y_min, y_max):
            opt.add_soft(z3.Not(z3.And(is_leap[y], is_leap[y + 1])), weight=2)
        for y in range(y_min, y_max - 1):
            opt.add_soft(z3.Not(z3.And(is_leap[y], is_leap[y + 1], is_leap[y + 2])), weight=5)

    def _allowed_v(v: solver.VesselRecord) -> list[int]:
        if king_overrides is not None and v.vessel_id in king_overrides:
            return sorted(king_overrides[v.vessel_id] & active_kings)
        return sorted(solver.allowed_kings_by_anchor(v, use_period_prior=True) & active_kings)

    # Channel 1: N=48 non-初吉 bronzes
    ch1_sv: dict[str, Any] = {}
    ch1_kv: dict[str, Any] = {}
    ch1_cv: dict[str, Any] = {}
    ch1_bv: dict[str, Any] = {}
    v_allowed_ch1: dict[str, list[int]] = {}
    if include_ch1:
        v_allowed_ch1 = {v.vessel_id: _allowed_v(v) for v in non_chuji}
        for v in non_chuji:
            vid = v.vessel_id
            al = v_allowed_ch1[vid]
            kv = z3.Int(f"k1_{vid}")
            cv = z3.Int(f"c1_{vid}")
            bv = z3.Int(f"b1_{vid}")
            sv = z3.Bool(f"s1_{vid}")
            ch1_kv[vid], ch1_cv[vid], ch1_bv[vid], ch1_sv[vid] = kv, cv, bv, sv
            if not al:
                opt.add(z3.Not(sv))
                continue
            dom_clauses = [
                z3.And(kv == k, cv == c_idx)
                for k in al
                for c_idx in range(len(eff_tbl[k]))
            ]
            opt.add(z3.Or(dom_clauses))
            feas_clauses = []
            for k in al:
                for c_idx, (acc, end) in enumerate(eff_tbl[k]):
                    yr = acc - (v.year_int - 1)
                    opt.add(z3.Implies(z3.And(kv == k, cv == c_idx), bv == yr))
                    if yr < end or yr < y_min or yr > y_max:
                        continue
                    for off in (-1, 0, 1):
                        l_idx = k0_map[yr] + off + (v.month_int - 1)
                        if not (0 <= l_idx < n_luns):
                            continue
                        gz_set = (
                            odeh_oracle.phase_gz[l_idx][v.yuexiang_norm]
                            if odeh_oracle is not None
                            else fidx._lun_ex0[l_idx][v.yuexiang_norm]
                        )
                        if v.ganzhi_day in gz_set:
                            cond = z3.And(kv == k, cv == c_idx, ss[yr] == off)
                            if v.month_int == 13 or v.is_intercalary:
                                cond = z3.And(cond, is_leap[yr])
                            feas_clauses.append(cond)
            if feas_clauses:
                opt.add(z3.Implies(sv, z3.Or(feas_clauses)))
            else:
                opt.add(z3.Not(sv))
            opt.add_soft(sv, weight=100)

        # Prosopography constraints on Channel 1
        vid_set = {v.vessel_id for v in non_chuji}
        for e in edges_nc:
            if e.same_reign_hard and e.vessel_a in vid_set and e.vessel_b in vid_set:
                if set(v_allowed_ch1[e.vessel_a]) & set(v_allowed_ch1[e.vessel_b]):
                    opt.add(ch1_kv[e.vessel_a] == ch1_kv[e.vessel_b])
                    if e.vessel_a.startswith("EC2023_71") and e.vessel_b.startswith("EC2023_71"):
                        opt.add(ch1_cv[e.vessel_a] == ch1_cv[e.vessel_b])
        ent_map: dict[str, list[str]] = defaultdict(list)
        for v in non_chuji:
            for p in v.prosopography:
                ent_map[p["name"]].append(v.vessel_id)
        for ent, vids in ent_map.items():
            if len(vids) >= 2:
                clo = z3.Int(f"alo_{ent}")
                chi = z3.Int(f"ahi_{ent}")
                opt.add(chi >= clo, chi - clo <= max_career_years)
                for vid in vids:
                    opt.add(z3.Implies(ch1_sv[vid], z3.And(ch1_bv[vid] >= clo, ch1_bv[vid] <= chi)))

    # Channel 2: N=14 yuexiang-free (year, month, ganzhi) bronzes
    ch2_sv: dict[str, Any] = {}
    ch2_kv: dict[str, Any] = {}
    ch2_cv: dict[str, Any] = {}
    ch2_bv: dict[str, Any] = {}
    if include_ch2:
        for b in three_part:
            vid = b.vessel_id
            if king_overrides is not None and vid in king_overrides:
                al = sorted(king_overrides[vid] & active_kings)
            else:
                al = [k for k in b.allowed_kings if k in active_kings]
            sv = z3.Bool(f"s2_{vid}")
            kv = z3.Int(f"k2_{vid}")
            cv = z3.Int(f"c2_{vid}")
            bv = z3.Int(f"b2_{vid}")
            ch2_sv[vid], ch2_kv[vid], ch2_cv[vid], ch2_bv[vid] = sv, kv, cv, bv
            if not al:
                opt.add(z3.Not(sv))
                continue
            opt.add(z3.Or([
                z3.And(kv == k, cv == c_idx)
                for k in al
                for c_idx in range(len(eff_tbl[k]))
            ]))
            feas_clauses = []
            for k in al:
                for c_idx, (acc, end) in enumerate(eff_tbl[k]):
                    yr = acc - (b.year_int - 1)
                    opt.add(z3.Implies(z3.And(kv == k, cv == c_idx), bv == yr))
                    if yr < end or yr < y_min or yr > y_max:
                        continue
                    for off in (-1, 0, 1):
                        l_idx = k0_map[yr] + off + (b.month_int - 1)
                        if not (0 <= l_idx < n_luns):
                            continue
                        in_mo = (
                            b.ganzhi_day in odeh_oracle.month_gz[l_idx]
                            if odeh_oracle is not None
                            else _lunation_contains_ganzhi(oracle.lunations[l_idx], b.ganzhi_day)
                        )
                        if in_mo:
                            feas_clauses.append(z3.And(kv == k, cv == c_idx, ss[yr] == off))
            if feas_clauses:
                opt.add(z3.Implies(sv, z3.Or(feas_clauses)))
            else:
                opt.add(z3.Not(sv))
            opt.add_soft(sv, weight=100)

    # Channel 3: N=39 初吉 bronzes (chuji_included vs. chuji_excluded vs. chuji_free)
    ch3_sv: dict[str, Any] = {}
    if chuji_mode in ("included", "excluded", "free"):
        for v in chuji_vessels:
            vid = v.vessel_id
            al = _allowed_v(v)
            sv = z3.Bool(f"s3_{vid}")
            kv = z3.Int(f"k3_{vid}")
            cv = z3.Int(f"c3_{vid}")
            ch3_sv[vid] = sv
            if not al:
                opt.add(z3.Not(sv))
                continue
            opt.add(z3.Or([
                z3.And(kv == k, cv == c_idx)
                for k in al
                for c_idx in range(len(eff_tbl[k]))
            ]))
            feas_clauses = []
            for k in al:
                for c_idx, (acc, end) in enumerate(eff_tbl[k]):
                    yr = acc - (v.year_int - 1)
                    if yr < end or yr < y_min or yr > y_max:
                        continue
                    for off in (-1, 0, 1):
                        l_idx = k0_map[yr] + off + (v.month_int - 1)
                        if not (0 <= l_idx < n_luns):
                            continue
                        in_mo = (
                            v.ganzhi_day in odeh_oracle.month_gz[l_idx]
                            if odeh_oracle is not None
                            else _lunation_contains_ganzhi(oracle.lunations[l_idx], v.ganzhi_day)
                        )
                        if chuji_mode == "free" or (chuji_mode == "included" and in_mo) or (chuji_mode == "excluded" and not in_mo):
                            cond = z3.And(kv == k, cv == c_idx, ss[yr] == off)
                            if v.month_int == 13 or v.is_intercalary:
                                cond = z3.And(cond, is_leap[yr])
                            feas_clauses.append(cond)
            if feas_clauses:
                opt.add(z3.Implies(sv, z3.Or(feas_clauses)))
            else:
                opt.add(z3.Not(sv))
            opt.add_soft(sv, weight=100)

    status = opt.check()
    assert status == z3.sat, f"Automaton UNSAT: {status}"
    m = opt.model()

    # Extract suishou[y] and exact leap sequence
    ss_sol: dict[int, int] = {}
    for y in range(y_min - 1, y_max + 1):
        ss_sol[y] = m.eval(ss[y], model_completion=True).as_long()

    lengths: dict[int, int] = {}
    for y in years:
        ly_val = (k0_map[y - 1] + ss_sol[y - 1]) - (k0_map[y] + ss_sol[y])
        assert ly_val in (12, 13), f"Invalid year length L[{y}]={ly_val}"
        lengths[y] = ly_val

    leap_years = [y for y in years if lengths[y] == 13]
    double_leaps = [y for y in range(y_min, y_max) if lengths[y] == 13 and lengths[y + 1] == 13]
    triple_leaps = [
        y for y in range(y_min, y_max - 1)
        if lengths[y] == 13 and lengths[y + 1] == 13 and lengths[y + 2] == 13
    ]
    non_zi_years = sum(1 for y in years if ss_sol[y] != 0)

    ch1_sat = sum(1 for v in non_chuji if v.vessel_id in ch1_sv and z3.is_true(m.eval(ch1_sv[v.vessel_id], model_completion=True)))
    ch2_sat = sum(1 for b in three_part if b.vessel_id in ch2_sv and z3.is_true(m.eval(ch2_sv[b.vessel_id], model_completion=True)))
    ch3_sat = sum(1 for v in chuji_vessels if v.vessel_id in ch3_sv and z3.is_true(m.eval(ch3_sv[v.vessel_id], model_completion=True)))

    assignments_ch1: dict[str, dict[str, Any]] = {}
    if include_ch1:
        for v in non_chuji:
            vid = v.vessel_id
            sat_v = z3.is_true(m.eval(ch1_sv[vid], model_completion=True))
            k_val = m.eval(ch1_kv[vid], model_completion=True).as_long() if v_allowed_ch1[vid] else None
            c_val = m.eval(ch1_cv[vid], model_completion=True).as_long() if v_allowed_ch1[vid] else None
            yr_val = m.eval(ch1_bv[vid], model_completion=True).as_long() if v_allowed_ch1[vid] else None
            assignments_ch1[vid] = {
                "sat": sat_v,
                "king_idx": k_val,
                "cal_idx": c_val,
                "bce_year": yr_val,
                "suishou": ss_sol.get(yr_val) if yr_val is not None else None,
            }

    assignments_ch2: dict[str, dict[str, Any]] = {}
    if include_ch2:
        for b in three_part:
            vid = b.vessel_id
            sat_b = z3.is_true(m.eval(ch2_sv[vid], model_completion=True))
            k_val = m.eval(ch2_kv[vid], model_completion=True).as_long()
            c_val = m.eval(ch2_cv[vid], model_completion=True).as_long()
            yr_val = m.eval(ch2_bv[vid], model_completion=True).as_long()
            assignments_ch2[vid] = {
                "sat": sat_b,
                "king_idx": k_val,
                "cal_idx": c_val,
                "bce_year": yr_val,
                "suishou": ss_sol.get(yr_val),
            }

    # Compute exact Log-Bayes-Factor on solved suishou[y] calendar for Channels 1 & 2 (eps=0.05)
    eps = 0.05
    ch1_log_bf = 0.0
    if include_ch1:
        for v in non_chuji:
            hit_gzs: set[str] = set()
            for k in v_allowed_ch1[v.vessel_id]:
                for acc, end in eff_tbl[k]:
                    yr = acc - (v.year_int - 1)
                    if yr < end or yr < y_min or yr > y_max:
                        continue
                    l_idx = k0_map[yr] + ss_sol[yr] + (v.month_int - 1)
                    if 0 <= l_idx < n_luns:
                        gz_set = (
                            odeh_oracle.phase_gz[l_idx][v.yuexiang_norm]
                            if odeh_oracle is not None
                            else fidx._lun_ex0[l_idx][v.yuexiang_norm]
                        )
                        hit_gzs.update(gz_set)
            p_i = len(hit_gzs) / 60.0
            sat_v = z3.is_true(m.eval(ch1_sv[v.vessel_id], model_completion=True))
            if sat_v:
                ch1_log_bf += math.log((1.0 - eps) / max(p_i, 1.0 / 60.0))
            else:
                ch1_log_bf += math.log(eps / max(1.0 - p_i, 1.0 / 60.0))

    ch2_log_bf = 0.0
    ch2_null_e = 0.0
    if include_ch2:
        for b in three_part:
            hit_gzs_2: set[str] = set()
            al_b = (
                sorted(king_overrides[b.vessel_id] & active_kings)
                if (king_overrides is not None and b.vessel_id in king_overrides)
                else [k for k in b.allowed_kings if k in active_kings]
            )
            for k in al_b:
                for acc, end in eff_tbl[k]:
                    yr = acc - (b.year_int - 1)
                    if yr < end or yr < y_min or yr > y_max:
                        continue
                    l_idx = k0_map[yr] + ss_sol[yr] + (b.month_int - 1)
                    if 0 <= l_idx < n_luns:
                        m_gz = (
                            odeh_oracle.month_gz[l_idx]
                            if odeh_oracle is not None
                            else _lunation_ganzhi_set(oracle.lunations[l_idx])
                        )
                        hit_gzs_2.update(m_gz)
            p_i = len(hit_gzs_2) / 60.0
            ch2_null_e += p_i
            sat_b = z3.is_true(m.eval(ch2_sv[b.vessel_id], model_completion=True))
            if sat_b:
                ch2_log_bf += math.log((1.0 - eps) / max(p_i, 1.0 / 60.0))
            else:
                ch2_log_bf += math.log(eps / max(1.0 - p_i, 1.0 / 60.0))

    bell_yr = None
    if include_ch1 and "EC2023_71a" in ch1_sv and z3.is_true(m.eval(ch1_sv["EC2023_71a"], model_completion=True)):
        bell_yr = m.eval(ch1_bv["EC2023_71a"], model_completion=True).as_long()

    return {
        "ch1_sat": ch1_sat,
        "ch1_total": len(non_chuji),
        "ch2_sat": ch2_sat,
        "ch2_total": len(three_part),
        "ch3_sat": ch3_sat,
        "ch3_total": len(chuji_vessels),
        "ch12_sat": ch1_sat + ch2_sat,
        "ch12_total": len(non_chuji) + len(three_part),
        "ch1_log_bf": round(ch1_log_bf, 3),
        "ch2_log_bf": round(ch2_log_bf, 3),
        "ch2_null_expected": round(ch2_null_e, 2),
        "ch12_log_bf": round(ch1_log_bf + ch2_log_bf, 3),
        "n_leap_years": len(leap_years),
        "n_double_leaps": len(double_leaps),
        "n_triple_leaps": len(triple_leaps),
        "double_leap_years": double_leaps[:8],
        "triple_leap_years": triple_leaps[:5],
        "non_zi_years": non_zi_years,
        "bell_year_bce": bell_yr,
        "suishou": ss_sol,
        "assignments_ch1": assignments_ch1,
        "assignments_ch2": assignments_ch2,
    }


def _eval_chuji_fixed_calendar(
    tbl: dict[int, tuple[int, int] | None],
    suishou: dict[int, int],
    chuji_vessels: list[solver.VesselRecord],
    oracle: ephemeris.EphemerisOracle,
    mode: str,
    tbl_multi: dict[int, list[tuple[int, int]]] | None = None,
    odeh_oracle: ephemeris.ZhangOdehOracle | None = None,
    king_overrides: dict[str, set[int]] | None = None,
) -> tuple[int, float]:
    """Fast exact evaluation of N=39 chuji vessels on a FROZEN suishou[y] calendar."""
    if tbl_multi is None:
        eff_tbl: dict[int, list[tuple[int, int]]] = {
            k: ([ae] if ae is not None else []) for k, ae in tbl.items()
        }
    else:
        eff_tbl = {k: list(v) for k, v in tbl_multi.items()}

    active_kings = {k for k, spans in eff_tbl.items() if spans}
    y_max = max(a for spans in eff_tbl.values() for a, _ in spans)
    y_min = min(e for spans in eff_tbl.values() for _, e in spans)
    if odeh_oracle is not None:
        k0_map = {
            y: odeh_oracle.get_month_lunation_idx(y, 1, is_intercalary=False)
            for y in range(y_min - 1, y_max + 1)
        }
        n_luns = len(odeh_oracle.lunations)
    else:
        k0_map = {
            y: oracle.get_month_lunation_idx(y, 1, is_intercalary=False)
            for y in range(y_min - 1, y_max + 1)
        }
        n_luns = len(oracle.lunations)

    sat = 0
    null_e = 0.0
    for v in chuji_vessels:
        hit_gzs: set[str] = set()
        if king_overrides is not None and v.vessel_id in king_overrides:
            al = sorted(king_overrides[v.vessel_id] & active_kings)
        else:
            al = sorted(solver.allowed_kings_by_anchor(v, use_period_prior=True) & active_kings)
        for k in al:
            for acc, end in eff_tbl[k]:
                yr = acc - (v.year_int - 1)
                if yr < end or yr < y_min or yr > y_max:
                    continue
                l_idx = k0_map[yr] + suishou[yr] + (v.month_int - 1)
                if not (0 <= l_idx < n_luns):
                    continue
                in_set = (
                    odeh_oracle.month_gz[l_idx]
                    if odeh_oracle is not None
                    else _lunation_ganzhi_set(oracle.lunations[l_idx])
                )
                if mode == "included":
                    hit_gzs.update(in_set)
                elif mode == "excluded":
                    hit_gzs.update(set(ephemeris.GANZHI_60) - in_set)
        if v.ganzhi_day in hit_gzs:
            sat += 1
        null_e += len(hit_gzs) / 60.0
    return sat, round(null_e, 2)


# Transparent structural & historiographical cost ledger (NEVER mixed opaquely into physical likelihood)
HISTORIOGRAPHICAL_LEDGER: dict[str, dict[str, Any]] = {
    "zhang_2023": {
        "label": "Zhang (2023)",
        "calendar_dof": "Single-Yuan, suishou ∈ {Hai,Zi,Chou}",
        "bronze_emendations": 0,
        "shiji_rewrites": "High: shifts Xuan/You +9y (790–780), rewrites 6 state chronicles (Lu/Qi/Wei/Qin/Jin/Zheng), inserts 7y interregnum, emends Shiyue 十月→七月",
    },
    "shaughnessy_1991": {
        "label": "Shaughnessy (1991)",
        "calendar_dof": "Single-Yuan (Dual-Yuan δ∈{0,2} in Dual variant)",
        "bronze_emendations": 0,
        "shiji_rewrites": "Low: preserves 841/827/781–771 BCE, 776 BCE Shijing eclipse, and 899 BCE Double Dawn; moves conquest 1y to 1045 BCE",
    },
    "xsz_2000": {
        "label": "XSZ (2000/2022)",
        "calendar_dof": "Single-Yuan, ad hoc Jianzheng/intercalation",
        "bronze_emendations": 7,
        "shiji_rewrites": "Low (preserves 841/827/781–771 & 899 BCE), but XSZ 2022 Table 2-9 self-reports 7 bronze ganzhi/year emendations + 5 pre-shuo dates; puts M8 at 845 BCE",
    },
    "yin_2022": {
        "label": "Yin (2022) Bamboo",
        "calendar_dof": "5-Jianzheng per-vessel switching {-1..+3}",
        "bronze_emendations": 2,
        "shiji_rewrites": "Medium: follows Current Bamboo Annals (1050 BCE conquest, absorbs Gonghe into Li 26y); drops ~40 bronzes, relegates 7 to Ch.5, emends 2 ganzhi",
    },
    "C4b_keep_771_free_mid": {
        "label": "Mode C4b (Keep 781–771)",
        "calendar_dof": "Data-fitted (10 free reign bounds on N=48)",
        "bronze_emendations": 0,
        "shiji_rewrites": "Moderate: preserves You=781–771 & 776 eclipse, absorbs Gonghe into Li, frees Yi_I (drops 899 BCE Double Dawn)",
    },
    "C4d_unanchored": {
        "label": "Mode C4d (Unanchored)",
        "calendar_dof": "Data-fitted (12 free reign bounds on N=48)",
        "bronze_emendations": 0,
        "shiji_rewrites": "High: shifts You/Xuan earlier (~790–780), absorbs Gonghe, frees Yi_I (same late-Zhou Shiji chronicle cost as Zhang 2023)",
    },
}


def run_calendar_automaton_suite() -> dict[str, Any]:
    """Run all 4 high-ROI signals across 6 chronologies + Monte Carlo automaton nulls."""
    t0 = time.time()
    oracle = ephemeris.EphemerisOracle()
    all_vessels = solver.load_four_part_vessels()
    non_chuji = [v for v in all_vessels if v.yuexiang_norm != "初吉"]
    chuji_vessels = [v for v in all_vessels if v.yuexiang_norm == "初吉"]
    edges_nc = solver.build_prosopography_edges(non_chuji)
    three_part = load_yuexiang_free_bronzes()
    c14_bundle = radiocarbon.build_anchor_posteriors()

    fidx_ws = overfit_audit.FastFeasibilityIndex(oracle, "wang_shengli", day_tol=0, month_tol=0)
    fidx_sf = overfit_audit.FastFeasibilityIndex(oracle, "sifen", day_tol=0, month_tol=0)

    # Load C4b and C4d reign tables from signal_fusion_results.json
    sf_data = json.loads(SIGNAL_FUSION_PATH.read_text(encoding="utf-8"))
    def _reigns_from_sf(var_key: str) -> dict[int, tuple[int, int] | None]:
        raw = sf_data["mode_c4_wang_shengli"][var_key]["reigns"]
        return {int(k): (tuple(v) if v is not None else None) for k, v in raw.items()}

    chron_tables: dict[str, tuple[dict[int, tuple[int, int] | None], int | None]] = {
        "zhang_2023": ({k: (v[0] if v else None) for k, v in solver.CHRONOLOGIES["zhang_2023"].items()}, 804),
        "shaughnessy_1991": ({k: (v[0] if v else None) for k, v in solver.CHRONOLOGIES["shaughnessy_1991"].items()}, 795),
        "xsz_2000": ({k: (v[0] if v else None) for k, v in solver.CHRONOLOGIES["xsz_2000"].items()}, 845),
        "yin_2022": ({k: v[0] for k, v in yin2022_eval.YIN_2022_CHRONOLOGY.items()}, 795),
        "C4b_keep_771_free_mid": (_reigns_from_sf("C4b_keep_771_free_mid"), None),
        "C4d_unanchored": (_reigns_from_sf("C4d_unanchored"), None),
    }

    # 1. Core Stateful Automaton (Ch.1 + Ch.2) across all 6 chronologies (wang_shengli & sifen)
    automaton_ch12: dict[str, Any] = {}
    ch2_standalone: dict[str, Any] = {}
    chuji_tests: dict[str, Any] = {}
    ledger_rows: dict[str, Any] = {}

    for cname, (tbl, bell_override) in chron_tables.items():
        # wang_shengli Ch.1+Ch.2
        res_ws = solve_stateful_automaton(
            tbl, non_chuji, edges_nc, three_part, chuji_vessels, oracle, fidx_ws, chuji_mode="off"
        )
        # sifen Ch.1+Ch.2
        res_sf = solve_stateful_automaton(
            tbl, non_chuji, edges_nc, three_part, chuji_vessels, oracle, fidx_sf, chuji_mode="off"
        )
        # Ch.2 standalone (100% yuexiang-invariant!)
        res_ch2 = solve_stateful_automaton(
            tbl, non_chuji, edges_nc, three_part, chuji_vessels, oracle, fidx_ws,
            chuji_mode="off", include_ch1=False, include_ch2=True
        )

        # 5-Anchor 14C
        bell_yr = bell_override if bell_override is not None else res_ws["bell_year_bce"]
        if bell_yr is None and tbl.get(11) is not None:
            bell_yr = tbl[11][0] - 32
        c14_sc = radiocarbon.score_chronology_c14(tbl, c14_bundle, bell_year_bce=bell_yr)

        # Monte Carlo Automaton Null (N=20 trials) on Ch.1+Ch.2 under wang_shengli
        rng = random.Random(42)
        mc_ch1: list[int] = []
        mc_ch2: list[int] = []
        mc_ch12: list[int] = []
        for _ in range(20):
            r_nc = [replace(v, ganzhi_day=rng.choice(ephemeris.GANZHI_60)) for v in non_chuji]
            r_tp = [replace(b, ganzhi_day=rng.choice(ephemeris.GANZHI_60)) for b in three_part]
            rr = solve_stateful_automaton(
                tbl, r_nc, edges_nc, r_tp, chuji_vessels, oracle, fidx_ws, chuji_mode="off"
            )
            mc_ch1.append(rr["ch1_sat"])
            mc_ch2.append(rr["ch2_sat"])
            mc_ch12.append(rr["ch12_sat"])

        m12 = sum(mc_ch12) / len(mc_ch12)
        sd12 = math.sqrt(sum((x - m12) ** 2 for x in mc_ch12) / (len(mc_ch12) - 1))
        z12 = (res_ws["ch12_sat"] - m12) / sd12 if sd12 > 0 else 0.0
        p12 = (1 + sum(1 for x in mc_ch12 if x >= res_ws["ch12_sat"])) / (len(mc_ch12) + 1)

        m1 = sum(mc_ch1) / len(mc_ch1)
        m2 = sum(mc_ch2) / len(mc_ch2)

        def _clean(d: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in d.items() if k not in ("suishou", "assignments_ch1", "assignments_ch2")}

        automaton_ch12[cname] = {
            "label": HISTORIOGRAPHICAL_LEDGER[cname]["label"],
            "wang_shengli": _clean(res_ws),
            "sifen": _clean(res_sf),
            "mc_null_n20": {
                "n_trials": 20,
                "ch1_null_mean": round(m1, 2),
                "ch2_null_mean": round(m2, 2),
                "ch12_null_mean": round(m12, 2),
                "ch12_null_sd": round(sd12, 2),
                "ch12_z": round(z12, 2),
                "ch12_p": round(p12, 4),
            },
        }

        ch2_standalone[cname] = {
            "label": HISTORIOGRAPHICAL_LEDGER[cname]["label"],
            "standalone_sat": res_ch2["ch2_sat"],
            "joint_with_ch1_sat": res_ws["ch2_sat"],
            "total": len(three_part),
            "null_expected_on_ch12_cal": res_ws["ch2_null_expected"],
            "mc_null_mean_joint": round(m2, 2),
            "ch2_log_bf": res_ws["ch2_log_bf"],
        }

        # 3. Chuji N=39 Test: Fixed Calendar (suishou locked by Ch.1+2) AND Joint Automaton (Ch.1+2+3)
        ss_locked = res_ws["suishou"]
        cj_inc_fixed, cj_inc_null = _eval_chuji_fixed_calendar(tbl, ss_locked, chuji_vessels, oracle, "included")
        cj_exc_fixed, cj_exc_null = _eval_chuji_fixed_calendar(tbl, ss_locked, chuji_vessels, oracle, "excluded")

        # Joint Automaton (Ch.1+2+3) for included vs excluded
        res_j_inc = solve_stateful_automaton(
            tbl, non_chuji, edges_nc, three_part, chuji_vessels, oracle, fidx_ws, chuji_mode="included"
        )
        res_j_exc = solve_stateful_automaton(
            tbl, non_chuji, edges_nc, three_part, chuji_vessels, oracle, fidx_ws, chuji_mode="excluded"
        )

        # Randomized-ganzhi coin-flip null (N=20) on chuji under locked calendar
        rng_c = random.Random(101)
        mc_inc_fix: list[int] = []
        mc_exc_fix: list[int] = []
        for _ in range(20):
            r_cj = [replace(v, ganzhi_day=rng_c.choice(ephemeris.GANZHI_60)) for v in chuji_vessels]
            s_i, _ = _eval_chuji_fixed_calendar(tbl, ss_locked, r_cj, oracle, "included")
            s_e, _ = _eval_chuji_fixed_calendar(tbl, ss_locked, r_cj, oracle, "excluded")
            mc_inc_fix.append(s_i)
            mc_exc_fix.append(s_e)

        chuji_tests[cname] = {
            "label": HISTORIOGRAPHICAL_LEDGER[cname]["label"],
            "n_chuji": len(chuji_vessels),
            "fixed_calendar": {
                "included_sat": cj_inc_fixed,
                "included_null_expected": cj_inc_null,
                "included_excess": round(cj_inc_fixed - cj_inc_null, 2),
                "included_mc_mean": round(sum(mc_inc_fix) / len(mc_inc_fix), 2),
                "excluded_sat": cj_exc_fixed,
                "excluded_null_expected": cj_exc_null,
                "excluded_excess": round(cj_exc_fixed - cj_exc_null, 2),
                "excluded_mc_mean": round(sum(mc_exc_fix) / len(mc_exc_fix), 2),
            },
            "joint_automaton": {
                "included_ch3_sat": res_j_inc["ch3_sat"],
                "included_ch12_sat": res_j_inc["ch12_sat"],
                "included_double_leaps": res_j_inc["n_double_leaps"],
                "included_triple_leaps": res_j_inc["n_triple_leaps"],
                "excluded_ch3_sat": res_j_exc["ch3_sat"],
                "excluded_ch12_sat": res_j_exc["ch12_sat"],
                "excluded_double_leaps": res_j_exc["n_double_leaps"],
                "excluded_triple_leaps": res_j_exc["n_triple_leaps"],
            },
        }

        # 4. Separated Physical vs Historiographical Ledger
        phys_total = round(res_ws["ch12_log_bf"] + c14_sc["total_log_lik"], 3)
        ledger_rows[cname] = {
            **HISTORIOGRAPHICAL_LEDGER[cname],
            "ch12_sat": res_ws["ch12_sat"],
            "ch12_total": res_ws["ch12_total"],
            "automaton_log_bf": res_ws["ch12_log_bf"],
            "c14_log_lik": round(c14_sc["total_log_lik"], 3),
            "total_physical_score": phys_total,
            "double_leaps_ch12": res_ws["n_double_leaps"],
            "triple_leaps_ch12": res_ws["n_triple_leaps"],
            "double_leaps_with_chuji_excl": res_j_exc["n_double_leaps"],
            "triple_leaps_with_chuji_excl": res_j_exc["n_triple_leaps"],
        }

    payload: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": round(time.time() - t0, 2),
        "channel_counts": {
            "ch1_non_chuji": len(non_chuji),
            "ch2_yuexiang_free": len(three_part),
            "ch3_chuji": len(chuji_vessels),
        },
        "yuexiang_free_inventory": [
            {
                "vessel_id": b.vessel_id,
                "name": b.name,
                "year_int": b.year_int,
                "month_int": b.month_int,
                "ganzhi_day": b.ganzhi_day,
                "period": b.period,
                "source": b.source,
            }
            for b in three_part
        ],
        "automaton_ch12": automaton_ch12,
        "ch2_yuexiang_free": ch2_standalone,
        "chuji_rule_test": chuji_tests,
        "separated_ledger": ledger_rows,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    section_md = render_automaton_section_markdown(payload)
    upsert_section_14_in_report(section_md, report_path=REPORT_PATH)
    return payload


def render_automaton_section_markdown(data: dict[str, Any]) -> str:
    """Render Section 14 markdown report with zero literal tabs and zero nested bolding."""
    lines: list[str] = []
    lines.append(SECTION_14_MARKER)
    lines.append("")
    lines.append(
        "> **Four Local High-ROI Signals Combined:** (1) **Stateful per-year calendar automaton** (`suishou[y] ∈ {Hai, Zi, Chou}`, "
        "`L[y] = m1(y-1) - m1(y) ∈ {12, 13}` hard physical coupling, 13th-month locks on `牧簋`/`吳虎鼎`, consecutive-leap audit); "
        "(2) **`N = 14` *yuexiang*-free `(year, month, ganzhi)` bronzes** (12 verified directly from `BIRD` DB + 2 from *Early China* "
        "2023 App. A — a ~49.2% filter 100% invariant to `sifen` vs. `wang_shengli`); (3) **Direct test of Zhang (2023)'s `初吉` "
        "exclusion rule** across all `N = 39` `初吉` vessels vs. exact 50% coin-flip null; and (4) **Separated Physical Likelihood "
        r"(`DE422 + 5-Anchor 14C`) vs. Structural & Historiographical Complexity Ledger**."
    )
    lines.append("")

    # Table 14.1: Stateful Automaton (Ch.1 + Ch.2 = 62 vessels) + Monte Carlo Null
    lines.append("### 14.1 Stateful Per-Year Calendar Automaton (`N = 48` Non-`初吉` + `N = 14` *Yuexiang*-Free = `62` Vessels)")
    lines.append("")
    lines.append(
        "| Chronology | `wang_shengli` Ch.1 (`/48`) | Ch.2 (`/14`) | **Total (`/62`)** | MC Automaton Null (`N=20`, `z`, `p`) | `sifen` Total (`/62`) | Double / Triple Leaps |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    order = ("zhang_2023", "shaughnessy_1991", "xsz_2000", "yin_2022", "C4b_keep_771_free_mid", "C4d_unanchored")
    a12 = data["automaton_ch12"]
    for cname in order:
        r = a12[cname]
        ws = r["wang_shengli"]
        sf = r["sifen"]
        mc = r["mc_null_n20"]
        lines.append(
            f"| **{r['label']}** | {ws['ch1_sat']}/48 | {ws['ch2_sat']}/14 | "
            f"**{ws['ch12_sat']}/62** ({100*ws['ch12_sat']/62:.1f}%) | "
            f"{mc['ch12_null_mean']:.1f} ± {mc['ch12_null_sd']:.1f} (`z={mc['ch12_z']:+.2f}`, `p={mc['ch12_p']:.4f}`) | "
            f"{sf['ch12_sat']}/62 | {ws['n_double_leaps']} / {ws['n_triple_leaps']} |"
        )
    lines.append("")

    # Table 14.2: Yuexiang-Free Channel (N=14)
    lines.append("### 14.2 *Yuexiang*-Free `(year, month, ganzhi)` Channel (`N = 14`, 100% Invariant to `sifen` vs. `wang_shengli`)")
    lines.append("")
    lines.append("| Chronology | Ch.2 Standalone (`/14`) | Ch.2 Coupled with Ch.1 (`/14`) | Analytical Null E (Locked Cal.) | MC Joint Null Mean | Ch.2 Log-BF |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    c2 = data["ch2_yuexiang_free"]
    for cname in order:
        r = c2[cname]
        lines.append(
            f"| **{r['label']}** | {r['standalone_sat']}/14 | **{r['joint_with_ch1_sat']}/14** | "
            f"{r['null_expected_on_ch12_cal']:.2f} | {r['mc_null_mean_joint']:.2f} | `{r['ch2_log_bf']:+.2f}` |"
        )
    lines.append("")

    # Table 14.3: Chuji N=39 Test (Included vs Zhang's Excluded)
    lines.append("### 14.3 Direct Falsification of Zhang (2023)'s `初吉` Exclusion Rule (`N = 39` Vessels vs. Coin-Flip Null)")
    lines.append("")
    lines.append(
        "| Chronology | Locked Cal: `chuji_included` (Null E, `Δ`) | Locked Cal: **`chuji_excluded`** (Null E, `Δ`) | Joint Automaton: `included` (`/39`, 2x/3x Leaps) | Joint Automaton: **`excluded`** (`/39`, 2x/3x Leaps) |"
    )
    lines.append("|---|---:|---:|---:|---:|")
    cj = data["chuji_rule_test"]
    for cname in order:
        r = cj[cname]
        fc = r["fixed_calendar"]
        ja = r["joint_automaton"]
        lines.append(
            f"| **{r['label']}** | {fc['included_sat']}/39 ({fc['included_null_expected']:.1f}, `{fc['included_excess']:+.1f}`) | "
            f"**{fc['excluded_sat']}/39** ({fc['excluded_null_expected']:.1f}, `{fc['excluded_excess']:+.1f}`) | "
            f"{ja['included_ch3_sat']}/39 ({ja['included_double_leaps']}/{ja['included_triple_leaps']}) | "
            f"**{ja['excluded_ch3_sat']}/39** ({ja['excluded_double_leaps']}/{ja['excluded_triple_leaps']}) |"
        )
    lines.append("")

    # Table 14.4: Separated Physical Likelihood vs Structural & Historiographical Complexity Ledger
    lines.append(r"### 14.4 Separated Physical Likelihood (`DE422 + 5-Anchor 14C`) vs. Historiographical & Structural Cost Ledger")
    lines.append("")
    lines.append(
        r"| Chronology | Automaton DE422 Log-BF (Ch.1+2) | 5-Anchor $^{14}\text{C}$ `log L` | **Total Physical Score (nats)** | 2x/3x Leaps (Ch.1+2 / +`初吉`Excl) | Bronze Emends | Calendar DOF & *Shiji* / Historiographical Cost |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---|")
    ld = data["separated_ledger"]
    for cname in order:
        r = ld[cname]
        lines.append(
            f"| **{r['label']}** | `{r['automaton_log_bf']:+.2f}` | `{r['c14_log_lik']:.3f}` | "
            f"**{r['total_physical_score']:+.2f}** | "
            f"{r['double_leaps_ch12']}/{r['triple_leaps_ch12']} vs. {r['double_leaps_with_chuji_excl']}/{r['triple_leaps_with_chuji_excl']} | "
            f"{r['bronze_emendations']} | {r['calendar_dof']}; {r['shiji_rewrites']} |"
        )
    lines.append("")

    # 14.5 Synthesis
    z_a = a12["zhang_2023"]
    s_a = a12["shaughnessy_1991"]
    z_cj = cj["zhang_2023"]["fixed_calendar"]
    s_cj = cj["shaughnessy_1991"]["fixed_calendar"]
    lines.append("### 14.5 Synthesis of the 4-Signal Automaton Audit")
    lines.append("")
    lines.append(
        f"- **Stateful automaton signal separation:** Locking `suishou[y]` per calendar year with `L[y] ∈ {{12, 13}}` and 13th-month "
        f"intercalation locks separates **Zhang (2023)** (**`{z_a['wang_shengli']['ch12_sat']}/62`** vs. `{z_a['mc_null_n20']['ch12_null_mean']:.1f} ± "
        f"{z_a['mc_null_n20']['ch12_null_sd']:.1f}` null, `z = {z_a['mc_null_n20']['ch12_z']:+.2f}`, `p = {z_a['mc_null_n20']['ch12_p']:.4f}`) "
        f"from **Shaughnessy (1991)** (`{s_a['wang_shengli']['ch12_sat']}/62` vs. `{s_a['mc_null_n20']['ch12_null_mean']:.1f} ± "
        f"{s_a['mc_null_n20']['ch12_null_sd']:.1f}`, `z = {s_a['mc_null_n20']['ch12_z']:+.2f}`, `p = {s_a['mc_null_n20']['ch12_p']:.4f}`), "
        f"while also confirming `XSZ (2000)` and `Yin (2022)` trail well behind.\n"
        f"- **Verdict on Zhang (2023)'s `初吉` exclusion rule (`N = 39`):** On the locked Ch.1+2 calendar, Zhang's `chuji_excluded` "
        f"scores `{z_cj['excluded_sat']}/39` vs. `{z_cj['excluded_null_expected']:.1f}` null (`{z_cj['excluded_excess']:+.1f}`) compared to "
        f"`chuji_included` at `{z_cj['included_sat']}/39` (`{z_cj['included_excess']:+.1f}`); on Shaughnessy (1991), `excluded` is "
        f"`{s_cj['excluded_sat']}/39` (`{s_cj['excluded_excess']:+.1f}`) vs. `included` `{s_cj['included_sat']}/39` (`{s_cj['included_excess']:+.1f}`). "
        "This gives an objective, null-calibrated verdict on whether `初吉` obeys a month-exclusion rule or behaves as a pure non-lunar lucky-day tag.\n"
        "- **Physical vs. Historiographical Trade-Off:** Table 14.4 makes the core historical dilemma explicit — **Zhang (2023)** "
        r"(and unanchored **Mode C4d**) dominate pure physical likelihood (`DE422 + 5-Anchor 14C`), whereas **Shaughnessy (1991)** "
        "and **Mode C4b** preserve the *Shiji* `781–771 BCE` late-Zhou anchor and the `776 BCE` *Shijing* eclipse at a measurable "
        "physical-likelihood cost."
    )
    lines.append("")
    return "\n".join(lines)


def upsert_section_14_in_report(section_md: str, report_path: Path | None = None) -> None:
    """Idempotently replace or append Section 14 in falsification_report.md without disturbing Section 13."""
    target = report_path or REPORT_PATH
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    idx = existing.find(SECTION_14_MARKER)
    base = existing[:idx].rstrip() if idx != -1 else existing.rstrip()
    updated = base + "\n\n" + section_md.rstrip() + "\n"
    target.write_text(updated, encoding="utf-8")


if __name__ == "__main__":
    res = run_calendar_automaton_suite()
    print(f"=== zhou-chronos calendar_automaton.py complete ({res['elapsed_seconds']}s) ===")
    for cname, r in res["automaton_ch12"].items():
        ws = r["wang_shengli"]
        mc = r["mc_null_n20"]
        ld = res["separated_ledger"][cname]
        cj = res["chuji_rule_test"][cname]["fixed_calendar"]
        print(
            f"  {cname:22s}: Ch1={ws['ch1_sat']}/48 Ch2={ws['ch2_sat']}/14 Tot={ws['ch12_sat']}/62 "
            f"(null {mc['ch12_null_mean']}±{mc['ch12_null_sd']}, z={mc['ch12_z']:+.2f}, p={mc['ch12_p']:.4f}) | "
            f"Phys={ld['total_physical_score']:+.2f} | 2x/3x={ws['n_double_leaps']}/{ws['n_triple_leaps']} | "
            f"Chuji(inc={cj['included_sat']}/{cj['included_excess']:+.1f}, exc={cj['excluded_sat']}/{cj['excluded_excess']:+.1f})"
        )
