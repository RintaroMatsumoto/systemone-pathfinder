# System 1 Pathfinder (`v0.10.1`)

<!-- mcp-name: io.github.RintaroMatsumoto/systemone-pathfinder -->

[![CI](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml/badge.svg)](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24972909.svg)](https://doi.org/10.5281/zenodo.24972909)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25001970.svg)](https://doi.org/10.5281/zenodo.25001970)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25267409.svg)](https://doi.org/10.5281/zenodo.25267409)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25314795.svg)](https://doi.org/10.5281/zenodo.25314795)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25317402.svg)](https://doi.org/10.5281/zenodo.25317402)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25331938.svg)](https://doi.org/10.5281/zenodo.25331938)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25409766.svg)](https://doi.org/10.5281/zenodo.25409766)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25439386.svg)](https://doi.org/10.5281/zenodo.25439386)
[![Glama MCP Server](https://glama.ai/mcp/servers/RintaroMatsumoto/systemone-pathfinder/badges/score.svg)](https://glama.ai/mcp/servers/RintaroMatsumoto/systemone-pathfinder)
[![M8ven Score](https://m8ven.ai/badge/mcp/rintaromatsumoto/systemone-pathfinder-sp3yj4?v=b2a00980c052e467e987089dc887dbc0)](https://m8ven.ai/mcp/rintaromatsumoto/systemone-pathfinder-sp3yj4?s=readme)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Zero-dependency Python library, unified CLI (`sys1 find|sort|triage|curate|undo|memory|gate|doctor|mcp` plus backward-compatible `sys1-*` commands), 4 harmonized Agent Skills, and a unified 21-tool MCP stdio gateway (`sys1 mcp`) for local & cloud native System 1 decision models (`Strands Decider v2`, `Jev`, `Laya`, Google `gemini-decision-1` / `gemini-decision-2`, `gpt-6-luna-decision`).**

> [日本語 README](README_ja.md) | [日本語マニュアル・用語解説](docs/USER_MANUAL_ja.md) | [User Manual (EN)](docs/USER_MANUAL_en.md) | [Paper 1 (LaTeX)](paper/main.tex) | [Paper 2 (LaTeX)](paper/paper2_sort_filing_prerag.tex) | [Paper 3 (LaTeX)](paper/paper3_sleep_memory.tex) | [Paper 4 (LaTeX)](paper/paper4_multimodal_gatekeeper.tex) | [Paper 5 (LaTeX)](paper/paper5_visual_search_prerag.tex) | [Paper 6 (LaTeX)](paper/paper6_multimodal_sleep_memory.tex) | [Paper 7 (LaTeX)](paper/paper7_conditional_memory.tex) | [Paper 8 (LaTeX)](paper/paper8_hybrid_conformal.tex) | [Blog Articles (EN)](articles-en/)

---

## What It Does — Zero Indexes, Zero Rules, Zero External Dependencies

Instead of asking a slow generative LLM (System 2) to write prose, System 1 decision models return **calibrated probabilities with 0 output tokens**. `systemone-pathfinder v0.10.1` embeds those probabilities inside classical algorithms—with 4-quadrant (Decider × Caller LLM) capability routing, hardened MCP JSON-RPC stdio servers (protocol negotiation `2025-06-18`/`2025-03-26`/`2024-11-05`, `structuredContent`, `isError`, crash-proof malformed-input guards), uniform dry-run-by-default + Undo safety across all **21 MCP tools**, a **plan-bound single-use token contract** with RLock atomic claim for file triage, and **condition-aware Conformal sleep-time memory curation** (Stage 2 purification `conditional_v010`, optional Hybrid Conformal Escalation via `EscalationClient`, schema v2 calibration).

| Capability | Unified CLI / MCP Tools | Highlights |
| :--- | :--- | :--- |
| **1. Vectorless Search & Git Bisect** | `sys1 find tree` / `bisect`<br>MCP: `search_tree`, `bisect_history` | **97.1% R@1** with 0 ms index build (native PNG/PDF leaves + leaf-only visual SPRT); Beta-SPRT cuts negative calls **90.8%**; `transition` bisect hits **100%**. |
| **2. Content-Based Sorting** | `sys1 sort` (`--wizard`)<br>MCP: `sort_documents`, `suggest_criterion_questions` | Multi-Pivot + HodgeRank sorts date-free files by body causality ($\tau = \mathbf{0.589}$ vs $0.229$ Extract-then-Sort, $p = 0.0059$). 2–3 question A-vs-B wizard identifies implicit rules (**20/20**). |
| **3. Safe Open-Set Triage + Undo** | `sys1 triage` / `sys1 undo`<br>MCP: `triage_files`, `apply_triage_moves`, `undo_triage` | **95.0% ID / 0.0% OOD misfiling** (auto `0.95/0.05` visual thresholds), Dry-run default + 1-command Undo. MCP issues a single-use HMAC `plan_token` with SHA-256/symlink TOCTOU checks (`apply=true` disabled by default; honest host/OS boundaries in [User Manual](docs/USER_MANUAL_en.md)). |
| **4. Pre-RAG Curation** | `sys1 curate`<br>MCP: `curate_for_rag` | Non-destructive pre-ingestion cleaning: cuts stale RAG poisoning **65% → 5%**, boosts latest R@1 **35% → 95%**, shrinks DB size **71.4%**. |
| **5. Condition-Aware Sleep Memory** | `sys1 memory curate` / `calibrate` / `undo` / `purge`<br>MCP: `curate_memory`, `memory_calibrate`, `memory_manifest`, `undo_memory`, `purge_memory` | v0.10.0 default `conditional_v010` purifies Stage 2 with topic-disjoint / anchor-disjoint batching; optional Hybrid Conformal Escalation (`none` default; `keep_only` zero-new-archive monotone preservation; `full_archive_calibrated` E2E single recalibration; research `full_archive_alpha_split`) via `EscalationClient`; schema v2 calibration (`s1_single` / `hybrid_e2e_single` / `hybrid_alpha_split`); confidential cloud-S2 block + `strict_privacy` fail-closed; `max_archive_risk=0.50` safety floor; L0 fail-closed; multimodal `include_media` + `derived_from` DAG `purge_memory` ([Spec](docs/46_paper8_hybrid_conformal_spec.md), [Prereg](docs/47_paper8_eval_prereg.md)). |
| **6. Calibrated Multimodal Gatekeeper** | `sys1 gate evaluate` / `init` / `calibrate` / `teach` / `undo`<br>MCP: `gate_*` (6 tools) | Instant L0 ad-hoc checks (`criteria` + bare image/PDF paths), signed bundle init, closed-loop Conformal calibration & L2 promotion, Trust Certificates, fail-closed `strict_privacy`, and SPRT drift demotion (**80 → 28** false approvals). |
| **7. Capability Doctor** | `sys1 doctor`<br>MCP: `sys1_capabilities` | One-call Q1–Q4 quadrant, modality, privacy, safety-floor, and Plan-Bound Token diagnostics. |

> All legacy individual CLIs (`sys1-find`, `sys1-sort`, `sys1-triage`, `sys1-curate`, `sys1-memory`, `sys1-gate`) remain 100% backward compatible.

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

# 6. Condition-Aware Sleep-Time Memory Curation, Calibration & Gatekeeper (Dry-run default + Undo)
sys1 memory curate --dir ./memory --out-manifest ./manifest.json
sys1 memory calibrate --manifest ./manifest.json --template-out ./review_labels.json
sys1 memory calibrate --manifest ./manifest.json --labels ./review_labels.json --out ./calibration.json --apply
sys1 memory curate --dir ./memory --calibration ./calibration.json --store ./memory_store --apply
sys1 gate evaluate --criteria "Receipt shows date and amount" --attach ./receipt.jpg --text "Expense claim" --live
sys1 mcp --profiles all
```

### Multi-Provider Configuration (`.env` or `--provider`)

| `DECIDER_PROVIDER` | Backends | Modalities (auto-detected via `capabilities.py`) | Dependencies |
| :--- | :--- | :--- | :--- |
| `systemone` *(default)* | Local `Strands Decider v2` / `Laya`, Cloud `Jev` / OpenCode Go (`gemini-decision-2`, `gpt-6-luna-decision`) | `text` (local 2B) / `text,image,pdf,audio` (Decision 2 / Luna) | stdlib only |
| `gemini` | Google Gemini Decisions API (`v1beta/decisions`, `gemini-decision-1/2`) | `text` (v1) / `text,image,pdf,audio` (v2) | stdlib only |
| `mock` | Offline deterministic mock for CI & testing | `text,image,pdf,audio` | stdlib only |

### Unified MCP Gateway (21 Tools via `sys1 mcp`)

Register **one** MCP server (`sys1 mcp`) in Claude Code, Cursor, OpenCode, or Antigravity to unlock `sys1_capabilities` (4-quadrant discovery) plus all `core` (9), `memory` (5, including `memory_calibrate`), and `gate` (6) tools—every tool carries full TDQS 6-dimension descriptions, `annotations`, and friendly `ux_summary` output, and startup `--provider`/`--model` flags propagate cleanly across all domains. Pass `--profiles core,gate` to keep your tool budget lean. Legacy individual servers (`sys1-find mcp`, `sys1-memory mcp`, `sys1-gate mcp`) remain 100% supported:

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

### Conditional Memory Curation: Plain-Language Example & Honest Limits (v0.10.0)

- **User**: "Please tidy up my accumulated memories." The agent first checks `sys1_capabilities`, then runs `curate_memory(directory=..., dry_run=true)` and reports four plain categories: **latest version adopted / old version archived / both kept because conditions differ / held safely for review**.
- **If uncalibrated**: the agent says auto-archiving is not active yet, nothing was deleted, everything is kept and held for review, and explains how many confirmation records are still needed (e.g. currently n / 19 required for alpha=0.05). It never silently switches to `legacy_v080`.
- **If calibrated**: the agent reviews held items with the user before applying (`dry_run=false` / `--apply`) and explains 1-command Undo (`undo_memory` / `sys1-memory undo`).
- **Honest limits**: the guarantee is a marginal false-archive rate <= alpha assuming exchangeability between calibration and evaluation units; it is not per-condition/per-category safety, not post-shift safety, and not "100% safe". Even when calibrated, the default monotone safety floor `max_archive_risk=0.50` (effective threshold `min(lambda, 0.50)`) blocks auto-archiving below 50% supersession probability (`hold_reason="safety_floor_exceeded"`) while preserving `FAR <= alpha`. `hold_review` does not replace human review. Zero confidential cloud egress requires a local-only decider (`decider.local_only == true`); with cloud models, protection depends on separate local guards. Missing calibration, fewer than `n_min(alpha)` samples (19 at alpha=0.05), fingerprint mismatch, `calibration_scope` mismatch, or an inadmissible threshold all fail closed to keep + needs-review with zero automatic archives. Stage 2 API-error items stay held as `stage2_api_error` and never reach System 2; clusters containing `confidential` items are never sent to cloud System 2 (`confidential_escalation_blocked`), and `strict_privacy` disables non-local S2 with fail-closed hold. Details: [docs/USER_MANUAL_en.md](docs/USER_MANUAL_en.md), [SKILL.md](.agents/skills/memory-hygiene/SKILL.md), [v0.10.0 Spec](docs/46_paper8_hybrid_conformal_spec.md), [Paper 8 Prereg](docs/47_paper8_eval_prereg.md), and [docs/39_paper7_conditional_memory_spec.md](docs/39_paper7_conditional_memory_spec.md).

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
- **Paper 8 (Keep-Only vs. Full-Archive Hybrid Conformal Escalation for Condition-Aware Agent Memory Curation, v0.10.0)**: [paper/paper8_hybrid_conformal.tex](paper/paper8_hybrid_conformal.tex) | [PDF](paper/paper8_hybrid_conformal.pdf) | [Concept DOI: 10.5281/zenodo.25439386](https://doi.org/10.5281/zenodo.25439386) ([v1.0: 25439387](https://doi.org/10.5281/zenodo.25439387)) | [Blind v3 Report](docs/48_paper8_benchmark_report.md) | [Spec](docs/46_paper8_hybrid_conformal_spec.md) | [Preregistration](docs/47_paper8_eval_prereg.md) | [Article (EN)](articles-en/hybrid-conformal-memory-escalation-en.md)
- **Unified UX / Capability Spec (v0.5.0)**: [docs/26_unified_ux_mcp_skills_spec.md](docs/26_unified_ux_mcp_skills_spec.md)
- **Test Suite**: Run all 404 stdlib unit tests via `py -m unittest discover -s experiments -p "test_*.py"` and `py -m pytest -q`.
