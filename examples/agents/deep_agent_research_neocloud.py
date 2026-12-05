"""Deep agent — research a market and write a report for an investment banker.

The lead agent gets two sentences of instructions, a web search tool and one
sub-agent that profiles a company. The harness supplies the rest: a plan, a
file workspace shared with the sub-agents, and the rule that long material
goes to files. A fetched page is kept as a file and the model gets the first
part of it; the lead never holds a page in its context.

No third-party search API: web_search asks an OpenAI model that has the
built-in web_search tool, and web_fetch downloads the page itself.

Requirements:
    - Conductor server with LLM support
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - OPENAI_API_KEY as environment variable; SEARCH_MODEL picks the model that
      runs the searches (default gpt-6-luna)
    - FETCH_USER_AGENT, optional: sites such as sec.gov refuse a page unless the
      user agent names who is asking (their policy wants a name and a contact)

MAX_COMPANIES bounds the run; a full "find all" run takes a long time.

Each tool worker runs WORKER_THREADS threads, so parallel searches from the
sub-agents do not queue behind one slow call. A search call gives up after
SEARCH_TIMEOUT_SECONDS.

Every search and fetch is cached under workspace/search-cache so a rerun
does not spend credits again. RESEARCH_OFFLINE=1 serves everything from the
cache: a query that was never run is answered from the cached results instead.
"""

import dataclasses
import hashlib
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from openai import OpenAI

from conductor.ai.agents import Agent, AgentConfig, AgentRuntime, EventType, tool
from conductor.ai.agents import deep_files
from conductor.ai.agents.deep import deep_agent, export_run, list_run_files, read_run_file
from conductor.ai.agents.tool import ToolContext
from settings import settings

MAX_COMPANIES = 5
WORKER_THREADS = 10
SEARCH_TIMEOUT_SECONDS = 120

TASK = (
    "Find all the neocloud companies and prepare a detailed report for an "
    "investment banker."
)

PREVIEW_CHARS = 4000
MAX_PAGE_BYTES = 30_000_000  # SEC filings such as an S-1 run to tens of MB

CACHE_DIR = Path(__file__).parent / "workspace" / "search-cache"
SEARCH_MODEL = os.environ.get("SEARCH_MODEL", "gpt-6-luna")
USER_AGENT = os.environ.get("FETCH_USER_AGENT", "Mozilla/5.0 (research agent)")
OFFLINE = os.environ.get("RESEARCH_OFFLINE") == "1"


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
    """One Responses API call with the built-in web_search tool."""
    prompt = (
        f"Search the web for: {query}\n"
        "Return up to 10 results as a JSON array and nothing else. Each item has "
        '"title", "url", "published" (YYYY-MM-DD or null) and "snippet" (one or two '
        "sentences from the page that answer the query)."
    )
    response = OpenAI(timeout=SEARCH_TIMEOUT_SECONDS, max_retries=2).responses.create(
        model=SEARCH_MODEL, tools=[{"type": "web_search"}], input=prompt
    )
    results, annotations = [], []
    for item in response.output:
        if item.type != "message":
            continue
        for part in item.content:
            text = getattr(part, "text", "") or ""
            annotations += getattr(part, "annotations", None) or []
            match = re.search(r"\[.*\]", text, re.S)
            if match:
                try:
                    results = json.loads(match.group(0))
                except json.JSONDecodeError:
                    results = []
    if not results:
        results = [{"title": a.title, "url": a.url, "published": None, "snippet": ""}
                   for a in annotations if getattr(a, "type", "") == "url_citation"]
    seen, clean = set(), []
    for r in results:
        url = re.sub(r"[?&]utm_source=openai$", "", str(r.get("url") or ""))
        if not url or url in seen:
            continue
        seen.add(url)
        clean.append({
            "title": str(r.get("title") or ""),
            "url": url,
            "published": r.get("published"),
            "snippet": str(r.get("snippet") or "")[:300],
        })
    return clean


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


class _Text(HTMLParser):
    """Collects the visible text of a page, one block per line."""

    SKIP = {"script", "style", "noscript", "svg", "head"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

    def text(self) -> str:
        raw = html.unescape("".join(self.parts))
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def _fetch_live(url: str) -> dict:
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            kind = resp.headers.get_content_type()
            body = resp.read(MAX_PAGE_BYTES)
    except (urllib.error.URLError, TimeoutError) as e:
        return {"error": f"could not fetch {url}: {e}"}
    if kind in ("text/html", "application/xhtml+xml"):
        parser = _Text()
        parser.feed(body.decode("utf-8", errors="replace"))
        return {"text": parser.text()}
    if kind.startswith("text/"):
        return {"text": body.decode("utf-8", errors="replace")}
    return {"error": f"could not fetch {url}: {kind} is not text"}


@tool
def web_fetch(url: str, find: str = "", context: ToolContext = None) -> dict:
    """Fetch a web page as text. The whole page is saved to the workspace.

    Args:
        url: The page to fetch.
        find: Optional words to look for. Instead of the start of the page, the
            passages that mention them come back, with their line numbers in the
            saved file, so a long filing can be searched.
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
    shown = _passages(text, find) if find.strip() else text
    return {
        "path": "/" + path,
        "chars": len(text),
        "preview": shown[:PREVIEW_CHARS],
        "truncated": len(shown) > PREVIEW_CHARS,
    }


def _passages(text: str, find: str) -> str:
    """The lines around each mention of *find*, numbered as in the saved file."""
    lines = text.splitlines()
    words = [w.lower() for w in find.split()]
    hits = [i for i, line in enumerate(lines) if all(w in line.lower() for w in words)]
    if not hits:
        hits = [i for i, line in enumerate(lines) if any(w in line.lower() for w in words)]
    keep = sorted({j for i in hits for j in range(max(0, i - 2), min(len(lines), i + 4))})
    # The saved file starts with a "# url" line and a blank line.
    return "\n".join(f"{j + 2}: {lines[j]}" for j in keep) or f"(no passage mentions {find!r})"


company_profiler = Agent(
    name="company_profiler",
    model=settings.llm_model,
    instructions=(
        "You research one company for an investment banker. Write what you find "
        "to profile.md, with the source URL for every fact. Cite only pages you read "
        "with web_fetch; mark a figure you saw only in a search result as unverified. "
        "Use the company's latest disclosures as of today and give the date of every figure."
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
        f"{MAX_COMPANIES} most important ones. Write the report to report.md with sources, "
        "and say which figures could not be checked against a page that was read. "
        "Every figure must be the latest available as of today, with its date."
    ),
    # The lead gets web_fetch too: the built-in search returns short snippets, so a list
    # page has to be opened to build the candidate list instead of searched for piecemeal.
    tools=[web_search, web_fetch],
    subagents=[company_profiler],
    max_turns=80,
)


if __name__ == "__main__":
    config = dataclasses.replace(AgentConfig.from_env(), worker_thread_count=WORKER_THREADS)
    with AgentRuntime(settings=config) as runtime:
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
