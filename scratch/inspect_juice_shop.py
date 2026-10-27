import time
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("http://localhost:3001/#/", wait_until="networkidle")
    print("Main URL:", page.url)
    print("Main Title:", page.title())

    # Check for banners
    close_welcome = page.locator("button[aria-label='Close Welcome Banner']")
    print("Close Welcome Banner count:", close_welcome.count())
    if close_welcome.count() > 0 and close_welcome.is_visible():
        close_welcome.click()
        print("Closed welcome banner")

    cookie_dismiss = page.locator("a[aria-label='dismiss cookie message']")
    print("Cookie dismiss count:", cookie_dismiss.count())
    if cookie_dismiss.count() > 0 and cookie_dismiss.is_visible():
        cookie_dismiss.click()
        print("Dismissed cookies")

    # Inspect search and items
    search_icon = page.locator("#searchQuery, mat-search-bar, [aria-label='Click to search']")
    print("Search elements count:", search_icon.count())

    # Inspect login page
    page.goto("http://localhost:3001/#/login", wait_until="networkidle")
    print("Login URL:", page.url)
    email_inp = page.locator("#email")
    pass_inp = page.locator("#password")
    login_btn = page.locator("#loginButton")
    print("Email input count:", email_inp.count(), "visible:", email_inp.is_visible() if email_inp.count() else False)
    print("Password input count:", pass_inp.count(), "visible:", pass_inp.is_visible() if pass_inp.count() else False)
    print("Login button count:", login_btn.count(), "visible:", login_btn.is_visible() if login_btn.count() else False)

    browser.close()
