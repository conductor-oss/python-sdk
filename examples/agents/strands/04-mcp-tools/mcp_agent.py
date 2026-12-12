"""A Strands agent with MCP tools, run as passthrough.

MCP clients hold a live connection, so an agent that uses them can't be translated. The
worker builds the agent, and its MCP connection, for every task.
"""

import sys
from pathlib import Path

from mcp import StdioServerParameters, stdio_client
from strands import Agent
from strands.tools.mcp import MCPClient

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from example_model import make_model

SERVER = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).with_name("weather_server.py"))])


def build_agent():
    weather = MCPClient(lambda: stdio_client(SERVER))
    return Agent(name="strands_mcp_weather", model=make_model(), tools=[weather])


agent = strands_agent(build_agent, name="strands_mcp_weather")

if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(agent, "What's tomorrow's forecast for Lisbon?").print_result()
