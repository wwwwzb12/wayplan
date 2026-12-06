"""Nonsecret configuration and environment-only credential access."""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
from urllib.parse import urlsplit

from ..ondemand import AcquisitionConfig, ProviderPolicy


ERRORS = {
    "REAL_NOT_CONFIGURED": "真实供应商配置尚未完成；未调用任何业务接口",
    "NOT_AUTHORIZED": "真实查询用途尚未获准，或授权已失效；缓存也不可作为授权替代",
    "PURPOSE_NOT_ALLOWED": "授权范围不包含本次查询、规划、缓存或展示用途",
    "SCOPE_NOT_ALLOWED": "请求或返回数据超出授权城市/日期范围",
    "MISSING_CREDENTIAL": "指定环境变量中没有有效凭据；不会从文件或请求JSON读取Key",
    "ADAPTER_NOT_READY": "尚无经确认的供应商字段映射和传输实现；未发起真实查询",
    "INVALID_STANDARD_DATA": "标准数据的日期、车站、车次、席别或金额校验失败",
    "PROVENANCE_MISMATCH": "数据来源、合成标记、授权或映射版本不一致",
    "SUPPLIER_TIMEOUT": "供应商调用超时；未使用Mock或过期数据补齐",
    "SUPPLIER_ERROR": "供应商适配失败；原始异常已隔离，未输出凭据或响应正文",
    "SECRET_IN_DATA": "返回内容包含凭据，已阻止缓存及输出",
    "DATA_EXPIRED": "来源观测或有效期已经失效；未使用失效数据或Mock补齐",
}


class RealDataError(Exception):
    """Only bounded, known messages cross the provider boundary, never raw text."""
    def __init__(self, code: str) -> None:
        self.code = code if code in ERRORS else "SUPPLIER_ERROR"
        super().__init__(ERRORS[self.code])


class SecretValue:
    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def __repr__(self) -> str:
        return "<redacted credential>"

    __str__ = __repr__

    def reveal_for_transport(self) -> str:
        """Only the future reviewed transport may use this; never log/serialize."""
        return self._value


@dataclass(frozen=True)
class EnvironmentCredential:
    variable: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", self.variable):
            raise RealDataError("REAL_NOT_CONFIGURED")

    def read(self) -> SecretValue:
        value = os.environ.get(self.variable)
        if not value or not value.strip() or value != value.strip() or any(c in value for c in "\r\n\x00"):
            raise RealDataError("MISSING_CREDENTIAL")
        return SecretValue(value)


@dataclass(frozen=True)
class RealProviderConfig:
    supplier_id: str
    api_url: str
    key_env: str
    policy: ProviderPolicy
    acquisition: AcquisitionConfig

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", self.supplier_id):
            raise RealDataError("REAL_NOT_CONFIGURED")
        try:
            url = urlsplit(self.api_url)
            if (url.scheme != "https" or not url.hostname or url.username or url.password
                    or url.query or url.fragment):
                raise ValueError
            url.port
        except ValueError:
            raise RealDataError("REAL_NOT_CONFIGURED") from None
        EnvironmentCredential(self.key_env)

    @classmethod
    def from_environment(cls) -> RealProviderConfig:
        """No real URL/quotas/TTL are invented as a default supplier contract."""
        try:
            p = "ROUTEPILOT_REAL_"
            config = cls(os.environ[p + "SUPPLIER_ID"], os.environ[p + "API_URL"],
                         os.environ[p + "KEY_ENV"],
                         ProviderPolicy(float(os.environ[p + "QPS"]), int(os.environ[p + "CONCURRENCY"]),
                                        "需经授权清单检查，不以该说明字符串认证许可"),
                         AcquisitionConfig(
                             timeout_seconds=float(os.environ[p + "TIMEOUT_SECONDS"]),
                             total_timeout_seconds=float(os.environ[p + "TOTAL_TIMEOUT_SECONDS"]),
                             concurrency=int(os.environ[p + "CONCURRENCY"]),
                             topology_ttl=int(os.environ[p + "TOPOLOGY_TTL"]),
                             timetable_ttl=int(os.environ[p + "TIMETABLE_TTL"]),
                             fare_ttl=int(os.environ[p + "FARE_TTL"]),
                             inventory_ttl=int(os.environ[p + "INVENTORY_TTL"]),
                             empty_ttl=int(os.environ[p + "EMPTY_TTL"])))
        except (KeyError, ValueError, OverflowError):
            raise RealDataError("REAL_NOT_CONFIGURED") from None
        return config
