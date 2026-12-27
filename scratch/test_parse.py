import sys
sys.path.insert(0, '.')
import json
from qa_agent.core.env import read_ai_config, load_environment
from qa_agent.logic.reasoning import GoogleReasoner

load_environment()
cfg = read_ai_config()

r = GoogleReasoner(cfg.api_key, 'gemma-4-26b-a4b-it')
body = {
    "contents": [{"parts": [{"text": "Return JSON only: [{\"id\": \"FUNC-AI-01\", \"title\": \"Test\"}]"}]}],
    "generationConfig": {"temperature": 0.2},
}
res = r._request(body)
text = res['candidates'][0]['content']['parts'][0]['text']
print("Raw text:\n", text)
parsed = r._parse_json_text(text)
print("Parsed:\n", parsed)
