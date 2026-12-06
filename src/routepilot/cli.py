"""Local mock / SQLite queries, validated file imports and data inspection."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Callable
import sqlite3

from .importing import DataImportError, load_bundle
from .coverage import apply_imported_coverage
from .mock_data import MockTimetableRepository
from .models import ExtendedSearchRequest, Preference, Route, SearchRequest, Station
from .planning import AlternativeLimits, PlanningResult, RoutePlanner
from .provenance import TicketInfo, aware_instant
from .presentation import render_text
from .repository import DataProvider
from .search import SearchResult, SearchStatus
from .sqlite_data import SnapshotSQLiteDataProvider, SQLiteDataProvider, SQLiteStore


def clock_at(value: datetime | None) -> Callable[[], datetime] | None:
    if value is None:
        return None
    checked = aware_instant(value)
    return lambda: checked


def ticket_to_dict(info: TicketInfo | None) -> dict[str, Any] | None:
    if info is None:
        return None
    return {"offer_id": info.offer_id, "seat_class": info.seat_class,
            "availability": info.availability.value, "source_id": info.metadata.source_id,
            "fetched_at": info.metadata.fetched_at.isoformat(),
            "valid_until": info.metadata.valid_until.isoformat(),
            "effective_valid_until": info.effective_valid_until.isoformat() if info.effective_valid_until else None,
            "checked_at": info.checked_at.isoformat() if info.checked_at else None}


def route_to_dict(route: Route, stations: dict[str, Station]) -> dict[str, Any]:
    def station(sid: str) -> dict[str, str]:
        value = stations[sid]
        return {"id": value.id, "name": value.name, "city": value.city}

    return {
        "departure": route.departure.isoformat(), "arrival": route.arrival.isoformat(),
        "duration_minutes": route.duration.total_seconds() / 60,
        "total_fare_cny": str(route.total_fare), "transfer_count": route.transfer_count,
        "legs": [{
            "train_code": leg.services[0].train_code, "run_id": leg.services[0].run_id,
            "origin": station(leg.services[0].origin_station_id),
            "destination": station(leg.services[-1].destination_station_id),
            "departure": leg.services[0].departure.isoformat(),
            "arrival": leg.services[-1].arrival.isoformat(), "fare_cny": str(leg.fare),
            "ticket": ticket_to_dict(leg.services[0].ticket_info),
            "segments": [{
                "id": s.id, "sequence": s.sequence,
                "origin": station(s.origin_station_id),
                "destination": station(s.destination_station_id),
                "departure": s.departure.isoformat(), "arrival": s.arrival.isoformat(),
                "fare_cny": str(s.fare),
                "ticket": ticket_to_dict(s.ticket_info),
            } for s in leg.services],
        } for leg in route.legs],
        "transfers": [{
            "from_station": station(t.from_station_id), "to_station": station(t.to_station_id),
            "arrival": t.arrival.isoformat(), "departure": t.departure.isoformat(),
            "cross_station": t.cross_station, "minimum_minutes": t.minimum_minutes,
            "available_minutes": t.available_minutes,
            "slack_minutes": t.available_minutes - t.minimum_minutes,
        } for t in route.transfers],
    }


def result_to_dict(result: SearchResult) -> dict[str, Any]:
    stations = {s.id: s for s in result.stations}
    rec = result.recommendations
    return {
        "status": result.status.value, "message": result.message,
        "data_source": {"name": result.source.name, "is_simulated": result.source.is_simulated,
                        "description": result.source.description, "id": result.source.id,
                        "reference": result.source.reference},
        "notices": list(result.notices),
        "recommendations": ({key: route_to_dict(getattr(rec, key), stations)
                             for key in ("fastest", "cheapest", "balanced", "preferred")}
                            if rec else None),
        "pareto": [route_to_dict(r, stations) for r in result.pareto],
        "stats": {"labels_created": result.stats.labels_created,
                  "labels_expanded": result.stats.labels_expanded,
                  "labels_pruned": result.stats.labels_pruned,
                  "destination_labels": result.stats.destination_labels},
    }


def request_to_dict(request: SearchRequest) -> dict[str, Any]:
    return {"origin_city": request.origin_city, "destination_city": request.destination_city,
            "departure_date": request.departure_date.isoformat(), "preference": request.preference.value,
            "budget": str(request.budget) if request.budget is not None else None,
            "max_transfers": request.max_transfers,
            "earliest_departure": request.earliest_departure.isoformat(),
            "latest_departure": request.latest_departure.isoformat(),
            "min_transfer_minutes": request.min_transfer_minutes,
            "max_journey_minutes": request.max_journey_minutes}


def plan_to_dict(plan: PlanningResult) -> dict[str, Any]:
    output = result_to_dict(plan.original)
    output["request"] = request_to_dict(plan.request)
    limits = {"alternative_budget_ceiling": str(plan.limits.budget_ceiling),
              "alternative_max_transfers": plan.limits.max_transfers}
    alternatives: dict[str, Any] = {
        "triggered": bool(plan.alternatives), "limits": limits,
        "optimality_scope": "仅当前时刻表快照、原日期与其他硬约束、各独立搜索上限内；不保证真实全国或全球最优",
        "budget": None, "transfers": None,
    }
    for item in plan.alternatives:
        def scalar(value: Decimal | int | None) -> str | int | None:
            return str(value) if isinstance(value, Decimal) else value

        entry = {"status": item.status, "message": item.message,
                 "is_alternative": True, "satisfies_original_constraints": False if item.request else None,
                 "relaxed_constraint": "budget" if item.direction == "budget" else "max_transfers",
                 "original_limit": scalar(item.original_limit), "search_limit": scalar(item.search_limit),
                 "required_limit": scalar(item.required_limit), "increase": scalar(item.increase),
                 "query": (request_to_dict(item.request) | limits) if item.request else None,
                 "result": result_to_dict(item.result) if item.result else None}
        alternatives[item.direction] = entry
    output["alternatives"] = alternatives
    return output


def format_plan(plan: PlanningResult) -> str:
    """Compatibility wrapper; presentation lives outside planning/search."""
    return render_text(plan_to_dict(plan))


def format_result(result: SearchResult) -> str:
    return render_text(result_to_dict(result))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RoutePilot 本地铁路路线搜索（mock / SQLite 文件导入数据）",
                                     epilog="其他命令：import-data 文件或目录 --db 数据库；data-status --db 数据库；query 与直接查询等价")
    parser.add_argument("origin", help="出发城市，例如 北京")
    parser.add_argument("destination", help="到达城市，例如 上海")
    parser.add_argument("departure_date", type=date.fromisoformat, help="出发日期 YYYY-MM-DD")
    parser.add_argument("--preference", choices=[p.value for p in Preference], default="balanced")
    parser.add_argument("--budget", type=Decimal, help="预算上限，人民币")
    parser.add_argument("--earliest", type=time.fromisoformat, default=time(0), help="首次上车最早 HH:MM")
    parser.add_argument("--latest", type=time.fromisoformat, default=time(23, 59, 59, 999999),
                        help="首次上车最晚 HH:MM（当日）")
    parser.add_argument("--max-transfers", type=int, default=2)
    parser.add_argument("--alternative-budget-ceiling", type=Decimal, default=Decimal("2000.00"),
                        help="无解时独立预算搜索上限，默认2000元")
    parser.add_argument("--alternative-max-transfers", type=int, default=None,
                        help="无解时独立中转搜索上限，默认4、最高6；显式指定也允许新请求超过2次")
    parser.add_argument("--min-transfer", type=int, default=20, help="最短换乘分钟数")
    parser.add_argument("--max-journey-hours", type=int, default=72, help="最长行程小时数")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--format", choices=("text", "json"), dest="output_format",
                        help="查询输出格式：text为中文结果（默认），json为完整机器结果")
    output.add_argument("--json", action="store_const", const="json", dest="output_format",
                        help="兼容原参数，等价于 --format json")
    parser.set_defaults(output_format="text")
    parser.add_argument("--provider", choices=("mock", "sqlite", "ondemand", "real", "juhe", "juhe-auto", "transfer-demo"), default="mock")
    parser.add_argument("--allow-live-query", action="store_true",
                        help="明确确认本次真实查询；默认最多1次，juhe-auto按显式请求预算执行，可能消耗额度")
    parser.add_argument("--max-api-requests", type=int, choices=range(11), default=None, help="默认1；juhe只允许0/1，juhe-auto明确确认后最多10；demo永不联网")
    parser.add_argument("--max-candidates", type=int, default=None, help="自动中转候选城市数量上限，默认4，最高20")
    parser.add_argument("--topology-file", help="有来源声明的本地候选拓扑JSON；仅自动中转模式")
    parser.add_argument("--show-coverage", action="store_true", help="中文展开有限查询计划及覆盖缺口；JSON始终保留完整计划")
    parser.add_argument("--cache-db", help="ondemand/real 专用缓存；禁止与导入库混用")
    parser.add_argument("--db", help="SQLite 数据库路径；仅用于 sqlite provider")
    parser.add_argument("--source-id", help="明确选择一个导入来源；不与模拟网络混合")
    parser.add_argument("--as-of", type=datetime.fromisoformat, help="按指定带时区时间检查有效期（历史查询）")
    return parser


def manage_data(argv: list[str]) -> int:
    command, *remaining = argv
    parser = argparse.ArgumentParser(prog=f"routepilot {command}")
    parser.add_argument("--db", required=True)
    parser.add_argument("--json", action="store_true")
    if command == "import-data":
        parser.add_argument("path", help="JSON 文件或含 source.csv 等文件的 CSV 目录")
        parser.add_argument("--on-conflict", choices=("error", "update", "ignore"), default="error")
    else:
        parser.add_argument("--source-id", help="省略时列出全部来源")
        parser.add_argument("--as-of", type=datetime.fromisoformat)
    args = parser.parse_args(remaining)
    try:
        if command == "import-data":
            # Parse before opening/creating the target database.
            bundle = load_bundle(args.path)
            report = SQLiteStore(args.db).import_bundle(bundle, on_conflict=args.on_conflict)
            output = {"status": "imported", "source_id": bundle.source["id"],
                      "is_simulated": bundle.source["is_simulated"], **report.to_dict()}
        elif args.source_id:
            provider = SQLiteDataProvider(args.db, args.source_id, clock=clock_at(args.as_of))
            output = {"status": "ok", **provider.inspect()}
        else:
            at = aware_instant(args.as_of) if args.as_of else datetime.now().astimezone()
            sources = SQLiteStore(args.db, create=False).sources()
            for source in sources:
                source["expired"] = at >= datetime.fromisoformat(source["valid_until"])
                source["not_yet_valid"] = at < datetime.fromisoformat(source["fetched_at"])
            output = {"status": "ok", "as_of": at.isoformat(), "sources": sources}
    except (DataImportError, ValueError, OSError, sqlite3.Error) as error:
        output = {"status": "error", "issues": error.issues if isinstance(error, DataImportError)
                  else [{"table": "database", "row": 0, "message": str(error)}]}
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def validate_data_command(argv: list[str]) -> int:
    from .validation import validate_file

    parser = argparse.ArgumentParser(prog="routepilot validate-data", description="只读校验文件，不写用户数据库；不核验来源真实性")
    parser.add_argument("path", help="JSON文件或原有CSV目录")
    parser.add_argument("--as-of", type=datetime.fromisoformat, help="显式历史检查时刻；默认当前时间")
    parser.add_argument("--json", action="store_true", help="输出结构化报告（默认亦为JSON）")
    args = parser.parse_args(argv)
    try:
        output = validate_file(args.path, as_of=args.as_of)
    except (DataImportError, ValueError, OSError, sqlite3.Error) as error:
        output = {"status": "invalid", "valid_structure": False,
                  "issues": error.issues if isinstance(error, DataImportError) else
                  [{"table": "file", "row": 0, "message": str(error)}]}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if output["valid_structure"] else 2


def main(argv: list[str] | None = None) -> int:
    # Also make redirected Windows output usable as UTF-8 JSON/text.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "validate-data":
        return validate_data_command(argv[1:])
    if argv and argv[0] in ("import-data", "data-status"):
        return manage_data(argv)
    if argv and argv[0] == "query":
        argv = argv[1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    data_access = False
    try:
        limits = AlternativeLimits(args.alternative_budget_ceiling,
                                   args.alternative_max_transfers if args.alternative_max_transfers is not None else 4)
        request_type = ExtendedSearchRequest if args.alternative_max_transfers is not None else SearchRequest
        request = request_type(
            args.origin, args.destination, args.departure_date, Preference(args.preference),
            args.budget, args.earliest, args.latest, args.max_transfers, args.min_transfer,
            args.max_journey_hours * 60,
        )
        provider: DataProvider
        auto = args.provider in ("juhe-auto", "transfer-demo")
        if args.provider not in ("juhe", "juhe-auto", "transfer-demo") and (args.allow_live_query or args.max_api_requests is not None):
            raise ValueError("调用确认及请求预算仅用于juhe/juhe-auto/transfer-demo")
        if not auto and (args.max_candidates is not None or args.topology_file or args.show_coverage):
            raise ValueError("候选拓扑与覆盖展示参数仅用于自动中转模式")
        if args.provider == "juhe" and args.max_api_requests not in (None, 0, 1):
            raise ValueError("juhe单区间上限仍为1；多区间请显式使用juhe-auto并确认预算")
        if args.provider == "transfer-demo" and args.allow_live_query:
            raise ValueError("transfer-demo是零联网测试模式，不能设置真实调用确认")
        if args.cache_db and args.provider not in ("ondemand", "real"):
            raise ValueError("--cache-db 仅用于 --provider ondemand/real")
        if request.max_transfers > 2 and request.max_transfers > limits.max_transfers:
            raise ValueError("扩展请求的最大中转次数不能超过显式配置的搜索上限")
        if auto:
            if args.db or args.source_id or args.as_of:
                raise ValueError("自动中转不混用导入库/历史时间；本阶段不启用持久响应缓存")
            import asyncio
            from .transfer_acquisition import TransferAcquisitionConfig, make_transfer_planner
            data_access = True
            config = TransferAcquisitionConfig(
                max_api_requests=args.max_api_requests if args.max_api_requests is not None else 1,
                max_candidates=args.max_candidates if args.max_candidates is not None else 4,
                allow_live_query=args.allow_live_query)
            output = asyncio.run(make_transfer_planner(args.provider, config=config,
                topology_file=args.topology_file).plan(request, limits))
            output["display_options"] = {"show_coverage": args.show_coverage}
            emit_query(output, args.output_format)
            return 2 if output["error"] else 0 if output["ok"] else 1
        if args.provider == "juhe":
            if args.db or args.source_id or args.as_of:
                raise ValueError("juhe禁止混用导入库/历史时间；不持久化缓存，不自动获取其他中转区间")
            import asyncio
            from .real_data.juhe import JuheRailProvider
            from .real_data.single_interval import SingleIntervalPlanningService
            data_access = True
            output = asyncio.run(SingleIntervalPlanningService(lambda: JuheRailProvider(
                allow_live_query=args.allow_live_query,
                max_api_requests=args.max_api_requests if args.max_api_requests is not None else 1),
                provider_id="juhe").plan(request, limits))
            emit_query(output, args.output_format)
            return 2 if output["error"] else 0 if output["ok"] else 1
        if args.provider == "real":
            if args.db or args.source_id or args.as_of:
                raise ValueError("real 不能混用 --db/--source-id/--as-of；不允许混合数据提供器")
            import asyncio
            from .real_data.contracts import Audience
            from .real_data.service import RealRailPlanningService
            data_access = True
            output = asyncio.run(RealRailPlanningService.from_environment(args.cache_db).plan(
                request, limits, audience=Audience.CLI))
            emit_query(output, args.output_format)
            return 0 if output["ok"] else 2 if output["error"] else 1
        if args.provider == "ondemand":
            if args.db or args.source_id or args.as_of:
                raise ValueError("ondemand 不能混用 --db/--source-id/--as-of；本阶段仅本地模拟按需来源")
            import asyncio
            from .mock_ondemand import MockOnDemandProvider
            from .ondemand import plan_on_demand
            data_access = True
            output = asyncio.run(plan_on_demand(MockOnDemandProvider(),
                                               args.cache_db or "data/ondemand/mock-v1.sqlite", request, limits))
            emit_query(output, args.output_format)
            return 0 if output["ok"] else 1
        if args.provider == "mock":
            if args.db or args.source_id or args.as_of:
                raise ValueError("--db/--source-id/--as-of 必须与 --provider sqlite 一起使用")
            data_access = True
            provider = MockTimetableRepository()
        else:
            if not args.db or not args.source_id:
                raise ValueError("sqlite provider 必须明确指定 --db 和 --source-id")
            data_access = True
            provider = SnapshotSQLiteDataProvider(args.db, args.source_id, clock=clock_at(args.as_of))
        plan = RoutePlanner(provider, limits).plan(request)
        result = plan.original
        output = plan_to_dict(plan)
        if isinstance(provider, SnapshotSQLiteDataProvider):
            view = provider.inspect()
            output["engine_status"] = result.status.value
            output["data_freshness"] = {"checked_at": view["as_of"], "historical_query": args.as_of is not None,
                                        "source_fetched_at": view["source"]["fetched_at"],
                                        "source_valid_until": view["source"]["valid_until"],
                                        "eligible_quotes": sum(o["eligible"] for o in view["tables"]["offers"]),
                                        "message": view["disclaimer"]}
            apply_imported_coverage(output, view, request)
    except (ValueError, InvalidOperation) as error:
        if args.output_format == "text" and not data_access:
            parser.error("输入或数据错误：" + str(error))
        return query_failure(args, ("数据读取或查询失败：" if data_access else "输入错误：") + str(error))
    except (OSError, sqlite3.Error) as error:
        return query_failure(args, "无法读取本地数据，请检查路径、文件权限或数据库：" + str(error))
    except Exception as error:
        return query_failure(args, f"查询程序发生错误（{type(error).__name__}），未生成路线；请检查环境和数据后重试")
    emit_query(output, args.output_format)
    if output["status"] == "data_incomplete":
        return 1
    return {SearchStatus.FOUND: 0, SearchStatus.NO_ROUTE: 1, SearchStatus.UNKNOWN_CITY: 2}[result.status]


def format_on_demand(output: dict[str, Any]) -> str:
    return render_text(output)


def emit_query(output: dict[str, Any], output_format: str) -> None:
    print(json.dumps(output, ensure_ascii=False, indent=2) if output_format == "json" else render_text(output))


def query_failure(args: argparse.Namespace, message: str) -> int:
    output: dict[str, Any] = {"status": "query_error", "message": message,
              "request": {"origin_city": args.origin, "destination_city": args.destination,
                          "departure_date": args.departure_date.isoformat(),
                          "budget": str(args.budget) if args.budget is not None else None,
                          "max_transfers": args.max_transfers, "preference": args.preference},
              "recommendations": None, "pareto": [], "data_source": None,
              "error": {"code": "QUERY_ERROR", "message": message}}
    emit_query(output, args.output_format)
    return 2
