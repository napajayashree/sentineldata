"""A small interpreter for the parts of Amazon States Language that batch.asl.json uses.

It runs the same definition that is deployed, so routing, retries and catches are exercised
locally. Waits between retries are added up instead of slept. Unsupported fields raise an error
rather than being ignored.
"""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Callable

_KNOWN = {
    "Type",
    "Next",
    "Comment",
    "Choices",
    "Default",
    "Resource",
    "ResultPath",
    "Parameters",
    "Retry",
    "Catch",
    "Error",
    "Cause",
    "End",
}


class ExecutionFailed(RuntimeError):
    pass


def _get(path: str, data: dict):
    value = data
    for part in path.removeprefix("$.").split("."):
        value = value[part]
    return value


def _matches(rule: dict, data: dict) -> bool:
    if "And" in rule:
        return all(_matches(r, data) for r in rule["And"])
    unknown = rule.keys() - {"Variable", "StringEquals", "Next"}
    if unknown:
        raise NotImplementedError(f"choice operators {unknown}")
    return _get(rule["Variable"], data) == rule["StringEquals"]


def _parameters(template: dict, data: dict) -> dict:
    return {k.removesuffix(".$"): _get(v, data) if k.endswith(".$") else v for k, v in template.items()}


def _handles(rules: list[dict], error: str) -> dict | None:
    return next((r for r in rules if "States.ALL" in r["ErrorEquals"] or error in r["ErrorEquals"]), None)


def run(definition: dict, payload: dict, invoke: Callable[[str, dict], dict]) -> dict:
    """Run to the end. Returns {status, output, trace, transitions, retry_wait_seconds}."""
    data, name = copy.deepcopy(payload), definition["StartAt"]
    trace, transitions, waited = [], 0, 0.0
    while True:
        state = definition["States"][name]
        if unknown := state.keys() - _KNOWN:
            raise NotImplementedError(f"state fields {unknown}")
        transitions += 1
        kind = state["Type"]
        if kind in ("Succeed", "Fail"):
            trace.append({"state": name, "status": kind})
            return {
                "status": "SUCCEEDED" if kind == "Succeed" else "FAILED",
                "output": data,
                "trace": trace,
                "transitions": transitions,
                "retry_wait_seconds": waited,
            }
        if kind == "Choice":
            name = next((r["Next"] for r in state["Choices"] if _matches(r, data)), state["Default"])
            continue
        if kind != "Task":
            raise NotImplementedError(f"state type {kind}")
        retries = 0
        while True:
            started = time.perf_counter()
            try:
                argument = _parameters(state["Parameters"], data) if "Parameters" in state else data
                # Round trip through JSON, as Step Functions does, so nothing unserializable slips by.
                result = json.loads(json.dumps(invoke(state["Resource"], json.loads(json.dumps(argument)))))
            except NotImplementedError:
                raise
            except Exception as error:
                kind_of_error = type(error).__name__
                trace.append(
                    {
                        "state": name,
                        "status": "error",
                        "error": kind_of_error,
                        "ms": (time.perf_counter() - started) * 1000,
                    }
                )
                rule = _handles(state.get("Retry", []), kind_of_error)
                if rule and retries < rule["MaxAttempts"]:
                    waited += rule["IntervalSeconds"] * rule["BackoffRate"] ** retries
                    retries += 1
                    transitions += 1
                    continue
                catcher = _handles(state.get("Catch", []), kind_of_error)
                if not catcher:
                    raise ExecutionFailed(f"{name}: {error!r}") from error
                data[catcher["ResultPath"].removeprefix("$.")] = {"Error": kind_of_error, "Cause": str(error)}
                name = catcher["Next"]
                break
            trace.append({"state": name, "status": "ok", "ms": (time.perf_counter() - started) * 1000})
            if state.get("ResultPath", "$") is not None:
                data[state["ResultPath"].removeprefix("$.")] = result
            name = state["Next"]
            break
