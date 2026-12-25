"""Shared SQLite database schema and connection helpers for zhou-chronos (v0.2)."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "zhou_chronos.db"

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS allograph_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,
    src_char TEXT NOT NULL,
    dst_char TEXT NOT NULL,
    is_safe_canonical INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_allograph_src ON allograph_edges(src_char);

CREATE TABLE IF NOT EXISTS inscriptions (
    vessel_id TEXT PRIMARY KEY,
    source_row_id TEXT NOT NULL,
    dynasty TEXT NOT NULL,
    period TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    normalized_hash TEXT NOT NULL,
    is_dated_candidate INTEGER NOT NULL DEFAULT 0,
    candidate_reason TEXT NOT NULL DEFAULT '',
    source_corpus TEXT NOT NULL DEFAULT 'BIRD',
    vessel_name TEXT NOT NULL DEFAULT '',
    catalog_ref TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_inscriptions_dynasty ON inscriptions(dynasty);
CREATE INDEX IF NOT EXISTS idx_inscriptions_candidate ON inscriptions(is_dated_candidate);

CREATE TABLE IF NOT EXISTS extractions (
    vessel_id TEXT NOT NULL,
    normalized_hash TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    validated_json TEXT NOT NULL,
    has_year INTEGER NOT NULL DEFAULT 0,
    has_month INTEGER NOT NULL DEFAULT 0,
    has_yuexiang INTEGER NOT NULL DEFAULT 0,
    has_ganzhi INTEGER NOT NULL DEFAULT 0,
    date_parts_count INTEGER NOT NULL DEFAULT 0,
    span_valid INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    PRIMARY KEY (vessel_id, normalized_hash, provider, model, schema_version),
    FOREIGN KEY (vessel_id) REFERENCES inscriptions(vessel_id)
);

CREATE INDEX IF NOT EXISTS idx_extractions_parts ON extractions(date_parts_count, span_valid);

CREATE TABLE IF NOT EXISTS extraction_rejections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vessel_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    field_name TEXT NOT NULL,
    attempted_value TEXT,
    attempted_span TEXT,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prosopography_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vessel_a TEXT NOT NULL,
    vessel_b TEXT NOT NULL,
    shared_entity TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    span_a TEXT NOT NULL,
    span_b TEXT NOT NULL,
    same_reign_hard INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_proso_vessels ON prosopography_edges(vessel_a, vessel_b);

CREATE TABLE IF NOT EXISTS lunar_phases (
    lunation_idx INTEGER PRIMARY KEY,
    shuo_jdn INTEGER NOT NULL,
    shuo_local_jd REAL NOT NULL,
    shuo_tt_jd REAL NOT NULL,
    shuo_ganzhi TEXT NOT NULL,
    wang_jdn INTEGER NOT NULL,
    wang_local_jd REAL NOT NULL,
    wang_tt_jd REAL NOT NULL,
    wang_ganzhi TEXT NOT NULL,
    length_days INTEGER NOT NULL,
    solstice_bce_year INTEGER
);

CREATE TABLE IF NOT EXISTS solver_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    chronology_model TEXT NOT NULL,
    yuexiang_model TEXT NOT NULL,
    day_tol INTEGER NOT NULL,
    month_tol INTEGER NOT NULL,
    total_vessels INTEGER NOT NULL,
    satisfied_vessels INTEGER NOT NULL,
    sat_rate REAL NOT NULL,
    hard_conflicts INTEGER NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chronology_synthesis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant TEXT NOT NULL,
    yuexiang_model TEXT NOT NULL,
    total_vessels INTEGER NOT NULL,
    satisfied_vessels INTEGER NOT NULL,
    sat_rate REAL NOT NULL,
    reigns_json TEXT NOT NULL,
    bounds_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS radiocarbon_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lab_id TEXT NOT NULL,
    site_name TEXT NOT NULL,
    context_code TEXT NOT NULL DEFAULT '',
    anchor_group TEXT NOT NULL,
    material TEXT NOT NULL DEFAULT '',
    old_wood_risk INTEGER NOT NULL DEFAULT 0,
    bp_age REAL NOT NULL,
    bp_sigma REAL NOT NULL,
    cal_68_bce TEXT NOT NULL DEFAULT '',
    cal_95_bce TEXT NOT NULL DEFAULT '',
    source_dataset TEXT NOT NULL,
    source_ref TEXT NOT NULL DEFAULT '',
    verbatim_row TEXT NOT NULL,
    UNIQUE(lab_id, source_dataset)
);

CREATE INDEX IF NOT EXISTS idx_c14_anchor_group ON radiocarbon_samples(anchor_group);

CREATE TABLE IF NOT EXISTS radiocarbon_eval (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_name TEXT NOT NULL,
    yuexiang_model TEXT NOT NULL,
    astro_sat INTEGER NOT NULL,
    astro_total INTEGER NOT NULL,
    c14_log_lik REAL NOT NULL,
    c14_details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def get_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_path = os.environ.get("ZHOU_CHRONOS_DB")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = get_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, col_def: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def init_db(db_path: str | Path | None = None) -> sqlite3.Connection:
    conn = connect(db_path)
    conn.executescript(SCHEMA_SQL)
    # Idempotent migrations for existing v0.1 databases
    _ensure_column(conn, "inscriptions", "source_corpus", "TEXT NOT NULL DEFAULT 'BIRD'")
    _ensure_column(conn, "inscriptions", "vessel_name", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "inscriptions", "catalog_ref", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "prosopography_edges", "same_reign_hard", "INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    return conn
