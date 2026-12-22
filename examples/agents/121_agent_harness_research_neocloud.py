"""121 — Agent harness: research a market and write a report for an investment banker.

The lead agent gets a short instruction, web_search, web_fetch and generate_pdf,
and one sub-agent that profiles a company. The harness supplies the rest: a
plan, a file workspace shared with the sub-agents, and the rule that long
material goes to files.

web_search, web_fetch and generate_pdf are the server's tools; no worker runs
them. The server runs the search on the agent's own model, reads a page (HTML,
PDF or text) as text, a page of lines at a time or only the lines that mention
some words, and stores the generated PDF with the run's files.

After the run, the example lists the workspace, exports it to a local folder,
prints report.md and downloads the PDF.

Requirements:
    - Conductor server with LLM support and the web_search and web_fetch tools
    - conductor.file-storage.enabled=true on the server, and its GET /api/files/{workflowId}/search listing
    - CONDUCTOR_SERVER_URL=http://localhost:8080/api as environment variable
    - CONDUCTOR_AGENT_LLM_MODEL=openai/gpt-6-luna as environment variable; web_search
      needs an OpenAI or Anthropic model

MAX_COMPANIES bounds the run; a full "find all" run takes a long time.
"""

from pathlib import Path

from conductor.ai.agents import Agent, AgentRuntime, EventType
from conductor.ai.agents.harness import agent_harness, export_run, list_run_files, read_run_file
from conductor.ai.agents.tool import pdf_tool, web_fetch_tool, web_search_tool
from conductor.client.configuration.configuration import Configuration
from conductor.client.orkes_clients import OrkesClients
from settings import settings

MAX_COMPANIES = 5

TASK = (
    "Find all the neocloud companies and prepare a detailed report for an "
    "investment banker."
)


company_profiler = Agent(
    name="company_profiler",
    model=settings.llm_model,
    instructions=(
        "You research one company for an investment banker. Write what you find "
        "to profile.md, with the source URL for every fact. Cite only pages you read "
        "with web_fetch; mark a figure you saw only in a search result as unverified. "
        "Use the company's latest disclosures as of today and give the date of every figure."
    ),
    tools=[web_search_tool(), web_fetch_tool()],
    metadata={"description": "Researches one company and writes a sourced profile."},
)

agent = agent_harness(
    name="research_lead",
    model=settings.llm_model,
    instructions=(
        "You are a research analyst. First build the full list of companies with "
        "web_search and save it to candidates.md. Then use company_profiler for the "
        f"{MAX_COMPANIES} most important ones. Write the report to report.md with sources, "
        "and say which figures could not be checked against a page that was read. "
        "Every figure must be the latest available as of today, with its date. "
        "Last, turn report.md into a PDF with generate_pdf."
    ),
    # The lead gets web_fetch too: the built-in search returns short snippets, so a list
    # page has to be opened to build the candidate list instead of searched for piecemeal.
    # generate_pdf runs on the server and stores the PDF in the run's file storage.
    tools=[web_search_tool(), web_fetch_tool(), pdf_tool()],
    subagents=[company_profiler],
    max_turns=80,
)


if __name__ == "__main__":
    # One server config for the run and for reading its files afterwards.
    config = Configuration()
    with AgentRuntime(configuration=config) as runtime:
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
        for path, entry in list_run_files(handle.execution_id, configuration=config).items():
            print(f"  /{path}  {entry.size} bytes  written by {entry.owner[:8]}")

        out = Path("workspace") / f"research-{handle.execution_id}"
        export_run(handle.execution_id, out, configuration=config)
        print(f"\nExported the workspace to {out.resolve()}")
        try:
            print("--- /report.md ---")
            print(read_run_file(handle.execution_id, "/report.md", configuration=config))
        except FileNotFoundError:
            print("(no report.md)")

        # The PDF is a file of the run, but not a workspace file: download it by its handle.
        files = OrkesClients(configuration=config).get_file_client()
        out.mkdir(parents=True, exist_ok=True)
        for meta in files.iter_files(handle.execution_id):
            if (meta.file_name or "").endswith(".pdf"):
                pdf = out / Path(meta.file_name).name  # the name comes from the server: keep it inside out
                pdf.write_bytes(files.download_bytes(handle.execution_id, meta.file_handle_id))
                print(f"\nPDF {meta.file_handle_id} saved to {pdf.resolve()}")
