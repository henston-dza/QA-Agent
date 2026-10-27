from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto('http://localhost:3001/#/')
    page.wait_for_selector("button[aria-label*='Add to Basket' i]")
    buttons = page.locator("button[aria-label*='Add to Basket' i]")
    print('Total buttons:', buttons.count())
    print('nth=1 visible:', page.locator("button[aria-label*='Add to Basket' i] >> nth=1").is_visible())
    print('mat-grid-tile:nth-child(2) visible:', page.locator("mat-grid-tile:nth-child(2) button[aria-label*='Add to Basket' i]").is_visible())
    browser.close()
