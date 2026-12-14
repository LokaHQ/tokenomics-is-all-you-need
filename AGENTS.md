# Repository guide

## Goal

Benchmark a tool-using agent on legal document work and improve the economics
of each run. Measure rubric accuracy, latency, and model cost. Use Harness 1
as this repo's baseline for experiments in context and memory, model selection
and routing, tool design, and deterministic processing.

## Layout

| Path | Purpose |
| --- | --- |
| [`tasks/`](tasks/README.md) | Ten imported Harvey LAB tasks with instructions, source documents, and grading rubrics. The task README records provenance and licensing. |
| [`harnesses/harness-1/`](harnesses/harness-1/README.md) | Strands Agents SDK baseline, system prompt, and Harvey DOCX, XLSX, and PPTX runtime skills. |
| [`sandbox/`](sandbox/README.md) | Shared Docker execution and document handling. Agent tools run offline with read-only task inputs. |
| [`evaluation/`](evaluation/run_eval.py) | Grades deliverables against individual criteria with one or two Bedrock judges and records the result of each check. |
| [`tests/`](tests/) | Offline regression tests. Docker tests use the pinned local image. |
| `results/` | Git-ignored run artifacts, including configuration, transcripts, metrics, deliverables, and scores. |
| [`.agents/skills/`](.agents/skills/) | Shared coding-agent skills. Codex and Claude skill directories link here. |

## Benchmark work

- Preserve imported tasks and source files byte for byte. Keep rubric criteria
  and judge feedback out of the candidate agent's prompts, tools, and memory.
  Keep task-specific state within its run. Record any cache policy that affects
  a comparison.
- Keep the baseline reproducible. For each experiment, record the hypothesis
  and what changed. Hold the task set, judge identities and settings, and
  execution budgets constant unless one is the variable being tested.
- Report quality as checks passed out of total checks. Include wall-clock time and
  input and output tokens. When reporting estimated cost, state the model
  pricing and cache assumptions. Account for judge cost separately. Use
  `comparison_eligible` to exclude infrastructure and grading failures from
  quality aggregates. Report those failures separately.
- Reuse Strands SDK components and shared sandbox code. Keep harness-specific
  prompts, tools, and routing with the harness. Consult the
  [Strands coding skill](.agents/skills/strands/SKILL.md) and verify
  version-sensitive APIs against [`uv.lock`](uv.lock) and the installed SDK.

## Run and verify

Use Python 3.12 with `uv`. Follow the [Harness 1 run and evaluation guide](harnesses/harness-1/README.md)
for the pinned sandbox image, Bedrock configuration, and CLI commands.
Use scripted models and judges for local verification. Run live Bedrock
checks when authorized.

```bash
uv sync --locked
uv run --locked --offline python -m pytest -q -m 'not live'
uv lock --check --offline
```

Run pre-commit on changed files with `uv run --locked pre-commit run --files`
followed by the paths.
