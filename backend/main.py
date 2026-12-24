import asyncio
import ipaddress
import json
import logging
import math
import os
import time
import uuid
from contextlib import aclosing, asynccontextmanager
from html import escape

import config  # must run first: loads .env and sets up TLS

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from google.adk import Runner
from google.adk.memory import InMemoryMemoryService
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

import cards
from agent import github_card_agent

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

APP_NAME = "github_card_app"
USER_ID = "default_user"
# Seconds. The card is the same without the agent, so don't keep people waiting, but
# leave time for its first call, which starts the MCP server (14s seen on a busy PC).
AGENT_TIMEOUT = 30
AGENT_COOLDOWN = 300  # after a failure, skip the agent for this long
TRUSTED_PROXIES = int(os.getenv("TRUSTED_PROXIES") or 0)  # see visitor_id
VISITOR_WINDOW = 3600  # seconds
# GitHub requests per visitor per window. A card usually takes 2, so 20 and 122 cards.
VISITOR_LIMIT = 45  # GitHub allows 60 an hour without a token...
VISITOR_LIMIT_WITH_TOKEN = 250  # ...and 5000 with one

STATUS_CODES = {"invalid_username": 400, "invalid_theme": 400, "not_found": 404,
                "rate_limited": 429, "upstream": 502}
CARD_HEADERS = {
    "Content-Security-Policy": cards.CARD_CSP,
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",  # a card keeps its URL when regenerated
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await runner.close()  # stops the MCP server subprocess


app = FastAPI(title="GitHub Dev Card Generator", lifespan=lifespan)

# The bundled frontend is same-origin. List other sites in ALLOWED_ORIGINS, comma-separated.
allowed_origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
if allowed_origins:
    app.add_middleware(CORSMiddleware, allow_origins=allowed_origins,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type"])

session_service = InMemorySessionService()
runner = Runner(app_name=APP_NAME, agent=github_card_agent,
                session_service=session_service, memory_service=InMemoryMemoryService(),
                auto_create_session=True)

_agent_paused_until = 0.0
_visits: dict[str, list[list]] = {}  # visitor -> [when, GitHub requests] per card, oldest first


def visitor_id(request: Request) -> str | None:
    """The visitor's public address, or None when visitors can't be told apart.

    Behind a proxy every request comes from the proxy's private address. Set
    TRUSTED_PROXIES to how many addresses the proxies add to X-Forwarded-For, so
    the visitor's own is read from there. Earlier entries can be made up.
    """
    address = request.client.host if request.client else ""
    forwarded = [a.strip() for a in ",".join(request.headers.getlist("x-forwarded-for")).split(",") if a.strip()]
    if 0 < TRUSTED_PROXIES <= len(forwarded):
        address = forwarded[-TRUSTED_PROXIES]
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if not ip.is_global:
        return None
    return str(ip) if ip.version == 4 else str(ipaddress.ip_network((ip, 64), strict=False))


def reserve_allowance(request: Request) -> list | None:
    """Stop one visitor from using up the GitHub and Gemini allowance that everyone shares.

    Sets aside the most a card can cost. Pass the result to settle once the real cost is known.
    """
    visitor = visitor_id(request)
    if visitor is None:
        return None
    now = time.monotonic()
    for key, visits in list(_visits.items()):
        _visits[key] = [v for v in visits if now - v[0] < VISITOR_WINDOW]
        if not _visits[key]:
            del _visits[key]
    visits = _visits.setdefault(visitor, [])
    limit = VISITOR_LIMIT_WITH_TOKEN if config.github_token() else VISITOR_LIMIT
    excess = sum(cost for _, cost in visits) + cards.MAX_REQUESTS_PER_PROFILE - limit
    if excess > 0:
        for made_at, cost in visits:
            excess -= cost
            if excess <= 0:
                break
        minutes = math.ceil((made_at + VISITOR_WINDOW - now) / 60)
        raise cards.CardError("rate_limited", "You've made a lot of cards in the last hour. "
                              f"Try again in about {minutes} minute{'s' if minutes != 1 else ''}.")
    visit = [now, cards.MAX_REQUESTS_PER_PROFILE]
    visits.append(visit)
    return visit


def settle(visit: list | None, result: dict | None, wasted: int = 0) -> None:
    """Replace the reserved amount with the real one. Every card costs at least 1, for Gemini."""
    if visit:
        visit[1] = max(1, (result or {}).get("github_requests") or 0) + wasted


async def rebuild_card(request: Request, username: str, theme: str | None) -> Response | None:
    """Make a missing card again. Returns None, or a page saying why it could not be done.

    Cards are saved on this server's own disk, so a restart, a redeploy or another
    instance may not have a card that someone has already shared.
    """
    visit = result = None
    try:
        visit = reserve_allowance(request)
        result = await cards.create_card(username, theme)
        return None
    except cards.CardError as exc:
        status, message = STATUS_CODES.get(exc.code, 502), exc.message
    except Exception:
        log.exception("Unexpected error while rebuilding a card")
        status, message = 500, "This card couldn't be loaded. Try again."
    finally:
        settle(visit, result)
    return HTMLResponse(
        '<!DOCTYPE html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Card unavailable</title>'
        f'<p class="problem" style="font: 18px/1.5 system-ui, sans-serif; margin: 20vh auto; max-width: 30em; padding: 0 20px">{escape(message)}</p>',
        status_code=status, headers=CARD_HEADERS)


class CardFiles(StaticFiles):
    async def get_response(self, path, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            folder, filename = os.path.split(path)
            card = cards.parse_card_filename(filename) if folder == "cards" else None
            if exc.status_code != 404 or not card:
                raise
            problem = await rebuild_card(Request(scope), *card)
            if problem:
                return problem
            response = await super().get_response(path, scope)
        response.headers.update(CARD_HEADERS)
        return response


os.makedirs(cards.CARDS_DIR, exist_ok=True)
app.mount("/static", CardFiles(directory=os.path.dirname(cards.CARDS_DIR)), name="static")


class GenerateRequest(BaseModel):
    username: str = Field(max_length=200)
    theme: str = Field(default="auto", max_length=40)


class GenerateResponse(BaseModel):
    username: str
    card_url: str
    theme: str


def parse_tool_result(response) -> dict | None:
    """Unwrap the dict create_dev_card returned from ADK's MCP response envelope."""
    if not isinstance(response, dict) or response.get("isError"):
        return None
    candidates = [response.get("structuredContent"), response]
    for part in response.get("content") or []:
        try:
            candidates.append(json.loads(part["text"]))
        except (KeyError, TypeError, ValueError):
            pass
    for item in candidates:
        if isinstance(item, dict):
            inner = item.get("result")
            item = inner if isinstance(inner, dict) else item
            if "card_url" in item or ("error" in item and "code" in item):
                return item
    return None


async def ask_agent(username: str, theme: str) -> dict | None:
    """Have the agent create the card. Returns the tool's own result, not the model's retelling."""
    session_id = uuid.uuid4().hex  # isolated, so earlier requests can't influence this one
    message = types.Content(role="user", parts=[
        types.Part.from_text(text=f"Generate a dev card for {username} with theme {theme}")])
    try:
        async with aclosing(runner.run_async(
                user_id=USER_ID, session_id=session_id, new_message=message)) as events:
            async for event in events:
                if event.error_code:
                    raise RuntimeError(f"{event.error_code}: {event.error_message}")
                for call in event.get_function_responses():
                    if call.name == "create_dev_card":
                        return parse_tool_result(call.response)
        return None
    finally:
        await session_service.delete_session(app_name=APP_NAME, user_id=USER_ID, session_id=session_id)


async def agent_card(username: str, theme: str) -> tuple[dict | None, int]:
    """Try the agent. Returns None whenever the card should be built directly instead,
    and how many GitHub requests an answer that can't be used has cost."""
    global _agent_paused_until
    if not config.gemini_configured() or time.monotonic() < _agent_paused_until:
        return None, 0
    try:
        result = await asyncio.wait_for(ask_agent(username, theme), AGENT_TIMEOUT)
    except Exception as exc:
        log.warning("Agent unavailable, building cards directly for %ss: %s: %s",
                    AGENT_COOLDOWN, type(exc).__name__, str(exc)[:300])
        _agent_paused_until = time.monotonic() + AGENT_COOLDOWN
        return None, 0
    # Only trust a result for the card that was actually requested.
    if result and "card_url" in result and result["card_url"] != cards.card_url(username, theme):
        log.warning("Agent created %s when asked for %s", result["card_url"], username)
        return None, result.get("github_requests") or 0
    if result and result.get("code") in ("invalid_username", "invalid_theme", "not_found"):
        # The model may have garbled the request, so check it directly.
        return None, 1 if result["code"] == "not_found" else 0
    return result, 0


@app.post("/generate", response_model=GenerateResponse)
async def generate_card(request: GenerateRequest, http_request: Request):
    visit = result = None
    wasted = 0
    try:
        username = cards.normalize_username(request.username)
        theme = cards.normalize_theme(request.theme) or "auto"
        visit = reserve_allowance(http_request)
        result, wasted = await agent_card(username, theme)
        result = result or await cards.create_card(username, theme)
        if "error" in result:
            raise cards.CardError(result["code"], result["error"])
        return result
    except cards.CardError as exc:
        raise HTTPException(status_code=STATUS_CODES.get(exc.code, 502), detail=exc.message)
    except Exception:
        log.exception("Unexpected error while generating a card")
        raise HTTPException(status_code=500, detail="Something went wrong while making the card. Try again.")
    finally:
        settle(visit, result, wasted)


@app.get("/card/{username}")
async def get_card(request: Request, username: str, theme: str = "auto"):
    try:
        path = os.path.join(cards.CARDS_DIR, cards.card_filename(username, theme))
    except cards.CardError:
        raise HTTPException(status_code=404, detail="Card not found")
    if not os.path.isfile(path):
        problem = await rebuild_card(request, username, theme)
        if problem:
            return problem
    return FileResponse(path, headers=CARD_HEADERS)


@app.get("/health")
def health_check():
    if not config.gemini_configured():
        agent = "off"
    else:
        agent = "paused" if time.monotonic() < _agent_paused_until else "ready"
    return {"status": "healthy", "agent": agent}  # cards are made either way


# In Docker the frontend is a separate nginx container. When running from the
# repo, serve it here too so `python main.py` is the whole app.
FRONTEND_DIR = os.path.join(os.path.dirname(config.BASE_DIR), "frontend")
FRONTEND_FILES = {"/": "index.html", "/styles.css": "styles.css", "/app.js": "app.js"}


def _serve(path: str):
    return lambda: FileResponse(path, headers={"Cache-Control": "no-cache"})


if os.path.isfile(os.path.join(FRONTEND_DIR, "index.html")):
    for route, name in FRONTEND_FILES.items():
        app.get(route, include_in_schema=False)(_serve(os.path.join(FRONTEND_DIR, name)))
else:
    @app.get("/")
    def root():
        return {"status": "Backend is running"}


if __name__ == "__main__":
    import uvicorn
    # Only this computer can connect, unless HOST says otherwise.
    uvicorn.run(app, host=os.getenv("HOST") or "127.0.0.1", port=int(os.getenv("PORT") or 8080), proxy_headers=False)
