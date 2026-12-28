import sys, time
from playwright.sync_api import sync_playwright

WAV = "/tmp/note8.wav"
URL = "http://127.0.0.1:8011/"
OUT = "/downloads"

with sync_playwright() as p:
    browser = p.chromium.launch(args=[
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--use-file-for-fake-audio-capture=" + WAV,
        "--autoplay-policy=no-user-gesture-required",
    ])
    ctx = browser.new_context(
        viewport={"width": 1440, "height": 900},
        record_video_dir="/tmp/vid",
        record_video_size={"width": 1440, "height": 900},
        permissions=["microphone"],
    )
    page = ctx.new_page()
    page.goto(URL, wait_until="load")
    page.wait_for_timeout(1400)
    page.screenshot(path=OUT + "/motion-idle.png")

    btn = page.locator("#record")
    box = btn.bounding_box()
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2

    # hover, then a real press
    page.mouse.move(cx, cy)
    page.wait_for_timeout(420)
    page.screenshot(path=OUT + "/motion-hover.png")
    page.mouse.down()
    page.wait_for_timeout(150)
    page.screenshot(path=OUT + "/motion-pressed.png")
    page.mouse.up()

    # listening: the label has crossfaded to Stop, the field and the level line move
    page.wait_for_timeout(2600)
    page.screenshot(path=OUT + "/motion-listening.png")
    page.wait_for_timeout(3600)

    btn.click()
    page.wait_for_timeout(600)
    page.screenshot(path=OUT + "/motion-reading.png")

    page.wait_for_selector("body.answered", timeout=90000)
    page.wait_for_timeout(900)
    page.screenshot(path=OUT + "/motion-answer-early.png")
    page.wait_for_timeout(1600)
    page.screenshot(path=OUT + "/motion-answer.png")
    page.wait_for_timeout(2200)
    page.screenshot(path=OUT + "/motion-answer-full.png")

    video = page.video
    ctx.close()
    browser.close()
    print(video.path())
