# Mandatory Primary Data Sources — `zhou-chronos`

This manifest documents every verified primary dataset currently ingested in `zhou-chronos` (`exp/v0.3-c14-bayesian`) and the exact external primary sources required to push Western Zhou chronological inference to **9.5/10** (complete post-2016 4-part bronze corpus + full Jin Marquises multi-ring $^{14}\text{C}$ series).

---

## Part A — Already Ingested Open-Access Primary Sources (v0.1 – v0.3-exp)

| Dataset | Citation / Provenance | Verified Link / DOI | Local Path |
| :--- | :--- | :--- | :--- |
| **BIRD Bronze Inscription Database** | `wjhuah/BIRD` (`524` Western Zhou inscriptions, `56` complete 4-part vessels, `1,078` allograph edges) | https://github.com/wjhuah/BIRD | `vendor/BIRD/` |
| ***Early China* (2023) Appendix A** | Pengcheng Zhang (2023), *"The Chronology of Western Zhou"*, *Early China* 46, pp. 131–242 (CC-BY 4.0; `31` non-overlapping verified 4-part vessels) | https://doi.org/10.1017/eac.2022.5 | `data/zhang_2023_early_china.pdf` |
| **JPL DE422 Ephemeris** | NASA JPL Solar System Dynamics (`1065–765 BCE`, `3,721` lunations, `301` winter solstices) | https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de422.bsp | `data/de422.bsp` *(git-ignored)* |
| **IntCal20 Calibration Curve** | Reimer et al. (2020), *Radiocarbon* 62(4):725–757 (`0–55,000 cal BP`) | https://doi.org/10.1017/RDC.2020.41 <br> https://raw.githubusercontent.com/Maarten14C/IntCal/master/inst/extdata/intcal20.14c | `data/intcal20.14c` |
| **Chinese Archaeological $^{14}\text{C}$ Databank v2023.4** | *Nature Scientific Data* (Oct 2025, `7,083` pre-Han dates; `151` Western Zhou & Yinxu anchor rows ingested, incl. Beizhaocun M8 `ZK-6003`) | https://zenodo.org/records/17107786 <br> https://pmc.ncbi.nlm.nih.gov/articles/PMC12540757/ | `data/china_14c_databank_v2023_4.xlsx` |
| **Liulihe M1902 & M1905 Osteological AMS $^{14}\text{C}$** | Ouyang et al. (Jan 2025), *"A modeling radiocarbon dating for the founding of Yan Vassal State in Western Zhou Dynasty"*, *Radiocarbon* 67(1):122–134 (`14` Table 1 determinations) | https://doi.org/10.1017/RDC.2024.117 | `data/ouyang_2025_liulihe.pdf` |
| **Tianma-Qucun & Jin Marquises Bone AMS $^{14}\text{C}$** | Guo Zhiyu et al. (2001), *"AMS Radiocarbon Dating of Tianma-Qucun Site in Shanxi, China"*, *Radiocarbon* 43(2B):1109–1114 (`14` Table 1 sub-phase bones + Table 2 Jin Marquises tomb mapping) | https://www.cambridge.org/core/journals/radiocarbon/article/ams-radiocarbon-dating-of-tianmaqucun-site-in-shanxi-china/5F204ACE21D49C59B69B3C3CFCB9F031 | `data/guo_2001_tianma_qucun.pdf` |
| **《夏商周断代工程报告》 (2022) — Selective Extract** | Xia–Shang–Zhou Chronology Project Expert Group (2022), *Science Press* (`ISBN 9787030722874`). **12 of 566 pages selectively parsed:** `表2-9` (self-reported *ganzhi* emendations), `表7-9b`/`7-10b` (Zhangjiapo M121 & M4 tree-rings), `表7-11a/b` (Liulihe M1193 tree-rings; corrects Zenodo `v2023.4` typo on `ZK-5833B` `2870` → `2876±37 BP`), `表7-34` (Fengxi H18 15/15 cross-checked), `表7-37` (9-gen Jin Marquises unlocking Xie Fu M114/M113 + `SA98096AA`), and `表7-42` (`41` Yinxu `0811选` royal oracle bones) | Google Drive primary PDF (locally git-ignored) | `data/xsz_2022_selected_extract.json` <br> `data/xsz_2022_report.pdf` *(git-ignored)* |
| **Post-2016 Zero-Leakage Hold-Out Bronzes (`N = 3`)** | `3` verified 2019–2020 4-part bronzes (`十九祀卲簋丙/免簋`, `廿又五年陈盨`, `四年乘盨`; zero overlap with `BIRD` or `EarlyChina2023_AppA`) | https://www.fdgwz.org.cn/Web/Show/10956 <br> http://www.bsm.org.cn/?guwenzi/8901.html <br> 田率《乘盨小考》《文物》2020(4):59-61 | `data/post2016_holdout_bronzes.json` <br> `data/post2016_eval_results.json` |
| **Yin Songpeng (尹松鵬, Dec 2022) PhD Dissertation** | *《西周金文曆譜與西周年表研究》* (Wuhan University PhD Dissertation, `UDC 10486`, advisor Prof. Yang Hua / 楊華, 453 pp., Traditional Chinese; Current *Bamboo Annals* Table 6-1-1, 11-phase *yuexiang*, Appendix 1 catalog) | Google Drive primary PDF (`1ZHrPia9aBSDCiXd3Fz8HckIxh-RXVwGu`) | `data/yin_2022_eval_results.json` <br> `data/yin_songpeng_2022.pdf` *(git-ignored)* |

---

## Part B — Remaining Mandatory Primary Sources Required for 9.5/10 (Paywalled / Registration / Print)

### 1. Additional Jin Marquises Multi-Ring / Individual Lab Papers (Optional Cross-Checks)
With **Guo et al. (2001)** and **XSZ (2022) `表7-37`** now ingested, M8 (Marquis Xian / Jin Hou Su) is anchored by **4 short-lived bone-collagen dates** inside a complete **9-generation Jin Marquises bone-only sequence** (`807–796 BCE`, 68.3% HPD), and Liulihe M1193 / Zhangjiapo M121 & M4 tree-ring series are fully integrated. Remaining optional specialist papers:

1. **Wu Xiaohong et al. (2000)**, *"AMS radiocarbon dating of cemetery of Jin Marquises in China"*, *Nuclear Instruments and Methods in Physics Research B* 172(1–4):732–735
   - DOI: https://doi.org/10.1016/S0168-583X(00)00137-3
2. **Lu Xiangyang et al. (2001)**, *"Data Analysis and Calibration of Radiocarbon Dating Results from the Cemetery of the Marquises of Jin"*, *Radiocarbon* 43(2B):1115–1121
   - URL: https://www.cambridge.org/core/journals/radiocarbon/article/data-analysis-and-calibration-of-radiocarbon-dating-results-from-the-cemetery-of-the-marquises-of-jin/DF392F642BB9DA778712BFDDA71A9746

### 2. Post-2016 & Exhaustive Western Zhou 4-Part Bronze Inscription Corpora
Adding newly excavated 4-part bronzes (2016–2025: 霸伯/大河口, 曾国/叶家山/枣树林/苏家垄, 周原/贺家村) provides true out-of-sample tests published *after* XSZ (2000), Shaughnessy (1991), and Zhang (2023):

1. **Academia Sinica IHP Digital Archives of Bronze Images & Inscriptions (*殷周金文暨青銅器資料庫*)** — ~14,000+ vessels (`《殷周金文集成》` + `《新收殷周青銅器銘文暨器影彙編》`; free academic registration required)
   - Login / Portal: https://bronze.asdc.sinica.edu.tw/
   - Project Info: https://w9.ihp.sinica.edu.tw/bronze
2. **Verified CNKI / Chinese Primary References (Post-2016 Bronzes & Chronology):**
   - **Tian Shuai (田率, 2020)**, *《乘盨小考》*, *《文物》* 2020年第4期，第59–61页 (also **田率, 2017**, *《中国国家博物馆新入藏西周青铜器选介》*, *《中国史研究动态》* 2017年第5期)
   - **Wang Zhankui (王占奎, 2021)**, *《西周列王纪年的构拟》*, *《考古与文物》* 2021年第3期，第75–85页
   - **Hu Zhixiong (胡智雄, 2022)**, *《〈商周青铜器铭文暨图像集成三编〉释文校订》* (MA Thesis, Capital Normal University / 首都师范大学硕士学位论文，导师：陈英杰)
   - **Shan Yuchen (单育辰, 2022)**, *《〈商周青铜器铭文暨图像集成三编〉释文校订》*, *《古文字研究》* 第34辑，2022年
   - **Li Yong (李勇, 2017)**, *《西周晚期初吉历谱集成》*, *《天文学报》* 2017年第58卷第2期 — Open PDF: https://pmo.cas.cn/xscbw/twxb/xbll/2003_2018/2017_58/2017_58_2/201704/P020170419424607457511.pdf
   - **Wu Xuefei (吴雪飞, 2016)**, *《新见伐簋铭文考释》*, *《文博》* 2016年第2期，第56–59页; **Zhu Fenghan (朱凤瀚, 2014)**, *《关于西周金文历日的新资料》*, *《故宫博物院院刊》* 2014年第6期
3. **Primary Chinese Archaeology Excavation Reports (CNKI / Print):**
   - *《考古》* (*Kaogu*), *《文物》* (*Wenwu*), *《考古与文物》* (*Kaogu yu Wenwu*), *《江汉考古》* (*Jianghan Kaogu*) — primary rubbings & transcriptions for post-2016 Dahekou (大河口霸国), Zaoshulin/Sujiaping (曾国), and Zhouyuan excavations.

---

## Part C — Drop-In Schemas for Zero-Hallucination Ingestion

If you upload any PDFs or CSV/JSON exports from Part B, `zhou-chronos` ingests them directly with 100% `verbatim_span` / `verbatim_row` provenance checks:

### 1. New 4-Part Bronzes (`supplemental_bronzes.json` format)
```json
{
  "vessel_id": "POST2016_01",
  "vessel_name": "霸伯盂 (example)",
  "period": "中期",
  "catalog_ref": "Kaogu 2020.5 p.XX",
  "raw_text": "唯X年X月既生霸XX，王在..."
}
```

### 2. New Radiocarbon Determinations (`radiocarbon_samples` CSV format)
```csv
lab_id,site_name,context_code,anchor_group,material,old_wood_risk,bp_age,bp_sigma,ring_offset_yr,source_ref
BA99001,Beizhaocun,M8,qucun_m8,Wood (outer ring),0,2630,20,0,"Wu et al. 2000 NIMB 172"
```
