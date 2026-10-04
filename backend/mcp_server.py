import os
import json
import httpx
from mcp.server.fastmcp import FastMCP
from dotenv import load_dotenv
from collections import Counter
from google import genai

load_dotenv()

# Initialize FastMCP server
mcp = FastMCP("GitHub Dev Card Generator")

# Configure Gemini client safely if needed
api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
use_vertex = os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in ("true", "1")
gemini_client = None
try:
    if api_key and not use_vertex:
        gemini_client = genai.Client(api_key=api_key)
    elif use_vertex:
        gemini_client = genai.Client(
            vertexai=True,
            project=os.getenv("GOOGLE_CLOUD_PROJECT"),
            location=os.getenv("GOOGLE_CLOUD_LOCATION")
        )
except Exception:
    gemini_client = None

@mcp.tool()
async def scrape_github(username: str) -> dict:
    """
    Calls the GitHub REST API to fetch public profile data.
    """
    username = username.strip().lstrip("@")
    if not username:
        return {"error": "Username cannot be empty"}

    headers = {
        "User-Agent": "GitHub-DevCard-Generator/1.0",
        "Accept": "application/vnd.github.v3+json"
    }
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if token and not token.startswith("your_"):
        headers["Authorization"] = f"Bearer {token}"
    
    async with httpx.AsyncClient(headers=headers, timeout=15.0) as http_client:
        # Fetch user profile
        user_resp = await http_client.get(f"https://api.github.com/users/{username}")
        
        # If token was invalid/expired, retry without authorization
        if user_resp.status_code == 401 and "Authorization" in headers:
            headers.pop("Authorization", None)
            user_resp = await http_client.get(
                f"https://api.github.com/users/{username}",
                headers=headers
            )

        if user_resp.status_code == 404:
            return {"error": f"GitHub user '{username}' was not found."}
        elif user_resp.status_code == 403:
            return {"error": "GitHub API rate limit exceeded. Please configure a valid GITHUB_TOKEN."}
        elif user_resp.status_code != 200:
            return {"error": f"GitHub API error: HTTP {user_resp.status_code}"}

        user_data = user_resp.json()
        
        # Fetch repos
        repos_resp = await http_client.get(
            f"https://api.github.com/users/{username}/repos?sort=updated&per_page=30",
            headers=headers
        )
        repos_data = repos_resp.json() if repos_resp.status_code == 200 and isinstance(repos_resp.json(), list) else []
        
        # Process repos
        top_repos = sorted(repos_data, key=lambda r: r.get("stargazers_count", 0), reverse=True)[:6]
        processed_repos = [
            {
                "name": r.get("name", "Untitled"),
                "stars": r.get("stargazers_count", 0),
                "language": r.get("language") or "Code",
                "description": r.get("description") or ""
            } for r in top_repos
        ]
        
        # Aggregate languages
        languages = [r["language"] for r in repos_data if r.get("language")]
        language_counts = Counter(languages).most_common(5)
        
        return {
            "name": user_data.get("name") or username,
            "bio": user_data.get("bio") or "",
            "location": user_data.get("location") or "",
            "avatar_url": user_data.get("avatar_url") or "",
            "public_repos": user_data.get("public_repos", 0),
            "followers": user_data.get("followers", 0),
            "top_repos": processed_repos,
            "most_used_languages": [lang for lang, count in language_counts]
        }

@mcp.tool()
async def analyze_profile(github_data: dict) -> dict:
    """
    Analyzes GitHub data using rule-based logic and returns developer personality insights.
    Fast and reliable - no external API call needed.
    """
    languages = github_data.get("most_used_languages", [])
    repos = github_data.get("top_repos", [])
    followers = github_data.get("followers", 0)
    public_repos = github_data.get("public_repos", 0)
    bio = github_data.get("bio") or ""

    # Determine card theme based on languages
    lang_set = set(l.lower() for l in languages if l)
    if lang_set & {"c", "c++", "assembly", "rust"}:
        theme = "hacker"
    elif lang_set & {"r", "jupyter notebook", "matlab", "scala"}:
        theme = "researcher"
    elif lang_set & {"css", "scss", "figma", "html"}:
        theme = "designer"
    elif followers > 500 or public_repos > 50:
        theme = "open-source-hero"
    else:
        theme = "builder"

    # Build developer vibe
    top_lang = languages[0] if languages else "code"
    if followers > 1000:
        vibe = f"A prolific {top_lang} developer with a massive following who shapes the open-source world."
    elif public_repos > 30:
        vibe = f"A passionate builder who ships constantly — {public_repos} public repos and counting."
    elif bio:
        vibe = f"{bio[:80]}{'...' if len(bio) > 80 else ''}"
    else:
        vibe = f"A focused {top_lang} developer crafting solutions one commit at a time."

    # Fun fact based on top repo
    top_repo = repos[0] if repos else None
    if top_repo and top_repo["stars"] > 1000:
        fun_fact = f"Their repo '{top_repo['name']}' has {top_repo['stars']:,} stars — serious street cred."
    elif top_repo:
        fun_fact = f"Most active on '{top_repo['name']}' — their go-to project."
    else:
        fun_fact = "Prefers to let the code do the talking."

    return {
        "developer_vibe": vibe,
        "top_skills": languages[:3] if languages else ["Python", "JavaScript", "Git"],
        "fun_fact": fun_fact,
        "card_theme": theme
}

@mcp.tool()
async def generate_card_html(username: str, github_data: dict, analysis: dict) -> str:
    """
    Generates a self-contained HTML string for a beautiful dev card.
    """
    theme = analysis.get("card_theme", "builder")
    themes = {
        "hacker": {"bg": "#0d1117", "text": "#00ff41", "accent": "#008f11"},
        "builder": {"bg": "#f6f8fa", "text": "#24292f", "accent": "#0969da"},
        "researcher": {"bg": "#ffffff", "text": "#1a1a1a", "accent": "#6e40c9"},
        "designer": {"bg": "#fff5f5", "text": "#d03535", "accent": "#bf3989"},
        "open-source-hero": {"bg": "#f0fff4", "text": "#1a7f37", "accent": "#2da44e"}
    }
    t = themes.get(theme, themes["builder"])
    
    skills_html = "".join([f'<span class="badge">{s}</span>' for s in analysis.get("top_skills", [])])
    repos_html = "".join([
        f'<div class="repo"><strong>{r["name"]}</strong> ★{r["stars"]}<br><small>{r["description"] or ""}</small></div>'
        for r in github_data.get("top_repos", [])[:3]
    ])

    html = f"""
    <div class="dev-card" style="background: {t['bg']}; color: {t['text']}; border: 2px solid {t['accent']}; padding: 20px; border-radius: 15px; font-family: sans-serif; width: 350px;">
        <style>
            .dev-card .badge {{ background: {t['accent']}; color: white; padding: 2px 8px; border-radius: 10px; font-size: 0.8em; margin-right: 5px; }}
            .dev-card .repo {{ margin-top: 10px; font-size: 0.9em; border-left: 3px solid {t['accent']}; padding-left: 10px; }}
            .dev-card img {{ border-radius: 50%; width: 80px; border: 3px solid {t['accent']}; }}
            .dev-card h2 {{ margin: 10px 0 5px 0; }}
            .dev-card .vibe {{ font-style: italic; margin-bottom: 15px; display: block; }}
        </style>
        <div style="text-align: center;">
            <img src="{github_data.get('avatar_url')}" alt="avatar">
            <h2>{github_data.get('name')}</h2>
            <span class="vibe">{analysis.get('developer_vibe')}</span>
        </div>
        <div>
            {skills_html}
        </div>
        <div style="margin-top: 15px;">
            <strong>Repos:</strong> {github_data.get('public_repos')} | <strong>Followers:</strong> {github_data.get('followers')}
        </div>
        <div style="margin-top: 15px;">
            <strong>Top Projects:</strong>
            {repos_html}
        </div>
        <div style="margin-top: 15px; font-size: 0.8em; text-align: right; opacity: 0.7;">
            {analysis.get('fun_fact')}
        </div>
    </div>
    """
    return html

@mcp.tool()
async def save_card(username: str, html: str) -> str:
    """
    Saves the HTML to static/cards/{username}.html and returns the path.
    """
    file_path = f"static/cards/{username}.html"
    full_path = os.path.join(os.path.dirname(__file__), file_path)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    
    # Wrap in a full HTML document if it's just a fragment
    full_html = f"<!DOCTYPE html><html><body style='background:#0d1117; display:flex; justify-content:center; align-items:center; height:100vh;'>{html}</body></html>"
    
    with open(full_path, "w", encoding="utf-8") as f:
        f.write(full_html)
    
    return f"/static/cards/{username}.html"

if __name__ == "__main__":
    mcp.run()
