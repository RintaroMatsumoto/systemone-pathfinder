# System 1 Pathfinder (`v0.9.0`)

<!-- mcp-name: io.github.RintaroMatsumoto/systemone-pathfinder -->

[![CI](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml/badge.svg)](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24972909.svg)](https://doi.org/10.5281/zenodo.24972909)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25001970.svg)](https://doi.org/10.5281/zenodo.25001970)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25267409.svg)](https://doi.org/10.5281/zenodo.25267409)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25314795.svg)](https://doi.org/10.5281/zenodo.25314795)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25317402.svg)](https://doi.org/10.5281/zenodo.25317402)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25331938.svg)](https://doi.org/10.5281/zenodo.25331938)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25409766.svg)](https://doi.org/10.5281/zenodo.25409766)
[![Glama MCP Server](https://glama.ai/mcp/servers/RintaroMatsumoto/systemone-pathfinder/badges/score.svg)](https://glama.ai/mcp/servers/RintaroMatsumoto/systemone-pathfinder)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Zero-dependency Python library, friendly CLI (`sys1`, `sys1-find`, `sys1-sort`, `sys1-triage`, `sys1-curate`, `sys1-memory`, `sys1-gate`), 4 harmonized Agent Skills, and a unified 20-tool MCP stdio gateway (`sys1 mcp`) for local & cloud native System 1 decision models (`Strands Decider v2`, `Jev`, `Laya`, Google `gemini-decision-1` / `gemini-decision-2`, `gpt-6-luna-decision`).**

> [日本語 README](README_ja.md) | [日本語マニュアル・用語解説](docs/USER_MANUAL_ja.md) | [User Manual (EN)](docs/USER_MANUAL_en.md) | [Paper 1 (LaTeX)](paper/main.tex) | [Paper 2 (LaTeX)](paper/paper2_sort_filing_prerag.tex) | [Paper 3 (LaTeX)](paper/paper3_sleep_memory.tex) | [Paper 4 (LaTeX)](paper/paper4_multimodal_gatekeeper.tex) | [Paper 5 (LaTeX)](paper/paper5_visual_search_prerag.tex) | [Paper 6 (LaTeX)](paper/paper6_multimodal_sleep_memory.tex) | [Paper 7 (LaTeX)](paper/paper7_conditional_memory.tex) | [Blog Articles (EN)](articles-en/)

---

## What It Does — Zero Indexes, Zero Rules, Zero External Dependencies

Instead of asking a slow generative LLM (System 2) to write text, System 1 decision models return **calibrated probabilities with 0 output tokens**. `systemone-pathfinder v0.9.0` embeds those probabilities inside classical algorithms across the full document, multimodal sleep-time memory, multimodal approval (with natural-language onboarding & closed-loop calibration), and visual document search/filing/Pre-RAG lifecycle—with 4-quadrant (Decider × Caller LLM) capability routing, uniform dry-run-by-default + Undo safety across all 20 MCP tools, and a **plan-bound single-use token contract** (`triage_files` preview → `apply_triage_moves`) for safe file triage:

```mermaid
flowchart LR
    A["Document pile"] --> B["Stage 0: blank & exact duplicates"]
    B --> C["Stage 2: confidential / noise gate (local System 1)"]
    C --> D["Unsupervised revision clustering"]
    D --> E["Stage 3: canonical latest version (HodgeRank + SPRT)"]
    E --> F["Clean RAG manifest"]
    E -. "only when needed" .-> G["Upper-tier model (optional)"]
```

| Capability | CLI / MCP Tools | Highlights (Revalidated Live Benchmarks) |
| :--- | :--- | :--- |
| **1. Vectorless Tree Search & Git Bisect** | `sys1-find tree` / `bisect`<br>MCP: `search_tree`, `bisect_history` | **97.1% R@1** (100% semantic) on 505 files with 0\,ms index build; Beta-SPRT cuts negative API calls by **90.8%**; `transition` bisect hits **100%** exact match. |
| **2. Content-Based Decision Sorting** | `sys1-sort` (`--wizard`)<br>MCP: `sort_documents`, `suggest_criterion_questions` | Sorts date-free, messy-titled documents by body causality via Multi-Pivot + HodgeRank ($\tau = \mathbf{0.589}$ across 10 seeds vs `Extract-then-Sort` $0.229$ and LLM pairwise $0.447$, $p = 0.0059$, 0 output tokens). Interactive A-vs-B wizard identifies implicit criteria in $\le 3$ questions (**20/20 = 100%**). |
| **3. Safe Open-Set File Triage + Undo** | `sys1-triage` / `sys1-find undo`<br>MCP: `triage_files`, `apply_triage_moves`, `undo_triage` | Two-layer routing + absolute `noul`/SPRT achieves **95.0% ID accuracy** with **0.0% OOD misfiling** (vs 55% TF-IDF / 90% Embedding, $p = 7.63\times 10^{-6}$). **Dry-run preview by default** + 1-command rollback via `.sys1_undo_log.json`. **v0.8.1 plan-bound token**: `triage_files(apply=false)` returns `plan_token` / `plan_hash` / `plan_expires_at_utc`; `apply_triage_moves(moves, plan_token=...)` enforces subset-only apply, ambiguous candidates restricted to previewed folders, single-use replay protection, and pre-apply `realpath`/SHA-256/`mtime_ns`/symlink TOCTOU checks. `triage_files(apply=true)` is disabled by default (`UNPREVIEWED_APPLY_DISABLED`; opt-in only via `SYS1_ALLOW_UNPREVIEWED_APPLY=1`). The contract guarantees **Plan Integrity / anti-substitution / anti-replay / file-TOCTOU / 0-call apply + Undo**, NOT cryptographic human consent (host MCP Elicitation/approval UI) and NOT physical blocking of shell bypasses (OS permissions or workspace snapshots). |
| **4. Zero-Manifest Pre-RAG Curation** | `sys1-curate`<br>MCP: `curate_for_rag` | Non-destructive pre-ingestion cleaning: filters junk/confidential files, clusters revisions without metadata, and isolates the canonical latest version. Cuts stale RAG poisoning **65% $\to$ 5%**, boosts latest R@1 **35% $\to$ 95%** ($p = 2.84\times 10^{-10}$), shrinks DB size by **71.4%**, and cuts net embedding time by **74.8%**. |
| **5. Conditional Sleep-Time Memory Curation (v0.9.0)** | `sys1-memory`<br>MCP: `curate_memory`, `memory_manifest`, `undo_memory`, `purge_memory` | Offline, reversible agent-memory hygiene with v0.9.0 conditional coexistence / temporary-override relation probes, calibrated asymmetric Conformal Selective Archiving (L0 fail-closed hold-review; 4-category plain-language UX), and explicit deletion semantics (`derived_from` DAG). Preserves **0.882** latest evidence on LongMemEval (vs **0.412** cloud-only) and up to **0.980** on MemoryAgentBench (`sh_6k`), with **0 confidential cloud leaks** via local 2B screening. Includes multimodal screenshot/PDF memory (`include_media="auto"\|"true"\|"false"`), uniform `dry_run=true` preview safety even when `store_dir`/`--store` is passed, robust `transition` bisect (`reprobe_votes`, `symmetric_confirm`), and irreversible DAG `purge_memory` (dry-run default). |
| **6. Calibrated Multimodal Gatekeeper (v0.8.0)** | `sys1-gate`<br>MCP: `gate_init_bundle`, `gate_evaluate`, `gate_calibrate`, `gate_teach`, `gate_trust_report`, `gate_undo` | Four-layer multimodal approval gatekeeper (PNG/JPG/WEBP/PDF/audio/video with auto extension inference) featuring instant L0 ad-hoc checks (`criteria=[...]`), natural-language bundle init (`gate_init_bundle`), closed-loop Conformal calibration & L2 promotion (`gate_calibrate`), Trust Certificates, three-layer privacy boundary (fail-closed), and Beta-SPRT automatic demotion cutting post-drift false approvals **80 $\to$ 28** (Holm $p = 1.8\times 10^{-15}$). |
| **7. Native Visual Document Search, Filing & Pre-RAG (v0.8.0)** | CLI (`--include-media auto`) & MCP (`include_media="auto"`): `search_tree`, `sort_documents`, `triage_files`, `curate_for_rag` | Modality-First visual leaf search (auto leaf-only visual SPRT), Open-Set visual filing (auto Paper 5 v1.1 calibrated `0.95/0.05` visual thresholds), and visual revision curation (PNG ≥512 px / PDF direct) on `gemini-decision-2`; text-only deciders safely fall back with `skipped_media` / `skipped_low_resolution` reports (see `docs/30b_paper5_v11_benchmark_report.md`). |

---

## Install & Quickstart (Python 3.10+ stdlib only)

```bash
# from PyPI (published as `systemone-pathfinder`)
pip install systemone-pathfinder
cp .env.example .env

# ... or run it without installing (uv / pipx)
uvx --from systemone-pathfinder sys1-find health --provider mock
pipx run --spec systemone-pathfinder sys1-find health --provider mock

# 1. Diagnose capabilities, 4-quadrant routing & connectivity (offline --provider mock works immediately)
sys1 doctor --provider mock --caller-modalities text,image,pdf
sys1-find health --provider mock

# 2. RAG-less directory search & natural-language git bisect
sys1-find tree --provider mock --root "." --query "Beta-density SPRT"
sys1-find bisect --provider mock --git-log --repo "." --mode transition --query "Beta SPRT"

# 3. Content-based sort (add --wizard for a 2-3 question A-vs-B preference helper)
sys1-sort --dir ./docs --criterion "From prerequisite basics to advanced topics" --provider mock

# 4. Safe Open-Set folder triage (Dry-run preview by default; --apply to move; undo to restore)
sys1-triage --inbox ./downloads --target ./workspace --provider mock
sys1-find undo

# MCP: preview with triage_files(apply=false), show plan_token/plan_hash to the user,
# then apply only approved moves via apply_triage_moves(moves, plan_token=...).
# triage_files(apply=true) is disabled by default (set SYS1_ALLOW_UNPREVIEWED_APPLY=1 to opt in).

# 5. Pre-RAG Curation (non-destructive manifest for clean Vector DB ingestion)
sys1-curate --dir ./docs --recursive --out-manifest ./rag_manifest.json --provider mock

# 6. Sleep-Time Memory Curation & Calibrated Multimodal Gatekeeper (Dry-run by default + Undo)
sys1-memory curate --dir ./memory --policy-mode conditional_v090 --out-manifest ./manifest.json
# Optional calibrated L1 archive gate (omit calibration for fail-closed L0 preview):
sys1-memory curate --dir ./memory --calibration ./calibration.json --out-manifest ./manifest.json
sys1-gate evaluate --criteria "Receipt shows date and amount" --attach ./receipt.jpg --text "Expense claim" --live
sys1-gate init --id expense_v1 --criteria "Receipt shows date and amount" --out ./bundle.json --apply
sys1 mcp --profiles all
```

### Multi-Provider Configuration (`.env` or `--provider`)

| `DECIDER_PROVIDER` | Backends | Modalities (auto-detected via `capabilities.py`) | Dependencies |
| :--- | :--- | :--- | :--- |
| `systemone` *(default)* | Local `Strands Decider v2` / `Laya`, Cloud `Jev` / OpenCode Go (`gemini-decision-2`, `gpt-6-luna-decision`) | `text` (local 2B) / `text,image,pdf,audio` (Decision 2 / Luna) | stdlib only |
| `gemini` | Google Gemini Decisions API (`v1beta/decisions`, `gemini-decision-1/2`) | `text` (v1) / `text,image,pdf,audio` (v2) | stdlib only |
| `mock` | Offline deterministic mock for CI & testing | `text,image,pdf,audio` | stdlib only |

### Unified MCP Gateway (20 Tools via `sys1 mcp`)

Register **one** MCP server (`sys1 mcp`) in Claude Code, Cursor, OpenCode, or Antigravity to unlock `sys1_capabilities` (4-quadrant discovery) plus all `core` (9), `memory` (4), and `gate` (6) tools—every tool carries full TDQS 6-dimension descriptions, `annotations`, and friendly `ux_summary` output, and startup `--provider`/`--model` flags propagate cleanly across all domains. Pass `--profiles core,gate` to keep your tool budget lean. Legacy individual servers (`sys1-find mcp`, `sys1-memory mcp`, `sys1-gate mcp`) remain 100% supported:

```json
{
  "mcpServers": {
    "systemone": {
      "command": "sys1",
      "args": ["mcp", "--profiles", "all", "--caller-modalities", "text,image,pdf"],
      "env": {
        "DECIDER_PROVIDER": "gemini",
        "DECIDER_MODEL": "gemini-decision-2",
        "GEMINI_API_KEY": "your-api-key"
      }
    }
  }
}
```

No global install? Use `uvx` instead of `sys1`:

```json
"command": "uvx",
"args": ["--from", "systemone-pathfinder", "sys1", "mcp", "--profiles", "all"]
```

### Agent Skills Included (`.agents/skills/`)
- `ragless-tree-search`: Guidelines for zero-index tree search & commit bisect.
- `decision-organizer`: Friendly UX guidelines for A-vs-B sorting, Dry-run/Undo triage, and Pre-RAG curation.
- `memory-hygiene`: Offline, auditable sleep-time memory curation, multimodal screenshot/PDF memory, and DAG purge with dry-run/undo (`sys1-memory`).
- `decision-gatekeeper`: Multimodal approval gatekeeper with Conformal FAR control, Trust Certificates, and reversible teaching (`sys1-gate`).

### Conditional Memory Curation: Plain-Language Example & Honest Limits (v0.9.0)

- **User**: "Please tidy up my accumulated memories." The agent first checks `sys1_capabilities`, then runs `curate_memory(directory=..., dry_run=true)` and reports four plain categories: **latest version adopted / old version archived / both kept because conditions differ / held safely for review**.
- **If uncalibrated**: the agent says auto-archiving is not active yet, nothing was deleted, everything is kept and held for review, and explains how many confirmation records are still needed (e.g. currently n / 19 required for alpha=0.05). It never silently switches to `legacy_v080`.
- **If calibrated**: the agent reviews held items with the user before applying (`dry_run=false` / `--apply`) and explains 1-command Undo (`undo_memory` / `sys1-memory undo`).
- **Honest limits**: the guarantee is a marginal false-archive rate <= alpha assuming exchangeability between calibration and evaluation units; it is not per-condition/per-category safety, not post-shift safety, and not "100% safe". Even when calibrated, the default monotone safety floor `max_archive_risk=0.50` (effective threshold `min(lambda, 0.50)`) blocks auto-archiving below 50% supersession probability (`hold_reason="safety_floor_exceeded"`) while preserving `FAR <= alpha`. `hold_review` does not replace human review. Zero confidential cloud egress requires a local-only decider (`decider.local_only == true`); with cloud models, protection depends on separate local guards. Missing calibration, fewer than `n_min(alpha)` samples (19 at alpha=0.05), fingerprint mismatch, or an inadmissible threshold all fail closed to keep + needs-review with zero automatic archives. Details: [docs/USER_MANUAL_en.md](docs/USER_MANUAL_en.md), [SKILL.md](.agents/skills/memory-hygiene/SKILL.md), and [docs/39_paper7_conditional_memory_spec.md](docs/39_paper7_conditional_memory_spec.md).

---

## Core Modules & Research Papers

- **Libraries**: `src/systemone_pathfinder/` (retrieval, SPRT, sorting, filing, Pre-RAG, multimodal `ContentPart` clients), `src/systemone_memory/` (bitemporal store, sleep curation, deletion DAG), `src/systemone_gate/` (Conformal risk control, maturity L0–L3, SPRT drift monitor, 4-layer gatekeeper, CLI/MCP).
- **Paper 1 (Retrieval & SPRT)**: [paper/main.tex](paper/main.tex) | [DOI: 10.5281/zenodo.24972909](https://doi.org/10.5281/zenodo.24972909) | [Benchmark Report](docs/04_benchmark_report.md)
- **Paper 2 (Sort, Open-Set Filing, Elicitation & Pre-RAG)**: [paper/paper2_sort_filing_prerag.tex](paper/paper2_sort_filing_prerag.tex) | [Concept DOI: 10.5281/zenodo.25001970](https://doi.org/10.5281/zenodo.25001970) | [Revalidated Report](docs/11_phase5_6_benchmark_report.md)
- **Paper 3 (Sleep-Time Memory Curation)**: [paper/paper3_sleep_memory.tex](paper/paper3_sleep_memory.tex) | [Concept DOI: 10.5281/zenodo.25267409](https://doi.org/10.5281/zenodo.25267409) | [LongMemEval](docs/21_longmemeval_condition_comparison.md) | [MemoryAgentBench](docs/20_memoryagentbench_report.md)
- **Paper 4 (Calibrated Multimodal Decision Gatekeeper)**: [paper/paper4_multimodal_gatekeeper.tex](paper/paper4_multimodal_gatekeeper.tex) | [PDF](paper/paper4_multimodal_gatekeeper.pdf) | [Concept DOI: 10.5281/zenodo.25314795](https://doi.org/10.5281/zenodo.25314795) ([v1.0: 25314796](https://doi.org/10.5281/zenodo.25314796)) | [Benchmark Report](docs/25_paper4_benchmark_report.md)
- **Paper 5 (Vectorless Visual Document Search, Open-Set Visual Filing & Multimodal Pre-RAG Curation)**: [paper/paper5_visual_search_prerag.tex](paper/paper5_visual_search_prerag.tex) | [PDF](paper/paper5_visual_search_prerag.pdf) | [Concept DOI: 10.5281/zenodo.25317402](https://doi.org/10.5281/zenodo.25317402) ([v1.1: 25331879](https://doi.org/10.5281/zenodo.25331879)) | [v1.0 Report](docs/30_paper5_benchmark_report.md) | [v1.1 Report](docs/30b_paper5_v11_benchmark_report.md)
- **Paper 6 (Multimodal Sleep-Time Memory Curation for Computer-Use Agents and Video Streams, v0.7.0)**: [paper/paper6_multimodal_sleep_memory.tex](paper/paper6_multimodal_sleep_memory.tex) | [PDF](paper/paper6_multimodal_sleep_memory.pdf) | [Concept DOI: 10.5281/zenodo.25331938](https://doi.org/10.5281/zenodo.25331938) ([v1.0: 25331939](https://doi.org/10.5281/zenodo.25331939)) | [Benchmark Report](docs/35_paper6_benchmark_report.md)
- **Paper 7 (Condition-Aware Sleep-Time Memory Curation & Asymmetric Conformal Selective Archiving, v0.9.0)**: [paper/paper7_conditional_memory.tex](paper/paper7_conditional_memory.tex) | [PDF](paper/paper7_conditional_memory.pdf) | [Concept DOI: 10.5281/zenodo.25409766](https://doi.org/10.5281/zenodo.25409766) ([v1.0: 25409767](https://doi.org/10.5281/zenodo.25409767)) | [Blind Rev.2 v2 Report](docs/43_paper7_v2_benchmark_report.md) | [Spec](docs/39_paper7_conditional_memory_spec.md) | [Preregistration](docs/40_paper7_eval_prereg.md) (quarantined v1 audit logs: [docs/41](docs/41_paper7_benchmark_report.md) / [docs/42](docs/42_paper7_primary_local_report.md)) | [Article (EN)](articles-en/conditional-memory-and-safe-triage-en.md)
- **Unified UX / Capability Spec (v0.5.0)**: [docs/26_unified_ux_mcp_skills_spec.md](docs/26_unified_ux_mcp_skills_spec.md)
- **Test Suite**: Run all 344 stdlib unit tests via `py -m unittest discover -s experiments -p "test_*.py"` and `py -m pytest -q`.
