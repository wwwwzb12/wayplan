"""Chinese terminal presentation over existing result dictionaries, no search.

JSON serialization stays in the CLI/Skill. This module never mutates results,
derives fares, invents missing seats, or interprets missing data as no trains.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
import shutil
from typing import Any
import unicodedata

from .models_time import CHINA_TZ

JSON = dict[str, Any]
MOCK_WARNING = "模拟数据，仅用于测试，不代表真实铁路车次及票价"
PREFERENCES = {"fastest": "最快优先（总耗时）", "cheapest": "最便宜优先", "balanced": "综合均衡"}
REASONS = {
    "TOPOLOGY_FAILED": "铁路拓扑获取或校验失败",
    "TOPOLOGY_INCOMPLETE": "当前拓扑未覆盖所需城市或日期范围",
    "QUERY_TIMEOUT": "区间查询超时",
    "QUERY_FAILED": "区间数据获取失败或校验不通过",
    "ACQUISITION_TIMEOUT": "本次数据获取超过总时限",
    "QUERY_LIMIT": "所需日期或请求数量超过配置范围",
    "PARTIAL_RESPONSE": "提供器返回的数据覆盖不完整",
    "INCONSISTENT_QUOTES": "时刻、票价与余票记录缺失或版本不一致",
    "INVALID_INTERVAL": "车次区间、日期或时间校验不通过",
    "DUPLICATE_INTERVAL": "车次区间编号重复或冲突",
    "DATA_EXPIRED": "数据或余票观测已过期",
    "INVENTORY_UNKNOWN": "余票状态未知，不能按有票处理",
    "CACHE_ERROR": "本地缓存不可用，请检查路径或文件权限",
    "DATA_INCOMPLETE": "数据覆盖或时效不足，不能确认现实有无路线或车票",
    "DATA_MISSING": "所选来源在查询时域内缺少乘车区间记录",
    "DATA_NOT_YET_VALID": "数据尚未生效，请核对获取时间与检查时刻",
    "INVENTORY_UNAVAILABLE": "当前来源的已观测报价明确无票，不代表所有现实车票",
    "NO_COVERAGE_DECLARATION": "导入来源未声明城市和日期覆盖范围",
    "PARTIAL_COLLECTION": "当前导入数据仅完成部分采集",
    "CITY_OUTSIDE_DECLARED_SCOPE": "查询城市不在来源声明范围内",
    "DATE_HORIZON_NOT_COVERED": "来源声明未覆盖完整行程日期范围",
    "COVERAGE_DECLARATION_NOT_FRESH": "来源覆盖声明过期或尚未生效",
    "DECLARED_CITY_STATIONS_MISSING": "声明范围内存在城市缺少车站记录",
    "REQUEST_CITY_STATIONS_MISSING": "出发或目的城市缺少车站记录",
    "NO_QUOTES_IN_HORIZON": "查询时域内没有区间报价记录",
    "STALE_OR_FUTURE_DEPENDENCIES": "报价或依赖数据过期或尚未生效",
    "UNKNOWN_INVENTORY": "导入余票状态未知，不能按有票处理",
    "RUNS_WITHOUT_QUOTES": "已录入车次缺少对应区间报价",
    "OD_INTERVAL_QUOTES_MISSING": "已知经停站之间的可购区间报价记录不完整",
    "STATION_MAPPING_MISSING": "本地站点编码、站名或所属城市缺失/不一致，部分车次已排除；需核对原始响应和站点目录",
    "QUOTA_EXCEEDED": "供应商额度已耗尽或受限；请核对控制台，本次不自动重试",
    "SUPPLIER_RATE_LIMITED": "供应商请求频率受限，本次不自动重试",
    "SUPPLIER_AUTH_ERROR": "供应商凭据无效、过期或没有接口权限",
    "SUPPLIER_QUERY_FAILED": "供应商业务查询失败，请结合供应商错误码核查",
    "SUPPLIER_TIMEOUT": "供应商请求超时，可能已消耗额度；本次不自动重试",
    "HTTP_ERROR": "供应商HTTP查询失败，本次不自动重试",
    "HTTP_BUDGET_EXHAUSTED": "本次请求预算已用完，其余区间未查询，不能据此判断无车",
}


def clean(value: Any, default: str = "未提供") -> str:
    if value is None or value == "":
        return default
    # No ANSI sequences, embedded newlines or tab-dependent layout in cells.
    return " ".join("".join(" " if unicodedata.category(c).startswith("C") else c
                            for c in str(value)).split())


def display_width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in text)


def wrap_line(line: str, width: int) -> list[str]:
    """Wrap by display cells (Chinese=2), not len(); use hanging indentation."""
    if not line:
        return [""]
    indent = len(line) - len(line.lstrip(" "))
    prefix = " " * min(indent + 2, max(0, width - 2))
    result: list[str] = []
    current = ""
    for char in line:
        if current and display_width(current + char) > width:
            result.append(current.rstrip())
            current = prefix
        if display_width(current + char) > width:
            current = ""  # very narrow terminals cannot accommodate indentation
        current += char
    result.append(current.rstrip())
    return result


def money(value: Any) -> str:
    if value is None:
        return "未提供"
    try:
        return f"{Decimal(str(value)):.2f}元"
    except (InvalidOperation, ValueError):
        return clean(value)


def budget(value: Any) -> str:
    return "不限" if value is None else money(value)


def number(value: Any) -> str:
    if isinstance(value, (int, float, Decimal)):
        return f"{value:g}"
    return clean(value)


def window(request: JSON) -> str:
    first, last = request.get("earliest_departure"), request.get("latest_departure")
    if first in ("00:00", "00:00:00") and last == "23:59:59.999999":
        return "全天"
    return f"{clean(first)}～{clean(last)}"


def timestamp(value: Any) -> str:
    if value is None:
        return "未记录"
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return clean(value) + "（时区未提供）"
        parsed = parsed.astimezone(CHINA_TZ)
        return parsed.strftime("%Y-%m-%d %H:%M:%S" if parsed.second else "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return clean(value)


def duration(value: Any) -> str:
    if value is None:
        return "未提供"
    try:
        seconds = Decimal(str(value)) * 60
        if not seconds.is_finite() or seconds < 0:
            return "未提供"
        days, remainder = divmod(seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        parts = [f"{int(n)}{label}" for n, label in ((days, "天"), (hours, "小时"), (minutes, "分钟")) if n]
        if seconds:
            parts.append(f"{seconds.normalize():f}秒")
        return "".join(parts) or "0分钟"
    except (InvalidOperation, ValueError):
        return clean(value)


def _route(lines: list[str], route: JSON, title: str, *, simulated: bool) -> None:
    lines.extend(["", f"【{title}】",
                  f"总票价：{money(route.get('total_fare_cny'))}；总耗时：{duration(route.get('duration_minutes'))}；"
                  f"换乘次数：{clean(route.get('transfer_count'))}次",
                  f"全程：{timestamp(route.get('departure'))} → {timestamp(route.get('arrival'))}"])
    legs = route.get("legs") or []
    if not legs:
        lines.append("  路线未包含乘车区间，无法展示可乘坐车次。")
    for index, leg in enumerate(legs, 1):
        origin, destination = leg.get("origin") or {}, leg.get("destination") or {}
        ticket = leg.get("ticket") or {}
        state = {"AVAILABLE": "观测可用", "UNAVAILABLE": "观测无票", "UNKNOWN": "未知，不能按有票处理"}.get(
            str(ticket.get("availability") or ""), "未提供（无真实余票确认）")
        if simulated and ticket:
            state += "（模拟）"
        lines.extend([f"  第{index}段：{clean(leg.get('train_code'))}",
                      f"    出发：{clean(origin.get('name'))}  {timestamp(leg.get('departure'))}",
                      f"    到达：{clean(destination.get('name'))}  {timestamp(leg.get('arrival'))}",
                      f"    席别：{clean(ticket.get('seat_class'))}；票价：{money(leg.get('fare_cny'))}",
                      f"    余票：{state}"])
        segments = leg.get("segments") or []
        if len(segments) > 1:
            via = "、".join(clean((s.get("destination") or {}).get("name")) for s in segments[:-1])
            lines.append(f"    同车连续乘坐，不另计换乘；途经：{via}")
        transfers = route.get("transfers") or []
        if index <= len(transfers):
            transfer = transfers[index - 1]
            kind = "跨站" if transfer.get("cross_station") else "同站"
            lines.extend([f"    {kind}换乘：{clean((transfer.get('from_station') or {}).get('name'))} → "
                          f"{clean((transfer.get('to_station') or {}).get('name'))}",
                          f"    换乘等待时间：{duration(transfer.get('available_minutes'))}"
                          "（跨站时包含站间移动时间，不等于全部可休息时间）" if transfer.get("cross_station") else
                          f"    换乘等待时间：{duration(transfer.get('available_minutes'))}",
                          f"    可用{number(transfer.get('available_minutes'))}分钟；"
                          f"至少{number(transfer.get('minimum_minutes'))}分钟；"
                          f"裕量{number(transfer.get('slack_minutes'))}分钟"])


def recommendation_reasons(result: JSON, route: JSON) -> list[str]:
    """Explain existing optimizer selections; never rescore or select a route.

    The tie orders and weights describe optimization.recommend. Tests compare
    these explanations against that implementation to catch policy drift.
    """
    rec = result.get("recommendations") or {}
    reasons = []
    if route == rec.get("fastest"):
        reasons.append("最快：当前有效候选中总耗时最短；并列先比较票价，再比较中转次数。")
    if route == rec.get("cheapest"):
        reasons.append("最便宜：当前有效候选中总票价最低；并列先比较总耗时，再比较中转次数。")
    if route == rec.get("balanced"):
        reasons.append("综合：在当前Pareto集合内分别将票价、总耗时、中转次数作最小—最大归一化，"
                       "权重依次为45%、45%、10%，加权得分最低；某维度全相同时该项记0。"
                       "得分并列依次比较耗时、票价、中转次数；仍并列按发车时间、路线标识确定。")
    return reasons


def _routes(lines: list[str], result: JSON, *, simulated: bool, preference: str,
            incomplete: bool = False, max_routes: int = 3) -> None:
    rec = result.get("recommendations") or {}
    groups: list[tuple[JSON, list[str]]] = []

    def add(route: JSON | None, label: str) -> None:
        if not route:
            return
        for existing, labels in groups:
            if existing == route:
                if label not in labels:
                    labels.append(label)
                return
        groups.append((route, [label]))

    label = "首选候选" if incomplete else "首选路线"
    add(rec.get("preferred"), f"{label} · {PREFERENCES.get(preference, preference)}")
    for key, name in (("fastest", "最快"), ("cheapest", "最便宜"), ("balanced", "综合均衡")):
        add(rec.get(key), name)
    for route in result.get("pareto") or []:
        # A Pareto entry already displayed as a recommendation adds no label.
        if not any(route == r for r, _ in groups):
            add(route, "其他候选路线")
    for index, (route, labels) in enumerate(groups[:max_routes]):
        if index == 1:
            lines.extend(["", "其他候选路线（已合并重复推荐）："])
        _route(lines, route, " / ".join(labels), simulated=simulated)
        lines.extend("  推荐理由：" + reason for reason in recommendation_reasons(result, route))
    if not groups:
        lines.append("暂无可展示的路线；不会生成或补齐缺失车次。")
    if len(groups) > max_routes:
        lines.append(f"另有{len(groups)-max_routes}条不同候选未展开；使用 --format json 查看完整结果。")


def _issues(lines: list[str], output: JSON) -> None:
    issues = (output.get("acquisition") or {}).get("issues") or []
    counts = Counter(clean(i.get("code"), "DATA_INCOMPLETE") for i in issues)
    messages = {clean(i.get("code"), "DATA_INCOMPLETE"): clean(i.get("message")) for i in issues}
    for code in output.get("reason_codes") or []:
        counts.setdefault(code, 1)
    coverage = output.get("coverage") or {}
    for code in coverage.get("reason_codes") or []:
        counts.setdefault(code, 1)
    for code, count in counts.items():
        message = REASONS.get(code, messages.get(code, "请核对所选来源的覆盖和有效期"))
        suffix = f"，{count}项" if count > 1 else ""
        lines.append(f"  - {message}（{clean(code)}{suffix}）")


def _alternatives(lines: list[str], output: JSON, *, simulated: bool, preference: str,
                  incomplete: bool) -> None:
    alternatives = output.get("alternatives") or {}
    request = output.get("request") or {}
    if not alternatives.get("triggered") and output.get("status") != "no_route":
        return
    lines.extend(["", "无解双方案：不满足原始约束的替代建议"])
    limits = alternatives.get("limits") or {}
    lines.append(f"搜索范围：预算方向至{money(limits.get('alternative_budget_ceiling'))}；"
                 f"中转方向至{clean(limits.get('alternative_max_transfers'))}次。")
    for direction, title in (("budget", "提高预算（原中转上限不变）"), ("transfers", "增加中转（原预算不变）")):
        lines.extend(["", f"【{title}】"])
        entry = alternatives.get(direction)
        if not entry:
            lines.append("该方向未返回可用结果，不能确认现实中是否存在替代方案。")
            continue
        if entry.get("required_limit") is not None:
            if direction == "budget":
                lines.append(f"预算：{budget(entry.get('original_limit'))} → {money(entry['required_limit'])}；"
                             f"增加{money(entry.get('increase'))}；仍最多{clean(request.get('max_transfers'))}次中转。")
            else:
                lines.append(f"中转上限：{clean(entry.get('original_limit'))}次 → {clean(entry['required_limit'])}次；"
                             f"增加{clean(entry.get('increase'))}次；预算仍为{budget(request.get('budget'))}。")
        lines.append(clean(entry.get("message"), "该方向暂无可行结果"))
        if entry.get("status") == "data_incomplete":
            lines.append("DATA_INCOMPLETE：该方向覆盖不足，不能确认有无替代路线。")
        result = entry.get("result") or {}
        if result.get("recommendations"):
            _routes(lines, result, simulated=simulated, preference=preference, incomplete=incomplete, max_routes=3)
        else:
            lines.append("该方向无可用推荐（仅针对本次数据与配置范围）。")
    lines.append("两方向均保持出发地、目的地、日期及其他硬约束；用户选定后才作为新条件查询。")
    lines.append("数据不完整，不能证明最小放宽。" if incomplete else
                 "最小放宽仅相对当前有效数据与搜索范围，不代表全国全网最优。")


def _supplier_quotes(lines: list[str], output: JSON) -> None:
    call = output.get("supplier_call")
    if not call:
        return
    lines.extend(["", "供应商调用",
        f"状态：{clean(call.get('status'))}；错误码：{clean(call.get('provider_error_code'))}；"
        f"外部调用尝试：{clean(call.get('external_calls_attempted'))}/{clean(call.get('max_external_requests'))}次",
        ("按计划及用户预算顺序查询；无自动重试或持久化响应缓存。" if call.get("auto_transfer_plan") else
         "无自动重试；未使用持久化响应缓存；未自动追加中转查询。")])
    lines.append("账号剩余额度未知，以供应商控制台为准；本地尝试次数不代表账号全局消耗。")
    if call.get("auto_transfer_plan"):
        plan = output.get("query_plan") or {}
        queries = plan.get("queries") or []
        labels = {"ROUTES_FOUND_WITHIN_SCOPE": "已查询范围内找到路线", "NO_MATCH_WITHIN_QUERIED_SCOPE": "已查询范围内无符合约束的路线",
                  "PARTIAL_ROUTES_FOUND": "已找到部分可行路线，但仍有覆盖缺口", "INSUFFICIENT_DATA": "覆盖不足，尚不能判断是否存在路线"}
        lines.append("覆盖结论：" + labels.get(str(output.get("coverage_state")), "尚未确认"))
        candidates = plan.get("candidates") or []
        lines.append("自动候选：" + ("、".join(clean(r.get("city")) for r in candidates) or "当前范围内未发现中转候选"))
        counts = Counter(r.get("status") for r in queries)
        lines.append(f"查询计划{len(queries)}个日期区间；有数据{counts['SUCCESS_WITH_DATA']}；空结果{counts['EMPTY_RESULT']}；"
                     f"部分响应{counts['PARTIAL_RESPONSE']}；失败{counts['FAILED']}；未查询{sum(v for k,v in counts.items() if str(k).startswith('NOT_QUERIED'))}。")
        if (output.get("display_options") or {}).get("show_coverage") or (output.get("request") or {}).get("show_coverage"):
            lines.append("计划明细（静态线索不代表当日有车）：")
            for row in queries[:25]:
                lines.append(f"  {clean(row.get('departure_date'))} {clean(row.get('origin_city'))}→{clean(row.get('destination_city'))}："
                             f"{clean(row.get('status'))} {clean(row.get('reason'), '')}")
            if len(queries) > 25:
                lines.append("其余计划见JSON的query_plan；本次展示不另发请求。")
        return
    summary = output.get("budget_filter") or {}
    if summary:
        lines.append(f"预算筛选：返回{clean(summary.get('returned_seat_quotes'))}条席别报价，"
                     f"其中明确有票且预算内{clean(summary.get('available_within_budget'))}条；仍须符合出发窗口和最长行程。")
    quotes = output.get("interval_quotes") or []
    if not quotes:
        if call.get("status") == "success":
            lines.append("本次未取得可展示的区间报价；不代表其他车站或现实无车。")
        return
    lines.extend(["", "供应商返回的区间与席别（含无票/超预算报价，仅供核对）"])
    previous = None
    for q in quotes:
        identity = tuple(q.get(k) for k in ("train_code", "origin_station_code", "destination_station_code", "departure", "arrival"))
        if identity != previous:
            lines.extend([f"  {clean(q.get('train_code'))}：{clean(q.get('origin_station'))}（{clean(q.get('origin_station_code'))}）"
                          f" → {clean(q.get('destination_station'))}（{clean(q.get('destination_station_code'))}）",
                          f"    {timestamp(q.get('departure'))} → {timestamp(q.get('arrival'))}；历时{duration(q.get('duration_minutes'))}"])
            previous = identity
        state = {"AVAILABLE": "报告有票", "UNAVAILABLE": "报告无票/不可预订", "UNKNOWN": "未知，不按有票处理"}.get(q.get("availability"), "未知")
        budget_state = "价格缺失" if q.get("within_budget") is None else "预算内" if q.get("within_budget") else "超预算"
        lines.append(f"    {clean(q.get('seat_class'))}：{money(q.get('fare_cny'))}；{state}"
                     f"（响应值：{clean(q.get('inventory_raw'))}）；{budget_state}")


def render_text(output: JSON | None, *, queried_at: datetime | None = None, width: int | None = None) -> str:
    """Render legacy mock, imported, on-demand and error JSON without mutation."""
    output = output or {}
    request, source = output.get("request") or {}, output.get("data_source") or {}
    acquisition, freshness = output.get("acquisition") or {}, output.get("data_freshness") or {}
    coverage = output.get("coverage") or {}
    status = output.get("status", "empty")
    incomplete = status == "data_incomplete" or acquisition.get("status") == "DATA_INCOMPLETE"
    simulated = source.get("is_simulated") is True
    lines = ["RoutePilot 铁路出行规划"]
    if simulated:
        lines.extend(["", f"【{MOCK_WARNING}】"])
    lines.extend(["", "查询条件",
                  f"出发城市：{clean(request.get('origin_city'))}；目的城市：{clean(request.get('destination_city'))}",
                  f"出发日期：{clean(request.get('departure_date'))}",
                  f"预算上限：{budget(request.get('budget'))}；最大中转次数：{clean(request.get('max_transfers'))}次",
                  f"优化偏好：{PREFERENCES.get(request.get('preference', 'balanced'), clean(request.get('preference')))}"])
    if request.get("earliest_departure") is not None:
        lines.append(f"首次上车范围：{window(request)}；"
                     f"最短换乘：{clean(request.get('min_transfer_minutes'))}分钟；"
                     f"最长行程：{duration(request.get('max_journey_minutes'))}")
    category = "模拟" if simulated else "非模拟（来源声明，软件未核验真实性）" if source.get("is_simulated") is False else "未确定"
    completeness = ("DATA_INCOMPLETE（覆盖或时效不足）" if incomplete else
                    "完整（仅来源声明的数据范围）" if acquisition.get("status") == "COMPLETE_WITHIN_SCOPE"
                    or coverage.get("status") == "DECLARED_COMPLETE" else
                    "模拟网络范围，不代表真实铁路覆盖" if simulated else "未声明；仅相对当前数据快照")
    lines.extend(["", "数据说明", f"数据来源：{clean(source.get('name'))}；类别：{category}",
                  f"查询时间：{timestamp(queried_at or datetime.now(CHINA_TZ))}",
                  f"数据完整性：{completeness}", "所有展示时间均为中国标准时间 UTC+08:00。"])
    if source.get("reference") and str(source["reference"]).startswith(("http://", "https://")):
        lines.append(f"来源参考：{clean(source['reference'])}")
    real = output.get("real_data") or {}
    if real:
        lines.append(f"数据性质：{clean(real.get('data_nature'))}；授权状态：{clean(real.get('authorization_status'))}")
        lines.append("授权状态来自本地声明；不代表软件已认证供应商授权或实时有票。")
    if freshness.get("checked_at"):
        lines.append(f"数据检查时刻：{timestamp(freshness['checked_at'])}")
    if freshness.get("historical_query"):
        lines.append("注意：本次为历史数据重放，不能当作当前有票。")
    if coverage.get("message"):
        lines.append(clean(coverage["message"]))
    lines.extend(["", "查询结果"])
    if status == "no_route" or (incomplete and output.get("engine_status") == "no_route"):
        lines.append("原始条件下未找到可行路线；仅针对当前有效数据，不代表现实无车或确认无可购车票。")
    elif status == "unknown_city":
        lines.append("所选数据未识别出发或到达城市，请检查城市名称与来源覆盖。")
    elif status == "empty":
        lines.append("查询结果为空，未收到可展示的路线。")
    if incomplete:
        lines.append("DATA_INCOMPLETE：数据不足；已有候选仅供当前有效记录范围内参考，不能称全网最优或实时有票。")
    if output.get("error"):
        lines.append("查询失败：" + clean(output["error"].get("message"), "程序错误，请检查环境或数据后重试"))
    elif output.get("message"):
        lines.append(clean(output["message"]))
    if not output.get("error"):
        _routes(lines, output, simulated=simulated, preference=request.get("preference", "balanced"), incomplete=incomplete)
        _alternatives(lines, output, simulated=simulated, preference=request.get("preference", "balanced"), incomplete=incomplete)
    lines.extend(["", "数据覆盖与调用说明"])
    _supplier_quotes(lines, output)
    _issues(lines, output)
    # Notices are human prose, never dump observations, internal objects or stats.
    notices = list(dict.fromkeys(clean(n).replace("MockOnDemandProvider", "按需模拟提供器")
                                for n in output.get("notices") or []))
    if notices:
        lines.extend(["", "补充说明", *notices])
    lines.extend(["", "使用 --format json 可查看完整结构化结果；查询不锁票。"])
    columns = max(2, width if width is not None else min(100, shutil.get_terminal_size(fallback=(100, 24)).columns))
    return "\n".join(part for line in lines for part in wrap_line(line, columns))
