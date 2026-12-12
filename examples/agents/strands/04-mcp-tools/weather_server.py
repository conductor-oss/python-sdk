"""A small MCP server for the MCP example, served over stdio."""

from mcp.server.mcpserver import MCPServer

server = MCPServer("weather")


@server.tool()
def get_forecast(city: str) -> str:
    """Get tomorrow's forecast for a city."""
    return f"Tomorrow in {city}: sunny, 24 C."


if __name__ == "__main__":
    server.run()
