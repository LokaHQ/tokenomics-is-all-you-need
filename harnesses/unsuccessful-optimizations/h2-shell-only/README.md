# H2 shell-only

[Recorded results](../../../docs/results/index.html#optimizations)

The h2-shell-only ablation tests whether the agent needs the structured file tools. It is
Harness 2 (same agent, skill manuals, budgets, and five-minute prompt cache)
with only three tools: `bash`, `read_document`, and `finish`. In the Harness 1
baseline, `grep` and `edit` were never called and `write`, `glob`, and `read`
were rare; most work already went through `bash`.

The system prompt differs from Harness 2 only where it names the removed tools.
`config.json` records the tool list.

```bash
uv run --locked python -m evaluation.run_suite \
  --harness h2-shell-only \
  --model us.anthropic.claude-sonnet-5-5 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'Removing unused structured file tools keeps quality and reduces calls' \
  --change-description 'Harness 2 with only bash, read_document, and finish' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000
```

Summarize and build the dashboard as in the [Harness 2 guide](../../harness-2/README.md),
with the recorded result ID `--harness harness-3` and Harness 2 as the baseline.
