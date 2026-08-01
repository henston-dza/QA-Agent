#!/usr/bin/env python
from playwright.sync_api import sync_playwright

try:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto("https://parabank.parasoft.com/")
        
        print("=== Page Title ===")
        print(page.title())
        
        print("\n=== Looking for username inputs ===")
        selectors = [
            'input[type="email"]',
            'input[name="username"]',
            'input[name="email"]', 
            'input[autocomplete="username"]',
            'input[type="text"]',
            'input',
        ]
        for selector in selectors:
            count = page.locator(selector).count()
            if count > 0:
                print(f"✓ Found {count} matching: {selector}")
                for i in range(min(3, count)):
                    elem = page.locator(selector).nth(i)
                    print(f"  [{i}] name={elem.get_attribute('name')}, id={elem.get_attribute('id')}, type={elem.get_attribute('type')}")
        
        print("\n=== Looking for password inputs ===")
        pwd_elements = page.locator('input[type="password"]')
        print(f"Found {pwd_elements.count()} password fields")
        
        print("\n=== Looking for submit buttons ===")
        submit_elements = page.locator('button[type="submit"], input[type="submit"]')
        print(f"Found {submit_elements.count()} submit buttons")
        
        browser.close()
except Exception as e:
    print(f"✗ Error: {e}")
    import traceback
    traceback.print_exc()
