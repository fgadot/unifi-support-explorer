# Changelog

## [1.1.0] - 2026-12-22

- **Doors & gates** page: every UniFi Access decision (granted / denied, person, method, credential, door, reader or
  camera, policy, denial reason) on one timeline with what the hubs did about it — unlock commands, gate operator,
  lock and AUX relay pulses with their length, door / gate position sensors, exit buttons, emergency inputs,
  intercom calls (answered / missed / rejected) and camera automations (line crossing, plate of interest → unlock,
  webhooks, horn sounds). Effects are linked to the decision, call or button press that caused them.
- "What happened at" box: type a time and a window to see everything around it, in order.
- Hub ports are named after their doors and gates (read from the hubs' own configuration), and gate operator relays
  show their configured action (full_open, full_close…).
- Raw log panel in the event details: the event's own line with more context on demand, or the raw records of the
  whole cause → effect chain.
- Real names: UniFi masks names in support files, but some files keep them in clear text (user sync report,
  intercom directory, logged-in users). They are matched by user id — or by a masked spelling that fits exactly one
  person — and shown in Doors & gates, log lines, the context panel and the file viewer (sidebar switch to turn off).
- Log search, Doors & gates and device timelines scroll as one page with the search bar pinned, so results get the
  whole screen; totals and charts can be hidden.
- Upload: a sidebar button and drag-and-drop anywhere; also accepts .tar.zst, .tar.xz and .tar.bz2; files that are
  not archives are rejected, and a busy indexer is reported before the upload starts.
- New "Door & gate events" tab on hub, reader, intercom and camera pages.
- Windows: the time zone database (tzdata) is installed with the app, a missing one is reported instead of silently
  reading local times as UTC, text files are read as UTF-8, open databases are closed before an index is rebuilt or
  removed, updates ask for a restart instead of restarting in place, and `usx-run.cmd` launches a clone.
- CI runs the unit tests and an end-to-end test (index, serve, search, upload) on Linux, macOS and Windows.

## [1.0.3] - 2026-12-18

- The Updates page shows "up to date" straight after an update restart (the last check result is remembered).

## [1.0.2] - 2026-12-18

- Launchers (installer, `usx-run`, Docker) now always run their own copy of the app: starting `usx` from a folder
  that contains another `usx` package (such as a clone of this repository) no longer runs that copy instead.

## [1.0.1] - 2026-12-18

- Update checks now work on Pythons that ship without root certificates (the python.org builds for macOS):
  when the default trust store cannot verify GitHub, the operating system's CA bundle is used instead.
  Certificates are always verified.

## [1.0.0] - 2026-12-18

First public release.

- Reads a UniFi OS support file completely, from a folder or straight from the `.tgz`: nested camera and Access
  device archives, zips inside zips, gzip / zstd / xz / bz2, NUL-padded ring-buffer logs.
- Understands about fifteen timestamp formats and normalises everything to UTC; decides per device whether lines
  without an offset were written in UTC or local time; infers missing years; flags unset device clocks.
- Device registry merged from Protect, Access, UniFi OS discovery, ARP and per-device support files, with a timeline
  of every log line that mentions each device.
- Full-text log search over all records with time / severity / source / file / device filters, histogram zoom and
  surrounding context.
- Insights: recurring error patterns with trends, crash and panic dumps.
- File browser with a virtual-scrolling viewer, JSON tree, hex view and find-in-file.
- Install with a one-line script, pip / pipx, or Docker; checks GitHub for new releases and can install them by
  itself.
