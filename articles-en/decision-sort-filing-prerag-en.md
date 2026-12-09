---
title: "Beyond Vectorless Search: Content-Based Sorting, Safe Open-Set Filing, and Pre-RAG Cleaning with Zero-Output-Token System 1 Models"
tags: ["ai", "rag", "llm", "python", "algorithms"]
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

## Why Stop at Search?

In our [previous work](./systemone-pathfinder-en.md), we showed how non-autoregressive **System 1 decision models** (models like Google's `gemini-decision-1`, AWS `Strands Decider v2`, or `Jev` that output calibrated probabilities with **0 generated tokens**) can navigate unindexed directories without a Vector DB.

That raised a practical question: **can we use the same "zero-preprocessing" idea to sort messy documents by their body content, file incoming clutter safely without contaminating existing folders, and clean up corporate files *before* they enter a RAG database?**

Traditional sorting and RAG pipelines force heavy upfront work: normalized timestamps, key-value tags, version manifests, and rigid filing rules. Real company file shares rarely have any of those—you get `policy_final.txt`, `policy_final_revised.txt`, corrupted `mtime` timestamps, lunch notes, and confidential memos all thrown into the same folder.

We built and tested a zero-dependency Python implementation (`systemone-pathfinder v0.3.0`) under strict anti-leak revalidation. Here is an honest look at **where System 1 wins decisively—and where it loses**.

---

## TL;DR — Honest Wins and Losses

1. **Content-Based Sorting Without Dates (Decision Sort)**:
   - **Win (Date-Free Relative Order, Task T2, 5 seeds)**: When documents contain *no* explicit dates and order must be inferred from body references and revision causality, our **Multi-Pivot + HodgeRank** engine achieves **$\tau = 0.612$ (0 output tokens, 14.0s)**—sweeping all 5 seeds against $O(N)$ `Extract-then-Sort` ($\tau = 0.241$), autoregressive LLM pairwise sorting ($\tau = 0.445$, 3,218 output tokens, 31.1s), and pointwise System 1 ($\tau = 0.500$).
   - **Loss (Explicit Dates, Task T1)**: When documents already contain readable dates (even messy ones like Japanese eras or seasons), $O(N)$ `Extract-then-Sort` with a fast LLM achieves **$\tau = 1.000$ in 3.5s**. Don't use pairwise sorting when a clean key exists!
2. **Safe Open-Set Folder Triage (`sys1-triage`)**:
   - **Win (Zero Contamination)**: On a 20-folder corporate tree with 40 valid files and 20 out-of-distribution (OOD) junk/personal/confidential files, strong lexical (`TF-IDF`, 100% ID) and `Embedding k-NN` (95% ID) baselines accidentally dump **55% and 90%** of junk/confidential files into corporate folders. Our two-layer System 1 filer achieves **95.0% ID accuracy with 0.0% OOD false assignment** (McNemar $p = 7.63 \times 10^{-6}$, 0 output tokens).
   - **Loss (Shallow Speed)**: For a small 20-folder tree that fits inside one prompt, TF-IDF (0.2ms), Embeddings (70ms), and 1-pass LLM JSON (879ms, 2,451 output tokens) are faster than multi-hop routing (3.3s).
3. **A-vs-B Preference Wizard (Zero Rule Authoring)**:
   - Sorting and filing depend on *what the user actually wants*. Instead of making users write long rule prompts, our `AkinatorSearcher` wizard asks **2–3 binary A-vs-B questions** using real files from the folder. Across 20 independent unstructured trials, it identified the hidden criterion **20/20 times (100%)**, lifting downstream sorting from $\tau = 0.606 \to \mathbf{0.788}$ (+18.2pt).
4. **Zero-Manifest Pre-RAG Cleaning (`sys1-curate`) — The Biggest Real-World Impact**:
   - Dumping 70 messy corporate files (20 latest policies, 30 stale revisions, 20 junk/confidential records) into a naive Vector DB caused **65.0% stale-document poisoning** (latest-version R@1 = **35.0%**).
   - Running our non-destructive Pre-RAG curator first (Open-Set filtering + unsupervised n-gram clustering + per-cluster Decision Sort) lifted latest-version R@1 to **95.0%** ($p = 2.84 \times 10^{-10}$), slashed stale poisoning to **5.0%**, shrank the index by **71.4%**, and cut net embedding time by **74.8%**—with **0 output tokens** and without deleting a single source file.

---

## Connecting RAG-less Search and Pre-RAG Cleaning

Combined with our earlier retrieval break-even horizon ($Q^* \approx 267\text{--}1077$ queries), the two worlds fit into one clean rule:

* **Volatile or low-query folders ($Q < Q^*$)**: Skip the Vector DB altogether and search live with `sys1-find`.
* **Shared, high-query knowledge bases ($Q \ge Q^*$)**: Build a Vector DB—but run `sys1-curate` *first* so stale revisions are tombstoned (`is_active=false`) and junk/confidential files never pollute your embeddings.

---

## Built for Humans: Dry-Run by Default + 1-Command Undo + 8-Tool MCP

We separated the scientific core (Layer 1) from a friendly UX layer (Layer 2) that hides math jargon (`CurlRatio`, `LLR`, `SPRT`) behind clear status badges (`✅ Confident`, `⚠️ Needs Review`, `🆕 New Folder Candidate`):

```bash
pip install -e .

# Sort messy notes (add --wizard for a 2-3 question A-vs-B preference helper)
sys1-sort --dir ./notes --wizard

# Preview folder triage safely (moves NOTHING by default!)
sys1-triage --inbox ./downloads --target ./workspace
# Apply only high-confidence moves, and roll back anytime with 1 command:
sys1-triage --inbox ./downloads --target ./workspace --apply
sys1-find undo

# Clean corporate docs before RAG ingestion (non-destructive JSON manifest)
sys1-curate --dir ./company_docs --recursive --out-manifest ./rag_manifest.json
```

Everything also runs over stdio as an 8-tool MCP server (`sys1-find mcp`) for Claude Code, Cursor, OpenCode, and Antigravity.

---

## Quick Glossary (Plain English)

* **System 1 Model**: A fast, non-autoregressive decision model that returns calibrated Yes/No or multiple-choice probabilities directly without generating text tokens (unlike generative **System 2** LLMs).
* **HodgeRank & CurlRatio**: A mathematical way to turn pairwise probabilities into a global ranking, plus a 0–1 score (`CurlRatio`) that detects rock-paper-scissors cycles ($A > B > C > A$).
* **Multi-Pivot Partitioning**: Picking $K$ anchor files and comparing each remaining file against all $K$ anchors in a single parallel API request—slashing serial wait rounds.
* **Adaptive Progressive Context**: Comparing short previews first and only reading full head-tail text for ambiguous pairs—*automatically disabled* on short texts where re-querying wastes tokens (we learned that the hard way in Exp S3!).
* **Open-Set Filing**: Assuming incoming clutter includes files that belong in *none* of your existing folders (junk, personal notes, secrets), and rejecting them safely instead of force-fitting them.
* **Stale-Document Poisoning**: When outdated drafts remain in a RAG Vector DB and outrank the current policy, causing the LLM to hallucinate obsolete rules.
* **Dry-Run & Undo Journal**: Previewing every proposed move before touching disk, and logging applied moves in `.sys1_undo_log.json` for instant 1-command restoration.

---

## Links & Reproducibility

- **Code, CLI, MCP Server & Skills (MIT, zero external dependencies)**: https://github.com/RintaroMatsumoto/systemone-pathfinder
- **Formal Academic Paper (LaTeX)**: `paper/paper2_sort_filing_prerag.tex`
- **Revalidated Benchmark Report & Raw JSONs**: `docs/11_phase5_6_benchmark_report.md`
