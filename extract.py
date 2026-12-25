"""Structured zero-hallucination date, king, palace, and prosopography extractor for zhou-chronos.

Supports pluggable providers via environment variables:
  - ZHOU_CHRONOS_PROVIDER: 'deterministic' (default if no API key), 'openai', 'anthropic', 'gemini'
  - ZHOU_CHRONOS_MODEL: model identifier (optional; provider default used if unset)

Every extracted component MUST pass programmatic zero-hallucination validation:
  1. verbatim_span (and year_verbatim_span if present) must be an exact substring of normalized_text.
  2. ganzhi_day must be a valid member of the 60-cycle sexagenary set.
  3. yuexiang_norm must be a valid normalized lunar phase term.
  4. prosopography names must NOT be bare generic titles/collectives without a personal/clan name.
Any failed item is rejected and logged to SQLite table `extraction_rejections`.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import db
from ephemeris import GANZHI_60, GANZHI_TO_IDX

SCHEMA_VERSION = "v1.0"

VALID_YUEXIANG = frozenset(
    {"初吉", "既生霸", "既望", "既死霸", "哉生霸", "旁生霸", "旁死霸", "既霸"}
)

GENERIC_TITLE_BLOCKLIST = frozenset(
    {
        "王",
        "天子",
        "先王",
        "文武",
        "尹氏",
        "作冊尹",
        "作冊",
        "作冊內史",
        "內史",
        "內史尹",
        "太史",
        "大史",
        "史",
        "宰",
        "司馬",
        "司徒",
        "司工",
        "司士",
        "司寇",
        "膳夫",
        "師氏",
        "太師",
        "大師",
        "師",
        "師尹",
        "小臣",
        "公族",
        "多君",
        "百姓",
        "百僚",
        "有司",
        "邦君",
        "諸侯",
        "南諸侯",
        "公",
        "伯",
        "叔",
        "季",
        "侯",
        "氏",
        "伯氏",
        "君氏",
        "小子",
        "友",
        "多友",
        "朋友",
        "婚媾",
        "南淮夷",
        "淮夷",
        "玁狁",
        "鬼方",
        "東國",
        "虎臣",
        "邑人",
        "甸人",
        "守",
        "官",
        "犬",
        "女",
        "汝",
        "余",
        "朕",
        "我",
        "乃",
        "厥",
        "其",
        "人",
        "民",
        "臣",
        "妾",
        "僕",
        "馬",
        "車",
        "貝",
        "金",
        "田",
        "邑",
        "入門",
        "中廷",
        "大室",
        "大廟",
    }
)

GZ_ALT = "|".join(GANZHI_60)
NUM_CHARS = r"元正初一二三四五六七八九十廿卅卌又"
YEAR_NUM_RE = rf"[{NUM_CHARS}]{{1,5}}"
MONTH_NUM_RE = r"(?:正|初|十又[一二三]|十[一二三]|[一二三四五六七八九十])"
YX_RAW_RE = r"(?:初吉|既生霸|既望|既死霸|哉生霸|旁生霸|旁死霸|既霸|既死|既生)"
SEP_RE = r"[，,、\s]*"
INTER_CLAUSE_RE = r"(?:(?:王在|在)[^，,。；：]{1,10}[，,、\s]*)?"

# Full 4-part date pattern (contiguous or with short intervening location clause)
FULL_4PART_RE = re.compile(
    rf"(?:唯|惟|維|隹)?(?:王)?(?P<yr>{YEAR_NUM_RE})(?:年|祀){SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?:唯|惟|維|隹)?(?P<leap>閏|闰)?(?P<mo>{MONTH_NUM_RE})月{SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?P<yx>{YX_RAW_RE}){SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?:辰在)?(?P<gz>{GZ_ALT})"
)

# 3-part: month + yuexiang + ganzhi (year may appear separately at end of inscription)
MO_YX_GZ_RE = re.compile(
    rf"(?:唯|惟|維|隹)?(?P<leap>閏|闰)?(?P<mo>{MONTH_NUM_RE})月{SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?P<yx>{YX_RAW_RE}){SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?:辰在)?(?P<gz>{GZ_ALT})"
)

# 3-part: year + month + ganzhi (no yuexiang)
YR_MO_GZ_RE = re.compile(
    rf"(?:唯|惟|維|隹)?(?:王)?(?P<yr>{YEAR_NUM_RE})(?:年|祀){SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?:唯|惟|維|隹)?(?P<leap>閏|闰)?(?P<mo>{MONTH_NUM_RE})月{SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?:辰在)?(?P<gz>{GZ_ALT})"
)

# 3-part: year + month + yuexiang (ganzhi missing or damaged, e.g. □□)
YR_MO_YX_RE = re.compile(
    rf"(?:唯|惟|維|隹)?(?:王)?(?P<yr>{YEAR_NUM_RE})(?:年|祀){SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?:唯|惟|維|隹)?(?P<leap>閏|闰)?(?P<mo>{MONTH_NUM_RE})月{SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?P<yx>{YX_RAW_RE})"
)

# 2-part: month + ganzhi (year may appear separately at end)
MO_GZ_RE = re.compile(
    rf"(?:唯|惟|維|隹|在)?(?P<leap>閏|闰)?(?P<mo>{MONTH_NUM_RE})月{SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?:辰在)?(?P<gz>{GZ_ALT})"
)

# Standalone year clause (e.g., end-of-inscription `唯王五祀`, `唯十又二年`, `隹王二祀`)
STANDALONE_YEAR_RE = re.compile(
    rf"(?:唯|惟|維|隹)(?:王)?(?P<yr>{YEAR_NUM_RE})(?:年|祀)"
)

# 2-part: year + month (no yuexiang, no ganzhi)
YR_MO_RE = re.compile(
    rf"(?:唯|惟|維|隹)?(?:王)?(?P<yr>{YEAR_NUM_RE})(?:年|祀){SEP_RE}"
    rf"{INTER_CLAUSE_RE}"
    rf"(?:唯|惟|維|隹)?(?P<leap>閏|闰)?(?P<mo>{MONTH_NUM_RE})月"
)

# 2-part: yuexiang + ganzhi (no year, no month)
YX_GZ_RE = re.compile(
    rf"(?P<yx>{YX_RAW_RE}){SEP_RE}(?:辰在)?(?P<gz>{GZ_ALT})"
)

# Explicit king / temple anchor patterns (ordered from most specific to general)
KING_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"周康剌宮|康剌宮"), "厲王", "posthumous_temple"),
    (re.compile(r"周康宮夷宮|康宮夷宮"), "夷王", "posthumous_temple"),
    (re.compile(r"丕顯考龏王|丕顯考共王|丕顯考恭王"), "共王", "posthumous_temple"),
    (re.compile(r"周康宮穆大室|周康穆宮|康穆宮|周穆王大室|周穆王太室|穆王大室|皇考穆穆王"), "穆王", "posthumous_temple"),
    (re.compile(r"周康昭宮|康昭宮|昭大室|禘於昭王"), "昭王", "posthumous_temple"),
    (re.compile(r"周康宮|康宮"), "康王", "posthumous_temple"),
    (re.compile(r"周成大室|成大室"), "成王", "posthumous_temple"),
    (re.compile(r"西周厲王"), "厲王", "editorial_king"),
    (re.compile(r"幽王"), "幽王", "royal_name"),
    (re.compile(r"宣王"), "宣王", "royal_name"),
    (re.compile(r"厲王|剌王"), "厲王", "royal_name"),
    (re.compile(r"夷王"), "夷王", "royal_name"),
    (re.compile(r"孝王"), "孝王", "royal_name"),
    (re.compile(r"懿王"), "懿王", "royal_name"),
    (re.compile(r"共王|恭王|龔王|龏王"), "共王", "royal_name"),
    (re.compile(r"穆王"), "穆王", "royal_name"),
    (re.compile(r"昭王"), "昭王", "royal_name"),
    (re.compile(r"康王"), "康王", "royal_name"),
    (re.compile(r"成王"), "成王", "royal_name"),
    (re.compile(r"武王"), "武王", "dynastic_founder"),
    (re.compile(r"文王"), "文王", "dynastic_founder"),
]

PALACE_RE = re.compile(
    r"王在(?P<place>(?:周|宗周|成周|莽京|𬝧京|豐|鎬|鄭|奠|杜㡴|𫑕㡴|永)?[^，,。；：]{0,10}(?:宮|大室|太室|大廟|太廟|廟|圖室|新宮|京|㡴))"
)

# Curated canonical prosopography lexicon (multi-character named officials/aristocrats in Western Zhou bronzes)
# Maps surface regex -> (canonical_name, default_title, default_role)
NAMED_ENTITIES: list[tuple[str, str, str, str]] = [
    ("井伯", "井伯", "伯", "official"),
    ("井白", "井伯", "伯", "official"),
    ("井叔", "井叔", "叔", "official"),
    ("榮伯", "榮伯", "伯", "official"),
    ("益公", "益公", "公", "official"),
    ("毛伯", "毛伯", "伯", "official"),
    ("毛公", "毛公", "公", "official"),
    ("司徒毛叔", "毛叔", "司徒", "introducer"),
    ("毛叔", "毛叔", "叔", "official"),
    ("南宮乎", "南宮乎", "", "introducer"),
    ("南仲邦父", "南仲", "", "official"),
    ("南仲", "南仲", "", "official"),
    ("召伯虎", "召伯虎", "伯", "official"),
    ("虢季子白", "虢季子白", "季", "recipient"),
    ("虢旅", "虢旅", "", "official"),
    ("虢仲", "虢仲", "仲", "official"),
    ("虢叔", "虢叔", "叔", "official"),
    ("虢城公", "虢城公", "公", "official"),
    ("伯邑父", "伯邑父", "伯", "official"),
    ("伯俗父", "伯俗父", "伯", "official"),
    ("定伯", "定伯", "伯", "official"),
    ("𣄴伯", "𣄴伯", "伯", "official"),
    ("裘衛", "裘衛", "", "patron"),
    ("矩伯", "矩伯", "伯", "official"),
    ("宰琱甥", "琱甥", "宰", "introducer"),
    ("琱甥", "琱甥", "", "official"),
    ("膳夫克", "膳夫克", "膳夫", "recipient"),
    ("膳夫山", "膳夫山", "膳夫", "recipient"),
    ("司馬共", "司馬共", "司馬", "introducer"),
    ("師虎", "師虎", "師", "recipient"),
    ("師酉", "師酉", "師", "recipient"),
    ("太師虘", "師虘", "太師", "recipient"),
    ("師虘", "師虘", "師", "recipient"),
    ("師晨", "師晨", "師", "introducer"),
    ("師䢅", "師䢅", "師", "recipient"),
    ("師𠭰", "師𠭰", "師", "recipient"),
    ("師遽", "師遽", "師", "recipient"),
    ("師𬀈", "師𬀈", "師", "recipient"),
    ("師兌", "師兌", "師", "recipient"),
    ("師訇", "師訇", "師", "recipient"),
    ("師龢父", "師龢父", "師", "official"),
    ("師俗", "師俗", "師", "official"),
    ("師壽", "師壽", "師", "official"),
    ("師朕", "師朕", "師", "official"),
    ("師𩛥", "師𩛥", "師", "recipient"),
    ("內史吳", "內史吳", "內史", "scribe"),
    ("內史無𫯔", "內史無𫯔", "內史", "scribe"),
    ("太史𬀡", "太史𬀡", "太史", "scribe"),
    ("史牆", "史牆", "史", "scribe"),
    ("史翏", "史翏", "史", "scribe"),
    ("史籀", "史籀", "史", "scribe"),
    ("史虢甥", "史虢甥", "史", "scribe"),
    ("史侁", "史侁", "史", "scribe"),
    ("史淢", "史淢", "史", "scribe"),
    ("史黹", "史黹", "史", "scribe"),
    ("史頌", "史頌", "史", "recipient"),
    ("史戊", "史戊", "史", "scribe"),
    ("史趛", "史趛", "史", "scribe"),
    ("史𠦪", "史𠦪", "史", "scribe"),
    ("省史南", "省史南", "省史", "official"),
    ("宰引", "宰引", "宰", "introducer"),
    ("宰曶", "宰曶", "宰", "official"),
    ("宰頵", "宰頵", "宰", "introducer"),
    ("宰朏", "宰朏", "宰", "introducer"),
    ("宰𬢠", "宰𬢠", "宰", "introducer"),
    ("公族絔", "公族絔", "公族", "introducer"),
    ("康公", "康公", "公", "introducer"),
    ("凡仲伯", "凡仲伯", "伯", "introducer"),
    ("𩰬比", "𩰬比", "", "patron"),
    ("攸衛牧", "攸衛牧", "", "official"),
    ("作冊吳", "作冊吳", "作冊", "recipient"),
    ("作冊折", "作冊折", "作冊", "recipient"),
    ("士曶", "士曶", "士", "official"),
    ("兮甲", "兮甲", "", "recipient"),
    ("伯太師", "伯太師", "太師", "official"),
    ("伯克", "伯克", "伯", "recipient"),
    ("駒父", "駒父", "", "recipient"),
    ("叔剸父", "叔剸父", "叔", "patron"),
    ("無㠱", "無㠱", "", "recipient"),
    ("番鞠甥", "番鞠甥", "", "patron"),
    ("伯覓父", "伯覓父", "伯", "patron"),
    ("眉敖", "眉敖", "", "official"),
    ("㪔季", "㪔季", "季", "patron"),
    ("師湯父", "師湯父", "師", "official"),
    ("邢伯", "井伯", "伯", "official"),
    ("司工散", "司工散", "司工", "introducer"),
    ("晉侯蘇", "晉侯蘇", "侯", "recipient"),
    ("吳虎", "吳虎", "", "recipient"),
    ("史趞曹", "趞曹", "史", "recipient"),
    ("走馬休", "走馬休", "走馬", "recipient"),
    ("伯呂父", "伯呂父", "伯", "patron"),
    ("史伯碩父", "史伯碩父", "史", "patron"),
    ("宰獸", "宰獸", "宰", "recipient"),
    ("士山", "士山", "士", "recipient"),
    ("伯大祝追", "大祝追", "大祝", "patron"),
    ("散伯車父", "散伯車父", "伯", "patron"),
    ("虢季氏子組", "虢季氏子組", "季", "patron"),
    ("庚嬴", "庚嬴", "", "recipient"),
    ("倗叔", "倗叔", "叔", "patron"),
    ("逨", "逨", "", "recipient"),
    ("𤼈", "𤼈", "", "recipient"),
]

# Syntactic frames for dynamic extraction of named officials not in the static list
INTRODUCER_FRAME_RE = re.compile(
    r"(?P<intro>(?:宰|司馬|司徒|司工|司士|公族|師|史|內史|太師|大師|士)[^，,。；：王入]{1,3})入?(?:佑|右|詔)(?P<recip>[^，,。；：入]{1,4})"
)
SCRIBE_HAND_RE = re.compile(
    r"(?P<scribe>(?:史|內史|太史|大史|作冊)[^，,。；：授]{1,3})授王命書"
)
ROYAL_CALL_RE = re.compile(
    r"王(?:乎|呼)(?P<caller>(?:史|內史|太史|大史|作冊|宰|師|士)[^，,。；：冊命令賜召]{1,3})(?:冊)?(?:命|令|賜|召)"
)


def parse_chinese_int(s: str) -> int | None:
    """Parse classical Western Zhou Chinese numerals (1..99)."""
    s = s.strip()
    if not s:
        return None
    if s in ("元", "正", "初"):
        return 1

    digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    tens_glyph = {"十": 10, "廿": 20, "卅": 30, "卌": 40}

    if s in digits:
        return digits[s]
    if s in tens_glyph:
        return tens_glyph[s]

    # Remove connective 又 (e.g., 十又九 -> 十九, 廿又八 -> 廿八, 卅又七 -> 卅七)
    cleaned = s.replace("又", "")
    if not cleaned:
        return None
    if cleaned in digits:
        return digits[cleaned]
    if cleaned in tens_glyph:
        return tens_glyph[cleaned]

    # Pattern: [廿卅卌][一..九] or 十[一..九]
    if len(cleaned) == 2 and cleaned[0] in tens_glyph and cleaned[1] in digits:
        return tens_glyph[cleaned[0]] + digits[cleaned[1]]

    # Pattern: [二..九]十([一..九])?
    if len(cleaned) == 2 and cleaned[0] in digits and cleaned[1] == "十":
        return digits[cleaned[0]] * 10
    if len(cleaned) == 3 and cleaned[0] in digits and cleaned[1] == "十" and cleaned[2] in digits:
        return digits[cleaned[0]] * 10 + digits[cleaned[2]]

    return None


def normalize_yuexiang_raw(yx: str | None) -> str | None:
    if not yx:
        return None
    if yx == "既死":
        return "既死霸"
    if yx == "既生":
        return "既生霸"
    return yx if yx in VALID_YUEXIANG else None


def extract_deterministic(normalized_text: str) -> dict[str, Any]:
    """Deterministic Western Zhou epigraphic grammar extractor."""
    date_obj: dict[str, Any] = {
        "year_int": None,
        "month_int": None,
        "is_intercalary": False,
        "yuexiang_norm": None,
        "ganzhi_day": None,
        "verbatim_span": None,
        "year_verbatim_span": None,
    }

    # 1. Date extraction (priority: 4-part -> mo+yx+gz (+ tail year) -> yr+mo+gz -> yr+mo+yx -> mo+gz (+ tail year) -> yr+mo -> yx+gz)
    m4 = FULL_4PART_RE.search(normalized_text)
    if m4:
        yr = parse_chinese_int(m4.group("yr"))
        mo = parse_chinese_int(m4.group("mo"))
        yx = normalize_yuexiang_raw(m4.group("yx"))
        gz = m4.group("gz")
        date_obj.update(
            {
                "year_int": yr,
                "month_int": mo,
                "is_intercalary": bool(m4.group("leap")) or (mo == 13),
                "yuexiang_norm": yx,
                "ganzhi_day": gz,
                "verbatim_span": m4.group(0),
            }
        )
    else:
        m_myg = MO_YX_GZ_RE.search(normalized_text)
        if m_myg:
            mo = parse_chinese_int(m_myg.group("mo"))
            yx = normalize_yuexiang_raw(m_myg.group("yx"))
            gz = m_myg.group("gz")
            date_obj.update(
                {
                    "month_int": mo,
                    "is_intercalary": bool(m_myg.group("leap")) or (mo == 13),
                    "yuexiang_norm": yx,
                    "ganzhi_day": gz,
                    "verbatim_span": m_myg.group(0),
                }
            )
            # Check for separate standalone year clause (e.g. end-of-inscription `唯王五祀`, `唯十又二年`)
            for m_yr in STANDALONE_YEAR_RE.finditer(normalized_text):
                # Guard against formulaic 萬年/永年 (already excluded by YEAR_NUM_RE, double-check)
                yr_val = parse_chinese_int(m_yr.group("yr"))
                if yr_val is not None and 1 <= yr_val <= 60:
                    date_obj["year_int"] = yr_val
                    date_obj["year_verbatim_span"] = m_yr.group(0)
                    break
        else:
            m_ymg = YR_MO_GZ_RE.search(normalized_text)
            if m_ymg:
                yr = parse_chinese_int(m_ymg.group("yr"))
                mo = parse_chinese_int(m_ymg.group("mo"))
                gz = m_ymg.group("gz")
                date_obj.update(
                    {
                        "year_int": yr,
                        "month_int": mo,
                        "is_intercalary": bool(m_ymg.group("leap")) or (mo == 13),
                        "yuexiang_norm": None,
                        "ganzhi_day": gz,
                        "verbatim_span": m_ymg.group(0),
                    }
                )
            else:
                m_ymy = YR_MO_YX_RE.search(normalized_text)
                if m_ymy:
                    yr = parse_chinese_int(m_ymy.group("yr"))
                    mo = parse_chinese_int(m_ymy.group("mo"))
                    yx = normalize_yuexiang_raw(m_ymy.group("yx"))
                    date_obj.update(
                        {
                            "year_int": yr,
                            "month_int": mo,
                            "is_intercalary": bool(m_ymy.group("leap")) or (mo == 13),
                            "yuexiang_norm": yx,
                            "ganzhi_day": None,
                            "verbatim_span": m_ymy.group(0),
                        }
                    )
                else:
                    m_mg = MO_GZ_RE.search(normalized_text)
                    if m_mg:
                        mo = parse_chinese_int(m_mg.group("mo"))
                        gz = m_mg.group("gz")
                        date_obj.update(
                            {
                                "month_int": mo,
                                "is_intercalary": bool(m_mg.group("leap")) or (mo == 13),
                                "yuexiang_norm": None,
                                "ganzhi_day": gz,
                                "verbatim_span": m_mg.group(0),
                            }
                        )
                        for m_yr in STANDALONE_YEAR_RE.finditer(normalized_text):
                            yr_val = parse_chinese_int(m_yr.group("yr"))
                            if yr_val is not None and 1 <= yr_val <= 60:
                                date_obj["year_int"] = yr_val
                                date_obj["year_verbatim_span"] = m_yr.group(0)
                                break
                    else:
                        m_ym = YR_MO_RE.search(normalized_text)
                        if m_ym:
                            yr = parse_chinese_int(m_ym.group("yr"))
                            mo = parse_chinese_int(m_ym.group("mo"))
                            date_obj.update(
                                {
                                    "year_int": yr,
                                    "month_int": mo,
                                    "is_intercalary": bool(m_ym.group("leap")) or (mo == 13),
                                    "verbatim_span": m_ym.group(0),
                                }
                            )
                        else:
                            m_yg = YX_GZ_RE.search(normalized_text)
                            if m_yg:
                                date_obj.update(
                                    {
                                        "yuexiang_norm": normalize_yuexiang_raw(m_yg.group("yx")),
                                        "ganzhi_day": m_yg.group("gz"),
                                        "verbatim_span": m_yg.group(0),
                                    }
                                )

    # 2. Explicit king / royal temple extraction (prefer latest king in dynastic order)
    king_order = {
        "文王": 0, "武王": 1, "成王": 2, "康王": 3, "昭王": 4, "穆王": 5,
        "共王": 6, "懿王": 7, "孝王": 8, "夷王": 9, "厲王": 10, "宣王": 11, "幽王": 12,
    }
    explicit_king: dict[str, Any] | None = None
    best_rank: tuple[int, int] = (-1, -1)
    for pat, king_name, mention_type in KING_PATTERNS:
        mk = pat.search(normalized_text)
        if mk:
            # Prefer non-founder mentions over dynastic founders, and latest king in Western Zhou order
            non_founder = 0 if mention_type == "dynastic_founder" else 1
            rank = (non_founder, king_order.get(king_name, -1))
            if rank > best_rank:
                best_rank = rank
                explicit_king = {
                    "king_name": king_name,
                    "mention_type": mention_type,
                    "verbatim_span": mk.group(0),
                }

    # 3. Palace extraction
    palace: dict[str, Any] | None = None
    mp = PALACE_RE.search(normalized_text)
    if mp:
        palace = {
            "place_name": mp.group("place"),
            "verbatim_span": mp.group(0),
        }

    # 4. Prosopography extraction
    proso: list[dict[str, str]] = []
    seen_names: set[str] = set()

    # 4a. Static multi-character named officials/aristocrats (longest match first)
    for surface, canon, title, role in NAMED_ENTITIES:
        if surface in normalized_text and canon not in seen_names:
            seen_names.add(canon)
            proso.append(
                {
                    "name": canon,
                    "title": title,
                    "role": role,
                    "verbatim_span": surface,
                }
            )

    # 4b. Dynamic court syntactic frames (introducer, scribe, royal caller)
    for m in INTRODUCER_FRAME_RE.finditer(normalized_text):
        person = m.group("intro").strip()
        if person and person not in seen_names and person not in GENERIC_TITLE_BLOCKLIST:
            if not any(person in sn or sn in person for sn in seen_names):
                seen_names.add(person)
                proso.append(
                    {
                        "name": person,
                        "title": "",
                        "role": "introducer",
                        "verbatim_span": m.group(0),
                    }
                )

    for m in SCRIBE_HAND_RE.finditer(normalized_text):
        scribe = m.group("scribe").strip()
        if scribe and scribe not in seen_names and scribe not in GENERIC_TITLE_BLOCKLIST:
            if not any(scribe in sn or sn in scribe for sn in seen_names):
                seen_names.add(scribe)
                proso.append(
                    {
                        "name": scribe,
                        "title": "史",
                        "role": "scribe",
                        "verbatim_span": m.group(0),
                    }
                )

    for m in ROYAL_CALL_RE.finditer(normalized_text):
        caller = m.group("caller").strip()
        if caller and caller not in seen_names and caller not in GENERIC_TITLE_BLOCKLIST:
            if not any(caller in sn or sn in caller for sn in seen_names):
                seen_names.add(caller)
                proso.append(
                    {
                        "name": caller,
                        "title": "",
                        "role": "scribe",
                        "verbatim_span": m.group(0),
                    }
                )

    return {
        "date": date_obj,
        "explicit_king": explicit_king,
        "prosopography": proso,
        "palace": palace,
    }


def _call_llm_provider(provider: str, model: str, normalized_text: str) -> dict[str, Any]:
    """Optional LLM structured JSON extraction via OpenAI / Gemini / Anthropic REST API."""
    import httpx

    system_prompt = (
        "You are an expert Western Zhou bronze epigrapher. Extract structured JSON with keys: "
        "`date` ({year_int, month_int, is_intercalary, yuexiang_norm, ganzhi_day, verbatim_span, year_verbatim_span}), "
        "`explicit_king` ({king_name, mention_type, verbatim_span} or null), "
        "`prosopography` (list of {name, title, role, verbatim_span}, excluding bare generic titles), "
        "`palace` ({place_name, verbatim_span} or null). "
        "Every verbatim_span MUST be an exact contiguous substring of the input text. Output ONLY valid JSON."
    )

    if provider == "openai":
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY not set")
        resp = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "response_format": {"type": "json_object"},
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": normalized_text},
                ],
            },
            timeout=60.0,
        )
        resp.raise_for_status()
        return json.loads(resp.json()["choices"][0]["message"]["content"])

    if provider == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY / GOOGLE_API_KEY not set")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        resp = httpx.post(
            url,
            json={
                "contents": [{"parts": [{"text": f"{system_prompt}\n\nTEXT:\n{normalized_text}"}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
            },
            timeout=60.0,
        )
        resp.raise_for_status()
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)

    if provider == "anthropic":
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        resp = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            json={
                "model": model,
                "max_tokens": 1024,
                "temperature": 0,
                "system": system_prompt,
                "messages": [{"role": "user", "content": normalized_text}],
            },
            timeout=60.0,
        )
        resp.raise_for_status()
        text = resp.json()["content"][0]["text"]
        return json.loads(text)

    raise ValueError(f"Unsupported provider: {provider!r}")


def validate_extraction(
    vessel_id: str,
    normalized_text: str,
    raw_obj: dict[str, Any],
    provider: str = "deterministic",
) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    """Programmatically verify verbatim_span, 60-cycle ganzhi, yuexiang, and prosopography rules.

    Returns (validated_obj, rejections_list, all_spans_valid).
    """
    rejections: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat()

    def log_rej(field: str, val: Any, span: Any, reason: str) -> None:
        rejections.append(
            {
                "vessel_id": vessel_id,
                "provider": provider,
                "field_name": field,
                "attempted_value": json.dumps(val, ensure_ascii=False) if val is not None else None,
                "attempted_span": str(span) if span is not None else None,
                "reason": reason,
                "created_at": now,
            }
        )

    # Validate date
    raw_date = raw_obj.get("date") or {}
    val_date: dict[str, Any] = {
        "year_int": raw_date.get("year_int"),
        "month_int": raw_date.get("month_int"),
        "is_intercalary": bool(raw_date.get("is_intercalary", False)),
        "yuexiang_norm": raw_date.get("yuexiang_norm"),
        "ganzhi_day": raw_date.get("ganzhi_day"),
        "verbatim_span": raw_date.get("verbatim_span"),
        "year_verbatim_span": raw_date.get("year_verbatim_span"),
    }

    date_span = val_date["verbatim_span"]
    has_any_date = any(
        val_date[k] is not None for k in ("year_int", "month_int", "yuexiang_norm", "ganzhi_day")
    )
    if has_any_date:
        if not isinstance(date_span, str) or not date_span or date_span not in normalized_text:
            log_rej("date", val_date, date_span, "date verbatim_span not found in normalized_text")
            val_date = {
                "year_int": None,
                "month_int": None,
                "is_intercalary": False,
                "yuexiang_norm": None,
                "ganzhi_day": None,
                "verbatim_span": None,
                "year_verbatim_span": None,
            }
        else:
            # Verify optional separate year_verbatim_span
            yr_span = val_date["year_verbatim_span"]
            if yr_span is not None and (not isinstance(yr_span, str) or yr_span not in normalized_text):
                log_rej("date.year_int", val_date["year_int"], yr_span, "year_verbatim_span not found in normalized_text")
                val_date["year_int"] = None
                val_date["year_verbatim_span"] = None

            # Verify year_int bounds
            if val_date["year_int"] is not None:
                if not isinstance(val_date["year_int"], int) or not (1 <= val_date["year_int"] <= 60):
                    log_rej("date.year_int", val_date["year_int"], date_span, "year_int out of valid range 1..60")
                    val_date["year_int"] = None

            # Verify month_int bounds
            if val_date["month_int"] is not None:
                if not isinstance(val_date["month_int"], int) or not (1 <= val_date["month_int"] <= 13):
                    log_rej("date.month_int", val_date["month_int"], date_span, "month_int out of valid range 1..13")
                    val_date["month_int"] = None

            # Verify yuexiang_norm
            if val_date["yuexiang_norm"] is not None and val_date["yuexiang_norm"] not in VALID_YUEXIANG:
                log_rej("date.yuexiang_norm", val_date["yuexiang_norm"], date_span, "invalid yuexiang_norm")
                val_date["yuexiang_norm"] = None

            # Verify 60-cycle ganzhi_day
            if val_date["ganzhi_day"] is not None and val_date["ganzhi_day"] not in GANZHI_TO_IDX:
                log_rej("date.ganzhi_day", val_date["ganzhi_day"], date_span, "invalid 60-cycle ganzhi_day")
                val_date["ganzhi_day"] = None

    # Validate explicit_king
    raw_king = raw_obj.get("explicit_king")
    val_king = None
    if isinstance(raw_king, dict) and raw_king.get("king_name"):
        kspan = raw_king.get("verbatim_span")
        if isinstance(kspan, str) and kspan and kspan in normalized_text:
            val_king = {
                "king_name": str(raw_king["king_name"]),
                "mention_type": str(raw_king.get("mention_type", "royal_name")),
                "verbatim_span": kspan,
            }
        else:
            log_rej("explicit_king", raw_king.get("king_name"), kspan, "explicit_king verbatim_span not in normalized_text")

    # Validate palace
    raw_palace = raw_obj.get("palace")
    val_palace = None
    if isinstance(raw_palace, dict) and raw_palace.get("place_name"):
        pspan = raw_palace.get("verbatim_span")
        if isinstance(pspan, str) and pspan and pspan in normalized_text:
            val_palace = {
                "place_name": str(raw_palace["place_name"]),
                "verbatim_span": pspan,
            }
        else:
            log_rej("palace", raw_palace.get("place_name"), pspan, "palace verbatim_span not in normalized_text")

    # Validate prosopography
    raw_proso = raw_obj.get("prosopography") or []
    val_proso: list[dict[str, str]] = []
    seen_proso: set[str] = set()
    for item in raw_proso:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        span = item.get("verbatim_span")
        if not name or name in GENERIC_TITLE_BLOCKLIST:
            log_rej("prosopography", name, span, "bare generic title or empty name rejected")
            continue
        if not isinstance(span, str) or not span or span not in normalized_text:
            log_rej("prosopography", name, span, "prosopography verbatim_span not in normalized_text")
            continue
        if name in seen_proso:
            continue
        seen_proso.add(name)
        val_proso.append(
            {
                "name": name,
                "title": str(item.get("title", "")),
                "role": str(item.get("role", "official")),
                "verbatim_span": span,
            }
        )

    validated = {
        "date": val_date,
        "explicit_king": val_king,
        "prosopography": val_proso,
        "palace": val_palace,
    }
    span_valid = len(rejections) == 0
    return validated, rejections, span_valid


def resolve_provider_and_model() -> tuple[str, str]:
    provider = os.environ.get("ZHOU_CHRONOS_PROVIDER", "").strip().lower()
    if not provider:
        if os.environ.get("OPENAI_API_KEY"):
            provider = "openai"
        elif os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            provider = "gemini"
        elif os.environ.get("ANTHROPIC_API_KEY"):
            provider = "anthropic"
        else:
            provider = "deterministic"

    defaults = {
        "deterministic": "epigraphic-grammar-v1",
        "openai": "gpt-4o-mini",
        "gemini": "gemini-2.5-flash",
        "anthropic": "claude-3-5-sonnet-latest",
    }
    model = os.environ.get("ZHOU_CHRONOS_MODEL", "").strip() or defaults.get(provider, "default")
    return provider, model


def run_extraction(
    db_path: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run idempotent, cached extraction over 100% of candidate dated Western Zhou inscriptions."""
    provider, model = resolve_provider_and_model()
    conn = db.init_db(db_path)
    try:
        candidates = conn.execute(
            """
            SELECT vessel_id, period, normalized_text, normalized_hash
            FROM inscriptions
            WHERE dynasty = '西周' AND is_dated_candidate = 1
            ORDER BY CAST(vessel_id AS INTEGER)
            """
        ).fetchall()

        cached_hits = 0
        extracted_new = 0
        total_rejections = 0
        part_counts = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0}
        span_valid_count = 0

        for row in candidates:
            vid = row["vessel_id"]
            norm_text = row["normalized_text"]
            norm_hash = row["normalized_hash"]

            if not force:
                existing = conn.execute(
                    """
                    SELECT date_parts_count, span_valid
                    FROM extractions
                    WHERE vessel_id = ? AND normalized_hash = ? AND provider = ? AND model = ? AND schema_version = ?
                    """,
                    (vid, norm_hash, provider, model, SCHEMA_VERSION),
                ).fetchone()
                if existing is not None:
                    cached_hits += 1
                    part_counts[existing["date_parts_count"]] += 1
                    if existing["span_valid"]:
                        span_valid_count += 1
                    continue

            if provider == "deterministic":
                raw_obj = extract_deterministic(norm_text)
            else:
                raw_obj = _call_llm_provider(provider, model, norm_text)

            validated, rejections, span_valid = validate_extraction(
                vid, norm_text, raw_obj, provider=provider
            )

            d = validated["date"]
            has_y = 1 if d["year_int"] is not None else 0
            has_m = 1 if d["month_int"] is not None else 0
            has_yx = 1 if d["yuexiang_norm"] is not None else 0
            has_gz = 1 if d["ganzhi_day"] is not None else 0
            parts = has_y + has_m + has_yx + has_gz

            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT INTO extractions (
                    vessel_id, normalized_hash, provider, model, schema_version,
                    raw_json, validated_json,
                    has_year, has_month, has_yuexiang, has_ganzhi,
                    date_parts_count, span_valid, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(vessel_id, normalized_hash, provider, model, schema_version) DO UPDATE SET
                    raw_json=excluded.raw_json,
                    validated_json=excluded.validated_json,
                    has_year=excluded.has_year,
                    has_month=excluded.has_month,
                    has_yuexiang=excluded.has_yuexiang,
                    has_ganzhi=excluded.has_ganzhi,
                    date_parts_count=excluded.date_parts_count,
                    span_valid=excluded.span_valid,
                    created_at=excluded.created_at
                """,
                (
                    vid,
                    norm_hash,
                    provider,
                    model,
                    SCHEMA_VERSION,
                    json.dumps(raw_obj, ensure_ascii=False),
                    json.dumps(validated, ensure_ascii=False),
                    has_y,
                    has_m,
                    has_yx,
                    has_gz,
                    parts,
                    1 if span_valid else 0,
                    now,
                ),
            )

            if rejections:
                conn.executemany(
                    """
                    INSERT INTO extraction_rejections (
                        vessel_id, provider, field_name, attempted_value,
                        attempted_span, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            r["vessel_id"],
                            r["provider"],
                            r["field_name"],
                            r["attempted_value"],
                            r["attempted_span"],
                            r["reason"],
                            r["created_at"],
                        )
                        for r in rejections
                    ],
                )
                total_rejections += len(rejections)

            extracted_new += 1
            part_counts[parts] += 1
            if span_valid:
                span_valid_count += 1

        conn.commit()
    finally:
        conn.close()

    return {
        "provider": provider,
        "model": model,
        "total_candidates": len(candidates),
        "cached_hits": cached_hits,
        "extracted_new": extracted_new,
        "span_valid_count": span_valid_count,
        "total_rejections": total_rejections,
        "date_parts_4": part_counts[4],
        "date_parts_3": part_counts[3],
        "date_parts_2": part_counts[2],
        "date_parts_1": part_counts[1],
        "date_parts_0": part_counts[0],
    }


if __name__ == "__main__":
    stats = run_extraction()
    print("=== zhou-chronos extract.py complete ===")
    for k, v in stats.items():
        print(f"  {k}: {v}")
