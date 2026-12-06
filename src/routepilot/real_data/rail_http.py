"""Small injectable HTTPS form transport: verified TLS, no redirects/retries/logs."""

from __future__ import annotations

import asyncio
from decimal import Decimal
import http.client
import json
import ssl
import threading
import time
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit

from .config import EnvironmentCredential, RealDataError
from .contracts import DataNature
from .single_interval import RailQueryError


class FormTransport(Protocol):
    nature: DataNature
    is_replay: bool

    async def post_form(self, endpoint: str, parameters: dict[str, str], credential: EnvironmentCredential,
                        timeout: float) -> dict[str, Any]: ...


_GATE = threading.Lock()
_LAST_REQUEST = 0.0


def strict_json(body: str) -> dict[str, Any]:
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError
            result[k] = v
        return result
    def invalid(_):
        raise ValueError
    try:
        result = json.loads(body, parse_float=Decimal, parse_constant=invalid, object_pairs_hook=unique)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise RailQueryError("INVALID_RESPONSE") from None


class HttpsFormTransport:
    nature = DataNature.REAL_OBSERVED
    is_replay = False
    max_response_bytes = 2_000_000

    async def post_form(self, endpoint: str, parameters: dict[str, str], credential: EnvironmentCredential,
                        timeout: float) -> dict[str, Any]:
        return await asyncio.to_thread(self._send, endpoint, parameters, credential, timeout)

    def _send(self, endpoint: str, parameters: dict[str, str], credential: EnvironmentCredential,
              timeout: float) -> dict[str, Any]:
        global _LAST_REQUEST
        url = urlsplit(endpoint)
        if url.scheme != "https" or not url.hostname or url.query or url.fragment or url.username or url.password:
            raise RailQueryError("HTTP_ERROR")
        try:
            secret = credential.read().reveal_for_transport()
        except RealDataError:
            raise RailQueryError("MISSING_CREDENTIAL") from None
        # Serialize while holding a process-wide gate: never concurrent, <=0.5 QPS.
        # Other processes/account use require a future shared quota coordinator.
        if not _GATE.acquire(timeout=timeout):
            raise RailQueryError("SUPPLIER_TIMEOUT")
        connection = None
        try:
            started = time.monotonic()
            delay = max(0.0, 2.0 - (started - _LAST_REQUEST))
            if delay >= timeout:
                raise RailQueryError("SUPPLIER_TIMEOUT")
            if delay:
                time.sleep(delay)
            deadline = started + timeout
            connection = http.client.HTTPSConnection(url.hostname, url.port or 443,
                timeout=max(.001, deadline - time.monotonic()), context=ssl.create_default_context())
            connection.set_debuglevel(0)
            body = urlencode({**parameters, "key": secret}).encode("utf-8")
            _LAST_REQUEST = time.monotonic()
            connection.request("POST", url.path or "/", body=body,
                headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8", "Accept": "application/json"})
            if connection.sock:
                connection.sock.settimeout(max(.001, deadline - time.monotonic()))
            response = connection.getresponse()
            if response.status != 200:
                raise RailQueryError("SUPPLIER_RATE_LIMITED" if response.status == 429 else "HTTP_ERROR")
            chunks, size = [], 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if connection.sock:
                    connection.sock.settimeout(remaining)
                chunk = response.read1(min(65536, self.max_response_bytes + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > self.max_response_bytes:
                    raise RailQueryError("INVALID_RESPONSE")
            text = b"".join(chunks).decode("utf-8-sig")
            if secret in text:
                raise RailQueryError("SECRET_IN_DATA")
            return strict_json(text)
        except RailQueryError:
            raise
        except TimeoutError:
            raise RailQueryError("SUPPLIER_TIMEOUT") from None
        except Exception:
            raise RailQueryError("HTTP_ERROR") from None
        finally:
            if connection is not None:
                connection.close()
            _GATE.release()
