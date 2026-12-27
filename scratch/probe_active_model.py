import sys
sys.path.insert(0, '.')
import json, urllib.request, urllib.error
from qa_agent.core.env import read_ai_config, load_environment

load_environment()
cfg = read_ai_config()

test_models = [
    'gemini-3.1-pro-preview',
    'gemini-3.5-flash-lite',
    'gemini-3.1-flash-lite',
    'gemini-2.5-flash-lite',
    'gemini-3.6-flash',
    'gemini-3.7-flash',
    'gemini-3.8-flash-lite-tts',
    'gemma-4-26b-a4b-it',
    'gemma-4-31b-it',
]

for m in test_models:
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={cfg.api_key}"
    body = {
        "contents": [{"parts": [{"text": "Respond JSON: {\"status\": \"ok\"}"}]}],
        "generationConfig": {"temperature": 0.2},
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            print(f"{m}: SUCCESS {resp.status}")
            sys_exit = True
            break
    except urllib.error.HTTPError as e:
        print(f"{m}: HTTP {e.code}")
    except Exception as e:
        print(f"{m}: Error {type(e).__name__}")
