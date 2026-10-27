import sys
sys.path.insert(0, '.')
import json, urllib.request, urllib.error
from qa_agent.core.env import read_ai_config, load_environment

load_environment()
cfg = read_ai_config()

# Read the list of models
endpoint = f"https://generativelanguage.googleapis.com/v1beta/models?key={cfg.api_key}"
req = urllib.request.Request(endpoint)
data = json.loads(urllib.request.urlopen(req, timeout=10).read().decode('utf-8'))
models = [m['name'] for m in data.get('models', []) if 'generateContent' in m.get('supportedGenerationMethods', [])]

for full_name in models:
    name = full_name.replace('models/', '')
    test_url = f"https://generativelanguage.googleapis.com/v1beta/models/{name}:generateContent?key={cfg.api_key}"
    body = {
        "contents": [{"parts": [{"text": "Return JSON: {\"status\": \"ok\"}"}]}],
        "generationConfig": {"temperature": 0.2},
    }
    req2 = urllib.request.Request(test_url, data=json.dumps(body).encode('utf-8'), headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(req2, timeout=6) as resp:
            content = json.loads(resp.read().decode('utf-8'))
            parts = content.get('candidates', [{}])[0].get('content', {}).get('parts', [])
            modality = parts[0].get('modality', 'TEXT') if parts else 'EMPTY'
            has_text = 'text' in parts[0] if parts else False
            if has_text:
                print(f"ACTIVE TEXT MODEL: {name}")
    except urllib.error.HTTPError as e:
        if e.code != 404 and e.code != 429:
            print(f"{name}: HTTP {e.code}")
    except Exception:
        pass
