---
title: "When Does Vectorless Tree Search with Calibrated System 1 Decision Models Work?"
published: false
description: "Mathematical failure boundaries, scale unification, Beta-density SPRT, and live RTX 3060 benchmarks on 505 Python stdlib files."
tags: ai, llm, python, rag
canonical_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

Most people use non-autoregressive **System 1 decision models** (`Strands Decider v2`, `Jev`, `Laya` via `/v1/systemone`) as single-shot `if/else` routers or guardrails. I built a zero-dependency Python framework (**[systemone-pathfinder](https://github.com/RintaroMatsumoto/systemone-pathfinder)**) to test using their calibrated probabilities as additive `-log(p)` edge costs inside classical search and sequential control — and to pin down the **exact mathematical and empirical failure boundaries**.

## 1. Four Mathematical Traps We Uncovered

1. **Cross-Batch Normalization Paradox (`B > batch_size`)**: Splitting large directories into local `choice` batches forces `max(p) >= 1/|batch|` by the pigeonhole principle. At `B=32, m=10` (remainder `r=2`), local `choice` splitting crashed to **R@1 = 0.013** vs **0.662** for globally normalized parallel `noul` (McNemar *p* < 1e-6). Mixing raw marginal `noul` with exclusive `choice` in the same `-log(p)` heap also breaks comparability; parent-level global normalization resolves both.
2. **Renormalized Temperature Scaling**: Parent-wise scaling obeys $g_T(\pi) = \frac{1}{T}g(\pi) + \sum \log Z_T(v_{k-1})$. Because of the partition function term $\log Z_T$, `T > 1` can reverse rankings even between same-depth paths traversing subtrees with different branching factors.
3. **Pseudo-Bernoulli SPRT Violates Jensen's Inequality**: Plugging continuous `noul` probabilities into expected Bernoulli LLR yields $\mathbb{E}_{H_0}[\exp(\Delta\Lambda_t)] < 1$, breaking Wald's error-rate guarantees. Modeling continuous streams with a true **Beta-density ratio** preserves $\mathbb{E}_{H_0}[\exp(\Delta\Lambda_t)] = 1$.
4. **Duplicate Pivot Double-Counting in Bayesian Binary Search**: Re-querying the same pivot with a deterministic model injects zero new information while inflating posterior confidence to 1.0. Prohibiting duplicate pivots and separating `is_here` (`noul`) from binary `before/after` updates restores true $O(\log N)$ Burnashev-Zigangirov scaling (`8.78 -> 15.93` steps across `N = 32 -> 1024` under 10% flip noise).

## 2. Live Benchmark on Python 3.13 Stdlib (RTX 3060, 505 `.py` files, $N=40$ queries)

Running `strands-decider-e2b` (bf16, ~9.8GB VRAM) on 28 positive intent-based queries and 12 negative queries (30%):

| Method | R@1 [95% CI] | R@3 | Build (ms) | Search (ms) |
| :--- | :---: | :---: | :---: | :---: |
| `brute_force_grep` | 0.357 [0.186, 0.559] | 0.643 | 0.0 | 18.9 |
| `sqlite_fts5` (BM25) | **0.607** [0.406, 0.785] | **0.893** | 3745.2 | **0.7** |
| `tfidf_vector_rag` | 0.214 [0.083, 0.410] | 0.643 | 255.1 | 8.5 |
| `system1_pathfinder_no_sprt` | 0.321 [0.159, 0.524] | 0.321 | **0.0** | 19552.0 |
| `system1_pathfinder_sprt` | 0.214 [0.083, 0.410] | 0.214 | **0.0** | 10143.3 |

- **Negative Queries ($N=12$)**: Beta-density SPRT achieved a **100% early-stop rate**, cutting API calls from **50.58 -> 19.00 (-62.4%, Wilcoxon *p* = 0.0025)** — though aggressive $(\theta_0=0.20, \theta_1=0.75)$ also prematurely halted 71.4% of positive queries before Min-Heap backtracking could recover.
- **Takeaway**: Use lexical/hybrid RAG for opaque source trees (where first lines are license headers/imports) and flat logs. Use System 1 for zero-index exploration of semantically structured docs, natural-language `git bisect` over ordered histories, and statistical early-stopping brakes with conservatively tuned SPRT thresholds.

Full code, synthetic verification (`H1`–`H5`), and LaTeX technical report (`paper/main.tex`): **[github.com/RintaroMatsumoto/systemone-pathfinder](https://github.com/RintaroMatsumoto/systemone-pathfinder)**
