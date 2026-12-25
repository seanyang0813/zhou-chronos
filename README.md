# `zhou-chronos` — Astronomical, Radiocarbon & Z3 Falsification of Western Zhou Chronology

> **Live Interactive Brief (Mobile & Desktop):** **[https://seanyang0813.github.io/zhou-chronos/](https://seanyang0813.github.io/zhou-chronos/)**  
> **Full 51-Edge Prosopography & 14C Timeline Explorer:** **[https://seanyang0813.github.io/zhou-chronos/explorer.html](https://seanyang0813.github.io/zhou-chronos/explorer.html)**  
> **Complete Technical Report (Sections 1–15):** [`falsification_report.md`](./falsification_report.md)

`zhou-chronos` is a self-contained Python + SQLite + NASA JPL DE422 + IntCal20 Bayesian $^{14}\text{C}$ + Z3 MaxSAT/MUS pipeline that exhaustively audits competing scholarly models of **Western Zhou bronze chronology (1050–771 BCE)**, ***yuexiang* (lunar phase) definitions**, and ***Shiji* (`史記`) historical anchors** under strict anti-overfitting Monte Carlo null controls.

---

## Headline Results (`N = 62` Stateful Calendar Automaton + 5-Anchor IntCal20 $^{14}\text{C}$)

Evaluated over **48 non-`初吉` 4-part bronzes** + **14 *yuexiang*-free `(year, month, ganzhi)` bronzes** under a **stateful per-year lunisolar calendar automaton** (`suishou[y] ∈ {Hai, Zi, Chou}`, `L[y] ∈ {12, 13}`, 13th-month locks on `牧簋`/`吳虎鼎`), paired with **20-trial randomized-ganzhi nulls** and **186 zero-old-wood IntCal20 $^{14}\text{C}$ dates**:

| Chronology Model | Automaton (`/62`) | 20× Random Null | $z$-score ($p$) | DE422 BF | 5-Anchor $^{14}\text{C}$ | **Physical (nats)** | 2x/3x Leaps | Historiographical Trade-Off |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Zhang (2023)** *(Early China 46)* | **54 / 62** (87.1%) | 45.1 ± 2.0 | **+4.57** (`0.0476`) | `+14.32` | `-22.00` | **`-7.68`** | 2 / 0 | Shifts Xuan/You +9y (`790–780 BCE`); rewrites 6 *Shiji* state chronicles |
| **Mode C4d** *(Unanchored solver)* | **51 / 62** (82.3%) | 44.3 ± 2.4 | **+2.83** (`0.0476`) | `+5.04` | `-21.35` | **`-16.30`** | 0 / 0 | Independently converges to `Xuan 834–836 / You 779–780` |
| **Mode C4b** *(Keep `781–771`)* | **51 / 62** (82.3%) | 44.0 ± 1.9 | **+3.65** (`0.0476`) | `-0.97` | `-22.78` | **`-23.76`** | 0 / 0 | Preserves `781–771` & `776` anchor; drops Gonghe & `899` |
| **Shaughnessy (1991)** *(Single-Yuan)* | 45 / 62 (72.6%) | 42.5 ± 2.3 | +1.11 (`0.2857`) | `-15.14` | `-22.72` | `-37.86` | 1 / 0 | Best traditional *Shiji* fidelity; 0 bronze emendations |
| **XSZ (2000/2022)** *(Official)* | 45 / 62 (72.6%) | 45.4 ± 2.4 | **-0.17** (`0.7143`) | `-19.61` | `-23.44` | `-43.05` | 0 / 0 | Below random null; 7 self-reported bronze emendations |
| **Yin (2022)** *(Bamboo Annals)* | 38 / 62 (61.3%) | 40.4 ± 3.1 | **-0.75** (`0.9048`) | `-39.55` | `-23.51` | `-63.06` | 1 / 0 | Below random null despite 5-way *Jianzheng* switching |

---

## Targeted *Shiji* (`史記`) Forensic Audit (Hypotheses H1–H4 · Section 15)

1. **H2 — NASA JPL DE422 Solar Eclipse Visibility (`2,857` New Moons, `950–720 BCE`):**
   - **Sept 6, 776 BCE (`JDN 1438238`, Zhou Month 10):** `mag = 0.000`, sun altitude **`-32.2°` at `02:38 AM`** local time — **100% invisible** from both Haojing/Xi'an and Luoyang across all $\Delta T$ values $c \in [28, 34]$.
   - **June 4, 781 BCE (`JDN 1436318`, Zhou Month 7):** `mag = 0.420` at Haojing (`+24.7°`, `06:55 AM`) and `0.451` at Luoyang — clearly visible across all $c \in [28, 34]$ (requires emending `十月 → 七月`).
   - **April 21, 899 BCE (`天再旦` Double Dawn at Zheng/Huazhou):** Feasible **only** for $c \le 29.0$. Under modern geophysical $\Delta T$ ($c = 31.7\text{–}32.0$), peak eclipse occurs at **`04:52–04:55 AM`** with the sun **`-8.2°` to `-8.8°` below the horizon** — no Double Dawn.
2. **H1 + H3 — Controlled `2 × 2 × 2` *Shiji* Anchor Ablation:**
   - **Dropping separate Gonghe (`841–828 BCE`)** is the #1 physical bottleneck by **>3×**: average gain **`+5.50` bronzes, `+2.22` $z$-score, `+19.13` nats** — vs. **`+5.74` nats** for unlocking `771 BCE` and **`+1.08` nats** for unlocking `899 BCE`.
   - Even locking **both** `You = 781–771 BCE` and `Yi_I = 899 BCE`, dropping separate Gonghe (`Y1_G0_D1`: `Xuan = 824`, `You_end = 771`) jumps the fit from random noise (`47/62, z = +1.12`) to **`52/62 (z = +2.72, p = 0.0476, -19.82 nats, 0 double-leaps)`**.
   - Unlocking all three anchors (`Y0_G0_D0`) independently recovers Zhang's exact late-Zhou dates (`Xuan = 836`, `You_end = 780`, `54/62`, `z = +4.34`, `-6.16` nats).
3. **H4 — Z3 Minimal Unsatisfiable Core (MUS) Audit of *Shiji* `十二諸侯年表` (`37` Classical Claims, 6 Feudal States):**
   - With eclipse-locked *Chunqiu* (`722 BCE`) held hard (`0` breaks in all regimes):
     - **Traditional *Shiji* (`771 / 841`)** breaks **2 of its own internal claims** (`Wei` Zhouxu age + `Jin`/`Zhou` Qianmu Battle 13-yr clash) plus **all 4** Pre-Qin *Xinian*/*Bamboo Annals* records (**`6` total retractions**).
     - **Zhang 2023 (`780 / 850`)** cuts Pre-Qin breaks (`4 → 2`), at the cost of tripling *Shiji* `Benji/Shijia` retractions (`2 → 6`, **`8` total retractions**).
4. **Additional Tests (`初吉` Rule & Post-2016 Hold-Out):**
   - Under our UTC+7.5 conjunction oracle, Zhang's `初吉` non-occurrence rule (`N = 39`) ties `chuji_included` (`35/39, +2.9` vs. `35/39, +3.5`).
   - Exhaustive scan of *Mingtu Sanbian* (2020, 1,220 pp.) yielded 2 genuinely new post-2016 4-part bronzes (`0516 免簋`, `0544 乘盨`), where Fudan's `庚戌` correction vs. original `庚寅` on `免簋` flips chronology rankings (`Xuan 818` vs. `Li 852` under Zhang 2023).

---

## Transparent Limitations & Modeling Assumptions

- **Month-start & day-start convention:** `ephemeris.py` anchors months to astronomical conjunction (*shuo*, UTC+7.5 civil day) rather than Zhang's first invisibility of the waning crescent with sunrise day-start (which can shift boundary bronzes such as `吳虎鼎` by ±1 day).
- **Period windows:** Automated constraints use `BIRD`'s broad Early / Middle / Late Western Zhou buckets + shared-official career spans (≤35 yrs) rather than hand-curated single-king typological attributions.
- **Shaughnessy comparison:** The stateful automaton currently scores Shaughnessy's Single-Yuan table; adding a Dual-Yuan (`δ ∈ {0, 2}`) automaton with matching Dual-Yuan random nulls is left for future work.

---

## Reproducibility

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/pytest -v   # 44 unit & regression tests (uses cached DE422 lunations & SQLite DB)
```

To re-run the full raw DE422 eclipse sweep (`shiji_audit.py`) or re-ingest `wjhuah/BIRD` from scratch:
- Download NASA JPL `de422.bsp` into `data/de422.bsp` (excluded from git due to 623 MB size).
- Clone `https://github.com/wjhuah/BIRD` into `vendor/BIRD/` if running `ingest.py`.
- Copyrighted journal PDFs (`data/*.pdf`) are excluded from this public repository; all extracted numeric data, lab IDs, and verbatim bronze spans are preserved in `zhou_chronos.db` and `data/*.json`.
