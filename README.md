# System 1 Pathfinder

[![CI](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml/badge.svg)](https://github.com/RintaroMatsumoto/systemone-pathfinder/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Zero-dependency Python framework & mathematical study for using calibrated System 1 decision models (`Strands Decider v2` / `Jev` / `Laya` via `/v1/systemone`) as evaluation functions inside classical search and sequential control algorithms.**

> Technical Report (LaTeX): [paper/main.tex](paper/main.tex) | Japanese Docs: [docs/](docs/01_research_plan.md)

## Key Algorithms (`experiments/systemone_pathfinder/`)

1. **Scale-Unified RAG-less Tree / Graph Search (`tree_search.py`, `calibration.py`, `heuristics.py`)**:
   - Converts calibrated probabilities into additive $-\log(p)$ costs over Min-Heap best-first search with DAG relaxation (`best_g`), optional `beam_width`, and leaf $h(\text{leaf})=0$ heuristic mode.
   - `scoring_mode="normalized"` (default) keeps a unified sum-to-1 transition scale across $B=1$ (`p=1.0`), $2 \le B \le 12$ (`choice`), and $B > 12$ (10-question parallel `noul` batches followed by parent-level global temperature normalization).
2. **Burnashev-Zigangirov Bayesian Binary Search (`binary_bayes.py`)**:
   - Duplicate-free $O(\log N)$ change-point search over ordered histories (changelogs, logs, `git bisect`), separating `is_here` (`noul`) direct hits from binary `before`/`after` updates.
3. **Beta-Density SPRT Early Stopping (`sprt.py`)**:
   - Exact likelihood-ratio test over continuous `noul` streams preserving $\mathbb{E}_{H_0}[\exp(\Delta\Lambda_t)] = 1$, integrated directly into `Pathfinder`.
4. **Active Information-Gain Search (`akinator.py`)** & **Non-Parametric Stats (`stats.py`)**:
   - Shannon mutual-information question selection, McNemar exact test, Wilcoxon signed-rank test, and Clopper-Pearson / Bootstrap 95% CIs.

## Verification & Benchmark Highlights

- **Unit & Mathematical Identity Tests**: 14/14 passing (`test_pathfinder.py`).
- **Controlled Synthetic Verification (`synthetic_verification.py`, fixed-seed reproducible)**:
  - **H1 (Asymmetric Bias Collapse)**: R@1 stays `1.000` across depths $d=2\dots 8$ when calibrated, vs.\ collapse `1.000 -> 0.240 -> 0.040 -> 0.000` under asymmetric false-branch overconfidence (McNemar $p < 10^{-5}$).
  - **H2 (Cross-Batch Paradox)**: At $B=32, m=10$, local `choice` splitting crashes to R@1 `0.013` vs `0.662` for globally normalized `noul` (McNemar $p < 10^{-6}$).
  - **H3 (Observability Phase Transition)**: Raising parent-label opacity $\rho = 0.0 \to 0.8$ on $4^4=256$ leaves blows up expansions `4.00 -> 54.86` (Wilcoxon $p < 10^{-6}$).
  - **H4 (Beta SPRT)**: Over 500 trials ($\alpha=0.05, \beta=0.10$), empirical Type I/II error rates stay within bounds (`0.016 / 0.054`).
  - **H5 (Binary Bayes $O(\log N)$)**: Under 10% flip noise ($N=32 \to 1024$), mean steps scale logarithmically (`8.78 -> 15.93`) with `95-100%` accuracy and `0` duplicate pivots.
- **Live RTX 3060 (`strands-decider-e2b`, bf16 ~9.8GB VRAM) on Python 3.13 Stdlib (505 `.py` files, $B=179$, $N=40$ queries)**:
  - **Positive ($N=28$)**: `SQLite FTS5` R@1 `0.607` vs `System 1 (No SPRT)` R@1 `0.321` (McNemar $p = 0.057$; `0ms` index build).
  - **Negative SPRT Ablation ($N=12$)**: Beta SPRT achieved **100% early-stop rate**, cutting API calls `50.58 -> 19.00` (**-62.4%**, Wilcoxon $p = 0.0025$) — while revealing that aggressive $(\theta_0=0.20, \theta_1=0.75)$ causes `0.714` false-rejection on positive queries before backtracking.

## Quickstart

```bash
cp .env.example .env
py -m unittest discover -s experiments -p "test_*.py" -v
py experiments/synthetic_verification.py
py experiments/run_poc.py --mode mock --root "." --query "calibration drift" --verbose
```

## Documentation

- [docs/01_research_plan.md](docs/01_research_plan.md) : Research plan & roadmap
- [docs/02_market_and_gap_survey.md](docs/02_market_and_gap_survey.md) : Literature & gap survey
- [docs/03_algorithm_catalog.md](docs/03_algorithm_catalog.md) : Algorithm specifications
- [docs/04_benchmark_report.md](docs/04_benchmark_report.md) : Benchmark report (Synthetic + Live RTX 3060)
- [docs/05_publication_drafts.md](docs/05_publication_drafts.md) : Reddit / Zenn publication drafts
- [docs/06_formal_verification_plan.md](docs/06_formal_verification_plan.md) : Formal propositions & verification plan
- [docs/07_publishing_playbook.md](docs/07_publishing_playbook.md) : Self-contained publishing playbook (GitHub / Zenodo / Zenn / Reddit / dev.to / HF)
- [paper/main.tex](paper/main.tex) : Technical Report (LaTeX / Zenodo & arXiv ready)
