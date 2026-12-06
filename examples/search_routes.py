"""Run after `python -m pip install -e .`. This example uses MOCK data only."""

from datetime import date, time
from decimal import Decimal
import sys

from routepilot.cli import format_result
from routepilot.mock_data import MockTimetableRepository
from routepilot.models import Preference, SearchRequest
from routepilot.search import RouteSearchEngine


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    engine = RouteSearchEngine(MockTimetableRepository())
    request = SearchRequest(
        origin_city="北京", destination_city="上海", departure_date=date(2026, 10, 18),
        preference=Preference.CHEAPEST, budget=Decimal("300.00"),
        earliest_departure=time(6), latest_departure=time(23, 30),
        max_transfers=2, min_transfer_minutes=20,
    )
    result = engine.search(request)
    print(format_result(result))


if __name__ == "__main__":
    main()
