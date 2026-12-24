import os
import sys

import config  # must run first: loads .env and sets up TLS

from google.adk import Agent
from google.adk.tools import McpToolset
from google.adk.tools.mcp_tool import StdioConnectionParams
from google.genai import types
from mcp import StdioServerParameters

mcp_server_path = os.path.join(config.BASE_DIR, "mcp_server.py")

mcp_toolset = McpToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command=sys.executable,
            args=[mcp_server_path],
            env={**os.environ},
        ),
        # The default is 5s, which a cold start can exceed.
        timeout=30,
    ),
    # The agent only needs the one-step tool. Profile text and card HTML stay on
    # the server, so a bio cannot give the model instructions and the model
    # cannot alter the numbers or markup.
    tool_filter=["create_dev_card"],
)

github_card_agent = Agent(
    name="github_card_agent",
    model=os.getenv("GEMINI_MODEL") or "gemini-2.5-flash",
    generate_content_config=types.GenerateContentConfig(
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(initial_delay=1, attempts=3),
        ),
    ),
    instruction="""
    You are a GitHub dev card generator.
    Call 'create_dev_card' exactly once with the username and theme from the request.
    Pass both exactly as given. If no theme is given, use "auto".

    If the tool returns a card_url, reply with ONLY that path, like: /static/cards/username.html
    If the tool returns an error, reply with ONLY the error message.
    """,
    tools=[mcp_toolset],
)
