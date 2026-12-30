"""Records the demo video's pictures from real runs in a real browser. Each part calls Claude, so it costs money.

    pip install playwright
    python -m evals.record_demo killed --env PATH     one check, with the whole program killed after the third line, then the owner's part
    python -m evals.record_demo unseen --env PATH     a supplier that Recoup has never seen, from four PDFs
    python -m evals.record_demo photos --env PATH     another one, from three photos taken at an angle, one of them sideways

It clicks the page the way an owner would, in a separate window of the Chrome that is installed. Every picture is saved with its time, and
`marks.json` says when each step happened, so the waiting can be cut later without changing what the screen showed.
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from .run_evals import cost

HERE = Path(__file__).parent
PORT = 8130
URL = f"http://127.0.0.1:{PORT}/"
POINTER = """addEventListener("DOMContentLoaded",()=>{const p=document.createElement("div");p.style.cssText="position:fixed;z-index:9;left:0;top:0;width:22px;"
+"height:22px;margin:-11px;border-radius:50%;background:rgb(255 170 0/.55);border:2px solid #b36b00;pointer-events:none;display:none";p.popover="manual";
document.body.append(p);addEventListener("mousemove",e=>{p.style.display="block";p.hidePopover();p.showPopover();p.style.left=e.clientX+"px";p.style.top=e.clientY+"px"},true);
addEventListener("mousedown",()=>p.style.background="rgb(255 90 0/.9)",true);addEventListener("mouseup",()=>p.style.background="rgb(255 170 0/.55)",true)})"""
SETTLED = "() => document.querySelectorAll('.line.clear,.line.dispute,.line.ask').length"


class Recorder:
    def __init__(self, page, out: Path):
        self.page, self.out, self.marks, self.n, self.last, self.held = page, out, [], 0, 0, None
        self.cdp = page.context.new_cdp_session(page)
        self.cdp.on("Page.screencastFrame", self._frame)
        (out / "frames").mkdir(parents=True)
        self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 90, "maxWidth": 1920, "maxHeight": 1080})

    def _frame(self, f):
        now = f["metadata"]["timestamp"]
        if self.held and now - self.held[0] >= 0.03:
            self._save()
        self.held = now, f["data"]
        if now - self.last >= 0.03:  # the video has 30 pictures a second, and more would only slow the computer and the check down
            self._save()
        self.cdp.send("Page.screencastFrameAck", {"sessionId": f["sessionId"]})

    def _save(self):
        if self.held:  # the last picture before a pause is always saved, because it is what the screen goes on showing
            self.last, data = self.held
            self.n, self.held = self.n + 1, None
            (self.out / "frames" / f"{self.last:.3f}.jpg").write_bytes(base64.b64decode(data))

    def mark(self, name):
        self._save()
        self.marks.append([round(time.time(), 3), name])
        (self.out / "marks.json").write_text(json.dumps(self.marks, indent=1), encoding="utf-8")
        print(f"{name} ({self.n} pictures)", flush=True)

    def rest(self, seconds):
        self.page.wait_for_timeout(seconds * 1000)

    def to(self, target):
        target.evaluate("e => e.scrollIntoView({behavior: 'smooth', block: 'center'})")
        self.rest(0.9)
        box = target.bounding_box()
        self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=30)
        self.rest(0.3)

    def press(self, target):
        self.to(target)
        self.page.mouse.down()
        self.rest(0.12)
        self.page.mouse.up()
        self.rest(0.5)


def start(home: Path) -> subprocess.Popen:
    log = (home / "server.log").open("a", encoding="utf-8")
    server = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "recoup", "serve", "--port", str(PORT)], cwd=home, stdout=log, stderr=log)
    for _ in range(240):
        try:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(URL, timeout=2).close()
            return server
        except OSError:
            if server.poll() is not None:
                break
            time.sleep(0.25)
    server.kill()
    sys.exit(f"Recoup did not start. See {home / 'server.log'}")


def killed(r: Recorder, home: Path, servers: list) -> None:
    page = r.page
    page.locator('[data-invoice="INV-2041"]').click()
    r.mark("invoice")
    r.rest(3)
    r.press(page.locator("#run"))
    r.mark("check")
    page.wait_for_function(f"({SETTLED})() >= 3", timeout=240_000)
    r.rest(0.8)
    r.mark("kill")
    servers[-1].kill()
    servers[-1].wait()
    r.rest(4)
    servers.append(start(home))
    r.mark("restart")
    finish(r)
    lines = page.locator(".line")
    r.mark("evidence")
    r.press(lines.nth(0).locator(".proof button", has_text="SA-2026"))
    r.rest(3)
    r.press(page.locator("#dialog button.main"))
    r.mark("correct")
    r.press(lines.nth(1).locator("summary"))
    r.rest(3)
    r.mark("accept")
    fee = lines.filter(has_text="Pallet handling fee")
    if fee.locator("button", has_text="Accept charge").count():
        r.press(fee.locator("input[type=text]"))
        page.keyboard.type("We asked for pallets", delay=45)
        r.press(fee.locator("input[type=checkbox]"))
        r.press(fee.locator("button", has_text="Accept charge"))
        r.rest(1)
    r.mark("approve")
    while page.locator("button", has_text="Approve dispute").count():
        r.press(page.locator("button", has_text="Approve dispute").first)
    r.press(page.locator("#letter button", has_text="Write the email"))
    r.mark("write")
    page.wait_for_selector("#letter textarea", timeout=180_000)
    r.mark("email")
    r.to(page.locator("#letter textarea"))
    r.rest(5)


def unseen(r: Recorder, home: Path, servers: list, folder="unseen", invoice="AN-20877") -> None:
    page, files = r.page, sorted((HERE / folder).iterdir())
    r.press(page.locator("#add"))
    r.mark("add")
    page.set_input_files("#dialog input[type=file]", files)
    page.wait_for_function(f"document.querySelectorAll('.papers li b').length === {len(files)}", timeout=240_000)
    page.screenshot(path=r.out / "papers.png")
    if page.locator("#dialog select").first.input_value():
        sys.exit("The page did not see that these papers are from a new supplier.")
    for paper in page.locator(".papers li").all():
        print(paper.locator("b").inner_text(), paper.locator("select").input_value(), paper.locator("input").input_value(), sep=" | ")
    r.rest(3)
    r.press(page.locator("#dialog button", has_text="Add these papers"))
    page.wait_for_function("document.querySelector('#title').textContent === '" + invoice + "'", timeout=20_000)
    r.mark("new")
    r.rest(2.5)
    r.press(page.locator("#run"))
    r.mark("check")
    finish(r)


def photos(r: Recorder, home: Path, servers: list) -> None:
    unseen(r, home, servers, "unseen_photos", "LN-3312")


def finish(r: Recorder) -> None:
    r.page.wait_for_function("!document.querySelector('#totals').hidden", timeout=300_000)
    r.mark("done")
    r.rest(1.5)
    r.to(r.page.locator("#totals"))
    print("totals:", " | ".join(r.page.locator("#totals").inner_text().split("\n")), flush=True)
    r.rest(3)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("part", choices=("killed", "unseen", "photos"))
    p.add_argument("--env", default=".env", help="the file with the keys")
    p.add_argument("--out", type=Path, default=Path("demo-recording"))
    p.add_argument("--browser", default="chrome", help="'chrome' for the installed Chrome, or a path")
    a = p.parse_args()
    out = a.out.resolve() / a.part
    if out.exists():
        sys.exit(f"{out} is already there. Give another --out, so that nothing is overwritten.")
    load_dotenv(a.env)
    home = Path(tempfile.mkdtemp(prefix=f"recoup-demo-{a.part}-"))
    servers = [start(home)]  # all of them, so that one started halfway is closed too if something goes wrong
    try:
        with sync_playwright() as play:
            chrome = {"channel": a.browser} if a.browser == "chrome" else {"executable_path": a.browser}
            browser = play.chromium.launch(**chrome, args=["--force-device-scale-factor=1.25"])  # pictures of 1920 x 1080
            page = browser.new_page(viewport={"width": 1536, "height": 864},
                                    reduced_motion="reduce")  # or the beating dot alone would fill the disk with pictures
            page.add_init_script(POINTER)
            page.goto(URL)
            page.wait_for_function("document.querySelector('#invoices button')")
            r = Recorder(page, out)
            try:
                {"killed": killed, "unseen": unseen, "photos": photos}[a.part](r, home, servers)
                r.mark("end")
            finally:
                page.screenshot(path=out / "last.png")
                browser.close()
    finally:
        for server in servers:
            server.kill()
    spent = [cost(t) or 0 for t in (home / "workspace").rglob("trace.jsonl")]
    print(f"dollars: {sum(spent):.4f}\npictures: {out}\nruns: {home / 'workspace' / 'runs'}")


if __name__ == "__main__":
    main()
