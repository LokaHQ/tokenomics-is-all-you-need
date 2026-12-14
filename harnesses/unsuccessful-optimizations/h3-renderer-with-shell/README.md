# H3 renderer with shell

[Recorded results](../../../docs/results/index.html#optimizations)

This ablation tests whether the shell is what Harness 3 could afford to lose. It is
Harness 3 with `bash` restored and nothing else changed: same model, cache,
budgets, and renderer. The tool set is the full baseline set — `bash`, `read`,
`write`, `edit`, `read_document`, `glob`, `grep`, and `finish` — plus
`render_docx`. The skill manuals stay out of the system prompt, so `render_docx`
remains the documented way to produce a Word deliverable, and the prompt differs
from Harness 3 only where it names the shell.

Harness 3 removed the shell, the manuals, and the bash build loop together. It
cut agent cost about 36% against Harness 2 and halved model calls, and dropped
to no all-pass tasks. Without a shell the agent cannot run calculations or
inspect spreadsheets with pandas; three of the four source documents the
Harness 2 suite never opened with an instrumented read tool were `.xlsx`. The
single run with the shell restored cost $10.51 and took 70 minutes, close to
Harness 3’s averages of $10.44 and 68 minutes. A single comparison cannot
establish how much of the difference came from the shell.

```bash
uv run --locked python -m evaluation.run_suite \
  --harness h3-renderer-with-shell \
  --model us.anthropic.claude-sonnet-5-5 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'Restoring the shell recovers spreadsheet work without the build-loop cost' \
  --change-description 'Harness 3 with bash restored; same renderer, prompt, and budgets' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000
```

Summarize and build the dashboard as in the [Harness 2 guide](../../harness-2/README.md),
with the recorded result ID `--harness harness-6` and Harness 3 as the baseline.
