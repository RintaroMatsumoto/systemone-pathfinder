# System 1 Pathfinder

[![CI](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml/badge.svg)](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Zero-dependency Python library, CLI (`sys1-find`), and built-in MCP stdio server for using local & cloud System 1 decision models (`Strands Decider v2`, `Jev`, `Laya`, `Gemini`, `OpenAI-compatible`, `AWS Bedrock`) inside classical search and sequential control algorithms.**

> [User Manual (English)](docs/USER_MANUAL_en.md) | [日本語 README](README_ja.md) | [日本語マニュアル・用語解説](docs/USER_MANUAL_ja.md) | [Technical Report (LaTeX)](paper/main.tex) | [Publishing Playbook](docs/07_publishing_playbook.md)

---

## Install & Quickstart (Zero External Dependencies)

```bash
pip install -e .
cp .env.example .env

# 1. Check provider connectivity (local Strands Decider / Jev / Gemini / OpenAI / Bedrock / mock)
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
| `gemini` | Google Gemini REST API (`GEMINI_API_KEY`) | stdlib only |
| `openai_compat` | OpenAI / Ollama / vLLM / OpenRouter (`/v1/chat/completions`) | stdlib only |
| `bedrock` | Amazon AWS Bedrock Converse API (`AWS_REGION`) | optional (`pip install ".[aws]"`) |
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
- **Live RTX 3060 (`strands-decider-e2b`, bf16 ~9.8GB VRAM) on Python 3.13 Stdlib (505 `.py` files, $B=179$, $N=40$ queries)**:
  - **Positive ($N=28$)**: `SQLite FTS5` R@1 `0.607` vs `System 1 (No SPRT)` R@1 `0.321` (McNemar $p = 0.057$; `0ms` index build).
  - **Negative SPRT Ablation ($N=12$)**: Beta SPRT achieved **100% early-stop rate**, cutting API calls `50.58 -> 19.00` (**-62.4%**, Wilcoxon $p = 0.0025$) — while revealing that aggressive $(\theta_0=0.20, \theta_1=0.75)$ causes `0.714` false-rejection on positive queries before backtracking.

## Documentation

- [docs/USER_MANUAL_en.md](docs/USER_MANUAL_en.md) : User Manual (English)
- [docs/USER_MANUAL_ja.md](docs/USER_MANUAL_ja.md) : User Manual & Glossary (Japanese)
- [README_ja.md](README_ja.md) : Japanese README
- [docs/01_research_plan.md](docs/01_research_plan.md) : Research plan & roadmap
- [docs/02_market_and_gap_survey.md](docs/02_market_and_gap_survey.md) : Literature & gap survey
- [docs/03_algorithm_catalog.md](docs/03_algorithm_catalog.md) : Algorithm specifications
- [docs/04_benchmark_report.md](docs/04_benchmark_report.md) : Benchmark report (Synthetic + Live RTX 3060)
- [docs/05_publication_drafts.md](docs/05_publication_drafts.md) : Reddit / Zenn publication drafts
- [docs/06_formal_verification_plan.md](docs/06_formal_verification_plan.md) : Formal propositions & verification plan
- [docs/07_publishing_playbook.md](docs/07_publishing_playbook.md) : Self-contained publishing playbook (GitHub / Zenodo / Zenn / Reddit / dev.to / HF)
- [paper/main.tex](paper/main.tex) : Technical Report (LaTeX / Zenodo & arXiv ready)
