---
title: "Multimodal Sleep-Time Memory for Computer-Use Agents & Video: What Worked and What Broke (Paper 6)"
tags: ai, multimodal, agents, python
published: true
description: "Paper 6 (systemone-pathfinder v0.7.0) benchmarks multimodal sleep-time screenshot curation, direct video vs. keyframe triage, robust transition bisection, and derived_from DAG purge—plus Paper 5 v1.1 calibration results."
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

Long-running computer-use agents and video assistants generate hundreds of screenshots and clips per session. Keeping everything causes token blow-up, stale-screen poisoning, and confidential-screen leaks to external VLMs; naive uniform subsampling drops critical state transitions; collapsing screenshots into text summaries breaks provenance when a user asks you to delete a sensitive screen and everything derived from it.

In **Paper 6** (`systemone-pathfinder v0.7.0`, Python 3.10+ stdlib only), we unified Papers 1–5 into a multimodal sleep-time memory curation pipeline and ran a pre-registered benchmark across screenshots, video streams, transition localization, and `derived_from` DAG physical deletion.

As in the rest of this series, we publish both the wins and the places where our initial intuition lost decisively.

## 1. Stage 0 surprise: direct video beat keyframe extraction on short clips

We initially assumed extracting deterministic keyframes and screening PNGs with `gemini-decision-2` would beat sending raw video.

Measuring synthetic 5–15 s MP4 clips in Stage 0 (seed `20261223`, actual cost $0.0091) flipped that assumption immediately:

- `gemini-decision-2` accepted `ContentPart.video` directly at **100 + 67 tokens/s** (Vertex `gemini-3.8-flash` ~60 tokens/s)—roughly 770 tokens for a 10 s clip.
- Because each PNG costs a flat **1,064 tokens** (established in Paper 4), extracting just 3–4 keyframes already costs more than sending the entire short clip directly (Stage 0 keyframe triage averaged 3,447 tokens with 0% detection accuracy).
- Accordingly, `v0.7.0` treats **direct video as the primary path for short clips** and reserves keyframe extraction for long recordings or unsupported models.

## 2. Pre-registered confirmatory scorecard (C1–C4, Holm-corrected)

All Stage 3 data are synthetic with zero SHA-256 overlap against Paper 4, Paper 5, and Stage 0 media (1,302 valid API calls, $1.283 list-price estimate, $1.110 Vertex billable, well within the $5.00 cap; all failed retries disclosed in `p6_stage3_cumulative_audit.json`).

| ID | Comparison | Result | Raw p | Holm p | Verdict |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **C1** (Exp. M1) | Screenshot latest-state QA: Proposed vs. Append-Only | 30/30 vs. 25/30 | 0.0625 | 0.1250 | **not supported** |
| **C2** (Exp. M2) | Video QA: Proposed Keyframe vs. Uniform Frames | 17/40 vs. 27/40 | 0.0213 | 0.0638 | **not supported** (NI gate=false) |
| **C3** (Exp. M3) | Transition bisect MAE: Single vs. 3-vote symmetric | 0.000 vs. 0.125 | 1.0000 | 1.0000 | **not supported** |
| **C4** (Exp. M4) | Complete `derived_from` DAG purge vs. shallow delete | **20/20 vs. 0/20** | 1.91e-6 | **7.63e-6** | **supported** |

## 3. What worked—and what broke cleanly

### Exp. M1 (150 computer-use screenshots, 30 latest-state QA)

After calibrating noise/confidentiality thresholds on a disjoint 30-frame dev set (`tau_noise = 0.7651`, `tau_conf = 0.4973`):

| Condition | Correct (30 QA) | Accuracy [95% CI] | Mean retained frames | Confidential frames sent to parent VLM | Input tokens |
| :--- | ---: | :--- | ---: | ---: | ---: |
| Append-Only Visual Memory | 25/30 | 83.3% [65.3%, 94.4%] | 25.0 | **30** | 802,260 |
| Uniform Every-5 | 7/30 | **23.3%** [9.9%, 42.3%] | 5.0 | 0 | 162,750 |
| OCR + Text Sleep Memory | 22/30 | 73.3% [54.1%, 87.7%] | 0.0 | 0 | 11,510 |
| **Proposed Multimodal Sleep Memory** | **30/30** | **100.0%** [88.4%, 100.0%] | **5.0** | **0** | **162,810** |

- Uniform subsampling kept the exact same 5 frames/session yet collapsed to **23.3%** QA (secondary McNemar p = 2.4e-7 vs. Proposed), and OCR+text dropped to 73.3% (p = 0.0078).
- Proposed cut input tokens by **~80%** (802k -> 163k) and reduced parent-VLM confidential frame transmissions from **30 to 0**.
- **Honest disclosure**: All 5 Append-Only misses (25/30) were **VLM JSON parse failures** (Append-Only 5, OCR+text 3, Uniform 0, Proposed 0)—showing that dumping 25 uncurated frames degrades structured VLM output formatting, not only content recall.

### Exp. M2 (20 video clips, 40 QA): decisive loss for keyframe triage

| Arm | QA correct (40) | Accuracy | Input tokens | List cost (USD) |
| :--- | ---: | ---: | ---: | ---: |
| **Video Direct (`gemini-3.8-flash`)** | **32/40** | **80.0%** | **14,200** | **$0.0302** |
| Uniform Frames (5 imgs) | 27/40 | 67.5% | 109,380 | $0.1068 |
| Proposed Keyframe + Decision 2 Triage | **17/40** | **42.5%** | 133,996 | $0.0503 |

Although clip-level event detection hit 100% recall/F1, **event-keyframe acceptance was 0.0%**, so the pipeline handed non-event frames to the VLM and collapsed QA to 42.5% (Newcombe paired difference 95% CI `[-0.4097, -0.0643]`, non-inferiority failed; QA JSON parse failures: Video Direct 5, Uniform 8, Proposed 7). For short clips, direct video won on accuracy, tokens, and cost simultaneously.

### Exp. M3 (transition bisection) & Exp. M4 (DAG purge + 3 boundaries)

- **Exp. M3**: Single-probe bisection already achieved **0.000 MAE** (100% exact match in 8.56 calls) on the 16 visual streams, leaving no noise floor for 3-vote symmetric confirmation (0.125 MAE, 26 calls, p = 1.0). Trusted arrival-order streams used `metadata_only` with zero Stage 3 calls.
- **Exp. M4 `derived_from` DAG purge (C4 supported)**: Across 20 random DAG fixtures tested via core, CLI (`sys1-memory purge --apply`), and MCP (`purge_memory`), complete purge left **0 reachable descendants on 20/20 fixtures** vs. **0/20** for shallow deletion (Holm p = 7.63e-6).
- **Failure boundaries**: Tiny 1-toggle/1-digit badge UI (100%, failed=false) and edge 220x48 px PII/API-key toasts (100% recall/precision, failed=false) held up on synthetic stimuli, whereas **high-frequency window switching broke visual comparison completely** (0.0% accuracy, 100% stale contamination vs. 100.0% for `metadata_only`, failed=true).

## 4. Quick update: Paper 5 v1.1 turned around 3 of 4 hypotheses

Before running Paper 6, we also published **Paper 5 v1.1** (DOI: https://doi.org/10.5281/zenodo.25331879), fixing the three calibration/power/SPRT flaws exposed in v1.0 while keeping every v1.0 primary JSON byte-identical:

- **Exp. V3-cal (dev-calibrated visual Open-Set filing)**: Calibrating `tau_accept = 0.95, tau_reject = 0.05` on a disjoint 30-item dev set lifted unseen ID accuracy from **23.3% to 100.0%** with **0.0% OOD misplacement** (60/60 vs. Embedding NN 40/60, Holm p = 7.6e-6, **C3' supported**).
- **Exp. V1-ext (n = 36 visual) + leaf-only SPRT**: Proposed hit **83.3% (30/36)** vs. OCR+Text 41.7% (15/36) (Holm p = 0.0008, **C1' supported**); leaf-only SPRT cut negative calls **22.88 -> 10.75** (Holm p = 0.0009) while keeping positive visual R@1 at **83.3% (30/36)** (**C_SPRT' supported**).
- **Pure 1-digit visual diff (0 lexical leaks)**: Removing all `OLD`/`NEW` cues still yielded **100.0% (20/20)** symmetric accuracy.
- **`gpt-6-luna-decision` root cause**: 6 diagnostic probes confirmed Luna accepts 1,024 px single PNGs (1,199 tokens) but rejects PDFs (HTTP 400) and under-tokenizes 512 px small PNGs (<1,000 tokens); `capabilities.py` now reflects this accurately.

## 5. Minimal `systemone-pathfinder v0.7.0` usage (zero external dependencies)

```bash
pip install -U systemone-pathfinder

# Diagnose 4-quadrant capabilities, Native Vision, multimodal memory hygiene, and purge support
sys1 doctor --caller-modalities text,image,pdf

# Non-destructive multimodal sleep-time curation (safe text fallback on text-only deciders)
sys1-memory curate --dir ./agent_memory --include-media auto --temporal-mode metadata_only --out-manifest ./manifest.json

# Physically purge a confidential screenshot and all derived_from summaries (dry-run by default; --apply is irreversible)
sys1-memory purge --store ./memory_store --entry-id screen_secret_001 --json
sys1-memory purge --store ./memory_store --entry-id screen_secret_001 --apply --json

# Unified 18-tool MCP stdio gateway (now includes purge_memory)
sys1 mcp --profiles all
```

## Links

- GitHub (code, all 6 LaTeX papers, raw JSONs, cumulative audits): https://github.com/RintaroMatsumoto/systemone-pathfinder
- PyPI (`v0.7.0`, Python 3.10+ stdlib only): https://pypi.org/project/systemone-pathfinder/0.7.0/
- Paper 6 preprint (Zenodo v1.0 DOI): https://doi.org/10.5281/zenodo.25331939 (Concept DOI: https://doi.org/10.5281/zenodo.25331938)
- Paper 5 v1.1 revision (Zenodo DOI): https://doi.org/10.5281/zenodo.25331879 (Concept DOI: https://doi.org/10.5281/zenodo.25317402)
- Full 6-paper Zenodo Concept DOIs: Paper 1 https://doi.org/10.5281/zenodo.24972909 | Paper 2 https://doi.org/10.5281/zenodo.25001970 | Paper 3 https://doi.org/10.5281/zenodo.25267409 | Paper 4 https://doi.org/10.5281/zenodo.25314795 | Paper 5 https://doi.org/10.5281/zenodo.25317402 | Paper 6 https://doi.org/10.5281/zenodo.25331938
