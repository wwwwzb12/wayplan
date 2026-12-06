"""Run the existing RoutePilot adapter without installing or changing its engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


_ROOT = Path(__file__).resolve().parents[1]
_LIVE = frozenset({"juhe", "juhe-auto"})
_PROVIDERS = _LIVE | {"mock", "transfer-demo"}
_PREFERENCES = frozenset({"fastest", "cheapest", "balanced"})
_CHINA_TZ = timezone(timedelta(hours=8))


class QueryError(ValueError):
    """A safe, user-facing validation or launch error."""


@dataclass(frozen=True)
class Query:
    origin_city: str
    destination_city: str
    departure_date: str
    budget: str = ""
    max_transfers: int = 1
    preference: str = "balanced"
    provider: str = "transfer-demo"


@dataclass(frozen=True)
class QueryResult:
    text: str
    exit_code: int


def china_today() -> date:
    return datetime.now(_CHINA_TZ).date()


def _payload(query: Query, live_confirmed: bool) -> dict[str, Any]:
    origin, destination = query.origin_city.strip(), query.destination_city.strip()
    if not origin or not destination or origin == destination:
        raise QueryError("请填写不同的出发城市和到达城市。")
    travel_day = query.departure_date.strip()
    try:
        day = date.fromisoformat(travel_day)
        if day.isoformat() != travel_day:
            raise ValueError
    except ValueError:
        raise QueryError("请按 YYYY-MM-DD 填写有效日期，例如 2026-12-01。") from None
    budget = query.budget.strip()
    if budget and not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,2})?", budget):
        raise QueryError("预算请填非负金额，最多两位小数；也可留空。")
    if type(query.max_transfers) is not int or not 0 <= query.max_transfers <= 2:
        raise QueryError("最多中转次数请选择 0、1 或 2。")
    if query.preference not in _PREFERENCES or query.provider not in _PROVIDERS:
        raise QueryError("请选择有效的查询模式和排序方式。")
    payload = {
        "origin_city": origin,
        "destination_city": destination,
        "departure_date": travel_day,
        "budget": budget or None,
        "max_transfers": query.max_transfers,
        "preference": query.preference,
        "provider": query.provider,
    }
    if query.provider in _LIVE:
        if live_confirmed is not True:
            raise QueryError("真实查询须确认本次发送给聚合数据，未联网。")
        if not 0 <= (day - china_today()).days < 15:
            raise QueryError("真实查询日期须在中国时间今天至第 14 天内，未联网。")
        payload.update(allow_live_query=True, max_api_requests=1)
    elif query.provider == "transfer-demo":
        payload.update(allow_live_query=False, max_api_requests=0)
    return payload


def _adapter_path() -> Path:
    for candidate in (
        _ROOT / "skill/routepilot/scripts/plan_route.py",
        _ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py",
    ):
        if candidate.is_file():
            return candidate
    raise QueryError("找不到路线引擎。请完整解压个人版，并从解压目录启动。")


def _child_python() -> Path:
    executable = Path(sys.executable)
    # Launch the GUI with pythonw, but use console Python with redirected pipes
    # for the engine. CREATE_NO_WINDOW below keeps that child out of the UI.
    console = executable.with_name("python.exe")
    if sys.platform == "win32" and executable.name.lower() == "pythonw.exe" and console.is_file():
        return console
    return executable


def run_query(query: Query, *, live_confirmed: bool = False, api_key: str | None = None) -> QueryResult:
    """One isolated child, one plan; never retry or fall back across data modes."""
    payload = _payload(query, live_confirmed)
    adapter = _adapter_path()
    environment = dict(os.environ)
    inherited_key = environment.pop("JUHE_API_KEY", None)
    key = ""
    if query.provider in _LIVE:
        key = (api_key or "").strip() or (inherited_key or "").strip()
        if not key or any(char in key for char in "\x00\r\n"):
            raise QueryError("真实查询需要有效的聚合 Key；请临时输入，或从设置了 JUHE_API_KEY 的环境启动。未联网。")
        environment["JUHE_API_KEY"] = key
    try:
        result = subprocess.run(
            [str(_child_python()), "-I", "-S", str(adapter), "--format", "text"],
            input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            cwd=adapter.parent,
            env=environment,
            timeout=100,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            check=False,
        )
    except subprocess.TimeoutExpired:
        detail = "真实请求若已发出，可能已计入额度；" if query.provider in _LIVE else ""
        raise QueryError(f"查询超时。{detail}未自动重试。") from None
    except OSError:
        raise QueryError("无法启动路线引擎。请确认 Python 可用且个人版已完整解压。") from None
    # Never expose stderr, subprocess exceptions, or the inherited environment.
    output = result.stdout.decode("utf-8", errors="replace").strip()
    if key:
        output = output.replace(key, "[密钥已隐藏]")
    if result.returncode not in (0, 1, 2) or not output:
        raise QueryError("路线引擎未返回可显示的结果；未自动重试或切换数据来源。")
    return QueryResult(output, result.returncode)
