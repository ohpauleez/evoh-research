#!/usr/bin/env python3
"""Download the reference papers and rebuild their text extracts.

The paper PDFs and their `pdftotext -layout` extracts are not redistributed in this repository.
`references/papers/papers-manifest.json` records, for each paper, its original URL, the SHA-256 of the
PDF that was read (accessed 2026-11-29 to 2026-12-30) and of the text extract that the research notes
cite. This script downloads each PDF to its original path, checks it against the recorded hash and,
with `--text`, rebuilds the extract (Poppler `pdftotext -layout`; the recorded extracts came from
Poppler 24.02.0, so another version may give a different, still usable, text).

    scripts/fetch_papers.py [--text] [--only NAME ...]

Stdlib only (Python 3.9+). A publisher may serve a newer revision of a paper: the script then keeps
the download as `<name>.pdf` but reports the hash mismatch.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "references" / "papers" / "papers-manifest.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--text", action="store_true", help="also rebuild the pdftotext -layout extracts")
    ap.add_argument("--only", nargs="*", default=(), help="file names (or substrings) to fetch")
    ap.add_argument("--force", action="store_true", help="download even when a matching PDF is present")
    a = ap.parse_args(argv)
    papers = json.loads(MANIFEST.read_text(encoding="utf-8"))["papers"]
    if a.only:
        papers = [p for p in papers if any(o in p["pdf"] for o in a.only)]
    if a.text and shutil.which("pdftotext") is None:
        print("--text needs pdftotext (Poppler)", file=sys.stderr)
        return 2
    problems = 0
    for p in papers:
        pdf, txt = ROOT / p["pdf"], ROOT / p["txt"]
        if not pdf.is_file() or a.force or sha256(pdf) != p["pdf_sha256"]:
            pdf.parent.mkdir(parents=True, exist_ok=True)
            pending = pdf.with_name(pdf.name + ".download")
            try:
                req = urllib.request.Request(p["url"], headers={"User-Agent": "evoh-fetch-papers"})
                with urllib.request.urlopen(req, timeout=120) as resp, pending.open("wb") as out:
                    shutil.copyfileobj(resp, out)
                pending.replace(pdf)
            except OSError as exc:
                pending.unlink(missing_ok=True)
                print(f"FAILED   {p['pdf']}: {exc}", file=sys.stderr)
                problems += 1
                continue
        pdf_ok = sha256(pdf) == p["pdf_sha256"]
        problems += not pdf_ok
        line = f"{'ok      ' if pdf_ok else 'CHANGED '} {p['pdf']}"
        if a.text:
            subprocess.run(["pdftotext", "-layout", str(pdf), str(txt)], check=True)
            line += "; text " + ("identical" if sha256(txt) == p["txt_sha256"] else "differs from the recorded extract")
        print(line + ("" if pdf_ok else f" (expected {p['pdf_sha256'][:12]}, from {p['url']})"))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
