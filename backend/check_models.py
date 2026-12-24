"""Check that the Gemini API key works and the configured model is available."""
import os
import sys

import config  # must run first: loads .env and sets up TLS

from google import genai


def main() -> int:
    api_key = config.gemini_api_key()
    if not api_key:
        print("Please set GOOGLE_API_KEY in backend/.env")
        return 1

    print("Testing Gemini Developer API with API key...")
    try:
        # Explicit, so GOOGLE_GENAI_USE_VERTEXAI can't redirect this check.
        client = genai.Client(api_key=api_key, vertexai=False)
        names = [model.name.removeprefix("models/") for model in client.models.list()]
    except Exception as e:
        print(f"Error listing models: {e}")
        return 1

    print(f"Successfully connected! Found {len(names)} models.")
    wanted = os.getenv("GEMINI_MODEL") or "gemini-2.5-flash"
    if wanted not in names:
        print(f"Warning: the agent's model '{wanted}' is not in the list. Set GEMINI_MODEL to one of:")
        for name in names:
            print(f"  {name}")
        return 1
    print(f"The agent's model '{wanted}' is available.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
