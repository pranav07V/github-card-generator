"""Core card pipeline: fetch a GitHub profile, analyze it, render it, save it.

Everything GitHub returns is written by strangers, so it is treated as untrusted:
text is escaped on render and usernames are validated before touching the disk.
"""
import asyncio
import logging
import math
import os
import re
import time
import uuid
from collections import Counter
from html import escape

import httpx

import config

log = logging.getLogger(__name__)

CARDS_DIR = os.path.join(config.BASE_DIR, "static", "cards")
GITHUB_API = "https://api.github.com"
REPOS_PER_PAGE = 100
MAX_REPO_PAGES = 5
TOP_REPOS = 6
MAX_REQUESTS_PER_PROFILE = 1 + MAX_REPO_PAGES + 1  # the user, their repos, one search
PROFILE_TTL = 600  # seconds to reuse a profile, so repeat cards cost no GitHub requests
MAX_PROFILES = 500

# Sent with every saved card. Cards need inline styles and remote avatars, never scripts.
CARD_CSP = (
    "default-src 'none'; img-src https: data:; style-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'; "
    "sandbox allow-same-origin allow-popups allow-popups-to-escape-sandbox"
)

SANS = "ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
MONO = "ui-monospace, 'Cascadia Code', 'SF Mono', Menlo, Consolas, monospace"

THEMES = {
    "hacker": {
        "page": "#05080a", "bg": "#0d1117", "text": "#d7fbe0", "muted": "#7fb18f",
        "accent": "#3ddc6d", "on_accent": "#04140a", "line": "#1f3a29", "font": MONO,
    },
    "builder": {
        "page": "#e9edf2", "bg": "#ffffff", "text": "#1c2430", "muted": "#596575",
        "accent": "#0b5cc4", "on_accent": "#ffffff", "line": "#dbe1e9", "font": SANS,
    },
    "researcher": {
        "page": "#ebe8f2", "bg": "#fdfcff", "text": "#221c33", "muted": "#655d78",
        "accent": "#6034b3", "on_accent": "#ffffff", "line": "#e1dbee", "font": SANS,
    },
    "designer": {
        "page": "#f6e6e4", "bg": "#fff9f7", "text": "#3a1a22", "muted": "#7d5760",
        "accent": "#b3265f", "on_accent": "#ffffff", "line": "#f0d8d8", "font": SANS,
    },
    "open-source-hero": {
        "page": "#e3eee6", "bg": "#fbfffc", "text": "#12291b", "muted": "#4f6a59",
        "accent": "#157038", "on_accent": "#ffffff", "line": "#d3e5d9", "font": SANS,
    },
}

LANGUAGE_THEMES = {
    "hacker": {"c", "c++", "assembly", "rust", "zig"},
    "researcher": {"r", "jupyter notebook", "matlab", "scala", "julia"},
    "designer": {"css", "scss", "figma", "html"},
}

# Letters, digits, hyphens; underscores appear in enterprise-managed accounts.
USERNAME_RE = re.compile(r"[A-Za-z0-9_-]{1,39}")
PROFILE_URL_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/+", re.IGNORECASE)
WINDOWS_RESERVED = {"con", "prn", "aux", "nul",
                    *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}


class CardError(Exception):
    """A failure with a message that is safe to show to the person using the app."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# --- Usernames and paths ---------------------------------------------------

def normalize_username(raw: str) -> str:
    """Accept 'name', '@name' or a github.com profile URL; return the bare username."""
    value = str(raw or "").strip()
    url = PROFILE_URL_RE.match(value)
    if url:
        parts = re.split(r"[?#]", value[url.end():], maxsplit=1)[0].split("/")
        # github.com/orgs/<name>/people and github.com/sponsors/<name> are about <name>.
        value = parts[1] if parts[0].lower() in ("orgs", "sponsors") and parts[1:] and parts[1] else parts[0]
    value = value.removeprefix("@")
    if not value:
        raise CardError("invalid_username", "Enter a GitHub username.")
    if not USERNAME_RE.fullmatch(value):
        raise CardError(
            "invalid_username",
            "That isn't a valid GitHub username. Use up to 39 letters, numbers or hyphens.",
        )
    return value


def normalize_theme(theme: str | None) -> str | None:
    """Return a known theme name, or None when the theme should be picked automatically."""
    if not theme or theme == "auto":
        return None
    if theme not in THEMES:
        raise CardError("invalid_theme", f"Unknown theme. Choose one of: auto, {', '.join(THEMES)}.")
    return theme


def card_filename(username: str, theme: str | None = None) -> str:
    """GitHub usernames are case-insensitive, so one account always maps to one file."""
    stem = normalize_username(username).lower()
    if stem in WINDOWS_RESERVED:
        stem += "~"  # 'con.html' and friends are device names on Windows
    theme = normalize_theme(theme)
    return f"{stem}.{theme}.html" if theme else f"{stem}.html"


def parse_card_filename(filename: str) -> tuple[str, str | None] | None:
    """Undo card_filename. None if card_filename could not have produced this name."""
    stem, _, theme = filename.removesuffix(".html").partition(".")
    username = stem.removesuffix("~")
    try:
        return (username, theme or None) if card_filename(username, theme) == filename else None
    except CardError:
        return None


def card_url(username: str, theme: str | None = None) -> str:
    return f"/static/cards/{card_filename(username, theme)}"


# --- Coercion helpers (tool input may come from a model, so types can be off) ---

def _int(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _text(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0] or text[:limit]
    return cut.rstrip(" ,.;:-") + "…"


def _dicts(value) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _strings(value) -> list[str]:
    return [_text(v) for v in value if isinstance(v, str) and v.strip()] if isinstance(value, list) else []


def _https(url) -> str:
    return url if isinstance(url, str) and url.startswith("https://") else ""


# --- Fetch -----------------------------------------------------------------

def _rate_limit_error(resp: httpx.Response) -> CardError:
    if not config.github_token():
        log.warning("GitHub rate limit hit. Set GITHUB_TOKEN to raise it from 60 to 5000 requests/hour.")
    seconds = _int(resp.headers.get("retry-after"))
    if not seconds and resp.headers.get("x-ratelimit-reset"):
        seconds = max(0, _int(resp.headers["x-ratelimit-reset"]) - int(time.time()))
    minutes = math.ceil(seconds / 60)
    wait = f"in about {minutes} minute{'s' if minutes != 1 else ''}" if minutes else "in a little while"
    return CardError("rate_limited", f"GitHub's request limit has been reached. Try again {wait}.")


def _read_json(resp: httpx.Response, expected: type):
    if resp.status_code == 429 or (resp.status_code == 403 and (
            resp.headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in resp.headers
            or "rate limit" in resp.text.lower())):
        raise _rate_limit_error(resp)
    if resp.status_code != 200:
        log.error("GitHub returned HTTP %s for %s", resp.status_code, resp.request.url)
        raise CardError("upstream", f"GitHub returned an unexpected response (HTTP {resp.status_code}). Try again shortly.")
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, expected):
        raise CardError("upstream", "GitHub returned a response that couldn't be read. Try again shortly.")
    return data


async def _search_top_repos(client: httpx.AsyncClient, username: str) -> list[dict]:
    """The account's own public repos with the most stars, or [] if GitHub's search is unavailable."""
    try:
        resp = await client.get(f"{GITHUB_API}/search/repositories", params={
            "q": f"user:{username} is:public", "sort": "stars", "order": "desc", "per_page": TOP_REPOS})
        return _dicts(_read_json(resp, dict).get("items"))
    except (httpx.HTTPError, CardError) as exc:
        log.warning("Repo search failed, using recently pushed repos: %r", exc)
        return []


async def fetch_profile(raw_username: str) -> dict:
    username = normalize_username(raw_username)
    headers = {"User-Agent": "GitHub-DevCard-Generator/1.0", "Accept": "application/vnd.github+json"}
    token = config.github_token()

    try:
        async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
            if token:
                client.headers["Authorization"] = f"Bearer {token}"
            profile_url = f"{GITHUB_API}/users/{username}"
            resp = await client.get(profile_url)
            if resp.status_code == 401 and token:
                log.warning("GITHUB_TOKEN was rejected; continuing without it.")
                del client.headers["Authorization"]
                resp = await client.get(profile_url)
            if resp.status_code == 404:
                raise CardError("not_found", f"No GitHub user named “{username}” was found.")
            user = _read_json(resp, dict)

            pages = min(math.ceil(_int(user.get("public_repos")) / REPOS_PER_PAGE), MAX_REPO_PAGES)
            responses = await asyncio.gather(*(
                client.get(f"{profile_url}/repos",
                           params={"sort": "pushed", "per_page": REPOS_PER_PAGE, "page": page})
                for page in range(1, pages + 1)
            ))
            repos = [repo for r in responses for repo in _dicts(_read_json(r, list))]

            # The pages above stop at the most recently pushed 500, which can miss the famous ones.
            all_listed = _int(user.get("public_repos")) <= REPOS_PER_PAGE * MAX_REPO_PAGES
            searched = [] if all_listed else await _search_top_repos(client, username)
    except httpx.TimeoutException:
        raise CardError("upstream", "GitHub took too long to respond. Try again.") from None
    except httpx.HTTPError as exc:
        log.error("Could not reach GitHub: %r", exc)
        raise CardError("upstream", "Couldn't reach GitHub. Check the server's connection and try again.") from exc

    # Forks are other people's work; only use them when there is nothing else.
    own = [r for r in repos if not r.get("fork")] or searched or repos
    top = sorted(searched or own, key=lambda r: _int(r.get("stargazers_count")), reverse=True)[:TOP_REPOS]
    languages = Counter(r["language"] for r in own if r.get("language")).most_common(5)
    login = user.get("login") or username

    return {
        "login": login,
        "type": user.get("type") or "User",
        "name": _text(user.get("name")) or login,
        "bio": _text(user.get("bio")),
        "location": _text(user.get("location")),
        "avatar_url": user.get("avatar_url") or "",
        "created_at": user.get("created_at") or "",
        "public_repos": _int(user.get("public_repos")),
        "followers": _int(user.get("followers")),
        "top_repos": [
            {
                "name": r.get("name") or "Untitled",
                "stars": _int(r.get("stargazers_count")),
                "language": r.get("language") or "",
                "description": _text(r.get("description")),
            } for r in top
        ],
        "own_repos": max(sum(not r.get("fork") for r in repos), len(searched)),
        "github_requests": 1 + pages + (not all_listed),
        "top_repos_complete": bool(all_listed or searched),
        "most_used_languages": [lang for lang, _ in languages],
    }


# lower-case username -> (when, profile or a "not found" error), oldest first
_profiles: dict[str, tuple[float, dict | CardError]] = {}
_lookups: dict[str, asyncio.Task] = {}  # lookups still running, so nobody asks twice at the same moment


async def _look_up(key: str, username: str) -> dict | CardError:
    try:
        outcome = await fetch_profile(username)
    except CardError as exc:
        if exc.code != "not_found":  # other failures may be over in a moment
            raise
        outcome = exc
    _profiles.pop(key, None)
    _profiles[key] = (time.monotonic(), outcome)
    while len(_profiles) > MAX_PROFILES:
        del _profiles[next(iter(_profiles))]
    return outcome


async def recent_profile(username: str) -> tuple[dict, int]:
    """Return the profile, reusing a recent one, and how many GitHub requests this call caused."""
    key = username.lower()
    looked_up_at, outcome = _profiles.get(key, (0.0, None))
    started = False
    if outcome is None or time.monotonic() - looked_up_at >= PROFILE_TTL:
        if key not in _lookups:
            started = True
            _lookups[key] = asyncio.create_task(_look_up(key, username))
            _lookups[key].add_done_callback(lambda _: _lookups.pop(key, None))
        # Shielded: one person giving up must not cancel it for the others.
        outcome = await asyncio.shield(_lookups[key])
    if isinstance(outcome, CardError):
        raise CardError(outcome.code, outcome.message)
    return outcome, outcome["github_requests"] if started else 0


# --- Analyze ---------------------------------------------------------------

def analyze(data: dict) -> dict:
    languages = _strings(data.get("most_used_languages"))
    repos = _dicts(data.get("top_repos"))
    followers = _int(data.get("followers"))
    public_repos = _int(data.get("public_repos"))
    bio = _text(data.get("bio"))
    top_lang = languages[0] if languages else ""

    # Languages are ordered by use, so the most-used one with a matching theme wins.
    theme = next((name for lang in languages[:3] for name, group in LANGUAGE_THEMES.items()
                  if lang.lower() in group), None)
    if theme is None:
        theme = "open-source-hero" if followers > 500 or public_repos > 50 else "builder"

    # Say only what the data shows, and prefer the person's own words. Forks are not their work.
    own_repos = _int(data.get("own_repos", public_repos))
    only_forks = bool(repos) and own_repos == 0 and "own_repos" in data
    if only_forks:
        top_lang = ""
    language = f"{top_lang} " if top_lang else ""
    year = _text(data.get("created_at"))[:4]
    if bio:
        vibe = _shorten(bio, 120)
    elif data.get("type") == "Organization":
        vibe = f"An organization building in the open{f', mostly in {top_lang}' if top_lang else ''}."
    elif followers > 1000:
        article = "An" if top_lang[:1].lower() in tuple("aeiou") else "A"
        vibe = f"{article} {language}developer with {followers:,} people following their work."
    elif own_repos > 30:
        more = "+" if public_repos > REPOS_PER_PAGE * MAX_REPO_PAGES else ""  # not all were listed
        vibe = f"A builder with {own_repos:,}{more} public repos of their own and counting."
    elif only_forks:
        vibe = "Exploring other people's projects on GitHub."
    elif top_lang:
        vibe = f"A focused {top_lang} developer crafting solutions one commit at a time."
    else:
        vibe = f"On GitHub since {year}." if year.isdigit() else "A GitHub user."

    if repos:
        name, stars = _text(repos[0].get("name")) or "Untitled", _int(repos[0].get("stars"))
        if only_forks:
            fun_fact = f"Has a copy of '{name}'."
        elif stars > 1000:
            fun_fact = f"Their repo '{name}' has {stars:,} stars — serious street cred."
        elif stars:
            label = "Most-starred" if data.get("top_repos_complete", True) else "Popular"
            fun_fact = f"{label} project: '{name}' with {stars:,} star{'s' if stars != 1 else ''}."
        else:
            fun_fact = f"Recently working on '{name}'."
    else:
        fun_fact = "Prefers to let the code do the talking."

    return {
        "developer_vibe": vibe,
        "top_skills": languages[:3],
        "fun_fact": fun_fact,
        "card_theme": theme,
    }


# --- Render ----------------------------------------------------------------

def render_card(username: str, data: dict, analysis: dict) -> str:
    """Return a self-contained HTML fragment for the card."""
    e = lambda value: escape(_text(value), quote=True)
    t = THEMES.get(analysis.get("card_theme"), THEMES["builder"])
    login = _text(data.get("login")) or username
    name = _text(data.get("name")) or login
    profile = f"https://github.com/{login}" if USERNAME_RE.fullmatch(login) else ""

    avatar_url = _https(data.get("avatar_url"))
    avatar = (f'<img class="avatar" src="{e(avatar_url)}" alt="" width="72" height="72">' if avatar_url
              else f'<span class="avatar initial" aria-hidden="true">{e(name[:1].upper())}</span>')
    handle = f"@{e(login)}"
    if profile:
        handle = f'<a href="{e(profile)}" target="_blank" rel="noopener noreferrer">{handle}</a>'
    location = f'<span class="where">{e(data.get("location"))}</span>' if _text(data.get("location")) else ""

    stats = [(f"{_int(data.get('public_repos')):,}", "Repositories"),
             (f"{_int(data.get('followers')):,}", "Followers")]
    year = _text(data.get("created_at"))[:4]
    if len(year) == 4 and year.isdigit():
        stats.append((year, "Joined"))
    stats_html = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for value, label in stats)

    skills = "".join(f"<li>{e(s)}</li>" for s in _strings(analysis.get("top_skills")))
    skills_html = f'<ul class="langs" aria-label="Most used languages">{skills}</ul>' if skills else ""

    rows = []
    for repo in _dicts(data.get("top_repos"))[:3]:
        repo_name = _text(repo.get("name")) or "Untitled"
        label = e(repo_name)
        if profile and re.fullmatch(r"[\w.-]+", repo_name, re.ASCII):
            label = f'<a href="{e(profile)}/{e(repo_name)}" target="_blank" rel="noopener noreferrer">{label}</a>'
        desc = f'<p>{e(repo.get("description"))}</p>' if _text(repo.get("description")) else ""
        stars = _int(repo.get("stars"))
        rows.append(f'<li class="repo"><div><strong>{label}</strong>'
                    f'<span class="stars" aria-label="{stars:,} stars">★ {stars:,}</span></div>{desc}</li>')
    repos_html = (f'<ul class="repos">{"".join(rows)}</ul>' if rows
                  else '<p class="none">No public repositories yet.</p>')
    fact = f'<footer>{e(analysis.get("fun_fact"))}</footer>' if _text(analysis.get("fun_fact")) else ""
    vibe = f'<p class="vibe">{e(analysis.get("developer_vibe"))}</p>' if _text(analysis.get("developer_vibe")) else ""

    return f"""<article class="dev-card">
<style>
body {{ background: {t['page']}; }}
.dev-card, .dev-card * {{ box-sizing: border-box; margin: 0; padding: 0; }}
.dev-card {{ width: 100%; max-width: 420px; padding: 28px; background: {t['bg']}; color: {t['text']}; border: 1px solid {t['line']}; border-top: 6px solid {t['accent']}; border-radius: 14px; font: 15px/1.5 {t['font']}; overflow-wrap: anywhere; }}
.dev-card a {{ color: inherit; text-decoration: none; }}
.dev-card a:hover, .dev-card a:focus-visible {{ text-decoration: underline; text-underline-offset: 3px; }}
.dev-card ul {{ list-style: none; }}
.dev-card header {{ display: flex; align-items: center; gap: 16px; }}
.dev-card header > div {{ min-width: 0; }}
.dev-card .avatar {{ flex: none; width: 72px; height: 72px; border-radius: 50%; background: {t['line']}; object-fit: cover; }}
.dev-card .initial {{ display: grid; place-items: center; font-size: 30px; font-weight: 700; color: {t['accent']}; }}
.dev-card h1 {{ font-size: 22px; line-height: 1.25; font-weight: 700; letter-spacing: -0.01em; }}
.dev-card .handle {{ color: {t['muted']}; font-size: 14px; }}
.dev-card .where::before {{ content: "·"; margin: 0 6px; }}
.dev-card .vibe {{ margin-top: 18px; }}
.dev-card dl {{ display: flex; gap: 28px; margin-top: 20px; padding: 14px 0; border-block: 1px solid {t['line']}; }}
.dev-card dl div {{ display: flex; flex-direction: column-reverse; }}
.dev-card dt {{ color: {t['muted']}; font-size: 12px; }}
.dev-card dd {{ font-size: 19px; line-height: 1.3; font-weight: 700; font-variant-numeric: tabular-nums; }}
.dev-card .langs {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 18px; }}
.dev-card .langs li {{ padding: 3px 10px; border-radius: 6px; background: {t['accent']}; color: {t['on_accent']}; font-size: 12.5px; font-weight: 600; }}
.dev-card .repos {{ margin-top: 18px; display: grid; gap: 14px; }}
.dev-card .repo > div {{ display: flex; justify-content: space-between; align-items: baseline; gap: 12px; }}
.dev-card .stars {{ flex: none; color: {t['accent']}; font-size: 13px; font-weight: 600; font-variant-numeric: tabular-nums; }}
.dev-card .repo p {{ color: {t['muted']}; font-size: 13.5px; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }}
.dev-card .none {{ margin-top: 18px; color: {t['muted']}; }}
.dev-card footer {{ margin-top: 20px; padding-top: 14px; border-top: 1px solid {t['line']}; color: {t['muted']}; font-size: 13px; }}
</style>
<header>{avatar}<div><h1>{e(name)}</h1><p class="handle">{handle}{location}</p></div></header>
{vibe}
<dl>{stats_html}</dl>
{skills_html}
{repos_html}
{fact}
</article>"""


# --- Save ------------------------------------------------------------------

def save_card_html(username: str, html: str, theme: str | None = None) -> str:
    """Write the card and return its URL path. Readers never see a half-written file."""
    filename = card_filename(username, theme)
    if not re.match(r"\s*(<!doctype|<html)", html, re.IGNORECASE):
        html = (
            '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"<title>{escape(normalize_username(username))} · GitHub dev card</title>\n"
            "<style>body { margin: 0; min-height: 100vh; min-height: 100dvh; box-sizing: border-box; "
            "padding: 24px 16px; display: grid; place-items: center; background: #0d1117; }</style>\n"
            f"</head>\n<body>\n{html}\n</body>\n</html>\n"
        )
    os.makedirs(CARDS_DIR, exist_ok=True)
    target = os.path.join(CARDS_DIR, filename)
    temp = f"{target}.{uuid.uuid4().hex}.tmp"
    try:
        with open(temp, "w", encoding="utf-8", errors="replace") as f:
            f.write(html)
        for attempt in range(5):
            try:
                os.replace(temp, target)
                break
            except PermissionError:  # Windows: someone is reading the old card right now
                if attempt == 4:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    return card_url(username, theme)


async def create_card(raw_username: str, theme: str | None = None) -> dict:
    """Run the whole pipeline and describe the saved card."""
    username = normalize_username(raw_username)
    theme = normalize_theme(theme)
    data, github_requests = await recent_profile(username)
    analysis = analyze(data)
    if theme:
        analysis["card_theme"] = theme
    url = save_card_html(username, render_card(username, data, analysis), theme)
    return {"username": data["login"], "card_url": url, "theme": analysis["card_theme"],
            "github_requests": github_requests}
