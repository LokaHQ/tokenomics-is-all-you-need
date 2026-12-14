# H4 prompt optimization v1

[Recorded results](../../../docs/results/index.html#prompt-screen)

This experiment adds four instructions for reading sources and writing the draft
to the renderer's prompt. It uses the same tool set, cache policy and budgets as
H4. The runner keeps its own copy of the tools and accepts a model ID on the
command line. The recorded comparison used Haiku 5.5.

## Hypothesis

We tested whether more specific reading and writing instructions could reduce
Haiku’s cost and latency while improving rubric scores.

The recorded H3 and H4 renderer suites motivated the edits.

| | Harness 3, Sonnet 5.5 (mean of 3) | Harness 4, Haiku 5.5 (1 suite) |
| --- | --- | --- |
| Checks passed out of 425 | 383.0 (90.1%) | 373 (87.8%) |
| Agent cost | $10.44 | $1.75 |
| Wall clock | 68 min | 47 min |
| Model calls | 118 | 104 |
| Output tokens | 556k | **659k** |

1. **Haiku writes 18.5% more output than Sonnet for 10 fewer criteria.** Output
   is five times the price of input for Haiku, so output is where its cost sits.
2. **40 of its 104 calls crossed 100,000 prompt tokens**, where Bedrock charges
   Haiku 5.5 five times its base rate. Context growth, not call count, is the
   expensive part. Re-reading document text already in context was about 31% of
   the renderer's agent cost on the Sonnet traces.
3. **Informed-consent extraction showed the largest single gap.** It accounts for
   −4.3 of the −10. The other nine tasks average −0.63, inside a Sonnet control
   range of 12 criteria across the three Sonnet renderer repeats (388, 376, 385).

## What changed in the prompt

The renderer's prompt is 18 lines and about 290 tokens, 0.2% of a typical call's
context, so shortening it saves nothing measurable. The edits steer behaviour
instead. The revised prompt keeps source verification, the deliverable format
and the recovery instruction. It adds four lines.

| Edit | Target |
| --- | --- |
| Page through a source with `offset`/`limit`; never read a passage twice | Context growth and the 100k pricing threshold |
| Do not repeat source text in replies; quote only inside the deliverable | Output tokens |
| List every item the assignment asks for; give each its own entry | Extraction completeness |
| Write the deliverable in one `write`; `edit` affected lines to revise | Output tokens and build turns |

No rubric criterion, judge feedback or benchmark-specific example appears in the
prompt. The edits are generic task instructions, and the informed-consent
deficit was read from the measured behaviour, not from the grading.

## Run the single-task screen first

The planned held-out evaluation calls for a development split and a frozen candidate.
With a suite costing about $21 to grade and a control range of 12 criteria, a
ten-task suite cannot resolve an effect of a few criteria. Screen on the one
task where the deficit is measurable: Haiku ran it for $0.04 in agent spend.

Run one task per suite and alternate which arm goes first. Two of the three
h2-renderer-with-manuals pairs shared an order, leaving a possible order effect.

```bash
TASK=healthcare-life-sciences/extract-key-terms-from-informed-consent-form
for i in 1 2 3; do
  ARMS="harness-4 h4-prompt-optimization-v1"
  [ $((i % 2)) -eq 0 ] && ARMS="h4-prompt-optimization-v1 harness-4"
  for ARM in $ARMS; do
    uv run --locked python -m evaluation.run_suite \
      --harness "$ARM" \
      --task "$TASK" \
      --suite-id "screen-r$i" \
      --model us.anthropic.claude-haiku-5-5 \
      --judge-model us.openai.gpt-6.2-sol \
      --hypothesis 'A tighter prompt reduces output while retaining rubric quality' \
      --change-description "$ARM prompt-screen arm" \
      --region us-east-1 \
      --max-output-tokens 128000 \
      --pricing-file results/pricing.json
  done
done
```

Six runs at $0.04 of Haiku agent spend each. Grading this task cost $0.97 on
average across the seven recorded runs of it in this repository, between $0.74
and $1.27, so the screen is about **$6** in total. A Haiku deliverable may be
longer or shorter than the Sonnet ones those figures come from.

Both arms run fresh. The original Haiku suite gives one measurement of this
task, so the three fresh control runs estimate its repeat variability. The
controls add about $0.12 of agent spend and $2.90 of estimated grading costs.

We did not repeat this prompt comparison on Sonnet. Its effect on that model
remains unknown.

## What counts as a signal

We chose three criteria before the experiment. On the informed-consent task
Haiku had scored 27 of 35 against a Sonnet mean of 31.3. We planned a full
suite only if all three conditions held.

| | Test | Why this number |
| --- | --- | --- |
| 1 | The candidate beats the control in **all three pairs** | We wanted the direction of the difference to repeat across pairs |
| 2 | Mean gain of at least **+2 criteria of 35** | Recovers at least half of the 4.3 Haiku lost; below 2 is inside the per-task control spread seen in the H2 renderer study |
| 3 | Mean **output tokens fall** against the control | This checks whether the prompt reduces output as intended |

For a gain between one and two criteria with consistent wins and fewer output
tokens, we planned one more pair. If quality rose without shorter output, we
would inspect the transcripts first. Mixed results would end the experiment.

For adoption after a full suite, we would accept at most a 2% drop in criteria
passed on average over three repeats and at most four fewer criteria on any
one task on average.

## Screen result

The screen ran on 25 November 2026. Both arms used Claude Haiku 5.5 as the
agent and US GPT-6.2 Sol as the judge, in `us-east-1`, with 128,000 output
tokens per call. All six runs completed and are comparison eligible. Total
spend was $6.55.

| Run | Checks passed out of 35 | Agent | Judge | Model calls | Output tokens | Context tokens | Wall clock |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Control r1 | 30 | $0.0421 | $1.30 | 8 | 46,865 | 402,936 | 3.5 min |
| Control r2 | 32 | $0.0395 | $1.22 | 8 | 43,455 | 394,416 | 3.2 min |
| Control r3 | 29 | $0.0276 | $0.88 | 7 | 33,444 | 286,367 | 2.5 min |
| **Control mean** | **30.3** | **$0.0364** | **$1.13** | **7.7** | **41,255** | **361,240** | **3.1 min** |
| Candidate r1 | 28 | $0.0343 | $0.89 | 8 | 36,016 | 373,314 | 2.7 min |
| Candidate r2 | 30 | $0.0395 | $1.24 | 8 | 48,946 | 411,976 | 3.6 min |
| Candidate r3 | 30 | $0.0408 | $0.81 | 8 | 45,251 | 400,969 | 3.3 min |
| **Candidate mean** | **29.3** | **$0.0382** | **$0.98** | **8.0** | **43,404** | **395,420** | **3.2 min** |

**The screen fails all three declared thresholds and no suite follows.**

| Threshold | Observed | |
| --- | --- | --- |
| Candidate wins all three pairs | −2, −2, +1 | fail |
| Mean gain of at least +2 of 35 | −1.0 | fail |
| Mean output tokens fall | +5.2% | fail |

Judge cost fell. The other reported metrics moved against the candidate:
criteria −1.0, agent cost
+4.9%, output tokens +5.2%, context tokens +9.5%, model calls +4.3%, wall clock
+5.0%. None of those differences is larger than what the control does on
repeat, so this is an absence of effect rather than evidence of harm. On this
one task the control's own spread across three runs is 3 criteria, 40% of agent
cost, 33% of output tokens and 32% of context tokens. Token and cost figures
only become stable when summed over a ten-task suite, as the paired H2 renderer runs
showed; on a single task with eight model calls they are not a sensitive
measure, and the quality thresholds carried this screen.

Each of the six runs made seven `read_document` calls and one call each to
`glob`, `write`, `render_docx` and `finish`. All runs read four sources and
recorded three parse-cache hits against four misses. Only the number of
`edit` calls varied, including among the controls.

### The premise did not survive the control

| On this task | Checks passed out of 35 |
| --- | --- |
| Sonnet 5.5, mean of three H3 suites | 31.3 |
| Haiku 5.5, original H4 suite | 27 |
| Haiku 5.5, three fresh runs here | **30.3** (30, 32, 29) |

The original 27 fell below all three fresh Haiku scores. The observed mean
gap fell from 4.3 criteria to 1.0. With this much variation, one low score
gives us little evidence of a repeatable problem on that assignment.

## Pricing

The [November 26 rate card](../../../docs/pricing.haiku-2026-11-26.json)
includes the higher tier above 100,000 prompt tokens. Use the
[rate card guide](../../../docs/baseline-run.md#1-prepare-the-rate-card) to
price a new run. The H4 control cost $1.755 for drafting and $19.48 for grading.
