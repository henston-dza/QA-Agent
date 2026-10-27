import sys
sys.path.insert(0, '.')
import json
import urllib.request
import urllib.error
from qa_agent.core.env import read_ai_config, load_environment

load_environment()
cfg = read_ai_config()

endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash:generateContent?key={cfg.api_key}"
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
    with urllib.request.urlopen(req, timeout=30) as resp:
        print("SUCCESS: HTTP", resp.status)
        print(resp.read().decode("utf-8")[:300])
except urllib.error.HTTPError as e:
    print("HTTP", e.code, e.read().decode("utf-8")[:300])
except Exception as e:
    print("Error:", e)
