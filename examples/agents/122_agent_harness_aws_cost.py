"""122 — Agent harness: review an AWS account's cost with read-only access, and back every number.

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
    aws_docs_search  web search of aws.amazon.com (the server's web_search tool)
    aws_docs_fetch   one aws.amazon.com page as text (the server's web_fetch tool)
    aws_price        on-demand list prices from AWS's public Price List files

Credentials never reach the model. The tools run in worker processes with
boto3's and the CLI's default credential chain, so give the workers a
read-only identity:

    export AWS_PROFILE=cost-readonly          # or AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY
    export AWS_DEFAULT_REGION=us-east-1
    export AWS_REGIONS=us-east-1,us-east-2    # regions the agent may inspect; default AWS_DEFAULT_REGION

The identity needs ReadOnlyAccess plus ce:Get* and ce:Describe* (Cost Explorer
is not in ReadOnlyAccess). ReadOnlyAccess also allows reads that return secrets,
such as lambda:ListFunctions and lambda:GetFunction* (environment variables).
The guardrail blocks the ones it knows, but IAM is the real limit: deny those
actions on top of ReadOnlyAccess, or use a narrower policy. Whatever the
identity is denied shows up in the report as a data gap.

Requirements:
    - Python 3.10 or later
    - Conductor server with LLM support
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - boto3 (pip install boto3), the aws CLI on the PATH
    - the server's web_search and web_fetch tools; web_search runs on the agent's model,
      which must be an OpenAI or Anthropic model

The server does not limit web_search and web_fetch to aws.amazon.com; their descriptions
ask the model to.

Cost Explorer charges per request, so its answers are cached on local disk, in
.aws-cache/cost next to this file, per identity, region list and month. Price
lookups are cached in .aws-cache/price, and the Price List files (one per
service and region, downloaded once a month; EC2's is about 300 MB) in
.aws-cache/price-list. The run's own files are not there: they are stored
through the file API and exported to workspace/aws-cost-<execution id>.
"""

import csv
import hashlib
import json
import os
import re
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from _aws_cli_readonly import readonly_guard, run_readonly_aws
from conductor.ai.agents import Agent, AgentRuntime, EventType, tool
from conductor.ai.agents.harness import agent_harness, export_run, list_run_files, read_run_file
from conductor.ai.agents.tool import web_fetch_tool, web_search_tool
from conductor.client.configuration.configuration import Configuration
from settings import settings

TASK = (
    "Analyse this AWS account's cost and write a report for the CTO: current cost "
    "and where it goes, potential savings, and the action items to realise them."
)

REGIONS = [r.strip() for r in os.environ.get("AWS_REGIONS", os.environ.get("AWS_DEFAULT_REGION", "us-east-1")).split(",") if r.strip()]
CACHE = Path(__file__).parent / ".aws-cache"
PRICE_LIST = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/{service}/current/{region}/index.csv"
_PRICE_LIST_LOCKS: dict[Path, threading.Lock] = {}


def _cache(kind: str, key: str, fetch) -> dict:
    """A cached answer, or a fresh one; failures are not cached, so the next run tries again."""
    path = CACHE / kind / (hashlib.sha1(key.encode()).hexdigest() + ".json")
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

    return _cache("cost", key, fetch)


# ── the account: anything else, through the AWS CLI ───────────────────────


@tool(guardrails=[readonly_guard])
def aws_cli(command: str) -> dict:
    """Run one read-only AWS CLI command: inventory (EC2, EBS, EKS, NAT gateways, load balancers, RDS,
    ElastiCache, S3, log groups), CloudWatch metrics, CloudTrail events, Compute Optimizer and Cost Explorer
    recommendations, Trusted Advisor.

    Reads only (describe-*, get-*, list-*, search-*, lookup-*, filter-*, s3 ls); anything else is blocked and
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


def _price_list(service: str, region: str) -> Path:
    """The Price List CSV of one service in one region, downloaded once a month."""
    path = CACHE / "price-list" / f"{datetime.now(timezone.utc):%Y-%m}-{service}-{region}.csv"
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
    return _cache("price", f"{datetime.now(timezone.utc):%Y-%m}|{service}|{region}|{' '.join(words)}",
                  lambda: _prices(service, region, words))


# ── agents ────────────────────────────────────────────────────────────────

TOOLS = [
    cost_and_usage,
    aws_cli,
    aws_price,
    # The server's web_search and web_fetch, renamed and told to stay on aws.amazon.com.
    web_search_tool(
        name="aws_docs_search",
        description=(
            "Search AWS's pricing pages and documentation. Put site:aws.amazon.com in the query and use only "
            "aws.amazon.com results. Use it for what AWS charges and how it bills: unit prices, what a baseline "
            "includes, minimums, free allowances."
        ),
    ),
    web_fetch_tool(
        name="aws_docs_fetch",
        description=(
            "Read one page of AWS's pricing pages or documentation (https://aws.amazon.com or a subdomain) as text; "
            "read no other site. Give find to get only the lines that mention some words, which keeps a long page short."
        ),
    ),
]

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

agent = agent_harness(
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
    # One server config for the run and for reading its files afterwards.
    config = Configuration()
    with AgentRuntime(configuration=config) as runtime:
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
        for path, entry in list_run_files(handle.execution_id, configuration=config).items():
            print(f"  /{path}  {entry.size} bytes  written by {entry.owner[:8]}")

        out = Path("workspace") / f"aws-cost-{handle.execution_id}"
        export_run(handle.execution_id, out, configuration=config)
        print(f"\nExported the workspace to {out.resolve()}")
        try:
            print("--- /report.md ---")
            print(read_run_file(handle.execution_id, "/report.md", configuration=config))
        except FileNotFoundError:
            print("(no report.md)")
