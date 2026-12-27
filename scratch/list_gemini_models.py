import sys
sys.path.insert(0, '.')
import json
import urllib.request
import urllib.error
from qa_agent.core.env import read_ai_config, load_environment

load_environment()
cfg = read_ai_config()

endpoint = f"https://generativelanguage.googleapis.com/v1beta/models?key={cfg.api_key}"
req = urllib.request.Request(endpoint)
try:
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode('utf-8'))
        models = data.get('models', [])
        print(f"Total available models: {len(models)}")
        for m in models:
            methods = m.get('supportedGenerationMethods', [])
            if 'generateContent' in methods:
                print(m.get('name'))
except Exception as e:
    print("Error:", e)
