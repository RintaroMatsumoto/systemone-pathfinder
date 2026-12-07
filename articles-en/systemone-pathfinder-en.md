---
title: "When Does Vectorless Tree Search with Calibrated System 1 Decision Models Work?"
published: false
description: "Mathematical failure boundaries, scale unification, Beta-density SPRT, dual-mode bisect, and 6-experiment revalidation (System 1 vs Sparse/Dense LLM vs Dense/Hybrid RAG & FTS5 + filename-masked ablation) on 505 Python stdlib files."
tags: ai, llm, python, rag
canonical_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

Most people use non-autoregressive **System 1 decision models** (`Strands Decider v2`, `Jev`, `Laya` via `/v1/systemone`) as single-shot `if/else` routers or guardrails. I built a zero-dependency Python framework (**[systemone-pathfinder](https://github.com/RintaroMatsumoto/systemone-pathfinder)**) to test using their calibrated probabilities as additive `-log(p)` edge costs inside classical search and sequential control — and to pin down the **exact mathematical and empirical failure boundaries**.

## 1. Four Mathematical Traps We Uncovered

1. **Cross-Batch Normalization Paradox (`B > batch_size`)**: Splitting large directories into local `choice` batches forces `max(p) >= 1/|batch|` by the pigeonhole principle. At `B=32, m=10` (remainder `r=2`), local `choice` splitting crashed to **R@1 = 0.013** vs **0.662** for globally normalized parallel `noul` (McNemar *p* < 1e-6). Mixing raw marginal `noul` with exclusive `choice` in the same `-log(p)` heap also breaks comparability; parent-level global normalization resolves both.
2. **Renormalized Temperature Scaling**: Parent-wise scaling obeys $g_T(\pi) = \frac{1}{T}g(\pi) + \sum \log Z_T(v_{k-1})$. Because of the partition function term $\log Z_T$, `T > 1` can reverse rankings even between same-depth paths traversing subtrees with different branching factors.
3. **Pseudo-Bernoulli SPRT Violates Jensen's Inequality**: Plugging continuous `noul` probabilities into expected Bernoulli LLR yields $\mathbb{E}_{H_0}[\exp(\Delta\Lambda_t)] < 1$, breaking Wald's error-rate guarantees. Modeling continuous streams with a true **Beta-density ratio** preserves $\mathbb{E}_{H_0}[\exp(\Delta\Lambda_t)] = 1$.
4. **Duplicate Pivot Double-Counting in Bayesian Binary Search**: Re-querying the same pivot with a deterministic model injects zero new information while inflating posterior confidence to 1.0. Prohibiting duplicate pivots and separating `is_here` (`noul`) from binary `before/after` updates restores true $O(\log N)$ Burnashev-Zigangirov scaling (`8.78 -> 15.93` steps across `N = 32 -> 1024` under 10% flip noise).

## 2. Live Benchmarks on Python 3.13 Stdlib (505 `.py` files, $B=179$, $N=100$ queries)

Comparing cloud System 1 (`gemini-decision-1`), autoregressive LLM (`gemini-3.5-flash-lite` under Batched, Dense 179-way, and LATTICE-style Sparse Top-5 JSON), local System 1 (`strands-decider-e2b` on RTX 3060), lexical baselines, and neural Dense/Hybrid RAG (`gemini-embedding-001` + RRF) with positive/negative latency cleanly separated (`experiments/revalidation_summary.json`):

| Method / Condition | Pos R@1 [95% CI] | Lex / Sem | Build (ms) | Pos / Neg (ms) | Out Tok |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `brute_force_grep` ($N=70$) | 0.6714 [0.549, 0.779] | 0.714 / 0.629 | 0.0 | 19.6 / --- | 0 |
| `sqlite_fts5` (BM25, $N=70$) | 0.7429 [0.624, 0.840] | 0.800 / 0.686 | 162.4 | **0.7** / --- | 0 |
| `tfidf_vector_rag` ($N=70$) | 0.5286 [0.406, 0.649] | 0.629 / 0.429 | 283.5 | 8.0 / --- | 0 |
| `dense_embedding_rag` (`gemini-emb-001`) | 0.8857 [0.787, 0.949] | 0.886 / 0.886 | 72,902.7 | 1,218.0 / --- | 0 |
| `hybrid_dense_fts5_rrf` (`Dense+FTS5`) | 0.8714 [0.770, 0.940] | 0.914 / 0.829 | 73,160.7 | 1,218.9 / --- | 0 |
| `gemini-decision-1` Native (View B, $N=100$) | **0.9714** [0.901, 0.997] | 0.943 / **1.000** | **0.0** | 1,285.7 / 13,777.1 | **0** |
| `gemini-3.5-flash-lite` Sparse Top-5 ($N=60$) | 0.9750 [0.868, 0.999] | 1.000 / 0.950 | **0.0** | 4,056.6 / 60,820.0 | 40,952 |
| `gemini-3.5-flash-lite` Dense 179-way ($N=60$) | 0.9250 [0.796, 0.984] | 0.950 / 0.900 | **0.0** | 8,161.7 / 39,066.0 | 182,411 |
| `gemini-3.5-flash-lite` Cond.A ($N=60$) | 0.8750 [0.732, 0.958] | 0.850 / 0.900 | **0.0** | 25,704.9 / 70,218.9 | 230,134 |
| `strands-decider-e2b` Cond.A (Local, $N=60$) | 0.5000 [0.338, 0.662] | 0.400 / 0.600 | **0.0** | 16,652.5 / 18,807.9 | **0** |

- **System 1 vs. Neural RAG & Fair LLMs**: `gemini-decision-1` Native hits **R@1 = 0.9714** (Semantic **1.0000**, 0 output tokens), beating `SQLite FTS5` (*p* = 0.000402) and exceeding `Dense/Hybrid RAG` (`0.8857` / `0.8714`) at virtually the same query latency (`1.29 s` vs `1.22 s`) while avoiding 72.9 s upfront indexing (**break-even $Q^* = 267\text{--}1,095$ queries**). Against fair LATTICE-style `Sparse Top-5` and `Dense` LLM judges, System 1 is **3.2–6.3x faster** on positive queries (*p* < 1e-6).
- **Beta-Density SPRT ($N=100$)**: **100% negative early-stop rate**, cutting negative API calls by **88.17%–90.82%** (`29.03 -> 2.67`, *p* = 2e-6) and all-query mean latency to **1.49 s** at **0.0% FRR**.
- **True `transition`-Mode Bisect & Filename-Masked Ablation (Exp 4 & Exp 6)**: All 3 models hit **100.0% exact match (45/45)** across $N \in \{32, 64, 128\}$ with 0 duplicate pivots (local `strands-decider-e2b` fastest at `1.63–2.16 s`, \$0). Masking all directory/file names to opaque IDs (`mod_0001.py`) collapsed raw line-1 summaries to **R@1 = 0.4500**, while 0 ms AST summarization restored **R@1 = 0.8500 (+40.0 pt, *p* = 0.000402)** and halved latency (*p* = 0.000624).

Full code, synthetic verification (`H1`–`H5`), and LaTeX technical report (`paper/main.tex`): **[github.com/RintaroMatsumoto/systemone-pathfinder](https://github.com/RintaroMatsumoto/systemone-pathfinder)**
