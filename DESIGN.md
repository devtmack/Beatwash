# Beatwash design system

Beatwash looks like **QLC+ 5**, the open-source lighting console. Every page (Live, Stage,
Patch, Effects, the setup wizard, `/cues`, `/outputs`, `/midi`, `/venues`, `/console` and
the pairing page) is built **only** from `web/tokens.css`: its `--bw-*` tokens and `.bw-*`
component classes. If you need something that isn't here, find the QLC+ widget that does
the same job, add it to `tokens.css` and this file first with the value read from QLC+,
then use it. Never invent a colour, gradient, glow, shadow, radius or one-off button.

The mockup Tyler approved, with every widget beside the QLC+ screen it copies, is the
reference for review: https://claude.ai/artifact/XoWYLPnYZXjpP1ZeptZzga

## Source

[QLC+](https://github.com/mcallegari/qlcplus) 5 (Apache-2.0, Massimo Callegari). Values are
read from its QML: `qmlui/qml/UISettings.qml` (colours, sizes, fonts) and the widget files
(`MenuBarEntry`, `IconButton`, `GenericButton`, `CustomTextEdit`, `CustomComboBox`,
`CustomCheckBox`, `SectionBox`, `QLCPlusFader`, and the Virtual Console's `VCButtonItem`,
`VCFrameItem`, `VCSliderItem`, `VCLabelItem`). QLC+ sizes in millimetres; at 96 dpi
1 mm = 3.7795 px, which is where values like 37.8 px come from.

**Values and unchanged icons only.** No QLC+ code or QML is copied. The icons in
`web/icons/qlc/` are QLC+'s own SVGs, unchanged, under Apache-2.0 (`LICENSE.txt` and
`NOTICE.txt` beside them). The few control glyphs QLC+ 5 draws with Font Awesome Free
(check, combo chevron, section caret, the stop octagon) come from Font Awesome Free 7,
CC BY 4.0 (`web/icons/fa/`). The face is Roboto Condensed, as QLC+ 5 sets, SIL OFL 1.1
(`web/fonts/`). Beatwash keeps its own name and logo and isn't part of or endorsed by
QLC+.

## Principles

1. **A console, not a web page.** Dark greys from #161616 to #8F8F8F, white text, one
   blue (#0978FF) for checked, focused and selected. The page is the Virtual Console page
   (#333).
2. **Two kinds of button.** Show controls (looks, energy, speed, tap, flash, strobe,
   blackout, fog, lasers) are VC buttons: a #585858 to #444 face with a 3 px inner ring.
   Everything else (save, add, cancel, settings) is a GenericButton: flat #555 with a 2 px
   #232323 edge that goes blue on hover.
3. **State on the ring.** A VC button shows its state on its inner ring, never by filling
   the face: #A0A0A0 at rest, #00FF00 on, orange armed, red danger. GenericButtons,
   check boxes, list rows and tabs use the blue fill.
4. **Frames and section headers.** Live groups controls in VC frames (2 px #6F6F6F edge,
   a caption on a #666 to #000 strip; a **solo frame** has a red edge and caption, and
   holds buttons of which only one is on). Editors (Patch, Effects, Stage's side panel,
   the setup wizard, Cues) put content under #31456B section headers.
5. **One typeface.** Roboto Condensed, regular and bold, in sentence case. No caps.
6. **QLC+ sizes.** Toolbars and icon buttons 37.8 px, rows and fields 26.46 px, VC buttons
   64.26 px. Kill is 44 px so it stays easy to hit on a touch screen.

## Tokens

The QLC+ palette, named as in `UISettings.qml`:

| Token | Value | Use |
| --- | --- | --- |
| `--bw-bg-stronger` | #161616 | The 3D stage and XY pad field, the DMX preview |
| `--bw-bg-strong` | #232323 | Inset areas: lists, the deck, tables, banners |
| `--bw-bg-medium` | #333333 | The VC page, frames, labels, dialogs |
| `--bw-bg-control` | #555555 | Text fields, combos, GenericButtons |
| `--bw-bg-light` | #6F6F6F | Widget edges, icon buttons, hairlines |
| `--bw-bg-lighter` | #8F8F8F | Split handles, "already patched" channels |
| `--bw-fg-main`, `--bw-fg-medium`, `--bw-fg-light` | #FFF, #888, #AAA | Text, beat lamps at rest, captions |
| `--bw-section`, `--bw-section-div` | #31456B, #22304A | Section headers and their underline |
| `--bw-highlight`, `--bw-highlight-pressed` | #0978FF, #044089 | Checked, focused, selected; pressed GenericButton |
| `--bw-hover` | #B6B6B6 | Icon button hover |
| `--bw-selection` | #FFFF00 | Selected fixture (stage, channel map) |
| `--bw-tb-top`, `--bw-tb-end` | #222, #111 | The app bar gradient |
| `--bw-tb-hover-top`, `--bw-tb-hover-end` | #444, #171717 | Menu entry hover and current |
| `--bw-tb-sel`, `--bw-tb-sel-sub` | #12B4FF, #FFFF00 | Current view underline; sub toolbar underline |
| `--bw-vc-face`, `--bw-vc-face-hi` | #444, #585858 | VC button face |
| `--bw-vc-edge`, `--bw-vc-ring` | #6F6F6F, #A0A0A0 | Frame and slider edge; VC button ring at rest |
| `--bw-vc-on`, `--bw-vc-monitor`, `--bw-vc-flash` | #00FF00, #FFA500, #FF0000 | Ring on, armed, danger |
| `--bw-frame-head-*`, `--bw-solo-head-*` | #666 to #000; #BC0A0A to #370303 | Frame and solo frame captions |
| `--bw-fader-fill`, `--bw-fader-empty`, `--bw-fader-edge` | #38B0FF, #BDBEBF, #5C5C5C | Fader track and handle edge |
| `--bw-fader-handle`, `--bw-gm-handle` (and `-on`) | grey or red, black centre line | Fader handle; grand master; pressed |
| `--bw-fixture-odd`, `--bw-fixture-even` | #414B41, #42444B | Fixture rows (Simple Desk) |

Role tokens keep Beatwash's older names and point at the palette, so a page asks for a
role, not a grey: `--bw-body` (#333 page), `--bw-screen` (#232323 inset), `--bw-bar`
(section header), `--bw-key` (VC face), `--bw-key-lo` (#555 controls), `--bw-text`,
`--bw-dim` (#AAA), `--bw-faint` (#6F6F6F hairlines), and the state colours `--bw-blue`
(#0978FF), `--bw-green` (#00FF00), `--bw-orange` (#FFA500), `--bw-red` (#FF0000),
`--bw-gold` (#FFFF00, the master source). The deck's phrase timeline uses
`--bw-wave-blue` (#38B0FF) for builds and `--bw-wave-orange` for drops. The `--bw-cue-*`
swatches are data (a look's colours), not chrome.

Sizes: `--bw-icon` 37.8, `--bw-icon-md` 30.24, `--bw-row` 26.46, `--bw-item-md` 56.69,
`--bw-vc-btn` (= `--bw-key-h`) 64.26 px; `--bw-radius` 3 px; `--bw-stripe` 2.65 px.
Type (`--bw-fs-*`): body 17, caption 13.23, menu 11.9 bold, key and sub 10.2, title 22,
value 34, big 56. Spacing `--bw-1`..`--bw-6`: 2, 5, 8, 12, 18.9 px. Glyphs
(`--bw-glyph-chevron`, `-check`, `-caret`, `-stop`) are the Font Awesome icons inlined, so
the pairing page draws them before a device is paired.

## Components

| Class | QLC+ widget | States |
| --- | --- | --- |
| `.bw-menubar` + `.bw-menu` (icon `img` and `span` label) | MainView toolbar, MenuBarEntry | hover and current (`aria-current="page"`, `.is-on`): lighter gradient; current adds a #12B4FF underline |
| `.bw-appbar` with `.bw-brand`, `.bw-tabs`, `.bw-status`, `.bw-stopall` | The app bar every page shares, sticky | Stop All killed (`.on` or `.is-danger`): red, flashing (`.is-blink` or `.on`) |
| `.bw-toolbar` | Sub toolbar (VC pages, Simple Desk) | current page: yellow underline |
| `.bw-iconbtn` | IconButton | hover #B6B6B6, pressed #044089, `.is-on` blue |
| `.bw-key` | VCButton | ring: rest grey; on (`.is-on`, `aria-pressed`, `aria-current`, `aria-checked`, `.is-live`, `:active`) lime; `.is-armed` orange; `.is-danger` red; `.is-blink` flashes; `.is-select` blue face; `:disabled` under a black veil |
| `.bw-key.act-flash`, `.act-blackout`, `.kill` | VCButton action icons | QLC+'s flash, blackout and stop-all icon at the top right |
| `.bw-key.lo` (`.small`) | GenericButton | hover blue, pressed #044089, on blue |
| `.bw-pad` + `.bar` | VCButton holding a look or group | name top-left, colour bar along the bottom; on: lime ring |
| `.bw-frame` (`.solo`) + `.bw-frame-head` | VCFrame, VCSoloFrame | |
| `.bw-panel` (+ `h3`) | VCFrame used as a panel | |
| `.bw-titlebar`, `.bw-section`, `.bw-more` (`<details>`) | SectionBox | `.bw-more` closed: caret points right |
| `.bw-caption`, `.bw-bracket` | Caption; caption with a hairline after it | |
| `.bw-readout` (`.big`, `.panel`) | VCLabel | `.panel` is the bordered label box |
| `.bw-vlabel` | VCLabel | |
| `.bw-pill` (`.red`, `.orange`, `.green`) | Badge | |
| `.bw-tag` (`.red`, `.orange`) | Outlined tag | |
| `.bw-list`, `.bw-table` | ListView, Simple Desk rows | selected row blue; fixture rows alternate |
| `.bw-input`, `.bw-select` (and bare fields inside `.bw`) | CustomTextEdit, CustomComboBox | focus: blue edge |
| `.bw-check` (and bare check boxes inside `.bw`) | CustomCheckBox | ticked: lime check |
| `.bw-fader` (and bare range inputs inside `.bw`) | CustomSlider | blue fill to the value |
| `.bw-fader.v` (`.gm`) inside `.bw-vslider` | QLCPlusFader in a VCSlider | grey handle, red when held; `.gm` red grand-master handle |
| `.bw-meter` (`.orange`, `.red`, `.green`) | Level bar | |
| `.bw-banner` (`.red`, `.green`, `.blue`; orange by default) | Message box | 2 px coloured edge |
| `.bw-modal` (+ `h3`) | Popup dialog | section header title |
| `.bw-fixture` (`.bar`) + `.lamp` | 2D view fixture | |
| `.bw-strip` (`.even`, `.is-override`) | Simple Desk channel strip | |

`web/widgets.js` keeps each range input's fill (`--p`) in step with its value, since CSS
can't read it. Every page loads it in the head, before its own scripts.

## Rules of use

- The current view is the menu entry with `aria-current="page"`. Selected look, energy
  and speed: the VC button's ring goes lime. Looks, energy and speed sit in solo frames.
- Arming fog or lasers, MIDI learn waiting: `.is-armed` (orange ring). Fog firing: lime.
- Blackout on: red ring. Kill engaged: the app bar's Stop All goes red and flashes, plus a
  red banner where the page has one.
- Flash and strobe while held: lime ring.
- Master is a vertical grand-master fader (`.bw-fader.v.gm`) in its own frame.
- A newer Beatwash: `.bw-banner.green` under the Live alert, with a confirmation before it
  stops a live show. An agent holding the lights (`/api/agent`): an orange `.bw-banner`.
- Disabled means "not available now", never "off": an off toggle is a button at rest.
- Anything a typical DJ won't touch during setup or a set goes behind a `.bw-more`. Kill,
  blackout, master, and fog and laser arming always stay in view.
- Write copy in sentence case. Nothing is set in capitals by CSS.

## Where Beatwash has no QLC+ equivalent

These use the nearest QLC+ pattern:

- **Kill** is QLC+'s Stop All: the red octagon in the app bar, on every page.
- **Tap tempo** is a VC button with the flash icon (QLC+'s own tap is part of its speed
  dial).
- **Laser confirmation** is a popup dialog.
- **The deck** (track, phrase timeline, beat, drop countdown) is a VC frame of labels with
  QLC+'s beat indicator lamps; the timeline colours come from the fader blue and the
  monitor orange.
- **The 3D stage** draws on black like QLC+'s 3D view, with the view buttons on a sub
  toolbar and the fixture's settings under section headers; the picked fixture is marked
  in QLC+'s selection yellow.
- **The setup wizard** is laid out as a QLC+ dialog: a section header, the steps, the body,
  then GenericButtons.
- **Alerts** are message boxes: `.bw-banner` with a coloured edge.
