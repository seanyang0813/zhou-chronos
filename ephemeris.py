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
ZHANG_ODEH_CACHE_PATH = DATA_DIR / "lunar_phases_zhang_odeh.json"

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


@dataclass(frozen=True)
class OdehLunation:
    lunation_idx: int
    shuo_jdn: int
    start_jdn: int
    fei_jdn: int
    wang_end_jdn: int
    length_days: int
    v_waning: dict[str, float]
    v_waxing: dict[str, float]
    solstice_bce_year: int | None = None


def _eval_sun_moon_altaz_batched(
    eph: Any,
    ts: Any,
    tt_jds: Any,
    lat_deg: float,
    lon_deg: float,
    need_sun: bool = True,
    need_moon: bool = True,
    need_sep_sd: bool = False,
    batch_size: int = 16384,
) -> dict[str, Any]:
    """Vectorized batched topocentric Sun/Moon altitude and Odeh geometry via JPL DE422."""
    import numpy as np
    from skyfield.api import wgs84

    tt_arr = np.asarray(tt_jds, dtype=np.float64)
    n = tt_arr.shape[0]
    out: dict[str, Any] = {}
    if need_sun:
        out["sun_alt"] = np.empty(n, dtype=np.float64)
    if need_moon:
        out["moon_alt"] = np.empty(n, dtype=np.float64)
    if need_sep_sd:
        out["sep_rad"] = np.empty(n, dtype=np.float64)
        out["moon_dist_km"] = np.empty(n, dtype=np.float64)

    topos = eph["earth"] + wgs84.latlon(lat_deg, lon_deg)
    sun_body = eph["sun"]
    moon_body = eph["moon"]

    for start in range(0, n, batch_size):
        end = min(start + batch_size, n)
        t_vec = ts.tt_jd(tt_arr[start:end])
        obs = topos.at(t_vec)
        sun_app = obs.observe(sun_body).apparent() if (need_sun or need_sep_sd) else None
        moon_app = obs.observe(moon_body).apparent() if (need_moon or need_sep_sd) else None
        if need_sun:
            out["sun_alt"][start:end] = sun_app.altaz()[0].degrees
        if need_moon:
            out["moon_alt"][start:end] = moon_app.altaz()[0].degrees
        if need_sep_sd:
            out["sep_rad"][start:end] = sun_app.separation_from(moon_app).radians
            out["moon_dist_km"][start:end] = moon_app.distance().km

    return out


def compute_zhang_odeh_lunations(
    start_bce: int = 1065,
    end_bce: int = 765,
    lat_deg: float = 34.26,
    lon_deg: float = 108.94,
    v_thresh: float = 2.0,
    data_dir: Path = DATA_DIR,
) -> dict[str, Any]:
    """Compute Zhang (2023) Odeh (2004) lunar crescent visibility + DE422 sunrise calendar.

    For every lunation in 1065-765 BCE at Haojing/Xi'an (34.26°N, 108.94°E):
      - Calendar day begins at topocentric sunrise (sun_alt = -0.833° ascending).
      - Month begins on `start_jdn`: first morning waning crescent invisibility (V_waning < v_thresh).
      - `fei_jdn`: first evening waxing crescent visibility (V_waxing >= v_thresh).
      - `wang_end_jdn`: sunrise-to-sunrise civil day containing true opposition (`wang_tt_jd`).
      - Stores raw Odeh V-values for offsets {-2,-1,0,+1} (waning) and {0,+1,+2,+3} (waxing)
        so alternate visibility thresholds (e.g. Zone A V >= 5.65) can be derived instantaneously.
    """
    import numpy as np
    from skyfield.api import Loader

    base_cache = data_dir / "lunar_phases_de422.json"
    if base_cache.exists():
        base_data = json.loads(base_cache.read_text(encoding="utf-8"))
    else:
        base_data = compute_de422_lunations(start_bce=start_bce, end_bce=end_bce, data_dir=data_dir)

    base_luns = base_data["lunations"]
    solstices = base_data["solstices"]

    load = Loader(str(data_dir))
    eph = load("de422.bsp")
    ts = load.timescale()
    ts.julian_calendar_cutoff = 2299161

    # 1. Collect all unique JDNs needed for sunrise and sunset
    sr_jdns_set: set[int] = set()
    ss_jdns_set: set[int] = set()
    for l in base_luns:
        sj = int(l["shuo_jdn"])
        wj = int(l["wang_jdn"])
        for off in (-2, -1, 0, 1):
            sr_jdns_set.add(sj + off)
        for off in (0, 1, 2, 3):
            ss_jdns_set.add(sj + off)
        for off in (-1, 0, 1, 2):
            sr_jdns_set.add(wj + off)
    for ws in solstices:
        wsj = int(ws["ws_jdn"])
        for off in (-1, 0, 1, 2):
            sr_jdns_set.add(wsj + off)

    sr_jdns = np.array(sorted(sr_jdns_set), dtype=np.int64)
    ss_jdns = np.array(sorted(ss_jdns_set), dtype=np.int64)

    # 2. Vectorized sunrise solver (local 04:00..08:00, 17 points @ 15-min)
    # Local noon UT1 = D - lon_deg / 360.0
    sr_offsets_days = np.linspace(-8.0, -4.0, 17) / 24.0
    sr_ut1_grid = (sr_jdns[:, None] - lon_deg / 360.0) + sr_offsets_days[None, :]
    sr_tt_grid = ts.ut1_jd(sr_ut1_grid.ravel()).tt.reshape(sr_ut1_grid.shape)
    sr_sun_alt = _eval_sun_moon_altaz_batched(
        eph, ts, sr_tt_grid.ravel(), lat_deg, lon_deg, need_sun=True, need_moon=False
    )["sun_alt"].reshape(sr_tt_grid.shape)

    sr_tt_map: dict[int, float] = {}
    thresh = -0.833
    for i, d_jdn in enumerate(sr_jdns):
        alts = sr_sun_alt[i]
        tts = sr_tt_grid[i]
        cross = np.where((alts[:-1] < thresh) & (alts[1:] >= thresh))[0]
        if len(cross) > 0:
            j = int(cross[0])
            frac = (thresh - alts[j]) / (alts[j + 1] - alts[j])
            sr_tt_map[int(d_jdn)] = float(tts[j] + frac * (tts[j + 1] - tts[j]))
        else:
            sr_tt_map[int(d_jdn)] = float(tts[8])

    # 3. Vectorized sunset solver (local 16:00..20:00, 17 points @ 15-min)
    ss_offsets_days = np.linspace(4.0, 8.0, 17) / 24.0
    ss_ut1_grid = (ss_jdns[:, None] - lon_deg / 360.0) + ss_offsets_days[None, :]
    ss_tt_grid = ts.ut1_jd(ss_ut1_grid.ravel()).tt.reshape(ss_ut1_grid.shape)
    ss_sun_alt = _eval_sun_moon_altaz_batched(
        eph, ts, ss_tt_grid.ravel(), lat_deg, lon_deg, need_sun=True, need_moon=False
    )["sun_alt"].reshape(ss_tt_grid.shape)

    ss_tt_map: dict[int, float] = {}
    for i, d_jdn in enumerate(ss_jdns):
        alts = ss_sun_alt[i]
        tts = ss_tt_grid[i]
        cross = np.where((alts[:-1] >= thresh) & (alts[1:] < thresh))[0]
        if len(cross) > 0:
            j = int(cross[0])
            frac = (thresh - alts[j]) / (alts[j + 1] - alts[j])
            ss_tt_map[int(d_jdn)] = float(tts[j] + frac * (tts[j + 1] - tts[j]))
        else:
            ss_tt_map[int(d_jdn)] = float(tts[8])

    # 4. Vectorized Odeh (2004) morning waning crescent visibility on shuo + {-2, -1, 0, +1}
    wan_jdns_set: set[int] = set()
    wax_jdns_set: set[int] = set()
    for l in base_luns:
        sj = int(l["shuo_jdn"])
        for off in (-2, -1, 0, 1):
            wan_jdns_set.add(sj + off)
        for off in (0, 1, 2, 3):
            wax_jdns_set.add(sj + off)

    wan_jdns = np.array(sorted(wan_jdns_set), dtype=np.int64)
    wan_sr_tt = np.array([sr_tt_map[int(d)] for d in wan_jdns], dtype=np.float64)
    wan_moon_at_sr = _eval_sun_moon_altaz_batched(
        eph, ts, wan_sr_tt, lat_deg, lon_deg, need_sun=False, need_moon=True
    )["moon_alt"]

    wan_v_arr = np.full(len(wan_jdns), -99.0, dtype=np.float64)
    wan_cand_idx = np.where(wan_moon_at_sr > -0.5)[0]
    if len(wan_cand_idx) > 0:
        lag_grid = np.linspace(-180.0, 0.0, 13) / 1440.0  # [T_sr - 180m .. T_sr]
        cand_tt_grid = wan_sr_tt[wan_cand_idx, None] + lag_grid[None, :]
        cand_m_alt = _eval_sun_moon_altaz_batched(
            eph, ts, cand_tt_grid.ravel(), lat_deg, lon_deg, need_sun=False, need_moon=True
        )["moon_alt"].reshape(cand_tt_grid.shape)

        t_best_wan = np.empty(len(wan_cand_idx), dtype=np.float64)
        for ii in range(len(wan_cand_idx)):
            alts = cand_m_alt[ii]
            tts = cand_tt_grid[ii]
            t_sr = wan_sr_tt[wan_cand_idx[ii]]
            cross = np.where((alts[:-1] < thresh) & (alts[1:] >= thresh))[0]
            if len(cross) > 0:
                j = int(cross[-1])
                frac = (thresh - alts[j]) / (alts[j + 1] - alts[j])
                t_mr = float(tts[j] + frac * (tts[j + 1] - tts[j]))
                lag_days = max(0.0, min(180.0 / 1440.0, t_sr - t_mr))
            elif alts[0] >= thresh:
                lag_days = 180.0 / 1440.0
            else:
                lag_days = 0.0
            t_best_wan[ii] = t_sr - (4.0 / 9.0) * lag_days

        geom = _eval_sun_moon_altaz_batched(
            eph, ts, t_best_wan, lat_deg, lon_deg, need_sun=True, need_moon=True, need_sep_sd=True
        )
        arcv = geom["moon_alt"] - geom["sun_alt"]
        sd_arcmin = np.degrees(np.arcsin(1737.4 / geom["moon_dist_km"])) * 60.0
        w_val = sd_arcmin * (1.0 - np.cos(geom["sep_rad"]))
        v_val = arcv - (-0.1018 * w_val**3 + 0.7319 * w_val**2 - 6.3226 * w_val + 7.1651)
        v_val = np.where(geom["moon_alt"] <= 0.0, -99.0, v_val)
        wan_v_arr[wan_cand_idx] = v_val

    wan_v_map: dict[int, float] = {int(d): float(v) for d, v in zip(wan_jdns, wan_v_arr)}

    # 5. Vectorized Odeh (2004) evening waxing crescent visibility on shuo + {0, +1, +2, +3}
    wax_jdns = np.array(sorted(wax_jdns_set), dtype=np.int64)
    wax_ss_tt = np.array([ss_tt_map[int(d)] for d in wax_jdns], dtype=np.float64)
    wax_moon_at_ss = _eval_sun_moon_altaz_batched(
        eph, ts, wax_ss_tt, lat_deg, lon_deg, need_sun=False, need_moon=True
    )["moon_alt"]

    wax_v_arr = np.full(len(wax_jdns), -99.0, dtype=np.float64)
    wax_cand_idx = np.where(wax_moon_at_ss > -0.5)[0]
    if len(wax_cand_idx) > 0:
        lag_grid = np.linspace(0.0, 180.0, 13) / 1440.0  # [T_ss .. T_ss + 180m]
        cand_tt_grid = wax_ss_tt[wax_cand_idx, None] + lag_grid[None, :]
        cand_m_alt = _eval_sun_moon_altaz_batched(
            eph, ts, cand_tt_grid.ravel(), lat_deg, lon_deg, need_sun=False, need_moon=True
        )["moon_alt"].reshape(cand_tt_grid.shape)

        t_best_wax = np.empty(len(wax_cand_idx), dtype=np.float64)
        for ii in range(len(wax_cand_idx)):
            alts = cand_m_alt[ii]
            tts = cand_tt_grid[ii]
            t_ss = wax_ss_tt[wax_cand_idx[ii]]
            cross = np.where((alts[:-1] >= thresh) & (alts[1:] < thresh))[0]
            if len(cross) > 0:
                j = int(cross[0])
                frac = (thresh - alts[j]) / (alts[j + 1] - alts[j])
                t_ms = float(tts[j] + frac * (tts[j + 1] - tts[j]))
                lag_days = max(0.0, min(180.0 / 1440.0, t_ms - t_ss))
            elif alts[-1] >= thresh:
                lag_days = 180.0 / 1440.0
            else:
                lag_days = 0.0
            t_best_wax[ii] = t_ss + (4.0 / 9.0) * lag_days

        geom = _eval_sun_moon_altaz_batched(
            eph, ts, t_best_wax, lat_deg, lon_deg, need_sun=True, need_moon=True, need_sep_sd=True
        )
        arcv = geom["moon_alt"] - geom["sun_alt"]
        sd_arcmin = np.degrees(np.arcsin(1737.4 / geom["moon_dist_km"])) * 60.0
        w_val = sd_arcmin * (1.0 - np.cos(geom["sep_rad"]))
        v_val = arcv - (-0.1018 * w_val**3 + 0.7319 * w_val**2 - 6.3226 * w_val + 7.1651)
        v_val = np.where(geom["moon_alt"] <= 0.0, -99.0, v_val)
        wax_v_arr[wax_cand_idx] = v_val

    wax_v_map: dict[int, float] = {int(d): float(v) for d, v in zip(wax_jdns, wax_v_arr)}

    # 6. Build lunation records
    odeh_luns: list[dict[str, Any]] = []
    for idx, l in enumerate(base_luns):
        sj = int(l["shuo_jdn"])
        wj = int(l["wang_jdn"])
        w_tt = float(l["wang_tt_jd"])

        v_wan = {str(off): round(wan_v_map[sj + off], 3) for off in (-2, -1, 0, 1)}
        v_wax = {str(off): round(wax_v_map[sj + off], 3) for off in (0, 1, 2, 3)}

        start_jdn = sj
        for off in (-2, -1, 0, 1):
            if wan_v_map[sj + off] < v_thresh:
                start_jdn = sj + off
                break

        fei_jdn = max(start_jdn + 1, sj + 2)
        for off in (0, 1, 2, 3):
            if (sj + off) >= start_jdn and wax_v_map[sj + off] >= v_thresh:
                fei_jdn = sj + off
                break

        wang_end_jdn = wj
        for off in (-1, 0, 1):
            d = wj + off
            if sr_tt_map[d] <= w_tt < sr_tt_map[d + 1]:
                wang_end_jdn = d
                break

        odeh_luns.append({
            "lunation_idx": idx,
            "shuo_jdn": sj,
            "start_jdn": start_jdn,
            "fei_jdn": fei_jdn,
            "wang_end_jdn": wang_end_jdn,
            "length_days": 30,  # filled below
            "v_waning": v_wan,
            "v_waxing": v_wax,
            "solstice_bce_year": None,
        })

    # Compute exact lengths and verify monotonicity
    for i in range(len(odeh_luns) - 1):
        length = odeh_luns[i + 1]["start_jdn"] - odeh_luns[i]["start_jdn"]
        odeh_luns[i]["length_days"] = length
    if len(odeh_luns) >= 2:
        odeh_luns[-1]["length_days"] = 29

    # Re-anchor winter solstice lunations using sunrise-to-sunrise civil day
    solstice_sr_jdns: list[dict[str, Any]] = []
    solstice_lunation: dict[str, int] = {}
    for ws in solstices:
        wsj = int(ws["ws_jdn"])
        ws_tt = float(ws["ws_tt_jd"])
        ws_sr_jdn = wsj
        for off in (-1, 0, 1):
            d = wsj + off
            if sr_tt_map[d] <= ws_tt < sr_tt_map[d + 1]:
                ws_sr_jdn = d
                break
        zhou_year = int(ws["zhou_bce_year"])
        solstice_sr_jdns.append({"ws_sr_jdn": ws_sr_jdn, "zhou_bce_year": zhou_year})
        for lun in odeh_luns:
            if lun["start_jdn"] <= ws_sr_jdn < lun["start_jdn"] + lun["length_days"]:
                lun["solstice_bce_year"] = zhou_year
                solstice_lunation[str(zhou_year)] = lun["lunation_idx"]
                break

    lengths = [l["length_days"] for l in odeh_luns[:-1]]
    meta = {
        "ephemeris": "JPL DE422 + Odeh (2004) Crescent Visibility + Sunrise Day-Start",
        "site": f"Haojing/Xi'an ({lat_deg}N, {lon_deg}E)",
        "lat_deg": lat_deg,
        "lon_deg": lon_deg,
        "v_thresh": v_thresh,
        "start_bce": start_bce,
        "end_bce": end_bce,
        "lunation_count": len(odeh_luns),
        "mean_length_days": round(sum(lengths) / len(lengths), 4),
        "min_length_days": min(lengths),
        "max_length_days": max(lengths),
    }

    return {
        "meta": meta,
        "lunations": odeh_luns,
        "solstice_lunation": solstice_lunation,
        "solstice_sr_jdns": solstice_sr_jdns,
    }


class ZhangOdehOracle:
    """Fast, cached Zhang (2023) Odeh (2004) crescent-visibility + sunrise calendar oracle.

    Partitions every lunation k into exact, non-overlapping sunrise-to-sunrise civil days:
      - 既死霸: [start_jdn[k] .. fei_jdn[k]]  (first waning invisibility through evening waxing sighting)
      - 既生霸: [fei_jdn[k] + 1 .. wang_end_jdn[k]]  (day after fei through day containing opposition)
      - 既望:   [wang_end_jdn[k] + 1 .. start_jdn[k+1] - 1]  (day after opposition through last waning visibility)
      - 初吉:   entire month [start_jdn[k] .. start_jdn[k+1] - 1] (for included/excluded testing)
    """

    def __init__(
        self,
        cache_path: Path = ZHANG_ODEH_CACHE_PATH,
        v_thresh: float = 2.0,
        force_recompute: bool = False,
    ) -> None:
        self.cache_path = cache_path
        self.v_thresh = v_thresh

        if not force_recompute and cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
        else:
            data = compute_zhang_odeh_lunations(v_thresh=2.0, data_dir=cache_path.parent)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        raw_luns = data["lunations"]
        solstice_sr_jdns = data.get("solstice_sr_jdns", [])

        # Re-derive start_jdn / fei_jdn in memory if v_thresh differs from cached 2.0
        cached_v = float(data["meta"].get("v_thresh", 2.0))
        if abs(v_thresh - cached_v) > 1e-6:
            rebuilt: list[dict[str, Any]] = []
            for l in raw_luns:
                sj = int(l["shuo_jdn"])
                v_wan = l["v_waning"]
                v_wax = l["v_waxing"]
                start_jdn = sj
                for off in (-2, -1, 0, 1):
                    if float(v_wan[str(off)]) < v_thresh:
                        start_jdn = sj + off
                        break
                fei_jdn = max(start_jdn + 1, sj + 2)
                for off in (0, 1, 2, 3):
                    if (sj + off) >= start_jdn and float(v_wax[str(off)]) >= v_thresh:
                        fei_jdn = sj + off
                        break
                rebuilt.append({
                    **l,
                    "start_jdn": start_jdn,
                    "fei_jdn": fei_jdn,
                    "solstice_bce_year": None,
                })
            for i in range(len(rebuilt) - 1):
                rebuilt[i]["length_days"] = rebuilt[i + 1]["start_jdn"] - rebuilt[i]["start_jdn"]
            rebuilt[-1]["length_days"] = 29

            sol_map: dict[int, int] = {}
            for ws in solstice_sr_jdns:
                ws_sr_jdn = int(ws["ws_sr_jdn"])
                zy = int(ws["zhou_bce_year"])
                for lun in rebuilt:
                    if lun["start_jdn"] <= ws_sr_jdn < lun["start_jdn"] + lun["length_days"]:
                        lun["solstice_bce_year"] = zy
                        sol_map[zy] = int(lun["lunation_idx"])
                        break
            lengths = [l["length_days"] for l in rebuilt[:-1]]
            self.meta = dict(
                data["meta"],
                v_thresh=v_thresh,
                mean_length_days=round(sum(lengths) / len(lengths), 4),
                min_length_days=min(lengths),
                max_length_days=max(lengths),
            )
            self.lunations = [OdehLunation(**r) for r in rebuilt]
            self.solstice_lunation = sol_map
        else:
            self.meta = dict(data["meta"])
            self.lunations = [OdehLunation(**r) for r in raw_luns]
            self.solstice_lunation = {int(k): int(v) for k, v in data["solstice_lunation"].items()}

        # Precompute exact non-overlapping ganzhi sets per lunation
        gz60 = GANZHI_60
        self.month_gz: list[frozenset[str]] = []
        self.phase_gz: list[dict[str, frozenset[str]]] = []
        for l in self.lunations:
            end_excl = l.start_jdn + l.length_days
            m_set = frozenset(gz60[(d + 49) % 60] for d in range(l.start_jdn, end_excl))
            jsb_set = frozenset(gz60[(d + 49) % 60] for d in range(l.fei_jdn + 1, l.wang_end_jdn + 1))
            jw_set = frozenset(gz60[(d + 49) % 60] for d in range(l.wang_end_jdn + 1, end_excl))
            jsiba_set = frozenset(gz60[(d + 49) % 60] for d in range(l.start_jdn, l.fei_jdn + 1))
            self.month_gz.append(m_set)
            self.phase_gz.append({
                "既死霸": jsiba_set,
                "既生霸": jsb_set,
                "既望": jw_set,
                "初吉": m_set,
            })

    def get_month_lunation_idx(
        self, bce_year: int, month_int: int, is_intercalary: bool = False
    ) -> int:
        if bce_year not in self.solstice_lunation:
            raise KeyError(f"BCE year {bce_year} outside Odeh ephemeris range")
        m1_idx = self.solstice_lunation[bce_year]
        if month_int == 13:
            return m1_idx + 12
        if is_intercalary:
            return m1_idx + month_int
        return m1_idx + (month_int - 1)

    def check_date_strict(
        self,
        bce_year: int,
        month_int: int,
        is_intercalary: bool,
        yuexiang_norm: str | None,
        ganzhi_day: str,
        mo_offset: int = 0,
    ) -> tuple[bool, int | None]:
        """Return (feasible, 1-based month day or None) under strict Odeh sunrise partition."""
        k = self.get_month_lunation_idx(bce_year, month_int, is_intercalary=is_intercalary) + mo_offset
        if not (0 <= k < len(self.lunations)):
            return (False, None)
        if yuexiang_norm is None:
            ok = ganzhi_day in self.month_gz[k]
        elif yuexiang_norm == "初吉":
            ok = True  # Non-lunar under Zhang (2023) Hyp C (use month_gz for included/excluded)
        else:
            ok = ganzhi_day in self.phase_gz[k][yuexiang_norm]
        if not ok:
            return (False, None)
        l = self.lunations[k]
        gz_idx = ganzhi_to_idx(ganzhi_day)
        start_gz_idx = (l.start_jdn + 49) % 60
        day_1b = (gz_idx - start_gz_idx) % 60 + 1
        return (True, day_1b if 1 <= day_1b <= l.length_days else None)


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
