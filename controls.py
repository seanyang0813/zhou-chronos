"""Peer-review ablation controls, escape-hatch stress tests, and Delta-T / boundary sensitivity audits."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

import z3

from ephemeris import ABLATION_MODELS, EphemerisOracle
import solver


def run_symmetric_ablation(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    oracle: EphemerisOracle,
    day_tol: int = 1,
    month_tol: int = 1,
) -> dict[str, Any]:
    """Control 1: Symmetric Leave-One-Free Ablation relative to sifen (+ wang_shengli reverse check)."""
    term_for_model = {
        "sifen": "(baseline)",
        "chuji_free": "初吉",
        "jishengba_free": "既生霸",
        "jiwang_free": "既望",
        "jisiba_free": "既死霸",
    }
    term_counts = Counter(v.yuexiang_norm for v in vessels)

    rows: list[dict[str, Any]] = []
    base_b: dict[str, Any] | None = None
    base_a: dict[str, int] = {}

    for m in ABLATION_MODELS:
        mb = solver.solve_mode_b(vessels, edges, m, oracle, day_tol=day_tol, month_tol=month_tol)
        ma_scores: dict[str, int] = {}
        for ch in ("xsz_2000", "shaughnessy_1991", "zhang_2023"):
            r = solver.solve_mode_a(
                vessels, edges, ch, m, oracle,
                day_tol=day_tol, month_tol=month_tol,
                use_period_prior=True, prosopography_mode="career_span",
                max_career_years=35, extract_mus=False,
            )
            ma_scores[ch] = r["satisfied_vessels"]

        if m == "sifen":
            base_b = mb
            base_a = dict(ma_scores)

        assert base_b is not None
        term = term_for_model[m]
        n_term = term_counts.get(term, 0) if m != "sifen" else len(vessels)
        mean_delta_a = (
            sum(ma_scores[ch] - base_a[ch] for ch in ("xsz_2000", "shaughnessy_1991", "zhang_2023")) / 3.0
        )
        norm_yield = (mean_delta_a / n_term) if (m != "sifen" and n_term > 0) else 0.0

        rows.append(
            {
                "model": m,
                "freed_term": term,
                "n_term_vessels": n_term,
                "mode_b_pairs": f"{mb['distinct_pairs_compatible']}/{mb['distinct_pairs_total']}",
                "mode_b_pair_rate": mb["pairwise_compat_rate"],
                "mode_b_pair_delta": mb["pairwise_compat_rate"] - base_b["pairwise_compat_rate"],
                "mode_b_clusters": f"{mb['clusters_compatible']}/{mb['clusters_total']}",
                "mode_b_cluster_rate": mb["cluster_compat_rate"],
                "mode_b_cluster_delta": mb["cluster_compat_rate"] - base_b["cluster_compat_rate"],
                "xsz_sat": ma_scores["xsz_2000"],
                "sh_sat": ma_scores["shaughnessy_1991"],
                "z23_sat": ma_scores["zhang_2023"],
                "mean_delta_a": mean_delta_a,
                "norm_yield_per_vessel": norm_yield,
            }
        )

    # Reverse check on wang_shengli: free 初吉 vs constrained 初吉=[1..8]
    ws_compare: dict[str, dict[str, Any]] = {}
    for m in ("wang_shengli", "wang_shengli_chuji_sifen"):
        mb = solver.solve_mode_b(vessels, edges, m, oracle, day_tol=day_tol, month_tol=month_tol)
        ma = {}
        for ch in ("xsz_2000", "shaughnessy_1991", "zhang_2023"):
            r = solver.solve_mode_a(
                vessels, edges, ch, m, oracle,
                day_tol=day_tol, month_tol=month_tol,
                use_period_prior=True, prosopography_mode="career_span",
                max_career_years=35, extract_mus=False,
            )
            ma[ch] = r["satisfied_vessels"]
        ws_compare[m] = {"mode_b": mb, "mode_a": ma}

    return {"ablation_rows": rows, "wang_shengli_reverse": ws_compare}


def _test_cluster_escape_regimes(
    cluster_vessels: list[solver.VesselRecord],
    hard_pairs: list[tuple[str, str]],
    yuexiang_model: str,
    oracle: EphemerisOracle,
    day_tol: int = 1,
    month_tol: int = 1,
    accession_range: tuple[int, int] = (771, 1055),
    max_career_years: int = 35,
) -> dict[str, Any]:
    """Test one prosopography cluster under 4 progressively relaxed escape-hatch regimes."""
    lo_bce, hi_bce = accession_range

    # Precompute feasible BCE years in [770, 1060] for each vessel in cluster
    feas_years: dict[str, set[int]] = {}
    for v in cluster_vessels:
        s: set[int] = set()
        for y in range(770, 1061):
            res = oracle.check_date_feasibility(
                bce_year=y,
                month_int=v.month_int,
                is_intercalary=v.is_intercalary,
                yuexiang_norm=v.yuexiang_norm,
                ganzhi_day=v.ganzhi_day,
                model=yuexiang_model,
                day_tol=day_tol,
                month_tol=month_tol,
            )
            if res.feasible:
                s.add(y)
        feas_years[v.vessel_id] = s

    def count_single_king_solutions(allowed_deltas: tuple[int, ...]) -> int:
        cnt = 0
        for acc in range(lo_bce, hi_bce + 1):
            ok = True
            for v in cluster_vessels:
                if not any((acc - d - (v.year_int - 1)) in feas_years[v.vessel_id] for d in allowed_deltas):
                    ok = False
                    break
            if ok:
                cnt += 1
        return cnt

    r1_strict = count_single_king_solutions((0,))
    r2_dual_02 = count_single_king_solutions((0, 2))
    r3_dual_0123 = count_single_king_solutions((0, 1, 2, 3))

    # Regime 4: 2-king cross-reign career (<= max_career_years), preserving hard_pairs on same king
    s4 = z3.Solver()
    s4.set("timeout", 3000)
    a0 = z3.Int("esc_a0")
    a1 = z3.Int("esc_a1")
    s4.add(a0 >= lo_bce, a0 <= hi_bce, a1 >= lo_bce, a1 <= hi_bce, a0 >= a1)
    k_assign = {v.vessel_id: z3.Int(f"ek_{v.vessel_id}") for v in cluster_vessels}
    bce_assign = {v.vessel_id: z3.Int(f"eb_{v.vessel_id}") for v in cluster_vessels}
    c_lo = z3.Int("esc_clo")
    c_hi = z3.Int("esc_chi")
    s4.add(c_hi >= c_lo, c_hi - c_lo <= max_career_years)

    for v in cluster_vessels:
        kv = k_assign[v.vessel_id]
        bv = bce_assign[v.vessel_id]
        s4.add(z3.Or(kv == 0, kv == 1))
        s4.add(z3.Implies(kv == 0, bv == a0 - (v.year_int - 1)))
        s4.add(z3.Implies(kv == 1, bv == a1 - (v.year_int - 1)))
        s4.add(bv >= c_lo, bv <= c_hi)
        fy = sorted(feas_years[v.vessel_id])
        if fy:
            s4.add(z3.Or([bv == y for y in fy]))
        else:
            s4.add(False)

    for u, w in hard_pairs:
        if u in k_assign and w in k_assign:
            s4.add(k_assign[u] == k_assign[w])

    r4_cross_2king = (s4.check() == z3.sat)

    return {
        "r1_strict_count": r1_strict,
        "r2_dual_02_count": r2_dual_02,
        "r3_dual_0123_count": r3_dual_0123,
        "r4_cross_2king_sat": r4_cross_2king,
    }


def run_escape_hatch_stress_test(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    oracle: EphemerisOracle,
    day_tol: int = 1,
    month_tol: int = 1,
) -> list[dict[str, Any]]:
    """Control 2: Test every Mode B cluster against Dual-Yuan (δ∈{0,2}, {0..3}) & Cross-Reign 2-King career."""
    v_map = {v.vessel_id: v for v in vessels}
    base_b = solver.solve_mode_b(vessels, edges, "sifen", oracle, day_tol=day_tol, month_tol=month_tol)

    hard_pairs_all = [(e.vessel_a, e.vessel_b) for e in edges if e.same_reign_hard]
    results: list[dict[str, Any]] = []

    for cl in base_b["clusters"]:
        cl_vids = cl["vessel_ids"]
        cl_vs = [v_map[vid] for vid in cl_vids]
        cl_set = set(cl_vids)
        cl_hard = [(u, w) for u, w in hard_pairs_all if u in cl_set and w in cl_set]

        per_model: dict[str, Any] = {}
        for yx in ("sifen", "dingdian", "chuji_free", "wang_shengli"):
            per_model[yx] = _test_cluster_escape_regimes(
                cl_vs, cl_hard, yx, oracle, day_tol=day_tol, month_tol=month_tol
            )

        results.append(
            {
                "vessel_ids": cl_vids,
                "shared_entities": cl["shared_entities"],
                "hard_same_reign_pairs": len(cl_hard),
                "models": per_model,
            }
        )
    return results


def run_boundary_and_deltat_sensitivity(
    vessels: list[solver.VesselRecord],
    edges: list[solver.ProsopographyEdge],
    oracle: EphemerisOracle,
) -> dict[str, Any]:
    """Control 3: Day-delta severity (0d/1d/2d/≥3d), month_tol×day_tol grid, and ΔT/Sunrise perturbation."""
    # 3.1 Day-delta severity breakdown (day_tol=0, month_tol=1) across 3 chronologies x 4 models
    severity_mode_a: list[dict[str, Any]] = []
    for ch in ("xsz_2000", "shaughnessy_1991", "zhang_2023"):
        for yx in ("dingdian", "sifen", "chuji_free", "wang_shengli"):
            buckets = {"0d": 0, "1d": 0, "2d": 0, "ge3d": 0, "reign_short": 0}
            for v in vessels:
                allowed = [k for k in solver.allowed_kings_by_anchor(v, use_period_prior=True) if solver.CHRONOLOGIES[ch][k]]
                best_abs: int | None = None
                for k in allowed:
                    _, res, _, _ = solver.evaluate_vessel_against_king(
                        v, k, ch, yx, oracle, day_tol=0, month_tol=1
                    )
                    if res is not None:
                        ad = abs(res.best_delta_days)
                        if best_abs is None or ad < best_abs:
                            best_abs = ad
                if best_abs is None:
                    buckets["reign_short"] += 1
                elif best_abs == 0:
                    buckets["0d"] += 1
                elif best_abs == 1:
                    buckets["1d"] += 1
                elif best_abs == 2:
                    buckets["2d"] += 1
                else:
                    buckets["ge3d"] += 1
            severity_mode_a.append({"chronology": ch, "yuexiang_model": yx, **buckets})

    # 3.2 Mode B pairwise conflict severity (month_tol=1) for dingdian & sifen
    severity_mode_b: list[dict[str, Any]] = []
    for yx in ("dingdian", "sifen", "chuji_free", "wang_shengli"):
        mb0 = solver.solve_mode_b(vessels, edges, yx, oracle, day_tol=0, month_tol=1)
        b_counts = {"0d": 0, "1d": 0, "2d": 0, "ge3d": 0}
        for p in mb0["pairs"]:
            md = p["min_total_delta"]
            if md == 0:
                b_counts["0d"] += 1
            elif md == 1:
                b_counts["1d"] += 1
            elif md == 2:
                b_counts["2d"] += 1
            else:
                b_counts["ge3d"] += 1
        severity_mode_b.append({"yuexiang_model": yx, "total_pairs": len(mb0["pairs"]), **b_counts})

    # 3.3 Tolerance Grid: (month_tol, day_tol) in [(0,0), (1,1), (2,1), (2,2)]
    tol_grid: list[dict[str, Any]] = []
    for mo_t, d_t in ((0, 0), (1, 1), (2, 1), (2, 2)):
        for yx in ("dingdian", "sifen", "chuji_free", "wang_shengli"):
            mb = solver.solve_mode_b(vessels, edges, yx, oracle, day_tol=d_t, month_tol=mo_t)
            xsz_r = solver.solve_mode_a(
                vessels, edges, "xsz_2000", yx, oracle,
                day_tol=d_t, month_tol=mo_t, prosopography_mode="career_span", extract_mus=False,
            )
            z23_r = solver.solve_mode_a(
                vessels, edges, "zhang_2023", yx, oracle,
                day_tol=d_t, month_tol=mo_t, prosopography_mode="career_span", extract_mus=False,
            )
            tol_grid.append(
                {
                    "month_tol": mo_t,
                    "day_tol": d_t,
                    "yuexiang_model": yx,
                    "xsz_sat": xsz_r["satisfied_vessels"],
                    "z23_sat": z23_r["satisfied_vessels"],
                    "mode_b_pair_rate": mb["pairwise_compat_rate"],
                    "mode_b_cluster_rate": mb["cluster_compat_rate"],
                }
            )

    # 3.4 Explicit ΔT ± 1h and Sunrise-Start (-6h) perturbation test
    shifts = [
        ("ΔT +1h (+3600s)", +1.0),
        ("ΔT -1h (-3600s)", -1.0),
        ("Sunrise day-start (-6h)", -6.0),
    ]
    perturbation_rows: list[dict[str, Any]] = []
    for label, dh in shifts:
        shifted = oracle.shifted_copy(dh)
        for yx in ("dingdian", "sifen", "wang_shengli"):
            # Compare feasibility flips across all (vessel, allowed_king) pairs in zhang_2023 & xsz_2000
            total_checks = 0
            flips = 0
            for ch in ("xsz_2000", "zhang_2023"):
                for v in vessels:
                    for k in solver.allowed_kings_by_anchor(v, use_period_prior=True):
                        if not solver.CHRONOLOGIES[ch][k]:
                            continue
                        ok0, _, _, _ = solver.evaluate_vessel_against_king(v, k, ch, yx, oracle, day_tol=1, month_tol=1)
                        ok1, _, _, _ = solver.evaluate_vessel_against_king(v, k, ch, yx, shifted, day_tol=1, month_tol=1)
                        total_checks += 1
                        if ok0 != ok1:
                            flips += 1
            r_xsz = solver.solve_mode_a(
                vessels, edges, "xsz_2000", yx, shifted,
                day_tol=1, month_tol=1, prosopography_mode="career_span", extract_mus=False,
            )
            r_z23 = solver.solve_mode_a(
                vessels, edges, "zhang_2023", yx, shifted,
                day_tol=1, month_tol=1, prosopography_mode="career_span", extract_mus=False,
            )
            perturbation_rows.append(
                {
                    "perturbation": label,
                    "yuexiang_model": yx,
                    "flip_count": flips,
                    "total_checks": total_checks,
                    "flip_rate": flips / total_checks if total_checks else 0.0,
                    "xsz_sat": r_xsz["satisfied_vessels"],
                    "z23_sat": r_z23["satisfied_vessels"],
                }
            )

    return {
        "severity_mode_a": severity_mode_a,
        "severity_mode_b": severity_mode_b,
        "tol_grid": tol_grid,
        "perturbations": perturbation_rows,
    }


def render_controls_markdown(
    ablation: dict[str, Any],
    escape_hatch: list[dict[str, Any]],
    boundary: dict[str, Any],
    total_vessels: int,
) -> list[str]:
    """Render Section 8 (Peer-Review Controls & Sensitivity Audits) in Markdown."""
    lines: list[str] = []
    lines.append("## 8. Peer-Review Controls & Sensitivity Audits")
    lines.append("")

    # 8.1 Symmetric Leave-One-Free Ablation
    lines.append("### 8.1 Control 1 — Symmetric Leave-One-Free Ablation (Testing Whether `初吉` Is Uniquely Non-Lunar)")
    lines.append("")
    lines.append(
        "To refute the objection that freeing `初吉` increases satisfiability merely by deleting constraints, "
        "we hold the other 3 terms at `sifen` and free each lunar-phase term **one at a time**, normalizing "
        "by the number of vessels containing that term (`Mean ΔVessels / N_term`)."
    )
    lines.append("")
    lines.append("| Ablation Model | Freed Term (`N_term`) | Mode B Pairs (Δ vs `sifen`) | Mode B Clusters (Δ vs `sifen`) | Mode A Sat (XSZ / Sh / Z23) | Mean ΔVessels | **Normalized Yield (`Δ / N_term`)** |")
    lines.append("| :--- | :--- | :---: | :---: | :---: | ---: | ---: |")
    for r in ablation["ablation_rows"]:
        pair_d = f"{r['mode_b_pair_delta']:+.1%}" if r["model"] != "sifen" else "—"
        cl_d = f"{r['mode_b_cluster_delta']:+.1%}" if r["model"] != "sifen" else "—"
        ny = f"**{r['norm_yield_per_vessel']:.3f}**" if r["model"] != "sifen" else "—"
        lines.append(
            f"| `{r['model']}` | {r['freed_term']} (`{r['n_term_vessels']}`) | "
            f"{r['mode_b_pairs']} ({r['mode_b_pair_rate']:.1%}, {pair_d}) | "
            f"{r['mode_b_clusters']} ({r['mode_b_cluster_rate']:.1%}, {cl_d}) | "
            f"{r['xsz_sat']} / {r['sh_sat']} / {r['z23_sat']} | "
            f"{r['mean_delta_a']:+.1f} | {ny} |"
        )
    lines.append("")

    ws_free = ablation["wang_shengli_reverse"]["wang_shengli"]
    ws_sifen = ablation["wang_shengli_reverse"]["wang_shengli_chuji_sifen"]
    lines.append(
        f"**Reverse Check on `wang_shengli` (Hyp. C):** Constraining `初吉` back to `[1..8]` (`wang_shengli_chuji_sifen`) "
        f"drops Mode A Career-Span from `{ws_free['mode_a']['zhang_2023']}/{total_vessels}` → `{ws_sifen['mode_a']['zhang_2023']}/{total_vessels}` "
        f"(Zhang 2023), `{ws_free['mode_a']['xsz_2000']}/{total_vessels}` → `{ws_sifen['mode_a']['xsz_2000']}/{total_vessels}` (XSZ), "
        f"and Mode B cluster compatibility from `{ws_free['mode_b']['cluster_compat_rate']:.1%}` → `{ws_sifen['mode_b']['cluster_compat_rate']:.1%}`."
    )
    lines.append("")

    # 8.2 Escape-Hatch Stress Test
    lines.append("### 8.2 Control 2 — Dual-Yuan (改元) & Cross-Reign Escape-Hatch Stress Test (Mode B Clusters)")
    lines.append("")
    lines.append(
        "Tests whether each Mode B conflict survives: **R1** Strict Single-Yuan (`δ=0`), "
        "**R2** Shaughnessy Dual-Yuan (`δ∈{0,2}`), **R3** Flexible Dual-Yuan (`δ∈{0,1,2,3}`), "
        "and **R4** Cross-Reign 2-King Career (`≤ 35y`, while keeping `same_reign_hard` inscriptions locked to 1 king)."
    )
    lines.append("")
    lines.append("| Cluster (Shared Entities) | `sifen` (R1 / R2 / R3 / R4) | `dingdian` (R1 / R2 / R3 / R4) | `chuji_free` (R1 / R2 / R3 / R4) | `wang_shengli` (R1 / R2 / R3 / R4) |")
    lines.append("| :--- | :---: | :---: | :---: | :---: |")
    for item in escape_hatch:
        label = f"`{','.join(item['vessel_ids'][:3])}{'...' if len(item['vessel_ids'])>3 else ''}` ({', '.join(item['shared_entities'][:3])})"
        def fmt_m(m: dict[str, Any]) -> str:
            r1 = f"{m['r1_strict_count']}y" if m["r1_strict_count"] else "UNSAT"
            r2 = f"{m['r2_dual_02_count']}y" if m["r2_dual_02_count"] else "UNSAT"
            r3 = f"{m['r3_dual_0123_count']}y" if m["r3_dual_0123_count"] else "UNSAT"
            r4 = "SAT" if m["r4_cross_2king_sat"] else "UNSAT"
            return f"{r1} / {r2} / {r3} / {r4}"
        lines.append(
            f"| {label} | {fmt_m(item['models']['sifen'])} | {fmt_m(item['models']['dingdian'])} | "
            f"{fmt_m(item['models']['chuji_free'])} | {fmt_m(item['models']['wang_shengli'])} |"
        )
    lines.append("")

    # 8.3 Calendar Boundary, Day-Delta Severity & ΔT Perturbation
    lines.append("### 8.3 Control 3 — Calendar Boundary (`month_tol`), Day-Delta Severity (`0d/1d/2d/≥3d`), and ΔT / Sunrise Audit")
    lines.append("")
    lines.append("#### 8.3.1 Minimum Astronomical Error Severity per Vessel (`month_tol=1`, `day_tol=0` — isolating `1d` ΔT boundary vs `≥3d` hard falsification)")
    lines.append("")
    lines.append("| Chronology | *Yuexiang* Model | Exact (`0d`) | Boundary (`1d`) | Marginal (`2d`) | **Hard Conflict (`≥3d`)** | Reign Too Short |")
    lines.append("| :--- | :--- | ---: | ---: | ---: | ---: | ---: |")
    for r in boundary["severity_mode_a"]:
        lines.append(
            f"| `{r['chronology']}` | `{r['yuexiang_model']}` | {r['0d']} | {r['1d']} | {r['2d']} | **{r['ge3d']}** | {r['reign_short']} |"
        )
    lines.append("")

    lines.append("#### 8.3.2 Mode B Model-Free Pairwise Conflict Severity (`month_tol=1`)")
    lines.append("")
    lines.append("| *Yuexiang* Model | Total Distinct Pairs | Exact (`0d`) | Boundary (`1d`) | Marginal (`2d`) | **Hard Conflict (`≥3d`)** |")
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: |")
    for r in boundary["severity_mode_b"]:
        lines.append(
            f"| `{r['yuexiang_model']}` | {r['total_pairs']} | {r['0d']} | {r['1d']} | {r['2d']} | **{r['ge3d']}** |"
        )
    lines.append("")

    lines.append("#### 8.3.3 Calendar Tolerance Grid (`month_tol ∈ {0, 1, 2}` × `day_tol ∈ {0, 1, 2}` — testing *Jianzheng* / intercalation drift)")
    lines.append("")
    lines.append("| Tolerance `(month_tol, day_tol)` | *Yuexiang* Model | XSZ Career-Span | Zhang 2023 Career-Span | Mode B Pairs | Mode B Clusters |")
    lines.append("| :--- | :--- | ---: | ---: | ---: | ---: |")
    for r in boundary["tol_grid"]:
        lines.append(
            f"| `(±{r['month_tol']}m, ±{r['day_tol']}d)` | `{r['yuexiang_model']}` | "
            f"{r['xsz_sat']}/{total_vessels} | {r['z23_sat']}/{total_vessels} | "
            f"{r['mode_b_pair_rate']:.1%} | {r['mode_b_cluster_rate']:.1%} |"
        )
    lines.append("")

    lines.append("#### 8.3.4 Explicit ΔT (`±1h`) & Sunrise Day-Start (`-6h`) Perturbation Audit (`±1d / ±1m`)")
    lines.append("")
    lines.append("| Perturbation | *Yuexiang* Model | Feasibility Flips (`flips / checks`) | XSZ Career-Span | Zhang 2023 Career-Span |")
    lines.append("| :--- | :--- | ---: | ---: | ---: |")
    for r in boundary["perturbations"]:
        lines.append(
            f"| {r['perturbation']} | `{r['yuexiang_model']}` | "
            f"{r['flip_count']}/{r['total_checks']} ({r['flip_rate']:.1%}) | "
            f"{r['xsz_sat']}/{total_vessels} | {r['z23_sat']}/{total_vessels} |"
        )
    lines.append("")

    return lines
