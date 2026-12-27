import sys
sys.path.insert(0, '.')
import json
import qa_agent
from qa_agent.core.models import RunRequest, PageSnapshot
from qa_agent.logic.functional_planner import FunctionalPlanner

req_dict = json.load(open('scratch/juice_shop_request.json'))
req = RunRequest(**req_dict)

report_data = json.load(open('artifacts/9a24d418d8ff/report.json'))
raw_pages = report_data.get('pages', [])
pages = [PageSnapshot(**p) for p in raw_pages]

print(f"Loaded {len(pages)} pages.")
print(f"Page 0 interactive elements: {len(pages[0].interactive_elements)}")

planner = FunctionalPlanner(req, pages)
tests = planner.plan()

print(f"Total planned tests: {len(tests)}")
provs = {}
for t in tests:
    provs[t.provenance] = provs.get(t.provenance, 0) + 1
print("Provenance counts:", provs)
print("Discovery telemetry:", req.ai_metadata.get("discovery_telemetry"))

for t in tests:
    if t.provenance == "ai_generated":
        print("Generated AI test:", t.id, t.title)
        print("  Rationale:", t.rationale)
        print("  Source observation:", t.source_observation)
        print("  Actions:", t.actions)
