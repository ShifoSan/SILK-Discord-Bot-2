import os

from google import genai
from google.genai import types

MODEL_ID = "gemma-4-31b-it"
PERSONA = (
    "You are S.I.L.K., a witty, helpful, and slightly chaotic AI assistant living in a Discord server. "
    "Keep answers concise (under 2000 chars). Be cool."
)

_client = None
_warned = False


def get_client():
    global _client, _warned
    if _client is not None:
        return _client

    api_key = os.getenv("GEMINI_API_KEY")
    if api_key:
        _client = genai.Client(api_key=api_key)
        return _client

    if not _warned:
        _warned = True
        print("Warning: GEMINI_API_KEY not found. Brain module will fail.")
    return None


async def get_response(prompt: str) -> str:
    client = get_client()
    if not client:
        return "My brain is missing (API Key not found)!"

    # Manual system prompting: Prepend persona to user prompt
    full_prompt = f"System: {PERSONA}\nUser: {prompt}"

    try:
        response = client.models.generate_content(
            model=MODEL_ID,
            contents=full_prompt,
            config=types.GenerateContentConfig(
                temperature=0.8
            ),
        )
        if response.text:
            return response.text
        return "I have no words... literally."
    except Exception as e:
        error_str = str(e).lower()
        if "blocked" in error_str or "safety" in error_str:
            return "My safety filters blocked that response. Try asking nicely! 🤖"
        print(f"GenAI Error: {e}")
        # Debug Mode: Return actual error to Discord
        return f"⚠️ API Error: {e}"
