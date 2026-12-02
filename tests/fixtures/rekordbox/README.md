# rekordbox 7.2.20.0 playback fixtures

These clips were recorded on Windows on December 2, 2026, using the two tracks
bundled with rekordbox. Each file covers at least 30 seconds. The clips retain raw
sample positions, tempos and selected master readings from the reader. Polls were
thinned to roughly 7–10 Hz, timestamps were rebased and unused decks were omitted
in some clips. Track IDs are eight hex digits derived from a hash of the analysis
path. The files contain no track names, artists, paths, audio, memory addresses
or learned offset tables. Empty legacy slots with zero BPM are treated as unloaded.

| Clip | What happened in rekordbox |
| --- | --- |
| `steady.jsonl` | Deck 1 played at its original tempo. |
| `two-decks-and-pause.jsonl` | Decks 1 and 2 played at different tempos, then deck 1 was paused. |
| `deck-4.jsonl` | Four decks were loaded and only deck 4 played. |
| `seek-resume-tempo-tail.jsonl` | Deck 1 jumped to a new position while paused, resumed at a lower synced tempo, then jumped forward while playing and reached the end. Deck 4 was synced up from 120 to 128 BPM. |
| `master-and-track-change.jsonl` | Decks 3 and 4 played loops, the master switched from deck 3 to 4, and the track on paused deck 1 was replaced. |

The bundled tracks had beat grids and no phrase markers. Simulator coverage
checks replay with phrases and an outro past the last marker.
