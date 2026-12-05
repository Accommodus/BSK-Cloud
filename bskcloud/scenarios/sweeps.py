"""Parameter sweeps and Monte Carlo studies.

A sweep request is a base scenario plus either a grid of parameter values
(cartesian product) or a set of statistical dispersions. ``expand_sweep``
turns it into a list of fully validated, independent runs, each with its own
reproducible random seed.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Any, Literal, Optional, Union

import numpy as np
from pydantic import Field, ValidationError, model_validator

from .models import Scenario, StrictModel, parse_scenario

Scalar = Union[float, int, bool, str]


class GridParameter(StrictModel):
    """One axis of a grid sweep: explicit values or a linspace."""

    path: str = Field(..., description="Dotted path into the scenario, e.g. 'orbit.inc_deg' or 'spacecraft.inertia_kgm2.0'")
    values: Optional[list[Scalar]] = None
    start: Optional[float] = None
    stop: Optional[float] = None
    num: Optional[int] = Field(None, ge=1, le=10_000)

    @model_validator(mode="after")
    def _one_form(self) -> "GridParameter":
        has_values = self.values is not None
        has_range = self.start is not None and self.stop is not None and self.num is not None
        if has_values == has_range:
            raise ValueError("give either 'values' or all of 'start', 'stop', 'num'")
        if has_values and not self.values:
            raise ValueError("'values' must not be empty")
        return self

    def materialize(self) -> list[Scalar]:
        if self.values is not None:
            return list(self.values)
        return [float(x) for x in np.linspace(self.start, self.stop, self.num)]  # type: ignore[arg-type]

    @property
    def size(self) -> int:
        return len(self.values) if self.values is not None else int(self.num)  # type: ignore[arg-type]


class Dispersion(StrictModel):
    """A random dispersion applied to one scalar scenario parameter."""

    path: str
    distribution: Literal["normal", "uniform"] = "normal"
    mean: Optional[float] = Field(None, description="Normal mean; defaults to the base scenario value")
    std: Optional[float] = Field(None, ge=0)
    low: Optional[float] = None
    high: Optional[float] = None
    relative: bool = Field(
        False, description="Interpret std/low/high as fractions of the base value (e.g. std=0.05 for 5%)"
    )

    @model_validator(mode="after")
    def _params(self) -> "Dispersion":
        if self.distribution == "normal" and self.std is None:
            raise ValueError("normal dispersion requires 'std'")
        if self.distribution == "uniform":
            if self.low is None or self.high is None:
                raise ValueError("uniform dispersion requires 'low' and 'high'")
            if self.high < self.low:
                raise ValueError("'high' must be >= 'low'")
        return self


class SweepRequest(StrictModel):
    name: str = Field("sweep", max_length=200)
    base: Scenario
    kind: Literal["grid", "monte_carlo"]
    parameters: list[GridParameter] = Field(default_factory=list, max_length=8)
    dispersions: list[Dispersion] = Field(default_factory=list, max_length=64)
    num_runs: Optional[int] = Field(None, ge=1, description="Number of Monte Carlo samples")
    seed: int = Field(0, ge=0, le=2**63 - 1, description="Master seed; every run seed derives from it")

    @model_validator(mode="after")
    def _kind_fields(self) -> "SweepRequest":
        if self.kind == "grid":
            if not self.parameters:
                raise ValueError("a grid sweep needs at least one entry in 'parameters'")
            if self.dispersions:
                raise ValueError("'dispersions' are only valid for monte_carlo sweeps")
        else:
            if self.num_runs is None:
                raise ValueError("a monte_carlo sweep needs 'num_runs'")
            if self.parameters:
                raise ValueError("'parameters' are only valid for grid sweeps")
        paths = [p.path for p in self.parameters] + [d.path for d in self.dispersions]
        if len(paths) != len(set(paths)):
            raise ValueError("each parameter path may appear only once")
        if any(p == "template" or p.startswith("template.") for p in paths):
            raise ValueError("the template cannot be swept")
        return self

    @property
    def total_runs(self) -> int:
        if self.kind == "grid":
            return math.prod(p.size for p in self.parameters)
        return int(self.num_runs or 0)


@dataclass
class RunSpec:
    index: int
    scenario: StrictModel
    seed: int
    overrides: dict[str, Any] = field(default_factory=dict)


class SweepExpansionError(ValueError):
    def __init__(self, message: str, errors: Optional[list[dict]] = None):
        super().__init__(message)
        self.errors = errors or []


# --------------------------------------------------------------------------
# Path helpers
# --------------------------------------------------------------------------


def _split(path: str) -> list[Union[str, int]]:
    parts: list[Union[str, int]] = []
    for token in path.split("."):
        if token == "":
            raise SweepExpansionError(f"invalid parameter path {path!r}")
        parts.append(int(token) if token.isdigit() else token)
    return parts


def get_path(data: Any, path: str) -> Any:
    cur = data
    for part in _split(path):
        try:
            cur = cur[part]
        except (KeyError, IndexError, TypeError):
            raise SweepExpansionError(f"parameter path {path!r} does not exist in the base scenario") from None
    return cur


def set_path(data: Any, path: str, value: Any) -> None:
    parts = _split(path)
    cur = data
    for part in parts[:-1]:
        try:
            cur = cur[part]
        except (KeyError, IndexError, TypeError):
            raise SweepExpansionError(f"parameter path {path!r} does not exist in the base scenario") from None
    last = parts[-1]
    try:
        if isinstance(cur, list):
            cur[last]  # bounds check
        elif not isinstance(cur, dict) or last not in cur:
            raise KeyError(last)
        cur[last] = value
    except (KeyError, IndexError, TypeError):
        raise SweepExpansionError(f"parameter path {path!r} does not exist in the base scenario") from None


def run_seed(master_seed: int, index: int) -> int:
    """Independent, reproducible 31-bit seed for run ``index`` of a sweep."""
    ss = np.random.SeedSequence([int(master_seed) & 0xFFFFFFFFFFFFFFFF, int(index)])
    return int(ss.generate_state(1, dtype=np.uint32)[0] & 0x7FFFFFFF)


def _round(x: float) -> float:
    return float(f"{x:.12g}")


# --------------------------------------------------------------------------
# Expansion
# --------------------------------------------------------------------------


def expand_sweep(req: SweepRequest, max_runs: int) -> list[RunSpec]:
    """Expand a sweep into validated runs.

    The run count is checked *before* any scenario is materialized, so a huge
    grid is rejected cheaply. Every generated scenario is validated; if any is
    invalid the whole sweep is rejected with the offending run indices.
    """
    total = req.total_runs
    if total > max_runs:
        raise SweepExpansionError(f"sweep would create {total} runs; the limit is {max_runs}")
    if total < 1:
        raise SweepExpansionError("sweep would create no runs")

    base = req.base.model_dump(mode="json")

    # Check paths up front so errors are about the request, not run #17.
    for p in req.parameters:
        get_path(base, p.path)
    for d in req.dispersions:
        v = get_path(base, d.path)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise SweepExpansionError(f"dispersion path {d.path!r} must point at a number, found {v!r}")

    override_sets: list[dict[str, Any]] = []
    if req.kind == "grid":
        axes = [(p.path, p.materialize()) for p in req.parameters]
        for idx in np.ndindex(*[len(vals) for _, vals in axes]):
            override_sets.append({path: vals[i] for (path, vals), i in zip(axes, idx)})
    else:
        rng = np.random.default_rng(np.random.SeedSequence([int(req.seed), 0xB5C]))
        draws: dict[str, np.ndarray] = {}
        for d in req.dispersions:
            nominal = float(get_path(base, d.path))
            scale = abs(nominal) if d.relative else 1.0
            if d.distribution == "normal":
                mean = nominal if d.mean is None else d.mean
                draws[d.path] = rng.normal(mean, float(d.std) * scale, size=total)
            else:
                if d.relative:
                    lo, hi = nominal + float(d.low) * scale, nominal + float(d.high) * scale
                else:
                    lo, hi = float(d.low), float(d.high)
                draws[d.path] = rng.uniform(lo, hi, size=total)
        for i in range(total):
            override_sets.append({path: _round(float(arr[i])) for path, arr in draws.items()})

    runs: list[RunSpec] = []
    errors: list[dict] = []
    for i, overrides in enumerate(override_sets):
        data = copy.deepcopy(base)
        for path, value in overrides.items():
            if isinstance(get_path(base, path), int) and not isinstance(get_path(base, path), bool):
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
            set_path(data, path, value)
        try:
            scenario = parse_scenario(data)
        except ValidationError as exc:
            errors.append(
                {
                    "run_index": i,
                    "overrides": overrides,
                    "errors": [
                        {"loc": ".".join(str(x) for x in e["loc"]), "msg": e["msg"]} for e in exc.errors()
                    ],
                }
            )
            if len(errors) >= 20:
                break
            continue
        runs.append(RunSpec(index=i, scenario=scenario, seed=run_seed(req.seed, i), overrides=overrides))

    if errors:
        raise SweepExpansionError(
            f"{len(errors)}{'+' if len(errors) >= 20 else ''} generated runs are invalid "
            "(narrow the parameter ranges or dispersions)",
            errors,
        )
    return runs
