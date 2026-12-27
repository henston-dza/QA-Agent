import sys
sys.path.insert(0, '.')
import json, urllib.request
from qa_agent.core.env import read_ai_config, load_environment
from qa_agent.logic.reasoning import GoogleReasoner

load_environment()
cfg = read_ai_config()

for m in ['gemma-4-26b-a4b-it', 'gemma-4-31b-it']:
    r = GoogleReasoner(cfg.api_key, m)
    body = {
        "contents": [{"parts": [{"text": "Return JSON only: [{\"id\": 1}]"}]}],
        "generationConfig": {"temperature": 0.2},
    }
    try:
        res = r._request(body)
        print(f"Model {m}:", res.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text"))
    except Exception as e:
        print(f"Model {m} error:", e)
