"""JSON adapter for the existing RoutePilot engine; no route search is implemented here.

Run with --input UTF-8.json or pipe one JSON object through stdin. Relative DB
paths are resolved against the RoutePilot project, not the caller's directory.
Standalone marketplace installations fall back to assets/routepilot-runtime.zip
and resolve relative data paths against the Skill directory instead.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Callable, NoReturn
from zipfile import BadZipFile, ZipFile

JSON = dict[str, Any]
FIELDS = {
    "schema_version", "origin_city", "destination_city", "departure_date", "budget",
    "max_transfers", "earliest_departure", "latest_departure", "preference",
    "min_transfer_minutes", "max_journey_minutes", "provider", "db_path", "source_id", "as_of",
    "alternative_budget_ceiling", "alternative_max_transfers", "cache_path", "allow_live_query", "max_api_requests",
    "max_candidates", "topology_file", "show_coverage",
}


class RequestError(ValueError):
    def __init__(self, message: str, field: str = "request") -> None:
        self.field = field
        super().__init__(message)


class ProjectError(RuntimeError):
    pass


def failure(status: str, message: str, *, field: str | None = None) -> JSON:
    return {"schema_version": 1, "ok": False, "status": status, "message": message,
            "request": None, "data_source": None, "data_freshness": None,
            "recommendations": None, "pareto": [], "stats": None,
            "notices": [], "reason_codes": [status.upper()],
            "error": {"code": status.upper(), "message": message,
                      "details": [{"field": field, "message": message}] if field else []}}


def project_root(explicit: str | Path | None = None) -> Path:
    candidates = [Path(explicit).resolve()] if explicit is not None else list(Path(__file__).resolve().parents)
    for root in candidates:
        if (root / "pyproject.toml").is_file() and (root / "src/routepilot/search.py").is_file():
            return root
    # An explicit project override is an operator instruction, not a hint. Never
    # silently ignore an incorrect path by choosing a bundled/installed engine.
    if explicit is None:
        skill = Path(__file__).resolve().parents[1]
        if (skill / "assets/routepilot-runtime.zip").is_file():
            return skill
    raise ProjectError("找不到 RoutePilot 源项目或内嵌运行时；请使用 --project-root 指向含 pyproject.toml 和 src/routepilot 的目录")


def activate_runtime(base: Path) -> None:
    source = base / "src"
    if (base / "pyproject.toml").is_file() and (source / "routepilot/search.py").is_file():
        runtime = source
    else:
        runtime = base / "assets/routepilot-runtime.zip"
        try:
            with ZipFile(runtime) as archive:
                if not {"routepilot/__init__.py", "routepilot/search.py", "routepilot/cli.py"} <= set(archive.namelist()):
                    raise ProjectError("内嵌RoutePilot运行时不完整，请重新安装Skill包")
        except (OSError, BadZipFile) as error:
            raise ProjectError("内嵌RoutePilot运行时无法读取，请重新安装Skill包") from error
    # Source project wins whenever present. ZIP fallback needs only Python's
    # stdlib zipimport; it writes/extracts no algorithm or dependency files.
    sys.path.insert(0, str(runtime))


def read_json(text: str) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> JSON:
        result: JSON = {}
        for key, value in pairs:
            if key in result:
                raise RequestError(f"JSON 字段重复：{key}", key)
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise RequestError(f"JSON 不允许 {value}")

    return json.loads(text.lstrip("\ufeff"), parse_float=Decimal,
                      parse_constant=reject_constant, object_pairs_hook=unique)


def required_text(payload: JSON, field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise RequestError(f"{field} 必须是非空字符串", field)
    return value.strip()


def normalize(payload: Any) -> tuple[Any, JSON]:
    from routepilot.models import ExtendedSearchRequest, Preference, SearchRequest
    from routepilot.planning import AlternativeLimits
    from routepilot.provenance import aware_instant

    if not isinstance(payload, dict):
        raise RequestError("输入必须是一个 JSON 对象")
    unknown = set(payload) - FIELDS
    if unknown:
        raise RequestError("未知参数：" + ", ".join(sorted(unknown)))
    if type(payload.get("schema_version", 1)) is not int or payload.get("schema_version", 1) != 1:
        raise RequestError("schema_version 必须为整数 1", "schema_version")
    origin = required_text(payload, "origin_city")
    destination = required_text(payload, "destination_city")
    departure = required_text(payload, "departure_date")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", departure):
        raise RequestError("departure_date 必须是含年份的 YYYY-MM-DD，不解析自然语言日期", "departure_date")
    try:
        day = date.fromisoformat(departure)
    except ValueError as error:
        raise RequestError(str(error), "departure_date") from error
    budget = payload.get("budget")
    if budget is not None:
        if isinstance(budget, bool) or not isinstance(budget, (str, int, Decimal, float)):
            raise RequestError("budget 必须是金额字符串或 JSON 数字", "budget")
        try:
            budget = Decimal(str(budget))
        except InvalidOperation as error:
            raise RequestError("budget 不是有效金额", "budget") from error
        exponent = budget.as_tuple().exponent
        if not budget.is_finite() or budget < 0 or not isinstance(exponent, int) or exponent < -2:
            raise RequestError("budget 必须非负、有限且最多两位小数", "budget")
    integers = {"max_transfers": 2, "min_transfer_minutes": 20, "max_journey_minutes": 4320}
    for field, default in integers.items():
        value = payload.get(field, default)
        if type(value) is not int:
            raise RequestError(f"{field} 必须为整数，不接受布尔值或数字字符串", field)
        integers[field] = value
    clocks: dict[str, time] = {}
    for field, clock_default in (("earliest_departure", "00:00"), ("latest_departure", "23:59:59.999999")):
        value = payload.get(field, clock_default)
        if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?", value):
            raise RequestError(f"{field} 必须为当日 HH:MM[:SS[.ffffff]]", field)
        try:
            clocks[field] = time.fromisoformat(value)
        except ValueError as error:
            raise RequestError(str(error), field) from error
    try:
        ceiling = payload.get("alternative_budget_ceiling", "2000.00")
        if isinstance(ceiling, bool) or not isinstance(ceiling, (str, int, Decimal, float)):
            raise RequestError("alternative_budget_ceiling 必须是金额", "alternative_budget_ceiling")
        try:
            limits = AlternativeLimits(Decimal(str(ceiling)), payload.get("alternative_max_transfers", 4))
        except (ValueError, InvalidOperation) as error:
            raise RequestError(str(error), "alternative_limits") from error
        preference = Preference(payload.get("preference", "balanced"))
        request_type = ExtendedSearchRequest if "alternative_max_transfers" in payload else SearchRequest
        request = request_type(origin, destination, day, preference, budget,
                                clocks["earliest_departure"], clocks["latest_departure"],
                                integers["max_transfers"], integers["min_transfer_minutes"],
                                integers["max_journey_minutes"])
        if request.max_transfers > 2 and request.max_transfers > limits.max_transfers:
            raise RequestError("扩展请求中转次数不能超过显式配置上限", "max_transfers")
        # Validate that the requested finite horizon is representable before
        # asking a provider to generate/read dated events.
        request.departure_window[1] + timedelta(minutes=request.max_journey_minutes)
    except OverflowError as error:
        raise RequestError("日期或最长行程超过 datetime 可表示范围", "max_journey_minutes") from error
    except (ValueError, TypeError) as error:
        raise RequestError(str(error)) from error
    provider = payload.get("provider", "mock")
    if provider not in ("mock", "sqlite", "ondemand", "real", "juhe", "juhe-auto", "transfer-demo"):
        raise RequestError("provider 只支持 mock、sqlite、ondemand、real、juhe、juhe-auto 或 transfer-demo", "provider")
    extra: JSON = {}
    auto = provider in ("juhe-auto", "transfer-demo")
    if provider not in ("juhe", "juhe-auto", "transfer-demo") and any(k in payload for k in ("allow_live_query", "max_api_requests")):
        raise RequestError("真实调用确认和请求上限仅用于juhe", "provider")
    if provider == "juhe" or auto:
        allow = payload.get("allow_live_query", False)
        count = payload.get("max_api_requests", 1)
        if type(allow) is not bool or type(count) is not int or not 0 <= count <= (10 if auto else 1):
            raise RequestError("确认必须为布尔值；juhe上限1，自动中转上限10", "allow_live_query")
        if provider == "transfer-demo" and allow:
            raise RequestError("transfer-demo永不联网，不能确认真实调用", "allow_live_query")
        extra.update(allow_live_query=allow, max_api_requests=count)
    if not auto and any(k in payload for k in ("max_candidates", "topology_file", "show_coverage")):
        raise RequestError("候选参数仅用于自动中转模式", "provider")
    if auto:
        maximum = payload.get("max_candidates", 4)
        show = payload.get("show_coverage", False)
        if type(maximum) is not int or not 0 <= maximum <= 20 or type(show) is not bool:
            raise RequestError("候选上限必须为0～20整数；show_coverage必须为布尔值")
        extra.update(max_candidates=maximum, show_coverage=show)
        if "topology_file" in payload:
            extra["topology_file"] = required_text(payload, "topology_file")
    if "cache_path" in payload and provider not in ("ondemand", "real"):
        raise RequestError("cache_path 仅用于 ondemand/real", "cache_path")
    if provider == "sqlite":
        extra["db_path"] = required_text(payload, "db_path")
        extra["source_id"] = required_text(payload, "source_id")
        if "as_of" in payload:
            try:
                extra["as_of"] = aware_instant(datetime.fromisoformat(required_text(payload, "as_of"))).isoformat()
            except ValueError as error:
                raise RequestError(str(error), "as_of") from error
    elif any(field in payload for field in ("db_path", "source_id", "as_of")):
        raise RequestError("mock/ondemand/real 不能带 db_path/source_id/as_of；不允许混合数据提供器", "provider")
    if provider == "ondemand":
        extra["cache_path"] = (required_text(payload, "cache_path") if "cache_path" in payload
                               else "data/ondemand/mock-v1.sqlite")
    elif provider == "real" and "cache_path" in payload:
        extra["cache_path"] = required_text(payload, "cache_path")
    normalized = {"schema_version": 1, "origin_city": origin, "destination_city": destination,
                  "departure_date": day.isoformat(), "budget": str(budget) if budget is not None else None,
                  "preference": preference.value, "provider": provider,
                  "earliest_departure": clocks["earliest_departure"].isoformat(),
                  "latest_departure": clocks["latest_departure"].isoformat(), **integers, **extra}
    normalized.update({"alternative_budget_ceiling": str(limits.budget_ceiling),
                       "alternative_max_transfers": limits.max_transfers})
    return request, normalized


def imported_provider(root: Path, values: JSON) -> tuple[Any, JSON]:
    from routepilot.sqlite_data import SnapshotSQLiteDataProvider

    path = Path(values["db_path"])
    path = path.resolve() if path.is_absolute() else (root / path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"数据库不存在：{path}；Skill 不会创建数据库或自动导入文件")
    values["db_path"] = str(path)
    at = datetime.fromisoformat(values["as_of"]) if values.get("as_of") else None
    clock: Callable[[], datetime] | None = None
    if at is not None:
        fixed = at

        def fixed_clock() -> datetime:
            return fixed

        clock = fixed_clock
    provider = SnapshotSQLiteDataProvider(path, values["source_id"], clock=clock)
    return provider, provider.inspect()


def freshness(view: JSON, request: Any) -> tuple[JSON, list[JSON]]:
    tables, source = view["tables"], view["source"]
    records = [source, *(row for rows in tables.values() for row in rows)]
    offers = tables["offers"]
    start, end = request.departure_window
    end += timedelta(minutes=request.max_journey_minutes)
    stops = {(s["run_id"], s["sequence"]): s for s in tables["stops"]}
    in_horizon = [o for o in offers if start <= datetime.fromisoformat(
        stops[(o["run_id"], o["origin_sequence"])]["departure"]) <= end]
    expired = sum(r["expired"] for r in records)
    future = sum(r["not_yet_valid"] for r in records)
    summary = {
        "state": "EXPIRED" if source["expired"] else "NOT_YET_VALID" if source["not_yet_valid"]
        else "EMPTY" if not offers else "PARTIALLY_STALE" if expired or future else "FRESH",
        "checked_at": view["as_of"], "source": {key: source[key] for key in
            ("id", "is_simulated", "fetched_at", "valid_until", "expired", "not_yet_valid")},
        "records": {"scope": "entire_selected_source", "total": len(records),
                    "expired": expired, "not_yet_valid": future},
        "offers": {"total": len(offers), "eligible": sum(o["eligible"] for o in offers),
                   "unknown": sum(o["effective_availability"] == "UNKNOWN" for o in offers),
                   "unavailable": sum(o["effective_availability"] == "UNAVAILABLE" for o in offers)},
        "search_horizon": {"departure_start": start.isoformat(), "departure_end": end.isoformat(),
                           "offer_count": len(in_horizon), "eligible_offer_count": sum(o["eligible"] for o in in_horizon)},
    }
    return summary, in_horizon


def blocked_status(view: JSON, offers: list[JSON]) -> tuple[str, str]:
    if view["source"]["expired"]:
        return "data_expired", "所选来源已过期，不能据此推荐车次；请更新授权数据"
    if view["source"]["not_yet_valid"]:
        return "data_not_yet_valid", "所选来源尚未生效，请检查获取时间或查询检查时刻"
    if not offers:
        return "data_missing", "所选来源在搜索时间范围内没有区间报价；这不代表现实中没有列车"
    if any(o["eligible"] for o in offers):
        return "no_route", "当前数据与约束下没有可行路线；失效或未知数据可能导致覆盖不完整"
    at = datetime.fromisoformat(view["as_of"])
    if all(datetime.fromisoformat(o["effective_valid_until"]) <= at for o in offers):
        return "data_expired", "搜索范围内所有报价或其依赖记录均已过期，请先更新数据"
    if all(not o["dependencies_fresh"] and datetime.fromisoformat(o["effective_valid_until"]) > at for o in offers):
        return "data_not_yet_valid", "搜索范围内所有报价或依赖记录尚未生效"
    if all(o["effective_availability"] == "UNAVAILABLE" for o in offers):
        return "inventory_unavailable", "搜索范围内的报价均明确无票，不能生成可售方案"
    return "inventory_unknown", "搜索范围内没有可用 AVAILABLE 报价，存在未知或失效余票；不能按有票处理"


def handle_request(payload: Any, *, root: str | Path | None = None) -> JSON:
    try:
        if sys.version_info < (3, 11):
            raise ProjectError("RoutePilot 需要 Python 3.11+；请使用项目虚拟环境解释器")
        base = project_root(root)
        activate_runtime(base)
        from routepilot.cli import plan_to_dict
        from routepilot.coverage import apply_imported_coverage
        from routepilot.mock_data import MockTimetableRepository
        from routepilot.models import CHINA_TZ
        from routepilot.planning import AlternativeLimits, RoutePlanner

        request, values = normalize(payload)
        if values["provider"] in ("juhe-auto", "transfer-demo"):
            import asyncio
            from routepilot.transfer_acquisition import TransferAcquisitionConfig, make_transfer_planner
            topology_path = values.get("topology_file")
            if topology_path:
                path = Path(topology_path)
                topology_path = str(path if path.is_absolute() else (base / path).resolve())
                values["topology_file"] = topology_path
            config = TransferAcquisitionConfig(max_api_requests=values["max_api_requests"],
                max_candidates=values["max_candidates"], allow_live_query=values["allow_live_query"])
            output = asyncio.run(make_transfer_planner(values["provider"], config=config,
                topology_file=topology_path).plan(request,
                AlternativeLimits(Decimal(values["alternative_budget_ceiling"]), values["alternative_max_transfers"])))
            output["request"] = values
            return output
        if values["provider"] == "juhe":
            import asyncio
            from routepilot.real_data.juhe import JuheRailProvider
            from routepilot.real_data.single_interval import SingleIntervalPlanningService
            output = asyncio.run(SingleIntervalPlanningService(lambda: JuheRailProvider(
                allow_live_query=values["allow_live_query"], max_api_requests=values["max_api_requests"]), provider_id="juhe").plan(
                    request, AlternativeLimits(Decimal(values["alternative_budget_ceiling"]), values["alternative_max_transfers"])))
            output["request"] = values
            return output
        if values["provider"] == "real":
            import asyncio
            from routepilot.real_data.contracts import Audience
            from routepilot.real_data.service import RealRailPlanningService
            real_path = Path(values["cache_path"]) if "cache_path" in values else None
            if real_path is not None and not real_path.is_absolute():
                real_path = (base / real_path).resolve()
            output = asyncio.run(RealRailPlanningService.from_environment(real_path).plan(
                request, AlternativeLimits(Decimal(values["alternative_budget_ceiling"]),
                                           values["alternative_max_transfers"]), audience=Audience.AGENT))
            output["request"] = values
            return output
        if values["provider"] == "ondemand":
            import asyncio
            from routepilot.mock_ondemand import MockOnDemandProvider
            from routepilot.ondemand import plan_on_demand
            path = Path(values["cache_path"])
            path = path.resolve() if path.is_absolute() else (base / path).resolve()
            values["cache_path"] = str(path)
            output = asyncio.run(plan_on_demand(MockOnDemandProvider(), path, request,
                                               AlternativeLimits(Decimal(values["alternative_budget_ceiling"]),
                                                                 values["alternative_max_transfers"])))
            output["request"] = values
            return output
        view = None
        if values["provider"] == "sqlite":
            provider, view = imported_provider(base, values)
        else:
            provider = MockTimetableRepository()
        limits = AlternativeLimits(Decimal(values["alternative_budget_ceiling"]), values["alternative_max_transfers"])
        plan = RoutePlanner(provider, limits).plan(request)
        result = plan.original
        output = plan_to_dict(plan)
        output.update({"schema_version": 1, "ok": result.status.value == "found", "request": values,
                       "error": None, "reason_codes": [], "engine_status": result.status.value})
        if view is None:
            output["data_freshness"] = {
                "state": "SIMULATED", "checked_at": datetime.now(CHINA_TZ).isoformat(),
                "historical_query": False, "fetched_at": None, "valid_until": None,
                "message": "按请求日期生成的模拟网络；没有真实采集时间、有效期或余票信息",
            }
            output["notices"].insert(0, "全部为模拟数据，不代表真实铁路时刻、票价或可售余票")
        else:
            output["data_freshness"], relevant = freshness(view, request)
            output["data_freshness"]["historical_query"] = "as_of" in values
            if values.get("as_of"):
                output["notices"].insert(0, "本次为指定 as_of 时刻的历史数据重放，不能视为当前有票")
            if result.status.value == "no_route" or not view["tables"]["stations"]:
                output["status"], output["message"] = blocked_status(view, relevant)
            if result.source.is_simulated:
                output["notices"].insert(0, "导入来源标记为模拟；有票状态和有效期也是模拟示例")
        if not output["ok"]:
            output["reason_codes"] = [output["status"].upper()]
        for direction in ("budget", "transfers"):
            entry = output["alternatives"][direction]
            if entry is None:
                continue
            entry["data_freshness"] = output["data_freshness"]
            entry["data_status"] = output["status"] if output["status"] != "no_route" else "eligible_snapshot_only"
            if entry["query"] is not None:
                entry["query"].update({key: values[key] for key in ("provider", "db_path", "source_id", "as_of") if key in values})
            if entry["status"] == "no_route" and output["status"] != "no_route":
                entry["status"] = output["status"]
                entry["message"] = output["message"]
        if view is not None:
            apply_imported_coverage(output, view, request)
        return output
    except RequestError as error:
        return failure("invalid_request", str(error), field=error.field)
    except FileNotFoundError as error:
        return failure("data_missing", str(error))
    except (ProjectError, ImportError) as error:
        return failure("environment_error", str(error))
    except sqlite3.Error as error:
        return failure("data_error", f"SQLite 读取失败：{error}")
    except (ValueError, OverflowError) as error:
        status = "data_missing" if "数据库中没有来源" in str(error) else "data_error"
        return failure(status, str(error))
    except OSError as error:
        return failure("environment_error", f"本地文件无法访问：{error}")
    except Exception as error:
        # Keep stdout machine-readable even if a future engine version fails.
        return failure("internal_error", f"现有引擎调用失败（{type(error).__name__}）；未生成任何替代路线")


class JSONArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise RequestError(message, "arguments")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = JSONArgumentParser(description="RoutePilot Skill JSON 接口（复用现有引擎）")
    parser.add_argument("--input", default="-", help="UTF-8 JSON 文件；默认 - 从标准输入读取")
    parser.add_argument("--project-root", help="可选 RoutePilot 项目路径，供个人级/迁移技能定位原项目")
    parser.add_argument("--format", choices=("json", "text"), default="json",
                        help="默认json，保持Agent契约；text为同一结果的中文展示，不另发请求")
    output_format = "json"
    root = None
    try:
        args = parser.parse_args(argv)
        output_format, root = args.format, args.project_root
        if args.input == "-":
            if hasattr(sys.stdin, "reconfigure"):
                sys.stdin.reconfigure(encoding="utf-8-sig")
            text = sys.stdin.read()
        else:
            text = Path(args.input).read_text(encoding="utf-8-sig")
        output = handle_request(read_json(text), root=args.project_root)
    except RequestError as error:
        output = failure("invalid_request", str(error), field=error.field)
    except (ValueError, UnicodeError, RecursionError) as error:
        output = failure("invalid_request", f"无效 JSON 输入：{error}")
    except OSError as error:
        output = failure("input_error", f"无法读取输入：{error}")
    if output_format == "text":
        try:
            base = project_root(root)
            activate_runtime(base)
            from routepilot.presentation import render_text
            print(render_text(output))
        except (ProjectError, ImportError):
            # A relocated Skill may not have the project/presentation installed.
            print("RoutePilot 查询失败：" + output.get("message", "找不到可用的项目环境"))
    else:
        print(json.dumps(output, ensure_ascii=False, allow_nan=False))
    return 0 if output["ok"] else 2 if output["error"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
