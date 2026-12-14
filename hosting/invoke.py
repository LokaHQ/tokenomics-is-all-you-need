"""Send one synthetic example or an explicitly selected local task to AgentCore."""

import argparse
import asyncio
import json
from base64 import b64decode
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import boto3
from botocore.config import Config

from evaluation.agent_records import ROOT, load_task
from hosting.app import MAX_BYTES, Assignment, Source, h5, validate
from sandbox.sandbox import workspace


def prepare(task_id: str) -> Assignment:
    """Parse local source documents in Harvey's offline container, excluding rubrics."""
    task = load_task(ROOT / "tasks", task_id)
    if len(task.deliverables) != 1 or not task.deliverables[0].lower().endswith(
        ".docx"
    ):
        raise ValueError("H5 requires a single Word deliverable")
    with workspace(task.documents, h5.haiku.SKILLS) as sandbox:
        sources = asyncio.run(h5.extract_sources(task, sandbox))
    return Assignment(
        instructions=task.instructions,
        sources=[Source(name=name, text=text) for name, text in sources],
    )


def invoke(client, arn: str, assignment: Assignment, output: Path) -> dict:
    """Start a fresh Runtime session and save the validated report without overwriting."""
    if output.exists():
        raise FileExistsError(output)
    payload = assignment.model_dump_json().encode()
    if len(payload) > MAX_BYTES:
        raise ValueError("Assignment exceeds the 2 MiB example limit")
    result = client.invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=str(uuid4()),
        qualifier="DEFAULT",
        contentType="application/json",
        accept="application/json",
        payload=payload,
    )
    body = result["response"]
    try:
        data = json.loads(body.read())
    finally:
        body.close()
    if "docx_base64" not in data:
        raise RuntimeError("Runtime did not return a draft")
    document = b64decode(data["docx_base64"], validate=True)
    if not 0 < len(document) <= MAX_BYTES:
        raise ValueError("Invalid document size")
    output.parent.mkdir(parents=True, exist_ok=True)
    usage = data["usage"]
    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / "draft.docx"
        staged.write_bytes(document)
        staged.chmod(0o600)
        if validate(staged):
            raise RuntimeError("Runtime returned an invalid DOCX")
        # Publish only complete, valid bytes. A concurrent writer wins without data loss.
        output.hardlink_to(staged)
    return usage


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arn", required=True, help="Deployed Runtime ARN")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--json", type=Path, help="Path to a prepared text assignment")
    source.add_argument(
        "--task", help="Send this task's instructions and extracted sources to AWS"
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    arn = args.arn.split(":", 5)
    if (
        len(arn) != 6
        or arn[2] != "bedrock-agentcore"
        or not arn[5].startswith("runtime/")
    ):
        parser.error("--arn must identify an AgentCore runtime")
    assignment = (
        prepare(args.task)
        if args.task
        else Assignment.model_validate_json(args.json.read_bytes())
    )
    client = boto3.client(
        "bedrock-agentcore",
        region_name=arn[3],
        config=Config(read_timeout=900, retries={"total_max_attempts": 1}),
    )
    usage = invoke(client, args.arn, assignment, args.output)
    print(json.dumps({"output": str(args.output), "usage": usage}))


if __name__ == "__main__":
    main()
