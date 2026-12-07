# User Manual — System 1 Pathfinder (`sys1-find`)

**System 1 Pathfinder** is a zero-dependency Python library, CLI tool (`sys1-find`), and built-in MCP (Model Context Protocol) server that turns calibrated **System 1 decision models** into evaluators for classical search and sequential control algorithms—without building a Vector DB or embedding index.

---

## 1. Adopted Algorithms (Final Architecture)

1. **Scale-Unified RAG-less Tree / Graph Search (`Pathfinder`)**
   - Converts calibrated probabilities $p$ into additive edge costs $w = -\log(p)$ and explores directories, docs, or DAGs using a Min-Heap (Dijkstra / Heuristic Best-First Search).
   - **Unified Probability Scale**: Uses exact transition probability `1.0` for single-child branches ($B=1$), `choice` for $2 \le B \le 12$, and 10-question parallel `noul` batches followed by **parent-level global temperature normalization** for $B > 12$.
   - **Backtracking**: When a leaf node fails the `noul` sufficiency check (`stop_threshold`), the Min-Heap automatically backtracks to the next best branch.

2. **Burnashev-Zigangirov Bayesian Binary Search (`ProbabilisticBinarySearch`)**
   - An $O(\log N)$ "natural-language `git bisect`" over ordered histories (changelogs, engineering logs, git commits).
   - Evaluates each pivot at most once (preventing deterministic double-counting) and separates direct match checks (`is_here` via `noul`) from binary directional updates (`before` vs `after` clipped by error floor $\eta$).

3. **Beta-Density SPRT Early Stopping (`SPRTMonitor`)**
   - Accumulates log-likelihood ratios over continuous `noul` probability streams using a Beta density ratio ($H_0: \mathrm{Beta}(a_0, b_0)$ vs $H_1: \mathrm{Beta}(a_1, b_1)$) so $\mathbb{E}_{H_0}[\exp(\Delta\Lambda_t)] = 1$ holds strictly.
   - Stops hopeless searches early (`ACCEPT_H0`) to save API calls and latency.

4. **Active Information-Gain Search (`AkinatorSearcher`)**
   - Builds a likelihood matrix $P(q_j=\text{yes}\mid h_i)$ in parallel batches and greedily selects the question maximizing Shannon mutual information.

---

## 2. Installation

Requires **Python 3.10+** (zero external dependencies for core features):

```bash
git clone https://github.com/RintaroMatsumoto/systemone-pathfinder.git
cd systemone-pathfinder
pip install -e .
```

If you plan to use **Amazon AWS Bedrock**, install the optional extra:

```bash
pip install -e ".[aws]"
```

---

## 3. Configuring Local & Cloud Providers

Copy `.env.example` to `.env` (or export environment variables) and set `DECIDER_PROVIDER`:

| `DECIDER_PROVIDER` | Use Case | Required Variables |
| :--- | :--- | :--- |
| `systemone` *(default)* | Local **Strands Decider v2 / Laya**, or Cloud **Jev** | `DECIDER_ENDPOINT`, `DECIDER_MODEL`, (`DECIDER_API_KEY` if cloud) |
| `gemini` | **Google Gemini** REST API | `GEMINI_API_KEY` (or `DECIDER_API_KEY`), `DECIDER_MODEL` |
| `openai_compat` | **OpenAI / Ollama / vLLM / OpenRouter** | `DECIDER_ENDPOINT`, `DECIDER_MODEL`, `OPENAI_API_KEY` |
| `bedrock` | **Amazon AWS Bedrock** | `AWS_REGION`, `DECIDER_MODEL` (plus AWS credentials) |
| `mock` | Offline testing & CI | None |

You can also override settings on the fly with `--provider`, `--endpoint`, and `--model`.

---

## 4. Usage Guide

### A. Command Line (`sys1-find`)

1. **Check connectivity**:
   ```bash
   sys1-find health --json
   ```
2. **Search an unindexed repository or docs folder**:
   ```bash
   sys1-find tree --root ./my-project --query "Where is rate limiting implemented?" --json
   ```
   Useful flags: `--top-k 3`, `--sprt` (enable conservative Beta SPRT early stopping), `--beam-width 20`, `--scoring-mode noul_independent`.
3. **Find a change point in Git history or Markdown logs**:
   ```bash
   # Search recent 50 git commits
   sys1-find bisect --git-log --repo ./my-project --max-commits 50 --query "Switched to async HTTP client" --json

   # Search a Markdown changelog/log split by '## ' headings
   sys1-find bisect --file CHANGELOG.md --query "Dropped latency below 200ms" --json
   ```

### B. MCP Server for Coding Agents (`sys1-find mcp`)

Add the following block to your MCP client config (Claude Code, Cursor, OpenCode, Antigravity, etc.):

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

Exposed MCP tools: `search_tree`, `bisect_history`, and `health_check`.

### C. Python Library API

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

# 1. Tree search with conservative Beta SPRT
finder = Pathfinder(
    client=client,
    adapter=FileSystemTreeAdapter("."),
    sprt_monitor=SPRTMonitor(theta0=0.35, theta1=0.55),
)
res = finder.search("Where is calibration handled?", root_id=".", top_k=1)

# 2. Bayesian binary search
pbs = ProbabilisticBinarySearch(client=client)
b_res = pbs.search("First release using Strands Decider", items=release_notes, labels=versions)
```

---

## 5. Troubleshooting

- **`sys1-find` command not found**: Ensure Python's `Scripts/` (Windows) or `bin/` (Linux/macOS) is on `PATH`, or invoke via `python -m systemone_pathfinder.cli ...`.
- **Slow root expansion on huge flat folders**: When a directory has $> 12$ items, `Pathfinder` evaluates 10 items per `noul` batch. Keep hierarchies grouped into meaningful subfolders where possible.
- **High false-rejection with `--sprt`**: Use conservative thresholds (`theta0=0.35, theta1=0.55`) rather than aggressive ones (`0.20 / 0.75`) when searching positive targets that need backtracking.
