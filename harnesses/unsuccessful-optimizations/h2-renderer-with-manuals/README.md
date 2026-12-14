# H2 renderer with manuals

This ablation measures the Markdown-to-Word renderer on its own. It is Harness 2
with `render_docx` added and nothing taken away: the same agent, skill manuals,
tools, budgets, five-minute prompt cache, and the baseline system prompt,
unchanged. The instruction for calling the tool lives in the tool description,
so the recorded `system_prompt_sha256` is identical to Harness 2's and the tool
set is the only difference between the two arms.

The agent keeps both routes to a Word file: the manuals still describe the DOCX
skill's `generate_from_md.py`, and `render_docx` runs the same script in one
validated step. Which one it chooses is part of the measurement.

Harness 3 cut agent cost about 36% against Harness 2 while removing the shell,
the manuals, and the bash build loop together. The h3-renderer-with-shell run
stayed close to Harness 3's cost and wall time. In three paired suites, adding
just the renderer cut agent cost by 8.3% and time by 9.6%, with six fewer
criteria passed on average. [Paired results](../../../docs/results/index.html#optimizations)

```bash
uv run --locked python -m evaluation.run_suite \
  --harness h2-renderer-with-manuals \
  --model us.anthropic.claude-sonnet-5-5 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'A Markdown-to-DOCX renderer cuts build-loop cost even when the shell and manuals stay' \
  --change-description 'Harness 2 with render_docx added; prompt, manuals and tools otherwise unchanged' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000
```

Summarize and build the dashboard as in the [Harness 2 guide](../../harness-2/README.md),
with the recorded result ID `--harness harness-7` and Harness 2 as the baseline.
