# Harness 4 · Haiku

This runner fixes the model to Claude Haiku 5.5 and shares the
[Harness 3 renderer's](../harness-3/README.md) prompt, tools, and
five-minute cache configuration. Use a rate card with the Haiku long-context
tier to reproduce the priced results.

Follow the [setup and pricing guide](../../docs/baseline-run.md) first. Add
`--dry-run` to preview the commands without incurring model charges.

```bash
uv run --locked python -m evaluation.run_suite \
  --harness harness-4 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'Haiku lowers cost and runtime with the renderer configuration' \
  --change-description 'Harness 3 with Claude Haiku 5.5 as the agent model' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000
```

New runs use `harness-4-haiku` as the reporting ID. The original Haiku suite,
`20261124T202424Z-harness-4-haiku-r1`, was recorded under `harness-4`.
Its agent cost was recalculated with long-context pricing for the
[model-routing report](../../docs/results/index.html#progression).
