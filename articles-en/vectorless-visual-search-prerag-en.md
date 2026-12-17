---
title: "All Four Pre-Registered Hypotheses Were Not Supported: Honest Lessons from Vectorless Visual Search, Visual Filing, and Multimodal Pre-RAG (Paper 5)"
tags: ai, multimodal, rag, python
published: true
description: "An honest v1.0 benchmark audit (Paper 5 / systemone-pathfinder v0.6.0) exposing multimodal embedding modality gaps, SPRT recall collapse, uncalibrated visual Open-Set over-rejection, and where visual Pre-RAG actually cuts stale hits from 100% to 0%."
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

What happens when you take a zero-output-token multimodal System 1 decision model (`gemini-decision-2`), connect it to vectorless tree search, Open-Set folder filing, and Pre-RAG curation, pre-register four confirmatory statistical tests, and publish the results without cherry-picking?

We just did that in **Paper 5** (`systemone-pathfinder v0.6.0`, zero external dependencies). Here is the headline result upfront: **all four Holm-corrected confirmatory hypotheses (C1–C4) finished as `not supported`.**

Instead of stuffing the negative results in a file drawer, we published the complete v1.0 preprint, primary JSON logs, and audit trails—because the four concrete failure modes this benchmark exposed are far more useful to builders than a cherry-picked win table.

## 1. Confirmatory scorecard (C1–C4, Holm-corrected)

All datasets are synthetic with verified zero SHA-256 overlap against Paper 4 media (2,405 valid API calls; $0.455 estimated list-price, $0.361 Vertex billable; all failed attempts disclosed in `p5_stage3_cumulative_audit.json`).

| Test | Comparison | Hits | Raw p | Holm p | Verdict |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **C1** (Exp. V1) | Visual-layer R@1: Proposed vs. OCR+Text | 11/12 (91.7%) vs. 7/12 (58.3%) | 0.1250 | 0.5000 | **not supported** |
| **C2** (Exp. V2) | VLM QA accuracy: Visual Pre-RAG vs. Naive | 16/16 (100.0%) vs. 15/16 (93.8%) | 1.0000 | 1.0000 | **not supported** |
| **C3** (Exp. V3) | Correct filing: Proposed Visual vs. Embedding NN | 22/45 (48.9%) vs. 30/45 (66.7%) | 0.2559 | 0.7676 | **not supported** |
| **C4** (Exp. V4) | Resolution/font/rotation boundary: Control vs. Degraded | 12/12 (100.0%) vs. 12/12 (100.0%) | 1.0000 | 1.0000 | **not supported** |

## 2. Four practical pitfalls every multimodal builder should know

### Pitfall 1: The mixed-index modality gap killed `gemini-embedding-2` on visual targets (0% R@1)

In Exp. V1 (150 files: 60 visual PNG/PDF + 90 clean-text files across 8 folders; 32 queries = 12 visual, 12 text, 8 negative):

| Condition | Visual R@1 | Text R@1 | Neg. abstain | Mean calls (visual) |
| :--- | ---: | ---: | ---: | ---: |
| **Proposed Visual System 1** | **91.7%** | 58.3% | 100.0% | 28.92 |
| OCR + Text System 1 | 58.3% | **66.7%** | 100.0% | 28.50 |
| Multimodal Embedding RAG (`gemini-embedding-2`) | **0.0%** | **100.0%** | 0.0% | 1.00 |
| VLM Direct (`gemini-3.8-flash` contact sheets) | 50.0% | 50.0% | 100.0% | 1.00 |
| VLM Direct cheap control (`gemini-3.5-flash-lite`) | 91.7% | n/a | n/a | 1.00 |
| **Proposed + SPRT early stopping** | **8.3%** | n/a | 100.0% | 6.58 |

Three hard lessons jumped off the page:

1. **Modality gap in mixed indexes**: `gemini-embedding-2` successfully embedded the PNGs, yet whenever a text query searched a single mixed text+image index, text notes and READMEs consistently scored higher cosine similarity (~0.75) than cross-modal PNG embeddings—crowding out **12/12 visual targets (0.0% R@1)** while hitting **100.0% on text targets**.
2. **Clean text still belongs to text pipelines (pre-declared negative N1)**: On clean text files, OCR+Text hit 66.7% vs. Proposed 58.3%. Never pay visual tokens when clean text already exists.
3. **Text-tuned SPRT destroyed positive visual recall**: Conservative Beta-SPRT cut negative-query calls from 23 to 6 (Wilcoxon p = 0.014), but collapsed positive visual R@1 from **91.7% down to 8.3%** (McNemar p = 0.002). Early-stopping parameters cannot be transplanted blindly from text search to visual search.

### Pitfall 2: Visual Pre-RAG cut stale hits 100% -> 0% and DB size 64 -> 10, while OCR clustering collapsed (Exp. V2)

On 64 visual slides (10 topics x 4 revisions, 8 exact duplicates, 8 noise images, 8 confidential screens) and 16 VLM QA questions:

| Condition | VLM QA accuracy | Stale hit rate | Indexed DB size | Curation calls |
| :--- | ---: | ---: | ---: | ---: |
| Naive RAG (uncurated) | 93.8% (15/16) | **100.0%** | 64 | 0 |
| OCR-Cleaned RAG | **6.2%** (1/16) | 0.0% | **1** | 13 |
| **Proposed Visual Pre-RAG** | **100.0%** (16/16) | **0.0%** | **10** | 56 |

- `gemini-3.8-flash` still answered 15/16 correctly even when stale slides appeared in top-3, leaving C2 non-significant (p = 1.0).
- On secondary metrics, Visual Pre-RAG drove **stale evidence hits from 100.0% to 0.0%** (exploratory McNemar p = 3.1e-5) and **shrank the indexed database by 84.4% (64 -> 10)**.
- Meanwhile, OCR-only bigram clustering collapsed all 10 topics into a single cluster and archived 9 of 10 latest topics, destroying QA (6.2%, DB size 1).

### Pitfall 3: Text-calibrated Open-Set thresholds severely over-rejected ID images (Exp. V3 loss)

On 45 inbox items (30 in-distribution across 4 folders, 15 out-of-distribution personal notes/memes/confidential screens):

| Condition | Correct handling | ID accuracy | OOD misplacement |
| :--- | ---: | ---: | ---: |
| Embedding NN (closed-set) | 66.7% (30/45) | 100.0% | **100.0%** |
| OCR + Text DecisionFiler | **100.0%** (45/45) | 100.0% | **0.0%** |
| **Proposed Visual DecisionFiler** | **48.9%** (22/45) | **23.3%** | **0.0%** |

Closed-set embedding nearest neighbor misplaced 15/15 OOD files into corporate folders. Our visual Open-Set filer rejected 100% of OOD files—but **over-rejected 23 of 30 valid ID files** because the text-calibrated thresholds (`tau_accept = 0.60`, `tau_reject = 0.40`) were miscalibrated for visual membership probabilities.

### Pitfall 4: Boundary probes, cross-vendor failure, and repeated latency (Exp. V4)

- **Low-res / tiny-font / rotation**: mean `noul` probability dropped from **0.943 to 0.774**, though binary accuracy stayed 12/12 (C4 p = 1.0). Production code enforces a 512 px floor before any API call (`skipped_low_resolution`).
- **One-digit revision boundary (honest stimulus flaw)**: symmetric accuracy hit 100%, but our generated slide footers leaked explicit `OLD` / `NEW` tokens—making the task too easy. We disclose this openly as an unconfirmed boundary (`N2 = false`), not proof of robustness.
- **Strict privacy**: with a cloud decider, `strict_privacy` blocked **20/20** probes before egress (0 transmissions, 0% autonomous coverage, fail-closed verified; local OCR caught 10/10 visible markers with 0 false positives).
- **Cross-vendor failure**: `gpt-6-luna-decision` errored on **8/8** visual queries (HTTP 400 and `MediaTokenAssertionError` with 715–719 input tokens < 1,000), leaving visual cross-vendor generalization untested.
- **Repeated latency medians (n = 20/layer, 0 errors)**: `gemini-decision-2` (images) **601.8 ms** (IQR 208.2) vs. Vertex `gemini-3.8-flash` **2,265.3 ms** (IQR 667.5) vs. `gemini-embedding-2` **866.0 ms** (IQR 148.1).

## 3. Trying `systemone-pathfinder v0.6.0` safely

`v0.6.0` is live on PyPI (Python 3.10+ stdlib only) with safe defaults and 4-quadrant capability awareness:

```bash
pip install -U systemone-pathfinder

# Inspect active model modalities, 4-quadrant routing, and Native Vision v0.6.0 support
sys1 doctor --caller-modalities text,image,pdf

# Launch the unified 17-tool MCP gateway (search_tree / sort_documents / triage_files / curate_for_rag support include_media="auto")
sys1 mcp --profiles all
```

- `include_media="false"` (default): preserves v0.5.0 text-only behavior and reports `skipped_media` transparently.
- `include_media="auto"`: attaches PNG (>= 512 px) and PDF leaves only when `ModelCapabilities.is_multimodal` is true; safely falls back to text-only with `skipped_media` warnings on text-only deciders (`strands-decider-e2b`).

## What comes next (Paper 5 v1.1 & Paper 6)

Publishing v1.0 as measured makes the v1.1 agenda crystal clear: recalibrate visual Open-Set thresholds on Exp. V3, remove `OLD`/`NEW` lexical cues in Boundary 2, expand Exp. V1 sample size, and redesign visual SPRT stopping so it never destroys positive recall—before moving to **Paper 6** (multimodal sleep-time memory for computer-use screenshots and video keyframes).

## Links

- GitHub (code, all raw JSON results, cumulative audit, reproduction steps): https://github.com/RintaroMatsumoto/systemone-pathfinder
- PyPI (`v0.6.0`, stdlib only): https://pypi.org/project/systemone-pathfinder/0.6.0/
- Paper 5 preprint (Zenodo v1.0 DOI): https://doi.org/10.5281/zenodo.25317403 (Concept DOI: https://doi.org/10.5281/zenodo.25317402)
- Earlier papers (Zenodo Concept DOIs): Paper 1 https://doi.org/10.5281/zenodo.24972909 | Paper 2 https://doi.org/10.5281/zenodo.25001970 | Paper 3 https://doi.org/10.5281/zenodo.25267409 | Paper 4 https://doi.org/10.5281/zenodo.25314795
