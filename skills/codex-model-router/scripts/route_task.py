#!/usr/bin/env python3
"""Deterministic policy checker; recommends a route but never spawns a worker."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, replace

DIMENSIONS = ("scope", "reasoning", "ambiguity", "dependencies", "risk", "context")
PHASES = ("triage", "analysis", "design", "implementation", "verification")
EFFORTS = ("Low", "Medium", "High", "XHigh", "Max", "Ultra")
WORKHORSE_MIN_SCORE = 5
WORKHORSE_HIGH_MIN_SCORE = 12
FRONTIER_MIN_SCORE = 15
FRONTIER_XHIGH_MIN_SCORE = 17
FRONTIER_MAX_MIN_SCORE = 19
FRONTIER_ULTRA_MIN_SCORE = 21
MODEL_PREFERENCES = {
    "Mechanical": ("gpt-6.1-terra", "gpt-6.2-sol"),
    "Scoped": ("gpt-6.1-terra", "gpt-6.2-sol"),
    "Workhorse": ("gpt-6.2-sol",),
    "Frontier": ("gpt-6.3-astra", "gpt-6.2-sol"),
}
DEFAULT_MODELS = tuple(dict.fromkeys(model for models in MODEL_PREFERENCES.values() for model in models))


@dataclass(frozen=True)
class RouteInput:
    scope: int
    reasoning: int
    ambiguity: int
    dependencies: int
    risk: int
    context: int
    phase: str = "analysis"
    large_mechanical: bool = False
    small_difficult: bool = False
    scoped_task: bool = False
    settled_plan: bool = False
    bounded_verification: bool = False
    execution_failure: bool = False
    missing_context: bool = False
    reasoning_failures: int = 0
    routing_capability: str = "subtask"
    technical_execution: bool = True
    available_models: tuple[str, ...] = DEFAULT_MODELS
    frontier_justified: bool = False
    frontier_evidence: str = ""
    explicit_model: str | None = None
    explicit_reasoning: str | None = None
    supported_reasoning: dict[str, tuple[str, ...]] | None = None

    @property
    def score(self) -> int:
        return sum(getattr(self, dimension) for dimension in DIMENSIONS)


def base_capability(score: int) -> str:
    if score < WORKHORSE_MIN_SCORE:
        return "Mechanical"
    if score < FRONTIER_MIN_SCORE:
        return "Workhorse"
    return "Frontier candidate"


def frontier_eligible(task: RouteInput) -> bool:
    direct = task.score >= FRONTIER_MIN_SCORE and task.reasoning >= 3 and (
        task.ambiguity >= 3 or task.dependencies >= 3
    )
    exceptional = task.frontier_justified and bool(task.frontier_evidence.strip()) and task.reasoning >= 3
    return direct or exceptional


def validate_input(task: RouteInput) -> None:
    for name in DIMENSIONS:
        value = getattr(task, name)
        if type(value) is not int or not 0 <= value <= 4:
            raise ValueError(f"{name} must be an integer from 0 to 4")
    if task.phase not in PHASES or task.routing_capability not in ("subtask", "unavailable"):
        raise ValueError("invalid phase or routing capability")
    if type(task.reasoning_failures) is not int or task.reasoning_failures < 0:
        raise ValueError("reasoning_failures must be a nonnegative integer")
    if task.explicit_reasoning is not None and task.explicit_reasoning not in EFFORTS:
        raise ValueError(f"explicit_reasoning must be one of {EFFORTS}")
    if task.frontier_justified and not task.frontier_evidence.strip():
        raise ValueError("frontier_justified requires a concrete frontier_evidence rationale")
    if task.large_mechanical and task.small_difficult:
        raise ValueError("large_mechanical and small_difficult are contradictory")
    if task.settled_plan and task.phase != "implementation":
        raise ValueError("settled_plan applies only to implementation")
    if task.bounded_verification and task.phase != "verification":
        raise ValueError("bounded_verification applies only to verification")
    if task.supported_reasoning is not None:
        if not isinstance(task.supported_reasoning, dict):
            raise ValueError("supported_reasoning must map model identifiers to effort lists")
        for model, levels in task.supported_reasoning.items():
            if not isinstance(model, str) or not isinstance(levels, (list, tuple)) or any(level not in EFFORTS for level in levels):
                raise ValueError("supported_reasoning contains an invalid model or effort list")


def select_model(capability: str, task: RouteInput) -> str | None:
    if task.explicit_model is not None:
        return task.explicit_model if task.explicit_model in task.available_models else None
    return next((model for model in MODEL_PREFERENCES[capability] if model in task.available_models), None)


def select_reasoning(task: RouteInput, capability: str, escalating: bool) -> str:
    if task.explicit_reasoning is not None:
        return task.explicit_reasoning
    if capability == "Frontier":
        score = task.score
        high_ambiguity = task.ambiguity >= 3
        high_dependencies = task.dependencies >= 3
        if task.reasoning == 4:
            if score >= FRONTIER_ULTRA_MIN_SCORE and high_ambiguity and high_dependencies:
                return "Ultra"
            if score >= FRONTIER_MAX_MIN_SCORE and (high_ambiguity or high_dependencies):
                return "Max"
            if task.frontier_justified:
                return "XHigh"
        return "XHigh" if score >= FRONTIER_XHIGH_MIN_SCORE else "High"
    if task.explicit_model in ("gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra"):
        return "High"
    if capability == "Scoped":
        return "Medium"
    if capability == "Mechanical":
        return "Medium" if task.reasoning >= 2 and not task.large_mechanical else "Low"
    if task.settled_plan and not task.small_difficult and not escalating:
        return "Medium"
    if escalating or task.small_difficult or task.reasoning >= 3 or task.score >= WORKHORSE_HIGH_MIN_SCORE:
        return "High"
    return "Medium"


def route_task(task: RouteInput) -> dict[str, object]:
    validate_input(task)
    result: dict[str, object] = {
        "mode": "subtask", "phase": task.phase, "score": task.score,
        "recommended_capability": None, "recommended_model": None,
        "recommended_reasoning": None, "host_reasoning_verified": False,
        "context_strategy": ("target", "target", "direct-dependencies", "module", "repository")[task.context],
        "action": "spawn a selected execution subtask, then report its completed result to the parent",
        "notes": [],
    }
    notes = result["notes"]
    if not task.technical_execution:
        result.update(mode="skipped", action="answer informational request without routing")
        return result
    capability = base_capability(task.score)
    if frontier_eligible(task):
        capability = "Frontier"
        notes.append("task scores or documented evidence meet the Frontier capability gate")
    elif capability == "Frontier candidate":
        capability = "Workhorse"
        notes.append("score alone does not justify Astra; use Workhorse High")
    if task.large_mechanical:
        capability = "Mechanical"
        notes.append("large mechanical work stays on the low tier with targeted validation")
    elif (task.small_difficult or task.reasoning >= 3) and capability == "Mechanical":
        capability = "Workhorse"
    if task.settled_plan and not task.large_mechanical:
        capability = "Workhorse"
        notes.append("implementation against a settled plan de-escalates the completed uncertain phase")
    elif task.bounded_verification and not task.small_difficult:
        capability = "Mechanical"
        notes.append("explicitly bounded verification uses the low tier")
    if (
        task.scoped_task and capability == "Workhorse" and task.score < WORKHORSE_HIGH_MIN_SCORE
        and task.reasoning < 3 and task.risk < 3 and not task.small_difficult
        and not task.settled_plan and task.reasoning_failures < 2
    ):
        capability = "Scoped"
        notes.append("well-defined scoped code fix or visual workflow uses the Scoped tier with verification")
    escalating = task.reasoning_failures >= 2 and not (task.execution_failure or task.missing_context)
    if escalating:
        if capability == "Mechanical":
            capability = "Workhorse"
        notes.append("two meaningful reasoning failures raise Workhorse reasoning to High; Astra still requires the complexity or evidence gate")
    if task.execution_failure:
        notes.append("recover execution conditions; this failure does not justify escalation")
        result["action"] = "recover execution conditions in the routed task"
    elif task.missing_context:
        notes.append("acquire the smallest missing context; this absence does not justify escalation")
        result["action"] = "acquire minimal missing context before spawning the execution subtask"
    model = select_model(capability, task)
    effort = select_reasoning(task, capability, escalating)
    result.update(recommended_capability=capability, recommended_model=model, recommended_reasoning=effort)
    if task.explicit_model or task.explicit_reasoning:
        notes.append("explicit user model or reasoning choice overrides automatic selection")
    elif model is not None and model != MODEL_PREFERENCES[capability][0]:
        notes.append("preferred model is unavailable; selected the first compatible fallback")
    if task.routing_capability == "unavailable":
        result.update(mode="unavailable", action="stop: automatic routing is unavailable")
    elif model is None:
        result.update(mode="blocked", action="stop: requested model or a compatible fallback is unavailable")
    elif task.supported_reasoning is not None:
        if model not in task.supported_reasoning:
            result.update(mode="blocked", action="stop: selected model's reasoning levels are omitted from the host map")
        else:
            result["host_reasoning_verified"] = True
            if effort not in task.supported_reasoning[model]:
                result.update(mode="blocked", action="stop: selected reasoning is unsupported on this host")
    else:
        notes.append("verify the selected model's reasoning levels on the host before spawning")
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for dimension in DIMENSIONS:
        parser.add_argument(f"--{dimension}", type=int, choices=range(5), default=0)
    parser.add_argument("--phase", choices=PHASES, default="analysis")
    for flag in ("large-mechanical", "small-difficult", "scoped-task", "settled-plan", "bounded-verification", "execution-failure", "missing-context", "frontier-justified"):
        parser.add_argument(f"--{flag}", action="store_true")
    parser.add_argument("--reasoning-failures", type=int, default=0)
    parser.add_argument("--routing-capability", choices=("subtask", "unavailable"), default="subtask")
    parser.add_argument("--informational", dest="technical_execution", action="store_false")
    parser.add_argument(
        "--available-models",
        default=",".join(DEFAULT_MODELS),
        help="comma-separated host model identifiers (default policy catalog: %(default)s)",
    )
    parser.add_argument("--frontier-evidence", default="", help="exceptional complexity or capability-gap rationale for --frontier-justified")
    parser.add_argument("--explicit-model", help="user-selected model; must be available on this host")
    parser.add_argument("--explicit-reasoning", choices=EFFORTS, help="user-selected effort; overrides automatic defaults")
    parser.add_argument("--supported-reasoning", type=json.loads, help='host reasoning map, e.g. {"gpt-6.3-astra":["High","XHigh"]}')
    parser.add_argument("--self-test", action="store_true")
    return parser.parse_args()


def run_self_test() -> None:
    ordinary = RouteInput(1, 2, 1, 1, 2, 1)
    workhorse_high_boundary = RouteInput(2, 2, 2, 2, 2, 2)  # 12
    boundary = RouteInput(2, 3, 2, 3, 2, 3)  # 15, reasoning and dependencies gate
    xhigh_boundary = replace(boundary, scope=3, context=4)  # 17
    max_boundary = RouteInput(3, 4, 3, 3, 3, 3)  # 19
    ultra_boundary = replace(max_boundary, scope=4, risk=4)  # 21
    exceptional = RouteInput(
        0, 4, 2, 2, 2, 2, frontier_justified=True,
        frontier_evidence="a novel lock-free algorithm requires proving two interacting invariants",
    )
    cases = (
        ("score 4", RouteInput(1, 1, 1, 1, 0, 0), "Mechanical", "gpt-6.1-terra", "Low"),
        ("score 5", RouteInput(1, 1, 1, 1, 1, 0), "Workhorse", "gpt-6.2-sol", "Medium"),
        ("ordinary", ordinary, "Workhorse", "gpt-6.2-sol", "Medium"),
        ("score 11", replace(workhorse_high_boundary, scope=1), "Workhorse", "gpt-6.2-sol", "Medium"),
        ("score 12", workhorse_high_boundary, "Workhorse", "gpt-6.2-sol", "High"),
        ("score 14", replace(boundary, scope=1), "Workhorse", "gpt-6.2-sol", "High"),
        ("score 15 direct", boundary, "Frontier", "gpt-6.3-astra", "High"),
        ("ambiguity gate", replace(boundary, ambiguity=3, dependencies=2), "Frontier", "gpt-6.3-astra", "High"),
        ("score 15 without Frontier reasoning", replace(boundary, scope=3, reasoning=2), "Workhorse", "gpt-6.2-sol", "High"),
        ("score 15 without Frontier ambiguity or dependencies", replace(boundary, scope=3, dependencies=2), "Workhorse", "gpt-6.2-sol", "High"),
        ("high score low reasoning", RouteInput(4, 2, 4, 4, 4, 4), "Workhorse", "gpt-6.2-sol", "High"),
        ("high score bounded contracts", RouteInput(4, 4, 2, 2, 4, 4), "Workhorse", "gpt-6.2-sol", "High"),
        ("score 16", replace(xhigh_boundary, scope=2), "Frontier", "gpt-6.3-astra", "High"),
        ("score 16 with reasoning 4", replace(boundary, reasoning=4), "Frontier", "gpt-6.3-astra", "High"),
        ("score 17", xhigh_boundary, "Frontier", "gpt-6.3-astra", "XHigh"),
        ("score 18", replace(max_boundary, risk=2), "Frontier", "gpt-6.3-astra", "XHigh"),
        ("score 19", max_boundary, "Frontier", "gpt-6.3-astra", "Max"),
        ("score 20", replace(ultra_boundary, scope=3), "Frontier", "gpt-6.3-astra", "Max"),
        ("score 21", ultra_boundary, "Frontier", "gpt-6.3-astra", "Ultra"),
        ("score 23 with reasoning 3", RouteInput(4, 3, 4, 4, 4, 4), "Frontier", "gpt-6.3-astra", "XHigh"),
        ("max score", RouteInput(4, 4, 4, 4, 4, 4), "Frontier", "gpt-6.3-astra", "Ultra"),
        ("Ultra needs ambiguity", replace(ultra_boundary, ambiguity=2, dependencies=4), "Frontier", "gpt-6.3-astra", "Max"),
        ("Ultra needs dependencies", replace(ultra_boundary, ambiguity=4, dependencies=2), "Frontier", "gpt-6.3-astra", "Max"),
        ("Max needs ambiguity or dependencies", replace(exceptional, scope=4, risk=4, context=4), "Frontier", "gpt-6.3-astra", "XHigh"),
        ("small exceptional", exceptional, "Frontier", "gpt-6.3-astra", "XHigh"),
        ("small exceptional with reasoning 3", replace(exceptional, reasoning=3), "Frontier", "gpt-6.3-astra", "High"),
        ("small difficult needs Frontier evidence", replace(exceptional, frontier_justified=False, small_difficult=True), "Workhorse", "gpt-6.2-sol", "High"),
        ("small difficult preserves Astra", replace(boundary, small_difficult=True), "Frontier", "gpt-6.3-astra", "High"),
        ("ordinary difficult", replace(ordinary, small_difficult=True), "Workhorse", "gpt-6.2-sol", "High"),
        ("mechanical override", replace(ultra_boundary, large_mechanical=True), "Mechanical", "gpt-6.1-terra", "Low"),
        ("settled plan", replace(ultra_boundary, phase="implementation", settled_plan=True), "Workhorse", "gpt-6.2-sol", "Medium"),
        ("hard implementation", replace(ultra_boundary, phase="implementation"), "Frontier", "gpt-6.3-astra", "Ultra"),
        ("bounded verification", replace(ordinary, phase="verification", bounded_verification=True), "Mechanical", "gpt-6.1-terra", "Medium"),
        ("bounded verification after hard analysis", replace(ultra_boundary, phase="verification", bounded_verification=True), "Mechanical", "gpt-6.1-terra", "Medium"),
        ("workhorse failures", replace(ordinary, reasoning_failures=2), "Workhorse", "gpt-6.2-sol", "High"),
        ("mechanical failures", RouteInput(0, 0, 0, 0, 0, 0, reasoning_failures=2), "Workhorse", "gpt-6.2-sol", "High"),
        ("environment failure", replace(ordinary, reasoning_failures=2, execution_failure=True), "Workhorse", "gpt-6.2-sol", "Medium"),
        ("missing context", replace(ordinary, reasoning_failures=2, missing_context=True), "Workhorse", "gpt-6.2-sol", "Medium"),
        ("explicit Astra", replace(ordinary, explicit_model="gpt-6.3-astra"), "Workhorse", "gpt-6.3-astra", "High"),
        ("explicit Astra on mechanical", RouteInput(0, 0, 0, 0, 0, 0, explicit_model="gpt-6.3-astra"), "Mechanical", "gpt-6.3-astra", "High"),
        ("small high reasoning", RouteInput(0, 4, 0, 0, 0, 0), "Workhorse", "gpt-6.2-sol", "High"),
        ("mechanical settled plan", replace(boundary, large_mechanical=True, phase="implementation", settled_plan=True), "Mechanical", "gpt-6.1-terra", "Low"),
        ("evidence without hard reasoning", replace(ordinary, frontier_justified=True, frontier_evidence="multiple services but a known contract"), "Workhorse", "gpt-6.2-sol", "Medium"),
        ("explicit effort", replace(boundary, explicit_reasoning="XHigh"), "Frontier", "gpt-6.3-astra", "XHigh"),
        ("explicit lower effort", replace(ultra_boundary, explicit_reasoning="Low", supported_reasoning={"gpt-6.3-astra": ("Low",)}), "Frontier", "gpt-6.3-astra", "Low"),
        ("explicit higher effort", replace(ordinary, explicit_reasoning="Ultra", supported_reasoning={"gpt-6.2-sol": ("Ultra",)}), "Workhorse", "gpt-6.2-sol", "Ultra"),
        ("explicit model and effort at Frontier cutoff", replace(boundary, explicit_model="gpt-6.1-terra", explicit_reasoning="Medium"), "Frontier", "gpt-6.1-terra", "Medium"),
        ("Astra fallback", replace(boundary, available_models=("gpt-6.2-sol",)), "Frontier", "gpt-6.2-sol", "High"),
        ("scoped Terra", replace(ordinary, scoped_task=True), "Scoped", "gpt-6.1-terra", "Medium"),
        ("scoped score 11", replace(workhorse_high_boundary, scope=1, scoped_task=True), "Scoped", "gpt-6.1-terra", "Medium"),
        ("scoped score 12", replace(workhorse_high_boundary, scoped_task=True), "Workhorse", "gpt-6.2-sol", "High"),
        ("scoped fallback", replace(ordinary, scoped_task=True, available_models=("gpt-6.2-sol",)), "Scoped", "gpt-6.2-sol", "Medium"),
        ("scoped high risk", replace(ordinary, scoped_task=True, risk=3), "Workhorse", "gpt-6.2-sol", "Medium"),
        ("scoped escalation", replace(ordinary, scoped_task=True, reasoning_failures=2), "Workhorse", "gpt-6.2-sol", "High"),
        ("mechanical fallback", RouteInput(0, 0, 0, 0, 0, 0, available_models=("gpt-6.2-sol",)), "Mechanical", "gpt-6.2-sol", "Low"),
    )
    count = 0
    for label, task, capability, model, effort in cases:
        result = route_task(task)
        assert (result["recommended_capability"], result["recommended_model"], result["recommended_reasoning"]) == (capability, model, effort), (label, result)
        assert result["mode"] == "subtask", (label, result)
        count += 1
    retired_models = (
        "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6-astra", "gpt-6-sol", "gpt-6-luna",
        "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5",
    )
    for task in (RouteInput(0, 0, 0, 0, 0, 0), replace(ordinary, scoped_task=True), ordinary, boundary):
        result = route_task(replace(task, available_models=retired_models))
        assert result["mode"] == "blocked" and result["recommended_model"] is None, result
        result = route_task(replace(task, available_models=retired_models + DEFAULT_MODELS))
        assert result == route_task(task), result
        count += 2
    for model in retired_models:
        override = replace(ordinary, explicit_model=model)
        result = route_task(override)
        assert result["mode"] == "blocked" and result["recommended_model"] is None, result
        effort = "High" if model.endswith("-astra") else "Medium"
        result = route_task(replace(
            override, available_models=retired_models, supported_reasoning={model: (effort,)},
        ))
        assert result["mode"] == "subtask" and result["host_reasoning_verified"], result
        assert (result["recommended_model"], result["recommended_reasoning"]) == (model, effort), result
        count += 2
    retired_override = route_task(replace(
        ordinary, available_models=retired_models, explicit_model="gpt-6-luna",
        explicit_reasoning="Low", supported_reasoning={"gpt-6-luna": ("Low",)},
    ))
    assert retired_override["mode"] == "subtask" and retired_override["recommended_reasoning"] == "Low", retired_override
    count += 1
    for task in (replace(ordinary, routing_capability="unavailable"), replace(ordinary, routing_capability="unavailable", execution_failure=True), replace(ordinary, routing_capability="unavailable", missing_context=True)):
        result = route_task(task)
        assert result["mode"] == "unavailable" and result["action"] == "stop: automatic routing is unavailable", result
        count += 1
    for task in (replace(ordinary, available_models=()), replace(ordinary, explicit_model="absent"), replace(boundary, supported_reasoning={"gpt-6.3-astra": ("Low",)}), replace(boundary, supported_reasoning={}), replace(boundary, explicit_reasoning="Ultra", supported_reasoning={"gpt-6.3-astra": ("High",)})):
        result = route_task(task)
        assert result["mode"] == "blocked" and result["action"].startswith("stop:"), result
        count += 1
    for task in (replace(boundary, technical_execution=False), replace(ordinary, technical_execution=False, explicit_model="gpt-6.3-astra")):
        result = route_task(task)
        assert result["mode"] == "skipped" and result["recommended_model"] is None, result
        count += 1
    verified = route_task(replace(boundary, supported_reasoning={"gpt-6.3-astra": ("High", "XHigh")}))
    assert verified["mode"] == "subtask" and verified["host_reasoning_verified"] is True, verified
    count += 1
    for task, effort in ((xhigh_boundary, "XHigh"), (max_boundary, "Max"), (ultra_boundary, "Ultra")):
        for model, models in (("gpt-6.3-astra", DEFAULT_MODELS), ("gpt-6.2-sol", ("gpt-6.2-sol",))):
            host_cases = (
                (None, "subtask", False, "spawn"),
                ({model: ("High", effort)}, "subtask", True, "spawn"),
                ({model: ("High",)}, "blocked", True, "unsupported"),
                ({}, "blocked", False, "omitted"),
            )
            for support, mode, verified, action in host_cases:
                result = route_task(replace(task, available_models=models, supported_reasoning=support))
                assert (result["recommended_model"], result["recommended_reasoning"]) == (model, effort), result
                assert (result["mode"], result["host_reasoning_verified"]) == (mode, verified), result
                assert action in result["action"], result
                count += 1
    blocked = route_task(replace(ultra_boundary, supported_reasoning={
        "gpt-6.3-astra": ("High",), "gpt-6.2-sol": ("Ultra",),
    }))
    assert (blocked["mode"], blocked["recommended_model"], blocked["recommended_reasoning"]) == ("blocked", "gpt-6.3-astra", "Ultra"), blocked
    count += 1
    for task in (replace(ordinary, scope=5), replace(ordinary, reasoning_failures=-1), replace(ordinary, frontier_justified=True), replace(ordinary, large_mechanical=True, small_difficult=True), replace(ordinary, settled_plan=True), replace(ordinary, bounded_verification=True), replace(ordinary, supported_reasoning={"gpt-6.2-sol": ("invalid",)})):
        try:
            route_task(task)
        except ValueError:
            count += 1
        else:
            raise AssertionError(f"invalid input was accepted: {task}")
    print(f"self-test passed: {count} routing, availability, scope, and input cases")


def main() -> None:
    args = parse_args()
    if args.self_test:
        run_self_test()
        return
    route_input = RouteInput(
        **{field: getattr(args, field) for field in RouteInput.__dataclass_fields__ if field != "available_models"},
        available_models=tuple(model.strip() for model in args.available_models.split(",") if model.strip()),
    )
    try:
        result = route_task(route_input)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
