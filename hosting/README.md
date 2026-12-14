# Run H5 on Amazon Bedrock AgentCore

This optional example turns [H5](../harnesses/harness-5/README.md) into a single-request Word drafting service. It shares the benchmark's prompt, passage linker, Strands generation step, five-minute cache policy and DOCX validator. The local benchmark and judge still run independently.

**You don't need to manage a VM.** The client requests a fresh [AgentCore Runtime session](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-sessions.html) for each assignment. AWS runs the session in an isolated microVM. H5 gives the model no tools or shell. A fixed Pandoc process renders Markdown in a temporary directory. The deployment needs neither AgentCore Code Interpreter nor a Docker daemon in Runtime.

The [animated H5 diagram](../docs/agentcore/h5.svg) shows the steps you can move to Runtime inside the dashed line. The grading path belongs to the local benchmark. The client saves the returned Word file and stops there.

## Try it without AWS

Clone the repository and use Python 3.12 and uv. Run the commands below from the repository root.

```bash
git clone https://github.com/LokaHQ/tokenomics-is-all-you-need.git
cd tokenomics-is-all-you-need
```

The round-trip test uses a scripted model and two synthetic agreements. Install Pandoc 3.11 on PATH for the DOCX tests. Without it, pytest skips those tests.

```bash
uv sync --locked
uv run --locked --offline python -m pytest -q tests/test_hosting.py -rs
```

To check the packaged renderer instead, build a native image with Docker Buildx. The build downloads dependencies and the checksum-pinned [Pandoc release](https://github.com/jgm/pandoc/releases/tag/3.11). The smoke test runs offline.

```bash
docker buildx build --load -f hosting/Dockerfile -t tokenomics-h5:local .
docker run --rm --network none tokenomics-h5:local python -c \
  'from hosting.app import render; print(len(render("# Payment terms")), "DOCX bytes")'
```

The [build allowlist](Dockerfile.dockerignore) excludes tasks, rubrics, results, credentials and the Git checkout. The final image runs as UID 10001. The builder selects target-specific Python wheels and a Pandoc binary for ARM64 or AMD64.

## What happens during a request

The [HTTP handler](app.py) implements the [AgentCore HTTP contract](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-http-protocol-contract.html) on port 8080. It creates one Strands agent per request and sends the assignment, full sources and any matching passage pairs to [Haiku 5.5](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html). H5 uses low adaptive effort with a 128,000 output-token ceiling.

- `GET /ping` returns `Healthy` or `HealthyBusy`. One worker handles one draft at a time.
- `POST /invocations` accepts [this JSON shape](example.json). Include only `instructions` and a list of `{name, text}` sources. Names are labels. The service never opens a supplied filename or URL.
- The example accepts 1–64 unique sources, 64,000 instruction characters, a 2 MiB JSON body and up to 2,500 lines containing figures. The line limit bounds the pairwise comparison. Model context limits still apply.
- A successful response contains `docx_base64` and `usage`. The client validates the document again and creates the output without replacing an existing file. No server-side history or document bucket is required.
- Invalid input returns 400, 413 or 415. A busy session returns 409. Generation, conversion or validation failure returns 502. A failed or interrupted request can still incur cost. Check the request before retrying. There is no cross-session deduplication.

The [synchronous request limit](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html) is 15 minutes. This example uses a 600-second model read timeout and a 60-second Pandoc timeout. It does not implement asynchronous jobs. Use the benchmark runner for comparable measurements. Hosted runs use a different execution environment and omit grading.

## Deploy only when you intend to incur AWS charges

Use a sandbox account, AWS CLI v2, Git, Bash and Docker Buildx. Confirm access to the US Haiku inference profile and its destination regions. US cross-region inference can move text between US regions. The deployment identity needs ECR, CloudFormation, IAM role creation and pass-role permissions, plus AgentCore Runtime provisioning permissions. Review the [AWS execution role guidance](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-permissions.html) and [stack](runtime.yaml) before deploying.

```bash
export AWS_REGION=us-east-1
aws sts get-caller-identity
bash hosting/deploy.sh --deploy
export RUNTIME_ARN="$(aws cloudformation describe-stacks --region "$AWS_REGION" \
  --stack-name tokenomics-h5 --query 'Stacks[0].Outputs[0].OutputValue' --output text)"
```

The [deployment script](deploy.sh) builds ARM64 locally, creates or reuses the dedicated `tokenomics-h5` ECR repository, pushes a versioned image, and deploys the execution role and Runtime. It uses the current working tree. Redeploy with the same command to update the stack. Reserve the stack, runtime and repository names for this example. The runtime uses public network egress and IAM-authenticated invocation. Restrict the caller's `bedrock-agentcore:InvokeAgentRuntime` permission to this runtime. The local Uvicorn app has no authentication of its own.

Start with the synthetic request. This command invokes a **billable** model.

```bash
uv run --locked python -m hosting.invoke --arn "$RUNTIME_ARN" \
  --json hosting/example.json --output results/agentcore/example.docx
```

### Compare two drafts

The [sample](example.json) gives the buyer 30 days to pay in the term sheet and 45 days in the agreement. Open the first memo and check whether it identifies both deadlines. Make a second request with matching terms and a different output filename. This is another billable call.

```bash
sed 's/45 days/30 days/' hosting/example.json > results/agentcore/matching.json
uv run --locked python -m hosting.invoke --arn "$RUNTIME_ARN" \
  --json results/agentcore/matching.json --output results/agentcore/matching.docx
```

Check whether the second memo still reports a conflict. Compare the token counts printed by the client. The hosted example returns no rubric score. Use the [benchmark runner](../harnesses/harness-5/README.md#matched-evaluation) to measure accuracy on the ten assignments.

### Use a benchmark assignment

For a benchmark assignment, first pull the [pinned Harvey image](../sandbox/README.md). The [client](invoke.py) extracts the files in the offline Docker workspace and sends the task instructions, filenames and **full extracted text** to AWS. Use only data approved for this transfer. Original binaries and grading criteria stay local.

```bash
uv run --locked python -m hosting.invoke --arn "$RUNTIME_ARN" \
  --task healthcare-life-sciences/extract-key-terms-from-informed-consent-form \
  --output results/agentcore/consent.docx
```

Inspect [Runtime metrics and logs](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-troubleshooting.html) in CloudWatch. Check the account's model invocation logging and retention settings before sending sensitive documents. The example omits tool access, persistent memory, custom traces and a gateway.

## Clean up a deployment

Delete the CloudFormation stack first. This leaves the ECR repository, images and any retained CloudWatch logs under your control.

```bash
aws cloudformation delete-stack --stack-name tokenomics-h5 --region "$AWS_REGION"
aws cloudformation wait stack-delete-complete --stack-name tokenomics-h5 --region "$AWS_REGION"
```

Review retained images and logs before deleting them. ECR storage and log retention can continue to incur charges.

## Diagram source

The [H5 SVG](../docs/agentcore/h5.svg) contains its own artwork and CSS animation. Open it in a browser if your Markdown viewer freezes the animation. It respects reduced motion. Timing illustrates the order of operations.

The service boundary and arrows follow [Loka’s Strands patterns](https://github.com/LokaHQ/agentic-patterns-101/blob/main/assets/strands_agents_pattern.drawio). The service symbols come from the July 2026 [AWS architecture icons](https://aws.amazon.com/architecture/icons/) and the [Strands Agents logo](https://github.com/strands-agents/docs/blob/main/site/src/assets/logo-light.svg).
