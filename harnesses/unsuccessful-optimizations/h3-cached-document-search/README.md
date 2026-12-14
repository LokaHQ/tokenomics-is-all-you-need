# H3 cached document search

Adds only `search_documents` to Harness 3. It keeps H3's system prompt,
`render_docx`, paged `read_document`, omitted skill manuals, absence of a shell
tool and five-minute prompt cache. Workbook reconciliation runs in its own
[experiment](../h3-workbook-reconciliation/README.md).

Search performs case-insensitive literal OR matching across one to six declared
DOCX, PDF, PPTX or XLSX sources. It returns bounded verbatim excerpts with file
and parsed-text line references, per-document passage counts and pagination.
It parses sources on demand and shares the reader's task-local parsed-text cache;
this is separate from Bedrock prompt caching. Use `read` for text/email sources.
Use `read_document` for surrounding definitions, exceptions and cross-references.
A literal miss does not establish that a concept is absent.

The hypothesis is that search reduces document-navigation calls, model calls,
output tokens, agent cost or latency while preserving rubric quality. Compare
against saved **Harness 3** results. An aggregate H3 table
supports only a descriptive suite comparison; per-task comparisons require the
original H3 artifacts and matched settings.

## Run the suite

```bash
uv run --locked python -m evaluation.run_suite \
  --harness h3-cached-document-search \
  --model us.anthropic.claude-sonnet-5-5 \
  --judge-model us.openai.gpt-6.2-sol \
  --hypothesis 'Literal source search reduces document-navigation work' \
  --change-description 'Harness 3 with the cached source search tool' \
  --pricing-file results/pricing.json \
  --region us-east-1 \
  --max-output-tokens 128000
```

Reports use the result ID `harness-4-search`. The recorded suite passed
380 of 425 criteria with $10.93 in agent spend and 89.1 minutes of recorded
agent time. An unusually long NDA task affected the timing.
[Recorded comparison](../../../docs/results/index.html#optimizations)
