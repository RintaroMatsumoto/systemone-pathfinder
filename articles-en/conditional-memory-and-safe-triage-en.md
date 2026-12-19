---
title: "Don't Archive 'Remote on Fridays': Condition-Aware AI Memory & Plan-Bound MCP Triage (v0.9.0)"
tags: ai, mcp, llm, python
published: true
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

## TL;DR

- Readers on Zenn and dev.to pointed out two real flaws in my earlier posts: (1) similarity-plus-recency memory curation silently archives valid **conditional or temporary rules** ("Tokyo office on weekdays; remote on Fridays"), and (2) MCP file triage had **no single-use token** binding the preview to `apply_triage_moves`, leaving it open to destination substitution and shell bypasses.
- I reproduced both failures locally—they were 100% real—and fixed them in `systemone-pathfinder v0.9.0` (stdlib-only Python 3.10+, unified 20-tool MCP server, and Paper 7).
- On a blind, redesigned bilingual benchmark (1,000 entries across 9 strata), a free local 2B decision model cut false archives from **47.1% down to 0.0% (0/384)** and matched cloud System 2 (`gemini-3.8-flash`) on **384/384 final actions**—while honestly revealing two falsified hypotheses and a **41.1% human-review hold rate** trade-off.

---

## Two Sharp Critiques That Broke My Assumptions

Over the past few months I have been building `systemone-pathfinder`, a zero-dependency toolkit built around **System 1 decision models**—small models that return calibrated probabilities with **zero generated output tokens** instead of long prose.

After publishing articles on sleep-time agent memory and MCP server lessons, two readers hit weak spots I had missed:

1. **Memory critique (Zenn)**: *"If you cluster similar notes and archive everything except the newest one, won't you accidentally archive valid conditional rules like 'Tokyo office Mon–Thu, remote on Fridays' or temporary exceptions like 'Next week only, move the weekly sync to Thursday'?"*
2. **Execution-safety critique (dev.to)**: *"Forbidding `Move-Item` in a skill prompt is a soft guardrail—an agent with a shell can still bypass it. And without a single-use token tying `triage_files(apply=false)` to `apply_triage_moves`, an agent can silently substitute a different destination folder."*

I ran quick reproductions. **Both critiques broke `v0.8.0` immediately**:
- In memory curation, **4 out of 5** conditional coexistence pairs had a valid rule falsely archived, and boilerplate wording ("upper limit is ... yen") chained unrelated travel and hotel policies into one cluster.
- In MCP triage, passing an unpreviewed destination folder to `apply_triage_moves` executed cleanly without complaining.

Instead of patching over them with prompts, I split the two problems by what actually solves them:

| Problem | Right Mechanism | Mental Model |
| :--- | :--- | :--- |
| **Safe file triage execution** (dev.to) | **Deterministic MCP contract** (single-use token + SHA-256 fingerprint, 0 API calls) | A numbered, expiring moving quote checked at the door |
| **Revision vs. conditional coexistence** (Zenn) | **Local System 1 relation probes + calibrated safety brakes** | Ask whether two rules actually replace each other; if unsure, hold instead of archiving |

---

## Part 1: Plan-Bound Single-Use Tokens for Safe MCP Triage (`v0.8.1` → `v0.9.0`)

File moves should never rely on LLM goodwill. In `v0.8.1`/`v0.9.0`, the MCP workflow uses a deterministic contract with zero AI calls at apply time:

1. **Preview issues a signed single-use ticket (`plan_token`)**:
   - `triage_files(apply=false)` records canonical fingerprints for every file (`realpath`, SHA-256 of contents, byte size, `mtime_ns`, symlink state via `lstat`) and every candidate destination folder, then signs an HMAC-SHA256 token with a 128-bit nonce and 900-second default TTL.
2. **Apply fails closed on any discrepancy**:
   - Missing, tampered, expired, or replayed token → **rejected, 0 files moved**.
   - Substituted destination folder or sneak-in of an Open-Set rejected file → **rejected** (`PLAN_MISMATCH`).
   - File modified or symlink swapped between preview and apply → **rejected** (`TOCTOU_MODIFIED`).
   - User approves only a subset of previewed moves (or picks one of the previewed candidate folders for an ambiguous file) → **allowed**, and recorded in the 1-command Undo journal with `plan_hash`.
3. **Unpreviewed one-shot apply (`triage_files(apply=true)`) is disabled by default on MCP**:
   - It returns `UNPREVIEWED_APPLY_DISABLED` unless explicitly opted in via `SYS1_ALLOW_UNPREVIEWED_APPLY=1`.

### Honest Security Boundaries (No Overclaiming)

A token inside an MCP server is useful, **not magic**. Here is the exact line we document in both the skill and tool schemas:

- **Guaranteed by the MCP server**: Plan integrity, anti-substitution, anti-replay, pre-apply file/symlink TOCTOU detection, 0-API-call apply, and 1-command Undo.
- **NOT guaranteed by the MCP server alone**:
  - **Proof of human consent**: Because `plan_token` passes back through the agent's tool response, a misbehaving agent could call `apply_triage_moves` without asking the user. Stopping self-approval belongs to the **host UI / MCP Elicitation layer**.
  - **Blocking raw shell commands (`mv` / `Move-Item`)**: Preventing an agent from ignoring MCP altogether requires **OS-level permissions or workspace snapshots**, not tool descriptions.

---

## Part 2: Condition-Aware Sleep-Time Memory (`v0.9.0` & Paper 7)

Why did `v0.8.0` archive "Tokyo office on weekdays" when "Remote on Fridays" arrived? Three bugs worked together:

1. **Durability bias at Stage 2**: The filter prompt asked for "durable facts," so temporary exceptions ("Thursday next week only") were dropped before Stage 3 even saw them.
2. **Single-linkage chaining**: Transitive Union-Find merged unrelated policies that shared boilerplate phrasing.
3. **Winner-takes-all Stage 3**: Any two notes in the same cluster forced the older one into `archive`.

### The Fix: 4 Relations + Two-Layer Safety Brakes

In `v0.9.0`, `curate_memory` classifies candidate pairs into **four explicit relations**:

| Relation | Example | Desired Action |
| :--- | :--- | :--- |
| `supersedes` | "Hotel cap is 8,000 yen (v1)" → "12,000 yen (v2)" | Archive old version (`superseded_by` link) |
| `coexists_conditional` | "Tokyo office Mon–Thu" + "Remote on Fridays" | **Keep both** |
| `temporary_override` | "Weekly sync is Monday" + "Thursday next week only" | **Keep both** (override active during window; default auto-restores after expiration via `as_of`) |
| `unrelated_or_additive` | "Password ≥ 12 chars" + "Password rotates every 90 days" | **Keep both** |

The pipeline adds three safeguards:
- **Anchor-guarded complete-linkage clustering**: Only groups notes that share non-boilerplate content anchors and satisfy all-pairs similarity (no transitive chaining).
- **Bidirectional System 1 relation probes**: Queries a local 2B System 1 model in both `(A, B)` and `(B, A)` orders to cancel position bias—with **zero generated text tokens**.
- **Asymmetric Conformal Selective Archiving + 50% Safety Floor**:
  - **Brake 1 (Calibration Gate)**: Uses split Conformal Risk Control on labeled calibration examples (at least 19 records for α = 0.05) to bound the marginal false-archive rate (`FAR <= alpha`). If uncalibrated (L0), missing calibration, or fingerprint mismatch, it **fails closed**: zero automatic archives—everything goes to safe hold-review.
  - **Brake 2 (Monotone Safety Floor `max_archive_risk = 0.50`)**: Even if the calibrated threshold loosens past 0.50 on sparse calibration data, we clamp `effective_lambda = min(lambda, 0.50)`. A note is never auto-archived when supersession probability is below 50%. Because clamping only shrinks the archive region, the finite-sample `FAR <= alpha` guarantee is mathematically preserved.

### Plain-Language UX (No Conformal Jargon Shown to End Users)

End users don't want to read about Conformal thresholds. Both CLI and MCP default to `dry_run=true` and report four plain categories:

- ✅ **Adopted as latest**
- 🗄️ **Archived as superseded**
- 🤝 **Kept both (different conditions / temporary exception)**
- ⚠️ **Held safely for review (not deleted)**

---

## Part 3: Throwing Out an Easy Benchmark (`v1`) and Running a Blind Redo (`v2`)

Here is the part I am most glad we caught before publishing.

Our first synthetic benchmark (`v1`) looked great on paper—1.6% FAR, 91% stale recovery, 97% QA accuracy on a local 2B model. Then an audit found **three fatal flaws in the synthetic data itself**:
1. Fake entity codes (`ent01`) gave away topic boundaries lexically.
2. Some English templates had broken phrasing (`at 1 time`).
3. Every temporary exception pre-populated `override_of` metadata, letting deterministic guards bypass the System 1 text probe.

So we **quarantined `v1`** (`docs/41`–`42`), redesigned a clean bilingual dataset (`v2`: 1,000 natural business notes across 9 strata, 840 QA items, coarse `topic = org_unit` shared identically across all arms, zero fake codes, separate text-only vs. structured temporary overrides, 0/5,581 overlap with prior corpora), preregistered Rev.2 (`docs/40`), froze Dev/Cal settings, and ran a **blind single-pass Test** (`U_rel = 384`, `U_stale = 48`, `Q_test = 336`).

### Blind `v2` Results (All 6 Arms, Including Negative Results)

| Condition | False Archive Rate (lower is better) | Stale Archive Coverage | Hold-Review Rate | Cond/Temp QA (ITT) | Curation Cost |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **P7-local (Local 2B, Proposed)** | **0/384 (0.0%)** | 25/48 (52.1%) | 158/384 (41.1%) | **207/248 (83.5%)** * | **$0.0000** |
| B1a (v0.8.0 metadata) | 181/384 (47.1%) | 13/48 (27.1%) | 0.0% | 78/248 (31.5%) | $0.0000 |
| B1b (v0.8.0 content) | 181/384 (47.1%) | 13/48 (27.1%) | 0.0% | 77/248 (31.0%) | $0.0000 |
| B2 (Frozen lexical markers) | 85/384 (22.1%) | 25/48 (52.1%) | 0.0% | 182/248 (73.4%) | $0.0000 |
| B3 (Dense `gemini-embedding-2`) | 81/384 (21.1%) | 21/48 (43.8%) | 0.0% | 165/248 (66.5%) | $0.0018 |
| B4 (Cloud System 2 `gemini-3.8-flash`) | **0/384 (0.0%)** | 25/48 (52.1%) | 20/384 (5.2%) | **248/248 (100.0%)** | $0.1727 |

*\* During P7-local QA evaluation only, transient Vertex `gemini-3.5-flash-lite` HTTP 429 errors failed 45/336 items. Under preregistered intention-to-treat (ITT) rules, all 45 API failures were scored incorrect with no re-run or exclusion. Non-error P7-local QA accuracy was 291/291 (100.0%).*

### What Worked

1. **Zero false archives across all 9 strata (0/384)** — statistically significant against B1a, B2, and B3 (all Holm-adjusted `p < 1e-8`). On implicit coexistence without cue words (different roles, environments, or targets), lexical rules and dense embeddings falsely archived 47.5%–57.5%, while P7-local stayed at **0/120**.
2. **The 50% safety floor blocked 14/14 genuine false archives with zero stale loss**: Every single entry caught by `safety_floor_exceeded` (14 items) was `still_valid=True`. It cut FAR from 3.65% to 0.00% without losing a single stale archive.
3. **Exact 384/384 action identity with cloud System 2 (B4)**: Entry-by-entry comparison of `keep / archive / exclude` across all 384 test entries showed **0 differences** between free local 2B (`$0`) and cloud `gemini-3.8-flash` (`$0.1727`).

### What Failed (Honest Negative Results)

Two preregistered hypotheses were **falsified**:

1. **P2' failed (Archive Coverage 52.1% < 70% target)**: Notice B2 and B4 *also* got 25/48. Why? Stage 2 processes 10 notes per batch; when an old revision sat next to its newer replacement in the same batch, Stage 2 pre-excluded **22/48** old revisions (`exclude`) before Stage 3 ran (0/336 still-valid notes were excluded). Total stale removal (`archive + exclude`) was **47/48 (97.9%)**, and Stage 3 recovered **25/26 (96.2%)** of stale notes that reached it—but Stage 2 `exclude` drops `superseded_by` audit links. That is a real architectural defect to fix next.
2. **P3'(b) failed (System 2 QA non-inferiority)**: Under strict ITT scoring with the 45 QA HTTP 429 failures, P7-local did not meet the `-5 pt` non-inferiority margin against B4, and did not Pareto-dominate B4.
3. **The real operational trade-off is review load (41.1% vs. 5.2%)**: Getting 0% FAR from a free local 2B model routed 158/384 entries to `hold_review`, versus 20/384 for cloud System 2. A clear next step is a hybrid gate that escalates *only* uncertain pairs to System 2.

> **Scope of the guarantee**: Conformal Risk Control guarantees only marginal `FAR <= alpha` under exchangeability between calibration and test items—not per-stratum safety, not post-shift safety, and never "100% safe."

---

## Try `v0.9.0` Right Now (Zero External Dependencies)

```bash
pip install systemone-pathfinder

# 1. Dry-run conditional memory preview (L0 uncalibrated fails closed to safe hold-review)
sys1-memory curate --dir ./agent_memory --store ./memory_store --out-manifest ./manifest.json

# 2. Apply with a calibration file, and undo in 1 command if needed
sys1-memory curate --dir ./agent_memory --calibration ./calibration.json --store ./memory_store --apply
sys1-memory undo --store ./memory_store

# 3. Unified 20-tool MCP server (plan-bound triage + conditional memory + multimodal gatekeeper)
sys1 mcp --profiles all
```

---

## Closing

External critique turned two blind spots into concrete, testable guarantees—and auditing our own synthetic benchmark kept us from publishing inflated numbers.

Next up: fixing Stage 2's stale pre-exclusion so provenance links stay intact, testing selective System 2 escalation only on the 41% held pairs, and building workspace-snapshot Undo for shell-independent safety.

If you spot another edge case or attack vector, drop a comment—I'll reproduce it and fix it in the next release.

- **GitHub (MIT License, `v0.9.0`)**: https://github.com/RintaroMatsumoto/systemone-pathfinder
- **Paper 7 Preprint (Zenodo DOI)**: https://doi.org/10.5281/zenodo.25409766 (v1.0: https://doi.org/10.5281/zenodo.25409767)
- **Full Blind `v2` Benchmark Report**: https://github.com/RintaroMatsumoto/systemone-pathfinder/blob/main/docs/43_paper7_v2_benchmark_report.md
