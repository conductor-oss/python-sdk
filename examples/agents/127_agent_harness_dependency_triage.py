"""127 — Agent harness: triage the known vulnerabilities in a repository's dependencies.

Give it a GitHub repository. It clones the repository, lists the Python packages with
known vulnerabilities (OSV), and for each one answers what a scanner cannot: does it
reach users' installs, does the code use the vulnerable part, how risky is the
upgrade, and how soon to fix it. The result is report.md, with the evidence for each
answer: dependency chains, advisories, and file and line of every use it cites.

The scan is a tool (deterministic); the model does the judging. Each vulnerable
package needs advisories, changelogs and code read, does not depend on the others,
and only its verdict is needed, so the agent can hand packages to delegates.

Usage:
    python 127_agent_harness_dependency_triage.py [https://github.com/<owner>/<repo> | /path/to/local/repo]

The repository defaults to conductor-oss/python-sdk. Python (poetry.lock) and Java
(Gradle: the runtime classpath of one module) are supported. A local path makes a
clean clone of what is committed there, for a private repository. The Gradle scan runs
the repository's Gradle wrapper and build scripts, which are code: scan a Gradle build
only if you trust the repository.

Requirements:
    - Conductor server with LLM support, file storage and the web tools enabled
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable
    - git and ripgrep (rg) on the machine that runs the workers; network access to
      github.com and api.osv.dev; for a Gradle build, a JDK the build accepts
"""

import sys

from _repo_tools import clone_repo, read_repo_file, scan_dependencies, search_repo, who_requires
from conductor.ai.agents import AgentRuntime, EventType, TokenUsageTermination
from conductor.ai.agents.harness import agent_harness, list_run_files, read_run_file
from conductor.ai.agents.tool import web_fetch_tool
from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from settings import settings

DEFAULT_REPO = "https://github.com/conductor-oss/python-sdk"

agent = agent_harness(
    name="dependency_triage",
    model=settings.llm_model,
    instructions=(
        "You triage the known vulnerabilities in a repository's dependencies for its maintainers.\n"
        "1. Clone the repository with clone_repo and scan it with scan_dependencies, once; keep "
        "its result in a file and hand each delegate the part it needs. For a Gradle build, scan "
        "the module that is deployed, such as the server; called without module, the tool lists "
        "the modules.\n"
        "2. For each vulnerable package answer four questions. Packages from one library, such "
        "as h2 and hpack, may be answered together.\n"
        "   a. Does it reach users' installs? Use what the scan says about groups and scope, and "
        "who_requires for a transitive package. A package only in a dev group is installed by the "
        "repository's developers, not its users; an optional one only with the extra that brings "
        "it in; on a server's runtime classpath, a driver or client is used only when that "
        "backend is configured.\n"
        "   b. Does the code use the vulnerable part? Read each advisory with web_fetch at "
        "https://api.osv.dev/v1/vulns/<id> to learn which function, feature or setting is "
        "affected, then search the code with search_repo and read it with read_repo_file. Give "
        "file and line for every use you cite, and say no use was found only after searching. "
        "Count a use as affected only if the input that triggers the flaw can come from someone "
        "other than the operator, such as a request, a peer server or a file a user supplies; "
        "values from the operator's own configuration do not count.\n"
        "   c. How risky is the upgrade? The lowest version that fixes it, breaking changes on "
        "the way (release notes or changelog), and whether the code uses what changed; for a "
        "transitive package, which declared dependency has to move.\n"
        "   d. Verdict: fix now (reaches users and the affected part is used), fix in the next "
        "release (reaches users or developers, but the affected part is not used or the trigger "
        "is unlikely), or not affected (record only: the affected part is not used and the "
        "package reaches only developers); the version to move to and what to change.\n"
        "3. Write report.md: first a table sorted by verdict (package, version, reaches users, "
        "vulnerable part used, fixed version, verdict), then a section per package with the "
        "evidence for each answer. Mark what you could not confirm as unverified."
    ),
    tools=[clone_repo, scan_dependencies, who_requires, read_repo_file, search_repo, web_fetch_tool()],
    delegate=True,
    max_turns=80,
    # Each package can take several pages of advisories and changelogs; cap the whole run.
    termination=TokenUsageTermination(max_total_tokens=20_000_000),
)


def print_tree(workflows, execution_id: str, indent: int = 0) -> None:
    wf = workflows.get_workflow(execution_id, include_tasks=True)
    calls = sum(1 for t in wf.tasks or [] if t.task_type in ("search_repo", "read_repo_file", "WEB_FETCH", "who_requires"))
    print(f"  {'    ' * indent}{wf.workflow_name}  {execution_id[:8]}  {wf.status}  ({calls} reads and searches)")
    for task in wf.tasks or []:
        if task.task_type == "SUB_WORKFLOW" and task.sub_workflow_id:
            print_tree(workflows, task.sub_workflow_id, indent + 1)


if __name__ == "__main__":
    repo_url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_REPO
    config = Configuration()
    with AgentRuntime(configuration=config) as runtime:
        handle = runtime.start(agent, f"Triage the vulnerable dependencies of {repo_url}.")
        print(f"Started: {handle.execution_id}\n")

        for event in handle.stream():
            if event.type == EventType.TOOL_CALL and event.tool_name in ("clone_repo", "scan_dependencies", "harness_delegate"):
                print(f"  [tool_call] {event.tool_name}({str(event.args)[:100]})")
            elif event.type == EventType.DONE:
                print(f"\nDone: {str(event.output)[:300]}")

        print("\nExecutions:")
        print_tree(OrkesClients(configuration=config).get_workflow_client(), handle.execution_id)

        print("\nWorkspace files:")
        for path, entry in list_run_files(handle.execution_id, configuration=config).items():
            print(f"  /{path}  {entry.size} bytes")
        try:
            print("--- report.md ---")
            print(read_run_file(handle.execution_id, "/report.md", configuration=config))
        except FileNotFoundError:
            print("(no report.md)")
