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

print("Calling gemini-3.6-flash for functional test plan...")
ai_cases = reasoner.plan_functional(req, base, pages)
print(f"ai_cases count: {len(ai_cases)}")
for c in ai_cases:
    print(f"ID: {c.id} | Title: {c.title} | Provenance: {c.provenance}")
    print(f"  Rationale: {c.rationale}")
    print(f"  Source observation: {c.source_observation}")
    print(f"  Actions count: {len(c.actions)}")
