# Harness 1 baseline with one Bedrock judge

Run this from a Linux environment with Python 3.12, `uv`, Docker, the pinned
sandbox image, and AWS credentials for Bedrock in `us-east-1`. The recorded
baseline used Sonnet 5.5 for the agent and GPT-6.2 Sol for grading.

Harness 1 sends no prompt cache controls. Its agent model is Claude Sonnet 5.5,
whose Bedrock Converse requests are uncached without cache controls. The runner
records cache-read/write counts and marks an agent run ineligible if either is
nonzero. The evaluator records and prices any judge-side implicit cache usage
separately. Keep the judge identity and settings fixed across harnesses.
The existing within-run `read_document` parse cache remains in Harness 1; it
reuses extracted document text and does not cache model prompts or tokens.

Live runs send task content to the selected Bedrock models and incur charges
for both drafting and judging. Use only documents approved for that transfer.
The dry run below needs Python and the locked packages. It prints the commands
without starting Docker or calling AWS.

## 1. Prepare the rate card

For the recorded H4 and H5 comparisons, the [November 26 rate card](pricing.haiku-2026-11-26.json)
covers Haiku and GPT-6.2 Sol. Use it to reproduce historical estimates or preview
the [H5 command](../harnesses/harness-5/README.md#matched-evaluation).
For current estimates, check [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/)
for your region and models.

For the Sonnet baseline, copy [`pricing.template.json`](pricing.template.json) to a private `pricing.json`
under `results/`. Keep entries for the models you will use, then fill in their
model IDs and rates, the date, and the source. Rates are USD per million tokens
for the chosen Bedrock region, inference profile and service tier. If rates change above a context threshold,
add a `long_context` map with `above_context_tokens` and that tier's rates; a
call whose prompt exceeds the threshold is priced entirely at the tier, as the
Haiku 5.5 template entry shows. Otherwise set `max_context_tokens`; calls above
it have a null cost. The template intentionally cannot price a
run as written. Keep the dated rate card constant across comparison cohorts.
The calculated USD amounts are rate-card estimates from provider-reported
tokens, not AWS invoice totals.

```bash
mkdir -p results
cp docs/pricing.template.json results/pricing.json
# Edit results/pricing.json with your approved model IDs and rates.
```

## 2. Verify the environment

```bash
uv sync --locked
uv lock --check --offline
docker pull ghcr.io/harveyai/lab-sandbox@sha256:13aaf4d0ba3fd0436a4f6a0793b3a35473bcc539bcbc079c977b47539e6ba1af
uv run --locked --offline python -m pytest -q -m 'not live'
# For live runs, select a configured profile if you use named profiles.
export AWS_PROFILE=YOUR_BEDROCK_PROFILE
```

## 3. Run and judge the same ten tasks

The recorded H1 suite allowed 128,000 output tokens per call. Both commands
set that limit explicitly because the CLI defaults to 32,768.
The suite command invokes the selected runner, then grades each output with one
judge model. The [runner table](../README.md#runner-names-and-saved-results) maps
runner names to the IDs used for saved runs and reports. Missing work
fails without a billable judge call; infrastructure and grading failures remain
separate from quality scores. Use `--dry-run` first to inspect all ten commands
without invoking Bedrock.

```bash
export SONNET_ID='YOUR_SONNET_5_5_BEDROCK_ID'
export JUDGE_ID='YOUR_GPT_6_2_SOL_BEDROCK_ID'

uv run --locked python -m evaluation.run_suite \
  --harness harness-1 \
  --max-output-tokens 128000 \
  --model "$SONNET_ID" \
  --judge-model "$JUDGE_ID" \
  --hypothesis 'Harness 1 reference for quality, time, and cost' \
  --change-description 'Record the baseline with the original prompts and tools' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --dry-run
```

Review the task list and model IDs. The following command starts the **billable**
ten-task run.

```bash
uv run --locked python -m evaluation.run_suite \
  --harness harness-1 \
  --max-output-tokens 128000 \
  --model "$SONNET_ID" \
  --judge-model "$JUDGE_ID" \
  --hypothesis 'Harness 1 reference for quality, time, and cost' \
  --change-description 'Record the baseline with the original prompts and tools' \
  --pricing-file results/pricing.json \
  --region us-east-1
```

The printed suite manifest path contains the suite ID. Each task's directory
contains `config.json`, `metrics.json`, `transcript.jsonl`, `output/`,
`scores.json`, and a separate `judge_ledger_*.json`. `metrics.json` records the
agent model-call ledger and the timing/tool/context metrics. The evaluator
records criterion verdicts, grading time, and judge model usage/cost.
If the process is interrupted, rerun with `--suite-id` set to the printed ID;
completed task runs and matching judge scores are reused.
An interrupted run without final metrics is preserved under the suite's
`interrupted/` directory and started again. For recorded agent or grading
failures, add `--retry-failed` to archive and replay the affected tasks. A retry
can incur additional agent and judge costs.

## 4. Summarize this cohort

Replace `SUITE_ID` with the last directory name in the manifest path.

```bash
uv run --locked python -m evaluation.summarize \
  --harness harness-1 \
  --judge-model "$JUDGE_ID" \
  --suite-id SUITE_ID \
  --output results/suites/harness-1/SUITE_ID/summary.json
```

The summary reports eligible task all-pass and criterion pass rates, aggregate
tokens and wall-clock time, agent and judge cost separately, and agent cost per
all-pass task and passed criterion. Cost per all-pass task is null if no task
passes. It lists missing/duplicate tasks and failure counts; `comparison_ready`
requires exactly one eligible run for every imported task and fixed settings.

To compare two harnesses, use their runner names for `run_suite` and their
result IDs for `summarize`. Match the task set, judge, execution budgets,
sandbox image, and pricing snapshot. Record model and cache changes when they
are the variables being tested.

## Provider references

- [Bedrock billing buckets and the meaning of `inputTokens`](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html)
- [Claude Sonnet 5.5 model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5-5.html)
