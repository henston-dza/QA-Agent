#!/usr/bin/env python
from playwright.sync_api import sync_playwright

try:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        print("Browser launched successfully")
        page = browser.new_page()
        page.goto("https://parabank.parasoft.com/")
        print(f"Page loaded: {page.title()}")
        browser.close()
        print("Test completed successfully!")
except Exception as e:
    print(f"Error: {e}")
