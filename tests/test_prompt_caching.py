"""Offline checks for the Harness 2 prompt-cache experiment."""

from copy import deepcopy
from dataclasses import asdict
from importlib import import_module
from types import SimpleNamespace

import pytest
from strands.models import BedrockModel

from evaluation.telemetry import normalize_usage, price_usage

harness2 = import_module("harnesses.harness-2.run")


class OfflineSession:
    """Provide a client placeholder without credentials or network requests."""

    region_name = "us-east-1"

    def client(self, **kwargs):
        return SimpleNamespace(meta=SimpleNamespace(region_name=kwargs["region_name"]))


def without_checkpoints(value):
    """Remove only provider cache markers to compare the actual agent inputs."""
    if isinstance(value, list):
        return [
            without_checkpoints(item)
            for item in value
            if not isinstance(item, dict) or "cachePoint" not in item
        ]
    if isinstance(value, dict):
        return {key: without_checkpoints(item) for key, item in value.items()}
    return value


def test_cache_checkpoints_preserve_baseline_inputs_and_original_history():
    options = {"model_id": "us.anthropic.claude-sonnet-5-5", "max_tokens": 32768}
    baseline = BedrockModel(boto_session=OfflineSession(), **options)
    cached = BedrockModel(
        boto_session=OfflineSession(),
        cache_config=harness2.prompt_cache_config(),
        **options,
    )
    messages = [
        {"role": "user", "content": [{"text": "Compare the supplied documents."}]},
        {"role": "assistant", "content": [{"text": "I will examine the documents."}]},
        {"role": "user", "content": [{"text": "Document text from the tool."}]},
    ]
    original = deepcopy(messages)
    tools = [
        {
            "name": "read_document",
            "description": "Read a task document.",
            "inputSchema": {"json": {"type": "object", "properties": {}}},
        }
    ]
    system = [{"text": "Follow the task instructions and use the supplied tools."}]
    baseline_request = baseline.format_request(messages, tools, system)
    cached_request = cached.format_request(messages, tools, system)

    assert without_checkpoints(cached_request) == baseline_request
    assert messages == original
    assert all("cachePoint" not in block for block in baseline_request["system"])
    assert cached_request["toolConfig"]["tools"][-1]["cachePoint"] == {
        "type": "default",
        "ttl": "5m",
    }
    assert cached_request["system"][-1]["cachePoint"] == {
        "type": "default",
        "ttl": "5m",
    }
    assert cached_request["messages"][-1]["content"][-1]["cachePoint"] == {
        "type": "default",
        "ttl": "5m",
    }


def test_harness2_owns_the_same_prompt_and_tool_configuration():
    baseline = import_module("harnesses.harness-1.run")
    assert harness2.PROMPT.read_bytes() == baseline.PROMPT.read_bytes()
    assert harness2.local_tools.TOOL_NAMES == baseline.local_tools.TOOL_NAMES
    assert asdict(harness2.prompt_cache_config()) == {
        "strategy": "auto",
        "ttl": "5m",
        "system_prompt_ttl": True,
        "cache_key": None,
        "tools_ttl": True,
        "messages_ttl": True,
    }


def test_cached_reads_save_cost_only_after_accounting_for_cache_writes():
    card = {
        "models": {
            "model": {
                "input": 2.2,
                "output": 11,
                "cache_read": 0.11,
                "cache_write": 2.75,
            }
        }
    }
    baseline = normalize_usage({"inputTokens": 10000, "outputTokens": 100})
    write = normalize_usage(
        {"inputTokens": 0, "outputTokens": 100, "cacheWriteInputTokens": 10000}
    )
    read = normalize_usage(
        {"inputTokens": 0, "outputTokens": 100, "cacheReadInputTokens": 10000}
    )
    assert (
        baseline["context_tokens"] == write["context_tokens"] == read["context_tokens"]
    )
    assert price_usage(write, "model", card) > price_usage(baseline, "model", card)
    assert price_usage(write, "model", card) + price_usage(
        read, "model", card
    ) < 2 * price_usage(baseline, "model", card)
    assert price_usage(read, "model", card) == pytest.approx(0.0022)
