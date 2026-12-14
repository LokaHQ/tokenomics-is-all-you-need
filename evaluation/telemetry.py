"""Shared token accounting and dated Bedrock pricing for all harnesses."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

BUCKETS = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cache_read_tokens": "cache_read",
    "cache_write_tokens": "cache_write",
}


def normalize_usage(usage: dict | None) -> dict | None:
    """Keep Bedrock's non-cached input separate from cache token buckets."""
    if not isinstance(usage, dict):
        return None
    result = {
        "input_tokens": int(usage.get("inputTokens", 0)),
        "output_tokens": int(usage.get("outputTokens", 0)),
        "cache_read_tokens": int(usage.get("cacheReadInputTokens", 0)),
        "cache_write_tokens": int(usage.get("cacheWriteInputTokens", 0)),
    }
    result["context_tokens"] = sum(
        result[key]
        for key in ("input_tokens", "cache_read_tokens", "cache_write_tokens")
    )
    result["total_tokens"] = int(
        usage.get("totalTokens", result["context_tokens"] + result["output_tokens"])
    )
    return result


def load_rate_card(path: Path | None) -> dict | None:
    """Load a rate snapshot; never infer a missing model or rate."""
    if path is None:
        return None
    card = json.loads(path.read_text(encoding="utf-8"))
    if card.get("currency") != "USD" or not card.get("source"):
        raise ValueError("Rate card needs currency USD and a pricing source")
    try:
        date.fromisoformat(card["effective_date"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Rate card needs an ISO effective_date") from exc
    if not isinstance(card.get("models"), dict) or not card["models"]:
        raise ValueError("Rate card needs a nonempty models map")
    for model, rates in card["models"].items():
        if not model or not isinstance(rates, dict):
            raise ValueError("Each model needs a rate map")
        _check_rates(model, rates, limit="max_context_tokens")
        tier = rates.get("long_context")
        if tier is not None:
            if not isinstance(tier, dict) or "above_context_tokens" not in tier:
                raise ValueError(f"Long-context tier for {model} needs a threshold")
            _check_rates(f"{model} long context", tier, limit="above_context_tokens")
    return card


def _check_rates(name: str, rates: dict, limit: str) -> None:
    if not {"input", "output"} <= rates.keys():
        raise ValueError(f"Input and output rates required for {name}")
    for bucket, rate in rates.items():
        if bucket == "long_context" and limit == "max_context_tokens":
            continue
        if bucket == limit:
            if not isinstance(rate, int) or rate < 1:
                raise ValueError(f"Invalid context limit for {name}")
            continue
        try:
            value = Decimal(str(rate))
        except Exception as exc:
            raise ValueError(f"Invalid {bucket} rate for {name}") from exc
        if bucket not in BUCKETS.values() or not value.is_finite() or value < 0:
            raise ValueError(f"Invalid {bucket} rate for {name}")


def price_usage(usage: dict | None, model_id: str, card: dict | None) -> float | None:
    """Return USD for reported usage, or null if any needed rate is absent."""
    if usage is None or card is None:
        return None
    rates = card.get("models", {}).get(model_id)
    if rates is None:
        return None
    if usage["context_tokens"] > rates.get("max_context_tokens", float("inf")):
        return None
    # Bill the whole request at the tier its prompt size falls in.
    tier = rates.get("long_context")
    if tier is not None and usage["context_tokens"] > tier["above_context_tokens"]:
        rates = tier
    total = Decimal(0)
    for field, bucket in BUCKETS.items():
        tokens = usage[field]
        if tokens and bucket not in rates:
            return None
        total += Decimal(tokens) * Decimal(str(rates.get(bucket, 0)))
    return float(total / Decimal(1_000_000))


def sum_known_costs(calls: list[dict]) -> float | None:
    """Do not report a partial total as the complete spend."""
    if any(call.get("cost_usd") is None for call in calls):
        return None
    return float(sum(Decimal(str(call["cost_usd"])) for call in calls))


def estimate_tokens(value: object) -> int:
    """Estimate context size without writing its content to the metric record."""
    return (len(json.dumps(value, ensure_ascii=False, default=str)) + 3) // 4


def model_timing(duration_seconds: float | None, metrics: dict | None) -> dict:
    """Extract SDK first-content and provider latency without inventing values.

    The remainder combines clocks with different start boundaries and includes
    streaming and local processing; it is not model-only generation time.
    """
    metrics = metrics if isinstance(metrics, dict) else {}

    def seconds(key: str) -> float | None:
        value = metrics.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return None
        return value / 1000

    first = seconds("timeToFirstByteMs")
    provider = seconds("latencyMs")
    remainder = (
        round(duration_seconds - first, 3)
        if first is not None
        and duration_seconds is not None
        and first <= duration_seconds
        else None
    )
    return {
        "time_to_first_content_seconds": first,
        "after_first_content_seconds": remainder,
        "bedrock_reported_latency_seconds": provider,
    }


def summarize_model_timing(calls: list[dict]) -> dict:
    """Aggregate each timing only when all model calls have that measurement."""
    fields = (
        "time_to_first_content_seconds",
        "after_first_content_seconds",
        "bedrock_reported_latency_seconds",
    )
    result = {"model_call_count": len(calls)}
    for field in fields:
        values = [call.get(field) for call in calls if call.get(field) is not None]
        result[f"{field}_available_calls"] = len(values)
        result[field] = (
            round(sum(values), 3) if calls and len(values) == len(calls) else None
        )
    return result
