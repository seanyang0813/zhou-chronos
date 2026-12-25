"""Deterministic lunar calendar and astronomical ephemeris oracle for 1065–765 BCE.

Uses Skyfield + JPL DE422 for true lunar phases (shuo / wang) and winter solstices,
mapped to Luoyang/Xi'an local civil days (UTC+7.5 default, configurable) and exact
sexagenary ganzhi via (JDN + 49) % 60.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import db

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CACHE_JSON_PATH = DATA_DIR / "lunar_phases_de422.json"

STEMS = "甲乙丙丁戊己庚辛壬癸"
BRANCHES = "子丑寅卯辰巳午未申酉戌亥"
GANZHI_60: tuple[str, ...] = tuple(STEMS[i % 10] + BRANCHES[i % 12] for i in range(60))
GANZHI_TO_IDX: dict[str, int] = {gz: i for i, gz in enumerate(GANZHI_60)}

YUEXIANG_MODELS = (
    "sifen",
    "dingdian",
    "chuji_free",
    "wang_shengli",
    "wang_zhankui",
    "dingdian_quarter",
)

ABLATION_MODELS = (
    "sifen",
    "chuji_free",
    "jishengba_free",
    "jiwang_free",
    "jisiba_free",
)

EXTRA_CONTROL_MODELS = ("wang_shengli_chuji_sifen",)

ALL_SUPPORTED_MODELS = tuple(dict.fromkeys(YUEXIANG_MODELS + ABLATION_MODELS + EXTRA_CONTROL_MODELS))


def julian_to_jdn(bce_year: int, month: int, day: int) -> int:
    """Convert a proleptic Julian BCE date (bce_year > 0, e.g. 776 for 776 BCE) to integer JDN.

    Uses astronomical year numbering: astro_year = 1 - bce_year (776 BCE -> -775).
    """
    if bce_year <= 0:
        raise ValueError("bce_year must be positive (e.g., 776 for 776 BCE)")
    astro_year = 1 - bce_year
    return astro_julian_to_jdn(astro_year, month, day)


def astro_julian_to_jdn(astro_year: int, month: int, day: int) -> int:
    """Convert astronomical Julian calendar date (year 0 = 1 BCE) to integer JDN at noon."""
    a = (14 - month) // 12
    y = astro_year + 4800 - a
    m = month + 12 * a - 3
    return day + (153 * m + 2) // 5 + 365 * y + y // 4 - 32083


def gregorian_to_jdn(year: int, month: int, day: int) -> int:
    """Convert proleptic Gregorian calendar date to integer JDN at noon."""
    a = (14 - month) // 12
    y = year + 4800 - a
    m = month + 12 * a - 3
    return day + (153 * m + 2) // 5 + 365 * y + y // 4 - y // 100 + y // 400 - 32045


def jdn_to_julian(jdn: int) -> tuple[int, int, int]:
    """Convert integer JDN to (bce_year_or_negative_ce, month, day) in proleptic Julian calendar.

    Returns (bce_year, month, day) where bce_year > 0 for BCE dates (e.g., 776 for 776 BCE).
    """
    b = 0
    c = jdn + 32082
    d = (4 * c + 3) // 1461
    e = c - (1461 * d) // 4
    m = (5 * e + 2) // 153
    day = e - (153 * m + 2) // 5 + 1
    month = m + 3 - 12 * (m // 10)
    astro_year = b * 100 + d - 4800 + (m // 10)
    bce_year = 1 - astro_year
    return (bce_year, month, day)


def jdn_to_ganzhi(jdn: int) -> str:
    """Map integer Julian Day Number to exact sexagenary ganzhi day."""
    return GANZHI_60[(jdn + 49) % 60]


def ganzhi_to_idx(gz: str) -> int:
    """Return 0..59 index of a valid sexagenary ganzhi pair, or raise ValueError."""
    if gz not in GANZHI_TO_IDX:
        raise ValueError(f"Invalid sexagenary ganzhi: {gz!r}")
    return GANZHI_TO_IDX[gz]


def meeus_phase_jde(k: float) -> float:
    """Analytical lunar phase JDE (TT) from Jean Meeus, Astronomical Algorithms Ch. 49.

    k is integer for New Moon (shuo), k + 0.5 for Full Moon (wang), where k=0 is Jan 2000.
    Used for independent cross-validation of JPL DE422 lunar phase times.
    """
    T = k / 1236.85
    T2 = T * T
    T3 = T2 * T
    T4 = T3 * T

    jde = (
        2451550.09766
        + 29.530588861 * k
        + 0.00015437 * T2
        - 0.000000150 * T3
        + 0.00000000073 * T4
    )

    deg = math.pi / 180.0
    E = 1.0 - 0.002516 * T - 0.0000074 * T2
    M = (2.5534 + 29.10535670 * k - 0.0000014 * T2 - 0.00000011 * T3) * deg
    Mp = (201.5643 + 385.81693528 * k + 0.0107582 * T2 + 0.00001238 * T3 - 0.000000058 * T4) * deg
    F = (160.7108 + 390.67050284 * k - 0.0016118 * T2 - 0.00000227 * T3 + 0.000000011 * T4) * deg
    Omega = (124.7746 - 1.56375588 * k + 0.0020672 * T2 + 0.00000215 * T3) * deg

    frac = k - math.floor(k)
    is_new = abs(frac) < 0.01 or abs(frac - 1.0) < 0.01
    is_full = abs(frac - 0.5) < 0.01

    if is_new:
        corr = (
            -0.40720 * math.sin(Mp)
            + 0.17241 * E * math.sin(M)
            + 0.01608 * math.sin(2 * Mp)
            + 0.01039 * math.sin(2 * F)
            + 0.00739 * E * math.sin(Mp - M)
            - 0.00514 * E * math.sin(Mp + M)
            + 0.00208 * E * E * math.sin(2 * M)
            - 0.00111 * math.sin(Mp - 2 * F)
            - 0.00057 * math.sin(Mp + 2 * F)
            + 0.00056 * E * math.sin(2 * Mp + M)
            - 0.00042 * math.sin(3 * Mp)
            + 0.00042 * E * math.sin(M + 2 * F)
            + 0.00038 * E * math.sin(M - 2 * F)
            - 0.00024 * E * math.sin(2 * Mp - M)
            - 0.00017 * math.sin(Omega)
            - 0.00007 * math.sin(Mp + 2 * M)
            + 0.00004 * math.sin(2 * Mp - 2 * F)
            + 0.00004 * math.sin(3 * M)
            + 0.00003 * math.sin(Mp + M - 2 * F)
            + 0.00003 * math.sin(2 * Mp + 2 * F)
            - 0.00003 * math.sin(Mp + M + 2 * F)
            + 0.00003 * math.sin(Mp - M + 2 * F)
            - 0.00002 * math.sin(Mp - M - 2 * F)
            - 0.00002 * math.sin(3 * Mp + M)
            + 0.00002 * math.sin(4 * Mp)
        )
    elif is_full:
        corr = (
            -0.40614 * math.sin(Mp)
            + 0.17302 * E * math.sin(M)
            + 0.01614 * math.sin(2 * Mp)
            + 0.01043 * math.sin(2 * F)
            + 0.00734 * E * math.sin(Mp - M)
            - 0.00515 * E * math.sin(Mp + M)
            + 0.00209 * E * E * math.sin(2 * M)
            - 0.00111 * math.sin(Mp - 2 * F)
            - 0.00057 * math.sin(Mp + 2 * F)
            + 0.00056 * E * math.sin(2 * Mp + M)
            - 0.00042 * math.sin(3 * Mp)
            + 0.00042 * E * math.sin(M + 2 * F)
            + 0.00038 * E * math.sin(M - 2 * F)
            - 0.00024 * E * math.sin(2 * Mp - M)
            - 0.00017 * math.sin(Omega)
            - 0.00007 * math.sin(Mp + 2 * M)
            + 0.00004 * math.sin(2 * Mp - 2 * F)
            + 0.00004 * math.sin(3 * M)
            + 0.00003 * math.sin(Mp + M - 2 * F)
            + 0.00003 * math.sin(2 * Mp + 2 * F)
            - 0.00003 * math.sin(Mp + M + 2 * F)
            + 0.00003 * math.sin(Mp - M + 2 * F)
            - 0.00002 * math.sin(Mp - M - 2 * F)
            - 0.00002 * math.sin(3 * Mp + M)
            + 0.00002 * math.sin(4 * Mp)
        )
    else:
        raise ValueError("meeus_phase_jde supports integer k (New Moon) or k+0.5 (Full Moon)")

    return jde + corr


@dataclass(frozen=True)
class Lunation:
    lunation_idx: int
    shuo_jdn: int
    shuo_local_jd: float
    shuo_tt_jd: float
    shuo_ganzhi: str
    wang_jdn: int
    wang_local_jd: float
    wang_tt_jd: float
    wang_ganzhi: str
    length_days: int
    solstice_bce_year: int | None = None


@dataclass(frozen=True)
class FeasibilityResult:
    feasible: bool
    best_delta_days: int
    best_month_offset: int
    best_jdn: int
    lunation_day: int
    shuo_jdn: int
    wang_jdn: int
    window: tuple[int, int]
    lunation_len: int
    lunation_idx: int


def get_yuexiang_days(
    yuexiang_norm: str | None,
    model: str,
    lunation_len: int,
    wang_day: int,
) -> tuple[set[int], tuple[int, int], bool]:
    """Return (valid_1based_days_set, display_window_tuple, is_cyclic_wrap).

    Supports both contiguous quarter/fixed-point windows and cyclic dark-moon
    wrap-around windows (wang_shengli: 既死霸={L,1,2}; wang_zhankui: 既死霸={25..L,1}).
    """
    if yuexiang_norm is None:
        return (set(range(1, lunation_len + 1)), (1, lunation_len), False)

    if model not in ALL_SUPPORTED_MODELS:
        raise ValueError(f"Unknown yuexiang model: {model!r}. Choose from {ALL_SUPPORTED_MODELS}")

    # Rare supplementary lunar phase terms if present in inscriptions
    if yuexiang_norm == "哉生霸":
        return ({2, 3, 4}, (2, 4), False)
    if yuexiang_norm == "旁生霸":
        return ({8, 9, 10}, (8, 10), False)
    if yuexiang_norm == "旁死霸":
        return (set(range(16, 26)), (16, 25), False)
    if yuexiang_norm == "既霸":
        return (set(range(2, 16)), (2, 15), False)

    if model == "sifen":
        windows = {
            "初吉": (1, 8),
            "既生霸": (8, 15),
            "既望": (15, 23),
            "既死霸": (23, lunation_len),
        }
        lo, hi = windows[yuexiang_norm]
        return (set(range(lo, hi + 1)), (lo, hi), False)

    if model in ("chuji_free", "jishengba_free", "jiwang_free", "jisiba_free"):
        # Symmetric leave-one-free ablation controls relative to sifen
        windows = {
            "初吉": (1, 8),
            "既生霸": (8, 15),
            "既望": (15, 23),
            "既死霸": (23, lunation_len),
        }
        freed_term = {
            "chuji_free": "初吉",
            "jishengba_free": "既生霸",
            "jiwang_free": "既望",
            "jisiba_free": "既死霸",
        }[model]
        windows[freed_term] = (1, lunation_len)
        lo, hi = windows[yuexiang_norm]
        return (set(range(lo, hi + 1)), (lo, hi), False)

    if model == "dingdian":
        windows = {
            "初吉": (1, 3),
            "既生霸": (2, 4),
            "既望": (wang_day, min(lunation_len, wang_day + 2)),
            "既死霸": (lunation_len - 2, lunation_len),
        }
        lo, hi = windows[yuexiang_norm]
        return (set(range(lo, hi + 1)), (lo, hi), False)

    if model in ("wang_shengli", "wang_shengli_chuji_sifen"):
        # Wang Shengli (1990) / Pengcheng Zhang (2023) Hypothesis C (Table 1)
        if yuexiang_norm == "初吉":
            if model == "wang_shengli_chuji_sifen":
                return (set(range(1, 9)), (1, 8), False)
            return (set(range(1, lunation_len + 1)), (1, lunation_len), False)
        if yuexiang_norm == "既生霸":
            return (set(range(3, wang_day + 1)), (3, wang_day), False)
        if yuexiang_norm == "既望":
            return (set(range(wang_day + 1, lunation_len)), (wang_day + 1, lunation_len - 1), False)
        if yuexiang_norm == "既死霸":
            return ({lunation_len, 1, 2}, (lunation_len, 2), True)

    if model == "wang_zhankui":
        if yuexiang_norm == "初吉":
            return (set(range(1, lunation_len + 1)), (1, lunation_len), False)
        if yuexiang_norm == "既生霸":
            return (set(range(2, wang_day)), (2, wang_day - 1), False)
        if yuexiang_norm == "既望":
            return (set(range(wang_day, 25)), (wang_day, 24), False)
        if yuexiang_norm == "既死霸":
            days = set(range(25, lunation_len + 1)) | {1}
            return (days, (25, 1), True)

    if model == "dingdian_quarter":
        windows = {
            "初吉": (1, 3),
            "既生霸": (7, 9),
            "既望": (wang_day, min(lunation_len, wang_day + 2)),
            "既死霸": (22, 24),
        }
        lo, hi = windows[yuexiang_norm]
        return (set(range(lo, hi + 1)), (lo, hi), False)

    raise ValueError(f"Unsupported yuexiang term: {yuexiang_norm!r}")


def get_yuexiang_window(
    yuexiang_norm: str | None,
    model: str,
    lunation_len: int,
    wang_day: int,
) -> tuple[int, int]:
    """Return display (w_lo, w_hi) 1-based lunation day window for a yuexiang term."""
    _, win, _ = get_yuexiang_days(yuexiang_norm, model, lunation_len, wang_day)
    return win


def compute_de422_lunations(
    start_bce: int = 1065,
    end_bce: int = 765,
    tz_hours: float = 7.5,
    data_dir: Path = DATA_DIR,
) -> dict[str, Any]:
    """Compute all DE422 lunar phases and winter solstices from start_bce to end_bce."""
    from skyfield import almanac
    from skyfield.api import Loader

    load = Loader(str(data_dir))
    eph = load("de422.bsp")
    ts = load.timescale()
    ts.julian_calendar_cutoff = 2299161  # Standard Gregorian reform cutoff (proleptic Julian before 1582)

    t0 = ts.utc(1 - start_bce, 1, 1)
    t1 = ts.utc(1 - end_bce, 12, 31)

    # Compute lunar phases (0=New Moon, 1=First Quarter, 2=Full Moon, 3=Last Quarter)
    t_phases, y_phases = almanac.find_discrete(t0, t1, almanac.moon_phases(eph))
    # Compute seasons (3=December Winter Solstice)
    t_seasons, y_seasons = almanac.find_discrete(t0, t1, almanac.seasons(eph))

    # Extract New Moons and Full Moons
    new_moons: list[tuple[float, float, int]] = []
    full_moons: list[tuple[float, float, int]] = []
    for t, phase in zip(t_phases, y_phases):
        ut1_jd = float(t.ut1)
        tt_jd = float(t.tt)
        local_jd = ut1_jd + tz_hours / 24.0
        civil_jdn = math.floor(local_jd + 0.5)
        if int(phase) == 0:
            new_moons.append((tt_jd, local_jd, civil_jdn))
        elif int(phase) == 2:
            full_moons.append((tt_jd, local_jd, civil_jdn))

    # Extract Winter Solstices: map civil_jdn -> bce_year of the following Zhou Jianzi year
    # In Zhou Jianzi calendar, Month 1 (正月) of year Y contains the Winter Solstice of Dec (Y+1) BCE.
    solstices: list[dict[str, Any]] = []
    for t, season in zip(t_seasons, y_seasons):
        if int(season) == 3:
            ut1_jd = float(t.ut1)
            local_jd = ut1_jd + tz_hours / 24.0
            ws_jdn = math.floor(local_jd + 0.5)
            ws_bce_year, ws_month, ws_day = jdn_to_julian(ws_jdn)
            solstices.append(
                {
                    "ws_jdn": ws_jdn,
                    "ws_local_jd": local_jd,
                    "ws_tt_jd": float(t.tt),
                    "ws_julian_date": [ws_bce_year, ws_month, ws_day],
                    "zhou_bce_year": ws_bce_year - 1,
                }
            )

    # Pair each New Moon with its following Full Moon and next New Moon
    lunations: list[dict[str, Any]] = []
    fm_ptr = 0
    for idx in range(len(new_moons) - 1):
        shuo_tt, shuo_local, shuo_jdn = new_moons[idx]
        next_shuo_jdn = new_moons[idx + 1][2]
        length_days = next_shuo_jdn - shuo_jdn

        while fm_ptr < len(full_moons) and full_moons[fm_ptr][0] < shuo_tt:
            fm_ptr += 1
        if fm_ptr >= len(full_moons):
            break
        wang_tt, wang_local, wang_jdn = full_moons[fm_ptr]

        lunations.append(
            {
                "lunation_idx": idx,
                "shuo_jdn": shuo_jdn,
                "shuo_local_jd": shuo_local,
                "shuo_tt_jd": shuo_tt,
                "shuo_ganzhi": jdn_to_ganzhi(shuo_jdn),
                "wang_jdn": wang_jdn,
                "wang_local_jd": wang_local,
                "wang_tt_jd": wang_tt,
                "wang_ganzhi": jdn_to_ganzhi(wang_jdn),
                "length_days": length_days,
                "solstice_bce_year": None,
            }
        )

    # Anchor Zhou Jianzi Month 1 lunation for each BCE year using Winter Solstice
    solstice_lunation: dict[str, int] = {}
    for ws in solstices:
        ws_jdn = ws["ws_jdn"]
        zhou_year = ws["zhou_bce_year"]
        for lun in lunations:
            if lun["shuo_jdn"] <= ws_jdn < lun["shuo_jdn"] + lun["length_days"]:
                lun["solstice_bce_year"] = zhou_year
                solstice_lunation[str(zhou_year)] = lun["lunation_idx"]
                break

    # Record diagnostic Delta-T values at 1046 BCE and 776 BCE
    t_1046 = ts.utc(1 - 1046, 1, 20)
    t_776 = ts.utc(1 - 776, 9, 6)
    meta = {
        "ephemeris": "JPL DE422",
        "start_bce": start_bce,
        "end_bce": end_bce,
        "tz_hours": tz_hours,
        "delta_t_1046bce_sec": float(t_1046.delta_t),
        "delta_t_776bce_sec": float(t_776.delta_t),
        "lunation_count": len(lunations),
        "solstice_count": len(solstices),
    }

    return {
        "meta": meta,
        "lunations": lunations,
        "solstice_lunation": solstice_lunation,
        "solstices": solstices,
    }


class EphemerisOracle:
    """Fast, cached Western Zhou lunar calendar oracle backed by JPL DE422."""

    def __init__(
        self,
        cache_path: Path = CACHE_JSON_PATH,
        tz_hours: float = 7.5,
        db_path: str | Path | None = None,
        force_recompute: bool = False,
    ) -> None:
        self.cache_path = cache_path
        self.tz_hours = tz_hours
        self.db_path = db_path

        if not force_recompute and cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if abs(data.get("meta", {}).get("tz_hours", tz_hours) - tz_hours) > 1e-6:
                data = compute_de422_lunations(tz_hours=tz_hours, data_dir=cache_path.parent)
        else:
            data = compute_de422_lunations(tz_hours=tz_hours, data_dir=cache_path.parent)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        self.meta: dict[str, Any] = data["meta"]
        self.lunations: list[Lunation] = [Lunation(**row) for row in data["lunations"]]
        self.solstice_lunation: dict[int, int] = {
            int(k): int(v) for k, v in data["solstice_lunation"].items()
        }
        self.solstices: list[dict[str, Any]] = data["solstices"]

    def save_to_db(self, db_path: str | Path | None = None) -> int:
        conn = db.init_db(db_path or self.db_path)
        try:
            conn.execute("DELETE FROM lunar_phases")
            conn.executemany(
                """
                INSERT INTO lunar_phases (
                    lunation_idx, shuo_jdn, shuo_local_jd, shuo_tt_jd, shuo_ganzhi,
                    wang_jdn, wang_local_jd, wang_tt_jd, wang_ganzhi,
                    length_days, solstice_bce_year
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        l.lunation_idx,
                        l.shuo_jdn,
                        l.shuo_local_jd,
                        l.shuo_tt_jd,
                        l.shuo_ganzhi,
                        l.wang_jdn,
                        l.wang_local_jd,
                        l.wang_tt_jd,
                        l.wang_ganzhi,
                        l.length_days,
                        l.solstice_bce_year,
                    )
                    for l in self.lunations
                ],
            )
            conn.commit()
        finally:
            conn.close()
        return len(self.lunations)

    def get_month_lunation_idx(
        self, bce_year: int, month_int: int, is_intercalary: bool = False
    ) -> int:
        """Return nominal lunation index for (bce_year, month_int) in Zhou Jianzi calendar."""
        if bce_year not in self.solstice_lunation:
            raise KeyError(f"BCE year {bce_year} outside ephemeris range")
        m1_idx = self.solstice_lunation[bce_year]
        if month_int == 13:
            return m1_idx + 12
        if is_intercalary:
            return m1_idx + month_int
        return m1_idx + (month_int - 1)

    def find_lunation_by_jdn(self, jdn: int) -> Lunation | None:
        """Binary search for the lunation containing civil JDN."""
        lo, hi = 0, len(self.lunations) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            lun = self.lunations[mid]
            if jdn < lun.shuo_jdn:
                hi = mid - 1
            elif jdn >= lun.shuo_jdn + lun.length_days:
                lo = mid + 1
            else:
                return lun
        return None

    def shifted_copy(self, delta_hours: float) -> "EphemerisOracle":
        """Return an in-memory EphemerisOracle with local civil day boundaries shifted by delta_hours.

        Used to test Delta-T uncertainty (e.g., ±1 hour) and sunrise-start day (-6 hours)
        without reloading JPL DE422.
        """
        clone = object.__new__(EphemerisOracle)
        clone.cache_path = self.cache_path
        clone.tz_hours = self.tz_hours + delta_hours
        clone.db_path = self.db_path
        clone.meta = dict(self.meta, tz_hours=clone.tz_hours)
        clone.solstices = self.solstices

        shift_days = delta_hours / 24.0
        new_shuos = [math.floor(l.shuo_local_jd + shift_days + 0.5) for l in self.lunations]
        new_wangs = [math.floor(l.wang_local_jd + shift_days + 0.5) for l in self.lunations]

        new_luns: list[Lunation] = []
        for idx, l in enumerate(self.lunations):
            sj = new_shuos[idx]
            wj = new_wangs[idx]
            length = (new_shuos[idx + 1] - sj) if idx + 1 < len(new_shuos) else l.length_days
            new_luns.append(
                Lunation(
                    lunation_idx=l.lunation_idx,
                    shuo_jdn=sj,
                    shuo_local_jd=l.shuo_local_jd + shift_days,
                    shuo_tt_jd=l.shuo_tt_jd,
                    shuo_ganzhi=jdn_to_ganzhi(sj),
                    wang_jdn=wj,
                    wang_local_jd=l.wang_local_jd + shift_days,
                    wang_tt_jd=l.wang_tt_jd,
                    wang_ganzhi=jdn_to_ganzhi(wj),
                    length_days=length,
                    solstice_bce_year=l.solstice_bce_year,
                )
            )
        clone.lunations = new_luns
        clone.solstice_lunation = dict(self.solstice_lunation)
        return clone

    def check_date_feasibility(
        self,
        bce_year: int,
        month_int: int,
        is_intercalary: bool,
        yuexiang_norm: str | None,
        ganzhi_day: str,
        model: str,
        day_tol: int = 1,
        month_tol: int = 1,
    ) -> FeasibilityResult:
        """Evaluate astronomical feasibility of a dated inscription in a given BCE year."""
        target_gz_idx = ganzhi_to_idx(ganzhi_day)
        k0 = self.get_month_lunation_idx(bce_year, month_int, is_intercalary=is_intercalary)

        best: FeasibilityResult | None = None
        best_key: tuple[int, int, int] | None = None

        for mo_offset in range(-month_tol, month_tol + 1):
            k = k0 + mo_offset
            if k < 0 or k >= len(self.lunations):
                continue
            lun = self.lunations[k]
            wang_day = lun.wang_jdn - lun.shuo_jdn + 1
            valid_days, disp_win, is_cyclic = get_yuexiang_days(
                yuexiang_norm, model, lun.length_days, wang_day
            )

            # Build exact valid JDN set for lunation k (including boundary wrap-around for cyclic dark moon)
            valid_jdns = [lun.shuo_jdn + (d - 1) for d in sorted(valid_days)]
            if is_cyclic:
                # Include hui immediately before shuo_jdn (day L of lunation k-1)
                # and shuo/fei immediately after end of lunation k (day 1/2 of lunation k+1)
                valid_jdns.append(lun.shuo_jdn - 1)
                valid_jdns.append(lun.shuo_jdn + lun.length_days)
                if 2 in valid_days:
                    valid_jdns.append(lun.shuo_jdn + lun.length_days + 1)

            shuo_gz_idx = (lun.shuo_jdn + 49) % 60
            offset_fwd = (target_gz_idx - shuo_gz_idx) % 60
            cand_offsets = [offset_fwd, offset_fwd - 60]
            for off in cand_offsets:
                cand_jdn = lun.shuo_jdn + off
                lun_day = off + 1  # 1-based day relative to shuo_jdn of lunation k

                # Signed delta to nearest valid JDN
                best_d: int | None = None
                for vj in valid_jdns:
                    diff = cand_jdn - vj
                    if best_d is None or abs(diff) < abs(best_d):
                        best_d = diff
                assert best_d is not None
                delta = best_d

                # Normalize lun_day into 1..L when cand_jdn is on cyclic boundary for cleaner histograms
                disp_lun_day = lun_day
                if is_cyclic and lun_day == 0:
                    disp_lun_day = lun.length_days
                elif is_cyclic and lun_day == lun.length_days + 1:
                    disp_lun_day = 1

                in_lunation_penalty = 0 if 1 <= disp_lun_day <= lun.length_days else 1
                key = (abs(delta), abs(mo_offset), in_lunation_penalty)
                if best_key is None or key < best_key:
                    best_key = key
                    best = FeasibilityResult(
                        feasible=(abs(delta) <= day_tol),
                        best_delta_days=delta,
                        best_month_offset=mo_offset,
                        best_jdn=cand_jdn,
                        lunation_day=disp_lun_day,
                        shuo_jdn=lun.shuo_jdn,
                        wang_jdn=lun.wang_jdn,
                        window=disp_win,
                        lunation_len=lun.length_days,
                        lunation_idx=lun.lunation_idx,
                    )

        assert best is not None
        return best


if __name__ == "__main__":
    oracle = EphemerisOracle(force_recompute=not CACHE_JSON_PATH.exists())
    saved = oracle.save_to_db()
    print("=== zhou-chronos ephemeris.py complete ===")
    for k, v in oracle.meta.items():
        print(f"  {k}: {v}")
    print(f"  saved_to_sqlite_lunar_phases: {saved}")

    # Verify Shijing 776 BCE Sept 6 anchor
    jdn_776 = julian_to_jdn(776, 9, 6)
    gz_776 = jdn_to_ganzhi(jdn_776)
    lun_776 = oracle.find_lunation_by_jdn(jdn_776)
    m10_idx = oracle.get_month_lunation_idx(776, 10, False)
    print(
        f"  Anchor 776 BCE Sept 6: JDN={jdn_776}, ganzhi={gz_776}, "
        f"shuo_jdn={lun_776.shuo_jdn if lun_776 else None} ({lun_776.shuo_ganzhi if lun_776 else None}), "
        f"lunation_idx={lun_776.lunation_idx if lun_776 else None}, Zhou_Month10_idx={m10_idx}"
    )
