import os
from dotenv import load_dotenv
load_dotenv()

from google.genai import types
from google.adk import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.memory import InMemoryMemoryService
from agent import github_card_agent

session_service = InMemorySessionService()
memory_service = InMemoryMemoryService()

runner = Runner(
    app_name="github_card_app",
    agent=github_card_agent,
    session_service=session_service,
    memory_service=memory_service,
    auto_create_session=True
)

content = types.Content(role="user", parts=[types.Part.from_text(text="Generate a dev card for torvalds")])

for event in runner.run(
    user_id="default_user",
    session_id="test_user",
    new_message=content
):
    print("EVENT: is_final_response =", event.is_final_response())
    if event.is_final_response() and event.content and event.content.parts:
        for part in event.content.parts:
            if hasattr(part, "text") and part.text:
                print("CONTENT:", part.text)

