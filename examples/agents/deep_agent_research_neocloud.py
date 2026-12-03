"""Deep agent — research a market and write a report for an investment banker.

The lead agent gets two sentences of instructions, a web search tool and one
sub-agent that profiles a company. The harness supplies the rest: a plan, a
file workspace shared with the sub-agents, and the rule that long material
goes to files. A fetched page is kept as a file and the model gets the first
part of it; the lead never holds a page in its context.

Requirements:
    - Conductor server with LLM support
    - conductor.file-storage.enabled=true on the server, and its GET /api/files listing
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-4o-mini as environment variable
    - TAVILY_API_KEY as environment variable (https://tavily.com, the free tier is enough)

MAX_COMPANIES bounds the run; a full "find all" run takes a long time.

Every search and fetch is cached under workspace/search-cache so a rerun does
not spend API credits again. RESEARCH_OFFLINE=1 serves everything from the
cache: a query that was never run is answered from the cached results instead.
"""

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from conductor.ai.agents import Agent, AgentRuntime, EventType, tool
from conductor.ai.agents import deep_files
from conductor.ai.agents.deep import deep_agent, export_run, list_run_files, read_run_file
from conductor.ai.agents.tool import ToolContext
from settings import settings

MAX_COMPANIES = 5

TASK = (
    "Find all the neocloud companies and prepare a detailed report for an "
    "investment banker."
)

PREVIEW_CHARS = 4000

CACHE_DIR = Path(__file__).parent / "workspace" / "search-cache"
OFFLINE = os.environ.get("RESEARCH_OFFLINE") == "1"


def _tavily(endpoint: str, body: dict) -> dict:
    key = os.environ.get("TAVILY_API_KEY")
    if not key:
        raise RuntimeError("TAVILY_API_KEY is not set")
    req = urllib.request.Request(
        f"https://api.tavily.com/{endpoint}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"tavily {endpoint} failed: {e.code} {e.read()[:300]!r}") from e


def _cached(kind: str, key: str, fetch) -> dict | None:
    path = CACHE_DIR / kind / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")
    if path.exists():
        return json.loads(path.read_text())
    if OFFLINE:
        return None
    data = fetch()
    if "error" not in data:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
    return data


def _search_live(query: str) -> list:
    data = _tavily("search", {"query": query, "max_results": 10, "search_depth": "basic"})
    return [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "published": r.get("published_date"),
            "snippet": (r.get("content") or "")[:300],
        }
        for r in data.get("results", [])
    ]


def _search_cache(query: str) -> list:
    """Rank every cached result by how many words of the query it contains."""
    words = set(query.lower().split())
    seen, scored = set(), []
    for f in (CACHE_DIR / "search").glob("*.json"):
        for r in json.loads(f.read_text()).get("results", []):
            if r["url"] in seen:
                continue
            seen.add(r["url"])
            hits = sum(w in (r["title"] + " " + r["snippet"]).lower() for w in words)
            if hits:
                scored.append((hits, r))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored]


@tool
def web_search(query: str, max_results: int = 5) -> dict:
    """Search the web. Returns the title, URL and a snippet of each result.

    Args:
        query: What to search for.
        max_results: How many results to return, 1 to 10.
    """
    key = " ".join(query.lower().split())
    data = _cached("search", key, lambda: {"results": _search_live(query)})
    results = data["results"] if data else _search_cache(query)
    return {"results": results[: max(1, min(max_results, 10))]}


def _fetch_live(url: str) -> dict:
    data = _tavily("extract", {"urls": [url], "format": "markdown"})
    if not data.get("results"):
        failed = data.get("failed_results") or [{}]
        return {"error": f"could not fetch {url}: {failed[0].get('error', 'unknown error')}"}
    return {"text": data["results"][0].get("raw_content") or ""}


@tool
def web_fetch(url: str, context: ToolContext = None) -> dict:
    """Fetch a web page as text.

    Args:
        url: The page to fetch.
    """
    data = _cached("fetch", url, lambda: _fetch_live(url))
    if data is None:
        return {"error": f"could not fetch {url}: offline and not cached"}
    if "error" in data:
        return data
    text = data["text"]
    host = urllib.parse.urlparse(url).netloc.replace("www.", "")
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    path = deep_files.resolve(context, f"sources/{host}-{digest}.md")
    deep_files.backend().write(context, path, f"# {url}\n\n{text}".encode("utf-8"))
    return {
        "path": "/" + path,
        "chars": len(text),
        "preview": text[:PREVIEW_CHARS],
        "truncated": len(text) > PREVIEW_CHARS,
    }


company_profiler = Agent(
    name="company_profiler",
    model=settings.llm_model,
    instructions=(
        "You research one company for an investment banker. Write what you find "
        "to profile.md, with the source URL for every fact."
    ),
    tools=[web_search, web_fetch],
    metadata={"description": "Researches one company and writes a sourced profile."},
)

agent = deep_agent(
    name="research_lead",
    model=settings.llm_model,
    instructions=(
        "You are a research analyst. First build the full list of companies with "
        "web_search and save it to candidates.md. Then use company_profiler for the "
        f"{MAX_COMPANIES} most important ones. Write the report to report.md with sources."
    ),
    tools=[web_search],
    subagents=[company_profiler],
    max_turns=80,
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        handle = runtime.start(agent, TASK)
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.TOOL_CALL:
                print(f"  [tool_call] {event.tool_name}({str(event.args)[:100]})")
            elif event.type == EventType.TOOL_RESULT:
                print(f"  [tool_result] {event.tool_name} -> {str(event.result)[:160]}")
            elif event.type == EventType.DONE:
                print(f"\nDone: {event.output}")

        print("\nWorkspace files:")
        for path, entry in list_run_files(handle.execution_id).items():
            print(f"  /{path}  {entry.size} bytes  written by {entry.owner[:8]}")

        out = Path("workspace") / f"research-{handle.execution_id}"
        export_run(handle.execution_id, out)
        print(f"\nExported the workspace to {out.resolve()}")
        try:
            print("--- /report.md ---")
            print(read_run_file(handle.execution_id, "/report.md"))
        except FileNotFoundError:
            print("(no report.md)")
