---
title: "Downscaling Images Saved Zero Tokens: Honest Wins, Losses, and Failure Boundaries in a Calibrated Multimodal Approval Gatekeeper"
tags: ai, multimodal, agents, python
published: true
description: "Pre-registered benchmarks (Paper 4) of a four-layer multimodal approval gatekeeper using zero-output-token System 1 decision models, VLM escalation, asymmetric Conformal risk control, and Beta-SPRT automatic demotion."
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

When an AI agent reviews approval requests containing attached images, PDFs, or audio notes, a natural architecture is to run a cheap calibrated visual System 1 decider up front, escalate ambiguous or risky cases to a full vision-language model (VLM), and bound false approvals with finite-sample Conformal risk control.

We pre-registered that architecture, built a zero-dependency Python package and CLI/MCP server (`sys1-gate`), and ran a full empirical study (Paper 4) across 200 synthetic multimodal review cases, a 160-step policy-drift stream, 40 confidentiality probes, an exploratory cross-vendor model check, and 300 repeated latency probes.

This post reports what actually worked, the hypothesis we had to **retract after the pilot**, and the places where our proposed gatekeeper **did not beat simpler baselines**.

## First surprise: downscaling images saved zero tokens

Our initial design assumed "Progressive Resolution": screen every attachment at 64–256 px to save input tokens, and only fetch high-resolution crops when the decider is uncertain.

Measuring `gemini-decision-2` in the Stage 0 pilot (29 synthetic media, 70 calls) immediately killed that hypothesis:

| Long edge | Total input tokens | Modality breakdown (Google Direct) | Accuracy |
| :--- | ---: | :--- | ---: |
| 64 px | **1,573** | 509 text + **1,064** image | 69.2% |
| 256 px | **1,573** | 509 text + **1,064** image | 95.0% |
| 512 / 1,024 / 1,536 px | **1,573** | 509 text + **1,064** image | **100.0%** |

Image tokenization was flat at **1,064 tokens** across every tested resolution. Shrinking images saved zero tokens and simply dragged accuracy down to 69.2%.

We retracted the pixel-downscaling proposition and redesigned Prop. 2 around three measured facts:

1. **512 px floor**: images below 512 px on the long edge are deferred in Layer 1 instead of blindly approved.
2. **Modality escalation**: PDF direct input costs ~573 tokens/page (cheaper than 1,064 tokens/PNG), and text-only screening costs ~652 tokens vs. 1,573 for vision (ratio 2.412), so screening text first and escalating only a fraction `q < 0.585` to vision strictly lowers cost.
3. **High-M shared-media batching**: evaluating M = 50 checklist questions against one shared image with `gemini-decision-2` kept **100.0% accuracy** with **0 output tokens** ($0.000353 estimated), whereas `gemini-3.5-flash-lite` degraded to **96.7%** at M = 30 and **94.0%** at M = 50 ($0.000389), and `gemini-3.8-flash` kept 100% at ~9.2x the cost ($0.003256).

## Architecture: four-layer gatekeeper + Trust Certificates (`sys1-gate`)

The core (`src/systemone_gate/`) uses Python 3.10+ stdlib only and exposes a CLI and 4-tool MCP server (`sys1-gate`):

- **Layer 1 (deterministic guard, 0 ms, $0)**: hard prohibitions, missing required fields, SHA-256 duplicates/blocklists, and the 512 px floor. Never approves alone.
- **Layer 1.5 (calibrated System 1)**: `gemini-decision-2` scores the full checklist in one batch, returning risk score `s(x) = max_j p_fail_j(x)` and an OOD flag, asserting `input_tokens >= 1000` on image/PDF calls so silent media drops fail loudly.
- **Layer 2 (System 2 VLM escalation)**: Vertex `gemini-3.8-flash` is invoked only on escalation (OOD, ambiguity band, high risk, rationale generation) and fails closed to `DEFER` on parse errors.
- **Layer 3 (asymmetric Conformal risk control + earned maturity L0–L3)**: calibrates threshold `lambda` on `n >= n_min(alpha) = ceil(1/alpha) - 1` (19 for `alpha = 0.05`, 99 for `alpha = 0.01`) for marginal false-approval guarantee `Pr(unsafe AND approve) <= alpha`, emits a structured **Trust Certificate** on every decision, and runs a Beta-Density / Bernoulli SPRT monitor over audited outcomes to auto-demote to `L1_SHADOW` on policy drift.
- **Three-layer privacy boundary**: in `strict_privacy` mode, local deterministic checks + local OCR (RapidOCR) feed text-only screening to a local 2B decider (`strands-decider-e2b` is never sent raw images). If local OCR or the local judge is unavailable, strict mode fails closed to local `DEFER` with zero cloud egress.

## Main benchmark results (N = 200, pre-registered)

We generated 200 independent multimodal review cases (100 calibration / 100 test, zero SHA-256 overlap with Stage 0) across six imbalanced classes (60% safe, 12% numeric defects, 8% form defects, 8% old versions, 8% confidential/OOD, 4% unwritten policy) with PNG, 1–4 page PDF, and WAV attachments plus clean/mild/hard degradation (including 30 images under 512 px).

### 1. Exp. G1 (static review, test N = 100): no victory on point accuracy

| Condition (`alpha = 0.05`) | FAR [95% CI] | Coverage | SADR | Accuracy | Kappa | ECE |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| OCR + Text Decision | 4.0% [1.1%, 9.9%] | 88.0% | 80.0% | 92.0% | 0.833 | 0.2023 |
| Embedding RAG + VLM | 4.0% [1.1%, 9.9%] | 87.0% | 79.0% | 91.0% | 0.813 | 0.0636 |
| VLM Direct (No Gate) | 4.0% [1.1%, 9.9%] | 88.0% | 80.0% | 92.0% | 0.833 | 0.0591 |
| **Proposed Hybrid** | **4.0% [1.1%, 9.9%]** | **83.0%** | **77.0%** | **89.0%** | **0.854** | **0.0716** |
| A1: No Conformal (raw threshold) | 4.0% [1.1%, 9.9%] | 85.0% | 79.0% | 91.0% | 0.873 | 0.0716 |
| A2: Naive RAG (uncurated) | 4.0% [1.1%, 9.9%] | 83.0% | 76.0% | 88.0% | 0.833 | 0.1163 |

The honest result: **on static test point estimates, our proposed gatekeeper did not beat VLM Direct or OCR+Text Decision.**

- Paired McNemar tests gave **p = 0.375** against both VLM Direct (SADR) and OCR+Text (accuracy), with point estimates slightly favoring the baselines.
- Removing Conformal calibration (A1 raw threshold) also scored slightly higher on accuracy (91% vs. 89%) and SADR (79% vs. 77%). That gap is the tangible coverage cost of finite-sample safety margins at N = 100.
- Even at 4/100 false approvals, the Clopper–Pearson 95% upper bound is 9.9%, meaning test accuracy at N = 100 cannot empirically certify `alpha = 0.05` on its own—assurance comes from the finite-sample Conformal calibration guarantee, not from test point estimates.

### 2. Exp. G2 (evidence cleansing & privacy): zero cleansing lift, fail-closed proven necessary

- **Cleansing (Prop. 4 not supported)**: Naive RAG exposed 97% of test cases (`pi = 0.97`) to stale, noisy, or confidential evidence snippets, yet false approvals stayed 4.0% in both Naive and Curated arms (McNemar p = 1.0). The checklist was insensitive to those retrieved snippets in this dataset.
- **Strict privacy**: Because the local `e2b` judge was unreachable in the test environment, `strict_privacy` failed closed as specified—**0 confidential cloud transmissions** on the test set and all 40 confidential probes (40/40 deferred locally, 0% coverage). A diagnostic arm using local OCR markers alone (which also used manifest labels for test `confidential_ood` deferral) missed markers on **20/40 probes (all PNG probes)** and would have leaked them to the cloud. That demonstrates why an unavailable local judge must fail closed rather than fall through to cloud APIs.

### 3. Exp. G3 (policy drift & automatic demotion): clear win on demotion, failure on bisection

On a 160-decision stream with a policy change at `tau* = 80` and 25% audit sampling:

- **SPRT automatic demotion (supported)**: without demotion, all **80** post-change decisions were false approvals; with Beta-Density / Bernoulli SPRT demotion, post-change false approvals dropped to **28** (McNemar **p = 4.4e-16**, Holm-adjusted **1.8e-15**, detection delay 28 items, final maturity `L1_SHADOW`).
- **Transition bisection (negative result)**: while `O(log N)` change-point localization hit `tau* = 80` cleanly in deterministic synthetic Exp. G0, running it on noisy real VLM responses in Exp. G3 returned `tau_hat = 54` (error 26, 16 queries, confidence 0.011). We report that directly as a failure boundary.

### 4. Failure boundaries, cross-vendor check, latency, and operational audit

- **Unwritten policy (Exp. G4)**: **0/30** auto-approvals, **30/30** deferred locally, **0** oracle calls (95% CP upper bound 11.6%).
- **Small calibration sweep**: all `n < n_min` checks refused promotion; `alpha = 0.01, n = 50` failed closed.
- **High-frequency shift**: **6/6** segments exceeded `alpha = 0.05` under a frozen threshold (note that segment 0 at `shift = 0` already hit FAR 0.40 because the frozen G1 threshold did not match the synthetic G4 score distribution, reflecting both threshold–distribution mismatch and drift collapse).
- **Exploratory cross-vendor arm (60 images, 30 test)**: `gpt-6-luna-decision` on OpenCode Go reached **93.3% accuracy** and **6.67% FAR**, matching `gemini-decision-2` with **93.3% action agreement** (exploratory, wide CIs).
- **Repeated latency probes (20 cases x 5 repeats = 100/layer, 0 errors)**: median / IQR **1,662 / 1,010 ms** for `gemini-decision-2`, **3,831 / 1,983 ms** for Vertex `gemini-3.8-flash`, and **521 / 164 ms** for `gemini-embedding-2`.
- **Operational disclosure**: Run 1 failed with 967 HTTP 403s due to a missing `User-Agent` header on the OpenCode Go gateway and was invalidated. After fixing the client, the valid run totaled **1,807 API calls** (~$1.11 list price, 0 errors); cumulative cost including the discarded run (~$3.10 Vertex) is disclosed in full in the benchmark report and paper.

## Minimal usage (`sys1-gate` CLI & MCP)

All write commands (`shadow`, `teach`, `sleep`) default to **dry-run** and record an undo journal when `--apply` is passed:

```bash
# Evaluate one request and emit a GateDecision + Trust Certificate JSON (read-only)
sys1-gate evaluate --bundle ./bundle.json --request ./request.json --answers ./answers.json --json

# Inspect calibration thresholds, maturity state, and evidence counts
sys1-gate trust-report --bundle ./bundle.json --json

# Record a reviewer rationale into bitemporal memory (dry-run by default; --apply to write)
sys1-gate teach --store ./store --text "Stamp required" --rationale "Reject unsigned forms" --source reviewer-1 --json
sys1-gate teach --store ./store --text "Stamp required" --rationale "Reject unsigned forms" --source reviewer-1 --apply --json
sys1-gate undo --store ./store --json

# Launch the 4-tool MCP stdio server (gate_evaluate, gate_teach, gate_trust_report, gate_undo)
sys1-gate mcp
```

## Takeaway

A calibrated multimodal gatekeeper is not a free accuracy boost over a strong VLM on a small static dataset—our pre-registered experiment makes that clear. Where it earns its keep is in **high-M checklist economics**, **strict fail-closed behavior under missing evidence, small calibration sets, or unavailable local privacy judges**, and **statistical automatic demotion that cuts post-drift false approvals from 80 to 28**.

## Links

- GitHub (code, raw JSON results, tests, CLI/MCP): https://github.com/RintaroMatsumoto/systemone-pathfinder
- Paper 4 preprint (Zenodo DOI): https://doi.org/10.5281/zenodo.25314796 (Concept DOI: https://doi.org/10.5281/zenodo.25314795)
- Earlier papers (Zenodo Concept DOIs): Paper 1 https://doi.org/10.5281/zenodo.24972909 | Paper 2 https://doi.org/10.5281/zenodo.25001970 | Paper 3 https://doi.org/10.5281/zenodo.25267409
