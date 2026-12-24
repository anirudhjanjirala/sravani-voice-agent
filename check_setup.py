"""Phase 0 check: verify Python, packages, .env API key, and Gemini v1beta access."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def main() -> int:
    print(f"Python version: {sys.version.split()[0]}")
    if sys.version_info < (3, 11):
        print("ERROR: Python 3.11+ is required.")
        return 1

    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        print("ERROR: .env file not found. Copy .env.example to .env and add GEMINI_API_KEY.")
        return 1

    load_dotenv(env_path)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "gemini-live-1").strip()

    if not api_key or api_key == "your_gemini_api_key_here":
        print("ERROR: GEMINI_API_KEY is missing or still set to the placeholder in .env.")
        return 1

    print(f"GEMINI_API_KEY found (length={len(api_key)}, masked).")
    print(f"Configured model: {model}")

    try:
        from google import genai
    except ImportError:
        print("ERROR: google-genai is not installed. Run: pip install -r requirements.txt")
        return 1

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    try:
        info = client.models.get(model=model)
        print(f"OK: Connected to Gemini API v1beta. Model found: {info.name}")
        return 0
    except Exception as exc:
        print(f"ERROR: Could not verify model '{model}' via v1beta: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
