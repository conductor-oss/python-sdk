"""Deep agent — analyse an AWS account's cost with read-only credentials.

The agent reads billing and inventory data through read-only AWS APIs and
writes report.md: what the account costs and where the money goes, how much
can be saved, and a prioritized list of actions with estimated savings. Three
sub-agents look at compute, storage and databases in parallel; the lead agent
owns the bill-level view and the report.

Credentials never reach the model. The tools run in worker processes and use
boto3's default credential chain, so give the workers a read-only identity:

    export AWS_PROFILE=cost-readonly          # or AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY
    export AWS_DEFAULT_REGION=us-east-1

The identity needs the managed policy ReadOnlyAccess plus ce:Get* and
ce:Describe* (Cost Explorer is not in ReadOnlyAccess). Compute Optimizer and
Trusted Advisor are optional: when they are not enabled the tool says so and
the report lists it as a data gap. For anything the structured tools do not
cover, the agents have aws_cli: one AWS CLI command at a time, behind a code
guardrail that allows reads only (see _aws_cli_readonly.py).

Requirements:
    - Conductor server with LLM support
    - conductor.file-storage.enabled=true on the server, and its GET /api/files listing
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - boto3 (pip install boto3), in fixture mode too, and the AWS variables above
    - the aws CLI on the PATH, for the aws_cli tool

COST_SOURCE=fixture serves every tool from _cloud_cost_fixture.json instead of
AWS, to try the agent without an account. Live answers are cached under
workspace/cost-cache, per identity, region list and month, so a rerun does not
call AWS again; COST_OFFLINE=1 serves only the cache. A tool that failed as a
whole is not cached; one that lists partial errors (a denied call) is, since
permissions do not change between reruns. AWS_REGIONS limits the inventory
tools to those regions; without it they cover every region that cost money
last month, or AWS_DEFAULT_REGION when Cost Explorer is not readable, and the
tool says which.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from conductor.ai.agents import Agent, AgentRuntime, EventType, tool
from conductor.ai.agents.deep import deep_agent, export_run, list_run_files, read_run_file
from _aws_cli_readonly import readonly_guard, run_readonly_aws
from settings import settings

TASK = (
    "Analyse this AWS account's cost and write a report for the CTO: current cost "
    "and where it goes, potential savings, and the action items to realise them."
)

SOURCE = os.environ.get("COST_SOURCE", "aws")
if SOURCE not in ("aws", "fixture"):
    raise SystemExit(f"COST_SOURCE must be 'aws' or 'fixture', not {SOURCE!r}")
OFFLINE = os.environ.get("COST_OFFLINE") == "1"
CACHE_DIR = Path(__file__).parent / "workspace" / "cost-cache"
FIXTURE = Path(__file__).parent / "_cloud_cost_fixture.json"
AWS_ERRORS = (BotoCoreError, ClientError)  # AccessDenied, OptInRequired, no credentials, throttling...

# Rough list prices used only to put a dollar figure on idle resources.
GB_MONTH = {"gp2": 0.10, "gp3": 0.08, "io1": 0.125, "io2": 0.125, "st1": 0.045, "sc1": 0.015, "standard": 0.05}
SNAPSHOT_GB_MONTH = 0.05
IDLE_EIP_MONTH = 3.65
ALB_MONTH = 16.5


# ── data access: fixture, cache, or AWS ───────────────────────────────────


def _fixture(name: str, key: str) -> dict:
    """The fixture holds one answer per tool; cost_breakdown has one per dimension."""
    data = json.loads(FIXTURE.read_text())[name]
    if name != "cost_breakdown":
        return data
    dimension = key.split(":")[0]
    return data.get(dimension) or {"error": f"no fixture for dimension {dimension}"}


def _err(e: Exception) -> str:
    """An AWS error as data for the model, without the caller ARN and account in the message."""
    if isinstance(e, ClientError):
        return f"{e.response['Error']['Code']} from {e.operation_name}"
    return f"{type(e).__name__}: {e}"


def _answer(name: str, key: str, fetch) -> dict:
    """The tool's answer from the fixture, the cache, or a live AWS call."""
    if SOURCE == "fixture":
        return _fixture(name, key)
    # One cache per identity, region list and month, so a rerun cannot serve another account's or
    # last month's bill. The identity is hashed: env values must not become path components.
    identity = os.environ.get("AWS_PROFILE") or os.environ.get("AWS_ACCESS_KEY_ID") or "default"
    scope = f"{datetime.now(timezone.utc):%Y-%m}-{hashlib.sha1(identity.encode()).hexdigest()[:12]}"
    scoped_key = f"{os.environ.get('AWS_REGIONS', '')}|{key}"
    path = CACHE_DIR / scope / name / (hashlib.sha1(scoped_key.encode()).hexdigest() + ".json")
    if path.exists():
        return json.loads(path.read_text())
    if OFFLINE:
        return {"error": f"{name}({key!r}) is not in the offline cache"}
    try:
        data = fetch()
    except AWS_ERRORS as e:
        return {"error": _err(e)}
    except (KeyError, IndexError, TypeError, ValueError) as e:  # a response shape we did not expect
        return {"error": f"could not read the {name} response: {type(e).__name__}: {e}"}
    if "error" not in data:  # a tool that failed as a whole is worth retrying next run
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, default=str))
    return data


def _pages(method, request_key: str, response_key: str | None = None, **kwargs):
    """Every page of a paginated AWS call; the response names the next token as the request does, unless said otherwise."""
    token = None
    while True:
        page = method(**kwargs, **({request_key: token} if token else {}))
        yield page
        token = page.get(response_key or request_key)
        if not token:
            return


def _items(method, items_key: str, request_key: str, response_key: str | None = None, **kwargs):
    """Every item of a paginated AWS call."""
    for page in _pages(method, request_key, response_key, **kwargs):
        yield from page.get(items_key, [])


def _attempt(errors: dict, name: str, fn, *args) -> None:
    """Run one part of a tool; a denied or failed call is recorded under its name, and the rest of the tool goes on."""
    try:
        fn(*args)
    except AWS_ERRORS as e:
        errors[name] = _err(e)


def _client(service: str, region: str | None = None):
    # Cost Explorer and Support are global services served from us-east-1.
    if service in ("ce", "support"):
        region = "us-east-1"
    return boto3.client(service, region_name=region or os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))


def _month_range(months: int) -> tuple[str, str]:
    """First day of the month `months` ago, to the first day of next month."""
    today = datetime.now(timezone.utc).date()
    end = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    start = today.replace(day=1)
    for _ in range(months - 1):
        start = (start - timedelta(days=1)).replace(day=1)
    return start.isoformat(), end.isoformat()


def _last_full_month() -> tuple[str, str]:
    """First day of last month, to the first day of this month."""
    first = datetime.now(timezone.utc).date().replace(day=1)
    return (first - timedelta(days=1)).replace(day=1).isoformat(), first.isoformat()


def _cost_grouped(dimension: str, months: int, top_n: int = 15) -> dict:
    """Monthly unblended cost grouped by one Cost Explorer dimension."""
    start, end = _month_range(max(months, 2))  # the current month is partial; always include a full one
    by_month: dict[str, dict[str, float]] = {}
    for page in _pages(
        _client("ce").get_cost_and_usage, "NextPageToken",
        TimePeriod={"Start": start, "End": end},
        Granularity="MONTHLY",
        Metrics=["UnblendedCost"],
        GroupBy=[{"Type": "DIMENSION", "Key": dimension}],
    ):
        for period in page["ResultsByTime"]:
            month = period["TimePeriod"]["Start"][:7]
            row = by_month.setdefault(month, {})
            for g in period["Groups"]:
                row[g["Keys"][0]] = row.get(g["Keys"][0], 0.0) + float(g["Metrics"]["UnblendedCost"]["Amount"])
    months_sorted = sorted(by_month)
    totals = {m: round(sum(by_month[m].values()), 2) for m in months_sorted}
    last = months_sorted[-2]  # last full month
    last_total = sum(by_month[last].values()) or 1.0
    top = sorted(by_month[last].items(), key=lambda kv: -kv[1])[:top_n]
    return {
        "dimension": dimension,
        "currency": "USD",
        "monthly_totals": totals,
        "last_full_month": last,
        "top": [
            {"key": k, "cost": round(v, 2), "share_pct": round(100 * v / last_total, 1),
             "trend": {m: round(by_month[m].get(k, 0.0), 2) for m in months_sorted}}
            for k, v in top
        ],
    }


# ── bill-level tools (lead agent) ─────────────────────────────────────────


@tool
def cost_by_service(months: int = 6) -> dict:
    """Monthly cost of the account for the last months, and the top services of the last full month with their trend.

    Args:
        months: How many months of history to read, 1 to 12.
    """
    months = max(1, min(months, 12))
    return _answer("cost_by_service", str(months), lambda: _cost_grouped("SERVICE", months))


@tool
def cost_breakdown(dimension: str, months: int = 3) -> dict:
    """Cost of the last full month broken down by one dimension, with the monthly trend of each item.

    Args:
        dimension: One of LINKED_ACCOUNT, REGION, USAGE_TYPE, INSTANCE_TYPE, PURCHASE_TYPE.
        months: How many months of history to read, 1 to 12.
    """
    dimension = dimension.upper()
    months = max(1, min(months, 12))
    return _answer("cost_breakdown", f"{dimension}:{months}", lambda: _cost_grouped(dimension, months))


@tool
def cost_anomalies(days: int = 60) -> dict:
    """Cost anomalies AWS detected in the last days: when, how much, and the likely root cause.

    Args:
        days: How far back to look, 1 to 90.
    """
    days = max(1, min(days, 90))

    def fetch():
        end = datetime.now(timezone.utc).date()
        start = end - timedelta(days=days)
        anomalies = _items(
            _client("ce").get_anomalies, "Anomalies", "NextPageToken",
            DateInterval={"StartDate": start.isoformat(), "EndDate": end.isoformat()}, MaxResults=50,
        )
        return {
            "anomalies": [
                {
                    "start": a.get("AnomalyStartDate"),
                    "end": a.get("AnomalyEndDate"),
                    "impact_usd": round(float(a.get("Impact", {}).get("TotalImpact", 0)), 2),
                    "root_causes": [
                        {k: v for k, v in cause.items() if k in ("Service", "Region", "LinkedAccount", "UsageType")}
                        for cause in a.get("RootCauses", [])
                    ],
                }
                for a in anomalies
            ]
        }

    return _answer("cost_anomalies", str(days), fetch)


@tool
def trusted_advisor_cost_checks() -> dict:
    """AWS Trusted Advisor's cost optimization checks and their estimated monthly savings. Needs a Business or Enterprise support plan."""

    def fetch():
        support = _client("support")
        checks = support.describe_trusted_advisor_checks(language="en")["checks"]
        cost_checks = [c for c in checks if c["category"] == "cost_optimizing"]
        results = []
        for c in cost_checks:
            r = support.describe_trusted_advisor_check_result(checkId=c["id"], language="en")["result"]
            summary = r.get("categorySpecificSummary", {}).get("costOptimizing", {})
            results.append(
                {
                    "check": c["name"],
                    "status": r.get("status"),
                    "flagged_resources": r.get("resourcesSummary", {}).get("resourcesFlagged"),
                    "estimated_monthly_savings_usd": round(float(summary.get("estimatedMonthlySavings", 0)), 2),
                }
            )
        return {"checks": results}

    return _answer("trusted_advisor_cost_checks", "", fetch)


# ── compute tools ─────────────────────────────────────────────────────────


def _regions(errors: dict) -> list[str]:
    """Regions worth inventorying: AWS_REGIONS, or the ones that cost money last month; `errors` says when it is less."""
    env = os.environ.get("AWS_REGIONS")
    if env:
        return [r.strip() for r in env.split(",") if r.strip()]
    data = _answer("regions", "", lambda: _cost_grouped("REGION", 2, top_n=50))
    if "error" in data:
        default = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
        errors["regions"] = f"Cost Explorer not readable ({data['error']}); only {default} was inventoried"
        return [default]
    regions = [row["key"] for row in data["top"] if row["cost"] > 1 and row["key"] not in ("global", "NoRegion")]
    if not regions:
        errors["regions"] = "no region cost more than $1 last month, so nothing was inventoried"
    return regions


@tool
def rightsizing_recommendations() -> dict:
    """Cost Explorer's EC2 rightsizing recommendations: over-provisioned or idle instances, the suggested change and the monthly saving."""

    def fetch():
        recs = []
        for page in _pages(
            _client("ce").get_rightsizing_recommendation, "NextPageToken",
            Service="AmazonEC2",
            Configuration={"RecommendationTarget": "SAME_INSTANCE_FAMILY", "BenefitsConsidered": True},
        ):
            for r in page.get("RightsizingRecommendations", []):
                cur = r["CurrentInstance"]
                details = cur.get("ResourceDetails", {}).get("EC2ResourceDetails", {})
                util = cur.get("ResourceUtilization", {}).get("EC2ResourceUtilization", {})
                kind = r.get("RightsizingType")
                if kind == "Modify":
                    target = (r.get("ModifyRecommendationDetail", {}).get("TargetInstances") or [{}])[0]
                    saving = target.get("EstimatedMonthlySavings")
                    target_type = target.get("ResourceDetails", {}).get("EC2ResourceDetails", {}).get("InstanceType")
                else:
                    saving = r.get("TerminateRecommendationDetail", {}).get("EstimatedMonthlySavings")
                    target_type = None
                recs.append(
                    {
                        "instance_id": cur.get("ResourceId"),
                        "name": cur.get("InstanceName"),
                        "instance_type": details.get("InstanceType"),
                        "region": details.get("Region"),
                        "max_cpu_pct": util.get("MaxCpuUtilizationPercentage"),
                        "monthly_cost_usd": round(float(cur.get("MonthlyCost", 0)), 2),
                        "recommendation": kind,
                        "target_type": target_type,
                        "estimated_monthly_savings_usd": round(float(saving or 0), 2),
                    }
                )
        summary = page.get("Summary", {})
        return {
            "total_recommendations": len(recs),
            "estimated_total_monthly_savings_usd": round(float(summary.get("EstimatedTotalMonthlySavingsAmount", 0)), 2),
            "recommendations": sorted(recs, key=lambda r: -r["estimated_monthly_savings_usd"])[:40],
        }

    return _answer("rightsizing_recommendations", "", fetch)


@tool
def compute_optimizer_recommendations() -> dict:
    """AWS Compute Optimizer findings for EC2 instances and Auto Scaling groups, with the recommended type and saving. Needs Compute Optimizer opted in."""

    def saving(option: dict) -> float:
        return round(float(option.get("savingsOpportunity", {}).get("estimatedMonthlySavings", {}).get("value", 0)), 2)

    def fetch():
        out: dict = {"ec2": [], "auto_scaling_groups": []}
        errors: dict = {}

        def region_findings(region: str) -> None:
            co = _client("compute-optimizer", region)
            for r in _items(co.get_ec2_instance_recommendations, "instanceRecommendations", "nextToken", maxResults=100):
                best = (r.get("recommendationOptions") or [{}])[0]
                out["ec2"].append(
                    {
                        "instance_arn": r.get("instanceArn", "").rsplit("/", 1)[-1],
                        "name": r.get("instanceName"),
                        "region": region,
                        "current_type": r.get("currentInstanceType"),
                        "finding": r.get("finding"),
                        "recommended_type": best.get("instanceType"),
                        "estimated_monthly_savings_usd": saving(best),
                    }
                )
            for r in _items(co.get_auto_scaling_group_recommendations, "autoScalingGroupRecommendations", "nextToken", maxResults=100):
                best = (r.get("recommendationOptions") or [{}])[0]
                out["auto_scaling_groups"].append(
                    {
                        "name": r.get("autoScalingGroupName"),
                        "region": region,
                        "finding": r.get("finding"),
                        "current_type": r.get("currentConfiguration", {}).get("instanceType"),
                        "recommended_type": best.get("configuration", {}).get("instanceType"),
                        "estimated_monthly_savings_usd": saving(best),
                    }
                )

        for region in _regions(errors):
            _attempt(errors, region, region_findings, region)
        out["ec2"] = [r for r in out["ec2"] if r["finding"] != "OPTIMIZED"][:40]
        out["auto_scaling_groups"] = [r for r in out["auto_scaling_groups"] if r["finding"] != "OPTIMIZED"][:20]
        if errors:
            out["errors"] = errors
        return out

    return _answer("compute_optimizer_recommendations", "", fetch)


@tool
def commitment_coverage() -> dict:
    """How much of the compute and database spend is covered by Savings Plans and Reserved Instances, and how well they are used."""

    def fetch():
        ce = _client("ce")
        start, end = _last_full_month()  # the same month the cost tools report
        period = {"Start": start, "End": end}
        out: dict = {"month": start[:7]}
        try:
            coverages = ce.get_savings_plans_coverage(TimePeriod=period, Granularity="MONTHLY").get("SavingsPlansCoverages") or [{}]
            coverage = coverages[-1].get("Coverage", {})
            utilization = ce.get_savings_plans_utilization(TimePeriod=period, Granularity="MONTHLY").get("Total", {}).get("Utilization", {})
            out["savings_plans"] = {
                "coverage_pct": round(float(coverage.get("CoveragePercentage", 0)), 1),
                "covered_spend_usd": round(float(coverage.get("SpendCoveredBySavingsPlans", 0)), 2),
                "on_demand_spend_usd": round(float(coverage.get("OnDemandCost", 0)), 2),
                "utilization_pct": round(float(utilization.get("UtilizationPercentage", 0)), 1),
            }
        except AWS_ERRORS as e:
            out["savings_plans"] = {"error": _err(e)}
        out["reserved_instances"] = {}
        for service in ("Amazon Relational Database Service", "Amazon ElastiCache", "Amazon OpenSearch Service", "Amazon Elastic Compute Cloud - Compute"):
            by_service = {"Dimensions": {"Key": "SERVICE", "Values": [service]}}
            try:
                coverages = ce.get_reservation_coverage(TimePeriod=period, Granularity="MONTHLY", Filter=by_service).get("CoveragesByTime") or [{}]
                hours = coverages[-1].get("Total", {}).get("CoverageHours", {})
                total = ce.get_reservation_utilization(TimePeriod=period, Granularity="MONTHLY", Filter=by_service).get("Total", {})
                out["reserved_instances"][service] = {
                    "coverage_pct": round(float(hours.get("CoverageHoursPercentage", 0)), 1),
                    "on_demand_hours": round(float(hours.get("OnDemandHours", 0)), 0),
                    "utilization_pct": round(float(total.get("UtilizationPercentage", 0)), 1),
                }
            except AWS_ERRORS as e:
                out["reserved_instances"][service] = {"error": _err(e)}
        return out

    return _answer("commitment_coverage", "", fetch)


@tool
def idle_resources() -> dict:
    """Resources that cost money and do nothing: unattached volumes, idle IPs, old snapshots, stopped instances, load balancers without targets, gp2 volumes that could be gp3."""

    def fetch():
        cutoff = datetime.now(timezone.utc) - timedelta(days=90)
        out: dict = {
            "unattached_volumes": [], "idle_elastic_ips": 0, "old_snapshots": {"count": 0, "gb": 0},
            "stopped_instances": [], "idle_load_balancers": [], "gp2_volumes": {"count": 0, "gb": 0},
        }
        errors: dict = {}

        def unattached_volumes(ec2, region):
            for v in ec2.describe_volumes(Filters=[{"Name": "status", "Values": ["available"]}])["Volumes"]:
                out["unattached_volumes"].append(
                    {"id": v["VolumeId"], "region": region, "type": v["VolumeType"], "gb": v["Size"],
                     "monthly_cost_usd": round(v["Size"] * GB_MONTH.get(v["VolumeType"], 0.1), 2)}
                )

        def gp2_volumes(ec2, region):
            # Attached gp2 only: the unattached ones are already priced above, for deletion.
            attached_gp2 = [{"Name": "volume-type", "Values": ["gp2"]}, {"Name": "status", "Values": ["in-use"]}]
            for v in ec2.describe_volumes(Filters=attached_gp2)["Volumes"]:
                out["gp2_volumes"]["count"] += 1
                out["gp2_volumes"]["gb"] += v["Size"]

        def idle_elastic_ips(ec2, region):
            out["idle_elastic_ips"] += sum(1 for a in ec2.describe_addresses()["Addresses"] if not a.get("AssociationId"))

        def old_snapshots(ec2, region):
            for s in ec2.describe_snapshots(OwnerIds=["self"])["Snapshots"]:
                if s["StartTime"] < cutoff:
                    out["old_snapshots"]["count"] += 1
                    out["old_snapshots"]["gb"] += s["VolumeSize"]

        def stopped_instances(ec2, region):
            for res in ec2.describe_instances(Filters=[{"Name": "instance-state-name", "Values": ["stopped"]}])["Reservations"]:
                for i in res["Instances"]:
                    vols = [b["Ebs"]["VolumeId"] for b in i.get("BlockDeviceMappings", []) if "Ebs" in b]
                    out["stopped_instances"].append(
                        {"id": i["InstanceId"], "region": region, "type": i["InstanceType"], "volumes": len(vols),
                         "name": next((t["Value"] for t in i.get("Tags", []) if t["Key"] == "Name"), None)}
                    )

        def idle_load_balancers(ec2, region):
            elb = _client("elbv2", region)
            for lb in _items(elb.describe_load_balancers, "LoadBalancers", "Marker", "NextMarker"):
                tgs = elb.describe_target_groups(LoadBalancerArn=lb["LoadBalancerArn"])["TargetGroups"]
                healthy = 0
                for tg in tgs:
                    healthy += sum(
                        1 for t in elb.describe_target_health(TargetGroupArn=tg["TargetGroupArn"])["TargetHealthDescriptions"]
                        if t["TargetHealth"]["State"] == "healthy"
                    )
                if healthy == 0:
                    out["idle_load_balancers"].append({"name": lb["LoadBalancerName"], "region": region, "type": lb["Type"]})

        sections = (unattached_volumes, gp2_volumes, idle_elastic_ips, old_snapshots, stopped_instances, idle_load_balancers)
        for region in _regions(errors):
            ec2 = _client("ec2", region)
            for section in sections:  # one denied call (DescribeSnapshots, DescribeTargetHealth...) costs only its section
                _attempt(errors, section.__name__, section, ec2, region)
        out["estimates_usd_per_month"] = {
            "unattached_volumes": round(sum(v["monthly_cost_usd"] for v in out["unattached_volumes"]), 2),
            "idle_elastic_ips": round(out["idle_elastic_ips"] * IDLE_EIP_MONTH, 2),
            "old_snapshots": round(out["old_snapshots"]["gb"] * SNAPSHOT_GB_MONTH, 2),
            "idle_load_balancers": round(len(out["idle_load_balancers"]) * ALB_MONTH, 2),
            "gp2_to_gp3": round(out["gp2_volumes"]["gb"] * (GB_MONTH["gp2"] - GB_MONTH["gp3"]), 2),
        }
        # The estimates above cover every resource; the lists are truncated for the model.
        out["unattached_volumes_total"] = len(out["unattached_volumes"])
        out["stopped_instances_total"] = len(out["stopped_instances"])
        out["unattached_volumes"] = sorted(out["unattached_volumes"], key=lambda v: -v["gb"])[:40]
        out["stopped_instances"] = out["stopped_instances"][:40]
        if errors:
            out["errors"] = errors
        return out

    return _answer("idle_resources", "", fetch)


# ── storage and database tools ────────────────────────────────────────────


def _metric_avg(cw, namespace: str, metric: str, dimensions: list, errors: dict, days: int = 14) -> float | None:
    """Daily average of one CloudWatch metric over the last days; None without data or when CloudWatch is denied (recorded once)."""
    end = datetime.now(timezone.utc)
    try:
        data = cw.get_metric_statistics(
            Namespace=namespace, MetricName=metric, Dimensions=dimensions,
            StartTime=end - timedelta(days=days), EndTime=end, Period=86400, Statistics=["Average"],
        )["Datapoints"]
    except AWS_ERRORS as e:
        errors["cloudwatch"] = _err(e)
        return None
    if not data:
        return None
    return round(sum(d["Average"] for d in data) / len(data), 2)


@tool
def storage_review() -> dict:
    """S3 buckets by size and storage class, which have no lifecycle rules, and the EBS volume mix by type."""

    def fetch():
        s3 = _client("s3")
        buckets, errors, names = [], {}, []
        _attempt(errors, "s3", lambda: names.extend(b["Name"] for b in s3.list_buckets()["Buckets"]))
        classes = ("StandardStorage", "StandardIAStorage", "IntelligentTieringFAStorage", "GlacierInstantRetrievalStorage", "DeepArchiveStorage")
        inspected = names[:60]  # five CloudWatch calls per bucket; the totals say how many were covered
        for name in inspected:
            try:
                region = s3.get_bucket_location(Bucket=name).get("LocationConstraint") or "us-east-1"
            except AWS_ERRORS as e:
                errors[f"bucket {name}"] = _err(e)
                continue
            cw = _client("cloudwatch", region)
            size = {}
            for cls in classes:
                dimensions = [{"Name": "BucketName", "Value": name}, {"Name": "StorageType", "Value": cls}]
                gb = _metric_avg(cw, "AWS/S3", "BucketSizeBytes", dimensions, errors, days=3)
                if gb:
                    size[cls] = round(gb / 1e9, 1)
            try:
                s3.get_bucket_lifecycle_configuration(Bucket=name)
                lifecycle = True
            except AWS_ERRORS as e:
                # NoSuchLifecycleConfiguration means none; anything else means we could not tell.
                none = isinstance(e, ClientError) and e.response["Error"]["Code"] == "NoSuchLifecycleConfiguration"
                lifecycle = False if none else None
                if lifecycle is None:
                    errors["lifecycle"] = _err(e)
            buckets.append({"bucket": name, "region": region, "size_gb_by_class": size, "lifecycle_rules": lifecycle,
                            "total_gb": round(sum(size.values()), 1)})
        buckets.sort(key=lambda b: -b["total_gb"])
        ebs: dict = {}

        def ebs_by_type(region):
            for v in _client("ec2", region).describe_volumes()["Volumes"]:
                row = ebs.setdefault(v["VolumeType"], {"count": 0, "gb": 0})
                row["count"] += 1
                row["gb"] += v["Size"]

        for region in _regions(errors):
            _attempt(errors, f"ebs {region}", ebs_by_type, region)
        return {
            "s3_buckets_total": len(names),
            "s3_buckets_inspected": len(inspected),
            "s3_total_gb": round(sum(b["total_gb"] for b in buckets), 1),
            "s3_buckets_without_lifecycle": sum(1 for b in buckets if b["lifecycle_rules"] is False),
            "s3_buckets_lifecycle_unknown": sum(1 for b in buckets if b["lifecycle_rules"] is None),
            "s3_top_buckets": buckets[:20],
            "ebs_by_type": ebs,
            **({"errors": errors} if errors else {}),
        }

    return _answer("storage_review", "", fetch)


@tool
def database_inventory() -> dict:
    """RDS and ElastiCache instances with their class, engine, Multi-AZ, and two weeks of CPU and connection usage, to find over-provisioned or unused databases."""

    def fetch():
        out: dict = {"rds": [], "elasticache": []}
        errors: dict = {}

        def rds(region):
            cw = _client("cloudwatch", region)
            for db in _items(_client("rds", region).describe_db_instances, "DBInstances", "Marker"):
                dim = [{"Name": "DBInstanceIdentifier", "Value": db["DBInstanceIdentifier"]}]
                out["rds"].append(
                    {
                        "id": db["DBInstanceIdentifier"], "region": region, "engine": db["Engine"],
                        "class": db["DBInstanceClass"], "multi_az": db["MultiAZ"], "storage_gb": db["AllocatedStorage"],
                        "storage_type": db.get("StorageType"),
                        "avg_cpu_pct_14d": _metric_avg(cw, "AWS/RDS", "CPUUtilization", dim, errors),
                        "avg_connections_14d": _metric_avg(cw, "AWS/RDS", "DatabaseConnections", dim, errors),
                    }
                )

        def elasticache(region):
            cw = _client("cloudwatch", region)
            for c in _items(_client("elasticache", region).describe_cache_clusters, "CacheClusters", "Marker"):
                dim = [{"Name": "CacheClusterId", "Value": c["CacheClusterId"]}]
                out["elasticache"].append(
                    {
                        "id": c["CacheClusterId"], "region": region, "engine": c["Engine"],
                        "node_type": c["CacheNodeType"], "nodes": c["NumCacheNodes"],
                        "avg_cpu_pct_14d": _metric_avg(cw, "AWS/ElastiCache", "CPUUtilization", dim, errors),
                        "avg_connections_14d": _metric_avg(cw, "AWS/ElastiCache", "CurrConnections", dim, errors),
                    }
                )

        for region in _regions(errors):
            _attempt(errors, f"rds {region}", rds, region)
            _attempt(errors, f"elasticache {region}", elasticache, region)
        if errors:
            out["errors"] = errors
        return out

    return _answer("database_inventory", "", fetch)


# ── anything else: the AWS CLI, behind a read-only guardrail ──────────────


@tool(guardrails=[readonly_guard])
def aws_cli(command: str) -> dict:
    """Run one read-only AWS CLI command for anything the other tools do not cover: EKS clusters and their versions,
    NAT gateways, log group sizes and retention, RDS snapshots, CloudTrail events, what runs in a region.

    Only reads are allowed (describe-*, get-*, list-*, search-*, lookup-*, filter-*, s3 ls, help); anything else is
    blocked by a guardrail and the reason comes back as the result. No shell, one command. Keep the output small
    with --query, --max-items and filters. --region must be one of the regions in scope.

    Args:
        command: The command, for example ``aws eks list-clusters --region us-east-2``.
    """
    if SOURCE == "fixture" or OFFLINE:
        return {"error": "aws_cli is not available in fixture or offline mode"}
    regions = os.environ.get("AWS_REGIONS", "").split(",") if os.environ.get("AWS_REGIONS") else []
    asked = re.search(r"--region[= ]([\w-]+)", command)
    if regions and asked and asked.group(1) not in regions:
        return {"error": f"region {asked.group(1)} is out of scope; regions in scope: {', '.join(regions)}"}
    return run_readonly_aws(command)


# ── agents ────────────────────────────────────────────────────────────────

FINDINGS = (
    "Write findings.md: each finding with its evidence, the estimated monthly saving, "
    "how confident you are, and the action. A tool error is a data gap: report it, do not treat it as zero. "
    "Keep findings.md under about 200 lines: findings and the numbers behind them, not raw tool output."
)

compute_analyst = Agent(
    name="compute_analyst",
    model=settings.llm_model,
    instructions=(
        "You analyse the compute side of an AWS account with read-only tools: instance "
        "sizing, commitments, and idle resources. " + FINDINGS
    ),
    tools=[rightsizing_recommendations, compute_optimizer_recommendations, commitment_coverage, idle_resources, aws_cli],
    metadata={"description": "Finds compute savings: rightsizing, commitments, idle resources."},
)

storage_analyst = Agent(
    name="storage_analyst",
    model=settings.llm_model,
    instructions=(
        "You analyse the storage side of an AWS account with read-only tools: S3, EBS and "
        "snapshots. " + FINDINGS
    ),
    tools=[storage_review, idle_resources, aws_cli],
    metadata={"description": "Finds storage savings: S3 tiering and lifecycle, EBS types, snapshots."},
)

database_analyst = Agent(
    name="database_analyst",
    model=settings.llm_model,
    instructions=(
        "You analyse the databases of an AWS account with read-only tools: RDS and "
        "ElastiCache sizing, usage and reservations. " + FINDINGS
    ),
    tools=[database_inventory, commitment_coverage, aws_cli],
    metadata={"description": "Finds database savings: over-provisioned or unused instances, reservations."},
)

agent = deep_agent(
    name="cloud_cost_lead",
    model=settings.llm_model,
    instructions=(
        "You are a cloud cost analyst with read-only access to an AWS account. Write "
        "report.md for the CTO: what the account costs and where the money goes, how much "
        "can be saved, and a prioritized list of actions with the estimated monthly saving, "
        "confidence and risk of each. Use the analysts for the detail. Say plainly what you "
        "could not check and why."
    ),
    tools=[cost_by_service, cost_breakdown, cost_anomalies, trusted_advisor_cost_checks, aws_cli],
    subagents=[compute_analyst, storage_analyst, database_analyst],
    max_turns=60,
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

        out = Path("workspace") / f"cloud-cost-{handle.execution_id}"
        export_run(handle.execution_id, out)
        print(f"\nExported the workspace to {out.resolve()}")
        try:
            print("--- /report.md ---")
            print(read_run_file(handle.execution_id, "/report.md"))
        except FileNotFoundError:
            print("(no report.md)")
