from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8011/"
OUT = "/downloads"

with sync_playwright() as p:
    browser = p.chromium.launch(args=[
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--use-file-for-fake-audio-capture=/tmp/note8.wav",
    ])
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["microphone"])
    page = ctx.new_page()

    # 1. a plain load: idle, no error, no call block, empty number field
    page.goto(URL, wait_until="load")
    page.wait_for_timeout(900)
    fresh = page.evaluate("""() => ({
      stage: document.body.dataset.stage,
      answered: document.body.classList.contains('answered'),
      status: document.getElementById('statusText').textContent,
      statusOn: document.getElementById('status').classList.contains('on'),
      callBlocks: document.querySelectorAll('#callWrap .call').length,
      err: document.getElementById('err').textContent,
      lede: document.getElementById('lede').textContent.trim()
    })""")
    print("fresh load:", fresh)

    # 2. run the sample, then reload, and confirm it goes back to idle quietly
    page.click("#sample")
    page.wait_for_selector("body.answered", timeout=90000)
    page.wait_for_timeout(1200)
    print("after sample:", page.evaluate("() => document.body.dataset.stage"))
    page.reload(wait_until="load")
    page.wait_for_timeout(900)
    after = page.evaluate("""() => ({
      stage: document.body.dataset.stage,
      answered: document.body.classList.contains('answered'),
      statusOn: document.getElementById('status').classList.contains('on'),
      callBlocks: document.querySelectorAll('#callWrap .call').length,
      points: document.querySelectorAll('.points li').length,
      lines: document.querySelectorAll('.line').length,
      err: document.getElementById('err').textContent
    })""")
    print("after reload:", after)
    page.screenshot(path=OUT + "/motion-reload-idle.png")

    # 3. the number field, when it does appear, starts empty with a placeholder that
    #    cannot be mistaken for a real number
    page.click("#sample")
    page.wait_for_selector("body.answered", timeout=90000)
    page.wait_for_timeout(800)
    print("number field:", page.evaluate("""() => {
      const i = document.querySelector('#callWrap input');
      return i ? {value: i.value, placeholder: i.placeholder} : 'no field';
    }"""))

    ctx.close()
    browser.close()
