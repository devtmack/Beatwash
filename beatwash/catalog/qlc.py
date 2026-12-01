# SPDX-License-Identifier: GPL-3.0-or-later
"""Convert a QLC+ fixture definition (.qxf, Apache-2.0) into Beatwash's profile format.

QLC+ describes channels by group (Intensity, Colour, Shutter, ...) and optional
presets. This maps them onto the same OFL-style capability types the runtime parser
understands. Free-text capabilities are read with a few keyword rules; anything
unclear becomes a plain capability that Beatwash holds at its default value.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List

_TYPE_TO_CATEGORIES = {
    "Color Changer": ["Color Changer"], "Dimmer": ["Dimmer"], "Effect": ["Effect"], "Fan": ["Fan"],
    "Flower": ["Flower"], "Hazer": ["Hazer"], "LED Bar (Beams)": ["Pixel Bar"],
    "LED Bar (Pixels)": ["Pixel Bar"], "Laser": ["Laser"], "Moving Head": ["Moving Head"],
    "Other": ["Other"], "Scanner": ["Scanner"], "Smoke": ["Smoke"], "Strobe": ["Strobe"],
}

_COLORS = {"Red", "Green", "Blue", "White", "Amber", "UV", "Cyan", "Magenta", "Yellow", "Lime",
           "Indigo", "WarmWhite", "ColdWhite"}
_OFL_COLOR = {"WarmWhite": "Warm White", "ColdWhite": "Cold White"}

# Channel presets that need no capability list
_CHANNEL_PRESETS = {
    "IntensityMasterDimmer": {"type": "Intensity"},
    "IntensityDimmer": {"type": "Intensity"},
    "PositionPan": {"type": "Pan"},
    "PositionTilt": {"type": "Tilt"},
    "PositionXAxis": {"type": "Generic", "comment": "X axis"},
    "PositionYAxis": {"type": "Generic", "comment": "Y axis"},
    "BeamZoomSmallBig": {"type": "Zoom"}, "BeamZoomBigSmall": {"type": "Zoom"},
    "BeamFocusNearFar": {"type": "Focus"}, "BeamFocusFarNear": {"type": "Focus"},
    "ShutterIrisMinToMax": {"type": "Iris"}, "ShutterIrisMaxToMin": {"type": "Iris"},
    "ColorCTOMixer": {"type": "ColorTemperature"}, "ColorCTBMixer": {"type": "ColorTemperature"},
    "ColorCTCMixer": {"type": "ColorTemperature"},
    "PrismRotationSlowFast": {"type": "PrismRotation"}, "PrismRotationFastSlow": {"type": "PrismRotation"},
    "NoFunction": {"type": "NoFunction"},
}

_WORD = re.compile(r"[a-z]+")


def _text(el) -> str:
    return " ".join((el.text or "").split())


def _words(s: str) -> set:
    return set(_WORD.findall(s.lower()))


def _strip_ns(root):
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _shutter_cap(preset: str, text: str, el) -> dict:
    t = text.lower()
    w = _words(t)
    if preset == "ShutterOpen":
        return {"type": "ShutterStrobe", "shutterEffect": "Open"}
    if preset == "ShutterClose":
        return {"type": "ShutterStrobe", "shutterEffect": "Closed"}
    if preset.startswith("StrobeRandom") or "random" in w:
        return {"type": "ShutterStrobe", "shutterEffect": "RandomStrobe"}
    if preset.startswith("Pulse") or "pulse" in w:
        return {"type": "ShutterStrobe", "shutterEffect": "Pulse"}
    if preset.startswith("RampUp"):
        return {"type": "ShutterStrobe", "shutterEffect": "RampUp"}
    if preset.startswith("RampDown"):
        return {"type": "ShutterStrobe", "shutterEffect": "RampDown"}
    if preset.startswith("Strobe"):
        cap = {"type": "ShutterStrobe", "shutterEffect": "Strobe"}
        if preset == "StrobeFreqRange" and el.get("Res1") and el.get("Res2"):
            cap["speedStart"], cap["speedEnd"] = f"{el.get('Res1')}Hz", f"{el.get('Res2')}Hz"
        elif preset.endswith("FastToSlow"):
            cap["speedStart"], cap["speedEnd"] = "fast", "slow"
        elif preset.endswith("SlowToFast"):
            cap["speedStart"], cap["speedEnd"] = "slow", "fast"
        return cap
    if preset in ("LampOn", "LampOff") or preset.startswith("Reset"):
        return {"type": "Maintenance", "comment": text}
    # free text
    if "dimmer" in w or "intensity" in w or "dimming" in w:
        return {"type": "Intensity"}
    if w & {"close", "closed", "blackout", "black"} and "strobe" not in w:
        return {"type": "ShutterStrobe", "shutterEffect": "Closed"}
    if (w & {"open", "on"} and "strobe" not in w) or "no strobe" in t or w <= {"no", "function"} \
            or t in ("off", "none", "") or "no function" in t or "strobe off" in t:
        return {"type": "ShutterStrobe", "shutterEffect": "Open"}
    if w & {"strobe", "flash", "strobing", "strob", "stroboscope"}:
        cap = {"type": "ShutterStrobe", "shutterEffect": "Strobe"}
        hz = re.findall(r"(\d+(?:\.\d+)?)\s*hz", t)
        if len(hz) >= 2:
            cap["speedStart"], cap["speedEnd"] = f"{hz[0]}Hz", f"{hz[1]}Hz"
        elif "fast" in w and "slow" in w:
            fast_first = t.index("fast") < t.index("slow")
            cap["speedStart"], cap["speedEnd"] = ("fast", "slow") if fast_first else ("slow", "fast")
        return cap
    return {"type": "Generic", "comment": text}


def _is_idle(text: str) -> bool:
    t = text.lower().strip()
    return t in ("", "off", "none", "no function", "nothing", "no effect", "no func", "no use",
                 "not used", "unused", "reserved", "no program", "no macro", "stop") or \
        t.startswith("no function") or t.startswith("no effect") or t.startswith("off ")


def _channel(ch, fixture_type: str, has_mixing: bool) -> dict:
    """OFL-style spec for one <Channel>."""
    name = ch.get("Name", "")
    preset = ch.get("Preset", "")
    group_el = ch.find("Group")
    group = (group_el.text or "").strip() if group_el is not None else ""
    byte = int(group_el.get("Byte", "0")) if group_el is not None else 0
    colour = (ch.findtext("Colour") or "").strip()
    caps_el = ch.findall("Capability")
    lname = name.lower()

    # ---- channel presets
    if preset:
        if preset.endswith("Fine"):
            return {"capability": {"type": "Generic", "comment": "fine"}, "_fine": preset[:-4]}
        if preset.startswith("Intensity"):
            c = preset[len("Intensity"):]
            if c in _COLORS:
                return {"capability": {"type": "ColorIntensity", "color": _OFL_COLOR.get(c, c)}}
            if preset in _CHANNEL_PRESETS:
                return {"capability": dict(_CHANNEL_PRESETS[preset])}
            return {"capability": {"type": "Generic", "comment": c}}    # hue / saturation / value
        if preset in ("ShutterStrobeSlowFast", "ShutterStrobeFastSlow"):
            start, end = ("slow", "fast") if preset.endswith("SlowFast") else ("fast", "slow")
            return {"capabilities": [
                {"dmxRange": [0, 9], "type": "ShutterStrobe", "shutterEffect": "Open"},
                {"dmxRange": [10, 255], "type": "ShutterStrobe", "shutterEffect": "Strobe",
                 "speedStart": start, "speedEnd": end}]}
        if preset.startswith("Speed"):
            return {"capability": {"type": "PanTiltSpeed"}}
        if preset in _CHANNEL_PRESETS:
            return {"capability": dict(_CHANNEL_PRESETS[preset])}
        if not caps_el:
            return {"capability": {"type": "Generic", "comment": preset}}

    # ---- fine bytes of grouped channels
    if byte == 1 and group in ("Intensity", "Pan", "Tilt"):
        base = {"Pan": "PositionPan", "Tilt": "PositionTilt"}.get(group) or \
            ("Intensity" + colour if colour in _COLORS else "IntensityDimmer")
        return {"capability": {"type": "Generic", "comment": "fine"}, "_fine": base}
    if byte == 1:
        return {"capability": {"type": "Generic", "comment": "fine"}}

    if group == "Intensity":
        if colour in _COLORS:
            return {"capability": {"type": "ColorIntensity", "color": _OFL_COLOR.get(colour, colour)}}
        return {"capability": {"type": "Intensity"}}
    if group == "Pan":
        return {"capability": {"type": "Pan"}}
    if group == "Tilt":
        return {"capability": {"type": "Tilt"}}

    caps: List[dict] = []
    is_fog = fixture_type in ("Smoke", "Hazer") and group != "Maintenance" and \
        bool(_words(lname) & {"fog", "smoke", "haze", "hazer", "faze", "output", "volume", "pump", "fogger"})
    wheelish = "wheel" in lname or preset == "ColorWheel" or (
        group == "Colour" and not has_mixing and fixture_type in ("Moving Head", "Scanner", "Effect", "Flower"))
    for el in caps_el:
        lo, hi = int(el.get("Min", 0)), int(el.get("Max", 255))
        if hi < lo:
            lo, hi = hi, lo
        cp = el.get("Preset", "")
        text = _text(el)
        res1 = el.get("Res1") or ""
        cap: Dict[str, Any]
        if is_fog:
            cap = {"type": "NoFunction"} if _is_idle(text) or lo == 0 and hi <= 5 else {"type": "FogOutput"}
        elif group == "Shutter" or cp.startswith(("Shutter", "Strobe", "Pulse", "Ramp")):
            cap = _shutter_cap(cp, text, el)
        elif group == "Colour" or cp in ("ColorMacro", "ColorDoubleMacro", "ColorWheelIndex"):
            colors = [c for c in (res1, el.get("Res2") or "") if c.startswith("#")]
            open_slot = bool(_words(text) & {"open", "white", "no"}) and (not colors or colors == ["#ffffff"])
            if wheelish:
                if open_slot or (lo == 0 and _is_idle(text)):
                    cap = {"type": "WheelSlot", "slotType": "Open", "colors": ["#ffffff"]}
                elif cp == "ColorDoubleMacro" or len(colors) != 1:
                    cap = {"type": "WheelRotation" if "rot" in text.lower() else "WheelSlot"}
                else:
                    cap = {"type": "WheelSlot", "slotType": "Color", "colors": colors}
            elif _is_idle(text):
                cap = {"type": "NoFunction"}
            else:
                cap = {"type": "ColorPreset"}
                if colors:
                    cap["colors"] = colors
        elif group == "Gobo" or cp.startswith("Gobo"):
            if "open" in _words(text) or (lo == 0 and _is_idle(text)):
                cap = {"type": "WheelSlot", "slotType": "Open"}
            else:
                cap = {"type": "WheelSlot", "slotType": "Gobo"}
        elif cp in ("LampOn", "LampOff") or cp.startswith("Reset") or group == "Maintenance":
            cap = {"type": "NoFunction"} if _is_idle(text) else {"type": "Maintenance"}
        elif group == "Speed":
            cap = {"type": "PanTiltSpeed"} if _words(lname) & {"pan", "tilt", "movement", "move"} \
                else {"type": "EffectSpeed"}
        elif group == "Effect":
            cap = {"type": "NoFunction"} if _is_idle(text) else {"type": "Effect", "effectName": text[:60]}
        elif group == "Prism":
            cap = {"type": "NoFunction"} if _is_idle(text) else {"type": "Prism"}
        elif group == "Beam":
            cap = {"type": "Zoom" if "zoom" in lname else "Focus" if "focus" in lname
                   else "Iris" if "iris" in lname else "BeamAngle"}
        elif group == "Nothing":
            cap = {"type": "NoFunction"}
        else:
            cap = {"type": "Generic"}
        cap["dmxRange"] = [lo, hi]
        if text and "comment" not in cap:
            cap["comment"] = text[:80]
        caps.append(cap)

    if not caps:
        if is_fog:
            return {"capability": {"type": "FogOutput"}}
        kind = {"Shutter": "Generic", "Colour": "ColorPreset", "Speed": "EffectSpeed",
                "Effect": "Effect", "Maintenance": "Maintenance", "Nothing": "NoFunction"}.get(group, "Generic")
        return {"capability": {"type": kind, "comment": name}}
    caps.sort(key=lambda c: c["dmxRange"][0])
    if len(caps) == 1 and caps[0]["dmxRange"] == [0, 255]:
        return {"capability": caps[0]}
    return {"capabilities": caps}


def convert(xml_text: str, source_path: str = "") -> dict:
    root = _strip_ns(ET.fromstring(xml_text))
    manufacturer = (root.findtext("Manufacturer") or "").strip()
    model = (root.findtext("Model") or "").strip()
    ftype = (root.findtext("Type") or "Other").strip()
    chans = root.findall("Channel")
    presets = {(c.get("Name") or "").strip(): c.get("Preset", "") for c in chans}
    has_mixing = any(p in ("IntensityRed", "IntensityCyan") for p in presets.values()) or any(
        (c.findtext("Colour") or "") in ("Red", "Cyan") for c in chans)

    available: Dict[str, dict] = {}
    base_of: Dict[str, str] = {}          # channel name -> its preset-like base, for fine pairing
    order: List[str] = []
    for c in chans:
        name = (c.get("Name") or "").strip()
        if not name or name in available:
            continue
        spec = _channel(c, ftype, has_mixing)
        available[name] = spec
        order.append(name)
        p = c.get("Preset", "")
        g = c.find("Group")
        if p:
            base_of[name] = p
        elif g is not None and g.get("Byte", "0") == "0" and (g.text or "") in ("Intensity", "Pan", "Tilt"):
            colour = (c.findtext("Colour") or "")
            gt = g.text
            base_of[name] = {"Pan": "PositionPan", "Tilt": "PositionTilt"}.get(gt) or \
                ("Intensity" + colour if colour in _COLORS else "IntensityDimmer")

    modes: List[Dict[str, Any]] = []
    used = set()
    for m in root.findall("Mode"):
        slots = sorted(m.findall("Channel"), key=lambda e: int(e.get("Number", 0)))
        names = [(e.text or "").strip() for e in slots]
        if not names or any(n not in available for n in names):
            continue
        # pair fine channels with the coarse channel before them in this mode
        for i, n in enumerate(names):
            spec = available[n]
            want = spec.get("_fine")
            if want and "fineOf" not in spec:
                for j in range(i - 1, -1, -1):
                    if base_of.get(names[j]) == want or (want == "IntensityMasterDimmer"
                                                         and base_of.get(names[j]) == "IntensityDimmer"):
                        spec["fineOf"] = names[j]
                        break
        heads = []
        for h in m.findall("Head"):
            idx = sorted(int(e.text) for e in h.findall("Channel") if e.text and e.text.strip().isdigit())
            idx = [i for i in idx if i < len(names)]
            if idx:
                heads.append(idx)
        name = m.get("Name") or f"{len(names)}ch"
        taken = {md["name"] for md in modes}
        if name in taken:       # a second mode with the same name could never be picked
            name = next(f"{name} ({i})" for i in range(2, 99) if f"{name} ({i})" not in taken)
        mode = {"name": name, "channels": names}
        mode["shortName"] = mode["name"]
        if len(heads) > 1:
            mode["heads"] = heads
            for hi, h in enumerate(heads):
                for i in h:
                    available[names[i]].setdefault("pixelKey", str(hi + 1))
        modes.append(mode)
        used.update(names)
    if not modes:
        raise ValueError("no usable modes")
    for spec in available.values():
        spec.pop("_fine", None)
    available = {k: available[k] for k in order if k in used}

    phys = root.find("Physical")
    physical: Dict[str, Any] = {}
    if phys is not None:
        d = phys.find("Dimensions")
        if d is not None:
            try:
                w, h, dp = (int(float(d.get(k, 0))) for k in ("Width", "Height", "Depth"))
                if w and h and dp:
                    physical["dimensions"] = [w, h, dp]
                wt = float(d.get("Weight", 0))
                if wt:
                    physical["weight"] = wt
            except ValueError:
                pass
        t = phys.find("Technical")
        if t is not None and t.get("PowerConsumption", "0").isdigit() and int(t.get("PowerConsumption")):
            physical["power"] = int(t.get("PowerConsumption"))
        lens = phys.find("Lens")
        if lens is not None:
            try:
                deg_lo, deg_hi = float(lens.get("DegreesMin", 0)), float(lens.get("DegreesMax", 0))
                if deg_hi:
                    physical["lens"] = {"degreesMinMax": [deg_lo, deg_hi]}
            except ValueError:
                pass
        b = phys.find("Bulb")
        if b is not None and b.get("Type"):
            physical["bulb"] = {"type": b.get("Type")}
        f = phys.find("Focus")
        if f is not None:       # how far a moving head or scanner turns: aiming needs it
            focus: Dict[str, Any] = {}
            for attr, key in (("PanMax", "panMax"), ("TiltMax", "tiltMax")):
                try:
                    v = float(f.get(attr, 0))
                except ValueError:
                    continue
                if v > 0:
                    focus[key] = int(v) if v.is_integer() else v
            if focus:
                physical["focus"] = focus

    return {
        "name": model,
        "manufacturer": manufacturer,
        "categories": _TYPE_TO_CATEGORIES.get(ftype, ["Other"]),
        "physical": physical,
        "source": {"library": "qlcplus", "path": source_path, "manual": "", "product": ""},
        "availableChannels": available,
        "modes": modes,
    }
