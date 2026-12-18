# Changelog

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
