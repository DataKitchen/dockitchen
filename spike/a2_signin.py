"""Spike A, check A2 helper: open the sign-in URL Claude Code printed, sign in, click Allow.

    uv run python spike/a2_signin.py "<authorize URL>"
Claude Code's own loopback listener receives the redirect.
"""
import os
import sys

from playwright.sync_api import sync_playwright

url = sys.argv[1]
with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.goto(url)
    page.fill("input[name=username]", os.environ.get("DK_SPIKE_USER", "owner"))
    page.fill("input[name=password]", os.environ.get("DK_SPIKE_PASSWORD", "spike-password-1"))
    page.click("#signin")
    page.wait_for_selector("#allow")
    print("consent page:", " ".join(page.inner_text("p").split()))
    page.click("#allow")
    page.wait_for_load_state()
    print("landed on:", page.url.split("?")[0], "|", " ".join(page.inner_text("body").split())[:200])
    browser.close()
