# SPDX-License-Identifier: GPL-3.0-or-later
"""Build (or refresh) the bundled fixture catalog.

    python -m beatwash.catalog.build            # download the latest libraries and rebuild
    python -m beatwash.catalog.build --ofl DIR --qlc DIR   # use local checkouts instead

Sources, both open licensed:
- Open Fixture Library, https://github.com/OpenLightingProject/open-fixture-library (MIT)
- QLC+ fixture definitions, https://github.com/mcallegari/qlcplus (Apache-2.0)

When the same fixture is in both, the OFL version wins because it is more detailed.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import gzip
import io
import json
import re
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

from ..fixtures import parse_profile
from . import CATALOG_FILE, entry_from_profile
from . import ofl as ofl_conv
from . import qlc as qlc_conv

OFL_ZIP = "https://codeload.github.com/OpenLightingProject/open-fixture-library/zip/refs/heads/master"
QLC_ZIP = "https://codeload.github.com/mcallegari/qlcplus/zip/refs/heads/master"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _dedupe_key(manufacturer: str, name: str) -> str:
    maker = _norm(manufacturer.split()[0] if manufacturer.split() else manufacturer)
    maker = {"adj": "american"}.get(maker, maker)
    model = _norm(name)
    if model.startswith(_norm(manufacturer)):
        model = model[len(_norm(manufacturer)):]
    return f"{maker}|{model}"


def _download(url: str, dest: Path, inner: str) -> Path:
    print(f"Downloading {url} ...", flush=True)
    with urllib.request.urlopen(url, timeout=120) as r:
        data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        top = z.namelist()[0].split("/")[0]
        members = [n for n in z.namelist() if n.startswith(f"{top}/{inner}/") or n == f"{top}/LICENSE"]
        z.extractall(dest, members)
    return dest / top


def read_ofl(root: Path) -> List[dict]:
    fixtures_dir = root / "fixtures"
    makers = json.loads((fixtures_dir / "manufacturers.json").read_text(encoding="utf-8"))
    out = []
    for path in sorted(fixtures_dir.glob("*/*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if "redirectTo" in data or "modes" not in data:
            continue
        maker_key = path.parent.name
        maker = (makers.get(maker_key) or {}).get("name", maker_key)
        rel = f"{maker_key}/{path.stem}"
        try:
            prof = ofl_conv.normalize(data, maker, rel)
            parse_profile("check", prof)
        except Exception as e:      # skip a broken fixture, keep the rest
            print(f"  skipped OFL {rel}: {e}", file=sys.stderr)
            continue
        out.append({"id": f"ofl:{rel}", "profile": prof})
    return out


def read_qlc(root: Path) -> List[dict]:
    fixtures_dir = root / "resources" / "fixtures"
    out = []
    for path in sorted(fixtures_dir.glob("*/*.qxf")):
        rel = f"{path.parent.name}/{path.stem}"
        try:
            prof = qlc_conv.convert(path.read_text(encoding="utf-8"), rel)
            parse_profile("check", prof)
        except Exception as e:
            print(f"  skipped QLC+ {rel}: {e}", file=sys.stderr)
            continue
        out.append({"id": f"qlc:{rel}", "profile": prof})
    return out


def build(ofl_root: Optional[Path], qlc_root: Optional[Path], out_file: Path = CATALOG_FILE) -> dict:
    entries: List[dict] = []
    seen: Dict[str, str] = {}
    counts = {}
    for label, items in (("ofl", read_ofl(ofl_root) if ofl_root else []),
                         ("qlc", read_qlc(qlc_root) if qlc_root else [])):
        added = 0
        for item in items:
            prof = item["profile"]
            key = _dedupe_key(prof["manufacturer"], prof["name"])
            if key in seen:
                continue
            seen[key] = item["id"]
            entries.append(entry_from_profile(item["id"], prof))
            added += 1
        counts[label] = added
    entries.sort(key=lambda e: (e["manufacturer"].lower(), e["name"].lower()))
    catalog = {
        "built": _dt.date.today().isoformat(),
        "counts": counts,
        "licenses": {
            "ofl": "Open Fixture Library fixture data, MIT License, (c) Florian Edelmann, Felix Edelmann "
                   "and contributors. https://github.com/OpenLightingProject/open-fixture-library",
            "qlc": "QLC+ fixture definitions, Apache License 2.0, (c) Massimo Callegari and contributors. "
                   "https://github.com/mcallegari/qlcplus",
        },
        "fixtures": entries,
    }
    raw = json.dumps(catalog, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(out_file, "wb", compresslevel=9, mtime=0) as f:
        f.write(raw)
    return catalog


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Rebuild Beatwash's fixture catalog")
    ap.add_argument("--ofl", type=Path, help="local open-fixture-library checkout")
    ap.add_argument("--qlc", type=Path, help="local qlcplus checkout")
    ap.add_argument("--out", type=Path, default=CATALOG_FILE)
    args = ap.parse_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        ofl_root = args.ofl or _download(OFL_ZIP, Path(tmp) / "ofl", "fixtures")
        qlc_root = args.qlc or _download(QLC_ZIP, Path(tmp) / "qlc", "resources/fixtures")
        cat = build(ofl_root, qlc_root, args.out)
    print(f"Fixture catalog: {len(cat['fixtures'])} fixtures "
          f"({cat['counts'].get('ofl', 0)} from Open Fixture Library, {cat['counts'].get('qlc', 0)} more from QLC+)"
          f" -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
