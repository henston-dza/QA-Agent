import sys
sys.path.insert(0, '.')
import json
from qa_agent.core.env import read_ai_config, load_environment
from qa_agent.core.models import RunRequest, PageSnapshot
from qa_agent.logic.functional_planner import FunctionalPlanner
from qa_agent.logic.reasoning import GoogleReasoner

load_environment()
cfg = read_ai_config()

report_data = json.load(open('artifacts/8309980521d0/report.json'))
raw_pages = report_data.get('pages', [])
pages = [PageSnapshot(**p) for p in raw_pages]

req = RunRequest(**report_data['request'])
req.ai_metadata = {}

reasoner = GoogleReasoner(cfg.api_key, 'gemini-3.6-flash')
planner = FunctionalPlanner(req, pages)
base = planner._generate_baseline_suite()

# Let's inspect what _ask_json returns with the exact prompt
observations = []
for p in (pages or [])[:6]:
    interactive_list = []
    for el in (getattr(p, "interactive_elements", []) or [])[:25]:
        sel = el.get("selector", "")
        text = (el.get("text") or el.get("aria_label") or el.get("placeholder") or "").strip()
        if any(k in sel.lower() or k in text.lower() for k in ("password", "token", "secret", "cvv", "creditcard")):
            continue
        interactive_list.append({
            "tag": el.get("tag", ""),
            "role": el.get("role", ""),
            "name_or_text": text[:60],
            "selector": sel,
            "id": el.get("id", ""),
        })
    observations.append({
        "url": p.url,
        "title": p.title,
        "interactive_controls": interactive_list,
    })

baseline_summary = [f"[{t.id}] {t.title}: {t.expected}" for t in base[:15]]
instructions = (
    "You are an autonomous QA automation architect. Based on the real application observation below, "
    "propose up to 3 novel multi-step functional test workflows that test user journeys not covered by the baseline suite. "
    "Return JSON only: an array of objects with the following schema:\n"
    "- id: string starting with 'FUNC-AI-'\n"
    "- title: descriptive title of the workflow\n"
    "- category: one of 'flow', 'ui', 'navigation'\n"
    "- priority: 'high' or 'medium'\n"
    "- rationale: concise 1-2 sentence explanation of why this workflow is valuable and what user journey it exercises\n"
    "- source_observation: exact reference to observed page URL and interactive element selector/label that informed this test\n"
    "- steps: array of step description strings\n"
    "- expected: expected observable result string\n"
    "- actions: array of action objects with fields (action, selector, by, value, expected, description)\n"
    "Supported actions: navigate, click, fill, select, submit, wait_for, record_text, assert_visible, assert_text, assert_not_visible, assert_count, assert_attribute, assert_url.\n"
    "STRICT SAFETY RULES:\n"
    "1. Only use supported actions. No javascript: or eval().\n"
    "2. Navigation must stay within target application origin.\n"
    "3. Do NOT perform real payments, checkout completions, or dangerous destructive mutations.\n"
    "4. Ground all selectors in the observed interactive controls."
)
context = {
    "application": req.application_name,
    "url": req.url,
    "baseline_covered_workflows": baseline_summary,
    "observations": observations,
}

print("Calling _ask_json...")
raw_json = reasoner._ask_json(instructions, context)
print("Type of raw_json:", type(raw_json))
if raw_json is None:
    # Print the raw text from _request
    body = {
        "contents": [{"parts": [{"text": f"{instructions}\n\n{json.dumps(context)}"}]}],
        "generationConfig": {"temperature": 0.2},
    }
    raw_res = reasoner._request(body)
    print("Raw response from API:", json.dumps(raw_res, indent=2)[:500])
else:
    print(f"raw_json length: {len(raw_json) if isinstance(raw_json, list) else 'not a list'}")
    if isinstance(raw_json, list):
        for item in raw_json:
            print("Item:", item.get("id"), item.get("title"))
