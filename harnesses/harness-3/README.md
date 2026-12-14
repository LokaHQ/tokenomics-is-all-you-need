# Harness 3 · Deterministic rendering

Harness 3 tests deterministic document rendering. In Harness 1, the bash
build, validate, and patch loop took about 39% of model time and a third of
output tokens. Harness 3 is Harness 2 without `bash`: the agent writes Markdown
with `write` and `edit`, and `render_docx` converts it with the DOCX skill's
Pandoc script and validates the file in the sandbox. The other tools are
unchanged: `read`, `write`, `edit`, `read_document`, `glob`, `grep`, and `finish`.

Two things change together, because the skill manuals describe shell scripts
the agent can no longer run: the tool set, and the system prompt, which drops
the manuals and documents `render_docx` instead. Without a shell the agent
cannot run calculations or inspect spreadsheets with pandas; `read_document`
still extracts spreadsheet text.

Follow the [setup and pricing guide](../../docs/baseline-run.md) first. Add
`--dry-run` to preview the commands without incurring model charges.

```bash
uv run --locked python -m evaluation.run_suite \
  --harness harness-3 \
  --model us.anthropic.claude-sonnet-5-5 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'A fixed Markdown-to-DOCX renderer cuts build-loop time without reducing accuracy' \
  --change-description 'Harness 2 without bash or skill manuals, with a render_docx tool' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000
```

Reports use the stable result ID `harness-4`, matching the
[three measured Sonnet suites](../../docs/results/index.html#progression).
