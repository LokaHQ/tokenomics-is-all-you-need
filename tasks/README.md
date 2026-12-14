# Harvey LAB tasks

The benchmark uses ten legal document tasks with 425 rubric criteria. Each
task defines instructions, source documents, expected deliverables, and its
rubric in `task.json`. The harness sees the instructions and sources. The
evaluator uses the rubric to grade the resulting files.

We imported the tasks from [Harvey LAB at revision `7f9b1ee19`](https://github.com/harveyai/harvey-labs/tree/7f9b1ee19f9224576a5a5143c4e6f75842ac7020/tasks) and kept their original practice-area
paths. Run the benchmark on these copies without editing the documents or rubrics
to keep comparisons consistent.
The upstream [MIT license](LICENSE) accompanies the corpus. See the
[run guide](../docs/baseline-run.md) to reproduce a suite.
