"""Visual bench: screenshot key pages at four viewports and flag layout problems.

usage: .venv/bin/python visualbench/run.py [base_url] [path ...]
default base_url http://127.0.0.1:8083 (a local `uvicorn main:app`). Screenshots land in
visualbench/shots/ (gitignored); problems print to stdout and the exit code is 1 if any.
"""
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).parent / "shots"
PAGES = ["/", "/playground", "/subscribe", "/signup", "/docs", "/tools", "/use-cases", "/text-to-speech"]
VIEWPORTS = [
    ("phone-se", 320, 568, True),
    ("phone", 390, 844, True),
    ("tablet", 820, 1180, True),
    ("desktop", 1366, 800, False),
]

PROBE = """(mobile) => {
  const de = document.documentElement;
  const small = [];
  if (mobile) {
    for (const el of document.querySelectorAll('a, button, input:not([type=checkbox]):not([type=radio]), select, summary')) {
      const b = el.getBoundingClientRect();
      if (!b.width || !b.height || getComputedStyle(el).visibility === 'hidden') continue;
      if (el.closest('p, li, article, .article, footer, pre, code') && el.tagName === 'A') continue;
      if (b.height < 32 || b.width < 32) small.push(`${el.tagName.toLowerCase()}:${(el.textContent || el.getAttribute('name') || '').trim().slice(0, 24)} ${Math.round(b.width)}x${Math.round(b.height)}`);
    }
  }
  const broken = [...document.images].filter(i => i.complete && !i.naturalWidth && i.src).map(i => i.src);
  return { overflow: de.scrollWidth - de.clientWidth, small, broken };
}"""


def main():
    args = sys.argv[1:]
    base = args.pop(0).rstrip("/") if args and args[0].startswith("http") else "http://127.0.0.1:8083"
    pages = args or PAGES
    OUT.mkdir(parents=True, exist_ok=True)
    problems = []
    with sync_playwright() as p:
        # VISUALBENCH_CHROME: use an already-downloaded chromium when the pinned one is missing
        browser = p.chromium.launch(executable_path=os.getenv("VISUALBENCH_CHROME") or None)
        for name, w, h, mobile in VIEWPORTS:
            ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                      device_scale_factor=1)
            for path in pages:
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)[:120]))
                t0 = time.time()
                resp = page.goto(base + path, wait_until="load", timeout=60000)
                load_ms = int((time.time() - t0) * 1000)
                page.wait_for_timeout(800)
                r = page.evaluate(PROBE, mobile)
                tag = f"{name} {path}"
                if resp is None or resp.status >= 400:
                    problems.append(f"{tag}: HTTP {resp.status if resp else 'none'}")
                if r["overflow"] > 0:
                    problems.append(f"{tag}: horizontal overflow {r['overflow']}px")
                if r["broken"]:
                    problems.append(f"{tag}: broken images {', '.join(r['broken'][:3])}")
                if r["small"]:
                    problems.append(f"{tag}: {len(r['small'])} small tap targets e.g. {'; '.join(r['small'][:3])}")
                if errors:
                    problems.append(f"{tag}: JS errors {errors[:2]}")
                slug = path.strip("/").replace("/", "_") or "home"
                page.screenshot(path=str(OUT / f"{name}_{slug}.png"), full_page=False)
                print(f"{tag}: load {load_ms}ms")
                page.close()
            ctx.close()
        browser.close()
    print("\n".join(problems) if problems else "no problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
