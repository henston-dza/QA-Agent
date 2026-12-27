import json

with open("artifacts/22d93cec31a4/report.json", encoding="utf-8") as f:
    d = json.load(f)

workflows = [
    "FUNC-PROD-002",
    "FUNC-CART-002",
    "FUNC-CART-003",
    "FUNC-FORM-001",
    "FUNC-FORM-002",
    "FUNC-FLOW-001",
    "FUNC-FLOW-002",
    "FUNC-FLOW-003",
    "FUNC-FLOW-004",
    "FUNC-AUTH-003",
    "FUNC-CHECKOUT-001",
]

print("=== LIVE RUN 22d93cec31a4 WORKFLOW RESULTS ===")
for w_id in workflows:
    matches = [t for t in d["test_cases"] if t.get("id") == w_id]
    if matches:
        t = matches[0]
        step_count = len(t.get("step_results", []))
        passed_steps = sum(1 for s in t.get("step_results", []) if s.get("status") == "passed")
        dur = t.get("duration_ms", 0)
        print(f"{t['id']} | {t['status'].upper():7} | steps={passed_steps}/{step_count} | dur={dur:.1f}ms | {t['title']}")
        if t.get("failure_reason"):
            print(f"   Reason: {t.get('failure_reason')}")
