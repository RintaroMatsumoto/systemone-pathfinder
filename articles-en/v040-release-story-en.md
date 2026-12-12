---
title: "v0.4.0: Hybrid Pre-RAG That Keeps Confidential Data On-Prem While Matching Cloud Accuracy"
tags: ai, rag, llm, python
published: true
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

## TL;DR

- **v0.4.0 closes all 10 tracked issues** (86 unittest cases pass).
- The headline result is **Hybrid Pre-RAG**: keep noise/confidentiality filtering on a local small model, and escalate only the "which revision is canonical?" step to a stronger cloud model.
  - **Zero** noise or confidential documents sent to the cloud (cloud-only baseline: 20).
  - Accuracy **identical to cloud-only** (R@1 0.90, McNemar p = 1.0 - non-inferior).
  - Cloud calls cut by **37-52%**.
- Side finding: enabling two-way (symmetric) pair evaluation lifts the purely local 2B arm from R@1 0.55 to **1.00**.
- Honest record: a tentative temperature correction (T=2.5) looked like +10pt, but after expanding the ID set and running an item-level McNemar test it was **retracted** (+1.7pt, p = 1.0); the default T=1.0 stays.
- Cloud re-validation reproduced the sorting, long-context and Pre-RAG numbers exactly; filing varies within model sampling noise.

## Why hybrid?

Pre-RAG curation runs in two stages:

1. **Stage 2** - filter out junk, personal notes and strictly confidential documents before they can enter a RAG database.
2. **Stage 3** - inside clusters of near-duplicate revisions, decide which document is the canonical latest version.

Measured with a local 2B decider, Stage 2 works well while Stage 3 hits the model's capacity limit (revision causality without dates is hard). The cloud model handles both, but sending everything off-premises leaks confidential data and costs money.

So we split it: Stage 2 on-premises, Stage 3 escalated. Five arms, same 70-document corpus, 60 queries:

| Arm | RAG R@1 | Stale mixed in | Confidential/noise sent | Cloud calls |
| :--- | :---: | :---: | :---: | :---: |
| Local 2B (default) | 0.55 | 0.45 | 0 | 0 |
| Local 2B (symmetric) | **1.00** | **0.00** | 0 | 0 |
| Hybrid (always escalate) | 0.90 | 0.10 | **0** | 17 (-37%) |
| Hybrid (uncertain only) | 0.90 | 0.10 | **0** | **13 (-52%)** |
| Cloud only | 0.90 | 0.10 | 20 | 27 |

Two things worth noting:

- **Privacy isolation is exact** because stage-2 exclusion happens entirely on-premises.
- **Conditional escalation is the cheapest variant**: the 2B model's self-detected uncertainty already identifies most clusters that truly need the stronger model.

## The 2B weakness was mostly position bias

Enabling `symmetric_eval` (evaluate A-vs-B in both orders and average) lifted the local-only arm from 0.55 to 1.00 at $0 cost (27 wins, 0 losses, p = 1.5e-8). The small model's revision ordering was substantially an order-of-presentation artifact, not a capacity limit alone.

## Retracting a number is part of the job

The temperature correction T=2.5 initially looked like a +10pt improvement. With 40 documents the discordant pairs were 4-0, which can never reach significance (p = 0.125). Expanding to 60 ID documents gave **b=4, c=3, p = 1.0** and a +1.7pt delta - so the correction was retracted and T=1.0 kept. The paper records the retraction too.

## What v0.3.1 fixed (real bugs, not polish)

- Windows cp932 MCP crash on emoji output -> forced UTF-8 stdio.
- An agent bypassing the undo journal with manual `Move-Item` -> added `apply_triage_moves` and banned manual moves.
- Japanese queries returning nothing on small local models -> English/bilingual guidance.
- Missing input-token accounting, repeated wizard questions (pair_id matching), and friendlier empty-result errors.

## Usage

```powershell
# put it in .env (or pass CLI flags)
DECIDER_STAGE3_PROVIDER=gemini

sys1-curate --dir ./company_docs --stage3-provider gemini --stage3-escalation uncertain_only
```

The `curate_for_rag` MCP tool auto-detects `.env`; API keys are never passed as tool arguments.

---

- GitHub: https://github.com/RintaroMatsumoto/systemone-pathfinder
- Paper 2 (Zenodo, concept DOI): https://doi.org/10.5281/zenodo.25001970
