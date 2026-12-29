"""Mission state machine and atomic persistence, ported from mission-state.mjs (ADR-0031).

Declared divergences (ADR-0031):
- D-MS-1 clock: the source reads ``new Date()``. The port takes a ``clock`` callable (ISO-8601 text). The parity
  fixture normalizes every ISO timestamp on both sides to ``<ts>``; timestamps are not compared by value.
- D-MS-2 date validity: the source uses ``new Date(text).getTime()``, which V8 parses leniently. The port accepts the
  ISO-8601 forms that the fixtures use (date, or date-time with optional fraction and Z/offset). Non-ISO text that V8
  accepts is rejected here; no fixture row depends on it.
- D-MS-3 temporary file: the random temporary name is not reproduced. The temporary file is written, read back,
  parsed and validated, then renamed over the target, as in the source.
- D-MS-4 undefined in JSON: ``JSON.stringify`` drops undefined object keys and writes undefined array items as
  ``null``. The port does the same before writing.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .js_values import UNDEFINED, js_string, js_truthy, nullish
from .mini_swe_command_broker import js_trim

MISSION_STATUS = {
    "PENDING": "PENDING",
    "RUNNING": "RUNNING",
    "WAITING_APPROVAL": "WAITING_APPROVAL",
    "BLOCKED": "BLOCKED",
    "COMPLETED": "COMPLETED",
    "FAILED": "FAILED",
    "COMPLETED_WITH_BLOCKERS": "COMPLETED_WITH_BLOCKERS",
}

WORK_UNIT_STATUS = {
    "PENDING": "PENDING",
    "RUNNING": "RUNNING",
    "PASS": "PASS",
    "BLOCKED": "BLOCKED",
    "PENDING_APPROVAL": "PENDING_APPROVAL",
    "FAILED": "FAILED",
    "RECONCILIATION_REQUIRED": "RECONCILIATION_REQUIRED",
}

_MISSION_KEYS = {"missionId", "createdAt", "updatedAt", "status", "source", "continueOnBlock", "workUnits", "actionHistory"}
_ACTION_KEYS = {"actionType", "missionId", "workUnitId", "timestamp", "actor", "previousState", "newState", "reason"}
_WORK_UNIT_KEYS = {
    "workUnitId", "targetWorkspace", "sourceRef", "task", "summary", "status", "attempts", "executor", "startedAt",
    "finishedAt", "finalDecision", "evidenceRef", "blockerReason", "dependencies", "runtime", "policy", "budget", "risk",
    "approval", "acceptance", "promotionApproval", "isolation", "requirements", "trace",
}
_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?)?(Z|[+-]\d{2}:\d{2})?$"
)
_ISO_TEXT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


class MissionError(Exception):
    """A validation or state error whose message matches the source's Error message."""


def _g(obj: Any, key: str) -> Any:
    return obj.get(key, UNDEFINED) if isinstance(obj, dict) else UNDEFINED


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value is not UNDEFINED


def _is_integer(value: Any) -> bool:
    return _is_num(value) and (isinstance(value, int) or float(value).is_integer())


def _is_obj(value: Any) -> bool:
    return isinstance(value, dict)


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_null(value: Any) -> bool:
    return value is None


def valid_date(value: Any) -> bool:
    """``!isNaN(new Date(value).getTime())`` for the ISO-8601 forms used here (D-MS-2)."""
    if not isinstance(value, str):
        return False
    match = _ISO_RE.match(value)
    if not match:
        return False
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    hour = int(match.group(4) or 0)
    minute = int(match.group(5) or 0)
    second = int(match.group(6) or 0)
    try:
        datetime(year, month, day, hour, minute, second)
    except ValueError:
        return False
    if hour > 23 or minute > 59 or second > 59:
        return False
    offset = match.group(8)
    if offset and offset != "Z":
        hh, mm = int(offset[1:3]), int(offset[4:6])
        if hh > 23 or mm > 59:
            return False
    return True


def _iso_now() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _clock_value(clock: Optional[Callable[[], str]]) -> str:
    return clock() if callable(clock) else _iso_now()


def _first_truthy(*values: Any) -> Any:
    for value in values[:-1]:
        if js_truthy(value):
            return value
    return values[-1]


def _enum_values(table: dict) -> list:
    # A list, not a set: an unhashable value (e.g. a JSON array) must answer False, as JavaScript includes() does.
    return list(table.values())


# ---------------------------------------------------------------------------------------------------------------------
# construction and validation
# ---------------------------------------------------------------------------------------------------------------------

def create_mission(mission_id: Any, source: Any, work_units: Any = None, options: Optional[dict] = None,
                   clock: Optional[Callable[[], str]] = None) -> dict:
    options = {} if options is None else options
    work_units = [] if work_units is None else work_units
    now = _clock_value(clock)
    mission: dict = {
        "missionId": mission_id,
        "createdAt": now,
        "updatedAt": now,
        "status": MISSION_STATUS["PENDING"],
        "source": source,
        "continueOnBlock": nullish(options.get("continueOnBlock", UNDEFINED), False),
        "actionHistory": nullish(options.get("actionHistory", UNDEFINED), []),
        "workUnits": [],
    }
    for wu in work_units:
        unit: dict = {
            "workUnitId": _g(wu, "workUnitId"),
            "sourceRef": nullish(_g(wu, "sourceRef"), None),
            "task": nullish(_g(wu, "task"), None),
            "summary": nullish(_g(wu, "summary"), None),
            "status": nullish(_g(wu, "status"), WORK_UNIT_STATUS["PENDING"]),
            "attempts": nullish(_g(wu, "attempts"), 0),
            "executor": nullish(_g(wu, "executor"), None),
            "startedAt": nullish(_g(wu, "startedAt"), None),
            "finishedAt": nullish(_g(wu, "finishedAt"), None),
            "finalDecision": nullish(_g(wu, "finalDecision"), None),
            "evidenceRef": nullish(_g(wu, "evidenceRef"), None),
            "blockerReason": nullish(_g(wu, "blockerReason"), None),
            "dependencies": nullish(_g(wu, "dependencies"), []),
            "targetWorkspace": nullish(_g(wu, "targetWorkspace"), None),
            "runtime": nullish(_g(wu, "runtime"), None),
            "policy": nullish(_g(wu, "policy"), None),
            "budget": nullish(_g(wu, "budget"), None),
            "risk": nullish(_g(wu, "risk"), None),
            "approval": nullish(_g(wu, "approval"), None),
            "acceptance": nullish(_g(wu, "acceptance"), None),
            "promotionApproval": nullish(_g(wu, "promotionApproval"), None),
            "isolation": nullish(_g(wu, "isolation"), None),
        }
        for optional in ("requirements", "trace"):
            value = _g(wu, optional)
            if value is not UNDEFINED:
                unit[optional] = value
        mission["workUnits"].append(unit)
    validate_mission(mission)
    return mission


def validate_mission(mission: Any) -> None:
    if not isinstance(mission, dict):
        raise MissionError("Mission must be a non-null object")
    for key in mission:
        if key not in _MISSION_KEYS:
            raise MissionError(f"Unknown schema key at mission level: {key}")

    action_history = _g(mission, "actionHistory")
    if action_history is not UNDEFINED:
        if not isinstance(action_history, list):
            raise MissionError("actionHistory must be an array")
        for action in action_history:
            if not isinstance(action, dict):
                raise MissionError("Each action history entry must be a non-null object")
            for key in action:
                if key not in _ACTION_KEYS:
                    raise MissionError(f"Unknown key in action history: {key}")
            if not isinstance(_g(action, "actionType"), str):
                raise MissionError("Invalid actionType")
            if not isinstance(_g(action, "missionId"), str):
                raise MissionError("Invalid missionId in action")
            if not isinstance(_g(action, "workUnitId"), str):
                raise MissionError("Invalid workUnitId in action")
            if not isinstance(_g(action, "timestamp"), str):
                raise MissionError("Invalid timestamp in action")
            actor = _g(action, "actor")
            if actor is not UNDEFINED and not isinstance(actor, str):
                raise MissionError("Invalid actor")
            if not isinstance(_g(action, "previousState"), str):
                raise MissionError("Invalid previousState")
            if not isinstance(_g(action, "newState"), str):
                raise MissionError("Invalid newState")
            reason = _g(action, "reason")
            if reason is not UNDEFINED and not isinstance(reason, str):
                raise MissionError("Invalid reason")

    mission_id = _g(mission, "missionId")
    if not isinstance(mission_id, str) or not js_trim(mission_id):
        raise MissionError("Invalid or missing missionId")
    if not isinstance(_g(mission, "createdAt"), str) or not valid_date(_g(mission, "createdAt")):
        raise MissionError("Invalid or missing createdAt timestamp")
    if not isinstance(_g(mission, "updatedAt"), str) or not valid_date(_g(mission, "updatedAt")):
        raise MissionError("Invalid or missing updatedAt timestamp")
    if _g(mission, "status") not in _enum_values(MISSION_STATUS):
        raise MissionError(f"Unknown status: {js_string(_g(mission, 'status'))}")
    if not isinstance(_g(mission, "source"), str):
        raise MissionError("Invalid or missing source")
    if not isinstance(_g(mission, "continueOnBlock"), bool):
        raise MissionError("Invalid or missing continueOnBlock")
    work_units = _g(mission, "workUnits")
    if not isinstance(work_units, list):
        raise MissionError("workUnits must be an array")

    ids: set = set()
    for wu in work_units:
        _validate_work_unit(wu, ids)

    for wu in work_units:
        deps = _g(wu, "dependencies")
        if isinstance(deps, list) and deps:
            for dep in deps:
                if dep not in ids:
                    raise MissionError(
                        f"Work Unit {js_string(_g(wu, 'workUnitId'))} has dependency on non-existent Work Unit {js_string(dep)}")

    status = _g(mission, "status")
    if status == MISSION_STATUS["COMPLETED"]:
        if any(_g(wu, "status") != WORK_UNIT_STATUS["PASS"] for wu in work_units):
            raise MissionError("Mission status is COMPLETED but contains non-PASS Work Units")
    if status == MISSION_STATUS["FAILED"]:
        if not any(_g(wu, "status") == WORK_UNIT_STATUS["FAILED"] for wu in work_units):
            raise MissionError("Mission status is FAILED but contains no FAILED Work Units")
    if status == MISSION_STATUS["COMPLETED_WITH_BLOCKERS"]:
        if any(_g(wu, "status") in (WORK_UNIT_STATUS["PENDING"], WORK_UNIT_STATUS["RUNNING"]) for wu in work_units):
            raise MissionError("Mission status is COMPLETED_WITH_BLOCKERS but contains PENDING or RUNNING Work Units")
        if not any(_g(wu, "status") == WORK_UNIT_STATUS["BLOCKED"] for wu in work_units):
            raise MissionError("Mission status is COMPLETED_WITH_BLOCKERS but contains no BLOCKED Work Units")


def _validate_work_unit(wu: Any, ids: set) -> None:
    if not isinstance(wu, dict):
        raise MissionError("Each Work Unit must be a non-null object")
    for key in wu:
        if key not in _WORK_UNIT_KEYS:
            raise MissionError(f"Unknown schema key in Work Unit: {key}")
    wu_id = _g(wu, "workUnitId")
    if not isinstance(wu_id, str) or not js_trim(wu_id):
        raise MissionError("Invalid or missing workUnitId in Work Unit")
    if wu_id in ids:
        raise MissionError(f"Duplicate workUnitId: {wu_id}")
    ids.add(wu_id)

    _nullable_string(wu, "sourceRef", "Invalid sourceRef in Work Unit")
    _nullable_string(wu, "task", "Invalid task in Work Unit")
    _nullable_string(wu, "summary", "Invalid summary in Work Unit")
    if _g(wu, "status") not in _enum_values(WORK_UNIT_STATUS):
        raise MissionError(f"Unknown Work Unit status: {js_string(_g(wu, 'status'))}")
    attempts = _g(wu, "attempts")
    if not _is_num(attempts) or attempts < 0 or not _is_integer(attempts):
        raise MissionError("Invalid attempts in Work Unit")
    _nullable_string(wu, "executor", "Invalid executor in Work Unit")
    _nullable_date(wu, "startedAt", "Invalid startedAt in Work Unit")
    _nullable_date(wu, "finishedAt", "Invalid finishedAt in Work Unit")
    _nullable_string(wu, "finalDecision", "Invalid finalDecision in Work Unit")
    _nullable_string(wu, "evidenceRef", "Invalid evidenceRef in Work Unit")
    _nullable_string(wu, "blockerReason", "Invalid blockerReason in Work Unit")

    deps = _g(wu, "dependencies")
    if deps is not UNDEFINED and deps is not None:
        if not isinstance(deps, list):
            raise MissionError("dependencies in Work Unit must be an array")
        for dep in deps:
            if not isinstance(dep, str):
                raise MissionError("dependencies elements must be strings")

    for key in ("runtime", "policy", "budget", "risk", "approval", "acceptance", "promotionApproval", "isolation"):
        value = _g(wu, key)
        if value is not None and not isinstance(value, dict):
            raise MissionError(f"Invalid {key} in Work Unit")

    requirements = _g(wu, "requirements")
    if requirements is not UNDEFINED and requirements is not None:
        _validate_requirements(wu, requirements)
    else:
        trace = _g(wu, "trace")
        if trace is not UNDEFINED and trace is not None:
            raise MissionError("trace array cannot exist without requirements array")

    status = _g(wu, "status")
    wu_name = js_string(wu_id)
    if status == WORK_UNIT_STATUS["PASS"]:
        if attempts == 0:
            raise MissionError(f"Work Unit {wu_name} is PASS but attempts is 0")
        if not _g(wu, "startedAt") or not _g(wu, "finishedAt"):
            raise MissionError(f"Work Unit {wu_name} is PASS but lacks timestamps")
        if _g(wu, "finalDecision") != "PASS":
            raise MissionError(f"Work Unit {wu_name} is PASS but finalDecision is {js_string(_g(wu, 'finalDecision'))}")
    if status == WORK_UNIT_STATUS["FAILED"]:
        if attempts == 0:
            raise MissionError(f"Work Unit {wu_name} is FAILED but attempts is 0")
        if not _g(wu, "startedAt") or not _g(wu, "finishedAt"):
            raise MissionError(f"Work Unit {wu_name} is FAILED but lacks timestamps")
        decision = _g(wu, "finalDecision")
        if decision is None or decision == "PASS":
            raise MissionError(f"Work Unit {wu_name} is FAILED but finalDecision is {js_string(decision)}")
    if status == WORK_UNIT_STATUS["BLOCKED"] and _g(wu, "blockerReason") is None:
        raise MissionError(f"Work Unit {wu_name} is BLOCKED but lacks blockerReason")
    if status == WORK_UNIT_STATUS["RUNNING"]:
        if attempts == 0:
            raise MissionError(f"Work Unit {wu_name} is RUNNING but attempts is 0")
        if not _g(wu, "startedAt"):
            raise MissionError(f"Work Unit {wu_name} is RUNNING but lacks startedAt")


def _nullable_string(obj: dict, key: str, message: str) -> None:
    value = _g(obj, key)
    if value is not None and not isinstance(value, str):
        raise MissionError(message)


def _nullable_date(obj: dict, key: str, message: str) -> None:
    value = _g(obj, key)
    if value is not None and not (isinstance(value, str) and valid_date(value)):
        raise MissionError(message)


def _validate_requirements(wu: dict, requirements: Any) -> None:
    if not isinstance(requirements, list):
        raise MissionError("requirements must be an array")
    req_ids: set = set()
    ac_ids: set = set()
    for req in requirements:
        if req is None or not isinstance(req, (dict, list)):
            raise MissionError("requirement must be an object")
        if not isinstance(_g(req, "id"), str):
            raise MissionError("requirement.id must be a string")
        if _g(req, "id") in req_ids:
            raise MissionError(f"Duplicate requirement ID: {_g(req, 'id')}")
        req_ids.add(_g(req, "id"))
        criteria = _g(req, "acceptanceCriteria")
        if criteria is not UNDEFINED and criteria is not None:
            if not isinstance(criteria, list):
                raise MissionError("acceptanceCriteria must be an array")
            for ac in criteria:
                if ac is None or not isinstance(ac, (dict, list)):
                    raise MissionError("acceptanceCriterion must be an object")
                if not isinstance(_g(ac, "id"), str):
                    raise MissionError("acceptanceCriterion.id must be a string")
                if _g(ac, "id") in ac_ids:
                    raise MissionError(f"Duplicate acceptanceCriterion ID: {_g(ac, 'id')}")
                ac_ids.add(_g(ac, "id"))
                expected = _g(ac, "expectedOutcome")
                if expected is not UNDEFINED and not isinstance(expected, str):
                    raise MissionError("expectedOutcome must be a string")
                required = _g(ac, "evidenceRequired")
                if required is not UNDEFINED and not isinstance(required, bool):
                    raise MissionError("evidenceRequired must be a boolean")

    trace = _g(wu, "trace")
    if trace is not UNDEFINED and trace is not None:
        if not isinstance(trace, list):
            raise MissionError("trace must be an array")
        for entry in trace:
            if entry is None or not isinstance(entry, (dict, list)):
                raise MissionError("trace element must be an object")
            if not isinstance(_g(entry, "requirementId"), str):
                raise MissionError("trace.requirementId must be a string")
            if _g(entry, "requirementId") not in req_ids:
                raise MissionError(f"trace references non-existent requirement: {_g(entry, 'requirementId')}")
            if not isinstance(_g(entry, "acceptanceCriterionId"), str):
                raise MissionError("trace.acceptanceCriterionId must be a string")
            if _g(entry, "acceptanceCriterionId") not in ac_ids:
                raise MissionError(f"trace references non-existent criterion: {_g(entry, 'acceptanceCriterionId')}")
            check_id = _g(entry, "checkId")
            if check_id is not UNDEFINED and not isinstance(check_id, str):
                raise MissionError("trace.checkId must be a string")
            evidence = _g(entry, "evidenceRef")
            if evidence is not UNDEFINED and evidence is not None and not isinstance(evidence, str):
                raise MissionError("trace.evidenceRef must be a string")
            result = _g(entry, "result")
            if result is not UNDEFINED and not isinstance(result, str):
                raise MissionError("trace.result must be a string")

    if _g(wu, "status") == WORK_UNIT_STATUS["PASS"]:
        trace_list = trace if isinstance(trace, list) else []
        covered_reqs = {_g(t, "requirementId") for t in trace_list}
        covered_acs = {_g(t, "acceptanceCriterionId") for t in trace_list}
        for req in requirements:
            criteria = _g(req, "acceptanceCriteria")
            if _g(req, "id") not in covered_reqs:
                if not isinstance(criteria, list) or len(criteria) == 0:
                    raise MissionError(
                        f"Work Unit {js_string(_g(wu, 'workUnitId'))} is PASS but has orphan requirement (no criteria): {_g(req, 'id')}")
            if isinstance(criteria, list):
                for ac in criteria:
                    if _g(ac, "id") not in covered_acs:
                        raise MissionError(
                            f"Work Unit {js_string(_g(wu, 'workUnitId'))} is PASS but has orphan criterion: {_g(ac, 'id')}")
                    if js_truthy(_g(ac, "evidenceRequired")):
                        traces = [t for t in trace_list if _g(t, "acceptanceCriterionId") == _g(ac, "id")]
                        if not any(js_truthy(_g(t, "evidenceRef")) for t in traces):
                            raise MissionError(
                                f"Work Unit {js_string(_g(wu, 'workUnitId'))} is PASS but missing required evidence for criterion: {_g(ac, 'id')}")


# ---------------------------------------------------------------------------------------------------------------------
# persistence (D-MS-3, D-MS-4)
# ---------------------------------------------------------------------------------------------------------------------

def _json_text(value: Any) -> Any:
    """JSON.stringify semantics for undefined: dropped from objects, null in arrays."""
    if isinstance(value, dict):
        return {k: _json_text(v) for k, v in value.items() if v is not UNDEFINED}
    if isinstance(value, list):
        return [None if v is UNDEFINED else _json_text(v) for v in value]
    return value


def missions_dir(directory: str) -> Path:
    return Path(directory) / ".smag" / "missions"


async def save_mission(mission: dict, directory: str) -> None:
    validate_mission(mission)
    target_dir = missions_dir(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / f"{mission['missionId']}.json"
    fd, temp_name = tempfile.mkstemp(prefix=f"{mission['missionId']}.", suffix=".tmp", dir=target_dir)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(_json_text(mission), indent=2, ensure_ascii=False) + "\n")
        try:
            parsed = json.loads(temp_path.read_text(encoding="utf-8"))
            validate_mission(parsed)
        except MissionError as error:
            temp_path.unlink(missing_ok=True)
            raise MissionError(f"Validation failed for temporary save file: {error}") from error
        os.replace(temp_path, target_path)
    except MissionError:
        raise
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


async def load_mission(mission_id: Any, directory: str, clock: Optional[Callable[[], str]] = None) -> dict:
    if not isinstance(mission_id, str) or not js_trim(mission_id) or "/" in mission_id or "\\" in mission_id:
        raise MissionError("Invalid missionId")
    path = missions_dir(directory) / f"{mission_id}.json"
    mission = json.loads(path.read_text(encoding="utf-8"))
    validate_mission(mission)

    mutated = False
    for wu in mission["workUnits"]:
        if wu["status"] == WORK_UNIT_STATUS["RUNNING"]:
            wu["status"] = WORK_UNIT_STATUS["RECONCILIATION_REQUIRED"]
            wu["finishedAt"] = _clock_value(clock)
            mutated = True
    if mutated:
        update_mission_status(mission, clock)
        await save_mission(mission, directory)
    return mission


# ---------------------------------------------------------------------------------------------------------------------
# status and transitions
# ---------------------------------------------------------------------------------------------------------------------

def update_mission_status(mission: dict, clock: Optional[Callable[[], str]] = None) -> None:
    work_units = mission["workUnits"]
    if len(work_units) == 0:
        mission["status"] = MISSION_STATUS["PENDING"]
        return
    flags = {"running": False, "reconciliation": False, "pendingApproval": False,
             "blocked": False, "failed": False, "pending": False}
    for wu in work_units:
        status = wu["status"]
        if status == WORK_UNIT_STATUS["FAILED"]:
            flags["failed"] = True
        elif status == WORK_UNIT_STATUS["RECONCILIATION_REQUIRED"]:
            flags["reconciliation"] = True
        elif status == WORK_UNIT_STATUS["PENDING_APPROVAL"]:
            flags["pendingApproval"] = True
        elif status == WORK_UNIT_STATUS["BLOCKED"]:
            flags["blocked"] = True
        elif status == WORK_UNIT_STATUS["RUNNING"]:
            flags["running"] = True
        elif status == WORK_UNIT_STATUS["PENDING"]:
            flags["pending"] = True

    if flags["failed"]:
        mission["status"] = MISSION_STATUS["FAILED"]
    elif flags["reconciliation"]:
        mission["status"] = MISSION_STATUS["BLOCKED"]
    elif flags["pendingApproval"]:
        mission["status"] = MISSION_STATUS["WAITING_APPROVAL"]
    elif flags["blocked"]:
        if mission.get("continueOnBlock") is True and not flags["pending"] and not flags["running"]:
            mission["status"] = MISSION_STATUS["COMPLETED_WITH_BLOCKERS"]
        else:
            mission["status"] = MISSION_STATUS["BLOCKED"]
    elif flags["running"]:
        mission["status"] = MISSION_STATUS["RUNNING"]
    elif flags["pending"]:
        mission["status"] = MISSION_STATUS["RUNNING"]
    else:
        mission["status"] = MISSION_STATUS["COMPLETED"]
    mission["updatedAt"] = _clock_value(clock)


def get_next_eligible_work_unit(mission: dict) -> Optional[dict]:
    blocking = {WORK_UNIT_STATUS["BLOCKED"], WORK_UNIT_STATUS["FAILED"],
                WORK_UNIT_STATUS["PENDING_APPROVAL"], WORK_UNIT_STATUS["RECONCILIATION_REQUIRED"]}
    has_blocker = any(wu["status"] in blocking for wu in mission["workUnits"])
    if has_blocker and mission.get("continueOnBlock") is not True:
        return None
    for wu in mission["workUnits"]:
        if wu["status"] != WORK_UNIT_STATUS["PENDING"]:
            continue
        deps = wu.get("dependencies")
        if isinstance(deps, list) and len(deps) > 0:
            unresolved = False
            for dep_id in deps:
                dep = next((w for w in mission["workUnits"] if w["workUnitId"] == dep_id), None)
                if dep is None or dep["status"] != WORK_UNIT_STATUS["PASS"]:
                    unresolved = True
                    break
            if unresolved:
                continue
        return wu
    return None


async def select_and_start_next_work_unit(mission: dict, directory: str, executor_name: str = "default-executor",
                                          clock: Optional[Callable[[], str]] = None) -> Optional[dict]:
    wu = get_next_eligible_work_unit(mission)
    if wu is None:
        update_mission_status(mission, clock)
        await save_mission(mission, directory)
        return None
    now = _clock_value(clock)
    wu["status"] = WORK_UNIT_STATUS["RUNNING"]
    wu["attempts"] += 1
    wu["executor"] = executor_name
    wu["startedAt"] = now
    wu["finishedAt"] = None
    wu["finalDecision"] = None
    wu["evidenceRef"] = None
    wu["blockerReason"] = None
    mission["status"] = MISSION_STATUS["RUNNING"]
    mission["updatedAt"] = _clock_value(clock)
    await save_mission(mission, directory)
    return wu


def _find(mission: dict, wu_id: Any) -> Optional[dict]:
    return next((w for w in mission["workUnits"] if w["workUnitId"] == wu_id), None)


async def record_work_unit_result(mission: dict, work_unit_id: Any, supervise_result: Any, directory: str,
                                  clock: Optional[Callable[[], str]] = None) -> dict:
    wu = _find(mission, work_unit_id)
    if wu is None:
        raise MissionError(f"Work Unit {js_string(work_unit_id)} not found in mission")
    decision = _g(supervise_result, "finalDecision")
    wu["finalDecision"] = decision
    evidence_package = _g(supervise_result, "evidencePackage")
    wu["evidenceRef"] = _first_truthy(_g(evidence_package, "evidenceRef"), _g(supervise_result, "evidenceRef"), None)
    if js_truthy(_g(supervise_result, "executor")):
        wu["executor"] = _g(supervise_result, "executor")

    if decision == "PASS":
        wu["status"] = WORK_UNIT_STATUS["PASS"]
    elif decision == "PENDING_APPROVAL":
        wu["status"] = WORK_UNIT_STATUS["PENDING_APPROVAL"]
    elif decision == "BLOCKED" or (isinstance(decision, str) and decision.startswith("BLOCKED_")):
        wu["status"] = WORK_UNIT_STATUS["BLOCKED"]
        wu["blockerReason"] = _first_truthy(_g(supervise_result, "reason"), "blocked by governance policy")
    else:
        wu["status"] = WORK_UNIT_STATUS["FAILED"]

    wu["finishedAt"] = _clock_value(clock)
    update_mission_status(mission, clock)
    await save_mission(mission, directory)
    return wu


async def reconcile_work_unit(mission: dict, work_unit_id: Any, action: Any, directory: str,
                              clock: Optional[Callable[[], str]] = None) -> dict:
    wu = _find(mission, work_unit_id)
    if wu is None:
        raise MissionError(f"Work Unit {js_string(work_unit_id)} not found in mission")
    if wu["status"] != WORK_UNIT_STATUS["RECONCILIATION_REQUIRED"]:
        raise MissionError(f"Work Unit {js_string(work_unit_id)} is not in RECONCILIATION_REQUIRED state")
    if action == "retry":
        wu["status"] = WORK_UNIT_STATUS["PENDING"]
        wu["finishedAt"] = None
        wu["finalDecision"] = None
        wu["blockerReason"] = None
    elif action == "fail":
        wu["status"] = WORK_UNIT_STATUS["FAILED"]
        wu["finalDecision"] = "RECONCILIATION_FAILED"
        wu["finishedAt"] = _clock_value(clock)
    elif action == "pass":
        wu["status"] = WORK_UNIT_STATUS["PASS"]
        wu["finalDecision"] = "PASS"
        wu["finishedAt"] = _clock_value(clock)
    else:
        raise MissionError(f"Invalid reconciliation action: {js_string(action)}")
    update_mission_status(mission, clock)
    await save_mission(mission, directory)
    return wu
