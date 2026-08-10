import asyncio
import os
import json
from mcp_server import scrape_github, analyze_profile, generate_card_html, save_card
from dotenv import load_dotenv

# Load from .env file, do not hardcode
load_dotenv()

async def test_end_to_end():
    username = "torvalds"
    print(f"--- 1. Scraping GitHub for '{username}' ---")
    github_data = await scrape_github(username)
    if "error" in github_data:
        print(f"FAILED: scrape_github: {github_data['error']}")
        return

    print("--- 2. Analyzing Profile with Gemini ---")
    analysis = await analyze_profile(github_data)
    if not analysis or "developer_vibe" not in analysis:
        print(f"FAILED: analyze_profile: {analysis}")
        return
    
    print(f"Developer Vibe: {analysis.get('developer_vibe')}")
    print(f"Card Theme: {analysis.get('card_theme')}")

    print("--- 3. Generating HTML Card ---")
    html = await generate_card_html(username, github_data, analysis)
    if not html:
        print("FAILED: generate_card_html")
        return
    print("HTML Card generated successfully (length: " + str(len(html)) + ")")

    print("--- 4. Saving Card ---")
    url = await save_card(username, html)
    print(f"Card saved to: {url}")
    
    print("\n--- TEST COMPLETE: SUCCESS ---")

if __name__ == "__main__":
    asyncio.run(test_end_to_end())
