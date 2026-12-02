"""Refresh device_search/product_codes.json: FDA's name for every device product code.

Source: openFDA device classification (FDA's product code database), one public file, no API key:
  https://download.open.fda.gov/device/classification/device-classification-0001-of-0001.json.zip

The chatbot uses the names to turn a device type in a question ("insulin pumps") into product
codes (device_search/device_types.py), and the search index stores them (product_codes table).
The file is a dated snapshot in git: FDA adds a few codes a month, so refresh it now and then
(the date is in the file) and commit it with the tests passing.

Usage (from Model-Development/chatbot/):
    python scripts/fetch_product_codes.py                 # download and write the snapshot
    python scripts/fetch_product_codes.py --from-file classification.json   # an unzipped copy
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

URL = "https://download.open.fda.gov/device/classification/device-classification-0001-of-0001.json.zip"
OUT = Path(__file__).resolve().parents[1] / "device_search" / "product_codes.json"
MAX_BYTES = 50_000_000            # the zip is about 3 MB; refuse anything far larger


def snapshot(classification: dict) -> dict:
    """openFDA classification JSON -> the snapshot: {source, last_updated, codes: {code: [name,
    medical specialty or None]}}, codes sorted. A code listed twice keeps its first name. Pure."""
    codes: dict[str, dict] = {}
    for r in classification.get("results", []):
        code = (r.get("product_code") or "").strip().upper()
        name = " ".join((r.get("device_name") or "").split())
        if len(code) != 3 or not code.isalnum() or not name or code in codes:
            continue
        codes[code] = [name, (r.get("medical_specialty_description") or "").strip() or None]
    if not codes:
        raise ValueError("no product codes in the classification file")
    return {"source": URL, "last_updated": classification.get("meta", {}).get("last_updated"),
            "codes": dict(sorted(codes.items()))}


def dumps(snap: dict) -> str:
    """The snapshot as JSON with one product code per line (small, readable diffs). Pure."""
    head = {k: v for k, v in snap.items() if k != "codes"}
    lines = [json.dumps(c) + ": " + json.dumps(v, ensure_ascii=False) for c, v in snap["codes"].items()]
    return (json.dumps(head, ensure_ascii=False)[:-1] + ',\n"codes": {\n' + ",\n".join(lines) + "\n}}\n")


def download(url: str = URL) -> dict:
    with urllib.request.urlopen(url, timeout=120) as resp:          # noqa: S310 (fixed https URL)
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{url}: larger than {MAX_BYTES} bytes")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n.endswith(".json")]
        if len(names) != 1:
            raise ValueError(f"expected one JSON file in the zip, got {names}")
        return json.loads(z.read(names[0]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from-file", type=Path, help="an unzipped classification JSON instead of the download")
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    raw = json.loads(a.from_file.read_text()) if a.from_file else download()
    snap = snapshot(raw)
    a.out.write_text(dumps(snap))
    print(f"{a.out}: {len(snap['codes'])} product codes (FDA last_updated {snap['last_updated']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
