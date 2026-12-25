"""Ingest wjhuah/BIRD corpus, normalize allographs deterministically, and flag dated Western Zhou vessels."""

from __future__ import annotations

import csv
import hashlib
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Iterable

import db

BASE_DIR = Path(__file__).resolve().parent
BIRD_DIR = BASE_DIR / "vendor" / "BIRD"
BIRD_REPO_URL = "https://github.com/wjhuah/BIRD.git"

STEMS = "甲乙丙丁戊己庚辛壬癸"
BRANCHES = "子丑寅卯辰巳午未申酉戌亥"
GANZHI_60: tuple[str, ...] = tuple(STEMS[i % 10] + BRANCHES[i % 12] for i in range(60))
GANZHI_SET: frozenset[str] = frozenset(GANZHI_60)
GANZHI_RE = re.compile("|".join(GANZHI_60))

# Curated non-ambiguous paleographic / orthographic variants present in BIRD.
# Avoids semantic/phonetic loans in *.edge (e.g. 在->載, 人->年, 死->尸, 庚->康, 申->神, 格->霸).
CURATED_SAFE_CHAR_MAP: dict[str, str] = {
    "朢": "望",
    "魄": "霸",
    "𩊚": "霸",
    "㛙": "辛",
    "㰳": "懿",
    "卲": "昭",
    "𤔲": "司",
    "卄": "廿",
    "宫": "宮",
    "册": "冊",
    "内": "內",
    "乍": "作",
}

# Context-safe epigraphic regex normalizations
CONTEXT_SAFE_REGEX: list[tuple[re.Pattern[str], str]] = [
    # `才 在` appears in Western_Zhou.edge; restrict to royal/calendrical locative frames
    (re.compile(r"([王辰])才"), r"\1在"),
    # Fix simplified->traditional conversion artifact in BIRD (e.g. 癸醜 -> 癸丑)
    (re.compile(r"([甲乙丙丁戊己庚辛壬癸])醜"), r"\1丑"),
]

# Candidate detection regexes (applied to normalized_text)
LUNAR_PHASE_RE = re.compile(
    r"初吉|既生霸|既望|既死霸|哉生霸|旁生霸|旁死霸|既霸|(?:既死|既生)(?=" + "|".join(GANZHI_60) + r")"
)
FORMULAIC_YEAR_RE = re.compile(r"[萬万億永千百]年")
YEAR_MARKER_RE = re.compile(r"(?:元|正|初|[一二三四五六七八九十廿卅卌又]{1,5})(?:年|祀)")
MONTH_MARKER_RE = re.compile(r"(?:閏|闰)?(?:正|初|[一二三四五六七八九十又]{1,3})月")

# Scraping artifact patterns observed in BIRD/data/dating.csv
LEADING_META_RE = re.compile(r"^\s*\d+[，,\.、\s]*釋文[：:]\s*")
EMBEDDED_RECORD_RE = re.compile(
    r"(\d{4,5})1[\.、，,\s]*斷代[：:]\s*西周(早期|中期|晚期)?\s*2[\.、，,\s]*釋文[：:]\s*"
)


def ensure_bird_repo(bird_dir: Path = BIRD_DIR) -> Path:
    """Clone wjhuah/BIRD if not already present locally."""
    if not (bird_dir / "data" / "dating.csv").exists():
        bird_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--depth", "1", BIRD_REPO_URL, str(bird_dir)],
            check=True,
        )
    return bird_dir


def load_edge_files(bird_data_dir: Path) -> list[tuple[str, str, str]]:
    """Read all (source_file, src_char, dst_char) pairs from BIRD's *.edge files."""
    edges: list[tuple[str, str, str]] = []
    for edge_path in sorted(bird_data_dir.glob("*.edge")):
        with edge_path.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                parts = line.split()
                if len(parts) >= 2:
                    edges.append((edge_path.name, parts[0], parts[1]))
    return edges


class AllographNormalizer:
    """Deterministic paleographic allograph normalizer grounded in BIRD *.edge."""

    def __init__(self, edges: Iterable[tuple[str, str, str]]) -> None:
        self.raw_edges: list[tuple[str, str, str]] = list(edges)
        self.char_map: dict[str, str] = {}
        self.safe_edge_pairs: set[tuple[str, str]] = set()
        self._build_map()

    def _build_map(self) -> None:
        # Step 1: Collect unique Ext-B+ -> BMP mappings from Western_Zhou.edge
        wz_targets: dict[str, set[str]] = defaultdict(set)
        for src_file, src, dst in self.raw_edges:
            if src_file != "Western_Zhou.edge":
                continue
            if len(src) == 1 and len(dst) == 1 and ord(src) >= 0x20000 and ord(dst) < 0x20000:
                wz_targets[src].add(dst)

        for src, dsts in wz_targets.items():
            if len(dsts) == 1:
                dst = next(iter(dsts))
                self.char_map[src] = dst
                self.safe_edge_pairs.add((src, dst))

        # Step 2: Overlay curated non-ambiguous paleographic variants
        for src, dst in CURATED_SAFE_CHAR_MAP.items():
            self.char_map[src] = dst
            self.safe_edge_pairs.add((src, dst))

        self._trans_table = str.maketrans(self.char_map)

    def normalize(self, text: str) -> str:
        """Apply deterministic character-level and context-safe epigraphic normalization."""
        out = text.strip().translate(self._trans_table)
        for pat, repl in CONTEXT_SAFE_REGEX:
            out = pat.sub(repl, out)
        return out


def clean_and_split_row(
    row_id: str, dynasty: str, period: str, raw_text: str
) -> list[tuple[str, str, str, str, str]]:
    """Clean scraping metadata prefixes and split merged records in dating.csv.

    Returns a list of (vessel_id, source_row_id, dynasty, period, cleaned_raw_text).
    """
    text = LEADING_META_RE.sub("", raw_text.strip())
    matches = list(EMBEDDED_RECORD_RE.finditer(text))
    if not matches:
        return [(row_id, row_id, dynasty, period, text)]

    results: list[tuple[str, str, str, str, str]] = []
    # First segment belongs to the original row_id
    first_seg = text[: matches[0].start()].strip()
    if first_seg:
        results.append((row_id, row_id, dynasty, period, first_seg))

    for idx, m in enumerate(matches):
        sub_id = m.group(1)
        sub_period = m.group(2) or period
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        seg = text[start:end].strip()
        if seg:
            results.append((sub_id, row_id, dynasty, sub_period, seg))
    return results


def classify_dated_candidate(normalized_text: str) -> tuple[bool, str]:
    """Deterministically flag whether a Western Zhou inscription is a dated candidate."""
    reasons: list[str] = []
    has_lunar = bool(LUNAR_PHASE_RE.search(normalized_text))
    text_no_formula = FORMULAIC_YEAR_RE.sub("", normalized_text)
    has_year = bool(YEAR_MARKER_RE.search(text_no_formula))
    has_month = bool(MONTH_MARKER_RE.search(normalized_text))
    has_gz = bool(GANZHI_RE.search(normalized_text))

    if has_lunar:
        reasons.append("lunar_marker")
    if has_year and has_month:
        reasons.append("year+month")
    if has_month and has_gz:
        reasons.append("month+ganzhi")
    if has_year and has_gz:
        reasons.append("year+ganzhi")

    return (len(reasons) > 0, ",".join(reasons))


def ingest_corpus(
    db_path: str | Path | None = None,
    bird_dir: Path = BIRD_DIR,
) -> dict[str, int]:
    """Ingest BIRD *.edge and Western Zhou rows from dating.csv into SQLite."""
    ensure_bird_repo(bird_dir)
    data_dir = bird_dir / "data"
    dating_csv = data_dir / "dating.csv"
    if not dating_csv.exists():
        raise FileNotFoundError(f"Missing BIRD dating.csv at {dating_csv}")

    edges = load_edge_files(data_dir)
    normalizer = AllographNormalizer(edges)

    conn = db.init_db(db_path)
    try:
        conn.execute("DELETE FROM allograph_edges")
        conn.executemany(
            """
            INSERT INTO allograph_edges (source_file, src_char, dst_char, is_safe_canonical)
            VALUES (?, ?, ?, ?)
            """,
            [
                (src_file, src, dst, 1 if (src, dst) in normalizer.safe_edge_pairs else 0)
                for src_file, src, dst in edges
            ],
        )

        total_rows = 0
        wz_raw_rows = 0
        wz_vessels = 0
        wz_candidates = 0
        lunar_candidates = 0
        anomalies_cleaned = 0

        with dating_csv.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                total_rows += 1
                if row["dynasty"].strip() != "西周":
                    continue
                wz_raw_rows += 1
                raw_text = row["text"]
                if "斷代" in raw_text or "釋文" in raw_text:
                    anomalies_cleaned += 1

                cleaned_records = clean_and_split_row(
                    row["id"].strip(),
                    row["dynasty"].strip(),
                    row["period"].strip(),
                    raw_text,
                )
                for vessel_id, source_row_id, dynasty, period, cleaned_raw in cleaned_records:
                    norm_text = normalizer.normalize(cleaned_raw)
                    norm_hash = hashlib.sha256(norm_text.encode("utf-8")).hexdigest()
                    is_cand, reason = classify_dated_candidate(norm_text)
                    wz_vessels += 1
                    if is_cand:
                        wz_candidates += 1
                        if "lunar_marker" in reason:
                            lunar_candidates += 1

                    conn.execute(
                        """
                        INSERT INTO inscriptions (
                            vessel_id, source_row_id, dynasty, period,
                            raw_text, normalized_text, normalized_hash,
                            is_dated_candidate, candidate_reason
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(vessel_id) DO UPDATE SET
                            source_row_id=excluded.source_row_id,
                            dynasty=excluded.dynasty,
                            period=excluded.period,
                            raw_text=excluded.raw_text,
                            normalized_text=excluded.normalized_text,
                            normalized_hash=excluded.normalized_hash,
                            is_dated_candidate=excluded.is_dated_candidate,
                            candidate_reason=excluded.candidate_reason
                        """,
                        (
                            vessel_id,
                            source_row_id,
                            dynasty,
                            period,
                            cleaned_raw,
                            norm_text,
                            norm_hash,
                            1 if is_cand else 0,
                            reason,
                        ),
                    )
        conn.commit()
    finally:
        conn.close()

    return {
        "total_dating_csv_rows": total_rows,
        "total_edge_rows": len(edges),
        "safe_canonical_char_rules": len(normalizer.char_map),
        "wz_raw_rows": wz_raw_rows,
        "wz_anomalies_cleaned": anomalies_cleaned,
        "wz_vessels_ingested": wz_vessels,
        "wz_dated_candidates": wz_candidates,
        "wz_lunar_marker_candidates": lunar_candidates,
    }


if __name__ == "__main__":
    stats = ingest_corpus()
    print("=== zhou-chronos ingest.py complete ===")
    for k, v in stats.items():
        print(f"  {k}: {v}")
