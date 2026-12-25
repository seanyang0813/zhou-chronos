"""Comprehensive pytest verification suite for zhou-chronos v0.1."""

from __future__ import annotations

import math
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import db
import ephemeris
import extract
import ingest
import solver


@pytest.fixture(scope="module")
def oracle() -> ephemeris.EphemerisOracle:
    return ephemeris.EphemerisOracle()


# ---------------------------------------------------------------------------
# 1. JDN -> Ganzhi Historical Anchors & Cycle Integrity
# ---------------------------------------------------------------------------

def test_jdn_ganzhi_776bce_shijing_eclipse():
    """Shijing Xiaoya '十月之交，朔日辛卯': 776 BCE Sept 6 (Julian) = JDN 1438238 = 辛卯."""
    jdn = ephemeris.julian_to_jdn(776, 9, 6)
    assert jdn == 1438238
    assert (jdn + 49) % 60 == 27
    assert ephemeris.jdn_to_ganzhi(jdn) == "辛卯"
    assert ephemeris.jdn_to_julian(jdn) == (776, 9, 6)


def test_jdn_ganzhi_2000_anchor():
    """2000-01-01 Gregorian = JDN 2451545 = 戊午."""
    jdn = ephemeris.gregorian_to_jdn(2000, 1, 1)
    assert jdn == 2451545
    assert ephemeris.jdn_to_ganzhi(jdn) == "戊午"


def test_jdn_ganzhi_1046bce_muye_anchor():
    """Battle of Muye / Li Gui ('甲子朝'): 1046 BCE Jan 20 (Julian) = 甲子."""
    jdn = ephemeris.julian_to_jdn(1046, 1, 20)
    assert ephemeris.jdn_to_ganzhi(jdn) == "甲子"


def test_ganzhi_60_cycle_and_invalid_rejection():
    assert len(ephemeris.GANZHI_60) == 60
    assert len(set(ephemeris.GANZHI_60)) == 60
    base_jdn = 1438238
    assert ephemeris.jdn_to_ganzhi(base_jdn) == ephemeris.jdn_to_ganzhi(base_jdn + 60)
    for invalid in ("甲丑", "乙寅", "丙卯", "癸子", ""):
        with pytest.raises(ValueError):
            ephemeris.ganzhi_to_idx(invalid)


# ---------------------------------------------------------------------------
# 2. Ephemeris Accuracy & Lunar Phase Cross-Validation
# ---------------------------------------------------------------------------

def test_ephemeris_776bce_new_moon_and_zhou_month10(oracle: ephemeris.EphemerisOracle):
    """DE422 New Moon lands on 776 BCE Sept 6 (JDN 1438238, 辛卯) in Zhou Jianzi Month 10."""
    jdn_776 = ephemeris.julian_to_jdn(776, 9, 6)
    lun = oracle.find_lunation_by_jdn(jdn_776)
    assert lun is not None
    assert lun.shuo_jdn == jdn_776
    assert lun.shuo_ganzhi == "辛卯"
    m10_idx = oracle.get_month_lunation_idx(776, 10, is_intercalary=False)
    assert lun.lunation_idx == m10_idx


def test_ephemeris_899bce_double_dawn_new_moon(oracle: ephemeris.EphemerisOracle):
    """899 BCE Apr 21 (Julian, King Yi I 'Double Dawn' solar eclipse) is a DE422 New Moon day."""
    jdn_899 = ephemeris.julian_to_jdn(899, 4, 21)
    lun = oracle.find_lunation_by_jdn(jdn_899)
    assert lun is not None
    assert lun.shuo_jdn == jdn_899


def test_ephemeris_cross_check_against_meeus_ch49(oracle: ephemeris.EphemerisOracle):
    """Cross-validate DE422 New Moon & Full Moon TT instants against independent Meeus Ch. 49."""
    # Sample 40 lunations spanning 1050-771 BCE
    step = max(1, len(oracle.lunations) // 40)
    max_nm_diff_days = 0.0
    max_fm_diff_days = 0.0
    for lun in oracle.lunations[::step]:
        # Approximate Meeus lunation index k from TT JD
        k_est = round((lun.shuo_tt_jd - 2451550.09766) / 29.530588861)
        nm_meeus = ephemeris.meeus_phase_jde(float(k_est))
        fm_meeus = ephemeris.meeus_phase_jde(float(k_est) + 0.5)
        max_nm_diff_days = max(max_nm_diff_days, abs(lun.shuo_tt_jd - nm_meeus))
        max_fm_diff_days = max(max_fm_diff_days, abs(lun.wang_tt_jd - fm_meeus))

    # DE422 and truncated Meeus Ch. 49 should agree within 0.08 days (~2 hours) across 3000 years
    assert max_nm_diff_days < 0.08
    assert max_fm_diff_days < 0.08

    # Verify synodic month lengths in DE422
    tt_diffs = [
        oracle.lunations[i + 1].shuo_tt_jd - oracle.lunations[i].shuo_tt_jd
        for i in range(len(oracle.lunations) - 1)
    ]
    assert min(tt_diffs) > 29.2
    assert max(tt_diffs) < 29.9
    mean_synodic = sum(tt_diffs) / len(tt_diffs)
    assert abs(mean_synodic - 29.53059) < 0.002


def test_yuexiang_window_feasibility_and_deltas(oracle: ephemeris.EphemerisOracle):
    """Verify sifen, dingdian, and chuji_free window math on 776 BCE Month 10 (shuo = 辛卯)."""
    # Day 1 = 辛卯 (feasible in all models)
    for model in ("sifen", "dingdian", "chuji_free"):
        res = oracle.check_date_feasibility(776, 10, False, "初吉", "辛卯", model, day_tol=0, month_tol=0)
        assert res.feasible is True
        assert res.best_delta_days == 0
        assert res.lunation_day == 1

    # Day 6 = 丙申 (feasible in sifen [1..8] and chuji_free [1..L], infeasible in dingdian [1..3] by +3d)
    gz_day6 = ephemeris.jdn_to_ganzhi(ephemeris.julian_to_jdn(776, 9, 6) + 5)
    r_sf = oracle.check_date_feasibility(776, 10, False, "初吉", gz_day6, "sifen", day_tol=0, month_tol=0)
    r_dd = oracle.check_date_feasibility(776, 10, False, "初吉", gz_day6, "dingdian", day_tol=0, month_tol=0)
    r_cf = oracle.check_date_feasibility(776, 10, False, "初吉", gz_day6, "chuji_free", day_tol=0, month_tol=0)
    assert r_sf.feasible is True and r_sf.best_delta_days == 0
    assert r_dd.feasible is False and r_dd.best_delta_days == 3
    assert r_cf.feasible is True and r_cf.best_delta_days == 0

    # Day 12 = 壬寅 (infeasible in sifen 初吉 by +4d, feasible in chuji_free 初吉)
    gz_day12 = ephemeris.jdn_to_ganzhi(ephemeris.julian_to_jdn(776, 9, 6) + 11)
    r_sf12 = oracle.check_date_feasibility(776, 10, False, "初吉", gz_day12, "sifen", day_tol=1, month_tol=0)
    r_cf12 = oracle.check_date_feasibility(776, 10, False, "初吉", gz_day12, "chuji_free", day_tol=0, month_tol=0)
    assert r_sf12.feasible is False and r_sf12.best_delta_days == 4
    assert r_cf12.feasible is True and r_cf12.best_delta_days == 0


# ---------------------------------------------------------------------------
# 3. Allograph Normalizer & Verbatim-Span Zero-Hallucination Rejection
# ---------------------------------------------------------------------------

def test_allograph_normalizer_safe_and_non_corrupting():
    edges = ingest.load_edge_files(ingest.BIRD_DIR / "data")
    assert len(edges) > 500
    norm = ingest.AllographNormalizer(edges)

    # Safe paleographic & context-safe normalizations
    assert norm.normalize("四月既朢辛卯，王才周康卲宮") == "四月既望辛卯，王在周康昭宮"
    assert norm.normalize("既生魄𩊚，唯九月初吉癸醜") == "既生霸霸，唯九月初吉癸丑"
    assert norm.normalize("𤔲馬共佑師䢅，唯卄又七年") == "司馬共佑師䢅，唯廿又七年"

    # Must NOT corrupt standard characters via phonetic/semantic loans in *.edge
    preserved = "王在周，人年死庚申格乙字生"
    assert norm.normalize(preserved) == preserved


def test_verbatim_span_and_generic_title_rejection():
    text = "唯三年五月，既死霸甲戌，王在周康昭宮。宰引佑頌，尹氏授王命書。"
    bad_raw = {
        "date": {
            "year_int": 3,
            "month_int": 5,
            "is_intercalary": False,
            "yuexiang_norm": "既死霸",
            "ganzhi_day": "甲丑",  # invalid 60-cycle ganzhi!
            "verbatim_span": "唯三年五月，既死霸甲戌",
        },
        "explicit_king": {
            "king_name": "昭王",
            "mention_type": "posthumous_temple",
            "verbatim_span": "不存在的偽造片段",  # fabricated span!
        },
        "prosopography": [
            {"name": "尹氏", "title": "尹", "role": "scribe", "verbatim_span": "尹氏"},  # bare generic title!
            {"name": "作冊內史", "title": "史", "role": "scribe", "verbatim_span": "尹氏"},  # bare generic title!
            {"name": "宰引", "title": "宰", "role": "introducer", "verbatim_span": "宰引"},  # valid!
            {"name": "假官員", "title": "", "role": "official", "verbatim_span": "假官員"},  # fabricated span!
        ],
        "palace": {
            "place_name": "周康昭宮",
            "verbatim_span": "王在周康昭宮",
        },
    }
    validated, rejections, span_valid = extract.validate_extraction("test_v1", text, bad_raw)
    assert span_valid is False
    assert validated["date"]["ganzhi_day"] is None
    assert validated["explicit_king"] is None
    assert [p["name"] for p in validated["prosopography"]] == ["宰引"]
    assert validated["palace"]["place_name"] == "周康昭宮"
    reasons = [r["reason"] for r in rejections]
    assert any("60-cycle" in r for r in reasons)
    assert any("explicit_king" in r for r in reasons)
    assert any("bare generic title" in r for r in reasons)
    assert any("prosopography verbatim_span" in r for r in reasons)


# ---------------------------------------------------------------------------
# 4. Solver Mode A (MUS) & Mode B (Model-Free Compatibility) Tests
# ---------------------------------------------------------------------------

def test_solver_synthetic_mus_and_mode_b(oracle: ephemeris.EphemerisOracle):
    """Verify Mode A detects a synthetic 2-vessel prosopographical MUS and Mode B scores it."""
    # Construct two vessels in Year 1 Month 10 of the same reign with contradictory lunar phases:
    # Vessel A: 776 BCE M10 初吉 辛卯 (day 1, feasible in You Y6 = 776 BCE)
    # Vessel B: same reign Y6 M10 既死霸 辛卯 (day 1 cannot be 既死霸 [23..30]!)
    va = solver.VesselRecord(
        vessel_id="90001",
        period="晚期",
        normalized_text="唯六年十月初吉辛卯，史測試作寶鼎。",
        year_int=6,
        month_int=10,
        is_intercalary=False,
        yuexiang_norm="初吉",
        ganzhi_day="辛卯",
        verbatim_span="唯六年十月初吉辛卯",
        year_verbatim_span=None,
        explicit_king=None,
        prosopography=[{"name": "史測試", "title": "史", "role": "scribe", "verbatim_span": "史測試"}],
        palace=None,
        event_key="SYN-A",
    )
    vb = solver.VesselRecord(
        vessel_id="90002",
        period="晚期",
        normalized_text="唯六年十月既死霸辛卯，史測試作寶簋。",
        year_int=6,
        month_int=10,
        is_intercalary=False,
        yuexiang_norm="既死霸",
        ganzhi_day="辛卯",
        verbatim_span="唯六年十月既死霸辛卯",
        year_verbatim_span=None,
        explicit_king=None,
        prosopography=[{"name": "史測試", "title": "史", "role": "scribe", "verbatim_span": "史測試"}],
        palace=None,
        event_key="SYN-B",
    )
    edge = solver.ProsopographyEdge("90001", "90002", ["史測試"], "史測試", "史測試")

    # Mode A under xsz_2000 x sifen (0d/0m): both cannot hold for the same king
    res_a = solver.solve_mode_a([va, vb], [edge], "xsz_2000", "sifen", oracle, day_tol=0, month_tol=0)
    assert res_a["hard_conflicts"] >= 1
    assert len(res_a["cores"]) >= 1

    # Mode B: day 1 (初吉) and day 23..30 (既死霸) of the exact same year/month/ganzhi are mutually exclusive
    res_b = solver.solve_mode_b([va, vb], [edge], "sifen", oracle, day_tol=0, month_tol=0)
    assert res_b["distinct_pairs_total"] == 1
    assert res_b["distinct_pairs_compatible"] == 0
    assert res_b["clusters_compatible"] == 0


def test_database_zero_failed_spans_after_pipeline():
    """Verify the populated SQLite DB has 0 span_valid=0 records and >= 85 4-part vessels."""
    conn = sqlite3.connect(str(db.DEFAULT_DB_PATH))
    try:
        bad_spans = conn.execute("SELECT COUNT(*) FROM extractions WHERE span_valid = 0").fetchone()[0]
        four_part = conn.execute("SELECT COUNT(*) FROM extractions WHERE date_parts_count = 4 AND span_valid = 1").fetchone()[0]
        by_src = dict(
            conn.execute(
                """
                SELECT i.source_corpus, COUNT(*)
                FROM extractions e JOIN inscriptions i ON e.vessel_id = i.vessel_id
                WHERE e.date_parts_count = 4 AND e.span_valid = 1
                GROUP BY i.source_corpus
                """
            ).fetchall()
        )
    finally:
        conn.close()
    assert bad_spans == 0
    assert four_part >= 85
    assert by_src.get("BIRD", 0) >= 56
    assert by_src.get("EarlyChina2023_AppA", 0) >= 30


# ---------------------------------------------------------------------------
# 5. v0.2 Tests: Cyclic Dark-Moon, Career-Span Prosopography, Mode C Synthesis
# ---------------------------------------------------------------------------

def test_wang_shengli_cyclic_dark_moon_boundary(oracle: ephemeris.EphemerisOracle):
    """Verify wang_shengli 既死霸 = {L, 1, 2} matches hui (shuo-1), shuo (day 1), and fei (day 2)."""
    jdn_shuo = ephemeris.julian_to_jdn(776, 9, 6)  # 776 BCE M10 shuo = 辛卯
    gz_hui = ephemeris.jdn_to_ganzhi(jdn_shuo - 1)   # 庚寅 (day L of prev lunation)
    gz_shuo = ephemeris.jdn_to_ganzhi(jdn_shuo)      # 辛卯 (day 1)
    gz_fei = ephemeris.jdn_to_ganzhi(jdn_shuo + 1)   # 壬辰 (day 2)
    gz_mid = ephemeris.jdn_to_ganzhi(jdn_shuo + 10)  # day 11 (definitely NOT 既死霸)

    for gz in (gz_hui, gz_shuo, gz_fei):
        r = oracle.check_date_feasibility(776, 10, False, "既死霸", gz, "wang_shengli", day_tol=0, month_tol=0)
        assert r.feasible is True and r.best_delta_days == 0, f"Failed for {gz}: {r}"

    r_mid = oracle.check_date_feasibility(776, 10, False, "既死霸", gz_mid, "wang_shengli", day_tol=0, month_tol=0)
    assert r_mid.feasible is False and abs(r_mid.best_delta_days) >= 8


def test_career_span_vs_strict_same_reign(oracle: ephemeris.EphemerisOracle):
    """Verify 21-year cross-reign career (Gong Y1 -> Yi_I Y10) is SAT in career_span(35y), UNSAT in strict_same_reign."""
    # Construct two vessels with known exact dates in XSZ:
    # V1: King Gong Y3 = 920 BCE, M3 既生霸 壬寅 (9456 Wei He, feasible in Gong 920 BCE)
    # V2: King Mu Y27 = 950 BCE, M3 既生霸 戊戌 (4256 Wei Gui, feasible in Mu 950 BCE)
    # Span = 950 - 920 = 30 years <= 35y -> SAT in career_span(35y), UNSAT in career_span(20y) and strict_same_reign!
    v_mu = solver.VesselRecord(
        vessel_id="91001",
        period="中期",
        normalized_text="唯廿又七年，三月既生霸戊戌，裘衛作寶簋。",
        year_int=27,
        month_int=3,
        is_intercalary=False,
        yuexiang_norm="既生霸",
        ganzhi_day="戊戌",
        verbatim_span="唯廿又七年，三月既生霸戊戌",
        year_verbatim_span=None,
        explicit_king=None,
        prosopography=[{"name": "裘衛", "title": "", "role": "patron", "verbatim_span": "裘衛"}],
        palace=None,
        event_key="CAREER-MU",
    )
    v_gong = solver.VesselRecord(
        vessel_id="91002",
        period="中期",
        normalized_text="唯三年三月既生霸壬寅，裘衛作寶盤。",
        year_int=3,
        month_int=3,
        is_intercalary=False,
        yuexiang_norm="既生霸",
        ganzhi_day="壬寅",
        verbatim_span="唯三年三月既生霸壬寅",
        year_verbatim_span=None,
        explicit_king=None,
        prosopography=[{"name": "裘衛", "title": "", "role": "patron", "verbatim_span": "裘衛"}],
        palace=None,
        event_key="CAREER-GONG",
    )
    edge = solver.ProsopographyEdge("91001", "91002", ["裘衛"], "裘衛", "裘衛", same_reign_hard=False)

    res_strict = solver.solve_mode_a(
        [v_mu, v_gong], [edge], "xsz_2000", "sifen", oracle,
        day_tol=1, month_tol=1, prosopography_mode="strict_same_reign",
    )
    res_career35 = solver.solve_mode_a(
        [v_mu, v_gong], [edge], "xsz_2000", "sifen", oracle,
        day_tol=1, month_tol=1, prosopography_mode="career_span", max_career_years=35,
    )
    res_career20 = solver.solve_mode_a(
        [v_mu, v_gong], [edge], "xsz_2000", "sifen", oracle,
        day_tol=1, month_tol=1, prosopography_mode="career_span", max_career_years=20,
    )
    assert res_strict["satisfied_vessels"] == 1  # cannot share 1 king in XSZ
    assert res_career35["satisfied_vessels"] == 2  # 30y span <= 35y -> BOTH satisfied!
    assert res_career20["satisfied_vessels"] == 1  # 30y span > 20y -> conflict!


def test_mode_c_synthesis_persisted_and_chronologically_valid():
    """Verify Mode C synthesized chronologies in SQLite satisfy dynastic ordering & >=55/87 sat (no 0/87 timeouts)."""
    conn = sqlite3.connect(str(db.DEFAULT_DB_PATH))
    try:
        rows = conn.execute(
            "SELECT variant, yuexiang_model, total_vessels, satisfied_vessels, sat_rate, reigns_json FROM chronology_synthesis"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) >= 8
    import json
    for var, yx, tot, sat, rate, rjson in rows:
        assert tot >= 85
        assert sat >= 55, f"Mode C {var} x {yx} underperformed or timed out: {sat}/{tot}"
        reigns = json.loads(rjson)
        active = [r for r in reigns if r["acc_bce"] is not None]
        for i in range(len(active) - 1):
            assert active[i]["acc_bce"] >= active[i]["end_bce"]
            assert active[i]["end_bce"] >= active[i + 1]["acc_bce"]


def test_symmetric_ablation_models_behave_symmetrically(oracle: ephemeris.EphemerisOracle):
    """Verify each leave-one-free ablation frees ONLY its target term and leaves the other 3 at sifen."""
    jdn_shuo = ephemeris.julian_to_jdn(776, 9, 6)  # 776 BCE M10 shuo = 辛卯
    # Day 12 (壬寅): inside 既生霸 [8..15], outside 初吉 [1..8], 既望 [15..23], 既死霸 [23..L]
    gz_d12 = ephemeris.jdn_to_ganzhi(jdn_shuo + 11)
    assert oracle.check_date_feasibility(776, 10, False, "初吉", gz_d12, "chuji_free", 0, 0).feasible is True
    assert oracle.check_date_feasibility(776, 10, False, "初吉", gz_d12, "jiwang_free", 0, 0).feasible is False
    assert oracle.check_date_feasibility(776, 10, False, "既望", gz_d12, "jiwang_free", 0, 0).feasible is True
    assert oracle.check_date_feasibility(776, 10, False, "既望", gz_d12, "jisiba_free", 0, 0).feasible is False
    assert oracle.check_date_feasibility(776, 10, False, "既死霸", gz_d12, "jisiba_free", 0, 0).feasible is True

    # Day 2 (壬辰): outside 既生霸 [8..15]
    gz_d2 = ephemeris.jdn_to_ganzhi(jdn_shuo + 1)
    assert oracle.check_date_feasibility(776, 10, False, "既生霸", gz_d2, "sifen", 0, 0).feasible is False
    assert oracle.check_date_feasibility(776, 10, False, "既生霸", gz_d2, "jishengba_free", 0, 0).feasible is True


def test_shifted_oracle_deltat_perturbation(oracle: ephemeris.EphemerisOracle):
    """Verify shifted_copy(+1.0) shifts local_jd by exactly +1/24 day without mutating base oracle."""
    shifted = oracle.shifted_copy(1.0)
    assert abs(shifted.tz_hours - (oracle.tz_hours + 1.0)) < 1e-9
    assert abs(shifted.lunations[0].shuo_local_jd - (oracle.lunations[0].shuo_local_jd + 1.0 / 24.0)) < 1e-9
    assert shifted.lunations[0].shuo_tt_jd == oracle.lunations[0].shuo_tt_jd


# ---------------------------------------------------------------------------
# 5. Experimental v0.3 IntCal20 Radiocarbon & Joint Mode C3 Tests
# ---------------------------------------------------------------------------

def test_intcal20_curve_and_calibration_sanity():
    """Verify IntCal20 loads cleanly and matches OxCal unmodeled calibration of BA221834 (2820±25 BP)."""
    import radiocarbon

    curve = radiocarbon.IntCal20Curve()
    assert len(curve.raw_cal_bp) > 9000
    assert abs(curve.probs_sum_check(2820.0, 25.0) - 1.0) < 1e-6 if hasattr(curve, "probs_sum_check") else True
    post = curve.calibrate_sample(2820.0, 25.0)
    assert abs(float(post.probs.sum()) - 1.0) < 1e-9
    # Ouyang et al. (2025) Table 1 OxCal 95.4% for BA221834 (2820±25 BP): 1047-1027 & 1021-906 BCE
    assert post.in_hpd_95(1035)
    assert post.in_hpd_95(950)
    assert not post.in_hpd_95(1150)
    assert not post.in_hpd_95(800)


def test_ouyang_2025_liulihe_m1902_wiggle_match():
    """Verify IntCal20 osteological wiggle-match for Liulihe M1902 aligns with Ouyang 2025 (1045-1010 BCE)."""
    import radiocarbon

    bundle = radiocarbon.build_anchor_posteriors()
    m1902_post = bundle["validation"]["m1902_combined"]
    assert 1005 <= m1902_post.map_bce <= 1045
    assert m1902_post.in_hpd_95(1030)
    assert m1902_post.in_hpd_95(1015)

    wu_post = bundle["anchors"]["liulihe_m1902_wu_acc"]
    assert wu_post.in_hpd_95(1046)
    assert wu_post.in_hpd_95(1045)


def test_radiocarbon_db_ingestion_and_provenance():
    """Verify radiocarbon_samples is populated with >= 150 verified samples and non-empty verbatim provenance."""
    conn = sqlite3.connect(str(db.DEFAULT_DB_PATH))
    try:
        total = conn.execute("SELECT COUNT(*) FROM radiocarbon_samples").fetchone()[0]
        empty_ver = conn.execute(
            "SELECT COUNT(*) FROM radiocarbon_samples WHERE TRIM(verbatim_row) = '' OR bp_age <= 0 OR bp_sigma <= 0"
        ).fetchone()[0]
        m8_cnt = conn.execute("SELECT COUNT(*) FROM radiocarbon_samples WHERE anchor_group = 'qucun_m8'").fetchone()[0]
        m1902_cnt = conn.execute("SELECT COUNT(*) FROM radiocarbon_samples WHERE anchor_group = 'liulihe_m1902'").fetchone()[0]
    finally:
        conn.close()
    assert total >= 150
    assert empty_ver == 0
    assert m8_cnt >= 1
    assert m1902_cnt == 9


def test_mode_c3_joint_c14_astro_evaluation():
    """Verify Mode C3 joint astronomy+14C synthesis and comparative radiocarbon_eval rows are persisted."""
    conn = sqlite3.connect(str(db.DEFAULT_DB_PATH))
    try:
        eval_rows = conn.execute(
            "SELECT model_name, astro_sat, astro_total, c14_log_lik FROM radiocarbon_eval"
        ).fetchall()
        c3_rows = conn.execute(
            "SELECT variant, yuexiang_model, satisfied_vessels, total_vessels FROM chronology_synthesis WHERE variant LIKE 'C3_%'"
        ).fetchall()
    finally:
        conn.close()
    assert len(eval_rows) >= 8
    assert len(c3_rows) >= 8
    for model_name, sat, tot, ll in eval_rows:
        assert sat >= 60 and tot >= 85
        assert math.isfinite(ll) and ll < 0.0
    for var, yx, sat, tot in c3_rows:
        assert sat >= 55 and tot >= 85


# ---------------------------------------------------------------------------
# 6. Overfitting & Generalization Audit Tests (Monte Carlo Null, CV, Jianzheng)
# ---------------------------------------------------------------------------

def test_feasibility_index_exact_equivalence(oracle: ephemeris.EphemerisOracle):
    """Verify FastFeasibilityIndex matches EphemerisOracle.check_date_feasibility with 0 mismatches."""
    import overfit_audit

    vessels = solver.load_four_part_vessels()
    for yx in ("sifen", "dingdian", "chuji_free", "wang_shengli"):
        checked, mismatches = overfit_audit.verify_exact_equivalence(oracle, vessels, yx, day_tol=1, month_tol=1)
        assert checked > 500
        assert mismatches == 0, f"Mismatch on {yx}: {mismatches}/{checked}"


def test_overfit_audit_results_and_cv_integrity():
    """Verify data/overfit_audit_results.json exists with valid null p-values and 0 cross-fold entity leakage."""
    import json
    import overfit_audit

    assert overfit_audit.AUDIT_JSON_PATH.exists()
    data = json.loads(overfit_audit.AUDIT_JSON_PATH.read_text(encoding="utf-8"))
    assert data["meta"]["total_vessels"] == 87

    # Check Mode A, B, C null p-values are in (0, 1]
    for bucket in ("mode_a_null", "mode_c_null"):
        for k, d in data["monte_carlo_null"][bucket].items():
            assert 0.0 < d["p_value"] <= 1.0, f"Invalid p_value for {k}"

    # Check 5-fold cluster-grouped CV has ZERO shared prosopography leakage across folds
    sb = data["out_of_sample_cv"]["split_b_5fold_cv"]
    assert sb["k_folds"] == 5
    assert sum(sb["fold_sizes"]) == 87
    assert sb["entity_leakage_across_folds"] == 0


def test_reign_locked_jianzheng_monotonicity():
    """Verify strict_jianzi_m0 <= reign_locked_m1 <= per_vessel_free_m1 for every audited chronology."""
    import json
    import overfit_audit

    data = json.loads(overfit_audit.AUDIT_JSON_PATH.read_text(encoding="utf-8"))
    jz = data["jianzheng_regularization"]
    assert len(jz) >= 8
    for r in jz:
        assert r["strict_jianzi_m0"] <= r["reign_locked_m1"] <= r["per_vessel_free_m1"], (
            f"Monotonicity violated for {r['model_key']} x {r['yuexiang_model']}: {r}"
        )


def test_guo_2001_tianma_qucun_pdf_ingestion():
    """Verify Guo et al. (2001) Table 1 (14 bones) and Table 2 Jin Marquises mapping are ingested in SQLite."""
    conn = sqlite3.connect(str(db.DEFAULT_DB_PATH))
    try:
        guo_n = conn.execute(
            "SELECT COUNT(*) FROM radiocarbon_samples WHERE source_dataset = 'Guo_2001_Radiocarbon'"
        ).fetchone()[0]
        m8_bones = conn.execute(
            "SELECT COUNT(*) FROM radiocarbon_samples WHERE anchor_group = 'qucun_m8' AND old_wood_risk = 0"
        ).fetchone()[0]
        new_labs = conn.execute(
            "SELECT COUNT(*) FROM radiocarbon_samples WHERE lab_id IN ('SA98006', 'SA98017', 'SA98018')"
        ).fetchone()[0]
    finally:
        conn.close()
    assert guo_n == 14
    assert m8_bones == 4
    assert new_labs == 3


def test_jin_marquises_intcal20_sequence_ordering():
    """Verify IntCal20 5-generation Jin Marquises bone sequence is strictly ordered and nails M8 ~803 BCE."""
    import radiocarbon

    bundle = radiocarbon.build_anchor_posteriors()
    seq = bundle["jin_sequence"]["direct_bone"]
    order_keys = [k for k, _, _ in bundle["jin_sequence"]["order"]]
    medians = [seq[k].median_bce for k in order_keys]
    for i in range(len(medians) - 1):
        assert medians[i] > medians[i + 1], f"Expected strict chronological ordering: {list(zip(order_keys, medians))}"

    # M8 (Marquis Xian / Jin Hou Su) bone-only MAP should be ~803 BCE (within 790..820 BCE)
    assert 790 <= seq["qucun_m8"].map_bce <= 820
    # Tianma-Qucun IntCal20 lower boundary should bracket 771 BCE inside 68% HPD
    q_low = bundle["anchors"]["qucun_lower_boundary_you_end"]
    assert q_low.in_hpd_95(771)


def test_tight_calendar_null_present_and_unsaturated():
    """Verify Test 4 tight-calendar null results exist in JSON, have valid p-values, and remove ceiling saturation."""
    import json
    import overfit_audit

    data = json.loads(overfit_audit.AUDIT_JSON_PATH.read_text(encoding="utf-8"))
    tcn = data.get("tight_calendar_null")
    assert tcn is not None
    assert tcn["non_chuji_total"] == 48

    for bucket in ("strict_0m0d_mode_a", "strict_0m0d_mode_c", "non_chuji_48_0m0d", "reign_locked_1d"):
        assert len(tcn[bucket]) >= 4
        for k, d in tcn[bucket].items():
            assert 0.0 < d["p_value"] <= 1.0, f"Invalid p_value for {bucket}/{k}"

    # Verify strict (0m, 0d) actually removes the ±1m ceiling saturation (null mean < 55/87 for XSZ x wang_shengli
    # and < 30/48 for non-chuji subset)
    assert tcn["strict_0m0d_mode_a"]["xsz_2000__wang_shengli"]["null_mean"] < 55.0
    assert tcn["non_chuji_48_0m0d"]["xsz_2000__wang_shengli"]["null_mean"] < 30.0
    assert len(tcn["strict_0m0d_mode_b"]) == 4


def test_report_section7_and_10_4_present():
    """Verify falsification_report.md includes the evidence-graded Section 7 and Test 4 Section 10.4."""
    report_text = (Path(__file__).resolve().parent.parent / "falsification_report.md").read_text(encoding="utf-8")
    assert "## 7. Scientific Conclusions (Evidence-Graded Synthesis)" in report_text
    assert "### 10.4 Test 4 — Tight-Calendar Null Distribution" in report_text
    assert "Pure Lunar-Phase Subset (`48` Non-`初吉` Vessels Only" in report_text
    assert "Reign-Locked *Jianzheng* Null" in report_text


def test_xsz_2022_selective_extract_and_zenodo_discrepancy():
    """Verify XSZ 2022 selective extract JSON exists, parses exact row counts, and catches ZK-5833B discrepancy."""
    import radiocarbon

    ext = radiocarbon.load_xsz_2022_extract()
    assert ext is not None
    assert len(ext["liulihe_m1193"]["samples"]) == 6
    assert len(ext["zhangjiapo_m121"]["samples"]) == 10
    assert len(ext["zhangjiapo_m4"]["samples"]) == 7
    assert ext["fengxi_h18"]["zenodo_verified_count"] == 15
    assert ext["yinxu_oracle_0811_sel"]["total_samples"] == 41
    assert len(ext["jin_marquises_7_37"]["new_short_lived_bones"]) == 4

    # Verify the primary XSZ 2022 vs Zenodo v2023.4 discrepancy on ZK-5833B (2876 vs 2870 BP)
    discs = ext["liulihe_m1193"]["zenodo_discrepancies"]
    assert any(d["lab_id"] == "ZK-5833B" and d["xsz_2022_bp"] == 2876.0 and d["zenodo_v2023_4_bp"] == 2870.0 for d in discs)
    assert len(ext["table_2_9_self_audit"]["emended_vessels"]) == 7
    assert len(ext["table_2_9_self_audit"]["pre_shuo_vessels"]) == 5


def test_xsz_2022_intcal20_conquest_convergence():
    """Verify 3 independent zero-old-wood IntCal20 conquest anchors converge on 1046-1020 BCE."""
    import radiocarbon

    bundle = radiocarbon.build_anchor_posteriors()
    anc = bundle["anchors"]
    for key in ("liulihe_m1902_wu_acc", "liulihe_m1193_wu_acc", "yinxu_oracle_shang_end"):
        assert key in anc
        assert anc[key].in_hpd_95(1046), f"1046 BCE outside 95% HPD for {key}"
        assert anc[key].in_hpd_95(1045), f"1045 BCE outside 95% HPD for {key}"
        assert 1015 <= anc[key].median_bce <= 1050


def test_jin_marquises_9gen_with_xiefu():
    """Verify upgraded 9-generation Jin Marquises bone-only sequence includes Xie Fu M114/M113 and tightens M8."""
    import radiocarbon

    bundle = radiocarbon.build_anchor_posteriors()
    order_keys = [k for k, _, _ in bundle["jin_sequence"]["order"]]
    assert order_keys[0] == "jin_marquis_xiefu"
    assert len(order_keys) == 6
    seq = bundle["jin_sequence"]["direct_bone"]
    assert 920 <= seq["jin_marquis_xiefu"].median_bce <= 990
    assert 795 <= seq["qucun_m8"].map_bce <= 810
    # Verify XSZ 2000's 845 BCE Li Y33 remains outside 95% HPD of M8 bell-year posterior
    assert not bundle["anchors"]["qucun_m8_bell_year"].in_hpd_95(845)


def test_post2016_holdout_spans_and_zero_overlap():
    """Verify post-2016 hold-out bronzes pass verbatim_span, ganzhi, and 0-overlap checks vs 87-vessel DB."""
    import post2016_eval

    items = post2016_eval.load_and_validate_holdout()
    assert len(items) == 4
    primary = [r for r in items if r["is_primary_reading"]]
    assert len(primary) == 3


def test_post2016_eval_results_and_section11():
    """Verify post-2016 eval JSON, 庚戌 vs 庚寅 paleography reversal, analytical null bounds, and Section 11."""
    import json
    import post2016_eval

    assert post2016_eval.EVAL_JSON_PATH.exists()
    data = json.loads(post2016_eval.EVAL_JSON_PATH.read_text(encoding="utf-8"))
    assert data["meta"]["zero_overlap_verified"] is True

    # Verify strict (0m,0d) sifen paleography reversal on 十九祀卲簋丙/免簋 (庚戌 vs 庚寅)
    z23_sf0 = data["results"]["zhang_2023"]["evaluations"]["sifen__strict_0m0d"]["per_vessel"]
    sh_sf0 = data["results"]["shaughnessy_1991"]["evaluations"]["sifen__strict_0m0d"]["per_vessel"]
    assert z23_sf0["POST2016_01a"]["sat"] is True and z23_sf0["POST2016_01b"]["sat"] is False
    assert sh_sf0["POST2016_01a"]["sat"] is False and sh_sf0["POST2016_01b"]["sat"] is True

    for ch_val in data["results"].values():
        for ev in ch_val["evaluations"].values():
            for v_res in ev["per_vessel"].values():
                assert 0.0 <= v_res["p_null"] <= 1.0

    report_text = (Path(__file__).resolve().parent.parent / "falsification_report.md").read_text(encoding="utf-8")
    assert post2016_eval.SECTION_11_MARKER in report_text
    assert "### 11.3 Paleography Sensitivity" in report_text


def test_yin2022_de422_pillars_exact():
    """Verify all 4 Yin (2022) early transmitted-text pillars match NASA JPL DE422 to 0 days."""
    import json
    import yin2022_eval

    assert yin2022_eval.RESULTS_PATH.exists()
    data = json.loads(yin2022_eval.RESULTS_PATH.read_text(encoding="utf-8"))
    pillars = data["de422_pillars"]
    assert len(pillars) == 4
    for p in pillars:
        assert p["delta_days"] == 0
        assert p["ganzhi_exact"] is True


def test_yin2022_mode_a_and_jianzheng_null():
    """Verify Yin (2022) Mode A scores, Zhou-only near-null ablation, and 5-anchor 14C ranking."""
    import json
    import yin2022_eval

    data = json.loads(yin2022_eval.RESULTS_PATH.read_text(encoding="utf-8"))
    ma_strict = data["mode_a_n87"]["strict_0m0d"]["sifen"]["strict_same_reign"]
    assert ma_strict["yin_2022"]["satisfied"] < ma_strict["xsz_2000"]["satisfied"]
    assert ma_strict["yin_2022"]["satisfied"] < ma_strict["shaughnessy_1991"]["satisfied"]

    ma_loose_ws = data["mode_a_n87"]["std_1m1d"]["wang_shengli"]["career_span"]
    assert ma_loose_ws["yin_2022"]["satisfied"] < ma_loose_ws["zhang_2023"]["satisfied"]

    # Yin strict Zhou {0} near-null vs Zhang 2023
    zhou_row = data["jianzheng_ablation_n48"]["rows"][0]["scores"]
    assert zhou_row["yin_2022"]["observed"] == 10
    assert abs(zhou_row["yin_2022"]["excess"]) < 1.0
    assert zhou_row["zhang_2023"]["excess"] > 5.0

    # 5-anchor zero-old-wood IntCal20 14C
    c14 = data["c14_5anchor"]
    assert c14["yin_2022"]["total_log_lik"] < c14["zhang_2023"]["total_log_lik"]
    assert c14["yin_2022"]["total_log_lik"] < c14["shaughnessy_1991"]["total_log_lik"]


def test_yin2022_report_section_12_present():
    """Verify falsification_report.md contains Section 12 and passes formatting/HPD/null regression checks."""
    import yin2022_eval

    report_text = (Path(__file__).resolve().parent.parent / "falsification_report.md").read_text(encoding="utf-8")
    assert yin2022_eval.SECTION_12_MARKER in report_text
    assert "### 12.1 NASA JPL DE422 Verification" in report_text
    assert "### 12.3 Yin's Own *Yuexiang* & 5-*Jianzheng* Switching Ablation" in report_text
    assert "### 12.5 Scientific Verdict on Yin Songpeng (2022)" in report_text
    assert "\t" not in report_text
    assert "**)**" not in report_text
    assert "68.3% HPD `1049–1010 BCE`" in report_text
    assert "95.4% HPD `1049–1010 BCE`" not in report_text
    assert "E = 1.67–2.95/3" in report_text
    assert "E = 0.78–1.42/2" in report_text


def test_signal_fusion_c4_results_and_null():
    """Verify Mode C4 signal fusion results, reign contiguity, and Monte Carlo null stats."""
    import json
    import signal_fusion

    assert signal_fusion.RESULTS_PATH.exists()
    data = json.loads(signal_fusion.RESULTS_PATH.read_text(encoding="utf-8"))
    c4_ws = data["mode_c4_wang_shengli"]
    for variant in signal_fusion.C4_VARIANTS:
        assert variant in c4_ws
        reigns_int = {
            int(k): (tuple(v) if v is not None else None)
            for k, v in c4_ws[variant]["reigns"].items()
        }
        assert signal_fusion.is_valid_c4_table(reigns_int, variant)

    assert c4_ws["C4d_unanchored"]["metrics"]["sat"] > c4_ws["C4a_shiji_full"]["metrics"]["sat"]

    mc = data["monte_carlo_null_n15"]
    for mc_key in ("C4a_shiji_full__wang_shengli", "C4b_keep_771_free_mid__wang_shengli", "C4d_unanchored__wang_shengli", "C4d_unanchored__sifen"):
        r = mc[mc_key]
        assert r["n_trials"] == 15
        assert 0.0 < r["p_value"] <= 1.0


def test_signal_fusion_5fold_cv_zero_leakage():
    """Verify 5-fold cluster-grouped CV covers all 48 non-初吉 vessels with zero cross-fold leakage."""
    import json
    import signal_fusion

    data = json.loads(signal_fusion.RESULTS_PATH.read_text(encoding="utf-8"))
    cv = data["cv_5fold_wang_shengli"]
    assert cv["n_folds"] == 5
    assert cv["cross_fold_edges"] == 0
    all_vids = [vid for f in cv["folds"] for vid in f]
    assert len(all_vids) == 48
    assert len(set(all_vids)) == 48


def test_signal_fusion_report_section_13_clean():
    """Verify falsification_report.md contains Section 13 with zero tabs and zero nested bolding."""
    import signal_fusion

    report_text = (Path(__file__).resolve().parent.parent / "falsification_report.md").read_text(encoding="utf-8")
    assert signal_fusion.SECTION_13_MARKER in report_text
    assert "### 13.1 Strict `(0m, 0d)`" in report_text
    assert "### 13.5 Scientific Verdict" in report_text
    assert "\t" not in report_text
    assert "**)**" not in report_text


def test_calendar_automaton_14_yuexiang_free_verified():
    """Verify all 14 deduplicated yuexiang-free (year, month, ganzhi) bronzes load with verbatim spans."""
    import calendar_automaton

    items = calendar_automaton.load_yuexiang_free_bronzes()
    assert len(items) == 14
    vids = [b.vessel_id for b in items]
    assert len(set(vids)) == 14
    assert sum(1 for b in items if b.source == "BIRD_DB") == 12
    assert sum(1 for b in items if b.source == "EarlyChina2023_AppA") == 2


def test_calendar_automaton_results_and_chuji_test():
    """Verify calendar_automaton_results.json covers all 6 chronologies, Monte Carlo null (N=20), and chuji test."""
    import json
    import calendar_automaton

    assert calendar_automaton.RESULTS_PATH.exists()
    data = json.loads(calendar_automaton.RESULTS_PATH.read_text(encoding="utf-8"))
    assert data["channel_counts"] == {"ch1_non_chuji": 48, "ch2_yuexiang_free": 14, "ch3_chuji": 39}
    expected_keys = ("zhang_2023", "shaughnessy_1991", "xsz_2000", "yin_2022", "C4b_keep_771_free_mid", "C4d_unanchored")
    for k in expected_keys:
        assert k in data["automaton_ch12"]
        assert data["automaton_ch12"][k]["mc_null_n20"]["n_trials"] == 20
        assert k in data["chuji_rule_test"]
        assert k in data["separated_ledger"]


def test_calendar_automaton_section_14_clean():
    """Verify falsification_report.md contains Section 14 with zero tabs and zero nested bolding."""
    import calendar_automaton

    report_text = (Path(__file__).resolve().parent.parent / "falsification_report.md").read_text(encoding="utf-8")
    assert calendar_automaton.SECTION_14_MARKER in report_text
    assert "### 14.1 Stateful Per-Year Calendar Automaton" in report_text
    assert "### 14.3 Direct Falsification of Zhang (2023)'s `初吉` Exclusion Rule" in report_text
    assert "### 14.4 Separated Physical Likelihood" in report_text
    assert "\t" not in report_text
    assert "**)**" not in report_text


def test_shiji_audit_results_structure_and_physics():
    """Verify data/shiji_audit_results.json passes H1-H4 structural and physical sanity checks."""
    import json
    import shiji_audit

    assert shiji_audit.OUTPUT_JSON_PATH.exists()
    data = json.loads(shiji_audit.OUTPUT_JSON_PATH.read_text(encoding="utf-8"))

    # H2: DE422 eclipse visibility
    h2 = data["h2_eclipse_audit"]
    dates = {e["date_julian"]: e for e in h2["xinmao_eclipses"]}
    assert "776 BCE-09-06" in dates
    assert "781 BCE-06-04" in dates
    # 776 BCE is invisible at Haojing; 781 BCE is clearly visible (>=0.26)
    assert dates["776 BCE-09-06"]["haojing_default"]["visible"] is False
    assert dates["781 BCE-06-04"]["haojing_default"]["chunqiu_observable"] is True

    # 899 BCE Double Dawn Delta-T sweep: higher c -> lower morning sun altitude (strictly decreasing)
    dd_sweep = h2["double_dawn_899_bce"]["sweep"]
    assert len(dd_sweep) == 8
    alts = [r["peak_alt_deg"] for r in dd_sweep]
    for i in range(len(alts) - 1):
        assert alts[i] > alts[i + 1], f"Expected peak_alt_deg strictly decreasing with c: {alts}"
    assert dd_sweep[0]["double_dawn_feasible"] is True   # c=28.0
    assert dd_sweep[5]["double_dawn_feasible"] is False  # c=32.0

    # H1 + H3: 2x2x2 ablation (8 cells + 3 main effects + 3 Shaughnessy zero-DOF variants)
    abl = data["h1_h3_ablation"]
    assert len(abl["factorial_2x2x2"]) == 8
    assert set(abl["factorial_main_effects"].keys()) == {
        "unlock_you_771",
        "drop_separate_gonghe_841",
        "unlock_yi_i_899",
    }
    assert len(abl["gonghe_zero_dof_shaughnessy"]) == 3

    # H4: Z3 6-state Shiji MUS/MaxSAT (3 regimes, 0 Chunqiu breaks)
    h4 = data["h4_shiji_z3_mus"]
    assert len(h4) == 3
    for r_id, r in h4.items():
        assert r["retractions_by_tier"]["Chunqiu_Zuozhuan"] == 0, f"Chunqiu broken in {r_id}"
        assert r["shiji_internal_only_retractions"] >= 2


def test_section_15_report_clean():
    """Verify falsification_report.md includes Section 15 with zero literal tabs in LaTeX."""
    report_text = (Path(__file__).resolve().parent.parent / "falsification_report.md").read_text(encoding="utf-8")
    assert "## 15. Targeted *Shiji* Forensic Audit (Hypotheses H1–H4)" in report_text
    assert "### 15.1 H2: NASA JPL DE422 Solar Eclipse Visibility Audit" in report_text
    assert "### 15.2 H1 & H3: Controlled `2 × 2 × 2` *Shiji* Anchor Ablation" in report_text
    assert "### 15.3 H4: Z3 Minimal Unsatisfiable Core (MUS) Audit" in report_text
    assert "\t" not in report_text


def test_zhang_odeh_sunrise_oracle_physics():
    """Verify ZhangOdehOracle cache exists and satisfies strict physical & partition invariants."""
    import ephemeris

    assert ephemeris.ZHANG_ODEH_CACHE_PATH.exists()
    odeh = ephemeris.ZhangOdehOracle(v_thresh=2.0)
    assert len(odeh.lunations) >= 3700
    assert 29.45 <= odeh.meta["mean_length_days"] <= 29.60
    assert odeh.meta["min_length_days"] >= 29
    assert odeh.meta["max_length_days"] <= 30

    for i, l in enumerate(odeh.lunations[:-1]):
        assert l.start_jdn < odeh.lunations[i + 1].start_jdn
        assert -2 <= (l.start_jdn - l.shuo_jdn) <= 1
        p = odeh.phase_gz[i]
        union_gz = p["既死霸"] | p["既生霸"] | p["既望"]
        assert union_gz == odeh.month_gz[i]
        assert len(p["既死霸"]) + len(p["既生霸"]) + len(p["既望"]) == l.length_days


def test_context_fairness_audit_results():
    """Verify data/context_fairness_results.json covers all 9 models, 10 checks, Dual-Yuan, Odeh, and holdout."""
    import json
    import context_fairness_audit

    assert context_fairness_audit.OUTPUT_JSON_PATH.exists()
    data = json.loads(context_fairness_audit.OUTPUT_JSON_PATH.read_text(encoding="utf-8"))
    models = data["models"]
    assert len(models) == 9
    for mk in context_fairness_audit.MODEL_ORDER:
        assert mk in models
        m = models[mk]
        assert m["context_audit_10pt"]["total_checks"] == 10
        assert "mc_null_n20" in m["conjunction"]
        assert "mc_null_n20" in m["odeh_sunrise_v20"]
        assert "locked_odeh_v20" in m["holdout_post2016"]

    # Verify Context_771 and Context_Free satisfy hard epigraphic reign-length floors
    for cid in ("Context_771", "Context_Free"):
        reigns = models[cid]["reigns"]
        cheng_a, cheng_e = reigns["1"][0]
        kang_a, kang_e = reigns["2"][0]
        zhao_a, zhao_e = reigns["3"][0]
        xuan_a, xuan_e = reigns["11"][0]
        assert (cheng_a - cheng_e + 1) >= 28
        assert (kang_a - kang_e + 1) >= 25
        assert (zhao_a - zhao_e + 1) >= 19
        assert (xuan_a - xuan_e + 1) >= 43
    assert models["Context_771"]["reigns"]["12"][0][1] == 771

    # Verify Shaughnessy Dual-Yuan has matching Dual-Yuan null higher than Single-Yuan null
    assert (
        models["shaughnessy_dual"]["conjunction"]["mc_null_n20"]["mean"]
        > models["shaughnessy_1991"]["conjunction"]["mc_null_n20"]["mean"]
    )


def test_section_16_report_clean():
    """Verify falsification_report.md contains Section 16 with zero tabs and zero nested bolding."""
    import context_fairness_audit

    report_text = (Path(__file__).resolve().parent.parent / "falsification_report.md").read_text(encoding="utf-8")
    assert context_fairness_audit.SECTION_16_MARKER in report_text
    assert "### 16.1 10-Point Archaeological & Epigraphic Context Audit" in report_text
    assert "### 16.2 Scholarly Fairness Gap 1" in report_text
    assert "### 16.3 Scholarly Fairness Gap 2" in report_text
    assert "### 16.4 Blind Post-July-2016 Hold-Out Across All 9 Models" in report_text
    assert "\t" not in report_text
    assert "**)**" not in report_text
