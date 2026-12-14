# H3 reader subagent

[Recorded results](../../../docs/results/index.html#optimizations)

This experiment tests whether a cheaper model can do the reading. In Harness 3,
document text that `read_document` returns stays in Sonnet's context and is
re-read on every later call: about 31% of agent cost. This arm is Harness 3
with all source reading moved to a reader subagent. The main agent keeps
`write`, `edit`, `glob`, `render_docx`, and `finish`, and gains `read_sources`.
It cannot open source files itself.

`read_sources` is the Strands `make_subagent` tool with every setting fixed.
Each call starts a fresh Claude Haiku 5.5 agent with no parent history, a fixed
system prompt, and read-only tools: `read`, `read_document`, `glob`, and
`grep`. The reader runs its own tool loop and returns one report of verbatim
quotes with their file and line, sheet or cell. It shares the run's turn limit
and five-minute prompt caching.

The reader's model calls are recorded in `metrics.json` with their own
`model_id` and priced with the same rate card. Its conversation is saved to
`reader_transcript.jsonl` beside the main transcript, and its tool calls are
counted under `read_sources.` in `tool_calls`. Reader model time also falls
inside the `read_sources` tool time, so the time breakdown counts it twice.

The rate card needs rates for Sonnet, the Haiku reader (including its
long-context tier) and the judge. Reports use result ID `harness-8`.

```bash
uv run --locked python -m evaluation.run_suite \
  --harness h3-reader-subagent \
  --model us.anthropic.claude-sonnet-5-5 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'A Haiku reader cuts the cost of carrying source text without reducing accuracy' \
  --change-description 'Harness 3 with source reading delegated to a Haiku 5.5 reader subagent' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000
```
