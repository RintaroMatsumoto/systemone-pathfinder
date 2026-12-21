# User Manual — System 1 Pathfinder (`v0.10.1`)

**System 1 Pathfinder** is a zero-dependency Python library, unified CLI (`sys1` with `find/sort/triage/curate/undo/memory/gate/doctor/mcp`, plus backward-compatible `sys1-*` commands), 4 harmonized Agent Skills, and a unified **21-tool MCP stdio gateway** (`sys1 mcp`) powered by calibrated **System 1 decision models**—with zero Vector DBs, zero external runtime dependencies, and uniform **dry-run-by-default + Undo** safety.

> [!IMPORTANT]
> **Three Core Premises**
> 1. **A Decision Model is called at runtime.** `--provider mock` is an offline test dummy only. If exact keyword search (`grep` / `SQLite FTS5`) or an already-built RAG index answers your question, use those first.
> 2. **Safe by default across every mutating command.** File triage (`triage_files` / `sys1 triage`), sleep-memory curation & calibration (`curate_memory` / `memory_calibrate` / `sys1 memory`), and Gatekeeper writes (`gate_init_bundle`, `gate_calibrate`, `gate_teach`, `shadow`, `sleep`) all default to **non-destructive dry-run previews**. On MCP, memory and gate writes require explicit `dry_run=false`, and file triage moves go through `apply_triage_moves(moves, plan_token=...)` (MCP `triage_files(apply=true)` is disabled by default). All writes are reversible via `undo` except `purge_memory(dry_run=false)` / `sys1 memory purge --apply`, which is intentionally irreversible.
> 3. **Start with `sys1 doctor` (MCP: `sys1_capabilities`).** It inspects your active Decider × Caller LLM quadrant (Q1–Q4), modality limits, privacy readiness, Plan-Bound Token status, conditional memory safety floor, and recommended `escalation_mode` in one call.

---

## 1. Feature Map (Choose the Right Tool)

| Goal | CLI / MCP Tools | Highlights |
| :--- | :--- | :--- |
| **1. Vectorless Search & Natural-Language Git Bisect** | `sys1 find tree` / `bisect` (`sys1-find`)<br>MCP: `search_tree`, `bisect_history` | `-log(p)` tree search (including Modality-First PNG/PDF leaves with automatic leaf-only visual SPRT) and O(log N) change-point localization (`--mode transition`, `--reprobe-votes`, `--symmetric-confirm`). |
| **2. Content Sort, Open-Set Triage & Pre-RAG Cleaning** | `sys1 sort`, `sys1 triage`, `sys1 curate`, `sys1 undo`<br>MCP: `sort_documents`, `suggest_criterion_questions`, `triage_files`, `apply_triage_moves`, `undo_triage`, `curate_for_rag` | Sort date-free files by body causality (with 2–3 question A-vs-B wizard), file unsorted inbox items with auto-calibrated visual thresholds (`0.95/0.05` visual vs `0.60/0.40` text) + 0-call apply + 1-command Undo, and clean noisy/stale files before RAG ingestion. MCP preview issues a plan-bound single-use `plan_token` that blocks destination substitution, TOCTOU, and replay. |
| **3. Condition-Aware Sleep-Time Memory Hygiene & DAG Purge** | `sys1 memory curate` / `calibrate` / `manifest` / `undo` / `purge`<br>MCP: `curate_memory`, `memory_calibrate`, `memory_manifest`, `undo_memory`, `purge_memory` | Deduplicate and clean text + screenshot/PDF agent memory while preserving conditional coexistence and temporary overrides (`conditional_v010`, optional Hybrid Conformal Escalation, `max_archive_risk=0.50` safety floor, L0 fail-closed), build calibration files with `memory_calibrate`, preview before mutating `store_dir`, and irreversibly purge sensitive entries plus all `derived_from` DAG descendants. |
| **4. Calibrated Multimodal Approval Gatekeeper** | `sys1-gate evaluate` / `init` / `calibrate` / `teach` / `shadow` / `trust-report` / `undo`<br>MCP: `gate_init_bundle`, `gate_evaluate`, `gate_calibrate`, `gate_teach`, `gate_trust_report`, `gate_undo` | Instant L0 ad-hoc check with plain-language `criteria` + bare file paths (`["receipt.jpg"]`), natural-language SHA-256 bundle builder (`gate_init_bundle`), RART corrections (`gate_teach`), and closed-loop Conformal calibration + L2 promotion (`gate_calibrate`). |

---

## 2. Installation

Requires **Python 3.10+** (stdlib only—zero third-party runtime packages):

```bash
pip install systemone-pathfinder
# or run without installing:
uvx --from systemone-pathfinder sys1 doctor --provider mock
```

---

## 3. Provider Configuration (`.env`)

Copy `.env.example` to `.env` and pick one backend:

1. **Google Gemini Decisions API (multimodal `gemini-decision-2` recommended; `gemini-decision-1` for text-only)**:
   ```ini
   DECIDER_PROVIDER=gemini
   DECIDER_MODEL=gemini-decision-2
   GEMINI_API_KEY=your-gemini-api-key
   ```
2. **Local Strands Decider v2 / Laya (fully local, ideal for `strict_privacy`)**:
   ```ini
   DECIDER_PROVIDER=systemone
   DECIDER_ENDPOINT=http://127.0.0.1:8001
   DECIDER_MODEL=strands-decider-e2b
   DECIDER_API_KEY=
   # Set DECIDER_LOCAL_ONLY=true only when pointing to a trusted LAN / Tailscale host
   # DECIDER_LOCAL_ONLY=true
   ```
3. **OpenCode Go / Cloud `/v1/systemone` (`gemini-decision-2`, `gpt-6-luna-decision`, `jev-v1`)**:
   ```ini
   DECIDER_PROVIDER=systemone
   DECIDER_ENDPOINT=https://your-systemone-endpoint
   DECIDER_MODEL=gemini-decision-2
   DECIDER_API_KEY=your-api-key
   ```

**Verified Modality Constraints**:
- `gemini-decision-2`: text, images (>= 512 px long edge), multi-page PDF (prefer PDF direct over per-page PNGs), audio, video.
- `gpt-6-luna-decision`: text and single PNG images (>= 1024 px) only—PDF returns HTTP 400.
- `strands-decider-e2b` / `laya` / `gemini-decision-1`: text-only; `include_media="auto"` safely falls back to text and reports `skipped_media`.

Verify setup anytime:
```bash
sys1 doctor --caller-modalities text,image,pdf --check-health
```

---

## 4. Copy-Paste Recipes (CLI)

### A. Search & Natural-Language Git Bisect
```bash
# Tree search with native visual leaves and safe leaf-only visual SPRT
sys1-find tree --root ./my-project --query "Where is retry backoff handled?" --include-media auto --sprt --json

# First change point in git history (add --reprobe-votes 3 --symmetric-confirm on noisy logs)
sys1-find bisect --git-log --repo . --max-commits 50 --mode transition --query "Switched to async HTTP client" --json
```

### B. Sort, Safe Triage & Pre-RAG Curation
```bash
# Sort with interactive 2-3 question A-vs-B preference wizard
sys1-sort --dir ./notes --wizard

# Open-Set triage (dry-run preview first; auto-uses 0.95/0.05 thresholds when PNG/PDF are loaded)
sys1-triage --inbox ./downloads --target ./workspace --include-media auto
sys1-triage --inbox ./downloads --target ./workspace --include-media auto --apply
sys1-find undo

# Pre-RAG cleaning (read-only manifest)
sys1-curate --dir ./company_docs --recursive --include-media auto --out-manifest ./rag_manifest.json
```

**Safe MCP triage (v0.8.1 plan-bound single-use token)**

1. Call `triage_files(inbox_dir=..., target_root=..., apply=false)`. The preview returns `plan_token`, `plan_hash`, `plan_expires_at_utc`, `ready_to_apply_moves`, and `ambiguous_candidate_moves` without touching files.
2. Show `ux_summary` and `ready_to_apply_moves` to the user and obtain approval.
3. Pass only approved moves to `apply_triage_moves(moves=[...], plan_token=...)` (a **subset** of `ready_to_apply_moves` is allowed; ambiguous sources may only target folders listed in `ambiguous_candidate_moves`). Zero model calls; the undo journal records `plan_hash`.
4. Roll back with one `undo_triage()` call.

- Tokens are single-use and expire after 900 s by default (`SYS1_PLAN_TOKEN_TTL_SEC`). Missing, tampered, expired, replayed, out-of-plan, TOCTOU-modified, or invalid-destination requests fail closed with `TOKEN_REQUIRED` / `TOKEN_INVALID` / `TOKEN_EXPIRED` / `TOKEN_REUSED` / `PLAN_MISMATCH` / `TOCTOU_MODIFIED` / `DESTINATION_INVALID` and move **zero files**.
- MCP `triage_files(apply=true)` returns `UNPREVIEWED_APPLY_DISABLED` by default; opt in explicitly with `SYS1_ALLOW_UNPREVIEWED_APPLY=1` for automation (CLI `sys1-triage --apply` goes through the same fingerprint/token/undo path as an explicit human action).
- **Guaranteed by the MCP contract**: Plan Integrity, anti-substitution, Open-Set rejection, replay prevention, preview-to-apply file/symlink TOCTOU detection, zero-call apply, and 1-command Undo.
- **Not guaranteed by MCP alone**: the token is not cryptographic proof of human consent (host MCP Elicitation / approval UI must confirm with the user), and direct shell moves (`mv` / `Move-Item`) require OS permission separation or workspace snapshots to prevent.
- **Harness-side `mv` / `Move-Item` deny example (v0.10.0, first line of defense)**: Claude Code `.claude/settings.json` can use `"permissions": {"deny": ["Bash(mv:*)", "Bash(mv *)", "Bash(Move-Item:*)", "Bash(Move-Item *)"]}`; OpenCode `opencode.json` can use `"permission": {"bash": {"mv *": "deny", "Move-Item *": "deny", "move *": "deny"}}` (verify key names and pattern syntax against your harness version's official docs). This is only a first-line guard against non-adversarial shortcuts: shell aliases/functions/wrappers, full-path binaries, `cmd /c move`, `python -c` or scripted `shutil.move`, `git mv`, symlinks, harness-config edits, or another shell can bypass it. True physical rollback / unauthorized-side-effect prevention requires OS permission separation or workspace snapshots (Phase C Tier 2/3); do not call it "always safe".

### C. Condition-Aware Sleep-Time Memory Hygiene, Calibration & DAG Purge
```bash
# 1. Non-destructive preview first (even with --store, nothing is mutated without --apply)
#    Default is conditional_v010 (Stage 2 purification + topic_disjoint/anchor_disjoint);
#    uncalibrated L0 holds all candidates safely for review
sys1 memory curate --dir ./agent_memory --include-media auto --store ./memory_store --out-manifest ./manifest.json

# 2. L0 -> L1 calibration: export a review sheet, fill still_valid (true=keep, false=stale) on >= 19 items, then calibrate
sys1 memory calibrate --manifest ./manifest.json --template-out ./review_labels.json
sys1 memory calibrate --manifest ./manifest.json --labels ./review_labels.json --out ./calibration.json
sys1 memory calibrate --manifest ./manifest.json --labels ./review_labels.json --scope s1_single --out ./calibration.json --apply

# 3. Apply with calibration (max_archive_risk=0.50 safety floor active by default; reversible with undo)
sys1 memory manifest --path ./manifest.json
sys1 memory curate --dir ./agent_memory --calibration ./calibration.json --include-media auto --store ./memory_store --apply
sys1 memory undo --store ./memory_store

# 3'. Optional Hybrid Escalation (default escalation_mode=none; example: Keep-Only clears review with zero new archives)
#     Configure System 2 through MEMORY_ESCALATION_* (systemone / gemini_decision / mock / gemini_generate / openai_compat)
sys1 memory curate --dir ./agent_memory --calibration ./calibration.json --escalation-mode keep_only --strict-privacy --store ./memory_store
#     Full-Archive E2E uses dedicated E2E calibration (--scope hybrid_e2e_single); never reuse S1 thresholds
sys1 memory calibrate --manifest ./e2e_manifest.json --labels ./e2e_labels.json --scope hybrid_e2e_single --out ./e2e_calibration.json --apply

# 4. Irreversible physical purge of a sensitive entry + all derived_from descendants
sys1 memory purge --store ./memory_store --entry-id screen_secret_001 --dry-run --json
sys1 memory purge --store ./memory_store --entry-id screen_secret_001 --apply --json
```

**Plain-language conversation example (no jargon)**

- **User**: "Please tidy up my accumulated memories."
- **Agent**: Check `sys1_capabilities` for a local-only decider, then call `curate_memory(directory=..., dry_run=true)` and present four plain categories:
  - Latest version adopted: X
  - Old version archived: Y
  - Both kept because conditions differ: Z
  - Held safely for review: W
- **When uncalibrated (not enough confirmation data)**: Say "I have not auto-archived old versions yet. Everything is kept untouched and held for review. About X more confirmation records are needed (currently n / 19 required)." Never silently switch to `legacy_v080`.
- **When calibrated**: Review the held-for-review items with the user, then apply with `dry_run=false` / `--apply` and mention `undo_memory` / `sys1-memory undo`.

**Honest limits**

- The guarantee is a marginal false-archive rate <= alpha under the assumption that calibration and evaluation units are exchangeable. It does not guarantee per-category/per-condition safety, post-distribution-shift safety, or "100% safe".
- **Stage 2 and Escalation responsibilities (v0.10.0)**: default `conditional_v010` Stage 2 rejects only junk, blank templates, chit-chat, non-business filler, and strictly confidential records; business facts/rules pass to Stage 3 whether old or new. Same-topic documents never share a batch; untagged normal text is greedily anchor-disjoint packed, while confidential/media/empty-anchor items stay single-document. Stage 2 API-error items are held with `hold_reason="stage2_api_error"` and never sent to System 2.
- **Hybrid Escalation modes**: `none` (default) / `keep_only` (clears review on S1-held items with zero new archives and reuses S1 calibration) / `full_archive_calibrated` (requires dedicated E2E calibration `calibration_scope="hybrid_e2e_single"`) plus research-only `full_archive_alpha_split`. `stage3_escalator` uses the dedicated `EscalationClient` protocol (`escalate(request)->EscalationResponse`, `model_name`, `local_only`), not raw `DecisionClient`: generation JSON adapters (`gemini_generate` / `openai_compat` / custom callable) and `DecisionClientEscalatorAdapter` (`systemone` / `gemini_decision` / `mock`). Calibration scope compatibility is checked through `calibration_scope` (`s1_single` allowed for none/keep_only; `hybrid_e2e_single` only for E2E; `hybrid_alpha_split` only for split), never raw `escalation_mode`.
- **Confidentiality / strict_privacy**: any cluster containing `sensitivity="confidential"` is never sent to cloud System 2 and is held with `confidential_escalation_blocked`. With `--strict-privacy` (or `MEMORY_ESCALATION_STRICT_PRIVACY=1`), all non-local S2 calls are disabled and held with `strict_privacy_escalation_blocked` (local-only S2 remains allowed).
- Even when calibrated, the default monotone safety floor `--max-archive-risk 0.50` (effective threshold `min(lambda, 0.50)`) blocks auto-archiving below 50% supersession probability (`hold_reason="safety_floor_exceeded"`) while preserving marginal `FAR <= alpha`.
- Zero confidential cloud egress requires a local-only decider (`decider.local_only == true` via `sys1_capabilities`). With a cloud model, confidential protection depends on separate local guards and operational settings.
- With no calibration file, fewer than `n_min(alpha)` calibration samples (19 for alpha=0.05), a scoring fingerprint mismatch, or an inadmissible threshold, no automatic archive is performed: all candidates remain `keep` + needs-review (safe hold).
- `hold_review` does not mean human review may be skipped.
- `--policy-mode legacy_v080` is for reproducing v0.8.0 behavior in research/regression only and does not guarantee safety for conditional coexistence or temporary overrides.

### D. Calibrated Multimodal Gatekeeper (Zero to L2 Auto-Approval)
```bash
# 1. Instant L0 check from plain criteria & bare attachment paths (always DEFER, never auto-approves)
sys1-gate evaluate \
  --criteria "Receipt clearly shows date and amount" \
  --criteria "Total is within 50000 JPY" \
  --attach ./receipt_0412.jpg \
  --text "Business dinner expense claim" \
  --live

# 2. Build a signed p4-bundle-1.0 JSON from plain language (dry-run preview -> --apply to write)
sys1-gate init --id expense_v1 \
  --criteria "Receipt clearly shows date and amount" \
  --criteria "Total is within 50000 JPY" \
  --prohibit "CONFIDENTIAL" --prohibit "TEST_DATA" \
  --out ./expense_bundle.json --apply

# 3. Record one-line human corrections (RART) in the bitemporal memory store
sys1-gate teach --store ./gate_store --text "Receipts over 10k JPY require manager stamp" --rationale "Audit rejection rule" --source finance-lead --apply

# 4. Calibrate Conformal threshold on >= 19 labeled samples (for alpha=0.05) and promote L1 -> L2
sys1-gate calibrate --bundle ./expense_bundle.json --samples ./labeled_shadow.jsonl --store ./gate_store --promote-to-l2
sys1-gate calibrate --bundle ./expense_bundle.json --samples ./labeled_shadow.jsonl --store ./gate_store --promote-to-l2 --apply
sys1-gate trust-report --bundle ./expense_bundle.json
sys1-gate undo --store .
```

---

## 5. Unified 21-Tool MCP Gateway (`sys1 mcp`)

Register **one** MCP server in Claude Code, Cursor, OpenCode, or Antigravity (CLI flags like `--provider` and `--model` propagate cleanly to all `core`, `memory`, and `gate` tools):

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

- **Common (1)**: `sys1_capabilities`
- **`core` (9)**: `search_tree`, `bisect_history`, `health_check`, `sort_documents`, `triage_files`, `apply_triage_moves`, `undo_triage`, `curate_for_rag`, `suggest_criterion_questions`
- **`memory` (5)**: `curate_memory`, `memory_calibrate`, `memory_manifest`, `undo_memory`, `purge_memory`
- **`gate` (6)**: `gate_init_bundle`, `gate_evaluate`, `gate_calibrate`, `gate_teach`, `gate_trust_report`, `gate_undo`

---

## 6. Troubleshooting

- **`sys1` command not found**: Ensure Python's `Scripts/` (Windows) or `bin/` (macOS/Linux) is on `PATH`, or run `python -m systemone_pathfinder.sys1_cli doctor`.
- **`gate_evaluate` always returns `DEFER`**: Inspect `ux_summary` and `reasons`—common causes are `live=false` without `answers`, uncalibrated L0/L1 bundle (`run gate_calibrate` with >= `n_min(alpha)` labeled samples), unsupported attachment modality, or cloud decider blocked by `strict_privacy`.
- **`curate_memory` holds every candidate for review (0 auto-archives)**: Expected fail-closed L0 behavior before calibration. Export a review sheet via `sys1 memory calibrate --manifest ./manifest.json --template-out ./review_labels.json` (or MCP `memory_calibrate(export_template=true)`), label >= 19 items (`still_valid: true|false`), and generate schema v2 `calibration.json` (with `calibration_scope`) via `memory_calibrate`. v0.9 calibration files are not auto-migrated to v010; recalibrate under v010 or explicitly use `--policy-mode conditional_v090` for reproduction only.
- **Escalation is enabled but review is not reduced / raises an error**: default is `escalation_mode="none"`. `keep_only` / `full_archive_calibrated` require `MEMORY_ESCALATION_PROVIDER` (`systemone` / `gemini_decision` / `mock` / `gemini_generate` / `openai_compat`) or a Python `stage3_escalator` implementing `EscalationClient`. `full_archive_calibrated` requires dedicated `hybrid_e2e_single` calibration; reusing S1 calibration fails closed to L0. Confidential/strict_privacy blocks are intentional safety behavior.
- **High false-rejection with `--sprt` on text search**: Remove `--sprt` when exhaustive backtracking is required on positive targets; for visual search, `sprt_leaf_only=True` is enabled automatically.
