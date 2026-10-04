import os
import re
import json
import logging
from dotenv import load_dotenv

load_dotenv()
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from google.adk import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.memory import InMemoryMemoryService
from agent import github_card_agent

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="GitHub Dev Card Generator")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])

session_service = InMemorySessionService()
memory_service = InMemoryMemoryService()
runner = Runner(app_name="github_card_app", agent=github_card_agent,
                session_service=session_service, memory_service=memory_service,
                auto_create_session=True)

static_path = os.path.join(os.path.dirname(__file__), "static")
cards_path = os.path.join(static_path, "cards")
os.makedirs(cards_path, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_path), name="static")


class GenerateRequest(BaseModel):
    username: str

class GenerateResponse(BaseModel):
    username: str
    card_url: str


def extract_card_url(text: str) -> str | None:
    """Pull /static/cards/xxx.html from whatever the agent returned."""
    text = text.strip().strip("'").strip('"')
    if text.startswith("/static/cards/") and text.endswith(".html"):
        return text
    # Fallback to finding the path if it's embedded in other text
    match = re.search(r"/static/cards/[\w\-\.]+\.html", text)
    return match.group(0) if match else None


@app.get("/")
def root():
    return {"status": "Backend is running"}


@app.post("/generate", response_model=GenerateResponse)
async def generate_card(request: GenerateRequest):
    username = request.username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="Username is required")

    try:
        from google.genai import types
        content = types.Content(role="user",
            parts=[types.Part.from_text(text=f"Generate a dev card for {username}")])

        final_response = ""
        async for event in runner.run_async(
            user_id="default_user",
            session_id=f"session_{username}",
            new_message=content
        ):
            log.info(f"EVENT is_final={event.is_final_response()}")
            if event.is_final_response() and event.content and event.content.parts:
                for part in event.content.parts:
                    if hasattr(part, "text") and part.text:
                        final_response = part.text.strip()
                        log.info(f"Final response text: {final_response[:200]}")
                        break

        if not final_response:
            # Check if file was saved anyway
            card_file = os.path.join(cards_path, f"{username}.html")
            if os.path.exists(card_file):
                return GenerateResponse(username=username, card_url=f"/static/cards/{username}.html")
            raise HTTPException(status_code=500, detail="Agent produced no response")

        # Check if agent returned a structured error
        if "error" in final_response.lower():
            try:
                err_data = json.loads(final_response)
                if isinstance(err_data, dict) and "error" in err_data:
                    raise HTTPException(status_code=404, detail=err_data["error"])
            except json.JSONDecodeError:
                pass

        card_url = extract_card_url(final_response)
        if not card_url:
            card_file = os.path.join(cards_path, f"{username}.html")
            if os.path.exists(card_file):
                card_url = f"/static/cards/{username}.html"
            else:
                log.error(f"Could not extract URL from: {final_response}")
                raise HTTPException(status_code=400,
                    detail=f"Card generation error: {final_response[:200]}")

        return GenerateResponse(username=username, card_url=card_url)

    except HTTPException:
        raise
    except Exception as e:
        log.exception(f"Unexpected error for {username}: {e}")
        raise HTTPException(status_code=500, detail=f"Generation failed: {str(e)}")


@app.get("/card/{username}")
async def get_card(username: str):
    file_path = os.path.join(cards_path, f"{username}.html")
    if os.path.exists(file_path):
        return FileResponse(file_path)
    raise HTTPException(status_code=404, detail="Card not found")


@app.get("/health")
def health_check():
    return {"status": "healthy"}


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8080))
    uvicorn.run(app, host="0.0.0.0", port=port)
