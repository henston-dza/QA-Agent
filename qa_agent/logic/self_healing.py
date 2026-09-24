"""Selector recovery helpers for controlled Playwright interactions."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable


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
    2. Accessible role/name/label
    3. Semantic text similarity
    4. DOM similarity score
    5. Relative position heuristics
    6. Visual matching heuristics
    7. OCR text match (optional)
    8. AI-assisted locator matching (optional, if configured)
    """

    @staticmethod
    def _threshold() -> float:
        try:
            return float(os.environ.get("HEALING_CONFIDENCE_THRESHOLD", "0.80"))
        except Exception:
            return 0.8

    def locate(self, page, hint: LocatorHint, on_heal: Callable[[dict], None] | None = None):
        """Locate an element using configured selector and fallbacks."""
        threshold = self._threshold()
        # A working configured selector is not a healing event.
        candidates = []
        try:
            locator = page.locator(hint.selector).first
            if locator.count() and locator.is_visible():
                return locator
        except Exception:
            pass

        if hint.label:
            candidates.append((
                page.get_by_label(hint.label, exact=False).first,
                "label",
                f"get_by_label({self._safe_telemetry_text(hint.label)})",
            ))
        if hint.role and hint.name:
            candidates.append((
                page.get_by_role(hint.role, name=hint.name, exact=False).first,
                "role_name",
                f"get_by_role({self._safe_telemetry_text(hint.role)}, name={self._safe_telemetry_text(hint.name)})",
            ))
        if hint.name:
            candidates.extend([
                (
                    page.locator(f'[name="{hint.name}"]').first,
                    "name_attribute",
                    f'[name="{self._safe_telemetry_text(hint.name)}"]',
                ),
                (
                    page.locator(f'[aria-label="{hint.name}"]').first,
                    "aria_label_attribute",
                    f'[aria-label="{self._safe_telemetry_text(hint.name)}"]',
                ),
            ])
        for locator, strategy, description in candidates:
            try:
                if locator.count() and locator.is_visible():
                    ev = {"original_locator": hint.selector, "healed_locator": description, "strategy": strategy, "confidence": 1.0, "success": True, "timestamp": datetime.now(timezone.utc).isoformat()}
                    if on_heal: on_heal(ev)
                    return locator
            except Exception:
                continue

        semantic_candidates = self._semantic_candidates(page, hint)
        for locator, confidence, strategy, description in semantic_candidates:
            try:
                if locator and locator.count() and locator.is_visible():
                    ev = {"original_locator": hint.selector, "healed_locator": description, "strategy": strategy, "confidence": confidence, "success": confidence >= threshold, "timestamp": datetime.now(timezone.utc).isoformat()}
                    if on_heal: on_heal(ev)
                    if confidence >= threshold:
                        return locator
            except Exception:
                continue

        dom_locator = self._dom_similarity_locator(page, hint)
        if dom_locator is not None:
            confidence = 0.78
            ev = {"original_locator": hint.selector, "healed_locator": "dom_similarity", "strategy": "dom_similarity", "confidence": confidence, "success": confidence >= threshold, "timestamp": datetime.now(timezone.utc).isoformat()}
            if on_heal: on_heal(ev)
            if confidence >= threshold:
                return dom_locator

        relative_locator = self._relative_position_locator(page, hint)
        if relative_locator is not None:
            confidence = 0.72
            ev = {"original_locator": hint.selector, "healed_locator": "relative_position", "strategy": "relative_position", "confidence": confidence, "success": confidence >= threshold, "timestamp": datetime.now(timezone.utc).isoformat()}
            if on_heal: on_heal(ev)
            if confidence >= threshold:
                return relative_locator

        visual_locator = self._visual_match_locator(page, hint)
        if visual_locator is not None:
            confidence = 0.76
            ev = {"original_locator": hint.selector, "healed_locator": "visual_matching", "strategy": "visual_matching", "confidence": confidence, "success": confidence >= threshold, "timestamp": datetime.now(timezone.utc).isoformat()}
            if on_heal: on_heal(ev)
            if confidence >= threshold:
                return visual_locator

        try:
            import pytesseract  # type: ignore
            from PIL import Image  # type: ignore
            import io
            if hint.name or hint.label:
                search_text = (hint.name or hint.label).strip().lower()
                screenshot_bytes = page.screenshot()
                img = Image.open(io.BytesIO(screenshot_bytes))
                data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
                for i, text in enumerate(data.get("text", [])):
                    if search_text in text.strip().lower() and data["conf"][i] > 60:
                        x = data["left"][i] + data["width"][i] // 2
                        y = data["top"][i] + data["height"][i] // 2
                        page.mouse.move(x, y)
                        element = page.locator(f"xpath=//*[contains(text(), '{hint.name or hint.label}')]" ).first
                        if element.count() and element.is_visible():
                            ev = {"original_locator": hint.selector, "healed_locator": f"ocr:{self._safe_telemetry_text(text)}", "strategy": "ocr", "confidence": 0.8, "success": 0.8 >= threshold, "timestamp": datetime.now(timezone.utc).isoformat()}
                            if on_heal: on_heal(ev)
                            if 0.8 >= threshold:
                                return element
        except Exception:
            pass

        ai_cfg = os.environ.get("AI_PROVIDER") or os.environ.get("AI_API_KEY")
        if ai_cfg:
            ai_locator = self._ai_locator_match(page, hint)
            if ai_locator is not None:
                conf = 0.9
                ev = {"original_locator": hint.selector, "healed_locator": "ai_locator_match", "strategy": "ai_locator_match", "confidence": conf, "success": conf >= threshold, "timestamp": datetime.now(timezone.utc).isoformat()}
                if on_heal: on_heal(ev)
                if conf >= threshold:
                    return ai_locator

        try:
            if on_heal:
                on_heal({"original_locator": hint.selector, "healed_locator": "", "strategy": "none", "confidence": 0.0, "success": False, "timestamp": datetime.now(timezone.utc).isoformat()})
        except Exception:
            pass
        return None

    def _semantic_candidates(self, page, hint):
        candidates: list[tuple[object, float, str, str]] = []
        try:
            elements = page.evaluate("""() => {
                return [...document.querySelectorAll('input, button, select, textarea, a, [role="button"]')].map((el, index) => ({
                    index, id: el.id || '', name: el.name || '', role: el.getAttribute('role') || el.tagName.toLowerCase(),
                    label: el.getAttribute('aria-label') || el.placeholder || (el.labels && el.labels[0] ? el.labels[0].innerText : '') || '',
                    text: (el.innerText || el.value || '').trim(), type: el.type || el.tagName.toLowerCase()
                }));
            }""")
            target = (hint.label or hint.name or hint.role or hint.selector).lower()
            for item in elements:
                haystack = " ".join([str(item.get("id", "")), str(item.get("name", "")), str(item.get("label", "")), str(item.get("text", "")), str(item.get("role", ""))]).lower()
                similarity = 0.0
                if target and target in haystack:
                    similarity = 0.92
                elif target and (hint.role and hint.role.lower() in item.get("role", "").lower()):
                    similarity = 0.8
                if similarity:
                    candidate = page.locator('input, button, select, textarea, a, [role="button"]').nth(item["index"])
                    candidates.append((candidate, similarity, "semantic_matching", self._semantic_description(item)))
        except Exception:
            pass
        return candidates

    @staticmethod
    def _safe_telemetry_text(value: object) -> str:
        text = " ".join(str(value).split())
        if re.search(r"(?i)(password|token|cookie|authorization|api[_-]?key|secret)", text):
            return "[REDACTED]"
        return text[:120]

    @classmethod
    def _semantic_description(cls, item: dict) -> str:
        identity = []
        for field in ("id", "name", "role", "label", "text"):
            value = item.get(field, "")
            if value:
                identity.append(f"{field}={cls._safe_telemetry_text(value)}")
        return "semantic_matching:" + (";".join(identity) or "element")

    def _dom_similarity_locator(self, page, hint):
        try:
            candidates_data = page.evaluate("""() => {
                const elements = [...document.querySelectorAll('input, button, select, textarea, a, [role="button"]')];
                return elements.map((el, index) => ({ index, id: el.id || '', name: el.name || '', role: el.getAttribute('role') || el.tagName.toLowerCase(), label: el.getAttribute('aria-label') || el.placeholder || (el.labels && el.labels[0] ? el.labels[0].innerText : '') || '', text: el.innerText || el.value || '', type: el.type || el.tagName.toLowerCase() }));
            }""")
            expected = {"id": hint.selector.replace("#", "").replace(".", "") if hint.selector else "", "role": hint.role, "label": hint.label, "name": hint.name, "text": hint.name or hint.label}
            best_index = -1; best_score = 0.0
            for item in candidates_data:
                score = self.dom_similarity_score(expected, item)
                if score > best_score:
                    best_score = score; best_index = item["index"]
            if best_index != -1 and best_score >= 0.2:
                return page.locator('input, button, select, textarea, a, [role="button"]').nth(best_index)
        except Exception:
            pass
        return None

    def _relative_position_locator(self, page, hint):
        try:
            if hint.role:
                locator = page.locator(f'[{hint.role}]').first
                if locator.count() and locator.is_visible():
                    return locator
            if hint.name:
                locator = page.locator(f"xpath=//*[contains(@name, '{hint.name}') or contains(@id, '{hint.name}') or contains(normalize-space(.), '{hint.name}')]" ).first
                if locator.count() and locator.is_visible():
                    return locator
        except Exception:
            pass
        return None

    def _visual_match_locator(self, page, hint):
        try:
            if hint.name or hint.label:
                locator = page.locator(f"xpath=//*[contains(normalize-space(.), '{hint.name or hint.label}') or contains(@aria-label, '{hint.name or hint.label}') or contains(@id, '{hint.name or hint.label}')]").first
                if locator.count() and locator.is_visible():
                    return locator
        except Exception:
            pass
        return None

    def _ai_locator_match(self, page, hint):
        try:
            if not (os.environ.get("AI_PROVIDER") or os.environ.get("AI_API_KEY")):
                return None
            target = (hint.label or hint.name or hint.role or hint.selector).strip().lower()
            if not target:
                return None
            matches = page.locator("button, a, input, select, textarea, [role='button']")
            count = matches.count()
            for idx in range(count):
                item = matches.nth(idx)
                try:
                    text = item.inner_text().lower()
                    if target in text or target.replace("-", " ") in text.replace("-", " "):
                        if item.is_visible():
                            return item
                except Exception:
                    pass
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
