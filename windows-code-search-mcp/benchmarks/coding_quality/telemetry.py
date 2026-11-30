"""Provider-reported usage; no fabricated token counts or implicit prices."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path


def integer(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


def number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite nonnegative number")
    return value


def rate(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{name} must be a nonnegative USD rate")
    try:
        parsed = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid {name}") from exc
    if not parsed.is_finite() or parsed < 0:
        raise ValueError(f"Invalid {name}")
    return parsed


def read_usage(path: Path | None) -> dict:
    result = {"usageComplete": False, "modelConfig": None, "modelRequests": None,
              "premiumInputTokens": None, "premiumOutputTokens": None, "premiumCachedInputTokens": None, "premiumTotalTokens": None,
              "localInputTokens": None, "localOutputTokens": None, "localCachedInputTokens": None, "localTotalTokens": None,
              "premiumCostUsd": None, "toolCalls": None, "agentSeconds": None}
    if path is None:
        return result
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or type(data.get("complete")) is not bool:
        raise ValueError("Usage must be an object with boolean complete")
    config = data.get("model_config")
    if not isinstance(config, str) or not config.strip():
        raise ValueError("model_config is required (model/version/settings label)")
    result["modelConfig"] = config
    if data.get("tool_calls") is not None:
        result["toolCalls"] = integer(data["tool_calls"], "tool_calls")
    if data.get("wall_seconds") is not None:
        result["agentSeconds"] = number(data["wall_seconds"], "wall_seconds")
    rows = data.get("requests")
    if not isinstance(rows, list):
        raise ValueError("requests must be a list of provider-reported usage records")
    seen = set()
    totals = {tier: [0, 0, 0] for tier in ("premium", "local")}
    cost = Decimal(0)
    priced = True
    for row in rows:
        if not isinstance(row, dict) or row.get("tier") not in totals:
            raise ValueError("Each request must identify tier premium/local")
        model = row.get("model")
        identifier = row.get("request_id")
        if not isinstance(model, str) or not model or not isinstance(identifier, str) or not identifier or identifier in seen:
            raise ValueError("Each usage record needs a model and unique request_id")
        seen.add(identifier)
        i = integer(row.get("input_tokens"), "input_tokens")
        o = integer(row.get("output_tokens"), "output_tokens")
        c = integer(row.get("cached_input_tokens", 0), "cached_input_tokens")
        if c > i:
            raise ValueError("cached_input_tokens cannot exceed total input_tokens")
        tier = row["tier"]
        for idx, amount in enumerate((i, o, c)):
            totals[tier][idx] += amount
        if tier == "premium":
            names = ["input_usd_per_million", "output_usd_per_million"] + (["cached_input_usd_per_million"] if c else [])
            if any(row.get(n) is None for n in names):
                priced = False
            else:
                rates = [rate(row[n], n) for n in names]
                cost += (Decimal(i-c)*rates[0] + Decimal(o)*rates[1] + (Decimal(c)*rates[2] if c else 0)) / 1_000_000
    if not data["complete"]:
        return result
    result.update(usageComplete=True, modelRequests=len(rows))
    for tier, (i, o, c) in totals.items():
        result.update({f"{tier}InputTokens": i, f"{tier}OutputTokens": o, f"{tier}CachedInputTokens": c, f"{tier}TotalTokens": i+o})
    result["premiumCostUsd"] = str(cost) if priced else None
    return result


def compare(left: list[dict], right: list[dict]) -> dict:
    by_left, by_right = ({r["taskId"]: r for r in rows} for rows in (left, right))
    if len(by_left) != len(left) or len(by_right) != len(right):
        raise ValueError("Duplicate task reports")
    ids = sorted(by_left.keys() & by_right.keys())
    if any(by_left[i]["baseCommit"] != by_right[i]["baseCommit"] or
           by_left[i]["harnessDigest"] != by_right[i]["harnessDigest"] for i in ids):
        raise ValueError("Benchmark base or evaluator version differs between runs")
    out = {"pairedTasks": len(ids), "leftOnly": sorted(by_left.keys() - by_right.keys()),
           "rightOnly": sorted(by_right.keys() - by_left.keys()), "leftSolved": 0, "rightSolved": 0,
           "bothSolved": 0, "regressions": [], "improvements": [], "metrics": {},
           "leftModelConfigs": sorted({r["modelConfig"] for r in left if r.get("modelConfig")}),
           "rightModelConfigs": sorted({r["modelConfig"] for r in right if r.get("modelConfig")})}
    for i in ids:
        a, b = by_left[i]["solved"], by_right[i]["solved"]
        out["leftSolved"] += int(a)
        out["rightSolved"] += int(b)
        out["bothSolved"] += int(a and b)
        if a and not b:
            out["regressions"].append(i)
        if b and not a:
            out["improvements"].append(i)
    fields = ("premiumInputTokens", "premiumOutputTokens", "premiumTotalTokens", "localInputTokens", "localOutputTokens", "localTotalTokens",
              "premiumCostUsd", "toolCalls", "agentSeconds", "addedLines", "deletedLines")
    for field in fields:
        eligible = [i for i in ids if by_left[i].get(field) is not None and by_right[i].get(field) is not None]
        if not eligible:
            continue
        def summarize(keys):
            if not keys:
                return None
            a = sum(Decimal(str(by_left[i][field])) for i in keys)
            b = sum(Decimal(str(by_right[i][field])) for i in keys)
            return {"tasks": len(keys), "left": str(a), "right": str(b),
                    "reductionPercent": str(round(100 * (a-b)/a, 2)) if a else None}
        out["metrics"][field] = {"allMeasuredPairs": summarize(eligible),
                                 "bothSolved": summarize([i for i in eligible if by_left[i]["solved"] and by_right[i]["solved"]])}
    return out
