"""Reproducible offline demos through the actual Skill adapter; never HTTP."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def run_demos(day: date, case: str = "all") -> dict:
    from routepilot.models import CHINA_TZ
    from routepilot.presentation import render_text

    adapter = runpy.run_path(str(ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py"))
    cases = {"direct": ("700.00", 0, "fastest"), "transfer": ("500.00", 1, "fastest"),
             "two-transfers": ("500.00", 2, "cheapest"), "alternatives": ("500.00", 0, "fastest")}
    if case != "all" and case not in cases:
        raise ValueError("未知演示案例")
    results = []

    def forbidden(*args, **kwargs):
        raise RuntimeError("离线演示禁止外部网络请求")

    checked_at = datetime.now(CHINA_TZ)
    for name, (budget, transfers, preference) in cases.items():
        if case not in ("all", name):
            continue
        payload = {"provider": "transfer-demo", "origin_city": "长沙", "destination_city": "北京",
            "departure_date": day.isoformat(), "budget": budget, "max_transfers": transfers,
            "preference": preference, "max_api_requests": 0, "alternative_budget_ceiling": "1000.00",
            "alternative_max_transfers": 2}
        with patch("socket.create_connection", forbidden), patch("socket.getaddrinfo", forbidden):
            output = adapter["handle_request"](payload, root=ROOT)
        expected = "no_route" if name == "alternatives" else "found"
        if (output["status"] != expected or not output["data_source"]["is_simulated"]
                or output["supplier_call"]["external_calls_attempted"] != 0):
            raise RuntimeError("离线演示验收失败；未声称成功或生成额外车次")
        results.append({"case": name, "exit_code": 1 if name == "alternatives" else 0,
                        "output": output, "text": render_text(output, queried_at=checked_at)})
    return {"schema_version": 1, "departure_date": day.isoformat(), "data_nature": "SYNTHETIC",
            "external_calls_attempted": 0, "cases": results}


def main(argv: list[str] | None = None) -> int:
    from routepilot.models import CHINA_TZ

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="RoutePilot零HTTP演示；全部为模拟数据，不代表真实车次/票价")
    parser.add_argument("--date", type=date.fromisoformat,
                        default=datetime.now(CHINA_TZ).date() + timedelta(days=1), help="合成上车日，默认中国本地明天")
    parser.add_argument("--case", choices=("all", "direct", "transfer", "two-transfers", "alternatives"), default="all")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--output-dir", type=Path, help="可选保存本次合成JSON/中文证据；不保存真实响应")
    args = parser.parse_args(argv)
    result = run_demos(args.date, args.case)
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for item in result["cases"]:
            (args.output_dir / f"{item['case']}.json").write_text(
                json.dumps(item["output"], ensure_ascii=False, indent=2), encoding="utf-8")
            (args.output_dir / f"{item['case']}.txt").write_text(item["text"], encoding="utf-8")
        (args.output_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False))
    else:
        print("模拟数据，仅用于测试，不代表真实铁路车次及票价。全部案例真实HTTP为0。")
        for item in result["cases"]:
            print(f"\n===== {item['case']}（原查询退出码语义 {item['exit_code']}）=====\n{item['text']}")
    # This is a rehearsal check, not the original query. Expected no_route is a
    # successful demo; the embedded exit_code still preserves Skill semantics.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
