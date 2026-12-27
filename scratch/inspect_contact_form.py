import json
from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto("http://localhost:3001/#/contact", wait_until="domcontentloaded")
    page.wait_for_timeout(1000)
    for sel in ["button[aria-label*='Close Welcome Banner' i]", "a[aria-label*='dismiss cookie message' i]"]:
        try:
            loc = page.locator(sel)
            if loc.is_visible(timeout=500):
                loc.click()
        except Exception:
            pass

    fields = page.evaluate("""() => {
        const inputs = Array.from(document.querySelectorAll('input, textarea, mat-slider, mat-select')).map(el => ({
            tag: el.tagName,
            type: el.type,
            id: el.id,
            placeholder: el.placeholder,
            required: el.required,
            disabled: el.disabled,
            ariaLabel: el.getAttribute('aria-label'),
            outerHTML: el.outerHTML.slice(0, 150)
        }));
        const buttons = Array.from(document.querySelectorAll('form button')).map(b => ({
            id: b.id,
            text: b.innerText.trim(),
            disabled: b.disabled,
            type: b.type
        }));
        const captchaCode = document.querySelector('#captcha')?.innerText;
        return { inputs, buttons, captchaCode };
    }""")
    print("Contact form fields:")
    print(json.dumps(fields, indent=2))
    browser.close()
