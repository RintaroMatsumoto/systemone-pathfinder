# System 1 Pathfinder

[![CI](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml/badge.svg)](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24972909.svg)](https://doi.org/10.5281/zenodo.24972909)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Zero-dependency Python library, CLI (`sys1-find`), and built-in MCP stdio server for using local & cloud native System 1 decision models (`Strands Decider v2`, `Jev`, `Laya`, `Gemini Decisions API`) inside classical search and sequential control algorithms.**

> [User Manual (English)](docs/USER_MANUAL_en.md) | [日本語 README](README_ja.md) | [日本語マニュアル・用語解説](docs/USER_MANUAL_ja.md) | [Technical Report (LaTeX)](paper/main.tex) | [Publishing Playbook](docs/07_publishing_playbook.md)

---

## Install & Quickstart (Zero External Dependencies)

```bash
pip install -e .
cp .env.example .env

# 1. Check provider connectivity (local Strands Decider / Jev / Gemini Decisions API / mock)
sys1-find health --provider mock --json

# 2. Zero-index RAG-less tree search
sys1-find tree --provider mock --root "." --query "Beta-density SPRT early stopping" --json

# 3. Natural-language O(log N) binary search over Markdown logs or Git commit history
sys1-find bisect --provider mock --git-log --repo "." --max-commits 20 --query "Beta SPRT" --json
```

### Multi-Provider Configuration (Local & Cloud)

Switch providers seamlessly via `DECIDER_PROVIDER` in `.env` or `--provider`:

| `DECIDER_PROVIDER` | Backends | Dependencies |
| :--- | :--- | :--- |
| `systemone` *(default)* | Local `Strands Decider v2` / `Laya`, Cloud `Jev` (`/v1/systemone`) | stdlib only |
| `gemini` | Google Gemini Decisions API (`v1beta/decisions`, `gemini-decision-1`) | stdlib only |
| `mock` | Offline rule-based mock for CI & testing | stdlib only |

### MCP Server Integration (Claude Code / Cursor / OpenCode / Antigravity)

Run the built-in zero-dependency stdio MCP server (`search_tree`, `bisect_history`, `health_check`):

```json
{
  "mcpServers": {
    "systemone-pathfinder": {
      "command": "sys1-find",
      "args": ["mcp"],
      "env": {
        "DECIDER_PROVIDER": "systemone",
        "DECIDER_ENDPOINT": "http://127.0.0.1:8001",
        "DECIDER_MODEL": "strands-decider-e2b"
      }
    }
  }
}
```

### Python Library API

```python
from systemone_pathfinder import (
    FileSystemTreeAdapter,
    Pathfinder,
    ProbabilisticBinarySearch,
    SPRTMonitor,
    create_client,
    load_config,
)

cfg = load_config()
client = create_client(cfg)
finder = Pathfinder(client, FileSystemTreeAdapter("."), sprt_monitor=SPRTMonitor(theta0=0.35, theta1=0.55))
result = finder.search("Where is calibration drift handled?", root_id=".")
```

---

## Core Algorithms (`src/systemone_pathfinder/`)

1. **Scale-Unified RAG-less Tree / Graph Search (`tree_search.py`, `calibration.py`, `heuristics.py`)**:
   - `scoring_mode="normalized"` (default) enforces a unified sum-to-1 transition probability scale across $B=1$ (`p=1.0`), $2 \le B \le 12$ (`choice`), and $B > 12$ (10-question parallel `noul` batches followed by parent-level global temperature normalization).
2. **Burnashev-Zigangirov Bayesian Binary Search (`binary_bayes.py`)**:
   - Duplicate-free $O(\log N)$ change-point search over ordered histories (changelogs, logs, `git bisect`), separating `is_here` (`noul`) direct hits from binary `before`/`after` updates.
3. **Beta-Density SPRT Early Stopping (`sprt.py`)**:
   - Exact likelihood-ratio test over continuous `noul` streams preserving $\mathbb{E}_{H_0}[\exp(\Delta\Lambda_t)] = 1$, integrated directly into `Pathfinder`.
4. **Active Information-Gain Search (`akinator.py`)** & **Non-Parametric Stats (`stats.py`)**:
   - Shannon mutual-information question selection, McNemar exact test, Wilcoxon signed-rank test, and Clopper-Pearson / Bootstrap 95% CIs.

---

## Verification & Benchmark Highlights

- **Controlled Synthetic Verification (`experiments/synthetic_verification.py`, fixed-seed reproducible)**:
  - **H1 (Asymmetric Bias Collapse)**: R@1 stays `1.000` across depths $d=2\dots 8$ when calibrated, vs.\ collapse `1.000 -> 0.240 -> 0.040 -> 0.000` under asymmetric false-branch overconfidence (McNemar $p < 10^{-5}$).
  - **H2 (Cross-Batch Paradox)**: At $B=32, m=10$, local `choice` splitting crashes to R@1 `0.013` vs `0.662` for globally normalized `noul` (McNemar $p < 10^{-6}$).
  - **H3 (Observability Phase Transition)**: Raising parent-label opacity $\rho = 0.0 \to 0.8$ on $4^4=256$ leaves blows up expansions `4.00 -> 54.86` (Wilcoxon $p < 10^{-6}$).
  - **H4 (Beta SPRT)**: Over 500 trials ($\alpha=0.05, \beta=0.10$), empirical Type I/II error rates stay within bounds (`0.016 / 0.054`).
  - **H5 (Binary Bayes $O(\log N)$)**: Under 10% flip noise ($N=32 \to 1024$), mean steps scale logarithmically (`8.78 -> 15.93`) with `95-100%` accuracy and `0` duplicate pivots.
- **Full Empirical Revalidation (`experiments/revalidation_summary.json`, Python 3.13 Stdlib: 505 `.py` files, $B=179$, $N=100$ queries, Exp 1–6)**:
  - **Exp 1 (Task-Separated Calibration, $N=200$)**: `gemini-decision-1` achieved **ECE = 0.0216** (`branch` `0.0010` / `leaf` `0.0421`, Brier `0.0022`, `466.8ms`, **0 output tokens**) vs `gemini-3.5-flash-lite` (`0.0364`, `2670.5ms`, `14,906` output tokens) vs local `strands-decider-e2b` (`0.1054`, `284.6ms`, `$0`).
  - **Exp 2 (505-File Tree Search vs. RAG & Fair LLMs)**: `gemini-decision-1` Native (View B AST) reached **R@1 = 0.9714** (Semantic **1.0000**, positive mean `1.29 s`, 0 output tokens), beating `SQLite FTS5` (`0.7429`, *p* = 0.000402) and exceeding `Dense Embedding RAG` (`0.8857`, 72.9 s build) & `Hybrid RRF` (`0.8714`, 73.2 s build) with a break-even horizon of **$Q^* = 267\text{--}1,095$ queries**. Against fair LATTICE-style `Sparse Top-5` (`0.9750`) and `Dense 179-way` (`0.9250`) LLM judges, System 1 is **3.2–6.3x faster** on positive queries (*p* < 1e-6).
  - **Exp 3 (Beta SPRT Pareto, $N=100$)**: **100% negative early-stop rate**, cutting negative API calls by **88.17%–90.82%** (`29.03 -> 2.67`, Wilcoxon *p* = 2e-6) and all-query latency to **1.49 s** at **0.0% FRR**.
  - **Exp 4 (`transition`-Mode Bisect) & Exp 6 (Filename-Masked Ablation)**: All 3 models hit **100.0% exact match (45/45)** across $N \in \{32, 64, 128\}$ with 0 duplicate pivots (local `strands-decider-e2b` fastest at `1.63–2.16 s`, \$0). Masking all filenames to opaque IDs (`mod_0001.py`) dropped raw line-1 summaries to **R@1 = 0.4500**, while 0 ms AST summarization restored **R@1 = 0.8500 (+40.0 pt, *p* = 0.000402)** and halved latency (*p* = 0.000624).

## Documentation

- [docs/USER_MANUAL_en.md](docs/USER_MANUAL_en.md) : User Manual (English)
- [docs/USER_MANUAL_ja.md](docs/USER_MANUAL_ja.md) : User Manual & Glossary (Japanese)
- [README_ja.md](README_ja.md) : Japanese README
- [docs/01_research_plan.md](docs/01_research_plan.md) : Research plan & roadmap
- [docs/02_market_and_gap_survey.md](docs/02_market_and_gap_survey.md) : Literature & gap survey
- [docs/03_algorithm_catalog.md](docs/03_algorithm_catalog.md) : Algorithm specifications
- [docs/04_benchmark_report.md](docs/04_benchmark_report.md) : Full revalidation benchmark report (Exp 0–6: Lexical & Dense/Hybrid RAG vs Fair LLMs vs System 1 + Masked Ablation)
- [docs/05_publication_drafts.md](docs/05_publication_drafts.md) : Reddit / Zenn publication drafts
- [docs/06_formal_verification_plan.md](docs/06_formal_verification_plan.md) : Formal propositions & verification plan
- [docs/07_publishing_playbook.md](docs/07_publishing_playbook.md) : Self-contained publishing playbook (GitHub / Zenodo / Zenn / Reddit / dev.to / HF)
- [paper/main.tex](paper/main.tex) : Technical Report (LaTeX / Zenodo & arXiv ready)
