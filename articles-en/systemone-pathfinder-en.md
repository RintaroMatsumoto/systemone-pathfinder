---
title: "Vectorless Tree Search vs. RAG & LLMs: Where Calibrated System 1 Models Actually Win"
published: true
description: "Conclusion-first breakdown of 6 live benchmarks (505 Python stdlib files): System 1 (gemini-decision-1) vs Sparse/Dense LLMs vs Dense/Hybrid RAG & FTS5, plus a filename-masked ablation and glossary."
tags: ai, llm, python, rag
canonical_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

## TL;DR — What We Actually Found

Can an AI find the right file in a 505-file codebase **without building a Vector DB first**?

I tested non-autoregressive **System 1 decision models** (`gemini-decision-1` and local `strands-decider-e2b`)—which return calibrated probabilities directly with **zero output tokens**—against an autoregressive LLM (`gemini-3.5-flash-lite`), lexical search (`Grep`, `SQLite FTS5`, `TF-IDF`), and neural `Dense/Hybrid RAG` (`gemini-embedding-001` + RRF) on the Python 3.13 standard library (**505 `.py` files**, 100 queries).

Here is the bottom line first:

1. **Cloud System 1 (`gemini-decision-1`) hits 97.1% R@1 (100% on semantic queries) with 0 ms index build and 0 output tokens.**
   - It beats `Dense Embedding RAG` on accuracy (**97.1% vs 88.6%**) at virtually the same per-query speed (**1.29 s vs 1.22 s**), while skipping the **72.9-second** embedding build. Break-even is **267–1,095 queries** on the same snapshot.
2. **Autoregressive LLMs match accuracy when prompted smartly, but cost 3.2–6.3x more latency and emit tons of tokens.**
   - Even with LATTICE/PageIndex-style `Sparse Top-5` JSON prompting (`97.5%` R@1), `gemini-3.5-flash-lite` is **3.2x slower on positive queries**, **4.4x slower on negative queries** (`60.8 s` vs `13.8 s`), and emits `40,952` output tokens.
3. **A statistical brake (Beta SPRT) cuts "not-found" wasted API calls by 90.8% with 0% harm to valid queries.**
   - Negative-query API calls drop from `29.03 -> 2.67` (`13.78 s -> 1.52 s`), keeping positive R@1 at `97.1%` (**0.0% false rejection**).
4. **Still, `SQLite FTS5` remains unbeatable for static, high-QPS lexical lookups.**
   - FTS5 builds in `162 ms` and searches in `0.73 ms` (break-even $Q^* = 0.13$ queries).

> Code, CLI (`sys1-find`), MCP server, and LaTeX paper (zero external Python dependencies):  
> - GitHub: **[github.com/RintaroMatsumoto/systemone-pathfinder](https://github.com/RintaroMatsumoto/systemone-pathfinder)**  
> - Preprint (Zenodo DOI): **[doi.org/10.5281/zenodo.24972909](https://doi.org/10.5281/zenodo.24972909)**

---

## Quick Decision Guide: Which Tool Should You Pick?

| Use Case | Best Choice | Why |
| :--- | :--- | :--- |
| Static docs/code queried **hundreds of times** | **`SQLite FTS5` / Hybrid RAG** | `162 ms` build, `0.73 ms` search |
| **Dynamic / ephemeral trees** with **zero setup time** | **Cloud System 1 (`gemini-decision-1`)** | Skips `72.9 s` dense indexing, `97.1%` R@1, 0 output tokens |
| Natural-language `git bisect` over release/commit logs | **System 1 (even local 2B works)** | **100% exact match**, fastest on local RTX 3060 (`1.6–2.2 s`) |
| Stopping hopeless agent search loops early | **Beta-Density SPRT** | **90.8% fewer** negative API calls, **0% FRR** |

---

## 1. Benchmark Results on 505 Python Stdlib Files ($B=179$, $N=100$)

To prevent benchmark contamination, we used the Python 3.13 standard library (505 `.py` files, 179 root branches) with three query strata: **35 Lexical**, **35 Semantic** (strictly forbidding target file/folder names), and **30 Negative** (absent topics like Kubernetes, CUDA, React).

To keep the comparison apples-to-apples, positive-query latency and negative-query latency are reported separately (`experiments/revalidation_summary.json`):

| Method / Condition | Pos R@1 [95% CI] | Lex / Sem | Build (ms) | Pos / Neg Latency | Out Tok |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `brute_force_grep` ($N=70$) | 67.1% [0.549, 0.779] | 71.4% / 62.9% | 0.0 | 19.6 ms / --- | 0 |
| `sqlite_fts5` (BM25, $N=70$) | 74.3% [0.624, 0.840] | 80.0% / 68.6% | 162.4 | **0.7 ms** / --- | 0 |
| `tfidf_vector_rag` ($N=70$) | 52.9% [0.406, 0.649] | 62.9% / 42.9% | 283.5 | 8.0 ms / --- | 0 |
| `dense_embedding_rag` (`gemini-emb-001`) | 88.6% [0.787, 0.949] | 88.6% / 88.6% | 72,902.7 | 1,218.0 ms / --- | 0 |
| `hybrid_dense_fts5_rrf` (`Dense+FTS5`) | 87.1% [0.770, 0.940] | 91.4% / 82.9% | 73,160.7 | 1,218.9 ms / --- | 0 |
| **`gemini-decision-1` Native** (View B, $N=100$) | **97.1%** [0.901, 0.997] | 94.3% / **100.0%** | **0.0** | 1,285.7 ms / 13.8 s | **0** |
| `gemini-3.5-flash-lite` Sparse Top-5 ($N=60$) | 97.5% [0.868, 0.999] | 100.0% / 95.0% | **0.0** | 4,056.6 ms / 60.8 s | 40,952 |
| `gemini-3.5-flash-lite` Dense 179-way ($N=60$) | 92.5% [0.796, 0.984] | 95.0% / 90.0% | **0.0** | 8,161.7 ms / 39.1 s | 182,411 |
| `gemini-3.5-flash-lite` Batched Cond.A ($N=60$) | 87.5% [0.732, 0.958] | 85.0% / 90.0% | **0.0** | 25,704.9 ms / 70.2 s | 230,134 |
| `strands-decider-e2b` Cond.A (Local, $N=60$) | 50.0% [0.338, 0.662] | 40.0% / 60.0% | **0.0** | 16,652.5 ms / 18.8 s | **0** |

### Five Key Takeaways
1. **Break-Even vs. Neural RAG ($Q^* = 267\text{--}1,095$)**: System 1 beats `SQLite FTS5` (*p* = 0.000402) and edges out `Dense/Hybrid RAG` (`97.1%` vs `88.6%`/`87.1%`) at the same query speed (`1.29 s` vs `1.22 s`) without paying the `72.9 s` embedding tax.
2. **Speed & Token Advantage over Fair LLMs**: With a flexible JSON parser, `Sparse Top-5` LLM hits `97.5%` R@1, yet System 1 is **3.2x faster on positive queries** (*p* < 1e-6), **4.4x faster on negative queries**, and emits **0 output tokens**.
3. **Beta-Density SPRT Cuts Wasted Loops by 90.8%**: On Exp 3 ($N=100$), aggressive Beta SPRT (`0.20/0.75`) achieves **100% negative early-stop rate**, slashing negative API calls `29.03 -> 2.67` (*p* = 2e-6) and all-query latency `5.03 s -> 1.49 s` with **0.0% false rejection**.
4. **True `transition`-Mode `git bisect` (Exp 4)**: Separating `point` queries from monotonic `transition` boundaries gave **100.0% exact match (45/45)** across all 3 models with 0 duplicate pivots. Local `strands-decider-e2b` was fastest (`1.63–2.16 s`, \$0).
5. **Filename-Masked Ablation Controls Pretraining Memory (Exp 6)**: When we replaced every directory/file name with opaque IDs (`dir_001`, `mod_0001.py`), raw line-1 summaries dropped to **45.0% R@1**. Zero-build on-demand AST summarization restored **85.0% R@1 (+40.0 pt, *p* = 0.000402)** and cut search latency by **47.3%** (*p* = 0.000624).

---

## 2. Under the Hood: Four Mathematical Traps (For Deep-Dive Readers)

Turning calibrated probabilities into $-\log(p)$ edge costs inside classical search breaks in four subtle ways if implemented naively:

1. **Cross-Batch Normalization Paradox (`B > batch_size`)**: Splitting large folders into local `choice` batches forces $\max \hat{p} \ge 1/|b|$ by the pigeonhole principle. Small remainder batches ($r=2$) spike to $\ge 0.50$, letting irrelevant folders beat real candidates (`R@1 = 0.013` vs `0.662` with global `noul` normalization, *p* < 1e-6).
2. **Renormalized Temperature Scaling**: Scaling per parent obeys $g_T(\pi) = \frac{1}{T}g(\pi) + \sum \log Z_T(v_{k-1})$, meaning $T > 1$ can flip rankings across same-depth paths with different branching factors.
3. **Pseudo-Bernoulli SPRT Violates Jensen's Inequality**: Plugging continuous `noul` scores into Bernoulli LLR breaks $\mathbb{E}_{H_0}[\exp(\Delta\Lambda_t)] = 1$. Modeling streams as **Beta-density ratios** restores Wald's exact error bounds.
4. **Duplicate Pivots & Mode Mixing in Binary Search**: Re-querying the same pivot with a deterministic model inflates posterior confidence to 1.0 with zero new evidence. Prohibiting duplicate pivots and separating `point` vs. `transition` modes restores $O(\log N)$ accuracy.

---

## 3. Glossary (Plain-English Explanations)

- **System 1 Decision Model**: A non-autoregressive model (like `gemini-decision-1`, `Strands Decider v2`, `Jev`) that outputs calibrated probabilities directly in one forward pass instead of generating text tokens.
- **`noul` vs. `choice`**: The two core System 1 primitives—`noul` returns an independent Yes/No probability in `[0, 1]`, while `choice` returns a mutually exclusive probability distribution summing to `1.0`.
- **Recall@1 (R@1) / Recall@3 (R@3)**: Fraction of queries where the true file is ranked #1 (`R@1`) or within the top 3 (`R@3`).
- **ECE (Expected Calibration Error) & Brier Score**: Metrics measuring how honest a model's probabilities are (0 = perfectly calibrated). In Exp 1, `gemini-decision-1` scored `0.0216` overall (`0.0010` on branching, `0.0421` on leaves), while local `strands-decider-e2b` showed `0.1638` leaf miscalibration.
- **Dense Embedding RAG & RRF**: Converting documents into 3072-d vectors (`gemini-embedding-001`) for cosine search, optionally fused with BM25 (`SQLite FTS5`) via Reciprocal Rank Fusion (`RRF`).
- **Beta-Density SPRT & FRR**: A statistical stopping rule (Sequential Probability Ratio Test) over continuous `[0, 1]` probabilities that halts hopeless negative searches early without hurting positive accuracy (`FRR` = False Rejection Rate = `0.0%`).
- **Break-Even Query Count ($Q^*$)**: How many queries a static corpus needs before an index's upfront build time pays off ($Q^* = T_{\text{build}} / (T_{\text{sys1}} - T_{\text{rag}})$).
- **AST (Abstract Syntax Tree)**: On-demand structural parsing (0 ms build) that extracts module docstrings and top-level class/function names without reading whole files or building a database.

Full code, CLI, MCP server, and LaTeX paper: **[github.com/RintaroMatsumoto/systemone-pathfinder](https://github.com/RintaroMatsumoto/systemone-pathfinder)**
