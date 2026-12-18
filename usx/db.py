"""SQLite schema and connection helpers."""
from __future__ import annotations

import sqlite3

SCHEMA_VERSION = '6'

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);

-- every node of the bundle: directories, archives and files (nested archives included)
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY,
  parent_id INTEGER,
  name TEXT NOT NULL,
  vpath TEXT NOT NULL,          -- display path, archives act as folders
  kind TEXT NOT NULL,           -- dir | archive | file
  enc TEXT,                     -- decompression applied to reach the content (gzip, zstd, xz, bz2)
  disk_path TEXT,               -- original file on disk (plain files of a folder bundle)
  blob TEXT,                    -- materialised content inside the cache (relative path)
  lazy_src INTEGER,             -- for compressed files decompressed on demand: 1
  size INTEGER,                 -- content size in bytes (after decompression)
  csize INTEGER,                -- stored size (compressed)
  sha1 TEXT,
  ctype TEXT,                   -- log | text | json | binary | empty | data
  fmt TEXT,                     -- main timestamp format detected
  tz TEXT,                      -- zone used for timestamps without offset
  tz_confident INTEGER,
  dup_of INTEGER,
  indexed INTEGER DEFAULT 0,
  skip_reason TEXT,
  app TEXT,                     -- system | core | ulp | uid | access | protect | device | other
  family TEXT,                  -- rotation-free name used to group files
  src INTEGER,                  -- sources.id
  archive_root INTEGER,         -- top-level device archive this file came from
  device_id INTEGER,
  nlines INTEGER,
  nrecords INTEGER,
  ts_min INTEGER, ts_max INTEGER,
  nerr INTEGER DEFAULT 0, nwarn INTEGER DEFAULT 0,
  error TEXT
);
CREATE INDEX IF NOT EXISTS files_parent ON files(parent_id);
CREATE INDEX IF NOT EXISTS files_vpath ON files(vpath);

CREATE TABLE IF NOT EXISTS sources(
  id INTEGER PRIMARY KEY,
  app TEXT, family TEXT UNIQUE, label TEXT,
  device_id INTEGER,
  nfiles INTEGER DEFAULT 0, nrecords INTEGER DEFAULT 0, nerr INTEGER DEFAULT 0, nwarn INTEGER DEFAULT 0,
  ts_min INTEGER, ts_max INTEGER
);

-- one row per log record (a timestamped line plus its continuation lines)
-- rid > 0 : (timestamp in 10us units << 15) | file key  -> rowid order == time order
-- rid < 0 : records without a timestamp
CREATE TABLE IF NOT EXISTS records(
  rid INTEGER PRIMARY KEY,
  file_id INTEGER NOT NULL,
  line INTEGER, nlines INTEGER,
  off INTEGER, len INTEGER,
  ts INTEGER,                   -- UTC milliseconds
  level INTEGER, flags INTEGER,
  src INTEGER, dev INTEGER
);

CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  body, content='', columnsize=0, tokenize='unicode61 remove_diacritics 0');

CREATE TABLE IF NOT EXISTS devices(
  id INTEGER PRIMARY KEY,
  mac TEXT UNIQUE,
  name TEXT, model TEXT, type TEXT, apps TEXT, ip TEXT, state TEXT, firmware TEXT,
  info TEXT,                    -- JSON: facets, ids, aliases, raw objects
  terms TEXT,                   -- JSON list of FTS phrases identifying the device
  mentions INTEGER DEFAULT 0, errors INTEGER DEFAULT 0, warnings INTEGER DEFAULT 0,
  first_ts INTEGER, last_ts INTEGER, last_error_ts INTEGER,
  archive_file_id INTEGER
);

CREATE TABLE IF NOT EXISTS hist(src INTEGER, level INTEGER, hour INTEGER, n INTEGER);      -- per source, hourly
CREATE TABLE IF NOT EXISTS hist_min(level INTEGER, minute INTEGER, n INTEGER);            -- all sources, per minute

CREATE TABLE IF NOT EXISTS signatures(
  id INTEGER PRIMARY KEY,
  src INTEGER, level INTEGER, inferred INTEGER,
  template TEXT, n INTEGER, first_ts INTEGER, last_ts INTEGER, sample_rid INTEGER,
  days TEXT, devices TEXT
);
"""

POST_INDEXES = """
CREATE INDEX IF NOT EXISTS rec_src ON records(src, rid);
CREATE INDEX IF NOT EXISTS rec_level ON records(level, rid) WHERE level >= 5;
CREATE INDEX IF NOT EXISTS hist_idx ON hist(hour, src, level);
CREATE INDEX IF NOT EXISTS hist_min_idx ON hist_min(minute, level);
CREATE INDEX IF NOT EXISTS sig_n ON signatures(level, n);
"""


def connect(path: str, readonly=False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f'file:{path}?mode=ro', uri=True, check_same_thread=False)
    else:
        con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA cache_size=-262144')     # 256 MB
    con.execute('PRAGMA temp_store=MEMORY')
    con.execute('PRAGMA mmap_size=1073741824')
    return con


def build_connection(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA page_size=16384')
    con.execute('PRAGMA journal_mode=OFF')
    con.execute('PRAGMA synchronous=OFF')
    con.execute('PRAGMA cache_size=-1048576')    # 1 GB while building
    con.execute('PRAGMA temp_store=MEMORY')
    con.executescript(SCHEMA)
    return con


def get_meta(con, key, default=None):
    row = con.execute('SELECT v FROM meta WHERE k=?', (key,)).fetchone()
    return row[0] if row else default


def set_meta(con, key, value):
    con.execute('INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)', (key, None if value is None else str(value)))
