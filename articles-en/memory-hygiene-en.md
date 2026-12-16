---
title: "Append-Only Agent Memory Dropped QA to 26%: What Worked and What Broke in Sleep-Time Memory Curation"
tags: ai, llm, agents, python
published: true
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

This post documents an offline, non-destructive curation pipeline for long-running agent memory, along with the failure boundaries we measured on LongMemEval, MemoryAgentBench, and a reversed-arrival import test.

## Why append-only agent memory breaks

As an agent accumulates facts, preferences, and decisions across sessions, keeping everything creates three concrete problems:

- Outdated and updated versions of the same fact stay active together, and readers pick stale values.
- Confidential records or personal notes leak to external APIs and can no longer be deleted once sent.
- Summarization erases provenance, making deletion requests impossible to enforce reliably.

On MemoryAgentBench (Conflict Resolution, `sh_6k`, 50 questions), append-only memory kept 100% of facts yet achieved only **26.0%** end-to-end QA accuracy because stale facts misled the answering model. Archiving superseded revisions while preserving arrival order raised QA to **100.0%** at 34.9% index reduction. The real job of memory curation is isolating a single canonical current version, not just saving tokens.

## Sleep-time memory curation (`systemone-memory`)

Instead of calling an autoregressive LLM on every write, we run an offline pass using a zero-output-token calibrated System 1 decision model (`strands-decider-e2b`, local 2B, standard library only) that emits a reversible manifest rather than mutating memory in place:

1. **Stage 0 (0 ms, deterministic)**: drop blanks and SHA-256 exact duplicates.
2. **Stage 2 (local decider, 0 cloud leaks)**: filter noise, small talk, and confidential entries locally.
3. **Clustering**: group revision candidates by body text similarity (keeping raw text separate from temporal headers) and flag low-similarity same-topic pairs as implicit contradiction candidates.
4. **Stage 3 (canonical latest version)**: rank each revision cluster and mark older versions as `archive` (`superseded_by`).
5. **Manifest, Undo, and deletion semantics**: dry-run by default; applying a manifest writes an undo journal, while physical deletion propagates along the `derived_from` DAG to derived summaries.

## What the benchmarks actually showed

### 1. Synthetic hard corpus (8 topics, confidential/noise entries, 6 implicit contradiction pairs)

- Local 2B, Qwen3.5-4B (thinking off), and explicit rules all reached 1.0 on revision resolution.
- Local 2B kept **0 confidential entries** and only 2 noise items in **13.0 s** at $0, versus 34.3 s (3 noise) for Qwen3.5-4B and 6 noise for rules.
- Honest failure: on direct implicit-contradiction checks (e.g., moving to Osaka next month vs. commuting daily to Tokyo), the local 2B model confirmed only **1 of 6** pairs.

### 2. LongMemEval (68 held-out questions): cloud escalation hurt without timestamps

We calibrated the Stage 2 keep threshold (0.40) on 10 dev questions and evaluated all arms on the remaining 68 `knowledge-update` questions:

| Condition (68 questions, threshold 0.40) | Latest kept [95% CI] | Reduction | QA (strict / -UNK) | Calls/q |
| :--- | ---: | ---: | ---: | ---: |
| Rules (LEDGER-style) | 1.000 [0.95, 1.00] | 0.500 | 0.529 | 2.00 |
| Local 2B (`content_only`) | 0.706 [0.58, 0.81] | 0.537 | 0.397 | 1.47 |
| Hybrid `uncertain_only` (`content_only`) | 0.574 [0.45, 0.69] | 0.537 | 0.324 | 1.91 |
| Cloud only (`content_only`) | 0.412 [0.29, 0.54] | 0.603 | 0.294 | 1.37 |
| Local 2B + temporal (`prompt` / `prompt_prior`) | **0.882 [0.78, 0.95]** | 0.537 | **0.456** | 1.47 |
| Local 2B + temporal (`metadata_only`) | **0.882 [0.78, 0.95]** | 0.537 | **0.456** | **1.00** |

Escalating uncertain Stage 3 clusters from local 2B to a stronger cloud decider did not improve accuracy; it **significantly lowered** latest-evidence retention from 0.706 to 0.574 (McNemar p = 0.035), and cloud-only fell to 0.412 (p = 3.6e-5). Chat bodies rarely repeat dates, so a stronger model simply guesses recency more aggressively and more often wrongly.

Passing recorded timestamps (`valid_from`) and arrival sequence into Stage 3 fixed every Stage 3 ordering error: latest retention jumped from **0.706 to 0.882** (12 wins, 0 losses, p = 4.9e-4). All three temporal modes produced the exact same kept-memory set across all 68 questions, and `metadata_only` did it with zero Stage 3 calls (1.00 call/question). Under the tightened QA judge (zero `UNKNOWN` false positives), end-to-end QA reached **0.456**, significantly beating cloud-only (0.294, p = 0.019) and hybrid escalation (0.324, p = 0.022). The remaining 8/68 misses were all Stage 2 false rejections.

### 3. MemoryAgentBench 6k: separating Stage 2 over-rejection from Stage 3 ordering

On `sh_6k` (455 undated facts), adding arrival order to local 2B at the default threshold (0.55) only moved latest retention from 0.530 to 0.560. Per-question inspection revealed why: **43 of 100 latest-evidence facts were excluded in Stage 2** (72/455 dropped overall), whereas cloud Gemini dropped zero facts in Stage 2 and failed purely in Stage 3 (0.520). Disabling the uncalibrated Stage 2 gate (`keep_threshold=0.0`) with temporal ordering lifted local 2B to **0.980** on `sh_6k` (and **0.950** on `mh_6k`), matching the rule baseline on all **296/296** kept facts.

### 4. Failure boundary: reversed-arrival legacy imports

If `metadata_only` matches `prompt` on append-only streams at zero Stage 3 cost, when do we still need a semantic comparator? We ingested 8 explicitly versioned topics (`v1..v3`) in **reversed arrival order** (`v3 -> v2 -> v1`, simulating migrated archives with corrupted timestamps):

| Stage 3 mode (reversed arrival, 8 topics) | Local 2B (`sym=False`) | Local 2B (`sym=True`) |
| :--- | ---: | ---: |
| `content_only` | 3/8 (37.5%) | **8/8 (100.0%)** |
| `prompt` (with arrival headers) | 2/8 (25.0%) | 2/8 (25.0%) |
| `prompt_prior` / `metadata_only` | 0/8 (0.0%) | 0/8 (0.0%) |

The 2B decider could not follow the hierarchical instruction to prefer in-text version numbers over `[Arrival #N]`: once arrival headers were shown, accuracy collapsed to 2/8. Removing arrival headers (`content_only`) and cancelling position bias via two-way symmetric evaluation (`symmetric_eval=True`) recovered **8/8 (100%)**.

That yields a clean operational rule:

- **Trusted append-only streams** (chat logs, fact feeds): `--temporal-mode metadata_only` (zero Stage 3 calls) or `prompt`.
- **Migrated / out-of-order archives** (unreliable timestamps, explicit in-text dates/versions): `--temporal-mode content_only` with symmetric evaluation.

## Minimal usage

```bash
# Inspect without modifying source files
sys1-memory curate --dir ./memory --temporal-mode metadata_only --out-manifest ./manifest.json
sys1-memory manifest --path ./manifest.json

# Apply to a memory store (reversible) and undo
sys1-memory curate --dir ./memory --store ./memory_store --temporal-mode metadata_only
sys1-memory undo --store ./memory_store

# Run the 3-tool MCP server (curate_memory, memory_manifest, undo_memory)
sys1-memory mcp
```

## Links

- GitHub (code, all raw JSON results, reproduction steps): https://github.com/RintaroMatsumoto/systemone-pathfinder
- Paper 3 preprint (Zenodo DOI): https://doi.org/10.5281/zenodo.25267410 (concept DOI: https://doi.org/10.5281/zenodo.25267409)
- Related preprint (Paper 2, Zenodo concept DOI): https://doi.org/10.5281/zenodo.25001970
