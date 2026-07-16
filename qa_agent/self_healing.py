"""Selector recovery helpers for controlled Playwright interactions."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class LocatorHint:
    selector: str
    label: str = ""
    role: str = ""
    name: str = ""


class LocatorHealer:
    """Retries stable semantic signals before falling back to CSS selectors.

    Self-healing strategy (in order):
    1. Configured CSS/XPath selector
    2. ARIA label match
    3. Role + name match
    4. name / aria-label attribute
    5. DOM similarity score
    6. OCR text match (optional – requires pytesseract + Tesseract binary)
    """

    def locate(self, page, hint: LocatorHint):
        candidates = [page.locator(hint.selector).first]
        if hint.label:
            candidates.append(page.get_by_label(hint.label, exact=False).first)
        if hint.role and hint.name:
            candidates.append(page.get_by_role(hint.role, name=hint.name, exact=False).first)
        if hint.name:
            candidates.extend([
                page.locator(f'[name="{hint.name}"]').first,
                page.locator(f'[aria-label="{hint.name}"]').first,
            ])
        for locator in candidates:
            try:
                if locator.count() and locator.is_visible():
                    return locator
            except Exception:
                continue

        # ── DOM similarity self-healing fallback ──────────────────────────
        try:
            candidates_data = page.evaluate("""() => {
                const elements = [...document.querySelectorAll(
                    'input, button, select, textarea, a, [role="button"]'
                )];
                return elements.map((el, index) => ({
                    index,
                    id: el.id || '',
                    name: el.name || el.getAttribute('name') || '',
                    role: el.getAttribute('role') || el.tagName.toLowerCase(),
                    label: el.getAttribute('aria-label') || el.placeholder ||
                           (el.labels && el.labels[0] ? el.labels[0].innerText : '') || '',
                    text: el.innerText || el.value || '',
                    type: el.type || el.tagName.toLowerCase()
                }));
            }""")
            expected = {
                "id": hint.selector.replace("#", "").replace(".", "") if hint.selector else "",
                "role": hint.role,
                "label": hint.label,
                "name": hint.name,
                "text": hint.name or hint.label,
            }
            best_index = -1
            best_score = 0.0
            for item in candidates_data:
                score = self.dom_similarity_score(expected, item)
                if score > best_score:
                    best_score = score
                    best_index = item["index"]
            if best_index != -1 and best_score >= 0.2:
                healed = page.locator(
                    'input, button, select, textarea, a, [role="button"]'
                ).nth(best_index)
                if healed.count() and healed.is_visible():
                    return healed
        except Exception:
            pass

        # ── OCR fallback (optional: requires pytesseract + Tesseract binary) ──
        try:
            import pytesseract  # type: ignore
            from PIL import Image  # type: ignore
            import io

            if hint.name or hint.label:
                search_text = (hint.name or hint.label).strip().lower()
                # Take a screenshot and search for text regions
                screenshot_bytes = page.screenshot()
                img = Image.open(io.BytesIO(screenshot_bytes))
                data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
                for i, text in enumerate(data.get("text", [])):
                    if search_text in text.strip().lower() and data["conf"][i] > 60:
                        x = data["left"][i] + data["width"][i] // 2
                        y = data["top"][i] + data["height"][i] // 2
                        # Click on identified coordinates
                        page.mouse.move(x, y)
                        element = page.locator(f"xpath=//*[contains(text(), '{hint.name or hint.label}')]").first
                        if element.count() and element.is_visible():
                            return element
        except Exception:
            pass

        return None

    @staticmethod
    def dom_similarity_score(expected: dict[str, str], candidate: dict[str, str]) -> float:
        fields = ("id", "name", "role", "label", "text", "type")
        compared = [f for f in fields if expected.get(f)]
        if not compared:
            return 0.0
        return sum(
            1 for f in compared
            if expected.get(f, "").strip().lower() in candidate.get(f, "").strip().lower()
            or candidate.get(f, "").strip().lower() in expected.get(f, "").strip().lower()
        ) / len(compared)
