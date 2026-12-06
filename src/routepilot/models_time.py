"""Fixed railway timezone, separate to avoid cycles in provenance/domain models."""

from datetime import timedelta, timezone

CHINA_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
