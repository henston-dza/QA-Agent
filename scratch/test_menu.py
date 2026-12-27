from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    page = b.new_page()
    page.goto('http://localhost:3001/#/login')
    wb = page.locator('button[aria-label="Close Welcome Banner"]')
    if wb.count() and wb.is_visible():
        wb.click()
    page.locator('#navbarAccount').click()
    page.wait_for_timeout(500)
    print('Logged-out menu items:', [page.locator('.mat-mdc-menu-content button, .mat-menu-content button').nth(i).inner_text().strip() for i in range(page.locator('.mat-mdc-menu-content button, .mat-menu-content button').count())])

    # Now login
    page.fill('#email', 'admin@juice-sh.op')
    page.fill('#password', 'admin123')
    page.click('#loginButton')
    page.wait_for_timeout(1000)
    page.locator('#navbarAccount').click()
    page.wait_for_timeout(500)
    print('Logged-in menu items:', [page.locator('.mat-mdc-menu-content button, .mat-menu-content button').nth(i).inner_text().strip() for i in range(page.locator('.mat-mdc-menu-content button, .mat-menu-content button').count())])
    print('Logout button count:', page.locator('#navbarLogoutButton').count())
    print('Cookies:', [c['name'] for c in page.context.cookies()])
    b.close()
