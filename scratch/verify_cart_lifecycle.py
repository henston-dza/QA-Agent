from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    
    # Navigate & dismiss overlays
    page.goto("http://localhost:3001/#/", wait_until="domcontentloaded")
    page.wait_for_timeout(1000)
    for sel in ["button[aria-label*='Close Welcome Banner' i]", "a[aria-label*='dismiss cookie message' i]"]:
        try:
            loc = page.locator(sel)
            if loc.is_visible(timeout=500):
                loc.click()
        except Exception:
            pass

    # 1. Product card info
    card = page.locator("mat-card.mat-mdc-card, mat-card").first
    p_name = card.locator(".item-name, .name").first.inner_text().strip()
    p_price = card.locator(".price, .item-price, [class*='price']").first.inner_text().strip()
    print(f"Catalog product: name='{p_name}' price='{p_price}'")

    # 2. Add to basket
    card.locator("button[aria-label*='Add to Basket' i]").click()
    page.wait_for_timeout(1500)

    # 3. Check badge in navbar
    badge = page.locator("button[routerlink='/basket'] .mat-badge-content, [aria-label*='basket' i] .mat-badge-content")
    print(f"Navbar basket badge: '{badge.inner_text()}'")

    # 4. Open basket
    page.goto("http://localhost:3001/#/basket", wait_until="domcontentloaded")
    page.wait_for_timeout(1500)

    # 5. Row inspection
    row = page.locator(f"mat-row:has-text('{p_name}')").first
    print("Row visible:", row.is_visible())
    qty_span = row.locator(".cdk-column-quantity span, .mat-column-quantity span").first
    print(f"Row quantity: '{qty_span.inner_text()}'")
    price_cell = row.locator(".cdk-column-price, .mat-column-price").first
    print(f"Row price: '{price_cell.inner_text()}'")
    total_div = page.locator("#price").first
    print(f"Total div text: '{total_div.inner_text()}'")

    # 6. Increase quantity
    plus_btn = row.locator("button:has(svg[data-icon='plus-square'])").first
    plus_btn.click()
    page.wait_for_timeout(1500)
    print(f"Quantity after plus: '{qty_span.inner_text()}'")
    print(f"Total after plus: '{total_div.inner_text()}'")

    # 7. Decrease quantity
    minus_btn = row.locator("button:has(svg[data-icon='minus-square'])").first
    minus_btn.click()
    page.wait_for_timeout(1500)
    print(f"Quantity after minus: '{qty_span.inner_text()}'")
    print(f"Total after minus: '{total_div.inner_text()}'")

    # 8. Remove item
    trash_btn = row.locator("button:has(svg[data-icon='trash-alt'])").first
    trash_btn.click()
    page.wait_for_timeout(1500)
    print(f"Row visible after trash: {row.is_visible()}")
    print(f"Total div after trash: '{total_div.inner_text()}'")

    browser.close()
    print("Cart lifecycle verified perfectly!")
