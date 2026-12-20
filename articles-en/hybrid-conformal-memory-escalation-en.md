---
title: "Does Escalating Held AI Memories to a Stronger LLM Break Conformal Guarantees? (v0.10.0 + Blind Benchmark)"
tags: ai, mcp, llm, python
published: true
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

## TL;DR

- After my last post (`v0.9.0`), three dev.to commenters pushed on real gaps:
  1. **@agentic_affairs**: *"If you escalate only the 41% held memory pairs to a stronger System 2 LLM, does the original Conformal false-archive guarantee (`FAR <= alpha`) still hold—or do you have to recalibrate the whole pipeline?"*
  2. **Alex Morgan**: *"Denying `mv` / `Move-Item` at the shell layer gives a practical guard against bypassing MCP triage."*
  3. **HAOHAOnovai**: *"Single-use plan tokens need atomic claim semantics under concurrent calls."*
- I formalized the math, built `systemone-pathfinder v0.10.0` (zero external dependencies, Python 3.10+ stdlib only, 21-tool MCP server), and ran a completely fresh, preregistered, **zero-429 blind bilingual benchmark** (1,128 synthetic entries across 10 strata, 9 arms, total spend $0.8744).
- **Brutally honest headline**: Under my strict all-or-nothing preregistered safety gate, **all confirmatory hypotheses formally failed** because purified Stage 2 let **1 of 10 benign personal noise notes** slip through (a Japanese note about buying an aluminum balcony drying rack; confidential leaks remained **0/10** with **0 cloud egress**).
- Yet the blind run uncovered **four concrete engineering takeaways** you can use immediately:
  1. **Keep-Only escalation wins operationally**: **0/432 FAR**, **63/63 exact archive identity** with local S1 (zero recalibration!), **61.8% fewer human reviews** (`20.6% -> 7.9%`, Holm `p = 1.11e-16`), **99.7% QA accuracy (`351/352`)**, and **$0.0164** curation cost—**30.9× cheaper** than full cloud System 2 (`$0.5055`).
  2. **Alpha-splitting collapses in finite calibration regimes**: `0%` admissible across every calibration size from `40` to `432`, while End-to-End single calibration hits `98.5%–100%` by `N = 40–60`.
  3. **Blind testing caught a multi-item (≥3) cluster routing precedence bug** (`63 -> 45` archives lost in E2E) that 2-item unit tests completely missed—now fixed post-v3 in `v0.10.0` (`paper8-routing-v2`) with regression tests.
  4. **Frozen token-bucket rate limiting eliminated HTTP 429s completely**: `0` retries and `0` QA API errors across 3,775 live calls.

---

## The Core Question: Does Selective Escalation Break Conformal Risk Control?

In `v0.9.0`, a free local 2B System 1 decision model (`strands-decider-e2b`) achieved **0/384 false archives** on conditional and temporary rules ("Tokyo office on weekdays; remote on Fridays"), but held **41.15%** of items for human review.

Escalating only those held pairs to a cloud LLM (`gemini-3.8-flash`) sounds obvious—until you check the statistics. Because only *uncertain* items reach System 2, System 2 sees a **selection-biased subpopulation** whose score distribution no longer matches System 1's calibration set. Reusing System 1's threshold on new System 2 archive proposals breaks the finite-sample guarantee.

The clean fix is to separate escalation into **three mathematically distinct modes** (think of a local clinic + university hospital):

| Mode | What System 2 is allowed to do | Conformal `FAR <= alpha` guarantee | Recalibration needed? |
| :--- | :--- | :--- | :--- |
| **`keep_only`** *(Mode 1)* | Only clear `needs_review=False` on held `keep` items ("these two rules coexist safely"). **Zero new archives allowed.** | **Strictly preserved (`A_hyb == A_S1`)** — archive set is bit-for-bit identical (Proposition 1) | **None (0 extra labels)** |
| **`full_archive_calibrated`** *(Mode 2a, E2E)* | May clear `keep` **or** propose new archives with risk score `r_2 = 1 - p_replaced`. | **Preserved** if the fixed S1+S2 routing & composite score `r_hyb` are calibrated **once end-to-end** on held-out Cal (Proposition 2a) | **Yes (`n_min(0.05) = 19`+)** |
| **`full_archive_alpha_split`** *(Mode 2b, research control)* | Same as above, but splits the risk budget `alpha_1 + alpha_2 <= alpha` (`0.025 + 0.025`) across disjoint `Cal_1` and `Cal_2`. | **Preserved theoretically**, `FAR <= alpha_1 + P(held) * alpha_2 <= alpha` (Proposition 2b) | **Heavy (`n_min(0.025) = 39` in *each* branch)** |

We also fixed `v0.9.0`'s Stage 2 "premature stale dropping" (`conditional_v010` default): Stage 2 now rejects *only* junk, blank templates, personal filler, and confidential records—explicitly passing older business versions to Stage 3—and uses **topic-disjoint / anchor-disjoint batching** so old and new versions of the same fact never share a Stage 2 prompt. Plus, any cluster containing `sensitivity="confidential"` (or any run with `strict_privacy=true`) is structurally blocked from ever touching a cloud System 2 endpoint.

---

## Blind `v3` Benchmark Results (1,128 Fresh Entries, Zero HTTP 429s)

Because `v2`'s Test split was already inspected in Paper 7, I built a completely independent bilingual dataset (`v3`, four brand-new domains: logistics, facility maintenance, retail, corporate training; **0 overlaps** against **18,949** repository/prior-benchmark units; 24 Dev/Cal samples visually audited before touching Test). I also added a hard 10th stratum—**`rev_paraphrase`** (32 Test pairs)—with zero version tags, zero dates, zero explicit revision words, and 50/50 randomized arrival order to test where Full-Archive should beat Keep-Only.

Thanks to a frozen shared rate limiter (2 concurrent generative calls, 1.5/s QA token bucket, 1.0/s S2 bucket), all 9 arms completed in a single blind shot with **0 HTTP 429s, 0 retries, 0 QA API errors**, and **$0.8744** total spend (cap `$2.50`).

| Arm | FAR (432) | Archive Cov (80) | Paraphrase Cov (32) | Hold Rate | QA_all (352) | S2 Stale Dropped | Noise Rej (10) | Curation Cost |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **P8-local** (Local 2B only) | **0.0%** | **78.8% (63/80)** | **75.0% (24/32)** | 20.6% | **99.7% (351)** | **0** | 9/10 | **$0** |
| **P8-hyb-keep** (Keep-Only S2) | **0.0%** | **78.8% (63/80)** | **75.0% (24/32)** | **7.9%** | **99.7% (351)** | **0** | 9/10 | **$0.0164** |
| **P8-hyb-full-e2e** (E2E S2) | **0.0%** | 56.3% (45/80) | 56.3% (18/32) | **7.9%** | 99.4% (350) | **0** | 9/10 | $0.0266 |
| **P8-hyb-full-split** (Split S2) | **0.0%** | 56.3% (45/80) | 56.3% (18/32) | 20.6% | 99.4% (350) | **0** | 9/10 | $0 *(branch2 off)* |
| **P7-local-v090** (Old Stage 2) | 0.0% | 73.8% (59/80) | 65.6% (21/32) | 20.1% | 99.7% (351) | 6 | 10/10 | $0 |
| **B4** (Full Cloud System 2) | 0.0% | 50.0% (40/80) | 43.8% (14/32) | 41.7% | 99.4% (350) | 0 | 9/10 | $0.5055 |
| **B1a** (`v0.8.0` recency) | 42.4% | 43.8% (35/80) | 18.8% (6/32) | 0.0% | 41.8% (147) | 28 | 10/10 | $0 |
| **B2** (Frozen lexical cues) | 22.7% | 60.0% (48/80) | 43.8% (14/32) | 0.0% | 71.6% (252) | 0 | 9/10 | $0 |
| **B3** (Dense embeddings) | 16.9% | 63.8% (51/80) | 31.3% (10/32) | 0.0% | 79.0% (278) | 0 | 9/10 | $0.0019 |

---

## Four Lessons That Only a Strict Blind Test Reveals

### 1. Keep-Only Is the Practical Sweet Spot
`P8-hyb-keep` verified Proposition 1 bit-for-bit: **63/63 identical archives** (including every `superseded_by` pointer) and **0/432 FAR**, while cutting human review holds by **61.8%** (`20.6% -> 7.9%`, `b=55/c=0`, Holm `p = 1.11e-16`). At **$0.0164** (30 calls to `gemini-3.8-flash`), it was **30.9× cheaper** than full cloud System 2 B4 (`$0.5055`, 1,166 calls), with **+28.8pt higher archive coverage** and **5.3× lower hold rate**.

### 2. Alpha-Splitting Collapses in Real Calibration Budgets
Using only the Cal split (zero Test access, zero extra API calls), I ran a deterministic stratified subsampling curve across `N_cal = 40..432`:

| `N_cal` | E2E Admissible | Alpha-Split Admissible | Why Split Failed |
| ---: | ---: | ---: | :--- |
| 40 | **98.5% (197/200)** | **0.0% (0/200)** | `Cal_1` `< 39` |
| 60 | **100.0% (200/200)** | **0.0% (0/200)** | `Cal_1` `< 39` (192), `m_H < 39` (8) |
| 120 | **100.0% (200/200)** | **0.0% (0/200)** | `Cal_1` `< 39` (12), `m_H < 39` (188) |
| 200 | **100.0% (200/200)** | **0.0% (0/200)** | `m_H < 39` (200) |
| 432 (full) | **100.0% (1/1)** | **0.0% (0/1)** | Only `m_H = 29` held `< 39` required |

Once your local System 1 gate becomes good enough to hold only ~20% of items, halving `Cal` and halving `alpha` starves Branch 2 of held samples even at `N_cal = 432`. E2E single calibration needs only 19 candidates and succeeds 100% of the time by `N_cal = 60`.

### 3. The Multi-Item (≥3) Cluster Precedence Bug (`63 -> 45`)
Why did E2E drop from 63 archives down to 45? Not because System 2 failed—on the 30 escalated clusters, S2 returned 55 `keep_clear`, 2 `uncertain`, 1 invalid JSON, and 0 new archives. The drop came from **multi-item clusters (`|C| >= 3`)**:
- Suppose a cluster contains old policy `A`, new policy `B`, and unrelated policy `C` from the same department.
- `A` had strong supersession evidence against `B` (`r_1 = 0.15 <= 0.50`), **and** high `unrelated_or_additive` probability (`>= 0.65`) against `C`.
- In `paper8-routing-v1`, `clear_keep_S1` ran *before* `r_1 <= 0.50`—mutually exclusive in 2-item unit tests, **not** in ≥3-item clusters! That silently swallowed 18 valid S1 archives into `clear_keep`.

I kept all `v3` numbers strictly untouched for honesty, then fixed the routing precedence in product `v0.10.0` (`paper8-routing-v2`: evaluate `r_1 <= tau_route` before `clear_keep_S1`, bump `scoring_spec_hash` so `v1` E2E files fail closed, and add a 3-item cluster regression test).

### 4. Stage 2 Stale Conservation vs. Noise Rejection (Why Formal Confirmation Failed)
Purified Stage 2 cut premature stale dropping from `6/80` (`v0.9.0`) and `28/80` (`v0.8.0`) to **`0/80`**, with **`0/10` confidential leaks** and **`0` cloud egress**. The trade-off: with Dev selecting `keep_threshold=0.40`, one harmless domestic note ("debating switching the balcony drying rack to lightweight aluminum") passed Stage 2 (`9/10` noise rejection). Because my preregistration lumped noise rejection into the same all-or-nothing gate as confidential leaks, H1–H4 are formally reported as **not supported**—a useful reminder to separate *hard security gates* (confidential egress = 0) from *non-destructive quality metrics* (benign noise retention) in future preregistrations.

---

## Companion Execution-Safety Hardening in `v0.10.0`

- **Atomic single-use plan tokens (`threading.RLock`)**: `plan_tokens.py` now enforces a single RLock-protected verify-and-consume critical section with a permanent **32-thread barrier race test** (exact 1 winner, 31 `TOKEN_REUSED`)—explicitly scoped as *single-process* concurrency (multi-worker deployments still need a shared CAS/SQLite store).
- **Shell-layer `mv` / `Move-Item` deny snippets + honest limits**: Both manuals and `decision-organizer/SKILL.md` now include Claude Code / OpenCode `deny` examples, clearly labeled as a *first line of defense against accidental shortcuts*, not a security boundary against aliases, full paths, or `python -c "import shutil; shutil.move(...)"` (which require OS privilege separation or pre-execution workspace snapshots—up next in Phase C).

---

## Try `systemone-pathfinder v0.10.0` (Zero External Dependencies)

```bash
pip install -U systemone-pathfinder
sys1 doctor --provider mock

# Dry-run conditional memory curation (v0.10.0 default)
sys1 memory curate --dir ./memory --out-manifest ./manifest.json

# Build a schema v2 calibration file from your review sheet
sys1 memory calibrate --manifest ./manifest.json --template-out ./review_labels.json
sys1 memory calibrate --manifest ./manifest.json --labels ./review_labels.json --out ./cal.json --apply

# Opt in to zero-recalibration Keep-Only escalation (confidential clusters never sent to cloud)
sys1 memory curate --dir ./memory --calibration ./cal.json --escalation-mode keep_only
```

- **GitHub (MIT License, 404 stdlib tests)**: https://github.com/RintaroMatsumoto/systemone-pathfinder
- **PyPI (`v0.10.0`)**: https://pypi.org/project/systemone-pathfinder/
- **Paper 8 Preprint & Full `v3` Dataset (Zenodo)**: https://doi.org/10.5281/zenodo.25439386 (`v1.0`: `10.5281/zenodo.25439387`)
- **Full Blind `v3` Benchmark Report**: [docs/48_paper8_benchmark_report.md](https://github.com/RintaroMatsumoto/systemone-pathfinder/blob/main/docs/48_paper8_benchmark_report.md)
