<div align="center">
  <img src="docs/assets/benchmark-logo.webp" alt="Three folded blue document tiles with a gold measurement point" width="144" />
  <h1>Tokenomics Is All You Need</h1>
  <p><strong>A benchmark for the cost, speed, and accuracy of legal document agents.</strong></p>
  <p>
    <a href="docs/results/index.html">Benchmark results</a> ·
    <a href="docs/baseline-run.md">Run the benchmark</a> ·
    <a href="hosting/README.md">Try H5 on AgentCore</a> ·
    <a href="tasks/README.md">Tasks</a> ·
    <a href="sandbox/README.md">Sandbox</a>
  </p>
</div>

## What does a finished Word document cost?

We ran five versions of a Strands agent on the same ten [Harvey LAB assignments](tasks/README.md).
The harness supplies documents, calls the model and turns its response into
a Word file. We varied both the harness and the model across runs. A separate
judge checks the finished files against 425 rubric criteria.

The one-call version (H5) cut the estimated **agent cost from $61.10 to $0.78**
for ten drafts. It passed 366 checks, down from 385. Grading those ten H5 drafts
cost another $18.59. Including the judge, the total fell from $85.83 to $19.37.

| Version | Checks passed | Tasks passing every check | Agent cost | Judge cost | Agent minutes |
| --- | ---: | ---: | ---: | ---: | ---: |
| H1 · Baseline | 385/425 | 0/10 | $61.10 | $24.73 | 106 |
| H2 · Prompt caching | 389/425 | 1/10 | $16.31 | $24.16 | 108 |
| H3 · Deterministic rendering | 383/425 | 0/10 | $10.44 | $19.45 | 68 |
| H4 · Haiku | 373/425 | 0/10 | $1.755 | $19.48 | 47.3 |
| H5 · Linked passages | 366/425 | 0/10 | $0.781 | $18.59 | 34.76 |

H3 averages three runs. The other rows show one run each, including the
original H2 comparison. Minutes sum task durations and exclude grading. Costs
use historical Bedrock token prices and exclude infrastructure and human review.
These ten tasks cannot establish which version will perform best on your work.

## Start here

- **Explore the results.** Open [the dashboard](docs/results/index.html) from a local checkout in a browser. It includes repeat runs and alternative designs.
- **Try one draft.** The [H5 example](hosting/README.md) includes an offline test with a scripted model and an optional deployment to Amazon Bedrock AgentCore Runtime.
- **Compare the harnesses.** Follow the [run guide](docs/baseline-run.md) to preview the commands, then run and grade your own suite. Live model calls incur AWS charges.

## Harness progression

| Harness | Change | Experiment question |
| --- | --- | --- |
| [H1 · Baseline](harnesses/harness-1/README.md) | Strands agent with a shell, structured tools, and inline skill manuals | How well does a general-purpose document agent perform? |
| [H2 · Prompt caching](harnesses/harness-2/README.md) | Cache repeated prompt prefixes for five minutes | How much can we save with the same model and tools? |
| [H3 · Deterministic rendering](harnesses/harness-3/README.md) | Add a Markdown-to-DOCX renderer and remove the shell and inline manuals | What happens when Word generation moves into a dedicated tool? |
| [H4 · Haiku](harnesses/harness-4/README.md) | Run the H3 configuration with Claude Haiku 5.5 | How much cheaper and faster is the smaller writer, and what does it miss? |
| [H5 · Linked passages](harnesses/harness-5/README.md) | Link similar source passages with differing figures, then render one Haiku draft | Can one model call improve coverage, latency, and cost? |

## Other experiments

We also changed individual tools, delegated source reading and revised prompts.
Some variants reduced cost while missing more criteria. The
[comparison table](docs/results/index.html#optimizations) shows those tradeoffs.

| Base | Experiments |
| --- | --- |
| H2 | [Shell only](harnesses/unsuccessful-optimizations/h2-shell-only/README.md), [renderer with manuals](harnesses/unsuccessful-optimizations/h2-renderer-with-manuals/README.md) |
| H3 | [Renderer with shell](harnesses/unsuccessful-optimizations/h3-renderer-with-shell/README.md), [reader subagent](harnesses/unsuccessful-optimizations/h3-reader-subagent/README.md), [workbook reconciliation](harnesses/unsuccessful-optimizations/h3-workbook-reconciliation/README.md), [cached document search](harnesses/unsuccessful-optimizations/h3-cached-document-search/README.md) |
| H4 | [Prompt optimization v1](harnesses/unsuccessful-optimizations/h4-prompt-optimization-v1/README.md), [prompt optimization v2](harnesses/unsuccessful-optimizations/h4-prompt-optimization-v2/README.md) |
| H5 | [Pilot and full-suite results](harnesses/harness-5/README.md#informed-consent-screen) |

## Runner names and saved results

Use the folder name with `evaluation.run_suite --harness`. For
`evaluation.summarize` and `evaluation.dashboard`, use the result ID from
the suite manifest. Some IDs predate the current numbering.

| Version | Runner name | Result ID for new runs |
| --- | --- | --- |
| H1 | `harness-1` | `harness-1` |
| H2 | `harness-2` | `harness-2` |
| H3 | `harness-3` | `harness-4` |
| H4 | `harness-4` | `harness-4-haiku` |
| H5 | `harness-5` | `harness-5-linked-draft` |

The original H4 Haiku control also used `harness-4`. Check the model and suite
ID when comparing historical runs. The earlier batched H5 used `harness-5`.

Runs write source text, transcripts, generated documents and grades under
`results/`. Git ignores that directory. Review its contents before sharing
any generated report. This repository includes aggregate results and omits
the raw run archive.

## How H5 drafts a document and how we grade it

![Source files flow through Strands and Haiku to a Word file. A separate local evaluator sends each criterion and the document text to the Bedrock judge.](docs/agentcore/h5.svg)

Follow the blue arrows for drafting and the orange arrows for grading.
In the [recorded run](harnesses/harness-5/README.md#ten-matched-assignments),
the local runner called Haiku once per assignment. The [evaluator](evaluation/run_eval.py)
read each finished Word file and asked GPT-6.2 Sol to grade one criterion at
a time. The drafts passed 366 of 425 checks across ten assignments.

## Run H5 on AgentCore

The [optional hosting example](hosting/README.md) runs one H5 assignment per
AgentCore Runtime session. It includes a scripted offline test, a Docker image,
CloudFormation and a Python client. The dashed line above marks the steps
you can move to Runtime. The benchmark ran those steps locally.
The model gets no shell or tools. Source extraction stays on the caller's machine.

## Sources and licenses

[Harvey LAB tasks](tasks/README.md) and the [document skills](harnesses/harness-1/skills/LICENSE)
include their upstream MIT licenses. The [Strands coding skill](.agents/skills/strands/README.md)
includes its Apache 2.0 license and notice. See the [diagram credits](hosting/README.md#diagram-source)
for the service icons. These notices apply to the respective third-party materials.
