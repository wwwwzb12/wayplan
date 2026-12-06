"""Independent, finite constraint alternatives around the unchanged search engine.

Each search shares one eligible timetable snapshot. Pareto dominance preserves
minimum fare and minimum transfer count, so no price stepping or heuristic
shortlists are needed to determine the least relaxation within the snapshot.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import timedelta
from decimal import Decimal

from .models import ExtendedSearchRequest, SearchRequest
from .optimization import recommend
from .repository import DataProvider, InMemoryRepository
from .search import RouteSearchEngine, SearchResult, SearchStatus


@dataclass(frozen=True, slots=True)
class AlternativeLimits:
    budget_ceiling: Decimal = Decimal("2000.00")
    max_transfers: int = 4

    def __post_init__(self) -> None:
        exponent = self.budget_ceiling.as_tuple().exponent if isinstance(self.budget_ceiling, Decimal) else None
        if (not isinstance(self.budget_ceiling, Decimal) or not self.budget_ceiling.is_finite()
                or self.budget_ceiling < 0 or not isinstance(exponent, int) or exponent < -2):
            raise ValueError("替代预算搜索上限必须是非负、有限且最多两位小数的 Decimal")
        if type(self.max_transfers) is not int or not 0 <= self.max_transfers <= 6:
            raise ValueError("替代中转搜索上限必须是 0～6 的整数")


@dataclass(frozen=True, slots=True)
class Alternative:
    direction: str
    status: str
    message: str
    original_limit: Decimal | int | None
    search_limit: Decimal | int
    required_limit: Decimal | int | None = None
    increase: Decimal | int | None = None
    request: SearchRequest | None = None
    result: SearchResult | None = None


@dataclass(frozen=True, slots=True)
class PlanningResult:
    original: SearchResult
    request: SearchRequest
    limits: AlternativeLimits
    alternatives: tuple[Alternative, ...] = ()


def extended_request(request: SearchRequest, **changes: object) -> ExtendedSearchRequest:
    values = {field.name: getattr(request, field.name) for field in fields(request)}
    return ExtendedSearchRequest(**(values | changes))


class RoutePlanner:
    def __init__(self, provider: DataProvider, limits: AlternativeLimits | None = None) -> None:
        self.provider = provider
        self.limits = limits or AlternativeLimits()

    def plan(self, request: SearchRequest) -> PlanningResult:
        start, end = request.departure_window
        snapshot = self.provider.get_timetable(start, end + timedelta(minutes=request.max_journey_minutes))
        engine = RouteSearchEngine(InMemoryRepository(snapshot))
        original = engine.search(request)
        if original.status is not SearchStatus.NO_ROUTE:
            return PlanningResult(original, request, self.limits)
        alternatives = tuple(self._search(engine, request, direction) for direction in ("budget", "transfers"))
        return PlanningResult(original, request, self.limits, alternatives)

    def _search(self, engine: RouteSearchEngine, request: SearchRequest, direction: str) -> Alternative:
        budget = direction == "budget"
        initial = request.budget if budget else request.max_transfers
        ceiling = self.limits.budget_ceiling if budget else self.limits.max_transfers
        if initial is None:
            return Alternative(direction, "not_applicable", "原请求未设预算上限，无可提高的预算约束",
                               initial, ceiling)
        if ceiling <= initial:
            return Alternative(direction, "limit_reached", "配置搜索上限未超过原约束，此方向未搜索更大范围",
                               initial, ceiling)
        query = (replace(request, budget=self.limits.budget_ceiling) if budget else
                 extended_request(request, max_transfers=self.limits.max_transfers))
        found = engine.search(query)
        if not found.pareto:
            return Alternative(direction, "no_route", "此独立放宽方向在当前数据和配置范围内未找到可行路线；不证明现实无票",
                               initial, ceiling, result=found)
        required = min(route.total_fare if budget else route.transfer_count for route in found.pareto)
        # Equality to the minimum is deliberate: fastest/balanced are chosen
        # among minimum-relaxation routes, not arbitrarily across the ceiling.
        frontier = tuple(route for route in found.pareto
                         if (route.total_fare if budget else route.transfer_count) == required)
        if budget:
            assert isinstance(required, Decimal)
            effective = replace(query, budget=required)
        else:
            assert isinstance(required, int)
            effective = extended_request(query, max_transfers=required)
        result = replace(found, pareto=frontier, recommendations=recommend(frontier, request.preference))
        assert required > initial  # Otherwise the original search should have succeeded.
        return Alternative(direction, "found", "不满足原始约束的替代建议；仅在当前有效数据、时间范围和配置上限内最小",
                           initial, ceiling, required, required - initial, effective, result)
