"""LangChain tools for Chordian's metered People & Companies Search API."""

from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

__all__ = ["ConfigurationError", "create_search_tools"]

SearchType = Literal["company", "people"]


class ConfigurationError(ValueError):
    """Raised when Search API configuration is missing or invalid."""


@dataclass(frozen=True)
class _Settings:
    endpoint: str = field(repr=False)
    api_key: str = field(repr=False)
    timeout: float = 60.0

    def __post_init__(self) -> None:
        endpoint = self.endpoint.strip()
        api_key = self.api_key.strip()
        if not endpoint or not api_key:
            raise ConfigurationError(
                "Set CHORDIAN_SEARCH_API_KEY and, if needed, CHORDIAN_SEARCH_API_ENDPOINT."
            )
        if any(
            char.isspace() or ord(char) < 32 or ord(char) == 127 for char in endpoint
        ):
            raise ConfigurationError(
                "CHORDIAN_SEARCH_API_ENDPOINT contains invalid whitespace."
            )
        try:
            parsed = urlsplit(endpoint)
            hostname = parsed.hostname
            _ = parsed.port
        except ValueError:
            raise ConfigurationError(
                "CHORDIAN_SEARCH_API_ENDPOINT is not a valid URL."
            ) from None
        if (
            parsed.scheme not in {"http", "https"}
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ConfigurationError(
                "CHORDIAN_SEARCH_API_ENDPOINT must be an HTTP(S) origin without credentials, path, query, or fragment."
            )
        if parsed.scheme == "http":
            try:
                loopback = ipaddress.ip_address(hostname).is_loopback
            except ValueError:
                loopback = hostname.lower() == "localhost"
            if not loopback:
                raise ConfigurationError(
                    "Use HTTPS for remote Search API endpoints; HTTP is allowed only for loopback tests."
                )
        if not api_key.isascii() or any(
            ord(char) < 32 or ord(char) == 127 for char in api_key
        ):
            raise ConfigurationError("CHORDIAN_SEARCH_API_KEY has invalid characters.")
        if self.timeout <= 0:
            raise ConfigurationError("timeout must be greater than zero.")
        object.__setattr__(self, "endpoint", endpoint.rstrip("/"))
        object.__setattr__(self, "api_key", api_key)


class _StartArgs(BaseModel):
    search_type: SearchType = Field(
        description="Whether to build a company or people list."
    )
    prompt: str = Field(min_length=1, max_length=12000)
    total_target: int = Field(
        ge=1,
        le=500,
        description="Required result target (maximum 500). Search is metered; review billing first.",
    )
    search_mode: Literal["fast", "deep"] = "fast"
    list_name: str | None = None
    list_description: str | None = None
    entity_type: str | None = Field(
        default=None,
        description="Optional Search API type field, forwarded as type.",
    )
    service_id: str | None = Field(
        default=None,
        description="Optional credit-chart service ID, forwarded as serviceId.",
    )


class _StatusArgs(BaseModel):
    search_type: SearchType
    thread_id: str = Field(min_length=1, max_length=255)


class _ContinueArgs(BaseModel):
    search_type: SearchType
    thread_id: str = Field(min_length=1, max_length=255)
    total_target: int = Field(
        ge=1,
        le=500,
        description="New result target (maximum 500). Extending a search may incur more charges.",
    )
    additional_criteria: list[dict[str, Any]] | None = Field(
        default=None,
        max_length=50,
        description="Optional company-search criteria; not supported for people searches.",
    )


class _StopArgs(BaseModel):
    search_type: SearchType
    thread_id: str = Field(min_length=1, max_length=255)


def _path(search_type: SearchType, action: str, thread_id: str | None = None) -> str:
    base = "/api/v1/search/workflow"
    prefix = "" if search_type == "company" else "/people"
    if action == "start":
        return f"{base}{prefix}/start"
    if action == "continue":
        return f"{base}{prefix}/continue"
    if action == "status":
        return f"{base}{prefix}/status/{quote(thread_id or '', safe='')}"
    if action == "stop":
        return f"{base}{prefix}/stop/{quote(thread_id or '', safe='')}"
    raise ValueError("Unsupported Search API action.")


def _request_json(
    settings: _Settings,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with httpx.Client(
        base_url=settings.endpoint,
        headers={"x-api-key": settings.api_key, "accept": "application/json"},
        timeout=httpx.Timeout(settings.timeout, connect=5.0),
        follow_redirects=False,
    ) as client:
        response = client.request(method, path, json=payload)
        response.raise_for_status()
        result = response.json()
    if not isinstance(result, dict):
        raise TypeError("Chordian Search API returned a non-object JSON response.")
    return result


async def _arequest_json(
    settings: _Settings,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    async with httpx.AsyncClient(
        base_url=settings.endpoint,
        headers={"x-api-key": settings.api_key, "accept": "application/json"},
        timeout=httpx.Timeout(settings.timeout, connect=5.0),
        follow_redirects=False,
    ) as client:
        response = await client.request(method, path, json=payload)
        response.raise_for_status()
        result = response.json()
    if not isinstance(result, dict):
        raise TypeError("Chordian Search API returned a non-object JSON response.")
    return result


def _json_result(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False)


def create_search_tools(
    *,
    endpoint: str | None = None,
    api_key: str | None = None,
    allow_metered_calls: bool = False,
    timeout: float = 60.0,
) -> list[StructuredTool]:
    """Create company and people search tools for LangChain.

    Search API calls may be metered. Set ``allow_metered_calls=True`` in
    application configuration only after reviewing Chordian's billing terms.
    The factory performs no network requests. Search results are asynchronous;
    tools return the API response and do not poll or retry automatically.
    """
    if allow_metered_calls is not True:
        raise ConfigurationError(
            "Search API calls may be metered. Review billing and explicitly set allow_metered_calls=True."
        )

    settings = _Settings(
        endpoint=(
            os.environ.get("CHORDIAN_SEARCH_API_ENDPOINT", "https://api.chordian.ai")
            if endpoint is None
            else endpoint
        ),
        api_key=(
            os.environ.get("CHORDIAN_SEARCH_API_KEY", "")
            if api_key is None
            else api_key
        ),
        timeout=timeout,
    )

    def start_search(
        search_type: SearchType,
        prompt: str,
        total_target: int,
        search_mode: Literal["fast", "deep"] = "fast",
        list_name: str | None = None,
        list_description: str | None = None,
        entity_type: str | None = None,
        service_id: str | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "prompt": prompt,
            "total_target": total_target,
            "search_mode": search_mode,
        }
        for key, value in (
            ("list_name", list_name),
            ("list_description", list_description),
            ("type", entity_type),
            ("serviceId", service_id),
        ):
            if value is not None:
                payload[key] = value
        result = _request_json(settings, "POST", _path(search_type, "start"), payload)
        return _json_result(result)

    async def astart_search(
        search_type: SearchType,
        prompt: str,
        total_target: int,
        search_mode: Literal["fast", "deep"] = "fast",
        list_name: str | None = None,
        list_description: str | None = None,
        entity_type: str | None = None,
        service_id: str | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "prompt": prompt,
            "total_target": total_target,
            "search_mode": search_mode,
        }
        for key, value in (
            ("list_name", list_name),
            ("list_description", list_description),
            ("type", entity_type),
            ("serviceId", service_id),
        ):
            if value is not None:
                payload[key] = value
        result = await _arequest_json(
            settings, "POST", _path(search_type, "start"), payload
        )
        return _json_result(result)

    def get_search_status(search_type: SearchType, thread_id: str) -> str:
        result = _request_json(settings, "GET", _path(search_type, "status", thread_id))
        return _json_result(result)

    async def aget_search_status(search_type: SearchType, thread_id: str) -> str:
        result = await _arequest_json(
            settings, "GET", _path(search_type, "status", thread_id)
        )
        return _json_result(result)

    def continue_search(
        search_type: SearchType,
        thread_id: str,
        total_target: int,
        additional_criteria: list[dict[str, Any]] | None = None,
    ) -> str:
        if search_type == "people" and additional_criteria is not None:
            raise ValueError(
                "additional_criteria is supported only for company searches."
            )
        payload: dict[str, Any] = {"thread_id": thread_id, "total_target": total_target}
        if search_type == "company" and additional_criteria is not None:
            payload["additional_criteria"] = additional_criteria
        result = _request_json(
            settings, "POST", _path(search_type, "continue"), payload
        )
        return _json_result(result)

    async def acontinue_search(
        search_type: SearchType,
        thread_id: str,
        total_target: int,
        additional_criteria: list[dict[str, Any]] | None = None,
    ) -> str:
        if search_type == "people" and additional_criteria is not None:
            raise ValueError(
                "additional_criteria is supported only for company searches."
            )
        payload: dict[str, Any] = {"thread_id": thread_id, "total_target": total_target}
        if search_type == "company" and additional_criteria is not None:
            payload["additional_criteria"] = additional_criteria
        result = await _arequest_json(
            settings, "POST", _path(search_type, "continue"), payload
        )
        return _json_result(result)

    def stop_search(search_type: SearchType, thread_id: str) -> str:
        result = _request_json(settings, "POST", _path(search_type, "stop", thread_id))
        return _json_result(result)

    async def astop_search(search_type: SearchType, thread_id: str) -> str:
        result = await _arequest_json(
            settings, "POST", _path(search_type, "stop", thread_id)
        )
        return _json_result(result)

    return [
        StructuredTool.from_function(
            func=start_search,
            coroutine=astart_search,
            name="chordian_search_start",
            description=(
                "Start a metered Chordian company or people search. Company and people list building is billed per matched record. "
                "Requires an explicit result target (maximum 500); do not invoke without user approval for the potential charge. Returns a thread_id."
            ),
            args_schema=_StartArgs,
        ),
        StructuredTool.from_function(
            func=get_search_status,
            coroutine=aget_search_status,
            name="chordian_search_status",
            description=(
                "Read status and results for a Chordian company or people search thread. "
                "Calls may be metered under the account plan; poll only when needed."
            ),
            args_schema=_StatusArgs,
        ),
        StructuredTool.from_function(
            func=continue_search,
            coroutine=acontinue_search,
            name="chordian_search_continue",
            description=(
                "Extend a Chordian search to a higher result target. This may incur additional charges; "
                "do not invoke without user approval."
            ),
            args_schema=_ContinueArgs,
        ),
        StructuredTool.from_function(
            func=stop_search,
            coroutine=astop_search,
            name="chordian_search_stop",
            description=(
                "Cancel an in-flight Chordian company or people search. API calls may be metered under the account plan."
            ),
            args_schema=_StopArgs,
        ),
    ]
