import sys
sys.path.insert(0, ".")
import json
from qa_agent.core.env import load_environment, read_ai_config
from qa_agent.logic.reasoning import GoogleReasoner

load_environment()
cfg = read_ai_config()

class ModernGoogleReasoner(GoogleReasoner):
    def __init__(self, api_key: str, model: str) -> None:
        super().__init__(api_key, model or "gemini-3.8-flash")
        self.endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"

    def _ask_json(self, instructions: str, payload: dict) -> object | None:
        if not self.available:
            return None
        body = {
            "contents": [{"parts": [{"text": f"{instructions}\n\n{json.dumps(payload)}"}]}],
            "generationConfig": {"temperature": 0.2}
        }
        result = self._request(body)
        print("Raw result from _request:", result)
        if not isinstance(result, dict):
            return None
        candidates = result.get("candidates") or []
        if not candidates:
            return None
        text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
        print("Raw text:", text)
        return self._parse_json_text(text)

r = ModernGoogleReasoner(cfg.api_key, "gemini-3.8-flash")
res = r._ask_json("Return JSON only: an array with two numbers [10, 20]", {})
print("Parsed JSON:", res)
