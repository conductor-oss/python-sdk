"""Keep a conversation across runs with a Strands session manager, run as passthrough.

The worker passes the run's session_id to the factory, which hands it to the session
manager. Runs that share a session_id share the conversation.
"""

import sys
import tempfile
from pathlib import Path

from strands import Agent
from strands.session.file_session_manager import FileSessionManager

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model

SESSIONS = Path(tempfile.gettempdir()) / "strands-sessions"


def build_agent(session_id=None):
    session_manager = FileSessionManager(session_id=session_id, storage_dir=str(SESSIONS)) if session_id else None
    return Agent(name="strands_assistant", model=make_model(), session_manager=session_manager)


agent = strands_agent(build_agent, name="strands_assistant")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "My name is Priya.", session_id="user-42").print_result()
        runtime.run(agent, "What's my name?", session_id="user-42").print_result()
