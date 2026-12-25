"""IntCal20 Radiocarbon (14C) Bayesian Calibration & Western Zhou Anchor Engine (v0.3-exp).

Zero-hallucination radiocarbon layer built strictly from three verified open-access datasets:
  1. IntCal20 Northern Hemisphere calibration curve (Reimer et al. 2020, Radiocarbon 62(4)):
     `data/intcal20.14c`
  2. Chinese Archaeological Radiocarbon Databank v2023.4 (Nature Scientific Data, Oct 2025,
     DOI: 10.5281/zenodo.17107786): `data/china_14c_databank_v2023_4.xlsx`
  3. Ouyang et al. (Jan 2025, Radiocarbon 67(1), DOI: 10.1017/RDC.2024.117):
     Liulihe Yan State noble tombs M1902 & M1905 osteological AMS 14C Table 1:
     `data/ouyang_2025_liulihe.pdf`

Calendar convention:
  - Historical BCE year `theta` (positive integer, e.g., 1046 for 1046 BCE) maps to
    `cal_BP = 1949 + theta` (exact convention with no year 0: 1950 CE = 0 cal BP,
    1 CE = 1949 cal BP, 1 BCE = 1950 cal BP, 1046 BCE = 2995 cal BP).
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import openpyxl
from pypdf import PdfReader

import db

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
INTCAL20_PATH = DATA_DIR / "intcal20.14c"
ZENODO_XLSX_PATH = DATA_DIR / "china_14c_databank_v2023_4.xlsx"
OUYANG_PDF_PATH = DATA_DIR / "ouyang_2025_liulihe.pdf"
GUO_2001_PDF_PATH = DATA_DIR / "guo_2001_tianma_qucun.pdf"
XSZ_2022_EXTRACT_PATH = DATA_DIR / "xsz_2022_selected_extract.json"

GRID_MIN_BCE = 400
GRID_MAX_BCE = 1400


@dataclass
class CalibratedPosterior:
    """Normalized 1-year grid posterior distribution over historical BCE years."""

    bce_years: np.ndarray  # ascending integers [GRID_MIN_BCE .. GRID_MAX_BCE]
    probs: np.ndarray      # sums to 1.0
    map_bce: int
    median_bce: int
    hpd_68: list[tuple[int, int]]  # list of (older_bce, younger_bce) intervals
    hpd_95: list[tuple[int, int]]

    def prob_at(self, bce_year: int) -> float:
        idx = int(bce_year) - int(self.bce_years[0])
        if 0 <= idx < len(self.probs):
            return float(self.probs[idx])
        return 0.0

    def log_prob_at(self, bce_year: int, floor: float = 1e-12) -> float:
        return math.log(max(self.prob_at(bce_year), floor))

    def in_hpd_95(self, bce_year: int) -> bool:
        return any(younger <= bce_year <= older for older, younger in self.hpd_95)

    def hpd_str(self, level: int = 95) -> str:
        ivs = self.hpd_95 if level == 95 else self.hpd_68
        return "; ".join(f"{older}–{younger} BCE" for older, younger in ivs)

    def hpd_span_years(self, level: int = 95) -> int:
        ivs = self.hpd_95 if level == 95 else self.hpd_68
        return sum(older - younger + 1 for older, younger in ivs)


def compute_hpd_intervals(bce_years: np.ndarray, probs: np.ndarray, mass: float) -> list[tuple[int, int]]:
    """Compute exact Highest Posterior Density (HPD) intervals on a 1-year discrete grid.

    Returns intervals sorted from oldest (largest BCE) to youngest (smallest BCE) as (older_bce, younger_bce).
    """
    order = np.argsort(probs)[::-1]
    cum = 0.0
    selected = np.zeros(len(probs), dtype=bool)
    for idx in order:
        selected[idx] = True
        cum += float(probs[idx])
        if cum >= mass:
            break

    intervals: list[tuple[int, int]] = []
    in_run = False
    start_yr = 0
    for i, flag in enumerate(selected):
        yr = int(bce_years[i])
        if flag and not in_run:
            start_yr = yr
            in_run = True
        elif not flag and in_run:
            intervals.append((int(bce_years[i - 1]), start_yr))
            in_run = False
    if in_run:
        intervals.append((int(bce_years[-1]), start_yr))
    # Sort oldest BCE first
    intervals.sort(key=lambda x: x[0], reverse=True)
    return intervals


def make_posterior(bce_years: np.ndarray, raw_weights: np.ndarray) -> CalibratedPosterior:
    """Normalize weights into a CalibratedPosterior with exact MAP, median, 68.3%, and 95.4% HPDs."""
    w = np.asarray(raw_weights, dtype=np.float64)
    w = np.maximum(w, 0.0)
    total = float(w.sum())
    if total <= 0.0 or not math.isfinite(total):
        probs = np.full(len(bce_years), 1.0 / len(bce_years), dtype=np.float64)
    else:
        probs = w / total

    map_idx = int(np.argmax(probs))
    map_bce = int(bce_years[map_idx])
    cdf = np.cumsum(probs)
    med_idx = int(np.searchsorted(cdf, 0.5))
    med_idx = min(med_idx, len(bce_years) - 1)
    median_bce = int(bce_years[med_idx])

    hpd_68 = compute_hpd_intervals(bce_years, probs, 0.683)
    hpd_95 = compute_hpd_intervals(bce_years, probs, 0.954)
    return CalibratedPosterior(
        bce_years=bce_years,
        probs=probs,
        map_bce=map_bce,
        median_bce=median_bce,
        hpd_68=hpd_68,
        hpd_95=hpd_95,
    )


class IntCal20Curve:
    """Exact Northern Hemisphere IntCal20 (Reimer et al. 2020) calibration engine."""

    def __init__(self, curve_path: Path = INTCAL20_PATH, min_bce: int = GRID_MIN_BCE, max_bce: int = GRID_MAX_BCE):
        self.curve_path = Path(curve_path)
        if not self.curve_path.exists():
            raise FileNotFoundError(f"IntCal20 curve not found at {self.curve_path}")

        cal_bps: list[float] = []
        c14_ages: list[float] = []
        sigmas: list[float] = []
        with self.curve_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                parts = [p.strip() for p in s.split(",")]
                if len(parts) < 3:
                    continue
                cal_bps.append(float(parts[0]))
                c14_ages.append(float(parts[1]))
                sigmas.append(float(parts[2]))

        # IntCal20 file is descending in CAL BP; reverse to ascending for np.interp
        order = np.argsort(cal_bps)
        self.raw_cal_bp = np.asarray(cal_bps, dtype=np.float64)[order]
        self.raw_c14_age = np.asarray(c14_ages, dtype=np.float64)[order]
        self.raw_sigma = np.asarray(sigmas, dtype=np.float64)[order]

        self.bce_years = np.arange(min_bce, max_bce + 1, dtype=np.int64)
        self.grid_cal_bp = 1949.0 + self.bce_years.astype(np.float64)
        self.mu = np.interp(self.grid_cal_bp, self.raw_cal_bp, self.raw_c14_age)
        self.sigma = np.interp(self.grid_cal_bp, self.raw_cal_bp, self.raw_sigma)

    def likelihood_grid(self, bp_age: float, bp_sigma: float) -> np.ndarray:
        """Unnormalized Gaussian radiocarbon likelihood L(theta | y, sigma_lab) on the 1-year BCE grid."""
        var = float(bp_sigma) ** 2 + self.sigma ** 2
        return np.exp(-0.5 * ((float(bp_age) - self.mu) ** 2) / var) / np.sqrt(var)

    def calibrate_sample(self, bp_age: float, bp_sigma: float) -> CalibratedPosterior:
        """Calibrate a single unmodeled 14C determination onto the 1-year BCE grid."""
        lik = self.likelihood_grid(bp_age, bp_sigma)
        return make_posterior(self.bce_years, lik)

    def wiggle_match_sequence(
        self,
        samples_with_offsets: list[tuple[float, float, float]],
    ) -> CalibratedPosterior:
        """Exact Bayesian wiggle-matching for a sequence of known offsets before a target event.

        Each tuple is `(bp_age, bp_sigma, offset_years_before_event)`.
        If the target event occurs at `theta` BCE, sample `i` grew at `theta + offset_i` BCE
        (older = larger BCE year).
        """
        log_lik = np.zeros(len(self.bce_years), dtype=np.float64)
        for bp_age, bp_sigma, offset_yr in samples_with_offsets:
            shifted_cal_bp = self.grid_cal_bp + float(offset_yr)
            mu_s = np.interp(shifted_cal_bp, self.raw_cal_bp, self.raw_c14_age)
            sig_s = np.interp(shifted_cal_bp, self.raw_cal_bp, self.raw_sigma)
            var_s = float(bp_sigma) ** 2 + sig_s ** 2
            log_lik += -0.5 * np.log(var_s) - 0.5 * ((float(bp_age) - mu_s) ** 2) / var_s

        log_lik -= float(np.max(log_lik))
        return make_posterior(self.bce_years, np.exp(log_lik))

    def bayesian_phase_boundary(
        self,
        older_samples: list[tuple[float, float]],
        younger_samples: list[tuple[float, float]],
        t_max_bce: int = 1320,
        t_min_bce: int = 800,
        outlier_mix: float = 0.05,
        search_range_bce: tuple[int, int] = (960, 1140),
    ) -> CalibratedPosterior:
        """Exact Bayesian two-phase transition boundary posterior P(T_boundary | older, younger).

        Models `older_samples` uniformly distributed in `[T_boundary, t_max_bce]` and
        `younger_samples` uniformly distributed in `[t_min_bce, T_boundary]`, with a small
        `outlier_mix` uniform background to guard against residual intrusive/old-wood outliers.
        """
        n = len(self.bce_years)
        min_y = int(self.bce_years[0])
        idx_min = max(0, t_min_bce - min_y)
        idx_max = min(n - 1, t_max_bce - min_y)
        idx_lo = max(idx_min + 5, search_range_bce[0] - min_y)
        idx_hi = min(idx_max - 5, search_range_bce[1] - min_y)

        # Precompute normalized single-sample likelihoods on the grid
        older_liks = []
        for bp, sig in older_samples:
            l = self.likelihood_grid(bp, sig)
            l = l / max(float(l.sum()), 1e-300)
            older_liks.append(l)

        younger_liks = []
        for bp, sig in younger_samples:
            l = self.likelihood_grid(bp, sig)
            l = l / max(float(l.sum()), 1e-300)
            younger_liks.append(l)

        uniform_bg = 1.0 / float(idx_max - idx_min + 1)
        log_post = np.full(n, -1e9, dtype=np.float64)

        for t_idx in range(idx_lo, idx_hi + 1):
            # Older phase: [t_idx .. idx_max] (inclusive)
            older_span = float(idx_max - t_idx + 1)
            # Younger phase: [idx_min .. t_idx] (inclusive)
            younger_span = float(t_idx - idx_min + 1)

            lp = 0.0
            for l in older_liks:
                avg_in = float(l[t_idx : idx_max + 1].sum()) / older_span
                p_i = (1.0 - outlier_mix) * avg_in + outlier_mix * uniform_bg
                lp += math.log(max(p_i, 1e-300))
            for l in younger_liks:
                avg_in = float(l[idx_min : t_idx + 1].sum()) / younger_span
                p_i = (1.0 - outlier_mix) * avg_in + outlier_mix * uniform_bg
                lp += math.log(max(p_i, 1e-300))
            log_post[t_idx] = lp

        valid_max = float(np.max(log_post[idx_lo : idx_hi + 1]))
        weights = np.zeros(n, dtype=np.float64)
        weights[idx_lo : idx_hi + 1] = np.exp(log_post[idx_lo : idx_hi + 1] - valid_max)
        return make_posterior(self.bce_years, weights)

    def convolve_lag(
        self,
        base_posterior: CalibratedPosterior,
        lag_min: int,
        lag_max: int,
        direction: int = +1,
    ) -> CalibratedPosterior:
        """Convolve a posterior with a uniform integer lag in [lag_min, lag_max].

        direction=+1 means target_bce = base_bce + lag (target is OLDER than base, e.g., Wu_acc = M1902_death + lag).
        direction=-1 means target_bce = base_bce - lag (target is YOUNGER than base, e.g., burial = wood - old_wood_lag).
        """
        n = len(self.bce_years)
        out = np.zeros(n, dtype=np.float64)
        lags = list(range(lag_min, lag_max + 1))
        w_lag = 1.0 / float(len(lags))
        for lag in lags:
            shift = direction * lag
            if shift == 0:
                out += w_lag * base_posterior.probs
            elif shift > 0:
                out[shift:] += w_lag * base_posterior.probs[:-shift]
            else:
                s = -shift
                out[:-s] += w_lag * base_posterior.probs[s:]
        return make_posterior(self.bce_years, out)

    def shifted_likelihood_grid(self, bp_age: float, bp_sigma: float, offset_yr: float = 0.0) -> np.ndarray:
        """Unnormalized Gaussian likelihood L(theta + offset_yr | y, sigma) on the 1-year BCE grid."""
        if offset_yr == 0.0:
            return self.likelihood_grid(bp_age, bp_sigma)
        shifted_cal_bp = self.grid_cal_bp + float(offset_yr)
        mu_s = np.interp(shifted_cal_bp, self.raw_cal_bp, self.raw_c14_age)
        sig_s = np.interp(shifted_cal_bp, self.raw_cal_bp, self.raw_sigma)
        var_s = float(bp_sigma) ** 2 + sig_s ** 2
        return np.exp(-0.5 * ((float(bp_age) - mu_s) ** 2) / var_s) / np.sqrt(var_s)

    def ordered_events_sequence(
        self,
        event_likelihoods: list[np.ndarray],
        min_gaps: list[int],
        max_gaps: list[int] | None = None,
        search_range_bce: tuple[int, int] = (650, 1150),
    ) -> list[CalibratedPosterior]:
        """Exact forward-backward DP for ordered events E_0 > E_1 > ... > E_{m-1} (older BCE first).

        Enforces `min_gaps[i] <= t_i - t_{i+1} <= max_gaps[i]` for each consecutive pair `(i, i+1)`.
        Returns exact normalized marginal `CalibratedPosterior` for every event `i`.
        """
        m = len(event_likelihoods)
        assert m >= 2 and len(min_gaps) == m - 1
        if max_gaps is None:
            max_gaps = [500] * (m - 1)
        assert len(max_gaps) == m - 1

        min_y = int(self.bce_years[0])
        i_lo = max(0, search_range_bce[0] - min_y)
        i_hi = min(len(self.bce_years) - 1, search_range_bce[1] - min_y)
        g_len = i_hi - i_lo + 1

        L = [np.asarray(ev[i_lo : i_hi + 1], dtype=np.float64).copy() for ev in event_likelihoods]
        for i in range(m):
            mx = float(np.max(L[i]))
            if mx > 0.0:
                L[i] /= mx

        # Forward DP (oldest i=0 -> youngest i=m-1): t_{i-1} in [t_i + g_min, t_i + g_max]
        F = [np.zeros(g_len, dtype=np.float64) for _ in range(m)]
        F[0] = L[0].copy()
        s0 = float(F[0].sum())
        if s0 > 0:
            F[0] /= s0

        for i in range(1, m):
            g_min = min_gaps[i - 1]
            g_max = max_gaps[i - 1]
            csum = np.concatenate(([0.0], np.cumsum(F[i - 1])))
            y_idx = np.arange(g_len)
            u_lo = np.clip(y_idx + g_min, 0, g_len)
            u_hi = np.clip(y_idx + g_max + 1, 0, g_len)
            trans = np.where(u_lo < u_hi, csum[u_hi] - csum[u_lo], 0.0)
            F[i] = L[i] * trans
            si = float(F[i].sum())
            if si > 0:
                F[i] /= si

        # Backward DP (youngest i=m-1 -> oldest i=0): t_{i+1} in [t_i - g_max, t_i - g_min]
        B = [np.zeros(g_len, dtype=np.float64) for _ in range(m)]
        B[m - 1] = np.ones(g_len, dtype=np.float64)
        for i in range(m - 2, -1, -1):
            g_min = min_gaps[i]
            g_max = max_gaps[i]
            prod_next = L[i + 1] * B[i + 1]
            csum = np.concatenate(([0.0], np.cumsum(prod_next)))
            u_idx = np.arange(g_len)
            y_lo = np.clip(u_idx - g_max, 0, g_len)
            y_hi = np.clip(u_idx - g_min + 1, 0, g_len)
            B[i] = np.where(y_lo < y_hi, csum[y_hi] - csum[y_lo], 0.0)
            si = float(B[i].sum())
            if si > 0:
                B[i] /= si

        posteriors: list[CalibratedPosterior] = []
        for i in range(m):
            full_w = np.zeros(len(self.bce_years), dtype=np.float64)
            full_w[i_lo : i_hi + 1] = F[i] * B[i]
            posteriors.append(make_posterior(self.bce_years, full_w))
        return posteriors

    def ordered_phases_boundaries(
        self,
        phase_samples_list: list[list[tuple[float, float]]],
        search_range_bce: tuple[int, int] = (700, 1150),
        min_phase_dur: int = 10,
        max_phase_dur: int = 120,
        outlier_mix: float = 0.05,
    ) -> list[CalibratedPosterior]:
        """Exact Bayesian sequential multi-phase model over P ordered contiguous phases.

        Boundaries satisfy `b_0 > b_1 > ... > b_P` (in BCE years, older = larger).
        Returns exact marginal `CalibratedPosterior` for every boundary `b_0 .. b_P`
        (`b_0` = Upper Boundary, `b_P` = Lower Boundary).
        """
        n_phases = len(phase_samples_list)
        min_y = int(self.bce_years[0])
        i_lo = max(0, search_range_bce[0] - min_y)
        i_hi = min(len(self.bce_years) - 1, search_range_bce[1] - min_y)
        g_len = i_hi - i_lo + 1
        uniform_bg = 1.0 / float(g_len)

        # Build log-transition matrix W_p[u, v] for b_p = u (older) -> b_{p+1} = v (younger), u > v
        u_idx = np.arange(g_len)[:, None]
        v_idx = np.arange(g_len)[None, :]
        dur = u_idx - v_idx
        valid_mask = (dur >= min_phase_dur) & (dur <= max_phase_dur)
        safe_dur = np.where(valid_mask, dur + 1.0, 1.0)

        W_mats: list[np.ndarray] = []
        for samples in phase_samples_list:
            log_w = np.zeros((g_len, g_len), dtype=np.float64)
            for bp, sig in samples:
                lik = self.likelihood_grid(bp, sig)[i_lo : i_hi + 1]
                s_lik = float(lik.sum())
                if s_lik > 0.0:
                    lik = lik / s_lik
                csum = np.concatenate(([0.0], np.cumsum(lik)))
                # sum over [v .. u] inclusive = csum[u + 1] - csum[v]
                seg_sum = np.where(valid_mask, csum[u_idx + 1] - csum[v_idx], 0.0)
                avg_in = seg_sum / safe_dur
                p_s = (1.0 - outlier_mix) * avg_in + outlier_mix * uniform_bg
                log_w += np.where(valid_mask, np.log(np.maximum(p_s, 1e-300)), 0.0)
            mx = float(np.max(log_w[valid_mask]))
            W = np.where(valid_mask, np.exp(log_w - mx), 0.0)
            W_mats.append(W)

        # Forward DP: F[p][v] = sum_u F[p-1][u] * W[p-1][u, v]
        F = [np.zeros(g_len, dtype=np.float64) for _ in range(n_phases + 1)]
        F[0] = np.ones(g_len, dtype=np.float64) / float(g_len)
        for p in range(n_phases):
            F[p + 1] = F[p] @ W_mats[p]
            s = float(F[p + 1].sum())
            if s > 0.0:
                F[p + 1] /= s

        # Backward DP: B[p][u] = sum_v W[p][u, v] * B[p+1][v]
        B = [np.zeros(g_len, dtype=np.float64) for _ in range(n_phases + 1)]
        B[n_phases] = np.ones(g_len, dtype=np.float64)
        for p in range(n_phases - 1, -1, -1):
            B[p] = W_mats[p] @ B[p + 1]
            s = float(B[p].sum())
            if s > 0.0:
                B[p] /= s

        posteriors: list[CalibratedPosterior] = []
        for p in range(n_phases + 1):
            full_w = np.zeros(len(self.bce_years), dtype=np.float64)
            full_w[i_lo : i_hi + 1] = F[p] * B[p]
            posteriors.append(make_posterior(self.bce_years, full_w))
        return posteriors

    def hallstatt_slope_diagnostic(self, lab_sigma: float = 20.0) -> dict[str, dict[str, float]]:
        """Quantify IntCal20 calendar resolution across Early, Mid, and Late Western Zhou.

        Simulates a noiseless measurement `y = mu_IntCal(theta) ± lab_sigma` at every 5th year
        in each sub-period and measures the mean & max 95.4% HPD width (exposing the Hallstatt plateau).
        """
        periods = {
            "Early WZ (1050–950 BCE)": (950, 1050),
            "Mid WZ (950–850 BCE)": (850, 950),
            "Late WZ / Pre-Hallstatt (850–801 BCE)": (801, 850),
            "Late WZ / Steep Drop (800–771 BCE)": (771, 800),
            "Early Eastern Zhou / Hallstatt Plateau (750–700 BCE)": (700, 750),
        }
        out: dict[str, dict[str, float]] = {}
        min_y = int(self.bce_years[0])
        for label, (lo, hi) in periods.items():
            widths_95: list[int] = []
            widths_68: list[int] = []
            for yr in range(lo, hi + 1, 5):
                mu_y = float(self.mu[yr - min_y])
                post = self.calibrate_sample(mu_y, lab_sigma)
                widths_95.append(post.hpd_span_years(95))
                widths_68.append(post.hpd_span_years(68))
            out[label] = {
                "mean_95_hpd_yr": round(float(np.mean(widths_95)), 1),
                "max_95_hpd_yr": float(max(widths_95)),
                "mean_68_hpd_yr": round(float(np.mean(widths_68)), 1),
            }
        return out


# ---------------------------------------------------------------------------
# Deterministic Parsing & Ingestion of Open-Access Datasets
# ---------------------------------------------------------------------------

def _is_old_wood_risk(material: str, species: str = "") -> int:
    combined = f"{material} {species}".lower()
    if any(k in combined for k in ("charcoal", "wood", "pine", "timber", "coffin")):
        return 1
    return 0


def parse_ouyang_2025_table1(pdf_path: Path = OUYANG_PDF_PATH) -> list[dict[str, Any]]:
    """Deterministically parse Table 1 from Ouyang et al. (2025, Radiocarbon 67(1))."""
    if not pdf_path.exists():
        raise FileNotFoundError(f"Ouyang 2025 PDF not found at {pdf_path}")

    reader = PdfReader(str(pdf_path))
    # Table 1 spans pages 7 and 8 (0-indexed 6 and 7)
    raw_text = "\n".join((reader.pages[p].extract_text() or "") for p in (6, 7))

    # Pattern matches: LabNo Context Individual SampleType ... BP±sigma
    # Every BA220... / BA221... row in Table 1 begins with BA\d+(?:-\d+)? and contains M1902 or M1905 and \d{4}±\d{2}
    row_pat = re.compile(
        r"(BA\d{6}(?:-\d)?)\s+(M190[25])\s+(Human|Plant|Dog|Sheep)\s+(.+?)[\s—]+(\d{4})±(\d{2})",
        re.DOTALL,
    )
    records: list[dict[str, Any]] = []
    for m in row_pat.finditer(raw_text):
        lab_id = m.group(1).strip()
        context = m.group(2).strip()
        indiv = m.group(3).strip()
        mid = re.sub(r"\s+", " ", m.group(4)).strip()
        bp_age = float(m.group(5))
        bp_sigma = float(m.group(6))

        # Extract sample type prefix (before numeric yield/C/N or em-dashes)
        stype_m = re.match(r"^([A-Za-z0-9 ()]+?)(?:\s+(?:\d|—)|—|$)", mid)
        sample_type = stype_m.group(1).strip() if stype_m else mid[:30]
        material = f"{indiv} {sample_type}".strip()
        anchor_group = "liulihe_m1902" if context == "M1902" else "liulihe_m1905"
        verbatim = re.sub(r"\s+", " ", m.group(0)).strip()
        records.append(
            {
                "lab_id": lab_id,
                "site_name": "Liulihe",
                "context_code": context,
                "anchor_group": anchor_group,
                "material": material,
                "old_wood_risk": _is_old_wood_risk(material),
                "bp_age": bp_age,
                "bp_sigma": bp_sigma,
                "source_dataset": "Ouyang_2025_Radiocarbon",
                "source_ref": "Ouyang et al. 2025, Radiocarbon 67(1):122-134 (doi:10.1017/RDC.2024.117)",
                "verbatim_row": verbatim,
            }
        )
    if len(records) != 14:
        raise RuntimeError(f"Expected 14 Table 1 rows from Ouyang 2025 PDF, parsed {len(records)}")
    return records


# Verified Jin Marquises Cemetery Lab ID -> Tomb/Marquis mapping from Guo et al. (2001) Table 2 (p. 1113)
# & CASS (2002) Beizhaocun M8/M64/M63/M93 contexts.
JIN_MARQUIS_LAB_MAP: dict[str, tuple[str, str]] = {
    "SA98089": ("jin_marquis_wu", "Marquis Wu (晋武侯)"),
    "SA98090": ("jin_marquis_wu", "Marquis Wu (晋武侯)"),
    "SA98091": ("jin_marquis_li", "Marquis Li (晋厉侯, d. 859 BCE)"),
    "SA98092": ("qucun_m8", "M8 Marquis Xian / Jin Hou Su (晋献侯, d. 812 BCE)"),
    "SA98094-1": ("qucun_m8", "M8 Marquis Xian / Jin Hou Su (晋献侯, d. 812 BCE)"),
    "SA98094-2": ("qucun_m8", "M8 Marquis Xian / Jin Hou Su (晋献侯, d. 812 BCE)"),
    "SA98094A-2": ("qucun_m8", "M8 Marquis Xian / Jin Hou Su (晋献侯, d. 812 BCE)"),
    "SA98155": ("qucun_m8", "M8 Marquis Xian / Jin Hou Su (charcoal)"),
    "ZK-6003": ("qucun_m8", "M8 Marquis Xian / Jin Hou Su (charcoal)"),
    "SA99043": ("jin_marquis_mu", "M64 Marquis Mu (晋穆侯, d. 785 BCE)"),
    "SA98095": ("jin_marquis_mu", "M64 Marquis Mu (晋穆侯, d. 785 BCE)"),
    "SA98157": ("jin_marquis_mu", "M64 Marquis Mu (charcoal)"),
    "ZK-6004": ("jin_marquis_mu", "M64 Marquis Mu (charcoal)"),
    "SA98096-1": ("jin_uncle_shang", "Uncle Shang / Marquis Wen (d. 781/746 BCE)"),
    "SA98096-2": ("jin_uncle_shang", "Uncle Shang / Marquis Wen (d. 781/746 BCE)"),
    "SA98096A": ("jin_uncle_shang", "Uncle Shang / Marquis Wen (d. 781/746 BCE)"),
    "ZK-6005": ("jin_uncle_shang", "M63 Uncle Shang / Marquis Wen (charcoal)"),
    "ZK-6006": ("jin_uncle_shang", "M93 Uncle Shang / Marquis Wen (charcoal)"),
}

# Verified Table 1 sub-phase ordering from Guo et al. (2001, p. 1112)
GUO_2001_SUBPHASE_MAP: dict[str, int] = {
    "SA98014": 1,
    "SA98006": 1,
    "SA98007": 1,
    "SA98008": 2,
    "SA98017": 2,
    "SA98016": 2,
    "SA98009": 3,
    "SA98019": 3,
    "SA98018": 3,
    "SA98021": 4,
    "SA98020": 4,
    "SA98010": 5,
    "SA98022": 5,
    "SA98011": 6,
}


def parse_guo_2001_tianma_qucun(pdf_path: Path = GUO_2001_PDF_PATH) -> list[dict[str, Any]]:
    """Deterministically parse Table 1 (14 bone-collagen AMS dates across 6 WZ sub-phases) from Guo et al. (2001)."""
    if not pdf_path.exists():
        raise FileNotFoundError(f"Guo et al. 2001 PDF not found at {pdf_path}")

    reader = PdfReader(str(pdf_path))
    p4_text = reader.pages[3].extract_text() or ""
    p5_text = reader.pages[4].extract_text() or ""

    # Verify Table 2 key lab IDs are present verbatim on Page 5
    for must_id in ("SA98089", "SA98091", "SA98092", "SA98094", "SA99043", "SA98095", "SA98096"):
        if must_id not in p5_text:
            raise RuntimeError(f"Expected Table 2 Lab ID {must_id} missing from Guo 2001 Page 5")

    # Parse Table 1 rows on Page 4: FieldNr Material LabNr BP ± sigma
    row_pat = re.compile(
        r"(\d{2}Q[A-Z0-9]+\s+[TM]\d+(?:\s+[HM]\d+(?::\d+)?)?)\s+((?:Animal|Human|Dog|Sheep|Deer|Pig)\s+bone)\s+(SA98\d{3})\s+(\d{4})\s*±\s*(\d{2})",
        re.DOTALL,
    )
    records: list[dict[str, Any]] = []
    for m in row_pat.finditer(p4_text):
        field_nr = re.sub(r"\s+", " ", m.group(1)).strip()
        material = re.sub(r"\s+", " ", m.group(2)).strip()
        lab_id = m.group(3).strip()
        bp_age = float(m.group(4))
        bp_sigma = float(m.group(5))
        subphase = GUO_2001_SUBPHASE_MAP.get(lab_id)
        if subphase is None:
            continue
        verbatim = re.sub(r"\s+", " ", m.group(0)).strip()
        records.append(
            {
                "lab_id": lab_id,
                "site_name": "Tianma-Qucun (天马-曲村)",
                "context_code": f"Subphase {subphase} ({field_nr})",
                "anchor_group": f"qucun_subphase_{subphase}",
                "material": f"Bone collagen ({material})",
                "old_wood_risk": 0,
                "bp_age": bp_age,
                "bp_sigma": bp_sigma,
                "source_dataset": "Guo_2001_Radiocarbon",
                "source_ref": "Guo et al. 2001, Radiocarbon 43(2B):1109-1114 (Table 1)",
                "verbatim_row": verbatim,
            }
        )
    if len(records) != 14:
        raise RuntimeError(f"Expected 14 Table 1 rows from Guo et al. 2001 PDF, parsed {len(records)}")
    return records


def parse_zenodo_17107786_wz(xlsx_path: Path = ZENODO_XLSX_PATH) -> list[dict[str, Any]]:
    """Deterministically extract verified Western Zhou & Shang–Zhou anchor rows from Zenodo 17107786."""
    if not xlsx_path.exists():
        raise FileNotFoundError(f"Zenodo 17107786 workbook not found at {xlsx_path}")

    wb = openpyxl.load_workbook(str(xlsx_path), read_only=True, data_only=True)
    target_sheets = ("Northern, NE", "Northwest")
    records: list[dict[str, Any]] = []
    seen_lab_ids: set[str] = set()

    for sname in target_sheets:
        ws = wb[sname]
        for idx, r in enumerate(ws.iter_rows(values_only=True), start=1):
            if idx <= 2 or len(r) < 33:
                continue
            site = str(r[0] or "").strip()
            site_zh = str(r[2] or "").strip()
            material = str(r[16] or "").strip()
            species = str(r[17] or "").strip()
            lab_id = str(r[18] or "").strip()
            ctx = str(r[20] or "").strip()
            bp_raw = r[21]
            sig_raw = r[22]
            orig_ref = str(r[32] or "").strip()

            if not lab_id or not isinstance(bp_raw, (int, float)) or not isinstance(sig_raw, (int, float)):
                continue
            bp_age = float(bp_raw)
            bp_sigma = float(sig_raw)
            if not (1500.0 <= bp_age <= 4000.0 and 1.0 <= bp_sigma <= 200.0):
                continue

            anchor_group: str | None = None
            enriched_ctx = "" if ctx == "-" else ctx
            if lab_id in JIN_MARQUIS_LAB_MAP and site in ("Beizhaocun", "Tianma-Qucun"):
                anchor_group, marq_ctx = JIN_MARQUIS_LAB_MAP[lab_id]
                enriched_ctx = f"{enriched_ctx} | {marq_ctx}".strip(" |")
            elif site == "Beizhaocun":
                anchor_group = "qucun_jin_other"
            elif site == "Tianma-Qucun":
                anchor_group = "qucun_jin_other"
            elif site == "Liulihe":
                anchor_group = "liulihe_site"
            elif site in ("Mawangcun", "Fenggao"):
                anchor_group = "fenghao_wz"
            elif site in ("Zhouyuan", "Fengchu", "Yuntang"):
                anchor_group = "zhouyuan_wz"
            elif site == "Yinxu" and "Xia-Shang-Zhou" in orig_ref:
                anchor_group = "yinxu_late_shang"

            if anchor_group is None:
                continue

            # Deduplicate identical lab_id if repeated across rows
            if lab_id in seen_lab_ids:
                continue
            seen_lab_ids.add(lab_id)

            mat_full = f"{material} ({species})" if species and species != "-" else material
            verbatim = (
                f"{sname}!L{idx} | {site}/{site_zh} | {lab_id} | {mat_full} | ctx={ctx} | "
                f"{int(bp_age)}±{int(bp_sigma)} BP | {orig_ref}"
            )
            records.append(
                {
                    "lab_id": lab_id,
                    "site_name": f"{site} ({site_zh})" if site_zh and site_zh != "-" else site,
                    "context_code": enriched_ctx,
                    "anchor_group": anchor_group,
                    "material": mat_full,
                    "old_wood_risk": _is_old_wood_risk(material, species),
                    "bp_age": bp_age,
                    "bp_sigma": bp_sigma,
                    "source_dataset": "Zenodo_17107786",
                    "source_ref": orig_ref,
                    "verbatim_row": verbatim,
                }
            )
    wb.close()
    return records


def load_xsz_2022_extract(extract_path: Path = XSZ_2022_EXTRACT_PATH) -> dict[str, Any] | None:
    """Load compact cached XSZ (2022) selective extraction JSON, generating it if PDF exists."""
    if not extract_path.exists():
        import xsz2022_parser

        if xsz2022_parser.XSZ_PDF_PATH.exists():
            return xsz2022_parser.run_selective_extract(out_path=extract_path)
        return None
    return json.loads(extract_path.read_text(encoding="utf-8"))


def parse_xsz_2022_samples(extract_path: Path = XSZ_2022_EXTRACT_PATH) -> list[dict[str, Any]]:
    """Convert selectively parsed XSZ (2022) Report datasets into radiocarbon_samples rows."""
    ext = load_xsz_2022_extract(extract_path)
    if ext is None:
        return []

    records: list[dict[str, Any]] = []
    src_ds = "XSZ_2022_Report"
    src_book = "XSZ Chronology Project Expert Group (2022), 《夏商周断代工程报告》, Science Press"

    # 1. Newly unlocked Jin Marquises short-lived bones (表7-37: Xie Fu M114/M113 + SA98096AA)
    for r in ext["jin_marquises_7_37"]["new_short_lived_bones"]:
        records.append(
            {
                "lab_id": r["lab_id"],
                "site_name": r["site_name"],
                "context_code": r["context_code"],
                "anchor_group": r["anchor_group"],
                "material": r["material"],
                "old_wood_risk": 0,
                "bp_age": float(r["bp_age"]),
                "bp_sigma": float(r["bp_sigma"]),
                "source_dataset": src_ds,
                "source_ref": f"{src_book} ({ext['jin_marquises_7_37']['table_ref']})",
                "verbatim_row": r["verbatim_row"],
            }
        )

    # 2. Liulihe M1193 coffin tree-ring wiggle-match series (表7-11b; fixes Zenodo ZK-5833B 2870 -> 2876)
    for r in ext["liulihe_m1193"]["samples"]:
        records.append(
            {
                "lab_id": r["lab_id"],
                "site_name": ext["liulihe_m1193"]["site_name"],
                "context_code": f"M1193 rings {r['rings_outer_to_inner']} (off=+{int(r['offset_yr'])}y)",
                "anchor_group": "liulihe_m1193_treering",
                "material": "Tree-ring wood (wiggle-matched)",
                "old_wood_risk": 0,
                "bp_age": float(r["bp_age"]),
                "bp_sigma": float(r["bp_sigma"]),
                "source_dataset": src_ds,
                "source_ref": f"{src_book} ({ext['liulihe_m1193']['table_ref']})",
                "verbatim_row": r["verbatim_row"],
            }
        )

    # 3. Zhangjiapo M121 coffin tree-ring series (表7-9b)
    for r in ext["zhangjiapo_m121"]["samples"]:
        records.append(
            {
                "lab_id": r["lab_id"],
                "site_name": ext["zhangjiapo_m121"]["site_name"],
                "context_code": f"M121 rings {r['rings_outer_to_inner']} (off=+{int(r['offset_yr'])}y)",
                "anchor_group": "zhangjiapo_m121_treering",
                "material": "Tree-ring wood (wiggle-matched)",
                "old_wood_risk": 0,
                "bp_age": float(r["bp_age"]),
                "bp_sigma": float(r["bp_sigma"]),
                "source_dataset": src_ds,
                "source_ref": f"{src_book} ({ext['zhangjiapo_m121']['table_ref']})",
                "verbatim_row": r["verbatim_row"],
            }
        )

    # 4. Zhangjiapo M4 Mid-WZ coffin tree-ring series (表7-10b; missing from Zenodo)
    for r in ext["zhangjiapo_m4"]["samples"]:
        records.append(
            {
                "lab_id": r["lab_id"],
                "site_name": ext["zhangjiapo_m4"]["site_name"],
                "context_code": f"M4 rings {r['rings_inner_to_outer']} (off=+{int(r['offset_yr'])}y)",
                "anchor_group": "zhangjiapo_m4_treering",
                "material": "Tree-ring wood (wiggle-matched)",
                "old_wood_risk": 0,
                "bp_age": float(r["bp_age"]),
                "bp_sigma": float(r["bp_sigma"]),
                "source_dataset": src_ds,
                "source_ref": f"{src_book} ({ext['zhangjiapo_m4']['table_ref']})",
                "verbatim_row": r["verbatim_row"],
            }
        )

    # 5. Yinxu inscribed oracle bones '0811选' 6-phase AMS series (表7-42, 41 bones)
    for r in ext["yinxu_oracle_0811_sel"]["samples"]:
        records.append(
            {
                "lab_id": r["lab_id"],
                "site_name": r["site_name"],
                "context_code": r["context_code"],
                "anchor_group": r["anchor_group"],
                "material": r["material"],
                "old_wood_risk": 0,
                "bp_age": float(r["bp_age"]),
                "bp_sigma": float(r["bp_sigma"]),
                "source_dataset": src_ds,
                "source_ref": f"{src_book} ({ext['yinxu_oracle_0811_sel']['table_ref']})",
                "verbatim_row": r["verbatim_row"],
            }
        )

    return records


def ingest_radiocarbon_data(db_path: str | Path | None = None) -> dict[str, Any]:
    """Ingest all verified open-access + Guo 2001 + XSZ 2022 14C samples into SQLite with IntCal20 HPDs."""
    curve = IntCal20Curve()
    ouyang_rows = parse_ouyang_2025_table1()
    zenodo_rows = parse_zenodo_17107786_wz()
    guo_rows = parse_guo_2001_tianma_qucun() if GUO_2001_PDF_PATH.exists() else []
    xsz_rows = parse_xsz_2022_samples()
    # Insert XSZ 2022 primary rows last so primary tree-ring values (e.g. ZK-5833B 2876±37) override Zenodo typos
    all_rows = ouyang_rows + zenodo_rows + guo_rows + xsz_rows

    conn = db.init_db(db_path)
    try:
        conn.execute("DELETE FROM radiocarbon_samples")
        for rec in all_rows:
            post = curve.calibrate_sample(rec["bp_age"], rec["bp_sigma"])
            conn.execute(
                """
                INSERT OR REPLACE INTO radiocarbon_samples (
                    lab_id, site_name, context_code, anchor_group, material,
                    old_wood_risk, bp_age, bp_sigma, cal_68_bce, cal_95_bce,
                    source_dataset, source_ref, verbatim_row
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["lab_id"],
                    rec["site_name"],
                    rec["context_code"],
                    rec["anchor_group"],
                    rec["material"],
                    rec["old_wood_risk"],
                    rec["bp_age"],
                    rec["bp_sigma"],
                    post.hpd_str(68),
                    post.hpd_str(95),
                    rec["source_dataset"],
                    rec["source_ref"],
                    rec["verbatim_row"],
                ),
            )
        conn.commit()
        total_db = conn.execute("SELECT COUNT(*) FROM radiocarbon_samples").fetchone()[0]
        short_lived_count = conn.execute("SELECT COUNT(*) FROM radiocarbon_samples WHERE old_wood_risk = 0").fetchone()[0]
        by_group = dict(
            conn.execute(
                "SELECT anchor_group, COUNT(*) FROM radiocarbon_samples GROUP BY anchor_group ORDER BY anchor_group"
            ).fetchall()
        )
    finally:
        conn.close()

    return {
        "total_samples": total_db,
        "ouyang_2025_samples": len(ouyang_rows),
        "zenodo_17107786_samples": len(zenodo_rows),
        "guo_2001_samples": len(guo_rows),
        "xsz_2022_samples": len(xsz_rows),
        "short_lived_samples": short_lived_count,
        "old_wood_samples": total_db - short_lived_count,
        "by_group": by_group,
    }


# ---------------------------------------------------------------------------
# Chronology-to-14C Anchor Posteriors & Joint Log-Likelihood Scoring
# ---------------------------------------------------------------------------

def build_anchor_posteriors(
    db_path: str | Path | None = None,
    curve: IntCal20Curve | None = None,
) -> dict[str, Any]:
    """Construct verified 1-year BCE posterior curves for all 5 zero-old-wood Western Zhou 14C anchors."""
    if curve is None:
        curve = IntCal20Curve()

    conn = db.init_db(db_path)
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM radiocarbon_samples ORDER BY anchor_group, lab_id").fetchall()]
    finally:
        conn.close()

    need_reingest = (
        not rows
        or (GUO_2001_PDF_PATH.exists() and not any(r["source_dataset"] == "Guo_2001_Radiocarbon" for r in rows))
        or (XSZ_2022_EXTRACT_PATH.exists() and not any(r["source_dataset"] == "XSZ_2022_Report" for r in rows))
    )
    if need_reingest:
        ingest_radiocarbon_data(db_path)
        conn = db.init_db(db_path)
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM radiocarbon_samples ORDER BY anchor_group, lab_id").fetchall()]
        finally:
            conn.close()

    by_lab = {r["lab_id"]: r for r in rows}
    by_group: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_group.setdefault(r["anchor_group"], []).append(r)

    xsz_ext = load_xsz_2022_extract()

    # 1. Liulihe M1902 Osteological Wiggle-Match (Ouyang et al. 2025)
    m1902_human_seq = [
        (by_lab["BA220736-1"]["bp_age"], by_lab["BA220736-1"]["bp_sigma"], 40.8),
        (by_lab["BA220736-2"]["bp_age"], by_lab["BA220736-2"]["bp_sigma"], 37.5),
        (by_lab["BA220736-3"]["bp_age"], by_lab["BA220736-3"]["bp_sigma"], 34.2),
        (by_lab["BA220734"]["bp_age"], by_lab["BA220734"]["bp_sigma"], 19.2),
    ]
    m1902_human_post = curve.wiggle_match_sequence(m1902_human_seq)

    m1902_combined_seq = m1902_human_seq + [
        (by_lab["BA221832"]["bp_age"], by_lab["BA221832"]["bp_sigma"], 0.0),
        (by_lab["BA221834"]["bp_age"], by_lab["BA221834"]["bp_sigma"], 0.0),
    ]
    m1902_death_post = curve.wiggle_match_sequence(m1902_combined_seq)
    wu_from_m1902_post = curve.convolve_lag(m1902_death_post, lag_min=0, lag_max=30, direction=+1)

    m1905_seq = [
        (by_lab["BA220744-1"]["bp_age"], by_lab["BA220744-1"]["bp_sigma"], 40.8),
        (by_lab["BA220744-2"]["bp_age"], by_lab["BA220744-2"]["bp_sigma"], 37.5),
        (by_lab["BA220744-3"]["bp_age"], by_lab["BA220744-3"]["bp_sigma"], 34.2),
        (by_lab["BA220742"]["bp_age"], by_lab["BA220742"]["bp_sigma"], 19.2),
        (by_lab["BA220743"]["bp_age"], by_lab["BA220743"]["bp_sigma"], 9.2),
    ]
    m1905_death_post = curve.wiggle_match_sequence(m1905_seq)

    # 2. Liulihe M1193 Coffin Tree-Ring Wiggle-Match (XSZ 2022 表7-11a/b, 6 decadal blocks)
    m1193_seq = [
        (float(s["bp_age"]), float(s["bp_sigma"]), float(s["offset_yr"]))
        for s in xsz_ext["liulihe_m1193"]["samples"]
    ]
    m1193_outer_post = curve.wiggle_match_sequence(m1193_seq)
    wu_from_m1193_post = curve.convolve_lag(m1193_outer_post, lag_min=0, lag_max=30, direction=+1)

    # 2b. Zhangjiapo M121 & M4 Coffin Tree-Ring Wiggle-Matches (XSZ 2022 表7-9b, 表7-10b)
    m121_seq = [
        (float(s["bp_age"]), float(s["bp_sigma"]), float(s["offset_yr"]))
        for s in xsz_ext["zhangjiapo_m121"]["samples"]
    ]
    m121_outer_post = curve.wiggle_match_sequence(m121_seq)
    m4_seq = [
        (float(s["bp_age"]), float(s["bp_sigma"]), float(s["offset_yr"]))
        for s in xsz_ext["zhangjiapo_m4"]["samples"]
    ]
    m4_outer_post = curve.wiggle_match_sequence(m4_seq)

    # 2c. Fengxi 97SCM (H18) 6-Phase Sequence (XSZ 2022 表7-34) — All-15 vs Short-Lived Charcoal Bias Check
    fx_by_phase: dict[int, list[tuple[float, float]]] = {}
    for s in xsz_ext["fengxi_h18"]["samples"]:
        fx_by_phase.setdefault(int(s["phase"]), []).append((float(s["bp_age"]), float(s["bp_sigma"])))
    fx_phases_ordered = [fx_by_phase[p] for p in (1, 2, 3, 4, 6)]
    fx_bounds_all = curve.ordered_phases_boundaries(
        fx_phases_ordered,
        search_range_bce=(720, 1200),
        min_phase_dur=10,
        max_phase_dur=150,
        outlier_mix=0.05,
    )
    fengxi_h18_all_conquest = fx_bounds_all[1]  # Phase 1 (Pre-Zhou) -> Phase 2 (Early WZ)
    fx_pre_sl = [(float(s["bp_age"]), float(s["bp_sigma"])) for s in xsz_ext["fengxi_h18"]["samples"] if s["phase"] == 1 and s["old_wood_risk"] == 0]
    fx_wz_sl = [(float(s["bp_age"]), float(s["bp_sigma"])) for s in xsz_ext["fengxi_h18"]["samples"] if s["phase"] >= 2 and s["old_wood_risk"] == 0]
    fengxi_h18_sl_conquest = curve.bayesian_phase_boundary(
        older_samples=fx_pre_sl,
        younger_samples=fx_wz_sl,
        t_max_bce=1200,
        t_min_bce=750,
        outlier_mix=0.05,
        search_range_bce=(950, 1150),
    )

    # 3. Yinxu Inscribed Oracle Bones '0811选' 6-Phase Sequence (XSZ 2022 表7-42, 41 short-lived bones)
    ob_phases = [
        [(r["bp_age"], r["bp_sigma"]) for r in by_group.get(f"yinxu_oracle_0811_p{p}", [])]
        for p in range(6)
    ]
    ob_bounds = curve.ordered_phases_boundaries(
        ob_phases,
        search_range_bce=(980, 1400),
        min_phase_dur=15,
        max_phase_dur=120,
        outlier_mix=0.05,
    )
    yinxu_oracle_shang_end = ob_bounds[-1]

    # Legacy cross-check: Yinxu XSZ vs WZ short-lived bone boundary
    yinxu_short = [
        (r["bp_age"], r["bp_sigma"])
        for r in by_group.get("yinxu_late_shang", [])
        if r["old_wood_risk"] == 0
    ]
    pre_zhou_exclude = {"97SCMT2H7", "97SCMT1H18(2):1", "97SCMT1H18(3)"}
    wz_short: list[tuple[float, float]] = []
    seen_wz_labs: set[str] = set()
    for g in (
        "liulihe_site",
        "qucun_jin_other",
        "jin_marquis_xiefu",
        "jin_marquis_wu",
        "jin_marquis_li",
        "qucun_m8",
        "jin_marquis_mu",
        "jin_uncle_shang",
        "fenghao_wz",
    ):
        for r in by_group.get(g, []):
            if (
                r["old_wood_risk"] == 0
                and r["context_code"] not in pre_zhou_exclude
                and 2500.0 <= r["bp_age"] <= 2900.0
                and r["lab_id"] not in seen_wz_labs
            ):
                seen_wz_labs.add(r["lab_id"])
                wz_short.append((r["bp_age"], r["bp_sigma"]))
    for lid in ("BA221832", "BA221834", "BA220742", "BA220743"):
        if lid in by_lab and lid not in seen_wz_labs:
            seen_wz_labs.add(lid)
            wz_short.append((by_lab[lid]["bp_age"], by_lab[lid]["bp_sigma"]))

    shang_zhou_boundary_post = curve.bayesian_phase_boundary(
        older_samples=yinxu_short,
        younger_samples=wz_short,
        t_max_bce=1320,
        t_min_bce=770,
        outlier_mix=0.05,
        search_range_bce=(980, 1120),
    )

    # 4. Jin Marquises Cemetery 9-Generation Bone-Collagen Sequence (XSZ 2022 表7-37 upgraded to IntCal20)
    # 6 measured generations spanning 9 Marquises: Xie Fu (M114/113) -> Wu (M9/13) -> [Cheng] -> Li (M108) ->
    # [Jing, Li2] -> Xian/Jin Hou Su (M8/39/11) -> Mu (M64/87) -> Uncle Shang/Marquis Wen (M93)
    jin_order = [
        ("jin_marquis_xiefu", "Xie Fu (M114/M113 晋侯燮父)", None),
        ("jin_marquis_wu", "Marquis Wu (M9/M13 晋武侯)", None),
        ("jin_marquis_li", "Marquis Li (M108 晋厉侯)", 859),
        ("qucun_m8", "Marquis Xian / Jin Hou Su (M8 晋献侯)", 812),
        ("jin_marquis_mu", "Marquis Mu (M64 晋穆侯)", 785),
        ("jin_uncle_shang", "Uncle Shang / Marquis Wen (M93 晋殇叔/文侯)", 781),
    ]

    def _build_jin_sequence(human_offset_yr: float) -> dict[str, CalibratedPosterior]:
        ev_liks: list[np.ndarray] = []
        for grp, _, _ in jin_order:
            bone_rows = [r for r in by_group.get(grp, []) if r["old_wood_risk"] == 0]
            log_l = np.zeros(len(curve.bce_years), dtype=np.float64)
            for r in bone_rows:
                is_human = "human" in r["material"].lower()
                off = human_offset_yr if is_human else 0.0
                lik = curve.shifted_likelihood_grid(r["bp_age"], r["bp_sigma"], offset_yr=off)
                log_l += np.log(np.maximum(lik, 1e-300))
            log_l -= float(np.max(log_l))
            ev_liks.append(np.exp(log_l))
        posts = curve.ordered_events_sequence(
            ev_liks,
            min_gaps=[5, 15, 25, 5, 1],
            max_gaps=[70, 110, 130, 60, 60],
            search_range_bce=(680, 1100),
        )
        return {jin_order[i][0]: posts[i] for i in range(len(jin_order))}

    jin_seq_direct = _build_jin_sequence(human_offset_yr=0.0)
    jin_seq_inbuilt10 = _build_jin_sequence(human_offset_yr=10.0)

    # M8 (Marquis Xian / Jin Hou Su) Bone-Collagen Burial Posterior -> Bell Year-33 Anchor
    m8_bone_burial_post = jin_seq_direct["qucun_m8"]
    m8_bell_year_post = curve.convolve_lag(m8_bone_burial_post, lag_min=0, lag_max=35, direction=+1)
    m8_bell_year_tight20 = curve.convolve_lag(m8_bone_burial_post, lag_min=0, lag_max=20, direction=+1)

    # Legacy charcoal M8 check for comparison
    m8_wood_post = curve.calibrate_sample(by_lab["ZK-6003"]["bp_age"], by_lab["ZK-6003"]["bp_sigma"])

    # 5. Tianma-Qucun 6-Subphase Bone-Collagen Stratigraphic Sequence (Guo 2001 Table 1 / XSZ Table 7-36)
    phase_samples = [
        [(r["bp_age"], r["bp_sigma"]) for r in by_group.get(f"qucun_subphase_{sp}", [])]
        for sp in range(1, 7)
    ]
    qucun_bounds = curve.ordered_phases_boundaries(
        phase_samples,
        search_range_bce=(700, 1150),
        min_phase_dur=10,
        max_phase_dur=120,
        outlier_mix=0.05,
    )
    qucun_upper_bound = qucun_bounds[0]
    qucun_early_mid_bound = qucun_bounds[2]
    qucun_mid_late_bound = qucun_bounds[4]
    qucun_lower_bound = qucun_bounds[6]

    hallstatt = curve.hallstatt_slope_diagnostic(lab_sigma=20.0)

    return {
        "curve": curve,
        "xsz_2022_extract": xsz_ext,
        "counts": {
            "total_samples": len(rows),
            "by_group": {g: len(v) for g, v in sorted(by_group.items())},
            "short_lived": sum(1 for r in rows if r["old_wood_risk"] == 0),
            "old_wood": sum(1 for r in rows if r["old_wood_risk"] == 1),
            "yinxu_short_n": len(yinxu_short),
            "early_wz_short_n": len(wz_short),
            "yinxu_oracle_0811_n": sum(len(s) for s in ob_phases),
            "jin_marquises_bone_n": sum(
                sum(1 for r in by_group.get(g, []) if r["old_wood_risk"] == 0)
                for g, _, _ in jin_order
            ),
            "qucun_table1_n": sum(len(s) for s in phase_samples),
        },
        "validation": {
            "m1902_human_only": m1902_human_post,
            "m1902_combined": m1902_death_post,
            "m1905_human": m1905_death_post,
            "m1193_outer_ring": m1193_outer_post,
            "zhangjiapo_m121_outer": m121_outer_post,
            "zhangjiapo_m4_outer": m4_outer_post,
            "fengxi_h18_all14_conquest": fengxi_h18_all_conquest,
            "fengxi_h18_shortlived_conquest": fengxi_h18_sl_conquest,
            "shang_zhou_boundary_wu_acc": shang_zhou_boundary_post,
            "m8_raw_wood": m8_wood_post,
            "m8_bone_burial_seq": m8_bone_burial_post,
            "m8_bell_tight20": m8_bell_year_tight20,
            "qucun_upper_bound": qucun_upper_bound,
            "qucun_early_mid_bound": qucun_early_mid_bound,
            "qucun_mid_late_bound": qucun_mid_late_bound,
            "qucun_lower_bound": qucun_lower_bound,
        },
        "jin_sequence": {
            "order": jin_order,
            "direct_bone": jin_seq_direct,
            "inbuilt10_bone": jin_seq_inbuilt10,
        },
        "anchors": {
            "liulihe_m1902_wu_acc": wu_from_m1902_post,
            "liulihe_m1193_wu_acc": wu_from_m1193_post,
            "yinxu_oracle_shang_end": yinxu_oracle_shang_end,
            "qucun_m8_bell_year": m8_bell_year_post,
            "qucun_lower_boundary_you_end": qucun_lower_bound,
        },
        "hallstatt_diagnostic": hallstatt,
    }


def score_chronology_c14(
    reigns_map: dict[int, tuple[int, int] | None],
    c14_bundle: dict[str, Any],
    bell_year_bce: int | None = None,
) -> dict[str, Any]:
    """Compute exact 5-anchor zero-old-wood joint 14C log-likelihood for a Western Zhou king table.

    Anchors (all zero-old-wood):
      1. `liulihe_m1902_wu_acc` (Ouyang 2025 M1902 osteological wiggle-match -> Wu_acc)
      2. `liulihe_m1193_wu_acc` (XSZ 2022 表7-11b M1193 coffin tree-ring outer ring -> Wu_acc)
      3. `yinxu_oracle_shang_end` (XSZ 2022 表7-42 '0811选' 41 Shang royal oracle bones end -> Wu_acc)
      4. `qucun_m8_bell_year` (XSZ 2022 表7-37 9-Gen Jin Marquises bone-only M8 -> Bell Y33, lag 0-35y)
      5. `qucun_lower_boundary_you_end` (Guo 2001 / XSZ 表7-36 6-subphase Tianma-Qucun Lower Boundary -> You_end)
    """
    anchors = c14_bundle["anchors"]
    wu_acc = reigns_map[0][0]
    you_end = reigns_map[12][1]

    ll_m1902 = anchors["liulihe_m1902_wu_acc"].log_prob_at(wu_acc)
    ll_m1193 = anchors["liulihe_m1193_wu_acc"].log_prob_at(wu_acc)
    ll_oracle = anchors["yinxu_oracle_shang_end"].log_prob_at(wu_acc)
    ll_you_end = anchors["qucun_lower_boundary_you_end"].log_prob_at(you_end)

    bell_king_label = "explicit"
    if bell_year_bce is None:
        cands: list[tuple[float, int, str]] = []
        for k_idx, k_name in ((9, "Li Y33"), (11, "Xuan Y33")):
            ae = reigns_map.get(k_idx)
            if ae is not None:
                a, e = ae
                y33 = a - 32
                if y33 >= e:
                    cands.append((anchors["qucun_m8_bell_year"].log_prob_at(y33), y33, k_name))
        if cands:
            cands.sort(key=lambda x: x[0], reverse=True)
            ll_m8, bell_year_bce, bell_king_label = cands[0]
        else:
            ll_m8 = math.log(1e-12)
            bell_year_bce = -1
            bell_king_label = "no_valid_Y33"
    else:
        ll_m8 = anchors["qucun_m8_bell_year"].log_prob_at(bell_year_bce)

    total_ll = ll_m1902 + ll_m1193 + ll_oracle + ll_m8 + ll_you_end
    return {
        "total_log_lik": round(total_ll, 4),
        "wu_acc_bce": wu_acc,
        "you_end_bce": you_end,
        "bell_year_bce": bell_year_bce,
        "bell_king_label": bell_king_label,
        "components": {
            "liulihe_m1902_wu_acc": {
                "log_lik": round(ll_m1902, 4),
                "in_95_hpd": anchors["liulihe_m1902_wu_acc"].in_hpd_95(wu_acc),
            },
            "liulihe_m1193_wu_acc": {
                "log_lik": round(ll_m1193, 4),
                "in_95_hpd": anchors["liulihe_m1193_wu_acc"].in_hpd_95(wu_acc),
            },
            "yinxu_oracle_shang_end": {
                "log_lik": round(ll_oracle, 4),
                "in_95_hpd": anchors["yinxu_oracle_shang_end"].in_hpd_95(wu_acc),
            },
            "qucun_m8_bell_year": {
                "log_lik": round(ll_m8, 4),
                "in_95_hpd": anchors["qucun_m8_bell_year"].in_hpd_95(bell_year_bce) if bell_year_bce > 0 else False,
            },
            "qucun_lower_boundary_you_end": {
                "log_lik": round(ll_you_end, 4),
                "in_95_hpd": anchors["qucun_lower_boundary_you_end"].in_hpd_95(you_end),
            },
        },
    }


if __name__ == "__main__":
    stats = ingest_radiocarbon_data()
    print("=== zhou-chronos v0.3-exp radiocarbon.py ingestion complete ===")
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    bundle = build_anchor_posteriors()
    print("\n=== Jin Marquises 9-Generation Bone-Collagen Sequence (IntCal20 Upgrade of XSZ 2022 表7-37) ===")
    for grp, label, shiji_yr in bundle["jin_sequence"]["order"]:
        p0 = bundle["jin_sequence"]["direct_bone"][grp]
        p10 = bundle["jin_sequence"]["inbuilt10_bone"][grp]
        sj = f"{shiji_yr} BCE" if shiji_yr else "Unknown"
        print(
            f"  {label:42s} | Shiji={sj:8s} | Direct: MAP={p0.map_bce} 68%={p0.hpd_str(68)} | "
            f"+10y: MAP={p10.map_bce} 68%={p10.hpd_str(68)}"
        )
    print("\n=== XSZ 2022 Tree-Ring, Fengxi H18 & Yinxu Oracle Bone Benchmarks (IntCal20) ===")
    for k in (
        "m1193_outer_ring",
        "zhangjiapo_m121_outer",
        "zhangjiapo_m4_outer",
        "fengxi_h18_all14_conquest",
        "fengxi_h18_shortlived_conquest",
        "qucun_upper_bound",
        "qucun_lower_bound",
    ):
        p = bundle["validation"][k]
        print(f"  {k:30s}: MAP={p.map_bce} BCE | Med={p.median_bce} BCE | 68%={p.hpd_str(68)} | 95%={p.hpd_str(95)}")
    print("\n=== 5 Zero-Old-Wood Chronology Anchor Posteriors ===")
    for k, post in bundle["anchors"].items():
        print(f"  {k:30s}: MAP={post.map_bce} BCE | Med={post.median_bce} BCE | 68%={post.hpd_str(68)} | 95%={post.hpd_str(95)}")
    m8_t20 = bundle["validation"]["m8_bell_tight20"]
    print(
        f"  {'m8_bell_tight20 (0-20y lag)':30s}: MAP={m8_t20.map_bce} BCE | 68%={m8_t20.hpd_str(68)} | "
        f"logL(845)={m8_t20.log_prob_at(845):.2f} vs logL(804)={m8_t20.log_prob_at(804):.2f} vs logL(795)={m8_t20.log_prob_at(795):.2f}"
    )

