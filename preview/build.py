"""Build the Claude preview page: the real frontend plus an in-browser mock backend.

    python preview/build.py OUT_DIR            # records fresh demo data, then assembles the page
    python preview/build.py OUT_DIR --no-record   # reuse OUT_DIR/data.json

OUT_DIR then holds index.html, css/, js/ and data.json: a static page with no server. The same
frontend code runs in the app and in the preview; `window.NAVTARK_PREVIEW` switches js/ui.js to
preview/demo.js, which answers the API from data.json.
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BANNER = ('<div style="background:#2a210a;color:#ffd479;border-bottom:1px solid #6a5418;padding:6px 16px;font-size:12px">'
          "Preview inside Claude: prices are the app's recorded demo feed and the desk agents are its offline rule-based "
          "brains. Trading, the desks, your own strategies, backtests and Ask Claude all work here with paper money. "
          "The app on your computer uses live Kite or Upstox prices.</div>")
CHARTS = '<script src="https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>'


def main():
    out = Path(sys.argv[1]).resolve()
    record = "--no-record" not in sys.argv
    out.mkdir(parents=True, exist_ok=True)
    if record:
        subprocess.run([sys.executable, str(ROOT / "preview" / "record.py"), str(out / "data.json")], check=True)
        subprocess.run([sys.executable, str(ROOT / "preview" / "record_oversight.py"), str(out / "data_oversight.json")], check=True)
    for sub in ("css", "js"):
        if (out / sub).exists():
            shutil.rmtree(out / sub)
        shutil.copytree(ROOT / "frontend" / sub, out / sub)
    for f in (ROOT / "preview").glob("*.js"):
        shutil.copy(f, out / "js" / f.name)

    html = (ROOT / "frontend" / "index.html").read_text()
    vendor = '<script src="/static/vendor/lightweight-charts.standalone.production.js"></script>'
    assert vendor in html and '<main id="view"></main>' in html
    html = html.replace(vendor, "<script>window.NAVTARK_PREVIEW = true;</script>\n  " + CHARTS)
    html = html.replace("/static/", "")
    title = html[html.index("<title>"):html.index("</title>") + 8]
    html = html.replace(title, "<title>Navtark trading desk preview</title>\n  <meta name=\"claude:search\" content=\"Navtark multi-agent "
                        "LLM trading desk preview: paper trading for NSE stocks, MCX commodities and currency futures, with COS and "
                        "agent debate, hybrid and algorithmic desks, strategy builder and backtests\" />")
    html = html.replace('<main id="view"></main>', BANNER + '\n  <main id="view"></main>')
    html = html.replace("Prices: Kite or Upstox (NSE, MCX, NSE currency) · News: Google News RSS", "Preview: recorded demo prices and headlines")
    (out / "index.html").write_text(html)
    files = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
    print("built", out, files)


if __name__ == "__main__":
    main()
