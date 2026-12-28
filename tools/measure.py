"""Measure the page's own cost: task time per second, script and style time, and
rAF pacing, in three states. Run against a local server on 127.0.0.1:8011."""
import json
import sys
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8011/"
WAV = "/tmp/note8.wav"


def metrics(client):
    return {row["name"]: row["value"] for row in client.send("Performance.getMetrics")["metrics"]}


def window(page, client, seconds, sweep=False):
    before = metrics(client)
    page.evaluate("""() => {
      window.__probe = {deltas: [], last: 0, stop: false};
      const step = (t) => {
        if (window.__probe.stop) return;
        if (window.__probe.last) window.__probe.deltas.push(t - window.__probe.last);
        window.__probe.last = t;
        requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    }""")
    if sweep:
        for i in range(24):
            page.mouse.move(200 + (i % 12) * 90, 250 + (i % 6) * 70)
            page.wait_for_timeout(seconds * 1000 // 24)
    else:
        page.wait_for_timeout(seconds * 1000)
    after = metrics(client)
    deltas = page.evaluate("""() => { window.__probe.stop = true; return window.__probe.deltas; }""")
    deltas = [d for d in deltas if d > 0]
    deltas.sort()
    out = {
        "frames": len(deltas),
        "avg_ms": round(sum(deltas) / len(deltas), 2) if deltas else None,
        "p95_ms": round(deltas[int(len(deltas) * 0.95)], 2) if deltas else None,
        "max_ms": round(deltas[-1], 2) if deltas else None,
    }
    for key in ("TaskDuration", "ScriptDuration", "LayoutDuration", "RecalcStyleDuration"):
        out[key + "_per_s"] = round((after[key] - before[key]) / seconds, 4)
    return out


def main(label):
    with sync_playwright() as p:
        browser = p.chromium.launch(args=[
            "--use-gl=swiftshader", "--enable-unsafe-swiftshader",
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            "--use-file-for-fake-audio-capture=" + WAV,
        ])
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["microphone"])
        page = ctx.new_page()
        client = ctx.new_cdp_session(page)
        client.send("Performance.enable")
        page.goto(URL, wait_until="load")
        page.wait_for_timeout(3000)  # let the field settle

        idle = window(page, client, 2)
        pointer = window(page, client, 3, sweep=True)

        page.click("#record")
        page.wait_for_timeout(600)
        listening = window(page, client, 5)
        page.evaluate("() => { const r = document.getElementById('record'); r.click(); }")
        page.wait_for_timeout(500)

        ctx.close()
        browser.close()

    print(json.dumps({"build": label, "idle": idle, "pointer": pointer, "listening": listening}, indent=2))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "current")
