import re, json

text = """
*   Input: "Return JSON only: [{"id": "FUNC-AI-01", "title": "Test"}]"
    *   Constraint: "Return JSON only".
    *   Content: A JSON array containing one object.

    *   The user is providing a specific JSON structure and asking me to return it.
    *   The instruction "Return JSON only" means no conversational filler, no markdown code blocks (unless implied, but usually "JSON only" means the raw string or a clean block), and no extra text.

    *   `[{"id": "FUNC-AI-01", "title": "Test"}]`

    *   Should I include markdown code blocks? Usually, when a user says "Return JSON only", they want the raw string or a valid JSON block. Most LLM interfaces interpret "JSON only" as the content itself.
    *   Let's provide the exact JSON provided in the prompt.

    `[{"id": "FUNC-AI-01", "title": "Test"}]`
"""

def parse_robust(text: str):
    cleaned = text.strip()
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    for block in re.findall(r"```(?:json)?\s*([\{\[].*?[\}\]])\s*```", cleaned, re.S):
        try:
            return json.loads(block)
        except Exception:
            pass
    for block in re.findall(r"`([\{\[].*?[\}\]])`", cleaned, re.S):
        try:
            return json.loads(block)
        except Exception:
            pass
    for match in re.finditer(r"(\[.*?\]|\{.*?\})", cleaned, re.S):
        try:
            return json.loads(match.group(1))
        except Exception:
            pass
    match = re.search(r"\{.*\}|\[.*\]", cleaned, re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except Exception:
            pass
    return None

res = parse_robust(text)
print("Parsed result:", res)
