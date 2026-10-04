import os
import sys
from dotenv import load_dotenv

load_dotenv()

from google.genai import types
from google.adk import Agent
from google.adk.tools import McpToolset
from mcp import StdioServerParameters

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
mcp_server_path = os.path.join(BASE_DIR, "mcp_server.py")

if not os.path.exists(mcp_server_path):
    raise FileNotFoundError(f"mcp_server.py not found at: {mcp_server_path}")

mcp_toolset = McpToolset(
    connection_params=StdioServerParameters(
        command=sys.executable,
        args=[mcp_server_path],
        env={**os.environ}
    )
)

github_card_agent = Agent(
    name="github_card_agent",
    model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
    generate_content_config=types.GenerateContentConfig(
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(initial_delay=1, attempts=3),
        ),
    ),
    instruction="""
    You are a GitHub dev card generator. Follow these steps in order:
    1. Call 'scrape_github' with the username.
    2. Call 'analyze_profile' with the result from step 1.
    3. Call 'generate_card_html' with the username, result from step 1, and result from step 2.
    4. Call 'save_card' with the username and HTML from step 3.

    CRITICAL: Your final message must contain ONLY the raw URL path returned by save_card.
    No markdown, no explanation, no formatting. Just the path like: /static/cards/username.html
    """,
    tools=[mcp_toolset]
)
