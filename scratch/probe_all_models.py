import sys
sys.path.insert(0, '.')
import json
import urllib.request
import urllib.error
from qa_agent.core.env import read_ai_config, load_environment

load_environment()
cfg = read_ai_config()

models = [
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.1-pro-preview",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash-lite-tts",
    "gemma-4-26b-a4b-it",
    "gemma-4-31b-it",
]

for m in models:
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={cfg.api_key}"
    body = {
        "contents": [{"parts": [{"text": "Return JSON: {\"status\": \"ok\"}"}]}],
        "generationConfig": {"temperature": 0.2},
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            print(f"SUCCESS with {m}: HTTP {resp.status}")
            print(resp.read().decode("utf-8")[:200])
            break
    except urllib.error.HTTPError as e:
        print(f"{m}: HTTP {e.code}")
    except Exception as e:
        print(f"{m}: Error {type(e).__name__}")
