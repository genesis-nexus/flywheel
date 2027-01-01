"""Build a standalone Flywheel preview, including example runs and local assets."""

import argparse
import base64
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"


def data_url(path, mime):
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def build(output):
    css = (UI / "style.css").read_text(encoding="utf-8")
    for font in (UI / "assets").glob("*.woff2"):
        css = css.replace("/assets/" + font.name, data_url(font, "font/woff2"))

    names = {
        "delivery": "delivery",
        "research": "research",
        "browser": "browser",
        "assisted": "assisted-review",
        "hermes-coding": "hermes-coding",
        "hermes-pr-review": "hermes-pr-review",
    }
    templates = []
    for key, filename in names.items():
        path = ROOT / "templates" / (filename + ".json")
        templates.append({"id": key, "workflow": json.loads(path.read_text(encoding="utf-8"))})

    app = (UI / "app.js").read_text(encoding="utf-8")

    def inline_module(match):
        return 'from "' + data_url(UI / match[1], "application/javascript") + '"'

    app = re.sub(r'from "(\./assets/[^"]+\.js)"', inline_module, app)
    fixture = (ROOT / "examples" / "preview-api.js").read_text(encoding="utf-8")
    program = "const PREVIEW_TEMPLATES = " + json.dumps(templates) + ";\n" + fixture + "\n" + app
    html = (UI / "index.html").read_text(encoding="utf-8")
    html = html.replace('<link rel="stylesheet" href="/style.css" />', "<style>" + css + "</style>")
    html = html.replace('href="/assets/favicon.svg"', 'href="' + data_url(UI / "assets" / "favicon.svg", "image/svg+xml") + '"')
    banner = ('<footer class="preview-note">Offline preview. Runs and decisions are simulated. '
              '<a href="#/outcomes?kind=all">Browse sample outcomes</a></footer>')
    html = html.replace('<script type="module" src="/app.js"></script>',
                        banner + '<script type="module">' + program.replace("</script", "<\\/script") + "</script>")
    licenses = "\n".join(p.read_text(encoding="utf-8") for p in sorted((UI / "assets").glob("*LICENSE.txt")))
    html = html.replace("</body>", '<script type="text/plain" id="third-party-notices">' + licenses + "</script></body>")
    output.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
