"""Exercise the H5 Runtime contract without AWS or benchmark data."""

import json
import shutil
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from zipfile import ZipFile

import pytest
from starlette.testclient import TestClient
from test_harness_variants import ReportingModel

from hosting import app
from hosting.invoke import invoke

EXAMPLE = json.loads(Path("hosting/example.json").read_text())
PANDOC = pytest.mark.skipif(not shutil.which("pandoc"), reason="Pandoc required")


@PANDOC
def test_agentcore_h5_roundtrip(tmp_path):
    calls = []

    class Writer(ReportingModel):
        async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
            calls.append((messages[0]["content"], tool_specs, system_prompt))
            async for event in super().stream(
                messages, tool_specs, system_prompt, **kwargs
            ):
                yield event

    client = TestClient(
        app.create_app(lambda: Writer(["# Payment terms\n30 or 45 days."]))
    )
    assert client.get("/ping").json() == {"status": "Healthy"}
    sessions = set()

    class LocalRuntime:
        def invoke_agent_runtime(self, **options):
            sessions.add(options["runtimeSessionId"])
            response = client.post(
                "/invocations",
                content=options["payload"],
                headers={"content-type": options["contentType"]},
            )
            assert response.status_code == 200
            return {"response": BytesIO(response.content)}

    for n in range(2):
        file = tmp_path / f"draft-{n}.docx"
        usage = invoke(LocalRuntime(), "local", app.Assignment(**EXAMPLE), file)
        assert usage["inputTokens"] == 10
        with ZipFile(file) as doc:
            assert b"30 or 45 days" in doc.read("word/document.xml")
        with pytest.raises(FileExistsError):
            invoke(LocalRuntime(), "local", app.Assignment(**EXAMPLE), file)
    assert len(sessions) == len(calls) == 2
    for blocks, tools, prompt in calls:
        assert not tools
        assert prompt == app.h5.PROMPT.read_text()
        assert blocks[0]["text"] == EXAMPLE["instructions"]
        assert "Cross-references" in blocks[-1]["text"]
        assert "draft-agreement.txt [1]" in blocks[-1]["text"]


@pytest.mark.parametrize(
    "changes",
    [
        {"instructions": " "},
        {"sources": []},
        {"rubric": "private"},
        {"model_id": "other"},
        {"sources": EXAMPLE["sources"] * 2},
        {"sources": [{"name": "x", "text": "1\n" * 2501}]},
        {"sources": [{"name": "x", "text": "private", "criteria": []}]},
    ],
)
def test_reject_before_model(changes):
    client = TestClient(
        app.create_app(lambda: pytest.fail("Model must not be constructed"))
    )
    response = client.post("/invocations", json=EXAMPLE | changes)
    assert response.status_code == 400
    assert "private" not in response.text


def test_busy_and_provider_failure():
    started, stop = Event(), Event()

    def broken():
        started.set()
        stop.wait(5)
        raise RuntimeError("sensitive provider response")

    with TestClient(app.create_app(broken)) as client:
        responses = []
        thread = Thread(
            target=lambda: responses.append(client.post("/invocations", json=EXAMPLE))
        )
        thread.start()
        try:
            assert started.wait(3)
            assert client.get("/ping").json()["status"] == "HealthyBusy"
            assert client.post("/invocations", json=EXAMPLE).status_code == 409
        finally:
            stop.set()
            thread.join()
        assert client.get("/ping").json()["status"] == "Healthy"
        assert responses[0].status_code == 502
        assert "sensitive" not in responses[0].text


def test_reject_invalid_input_and_empty_draft():
    client = TestClient(app.create_app(lambda: ReportingModel([" "])))
    assert client.post("/invocations", content="wrong type").status_code == 415
    assert (
        client.post("/invocations", json={"data": "x" * app.MAX_BYTES}).status_code
        == 413
    )
    assert client.post("/invocations", json=EXAMPLE).status_code == 502


@PANDOC
def test_document_validation_is_enforced(monkeypatch):
    monkeypatch.setattr(app, "validate", lambda _: ["invalid relationships"])
    client = TestClient(app.create_app(lambda: ReportingModel(["# Memo"])))
    response = client.post("/invocations", json=EXAMPLE)
    assert response.status_code == 502
    assert "docx_base64" not in response.json()


def test_invalid_docx_is_never_published(tmp_path):
    class InvalidRuntime:
        def invoke_agent_runtime(self, **options):
            return {"response": BytesIO(b'{"docx_base64":"YWJj","usage":{}}')}

    target = tmp_path / "bad.docx"
    with pytest.raises(RuntimeError, match="invalid DOCX"):
        invoke(InvalidRuntime(), "local", app.Assignment(**EXAMPLE), target)
    assert not target.exists()
