"""RAG Agent — indexing documents and answering from them.

Mirrors the RAG ADK sample.

Demonstrates:
    - One tool that stores documents and one that searches them
    - Tools that share data through a database, because each tool runs in its own worker
      process and can't share Python variables

The ADK example uses Conductor's vector search tasks, which a Strands agent can't call.
This one uses SQLite full-text search, so it needs no vector database but matches words
rather than meaning.

Runs as: translated.
"""

import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime

from example_model import make_model


DATABASE = Path(tempfile.gettempdir()) / "strands-rag-example.db"

DOCUMENTS = [
    {
        "docId": "auth-guide",
        "text": (
            "API Authentication Guide. To authenticate API requests, include an "
            "Authorization header with a Bearer token. Tokens can be generated from "
            "the Settings > API Keys page in the dashboard. Tokens expire after 30 "
            "days and must be rotated. Service accounts can use long-lived tokens "
            "by enabling the 'non-expiring' option. Rate limits are applied per-token: "
            "1000 requests/minute for standard tokens, 5000 for enterprise tokens."
        ),
    },
    {
        "docId": "workflow-tasks",
        "text": (
            "Workflow Task Types. Conductor supports several task types: SIMPLE tasks "
            "are executed by workers polling for work. HTTP tasks make REST API calls "
            "directly from the server. INLINE tasks run JavaScript expressions for "
            "lightweight data transformations. SUB_WORKFLOW tasks invoke another workflow "
            "as a child. FORK_JOIN_DYNAMIC tasks execute multiple tasks in parallel. "
            "SWITCH tasks provide conditional branching based on expressions. WAIT tasks "
            "pause execution until an external signal is received."
        ),
    },
    {
        "docId": "error-handling",
        "text": (
            "Error Handling and Retries. Tasks support configurable retry policies. "
            "Set retryCount to the number of retry attempts (default 3). retryLogic can "
            "be FIXED, EXPONENTIAL_BACKOFF, or LINEAR_BACKOFF. retryDelaySeconds sets "
            "the base delay between retries. Tasks can be marked as optional: true so "
            "workflow execution continues even if they fail. Use timeoutSeconds to set "
            "a maximum execution time. The timeoutPolicy can be RETRY, TIME_OUT_WF, or "
            "ALERT_ONLY. Failed tasks populate reasonForIncompletion with error details."
        ),
    },
    {
        "docId": "agent-configuration",
        "text": (
            "Agent Configuration. Agents are defined with a name, model, instructions, "
            "and tools. The model field uses the format 'provider/model_name', e.g. "
            "'openai/gpt-4o' or 'anthropic/claude-sonnet-5'. Instructions can be "
            "a string or a PromptTemplate referencing a stored prompt. Tools can be "
            "@tool-decorated Python functions, http_tool for REST APIs, mcp_tool for "
            "MCP servers, or agent_tool to wrap another agent as a callable tool. "
            "Set max_turns to limit the agent's reasoning loop (default 25)."
        ),
    },
    {
        "docId": "vector-search-setup",
        "text": (
            "Vector Search Setup. To enable RAG capabilities, configure a vector database "
            "in application-rag.properties. Supported backends: pgvectordb (PostgreSQL with "
            "pgvector extension), pineconedb (Pinecone cloud), and mongodb_atlas (MongoDB "
            "Atlas Vector Search). For pgvector, install the extension with "
            "'CREATE EXTENSION vector' and set the JDBC connection string. Embedding "
            "dimensions default to 1536 (matching text-embedding-3-small). Supported "
            "distance metrics: cosine (default), euclidean, and inner_product. HNSW "
            "indexing is recommended for production workloads."
        ),
    },
    {
        "docId": "multi-agent-patterns",
        "text": (
            "Multi-Agent Patterns. SequentialAgent runs sub-agents in order, passing "
            "state via output_key. ParallelAgent runs sub-agents concurrently and "
            "aggregates results. LoopAgent repeats a sub-agent up to max_iterations "
            "times, useful for iterative refinement. For dynamic routing, use a router "
            "agent or handoff conditions (OnTextMention, OnToolResult, OnCondition). "
            "The swarm strategy enables peer-to-peer agent delegation. Use "
            "allowed_transitions to constrain which agents can hand off to which."
        ),
    },
    {
        "docId": "webhook-events",
        "text": (
            "Webhook and Event Configuration. Conductor supports webhook-based task "
            "completion via WAIT tasks. Configure event handlers with action types: "
            "complete_task, fail_task, or update_variables. Event payloads are matched "
            "by event name and optionally filtered by expression. For real-time updates, "
            "use the streaming API (SSE) at /api/agent/stream/{executionId}. Events "
            "include: tool_start, tool_end, llm_start, llm_end, agent_start, agent_end, "
            "and token events for incremental output."
        ),
    },
    {
        "docId": "guardrails",
        "text": (
            "Guardrails. Guardrails validate LLM outputs before they reach the user. "
            "RegexGuardrail matches patterns in block mode (reject if matched) or allow "
            "mode (reject if not matched). LLMGuardrail uses a secondary LLM to evaluate "
            "outputs against a policy. Custom @guardrail functions can implement arbitrary "
            "validation logic. Guardrails support on_fail actions: raise (stop execution), "
            "retry (ask the LLM to try again, up to max_retries), or fix (replace output "
            "with a corrected version). Guardrails can be applied at input or output position."
        ),
    },
]


def connect():
    db = sqlite3.connect(DATABASE, timeout=10)
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(doc_id UNINDEXED, text)")
    return db


@tool
def index_document(doc_id: str, text: str) -> dict:
    """Store a document in the product documentation knowledge base.

    Args:
        doc_id: The document's id. An existing document with this id is replaced.
        text: The document's full text.
    """
    with closing(connect()) as db, db:
        db.execute("DELETE FROM docs WHERE doc_id = ?", (doc_id,))
        db.execute("INSERT INTO docs VALUES (?, ?)", (doc_id, text))
    return {"indexed": doc_id}


@tool
def search_knowledge_base(query: str, max_results: int = 5) -> dict:
    """Search the product documentation knowledge base.

    Args:
        query: Words to look for.
        max_results: The most documents to return.
    """
    words = re.findall(r"\w+", query)
    if not words:
        return {"query": query, "documents": []}
    match = " OR ".join(f'"{word}"' for word in words)
    with closing(connect()) as db:
        rows = db.execute(
            "SELECT doc_id, text FROM docs WHERE docs MATCH ? ORDER BY rank LIMIT ?", (match, max_results)
        ).fetchall()
    return {"query": query, "documents": [{"doc_id": doc_id, "text": text} for doc_id, text in rows]}


agent = Agent(
    name="strands_rag_assistant",
    model=make_model(),
    system_prompt=(
        "You are a product support assistant with access to the documentation "
        "knowledge base.\n\n"
        "When the user asks you to index or store documents:\n"
        "1. Use index_document for EACH document provided\n"
        "2. Use the document id and text exactly as given\n"
        "3. Confirm each document was indexed\n\n"
        "When the user asks a question:\n"
        "1. ALWAYS search the knowledge base first using search_knowledge_base\n"
        "2. If relevant documents are found, use them to provide an accurate answer\n"
        "3. If no relevant documents are found, say so honestly\n\n"
        "Always cite which documents (by id) you used in your answer."
    ),
    tools=[index_document, search_knowledge_base],
)


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        print("=== Phase 1: indexing documents ===")
        lines = ["Please index the following documents into the knowledge base:"]
        for doc in DOCUMENTS:
            lines.append(f"Document id: {doc['docId']}\nText: {doc['text']}")
        runtime.run(agent, "\n\n".join(lines)).print_result()

        print("\n=== Phase 2: searching the knowledge base ===")
        for question in (
            "How do I authenticate my API requests? What are the rate limits?",
            "What retry policies are available for failed tasks?",
            "How do I set up vector search with PostgreSQL?",
            "What multi-agent patterns does the framework support?",
            "How do guardrails work and what happens when validation fails?",
        ):
            print(f"\n--- {question}")
            runtime.run(agent, question).print_result()
