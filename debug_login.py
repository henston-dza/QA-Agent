#!/usr/bin/env python
from playwright.sync_api import sync_playwright
import json

request_data = {
    "url": "https://parabank.parasoft.com/",
    "username": "abc",
    "password": "1234",
    "username_selector": "input[name=\"username\"]",
    "password_selector": "input[type=\"password\"]",
    "submit_selector": "input[type=\"submit\"]",
}

try:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        
        print("1. Navigating to URL...")
        page.goto(request_data["url"], wait_until="domcontentloaded")
        print(f"   ✓ Page title: {page.title()}")
        
        print("\n2. Filling username...")
        username_field = page.locator(request_data["username_selector"])
        if username_field.count() > 0:
            username_field.fill(request_data["username"])
            print(f"   ✓ Filled username: {request_data['username']}")
        else:
            print(f"   ✗ Could not find username field with selector: {request_data['username_selector']}")
        
        print("\n3. Filling password...")
        password_field = page.locator(request_data["password_selector"])
        if password_field.count() > 0:
            password_field.fill(request_data["password"])
            print(f"   ✓ Filled password")
        else:
            print(f"   ✗ Could not find password field")
        
        print("\n4. Submitting form...")
        submit_btn = page.locator(request_data["submit_selector"])
        if submit_btn.count() > 0:
            submit_btn.click()
            print(f"   ✓ Clicked submit button")
        else:
            print(f"   ✗ Could not find submit button")
        
        print("\n5. Waiting for load...")
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
            print(f"   ✓ Network idle")
        except Exception as e:
            print(f"   ! Network idle timeout (this is OK): {e}")
        
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
            print(f"   ✓ DOM loaded")
        except Exception as e:
            print(f"   ✗ DOM load failed: {e}")
            raise
        
        print(f"\n6. After login page title: {page.title()}")
        print(f"   URL: {page.url}")
        
        # Try to find links
        print("\n7. Finding links...")
        links = page.locator("a")
        print(f"   Found {links.count()} links")
        
        browser.close()
        print("\n✓ Test completed successfully!")
        
except Exception as e:
    print(f"\n✗ Error: {e}")
    import traceback
    traceback.print_exc()
