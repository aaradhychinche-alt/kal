from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True,
                              has_touch=True)
    page = ctx.new_page()
    page.goto("http://127.0.0.1:8011/", wait_until="load")
    page.wait_for_timeout(900)
    page.click("#sample")
    page.wait_for_selector("body.answered", timeout=90000)
    page.wait_for_timeout(1800)
    page.screenshot(path="/downloads/kal-phone-result.png")
    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    page.wait_for_timeout(700)
    page.screenshot(path="/downloads/kal-phone-call.png")
    ctx.close()
    browser.close()
