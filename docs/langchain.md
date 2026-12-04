# Chordian Search API with LangChain

Use the `langchain-chordian-search-api` Python package to start and manage Chordian People & Companies Search workflows from LangChain. It searches the external web for people or companies; it is separate from Chordian Knowledge Memory, which searches an organization's private knowledge.

This guide covers the package's current scope: starting, checking, extending, and stopping People & Companies Search workflows. It does not expose other Chordian Search modes such as Fast Search, Deep Browser Search, or scheduled searches.

## What You Need

- Python 3.11 or newer.
- A Chordian platform API key with People & Companies Search access.
- Approval for any metered searches you run. List-building is billed per matched record; check your account's billing terms for current rates.

## Install

```sh
python -m pip install langchain-chordian-search-api
```

## Configure the API Key

The endpoint defaults to `https://api.chordian.ai`. Keep the key in an environment variable; the package sends it in the `x-api-key` header.

```sh
export CHORDIAN_SEARCH_API_ENDPOINT="https://api.chordian.ai"
read -r -s -p 'Chordian Search API key: ' CHORDIAN_SEARCH_API_KEY
export CHORDIAN_SEARCH_API_KEY
```

Do not commit the key or put it in prompts, URLs, or tool arguments. Use HTTPS for remote endpoints.

## Create the Tools

Creating the tools makes no API request. The explicit opt-in is required because search calls may be metered:

```python
from langchain_chordian_search_api import create_search_tools

tools = create_search_tools(allow_metered_calls=True)
```

Only enable this in an application whose user has reviewed and approved possible charges. A search target is required and capped at 500 by this integration.

## Start a Company Search

The following example makes a real, potentially billable API request when run. It starts a company list and returns an asynchronous `thread_id`:

```python
import asyncio
import json
from langchain_chordian_search_api import create_search_tools

async def main():
    tools = create_search_tools(allow_metered_calls=True)
    start = next(tool for tool in tools if tool.name == "chordian_search_start")
    result = json.loads(await start.ainvoke({
        "search_type": "company",
        "prompt": "Find Series B SaaS companies in the US",
        "search_mode": "fast",
        "total_target": 25,
    }))
    thread_id = result["thread_id"]
    print(result)

asyncio.run(main())
```

Use `search_type="people"` to build a people list. `search_mode` accepts `"fast"` or `"deep"`.

## Check Progress and Results

Searches are asynchronous. Within the same async function, pass the returned `thread_id` to the status tool when you need progress or results:

```python
status = next(tool for tool in tools if tool.name == "chordian_search_status")
result = await status.ainvoke({
    "search_type": "company",
    "thread_id": thread_id,
})
print(result)
```

The package does not poll in the background or retry requests automatically. Check status only when useful for your workflow. Status calls may be metered under some account plans.

## Continue or Stop a Search

Continuing raises the result target and may incur additional charges. Get user approval before continuing:

```python
continue_search = next(tool for tool in tools if tool.name == "chordian_search_continue")
result = await continue_search.ainvoke({
    "search_type": "company",
    "thread_id": thread_id,
    "total_target": 40,
})
```

To cancel an in-flight workflow:

```python
stop = next(tool for tool in tools if tool.name == "chordian_search_stop")
result = await stop.ainvoke({
    "search_type": "company",
    "thread_id": thread_id,
})
```

## Available Tools

- `chordian_search_start`: start company or people list-building; requires a target from 1 to 500.
- `chordian_search_status`: read status and results for a `thread_id`.
- `chordian_search_continue`: raise the target; company searches can also accept additional criteria.
- `chordian_search_stop`: cancel an in-flight workflow.

Each tool supports synchronous and asynchronous LangChain invocation. Start and continue requests are not automatically retried, to avoid duplicate metered operations.

## Links

- [Chordian Search API overview](https://docs.chordian.ai/search-api)
- [Getting started](https://docs.chordian.ai/search-api/getting-started)
- [Company search API reference](https://docs.chordian.ai/search-api/reference/people-and-company-engine-enrichment/startCompanySearch)
- [LangChain package on PyPI](https://pypi.org/project/langchain-chordian-search-api/)
- [Source repository](https://github.com/SitaChopra/langchain-chordian-search-api)
