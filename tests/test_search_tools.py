import asyncio
import json
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn

from langchain_chordian_search_api import ConfigurationError, create_search_tools

TEST_KEY = "test-only-not-a-live-credential"


@contextmanager
def serve(app):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="critical", access_log=False, lifespan="on")
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("Local test server did not start")
            time.sleep(0.01)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def fake_search_api(records):
    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        raw = b""
        while True:
            event = await receive()
            raw += event.get("body", b"")
            if not event.get("more_body", False):
                break
        headers = dict(scope["headers"])
        request = {
            "method": scope["method"],
            "path": scope["path"],
            "headers": headers,
            "json": json.loads(raw) if raw else None,
        }
        records.append(request)
        if headers.get(b"x-api-key") != TEST_KEY.encode():
            status, result = 401, {"error": "unauthorized"}
        elif scope["path"].endswith("/start"):
            status, result = (
                200,
                {
                    "success": True,
                    "thread_id": "thread-123",
                    "status": "processing",
                },
            )
        elif "/status/" in scope["path"]:
            status, result = (
                200,
                {
                    "status": "complete",
                    "rows": [{"name": "Example"}],
                },
            )
        elif "/continue" in scope["path"]:
            status, result = 200, {"success": True, "status": "processing"}
        elif "/stop/" in scope["path"]:
            status, result = 200, {"success": True, "status": "stopped"}
        else:
            status, result = 404, {"error": "not found"}
        body = json.dumps(result).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})

    return app


@pytest.fixture
def local_search_api():
    records = []
    with serve(fake_search_api(records)) as endpoint:
        yield endpoint, records


def search_tools(endpoint, **kwargs):
    return create_search_tools(
        endpoint=endpoint,
        api_key=TEST_KEY,
        allow_metered_calls=True,
        **kwargs,
    )


def tool_by_name(endpoint, name, **kwargs):
    return next(tool for tool in search_tools(endpoint, **kwargs) if tool.name == name)


def test_requires_explicit_billing_opt_in(monkeypatch):
    monkeypatch.delenv("CHORDIAN_SEARCH_API_KEY", raising=False)
    with pytest.raises(ConfigurationError, match="allow_metered_calls=True"):
        create_search_tools()


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://remote.example",
        "https://user:password@api.example",
        "https://api.example:99999",
        "https://api.example/path",
        "https://api.example?key=value",
        "https://api.example/#fragment",
        "file:///tmp/api",
        "https:///missing-host",
    ],
)
def test_rejects_unsafe_endpoints(endpoint):
    with pytest.raises(ConfigurationError):
        create_search_tools(
            endpoint=endpoint,
            api_key=TEST_KEY,
            allow_metered_calls=True,
        )


def test_rejects_invalid_key_and_redacts_configuration(monkeypatch):
    monkeypatch.setenv("CHORDIAN_SEARCH_API_ENDPOINT", "https://api.chordian.ai")
    for invalid_key in ("bad\nkey", "bad\rkey", "nön-ascii"):
        monkeypatch.setenv("CHORDIAN_SEARCH_API_KEY", invalid_key)
        with pytest.raises(ConfigurationError) as exc_info:
            create_search_tools(allow_metered_calls=True)
        assert invalid_key not in str(exc_info.value)
        assert invalid_key not in repr(exc_info.value)

    tools = create_search_tools(
        endpoint="https://api.chordian.ai",
        api_key=TEST_KEY,
        allow_metered_calls=True,
    )
    assert [tool.name for tool in tools] == [
        "chordian_search_start",
        "chordian_search_status",
        "chordian_search_continue",
        "chordian_search_stop",
    ]
    assert TEST_KEY not in repr(tools)


def test_company_start_uses_documented_route_and_payload(local_search_api):
    endpoint, records = local_search_api
    start = tool_by_name(endpoint, "chordian_search_start")
    result = json.loads(
        start.invoke(
            {
                "search_type": "company",
                "prompt": "Find Series B SaaS companies in the US",
                "search_mode": "fast",
                "total_target": 25,
                "list_name": "Test prospects",
                "list_description": "Test-only list",
                "entity_type": "company",
                "service_id": "svc-test",
            }
        )
    )

    assert result["thread_id"] == "thread-123"
    request = records[0]
    assert request["method"] == "POST"
    assert request["path"] == "/api/v1/search/workflow/start"
    assert request["headers"][b"x-api-key"] == TEST_KEY.encode()
    assert request["json"] == {
        "prompt": "Find Series B SaaS companies in the US",
        "search_mode": "fast",
        "total_target": 25,
        "list_name": "Test prospects",
        "list_description": "Test-only list",
        "type": "company",
        "serviceId": "svc-test",
    }


def test_async_people_start_uses_people_route(local_search_api):
    endpoint, records = local_search_api
    start = tool_by_name(endpoint, "chordian_search_start")
    result = asyncio.run(
        start.ainvoke(
            {
                "search_type": "people",
                "prompt": "Find engineering leaders",
                "total_target": 10,
                "search_mode": "deep",
            }
        )
    )

    assert json.loads(result)["status"] == "processing"
    assert records[0]["path"] == "/api/v1/search/workflow/people/start"
    assert records[0]["json"] == {
        "prompt": "Find engineering leaders",
        "total_target": 10,
        "search_mode": "deep",
    }


def test_status_continue_and_stop_routes(local_search_api):
    endpoint, records = local_search_api
    status = tool_by_name(endpoint, "chordian_search_status")
    continue_tool = tool_by_name(endpoint, "chordian_search_continue")
    stop = tool_by_name(endpoint, "chordian_search_stop")

    status.invoke({"search_type": "people", "thread_id": "thread-123"})
    continue_tool.invoke(
        {
            "search_type": "company",
            "thread_id": "thread-123",
            "total_target": 40,
            "additional_criteria": [{"field": "country", "value": "US"}],
        }
    )
    stop.invoke({"search_type": "company", "thread_id": "thread-123"})

    assert [(r["method"], r["path"]) for r in records] == [
        ("GET", "/api/v1/search/workflow/people/status/thread-123"),
        ("POST", "/api/v1/search/workflow/continue"),
        ("POST", "/api/v1/search/workflow/stop/thread-123"),
    ]
    assert records[1]["json"] == {
        "thread_id": "thread-123",
        "total_target": 40,
        "additional_criteria": [{"field": "country", "value": "US"}],
    }


def test_people_continue_rejects_company_only_criteria(local_search_api):
    endpoint, records = local_search_api
    continue_tool = tool_by_name(endpoint, "chordian_search_continue")
    with pytest.raises(ValueError, match="only for company"):
        continue_tool.invoke(
            {
                "search_type": "people",
                "thread_id": "thread-123",
                "total_target": 20,
                "additional_criteria": [{"field": "country", "value": "US"}],
            }
        )
    assert records == []


def test_redirect_does_not_forward_api_key():
    received = []

    async def destination(scope, receive, send):
        if scope["type"] != "http":
            return
        received.append(dict(scope["headers"]).get(b"x-api-key"))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    with serve(destination) as destination_url:

        async def redirect(scope, receive, send):
            if scope["type"] != "http":
                return
            await receive()
            await send(
                {
                    "type": "http.response.start",
                    "status": 307,
                    "headers": [(b"location", destination_url.encode())],
                }
            )
            await send({"type": "http.response.body", "body": b""})

        with serve(redirect) as endpoint:
            start = tool_by_name(endpoint, "chordian_search_start")
            with pytest.raises(httpx.HTTPStatusError):
                start.invoke(
                    {
                        "search_type": "company",
                        "prompt": "test",
                        "total_target": 1,
                    }
                )

    assert received == []
