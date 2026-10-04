import os
from dotenv import load_dotenv

load_dotenv()
os.environ.pop("GOOGLE_GENAI_USE_VERTEXAI", None)

api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
if not api_key:
    print("Please set GOOGLE_API_KEY in backend/.env")
    exit(1)

from google import genai
client = genai.Client(api_key=api_key)

print("Testing Gemini Developer API with API key...")

try:
    models = list(client.models.list())
    print(f"Successfully connected! Found {len(models)} models.")
    for model in models[:5]:
        print(f"Model Name: {model.name}")
except Exception as e:
    print(f"Error listing models: {e}")

