# Harness 5 · Linked passages

The runner prepares all task sources inside H4's offline Docker workspace. It sends the exact assignment as the first user content block and one named plain-text block per source, with prose before tracking sheets. Office documents use Harvey’s parser. The spreadsheet reader preserves worksheet names, cell coordinates, formulas, and any cached values. The runner numbers the nonempty lines and adds up to six cross-references per file pair. These link passages with similar words and different figures. The model sees every source alongside the links, including qualitative material. An unreadable or oversized source raises an error.

Haiku 5.5 uses low adaptive reasoning effort and writes the complete deliverable in one response. The runner passes its Markdown to H4’s Pandoc renderer and DOCX validator. All ten current tasks request one Word document. The passage links use only source text. The model has no callable tools or skill manuals. H4 and H5 share the same provider-managed five-minute cache settings.

The final H5 completed the same ten assignments as H4 for **$0.781 in 34.76 agent minutes**, passing **366/425** criteria. H4 passed 373/425 for $1.755 in 47.3 agent minutes. [See the recorded results](../../docs/results/index.html).

## Matched evaluation

We set three targets against H4. H5 had to pass more criteria, keep at least
as many all-pass tasks and reduce both agent time and cost by at least 10%.
It met the time and cost targets but passed seven fewer criteria.

For a preview, run `uv sync --locked` at the repository root, then run the
command below. It prints the agent and judge commands for the informed-consent
assignment without calling AWS. The [historical rate card](../../docs/pricing.haiku-2026-11-26.json)
covers both models.

```bash
uv run --locked --offline python -m evaluation.run_suite \
  --harness harness-5 \
  --task healthcare-life-sciences/extract-key-terms-from-informed-consent-form \
  --judge-model us.openai.gpt-6.2-sol --region us-east-1 \
  --pricing-file docs/pricing.haiku-2026-11-26.json \
  --max-turns 200 --max-output-tokens 128000 \
  --hypothesis 'Providing all source evidence before one draft improves coverage and efficiency' \
  --change-description 'Link source passages and render one Markdown draft' \
  --dry-run
```

For a live run, follow the [setup guide](../../docs/baseline-run.md), check
the rates and remove `--dry-run`. Both drafting and grading incur charges.
Omit `--task` to run all ten assignments. Use `--harness harness-4` for the
comparison. To try just the writer without grading, see the
[AgentCore example](../../hosting/README.md).

## Informed-consent screen

Every entry used the same user assignment, task definition, four source files, agent model, sandbox image, judge settings, and execution limits. The system instructions and source presentation varied by harness. Each row is one generation and one grading pass. No run passed all 35 criteria.

| Configuration | Passed / 35 | Agent seconds | Agent USD | Judge USD | Model calls | Input context¹ | Output tokens | Run ID |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Fresh H4 control | 30 | 144.7 | 0.0326 | 0.8680 | 8 | 364,571 | 33,486 | `20261211-h4-packet-control` |
| Bash only | 30 | 374.3 | 0.2719 | 1.3507 | 22 | 2,260,839 | 85,995 | `20261211-h5-simple-icf-pilot` |
| Python REPL | 27 | 250.6 | 0.0994 | 0.9956 | 29 | 1,481,037 | 52,039 | `20261211-h5-python-icf-pilot` |
| Direct draft, default effort | 32 | 233.6 | 0.0375 | 1.3169 | 1 | 45,830 | 56,742 | `20261211-h5-direct-icf` |
| Direct draft, low effort | 29 | 128.3 | 0.0174 | 1.2357 | 1 | 45,830 | 30,789 | `20261211-h5-direct-low-icf` |
| Compact layout and findings | 27 | 105.3 | 0.0196 | 0.7051 | 1 | 42,445 | 25,020 | `20261211-h5-evidence-icf` |
| Evidence review then draft | 30 | 236.5 | 0.0442 | 1.0634 | 2 | 120,587 | 59,951 | `20261211-h5-reviewed-icf` |
| Linked passages, low effort | 32 | 146.4 | 0.0256 | 1.1117 | 1 | 45,812 | 35,107 | `20261211-h5-linked-icf` |

¹ Cumulative input context includes ordinary input, cache reads, and cache writes. Costs use the November 26 rate card, which prices requests above 100,000 input tokens at the long-context tier. The direct low-effort run reused 45,826 cached tokens from the preceding pilot. The linked-passage pilot had zero cache reads.

On the fresh pair, linked passages gained two criteria and reduced agent cost by 21.4%. Agent time rose by 1.7 seconds. The [three earlier H4 controls on this assignment](../unsuccessful-optimizations/h4-prompt-optimization-v1/README.md) scored 29–32, so the observed two-criterion difference fits within prior H4 variation. The full-suite evaluation uses a new generation on this assignment to keep the selected pilot out of the reported suite.

## Ten matched assignments

The independent linked-passage run `20261211-h5-linked-suite-r1` passed **366/425** criteria against **373/425** in the [recorded H4 Haiku control](../unsuccessful-optimizations/h4-prompt-optimization-v2/README.md). Both cohorts graded all ten assignments with zero all-pass tasks. The source and task files have the same Git history since the original import. The full H4 comparison is historical. The fresh H4 control above covers the informed-consent task only.

| Assignment | H4 | H5 | Change |
| --- | ---: | ---: | ---: |
| compare-credit-agreement-against-term-sheet | 30/33 | 30/33 | +0 |
| compare-matter-plan-against-engagement-letter | 29/33 | 27/33 | -2 |
| compare-data-processing-agreement-against-internal-privacy-standards | 34/41 | 34/41 | +0 |
| summarize-new-gdpr-enforcement-guidance | 41/46 | 42/46 | +1 |
| compare-term-sheet-against-stock-purchase-agreement | 34/46 | 35/46 | +1 |
| compare-clinical-trial-protocol-against-fda-regulatory-requirements | 36/38 | 35/38 | -1 |
| compare-privacy-policy-against-hipaa-requirements | 36/43 | 30/43 | -6 |
| extract-key-terms-from-informed-consent-form | 27/35 | 29/35 | +2 |
| compare-saas-agreement-against-service-level-standards | 52/54 | 50/54 | -2 |
| review-inbound-nda-against-company-playbook | 54/56 | 54/56 | +0 |

| Measure | H4 | H5 |
| --- | ---: | ---: |
| Agent inference | $1.755 | $0.781 |
| Summed agent wall time | 47.3 min | 34.76 min |
| Cumulative input context | 9,834,587 | 695,049 |
| Output tokens | 658,906 | 498,046 |
| Judge inference | $19.48 | $18.586 |
| Agent and judge | $21.235 | $19.367 |

Across ten assignments, H5 made 10 model calls and H4 made 104. H5 used zero cache reads across this suite. The banking and clinical-protocol requests crossed the 100,000-token input tier and accounted for $0.514 of agent spend. H5 passed seven fewer criteria than H4. Four independent tasks could run concurrently in this experiment. The time column sums each task’s agent wall clock, including source preparation, model time, rendering and export.

## Other H5 results

| Ten matched prompts | Criteria | All-pass tasks | Agent USD | Agent minutes | Calls | Input context | Output tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| H4 historical control | 373/425 | 0/10 | $1.755 | 47.30 | 104 | 9,834,587 | 658,906 |
| Linked passages | 366/425 | 0/10 | $0.781 | 34.76 | 10 | 695,049 | 498,046 |
| Expert planning | 367/425 | 0/10 | $1.231 | 38.99 | 20 | 820,179 | 536,617 |
| Earlier batched review | 360/425 | 0/10 | $1.809 | 47.96 | 79 | 6,092,726 | 688,960 |

| Assignment | H4 | Linked passages | Expert planning | Earlier batched review |
| --- | ---: | ---: | ---: | ---: |
| compare-credit-agreement-against-term-sheet | 30/33 | 30/33 | 29/33 | 30/33 |
| compare-matter-plan-against-engagement-letter | 29/33 | 27/33 | 28/33 | 27/33 |
| compare-data-processing-agreement-against-internal-privacy-standards | 34/41 | 34/41 | 33/41 | 34/41 |
| summarize-new-gdpr-enforcement-guidance | 41/46 | 42/46 | 39/46 | 40/46 |
| compare-term-sheet-against-stock-purchase-agreement | 34/46 | 35/46 | 31/46 | 28/46 |
| compare-clinical-trial-protocol-against-fda-regulatory-requirements | 36/38 | 35/38 | 37/38 | 35/38 |
| compare-privacy-policy-against-hipaa-requirements | 36/43 | 30/43 | 34/43 | 31/43 |
| extract-key-terms-from-informed-consent-form | 27/35 | 29/35 | 29/35 | 28/35 |
| compare-saas-agreement-against-service-level-standards | 52/54 | 50/54 | 52/54 | 52/54 |
| review-inbound-nda-against-company-playbook | 54/56 | 54/56 | 55/56 | 55/56 |

The archived November batched-review run used result ID `harness-5`. The final linked-passage runner records `harness-5-linked-draft`. The November high-effort experiment completed two prompts out of ten. Its credit-agreement run scored 30/33 ($0.7197, 645.55 seconds), and its matter-plan run scored 29/33 ($0.2502, 413.88 seconds). An interrupted data-processing run has no score.

On the HIPAA prompt, the Haiku source-review pilot scored 31/43 ($0.0429, 227.7 seconds) and the expert-synthesis pilot scored 26/43 ($0.1801, 4.08 minutes). H4 scored 36/43 on that prompt.
