"""Deep agent — research agent harnesses and compare them with ours.

Same harness and tools as deep_agent_research_neocloud_native.py (built-in
OpenAI web search, plain page fetch, a file workspace). The task is different:
survey the agent harness SDKs that exist today, profile the main ones, and say
which of their ideas fit the Conductor agent harness and which do not.

Requirements: as for deep_agent_research_neocloud_native.py.
"""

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

from conductor.ai.agents import Agent, AgentRuntime, EventType, tool
from conductor.ai.agents import deep_files
from conductor.ai.agents.deep import deep_agent, export_run, list_run_files, read_run_file
from conductor.ai.agents.tool import ToolContext
from settings import settings

MAX_FRAMEWORKS = 8

OUR_HARNESS = """
Our harness is the Conductor agent harness (conductor-oss: the Conductor orchestration
server plus its SDKs; deep_agent() in the python-sdk).
- Where it is used: enterprises that already run Conductor for durable business workflows
  and microservice orchestration, with workers in several languages, and that want agents
  to run inside that same platform: long-running, durable, observable in the same UI,
  retried and audited like any other workflow, next to existing non-agent tasks.
- Shape: an agent compiles to a workflow. The ReAct loop runs on the server, which makes
  the LLM call (providers are pluggable) and rebuilds the conversation from the executed
  tasks. Every turn, tool call and result is a stored task, so a run survives restarts and
  can be inspected or replayed.
- Tools are workflow tasks: Python @tool functions run as workers; HTTP, MCP and other
  system tasks run on the server; tool calls in one turn run in parallel. Sub-agents are
  tools backed by sub-workflows; a swarm strategy hands control between peer agents.
  Human approval, guardrails, memory, scheduling and event streaming are workflow features.
- The deep agent layer adds a plan the model keeps (write_todos), a file workspace shared
  with sub-agents, and the rule that long material goes to files and the model gets a
  preview.
- Principle: agent instructions say what, not how; the harness supplies the plan, the
  workspace and the sub-agent mechanics.
"""

TASK = (
    "Research the 'agent harness' as a design pattern and how we should apply it. An "
    "agent harness is the scaffolding around a model that turns it into an agent that "
    "gets long tasks done: the loop, context management, a plan the model keeps, a file "
    "workspace, sub-agents, tools, verification, and the rules for what goes into the "
    "model's context. Find out: (1) where the pattern comes from and how the people who "
    "coined it describe it (for example Anthropic's writing on Claude Code and building "
    "agents, LangChain's deepagents, the OpenWorker harness SDK by Andrew Ng, OpenAI's "
    "Codex and agent harnesses, and anyone else who writes about harness engineering); "
    "(2) what components make up the pattern and what each one is for; (3) which "
    "products implement the pattern (for example the Claude Agent SDK and Claude Code, "
    "deepagents, OpenWorker, Codex CLI, OpenHands, Goose) and which only offer an agent "
    "framework or a durable runtime without being a harness (for example the OpenAI "
    "Agents SDK, Google ADK, Microsoft Agent Framework, CrewAI, smolagents, PydanticAI, "
    "Mastra, Temporal, Restate), and what the difference is; (4) how the pattern is used "
    "in practice: what kinds of tasks it is good for and where it is overkill; (5) why "
    "the pattern is taking off now. Andrew Ng and others argue that it became viable "
    "only once model capability crossed a threshold: the model can now carry a plan, "
    "choose tools and work through a long task on its own, so the scaffolding can be "
    "generic instead of a hand-written workflow for each task. Check who says this, "
    "what evidence they give, and what it implies for how much logic should be written "
    "by hand versus left to the model.\n\n"
    "Write a short report for our engineering team, who may not know the term. Open "
    "with a one-paragraph definition of an agent harness and a short 'why now' section "
    "on the model-capability argument. Then give a table of every "
    "product you looked at, classed as harness, agent framework or durable runtime, with "
    "one line on why. Only then go on to: the components of the pattern and what each is "
    "for; how to apply the pattern in our scenario, described below (which components we "
    "already have, which we should add and how they would fit, which we should leave "
    "alone and why); and what our scenario lets us do that the others cannot. Stay at "
    "the level of positioning and components; no API or implementation detail. Cite a "
    "source for every claim about another product or author.\n\n"
    "Our harness:\n" + OUR_HARNESS
)

PREVIEW_CHARS = 4000

CACHE_DIR = Path(__file__).parent / "workspace" / "search-cache" / "native"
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
    response = OpenAI().responses.create(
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
            body = resp.read(5_000_000)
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


framework_profiler = Agent(
    name="framework_profiler",
    model=settings.llm_model,
    instructions=(
        "You research one product or one author's writing on agent harnesses for an "
        "engineering team that is collecting ideas, not evaluating APIs. Read the "
        "documentation, posts and source where you can. Write to profile.md what it says "
        "an agent harness is, what scenario it is built for, which harness components it "
        "has and which of them are its notable ideas, with the source URL for every fact. "
        "Stay high level; no API or implementation detail."
    ),
    tools=[web_search, web_fetch],
    metadata={"description": "Researches one agent SDK or harness and writes a sourced profile."},
)

agent = deep_agent(
    name="harness_research_lead",
    model=settings.llm_model,
    instructions=(
        "You are a senior engineer doing a technology survey. First list the sources, "
        "products and authors that matter for this topic in candidates.md with a line on "
        f"each. Then use framework_profiler for the {MAX_FRAMEWORKS} most relevant ones. "
        "Write the findings and the recommendations to report.md with sources."
    ),
    # The lead gets web_fetch too: the built-in search returns short snippets, so a list
    # page has to be opened to build the candidate list instead of searched for piecemeal.
    tools=[web_search, web_fetch],
    subagents=[framework_profiler],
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

        out = Path("workspace") / f"harness-research-{handle.execution_id}"
        export_run(handle.execution_id, out)
        print(f"\nExported the workspace to {out.resolve()}")
        try:
            print("--- /report.md ---")
            print(read_run_file(handle.execution_id, "/report.md"))
        except FileNotFoundError:
            print("(no report.md)")
