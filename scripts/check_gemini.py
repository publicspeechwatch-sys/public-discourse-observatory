"""One manual deployment check; never print credentials or provider response bodies."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request


def main():
    config = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8"))
    model = config["ai"]["model"]
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        print("GEMINI_API_KEY is missing from GitHub Secrets.")
        return 1
    if model not in config["ai"]["free_model_allowlist"] or not re.fullmatch(r"[a-z0-9.-]+", model):
        print("Configured model is outside the project's allowlist.")
        return 1
    body = {
        "contents": [{"role": "user", "parts": [{"text": 'Return only this JSON object: {"ready":true}'}]}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 128},
    }
    request = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read(1_000_000))
        parts = result.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
        if json.loads(text) != {"ready": True}:
            raise ValueError("Unexpected result")
    except urllib.error.HTTPError as error:
        # Provider messages can contain request data. Emit only the HTTP status.
        print(f"Gemini check failed: HTTP {error.code}. No retries or model changes were made.")
        return 1
    except (urllib.error.URLError, TimeoutError, OSError):
        print("Gemini check failed: network or timeout error. No retries were made.")
        return 1
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        print("Gemini returned an unexpected response. Response body was not logged.")
        return 1
    print(f"Gemini generation succeeded for configured model {model}; Secret is usable.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
