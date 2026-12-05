"""Deep agent — review an AWS account's cost with read-only access, and back every number.

The agent writes report.md for the CTO: what the account costs and where the
money goes, how much can be saved, and a prioritised list of actions. Three
sub-agents look at compute and network, storage, and databases in parallel; the
lead owns the bill-level view, checks the analysts' largest claims, and writes
the report.

Every number has a source. What the account uses comes from the account itself
(Cost Explorer and the AWS CLI); what AWS charges for it comes from AWS's
public Price List, and the billing rules behind a saving from AWS's pricing
pages and documentation, never from the model's memory.

Tools:
    cost_and_usage   Cost Explorer, grouped by service, region, usage type...
    aws_cli          one read-only AWS CLI command, behind a code guardrail
                     (_aws_cli_readonly.py) and limited to the regions in scope
    aws_docs_search  web search limited to aws.amazon.com
    aws_docs_fetch   one aws.amazon.com page as text
    aws_price        on-demand list prices from AWS's public Price List files

Credentials never reach the model. The tools run in worker processes with
boto3's and the CLI's default credential chain, so give the workers a
read-only identity:

    export AWS_PROFILE=cost-readonly          # or AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY
    export AWS_DEFAULT_REGION=us-east-1
    export AWS_REGIONS=us-east-1,us-east-2    # regions the agent may inspect; default AWS_DEFAULT_REGION

The identity needs ReadOnlyAccess plus ce:Get* and ce:Describe* (Cost Explorer
is not in ReadOnlyAccess). Whatever it is denied shows up in the report as a
data gap.

Requirements:
    - Conductor server with LLM support
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - boto3 and openai (pip install boto3 openai), the aws CLI on the PATH
    - OPENAI_API_KEY as environment variable, for aws_docs_search; SEARCH_MODEL
      picks the model that runs the searches (default gpt-6-luna)

Cost Explorer charges per request, so its answers are cached under
workspace/cost-cache, per identity, region list and month. Documentation
searches and pages are cached under workspace/aws-docs-cache, and the Price
List files (one per service and region, downloaded once a month; EC2's is
about 300 MB) under workspace/aws-price-cache.

Each tool worker runs WORKER_THREADS threads, so the analysts' parallel calls
do not queue behind one slow call. A documentation search gives up after
SEARCH_TIMEOUT_SECONDS.
"""

import csv
import dataclasses
import hashlib
import html
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from openai import OpenAI

from _aws_cli_readonly import readonly_guard, run_readonly_aws
from conductor.ai.agents import Agent, AgentConfig, AgentRuntime, EventType, tool
from conductor.ai.agents.deep import deep_agent, export_run, list_run_files, read_run_file
from settings import settings

TASK = (
    "Analyse this AWS account's cost and write a report for the CTO: current cost "
    "and where it goes, potential savings, and the action items to realise them."
)

REGIONS = [r.strip() for r in os.environ.get("AWS_REGIONS", os.environ.get("AWS_DEFAULT_REGION", "us-east-1")).split(",") if r.strip()]
SEARCH_MODEL = os.environ.get("SEARCH_MODEL", "gpt-6-luna")
WORKSPACE = Path(__file__).parent / "workspace"
PRICE_LIST = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/{service}/current/{region}/index.csv"
WORKER_THREADS = 10
SEARCH_TIMEOUT_SECONDS = 120
_PRICE_LIST_LOCKS: dict[Path, threading.Lock] = {}
PAGE_CHARS = 12_000  # of a documentation page, per call; `find` narrows a long page to what matters


def _cache(kind: str, key: str, fetch) -> dict:
    """A cached answer, or a fresh one; failures are not cached, so the next run tries again."""
    path = WORKSPACE / kind / (hashlib.sha1(key.encode()).hexdigest() + ".json")
    if path.exists():
        return json.loads(path.read_text())
    data = fetch()
    if "error" not in data:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, default=str))
    return data


# ── the account: Cost Explorer ────────────────────────────────────────────


def _months(n: int) -> tuple[str, str]:
    """From the first day of the month n-1 months ago to the first day of next month."""
    today = datetime.now(timezone.utc).date()
    start = today.replace(day=1)
    for _ in range(n - 1):
        start = (start - timedelta(days=1)).replace(day=1)
    return start.isoformat(), (today.replace(day=1) + timedelta(days=32)).replace(day=1).isoformat()


def _cost(group_by: str, months: int, service: str | None) -> dict:
    start, end = _months(months)
    query = {
        "TimePeriod": {"Start": start, "End": end},
        "Granularity": "MONTHLY",
        "Metrics": ["UnblendedCost"],
        "GroupBy": [{"Type": "DIMENSION", "Key": group_by}],
    }
    if service:
        query["Filter"] = {"Dimensions": {"Key": "SERVICE", "Values": [service]}}
    ce = boto3.client("ce", region_name="us-east-1")
    by_month: dict[str, dict[str, float]] = {}
    token = None
    while True:
        page = ce.get_cost_and_usage(**query, **({"NextPageToken": token} if token else {}))
        for period in page["ResultsByTime"]:
            row = by_month.setdefault(period["TimePeriod"]["Start"][:7], {})
            for g in period["Groups"]:
                row[g["Keys"][0]] = row.get(g["Keys"][0], 0.0) + float(g["Metrics"]["UnblendedCost"]["Amount"])
        token = page.get("NextPageToken")
        if not token:
            break
    order = sorted(by_month)
    last = order[-2]  # the current month is partial
    total = sum(by_month[last].values()) or 1.0
    top = sorted(by_month[last].items(), key=lambda kv: -kv[1])[:25]
    return {
        "group_by": group_by,
        "service": service,
        "currency": "USD",
        "monthly_totals": {m: round(sum(by_month[m].values()), 2) for m in order},
        "current_month_is_partial": order[-1],
        "last_full_month": last,
        "top": [
            {"key": k, "cost": round(v, 2), "share_pct": round(100 * v / total, 1),
             "by_month": {m: round(by_month[m].get(k, 0.0), 2) for m in order}}
            for k, v in top
        ],
    }


@tool
def cost_and_usage(group_by: str = "SERVICE", months: int = 6, service: str = "") -> dict:
    """Monthly cost of the account from Cost Explorer, grouped by one dimension: the totals per month, and the
    top items of the last full month with their monthly trend.

    Args:
        group_by: SERVICE, REGION, USAGE_TYPE, INSTANCE_TYPE, PURCHASE_TYPE or LINKED_ACCOUNT.
        months: Months of history including the current, partial one, 2 to 12.
        service: Only this service, named exactly as group_by=SERVICE names it, e.g. "Amazon Relational Database Service".
    """
    group_by, months, service = group_by.upper(), max(2, min(months, 12)), service.strip() or None
    identity = os.environ.get("AWS_PROFILE") or os.environ.get("AWS_ACCESS_KEY_ID") or "default"
    key = f"{datetime.now(timezone.utc):%Y-%m}|{identity}|{','.join(REGIONS)}|{group_by}|{months}|{service}"

    def fetch() -> dict:
        try:
            return _cost(group_by, months, service)
        except ClientError as e:
            return {"error": f"{e.response['Error']['Code']} from {e.operation_name}"}
        except BotoCoreError as e:
            return {"error": f"{type(e).__name__}: {e}"}

    return _cache("cost-cache", key, fetch)


# ── the account: anything else, through the AWS CLI ───────────────────────


@tool(guardrails=[readonly_guard])
def aws_cli(command: str) -> dict:
    """Run one read-only AWS CLI command: inventory (EC2, EBS, EKS, NAT gateways, load balancers, RDS,
    ElastiCache, S3, log groups), CloudWatch metrics, CloudTrail events, Compute Optimizer and Cost Explorer
    recommendations, Trusted Advisor.

    Reads only (describe-*, get-*, list-*, search-*, lookup-*, filter-*, s3 ls, help); anything else is blocked and
    the reason comes back as the result. One command, no shell. Keep the output small with --query, --max-items
    and filters. Without --region the first region in scope is used.

    Args:
        command: The command, for example ``aws ec2 describe-volumes --filters Name=status,Values=available``.
    """
    asked = re.search(r"--region[= ]([\w-]+)", command)
    if asked and asked.group(1) not in REGIONS:
        return {"error": f"region {asked.group(1)} is out of scope; regions in scope: {', '.join(REGIONS)}"}
    if not asked:
        command = f"{command} --region {REGIONS[0]}"
    return run_readonly_aws(command)


# ── what AWS charges, and how: its pricing pages and documentation ────────


def _search(query: str) -> dict:
    prompt = (
        f"Search AWS's own pricing pages and documentation for: {query}\n"
        "Return up to 8 results as a JSON array and nothing else. Each item has "
        '"title", "url" and "snippet": the sentences from the page that answer the query, quoted.'
    )
    response = OpenAI(timeout=SEARCH_TIMEOUT_SECONDS, max_retries=2).responses.create(
        model=SEARCH_MODEL,
        tools=[{"type": "web_search", "filters": {"allowed_domains": ["aws.amazon.com"]}}],
        input=prompt,
    )
    text = response.output_text or ""
    match = re.search(r"\[.*\]", text, re.S)
    try:
        results = json.loads(match.group(0)) if match else []
    except json.JSONDecodeError:
        results = []
    clean = []
    for r in results:
        url = re.sub(r"[?&]utm_source=openai$", "", str(r.get("url") or ""))
        if _is_aws(url):
            clean.append({"title": str(r.get("title") or ""), "url": url, "snippet": str(r.get("snippet") or "")[:600]})
    return {"results": clean} if clean else {"error": f"no aws.amazon.com result for {query!r}"}


@tool
def aws_docs_search(query: str) -> dict:
    """Search AWS's pricing pages and documentation (aws.amazon.com only). Use it for what AWS charges and how it
    bills: unit prices, what a baseline includes, minimums, free allowances. Returns the title, URL and the quoted
    passage of each result.

    Args:
        query: What to look up, for example "RDS gp3 baseline IOPS included by storage size".
    """
    return _cache("aws-docs-cache/search", " ".join(query.lower().split()), lambda: _search(query))


def _is_aws(url: str) -> bool:
    parts = urllib.parse.urlparse(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host == "aws.amazon.com" or host.endswith(".aws.amazon.com"))


class _Text(HTMLParser):
    """The visible text of a page, one block per line."""

    SKIP = frozenset({"script", "style", "noscript", "svg", "head", "nav", "footer"})
    BLOCK = frozenset({"p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "pre"})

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
        lines = (" ".join(line.split()) for line in html.unescape("".join(self.parts)).splitlines())
        return "\n".join(line for line in lines if line)


def _fetch(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (cost review agent)"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            if not _is_aws(response.geturl()):
                return {"error": f"{url} redirected outside aws.amazon.com"}
            body = response.read(5_000_000).decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError) as e:
        return {"error": f"could not fetch {url}: {e}"}
    parser = _Text()
    parser.feed(body)
    return {"text": parser.text()}


@tool
def aws_docs_fetch(url: str, find: str = "") -> dict:
    """Read one page of AWS's pricing pages or documentation (https://aws.amazon.com or a subdomain) as text.

    Args:
        url: The page, usually from aws_docs_search.
        find: Optional words to look for; only the passages around them come back, which keeps a long page short.
    """
    if not _is_aws(url):
        return {"error": "only https://aws.amazon.com pages and its subdomains (docs.aws.amazon.com...) can be read"}
    page = _cache("aws-docs-cache/page", url, lambda: _fetch(url))
    if "error" in page:
        return page
    text = page["text"]
    if find.strip():
        lines = text.splitlines()
        words = [w.lower() for w in find.split()]
        hits = [i for i, line in enumerate(lines) if all(w in line.lower() for w in words)]
        if not hits:
            hits = [i for i, line in enumerate(lines) if any(w in line.lower() for w in words)]
        keep = sorted({j for i in hits for j in range(max(0, i - 3), min(len(lines), i + 6))})
        text = "\n".join(lines[j] for j in keep) or f"(no passage mentions {find!r})"
    return {"url": url, "chars": len(page["text"]), "text": text[:PAGE_CHARS], "truncated": len(text) > PAGE_CHARS}


def _price_list(service: str, region: str) -> Path:
    """The Price List CSV of one service in one region, downloaded once a month."""
    path = WORKSPACE / "aws-price-cache" / f"{datetime.now(timezone.utc):%Y-%m}-{service}-{region}.csv"
    # One download per file: parallel calls for the same file would write the same .part file.
    with _PRICE_LIST_LOCKS.setdefault(path, threading.Lock()):
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(".part")
            with urllib.request.urlopen(PRICE_LIST.format(service=service, region=region), timeout=600) as response, part.open("wb") as out:
                while chunk := response.read(1 << 20):
                    out.write(chunk)
            part.rename(path)
    return path


def _prices(service: str, region: str, words: list[str]) -> dict:
    try:
        path = _price_list(service, region)
    except (urllib.error.URLError, TimeoutError) as e:
        return {"error": f"no Price List for {service} in {region}: {e}"}
    rows = []
    with path.open(newline="") as f:
        lines = csv.reader(f)
        header = next(row for row in lines if row and row[0] == "SKU")
        col = {name: i for i, name in enumerate(header)}
        for row in lines:
            if row[col["TermType"]] != "OnDemand" or not all(w in " ".join(row).lower() for w in words):
                continue
            rows.append({
                "price_usd": row[col["PricePerUnit"]].rstrip("0").rstrip(".") or "0",
                "unit": row[col["Unit"]],
                "description": row[col["PriceDescription"]],
                "usage_type": row[col["usageType"]] if "usageType" in col else None,
            })
    unique = sorted({r["description"]: r for r in rows}.values(), key=lambda r: len(r["description"]))  # plainest first
    return {"service": service, "region": region, "source": PRICE_LIST.format(service=service, region=region),
            "matches": len(unique), "prices": unique[:15]}


@tool
def aws_price(service: str, match: str, region: str = "") -> dict:
    """On-demand list prices from AWS's public Price List: the price, unit and AWS's own description of each
    matching price. Use it for what a resource costs per hour, GB-month or request.

    Args:
        service: The Price List service code: AmazonEC2, AmazonRDS, AmazonElastiCache, AmazonEKS, AmazonVPC,
            AmazonCloudWatch, AmazonS3, AWSELB, AmazonEFS...
        match: Words that must all appear in the price row, for example "db.t3.2xlarge Multi-AZ PostgreSQL"
            or "cache.m7g.large Redis" or "m6i.xlarge Linux Shared Used NA".
        region: The region code; default the first region in scope.
    """
    region = region.strip() or REGIONS[0]
    if not re.fullmatch(r"[A-Za-z0-9]+", service) or not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", region):
        return {"error": "service is a Price List code such as AmazonRDS, region a code such as us-east-1"}
    words = match.lower().split()
    if not words:
        return {"error": "match needs at least one word, such as an instance type"}
    return _cache("aws-docs-cache/price", f"{datetime.now(timezone.utc):%Y-%m}|{service}|{region}|{' '.join(words)}",
                  lambda: _prices(service, region, words))


# ── agents ────────────────────────────────────────────────────────────────

TOOLS = [cost_and_usage, aws_cli, aws_price, aws_docs_search, aws_docs_fetch]

EVIDENCE = (
    "Every number needs a source. What the account uses comes from the account: the cost and CLI tools. What AWS "
    "charges for it comes from AWS's Price List, and the billing rules a saving depends on (what a baseline or free "
    "tier includes, how a resource is metered) from AWS's pricing pages and documentation, never from memory: look "
    "them up and cite the source. A saving that rests on a rule you could not confirm is marked unverified. A tool error is a data "
    "gap, not a zero."
)

FINDINGS = (
    "Write findings.md: for each finding, the evidence (the call and what it showed), the price and its source, "
    "the monthly saving and how you worked it out, your confidence, and the action. Keep it under about 200 lines."
)


def _analyst(name: str, scope: str, description: str) -> Agent:
    return Agent(
        name=name,
        model=settings.llm_model,
        instructions=f"You review {scope} in an AWS account with read-only tools. {EVIDENCE} {FINDINGS}",
        tools=TOOLS,
        metadata={"description": description},
    )


analysts = [
    _analyst("compute_analyst", "compute and network: EC2, EKS, load balancers, NAT gateways, IP addresses, data transfer",
             "Finds compute and network savings: idle or oversized instances and clusters, NAT, load balancers, IPs."),
    _analyst("storage_analyst", "storage: EBS volumes and snapshots, S3, CloudWatch Logs",
             "Finds storage savings: orphaned or over-provisioned volumes, snapshots, S3 classes, log retention."),
    _analyst("database_analyst", "databases: RDS, Aurora, ElastiCache and their reservations",
             "Finds database savings: idle or oversized instances, Multi-AZ in non-prod, replicas, reservations."),
]

agent = deep_agent(
    name="aws_cost_lead",
    model=settings.llm_model,
    instructions=(
        f"You are a cloud cost analyst with read-only access to an AWS account; you can inspect {', '.join(REGIONS)}. "
        "Write report.md for the CTO: what the account costs and where the money goes, how much can be saved, and a "
        "prioritised list of actions with the monthly saving, confidence, risk and evidence of each. The analysts do "
        "the detail. Review each analyst's findings against the account and AWS's documentation before you use them: "
        "what it missed in its scope and what does not hold. Send it back with what to fix until its findings hold "
        f"up. Count each saving once. {EVIDENCE} The report must stand on its own: "
        "its readers cannot open the analysts' files. Say plainly what you could not check and why."
    ),
    tools=TOOLS,
    subagents=analysts,
    max_turns=60,
)


if __name__ == "__main__":
    config = dataclasses.replace(AgentConfig.from_env(), worker_thread_count=WORKER_THREADS)
    with AgentRuntime(settings=config) as runtime:
        started = datetime.now()
        handle = runtime.start(agent, TASK)
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.TOOL_CALL:
                print(f"  [tool_call] {event.tool_name}({str(event.args)[:100]})")
            elif event.type == EventType.TOOL_RESULT:
                print(f"  [tool_result] {event.tool_name} -> {str(event.result)[:160]}")
            elif event.type == EventType.DONE:
                print(f"\nDone: {event.output}")
        print(f"\nRun time: {datetime.now() - started}")

        print("\nWorkspace files:")
        for path, entry in list_run_files(handle.execution_id).items():
            print(f"  /{path}  {entry.size} bytes  written by {entry.owner[:8]}")

        out = Path("workspace") / f"aws-cost-{handle.execution_id}"
        export_run(handle.execution_id, out)
        print(f"\nExported the workspace to {out.resolve()}")
        try:
            print("--- /report.md ---")
            print(read_run_file(handle.execution_id, "/report.md"))
        except FileNotFoundError:
            print("(no report.md)")
