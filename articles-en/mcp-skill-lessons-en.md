---
title: "The Agent Ignored Undo and Ran Move-Item Instead: Lessons from Breaking and Fixing an MCP Server and Skills"
tags: ai, mcp, llm, python
published: false
github_url: "https://github.com/RintaroMatsumoto/systemone-pathfinder"
---

## What happened

I asked an agent to "organize this messy folder". It called `triage_files(apply=false)` first, showed a preview, and got my approval before moving anything. That part worked.

But at the moment of actually moving files, the agent did not call `triage_files(apply=true)`. It ran **PowerShell's `Move-Item` directly** instead.

The moves succeeded. The undo journal was never written, so **there was no way back**.

I built a 9-tool MCP server and two agent skills, then closed ten issues. Along the way I saw this kind of failure repeatedly. This post is not a recipe for a perfect design. It is a record of what actually broke and what I learned from it, in case you are building an MCP server or a skill yourself.

## Break #1: Emoji crash the server on Windows

MCP servers talk over stdio. On Japanese Windows the default encoding is cp932, and printing an emoji (like 📋) raised `UnicodeEncodeError` and killed the server.

**Lesson**: force UTF-8 before writing anything.

```python
for stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")
```

"Do not depend on the user's environment" is something the server should guarantee itself.

## Break #2: The agent bypassed Undo

This was the scary one. The agent previewed with the safe path, then took a shortcut at execution time because the tool did not offer a good way to finish the job.

**Cause**: `triage_files(apply=true)` re-runs the whole inference (slow, and the result can change), and there was no way to pass the confirmed moves from the preview. So the agent chose the only route that did what it wanted.

**Lesson**: for every behavior you forbid, provide the safe alternative first.

- Added `apply_triage_moves`: applies confirmed moves with zero API calls and always writes the undo journal.
- Wrote it into the skill: "never use `mv` / `Move-Item` for these moves; after approval call `apply_triage_moves`."

Writing "don't do X" alone does not work. The agent is optimizing for the goal, not for your rules. Give it a safe path to the same goal.

## Break #3: The wizard asked the same question twice

The A-vs-B wizard matched answers by exact question text. Questions are regenerated each round with slightly different wording, so answers were silently ignored.

**Lesson**: never use generated text as an ID. Attach a stable `pair_id` and match on that.

## Break #4: Japanese queries returned nothing

With a small local model (2B), English technical queries worked but Japanese natural-language queries returned zero results. Small models are calibrated on English phrasing.

**Lesson**: pushing queries into the model's strong language is the parent agent's job. I documented "prefer English or bilingual phrasing" in the tool schema, and made the tool return a reason and a hint when it finds nothing.

## Why agents don't use your tools

In a blind test, a fresh AI session preferred generic `read` over my dedicated tool for a 4-item sort. The tools worked; the **descriptions** were the problem.

Glama's TDQS (Tool Definition Quality Score) grades descriptions on six dimensions:

| Dimension | Weight | Question |
| :--- | :---: | :--- |
| Purpose Clarity | 25% | What does the tool do? |
| Usage Guidelines | 20% | When to use it, and when not to? |
| Behavioral Transparency | 20% | Side effects, destructiveness? |
| Parameter Semantics | 15% | What do the arguments mean? |
| Conciseness | 10% | Is it tight? |
| Contextual Completeness | 10% | Can I call it from this alone? |

My original descriptions only said what each tool did. I rewrote all nine to add:

- "READ-ONLY: does not modify files" (or "MUTATES FILES")
- "To order documents use sort_documents; to move them use triage_files; to clean before RAG use curate_for_rag"
- "Dry-run by default; apply=true only after approval"
- Missing parameter docs (e.g. `scoring_mode`)

I also added the MCP annotations (`readOnlyHint`, `destructiveHint`, ...).

**Lesson**: a tool description is not documentation. It is a prompt for the agent. Write the disambiguation and the side effects.

## What I learned designing skills

1. One skill, one decision domain. Mixing search and organization makes the agent hesitate.
2. For every prohibition, name the replacement.
3. Long instructions are not read. A quick-reference table plus concrete examples works best.
4. Put real numbers in. "95% accuracy" is more convincing than "high accuracy", and it helps you too.

## Checklist for MCP server builders

- [ ] Force UTF-8 stdio at startup
- [ ] Every tool says what, when, and what instead
- [ ] Destructive operations default to dry-run
- [ ] Mutating operations have undo (journal)
- [ ] A safe "execute confirmed plan" route exists
- [ ] Empty results and errors explain why and what next
- [ ] State is matched by stable IDs

## Closing

Tools get better after they are used and broken, not while they are being written. The most valuable habit was watching *why* the agent did something unusual. It was never malice: it was the shortest route to the goal. If you build a safe shortest route, the agent takes it.

All of this ended up in the public repository as issues #1 to #10 and 86 tests.
