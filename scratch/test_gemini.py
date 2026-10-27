import sys
sys.path.insert(0, ".")
import urllib.request
import json
from qa_agent.core.env import load_environment, read_ai_config

load_environment()
cfg = read_ai_config()
url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent?key={cfg.api_key}"
body = {"contents": [{"parts": [{"text": "Return JSON only: {\"status\": \"ok\", \"hello\": \"world\"}"}]}]}
req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req) as resp:
    data = json.load(resp)
    print("SUCCESS! RAW RESPONSE:")
    print(data["candidates"][0]["content"]["parts"][0]["text"])
