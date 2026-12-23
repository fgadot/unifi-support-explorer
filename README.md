# UniFi Support Explorer

Read a UniFi OS support file **completely**, then research it **by device and by log** in your browser.

Drop in the `support-XXXX-<timestamp>.tgz` you download from a UniFi console (or the folder it extracts to). The
app opens every archive inside it, including camera and Access device support files and zips inside zips, puts
**every log line on one UTC timeline**, works out which device each line is about, and gives you full-text search
over all of it.

It runs on your own machine: pure Python standard library, no external services, no account. The web UI listens on
`127.0.0.1` only.

[![CI](https://github.com/fgadot/unifi-support-explorer/actions/workflows/ci.yml/badge.svg)](https://github.com/fgadot/unifi-support-explorer/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/fgadot/unifi-support-explorer)](https://github.com/fgadot/unifi-support-explorer/releases)

## Install

Runs on **Windows, macOS and Linux**, with or without Docker. Every push is tested end to end on all three (index a
bundle, serve it, search it, upload) with Python 3.10 – 3.14.

| | Needs | Install |
|---|---|---|
| macOS | Python 3.10+ (`brew install python`, or python.org — the macOS built-in 3.9 is too old) | one-line installer below |
| Linux | Python 3.10+ (Ubuntu 22.04+, Debian 12+ and most current distros have it) | one-line installer below |
| Windows | Python 3.10+ from python.org (tick *Add python.exe to PATH*) | `pipx install …` below, or `usx-run.cmd` from a clone |
| any | Docker | `docker run …` below |

Python 3.14 is recommended: it reads the few `.zst` rotated logs in a bundle by itself. On older Pythons those need
the `zstd` program (`brew install zstd`, `apt install zstd`); without it they are listed but not indexed.

Pick one. All of them can update themselves from this repository's releases (see [Updates](#updates)).

### macOS / Linux — one line

```bash
curl -fsSL https://raw.githubusercontent.com/fgadot/unifi-support-explorer/main/install.sh | bash
```

Needs Python 3.10+ (macOS: `brew install python`). Installs into `~/.local/share/unifi-support-explorer` and adds
the `usx` command to `~/.local/bin`. Remove with `… | bash -s -- --uninstall`; pin a version with `… | bash -s -- v1.0.0`.

### Docker (any OS, also NAS)

```bash
docker run -d --name unifi-support-explorer --restart unless-stopped \
  -p 127.0.0.1:8765:8765 \
  -v usx-cache:/cache \
  -v "$HOME/Downloads:/bundles:ro" \
  ghcr.io/fgadot/unifi-support-explorer:latest
```

Open <http://localhost:8765>. Support files in the mounted folder are listed on the **Bundles** page, or drag a
`.tgz` anywhere on the page (or use **Upload support file** in the sidebar) to upload it. A ready-made [`docker-compose.yml`](docker-compose.yml) is included:
`docker compose up -d`. Images are built for `amd64` and `arm64`. To reach the UI from other machines, publish the
port without `127.0.0.1:` and set `USX_ALLOWED_HOSTS` to the host names you will type (or `*`).

### pip / pipx (any OS, including Windows)

```bash
pipx install git+https://github.com/fgadot/unifi-support-explorer
```

On Windows: install Python from python.org, then in PowerShell `py -m pip install --user pipx`, `py -m pipx
ensurepath`, open a new window and run the line above. Then `usx C:\Users\you\Downloads\support-XXXX-….tgz`.
Updates install from the app's Updates page; restart the app afterwards.

### From a clone

```bash
git clone https://github.com/fgadot/unifi-support-explorer && cd unifi-support-explorer
./usx-run ~/Downloads/support-ABCD-1797557845000.tgz        # macOS / Linux
usx-run.cmd C:\Users\you\Downloads\support-ABCD-….tgz        # Windows (once: py -m pip install tzdata)
```

## Use

```bash
usx ~/Downloads/support-ABCD-1797557845000.tgz   # index it (first time) and open the browser
usx                                              # reopen bundles indexed before
usx list | usx index BUNDLE [--reindex] | usx serve [--port N] | usx update | usx --version
```

The first open builds a search index. A 2.5 GB console bundle (20 M records, 20 device support files) takes about
3 minutes and ~6 GB of cache; a small gateway bundle takes 20 seconds. After that it opens instantly. Indexes live
in `~/Library/Caches/unifi-support-explorer` (macOS), `~/.cache/unifi-support-explorer` (Linux),
`%LOCALAPPDATA%\unifi-support-explorer` (Windows) or `/cache` (Docker). Remove them from the **Bundles** page;
support files are never modified.

| Page | Use it to |
|---|---|
| **Overview** | Console identity and versions; RAID, disk SMART, storage, memory and CPU checks; reboot and upgrade history; activity over time; where the errors are |
| **Devices** | Every device in the bundle, merged by MAC from Protect, Access, UniFi OS discovery, ARP and the per-device support files |
| **Device page** | Timeline of every log line that mentions the device (MAC in any notation, Protect/Access IDs, IP, optionally names), merged with the device's own support file; its files, recurring errors and raw properties |
| **Log search** | Full-text search over every record on one timeline: time range, severity, source, file and device filters, a zoomable histogram, surrounding lines for any record |
| **Doors & gates** | Who was let in or refused, how (plate, card, PIN, face, app, exit button, remote) and where — with what the hubs did about it: unlock commands, gate operator / lock / AUX relay pulses, sensors, buttons, intercom calls and camera automations. Type a time to see what happened around it; click an event for its raw log lines and its whole cause → effect chain |
| **Incidents** | Say when something went wrong (and which gate or device): findings first — gates that granted entry but did not move, devices that dropped off or went silent, firmware updates, error bursts, first-seen error patterns, console restarts — then a swimlane timeline of decisions, relays, connection status and device activity. Also lists moments worth a look found automatically |
| **Insights** | Recurring errors grouped by message pattern (numbers, MACs, IPs and IDs folded together) with a 30-day trend; every crash, panic and stack dump |
| **Files** | Everything in the bundle with archives opened in place: a virtual-scrolling viewer for million-line logs, JSON tree, hex view, find-in-file, download |

Search syntax: `word other` (both), `"exact phrase"`, `disconn*` (prefix), `a OR b`, `-word` (exclude). Punctuated
terms such as `192.0.2.17`, `F0:9F:C2:A1:B2:C3` or `ubnt_avclient` match exactly, so `.17` does not match `.176`.
`fts: …` passes a raw SQLite FTS5 expression. Keys: `/` search, `j`/`k` move, `Esc` closes the context panel.

### Names in support files

UniFi masks people's names when it writes a support file (`Jord***well`). Some files in the bundle still hold them in
clear text: a user sync report, the intercom directory and the list of users who signed in to UniFi OS. The app
matches those to the people in the logs by user id, or by a masked spelling that fits exactly one person, and shows
the real name (underlined; the masked original is in the tooltip). Names that appear nowhere in clear text, often
visitors, stay masked. Turn this off with **Show real names** in the sidebar. License plates, card numbers and PIN
entries are not masked by UniFi and are always shown as logged.

## Updates

The app checks this repository's GitHub releases every 6 hours. The request carries only the app version, nothing
about you or your bundles. When a new version exists, the sidebar shows **Update vX.Y.Z**; the **Updates** page
shows the release notes and an **Install and restart** button. Turn on **Install new releases automatically** to
have it install new releases without asking. It waits until no bundle is being indexed.

| Installed with | How the update is applied |
|---|---|
| One-line installer | Downloads the release, checks its SHA-256, unpacks it next to the current version and switches over atomically (the previous version is kept) |
| Docker | The same, into the `/cache` volume, so it survives restarts; a newer image you pull still takes precedence |
| git clone | Fast-forwards to the release tag (refuses if you have local changes) |
| pip / pipx | `pip install --upgrade` from the release |

From a terminal: `usx update`. Turn checks off on the Updates page or with `USX_UPDATE_CHECK=0`.

## How it reads a bundle

* **Archives inside archives.** Camera support files (`.tar.gz`), Access device files (streamed `.zip`, and UA G3
  `.zip` files that are really gzip'd tarballs), zips inside zips, `.gz`, `.zst`, `.xz`, `.bz2`. Each is recognized
  by its content, not its extension, and opened up to 6 levels deep.
* **Formats.** ISO-8601 with any offset style (`Z`, `-05:00`, `-0500`, nginx's `…-05:00.258+`), Postgres `… UTC`,
  syslog with or without a year, `ctime`, `dmesg -T`, Android logcat and app logs, logrus, Go `2026/02/19 …`,
  JSON lines (`@timestamp`, `time`, `timestamp`, `date_time`, epoch numbers), glog, epoch-prefixed metrics. ANSI
  colours and NUL padding (ring-buffer logs) are stripped; invalid UTF-8 is shown rather than dropped.
* **Severity** comes from what the program wrote (`- error:`, `INFO`, `E/`, `<D>`, `P3`, `user.err`,
  `"level":"warn"`, Postgres `WARNING:` …). When a program wrote no level, it is guessed from keywords and shown with
  an outlined badge.
* **Time zones.** Everything is stored in UTC and shown in the console's zone, UTC or your computer's zone. Lines
  written without an offset are read as UTC or console-local, decided per device archive and format: whichever
  reading puts the newest line just before the capture time wins (Access hubs and G3 readers log in UTC; cameras and
  the Android-based readers log local time). Missing years are inferred from the capture date. Lines dated more than
  3 years before the capture (device clock not set) are kept and marked *clock not set*.
* **Multi-line records.** Stack traces and wrapped payloads stay with the line that carries their timestamp.
* **Duplicates** (the same log shipped twice, a camera's local-time copy of `syslog_utc.txt`) are indexed once.
  Memory snapshots, packet captures, images, profiler dumps and binaries are browsable but not indexed.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `USX_CACHE` | per-OS cache folder | where indexes, uploads and settings go |
| `USX_HOST` / `USX_PORT` | `127.0.0.1` / `8765` | listen address and port |
| `USX_ALLOWED_HOSTS` | — | extra host names allowed in the browser (comma list, or `*`) |
| `USX_BUNDLE_DIRS` | `~/Downloads:~/Desktop` | folders scanned for support files on the Bundles page |
| `USX_UPDATE_CHECK` | `1` | `0` turns update checks off |

## Develop

```bash
python3 -m unittest discover -s tests     # 51 tests, no dependencies
python3 tests/smoke_e2e.py                # end to end: index, serve, search, upload
./usx-run serve                           # run from the checkout
```

```
usx/
  catalog.py   walk folders and archives, decompress, classify, de-duplicate, decide time zones
  formats.py   timestamp / level parsing, signatures, time-zone logic
  parser.py    turns one file into records (runs in parallel processes)
  devices.py   device registry
  indexer.py   builds the SQLite index (FTS5 full-text + per-record metadata)
  store.py     queries used by the API
  server.py    local HTTP server + JSON API
  access.py    doors & gates events: access decisions, hub I/O, calls, automations, cause -> effect links
  names.py     real names the bundle still holds in clear text, matched to masked ones
  updater.py   checks GitHub releases and installs new versions
  static/      the single-page UI (no dependencies)
```

Record ids encode the timestamp, so full-text results come back already in time order and paging stays instant
even when a query matches millions of lines.

**Releasing:** bump `__version__` in `usx/__init__.py`, add a section to `CHANGELOG.md`, then
`git tag vX.Y.Z && git push --tags`. GitHub Actions tests the code, publishes the release (tarball + checksum,
wheel, sdist) and pushes the Docker image to `ghcr.io/fgadot/unifi-support-explorer`. Installed copies pick it up
on their next check.

## License

MIT
