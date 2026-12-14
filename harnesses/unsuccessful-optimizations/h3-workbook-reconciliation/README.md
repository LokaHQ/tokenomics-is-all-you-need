# H3 workbook reconciliation

This experiment adds `reconcile_workbook` to Harness 3. It matches spreadsheet
rows by key and checks whether summary counts and sums agree with the detail
rows. It returns cell references so the agent can cite the discrepancy.
The renderer, prompt and five-minute cache policy stay the same.

## Run the suite

```bash
uv run --locked python -m evaluation.run_suite \
  --harness h3-workbook-reconciliation \
  --model us.anthropic.claude-sonnet-5-5 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'Deterministic workbook checks reduce reconciliation work' \
  --change-description 'Harness 3 with the workbook reconciliation tool' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000
```

Reports use the result ID `harness-4-reconciliation`. The recorded suite
passed 381 of 425 criteria with $11.40 in agent spend and 77.6 minutes of
agent time. [Recorded comparison](../../../docs/results/index.html#optimizations)
