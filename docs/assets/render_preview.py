# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow>=10"]
# ///
"""Render docs/assets/cleanroom-preview.png from real `cleanroom` output.

    uv run docs/assets/render_preview.py --cleanroom /path/to/venv/bin/cleanroom

It runs the offline README demo (scripts/readme_demo.py) in a temporary
directory with the given `cleanroom` executable, so pass one installed from
the wheel, not the source tree. Every command and output line in the image is
exactly what the CLI printed. Only the colours, the step comments from the
demo, and the exit code badges are added. A headless Chromium-based browser
(Edge, Chrome, or Chromium) takes the screenshot, and Pillow trims and
compresses it.
"""

from __future__ import annotations

import argparse
import getpass
import html
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = REPO / "docs" / "assets" / "cleanroom-preview.png"
CSS_WIDTH = 1000
SCALE = 2.4  # 1000 CSS px wide renders 2400 px wide
BACKGROUND = (13, 17, 23)

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "microsoft-edge",
    "google-chrome",
    "chromium",
    "chromium-browser",
]

CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { background: #0d1117; }
body { width: %(width)dpx; padding: 28px; }
.window {
  background: #161b22; border: 1px solid #30363d; border-radius: 12px; overflow: hidden;
}
.bar {
  display: flex; align-items: center; gap: 8px; padding: 12px 16px;
  background: #1c2129; border-bottom: 1px solid #30363d;
}
.dot { width: 12px; height: 12px; border-radius: 50%%; }
.title {
  margin-left: 12px; color: #9da7b3; font: 600 14px/1 system-ui, "Segoe UI", sans-serif;
}
.term {
  padding: 18px 22px 20px; color: #d1d7e0;
  font: 14.5px/1.5 "Cascadia Mono", "JetBrains Mono", "SF Mono", Menlo, Consolas,
    "DejaVu Sans Mono", monospace;
}
.line { white-space: pre-wrap; padding-left: 4ch; text-indent: -4ch; }
.w { white-space: nowrap; }
.step { margin-top: 14px; }
.step:first-child { margin-top: 0; }
.comment { color: #7d8590; }
.prompt { color: #3fb950; }
.cmd { color: #e6edf3; font-weight: 600; }
.badge {
  display: inline-block; margin-left: 10px; padding: 0 7px; border-radius: 6px;
  font-size: 12px; line-height: 19px; font-weight: 600; text-indent: 0; vertical-align: 1px;
}
.ok { background: #12351f; color: #56d364; }
.bad { background: #3d1418; color: #ff7b72; }
.red { color: #ff7b72; font-weight: 600; }
.green { color: #56d364; font-weight: 600; }
.amber { color: #e3b341; }
.dim { color: #7d8590; }
"""

# Colour only: each pattern wraps matched text in a span and changes no characters.
HIGHLIGHTS = [
    (re.compile(r"\[REDACTED_[A-Z]+\]"), "amber"),
    (re.compile(r"leak check FAILED|\bFAIL\b|REQUEST-CHANGES|vendor rotation violated"), "red"),
    (re.compile(r"\[secret\] [\w.-]+"), "red"),
    (re.compile(r"\bPASS\b|leak check: clean|MERGE-QUALITY|isolation clean"), "green"),
    (re.compile(r"manifest sha256: [0-9a-f]{64}"), "dim"),
]


def words(text: str) -> str:
    """Escape text and keep each word whole, so lines wrap only at spaces, never at a hyphen."""
    return re.sub(r"\S+", lambda m: f'<span class="w">{html.escape(m.group(0))}</span>', text)


def highlight(line: str) -> str:
    spans: list[tuple[int, int, str]] = []
    for pattern, css in HIGHLIGHTS:
        for match in pattern.finditer(line):
            if all(match.end() <= start or match.start() >= end for start, end, _ in spans):
                spans.append((match.start(), match.end(), css))
    out, pos = [], 0
    for start, end, css in sorted(spans):
        out.append(words(line[pos:start]))
        out.append(f'<span class="{css}">{words(line[start:end])}</span>')
        pos = end
    out.append(words(line[pos:]))
    return "".join(out)


def build_html(results) -> str:
    steps = []
    for result in results:
        step = result.step
        if not step.shown:
            continue
        parts = []
        if step.comment:
            parts.append(f'<div class="line comment"># {html.escape(step.comment)}</div>')
        badge = ""
        if step.command.startswith("cleanroom "):
            css = "ok" if result.exit_code == 0 else "bad"
            badge = f'<span class="badge {css}">exit {result.exit_code}</span>'
        parts.append(
            f'<div class="line"><span class="prompt">$ </span>'
            f'<span class="cmd">{words(step.command)}</span>{badge}</div>'
        )
        for line in result.output.rstrip("\n").split("\n"):
            parts.append(f'<div class="line">{highlight(line) or "&nbsp;"}</div>')
        steps.append(f'<div class="step">{"".join(parts)}</div>')
    dots = "".join(
        f'<span class="dot" style="background:{c}"></span>'
        for c in ("#ff5f57", "#febc2e", "#28c840")
    )
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><style>'
        + CSS % {"width": CSS_WIDTH}
        + '</style></head><body><div class="window"><div class="bar">'
        + dots
        + '<span class="title">cleanroom: offline demo with mock judges, no API keys</span>'
        + '</div><div class="term">'
        + "".join(steps)
        + "</div></div></body></html>"
    )


def check_private(results) -> None:
    """Refuse to render output that names this machine or account."""
    home = str(Path.home())
    needles = {home, home.replace("\\", "/"), getpass.getuser(), platform.node()}
    for result in results:
        text = result.step.command + "\n" + result.output
        for needle in needles:
            if needle and needle.lower() in text.lower():
                sys.exit(
                    f"refusing to render: output of {result.step.command!r} names this machine"
                )


def find_browser(explicit: str | None) -> str:
    for candidate in [explicit] if explicit else BROWSERS:
        found = shutil.which(candidate) or (candidate if Path(candidate).is_file() else None)
        if found:
            return found
    sys.exit("no Chromium-based browser found; pass --browser")


def screenshot(browser: str, page: Path, out: Path, profile: Path) -> None:
    subprocess.run(
        [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--disable-extensions",
            f"--user-data-dir={profile}",
            f"--force-device-scale-factor={SCALE}",
            f"--window-size={CSS_WIDTH},3200",
            f"--screenshot={out}",
            page.as_uri(),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    # On Windows the Edge launcher can exit before the screenshot is written.
    deadline = time.monotonic() + 60
    last = -1
    while time.monotonic() < deadline:
        size = out.stat().st_size if out.is_file() else -1
        if size > 0 and size == last:
            return
        last = size
        time.sleep(0.5)
    sys.exit(f"the browser did not write {out}")


def trim_and_compress(raw: Path, out: Path) -> None:
    image = Image.open(raw).convert("RGB")
    width, height = image.size
    pixels = image.load()
    bottom = height - 1
    while bottom > 0 and all(pixels[x, bottom] == BACKGROUND for x in range(0, width, 3)):
        bottom -= 1
    if bottom >= height - 2:
        sys.exit("the page is taller than the screenshot window; raise --window-size")
    margin = round(28 * SCALE)
    image = image.crop((0, 0, width, min(height, bottom + 1 + margin)))
    quantized = image.quantize(colors=96, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    quantized.save(out, optimize=True)


def load_demo():
    path = REPO / "scripts" / "readme_demo.py"
    spec = importlib.util.spec_from_file_location("readme_demo", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cleanroom", default=shutil.which("cleanroom"), help="CLI to run")
    parser.add_argument("--browser", help="path to Edge, Chrome, or Chromium")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--html", type=Path, help="also save the generated HTML here")
    args = parser.parse_args()
    if not args.cleanroom:
        sys.exit("cleanroom is not on PATH; pass --cleanroom")
    cleanroom = Path(args.cleanroom).resolve()
    if REPO in cleanroom.parents:
        sys.exit("pass a cleanroom installed from the wheel outside this checkout")
    browser = find_browser(args.browser)
    demo = load_demo()

    with tempfile.TemporaryDirectory(
        prefix="cleanroom-preview-", ignore_cleanup_errors=True
    ) as tmp:
        root = Path(tmp)
        work = root / "demo"
        work.mkdir()
        env = {**os.environ, "NO_COLOR": "1", "COLUMNS": "120"}
        results = demo.run_demo(cleanroom, work, env=env)
        check_private(results)
        page = root / "preview.html"
        page.write_text(build_html(results), encoding="utf-8")
        if args.html:
            shutil.copyfile(page, args.html)
        raw = root / "raw.png"
        screenshot(browser, page, raw, root / "profile")
        trim_and_compress(raw, args.output)

    with Image.open(args.output) as image:
        size = args.output.stat().st_size
        print(f"wrote {args.output} ({image.width}x{image.height}, {size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
