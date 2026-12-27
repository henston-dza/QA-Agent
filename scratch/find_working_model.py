import sys
sys.path.insert(0, '.')
import json
import urllib.request
import urllib.error
from qa_agent.core.env import read_ai_config, load_environment

load_environment()
cfg = read_ai_config()

candidates = [
    "gemini-3.5-flash",
    "gemini-3.7-flash",
    "gemini-flash-latest",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
]

for model in candidates:
    for prefix in ["", "models/"]:
        m_name = f"{prefix}{model}"
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{m_name}:generateContent?key={cfg.api_key}"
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
            with urllib.request.urlopen(req, timeout=10) as resp:
                print(f"SUCCESS with {m_name}: HTTP {resp.status}")
                print(resp.read().decode("utf-8")[:200])
                sys.exit(0)
        except urllib.error.HTTPError as e:
            print(f"{m_name}: HTTP {e.code}")
        except Exception as e:
            print(f"{m_name}: Error {e}")
