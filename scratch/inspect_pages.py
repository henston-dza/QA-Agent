import json

with open('artifacts/9a24d418d8ff/report.json') as f:
    data = json.load(f)

pages = data.get('pages', [])
print('Pages count:', len(pages))
for i, p in enumerate(pages):
    elems = p.get('interactive_elements', [])
    print(f"Page {i}: {p.get('url')} elements: {len(elems)}")
    if elems:
        print("  Sample elem:", elems[0])
