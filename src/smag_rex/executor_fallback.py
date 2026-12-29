"""Supervised executor fallback, ported from smag-governance/src/executor-fallback.mjs.

Fallback happens only after RUNTIME_FAILED, only to executors in the
authorized list, in order, and always leaves an explicit execution log.
Governance blocks and acceptance failures stop the chain.

Known properties of the source, kept as-is and documented in the ADR review:
- the J8 "unauthorized fallback" check compares against the same list that
  builds the chain, so it cannot fire through this entry point;
- the budget is read from the object passed in; this function never updates it,
  so budget enforcement depends on the caller mutating that same object.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Mapping, Optional


def _executor_summary(executor: Mapping[str, Any]) -> dict:
    summary: dict = {"id": executor.get("id")}
    if executor.get("name") is not None:
        summary["name"] = executor["name"]
    return summary


def _build_result(log: list, final_decision: str, final_executor: Optional[Mapping[str, Any]], used_fallback: bool) -> dict:
    return {
        "finalDecision": final_decision,
        "finalExecutor": _executor_summary(final_executor) if final_executor else None,
        "usedFallback": used_fallback,
        "executionLog": log,
        "totalAttempts": len(log),
    }


async def run_with_fallback(
    primary_executor: Mapping[str, Any],
    authorized_fallbacks: Optional[list] = None,
    run_supervised: Optional[Callable[[Mapping[str, Any], int], Awaitable[Mapping[str, Any]]]] = None,
    budget: Optional[Mapping[str, Any]] = None,
) -> dict:
    fallbacks = authorized_fallbacks or []
    chain = [primary_executor, *fallbacks]
    log: list = []
    shared_budget = budget

    for i, executor in enumerate(chain):
        is_fallback = i > 0

        if is_fallback and not any(f.get("id") == executor.get("id") for f in fallbacks):
            log.append({
                "executor": executor.get("id"),
                "attempt": i + 1,
                "result": {"finalDecision": "BLOCKED", "reason": f'executor "{executor.get("id")}" not in authorized fallback list'},
                "isFallback": is_fallback,
            })
            break

        if shared_budget is not None and shared_budget.get("status") == "EXCEEDED":
            log.append({
                "executor": executor.get("id"),
                "attempt": i + 1,
                "result": {"finalDecision": "BLOCKED", "reason": f'budget exceeded: {shared_budget.get("reason")}'},
                "isFallback": is_fallback,
            })
            break

        result = await run_supervised(executor, i + 1)

        entry: dict = {"executor": executor.get("id")}
        if executor.get("name") is not None:
            entry["executorName"] = executor["name"]
        entry.update({"attempt": i + 1, "result": result, "isFallback": is_fallback, "startedClean": True})
        log.append(entry)

        if result.get("finalDecision") == "PASS":
            return _build_result(log, result["finalDecision"], executor, i > 0)

        if result.get("finalDecision") != "RUNTIME_FAILED":
            return _build_result(log, result.get("finalDecision"), executor, is_fallback)

        if i >= len(chain) - 1:
            break

    last = log[-1] if log else None
    if last is not None:
        last_decision = (last.get("result") or {}).get("finalDecision") or "INTERNAL_FAILURE"
        final_executor = {"id": last["executor"], "name": last.get("executorName")} if "executorName" in last else {"id": last["executor"]}
    else:
        last_decision = "INTERNAL_FAILURE"
        final_executor = None
    return _build_result(log, last_decision, final_executor, len(log) > 1)
