# Security

Beatwash runs a web server on your laptop so tablets and phones on the same network can
control the lights. Paired devices only; see "Remote access" in AGENTS.md for how pairing,
tokens and the lock work.

## Reporting a problem

Please report security problems privately through GitHub: on the repository's
**Security** tab, choose **Report a vulnerability**. Don't open a public issue for them.
Include what an attacker could do and how to reproduce it. You'll get a reply within a
week.

Things that count: controlling lights or arming fog or lasers without pairing, getting
around Kill or the strobe limits, reading or writing files outside Beatwash's data
folder, and anything that runs code on the laptop.

## Supported versions

Only the latest release gets fixes. Beatwash updates by installing the newer release over
the old one.

## Running it safely

- Use a private network for the laptop and tablets (a travel router works well), not open
  venue Wi-Fi.
- `--host 127.0.0.1` keeps the control page to the laptop only.
- Revoke devices you no longer use, and turn on **Lock remote control** during a show if
  tablets only need to watch.
