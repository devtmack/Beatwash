# Modifications to python-prodj-link

This directory vendors [flesniak/python-prodj-link](https://github.com/flesniak/python-prodj-link)
(Apache License 2.0), base commit `62c84ba`.

As required by Apache-2.0 §4(b), the changes made to the original files are listed here.

| File | Change | Why |
| --- | --- | --- |
| `prodj/network/nfsclient.py` | Use `asyncio.SelectorEventLoop()` instead of `new_event_loop()` | Windows' default ProactorEventLoop has no `add_reader`, so the NFS client could not start at all. |
| `prodj/network/nfsclient.py` | Bind the RPC socket to `prodj.keepalive_ip` rather than `0.0.0.0` | The PC has several interfaces; NFS transfers must leave via the one the players are on. |
| `prodj/core/clientlist.py` | Key clients by `(ip, player_number)` instead of `ip` alone | An XDJ-XZ announces three device numbers (deck 1, deck 2, mixer 33) from a single IP; keyed by IP only, its decks overwrote each other. |
| `prodj/data/pdbprovider.py` | Module-level `PDB_DOWNLOAD_DIR`, `os.makedirs` before writing | Lets the host app keep `export.pdb` downloads out of the working directory. |
| `prodj/data/pdbprovider.py` | Guard `get_db()` with a lock; don't cache a failed download | Concurrent deck loads raced on the same `export.pdb`, and a transient NFS timeout was cached permanently as "unavailable". |
| `prodj/network/nfsdownload.py` | Overwrite an existing destination instead of raising `FileExistsError` | Stale or partial downloads from an interrupted run made every later fetch fail. |

The upstream code is otherwise unchanged. Its `LICENSE` is kept alongside this file.

## Further changes in Beatwash

Beatwash vendors foursight's copy above (only `core`, `data`, `network` and `pdblib`; the
GUI, MIDI and curses front ends are left out) and changes:

| File | Change | Why |
| --- | --- | --- |
| `prodj/network/ip.py` | Use `psutil` instead of `netifaces` to list interfaces | `netifaces` has no wheels for current Python on Windows and needs a C compiler to install. |

The reply to the XDJ's `rekordbox_hello` pings is added from outside the library, in
`beatwash/xdj/link.py`, without changing these files.
