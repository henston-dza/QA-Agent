import sys
sys.path.insert(0, '.')
import json
from qa_agent.core.env import read_ai_config, load_environment
from qa_agent.logic.reasoning import GoogleReasoner

load_environment()
cfg = read_ai_config()

r = GoogleReasoner(cfg.api_key, 'gemini-3.6-flash')
body = {
    "contents": [{"parts": [{"text": "Return JSON only: [{\"id\": 1}]"}]}],
    "generationConfig": {"temperature": 0.2},
}
res = r._request(body)
print("gemini-3.6-flash response:\n", json.dumps(res, indent=2))
