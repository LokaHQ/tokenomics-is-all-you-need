# Harness 2

[Recorded results](../../docs/results/index.html#progression)

Harness 2 tests whether explicit prompt caching reduces the cost and latency of
the Harness 1 agent. It matches Harness 1's system prompt, document skills, tools, sandbox, and
execution defaults. The only agent setting added is Strands
`CacheConfig` with a five-minute TTL for the tools, system prompt, and conversation
prefix. Supported Bedrock models must accept explicit cache checkpoints; the
initial experiment uses `us.anthropic.claude-sonnet-5-5`.

Prompt caching changes billing and prefix processing, not the logical context
length. Cache writes cost more than uncached input, so actual savings depend on
subsequent cache reads before expiry. The SDK places checkpoints in outgoing
requests without modifying the agent's stored conversation. Every task still
starts with a fresh agent, and rubric criteria and judge feedback stay outside
the agent workspace.

## Run one task

Follow the [run guide](../../docs/baseline-run.md) to set up Docker, AWS
credentials and the same rate card as Harness 1. This command calls Bedrock.

```bash
uv run --locked python harnesses/harness-2/run.py \
  --task corporate-ma/compare-matter-plan-against-engagement-letter \
  --model us.anthropic.claude-sonnet-5-5 \
  --region us-east-1 \
  --pricing-file results/pricing.json
```

Results are written under `results/harness-2/<task>/<run>/`. The CLI accepts the
same token and turn limits as Harness 1: 200 turns, 32,768 output tokens per call,
an optional soft total-token budget, and a 600-second agent read timeout. Set
limits explicitly to match the baseline being compared.

## Run the comparison suite

The completed Harness 1 suite `20261118T230319Z-25d6c161` used 128,000 output
tokens per call, rather than the current default. Use that limit when comparing
against that suite, and keep the same judge and pricing snapshot:

```bash
uv run --locked python -m evaluation.run_suite \
  --harness harness-2 \
  --model us.anthropic.claude-sonnet-5-5 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'Five-minute prompt caching reduces agent cost without reducing rubric accuracy' \
  --change-description 'Harness 1 agent with explicit prompt caching; same prompts, tools, judge, and budgets' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000 \
  --dry-run
```

Remove `--dry-run` to make billable agent and judge calls. The rate card must
include both agent cache-read and five-minute cache-write rates. One-hour cache
writes have different prices and are not used by this harness. The evaluator
keeps the judge's implicit caching and cost separate from the agent experiment.

After the suite, use the printed suite ID:

```bash
uv run --locked python -m evaluation.summarize \
  --harness harness-2 \
  --judge-model us.openai.gpt-6.2-sol \
  --suite-id YOUR_SUITE_ID \
  --output results/suites/harness-2/YOUR_SUITE_ID/summary.json
```

Compare task all-pass rate, criterion pass rate, wall-clock time, uncached input,
output, cache reads, cache writes, and agent cost. `context_tokens` includes all
three input buckets so discounted cache reads are not mistaken for removed
context. Expected agent cache usage is comparison-eligible in Harness 2;
unexpected cache usage remains a policy violation in Harness 1.

## Build the dashboard

Generate a self-contained HTML report from the recorded run artifacts, with an
optional comparison against a Harness 1 suite you ran locally. Replace both
suite IDs. Omit both baseline flags if you only ran Harness 2.

```bash
uv run --locked python -m evaluation.dashboard \
  --harness harness-2 \
  --suite-id YOUR_SUITE_ID \
  --baseline-harness harness-1 \
  --baseline-suite-id YOUR_H1_SUITE_ID
```

Open `results/suites/harness-2/YOUR_SUITE_ID/dashboard.html` in a browser. The file
opens offline and embeds the recorded judge feedback. Review it before sharing. The generator recomputes aggregates without changing the saved
summary, metrics, scores, or baseline dashboard. Omit both baseline arguments for
a standalone suite report.

The report shows observed baseline differences, separate agent and judge costs,
cache billing buckets, a same-request uncached pricing estimate, timing coverage,
tool activity, and searchable task-level criterion feedback. It checks recorded
experimental controls before presenting a comparison. A single suite comparison
does not establish statistical significance.

## Cache policy and reproducibility

`config.json` records `cache_policy: explicit_anthropic_prompt_cache_5m`, the exact
SDK cache settings in `prompt_cache`, and the provider-managed reuse policy in
`cache_reuse`. Per-call cache usage and costs remain in `metrics.json`; suite
summaries include separate cache token totals. No explicit cache warm-up is run.

The provider controls cache availability. A hit refreshes the TTL, but routing,
expiry, prefix changes, and minimum token requirements can produce new writes.
Identical static system and tool prefixes may reuse provider cache entries
across task runs. This is declared shared-prefix reuse, not a guaranteed cold
cache at each task boundary. Task conversation state remains local to its run.
Use a fixed run order and record whether other cached workloads were running
when interpreting a comparison; there is no application-level cache flush.
