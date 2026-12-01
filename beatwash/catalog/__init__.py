# SPDX-License-Identifier: GPL-3.0-or-later
"""The built-in fixture catalog: every fixture from Open Fixture Library and QLC+.

The catalog ships as one gzipped JSON file (``fixtures.json.gz``) built by
``python -m beatwash.catalog.build``. Each entry holds a ready-to-use profile in the
same OFL-style format as ``beatwash/profiles``. Adding a catalog fixture to a show
copies its profile into the user's profile folder, so a show keeps working even if
the catalog changes later.
"""

from __future__ import annotations

import gzip
import json
import re
import threading
from pathlib import Path
from typing import Dict, List, Optional

from ..fixtures import ProfileLibrary, fixture_kind, parse_profile

CATALOG_FILE = Path(__file__).parent / "fixtures.json.gz"
# Beatwash's own profiles, written from manufacturers' manuals for fixtures the open
# libraries lack or get wrong (every Chauvet DJ GigBAR). Each is ``<maker>/<model>.json``,
# listed as ``beatwash:<maker>/<model>``; ``source.replaces`` hides library entries it fixes.
EXTRA_DIR = Path(__file__).parent / "extra"

_FEATURES = (
    ("intensity", "dimmer"), ("red", "RGB"), ("white", "white"), ("amber", "amber"), ("uv", "UV"),
    ("lime", "lime"), ("cyan", "CMY"), ("color_wheel", "color wheel"), ("gobo", "gobo"),
    ("pan", "pan/tilt"), ("strobe", "strobe"), ("fog", "fog"),
)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def profile_key(catalog_id: str) -> str:
    """Profile file name for a catalog fixture, e.g. "ofl-shehds-led-flat-par-7x18w"."""
    return re.sub(r"[^a-z0-9]+", "-", catalog_id.lower()).strip("-")


def entry_from_profile(cid: str, prof: dict) -> dict:
    p = parse_profile(profile_key(cid), prof)
    modes = []
    feats: List[str] = []
    for m in p.modes:
        modes.append({"name": m.name, "channels": m.footprint, "heads": len(m.heads)})
        for role, label in _FEATURES:
            if m.has(role) and label not in feats:
                feats.append(label)
    feats.sort(key=lambda f: [lbl for _, lbl in _FEATURES].index(f))
    pixels = max((len(m.heads) for m in p.modes), default=0)
    if pixels > 1:
        feats.append(f"{pixels} pixels")
    return {
        "id": cid, "manufacturer": p.manufacturer, "name": p.name, "categories": p.categories,
        "hazard": p.hazard, "source": cid.split(":", 1)[0], "features": feats, "modes": modes,
        # kept as text so loading the catalog stays fast and small; parsed on install
        "profile": json.dumps(prof, separators=(",", ":"), ensure_ascii=False),
    }


class Catalog:
    def __init__(self, path: Path = CATALOG_FILE, extra: Optional[Path] = EXTRA_DIR):
        self.path = path
        self.extra = extra
        self._lock = threading.Lock()
        self._data: Optional[dict] = None
        self._by_id: Dict[str, dict] = {}
        self._hay: Dict[str, tuple] = {}

    # ------------------------------------------------------------------ loading
    @property
    def available(self) -> bool:
        return self.path.is_file()

    def _load(self) -> dict:
        with self._lock:
            if self._data is None:
                if not self.path.is_file():
                    self._data = {"fixtures": [], "counts": {}, "built": None, "licenses": {}}
                else:
                    with gzip.open(self.path, "rt", encoding="utf-8") as f:
                        self._data = json.load(f)
                self._add_extra(self._data)
                for e in self._data["fixtures"]:
                    self._by_id[e["id"]] = e
                    words = " ".join([e["manufacturer"], e["name"], *e["categories"], *e["features"],
                                      *(f"{m['channels']}ch {m['name']}" for m in e["modes"])]).lower()
                    self._hay[e["id"]] = (words, _norm(words), e["manufacturer"].lower(), e["name"].lower())
            return self._data

    def _add_extra(self, data: dict) -> None:
        if not self.extra or not self.extra.is_dir():
            return
        added: List[dict] = []
        hidden: set = set()
        for path in sorted(self.extra.glob("*/*.json")):
            prof = json.loads(path.read_text(encoding="utf-8"))
            added.append(entry_from_profile(f"beatwash:{path.parent.name}/{path.stem}", prof))
            hidden.update((prof.get("source") or {}).get("replaces") or [])
        if not added:
            return
        fixtures = [e for e in data["fixtures"] if e["id"] not in hidden] + added
        fixtures.sort(key=lambda e: (e["manufacturer"].lower(), e["name"].lower()))
        data["fixtures"] = fixtures
        data.setdefault("counts", {})["beatwash"] = len(added)

    def info(self) -> dict:
        d = self._load()
        cats: Dict[str, int] = {}
        makers: Dict[str, int] = {}
        for e in d["fixtures"]:
            for c in e["categories"]:
                cats[c] = cats.get(c, 0) + 1
            makers[e["manufacturer"]] = makers.get(e["manufacturer"], 0) + 1
        return {"total": len(d["fixtures"]), "built": d.get("built"), "counts": d.get("counts", {}),
                "licenses": d.get("licenses", {}),
                "categories": sorted(cats.items(), key=lambda kv: -kv[1]),
                "manufacturers": sorted(makers.items(), key=lambda kv: kv[0].lower())}

    # ------------------------------------------------------------------ search
    @staticmethod
    def summary(e: dict) -> dict:
        out = {k: e[k] for k in ("id", "manufacturer", "name", "categories", "hazard", "source",
                                 "features", "modes")}
        out["kind"] = fixture_kind(e["categories"], e["name"], e["hazard"])
        return out

    def search(self, q: str = "", category: str = "", manufacturer: str = "", channels: int = 0,
               limit: int = 50, offset: int = 0) -> dict:
        d = self._load()
        tokens = [t for t in q.lower().split() if t]
        hits = []
        for e in d["fixtures"]:
            if category and category not in e["categories"]:
                continue
            if manufacturer and e["manufacturer"].lower() != manufacturer.lower():
                continue
            if channels and not any(m["channels"] == channels for m in e["modes"]):
                continue
            words, normed, maker, name = self._hay[e["id"]]
            score = 0
            ok = True
            for t in tokens:
                nt = _norm(t)
                m = re.fullmatch(r"(\d+)\s*-?\s*(ch|channels?)", t)
                if m:
                    if not any(md["channels"] == int(m.group(1)) for md in e["modes"]):
                        ok = False
                        break
                    score += 2
                    continue
                if t in words or (nt and nt in normed):
                    score += 1
                    if maker.startswith(t) or _norm(maker).startswith(nt):
                        score += 3
                    if re.search(r"(^|[^a-z0-9])" + re.escape(t), name):
                        score += 2
                else:
                    ok = False
                    break
            if ok:
                hits.append((-score, e["manufacturer"].lower(), e["name"].lower(), e))
        hits.sort(key=lambda h: h[:3])
        return {"total": len(hits), "results": [self.summary(h[3]) for h in hits[offset:offset + limit]]}

    def get(self, cid: str) -> dict:
        self._load()
        return self._by_id[cid]

    def profile(self, cid: str) -> dict:
        """The fixture's full profile (OFL-style JSON)."""
        return json.loads(self.get(cid)["profile"])

    # ------------------------------------------------------------------ install
    def install(self, lib: ProfileLibrary, cid: str, folder: Path) -> str:
        """Make catalog fixture ``cid`` available in ``lib``; returns its profile key."""
        key = profile_key(cid)
        if key not in lib.profiles:
            lib.add(key, self.profile(cid), folder)
        return key
