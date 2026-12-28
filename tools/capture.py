"""Record the page at the browser's own frame rate through the CDP screencast, so
the recording cannot make a smooth page look laggy."""
import base64
import json
import os
import shutil
import sys
import time

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8011/"
WAV = "/tmp/note8.wav"
OUT = "/downloads"
FRAMES = "/tmp/frames"

shutil.rmtree(FRAMES, ignore_errors=True)
os.makedirs(FRAMES, exist_ok=True)

frames = []


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(args=[
            "--use-gl=swiftshader", "--enable-unsafe-swiftshader",
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            "--use-file-for-fake-audio-capture=" + WAV,
            "--autoplay-policy=no-user-gesture-required",
            "--hide-scrollbars",
        ])
        ctx = browser.new_context(viewport={"width": 1024, "height": 640}, permissions=["microphone"])
        page = ctx.new_page()
        client = ctx.new_cdp_session(page)

        def on_frame(params):
            index = len(frames)
            path = os.path.join(FRAMES, "%05d.jpg" % index)
            with open(path, "wb") as handle:
                handle.write(base64.b64decode(params["data"]))
            frames.append((path, params["metadata"]["timestamp"]))
            client.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})

        client.on("Page.screencastFrame", on_frame)
        page.goto(URL, wait_until="load")
        page.wait_for_timeout(1200)
        client.send("Page.startScreencast", {
            "format": "jpeg", "quality": 72, "maxWidth": 1024, "maxHeight": 640,
            "everyNthFrame": 1,
        })

        page.wait_for_timeout(900)          # resting field
        for x, y in ((260, 300), (700, 420), (1180, 560)):
            page.mouse.move(x, y)
            page.wait_for_timeout(430)      # camera tilts with the pointer

        btn = page.locator("#record")
        box = btn.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.wait_for_timeout(380)
        page.mouse.down()
        page.wait_for_timeout(150)
        page.mouse.up()
        page.wait_for_timeout(5600)         # listening, the field moving with the note

        btn.click()
        page.wait_for_selector("body.answered", timeout=90000)
        page.wait_for_timeout(2600)         # the answer arriving, the field settling

        client.send("Page.stopScreencast")
        ctx.close()
        browser.close()


if __name__ == "__main__":
    main()
    spans = []
    for i, (path, stamp) in enumerate(frames):
        nxt = frames[i + 1][1] if i + 1 < len(frames) else stamp + 1 / 60.0
        spans.append((path, max(1 / 120.0, nxt - stamp)))
    listing = "/tmp/frames.txt"
    with open(listing, "w") as handle:
        for path, duration in spans:
            handle.write("file '%s'\nduration %.6f\n" % (path, duration))
        handle.write("file '%s'\n" % spans[-1][0])
    print(json.dumps({"frames": len(spans), "seconds": round(sum(d for _, d in spans), 2)}))
