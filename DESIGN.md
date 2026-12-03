# Beatwash design system

Every page (Live, Patch, Effects, `/console`, and the 3D stage's chrome) is built
**only** from `web/tokens.css`: its `--bw-*` tokens and `.bw-*` component classes. If you
need something that isn't here, add it to `tokens.css` and this file first, matched to a
freedj-3000 reference, then use it. Never invent a colour, gradient, glow, shadow,
radius or one-off button.

The live specimen, with every element in every state beside the freedj screen it was
measured from, is the reference for review:
https://claude.ai/artifact/JjS4QSVp5N1wXPXfYbeyYD

## Source

[audiodestrukt/freedj-3000](https://github.com/audiodestrukt/freedj-3000) (GPL-2.0).
Values were measured from its **own touch skin**: the palette in
`crates/app/src/screen.rs`, its key drawing (`fn key`), and the App Store screenshots in
`ios/appstore/screenshots/`. Its CDJ-3000 replica (`cdj3000.rs`, `cdjface.rs`) was used
only for the hot-cue pad shape, the "red legend at rest" kill idiom (SLIP), deck-screen
waveform colours and the modal. No freedj code is copied, and Beatwash never uses
Pioneer names, logos or the CDJ's screen layout.

## Principles

1. **Two surfaces.** The page is the unit's body (`--bw-body` #2b2e33). Everything you
   operate sits on the black screen (`--bw-screen` #030406), in `.bw-screen` blocks.
2. **Keys are solid.** A key is a filled face with 2 px corners: no borders (except the
   secondary and input hairline), no gradients, no shadows, no glow.
3. **Lit means filled.** State shows by filling the whole face with a lamp colour.
   Saturated colour means state and nothing else.
4. **One typeface.** Ubuntu Light (300), as egui draws freedj, in caps for legends and
   captions, and as large light numerals for readouts.
5. **4 px grid.** Keys in a row sit 4 px apart. Touch targets are at least 44 px; keys
   are 56 px tall by default.

## Tokens

| Token | Value | Use |
| --- | --- | --- |
| `--bw-body` | #2b2e33 | Page background (the unit's body) |
| `--bw-screen` | #030406 | The black screen behind controls, lists, the deck |
| `--bw-bar` | #1a273d | Title bars on the screen |
| `--bw-key` | #3a4658 | Key and pad face |
| `--bw-key-lo` | #2a3340 | Panels, secondary keys, inputs, disabled keys |
| `--bw-key-hi` | #55647a | Face while pressed |
| `--bw-select` | #d8dce2 | Selected key of a mode pair (dark legend), fader cap |
| `--bw-text` | #f6f7f8 | Legends, values; selected list row |
| `--bw-dim` | #9aa3ae | Captions, secondary text |
| `--bw-faint` | #4a525c | Hairlines, bracket ticks, secondary key edge |
| `--bw-blue` | #2f7fe0 | On, selected, current view |
| `--bw-orange` | #f08a1e | Armed (fog, lasers, MIDI learn), warnings, "drop in" |
| `--bw-red` | #e02a2a | Danger: blackout on, kill, errors, overlaps |
| `--bw-green` | #3cc850 | Live, connected, firing, active-item stripe |
| `--bw-gold` | #f0b020 | The master source only |
| `--bw-popup`, `-edge`, `-text` | #1a1a1a, #aaaaaa, #c8c8c8 | Modals |
| `--bw-wave-blue`, `--bw-wave-orange` | #41a6f5, #ff7300 | Phrase timeline: builds, drops |

Type scale (`--bw-fs-*`): caption and sub 11, body 15, key 18, title 24, value 34, big
56. Spacing: `--bw-1`..`--bw-6` = 4, 8, 12, 16, 24. Radius `--bw-radius` = 2 px. Key height
`--bw-key-h` = 56 px. Stripe `--bw-stripe` = 5 px.

## Components

| Class | What | States |
| --- | --- | --- |
| `.bw-key` | Every button, tab and toggle | default; pressed (`:active`/`.is-down`); on (`.is-on`, `aria-pressed`, `aria-current`, `aria-checked`) = blue; `.is-armed` = orange; `.is-danger` = red; `.is-live` = green; `.is-select` = light face, dark legend; `.is-blink` flashes; `:disabled`/`.is-off` = dim face, dim legend |
| `.bw-key small` | Second legend line, drawn "– SUB" | |
| `.bw-key.lo` | Secondary action (Cancel, Clear all) | dim face, hairline edge |
| `.bw-key.small` | 44 px key for dense rows | |
| `.bw-key.kill` | Kill | rest: dim face, red legend; engaged: `.is-danger.is-blink` |
| `.bw-key.side.is-active` | Source picker | green stripe down the left edge |
| `.bw-pad` + `.bar` | Looks, groups | name top-left, colour bar along the bottom; on = blue face |
| `.bw-pill` (`.red`, `.orange`, `.blue`, `.green`) | Small solid tag (Hard, Fill, MT) | |
| `.bw-tag` (`.red`, `.orange`) | Outlined tag on the screen | |
| `.bw-titlebar` | Panel title on the screen | |
| `.bw-caption`, `.bw-bracket` | Caption; caption with bracket ticks over a key group | |
| `.bw-readout` (`.big`, `.panel`) | Caption + light numeral; `.dec` for the small decimal | |
| `.bw-panel` (+ `h3` in blue) | Info panel | |
| `.bw-list`, `.bw-table` | Rows on the screen | `.is-sel` / `aria-selected` = white row, dark text; `.is-bad` = red text |
| `.bw-input`, `.bw-select` | Text, number and select fields | focus = 2 px blue inner edge |
| `.bw-fader` | Range input: dark slot, light cap with a centre line | |
| `.bw-meter` (`.orange`, `.red`, `.green`) + `<i style="width:…">` | Level, budget, cooldown | |
| `.bw-banner` (`.red`, `.green`; orange by default) | Alerts | stripe on the left |
| `.bw-modal` | Confirmations (laser arming) | |
| `.bw-more` (`<details>` + `<summary>`) | "More" or "Advanced": settings a DJ rarely touches, closed by default | closed: blue ▸ and a body-size label in caps; open: ▾ |
| `.bw-fixture` (`.bar`) + `.lamp` | Fixture on the stage view | |

## Rules of use

- Current view tab, selected look, selected energy and speed: `.is-on` (blue).
- Arming fog or lasers, MIDI learn waiting: `.is-armed` (orange). Fog firing: `.is-live`.
- Blackout on: `.is-danger`. Kill engaged: `.kill.is-danger.is-blink`, plus a red banner.
- Flash and strobe while held: `.is-on`.
- A newer Beatwash: `.bw-banner.green` under the Live alert, with a `.confirm` before it stops a live show.
- An agent holding the lights (`/api/agent`): `.bw-banner` (orange) under the Live alert, saying who and what it last did, with a key to give the lights back.
- Disabled means "not available now", never "off": an off toggle is a default key.
- Anything a typical DJ won't touch during setup or a set goes behind a `.bw-more`. Kill, blackout, master, and fog and laser arming always stay in view.
- Copy on keys is short and in caps via CSS; write it in sentence case in the HTML.
