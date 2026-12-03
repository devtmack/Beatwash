# Hardware bring-up

One page for the first night with a USB-DMX cable (an FTDI-based "Open DMX" cable such as
the DSD Tech SHRS09B), the lights and a Pro DJ Link player such as the XDJ-XZ. Run **Beatwash hardware check** from the Start menu (or `check_hardware.bat`).
It walks these steps in this order, asks yes/no questions while you look at the lights,
prints this table filled in at the end, and saves it all to `hardware-check.txt` in the
Beatwash data folder. Attach that file to a bug report if something fails.

## Before you start

- Close Beatwash, QLC+ and any other lighting program. Only one program can hold the cable.
- Plug the cable straight into the laptop (no hub for the first run) and the DMX chain into
  the first light. Put a terminator on the last light if you have one.
- Have the fixture list handy: the check prints each light's address and mode first.
- XDJ-XZ: network cable from its LINK port to the laptop (or the same switch), powered on,
  a track analysed in rekordbox with phrase analysis on, on a USB stick in the XDJ.
- Answer **s** to skip any step you can't do tonight. A skipped step shows SKIP, not FAIL.

## Steps

| # | Step | Pass when | Result |
|---|------|-----------|--------|
| 1 | Cable seen (FTDI USB id) | A port shows `FTDI FT232R (0403:6001)` | |
| 2 | Driver and COM port | The cable opens and sends DMX | |
| 3 | DMX timing (rate, jitter, break, MAB) | 30 to 44 frames a second, no late frames, break 92 us or more, MAB 12 us or more | |
| 4 | Each light at its address | Each light comes on red by itself, left to right | |
| 5 | Colours, strobe, dimmer, dark | Every colour right, steady at strobe 0, smooth fade, fully dark | |
| 6 | Recovers after a replug | Lights come back blue within 15 s of plugging the cable back in | |
| 7 | 10-minute soak, no dropped frames | No late frames and the cable never drops | |
| 8 | XDJ-XZ link | The XDJ-XZ is found, its playing deck and phrases are read | |
| 9 | Firewall lets the XDJ-XZ in | Its packets reach Beatwash | |
| 10 | Sound input | The laptop's input hears a beat | |

## When a step fails

The check prints a **Next:** line under a failure. The usual ones:

- **Cable not seen at all:** another USB port, then another cable or adapter.
- **Seen on USB but no COM port:** the FTDI driver is missing. Windows Update usually offers
  it; otherwise install FTDI's VCP driver, then unplug and replug.
- **Port held by another program:** close QLC+ or Beatwash and run the check again.
- **Wrong COM port:** run it again without `--port`, or with the port it names.
- **Timing:** the numbers are measured on the laptop. If the lights flicker but the timing
  passes, try another USB port, then note it in the report.
- **Lights flicker or change on their own at steady white:** the check then tries values on
  each fixture type's program channel (the SHEHDS PAR's channel 9 is printed as "0-250 Auto
  Mode", with no "off" value) and asks when it holds still. The report names the value; it
  goes in that profile as the channel's `defaultValue`.
- **A light at the wrong place or colour:** check its address and channel mode against the
  printed list, then note what you saw. Wrong channel maps are fixed in the profiles.
- **XDJ-XZ not heard:** check the cable and that Windows Firewall allows Python on private
  networks (Windows asks the first time; answer Allow).

Run one part again with `check_hardware.bat --only cable`, `--only lights`, `--only soak`,
`--only xdj` or `--only audio`. `--soak-minutes 2` shortens the soak.
