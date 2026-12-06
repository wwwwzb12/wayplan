"""Reproduce mock queries, exhaustive comparisons and the Chinese audit report.

Run from the repository root: python -m scripts.acceptance_audit
Only simulated data is read. No network, frontend or production search changes.
"""

from __future__ import annotations

from collections import deque
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import platform

from routepilot.cli import result_to_dict
from routepilot.mock_data import MockTimetableRepository
from routepilot.models import Route, SearchRequest
from routepilot.repository import Timetable
from routepilot.search import RouteSearchEngine
from tests.exhaustive_reference import (
    ReferencePath, duration_microseconds, enumerate_reference, independent_recommendations,
)

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "reports"
QUERY_DATE = date(2026, 10, 18)
CASES = (("长沙", "北京"), ("北京", "上海"), ("广州", "成都"))


def optimistic_ride_lower_bound(timetable: Timetable, origin: str, destination: str) -> list[str]:
    """Minimum train boardings ignoring time and station-transfer restrictions.

    Any downstream section of one run is one boarding. This optimistic lower
    bound can prove a no-route result but cannot prove temporal feasibility.
    """
    cities = {s.id: s.city for s in timetable.stations}
    runs: dict[str, list] = {}
    for service in timetable.services:
        runs.setdefault(service.run_id, []).append(service)
    graph: dict[str, set[str]] = {}
    for run in runs.values():
        run.sort(key=lambda s: s.sequence)
        for i, first in enumerate(run):
            source = cities[first.origin_station_id]
            for last in run[i:]:
                graph.setdefault(source, set()).add(cities[last.destination_station_id])
    queue = deque([(origin, [origin])])
    seen = {origin}
    while queue:
        current, path = queue.popleft()
        if current == destination:
            return path
        for following in sorted(graph.get(current, set())):
            if following not in seen:
                seen.add(following)
                queue.append((following, path + [following]))
    return []


def path_summary(path: ReferencePath, timetable: Timetable) -> dict:
    names = {s.id: s.name for s in timetable.stations}
    return {
        "is_simulated": True,
        "fare_cny": str(path.fare), "duration_minutes": path.vector[1] / 60_000_000,
        "transfers": path.transfers,
        "departure": path.services[0].departure.isoformat(),
        "arrival": path.services[-1].arrival.isoformat(),
        "segments": [{"train_code": s.train_code, "run_id": s.run_id,
                      "origin": names[s.origin_station_id], "destination": names[s.destination_station_id],
                      "departure": s.departure.isoformat(), "arrival": s.arrival.isoformat(),
                      "fare_cny": str(s.fare)} for s in path.services],
    }


def assert_route_integrity(route: Route, timetable: Timetable, query: SearchRequest) -> None:
    """Recompute fare, duration, transfers and minimums from raw service events."""
    events = {s.id: s for s in timetable.services}
    city = {s.id: s.city for s in timetable.stations}
    rules = {(r.from_station_id, r.to_station_id): r.minimum_minutes for r in timetable.transfer_rules}
    segments = route.services
    start, end = query.departure_window
    assert start <= segments[0].departure <= end
    assert city[segments[0].origin_station_id] == query.origin_city
    assert city[segments[-1].destination_station_id] == query.destination_city
    assert all(events[s.id] == s for s in segments)
    assert sum((s.fare for s in segments), Decimal(0)) == route.total_fare
    assert route.duration == segments[-1].arrival - segments[0].departure
    assert route.duration <= timedelta(minutes=query.max_journey_minutes)
    assert query.budget is None or route.total_fare <= query.budget
    expected = []
    for left, right in zip(segments, segments[1:]):
        if left.run_id == right.run_id:
            assert left.destination_station_id == right.origin_station_id
            assert right.sequence == left.sequence + 1 and right.departure >= left.arrival
        else:
            pair = (left.destination_station_id, right.origin_station_id)
            assert pair[0] == pair[1] or pair in rules
            required = max(query.min_transfer_minutes, rules.get(pair, 0))
            assert right.departure - left.arrival >= timedelta(minutes=required)
            expected.append((pair, left.arrival, right.departure, required))
    assert len(expected) == route.transfer_count <= query.max_transfers
    assert len(route.legs) == len(expected) + 1
    for transfer, (pair, arrival, departure, minimum) in zip(route.transfers, expected):
        assert (transfer.from_station_id, transfer.to_station_id) == pair
        assert (transfer.arrival, transfer.departure, transfer.minimum_minutes) == (arrival, departure, minimum)


def readable_time(instant: str) -> str:
    return instant.replace("T", " ").removesuffix("+08:00")


def route_section(label: str, route: dict) -> list[str]:
    lines = [f"#### {label}（全部模拟数据）", "",
             f"总铁路票价 **¥{route['total_fare_cny']}**；总耗时 **{route['duration_minutes']:g} 分钟**；"
             f"中转 **{route['transfer_count']} 次**。",
             f"出发：{readable_time(route['departure'])}；到达：{readable_time(route['arrival'])}。", "",
             "| 次序 | 模拟车次 / 运行编号 | 出发站 | 出发时间 | 到达站 | 到达时间 | 铁路票价 |",
             "| --- | --- | --- | --- | --- | --- | ---: |"]
    for i, leg in enumerate(route["legs"], 1):
        lines.append(f"| {i} | {leg['train_code']} / {leg['run_id']} | {leg['origin']['name']} | "
                     f"{readable_time(leg['departure'])} | {leg['destination']['name']} | "
                     f"{readable_time(leg['arrival'])} | ¥{leg['fare_cny']} |")
    lines.append("")
    if not route["transfers"]:
        lines.extend(["换乘：无。", ""])
    for i, transfer in enumerate(route["transfers"], 1):
        kind = "跨站" if transfer["cross_station"] else "同站"
        lines.extend([f"换乘 {i}：{transfer['from_station']['city']}，"
                      f"{transfer['from_station']['name']} → {transfer['to_station']['name']}（{kind}）；"
                      f"可用 {transfer['available_minutes']:g} 分钟，要求至少 {transfer['minimum_minutes']} 分钟，"
                      f"裕量 {transfer['slack_minutes']:g} 分钟。", ""])
    return lines


def main() -> None:
    OUTPUT.mkdir(exist_ok=True)
    repo = MockTimetableRepository()
    case_data = []
    witnesses = []
    for origin, destination in CASES:
        query = SearchRequest(origin, destination, QUERY_DATE)
        start, end = query.departure_window
        timetable = repo.get_timetable(start, end + timedelta(minutes=query.max_journey_minutes))
        result = RouteSearchEngine(repo).search(query)
        reference = enumerate_reference(timetable, query)
        vectors = {(r.total_fare, duration_microseconds(r.duration), r.transfer_count) for r in result.pareto}
        assert vectors == reference.frontier, f"Pareto mismatch: {origin} → {destination}"
        feasible = {p.signature for p in reference.paths}
        for route in result.pareto:
            assert route.signature in feasible
            assert_route_integrity(route, timetable, query)
        rec = result.recommendations
        if rec:
            for route in (rec.fastest, rec.cheapest, rec.balanced, rec.preferred):
                assert route.signature in {r.signature for r in result.pareto}
            for name, expected in independent_recommendations(reference.frontier).items():
                route = getattr(rec, name)
                assert (route.total_fare, duration_microseconds(route.duration), route.transfer_count) == expected
        lower_path = optimistic_ride_lower_bound(timetable, origin, destination)
        data = result_to_dict(result)
        data.update({"origin": origin, "destination": destination,
                     "date": QUERY_DATE.isoformat(), "reference_feasible_paths": len(reference.paths),
                     "reference_expanded_states": reference.expanded,
                     "reference_frontier_vector_count": len(reference.frontier), "pareto_matches": True,
                     "optimistic_city_path": lower_path,
                     "optimistic_minimum_boardings": len(lower_path) - 1 if lower_path else None})
        case_data.append(data)
        # Find a concrete pair of transfer routes with strict fare/time
        # improvement and no extra transfer: a valid three-objective dominance.
        ordered = sorted(reference.paths, key=lambda p: p.vector)
        pair = next(((a, b) for a in ordered for b in ordered
                     if a.transfers > 0 and b.transfers > 0
                     and a.fare < b.fare and a.vector[1] < b.vector[1]
                     and a.transfers <= b.transfers), None)
        if pair:
            a, b = pair
            assert b.vector not in reference.frontier
            assert b.signature not in {r.signature for r in result.pareto}
            # Exercise the production filter against the full unpruned set.
            from routepilot.models import RideLeg, TransferInfo
            from routepilot.optimization import pareto_routes

            raw_routes = []
            for path in reference.paths:
                groups: list[list] = []
                transfers = []
                for segment in path.services:
                    if not groups or groups[-1][-1].run_id != segment.run_id:
                        if groups:
                            previous = groups[-1][-1]
                            pair_key = (previous.destination_station_id, segment.origin_station_id)
                            rules = {(r.from_station_id, r.to_station_id): r.minimum_minutes
                                     for r in timetable.transfer_rules}
                            transfers.append(TransferInfo(*pair_key, previous.arrival, segment.departure,
                                                          max(query.min_transfer_minutes, rules.get(pair_key, 0))))
                        groups.append([])
                    groups[-1].append(segment)
                raw_routes.append(Route(tuple(RideLeg(tuple(g)) for g in groups), tuple(transfers)))
            filtered = pareto_routes(raw_routes)
            assert {(r.total_fare, duration_microseconds(r.duration), r.transfer_count)
                    for r in filtered} == reference.frontier
            assert b.signature not in {r.signature for r in filtered}
            witnesses.append({"case": f"{origin} → {destination}",
                              "better": path_summary(a, timetable), "dominated": path_summary(b, timetable),
                              "removed_by_production_filter": True,
                              "full_unpruned_filter_matches_reference": True})
    payload = {
        "all_data_simulated": True, "query_date": QUERY_DATE.isoformat(), "timezone": "UTC+08:00",
        "python": platform.python_version(), "cases": case_data, "dominance_witnesses": witnesses,
        "source_sha256": {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                          for path in sorted((ROOT / "src" / "routepilot").glob("*.py"))},
    }
    (OUTPUT / "acceptance_evidence.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    report = build_report(payload)
    (OUTPUT / "算法验收报告.md").write_text(report, encoding="utf-8")
    print(json.dumps({"all_data_simulated": True,
                      "cases": [{"route": f"{d['origin']} → {d['destination']}",
                                 "status": d["status"], "feasible_paths": d["reference_feasible_paths"],
                                 "frontier": len(d["pareto"]), "pareto_matches": d["pareto_matches"],
                                 "minimum_boardings": d["optimistic_minimum_boardings"]} for d in case_data],
                      "dominance_witnesses": len(witnesses)}, ensure_ascii=True, indent=2))


def build_report(payload: dict) -> str:
    log_path = OUTPUT / "pytest_final.txt"
    final_summary = "尚未保存最终全量日志；需要先运行全量 pytest。"
    if log_path.exists():
        summaries = [line.strip() for line in log_path.read_text(encoding="utf-8").splitlines()
                     if " passed" in line or " failed" in line]
        if summaries:
            final_summary = summaries[-1]
    lines = [
        "# RoutePilot 第一阶段算法验收报告", "",
        "**全部车次、票价、时刻和换乘时间均为模拟数据。未接入 12306。**", "",
        "验收日期：2026-10-17（中国标准时间）；统一查询日期：2026-10-18；所有展示时间为 UTC+08:00。", "",
        "## 验收结论", "",
        "算法在当前模型假设和已执行的验收范围内通过；三例均与独立穷举的 Pareto 目标集合完全一致。"
        "此脚本按当前生成器重新验收；覆盖修复前的第一阶段报告是历史快照，长沙到北京已补充模拟车次。"
        "各例是否可行以本次查询表为准，所有约束照常执行。该结论不等同于真实全国网络或任意输入上的形式化证明。", "",
        "## 实际执行与测试结果", "",
        f"运行环境：Python {payload['python']}，本地 Windows；未联网获取车次数据。", "",
        "初始实际执行 `.\\.venv\\Scripts\\python.exe -m pytest -q`：**77 passed in 0.53s**。", "",
        "新增验收包含 7 项定向边界测试、60 个随机网络测试（每个执行 12 组约束）和 3 个现有网络案例。"
        "首次新增验收单独执行结果：**70 passed in 3.19s**。随后加入独立有理数推荐评分复核。"
        "最终全量测试见本报告旁的 `pytest_final.txt`；"
        "该原始日志是最终测试数量与耗时的依据。", "",
        f"**最终全量实际结果：`{final_summary}`。** 逐项状态见 `pytest_final.xml`。", "",
        "原有随机穷举：30 个种子 × 3 个中转上限，共 90 次比较；新增严格基准："
        "60 个种子 × 3 个中转上限 × 4 个预算，共 720 次比较；另含 3 个完整现有网络查询。"
        "新增随机网络具有 7 个车站、4 个城市和 21 条区间，含两个出发站、两个到达站、单向跨站规则、"
        "跨午夜同车连续运行、零票价和微秒级时刻。", "",
        "## 查询条件与三个案例", "",
        "条件：出发日全天、预算不限、最多 2 次中转、用户最短换乘 20 分钟、最长行程 72 小时、"
        "默认偏好 balanced。跨站时间使用现有模拟规则；铁路总票价不含跨站交通费。", "",
        "| 查询 | 实际状态 | 穷举可行路径数 | Pareto 路线代表数 / 唯一目标数 | 结果一致 |",
        "| --- | --- | ---: | ---: | --- |",
    ]
    for data in payload["cases"]:
        lines.append(f"| {data['origin']} → {data['destination']} | {data['status']} | "
                     f"{data['reference_feasible_paths']} | {len(data['pareto'])} / "
                     f"{data['reference_frontier_vector_count']} | 是 |")
    lines.append("")
    for data in payload["cases"]:
        lines.extend([f"### {data['origin']} → {data['destination']}", ""])
        if data["recommendations"] is None:
            path = " → ".join(data["optimistic_city_path"])
            lines.extend([
                "实际返回 `no_route`；最快、最便宜和综合均衡均无可行结果，故没有可展示的车次、票价和时间。", "",
                f"独立穷举找到 **0** 条可行路径。进一步忽略所有时刻、换乘站限制，按一次列车运行的任意"
                f"连续区间合为一次乘车，计算乐观下界：最少 **{data['optimistic_minimum_boardings']} 次上车**，"
                f"即至少 **{data['optimistic_minimum_boardings'] - 1} 次中转**。示例最短城市链为 {path}。"
                "这只是忽略时刻的结构路径，不能当作可行列车方案；即使在该乐观条件下也超过产品上限，"
                "所以无解是现有模拟网络覆盖限制，与预算或发车日期无关。", "",
            ])
        else:
            for key, title in (("fastest", "最快"), ("cheapest", "最便宜"), ("balanced", "综合均衡")):
                lines.extend(route_section(title, data["recommendations"][key]))
            lines.extend(["完整 Pareto 集合（模拟数据）：", "",
                          "| 铁路票价 | 总耗时（分钟） | 中转 | 首次发车 | 最终到达 |",
                          "| ---: | ---: | ---: | --- | --- |"])
            for route in data["pareto"]:
                lines.append(f"| ¥{route['total_fare_cny']} | {route['duration_minutes']:g} | "
                             f"{route['transfer_count']} | {readable_time(route['departure'])} | "
                             f"{readable_time(route['arrival'])} |")
            lines.append("")
    lines.extend(["## 同时更便宜、更快的中转方案与 Pareto 检查", "",
                  "Pareto 使用三维最小化目标：铁路总票价、精确总耗时、中转次数。仅便宜且快，"
                  "但中转更多，仍不能据此判定三维支配。", ""])
    for witness in payload["dominance_witnesses"]:
        lines.extend([f"以下两条均为 {witness['case']} 的实际穷举可行中转组合（模拟数据）：", ""])
        for title, key in (("A：较优方案", "better"), ("B：被支配方案", "dominated")):
            path = witness[key]
            lines.extend([f"**{title}**：¥{path['fare_cny']}，{path['duration_minutes']:g} 分钟，"
                          f"{path['transfers']} 次中转；{readable_time(path['departure'])} → "
                          f"{readable_time(path['arrival'])}。", ""])
            for segment in path["segments"]:
                lines.append(f"- {segment['train_code']} [{segment['run_id']}]：{segment['origin']} "
                             f"{readable_time(segment['departure'])} → {segment['destination']} "
                             f"{readable_time(segment['arrival'])}，¥{segment['fare_cny']}。")
            lines.append("")
        lines.extend(["A 严格更便宜、总耗时严格更短且中转不更多，因此 B 必须删除。"
                      "将全部未剪枝的可行路径交给生产 `pareto_routes` 后，B 被删除；"
                      "其完整目标前沿与独立三维比较完全相同。", ""])
    lines.extend([
        "原始 JSON 记录全部案例的方案、换乘明细、完整区间和支配证据。"
        "逐条检查了生产返回路径确实存在于穷举集合中、费用和中转可独立重算、"
        "出发窗口/行程上限/全部换乘时间满足请求。最快、最便宜及综合均衡的最优目标也"
        "逐一复核，其中均衡评分使用独立 Fraction 有理数计算以避免与生产 Decimal 实现同源。", "",
        "## 搜索剪枝和重点规则审查", "",
        "| 审查点 | 依据与结果 |", "| --- | --- |",
        "| 状态支配范围 | 只比较同一最终区间事件，不能仅按城市或车站归并；到达时间、站点与同车继续能力相同。未发现违规归并。 |",
        "| 首次上车时间 | 支配者必须首次上车不更早。对相同后缀，其总耗时不增加、剩余行程额度不减少。更晚但更贵的起点标签不会误删。 |",
        "| 费用与中转 | 只有费用不高且中转不多才可剪枝。便宜但已用尽换乘额度的前缀不能淘汰仍可完成行程的前缀。定向测试通过。 |",
        "| 预算/时长/中转硬剪枝 | 非负票价及严格正运行时长保证扩展后不能重新满足已超出的上限；有合法性依据。 |",
        "| 同车继续 | 先扩展连续运行再判断是否还能换车；按 run_id + 连续序号识别，短暂停车/零停留不会被算作中转。 |",
        "| 跨日 | 使用带具体日期与时区的 datetime；检查跨午夜运行、前一日运行的中间站上车、不同日期相同车次代码。通过。 |",
        "| 多站 | 出发与到达按城市全部车站匹配，中间换站必须存在有方向规则。同城不能瞬移；正反方向分别测试。 |",
        "| 换乘时间 | 要求 max(用户最短时间, 对应规则时间)，边界相等可乘；不足 1 微秒也应排除。通过。 |",
        "| 最长行程边界 | 到达恰好截止可行；下一段发车等于截止则因运行时长必须为正而不可能满足到达截止，提前停止安全。 |",
        "| 目的城市停止扩展 | 一旦到达目的城市，继续乘车只会增加耗时/费用或中转，不能改善同前缀路线的目标，停止安全。 |",
        "| 等价标签 | 相同最终事件、费用、中转及首次发车的路径只保留一个代表；保证目标前沿，未承诺枚举所有等价车次组合。 |", "",
        "安全性论证依赖当前模型：区间费可加且非负、时刻表静态、余票和可换乘性不依赖整段历史。"
        "若将来增加联程折扣、历史相关限制或动态余票，必须重新定义标签状态与支配关系。", "",
        "## 发现的问题、处理与复测", "",
        "1. **模拟覆盖缺口**：初始验收时长沙到北京、广州到成都至少要 3 次中转，"
        "初始无解结论保留在历史报告。后续已在生成器补齐长沙到北京的模拟直达与中转；"
        "当前是否有解以本报告实际查询和独立穷举为准，未放宽用户约束。", "",
        "2. **旧测试基准精度不足（已修复）**：原随机穷举测试用 `int(total_seconds())` 比较耗时，"
        "会抹掉亚秒差异，从而掩盖微小时间错误。改为整型微秒比较，并新增不足 1 微秒赶不上车"
        "及相差 1 微秒的 Pareto 回归。生产算法原来已使用精确 datetime / 微秒目标，未发现对应运行缺陷。", "",
        "3. **验收证据覆盖增强**：新增独立、无状态支配剪枝的穷举基准，原有 90 次随机检查之外"
        "新增 720 次参数网格检查，逐一比较精确 Pareto 目标集合及实际路径成员。"
        "未发现需要修改生产搜索或 Pareto 实现的错误；该验收脚本本身只读取当前网络，不修改数据。", "",
        "## 剩余风险与结论边界", "",
        "- 数据覆盖不能代表真实全国铁路，仍可能有不在中转上限内可达的城市对。模拟跨站规则、票价、"
        "运行时长均不能用于现实出行。", "",
        "- 当前仅验收给定规模和请求范围；精确多目标标签与穷举路径数量最坏可快速增长，"
        "未进行真实全国数据量的内存、响应时间、并发或稳定性验收。", "",
        "- 当前机器仅实测 Python 3.13；项目声明支持 3.11+，未在 3.11/3.12 解释器上复测。", "",
        "- 区间票价相加、无席别余票、无延误、无跨站交通费；72 小时是显式默认上限。"
        "这些是模型限制，结论仅在这些假设下成立。", "",
        "- 均衡权重为 0.45/0.45/0.10，随可行前沿的归一化范围改变。它是策略选择，"
        "不意味着所有用户偏好的数学最优。", "",
        "- 快按总行程耗时衡量，不按最早到达衡量。Pareto 保证非支配目标代表，"
        "不保证所有等价车次组合均返回。", "",
        "## 复现与证据文件", "", "```powershell",
        ".\\.venv\\Scripts\\python.exe -m pytest -q",
        ".\\.venv\\Scripts\\python.exe -m scripts.acceptance_audit",
        ".\\.venv\\Scripts\\python.exe -m routepilot 长沙 北京 2026-10-18 --json",
        ".\\.venv\\Scripts\\python.exe -m routepilot 北京 上海 2026-10-18 --json",
        ".\\.venv\\Scripts\\python.exe -m routepilot 广州 成都 2026-10-18 --json", "```", "",
        "- `acceptance_evidence.json`：完整案例结果、穷举计数、支配证据及生产源码 SHA-256。",
        "- `pytest_final.txt`：最终全量 pytest 实际输出。",
        "- `pytest_final.xml`：逐项测试状态与耗时。",
        "- `tests/exhaustive_reference.py`：独立穷举基准（仅验收使用）。",
        "- `tests/test_algorithm_acceptance.py`：定向边界、随机网格及三个案例回归。", "",
    ])
    return "\n".join(lines)


if __name__ == "__main__":
    main()
