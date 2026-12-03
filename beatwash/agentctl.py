# SPDX-License-Identifier: GPL-3.0-or-later
"""Command line for agent control of a running Beatwash (docs/agent-control.md).

    python -m beatwash.agentctl status                  what the rig gets right now, and why
    python -m beatwash.agentctl identify par-1          that fixture steady white, the rest dark
    python -m beatwash.agentctl set group:Bars --color red --dimmer 0.5
    python -m beatwash.agentctl channels par-1 1=255 5=255
    python -m beatwash.agentctl release                 hand the lights back to the music

It talks to the app's own API on this computer, so the app always knows what it's doing.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, List, Optional

DEFAULT_URL = "http://127.0.0.1:8765"


def call(url: str, body: Optional[dict] = None, query: str = "") -> dict:
    req = urllib.request.Request(url.rstrip("/") + "/api/agent" + query,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"},
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("detail", str(e))
        except ValueError:
            detail = str(e)
        raise SystemExit(f"Refused: {detail}") from None
    except OSError as e:
        raise SystemExit(f"Can't reach Beatwash at {url} ({e}). Is it running?") from None


def target(t: str) -> dict:
    if t.lower() == "all":
        return {"all": True}
    if t.lower().startswith("group:"):
        return {"group": t[6:]}
    return {"fixtures": [x for x in t.split(",") if x]}


def show_status(d: dict) -> str:
    c = d["control"]
    lines = [f"Driving the lights: {d['driver']}"
             + (f" (agent {c['agent'] or '?'}, lapses in {c['expires_in_s']} s)" if c["holding"] else ""),
             f"Master {round(d['master'] * 100)}%  Kill {'ON' if d['killed'] else 'off'}  "
             f"Blackout {'ON' if d['blackout'] else 'off'}  Preview only {'ON' if d['preview_only'] else 'off'}"]
    for o in d["outputs"]:
        lines.append(f"Output {o.get('kind')}: " + ", ".join(
            f"{k} {o[k]}" for k in ("port", "connected", "fps", "errors") if k in o))
    for port, t in d.get("timing", {}).items():
        lines.append(f"Timing {port}: " + ", ".join(f"{k} {v}" for k, v in t.items()))
    lines += [f"- {n}" for n in d["notes"]]
    for f in d["fixtures"]:
        if "channels" not in f:
            lines.append(f"{f['name']}: {f.get('error')}")
            continue
        vals = " ".join(f"{c['ch']}:{c['value']}" for c in f["channels"])
        lines.append(f"{f['name']} ({f['id']}) u{f['universe']} @{f['address']} [{f['driven_by']}]  {vals}")
    if c["log"]:
        lines.append("Last agent actions:")
        lines += [f"  {e['at']} {e['by']}: {e['text']}" for e in c["log"][-5:]]
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m beatwash.agentctl", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=DEFAULT_URL)
    p.add_argument("--agent", default="", help="your name, shown on Live (e.g. Claude)")
    p.add_argument("--json", action="store_true", help="print the full JSON readback")
    sub = p.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status")
    st.add_argument("fixture", nargs="?", default="")
    tk = sub.add_parser("take")
    tk.add_argument("--minutes", type=float)
    sub.add_parser("release")
    s = sub.add_parser("set", help="TARGET is ids/names (comma list), group:NAME or all")
    s.add_argument("target")
    s.add_argument("--color", default="white")
    for k in ("dimmer", "white", "amber", "uv", "pan", "tilt"):
        s.add_argument("--" + k, type=float)
    cl = sub.add_parser("clear")
    cl.add_argument("target")
    i = sub.add_parser("identify")
    i.add_argument("fixture")
    i.add_argument("--blink", action="store_true")
    ch = sub.add_parser("channels", help="CH=VALUE pairs; CH is 1-based or the channel name; VALUE 0..255 or auto")
    ch.add_argument("fixture")
    ch.add_argument("values", nargs="+")
    kp = sub.add_parser("kill")
    kp.add_argument("state", choices=("on", "off"))
    mp = sub.add_parser("master")
    mp.add_argument("value", type=float)
    snd = sub.add_parser("send", help="any command as JSON")
    snd.add_argument("body")
    a = p.parse_args(argv)

    body: Optional[dict[str, Any]] = None
    if a.cmd == "status":
        d = call(a.url, query=f"?fixture={urllib.parse.quote(a.fixture)}" if a.fixture else "")
    else:
        if a.cmd == "take":
            body = {"do": "take", **({"minutes": a.minutes} if a.minutes else {})}
        elif a.cmd == "release":
            body = {"do": "release"}
        elif a.cmd == "set":
            body = {"do": "set", **target(a.target), "color": a.color,
                    **{k: getattr(a, k) for k in ("dimmer", "white", "amber", "uv", "pan", "tilt")
                       if getattr(a, k) is not None}}
        elif a.cmd == "clear":
            body = {"do": "clear", **target(a.target)}
        elif a.cmd == "identify":
            body = {"do": "identify", "fixture": a.fixture, "blink": a.blink}
        elif a.cmd == "channels":
            vals: dict[str, Optional[int]] = {}
            for pair in a.values:
                key, _, v = pair.partition("=")
                vals[key] = None if v.lower() == "auto" else int(v)
            body = {"do": "channels", "fixture": a.fixture, "values": vals}
        elif a.cmd == "kill":
            body = {"do": "kill", "on": a.state == "on"}
        elif a.cmd == "master":
            body = {"do": "master", "value": a.value}
        else:
            body = json.loads(a.body)
        if a.agent:
            body["agent"] = a.agent
        d = call(a.url, body)
    print(json.dumps(d, indent=1) if a.json else show_status(d))
    return 0


if __name__ == "__main__":
    sys.exit(main())
