# Harness 1

[Recorded results](../../docs/results/index.html#progression)

Run a Harvey LAB task with the Strands Agents SDK. The runner passes the task
instructions and expected filenames to a fresh Strands `Agent`. It keeps the
grading rubric in `task.json` outside the agent workspace.

## Run a task

From the repository root, install the locked Python dependencies and pull the
pinned Harvey LAB image using the [sandbox setup](../../sandbox/README.md).
A run needs Docker and AWS credentials with
access to the specified Bedrock Converse model or inference profile. Set
`BEDROCK_MODEL_ID` to that ID before running this billable example.

```bash
uv sync --locked
uv run --locked python harnesses/harness-1/run.py \
  --task corporate-ma/compare-matter-plan-against-engagement-letter \
  --model "$BEDROCK_MODEL_ID" --region us-east-1
```

The runner defaults to 200 model turns and 32,768 output tokens per Bedrock
call. Use `--max-output-tokens` to match a comparison run and
`--max-total-tokens` to set an optional soft cumulative budget, which Strands
checks between turns. Use `--temperature` when the model supports it.
The default results layout is `results/harness-1/<task>/<run>/`.
Each run records `config.json`, a Strands message transcript in
`transcript.jsonl`, token and tool metrics in `metrics.json`, and validated
deliverables under `output/`. Document coverage counts successful source reads
through the file tools. Shell reads are visible in the transcript. Run
configuration records the model settings, SDK version, sandbox image, and
hashes of the task, prompts, source documents, and skills. The transcript uses
Strands message JSONL. Per-call usage and provider stop reasons are in
`metrics.json`.

For a ten-task Sonnet 5.5 baseline with one GPT-6.2 Sol Bedrock judge, follow
the [suite guide](../../docs/baseline-run.md). `--pricing-file` accepts a dated
USD per million token rate card. Without one, usage is recorded but costs are
null. Harness 1 sends no prompt cache controls. If the agent provider reports
cache reads or writes, evaluation marks that run comparison-ineligible.

`metrics.json` now includes a per-model-call billed usage and cost ledger,
approximate context composition, per-tool duration/status/result size, parsed
document cache hits, retry and repair counters, and a timing breakdown. The
first `finish` attempt marks the recovery phase; it is a proxy for the first
draft, not a file creation timestamp. The evaluator stores judge usage and cost
separately in `judge_ledger_*.json` and `scores.json`. Costs are null when any
needed model rate or usage is missing.

Each model-call record also includes time to first content from the Strands SDK,
the approximate remaining call time, and provider-reported latency when
available. `model_wait_detail` aggregates these measurements without treating
missing values as zero. First-content and total-call timers start at slightly
different points; provider latency overlaps them and is not a network-time
measurement. Suite summaries aggregate the same fields.

## Tools and document skills

Strands supplies `bash` through its vended shell tool and supplies `read`,
`write`, and `edit` directly. `glob` and `grep` list and search task sources.
`read_document` uses Harvey LAB's `parse-doc` inside the sandbox to return
paginated Office and PDF text from sources, scratch files, and output. It
caches parsed source text for the run. `finish` validates the expected files
before ending the Strands loop, and export checks them again.

The [DOCX](skills/docx/SKILL.md), [XLSX](skills/xlsx/SKILL.md), and
[PPTX](skills/pptx/SKILL.md) manuals and scripts are copied from Harvey LAB at
`7f9b1ee19f9224576a5a5143c4e6f75842ac7020`
under its [MIT license](skills/LICENSE). The manuals are loaded into the system
prompt, and their scripts are mounted read-only with the task documents. The
container has no network access and discards scratch files when the run ends.

## Evaluate a run

Use the [repository evaluator](../../evaluation/run_eval.py) with the printed run ID.
Set `RUN_ID` to that ID and `BEDROCK_JUDGE_MODEL_ID` to a model you can invoke.
The judge evaluates one criterion at a time. A task earns an all-pass score of
`1.0` only if every criterion passes. The evaluator writes `scores.json` for a
single judge and preserves per-judge files by model and settings. Runs with
infrastructure or grading errors have a null score and
`comparison_eligible: false`. Missing work in a completed run scores zero.

```bash
uv run --locked python -m evaluation.run_eval \
  --run-id "$RUN_ID" --judge-model "$BEDROCK_JUDGE_MODEL_ID" --region us-east-1
```

Use `--judges "$JUDGE_A" "$JUDGE_B"` for a Bedrock dual-judge run. The evaluator
writes `scores_dual.json` with the mean criterion pass rate and mean all-pass
score. Compare runs using the same judge identities, settings, and execution
budgets. The `bedrock-dual` profile identifies this evaluator's configured
pair separately from Harvey LAB's published judge profile.
