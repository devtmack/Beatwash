# SPDX-License-Identifier: GPL-3.0-or-later
"""Every page loads cleanly, its key controls work, and Kill works from every one of them."""

from __future__ import annotations

import pytest

# page name -> (path, a selector that only shows once the page has drawn from live state)
PAGES = {
    "live": ("/#live", "#looks [data-look]"),
    "stage": ("/#stage", "#v-stage canvas"),
    "patch": ("/#patch", "#patchrows tr"),
    "effects": ("/#effects", "#fxlib > *"),
    "editor": ("/#effects", "#myfx .fxe-top button"),
    "setup": ("/#setup", "#v-setup button"),
    "venues": ("/venues", "#v-new-name"),
    "cues": ("/cues", "#c-pbs > *"),
    "midi": ("/midi", "#midi-preset option"),
    "outputs": ("/outputs", "#show-universes option"),
    "console": ("/console", "#looks [data-look]"),
}

# page name -> its Kill key, and whether Esc kills there too (the iPad console is touch only)
KILL = {
    "live": ("#kill", True), "stage": ("#kill", True), "patch": ("#kill", True),
    "effects": ("#kill", True), "editor": ("#kill", True), "setup": ("#kill", True),
    "venues": ("#v-kill", True), "cues": ("#c-kill", True), "midi": ("#midi-kill", True),
    "outputs": ("#output-kill", True), "console": ("#kill", False),
}


def wait_for(page, selector: str, timeout: int = 5000):
    """Wait until ``selector`` matches. Polls on a timer, not on animation frames: the 3D stage
    keeps headless Chromium's software GL busy, so Playwright's frame-based waits can starve."""
    page.wait_for_function("s => !!document.querySelector(s)", arg=selector, polling=100, timeout=timeout)


def open_page(page, sim, name: str):
    path, ready = PAGES[name]
    if name == "setup":
        sim.call("POST", "/api/setup", {"action": "restart"})
    page.goto(sim.base + path)
    # The 3D stage draws through headless Chromium's software GL, which can take well over
    # 10 s for its first frame on a busy CI runner; every other page is ready in a second.
    wait_for(page, ready, timeout=30_000 if name == "stage" else 10_000)
    page.wait_for_timeout(500)          # let the first WebSocket frames land


@pytest.mark.parametrize("name", list(PAGES))
def test_page_loads_without_errors(page, sim, name):
    open_page(page, sim, name)
    page.wait_for_timeout(1000)
    assert page.errors == [], page.errors
    width = page.evaluate("document.documentElement.scrollWidth")
    assert width <= 1440, f"{name} scrolls sideways ({width}px)"


@pytest.mark.parametrize("name", list(KILL))
def test_kill_key_kills_from_every_page(page, sim, name):
    open_page(page, sim, name)
    key, _ = KILL[name]
    page.click(key)
    sim.wait(lambda: sim.state()["killed"], what=f"Kill from {name}")
    assert sim.dark_frame(), f"frames not all zero after Kill on {name}"
    assert page.errors == [], page.errors


@pytest.mark.parametrize("size", [(1440, 900), (820, 1180), (390, 844)])
def test_kill_bar_is_slim_but_easy_to_hit(page, sim, size):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    open_page(page, sim, "live")
    bar = page.eval_on_selector("#killbar", "e => e.getBoundingClientRect().height")
    key = page.eval_on_selector("#kill", "e => e.getBoundingClientRect().height")
    assert key >= 44, f"Kill key too small to hit ({key}px)"
    assert bar <= 56, f"Kill bar eats the screen ({bar}px)"


@pytest.mark.parametrize("name", [n for n, (_, esc) in KILL.items() if esc])
def test_escape_kills_from_every_page(page, sim, name):
    open_page(page, sim, name)
    page.locator("body").click(position={"x": 2, "y": 2})     # focus the page, not a field
    page.keyboard.press("Escape")
    sim.wait(lambda: sim.state()["killed"], what=f"Esc on {name}")
    assert sim.dark_frame()


def test_kill_shows_on_screen(page, sim):
    open_page(page, sim, "live")
    page.click("#kill")
    wait_for(page, "#kill.on")
    assert page.get_attribute("#kill", "aria-pressed") == "true"
    page.click("#kill")                  # the main page's Kill toggles back
    sim.wait(lambda: not sim.state()["killed"], what="restore from Live")


def test_console_kill_needs_a_hold_to_restore(page, sim):
    open_page(page, sim, "console")
    page.click("#kill")
    wait_for(page, "#killbanner:not([hidden])")
    page.click("#kill")                  # a tap doesn't bring the lights back
    page.wait_for_timeout(500)
    assert sim.state()["killed"] is True


# ------------------------------------------------------------------ key controls

def look(sim) -> str:
    return sim.state()["engine"]["settings"]["look"]


def test_live_look_and_blackout(page, sim):
    open_page(page, sim, "live")
    pads = page.locator("#looks [data-look]")
    want = pads.nth(1).get_attribute("data-look")
    pads.nth(1).click()
    sim.wait(lambda: look(sim) == want, what="look change from Live")
    page.click("#black")
    sim.wait(lambda: sim.state()["engine"]["settings"]["blackout"], what="blackout on")
    page.click("#black")
    sim.wait(lambda: not sim.state()["engine"]["settings"]["blackout"], what="blackout off")


def test_tabs_switch_views(page, sim):
    open_page(page, sim, "live")
    for view in ("stage", "patch", "effects", "live"):
        # A plain DOM click: Playwright's click waits for animation frames, which the stage starves.
        page.evaluate("s => document.querySelector(s).click()", f'.tabs a[data-view="{view}"]')
        # Leaving the stage waits for its current frame, which software GL can make slow.
        wait_for(page, f"#v-{view}:not([hidden])", timeout=20_000)
        assert page.get_attribute(f'.tabs a[data-view="{view}"]', "aria-current") == "page"


def test_patch_lists_the_rig(page, sim):
    open_page(page, sim, "patch")
    assert page.locator("#patchrows tr").count() == len(sim.state()["show"]["fixtures"])


def test_effect_editor_saves_an_effect(page, sim):
    open_page(page, sim, "editor")
    before = len(sim.call("GET", "/api/my-effects")["effects"])
    page.locator("#myfx .fxe-top button", has_text="New effect").click()
    page.locator("#fxe-edit button", has_text="Save").first.click()
    sim.wait(lambda: len(sim.call("GET", "/api/my-effects")["effects"]) == before + 1, what="effect saved")


def test_setup_wizard_moves_and_skips(page, sim):
    open_page(page, sim, "setup")
    page.locator("#v-setup button", has_text="Skip setup").first.click()
    wait_for(page, "#v-live:not([hidden])")


def test_venue_saves(page, sim):
    open_page(page, sim, "venues")
    page.fill("#v-new-name", "E2E club")
    page.press("#v-new-name", "Enter")
    sim.wait(lambda: any(v["name"] == "E2E club" for v in sim.call("GET", "/api/venues")["venues"]),
             what="venue saved")


def test_cue_records(page, sim):
    open_page(page, sim, "cues")
    page.fill("#c-new-name", "E2E cue")
    page.press("#c-new-name", "Enter")
    sim.wait(lambda: any(c["name"] == "E2E cue" for c in sim.call("GET", "/api/cues")["cues"]),
             what="cue recorded")


def test_midi_lists_presets(page, sim):
    open_page(page, sim, "midi")
    assert page.locator("#midi-preset option").count() >= 1


def test_outputs_lists_universes(page, sim):
    open_page(page, sim, "outputs")
    assert page.locator("#show-universes option").count() >= 1


def test_console_look(page, sim):
    open_page(page, sim, "console")
    pads = page.locator("#looks [data-look]")
    want = pads.nth(2).get_attribute("data-look")
    pads.nth(2).click()
    sim.wait(lambda: look(sim) == want, what="look change from the console")


def test_pair_a_device_by_pin(page, sim):
    """The Live page's Pair a device shows a PIN; typing it on /pair pairs and opens the console."""
    open_page(page, sim, "live")
    r = sim.call("POST", "/api/remote/pairing", {"on": True})
    if not r.get("pairing"):
        sim.call("POST", "/api/remote/pairing", {"on": False})
        pytest.skip("this machine has no network address to pair over")
    pin = r["pairing"]["pin"]
    page.goto(sim.base + "/pair")
    page.fill("#pin", pin)
    page.click("#f button")
    page.wait_for_url("**/console", timeout=10_000)
    devices = sim.call("GET", "/api/remote")["devices"]
    assert len(devices) == 1 and sim.call("GET", "/api/remote")["pairing"] is None
    sim.call("POST", "/api/remote/revoke", {"id": devices[0]["id"]})
    assert page.errors == [], page.errors


def fake_updates(page, sent: list):
    """Pretend GitHub has a newer Windows build and the lights are live. The simulator never
    asks GitHub itself, and this keeps the test from closing the shared app."""
    import json
    info = {"current": "0.2.0", "check_on_launch": True, "enabled_here": True, "state": "ready", "error": "",
            "progress": 0, "available": True, "version": "9.9.0", "can_install": True, "lights_live": True,
            "download_url": "https://github.com/devtmack/Beatwash/releases/latest"}

    def handle(route):
        body = route.request.post_data_json if route.request.method == "POST" else None
        if body is not None:
            sent.append((route.request.url.rsplit("/api/", 1)[1], body))
        reply = dict(info)
        if route.request.url.endswith("/install"):
            reply["needs_confirm"] = body.get("confirm") is not True
        route.fulfill(status=200, content_type="application/json", body=json.dumps(reply))
    page.route("**/api/updates**", handle)


def test_update_notice_asks_before_stopping_a_live_show(page, sim):
    sent = []
    fake_updates(page, sent)
    open_page(page, sim, "live")
    wait_for(page, "#update:not([hidden])")
    assert page.text_content("#update-t") == "Beatwash 9.9.0 available"
    assert page.is_checked("#updatecheck")
    page.click("#update-go")
    wait_for(page, "#update-confirm:not([hidden])")
    assert sent == [("updates/install", {"confirm": False})]
    page.click("#update-no")                       # keep the show running: nothing more is sent
    assert page.is_hidden("#update-confirm") and len(sent) == 1
    page.click("#update-go")
    wait_for(page, "#update-confirm:not([hidden])")
    page.click("#update-yes")
    page.wait_for_timeout(500)
    assert sent[-1] == ("updates/install", {"confirm": True})
    page.click("#update-later")
    assert page.is_hidden("#update")
    assert not page.errors


def test_stage_draws_a_gigbar_and_nudges_with_keys(page, sim):
    """A GigBAR gets its own multi-part model (its name shows when picked), and the arrow keys
    nudge the picked fixture 10 cm and save it."""
    added = sim.call("POST", "/api/fixtures", {"catalog": "beatwash:chauvet-dj/gigbar-move-plus-ils", "name": "E2E GigBAR"})
    fid = added["added"][0]
    try:
        open_page(page, sim, "stage")
        page.evaluate("""() => [...document.querySelectorAll('.s3-rig button')]
            .find(b => b.querySelector('b').textContent === 'E2E GigBAR').click()""")
        wait_for(page, ".s3-ih h3")
        assert "GigBAR Move+ ILS" in page.text_content(".s3-ih .bw-caption")
        x0 = next(f for f in sim.state()["show"]["fixtures"] if f["id"] == fid)["x"]
        page.keyboard.press("ArrowRight")
        width = sim.state()["show"]["stage"]["width"]
        sim.wait(lambda: abs(next(f for f in sim.state()["show"]["fixtures"] if f["id"] == fid)["x"] - (x0 + 0.1 / width)) < 1e-3,
                 what="nudged fixture saved")
        assert page.errors == [], page.errors
    finally:
        sim.call("DELETE", f"/api/fixtures/{fid}")


def test_stage_points_a_moving_head_and_saves_a_position(page, sim):
    """A moving head's Point at panel: pick the DJ, add a sweep to the dance floor, save it
    as a position. Each step saves to the show."""
    added = sim.call("POST", "/api/fixtures", {"catalog": "ofl:5star-systems/spica-250m", "name": "E2E Head"})
    fid = added["added"][0]
    head = lambda: next(f for f in sim.state()["show"]["fixtures"] if f["id"] == fid)  # noqa: E731
    try:
        open_page(page, sim, "stage")
        page.evaluate("""() => [...document.querySelectorAll('.s3-rig button')]
            .find(b => b.querySelector('b').textContent === 'E2E Head').click()""")
        wait_for(page, "select[aria-label='Point it at']")
        page.select_option("select[aria-label='Point it at']", "p:DJ")
        sim.wait(lambda: head()["point_at"] == "DJ", what="pointed at the DJ")
        wait_for(page, "select[aria-label='Sweep to']")
        page.select_option("select[aria-label='Sweep to']", "p:Dance floor")
        sim.wait(lambda: head()["point_at"] == {"a": "dj", "b": "floor"}, what="sweep saved")
        page.fill("input[aria-label='Position name']", "E2E sweep")
        page.click("text=Save position")
        sim.wait(lambda: head()["point_at"] == "E2E sweep" and
                 any(p["name"] == "E2E sweep" for p in sim.state()["show"]["positions"]), what="position saved")
        assert page.errors == [], page.errors
    finally:
        sim.call("DELETE", f"/api/fixtures/{fid}")
        st = sim.state()["show"]
        sim.call("PUT", "/api/patch", {"name": st["name"], "fixtures": st["fixtures"], "positions": []})


def test_rekordbox_notice_remains_visible_when_enabled(page, sim):
    import sys

    if sys.platform == "darwin":
        pytest.skip("the desktop reader is unavailable on macOS")

    sim.call("POST", "/api/rekordbox", {"enabled": False})
    try:
        open_page(page, sim, "live")
        page.locator("#livemore > summary").click()
        notice = page.locator("#rbnote")
        expected = sim.call("GET", "/api/rekordbox")["notice"]
        assert notice.is_visible() and notice.inner_text() == expected

        page.locator("#rbon").check()
        sim.wait(lambda: sim.call("GET", "/api/rekordbox")["enabled"], what="rekordbox enabled")
        open_page(page, sim, "live")
        if not notice.is_visible():
            page.locator("#livemore > summary").click()
        assert notice.is_visible() and notice.inner_text() == expected
    finally:
        sim.call("POST", "/api/rekordbox", {"enabled": False})


# ------------------------------------------------------------------ energy, speed and tap tempo

def settings(sim) -> dict:
    return sim.state()["engine"]["settings"]


FAKE_CLOCK = "window.__t = 0; performance.now = function () { return window.__t; };"


def tap_at(page, gaps_ms, tap_sel="#tap"):
    """Tap with exact gaps between taps, on a clock the page can't drift."""
    page.evaluate("window.__t = 100000")
    for gap in [0] + list(gaps_ms):
        page.evaluate("g => { window.__t += g; }", gap)
        page.click(tap_sel)
        page.wait_for_timeout(60)


@pytest.mark.parametrize("name,sel,pressed", [
    ("live", "#energy button", lambda b: b.get_attribute("aria-pressed") == "true"),
    ("console", "#energy button", lambda b: "is-on" in (b.get_attribute("class") or "")),
])
def test_energy_buttons_agree_with_the_engine(page, sim, name, sel, pressed):
    open_page(page, sim, name)
    for mode in ("chill", "groove", "peak", "auto", "chill"):
        page.click(f'#energy [data-energy="{mode}"]')
        sim.wait(lambda mode=mode: settings(sim)["energy"] == mode, what=f"engine energy {mode}")
        page.wait_for_timeout(300)
        on = [b.get_attribute("data-energy") for b in page.query_selector_all(sel) if pressed(b)]
        assert on == [mode], on
    sim.call("POST", "/api/engine", {"energy": "auto"})


@pytest.mark.parametrize("name,tap,clear", [("live", "#tap", "#tapclear"), ("console", "#tap", "#tapclear")])
def test_tap_tempo_is_steady_and_resets(page, sim, name, tap, clear):
    page.add_init_script(FAKE_CLOCK)
    open_page(page, sim, name)
    sim.call("POST", "/api/engine", {"tap_bpm": 0})
    page.wait_for_timeout(400)
    tap_at(page, [500] * 4)
    sim.wait(lambda: settings(sim)["tap_bpm"] == 120.0, what="120 BPM from even taps")
    page.wait_for_timeout(300)
    assert "120" in page.inner_text(tap)
    # one stray double tap in the middle doesn't drag the tempo
    page.evaluate("window.__t += 500")
    page.click(tap)
    page.evaluate("window.__t += 60")
    page.click(tap)
    page.evaluate("window.__t += 500")
    page.click(tap)
    page.wait_for_timeout(400)
    assert settings(sim)["tap_bpm"] == 120.0
    # after a pause the next taps start a new count; one tap alone changes nothing
    page.evaluate("window.__t += 3000")
    page.click(tap)
    page.wait_for_timeout(300)
    assert settings(sim)["tap_bpm"] == 120.0
    page.evaluate("window.__t += 600")
    page.click(tap)
    sim.wait(lambda: settings(sim)["tap_bpm"] == 100.0, what="new tempo after a pause")
    page.click(clear)
    sim.wait(lambda: settings(sim)["tap_bpm"] == 0, what="back to the music's tempo")
    page.wait_for_timeout(300)
    assert page.inner_text(tap).strip().lower() == "tap"
    assert page.is_disabled(clear)


def test_tap_tempo_folds_slow_and_fast_taps_into_range(page, sim):
    page.add_init_script(FAKE_CLOCK)
    open_page(page, sim, "live")
    tap_at(page, [1100] * 3)                 # 54.5 BPM: taps on every other beat
    sim.wait(lambda: settings(sim)["tap_bpm"] == 109.1, what="slow taps doubled")
    page.click("#tapclear")
    tap_at(page, [200] * 4)                  # 300 BPM: double time
    sim.wait(lambda: settings(sim)["tap_bpm"] == 150.0, what="fast taps halved")
    page.click("#tapclear")
    sim.wait(lambda: settings(sim)["tap_bpm"] == 0, what="cleared")
