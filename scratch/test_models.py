import sys
sys.path.insert(0, '.')
import json
import urllib.request
import urllib.error
from qa_agent.core.env import read_ai_config, load_environment

load_environment()
cfg = read_ai_config()

candidate_models = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
]

for model in candidate_models:
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={cfg.api_key}"
    body = {
        "contents": [{"parts": [{"text": "Respond with JSON: {\"status\": \"ok\"}"}]}],
        "generationConfig": {"temperature": 0.2},
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(f"Model {model}: SUCCESS {resp.status}")
            content = resp.read().decode("utf-8")
            print("Response:", content[:200])
            break
    except urllib.error.HTTPError as e:
        print(f"Model {model}: HTTP {e.code}")
    except Exception as e:
        print(f"Model {model}: Error {type(e)}")
