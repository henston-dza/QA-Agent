import sys
sys.path.insert(0, '.')
import json
import urllib.request
import urllib.error
from qa_agent.core.env import read_ai_config, load_environment
from qa_agent.logic.reasoning import GoogleReasoner

load_environment()
cfg = read_ai_config()
print("AI Config:", cfg.provider, cfg.model, "Key len:", len(cfg.api_key or ""))

clean_model = (cfg.model or "gemini-3.8-flash").split("/")[-1]
endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent?key={cfg.api_key}"
body = {
    "contents": [{"parts": [{"text": "Hello, respond with JSON: {\"status\": \"ok\"}"}]}],
    "generationConfig": {"temperature": 0.2},
}
req = urllib.request.Request(
    endpoint,
    data=json.dumps(body).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    with urllib.request.urlopen(req, timeout=15) as resp:
        print("HTTP Status:", resp.status)
        content = resp.read().decode("utf-8")
        print("Response:", content[:500])
except urllib.error.HTTPError as e:
    print("HTTP Error:", e.code, e.read().decode("utf-8"))
except Exception as e:
    print("Exception:", type(e), e)
