from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("http://localhost:3001/#/login", wait_until="networkidle")

    # Dismiss banners if present
    close_welcome = page.locator("button[aria-label='Close Welcome Banner']")
    if close_welcome.count() > 0 and close_welcome.is_visible():
        close_welcome.click()

    # Try invalid login
    page.fill("#email", "invalid_test_user@example.com")
    page.fill("#password", "wrongpassword123")
    page.click("#loginButton")
    page.wait_for_timeout(1000)

    print("Post-invalid URL:", page.url)
    err = page.locator(".error, mat-error, .mat-snack-bar-container")
    print("Error elements count:", err.count(), "text:", err.all_text_contents() if err.count() else "")

    # Try admin login: admin@juice-sh.op / admin123
    page.fill("#email", "admin@juice-sh.op")
    page.fill("#password", "admin123")
    page.click("#loginButton")
    page.wait_for_timeout(2000)

    print("Post-admin URL:", page.url)
    cookies = page.context.cookies()
    token_cookies = [c['name'] for c in cookies]
    print("Cookies:", token_cookies)
    storage = page.evaluate("() => ({ localStorage: Object.keys(localStorage), token: localStorage.getItem('token') ? 'PRESENT' : 'NONE' })")
    print("Storage:", storage)
    navbar_account = page.locator("#navbarAccount, button[aria-label='Show/hide account menu']")
    print("Navbar account visible:", navbar_account.is_visible() if navbar_account.count() else False)

    browser.close()
