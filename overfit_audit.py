"""Overfitting & Generalization Audit for zhou-chronos (exp/v0.3-c14-bayesian).

Quantitatively separates true historical/astronomical signal from solver capacity via:
  1. Test 1 — Monte Carlo Random-Ganzhi Null Distribution:
     - Mode A (N=50), Mode B (N=50), Mode C1 & C2 (N=20) with exact empirical p-values & z-scores.
  2. Test 2 — Cluster-Grouped Out-of-Sample Cross-Validation (Zero Leakage):
     - Split A: BIRD-56 Train -> EarlyChina2023-31 Test (full 31 + strictly cluster-disjoint subset).
     - Split B: 5-Fold Cluster-Grouped CV across all 87 vessels.
  3. Test 3 — Reign-Consistent Jianzheng Regularization Audit:
     - Strict Jianzi (offset=0) vs. Reign-Locked Jianzheng (one offset_k in {-1,0,+1} per king)
       vs. Per-Vessel Free month_tol=±1.

Persists structured output to `data/overfit_audit_results.json` and renders Section 10 into
`falsification_report.md` idempotently.
"""

from __future__ import annotations

import json
import math
import random
import sqlite3
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import z3

import db
import ephemeris
import solver

BASE_DIR = Path(__file__).resolve().parent
AUDIT_JSON_PATH = BASE_DIR / "data" / "overfit_audit_results.json"
REPORT_PATH = BASE_DIR / "falsification_report.md"

YUEXIANG_TERMS = ("初吉", "既生霸", "既望", "既死霸")
SECTION_10_MARKER = "## 10. Overfitting & Generalization Audit"


# ---------------------------------------------------------------------------
# 1. Exact Fast Feasibility Index
# ---------------------------------------------------------------------------

class FastFeasibilityIndex:
    """Exact precomputed lookup table for ephemeris.EphemerisOracle.check_date_feasibility.

    Maps `(bce_year, month_int, is_intercalary, yuexiang_norm)` -> `(feasible_gz_set, exact0_gz_set)`
    and also per-single-offset `(bce_year, month_int, is_intercalary, yuexiang_norm, mo_offset)`.
    """

    def __init__(
        self,
        oracle: ephemeris.EphemerisOracle,
        yuexiang_model: str,
        day_tol: int = 1,
        month_tol: int = 1,
        year_min: int = 770,
        year_max: int = 1060,
    ):
        self.yuexiang_model = yuexiang_model
        self.day_tol = day_tol
        self.month_tol = month_tol
        self.year_min = year_min
        self.year_max = year_max

        # Precompute per-lunation feasible & exact0 ganzhi sets
        n_luns = len(oracle.lunations)
        lun_feas: list[dict[str, frozenset[str]]] = [{} for _ in range(n_luns)]
        lun_ex0: list[dict[str, frozenset[str]]] = [{} for _ in range(n_luns)]

        gz60 = ephemeris.GANZHI_60
        for k, lun in enumerate(oracle.lunations):
            wang_day = lun.wang_jdn - lun.shuo_jdn + 1
            for yx in YUEXIANG_TERMS:
                valid_days, _, is_cyclic = ephemeris.get_yuexiang_days(
                    yx, yuexiang_model, lun.length_days, wang_day
                )
                valid_jdns = [lun.shuo_jdn + (d - 1) for d in sorted(valid_days)]
                if is_cyclic:
                    valid_jdns.append(lun.shuo_jdn - 1)
                    valid_jdns.append(lun.shuo_jdn + lun.length_days)
                    if 2 in valid_days:
                        valid_jdns.append(lun.shuo_jdn + lun.length_days + 1)

                ex0_set: set[str] = set()
                feas_set: set[str] = set()
                for vj in valid_jdns:
                    ex0_set.add(gz60[(vj + 49) % 60])
                    for dt in range(-day_tol, day_tol + 1):
                        feas_set.add(gz60[(vj + dt + 49) % 60])
                lun_ex0[k][yx] = frozenset(ex0_set)
                lun_feas[k][yx] = frozenset(feas_set)

        self._lun_feas = lun_feas
        self._lun_ex0 = lun_ex0
        self._k0_cache: dict[tuple[int, int, bool], int] = {}
        self._feas_cache: dict[tuple[int, int, bool, str], frozenset[str]] = {}
        self._ex0_cache: dict[tuple[int, int, bool, str], frozenset[str]] = {}

        for yr in range(year_min, year_max + 1):
            for mo in range(1, 14):
                for inter in (False, True):
                    k0 = oracle.get_month_lunation_idx(yr, mo, is_intercalary=inter)
                    self._k0_cache[(yr, mo, inter)] = k0
                    for yx in YUEXIANG_TERMS:
                        f_union: set[str] = set()
                        e_union: set[str] = set()
                        for off in range(-month_tol, month_tol + 1):
                            k = k0 + off
                            if 0 <= k < n_luns:
                                f_union.update(lun_feas[k][yx])
                                e_union.update(lun_ex0[k][yx])
                        self._feas_cache[(yr, mo, inter, yx)] = frozenset(f_union)
                        self._ex0_cache[(yr, mo, inter, yx)] = frozenset(e_union)

    def is_feasible(self, bce_year: int, month_int: int, is_intercalary: bool, yuexiang_norm: str, ganzhi_day: str) -> bool:
        s = self._feas_cache.get((bce_year, month_int, is_intercalary, yuexiang_norm))
        return (ganzhi_day in s) if s is not None else False

    def is_exact0(self, bce_year: int, month_int: int, is_intercalary: bool, yuexiang_norm: str, ganzhi_day: str) -> bool:
        s = self._ex0_cache.get((bce_year, month_int, is_intercalary, yuexiang_norm))
        return (ganzhi_day in s) if s is not None else False

    def is_feasible_at_offset(
        self,
        bce_year: int,
        month_int: int,
        is_intercalary: bool,
        yuexiang_norm: str,
        ganzhi_day: str,
        mo_offset: int,
    ) -> bool:
        k0 = self._k0_cache.get((bce_year, month_int, is_intercalary))
        if k0 is None:
            return False
        k = k0 + mo_offset
        if 0 <= k < len(self._lun_feas):
            return ganzhi_day in self._lun_feas[k][yuexiang_norm]
        return False

    def vessel_year_sets(self, vessels: list[solver.VesselRecord]) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
        feas_map: dict[str, set[int]] = {}
        ex0_map: dict[str, set[int]] = {}
        for v in vessels:
            fs: set[int] = set()
            es: set[int] = set()
            mo, inter, yx, gz = v.month_int, v.is_intercalary, v.yuexiang_norm, v.ganzhi_day
            for yr in range(self.year_min, self.year_max + 1):
                if gz in self._feas_cache[(yr, mo, inter, yx)]:
                    fs.add(yr)
                    if gz in self._ex0_cache[(yr, mo, inter, yx)]:
                        es.add(yr)
            feas_map[v.vessel_id] = fs
            ex0_map[v.vessel_id] = es
        return feas_map, ex0_map


def verify_exact_equivalence(
    oracle: ephemeris.EphemerisOracle,
    vessels: list[solver.VesselRecord],
    yuexiang_model: str,
    day_tol: int = 1,
    month_tol: int = 1,
    sample_years: tuple[int, ...] = (1046, 995, 956, 917, 899, 841, 827, 795, 776),
) -> tuple[int, int]:
    """Assert 100% equivalence between FastFeasibilityIndex and EphemerisOracle.check_date_feasibility."""
    fidx = FastFeasibilityIndex(oracle, yuexiang_model, day_tol=day_tol, month_tol=month_tol)
    checked = 0
    mismatches = 0
    for v in vessels:
        for yr in sample_years:
            ref = oracle.check_date_feasibility(
                yr, v.month_int, v.is_intercalary, v.yuexiang_norm, v.ganzhi_day,
                model=yuexiang_model, day_tol=day_tol, month_tol=month_tol,
            )
            f_ok = fidx.is_feasible(yr, v.month_int, v.is_intercalary, v.yuexiang_norm, v.ganzhi_day)
            e_ok = fidx.is_exact0(yr, v.month_int, v.is_intercalary, v.yuexiang_norm, v.ganzhi_day)
            checked += 1
            if f_ok != ref.feasible or e_ok != (ref.best_delta_days == 0):
                mismatches += 1
    return checked, mismatches


# ---------------------------------------------------------------------------
# 2. Fast Exact Z3 Career-Span Scorer & Fast Mode C Optimizer
# ---------------------------------------------------------------------------

def _chronology_to_cal_map(ch_name: str) -> dict[int, list[tuple[int, int]]]:
    return solver.CHRONOLOGIES[ch_name]


def _single_table_to_cal_map(tbl: dict[int, tuple[int, int] | None]) -> dict[int, list[tuple[int, int]]]:
    return {k: ([ae] if ae is not None else []) for k, ae in tbl.items()}


def score_table_career_fast(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    cal_map: dict[int, list[tuple[int, int]]],
    fidx: FastFeasibilityIndex,
    max_career_years: int = 35,
    feas_sets: dict[str, set[int]] | None = None,
    ex0_sets: dict[str, set[int]] | None = None,
) -> tuple[int, int]:
    """Exact Z3 career-span MaxSAT score (satisfied_vessels, exact0_vessels) for any king table."""
    if not vessels:
        return (0, 0)
    if feas_sets is None or ex0_sets is None:
        feas_sets, ex0_sets = fidx.vessel_year_sets(vessels)

    active_kings = {k for k, cals in cal_map.items() if cals}
    v_ids = {v.vessel_id for v in vessels}

    # Precompute feasible (king, bce_year) options per vessel
    v_allowed_opts: dict[str, list[tuple[int, int, bool, bool]]] = {}
    for v in vessels:
        allowed_k = sorted(solver.allowed_kings_by_anchor(v, use_period_prior=True) & active_kings)
        opts: list[tuple[int, int, bool, bool]] = []
        fs = feas_sets[v.vessel_id]
        es = ex0_sets[v.vessel_id]
        for k in allowed_k:
            for a, e in cal_map[k]:
                y = a - (v.year_int - 1)
                if y >= e:
                    opts.append((k, y, y in fs, y in es))
        v_allowed_opts[v.vessel_id] = opts

    # Fast path if no edges or shared entities among this subset: direct greedy count
    ent_to_vids: dict[str, list[str]] = defaultdict(list)
    for v in vessels:
        for p in v.prosopography:
            ent_to_vids[p["name"]].append(v.vessel_id)
    shared_ents = [(ent, vids) for ent, vids in ent_to_vids.items() if len(vids) >= 2]
    hard_edges = [e for e in edges if e.same_reign_hard and e.vessel_a in v_ids and e.vessel_b in v_ids]

    if not shared_ents and not hard_edges:
        sat_cnt = 0
        ex0_cnt = 0
        for v in vessels:
            opts = v_allowed_opts[v.vessel_id]
            if any(ok for _, _, ok, _ in opts):
                sat_cnt += 1
            if any(ex for _, _, _, ex in opts):
                ex0_cnt += 1
        return (sat_cnt, ex0_cnt)

    opt = z3.Optimize()
    kv = {v.vessel_id: z3.Int(f"fk_{v.vessel_id}") for v in vessels}
    bv = {v.vessel_id: z3.Int(f"fb_{v.vessel_id}") for v in vessels}
    sv = {v.vessel_id: z3.Bool(f"fs_{v.vessel_id}") for v in vessels}

    for v in vessels:
        opts = v_allowed_opts[v.vessel_id]
        feas_opts = [(k, y) for k, y, ok, _ in opts if ok]
        if feas_opts:
            opt.add(
                z3.Implies(
                    sv[v.vessel_id],
                    z3.Or([z3.And(kv[v.vessel_id] == k, bv[v.vessel_id] == y) for k, y in feas_opts]),
                )
            )
        else:
            opt.add(z3.Not(sv[v.vessel_id]))
        opt.add_soft(sv[v.vessel_id], weight=1)

    for e in hard_edges:
        opt.add(z3.Implies(z3.And(sv[e.vessel_a], sv[e.vessel_b]), kv[e.vessel_a] == kv[e.vessel_b]))

    for ent, vids in shared_ents:
        clo = z3.Int(f"flo_{ent}")
        chi = z3.Int(f"fhi_{ent}")
        opt.add(chi >= clo, chi - clo <= max_career_years)
        for vid in vids:
            opt.add(z3.Implies(sv[vid], z3.And(bv[vid] >= clo, bv[vid] <= chi)))

    if opt.check() != z3.sat:
        return (0, 0)
    m = opt.model()
    sat_cnt = 0
    ex0_cnt = 0
    for v in vessels:
        if z3.is_true(m.eval(sv[v.vessel_id], model_completion=True)):
            sat_cnt += 1
            y = m.eval(bv[v.vessel_id], model_completion=True).as_long()
            if y in ex0_sets[v.vessel_id]:
                ex0_cnt += 1
    return (sat_cnt, ex0_cnt)


def fit_mode_c_fast(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    fidx: FastFeasibilityIndex,
    variant: str = "C2_unanchored",
    max_career_years: int = 35,
    n_restarts: int = 4,
    seed: int = 42,
) -> tuple[int, dict[int, tuple[int, int] | None]]:
    """Fast exact-Z3-verified Mode C optimizer mirroring solver.solve_mode_c (~0.2s per call)."""
    feas_sets, ex0_sets = fidx.vessel_year_sets(vessels)
    is_shiji_anchored = variant in ("C1_shiji_anchored", "C3_shiji_anchored")

    reign_bounds: dict[int, tuple[int, int]] = {
        0: (2, 10),
        1: (15, 38),
        2: (15, 32),
        3: (15, 35),
        4: (25, 55),
        5: (15, 30),
        6: (8, 28),
        7: (1, 15),
        8: (4, 18),
        9: (14, 40),
        10: (14, 14),
        11: (43, 46),
        12: (11, 11),
    }

    active_kings = list(range(len(solver.KINGS))) if is_shiji_anchored else [k for k in range(len(solver.KINGS)) if k != 10]
    active_set = set(active_kings)
    fixed_kings = {10, 11, 12} if is_shiji_anchored else set()
    fixed_acc = {6: 899, 10: 841, 11: 827, 12: 781} if is_shiji_anchored else {}
    v_allowed = {v.vessel_id: sorted(solver.allowed_kings_by_anchor(v, use_period_prior=True) & active_set) for v in vessels}

    def is_valid_table(tbl: dict[int, tuple[int, int] | None]) -> bool:
        for k in active_kings:
            ae = tbl.get(k)
            if ae is None:
                return False
            a, e = ae
            lo_l, hi_l = reign_bounds[k]
            if not (lo_l <= (a - e + 1) <= hi_l):
                return False
            if k in fixed_acc and a != fixed_acc[k]:
                return False
        if is_shiji_anchored:
            if tbl[12] != (781, 771) or tbl[11] != (827, 782) or tbl[10] != (841, 828):
                return False
            if not (1030 <= tbl[0][0] <= 1050):
                return False
        else:
            if not (771 <= tbl[12][1] <= 781) or not (1035 <= tbl[0][0] <= 1055):
                return False
        for i in range(len(active_kings) - 1):
            k1, k2 = active_kings[i], active_kings[i + 1]
            if not (0 <= tbl[k1][1] - tbl[k2][0] <= 1):
                return False
        return True

    def fast_ub(tbl: dict[int, tuple[int, int] | None]) -> tuple[int, int]:
        sat_ub = 0
        ex0_ub = 0
        for v in vessels:
            ok_any = False
            ok_ex0 = False
            fs = feas_sets[v.vessel_id]
            es = ex0_sets[v.vessel_id]
            for k in v_allowed[v.vessel_id]:
                a, e = tbl[k]
                y = a - (v.year_int - 1)
                if y >= e and y in fs:
                    ok_any = True
                    if y in es:
                        ok_ex0 = True
                        break
            if ok_any:
                sat_ub += 1
            if ok_ex0:
                ex0_ub += 1
        return (sat_ub, ex0_ub)

    def from_ch(ch_name: str) -> dict[int, tuple[int, int] | None]:
        t: dict[int, tuple[int, int] | None] = {}
        for k in range(len(solver.KINGS)):
            if k not in active_set:
                t[k] = None
            else:
                cals = solver.CHRONOLOGIES[ch_name][k]
                t[k] = cals[0] if cals else None
        return t

    seeds: list[dict[int, tuple[int, int] | None]] = []
    if is_shiji_anchored:
        for ch_name in ("xsz_2000", "shaughnessy_1991"):
            t = from_ch(ch_name)
            if is_valid_table(t):
                seeds.append(t)
    else:
        t_z = from_ch("zhang_2023")
        if is_valid_table(t_z):
            seeds.append(t_z)
        for ch_name in ("xsz_2000", "shaughnessy_1991"):
            t = from_ch(ch_name)
            t[9] = (solver.CHRONOLOGIES[ch_name][9][0][0], 828)
            t[10] = None
            if is_valid_table(t):
                seeds.append(t)

    rng = random.Random(seed)
    base_seeds = list(seeds)
    for _ in range(n_restarts):
        t = dict(rng.choice(base_seeds))
        for _step in range(10):
            i = rng.randrange(len(active_kings) - 1)
            k1, k2 = active_kings[i], active_kings[i + 1]
            if k2 in fixed_acc or k1 in fixed_kings or k2 in fixed_kings:
                continue
            d = rng.choice([-3, -2, -1, 1, 2, 3])
            cand = dict(t)
            cand[k1] = (t[k1][0], t[k1][1] + d)
            cand[k2] = (t[k2][0] + d, t[k2][1])
            if is_valid_table(cand):
                t = cand
        seeds.append(t)

    seed_pool = sorted(((fast_ub(t), t) for t in seeds), key=lambda x: x[0], reverse=True)
    cands: list[dict[int, tuple[int, int] | None]] = [t for _, t in seed_pool[:3]]

    for _, start_tbl in seed_pool[:3]:
        cur_tbl = dict(start_tbl)
        cur_ub = fast_ub(cur_tbl)
        for _pass in range(3):
            improved = False
            for i in range(len(active_kings) - 1):
                k1, k2 = active_kings[i], active_kings[i + 1]
                if k2 in fixed_acc or k1 in fixed_kings or k2 in fixed_kings:
                    continue
                for d in range(-8, 9):
                    if d == 0:
                        continue
                    cand = dict(cur_tbl)
                    cand[k1] = (cur_tbl[k1][0], cur_tbl[k1][1] + d)
                    cand[k2] = (cur_tbl[k2][0] + d, cur_tbl[k2][1])
                    if not is_valid_table(cand):
                        continue
                    ub = fast_ub(cand)
                    if ub > cur_ub:
                        cur_tbl, cur_ub = cand, ub
                        improved = True
            for d in range(-6, 7):
                if d == 0:
                    continue
                cand = dict(cur_tbl)
                cand[0] = (cur_tbl[0][0] + d, cur_tbl[0][1])
                if not is_valid_table(cand):
                    continue
                ub = fast_ub(cand)
                if ub > cur_ub:
                    cur_tbl, cur_ub = cand, ub
                    improved = True
            if not is_shiji_anchored:
                for d in range(-6, 7):
                    if d == 0:
                        continue
                    cand = dict(cur_tbl)
                    cand[9] = (cur_tbl[9][0], cur_tbl[9][1] + d)
                    cand[11] = (cur_tbl[11][0] + d, cur_tbl[11][1] + d)
                    cand[12] = (cur_tbl[12][0] + d, cur_tbl[12][1] + d)
                    if not is_valid_table(cand):
                        continue
                    ub = fast_ub(cand)
                    if ub > cur_ub:
                        cur_tbl, cur_ub = cand, ub
                        improved = True
            if not improved:
                break
        cands.append(cur_tbl)

    unique_cands: list[dict[int, tuple[int, int] | None]] = []
    seen_keys: set[tuple[Any, ...]] = set()
    for t in sorted(cands, key=fast_ub, reverse=True):
        key = tuple(t.get(k) for k in range(len(solver.KINGS)))
        if key not in seen_keys:
            seen_keys.add(key)
            unique_cands.append(t)

    best_sat, best_ex0, best_tbl = -1, -1, unique_cands[0]
    for t in unique_cands[:4]:
        ub_sat, _ = fast_ub(t)
        if ub_sat < best_sat:
            continue
        sat, ex0 = score_table_career_fast(
            vessels, edges, _single_table_to_cal_map(t), fidx,
            max_career_years=max_career_years, feas_sets=feas_sets, ex0_sets=ex0_sets,
        )
        if (sat, ex0) > (best_sat, best_ex0):
            best_sat, best_ex0, best_tbl = sat, ex0, t
    return best_sat, best_tbl


# ---------------------------------------------------------------------------
# 3. Test 1 — Monte Carlo Random-Ganzhi Null Distribution
# ---------------------------------------------------------------------------

def make_null_vessels(vessels: list[solver.VesselRecord], rng: random.Random) -> list[solver.VesselRecord]:
    """Replace ganzhi_day with uniform random GANZHI_60 per unique event_key."""
    event_gz: dict[str, str] = {}
    out: list[solver.VesselRecord] = []
    for v in vessels:
        if v.event_key not in event_gz:
            event_gz[v.event_key] = rng.choice(ephemeris.GANZHI_60)
        out.append(replace(v, ganzhi_day=event_gz[v.event_key]))
    return out


def _summarize_null(real_val: float, null_vals: list[float]) -> dict[str, Any]:
    arr = np.asarray(null_vals, dtype=np.float64)
    mean = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
    excess = float(real_val) - mean
    z = (excess / sd) if sd > 1e-9 else (10.0 if excess > 0 else (-10.0 if excess < 0 else 0.0))
    p = (1.0 + float(np.sum(arr >= real_val - 1e-12))) / float(len(arr) + 1)
    return {
        "real": round(float(real_val), 4),
        "null_mean": round(mean, 2),
        "null_sd": round(sd, 2),
        "excess": round(excess, 2),
        "z_score": round(z, 2),
        "p_value": round(p, 4),
        "n_trials": len(null_vals),
    }


def _mode_b_fast(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    fidx: FastFeasibilityIndex,
) -> tuple[int, int, int, int]:
    """Fast exact Mode B (pairs_compat, pairs_total, clusters_compat, clusters_total)."""
    v_map = {v.vessel_id: v for v in vessels}
    feas_sets, _ = fidx.vessel_year_sets(vessels)

    def has_common_acc(vids: list[str]) -> bool:
        # Intersect shifted feasible accession years across vids
        common: set[int] | None = None
        for vid in vids:
            v = v_map[vid]
            shift = v.year_int - 1
            accs = {y + shift for y in feas_sets[vid] if 771 <= y + shift <= 1055}
            if common is None:
                common = accs
            else:
                common &= accs
            if not common:
                return False
        return bool(common)

    pairs_tot = 0
    pairs_ok = 0
    for e in edges:
        va, vb = v_map[e.vessel_a], v_map[e.vessel_b]
        if va.event_key == vb.event_key:
            continue
        pairs_tot += 1
        if has_common_acc([e.vessel_a, e.vessel_b]):
            pairs_ok += 1

    adj: dict[str, set[str]] = defaultdict(set)
    for e in edges:
        adj[e.vessel_a].add(e.vessel_b)
        adj[e.vessel_b].add(e.vessel_a)

    visited: set[str] = set()
    cl_tot = 0
    cl_ok = 0
    for vid in sorted(adj.keys(), key=solver.vessel_sort_key):
        if vid in visited:
            continue
        comp: list[str] = []
        q = [vid]
        visited.add(vid)
        while q:
            cur = q.pop(0)
            comp.append(cur)
            for nxt in sorted(adj[cur], key=solver.vessel_sort_key):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        rep_by_ev: dict[str, str] = {}
        for c_vid in sorted(comp, key=solver.vessel_sort_key):
            ek = v_map[c_vid].event_key
            if ek not in rep_by_ev:
                rep_by_ev[ek] = c_vid
        rep_vids = list(rep_by_ev.values())
        if len(rep_vids) < 2:
            continue
        cl_tot += 1
        if has_common_acc(rep_vids):
            cl_ok += 1

    return pairs_ok, pairs_tot, cl_ok, cl_tot


def run_monte_carlo_null(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    fidx_map: dict[str, FastFeasibilityIndex],
    n_mode_ab: int = 50,
    n_mode_c: int = 20,
    seed: int = 2026,
) -> dict[str, Any]:
    """Run Test 1: Monte Carlo Random-Ganzhi Null across Mode A, Mode B, Mode C1, Mode C2."""
    rng = random.Random(seed)
    null_worlds_ab = [make_null_vessels(vessels, rng) for _ in range(n_mode_ab)]
    null_worlds_c = null_worlds_ab[:n_mode_c]

    # Mode A Null
    mode_a_null: dict[str, dict[str, Any]] = {}
    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        cal_map = _chronology_to_cal_map(ch)
        for yx in ("sifen", "dingdian", "chuji_free", "wang_shengli"):
            fidx = fidx_map[yx]
            real_sat, _ = score_table_career_fast(vessels, edges, cal_map, fidx)
            null_sats = [score_table_career_fast(nw, edges, cal_map, fidx)[0] for nw in null_worlds_ab]
            mode_a_null[f"{ch}__{yx}"] = _summarize_null(float(real_sat), [float(x) for x in null_sats])

    # Mode B Null
    mode_b_null: dict[str, dict[str, Any]] = {}
    for yx in ("sifen", "dingdian", "chuji_free", "wang_shengli"):
        fidx = fidx_map[yx]
        rp_ok, rp_tot, rc_ok, rc_tot = _mode_b_fast(vessels, edges, fidx)
        np_ok_list: list[float] = []
        nc_ok_list: list[float] = []
        for nw in null_worlds_ab:
            p_ok, _, c_ok, _ = _mode_b_fast(nw, edges, fidx)
            np_ok_list.append(float(p_ok))
            nc_ok_list.append(float(c_ok))
        mode_b_null[yx] = {
            "pairs_total": rp_tot,
            "clusters_total": rc_tot,
            "pairs": _summarize_null(float(rp_ok), np_ok_list),
            "clusters": _summarize_null(float(rc_ok), nc_ok_list),
        }

    # Mode C1 & C2 Null
    mode_c_null: dict[str, dict[str, Any]] = {}
    for var in ("C1_shiji_anchored", "C2_unanchored"):
        for yx in ("sifen", "wang_shengli"):
            fidx = fidx_map[yx]
            real_sat, _ = fit_mode_c_fast(vessels, edges, fidx, variant=var, seed=42)
            null_sats = [
                float(fit_mode_c_fast(nw, edges, fidx, variant=var, seed=100 + i)[0])
                for i, nw in enumerate(null_worlds_c)
            ]
            mode_c_null[f"{var}__{yx}"] = _summarize_null(float(real_sat), null_sats)

    return {
        "mode_a_null": mode_a_null,
        "mode_b_null": mode_b_null,
        "mode_c_null": mode_c_null,
    }


# ---------------------------------------------------------------------------
# 4. Test 2 — Cluster-Grouped Out-of-Sample Cross-Validation
# ---------------------------------------------------------------------------

def partition_cluster_folds(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    k_folds: int = 5,
) -> list[list[solver.VesselRecord]]:
    """Greedily partition connected prosopography + duplicate-event components into k balanced folds."""
    adj: dict[str, set[str]] = defaultdict(set)
    for e in edges:
        adj[e.vessel_a].add(e.vessel_b)
        adj[e.vessel_b].add(e.vessel_a)
    # Also connect duplicate events so identical dated events never split across train/test
    by_ev: dict[str, list[str]] = defaultdict(list)
    for v in vessels:
        by_ev[v.event_key].append(v.vessel_id)
    for vids in by_ev.values():
        for i in range(len(vids) - 1):
            adj[vids[i]].add(vids[i + 1])
            adj[vids[i + 1]].add(vids[i])

    v_map = {v.vessel_id: v for v in vessels}
    visited: set[str] = set()
    components: list[list[solver.VesselRecord]] = []
    for v in sorted(vessels, key=lambda x: solver.vessel_sort_key(x.vessel_id)):
        if v.vessel_id in visited:
            continue
        comp: list[solver.VesselRecord] = []
        q = [v.vessel_id]
        visited.add(v.vessel_id)
        while q:
            cur = q.pop(0)
            comp.append(v_map[cur])
            for nxt in sorted(adj[cur], key=solver.vessel_sort_key):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        components.append(comp)

    # Sort largest components first and greedily assign to smallest fold
    components.sort(key=lambda c: (-len(c), solver.vessel_sort_key(c[0].vessel_id)))
    folds: list[list[solver.VesselRecord]] = [[] for _ in range(k_folds)]
    for comp in components:
        smallest_idx = min(range(k_folds), key=lambda idx: len(folds[idx]))
        folds[smallest_idx].extend(comp)
    return folds


def run_out_of_sample_cv(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    fidx_map: dict[str, FastFeasibilityIndex],
    seed: int = 2026,
) -> dict[str, Any]:
    """Run Test 2: Split A (BIRD-56 -> EarlyChina2023-31) and Split B (5-Fold Cluster-Grouped CV)."""
    rng = random.Random(seed + 777)

    # --- Split A: BIRD-56 Train -> EarlyChina2023-31 Test ---
    bird_train = [v for v in vessels if v.source_corpus == "BIRD"]
    supp_test = [v for v in vessels if v.source_corpus != "BIRD"]
    bird_ents = {p["name"] for v in bird_train for p in v.prosopography}
    supp_disjoint = [v for v in supp_test if not ({p["name"] for p in v.prosopography} & bird_ents)]

    split_a: dict[str, Any] = {
        "n_train_bird": len(bird_train),
        "n_test_supp_all": len(supp_test),
        "n_test_supp_disjoint": len(supp_disjoint),
        "models": {},
    }

    # Null baseline on supp_test & supp_disjoint
    null_supp_worlds = [make_null_vessels(supp_test, rng) for _ in range(50)]
    disj_ids = {v.vessel_id for v in supp_disjoint}

    for yx in ("sifen", "wang_shengli"):
        fidx = fidx_map[yx]
        ymod: dict[str, Any] = {}
        # Fixed published benchmarks
        for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
            cal_map = _chronology_to_cal_map(ch)
            tr_sat, _ = score_table_career_fast(bird_train, edges, cal_map, fidx)
            te_all, _ = score_table_career_fast(supp_test, edges, cal_map, fidx)
            te_disj, _ = score_table_career_fast(supp_disjoint, edges, cal_map, fidx)
            ymod[ch] = {
                "train_sat": tr_sat,
                "train_pct": round(100.0 * tr_sat / len(bird_train), 1),
                "test_all_sat": te_all,
                "test_all_pct": round(100.0 * te_all / len(supp_test), 1),
                "test_disj_sat": te_disj,
                "test_disj_pct": round(100.0 * te_disj / len(supp_disjoint), 1),
                "overfit_gap_pct": round(100.0 * tr_sat / len(bird_train) - 100.0 * te_all / len(supp_test), 1),
            }
        # Mode C1 & C2 trained ONLY on BIRD-56
        for var in ("C1_shiji_anchored", "C2_unanchored"):
            tr_sat, tbl = fit_mode_c_fast(bird_train, edges, fidx, variant=var, seed=42)
            cal_map = _single_table_to_cal_map(tbl)
            te_all, _ = score_table_career_fast(supp_test, edges, cal_map, fidx)
            te_disj, _ = score_table_career_fast(supp_disjoint, edges, cal_map, fidx)
            ymod[var] = {
                "train_sat": tr_sat,
                "train_pct": round(100.0 * tr_sat / len(bird_train), 1),
                "test_all_sat": te_all,
                "test_all_pct": round(100.0 * te_all / len(supp_test), 1),
                "test_disj_sat": te_disj,
                "test_disj_pct": round(100.0 * te_disj / len(supp_disjoint), 1),
                "overfit_gap_pct": round(100.0 * tr_sat / len(bird_train) - 100.0 * te_all / len(supp_test), 1),
            }
        # Random-Ganzhi null mean on supp_test under XSZ (representative fixed table)
        xsz_cal = _chronology_to_cal_map("xsz_2000")
        null_all = [score_table_career_fast(nw, edges, xsz_cal, fidx)[0] for nw in null_supp_worlds]
        null_disj = [
            score_table_career_fast([v for v in nw if v.vessel_id in disj_ids], edges, xsz_cal, fidx)[0]
            for nw in null_supp_worlds
        ]
        ymod["random_null_mean"] = {
            "test_all_sat": round(float(np.mean(null_all)), 1),
            "test_all_pct": round(100.0 * float(np.mean(null_all)) / len(supp_test), 1),
            "test_disj_sat": round(float(np.mean(null_disj)), 1),
            "test_disj_pct": round(100.0 * float(np.mean(null_disj)) / len(supp_disjoint), 1),
        }
        split_a["models"][yx] = ymod

    # --- Split B: 5-Fold Cluster-Grouped CV ---
    folds = partition_cluster_folds(vessels, edges, k_folds=5)
    # Verify zero shared entities across folds
    fold_ents = [{p["name"] for v in f for p in v.prosopography} for f in folds]
    entity_leakage = sum(
        len(fold_ents[i] & fold_ents[j])
        for i in range(len(folds))
        for j in range(i + 1, len(folds))
    )

    split_b: dict[str, Any] = {
        "k_folds": len(folds),
        "fold_sizes": [len(f) for f in folds],
        "entity_leakage_across_folds": entity_leakage,
        "models": {},
    }

    for yx in ("sifen", "wang_shengli"):
        fidx = fidx_map[yx]
        ymod_b: dict[str, Any] = {}
        # Fixed published tables (evaluated per-fold and summed so comparisons are apples-to-apples)
        for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
            cal_map = _chronology_to_cal_map(ch)
            tot_sat = sum(score_table_career_fast(f, edges, cal_map, fidx)[0] for f in folds)
            ymod_b[ch] = {
                "mean_train_pct": round(100.0 * tot_sat / len(vessels), 1),
                "oos_test_sat": tot_sat,
                "oos_test_pct": round(100.0 * tot_sat / len(vessels), 1),
                "overfit_gap_pct": 0.0,
            }
        # Mode C1 & C2 5-fold CV
        for var in ("C1_shiji_anchored", "C2_unanchored"):
            train_pcts: list[float] = []
            oos_sat_total = 0
            fold_details: list[dict[str, Any]] = []
            for f_idx, test_fold in enumerate(folds):
                train_fold = [v for j, f in enumerate(folds) if j != f_idx for v in f]
                tr_sat, tbl = fit_mode_c_fast(train_fold, edges, fidx, variant=var, seed=42 + f_idx)
                te_sat, _ = score_table_career_fast(test_fold, edges, _single_table_to_cal_map(tbl), fidx)
                tr_pct = 100.0 * tr_sat / len(train_fold)
                train_pcts.append(tr_pct)
                oos_sat_total += te_sat
                fold_details.append(
                    {
                        "fold": f_idx,
                        "train_sat": tr_sat,
                        "train_n": len(train_fold),
                        "test_sat": te_sat,
                        "test_n": len(test_fold),
                    }
                )
            mean_tr = float(np.mean(train_pcts))
            oos_pct = 100.0 * oos_sat_total / len(vessels)
            ymod_b[var] = {
                "mean_train_pct": round(mean_tr, 1),
                "oos_test_sat": oos_sat_total,
                "oos_test_pct": round(oos_pct, 1),
                "overfit_gap_pct": round(mean_tr - oos_pct, 1),
                "folds": fold_details,
            }
        split_b["models"][yx] = ymod_b

    return {"split_a_bird_to_supp": split_a, "split_b_5fold_cv": split_b}


# ---------------------------------------------------------------------------
# 5. Test 3 — Reign-Consistent Jianzheng Regularization Audit
# ---------------------------------------------------------------------------

def score_reign_locked_jianzheng(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    cal_map: dict[int, list[tuple[int, int]]],
    fidx: FastFeasibilityIndex,
    max_career_years: int = 35,
) -> tuple[int, dict[int, int]]:
    """Exact Z3 career-span MaxSAT where each king k shares ONE fixed Jianzheng offset_k in {-1, 0, +1}."""
    active_kings = sorted(k for k, cals in cal_map.items() if cals)
    active_set = set(active_kings)

    opt = z3.Optimize()
    kv = {v.vessel_id: z3.Int(f"jk_{v.vessel_id}") for v in vessels}
    bv = {v.vessel_id: z3.Int(f"jb_{v.vessel_id}") for v in vessels}
    sv = {v.vessel_id: z3.Bool(f"js_{v.vessel_id}") for v in vessels}
    k_off = {k: z3.Int(f"joff_{k}") for k in active_kings}
    for k in active_kings:
        opt.add(k_off[k] >= -1, k_off[k] <= 1)

    for v in vessels:
        allowed_k = sorted(solver.allowed_kings_by_anchor(v, use_period_prior=True) & active_set)
        clauses = []
        for k in allowed_k:
            for a, e in cal_map[k]:
                y = a - (v.year_int - 1)
                if y < e:
                    continue
                for off in (-1, 0, 1):
                    if fidx.is_feasible_at_offset(y, v.month_int, v.is_intercalary, v.yuexiang_norm, v.ganzhi_day, off):
                        clauses.append(z3.And(kv[v.vessel_id] == k, bv[v.vessel_id] == y, k_off[k] == off))
        if clauses:
            opt.add(z3.Implies(sv[v.vessel_id], z3.Or(clauses)))
        else:
            opt.add(z3.Not(sv[v.vessel_id]))
        opt.add_soft(sv[v.vessel_id], weight=1)

    v_ids = {v.vessel_id for v in vessels}
    for e in edges:
        if e.same_reign_hard and e.vessel_a in v_ids and e.vessel_b in v_ids:
            opt.add(z3.Implies(z3.And(sv[e.vessel_a], sv[e.vessel_b]), kv[e.vessel_a] == kv[e.vessel_b]))

    ent_to_vids: dict[str, list[str]] = defaultdict(list)
    for v in vessels:
        for p in v.prosopography:
            ent_to_vids[p["name"]].append(v.vessel_id)
    for ent, vids in ent_to_vids.items():
        if len(vids) < 2:
            continue
        clo = z3.Int(f"jlo_{ent}")
        chi = z3.Int(f"jhi_{ent}")
        opt.add(chi >= clo, chi - clo <= max_career_years)
        for vid in vids:
            opt.add(z3.Implies(sv[vid], z3.And(bv[vid] >= clo, bv[vid] <= chi)))

    if opt.check() != z3.sat:
        return (0, {})
    m = opt.model()
    sat_cnt = sum(1 for v in vessels if z3.is_true(m.eval(sv[v.vessel_id], model_completion=True)))
    chosen_offs = {k: m.eval(k_off[k], model_completion=True).as_long() for k in active_kings}
    return (sat_cnt, chosen_offs)


def _load_synthesized_cal_map(variant: str, yuexiang_model: str, db_path: Path = db.DEFAULT_DB_PATH) -> dict[int, list[tuple[int, int]]] | None:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT reigns_json FROM chronology_synthesis WHERE variant=? AND yuexiang_model=? ORDER BY id DESC LIMIT 1",
            (variant, yuexiang_model),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    reigns = json.loads(row[0])
    cal_map: dict[int, list[tuple[int, int]]] = {}
    for r in reigns:
        k = int(r["king_idx"])
        if r["acc_bce"] is not None:
            cal_map[k] = [(int(r["acc_bce"]), int(r["end_bce"]))]
        else:
            cal_map[k] = []
    return cal_map


def run_jianzheng_regularization_audit(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    oracle: ephemeris.EphemerisOracle,
    fidx_map: dict[str, FastFeasibilityIndex],
) -> list[dict[str, Any]]:
    """Run Test 3: Strict offset=0 vs. Reign-Locked offset_k vs. Per-Vessel Free ±1m."""
    rows: list[dict[str, Any]] = []
    for yx in ("sifen", "wang_shengli"):
        fidx_m1 = fidx_map[yx]
        fidx_m0 = FastFeasibilityIndex(oracle, yx, day_tol=1, month_tol=0)

        targets: list[tuple[str, str, dict[int, list[tuple[int, int]]]]] = [
            ("xsz_2000", solver.CHRONOLOGY_LABELS["xsz_2000"], _chronology_to_cal_map("xsz_2000")),
            ("shaughnessy_1991", solver.CHRONOLOGY_LABELS["shaughnessy_1991"], _chronology_to_cal_map("shaughnessy_1991")),
            ("shaughnessy_dual", solver.CHRONOLOGY_LABELS["shaughnessy_dual"], _chronology_to_cal_map("shaughnessy_dual")),
            ("zhang_2023", solver.CHRONOLOGY_LABELS["zhang_2023"], _chronology_to_cal_map("zhang_2023")),
        ]
        for var, lbl in (
            ("C1_shiji_anchored", "Mode C1 (Shiji-Anchored)"),
            ("C2_unanchored", "Mode C2 (Unanchored)"),
        ):
            cm = _load_synthesized_cal_map(var, yx)
            if cm is not None:
                targets.append((var, lbl, cm))

        for key, label, cal_map in targets:
            strict0, _ = score_table_career_fast(vessels, edges, cal_map, fidx_m0)
            reign_locked, offs = score_reign_locked_jianzheng(vessels, edges, cal_map, fidx_m1)
            free_m1, _ = score_table_career_fast(vessels, edges, cal_map, fidx_m1)
            rows.append(
                {
                    "yuexiang_model": yx,
                    "model_key": key,
                    "label": label,
                    "total": len(vessels),
                    "strict_jianzi_m0": strict0,
                    "reign_locked_m1": reign_locked,
                    "per_vessel_free_m1": free_m1,
                    "free_vs_locked_slack": free_m1 - reign_locked,
                    "reign_offsets": offs,
                }
            )
    return rows


# ---------------------------------------------------------------------------
# 6. Markdown Renderer & Pipeline Runner
# ---------------------------------------------------------------------------

def render_overfit_section_markdown(audit: dict[str, Any]) -> list[str]:
    """Render Section 10: Overfitting & Generalization Audit."""
    mc = audit["monte_carlo_null"]
    cv = audit["out_of_sample_cv"]
    jz = audit["jianzheng_regularization"]
    total_n = audit["meta"]["total_vessels"]

    lines: list[str] = []
    lines.append(f"{SECTION_10_MARKER} (Monte Carlo Null, Cluster-Grouped CV & *Jianzheng* Regularization)")
    lines.append("")
    lines.append(
        "> Deterministic statistical audit (`seed = 2026`, exact Z3 career-span MaxSAT) separating genuine "
        "astronomical/chronological signal from optimizer capacity and per-vessel calendar slack."
    )
    lines.append("")

    # 10.1 Monte Carlo Random-Ganzhi Null
    lines.append("### 10.1 Test 1 — Monte Carlo Random-Ganzhi Null Distribution")
    lines.append("")
    lines.append(
        "Keeping exact vessel years, months, *yuexiang* terms, period priors, and prosopography edges fixed, "
        "we randomize `ganzhi_day` uniformly in `1..60` per unique event (`N = 50` trials for Mode A/B; `N = 20` for Mode C1/C2)."
    )
    lines.append("")
    lines.append("**Mode A & Mode C (`wang_shengli` vs. `sifen`, Career-Span `≤ 35y`, `±1d/±1m`):**")
    lines.append("")
    lines.append("| Model | *Yuexiang* | Real SAT | Null Mean ± SD | Excess Over Null | z-score | Empirical p-value |")
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    mode_a_labels = {
        "xsz_2000": "XSZ (2000)",
        "shaughnessy_1991": "Shaughnessy (1991)",
        "shaughnessy_dual": "Shaughnessy (Dual)",
        "zhang_2023": "Zhang (2023)",
    }
    for yx in ("wang_shengli", "sifen"):
        for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
            d = mc["mode_a_null"][f"{ch}__{yx}"]
            lines.append(
                f"| {mode_a_labels[ch]} | `{yx}` | {int(d['real'])}/{total_n} ({100*d['real']/total_n:.1f}%) | "
                f"{d['null_mean']:.1f} ± {d['null_sd']:.1f} | {d['excess']:+.1f} | {d['z_score']:+.2f} | {d['p_value']:.4f} |"
            )
        for var, vlbl in (("C1_shiji_anchored", "Mode C1 (Shiji-Anchored)"), ("C2_unanchored", "Mode C2 (Unanchored)")):
            d = mc["mode_c_null"][f"{var}__{yx}"]
            lines.append(
                f"| **{vlbl}** | `{yx}` | **{int(d['real'])}/{total_n} ({100*d['real']/total_n:.1f}%)** | "
                f"{d['null_mean']:.1f} ± {d['null_sd']:.1f} | **{d['excess']:+.1f}** | **{d['z_score']:+.2f}** | **{d['p_value']:.4f}** |"
            )
    lines.append("")

    lines.append("**Mode B Model-Free Compatibility Null (`N = 50` random-ganzhi worlds):**")
    lines.append("")
    lines.append("| *Yuexiang* Model | Real Pairs | Null Pairs (Mean ± SD) | Pairs p-value | Real Clusters | Null Clusters (Mean ± SD) | Clusters p-value |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for yx in ("dingdian", "sifen", "chuji_free", "wang_shengli"):
        b = mc["mode_b_null"][yx]
        p, c = b["pairs"], b["clusters"]
        lines.append(
            f"| `{yx}` | {int(p['real'])}/{b['pairs_total']} | {p['null_mean']:.1f} ± {p['null_sd']:.1f} | {p['p_value']:.4f} | "
            f"{int(c['real'])}/{b['clusters_total']} | {c['null_mean']:.1f} ± {c['null_sd']:.1f} | {c['p_value']:.4f} |"
        )
    lines.append("")

    # 10.2 Out-of-Sample Cross-Validation
    sa = cv["split_a_bird_to_supp"]
    sb = cv["split_b_5fold_cv"]
    lines.append("### 10.2 Test 2 — Cluster-Grouped Out-of-Sample Cross-Validation (Zero Leakage)")
    lines.append("")
    lines.append(
        f"**Split A — Corpus Hold-Out:** Train strictly on `BIRD` (`{sa['n_train_bird']}` vessels), freeze king table, "
        f"test on held-out `EarlyChina2023_AppA` (`{sa['n_test_supp_all']}` vessels; `{sa['n_test_supp_disjoint']}` strictly cluster-disjoint)."
    )
    lines.append("")
    lines.append("| *Yuexiang* | Model | BIRD-56 Train | Supp-31 Test (All) | Supp Test (Disjoint) | Train→Test Gap |")
    lines.append("|---|---|---:|---:|---:|---:|")
    row_order = [
        ("xsz_2000", "XSZ (2000)"),
        ("shaughnessy_1991", "Shaughnessy (1991)"),
        ("shaughnessy_dual", "Shaughnessy (Dual)"),
        ("zhang_2023", "Zhang (2023, in-sample ref)"),
        ("C1_shiji_anchored", "Mode C1 (Trained on BIRD-56)"),
        ("C2_unanchored", "Mode C2 (Trained on BIRD-56)"),
    ]
    for yx in ("wang_shengli", "sifen"):
        ym = sa["models"][yx]
        for key, lbl in row_order:
            r = ym[key]
            lines.append(
                f"| `{yx}` | {lbl} | {r['train_sat']}/{sa['n_train_bird']} ({r['train_pct']:.1f}%) | "
                f"{r['test_all_sat']}/{sa['n_test_supp_all']} ({r['test_all_pct']:.1f}%) | "
                f"{r['test_disj_sat']}/{sa['n_test_supp_disjoint']} ({r['test_disj_pct']:.1f}%) | {r['overfit_gap_pct']:+.1f}% |"
            )
        rn = ym["random_null_mean"]
        lines.append(
            f"| `{yx}` | *Random-Ganzhi Null (XSZ)* | — | {rn['test_all_sat']:.1f}/{sa['n_test_supp_all']} ({rn['test_all_pct']:.1f}%) | "
            f"{rn['test_disj_sat']:.1f}/{sa['n_test_supp_disjoint']} ({rn['test_disj_pct']:.1f}%) | — |"
        )
    lines.append("")

    lines.append(
        f"**Split B — 5-Fold Cluster-Grouped CV** (`fold sizes = {sb['fold_sizes']}`, "
        f"`shared prosopography leakage across folds = {sb['entity_leakage_across_folds']}`):"
    )
    lines.append("")
    lines.append("| *Yuexiang* | Model | Mean Train SAT | Out-of-Sample Test SAT (All 87) | Overfitting Gap (Train − OOS) |")
    lines.append("|---|---|---:|---:|---:|")
    for yx in ("wang_shengli", "sifen"):
        ym = sb["models"][yx]
        for key, lbl in (
            ("xsz_2000", "XSZ (2000, fixed)"),
            ("shaughnessy_1991", "Shaughnessy (1991, fixed)"),
            ("shaughnessy_dual", "Shaughnessy (Dual, fixed)"),
            ("zhang_2023", "Zhang (2023, fixed/in-sample)"),
            ("C1_shiji_anchored", "**Mode C1 (5-Fold OOS)**"),
            ("C2_unanchored", "**Mode C2 (5-Fold OOS)**"),
        ):
            r = ym[key]
            lines.append(
                f"| `{yx}` | {lbl} | {r['mean_train_pct']:.1f}% | "
                f"{r['oos_test_sat']}/{total_n} ({r['oos_test_pct']:.1f}%) | {r['overfit_gap_pct']:+.1f}% |"
            )
    lines.append("")

    # 10.3 Reign-Consistent Jianzheng Regularization
    lines.append("### 10.3 Test 3 — Reign-Consistent *Jianzheng* Regularization Audit (`day_tol = ±1d`)")
    lines.append("")
    lines.append(
        "Compares (1) **Strict *Jianzi* (`offset = 0`)**, (2) **Reign-Locked *Jianzheng*** (each king `k` picks a single "
        "`offset_k ∈ {-1, 0, +1}` shared by all vessels in that reign), and (3) **Per-Vessel Free `month_tol = ±1`**."
    )
    lines.append("")
    lines.append("| *Yuexiang* | Chronology | Strict *Jianzi* (`offset=0`) | **Reign-Locked *Jianzheng*** | Per-Vessel Free (`±1m`) | Per-Vessel Slack (`Free − Locked`) |")
    lines.append("|---|---|---:|---:|---:|---:|")
    for r in jz:
        t = r["total"]
        lines.append(
            f"| `{r['yuexiang_model']}` | {r['label']} | "
            f"{r['strict_jianzi_m0']}/{t} ({100*r['strict_jianzi_m0']/t:.1f}%) | "
            f"**{r['reign_locked_m1']}/{t} ({100*r['reign_locked_m1']/t:.1f}%)** | "
            f"{r['per_vessel_free_m1']}/{t} ({100*r['per_vessel_free_m1']/t:.1f}%) | "
            f"+{r['free_vs_locked_slack']} |"
        )
    lines.append("")

    # 10.4 Tight-Calendar Null Distribution (Removing ±1m Ceiling Saturation)
    tcn = audit.get("tight_calendar_null")
    if tcn:
        lines.append("### 10.4 Test 4 — Tight-Calendar Null Distribution (Removing `±1m` Ceiling Saturation)")
        lines.append("")
        lines.append(
            "Because `(±1m, ±1d)` saturates random-ganzhi calendars near the `87`-vessel ceiling (`72–81/87`), "
            "Test 4 repeats the Monte Carlo null under **(A–C) Strict Zhou *Jianzi* `(0m, 0d)`**, "
            "**(D) the `48` non-`初吉` lunar-only vessels at `(0m, 0d)`** (zero `初吉` dilution), and "
            "**(E) Reign-Locked *Jianzheng* (`day_tol = ±1d`, one shared `offset_k ∈ {-1, 0, +1}` per king)**."
        )
        lines.append("")
        lines.append("**4A & 4C — Strict `(0m, 0d)` Mode A (`N = 50`) & Mode C (`N = 20`, All 87 Vessels):**")
        lines.append("")
        lines.append("| Model | *Yuexiang* | Real SAT `(0m, 0d)` | Null Mean ± SD | Excess | z-score | Empirical p-value |")
        lines.append("|---|---|---:|---:|---:|---:|---:|")
        for yx in ("wang_shengli", "sifen", "dingdian"):
            for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
                d = tcn["strict_0m0d_mode_a"][f"{ch}__{yx}"]
                lines.append(
                    f"| {mode_a_labels[ch]} | `{yx}` | {int(d['real'])}/{total_n} ({100*d['real']/total_n:.1f}%) | "
                    f"{d['null_mean']:.1f} ± {d['null_sd']:.1f} | {d['excess']:+.1f} | {d['z_score']:+.2f} | {d['p_value']:.4f} |"
                )
            if yx in ("wang_shengli", "sifen"):
                for var, vlbl in (("C1_shiji_anchored", "Mode C1 (Shiji-Anchored)"), ("C2_unanchored", "Mode C2 (Unanchored)")):
                    d = tcn["strict_0m0d_mode_c"][f"{var}__{yx}"]
                    lines.append(
                        f"| **{vlbl}** | `{yx}` | **{int(d['real'])}/{total_n} ({100*d['real']/total_n:.1f}%)** | "
                        f"{d['null_mean']:.1f} ± {d['null_sd']:.1f} | **{d['excess']:+.1f}** | **{d['z_score']:+.2f}** | **{d['p_value']:.4f}** |"
                    )
        lines.append("")

        lines.append("**4B — Strict `(0m, 0d)` Mode B Model-Free Null (`N = 50`):**")
        lines.append("")
        lines.append("| *Yuexiang* Model | Real Pairs | Null Pairs (Mean ± SD) | Pairs p-value | Real Clusters | Null Clusters (Mean ± SD) | Clusters p-value |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for yx in ("dingdian", "sifen", "chuji_free", "wang_shengli"):
            b = tcn["strict_0m0d_mode_b"][yx]
            p, c = b["pairs"], b["clusters"]
            lines.append(
                f"| `{yx}` | {int(p['real'])}/{b['pairs_total']} | {p['null_mean']:.1f} ± {p['null_sd']:.1f} | {p['p_value']:.4f} | "
                f"{int(c['real'])}/{b['clusters_total']} | {c['null_mean']:.1f} ± {c['null_sd']:.1f} | {c['p_value']:.4f} |"
            )
        lines.append("")

        n_nc = tcn["non_chuji_total"]
        lines.append(f"**4D — Pure Lunar-Phase Subset (`{n_nc}` Non-`初吉` Vessels Only, Strict `(0m, 0d)`, `N = 50`):**")
        lines.append("")
        lines.append("| Chronology | *Yuexiang* | Real SAT (Non-`初吉`) | Null Mean ± SD | Excess | z-score | Empirical p-value |")
        lines.append("|---|---|---:|---:|---:|---:|---:|")
        for yx in ("wang_shengli", "sifen", "dingdian"):
            for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
                d = tcn["non_chuji_48_0m0d"][f"{ch}__{yx}"]
                lines.append(
                    f"| {mode_a_labels[ch]} | `{yx}` | {int(d['real'])}/{n_nc} ({100*d['real']/n_nc:.1f}%) | "
                    f"{d['null_mean']:.1f} ± {d['null_sd']:.1f} | {d['excess']:+.1f} | {d['z_score']:+.2f} | {d['p_value']:.4f} |"
                )
        lines.append("")

        lines.append("**4E — Reign-Locked *Jianzheng* Null (`day_tol = ±1d`, one shared `offset_k ∈ {-1, 0, +1}` per king, `N = 30`):**")
        lines.append("")
        lines.append("| Chronology | *Yuexiang* | Real SAT (Locked) | Null Mean ± SD | Excess | z-score | Empirical p-value |")
        lines.append("|---|---|---:|---:|---:|---:|---:|")
        for yx in ("wang_shengli", "sifen"):
            for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
                d = tcn["reign_locked_1d"][f"{ch}__{yx}"]
                lines.append(
                    f"| {mode_a_labels[ch]} | `{yx}` | {int(d['real'])}/{total_n} ({100*d['real']/total_n:.1f}%) | "
                    f"{d['null_mean']:.1f} ± {d['null_sd']:.1f} | {d['excess']:+.1f} | {d['z_score']:+.2f} | {d['p_value']:.4f} |"
                )
        lines.append("")

    return lines


def run_tight_calendar_null(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    oracle: ephemeris.EphemerisOracle,
    fidx_map_1m1d: dict[str, FastFeasibilityIndex],
    n_ab: int = 50,
    n_c: int = 20,
    n_locked: int = 30,
    seed: int = 2026,
) -> dict[str, Any]:
    """Run Test 4: Tight-calendar Monte Carlo null removing (±1m, ±1d) ceiling saturation."""
    rng = random.Random(seed + 404)
    fidx_0m0d = {
        yx: FastFeasibilityIndex(oracle, yx, day_tol=0, month_tol=0)
        for yx in ("dingdian", "sifen", "chuji_free", "wang_shengli")
    }
    null_worlds = [make_null_vessels(vessels, rng) for _ in range(n_ab)]

    # 4A: Strict (0m, 0d) Mode A Null (all 87 vessels)
    strict_mode_a: dict[str, dict[str, Any]] = {}
    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        cal_map = _chronology_to_cal_map(ch)
        for yx in ("dingdian", "sifen", "chuji_free", "wang_shengli"):
            f0 = fidx_0m0d[yx]
            real_sat, _ = score_table_career_fast(vessels, edges, cal_map, f0)
            null_sats = [float(score_table_career_fast(nw, edges, cal_map, f0)[0]) for nw in null_worlds]
            strict_mode_a[f"{ch}__{yx}"] = _summarize_null(float(real_sat), null_sats)

    # 4B: Strict (0m, 0d) Mode B Null
    strict_mode_b: dict[str, dict[str, Any]] = {}
    for yx in ("dingdian", "sifen", "chuji_free", "wang_shengli"):
        f0 = fidx_0m0d[yx]
        rp_ok, rp_tot, rc_ok, rc_tot = _mode_b_fast(vessels, edges, f0)
        np_list: list[float] = []
        nc_list: list[float] = []
        for nw in null_worlds:
            p_ok, _, c_ok, _ = _mode_b_fast(nw, edges, f0)
            np_list.append(float(p_ok))
            nc_list.append(float(c_ok))
        strict_mode_b[yx] = {
            "pairs_total": rp_tot,
            "clusters_total": rc_tot,
            "pairs": _summarize_null(float(rp_ok), np_list),
            "clusters": _summarize_null(float(rc_ok), nc_list),
        }

    # 4C: Strict (0m, 0d) Mode C1 & C2 Null
    strict_mode_c: dict[str, dict[str, Any]] = {}
    for var in ("C1_shiji_anchored", "C2_unanchored"):
        for yx in ("sifen", "wang_shengli"):
            f0 = fidx_0m0d[yx]
            real_sat, _ = fit_mode_c_fast(vessels, edges, f0, variant=var, seed=42)
            null_sats = [
                float(fit_mode_c_fast(nw, edges, f0, variant=var, seed=200 + i)[0])
                for i, nw in enumerate(null_worlds[:n_c])
            ]
            strict_mode_c[f"{var}__{yx}"] = _summarize_null(float(real_sat), null_sats)

    # 4D: 48 Non-Chuji Lunar-Only Vessels at Strict (0m, 0d)
    non_cj = [v for v in vessels if v.yuexiang_norm != "初吉"]
    non_cj_ids = {v.vessel_id for v in non_cj}
    null_non_cj = [[v for v in nw if v.vessel_id in non_cj_ids] for nw in null_worlds]
    non_cj_res: dict[str, dict[str, Any]] = {}
    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        cal_map = _chronology_to_cal_map(ch)
        for yx in ("dingdian", "sifen", "wang_shengli"):
            f0 = fidx_0m0d[yx]
            real_sat, _ = score_table_career_fast(non_cj, edges, cal_map, f0)
            null_sats = [float(score_table_career_fast(nw, edges, cal_map, f0)[0]) for nw in null_non_cj]
            non_cj_res[f"{ch}__{yx}"] = _summarize_null(float(real_sat), null_sats)

    # 4E: Reign-Locked Jianzheng (day_tol=1, shared offset_k per king) Null
    reign_locked_res: dict[str, dict[str, Any]] = {}
    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        cal_map = _chronology_to_cal_map(ch)
        for yx in ("sifen", "wang_shengli"):
            f1 = fidx_map_1m1d[yx]
            real_sat, _ = score_reign_locked_jianzheng(vessels, edges, cal_map, f1)
            null_sats = [float(score_reign_locked_jianzheng(nw, edges, cal_map, f1)[0]) for nw in null_worlds[:n_locked]]
            reign_locked_res[f"{ch}__{yx}"] = _summarize_null(float(real_sat), null_sats)

    return {
        "non_chuji_total": len(non_cj),
        "strict_0m0d_mode_a": strict_mode_a,
        "strict_0m0d_mode_b": strict_mode_b,
        "strict_0m0d_mode_c": strict_mode_c,
        "non_chuji_48_0m0d": non_cj_res,
        "reign_locked_1d": reign_locked_res,
    }


def upsert_section_10_in_report(section_lines: list[str], report_path: Path = REPORT_PATH) -> None:
    """Idempotently replace or append Section 10 in falsification_report.md."""
    existing = report_path.read_text(encoding="utf-8") if report_path.exists() else ""
    idx = existing.find(SECTION_10_MARKER)
    base = existing[:idx].rstrip() if idx != -1 else existing.rstrip()
    updated = base + "\n\n" + "\n".join(section_lines).rstrip() + "\n"
    report_path.write_text(updated, encoding="utf-8")


def run_all_audits(db_path: Path = db.DEFAULT_DB_PATH, report_path: Path = REPORT_PATH) -> dict[str, Any]:
    """Execute Tests 1, 2, 3, and 4 end-to-end, save JSON, and update falsification_report.md."""
    t0 = time.time()
    oracle = ephemeris.EphemerisOracle(db_path=db_path)
    vessels = solver.load_four_part_vessels(db_path=db_path)
    edges = solver.build_prosopography_edges(vessels, db_path=db_path, save_to_db=False)

    fidx_map = {
        yx: FastFeasibilityIndex(oracle, yx, day_tol=1, month_tol=1)
        for yx in ("sifen", "dingdian", "chuji_free", "wang_shengli")
    }

    # Verify exact equivalence before running trials
    for yx in ("sifen", "dingdian", "chuji_free", "wang_shengli"):
        checked, mism = verify_exact_equivalence(oracle, vessels, yx, day_tol=1, month_tol=1)
        if mism != 0:
            raise RuntimeError(f"FastFeasibilityIndex mismatch on {yx}: {mism}/{checked}")

    mc = run_monte_carlo_null(vessels, edges, fidx_map, n_mode_ab=50, n_mode_c=20, seed=2026)
    cv = run_out_of_sample_cv(vessels, edges, fidx_map, seed=2026)
    jz = run_jianzheng_regularization_audit(vessels, edges, oracle, fidx_map)
    tcn = run_tight_calendar_null(vessels, edges, oracle, fidx_map, n_ab=50, n_c=20, n_locked=30, seed=2026)

    elapsed = round(time.time() - t0, 2)
    audit = {
        "meta": {
            "total_vessels": len(vessels),
            "seed": 2026,
            "elapsed_seconds": elapsed,
        },
        "monte_carlo_null": mc,
        "out_of_sample_cv": cv,
        "jianzheng_regularization": jz,
        "tight_calendar_null": tcn,
    }
    AUDIT_JSON_PATH.write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    sec_lines = render_overfit_section_markdown(audit)
    upsert_section_10_in_report(sec_lines, report_path=report_path)
    return audit


if __name__ == "__main__":
    res = run_all_audits()
    print(f"=== zhou-chronos overfit_audit.py complete in {res['meta']['elapsed_seconds']}s ===")
    tcn = res["tight_calendar_null"]
    print("\n--- Test 4A/4C: Strict (0m, 0d) Null (All 87 Vessels) ---")
    for yx in ("wang_shengli", "sifen"):
        for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
            d = tcn["strict_0m0d_mode_a"][f"{ch}__{yx}"]
            print(f"  {ch:17s} x {yx:12s}: real={int(d['real']):2d}/87 | null={d['null_mean']:4.1f}±{d['null_sd']:3.1f} | z={d['z_score']:+5.2f} | p={d['p_value']:.4f}")
        for var in ("C1_shiji_anchored", "C2_unanchored"):
            d = tcn["strict_0m0d_mode_c"][f"{var}__{yx}"]
            print(f"  {var:17s} x {yx:12s}: real={int(d['real']):2d}/87 | null={d['null_mean']:4.1f}±{d['null_sd']:3.1f} | z={d['z_score']:+5.2f} | p={d['p_value']:.4f}")

    print("\n--- Test 4D: Pure 48 Non-Chuji Vessels at Strict (0m, 0d) ---")
    for yx in ("wang_shengli", "sifen", "dingdian"):
        for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
            d = tcn["non_chuji_48_0m0d"][f"{ch}__{yx}"]
            print(f"  {ch:17s} x {yx:12s}: real={int(d['real']):2d}/48 | null={d['null_mean']:4.1f}±{d['null_sd']:3.1f} | z={d['z_score']:+5.2f} | p={d['p_value']:.4f}")

    print("\n--- Test 4E: Reign-Locked Jianzheng Null (day_tol=1, N=30) ---")
    for yx in ("wang_shengli", "sifen"):
        for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
            d = tcn["reign_locked_1d"][f"{ch}__{yx}"]
            print(f"  {ch:17s} x {yx:12s}: real={int(d['real']):2d}/87 | null={d['null_mean']:4.1f}±{d['null_sd']:3.1f} | z={d['z_score']:+5.2f} | p={d['p_value']:.4f}")
