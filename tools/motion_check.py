from playwright.sync_api import sync_playwright

WAV = "/tmp/note8.wav"
URL = "http://127.0.0.1:8011/"
OUT = "/downloads"

with sync_playwright() as p:
    browser = p.chromium.launch(args=[
        "--use-gl=swiftshader", "--enable-unsafe-swiftshader",
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--use-file-for-fake-audio-capture=" + WAV,
        "--autoplay-policy=no-user-gesture-required",
    ])
    ctx = browser.new_context(
        viewport={"width": 1440, "height": 900},
        record_video_dir="/tmp/vid2",
        record_video_size={"width": 1440, "height": 900},
        permissions=["microphone"],
    )
    page = ctx.new_page()
    page.goto(URL, wait_until="load")
    page.wait_for_timeout(1600)
    page.screenshot(path=OUT + "/field-idle.png")

    for x, y in ((260, 300), (700, 420), (1180, 560)):
        page.mouse.move(x, y)
        page.wait_for_timeout(450)
    page.screenshot(path=OUT + "/field-pointer.png")

    btn = page.locator("#record")
    box = btn.bounding_box()
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2
    page.mouse.move(cx, cy)
    page.wait_for_timeout(400)
    page.mouse.down()
    page.wait_for_timeout(160)
    page.screenshot(path=OUT + "/motion-pressed.png")
    page.mouse.up()

    page.wait_for_timeout(2400)
    page.screenshot(path=OUT + "/field-listening.png")
    page.wait_for_timeout(3400)

    btn.click()
    page.wait_for_timeout(600)
    page.screenshot(path=OUT + "/motion-reading.png")

    page.wait_for_selector("body.answered", timeout=90000)
    page.wait_for_timeout(900)
    page.screenshot(path=OUT + "/motion-answer-early.png")
    page.wait_for_timeout(1800)
    page.screenshot(path=OUT + "/motion-answer.png")

    video = page.video
    ctx.close()
    browser.close()
    print(video.path())
