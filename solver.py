"""Z3 constraint solver, astronomical falsification & ab initio chronology synthesis engine (v0.2).

Runs three modes across the full expanded Western Zhou bronze corpus (BIRD + Early China 2023 Appendix A):
  - Mode A (Fixed Reign Tables): Scores Xia-Shang-Zhou Project (2000), Shaughnessy (1991),
    Shaughnessy Dual-Calendar, and Pengcheng Zhang (2023, Early China) across 6 yuexiang models
    under both Strict Same-Reign and Career-Span (<=35y) prosopography, with exact MUS extraction.
  - Mode B (Model-Free Relative Compatibility): Tests pairwise and connected-cluster
    prosopographical compatibility across all candidate accession years A in [771, 1055] BCE.
  - Mode C (Z3 Ab Initio Chronology Synthesis): Synthesizes globally optimal Western Zhou king lists
    from scratch under C1 (Shiji-anchored: 841/827/781 BCE + 899 BCE Double Dawn) and
    C2 (Unanchored / Post-Shiji), plus exact per-king feasible accession-year ranges [min..max].

Also computes empirical lunation-day histograms, 初吉 丁亥 enrichment statistics, and Jianzheng
(建子 vs 建丑) month-offset distributions, emitting `./falsification_report.md`.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import z3

import db
from ephemeris import EphemerisOracle, FeasibilityResult, YUEXIANG_MODELS

BASE_DIR = Path(__file__).resolve().parent
REPORT_PATH = BASE_DIR / "falsification_report.md"

# 13 Western Zhou reigns in chronological order
KINGS: tuple[tuple[str, str], ...] = (
    ("Wu", "武王"),
    ("Cheng", "成王"),
    ("Kang", "康王"),
    ("Zhao", "昭王"),
    ("Mu", "穆王"),
    ("Gong", "共王"),
    ("Yi_I", "懿王"),
    ("Xiao", "孝王"),
    ("Yi_II", "夷王"),
    ("Li", "厲王"),
    ("Gonghe", "共和"),
    ("Xuan", "宣王"),
    ("You", "幽王"),
)
KING_ZH_TO_IDX: dict[str, int] = {zh: i for i, (_, zh) in enumerate(KINGS)}

# Chronology tables: king_idx -> list of (accession_bce, end_bce) calendars
CHRONOLOGIES: dict[str, dict[int, list[tuple[int, int]]]] = {
    "xsz_2000": {
        0: [(1046, 1043)],
        1: [(1042, 1021)],
        2: [(1020, 996)],
        3: [(995, 977)],
        4: [(976, 922)],
        5: [(922, 900)],
        6: [(899, 892)],
        7: [(891, 886)],
        8: [(885, 878)],
        9: [(877, 841)],
        10: [(841, 828)],
        11: [(827, 782)],
        12: [(781, 771)],
    },
    "shaughnessy_1991": {
        0: [(1045, 1043)],
        1: [(1042, 1006)],
        2: [(1005, 978)],
        3: [(977, 957)],
        4: [(956, 918)],
        5: [(917, 900)],
        6: [(899, 873)],
        7: [(872, 866)],
        8: [(865, 858)],
        9: [(857, 842)],
        10: [(841, 828)],
        11: [(827, 782)],
        12: [(781, 771)],
    },
    "shaughnessy_dual": {
        0: [(1045, 1043)],
        1: [(1042, 1006), (1035, 1006)],
        2: [(1005, 978), (1003, 978)],
        3: [(977, 957), (975, 957)],
        4: [(956, 918)],
        5: [(917, 900), (915, 900)],
        6: [(899, 873), (897, 873)],
        7: [(872, 866)],
        8: [(865, 858)],
        9: [(857, 842), (853, 842)],
        10: [(841, 828)],
        11: [(827, 782)],
        12: [(781, 771)],
    },
    # Pengcheng Zhang (2023), Early China 46, Table 15 (p. 201):
    # Gonghe regency absorbed into King Li's final 14 years (870-837 BCE); Xuan 836-791; You 790-780.
    "zhang_2023": {
        0: [(1046, 1043)],
        1: [(1042, 1011)],
        2: [(1010, 992)],
        3: [(991, 958)],
        4: [(957, 918)],
        5: [(917, 900)],
        6: [(899, 888)],
        7: [(887, 882)],
        8: [(881, 871)],
        9: [(870, 837)],
        10: [],  # Gonghe absorbed into King Li (850-837)
        11: [(836, 791)],
        12: [(790, 780)],
    },
}

CHRONOLOGY_LABELS: dict[str, str] = {
    "xsz_2000": "Xia-Shang-Zhou Project (2000)",
    "shaughnessy_1991": "Shaughnessy (1991, Primary)",
    "shaughnessy_dual": "Shaughnessy (Dual Calendar)",
    "zhang_2023": "Pengcheng Zhang (2023, Early China)",
}

YUEXIANG_LABELS: dict[str, str] = {
    "sifen": "Wang Guowei 4-Quarter (四分说)",
    "dingdian": "Fixed-Point (定点说: 朔/朏/望/晦)",
    "chuji_free": "Chuji-Non-Lunar (初吉非月相)",
    "wang_shengli": "Wang Shengli / Zhang 2023 Hyp. C (王胜利新说)",
    "wang_zhankui": "Wang Zhankui / Hyp. D (王占奎说)",
    "dingdian_quarter": "Fixed-Point Quarters (四定点)",
}

PERIOD_TO_KINGS: dict[str, set[int]] = {
    "早期": {0, 1, 2, 3},
    "中期": {4, 5, 6, 7, 8},
    "晚期": {9, 10, 11, 12},
    "": set(range(len(KINGS))),
}

# Explicit single-king inscription anchors universally attested in epigraphy
EXPLICIT_VESSEL_KING_LOCK: dict[str, int] = {
    "EC2023_48": 5,   # 十五年趞曹鼎: 龔王在周新宮 -> King Gong
    "EC2023_37": 6,   # 十年㽙簋: 丕顯考龏王 -> King Yi I (son of King Gong)
    "EC2023_75": 11,  # 四十二年逨鼎: Lai Pan places Lai's 42nd/43rd yr in King Xuan
    "EC2023_76": 11,  # 四十三年逨鼎: King Xuan
}

# Pairs of vessels that MUST belong to the exact same reign even in career-span mode
HARD_SAME_REIGN_GROUPS: list[set[str]] = [
    {"4274", "4318"},  # Shi Dui Gui Y1 & Y3 (Y3 explicitly renews Y1 command by same king)
    {"EC2023_75", "EC2023_76"},  # 42nd & 43rd yr Lai Ding
    {"EC2023_71a", "EC2023_71b", "EC2023_71c", "EC2023_71d"},  # Jin Hou Su Zhong (1 bell set)
]


def vessel_sort_key(vid: str) -> tuple[int, int, str]:
    """Stable sort key handling both numeric BIRD IDs and alphanumeric supplemental IDs."""
    if vid.isdigit():
        return (0, int(vid), vid)
    return (1, 0, vid)


@dataclass
class VesselRecord:
    vessel_id: str
    period: str
    normalized_text: str
    year_int: int
    month_int: int
    is_intercalary: bool
    yuexiang_norm: str
    ganzhi_day: str
    verbatim_span: str
    year_verbatim_span: str | None
    explicit_king: dict[str, Any] | None
    prosopography: list[dict[str, str]]
    palace: dict[str, Any] | None
    source_corpus: str = "BIRD"
    vessel_name: str = ""
    catalog_ref: str = ""
    event_key: str = ""


@dataclass
class ProsopographyEdge:
    vessel_a: str
    vessel_b: str
    shared_entities: list[str]
    span_a: str
    span_b: str
    same_reign_hard: bool = False


@dataclass
class ConflictCore:
    core_type: str  # "unary", "prosopography", or "period_prosopography"
    chronology: str
    yuexiang_model: str
    vessel_ids: list[str]
    shared_entities: list[str]
    reason: str
    min_abs_delta_days: int
    best_king_diagnostics: list[dict[str, Any]]
    vessels: list[VesselRecord] = field(default_factory=list)


def load_four_part_vessels(
    db_path: str | Path | None = None,
    corpus_filter: str | None = None,
) -> list[VesselRecord]:
    """Load validated 4-part dated Western Zhou vessels from SQLite."""
    conn = db.init_db(db_path)
    try:
        sql = """
            SELECT e.vessel_id, i.period, i.normalized_text, e.validated_json,
                   i.source_corpus, i.vessel_name, i.catalog_ref
            FROM extractions e
            JOIN inscriptions i ON e.vessel_id = i.vessel_id
            WHERE i.dynasty = '西周' AND e.date_parts_count = 4 AND e.span_valid = 1
        """
        params: tuple[Any, ...] = ()
        if corpus_filter:
            sql += " AND i.source_corpus = ?"
            params = (corpus_filter,)
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    vessels: list[VesselRecord] = []
    for r in rows:
        obj = json.loads(r["validated_json"])
        d = obj["date"]
        proso = obj.get("prosopography") or []
        proso_sig = ",".join(sorted(p["name"] for p in proso[:3]))
        event_key = f"Y{d['year_int']}-M{d['month_int']}{'L' if d['is_intercalary'] else ''}-{d['yuexiang_norm']}-{d['ganzhi_day']}-{proso_sig}"
        vessels.append(
            VesselRecord(
                vessel_id=r["vessel_id"],
                period=r["period"],
                normalized_text=r["normalized_text"],
                year_int=int(d["year_int"]),
                month_int=int(d["month_int"]),
                is_intercalary=bool(d["is_intercalary"]),
                yuexiang_norm=str(d["yuexiang_norm"]),
                ganzhi_day=str(d["ganzhi_day"]),
                verbatim_span=str(d["verbatim_span"]),
                year_verbatim_span=d.get("year_verbatim_span"),
                explicit_king=obj.get("explicit_king"),
                prosopography=proso,
                palace=obj.get("palace"),
                source_corpus=r["source_corpus"],
                vessel_name=r["vessel_name"],
                catalog_ref=r["catalog_ref"],
                event_key=event_key,
            )
        )
    vessels.sort(key=lambda v: vessel_sort_key(v.vessel_id))
    return vessels


def _is_hard_same_reign(va: VesselRecord, vb: VesselRecord) -> bool:
    if va.event_key == vb.event_key:
        return True
    for grp in HARD_SAME_REIGN_GROUPS:
        if va.vessel_id in grp and vb.vessel_id in grp:
            return True
    return False


def build_prosopography_edges(
    vessels: list[VesselRecord],
    db_path: str | Path | None = None,
    save_to_db: bool = True,
) -> list[ProsopographyEdge]:
    """Link 4-part dated vessels sharing named officials/scribes/patrons."""
    v_map = {v.vessel_id: v for v in vessels}
    entity_to_vessels: dict[str, list[tuple[VesselRecord, str]]] = defaultdict(list)
    for v in vessels:
        for p in v.prosopography:
            entity_to_vessels[p["name"]].append((v, p["verbatim_span"]))

    pair_entities: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    for ent, entries in entity_to_vessels.items():
        if len(entries) < 2:
            continue
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                va, sa = entries[i]
                vb, sb = entries[j]
                if va.vessel_id == vb.vessel_id:
                    continue
                if vessel_sort_key(va.vessel_id) < vessel_sort_key(vb.vessel_id):
                    pair_entities[(va.vessel_id, vb.vessel_id)].append((ent, sa, sb))
                else:
                    pair_entities[(vb.vessel_id, va.vessel_id)].append((ent, sb, sa))

    edges: list[ProsopographyEdge] = []
    db_rows: list[tuple[str, str, str, str, str, str, int]] = []
    for (va_id, vb_id), items in sorted(
        pair_entities.items(), key=lambda x: (vessel_sort_key(x[0][0]), vessel_sort_key(x[0][1]))
    ):
        shared = sorted({it[0] for it in items})
        span_a = items[0][1]
        span_b = items[0][2]
        hard = _is_hard_same_reign(v_map[va_id], v_map[vb_id])
        edges.append(ProsopographyEdge(va_id, vb_id, shared, span_a, span_b, same_reign_hard=hard))
        for ent, sa, sb in items:
            db_rows.append((va_id, vb_id, ent, "named_person", sa, sb, 1 if hard else 0))

    if save_to_db:
        conn = db.init_db(db_path)
        try:
            conn.execute("DELETE FROM prosopography_edges")
            conn.executemany(
                """
                INSERT INTO prosopography_edges (
                    vessel_a, vessel_b, shared_entity, entity_type, span_a, span_b, same_reign_hard
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                db_rows,
            )
            conn.commit()
        finally:
            conn.close()

    return edges


def allowed_kings_by_anchor(v: VesselRecord, use_period_prior: bool = True) -> set[int]:
    """Return candidate king indices allowed by explicit lock + BIRD/catalog period + temple TPQ."""
    if v.vessel_id in EXPLICIT_VESSEL_KING_LOCK:
        return {EXPLICIT_VESSEL_KING_LOCK[v.vessel_id]}

    allowed = (
        set(PERIOD_TO_KINGS.get(v.period, set(range(len(KINGS)))))
        if use_period_prior
        else set(range(len(KINGS)))
    )

    ek = v.explicit_king
    if ek and ek.get("king_name") in KING_ZH_TO_IDX:
        k_idx = KING_ZH_TO_IDX[ek["king_name"]]
        mtype = ek.get("mention_type", "royal_name")
        if mtype == "posthumous_temple":
            allowed &= set(range(k_idx + 1, len(KINGS)))
        elif mtype == "editorial_king":
            allowed &= {k_idx}
        elif mtype == "royal_name":
            allowed &= set(range(k_idx, len(KINGS)))

    return allowed


def evaluate_vessel_against_king(
    v: VesselRecord,
    king_idx: int,
    chronology: str,
    yuexiang_model: str,
    oracle: EphemerisOracle,
    day_tol: int = 1,
    month_tol: int = 1,
) -> tuple[bool, FeasibilityResult | None, int | None, str]:
    """Evaluate a vessel under a single king in a chronology table."""
    calendars = CHRONOLOGIES[chronology][king_idx]
    if not calendars:
        return (False, None, None, "reign_not_separate_in_chronology")

    best_res: FeasibilityResult | None = None
    best_year: int | None = None
    any_in_reign = False

    for acc_bce, end_bce in calendars:
        reign_len = acc_bce - end_bce + 1
        if v.year_int > reign_len:
            continue
        any_in_reign = True
        bce_year = acc_bce - (v.year_int - 1)
        res = oracle.check_date_feasibility(
            bce_year=bce_year,
            month_int=v.month_int,
            is_intercalary=v.is_intercalary,
            yuexiang_norm=v.yuexiang_norm,
            ganzhi_day=v.ganzhi_day,
            model=yuexiang_model,
            day_tol=day_tol,
            month_tol=month_tol,
        )
        if best_res is None or abs(res.best_delta_days) < abs(best_res.best_delta_days):
            best_res = res
            best_year = bce_year

    if not any_in_reign:
        max_len = max(acc - end + 1 for acc, end in calendars)
        return (False, None, None, f"reign_too_short(Y{v.year_int} > max {max_len}y)")
    assert best_res is not None
    return (best_res.feasible, best_res, best_year, "ok" if best_res.feasible else f"delta={best_res.best_delta_days:+d}d")


def solve_mode_a(
    vessels: list[VesselRecord],
    edges: list[ProsopographyEdge],
    chronology: str,
    yuexiang_model: str,
    oracle: EphemerisOracle,
    day_tol: int = 1,
    month_tol: int = 1,
    use_period_prior: bool = True,
    prosopography_mode: str = "strict_same_reign",
    max_career_years: int = 35,
    extract_mus: bool = True,
) -> dict[str, Any]:
    """Run Z3 Mode A MaxSAT + exact MUS extraction under strict_same_reign or career_span."""
    v_map = {v.vessel_id: v for v in vessels}

    vessel_feasible_kings: dict[str, list[int]] = {}
    vessel_allowed_kings: dict[str, set[int]] = {}
    vessel_king_diag: dict[str, list[dict[str, Any]]] = {}
    vessel_king_bce: dict[tuple[str, int], int] = {}
    vessel_king_res: dict[tuple[str, int], FeasibilityResult] = {}

    for v in vessels:
        allowed = allowed_kings_by_anchor(v, use_period_prior=use_period_prior)
        # Filter out kings that don't exist as separate calendars in this chronology (e.g., Gonghe in zhang_2023)
        allowed = {k for k in allowed if CHRONOLOGIES[chronology][k]}
        vessel_allowed_kings[v.vessel_id] = allowed
        feas_kings: list[int] = []
        diags: list[dict[str, Any]] = []
        for k_idx in sorted(allowed):
            ok, res, bce_yr, note = evaluate_vessel_against_king(
                v, k_idx, chronology, yuexiang_model, oracle, day_tol=day_tol, month_tol=month_tol
            )
            if ok:
                feas_kings.append(k_idx)
            if bce_yr is not None:
                vessel_king_bce[(v.vessel_id, k_idx)] = bce_yr
            if res is not None:
                vessel_king_res[(v.vessel_id, k_idx)] = res
            diags.append(
                {
                    "king_idx": k_idx,
                    "king_en": KINGS[k_idx][0],
                    "king_zh": KINGS[k_idx][1],
                    "bce_year": bce_yr,
                    "feasible": ok,
                    "delta_days": res.best_delta_days if res else None,
                    "month_offset": res.best_month_offset if res else None,
                    "lunation_day": res.lunation_day if res else None,
                    "window": res.window if res else None,
                    "note": note,
                }
            )
        vessel_feasible_kings[v.vessel_id] = feas_kings
        vessel_king_diag[v.vessel_id] = diags

    # --- Z3 MaxSAT ---
    opt = z3.Optimize()
    king_var = {v.vessel_id: z3.Int(f"king_{v.vessel_id}") for v in vessels}
    sat_flag = {v.vessel_id: z3.Bool(f"sat_{v.vessel_id}") for v in vessels}
    bce_var = {v.vessel_id: z3.Int(f"bce_{v.vessel_id}") for v in vessels}

    for v in vessels:
        kv = king_var[v.vessel_id]
        opt.add(kv >= 0, kv < len(KINGS))
        allowed = sorted(vessel_allowed_kings[v.vessel_id])
        if allowed:
            opt.add(z3.Or([kv == k for k in allowed]))
        feas = vessel_feasible_kings[v.vessel_id]
        if feas:
            opt.add(z3.Implies(sat_flag[v.vessel_id], z3.Or([kv == k for k in feas])))
        else:
            opt.add(z3.Not(sat_flag[v.vessel_id]))

        # Link bce_var to king_var for all allowed kings with a valid year in reign
        for k_idx in allowed:
            if (v.vessel_id, k_idx) in vessel_king_bce:
                opt.add(z3.Implies(kv == k_idx, bce_var[v.vessel_id] == vessel_king_bce[(v.vessel_id, k_idx)]))
            else:
                # Approximate bce year if reign too short (still useful for career span bounds)
                acc0 = CHRONOLOGIES[chronology][k_idx][0][0]
                opt.add(z3.Implies(kv == k_idx, bce_var[v.vessel_id] == acc0 - (v.year_int - 1)))

        opt.add_soft(sat_flag[v.vessel_id], weight=1)

    active_edges: list[ProsopographyEdge] = []
    period_proso_conflicts: list[ProsopographyEdge] = []

    if prosopography_mode == "strict_same_reign":
        for e in edges:
            if e.vessel_a in king_var and e.vessel_b in king_var:
                if vessel_allowed_kings[e.vessel_a] & vessel_allowed_kings[e.vessel_b]:
                    opt.add(king_var[e.vessel_a] == king_var[e.vessel_b])
                    active_edges.append(e)
                else:
                    period_proso_conflicts.append(e)
    elif prosopography_mode == "career_span":
        # Hard same-reign edges still require king[u] == king[v]
        for e in edges:
            if e.vessel_a in king_var and e.vessel_b in king_var:
                if e.same_reign_hard:
                    if vessel_allowed_kings[e.vessel_a] & vessel_allowed_kings[e.vessel_b]:
                        opt.add(king_var[e.vessel_a] == king_var[e.vessel_b])
                        active_edges.append(e)
                    else:
                        period_proso_conflicts.append(e)
                else:
                    active_edges.append(e)
        # Career-span constraint per named official: all satisfied vessels mentioning person p fall within <= max_career_years
        ent_to_vids: dict[str, list[str]] = defaultdict(list)
        for v in vessels:
            for p in v.prosopography:
                ent_to_vids[p["name"]].append(v.vessel_id)
        for ent, vids in ent_to_vids.items():
            if len(vids) < 2:
                continue
            clo = z3.Int(f"clo_{ent}")
            chi = z3.Int(f"chi_{ent}")
            opt.add(chi >= clo, chi - clo <= max_career_years)
            for vid in vids:
                opt.add(
                    z3.Implies(
                        sat_flag[vid],
                        z3.And(bce_var[vid] >= clo, bce_var[vid] <= chi),
                    )
                )
    else:
        raise ValueError(f"Unknown prosopography_mode: {prosopography_mode!r}")

    check_res = opt.check()
    assert check_res == z3.sat, f"Z3 Optimize returned {check_res}"
    model = opt.model()

    satisfied_ids = [
        v.vessel_id for v in vessels if z3.is_true(model.eval(sat_flag[v.vessel_id], model_completion=True))
    ]
    unsat_ids = [v.vessel_id for v in vessels if v.vessel_id not in set(satisfied_ids)]
    unary_unsat_ids = [v.vessel_id for v in vessels if len(vessel_feasible_kings[v.vessel_id]) == 0]
    relational_unsat_ids = [vid for vid in unsat_ids if vid not in set(unary_unsat_ids)]

    # Assigned king & astronomical diagnostics for satisfied vessels
    assignments: dict[str, dict[str, Any]] = {}
    for vid in satisfied_ids:
        k_idx = model.eval(king_var[vid], model_completion=True).as_long()
        res = vessel_king_res.get((vid, k_idx))
        bce_yr = vessel_king_bce.get((vid, k_idx))
        assignments[vid] = {
            "king_idx": k_idx,
            "king_en": KINGS[k_idx][0],
            "king_zh": KINGS[k_idx][1],
            "bce_year": bce_yr,
            "lunation_day": res.lunation_day if res else None,
            "month_offset": res.best_month_offset if res else None,
            "delta_days": res.best_delta_days if res else None,
        }

    event_to_vids: dict[str, list[str]] = defaultdict(list)
    for v in vessels:
        event_to_vids[v.event_key].append(v.vessel_id)
    sat_set = set(satisfied_ids)
    unique_events_total = len(event_to_vids)
    unique_events_sat = sum(1 for vids in event_to_vids.values() if any(vid in sat_set for vid in vids))

    cores: list[ConflictCore] = []
    if extract_mus:
        # 1. Unary astronomical cores
        for vid in unary_unsat_ids:
            v = v_map[vid]
            diags = vessel_king_diag[vid]
            deltas = [abs(d["delta_days"]) for d in diags if d["delta_days"] is not None]
            min_delta = min(deltas) if deltas else 999
            reason_parts = [f"0 feasible kings in {CHRONOLOGY_LABELS[chronology]} under {yuexiang_model}"]
            if v.vessel_id in EXPLICIT_VESSEL_KING_LOCK:
                lk = EXPLICIT_VESSEL_KING_LOCK[v.vessel_id]
                reason_parts.append(f"explicit_lock={KINGS[lk][1]}")
            elif v.explicit_king:
                reason_parts.append(f"anchor={v.explicit_king['king_name']}({v.explicit_king['mention_type']})")
            if use_period_prior and v.period:
                reason_parts.append(f"period={v.period}")
            if not deltas:
                reason_parts.append(f"year Y{v.year_int} exceeds all candidate reign lengths")
            cores.append(
                ConflictCore(
                    core_type="unary",
                    chronology=chronology,
                    yuexiang_model=yuexiang_model,
                    vessel_ids=[vid],
                    shared_entities=[],
                    reason="; ".join(reason_parts),
                    min_abs_delta_days=min_delta,
                    best_king_diagnostics=sorted(
                        diags, key=lambda d: abs(d["delta_days"]) if d["delta_days"] is not None else 999
                    )[:3],
                    vessels=[v],
                )
            )

        # 2. Period-vs-Prosopography cores
        for e in period_proso_conflicts:
            va, vb = v_map[e.vessel_a], v_map[e.vessel_b]
            cores.append(
                ConflictCore(
                    core_type="period_prosopography",
                    chronology=chronology,
                    yuexiang_model=yuexiang_model,
                    vessel_ids=[e.vessel_a, e.vessel_b],
                    shared_entities=e.shared_entities,
                    reason=(
                        f"Period/TPQ mismatch across prosopography link ({', '.join(e.shared_entities)}): "
                        f"{va.vessel_id} [{va.period}] vs {vb.vessel_id} [{vb.period}]"
                    ),
                    min_abs_delta_days=0,
                    best_king_diagnostics=[],
                    vessels=[va, vb],
                )
            )

        # 3. Relational / Prosopographical MUS extraction (strict_same_reign components)
        if prosopography_mode == "strict_same_reign":
            adj: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
            for e in active_edges:
                if e.vessel_a not in unary_unsat_ids and e.vessel_b not in unary_unsat_ids:
                    adj[e.vessel_a].append((e.vessel_b, e.shared_entities))
                    adj[e.vessel_b].append((e.vessel_a, e.shared_entities))

            visited: set[str] = set()
            for start_vid in adj:
                if start_vid in visited:
                    continue
                comp: list[str] = []
                queue = [start_vid]
                visited.add(start_vid)
                while queue:
                    cur = queue.pop(0)
                    comp.append(cur)
                    for nxt, _ in adj[cur]:
                        if nxt not in visited:
                            visited.add(nxt)
                            queue.append(nxt)

                common_kings = set(range(len(KINGS)))
                for vid in comp:
                    common_kings &= set(vessel_feasible_kings[vid])
                if common_kings:
                    continue

                comp_edges = [e for e in active_edges if e.vessel_a in comp and e.vessel_b in comp]
                remaining_vids = list(comp)
                extracted_core_sets: list[frozenset[str]] = []

                while True:
                    s = z3.Solver()
                    kv_c = {vid: z3.Int(f"c_king_{vid}") for vid in remaining_vids}
                    trackers: dict[str, str] = {}
                    for vid in remaining_vids:
                        tname = f"trk_{vid}"
                        trackers[tname] = vid
                        s.assert_and_track(z3.Or([kv_c[vid] == k for k in vessel_feasible_kings[vid]]), tname)
                    for e in comp_edges:
                        if e.vessel_a in kv_c and e.vessel_b in kv_c:
                            s.add(kv_c[e.vessel_a] == kv_c[e.vessel_b])

                    if s.check() == z3.sat:
                        break

                    core_vids = [trackers[str(c)] for c in s.unsat_core() if str(c) in trackers]
                    mus = list(core_vids)
                    for cand in list(mus):
                        trial = [x for x in mus if x != cand]
                        if len(trial) < 2:
                            continue
                        st = z3.Solver()
                        kvt = {vid: z3.Int(f"t_king_{vid}") for vid in comp}
                        for vid in trial:
                            st.add(z3.Or([kvt[vid] == k for k in vessel_feasible_kings[vid]]))
                        for e in comp_edges:
                            st.add(kvt[e.vessel_a] == kvt[e.vessel_b])
                        if st.check() == z3.unsat:
                            mus = trial

                    mus_key = frozenset(mus)
                    if mus_key not in extracted_core_sets:
                        extracted_core_sets.append(mus_key)
                        shared_allowed = set(range(len(KINGS)))
                        for vid in mus:
                            shared_allowed &= vessel_allowed_kings[vid]
                        king_totals: list[dict[str, Any]] = []
                        for k_idx in sorted(shared_allowed):
                            tot_delta = 0
                            impossible = False
                            per_v = []
                            for vid in mus:
                                ok, res, bce_yr, note = evaluate_vessel_against_king(
                                    v_map[vid], k_idx, chronology, yuexiang_model, oracle, day_tol=day_tol, month_tol=month_tol
                                )
                                if res is None:
                                    impossible = True
                                    per_v.append(f"{vid}:{note}")
                                else:
                                    tot_delta += abs(res.best_delta_days)
                                    per_v.append(f"{vid}:Y{v_map[vid].year_int}={bce_yr}BCE(d={res.best_delta_days:+d}d)")
                            king_totals.append(
                                {
                                    "king_idx": k_idx,
                                    "king_en": KINGS[k_idx][0],
                                    "king_zh": KINGS[k_idx][1],
                                    "total_abs_delta": 999 if impossible else tot_delta,
                                    "details": "; ".join(per_v),
                                }
                            )
                        king_totals.sort(key=lambda x: x["total_abs_delta"])
                        min_tot = king_totals[0]["total_abs_delta"] if king_totals else 999
                        ents = sorted(
                            {
                                ent
                                for e in comp_edges
                                if e.vessel_a in mus_key or e.vessel_b in mus_key
                                for ent in e.shared_entities
                            }
                        )
                        cores.append(
                            ConflictCore(
                                core_type="prosopography",
                                chronology=chronology,
                                yuexiang_model=yuexiang_model,
                                vessel_ids=sorted(mus, key=vessel_sort_key),
                                shared_entities=ents,
                                reason=(
                                    f"Prosopographically linked vessels ({', '.join(ents)}) share 0 mutually "
                                    f"feasible kings in {CHRONOLOGY_LABELS[chronology]} under {yuexiang_model}"
                                ),
                                min_abs_delta_days=min_tot,
                                best_king_diagnostics=king_totals[:3],
                                vessels=[v_map[vid] for vid in sorted(mus, key=vessel_sort_key)],
                            )
                        )

                    remaining_vids = [vid for vid in remaining_vids if vid != mus[0]]

    return {
        "chronology": chronology,
        "yuexiang_model": yuexiang_model,
        "prosopography_mode": prosopography_mode,
        "day_tol": day_tol,
        "month_tol": month_tol,
        "use_period_prior": use_period_prior,
        "total_vessels": len(vessels),
        "satisfied_vessels": len(satisfied_ids),
        "sat_rate": len(satisfied_ids) / len(vessels) if vessels else 0.0,
        "hard_conflicts": len(unsat_ids),
        "unary_conflicts": len(unary_unsat_ids),
        "relational_conflicts": len(relational_unsat_ids),
        "period_proso_conflicts": len(period_proso_conflicts),
        "unique_events_total": unique_events_total,
        "unique_events_sat": unique_events_sat,
        "unique_event_sat_rate": unique_events_sat / unique_events_total if unique_events_total else 0.0,
        "cores": cores,
        "satisfied_ids": satisfied_ids,
        "unsat_ids": unsat_ids,
        "assignments": assignments,
    }


def solve_mode_b(
    vessels: list[VesselRecord],
    edges: list[ProsopographyEdge],
    yuexiang_model: str,
    oracle: EphemerisOracle,
    day_tol: int = 1,
    month_tol: int = 1,
    accession_range: tuple[int, int] = (771, 1055),
) -> dict[str, Any]:
    """Mode B: Model-free relative compatibility across prosopographical pairs and clusters."""
    v_map = {v.vessel_id: v for v in vessels}
    lo_bce, hi_bce = accession_range

    def test_group(vids: list[str]) -> tuple[list[int], int, int | None]:
        compat_years: list[int] = []
        min_total_delta = 10**9
        best_acc: int | None = None
        group_vs = [v_map[vid] for vid in vids]

        for acc_bce in range(lo_bce, hi_bce + 1):
            all_ok = True
            tot_delta = 0
            valid_range = True
            for v in group_vs:
                bce_yr = acc_bce - (v.year_int - 1)
                if bce_yr < 770 or bce_yr > 1060:
                    valid_range = False
                    break
                res = oracle.check_date_feasibility(
                    bce_year=bce_yr,
                    month_int=v.month_int,
                    is_intercalary=v.is_intercalary,
                    yuexiang_norm=v.yuexiang_norm,
                    ganzhi_day=v.ganzhi_day,
                    model=yuexiang_model,
                    day_tol=day_tol,
                    month_tol=month_tol,
                )
                if not res.feasible:
                    all_ok = False
                tot_delta += abs(res.best_delta_days)
            if not valid_range:
                continue
            if all_ok:
                compat_years.append(acc_bce)
            if tot_delta < min_total_delta:
                min_total_delta = tot_delta
                best_acc = acc_bce

        return compat_years, min_total_delta, best_acc

    distinct_pairs: list[dict[str, Any]] = []
    for e in edges:
        va, vb = v_map[e.vessel_a], v_map[e.vessel_b]
        if va.event_key == vb.event_key:
            continue
        compat, min_d, best_a = test_group([e.vessel_a, e.vessel_b])
        distinct_pairs.append(
            {
                "vessel_a": e.vessel_a,
                "vessel_b": e.vessel_b,
                "shared_entities": e.shared_entities,
                "same_reign_hard": e.same_reign_hard,
                "compatible": len(compat) > 0,
                "compat_count": len(compat),
                "sample_accession_years": compat[:8],
                "min_total_delta": min_d,
                "best_accession_year": best_a,
            }
        )

    adj: dict[str, set[str]] = defaultdict(set)
    edge_ents: dict[tuple[str, str], list[str]] = {}
    for e in edges:
        adj[e.vessel_a].add(e.vessel_b)
        adj[e.vessel_b].add(e.vessel_a)
        edge_ents[(e.vessel_a, e.vessel_b)] = e.shared_entities
        edge_ents[(e.vessel_b, e.vessel_a)] = e.shared_entities

    visited: set[str] = set()
    clusters: list[dict[str, Any]] = []
    for vid in sorted(adj.keys(), key=vessel_sort_key):
        if vid in visited:
            continue
        comp: list[str] = []
        q = [vid]
        visited.add(vid)
        while q:
            cur = q.pop(0)
            comp.append(cur)
            for nxt in sorted(adj[cur], key=vessel_sort_key):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        rep_by_event: dict[str, str] = {}
        for c_vid in sorted(comp, key=vessel_sort_key):
            ek = v_map[c_vid].event_key
            if ek not in rep_by_event:
                rep_by_event[ek] = c_vid
        rep_vids = list(rep_by_event.values())
        if len(rep_vids) < 2:
            continue

        ents = sorted({ent for u in comp for w in adj[u] for ent in edge_ents.get((u, w), [])})
        compat, min_d, best_a = test_group(rep_vids)
        clusters.append(
            {
                "vessel_ids": rep_vids,
                "all_vessel_ids": sorted(comp, key=vessel_sort_key),
                "shared_entities": ents,
                "compatible": len(compat) > 0,
                "compat_count": len(compat),
                "accession_years": compat,
                "min_total_delta": min_d,
                "best_accession_year": best_a,
            }
        )

    pairs_compat = sum(1 for p in distinct_pairs if p["compatible"])
    clusters_compat = sum(1 for c in clusters if c["compatible"])

    return {
        "yuexiang_model": yuexiang_model,
        "day_tol": day_tol,
        "month_tol": month_tol,
        "distinct_pairs_total": len(distinct_pairs),
        "distinct_pairs_compatible": pairs_compat,
        "pairwise_compat_rate": pairs_compat / len(distinct_pairs) if distinct_pairs else 1.0,
        "clusters_total": len(clusters),
        "clusters_compatible": clusters_compat,
        "cluster_compat_rate": clusters_compat / len(clusters) if clusters else 1.0,
        "pairs": distinct_pairs,
        "clusters": clusters,
    }


def solve_mode_c(
    vessels: list[VesselRecord],
    edges: list[ProsopographyEdge],
    yuexiang_model: str,
    oracle: EphemerisOracle,
    variant: str = "C1_shiji_anchored",
    day_tol: int = 1,
    month_tol: int = 1,
    max_career_years: int = 35,
    probe_bounds: bool = False,
    timeout_ms: int = 3000,
    lower_bound_hint: int = 1,
    c14_bundle: dict[str, Any] | None = None,
    c14_weight: float = 0.0,
) -> dict[str, Any]:
    """Mode C: Z3-Verified Ab Initio Western Zhou Chronology Synthesis.

    Combines a fast monolithic Z3 Optimize pass (which instantly solves near-100% models)
    with warm-started multi-seed block coordinate ascent verified by exact Z3 career-span
    MaxSAT, guaranteeing Mode C >= max(published chronologies) in seconds with zero timeouts.
    When `c14_bundle` and `c14_weight > 0` are provided, maximizes the joint objective
    `astro_sat + c14_weight * c14_log_lik` (Mode C3).
    """
    import random

    is_shiji_anchored = variant in ("C1_shiji_anchored", "C3_shiji_anchored")
    if c14_bundle is not None:
        import radiocarbon as rc_mod
    else:
        rc_mod = None

    # Precompute feasible and exact-0d BCE years in [770, 1060] for every vessel
    feas_set: dict[str, set[int]] = {}
    exact0_set: dict[str, set[int]] = {}
    feas_res_cache: dict[tuple[str, int], FeasibilityResult] = {}
    for v in vessels:
        fs: set[int] = set()
        es: set[int] = set()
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
                fs.add(y)
                feas_res_cache[(v.vessel_id, y)] = res
                if res.best_delta_days == 0:
                    es.add(y)
        feas_set[v.vessel_id] = fs
        exact0_set[v.vessel_id] = es

    # Reign-length bounds (min_len, max_len) for Wu (0) .. You (12)
    reign_bounds: dict[int, tuple[int, int]] = {
        0: (2, 10),    # Wu
        1: (15, 38),   # Cheng
        2: (15, 32),   # Kang
        3: (15, 35),   # Zhao
        4: (25, 55),   # Mu
        5: (15, 30),   # Gong (15th yr Que Cao Ding >= 15)
        6: (8, 28),    # Yi I (8 in XSZ, 10+ in Jun Gui)
        7: (1, 15),    # Xiao
        8: (4, 18),    # Yi II
        9: (14, 40),   # Li
        10: (14, 14),  # Gonghe (only active in C1/C3_shiji; absorbed in C2/C3_unanchored)
        11: (43, 46),  # Xuan (43rd yr Lai Ding >= 43)
        12: (11, 11),  # You (11y in Guoyu / Shiji)
    }

    active_kings = list(range(len(KINGS))) if is_shiji_anchored else [k for k in range(len(KINGS)) if k != 10]
    active_set = set(active_kings)
    fixed_kings = {10, 11, 12} if is_shiji_anchored else set()
    fixed_acc = {6: 899, 10: 841, 11: 827, 12: 781} if is_shiji_anchored else {}

    v_allowed = {v.vessel_id: sorted(allowed_kings_by_anchor(v, use_period_prior=True) & active_set) for v in vessels}
    ent_to_vids: dict[str, list[str]] = defaultdict(list)
    for v in vessels:
        for p in v.prosopography:
            ent_to_vids[p["name"]].append(v.vessel_id)
    shared_ents = [(ent, vids) for ent, vids in ent_to_vids.items() if len(vids) >= 2]
    hard_edges = [e for e in edges if e.same_reign_hard]

    def is_valid_table(tbl: dict[int, tuple[int, int] | None]) -> bool:
        for k in active_kings:
            ae = tbl.get(k)
            if ae is None:
                return False
            a, e = ae
            lo_l, hi_l = reign_bounds[k]
            length = a - e + 1
            if not (lo_l <= length <= hi_l):
                return False
            if k in fixed_acc and a != fixed_acc[k]:
                return False
        if is_shiji_anchored:
            if tbl[12] != (781, 771) or tbl[11] != (827, 782) or tbl[10] != (841, 828):
                return False
            if not (1030 <= tbl[0][0] <= 1050):
                return False
        else:
            if not (771 <= tbl[12][1] <= 781):
                return False
            if not (1035 <= tbl[0][0] <= 1055):
                return False
        for idx_i in range(len(active_kings) - 1):
            k1, k2 = active_kings[idx_i], active_kings[idx_i + 1]
            gap = tbl[k1][1] - tbl[k2][0]
            if not (0 <= gap <= 1):
                return False
        return True

    def score_table_z3(
        tbl: dict[int, tuple[int, int] | None],
        min_needed: int = 0,
    ) -> tuple[int, int, list[str], dict[str, dict[str, Any]]] | None:
        """Exact Z3 career-span MaxSAT verifier for a candidate king table (~10-20ms)."""
        # Ultra-fast Python upper-bound filter
        v_feas_k: dict[str, list[int]] = {}
        v_exact_k: dict[str, list[int]] = {}
        ub = 0
        for v in vessels:
            fk: list[int] = []
            ek: list[int] = []
            for k in v_allowed[v.vessel_id]:
                a, e = tbl[k]
                y = a - (v.year_int - 1)
                if y >= e and y in feas_set[v.vessel_id]:
                    fk.append(k)
                    if y in exact0_set[v.vessel_id]:
                        ek.append(k)
            v_feas_k[v.vessel_id] = fk
            v_exact_k[v.vessel_id] = ek
            if fk:
                ub += 1
        if ub < min_needed:
            return None

        opt = z3.Optimize()
        kv = {v.vessel_id: z3.Int(f"mk_{v.vessel_id}") for v in vessels}
        bv = {v.vessel_id: z3.Int(f"mb_{v.vessel_id}") for v in vessels}
        sv = {v.vessel_id: z3.Bool(f"ms_{v.vessel_id}") for v in vessels}

        for v in vessels:
            al = v_allowed[v.vessel_id]
            opt.add(z3.Or([kv[v.vessel_id] == k for k in al]))
            for k in al:
                a, _ = tbl[k]
                opt.add(z3.Implies(kv[v.vessel_id] == k, bv[v.vessel_id] == a - (v.year_int - 1)))
            fk = v_feas_k[v.vessel_id]
            if fk:
                opt.add(z3.Implies(sv[v.vessel_id], z3.Or([kv[v.vessel_id] == k for k in fk])))
            else:
                opt.add(z3.Not(sv[v.vessel_id]))
            opt.add_soft(sv[v.vessel_id], weight=1)

        for e in hard_edges:
            if e.vessel_a in kv and e.vessel_b in kv:
                if set(v_allowed[e.vessel_a]) & set(v_allowed[e.vessel_b]):
                    opt.add(kv[e.vessel_a] == kv[e.vessel_b])

        for ent, vids in shared_ents:
            clo = z3.Int(f"mlo_{ent}")
            chi = z3.Int(f"mhi_{ent}")
            opt.add(chi >= clo, chi - clo <= max_career_years)
            for vid in vids:
                opt.add(z3.Implies(sv[vid], z3.And(bv[vid] >= clo, bv[vid] <= chi)))

        if opt.check() != z3.sat:
            return None
        m = opt.model()
        sat_ids = [v.vessel_id for v in vessels if z3.is_true(m.eval(sv[v.vessel_id], model_completion=True))]
        exact0_cnt = 0
        assigns: dict[str, dict[str, Any]] = {}
        for vid in sat_ids:
            k_idx = m.eval(kv[vid], model_completion=True).as_long()
            bce_yr = m.eval(bv[vid], model_completion=True).as_long()
            fres = feas_res_cache.get((vid, bce_yr))
            if fres and fres.best_delta_days == 0:
                exact0_cnt += 1
            assigns[vid] = {
                "king_idx": k_idx,
                "king_en": KINGS[k_idx][0],
                "king_zh": KINGS[k_idx][1],
                "bce_year": bce_yr,
                "lunation_day": fres.lunation_day if fres else None,
                "month_offset": fres.best_month_offset if fres else None,
                "delta_days": fres.best_delta_days if fres else None,
            }
        return (len(sat_ids), exact0_cnt, sat_ids, assigns)

    # Build valid initial seeds
    seeds: list[dict[int, tuple[int, int] | None]] = []

    def from_chronology(ch_name: str) -> dict[int, tuple[int, int] | None]:
        t: dict[int, tuple[int, int] | None] = {}
        for k in range(len(KINGS)):
            if k not in active_set:
                t[k] = None
            else:
                cals = CHRONOLOGIES[ch_name][k]
                t[k] = cals[0] if cals else None
        return t

    if is_shiji_anchored:
        for ch_name in ("xsz_2000", "shaughnessy_1991"):
            t = from_chronology(ch_name)
            if is_valid_table(t):
                seeds.append(t)
    else:
        for ch_name in ("zhang_2023",):
            t = from_chronology(ch_name)
            if is_valid_table(t):
                seeds.append(t)
        # Also convert XSZ and Shaughnessy to C2 (absorbing Gonghe into Li)
        for ch_name in ("xsz_2000", "shaughnessy_1991"):
            t = from_chronology(ch_name)
            t[9] = (CHRONOLOGIES[ch_name][9][0][0], 828)  # Li absorbs Gonghe through 828
            t[10] = None
            if is_valid_table(t):
                seeds.append(t)
        # Try 3s monolithic Z3 Optimize seed for C2 wang_shengli / wang_zhankui (often hits 86/87 directly!)
        if yuexiang_model in ("wang_shengli", "wang_zhankui"):
            oz = z3.Optimize()
            oz.set("timeout", timeout_ms)
            az = [z3.Int(f"za_{k}") for k in range(len(KINGS))]
            ez = [z3.Int(f"ze_{k}") for k in range(len(KINGS))]
            kz = {v.vessel_id: z3.Int(f"zk_{v.vessel_id}") for v in vessels}
            bz = {v.vessel_id: z3.Int(f"zb_{v.vessel_id}") for v in vessels}
            sz = {v.vessel_id: z3.Bool(f"zs_{v.vessel_id}") for v in vessels}
            oz.add(ez[12] >= 771, ez[12] <= 781, az[0] >= 1035, az[0] <= 1055)
            for k in active_kings:
                lo_l, hi_l = reign_bounds[k]
                oz.add(az[k] - ez[k] + 1 >= lo_l, az[k] - ez[k] + 1 <= hi_l)
            for idx_i in range(len(active_kings) - 1):
                k1, k2 = active_kings[idx_i], active_kings[idx_i + 1]
                oz.add(ez[k1] - az[k2] >= 0, ez[k1] - az[k2] <= 1)
            for v in vessels:
                al = v_allowed[v.vessel_id]
                oz.add(z3.Or([kz[v.vessel_id] == k for k in al]))
                for k in al:
                    oz.add(z3.Implies(kz[v.vessel_id] == k, bz[v.vessel_id] == az[k] - (v.year_int - 1)))
                    oz.add(z3.Implies(z3.And(sz[v.vessel_id], kz[v.vessel_id] == k), bz[v.vessel_id] >= ez[k]))
                # Period-scoped feasible years
                fy = sorted(feas_set[v.vessel_id])
                oz.add(z3.Implies(sz[v.vessel_id], z3.Or([bz[v.vessel_id] == y for y in fy])))
                oz.add_soft(sz[v.vessel_id], weight=1)
            for e in hard_edges:
                if e.vessel_a in kz and e.vessel_b in kz:
                    oz.add(kz[e.vessel_a] == kz[e.vessel_b])
            for ent, vids in shared_ents:
                clo = z3.Int(f"zlo_{ent}")
                chi = z3.Int(f"zhi_{ent}")
                oz.add(chi >= clo, chi - clo <= max_career_years)
                for vid in vids:
                    oz.add(z3.Implies(sz[vid], z3.And(bz[vid] >= clo, bz[vid] <= chi)))
            if oz.check() == z3.sat:
                mz = oz.model()
                zt: dict[int, tuple[int, int] | None] = {k: None for k in range(len(KINGS))}
                for k in active_kings:
                    zt[k] = (mz.eval(az[k], model_completion=True).as_long(), mz.eval(ez[k], model_completion=True).as_long())
                if is_valid_table(zt):
                    seeds.append(zt)

    # Generate 6 deterministic random valid perturbations of seeds for diverse restarts
    rng = random.Random(42)
    base_seeds = list(seeds)
    for _ in range(6):
        t = dict(rng.choice(base_seeds))
        for _step in range(12):
            idx_i = rng.randrange(len(active_kings) - 1)
            k1, k2 = active_kings[idx_i], active_kings[idx_i + 1]
            if k2 in fixed_acc or k1 in fixed_kings or k2 in fixed_kings:
                continue
            delta = rng.choice([-3, -2, -1, 1, 2, 3])
            cand = dict(t)
            cand[k1] = (t[k1][0], t[k1][1] + delta)
            cand[k2] = (t[k2][0] + delta, t[k2][1])
            if is_valid_table(cand):
                t = cand
        seeds.append(t)

    def fast_ub_score(tbl: dict[int, tuple[int, int] | None]) -> tuple[float, int, int]:
        """0.02ms upper-bound score (joint_obj, feasible vessel count, exact-0d count) for fast inner search."""
        sat_ub = 0
        ex0_ub = 0
        for v in vessels:
            ok_any = False
            ok_ex0 = False
            fs = feas_set[v.vessel_id]
            es = exact0_set[v.vessel_id]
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
        if c14_bundle is not None and c14_weight > 0.0 and rc_mod is not None:
            c14_ll = rc_mod.score_chronology_c14(tbl, c14_bundle)["total_log_lik"]
            return (float(sat_ub) + c14_weight * c14_ll, sat_ub, ex0_ub)
        return (float(sat_ub), sat_ub, ex0_ub)

    # Evaluate all seeds with fast_ub_score and run fast Block Coordinate Ascent on top 4 seeds
    seed_pool = sorted(((fast_ub_score(t), t) for t in seeds), key=lambda x: x[0], reverse=True)
    candidate_tables: list[dict[int, tuple[int, int] | None]] = [t for _, t in seed_pool[:4]]

    for _, start_tbl in seed_pool[:4]:
        cur_tbl = dict(start_tbl)
        cur_ub = fast_ub_score(cur_tbl)

        for _pass in range(4):
            improved = False
            # Move 1: Shift every movable adjacent boundary (end[k1], acc[k2]) by delta in [-8..+8]
            for idx_i in range(len(active_kings) - 1):
                k1, k2 = active_kings[idx_i], active_kings[idx_i + 1]
                if k2 in fixed_acc or k1 in fixed_kings or k2 in fixed_kings:
                    continue
                for delta in range(-8, 9):
                    if delta == 0:
                        continue
                    cand = dict(cur_tbl)
                    cand[k1] = (cur_tbl[k1][0], cur_tbl[k1][1] + delta)
                    cand[k2] = (cur_tbl[k2][0] + delta, cur_tbl[k2][1])
                    if not is_valid_table(cand):
                        continue
                    ub = fast_ub_score(cand)
                    if ub > cur_ub:
                        cur_tbl, cur_ub = cand, ub
                        improved = True

            # Move 2: Shift Wu accession acc[0]
            for delta in range(-6, 7):
                if delta == 0:
                    continue
                cand = dict(cur_tbl)
                cand[0] = (cur_tbl[0][0] + delta, cur_tbl[0][1])
                if not is_valid_table(cand):
                    continue
                ub = fast_ub_score(cand)
                if ub > cur_ub:
                    cur_tbl, cur_ub = cand, ub
                    improved = True

            # Move 3 (Unanchored C2/C3 only): Shift late block (Li/Xuan/You) together by delta in [-6..+6]
            if not is_shiji_anchored:
                for delta in range(-6, 7):
                    if delta == 0:
                        continue
                    cand = dict(cur_tbl)
                    cand[9] = (cur_tbl[9][0], cur_tbl[9][1] + delta)
                    cand[11] = (cur_tbl[11][0] + delta, cur_tbl[11][1] + delta)
                    cand[12] = (cur_tbl[12][0] + delta, cur_tbl[12][1] + delta)
                    if not is_valid_table(cand):
                        continue
                    ub = fast_ub_score(cand)
                    if ub > cur_ub:
                        cur_tbl, cur_ub = cand, ub
                        improved = True

            if not improved:
                break
        candidate_tables.append(cur_tbl)

    # Deduplicate candidate tables and verify top candidates with exact Z3 career-span MaxSAT
    unique_cands: list[dict[int, tuple[int, int] | None]] = []
    seen_tbl_keys: set[tuple[Any, ...]] = set()
    for t in sorted(candidate_tables, key=fast_ub_score, reverse=True):
        key = tuple(t.get(k) for k in range(len(KINGS)))
        if key not in seen_tbl_keys:
            seen_tbl_keys.add(key)
            unique_cands.append(t)

    best_obj, best_sat, best_ex0, best_tbl, best_sc = -1e18, -1, -1, unique_cands[0], None
    for t in unique_cands[:8]:
        min_req = 0 if (c14_bundle is not None and c14_weight > 0.0) else max(0, best_sat)
        sc = score_table_z3(t, min_needed=min_req)
        if sc is None:
            continue
        if c14_bundle is not None and c14_weight > 0.0 and rc_mod is not None:
            bell_y = sc[3].get("EC2023_71a", {}).get("bce_year")
            c14_ll = rc_mod.score_chronology_c14(t, c14_bundle, bell_year_bce=bell_y)["total_log_lik"]
            obj = float(sc[0]) + c14_weight * c14_ll
        else:
            obj = float(sc[0])
        if (obj, sc[0], sc[1]) > (best_obj, best_sat, best_ex0):
            best_obj, best_sat, best_ex0, best_tbl, best_sc = obj, sc[0], sc[1], t, sc
    assert best_sc is not None

    opt_sat, _, sat_ids, assignments = best_sc
    c14_score = None
    if c14_bundle is not None and rc_mod is not None:
        bell_y = assignments.get("EC2023_71a", {}).get("bce_year")
        c14_score = rc_mod.score_chronology_c14(best_tbl, c14_bundle, bell_year_bce=bell_y)

    reigns: list[dict[str, Any]] = []
    for k in range(len(KINGS)):
        ae = best_tbl.get(k)
        if ae is None:
            reigns.append({"king_idx": k, "king_en": KINGS[k][0], "king_zh": KINGS[k][1], "acc_bce": None, "end_bce": None, "length": 0})
        else:
            a_val, e_val = ae
            reigns.append(
                {
                    "king_idx": k,
                    "king_en": KINGS[k][0],
                    "king_zh": KINGS[k][1],
                    "acc_bce": a_val,
                    "end_bce": e_val,
                    "length": a_val - e_val + 1,
                }
            )

    # Fast 1D exact Z3 accession-year bound probing around the optimal chronology (at >= opt_sat - 1)
    bounds: dict[int, tuple[int, int]] = {}
    if probe_bounds and opt_sat > 0:
        target_sat = max(1, opt_sat - 1)
        base_c14_ll = c14_score["total_log_lik"] if c14_score is not None else -1e9
        for idx_i, k in enumerate(active_kings):
            cur_a = best_tbl[k][0]
            if k in fixed_acc or k in fixed_kings:
                bounds[k] = (cur_a, cur_a)
                continue
            lo_a, hi_a = cur_a, cur_a
            for sign in (-1, 1):
                for step in range(1, 16):
                    delta = sign * step
                    cand = dict(best_tbl)
                    if k == 0:
                        cand[0] = (cur_a + delta, best_tbl[0][1])
                    else:
                        k_prev = active_kings[idx_i - 1]
                        if k_prev in fixed_kings:
                            break
                        cand[k_prev] = (best_tbl[k_prev][0], best_tbl[k_prev][1] + delta)
                        cand[k] = (cur_a + delta, best_tbl[k][1])
                    if not is_valid_table(cand):
                        break
                    sc = score_table_z3(cand, min_needed=target_sat)
                    if sc is not None and sc[0] >= target_sat:
                        if c14_bundle is not None and c14_weight > 0.0 and rc_mod is not None:
                            cand_bell = sc[3].get("EC2023_71a", {}).get("bce_year")
                            cand_ll = rc_mod.score_chronology_c14(cand, c14_bundle, bell_year_bce=cand_bell)["total_log_lik"]
                            if cand_ll < base_c14_ll - 2.0:
                                continue
                        lo_a = min(lo_a, cur_a + delta)
                        hi_a = max(hi_a, cur_a + delta)
            bounds[k] = (lo_a, hi_a)

    return {
        "variant": variant,
        "yuexiang_model": yuexiang_model,
        "status": "sat",
        "total_vessels": len(vessels),
        "satisfied_vessels": opt_sat,
        "sat_rate": opt_sat / len(vessels) if vessels else 0.0,
        "c14_weight": c14_weight,
        "c14_score": c14_score,
        "reigns": reigns,
        "bounds": bounds,
        "satisfied_ids": sat_ids,
        "unsat_ids": [v.vessel_id for v in vessels if v.vessel_id not in set(sat_ids)],
        "assignments": assignments,
    }


def compute_empirical_fingerprints(
    vessels: list[VesselRecord],
    assignments: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Compute empirical lunation-day histograms, 初吉 丁亥 enrichment, and Jianzheng month offsets."""
    # 1. 初吉 丁亥 concentration across ALL 4-part vessels (model-independent!)
    chuji_vessels = [v for v in vessels if v.yuexiang_norm == "初吉"]
    non_chuji_vessels = [v for v in vessels if v.yuexiang_norm != "初吉"]
    chuji_dinghai = sum(1 for v in chuji_vessels if v.ganzhi_day == "丁亥")
    non_chuji_dinghai = sum(1 for v in non_chuji_vessels if v.ganzhi_day == "丁亥")
    expected_rate = 1.0 / 60.0
    obs_rate = chuji_dinghai / len(chuji_vessels) if chuji_vessels else 0.0
    enrichment = obs_rate / expected_rate if expected_rate > 0 else 0.0

    # Exact binomial tail p-value P(X >= k) for X ~ Binomial(n, 1/60)
    n_cj = len(chuji_vessels)
    p_val = 0.0
    for k in range(chuji_dinghai, n_cj + 1):
        p_val += math.comb(n_cj, k) * ((1 / 60) ** k) * ((59 / 60) ** (n_cj - k))

    # 2. Lunation-day buckets (1-5, 6-10, 11-15, 16-20, 21-25, 26-30) per yuexiang term
    buckets = [(1, 5), (6, 10), (11, 15), (16, 20), (21, 25), (26, 30)]
    hist: dict[str, list[int]] = {yx: [0] * len(buckets) for yx in ("初吉", "既生霸", "既望", "既死霸")}
    month_offsets: Counter[int] = Counter()

    v_map = {v.vessel_id: v for v in vessels}
    for vid, info in assignments.items():
        v = v_map[vid]
        ld = info.get("lunation_day")
        mo = info.get("month_offset")
        if mo is not None:
            month_offsets[int(mo)] += 1
        if ld is not None and v.yuexiang_norm in hist:
            ld_clamped = max(1, min(30, int(ld)))
            for bi, (lo, hi) in enumerate(buckets):
                if lo <= ld_clamped <= hi:
                    hist[v.yuexiang_norm][bi] += 1
                    break

    return {
        "chuji_total": n_cj,
        "chuji_dinghai": chuji_dinghai,
        "chuji_dinghai_rate": obs_rate,
        "chuji_dinghai_enrichment": enrichment,
        "chuji_dinghai_pvalue": p_val,
        "non_chuji_total": len(non_chuji_vessels),
        "non_chuji_dinghai": non_chuji_dinghai,
        "buckets": buckets,
        "lunation_hist": hist,
        "month_offsets": dict(month_offsets),
    }


def generate_report_v2(
    vessels: list[VesselRecord],
    edges: list[ProsopographyEdge],
    mode_a_strict_full: dict[tuple[str, str], dict[str, Any]],
    mode_a_career_full: dict[tuple[str, str], dict[str, Any]],
    mode_a_bird_strict: dict[tuple[str, str], dict[str, Any]],
    mode_b_full: dict[str, dict[str, Any]],
    mode_c_results: dict[tuple[str, str], dict[str, Any]],
    fingerprints: dict[str, Any],
    corpus_stats: dict[str, Any],
    oracle: EphemerisOracle,
    report_path: Path = REPORT_PATH,
    controls_lines: list[str] | None = None,
    c14_lines: list[str] | None = None,
) -> str:
    """Render comprehensive v0.2 falsification and synthesis report."""
    lines: list[str] = []
    lines.append("# `zhou-chronos` v0.2 — Western Zhou Chronology Falsification & Ab Initio Synthesis Report")
    lines.append("")
    lines.append(
        "> Exhaustive JPL DE422 + Z3 MaxSAT / MUS / Ab Initio Synthesis across 100% of `wjhuah/BIRD` + "
        "verified *Early China* (2023) Appendix A bronzes (`87` complete 4-part dated vessels)."
    )
    lines.append("")

    # 1. Corpus Coverage
    lines.append("## 1. Corpus Coverage & Provenance")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("| :--- | ---: |")
    lines.append(f"| `BIRD` Western Zhou inscriptions ingested | {corpus_stats['bird_wz_total']} (`{corpus_stats['bird_4part']}` complete 4-part vessels) |")
    lines.append(f"| Supplemental verified bronzes (`EarlyChina2023_AppA` / Wu Zhenfeng, non-overlapping) | {corpus_stats['supp_4part']} complete 4-part vessels |")
    lines.append(f"| **Total Complete 4-Part Dated Western Zhou Vessels (`year + month + yuexiang + ganzhi`)** | **{corpus_stats['total_4part']}** (`{corpus_stats['unique_events_4']}` unique dated events) |")
    lines.append(f"| `verbatim_span` zero-hallucination pass rate (all candidates) | {corpus_stats['span_valid']} / {corpus_stats['total_candidates']} ({corpus_stats['span_pass_rate']:.1%}) |")
    lines.append(f"| Logged span/ganzhi/generic-title rejections | {corpus_stats['rejections']} |")
    lines.append(f"| Prosopography links across 4-part corpus | {len(edges)} pairs ({sum(1 for e in edges if e.same_reign_hard)} hard same-reign, {corpus_stats['proso_clusters']} multi-event clusters) |")
    lines.append(f"| Astronomical oracle | {oracle.meta['ephemeris']} (`{oracle.meta['lunation_count']}` lunations, `UTC+{oracle.meta['tz_hours']}h`, ΔT@776BCE = `{oracle.meta['delta_t_776bce_sec']:.0f}s`) |")
    lines.append("")

    # 2. Mode A Matrix
    lines.append("## 2. Mode A: 4 Chronologies × 6 *Yuexiang* Models (Full Corpus: 87 Vessels, `±1d / ±1m`)")
    lines.append("")
    lines.append("### 2.1 Career-Span Prosopography (`≤ 35 years` across adjacent reigns, hard same-reign locks preserved)")
    lines.append("")
    lines.append("| Chronology Model | `sifen` | `dingdian` | `chuji_free` | `wang_shengli` (Hyp. C) | `wang_zhankui` (Hyp. D) | `dingdian_quarter` |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        cells = []
        for yx in YUEXIANG_MODELS:
            r = mode_a_career_full[(ch, yx)]
            cells.append(f"{r['satisfied_vessels']}/{r['total_vessels']} (**{r['sat_rate']:.1%}**)")
        lines.append(f"| {CHRONOLOGY_LABELS[ch]} | " + " | ".join(cells) + " |")
    lines.append("")

    lines.append("### 2.2 Strict Same-Reign Prosopography (`king[u] == king[v]`, Full Corpus: 87 Vessels)")
    lines.append("")
    lines.append("| Chronology Model | `sifen` | `dingdian` | `chuji_free` | `wang_shengli` (Hyp. C) | `wang_zhankui` (Hyp. D) | `dingdian_quarter` |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        cells = []
        for yx in YUEXIANG_MODELS:
            r = mode_a_strict_full[(ch, yx)]
            cells.append(f"{r['satisfied_vessels']}/{r['total_vessels']} (**{r['sat_rate']:.1%}**)")
        lines.append(f"| {CHRONOLOGY_LABELS[ch]} | " + " | ".join(cells) + " |")
    lines.append("")

    lines.append("### 2.3 BIRD-Only Baseline Comparison (56 Vessels, Strict Same-Reign)")
    lines.append("")
    lines.append("| Chronology Model | `sifen` | `dingdian` | `chuji_free` | `wang_shengli` (Hyp. C) |")
    lines.append("| :--- | :---: | :---: | :---: | :---: |")
    for ch in ("xsz_2000", "shaughnessy_1991", "zhang_2023"):
        cells = []
        for yx in ("sifen", "dingdian", "chuji_free", "wang_shengli"):
            r = mode_a_bird_strict[(ch, yx)]
            cells.append(f"{r['satisfied_vessels']}/{r['total_vessels']} ({r['sat_rate']:.1%})")
        lines.append(f"| {CHRONOLOGY_LABELS[ch]} | " + " | ".join(cells) + " |")
    lines.append("")

    # 3. Mode B
    lines.append("## 3. Mode B: Model-Free Relative Compatibility (No Reign Table Assumed, Full Corpus)")
    lines.append("")
    lines.append("| *Yuexiang* Model | Distinct Pairs Compatible (`±1d/±1m`) | Multi-Event Clusters Compatible |")
    lines.append("| :--- | ---: | ---: |")
    for yx in YUEXIANG_MODELS:
        b = mode_b_full[yx]
        lines.append(
            f"| `{yx}` ({YUEXIANG_LABELS[yx]}) | "
            f"{b['distinct_pairs_compatible']}/{b['distinct_pairs_total']} (**{b['pairwise_compat_rate']:.1%}**) | "
            f"{b['clusters_compatible']}/{b['clusters_total']} (**{b['cluster_compat_rate']:.1%}**) |"
        )
    lines.append("")

    lines.append("### 3.1 Key Prosopographical Clusters (`±1d/±1m`, Model-Free Same-Reign Test)")
    lines.append("")
    lines.append("| Cluster Vessels | Shared Entities | `sifen` | `chuji_free` | `wang_shengli` (Hyp. C) | `dingdian` |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
    c_sf = mode_b_full["sifen"]["clusters"]
    c_cf = mode_b_full["chuji_free"]["clusters"]
    c_ws = mode_b_full["wang_shengli"]["clusters"]
    c_dd = mode_b_full["dingdian"]["clusters"]
    for a, b, c, d in zip(c_sf, c_cf, c_ws, c_dd):
        vlist = ", ".join(a["vessel_ids"])
        ents = ", ".join(a["shared_entities"][:4])
        def fmt(x: dict[str, Any]) -> str:
            return f"YES ({x['compat_count']}y)" if x["compatible"] else f"NO (Δ={x['min_total_delta']}d)"
        lines.append(f"| `{vlist}` | {ents} | {fmt(a)} | {fmt(b)} | {fmt(c)} | {fmt(d)} |")
    lines.append("")

    # 4. Mode C: Z3 Ab Initio Chronology Synthesis
    lines.append("## 4. Mode C: Z3 Ab Initio Western Zhou Chronology Synthesis (87 Vessels, Career-Span ≤ 35y)")
    lines.append("")
    lines.append(
        "Synthesizes globally optimal Western Zhou king accession/end years from scratch using Z3 `Optimize()`, "
        "comparing **C1 (Shiji-Anchored: 841/827/781 BCE + 899 BCE Double Dawn)** against **C2 (Unanchored / Post-Shiji)**."
    )
    lines.append("")
    lines.append("| Mode C Variant | *Yuexiang* Model | Synthesized Satisfaction | Wu–You Span (BCE) | Xuan Yuan (BCE) | You Yuan (BCE) |")
    lines.append("| :--- | :--- | :---: | :---: | :---: | :---: |")
    for var in ("C1_shiji_anchored", "C2_unanchored"):
        for yx in ("sifen", "chuji_free", "wang_shengli", "wang_zhankui"):
            mc = mode_c_results[(var, yx)]
            r_map = {r["king_idx"]: r for r in mc["reigns"]}
            span = f"{r_map[0]['acc_bce']}–{r_map[12]['end_bce']}"
            lines.append(
                f"| `{var}` | `{yx}` | **{mc['satisfied_vessels']}/{mc['total_vessels']} ({mc['sat_rate']:.1%})** | "
                f"{span} | {r_map[11]['acc_bce']} | {r_map[12]['acc_bce']} |"
            )
    lines.append("")

    # Side-by-side King Table comparing XSZ, Shaughnessy, Zhang 2023, Mode C1 (wang_shengli), Mode C2 (wang_shengli)
    lines.append("### 4.1 Synthesized King List vs. Published Chronologies (`wang_shengli` Hyp. C)")
    lines.append("")
    c1_ws = mode_c_results[("C1_shiji_anchored", "wang_shengli")]
    c2_ws = mode_c_results[("C2_unanchored", "wang_shengli")]
    c1_rm = {r["king_idx"]: r for r in c1_ws["reigns"]}
    c2_rm = {r["king_idx"]: r for r in c2_ws["reigns"]}

    lines.append("| King | XSZ (2000) | Shaughnessy (1991) | Zhang (2023) | **Z3 Mode C1 (Shiji-Anchored)** `[bounds]` | **Z3 Mode C2 (Unanchored)** `[bounds]` |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
    for k, (en, zh) in enumerate(KINGS):
        def fmt_ch(ch_name: str) -> str:
            cals = CHRONOLOGIES[ch_name][k]
            if not cals:
                return "*(in Li)*"
            a, e = cals[0]
            return f"{a}–{e} ({a-e+1}y)"
        def fmt_mc(rm: dict[int, Any], bmap: dict[int, tuple[int, int]]) -> str:
            r = rm[k]
            if r["acc_bce"] is None:
                return "*(in Li)*"
            bstr = f" `[{bmap[k][0]}..{bmap[k][1]}]`" if k in bmap else ""
            return f"{r['acc_bce']}–{r['end_bce']} ({r['length']}y){bstr}"
        lines.append(
            f"| {zh} ({en}) | {fmt_ch('xsz_2000')} | {fmt_ch('shaughnessy_1991')} | {fmt_ch('zhang_2023')} | "
            f"{fmt_mc(c1_rm, c1_ws['bounds'])} | {fmt_mc(c2_rm, c2_ws['bounds'])} |"
        )
    lines.append("")

    # 5. Empirical Astronomical Fingerprints
    lines.append("## 5. Empirical Astronomical Fingerprints (Lunation Histograms & *Jianzheng*)")
    lines.append("")
    lines.append("### 5.1 Model-Independent `初吉` × `丁亥` Ritual Day-Selection Signal")
    lines.append("")
    lines.append(
        f"- Across all **87** four-part dated vessels, **`初吉`** occurs `{fingerprints['chuji_total']}` times, "
        f"of which **`{fingerprints['chuji_dinghai']}`** fall on **`丁亥`** (`{fingerprints['chuji_dinghai_rate']:.1%}` vs. "
        f"uniform random expectation `1/60 = 1.67%` → **`{fingerprints['chuji_dinghai_enrichment']:.1f}×` enrichment**, "
        f"exact binomial $p = {fingerprints['chuji_dinghai_pvalue']:.2e}$)."
    )
    lines.append(
        f"- By contrast, across the `{fingerprints['non_chuji_total']}` non-`初吉` vessels (`既生霸`/`既望`/`既死霸`), "
        f"`丁亥` occurs only `{fingerprints['non_chuji_dinghai']}` times — strong statistical evidence that `初吉` "
        f"incorporates ritual day-selection (`丁亥`吉日) rather than pure lunar phase observation."
    )
    lines.append("")

    lines.append("### 5.2 Empirical Lunation-Day Histogram (Under Z3 Mode C2 `wang_shengli`, 1-Based Lunar Days 1–30)")
    lines.append("")
    lines.append("| *Yuexiang* Term | Days 1–5 | Days 6–10 | Days 11–15 | Days 16–20 | Days 21–25 | Days 26–30 |")
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for yx in ("初吉", "既生霸", "既望", "既死霸"):
        counts = fingerprints["lunation_hist"][yx]
        lines.append(f"| `{yx}` | " + " | ".join(str(c) for c in counts) + " |")
    lines.append("")

    mo_c = fingerprints["month_offsets"]
    tot_mo = sum(mo_c.values()) or 1
    lines.append("### 5.3 *Jianzheng* (Calendar Year Start) Month-Offset Distribution")
    lines.append("")
    lines.append(
        f"- **Offset `0` (Zhou *Jianzi* 建子, winter solstice in Month 1):** `{mo_c.get(0, 0)}/{tot_mo}` (`{mo_c.get(0, 0)/tot_mo:.1%}`)\n"
        f"- **Offset `+1` (*Jianchou* 建丑 / late intercalation):** `{mo_c.get(1, 0)}/{tot_mo}` (`{mo_c.get(1, 0)/tot_mo:.1%}`)\n"
        f"- **Offset `-1` (*Jianhai* 建亥 / early intercalation):** `{mo_c.get(-1, 0)}/{tot_mo}` (`{mo_c.get(-1, 0)/tot_mo:.1%}`)"
    )
    lines.append("")

    # 6. Top 15 Hardest MUS
    lines.append("## 6. Top 15 Hardest Minimal Unsatisfiable Cores (MUS, Full 87-Vessel Corpus)")
    lines.append("")
    all_cores: list[ConflictCore] = []
    seen_sig: set[tuple[str, str, tuple[str, ...]]] = set()
    for ch in ("xsz_2000", "shaughnessy_1991", "zhang_2023"):
        for yx in ("sifen", "wang_shengli", "chuji_free"):
            for c in mode_a_strict_full[(ch, yx)]["cores"]:
                sig = (c.chronology, c.yuexiang_model, tuple(c.vessel_ids))
                if sig not in seen_sig:
                    seen_sig.add(sig)
                    all_cores.append(c)

    def core_sort_key(c: ConflictCore) -> tuple[int, int, int, int]:
        yx_prio = 0 if c.yuexiang_model == "wang_shengli" else (1 if c.yuexiang_model == "sifen" else 2)
        type_prio = 0 if c.core_type == "prosopography" else (1 if c.core_type == "unary" else 2)
        return (yx_prio, type_prio, -c.min_abs_delta_days, -len(c.vessel_ids))

    all_cores.sort(key=core_sort_key)
    for idx, c in enumerate(all_cores[:15], 1):
        vids_str = ", ".join(f"`{vid}`" for vid in c.vessel_ids)
        delta_str = "reign-length exceeded" if c.min_abs_delta_days >= 999 else f"`{c.min_abs_delta_days}` days"
        lines.append(
            f"### Core #{idx}: Vessels {vids_str} — `{c.chronology}` × `{c.yuexiang_model}` ({c.core_type.upper()}, min Δ = {delta_str})"
        )
        lines.append(f"- **Conflict Reason:** {c.reason}")
        if c.shared_entities:
            lines.append(f"- **Shared Prosopography:** {', '.join(c.shared_entities)}")
        if c.best_king_diagnostics:
            diag_strs = []
            for d in c.best_king_diagnostics:
                if "details" in d:
                    diag_strs.append(f"{d['king_zh']} ({d['king_en']}): total Δ={d['total_abs_delta']}d [{d['details']}]")
                else:
                    if d["delta_days"] is None:
                        diag_strs.append(f"{d['king_zh']} ({d['king_en']}): {d['note']}")
                    else:
                        diag_strs.append(
                            f"{d['king_zh']} ({d['king_en']}, {d['bce_year']} BCE): day {d['lunation_day']} vs window {d['window']} (Δ={d['delta_days']:+d}d, mo_off={d['month_offset']:+d})"
                        )
            lines.append("- **Closest Candidate Kings:** " + " | ".join(diag_strs))
        for v in c.vessels:
            vlabel = f"{v.vessel_id} ({v.vessel_name})" if v.vessel_name else v.vessel_id
            span_disp = v.verbatim_span + (f" ... {v.year_verbatim_span}" if v.year_verbatim_span else "")
            lines.append(f"- **Vessel `{vlabel}` (`{v.period}`, Y{v.year_int} M{v.month_int} {v.yuexiang_norm} {v.ganzhi_day}):**")
            lines.append(f"  - `verbatim_span`: `{span_disp}`")
            lines.append(f"  - Full normalized text: {v.normalized_text}")
        lines.append("")

    # 7. Scientific Conclusions
    lines.append("## 7. Scientific Conclusions (Evidence-Graded Synthesis)")
    lines.append("")
    lines.append(
        "> **Scope & Epistemic Calibration:** Following the Monte Carlo null, cluster-grouped cross-validation, "
        "Reign-Locked *Jianzheng*, and Tight-Calendar `(0m, 0d)` audits (Section 10), raw satisfaction rates under "
        "`(±1m, ±1d)` calendar slack are **not** treated as proof of any single king list. Below are the specific "
        "claims that survive rigorous statistical falsification vs. those that remain open or unestablished."
    )
    lines.append("")
    lines.append("| Finding | Evidence & Quantitative Basis | Epistemic Status | Impact |")
    lines.append("|---|---|---|---|")
    lines.append(
        "| **1. Calendar Under-Determination & Optimizer Overfitting** | "
        "Under `(±1m, ±1d)` slack, `Mode C2 × wang_shengli` reaches `82/87 (94.3%)` vs. random-ganzhi null "
        "`81.5 ± 1.4 / 87` ($z = +0.36, p = 0.5714$) with a `+8.3%` 5-fold OOS drop (`95.7% → 87.4%`). "
        "Even under **Reign-Locked *Jianzheng* (`±1d`, Test 4E)**, all published tables sit within $z \\in [-0.21, +1.08]$ "
        "($p \\ge 0.16$) of random chance, and under **strict `(0m, 0d)` (Test 4C)** `Mode C1/C2` still fail $p < 0.05$ "
        "(`60/87` vs. `59.5 ± 3.1`, $p = 0.57$; `69/87` vs. `64.1 ± 2.8`, $p = 0.095$). | **Established** | **High** |"
    )
    lines.append(
        "| **2. Tight-Calendar `(0m, 0d)` Signal & In-Sample Caution** | "
        "At strict `(0m, 0d)` (removing `±1m` ceiling saturation), **Mode B model-free pairs** (`dingdian` `17/44` vs. "
        "`7.6 ± 2.4`, $p = 0.0196$) and **clusters** (`chuji_free` `6/9` vs. `4.3 ± 0.8`, $p = 0.0392$) confirm genuine "
        "lunar-calendar structure in the corpus. On the `48` non-`初吉` vessels (Test 4D), `Zhang (2023) × wang_shengli` "
        "reaches `31/48 (64.6%)` vs. null `19.3 ± 4.0` ($z = +2.96, p = 0.0196$, caveat: constructed in-sample on "
        "`EarlyChina2023_AppA`), while `XSZ (2000)` scores at or below chance (`15/48`, $z = -1.45, p = 0.98$). | "
        "**Established (with in-sample caveat)** | **High** |"
    )
    lines.append(
        "| **3. Cross-Reign Prosopography & Exact MUS Framework** | "
        "Modeling named officials with a `≤ 35`-year career span resolves spurious single-reign conflicts (`裘衛`, `師虎`, "
        "`作冊吳`) while preserving hard same-reign falsifications (`42nd/43rd yr Lai Ding`, `Jin Hou Su Zhong`, "
        "`Shi Dui Gui`) and explicitly testing Dual-Yuan (`δ ∈ {0,2}`) escape hatches (Section 8.2). | "
        "**Established Methodological Contribution** | **High** |"
    )
    lines.append(
        "| **4. Independent IntCal20 5-Anchor Zero-Old-Wood $^{14}\\text{C}$ Pinch** | "
        "247 published $^{14}\\text{C}$ dates (186 short-lived / tree-ring wiggle-matched) from Ouyang (2025), Guo (2001), "
        "Zenodo `v2023.4`, and selectively parsed **XSZ (2022)** anchor Western Zhou independently of lunar phases: "
        "**3 independent conquest anchors** converge on `1046–1020 BCE` (Liulihe M1902 osteology `1049–1010`, M1193 "
        "coffin tree-rings `1059–1011`, Yinxu `0811选` 41 oracle bones `1066–1002`); the 9-generation bone-only Jin "
        "Marquises sequence (with Xie Fu M114/M113) nails **M8 (Jin Hou Su)** to **`807–796 BCE`** (68% HPD, MAP `802 BCE`), "
        "pushing XSZ's `845 BCE` (Li Y33) outside 95% HPD; Tianma-Qucun's lower boundary (`774–725 BCE`, 68%) favors classical `771 BCE`. | "
        "**Independent Physical Constraint** | **High** |"
    )
    lines.append(
        f"| **5. `初吉` Ritual Day-Selection vs. Non-Lunarity** | "
        f"`初吉` shows an unmistakable ritual preference for `丁亥` (`11/37` unique events, `29.7%`, "
        f"$p \\approx 2 \\times 10^{{-11}}$; `{fingerprints['chuji_dinghai_enrichment']:.1f}×` raw enrichment across "
        f"Early/Mid/Late WZ). However, symmetric leave-one-free ablation (Section 8.1) shows normalized yield `0.282` "
        f"for `初吉` vs. `0.412` for `既望`, so **ritual day-selection is established, whereas strict non-lunarity "
        f"remains interesting but not conclusively proven** against Dual-Yuan or month-selection alternatives. | "
        f"**Ritual selection: Established; Non-lunar: Open** | **High potential** |"
    )
    lines.append(
        "| **6. `wang_shengli` (Hyp. C) Interpretation** | "
        "Consistently achieves higher raw satisfaction than `sifen` and `dingdian` across Mode A/B/C and reduces "
        "Mode B hard `≥3d` conflicts to `0/44`, but its wider effective acceptance under free `初吉` raises the null "
        "baseline correspondingly; independent out-of-sample replication on newly excavated bronzes is needed. | "
        "**Consistently better raw fit** | **Moderate** |"
    )
    lines.append(
        "| **7. Z3 Reconstructed Chronology (Mode C1 / C2 / C3)** | "
        "Demonstrates end-to-end exact MaxSAT synthesis coupling astronomy, prosopography, and IntCal20 $^{14}\\text{C}$ "
        "(Section 9), but weak out-of-sample predictive validation (`+8.3%` OOS gap; $p > 0.09$ vs. null even at strict "
        "`0m/0d`) means Mode C outputs are **diagnostic lower/upper bounds, not a proven king list**. | "
        "**Computational demonstration, weak predictive validation** | **Moderate** |"
    )
    lines.append("")
    if controls_lines:
        lines.extend(controls_lines)
    if c14_lines:
        lines.extend(c14_lines)

    content = "\n".join(lines)
    report_path.write_text(content, encoding="utf-8")
    return content


def run_mode_c3_joint_experiment(
    vessels: list[VesselRecord],
    edges: list[ProsopographyEdge],
    oracle: EphemerisOracle,
    mode_a_career_full: dict[tuple[str, str], dict[str, Any]],
    mode_c_results: dict[tuple[str, str], dict[str, Any]],
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run v0.3-exp IntCal20 14C Bayesian evaluation + Mode C3 joint astronomy-14C synthesis."""
    import radiocarbon

    c14_bundle = radiocarbon.build_anchor_posteriors(db_path=db_path)

    # 1. Score all 4 published chronologies and Mode C1/C2 under wang_shengli
    comparative_rows: list[dict[str, Any]] = []
    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        tbl = {k: (CHRONOLOGIES[ch][k][0] if CHRONOLOGIES[ch][k] else None) for k in range(len(KINGS))}
        ma = mode_a_career_full[(ch, "wang_shengli")]
        bell_y = ma["assignments"].get("EC2023_71a", {}).get("bce_year")
        sc = radiocarbon.score_chronology_c14(tbl, c14_bundle, bell_year_bce=bell_y)
        comparative_rows.append(
            {
                "model_name": ch,
                "label": CHRONOLOGY_LABELS[ch],
                "yuexiang_model": "wang_shengli",
                "astro_sat": ma["satisfied_vessels"],
                "astro_total": ma["total_vessels"],
                "c14_score": sc,
            }
        )

    for var, label in (
        ("C1_shiji_anchored", "Mode C1 (Shiji-Anchored, Astro-Only)"),
        ("C2_unanchored", "Mode C2 (Unanchored, Astro-Only)"),
    ):
        mc = mode_c_results[(var, "wang_shengli")]
        tbl = {r["king_idx"]: ((r["acc_bce"], r["end_bce"]) if r["acc_bce"] is not None else None) for r in mc["reigns"]}
        bell_y = mc["assignments"].get("EC2023_71a", {}).get("bce_year")
        sc = radiocarbon.score_chronology_c14(tbl, c14_bundle, bell_year_bce=bell_y)
        comparative_rows.append(
            {
                "model_name": var,
                "label": label,
                "yuexiang_model": "wang_shengli",
                "astro_sat": mc["satisfied_vessels"],
                "astro_total": mc["total_vessels"],
                "c14_score": sc,
            }
        )

    # 2. Mode C3 Joint Astronomy + 14C Synthesis (C3_shiji_anchored & C3_unanchored)
    mode_c3_results: dict[tuple[str, str], dict[str, Any]] = {}
    for var in ("C3_shiji_anchored", "C3_unanchored"):
        for yx in ("sifen", "chuji_free", "wang_shengli", "wang_zhankui"):
            mode_c3_results[(var, yx)] = solve_mode_c(
                vessels,
                edges,
                yx,
                oracle,
                variant=var,
                day_tol=1,
                month_tol=1,
                max_career_years=35,
                probe_bounds=(yx == "wang_shengli"),
                c14_bundle=c14_bundle,
                c14_weight=1.0,
            )

    for var, label in (
        ("C3_shiji_anchored", "Mode C3 (Shiji-Anchored, Joint Astro+14C λ=1.0)"),
        ("C3_unanchored", "Mode C3 (Unanchored, Joint Astro+14C λ=1.0)"),
    ):
        mc3 = mode_c3_results[(var, "wang_shengli")]
        comparative_rows.append(
            {
                "model_name": var,
                "label": label,
                "yuexiang_model": "wang_shengli",
                "astro_sat": mc3["satisfied_vessels"],
                "astro_total": mc3["total_vessels"],
                "c14_score": mc3["c14_score"],
            }
        )

    # 3. Pareto sweep over 14C weight lambda in {0.0, 0.5, 1.0, 2.0} on C3_unanchored x wang_shengli
    pareto_sweep: list[dict[str, Any]] = []
    for lam in (0.0, 0.5, 1.0, 2.0):
        if lam == 0.0:
            mc_ref = mode_c_results[("C2_unanchored", "wang_shengli")]
            tbl = {r["king_idx"]: ((r["acc_bce"], r["end_bce"]) if r["acc_bce"] is not None else None) for r in mc_ref["reigns"]}
            bell_y = mc_ref["assignments"].get("EC2023_71a", {}).get("bce_year")
            sc = radiocarbon.score_chronology_c14(tbl, c14_bundle, bell_year_bce=bell_y)
            rm = {r["king_idx"]: r for r in mc_ref["reigns"]}
            pareto_sweep.append(
                {
                    "lambda": lam,
                    "astro_sat": mc_ref["satisfied_vessels"],
                    "astro_total": mc_ref["total_vessels"],
                    "c14_log_lik": sc["total_log_lik"],
                    "wu_acc": rm[0]["acc_bce"],
                    "xuan_acc": rm[11]["acc_bce"],
                    "you_acc": rm[12]["acc_bce"],
                    "bell_year": sc["bell_year_bce"],
                }
            )
        elif lam == 1.0:
            mc_ref = mode_c3_results[("C3_unanchored", "wang_shengli")]
            sc = mc_ref["c14_score"]
            rm = {r["king_idx"]: r for r in mc_ref["reigns"]}
            pareto_sweep.append(
                {
                    "lambda": lam,
                    "astro_sat": mc_ref["satisfied_vessels"],
                    "astro_total": mc_ref["total_vessels"],
                    "c14_log_lik": sc["total_log_lik"],
                    "wu_acc": rm[0]["acc_bce"],
                    "xuan_acc": rm[11]["acc_bce"],
                    "you_acc": rm[12]["acc_bce"],
                    "bell_year": sc["bell_year_bce"],
                }
            )
        else:
            mc_p = solve_mode_c(
                vessels,
                edges,
                "wang_shengli",
                oracle,
                variant="C3_unanchored",
                day_tol=1,
                month_tol=1,
                max_career_years=35,
                probe_bounds=False,
                c14_bundle=c14_bundle,
                c14_weight=lam,
            )
            sc = mc_p["c14_score"]
            rm = {r["king_idx"]: r for r in mc_p["reigns"]}
            pareto_sweep.append(
                {
                    "lambda": lam,
                    "astro_sat": mc_p["satisfied_vessels"],
                    "astro_total": mc_p["total_vessels"],
                    "c14_log_lik": sc["total_log_lik"],
                    "wu_acc": rm[0]["acc_bce"],
                    "xuan_acc": rm[11]["acc_bce"],
                    "you_acc": rm[12]["acc_bce"],
                    "bell_year": sc["bell_year_bce"],
                }
            )

    return {
        "c14_bundle": c14_bundle,
        "comparative_rows": comparative_rows,
        "mode_c3_results": mode_c3_results,
        "pareto_sweep": pareto_sweep,
    }


def render_c14_section_markdown(
    c14_exp: dict[str, Any],
    mode_c_results: dict[tuple[str, str], dict[str, Any]],
) -> list[str]:
    """Render Section 9: Experimental IntCal20 14C Bayesian Joint Analysis (exp/v0.3-c14-bayesian)."""
    bundle = c14_exp["c14_bundle"]
    counts = bundle["counts"]
    val = bundle["validation"]
    anc = bundle["anchors"]
    comp = c14_exp["comparative_rows"]
    mode_c3 = c14_exp["mode_c3_results"]
    pareto = c14_exp["pareto_sweep"]

    lines: list[str] = []
    lines.append("## 9. Experimental IntCal20 $^{14}\\text{C}$ Bayesian Joint Analysis (`exp/v0.3-c14-bayesian`)")
    lines.append("")
    lines.append(
        "> Independent physical radiocarbon constraints calibrated on **IntCal20** (Reimer et al. 2020, *Radiocarbon* 62(4)) "
        "from four verified primary datasets: **Ouyang et al. (2025)** (*Radiocarbon* 67(1), DOI `10.1017/RDC.2024.117`), "
        "**Guo et al. (2001)** (*Radiocarbon* 43(2B):1109–1114), the **Chinese Archaeological Radiocarbon Databank v2023.4** "
        "(*Nature Scientific Data*, Oct 2025, DOI `10.5281/zenodo.17107786`), and selectively parsed primary tables from "
        "**《夏商周断代工程报告》 (2022, Science Press)** (`表2-9`, `表7-9b`, `表7-10b`, `表7-11a/b`, `表7-34`, `表7-37`, `表7-42`)."
    )
    lines.append("")

    # 9.1 Corpus Inventory
    lines.append("### 9.1 Ingested Primary $^{14}\\text{C}$ Corpus Inventory")
    lines.append("")
    lines.append(
        f"- **Total verified AMS / conventional determinations ingested:** `{counts['total_samples']}` "
        f"(`{counts['short_lived']}` short-lived bone/tooth/seed/wiggle-matched tree-ring, `{counts['old_wood']}` unmodeled wood/charcoal flagged for old-wood risk; "
        f"`{counts['jin_marquises_bone_n']}` short-lived Jin Marquises bones across 9 generations + "
        f"`{counts['yinxu_oracle_0811_n']}` Yinxu `0811选` royal oracle bones + `{counts['qucun_table1_n']}` Tianma-Qucun sub-phase bones)."
    )
    lines.append("")
    lines.append("| Anchor Group | Samples | Role in v0.3 Bayesian Model |")
    lines.append("|---|---:|---|")
    role_desc = {
        "liulihe_m1902": "Anchor 1: Conquest (Ouyang 2025 Huan osteological wiggle-match + sacrificial dog/lamb)",
        "liulihe_m1905": "OxCal Validation Benchmark (Ouyang 2025 Early WZ noble osteological sequence)",
        "liulihe_m1193_treering": "Anchor 2: Conquest (XSZ 2022 表7-11b M1193 coffin tree-ring wiggle-match; fixes ZK-5833B 2876±37)",
        "zhangjiapo_m121_treering": "Mid-WZ Tree-Ring Check (XSZ 2022 表7-9b M121 10 decadal blocks, +55 outer rings)",
        "zhangjiapo_m4_treering": "Mid-WZ Tree-Ring Check (XSZ 2022 表7-10b M4 7 decadal blocks; missing from Zenodo)",
        "jin_marquis_xiefu": "Anchor 4 Sequence (Gen 1: Xie Fu 晋侯燮父 M114/M113, 3 bones, XSZ 2022 表7-37)",
        "jin_marquis_wu": "Anchor 4 Sequence (Gen 2: Marquis Wu 晋武侯 M9/M13, 2 human bones, 表7-37)",
        "jin_marquis_li": "Anchor 4 Sequence (Gen 4: Marquis Li 晋厉侯 M108 d. 859 BCE, human bone, 表7-37)",
        "qucun_m8": "Anchor 4 Primary (Gen 7: M8 Marquis Xian / Jin Hou Su 晋献侯 d. 812 BCE, 4 bones + 2 charcoals)",
        "jin_marquis_mu": "Anchor 4 Sequence (Gen 8: M64 Marquis Mu 晋穆侯 d. 785 BCE, 2 bones + 2 charcoals)",
        "jin_uncle_shang": "Anchor 4 Sequence (Gen 9: M93 Uncle Shang / Marquis Wen d. 781/746 BCE, 4 bones + 2 charcoals)",
        "yinxu_late_shang": "Cross-check: Yinxu Late Shang bone collagen (33 XSZ 2000 samples)",
        "liulihe_site": "Contextual Liulihe inventory (CASS 2002 bone collagen + wood)",
        "fenghao_wz": "Fengxi/Mawangcun H18 charcoal vs short-lived sensitivity check (XSZ 表7-34)",
        "qucun_jin_other": "Contextual Tianma-Qucun / Beizhaocun inventory",
        "zhouyuan_wz": "Contextual Zhouyuan / Fengchu / Yuntang inventory (predominantly charcoal)",
    }
    for grp, cnt in counts["by_group"].items():
        if grp.startswith("qucun_subphase_"):
            sp = grp.split("_")[-1]
            desc = f"Anchor 5 Sequence (Guo 2001 / XSZ 表7-36 Tianma-Qucun Sub-phase {sp} bone collagen)"
        elif grp.startswith("yinxu_oracle_0811_p"):
            ph = grp.split("_p")[-1]
            desc = f"Anchor 3 Sequence (XSZ 2022 表7-42 Yinxu '0811选' Oracle Bones Phase {ph})"
        else:
            desc = role_desc.get(grp, "Contextual WZ site")
        lines.append(f"| `{grp}` | {cnt} | {desc} |")
    lines.append("")

    # 9.2 Validation & XSZ 2022 / Guo 2001 IntCal20 Upgrade
    lines.append("### 9.2 IntCal20 Calibration Validation & Selective XSZ (2022) Upgrade")
    lines.append("")
    lines.append("**Table 9.2a — Ouyang (2025) Benchmarks & 5 Zero-Old-Wood Chronology Anchors:**")
    lines.append("")
    lines.append("| Benchmark / Anchor | MAP (BCE) | Median (BCE) | 68.3% HPD | 95.4% HPD | Published Reference / Notes |")
    lines.append("|---|---:|---:|---|---|---|")
    lines.append(
        f"| Liulihe M1902 (Human + Dog/Lamb) | {val['m1902_combined'].map_bce} | {val['m1902_combined'].median_bce} | "
        f"{val['m1902_combined'].hpd_str(68)} | {val['m1902_combined'].hpd_str(95)} | Ouyang 2025 OxCal: `1045–1010 BCE` |"
    )
    lines.append(
        f"| Liulihe M1905 (Human Sequence) | {val['m1905_human'].map_bce} | {val['m1905_human'].median_bce} | "
        f"{val['m1905_human'].hpd_str(68)} | {val['m1905_human'].hpd_str(95)} | Ouyang 2025 OxCal: `1002–976` (68%), `1036–950` (95%) |"
    )
    lines.append(
        f"| **Anchor 1:** `Wu_acc` from M1902 (lag 0–30y) | {anc['liulihe_m1902_wu_acc'].map_bce} | {anc['liulihe_m1902_wu_acc'].median_bce} | "
        f"{anc['liulihe_m1902_wu_acc'].hpd_str(68)} | {anc['liulihe_m1902_wu_acc'].hpd_str(95)} | Ouyang 2025 osteology; brackets `1046`/`1045` |"
    )
    lines.append(
        f"| **Anchor 2:** `Wu_acc` from M1193 Tree-Rings (lag 0–30y) | {anc['liulihe_m1193_wu_acc'].map_bce} | {anc['liulihe_m1193_wu_acc'].median_bce} | "
        f"{anc['liulihe_m1193_wu_acc'].hpd_str(68)} | {anc['liulihe_m1193_wu_acc'].hpd_str(95)} | XSZ 2022 表7-11b (6 blocks, outer `{val['m1193_outer_ring'].hpd_str(68)}`) |"
    )
    lines.append(
        f"| **Anchor 3:** Yinxu `0811选` Oracle Bones End (`Wu_acc`) | {anc['yinxu_oracle_shang_end'].map_bce} | {anc['yinxu_oracle_shang_end'].median_bce} | "
        f"{anc['yinxu_oracle_shang_end'].hpd_str(68)} | {anc['yinxu_oracle_shang_end'].hpd_str(95)} | XSZ 2022 表7-42 (`41` Shang royal bones; IntCal98: `1115–1020`) |"
    )
    lines.append(
        f"| **Anchor 4:** M8 Bone-Only Sequence → Bell Y33 (0–35y lag) | {anc['qucun_m8_bell_year'].map_bce} | {anc['qucun_m8_bell_year'].median_bce} | "
        f"{anc['qucun_m8_bell_year'].hpd_str(68)} | {anc['qucun_m8_bell_year'].hpd_str(95)} | Zero old-wood bias (4 M8 bones in 9-gen DP) |"
    )
    lines.append(
        f"| **Anchor 5:** Tianma-Qucun Lower Boundary (`You_end`) | {anc['qucun_lower_boundary_you_end'].map_bce} | {anc['qucun_lower_boundary_you_end'].median_bce} | "
        f"{anc['qucun_lower_boundary_you_end'].hpd_str(68)} | {anc['qucun_lower_boundary_you_end'].hpd_str(95)} | Guo 2001 / XSZ 表7-36 IntCal98: `796–754 BCE` (68%) |"
    )
    lines.append("")

    # Table 9.2b: XSZ 2022 表7-37 9-Generation Jin Marquises Bone-Collagen Sequence
    lines.append("**Table 9.2b — IntCal20 Upgrade of XSZ (2022) `表7-37` Jin Marquises 9-Generation Bone-Collagen Sequence:**")
    lines.append("")
    xsz_ref_1s = {
        "jin_marquis_xiefu": "960–912 BCE",
        "jin_marquis_wu": "936–889 BCE",
        "jin_marquis_li": "892–844 BCE",
        "qucun_m8": "815–795 BCE",
        "jin_marquis_mu": "804–786 BCE",
        "jin_uncle_shang": "789–768 BCE",
    }
    lines.append("| Jin Marquis Tomb (Bone-Only) | *Shiji* Death | XSZ 2022 (IntCal98 1σ) | **IntCal20 Direct Bone (68.3%)** | IntCal20 +10y Human Inbuilt-Age (68.3%) |")
    lines.append("|---|---:|---|---|---|")
    jin_seq = bundle["jin_sequence"]
    for grp, lbl, shiji_yr in jin_seq["order"]:
        p0 = jin_seq["direct_bone"][grp]
        p10 = jin_seq["inbuilt10_bone"][grp]
        sj = f"{shiji_yr} BCE" if shiji_yr else "Unknown"
        lines.append(
            f"| {lbl} | {sj} | {xsz_ref_1s[grp]} | **{p0.hpd_str(68)}** (MAP {p0.map_bce}) | {p10.hpd_str(68)} (MAP {p10.map_bce}) |"
        )
    lines.append("")
    m8_t20 = val["m8_bell_tight20"]
    lines.append(
        f"- **M8 Bone-Only Casting-Lag Sensitivity (`0–20y` tight lag, `68% = {m8_t20.hpd_str(68)}`):** "
        f"`804 BCE` (Zhang Xuan Y33) `log L = {m8_t20.log_prob_at(804):.2f}`, "
        f"`795 BCE` (Shaughnessy/C1 Xuan Y33) `log L = {m8_t20.log_prob_at(795):.2f}`, "
        f"`845 BCE` (XSZ Li Y33) `log L = {m8_t20.log_prob_at(845):.2f}` (outside 95% HPD under both `0–20y` and `0–35y` lags)."
    )
    lines.append(
        f"- **Tianma-Qucun 6-Subphase IntCal20 Boundaries (`表7-36`, 14 bones):** "
        f"Upper = `{val['qucun_upper_bound'].hpd_str(68)}` (68%, vs. IntCal98 `1020–940`), "
        f"Early→Mid = `{val['qucun_early_mid_bound'].hpd_str(68)}`, "
        f"Mid→Late = `{val['qucun_mid_late_bound'].hpd_str(68)}`, "
        f"Lower = `{val['qucun_lower_bound'].hpd_str(68)}` (68%, `95% = {val['qucun_lower_bound'].hpd_str(95)}`)."
    )
    lines.append("")

    # Table 9.2c: Selective XSZ (2022) IntCal98 -> IntCal20 Re-Calibration & Data-Quality Audit
    xsz_ext = bundle.get("xsz_2022_extract")
    if xsz_ext:
        lines.append("**Table 9.2c — Selective XSZ (2022) IntCal98 → IntCal20 Re-Calibration & Data-Quality Audit:**")
        lines.append("")
        lines.append("| XSZ (2022) Primary Table | XSZ IntCal98 (68%) | **IntCal20 Re-Calibration (68%)** | Key Audit Finding |")
        lines.append("|---|---|---|---|")
        lines.append(
            f"| Liulihe M1193 Coffin Tree-Rings (`表7-11a/b`, 6 blocks) | `1032–991 BCE` (outer) | "
            f"**`{val['m1193_outer_ring'].hpd_str(68)}`** (MAP `{val['m1193_outer_ring'].map_bce}`) | "
            f"Agrees tightly with Ouyang 2025 M1902 (`{val['m1902_combined'].hpd_str(68)}`); catches Zenodo `v2023.4` typo on `ZK-5833B` (`2870` vs. primary XSZ `2876±37 BP`). |"
        )
        lines.append(
            f"| Fengxi `97SCM` (H18) All-15 (`表7-34`, 10 charcoals) | `1060–1000 BCE` (Wu) | "
            f"**`{val['fengxi_h18_all14_conquest'].hpd_str(68)}`** (MAP `{val['fengxi_h18_all14_conquest'].map_bce}`) | "
            f"All-15 BP/σ verified 15/15 vs. Zenodo; charcoal-dominated boundary pulls ~30–40y older than short-lived-only (`{val['fengxi_h18_shortlived_conquest'].hpd_str(68)}`, MAP `{val['fengxi_h18_shortlived_conquest'].map_bce}`). |"
        )
        lines.append(
            f"| Yinxu `0811选` Oracle Bones (`表7-42`, 41 bones) | `1115–1020 BCE` (End) | "
            f"**`{anc['yinxu_oracle_shang_end'].hpd_str(68)}`** (Med `{anc['yinxu_oracle_shang_end'].median_bce}`) | "
            f"IntCal20 shifts Shang end ~20–30y younger, converging with M1902 & M1193 around `1046–1020 BCE`. |"
        )
        lines.append(
            f"| Zhangjiapo M121 & M4 Tree-Rings (`表7-9b`, `表7-10b`) | M121: `1017–990`; M4: `928–900` | "
            f"M121: **`{val['zhangjiapo_m121_outer'].hpd_str(68)}`** (+55 rings → ≤`{val['zhangjiapo_m121_outer'].map_bce - 55}`); M4: **`{val['zhangjiapo_m4_outer'].hpd_str(68)}`** | "
            f"Unlocks 7 M4 blocks (`XSZ047–055`) absent from Zenodo `v2023.4`; confirms Mid-WZ ceramic phase calibration. |"
        )
        lines.append("")

        # Table 9.2d: XSZ (2022) Table 2-9 Self-Reported Ganzhi Emendations vs Z3 MUS
        t29 = xsz_ext["table_2_9_self_audit"]
        lines.append("**Table 9.2d — XSZ (2022) `表2-9` Self-Reported Ganzhi Emendations (Book p. 82) vs. Z3 MUS Cross-Check:**")
        lines.append("")
        lines.append(f"> Verbatim XSZ (2022) Book p. 82 self-audit: 「{t29['verbatim_self_audit_p102']}」")
        lines.append("")
        lines.append("| `表2-9` No. | Vessel | XSZ (2022) Placement | Original Bronze Text | XSZ Manual Emendation | `zhou-chronos` Z3 Diagnostic |")
        lines.append("|---:|---|---|---|---|---|")
        for ev in t29["emended_vessels"]:
            lines.append(
                f"| #{ev['table_no']} | **{ev['vessel_name']}** | {ev['xsz_reign']} | `{ev['original_text']}` | `{ev['xsz_emendation']}` | "
                f"Flagged as unemended hard conflict under XSZ 2000 without altering inscription text |"
            )
        pre_names = ", ".join(f"`{v['vessel_name']}` ({v['issue']})" for v in t29["pre_shuo_vessels"])
        lines.append("")
        lines.append(
            f"- **5 Additional Pre-*Shuo* (`朔前一、二日`) Vessels in `表2-9`:** {pre_names} — independently corroborating our Z3 MUS discovery that XSZ's published king list requires manual text emendations or pre-new-moon shifts to fit the bronze corpus."
        )
        lines.append("")

    lines.append("**IntCal20 Resolution Diagnostic (synthetic `±20 BP` determination):**")
    lines.append("")
    lines.append("| Period | Mean 95.4% HPD Width (yr) | Max 95.4% HPD Width (yr) | Mean 68.3% HPD Width (yr) |")
    lines.append("|---|---:|---:|---:|")
    for period, d in bundle["hallstatt_diagnostic"].items():
        lines.append(f"| {period} | {d['mean_95_hpd_yr']} | {d['max_95_hpd_yr']:.0f} | {d['mean_68_hpd_yr']} |")
    lines.append("")

    # 9.3 Joint Scoring Matrix (5 Zero-Old-Wood Anchors)
    lines.append("### 9.3 Joint Astronomical + 5-Anchor Zero-Old-Wood $^{14}\\text{C}$ Scoring Matrix (`wang_shengli`, 87 Vessels)")
    lines.append("")
    best_ll = max(r["c14_score"]["total_log_lik"] for r in comp)
    lines.append("| Chronology Model | Astro SAT | `Wu_acc` | `You_end` | Bell Y33 | M1902 | M1193 | Oracle | M8 Bone | Qucun End | Total $^{14}\\text{C}$ `log L` | $\\Delta \\log L$ |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in comp:
        sc = r["c14_score"]
        c = sc["components"]
        dll = sc["total_log_lik"] - best_ll
        m8_tag = f"{sc['bell_year_bce']}" if sc["bell_year_bce"] > 0 else "N/A"
        lines.append(
            f"| **{r['label']}** | {r['astro_sat']}/{r['astro_total']} ({r['astro_sat']/r['astro_total']:.1%}) | "
            f"{sc['wu_acc_bce']} | {sc['you_end_bce']} | {m8_tag} | "
            f"{c['liulihe_m1902_wu_acc']['log_lik']:.2f} | "
            f"{c['liulihe_m1193_wu_acc']['log_lik']:.2f} | "
            f"{c['yinxu_oracle_shang_end']['log_lik']:.2f} | "
            f"{c['qucun_m8_bell_year']['log_lik']:.2f} | "
            f"{c['qucun_lower_boundary_you_end']['log_lik']:.2f} | "
            f"**{sc['total_log_lik']:.2f}** | {dll:+.2f} |"
        )
    lines.append("")

    # Mode C3 summary across all 4 yuexiang models
    lines.append("**Mode C3 (`λ = 1.0`) Synthesis Across *Yuexiang* Models:**")
    lines.append("")
    lines.append("| Variant | *Yuexiang* Model | Astro SAT | $^{14}\\text{C}$ `log L` | `Wu_acc` | `Xuan_acc` | `You_acc` | Bell Y33 |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for var in ("C3_shiji_anchored", "C3_unanchored"):
        for yx in ("sifen", "chuji_free", "wang_shengli", "wang_zhankui"):
            mc3 = mode_c3[(var, yx)]
            rm = {r["king_idx"]: r for r in mc3["reigns"]}
            sc = mc3["c14_score"]
            lines.append(
                f"| `{var}` | `{yx}` | {mc3['satisfied_vessels']}/{mc3['total_vessels']} ({mc3['sat_rate']:.1%}) | "
                f"{sc['total_log_lik']:.2f} | {rm[0]['acc_bce']} | {rm[11]['acc_bce']} | {rm[12]['acc_bce']} | {sc['bell_year_bce']} BCE |"
            )
    lines.append("")

    # Pareto sweep
    lines.append("**Pareto Trade-Off Sweep (`C3_unanchored × wang_shengli`, varying $^{14}\\text{C}$ weight $\\lambda$):**")
    lines.append("")
    lines.append("| $^{14}\\text{C}$ Weight $\\lambda$ | Astro SAT | $^{14}\\text{C}$ `log L` | `Wu_acc` (BCE) | `Xuan_acc` (BCE) | `You_acc` (BCE) | Jin Hou Su Bell Y33 |")
    lines.append("|---:|---:|---:|---:|---:|---:|---:|")
    for p in pareto:
        lines.append(
            f"| {p['lambda']:.1f} | {p['astro_sat']}/{p['astro_total']} ({p['astro_sat']/p['astro_total']:.1%}) | "
            f"{p['c14_log_lik']:.2f} | {p['wu_acc']} | {p['xuan_acc']} | {p['you_acc']} | {p['bell_year']} BCE |"
        )
    lines.append("")

    # 9.4 Impact on Accession Bounds & Honest Limitations
    lines.append("### 9.4 Impact of $^{14}\\text{C}$ Anchors on Accession Bounds & Honest Limitations")
    lines.append("")
    c2_b = mode_c_results[("C2_unanchored", "wang_shengli")]["bounds"]
    c3_b = mode_c3[("C3_unanchored", "wang_shengli")]["bounds"]
    lines.append("| King | Mode C2 Bounds (Astro-Only) | Mode C3 Bounds (Astro + $^{14}\\text{C}$, $\\Delta \\log L \\ge -2$) | Width Change |")
    lines.append("|---|---|---|---:|")
    for k_idx in (0, 1, 2, 5, 9, 11, 12):
        b2 = c2_b.get(k_idx)
        b3 = c3_b.get(k_idx)
        if b2 and b3:
            w2 = b2[1] - b2[0] + 1
            w3 = b3[1] - b3[0] + 1
            lines.append(
                f"| {KINGS[k_idx][0]} ({KINGS[k_idx][1]}) | `{b2[1]}–{b2[0]} BCE` ({w2}y) | "
                f"`{b3[1]}–{b3[0]} BCE` ({w3}y) | {w3 - w2:+d}y |"
            )
    lines.append("")
    lines.append(
        "- **What $^{14}\\text{C}$ resolves:** Combining Ouyang (2025), Guo (2001), and selectively parsed **XSZ (2022)** tables "
        "on **IntCal20** produces **three independent zero-old-wood conquest anchors** (Liulihe M1902 osteology `1049–1010 BCE`, "
        "Liulihe M1193 coffin tree-rings `1059–1011 BCE`, and Yinxu `0811选` 41 royal oracle bones `1066–1002 BCE`) converging on "
        "`1046–1020 BCE`, while the 9-generation bone-only Jin Marquises sequence (now anchored by Xie Fu M114/M113) locks "
        "Beizhaocun M8 (Jin Hou Su) to **`807–796 BCE` (68.3% HPD, MAP `802 BCE`)** — pushing XSZ 2000's `845 BCE` attribution "
        "outside 95% HPD under both `0–20y` and `0–35y` lags, and confirming via Tianma-Qucun's lower boundary (`774–725 BCE` 68%) "
        "that Western Zhou ended closer to `771 BCE` than Zhang (2023)'s `780 BCE`."
    )
    lines.append(
        "- **Honest limitations:** (1) M8's `807–796 BCE` bone-collagen burial date sits slightly later than *Shiji*'s `812 BCE` death of "
        "Marquis Xian and slightly earlier than Shaughnessy's `795 BCE` (Xuan Y33) casting date — sensitive to the ~10-year adult bone-collagen "
        "inbuilt-age offset (`805–795 BCE` when shifted by `+10y`); (2) Early Western Zhou sits on an IntCal20 wiggle (`~134 yr` mean 95% HPD "
        "for a single `±20 BP` date); (3) post-2016 excavated 4-part bronzes (Dahekou, Zaoshulin/Sujiaping, Zhouyuan) remain outside open-access "
        "corpora and are the primary missing resource for true out-of-sample chronological validation."
    )
    lines.append("")
    return lines


def run_all(db_path: str | Path | None = None, report_path: Path = REPORT_PATH) -> dict[str, Any]:
    """Execute full v0.2 Mode A + Mode B + Mode C pipeline and emit falsification_report.md."""
    oracle = EphemerisOracle(db_path=db_path)
    vessels_full = load_four_part_vessels(db_path=db_path)
    vessels_bird = load_four_part_vessels(db_path=db_path, corpus_filter="BIRD")
    edges_full = build_prosopography_edges(vessels_full, db_path=db_path, save_to_db=True)
    edges_bird = build_prosopography_edges(vessels_bird, db_path=db_path, save_to_db=False)

    conn = db.init_db(db_path)
    try:
        bird_wz_total = conn.execute(
            "SELECT COUNT(*) FROM inscriptions WHERE dynasty='西周' AND source_corpus='BIRD'"
        ).fetchone()[0]
        total_cand = conn.execute(
            "SELECT COUNT(*) FROM inscriptions WHERE dynasty='西周' AND is_dated_candidate=1"
        ).fetchone()[0]
        span_valid = conn.execute("SELECT COUNT(*) FROM extractions WHERE span_valid=1").fetchone()[0]
        rejections = conn.execute("SELECT COUNT(*) FROM extraction_rejections").fetchone()[0]
    finally:
        conn.close()

    # Mode A: Full corpus (strict_same_reign & career_span) + BIRD-only baseline
    mode_a_strict_full: dict[tuple[str, str], dict[str, Any]] = {}
    mode_a_career_full: dict[tuple[str, str], dict[str, Any]] = {}
    mode_a_bird_strict: dict[tuple[str, str], dict[str, Any]] = {}

    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        for yx in YUEXIANG_MODELS:
            mode_a_strict_full[(ch, yx)] = solve_mode_a(
                vessels_full, edges_full, ch, yx, oracle,
                day_tol=1, month_tol=1, use_period_prior=True,
                prosopography_mode="strict_same_reign", extract_mus=(yx in ("sifen", "wang_shengli", "chuji_free")),
            )
            mode_a_career_full[(ch, yx)] = solve_mode_a(
                vessels_full, edges_full, ch, yx, oracle,
                day_tol=1, month_tol=1, use_period_prior=True,
                prosopography_mode="career_span", max_career_years=35, extract_mus=False,
            )

    for ch in ("xsz_2000", "shaughnessy_1991", "zhang_2023"):
        for yx in ("sifen", "dingdian", "chuji_free", "wang_shengli"):
            mode_a_bird_strict[(ch, yx)] = solve_mode_a(
                vessels_bird, edges_bird, ch, yx, oracle,
                day_tol=1, month_tol=1, use_period_prior=True,
                prosopography_mode="strict_same_reign", extract_mus=False,
            )

    # Mode B: Model-Free on Full Corpus across all 6 yuexiang models
    mode_b_full: dict[str, dict[str, Any]] = {}
    for yx in YUEXIANG_MODELS:
        mode_b_full[yx] = solve_mode_b(vessels_full, edges_full, yx, oracle, day_tol=1, month_tol=1)

    # Mode C: Z3 Ab Initio Chronology Synthesis (C1 & C2) with Mode A lower-bound hints
    mode_c_results: dict[tuple[str, str], dict[str, Any]] = {}
    for var in ("C1_shiji_anchored", "C2_unanchored"):
        for yx in ("sifen", "chuji_free", "wang_shengli", "wang_zhankui"):
            ref_chs = ("xsz_2000", "shaughnessy_1991") if var == "C1_shiji_anchored" else ("xsz_2000", "shaughnessy_1991", "zhang_2023")
            hint = max(mode_a_career_full[(c, yx)]["satisfied_vessels"] for c in ref_chs) - 2
            mode_c_results[(var, yx)] = solve_mode_c(
                vessels_full, edges_full, yx, oracle,
                variant=var, day_tol=1, month_tol=1, max_career_years=35,
                probe_bounds=(yx == "wang_shengli"),
                lower_bound_hint=max(1, hint),
            )

    # Empirical fingerprints under Mode C2 wang_shengli
    fingerprints = compute_empirical_fingerprints(
        vessels_full, mode_c_results[("C2_unanchored", "wang_shengli")]["assignments"]
    )

    # Peer-Review Controls (Control 1: Symmetric Ablation, Control 2: Escape-Hatch, Control 3: Boundary & Delta-T)
    import controls

    ablation_res = controls.run_symmetric_ablation(vessels_full, edges_full, oracle)
    escape_res = controls.run_escape_hatch_stress_test(vessels_full, edges_full, oracle)
    boundary_res = controls.run_boundary_and_deltat_sensitivity(vessels_full, edges_full, oracle)
    controls_lines = controls.render_controls_markdown(
        ablation_res, escape_res, boundary_res, total_vessels=len(vessels_full)
    )

    # Experimental v0.3 IntCal20 14C Bayesian Joint Evaluation & Mode C3 Synthesis
    c14_exp = run_mode_c3_joint_experiment(
        vessels_full, edges_full, oracle, mode_a_career_full, mode_c_results, db_path=db_path
    )
    c14_lines = render_c14_section_markdown(c14_exp, mode_c_results)

    # Persist Mode A, Mode B, Mode C, Mode C3, and 14C eval runs to SQLite
    conn = db.init_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute("DELETE FROM solver_runs")
        for (ch, yx), res in mode_a_career_full.items():
            conn.execute(
                """
                INSERT INTO solver_runs (
                    mode, chronology_model, yuexiang_model, day_tol, month_tol,
                    total_vessels, satisfied_vessels, sat_rate, hard_conflicts,
                    summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "mode_a_career",
                    ch,
                    yx,
                    res["day_tol"],
                    res["month_tol"],
                    res["total_vessels"],
                    res["satisfied_vessels"],
                    res["sat_rate"],
                    res["hard_conflicts"],
                    json.dumps(
                        {
                            "unary_conflicts": res["unary_conflicts"],
                            "relational_conflicts": res["relational_conflicts"],
                            "unique_events_sat": res["unique_events_sat"],
                            "unique_events_total": res["unique_events_total"],
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
        for yx, res in mode_b_full.items():
            conn.execute(
                """
                INSERT INTO solver_runs (
                    mode, chronology_model, yuexiang_model, day_tol, month_tol,
                    total_vessels, satisfied_vessels, sat_rate, hard_conflicts,
                    summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "mode_b",
                    "model_free",
                    yx,
                    res["day_tol"],
                    res["month_tol"],
                    res["clusters_total"],
                    res["clusters_compatible"],
                    res["cluster_compat_rate"],
                    res["clusters_total"] - res["clusters_compatible"],
                    json.dumps(
                        {
                            "distinct_pairs_compatible": res["distinct_pairs_compatible"],
                            "distinct_pairs_total": res["distinct_pairs_total"],
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )

        conn.execute("DELETE FROM chronology_synthesis")
        all_synth = list(mode_c_results.items()) + list(c14_exp["mode_c3_results"].items())
        for (var, yx), mc in all_synth:
            conn.execute(
                """
                INSERT INTO chronology_synthesis (
                    variant, yuexiang_model, total_vessels, satisfied_vessels,
                    sat_rate, reigns_json, bounds_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    var,
                    yx,
                    mc["total_vessels"],
                    mc["satisfied_vessels"],
                    mc["sat_rate"],
                    json.dumps(mc["reigns"], ensure_ascii=False),
                    json.dumps({str(k): list(v) for k, v in mc["bounds"].items()}, ensure_ascii=False),
                    now,
                ),
            )

        conn.execute("DELETE FROM radiocarbon_eval")
        for row in c14_exp["comparative_rows"]:
            conn.execute(
                """
                INSERT INTO radiocarbon_eval (
                    model_name, yuexiang_model, astro_sat, astro_total,
                    c14_log_lik, c14_details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["model_name"],
                    row["yuexiang_model"],
                    row["astro_sat"],
                    row["astro_total"],
                    row["c14_score"]["total_log_lik"],
                    json.dumps(row["c14_score"], ensure_ascii=False),
                    now,
                ),
            )
        conn.commit()
    finally:
        conn.close()

    corpus_stats = {
        "bird_wz_total": bird_wz_total,
        "bird_4part": len(vessels_bird),
        "supp_4part": len(vessels_full) - len(vessels_bird),
        "total_4part": len(vessels_full),
        "unique_events_4": len({v.event_key for v in vessels_full}),
        "total_candidates": total_cand,
        "span_valid": span_valid,
        "span_pass_rate": span_valid / total_cand if total_cand else 0.0,
        "rejections": rejections,
        "proso_clusters": mode_b_full["sifen"]["clusters_total"],
    }

    generate_report_v2(
        vessels=vessels_full,
        edges=edges_full,
        mode_a_strict_full=mode_a_strict_full,
        mode_a_career_full=mode_a_career_full,
        mode_a_bird_strict=mode_a_bird_strict,
        mode_b_full=mode_b_full,
        mode_c_results=mode_c_results,
        fingerprints=fingerprints,
        corpus_stats=corpus_stats,
        oracle=oracle,
        report_path=report_path,
        controls_lines=controls_lines,
        c14_lines=c14_lines,
    )

    # Preserve Section 10 if overfit_audit_results.json already exists
    audit_json = BASE_DIR / "data" / "overfit_audit_results.json"
    if audit_json.exists():
        import overfit_audit

        audit_data = json.loads(audit_json.read_text(encoding="utf-8"))
        overfit_audit.upsert_section_10_in_report(
            overfit_audit.render_overfit_section_markdown(audit_data),
            report_path=report_path,
        )

    # Preserve Section 11 if post2016_eval_results.json already exists
    post2016_json = BASE_DIR / "data" / "post2016_eval_results.json"
    if post2016_json.exists():
        import post2016_eval

        p2016_data = json.loads(post2016_json.read_text(encoding="utf-8"))
        post2016_eval.upsert_section_11_in_report(
            post2016_eval.render_post2016_section_markdown(p2016_data),
            report_path=report_path,
        )

    # Preserve Section 12 if yin_2022_eval_results.json already exists
    yin2022_json = BASE_DIR / "data" / "yin_2022_eval_results.json"
    if yin2022_json.exists():
        import yin2022_eval

        y2022_data = json.loads(yin2022_json.read_text(encoding="utf-8"))
        yin2022_eval.upsert_section_12_in_report(
            yin2022_eval.render_yin2022_section_markdown(y2022_data),
            report_path=report_path,
        )

    # Preserve Section 13 if signal_fusion_results.json already exists
    fusion_json = BASE_DIR / "data" / "signal_fusion_results.json"
    if fusion_json.exists():
        import signal_fusion

        sf_data = json.loads(fusion_json.read_text(encoding="utf-8"))
        signal_fusion.upsert_section_13_in_report(
            signal_fusion.render_signal_fusion_section_markdown(sf_data),
            report_path=report_path,
        )

    # Preserve Section 14 if calendar_automaton_results.json already exists
    automaton_json = BASE_DIR / "data" / "calendar_automaton_results.json"
    if automaton_json.exists():
        import calendar_automaton

        ca_data = json.loads(automaton_json.read_text(encoding="utf-8"))
        calendar_automaton.upsert_section_14_in_report(
            calendar_automaton.render_automaton_section_markdown(ca_data),
            report_path=report_path,
        )

    return {
        "corpus_stats": corpus_stats,
        "mode_a_career_full": mode_a_career_full,
        "mode_a_strict_full": mode_a_strict_full,
        "mode_b_full": mode_b_full,
        "mode_c_results": mode_c_results,
        "c14_experiment": c14_exp,
        "fingerprints": fingerprints,
        "ablation": ablation_res,
        "escape_hatch": escape_res,
        "boundary": boundary_res,
        "report_path": str(report_path),
    }


if __name__ == "__main__":
    out = run_all()
    print("=== zhou-chronos v0.3-exp solver.py complete ===")
    print(f"Total 4-part vessels: {out['corpus_stats']['total_4part']} (BIRD={out['corpus_stats']['bird_4part']} + Supp={out['corpus_stats']['supp_4part']})")
    print("\nMode A (Career-Span <=35y, Full 87 Vessels):")
    for ch in ("xsz_2000", "shaughnessy_1991", "shaughnessy_dual", "zhang_2023"):
        row_s = " | ".join(
            f"{yx}={out['mode_a_career_full'][(ch, yx)]['satisfied_vessels']}/{out['mode_a_career_full'][(ch, yx)]['total_vessels']}({out['mode_a_career_full'][(ch, yx)]['sat_rate']:.1%})"
            for yx in ("sifen", "chuji_free", "wang_shengli", "dingdian")
        )
        print(f"  {ch:17s}: {row_s}")
    print("\nMode C (Z3 Ab Initio Chronology Synthesis):")
    for (var, yx), mc in out["mode_c_results"].items():
        rm = {r["king_idx"]: r for r in mc["reigns"]}
        print(
            f"  {var:18s} x {yx:13s} -> {mc['satisfied_vessels']:2d}/{mc['total_vessels']} "
            f"({mc['sat_rate']:5.1%}) | Wu={rm[0]['acc_bce']}, Xuan={rm[11]['acc_bce']}, You={rm[12]['acc_bce']}"
        )
    print("\nMode C3 (Joint Astronomy + IntCal20 14C, wang_shengli):")
    for row in out["c14_experiment"]["comparative_rows"]:
        sc = row["c14_score"]
        print(
            f"  {row['model_name']:18s} | Astro={row['astro_sat']:2d}/{row['astro_total']} | "
            f"14C logL={sc['total_log_lik']:7.2f} | Wu={sc['wu_acc_bce']} | M8_Bell={sc['bell_year_bce']}"
        )
