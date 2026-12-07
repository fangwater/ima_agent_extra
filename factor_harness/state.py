"""Causal Factor State / Block / Observation interface modeled on cross_factor_state.

Strict invariants:
1. Every factor has an immutable Definition (key, version, family, category, scope, unit).
2. Every Observation carries either a finite float + strict causal `available_at < cutoff_ts`,
   or `value=None` with an explicit `missing_reason` (zero-fill is strictly forbidden).
3. FactorState.append() rejects duplicate keys, NaN/Inf, or causal violations, and maintains
   a deterministic schema SHA-256 over the ordered definitions.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import hashlib
import json
import math
from typing import Any


class CausalityViolationError(ValueError):
    """Raised when an observation's available_at is not strictly prior to decision cutoff."""


class SchemaViolationError(ValueError):
    """Raised on duplicate keys, length mismatch, or invalid numeric values."""


@dataclass(frozen=True)
class Definition:
    key: str
    title: str
    version: str
    family: str
    category: str  # supply_demand_inventory | cost_valuation_basis | expectation_structure | policy_risk_behavior | baseline
    scope: str     # single_product | cross_and_coupled | baseline
    unit: str
    source_types: tuple[str, ...]
    direction_hypothesis: int  # +1 higher=bullish, -1 higher=bearish, 0 unsigned/regime
    is_baseline: bool = False
    parameters: str = ""
    formula: str = ""
    missing_policy: str = "Explicit None with missing_reason; never zero-filled."
    status: str = "implemented"  # history | implemented | design | retired
    notes: str = ""

    def schema_tuple(self) -> tuple[str, str, str]:
        return (self.key, self.version, self.unit)


@dataclass(frozen=True)
class Observation:
    value: float | None
    available_at: datetime | None = None
    missing_reason: str | None = None
    n_sources: int = 0
    provenance: str | None = None

    @classmethod
    def known(
        cls,
        value: float,
        available_at: datetime,
        *,
        n_sources: int = 1,
        provenance: str | None = None,
    ) -> Observation:
        if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise SchemaViolationError(f"Non-finite observation value: {value!r}")
        if available_at is None or available_at.tzinfo is None:
            raise CausalityViolationError("Known observation must carry timezone-aware available_at")
        return cls(
            value=float(value),
            available_at=available_at,
            missing_reason=None,
            n_sources=int(n_sources),
            provenance=provenance,
        )

    @classmethod
    def missing(cls, reason: str) -> Observation:
        if not reason or not reason.strip():
            raise SchemaViolationError("Missing observation requires a non-empty missing_reason")
        return cls(value=None, available_at=None, missing_reason=reason.strip(), n_sources=0)


@dataclass(frozen=True)
class Block:
    definitions: tuple[Definition, ...]
    observations: tuple[Observation, ...]

    def __post_init__(self) -> None:
        if len(self.definitions) != len(self.observations):
            raise SchemaViolationError(
                f"Block definitions ({len(self.definitions)}) != observations ({len(self.observations)})"
            )


@dataclass
class FactorState:
    trading_day: str
    product: str
    symbol: str
    sector: str
    cutoff_ts: datetime
    definitions: list[Definition] = field(default_factory=list)
    observations: dict[str, Observation] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.cutoff_ts.tzinfo is None:
            raise CausalityViolationError("FactorState.cutoff_ts must be timezone-aware")

    def append(self, block: Block) -> FactorState:
        for defn, obs in zip(block.definitions, block.observations):
            if defn.key in self.observations:
                raise SchemaViolationError(f"Duplicate factor key in state: {defn.key}")
            if obs.value is not None:
                if not math.isfinite(obs.value):
                    raise SchemaViolationError(f"Non-finite value for {defn.key}: {obs.value}")
                if obs.available_at is None or obs.available_at.tzinfo is None:
                    raise CausalityViolationError(f"Missing tz-aware available_at for {defn.key}")
                if obs.available_at >= self.cutoff_ts:
                    raise CausalityViolationError(
                        f"Causal violation on {defn.key} ({self.symbol} {self.trading_day}): "
                        f"available_at={obs.available_at.isoformat()} >= cutoff={self.cutoff_ts.isoformat()}"
                    )
            else:
                if not obs.missing_reason:
                    raise SchemaViolationError(f"Missing value without reason on {defn.key}")
            self.definitions.append(defn)
            self.observations[defn.key] = obs
        return self

    def schema_sha256(self) -> str:
        payload = [d.schema_tuple() for d in self.definitions]
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def values_dict(self) -> dict[str, float | None]:
        return {k: obs.value for k, obs in self.observations.items()}

    def missing_reasons_dict(self) -> dict[str, str | None]:
        return {k: obs.missing_reason for k, obs in self.observations.items()}


def export_factor_atlas_dict(definitions: list[Definition], *, as_of: str = "2026-12-01") -> dict[str, Any]:
    """Build machine-readable factor-atlas.json matching cross_arb_symbol_select_research conventions."""
    categories = [
        {
            "id": "supply_demand_inventory",
            "number": "01",
            "name": "供需与库存平衡",
            "question": "当前品种的供给松紧、需求强弱、去库/累库与产业链传导处于什么状态？",
            "in_matrix": True,
        },
        {
            "id": "cost_valuation_basis",
            "number": "02",
            "name": "成本、利润与基差估值",
            "question": "成本支撑、产业利润、现货基差与当前价格之间是否存在估值错配？",
            "in_matrix": True,
        },
        {
            "id": "expectation_structure",
            "number": "03",
            "name": "预期结构、分歧与拐点",
            "question": "分析师逻辑与结论、短中长期预期、确信度、机构分歧和边际修正指向哪里？",
            "in_matrix": True,
        },
        {
            "id": "policy_risk_behavior",
            "number": "04",
            "name": "政策、风险与交易行为",
            "question": "政策驱动、风险警戒、可执行策略倾向与资金增仓是否在确认或证伪主线？",
            "in_matrix": True,
        },
        {
            "id": "baseline",
            "number": "00",
            "name": "独立基线对照区",
            "question": "现有主观主分、动量与客观期限结构的参照基准表现如何？",
            "in_matrix": False,
        },
    ]
    factors_json = []
    for d in definitions:
        factors_json.append({
            "id": d.key,
            "title": d.title,
            "version": d.version,
            "family": d.family,
            "category": d.category,
            "scope": d.scope,
            "is_baseline": d.is_baseline,
            "unit": d.unit,
            "source_types": list(d.source_types),
            "direction_hypothesis": d.direction_hypothesis,
            "formula": d.formula,
            "parameters": d.parameters,
            "missing_policy": d.missing_policy,
            "status": d.status,
            "notes": d.notes,
        })
    return {
        "schema_version": 1,
        "harness_version": "fundamental-factor-harness-v1",
        "as_of": as_of,
        "title": "商品期货基本面因子总纲",
        "categories": categories,
        "scopes": [
            {"id": "single_product", "name": "单品种内生框架"},
            {"id": "cross_and_coupled", "name": "跨品种产业链 / 主客观耦合"},
            {"id": "baseline", "name": "基线对照"},
        ],
        "counts": {
            "total": len(definitions),
            "baselines": sum(1 for d in definitions if d.is_baseline),
            "new_candidates": sum(1 for d in definitions if not d.is_baseline),
        },
        "schema_sha256": hashlib.sha256(
            json.dumps([d.schema_tuple() for d in definitions], separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "factors": factors_json,
    }
