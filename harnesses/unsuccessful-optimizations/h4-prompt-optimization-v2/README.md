# H4 prompt optimization v2

[Recorded results](../../../docs/results/index.html#optimizations)

This experiment adds one instruction to shorten the deliverable
to the renderer's prompt. It uses the same tool set, cache policy and budgets as
H4. The runner keeps its own copy of the tools and accepts a model ID on the
command line. The recorded comparison used Haiku 5.5.

## Why there is a v2

The first revision was derived from suite aggregates: output tokens 18.5% above
Sonnet, 40 of 104 calls above the 100,000-token pricing threshold. It added
four rules. Both versions recorded the same counts for five tools: 7 `read_document` calls, 1 `glob`, 1 `write`, 1 `render_docx` and 1
`finish` in all six runs.

Reading the original H4 renderer traces (suite
`20261124T202424Z-harness-4-haiku-r1`, ten tasks) explains that result. Each of
the four rules described behaviour the agent already had:

| v1 rule | What the traces show |
| --- | --- |
| Do not read a passage twice | 89 `read_document` calls, **2** repeated exactly |
| Page through with `offset` and `limit` | 68 of 89 calls request the 200-line maximum; 53 of 89 use an offset above 1 |
| Write the deliverable in a single `write` | Exactly one `write` per run, in all ten |
| Revise with `edit` rather than rewriting | 80 `edit` calls, median 428 bytes |

The traces gave us little reason to expect a benefit from asking the agent
to do what it was already doing.

## What the traces support instead

Reasoning is not available to read. Across both archives, 1,956
`reasoningContent` blocks carry an empty `reasoningText.text` and an encrypted
signature, because `thinking.display` defaults to `omitted` on Haiku 5.5 and
Sonnet 5.5. Only tool calls and outputs can be read, so only they can ground a
rule.

| Tool | Calls | Input bytes | Share | Median |
| --- | --- | --- | --- | --- |
| **`write`** | **10** | **629,054** | **90.7%** | **63,195** |
| `edit` | 80 | 43,569 | 6.3% | 428 |
| `finish` | 10 | 11,121 | 1.6% | 1,068 |
| everything else | 128 | 10,093 | 1.4% | — |

The deliverable is nine tenths of everything the agent writes, one per run, at
a median of 63 KB. Two measurements say that length is not buying anything:

- Deliverable size against criteria passed, across the ten tasks: **r = +0.09**.
- Source text read against criteria passed: **r = +0.27**, so reading more
  helps slightly. The prompt must not discourage reading.

The write also lands late, when context has grown past 100,000 tokens, where
Bedrock bills Haiku output at $2.75 per million instead of $0.55. Forty of the
104 calls in the suite sit above that threshold.

## The rule

One bullet added to the renderer prompt, before the rendering instruction:

> The deliverable answers the assignment and nothing else. Give every item the
> assignment asks for its own entry. Identify a source by its name and the
> clause, section, or cell rather than reproducing its text, and quote only the
> words that carry the point. Do not add an executive summary, a methodology
> note, a restatement of the instructions, or a closing section unless the
> assignment asks for one.

It targets padding rather than coverage, because coverage is what the rubric
rewards and the correlations above give no reason to cut it. Nothing in the
prompt touches reading. No rubric criterion, judge feedback or
benchmark-specific example appears in it, and an offline test asserts that.

## Stage 1: does the prompt change behaviour

Declared before the runs. Two passes over the ten tasks with Haiku 5.5, agent
only, no grading, paired per task against the recorded suite. Both archives'
configurations match byte for byte: same model, cache policy, sandbox image,
tool list, turn and output budgets, and no temperature.

| | |
| --- | --- |
| Runs | 20 |
| Cost | about $3.50, no judge |
| Wall clock | about 1.6 hours |

We planned to grade the candidate only if it reduced `write` bytes on at
least eight of ten tasks in each pass. Shorter drafts would tell us the
instruction took effect. We needed the second stage to measure quality.

## Stage 2: did quality hold

Run only after stage 1 passed. The twenty candidate runs were graded with the
same judge and settings that graded the recorded suite, so no agent run was
repeated. The recorded suite is one run per task, so this can show a
consistent drop. The [v1 screen](../h4-prompt-optimization-v1/README.md#screen-result)
measured the control's repeat variability directly, with three fresh runs of the unchanged
configuration scoring 30.3 on `extract-key-terms-from-informed-consent-form`
against the 27 recorded in the same suite.

## Results

Every figure below compares two things. On one side, **the unmodified Haiku renderer
with its unchanged prompt**, the recorded suite
`20261124T202424Z-harness-4-haiku-r1`, one run per task. On the other,
**the same harness and model with the prompt optimization**, two passes over the
same ten tasks, reported as the mean of those two.

Two words are used throughout and mean different things. A **stage** is a phase
of the experiment: stage 1 checked behaviour without a judge, stage 2 graded
the runs stage 1 produced. A **pass** is one repeat of all ten tasks.

Settings: US GPT-6.2 Sol judge, `us-east-1`, 128,000 output tokens per call.
Both sides share the same model, cache policy, sandbox image, tool list and
budgets; only the prompt differs. All twenty runs completed and are comparison
eligible. Total spend $29.59.

### Stage 1: the rule changed behaviour

Both declared thresholds were met: deliverable bytes fell on 10 of 10 tasks in
pass 1 and 9 of 10 in pass 2.

| Measure | H4, unchanged prompt (1 run/task) | H4 + prompt optimization (mean of 2 passes) | Change |
| --- | ---: | ---: | ---: |
| Deliverable bytes | 629,934 | 459,229 | −27.1% |
| `edit` calls | 80 | 26 | −67.5% |
| Context tokens | 9,834,587 | 6,796,271 | −30.9% |
| Calls above the 100K threshold | 40 | 25.5 | −36.3% |
| Model calls | 104 | 88 | −15.4% |
| Reasoning bytes | 1,273,134 | 1,554,449 | **+22.1%** |
| Output tokens | 658,906 | 655,527 | −0.5% |

The rule does what it says and leaves reading untouched: `read_document` calls
move 1.7% and all forty source documents are still read in both arms. But the
agent spends the saving on reasoning, and that result reproduces in both
passes, so output tokens do not move.

### Stage 2: quality fell

| Task | Criteria | H4, unchanged | Prompt opt, pass 1 | Prompt opt, pass 2 | Prompt opt mean | Δ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| compare-credit-agreement-against-term-sheet | 33 | 30 | 29 | 28 | 28.5 | −1.5 |
| compare-matter-plan-against-engagement-letter | 33 | 29 | 25 | 28 | 26.5 | −2.5 |
| compare-data-processing-agreement-against-internal-privacy-standards | 41 | 34 | 33 | 33 | 33.0 | −1.0 |
| summarize-new-gdpr-enforcement-guidance | 46 | 41 | 38 | 41 | 39.5 | −1.5 |
| compare-term-sheet-against-stock-purchase-agreement | 46 | 34 | 31 | 30 | 30.5 | −3.5 |
| compare-clinical-trial-protocol-against-fda-regulatory-requirements | 38 | 36 | 34 | 35 | 34.5 | −1.5 |
| compare-privacy-policy-against-hipaa-requirements | 43 | 36 | 32 | 32 | 32.0 | −4.0 |
| extract-key-terms-from-informed-consent-form | 35 | 27 | 30 | 28 | 29.0 | **+2.0** |
| compare-saas-agreement-against-service-level-standards | 54 | 52 | 52 | 49 | 50.5 | −1.5 |
| review-inbound-nda-against-company-playbook | 56 | 54 | 52 | 55 | 53.5 | −0.5 |
| **Total** | **425** | **373** | **356** | **359** | **357.5** | **−15.5** |

Criterion pass rate falls from 87.76% to 84.12%, 3.65 points, lower on nine of
ten tasks. Neither arm produced an all-pass task. The one gain is on
`extract-key-terms-from-informed-consent-form`, the task used for the v1 screen.

### Cost

| | H4, unchanged prompt (1 run/task) | H4 + prompt optimization (mean of 2 passes) | Change |
| --- | ---: | ---: | ---: |
| Agent | $1.755 | $1.601 | −8.8% |
| Judge | $19.48 | $13.20 | −32.3% |
| Wall clock | 47.3 min | 48.0 min | +1.5% |

Agent cost by token bucket shows where the 8.8% comes from, and where it does
not:

| Bucket | H4, unchanged prompt (1 run/task) | H4 + prompt optimization (mean of 2 passes) | Change |
| --- | ---: | ---: | ---: |
| Output | $0.874 | $0.888 | **+$0.014** |
| Cache read | $0.384 | $0.220 | **−$0.163** |
| Cache write | $0.498 | $0.492 | −$0.005 |
| Input | $0.000 | $0.000 | — |

Cache reads fell by about three million tokens. The savings depend on the
mix of standard and long-context requests. Output costs rose slightly.

### Grading accounted for the largest saving

The judge cost $6.28 less per suite, a 32.3% drop. The agent saved $0.154.
Only the latter saving applies if you generate documents without grading them.

## Verdict

We kept the original prompt. The revised version cost 8.8% less to run but
passed 4.2% fewer criteria and took 1.5% longer. The drafts were 27% shorter.
On one task the number of headings fell from 56 to 9 even though the prompt
asked the model to preserve one section per discrepancy.

## Usage

```bash
for PASS in 1 2; do
  for FILE in tasks/*/*/task.json; do
    TASK=${FILE#tasks/}
    TASK=${TASK%/task.json}
    uv run --locked python harnesses/unsuccessful-optimizations/h4-prompt-optimization-v2/run.py \
      --task "$TASK" \
      --model us.anthropic.claude-haiku-5-5 \
      --region us-east-1 \
      --max-output-tokens 128000 \
      --pricing-file results/pricing.json \
      --run-id "harness-4-prompt-optimization-v2/$TASK/behaviour-p$PASS"
  done
done
```

These commands only draft documents. To grade those same drafts, use
[`evaluation.run_eval`](../../harness-1/README.md#evaluate-a-run) with each
printed run ID. To generate and grade a fresh suite, use
`evaluation.run_suite --harness h4-prompt-optimization-v2` and a matching
H4 control.

## Pricing

The [November 26 rate card](../../../docs/pricing.haiku-2026-11-26.json)
includes the higher tier above 100,000 prompt tokens. Use the
[rate card guide](../../../docs/baseline-run.md#1-prepare-the-rate-card) to
price a new run. The H4 control cost $1.755 for drafting and $19.48 for grading.
