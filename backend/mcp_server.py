"""MCP tools for the card pipeline. The logic lives in cards.py."""
import config  # noqa: F401  (must run first: loads .env and sets up TLS)

from mcp.server.fastmcp import FastMCP

import cards

mcp = FastMCP("GitHub Dev Card Generator")


@mcp.tool()
async def create_dev_card(username: str, theme: str = "auto") -> dict:
    """
    Creates and saves a dev card for a GitHub user in one step.
    Theme is one of: auto, hacker, builder, researcher, designer, open-source-hero.
    Returns {"username", "card_url", "theme"} or {"error", "code"}.
    """
    try:
        return await cards.create_card(username, theme)
    except cards.CardError as exc:
        return {"error": exc.message, "code": exc.code}


@mcp.tool()
async def scrape_github(username: str) -> dict:
    """
    Calls the GitHub REST API to fetch public profile data.
    Returns the profile, or {"error", "code"} if it could not be loaded.
    """
    try:
        return await cards.fetch_profile(username)
    except cards.CardError as exc:
        return {"error": exc.message, "code": exc.code}


@mcp.tool()
async def analyze_profile(github_data: dict) -> dict:
    """
    Analyzes GitHub data using rule-based logic and returns developer personality insights.
    Fast and reliable - no external API call needed.
    """
    return cards.analyze(github_data)


@mcp.tool()
async def generate_card_html(username: str, github_data: dict, analysis: dict) -> str:
    """
    Generates a self-contained HTML fragment for a dev card.
    """
    return cards.render_card(cards.normalize_username(username), github_data, analysis)


@mcp.tool()
async def save_card(username: str, html: str) -> str:
    """
    Saves the HTML to static/cards/{username}.html and returns the path.
    """
    return cards.save_card_html(username, html)


if __name__ == "__main__":
    mcp.run()
