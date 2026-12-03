# Agent control

How an AI agent (or any script) drives a running Beatwash. Use this, not a script that
opens the COM port or pauses the app: the app keeps sending frames, the readback shows
exactly what the rig gets, and the DJ sees on Live that an agent is in control.

Everything goes through two routes on the laptop running Beatwash
(`http://127.0.0.1:8765` by default):

- `GET /api/agent` (optionally `?fixture=par-1`): the readback.
- `POST /api/agent` with `{"do": "<command>", ...}`: one command. It answers with the
  readback taken after the change has gone out (two frames later), so read the answer
  rather than assuming.

Or use the command line, which calls the same routes:

```
python -m beatwash.agentctl status                      # add a fixture id to see just that one
python -m beatwash.agentctl --agent Claude identify par-1
python -m beatwash.agentctl set group:Bars --color "#ff0000" --dimmer 0.5
python -m beatwash.agentctl channels par-1 1=255 5=255   # 1 = the fixture's first channel
python -m beatwash.agentctl release
python -m beatwash.agentctl --json status               # the full readback as JSON
```

Commands come only from the laptop itself. A tablet or phone can read the readback and
can `release`, nothing else.

## The rule: read, act, read

1. `status` first. Check `driver`, `notes`, `killed`, `blackout`, `preview_only`,
   `master` and the output (`outputs`, `timing`) before you touch anything.
2. Send one command.
3. Check the values in the answer. If they aren't what you meant, the `notes` say why.

Never assume a value. The readback lists every fixture's channels with their DMX address,
role, value and what that value means in the fixture's profile (for example
`Strobe 0 = Open`, `Program 0 = Auto`).

## What decides the output

`driver` names what decides the lights right now, in this order:

| driver | meaning |
| --- | --- |
| `kill` | Kill is on. Every channel is 0 until someone restores it (`kill` with `"on": false`). |
| `blackout` | Live's Blackout key is on. Every channel is 0. |
| `agent` | An agent hold. Only what the agent set is lit; nothing changes on its own. |
| `live` | The live engine, from the music. Values change every frame. |
| anything else | Another source (setup wizard test, test pattern). |

`notes` lists everything else that changes the values: identify blinking from the Patch
page (2 Hz, over everything), master below 100%, brightness curves, Flash or Strobe held,
group levels, a colour override, preview only (the cable gets zeros), a missing cable,
recent errors, and program channels sitting on a value the profile calls a built-in
program (a fixture there may change on its own, which looks like flicker).

## The agent hold

`take`, `set`, `clear`, `identify` and `channels` start a hold if one isn't running:

- the music show stops driving the lights (cues, XY pad, Flash and Strobe keys included);
- every fixture the agent hasn't set is dark;
- the Patch page's identify blink is cleared;
- nothing changes until the next command.

Kill, blackout and master still sit on top. The hold lapses after 30 minutes without a
command (`"minutes": 1..240` on any command changes that), so a crashed agent can't
freeze a gig. Live shows an orange banner while it holds, with the agent's name, its
last action and a **Give the lights back to the music** key. `release` ends it.

## Commands

All take an optional `"agent": "Claude"`, the name shown on Live. Targets are
`"fixture": "par-1"`, `"fixtures": [...]` (ids or names), `"group": "Bars"` or `"all": true`.

| do | fields | what it does |
| --- | --- | --- |
| `status` | | the readback |
| `take` | `minutes` | start a hold with everything dark |
| `set` | target, `color` (`#rrggbb`, `[r,g,b]` 0..1, or white/red/green/blue/amber/black), `dimmer`, `white`, `amber`, `uv`, `pan`, `tilt` (0..1) | hold those fixtures at a steady look |
| `clear` | target | those fixtures dark again |
| `identify` | `fixture`, `blink` (default false) | that one fixture full white, steady (or one flash a second), every other light dark |
| `channels` | `fixture`, `values` `{"1": 255, "Red": 128, "5": null}` | exact channel values on one fixture; `null` hands a channel back |
| `release` | | end the hold; the music show takes over |
| `kill` | `on` | Kill on or off |
| `master` | `value` 0..1 | the master |
| `engine` | `settings` `{look, energy, speed, tap_bpm, hold, strobe, blackout, flash, fills, color, groups, flash_groups, next_scene, music, haze_level}` | change the music show, through the same checks as Live |
| `effect` | `id` of a saved effect, or `off` | run one of your effects for 30 s (send again to keep it going); not during a hold |

White on an RGBW fixture: Beatwash moves the common part of R, G and B to the white LED,
so `color: white` reads back as R, G, B 0 and W 255. Use `channels` to light the RGB
diodes directly.

## What an agent can't do

- Arm fog or lasers, turn hazers on, or drive a fog, haze or laser fixture. Those take the
  screen.
- Strobe through `channels`: a strobe channel only takes its open value, a dimmer channel
  only its dimmer range, and program, sound-mode and other unknown channels stay at their
  default. Strobing goes through the engine's limits (`engine` with `strobe`).
- Bypass Kill, blackout or master.

## Hardware test recipe

Checking a real rig one fixture at a time, steady white:

1. `status`. Check the USB-DMX output is `connected`, `killed` and `preview_only` are off,
   `master` is 1 and `timing` shows about 40 fps with `late` at 0.
2. `identify <first fixture>`. Look: only that fixture lights, steady white. Compare the
   readback with what you see; ask the person if you can't see the rig.
3. Repeat `identify` for each fixture. Each call darkens the one before.
4. For a channel map check, `take`, then `channels <fixture> 1=255 2=255` (dimmer and red),
   and so on through the colours, reading each answer.
5. If something flickers, read `notes` first (identify, program channels, curves), then
   the fixture's channel values over a few `status` calls: if the values hold still while
   the light flickers, the fixture itself is doing it (its program channel, a DMX mode on
   the fixture, or the cable). Agents can't write program channels; the hardware check
   (`check_hardware.bat --only lights`, with the app closed) finds a steady value with the
   person watching.
6. `release` when done, and say so to the person.
