#!/usr/bin/env python3
"""
ZWO ASIAir 585MC Air -> Mac Import Script  —  v2 "Backup-First"
==============================================================================
Spec: ASIAir_Import_V2_Spec.md rev 5 (2026-07-25).

Core change from v1: import state lives in a central local ledger
(~/Library/Application Support/ASIAir Import/), independent of where imported
files are later archived. The camera's 256 GB is Brett's backup of record —
this script NEVER offers to delete from the camera.

Modes:
  (default)              interactive import of all new targets
  --targets NAME ...     import only these targets (camera folder names)
  --pick                 session picker dialog, then import ticked targets
  --menu                 Report / Verify / Never-Import / Dry Run menu
  --scan-only            watcher support: 3 plain lines (count/summary/storage)
  --report               safe-to-clear / backup status report
  --reconcile            one-time upgrade of baseline/merged entries
  --verify [--deep]      re-verify un-archived imports
  --baseline             mark everything on camera as imported (no copying)
  --unbaseline NAME      undo baseline for one target
  --restore-ledger       restore local state from the iCloud mirror
  --skip-target NAME / --unskip-target NAME
  --explain-cal          calibration candidate table
  --loose-cal            v1-style calibration matching for this run
  --no-checksum          size-only verification at import
  --dry-run --verbose --all

Runs on macOS and Windows 11 from this one file — same version, same
capabilities (see PARITY.md). Requires: Python 3.9+ and astropy.
==============================================================================
"""

import argparse
import contextlib
import errno
import io
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import queue
import threading
import unicodedata
import uuid
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone

# One version for every platform (1.5.0: the Windows 11 edition joins the Mac).
VERSION = "1.11.6"
IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
PLATFORM = "windows" if IS_WINDOWS else ("mac" if IS_MAC else "linux")

# ── Lazy astropy ─────────────────────────────────────────────────────────────
_fits = None
_fits_error = None          # why astropy would not load, once it has failed (1.5.4)
_fits_how = []              # ...and the lines that put it right

class FitsUnavailable(SystemExit):
    """astropy would not load, so this job stops (1.5.4). It is a SystemExit
    on purpose: every header read sits in an `except Exception` guard, and a
    guard that swallowed this would carry on without FITS headers (a Seestar
    named from its folder names alone). So it stops the job the way
    sys.exit(1) always did: the CLI exits 1, and the panel catches it by name
    and fails only that one job. `.why` is the real error, on one line;
    `.how` the lines that put it right (the install check shows both)."""

    def __init__(self, why, how=()):
        super().__init__(1)
        self.why = why
        self.how = list(how)

def _fits_why(e):
    """The one line that says why astropy won't load. numpy's own failure to
    load (on Windows, the usual "DLL load failed") wraps the real error in a
    page of advice that opens "IMPORTANT: PLEASE READ THIS…" and ends
    "Original error was: …", raised `from` the real error. So: the innermost
    cause, its "Original error was:" line if it has one, else its first line."""
    for _ in range(10):                  # a chain of causes (never a loop)
        if e.__cause__ is None:
            break
        e = e.__cause__
    lines = [ln.strip() for ln in str(e).splitlines() if ln.strip()]
    orig = [ln.split(":", 1)[1].strip() for ln in lines if ln.startswith("Original error was:")]
    line = next((x for x in orig if x), None) or (lines[0] if lines else "(no message)")
    return f"{type(e).__name__}: {line}"

def _fits_repair(e):
    """What puts astropy right, as the lines to show: the pip command for
    the Python that is running (install if it's missing, reinstall if it's
    there but broken), or in the app, reinstalling the app."""
    if getattr(sys, "frozen", False):
        # the app's executable is the app, not a Python, and pip can't
        # repair what is built into it
        return ["The FITS header reader built into this app is missing or damaged: "
                "reinstall FITs Importer App."]
    missing = isinstance(e, ModuleNotFoundError) and e.name == "astropy"
    fix = "astropy" if missing else "--upgrade --force-reinstall astropy"
    # the interpreter that is actually running (the old hint named Apple's
    # python even when python.org's was in use)
    exe = sys.executable
    if IS_WINDOWS:
        # the panel and the watcher run under pythonw.exe, which shows no
        # pip output: python.exe beside it. Terminal opens PowerShell, which
        # runs a quoted path only after & ("Unexpected token '-m'" without)
        if exe.lower().endswith("pythonw.exe"):
            exe = exe[:-len("pythonw.exe")] + "python.exe"
        return [("To install" if missing else "To repair")
                + " it, run this in Terminal (PowerShell):",
                f'  & "{exe}" -m pip install --user {fix}']
    return ["To install it, run:" if missing else "To repair it, run:",
            f"  {exe} -m pip install {fix}"
            + (" --break-system-packages" if exe.startswith("/usr/bin/") else "")]

def get_fits():
    global _fits, _fits_error, _fits_how
    if _fits is not None:
        return _fits
    if _fits_error is None:
        try:
            from astropy.io import fits as _f
            _fits = _f
            return _fits
        except Exception as e:           # not only ImportError: any failure to load
            _fits_error, _fits_how = _fits_why(e), _fits_repair(e)
            # Say why, once per process: the panel's later jobs fail with
            # the same reason and add no more red lines. It isn't tried
            # again until a restart: a half-loaded astropy can't be trusted.
            what = "this app" if getattr(sys, "frozen", False) else "this Python"
            error(f"astropy could not be loaded by {what} ({sys.executable}):")
            error(f"  {_fits_error}")
            for ln in _fits_how:
                error(ln)
    raise FitsUnavailable(_fits_error, _fits_how)


# ═══════════════════════════════════════════════════════════════════════════
# CONFIG (env-overridable so the test harness can redirect everything)
# ═══════════════════════════════════════════════════════════════════════════

# Test mode (1.5.2). ASTRO_TEST_ROOT=<folder> marks a test run, and the engine
# then fails closed: every default is re-rooted under that folder (with a fake
# home, so every "~" lands there too), any configured path outside it stops
# the run before anything is read or written (exit 3, "TEST MODE: ..."),
# cameras are only ever ASTRO_DRIVE_ROOTS entries (never /Volumes or real
# drive letters), and every OS side effect (dialogs, notifications, Finder
# labels, ejects, mounts, "open", PowerShell) is recorded in
# <root>/os-calls.jsonl instead of performed. Unset, nothing changes.
# Why: the 1.5.1 suites, run on the real Mac, shipped fake frames into the
# real archive and moved a real iCloud folder (25 Sep 2026).

def _test_refuse(msg):
    print(f"TEST MODE: {msg}", file=sys.stderr)
    sys.exit(3)

def _within(path, root):
    """Is `path` the folder `root` or inside it? Both resolved (links, 8.3
    names; case-insensitive on Windows); another drive is outside."""
    p = os.path.normcase(os.path.realpath(path))
    r = os.path.normcase(os.path.realpath(root))
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:
        return False

TEST_ROOT = os.environ.get("ASTRO_TEST_ROOT")
if TEST_ROOT is None:
    TEST_ROOT = ""
else:
    if not TEST_ROOT or not os.path.isdir(TEST_ROOT):
        _test_refuse(f"ASTRO_TEST_ROOT is not an existing folder: '{TEST_ROOT}'")
    TEST_ROOT = os.path.realpath(TEST_ROOT)
    # a fake home inside the root (child processes inherit it)
    _home = os.path.join(TEST_ROOT, "home")
    for _k, _v in (("HOME", _home), ("USERPROFILE", _home),
                   ("LOCALAPPDATA", os.path.join(_home, "AppData", "Local")),
                   ("APPDATA", os.path.join(_home, "AppData", "Roaming"))):
        if not (os.environ.get(_k) and _within(os.environ[_k], TEST_ROOT)):
            os.environ[_k] = _v
    for _k in ("OneDrive", "HOMEDRIVE", "HOMEPATH"):
        os.environ.pop(_k, None)          # so ntpath.expanduser uses USERPROFILE
    os.makedirs(os.path.expanduser("~"), exist_ok=True)

def _test_record(kind, **info):
    """Test mode: note an OS side effect in <root>/os-calls.jsonl instead of
    performing it. Never raises."""
    if not TEST_ROOT:
        return
    try:
        rec = {"kind": kind, "at": datetime.now().isoformat(timespec="seconds"), **info}
        with open(os.path.join(TEST_ROOT, "os-calls.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        pass

def _confine(path, what):
    """Test mode: stop before `what` touches `path` outside the root — for
    paths that come from the ledger or the camera, not from config."""
    if TEST_ROOT and not _within(path, TEST_ROOT):
        _test_refuse(f"{what} would touch {path}, outside the test root {TEST_ROOT}")

def _test_root_guard():
    """Test mode: every configured path must lie inside the root, or the run
    stops here, before anything is read or written. Called once, after the
    last path constant below."""
    if not TEST_ROOT:
        return
    paths = [("ASIAIR_CONFIG", _CONFIG_PATH), ("ASIAIR_VOLUME", ASIAIR_VOLUME),
             ("ASIAIR_DEST", DEST_DIR), ("ASIAIR_CAL_LIBRARY", LIBRARY_DIR),
             ("ASIAIR_STATE", STATE_DIR), ("ASIAIR_MIRROR", MIRROR_DIR),
             ("ASTRO_ARCHIVE_MOUNT", ARCHIVE_MOUNT),
             ("ASTRO_SHIP_LOG", os.path.join(ARCHIVE_MOUNT, "_verify", SHIP_FOLDER, SHIP_LOG_NAME)),
             ("SEESTAR_DEST_S30", SEESTAR_DEST_S30), ("SEESTAR_DEST_S50", SEESTAR_DEST_S50),
             ("SEESTAR_DEST_S30_ORIG", SEESTAR_DEST_S30_ORIG),
             ("SEESTAR_DEST_S50PRO", SEESTAR_DEST_S50PRO),
             ("SEESTAR_DEST_S50PRO_STARFRONT", SEESTAR_DEST_S50PRO_STARFRONT),
             ("ASIAIR_EQUIPMENT", EQUIPMENT_JSON), ("ASIAIR_RECEIPTS", RECEIPT_BASE),
             ("ASIAIR_LEGACY_NAMES", LEGACY_CUSTOM_NAMES),
             ("ASTRO_SIRIL_EXE", SIRIL_EXE), ("ASTRO_OBSERVATORY_DATASET", OBSERVATORY_DATASET),
             ("ASTRO_CONTRACT_DIR", CONTRACT_DIR), ("ASTRO_FINALS_DIR", FINALS_DIR),
             ("ASTRO_OBSERVATORY_TEMPLATE", OBSERVATORY_TEMPLATE), ("ASTRO_PHONE_DIR", PHONE_DIR),
             ("STARFRONT_SHARE", STARFRONT_SHARE), ("STARFRONT_ROOF_SHARE", STARFRONT_ROOF_SHARE),
             ("STARFRONT_ROOF_FILE", STARFRONT_ROOF_FILE)]
    paths += [("SEESTAR_VOLUME", v) for v in SEESTAR_VOLUMES]
    paths += [("ASTRO_DRIVE_ROOTS", r)
              for r in (os.environ.get("ASTRO_DRIVE_ROOTS") or "").split(os.pathsep)]
    paths += [(k, os.environ.get(k)) for k in ("ASTRO_WATCH_LOG", "ASTRO_WATCH_STATE")]
    for var, p in paths:
        if p and not _within(p, TEST_ROOT):
            _test_refuse(f"{var} is outside the test root {TEST_ROOT}: {p}")

# Precedence: environment variable > config.json > generic default.
# config.json lives next to the ledger (~/Library/Application Support/
# Astro Import/config.json) and lets any user relocate destinations without
# touching this script — see config.example.json in the repo.
# Per-platform homes for state (the ledger) — the only default that differs
# by OS besides where cameras and the archive appear (PARITY.md).
if IS_WINDOWS:
    _DEF_STATE = os.path.join(os.environ.get("LOCALAPPDATA")
                              or os.path.expanduser("~/AppData/Local"), "Astro Import")
else:
    _DEF_STATE = "~/Library/Application Support/Astro Import"
_CONFIG_PATH = os.path.expanduser(os.environ.get(
    "ASIAIR_CONFIG", os.path.join(_DEF_STATE, "config.json")))
if TEST_ROOT and _CONFIG_PATH and not _within(_CONFIG_PATH, TEST_ROOT):
    _test_refuse(f"ASIAIR_CONFIG is outside the test root {TEST_ROOT}: {_CONFIG_PATH}")
try:
    # utf-8-sig: Notepad on Windows writes a byte-order mark (1.7.0)
    with open(_CONFIG_PATH, encoding="utf-8-sig") as _cf:
        _CONFIG = json.load(_cf)
    if not isinstance(_CONFIG, dict):
        _CONFIG = {}
except (OSError, ValueError):
    _CONFIG = {}

def _env_path(var, default):
    value = os.environ.get(var) or _CONFIG.get(var)
    if not value and TEST_ROOT and not _within(os.path.expanduser(default), TEST_ROOT):
        value = os.path.join(TEST_ROOT, "unset", var)   # never a real default
    return os.path.expanduser(value or default)

# On Windows cameras arrive as drive letters, found by what is ON them
# (Autorun\ = ASIAir, MyWorks\ = Seestar) — see refresh_camera_volumes().
ASIAIR_VOLUME_FIXED = bool(os.environ.get("ASIAIR_VOLUME") or _CONFIG.get("ASIAIR_VOLUME"))
ASIAIR_VOLUME = _env_path("ASIAIR_VOLUME", "/Volumes/ASIAIR" if not IS_WINDOWS
                          else os.path.join(_DEF_STATE, "no ASIAir drive connected"))
DEST_DIR      = _env_path("ASIAIR_DEST", "~/Documents/Astro/ZWO ASI AIR")
LIBRARY_DIR   = _env_path("ASIAIR_CAL_LIBRARY", "~/Documents/Astro/ASIAir Calibration Library")
STATE_DIR     = _env_path("ASIAIR_STATE", _DEF_STATE)
MIRROR_DIR    = _env_path("ASIAIR_MIRROR", "~/Documents/Astro/Import Status")
# 1.7.6: the phone's copy of the Observatory record. On the Mac the AstroLog
# iOS app's iCloud container shows up under Mobile Documents; the importer
# writes observatory.json there and iCloud carries it to the phone. Nothing
# else is ever written there. The PC has no iCloud Drive: empty, no copy.
_DEF_PHONE = "~/Library/Mobile Documents/iCloud~Brettjo~Astrolog/Documents"
PHONE_DIR = (_env_path("ASTRO_PHONE_DIR", _DEF_PHONE)
             if (IS_MAC or os.environ.get("ASTRO_PHONE_DIR") or _CONFIG.get("ASTRO_PHONE_DIR")) else "")
# The archive on the PC, as mounted on this Mac (SMB share). --ship files
# verified frames there; the PC's sweep verifies them independently.
# On Windows the archive is a local folder (the PC IS the archive machine:
# E: is the archive, C: the processing workbench — Brett, 24 Sep 2026).
ARCHIVE_MOUNT = _env_path("ASTRO_ARCHIVE_MOUNT", "E:\\Astro Image Data" if IS_WINDOWS
                          else "/Volumes/AstroImageData")
ARCHIVE_LABEL = os.environ.get("ASTRO_ARCHIVE_LABEL") or _CONFIG.get("ASTRO_ARCHIVE_LABEL") \
    or (ARCHIVE_MOUNT if TEST_ROOT else "E:\\Astro Image Data")
# smb:// URL of the share; when set, --ship asks Finder to mount it on demand
# (the keychain supplies the password after the first "remember" connection),
# so no permanent connection is needed.
ARCHIVE_URL = os.environ.get("ASTRO_ARCHIVE_URL") or _CONFIG.get("ASTRO_ARCHIVE_URL") or ""
# Each machine writes its OWN ship log; the PC's sweep reads every
# shipped*.jsonl. No file on the archive is ever appended to by two machines.
SHIP_LOG_NAME = os.environ.get("ASTRO_SHIP_LOG") or _CONFIG.get("ASTRO_SHIP_LOG") \
    or ("shipped-pc.jsonl" if IS_WINDOWS else "shipped.jsonl")
if not TEST_ROOT and not re.fullmatch(r"shipped[a-z0-9._-]*\.jsonl", str(SHIP_LOG_NAME)):
    SHIP_LOG_NAME = "shipped-pc.jsonl" if IS_WINDOWS else "shipped.jsonl"   # never a path (test mode refuses it instead)
# ...kept in this machine's own folder under _verify\ (1.7.0, decision D7):
# "mac" for the Mac, "pc" for the archive PC. The share user may change files
# only there and in _verify\lock\; everything the PC writes lives in pc\.
SHIP_FOLDER = os.environ.get("ASTRO_SHIP_FOLDER") or _CONFIG.get("ASTRO_SHIP_FOLDER") \
    or ("pc" if IS_WINDOWS else "mac")
if not re.fullmatch(r"[a-z0-9-]{1,32}", SHIP_FOLDER) or SHIP_FOLDER == "lock":
    SHIP_FOLDER = "pc" if IS_WINDOWS else "mac"      # a typo never sends rows elsewhere
# ...and, beside the ship log, a copy of this machine's ledger left by each ship
# (1.7.0): the other computer's --projects reads it, so the PC's nightly list
# carries the Mac's sessions without anyone copying a file.
LEDGER_SNAPSHOT_NAME = "ledger-snapshot.json"
# This computer's short name and display name for the Sync view (1.7.0, spec
# section 2): `ASTRO_MACHINE_ID` is a slug such as "mac" or "chillblast"
MACHINE_SLUG_RE = re.compile(r"^[a-z0-9-]{1,32}$")

# ── Seestar (S30 Pro / S50) ─────────────────────────────────────────────────
SEESTAR_VOLUME_ENV = os.environ.get("SEESTAR_VOLUME") or _CONFIG.get("SEESTAR_VOLUME")
SEESTAR_VOLUMES = ([SEESTAR_VOLUME_ENV] if SEESTAR_VOLUME_ENV
                   else ([] if IS_WINDOWS or TEST_ROOT
                         else ["/Volumes/Seestar", "/Volumes/SEESTAR"]))
SEESTAR_DEST_S30 = _env_path("SEESTAR_DEST_S30", "~/Documents/Astro/Seestar S30 Pro")
SEESTAR_DEST_S50 = _env_path("SEESTAR_DEST_S50", "~/Documents/Astro/Seestar S50")
# The ORIGINAL (non-Pro) S30 gets its own tree — two different optical
# systems must never interleave in one folder (Brett's second Seestar, 2026-08-18)
SEESTAR_DEST_S30_ORIG = _env_path("SEESTAR_DEST_S30_ORIG",
                                  "~/Documents/Astro/Seestar S30")
# The S50 Pro (dual-camera 4K, 2026-09) likewise gets its own tree —
# "S50" and "S50 Pro" are different optical systems and never interleave
SEESTAR_DEST_S50PRO = _env_path("SEESTAR_DEST_S50PRO",
                                "~/Documents/Astro/Seestar S50 Pro")
# The S50 Pro hosted at Starfront (Texas) is another unit of the same model:
# its pulled frames get a tree of their own, so its Day folders and the home
# S50 Pro's never share a folder or a numbering (Starfront phase 2). By
# default it sits beside the home S50 Pro's tree, wherever that is: with the
# stock settings that is ~/Documents/Astro/Seestar S50 Pro (Starfront), and a
# workbench moved in config.json takes this tree with it.
SEESTAR_DEST_S50PRO_STARFRONT = _env_path("SEESTAR_DEST_S50PRO_STARFRONT",
                                          os.path.join(os.path.dirname(SEESTAR_DEST_S50PRO.rstrip("\\/")) or "~/Documents/Astro",
                                                       "Seestar S50 Pro (Starfront)"))
# ═══════════════════════════════════════════════════════════════════════════
# PLATFORM LAYER — everything that differs between macOS and Windows lives
# here, so the rest of the engine is one codebase (PARITY.md). 1.5.0.
# ═══════════════════════════════════════════════════════════════════════════

def _prefix(p):
    """A directory path with exactly one trailing separator — safe for
    startswith() containment checks even on a drive root ("F:\\")."""
    return p if p.endswith(("/", "\\")) else p + os.sep

def _win_long(path):
    """Windows: a path longer than about 240 characters can only be opened
    with the \\\\?\\ prefix (MAX_PATH; a deep archive folder plus a long
    frame name gets there). Elsewhere, and for short paths, the path as given
    (1.7.1 review)."""
    if not IS_WINDOWS or not isinstance(path, str) or len(path) <= 240 \
            or path.startswith("\\\\?\\"):
        return path
    p = os.path.abspath(path)
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p

def _rel(path, root):
    """Camera-relative path as the ledger stores it: always "/"-separated,
    so a Mac ledger and a Windows ledger describe a card the same way."""
    return os.path.relpath(path, root).replace("\\", "/")

_WIN_ERRMODE_SET = False

def _drive_roots():
    """Candidate camera drives: ASTRO_DRIVE_ROOTS (tests, or to pin drives
    by hand), else on Windows every removable or fixed drive letter except
    the system drive. Empty elsewhere (the Mac uses /Volumes) and in test
    mode (never a real drive letter)."""
    env = os.environ.get("ASTRO_DRIVE_ROOTS")
    if env is not None:
        return [p for p in env.split(os.pathsep) if p]
    if not IS_WINDOWS or TEST_ROOT:
        return []
    global _WIN_ERRMODE_SET
    roots = []
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        if not _WIN_ERRMODE_SET:
            # never let an empty card reader pop "Insert a disk" dialogs
            # (OR into the existing mode rather than replacing it)
            old = k32.SetErrorMode(0x0001 | 0x8000)
            k32.SetErrorMode(old | 0x0001 | 0x8000)
            _WIN_ERRMODE_SET = True
        mask = k32.GetLogicalDrives()
        system = (os.environ.get("SystemDrive") or "C:").upper().rstrip("\\")
        # drives that hold this tool's own folders (the archive on E:, the
        # workbench, the ledger) are never cameras, whatever is on them
        ours = {os.path.splitdrive(os.path.abspath(p))[0].upper()
                for p in (ARCHIVE_MOUNT, DEST_DIR, STATE_DIR, MIRROR_DIR, LIBRARY_DIR)
                if p}
        exclude = {x.strip().upper().rstrip("\\").rstrip(":")[:1] + ":" for x in
                   str(os.environ.get("ASTRO_DRIVE_EXCLUDE") or _CONFIG.get("ASTRO_DRIVE_EXCLUDE") or "")
                   .replace(";", ",").split(",") if x.strip()}
        for i in range(26):
            if not mask & (1 << i):
                continue
            letter = chr(65 + i) + ":"
            if letter.upper() == system or letter.upper() in exclude:
                continue        # never a camera: the system drive, or one named in ASTRO_DRIVE_EXCLUDE (1.7.1)
            root = letter + "\\"
            kind = k32.GetDriveTypeW(ctypes.c_wchar_p(root))
            if kind == 2:                                    # removable: a camera or card
                roots.append(root)
            elif kind == 3 and letter.upper() not in ours \
                    and not os.path.isdir(os.path.join(root, "Windows")) \
                    and not os.path.isdir(os.path.join(root, "Users")):
                roots.append(root)       # a USB camera that reports itself as a fixed disk
    except Exception:
        pass
    return roots

_VOL_CACHE = {"t": 0.0}

def refresh_camera_volumes(force=False):
    """Windows: find the ASIAir by its Autorun folder on any drive letter
    (drives come and go while the panel runs, so this is re-checked, at most
    every 1.5 s). A configured ASIAIR_VOLUME always wins; on the Mac the
    fixed /Volumes/ASIAIR path is used and this does nothing."""
    global ASIAIR_VOLUME
    if ASIAIR_VOLUME_FIXED:
        return
    if not IS_WINDOWS and os.environ.get("ASTRO_DRIVE_ROOTS") is None:
        return
    now = time.time()
    if not force and now - _VOL_CACHE["t"] < 1.5:
        return
    _VOL_CACHE["t"] = now
    for root in _drive_roots():
        if os.path.isdir(os.path.join(root, "Autorun")) \
                and not os.path.isdir(os.path.join(root, "MyWorks")):
            ASIAIR_VOLUME = root
            return
    ASIAIR_VOLUME = os.path.join(STATE_DIR, "no ASIAir drive connected")

def pid_alive(pid):
    """Is process `pid` running? On Windows os.kill(pid, 0) does NOT test —
    it TERMINATES the process — so the lock check must never use it there."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if IS_WINDOWS:
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            h = k32.OpenProcess(0x1000, False, pid)        # QUERY_LIMITED_INFORMATION
            if not h:
                return ctypes.get_last_error() == 5          # access denied = it exists
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259            # STILL_ACTIVE
        except Exception:
            return True                                      # unsure: keep the lock
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True

def _powershell(script, env_extra=None, timeout=20):
    """Run a PowerShell snippet with data passed ONLY through environment
    variables (never spliced into the script), so no name can inject code."""
    if TEST_ROOT:
        _test_record("powershell", script=script.strip()[:200])
        return subprocess.CompletedProcess(["powershell.exe"], 1, b"", b"test mode: not run")
    env = dict(os.environ)
    env.update(env_extra or {})
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                           "-ExecutionPolicy", "Bypass", "-Command", script],
                          env=env, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

_WIN_TOAST = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$x = $t.GetElementsByTagName('text')
$x.Item(0).AppendChild($t.CreateTextNode($env:ASTRO_TOAST_TITLE)) > $null
$x.Item(1).AppendChild($t.CreateTextNode($env:ASTRO_TOAST_MSG)) > $null
$n = [Windows.UI.Notifications.ToastNotification]::new($t)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($n)
"""

_WIN_EJECT = r"""
$d = $env:ASTRO_EJECT_DRIVE
(New-Object -ComObject Shell.Application).Namespace(17).ParseName($d).InvokeVerb('Eject')
"""

def eject_volume(vol):
    """Safely eject a camera drive. True when it is gone afterwards."""
    if TEST_ROOT:
        _test_record("eject", vol=vol)
        return False
    try:
        if IS_MAC:
            return subprocess.run(["diskutil", "eject", vol], capture_output=True,
                                  text=True, timeout=60).returncode == 0
        if IS_WINDOWS:
            drive = os.path.splitdrive(os.path.abspath(vol))[0]     # "F:"
            _powershell(_WIN_EJECT, {"ASTRO_EJECT_DRIVE": drive}, timeout=30)
            for _ in range(20):
                if not os.path.isdir(vol):
                    return True
                time.sleep(0.5)
            return False
    except Exception:
        return False
    return False

def launch_app(exe, args=()):
    """Start a desktop app (Siril, from Astro Desk) with arguments, detached
    from the panel. False when the program isn't there. Test mode records
    the launch instead of starting anything."""
    if not exe or not os.path.exists(exe):
        return False
    if TEST_ROOT:
        _test_record("launch", exe=exe, args=list(args))
        return True
    try:
        if IS_WINDOWS:
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: outlives the panel
            subprocess.Popen([exe, *args], creationflags=0x00000008 | 0x00000200,
                             close_fds=True)
        elif IS_MAC and exe.endswith(".app"):
            subprocess.Popen(["open", "-a", exe, "--args", *args])
        else:
            subprocess.Popen([exe, *args], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False

def open_path(target):
    """Open a file or folder with the system's default app (Explorer or Finder
    for a folder). True when the system took it, False with the reason in
    the log when it didn't: a failed open must never read as "Opened"."""
    if TEST_ROOT:
        _test_record("open", target=target)
        return True
    try:
        if IS_WINDOWS:
            os.startfile(target)            # noqa: platform-specific
        elif IS_MAC:
            r = subprocess.run(["open", target], capture_output=True, timeout=10)
            return r.returncode == 0
        else:
            r = subprocess.run(["xdg-open", target], capture_output=True, timeout=10)
            return r.returncode == 0
        return True
    except Exception as e:
        warn(f"could not open {target}: {e}")
        return False

def hash_file_unbuffered(path, chunk=1 << 20):
    """(sha256, size, read) of a file on THIS computer's own disk (1.7.0).
    On Windows the read bypasses the system cache (FILE_FLAG_NO_BUFFERING,
    spec P1), so a file that was only just written is read from the disk,
    and `read` is "unbuffered". Elsewhere, or on a volume that refuses
    unbuffered reads, it is an ordinary read and `read` is "buffered"."""
    if IS_WINDOWS:
        try:
            got = _win_hash_unbuffered(path, chunk)
            if got is not None:
                return got
        except OSError:
            raise
        except Exception:
            pass
    h, size = hashlib.sha256(), 0
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
            size += len(block)
    return h.hexdigest(), size, "buffered"

def _win_hash_unbuffered(path, chunk):
    """Windows: CreateFileW with FILE_FLAG_NO_BUFFERING into a page-aligned
    buffer (VirtualAlloc) read in whole multiples of the sector size; the
    read at the end of the file returns what is left. None when the volume
    won't do unbuffered reads (the caller then reads it the ordinary way)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    k32.ReadFile.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.VirtualAlloc.restype = wintypes.LPVOID
    k32.VirtualAlloc.argtypes = (wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD)
    k32.VirtualFree.argtypes = (wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD)
    full = os.path.abspath(path)
    if not full.startswith("\\\\"):
        full = "\\\\?\\" + full                     # long paths too
    # shared for reading, writing and deleting: a file another program still
    # has open is read, not refused (the caller re-checks size and time after)
    GENERIC_READ, SHARE_ALL, OPEN_EXISTING, NO_BUFFERING = 0x80000000, 0x7, 3, 0x20000000
    handle = k32.CreateFileW(full, GENERIC_READ, SHARE_ALL, None, OPEN_EXISTING,
                             NO_BUFFERING, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        err = ctypes.get_last_error()
        if err == 87:                               # the volume refuses unbuffered reads
            return None
        raise OSError({2: errno.ENOENT, 3: errno.ENOENT, 5: errno.EACCES}.get(err, errno.EIO),
                      ctypes.FormatError(err).strip(), path)
    buf = k32.VirtualAlloc(None, chunk, 0x3000, 0x04)   # MEM_COMMIT|MEM_RESERVE, READWRITE
    if not buf:
        k32.CloseHandle(handle)
        return None
    h, size, got = hashlib.sha256(), 0, wintypes.DWORD()
    try:
        while True:
            if not k32.ReadFile(handle, buf, chunk, ctypes.byref(got), None):
                err = ctypes.get_last_error()
                if err == 87 and size == 0:
                    return None
                raise OSError(errno.EIO, ctypes.FormatError(err).strip(), path)
            if got.value == 0:
                break
            h.update(ctypes.string_at(buf, got.value))
            size += got.value
            if got.value < chunk:
                break                     # the end: no read past it at an unaligned offset
    finally:
        k32.VirtualFree(buf, 0, 0x8000)                  # MEM_RELEASE
        k32.CloseHandle(handle)
    return h.hexdigest(), size, "unbuffered"

def background_io():
    """Long background reads (the PC's hashing) give way to whatever Brett is
    doing (1.7.0): Windows' background mode lowers this process's disk and
    memory priority. A no-op elsewhere, and in test mode."""
    if not IS_WINDOWS or TEST_ROOT:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        return bool(k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00100000))
    except Exception:
        return False

def file_created_at(st):
    """When a file was created, as a POSIX time, from its os.stat result: the
    real creation time on Windows (and a Mac). Test mode on Linux has none,
    so it uses the modification time, which a test can set (1.7.0)."""
    t = getattr(st, "st_birthtime", None)
    if t:
        return t
    if IS_WINDOWS:
        return st.st_ctime                          # Windows: creation time
    return st.st_mtime

def owner_trusted(path):
    """Windows: is `path` owned by an account the archive share's user can't
    act as: the account this runs as, Administrators (what Windows makes the
    owner of a file written from an administrator window) or SYSTEM? The PC
    trusts its own files in _verify\\pc only then (spec P6: the share user
    must never be able to plant one). True elsewhere, where owners don't
    travel over SMB (decision 10); None when Windows can't say."""
    if not IS_WINDOWS:
        return True
    try:
        import ctypes
        from ctypes import wintypes
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PDWORD = ctypes.POINTER(wintypes.DWORD)
        adv.GetFileSecurityW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID,
                                         wintypes.DWORD, PDWORD)
        adv.GetSecurityDescriptorOwner.argtypes = (wintypes.LPVOID, ctypes.POINTER(ctypes.c_void_p),
                                                   ctypes.POINTER(wintypes.BOOL))
        adv.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE))
        adv.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                            wintypes.DWORD, PDWORD)
        adv.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR))
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.LocalFree.argtypes = (wintypes.HLOCAL,)

        def sid_text(sid):
            out = wintypes.LPWSTR()
            if not adv.ConvertSidToStringSidW(sid, ctypes.byref(out)):
                return None
            try:
                return out.value
            finally:
                k32.LocalFree(ctypes.cast(out, wintypes.HLOCAL))

        OWNER = 0x1
        need = wintypes.DWORD()
        adv.GetFileSecurityW(path, OWNER, None, 0, ctypes.byref(need))
        if ctypes.get_last_error() == 5:
            return False                  # the file won't even show its owner: not ours
        if not need.value:
            return None
        sd = ctypes.create_string_buffer(need.value)
        if not adv.GetFileSecurityW(path, OWNER, sd, need, ctypes.byref(need)):
            return None
        owner, defaulted = ctypes.c_void_p(), wintypes.BOOL()
        if not adv.GetSecurityDescriptorOwner(sd, ctypes.byref(owner), ctypes.byref(defaulted)):
            return None
        token = wintypes.HANDLE()
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            return None
        try:
            adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(need))   # TokenUser
            info = ctypes.create_string_buffer(need.value)
            if not adv.GetTokenInformation(token, 1, info, need, ctypes.byref(need)):
                return None
            me = sid_text(ctypes.c_void_p.from_buffer(info).value)        # TOKEN_USER.User.Sid
        finally:
            k32.CloseHandle(token)
        who = sid_text(owner)
        if not me or not who:
            return None
        return who in (me, "S-1-5-32-544", "S-1-5-18")
    except Exception:
        return None

def machine_id():
    """A stable id for THIS computer's importer (created once, kept in the
    state folder). Hostnames drift on a Mac; this doesn't."""
    p = os.path.join(STATE_DIR, "machine.json")
    try:
        with open(p) as f:
            return json.load(f)["id"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    rec = {"id": uuid.uuid4().hex, "platform": PLATFORM,
           "host": socket.gethostname(), "created": datetime.now().isoformat(timespec="seconds")}
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(p, "w") as f:
            json.dump(rec, f, indent=1)
    except OSError:
        pass
    return rec["id"]

_IDENTITY = {}

def machine_identity():
    """This computer's names (1.7.0). `id`: the stable id the mirror and the
    archive lock have always used (unchanged, or the mirror would look like
    another computer's). `slug`: the short name in file names and requests,
    ^[a-z0-9-]{1,32}$, such as "mac" or "chillblast" (ASTRO_MACHINE_ID in
    config.json, or "slug" in machine.json). `label`: the name people read
    (ASTRO_MACHINE_LABEL, or "label"). `slugValid` is False for a slug that
    breaks the rule; anything that names files with it refuses to run."""
    if _IDENTITY:
        return dict(_IDENTITY)
    rec = {}
    try:
        with open(os.path.join(STATE_DIR, "machine.json"), encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        pass
    if not isinstance(rec, dict):
        rec = {}
    default_slug = "mac" if IS_MAC else ("pc" if IS_WINDOWS else PLATFORM)
    default_label = "Mac" if IS_MAC else ("PC" if IS_WINDOWS else PLATFORM.title())
    slug = str(os.environ.get("ASTRO_MACHINE_ID") or _CONFIG.get("ASTRO_MACHINE_ID")
               or rec.get("slug") or default_slug)
    label = str(os.environ.get("ASTRO_MACHINE_LABEL") or _CONFIG.get("ASTRO_MACHINE_LABEL")
                or rec.get("label") or default_label)
    _IDENTITY.update({"id": machine_id(), "slug": slug, "label": label,
                      "slugValid": bool(MACHINE_SLUG_RE.match(slug))})
    return dict(_IDENTITY)

def mirror_owner_ok(mirror_dir, claim=False):
    """Each machine publishes to its OWN mirror folder. Two ledgers in one
    folder would overwrite each other (the per-machine rule, 17 Sep 2026).
    Returns (ok, owner_record)."""
    p = os.path.join(mirror_dir, "mirror-owner.json")
    mine = machine_id()
    try:
        with open(p) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        rec = None
    if rec and rec.get("id") and rec["id"] != mine:
        return False, rec
    if claim and not rec:
        try:
            os.makedirs(mirror_dir, exist_ok=True)
            with open(p, "w") as f:
                json.dump({"id": mine, "platform": PLATFORM, "host": socket.gethostname(),
                           "claimed": datetime.now().isoformat(timespec="seconds")}, f, indent=1)
        except OSError:
            pass
    return True, rec

def lock_clear_hint(path):
    return (f'  del "{path}"' if IS_WINDOWS else f"  rm '{path}'")


def _env_flag(var, default=False):
    """Boolean setting: environment variable > config.json > default."""
    v = os.environ.get(var)
    if v is None:
        v = _CONFIG.get(var)
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")

def panel_port():
    """The panel's port: ASTRO_PANEL_PORT, else 8765 (as is a value that
    isn't a number: a typo must never stop the panel or the install check)."""
    try:
        return int(os.environ.get("ASTRO_PANEL_PORT") or 8765)
    except ValueError:
        return 8765

# Per-sub JPEG previews (the S50 Pro writes one beside every sub). OFF by
# default since 1.4.2 (Brett, 12 + 24 Sep 2026: "don't want JPGs imported").
# When off they are neither imported nor shipped, and the SAFE gate treats a
# preview whose FIT twin is proven as not-data. Set to 1 to restore riders.
SEESTAR_IMPORT_SUB_JPEGS = _env_flag("SEESTAR_IMPORT_SUB_JPEGS", False)
MW_PAIR_TOLERANCE = 7200          # s — MW session pairs to the simultaneous DSO
SEESTAR_S50_ONLY_MODES = ["Solar_photo", "Solar_video", "Planetary_photo",
                          "Planetary_video", "Scenery_photo"]
SEESTAR_NON_DSO_MAP = [("Lunar_photo", "Lunar"), ("Solar_photo", "Solar"),
                       ("Planetary_photo", "Planetary"), ("Scenery_photo", "Scenery"),
                       ("Lunar_video", "Lunar Video"), ("Solar_video", "Solar Video"),
                       ("Planetary_video", "Planetary Video")]
SEESTAR_CATALOG_RE = re.compile(
    r"^(HIP \d+|NGC \d+|IC \d+|M \d+|C \d+|Sh2-\d+|GAIA \d+)")
SEESTAR_HIP_REMAP = {"HIP 24727": "IC 405"}   # goto star → proper catalogue ID
STAMP_RE = re.compile(r"\d{8}-\d{6}")
EQUIPMENT_JSON = _env_path("ASIAIR_EQUIPMENT", "~/Documents/Astro/equipment.json")
RECEIPT_BASE  = _env_path("ASIAIR_RECEIPTS", "~/Documents/Astro/astrolog-receipts")
LEGACY_CUSTOM_NAMES = _env_path("ASIAIR_LEGACY_NAMES", "~/.asiair-custom-names.json")
# Astro Desk (1.6.0): Siril, started in a target folder from the Archive tab,
# and the Observatory's dataset (target states and paths), which its refresh
# writes beside the archive on the PC.
SIRIL_EXE = _env_path("ASTRO_SIRIL_EXE", "C:\\Program Files\\Siril\\bin\\siril.exe" if IS_WINDOWS
                      else "/Applications/Siril.app/Contents/MacOS/Siril")
OBSERVATORY_DATASET = _env_path(
    "ASTRO_OBSERVATORY_DATASET",
    os.path.join(os.path.splitdrive(ARCHIVE_MOUNT)[0] + "\\", "Astro Config Data", "Observatory",
                 "dataset.json") if IS_WINDOWS
    else os.path.join(_DEF_STATE, "observatory-dataset.json"))
# Project layer (1.7): the contract (canonical targets and scopes) ships
# beside the engine; Final Astro Images sits at the archive DRIVE's root on
# the PC (it is not inside the share the Mac mounts, so the Mac default is
# empty and --projects says finals were not checked).
CONTRACT_DIR = _env_path("ASTRO_CONTRACT_DIR",
                         os.path.join(os.path.dirname(os.path.abspath(__file__)), "contract"))
# The Observatory page (1.7.0): the Astro Archive Observatory's design, filled
# by build_observatory() and served by the panel's Observatory tab
OBSERVATORY_TEMPLATE = _env_path("ASTRO_OBSERVATORY_TEMPLATE",
                                 os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                              "astro-observatory.html"))
FINALS_DIR = _env_path(
    "ASTRO_FINALS_DIR",
    os.path.join(os.path.splitdrive(ARCHIVE_MOUNT)[0] + "\\", "Final Astro Images")
    if IS_WINDOWS else "")
# The project layer's three rules (Observatory UX plan §6.5). Each is read
# from the environment or config.json like any other setting; a value that
# isn't a whole number in its range falls back to the default, and
# build_projects says so in a notice (CONFIG_WARNINGS) rather than guessing.
CONFIG_WARNINGS = []
def _env_rule(var, default, lo, hi):
    raw = os.environ.get(var)
    if raw is None:
        raw = _CONFIG.get(var)            # 0 is a real setting, not "unset"
    if raw is None:
        return default
    try:
        if isinstance(raw, bool):
            raise ValueError
        v = int(str(raw).strip())
        if not lo <= v <= hi:
            raise ValueError
        return v
    except (TypeError, ValueError):
        CONFIG_WARNINGS.append(f"{var} is set to {raw!r}, which isn't a whole number from {lo} to {hi}; "
                               f"using the default of {default}")
        return default
QUIET_PERIOD_DAYS = _env_rule("ASTRO_QUIET_PERIOD_DAYS", 14, 0, 3650)      # calendar days with no new frames
SAMPLE_MINUTES = _env_rule("ASTRO_SAMPLE_MINUTES", 30, 0, 100000)           # under this, a dataset is a sample
ACTIVE_WINDOW_NIGHTS = _env_rule("ASTRO_ACTIVE_WINDOW_NIGHTS", 30, 1, 3650)  # a scope with frames this recently is active
# ── Starfront source (1.10.0, Phase 1: read only) ─────────────────────────
# The S50 Pro hosted at Starfront Observatories, Texas, seen over a WireGuard
# tunnel as a Samba share. Every key below follows the usual loader; the
# settings and state files are those of docs/starfront/DESIGN.md. The share
# must be a UNC path (a mapped drive is refused, _starfront_share_ok); in test
# mode it is a folder inside the test root, like every other camera.
def _env_choice(var, default, choices):
    """One word from a fixed list: environment variable > config.json >
    default; anything else falls back to the default with a CONFIG_WARNINGS
    note, like _env_rule."""
    raw = os.environ.get(var)
    if raw is None:
        raw = _CONFIG.get(var)
    if raw is None:
        return default
    v = str(raw).strip().lower()
    if v in choices:
        return v
    CONFIG_WARNINGS.append(f"{var} is set to {raw!r}, which isn't one of {', '.join(choices)}; "
                           f"using the default of {default}")
    return default

def _env_text(var, default):
    """A plain text setting (a name, an address), never a path."""
    v = os.environ.get(var)
    if v is None:
        v = _CONFIG.get(var)
    return str(v).strip() if v is not None and str(v).strip() else default

def _env_degrees(var, default, lo, hi):
    """A coordinate in degrees, with the same fallback and note as _env_rule."""
    raw = os.environ.get(var)
    if raw is None:
        raw = _CONFIG.get(var)
    if raw is None:
        return default
    try:
        if isinstance(raw, bool):
            raise ValueError
        v = float(str(raw).strip())
        if not (lo <= v <= hi) or not math.isfinite(v):
            raise ValueError
        return v
    except (TypeError, ValueError):
        CONFIG_WARNINGS.append(f"{var} is set to {raw!r}, which isn't a number from {lo} to {hi}; "
                               f"using the default of {default}")
        return default

SF_SHARE_NAME = "EMMC Images"               # the one share a Seestar offers
SF_HOME_CAMERAS = ("ZWO Seestar S30 Pro", "ZWO Seestar S30", "ZWO Seestar S50", "ZWO Seestar S50 Pro",
                   "ZWO ASI585MC Air")

def sf_unc_host(path):
    """The host of a UNC path (\\\\host\\share..., or the long form
    \\\\?\\UNC\\host\\share...), or None for anything else (a folder in a
    test, a drive letter)."""
    p = str(path or "")
    m = re.match(r"^\\\\\?\\UNC\\([^\\]+)\\[^\\]+", p, re.I) or re.match(r"^\\\\([^\\?.][^\\]*)\\[^\\]+", p)
    return m.group(1) if m else None

def sf_share_setting(share_raw, ip_raw):
    """The telescope's address in one place (Starfront phase 2): (share,
    warning). STARFRONT_SHARE, when it is set, is the share and its host is
    the address for everything. When only STARFRONT_SEESTAR_IP is set, the
    share is built from it (\\\\IP\\EMMC Images). When both are set and
    they name different hosts, the share's host wins and the warning says
    they disagree. (None, None): neither is set, the default applies."""
    share = str(share_raw).strip() if share_raw is not None else ""
    ip = str(ip_raw).strip() if ip_raw is not None else ""
    if ip and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:_-]*", ip):
        return (share or None,
                f"STARFRONT_SEESTAR_IP is set to {ip!r}, which isn't an address or a computer's name; it is ignored")
    if share:
        host = sf_unc_host(share)
        if ip and host and host.lower() != ip.lower():
            return share, (f"STARFRONT_SHARE points at {host} and STARFRONT_SEESTAR_IP says {ip}: they disagree. "
                           f"The share's address ({host}) is the one used, for the tunnel check too. Set only one "
                           f"of the two, or make them the same")
        return share, None
    if ip:
        return f"\\\\{ip}\\{SF_SHARE_NAME}", None
    return None, None

_sf_share_set, _sf_share_warning = sf_share_setting(
    os.environ.get("STARFRONT_SHARE") or _CONFIG.get("STARFRONT_SHARE"),
    os.environ.get("STARFRONT_SEESTAR_IP") or _CONFIG.get("STARFRONT_SEESTAR_IP"))
if _sf_share_warning:
    CONFIG_WARNINGS.append(_sf_share_warning)
STARFRONT_SHARE = os.path.expanduser(_sf_share_set) if _sf_share_set \
    else _env_path("STARFRONT_SHARE", "\\\\10.15.10.212\\EMMC Images")
STARFRONT_CAMERA = _env_text("STARFRONT_CAMERA", "ZWO Seestar S50 Pro (Starfront)")
if STARFRONT_CAMERA.strip().lower() in {c.lower() for c in SF_HOME_CAMERAS}:
    # the hosted unit must never share a camera name with a camera at home:
    # the name is what keeps its ledger rows and its archive folder apart
    CONFIG_WARNINGS.append(f"STARFRONT_CAMERA is set to {STARFRONT_CAMERA!r}, the name of a camera at home; "
                           f"using the default of 'ZWO Seestar S50 Pro (Starfront)'")
    STARFRONT_CAMERA = "ZWO Seestar S50 Pro (Starfront)"
STARFRONT_ARCHIVE_ROOT = "S50P-Starfront"   # its own folder on the archive (contract/scopes.json says the same)
STARFRONT_SITE = "Starfront"
STARFRONT_TZ = _env_text("STARFRONT_TZ", "America/Chicago")
STARFRONT_LAT = _env_degrees("STARFRONT_LAT", 31.54733, -90.0, 90.0)
STARFRONT_LON = _env_degrees("STARFRONT_LON", -99.38273, -180.0, 180.0)
STARFRONT_DEFAULT_HOURS = _env_rule("STARFRONT_DEFAULT_HOURS", 20, 1, 10000)
STARFRONT_VPN_MODE = _env_choice("STARFRONT_VPN_MODE", "on-demand", ("always", "on-demand", "never"))
STARFRONT_VPN_TUNNEL = _env_text("STARFRONT_VPN_TUNNEL", "BrettJohnson-B15")
STARFRONT_SEESTAR_IP = _env_text("STARFRONT_SEESTAR_IP", "10.15.10.212")
if _sf_share_warning and not _sf_share_warning.startswith("STARFRONT_SHARE points"):
    STARFRONT_SEESTAR_IP = "10.15.10.212"   # not an address: the default, as the warning says
STARFRONT_STALL_SECONDS = _env_rule("STARFRONT_STALL_SECONDS", 120, 10, 36000)
STARFRONT_VPN_ALERT_HOURS = _env_rule("STARFRONT_VPN_ALERT_HOURS", 12, 1, 1000)
STARFRONT_ROOF_SHARE = _env_path("STARFRONT_ROOF_SHARE", "\\\\172.16.5.21\\sfro-customer")
# empty means "the newest file under roof\" (rollout step 1 names the file)
STARFRONT_ROOF_FILE = (_env_path("STARFRONT_ROOF_FILE", "")
                       if (os.environ.get("STARFRONT_ROOF_FILE") or _CONFIG.get("STARFRONT_ROOF_FILE")) else "")
# 1.11.4 (Brett, 29 Nov 2026: "this roof thing is killing me"): the roof must READ closed; how long the
# importer has watched it closed no longer matters (0). A number here brings the old wait back. What says
# the telescope is idle is its own files: none saved for STARFRONT_QUIET_HOURS.
STARFRONT_ROOF_CLOSED_HOURS = _env_rule("STARFRONT_ROOF_CLOSED_HOURS", 0, 0, 48)     # Phase 2's pull guard
STARFRONT_QUIET_HOURS = _env_rule("STARFRONT_QUIET_HOURS", 2, 0, 48)
# 1.11.5 (Brett, 29 Nov 2026: "I just want to get on and copy stuff. The default experience should be to
# just run. This needs to be a frictionless experience."). False: a pull runs whatever the roof says and
# whatever the telescope saved lately; the roof is shown, not obeyed. True brings back the waits above
# (the roof must read closed, the telescope quiet, and a pull stops when the roof opens).
STARFRONT_WAIT_FOR_ROOF = _env_flag("STARFRONT_WAIT_FOR_ROOF", False)
STARFRONT_PLACE = _env_text("STARFRONT_PLACE", "Rockwood, Texas")       # the site's name, for its clock
# 1.10.6 (Brett, 17 Nov 2026): a pull may run at any hour while the roof has been closed for
# STARFRONT_ROOF_CLOSED_HOURS and the telescope has saved no frame for as long. True brings back
# the first rule: only in the site's daytime, and a running pull stops when night falls.
STARFRONT_DAYTIME_ONLY = _env_flag("STARFRONT_DAYTIME_ONLY", False)
# The second read of the source (1.10.3) doubles a pull's traffic. "later"
# leaves it out of a pull (1.10.9, Brett, 27 Nov 2026: "is there not a
# better, more efficient way?"); --rehash-only does it when wanted. Nothing
# deletes from the Starfront telescope yet, and the clear (phase 3) will need
# the proof, so it will ask for the check itself.
STARFRONT_SOURCE_CHECK = _env_choice("STARFRONT_SOURCE_CHECK", "now", ("now", "later"))
_SF_CHECK_LATER_RUN = False        # --source-check-later: this run only
_SF_EVEN_IF_BUSY_RUN = False       # --even-if-busy: this run only (1.11.4)
# The Starfront page's "Safe to delete" (1.11.1): false (the default, Brett's
# standing choice of 'later') says Safe once every file is home and read back
# on the archive, with a note that it was not read a second time from the
# telescope; true holds Safe back until the second read has matched.
STARFRONT_SAFE_NEEDS_SOURCE_CHECK = _env_flag("STARFRONT_SAFE_NEEDS_SOURCE_CHECK", False)
STARFRONT_SILENT_MINUTES = _env_rule("STARFRONT_SILENT_MINUTES", 90, 5, 1440)
STARFRONT_FULL_WARN_NIGHTS = _env_rule("STARFRONT_FULL_WARN_NIGHTS", 5, 1, 365)
STARFRONT_AUTO_CLEAR = _env_flag("STARFRONT_AUTO_CLEAR", False)                    # Phase 3 only
STARFRONT_WORKERS = _env_rule("STARFRONT_WORKERS", 8, 1, 32)                        # the pull's copies in parallel
STARFRONT_BUILDING = _env_rule("STARFRONT_BUILDING", 15, 1, 999)                    # whose roof: roof\building-15
NOTIFY_PUSH_URL = _env_text("NOTIFY_PUSH_URL", "")                                  # an ntfy topic URL; empty = no push
# the state files, all in the state folder (confined in test mode like the ledger)
SF_INVENTORY_FILE = "starfront-inventory.json"
SF_HEADERS_FILE = "starfront-headers.json"
SF_TARGETS_FILE = "starfront-targets.json"
SF_STATUS_FILE = "starfront-status.json"
SF_ROOF_LOG = "starfront-roof.jsonl"
SF_LAST_SCAN_FILE = "starfront-last-scan.json"
SF_PULLS_LOG = "starfront-pulls.jsonl"     # one row of statistics per pull or source check (1.10.4)
SF_LIVE_FILE = "starfront-pull-live.json"  # what a running pull is doing, for the panel's Starfront page (1.11.0)
SF_STOP_FLAG = "starfront-stop"            # the panel's Stop: a running pull stops cleanly when it sees it (1.11.0)
SF_HOME_INDEX = "starfront-home-index.json"  # every Starfront file this computer has home, by its path on the telescope (1.11.0)
SF_PAUSE_FLAG = "starfront-pause"
SF_VPN_HOLD_FLAG = "starfront-vpn-hold"
SF_LEDGER_SAVE_EVERY = 25           # the pull saves the ledger after this many files, and at the end
SF_RETRY_WAITS = (5, 15, 45)        # seconds before a file's second, third and fourth try after a dropped link
_test_root_guard()

# One-time migration from the pre-unification state locations (spec §1).
# Never in test mode, and never into a folder an environment variable points
# at: that is a test or a one-off run, not the old folder's heir (1.5.2 — a
# test's temp mirror swallowed the real iCloud folder). config.json still counts.
for _old, _new, _var in [
    (os.path.expanduser("~/Library/Application Support/ASIAir Import"), STATE_DIR, "ASIAIR_STATE"),
    (os.path.expanduser("~/Library/Mobile Documents/com~apple~CloudDocs/Astro Tools/ASIAir Import"),
     MIRROR_DIR, "ASIAIR_MIRROR"),
]:
    try:
        if not TEST_ROOT and not os.environ.get(_var) \
                and os.path.isdir(_old) and not os.path.isdir(_new):
            shutil.move(_old, _new)
            os.makedirs(_old, exist_ok=True)   # breadcrumb for anything bookmarked
            with open(os.path.join(_old, "MOVED.txt"), "w") as _f:
                _f.write("This folder moved to:\n  %s\n"
                         "(ASIAir + Seestar imports were unified into 'Astro Import', "
                         "2026-07-25)\n" % _new)
    except OSError:
        pass

CAMERA_NAME = "ZWO ASI585MC Air"
SOURCE_SUBDIRS = ["Live/Light", "Plan/Light"]
AUTORUN_DIR = "Autorun"

# Matching constants (spec §4b)
DARK_TEMP_TOLERANCE = 10.0        # °C
EXPOSURE_TOLERANCE = 0.5          # s (darks)
FOCALLEN_TOLERANCE = 10           # mm
ROTATION_TOLERANCE = 5.0          # deg, wraparound-aware
FLAT_WINDOW_DAYS = 30
DARKBIAS_WINDOW_DAYS = 365
FLAT_STALENESS_WARN_DAYS = 7
CAL_GATES_PROBATION = True        # flats FOCALLEN/rotation gates warn, don't reject
NIGHT_PIVOT_HOURS = 12            # noon-to-noon observing night

LEDGER_VERSION = 1
HISTORY_VERSION = 1

SCOPE_LOOKUP = {402: "Askar FRA400", 749: "Askar 107PHQ"}

# ── DSO Name Lookup ──────────────────────────────────────────────────────────
DSO_NAMES = {
    "M 1": "Crab Nebula", "M 8": "Lagoon Nebula", "M 13": "Great Globular Cluster",
    "M 16": "Eagle Nebula", "M 17": "Omega Nebula", "M 20": "Trifid Nebula",
    "M 27": "Dumbbell Nebula", "M 31": "Andromeda Galaxy", "M 33": "Triangulum Galaxy",
    "M 42": "Orion Nebula", "M 43": "De Mairan's Nebula", "M 44": "Beehive Cluster",
    "M 45": "Pleiades", "M 51": "Whirlpool Galaxy", "M 57": "Ring Nebula",
    "M 63": "Sunflower Galaxy", "M 64": "Black Eye Galaxy", "M 76": "Little Dumbbell Nebula",
    "M 78": "Reflection Nebula", "M 81": "Bode's Galaxy", "M 82": "Cigar Galaxy",
    "M 83": "Southern Pinwheel Galaxy", "M 87": "Virgo A", "M 94": "Cat's Eye Galaxy",
    "M 97": "Owl Nebula", "M 101": "Pinwheel Galaxy", "M 104": "Sombrero Galaxy",
    "M 106": "Spiral Galaxy", "M 110": "Satellite of Andromeda",
    "NGC 224": "Andromeda Galaxy", "NGC 253": "Sculptor Galaxy", "NGC 281": "Pacman Nebula",
    "NGC 457": "Owl Cluster", "NGC 869": "Double Cluster (h)", "NGC 884": "Double Cluster (chi)",
    "NGC 1333": "Reflection Nebula", "NGC 1499": "California Nebula", "NGC 1952": "Crab Nebula",
    "NGC 1977": "Running Man Nebula", "NGC 2024": "Flame Nebula", "NGC 2070": "Tarantula Nebula",
    "NGC 2174": "Monkey Head Nebula", "NGC 2237": "Rosette Nebula", "NGC 2238": "Rosette Nebula",
    "NGC 2239": "Rosette Nebula", "NGC 2244": "Rosette Nebula", "NGC 2264": "Cone Nebula",
    "NGC 2359": "Thor's Helmet", "NGC 2392": "Eskimo Nebula", "NGC 2403": "Spiral Galaxy",
    "NGC 2736": "Pencil Nebula", "NGC 2841": "Tiger's Eye Galaxy", "NGC 3372": "Carina Nebula",
    "NGC 3628": "Hamburger Galaxy", "NGC 4565": "Needle Galaxy", "NGC 4631": "Whale Galaxy",
    "NGC 4656": "Hockey Stick Galaxy", "NGC 5128": "Centaurus A", "NGC 5139": "Omega Centauri",
    "NGC 5907": "Splinter Galaxy", "NGC 6334": "Cat's Paw Nebula", "NGC 6357": "Lobster Nebula",
    "NGC 6369": "Little Ghost Nebula", "NGC 6503": "Lost-in-Space Galaxy",
    "NGC 6543": "Cat's Eye Nebula", "NGC 6559": "Emission Nebula",
    "NGC 6572": "Emerald Eye Nebula", "NGC 6618": "Omega Nebula", "NGC 6720": "Ring Nebula",
    "NGC 6826": "Blinking Nebula", "NGC 6888": "Crescent Nebula",
    "NGC 6960": "Western Veil Nebula", "NGC 6979": "Pickering's Triangle",
    "NGC 6992": "Eastern Veil Nebula", "NGC 6995": "Eastern Veil Nebula",
    "NGC 7000": "North America Nebula", "NGC 7023": "Iris Nebula", "NGC 7293": "Helix Nebula",
    "NGC 7380": "Wizard Nebula", "NGC 7635": "Bubble Nebula", "NGC 7822": "Cederblad 214",
    "NGC 896": "Heart Nebula (part)",
    "IC 405": "Flaming Star Nebula", "IC 410": "Tadpole Nebula", "IC 434": "Horsehead Nebula",
    "IC 443": "Jellyfish Nebula", "IC 1318": "Sadr Region", "IC 1396": "Elephant's Trunk Nebula",
    "IC 1805": "Heart Nebula", "IC 1848": "Soul Nebula", "IC 2118": "Witch Head Nebula",
    "IC 2177": "Seagull Nebula", "IC 4604": "Rho Ophiuchi", "IC 5067": "Pelican Nebula",
    "IC 5070": "Pelican Nebula", "IC 5146": "Cocoon Nebula",
    "Sh2-129": "Flying Bat Nebula", "Sh2-132": "Lion Nebula", "Sh2-155": "Cave Nebula",
    "Sh2-171": "Phantom Nebula", "Sh2-240": "Simeis 147", "Sh2-261": "Lower's Nebula",
    "Barnard 33": "Horsehead Nebula", "LDN 1622": "Boogeyman Nebula",
    "vdB 142": "Elephant's Trunk",
    # Seestar-side names (merged from seestar-import.sh)
    "C 9": "Cave Nebula", "MilkyWay": "Milky Way Core",
    "GAIA 2192287033139966848": "Squid Nebula",
    "IC 1318A": "Sadr Region (A)",
}


# ═══════════════════════════════════════════════════════════════════════════
# UX
# ═══════════════════════════════════════════════════════════════════════════

VERBOSE = False

# ── App hooks (set by asiair-app.py; None = classic CLI behavior) ───────────
PROMPT_FN = None   # fn({kind:'confirm'|'text', prompt, default}) -> str | None
EVENT_FN = None    # fn({event: str, ...}) — structured progress for the panel
NOTIFY_FN = None   # fn(message, title) — the app shows notifications itself (1.5.3)

def emit(event, **fields):
    if EVENT_FN is not None:
        try:
            EVENT_FN({"event": event, **fields})
        except Exception:
            pass

_LIVE_CLEAR = None      # the Starfront pull's live bar (1.10.5): wiped before any other line is printed
def _live_clear():
    if _LIVE_CLEAR is not None:
        _LIVE_CLEAR()
def log(msg):     _live_clear(); print(f"  {msg}")
def info(msg):    _live_clear(); print(f"▸ {msg}")
def success(msg): _live_clear(); print(f"✓ {msg}")
_WARN_TAP = None        # a list while one nightly step runs: its warnings, for nightly-status.json (1.10.1)
def warn(msg):
    _live_clear()
    print(f"⚠ {msg}")
    if _WARN_TAP is not None:
        _WARN_TAP.append(str(msg))
def error(msg):   _live_clear(); print(f"✗ {msg}", file=sys.stderr)

def debug(msg):
    if VERBOSE:
        print(f"  [debug] {msg}")

def show_progress(current, total, label="Copying"):
    if total == 0:
        return
    width = 40
    percent = current * 100 // total
    filled = current * width // total
    bar = "█" * filled + "░" * (width - filled)
    end = "\n" if current == total else ""
    print(f"\r  {label} [{bar}] {current}/{total} ({percent}%)", end=end, flush=True)

def safe_input(prompt, default=""):
    """input() that survives non-interactive runs; routed to the panel in app mode."""
    if PROMPT_FN is not None:
        try:
            r = PROMPT_FN({"kind": "confirm", "prompt": prompt, "default": default})
            return default if r is None else str(r).strip()
        except Exception:
            return default
    if (sys.stdin is None or not sys.stdin.isatty()) and not os.environ.get("ASTRO_STDIN_PROMPTS"):
        # Piped/headless runs answer every prompt with its (safe) default.
        # ASTRO_STDIN_PROMPTS=1 opts into reading piped answers instead —
        # how the test suite exercises the real Yes paths (e.g. cleanup).
        return default
    try:
        return input(prompt).strip()
    except EOFError:
        return default

def human_size(n):
    if n >= 1024 ** 3:
        return f"{n / 1024**3:.1f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024**2:.0f} MB"
    return f"{n / 1024:.0f} KB"

def human_hours(seconds):
    return f"≈ {seconds / 3600:.1f} h"

def now_stamp():
    return datetime.now().strftime("%Y-%m-%dT%H%M%S")

def notify(message, title="FITS Importer", sound=False):
    """Desktop notification (macOS Notification Centre / Windows toast);
    silently logged if unavailable or not allowed. sound=True adds the
    panel's "Glass" chime on the Mac (a Windows toast brings its own)."""
    if NOTIFY_FN is not None:
        try:
            NOTIFY_FN(message, title)
        except Exception:
            pass
        return
    if TEST_ROOT:
        _test_record("notify", message=message, title=title, sound=sound)
        return
    if IS_WINDOWS:
        try:
            r = _powershell(_WIN_TOAST, {"ASTRO_TOAST_TITLE": title,
                                         "ASTRO_TOAST_MSG": message})
            if r.returncode != 0:
                debug(f"toast failed: {r.stderr.decode(errors='replace').strip()[:200]}")
        except Exception as e:
            debug(f"toast unavailable: {e}")
        return
    if not IS_MAC:
        return
    try:
        r = subprocess.run(
            ["osascript", "-e", 'on run argv',
             "-e", 'display notification (item 1 of argv) with title (item 2 of argv)'
             + (' sound name "Glass"' if sound else ""),
             "-e", "end run", "--", message, title],
            capture_output=True, timeout=10,
        )
        if r.returncode != 0:
            debug(f"notification failed: {r.stderr.decode(errors='replace').strip()}")
    except Exception as e:
        debug(f"notification unavailable: {e}")

def launch_agent_loaded(label):
    """Is this LaunchAgent loaded in the user's launchd session (1.10.1)?
    True / False, or None when it can't be told (not a Mac, launchctl would
    not answer). A plist in ~/Library/LaunchAgents proves nothing: the Mac's
    twice-daily ship sat installed and unloaded from 11 Oct to 16 Nov 2026
    behind a green install check. A test never asks the real launchd: it
    reads <root>/launchctl-list.txt (launchctl list's own layout) or says None."""
    def listed(text):
        return any(ln.split()[-1:] == [label] for ln in text.splitlines())
    if TEST_ROOT:
        try:
            with open(os.path.join(TEST_ROOT, "launchctl-list.txt"), encoding="utf-8") as f:
                return listed(f.read())
        except OSError:
            return None
    if not IS_MAC:
        return None
    try:
        r = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return listed(r.stdout) if r.returncode == 0 else None

def file_quarantined(path):
    """Does this file carry macOS's quarantine flag (com.apple.quarantine)?
    launchd will not load a LaunchAgent whose plist does: "Refusing to
    execute/trust quarantined program/file" (Brett's Mac, 16 Nov 2026: why
    the twice-daily ship had not run since 11 Oct). True / False, or None
    when it can't be told. A test never runs xattr: it reads
    <root>/quarantined.txt (one path per line) or says None."""
    if TEST_ROOT:
        try:
            with open(os.path.join(TEST_ROOT, "quarantined.txt"), encoding="utf-8") as f:
                return os.path.abspath(path) in {os.path.abspath(ln.strip()) for ln in f if ln.strip()}
        except OSError:
            return None
    if not IS_MAC:
        return None
    try:
        r = subprocess.run(["xattr", "-p", "com.apple.quarantine", path],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode == 0

def notify_push(title, text):
    """A push to the phone through ntfy (1.10.0): one HTTP POST of `text` to
    NOTIFY_PUSH_URL with `title` as the notification's title, 10 s timeout.
    Empty URL: nothing is sent. A failure is logged, never raised: a push is
    a courtesy, and no scan or watch stops because the phone could not be
    reached. In test mode nothing is sent; the call is recorded in
    os-calls.jsonl (kind "push"). notify() itself is unchanged: this is the
    same on both platforms, so it lives outside the platform layer."""
    url = str(NOTIFY_PUSH_URL or "").strip()
    if not url:
        return False
    if not re.match(r"^https?://", url, re.I):
        warn(f"NOTIFY_PUSH_URL isn't an http(s) address, so no push was sent: {url[:80]}")
        return False
    if TEST_ROOT:
        _test_record("push", url=url, title=str(title), text=str(text))
        return True
    try:
        import urllib.request
        # ntfy reads the title from a header, which must be plain ASCII; the
        # text itself goes in the body as UTF-8
        ascii_title = unicodedata.normalize("NFKD", str(title)).encode("ascii", "ignore").decode() or "FITS Importer"
        req = urllib.request.Request(url, data=str(text).encode("utf-8"), method="POST",
                                     headers={"Title": ascii_title,
                                              "Content-Type": "text/plain; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read(200)
        return True
    except Exception as e:
        warn(f"Push not sent ({e.__class__.__name__}: {str(e)[:120]})")
        return False


# ═══════════════════════════════════════════════════════════════════════════
# FILENAME PARSING (v1, validated against real ASIAir formats)
# ═══════════════════════════════════════════════════════════════════════════

CALIB_FILENAME_RE = re.compile(
    r"^(?P<frame_type>Bias|Dark|Flat)_"
    r"(?P<exposure>[\d.]+(?:ms|s))_"
    r"(?P<binning>Bin\d+)_"
    r"(?P<camera>\w+)_"
    r"(?P<gain>gain\d+)_"
    r"(?P<datetime>\d{8}-\d{6})_"
    r"(?P<rotation>[\d.]+deg)_"
    r"(?P<temp>-?[\d.]+C)_"
    r"(?:(?P<filter>[^_]+)_)?"
    r"(?P<seq>\d+)\.fit$",
    re.IGNORECASE,
)

LIGHT_FILENAME_RE = re.compile(
    r"^Light_.*?"
    r"(?P<exposure>[\d.]+(?:ms|s))_"
    r"(?P<binning>Bin\d+)_"
    r"(?P<camera>\w+)_"
    r"(?P<gain>gain\d+)_"
    r"(?P<datetime>\d{8}-\d{6})_"
    r"(?P<rotation>[\d.]+deg)_"
    r"(?P<temp>-?[\d.]+C)_"
    r"(?:(?P<filter>[^_]*)_)?"      # filter token absent entirely on no-filter targets
    r"(?P<seq>\d+)\.fit$",
    re.IGNORECASE,
)

def _parse_common(m):
    """The fields a Light/Bias/Dark/Flat name carries, or None when a number in
    it doesn't parse ("1.2.3s"): such a name is unrecognised, never a crash of
    the scan (1.7.1 review)."""
    try:
        exposure_str = m.group("exposure")
        if exposure_str.lower().endswith("ms"):
            exposure_seconds = float(exposure_str[:-2]) / 1000.0
        else:
            exposure_seconds = float(exposure_str[:-1])
        sensor_temp = float(m.group("temp")[:-1])
        gain_str = m.group("gain")
        rotation = float(m.group("rotation")[:-3])
        gain_value = int(gain_str.replace("gain", ""))
    except (ValueError, TypeError):
        return None
    try:
        capture_dt = datetime.strptime(m.group("datetime"), "%Y%m%d-%H%M%S")
    except ValueError:
        capture_dt = None
    return {
        "exposure_seconds": exposure_seconds,
        "binning": m.group("binning"),
        "camera": m.group("camera"),
        "gain": gain_str,
        "gain_value": gain_value,
        "sensor_temp": sensor_temp,
        "rotation": rotation,
        "filter": (m.group("filter") or ""),
        "capture_datetime": capture_dt,
    }

def parse_calibration_filename(filename):
    m = CALIB_FILENAME_RE.match(filename)
    if not m:
        return None
    d = _parse_common(m)
    if d is None:
        return None
    d["frame_type"] = m.group("frame_type").capitalize()
    d["filename"] = filename
    return d

def parse_light_filename(filename):
    m = LIGHT_FILENAME_RE.match(filename)
    if not m:
        return None
    d = _parse_common(m)
    if d is None:
        return None
    d["filename"] = filename
    return d

def observing_night(dt):
    """Noon-to-noon night key. Timestamp source semantics verified in rollout."""
    if dt is None:
        return None
    return (dt - timedelta(hours=NIGHT_PIVOT_HOURS)).strftime("%Y-%m-%d")

def dominant_rotation(rotations):
    """Session rotation from many frames. ASIAir stamps 0deg on frames captured
    before the first plate-solve, then the solved angle (verified on real files
    2026-07-25: 0deg → 230deg → 231deg). Drop a lone pre-solve zero, then take
    the circular mean so wraparound (359°≈0°) behaves."""
    vals = [r % 360.0 for r in rotations if r is not None]
    if not vals:
        return None
    if len(vals) > 1:
        nonzero = [v for v in vals if v != 0.0]
        if nonzero:
            vals = nonzero
    x = sum(math.cos(math.radians(v)) for v in vals)
    y = sum(math.sin(math.radians(v)) for v in vals)
    if abs(x) < 1e-9 and abs(y) < 1e-9:
        return vals[0]
    return round(math.degrees(math.atan2(y, x)) % 360.0, 1)


# ═══════════════════════════════════════════════════════════════════════════
# FITS HELPERS
# ═══════════════════════════════════════════════════════════════════════════

_focallen_cache = {}

def read_fits_focallen(filepath):
    if filepath in _focallen_cache:
        return _focallen_cache[filepath]
    val = None
    try:
        header = get_fits().getheader(filepath)
        raw = header.get("FOCALLEN")
        if raw is not None:
            val = int(float(raw))
    except Exception:
        val = None
    _focallen_cache[filepath] = val
    return val

def read_fits_header_summary(filepath):
    """Key headers from a light frame (fallback when filename parsing fails)."""
    try:
        header = get_fits().getheader(filepath)
        focallen = header.get("FOCALLEN")
        result = {
            "focal_length": int(float(focallen)) if focallen else None,
            "instrume": str(header.get("INSTRUME", "")).strip(),
        }
        gain_val = header.get("GAIN")
        if gain_val is not None:
            result["gain"] = f"gain{int(float(gain_val))}"
            result["gain_value"] = int(float(gain_val))
        exptime = header.get("EXPTIME") or header.get("EXPOSURE")
        if exptime is not None:
            result["exposure_seconds"] = float(exptime)
        ccd_temp = header.get("CCD-TEMP")
        if ccd_temp is not None:
            result["sensor_temp"] = float(ccd_temp)
        filt = str(header.get("FILTER", "")).strip()
        if filt:
            result["filter"] = filt
        date_obs = str(header.get("DATE-OBS", "")).strip()
        if date_obs:
            try:
                result["capture_datetime"] = datetime.strptime(date_obs[:19], "%Y-%m-%dT%H:%M:%S")
            except ValueError:
                pass
        return result
    except Exception:
        return {"focal_length": None, "instrume": ""}

def _read_fits_filter(filepath):
    try:
        val = get_fits().getheader(filepath).get("FILTER")
        if val and str(val).strip():
            return str(val).strip()
    except Exception:
        pass
    return ""


# ═══════════════════════════════════════════════════════════════════════════
# STATE: LEDGER / HISTORY / SKIPLIST / CUSTOM NAMES / LOCK / MIRROR
# ═══════════════════════════════════════════════════════════════════════════

RECEIPT_TAG = "pc-" if IS_WINDOWS else ""   # "seestar-pc-<stamp>.json" (1.5.0)

def _unique_receipt_path(rdir, stem):
    """Receipts are named by a one-second stamp; two runs inside the same
    second (tests, or a quick re-run) must never overwrite each other (1.3.1).
    From 1.5.0 the PC's receipts carry "-pc", so two machines writing into
    one receipts folder can never produce the same name."""
    if RECEIPT_TAG:
        kind, _, rest = stem.partition("-")
        stem = f"{kind}-{RECEIPT_TAG}{rest}" if rest else f"{RECEIPT_TAG}{stem}"
    rpath = os.path.join(rdir, stem + ".json")
    k = 2
    while os.path.exists(rpath):
        rpath = os.path.join(rdir, f"{stem}-{k}.json")
        k += 1
    return rpath


def _atomic_write_json(path, data):
    # A tmp name per writer: two processes saving at once must never share
    # (and interleave into) one ledger.json.tmp (1.4.3 review finding H2).
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    done = False
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
            f.flush()
            os.fsync(f.fileno())   # a power cut must not leave a truncated ledger
        for attempt in range(40):
            try:
                os.replace(tmp, path)
                done = True
                return
            except OSError as e:
                # A reader holding the file open blocks the rename for a moment
                # (Python never opens with FILE_SHARE_DELETE): on Windows a
                # PermissionError, over SMB from a Mac EBUSY/EACCES. Wait, retry.
                busy = isinstance(e, PermissionError) or \
                    e.errno in (errno.EBUSY, errno.EACCES, errno.ETXTBSY)
                if not busy or attempt == 39:
                    raise
                time.sleep(0.25)
    finally:
        if not done:
            try:
                os.remove(tmp)          # our own temp file, never a leftover
            except OSError:
                pass

CAMERA_KEY_SEP = "|cam="

def ledger_relpath(key):
    """The camera-relative path behind a ledger key (strips the camera
    qualifier a second Seestar's row carries — see State.key_for)."""
    return key.split(CAMERA_KEY_SEP, 1)[0]

def _row_camera(e):
    if e.get("device", "asiair") != "seestar":
        return None
    return e.get("camera") or "ZWO Seestar S30 Pro"

def refuse_newer_ledger(ledger):
    """True, and says so, for a ledger a newer importer wrote (1.5.3, U3):
    this version never writes it, restores it or acts on it."""
    v = ledger.get("version") if isinstance(ledger, dict) else None
    if isinstance(v, (int, float)) and v > LEDGER_VERSION:
        error(f"This ledger was written by a newer version of the importer "
              f"(ledger v{v}). Update this copy first; nothing was written.")
        return True
    return False

class State:
    def __init__(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        self.ledger_path = os.path.join(STATE_DIR, "ledger.json")
        self.history_path = os.path.join(STATE_DIR, "history.jsonl")
        self.skiplist_path = os.path.join(STATE_DIR, "skiplist.json")
        self.names_path = os.path.join(STATE_DIR, "custom-names.json")
        self.report_path = os.path.join(STATE_DIR, "last-report.txt")
        self.ledger = None
        self.skiplist = []
        self.custom_names = {}
        self._dirty = False
        self._last_save = time.monotonic()   # the throttled save counts from here (1.7.1 review)
        self._bak_copied = False     # the .bak is taken once per run, before the first save
        self.load()

    # ── load/save ────────────────────────────────────────────────────────
    @staticmethod
    def _ledger_shape(d):
        """None when `d` is a ledger (a dict whose files/calibration, if
        present, are dicts); else what is wrong, in words. A file that parses
        as something else is as unreadable as one that doesn't parse (1.7.1
        review): a list or a string would crash every command, or let a
        baseline run over a ledger that is really there."""
        if not isinstance(d, dict):
            return f"it is a {type(d).__name__}, not a record"
        for k in ("files", "calibration"):
            if k in d and not isinstance(d[k], dict):
                return f"its '{k}' is a {type(d[k]).__name__}, not a table of rows"
        return None

    def _load_ledger_file(self, path):
        d = self._load_json(path)
        if d is None:
            return None
        bad = self._ledger_shape(d)
        if bad:
            warn(f"{os.path.basename(path)} is not a ledger ({bad}) — treating it as unreadable")
            return None
        return d

    def load(self):
        self.ledger_corrupt = False
        self._skip_bak_once = False
        self.ledger = self._load_ledger_file(self.ledger_path)
        if self.ledger is None and os.path.isfile(self.ledger_path):
            # ledger.json exists but would not parse — NEVER fall through to
            # "no ledger" (that path offers a baseline, which would mark
            # never-copied camera files as imported). Use the .bak, loudly.
            if os.path.isfile(self.ledger_path + ".bak"):
                warn("ledger.json is unreadable — recovering from ledger.json.bak")
                self.ledger = self._load_ledger_file(self.ledger_path + ".bak")
                if self.ledger is not None:
                    # don't let the next save overwrite the good .bak with a
                    # copy of the corrupt main file (pass-2 finding)
                    self._skip_bak_once = True
            if self.ledger is None:
                self.ledger_corrupt = True   # both unreadable — callers must
                #                              refuse to baseline over this
        if self.ledger is not None:
            self.ledger.setdefault("files", {})
            self.ledger.setdefault("calibration", {})
            # a row that is not a record ("x": 1) would crash every command
            # that reads rows; set such rows aside (kept in the file under
            # malformedRows — rule 4 — never acted on) and say so once
            odd = [k for k, v in self.ledger["files"].items() if not isinstance(v, dict)]
            if odd:
                aside = self.ledger.setdefault("malformedRows", {})
                for k in odd:
                    aside[str(k)] = self.ledger["files"].pop(k)
                self._dirty = True
                warn(f"{len(odd)} row(s) in ledger.json are not records and are ignored "
                     f"(set aside under malformedRows): {', '.join(str(k) for k in odd[:5])}"
                     + (" …" if len(odd) > 5 else ""))
        raw = self._load_json(self.skiplist_path)
        if raw is None:
            self.skiplist = []
        elif not isinstance(raw, list):
            warn(f"{os.path.basename(self.skiplist_path)} is not a list of names "
                 f"({type(raw).__name__}) — the never-import list is empty until it is fixed")
            self.skiplist = []
        else:
            self.skiplist = [x for x in raw if isinstance(x, str)]
            dropped = [x for x in raw if not isinstance(x, str)]
            if dropped:
                warn(f"{len(dropped)} entry(ies) in {os.path.basename(self.skiplist_path)} are not "
                     f"names and are ignored: {', '.join(repr(x)[:40] for x in dropped[:5])}")
        self.custom_names = self._load_json(self.names_path)
        if isinstance(self.custom_names, dict):
            dropped = [k for k, v in self.custom_names.items()
                       if not (isinstance(k, str) and isinstance(v, str))]
            if dropped:
                for k in dropped:
                    self.custom_names.pop(k, None)
                warn(f"{len(dropped)} entry(ies) in {os.path.basename(self.names_path)} are not "
                     f"name → name and are ignored: {', '.join(repr(k)[:40] for k in dropped[:5])}")
        elif self.custom_names is not None:
            warn(f"{os.path.basename(self.names_path)} is not a table of names "
                 f"({type(self.custom_names).__name__}) — no custom names until it is fixed")
            self.custom_names = {}
        if self.custom_names is None:
            self.custom_names = {}
            legacy = self._load_json(LEGACY_CUSTOM_NAMES)
            if legacy:
                self.custom_names = dict(legacy)
                self._save_names()
                info(f"Migrated custom target names into {os.path.basename(self.names_path)}")

    @staticmethod
    def _load_json_quiet(path):
        try:
            with open(path, "r") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    @staticmethod
    def _load_json(path):
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            warn(f"Could not read {os.path.basename(path)}: {e}")
            return None

    def has_ledger(self):
        return self.ledger is not None

    def new_ledger(self):
        self.ledger = {"version": LEDGER_VERSION, "files": {}, "calibration": {}}
        self._dirty = True

    def ledger_too_new(self):
        """A ledger written by a newer importer is never written by this one:
        its rows may mean things this version doesn't know (1.5.3). Says so."""
        return refuse_newer_ledger(self.ledger)

    def save_ledger(self):
        if self.ledger is None:
            return
        if self.ledger_too_new():
            sys.exit(2)          # before the .bak too: both files stay as they are
        if getattr(self, "_skip_bak_once", False):
            self._skip_bak_once = False   # main file is corrupt — keep the
            #                               .bak that just saved us intact
            self._bak_copied = True
        elif os.path.isfile(self.ledger_path) and not getattr(self, "_bak_copied", False):
            # once per run (1.7.1 review): the .bak is the ledger as this run
            # found it, not a copy of the save a minute ago
            try:
                shutil.copy2(self.ledger_path, self.ledger_path + ".bak")
            except OSError:
                pass
            self._bak_copied = True
        _atomic_write_json(self.ledger_path, self.ledger)
        self._dirty = False
        self._last_save = time.monotonic()

    LEDGER_SAVE_EVERY_S = 60

    def save_ledger_if_due(self, every=None):
        """Save when there is something to save and LEDGER_SAVE_EVERY_S have
        passed since the last save (1.7.1 review: a long import or ship wrote
        the whole ledger, and a .bak, every target or every 50 frames). The
        caller still saves at the end."""
        every = self.LEDGER_SAVE_EVERY_S if every is None else every
        if self._dirty and time.monotonic() - getattr(self, "_last_save", 0.0) >= every:
            self.save_ledger()

    def _save_names(self):
        _atomic_write_json(self.names_path, self.custom_names)

    def save_skiplist(self):
        _atomic_write_json(self.skiplist_path, self.skiplist)

    # ── history ──────────────────────────────────────────────────────────
    def history_event(self, event, **fields):
        rec = {"v": HISTORY_VERSION, "ts": now_stamp(), "event": event}
        rec.update(fields)
        try:
            with open(self.history_path, "a") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError as e:
            warn(f"history write failed: {e}")

    def history_tail(self, n=6):
        try:
            with open(self.history_path, "r") as f:
                lines = f.readlines()
            return [json.loads(x) for x in lines[-n:]]
        except Exception:
            return []

    # ── ledger queries ───────────────────────────────────────────────────
    # Seestar paths REPEAT across units: "MyWorks/M 31_sub/<stamp>.fit" exists
    # on every Seestar, and two units shooting one target stamp some subs in
    # the same second — at the same size when the sensors match. A row keyed
    # by path alone let the second camera's frame read "already imported"
    # (never copied, then cleared as SAFE), or overwrite the first camera's
    # row (1.4.3 review BLOCKER H1). So a Seestar row belongs to ONE camera:
    # the plain key stays with whichever camera got there first (camera-less
    # rows are grandfathered to the S30 Pro, as everywhere else), and another
    # camera's row for the same path lives under "<path>|cam=<camera>".
    def key_for(self, relpath, camera=None):
        if camera is None or not self.ledger:
            return relpath
        files = self.ledger["files"]
        q = relpath + CAMERA_KEY_SEP + camera
        if q in files:
            return q
        e = files.get(relpath)
        if e is None or _row_camera(e) in (None, camera):
            return relpath
        return q

    def file_entry(self, relpath, camera=None):
        if not self.ledger:
            return None
        return self.ledger["files"].get(self.key_for(relpath, camera))

    def is_imported(self, relpath, size, camera=None):
        """Returns 'yes' | 'no' | 'mismatch'. Pass the Seestar camera for
        Seestar files — without it a same-named frame from another unit
        would count."""
        e = self.file_entry(relpath, camera)
        if e is None:
            return "no"
        if e.get("size") not in (None, size):
            return "mismatch"
        return "yes"

    def max_day_number(self, target, device="asiair", camera=None,
                       by_display=False):
        """Highest Day number the ledger knows for a target (survives the
        folders being archived off-disk). by_display matches the displayName
        field instead of target — Milky Way sessions all share the target
        'MilkyWay' but number their Days per paired-DSO display folder."""
        best = 0
        if not self.ledger:
            return 0
        field = "displayName" if by_display else "target"
        for e in self.ledger["files"].values():
            if e.get("device", "asiair") != device:
                continue   # each camera numbers its own Days
            if camera is not None and \
                    e.get("camera", "ZWO Seestar S30 Pro") != camera:
                continue   # ...and each SEESTAR its own, too
            if e.get(field) == target and isinstance(e.get("dayNumber"), int):
                best = max(best, e["dayNumber"])
        return best

    def add_file(self, relpath, **fields):
        # A copy made without a checksum is size-checked only — never
        # "verified", so the SAFE gate cannot clear its source (H10).
        if fields.get("origin") == "import" and fields.get("verifiedAtImport") \
                and not fields.get("sha256"):
            fields["verifiedAtImport"] = False
            fields["checksumSkipped"] = True
        cam = fields.get("camera") if fields.get("device") == "seestar" else None
        self.ledger["files"][self.key_for(relpath, cam)] = fields
        self._dirty = True

    def add_calibration(self, relpath, **fields):
        self.ledger["calibration"][relpath] = fields
        self._dirty = True

    def cal_entry(self, relpath):
        return self.ledger["calibration"].get(relpath) if self.ledger else None

    def mark_cleared(self, camera_relpaths, device="asiair", camera=None):
        """Flag ledger entries (for ONE device) whose files vanished from that
        camera. An EMPTY scan never clears anything (half-mount safety), and a
        scan of one camera never touches the other's entries. With two
        Seestars, `camera` narrows further: the S30's scan must not flag the
        S30 Pro's still-on-camera files (entries without a recorded camera
        are grandfathered to the S30 Pro, the only Seestar before 2026-08-18)."""
        if not camera_relpaths:
            return {}
        newly = defaultdict(int)
        stamp = now_stamp()
        for relpath, e in self.ledger["files"].items():
            if e.get("device", "asiair") != device:
                continue
            if camera is not None and \
                    e.get("camera", "ZWO Seestar S30 Pro") != camera:
                continue
            on_camera = ledger_relpath(relpath) in camera_relpaths
            if not on_camera and not e.get("clearedFromCamera"):
                e["clearedFromCamera"] = True
                e["clearedNoticedAt"] = stamp
                newly[e.get("target", "?")] += 1
                self._dirty = True
            elif on_camera and e.get("clearedFromCamera"):
                # back on the camera (a half-read card, a folder that was
                # unreadable last time): no longer only on this computer
                # (1.7.1 review)
                e["clearedFromCamera"] = False
                e["reappearedAt"] = stamp
                self._dirty = True
        for relpath, e in self.ledger["calibration"].items():
            if device != "asiair":
                break
            if relpath not in camera_relpaths and not e.get("clearedFromCamera"):
                e["clearedFromCamera"] = True
                e["clearedNoticedAt"] = stamp
                self._dirty = True
            elif relpath in camera_relpaths and e.get("clearedFromCamera"):
                e["clearedFromCamera"] = False
                e["reappearedAt"] = stamp
                self._dirty = True
        for target, count in newly.items():
            self.history_event("cleared-noticed", target=target, frames=count)
        return dict(newly)

    def seestar_seen(self, scan_s):
        """Bookkeeping after a Seestar scan, under the lock: flag this camera's
        rows whose files have gone (mark_cleared — never on a GUESSED identity,
        which would flag the real camera's frames, H7), and settle discard
        records left 'stillOnCamera' by a crash mid-discard: the file is either
        still there or it is not (H5)."""
        if not scan_s or not self.ledger:
            return
        vol, camera = scan_s["volume"], scan_s["camera"]
        if scan_s.get("incomplete"):
            warn("the camera could not be read completely; nothing was marked cleared")
        elif not scan_s.get("identityGuessed"):
            self.mark_cleared(scan_s["relpaths"], device="seestar", camera=camera)
        for rec in (self.ledger.get("discarded") or {}).values():
            if rec.get("stillOnCamera") and rec.get("camera") == camera \
                    and rec.get("relpath") and os.path.isdir(os.path.join(vol, "MyWorks")) \
                    and not os.path.exists(os.path.join(vol, rec["relpath"])):
                rec["stillOnCamera"] = False
                rec["goneNoticedAt"] = now_stamp()
                self._dirty = True

    # ── mirror publish ───────────────────────────────────────────────────
    def publish_mirror(self):
        try:
            generate_dashboard(self)
        except Exception as e:
            warn(f"dashboard generation failed: {e}")
        _confine(MIRROR_DIR, "the mirror publish")
        ok, owner = mirror_owner_ok(MIRROR_DIR, claim=True)
        if not ok:
            warn(f"The mirror folder {MIRROR_DIR} belongs to another computer "
                 f"({owner.get('host', '?')}, {owner.get('platform', '?')}) — NOT published. "
                 f"Give this machine its own ASIAIR_MIRROR folder in config.json (or, if "
                 f"this IS that computer after a rebuild, run --restore-ledger).")
            return False
        try:
            os.makedirs(MIRROR_DIR, exist_ok=True)
            for src in [self.ledger_path, self.history_path, self.skiplist_path,
                        self.names_path, self.report_path,
                        os.path.join(STATE_DIR, "dashboard.html")]:
                if src == self.ledger_path and self._load_json_quiet(src) is None:
                    # never publish an unreadable ledger over the mirror —
                    # the mirror is the one copy that can restore it (H8)
                    warn("ledger.json does not parse — the mirror copy was NOT "
                         "overwritten.")
                    continue
                if os.path.isfile(src):
                    dst = os.path.join(MIRROR_DIR, os.path.basename(src))
                    tmp = dst + ".tmp"
                    shutil.copy2(src, tmp)
                    os.replace(tmp, dst)
            meta = {
                "schemaVersions": {"ledger": LEDGER_VERSION, "history": HISTORY_VERSION},
                "lastRunAt": now_stamp(),
                "lastPublishAt": now_stamp(),
                "fileCount": len(self.ledger["files"]) if self.ledger else 0,
                "calibrationCount": len(self.ledger["calibration"]) if self.ledger else 0,
            }
            _atomic_write_json(os.path.join(MIRROR_DIR, "meta.json"), meta)
            debug(f"mirror published → {MIRROR_DIR}")
            return True
        except OSError as e:
            warn(f"Mirror publish failed (will retry next run): {e}")
            return False

    def restore_from_mirror(self):
        m_ledger = os.path.join(MIRROR_DIR, "ledger.json")
        if not os.path.isfile(m_ledger):
            error("No mirror ledger found — nothing to restore from.")
            return False
        if refuse_newer_ledger(self._load_json_quiet(m_ledger)):
            # a newer importer's ledger is never restored by this one: stop
            # before anything is copied, here or by the import that asked (U3)
            sys.exit(2)
        ok, owner = mirror_owner_ok(MIRROR_DIR)
        if not ok:
            # Another machine's ledger describes copies on THAT machine; as
            # this one's it would let the SAFE clear trust files not here.
            # But this may BE that machine, rebuilt — so ask, never assume.
            warn(f"This mirror was published by {owner.get('host', '?')} "
                 f"({owner.get('platform', '?')}), not by this computer's importer.")
            warn("Restore it ONLY if this is that same computer after a rebuild or "
                 "rename. Another machine's ledger describes copies that are not here.")
            if owner.get("platform") not in (None, PLATFORM):
                error("It came from a different kind of computer — not restored.")
                return False
            if safe_input("Is this that computer, rebuilt? [y/N] ", default="n").lower() != "y":
                info("Not restored.")
                return False
            try:
                with open(os.path.join(STATE_DIR, "machine.json"), "w") as f:
                    json.dump({"id": owner["id"], "platform": PLATFORM,
                               "host": socket.gethostname(),
                               "adoptedFrom": owner.get("host")}, f, indent=1)
            except OSError as e:
                error(f"Could not adopt the mirror's identity: {e}")
                return False
        meta = self._load_json(os.path.join(MIRROR_DIR, "meta.json")) or {}
        info(f"Mirror found: last run {meta.get('lastRunAt', 'unknown')}, "
             f"{meta.get('fileCount', '?')} light frames, "
             f"{meta.get('calibrationCount', '?')} calibration frames")
        for ev in self.history_tail(4):
            log(f"recent event: {ev.get('ts')} {ev.get('event')} {ev.get('target', '')}")
        warn("Restoring an OLD mirror can re-import anything captured since it was published.")
        resp = safe_input("Restore local state from this mirror? [y/N] ", default="n")
        if resp.lower() != "y":
            info("Restore cancelled.")
            return False
        for name in ["ledger.json", "history.jsonl", "skiplist.json", "custom-names.json"]:
            src = os.path.join(MIRROR_DIR, name)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(STATE_DIR, name))
        self.load()
        self.history_event("restored-from-mirror", mirrorLastRunAt=meta.get("lastRunAt"))
        success("Local state restored from mirror.")
        return True


# ── Lockfile ─────────────────────────────────────────────────────────────────

LOCK_PATH = os.path.join(STATE_DIR, "import.lock")

# What Brett reads when the lock is held, by what holds it: the same words
# from the command line and on the panel's banner (1.5.3)
LOCK_HOLDER_TEXT = {"panel": "The panel is busy right now",
                    "ship": "The ship to the archive is running right now",
                    "starfront-pull": "A pull from the Starfront telescope is running right now"}

def lock_busy_text(what):
    """'The panel is busy right now', 'Another import is already running', ..."""
    return LOCK_HOLDER_TEXT.get(what) or f"Another {what} is already running"

LOCK_STALE_S = 24 * 3600     # a lock older than this is a leftover, whoever holds its pid

def acquire_lock(what="import"):
    """`what` holds it: import / ship / panel / clear / discard (1.5.3)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    if os.path.isfile(LOCK_PATH):
        try:
            with open(LOCK_PATH) as f:
                data = json.load(f)
            pid = int(data.get("pid", 0))
            if not pid_alive(pid):
                raise ProcessLookupError(pid)
            try:
                began = datetime.strptime(str(data.get("started")), "%Y-%m-%dT%H%M%S")
            except (TypeError, ValueError):
                began = None
            if began is not None and (datetime.now() - began).total_seconds() > LOCK_STALE_S:
                # a day-old lock is a leftover whose process number another
                # program now has (1.7.1 review), never a run still going
                raise ProcessLookupError(pid)
            what = data.get("what") or "import"
            error(lock_busy_text(what) + f" (pid {pid}, started {data.get('started')}).")
            error("Wait for it to finish, or delete the lock file if it crashed:")
            error(lock_clear_hint(LOCK_PATH))
            return False
        except (OSError, ValueError, json.JSONDecodeError):
            warn("Stale lock file found — clearing it.")
            try:
                os.remove(LOCK_PATH)
            except OSError:
                pass
    try:
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        # two starters raced for the lock this instant — the other one won
        error("Another import grabbed the lock just now — try again in a moment.")
        return False
    try:
        host = socket.gethostname()
    except OSError:
        host = "?"
    with os.fdopen(fd, "w") as f:
        json.dump({"pid": os.getpid(), "started": now_stamp(), "what": what, "host": host}, f)
    return True

def release_lock():
    try:
        os.remove(LOCK_PATH)
    except OSError:
        pass


# ── Who runs this machine: the web version or the FITs Importer App (1.5.3) ──
# Only the app writes this record; the engine reads it, and archives a stale
# one (never deletes it). The web watchers and installers step aside for "app".

APP_OWNER_FILE = os.path.join(STATE_DIR, "app-takeover.json")

def app_owner_state():
    """("app", record) while the app that took over is on disk; ("stale",
    record) when it was trashed without handing back; ("web", None) otherwise,
    an unreadable record, or one whose appPath isn't absolute, included."""
    try:
        with open(APP_OWNER_FILE, encoding="utf-8-sig") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return "web", None
    if not isinstance(rec, dict) or rec.get("owner") != "app":
        return "web", None
    path = rec.get("appPath")
    if not (isinstance(path, str) and os.path.isabs(path)):
        # a relative path would mean one thing to the installer (run from
        # the home folder) and another to the watcher (run from /): only an
        # absolute one counts, the same everywhere
        return "web", None
    return ("app" if os.path.exists(path) else "stale"), rec

def app_owner():
    """The app's record while it owns this machine, else None."""
    owner, rec = app_owner_state()
    return rec if owner == "app" else None

def archive_stale_owner():
    """Rename the record aside as app-takeover.handed-back-<stamp>.json (never
    over another). Returns the new name."""
    stamp, n = now_stamp(), 1
    name = f"app-takeover.handed-back-{stamp}.json"
    while os.path.exists(os.path.join(STATE_DIR, name)):
        n += 1
        name = f"app-takeover.handed-back-{stamp}-{n}.json"
    os.rename(APP_OWNER_FILE, os.path.join(STATE_DIR, name))
    return name


# ═══════════════════════════════════════════════════════════════════════════
# EQUIPMENT / NAMES
# ═══════════════════════════════════════════════════════════════════════════

def load_equipment_scope_lookup():
    """equipment.json may extend SCOPE_LOOKUP for future scopes.
    Built-in names win for known focal lengths (receipt-folder stability)."""
    lookup = dict(SCOPE_LOOKUP)
    try:
        with open(EQUIPMENT_JSON) as f:
            eq = json.load(f)
        for t in eq.get("telescopes", []):
            fl = t.get("fitsFocalLen")
            if isinstance(fl, (int, float)) and int(fl) not in lookup:
                name = t.get("name", "").split(" ")
                lookup[int(fl)] = " ".join(name[:2]) if len(name) >= 2 else t.get("name", "Unknown Scope")
    except Exception:
        pass
    try:
        o = other_record()          # the other computer's table fills the gaps (1.7.1)
        if o:
            for fl, name in o.equipment.items():
                lookup.setdefault(fl, name)
    except Exception:
        pass
    return lookup

def scope_from_focallen(focal_length, lookup):
    if focal_length:
        for known_fl, name in lookup.items():
            if abs(focal_length - known_fl) <= FOCALLEN_TOLERANCE:
                return name
    return "Unknown Scope"

def ask_typed(prompt, expect):
    """Typed confirmation for irreversible actions. True ONLY when the answer
    is exactly `expect`. Panel: a danger card with a text box (kind "typed").
    Terminal: input(). Piped/headless: always False — the safe default."""
    if PROMPT_FN is not None:
        try:
            r = PROMPT_FN({"kind": "typed", "prompt": prompt, "expect": expect,
                           "default": ""})
        except Exception:
            r = None
        return r is not None and str(r).strip() == expect
    return safe_input(prompt, default="").strip() == expect

def ask_target_name(catalog_name):
    """Ask for an unknown target's name. Panel question in app mode, macOS
    dialog otherwise. Timeout/cancel returns (None, False); explicit skip
    returns ("", True); a name returns (name, True)."""
    if PROMPT_FN is not None:
        try:
            r = PROMPT_FN({"kind": "text",
                           "prompt": f"The camera folder is named '{catalog_name}'. "
                                     f"What is this target? (leave blank to keep the name)",
                           "default": ""})
        except Exception:
            r = None
        if r is None:
            return None, False
        r = str(r).strip()
        return (r, True) if r else ("", True)
    if TEST_ROOT:
        _test_record("dialog", name=catalog_name)   # = headless: skip for this run
        return None, False
    if not IS_MAC:
        # Windows/Linux Terminal: ask in the console; headless = skip for now
        if not sys.stdin or not sys.stdin.isatty():
            return None, False
        try:
            r = input(f"The camera folder is named '{catalog_name}'. What is this "
                      f"target? (blank = keep the name, '-' = never ask again): ").strip()
        except EOFError:
            return None, False
        return ("", True) if r == "-" else ((r, True) if r else (None, False))
    script = (
        'on run argv\n'
        'set catName to item 1 of argv\n'
        'set theResult to display dialog '
        '"The ASIAir target folder is named:\\n\\n   " & catName & "\\n\\n'
        'What is this target? (e.g. Squid Nebula)\\n'
        'Leave blank to keep the folder name as-is." '
        'default answer "" buttons {"Skip", "Save Name"} default button "Save Name" '
        'with title "Unknown Target Name" with icon note\n'
        'if button returned of theResult is "Save Name" then\n'
        '    return "NAME:" & text returned of theResult\n'
        'else\n'
        '    return "SKIP:"\n'
        'end if\n'
        'end run'
    )
    try:
        result = subprocess.run(["osascript", "-e", script, "--", catalog_name],
                                capture_output=True, text=True, timeout=120)
        out = result.stdout.strip()
        if out.startswith("NAME:"):
            return out[5:].strip(), True
        if out.startswith("SKIP:"):
            return "", True
    except (subprocess.TimeoutExpired, OSError):
        pass
    return None, False

_session_skipped_names = set()
_DSO_NAMES_CI = {k.lower(): v for k, v in DSO_NAMES.items()}
_NAME_STOPWORDS = {"the", "a", "an", "of"}

def _name_key(s):
    return " ".join(t for t in re.findall(r"[a-z0-9]+", s.lower())
                    if t not in _NAME_STOPWORDS)

_BAD_NAME_CHARS = set('/\\:<>"|?*')

def clean_target_name(name):
    """A typed target name becomes a FOLDER on this Mac and on the PC archive,
    so it must be a plain name: no path separators, no '..', nothing Windows
    cannot store, no control characters (1.4.3 review finding V3). Returns
    the tidied name, or None when it cannot be used."""
    name = " ".join(str(name or "").split())
    if len(name) > 80:
        name = name[:80].rstrip()     # a folder name this long trips Windows' path limit (1.7.1 review)
    if not name or name.startswith(".") \
            or any(c in _BAD_NAME_CHARS or ord(c) < 32 for c in name):
        return None
    return name

def get_display_name(state, catalog_name, ask=True, dry_run=False):
    common = DSO_NAMES.get(catalog_name) or _DSO_NAMES_CI.get(catalog_name.lower(), "")
    if common:
        return f"{catalog_name} - {common}"
    if catalog_name in state.custom_names:
        custom = state.custom_names[catalog_name]
        if custom and clean_target_name(custom) is None:
            custom = ""   # a hostile or hand-edited name never becomes a path
        if custom:
            ck, nk = _name_key(catalog_name), _name_key(custom)
            if ck == nk or ck in nk:
                return custom          # folder name already IS the name — no doubling
            if nk in ck:
                return catalog_name
            return f"{catalog_name} - {custom}"
        return catalog_name
    other = other_record()
    if other and catalog_name in other.names:
        # the other computer already answered this question (1.7.1): one
        # object, one name, one folder on the archive. Its answer is adopted
        # into this computer's own names file, so it stays stable here.
        custom = other.names[catalog_name]
        if custom and clean_target_name(custom) is not None:
            state.custom_names[catalog_name] = clean_target_name(custom)
            if ask and not dry_run:                 # a scan or a dry run writes nothing
                state._save_names()
                info(f"Using the {other.machine}'s name: {catalog_name} → {custom}")
            return get_display_name(state, catalog_name, ask=False)
        if custom == "":
            state.custom_names[catalog_name] = ""      # skipped there, skipped here
            if ask and not dry_run:
                state._save_names()
            return catalog_name
    if catalog_name in _session_skipped_names or not ask or dry_run:
        return catalog_name
    info(f"Unknown target: {catalog_name}")
    name, explicit = ask_target_name(catalog_name)
    if name and clean_target_name(name) is None:
        warn(f"'{name}' can't be used as a folder name (no / \\ : < > \" | ? * or "
             f"leading dot). Keeping '{catalog_name}' for this run.")
        name, explicit = None, False
    if name:
        name = clean_target_name(name)
        state.custom_names[catalog_name] = name
        state._save_names()
        success(f"Saved name: {catalog_name} → {name}")
        return get_display_name(state, catalog_name, ask=False)
    if explicit:
        # Explicit Skip click → remember permanently (spec §9.3)
        state.custom_names[catalog_name] = ""
        state._save_names()
    else:
        # Timeout / cancel / headless → skip for this run only
        _session_skipped_names.add(catalog_name)
    return catalog_name

MOSAIC_RE = re.compile(r"^(.+)_(\d+-\d+)$")

def display_name_for(state, folder_name, ask=False, dry_run=False):
    """Display name for ANY camera folder, resolving mosaic panels through
    their base target (report/scan/dashboard parity with the import path)."""
    m = MOSAIC_RE.match(folder_name)
    if m:
        base = get_display_name(state, m.group(1), ask=ask, dry_run=dry_run)
        return f"{base} · {m.group(2)}"
    return get_display_name(state, folder_name, ask=ask, dry_run=dry_run)


# ═══════════════════════════════════════════════════════════════════════════
# FILE OPERATIONS
# ═══════════════════════════════════════════════════════════════════════════

def _hash_stream(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def _hash_dest_uncached(path):
    """Hash destination, bypassing page cache where the OS supports it."""
    h = hashlib.sha256()
    f = open(path, "rb")
    try:
        try:
            import fcntl
            if hasattr(fcntl, "F_NOCACHE"):
                fcntl.fcntl(f.fileno(), fcntl.F_NOCACHE, 1)
        except Exception:
            pass
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    finally:
        f.close()
    return h.hexdigest()

def sha256_of(path, bufsize=8*1024*1024):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(bufsize), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_file_verified(src, dst, checksum=True, partial_suffix=".partial", progress=None):
    """Copy src→dst crash-safely: write .partial, verify, rename.
    Returns (sha256_or_None, size). Raises on failure (partial removed).
    The ship names its partials per machine, so two computers filing the same
    frame into the archive can never write into one .partial.
    `progress` (the Starfront pull, 1.11): called with the bytes of each
    block as it is written, so a caller can tell a copy that has stopped
    moving; an exception it raises stops the copy like any other failure
    (the partial is removed). Nothing else about the copy changes."""
    dst = _win_long(dst)
    partial = dst + partial_suffix
    src_hash = hashlib.sha256() if checksum else None
    size = 0
    try:
        with open(src, "rb") as fin, open(partial, "wb") as fout:
            for chunk in iter(lambda: fin.read(1024 * 1024), b""):
                fout.write(chunk)
                size += len(chunk)
                if src_hash:
                    src_hash.update(chunk)
                if progress is not None:
                    progress(len(chunk))
            fout.flush()
            os.fsync(fout.fileno())
        shutil.copystat(src, partial)
        dst_size = os.path.getsize(partial)
        if dst_size != size:
            raise IOError(f"size mismatch after copy ({dst_size} != {size})")
        sha = None
        if checksum:
            sha = src_hash.hexdigest()
            dst_sha = _hash_dest_uncached(partial)
            if dst_sha != sha:
                raise IOError("checksum mismatch after copy")
        os.replace(partial, dst)
        preserve_creation_time(src, dst)
        return sha, size
    except Exception:
        try:
            os.remove(partial)
        except OSError:
            pass
        raise

_SETFILE = shutil.which("SetFile") if IS_MAC else None   # Xcode's tool; absent on many Macs

def preserve_creation_time(src, dst):
    """macOS: give the copy the original's creation date. The date comes from
    os.stat (st_birthtime; the `stat -f %B` subprocess only when Python has
    no birth time), and SetFile is looked up once: without it nothing is run
    per frame (1.7.1 review)."""
    if not IS_MAC or not _SETFILE:
        return   # Windows keeps the copy's own creation time; mtime is preserved
    try:
        birth = getattr(os.stat(src), "st_birthtime", None)
        if birth is None:
            result = subprocess.run(["stat", "-f", "%B", src], capture_output=True, text=True)
            if result.returncode == 0 and result.stdout.strip().isdigit():
                birth = int(result.stdout.strip())
        if birth:
            dt = datetime.fromtimestamp(int(birth))
            subprocess.run([_SETFILE, "-d", dt.strftime("%m/%d/%Y %H:%M:%S"), dst],
                           capture_output=True)
    except Exception:
        pass

def hardlink_or_copy(src, dst, checksum=True):
    """Hardlink (same volume, free) or verified copy. Returns ('link'|'copy', sha, size)."""
    try:
        os.link(src, dst)
        return "link", None, os.path.getsize(dst)
    except OSError:
        sha, size = copy_file_verified(src, dst, checksum=checksum)
        return "copy", sha, size

def tag_purple(folder_path):
    """Finder's purple "done" tag — a macOS nicety with no Windows
    equivalent (NTFS has no Finder labels); the ledger is the real record."""
    if TEST_ROOT:
        _test_record("tag", path=folder_path)
        return
    if not IS_MAC:
        return
    folder_path = folder_path.rstrip("/")
    try:
        subprocess.run(
            ["osascript", "-e", "on run argv",
             "-e", 'tell application "Finder" to set label index of '
                   '(POSIX file (item 1 of argv) as alias) to 5',
             "-e", "end run", "--", folder_path],
            capture_output=True, timeout=15,
        )
    except Exception:
        pass

def documents_under_icloud():
    """Preflight: is the import folder under a cloud sync that can evict files
    or break hardlinks: iCloud Desktop & Documents on the Mac, OneDrive's
    folder redirection on Windows (1.7.1)."""
    docs = os.path.realpath(os.path.expanduser("~/Documents"))
    if "com~apple~CloudDocs" in docs or "Mobile Documents" in docs:
        return True
    if IS_WINDOWS:
        for p in (DEST_DIR, LIBRARY_DIR):
            try:
                if "onedrive" in os.path.realpath(p).lower():
                    return True
            except OSError:
                pass
    return False


# ═══════════════════════════════════════════════════════════════════════════
# CAMERA SCAN
# ═══════════════════════════════════════════════════════════════════════════

def camera_relpath(path):
    return _rel(path, ASIAIR_VOLUME)

def _cam_listdir(d, what):
    """os.listdir on a camera folder. A camera that stops answering half-way
    (unplugged, a card reader that dropped) used to be a traceback; it is the
    same clean refusal the identity check makes, which every scan path
    already handles (1.7.1 review)."""
    try:
        return os.listdir(d)
    except OSError as e:
        raise RuntimeError(f"the {what} stopped answering while it was being read "
                           f"(unplugged?) — plug it back in and scan again") from e

class _UnplugWatch:
    """Spots a camera that stopped answering during an import (1.7.1 review):
    its volume is no longer a folder after a copy failed, or three copies in a
    row failed with an OS error. Said once, in plain words. A failed copy never
    reaches the ledger (the row is added after the verified copy), so nothing
    that failed is marked imported."""
    def __init__(self, vol, label):
        self.vol, self.label, self.run, self.gone = vol, label, 0, False

    def ok(self):
        self.run = 0

    def failed(self, exc):
        """After a failed copy: True when the camera is gone (stop copying)."""
        if self.gone:
            return True
        if not isinstance(exc, OSError):
            self.run = 0
            return False
        self.run += 1
        if not os.path.isdir(self.vol) or self.run >= 3:
            self.gone = True
            warn(f"The {self.label} stopped answering (unplugged?) — nothing that failed is "
                 f"marked imported; plug it back in and run the import again")
        return self.gone

def scan_camera(state):
    """Walk the camera. Returns dict with targets, calibration, relpath set, disk usage.
    `incomplete` is True when a folder or file could not be read: the caller
    then marks nothing cleared. `light_unparseable` names lights whose file
    names this tool can't read (they import by their FITS headers)."""
    targets = []
    all_relpaths = set()
    walk_errors = []                # OSErrors os.walk met, and files it could not size
    light_unparseable = []
    other = other_record()          # the other computer's record (1.7.1), or None

    for source_subdir in SOURCE_SUBDIRS:
        source_dir = os.path.join(ASIAIR_VOLUME, source_subdir)
        if not os.path.isdir(source_dir):
            continue
        source_label = source_subdir.split("/")[0]
        for entry in sorted(_cam_listdir(source_dir, "ASIAir")):
            tdir = os.path.join(source_dir, entry)
            if not os.path.isdir(tdir) or entry.startswith("."):
                continue
            files = []
            for root, _dirs, fnames in os.walk(tdir, onerror=walk_errors.append):
                for fname in fnames:
                    low = fname.lower()
                    if low.endswith((".fit", ".fits")) and "_thn." not in low:
                        fpath = os.path.join(root, fname)
                        rel = camera_relpath(fpath)
                        all_relpaths.add(rel)      # before the size: a file that is there
                        #                            but unreadable is not "gone" (1.7.1 review)
                        try:
                            fsize = os.path.getsize(fpath)
                        except OSError as e:
                            walk_errors.append(e)
                            continue
                        if parse_light_filename(fname) is None:
                            light_unparseable.append(f"{entry}/{fname}")
                        files.append({"path": fpath, "relpath": rel,
                                      "filename": fname, "size": fsize})
            if not files:
                continue
            new = [f for f in files if state.has_ledger()
                   and state.is_imported(f["relpath"], f["size"]) != "yes"]
            if not state.has_ledger():
                new = list(files)
            # ...minus what the other computer already imported and verified:
            # not new here, shown as backed up by it (never a proof for a clear)
            elsewhere = []
            if other and new:
                keep = []
                for f in new:
                    hit = other.backed_up(f["relpath"], f["size"])
                    if hit:
                        f["other"] = hit
                        elsewhere.append(f)
                    else:
                        keep.append(f)
                new = keep
            integration = 0.0
            for f in new:
                p = parse_light_filename(f["filename"])
                if p:
                    integration += p["exposure_seconds"]
            targets.append({
                "name": entry,
                "source_label": source_label,
                "dir": tdir,
                "files": files,
                "new": new,
                "new_bytes": sum(f["size"] for f in new),
                "total_bytes": sum(f["size"] for f in files),
                "integration_s": integration,
                "skipped": entry in state.skiplist,
                "elsewhere": elsewhere,
                "elsewhere_bytes": sum(f["size"] for f in elsewhere),
                "elsewhere_archived": sum(1 for f in elsewhere if f["other"].get("archived")),
                # frames of this folder that THIS computer's ledger holds (not
                # new here, not the other computer's), for the panel's pill
                "imported_here": len(files) - len(new) - len(elsewhere),
                "elsewhere_machine": other.machine if other else None,
                "other_skip": bool(other and entry in other.skiplist and entry not in state.skiplist),
            })

    calibration = []
    cal_unparseable = []
    autorun = os.path.join(ASIAIR_VOLUME, AUTORUN_DIR)
    if os.path.isdir(autorun):
        for subdir in ["Bias", "Dark", "Flat"]:
            cdir = os.path.join(autorun, subdir)
            if not os.path.isdir(cdir):
                continue
            for fname in sorted(_cam_listdir(cdir, "ASIAir")):
                low = fname.lower()
                if "_thn." in low or fname.startswith("._") or fname == ".DS_Store":
                    continue
                if not low.endswith(".fit"):
                    # A stray non-FITS file in Autorun is a file this tool can
                    # never prove backed up — it must weigh on the verdict too
                    cal_unparseable.append(f"{subdir}/{fname}")
                    continue
                parsed = parse_calibration_filename(fname)
                if not parsed:
                    # These never enter the Library, so they must also weigh
                    # against any "SAFE TO CLEAR" verdict on Autorun/
                    cal_unparseable.append(f"{subdir}/{fname}")
                    debug(f"unparseable calibration name skipped: {fname}")
                    continue
                fpath = os.path.join(cdir, fname)
                rel = camera_relpath(fpath)
                all_relpaths.add(rel)
                try:
                    fsize = os.path.getsize(fpath)
                except OSError as e:
                    walk_errors.append(e)
                    continue
                parsed["source_path"] = fpath
                parsed["relpath"] = rel
                parsed["size"] = fsize
                parsed["other"] = other.library_has(rel, fsize) if other else None
                calibration.append(parsed)

    try:
        usage = shutil.disk_usage(ASIAIR_VOLUME)
        disk = {"total": usage.total, "used": usage.total - usage.free, "free": usage.free}
    except OSError:
        disk = None

    return {"targets": targets, "calibration": calibration,
            "cal_unparseable": cal_unparseable, "light_unparseable": light_unparseable,
            "relpaths": all_relpaths, "disk": disk, "incomplete": bool(walk_errors),
            "other": other.summary() if other else None}


# ═══════════════════════════════════════════════════════════════════════════
# CALIBRATION: INGEST-ALL LIBRARY + CONFIG-GATED MATCHING
# ═══════════════════════════════════════════════════════════════════════════

LIB_SUBDIR = {"Bias": "biases", "Dark": "darks", "Flat": "flats"}

def library_ingest_all(state, calibration, dry_run=False, checksum=True):
    """Every parseable calibration frame is backed up into the Library once."""
    ingested = 0
    degrade_links = documents_under_icloud()
    total = len(calibration)
    for idx, cal in enumerate(calibration):
        if not dry_run and total > 0:
            show_progress(idx + 1, total, label="Backing up calibration")
        entry = state.cal_entry(cal["relpath"])
        if entry is not None and entry.get("size") == cal["size"] and entry.get("libraryPath"):
            cal["library_path"] = os.path.join(LIBRARY_DIR, entry["libraryPath"])
            continue
        prior_origin = (entry or {}).get("origin")
        rel_lib = os.path.join(LIB_SUBDIR[cal["frame_type"]], cal["filename"])
        lib_path = os.path.join(LIBRARY_DIR, rel_lib)
        if dry_run:
            log(f"[dry-run] Would ingest {cal['filename']} → Library/{LIB_SUBDIR[cal['frame_type']]}/")
            cal["library_path"] = lib_path
            continue
        os.makedirs(os.path.dirname(lib_path), exist_ok=True)
        if os.path.isfile(lib_path) and os.path.getsize(lib_path) == cal["size"]:
            sha, size = None, cal["size"]
        else:
            try:
                sha, size = copy_file_verified(cal["source_path"], lib_path, checksum=checksum)
            except Exception as e:
                warn(f"Calibration ingest failed for {cal['filename']}: {e}")
                continue
        state.add_calibration(cal["relpath"], **{
            "filename": cal["filename"], "size": size, "sha256": sha,
            "frameType": cal["frame_type"], "camera": CAMERA_NAME,
            "gain": cal["gain_value"], "exposureSeconds": cal["exposure_seconds"],
            "filter": cal["filter"], "rotation": cal["rotation"],
            "libraryPath": rel_lib, "ingestedAt": now_stamp(),
            "verifiedAtImport": bool(sha), "linkedInto": [],
            **({"origin": prior_origin} if prior_origin else {}),
        })
        cal["library_path"] = lib_path
        ingested += 1
    if ingested:
        success(f"Calibration Library: ingested {ingested} new frame(s)"
                + (" (copies, not hardlinks — iCloud Documents detected)" if degrade_links else ""))
        state.history_event("calibration-ingest", frames=ingested)
    return ingested

def _closest_date_group(candidates, ref_dt):
    """Group by capture date, return the group whose midpoint is nearest ref_dt."""
    if not candidates:
        return []
    if ref_dt is None:
        return candidates
    groups = defaultdict(list)
    for c in candidates:
        key = c["capture_datetime"].strftime("%Y-%m-%d") if c["capture_datetime"] else "unknown"
        groups[key].append(c)
    dated = {k: v for k, v in groups.items() if k != "unknown"}
    if not dated:
        return candidates
    best_key, best_dist = None, None
    for key, members in dated.items():
        ts = [m["capture_datetime"] for m in members if m["capture_datetime"]]
        mid = min(ts) + (max(ts) - min(ts)) / 2
        dist = abs((mid - ref_dt).total_seconds())
        if best_dist is None or dist < best_dist:
            best_key, best_dist = key, dist
    return dated[best_key]

def _rot_delta(a, b):
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)

def match_calibration_group(group_info, calibration, loose=False, explain=None,
                            quiet=False):
    """Match calibration for one (filter, exposure) session group.
    group_info: gain(str), gain_value, exposure_seconds, sensor_temp, filter,
                rotation, focal_length, earliest_dt, latest_dt
    Returns {biases, darks, flats, warnings:[...]}"""
    warnings = []
    ref_dt = group_info.get("latest_dt") or group_info.get("earliest_dt")
    flat_window = timedelta(days=FLAT_WINDOW_DAYS)
    db_window = timedelta(days=DARKBIAS_WINDOW_DAYS)

    def in_window(cal, window):
        if cal["capture_datetime"] is None or ref_dt is None:
            return True
        return abs((cal["capture_datetime"] - ref_dt).total_seconds()) <= window.total_seconds()

    def note(cal, gate, detail, rejected):
        if explain is not None:
            explain.append({"file": cal["filename"], "type": cal["frame_type"],
                            "gate": gate, "detail": detail,
                            "result": "REJECT" if rejected else "pass"})

    biases, darks, flats = [], [], []
    prob_sets = {}
    for cal in calibration:          # clear stale probation marks from any
        cal.pop("_prob", None)       # earlier match run (preview or prior target)

    def prob_hit(cal, detail):
        cal["_prob"] = True   # marks this frame's set as questionable if chosen
        day = (cal["capture_datetime"].strftime("%Y-%m-%d")
               if cal["capture_datetime"] else "unknown date")
        key = (day, cal["exposure_seconds"], cal.get("filter") or "no filter", detail)
        prob_sets[key] = prob_sets.get(key, 0) + 1

    for cal in calibration:
        t = cal["frame_type"]
        if cal["gain"] != group_info["gain"]:
            note(cal, "gain", f"{cal['gain']} != {group_info['gain']}", True)
            continue
        note(cal, "gain", cal["gain"], False)
        if t == "Bias":
            if not in_window(cal, db_window):
                note(cal, "window", f">{DARKBIAS_WINDOW_DAYS}d", True); continue
            biases.append(cal)
        elif t == "Dark":
            if abs(cal["exposure_seconds"] - group_info["exposure_seconds"]) > EXPOSURE_TOLERANCE:
                note(cal, "exposure", f"{cal['exposure_seconds']}s vs {group_info['exposure_seconds']}s", True); continue
            temp = group_info.get("sensor_temp")
            if temp is not None and abs(cal["sensor_temp"] - temp) > DARK_TEMP_TOLERANCE:
                note(cal, "temp", f"{cal['sensor_temp']}C vs {temp}C", True); continue
            if not in_window(cal, db_window):
                note(cal, "window", f">{DARKBIAS_WINDOW_DAYS}d", True); continue
            darks.append(cal)
        elif t == "Flat":
            cal_filter = (cal.get("filter") or "").lower()
            t_filter = (group_info.get("filter") or "").lower()
            if cal_filter and t_filter and cal_filter != t_filter:
                note(cal, "filter", f"'{cal['filter']}' != '{group_info['filter']}'", True); continue
            if cal_filter and not t_filter:
                # A named-filter flat can never calibrate no-filter lights
                # (Lion run 2026-07-25: L-Ultimate flats were offered to a bare sensor)
                note(cal, "filter", f"'{cal['filter']}' flat vs no-filter lights", True); continue
            # FOCALLEN gate (required in v2, probation-aware)
            t_focal = group_info.get("focal_length")
            if t_focal is not None and not loose:
                cal_focal = read_fits_focallen(cal["source_path"])
                if cal_focal is None:
                    if CAL_GATES_PROBATION:
                        prob_hit(cal, "FOCALLEN unreadable")
                        note(cal, "focallen", "unreadable (probation pass)", False)
                    else:
                        note(cal, "focallen", "unreadable", True); continue
                elif abs(cal_focal - t_focal) > FOCALLEN_TOLERANCE:
                    note(cal, "focallen", f"{cal_focal} vs {t_focal}", True); continue
                else:
                    note(cal, "focallen", f"{cal_focal}", False)
            # Rotation gate (probation-aware, wraparound)
            t_rot = group_info.get("rotation")
            if t_rot is not None and cal.get("rotation") is not None and not loose:
                delta = _rot_delta(cal["rotation"], t_rot)
                if delta > ROTATION_TOLERANCE:
                    if CAL_GATES_PROBATION:
                        prob_hit(cal, f"rotation Δ{delta:.0f}° "
                                      f"({cal['rotation']:g}° vs lights {t_rot:g}°)")
                        note(cal, "rotation", f"Δ{delta:.1f}° (probation pass)", False)
                    else:
                        note(cal, "rotation", f"Δ{delta:.1f}°", True); continue
                else:
                    note(cal, "rotation", f"Δ{delta:.1f}°", False)
            if not in_window(cal, flat_window):
                note(cal, "window", f">{FLAT_WINDOW_DAYS}d", True); continue
            flats.append(cal)

    # One aggregated probation line per flat SET (the Lion run produced 400
    # per-frame lines — per-frame detail lives in --explain-cal instead)
    for (day, exp, filt, detail), n in sorted(prob_sets.items()):
        warnings.append(f"probation: {n}-frame flat set ({exp:g}s, {filt}, {day}): "
                        f"{detail} — would be REJECTED once gates harden")

    biases = _closest_date_group(biases, ref_dt)
    darks = _closest_date_group(darks, ref_dt)
    flats = _closest_date_group(flats, ref_dt)

    # Flat age transparency + questionable-set assessment (feeds the ask-gate)
    flats_age = None
    flats_questionable = False
    if flats and ref_dt:
        ages = [abs((f["capture_datetime"] - ref_dt).days)
                for f in flats if f["capture_datetime"]]
        if ages:
            age = min(ages)
            flats_age = age
            rot = flats[0].get("rotation")
            if not quiet:
                info(f"Flats: {len(flats)} frames — shot {age} day(s) from this session"
                     + (f", rotation {rot}°" if rot is not None else "")
                     + (f", {flats[0]['filter']}" if flats[0].get("filter") else ""))
            if age > FLAT_STALENESS_WARN_DAYS:
                warnings.append(f"flats are {age} days old — consider shooting fresh flats "
                                f"for this configuration")
    if flats and (any(f.get("_prob") for f in flats)
                  or (flats_age is not None and flats_age > FLAT_STALENESS_WARN_DAYS)):
        flats_questionable = True
    if not flats:
        cfg = (f"{group_info.get('scope', 'scope?')} + "
               f"{group_info.get('filter') or 'no filter'}"
               + (f" + rotation {group_info.get('rotation')}°" if group_info.get("rotation") is not None else ""))
        warnings.append(f"no flats match this configuration ({cfg}) — session will import "
                        f"without flats; shoot flats and re-run to link them in")

    return {"biases": biases, "darks": darks, "flats": flats, "warnings": warnings,
            "flatsQuestionable": flats_questionable, "flatsAge": flats_age}

# ── Panel pre-consent (Brett, 2026-08-09) ───────────────────────────────────
# The panel's scan card shows which calibration SET pairs with which target and
# lets Brett confirm each pairing with a checkbox before the import runs.
# CAL_DECISIONS carries those ticks: {target_name: {cal_set_key: bool}}.
# CLI runs leave it empty, so every prompt behaves exactly as before.
CAL_DECISIONS = {}

def cal_set_key(c):
    """Canonical identity of a calibration SET (type, exposure, filter,
    rotation, calendar day) — the same grouping the panel's cal card shows."""
    night = (c["capture_datetime"].strftime("%Y-%m-%d")
             if c.get("capture_datetime") else "unknown date")
    exp = c.get("exposure_seconds")
    rot = c.get("rotation")
    return "|".join([c["frame_type"],
                     ("%g" % exp) if exp is not None else "",
                     (c.get("filter") or ""),
                     ("%g" % rot) if rot is not None else "",
                     night])

def _attach_light_meta(new_files):
    """Same per-frame metadata prep the import performs (shared for preview)."""
    for f in new_files:
        if f.get("meta"):
            continue
        p = parse_light_filename(f["filename"])
        if not p:
            hdr = read_fits_header_summary(f["path"])
            p = {"exposure_seconds": hdr.get("exposure_seconds", 0.0),
                 "gain": hdr.get("gain", ""), "gain_value": hdr.get("gain_value"),
                 "sensor_temp": hdr.get("sensor_temp"), "rotation": None,
                 "filter": hdr.get("filter", ""),
                 "capture_datetime": hdr.get("capture_datetime")}
        f["meta"] = p

def preview_cal_pairings(state, scan):
    """Read-only preview for the panel: run the REAL matching gates for every
    target with new frames and report which calibration sets would pair with
    it. Returns {target_name: [set dict, ...]} where each set dict carries
    setKey/type/count/exposureSeconds/filter/rotation/night/inLibrary/
    questionable — questionable sets keep their mid-import question."""
    out = {}
    scope_lookup = load_equipment_scope_lookup()
    for target in scan["targets"]:
        if target["skipped"] or not target["new"]:
            continue
        new_files = list(target["new"])
        _attach_light_meta(new_files)
        focal_length = read_fits_focallen(new_files[0]["path"])
        if focal_length is None:
            focal_length = read_fits_header_summary(new_files[0]["path"]).get("focal_length")
        scope = scope_from_focallen(focal_length, scope_lookup)
        groups = defaultdict(list)
        for f in new_files:
            m = f["meta"]
            groups[((m.get("filter") or "").lower(),
                    round(m.get("exposure_seconds") or 0, 1))].append(f)
        sets = {}
        for (g_filter, g_exp), members in groups.items():
            metas = [x["meta"] for x in members]
            dts = [m["capture_datetime"] for m in metas if m.get("capture_datetime")]
            rotations = [m["rotation"] for m in metas if m.get("rotation") is not None]
            ginfo = {
                "gain": metas[0].get("gain") or "",
                "exposure_seconds": g_exp,
                "sensor_temp": metas[0].get("sensor_temp"),
                "filter": g_filter,
                "rotation": dominant_rotation(rotations),
                "focal_length": focal_length,
                "scope": scope,
                "earliest_dt": min(dts) if dts else None,
                "latest_dt": max(dts) if dts else None,
            }
            matched = match_calibration_group(ginfo, scan["calibration"],
                                              quiet=True)
            for kind in ("biases", "darks", "flats"):
                for c in matched[kind]:
                    k = cal_set_key(c)
                    e = sets.setdefault(k, {
                        "setKey": k, "type": c["frame_type"], "count": 0,
                        "exposureSeconds": c.get("exposure_seconds"),
                        "filter": c.get("filter") or "",
                        "rotation": c.get("rotation"),
                        "night": k.rsplit("|", 1)[-1],
                        "inLibrary": 0, "questionable": False})
                    e["count"] += 1
                    if state.has_ledger() and state.cal_entry(c["relpath"]) is not None:
                        e["inLibrary"] += 1
                    if kind == "flats" and matched.get("flatsQuestionable"):
                        e["questionable"] = True
        out[target["name"]] = sorted(sets.values(),
                                     key=lambda s: (s["type"], s["night"]))
    return out

def preview_dest_plan(state, scan=None, sscan=None):
    """Read-only prediction of where the NEXT import will land every target's
    new frames — the same Day-folder names the import itself would compute
    (next_day_number + continuation_day / _seestar_day_number). Powers the
    panel's destination-tree preview (Brett, 2026-08-09)."""
    plan = []
    scope_lookup = load_equipment_scope_lookup()
    if scan:
        for target in scan["targets"]:
            if target["skipped"] or not target["new"]:
                continue
            name = target["name"]
            new_files = list(target["new"])
            _attach_light_meta(new_files)
            m = re.match(r"^(.+)_(\d+-\d+)$", name)
            if m:  # mosaic panel: lights under parent/panel, cal shared at parent
                base = m.group(1)
                display = display_name_for(state, base)
                day_label = name
                dest_target_dir = os.path.join(DEST_DIR, display, name, "lights")
                tree_root = [display, name]
                ask_name = display == base
                shared_cal = True
            else:
                display = display_name_for(state, name)
                day_label = display
                dest_target_dir = os.path.join(DEST_DIR, display, "lights")
                tree_root = [display]
                ask_name = display == name
                shared_cal = False
            nights = {observing_night(f["meta"].get("capture_datetime"))
                      for f in new_files if f["meta"].get("capture_datetime")}
            nights.discard(None)
            day = next_day_number(state, dest_target_dir, day_label, name)
            day = continuation_day(dest_target_dir, day_label, day, nights)
            day_folder = f"{day_label} Day {day}"
            focal_length = read_fits_focallen(new_files[0]["path"])
            if focal_length is None:
                focal_length = read_fits_header_summary(new_files[0]["path"]).get("focal_length")
            plan.append({
                "device": "asiair", "target": name, "display": display,
                "askName": ask_name,
                # scope of the INCOMING frames (badges must not show a
                # target's ancestral scope when tonight's rig differs)
                "scope": scope_from_focallen(focal_length, scope_lookup),
                "deviceRoot": os.path.basename(DEST_DIR.rstrip("/")),
                "treeRoot": tree_root, "dayFolder": day_folder,
                "continuing": os.path.isdir(os.path.join(dest_target_dir, day_folder)),
                "files": len(new_files),
                "bytes": sum(f["size"] for f in new_files),
                "nights": sorted(nights),
                "sharedCal": shared_cal,
            })
    if sscan:
        dest_root = sscan["dest"]
        for t in sscan["targets"]:
            if t["skipped"] or t.get("is_mw"):
                continue
            if not t["new"] and not t.get("new_stacks") and not t.get("new_jpgs"):
                continue
            display = seestar_display(state, t["project_name"])
            day = _seestar_day_number(state, os.path.join(dest_root, display),
                                      t["sub_name"], t["name"],
                                      incoming_files=t["new"],
                                      camera=sscan.get("camera"))
            s_nights = sorted({_seestar_file_night(f["filename"]) or "" for f in t["new"]})
            # the stacks the import will actually copy: one per session (1.4.3)
            new_st = t.get("new_stacks") or []
            keep_new = [(n, s_) for _night, n, s_ in seestar_stack_keepers(t.get("stacks", []))
                        if s_ in new_st]
            stack = ({"filename": keep_new[-1][1]["filename"], "subs": keep_new[-1][0],
                      "count": len(keep_new)} if keep_new else None)
            new_jpgs = t.get("new_jpgs") or []
            plan.append({
                "device": "seestar", "target": t["name"], "display": display,
                "askName": display in (t["project_name"], t["name"]),
                "deviceRoot": os.path.basename(dest_root.rstrip("/")),
                "treeRoot": [display],
                # stack-only / jpg-only work creates no NEW Day folder; two
                # nights of subs become two Days (1.4.3)
                "dayFolder": (f"{t['sub_name']} Day {day}"
                              + (f"–{day + len(s_nights) - 1}" if len(s_nights) > 1 else "")
                              if t["new"] else None),
                "continuing": bool(not t["new"] and new_jpgs),
                "files": len(t["new"]) or len(new_jpgs),
                "bytes": sum(f["size"] for f in t["new"])
                or sum(f["size"] for f in new_jpgs),
                "nights": s_nights, "sharedCal": False, "stack": stack,
            })
        for nd in sscan["non_dso"]:
            if not nd["new"]:
                continue
            plan.append({
                "device": "seestar", "target": nd["dest_name"],
                "display": nd["dest_name"], "askName": False,
                "deviceRoot": os.path.basename(dest_root.rstrip("/")),
                "treeRoot": [nd["dest_name"]], "dayFolder": None,
                "continuing": os.path.isdir(os.path.join(dest_root, nd["dest_name"])),
                "files": len(nd["new"]),
                "bytes": sum(f["size"] for f in nd["new"]),
                "nights": [], "sharedCal": False, "stack": None,
            })
    return plan

def link_calibration_into(state, matched, dest_dir, dry_run=False, checksum=True):
    """Hardlink matched Library frames into dest_dir/calibration/{...}. Idempotent."""
    counts = {"biases": 0, "darks": 0, "flats": 0}
    dest_key = _rel(dest_dir, DEST_DIR)
    for cal_type in ["biases", "darks", "flats"]:
        cal_dest = os.path.join(dest_dir, "calibration", cal_type)
        if not dry_run:
            os.makedirs(cal_dest, exist_ok=True)
        for cal in matched.get(cal_type, []):
            dst = os.path.join(cal_dest, cal["filename"])
            if os.path.exists(dst):
                continue
            lib = cal.get("library_path")
            if not lib or not os.path.isfile(lib):
                lib = cal["source_path"]  # fallback: link/copy straight from camera
            if dry_run:
                debug(f"[dry-run] would link {cal['filename']} → {cal_type}/")
                counts[cal_type] += 1
                continue
            try:
                hardlink_or_copy(lib, dst, checksum=checksum)
                counts[cal_type] += 1
                entry = state.cal_entry(cal["relpath"])
                if entry is not None and dest_key not in entry.get("linkedInto", []):
                    entry.setdefault("linkedInto", []).append(dest_key)
                    state._dirty = True
            except Exception as e:
                warn(f"Failed to link calibration {cal['filename']}: {e}")
    return counts


# ═══════════════════════════════════════════════════════════════════════════
# MANIFESTS / DAY FOLDERS
# ═══════════════════════════════════════════════════════════════════════════

def read_manifest(manifest_path):
    names = set()
    if os.path.isfile(manifest_path):
        with open(manifest_path) as f:
            for line in f:
                line = line.strip()
                if line:
                    names.add(line)
    return names

def scan_existing_fits(dest_target_dir):
    """filename → full path map of .fit files already under the target's lights dir."""
    found = {}
    if not os.path.isdir(dest_target_dir):
        return found
    for root, _dirs, fnames in os.walk(dest_target_dir):
        for fname in fnames:
            low = fname.lower()
            if low.endswith((".fit", ".fits")) and not low.endswith(".partial"):
                found[fname] = os.path.join(root, fname)
    return found

def next_day_number(state, dest_target_dir, day_label, target):
    """max(folder scan, ledger) + 1  (spec: archiving must not restart numbering)."""
    n = 1
    if os.path.isdir(dest_target_dir):
        while os.path.isdir(os.path.join(dest_target_dir, f"{day_label} Day {n}")):
            n += 1
    ledger_next = state.max_day_number(target) + 1
    return max(n, ledger_next)

def continuation_day(dest_target_dir, day_label, candidate_day, incoming_nights):
    """If Day (candidate-1) exists and holds frames from the same observing night,
    continue into it instead of splitting the night (spec §2)."""
    prev = candidate_day - 1
    if prev < 1 or not incoming_nights:
        return candidate_day
    prev_dir = os.path.join(dest_target_dir, f"{day_label} Day {prev}")
    if not os.path.isdir(prev_dir):
        return candidate_day
    for fname in os.listdir(prev_dir):
        p = parse_light_filename(fname)
        if p and p.get("capture_datetime"):
            if observing_night(p["capture_datetime"]) in incoming_nights:
                return prev
    return candidate_day


# ═══════════════════════════════════════════════════════════════════════════
# IMPORT
# ═══════════════════════════════════════════════════════════════════════════

def run_import(state, args, only_targets=None):
    # astropy first (1.5.4): the calibration frames go to the Library before
    # the first header is read, so a broken astropy stopped the import after
    # copying them, unrecorded (adopted by size alone, unverified, next time).
    # Now nothing is copied, marked or ledgered unless it loads.
    get_fits()
    dry_run = args.dry_run
    checksum = not args.no_checksum
    loose = args.loose_cal
    explain = [] if args.explain_cal else None

    if documents_under_icloud():
        if IS_WINDOWS:
            warn("The import folders appear to be under OneDrive.")
            warn("Files On-Demand can move frames off this disk after they are imported, and "
                 "the ship would then find them missing —")
            warn("set ASIAIR_DEST and ASIAIR_CAL_LIBRARY in config.json to a folder OneDrive "
                 "doesn't sync.")
        else:
            warn("~/Documents appears to be under iCloud Desktop & Documents sync.")
            warn("Hardlinks are degraded to full copies, and iCloud may evict FITS data —")
            warn("consider moving the Astro folders to plain local storage.")

    scan = scan_camera(state)
    scope_lookup = load_equipment_scope_lookup()

    if not dry_run:
        if scan.get("incomplete"):
            warn("the camera could not be read completely; nothing was marked cleared")
        else:
            state.mark_cleared(scan["relpaths"])
        if scan["disk"]:
            state.ledger["lastCameraDisk"] = scan["disk"]
        state.ledger["lastScanAt"] = now_stamp()
        state._dirty = True

    emit("run-start", targets=len([t for t in scan["targets"] if t["new"]]))
    _say_elsewhere(scan)

    # Calibration backup first — independent of target matching (spec §4a)
    if scan["calibration"]:
        info(f"Calibration: {len(scan['calibration'])} frames on camera — backing up to Library")
        emit("phase", name="calibration-backup", frames=len(scan["calibration"]))
        library_ingest_all(state, scan["calibration"], dry_run=dry_run, checksum=checksum)
    print()

    receipt_sessions = []
    totals = {"targets": 0, "files": 0, "cal": {"biases": 0, "darks": 0, "flats": 0}}
    probation_notes = []

    watch = _UnplugWatch(ASIAIR_VOLUME, "ASIAir")
    for target in scan["targets"]:
        if watch.gone:
            break                   # the camera stopped answering: the rest waits for the next run
        name = target["name"]
        if only_targets is not None and name not in only_targets:
            continue
        if target["skipped"]:
            debug(f"skip-listed: {name}")
            continue

        new_files = list(target["new"])
        if args.all and not new_files:
            new_files = list(target["files"])

        # ── Mosaic detection (v1 behavior preserved) ──────────────────
        mosaic_match = re.match(r"^(.+)_(\d+-\d+)$", name)
        is_mosaic = bool(mosaic_match)
        if is_mosaic:
            mosaic_base, panel_id = mosaic_match.group(1), mosaic_match.group(2)
            parent_display = get_display_name(state, mosaic_base, dry_run=dry_run)
            display_name = parent_display
            day_label = name
            parent_dir = os.path.join(DEST_DIR, parent_display)
            old_panel = os.path.join(DEST_DIR, name)
            new_panel = os.path.join(parent_dir, name)
            if os.path.isdir(old_panel) and not os.path.isdir(new_panel) and not dry_run:
                os.makedirs(parent_dir, exist_ok=True)
                shutil.move(old_panel, new_panel)
                success(f"Moved {name} into {parent_display}/")
            dest_target_dir = os.path.join(parent_dir, name, "lights")
            manifest_path = os.path.join(parent_dir, name, ".imported_files")
            cal_dest_parent = parent_dir
        else:
            display_name = get_display_name(state, name, dry_run=dry_run)
            day_label = display_name
            dest_target_dir = os.path.join(DEST_DIR, display_name, "lights")
            manifest_path = os.path.join(DEST_DIR, display_name, ".imported_files")
            cal_dest_parent = None
            # rename catalog-only folder → display name (v1 migration, kept)
            old_dest = os.path.join(DEST_DIR, name)
            new_dest = os.path.join(DEST_DIR, display_name)
            if display_name != name and os.path.isdir(old_dest) and not os.path.isdir(new_dest):
                if dry_run:
                    log(f"[dry-run] Would rename: {name} → {display_name}")
                else:
                    shutil.move(old_dest, new_dest)
                    lights_dir = os.path.join(new_dest, "lights")
                    if os.path.isdir(lights_dir):
                        for old_day in os.listdir(lights_dir):
                            if old_day.startswith(f"{name} Day "):
                                day_num = old_day.split("Day ")[-1]
                                shutil.move(os.path.join(lights_dir, old_day),
                                            os.path.join(lights_dir, f"{display_name} Day {day_num}"))
                    old_light = os.path.join(new_dest, "Light")
                    if os.path.isdir(old_light) and not os.path.isdir(lights_dir):
                        shutil.move(old_light, lights_dir)
                    success(f"Renamed: {name} → {display_name}")

        ledger_display = f"{display_name} · {panel_id}" if is_mosaic else display_name

        # ── Supplementary union + adopt-with-verify (spec §2) ─────────
        dest_index = scan_existing_fits(dest_target_dir)
        manifest_names = read_manifest(manifest_path)
        still_new = []
        for f in new_files:
            status = state.is_imported(f["relpath"], f["size"])
            if status == "mismatch":
                warn(f"{f['filename']}: ledger entry exists with different size — treating as NEW")
                still_new.append(f)
                continue
            dest_path = dest_index.get(f["filename"])
            if dest_path is not None:
                try:
                    if os.path.getsize(dest_path) == f["size"]:
                        if not dry_run:
                            state.add_file(f["relpath"], **{
                                "filename": f["filename"], "size": f["size"], "sha256": None,
                                "origin": "merged", "target": name, "displayName": ledger_display,
                                "sourceType": target["source_label"], "camera": CAMERA_NAME,
                                "importedAt": now_stamp(), "dest": os.path.dirname(dest_path),
                                "verifiedAtImport": False,
                            })
                        debug(f"adopted existing dest copy: {f['filename']}")
                        continue
                    else:
                        warn(f"{f['filename']}: destination copy has wrong size — re-importing")
                except OSError:
                    pass
            elif f["filename"] in manifest_names:
                # manifest says imported but the file is archived — trust ledger only.
                # Without a ledger entry this file is NEW (pre-v2 manifests merge at baseline).
                pass
            still_new.append(f)
        new_files = still_new

        if not new_files:
            if target["new"]:
                info(f"{display_name}: all files already present — adopted, nothing to copy")
            continue

        if args.all and target["new"] != new_files:
            pass  # --all confirmed in main()

        totals["targets"] += 1
        print("───────────────────────────────────────────────────────────────")
        label = f"{display_name} — Panel {panel_id}" if is_mosaic else display_name
        emit("phase", name="target", target=label, files=len(new_files))
        info(f"Target: {label} ({target['source_label']})")
        info(f"{len(new_files)} new file(s) to copy ({len(target['files'])} total on ASIAir)")

        # ── Per-frame detail + session groups (filter, exposure) ──────
        for f in new_files:
            p = parse_light_filename(f["filename"])
            if not p:
                hdr = read_fits_header_summary(f["path"])
                p = {"exposure_seconds": hdr.get("exposure_seconds", 0.0),
                     "gain": hdr.get("gain", ""), "gain_value": hdr.get("gain_value"),
                     "sensor_temp": hdr.get("sensor_temp"), "rotation": None,
                     "filter": hdr.get("filter", ""),
                     "capture_datetime": hdr.get("capture_datetime")}
                debug(f"filename unparseable, used FITS headers: {f['filename']}")
            f["meta"] = p
        focal_length = read_fits_focallen(new_files[0]["path"])
        if focal_length is None:
            focal_length = read_fits_header_summary(new_files[0]["path"]).get("focal_length")
        scope = scope_from_focallen(focal_length, scope_lookup)

        groups = defaultdict(list)
        for f in new_files:
            m = f["meta"]
            groups[((m.get("filter") or "").lower(), round(m.get("exposure_seconds") or 0, 1))].append(f)
        if len(groups) > 1:
            info(f"Session contains {len(groups)} (filter, exposure) groups — "
                 f"calibration matched per group")

        nights = {observing_night(f["meta"].get("capture_datetime"))
                  for f in new_files if f["meta"].get("capture_datetime")}
        nights.discard(None)

        first = new_files[0]["meta"]
        info(f"FITS: {first.get('exposure_seconds')}s, {first.get('gain') or '?'}, "
             f"Filter: {first.get('filter') or 'None'}, "
             f"Sensor: {first.get('sensor_temp', '?')}°C, Scope: {scope}")

        # ── Day number: max(folders, ledger) + continuation ───────────
        day = next_day_number(state, dest_target_dir, day_label, name)
        day = continuation_day(dest_target_dir, day_label, day, nights)
        day_folder_name = f"{day_label} Day {day}"
        dest_day_dir = os.path.join(dest_target_dir, day_folder_name)
        if os.path.isdir(dest_day_dir):
            info(f"Continuing into existing {day_folder_name} (same observing night)")
        elif day > 1:
            info(f"Project exists — this will be Day {day}")
        else:
            info("New project — creating as Day 1")

        # ── Copy lights ────────────────────────────────────────────────
        copied = successful = 0
        if dry_run:
            log(f"[dry-run] Would copy {len(new_files)} file(s) to {day_folder_name}")
        else:
            os.makedirs(dest_day_dir, exist_ok=True)
            os.makedirs(os.path.dirname(manifest_path), exist_ok=True)
            copy_failed = False
            for f in new_files:
                dest_file = os.path.join(dest_day_dir, f["filename"])
                try:
                    sha, size = copy_file_verified(f["path"], dest_file, checksum=checksum)
                    m = f["meta"]
                    state.add_file(f["relpath"], **{
                        "filename": f["filename"], "size": size, "sha256": sha,
                        "origin": "import", "target": name, "displayName": ledger_display,
                        "sourceType": target["source_label"], "camera": CAMERA_NAME,
                        "scope": scope,
                        "gain": m.get("gain_value"),
                        "exposureSeconds": m.get("exposure_seconds"),
                        "filter": m.get("filter") or "",
                        "rotation": m.get("rotation"),
                        "night": observing_night(m.get("capture_datetime")),
                        "dayNumber": day, "importedAt": now_stamp(),
                        "dest": dest_day_dir, "verifiedAtImport": True,
                    })
                    with open(manifest_path, "a") as mf:  # v1 rollback compatibility
                        mf.write(f["filename"] + "\n")
                    successful += 1
                    watch.ok()
                except Exception as e:
                    copy_failed = True
                    warn(f"Copy FAILED for {f['filename']}: {e}")
                    if watch.failed(e):
                        break
                copied += 1
                show_progress(copied, len(new_files))
            if copy_failed:
                warn(f"Copied {successful} of {copied} — {copied - successful} failed "
                     f"(re-run to retry; nothing failed is marked imported)")
            else:
                success(f"Copied {successful} new frame(s) to {day_folder_name} "
                        f"(verified{' + SHA-256' if checksum else ', size only'})")

        # ── Calibration matching + linking per group ──────────────────
        if scan["calibration"] and (successful > 0 or dry_run):
            agg = {"biases": 0, "darks": 0, "flats": 0}
            for (g_filter, g_exp), members in groups.items():
                metas = [x["meta"] for x in members]
                dts = [m["capture_datetime"] for m in metas if m.get("capture_datetime")]
                rotations = [m["rotation"] for m in metas if m.get("rotation") is not None]
                ginfo = {
                    "gain": metas[0].get("gain") or "",
                    "exposure_seconds": g_exp,
                    "sensor_temp": metas[0].get("sensor_temp"),
                    "filter": g_filter,
                    "rotation": dominant_rotation(rotations),
                    "focal_length": focal_length,
                    "scope": scope,
                    "earliest_dt": min(dts) if dts else None,
                    "latest_dt": max(dts) if dts else None,
                }
                matched = match_calibration_group(ginfo, scan["calibration"],
                                                  loose=loose, explain=explain)
                for w in matched["warnings"]:
                    warn(w)
                    if w.startswith("probation:"):
                        probation_notes.append(f"{label}: {w}")
                        state.history_event("probation-gate", target=name, detail=w)
                # Panel pre-consent (Brett, 2026-08-09): checkbox decisions from
                # the scan card. Unticked sets are dropped here (frames still
                # get backed up to the Library — only the target link is skipped).
                dec = CAL_DECISIONS.get(name) or {}
                if dec:
                    for kind in ("biases", "darks", "flats"):
                        if not matched[kind]:
                            continue
                        keep = [c for c in matched[kind]
                                if dec.get(cal_set_key(c)) is not False]
                        dropped = len(matched[kind]) - len(keep)
                        if dropped:
                            matched[kind] = keep
                            info(f"{dropped} {kind[:-1]} frame(s) unticked on the "
                                 f"panel — not linked to {display_name}.")
                            state.history_event("cal-unticked", target=name,
                                                kind=kind, frames=dropped)
                # Ask-before-linking gate (Brett, 2026-07-25): when the chosen
                # flats look borrowed (probation flags) or stale, confirm first.
                if matched["flats"] and not dry_run and not loose:
                    age_txt = (f", {matched['flatsAge']} day(s) old"
                               if matched.get("flatsAge") is not None else "")
                    flat_keys = {cal_set_key(c) for c in matched["flats"]}
                    pre_yes = (bool(dec) and not matched.get("flatsQuestionable")
                               and all(dec.get(k) is True for k in flat_keys))
                    if matched.get("flatsQuestionable"):
                        warn(f"These flats may belong to ANOTHER project "
                             f"(gate flags{age_txt}) — no flats may exist yet for this "
                             f"configuration.")
                        # Self-describing question (Brett, 2026-08-12): name the
                        # set and the mismatch so the card needs no log-reading.
                        f0 = matched["flats"][0]
                        f_night = (f0["capture_datetime"].strftime("%Y-%m-%d")
                                   if f0.get("capture_datetime") else "unknown date")
                        f_desc = f"{len(matched['flats'])} flat(s) from {f_night}"
                        if f0.get("rotation") is not None:
                            f_desc += f" at {f0['rotation']:g}°"
                        f_desc += age_txt
                        l_desc = display_name
                        if ginfo.get("rotation") is not None:
                            l_desc += f" (lights at {ginfo['rotation']:g}°)"
                        resp = safe_input(
                            f"These look like another project's flats — {f_desc}. "
                            f"Link to {l_desc} anyway? [y/N] ", default="n")
                        declined = resp.lower() != "y"
                    elif pre_yes:
                        # Confirmed up front on the scan card — no interruption.
                        info(f"Flats confirmed on the panel — linking "
                             f"{len(matched['flats'])}.")
                        declined = False
                    elif PROMPT_FN is not None:
                        # Panel mode: every flat link is confirmed, not just
                        # questionable ones (Brett, 2026-08-08). Default Yes.
                        dest_label = (f"{parent_display}/ (shared)"
                                      if is_mosaic else day_folder_name)
                        resp = safe_input(
                            f"Link {len(matched['flats'])} matched flat(s) "
                            f"({g_filter or 'no filter'}{age_txt}) into "
                            f"{dest_label}? [Y/n] ", default="y")
                        declined = resp.lower() in ("n", "no")
                    else:
                        declined = False
                    if declined:
                        matched["flats"] = []
                        info("Flats skipped — shoot flats for this target and re-run; "
                             "they'll link into this same Day folder.")
                        state.history_event("flats-declined", target=name)
                b, d, fl = len(matched["biases"]), len(matched["darks"]), len(matched["flats"])
                suffix = f" [{g_filter or 'no filter'} @ {g_exp}s]" if len(groups) > 1 else ""
                info(f"Calibration matched{suffix}: {b} bias, {d} dark, {fl} flat")
                link_dest = cal_dest_parent if is_mosaic else dest_day_dir
                counts = link_calibration_into(state, matched, link_dest,
                                               dry_run=dry_run, checksum=checksum)
                for k in agg:
                    agg[k] += counts[k]
            if sum(agg.values()) > 0:
                where = f"{parent_display}/ (shared)" if is_mosaic else f"{day_folder_name}/"
                success(f"Calibration linked into {where} "
                        f"({agg['biases']}b, {agg['darks']}d, {agg['flats']}f)")
            for k in totals["cal"]:
                totals["cal"][k] += agg[k]

        # ── Wrap-up per target ─────────────────────────────────────────
        if not dry_run and successful > 0:
            if not IS_WINDOWS:
                info(f"Tagging {name} purple on ASIAir...")
            tag_purple(target["dir"])
            integ = sum((f["meta"].get("exposure_seconds") or 0)
                        for f in new_files)
            session = {
                "targetDisplayName": display_name, "asiairTargetName": name,
                "sourceType": target["source_label"], "dayNumber": day,
                "framesCopied": successful, "fitsFolderPath": dest_day_dir,
                "scope": scope,
            }
            if is_mosaic:
                session.update({"isMosaic": True, "panelId": panel_id, "mosaicBase": mosaic_base})
            receipt_sessions.append(session)
            state.history_event("import", target=name, displayName=display_name,
                                scope=scope, frames=successful,
                                bytes=sum(x["size"] for x in new_files),
                                integrationSeconds=round(integ, 1),
                                dayFolder=dest_day_dir,
                                looseCal=bool(loose))
            state.save_ledger_if_due()  # at most once a minute (1.7.1 review); the end of the run saves
            totals["files"] += successful

        # ── Clean previews if requested ────────────────────────────────
        # (--clean-source-previews removed in 1.4.3: it deleted JPEGs from the
        #  ASIAir, which this tool promises never to touch — review H9)
        print()

    # ── Receipts: one per scope (spec §9.2) ───────────────────────────
    if not dry_run and receipt_sessions:
        by_scope = defaultdict(list)
        for s in receipt_sessions:
            by_scope[s["scope"]].append(s)
        for scope_name, sessions in by_scope.items():
            receipt = {"version": 1, "source": "asiair-import",
                       "telescope": scope_name, "importedAt": now_stamp(),
                       "sessions": sessions}
            rdir = os.path.join(RECEIPT_BASE, scope_name)
            _confine(rdir, "the AstroLog receipt")
            os.makedirs(rdir, exist_ok=True)
            rpath = _unique_receipt_path(rdir, f"asiair-{receipt['importedAt']}")
            _atomic_write_json(rpath, receipt)
            success(f"AstroLog receipt saved → {scope_name}/{os.path.basename(rpath)}")

    # ── Summary / eject ────────────────────────────────────────────────
    print("═══════════════════════════════════════════════════════════════")
    if totals["targets"] == 0:
        success("Nothing new — every frame on the camera is already backed up.")
    else:
        success(f"Done! {totals['targets']} target(s), {totals['files']} frame(s) imported.")
        cal_total = sum(totals["cal"].values())
        if cal_total:
            success(f"Calibration linked: {totals['cal']['biases']} bias, "
                    f"{totals['cal']['darks']} dark, {totals['cal']['flats']} flat.")
        if probation_notes:
            print()
            warn(f"{len(probation_notes)} probation-gate note(s) recorded — "
                 f"review with --explain-cal before gates harden.")
    if explain is not None and explain:
        print()
        info("Calibration gate table (--explain-cal):")
        for row in explain:
            log(f"{row['result']:>6}  {row['type']:<5} {row['file']}  [{row['gate']}: {row['detail']}]")

    if watch.gone:
        totals["stoppedEarly"] = True
        warn(f"Import stopped early: the ASIAir stopped answering. {totals['files']} frame(s) were "
             f"copied and verified before that; nothing else was marked imported. Plug it back in "
             f"and run the import again.")
    emit("run-done", targets=totals["targets"], files=totals["files"],
         **({"stoppedEarly": True} if watch.gone else {}))
    if not dry_run:
        state.save_ledger()
        state.publish_mirror()
        if totals["files"] > 0:
            notify(f"{totals['targets']} target(s), {totals['files']} frames imported ✓")
    return totals


# ═══════════════════════════════════════════════════════════════════════════
# BASELINE / UNBASELINE / RECONCILE
# ═══════════════════════════════════════════════════════════════════════════

def run_baseline(state, assume_yes=False):
    asiair_here = os.path.isdir(ASIAIR_VOLUME)
    scan = scan_camera(state) if asiair_here else {"targets": [], "calibration": []}
    try:
        sscan = scan_seestar(state)
    except RuntimeError as e:
        error(f"Seestar NOT baselined: {e}")
        sscan = None
        if not asiair_here:
            sys.exit(1)
    n_lights = sum(len(t["files"]) for t in scan["targets"])
    n_cal = len(scan["calibration"])
    n_seestar = 0
    if sscan:
        n_seestar = (sum(len(t["files"]) + len(t["stacks"]) for t in sscan["targets"])
                     + sum(len(p["files"]) for p in sscan["panel_sets"])
                     + sum(len(n["files"]) for n in sscan["non_dso"]))
    if asiair_here:
        info(f"ASIAir holds {n_lights} light frames across {len(scan['targets'])} targets, "
             f"+ {n_cal} calibration frames.")
    if sscan:
        info(f"Seestar ({sscan['model']}) holds {n_seestar} files across "
             f"{len(sscan['targets'])} projects.")
    if not state.has_ledger():
        state.new_ledger()
    if not assume_yes:
        warn("Baseline marks EVERYTHING currently on the camera(s) as already imported (no copying).")
        warn("Choose No only if some targets have never been imported.")
        resp = safe_input(f"Mark all {n_lights + n_cal + n_seestar} files as imported? [y/N] ",
                          default="n")
        if resp.lower() != "y":
            info("Baseline cancelled.")
            return False

    stamp = now_stamp()
    added = 0
    for target in scan["targets"]:
        display = display_name_for(state, target["name"])
        for f in target["files"]:
            if state.file_entry(f["relpath"]) is not None:
                continue
            p = parse_light_filename(f["filename"]) or {}
            state.add_file(f["relpath"], **{
                "filename": f["filename"], "size": f["size"], "sha256": None,
                "origin": "baseline", "target": target["name"], "displayName": display,
                "sourceType": target["source_label"], "camera": CAMERA_NAME,
                "gain": p.get("gain_value"), "exposureSeconds": p.get("exposure_seconds"),
                "filter": p.get("filter") or "", "rotation": p.get("rotation"),
                "night": observing_night(p.get("capture_datetime")),
                "importedAt": stamp, "baselined": True, "verifiedAtImport": False,
            })
            added += 1
    for cal in scan["calibration"]:
        if state.cal_entry(cal["relpath"]) is None:
            state.add_calibration(cal["relpath"], **{
                "filename": cal["filename"], "size": cal["size"], "sha256": None,
                "frameType": cal["frame_type"], "camera": CAMERA_NAME,
                "gain": cal["gain_value"], "exposureSeconds": cal["exposure_seconds"],
                "filter": cal["filter"], "rotation": cal["rotation"],
                "libraryPath": None, "ingestedAt": None, "origin": "baseline",
                "verifiedAtImport": False, "linkedInto": [],
            })
            added += 1
    if sscan:
        added += seestar_baseline(state, sscan)
    state.ledger["baselinedAt"] = stamp
    state.save_ledger()
    state.history_event("baseline", frames=added)
    success(f"Baseline complete — {added} file(s) recorded without copying.")

    # ── Audit: which targets have no local trace? (spec §2) ────────────
    print()
    info("Baseline audit — checking each target for a local copy:")
    flagged = 0
    for target in scan["targets"]:
        display = display_name_for(state, target["name"])
        candidates = [os.path.join(DEST_DIR, display), os.path.join(DEST_DIR, target["name"])]
        mosaic = re.match(r"^(.+)_(\d+-\d+)$", target["name"])
        if mosaic:
            pdisp = get_display_name(state, mosaic.group(1), ask=False)
            candidates.append(os.path.join(DEST_DIR, pdisp, target["name"]))
        if any(os.path.isdir(c) for c in candidates):
            log(f"{display}: destination folder present ✓")
        else:
            flagged += 1
            warn(f"{display}: NO local copy found — if this was never imported, run:")
            log(f"    --unbaseline \"{target['name']}\"   then import normally")
    if sscan:
        for t in sscan["targets"]:
            display = seestar_display(state, t["project_name"])
            cands = [os.path.join(sscan["dest"], display),
                     os.path.join(sscan["dest"], t["project_name"])]
            if any(os.path.isdir(c) for c in cands):
                log(f"{display}: destination folder present ✓")
            else:
                flagged += 1
                warn(f"{display}: NO local copy found — if never imported, run:")
                log(f"    --unbaseline \"{t['name']}\"   then import normally")
    if flagged == 0:
        success("Every baselined target has a destination folder — baseline looks sound.")
    state.publish_mirror()
    return True

def run_merge_days(state, target_name, day_args):
    """Merge several Day folders of one target into the lowest listed day —
    heals a single observing night fragmented by interrupted/resumed imports
    (seen live: M 8 and NGC 7293 split across three Days, 2026-08-18).
    Moves the files, updates ledger dest/dayNumber, removes emptied folders.
    Aborts untouched on any filename collision."""
    if not state.has_ledger():
        error("No ledger.")
        return
    try:
        days = sorted({int(d) for d in day_args})
    except ValueError:
        error("--merge-days wants: TARGET DAY DAY ...  (day numbers)")
        return
    if len(days) < 2:
        error("Give at least two day numbers to merge.")
        return
    into = days[0]
    def _in_day_folder(e):
        # Only frames that LIVE in a Day folder move. Stacks (and anything
        # else kept at the project root) carry a dayNumber but must stay put
        # (live lesson: M 8's stacks dragged into Day 2, 2026-08-18).
        return os.path.basename(e.get("dest", "")).endswith(f"Day {e.get('dayNumber')}")
    ents = [(rel, e) for rel, e in state.ledger["files"].items()
            if e.get("target") == target_name and e.get("dayNumber") in days
            and _in_day_folder(e)]
    if not ents:
        error(f"No ledger entries for '{target_name}' with days {days}.")
        return
    into_dirs = {e["dest"] for _, e in ents if e.get("dayNumber") == into}
    if len(into_dirs) != 1:
        error(f"Day {into} maps to {len(into_dirs)} folder(s) in the ledger — "
              f"cannot merge safely.")
        return
    into_dir = into_dirs.pop()
    movers = [(rel, e) for rel, e in ents if e.get("dayNumber") != into]
    for d in sorted({e["dest"] for _, e in ents}):
        _confine(d, "--merge-days")
    # pre-flight: every source present, no destination collisions
    problems = []
    for rel, e in movers:
        src = os.path.join(e["dest"], e["filename"])
        dst = os.path.join(into_dir, e["filename"])
        if not os.path.isfile(src):
            problems.append(f"missing on disk: {src}")
        elif os.path.exists(dst):
            problems.append(f"name collision at destination: {e['filename']}")
    if problems:
        error(f"Merge aborted — nothing was moved:")
        for pr in problems[:6]:
            error(f"  {pr}")
        return
    old_dirs = sorted({e["dest"] for _, e in movers})
    for rel, e in movers:
        shutil.move(os.path.join(e["dest"], e["filename"]),
                    os.path.join(into_dir, e["filename"]))
        e["dest"] = into_dir
        e["dayNumber"] = into
    for d in old_dirs:
        try:
            ds = os.path.join(d, ".DS_Store")
            if os.path.isfile(ds):
                os.remove(ds)
            leftovers = os.listdir(d)
            if leftovers:
                warn(f"Left in place (unledgered content): {d} ({len(leftovers)} item(s))")
            else:
                os.rmdir(d)
                info(f"Removed emptied folder: {os.path.basename(d)}")
        except OSError as ex:
            warn(f"Could not tidy {d}: {ex}")
    state.history_event("days-merged", target=target_name,
                        detail=f"days {days} → Day {into}", frames=len(movers))
    state.save_ledger()
    state.publish_mirror()
    success(f"Merged {len(movers)} frame(s) from days {days[1:]} into Day {into} "
            f"({os.path.basename(into_dir)}).")

def run_renumber_day(state, target_name, from_day, to_day):
    """Rename one Day folder to a different number (folder + every ledger
    entry). Companion to --merge-days for closing numbering gaps left when a
    fragment turned out to be unledgered."""
    if not state.has_ledger():
        error("No ledger.")
        return
    try:
        from_day, to_day = int(from_day), int(to_day)
    except ValueError:
        error("--renumber-day wants: TARGET FROM TO")
        return
    ents = [e for e in state.ledger["files"].values()
            if e.get("target") == target_name and e.get("dayNumber") == from_day
            and os.path.basename(e.get("dest", "")).endswith(f"Day {from_day}")]
    if not ents:
        error(f"No ledger entries for '{target_name}' Day {from_day}.")
        return
    dirs = {e["dest"] for e in ents}
    if len(dirs) != 1:
        error(f"Day {from_day} maps to {len(dirs)} folders — cannot renumber.")
        return
    src_dir = dirs.pop()
    base = os.path.basename(src_dir)
    dst_dir = os.path.join(os.path.dirname(src_dir),
                           base.replace(f"Day {from_day}", f"Day {to_day}"))
    _confine(src_dir, "--renumber-day")
    _confine(dst_dir, "--renumber-day")
    if os.path.exists(dst_dir):
        error(f"Already exists: {dst_dir}")
        return
    shutil.move(src_dir, dst_dir)
    for e in ents:
        e["dest"] = dst_dir
        e["dayNumber"] = to_day
    state.history_event("day-renumbered", target=target_name,
                        detail=f"Day {from_day} → Day {to_day}", frames=len(ents))
    state.save_ledger()
    state.publish_mirror()
    success(f"Renamed {base} → {os.path.basename(dst_dir)} ({len(ents)} entries).")

def run_set_filter(state, target_name, filter_tag, night=None):
    """Correct the recorded filter for already-imported frames. The ASIAir
    only writes a filter token into filenames when the app's filter setting
    is configured — a blank setting records 'no filter' even with glass in
    the drawer (seen live: Fish on the Platter, 2026-06-23). This fixes the
    LEDGER's history; calibration matching at import time always reads the
    camera's own filenames, so future sessions need the app set correctly."""
    if not state.has_ledger():
        error("No ledger.")
        return
    tag = "" if filter_tag.lower() in ("none", "-") else filter_tag
    touched = 0
    nights = set()
    for e in state.ledger["files"].values():
        if e.get("device", "asiair") != "asiair":
            continue
        if e.get("target") != target_name:
            continue
        if night and e.get("night") != night:
            continue
        if e.get("filter", "") == tag:
            continue
        e["filter"] = tag
        touched += 1
        if e.get("night"):
            nights.add(e["night"])
        state._dirty = True
    if not touched:
        info(f"No entries needed changing for '{target_name}'"
             + (f" on {night}" if night else "") + ".")
        return
    state.save_ledger()
    state.history_event("filter-corrected", target=target_name,
                        filter=tag or "none", frames=touched, night=night)
    success(f"Recorded filter '{tag or 'no filter'}' on {touched} frame(s) of "
            f"'{target_name}'"
            + (f" ({night})" if night else
               (f" across {len(nights)} night(s)" if nights else "")))
    warn("Reminder: set the filter in the ASIAir app when you swap glass — "
         "filenames only carry what the app is told.")
    state.publish_mirror()


def run_unbaseline(state, target_name):
    if not state.has_ledger():
        error("No ledger.")
        return
    removed = kept = 0
    for relpath in list(state.ledger["files"].keys()):
        e = state.ledger["files"][relpath]
        if e.get("target") == target_name and e.get("origin") == "baseline":
            if e.get("verifiedAtImport"):
                kept += 1   # reconcile PROVED this file is on disk — it stays
                continue
            del state.ledger["files"][relpath]
            removed += 1
    state.save_ledger()
    state.history_event("unbaseline", target=target_name, frames=removed, kept=kept)
    success(f"Removed {removed} unverified baseline entries for '{target_name}'"
            + (f" — kept {kept} verified (reconciled) entries."
               if kept else " (real imports untouched)."))
    if removed:
        info("Those files now count as NEW — the next import copies them properly.")
    state.publish_mirror()

def run_reconcile(state, deep=True):
    """Upgrade baseline/merged entries by comparing camera ↔ destination
    while both copies still exist (spec §2/§7)."""
    if not state.has_ledger():
        error("No ledger — run --baseline first.")
        return
    info("Building destination file index (walks your Astro folders once)...")
    dest_index = {}
    for root, _dirs, fnames in os.walk(DEST_DIR):
        if os.path.abspath(root).startswith(os.path.abspath(LIBRARY_DIR)):
            continue
        for fname in fnames:
            if fname.lower().endswith((".fit", ".fits")):
                dest_index.setdefault(fname, os.path.join(root, fname))
    # Seestar destinations too — baseline entries from the Seestar must be
    # upgradable the same way. MW frames were RENAMED on import
    # (MilkyWay_<dso>_<stamp>.fit) so also index them under their original
    # bare-stamp camera name (stamps are unique per camera).
    for sroot in (SEESTAR_DEST_S30, SEESTAR_DEST_S30_ORIG, SEESTAR_DEST_S50,
                  SEESTAR_DEST_S50PRO):
        if not os.path.isdir(sroot):
            continue
        for root, _dirs, fnames in os.walk(sroot):
            for fname in fnames:
                low = fname.lower()
                # media too: baselined JPEG/video entries must be upgradable,
                # or the every-file SAFE gate blocks them forever (pass-2)
                if not low.endswith((".fit", ".fits", ".jpg", ".jpeg",
                                     ".mp4", ".avi", ".mov")):
                    continue
                if "_thn" in low:
                    continue
                dest_index.setdefault(fname, os.path.join(root, fname))
                if fname.startswith("MilkyWay_"):
                    stm = STAMP_RE.findall(fname)
                    if stm:
                        dest_index.setdefault(stm[-1] + ".fit",
                                              os.path.join(root, fname))

    svol = seestar_volume()
    s_camera = None
    if svol:
        try:
            s_camera = seestar_model(svol)[1]
        except RuntimeError as ex:
            warn(f"Seestar identity unclear ({ex}) — Seestar entries not reconciled")
            svol = None
    upgraded = skipped_archived = failed = size_only = 0
    candidates = [(rp, e) for rp, e in state.ledger["files"].items()
                  if e.get("origin") in ("baseline", "merged") and not e.get("verifiedAtImport")]
    info(f"{len(candidates)} baseline/merged entries to reconcile.")
    done = 0
    for relpath, e in candidates:
        done += 1
        show_progress(done, len(candidates), label="Reconciling")
        if e.get("device", "asiair") == "seestar":
            if not svol or _row_camera(e) != s_camera:
                skipped_archived += 1   # only the camera that wrote the row can prove it
                continue
            cam_path = os.path.join(svol, ledger_relpath(relpath))
        else:
            cam_path = os.path.join(ASIAIR_VOLUME, relpath)
        dest_path = dest_index.get(e["filename"])
        if dest_path is None or not os.path.isfile(cam_path):
            skipped_archived += 1
            continue
        try:
            if os.path.getsize(dest_path) != os.path.getsize(cam_path):
                failed += 1
                warn(f"{e['filename']}: size differs camera vs destination — NOT upgraded")
                continue
            if deep:
                cam_sha = _hash_stream(cam_path)
                dst_sha = _hash_stream(dest_path)
                if cam_sha != dst_sha:
                    failed += 1
                    warn(f"{e['filename']}: checksum differs — NOT upgraded")
                    continue
                e["sha256"] = cam_sha
                e["verifiedAtImport"] = True
                e.pop("checksumSkipped", None)
                upgraded += 1
            else:
                # the same size proves nothing about the bytes (rule 2; the
                # H10 rule State.add_file applies to a --no-checksum import):
                # the row stays unverified and says why (1.7.1 review)
                e["verifiedAtImport"] = False
                e["checksumSkipped"] = True
                size_only += 1
            e["dest"] = os.path.dirname(dest_path)
            e["reconciledAt"] = now_stamp()
            state._dirty = True
        except OSError as ex:
            failed += 1
            warn(f"{e['filename']}: {ex}")
    state.save_ledger()
    state.history_event("reconcile", upgraded=upgraded, sizeOnly=size_only,
                        archivedOrMissing=skipped_archived, failed=failed)
    print()
    success(f"Reconcile: {upgraded} upgraded to verified, "
            f"{skipped_archived} unverifiable (archived or off-camera), {failed} mismatches"
            + (f", {size_only} matched by size only (NOT verified)." if size_only else "."))
    if size_only:
        warn("size alone can't prove a backup; run --reconcile without --no-checksum to verify")
    if skipped_archived:
        info("Archived-before-v2 entries stay honest: 'check your archive before clearing'.")
    state.publish_mirror()


# ═══════════════════════════════════════════════════════════════════════════
# SHIP — file verified frames from this Mac into the archive on the PC (1.4.0)
# ═══════════════════════════════════════════════════════════════════════════
# Ledger-driven: every entry that is verified here and not yet verified on the
# archive is a candidate. The archive's own folder names and Day numbers win;
# a night that already exists there is merged into its Day folder, a new night
# takes the next free number. From 1.7.0 (D7) each file is created under its
# final name only if that name is free, read back from the share and compared
# to the ledger hash, then the entry is stamped archiveLocation +
# archiveShippedAt. The PC's sweep re-reads it on its own disk and appends
# _verify\pc\verified.jsonl; the next --ship reads that and stamps
# archiveVerifiedAt. Nothing here deletes, renames, overwrites, or touches
# the camera.

SHIP_ROOTS = {"ZWO Seestar S30 Pro": "S30P", "ZWO Seestar S30": "S30",
              "ZWO Seestar S50": "S50", "ZWO Seestar S50 Pro": "S50P",
              "ZWO ASI585MC Air": "ZWO Askar Scopes"}
# The hosted S50 Pro files into its own root (Starfront phase 2): the camera
# name on a ledger row decides the root, and that name is never a home
# camera's (the config loader refuses one), so a Starfront frame can't land
# in S50P and a home frame can't land here.
SHIP_ROOTS[STARFRONT_CAMERA] = STARFRONT_ARCHIVE_ROOT
SHIP_WORKING = "_Working Files (regenerable - safe to delete)"
_GENERIC_NAMES = {"globular cluster", "open star cluster", "open cluster", "star cluster",
                  "galaxy", "nebula", "planetary nebula"}
_DISPLAY_RE = re.compile(r"^(.+?)\s+-\s+(.+?)(\s+\(mosaic\))?$")
_MAC_DAY_RE = re.compile(r"^(.*?)(?:_sub)? Day (\d+)$")
_E_DAY_RE = re.compile(r"^(.*?)(?:_sub)? Day (\d+)$")

def _verify_path(mount, *parts):
    """A path under the archive's _verify folder."""
    return os.path.join(mount, "_verify", *parts)

def ship_sides():
    """(here, there): this machine's _verify folder name and the other
    computer's ("mac"/"pc")."""
    here = SHIP_FOLDER if SHIP_FOLDER in ("mac", "pc") else ("pc" if IS_WINDOWS else "mac")
    return here, ("pc" if here == "mac" else "mac")

# What the other computer's --projects needs of a ledger row, nothing more:
# the snapshot is a few MB for thousands of frames, not a copy of the ledger.
_SNAPSHOT_FIELDS = ("filename", "target", "displayName", "scope", "camera", "device",
                    "sourceType", "night", "exposureSeconds", "filter", "gain", "size", "sha256", "origin",
                    "archiveLocation", "archivePath", "archiveShippedAt", "archiveVerifiedAt",
                    "identityGuessed",
                    # 1.7.1: what the other computer's SCAN needs to judge a camera
                    # file: was this copy verified (a baseline row never was), and
                    # has the camera file since been cleared
                    "verifiedAtImport", "checksumSkipped", "clearedFromCamera", "importedAt")

def _dest_present(dest, fn, cache):
    """Is dest/fn on this computer's disk right now? One listing per folder
    (thousands of rows must not mean thousands of stats, and a sleeping
    volume fails once, not every time)."""
    names = cache.get(dest)
    if names is None:
        try:
            names = set(os.listdir(dest))
        except OSError:
            names = set()
        cache[dest] = names
    return fn in names

def write_ledger_snapshot(state, mount=None):
    """After a ship: this machine's light rows, each saying whether its frame
    is still on this disk, in its own _verify folder (the one place on the
    archive it may change files), for the other computer's --projects
    (1.7.0). Never replaces another computer's snapshot. A failure only
    warns: the ship itself is done and recorded."""
    if not isinstance(state.ledger, dict):
        return None
    mount = mount or ARCHIVE_MOUNT
    ok, _why = archive_check(mount)
    if not ok:
        return None                     # a share that just went away: nothing to wait on
    path = _verify_path(mount, SHIP_FOLDER, LEDGER_SNAPSHOT_NAME)
    try:
        _confine(path, "the ledger snapshot")
        old = _read_json_file(path)
        if old.get("machineUid") and old["machineUid"] != machine_id():
            warn(f"The ledger snapshot in _verify\\{SHIP_FOLDER} was written by another computer "
                 f"({old.get('machine') or '?'}) and was not replaced: two computers must never "
                 f"share one ASTRO_SHIP_FOLDER.")
            return None
        rows, cache = {}, {}
        for key, row in (state.ledger.get("files") or {}).items():
            if not isinstance(row, dict):
                continue
            # every row since 1.7.1, not only the lights: the other computer's
            # scan must recognise a stack, a panel or a rider it already has
            # (the project layer keeps filtering lights on its side)
            slim = {k: row[k] for k in _SNAPSHOT_FIELDS if k in row}
            dest, fn = row.get("dest"), row.get("filename")
            if isinstance(dest, str) and isinstance(fn, str):
                slim["here"] = _dest_present(dest, fn, cache)
                slim["dayKey"] = _day_key(dest)     # which Day folder: its calibration links by this
            rows[key] = slim
        _atomic_write_json(path, {"schema": "ledger-snapshot/1", "machine": MACHINE_LABEL,
                                  "machineId": machine_identity()["slug"],
                                  "machineUid": machine_id(), "at": _utc_iso(),
                                  "files": rows, "customNames": state.custom_names or {},
                                  "calibration": _calibration_links(state.ledger),
                                  # 1.7.1: the other computer's scan reads these too
                                  "library": _library_slim(state.ledger),
                                  "discarded": _discarded_slim(state.ledger),
                                  "skiplist": [x for x in (state.skiplist or []) if isinstance(x, str)],
                                  "equipment": _equipment_slim()})
        return path
    except OSError as e:
        warn(f"The ledger snapshot for the other computer could not be written ({e}); "
             f"its --projects will not see this computer's sessions until the next ship.")
        return None

SNAPSHOT_STALE_HOURS = 36       # the ship runs twice a day; older than this and the Mac hasn't reached the archive

def _library_slim(ledger):
    """This computer's calibration Library, slim, for the other computer's scan
    (1.7.1): which camera files it holds, at what size, and whether that copy
    was verified."""
    out = {}
    for key, c in ((ledger or {}).get("calibration") or {}).items():
        if not isinstance(c, dict) or not isinstance(key, str):
            continue
        out[key] = {"frameType": c.get("frameType"), "filename": c.get("filename"),
                    "size": c.get("size"), "sha256": c.get("sha256"),
                    "verifiedAtImport": bool(c.get("verifiedAtImport"))}
    return out

def _discarded_slim(ledger):
    """What this computer binned with DISCARD (relpath|size -> the bytes it
    binned, from which camera): the other computer's scan must not import a
    frame Brett binned on purpose (1.7.1)."""
    out = {}
    for key, r in ((ledger or {}).get("discarded") or {}).items():
        if not isinstance(r, dict) or not isinstance(key, str):
            continue
        out[key] = {"relpath": r.get("relpath"), "size": r.get("size"), "sha256": r.get("sha256"),
                    "camera": r.get("camera"), "stillOnCamera": bool(r.get("stillOnCamera"))}
    return out

def _equipment_slim():
    """The scopes this computer's equipment.json adds beyond the built-in
    table (focal length -> name), so the other computer names them the same
    way (1.7.1, read-only there)."""
    try:
        return {str(fl): name for fl, name in load_equipment_scope_lookup().items()
                if fl not in SCOPE_LOOKUP and isinstance(name, str)}
    except Exception:
        return {}

def _day_key(dest):
    """A light row's Day folder, as the calibration links name it (linkedInto):
    relative to the frame folder, '/'-separated. None when it isn't under it."""
    try:
        rel = _rel(dest, DEST_DIR)
    except ValueError:
        return None
    return None if rel.startswith("..") else rel

def _calibration_links(ledger):
    """The ledger's calibration frames that are linked into a Day folder, slim:
    what kind, which folders, and which copies the archive has verified. This
    is what the project layer needs to say what calibration a session has."""
    out = {}
    for key, c in ((ledger or {}).get("calibration") or {}).items():
        if not isinstance(c, dict) or c.get("frameType") not in LIB_SUBDIR:
            continue
        links = [l for l in (c.get("linkedInto") or []) if isinstance(l, str)]
        if not links:
            continue
        copies = c.get("archive") if isinstance(c.get("archive"), dict) else {}
        out[key] = {"frameType": c["frameType"], "filename": c.get("filename"), "linkedInto": links,
                    "shipped": [l for l in links if isinstance(copies.get(l), dict) and copies[l].get("verifiedAt")],
                    # 1.7.2: what the night panel says about each frame
                    "exposureSeconds": c.get("exposureSeconds"), "gain": c.get("gain"),
                    "filter": c.get("filter") or ""}
    return out

def _calibration_index(cal_maps):
    """link (a Day folder key, or a target folder for a mosaic) -> counts per kind,
    from this computer's ledger and the other's snapshot together."""
    idx = {}
    for cal in cal_maps:
        for key, c in (cal or {}).items():
            kind = LIB_SUBDIR.get(c.get("frameType")) if isinstance(c, dict) else None
            if not kind:
                continue
            # one frame, however many computers linked their own copy of it
            # (1.7.1): identified by its camera path, the ledger key
            ident = str(key).split(CAMERA_KEY_SEP, 1)[0]
            for link in c.get("linkedInto") or []:
                if isinstance(link, str):
                    n = idx.setdefault(link, {"biases": set(), "darks": set(), "flats": set(), "shipped": set(),
                                              "_facts": {}})
                    n[kind].add(ident)
                    if link in (c.get("shipped") or []):
                        n["shipped"].add(ident)
                    n["_facts"][ident] = (kind, c.get("exposureSeconds"), c.get("gain"), c.get("filter") or "")
    return idx

def _calibration_for(idx, day_keys):
    """Counts for a set of Day folder keys: a link matches its own folder, or any
    folder above it (a mosaic's shared calibration sits on the target folder)."""
    acc = {"biases": set(), "darks": set(), "flats": set(), "shipped": set()}
    seen = set()
    for dk in day_keys:
        if not isinstance(dk, str):
            continue
        parts = dk.split("/")
        for i in range(1, len(parts) + 1):
            link = "/".join(parts[:i])
            if link in idx and link not in seen:
                seen.add(link)
                for k in acc:
                    acc[k] |= idx[link][k]
    return {k: len(v) for k, v in acc.items()}

def _calibration_detail_for(idx, day_keys):
    """1.7.2, the night panel: beside the counts, what the linked frames are:
    the darks' exposures and gains, the flats' filters, the biases' gains."""
    out = {"darkExposures": set(), "darkGains": set(), "flatFilters": set(), "biasGains": set()}
    seen = set()
    for dk in day_keys:
        if not isinstance(dk, str):
            continue
        parts = dk.split("/")
        for i in range(1, len(parts) + 1):
            link = "/".join(parts[:i])
            if link in idx and link not in seen:
                seen.add(link)
                for kind, exp, gain, flt in (idx[link].get("_facts") or {}).values():
                    try:
                        if kind == "darks":
                            if exp is not None:
                                out["darkExposures"].add(float(exp))
                            if gain is not None:
                                out["darkGains"].add(int(gain))
                        elif kind == "flats":
                            out["flatFilters"].add(str(flt) if flt else "unrecorded")
                        elif kind == "biases" and gain is not None:
                            out["biasGains"].add(int(gain))
                    except (TypeError, ValueError):
                        continue
    return {k: sorted(v) for k, v in out.items()}

def load_ledger_snapshot(path, warnings):
    """The other computer's snapshot: (rows, meta). Rows are {} when the file
    can't be used, and `warnings` says why; meta carries who wrote it, when,
    and how old it is, for projects.json and the panel."""
    d = _read_json_file(path)
    meta = {"file": os.path.basename(path), "machine": d.get("machine") if isinstance(d.get("machine"), str) else None,
            "at": d.get("at") if isinstance(d.get("at"), str) else None, "rows": 0, "age_hours": None,
            "calibration": d.get("calibration") if isinstance(d.get("calibration"), dict) else {}}
    schema = d.get("schema")
    major = schema.split("/", 1)[1] if isinstance(schema, str) and schema.startswith("ledger-snapshot/") else "1"
    if not major.isdigit() or int(major) > 1:
        warnings.append(f"{meta['file']} was written by a newer importer ({schema}): update this "
                        f"copy first; its sessions were not counted")
        return {}, meta
    files = d.get("files")
    if not isinstance(files, dict) or not files:
        warnings.append(f"{path}: no ledger rows could be read")
        return {}, meta
    meta["rows"] = len(files)
    if meta["at"]:
        try:
            at = datetime.fromisoformat(meta["at"].replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - at).total_seconds() / 3600
            meta["age_hours"] = round(age, 1)
            if age > SNAPSHOT_STALE_HOURS:
                who = meta["machine"] or "other computer"
                warnings.append(f"the {who}'s record on the archive is {int(age // 24)} day(s) old "
                                f"(its last ship reached the archive on {meta['at'][:10]}): its newest "
                                f"sessions may be missing, and datasets still being captured may look "
                                f"ready too soon")
        except ValueError:
            pass
    return files, meta

def other_ledger_snapshot(mount=None):
    """The other computer's ledger snapshot on the archive, when it is there."""
    _here, there = ship_sides()
    path = _verify_path(mount or ARCHIVE_MOUNT, there, LEDGER_SNAPSHOT_NAME)
    return path if os.path.isfile(path) else None

# ── The other computer's record (1.7.1) ──────────────────────────────────────
# Two computers import now, each with its own ledger (a rule that never
# changes: the SAFE gate and discard trust only THIS ledger). The archive is
# the one truth, and each computer leaves its record there (the snapshot
# above). A scan reads the other computer's record so a frame it already
# imported and verified is not offered again, and is named for what it is.
# Read-only, never a proof for deleting anything, and absent = everything new.
OTHER_RECORD_ON = _env_flag("ASTRO_OTHER_RECORD", True)
_OTHER_CACHE = {"path": None, "sig": None, "rec": None}
_OTHER_WARNED = set()

def _hours_since(iso):
    try:
        at = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return round((datetime.now(timezone.utc) - at).total_seconds() / 3600, 1)
    except (TypeError, ValueError):
        return None

class OtherRecord:
    """What the other computer's ledger snapshot says it has: camera files by
    relative path (and camera, for a Seestar), its calibration Library, what
    it binned, its target names, its never-import list and its scopes."""
    def __init__(self, d, path):
        self.path = path
        self.machine = d.get("machine") if isinstance(d.get("machine"), str) and d.get("machine") \
            else "the other computer"
        self.at = d.get("at") if isinstance(d.get("at"), str) else None
        self.age_hours = _hours_since(self.at) if self.at else None
        self.stale = self.age_hours is None or self.age_hours > SNAPSHOT_STALE_HOURS
        self.files = {}
        for key, row in (d.get("files") or {}).items():
            if isinstance(row, dict) and isinstance(key, str):
                self.files.setdefault(key.split(CAMERA_KEY_SEP, 1)[0], []).append(row)
        self.library = d.get("library") if isinstance(d.get("library"), dict) else {}
        self.discarded = d.get("discarded") if isinstance(d.get("discarded"), dict) else {}
        self.names = {k: v for k, v in (d.get("customNames") or {}).items()
                      if isinstance(k, str) and isinstance(v, str)} \
            if isinstance(d.get("customNames"), dict) else {}
        self.skiplist = [x for x in (d.get("skiplist") or []) if isinstance(x, str)] \
            if isinstance(d.get("skiplist"), list) else []
        self.equipment = {}
        for fl, name in ((d.get("equipment") or {}).items() if isinstance(d.get("equipment"), dict) else ()):
            try:
                self.equipment[int(fl)] = str(name)
            except (TypeError, ValueError):
                pass

    def backed_up(self, relpath, size, camera=None):
        """None, or how the other computer holds this camera file: only a row
        it VERIFIED at import counts (a baseline or an unchecked copy never
        does), at this size, and for a Seestar from this camera."""
        for row in self.files.get(relpath, ()):
            if camera is not None:
                rc = _row_camera(row)
                if rc is not None and rc != camera:
                    continue
            if row.get("size") != size:
                continue
            # a copy verified on the archive always counts; one verified at
            # import counts only while the other computer still holds it
            # ("here", written by its ship; absent in a 1.7.0 record)
            if not (row.get("archiveVerifiedAt")
                    or (row.get("verifiedAtImport") and row.get("here") is not False)):
                continue
            return {"machine": self.machine, "archived": bool(row.get("archiveVerifiedAt")),
                    "sha256": row.get("sha256") if isinstance(row.get("sha256"), str) else None}
        return None

    def library_has(self, relpath, size):
        c = self.library.get(relpath)
        if isinstance(c, dict) and c.get("verifiedAtImport") and c.get("size") in (None, size):
            return {"machine": self.machine}
        return None

    def binned(self, relpath, size, camera=None):
        """The record of a DISCARD of this camera file on the other computer,
        if any (the caller still hashes the file against it: path and size
        are not identity, 1.4.3 H11)."""
        r = self.discarded.get(f"{relpath}|{size}")
        if not isinstance(r, dict) or r.get("stillOnCamera"):
            return None
        if camera is not None and r.get("camera") not in (None, camera):
            return None
        return r

    def summary(self):
        return {"machine": self.machine, "at": self.at, "ageHours": self.age_hours,
                "stale": self.stale, "files": sum(len(v) for v in self.files.values())}

def other_record():
    """The other computer's record for a scan, or None: switched off
    (ASTRO_OTHER_RECORD=off), no archive, no snapshot, or one this version
    can't read (said once). Cached by the file's date and size, so the panel's
    frequent scans don't re-read megabytes."""
    if not OTHER_RECORD_ON:
        return None
    try:
        if not os.path.isdir(ARCHIVE_MOUNT):
            return None
        path = other_ledger_snapshot()
        if not path:
            return None
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    if _OTHER_CACHE["path"] == path and _OTHER_CACHE["sig"] == sig:
        return _OTHER_CACHE["rec"]
    _confine(path, "the other computer's record")
    d = _read_json_file(path)
    rec = None
    schema = d.get("schema") if isinstance(d, dict) else None
    major = schema.split("/", 1)[1] if isinstance(schema, str) and schema.startswith("ledger-snapshot/") else "1"
    if not major.isdigit() or int(major) > 1:
        if path not in _OTHER_WARNED:
            _OTHER_WARNED.add(path)
            warn(f"The other computer's record ({path}) was written by a newer importer ({schema}): "
                 f"update this copy. Until then every frame on a camera counts as new here.")
    elif isinstance(d, dict) and isinstance(d.get("files"), dict):
        rec = OtherRecord(d, path)
    _OTHER_CACHE.update(path=path, sig=sig, rec=rec)
    return rec

def snapshot_quietly(state):
    """After a change to this computer's rows outside a ship (a discard, a
    merge, a filter fix): refresh the record the other computer reads, when
    the archive is there. Quiet when it isn't: the next ship writes it."""
    try:
        if state is not None and state.has_ledger() and os.path.isdir(ARCHIVE_MOUNT):
            ok, _why = archive_check(ARCHIVE_MOUNT, write_test=False)
            if ok:
                write_ledger_snapshot(state)
    except Exception:
        pass

def _snapshot_custom_names(paths):
    """The custom names the other computer's snapshot(s) carry."""
    names = {}
    for p in paths:
        d = _read_json_file(p)
        cn = d.get("customNames") if isinstance(d, dict) else None
        if isinstance(cn, dict):
            names.update({k: v for k, v in cn.items() if isinstance(k, str) and isinstance(v, str)})
    return names

def projects_inputs(state, extra_ledgers=()):
    """What the project layer reads besides this computer's own ledger:
    the other computer's ledger snapshot on the archive, by itself, plus any
    --with-ledger file; and the custom names, the snapshot's under this
    computer's own. Returns (ledger paths, custom names)."""
    extra = list(extra_ledgers)
    for p in extra:
        _confine(p, "--with-ledger")
    snap = other_ledger_snapshot()
    if snap and os.path.realpath(snap) not in {os.path.realpath(x) for x in extra}:
        info(f"Reading the {ship_sides()[1].upper() if ship_sides()[1] == 'pc' else 'Mac'}'s "
             f"ledger snapshot: {snap}")
        extra.append(snap)
    names = _snapshot_custom_names(extra)
    names.update(state.custom_names or {})
    return extra, names

def ship_log_path(mount=None):
    """This machine's own ship log: _verify\\mac\\shipped.jsonl on the Mac,
    _verify\\pc\\shipped-pc.jsonl on the PC (1.7.0)."""
    return _verify_path(mount or ARCHIVE_MOUNT, SHIP_FOLDER, SHIP_LOG_NAME)

def _os_reason(e):
    """Why an archive operation failed, in words that point at the fix."""
    why = e.strerror or str(e)
    if IS_MAC and e.errno == errno.EPERM:
        why += "; macOS may be keeping this program away from the share (Privacy & Security)"
    elif e.errno in (errno.EACCES, errno.EPERM):
        why += "; the share's rights may need the PC setup (PC-SYNC.md)"
    return why

def archive_check(mount=None, write_test=True):
    """(True, "") when the archive is mounted AND alive, else (False, why).
    After a PC reboot or power cut a stale SMB mount can still list directories
    from cache while refusing every write (seen 19 Sep 2026), so the check also
    writes and removes a scratch file, in this machine's own _verify folder:
    the one place on the archive the share user may delete (1.7.0). The reason
    is said, because "not mounted", "the PC is asleep" and "macOS keeps this
    program out" all used to read "not reachable" (1.7.0, fix d)."""
    mount = mount or ARCHIVE_MOUNT
    try:
        if not os.path.isdir(mount):
            return False, ("the folder isn't there" if IS_WINDOWS else "the share isn't mounted")
        if not any(os.path.isdir(os.path.join(mount, r)) for r in SHIP_ROOTS.values()):
            return False, "none of S30P, S30, S50, S50P or 'ZWO Askar Scopes' is in it"
    except OSError as e:
        return False, _os_reason(e)
    if write_test:
        own = _verify_path(mount, SHIP_FOLDER)
        _confine(own, "the archive probe")
        try:
            os.makedirs(own, exist_ok=True)
            probe = os.path.join(own, f".ship-probe-{os.getpid()}")
            with open(probe, "w") as f:
                f.write(now_stamp())
            os.remove(probe)
        except OSError as e:
            return False, f"can't write in _verify{os.sep}{SHIP_FOLDER} ({_os_reason(e)})"
    return True, ""

def archive_reachable(mount=None, write_test=True):
    """True when the archive is mounted AND alive (archive_check says why not)."""
    return archive_check(mount, write_test)[0]

def _archive_folders(root_dir):
    """The folders directly under one archive root (a listing the ship plan
    makes once per root, not once per frame; 1.7.1 review)."""
    try:
        return [d for d in os.listdir(root_dir) if os.path.isdir(os.path.join(root_dir, d))]
    except OSError:
        return []

def _ship_target_folder(root_dir, display, mosaic, listing=None):
    """Archive folder for a Mac display name. Prefer a folder that already
    exists on the archive for the same catalogue code; else build one in the
    archive's 'Name (CODE)' form (bare code where the name is generic).
    `listing`: the root's folders, when the caller already has them."""
    disp = re.sub(r"\s+\(mosaic\)$", "", display or "").strip()
    m = _DISPLAY_RE.match(disp)
    code, name = (m.group(1).strip(), m.group(2).strip()) if m else (disp, "")
    want_suffix = " (mosaic)" if mosaic else ""
    existing = _archive_folders(root_dir) if listing is None else listing
    def _norm(x):
        return re.sub(r"[\s_]+", "", x or "").lower()
    by_name = None
    for d in existing:
        base = d[:-9] if d.endswith(" (mosaic)") else d
        is_m = d.endswith(" (mosaic)")
        if is_m != bool(mosaic):
            continue
        mm = re.match(r"^(.*?)\s*\(([^()]+)\)$", base)
        dcode = mm.group(2).strip() if mm else base.strip()
        dname = mm.group(1).strip() if mm else ""
        if dcode.lower() == code.lower() or base.lower() == disp.lower():
            return d
        # camera token differs from the archive code but the common name is
        # the same: "LDN 1163 - Lion Nebula" -> "Lion Nebula (Sh2-132)"
        if by_name is None and name and dname and _norm(dname) == _norm(name) \
                and _norm(name) not in {_norm(g) for g in _GENERIC_NAMES}:
            by_name = d
        # the archive code appears inside a display that has no separator:
        # "SH2-171 Teddy Bear" -> "Teddy Bear Nebula (Sh2-171)"
        if by_name is None and not name and dcode and len(_norm(dcode)) >= 4 \
                and _norm(dcode) in _norm(disp):
            by_name = d
    if by_name:
        return by_name
    if not name or name.lower() in _GENERIC_NAMES:
        return code + want_suffix
    return f"{name} ({code}){want_suffix}"

def _file_night_any(filename):
    return _seestar_file_night(filename)   # both camera families stamp yyyymmdd-hhmmss

class _DayMap:
    """Night -> Day number for one archive target folder (or mosaic panel folder).
    `seed` adds nights this machine's ship already started into a Day folder
    (its own log): a copy the PC set aside leaves that Day empty, and the
    retry must go back into it, not open the next Day (1.7.0)."""
    def __init__(self, folder, seestar, seed=None):
        self.folder, self.seestar = folder, seestar
        self.nights, self.max_n, self.token = {}, 0, None
        try:
            entries = os.listdir(folder)
        except OSError:
            entries = []
        toks = {}
        for d in entries:
            m = _E_DAY_RE.match(d)
            if not m or not os.path.isdir(os.path.join(folder, d)):
                continue
            n = int(m.group(2)); self.max_n = max(self.max_n, n)
            toks[m.group(1)] = toks.get(m.group(1), 0) + 1
            try:
                for fn in os.listdir(os.path.join(folder, d)):
                    nt = _file_night_any(fn)
                    if nt:
                        self.nights.setdefault(nt, n)
            except OSError:
                pass
        if toks:
            self.token = max(toks, key=toks.get)
        for nt, n in (seed or {}).items():
            self.nights.setdefault(nt, n)
            self.max_n = max(self.max_n, n)
    def day_for(self, night):
        if night in self.nights:
            return self.nights[night]
        self.max_n += 1
        self.nights[night] = self.max_n
        return self.max_n
    def dirname(self, n, mac_token, target_name):
        if self.seestar:
            return f"{self.token or mac_token}_sub Day {n}"
        return f"{target_name} Day {n}"

_FITS_EXT = (".fit", ".fits", ".fts")

def _find_moved_file(dest, filename, size, index, allow_prefixed=False):
    """A frame the ledger placed in a Day folder may since have been gathered
    into a flat lights/ folder (Collect Lights, or by hand). Look for it by
    name and size anywhere under the target folder, walking up from the Day
    folder to the first folder that is not a Day/lights/panels level. One
    directory walk per target folder, cached in `index`.
    allow_prefixed (the ship only, 1.7.0, fix b): also a copy renamed
    "<session folder>_<original name>", as Collect Lights names them in
    lights/lights. Same size isn't proof, so only a caller that checks the
    bytes against the ledger's hash may ask for it (the ship does, before it
    writes anything); the Space view never does."""
    d = os.path.normpath(dest)
    for _ in range(3):
        parent = os.path.dirname(d)
        if not parent or parent == d:
            return None
        d = parent
        base = os.path.basename(d)
        if base in ("lights", "panels") or _MAC_DAY_RE.match(base):
            continue
        if d not in index:
            _confine(d, "the moved-frame search")
            idx = {}
            if os.path.isdir(d):
                for root, _dirs, fns in os.walk(d):
                    for fn in fns:
                        idx.setdefault(fn, []).append(os.path.join(root, fn))
            index[d] = idx
        cands = list(index[d].get(filename, []))
        if allow_prefixed and filename.lower().endswith(_FITS_EXT):
            pkey = ("prefixed", d)
            if pkey not in index:
                pidx = {}
                for fn, paths in index[d].items():
                    for i, ch in enumerate(fn):
                        if ch == "_" and fn[i + 1:].lower().endswith(_FITS_EXT):
                            pidx.setdefault(fn[i + 1:], []).extend(paths)
                index[pkey] = pidx
            cands += index[pkey].get(filename, [])
        for cand in cands:
            try:
                if size is None or os.path.getsize(cand) == size:
                    return cand
            except OSError:
                pass
        return None
    return None

def _is_unshipped_rider(e):
    """A per-sub JPEG preview ledgered by 1.3.x–1.4.1 that no longer ships
    (riders off). 'mw-jpg' also names the Milky Way keeper stack's own JPG —
    that one is a stack preview and keeps shipping."""
    if SEESTAR_IMPORT_SUB_JPEGS:
        return False
    st = e.get("sourceType")
    if st == "sub-jpg":
        return True
    return st == "mw-jpg" and _stack_n(e.get("filename") or "") is None

def only_on_this_machine(state):
    """Frames whose one copy is here: cleared from a camera, verified at
    import, not yet PC-verified on the archive (riders don't ship, so don't count)."""
    if not state.ledger:
        return 0
    return sum(1 for e in state.ledger["files"].values()
               if e.get("clearedFromCamera") and e.get("verifiedAtImport")
               and not e.get("archiveVerifiedAt") and not _is_unshipped_rider(e))

# 1.10.2: "only on this computer" is said only of a copy that is on this
# computer, or that can't be looked for. On Brett's Mac (16 Nov 2026) the line
# read "421 frames only on the Mac" for 421 ledger rows whose files were not on
# the Mac at all: moved or deleted by hand long before, never recorded on the
# archive. Those are counted apart and never called safe or unsafe here.
def _live_workbench_roots():
    """The import folders of this computer that are there to be looked in: a
    root that is missing or empty (a disk not connected) tells nothing, and a
    row under it is never taken for gone."""
    out = []
    for r in (DEST_DIR, LIBRARY_DIR, SEESTAR_DEST_S30, SEESTAR_DEST_S50,
              SEESTAR_DEST_S30_ORIG, SEESTAR_DEST_S50PRO, SEESTAR_DEST_S50PRO_STARFRONT):
        try:
            if r and os.path.isdir(r) and os.listdir(r):
                out.append(os.path.normcase(os.path.abspath(r)) + os.sep)
        except OSError:
            pass
    return out

def _copy_state(e, cache, roots):
    """Where this computer's copy of a ledger frame stands: "here"; "gone"
    (its folder is there and the file is not, or the folder itself has gone
    from a workbench that is there: moved or deleted by hand); or "unknown"
    (no path in the row, the workbench not there, a disk that would not
    answer). Unknown is never taken for gone. One listing per folder."""
    dest, fn = e.get("dest"), e.get("filename")
    if not isinstance(dest, str) or not isinstance(fn, str) or not dest or not fn:
        return "unknown"
    names = cache.get(dest)
    if names is None:
        try:
            names = set(os.listdir(dest))
        except FileNotFoundError:
            names = "missing"
        except OSError:
            names = "unreadable"
        cache[dest] = names
    if names == "unreadable":
        return "unknown"
    if names == "missing":
        d = os.path.normcase(os.path.abspath(dest)) + os.sep
        return "gone" if any(d.startswith(r) for r in roots) else "unknown"
    return "here" if fn in names else "gone"

def copies_here(state):
    """(only here, not found): of the frames cleared from a camera, verified
    at import and not yet verified on the archive (riders aside), how many
    have their one copy on this computer (or can't be looked for), and how
    many are in the ledger but no longer on this computer."""
    if not state.ledger:
        return 0, 0
    cache, roots = {}, _live_workbench_roots()
    here = gone = 0
    for e in state.ledger["files"].values():
        if e.get("clearedFromCamera") and e.get("verifiedAtImport") \
                and not e.get("archiveVerifiedAt") and not _is_unshipped_rider(e):
            if _copy_state(e, cache, roots) == "gone":
                gone += 1
            else:
                here += 1
    return here, gone

def status_unknown(why="the ledger can't be read"):
    """The status line when it can't be worked out: never "safe" (1.5.3).
    The panel shows it too when computing the line fails."""
    return {"safe": False, "onlyHere": None, "machine": "PC" if IS_WINDOWS else "Mac",
            "text": f"Status unknown: {why}"}

def status_summary(state):
    """The one status line the panel and the app show (1.5.3). Never "safe"
    when the ledger can't be read."""
    machine = "PC" if IS_WINDOWS else "Mac"
    if getattr(state, "ledger_corrupt", False):
        return status_unknown()
    if state.ledger and (state.ledger.get("version") or 0) > LEDGER_VERSION:
        # written by a newer importer: this one can't vouch for its rows
        return status_unknown("the ledger is from a newer version of the importer")
    if not state.ledger:
        return _status_with_alarms({"safe": True, "onlyHere": 0, "text": "Nothing imported yet",
                                    "machine": machine}, quiet=True)
    n, gone = copies_here(state)
    where = "this PC" if IS_WINDOWS else "the Mac"
    text = "Everything is safe" if n == 0 else \
        f"{n:,} frame{'' if n == 1 else 's'} only on {where}"
    s = {"safe": n == 0, "onlyHere": n, "text": text, "machine": "PC" if IS_WINDOWS else "Mac"}
    if gone:
        # in the ledger, cleared from a camera, no longer on this computer and
        # never verified on the archive: said apart, and only when there are any
        s["notFound"] = gone
        s["text"] = (f"Everything on {where} is safe" if n == 0 else text) + \
            f" · {gone:,} frame{'' if gone == 1 else 's'} in the ledger not found here or on the archive"
    return _status_with_alarms(s, quiet=n == 0)

def _status_with_alarms(s, quiet):
    """A standing alarm (1.10.1: the archive's records lost history, the PC's
    nightly failed) leads the status line and it is never "safe" then; the
    frames-only-here count follows when there is one. `alarm` is the first
    alarm's short words (the Observatory's status line shows it), `alarms`
    all of them."""
    try:
        alarms = active_alarms()
    except Exception:
        alarms = []
    if alarms:
        s["alarm"] = alarms[0]["short"]
        s["alarms"] = alarms
        s["safe"] = False
        s["text"] = alarms[0]["short"] + ("" if quiet else f" · {s['text']}")
    return s

# Names the operating system leaves in folders; never counted as Brett's files.
_SPACE_JUNK = {".DS_Store", "Icon\r", "Thumbs.db", "desktop.ini"}

def _space_target_folder(dest):
    """The target folder above a Day, lights or panels folder."""
    d = os.path.normpath(dest)
    for _ in range(3):
        base = os.path.basename(d)
        if base in ("lights", "panels") or _MAC_DAY_RE.match(base):
            d = os.path.dirname(d)
        else:
            break
    return d

def mac_space(state):
    """What this computer's copies are worth keeping (1.5.5): the 'Space on this
    Mac' view. Read-only: it lists and measures, and never moves or deletes a
    file (Brett deletes files on his own disks himself).

    Every frame the ledger filed here that is still here counts as one of:
      safe      the PC's sweep re-hashed its archive copy and it matched
                (archiveVerifiedAt), so this copy can go
      waiting   shipped to the archive, not yet re-checked by the sweep
      onlyHere  not in the archive (not shipped yet, or never shipped: sub-JPEG riders)
      changed   no longer the size it was imported at: edited here, never "safe"
    Files in the same target folders that the ledger never filed (processing
    work, notes, a .partial) are 'yours': the archive doesn't have them, so a
    folder holding any is never safe as a whole. Grouped by target folder, with
    the Day folders that are safe on their own. Like the status line, it says
    nothing is safe when it can't read the ledger."""
    machine = "PC" if IS_WINDOWS else "Mac"
    kinds = ("safe", "waiting", "onlyHere", "changed", "yours")
    empty = lambda: {k: {"files": 0, "bytes": 0} for k in kinds}
    out = {"machine": machine, "checkedAt": now_stamp(), "totals": empty(),
           "gone": 0, "folders": [], "unknown": None}
    if getattr(state, "ledger_corrupt", False):
        out["unknown"] = "the ledger can't be read"
        return out
    if state.ledger and (state.ledger.get("version") or 0) > LEDGER_VERSION:
        out["unknown"] = "the ledger is from a newer version of the importer"
        return out
    if not state.ledger:
        return out
    benches = [os.path.normpath(r) for r in (DEST_DIR, SEESTAR_DEST_S30, SEESTAR_DEST_S30_ORIG,
                                             SEESTAR_DEST_S50, SEESTAR_DEST_S50PRO,
                                             SEESTAR_DEST_S50PRO_STARFRONT) if r]
    on_bench = lambda d: any(d == b or d.startswith(b + os.sep) for b in benches)
    tree_index = {}
    folders = {}          # target folder -> summary
    verdict = {}          # absolute path of a ledger file found here -> kind
    for e in state.ledger["files"].values():
        dest, fn = e.get("dest"), e.get("filename")
        if not dest or not fn or e.get("tidiedAt"):
            continue
        if e.get("origin") == "backfill" or e.get("archivePath"):
            continue      # back-catalogue rows live in the archive, not here
        if not on_bench(os.path.normpath(dest)):
            continue      # only this computer's workbench (never the archive or a library)
        path = os.path.join(dest, fn)
        if not os.path.isfile(path):
            path = _find_moved_file(dest, fn, e.get("size"), tree_index)
        if not path:
            out["gone"] += 1          # already off this computer
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if e.get("size") is not None and size != e.get("size"):
            kind = "changed"
        elif e.get("archiveVerifiedAt") and not _is_unshipped_rider(e):
            kind = "safe"
        elif e.get("archiveProblem"):
            kind = "onlyHere"     # the PC found its archive copy damaged or gone (1.7.1 review)
        elif e.get("archiveLocation") and not _is_unshipped_rider(e):
            kind = "waiting"
        else:
            kind = "onlyHere"
        verdict[os.path.normpath(path)] = (kind, size)
        top = _space_target_folder(dest)
        if top in benches or not on_bench(top):
            top = os.path.normpath(dest)     # never a whole camera tree as one "target"
        folders.setdefault(top, {
            "display": e.get("displayName") or e.get("target") or os.path.basename(top),
            "camera": e.get("camera") or "", "path": top, "totals": empty()})

    for top, f in folders.items():
        _confine(top, "the space view")
        t = f["totals"]
        days = {}         # folder directly under the target folder -> [bytes, all safe]
        for root, _dirs, fns in os.walk(top):
            rel = os.path.relpath(root, top)
            day = None if rel == os.curdir else os.path.join(top, rel.split(os.sep)[0])
            for fn in fns:
                if fn in _SPACE_JUNK:
                    continue
                p = os.path.normpath(os.path.join(root, fn))
                kind, size = verdict.get(p, (None, None))
                if kind is None:
                    kind = "yours"
                    try:
                        size = os.path.getsize(p)
                    except OSError:
                        size = 0
                t[kind]["files"] += 1
                t[kind]["bytes"] += size
                if day:
                    d = days.setdefault(day, [0, True])
                    d[0] += size
                    d[1] = d[1] and kind == "safe"
        f["wholeSafe"] = t["safe"]["files"] > 0 and all(
            t[k]["files"] == 0 for k in kinds if k != "safe")
        f["safeDays"] = [] if f["wholeSafe"] else [
            {"name": os.path.basename(d), "path": d, "bytes": v[0]}
            for d, v in sorted(days.items()) if v[1] and v[0]]
        for k in kinds:
            out["totals"][k]["files"] += t[k]["files"]
            out["totals"][k]["bytes"] += t[k]["bytes"]
        out["folders"].append(f)
    out["folders"].sort(key=lambda f: (-f["totals"]["safe"]["bytes"], f["display"].lower()))
    return out

def _space_or_unknown(state):
    """mac_space for the dashboard: a failure says 'can't tell', never 'safe'."""
    try:
        return mac_space(state)
    except Exception as e:                   # the dashboard must still render
        return {"machine": "PC" if IS_WINDOWS else "Mac", "checkedAt": now_stamp(),
                "totals": None, "gone": 0, "folders": [], "unknown": f"the check failed ({e})"}

def run_space(state):
    """--space: the 'Space on this Mac' view as text. Read-only."""
    sp = mac_space(state)
    here = "this PC" if IS_WINDOWS else "this Mac"
    gb = lambda b: f"{b / 1073741824:,.1f} GB" if b >= 1073741824 else f"{b / 1048576:,.0f} MB"
    if sp["unknown"]:
        print(f"Can't tell what is safe to delete on {here}: {sp['unknown']}. Nothing is marked safe.")
        return sp
    t = sp["totals"]
    print(f"Space on {here} (read-only; the importer never deletes from {here}):")
    for kind, label in (("safe", "safe to delete (checked on the archive PC)"),
                        ("waiting", "waiting for the PC's check"),
                        ("onlyHere", f"only on {here}: keep"),
                        ("changed", "changed since import: keep"),
                        ("yours", "your other files in those folders: keep")):
        if kind == "safe" or t[kind]["files"]:
            n = t[kind]["files"]
            print(f"  {gb(t[kind]['bytes']):>10}  {n:>7,} file{'' if n == 1 else 's'}  {label}")
    whole = [f for f in sp["folders"] if f["wholeSafe"]]
    part = [f for f in sp["folders"] if not f["wholeSafe"] and f["safeDays"]]
    if whole:
        print("\nWhole folders safe to delete:")
        for f in whole:
            print(f"  {gb(f['totals']['safe']['bytes']):>10}  {f['path']}")
    if part:
        print("\nDay folders safe to delete on their own (the rest of the target folder stays):")
        for f in part:
            for d in f["safeDays"]:
                print(f"  {gb(d['bytes']):>10}  {d['path']}")
    if not whole and not part:
        print("\nNothing is safe to delete yet: the PC's sweep hasn't re-checked any of these frames.")
    return sp

# ═══════════════════════════════════════════════════════════════════════════
# ASTRO DESK (1.6.0) — the archive, read-only, ready for processing
# The panel's Archive tab: what each target folder on the archive holds (nights,
# masters, processed files, finished pictures) and where it is, so a folder or
# file opens straight in PixInsight, Siril, SyQon or Photoshop. Target states
# and hours come from the Observatory's dataset when it is there. Nothing here
# writes, moves or deletes anything on the archive (no write probe either).
# ═══════════════════════════════════════════════════════════════════════════

DESK_ROOT_LABELS = {"S30P": "Seestar S30 Pro", "S30": "Seestar S30", "S50": "Seestar S50",
                    "S50P": "Seestar S50 Pro", "ZWO Askar Scopes": "ASIAir (Askar)"}
# Files the Archive tab may open with their default app. Never programs or
# shortcuts: os.startfile would run them.
DESK_OPENABLE = {".fit", ".fits", ".fts", ".xisf", ".tif", ".tiff", ".jpg", ".jpeg",
                 ".png", ".psd", ".psb", ".xosm"}
_DESK_FRAME_EXT = {".fit", ".fits", ".fts"}
_DESK_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".psd", ".psb"}
_DESK_PROCESSED_EXT = {".xisf", ".tif", ".tiff", ".psd", ".psb", ".xosm"}
_DESK_MASTER_RE = re.compile(r"master|integration|drizzle|_stacked|stacked_|^stack_", re.I)
_DESK_FINAL_RE = re.compile(r"final|export|print|_v\d+\b|edit", re.I)
_DESK_FINAL_DIR_RE = re.compile(r"export|final|print|processed|output", re.I)
DESK_MAX_ENTRIES = 20000      # files looked at per folder listing
DESK_MAX_LIST = 300           # rows returned per section

def archive_resolve(rel):
    """Absolute path for a "/"-separated path inside the archive, or None for
    anything that is absolute, climbs out (..), or resolves outside it."""
    if not isinstance(rel, str):
        return None
    rel = rel.replace("\\", "/")
    # absolute paths, drive letters and ":" (Windows streams) are refused
    # outright rather than read as names inside the archive
    if rel.startswith("/") or ":" in rel or os.path.isabs(rel):
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    path = os.path.join(ARCHIVE_MOUNT, *parts)
    return path if _within(path, ARCHIVE_MOUNT) else None

def _desk_rel(path):
    return _rel(path, ARCHIVE_MOUNT)

def _desk_remap(dataset_path):
    """An Observatory path ("D:\\Astro Image Data\\S30P\\Squid Nebula (Sh2-129)")
    as a path inside this machine's archive: its last two parts, so the drive
    letter (D: in the snapshot, E: in the importer) never matters."""
    parts = [p for p in re.split(r"[\\/]+", dataset_path or "") if p]
    return "/".join(parts[-2:]) if len(parts) >= 2 else None

def load_observatory_dataset(path=None):
    """The Observatory's dataset (a JSON object with targets[]), or None."""
    path = path or OBSERVATORY_DATASET
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("targets"), list) else None

def archive_index(dataset=None):
    """Every target folder on the archive, joined with the Observatory's view
    of it (state, the evidence behind it, hours, nights, filters) when the
    dataset is there. Read-only: lists folder names, opens no files."""
    reachable = archive_reachable(write_test=False)
    if dataset is None:
        dataset = load_observatory_dataset()
    items, seen = [], set()
    if dataset:
        for t in dataset.get("targets") or []:
            cards = {c.get("camera"): c for c in t.get("statusCards") or [] if isinstance(c, dict)}
            for p in t.get("programmes") or []:
                rel = _desk_remap(p.get("path"))
                if not rel or rel in seen:
                    continue
                seen.add(rel)
                card = cards.get(p.get("camera")) or {}
                path = archive_resolve(rel)
                items.append({
                    "target": t.get("name") or rel.split("/")[-1],
                    "codes": t.get("codes") or [],
                    "camera": p.get("camera") or "",
                    "root": DESK_ROOT_LABELS.get(rel.split("/")[0], rel.split("/")[0]),
                    "rel": rel,
                    "state": card.get("state") or t.get("state"),
                    "evidence": card.get("evidence") or "",
                    "hours": round(float(p.get("hours") or 0), 2),
                    "lights": int(p.get("lights") or 0),
                    "nights": int(p.get("nights") or 0),
                    "lastNight": p.get("lastNight"),
                    "filters": p.get("filters") or {},
                    "masters": int(p.get("masters") or 0),
                    "finals": int(p.get("processedFinals") or 0),
                    "mosaic": bool(p.get("mosaic")),
                    "exists": bool(path and os.path.isdir(path)),
                })
    if reachable:
        for root in SHIP_ROOTS.values():
            base = os.path.join(ARCHIVE_MOUNT, root)
            try:
                names = sorted(os.listdir(base))
            except OSError:
                continue
            for name in names:
                rel = f"{root}/{name}"
                if name.startswith(("_", ".")) or rel in seen or not os.path.isdir(os.path.join(base, name)):
                    continue
                seen.add(rel)
                items.append({"target": name, "codes": [], "camera": "", "rel": rel,
                              "root": DESK_ROOT_LABELS.get(root, root), "state": None,
                              "evidence": "", "hours": 0, "lights": 0, "nights": 0,
                              "lastNight": None, "filters": {}, "masters": 0, "finals": 0,
                              "mosaic": name.endswith(" (mosaic)"), "exists": True})
    return {"archive": ARCHIVE_LABEL, "reachable": reachable,
            "datasetFound": bool(dataset), "datasetPath": OBSERVATORY_DATASET,
            "generatedAt": (dataset or {}).get("generatedAt"),
            "sirilFound": os.path.exists(SIRIL_EXE), "sirilPath": SIRIL_EXE,
            "items": items}

def _desk_kind(name, parent_rel):
    stem, ext = os.path.splitext(name)
    ext = ext.lower()
    in_final_dir = any(_DESK_FINAL_DIR_RE.search(p) for p in parent_rel.split("/")[2:])
    if name.startswith("Stacked_") and ext in _DESK_FRAME_EXT | {".jpg", ".jpeg"}:
        return "autostack"
    if ext in _DESK_FRAME_EXT | {".xisf"} and _DESK_MASTER_RE.search(stem):
        return "master"
    if ext in _DESK_FRAME_EXT:
        return "frame"
    if ext in _DESK_IMAGE_EXT and (in_final_dir or _DESK_FINAL_RE.search(stem)) \
            and ext not in {".psd", ".psb"}:
        return "final"
    if ext in _DESK_PROCESSED_EXT or ext in _DESK_IMAGE_EXT:
        return "processed"
    return "other"

def archive_folder_listing(rel):
    """What one target folder holds, sorted for processing: its nights (Day
    folders and their frame counts), masters, processed files, finished
    pictures, Seestar autostacks and other folders. Read-only and capped."""
    path = archive_resolve(rel)
    if not path or not os.path.isdir(path):
        return None
    out = {"rel": _desk_rel(path), "abs": path, "nights": [], "masters": [], "processed": [],
           "finals": [], "autostacks": 0, "frames": 0, "folders": [], "working": False,
           "truncated": False}
    seen = 0

    def file_row(full):
        try:
            st = os.stat(full)
            size, mtime = st.st_size, datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
        except OSError:
            size, mtime = 0, None
        return {"name": os.path.basename(full), "rel": _desk_rel(full), "size": size, "date": mtime}

    def walk(folder, depth, night_row):
        nonlocal seen
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            return
        for e in entries:
            if seen >= DESK_MAX_ENTRIES:
                out["truncated"] = True
                return
            seen += 1
            if e.name.startswith("."):
                continue
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if e.name == SHIP_WORKING:
                    out["working"] = True
                    continue
                if depth == 0 and _E_DAY_RE.match(e.name):
                    row = {"name": e.name, "rel": _desk_rel(e.path), "frames": 0}
                    out["nights"].append(row)
                    walk(e.path, depth + 1, row)
                elif depth < 3:
                    if depth == 0 and night_row is None:
                        row = {"name": e.name, "rel": _desk_rel(e.path), "frames": 0}
                        out["folders"].append(row)
                        walk(e.path, depth + 1, row)
                    else:
                        walk(e.path, depth + 1, night_row)
                continue
            kind = _desk_kind(e.name, _desk_rel(folder))
            if kind == "frame":
                out["frames"] += 1
                if night_row is not None:
                    night_row["frames"] += 1
            elif kind == "autostack":
                out["autostacks"] += 1
            elif kind in ("master", "processed", "final"):
                bucket = out[{"master": "masters", "processed": "processed",
                              "final": "finals"}[kind]]
                if len(bucket) < DESK_MAX_LIST:
                    bucket.append(file_row(e.path))
                else:
                    out["truncated"] = True

    walk(path, 0, None)
    # Day folders in night order (Day 2 before Day 10)
    out["nights"].sort(key=lambda r: int(_E_DAY_RE.match(r["name"]).group(2)))
    for key in ("masters", "processed", "finals"):
        out[key].sort(key=lambda r: r.get("date") or "", reverse=True)
    return out

def _ship_seeds(own_rows, mount):
    """Day folders this machine's own ship log has started frames in: archive
    target folder -> {night: Day number}, for _DayMap's seed (1.7.0)."""
    seeds = {}
    for r in (own_rows or {}).values():
        rel = r.get("relpath")
        if not isinstance(rel, str):
            continue
        parts = [p for p in re.split(r"[\\/]", rel) if p]
        if len(parts) < 3:
            continue
        m = _E_DAY_RE.match(parts[-2])
        nt = _file_night_any(parts[-1])
        if m and nt:
            tdir = os.path.normcase(os.path.normpath(os.path.join(mount, *parts[:-2])))
            seeds.setdefault(tdir, {}).setdefault(nt, int(m.group(2)))
    return seeds

def _all_ship_rows(mount, own_rows=None):
    """Every computer's ship rows that started or finished a frame, folded per
    archive path (read-only; rule 6 allows reading another computer's log):
    the Day a night was started into must be the same whichever computer
    retries it (1.7.1)."""
    out = dict(own_rows or {})
    for p in _ship_log_files(mount):
        try:
            if os.path.realpath(p) == os.path.realpath(ship_log_path(mount)):
                continue
        except OSError:
            pass
        for r in _read_jsonl_rows(p):
            rel = r.get("relpath")
            if isinstance(rel, str) and rel and r.get("state") in ("started", "shipped"):
                out.setdefault(_relkey(rel), r)
    return out

def ship_plan(state, mount, own_rows=None):
    """Return (items, notes). items: dict(rel, src, entry, key, kind[, link]):
    kind "frame" for a ledger frame, "cal" for one calibration frame's copy in
    one Day folder (1.7.0). rel is the archive-relative path with the archive's
    own separators (\\\\)."""
    items, notes = [], []
    daymaps = {}
    _tree_index = {}
    listings, tfolders = {}, {}     # per archive root; per (root, display, mosaic) (1.7.1 review)
    seeds = _ship_seeds(_all_ship_rows(mount, own_rows), mount)
    home = os.path.expanduser("~")
    for key, e in state.ledger["files"].items():
        if not e.get("verifiedAtImport") or e.get("archiveVerifiedAt") or e.get("tidiedAt"):
            continue
        cam = e.get("camera") or ("ZWO ASI585MC Air" if e.get("device", "asiair") == "asiair" else "ZWO Seestar S30 Pro")
        root = SHIP_ROOTS.get(cam)
        dest = e.get("dest")
        if not root or not dest or not e.get("filename"):
            continue
        if e.get("origin") == "backfill" or e.get("archivePath"):
            continue   # back-catalogue rows already live in the archive; --repoint owns them
        if _is_unshipped_rider(e):
            continue   # 1.4.2: per-sub JPEG previews are not shipped to the archive
        src = os.path.join(dest, e["filename"])
        if not os.path.isfile(src):
            # moved into a lights/ folder, perhaps renamed by Collect Lights:
            # the ship checks the bytes against the ledger before sending
            src = _find_moved_file(dest, e["filename"], e.get("size"), _tree_index,
                                   allow_prefixed=True)
            if not src:
                if dest.startswith(home):
                    notes.append(("missing on this computer", key))
                continue
        seestar = e.get("device") == "seestar"
        root_dir = os.path.join(mount, root)
        display = e.get("displayName") or e.get("target") or ""
        panel = None
        if not seestar and " · " in display:            # ASIAir mosaic panel
            display, panel = display.rsplit(" · ", 1)
        mosaic = seestar and ("_mosaic" in (e.get("target") or "") or display.endswith("(mosaic)"))
        st = e.get("sourceType") or ""
        base = os.path.basename(dest.rstrip("/"))
        # non-DSO modes live at the root by mode name
        if seestar and base in {n for _, n in SEESTAR_NON_DSO_MAP}:
            rel = os.path.join(root, base, e["filename"])
            items.append({"rel": rel, "src": src, "entry": e, "key": key, "kind": "frame"}); continue
        tkey = (root_dir, display, bool(mosaic))
        if tkey not in tfolders:
            if root_dir not in listings:
                listings[root_dir] = _archive_folders(root_dir)
            tfolders[tkey] = _ship_target_folder(root_dir, display, mosaic, listing=listings[root_dir])
        tfolder = tfolders[tkey]
        tdir = os.path.join(root_dir, tfolder)
        if panel:
            tdir = os.path.join(tdir, panel)
        dm_key = tdir
        if dm_key not in daymaps:
            daymaps[dm_key] = _DayMap(tdir, seestar,
                                      seed=seeds.get(os.path.normcase(os.path.normpath(tdir))))
        dm = daymaps[dm_key]
        m = _MAC_DAY_RE.match(base)
        if m and st in ("sub", "sub-jpg", "mw", "Plan", "Live", "panel-day"):
            night = e.get("night") or _file_night_any(e["filename"])
            if not night:
                rel = os.path.join(root, "_UNPLACED", tfolder, e["filename"])
            else:
                n = dm.day_for(night)
                rel = os.path.join(os.path.relpath(tdir, mount), dm.dirname(n, m.group(1), panel or tfolder), e["filename"])
        elif base == "panels":
            rel = os.path.join(os.path.relpath(tdir, mount), "panels", e["filename"])
        elif st in ("stack", "stack-jpg", "mw-stack", "mw-jpg", "media"):
            rel = os.path.join(os.path.relpath(tdir, mount), e["filename"])   # loose at the target root
        elif base == "lights" and st in ("Plan", "Live"):
            # ASIAir tree keeps a lights/ level on the Mac; the archive has none
            night = e.get("night") or _file_night_any(e["filename"])
            n = dm.day_for(night) if night else None
            rel = os.path.join(os.path.relpath(tdir, mount), dm.dirname(n, "", panel or tfolder), e["filename"]) if n \
                  else os.path.join(root, "_UNPLACED", tfolder, e["filename"])
        else:
            rel = os.path.join(SHIP_WORKING, root, tfolder, base, e["filename"])
        items.append({"rel": rel, "src": src, "entry": e, "key": key, "kind": "frame"})
    _plan_calibration(state, items, notes)
    return items, notes

def _plan_calibration(state, items, notes):
    """Calibration frames go to the archive with the lights they were linked
    to (1.7.0, fix a): into the archive Day folder that the Mac Day folder's
    lights went to, under calibration\\{biases,darks,flats}\\ as on the Mac
    (and as the 3 Oct copy filed Bubble's). A mosaic's shared calibration
    goes to its target folder's calibration\\. Only frames verified at import
    are sent, and only once their lights have a place on the archive. A frame
    linked into three nights is sent three times, once per Day folder."""
    day_dirs = defaultdict(lambda: defaultdict(int))

    def note_light(mac_dir, rel):
        parts = [p for p in re.split(r"[\\/]", rel) if p]
        if len(parts) >= 2:
            day_dirs[os.path.normcase(os.path.normpath(mac_dir))]["\\".join(parts[:-1])] += 1

    for e in state.ledger["files"].values():
        if e.get("archiveLocation") and e.get("dest"):
            note_light(e["dest"], e["archiveLocation"])
    for i in items:
        if i["kind"] == "frame" and i["entry"].get("dest") and not i["entry"].get("archiveLocation"):
            note_light(i["entry"]["dest"], i["rel"])

    def archive_dir_for(mac_dir, target_level):
        norm = os.path.normcase(os.path.normpath(mac_dir))
        if not target_level:
            got = day_dirs.get(norm)
            return max(got, key=got.get) if got else None
        tally = defaultdict(int)          # a mosaic: the target folder above the panels
        for d, counts in day_dirs.items():
            if d.startswith(norm + os.sep):
                for a, n in counts.items():
                    parts = a.split("\\")
                    if len(parts) >= 2:
                        tally["\\".join(parts[:2])] += n
        return max(tally, key=tally.get) if tally else None

    for ckey, c in (state.ledger.get("calibration") or {}).items():
        kind_dir = LIB_SUBDIR.get(c.get("frameType"))
        links = c.get("linkedInto") or []
        if not kind_dir or not links or not c.get("filename"):
            continue
        if not c.get("sha256") or not c.get("verifiedAtImport"):
            continue                      # adopted by size alone, never proven: not sent
        copies = c.get("archive") or {}
        for link in links:
            if (copies.get(link) or {}).get("verifiedAt"):
                continue
            mac_dir = os.path.join(DEST_DIR, link)
            src = os.path.join(mac_dir, "calibration", kind_dir, c["filename"])
            if not os.path.isfile(src):
                lib = os.path.join(LIBRARY_DIR, c["libraryPath"]) if c.get("libraryPath") else None
                src = lib if lib and os.path.isfile(lib) else None
            if not src:
                notes.append(("calibration missing on this computer", ckey))
                continue
            target_level = not _MAC_DAY_RE.match(os.path.basename(os.path.normpath(mac_dir)))
            adir = archive_dir_for(mac_dir, target_level)
            if not adir:
                continue                  # its lights aren't on the archive yet: next time
            rel = "\\".join([adir, "calibration", kind_dir, c["filename"]])
            items.append({"rel": rel, "src": src, "entry": c, "key": ckey, "kind": "cal",
                          "link": link})

def _item_shipped(i):
    """Has this item already been shipped (and is waiting for the PC's check)?"""
    if i.get("kind") == "cal":
        return bool(((i["entry"].get("archive") or {}).get(i["link"]) or {}).get("shippedAt"))
    return bool(i["entry"].get("archiveShippedAt"))

def _read_jsonl_rows(path):
    """Every JSON object in a .jsonl file; a malformed line never stops a reader."""
    rows = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
    except OSError:
        pass
    return rows

def _relkey(rel):
    """One spelling of an archive path for comparing: backslashes, any case
    (NTFS ignores case)."""
    return str(rel).replace("/", "\\").lower()

def own_ship_rows(mount=None):
    """This machine's ship log, folded per archive path: the last row for each
    path, whose "state" says where it stands (started / shipped / failed /
    not-created; 1.7.0)."""
    last = {}
    for r in _read_jsonl_rows(ship_log_path(mount)):
        rel = r.get("relpath")
        if isinstance(rel, str) and rel and r.get("state"):
            last[_relkey(rel)] = r
    return last

def _ship_apply_verified(state, mount):
    """Stamp archiveVerifiedAt from the PC's verified rows: _verify\\pc\\
    verified.jsonl (1.7.0) and the old _verify\\verified.jsonl, still read
    for one release. Calibration copies are stamped per Day folder."""
    by_loc = {}
    for _k, e in state.ledger["files"].items():
        loc = e.get("archiveLocation")
        if loc and not e.get("archiveVerifiedAt"):
            by_loc[_relkey(loc)] = (e, e)
    for _k, c in (state.ledger.get("calibration") or {}).items():
        for copy in (c.get("archive") or {}).values():
            if copy.get("location") and not copy.get("verifiedAt"):
                by_loc[_relkey(copy["location"])] = (c, copy)
    n = 0
    for vpath in (_verify_path(mount, "pc", "verified.jsonl"), _verify_path(mount, "verified.jsonl")):
        for r in _read_jsonl_rows(vpath):
            try:
                rsize = int(r.get("size"))
            except (TypeError, ValueError):
                continue
            hit = by_loc.get(_relkey(r.get("relpath", "")))
            if not hit:
                continue
            e, stamp_into = hit
            if e.get("sha256") in (None, r.get("sha256")) and e.get("size") == rsize:
                key = "archiveVerifiedAt" if stamp_into is e else "verifiedAt"
                if not stamp_into.get(key):
                    stamp_into[key] = r.get("verifiedAt") or now_stamp()
                    state._dirty = True
                    n += 1
    return n

def _ship_apply_problems(state, mount, own_rows=None):
    """The PC's sweep found a shipped frame damaged or gone on the archive
    (_verify\\pc\\problems.jsonl rows BADHASH / BADSIZE / MISSING: problem
    "hash", "size N", "missing"): the frame goes back into the ship's to-do
    (1.7.1 review). Its archiveLocation and archiveShippedAt move into
    archiveProblem = {why, at, location, shippedAt}, so the row counts as a
    problem, never as "waiting". A problem noted before this computer's last
    "shipped" row for that path is history (the frame went again since).
    Returns how many rows were moved."""
    by_loc = {}
    for _k, e in state.ledger["files"].items():
        loc = e.get("archiveLocation")
        if loc and not e.get("archiveVerifiedAt"):
            by_loc[_relkey(loc)] = e
    if not by_loc:
        return 0
    n = 0
    for r in _read_jsonl_rows(_verify_path(mount, "pc", "problems.jsonl")):
        why = str(r.get("problem") or "")
        if not (why in ("missing", "hash") or why.startswith("size ")):
            continue
        k = _relkey(r.get("relpath", ""))
        e = by_loc.get(k)
        if e is None or r.get("sha256") not in (None, e.get("sha256")):
            continue
        last = (own_rows or {}).get(k)
        if last and last.get("state") == "shipped":
            sent, noted = _parse_utc(last.get("at")), _parse_utc(r.get("atUtc"))
            if sent and noted and noted < sent:
                continue
        e["archiveProblem"] = {"why": why, "at": r.get("at") or r.get("atUtc"),
                               "location": e.pop("archiveLocation", None),
                               "shippedAt": e.pop("archiveShippedAt", None)}
        state._dirty = True
        by_loc.pop(k, None)
        n += 1
    return n

def _share_host_up(url, timeout=2.0):
    """True when the share's host answers on the SMB port (445). A quick probe before
    `open smb://...`: with the PC off, Finder would otherwise sit on a "connecting"
    sheet for a minute or more (1.7.0). Unknown host or no host in the URL → False."""
    m = re.match(r"^[a-z]+://(?:[^/@]*@)?([^/:]+)(?::(\d+))?", str(url or ""), re.I)
    if not m:
        return False
    host, port = m.group(1), int(m.group(2) or 445)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False

def _try_mount_archive(mount, url, wait=20):
    """Ask Finder to mount the share (password from the keychain). Returns True when
    the archive becomes reachable within `wait` seconds."""
    if TEST_ROOT and url:
        _test_record("mount", url=url)      # never mounted, never waited for
        return False
    if not url or sys.platform != "darwin":
        return False
    if not _share_host_up(url):
        return False                        # PC off: no Finder sheet, no wait
    try:
        subprocess.run(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    except Exception:
        return False
    for _ in range(wait * 2):
        if archive_reachable(mount):
            return True
        time.sleep(0.5)
    return False

MACHINE_LABEL = "Mac" if IS_MAC else ("PC" if IS_WINDOWS else PLATFORM)
SHIP_ROW_SCHEMA = "ship-row/1"
SHIP_LOCK_SCHEMA = "ship-lock/1"
SHIP_LOCK_RENEW_S = 60               # the holder renews its lock this often (spec 11)
SHIP_LOCK_BREAK_S = 10 * 60          # ...and it may be broken after this long without
LEGACY_SHIP_LOCK_STALE_S = 6 * 3600  # a 1.6 lock (_verify\ship.lock) counts this long

def _utc_now():
    return datetime.now(timezone.utc)

def _utc_iso(dt=None):
    return (dt or _utc_now()).isoformat(timespec="seconds")

def _parse_utc(text):
    """A timestamp from a lock or log row (ISO 8601, UTC); None if unreadable."""
    try:
        dt = datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

class _ShipLock:
    """The archive's ship lock while this run holds it (1.7.0, spec 11): kept
    fresh every SHIP_LOCK_RENEW_S by a thread, so a long ship is never taken
    for a dead one. `lost` turns True if someone broke it; the ship stops at
    the next file then. Released only if it is still ours."""

    def __init__(self, path, rec, legacy=None):
        self.path, self.rec, self.legacy, self.lost = path, rec, legacy, False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _ours(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                held = json.load(f)
        except (OSError, ValueError):
            return False
        return isinstance(held, dict) and held.get("machine") == self.rec["machine"] \
            and held.get("pid") == self.rec["pid"] and held.get("startedAt") == self.rec["startedAt"]

    def renew(self):
        """Write a new renewedAt into the lock; False (and `lost`) if it isn't ours now."""
        if not self._ours():
            self.lost = True
            return False
        self.rec["renewedAt"] = _utc_iso()
        try:
            with open(self.path, "r+", encoding="utf-8") as f:
                f.seek(0)
                f.truncate()
                json.dump(self.rec, f)
                f.flush()
        except OSError:
            self.lost = True
            return False
        return True

    def _loop(self):
        while not self._stop.wait(SHIP_LOCK_RENEW_S):
            if not self.renew():
                return

    def release(self):
        self._stop.set()
        for path, mine in ((self.legacy, True), (self.path, self._ours())):
            if path and mine:
                try:
                    os.remove(path)
                except OSError:
                    pass

def _archive_ship_lock(mount, op="ship"):
    """One computer ships into the archive at a time (1.5.0). The lock lives ON
    the archive, so the Mac and the PC see the same one: from 1.7.0 in
    _verify\\lock\\ship.lock, the one folder besides its own where the share
    user may delete. The holder renews it every minute; a lock not renewed for
    ten minutes is broken, and that is written in this machine's ship log.
    While a 1.6 importer may still run somewhere, its _verify\\ship.lock is
    honoured too, and taken alongside where the rights still allow it.
    Returns a _ShipLock, or None when another run holds it."""
    ident = machine_identity()
    lockdir = _verify_path(mount, "lock")
    path = os.path.join(lockdir, "ship.lock")
    legacy = _verify_path(mount, "ship.lock")
    _confine(path, "the archive ship lock")
    now = _utc_iso()
    me = {"schema": SHIP_LOCK_SCHEMA, "machineId": ident["slug"], "machine": ident["id"],
          "host": socket.gethostname(), "platform": PLATFORM, "pid": os.getpid(), "op": op,
          "startedAt": now, "renewedAt": now}
    try:
        os.makedirs(lockdir, exist_ok=True)
    except OSError as e:
        warn(f"Could not take the archive ship lock: {_os_reason(e)}")
        return None
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                with open(path, encoding="utf-8") as f:
                    held = json.load(f)
            except (OSError, ValueError):
                held = {}
            if not isinstance(held, dict):
                held = {}
            renewed = _parse_utc(held.get("renewedAt"))
            if renewed is None:
                try:
                    renewed = datetime.fromtimestamp(os.path.getmtime(path), timezone.utc)
                except OSError:
                    continue                      # gone this instant: try again
            age = (_utc_now() - renewed).total_seconds()
            mine_dead = held.get("machine") == ident["id"] and not pid_alive(held.get("pid"))
            if age > SHIP_LOCK_BREAK_S or mine_dead:
                warn(f"Breaking a stale archive ship lock ({held.get('host', '?')}, "
                     f"last renewed {held.get('renewedAt', '?')}).")
                try:
                    os.remove(path)
                except OSError as e:
                    warn(f"Could not break it: {_os_reason(e)}")
                    return None
                try:
                    _ship_row(ship_log_path(mount), "lock-broken", None, None, None, None,
                              held={k: held.get(k) for k in ("machineId", "host", "pid", "op",
                                                             "startedAt", "renewedAt")})
                except OSError:
                    pass
                continue
            info(f"{held.get('host', 'Another computer')} is shipping into the archive right "
                 f"now (since {held.get('startedAt', '?')}) — nothing shipped; will try next time.")
            return None
        except OSError as e:
            warn(f"Could not take the archive ship lock: {_os_reason(e)}")
            return None
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(me, f)
        took_legacy = _take_legacy_ship_lock(legacy, me)
        if took_legacy is False:
            try:
                os.remove(path)
            except OSError:
                pass
            return None
        return _ShipLock(path, me, legacy=legacy if took_legacy else None)
    return None

def _take_legacy_ship_lock(legacy, me):
    """A 1.6 importer only knows _verify\\ship.lock: while one may still be in
    use, hold that too. True: taken; None: not possible here (the share's
    rights no longer allow it, so no 1.6 ship can run either); False: a 1.6
    run holds it, so this one waits."""
    try:
        fd = os.open(legacy, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            age = time.time() - os.path.getmtime(legacy)
        except OSError:
            return None
        if age < LEGACY_SHIP_LOCK_STALE_S:
            try:
                with open(legacy, encoding="utf-8") as f:
                    held = json.load(f)
            except (OSError, ValueError):
                held = {}
            host = held.get("host", "Another computer") if isinstance(held, dict) else "Another computer"
            info(f"{host} (an older importer) is shipping into the archive right now — "
                 f"nothing shipped; will try next time.")
            return False
        return None                               # stale, and an old run's to clear
    except OSError:
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"machine": me["machine"], "host": me["host"], "platform": me["platform"],
                   "pid": me["pid"], "at": now_stamp()}, f)
    return True

def _ship_row(log, state, loc, size, sha, ship_id, **extra):
    """Append one row to this machine's ship log, flushed to the archive's disk
    before anything else happens (1.7.0). "started" before a file is created,
    "shipped" after its read-back matches, "failed" when it doesn't,
    "not-created" when the name turned out to be taken."""
    row = {"schema": SHIP_ROW_SCHEMA, "state": state, "relpath": loc, "size": size,
           "sha256": sha, "machine": MACHINE_LABEL, "machineId": machine_identity()["slug"],
           "shipId": ship_id, "at": _utc_iso()}
    row.update(extra)
    _confine(log, "the ship log")
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
        f.flush()
        os.fsync(f.fileno())

def _ship_existing(dst, loc, expect_sha, expect_size, last, log, ship_id, stamp, checksum):
    """The archive already holds a file at this frame's path, and it isn't an
    unfinished copy of ours: adopt it only when it holds these bytes (a lead
    for the PC's check), never write over it. (status, sha, problem)."""
    size = os.path.getsize(dst)
    if expect_size is not None and size != expect_size:
        return "problem", None, "exists on the archive with a different size; left untouched"
    if last and last.get("state") == "shipped" and last.get("sha256") \
            and last.get("sha256") == expect_sha:
        return "already there", expect_sha, None     # logged before; only the stamp was lost
    h = _hash_dest_uncached(dst) if checksum else None
    if h is not None and expect_sha not in (None, h):
        return "problem", None, "exists on the archive with different content; left untouched"
    sha = h or expect_sha
    _ship_row(log, "shipped", loc, size, sha, ship_id, shippedAt=stamp, adopted=True)
    return "already there", sha, None

_RESAVED_KINDS = {"stack", "stack-jpg", "mw-stack", "mw-jpg"}   # files a Seestar re-saves in place

def _ship_one(src, dst, loc, expect_sha, expect_size, rows, log, ship_id, stamp, checksum):
    """Copy one file into the archive without ever deleting, renaming or
    writing over anything there (1.7.0, D7): the Mac file is proven against
    the ledger first, a "started" row goes into this machine's log, the file
    is created under its final name only if that name is free, its bytes are
    read back, and only then is it "shipped". Returns (status, sha, problem);
    status is shipped / already there / waiting / problem."""
    dst = _win_long(dst)
    last = rows.get(_relkey(loc))
    if os.path.lexists(dst):
        if last and last.get("state") in ("started", "failed"):
            if checksum and expect_sha and os.path.getsize(dst) == expect_size \
                    and _hash_dest_uncached(dst) == expect_sha:
                # every byte arrived: only the "shipped" row was lost (a crash
                # between the two), or the read-back was what failed. The PC
                # leaves such a copy where it is, so record it now
                _ship_row(log, "shipped", loc, expect_size, expect_sha, ship_id,
                          shippedAt=stamp, adopted=True)
                return "already there", expect_sha, None
            # our own unfinished copy: the PC's sweep sets it aside, then the
            # name is free and this frame goes again, to this same path
            return "waiting", None, None
        return _ship_existing(dst, loc, expect_sha, expect_size, last, log, ship_id, stamp,
                              checksum)
    sha_src = sha256_of(src) if checksum else None
    if sha_src and expect_sha and sha_src != expect_sha:
        return "problem", None, ("the copy on this computer no longer matches the ledger "
                                 "(changed since import); not sent")
    size_src = os.path.getsize(src)
    if expect_size is not None and size_src != expect_size:
        return "problem", None, "the copy on this computer changed size since import; not sent"
    with open(src, "rb") as fin:
        _ship_row(log, "started", loc, size_src, expect_sha or sha_src, ship_id)
        try:
            fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                         0o644)
        except FileExistsError:
            # taken between the look and the create: never ours to finish
            _ship_row(log, "not-created", loc, size_src, expect_sha or sha_src, ship_id)
            return _ship_existing(dst, loc, expect_sha, expect_size, None, log, ship_id, stamp,
                                  checksum)
        sent = hashlib.sha256()
        try:
            with os.fdopen(fd, "wb") as fout:
                for chunk in iter(lambda: fin.read(1024 * 1024), b""):
                    fout.write(chunk)
                    sent.update(chunk)
                fout.flush()
                os.fsync(fout.fileno())
        except OSError as ex:
            try:                                  # the share may be gone already
                _ship_row(log, "failed", loc, size_src, expect_sha or sha_src, ship_id,
                          why=f"cut off mid-copy: {ex.strerror or ex}")
            except OSError:
                pass
            raise
    sha_sent = sent.hexdigest()
    if checksum and sha_sent != sha_src:
        _ship_row(log, "failed", loc, size_src, sha_src, ship_id,
                  why="the file changed on this computer during the copy")
        return "problem", None, ("the file changed while it was being sent; "
                                 "left for the PC to set aside")
    if os.path.getsize(dst) != size_src:
        _ship_row(log, "failed", loc, size_src, sha_src, ship_id, why="short on the archive")
        return "problem", None, "the archive copy is short; left for the PC to set aside"
    if checksum:
        back = _hash_dest_uncached(dst)
        if back != sha_sent:
            _ship_row(log, "failed", loc, size_src, sha_sent, ship_id,
                      why="read back differs from what was sent", found=back)
            return "problem", None, ("read back differs from what was sent; "
                                     "left for the PC to set aside")
    sha = sha_sent if checksum else expect_sha
    # the frame's own dates only on a whole, read-back copy: a copy left
    # unfinished keeps the time it was written, which the PC's sweep checks
    # against its "started" row before it ever sets one aside
    try:
        st = os.stat(src)
        os.utime(dst, (st.st_atime, st.st_mtime))
    except OSError:
        pass
    _ship_row(log, "shipped", loc, size_src, sha, ship_id, shippedAt=stamp)
    preserve_creation_time(src, dst)
    return "shipped", sha, None

# ── File and check, now (1.11.4) ─────────────────────────────────────────────
# Brett, 29 Nov 2026: "buttons that I can press that will run the code we have
# just discussed". A project is safe to delete on the telescope only once its
# copies are filed on the archive AND read back there, which by itself happens
# at 09:30 / 21:30 (the ship) and 03:30 (the night check). --file-and-check
# does the three steps in one go, in order: file what is home, read back
# everything a ship log calls shipped and nobody has checked, then mark the
# passes in the ledger (the ship again: it files nothing new, stamps, and
# counts for the Starfront page). Nothing new is invented here: it is the ship
# and the sweep, each under its own locks. The page's live box shows it.
class _LiveBeat:
    """The sweep's heartbeat, which also tells the Starfront page how far the
    read-back is ("n/total")."""
    def __init__(self, mount):
        self.inner = _Beat(mount, "sweep")
    def __call__(self, progress=None, force=False):
        self.inner(progress=progress, force=force)
        m = re.match(r"^(\d+)/(\d+)$", str(progress or ""))
        if m:
            sf_live_file_write(stage="reading-back", counts=(int(m.group(1)), int(m.group(2))))

def run_file_and_check(ship, mount=None):
    """--file-and-check. `ship`: a callable that runs one ship under the
    import lock and returns False when the lock was busy. Returns a summary
    dict; ok False when a step could not run or the read-back found a problem."""
    mount = mount or ARCHIVE_MOUNT
    res = {"ok": False, "checked": 0, "problems": 0, "why": None}
    sf_live_begin("the archive", kind="archive")
    words = "ended without a result"
    try:
        sf_live_file_write(stage="shipping", force=True)
        info("Step 1 of 3: filing what is home into the archive")
        if ship() is False:
            res["why"] = words = "another job is using the ledger (a pull or an import). Try again when it has finished."
            warn(words)
            return res
        info("Step 2 of 3: reading the archive copies back")
        sf_live_file_write(stage="reading-back", force=True, counts=(0, 0))
        sw = run_sweep(mount, beat=_LiveBeat(mount))
        if not sw.get("ok"):
            res["why"] = words = ("the read-back did not run: " + ("a night check is already running"
                                  if sw.get("why") == "busy" else str(sw.get("why") or "see above")) + ".")
            warn(words)
            return res
        res["checked"] = int(sw.get("verified") or 0)
        res["problems"] = int(sw.get("failed") or 0) + int(sw.get("missing") or 0)
        info("Step 3 of 3: marking what passed")
        sf_live_file_write(stage="marking", force=True)
        if ship() is False:
            res["why"] = words = ("the copies were read back, but the ledger was busy, so they are marked at the "
                                  "next ship (09:30 and 21:30).")
            warn(words)
            return res
        n, bad = res["checked"], res["problems"]
        words = (f"{n:,} cop{'y' if n == 1 else 'ies'} read back and passed"
                 + (f"; {bad:,} did not pass: see the Ledger tab" if bad else "")
                 + ("" if n or bad else " (nothing was waiting to be checked)"))
        res["ok"] = not bad
        (success if not bad else warn)("Filed and checked: " + words + ".")
        return res
    finally:
        sf_live_end(res["ok"], "Filed and checked on the archive: " + words if res["ok"] or res["checked"] or res["problems"]
                    else "File and check did not finish: " + words)

# ── The archive's records, rebuilt from this computer's ledger (1.11.2) ──────
# On 27 Nov 2026 the archive's _verify folder was deleted by hand (not moved:
# there was nothing to rejoin). The importer started an empty one and said so
# (the 1.10.1 alarm), and most of it comes back by itself: the snapshot and
# the receipts at each computer's next ship, the inventory at the nightly. What
# does not: the ship logs. The PC's check reads only what a ship log calls
# shipped, so a copy filed before the folder went and not yet read back would
# wait for the night check for ever. --rebuild-verify writes those rows again
# into THIS computer's own ship log, from its own ledger (rule 6: each
# computer does its own), and the PC's check then proves each copy from its
# bytes, as after any ship. It stamps nothing itself and touches no frame.
def rebuild_verify_plan(state, mount, everything=False, progress=None):
    """What this computer's ledger says it filed on the archive, against the
    records there now. Read only. Returns {"queue": [(loc, size, sha,
    shippedAt)], "filed", "logged", "passed", "stamped", "gone": [loc],
    "othersize": [(loc, found, wanted)], "nohash", "outside"}."""
    rows = []
    for _k, e in state.ledger.get("files", {}).items():
        if e.get("archiveLocation"):
            rows.append((e["archiveLocation"], e.get("size"), e.get("sha256"),
                         e.get("archiveShippedAt"), bool(e.get("archiveVerifiedAt"))))
    for _k, c in (state.ledger.get("calibration") or {}).items():
        for copy in (c.get("archive") or {}).values():
            if isinstance(copy, dict) and copy.get("location"):
                rows.append((copy["location"], c.get("size"), c.get("sha256"),
                             copy.get("shippedAt"), bool(copy.get("verifiedAt"))))
    logged, passed = set(), set()
    for logf in _ship_log_files(mount):
        for r in _read_jsonl_rows(logf):
            if r.get("state", "shipped") == "shipped" and isinstance(r.get("relpath"), str):
                logged.add((_relkey(r["relpath"]), r.get("sha256")))
    for r in _verified_rows(mount):
        passed.add((_relkey(r.get("relpath", "")), r.get("sha256")))
    plan = {"queue": [], "filed": len(rows), "logged": 0, "passed": 0, "stamped": 0,
            "gone": [], "othersize": [], "nohash": 0, "outside": 0}
    todo, seen = [], set()
    for loc, size, sha, shipped_at, stamped in rows:
        pair = (_relkey(loc), sha)
        if pair in seen:
            continue
        seen.add(pair)
        if pair in passed:
            plan["passed"] += 1
        elif pair in logged:
            plan["logged"] += 1
        elif stamped and not everything:
            plan["stamped"] += 1
        elif not isinstance(size, int) or not sha:
            plan["nohash"] += 1
        else:
            todo.append((loc, size, sha, shipped_at))
    for n, (loc, size, sha, shipped_at) in enumerate(todo, 1):
        if progress and (n % 50 == 0 or n == len(todo)):
            progress(n, len(todo))
        rel = safe_relpath(loc, mount)
        if rel is None:
            plan["outside"] += 1
            continue
        _p, st = _find_spelling(mount, loc, rel)
        if st is None:
            plan["gone"].append(loc)
        elif st.st_size != size:
            plan["othersize"].append((loc, st.st_size, size))
        else:
            plan["queue"].append((loc, size, sha, shipped_at))
    return plan

def archive_watch_accept(mount=None):
    """Take the archive's records as they stand now as what this computer
    remembers (after a rebuild: the old logs are gone for good, so 'smaller
    than I remember' would stand for ever). Clears the 'history-lost' alarm.
    Only --rebuild-verify --apply calls this: a person asked for it."""
    mount = mount or ARCHIVE_MOUNT
    d = _watch_load()
    for path in _own_archive_logs(mount):
        key = os.path.normcase(os.path.abspath(path))
        try:
            d["files"][key] = {"size": os.path.getsize(path), "seenAt": _utc_iso()}
        except OSError:
            d["files"].pop(key, None)
    cleared = _alarm_clear(d, "history-lost", "The archive's records as they stand today are this computer's "
                                              "starting point again; the lost-history alarm is cleared.")
    _watch_save(d)
    return cleared

def run_rebuild_verify(state, apply=False, everything=False, mount=None):
    """--rebuild-verify [--all] [--apply]: see the note above. Returns a
    summary dict; ok False when nothing could be looked at."""
    mount = mount or ARCHIVE_MOUNT
    res = {"ok": True, "filed": 0, "queued": 0, "gone": 0, "othersize": 0, "written": False}
    if not state.has_ledger():
        info("Nothing has been imported on this computer, so it has filed nothing on the archive.")
        return res
    ok, why = _ship_mount(mount)
    if not ok:
        warn(f"Archive not reachable at {mount} ({ARCHIVE_LABEL}): {why}. Nothing looked at.")
        res["ok"] = False
        return res
    live = sys.stdout.isatty() if hasattr(sys.stdout, "isatty") else False
    def bar(n, total):
        if live:
            show_progress(n, total, "Looking on the archive")
        elif n == total or n % 2000 == 0:
            print(f"  Looking on the archive: {n:,} of {total:,}", flush=True)
    plan = rebuild_verify_plan(state, mount, everything=everything, progress=bar)
    q = plan["queue"]
    res.update(filed=plan["filed"], queued=len(q), gone=len(plan["gone"]), othersize=len(plan["othersize"]))
    on_pc = ship_sides()[0] == "pc"
    info(f"This computer's ledger says it filed {plan['filed']:,} copies on the archive. Of those:")
    log(f"  {plan['passed']:,} have the night check's pass on the archive's records now")
    log(f"  {plan['logged']:,} are in a ship log now, waiting for the night check")
    if not everything:
        log(f"  {plan['stamped']:,} were read back and passed before, as the ledger remembers "
            f"(--all queues these too, to rebuild the archive's whole list)")
    log(f"  {len(q):,} are in no record on the archive: these are queued for the night check")
    if plan["nohash"]:
        log(f"  {plan['nohash']:,} have no size or hash in the ledger, so nothing could prove them: left out")
    for loc in plan["gone"][:10]:
        warn(f"  not at its recorded place on the archive: {loc}")
    if len(plan["gone"]) > 10:
        warn(f"  ... and {len(plan['gone']) - 10:,} more not at their recorded place")
    for loc, found, wanted in plan["othersize"][:10]:
        warn(f"  another size on the archive ({found:,} bytes, the ledger says {wanted:,}): {loc}")
    if len(plan["othersize"]) > 10:
        warn(f"  ... and {len(plan['othersize']) - 10:,} more with another size")
    if plan["gone"] or plan["othersize"] or plan["outside"]:
        warn(f"{len(plan['gone']) + len(plan['othersize']) + plan['outside']:,} copies are not queued: "
             f"they are not where, or what, the ledger recorded. Nothing was changed for them.")
    alarm = any(a["kind"] == "history-lost" for a in active_alarms())
    if not apply:
        info("[dry-run] Nothing written. Run it again with --apply to queue them"
             + (" and clear the lost-history alarm." if alarm else "."))
        return res
    if q:
        lock = _archive_ship_lock(mount, op="rebuild")
        if lock is None:
            warn("A ship is running, or its lock is held, so nothing was written. Try again when it has finished.")
            res["ok"] = False
            return res
        try:
            slog = ship_log_path(mount)
            _confine(slog, "the ship log")
            os.makedirs(os.path.dirname(slog), exist_ok=True)
            ship_id, stamp, ident = uuid.uuid4().hex[:12], now_stamp(), machine_identity()
            with open(slog, "a", encoding="utf-8") as f:
                for n, (loc, size, sha, shipped_at) in enumerate(q, 1):
                    f.write(json.dumps({"schema": SHIP_ROW_SCHEMA, "state": "shipped", "relpath": loc, "size": size,
                                        "sha256": sha, "machine": MACHINE_LABEL, "machineId": ident["slug"],
                                        "shipId": ship_id, "at": _utc_iso(), "shippedAt": shipped_at or stamp,
                                        "requeued": True, "requeuedBy": "ledger"}) + "\n")
                    if n % 500 == 0 or n == len(q):
                        f.flush()
                        os.fsync(f.fileno())
                        if live:
                            show_progress(n, len(q), "Queueing")
                        elif n == len(q) or n % 5000 == 0:
                            print(f"  Queued {n:,} of {len(q):,}", flush=True)
        finally:
            lock.release()
        res["written"] = True
    archive_watch_accept(mount)          # before the ledger is saved: the panel reads its status line then
    if q:
        state.history_event("rebuild-verify", queued=len(q), everything=bool(everything))
        state.save_ledger()
    ensure_verify_note(mount)
    write_ledger_snapshot(state, mount)
    publish_receipts(mount)
    if q:
        success(f"Queued {len(q):,} copies in this computer's ship log. The PC's night check reads each one "
                f"from the archive and passes it only when its bytes match the ledger"
                + (" (tonight at 03:30, or now with --sweep); the ship after that marks them checked."
                   if on_pc else
                   " (at 03:30 on the PC); this Mac's ship after that marks them checked."))
    else:
        success("Nothing needed queueing: every copy this computer filed is in the archive's records.")
    return res

def _ship_mount(mount):
    """(True, "") once the archive is reachable, mounting the share first when
    a URL is set (the Mac); else (False, why)."""
    ok, why = archive_check(mount)
    if not ok and ARCHIVE_URL:
        info(f"Archive not mounted; asking Finder to connect to {ARCHIVE_URL} ...")
        _try_mount_archive(mount, ARCHIVE_URL)
        ok, why = archive_check(mount)
    return ok, why

def slug_problem():
    """Why this computer's short name can't go into a log row or a file name
    (checked before anything is written, spec 2), or "" when it's fine."""
    ident = machine_identity()
    if ident["slugValid"]:
        return ""
    return (f"this computer's short name {ident['slug']!r} breaks the rule (a to z, 0 to 9 "
            f"and -, at most 32): change ASTRO_MACHINE_ID in config.json")

def _adopt_candidates(state):
    """Ledger frames the archive has not confirmed: verified at import (so
    their bytes are known), not yet located or verified on the archive, not
    tidied, not riders. Each with where its copy on this computer should be."""
    out = []
    for key, e in (state.ledger.get("files") or {}).items():
        if not isinstance(e, dict) or not e.get("verifiedAtImport") or not e.get("sha256"):
            continue
        if e.get("archiveVerifiedAt") or e.get("archiveLocation") or e.get("tidiedAt"):
            continue
        if e.get("origin") in ("baseline", "backfill") or _is_unshipped_rider(e):
            continue
        if not e.get("filename") or not isinstance(e.get("size"), int):
            continue
        dest = e.get("dest")
        here = bool(dest and os.path.isfile(os.path.join(dest, e["filename"])))
        out.append((key, e, here))
    return out

def run_adopt_archive(state, apply=False, hash_here=False, mount=None, limit=None):
    """--adopt-archive (1.7.3): frames this computer imported and verified
    whose copy reached the archive without a ship (moved there by hand before
    the ship existed), so the ledger never recorded them arriving. For each
    such frame the PC's inventory is searched: a row with the same bytes
    (the sha256 the PC's --hash computed) is proof, and the ledger is marked
    as a ship marks an adopted copy (archiveLocation, archiveShippedAt, and
    archiveVerifiedAt from the PC's hash) with a "shipped" row (adopted) in
    this computer's own ship log, so the PC's sweep keeps checking it. A row
    with the same name and size but no PC hash yet is read back over the
    share only with hash_here (slow; the ship's own standard). Nothing on the
    archive is created, renamed or removed; without apply nothing is written
    anywhere. Returns a summary dict."""
    mount = mount or ARCHIVE_MOUNT
    res = {"ok": True, "candidates": 0, "adopted": 0, "readback": 0, "unproven": 0,
           "mismatch": 0, "absent": 0, "written": False}
    if not state.has_ledger():
        info("Nothing has been imported on this computer, so there is nothing to adopt.")
        return res
    ok, why = _ship_mount(mount)
    if not ok:
        warn(f"Archive not reachable at {mount} ({ARCHIVE_LABEL}): {why}. Nothing adopted.")
        res["ok"] = False
        return res
    inv = _latest_inventory_path()
    if not inv:
        warn("No archive inventory was found (the PC's --inventory writes it); nothing can be "
             "proven, so nothing is adopted.")
        res["ok"] = False
        return res
    cands = _adopt_candidates(state)
    res["candidates"] = len(cands)
    if not cands:
        info("Every frame this computer imported is already located on the archive. Nothing to adopt.")
        return res
    wanted_sha = {e["sha256"] for _k, e, _h in cands}
    wanted_name = {e["filename"].lower() for _k, e, _h in cands}
    by_sha, by_name = {}, {}
    for r in _iter_jsonl_rows(inv):
        rel = r.get("relpath")
        if r.get("retired") or not isinstance(rel, str) or "/" not in rel:
            continue
        sha = r.get("sha256") if isinstance(r.get("sha256"), str) else None
        name = rel.rsplit("/", 1)[1].lower()
        if sha and sha in wanted_sha:
            by_sha.setdefault(sha, []).append(r)
        if name in wanted_name:
            by_name.setdefault(name, []).append(r)
    info(f"{len(cands):,} frame(s) in this computer's ledger are not yet located on the archive; "
         f"the inventory {os.path.basename(inv)} was read.")
    stamp = now_stamp()
    ship_id = uuid.uuid4().hex[:12]
    slog = ship_log_path(mount)
    adopted, lines = [], []
    n_done = 0
    for key, e, here in cands:
        if limit and n_done >= limit:
            break
        name, size, sha = e["filename"], e["size"], e["sha256"]
        hit, how = None, None
        for r in by_sha.get(sha, []):
            try:
                if int(r.get("size") or -1) == size:
                    hit, how = r, "pc-inventory-hash"
                    break
            except (TypeError, ValueError):
                continue
        if hit is None:
            same = [r for r in by_name.get(name.lower(), [])
                    if str(r.get("size")) == str(size)]
            if not same:
                res["absent"] += 1
                continue
            if any(isinstance(r.get("sha256"), str) and r["sha256"] != sha for r in same) \
                    and not any(r.get("sha256") is None for r in same):
                res["mismatch"] += 1
                lines.append(f"{name}: a file of that name and size is on the archive but its bytes differ")
                continue
            if not hash_here:
                res["unproven"] += 1
                continue
            for r in same:
                if r.get("sha256"):
                    continue
                path = os.path.join(mount, r["relpath"].replace("/", os.sep))
                try:
                    if os.path.getsize(path) == size and _hash_dest_uncached(path) == sha:
                        hit, how = r, "mac-readback" if SHIP_FOLDER != "pc" else "readback"
                        res["readback"] += 1
                        break
                except OSError as ex:
                    lines.append(f"{name}: could not read the archive copy ({ex})")
            if hit is None:
                res["mismatch"] += 1
                lines.append(f"{name}: a file of that name and size is on the archive but its bytes differ")
                continue
        loc = hit["relpath"].replace("/", "\\")
        adopted.append((key, e, loc, how, hit))
        n_done += 1
    res["adopted"] = len(adopted)
    for ln in lines[:20]:
        warn("  " + ln)
    if len(lines) > 20:
        warn(f"  ... and {len(lines) - 20} more")
    by_target = {}
    for _k, e, loc, how, _r in adopted:
        t = loc.split("\\")[1] if "\\" in loc else "?"
        by_target[t] = by_target.get(t, 0) + 1
    for t, n in sorted(by_target.items(), key=lambda x: -x[1])[:25]:
        log(f"  {t}: {n} frame(s)")
    info(f"Proven on the archive: {len(adopted):,} (by the PC's hash: "
         f"{len(adopted) - res['readback']:,}; read back here: {res['readback']:,}). "
         f"Same name and size, not yet hashed by the PC: {res['unproven']:,}"
         + (" (run again with --hash-here to read them back over the share)" if res["unproven"] and not hash_here else "")
         + f". Bytes differ: {res['mismatch']:,}. Not on the archive at all: {res['absent']:,}.")
    if not apply:
        info("Dry run: nothing written. Add --apply to record the proven ones in the ledger.")
        return res
    if not adopted:
        return res
    _confine(slog, "the ship log")
    os.makedirs(os.path.dirname(slog), exist_ok=True)
    for key, e, loc, how, r in adopted:
        _ship_row(slog, "shipped", loc, e["size"], e["sha256"], ship_id, shippedAt=stamp,
                  adopted=True, adoptedBy=how)
        e["archiveLocation"] = loc
        e["archiveShippedAt"] = stamp
        e["adoptedFromArchive"] = {"at": stamp, "by": how}
        if how == "pc-inventory-hash":
            e["archiveVerifiedAt"] = str(r.get("hashedAt") or stamp)
            e["archiveVerifiedBy"] = "pc-inventory"
        state._dirty = True
    state.history_event("adopt-archive", adopted=len(adopted), readback=res["readback"])
    state.save_ledger()
    res["written"] = True
    success(f"Recorded {len(adopted):,} frame(s) as on the archive. The PC's next sweep checks "
            f"the adopted copies again by hash, as it does after a ship.")
    write_ledger_snapshot(state, mount)
    state.publish_mirror()
    rebuild_projects_quietly(state)
    return res

def run_ship(state, dry_run=False, mount=None, checksum=True):
    mount = mount or ARCHIVE_MOUNT
    if not state.has_ledger():
        info("Nothing has been imported on this computer, so there is nothing to ship.")
        emit("ship", reachable=None, shipped=0, problems=0, nothing=True)
        return True
    bad = slug_problem()
    if bad:
        warn(f"Nothing shipped: {bad}.")
        emit("ship", reachable=None, refused=bad)
        return False
    ok, why = _ship_mount(mount)
    if not ok:
        info(f"Archive not reachable at {mount} ({ARCHIVE_LABEL}): {why}. "
             f"Nothing shipped; will try next time.")
        emit("ship", reachable=False, why=why)
        return False
    if dry_run:
        return _run_ship(state, dry_run=True, mount=mount, checksum=checksum)
    lock = _archive_ship_lock(mount)
    if lock is None:
        emit("ship", reachable=True, shipped=0, problems=0, busy=True)
        return False
    try:
        return _run_ship(state, dry_run=False, mount=mount, checksum=checksum, lock=lock)
    finally:
        lock.release()

SHIP_AFTER_IMPORT_REPORTS = True   # the panel reads ship_after_import's result (1.7.1 review)

def ship_after_import(state, checksum=True, mount_share=True):
    """File what an import just brought into the archive while its lock is still
    held: the command line since 1.4.0, the panel from 1.7.0 (fix c). Quiet when
    the share can't be reached; the twice-daily ship catches up. The command
    line first asks Finder to connect, without a word, as it always has; the
    panel (mount_share=False) ships only when the share is already up.
    Returns what happened, so the panel's banner can say it (1.7.1 review):
    True when the ship finished (or there was nothing to ship), False when it
    refused or stopped (the lock held, the archive full, a bad slug: the log
    says why), None when the archive isn't reachable, "error" on an exception."""
    try:
        ok, _why = archive_check(ARCHIVE_MOUNT)
        if not ok and mount_share and ARCHIVE_URL:
            _try_mount_archive(ARCHIVE_MOUNT, ARCHIVE_URL)
            ok, _why = archive_check(ARCHIVE_MOUNT)
        if not ok:
            return None
        print()
        return run_ship(state, checksum=checksum)
    except Exception as e:
        warn(f"Ship after import failed (frames are safe on this computer): {e}")
        return "error"

def _archive_free_margin():
    """Bytes the archive keeps free after a ship (ASTRO_ARCHIVE_MIN_FREE_GB,
    default 10; none in test mode, whose archive is a temp folder)."""
    v = os.environ.get("ASTRO_ARCHIVE_MIN_FREE_GB") or _CONFIG.get("ASTRO_ARCHIVE_MIN_FREE_GB")
    try:
        gb = float(v) if v not in (None, "") else (0.0 if TEST_ROOT else 10.0)
    except (TypeError, ValueError):
        gb = 10.0
    return int(max(gb, 0.0) * 1024 ** 3)

def _run_ship(state, dry_run=False, mount=None, checksum=True, lock=None):
    mount = mount or ARCHIVE_MOUNT
    archive_watch(mount, remember=not dry_run)     # 1.10.1: has _verify lost its history since the last look?
    stamped = _ship_apply_verified(state, mount)
    if stamped:
        success(f"{stamped} frame(s) confirmed verified by the PC sweep")
    if not dry_run:
        sf_archive_tally_quietly(state)      # 1.11.0: the Starfront page's archive columns
    rows = own_ship_rows(mount)
    resent = _ship_apply_problems(state, mount, rows)
    if resent:
        info(f"{resent} frame(s) the PC found damaged on the archive are being re-sent "
             f"(see _verify\\pc\\problems.jsonl)")
    items, notes = ship_plan(state, mount, own_rows=rows)
    todo = [i for i in items if not _item_shipped(i)]
    waiting = len(items) - len(todo)
    total = sum(i["entry"].get("size") or 0 for i in todo)
    info(f"Ship: {len(todo)} file(s), {human_size(total)} to {ARCHIVE_LABEL}; "
         f"{waiting} already shipped and awaiting the archive sweep")
    for why, key in notes[:10]:
        warn(f"{why}: {key}")
    if len(notes) > 10:
        warn(f"... and {len(notes)-10} more")
    by_target = {}
    for i in todo:
        parts = i["rel"].replace("\\", "/").split("/")
        by_target.setdefault("/".join(parts[:2]), [0, 0])
        by_target["/".join(parts[:2])][0] += 1; by_target["/".join(parts[:2])][1] += i["entry"].get("size") or 0
    for t, (n, b) in sorted(by_target.items()):
        log(f"  {t.replace('/', chr(92))}: {n} file(s), {human_size(b)}")
    cal = [i for i in todo if i["kind"] == "cal"]
    if cal:
        log(f"  of which calibration frames: {len(cal)} file(s), "
            f"{human_size(sum(i['entry'].get('size') or 0 for i in cal))}")
    if dry_run:
        info("[dry-run] Nothing copied.")
        return True
    if todo:
        try:
            free = shutil.disk_usage(mount).free
        except OSError:
            free = None
        if free is not None and free - total < _archive_free_margin():
            warn(f"The archive has {human_size(free)} free; sending {human_size(total)} would "
                 f"leave less than {human_size(_archive_free_margin())}. Nothing shipped: free "
                 f"up space on the archive first.")
            emit("ship", reachable=True, shipped=0, problems=0, full=True)
            return False
    shipped_log = ship_log_path(mount)
    _confine(shipped_log, "the ship log")
    os.makedirs(os.path.dirname(shipped_log), exist_ok=True)
    ship_id = uuid.uuid4().hex[:12]
    shipped, problems, frames, held_back = 0, [], [], 0
    stamp = now_stamp()
    real_mount = _prefix(os.path.realpath(mount))
    for n, i in enumerate(todo, 1):
        if lock is not None and lock.lost:
            warn("The archive ship lock was taken over; stopping this run. What shipped is "
                 "recorded; the rest waits for next time.")
            break
        e, rel = i["entry"], i["rel"].replace("\\", "/")
        dst = os.path.join(mount, rel)
        if ".." in rel.split("/") or os.path.isabs(rel) \
                or not os.path.realpath(dst).startswith(real_mount):
            # a folder name must never walk a copy out of the archive (V3)
            problems.append((rel, "path leaves the archive folder; not shipped"))
            continue
        _confine(dst, "the ship")
        loc = rel.replace("/", "\\")
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            status, sha, problem = _ship_one(i["src"], dst, loc, e.get("sha256"), e.get("size"),
                                             rows, shipped_log, ship_id, stamp, checksum)
            if status == "problem" and "different" in (problem or "") \
                    and (e.get("sourceType") in _RESAVED_KINDS or e.get("archiveProblem")):
                # a Seestar re-saves a stack under the same name (H4); the
                # other computer may have filed the earlier one. Both are kept:
                # this one goes beside it with this computer's tag (1.7.1). The
                # same for a frame the PC found damaged at its path: the damaged
                # copy stays for the PC to look at, the good one goes beside it
                stem, ext = os.path.splitext(rel)
                ident = machine_identity()
                rel2 = None
                if ident["slugValid"]:
                    for k in range(1, 10):
                        cand = f"{stem}__{ident['slug']}{'' if k == 1 else '-' + str(k)}{ext}"
                        cdst = os.path.join(mount, cand)
                        if not os.path.lexists(cdst) or _hash_dest_uncached(cdst) == e.get("sha256"):
                            rel2 = cand
                            break
                if rel2:
                    dst, loc = os.path.join(mount, rel2), rel2.replace("/", "\\")
                    status, sha, problem = _ship_one(i["src"], dst, loc, e.get("sha256"), e.get("size"),
                                                     rows, shipped_log, ship_id, stamp, checksum)
                if rel2 and status not in ("waiting", "problem"):
                    info(f"{rel}: the archive already holds a different file of that name; "
                         f"this one is filed beside it as {os.path.basename(rel2)}")
            if status == "waiting":
                held_back += 1
            elif status == "problem":
                problems.append((rel, problem))
            else:
                if i["kind"] == "cal":
                    copy = e.setdefault("archive", {}).setdefault(i["link"], {})
                    copy["location"] = loc
                    copy["shippedAt"] = stamp
                else:
                    if e.get("archiveProblem"):      # sent again after the PC's report: history now
                        e.setdefault("archiveProblems", []).append(e.pop("archiveProblem"))
                    e["archiveLocation"] = loc; e["archiveShippedAt"] = stamp
                    if e.get("sha256") is None and sha:
                        e["sha256"] = sha
                state._dirty = True
                frames.append({"sha256": sha, "size": e.get("size"), "filename": e["filename"],
                               "location": loc, "status": status})
                shipped += 1
        except OSError as ex:
            problems.append((rel, str(ex)))
            ok, why = archive_check(mount)
            if not ok:
                warn(f"Archive stopped responding ({why}); stopping this ship run. What shipped "
                     f"is recorded; the rest waits for next time.")
                break
        except Exception as ex:
            problems.append((rel, str(ex)))
        if n % 50 == 0 or n == len(todo):
            show_progress(n, len(todo))
        state.save_ledger_if_due()      # at most once a minute (1.7.1 review); saved again below
    state.history_event("ship", shipped=shipped, problems=len(problems), waiting=held_back)
    state.save_ledger()
    if frames:
        rdir = os.path.join(RECEIPT_BASE, "_ship"); os.makedirs(rdir, exist_ok=True)
        _atomic_write_json(_unique_receipt_path(rdir, f"filed-{stamp}"),
                           {"version": 2, "kind": "filed", "at": stamp, "tool": "astro-import",
                            "machine": MACHINE_LABEL, "archive": ARCHIVE_LABEL,
                            "verifiedBy": f"{MACHINE_LABEL.lower()}-readback",
                            "frames": frames, "problems": problems})
    only_mac = only_on_this_machine(state)
    success(f"Shipped {shipped} file(s). Problems: {len(problems)}. "
            f"Frames cleared from a camera and not yet verified on the archive: {only_mac}.")
    if held_back:
        info(f"{held_back} file(s) wait for the archive sweep to set aside an unfinished copy; "
             f"they go again after that.")
    unfinished = held_back + sum(1 for r in own_ship_rows(mount).values()
                                 if r.get("shipId") == ship_id
                                 and r.get("state") in ("started", "failed"))
    if unfinished and SHIP_FOLDER != "pc":
        # an awake PC then sets them aside within minutes, not at its next
        # nightly sweep (the PC's own unfinished copies wait for that)
        rid = file_request("sweep", mount=mount, quiet=True)
        if rid:
            info(f"Asked the PC to set the unfinished copies aside ({rid}).")
    elif unfinished:
        info("The PC's own unfinished copies are set aside by its next sweep (03:30, or "
             "run --sweep now); they go again after that.")
    for rel, why in problems[:20]:
        warn(f"  {rel}: {why}")
    emit("ship", reachable=True, shipped=shipped, problems=len(problems), onlyMac=only_mac,
         waiting=held_back)
    write_ledger_snapshot(state, mount)
    publish_receipts(mount)
    state.publish_mirror()
    rebuild_projects_quietly(state)         # this computer's own list, as fresh as its ship
    sf_archive_tally_quietly(state)
    return True

def publish_receipts(mount=None):
    """Copy this computer's AstroLog receipts into its own _verify folder on the
    archive (_verify\\<side>\\receipts\\<scope>\\), where AstroLog can read both
    computers' from one place (1.7.1, Brett's decision of 16 Oct). Exclusive
    create, so nothing there is ever written over; a failure only warns."""
    mount = mount or ARCHIVE_MOUNT
    n = 0
    try:
        if not os.path.isdir(RECEIPT_BASE):
            return 0
        for scope in sorted(os.listdir(RECEIPT_BASE)):
            sdir = os.path.join(RECEIPT_BASE, scope)
            if scope.startswith(("_", ".")) or not os.path.isdir(sdir):
                continue
            for name in sorted(os.listdir(sdir)):
                if not name.lower().endswith(".json") or name.startswith("."):
                    continue
                dst = _verify_path(mount, SHIP_FOLDER, "receipts", scope, name)
                if os.path.exists(dst):
                    continue
                _confine(dst, "the published receipt")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(os.path.join(sdir, name), "rb") as fin:
                    data = fin.read()
                try:
                    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
                except FileExistsError:
                    continue
                with os.fdopen(fd, "wb") as fout:
                    fout.write(data)
                n += 1
        if n:
            info(f"{n} AstroLog receipt(s) published to the archive (_verify\\{SHIP_FOLDER}\\receipts).")
    except OSError as e:
        warn(f"Receipts could not be published to the archive ({e}); the next ship tries again.")
    return n


# ═══════════════════════════════════════════════════════════════════════════
# THE ARCHIVE PC (1.7.0): sweep, inventory, hash cache, heartbeat, requests
# ═══════════════════════════════════════════════════════════════════════════
# The PC runs this same engine (Sync View spec, section 2): its scheduled
# tasks only start Python. Everything it writes on the archive goes into
# _verify\pc\, where the share user may only read (P6). The Mac asks for work
# by dropping a request in _verify\mac\requests\ and never moves anything on
# the archive; the PC never deletes a request.

PC_SWEEP_WAIT_S = SHIP_LOCK_BREAK_S # an unfinished copy is set aside only this long after its ship
PC_CREATED_SLACK_S = 10 * 60        # ...and only if it was made by that ship (clocks drift)
PC_HEARTBEAT_EVERY_S = 60           # while a job runs (spec 10.1); the 5-minute task when idle
PC_KEEP_GENERATION_S = 24 * 3600    # the previous inventory stays readable this long
PC_REQUEST_EXPIRE_S = 24 * 3600
PC_JOB_RENEW_S = 60                 # a running job touches its lock this often...
PC_JOB_STALE_S = 10 * 60            # ...so one not touched for this long is a leftover
PC_HASH_MINUTES = 360               # the nightly hash stops at a file after this long
PC_ROLLING_SHARE = 30               # P7: a 1/30th of the cached files is re-read each night
REQUEST_KINDS = ("sweep", "inventory", "hash", "preclear")
REQUEST_KINDS_HANDLED = ("sweep", "inventory")      # hash and preclear come in phase 2
REQUEST_MAX_BYTES = {"sweep": 4096, "inventory": 4096, "hash": 2 << 20, "preclear": 2 << 20}
REQUEST_RE = re.compile(r"^(sweep|inventory|hash|preclear)-(\d{8}T\d{6}Z)-([a-z0-9-]{1,32})"
                        r"-([0-9a-f]{8})\.json$")
RESPONSE_FINAL = ("done", "failed", "expired", "rejected")
INVENTORY_SKIP = ("_verify", "_index", "_quarantine", "_rights-check")   # top level (7.1, decision 17)
# what a failed check of a shipped frame writes; such a path isn't checked again by itself
_VERIFY_PROBLEMS = ("missing", "hash", "outside archive")
INVENTORY_NOISE = ("thumbs.db", "desktop.ini")     # and every hidden dot-file
_FIT_EXTS = (".fit", ".fits", ".fts")
_RESERVED_NAMES = ({"con", "prn", "aux", "nul", "conin$", "conout$"}
                   | {f"{d}{n}" for d in ("com", "lpt") for n in "123456789¹²³"})

def safe_relpath(rel, root=None):
    """A path read from a file, as section 12 of the spec wants it before it is
    ever opened: '/'-separated and NFC, or None when it is absolute, has a
    drive letter or is UNC, has '..', a control character or ':', a part
    ending in a dot or a space, is over 260 characters, uses a Windows
    reserved name (NUL.txt, COM1, CONIN$, LPT¹ ...), or leaves `root`."""
    if not isinstance(rel, str):
        return None
    rel = unicodedata.normalize("NFC", rel.replace("\\", "/"))
    if not rel or len(rel) > 260 or rel.startswith("/") or ":" in rel:
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in rel):
        return None
    for part in rel.split("/"):
        if part in ("", ".", "..") or part[-1] in ". ":
            return None
        if part.split(".", 1)[0].lower() in _RESERVED_NAMES:
            return None
    if root is not None and not _within(os.path.join(root, *rel.split("/")), root):
        return None
    return rel

def _find_spelling(mount, rel_raw, rel):
    """The file a ship row names, tried as the row spells it, then in NFC,
    then in NFD (1.7.1 review): a Mac can write "Café" decomposed while the
    row carries it composed, and on NTFS those are two names. After
    safe_relpath passed on `rel`; the spellings differ only in normalisation.
    (path, stat) or (None, None)."""
    tried = []
    for cand in (str(rel_raw).replace("\\", "/"), rel, unicodedata.normalize("NFD", rel)):
        if cand in tried:
            continue
        tried.append(cand)
        p = os.path.join(mount, *cand.split("/"))
        try:
            return p, os.stat(p)
        except OSError:
            continue
    return None, None

def _is_reparse(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)

def _has_reparse(root, rel):
    """Is any folder or file on the way to rel a link or a junction?"""
    p = root
    for part in rel.split("/"):
        p = os.path.join(p, part)
        try:
            if _is_reparse(os.lstat(p)):
                return True
        except OSError:
            return False
    return False

def _pc_path(mount, *parts):
    return _verify_path(mount, "pc", *parts)

_JSON_READ_CAP = 256 << 20          # a "JSON" file bigger than this is not ours to parse

def _read_json_file(path):
    """A JSON object from a file, or {}: a byte-order mark (Notepad,
    PowerShell 5) is fine; anything unreadable, not an object, too big or
    too deep is {} — never a crash. Readers that need to know the
    difference check the path themselves."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > _JSON_READ_CAP:
            return {}
        with open(path, encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, RecursionError, MemoryError):
        return {}

def _append_rows(path, rows):
    """Append rows to a .jsonl the PC owns, flushed to the disk."""
    if not rows:
        return
    _confine(path, "a PC log")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())

def _write_json_file(path, data):
    _confine(path, "a status file")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _atomic_write_json(path, data)

def _pc_role(what):
    """The PC's jobs read the archive from its own disk: Windows only (and test
    mode, which simulates it). The machine's short name must be valid too."""
    if not (IS_WINDOWS or TEST_ROOT):
        error(f"{what} runs on the archive PC (Windows), where the archive is its own disk. "
              f"On this computer, --request asks the PC for it.")
        sys.exit(2)
    bad = slug_problem()
    if bad:
        error(f"Nothing done: {bad}.")
        sys.exit(2)

def _pc_trusts(path):
    """A file in _verify\\pc counts only when this account owns it (P6). None
    or a missing file: trusted (Windows can't say, or there's nothing yet)."""
    if not os.path.exists(path):
        return True
    ok = owner_trusted(path)
    if ok is False:
        warn(f"Not trusted (its owner isn't this account, Administrators or SYSTEM): {path}")
        return False
    return True

class _JobLock:
    """One sweep, one inventory and one hash at a time on this computer: a
    lock file in the state folder naming the process, touched every minute
    while the job runs (as the archive's ship lock is renewed). A lock not
    touched for ten minutes is a leftover from a job that was stopped, even
    if Windows has since given its process number to another program."""

    def __init__(self, name):
        self.name, self.path, self.held = name, os.path.join(STATE_DIR, f"{name}.lock"), False
        self._stop = threading.Event()

    def __enter__(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if job_running(self.name):
                    return self
                if not _remove_retrying(self.path):
                    return self
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "since": _utc_iso()}, f)
            self.held = True
            threading.Thread(target=self._renew, daemon=True).start()
            return self
        return self

    def _renew(self):
        while not self._stop.wait(PC_JOB_RENEW_S):
            try:
                os.utime(self.path, None)
            except OSError:
                pass                       # read by another process this instant: next minute

    def __exit__(self, *exc):
        if self.held:
            self._stop.set()
            _remove_retrying(self.path)
            self.held = False
        return False

def _remove_retrying(path, tries=20):
    """Remove one of this computer's own lock files. On Windows a reader
    holding it open for a moment blocks that, so try again briefly."""
    for n in range(tries):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if n == tries - 1:
                return False
            time.sleep(0.1)
    return False

def job_running(name):
    """Is this computer's sweep / inventory / hash running right now? Its lock
    was touched in the last ten minutes, and the process it names is alive."""
    path = os.path.join(STATE_DIR, f"{name}.lock")
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return False
    if age > PC_JOB_STALE_S:
        return False
    held = _read_json_file(path)
    if not held:
        return True                       # being written this instant
    return pid_alive(held.get("pid"))

def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0

def _hash_progress_path():
    return os.path.join(STATE_DIR, "hash-progress.json")

# ── The archive's records, watched (1.10.1) ──────────────────────────────────
# On 31 Oct 2026 the archive's _verify folder was moved aside by hand. The
# importer found none, started an empty one without a word, and for sixteen
# days the PC's project list stood still and nobody was told. Three guards:
# the PC leaves a note in _verify saying what it is; each computer remembers
# how big its OWN append-only logs on the archive were and says so, loudly,
# when one has shrunk or gone (they only ever grow); and a failed nightly is
# an alarm too. An alarm is words in --status, the panel and the Observatory's
# status line, a notification and a push, repeated once a day until it clears
# by itself. Nothing is refused and nothing on the archive is touched.
ARCHIVE_WATCH_NAME = "archive-watch.json"
VERIFY_NOTE_NAME = "READ ME - do not move this folder.txt"
ALARM_RENOTIFY_HOURS = 24
ALARM_KINDS = ("history-lost", "nightly-failed", "starfront-device")

def _watch_path():
    return os.path.join(STATE_DIR, ARCHIVE_WATCH_NAME)

def _watch_load():
    d = _read_json_file(_watch_path())
    for k in ("files", "alarms"):
        if not isinstance(d.get(k), dict):
            d[k] = {}
    d["schema"] = "archive-watch/1"
    return d

def _watch_save(d):
    try:
        _confine(_watch_path(), "the archive watch")
        os.makedirs(STATE_DIR, exist_ok=True)
        _atomic_write_json(_watch_path(), d)
    except OSError as e:
        debug(f"archive-watch.json could not be written: {e}")

def active_alarms():
    """The alarms standing on this computer: [{kind, short, text, since}].
    Read from the state folder only, never from the archive, so the status
    line can ask on every look (a sleeping share must not stall the panel)."""
    alarms = _read_json_file(_watch_path()).get("alarms")
    out = []
    for kind in ALARM_KINDS:
        a = alarms.get(kind) if isinstance(alarms, dict) else None
        if isinstance(a, dict) and isinstance(a.get("text"), str) and a["text"]:
            out.append({"kind": kind, "short": a.get("short") if isinstance(a.get("short"), str) and a.get("short")
                        else a["text"], "text": a["text"],
                        "since": a.get("since") if isinstance(a.get("since"), str) else None})
    return out

def _alarm_set(d, kind, short, text):
    """Raise (or keep) an alarm; say it aloud at most once every
    ALARM_RENOTIFY_HOURS while it stands. True when it was said this time."""
    a = d["alarms"].get(kind) if isinstance(d["alarms"].get(kind), dict) else {"since": _utc_iso()}
    a.update(short=short, text=text)
    d["alarms"][kind] = a
    told = _hours_since(a.get("notifiedAt")) if a.get("notifiedAt") else None
    if told is not None and told < ALARM_RENOTIFY_HOURS:
        return False
    a["notifiedAt"] = _utc_iso()
    notify(short, "FITS Importer: please look")
    notify_push("FITS Importer: please look", text)
    return True

def _alarm_clear(d, kind, said):
    if kind not in d["alarms"]:
        return False
    d["alarms"].pop(kind)
    success(said)
    return True

def _own_archive_logs(mount):
    """This computer's own append-only files on the archive: its ship log,
    and on the PC the sweep's verified.jsonl (of which it is the only writer)."""
    logs = [ship_log_path(mount)]
    if ship_sides()[0] == "pc":
        logs.append(_pc_path(mount, "verified.jsonl"))
    return logs

def archive_watch(mount=None, remember=True):
    """Has this computer's own log on the archive shrunk or gone since it last
    looked? Those files are only ever added to, so smaller means the _verify
    folder was moved, renamed or replaced. Looks only while the archive is
    reachable (a share that isn't mounted says nothing about its records),
    remembers the sizes in archive-watch.json (state folder), raises or clears
    the 'history-lost' alarm. remember=False (a dry run) only looks and says.
    Returns the alarms standing."""
    mount = mount or ARCHIVE_MOUNT
    try:
        ok, _why = archive_check(mount, write_test=False)
    except OSError:
        ok = False
    if not ok:
        return active_alarms()
    d = _watch_load()
    before = json.dumps(d, sort_keys=True)
    lost = []
    for path in _own_archive_logs(mount):
        try:
            size = os.path.getsize(path)
        except FileNotFoundError:
            size = -1
        except OSError:
            continue                      # couldn't look (the share hiccuped): no verdict either way
        key = os.path.normcase(os.path.abspath(path))
        was = d["files"].get(key) if isinstance(d["files"].get(key), dict) else {}
        old = was.get("size") if isinstance(was.get("size"), int) else 0
        if old > 0 and size < old:
            lost.append((path, old, size))
        elif size >= 0 and size != old:
            d["files"][key] = {"size": size, "seenAt": _utc_iso()}
    if lost:
        path, old, size = lost[0]
        folder = _verify_path(mount)
        now = "is not there now" if size < 0 else f"holds {human_size(size)} now"
        short = "Check the archive: its records folder (_verify) has lost history"
        text = (f"The importer's records on the archive have lost history: {path} held {human_size(old)} "
                f"when this computer last looked and {now}. Was the _verify folder moved, renamed or "
                f"replaced? It belongs at {folder}. No frame is lost by this, but until it is back the "
                f"importer can't tell what was shipped and checked.")
        warn(text)
        if remember:
            _alarm_set(d, "history-lost", short, text)
    elif remember:
        _alarm_clear(d, "history-lost", "The archive's records are as this computer remembers them again.")
    if remember and json.dumps(d, sort_keys=True) != before:
        _watch_save(d)
    return active_alarms() if remember else \
        ([{"kind": "history-lost", "short": short, "text": text, "since": None}] if lost else [])

def ensure_verify_note(mount=None):
    """The PC leaves one plain-text note in _verify saying what the folder is
    and that it must stay where it is. Created only when missing, under its
    own name, by the PC alone (the Mac may not write in _verify itself); a
    failure is nothing to stop a job for. Returns the path when it made it."""
    mount = mount or ARCHIVE_MOUNT
    if ship_sides()[0] != "pc":
        return None
    path = _verify_path(mount, VERIFY_NOTE_NAME)
    try:
        _confine(path, "the note in _verify")
        if os.path.lexists(path) or not os.path.isdir(_verify_path(mount)):
            return None
        text = ("DO NOT MOVE, RENAME OR DELETE THIS FOLDER\r\n"
                "\r\n"
                "_verify is the BrettjoAstro FITS Importer's memory on the archive:\r\n"
                "\r\n"
                "  - each computer's ship log (what it filed here, and when);\r\n"
                "  - the PC's proof of which archive copies it has read back and checked;\r\n"
                "  - each computer's record, which the other computer reads.\r\n"
                "\r\n"
                f"The importer on the Mac and on the PC expects it exactly here:\r\n  {_verify_path(mount)}\r\n"
                "\r\n"
                "If it is moved, the importer loses track of what was shipped and checked,\r\n"
                "and the list of what is ready to process stops updating. (This happened on\r\n"
                "31 Oct 2026.) No image is lost by that, and the importer will now tell you,\r\n"
                "but the cure is simply to put the folder back where it was. If you are not\r\n"
                "sure, leave it and ask.\r\n"
                "\r\n"
                f"Written by the importer on the PC ({machine_identity()['label']}), {_utc_iso()[:10]}. "
                "Nothing in here needs doing by hand.\r\n")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
        return path
    except OSError as e:
        debug(f"the note in _verify could not be written: {e}")
        return None

def nightly_alarm(status):
    """After --pc-nightly: a step that failed (a 'busy' one aside: another job
    held the lock, and the next run does it) is an alarm on the PC, with the
    step's own words when it gave any; a clean night clears it."""
    steps = status.get("steps") if isinstance(status.get("steps"), dict) else {}
    failed = [k for k, v in steps.items()
              if isinstance(v, dict) and not v.get("ok") and v.get("why") != "busy"]
    d = _watch_load()
    before = json.dumps(d, sort_keys=True)
    if failed:
        runs = status.get("failedRuns") if isinstance(status.get("failedRuns"), int) else 1
        why = next((str(steps[k].get("why") or steps[k].get("error")) for k in failed
                    if steps[k].get("why") or steps[k].get("error")), "")
        short = f"Check the PC's nightly job: it failed at {', '.join(failed)}" + \
            (f" ({runs} runs in a row)" if runs > 1 else "")
        made = status.get("projectsGeneratedAt")
        text = short + "." + (f" It said: {why}" if why else "") + \
            (f" The project list on the PC is from {str(made)[:10]}." if made and
             any(k.startswith("projects") for k in failed) else "") + \
            " The details are in _verify\\pc\\nightly-status.json."
        warn(text)
        _alarm_set(d, "nightly-failed", short, text)
    else:
        _alarm_clear(d, "nightly-failed", "The PC's nightly job ran clean again.")
    if json.dumps(d, sort_keys=True) != before:
        _watch_save(d)
    return failed


def write_heartbeat(mount, job=None, progress=None):
    """_verify\\pc\\pc-heartbeat.json (spec 10.1): what the PC is doing, so the
    Mac can tell asleep from busy. Every minute while a job runs and every five
    minutes when idle; a failed write never stops a job."""
    ident = machine_identity()
    hashing = job_running("hash")
    rec = {"schema": "pc-heartbeat/1", "generatedAt": _utc_iso(),
           "job": job or ("hash" if hashing else "idle"), "progress": progress,
           "sweepRunning": job_running("sweep"), "inventoryRunning": job_running("inventory"),
           "hashProgress": _read_json_file(_hash_progress_path()) if hashing else None,
           "machineId": ident["slug"], "machineLabel": ident["label"], "version": VERSION}
    try:
        _write_json_file(_pc_path(mount, "pc-heartbeat.json"), rec)
    except OSError:
        pass
    return rec

class _Beat:
    """A job's heartbeat: at most once a minute unless forced."""

    def __init__(self, mount, job):
        self.mount, self.job, self.last = mount, job, 0.0

    def __call__(self, progress=None, force=False):
        if force or time.monotonic() - self.last >= PC_HEARTBEAT_EVERY_S:
            self.last = time.monotonic()
            write_heartbeat(self.mount, self.job, progress)

def ship_lock_live(mount):
    """Is someone shipping into the archive right now (a lock renewed in the
    last ten minutes, or a 1.6 lock under six hours old)?"""
    held = _read_json_file(_verify_path(mount, "lock", "ship.lock"))
    if held:
        renewed = _parse_utc(held.get("renewedAt"))
        if renewed and (_utc_now() - renewed).total_seconds() <= SHIP_LOCK_BREAK_S:
            return True
    elif os.path.exists(_verify_path(mount, "lock", "ship.lock")):
        return True                                  # being written this instant
    legacy = _verify_path(mount, "ship.lock")
    return os.path.exists(legacy) and time.time() - _mtime(legacy) < LEGACY_SHIP_LOCK_STALE_S

def _ship_log_files(mount):
    """Every computer's ship log: the 1.6 ones in _verify\\ and, from 1.7.0,
    each one in its computer's own folder (_verify\\mac\\, _verify\\pc\\)."""
    v = _verify_path(mount)
    out = []
    try:
        folders = [v] + sorted(os.path.join(v, n) for n in os.listdir(v)
                               if n != "lock" and os.path.isdir(os.path.join(v, n)))
    except OSError:
        return out
    for d in folders:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        out += [os.path.join(d, n) for n in names
                if n.lower().startswith("shipped") and n.lower().endswith(".jsonl")
                and os.path.isfile(os.path.join(d, n))]
    return out

def _verified_rows(mount):
    rows = []
    for p in (_pc_path(mount, "verified.jsonl"), _verify_path(mount, "verified.jsonl")):
        if _pc_trusts(p):
            rows += _read_jsonl_rows(p)
    return rows

def _problem_rows(mount):
    rows = []
    for p in (_pc_path(mount, "problems.jsonl"), _verify_path(mount, "problems.jsonl")):
        if _pc_trusts(p):
            rows += _read_jsonl_rows(p)
    return rows

def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None

def _problem_row(relpath, problem, sha=None, size=None, **extra):
    return {"schema": "problem-row/1", "relpath": relpath, "sha256": sha, "size": size,
            "problem": problem, "at": now_stamp(), "atUtc": _utc_iso(),
            "machineId": machine_identity()["slug"], **extra}

def _quarantine_dest(root, rel, folder="ship-incomplete"):
    """Where an unfinished copy goes, never over anything already set aside."""
    base = os.path.join(root, "_Quarantine", folder, *rel.split("/"))
    dest, n = base, 2
    stem, ext = os.path.splitext(base)
    while os.path.lexists(dest):
        dest = f"{stem} ({n}){ext}"
        n += 1
    return dest

def _old_partials(root):
    """Files a 1.6 ship left behind: <name>.partial (also .mac.partial and
    .pc.partial) and <name>.BAD. Listed by every sweep; moved only when Brett
    says so (--move-old-partials)."""
    out = []
    for dp, dns, fns in os.walk(root):
        if dp == root:
            dns[:] = [d for d in dns if d.lower() not in INVENTORY_SKIP + ("_to_delete",)]
        for fn in fns:
            low = fn.lower()
            if low.endswith(".partial") or low.endswith(".bad"):
                p = os.path.join(dp, fn)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    out.append((os.path.relpath(p, root).replace(os.sep, "/"), st.st_size))
    return sorted(out)

def run_sweep(mount=None, move_old_partials=False, beat=None):
    """The PC's check of what was shipped (spec P1, replacing sweep.ps1): every
    frame a ship log calls shipped is re-read from the PC's own disk,
    unbuffered, and a match is written to _verify\\pc\\verified.jsonl, which
    the Mac reads to stamp archiveVerifiedAt. A mismatch or a missing file goes
    to problems.jsonl and is never retried by itself. A copy a ship started
    and never finished is set aside into _Quarantine\\ship-incomplete\\ (the
    one thing the PC moves by itself, decision 18), so the Mac can send it
    again to the same path. Nothing is deleted. Returns a summary dict."""
    mount = mount or ARCHIVE_MOUNT
    if not os.path.isdir(mount):
        warn(f"The archive isn't there: {mount}. Nothing swept.")
        return {"ok": False, "why": "archive missing"}
    beat = beat or _Beat(mount, "sweep")
    with _JobLock("sweep") as lock:
        if not lock.held:
            info("A sweep is already running on this computer; this one stops here.")
            return {"ok": False, "why": "busy"}
        beat(force=True)
        return _sweep(mount, move_old_partials, beat)

def _sweep(mount, move_old_partials, beat):
    pc = _pc_path(mount)
    os.makedirs(pc, exist_ok=True)
    started_at = time.time()
    stamp, ident = now_stamp(), machine_identity()
    verified_rows, problem_rows = _verified_rows(mount), _problem_rows(mount)
    done = {(_relkey(r.get("relpath", "")), r.get("sha256")) for r in verified_rows}
    ever_verified = {_relkey(r.get("relpath", "")) for r in verified_rows}
    bad = {}       # relkey -> when the latest verdict-problem on it was noted (UTC, or None)
    for r in problem_rows:
        if str(r.get("problem")) in _VERIFY_PROBLEMS or str(r.get("problem")).startswith("size "):
            k, t = _relkey(r.get("relpath", "")), _parse_utc(r.get("atUtc"))
            if k not in bad or (t is not None and (bad[k] is None or t > bad[k])):
                bad[k] = t

    def shipped_since_problem(k, row):
        """A path with a problem row is not checked again by itself, unless a
        ship sent the frame again after the problem was noted (1.7.1 review)."""
        if k not in bad:
            return True
        t_row = _parse_utc(row.get("at"))
        return bool(bad[k] and t_row and t_row > bad[k])
    bad_kind = {(_relkey(r.get("relpath", "")), r.get("problem")) for r in problem_rows}
    # every log's rows, folded per archive path
    pending, seen, last = [], set(), {}
    for logf in _ship_log_files(mount):
        per_last, per_started = {}, {}
        for r in _read_jsonl_rows(logf):
            rel = r.get("relpath")
            if not isinstance(rel, str) or not rel:
                continue
            state_ = r.get("state", "shipped")             # 1.6 rows: always shipped
            k = _relkey(rel)
            if state_ == "shipped":
                pair = (k, r.get("sha256"))
                if _int(r.get("size")) is not None and pair not in done \
                        and shipped_since_problem(k, r) and pair not in seen:
                    seen.add(pair)
                    pending.append(r)
            if state_ in ("started", "shipped", "failed", "not-created"):
                per_last[k] = r
                if state_ == "started":
                    per_started[k] = r
        for k, r in per_last.items():
            last.setdefault(k, []).append((r, per_started.get(k)))
    lines = [f"sweep {stamp}  root={mount}  pending={len(pending)}  machine={ident['slug']}"]
    new_verified, new_problems, quarantined, waiting, soon = [], [], [], [], 0
    unreadable = []
    ok_n = fail_n = missing_n = 0
    read_kinds = set()
    info(f"Sweep: {len(pending)} shipped file(s) to check on {ARCHIVE_LABEL}")
    for n, r in enumerate(pending, 1):
        beat(progress=f"{n}/{len(pending)}")
        rel_raw, want_sha, want_size = r["relpath"], r.get("sha256"), _int(r.get("size"))
        rel = safe_relpath(rel_raw, mount)
        if rel is None:
            fail_n += 1
            new_problems.append(_problem_row(rel_raw, "outside archive", want_sha, want_size))
            lines.append(f"OUTSIDE  {rel_raw}")
            continue
        p, st = _find_spelling(mount, rel_raw, rel)
        if st is None:
            missing_n += 1
            new_problems.append(_problem_row(rel_raw, "missing", want_sha, want_size))
            lines.append(f"MISSING  {rel_raw}")
            continue
        if st.st_size != want_size:
            fail_n += 1
            new_problems.append(_problem_row(rel_raw, f"size {st.st_size}", want_sha, want_size))
            lines.append(f"BADSIZE  {rel_raw}")
            continue
        try:
            got, _size, read = hash_file_unbuffered(p)
        except OSError as e:
            # in use, or a read error: not a verdict on the frame, so no
            # problem row; the next sweep reads it again
            unreadable.append(rel_raw)
            lines.append(f"UNREADABLE  {rel_raw}  ({e.strerror or e}; tried again next time)")
            continue
        read_kinds.add(read)
        if want_sha and got != want_sha:
            fail_n += 1
            new_problems.append(_problem_row(rel_raw, "hash", want_sha, want_size, found=got))
            lines.append(f"BADHASH  {rel_raw}")
            continue
        ok_n += 1
        new_verified.append({"schema": "verified-row/1", "relpath": rel_raw, "sha256": got,
                             "size": want_size, "verifiedAt": now_stamp(), "read": read,
                             "hashedBy": ident["slug"]})
        if len(new_verified) >= 200:             # a long sweep keeps what it proved
            _append_rows(_pc_path(mount, "verified.jsonl"), new_verified)
            new_verified = []
        if n % 200 == 0:
            print(f"  {n} / {len(pending)}")
    _append_rows(_pc_path(mount, "verified.jsonl"), new_verified)
    # copies a ship started and never finished (decision 1: only these)
    shipping = ship_lock_live(mount)
    now = _utc_now()
    for k, entries in sorted(last.items()):
        if any(r.get("state") in ("shipped", "not-created") for r, _s in entries):
            continue
        rows_ = [r for r, _s in entries]
        starts = [s for _r, s in entries if s] or rows_
        lastrow = max(rows_, key=lambda x: _parse_utc(x.get("at")) or now)
        rel_raw = lastrow["relpath"]
        rel = safe_relpath(rel_raw, mount)
        if rel is None:
            continue
        p = os.path.join(mount, *rel.split("/"))
        try:
            st = os.lstat(p)
        except OSError:
            continue                              # set aside already, or never created
        if not stat.S_ISREG(st.st_mode):
            continue
        began = max((_parse_utc(s.get("at")) for s in starts if _parse_utc(s.get("at"))),
                    default=None)
        latest = max((_parse_utc(r.get("at")) for r in rows_ if _parse_utc(r.get("at"))),
                     default=None)
        if began is None or latest is None:
            continue
        why_not = None
        if shipping:
            why_not = "a ship is running"
        elif (now - latest).total_seconds() < PC_SWEEP_WAIT_S:
            why_not = "its ship ended less than ten minutes ago"
        elif k in ever_verified:
            why_not = "the PC verified this path once"
        elif file_created_at(st) < began.timestamp() - PC_CREATED_SLACK_S:
            why_not = "the file is older than the ship that started it"
        elif _int(lastrow.get("size")) is not None and st.st_size > _int(lastrow.get("size")):
            why_not = "the file is bigger than the frame that was being sent"
        if why_not:
            waiting.append((rel_raw, why_not))
            soon += why_not in ("a ship is running", "its ship ended less than ten minutes ago")
            lines.append(f"LEFT  {rel_raw}  ({why_not})")
            if why_not.startswith("the file is") or why_not.startswith("the PC verified"):
                problem = f"unfinished copy left where it is: {why_not}"
                if (k, problem) not in bad_kind:
                    bad_kind.add((k, problem))
                    new_problems.append(_problem_row(rel_raw, problem, lastrow.get("sha256"),
                                                     _int(lastrow.get("size"))))
            continue
        want_sha, want_size = lastrow.get("sha256"), _int(lastrow.get("size"))
        if want_sha and want_size == st.st_size:
            # every byte may be there after all (only the row, or the
            # read-back, failed): a whole, correct copy stays, and the next
            # ship of the computer that started it records it
            try:
                whole = hash_file_unbuffered(p)[0] == want_sha
            except OSError:
                waiting.append((rel_raw, "couldn't be read just now"))
                lines.append(f"LEFT  {rel_raw}  (couldn't be read just now)")
                continue
            if whole:
                waiting.append((rel_raw, "whole and correct: its computer's next ship records it"))
                lines.append(f"LEFT  {rel_raw}  (whole and correct; the next ship records it)")
                continue
        dest = _quarantine_dest(mount, rel)
        _confine(dest, "the sweep")
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.rename(p, dest)
        except OSError as e:
            waiting.append((rel_raw, f"couldn't move it: {e.strerror or e}"))
            lines.append(f"STUCK  {rel_raw}  ({e})")
            continue
        q = {"schema": "quarantine-row/1", "relpath": rel_raw,
             "movedTo": os.path.relpath(dest, mount).replace(os.sep, "/"), "size": st.st_size,
             "expectedSize": _int(lastrow.get("size")), "sha256": lastrow.get("sha256"),
             "state": lastrow.get("state"), "why": lastrow.get("why"),
             "startedAt": _utc_iso(began), "shipId": lastrow.get("shipId"),
             "shippedBy": lastrow.get("machineId"), "movedAt": now_stamp(),
             "movedAtUtc": _utc_iso(), "machineId": ident["slug"]}
        _append_rows(_pc_path(mount, "quarantine.jsonl"), [q])
        quarantined.append(rel_raw)
        lines.append(f"SETASIDE  {rel_raw}  -> {q['movedTo']}")
    _append_rows(_pc_path(mount, "problems.jsonl"), new_problems)
    # what a 1.6 ship left behind: listed, moved only on Brett's word
    partials = _old_partials(mount)
    moved_partials = 0
    if partials and move_old_partials:
        if shipping:
            warn("A ship is running, so the old partial copies stay where they are this time.")
        else:
            for rel, size in partials:
                p = os.path.join(mount, *rel.split("/"))
                dest = _quarantine_dest(mount, rel, "old-partials")
                _confine(dest, "the sweep")
                try:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    os.rename(p, dest)
                except OSError as e:
                    lines.append(f"STUCK  {rel}  ({e})")
                    continue
                moved_partials += 1
                _append_rows(_pc_path(mount, "quarantine.jsonl"), [{
                    "schema": "quarantine-row/1", "relpath": rel, "size": size,
                    "movedTo": os.path.relpath(dest, mount).replace(os.sep, "/"),
                    "why": "a partial copy a 1.6 ship left behind", "movedAt": now_stamp(),
                    "movedAtUtc": _utc_iso(), "machineId": ident["slug"]}])
                lines.append(f"OLDPARTIAL moved  {rel}")
    for rel, size in partials[:200]:
        if not move_old_partials:
            lines.append(f"OLDPARTIAL  {rel}  ({human_size(size)})")
    left_partials = partials if not move_old_partials or shipping else \
        _old_partials(mount)
    total_verified = len(_verified_rows(mount))
    total_problems = len(_problem_rows(mount))
    status = {"schema": "sweep-status/1", "sweptAt": stamp, "sweptAtUtc": _utc_iso(),
              "verifiedThisRun": ok_n, "failedThisRun": fail_n, "missingThisRun": missing_n,
              "quarantinedThisRun": len(quarantined), "waitingThisRun": len(waiting),
              "unreadableThisRun": len(unreadable),
              "pendingBefore": len(pending), "totalVerified": total_verified,
              "totalProblems": total_problems,
              "oldPartials": {"count": len(left_partials),
                              "bytes": sum(s for _r, s in left_partials),
                              "movedThisRun": moved_partials},
              "read": "unbuffered" if read_kinds == {"unbuffered"} else
                      ("buffered" if read_kinds else None),
              "durationS": round(time.time() - started_at, 1),
              "machineId": ident["slug"], "machineLabel": ident["label"], "version": VERSION}
    _write_json_file(_pc_path(mount, "status.json"), status)
    summary = (f"verified {ok_n}   failed {fail_n}   missing {missing_n}   set aside "
               f"{len(quarantined)}   total verified {total_verified}   total problems "
               f"{total_problems}")
    lines.append(summary)
    logp = _pc_path(mount, f"sweep_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log")
    try:
        _confine(logp, "the sweep log")
        with open(logp, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass
    success(f"Sweep: {summary}")
    if quarantined:
        info(f"{len(quarantined)} unfinished copy(ies) set aside into _Quarantine\\ship-incomplete; "
             f"the computer that started them sends them again on its next ship.")
    for rel, why in waiting[:10]:
        log(f"left in place: {rel} ({why})")
    if left_partials:
        info(f"{len(left_partials)} old partial copy(ies) from before 1.7.0 "
             f"({human_size(sum(s for _r, s in left_partials))}) are listed in {logp}. "
             f"To move them into _Quarantine\\old-partials: --sweep --move-old-partials")
    if unreadable:
        warn(f"{len(unreadable)} shipped frame(s) couldn't be read just now (in use, or a read "
             f"error); the next sweep reads them again. They are listed in {logp}.")
    if fail_n or missing_n:
        warn(f"ATTENTION: see {_pc_path(mount, 'problems.jsonl')}")
    beat(force=True)
    return {"ok": True, "verified": ok_n, "failed": fail_n, "missing": missing_n,
            "setAside": len(quarantined), "waiting": len(waiting), "waitingSoon": soon,
            "unreadable": len(unreadable),
            "oldPartials": len(left_partials), "problems": total_problems}

# ── Inventory (spec 7.1) ─────────────────────────────────────────────────────

def _walk_files(root, archive):
    """(relpath, stat, path) for every file under root: the relpath
    '/'-separated and NFC, the path as it is on the disk (a name stored
    decomposed is opened as stored, never by its NFC spelling). Skips
    _verify, _Index, _Quarantine and _rights-check at the top of the archive,
    links and junctions, and hidden bookkeeping (Finder's .DS_Store, the
    importer's .imported_files, Explorer's Thumbs.db). Unsafe names come back
    with stat None."""
    out = []
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if _is_reparse(st):
                continue
            rel = os.path.relpath(e.path, root).replace(os.sep, "/")
            if e.is_dir(follow_symlinks=False):
                if archive and d == root and e.name.lower() in INVENTORY_SKIP:
                    continue
                stack.append(e.path)
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            low = e.name.lower()
            if low in INVENTORY_NOISE or low.startswith("."):
                continue
            safe = safe_relpath(rel)
            out.append((safe or rel, st if safe else None, e.path))
    out.sort(key=lambda x: x[0])
    return out

_DAY_RE = re.compile(r"\bDay (\d+)$")
_KIND_FOLDERS = {"biases": "bias", "bias": "bias", "darks": "dark", "dark": "dark",
                 "flats": "flat", "flat": "flat", "darkflats": "darkflat", "dark flats": "darkflat"}

def _inventory_row(rel, st, cached):
    parts = rel.split("/")
    name = parts[-1]
    low = name.lower()
    retired = parts[0].lower() == "_to_delete"
    where = parts[1:] if retired else parts
    kind = next((_KIND_FOLDERS[p.lower()] for p in reversed(parts[:-1])
                 if p.lower() in _KIND_FOLDERS), None)
    if kind is None:
        prefix = low.split("_", 1)[0]
        if prefix in ("light", "bias", "dark", "flat"):
            kind = prefix
        elif low.startswith("stacked_"):
            kind = "stack"
        elif low.endswith(_FIT_EXTS):
            kind = "light"
        else:
            kind = "other"
    day = None
    for p in reversed(parts[:-1]):
        m = _DAY_RE.search(p)
        if m:
            day = int(m.group(1))
            break
    night = _seestar_file_night(name)
    hit = cached if cached and cached.get("size") == st.st_size \
        and cached.get("mtimeNs") == st.st_mtime_ns else None
    return {"schema": "inventory-row/1", "relpath": rel, "size": st.st_size,
            "mtimeNs": st.st_mtime_ns,
            "camera": where[0] if len(where) > 1 else None, "rig": None,
            "target": where[1] if len(where) > 2 else None,
            "night": night, "nightSource": "filename" if night else None, "day": day,
            "kind": kind, "retired": retired,
            "sha256": hit.get("sha256") if hit else None,
            "hashedBy": hit.get("hashedBy") if hit else None,
            "read": hit.get("read") if hit else None,
            "hashedAt": hit.get("hashedAt") if hit else None}

def workbench_root():
    """This computer's frame folders' common parent (the Mac's workbench)."""
    try:
        return os.path.commonpath([DEST_DIR, SEESTAR_DEST_S30, SEESTAR_DEST_S50,
                                   SEESTAR_DEST_S30_ORIG, SEESTAR_DEST_S50PRO])
    except ValueError:
        return os.path.dirname(SEESTAR_DEST_S50PRO)

def _is_archive_root(root):
    try:
        return os.path.normcase(os.path.realpath(root)) == \
            os.path.normcase(os.path.realpath(ARCHIVE_MOUNT))
    except OSError:
        return False

def run_inventory(root=None, beat=None):
    """List every file under root with its size, time and what the path says
    about it (spec 7.1). On the PC, for the archive: a new generation file in
    _verify\\pc\\ each run, then inventory-E.status.json naming it, written
    last; the previous generation stays for a day. Elsewhere (the Mac's
    workbench): inventory-<short name>.jsonl in the state folder. Hashes come
    from this computer's hash cache, never from reading here."""
    archive = root is None and IS_WINDOWS or (root is not None and _is_archive_root(root))
    root = root or (ARCHIVE_MOUNT if archive else workbench_root())
    if archive:
        _pc_role("--inventory of the archive")
    elif slug_problem():
        error(f"Nothing done: {slug_problem()}.")
        sys.exit(2)
    if not os.path.isdir(root):
        warn(f"Nothing to list: {root} isn't there.")
        return {"ok": False, "why": "root missing"}
    beat = beat or (_Beat(root, "inventory") if archive else (lambda *a, **k: None))
    with _JobLock("inventory") as lock:
        if not lock.held:
            info("An inventory is already running on this computer; this one stops here.")
            return {"ok": False, "why": "busy"}
        beat(force=True)
        return _inventory(root, archive, beat)

def _inventory(root, archive, beat):
    t0 = time.time()
    ident = machine_identity()
    shipping = archive and ship_lock_live(root)
    generated = _utc_now()
    cache = load_hash_cache("E" if archive else "workbench")
    files = _walk_files(root, archive)
    beat(progress=f"listed {len(files)}")
    skipped = [rel for rel, st, _p in files if st is None]
    rows = [_inventory_row(rel, st, cache.get(_relkey(rel))) for rel, st, _p in files
            if st is not None]
    shipping = shipping or (archive and ship_lock_live(root))
    gen = generated.strftime("%Y%m%dT%H%M%SZ")
    if archive:
        folder = _pc_path(root)
        out = os.path.join(folder, f"inventory-E-{gen}.jsonl")
        while os.path.exists(out):                        # twice in one second
            time.sleep(1.0)
            generated = _utc_now()
            gen = generated.strftime("%Y%m%dT%H%M%SZ")
            out = os.path.join(folder, f"inventory-E-{gen}.jsonl")
        status_path = os.path.join(folder, "inventory-E.status.json")
    else:
        folder = STATE_DIR
        out = os.path.join(folder, f"inventory-{ident['slug']}.jsonl.tmp{os.getpid()}")
        status_path = os.path.join(folder, f"inventory-{ident['slug']}.status.json")
    _confine(out, "the inventory")
    os.makedirs(folder, exist_ok=True)
    h = hashlib.sha256()
    with open(out, "wb") as f:
        for r in rows:
            line = (json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8")
            h.update(line)
            f.write(line)
        f.flush()
        os.fsync(f.fileno())
    if not archive:
        final = os.path.join(folder, f"inventory-{ident['slug']}.jsonl")
        os.replace(out, final)
        out = final
    previous = _read_json_file(status_path)
    status = {"schema": "inventory-status/1", "generation": gen,
              "generatedAt": _utc_iso(generated), "rows": len(rows),
              "sha256OfJsonl": h.hexdigest(), "shipInProgress": bool(shipping),
              "durationS": round(time.time() - t0, 1), "skippedRows": len(skipped),
              "root": "E" if archive else "workbench", "file": os.path.basename(out),
              "machineId": ident["slug"], "version": VERSION}
    _write_json_file(status_path, status)
    if archive:
        if skipped:
            known = {(_relkey(r.get("relpath", "")), r.get("problem")) for r in _problem_rows(root)}
            _append_rows(_pc_path(root, "problems.jsonl"),
                         [_problem_row(rel, "unsafe name: not listed, never opened")
                          for rel in skipped
                          if (_relkey(rel), "unsafe name: not listed, never opened") not in known])
        _prune_generations(folder, gen, previous.get("generation"))
    success(f"Inventory: {len(rows)} file(s) under {root}"
            + (f"; {len(skipped)} with a name that can't be used were left out" if skipped else "")
            + (" (a ship was running: files newer than this list may be missing from it)"
               if shipping else ""))
    beat(force=True)
    return {"ok": True, "rows": len(rows), "generation": gen, "skipped": len(skipped),
            "shipInProgress": bool(shipping)}

def _prune_generations(folder, current, previous):
    """Keep this generation and, for a day, the one before it; older
    generation files are this program's own and are removed."""
    for fn in os.listdir(folder):
        m = re.match(r"^inventory-E-(\d{8}T\d{6}Z)\.jsonl$", fn)
        if not m or m.group(1) == current:
            continue
        if m.group(1) == previous:
            try:
                born = datetime.strptime(previous, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            except ValueError:
                born = None
            if born and (_utc_now() - born).total_seconds() < PC_KEEP_GENERATION_S:
                continue
        try:
            os.remove(os.path.join(folder, fn))
        except OSError:
            pass

# ── Hash cache (spec 7.1, P7) ────────────────────────────────────────────────

def _hash_cache_path():
    return os.path.join(STATE_DIR, "hash-cache.jsonl")

def load_hash_cache(label):
    """This computer's hash cache for one root ("E" or "workbench"): the last
    row per path wins."""
    out = {}
    for r in _read_jsonl_rows(_hash_cache_path()):
        if r.get("root") == label and isinstance(r.get("relpath"), str) and r.get("sha256"):
            out[_relkey(r["relpath"])] = r
    return out

def _local_stamp_utc(text):
    """A now_stamp() time ("2026-09-26T120000", this computer's clock) as UTC
    ISO 8601, or None."""
    try:
        return _utc_iso(datetime.strptime(str(text), "%Y-%m-%dT%H%M%S").astimezone(timezone.utc))
    except ValueError:
        return None

def _seed_hash_cache(root, cache):
    """The PC's cache starts from verified.jsonl where the file's size still
    matches, taking its current time (7.1). Those were read buffered by the
    old sweep (decision 9): the first full hash reads them again. A verified
    frame whose size has changed since is a problem (P7). Returns (rows,
    problems)."""
    rows, problems = [], []
    for r in _verified_rows(root):
        rel = safe_relpath(r.get("relpath"), root)
        if not rel or _relkey(rel) in cache or not r.get("sha256"):
            continue
        try:
            st = os.stat(os.path.join(root, *rel.split("/")))
        except OSError:
            continue
        if st.st_size != _int(r.get("size")):
            problems.append(_problem_row(r.get("relpath"), "changed since it was verified",
                                         r.get("sha256"), _int(r.get("size")),
                                         found={"size": st.st_size}))
            continue
        row = {"schema": "hash-row/1", "root": "E", "relpath": rel, "size": st.st_size,
               "mtimeNs": st.st_mtime_ns, "sha256": r["sha256"],
               "hashedBy": r.get("hashedBy") or "pc-sweep", "read": r.get("read") or "buffered",
               "hashedAt": _local_stamp_utc(r.get("verifiedAt")), "checkedAt": _utc_iso(),
               "source": "verified.jsonl"}
        cache[_relkey(rel)] = row
        rows.append(row)
    return rows, problems

def run_hash(root=None, max_minutes=None, rolling=False, beat=None):
    """Hash what isn't in this computer's hash cache yet, newest first (spec
    7.3). On the PC, for the archive: read unbuffered at low disk priority,
    pausing at a file while a sweep runs; a hashed file whose size or time
    has changed is a problem (P7), and `rolling` re-reads the 1/30th checked
    longest ago. Stops at a file after max_minutes; the next run carries on."""
    archive = root is None and IS_WINDOWS or (root is not None and _is_archive_root(root))
    root = root or (ARCHIVE_MOUNT if archive else workbench_root())
    if archive:
        _pc_role("--hash of the archive")
    elif slug_problem():
        error(f"Nothing done: {slug_problem()}.")
        sys.exit(2)
    if not os.path.isdir(root):
        warn(f"Nothing to hash: {root} isn't there.")
        return {"ok": False, "why": "root missing"}
    beat = beat or (_Beat(root, "hash") if archive else (lambda *a, **k: None))
    with _JobLock("hash") as lock:
        if not lock.held:
            info("Hashing is already running on this computer; this one stops here.")
            return {"ok": False, "why": "busy"}
        try:
            return _hash_run(root, archive, max_minutes, rolling, beat)
        finally:
            try:
                os.remove(_hash_progress_path())
            except OSError:
                pass

def _hash_run(root, archive, max_minutes, rolling, beat):
    background_io()
    t0 = time.time()
    label = "E" if archive else "workbench"
    ident = machine_identity()
    cache = load_hash_cache(label)
    new_rows, problems = _seed_hash_cache(root, cache) if archive else ([], [])
    files = [(rel, st, path) for rel, st, path in _walk_files(root, archive) if st is not None]
    present = {_relkey(rel) for rel, _st, _p in files}
    unbuffered_here = archive and IS_WINDOWS
    todo = []
    for rel, st, path in files:
        c = cache.get(_relkey(rel))
        if c is None:
            todo.append((0, -st.st_mtime_ns, rel, st, path, "new"))
        elif c.get("size") != st.st_size or c.get("mtimeNs") != st.st_mtime_ns:
            if archive:
                problems.append(_problem_row(
                    rel, "changed since it was hashed", c.get("sha256"), c.get("size"),
                    found={"size": st.st_size, "mtimeNs": st.st_mtime_ns}))
            todo.append((1, -st.st_mtime_ns, rel, st, path, "changed"))
        elif unbuffered_here and c.get("read") != "unbuffered":
            todo.append((2, -st.st_mtime_ns, rel, st, path, "re-read"))
    if rolling and archive:
        queued = {_relkey(t[2]) for t in todo}
        cached = sorted((c.get("checkedAt") or c.get("hashedAt") or "", k) for k, c in cache.items()
                        if k in present and k not in queued)
        share = math.ceil(len(cached) / PC_ROLLING_SHARE) if cached else 0
        by_key = {_relkey(rel): (rel, st, path) for rel, st, path in files}
        for _when, k in cached[:share]:
            rel, st, path = by_key[k]
            todo.append((3, 0, rel, st, path, "rolling"))
    todo.sort(key=lambda t: (t[0], t[1], t[2]))
    total_b = sum(t[3].st_size for t in todo)
    info(f"Hash: {len(todo)} file(s), {human_size(total_b)} under {root}")
    done_n = done_b = unreadable = 0
    stopped = False
    deadline = t0 + max_minutes * 60 if max_minutes is not None else None

    def progress():
        p = {"done": done_n, "total": len(todo), "bytesDone": done_b, "bytesTotal": total_b}
        try:
            _atomic_write_json(_hash_progress_path(), p)
        except OSError:
            pass
        return p

    for _prio, _neg, rel, st, p, why in todo:
        if deadline and time.time() > deadline:
            stopped = True
            break
        waited = time.time()
        while archive and job_running("sweep") and time.time() - waited < 2 * 3600:
            beat(progress="waiting for the sweep")
            time.sleep(5)
        beat(progress=progress())
        try:
            sha, size, read = hash_file_unbuffered(p)
            st2 = os.stat(p)
        except OSError:
            unreadable += 1                           # in use or a read error: next time
            continue
        if size != st2.st_size or st2.st_mtime_ns != st.st_mtime_ns:
            continue                                  # changing under us: next time
        old = cache.get(_relkey(rel))
        if archive and old and old.get("sha256") != sha and why in ("rolling", "re-read"):
            problems.append(_problem_row(rel, "content changed since it was hashed",
                                         old.get("sha256"), old.get("size"), found=sha))
        row = {"schema": "hash-row/1", "root": label, "relpath": rel, "size": size,
               "mtimeNs": st2.st_mtime_ns, "sha256": sha, "hashedBy": ident["slug"],
               "read": read, "hashedAt": _utc_iso(), "checkedAt": _utc_iso()}
        cache[_relkey(rel)] = row
        new_rows.append(row)
        done_n += 1
        done_b += size
        if len(new_rows) >= 200:
            _cache_append(new_rows)
            new_rows = []
    _cache_append(new_rows)
    if archive:
        known = {(_relkey(r.get("relpath", "")), r.get("problem"), r.get("sha256"))
                 for r in _problem_rows(root)}
        _append_rows(_pc_path(root, "problems.jsonl"),
                     [r for r in problems
                      if (_relkey(r["relpath"]), r["problem"], r.get("sha256")) not in known])
    _compact_hash_cache()
    left = len(todo) - done_n
    success(f"Hashed {done_n} file(s), {human_size(done_b)}"
            + (f"; {len(problems)} problem(s), see {_pc_path(root, 'problems.jsonl')}"
               if archive and problems else "")
            + (f"; {left} left for next time" if stopped and left else "")
            + (f"; {unreadable} couldn't be read just now (next time)" if unreadable else ""))
    beat(force=True)
    return {"ok": True, "hashed": done_n, "bytes": done_b, "left": left if stopped else 0,
            "problems": len(problems), "unreadable": unreadable}

def _cache_append(rows):
    if not rows:
        return
    path = _hash_cache_path()
    _confine(path, "the hash cache")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())

def _compact_hash_cache():
    """Keep the cache file near its live size: rewrite it with the last row
    per path once it holds more than twice that (this computer's own file)."""
    path = _hash_cache_path()
    rows = _read_jsonl_rows(path)
    live = {}
    for r in rows:
        live[(r.get("root"), _relkey(r.get("relpath", "")))] = r
    if len(rows) <= 2 * len(live) + 1000:
        return
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in live.values():
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

# ── Requests (spec 10.2) and the PC's scheduled work ─────────────────────────

def _request_dir(mount, folder="mac"):
    return _verify_path(mount, folder, "requests")

def _response_path(mount, rid):
    return _pc_path(mount, "responses", f"{rid}.json")

def _request_time(stamp):
    try:
        return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None

def _respond(mount, rid, kind, status, **fields):
    rec = {"schema": "response/1", "id": rid, "kind": kind, "status": status,
           "at": _utc_iso(), "machineId": machine_identity()["slug"], **fields}
    try:
        _write_json_file(_response_path(mount, rid), rec)
    except OSError as e:
        warn(f"Could not answer request {rid}: {e}")
    return rec

# ── Joining a moved-aside _verify back in (1.10.1) ───────────────────────────
# 31 Oct 2026: _verify was moved into a tidy-up folder by hand and the importer
# began an empty one. The old folder holds the history to that day, the live
# one everything since. --rejoin-verify FOLDER makes the live one whole again:
#   - a log that is only ever added to (shipped*.jsonl, verified.jsonl,
#     problems.jsonl, quarantine.jsonl) becomes the old rows, then the live rows;
#   - a file only the old folder has comes back under its own name;
#   - a file both have (a snapshot, a status, a receipt) stays as the live one;
#   - temporary files, locks and superseded inventory listings stay behind.
# The old folder is only ever read. Each joined log's live copy is kept in
# _verify\pc\rejoin-<stamp>\ with a manifest of what was done. A dry run
# unless --apply. On the PC only (the archive is its own disk), under the
# archive's ship lock and the PC's job locks, so neither computer's ship nor
# the sweep can add a row meanwhile. Joining the Mac's ship log here is the
# one time another computer writes it: the repair of a hand move, never
# routine (rule 6), and the Mac's own copy of it is kept beside the manifest.
_REJOIN_LOGS = ("verified.jsonl", "problems.jsonl", "quarantine.jsonl")

def _rejoin_is_log(name):
    n = name.lower()
    return (n.startswith("shipped") and n.endswith(".jsonl")) or n in _REJOIN_LOGS

def _rejoin_skip(rel):
    """Why a file in the old folder is left behind, or None."""
    parts = rel.replace("\\", "/").split("/")
    name = parts[-1].lower()
    if parts[0].lower() == "lock" or name == "ship.lock":
        return "a lock"
    if name.endswith(".tmp") or name.endswith(".partial"):
        return "an unfinished temporary file"
    if name.startswith("inventory-") and name.endswith(".jsonl"):
        return "an old inventory listing (the PC makes a new one each night)"
    if any(x.lower().startswith("rejoin-") for x in parts[:-1]):
        return "an earlier join's own keepsake"
    return None

def _is_link(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda _p: False)(path)

def _long_root(path):
    """A folder to walk whatever the depth below it: on Windows the \\\\?\\
    form, so a name past 260 characters is listed and opened, never skipped
    in silence."""
    p = os.path.abspath(path)
    if not IS_WINDOWS or p.startswith("\\\\?\\"):
        return p
    return ("\\\\?\\UNC\\" + p[2:]) if p.startswith("\\\\") else ("\\\\?\\" + p)

def _file_starts_with(big, small):
    """Does `big` begin with exactly the bytes of `small`?"""
    if os.path.getsize(big) < os.path.getsize(small):
        return False
    with open(big, "rb") as a, open(small, "rb") as b:
        while True:
            want = b.read(1 << 20)
            if not want:
                return True
            if a.read(len(want)) != want:
                return False

def _count_rows(path):
    n = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            n += chunk.count(b"\n")
    return n

def _copy_new(src, dst):
    """Copy src to dst, which must not exist (never over anything); flushed to
    the disk, the source's date kept. Returns the bytes written."""
    n = 0
    with open(src, "rb") as f, open(dst, "xb") as out:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            out.write(chunk)
            n += len(chunk)
        out.flush()
        os.fsync(out.fileno())
    try:
        st = os.stat(src)
        os.utime(dst, (st.st_atime, st.st_mtime))
    except OSError:
        pass
    return n

def rejoin_plan(old, live):
    """What joining `old` into `live` would do, reading only:
    {"join": [(rel, old bytes, live bytes)], "joined": [rel], "bring": [(rel, bytes)],
     "keep": [rel], "skip": [(rel, why)], "unread": [why]}."""
    plan = {"join": [], "joined": [], "bring": [], "keep": [], "skip": [], "unread": []}
    for root, dirs, files in os.walk(old, onerror=lambda e: plan["unread"].append(str(e))):
        for d in list(dirs):
            if _is_link(os.path.join(root, d)):
                dirs.remove(d)
                plan["skip"].append((os.path.relpath(os.path.join(root, d), old), "a link"))
        dirs.sort()
        for fn in sorted(files):
            src = os.path.join(root, fn)
            rel = os.path.relpath(src, old)
            if _is_link(src) or not os.path.isfile(src):
                plan["skip"].append((rel, "a link"))
                continue
            why = _rejoin_skip(rel)
            if why:
                plan["skip"].append((rel, why))
                continue
            dst = os.path.join(live, rel)
            try:
                size = os.path.getsize(src)
                if not os.path.lexists(dst):
                    plan["bring"].append((rel, size))
                elif not _rejoin_is_log(fn):
                    plan["keep"].append(rel)
                elif size == 0:
                    plan["skip"].append((rel, "empty"))
                elif _file_starts_with(dst, src):
                    plan["joined"].append(rel)
                else:
                    plan["join"].append((rel, size, os.path.getsize(dst)))
            except OSError as e:
                plan["unread"].append(f"{rel}: {e}")
    return plan

def _rejoin_say(plan, old, live):
    info(f"Joining the records in  {old}")
    info(f"into the live records at {live}")
    for rel, osz, lsz in plan["join"]:
        log(f"  join   {rel}: {_count_rows(os.path.join(old, rel)):,} old rows ({human_size(osz)}), "
            f"then the {_count_rows(os.path.join(live, rel)):,} live rows ({human_size(lsz)})")
    for rel in plan["joined"]:
        log(f"  done   {rel}: the live log already begins with the old rows")
    bring = plan["bring"]
    if bring:
        log(f"  bring back {len(bring)} file(s), {human_size(sum(b for _r, b in bring))}, "
            f"that only the old folder has:")
        for rel, b in bring[:12]:
            log(f"           {rel}  ({human_size(b)})")
        if len(bring) > 12:
            log(f"           ... and {len(bring) - 12} more")
    if plan["keep"]:
        log(f"  keep   {len(plan['keep'])} file(s) as they are now (both folders have them; the live one is newer)")
    whys = {}
    for _rel, why in plan["skip"]:
        whys[why] = whys.get(why, 0) + 1
    for why, n in sorted(whys.items()):
        log(f"  leave  {n} file(s) behind: {why}")
    for why in plan["unread"][:5]:
        warn(f"could not be read: {why}")

def run_rejoin_verify(old, apply=False, mount=None):
    """--rejoin-verify FOLDER [--apply]: see the note above. True when there
    was nothing to do, the dry run finished, or everything was done."""
    mount = mount or ARCHIVE_MOUNT
    _pc_role("--rejoin-verify")
    old_shown = os.path.abspath(os.path.expanduser(old))
    live_shown = _verify_path(mount)
    _confine(old_shown, "--rejoin-verify")
    if not os.path.isdir(old_shown):
        error(f"That folder isn't there: {old_shown}")
        return False
    if not os.path.isdir(live_shown):
        error(f"There is no _verify at {live_shown} to join into. With none there, the old folder "
              f"can simply be moved back to that place, whole.")
        return False
    ro = os.path.normcase(os.path.realpath(old_shown)) + os.sep
    rl = os.path.normcase(os.path.realpath(live_shown)) + os.sep
    if ro.startswith(rl) or rl.startswith(ro):
        error("That is the live _verify itself, or a folder inside it, or one that holds it. "
              "Give the folder that was moved aside.")
        return False
    try:
        names = os.listdir(old_shown)
    except OSError as e:
        error(f"That folder can't be read: {e}")
        return False
    if not (any(os.path.isdir(os.path.join(old_shown, n)) for n in ("mac", "pc"))
            or any(_rejoin_is_log(n) for n in names)):
        error(f"That doesn't look like a _verify folder (no mac or pc folder and no ship log in it): {old_shown}")
        return False
    old, live = _long_root(old_shown), _long_root(live_shown)
    plan = rejoin_plan(old, live)
    _rejoin_say(plan, old_shown, live_shown)
    if plan["unread"]:
        error("Part of the old folder could not be read, so nothing was changed.")
        return False
    if not plan["join"] and not plan["bring"]:
        success("Nothing to do: the live records already hold everything the old folder has.")
        return True
    if not apply:
        info("[dry-run] Nothing changed. Run it again with --apply to do it. The old folder is only ever read.")
        return True
    lock = _archive_ship_lock(mount, op="rejoin")
    if lock is None:
        warn("A ship is running, or its lock is held, so nothing was changed. Try again when it has finished.")
        return False
    try:
        with _JobLock("sweep") as j1, _JobLock("inventory") as j2, _JobLock("hash") as j3:
            if not (j1.held and j2.held and j3.held):
                warn("The PC's sweep, inventory or hash is running, so nothing was changed. "
                     "Try again when it has finished.")
                return False
            plan = rejoin_plan(old, live)          # again, now that nothing else can add a row
            if plan["unread"]:
                error("Part of the old folder could not be read, so nothing was changed.")
                return False
            return _rejoin_apply(old, live, old_shown, live_shown, mount, plan)
    finally:
        lock.release()

def _rejoin_apply(old, live, old_shown, live_shown, mount, plan):
    keep_shown = _pc_path(mount, f"rejoin-{now_stamp()}")
    _confine(keep_shown, "the join's keepsake")
    _confine(live_shown, "the live _verify")
    keep = _long_root(keep_shown)
    os.makedirs(keep, exist_ok=True)
    done = {"schema": "rejoin/1", "at": _utc_iso(), "version": VERSION, "by": machine_identity()["label"],
            "old": old_shown, "live": live_shown, "joined": [], "brought": [], "failed": [],
            "kept": len(plan["keep"]), "left": len(plan["skip"])}
    for rel, osz, _lsz in plan["join"]:
        src, dst, aside = os.path.join(old, rel), os.path.join(live, rel), os.path.join(keep, rel)
        tmp = f"{dst}.rejoin.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(aside), exist_ok=True)
            lsz = _copy_new(dst, aside)             # the live log as it stood, kept
            with open(tmp, "xb") as out:
                last = b"\n"
                with open(src, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        out.write(chunk)
                        last = chunk[-1:]
                gap = 0 if last == b"\n" else out.write(b"\n")
                with open(aside, "rb") as f:        # from the kept copy: exactly what was set aside
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if os.path.getsize(dst) != lsz:
                raise OSError("the live log changed while it was being joined")
            if os.path.getsize(tmp) != osz + gap + lsz:
                raise OSError("the joined log is not the size of its two halves")
            for attempt in range(40):               # a reader holding the log open blocks the swap for a moment
                try:
                    os.replace(tmp, dst)
                    break
                except OSError as e:
                    if attempt == 39 or not (isinstance(e, PermissionError) or e.errno in (errno.EBUSY, errno.EACCES)):
                        raise
                    time.sleep(0.25)
            done["joined"].append({"file": rel, "oldBytes": osz, "liveBytes": lsz, "bytes": osz + gap + lsz,
                                   "rows": _count_rows(dst)})
            success(f"Joined {rel}: {_count_rows(dst):,} rows now")
        except OSError as e:
            done["failed"].append({"file": rel, "why": str(e)})
            warn(f"{rel} was not joined ({e}); it is as it was.")
            try:
                os.remove(tmp)
            except OSError:
                pass
    for rel, size in plan["bring"]:
        src, dst = os.path.join(old, rel), os.path.join(live, rel)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if _copy_new(src, dst) != size:
                raise OSError("the copy is not the size of the original")
            done["brought"].append(rel)
        except FileExistsError:
            pass                                    # it appeared meanwhile: the live one stays
        except OSError as e:
            done["failed"].append({"file": rel, "why": str(e)})
            warn(f"{rel} was not brought back ({e}).")
    try:
        _atomic_write_json(os.path.join(keep, "manifest.json"), done)
    except OSError as e:
        warn(f"The manifest could not be written ({e}).")
    ensure_verify_note(mount)
    archive_watch(mount)                            # remember the logs at their new size
    print()
    (success if not done["failed"] else warn)(
        f"Joined {len(done['joined'])} log(s), brought back {len(done['brought'])} file(s), "
        f"left {done['kept']} as they are" + (f"; {len(done['failed'])} could not be done (see above)"
                                              if done["failed"] else "") + ".")
    info(f"What was done, and each joined log as it stood before: {keep_shown}")
    info(f"The old folder was only read and is unchanged: {old_shown}. When you are happy it can go; "
         f"that is yours to delete.")
    info("What follows by itself: the next sweep checks against the whole history, and the Mac's next "
         "ship marks the frames the PC had already checked.")
    return not done["failed"]


def run_pc_tick(mount=None):
    """Every five minutes on the PC ("Astro sync requests"): the heartbeat,
    then any sweep or inventory the Mac asked for. Idle, it reads one folder
    and writes only the heartbeat. Same-kind requests share one run, and each
    gets its own answer; the PC never moves or deletes a request."""
    mount = mount or ARCHIVE_MOUNT
    _pc_role("--pc-tick")
    if not os.path.isdir(mount):
        return {"ok": False, "why": "archive missing"}
    write_heartbeat(mount)
    ensure_verify_note(mount)          # 1.10.1: what _verify is, said in the folder itself
    archive_watch(mount)               # ...and an alarm within five minutes of it losing its history
    want = {}
    try:
        names = sorted(os.listdir(_request_dir(mount)))
    except OSError:
        names = []
    for fn in names:
        m = REQUEST_RE.match(fn)
        if not m:
            continue
        rid, kind = fn[:-len(".json")], m.group(1)
        if _read_json_file(_response_path(mount, rid)).get("status") in RESPONSE_FINAL:
            continue
        path = os.path.join(_request_dir(mount), fn)
        made = _request_time(m.group(2))
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_size > REQUEST_MAX_BYTES[kind]:
            _respond(mount, rid, kind, "rejected", why="not a request file, or too big")
            continue
        try:
            with open(path, encoding="utf-8") as f:
                body = json.load(f)
        except (OSError, ValueError):
            _respond(mount, rid, kind, "rejected", why="not readable JSON")
            continue
        if not isinstance(body, dict):
            _respond(mount, rid, kind, "rejected", why="not a JSON object")
            continue
        if made is None or (_utc_now() - made).total_seconds() > PC_REQUEST_EXPIRE_S:
            _respond(mount, rid, kind, "expired", why="older than a day")
            continue
        if kind not in REQUEST_KINDS_HANDLED:
            _respond(mount, rid, kind, "rejected",
                     why=f"{kind} requests are handled from a later version")
            continue
        want.setdefault(kind, []).append(rid)
    results = {}
    for kind in REQUEST_KINDS_HANDLED:
        rids = want.get(kind)
        if not rids:
            continue
        if job_running(kind):
            for rid in rids:
                _respond(mount, rid, kind, "queued", why=f"a {kind} is running; next time")
            continue
        began = _utc_iso()
        for rid in rids:
            _respond(mount, rid, kind, "started", startedAt=began)
        try:
            res = run_sweep(mount) if kind == "sweep" else run_inventory(mount)
        except Exception as e:
            res = {"ok": False, "why": f"{type(e).__name__}: {e}"}
        if not res.get("ok") and res.get("why") == "busy":
            final, extra = "queued", {"why": f"a {kind} is running; next time"}
        elif kind == "sweep" and res.get("waitingSoon"):
            # copies wait only for time or for a ship that is running: go
            # again at the next tick, so they're set aside within minutes
            final, extra = "queued", {"result": res, "why": "unfinished copies are still "
                                      "too new to set aside; next time"}
        else:
            final = "done" if res.get("ok") else "failed"
            extra = {"result": res}
        for rid in rids:
            _respond(mount, rid, kind, final, startedAt=began, finishedAt=_utc_iso(), **extra)
        results[kind] = res
    write_heartbeat(mount)
    return {"ok": True, "handled": {k: len(v) for k, v in want.items()}, "results": results}

def run_pc_nightly(mount=None, max_minutes=None):
    """The PC's nightly work, and at logon (spec 7.1, 7.3): sweep, then the
    inventory, then hash new files (and the P7 rolling re-read), then the
    inventory again when hashing found anything, so its rows carry the hashes."""
    mount = mount or ARCHIVE_MOUNT
    _pc_role("--pc-nightly")
    if not os.path.isdir(mount):
        warn(f"The archive isn't there: {mount}. Nothing done.")
        return {"ok": False}
    minutes = max_minutes if max_minutes is not None else \
        (_int(os.environ.get("ASTRO_PC_HASH_MINUTES") or _CONFIG.get("ASTRO_PC_HASH_MINUTES"))
         or PC_HASH_MINUTES)
    out, status = {}, {"schema": "nightly-status/1", "startedAt": _utc_iso(), "steps": {}}

    def step(name, fn):
        """One job on its own: a crash in the sweep must not cost the night its
        inventory, its list or its heartbeat; the status file says which failed."""
        global _WARN_TAP
        t0 = time.time()
        said = _WARN_TAP = []              # 1.10.1: a failed step's own words go in the status file
        try:
            r = fn()
            out[name] = r
            ok = bool(r.get("ok", True)) if isinstance(r, dict) else bool(r)
            status["steps"][name] = {"ok": ok, "seconds": round(time.time() - t0)}
            if isinstance(r, dict) and r.get("why"):
                status["steps"][name]["why"] = r["why"]
            elif not ok and said:
                status["steps"][name]["why"] = said[-1][:300]
        except Exception as e:
            warn(f"The nightly's {name} failed: {e}")
            out[name] = {"ok": False, "error": str(e)}
            status["steps"][name] = {"ok": False, "seconds": round(time.time() - t0),
                                     "error": f"{type(e).__name__}: {e}"[:300]}
        finally:
            _WARN_TAP = None
        return out[name]

    ensure_verify_note(mount)
    archive_watch(mount)
    step("sweep", lambda: run_sweep(mount))
    step("inventory", lambda: run_inventory(mount))
    # The project layer (1.7): the list is rebuilt from the fresh inventory
    # NOW, before the hours of hashing, so the Desk's To-process list is never
    # older than last night even when the night runs long. Reads the ledger
    # and the Mac's snapshot, writes projects.json and observatory.json.
    step("projects", lambda: bool(run_projects(State())))
    # ...and published in this PC's own _verify folder, so the Mac's panel can
    # show the complete list (only the PC sees the masters and the finals)
    step("publish", lambda: publish_projects(mount) > 0)
    step("hash", lambda: run_hash(mount, max_minutes=minutes, rolling=True))
    if isinstance(out.get("hash"), dict) and out["hash"].get("hashed"):
        step("inventory2", lambda: run_inventory(mount))
        step("projects2", lambda: bool(run_projects(State())))
        step("publish2", lambda: publish_projects(mount) > 0)
    pj = load_projects() or {}
    status["projectsGeneratedAt"] = pj.get("generated_at")
    snaps = (pj.get("sources") or {}).get("snapshots") or []
    status["snapshotAgeHours"] = snaps[0].get("age_hours") if snaps else None
    status["finishedAt"] = _utc_iso()
    status["ok"] = all(v.get("ok") for v in status["steps"].values())
    # 1.10.1: how many runs in a row have failed, and the alarm that says so
    prev = _read_json_file(_pc_path(mount, "nightly-status.json"))
    status["failedRuns"] = 0 if status["ok"] else \
        (prev.get("failedRuns") if isinstance(prev.get("failedRuns"), int) and not prev.get("ok", True) else 0) + 1
    try:
        nightly_alarm(status)
    except Exception as e:                 # an alarm that can't be raised must not cost the night its status file
        warn(f"The nightly's alarm could not be raised: {e}")
    try:
        _write_json_file(_pc_path(mount, "nightly-status.json"), status)
    except OSError as e:
        warn(f"nightly-status.json could not be written: {e}")
    write_heartbeat(mount)
    return {"ok": status["ok"], **out}

def own_requests(mount=None):
    """This computer's requests on the archive, with the PC's answers."""
    mount = mount or ARCHIVE_MOUNT
    slug = machine_identity()["slug"]
    out = []
    try:
        names = sorted(os.listdir(_request_dir(mount, SHIP_FOLDER)))
    except OSError:
        return out
    for fn in names:
        m = REQUEST_RE.match(fn)
        if m and m.group(3) == slug:
            rid = fn[:-len(".json")]
            out.append({"id": rid, "kind": m.group(1),
                        "path": os.path.join(_request_dir(mount, SHIP_FOLDER), fn),
                        "response": _read_json_file(_response_path(mount, rid))})
    return out

def file_request(kind, mount=None, quiet=False):
    """Ask the PC for a sweep or an inventory (spec 10.2): a small file in
    _verify\\mac\\requests\\ named <kind>-<UTC time>-<short name>-<nonce>.json.
    Requests the PC has finished answering are tidied away first, and a
    request of the same kind still waiting is reused. Returns its id, or
    None when it couldn't be filed."""
    mount = mount or ARCHIVE_MOUNT
    bad = slug_problem()
    if bad:
        if not quiet:
            error(f"Nothing filed: {bad}.")
        return None
    if SHIP_FOLDER == "pc":
        if not quiet:
            error("The PC doesn't send itself requests: run --sweep or --inventory on it.")
        return None
    reqdir = _request_dir(mount, SHIP_FOLDER)
    _confine(reqdir, "a request")
    for r in own_requests(mount):
        if r["response"].get("status") in RESPONSE_FINAL:
            try:
                os.remove(r["path"])
            except OSError:
                pass
        elif r["kind"] == kind:
            if not quiet:
                info(f"A {kind} request is already waiting for the PC: {r['id']}")
            return r["id"]
    rid = f"{kind}-{_utc_now().strftime('%Y%m%dT%H%M%SZ')}-{machine_identity()['slug']}-" \
          f"{secrets.token_hex(4)}"
    try:
        os.makedirs(reqdir, exist_ok=True)
        fd = os.open(os.path.join(reqdir, rid + ".json"), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"schema": "request/1", "id": rid, "kind": kind,
                       "machineId": machine_identity()["slug"], "createdAt": _utc_iso()}, f)
    except OSError as e:
        if not quiet:
            warn(f"Could not file the request: {_os_reason(e)}")
        return None
    if not quiet:
        success(f"Asked the PC for {'an' if kind[0] in 'aeiou' else 'a'} {kind}: {rid}. "
                f"An awake PC picks it up within five minutes.")
    return rid

def run_request(kind):
    if kind not in REQUEST_KINDS_HANDLED:
        error(f"--request takes one of: {', '.join(REQUEST_KINDS_HANDLED)}.")
        sys.exit(2)
    ok, why = _ship_mount(ARCHIVE_MOUNT)
    if not ok:
        error(f"Archive not reachable at {ARCHIVE_MOUNT} ({ARCHIVE_LABEL}): {why}. Nothing filed.")
        sys.exit(1)
    rid = file_request(kind)
    sys.exit(0 if rid else 1)

# ── The share's rights, tried from the Mac (decision D7) ─────────────────────

RIGHTS_CHECK_DIR = "_rights-check"

def run_check_share_rights(mount=None):
    """Try, from this computer, each thing the share user may and may not do
    under D7, on the test folder the PC's set-archive-rights.ps1 -Scratch
    made (_rights-check, laid out like the archive). It never touches a frame.
    Allowed: create a new file and write it, set its time, make a folder;
    write, and delete, in _verify\\mac and _verify\\lock. Refused: delete or
    rename anything in the tree, create or write in _verify itself or in
    _verify\\pc. Returns True when every answer is the right one."""
    mount = mount or ARCHIVE_MOUNT
    ok, why = _ship_mount(mount)
    base = os.path.join(mount, RIGHTS_CHECK_DIR)
    if not os.path.isdir(base):
        error(f"No rights-check folder at {base}"
              + ("" if ok else f" ({why})")
              + ". On the PC, run pc\\set-archive-rights.ps1 -Scratch first.")
        return False
    _confine(base, "the rights check")
    tag = f"{machine_identity()['slug']}-{_utc_now().strftime('%Y%m%dT%H%M%SZ')}-" \
          f"{secrets.token_hex(2)}"
    tree, v = os.path.join(base, "tree"), os.path.join(base, "_verify")
    results = []

    def attempt(label, want_ok, fn):
        try:
            fn()
            got_ok, detail = True, ""
        except FileNotFoundError:
            got_ok, detail = None, "couldn't try: the file wasn't there"
        except OSError as e:
            got_ok, detail = False, _os_reason(e) if not isinstance(e, FileExistsError) \
                else "that name is taken"
        results.append((label, want_ok, got_ok, detail))
        if got_ok is None:
            note = f"  ({detail})"
        elif got_ok == want_ok:
            note = ""
        else:
            note = f"  (should work, but: {detail})" if want_ok else "  (should be refused, but worked)"
        print(("  PASS  " if got_ok == want_ok else "  FAIL  ") + label + note)
        return got_ok

    def rename_away(path, other):
        """A rename that should be refused; if it isn't, it is put back, so the
        next try still finds the file under its own name."""
        os.rename(path, other)
        try:
            os.rename(other, path)
        except OSError:
            pass

    def create(path, data=b"rights check\n"):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    def append(path):
        with open(path, "ab") as f:
            f.write(b"\n")

    def read(path):
        with open(path, "rb") as f:
            f.read(1)

    new = os.path.join(tree, f"rights-{tag}.fit")
    newdir = os.path.join(tree, f"Day {tag}")
    canary = os.path.join(tree, "canary.fit")
    print(f"▸ Rights check in {base}")
    made = attempt("the archive tree: create a new file under its final name", True,
                   lambda: create(new, os.urandom(64 * 1024)))
    if made:
        attempt("...read it back", True, lambda: read(new))
        attempt("...set its date", True, lambda: os.utime(new, (time.time() - 86400,) * 2))
        attempt("...rename it", False, lambda: rename_away(new, new + ".renamed"))
        attempt("...delete it", False, lambda: os.remove(new))
    if attempt("the archive tree: make a new folder (a Day)", True, lambda: os.mkdir(newdir)):
        attempt("...rename that folder", False, lambda: rename_away(newdir, newdir + " renamed"))
        attempt("...remove that folder", False, lambda: os.rmdir(newdir))
    if os.path.exists(canary):
        attempt("the PC's file in the tree: read it", True, lambda: read(canary))
        attempt("...create a file with its name", False, lambda: create(canary))
        attempt("...rename it", False, lambda: rename_away(canary, canary + ".renamed"))
        attempt("...delete it", False, lambda: os.remove(canary))
    attempt("_verify itself: create a file", False,
            lambda: create(os.path.join(v, f"rights-{tag}.txt")))
    if os.path.exists(os.path.join(v, "canary.jsonl")):
        attempt("_verify itself: add to the PC's log there", False,
                lambda: append(os.path.join(v, "canary.jsonl")))
    for sub in ("mac", "lock"):
        p = os.path.join(v, sub, f"rights-{tag}.txt")
        if attempt(f"_verify\\{sub}: create a file", True, lambda p=p: create(p)):
            attempt("...add to it", True, lambda p=p: append(p))
            attempt("...delete it", True, lambda p=p: os.remove(p))
    pcdir = os.path.join(v, "pc")
    attempt("_verify\\pc: create a file", False,
            lambda: create(os.path.join(pcdir, f"rights-{tag}.txt")))
    if os.path.exists(os.path.join(pcdir, "canary.json")):
        attempt("_verify\\pc: read the PC's file", True,
                lambda: read(os.path.join(pcdir, "canary.json")))
        attempt("...add to it", False, lambda: append(os.path.join(pcdir, "canary.json")))
        attempt("...delete it", False, lambda: os.remove(os.path.join(pcdir, "canary.json")))
    wrong = [r for r in results if r[1] != r[2]]
    if not wrong:
        success("The share's rights are what D7 needs: this computer can add frames and "
                "write its own logs, and can't delete or rename anything on the archive.")
        info(f"The test files it made stay in {tree} (the share can't delete them, which is "
             f"the point). Delete {base} on the PC when you're done.")
        return True
    first = results[0]
    if first[1] and not first[2]:
        error("This computer can't create a file on the share under these rights, so the "
              "ship can't work with them. Leave the archive's rights as they are and tell "
              "Claude what the line above says.")
    else:
        error(f"{len(wrong)} answer(s) were wrong (marked FAIL above). Don't apply these "
              f"rights to the archive yet.")
    return False


_EXPOSURE_TOKEN = re.compile(r"_(\d+(?:\.\d+)?)s_")

def _seestar_sub_seconds(path):
    """Exposure of one Seestar sub: from the filename when the camera writes
    it there (S50 Pro: ..._30.0s_...), else the FITS header."""
    m = _EXPOSURE_TOKEN.search(os.path.basename(path))
    if m:
        return float(m.group(1))
    exp, _n = _sub_meta(path)
    return exp

def describe_seestar_files(paths):
    """Plain-words summary of what a set of camera files actually IS, so
    '1 frame · 47 MB' can never hide 458 subs of integration behind it.
    Returns dict(subs, stacks, best_n, previews, other, seconds, label)."""
    subs = [p for p in paths if p.lower().endswith((".fit", ".fits"))
            and _stack_n(os.path.basename(p)) is None]
    stacks = [p for p in paths if p.lower().endswith((".fit", ".fits"))
              and _stack_n(os.path.basename(p)) is not None]
    jpgs = [p for p in paths if p.lower().endswith((".jpg", ".jpeg"))]
    stems = {}
    for p in jpgs:
        d = os.path.dirname(p)
        if d not in stems:
            try:
                stems[d] = {os.path.splitext(n)[0] for n in os.listdir(d)
                            if n.lower().endswith((".fit", ".fits"))}
            except OSError:
                stems[d] = set()
    previews = [p for p in jpgs
                if os.path.splitext(os.path.basename(p))[0] in stems[os.path.dirname(p)]]
    lone = [p for p in jpgs if p not in set(previews)]
    listed = set(subs) | set(stacks) | set(jpgs)
    other = [p for p in paths if p not in listed]
    secs = None
    if subs:
        # Sum per-file exposures where the filename carries one (a night can
        # mix 10 s and 30 s subs); files without the token are costed from ONE
        # header read, not hundreds over USB on every panel scan.
        tokened = [float(m.group(1)) for m in
                   (_EXPOSURE_TOKEN.search(os.path.basename(p)) for p in subs) if m]
        rest = [p for p in subs if not _EXPOSURE_TOKEN.search(os.path.basename(p))]
        total = sum(tokened)
        if rest:
            per = _seestar_sub_seconds(rest[0])
            total = total + per * len(rest) if per else (total or None)
        secs = total or None
    best_n = max((_stack_n(os.path.basename(p)) for p in stacks), default=None)
    bits = []
    if subs:
        bits.append(f"{len(subs)} sub{'s' if len(subs) != 1 else ''}"
                    + (f" ({integration_label(secs)})" if secs else ""))
    if stacks:
        bits.append(f"{len(stacks)} stack{'s' if len(stacks) != 1 else ''}"
                    + (f" of up to {best_n} subs" if best_n else ""))
    if previews:
        bits.append(f"{len(previews)} JPEG preview{'s' if len(previews) != 1 else ''}")
    if lone:
        bits.append(f"{len(lone)} JPEG{'s' if len(lone) != 1 else ''} with no FIT "
                    f"(the only copy)")
    if other:
        bits.append(f"{len(other)} other file{'s' if len(other) != 1 else ''}")
    return {"subs": len(subs), "stacks": len(stacks), "best_n": best_n,
            "previews": len(previews), "lone_jpegs": len(lone), "other": len(other),
            "seconds": secs,
            "label": " · ".join(bits) or "no files"}

def integration_label(seconds):
    if not seconds:
        return ""
    if seconds < 3570:          # 59.5 min and up reads as hours, never "60 min"
        m = seconds / 60.0
        return f"{m:.0f} min integration" if m >= 10 else f"{m:.1f} min integration"
    return f"{seconds / 3600.0:.1f} h integration"

def seestar_groups(state, s):
    """Everything on a scanned Seestar that can be cleared or discarded as a
    unit, named by its camera folder: DSO targets (the _sub folder plus its
    project folder), mosaic panel sets, and mode folders (Lunar_photo, …).
    `exempt` says whether the SAFE rule's continued-stack exemption applies
    (DSO only — Milky Way, panels and modes keep every file)."""
    out = []
    for t in s["targets"]:
        out.append({"id": t["sub_name"], "name": t["name"], "kind": "target",
                    "display": seestar_display(state, t["project_name"], ask=False),
                    "dirs": [d for d in (t.get("sub_dir"), t.get("project_dir")) if d],
                    "exempt": not t.get("is_mw"), "is_mw": bool(t.get("is_mw")),
                    "skipped": bool(t.get("skipped"))})
    for p in s["panel_sets"]:
        out.append({"id": p["pt_name"], "name": p["mosaic_name"].split("_mosaic")[0],
                    "kind": "panels",
                    "display": seestar_display(state, p["mosaic_name"], ask=False) + " (panels)",
                    "dirs": [p["pt_dir"]], "exempt": False, "is_mw": False,
                    "skipped": False})
    for nd in s["non_dso"]:
        out.append({"id": nd["src_name"], "name": nd["dest_name"], "kind": "mode",
                    "display": f"{nd['dest_name']} — {nd['src_name'].replace('_', ' ')}",
                    "dirs": [nd["src"]], "exempt": False, "is_mw": False,
                    "skipped": False})
    return out


def run_clear(state, group_id):
    """The SAFE clear for one thing on the camera, on demand — the panel's
    "clear…" action (1.4.3; until now the offer only appeared at the end of an
    import, so a declined one could not be reached again from the panel).
    Same every-file gate, same default-No card, same second check at delete
    time. Returns 'cleared' / 'kept' / 'refused'."""
    svol = seestar_volume()
    if not svol:
        error("No Seestar connected. (The ASIAir is never cleared by this tool.)")
        return "refused"
    if not state.has_ledger():
        error("No import ledger yet — nothing can be proven backed up.")
        return "refused"
    try:
        s = scan_seestar(state)
    except RuntimeError as e:
        error(f"Seestar NOT scanned: {e}")
        return "refused"
    if s.get("extra_volumes"):
        error("More than one Seestar is mounted — clear one camera at a time.")
        return "refused"
    state.seestar_seen(s)
    g = next((x for x in seestar_groups(state, s)
              if x["id"].lower() == group_id.strip().lower()), None)
    if not g:
        error(f"Nothing called '{group_id}' on the camera.")
        return "refused"
    n = seestar_safe_cleanup(state, s, [(g["display"], g["dirs"], g["exempt"])])
    state.save_ledger()
    state.publish_mirror()
    return "cleared" if n else "kept"


def run_discard(state, target_name, night=None, reason="", dry_run=False):
    """Delete a Seestar target (or one night of it) from the CAMERA without
    importing it — for the three-frames-before-cloud nights. The one path in
    this tool that destroys frames with no backup, so: Seestar only (the
    ASIAir is the backup of record and is never deleted from), only ever the
    files that are NOT backed up (already-backed-up files are a SAFE cleanup,
    not a discard), typed confirmation, and every file is hashed and recorded in the
    ledger's separate `discarded` register BEFORE it is deleted. Nothing in
    that register ever counts as backed up. When EVERYTHING selected is
    already proven, it hands over to the ordinary SAFE cleanup instead (the
    only other way to reach it is the end of an import). Returns 'done' /
    'cancelled' / 'dry-run' / 'refused' / 'partial' (some files could not be
    removed and are still on the camera) / 'safe' (handed to the SAFE clear,
    declined) / 'cleared' (handed to the SAFE clear, which cleared it). A mix
    of backed-up and never-backed-up files offers only the never-backed-up
    ones (1.4.3)."""
    if not seestar_volume():
        if os.path.isdir(ASIAIR_VOLUME):
            error("Discard is Seestar-only. The ASIAir is the backup of record; "
                  "this tool never deletes from it.")
        else:
            error("No Seestar connected — discard deletes from the camera, so the "
                  "camera has to be plugged in.")
        return "refused"
    if not state.has_ledger():
        # The ledger is what remembers a discard; creating one here would also
        # silently skip the first-run baseline offer. Refuse instead.
        error("No import ledger yet — run your first import (or --baseline) before "
              "discarding. The ledger is what remembers what you binned.")
        return "refused"
    try:
        s = scan_seestar(state)
    except RuntimeError as e:
        error(f"Seestar NOT scanned: {e}")
        return "refused"
    vol = s["volume"]
    _confine(vol, "--discard")
    if not dry_run:
        state.seestar_seen(s)   # settle old records first (crash mid-discard, H5)
    if s.get("extra_volumes"):
        # Two Seestars mounted: the scan above read ONE of them. Deleting
        # unbacked-up frames is not the moment to be unsure which camera.
        error("More than one Seestar is mounted (" + ", ".join(
              [vol] + list(s["extra_volumes"])) + ") — discard works on one camera "
              "at a time. Eject the others and try again. Nothing was touched.")
        return "refused"
    want = target_name.strip().lower()
    # Groups are named by their CAMERA FOLDER ("M 42_sub", "IC 1396_mosaic_pt",
    # "Lunar_photo"), which is unique on the card and is what the panel sends.
    # A typed target or display name can match more than one group (a mosaic
    # and a single-field shot of the same object) — then refuse and list them
    # rather than guess which one to delete (1.4.2).
    groups = seestar_groups(state, s)
    exact = [g for g in groups if g["id"].lower() == want]
    if exact:
        g = exact[0]
    else:
        cands = [g for g in groups if want in (g["name"].lower(), g["display"].lower())]
        if len(cands) > 1:
            error(f"'{target_name}' matches more than one thing on the camera — "
                  f"nothing was touched. Name the camera folder instead:")
            for c in cands:
                info(f"    --discard \"{c['id']}\"   ({c['display']})")
            return "refused"
        g = cands[0] if cands else None
    if not g:
        error(f"No Seestar target called '{target_name}' on the camera.")
        names = sorted({x["name"] for x in groups})
        if names:
            info("Targets on the camera: " + ", ".join(names))
        return "refused"
    t = {"name": g["name"], "is_mw": g["is_mw"]}
    disp = g["display"]
    if night and not re.match(r"^\d{4}-\d{2}-\d{2}$", night):
        error(f"--night wants YYYY-MM-DD (got '{night}').")
        return "refused"

    # Containment: every folder must be a direct child of the camera's
    # MyWorks and every file must really live on the camera volume — a
    # symlink on the card must never steer a delete somewhere else (1.4.2).
    real_mw = os.path.realpath(os.path.join(vol, "MyWorks"))
    _confine(real_mw, "--discard")               # where the deletes really land
    real_vol = _prefix(os.path.realpath(vol))
    dirs, seen_dirs = [], set()
    for d in g["dirs"]:
        if not d or not os.path.isdir(d):
            continue
        rd = os.path.realpath(d)
        if os.path.dirname(rd) != real_mw:
            error(f"{d} does not resolve to a folder inside the camera's MyWorks — "
                  f"refusing to delete anything. Nothing was touched.")
            return "refused"
        if rd not in seen_dirs:
            seen_dirs.add(rd)
            dirs.append(d)
    files, seen_files = [], set()
    for d in dirs:
        for root, _dd, fns in os.walk(d):
            for fn in sorted(fns):
                if fn.startswith("._") or fn == ".DS_Store":
                    continue
                if night and _seestar_file_night(fn) != night:
                    continue
                p = os.path.join(root, fn)
                rp = os.path.realpath(p)
                if os.path.islink(p) or not rp.startswith(real_vol):
                    error(f"{_rel(p, vol)} is a link, or points outside the "
                          f"camera — refusing to delete anything. Nothing was touched.")
                    return "refused"
                if rp in seen_files:
                    continue
                seen_files.add(rp)
                files.append(p)
    if not files:
        info(f"Nothing to discard for {disp}" + (f" on the night of {night}." if night else "."))
        return "refused"

    sizes = {}
    for p in files:
        try:
            sizes[p] = os.path.getsize(p)
        except OSError:
            sizes[p] = None
    # Classify with the SAME gate the SAFE cleanup uses, so the two can never
    # disagree: previews of proven FITs and stacks a verified later stack
    # continues count as proven; camera thumbnails are neutral.
    exempt = g["exempt"]
    proven_paths = []
    _seestar_unproven_files(state, vol, dirs, exempt_superseded=exempt,
                            camera=s["camera"], collect=proven_paths)
    proven_set = {os.path.realpath(p) for p in proven_paths}
    judged = [p for p in files if "_thn" not in os.path.basename(p).lower()]
    proven = [p for p in judged if os.path.realpath(p) in proven_set]
    kept_note = ""
    # The other computer's verified copies (1.7.1): not at risk, so never
    # offered to DISCARD; and not THIS ledger's proof, so never a SAFE clear
    # from here either. "Clear it from the Mac."
    other = other_record()
    other_proven, other_hits = [], {}
    if other:
        for p in judged:
            if os.path.realpath(p) in proven_set or sizes.get(p) is None:
                continue
            hit = other.backed_up(_rel(p, vol), sizes[p], s["camera"])
            if hit:
                other_proven.append(p)
                other_hits[p] = hit
    if other_proven and len(other_proven) + len(proven) == len(judged):
        # from what was looked up above, never a fresh os.path.getsize inside
        # the message: a file gone since the look crashed the refusal (1.7.1 review)
        error(f"Everything in {disp} is backed up by the {other.machine} and verified"
              f"{' on the archive' if all(h.get('archived') for h in other_hits.values()) else ''}. "
              f"It is not at risk, and only the {other.machine}'s own ledger can prove it: "
              f"clear it from the {other.machine}. Nothing was touched.")
        return "refused"
    if other_proven:
        files = [p for p in judged if p not in other_proven]
        judged = list(files)
        kept_note = (f"{len(other_proven)} file(s) backed up by the {other.machine} stay on the "
                     f"camera (clear those from the {other.machine}).")
        info(f"{disp}: {len(other_proven)} file(s) are backed up by the {other.machine}; "
             f"only the rest is offered.")
        sizes = {p: sizes.get(p) for p in files}
        proven = [p for p in judged if os.path.realpath(p) in proven_set]
    if proven and len(proven) == len(judged):
        if night:
            error("Everything on that night is already backed up and verified — that is "
                  "a SAFE clear, and SAFE clears whole folders. Nothing was touched.")
            info(f"Run the discard for the whole target ('{t['name']}') and it will "
                 f"offer the SAFE clear instead.")
            return "refused"
        # Nothing here is at risk: hand over to the ordinary SAFE cleanup — the
        # same every-file gate, the same default-No card, camera-scoped flags.
        info(f"Everything in {disp} is already backed up and verified — that's a "
             f"SAFE clear, not a discard.")
        n = seestar_safe_cleanup(state, s, [(disp, dirs, exempt)])
        state.save_ledger()
        state.publish_mirror()
        return "cleared" if n else "safe"
    if proven:
        # A mix — tonight's three cloudy frames on a target whose earlier
        # nights are imported, or stray JPEGs beside imported subs. Offer to
        # bin EXACTLY the never-backed-up files and leave the rest (1.4.3;
        # 1.4.2 refused, which left no way out on the panel).
        files = [p for p in judged if os.path.realpath(p) not in proven_set]
        kept_note = ((kept_note + " ") if kept_note else "") + \
                    (f"{len(proven)} file(s) that ARE backed up stay on the camera "
                     f"(clear those the SAFE way).")
        info(f"{disp} is a mix: {len(proven)} file(s) already backed up, "
             f"{len(files)} never backed up. Only the never-backed-up files are offered.")
        sizes = {p: sizes.get(p) for p in files}

    desc = describe_seestar_files(files)
    total = sum(sizes.get(p) or 0 for p in files)
    nights = sorted({n for n in (_seestar_file_night(os.path.basename(p)) for p in files) if n})
    scope = s["camera"].replace("ZWO ", "")
    print("───────────────────────────────────────────────────────────────")
    warn(f"DISCARD — {disp} ({scope})" + (f", night of {night}" if night else ""))
    log(f"  {desc['label']}")
    log(f"  {len(files)} file(s), {human_size(total)} on the camera"
        + (f" — night(s): {', '.join(nights)}" if nights else ""))
    warn("These files have NEVER been backed up. Deleting them cannot be undone.")
    if kept_note:
        log(f"  {kept_note}")
    if dry_run:
        for p in files[:12]:
            log(f"    would delete: {_rel(p, vol)}")
        if len(files) > 12:
            log(f"    ... and {len(files) - 12} more")
        info("[dry-run] Nothing deleted.")
        return "dry-run"

    summary = (f"DISCARD {disp} ({scope})" + (f", night of {night}" if night else "")
               + f"\n{desc['label']} — {len(files)} file(s), {human_size(total)}"
               + (f" — night(s): {', '.join(nights)}" if nights else "")
               + "\nThese have NEVER been backed up and cannot be recovered."
               + (f"\n{kept_note}" if kept_note else "")
               + "\nType DISCARD to delete them from the Seestar; anything else cancels.")
    if not ask_typed(summary + "\n> ", "DISCARD"):
        info("Cancelled — nothing deleted.")
        return "cancelled"

    # Hash and RECORD first; only then delete. Every record is written as
    # stillOnCamera=True and flipped only after its delete succeeds, so a
    # crash in between leaves "recorded, still on the camera" (and the scan
    # keeps offering those frames) — never "gone" for something still there.
    stamp = now_stamp()
    reg = state.ledger.setdefault("discarded", {})
    recs, unread = [], 0
    for n_done, p in enumerate(files, 1):
        rel = _rel(p, vol)
        try:
            sha = sha256_of(p)
        except OSError as ex:
            unread += 1
            warn(f"Could not read {os.path.basename(p)} ({ex}) — left on the camera")
            continue
        rec = {"filename": os.path.basename(p), "relpath": rel, "size": sizes[p],
               "sha256": sha, "origin": "discarded", "device": "seestar",
               "camera": s["camera"], "target": t["name"], "displayName": disp,
               "night": _seestar_file_night(os.path.basename(p)),
               "discardedAt": stamp, "reason": reason or "",
               "verifiedAtImport": False, "stillOnCamera": True}
        try:
            rec["cameraMtime"] = os.path.getmtime(p)
        except OSError:
            pass
        reg[f"{rel}|{sizes[p]}"] = rec
        recs.append((p, rec))
        show_progress(n_done, len(files), label="Recording")
    state._dirty = True
    state.save_ledger()

    deleted, deleted_bytes, failed = 0, 0, 0
    for p, rec in recs:
        try:
            os.remove(p)
            rec["stillOnCamera"] = False
            deleted += 1
            deleted_bytes += rec["size"] or 0
        except OSError as ex:
            failed += 1
            warn(f"Could not delete {rec['filename']}: {ex}")
    # folders that now hold nothing but macOS litter go too
    for d in dirs:
        for root, dds, fns in sorted(os.walk(d), key=lambda x: -len(x[0])):
            if all(f.startswith("._") or f == ".DS_Store" for f in fns) and not \
                    [x for x in dds if os.path.isdir(os.path.join(root, x))]:
                if (os.path.realpath(root) + os.sep).startswith(real_mw + os.sep) \
                        and os.path.realpath(root) != real_mw:
                    shutil.rmtree(root, ignore_errors=True)
    state._dirty = True
    state.history_event("discarded", device="seestar", target=t["name"], displayName=disp,
                        frames=deleted, bytes=deleted_bytes, night=night,
                        reason=reason or "", leftOnCamera=failed + unread)
    state.save_ledger()
    if failed or unread:
        warn(f"Discarded {deleted} of {len(files)} file(s), {human_size(deleted_bytes)} — "
             f"{failed + unread} could NOT be removed and are still on the Seestar "
             f"(they will keep showing on the panel). Nothing that was left is "
             f"counted as discarded.")
        state.publish_mirror()
        return "partial"
    success(f"Discarded {deleted} file(s), {human_size(deleted_bytes)} from the Seestar — "
            f"recorded in the ledger as never backed up.")

    if not night and not kept_note and g["kind"] == "target" \
            and t["name"] not in state.skiplist:
        # Worded for what it really does: EVERY future session of this target
        # is ignored, not just a re-shot stray (1.4.3 review — a "yes" at 2 a.m.
        # later hid a real 240-sub night). Default No.
        if safe_input(f"Never import '{t['name']}' again? Every FUTURE session of it "
                      f"would be left on the camera and not backed up — only say yes "
                      f"if you never want this target. [y/N] ", default="n").lower() == "y":
            state.skiplist.append(t["name"])
            state.save_skiplist()
            state.history_event("skiplist", target=t["name"], skipped=True)
            success(f"Never import: {t['name']}")
    state.publish_mirror()
    return "done"

# Settings that mean the same thing on every computer. Paths are NOT among
# them (a Mac path means nothing on Windows) — each machine keeps its own.
PORTABLE_CONFIG_KEYS = ("SEESTAR_IMPORT_SUB_JPEGS", "ASTRO_ARCHIVE_LABEL")

def run_export_settings(state, path=None):
    """Write this machine's SETTINGS (not its ledger) to one JSON file, to
    carry to another computer: custom target names, the never-import list,
    the equipment (scope) table and the portable config keys. 1.5.0."""
    if not path:
        desk = os.path.expanduser(os.path.join("~", "Desktop"))
        if not os.path.isdir(desk):          # e.g. a Desktop redirected to OneDrive
            od = os.path.join(os.environ.get("OneDrive", ""), "Desktop")
            desk = od if os.environ.get("OneDrive") and os.path.isdir(od) \
                else os.path.expanduser("~")
        path = os.path.join(desk, "fits-importer-settings.json")
    path = os.path.expanduser(path)
    _confine(path, "--export-settings")
    try:
        with open(EQUIPMENT_JSON, encoding="utf-8") as f:
            equipment = json.load(f)
    except (OSError, ValueError):
        equipment = None
    bundle = {
        "kind": "brettjoastro-fits-importer-settings", "version": VERSION,
        "exportedAt": now_stamp(), "fromPlatform": PLATFORM,
        "fromHost": socket.gethostname(),
        "customNames": dict(state.custom_names or {}),
        "skiplist": list(state.skiplist or []),
        "equipment": equipment,
        "config": {k: _CONFIG[k] for k in PORTABLE_CONFIG_KEYS if k in _CONFIG},
        "pathsForReference": {k: v for k, v in _CONFIG.items()
                              if k not in PORTABLE_CONFIG_KEYS and not k.startswith("//")},
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    _atomic_write_json(path, bundle)
    success(f"Settings exported → {path}")
    info(f"  {len(bundle['customNames'])} custom name(s), {len(bundle['skiplist'])} "
         f"never-import target(s), equipment table: "
         f"{'yes' if equipment is not None else 'none'}. The ledger is NOT included — "
         f"each computer keeps its own.")
    return path

def run_import_settings(state, path, dry_run=False):
    """Merge settings exported on another computer INTO this one. Adds what
    is missing; never overwrites a name or the equipment table this machine
    already has (differences are listed); never touches the ledger."""
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            b = json.load(f)
    except (OSError, ValueError) as e:
        error(f"Could not read {path}: {e}")
        return False
    if b.get("kind") != "brettjoastro-fits-importer-settings":
        error(f"{path} is not a FITS Importer settings file.")
        return False
    added_names, clashes = 0, []
    for k, v in (b.get("customNames") or {}).items():
        if k not in state.custom_names:
            if v and clean_target_name(v) is None:
                clashes.append(f"{k}: '{v}' is not a usable folder name — skipped")
                continue
            state.custom_names[k] = v
            added_names += 1
        elif state.custom_names[k] != v:
            clashes.append(f"{k}: kept '{state.custom_names[k]}' (other computer: '{v}')")
    added_skips = [t for t in (b.get("skiplist") or []) if t not in state.skiplist]
    eq_note = "none in the file"
    if b.get("equipment") is not None:
        if os.path.isfile(EQUIPMENT_JSON):
            try:
                with open(EQUIPMENT_JSON, encoding="utf-8") as f:
                    same = json.load(f) == b["equipment"]
            except (OSError, ValueError):
                same = False
            eq_note = "same as here" if same else "this computer's kept (it differs — compare by hand)"
        else:
            eq_note = f"written to {EQUIPMENT_JSON}"
    cfg_added = {k: v for k, v in (b.get("config") or {}).items()
                 if k in PORTABLE_CONFIG_KEYS and k not in _CONFIG}
    info(f"From {b.get('fromHost', '?')} ({b.get('fromPlatform', '?')}, {b.get('version', '?')}):")
    log(f"  custom names: {added_names} added" + (f", {len(clashes)} kept as they are" if clashes else ""))
    for c in clashes[:20]:
        log(f"    {c}")
    log(f"  never-import list: {len(added_skips)} added")
    log(f"  equipment table: {eq_note}")
    log(f"  config: {', '.join(cfg_added) or 'nothing new'} (paths stay this computer's own)")
    if dry_run:
        info("[dry-run] Nothing changed.")
        return True
    if added_names:
        state._save_names()
    if added_skips:
        state.skiplist.extend(added_skips)
        state.save_skiplist()
    if b.get("equipment") is not None and not os.path.isfile(EQUIPMENT_JSON):
        _confine(EQUIPMENT_JSON, "--import-settings")
        os.makedirs(os.path.dirname(EQUIPMENT_JSON), exist_ok=True)
        _atomic_write_json(EQUIPMENT_JSON, b["equipment"])
    if cfg_added:
        cfg = dict(_CONFIG)
        cfg.update(cfg_added)
        _confine(_CONFIG_PATH, "--import-settings")
        os.makedirs(os.path.dirname(_CONFIG_PATH), exist_ok=True)
        _atomic_write_json(_CONFIG_PATH, cfg)
    state.history_event("settings-imported", fromHost=b.get("fromHost"),
                        names=added_names, skips=len(added_skips))
    state.publish_mirror()
    success("Settings imported. The ledger was not touched.")
    return True

def run_tidy_stacks(state, dry_run=False):
    """List archived Seestar stacks outranked by a higher Stacked_N from the
    SAME observing night in the same target folder, and offer to remove them.
    Never automatic: an import only ever adds stacks (1.3.1). Different nights
    are never offered — one keeper per night is the archive rule."""
    candidates = []   # (path, size, winner)
    for sroot in (SEESTAR_DEST_S30, SEESTAR_DEST_S30_ORIG, SEESTAR_DEST_S50,
                  SEESTAR_DEST_S50PRO):
        if not os.path.isdir(sroot):
            continue
        for tdir in sorted(os.listdir(sroot)):
            full = os.path.join(sroot, tdir)
            if not os.path.isdir(full) or tdir.startswith("."):
                continue
            stacks_here = [fn for fn in os.listdir(full)
                           if fn.lower().endswith(".fit") and _stack_n(fn) is not None]
            for fn in stacks_here:
                # outranked only by a CONTINUATION of the same session (1.4.3):
                # a filter change or a restarted stack is its own keeper
                winners = [w for w in stacks_here if _stack_supersedes(w, fn)]
                if not winners:
                    continue
                winner = max(winners, key=lambda w: _stack_n(w))
                pth = os.path.join(full, fn)
                try:
                    size = os.path.getsize(pth)
                except OSError:
                    size = 0
                candidates.append((pth, size, winner, _seestar_file_night(fn) or ""))
    if not candidates:
        success("No superseded same-night stacks found. Nothing to tidy.")
        return
    total = sum(c[1] for c in candidates)
    info(f"{len(candidates)} superseded same-night stack(s), {human_size(total)}:")
    for pth, size, winner, night in candidates:
        log(f"  {os.path.relpath(pth, os.path.dirname(os.path.dirname(pth)))}"
            f"  ({human_size(size)})  outranked on {night or 'unknown night'} by {winner}")
    if dry_run:
        info("[dry-run] Nothing removed.")
        return
    warn("These are the ONLY files this tool will ever offer to delete from "
         "the archive, and only with your say-so. Their JPG siblings go with them. "
         "Ledger entries are kept (marked tidied), never removed.")
    resp = safe_input("Type DELETE to remove them, anything else to keep: ", default="")
    if resp.strip() != "DELETE":
        info("Kept. Nothing removed.")
        return
    stamp = now_stamp()
    removed = 0
    for pth, _size, _winner, _night in candidates:
        _confine(pth, "--tidy-stacks")
        for cand in (pth, pth[:-4] + ".jpg"):
            if os.path.isfile(cand):
                try:
                    os.remove(cand)
                    removed += 1
                except OSError as e:
                    warn(f"Could not remove {cand}: {e}")
        fn = os.path.basename(pth)
        for rp, e in state.ledger["files"].items():
            if e.get("device") == "seestar" and e.get("filename") in (fn, fn[:-4] + ".jpg") \
                    and e.get("dest") == os.path.dirname(pth):
                e["tidiedAt"] = stamp
                state._dirty = True
    state.history_event("tidy-stacks", removed=removed)
    state.save_ledger()
    success(f"Removed {removed} file(s). Ledger entries kept and marked tidied.")


def run_refresh_metadata(state):
    """Back-fill exposure/night/gain/filter/rotation from filenames (using the
    current parsers) and scope from one FITS read per target where the camera
    file is still present. Fixes baseline-era entries recorded before a parser
    improvement — e.g. no-filter filenames (2026-07-25)."""
    if not state.has_ledger():
        error("No ledger.")
        return
    updated = scoped = 0
    for relpath, e in state.ledger["files"].items():
        p = parse_light_filename(e.get("filename", ""))
        if not p:
            continue
        changed = False
        if not e.get("exposureSeconds") and p.get("exposure_seconds"):
            e["exposureSeconds"] = p["exposure_seconds"]; changed = True
        if e.get("gain") is None and p.get("gain_value") is not None:
            e["gain"] = p["gain_value"]; changed = True
        if not e.get("filter") and p.get("filter"):
            e["filter"] = p["filter"]; changed = True
        if not e.get("night") and p.get("capture_datetime"):
            e["night"] = observing_night(p["capture_datetime"]); changed = True
        if e.get("rotation") is None and p.get("rotation") is not None:
            e["rotation"] = p["rotation"]; changed = True
        if changed:
            updated += 1
            state._dirty = True
    if os.path.isdir(ASIAIR_VOLUME):
        lookup = load_equipment_scope_lookup()
        by_target = defaultdict(list)
        for relpath, e in state.ledger["files"].items():
            if not e.get("scope"):
                by_target[e.get("target", "?")].append((relpath, e))
        for target, entries in by_target.items():
            fl = None
            for relpath, _e in entries:
                cam = os.path.join(ASIAIR_VOLUME, relpath)
                if os.path.isfile(cam):
                    fl = read_fits_focallen(cam)
                    if fl:
                        break
            if fl:
                scope = scope_from_focallen(fl, lookup)
                for _relpath, e in entries:
                    if not e.get("scope"):
                        e["scope"] = scope
                        scoped += 1
                        state._dirty = True
    else:
        info("Camera not attached — scope back-fill skipped (re-run with it plugged in).")
    state.save_ledger()
    state.history_event("refresh-metadata", updated=updated, scopeFilled=scoped)
    success(f"Metadata refresh: {updated} entries back-filled from filenames, "
            f"{scoped} scope fields filled from FITS headers.")
    state.publish_mirror()

def run_verify(state, deep=False):
    if not state.has_ledger():
        error("No ledger.")
        return
    checked = ok = bad = archived = 0
    entries = list(state.ledger["files"].items())
    for i, (relpath, e) in enumerate(entries):
        show_progress(i + 1, len(entries), label="Verifying")
        dest_dir = e.get("dest")
        if not dest_dir:
            archived += 1
            continue
        path = os.path.join(dest_dir, e["filename"])
        if not os.path.isfile(path):
            archived += 1
            continue
        checked += 1
        try:
            if os.path.getsize(path) != e.get("size"):
                bad += 1
                warn(f"{e['filename']}: size mismatch at {path}")
                continue
            if deep and e.get("sha256"):
                if _hash_stream(path) != e["sha256"]:
                    bad += 1
                    warn(f"{e['filename']}: checksum mismatch at {path}")
                    continue
            ok += 1
        except OSError as ex:
            bad += 1
            warn(f"{e['filename']}: {ex}")
    print()
    success(f"Verify: {ok} OK, {bad} problems, {archived} archived "
            f"(verified at import — see report).")
    state.history_event("verify", ok=ok, bad=bad, archived=archived, deep=deep)


# ═══════════════════════════════════════════════════════════════════════════
# REPORT
# ═══════════════════════════════════════════════════════════════════════════

def build_report(state):
    lines = []
    def out(s=""):
        lines.append(s)

    asiair_here = os.path.isdir(ASIAIR_VOLUME)
    scan = {"targets": [], "calibration": [], "relpaths": set(), "disk": None}
    asiair_unread = None
    if asiair_here:
        try:
            scan = scan_camera(state)
        except RuntimeError as e:
            asiair_unread = str(e)      # read nothing: the report says so, and never "safe"
            asiair_here = False
    if asiair_here:
        if scan.get("incomplete"):
            warn("the camera could not be read completely; nothing was marked cleared")
        else:
            state.mark_cleared(scan["relpaths"])
        if scan["disk"]:
            state.ledger["lastCameraDisk"] = scan["disk"]
    state.ledger["lastScanAt"] = now_stamp()
    state._dirty = True

    safe, unverified, notsafe, skipped = [], [], [], []
    display_counts = defaultdict(int)
    for t in scan["targets"]:
        display_counts[display_name_for(state, t["name"])] += 1
    for target in scan["targets"]:
        name = target["name"]
        display = display_name_for(state, name)
        if display_counts[display] > 1:
            display = f"{display} ({target['source_label']})"
        if target["skipped"]:
            skipped.append((display, target))
            continue
        entries = []
        missing = []
        for f in target["files"]:
            e = state.file_entry(f["relpath"])
            if e is None or state.is_imported(f["relpath"], f["size"]) != "yes":
                missing.append(f)
            else:
                entries.append(e)
        all_verified = entries and all(e.get("verifiedAtImport") for e in entries)
        if missing:
            notsafe.append((display, target, entries, missing, "unimported"))
            cat = "notsafe"
        elif not all_verified:
            unverified.append((display, target, entries))
            cat = "unverified"
        else:
            safe.append((display, target, entries))
            cat = "safe"
        state.ledger.setdefault("lastCategories", {})[name] = {
            "category": cat, "files": len(target["files"]),
            "bytes": target["total_bytes"],
        }
    state.ledger["lastReportAt"] = now_stamp()
    state._dirty = True

    def day_lines(entries):
        by_day = defaultdict(list)
        for e in entries:
            by_day[e.get("dayNumber") or 0].append(e)
        rows = []
        for day in sorted(by_day):
            es = by_day[day]
            n_ver = sum(1 for e in es if e.get("verifiedAtImport"))
            integ = sum((e.get("exposureSeconds") or 0) for e in es)
            scope = next((e.get("scope") for e in es if e.get("scope")), "?")
            date = min((e.get("night") or e.get("importedAt", ""))[:10] for e in es)
            tag = "✓ verified" if n_ver == len(es) else f"{n_ver}/{len(es)} verified"
            label = f"Day {day}" if day else "baseline-era"
            rows.append(f"      {label:<12} {date:<11} {scope:<14} {len(es)} frames {tag}   {human_hours(integ)}")
        return rows

    out("BrettjoAstro FITS Importer — BACKUP REPORT — " + now_stamp())
    out("═" * 63)
    out()
    # This first block is the ASIAIR's (the Seestar has its own section
    # below) — labelled, so it can't contradict the Seestar rows (review S5)
    if asiair_here:
        out("ASIAIR — SAFE TO CLEAR  (every frame imported + verified; clear these "
            "on the ASIAir yourself — this tool never deletes from it)")
    elif asiair_unread:
        out(f"ASIAIR — NOT scanned: {asiair_unread}")
    else:
        out("ASIAIR — not connected (SAFE TO CLEAR needs the camera; Seestar below)")
    reclaim = 0
    if not safe and asiair_here:
        out("  (none on the ASIAir right now)")
    for display, target, entries in sorted(safe, key=lambda x: -x[1]["total_bytes"]):
        integ = sum((e.get("exposureSeconds") or 0) for e in entries)
        out(f"  {display:<44} {len(target['files'])} files  "
            f"{human_size(target['total_bytes'])}  {human_hours(integ)}")
        lines.extend(day_lines(entries))
        reclaim += target["total_bytes"]
    out(f"{'':>50}─────────")
    out(f"{'':>40}{human_size(reclaim)} reclaimable")
    out()
    if unverified:
        out("BACKED UP, UNVERIFIED  (in the ledger, never byte-compared)")
        for display, target, entries in unverified:
            archived = not any(os.path.isfile(os.path.join(e.get("dest") or "", e["filename"]))
                               for e in entries if e.get("dest"))
            out(f"  {display:<44} {len(target['files'])} files  {human_size(target['total_bytes'])}")
            lines.extend(day_lines(entries))
            if archived:
                out("      → recommendation: archived before v2 — check your archive before clearing")
            else:
                out("      → recommendation: run --reconcile while the Mac copies still exist")
        out()
    if notsafe:
        out("NOT SAFE")
        for display, target, entries, missing, _why in notsafe:
            out(f"  {display:<44} {len(target['files'])} files  {human_size(target['total_bytes'])}")
            lines.extend(day_lines(entries))
            miss_bytes = sum(f["size"] for f in missing)
            out(f"      not yet imported: {len(missing)} frames   {human_size(miss_bytes)}")
            out(f"      → recommendation: import the {len(missing)} new frames; "
                f"target then clears {human_size(target['total_bytes'])}")
        out()
    if skipped:
        out("NEVER-IMPORT (excluded from backup accounting)")
        for display, target in skipped:
            out(f"  {display:<44} {human_size(target['total_bytes'])}")
        out()

    # Autorun verdict (spec §6)
    cal = scan["calibration"]
    unparse = scan.get("cal_unparseable") or []
    if cal or unparse:
        n_ok = 0
        for c in cal:
            e = state.cal_entry(c["relpath"])
            if e and e.get("libraryPath") and e.get("verifiedAtImport"):
                n_ok += 1
        cal_bytes = sum(c["size"] for c in cal)
        if unparse:
            # Files the Library can never ingest are files we can never prove
            # backed up — they force NOT SAFE, and they get named.
            verdict = (f"NOT SAFE — {len(unparse)} file(s) this tool cannot "
                       f"ingest (unrecognised names)")
        elif n_ok == len(cal):
            verdict = "SAFE TO CLEAR"
        else:
            verdict = f"NOT SAFE — {len(cal) - n_ok} frame(s) not yet verified in Library"
        out(f"Autorun/ calibration: {len(cal)} frames, {human_size(cal_bytes)} — "
            f"{n_ok} in Library ✓ → {verdict}")
        for fn in unparse[:6]:
            out(f"      unrecognised, NOT backed up by this tool: {fn}")
        if len(unparse) > 6:
            out(f"      … and {len(unparse) - 6} more")
    odd_lights = scan.get("light_unparseable") or []
    if odd_lights:
        # named, never silent: they import by their FITS headers, and count
        # in the verdicts above by their ledger rows like any other file
        out(f"Light frames with names this tool doesn't recognise: {len(odd_lights)} "
            f"(imported by their FITS headers)")
        for fn in odd_lights[:6]:
            out(f"      unrecognised name: {fn}")
        if len(odd_lights) > 6:
            out(f"      … and {len(odd_lights) - 6} more")
    lib_ok = os.path.isdir(LIBRARY_DIR)
    ever_ingested = any(e.get("libraryPath") for e in state.ledger["calibration"].values())
    if not asiair_here:
        pass
    elif lib_ok:
        n_lib, b_lib = 0, 0
        for root, _d, fnames in os.walk(LIBRARY_DIR):
            for fn in fnames:
                if fn.lower().endswith((".fit", ".fits")):
                    n_lib += 1
                    try:
                        b_lib += os.path.getsize(os.path.join(root, fn))
                    except OSError:
                        pass
        out(f"Calibration Library: OK ({n_lib} files, {human_size(b_lib)})")
    elif ever_ingested:
        out("⚠ Calibration Library MISSING at expected location — was it moved/archived?")
    else:
        out("Calibration Library: not created yet — the first import run will back up "
            "every calibration frame into it.")
    if scan["disk"]:
        d = scan["disk"]
        out(f"Camera: {human_size(d['used'])} used / {human_size(d['total'])} "
            f"({human_size(d['free'])} free) — clearing all SAFE items frees {human_size(reclaim)}")
    out()

    # ── Seestar section (unification) ────────────────────────────────────
    try:
        sscan = scan_seestar(state)
    except RuntimeError as e:
        sscan = None
        out(f"SEESTAR — NOT scanned: {e}")
        out()
    if sscan:
        state.seestar_seen(sscan)
        if sscan["disk"]:
            state.ledger["lastSeestarDisk"] = sscan["disk"]
            state._dirty = True
        out(f"SEESTAR {sscan['model']}")
        groups = [(seestar_display(state, t["project_name"]),
                   t["name"], t["files"] + t["stacks"],
                   [t["sub_dir"], t["project_dir"]], not t.get("is_mw"))
                  for t in sscan["targets"]]
        groups += [(seestar_display(state, p["mosaic_name"]) + " (panels)",
                    p["mosaic_name"].split("_mosaic")[0], p["files"],
                    [p["pt_dir"]], False)
                   for p in sscan["panel_sets"]]
        groups += [(n["dest_name"], n["dest_name"], n["files"],
                    [n["src"]], False) for n in sscan["non_dso"]]
        for display, tname, files, gdirs, exempt_sup in groups:
            if not files:
                continue
            entries, missing = [], 0
            all_ok = True
            for f in files:
                e = state.file_entry(f["relpath"], sscan["camera"])
                if e is None or state.is_imported(f["relpath"], f["size"],
                                                  sscan["camera"]) != "yes":
                    missing += 1
                    all_ok = False
                else:
                    entries.append(e)
                    if not e.get("verifiedAtImport"):
                        all_ok = False
            b = sum(f["size"] for f in files)
            if missing:
                cat, mark = "notsafe", f"NOT SAFE — {missing} file(s) not yet imported"
            elif all_ok:
                cat, mark = "safe", "✓ SAFE TO CLEAR"
            else:
                cat, mark = "unverified", "backed up, unverified (baseline-era)"
            if cat == "safe":
                # The report's SAFE must mean what the cleanup gate's SAFE
                # means: EVERY file in the folder proven, not just the
                # scanned frame classes (pass-2 finding)
                unproven, _pb = _seestar_unproven_files(
                    state, sscan["volume"], gdirs, exempt_superseded=exempt_sup,
                    camera=sscan["camera"])
                if unproven:
                    cat = "notsafe"
                    mark = (f"NOT SAFE — {len(unproven)} file(s) not proven "
                            f"backed up (e.g. {unproven[0]})")
            out(f"  {display:<44} {len(files)} files  {human_size(b)}  {mark}")
            state.ledger.setdefault("lastCategories", {})[f"seestar:{tname}"] = {
                "category": cat, "files": len(files), "bytes": b}
            state._dirty = True
        for u in sscan.get("unhandled", []):
            out(f"  ⚠ ON CAMERA, NOT handled by this tool: {u['name']} "
                f"({u['files']} file(s)) — in no backup accounting above")
        for xv in sscan.get("extra_volumes", []):
            out(f"  ⚠ Another Seestar is mounted at {xv} — one camera at a time")
        if sscan["disk"]:
            d = sscan["disk"]
            out(f"Seestar storage: {human_size(d['used'])} used / {human_size(d['total'])} "
                f"({human_size(d['free'])} free)")
        out()

    # Recently cleared
    cleared = defaultdict(lambda: {"frames": 0, "scope": set(), "when": ""})
    for e in state.ledger["files"].values():
        if e.get("clearedFromCamera"):
            c = cleared[e.get("displayName") or e.get("target")]
            c["frames"] += 1
            if e.get("scope"):
                c["scope"].add(e["scope"])
            c["when"] = max(c["when"], e.get("clearedNoticedAt", ""))
    if cleared:
        out("Recently cleared from camera (ledger keeps their history):")
        for name, c in sorted(cleared.items(), key=lambda x: -len(x[1]["when"])):
            scopes = ", ".join(sorted(c["scope"])) or "?"
            out(f"  {name} — {c['frames']} frames, {scopes} — noticed gone {c['when'][:10]}")
        out()

    disc = state.ledger.get("discarded") or {}
    if disc:
        by = defaultdict(lambda: {"n": 0, "bytes": 0, "when": "", "reason": "",
                                  "nights": set()})
        still = 0
        for rec in disc.values():
            if rec.get("stillOnCamera"):
                still += 1      # recorded, but the delete never happened
                continue
            b = by[rec.get("displayName") or rec.get("target") or "?"]
            b["n"] += 1
            b["bytes"] += rec.get("size") or 0
            if rec.get("night"):
                b["nights"].add(rec["night"])
            if rec.get("discardedAt", "") >= b["when"]:
                b["when"], b["reason"] = rec.get("discardedAt", ""), rec.get("reason") or ""
        out("Deliberately discarded from camera (NEVER backed up — by your choice):")
        for name, b in sorted(by.items(), key=lambda kv: kv[1]["when"], reverse=True):
            why = f' — "{b["reason"]}"' if b["reason"] else ""
            shot = (f", shot {', '.join(sorted(b['nights']))}" if b["nights"] else "")
            out(f"  {name} — {b['n']} file(s), {human_size(b['bytes'])}{shot}, "
                f"binned {b['when'][:10]}{why}")
        if still:
            out(f"  ({still} file(s) recorded for discard but NOT deleted — still on the "
                f"camera, still offered for import)")
        out()

    tail = state.history_tail(5)
    if tail:
        out("Recent events:")
        for ev in tail:
            out(f"  {ev.get('ts', '')}  {ev.get('event', ''):<18} "
                f"{ev.get('target', ev.get('frames', ''))}")
    return "\n".join(lines)

def run_report(state):
    # NOTE: the CLI already holds the import lock here — main() wraps every
    # non-scan-only command in acquire_lock(). The panel takes the same lock
    # for its report op, so ledger saves can never race an import.
    text = build_report(state)
    print(text)
    try:
        with open(state.report_path, "w") as f:
            f.write(text + "\n")
    except OSError:
        pass
    state.save_ledger()
    state.publish_mirror()


# ═══════════════════════════════════════════════════════════════════════════
# SEESTAR ADAPTER (S30 Pro / S30 / S50 / S50 Pro) — ported from seestar-import.sh
# Backup-first + SAFE-aware cleanup (unification spec, agreed 2026-07-25).
# Layout preserved exactly: Day folders in the display root ("<sub> Day N"),
# highest stack kept in the root, panels/ for _mosaic_pt, MW pairing intact.
# ═══════════════════════════════════════════════════════════════════════════

def _volumes_named_seestar():
    """Every mounted /Volumes entry that looks like a Seestar (name starts
    'Seestar', any case — macOS mounts a second unit as 'Seestar 1', and a
    future model may bring its own name) and actually carries MyWorks."""
    out = []
    if IS_WINDOWS or TEST_ROOT or os.environ.get("ASTRO_DRIVE_ROOTS") is not None:
        # Windows: a Seestar is any drive letter carrying MyWorks\ (labels
        # vary by firmware; what is ON the card is what makes it a Seestar).
        # Test mode never lists the real /Volumes.
        return sorted(r for r in _drive_roots()
                      if os.path.isdir(os.path.join(r, "MyWorks")))
    try:
        names = sorted(os.listdir("/Volumes"))
    except OSError:
        return out
    for n in names:
        p = os.path.join("/Volumes", n)
        if n.lower().startswith("seestar") and \
                os.path.isdir(os.path.join(p, "MyWorks")):
            out.append(p)
    return out

_SVOL_CACHE = {"t": 0.0, "v": None}

def seestar_volume(force=False):
    """The mounted Seestar's volume, or None. Answered from a 1.5 s cache as
    refresh_camera_volumes is (the panel and the status line ask many times a
    second); force=True looks again, which every scan does (1.7.1 review)."""
    now = time.time()
    if not force and now - _SVOL_CACHE["t"] < 1.5:
        return _SVOL_CACHE["v"]
    v = None
    for cand in SEESTAR_VOLUMES:
        if os.path.isdir(os.path.join(cand, "MyWorks")):
            v = cand
            break
    if v is None:
        named = _volumes_named_seestar()
        v = named[0] if named else None
    _SVOL_CACHE.update(t=now, v=v)
    return v

def seestar_extra_volumes(primary):
    """Other Seestar volumes mounted besides the one being scanned — the
    one-camera-at-a-time rule should be announced, never silent."""
    return [p for p in _volumes_named_seestar()
            if os.path.realpath(p) != os.path.realpath(primary or "")]

def _seestar_creator_model(creator):
    """Map one FITS CREATOR string to a Seestar model.
    Returns None for an empty/absent header, '?' for a non-empty string that
    matches no known camera. Spacing/case/dash variants all read the same
    ("Seestar S50 Pro", "SeestarS50Pro", "SEESTAR_S50-PRO"); Pro variants are
    checked BEFORE bare models (the original-S30 lesson, applied to the S50
    family), and each token must END cleanly so "S50 PROTOTYPE" can never
    pass as an S50 Pro."""
    norm = re.sub(r"[\s_\-]+", "", str(creator or "")).upper()
    if not norm:
        return None
    for token, model in (("S50PRO", "S50 Pro"), ("S50", "S50"),
                         ("S30PRO", "S30 Pro"), ("S30", "S30")):
        if re.search(re.escape(token) + r"(?=$|[^A-Z0-9])", norm):
            return model
    return "?"

def seestar_model(vol):
    return seestar_model_ex(vol)[:3]

def seestar_model_ex(vol):
    """('S30 Pro'|'S30'|'S50'|'S50 Pro', camera_name, dest_root, guessed).
    `guessed` is True when no FITS header could vote and the model came from
    folder names alone — never trusted to flag another camera's rows (H7).

    Identity is read from FITS CREATOR headers — one vote per top-level
    MyWorks folder, because one stale leftover project from another camera
    must not classify the whole volume (os.walk order is arbitrary). Two
    different identities, or an identity this tool does not know, REFUSE the
    scan: a misfiled import writes a wrong camera into a ledger that never
    forgets. Mode-folder fallback (no readable FITS anywhere) uses S50-only
    modes (NOT Lunar — the S30 Pro shoots Lunar too); a FITS-less volume
    cannot tell an S50 Pro from an S50 and falls back to plain S50."""
    myworks = os.path.join(vol, "MyWorks")
    votes = {}          # model -> first folder that voted for it
    raw = {}            # model -> the raw CREATOR string behind the vote
    entries = sorted(_cam_listdir(myworks, "Seestar")) if os.path.isdir(myworks) else []
    for entry in entries:
        edir = os.path.join(myworks, entry)
        if entry.startswith(".") or not os.path.isdir(edir):
            continue
        creator = None
        # Filter AppleDouble litter BEFORE taking the sample — ._*.fit sorts
        # ahead of real data and must not burn the tries (pass-2 finding)
        cands = [p for p in _fits_files(edir)
                 if not os.path.basename(p).startswith("._")][:3]
        for p in cands:
            try:
                creator = str(get_fits().getheader(p).get("CREATOR", ""))
                break
            except Exception:
                continue
        m = _seestar_creator_model(creator)
        if m is not None:
            votes.setdefault(m, entry)
            raw.setdefault(m, creator)
    # Loose FITs at the MyWorks root vote too (refuse-don't-guess doctrine)
    loose = [os.path.join(myworks, f) for f in entries
             if f.lower().endswith(".fit") and not f.startswith("._")
             and not f.startswith(".")
             and os.path.isfile(os.path.join(myworks, f))][:3]
    for p in loose:
        try:
            creator = str(get_fits().getheader(p).get("CREATOR", ""))
        except Exception:
            continue
        m = _seestar_creator_model(creator)
        if m is not None:
            votes.setdefault(m, "(MyWorks root)")
            raw.setdefault(m, creator)
            break
    known = sorted(m for m in votes if m != "?")
    if len(known) > 1:
        raise RuntimeError(
            "two different Seestar identities on one volume — "
            + "; ".join(f"'{raw[m]}' in {votes[m]}/ → {m}" for m in known)
            + ". Mixed leftovers from another camera? Nothing was imported — "
            "sort the card out first (one camera's files per volume).")
    if "?" in votes:
        raise RuntimeError(
            f"unrecognised Seestar identity '{raw['?']}' (in {votes['?']}/). "
            "Refusing to guess a destination tree — the ledger would remember "
            "a wrong camera forever. This importer needs updating for that model.")
    guessed = not known
    if known:
        model = known[0]
    elif any(os.path.isdir(os.path.join(myworks, m)) for m in SEESTAR_S50_ONLY_MODES):
        model = "S50"
    else:
        model = "S30 Pro"
    camera = f"ZWO Seestar {model}"
    dest = {"S30 Pro": SEESTAR_DEST_S30,
            "S30": SEESTAR_DEST_S30_ORIG,
            "S50": SEESTAR_DEST_S50,
            "S50 Pro": SEESTAR_DEST_S50PRO}[model]
    return model, camera, dest, guessed

def _stamp(name):
    m = STAMP_RE.findall(name)
    return m[-1] if m else None

def _stamp_dt(stamp):
    try:
        return datetime.strptime(stamp, "%Y%m%d-%H%M%S")
    except (ValueError, TypeError):
        return None

def seestar_display(state, project_name, ask=False, dry_run=False):
    """Port of bash get_display_name: strip _mosaic, isolate the catalogue ID,
    HIP remap, DSO/custom lookup, '(mosaic)' suffix."""
    is_mosaic = "_mosaic" in project_name
    catalog = project_name.split("_mosaic")[0]
    m = SEESTAR_CATALOG_RE.match(catalog)
    stripped = m.group(1) if m else catalog
    stripped = SEESTAR_HIP_REMAP.get(stripped, stripped)
    display = get_display_name(state, stripped, ask=ask, dry_run=dry_run)
    if is_mosaic:
        display += " (mosaic)"
    return display

def _fits_files(d, maxdepth=None, what="Seestar", onerror=None):
    out = []
    if not os.path.isdir(d):
        return out
    if maxdepth == 1:
        for fn in sorted(_cam_listdir(d, what)):
            if fn.lower().endswith(".fit") and "_thn" not in fn.lower():
                out.append(os.path.join(d, fn))
        return out
    for root, _dd, fnames in os.walk(d, onerror=onerror):
        for fn in sorted(fnames):
            if fn.lower().endswith(".fit") and "_thn" not in fn.lower():
                out.append(os.path.join(root, fn))
    return out

def scan_seestar(state):
    vol = seestar_volume(force=True)
    if not vol:
        return None
    model, camera, dest_root, guessed = seestar_model_ex(vol)
    myworks = os.path.join(vol, "MyWorks")
    relset = set()
    walk_errors = []        # a folder os.walk could not read: the scan is incomplete (1.7.1 review)

    def fentry(path):
        rel = _rel(path, vol)
        relset.add(rel)
        try:
            st = os.stat(path)
        except OSError:
            return None
        return {"path": path, "relpath": rel, "filename": os.path.basename(path),
                "size": st.st_size, "mtime": st.st_mtime}

    discarded = (state.ledger.get("discarded") or {}) if state.has_ledger() else {}

    def binned(f, rec):
        """Brett binned exactly THESE bytes from THIS camera (1.4.2). Path and
        size alone are not identity — a re-used stamp can bring a new frame
        of the same size to the same path (1.4.3, H11), and a camera whose
        clock repeated would repeat the mtime too — so the SHA-256 recorded
        before deletion has to match. Only files that re-appear at a binned
        path are ever hashed here, which is rare."""
        if not rec or rec.get("stillOnCamera") or rec.get("camera") != camera:
            return False
        try:
            return sha256_of(f["path"]) == rec.get("sha256")
        except OSError:
            return False

    other = other_record()          # the other computer's record (1.7.1), or None

    def other_has(f):
        """The other computer verified this file: not new here, and said so."""
        hit = other.backed_up(f["relpath"], f["size"], camera) if other else None
        if hit:
            f["other"] = hit
        return bool(hit)

    def is_new(f):
        if binned(f, discarded.get(f"{f['relpath']}|{f['size']}")):
            return False
        if other and binned(f, other.binned(f["relpath"], f["size"], camera)):
            return False            # Brett binned these bytes on the other computer
        if not state.has_ledger():
            return not other_has(f)
        if state.is_imported(f["relpath"], f["size"], camera) != "yes":
            return not other_has(f)
        # same path + size but the camera re-saved it since import (H4)
        return _camera_changed(state.file_entry(f["relpath"], camera), f.get("mtime"))

    def elsewhere_of(*lists):
        out = [f for lst in lists for f in lst if f.get("other")]
        return {"elsewhere": out, "elsewhere_bytes": sum(f["size"] for f in out),
                "elsewhere_archived": sum(1 for f in out if f["other"].get("archived")),
                "elsewhere_machine": other.machine if other else None}

    targets, panel_sets, non_dso = [], [], []
    consumed = set()   # top-level MyWorks names the scan actually understands
    orphan_notes = []  # (sub folder, n) — JPEGs with no FIT twin, reported below
    entries = sorted(_cam_listdir(myworks, "Seestar")) if os.path.isdir(myworks) else []

    for entry in entries:
        if not entry.endswith("_sub"):
            continue
        sub_dir = os.path.join(myworks, entry)
        if not os.path.isdir(sub_dir):
            continue
        base = entry[:-4]
        if not base.strip() or base.startswith("."):
            # "_sub" or ".._sub" is no target — left unhandled (".." once
            # made the card root a project dir, 1.4.3 review finding V4)
            continue
        consumed.add(entry)
        project_dir = project_name = None
        # EXACT name match only — startswith() once let "M 8_sub" adopt the
        # unrelated "M 81" project dir and rewrite its stack's ledger target
        # (pass-2 finding; mosaic names already carry _mosaic in `base`)
        cpath = os.path.join(myworks, base)
        if base and os.sep not in base and not base.endswith(("_sub", "_mosaic_pt")) \
                and os.path.isdir(cpath):
            project_dir, project_name = cpath, base
            consumed.add(base)
        subs = [x for x in (fentry(p) for p in _fits_files(sub_dir, onerror=walk_errors.append)) if x]
        stacks = [x for x in (fentry(p) for p in _fits_files(project_dir, maxdepth=1)) if x] \
            if project_dir else []
        if project_dir:
            # Register the stacks' JPG siblings in the relpath set: they are
            # ledgered on import, and a relpath missing from the scan would
            # let mark_cleared falsely flag them as gone (pass-2 finding)
            for fn in sorted(_cam_listdir(project_dir, "Seestar")):
                lowfn = fn.lower()
                if lowfn.endswith((".jpg", ".jpeg")) and "_thn" not in lowfn \
                        and not fn.startswith("._"):
                    fentry(os.path.join(project_dir, fn))
        # Per-sub JPEG previews (the S50 Pro writes one beside every sub —
        # first light 2026-09-05). Always collected, so their relpaths stay in
        # the scan set and already-ledgered riders are never falsely flagged
        # "cleared from camera". Only offered as NEW work when riders are
        # enabled (SEESTAR_IMPORT_SUB_JPEGS, off by default since 1.4.2).
        jpgs = []
        for fn in sorted(_cam_listdir(sub_dir, "Seestar")):
            lowfn = fn.lower()
            if lowfn.endswith((".jpg", ".jpeg")) and "_thn" not in lowfn \
                    and not fn.startswith("._"):
                fe = fentry(os.path.join(sub_dir, fn))
                if fe:
                    jpgs.append(fe)
        # A preview with no FIT beside it cannot be a rider (nothing to ride
        # on) and is not a preview of anything proven — it is the only copy of
        # whatever it shows. Never silent: reported as NOT handled (1.4.2).
        fit_stems = {os.path.splitext(fn)[0] for fn in _cam_listdir(sub_dir, "Seestar")
                     if fn.lower().endswith((".fit", ".fits"))}
        orphans = [f for f in jpgs
                   if os.path.splitext(f["filename"])[0] not in fit_stems and is_new(f)]
        if orphans:
            orphan_notes.append((entry, len(orphans)))
        twinned = [f for f in jpgs if os.path.splitext(f["filename"])[0] in fit_stems]
        is_mw = base == "MilkyWay" or base.startswith("MilkyWay_")
        targets.append({
            "device": "seestar", "name": base, "sub_name": entry,
            "sub_dir": sub_dir, "project_dir": project_dir,
            "project_name": project_name or base, "is_mw": is_mw,
            "files": subs, "new": [f for f in subs if is_new(f)],
            "stacks": stacks, "new_stacks": [f for f in stacks if is_new(f)],
            "jpgs": jpgs,
            "new_jpgs": ([f for f in twinned if is_new(f)]
                         if SEESTAR_IMPORT_SUB_JPEGS else []),
            "skipped": base in state.skiplist,
            "other_skip": bool(other and base in other.skiplist and base not in state.skiplist),
            **elsewhere_of(subs, stacks, twinned),
        })

    # Stack-only projects: sub-frame saving is OFF by default on Seestars, so
    # a first night at stock settings produces project dirs with Stacked_*.fit
    # and no _sub sibling. They import through the same path — display naming,
    # keep-highest, JPG rider (pass-2 finding). MilkyWay stack-only dirs are
    # deliberately NOT adopted (their multi-session keepers don't fit the
    # keep-highest rule) and stay visibly "NOT handled" instead.
    _mode_names = set(x for x, _ in SEESTAR_NON_DSO_MAP)
    for entry in entries:
        if entry in consumed or entry.startswith(".") or entry.endswith("_sub") \
                or entry.endswith("_mosaic_pt") or entry in _mode_names \
                or entry == "MilkyWay" or entry.startswith("MilkyWay_"):
            continue
        edir = os.path.join(myworks, entry)
        if not os.path.isdir(edir):
            continue
        st_files = [x for x in (fentry(p) for p in _fits_files(edir, maxdepth=1)) if x]
        if not any(re.match(r"^Stacked_\d+_", f["filename"]) for f in st_files):
            for f in st_files:
                relset.discard(f["relpath"])   # not adopted — stays unhandled
            continue
        consumed.add(entry)
        for fn in sorted(_cam_listdir(edir, "Seestar")):
            lowfn = fn.lower()
            if lowfn.endswith((".jpg", ".jpeg")) and "_thn" not in lowfn \
                    and not fn.startswith("._"):
                fentry(os.path.join(edir, fn))
        targets.append({
            "device": "seestar", "name": entry, "sub_name": entry,
            "sub_dir": None, "project_dir": edir,
            "project_name": entry, "is_mw": False,
            "files": [], "new": [],
            "stacks": st_files, "new_stacks": [f for f in st_files if is_new(f)],
            "jpgs": [], "new_jpgs": [],
            "skipped": entry in state.skiplist,
            "other_skip": bool(other and entry in other.skiplist and entry not in state.skiplist),
            **elsewhere_of(st_files),
        })

    for entry in entries:
        if not entry.endswith("_mosaic_pt"):
            continue
        pt_dir = os.path.join(myworks, entry)
        if not os.path.isdir(pt_dir):
            continue
        consumed.add(entry)
        files = [x for x in (fentry(p) for p in _fits_files(pt_dir, maxdepth=1)) if x]
        panel_sets.append({"pt_name": entry, "pt_dir": pt_dir,
                           "mosaic_name": entry[:-3],  # strip "_pt"
                           "files": files, "new": [f for f in files if is_new(f)],
                           **elsewhere_of(files)})

    # Non-DSO modes are scanned on EVERY model — an S30 Pro shoots Lunar too,
    # and "backup-first" means whatever is on the card gets offered, not just
    # the modes the model is marketed on (1.3.0 review finding).
    for src_name, dest_name in SEESTAR_NON_DSO_MAP:
        src = os.path.join(myworks, src_name)
        if not os.path.isdir(src):
            continue
        consumed.add(src_name)
        # _photo modes save JPEG siblings next to the FITs — back those up
        # too, or the SAFE gate could never honestly clear the folder.
        exts = ((".mp4", ".avi", ".mov") if src_name.endswith("_video")
                else (".fit", ".jpg", ".jpeg"))
        files = []
        for fn in sorted(_cam_listdir(src, "Seestar")):
            if fn.lower().endswith(exts) and "_thn" not in fn.lower():
                fe = fentry(os.path.join(src, fn))
                if fe:
                    files.append(fe)
        if files:
            non_dso.append({"src": src, "src_name": src_name, "dest_name": dest_name,
                            "files": files, "new": [f for f in files if is_new(f)],
                            **elsewhere_of(files)})

    # Anything else in MyWorks is data this tool does NOT understand — a new
    # firmware folder, a wide-camera product, a stack-only project. Never be
    # silent about it: it is on the camera and NOT backed up by this tool.
    unhandled = []
    for entry in entries:
        if entry in consumed or entry.startswith("._") or entry == ".DS_Store":
            continue
        if entry.startswith(".") and not entry.endswith("_sub"):
            continue   # hidden system folders; a dot-named "_sub" IS reported
        epath = os.path.join(myworks, entry)
        if os.path.isdir(epath):
            n = 0
            for _r, _dd, fnames in os.walk(epath, onerror=walk_errors.append):
                n += sum(1 for fn in fnames
                         if not fn.startswith(".") and not fn.startswith("._"))
            unhandled.append({"name": entry + "/", "files": n})
        else:
            unhandled.append({"name": entry, "files": 1})
    for entry, n in orphan_notes:
        unhandled.append({"name": f"{entry}/ (JPEGs with no FIT beside them — the only "
                                  f"copy; bin them with discard… on that row)",
                          "files": n})

    try:
        u = shutil.disk_usage(vol)
        disk = {"total": u.total, "used": u.total - u.free, "free": u.free}
    except OSError:
        disk = None
    return {"device": "seestar", "volume": vol, "model": model, "camera": camera,
            "dest": dest_root, "targets": targets, "panel_sets": panel_sets,
            "non_dso": non_dso, "relpaths": relset, "disk": disk,
            "other": other.summary() if other else None,
            "unhandled": unhandled, "identityGuessed": guessed, "incomplete": bool(walk_errors),
            "extra_volumes": seestar_extra_volumes(vol)}


def _seestar_ledger_add(state, f, vol, camera, kind, target, display, dest_dir,
                        sha, day=None, exposure=None, night=None, sub_count=None):
    entry = {
        "filename": f["filename"], "size": f["size"], "sha256": sha,
        "origin": "import", "device": "seestar", "target": target,
        "displayName": display, "sourceType": kind, "camera": camera,
        "scope": camera.replace("ZWO ", ""),
        "exposureSeconds": exposure, "night": night, "dayNumber": day,
        "importedAt": now_stamp(), "dest": dest_dir, "verifiedAtImport": True,
    }
    mt = f.get("mtime")
    if mt is None:
        try:
            mt = os.path.getmtime(f["path"])
        except (OSError, KeyError):
            mt = None
    if mt is not None:
        entry["cameraMtime"] = mt   # what "these bytes" meant at import (H4)
    if sub_count is not None:
        entry["subCount"] = sub_count   # the Seestar's running N for a stack
    state.add_file(f["relpath"], **entry)


_STACK_N_RE = re.compile(r"^Stacked_(\d+)_")

def _stack_n(filename):
    m = _STACK_N_RE.match(filename)
    return int(m.group(1)) if m else None

_STACK_SESSION_RE = re.compile(r"_(\d+(?:\.\d+)?)s_([A-Za-z0-9]+)_(\d{8}-\d{6})")

def _stack_info(filename):
    """(n, session, stamp, night) for a Stacked_N_… name, or None. `session`
    is (exposure, filter) from the name when the camera writes them."""
    n = _stack_n(filename)
    if n is None:
        return None
    m = _STACK_SESSION_RE.search(filename)
    sess = (m.group(1), m.group(2).upper()) if m else None
    st = _SEESTAR_STAMP_RE.search(filename)
    stamp = (st.group(1) + "-" + st.group(2)) if st else None
    return (n, sess, stamp, _seestar_file_night(filename) or "")

def _stack_supersedes(newer, older):
    """True only when stack `newer` is a CONTINUATION of `older`: same night,
    same exposure and filter, a higher N AND a later stamp. Anything else —
    a filter change, a restarted stack whose N began again, a missing stamp —
    is a separate session with its own keeper (1.4.3 review BLOCKER H6: the
    old "highest N tonight" rule dropped a second session's stack and then
    cleared the camera's only copy of it)."""
    a, b = _stack_info(newer), _stack_info(older)
    if not a or not b:
        return False
    return (a[3] == b[3] and a[1] == b[1] and a[0] > b[0]
            and a[2] is not None and b[2] is not None and a[2] > b[2])

def seestar_stack_keepers(stacks):
    """Every stack that no other stack in the list supersedes — one keeper
    per stacking SESSION (1.4.3; was one per night in 1.3.1). Returns
    [(night, n, stack_dict)] in night-then-time order. A stack with no
    parseable name is always kept."""
    out = []
    for s in stacks:
        info_ = _stack_info(s["filename"])
        if info_ is None:
            continue
        if any(_stack_supersedes(o["filename"], s["filename"]) for o in stacks if o is not s):
            continue
        out.append((info_[3], info_[0], s, info_[2] or ""))
    out.sort(key=lambda x: (x[0], x[3], x[1]))
    return [(night, n, s) for night, n, s, _st in out]

def _mtime_close(a, b):
    """Camera mtimes compared across mounts. FAT-family cards store local
    time, so a DST change or travel shifts every mtime by a whole number of
    quarter-hours — that is the same file. A re-saved file differs by an
    arbitrary amount."""
    try:
        d = abs(float(a) - float(b))
    except (TypeError, ValueError):
        return True
    if d <= 2:
        return True
    q = d % 900
    return d <= 14 * 3600 + 2 and (q <= 2 or q >= 898)

def _camera_changed(e, mtime):
    """The ledger row was written from different bytes than the camera now
    holds at this path (same size, re-saved — H4). Rows from before 1.4.3
    carry no camera mtime and are not judged."""
    return bool(e) and e.get("cameraMtime") is not None and mtime is not None \
        and not _mtime_close(e["cameraMtime"], mtime)

_SEESTAR_STAMP_RE = re.compile(r"(20\d{6})-(\d{6})")

def _seestar_file_night(filename):
    """Observing night for a Seestar file, parsed from the timestamp in its
    name (bare-stamp and Light_-prefixed firmware forms both carry one)."""
    m = _SEESTAR_STAMP_RE.search(filename)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return observing_night(dt)

def _seestar_day_number(state, dest_project_dir, day_label, target,
                        incoming_files=None, camera=None, by_display=False):
    n = 1
    while os.path.isdir(os.path.join(dest_project_dir, f"{day_label} Day {n}")):
        n += 1
    day = max(n, state.max_day_number(target, device="seestar",
                                      camera=camera,
                                      by_display=by_display) + 1)
    # Night continuation (Brett, 2026-08-18): a resumed/interrupted import must
    # land in the SAME night's folder, not fragment one night across Days —
    # same rule the ASIAir path has always had.
    if incoming_files:
        nights = {_seestar_file_night(f["filename"]) for f in incoming_files}
        nights.discard(None)
        prev_dir = os.path.join(dest_project_dir, f"{day_label} Day {day - 1}")
        if nights and day > 1 and os.path.isdir(prev_dir):
            for fname in os.listdir(prev_dir):
                if _seestar_file_night(fname) in nights:
                    return day - 1
    return day

def _sub_meta(path):
    """EXPTIME/DATE-OBS for a Seestar sub (names carry no metadata)."""
    try:
        h = get_fits().getheader(path)
        exp = h.get("EXPTIME")
        d = str(h.get("DATE-OBS", ""))[:19]
        dt = datetime.strptime(d, "%Y-%m-%dT%H:%M:%S") if d else None
        return (float(exp) if exp is not None else None,
                observing_night(dt) if dt else None)
    except Exception:
        return None, None


def run_seestar_import(state, scan_s, args, only_targets=None):
    get_fits()      # astropy first, before anything is copied (1.5.4, as run_import)
    dry_run = args.dry_run
    checksum = not args.no_checksum
    vol, camera, model = scan_s["volume"], scan_s["camera"], scan_s["model"]
    dest_root = scan_s["dest"]
    scope_name = camera.replace("ZWO ", "")
    totals = {"targets": 0, "files": 0}
    receipt_sessions = []
    cleanup = []   # (label, [dirs], all_relpaths_for_safety)
    watch = _UnplugWatch(vol, f"Seestar {model}")   # the camera stopped answering? (1.7.1 review)

    if not dry_run:
        os.makedirs(dest_root, exist_ok=True)
    info(f"Seestar: {model} — destination {dest_root}")
    for u in scan_s.get("unhandled", []):
        warn(f"On camera but NOT handled by this tool (left untouched): "
             f"{u['name']} — {u['files']} file(s)")
    for xv in scan_s.get("extra_volumes", []):
        warn(f"Another Seestar is mounted at {xv} — one camera at a time: "
             f"this run covers only {vol}. Import it after a swap.")
    emit("run-start", device="seestar", targets=len([t for t in scan_s['targets'] if t['new']]))
    _say_elsewhere(scan_s)

    # ── DSO projects (non-MW) ────────────────────────────────────────────
    for t in scan_s["targets"]:
        if watch.gone:
            break
        if t["is_mw"] or t["skipped"]:
            continue
        if only_targets is not None and t["name"] not in only_targets:
            continue
        if not t["new"] and not t["new_stacks"]:
            continue
        display = seestar_display(state, t["project_name"], ask=not dry_run, dry_run=dry_run)
        dest_project_dir = os.path.join(dest_root, display)
        # rename raw-named legacy folder
        old_dest = os.path.join(dest_root, t["project_name"])
        if display != t["project_name"] and os.path.isdir(old_dest) \
                and not os.path.isdir(dest_project_dir) and not dry_run:
            shutil.move(old_dest, dest_project_dir)
            success(f"Renamed: {t['project_name']} → {display}")

        totals["targets"] += 1
        print("───────────────────────────────────────────────────────────────")
        emit("phase", name="target", target=display, files=len(t["new"]))
        info(f"Seestar target: {display}")
        manifest = os.path.join(dest_project_dir, ".imported_files")
        # One Day folder per OBSERVING NIGHT (1.4.3): an import that brings
        # two nights of subs files them as two Days, as HOW-IT-WORKS always
        # promised (review S7) — the numbering still continues a resumed night.
        by_night = {}
        for f in t["new"]:
            by_night.setdefault(_seestar_file_night(f["filename"]) or "", []).append(f)
        day = _seestar_day_number(state, dest_project_dir, t["sub_name"], t["name"],
                                  incoming_files=t["new"], camera=camera)
        day_dirname = f"{t['sub_name']} Day {day}"
        dest_day = os.path.join(dest_project_dir, day_dirname)
        verified = 0
        stacks_copied = 0
        last_day = 0
        for night_key in sorted(by_night):
            group = by_night[night_key]
            day = _seestar_day_number(state, dest_project_dir, t["sub_name"], t["name"],
                                      incoming_files=group, camera=camera)
            if day <= last_day:
                day = last_day + 1      # dry run: the earlier night's folder isn't made
            last_day = day
            day_dirname = f"{t['sub_name']} Day {day}"
            dest_day = os.path.join(dest_project_dir, day_dirname)
            info(f"{len(group)} new light frame(s)"
                 + (f" from {night_key}" if night_key and len(by_night) > 1 else "")
                 + f" → {day_dirname}")
            if dry_run:
                log(f"[dry-run] Would copy {len(group)} frame(s)")
                continue
            os.makedirs(dest_day, exist_ok=True)
            done = n_ok = 0
            for f in group:
                try:
                    sha, _size = copy_file_verified(f["path"],
                                                    os.path.join(dest_day, f["filename"]),
                                                    checksum=checksum)
                    exp, night = _sub_meta(f["path"])
                    _seestar_ledger_add(state, f, vol, camera, "sub", t["name"],
                                        display, dest_day, sha, day=day,
                                        exposure=exp, night=night)
                    with open(manifest, "a") as mf:
                        mf.write(f["filename"] + "\n")
                    verified += 1
                    n_ok += 1
                    watch.ok()
                except Exception as e:
                    warn(f"Copy FAILED for {f['filename']}: {e}")
                    if watch.failed(e):
                        break
                done += 1
                show_progress(done, len(group))
            success(f"Copied and verified {n_ok} light frame(s) to {day_dirname}")
            if watch.gone:
                break

        # Stacks: one keeper per stacking SESSION (1.4.3; per night since
        # 1.3.1), and the archive is never pruned. Before 1.3.1 the importer
        # kept only the single highest Stacked_N and DELETED every other stack
        # at the destination on filename inequality. Deletion is Brett's hand;
        # this tool only ever adds.
        keepers = seestar_stack_keepers(t["stacks"])
        best_count = max([n for _night, n, _s in keepers], default=-1)
        superseded_here = []   # archived same-night stacks now outranked
        if keepers:
            for night, n, best in keepers:
                info(f"Stack for {night or 'unknown night'}: "
                     f"{best['filename']} ({n} subs)")
            if not dry_run:
                os.makedirs(dest_project_dir, exist_ok=True)
            for night, n, best in keepers:
                if dry_run or watch.gone:
                    continue
                if best.get("other") and state.is_imported(best["relpath"], best["size"], camera) != "yes":
                    continue        # the other computer holds it, verified (1.7.1): not copied here
                dst = os.path.join(dest_project_dir, best["filename"])
                # Re-copy when the CAMERA's stack changed since it was
                # ledgered — the S50 Pro re-saves its stack after a session
                # (first light, 2026-09-05). Atomic overwrite, re-verified.
                if not os.path.isfile(dst) or \
                        state.is_imported(best["relpath"], best["size"], camera) != "yes" \
                        or _camera_changed(state.file_entry(best["relpath"], camera),
                                           best.get("mtime")):
                    try:
                        sha, _sz = copy_file_verified(best["path"], dst, checksum=checksum)
                        _seestar_ledger_add(state, best, vol, camera, "stack",
                                            t["name"], display, dest_project_dir, sha,
                                            day=day, night=night or None, sub_count=n)
                        stacks_copied += 1
                        success(f"Copied stacked .fit for {night or 'unknown night'} ({n} subs)")
                    except Exception as e:
                        warn(f"Stacked copy failed: {e}")
                # The stack's JPG rides along VERIFIED and LEDGERED — an
                # unledgered file would (rightly) block the SAFE gate forever
                jpg = os.path.splitext(best["path"])[0] + ".jpg"
                if os.path.isfile(jpg):
                    jdst = os.path.join(dest_project_dir, os.path.basename(jpg))
                    try:
                        jf = {"path": jpg, "relpath": _rel(jpg, vol),
                              "filename": os.path.basename(jpg),
                              "size": os.path.getsize(jpg)}
                        if state.is_imported(jf["relpath"], jf["size"], camera) != "yes" \
                                or not os.path.isfile(jdst):
                            sha, _sz = copy_file_verified(jpg, jdst, checksum=checksum)
                            _seestar_ledger_add(state, jf, vol, camera, "stack-jpg",
                                                t["name"], display,
                                                dest_project_dir, sha, day=day,
                                                night=night or None, sub_count=n)
                    except Exception as e:
                        warn(f"Stack JPG copy failed: {e}")
                # An archived stack this one CONTINUES (same session, later,
                # higher N): report it, never touch it.
                for old in os.listdir(dest_project_dir):
                    if not old.endswith(".fit") or old == best["filename"]:
                        continue
                    if _stack_supersedes(best["filename"], old):
                        superseded_here.append((old, best["filename"]))
            if superseded_here and not dry_run:
                for old, newer in superseded_here:
                    log(f"Superseded stack left in place: {old} (same night as {newer})")
                info("Stacks a later one continues are never deleted by an import. "
                     "Review them with --tidy-stacks.")

        if not dry_run and (verified > 0 or stacks_copied > 0):
            state.history_event("import", device="seestar", target=t["name"],
                                displayName=display, scope=scope_name,
                                frames=verified,
                                dayFolder=dest_day if t["new"] else None)
            state.save_ledger()
            receipt_sessions.append({
                "targetDisplayName": display, "seestarProjectName": t["project_name"],
                "isMosaic": "_mosaic" in t["project_name"], "dayNumber": day,
                "framesCopied": verified, "stackedCount": max(best_count, 0),
                "stacks": [{"night": night or None, "subCount": n,
                            "filename": best["filename"]} for night, n, best in keepers],
                "fitsFolderPath": dest_day if t["new"] else dest_project_dir})
            # banner/receipt semantics: subs count as "frames"; a stack-only
            # import counts its stacks so the run never reports 0 files
            totals["files"] += verified if verified else stacks_copied
            dirs = ([t["sub_dir"]] if t["sub_dir"] else []) \
                + ([t["project_dir"]] if t["project_dir"] else [])
            cleanup.append((display, dirs, True))   # DSO: keep-highest applies
        print()

    # ── Milky Way sessions (paired to simultaneous DSO) ──────────────────
    mw_common = DSO_NAMES.get("MilkyWay", "Milky Way Core")
    dso_anchors = []   # (epoch_dt, project_name) from ALL source stacks
    for t in scan_s["targets"]:
        if t["is_mw"]:
            continue
        for s in t["stacks"]:
            st = _stamp(s["filename"])
            dt = _stamp_dt(st) if st else None
            if dt:
                dso_anchors.append((dt, t["project_name"].split("_mosaic")[0]))

    def nearest_dso(dt):
        best, bestdiff = "", None
        for adt, name in dso_anchors:
            diff = abs((adt - dt).total_seconds())
            if bestdiff is None or diff < bestdiff:
                bestdiff, best = diff, name
        return best if (bestdiff is not None and bestdiff <= MW_PAIR_TOLERANCE) else ""

    for t in scan_s["targets"]:
        if watch.gone:
            break
        if not t["is_mw"] or t["skipped"]:
            continue
        if only_targets is not None and t["name"] not in only_targets:
            continue
        anchors = []   # (dt, stamp, keeper_file)
        for s in t["stacks"]:
            st = _stamp(s["filename"])
            dt = _stamp_dt(st) if st else None
            if dt:
                anchors.append((dt, st, s))
        anchors.sort(key=lambda a: a[0])
        buckets = [[] for _ in range(len(anchors) + 1)]
        open_max = None
        for f in t["new"]:
            st = _stamp(f["filename"])
            dt = _stamp_dt(st) if st else None
            idx = len(anchors)
            if dt:
                for i, (adt, _s, _k) in enumerate(anchors):
                    if adt >= dt:
                        idx = i
                        break
                if idx == len(anchors) and (open_max is None or dt > open_max[0]):
                    open_max = (dt, st)
            buckets[idx].append(f)

        mw_verified_total = 0
        for si, bucket in enumerate(buckets):
            if not bucket:
                continue
            if si < len(anchors):
                a_dt, a_stamp, keeper = anchors[si]
            else:
                a_dt, a_stamp, keeper = (open_max or (None, None)) + (None,) \
                    if open_max else (None, None, None)
            dso = nearest_dso(a_dt) if a_dt else ""
            display = f"{mw_common} - {dso}" if dso else mw_common
            prefix = f"MilkyWay_{dso}_" if dso else "MilkyWay_"
            dest_project_dir = os.path.join(dest_root, display)
            # Same ledger-aware, night-continuing numbering as DSO subs —
            # a yanked cable or an archived folder must not fragment or
            # restart a Milky Way night (1.3.0 review finding). MW entries
            # share the target "MilkyWay*", so scope by display folder.
            day = _seestar_day_number(state, dest_project_dir, display,
                                      display, incoming_files=bucket,
                                      camera=camera, by_display=True)
            day_dirname = f"{display} Day {day}"
            dest_day = os.path.join(dest_project_dir, day_dirname)
            print("───────────────────────────────────────────────────────────────")
            info(f"Milky Way: {display}" + (f" (paired, session {a_stamp})" if dso else ""))
            if not dso:
                warn(f"No DSO match within {MW_PAIR_TOLERANCE}s — filing as {mw_common}")
            if dry_run:
                log(f"[dry-run] Would copy {len(bucket)} frame(s) → {day_dirname}")
                continue
            os.makedirs(dest_day, exist_ok=True)
            manifest = os.path.join(dest_project_dir, ".imported_files")
            done = verified = 0
            for f in bucket:
                st = _stamp(f["filename"]) or f["filename"]
                try:
                    sha, _sz = copy_file_verified(
                        f["path"], os.path.join(dest_day, f"{prefix}{st}.fit"),
                        checksum=checksum)
                    _seestar_ledger_add(state, f, vol, camera, "mw", t["name"],
                                        display, dest_day, sha, day=day,
                                        night=observing_night(_stamp_dt(_stamp(f["filename"]))))
                    with open(manifest, "a") as mf:
                        mf.write(f["filename"] + "\n")
                    verified += 1
                    watch.ok()
                except Exception as e:
                    warn(f"MW copy FAILED {f['filename']}: {e}")
                    if watch.failed(e):
                        break
                done += 1
                show_progress(done, len(bucket), label="Milky Way")
            success(f"Copied and verified {verified} Milky Way frame(s) → {day_dirname}")
            mw_verified_total += verified
            if keeper is not None and not watch.gone:
                kdst = os.path.join(dest_project_dir, f"{prefix}{a_stamp}.fit")
                if not os.path.isfile(kdst) or \
                        state.is_imported(keeper["relpath"], keeper["size"], camera) != "yes":
                    try:
                        sha, _sz = copy_file_verified(keeper["path"], kdst, checksum=checksum)
                        _seestar_ledger_add(state, keeper, vol, camera, "mw-stack",
                                            t["name"], display, dest_project_dir, sha, day=day)
                        success(f"Copied stacked keeper → {os.path.basename(kdst)}")
                    except Exception as e:
                        warn(f"Keeper copy failed: {e}")
                kjpg = os.path.splitext(keeper["path"])[0] + ".jpg"
                if os.path.isfile(kjpg):
                    kjdst = os.path.join(dest_project_dir, f"{prefix}{a_stamp}.jpg")
                    try:
                        jf = {"path": kjpg, "relpath": _rel(kjpg, vol),
                              "filename": os.path.basename(kjpg),
                              "size": os.path.getsize(kjpg)}
                        if state.is_imported(jf["relpath"], jf["size"], camera) != "yes" \
                                or not os.path.isfile(kjdst):
                            sha, _sz = copy_file_verified(kjpg, kjdst, checksum=checksum)
                            _seestar_ledger_add(state, jf, vol, camera, "mw-jpg",
                                                t["name"], display,
                                                dest_project_dir, sha, day=day)
                    except Exception as e:
                        warn(f"MW JPG copy failed: {e}")
            if verified:
                state.history_event("import", device="seestar", target=t["name"],
                                    displayName=display, scope=scope_name,
                                    frames=verified, pairedDso=dso, dayFolder=dest_day)
                state.save_ledger()
                receipt_sessions.append({
                    "targetDisplayName": display, "seestarProjectName": t["name"],
                    "isMilkyWay": True, "pairedDso": dso, "dayNumber": day,
                    "framesCopied": verified, "fitsFolderPath": dest_day})
                totals["files"] += verified
        if mw_verified_total:
            totals["targets"] += 1
            dirs = [t["sub_dir"]] + ([t["project_dir"]] if t["project_dir"] else [])
            # MW dirs hold one keeper PER SESSION — never exempt "superseded"
            # stacks there (pass-2 BLOCKER: an unledgered lower-N keeper is a
            # different night's only copy, not a disposable duplicate)
            cleanup.append((f"Milky Way (paired) ← {t['sub_name']}", dirs, False))

    # ── JPEG riders (per-sub previews — S50 Pro first light, 2026-09-05) ──
    # The S50 Pro writes a JPEG beside every sub. They back up like any
    # frame — verified, ledgered, filed beside their sibling FIT — including
    # CATCH-UP for fits imported before this existed (ledger sibling lookup
    # supplies the right Day folder, so a later night can't misfile them).
    cleanup_labels = {c[0] for c in cleanup}
    mw_common_j = DSO_NAMES.get("MilkyWay", "Milky Way Core")
    for t in scan_s["targets"]:
        if watch.gone:
            break
        if t["skipped"] or not t.get("new_jpgs"):
            continue
        if only_targets is not None and t["name"] not in only_targets:
            continue
        display = seestar_display(state, t["project_name"], ask=False)
        print("───────────────────────────────────────────────────────────────")
        info(f"JPEG previews: {display} — {len(t['new_jpgs'])} new file(s)")
        if dry_run:
            log(f"[dry-run] Would copy {len(t['new_jpgs'])} JPEG(s) beside their FITs")
            continue
        done = jverified = 0
        for jf in t["new_jpgs"]:
            done += 1
            sib = state.file_entry(os.path.splitext(jf["relpath"])[0] + ".fit", camera)
            if not sib or not sib.get("dest"):
                warn(f"No imported sibling FIT for {jf['filename']} — left on camera")
                continue
            jname = jf["filename"]
            if sib.get("sourceType") == "mw":
                st = _stamp(jf["filename"]) or os.path.splitext(jf["filename"])[0]
                disp = sib.get("displayName") or mw_common_j
                dso = (disp[len(mw_common_j) + 3:]
                       if disp.startswith(mw_common_j + " - ") else "")
                jname = f"MilkyWay_{dso}_{st}.jpg" if dso else f"MilkyWay_{st}.jpg"
            try:
                _confine(sib["dest"], "a JPEG preview copy")
                os.makedirs(sib["dest"], exist_ok=True)
                sha, _sz = copy_file_verified(jf["path"],
                                              os.path.join(sib["dest"], jname),
                                              checksum=checksum)
                _seestar_ledger_add(
                    state, jf, vol, camera,
                    "mw-jpg" if sib.get("sourceType") == "mw" else "sub-jpg",
                    t["name"], sib.get("displayName") or display,
                    sib["dest"], sha, day=sib.get("dayNumber"),
                    night=_seestar_file_night(jf["filename"]))
                jverified += 1
                watch.ok()
            except Exception as e:
                warn(f"JPEG copy FAILED {jf['filename']}: {e}")
                if watch.failed(e):
                    break
            show_progress(done, len(t["new_jpgs"]), label="JPEGs")
        if jverified:
            success(f"Copied and verified {jverified} JPEG preview(s) beside their FITs")
            state.save_ledger()
            label = (f"Milky Way (paired) ← {t['sub_name']}" if t.get("is_mw")
                     else display)
            if label not in cleanup_labels:
                dirs = ([t["sub_dir"]] if t["sub_dir"] else []) \
                    + ([t["project_dir"]] if t["project_dir"] else [])
                cleanup.append((label, dirs, not t.get("is_mw")))
                cleanup_labels.add(label)
            if not t["new"] and not t.get("new_stacks"):
                # a jpg-only catch-up run still reports what it did
                totals["files"] += jverified
                state.history_event("import", device="seestar", target=t["name"],
                                    displayName=display, scope=scope_name,
                                    frames=jverified, jpegs=True)
        print()

    # ── Mosaic panels ─────────────────────────────────────────────────────
    for ps in scan_s["panel_sets"]:
        if watch.gone:
            break
        if only_targets is not None and ps["mosaic_name"].split("_mosaic")[0] not in only_targets:
            continue
        if not ps["new"]:
            continue
        display = seestar_display(state, ps["mosaic_name"], ask=not dry_run, dry_run=dry_run)
        dest_project_dir = os.path.join(dest_root, display)
        dest_panels = os.path.join(dest_project_dir, "panels")
        print("───────────────────────────────────────────────────────────────")
        info(f"Mosaic panels: {display} — {len(ps['new'])} new panel file(s)")
        if dry_run:
            log("[dry-run] Would copy panels to panels/")
            continue
        os.makedirs(dest_panels, exist_ok=True)
        manifest = os.path.join(dest_project_dir, ".imported_panels")
        done = verified = 0
        for f in ps["new"]:
            try:
                sha, _sz = copy_file_verified(f["path"],
                                              os.path.join(dest_panels, f["filename"]),
                                              checksum=checksum)
                _seestar_ledger_add(state, f, vol, camera, "panel",
                                    ps["mosaic_name"].split("_mosaic")[0],
                                    display, dest_panels, sha,
                                    night=observing_night(_stamp_dt(_stamp(f["filename"]))))
                with open(manifest, "a") as mf:
                    mf.write(f["filename"] + "\n")
                verified += 1
                watch.ok()
            except Exception as e:
                warn(f"Panel copy FAILED {f['filename']}: {e}")
                if watch.failed(e):
                    break
            done += 1
            show_progress(done, len(ps["new"]), label="Panels")
        success(f"Copied and verified {verified} mosaic panel(s) to panels/")
        if verified:
            state.history_event("import", device="seestar",
                                target=ps["mosaic_name"].split("_mosaic")[0],
                                displayName=display, scope=scope_name,
                                frames=verified, panels=True)
            state.save_ledger()
            totals["files"] += verified
            cleanup.append((f"{display} (panels)", [ps["pt_dir"]], False))
        print()

    # ── Non-DSO modes (Lunar/Solar/Planetary/Scenery), every model ───────
    for nd in scan_s["non_dso"]:
        if watch.gone:
            break
        if not nd["new"]:
            continue
        if only_targets is not None and nd["dest_name"] not in only_targets \
                and nd["src_name"] not in only_targets:
            continue   # panel tick / --targets governs these too — either
            #            the destination name ("Lunar") or the camera folder
            #            name ("Lunar_photo") selects a mode
        dest_mode = os.path.join(dest_root, nd["dest_name"])
        print("───────────────────────────────────────────────────────────────")
        info(f"{nd['dest_name']}: {len(nd['new'])} new file(s)")
        if dry_run:
            continue
        os.makedirs(dest_mode, exist_ok=True)
        manifest = os.path.join(dest_mode, ".imported_files")
        verified = 0
        for f in nd["new"]:
            try:
                sha, _sz = copy_file_verified(f["path"],
                                              os.path.join(dest_mode, f["filename"]),
                                              checksum=checksum)
                _seestar_ledger_add(state, f, vol, camera, "media",
                                    nd["dest_name"], nd["dest_name"], dest_mode, sha)
                with open(manifest, "a") as mf:
                    mf.write(f["filename"] + "\n")
                verified += 1
                watch.ok()
            except Exception as e:
                warn(f"{nd['dest_name']} copy FAILED {f['filename']}: {e}")
                if watch.failed(e):
                    break
        success(f"Copied and verified {verified} {nd['dest_name']} file(s)")
        if verified:
            totals["files"] += verified
            state.save_ledger()
            cleanup.append((nd["dest_name"], [nd["src"]], False))

    # ── Receipt (per Seestar scope) ───────────────────────────────────────
    if not dry_run and receipt_sessions:
        receipt = {"version": 1, "source": "seestar-import", "telescope": scope_name,
                   "importedAt": now_stamp(), "sessions": receipt_sessions}
        rdir = os.path.join(RECEIPT_BASE, scope_name)
        _confine(rdir, "the AstroLog receipt")
        os.makedirs(rdir, exist_ok=True)
        rpath = _unique_receipt_path(rdir, f"seestar-{receipt['importedAt']}")
        _atomic_write_json(rpath, receipt)
        success(f"AstroLog receipt saved → {scope_name}/{os.path.basename(rpath)}")

    if watch.gone:
        totals["stoppedEarly"] = True
        warn(f"Import stopped early: the Seestar stopped answering. {totals['files']} file(s) were "
             f"copied and verified before that; nothing else was marked imported. Plug it back in "
             f"and run the import again.")
    if not dry_run:
        state.save_ledger()
        if not watch.gone:          # no clear is offered on a camera that has gone
            seestar_safe_cleanup(state, scan_s, cleanup)
        state.publish_mirror()
    emit("run-done", device="seestar", targets=totals["targets"], files=totals["files"],
         **({"stoppedEarly": True} if watch.gone else {}))
    return totals


def _seestar_unproven_files(state, vol, dirs, exempt_superseded=True, camera=None,
                            collect=None):
    """Files under `dirs` (on-camera paths) that the ledger cannot PROVE are
    backed up — the every-file SAFE rule. Proven means: a verified ledger row
    for THIS camera (1.4.3, H1), at the file's current size, written from
    these bytes (the camera mtime recorded at import still matches — a stack
    re-saved in place at the same size is NOT proven, H4).

    Always exempt: camera thumbnails (_thn) and macOS litter (._*, .DS_Store).
    Only where `exempt_superseded` (DSO project dirs): a stack that a verified
    stack in the same directory CONTINUES — same night, exposure and filter, a
    higher N and a later stamp (1.4.3, H6; a second session's stack is its own
    keeper). Its JPG sibling is exempt on the same terms. MW dirs hold one
    keeper PER SESSION, so they never exempt. A per-sub JPEG preview beside a
    proven FIT in a _sub folder is exempt (1.4.2).

    `collect`, if a list, receives the path of every file judged proven or
    exempt — the SAFE clear deletes exactly those (H3). Returns
    (unproven_names, proven_bytes)."""
    if camera is None:
        try:
            camera = seestar_model(vol)[1]
        except Exception:
            camera = None
    unproven, proven_bytes = [], 0
    twin_cache = {}

    def ok(p, size):
        nonlocal proven_bytes
        proven_bytes += size or 0
        if collect is not None:
            collect.append(p)

    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        verified_stacks = {}   # root -> [filename] of VERIFIED, unchanged stacks
        if exempt_superseded:
            for root, _dd, fnames in os.walk(d):
                for fn in fnames:
                    if _stack_n(fn) is None or not fn.lower().endswith(".fit"):
                        continue
                    p = os.path.join(root, fn)
                    e = state.file_entry(_rel(p, vol), camera)
                    if e is None or not e.get("verifiedAtImport"):
                        continue
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    if e.get("size") != st.st_size or _camera_changed(e, st.st_mtime):
                        continue
                    verified_stacks.setdefault(root, []).append(fn)
        for root, _dd, fnames in os.walk(d):
            for fn in fnames:
                low = fn.lower()
                p = os.path.join(root, fn)
                if "_thn" in low or fn.startswith("._") or fn == ".DS_Store":
                    if collect is not None:
                        collect.append(p)   # thumbnails + macOS litter, not data
                    continue
                try:
                    st = os.stat(p)
                    size, mtime = st.st_size, st.st_mtime
                except OSError:
                    # listed a moment ago, unreadable now: nothing can prove
                    # it, whatever a later stack says (1.7.1 review)
                    unproven.append(fn)
                    continue
                if exempt_superseded:
                    stem = fn[:-4] if low.endswith((".fit", ".jpg")) else fn
                    if _stack_n(stem) is not None and any(
                            _stack_supersedes(w, stem + ".fit")
                            for w in verified_stacks.get(root, [])):
                        ok(p, size)   # a verified later stack continues it
                        continue
                if (not SEESTAR_IMPORT_SUB_JPEGS and low.endswith((".jpg", ".jpeg"))
                        and os.path.basename(root.rstrip(os.sep)).endswith("_sub")
                        and _jpeg_twin_proven(state, vol, root, fn, twin_cache, camera)):
                    # a per-sub PREVIEW of a proven frame — not data. Only in a
                    # target's _sub folder: stack JPGs and Solar/Lunar/... JPGs
                    # are imported as data and must prove themselves (review
                    # BLOCKER: a failed mode-JPEG copy was otherwise cleared)
                    ok(p, size)
                    continue
                e = state.file_entry(_rel(p, vol), camera)
                if e is None or not e.get("verifiedAtImport") or e.get("size") != size \
                        or _camera_changed(e, mtime):
                    unproven.append(fn)
                else:
                    ok(p, size)
    return unproven, proven_bytes


def _jpeg_twin_proven(state, vol, root, fn, cache=None, camera=None):
    """1.4.2 rule: a JPEG is a regenerable PREVIEW, not data, when a FIT with
    the same stem sits in the same folder and that FIT is ledger-verified at
    its current size, for this camera. A JPEG with no proven twin is the only
    copy of something, so it still has to be backed up itself. The twin is
    found by listing the folder (real names — macOS disks are
    case-insensitive, the ledger's keys are not)."""
    cache = {} if cache is None else cache
    if root not in cache:
        stems = {}
        try:
            for name in os.listdir(root):
                b, ext = os.path.splitext(name)
                if ext.lower() in (".fit", ".fits") and not name.startswith("._"):
                    stems.setdefault(b, name)
        except OSError:
            pass
        cache[root] = stems
    twin = cache[root].get(os.path.splitext(fn)[0])
    if not twin:
        return False
    tp = os.path.join(root, twin)
    te = state.file_entry(_rel(tp, vol), camera)
    try:
        st = os.stat(tp)
    except OSError:
        return False
    return bool(te and te.get("verifiedAtImport") and te.get("size") == st.st_size
                and not _camera_changed(te, st.st_mtime))


def seestar_safe_cleanup(state, scan_s, cleanup_candidates):
    """SAFE-aware cleanup (Brett's chosen model): only offer source folders in
    which EVERY file is ledger-verified. Default No.

    "Every file" means every file — including JPEGs and anything with an
    extension this tool has never heard of (see _seestar_unproven_files for
    the only exemptions). One unproven file makes the whole folder NOT SAFE,
    and the refusal NAMES the files instead of going quiet (pass-2 finding).

    The answer can come an hour later from the panel, so after a Yes the
    camera's identity and every folder are CHECKED AGAIN, and only the files
    that pass that second check are deleted — never a blind rmtree of a
    folder that may since hold something else (1.4.3 review finding H3).
    Returns the number of folders cleared."""
    vol = scan_s["volume"]
    _confine(vol, "the SAFE clear")
    camera = scan_s["camera"]
    real_mw = os.path.realpath(os.path.join(vol, "MyWorks"))
    _confine(real_mw, "the SAFE clear")          # where the deletes really land
    safe, blocked = [], []
    for label, dirs, exempt_sup in cleanup_candidates:
        dirs = [d for d in dirs if d]
        if not dirs:
            continue
        unproven, total_bytes = _seestar_unproven_files(
            state, vol, dirs, exempt_superseded=exempt_sup, camera=camera)
        if unproven:
            blocked.append((label, unproven))
        else:
            safe.append((label, dirs, total_bytes, exempt_sup))
    for label, unproven in blocked:
        shown = ", ".join(unproven[:4]) + ("…" if len(unproven) > 4 else "")
        warn(f"NOT SAFE — {label}: {len(unproven)} file(s) on camera not "
             f"proven backed up ({shown}). Folder left untouched.")
    if not safe:
        return 0
    print()
    info("These Seestar source folders are fully imported + verified (SAFE):")
    lines = []
    for label, dirs, b, _ex in safe:
        lines.append(f"  {label}  ({human_size(b)})  ← " +
                     ", ".join(os.path.basename(d.rstrip('/')) for d in dirs if d))
    for ln in lines:
        log(ln)
    warn("Deleting frees space on the Seestar. This cannot be undone.")
    scope = camera.replace("ZWO ", "")
    q = "Delete these SAFE source folders from the Seestar? [y/N] "
    if PROMPT_FN is not None:
        # the panel card must say WHAT it deletes — the log pane is not the card
        q = (f"Clear from the {scope}: every file below is backed up on this {MACHINE_LABEL} and "
             f"verified byte for byte (that is what SAFE means).\n" + "\n".join(lines)
             + "\n" + q)
    resp = safe_input(q, default="n")
    if resp.lower() != "y":
        info("Skipped — source files left on the Seestar.")
        return 0
    # ── the second check, at the moment of deletion ──
    try:
        now_camera = seestar_model(vol)[1] if os.path.isdir(os.path.join(vol, "MyWorks")) else None
    except Exception:
        now_camera = None
    if now_camera != camera:
        error(f"The camera at {vol} is no longer the {scope} that was checked "
              f"({now_camera or 'nothing readable'}). Nothing was deleted — rescan first.")
        return 0
    stamp = now_stamp()
    cleared = 0
    for label, dirs, _b, exempt_sup in safe:
        todo = []
        unproven, _pb = _seestar_unproven_files(state, vol, dirs,
                                                exempt_superseded=exempt_sup,
                                                camera=camera, collect=todo)
        if unproven:
            warn(f"NOT SAFE any more — {label}: {len(unproven)} file(s) changed or "
                 f"appeared since the check ({unproven[0]}). Folder left untouched.")
            continue
        bad = [p for p in todo
               if not os.path.realpath(p).startswith(real_mw + os.sep) or os.path.islink(p)]
        if bad:
            error(f"{label}: {_rel(bad[0], vol)} resolves outside the "
                  f"camera's MyWorks — nothing deleted here.")
            continue
        removed = []
        for p in todo:
            try:
                os.remove(p)
                removed.append(p)
            except OSError as ex:
                warn(f"Could not delete {os.path.basename(p)}: {ex}")
        # folders that now hold nothing (or only macOS litter) go too — each
        # must sit strictly inside MyWorks
        for d in dirs:
            if not os.path.isdir(d):
                continue
            for root, _dd, fns in sorted(os.walk(d), key=lambda x: -len(x[0])):
                rr = os.path.realpath(root)
                if not rr.startswith(real_mw + os.sep):
                    continue
                if all(f.startswith("._") or f == ".DS_Store" for f in fns) and \
                        not [x for x in os.listdir(root)
                             if os.path.isdir(os.path.join(root, x))]:
                    shutil.rmtree(root, ignore_errors=True)
        # flag exactly the rows whose files were just deleted (this camera only)
        gone = {_rel(p, vol) for p in removed}
        for rp, e in state.ledger["files"].items():
            if e.get("device") == "seestar" and ledger_relpath(rp) in gone \
                    and _row_camera(e) == camera and not e.get("clearedFromCamera"):
                e["clearedFromCamera"] = True
                e["clearedNoticedAt"] = stamp
                state._dirty = True
        if len(removed) == len(todo):
            cleared += 1
            success(f"Cleared {label} from the Seestar")
        else:
            warn(f"Cleared {len(removed)} of {len(todo)} file(s) of {label} — the rest "
                 f"are still on the Seestar.")
        state.history_event("seestar-cleared", target=label, files=len(removed))
    state.save_ledger()
    return cleared


def seestar_baseline(state, scan_s):
    """Record everything currently on the Seestar as imported (no copying)."""
    stamp = now_stamp()
    added = 0
    camera = scan_s["camera"]
    for t in scan_s["targets"]:
        display = seestar_display(state, t["project_name"], ask=False)
        riders = t.get("jpgs", []) if SEESTAR_IMPORT_SUB_JPEGS else []
        for f in t["files"] + t["stacks"] + riders:
            if state.file_entry(f["relpath"], camera) is None:
                state.add_file(f["relpath"], **{
                    "filename": f["filename"], "size": f["size"], "sha256": None,
                    "origin": "baseline", "device": "seestar", "target": t["name"],
                    "displayName": display, "camera": camera,
                    "scope": camera.replace("ZWO ", ""),
                    "importedAt": stamp, "baselined": True, "verifiedAtImport": False,
                })
                added += 1
    for ps in scan_s["panel_sets"]:
        for f in ps["files"]:
            if state.file_entry(f["relpath"], camera) is None:
                state.add_file(f["relpath"], **{
                    "filename": f["filename"], "size": f["size"], "sha256": None,
                    "origin": "baseline", "device": "seestar",
                    "target": ps["mosaic_name"].split("_mosaic")[0],
                    "displayName": ps["mosaic_name"], "camera": camera,
                    "scope": camera.replace("ZWO ", ""),
                    "importedAt": stamp, "baselined": True, "verifiedAtImport": False,
                })
                added += 1
    for nd in scan_s["non_dso"]:
        for f in nd["files"]:
            if state.file_entry(f["relpath"], camera) is None:
                state.add_file(f["relpath"], **{
                    "filename": f["filename"], "size": f["size"], "sha256": None,
                    "origin": "baseline", "device": "seestar", "target": nd["dest_name"],
                    "displayName": nd["dest_name"], "camera": camera,
                    "scope": camera.replace("ZWO ", ""),
                    "importedAt": stamp, "baselined": True, "verifiedAtImport": False,
                })
                added += 1
    return added


# ═══════════════════════════════════════════════════════════════════════════
# DASHBOARD (self-contained HTML, regenerated on every state-changing run)
# ═══════════════════════════════════════════════════════════════════════════
# Design follows the dataviz reference palette (validated 2026-07-25, slots 1-3
# light+dark; light aqua contrast WARN covered by visible labels + table view).
# The page inlines one DATA object matching the ledger schema — the future
# app consumes the same contract.

SCOPE_SLOT = {"Askar FRA400": 1, "Askar 107PHQ": 2,
              "Seestar S30 Pro": 3, "Seestar S30": 3,
              "Seestar S50": 3, "Seestar S50 Pro": 3}  # palette has 3 slots; all
              # Seestars share slot 3 and are told apart by name in the legend

DASHBOARD_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BrettjoAstro FITS Importer — Status</title>
<style>
.viz-root{color-scheme:light;
 --page:#f9f9f7;--surface-1:#fcfcfb;--ink:#0b0b0b;--ink-2:#52514e;--muted:#898781;
 --grid:#e1e0d9;--baseline:#c3c2b7;--ring:rgba(11,11,11,.10);
 --series-1:#2a78d6;--series-2:#eb6834;--series-3:#1baf7a;
 --seq-250:#86b6ef;--good:#0ca30c;--warning:#fab219;--serious:#ec835a;--critical:#d03b3b;}
@media (prefers-color-scheme: dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;
 --page:#0d0d0d;--surface-1:#1a1a19;--ink:#ffffff;--ink-2:#c3c2b7;--muted:#898781;
 --grid:#2c2c2a;--baseline:#383835;--ring:rgba(255,255,255,.10);
 --series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;--seq-250:#184f95;}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;
 --page:#0d0d0d;--surface-1:#1a1a19;--ink:#ffffff;--ink-2:#c3c2b7;--muted:#898781;
 --grid:#2c2c2a;--baseline:#383835;--ring:rgba(255,255,255,.10);
 --series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;--seq-250:#184f95;}
*{box-sizing:border-box;margin:0}
body{font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
.viz-root{background:var(--page);color:var(--ink);min-height:100vh;padding:28px 32px 40px}
.wrap{max-width:1060px;margin:0 auto}
h1{font-size:20px;font-weight:650}
.sub{color:var(--ink-2);margin-top:2px;font-size:13px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:20px 0 14px}
.tile{background:var(--surface-1);border:1px solid var(--ring);border-radius:10px;padding:12px 14px}
.tile .v{font-size:24px;font-weight:650;margin-top:2px}
.tile .k{color:var(--muted);font-size:12px}
.tile .s{color:var(--ink-2);font-size:12px;margin-top:2px}
.card{background:var(--surface-1);border:1px solid var(--ring);border-radius:10px;padding:16px 18px;margin:12px 0}
.card h2{font-size:13.5px;font-weight:650;margin-bottom:2px}
.card .note{color:var(--muted);font-size:12px;margin-bottom:10px}
.storage{height:10px;border-radius:5px;background:var(--grid);overflow:hidden;margin:8px 0 4px}
.storage>div{height:100%;background:var(--series-1)}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th{color:var(--muted);font-size:11.5px;text-transform:uppercase;letter-spacing:.04em;
   text-align:left;font-weight:600;padding:6px 8px;border-bottom:1px solid var(--grid)}
td{padding:7px 8px;border-bottom:1px solid var(--grid);font-size:13px}
td.num,th.num{text-align:right}
tr:last-child td{border-bottom:none}
.chip{display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--ink-2)}
.chip .dot{width:8px;height:8px;border-radius:50%}
.rowlab{display:flex;justify-content:space-between;font-size:12.5px;margin-bottom:3px}
.rowlab b{font-weight:600}.rowlab span{color:var(--ink-2)}
.hbar{height:14px;border-radius:0 4px 4px 0;margin-bottom:10px}
.events{list-style:none}
.events li{padding:6px 0;border-bottom:1px solid var(--grid);font-size:13px;display:flex;gap:10px}
.events li:last-child{border-bottom:none}
.events .t{color:var(--muted);white-space:nowrap;font-variant-numeric:tabular-nums}
svg text{font:11px system-ui,-apple-system,"Segoe UI",sans-serif;fill:var(--muted)}
.tip{position:fixed;pointer-events:none;background:var(--surface-1);border:1px solid var(--ring);
     border-radius:8px;padding:6px 9px;font-size:12px;color:var(--ink);box-shadow:0 4px 14px rgba(0,0,0,.12);
     display:none;z-index:9}
.foot{color:var(--muted);font-size:11.5px;margin-top:18px}
.stack{display:flex;height:12px;border-radius:6px;overflow:hidden;background:var(--grid);margin:5px 0 3px}
.stack>span{height:100%}
.fold{padding:10px 0;border-bottom:1px solid var(--grid)}
.fold:last-child{border-bottom:none}
.path{font:11.5px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--muted);word-break:break-all}
.verdict{font-size:12.5px;margin-top:3px;color:var(--ink-2)}
.verdict b{font-weight:600}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;margin:2px 0 6px}
</style></head>
<body class="viz-root"><div class="wrap">
<h1>BrettjoAstro FITS Importer — Status</h1>
<div class="sub" id="sub"></div>
<div class="cards" id="tiles"></div>
<div class="card" id="spaceCard"><h2 id="spaceTitle">Space on this computer</h2>
  <div class="note" id="spaceNote"></div>
  <div class="cards" id="spaceTiles" style="margin:8px 0 10px"></div>
  <div class="legend" id="spaceLegend"></div>
  <div id="spaceFolders"></div></div>
<div class="card" id="storageCard" style="display:none">
  <h2>Camera storage</h2><div class="note" id="storageNote"></div>
  <div class="storage"><div id="storageBar"></div></div>
</div>
<div class="card"><h2>Frames imported per month</h2>
  <div class="note">Light frames landed on the Mac, by capture month</div>
  <div id="monthly"></div></div>
<div class="card"><h2>Integration by rig</h2>
  <div class="note">Total exposure hours per telescope</div>
  <div id="rigs"></div></div>
<div class="card"><h2>Targets</h2>
  <div class="note" id="catNote"></div>
  <table id="targets"><thead><tr>
    <th>Target</th><th>Rig</th><th class="num">Days</th><th class="num">Frames</th>
    <th class="num">Hours</th><th class="num">Size</th><th>Backup status</th>
  </tr></thead><tbody></tbody></table></div>
<div class="card"><h2>Recent activity</h2><ul class="events" id="events"></ul></div>
<div class="foot">Regenerated automatically after every import, report, or reconcile ·
data contract: ledger v1 (this page is the seed of the future app) · verdicts refresh on
<code>--report</code> with the camera attached.</div>
</div>
<div class="tip" id="tip"></div>
<script>
const DATA = __DATA__;
const $ = (s)=>document.querySelector(s);
const esc = (s)=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmtGB = (b)=> b>=1073741824? (b/1073741824).toFixed(1)+" GB" : Math.round(b/1048576)+" MB";
const CHIP = {safe:["--good","✓","Safe to clear"], unverified:["--warning","◐","Backed up, unverified"],
              notsafe:["--serious","!","Not safe"], skipped:["--muted","–","Never-import"],
              cleared:["--muted","∅","Cleared from camera"], unknown:["--muted","·","No verdict yet"]};
$("#sub").textContent = "Generated " + DATA.generatedAt +
  (DATA.lastScanAt ? " · camera last seen " + DATA.lastScanAt : "");
// tiles
const tiles=[["Frames imported",DATA.totals.frames.toLocaleString(),DATA.totals.baselineFrames?("+ "+DATA.totals.baselineFrames.toLocaleString()+" baseline-era"):""],
 ["Integration",DATA.totals.hours.toFixed(1)+" h",""],
 ["Targets",DATA.totals.targets,""],
 ["Verified",DATA.totals.verifiedPct+"%","of ledgered frames"],
 ["Calibration library",DATA.totals.calFrames+" frames",""]];
$("#tiles").innerHTML = tiles.map(t=>`<div class="tile"><div class="k">${esc(t[0])}</div><div class="v">${esc(t[1])}</div><div class="s">${esc(t[2])}</div></div>`).join("");
// space on this computer (1.5.5): what can go, what must stay. Read-only.
(function(){
  const sp=DATA.space; if(!sp){$("#spaceCard").style.display="none";return;}
  const here=sp.machine==="PC"?"this PC":"this Mac";
  const MON=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  const when=(st)=>{const m=/^(\d{4})-(\d\d)-(\d\d)T(\d\d)(\d\d)/.exec(st||"");
    return m?`${+m[3]} ${MON[+m[2]-1]} ${m[1]} at ${m[4]}:${m[5]}`:String(st);};
  const files=(n)=>n.toLocaleString()+(n===1?" file":" files");
  $("#spaceTitle").textContent="Space on "+here;
  if(sp.unknown){$("#spaceNote").textContent="Can't tell what is safe to delete: "+sp.unknown+
    ". Nothing is marked safe.";return;}
  const K=[["safe","--good","Safe to delete","its archive copy was re-checked by the PC"],
    ["waiting","--warning","Waiting","shipped, not yet re-checked by the PC"],
    ["onlyHere","--critical","Only on "+here,"not in the archive yet: keep"],
    ["changed","--serious","Changed here","edited since import: keep"],
    ["yours","--muted","Your other files","work the archive doesn't have: keep"]];
  const T=sp.totals, shown=K.filter(k=>k[0]==="safe"||T[k[0]].files);
  $("#spaceNote").textContent="Green is safe to delete: the PC has re-checked its copy in the archive, byte for byte. "+
    "The importer never deletes anything from "+here+"; delete green folders yourself in "+
    (sp.machine==="PC"?"File Explorer":"Finder")+". Checked "+when(sp.checkedAt)+".";
  $("#spaceTiles").innerHTML=shown.map(k=>`<div class="tile"><div class="k"><span class="chip"><span class="dot" style="background:var(${k[1]})"></span>${esc(k[2])}</span></div>
    <div class="v">${fmtGB(T[k[0]].bytes)}</div><div class="s">${files(T[k[0]].files)} · ${esc(k[3])}</div></div>`).join("");
  $("#spaceLegend").innerHTML=shown.map(k=>`<span class="chip"><span class="dot" style="background:var(${k[1]})"></span>${esc(k[2])}</span>`).join("");
  const F=sp.folders.filter(f=>K.some(k=>f.totals[k[0]].bytes));
  if(!F.length){$("#spaceFolders").innerHTML='<div class="note">Nothing the importer filed is still on '+here+'.</div>';return;}
  $("#spaceFolders").innerHTML=F.map(f=>{
    const tot=K.reduce((a,k)=>a+f.totals[k[0]].bytes,0)||1;
    const bar=K.map(k=>f.totals[k[0]].bytes?`<span title="${esc(k[2])}: ${fmtGB(f.totals[k[0]].bytes)}" style="width:${100*f.totals[k[0]].bytes/tot}%;background:var(${k[1]})"></span>`:"").join("");
    let v;
    if(f.wholeSafe) v=`<b style="color:var(--good)">✓ The whole folder is safe to delete</b> (${fmtGB(f.totals.safe.bytes)})`;
    else if(f.safeDays.length) v=`<b>Safe on their own:</b> `+f.safeDays.map(d=>`${esc(d.name)} (${fmtGB(d.bytes)})`).join(", ")+". Keep the rest of the folder.";
    else if(f.totals.safe.bytes) v=`Some frames are safe, but no Day folder is safe as a whole yet. Keep the folder.`;
    else v=`Keep: nothing here has been re-checked in the archive yet.`;
    return `<div class="fold"><div class="rowlab"><b>${esc(f.display)}</b><span>${fmtGB(f.totals.safe.bytes)} safe of ${fmtGB(tot)}</span></div>
      <div class="stack">${bar}</div><div class="path">${esc(f.path)}</div><div class="verdict">${v}</div></div>`;}).join("");
})();
// storage
if (DATA.camera){$("#storageCard").style.display="block";
  const pct=Math.round(100*DATA.camera.used/DATA.camera.total);
  $("#storageBar").style.width=pct+"%";
  $("#storageNote").textContent=fmtGB(DATA.camera.used)+" used of "+fmtGB(DATA.camera.total)+
    " ("+fmtGB(DATA.camera.free)+" free) — as of "+(DATA.lastScanAt||"last plug-in");}
// monthly bars (single series → no legend; selective direct label on max)
(function(){
  const m=DATA.monthly; if(!m.length){$("#monthly").innerHTML='<div class="note">No imports recorded yet.</div>';return;}
  const W=Math.max(420,$("#monthly").clientWidth||640),H=170,P={l:8,r:8,t:16,b:22};
  const max=Math.max(...m.map(d=>d.frames)),iMax=m.findIndex(d=>d.frames===max);
  const bw=Math.max(6,Math.min(46,(W-P.l-P.r)/m.length-2));
  let s=`<svg width="100%" viewBox="0 0 ${W} ${H}">`;
  [0.5,1].forEach(f=>{const y=P.t+(H-P.t-P.b)*(1-f);
    s+=`<line x1="${P.l}" x2="${W-P.r}" y1="${y}" y2="${y}" stroke="var(--grid)" stroke-width="1"/>`;});
  m.forEach((d,i)=>{const x=P.l+i*((W-P.l-P.r)/m.length)+((W-P.l-P.r)/m.length-bw)/2;
    const h=Math.max(2,(H-P.t-P.b)*d.frames/max), y=H-P.b-h, r=Math.min(4,bw/2);
    s+=`<path class="bar" data-i="${i}" d="M${x} ${H-P.b} V${y+r} Q${x} ${y} ${x+r} ${y} H${x+bw-r} Q${x+bw} ${y} ${x+bw} ${y+r} V${H-P.b} Z" fill="var(--series-1)"/>`;
    if(i===iMax) s+=`<text x="${x+bw/2}" y="${y-5}" text-anchor="middle" style="fill:var(--ink-2);font-weight:600">${d.frames}</text>`;
    if(m.length<=14||i%2===0||i===m.length-1) s+=`<text x="${x+bw/2}" y="${H-7}" text-anchor="middle">${esc(d.label)}</text>`;});
  s+=`<line x1="${P.l}" x2="${W-P.r}" y1="${H-P.b}" y2="${H-P.b}" stroke="var(--baseline)" stroke-width="1"/></svg>`;
  $("#monthly").innerHTML=s;
  const tip=$("#tip");
  $("#monthly").querySelectorAll(".bar").forEach(b=>{
    b.addEventListener("mousemove",e=>{const d=m[+b.dataset.i];
      tip.style.display="block";tip.style.left=(e.clientX+12)+"px";tip.style.top=(e.clientY+12)+"px";
      tip.innerHTML=`<b>${esc(d.label)}</b><br>${d.frames} frames · ${d.hours.toFixed(1)} h`;});
    b.addEventListener("mouseleave",()=>tip.style.display="none");});
})();
// rigs (identity via row label; color follows the entity)
(function(){
  const r=DATA.rigs; if(!r.length){$("#rigs").innerHTML='<div class="note">No rig data yet.</div>';return;}
  const max=Math.max(...r.map(d=>d.hours));
  $("#rigs").innerHTML=r.map(d=>`
    <div class="rowlab"><b>${esc(d.scope)}</b><span>${d.hours.toFixed(1)} h · ${d.frames.toLocaleString()} frames</span></div>
    <div class="hbar" style="width:${Math.max(2,100*d.hours/max)}%;background:var(--series-${d.slot})"></div>`).join("");
})();
// targets table
(function(){
  const tb=$("#targets tbody");
  tb.innerHTML=DATA.targets.map(t=>{
    const c=CHIP[t.status]||CHIP.unknown;
    return `<tr><td>${esc(t.display)}</td><td>${esc(t.scopes)}</td>
      <td class="num">${t.days||"–"}</td><td class="num">${t.frames.toLocaleString()}</td>
      <td class="num">${t.hours.toFixed(1)}</td><td class="num">${fmtGB(t.bytes)}</td>
      <td><span class="chip"><span class="dot" style="background:var(${c[0]})"></span>${c[1]} ${esc(c[2])}</span></td></tr>`;
  }).join("");
  $("#catNote").textContent = DATA.lastReportAt ?
    ("Backup verdicts as of last report: "+DATA.lastReportAt) :
    "Run --report with the camera attached to get backup verdicts.";
})();
// events
$("#events").innerHTML = DATA.events.map(e=>
  `<li><span class="t">${esc(e.ts)}</span><span>${esc(e.text)}</span></li>`).join("")
  || '<li><span>No events yet.</span></li>';
</script></body></html>
"""

def _humanize_event(ev):
    e = ev.get("event", "")
    if e == "import":
        return (f"Imported {ev.get('frames', '?')} frames of "
                f"{ev.get('displayName') or ev.get('target', '?')} "
                f"({ev.get('scope', '?')})")
    if e == "baseline":
        return f"Baseline: {ev.get('frames', '?')} files marked as already imported"
    if e == "unbaseline":
        return f"Unbaselined {ev.get('target', '?')} ({ev.get('frames', 0)} entries)"
    if e == "reconcile":
        return (f"Reconcile: {ev.get('upgraded', 0)} upgraded to verified, "
                f"{ev.get('failed', 0)} mismatches")
    if e == "cleared-noticed":
        return f"{ev.get('target', '?')}: {ev.get('frames', '?')} frames cleared from camera"
    if e == "calibration-ingest":
        return f"Calibration Library: {ev.get('frames', '?')} new frames backed up"
    if e == "verify":
        return f"Verify: {ev.get('ok', 0)} OK, {ev.get('bad', 0)} problems"
    if e == "skiplist":
        return f"Never-import list: {ev.get('target', '?')} {'added' if ev.get('skipped') else 'removed'}"
    if e == "probation-gate":
        return f"Probation note on {ev.get('target', '?')} (calibration gate)"
    if e == "restored-from-mirror":
        return "Local state restored from iCloud mirror"
    return e

def generate_dashboard(state, files=None, banner=None, calibration=None):
    """Build the self-contained status page from the ledger. No camera needed.
    With `files`, from those ledger rows instead (the other computer's
    snapshot, on a PC that never imported, or both computers' rows together),
    with `banner` said at the top and `calibration` as the calibration map to
    count (this computer's, which `files` alone would drop; 1.7.1 review)."""
    if files is None and not state.has_ledger():
        return None
    led = state.ledger if files is None else {
        "files": files, "calibration": calibration if isinstance(calibration, dict) else {}}
    per_target = {}
    monthly = defaultdict(lambda: {"frames": 0, "hours": 0.0})
    rigs = defaultdict(lambda: {"frames": 0, "hours": 0.0})
    n_verified = n_import = n_baseline = 0
    for e in led["files"].values():
        dev = e.get("device", "asiair")
        t = per_target.setdefault(f"{dev}:{e.get('target', '?')}", {
            "display": e.get("displayName") or e.get("target", "?"),
            "scopes": set(), "days": set(), "frames": 0, "hours": 0.0,
            "bytes": 0, "cleared": 0, "device": dev, "target": e.get("target", "?"),
        })
        t["frames"] += 1
        t["bytes"] += e.get("size") or 0
        t["hours"] += (e.get("exposureSeconds") or 0) / 3600.0
        if e.get("scope"):
            t["scopes"].add(e["scope"])
        if e.get("dayNumber"):
            t["days"].add(e["dayNumber"])
        if e.get("clearedFromCamera"):
            t["cleared"] += 1
        if e.get("verifiedAtImport"):
            n_verified += 1
        if e.get("origin") == "import":
            n_import += 1
            key = (e.get("night") or e.get("importedAt", ""))[:7]
            if key:
                monthly[key]["frames"] += 1
                monthly[key]["hours"] += (e.get("exposureSeconds") or 0) / 3600.0
        else:
            n_baseline += 1
        if e.get("scope"):
            rigs[e["scope"]]["frames"] += 1
            rigs[e["scope"]]["hours"] += (e.get("exposureSeconds") or 0) / 3600.0

    cats = led.get("lastCategories", {})
    targets = []
    for _key, t in sorted(per_target.items(), key=lambda kv: -kv[1]["bytes"]):
        name = t["target"]
        cat_key = name if t["device"] == "asiair" else f"seestar:{name}"
        status = cats.get(cat_key, {}).get("category", "unknown")
        if name in state.skiplist:
            status = "skipped"
        elif t["cleared"] == t["frames"] and t["frames"] > 0:
            status = "cleared"
        targets.append({
            "display": t["display"],
            "scopes": ", ".join(sorted(t["scopes"])) or "–",
            "days": len(t["days"]), "frames": t["frames"],
            "hours": round(t["hours"], 2), "bytes": t["bytes"], "status": status,
        })

    months_sorted = sorted(monthly.keys())[-12:]
    monthly_rows = [{"label": m[2:] if len(m) >= 7 else m,
                     "frames": monthly[m]["frames"],
                     "hours": round(monthly[m]["hours"], 2)} for m in months_sorted]
    rig_rows = [{"scope": s, "frames": v["frames"], "hours": round(v["hours"], 2),
                 "slot": SCOPE_SLOT.get(s, 3)}
                for s, v in sorted(rigs.items(), key=lambda kv: -kv[1]["hours"])]
    total = len(led["files"])
    data = {
        "generatedAt": now_stamp(),
        "lastScanAt": led.get("lastScanAt"),
        "lastReportAt": led.get("lastReportAt"),
        "camera": led.get("lastCameraDisk"),
        "totals": {
            "frames": n_import, "baselineFrames": n_baseline,
            "hours": round(sum(t["hours"] for t in per_target.values()), 1),
            "targets": len(per_target),
            "verifiedPct": round(100 * n_verified / total) if total else 0,
            "calFrames": len(led["calibration"]),
        },
        "monthly": monthly_rows, "rigs": rig_rows, "targets": targets,
        "events": [{"ts": ev.get("ts", "")[:16].replace("T", " "),
                    "text": _humanize_event(ev)}
                   for ev in reversed(state.history_tail(8))],
        "space": _space_or_unknown(state),
    }
    # every "<" escaped (not just "</"): a name containing "<!--" once
    # blanked the whole dashboard (1.4.3, V7). JSON reads \u003c as "<".
    payload = json.dumps(data).replace("<", "\\u003c").replace(">", "\\u003e") \
        .replace("&", "\\u0026")
    html = DASHBOARD_TEMPLATE.replace("__DATA__", payload)
    if banner:
        safe = (str(banner).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        html = html.replace('<body class="viz-root">',
                            '<body class="viz-root"><p style="margin:10px 16px;padding:9px 13px;'
                            'border-radius:8px;background:#fde68a;color:#422006;'
                            'font:14px system-ui,sans-serif">' + safe + '</p>', 1)
    path = os.path.join(STATE_DIR, "dashboard.html")
    try:
        with open(path + ".tmp", "w") as f:
            f.write(html)
        os.replace(path + ".tmp", path)
        return path
    except OSError as e:
        warn(f"dashboard write failed: {e}")
        return None


# ═══════════════════════════════════════════════════════════════════════════
# WATCHER SUPPORT / DIALOG FLOWS
# ═══════════════════════════════════════════════════════════════════════════

def _elsewhere_count(scan):
    """(frames, of which verified on the archive, the other computer's name)
    that a scan found already backed up by the other computer (1.7.1)."""
    n = archived = 0
    who = None
    for group in ("targets", "panel_sets", "non_dso"):
        for t in (scan or {}).get(group) or []:
            n += len(t.get("elsewhere") or [])
            archived += t.get("elsewhere_archived") or 0
            who = who or t.get("elsewhere_machine")
    return n, archived, who

def _say_elsewhere(scan):
    n, archived, who = _elsewhere_count(scan)
    if n:
        info(f"{n} frame(s) on the camera are already backed up by the {who} "
             f"({archived} verified on the archive) — not copied again here.")
    o = (scan or {}).get("other")
    if o and o.get("stale"):
        age = o.get("ageHours")
        warn(f"The {o.get('machine')}'s record on the archive is "
             + (f"{int(age // 24)} day(s) old" if isinstance(age, (int, float)) else "undated")
             + ": frames it imported since may look new here.")

SCAN_SUMMARY_FILE = "last-scan.json"

def save_scan_summary(files, targets, camera=None, failed_eject=False, elsewhere=0,
                      target_names=None, elsewhere_machine=None, scope=None):
    """1.7.2: what the last scan found still on a camera, for the Observatory's
    freshness line. Written by the panel after each scan and by --scan-only;
    one small file in the state folder, never anywhere else. 1.7.5: the
    targets' display names (at most 12) and which other computer already holds
    the 'elsewhere' frames, so the page can say what to do. Phase 2 of the UX
    plan: `scope`, the scope name the panel worked out for the waiting frames
    (the ASIAir dest plan's scope for the first target), so the status line can
    name the rig the files are waiting on."""
    path = os.path.join(STATE_DIR, SCAN_SUMMARY_FILE)
    names = [str(n) for n in (target_names or []) if isinstance(n, str) and n.strip()][:12]
    try:
        _confine(path, "scan summary")
        _atomic_write_json(path, {"schema": "scan-summary/1", "files": int(files), "targets": int(targets),
                                  "elsewhere": int(elsewhere), "camera": camera,
                                  "failedEject": bool(failed_eject), "seenAt": _utc_iso(),
                                  "machine": MACHINE_LABEL, "targetNames": names,
                                  "elsewhereMachine": elsewhere_machine if isinstance(elsewhere_machine, str) else None,
                                  "scope": scope if isinstance(scope, str) and scope.strip() else None})
    except Exception as e:
        debug(f"scan summary not written: {e}")

def read_scan_summary():
    """The last scan's summary, or None when there has never been one here."""
    d = _read_json_file(os.path.join(STATE_DIR, SCAN_SUMMARY_FILE))
    if not isinstance(d, dict) or d.get("schema") != "scan-summary/1":
        return None
    try:
        age = _hours_since(d.get("seenAt"))
    except Exception:
        age = None
    def _n(v):
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0
    return {"files": _n(d.get("files")), "targets": _n(d.get("targets")),
            "elsewhere": _n(d.get("elsewhere")),
            "camera": d.get("camera") if isinstance(d.get("camera"), str) else None,
            "failedEject": bool(d.get("failedEject")),
            "seenAt": d.get("seenAt") if isinstance(d.get("seenAt"), str) else None,
            "ageHours": age, "machine": d.get("machine") if isinstance(d.get("machine"), str) else None,
            "targetNames": [str(n) for n in (d.get("targetNames") or []) if isinstance(n, str)][:12]
            if isinstance(d.get("targetNames"), list) else [],
            "elsewhereMachine": d.get("elsewhereMachine") if isinstance(d.get("elsewhereMachine"), str) else None,
            # phase 2: the scope the waiting frames belong to (a 1.8.0 file has none)
            "scope": d.get("scope") if isinstance(d.get("scope"), str) and d.get("scope").strip() else None}

def run_scan_only(state):
    """Tagged lines for the watcher: count / summary / storage — both devices."""
    rows, storages = [], []
    total_new = n_files = n_bytes = 0
    asiair_here = os.path.isdir(ASIAIR_VOLUME)
    svol = seestar_volume()
    both = asiair_here and bool(svol)

    scan, a_attention = None, 0
    if asiair_here:
        try:
            scan = scan_camera(state)
        except RuntimeError as e:
            rows.append(f"   ✗ ASIAir NOT scanned: {e}")
            a_attention = 1
    if scan:
        if scan.get("incomplete"):
            rows.append("   ⚠ the ASIAir could not be read completely — this count may be short")
            a_attention += 1
        with_new = [t for t in scan["targets"] if t["new"] and not t["skipped"]]
        total_new += len(with_new)
        n_files += sum(len(t["new"]) for t in with_new)
        n_bytes += sum(t["new_bytes"] for t in with_new)
        for t in sorted(with_new, key=lambda t: -len(t["new"]))[:4]:
            disp = display_name_for(state, t["name"])
            rows.append(f"   {'[ASIAir] ' if both else ''}{disp}  —  {len(t['new']):,} frame(s)")
        n_else, _a, who = _elsewhere_count(scan)
        if n_else:
            rows.append(f"   {'[ASIAir] ' if both else ''}{n_else:,} frame(s) already backed up by the {who}")
        if scan["disk"]:
            d = scan["disk"]
            storages.append(f"ASIAir {human_size(d['used'])}/{human_size(d['total'])} "
                            f"({human_size(d['free'])} free)")
    if svol:
        try:
            s = scan_seestar(state)
        except RuntimeError as e:
            s = None
            rows.append(f"   ✗ Seestar NOT scanned: {e}")
    if svol and s:
        s_new = [t for t in s["targets"]
                 if (t["new"] or t["new_stacks"] or t.get("new_jpgs"))
                 and not t["skipped"]]
        s_panels = [p for p in s["panel_sets"] if p["new"]]
        s_nd = [n for n in s["non_dso"] if n["new"]]
        total_new += len(s_new) + len(s_panels) + len(s_nd)
        n_files += (sum(len(t["new"]) + len(t["new_stacks"])
                        + len(t.get("new_jpgs") or []) for t in s_new)
                    + sum(len(p["new"]) for p in s_panels)
                    + sum(len(n["new"]) for n in s_nd))
        n_bytes += (sum(sum(f["size"] for f in
                            t["new"] + t["new_stacks"] + (t.get("new_jpgs") or []))
                        for t in s_new)
                    + sum(sum(f["size"] for f in p["new"]) for p in s_panels)
                    + sum(sum(f["size"] for f in n["new"]) for n in s_nd))
        for t in sorted(s_new, key=lambda t: -len(t["new"]))[:4]:
            disp = seestar_display(state, t["project_name"])
            rows.append(f"   {'[Seestar] ' if both else ''}{disp}  —  {len(t['new']):,} frame(s)")
        if s["disk"]:
            d = s["disk"]
            storages.append(f"Seestar {human_size(d['used'])}/{human_size(d['total'])} "
                            f"({human_size(d['free'])} free)")
        for u in s.get("unhandled", []):
            rows.append(f"   ⚠ NOT handled by this tool: {u['name']} "
                        f"({u['files']} file(s)) — on camera, not backed up")
        for xv in s.get("extra_volumes", []):
            rows.append(f"   ⚠ Another Seestar mounted at {xv} — one at a time")
        attention = len(s.get("unhandled", [])) + len(s.get("extra_volumes", []))
    elif svol:
        attention = 1   # the identity check refused the scan — needs a look
    else:
        attention = 0
    unhandled_n = attention + a_attention

    n_else_all = sum(_elsewhere_count(x)[0] for x in (locals().get("scan"), locals().get("s")) if x)
    who_else = next((_elsewhere_count(x)[2] for x in (locals().get("scan"), locals().get("s")) if x and _elsewhere_count(x)[0]), None)
    if scan or (svol and s):
        new_names = []
        if scan:
            new_names += [display_name_for(state, t["name"]) for t in scan["targets"] if t["new"] and not t["skipped"]]
        if svol and s:
            new_names += [seestar_display(state, t["project_name"])
                          for t in sorted(s_new, key=lambda t: -len(t["new"]))]
            new_names += [seestar_display(state, p["mosaic_name"], ask=False) + " (panels)" for p in s_panels]
            new_names += [str(nd.get("dest_name") or "") for nd in s_nd]
        save_scan_summary(n_files, total_new, elsewhere=n_else_all,
                          camera=" + ".join(x for x, ok in (("ASIAir", bool(scan)), ("Seestar", bool(svol and s))) if ok),
                          target_names=new_names, elsewhere_machine=who_else)
    if asiair_here and not scan and not total_new:
        # the ASIAir could not be read at all: said first, even before a
        # first import (never "the first import backs everything up")
        summary = "\\n".join(["The ASIAir could not be read — attention needed:", ""] + rows)
    elif not state.has_ledger():
        summary = ("No import ledger yet — the first import backs everything up."
                   + (f" {n_else_all:,} frame(s) are already backed up by the {who_else} and are left to it."
                      if n_else_all else ""))
    elif total_new:
        lines = [f"{total_new} target(s) have new frames — "
                 f"{n_files:,} files, {human_size(n_bytes)}", ""] + rows
        summary = "\\n".join(lines)
    elif unhandled_n or (svol and not s) or (asiair_here and not scan):
        # Never say "every frame is backed up" over data we couldn't read
        # (unhandled folders, or a scan the identity check refused)
        summary = "\\n".join(
            ["Nothing new that this tool recognises — attention needed:", ""]
            + rows)
    else:
        summary = "Nothing new. Every frame is backed up."
    storage = " · ".join(storages) if storages else "Camera storage: unknown"
    print(f"ASIAIR-SCAN|COUNT|{total_new}")
    print(f"ASIAIR-SCAN|ATTENTION|{unhandled_n}")
    print(f"ASIAIR-SCAN|SUMMARY|{summary}")
    print(f"ASIAIR-SCAN|STORAGE|{storage}")

def _choose_from_list(items, prompt, title, multiple=True, timeout=3600):
    """osascript choose from list via argv (quote-safe), killable timeout.
    Outside macOS: a numbered list in the console (the panel is the main
    route on every platform; this is the Terminal fallback)."""
    if TEST_ROOT:
        _test_record("choose", prompt=prompt, title=title, items=list(items))
        return None
    if not IS_MAC:
        if not items or not sys.stdin or not sys.stdin.isatty():
            return None
        print(f"\n{title} — {prompt}")
        for i, it in enumerate(items, 1):
            print(f"  {i:>3}. {it}")
        hint = "numbers separated by commas, 'all', or Enter to cancel" if multiple \
            else "a number, or Enter to cancel"
        try:
            ans = input(f"Choose ({hint}): ").strip().lower()
        except EOFError:
            return None
        if not ans:
            return None
        if multiple and ans == "all":
            return list(items)
        picked = []
        for tok in ans.replace(" ", "").split(","):
            if tok.isdigit() and 1 <= int(tok) <= len(items):
                picked.append(items[int(tok) - 1])
        if not multiple:
            picked = picked[:1]
        return picked or None
    script_lines = [
        "on run argv",
        "set thePrompt to item 1 of argv",
        "set theTitle to item 2 of argv",
        "set theItems to {}",
        "repeat with i from 3 to count of argv",
        "set end of theItems to item i of argv",
        "end repeat",
        "set theChoice to choose from list theItems with prompt thePrompt with title theTitle "
        + ("with multiple selections allowed" if multiple else ""),
        'if theChoice is false then return "CANCELLED"',
        'set text item delimiters to linefeed',
        "return theChoice as text",
        "end run",
    ]
    args = ["osascript"]
    for line in script_lines:
        args += ["-e", line]
    args += ["--", prompt, title] + list(items)
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        out = r.stdout.strip()
        if r.returncode != 0 or out == "CANCELLED" or not out:
            return None
        return out.split("\n")
    except (subprocess.TimeoutExpired, OSError):
        return None

def run_pick(state, args):
    entries = []   # (device, target_name, row)
    idx = 0
    if os.path.isdir(ASIAIR_VOLUME):
        scan = scan_camera(state)
        lookup = load_equipment_scope_lookup()
        for t in sorted([t for t in scan["targets"] if t["new"] and not t["skipped"]],
                        key=lambda t: -len(t["new"])):
            idx += 1
            disp = display_name_for(state, t["name"], ask=True, dry_run=args.dry_run)
            scope = ""
            fl = read_fits_focallen(t["new"][0]["path"])
            if fl:
                scope = " — " + scope_from_focallen(fl, lookup)
            entries.append(("asiair", t["name"],
                            f"{idx} · {disp} — {len(t['new'])} new "
                            f"({human_size(t['new_bytes'])}, {human_hours(t['integration_s'])})"
                            f"{scope}"))
    svol = seestar_volume()
    if svol:
        try:
            s = scan_seestar(state)
        except RuntimeError as e:
            error(f"Seestar NOT scanned: {e}")
            s = None
            svol = None
    if svol:
        for t in sorted([t for t in s["targets"]
                         if (t["new"] or t["new_stacks"] or t.get("new_jpgs"))
                         and not t["skipped"]],
                        key=lambda t: -len(t["new"])):
            idx += 1
            disp = seestar_display(state, t["project_name"], ask=True, dry_run=args.dry_run)
            n_new = (len(t["new"]) or len(t.get("new_stacks") or [])
                     or len(t.get("new_jpgs") or []))
            nb = (sum(f["size"] for f in t["new"])
                  or sum(f["size"] for f in t.get("new_jpgs") or []))
            entries.append(("seestar", t["name"],
                            f"{idx} · {disp} — {n_new} new "
                            f"({human_size(nb)}) — Seestar {s['model']}"))
        for p in s["panel_sets"]:
            if p["new"]:
                idx += 1
                disp = seestar_display(state, p["mosaic_name"]) + " (panels)"
                entries.append(("seestar", p["mosaic_name"].split("_mosaic")[0],
                                f"{idx} · {disp} — {len(p['new'])} new panel(s)"))
        for nd in s["non_dso"]:
            if nd["new"]:
                idx += 1
                entries.append(("seestar", nd["dest_name"],
                                f"{idx} · {nd['dest_name']} "
                                f"({nd['src_name'].replace('_', ' ')}) — "
                                f"{len(nd['new'])} new file(s)"))
    if not entries:
        info("Nothing new to import.")
        return
    mapping = {}
    rows = []
    for dev, name, row in entries:
        mapping[row.split(" ·", 1)[0].strip()] = (dev, name)
        rows.append(row)
    picked = _choose_from_list(rows, "Tick the targets to import:", "FITS Importer",
                               multiple=True)
    if picked is None:
        info("Picker cancelled — nothing imported.")
        return
    chosen_a, chosen_s = set(), set()
    for row in picked:
        key = row.split("·", 1)[0].strip()
        if key in mapping:
            dev, name = mapping[key]
            (chosen_a if dev == "asiair" else chosen_s).add(name)
    if not chosen_a and not chosen_s:
        info("No targets selected — nothing imported.")
        return
    info(f"Importing {len(chosen_a) + len(chosen_s)} target(s)")
    print()
    if chosen_a:
        run_import(state, args, only_targets=chosen_a)
    if chosen_s:
        try:
            sscan = scan_seestar(state)
        except RuntimeError as e:
            error(f"Seestar NOT imported: {e}")
            sscan = None
        if sscan:
            if not args.dry_run:
                state.seestar_seen(sscan)
            run_seestar_import(state, sscan, args, only_targets=chosen_s)

def offer_eject(args):
    """End-of-run eject offer covering every mounted camera (CLI only —
    the panel has its own Eject button and never routes through main())."""
    if args.dry_run:
        return
    vols = []
    if os.path.isdir(ASIAIR_VOLUME):
        vols.append(("ASIAir", ASIAIR_VOLUME))
    sv = seestar_volume()
    if sv:
        vols.append(("Seestar", sv))
    if not vols:
        return
    label = " + ".join(name for name, _v in vols)
    print()
    resp = safe_input(f"Eject the {label} drive{'s' if len(vols) > 1 else ''}? [y/N] ",
                      default="n")
    if resp.lower() != "y":
        return
    for name, v in vols:
        if eject_volume(v):
            success(f"{name} ejected safely.")
        else:
            warn(f"Could not eject {name} — try manually.")

def run_menu(state, args):
    choice = _choose_from_list(
        ["Backup Report", "Open Dashboard", "Verify Backups", "Never-Import List", "Dry Run"],
        "ASIAir tools:", "FITS Importer", multiple=False)
    if not choice:
        return
    c = choice[0]
    if c == "Backup Report":
        run_report(state)
    elif c == "Open Dashboard":
        open_dashboard(state)
    elif c == "Verify Backups":
        run_verify(state, deep=False)
    elif c == "Never-Import List":
        run_skiplist_dialog(state)
    elif c == "Dry Run":
        args.dry_run = True
        run_import(state, args)

def open_dashboard(state):
    path = generate_dashboard(state)
    if not path:
        error("No ledger yet — nothing to show.")
        return
    state.publish_mirror()
    mirror_copy = os.path.join(MIRROR_DIR, "dashboard.html")
    target_path = mirror_copy if os.path.isfile(mirror_copy) else path
    success(f"Dashboard: {target_path}")
    open_path(target_path)

def run_skiplist_dialog(state):
    scan = scan_camera(state)
    rows, mapping = [], {}
    for i, t in enumerate(scan["targets"], 1):
        mark = "✓ SKIPPED — " if t["name"] in state.skiplist else ""
        row = f"{i} · {mark}{t['name']} ({human_size(t['total_bytes'])})"
        rows.append(row)
        mapping[str(i)] = t["name"]
    picked = _choose_from_list(rows, "Select targets to TOGGLE on the never-import list:",
                               "Never-Import List", multiple=True)
    if not picked:
        return
    for row in picked:
        idx = row.split("·", 1)[0].strip()
        name = mapping.get(idx)
        if not name:
            continue
        if name in state.skiplist:
            state.skiplist.remove(name)
            success(f"Un-skipped: {name}")
        else:
            state.skiplist.append(name)
            success(f"Never import: {name}")
        state.history_event("skiplist", target=name,
                            skipped=name in state.skiplist)
    state.save_skiplist()
    state.publish_mirror()


# ═══════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════

# ═════════════════════════════════════════════════════════════════════════
# Project layer (1.8, Project_Layer_Spec.md): a read-only view that answers
# "you captured the light for this — now process it". It reads the ledger(s),
# the PC's inventory of the archive, the Final Astro Images folder and the
# contract (canonical targets and scopes), and writes ONE regenerable file,
# projects.json. It never moves, renames or deletes anything.
# ═════════════════════════════════════════════════════════════════════════

PROJECT_STATUS_ORDER = ["capturing", "ready_to_process", "in_progress", "done"]
# "sample" (UX plan §6.2) is a fifth state: a quick look, kept out of every count and
# queue. It comes last so the four indexes above never move.
PROJECT_STATES = PROJECT_STATUS_ORDER + ["sample"]
# the words a kind of object is called by, at the end of a name: "Black Eye Galaxy"
# is also "Black Eye" (the short name matches only when it is nobody else's)
_KIND_WORDS = {"galaxy", "nebula", "nebulae", "cluster"}
# What Brett pastes to rebuild the list by hand (the panel shows it)
PROJECTS_COMMAND_HINT = ('py -3 -X utf8 "$env:LOCALAPPDATA\\BrettjoAstro\\bin\\astro-import.py" --projects'
                         if IS_WINDOWS else "python3 ~/bin/astro-import.py --projects")
# Never a light: the Seestar's own stacks and panel stacks, previews, Milky Way frames
_PL_DENY_SOURCETYPES = {"stack", "stack-jpg", "sub-jpg", "panel", "mw", "mw-stack", "mw-jpg", "media"}
# Catalogue codes anywhere in a name. Not \b: the site's filenames join code
# and name with "_", which \b counts as a word character. A letter suffix
# (IC 1318A) is kept; a bare B or C must be upper case ("b4" is never Barnard 4).
_PL_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])(MESSIER|CALDWELL|SHARPLESS|MELOTTE|CEDERBLAD|"
    r"M|NGC|IC|C|SH\s?2|HIP|GAIA|BARNARD|B|LDN|VDB|CED|ABELL|OU|MEL)"
    r"[\s._-]*(\d+)([A-Za-z])?(?![A-Za-z0-9])", re.I)
_PL_LONG_PREFIX = {"MESSIER": "M", "CALDWELL": "C", "SHARPLESS": "SH2", "MELOTTE": "MEL",
                   "CEDERBLAD": "CED"}
_PL_PAREN_RE = re.compile(r"^(.*?)\s*\(([^)]*)\)$")
# a calibration master (masterDark, masterFlat, masterBias, or anything under a
# calibration folder) is not Brett's processing of the target
_PL_CAL_RE = re.compile(r"master[_ -]?(dark|flat|bias|darkflat)|(^|/)(calibration|darks?|flats?|bias(es)?)(/|$)",
                        re.I)
_PL_FINAL_EXTS = (".jpg", ".jpeg", ".png", ".tif", ".tiff")
_PL_FINALS_CAP = 20000          # files looked at in Final Astro Images

def _codekey(code):
    """One spelling for a catalogue code: 'M 42', 'M42' and 'm_42' are all
    'M42'; 'Sh2 129', 'Sh 2-129' and 'SH2129' are 'SH2-129'."""
    s = re.sub(r"[\s._-]+", "", str(code or "").upper())
    for long, short in _PL_LONG_PREFIX.items():
        if s.startswith(long):
            s = short + s[len(long):]
    if s.startswith("SH2") and len(s) > 3:
        s = "SH2-" + s[3:]
    m = re.fullmatch(r"([A-Z]+-?)0*(\d+)([A-Z]?)", s)   # 'NGC 0224' is NGC 224
    return f"{m.group(1)}{m.group(2)}{m.group(3)}" if m and m.group(2) else s

def _codes_in(text):
    """Every catalogue code written in a name, as code keys, in order. A code
    with a letter suffix gives the suffixed key first, then the bare one."""
    out = []
    for m in _PL_CODE_RE.finditer(str(text or "")):
        raw, num, suffix = m.group(1), str(int(m.group(2))), m.group(3) or ""
        pre = re.sub(r"\s+", "", raw).upper()
        long_form = pre in _PL_LONG_PREFIX           # 'Caldwell 25', 'Messier 31'
        pre = _PL_LONG_PREFIX.get(pre, pre)
        if pre in ("B", "C") and not long_form and raw != pre:
            continue   # 'b4' / 'c1' in a filename is never a catalogue code
        pre = "BARNARD" if pre == "B" else pre
        base = f"SH2-{num}" if pre == "SH2" else f"{pre}{num}"
        if pre == "HIP":
            remap = SEESTAR_HIP_REMAP.get(f"HIP {num}")
            if remap:
                base = _codekey(remap)
        for key in ([base + suffix.upper()] if suffix else []) + [base]:
            if key not in out:
                out.append(key)
    return out

# names that say what kind of object it is, not which: never a match, never a clash
_GENERIC_NAME_KEYS = {"reflection nebula", "spiral galaxy", "open cluster", "open star cluster",
                      "globular cluster", "dark nebula", "emission nebula", "planetary nebula",
                      "galaxy", "nebula", "cluster", "star"}

def load_contract():
    """contract/targets.json and contract/scopes.json, indexed for lookups.
    A missing, unreadable or malformed file becomes a warning, never a crash."""
    out = {"targets": [], "scopes": [], "by_code": {}, "by_namekey": {}, "by_shortkey": {},
           "ambiguous_names": set(), "default_site": "Shinfield", "warnings": [],
           "_tokens": None}
    for fname, key in (("targets.json", "targets"), ("scopes.json", "scopes")):
        path = os.path.join(CONTRACT_DIR, fname)
        try:
            with open(path, encoding="utf-8-sig") as f:   # a BOM from Notepad is fine
                d = json.load(f)
        except (OSError, ValueError) as e:
            out["warnings"].append(f"contract/{fname} could not be read: {e}")
            continue
        if not isinstance(d, dict) or not isinstance(d.get(key), list):
            out["warnings"].append(f"contract/{fname} isn't the expected shape "
                                   f"(an object with a '{key}' list)")
            continue
        out[key] = [e for e in d[key] if isinstance(e, dict) and isinstance(e.get("id"), str)]
        if key == "scopes" and isinstance(d.get("default_site"), str):
            out["default_site"] = d["default_site"]
    dup_codes = []
    for t in out["targets"]:
        for c in [x for x in (t.get("codes") or []) if isinstance(x, str)] + [t["id"]]:
            k = _codekey(c)
            if k in out["by_code"] and out["by_code"][k] is not t:
                dup_codes.append(c)
            out["by_code"].setdefault(k, t)
        for a in [t.get("name") or ""] + [x for x in (t.get("aliases") or []) if isinstance(x, str)]:
            k = _name_key(a)
            if not k or k in _GENERIC_NAME_KEYS:
                continue                      # 'Reflection Nebula' names a kind, not an object
            if k in out["by_namekey"] and out["by_namekey"][k] is not t:
                out["ambiguous_names"].add(k)   # e.g. two 'Reflection Nebula's
            else:
                out["by_namekey"][k] = t
            # the name without its kind word ('Black Eye Galaxy' → 'black eye'), so a
            # finished picture called Black_Eye_S50.jpg finds M 64. Two targets with the
            # same short name ('Cat's Eye' galaxy and nebula) make it nobody's.
            words = k.split()
            if len(words) > 1 and words[-1] in _KIND_WORDS:
                sk = " ".join(words[:-1])
                if sk and sk not in _GENERIC_NAME_KEYS and sk not in _KIND_WORDS:
                    if sk in out["by_shortkey"] and out["by_shortkey"][sk] is not t:
                        out["by_shortkey"][sk] = None      # two objects: matches neither
                    elif sk not in out["by_shortkey"]:
                        out["by_shortkey"][sk] = t
    if dup_codes:
        out["warnings"].append(f"contract/targets.json lists a code on two targets (the first keeps it): "
                               f"{', '.join(sorted(set(dup_codes))[:6])}")
    if out["ambiguous_names"]:
        out["warnings"].append(f"contract/targets.json has a name on two targets, so it matches "
                               f"neither: {', '.join(sorted(out['ambiguous_names'])[:6])}")
    return out

def _lookup_name(contract, text):
    k = _name_key(text)
    if not k or k in contract["ambiguous_names"]:
        return None
    t = contract["by_namekey"].get(k)
    if t is None and k not in _GENERIC_NAME_KEYS:
        t = (contract.get("by_shortkey") or {}).get(k)   # 'Black Eye' for 'Black Eye Galaxy'
    return t

def target_display(t):
    """'Iris Nebula (NGC 7023)': the name with its first catalogue code."""
    codes = [c for c in (t.get("codes") or []) if isinstance(c, str)]
    name = t.get("name") or t.get("id") or ""
    if codes and _name_key(codes[0]) not in _name_key(name):
        return f"{name} ({codes[0]})"
    return name

def resolve_target(contract, raw, custom_names=None):
    """The contract target for any name the ledger, a receipt or an archive
    folder uses — 'NGC 7380', 'NGC 7380 - Wizard Nebula', 'Wizard Nebula
    (NGC 7380)', a mosaic panel, or a saved custom name. A name that carries
    the codes of several different objects ('Leo Triplet (M 65, M 66, NGC
    3628)') is not folded into one of them. Returns (target, how) or (None, why)."""
    base = re.sub(r"\s+\(mosaic\)$", "", str(raw or "").strip())
    base = re.sub(r"\s*·\s*\d+-\d+$", "", base)          # display panel suffix
    m = MOSAIC_RE.match(base)
    if m and re.fullmatch(r"\d+-\d+", m.group(2)):
        base = m.group(1)
    if not base:
        return None, "empty name"
    texts = [base]
    if isinstance(custom_names, dict):
        custom = custom_names.get(base) or custom_names.get(str(raw or "").strip())
        if isinstance(custom, str) and custom:
            texts.append(custom)
    for text in texts:
        keys = _codes_in(text)
        # 'IC 1318A' is one mention: once the suffixed key is known, its bare
        # code is not a second object; when it isn't, the bare code stands in
        mentions = []
        for i, key in enumerate(keys):
            nxt = keys[i + 1] if i + 1 < len(keys) else None
            suffixed = re.fullmatch(r"[A-Z]+-?\d+[A-Z]", key) is not None
            if suffixed and nxt == key[:-1] and key not in contract["by_code"]:
                continue        # 'IC 1396A' unknown: its bare code IC 1396 stands in
            if i and re.fullmatch(r"[A-Z]+-?\d+[A-Z]", keys[i - 1]) and keys[i - 1][:-1] == key:
                if keys[i - 1] in contract["by_code"]:
                    continue    # 'IC 1318A' known: IC 1318 is not a second object
            mentions.append(key)
        hits, known = [], set()
        for key in mentions:
            t = contract["by_code"].get(key)
            if t is not None:
                known.add(key)
                if t not in hits:
                    hits.append(t)
        if len(hits) > 1:
            return None, "names several objects"
        if hits and len(known) < len(mentions):
            return None, "names several objects, one unknown"
        if hits:
            return hits[0], f"code {next(iter(known))}"
        t = _lookup_name(contract, text)
        if t:
            return t, "name"
        dm = _DISPLAY_RE.match(text)                      # 'CODE - Common'
        if dm:
            t = _lookup_name(contract, dm.group(2))
            if t:
                return t, "display name"
        fm = _PL_PAREN_RE.match(text)                     # 'Name (CODE)'
        if fm:
            t = _lookup_name(contract, fm.group(1))
            if t:
                return t, "folder name"
    return None, "no catalogue code or known name"

def _scope_tokens(entry):
    """Spellings that mean this scope in a filename or folder name, as plain
    lower-case words: the id, the name, and the name without its maker
    ('Seestar S30 Pro' → 's30pro')."""
    toks = {entry.get("id") or "", entry.get("name") or ""}
    toks.add(re.sub(r"^(seestar|askar|zwo)\s+", "", entry.get("name") or "", flags=re.I))
    toks |= {a for a in (entry.get("aliases") or []) if isinstance(a, str)}
    return {re.sub(r"[\s._-]+", "", t).lower() for t in toks if isinstance(t, str) and t}

def _flat_words(text):
    """'NGC7023_Iris_Nebula__2026-10_FRA400' → ['ngc7023','iris','nebula','2026','10','fra400']"""
    return [w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w]

def _rigs_in(text, contract):
    """Every scope a filename or folder name names: whole words between
    separators, or up to three words run together ('Seestar S30 Pro',
    'S30_Pro', 'S30Pro' all mean the S30 Pro). The longest mention wins
    over the shorter one inside it, so the S30 Pro is never also the S30,
    and '300subs' is not the S30. A final named for both Askars names both."""
    cache = contract.get("_tokens")
    if cache is None:
        cache = contract["_tokens"] = [(s["id"], _scope_tokens(s)) for s in contract["scopes"]
                                       if "unit" not in (s.get("match") or {})]
    words = _flat_words(text)
    hits = []                                   # (start, end, sid)
    for n in (3, 2, 1):
        for i in range(len(words) - n + 1):
            gram = "".join(words[i:i + n])
            for sid, toks in cache:
                if gram in toks:
                    hits.append((i, i + n, sid))
    out = []
    for a, b, sid in hits:
        if any((a2 <= a and b <= b2 and (b2 - a2) > (b - a)) for a2, b2, _ in hits):
            continue                            # inside a longer mention
        if sid not in out:
            out.append(sid)
    return out

def resolve_scope(contract, row):
    """The contract scope (and so the site) for a ledger row: the two Askars
    by the scope name the import worked out from the focal length, a Seestar
    by its model. A second unit of the same model can't be told apart yet
    (the importer doesn't record which unit a frame came from), so a scope
    entry that carries a 'unit' in its match is skipped until it can."""
    cam = row.get("camera") if isinstance(row.get("camera"), str) else ""
    scope = row.get("scope") if isinstance(row.get("scope"), str) else ""
    if not cam and row.get("device") == "seestar":
        cam = "ZWO " + scope if scope else "ZWO Seestar S30 Pro"   # pre-1.x rows: the S30 Pro
    for s in contract["scopes"]:
        mt = s.get("match") if isinstance(s.get("match"), dict) else {}
        if "unit" in mt:
            continue
        mc = mt.get("camera") or ""
        hit = (cam and cam == mc) or (scope and "ZWO " + scope == mc) \
            or (scope and scope == s.get("name"))
        if not hit:
            continue
        if mt.get("scope") and mt["scope"] != scope:
            continue
        return s
    return None

def scopes_for_root(contract, root):
    """The scopes that file into one archive root (the two Askars share one),
    leaving out site entries that are still switched off."""
    return [s for s in contract["scopes"] if s.get("archive_root") == root
            and "unit" not in (s.get("match") or {})]

def _project_light(row):
    """Is this ledger row one light frame? Subs from a Seestar, Plan/Live
    lights from the ASIAir, and back-catalogue rows whose filename says
    Light_*.fit. Never a stack, a panel stack, a preview or a Milky Way frame."""
    st = row.get("sourceType")
    if st in ("sub", "Plan", "Live"):
        return True
    if st in _PL_DENY_SOURCETYPES:
        return False
    name = row.get("filename") if isinstance(row.get("filename"), str) else ""
    return name.lower().startswith("light_") and name.lower().endswith((".fit", ".fits", ".fts"))

def _row_night(row):
    """The row's observing night, or the one its filename stamps (baseline
    and merged rows carry none), or None. Only a real date counts."""
    night = row.get("night")
    if not night and isinstance(row.get("filename"), str):
        night = _seestar_file_night(row["filename"])
    if not isinstance(night, str):
        return None
    try:
        return date.fromisoformat(night).isoformat()   # one spelling: 20261012 is 2026-10-12
    except ValueError:
        return None

def load_capture_state(verbose=False):
    """The one human-set fact (spec §4): per dataset, auto / open / complete,
    keyed 'TARGET|SCOPE|SITE' as projects.json shows it. Written by AstroLog
    (step 3) or by hand; read here. Missing file means all auto. Values are
    read whatever their case; with verbose=True returns (state, notes,
    exposures) and the notes say what in the file was not understood."""
    path = os.path.join(STATE_DIR, "capture-state.json")
    d = _read_json_file(path)
    notes = []
    if os.path.isfile(path) and not d:
        notes.append("capture-state.json is there but could not be read (not valid JSON?): "
                     "every dataset counts as auto")
    ds = d.get("datasets") if isinstance(d.get("datasets"), dict) else d
    out, exposures = {}, {}
    for k, v in (ds or {}).items():
        if k == "datasets":
            continue
        # 1.7.2: a value may be an object: {"state": "open", "exposure": 10}
        # ('exposure' is the sub length, in seconds, for frames whose headers
        # carry none, so their hours can be added up); and 'sample' is a
        # fourth state: a quick look, kept out of the queue
        state_v, exp_v = v, None
        if isinstance(v, dict):
            state_v, exp_v = v.get("state", "auto"), v.get("exposure")
        vv = state_v.strip().lower() if isinstance(state_v, str) else None
        if isinstance(k, str) and vv in ("auto", "open", "complete", "sample"):
            out[k] = vv
        else:
            notes.append(f"capture-state.json: {k!r} = {v!r} was not understood (auto, open, complete or sample)")
            continue
        if exp_v is not None:
            try:
                if isinstance(exp_v, bool):
                    raise ValueError
                ev = float(exp_v)
                if math.isfinite(ev) and 0 < ev <= 86400:
                    exposures[k] = ev
                else:
                    raise ValueError
            except (TypeError, ValueError):
                notes.append(f"capture-state.json: {k!r} has an exposure that isn't a number of seconds: {exp_v!r}")
    if verbose:
        return out, notes, exposures
    return out

def set_capture_state(key, state_word):
    """Set the one human-set fact for one dataset (1.11.6: the To process
    tab's "Ready to process now"): 'complete' (ready whatever the quiet
    period says), 'open' (still capturing however long it has been quiet) or
    'auto' (back to the rule). `key` is the dataset's own 'TARGET|SCOPE|SITE'
    as projects.json shows it, and must be one that list holds. Only
    capture-state.json in this computer's state folder is written, keeping
    everything else in it (other datasets, an exposure note). Returns
    (ok, words)."""
    word = str(state_word or "").strip().lower()
    if word not in ("auto", "open", "complete"):
        return False, f"'{state_word}' is not a state: use complete, open or auto."
    key = str(key or "")
    doc = load_projects()
    known = {d.get("key"): (p.get("name") or p.get("target_id"), d)
             for p in ((doc or {}).get("projects") or []) if isinstance(p, dict)
             for d in (p.get("datasets") or []) if isinstance(d, dict)}
    if doc is None:
        return False, "The To process list has not been worked out on this computer yet: run --projects first."
    if key not in known:
        return False, f"The To process list has no dataset called {key!r}."
    name, ds = known[key]
    path = os.path.join(STATE_DIR, "capture-state.json")
    _confine(path, "capture-state.json")
    raw = _read_json_file(path)
    if os.path.isfile(path) and not raw and os.path.getsize(path) > 2:
        return False, ("capture-state.json is there but could not be read (not valid JSON?), so it was left "
                       "alone. Put it right, or move it aside, and try again.")
    raw = raw if isinstance(raw, dict) else {}
    box = raw["datasets"] if isinstance(raw.get("datasets"), dict) else raw
    old = box.get(key)
    if isinstance(old, dict):                         # an exposure note lives here: keep it
        box[key] = {**old, "state": word}
    elif word == "auto":
        box.pop(key, None)                            # (a key out of a dict: the rule decides again)
    else:
        box[key] = word
    os.makedirs(STATE_DIR, exist_ok=True)
    _atomic_write_json(path, raw)
    label = f"{name} on the {ds.get('scope_name') or ds.get('scope')}"
    return True, {"complete": f"{label}: marked ready to process.",
                  "open": f"{label}: kept as still capturing.",
                  "auto": f"{label}: back to the rule (ready after {QUIET_PERIOD_DAYS} nights with no new frames)."}[word]

def _latest_inventory_path():
    """The archive inventory the sweep/nightly last finished: the generation
    inventory-E.status.json names (a plain stamp, nothing else is trusted),
    else the newest file there."""
    folder = _pc_path(ARCHIVE_MOUNT)
    gen = _read_json_file(os.path.join(folder, "inventory-E.status.json")).get("generation")
    if isinstance(gen, str) and re.fullmatch(r"[0-9A-Za-z]+", gen):
        p = os.path.join(folder, f"inventory-E-{gen}.jsonl")
        if os.path.isfile(p):
            return p
    try:
        gens = sorted(f for f in os.listdir(folder)
                      if re.fullmatch(r"inventory-E-[0-9A-Za-z]+\.jsonl", f))
    except OSError:
        return None
    return os.path.join(folder, gens[-1]) if gens else None

def _iter_jsonl_rows(path):
    """Like _read_jsonl_rows, one row at a time (an archive inventory can be
    hundreds of thousands of rows, read over SMB on the Mac)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    yield r
    except OSError:
        return

def _is_link(path):
    """A symlink, or an NTFS junction (os.walk's followlinks=False skips only
    the former)."""
    isj = getattr(os.path, "isjunction", None)
    return os.path.islink(path) or bool(isj and isj(path))

def _final_target(contract, stem, subs):
    """The contract target a finished picture is of: by any catalogue code or
    known name in its file name, through the one resolver the ledger and
    --targets-draft use (so 'M64', 'M 64', 'Black Eye' and 'Black Eye Galaxy'
    all find M 64), then by the longest run of words in the name that is a
    known name ('Black_Eye_Galaxy_S50_v2'), then by the nearest folder above
    it that names one. Returns (target, how) or (None, why) with one of the
    three reasons the Observatory lists."""
    t, how = resolve_target(contract, stem)
    if t is not None:
        return t, how
    words = _flat_words(stem)
    for n in range(min(6, len(words)), 0, -1):          # longest run first
        for i in range(len(words) - n + 1):
            t = _lookup_name(contract, " ".join(words[i:i + n]))
            if t is not None:
                return t, "name in the file name"
    for d in reversed(subs):                            # nearest folder first
        t, _how = resolve_target(contract, d)
        if t is not None:
            return t, "folder name"
    if _codes_in(stem) or any(_codes_in(d) for d in subs):
        return None, "name not in the contract"
    return None, "no catalogue code or known name in the file name"

def _scan_finals(contract):
    """Finished pictures in Final Astro Images: which target each one is of
    (_final_target), the scopes its filename and subfolders name, the archive
    root a folder spells, and the day it was last saved. (None, why) when the
    folder can't be looked at. Never follows a link out of the folder."""
    if not FINALS_DIR:
        return None, "no Final Astro Images folder is configured on this computer"
    if not os.path.isdir(FINALS_DIR):
        return None, f"{FINALS_DIR} isn't there"
    found, seen = [], 0
    for dirpath, dns, fns in os.walk(FINALS_DIR):
        dns[:] = [d for d in dns if not d.startswith((".", "_"))
                  and not _is_link(os.path.join(dirpath, d))]
        for fn in fns:
            seen += 1
            if seen > _PL_FINALS_CAP:
                return found, f"Final Astro Images is very large; stopped after {_PL_FINALS_CAP:,} files"
            if fn.startswith((".", "~$")) or not fn.lower().endswith(_PL_FINAL_EXTS):
                continue                                  # ._ sidecars, Office locks
            full = os.path.join(dirpath, fn)
            rel = _rel(full, FINALS_DIR).replace("\\", "/")
            subs = rel.split("/")[:-1]                    # every folder on the way
            sub = subs[0] if subs else ""
            stem = os.path.splitext(fn)[0]
            t, why = _final_target(contract, stem, subs)
            folder_scopes = next((r for r in (_rigs_in(d, contract) for d in reversed(subs)) if r), [])
            roots = set()
            for d in subs:
                roots |= _finals_sub_roots(contract, d)
            try:                                          # the day the picture was saved (local)
                saved = date.fromtimestamp(os.path.getmtime(full)).isoformat()
            except (OSError, ValueError, OverflowError):
                saved = None
            found.append({"name": fn, "sub": sub, "folder": "/".join(subs), "rel": rel,
                          "codes": _codes_in(stem),
                          "target": t["id"] if t else None, "why": None if t else why,
                          "rigs": _rigs_in(stem, contract),
                          "folder_scopes": folder_scopes,
                          "folder_roots": roots, "saved": saved})
    return found, ""

def _finals_sub_roots(contract, sub):
    """Which archive roots a Final Astro Images subfolder names ('ZWO Askar
    Scopes', 'S30P'), or an empty set when it names none."""
    flat = re.sub(r"[\s._-]+", "", sub or "").lower()
    roots = set()
    for s in contract["scopes"]:
        root = s.get("archive_root") or ""
        if flat and flat == re.sub(r"[\s._-]+", "", root).lower():
            roots.add(root)
    return roots

_FINAL_WHY_NO_DATASET = "no dataset for that object on that scope"

def _final_candidates(f, group):
    """Which of a target's datasets this finished picture marks done (UX plan
    §6.1). `group` is [(scope id, working dict)] for the picture's target.
    Returns (marks, note, why): `marks` the scope ids it marks; when it names
    no scope and the target has more than one dataset (two Askars sharing
    one folder, or two Seestars), it marks none and `note` says why
    ('shared-final' in a scope-root folder, 'unscoped-final' elsewhere) with
    the candidates, so the Observatory can list it as ambiguous rather than
    quietly leaving a dataset unfinished; `why` is set when it fits no dataset."""
    if not group:
        return [], None, _FINAL_WHY_NO_DATASET
    rigs = f["rigs"] or f["folder_scopes"]
    if rigs:                                     # a named scope: that dataset, or nothing
        marks = [sid for sid, _d in group if sid in rigs]
        return marks, None, (None if marks else _FINAL_WHY_NO_DATASET)
    if f["folder_roots"]:                        # a scope-root folder: the datasets filed there
        cands = [sid for sid, d in group if (d["scope"].get("archive_root") or "") in f["folder_roots"]]
        if not cands:
            return [], None, _FINAL_WHY_NO_DATASET
        if len(cands) == 1:
            return cands, None, None
        return [], ("shared-final", cands), None
    cands = [sid for sid, _d in group]            # names nothing: only a one-dataset target
    if len(cands) == 1:
        return cands, None, None
    return [], ("unscoped-final", cands), None

def _row_idents(key, row):
    """The two ways one frame can be recognised across two ledgers: its bytes
    (sha256, lower-cased) and its camera path with its size. A frame is the
    same frame when either matches."""
    out = set()
    sha = row.get("sha256")
    if isinstance(sha, str) and sha:
        out.add(("sha", sha.lower()))
    size = row.get("size")
    if isinstance(size, int) and not isinstance(size, bool):
        # the hosted S50 Pro is another unit of a model that is also at home:
        # the same path and size there is another frame (Starfront phase 2),
        # so its path identity carries its camera; every other row is as before
        if row.get("camera") == STARFRONT_CAMERA:
            out.add(("path", str(key).split("|cam=")[0].lower(), size, STARFRONT_CAMERA))
        else:
            out.add(("path", str(key).split("|cam=")[0].lower(), size))
    return out

def _project_rows(state, extra_ledgers, warnings, metas=None, stats=None):
    """Every light row from this computer's ledger and the other computer's
    snapshot(s), with its ledger key and the label of the computer whose
    frame folder it sits in. Duplicates are settled by build_projects, once
    a row's dataset is known. `metas` collects each snapshot's who/when."""
    here, there = ship_sides()
    ledgers = [("this computer", here, True, ((state.ledger or {}).get("files") or {}))]
    for p in extra_ledgers:
        _confine(p, "--with-ledger")
        lf, meta = load_ledger_snapshot(p, warnings)
        if metas is not None:
            metas.append(meta)
        ledgers.append((meta.get("machine") or os.path.basename(p), there, False, lf))
    for label, loc, own, files in ledgers:
        for key, row in files.items():
            if stats is not None:
                stats["rowsAll"] = stats.get("rowsAll", 0) + 1
            try:
                if not isinstance(row, dict) or not _project_light(row):
                    continue
            except TypeError:
                if stats is not None:       # a row whose fields are not even strings
                    stats["bad"] = stats.get("bad", 0) + 1
                continue
            yield row, key, loc, own
    return [l for l, _loc, _own, _f in ledgers]

def _frame_here(row, cache=None):
    """Is this computer's copy of the frame still in its import folder?
    (Brett clears his own disks himself; the ledger isn't told.) One folder
    listing per folder when a cache is given."""
    dest, fn = row.get("dest"), row.get("filename")
    if not isinstance(dest, str) or not isinstance(fn, str):
        return False
    if cache is None:
        return os.path.isfile(os.path.join(dest, fn))
    return _dest_present(dest, fn, cache)

def run_targets_draft(state):
    """Build targets-draft.json in the state folder from this computer's own
    ledger and the other computer's snapshot (what --projects reads): every
    distinct target name, resolved against the contract, with
    the ones the contract doesn't know listed for Brett to review. Read-only
    apart from the draft itself; the contract is never touched."""
    contract = load_contract()
    for w in contract["warnings"]:
        warn(w)
    extra, names = projects_inputs(state)
    rows, notes = {}, []
    for row, _key, _loc, _own in _project_rows(state, extra, notes):
        raws = tuple(x for x in (row.get("displayName"), row.get("target"))
                     if isinstance(x, str) and x)
        if raws:
            rows.setdefault(raws, 0)
            rows[raws] += 1
    resolved, unresolved = [], []
    for raws, n in sorted(rows.items()):
        t = how = None
        for raw in raws:
            t, how = resolve_target(contract, raw, names)
            if t is not None:
                break
        if t is not None:
            resolved.append({"raw": raws[0], "target_id": t["id"], "name": target_display(t),
                             "how": how, "frames": n})
        else:
            unresolved.append({"raw": raws[0], "why": how, "frames": n})
    for w in notes:
        warn(w)
    draft = {"schema": "targets-draft/1", "generated_at": _utc_iso(),
             "contract_dir": CONTRACT_DIR, "ledgers": ["this computer"] + extra,
             "resolved": resolved, "unresolved": unresolved}
    out = os.path.join(STATE_DIR, "targets-draft.json")
    _confine(out, "--targets-draft")
    _atomic_write_json(out, draft)
    success(f"{len(resolved)} of {len(rows)} names match the contract; "
            f"draft written to {out}")
    if unresolved:
        warn(f"{len(unresolved)} name(s) the contract doesn't know yet:")
        for u in unresolved:
            print(f"   {u['raw']}  ({u['frames']} frames: {u['why']})")
        info(f"Add each one to {os.path.join(CONTRACT_DIR, 'targets.json')}: a new "
             "target, or an alias on an existing one. Then run --targets-draft again. "
             "An update never replaces that file; a newer shipped copy lands beside it "
             "as targets.json.new for you to merge.")
    return draft

# A Seestar sub's filter sits in its filename (Light_M 31_10.0s_IRCUT_20250725-221553.fit);
# the ledger row carries no filter field for Seestars, the ASIAir rows do
_PL_FILTER_RE = re.compile(r"_\d+(?:\.\d+)?s_([A-Za-z][A-Za-z0-9+-]{0,11})_\d{8}-\d{6}\.", re.I)
_PL_PANEL_RE = re.compile(r"\s·\s*\d+-\d+$")        # 'Andromeda · 1-2': an ASIAir mosaic panel

def _row_filter(row):
    flt = row.get("filter")
    if isinstance(flt, str) and flt:
        return flt
    fn = row.get("filename")
    m = _PL_FILTER_RE.search(fn) if isinstance(fn, str) else None
    return m.group(1).upper() if m else ""

def _row_mosaic(row):
    """Is this frame part of a mosaic? A Seestar '(mosaic)' name, or an ASIAir panel."""
    for x in (row.get("displayName"), row.get("target")):
        if not isinstance(x, str):
            continue
        if "mosaic" in x.lower() or _PL_PANEL_RE.search(x):
            return True
        m = MOSAIC_RE.match(x)
        if m and re.fullmatch(r"\d+-\d+", m.group(2)):
            return True
    return False

def _iso_ord(iso):
    """A night or date as a day number, 0 when it isn't one (so None sorts last)."""
    try:
        return date.fromisoformat(str(iso)[:10]).toordinal()
    except (TypeError, ValueError):
        return 0

def _day_words(iso, this_year=None):
    """'2026-10-16' as 'Fri 16 Oct' (UX plan §9.1), with the year when it isn't
    this year ('Sat 20 Dec 2025'); anything else as it is."""
    try:
        d = date.fromisoformat(str(iso)[:10])
    except (TypeError, ValueError):
        return str(iso or "?")
    year = this_year if this_year is not None else date.today().year
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}" + (f" {d.year}" if d.year != year else "")

def _hours_words(seconds, frames=0):
    """One format for durations (UX plan §9.1): minutes under an hour ('45 min'),
    hours with one decimal from an hour up ('29.4 h'); frames with no exposure
    recorded are 'hours unknown'."""
    try:
        secs = float(seconds or 0)
    except (TypeError, ValueError):
        secs = 0.0
    if secs <= 0:
        return "hours unknown" if frames else "0 min"
    if secs < 3600:
        return f"{max(1, round(secs / 60))} min"
    return f"{secs / 3600:.1f} h"

def _scope_short(name):
    """'Seestar S30 Pro' → 'S30 Pro', 'Askar FRA400' → 'FRA400': how a reason names a scope."""
    return re.sub(r"^(seestar|askar|zwo)\s+", "", str(name or ""), flags=re.I) or str(name or "?")

def dataset_sort_key(d):
    """The one order for every list of datasets, programmes or projects the
    engine writes (UX plan §6.3; the page and the panel mirror it exactly):

      1. the most recent capture first: the newest `lastNight` (projects.json
         `last_session`, or a project's `last_captured`) comes first;
      2. then, among items captured the same night, the newest `readySince`
         first (`ready_since`): for Ready to process that is the day after the
         quiet period ended, or the last night when Brett marked it complete;
         items with none sort after;
      3. then the most hours first (`hours`, or `integration_seconds` / 3600);
      4. then the name, A to Z, so equal items keep one fixed order.

    Sort ascending by this key (dates and hours are negated here). Samples
    are not treated differently: callers keep them out of the queue."""
    last = d.get("lastNight") or d.get("last_session") or d.get("last_captured") or ""
    ready = d.get("readySince") or d.get("ready_since") or ""
    hours = d.get("hours")
    if hours is None:
        hours = (d.get("integration_seconds") or 0) / 3600
    try:
        hours = float(hours)
        if not math.isfinite(hours):
            hours = 0.0
    except (TypeError, ValueError):
        hours = 0.0
    name = str(d.get("name") or d.get("target") or d.get("folder") or d.get("key") or "").lower()
    return (-_iso_ord(last), -_iso_ord(ready), -hours, name)

def _dataset_reason(status, *, scope_name, seconds, frames, last, ready_since, ready_on, final_date, year):
    """The dataset's state in plain words (UX plan §6.3), one line the page shows as it is."""
    hours = _hours_words(seconds, frames)
    scope = _scope_short(scope_name)
    if status == "ready_to_process":
        return f"ready since {_day_words(ready_since, year)} · {hours} on the {scope}"
    if status == "capturing":
        return f"still capturing · ready from {_day_words(ready_on, year)}" if ready_on \
            else "still capturing · kept open by hand"
    if status == "in_progress":
        return f"master in the folder · {hours} on the {scope}"
    if status == "done":
        return f"finished · final of {_day_words(final_date, year)}" if final_date else "finished"
    if status == "sample":
        return f"sample · {hours} on the {scope}"
    return status

def build_projects(state, extra_ledgers=(), today=None, custom_names=None, collect=None, previous=None):
    """The whole project layer as one dict (spec §7): every dataset
    (target + scope + site) with its sessions, where its frames are, and a
    status derived from the facts — never typed in. Pure read. `previous` is
    the projects.json this build replaces: when Final Astro Images or the
    archive inventory can't be read this time, the done / in-progress states
    it knew are kept rather than slipping back (UX plan §6.1)."""
    contract = load_contract()
    warnings = list(contract["warnings"])
    notices = [{"kind": "contract", "count": None, "frames": None, "text": w} for w in warnings]
    for w in CONFIG_WARNINGS:                     # a rule set to nonsense: the default, said once
        warnings.append(w)
        notices.append({"kind": "config", "count": None, "frames": None, "text": w})

    def _warn(kind, text, count=None, frames=None):
        # 1.7.2: every warning is also a notice the page can count, never regex
        warnings.append(text)
        notices.append({"kind": kind, "count": count, "frames": frames, "text": text})
    names = custom_names if isinstance(custom_names, dict) else (state.custom_names or {})
    if today is None:
        today = date.fromisoformat(observing_night(datetime.now()))   # nights, not dates
    elif isinstance(today, str):
        today = date.fromisoformat(today)

    datasets = {}            # (tid, scope_id) -> working dict
    folder_names = {}        # (tid, root) -> a folder on the archive (for archive_rel)
    unresolved, no_scope, no_night, bad_rows, rows_read = set(), 0, 0, 0, 0
    n_unresolved, n_dupes = 0, 0
    seen = {}                # frame ident -> (tid, sid) it was counted in
    here_cache = {}
    metas = []
    resolved = {}            # name -> target (or None): 175 names, 20k rows
    stats = {}
    rowgen = _project_rows(state, extra_ledgers, warnings, metas, stats)
    while True:
        try:
            row, key, loc, own = next(rowgen)
        except StopIteration as stop:
            ledger_names = stop.value
            break
        rows_read += 1
        try:
            night = _row_night(row)
            if not night:
                no_night += 1
                continue
            t = None
            for nm in (row.get("displayName"), row.get("target")):
                if isinstance(nm, str) and nm:
                    if nm not in resolved:
                        resolved[nm] = resolve_target(contract, nm, names)[0]
                    t = resolved[nm]
                    if t is not None:
                        break
            if t is None:
                nm = row.get("displayName") or row.get("target")
                if isinstance(nm, str) and nm:
                    unresolved.add(nm)
                n_unresolved += 1
                continue
            s = resolve_scope(contract, row)
            if s is None:
                no_scope += 1
                continue
            # the same frame in both ledgers (by bytes, or by camera path and
            # size) is one frame, counted where it was first seen; a second
            # copy only adds where it sits
            idents = _row_idents(key, row)
            first = next((seen[i] for i in idents if i in seen), None)
            if first is None:
                first = (t["id"], s["id"])
                for i in idents:
                    seen[i] = first
                d = datasets.setdefault(first, {"target": t, "scope": s, "nights": {},
                                                "locations": set()})
                n = d["nights"].setdefault(night, {"frames": 0, "integration": 0.0,
                                                   "bytes": 0, "exps": {}, "filters": {}, "days": set(),
                                                   "gains": set(), "sources": set(), "archived": 0,
                                                   "archiveDays": set(), "noExposure": 0})
                n["frames"] += 1
                n["sources"].add(loc)                       # 1.7.2: which computer imported it
                if row.get("archiveVerifiedAt"):
                    n["archived"] += 1
                try:
                    if row.get("gain") is not None:
                        n["gains"].add(int(row.get("gain")))
                except (TypeError, ValueError):
                    pass
                _al = row.get("archiveLocation") or row.get("archivePath")
                if isinstance(_al, str):
                    _ap = [p for p in _al.replace("\\", "/").split("/") if p]
                    if len(_ap) >= 3 and _DAY_RE.search(_ap[-2]):
                        n["archiveDays"].add("/".join(_ap[:-1]))
                dk = row.get("dayKey") if isinstance(row.get("dayKey"), str) else \
                    (_day_key(row["dest"]) if own and isinstance(row.get("dest"), str) else None)
                if dk:
                    n["days"].add(dk)
                if row.get("device") == "seestar":
                    d["seestar"] = True
                try:
                    secs = float(row.get("exposureSeconds") or 0)
                    if math.isfinite(secs) and 0 <= secs <= 86400:
                        n["integration"] += secs
                        if secs > 0:                      # for the Observatory's drawer
                            ek = f"{secs:g}"
                            n["exps"][ek] = n["exps"].get(ek, 0) + 1
                        else:
                            n["noExposure"] += 1
                    else:
                        n["noExposure"] += 1
                except (TypeError, ValueError, OverflowError):
                    n["noExposure"] += 1
                try:
                    sz = int(row.get("size") or 0)
                    if 0 < sz < 10 ** 12:
                        n["bytes"] += sz
                except (TypeError, ValueError, OverflowError):
                    pass
                flt = _row_filter(row)
                if flt:
                    n["filters"][flt] = n["filters"].get(flt, 0) + 1
                if _row_mosaic(row):
                    d["mosaic"] = True
            else:
                d = datasets[first]
                n_dupes += 1
                for i in idents:                 # a third copy at this path is the same frame
                    seen.setdefault(i, first)
            arel = row.get("archiveLocation") or row.get("archivePath")
            if arel or row.get("archiveVerifiedAt"):
                d["locations"].add("chillblast_archive")
                if isinstance(arel, str):
                    parts = [p for p in arel.replace("\\", "/").split("/") if p]
                    if len(parts) >= 2 and not parts[1].startswith("_"):
                        folder_names.setdefault((t["id"], parts[0]), parts[1])
            if own:
                if _frame_here(row, here_cache):
                    d["locations"].add(loc)
            elif row.get("here") is True:           # the snapshot checked its disk when written
                d["locations"].add(loc)
            elif "here" not in row and isinstance(row.get("dest"), str):
                d["locations"].add(loc + "-unchecked")   # an older snapshot: its ledger says so
        except (TypeError, ValueError, AttributeError, OverflowError):
            bad_rows += 1                           # a row that is not a ledger row
    bad_rows += stats.get("bad", 0)
    if bad_rows:
        _warn("unreadable", f"{bad_rows} ledger row(s) could not be read and were not counted", count=bad_rows)
    # the calibration frames linked into each session's Day folder: this computer's
    # ledger and the other's snapshot together (a Seestar needs none of ours)
    cal_idx = _calibration_index([_calibration_links(state.ledger)]
                                 + [m.get("calibration") for m in metas if isinstance(m, dict)])
    for d in datasets.values():
        for n in d["nights"].values():
            n["cal"] = _calibration_for(cal_idx, n["days"])
            n["calDetail"] = _calibration_detail_for(cal_idx, n["days"]) if not d.get("seestar") else None
            n["days"] = sorted(n["days"])
    if unresolved:
        _warn("unknown_names", f"{len(unresolved)} target name(s) the contract doesn't know "
              f"(run --targets-draft to list them); their {n_unresolved:,} frames are not counted",
              count=len(unresolved), frames=n_unresolved)
    if no_scope:
        _warn("no_scope", f"{no_scope} frame(s) have no scope recorded (older ASIAir rows) "
              f"and were not counted", count=no_scope, frames=no_scope)
    if no_night:
        _warn("no_night", f"{no_night} frame(s) carry no night and were not counted", count=no_night, frames=no_night)

    # What the archive itself shows: masters per target and root, from the
    # PC's newest inventory. Every folder that resolves to the target counts
    # (a renamed folder is still that target's), and the folder the
    # inventory saw wins for archive_rel: it is the one that exists.
    masters = {}             # (tid, root) -> [names]
    day_sizes = {}           # 1.7.2: archive Day folder rel -> what sits in it (the night panel)
    inv_path = _latest_inventory_path()
    folder_cache = {}
    if inv_path:
        for r in _iter_jsonl_rows(inv_path):
            root, folder, rel = r.get("camera"), r.get("target"), r.get("relpath")
            if r.get("retired") or not isinstance(root, str) or not isinstance(folder, str) \
                    or not isinstance(rel, str) or "/" not in rel:
                continue
            _rp = rel.split("/")
            if len(_rp) >= 4 and _DAY_RE.search(_rp[2]):
                _ds = day_sizes.setdefault("/".join(_rp[:3]), {"files": 0, "bytes": 0, "autostacks": 0,
                                                                "autostackBytes": 0, "workingBytes": 0})
                try:
                    _sz = int(r.get("size") or 0)
                except (TypeError, ValueError):
                    _sz = 0
                _ds["files"] += 1; _ds["bytes"] += _sz
                if SHIP_WORKING in _rp[3:-1]:
                    _ds["workingBytes"] += _sz
                elif _rp[-1].startswith("Stacked_") or r.get("kind") == "stack":
                    _ds["autostacks"] += 1; _ds["autostackBytes"] += _sz
            if (root, folder) not in folder_cache:
                t, _how = resolve_target(contract, folder, names)
                folder_cache[(root, folder)] = t["id"] if t else None
                if t:
                    folder_names[(t["id"], root)] = folder
            tid = folder_cache[(root, folder)]
            if tid is None:
                continue
            name = rel.rsplit("/", 1)[1]
            if _desk_kind(name, rel.rsplit("/", 1)[0]) == "master" and not _PL_CAL_RE.search(rel):
                masters.setdefault((tid, root), []).append(name)
    elif not os.path.isdir(ARCHIVE_MOUNT):
        _warn("inventory_missing", "the archive isn't mounted, so its inventory (masters, In progress) "
              "wasn't checked")
    else:
        _warn("inventory_missing", "no archive inventory was found; masters (In progress) "
              "were not checked — run --inventory on the PC first")

    finals, finals_note = _scan_finals(contract)
    if finals is None:
        _warn("finals_unchecked", f"finished pictures were not checked: {finals_note}")
    elif finals_note:
        _warn("finals_note", finals_note)

    capture_state, cs_notes, cs_exposures = load_capture_state(verbose=True)
    for w in cs_notes:
        _warn("capture_state_bad", w)
    per_target = {}
    for (tid, sid), d in datasets.items():
        per_target.setdefault(tid, []).append((sid, d))

    # Which dataset each finished picture marks (UX plan §6.1). A picture that
    # fits no dataset is listed with its reason; one that names no scope while
    # the target has several datasets is listed as ambiguous and marks none.
    _FINALS_LIST_CAP = 200
    finals_by_target = {}        # tid -> [picture dicts with "marks"]
    finals_unmatched, finals_ambiguous = [], []
    n_unmatched = n_ambiguous = 0
    for f in finals or []:
        if f["target"] is None:
            why = f["why"]
        else:
            group = per_target.get(f["target"]) or []
            marks, note, why = _final_candidates(f, group)
            if why is None:
                f["marks"], f["note"] = marks, note
                finals_by_target.setdefault(f["target"], []).append(f)
                if note:
                    n_ambiguous += 1
                    if len(finals_ambiguous) < _FINALS_LIST_CAP:
                        finals_ambiguous.append({"file": f["rel"], "target": f["target"],
                                                 "scopes": list(note[1])})
                continue
        n_unmatched += 1
        if len(finals_unmatched) < _FINALS_LIST_CAP:
            finals_unmatched.append({"file": f["name"], "folder": f["folder"], "why": why})
    if n_unmatched:
        _warn("finals_unmatched", f"{n_unmatched} finished picture(s) match no dataset"
              + (f" (the first {_FINALS_LIST_CAP} are listed)" if n_unmatched > _FINALS_LIST_CAP else "")
              + ": a catalogue code or known name, and the scope, in the file name or its folder would place them",
              count=n_unmatched)
    if n_ambiguous:
        _warn("finals-ambiguous", f"{n_ambiguous} finished picture(s) could be of either Askar (or of either "
              "Seestar) and mark neither dataset done"
              + (f" (the first {_FINALS_LIST_CAP} are listed)" if n_ambiguous > _FINALS_LIST_CAP else "")
              + ": name the scope in the file name, or file it in the scope's folder", count=n_ambiguous)

    # States kept from the previous build when an input can't be read (§6.1):
    # a dataset that was done stays done while Final Astro Images is
    # unreadable; one in progress stays so while the inventory is missing.
    # Nothing is kept when there is no previous file (a fresh build).
    kept_states, states_kept_from = {}, None
    lost = ([] if finals is not None else ["Final Astro Images"]) + ([] if inv_path else ["the archive inventory"])
    if lost and isinstance(previous, dict) and previous.get("schema") == "projects/1" \
            and isinstance(previous.get("projects"), list):
        for pp in previous["projects"]:
            for pe in (pp.get("datasets") if isinstance(pp, dict) else None) or []:
                if not isinstance(pe, dict) or not isinstance(pe.get("key"), str):
                    continue
                if (pe.get("status") == "done" and finals is None) \
                        or (pe.get("status") == "in_progress" and not inv_path):
                    kept_states[pe["key"]] = pe
        if kept_states:
            states_kept_from = previous.get("states_kept_from") or previous.get("generated_at")
            _warn("states_kept", f"states kept from {states_kept_from}: {' and '.join(lost)} could not be read, "
                  f"so {len(kept_states)} dataset(s) keep the done / in progress state they had",
                  count=len(kept_states))
    out_projects = {}
    for tid, group in sorted(per_target.items()):
        for sid, d in sorted(group):
            t, s = d["target"], d["scope"]
            root = s.get("archive_root") or ""
            site = s.get("site") or contract["default_site"]
            nights = sorted(d["nights"])
            last = nights[-1]
            days_since = (today - date.fromisoformat(last)).days
            key = f"{tid}|{sid}|{site}"
            cstate = capture_state.pop(key, "auto")
            sample = cstate == "sample"               # 1.7.2: a quick look, Brett's flag
            if sample:
                cstate = "auto"                       # its status is still worked out
            exp_note = cs_exposures.get(key)
            if exp_note:
                for n in d["nights"].values():        # frames with no exposure recorded: Brett's note
                    if n["noExposure"] and n["integration"] == 0:
                        n["integration"] = n["frames"] * exp_note
                        n["integrationFromNote"] = True
            folder = folder_names.get((tid, root))
            shared_root = len(scopes_for_root(contract, root)) > 1
            notes = []

            own_masters = []
            for m in masters.get((tid, root), []):
                rigs = _rigs_in(m, contract)
                if not rigs or sid in rigs:
                    own_masters.append(m)
                    if not rigs and shared_root:
                        notes.append("shared-folder")
            done_files, final_date = [], None
            for f in finals_by_target.get(tid, []):
                if sid in f.get("marks", ()):
                    done_files.append(f["name"])
                    if f.get("saved") and (final_date is None or f["saved"] > final_date):
                        final_date = f["saved"]              # the newest finished picture
                elif f.get("note") and sid in f["note"][1]:
                    notes.append(f["note"][0])                # could be this dataset's, or the other's

            if done_files:
                status = "done"
            elif own_masters:
                status = "in_progress"
            elif cstate == "open":
                status = "capturing"
            elif cstate == "complete":
                status = "ready_to_process"
            else:
                status = "capturing" if days_since <= QUIET_PERIOD_DAYS else "ready_to_process"

            # §6.1: an input that couldn't be read never pulls a dataset back
            kept = kept_states.get(key)
            if kept is not None and status != "done":
                if kept["status"] == "done":
                    status, done_files = "done", [x for x in (kept.get("finals") or []) if isinstance(x, str)]
                    final_date = kept.get("final_date") if isinstance(kept.get("final_date"), str) else None
                elif kept["status"] == "in_progress" and status != "in_progress":
                    status, own_masters = "in_progress", [x for x in (kept.get("masters") or []) if isinstance(x, str)]
                else:
                    kept = None
            else:
                kept = None

            integration = round(sum(n["integration"] for n in d["nights"].values()))
            frames = sum(n["frames"] for n in d["nights"].values())
            no_exposure = sum(n["noExposure"] for n in d["nights"].values())
            # §6.2: under SAMPLE_MINUTES of light with nothing made from it is a
            # sample, not a project; a hand-set open / complete still wins, and
            # frames with no exposure recorded can't be judged by their hours
            sample_source = "capture-state.json" if sample else None
            if not sample and status in ("capturing", "ready_to_process") and cstate == "auto" \
                    and integration < SAMPLE_MINUTES * 60 and not (integration == 0 and no_exposure):
                sample, sample_source = True, "sample-rule"
            if sample and (own_masters or done_files):
                _warn("capture_state_bad", f"capture-state.json marks {key} as a sample, but a master or a "
                      f"finished picture names it, so it stays a project")
                sample, sample_source = False, None
            if sample:
                status = "sample"
            ready_on = ready_since = None
            if status == "capturing" and cstate != "open":
                ready_on = (date.fromisoformat(last) + timedelta(days=QUIET_PERIOD_DAYS + 1)).isoformat()
            elif status == "ready_to_process":                 # §6.3: the day it became ready
                ready_since = last if cstate == "complete" else \
                    (date.fromisoformat(last) + timedelta(days=QUIET_PERIOD_DAYS + 1)).isoformat()
            entry = {
                "key": key, "scope": sid, "scope_name": s.get("name"), "site": site,
                "status": status, "capture_state": cstate,
                "capture_state_source": sample_source or ("capture-state.json" if cstate != "auto" else "rule"),
                "sample": sample,
                "nights": len(nights), "frames": frames,
                "integration_seconds": integration,
                "frames_without_exposure": no_exposure,
                "first_session": nights[0], "last_session": last,
                "locations": sorted(d["locations"]),
                "archive_rel": f"{root}/{folder}" if folder else None,
                # UX plan §6.1 / §6.3: the state's date and its reason in words
                "ready_since": ready_since,
                "final_date": final_date,
                "new_frames_since_final": bool(status == "done" and final_date and last > final_date),
                "reason": _dataset_reason(status, scope_name=s.get("name"), seconds=integration, frames=frames,
                                          last=last, ready_since=ready_since, ready_on=ready_on,
                                          final_date=final_date, year=today.year),
            }
            if kept is not None:
                entry["state_kept_from"] = states_kept_from
            if exp_note:
                entry["exposure_override"] = exp_note
            if ready_on:
                entry["ready_on"] = ready_on
            if d.get("seestar"):
                entry["calibration"] = {"applies": False, "mode": "inCamera"}   # the Seestar calibrates itself
            else:
                cal = {"biases": 0, "darks": 0, "flats": 0, "shipped": 0}
                with_cal = 0
                for n in d["nights"].values():
                    c = n.get("cal") or {}
                    for k in cal:
                        cal[k] += c.get(k, 0)
                    if c.get("darks") or c.get("flats"):
                        with_cal += 1
                entry["calibration"] = {"applies": True, "mode": "tracked", **cal, "nights_with": with_cal,
                                        "nights": len(nights), "nights_without": len(nights) - with_cal,
                                        "missing": [k for k in ("darks", "flats") if not cal[k]]}
            # 1.7.2: the night panel's rows, one per night, oldest first
            entry["sessions"] = []
            for nt in nights:
                n = d["nights"][nt]
                try:
                    morning = (date.fromisoformat(nt) + timedelta(days=1)).isoformat()
                except ValueError:
                    morning = None
                sess = {"night": nt, "morning": morning, "frames": n["frames"],
                        "seconds": round(n["integration"]),
                        "integrationFromNote": bool(n.get("integrationFromNote")),
                        "framesWithoutExposure": n["noExposure"],
                        "exposures": dict(n.get("exps", {})), "filters": dict(n.get("filters", {})),
                        "gains": sorted(n["gains"]), "importedOn": sorted(n["sources"]),
                        "archived": n["archived"], "dayKeys": list(n["days"]),
                        "archiveDays": sorted(n["archiveDays"]),
                        "calibration": (None if d.get("seestar") else
                                        {**{k: (n.get("cal") or {}).get(k, 0) for k in ("darks", "flats", "biases", "shipped")},
                                         **(n.get("calDetail") or {})})}
                on_disk = [day_sizes[a] for a in sess["archiveDays"] if a in day_sizes]
                if on_disk:
                    sess["archive"] = {k: sum(x[k] for x in on_disk)
                                       for k in ("files", "bytes", "autostacks", "autostackBytes", "workingBytes")}
                entry["sessions"].append(sess)
            if own_masters:
                entry["masters"] = sorted(own_masters)[:20]
                if "shared-folder" in notes:
                    entry["master_owner_uncertain"] = {
                        "candidates": [x["id"] for x in scopes_for_root(contract, root)],
                        "masters": sorted(m for m in own_masters if not _rigs_in(m, contract))[:20]}
            if done_files:
                entry["finals"] = sorted(set(done_files))[:20]
            if notes:
                entry["attribution"] = sorted(set(notes))
            p = out_projects.setdefault(tid, {"target_id": tid, "name": target_display(t),
                                              "datasets": []})
            p["datasets"].append(entry)

    for key in sorted(capture_state):
        _warn("capture_state_bad", f"capture-state.json names a dataset that doesn't exist: {key}")
    projects = []
    state_counts = {k: 0 for k in PROJECT_STATES}
    state_hours = {k: 0.0 for k in PROJECT_STATES}
    for tid, p in out_projects.items():
        ds = p["datasets"]
        real = [e for e in ds if not e.get("sample")] or ds     # a quick look never drives the project
        rank = min(PROJECT_STATES.index(e["status"]) for e in real)
        p["status"] = PROJECT_STATES[rank]
        p["to_process"] = any(e["status"] == "ready_to_process" and not e.get("sample") for e in ds)
        p["last_captured"] = max(e["last_session"] for e in ds)
        p["integration_seconds"] = sum(e["integration_seconds"] for e in ds)
        p["ready_since"] = max((e["ready_since"] for e in ds if e.get("ready_since")), default=None)
        ds.sort(key=dataset_sort_key)                            # §6.3: one order everywhere
        for e in ds:
            state_counts[e["status"]] += 1
            state_hours[e["status"]] += e["integration_seconds"] / 3600
        projects.append(p)
    projects.sort(key=dataset_sort_key)
    state_hours = {k: round(v, 1) for k, v in state_hours.items()}
    # a warning added by a helper (the snapshot loader) is a notice too
    _pool, _ordered = list(notices), []
    for w in warnings:                            # one notice per warning, in the warnings' order
        hit = next((n for n in _pool if n["text"] == w), None)
        if hit is not None:
            _pool.remove(hit)
        else:
            kind = ("snapshot_age" if ("record on the archive is" in w or "newer importer" in w or "snapshot" in w)
                    else "other")
            hit = {"kind": kind, "count": None, "frames": None, "text": w}
        _ordered.append(hit)
    notices[:] = _ordered
    if isinstance(collect, dict):               # build_observatory reads the working dicts
        collect["datasets"] = datasets
        collect["contract"] = contract

    return {"schema": "projects/1", "generated_at": _utc_iso(),
            "as_of_night": today.isoformat(),
            "quiet_period_days": QUIET_PERIOD_DAYS,
            # UX plan §6: the three rules, the per-state counts (samples outside the
            # four), the pictures that fit no dataset, and what was kept from last time
            "rules": {"quietDays": QUIET_PERIOD_DAYS, "sampleMinutes": SAMPLE_MINUTES,
                      "activeWindowNights": ACTIVE_WINDOW_NIGHTS},
            "state_counts": state_counts, "state_hours": state_hours,
            "finals_unmatched": finals_unmatched, "finals_unmatched_count": n_unmatched,
            "finals_ambiguous": finals_ambiguous, "finals_ambiguous_count": n_ambiguous,
            "states_kept_from": states_kept_from,
            "sources": {"ledgers": ledger_names, "rows": rows_read,
                        "rows_all": stats.get("rowsAll", 0),
                        "dropped": {"unknown_names": n_unresolved, "no_scope": no_scope,
                                    "no_night": no_night, "unreadable": bad_rows,
                                    "duplicates": n_dupes},
                        "unknown_names": sorted(unresolved)[:60],
                        "unknown_name_count": len(unresolved),
                        "snapshots": metas,
                        "inventory": os.path.basename(inv_path) if inv_path else None,
                        "finals_dir": FINALS_DIR or None,
                        "capture_state": bool(capture_state)},
            "warnings": warnings, "notices": notices, "projects": projects}

# ── The Observatory (1.7.0): the Astro Archive Observatory's page, fed live ──
# The dataset shape is the artifact's (29 Aug 2026 build_dataset.py), so its
# page renders unchanged: scopes[], targets[] with programmes[] and
# statusCards[], sessions[] (one target, one scope, one night), totals,
# health[] and reconciliation[]. It is made in the SAME pass as projects.json
# (run_projects writes both files), so the two views never disagree. Pure read.
OBS_STATE = {"capturing": "captured", "ready_to_process": "stacked",
             "in_progress": "processing", "done": "complete", "sample": "sample"}
OBS_COLOURS = {"yellow": "#eda100", "green": "#3cb554", "black": "#0a0a0a", "blue": "#3987e5",
               "red": "#e05a5a", "pink": "#d66bc9", "purple": "#8f80ea", "orange": "#ec835a",
               "grey": "#7a849b", "gray": "#7a849b", "white": "#edf1f8"}
OBS_ATTRIBUTION = {"shared-folder": "shared Askar folder: the master may be the other Askar's"}

def _obs_where(locs, here_label, there_label):
    out = []
    for l in locs or ():
        if l == "chillblast_archive":
            out.append("on the archive")
        elif l.endswith("-unchecked"):
            out.append(f"on the {there_label} (per its ledger)")
        elif l == ship_sides()[0]:
            out.append(f"on this {here_label}")
        else:
            out.append(f"on the {there_label}")
    return sorted(set(out))

def _obs_number(v):
    """A real, finite number or None (a bool or NaN from a hand-edited file is not one)."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None

def _obs_date(iso):
    """'2026-09-12' as '12 Sep 2026'; anything else as it is."""
    try:
        return date.fromisoformat(str(iso)).strftime("%-d %b %Y") if not IS_WINDOWS \
            else date.fromisoformat(str(iso)).strftime("%d %b %Y").lstrip("0")
    except (TypeError, ValueError):
        return str(iso or "?")

def _obs_path(arel):
    """The dataset's folder on the archive, written the way its label is
    (E:\\Astro Image Data\\S30P\\…, or /Volumes/…/S30P/… on a Mac label)."""
    label = str(ARCHIVE_LABEL or "")
    sep = "/" if ("/" in label and "\\" not in label) else "\\"
    return label.rstrip("\\/") + sep + arel.replace("/", sep)

def _obs_inventory_at(name):
    """The inventory generation's time, from its file name (inventory-E-20261009T033012Z.jsonl)."""
    m = re.search(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z", str(name or ""))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}:{m.group(5)}:{m.group(6)}+00:00" if m else None

# ── Phase 2 of the Observatory UX plan ("scope first", 29 Oct 2026) ──────────
# The landing screen is one card per UNIT: each Seestar is its own unit, and
# the ZWO camera is ONE unit for both Askars, since it moves between them.
# Everything below is additive to observatory/1 (the iOS app reads the record):
# nothing is removed or renamed. The field names are the agreement in
# docs/ux-observatory-25oct/PHASE2-CONTRACT.md.
OBS_STATE_WORDS = {"capturing": "Still capturing", "ready_to_process": "Ready to process",
                   "in_progress": "Finish it", "done": "Done", "sample": "Sample"}

def _obs_next_action(e, year):
    """One dataset's first unfinished step, in plain words (the contract's
    wordings; dates 'Sat 31 Oct', hours as the reasons write them). Where the
    ASIAir's darks or flats are missing that comes first, but only while the
    dataset is still capturing or ready: a master or a final already exists
    past that point, so the missing frames are no longer the next step.
    Returns (words, calMissing)."""
    status = e.get("status")
    calib = e.get("calibration") or {}
    missing = [m for m in (calib.get("missing") or []) if isinstance(m, str)]
    if calib.get("applies") and missing and status in ("capturing", "ready_to_process"):
        return "Darks or flats missing: " + " and ".join(missing), True
    if status == "capturing":
        return (("Still capturing · ready from " + _day_words(e["ready_on"], year)) if e.get("ready_on")
                else "Still capturing · kept open by hand"), False
    if status == "ready_to_process":
        n, fr = int(e.get("nights") or 0), int(e.get("frames") or 0)
        return (f"Next step: collect the lights ({n} night{'' if n == 1 else 's'}, "
                f"{fr:,} frame{'' if fr == 1 else 's'})"), False
    if status == "in_progress":
        return "Finish it · master in the folder", False
    if status == "done":
        return (("Done · final of " + _day_words(e["final_date"], year)) if e.get("final_date") else "Done"), False
    if status == "sample":
        return "Sample · " + _hours_words(e.get("integration_seconds"), e.get("frames")), False
    return str(status or "?"), False

def _obs_dataset_summary(prog):
    """The short form of a programme that a unit's `current` list and the This
    month list carry. Built one way from the programme, so the card and the
    month's item never disagree with the dataset they stand for."""
    return {"tid": prog.get("tid"), "target": prog.get("target"), "codes": list(prog.get("codes") or []),
            "camera": prog.get("camera"), "scopeId": prog.get("scopeId"),
            "state": prog.get("status"), "stateWord": prog.get("stateWord"),
            "hours": prog.get("hours"), "frames": prog.get("lights"), "nights": prog.get("nights"),
            "firstNight": prog.get("firstNight"), "lastNight": prog.get("lastNight"),
            "readySince": prog.get("readySince"), "reason": prog.get("reason"),
            "nextAction": prog.get("nextAction"), "calMissing": bool(prog.get("calMissing")),
            "mosaic": bool(prog.get("mosaic"))}

def _obs_unit(uid, label, name, kind, scopes, by_scope, in_window):
    """One card's unit. `scopes` are its contract scopes in order (one for a
    Seestar, both Askars for the ZWO), each {id, name, colour}; `by_scope`
    maps a scope id to its [(programme, {night: {hours, frames}})]."""
    on, night_hours = None, {}
    for sc in scopes:
        for prog, nights in by_scope.get(sc["id"], []):
            for nt, hf in nights.items():
                night_hours[nt] = night_hours.get(nt, 0.0) + hf["hours"]
                # the newest session says which scope the camera is on; the same
                # night on both (a data slip) goes to the one with more frames,
                # then to the first in the contract's order
                if on is None or (nt, hf["frames"]) > on[0]:
                    on = ((nt, hf["frames"]), sc)
    on_scope = on[1] if on else (scopes[0] if scopes else None)
    last_out = max(night_hours) if night_hours else None
    progs = [prog for sc in scopes for prog, _n in by_scope.get(sc["id"], [])]
    # the datasets with frames inside the window, newest first, at most two; a
    # sample is a quick look, kept out of every queue (UX plan §6.2), so it is
    # not a card's current project either
    current = sorted((prog for sc in scopes for prog, nights in by_scope.get(sc["id"], [])
                      if prog.get("status") != "sample" and any(in_window(nt) for nt in nights)),
                     key=dataset_sort_key)[:2]
    more = [p for p in progs if p.get("status") == "ready_to_process" and not any(p is c for c in current)]
    # a finished dataset stays on the card until the unit's next night out: its
    # final must be newer than the newest night with frames (dates compare as ISO)
    done = [p for p in progs if p.get("status") == "done" and isinstance(p.get("finalDate"), str)
            and last_out and p["finalDate"] > last_out]
    latest = max(done, key=lambda p: (p["finalDate"], dataset_sort_key(p)), default=None)
    return {"id": uid, "label": label, "name": name, "kind": kind,
            "scopeIds": [sc["id"] for sc in scopes], "scopes": [sc["name"] for sc in scopes],
            "colour": (on_scope or {}).get("colour"), "short": uid,
            "onScope": on_scope["name"] if on_scope else None,
            "onScopeId": on_scope["id"] if on_scope else None,
            "onScopeCurrent": bool(on and in_window(on[0][0])),
            "active": any(in_window(nt) for nt in night_hours), "lastOut": last_out,
            "current": [_obs_dataset_summary(p) for p in current],
            "moreReady": len(more),
            "moreReadyHours": round(float(sum(float(p.get("hours") or 0) for p in more)), 1),
            "strip": [{"night": nt, "hours": round(h, 2)} for nt, h in sorted(night_hours.items()) if in_window(nt)],
            "latestDone": ({"tid": latest.get("tid"), "target": latest.get("target"),
                            "codes": list(latest.get("codes") or []), "camera": latest.get("camera"),
                            "scopeId": latest.get("scopeId"), "finalDate": latest.get("finalDate")}
                           if latest else None)}

def _obs_units(out_scopes, contract, rows, in_window):
    """The cards' units in the fixed card order: `scopeOrder` (the contract's
    order, scopes with frames only) with the two Askars collapsed into ONE
    'ZWO' unit at the position of the first of them. `rows` are the datasets
    as (scope id, programme, {night: {hours, frames}})."""
    by_scope = {}
    for sid, prog, nights in rows:
        by_scope.setdefault(sid, []).append((prog, nights))
    askars, cam_name = [], CAMERA_NAME
    for x in contract.get("scopes") or []:          # both Askars, whether or not each has frames
        if not isinstance(x, dict) or "unit" in (x.get("match") or {}):
            continue
        camn = str(((x.get("match") or {}).get("camera")) or x.get("name") or "")
        if "seestar" not in camn.lower():
            askars.append({"id": x.get("id"), "name": str(x.get("name") or x.get("id")),
                           "colour": OBS_COLOURS.get(str(x.get("colour") or "").lower())})
            if (x.get("match") or {}).get("camera"):
                cam_name = str(x["match"]["camera"])
    units, zwo_done = [], False
    for sc in out_scopes:
        if sc.get("kind") == "seestar":
            me = {"id": sc["id"], "name": sc["camera"], "colour": sc.get("colour")}
            units.append(_obs_unit(sc["id"], _scope_short(sc["camera"]), sc["camera"], "seestar",
                                   [me], by_scope, in_window))
        elif not zwo_done:
            zwo_done = True
            # the contract's Askars in its order, both of them even when only one
            # has frames (the camera can be on either); with no Askar in the
            # contract at all, the scope itself stands in
            units.append(_obs_unit("ZWO", "ZWO", cam_name, "askar",
                                   askars or [{"id": sc["id"], "name": sc["camera"], "colour": sc.get("colour")}],
                                   by_scope, in_window))
    return units

def observatory_from(doc, collect, state=None, now=None, pending=None, starfront=None):
    """The Observatory's dataset from one build_projects() result and the
    working dicts it collected. No I/O. `pending` is the last scan's summary
    (read_scan_summary), so the page can say what is still on a camera.
    `starfront` is starfront_section(): when a scan has run, the record gains
    the `starfront` section, the Starfront unit card and scope (1.10.0);
    None adds nothing, so an older record is unchanged."""
    datasets = (collect or {}).get("datasets") or {}
    contract = (collect or {}).get("contract") or {}
    scope_order = {x.get("id"): i + 1 for i, x in enumerate(contract.get("scopes") or []) if isinstance(x, dict)}
    scope_kind = {}
    for x in contract.get("scopes") or []:
        if isinstance(x, dict):
            camn = str(((x.get("match") or {}).get("camera")) or x.get("name") or "")
            scope_kind[x.get("id")] = "seestar" if "seestar" in camn.lower() else "askar"
    here_side, there_side = ship_sides()
    here_label = "PC" if here_side == "pc" else "Mac"
    there_label = "PC" if there_side == "pc" else "Mac"
    today = doc.get("as_of_night")
    quiet = doc.get("quiet_period_days", QUIET_PERIOD_DAYS)
    by_key = {(p["target_id"], e["scope"]): (p, e)
              for p in doc["projects"] for e in p["datasets"]}
    # phase 2: the active window is the as-of night and the activeWindowNights - 1
    # before it ("the last 30 nights"); a scope, a unit or a dataset with frames
    # inside it is active
    try:
        as_of = date.fromisoformat(str(today)[:10])
    except (TypeError, ValueError):
        as_of = None
    try:
        window_n = max(1, int((doc.get("rules") or {}).get("activeWindowNights") or ACTIVE_WINDOW_NIGHTS))
    except (TypeError, ValueError):
        window_n = ACTIVE_WINDOW_NIGHTS
    year = as_of.year if as_of else date.today().year

    def in_window(night):
        try:
            return as_of is not None and (as_of - date.fromisoformat(str(night)[:10])).days < window_n
        except (TypeError, ValueError):
            return False
    unit_rows = []                              # (scope id, programme, {night: {hours, frames}})
    scopes, sessions, targets = {}, [], {}
    nights_all, tot_bytes, tot_frames, tot_secs = set(), 0, 0, 0.0
    for (tid, sid), d in sorted(datasets.items()):
        pe = by_key.get((tid, sid))
        if pe is None:
            continue                            # a dataset with no counted night
        p, e = pe
        t, s = d["target"], d["scope"]
        cam = str(s.get("name") or sid)
        name = str(target_display(t))           # 'Spiral Galaxy (M 106)': never two targets as one
        codes = [c for c in (t.get("codes") or []) if isinstance(c, str)] \
            if isinstance(t.get("codes"), list) else []
        nights = d["nights"]
        frames = sum(n["frames"] for n in nights.values())
        secs = sum(n["integration"] for n in nights.values())
        nbytes = sum(n.get("bytes", 0) for n in nights.values())
        hours = round(secs / 3600, 2)
        sc = scopes.setdefault(cam, {"camera": cam, "id": sid, "frames": 0, "hours": 0.0,
                                     "nights": set(), "bytes": 0, "first": None, "last": None,
                                     "colour": OBS_COLOURS.get(str(s.get("colour") or "").lower()),
                                     "order": scope_order.get(sid, 99),
                                     "kind": scope_kind.get(sid) or ("seestar" if d.get("seestar") else "askar")})
        sc["frames"] += frames; sc["hours"] += secs / 3600; sc["bytes"] += nbytes
        sc["nights"].update(nights)
        nights_all.update(nights)
        sc["first"] = min(x for x in (sc["first"], min(nights)) if x)
        sc["last"] = max(x for x in (sc["last"], max(nights)) if x)
        tot_bytes += nbytes; tot_frames += frames; tot_secs += secs
        filters, exps = {}, {}
        for nt, n in sorted(nights.items()):
            nf = dict(n.get("filters", {}))
            rest = n["frames"] - sum(nf.values())
            if rest > 0:
                nf["unrecorded"] = rest
            for k, v in nf.items():
                filters[k] = filters.get(k, 0) + v
            for k, v in n.get("exps", {}).items():
                exps[k] = exps.get(k, 0) + v
            _sess = next((x for x in (e.get("sessions") or []) if x.get("night") == nt), {})
            sessions.append({"target": name, "camera": cam, "night": nt, "frames": n["frames"],
                             "hours": round(n["integration"] / 3600, 3),
                             "filters": nf, "exps": dict(n.get("exps", {})),
                             "askar": {}, "stackOnly": False,
                             "cal": None if d.get("seestar") else
                             {k: (n.get("cal") or {}).get(k, 0) for k in ("darks", "flats", "biases")},
                             # 1.7.2: the night panel
                             "morning": _sess.get("morning"), "gains": _sess.get("gains") or [],
                             "importedOn": _sess.get("importedOn") or [], "archived": _sess.get("archived", 0),
                             "framesWithoutExposure": _sess.get("framesWithoutExposure", 0),
                             "integrationFromNote": bool(_sess.get("integrationFromNote")),
                             "dayKeys": _sess.get("dayKeys") or [], "archiveDays": _sess.get("archiveDays") or [],
                             "calDetail": _sess.get("calibration"), "archive": _sess.get("archive")})
        state_id = OBS_STATE.get(e["status"], "captured")
        where = _obs_where(e.get("locations"), here_label, there_label)
        masters, finals = e.get("masters") or [], e.get("finals") or []
        last_txt = _obs_date(e["last_session"])
        if e["status"] == "done":
            evidence = ("finished picture " + os.path.basename(finals[0])) if finals else "a finished picture names it"
            if e.get("new_frames_since_final"):
                evidence += f"; new frames since (last session {last_txt})"
            action = ""
        elif e["status"] == "sample":
            evidence = (f"a quick look: {_hours_words(e.get('integration_seconds'), e.get('frames'))} of light"
                        + (" (your flag)" if e.get("capture_state_source") == "capture-state.json"
                           else f" (under {SAMPLE_MINUTES} min)") + "; kept out of the queue")
            action = ""
        elif e["status"] == "in_progress":
            evidence = ("master saved: " + os.path.basename(masters[0])) if masters else "a master of yours is saved"
            action = "Finish it: process to a final"
        elif e["status"] == "ready_to_process":
            if e.get("capture_state") == "complete":
                evidence = "marked complete by hand; nothing started"
            else:
                try:
                    gap = (date.fromisoformat(today) - date.fromisoformat(e["last_session"])).days
                    evidence = f"no new frames since {last_txt} ({gap} nights); nothing started"
                except (TypeError, ValueError):
                    evidence = f"no new frames since {last_txt}; nothing started"
            action = "Process it"
        else:
            if e.get("capture_state") == "open":
                evidence = "kept open by hand (capture-state.json)"
            elif e.get("ready_on"):
                evidence = f"last session {last_txt}; ready to process from {_obs_date(e['ready_on'])}"
            else:
                evidence = f"last session {last_txt}"
            action = "Keep capturing"
        notes = [OBS_ATTRIBUTION.get(a, a) for a in (e.get("attribution") or [])]
        calib = e.get("calibration") or {}
        if calib.get("applies") and calib.get("missing") and e["status"] in ("ready_to_process", "capturing"):
            notes.append("no " + " or ".join(calib["missing"]) + " linked to its lights")
        if notes:
            evidence += "; " + ", ".join(notes)
        arel = e.get("archive_rel")
        next_action, cal_missing = _obs_next_action(e, year)     # phase 2: the first unfinished step
        prog = {"camera": cam, "target": name, "tid": tid,     # the target by name and id (sort key, cards)
                "folder": arel.split("/")[-1] if arel else name,
                "path": _obs_path(arel) if arel else "", "rel": arel,
                "lights": frames, "autostacks": 0, "autostackFrames": 0,
                "processedFiles": len(masters) + len(finals), "processedFinals": len(finals),
                "masters": len(masters), "working": 0, "thumbs": 0, "other": 0,
                "mosaic": bool(d.get("mosaic")), "collectFiles": 0, "collected": False,
                "hours": hours, "bytes": nbytes, "sizeAll": nbytes, "nights": len(nights),
                "firstNight": e["first_session"], "lastNight": e["last_session"],
                "filters": filters, "exposures": exps, "panels": [], "gains": {}, "askar": {},
                "where": where, "status": e["status"], "readyOn": e.get("ready_on"),
                "evidence": evidence, "action": action, "calibration": e.get("calibration"),
                # 1.7.2: facts the page used to regex out of the evidence
                "captureState": e.get("capture_state", "auto"),
                "captureStateSource": e.get("capture_state_source", "rule"),
                "sample": bool(e.get("sample")),
                "framesWithoutExposure": e.get("frames_without_exposure", 0),
                "exposureOverride": e.get("exposure_override"),
                "mastersNamed": list(masters), "finalsNamed": list(finals),
                "masterOwnerUncertain": e.get("master_owner_uncertain"),
                "sessions": e.get("sessions") or [],
                # UX plan §6.1 / §6.3: the state's date, its reason in words, the final's day
                "readySince": e.get("ready_since"), "reason": e.get("reason"),
                "finalDate": e.get("final_date"),
                "newFramesSinceFinal": bool(e.get("new_frames_since_final")),
                "stateKeptFrom": e.get("state_kept_from"),
                # phase 2 (scope first): the scope by id, the codes, the state as a
                # word, and the next step in words, so a flat list needs no lookups
                "scopeId": sid, "codes": codes,
                "stateWord": OBS_STATE_WORDS.get(e["status"], e["status"]),
                "nextAction": next_action, "calMissing": cal_missing}
        unit_rows.append((sid, prog, {nt: {"hours": n["integration"] / 3600, "frames": n["frames"]}
                                      for nt, n in nights.items()}))
        card = {"target": name, "label": name + (" (mosaic)" if d.get("mosaic") else ""),
                "camera": cam, "state": state_id, "hours": hours, "nights": len(nights),
                "lights": frames, "lastNight": e["last_session"], "readyOn": e.get("ready_on"),
                "evidence": evidence, "action": action, "source": "worked out by the importer",
                "badges": where, "rel": arel,
                "captureState": e.get("capture_state", "auto"), "sample": bool(e.get("sample")),
                "readySince": e.get("ready_since"), "reason": e.get("reason")}
        ra, dec = _obs_number(t.get("ra")), _obs_number(t.get("dec"))
        if ra is None or dec is None:
            ra = dec = None
        tg = targets.setdefault(tid, {
            "id": tid, "name": name, "codes": codes,
            "type": str(t["type"]) if t.get("type") else None,
            "constellation": str(t["constellation"]) if t.get("constellation") else None,
            "ra": ra, "dec": dec,
            "mosaic": False, "programmes": [], "cameras": [], "lights": 0, "hours": 0.0,
            "nights": set(), "sessions": 0, "firstNight": None, "lastNight": None, "readySince": None,
            "state": None, "pendingProgrammes": 0, "statusCards": [], "_rank": 99})
        tg["programmes"].append(prog); tg["statusCards"].append(card)
        if cam not in tg["cameras"]:
            tg["cameras"].append(cam)
        tg["mosaic"] = tg["mosaic"] or bool(d.get("mosaic"))
        tg["lights"] += frames; tg["hours"] += secs / 3600; tg["nights"].update(nights)
        tg["sessions"] += len(nights)
        tg["firstNight"] = min(x for x in (tg["firstNight"], e["first_session"]) if x)
        tg["lastNight"] = max(x for x in (tg["lastNight"], e["last_session"]) if x)
        if e.get("ready_since"):
            tg["readySince"] = max(x for x in (tg["readySince"], e["ready_since"]) if x)
        if e["status"] != "done" and not e.get("sample"):
            tg["pendingProgrammes"] += 1
        rank = PROJECT_STATES.index(e["status"])
        if e.get("sample"):
            rank += 10                              # a quick look never drives the project's state
            tg.setdefault("_sampleState", state_id)
        if rank < tg["_rank"]:                      # the project's state: its least advanced dataset
            tg["_rank"], tg["state"] = rank, state_id
    out_targets = []
    for tg in sorted(targets.values(), key=dataset_sort_key):   # §6.3: one order everywhere
        tg["nights"] = len(tg["nights"]); tg["hours"] = round(tg["hours"], 2); tg.pop("_rank")
        tg["programmes"].sort(key=dataset_sort_key)
        tg["statusCards"].sort(key=dataset_sort_key)
        out_targets.append(tg)
    out_scopes = []
    for sc in sorted(scopes.values(), key=lambda x: (x["order"], x["camera"])):
        # phase 2: active while it has a session inside the window; its last night out
        sc["active"] = any(in_window(nt) for nt in sc["nights"])
        sc["lastOut"] = sc["last"]
        sc["nights"] = len(sc["nights"]); sc["hours"] = round(sc["hours"], 1)
        out_scopes.append(sc)
    units = _obs_units(out_scopes, contract, unit_rows, in_window)
    src = doc.get("sources") or {}
    snaps_used = [m for m in (src.get("snapshots") or []) if isinstance(m, dict) and m.get("rows")]
    ledgers = [l for l in (src.get("ledgers") or []) if l]
    own_rows = bool(getattr(state, "ledger", None)) if state is not None else bool(ledgers)
    corrupt = bool(getattr(state, "ledger_corrupt", False)) if state is not None else False
    inv_name, inv_at = src.get("inventory"), _obs_inventory_at(src.get("inventory"))
    finals_checked = bool(src.get("finals_dir")) and not any(
        "finished pictures were not checked" in w for w in (doc.get("warnings") or []))
    inputs = {"ledger": own_rows, "ledgerCorrupt": corrupt,
              "snapshot": ({"machine": snaps_used[0].get("machine"), "at": snaps_used[0].get("at"),
                            "ageHours": snaps_used[0].get("age_hours"), "rows": snaps_used[0].get("rows")}
                           if snaps_used else None),
              "inventory": inv_name, "inventoryAt": inv_at, "finals": finals_checked,
              "asOfNight": today, "quietPeriodDays": quiet, "machine": here_label}
    read_from = []
    if own_rows:
        read_from.append(f"this {here_label}'s ledger")
    if snaps_used:
        read_from.append(f"the {snaps_used[0].get('machine') or there_label}'s record "
                         f"(its ledger snapshot of {_obs_date(str(snaps_used[0].get('at', ''))[:10])})")
    if inv_name:
        read_from.append("the archive's inventory" + (f" of {_obs_date(inv_at[:10])}" if inv_at else ""))
    read_from.append("Final Astro Images" if finals_checked else "no finished pictures (not checked here)")
    health = []
    if corrupt:
        health.append({"severity": "warn", "title": f"This {here_label}'s ledger can't be read",
                       "detail": "Only the other computer's sessions are shown. See the panel's Activity log."})
    health.append({"severity": "info", "title": "Built from the importer's own record, nothing typed in",
                   "detail": f"Worked out on this {here_label} from " + ", ".join(read_from)
                             + f": {src.get('rows', 0):,} ledger rows read. The one human-set fact is "
                               f"capture-state.json (open / complete / sample, and a sub length for frames "
                               f"with no exposure recorded)."})
    for w in doc.get("warnings") or []:
        health.append({"severity": "warn", "title": "Warning from the project layer", "detail": w})
    dropped = src.get("dropped") or {}
    n_dropped = sum(int(v or 0) for v in dropped.values())
    why = []
    for k, label in (("unknown_names", "names the contract doesn't know"), ("no_scope", "no scope"),
                     ("no_night", "no night"), ("unreadable", "unreadable rows"),
                     ("duplicates", "copies already counted")):
        if dropped.get(k):
            why.append(f"{dropped[k]:,} {label}")
    recon = [{"check": "Ledger rows read, light frames counted",
              "expected": src.get("rows", 0), "computed": tot_frames,
              "note": (f"{n_dropped:,} not counted: " + ", ".join(why)) if n_dropped else "every row counted",
              "ok": tot_frames + n_dropped == src.get("rows", 0)},
             {"check": "Datasets on this page, against projects.json",
              "expected": sum(len(p["datasets"]) for p in doc["projects"]),
              "computed": sum(len(x["programmes"]) for x in out_targets),
              "note": "one dataset is one object on one scope",
              "ok": sum(len(p["datasets"]) for p in doc["projects"]) == sum(len(x["programmes"]) for x in out_targets)},
             {"check": "Hours by scope, against the total",
              "expected": round(tot_secs / 3600, 1), "computed": round(sum(x["hours"] for x in out_scopes), 1),
              "note": "rounded per scope", "ok": abs(sum(x["hours"] for x in out_scopes) - tot_secs / 3600) < 0.1 * max(1, len(out_scopes))}]
    now = now or datetime.now()
    when_txt = _obs_date(now.date().isoformat()) + now.strftime(", %H:%M")
    # phase 2: what moved this calendar month (the build's own date), from dates the
    # record already holds: a dataset became ready (readySince), a final appeared
    # (finalDate). Masters carry no date yet (phase 3). Newest first.
    month = now.date().strftime("%Y-%m")
    month_items = []
    for _sid, prog, _nights in unit_rows:
        for what, key in (("ready", "readySince"), ("final", "finalDate")):
            when = prog.get(key)
            if isinstance(when, str) and when[:7] == month:
                month_items.append({**_obs_dataset_summary(prog), "what": what, "date": when})
    month_items.sort(key=lambda x: (-_iso_ord(x["date"]), dataset_sort_key(x)))
    this_month = {"month": month,
                  "movedForward": sum(1 for x in month_items if x["what"] == "ready"),
                  "finished": sum(1 for x in month_items if x["what"] == "final"),
                  "items": month_items}
    try:
        local = now.astimezone() if now.tzinfo is None else now
        local_iso, tzname = local.isoformat(timespec="seconds"), (local.tzname() or "")
    except (ValueError, OverflowError, OSError):
        local_iso, tzname = None, ""
    rows_all = int(src.get("rows_all") or 0)
    # 1.10.0: the Starfront Seestar's card and scope, from the scan's facts,
    # while no ledger rows of its own exist (the recon above counted ledger
    # rows only, so the scope is added after it; scopeOrder, the ledger's
    # scopes with frames, is kept as it was)
    scope_order_ids = [x["id"] for x in out_scopes]
    units, out_scopes = sf_unit_and_scope(starfront if isinstance(starfront, dict) else None,
                                          contract, units, out_scopes, in_window, unit_rows=unit_rows)
    not_counted = {"unknownNames": {"names": int(src.get("unknown_name_count") or 0),
                                    "frames": int(dropped.get("unknown_names") or 0)},
                   "noScope": int(dropped.get("no_scope") or 0), "noNight": int(dropped.get("no_night") or 0),
                   "unreadable": int(dropped.get("unreadable") or 0),
                   "duplicates": int(dropped.get("duplicates") or 0),
                   "notLightFrames": max(0, rows_all - int(src.get("rows") or 0)
                                         - int(dropped.get("unreadable") or 0))}
    out = {
        "schema": "observatory/1", "generatedAt": when_txt, "generatedAtIso": _utc_iso(),
        "generatedAtLocal": local_iso, "timezone": tzname,
        "notCounted": not_counted, "unknownNames": list(src.get("unknown_names") or []),
        "notices": list(doc.get("notices") or []),
        "pendingImport": pending if isinstance(pending, dict) else None,
        "scopeOrder": scope_order_ids,
        "machine": f"{MACHINE_LABEL} · {ARCHIVE_LABEL} · live from the importer",
        "sourceNote": f"Worked out on this {here_label} on {when_txt} from " + ", ".join(read_from)
                      + f" ({src.get('rows', 0):,} ledger rows). The statuses are the project layer's, the "
                        f"same as the To process list.",
        "provenance": f"Still capturing: a session within the quiet period of {quiet} observing nights, or "
                      "kept open by hand. Ready to process: the quiet period has passed and nothing is "
                      "started. In progress: one of your own masters sits in the object's folder on the "
                      "archive. Done: a finished picture names the object and the scope. Sample: under "
                      f"{doc.get('rules', {}).get('sampleMinutes', SAMPLE_MINUTES)} minutes of light with "
                      "nothing made from it, or your flag; kept out of every count.",
        "quietPeriodDays": quiet, "asOfNight": today, "inputs": inputs,
        # UX plan §6: the rules, the per-state counts (samples outside the four), the
        # finished pictures that fit no dataset, and what was kept from the last build
        "rules": doc.get("rules") or {"quietDays": quiet, "sampleMinutes": SAMPLE_MINUTES,
                                      "activeWindowNights": ACTIVE_WINDOW_NIGHTS},
        "stateCounts": doc.get("state_counts") or {k: 0 for k in PROJECT_STATES},
        "stateHours": doc.get("state_hours") or {k: 0.0 for k in PROJECT_STATES},
        "finalsUnmatched": list(doc.get("finals_unmatched") or []),
        "finalsUnmatchedCount": int(doc.get("finals_unmatched_count") or 0),
        "finalsAmbiguous": list(doc.get("finals_ambiguous") or []),
        "finalsAmbiguousCount": int(doc.get("finals_ambiguous_count") or 0),
        "statesKeptFrom": doc.get("states_kept_from"),
        "snapshotRows": sum(int(m.get("rows") or 0) for m in snaps_used),
        # phase 2 (scope first): the cards' units, what moved this month, the newest
        # night with frames, and the window the active flags were judged by
        "units": units, "thisMonth": this_month,
        "recordsUpTo": max(nights_all) if nights_all else None,
        "activeWindow": {"nights": window_n, "to": today,
                         "from": (as_of - timedelta(days=window_n - 1)).isoformat() if as_of else None},
        "scopes": out_scopes, "askarSplit": {}, "targets": out_targets, "sessions": sessions,
        "events": [], "calibration": {}, "shelves": {}, "quarantine": {},
        "junk": {"files": 0, "bytes": 0},
        "totals": {"files": tot_frames, "bytes": tot_bytes, "lights": tot_frames,
                   "hours": round(tot_secs / 3600, 1), "targets": len(out_targets),
                   "nights": len(nights_all), "sessions": len(sessions)},
        "colourMeaning": {}, "parseFailures": {}, "ledgerMeta": {"rows": src.get("rows", 0)},
        "askarRigs": {}, "rigAttribution": {}, "health": health, "delta": None,
        "reconciliation": recon, "warnings": list(doc.get("warnings") or []),
    }
    if isinstance(starfront, dict):
        out["starfront"] = starfront            # 1.10.0: additive, only when a scan has run
    return out

def build_observatory(state, extra_ledgers=(), today=None, custom_names=None):
    """The Observatory's dataset, from the same facts as projects.json (one pass)."""
    collect = {}
    doc = build_projects(state, extra_ledgers, today, custom_names, collect=collect)
    return observatory_from(doc, collect, state, pending=read_scan_summary(), starfront=starfront_section())

def observatory_html(dataset, template=None):
    """The Observatory page with the dataset in place of __DATASET__. Raises
    OSError when the template isn't beside the engine, ValueError when it has
    no slot. Every <, > and & in the JSON is written as \\uXXXX, so no text
    from a ledger, a snapshot or a file name can end or comment the block."""
    with open(template or OBSERVATORY_TEMPLATE, encoding="utf-8") as f:
        page = f.read()
    if "__DATASET__" not in page:
        raise ValueError("the Observatory page has no __DATASET__ slot")
    blob = (json.dumps(dataset, ensure_ascii=True, allow_nan=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    return page.replace("__DATASET__", blob, 1)

OBSERVATORY_MARK = '<script id="dataset" type="application/json">'
_OWN_RECORD_FILES = {"ledger.json", "projects.json", "observatory.json", "config.json",
                     "custom-names.json", "capture-state.json", "equipment.json", "skiplist.json"}

def _observatory_out_problem(out):
    """Why `out` must not be written, or None. The archive and the finals folder
    are never written (rule 5), the importer's own records never replaced, and
    an existing file is replaced only when it is an Observatory page."""
    if os.path.isdir(out):
        return "is a folder; name a file"
    for label, base in (("the archive", ARCHIVE_MOUNT), ("Final Astro Images", FINALS_DIR)):
        if base and _within(out, base):
            return f"is inside {label}, which this never writes"
    low = os.path.basename(out).lower()
    if low in _OWN_RECORD_FILES or low.startswith("ledger"):
        return "is one of the importer's own record files"
    if os.path.isfile(out):
        try:
            with open(out, "rb") as f:
                head = f.read(512 * 1024)
        except OSError as e:
            return f"can't be read ({e.strerror or e})"
        if OBSERVATORY_MARK.encode() not in head:
            return "already exists and isn't an Observatory page; it is left alone"
    return None

def _template_fix_hint():
    return "reinstall the app" if getattr(sys, "frozen", False) else "run the installer again"

def run_observatory(state, out=None, extra_ledgers=(), dry_run=False):
    """--observatory [FILE]: write the Observatory as one standalone HTML file
    (default: observatory.html in the state folder). Writes nothing else; with
    --dry-run nothing at all."""
    if getattr(state, "ledger_corrupt", False):
        error("The ledger can't be read, so the Observatory wasn't written (see the Activity log).")
        return None
    extra, names = projects_inputs(state, extra_ledgers)
    dataset = build_observatory(state, extra, custom_names=names)
    tt = dataset["totals"]
    for w in dataset["warnings"]:
        warn(w)
    if not dataset["targets"]:
        warn("Nothing to show yet: no light frames in this computer's ledger"
             + ("" if dataset["snapshotRows"] else " and no snapshot from the other computer on the archive")
             + ". The Observatory fills in once frames have been imported and shipped.")
        return None
    out = os.path.abspath(os.path.expanduser(out or os.path.join(STATE_DIR, "observatory.html")))
    _confine(out, "--observatory")
    if dry_run:
        info(f"Dry run: {out} was not written ({tt['targets']} targets, {tt['lights']:,} lights, "
             f"{tt['hours']} h, {tt['nights']} nights).")
        return dataset
    why = _observatory_out_problem(out)
    if why:
        error(f"{out} {why}.")
        return None
    try:
        html = observatory_html(dataset)
    except (OSError, ValueError) as e:
        error(f"The Observatory page (astro-observatory.html) isn't beside the engine: {e}; "
              f"{_template_fix_hint()}.")
        sys.exit(1)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = f"{out}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            f.write(html)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    success(f"Observatory written: {out} ({tt['targets']} targets, {tt['lights']:,} lights, "
            f"{tt['hours']} h, {tt['nights']} nights)")
    return out

def _published_other(name):
    """The other computer's published copy of projects.json / observatory.json
    in ITS _verify folder on the archive (the PC's nightly job publishes
    there), or None. Read-only; never written by this computer (rule 6)."""
    there = ship_sides()[1]
    path = _verify_path(ARCHIVE_MOUNT, there, name)
    if TEST_ROOT and not _within(path, TEST_ROOT):
        return None, None
    try:
        if not os.path.isfile(path):
            return None, None
    except OSError:
        return None, None
    d = _read_json_file(path)
    return (d, path) if d else (None, None)

PUBLISHED_FRESH_HOURS = 48      # the PC's nightly list counts as current this long

def _prefer_published(own, name, schema_key, stamp_key):
    """The PC's published list beats this computer's own when it is recent:
    the PC sees the archive's masters and the finished pictures, the Mac
    doesn't. Marks where it came from."""
    other, path = _published_other(name)
    if not other or other.get(schema_key) is None:
        return own
    at = _parse_utc(other.get(stamp_key))
    age = ((_utc_now() - at).total_seconds() / 3600) if at else None
    if age is None or age > PUBLISHED_FRESH_HOURS:
        return own
    other = dict(other)
    src = dict(other.get("sources") or {}) if isinstance(other.get("sources"), dict) else {}
    src["published_by"] = ship_sides()[1]
    src["published_from"] = path
    src["published_age_hours"] = round(age, 1)
    other["sources"] = src
    return other

def load_projects(prefer_published=False):
    """projects.json from the state folder, or None. The panel reads this.
    With prefer_published, the PC's recent published copy wins (see
    _prefer_published)."""
    d = _read_json_file(os.path.join(STATE_DIR, "projects.json"))
    own = d if d.get("schema") == "projects/1" and isinstance(d.get("projects"), list) else None
    if not prefer_published:
        return own
    doc = _prefer_published(own, "projects.json", "schema", "generated_at")
    return doc if doc and doc.get("schema") == "projects/1" and isinstance(doc.get("projects"), list) else own

def load_observatory(prefer_published=False):
    """observatory.json from the state folder (written with projects.json), or
    None; with prefer_published, the PC's recent published copy wins."""
    d = _read_json_file(os.path.join(STATE_DIR, "observatory.json"))
    own = d if d.get("schema") == "observatory/1" and isinstance(d.get("targets"), list) else None
    if not prefer_published:
        return own
    doc = _prefer_published(own, "observatory.json", "schema", "generatedAtIso")
    if doc is not own and doc:
        doc["servedFrom"] = {"machine": "PC" if ship_sides()[1] == "pc" else "Mac",
                             "ageHours": (doc.get("sources") or {}).get("published_age_hours")}
    return doc if doc and doc.get("schema") == "observatory/1" and isinstance(doc.get("targets"), list) else own

def publish_phone(doc=None):
    """1.7.6: write the Observatory record the phone reads into the AstroLog
    app's iCloud folder (PHONE_DIR): the record this computer would serve (the
    PC's complete copy while it is fresh, else its own). Only when the record
    changed since the last copy; atomic; never anything else in that folder.
    Returns True when a new copy was written. Quiet about every failure: the
    phone copy is a convenience, never a reason to stop a job."""
    if not PHONE_DIR:
        return False
    try:
        if doc is None:
            doc = load_observatory(prefer_published=True)
        if not isinstance(doc, dict) or doc.get("schema") != "observatory/1" \
                or not isinstance(doc.get("targets"), list):
            return False
        dst = os.path.join(PHONE_DIR, "observatory.json")
        _confine(dst, "the phone copy")
        # iCloud Drive off (no Mobile Documents at all): nowhere to write
        if not os.path.isdir(os.path.dirname(os.path.dirname(PHONE_DIR))):
            return False
        old = _read_json_file(dst) if os.path.isfile(dst) else {}
        if isinstance(old, dict) and old.get("generatedAtIso") == doc.get("generatedAtIso") \
                and (old.get("servedFrom") or {}).get("machine") == (doc.get("servedFrom") or {}).get("machine"):
            return False
        os.makedirs(PHONE_DIR, exist_ok=True)
        _atomic_write_json(dst, doc)
        debug(f"phone copy written → {dst}")
        return True
    except Exception as e:
        debug(f"phone copy not written: {e}")
        return False

_OBS_STAMP_CACHE = {"key": None, "value": None}

def observatory_stamp():
    """1.7.2: generatedAtIso of the Observatory dataset this computer would
    serve (its own, or the PC's recent published copy), re-read only when one
    of the two files changes. The page polls the panel for it."""
    def _st(p):
        try:
            st = os.stat(p)
            return (p, st.st_mtime_ns, st.st_size)
        except OSError:
            return (p, None, None)
    own = _st(os.path.join(STATE_DIR, "observatory.json"))
    bucket = int(time.time() // 600)                  # the archive (an SMB share on the Mac) is looked
    prev = _OBS_STAMP_CACHE["key"] or ()              # at every ten minutes, never on every poll
    if len(prev) == 3 and prev[0] == own and prev[2] == bucket:
        return _OBS_STAMP_CACHE["value"]
    try:
        other = _st(_verify_path(ARCHIVE_MOUNT, ship_sides()[1], "observatory.json"))
    except Exception:
        other = None
    key = (own, other, bucket)
    if _OBS_STAMP_CACHE["key"] != key:
        try:
            d = load_observatory(prefer_published=True) or {}
            _OBS_STAMP_CACHE["value"] = d.get("generatedAtIso")
            publish_phone(d)                          # 1.7.6: a newer record reaches the phone
        except Exception:
            _OBS_STAMP_CACHE["value"] = None
        _OBS_STAMP_CACHE["key"] = key
    return _OBS_STAMP_CACHE["value"]

def publish_projects(mount=None):
    """The archive PC's nightly job: put this computer's projects.json and
    observatory.json in ITS OWN _verify folder on the archive, so the Mac's
    panel can show the complete list (masters and finals are the PC's to
    see). Creates or replaces only these two files in this computer's folder."""
    mount = mount or ARCHIVE_MOUNT
    n = 0
    for name in ("projects.json", "observatory.json"):
        src = os.path.join(STATE_DIR, name)
        d = _read_json_file(src) if os.path.isfile(src) else {}
        if not d:
            continue
        dst = _verify_path(mount, ship_sides()[0], name)
        _confine(dst, "publish")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        _atomic_write_json(dst, d)
        n += 1
    return n

def rebuild_projects_quietly(state):
    """After a ship or an import: refresh projects.json without a word, when
    there is a contract to resolve names with. Never fails the caller."""
    try:
        if not os.path.isfile(os.path.join(CONTRACT_DIR, "targets.json")):
            return None
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return run_projects(state)
    except Exception:
        return None

# ═══════════════════════════════════════════════════════════════════════════
# STARFRONT SOURCE (1.10.0, Phase 1: read only)
# ═══════════════════════════════════════════════════════════════════════════
# Brett's Seestar S50 Pro at Starfront Observatories, Rockwood, Texas, seen
# from the PC over a WireGuard tunnel as the Samba share \\10.15.10.212\EMMC
# Images. Phase 1 counts integration hours per project from file listings
# alone (the exposure is in the sub's name), keeps the listing in a cache so a
# slow SMB listing is paid once per file, reads one header block per project
# per night for the sanity checks, watches the roof and the night, and pushes
# a note when a project reaches its target. It writes nothing on the Seestar
# and deletes nothing anywhere. The design is docs/starfront/DESIGN.md; the
# pull (Phase 2) and the clear (Phase 3) come later, on Brett's word at each
# rollout stop. Functions are prefixed sf_ or starfront_. PC only by design
# (DESIGN decision 3); every test runs it in test mode on any OS.
#
# Phase 2 (16 Nov 2026, docs/starfront/PHASE2-ENGINE-NOTES.md): the scan
# remembers which telescope it met and refuses another one (the address once
# changed hands to a stranger's Seestar); the watch runs the scan once a day;
# --starfront-pull copies one project home with a verified copy per file, a
# second read of the local copy, a second read of the source, a receipt and a
# ship. Phase 2 still writes NOTHING on the telescope and deletes nothing
# anywhere: every write goes through _sf_local_makedirs, _sf_local_copy or
# _sf_local_move, each of which asks sf_guard_write first, and a test reads
# this section's source for anything else.

_SF_SUB_RE = re.compile(r"^Light_(?P<target>.+?)_(?P<exp>\d+(?:\.\d+)?)s(?:_(?P<filter>[A-Za-z0-9]+))?"
                        r"_(?P<stamp>20\d{6}-\d{6})_(?P<n>\d+)\.fits?$", re.I)
_SF_FIT_RE = re.compile(r"\.fits?$", re.I)
_SF_DROP_WINERRORS = {53, 59, 64, 67, 121, 1231}
# 53 network path not found, 59 unexpected network error, 64 the network name
# is no longer available, 67 the network name cannot be found, 121 the
# semaphore timeout period has expired, 1231 the network location cannot be
# reached: the Windows errors a dropped tunnel shows as (FACTS section 2)
SF_SCAN_SCHEMA = "starfront-scan/1"
SF_STATUS_SCHEMA = "starfront-status/1"
SF_INVENTORY_SCHEMA = "starfront-inventory/1"
SF_HEADERS_SCHEMA = "starfront-headers/1"
SF_TARGETS_SCHEMA = "starfront-targets/1"
SF_CLOCK_NOTE = "filename, unconfirmed"      # until rollout step 1 says which clock the stamp uses
SF_UNIT_ID = "S50P-STARFRONT"
SF_UNIT_LABEL = "S50 Pro · Starfront"
SF_DARK_DEGREES = -18.0                       # astronomical darkness
_SF_ROOF_LAST = None                          # the last roof file object, for the tests (closed after each read)

class StarfrontStall(OSError):
    """No bytes, or no listing progress, for STARFRONT_STALL_SECONDS: a
    dropped link by progress, not by ping (Phase 2's copies raise it)."""

class StarfrontRefused(RuntimeError):
    """A write the Starfront source must never make: anything on the
    telescope's share or the roof share, or a deletion under a dark library."""

# ── what may be written, and where (Phase 2) ─────────────────────────────────

def sf_in_darklibrary(path):
    """Is this path inside a dark library folder (the telescope's, or the
    copy of it on this computer)? By its spelling: any folder named
    darklibrary on the way."""
    parts = [x.lower() for x in re.split(r"[\\/]+", os.path.normpath(str(path or ""))) if x]
    return "darklibrary" in parts[:-1] or (bool(parts) and parts[-1] == "darklibrary")

def sf_dark_root(path):
    """The dark library folder a path is in (the path up to and including
    its first folder named darklibrary), or None."""
    p = os.path.normpath(str(path or ""))
    m = re.search(r"(^|[\\/])darklibrary(?=$|[\\/])", p, re.I)
    return p[:m.end()] if m else None

def sf_guard_write(path, deleting=False):
    """Every Starfront write asks here first. Refused (StarfrontRefused):
    any path on the telescope's share or the roof share, whatever the write
    (Phase 2 only ever reads them); and, when `deleting`, any path under a
    dark library folder, on the telescope or on this computer (the darks are
    never deleted, by anything). Returns the path when it may be written."""
    p = str(path or "")
    if not p:
        raise StarfrontRefused("refused: no path was given")
    for root, what in ((STARFRONT_SHARE, "the telescope's share"),
                       (STARFRONT_ROOF_SHARE, "the observatory's roof share")):
        if root and sf_inside(p, root):
            raise StarfrontRefused(f"refused: {p} is on {what}, and nothing is ever written, renamed "
                                   f"or deleted there")
    if deleting and sf_in_darklibrary(p):
        raise StarfrontRefused(f"refused: {p} is in a dark library, and nothing is ever deleted from one")
    _confine(p, "the Starfront pull")
    return p

def _sf_local_makedirs(path):
    """A folder on this computer (never on a share)."""
    os.makedirs(sf_guard_write(path), exist_ok=True)

def _sf_local_copy(src, dst, progress=None, partial_suffix=".partial"):
    """The engine's verified copy (a .partial, the hash taken while copying,
    the copy read back, then the rename) from the telescope to this computer.
    Returns (sha256, size)."""
    return copy_file_verified(src, sf_guard_write(dst), checksum=True,
                              partial_suffix=partial_suffix, progress=progress)

def _sf_local_move(src, dst):
    """Move a file from one place on this computer to another, never over a
    file that is already there. A dark may only move within its dark library
    folder (an earlier version kept beside the new one); anywhere else would
    be taking it out, which is refused like a deletion."""
    sf_guard_write(dst)
    root = sf_dark_root(src)
    sf_guard_write(src, deleting=not (root is not None and sf_inside(dst, root)))
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, "a file is already there", dst)
    _sf_local_makedirs(os.path.dirname(dst))
    os.rename(src, dst)
    return dst

def sf_set_aside(path, root, why_folder="starfront-mismatch"):
    """Set a local copy aside, the way the PC's sweep sets an unfinished
    archive copy aside: moved (never deleted) into <root>\\_Quarantine\\
    <why_folder>\\ under its own relative path, never over anything already
    there. Returns where it went. (A dark can only be set aside inside its
    own dark library folder: pass that folder as `root`.)"""
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    return _sf_local_move(path, _quarantine_dest(root, rel, folder=why_folder))

def _sf_scale():
    """1.0, or in test mode ASTRO_TEST_SF_TIME_SCALE: the stall time and the
    waits between retries are multiplied by it, so a test of a dropped link
    takes a moment, not minutes."""
    if TEST_ROOT:
        try:
            v = float(os.environ.get("ASTRO_TEST_SF_TIME_SCALE") or 1.0)
            return v if 0 < v <= 1 else 1.0
        except ValueError:
            return 1.0
    return 1.0

def _sf_now():
    """Now, as an aware UTC time. In test mode ASTRO_TEST_SF_NOW (an ISO
    time) stands in, so a test of the command line does not depend on
    whether it is day or night in Texas when it runs."""
    if TEST_ROOT and os.environ.get("ASTRO_TEST_SF_NOW"):
        d = _parse_utc(os.environ["ASTRO_TEST_SF_NOW"])
        if d is not None:
            return d
    return _utc_now()

def sf_share_host():
    """The telescope's address, in one place: the host of STARFRONT_SHARE
    when the share is a UNC path, else STARFRONT_SEESTAR_IP (a test's share
    is a folder, which has no host)."""
    return sf_unc_host(STARFRONT_SHARE) or STARFRONT_SEESTAR_IP

def sf_state_path(name):
    return os.path.join(STATE_DIR, name)

def sf_flag(name):
    """A flag file Brett creates and removes in the state folder:
    starfront-pause or starfront-vpn-hold."""
    return os.path.isfile(sf_state_path(name))

def _starfront_share_ok(path):
    """(ok, why) for the share root. A UNC path (\\\\host\\share...) is the
    only real form: a mapped drive letter is refused in plain words, because
    a letter can point anywhere and comes and goes with the session. In test
    mode any folder inside the test root stands in for the share."""
    p = str(path or "")
    if TEST_ROOT and p and _within(p, TEST_ROOT):
        return True, ""
    if re.match(r"^\\\\[^\\?.][^\\]*\\[^\\]+", p) or re.match(r"^\\\\\?\\UNC\\[^\\]+\\[^\\]+", p):
        return True, ""
    if re.match(r"^[A-Za-z]:", p):
        return False, (f"STARFRONT_SHARE is a drive letter ({p}): a mapped drive is refused. "
                       f"Use the UNC path, for example \\\\10.15.10.212\\EMMC Images")
    return False, f"STARFRONT_SHARE is not a UNC path (\\\\host\\share): {p or '(empty)'}"

def sf_inside(path, root):
    """Is `path` inside `root` by its spelling alone, with any '..' resolved?
    For the share's paths, which realpath can't check on a Mac or in a test
    (a UNC string is just text there): a path that climbs out of MyWorks is
    refused before anything is read."""
    p = os.path.normpath(str(path or ""))
    r = os.path.normpath(str(root or ""))
    if not p or not r:
        return False
    return os.path.normcase(p) == os.path.normcase(r) or \
        os.path.normcase(p).startswith(os.path.normcase(r).rstrip("\\/") + os.sep) or \
        os.path.normcase(p).startswith(os.path.normcase(r).rstrip("\\/") + "/")

def _starfront_role(what):
    """The Starfront source runs on the PC (DESIGN decision 3: the proof of a
    re-read needs Windows' unbuffered read, and the tunnel is one device at a
    time). Test mode simulates it on any OS."""
    if not (IS_WINDOWS or TEST_ROOT):
        error(f"{what} runs on the PC (Windows), where the Starfront tunnel is. "
              f"The Mac sees Starfront's projects through the PC's published record.")
        sys.exit(2)

# ── the site's zone and the sun ──────────────────────────────────────────────

def sf_zone():
    """The site's time zone, or None when it can't be loaded (python.org's
    Python on Windows has no zone database until tzdata is installed)."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(STARFRONT_TZ)
    except Exception:
        return None

def sf_require_zone(what):
    """Fail closed: without the zone no night or daytime can be worked out,
    so every Starfront command stops here and says how to put it right."""
    tz = sf_zone()
    if tz is None:
        error(f"{what} stopped: the site's time zone {STARFRONT_TZ!r} could not be loaded, so "
              f"nights and daytime at the site can't be worked out. Install tzdata and run it again:")
        error("  py -3 -m pip install --user tzdata" if IS_WINDOWS else "  python3 -m pip install --user tzdata")
        sys.exit(1)
    return tz

def sf_sun_altitude(lat, lon, utc_dt):
    """The sun's altitude in degrees above the horizon at (lat, lon) at a UTC
    time, the NOAA solar calculator's way (Meeus): good to about a tenth of
    a degree, which is plenty for 'daytime' and 'astronomically dark'. No
    dependency. `utc_dt` naive means UTC; an aware time is converted."""
    if utc_dt.tzinfo is not None:
        utc_dt = utc_dt.astimezone(timezone.utc).replace(tzinfo=None)
    jd = 2440587.5 + (utc_dt - datetime(1970, 1, 1)).total_seconds() / 86400.0
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0
    m = math.radians((357.52911 + t * (35999.05029 - 0.0001537 * t)) % 360.0)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    c = ((1.914602 - t * (0.004817 + 0.000014 * t)) * math.sin(m)
         + (0.019993 - 0.000101 * t) * math.sin(2 * m) + 0.000289 * math.sin(3 * m))
    omega = math.radians(125.04 - 1934.136 * t)
    lam = math.radians(l0 + c - 0.00569 - 0.00478 * math.sin(omega))
    eps0 = 23.0 + (26.0 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60.0) / 60.0
    eps = math.radians(eps0 + 0.00256 * math.cos(omega))
    decl = math.asin(math.sin(eps) * math.sin(lam))
    y = math.tan(eps / 2) ** 2
    l0r = math.radians(l0)
    eqt = 4 * math.degrees(y * math.sin(2 * l0r) - 2 * e * math.sin(m) + 4 * e * y * math.sin(m) * math.cos(2 * l0r)
                           - 0.5 * y * y * math.sin(4 * l0r) - 1.25 * e * e * math.sin(2 * m))
    minutes = utc_dt.hour * 60 + utc_dt.minute + utc_dt.second / 60.0
    tst = (minutes + eqt + 4 * lon) % 1440.0
    ha = math.radians(tst / 4 - 180.0)
    latr = math.radians(lat)
    alt = math.asin(math.sin(latr) * math.sin(decl) + math.cos(latr) * math.cos(decl) * math.cos(ha))
    return math.degrees(alt)

def sf_is_daytime(utc_dt, lat=None, lon=None):
    """The sun above the horizon at the site."""
    return sf_sun_altitude(STARFRONT_LAT if lat is None else lat, STARFRONT_LON if lon is None else lon, utc_dt) > 0.0

def sf_is_dark(utc_dt, lat=None, lon=None):
    """Astronomically dark at the site: the sun below minus 18 degrees."""
    return sf_sun_altitude(STARFRONT_LAT if lat is None else lat, STARFRONT_LON if lon is None else lon, utc_dt) < SF_DARK_DEGREES

def sf_night_of(dt, tz):
    """The site's night (a date, named by its evening) that an aware time
    falls in: the time in the site's zone, shifted back 12 hours. A sub at
    02:00 in Texas on 7 Nov belongs to the night of 6 Nov, whatever clock
    this PC runs on."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (dt.astimezone(tz) - timedelta(hours=NIGHT_PIVOT_HOURS)).date().isoformat()

def sf_stamp_dt(stamp, tz):
    """A filename stamp ('20261106-213000') as an aware time on the site's
    clock. The stamp is taken as the Seestar's own clock, which the app sets
    from the phone at the site (FACTS section 1); rollout step 1 confirms
    it against DATE-OBS, and SF_CLOCK_NOTE says so until then."""
    try:
        return datetime.strptime(str(stamp), "%Y%m%d-%H%M%S").replace(tzinfo=tz)
    except (TypeError, ValueError):
        return None

def sf_night_from_stamp(stamp, tz):
    dt = sf_stamp_dt(stamp, tz)
    return sf_night_of(dt, tz) if dt else None

def sf_dateobs_dt(text):
    """DATE-OBS as an aware UTC time (FITS writes UTC), or None."""
    try:
        return datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None

def sf_dark_hours(night, tz, lat=None, lon=None, step_minutes=10):
    """Hours of astronomical darkness in one site night (noon to noon),
    sampled every `step_minutes`: the night's row in the record."""
    try:
        d = date.fromisoformat(str(night)[:10])
    except (TypeError, ValueError):
        return 0.0
    start = datetime(d.year, d.month, d.day, 12, 0, tzinfo=tz)
    n, dark = int(24 * 60 / step_minutes), 0
    for i in range(n):
        if sf_is_dark(start + timedelta(minutes=i * step_minutes), lat, lon):
            dark += 1
    return round(dark * step_minutes / 60.0, 2)

# ── the tunnel ───────────────────────────────────────────────────────────────

def sf_status_read():
    d = _read_json_file(sf_state_path(SF_STATUS_FILE))
    if d.get("schema") != SF_STATUS_SCHEMA:
        d = {"schema": SF_STATUS_SCHEMA}
    d.setdefault("projects", {})
    d.setdefault("tunnel", {})
    if not isinstance(d["projects"], dict):
        d["projects"] = {}
    if not isinstance(d["tunnel"], dict):
        d["tunnel"] = {}
    return d

def sf_status_write(d):
    _write_json_file(sf_state_path(SF_STATUS_FILE), d)

def sf_alert(title, text):
    """An alert Brett must see: the desktop notification and the push."""
    notify(text, title)
    notify_push(title, text)

def _sf_probe():
    """Is the Seestar answering on port 445 within 3 s? In test mode the
    probe is a file, <test root>/starfront-tunnel-up: present means up."""
    if TEST_ROOT:
        return os.path.isfile(os.path.join(TEST_ROOT, "starfront-tunnel-up"))
    try:
        with socket.create_connection((sf_share_host(), 445), timeout=3):
            return True
    except OSError:
        return False

def _sf_sc(verb, service):
    """`sc <verb> <service>` as (exit code, text). In test mode sc is never
    run: the call is recorded in os-calls.jsonl (kind "sc") and the outcome
    comes from ASTRO_TEST_SC: missing (the default), stopped, running or
    denied (sc start refused: the account may not start services)."""
    if TEST_ROOT:
        _test_record("sc", verb=verb, service=service)
        mode = (os.environ.get("ASTRO_TEST_SC") or "missing").strip().lower()
        if mode == "missing":
            return 1060, "[SC] OpenService FAILED 1060:\n\nThe specified service does not exist as an installed service."
        if verb == "query":
            return 0, "        STATE              : 4  RUNNING" if mode == "running" else "        STATE              : 1  STOPPED"
        if mode == "denied":
            return 5, "[SC] StartService FAILED 5:\n\nAccess is denied."
        return 0, "        STATE              : 2  START_PENDING"
    if not IS_WINDOWS:
        return 127, "sc is a Windows command"
    try:
        r = subprocess.run(["sc", verb, service], capture_output=True, text=True, errors="replace",
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)

def ensure_tunnel(timeout=60, poll=5.0):
    """Make sure the WireGuard tunnel to Starfront is up, DESIGN.md's way:
    the probe (port 445 on the Seestar within 3 s) decides; else the hold
    flag or mode 'never' means no; else the tunnel service is queried and,
    when stopped, started, then the probe is polled until `timeout`. The
    tool never stops a tunnel. Returns {"up", "reason", "started"}: `started`
    says this run started the service. The status file keeps tunnel.lastOk;
    one alert after STARFRONT_VPN_ALERT_HOURS down, one on recovery; a
    missing service, or an sc start this account may not make, is said once."""
    st = sf_status_read()
    tun = st["tunnel"]
    service = f"WireGuardTunnel${STARFRONT_VPN_TUNNEL}"
    started = False

    def up():
        if tun.get("downAlertedAt"):
            sf_alert("Starfront tunnel", "The WireGuard tunnel to Starfront is back up.")
        tun.update({"lastOk": _utc_iso(), "downAlertedAt": None, "serviceAlert": None})
        if started:
            tun["startedAt"] = _utc_iso()
        sf_status_write(st)
        return {"up": True, "reason": "", "started": started}

    def down(reason, service_alert=None):
        if service_alert and tun.get("serviceAlert") != service_alert:
            sf_alert("Starfront tunnel", reason)
            tun["serviceAlert"] = service_alert
        hours = _hours_since(tun.get("lastOk")) if tun.get("lastOk") else None
        if hours is not None and hours >= STARFRONT_VPN_ALERT_HOURS and not tun.get("downAlertedAt"):
            sf_alert("Starfront tunnel", f"The WireGuard tunnel to Starfront has been down for {hours:.0f} h: {reason}")
            tun["downAlertedAt"] = _utc_iso()
        tun["lastReason"] = reason
        sf_status_write(st)
        return {"up": False, "reason": reason, "started": started}

    if _sf_probe():
        return up()
    if sf_flag(SF_VPN_HOLD_FLAG):
        return down("the starfront-vpn-hold flag is set (the tunnel is in use on another device), "
                    "so the tunnel was not started")
    if STARFRONT_VPN_MODE == "never":
        return down("STARFRONT_VPN_MODE is never, so the tunnel is not started from here")
    rc, text = _sf_sc("query", service)
    if rc != 0 and ("1060" in text or "does not exist" in text.lower()):
        return down(f"WireGuard tunnel service not installed ({service}); install the tunnel as a "
                    f"service in WireGuard, as administrator", service_alert="missing")
    if rc != 0:
        return down(f"sc query {service} failed ({rc}): {text.strip()[:160]}")
    if "RUNNING" not in text.upper():
        rc2, text2 = _sf_sc("start", service)
        if rc2 == 5 or "denied" in text2.lower():
            return down(f"the tunnel service {service} is stopped and this account may not start it: "
                        f"start the tunnel yourself in WireGuard, or once, as administrator, set it to "
                        f"start by itself: sc config \"{service}\" start= auto", service_alert="denied")
        if rc2 != 0:
            return down(f"sc start {service} failed ({rc2}): {text2.strip()[:160]}")
        started = True
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        if _sf_probe():
            return up()
        left = deadline - time.monotonic()
        if left <= 0:
            break
        time.sleep(min(float(poll), left))
    return down(f"the Seestar at {sf_share_host()} did not answer on port 445 within {timeout} s"
                + (" after the tunnel service was started" if started else
                   (" although the tunnel service is running" if "RUNNING" in text.upper() else "")))

def sf_is_link_drop(exc_or_stall):
    """Is this a dropped link? A StarfrontStall, an OSError carrying one of
    the Windows network errors (53, 59, 64, 67, 121, 1231), a number of
    seconds without progress at or over STARFRONT_STALL_SECONDS, or the word
    'stall'. Anything else (a missing file, a refusal) is not a drop."""
    if isinstance(exc_or_stall, StarfrontStall):
        return True
    if isinstance(exc_or_stall, BaseException):
        return getattr(exc_or_stall, "winerror", None) in _SF_DROP_WINERRORS
    if isinstance(exc_or_stall, str):
        return exc_or_stall.strip().lower() == "stall"
    if isinstance(exc_or_stall, bool):
        return False
    try:
        return float(exc_or_stall) >= STARFRONT_STALL_SECONDS
    except (TypeError, ValueError):
        return False

# ── the roof ─────────────────────────────────────────────────────────────────

SF_ROOF_NAME = "RoofStatusFile.txt"           # Starfront's roof file, one per building (seen 16 Nov 2026)

def sf_roof_file():
    """The roof file (see _sf_roof_file_once). When the roof share refuses
    this account (Windows tries the signed-in account first: "the user name
    or password is incorrect", error 1326, seen 26 Nov 2026), the guest
    session is opened by itself, as for the telescope's share, and the
    folder is looked at once more (1.10.8)."""
    denied = []
    path, why = _sf_roof_file_once(denied)
    if path is None and denied and STARFRONT_ROOF_SHARE and sf_guest_session(STARFRONT_ROOF_SHARE):
        path, why = _sf_roof_file_once([])
    return path, why

def _sf_roof_scandir(d):
    """os.scandir of a roof folder. In test mode ASTRO_TEST_SF_ROOF_DENY_ONCE
    makes the first one refuse this account, as Windows does before a guest
    session to the roof share exists (error 1326)."""
    global _SF_ROOF_DENIED_ONCE
    if TEST_ROOT and os.environ.get("ASTRO_TEST_SF_ROOF_DENY_ONCE") and not _SF_ROOF_DENIED_ONCE:
        _SF_ROOF_DENIED_ONCE = True
        e = OSError(errno.EACCES, "test: the user name or password is incorrect (no guest session yet)", d)
        e.winerror = 1326
        raise e
    return os.scandir(d)

_SF_ROOF_DENIED_ONCE = False

def _sf_roof_file_once(denied):
    """The roof file: STARFRONT_ROOF_FILE when set; else this building's own
    file, <roof share>\\roof\\building-<STARFRONT_BUILDING>\\RoofStatusFile.txt
    (the layout seen on 16 Nov 2026; another file in that folder is taken,
    the newest, only when that name is not there). The share holds every
    building's roof, so a folder for another building is NEVER read: with
    building folders there and none for this building, the answer is no file.
    Only a roof folder with no building folders at all (an older layout) is
    searched for its newest file. (None, why) when there is none."""
    if STARFRONT_ROOF_FILE:
        return (STARFRONT_ROOF_FILE, "") if os.path.isfile(STARFRONT_ROOF_FILE) \
            else (None, f"the roof file is not there: {STARFRONT_ROOF_FILE}")
    folder = os.path.join(STARFRONT_ROOF_SHARE, "roof")

    def newest_in(d, prefer=None):
        best, best_m = None, None
        with _sf_roof_scandir(d) as it:
            for e in it:
                try:
                    if not e.is_file(follow_symlinks=False):
                        continue
                    if prefer and e.name.lower() == prefer.lower():
                        return e.path
                    m = e.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                if best_m is None or m > best_m:
                    best, best_m = e.path, m
        return best

    want = f"building-{STARFRONT_BUILDING}"
    mine, buildings = None, []
    try:
        with _sf_roof_scandir(folder) as it:
            for e in it:
                try:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if re.fullmatch(r"building[-_ ]?\d+", e.name, re.I):
                    buildings.append(e.name)
                    if re.sub(r"[-_ ]", "-", e.name.lower()) == want or e.name.lower() == f"building{STARFRONT_BUILDING}":
                        mine = e.path
    except OSError as e:
        if sf_is_access_denied(e):
            denied.append(e)
        return None, f"the roof folder could not be listed ({folder}): {e}"
    if mine:
        try:
            path = newest_in(mine, prefer=SF_ROOF_NAME)
        except OSError as e:
            if sf_is_access_denied(e):
                denied.append(e)
            return None, f"building {STARFRONT_BUILDING}'s roof folder could not be listed ({mine}): {e}"
        return (path, "") if path else (None, f"no file under {mine}")
    if buildings:
        return None, (f"there is no folder for building {STARFRONT_BUILDING} under {folder} (it holds "
                      f"{len(buildings)} other building{'' if len(buildings) == 1 else 's'}; set STARFRONT_BUILDING "
                      f"if the telescope moved)")
    try:
        path = newest_in(folder)
    except OSError as e:
        if sf_is_access_denied(e):
            denied.append(e)
        return None, f"the roof folder could not be listed ({folder}): {e}"
    return (path, "") if path else (None, f"no file under {folder}")

def sf_parse_roof(text):
    """(state, since) from a roof file of any of the shapes rollout step 1
    may find: JSON ({"state": "open"}, {"is_open": true}, {"roof": "closed"}),
    key=value or key: value lines, or plain words. Looks for open or closed,
    a key naming the roof, state or status first, then anywhere in the text.
    Both words with no deciding key is 'unknown'. `since` is a time-like
    value beside a key such as since, time, updated or state_update."""
    raw = str(text or "")
    state, since = "unknown", None
    picked = {}
    try:
        d = json.loads(raw)
    except ValueError:
        d = None
    if isinstance(d, dict):
        for k, v in d.items():
            picked[str(k).lower()] = v
    else:
        for ln in raw.splitlines():
            m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_ .-]*?)\s*[=:]\s*(.+?)\s*$", ln)
            if m:
                picked[m.group(1).strip().lower()] = m.group(2).strip()

    def word(v):
        if isinstance(v, bool):
            return "open" if v else "closed"
        s = str(v).strip().lower()
        if re.search(r"\b(open|opened|true)\b", s) and not re.search(r"\b(closed|close|false)\b", s):
            return "open"
        if re.search(r"\b(closed|close|false)\b", s) and not re.search(r"\b(open|opened|true)\b", s):
            return "closed"
        return None
    for k in ("roof", "roof_state", "roofstate", "roof status", "state", "status", "is_open", "isopen", "open"):
        if k in picked:
            w = word(picked[k])
            if k in ("is_open", "isopen", "open") and isinstance(picked[k], str):
                w = word(picked[k])
            if w:
                state = w
                break
    if state == "unknown":
        has_open = re.search(r"\bopen(ed)?\b", raw, re.I) is not None
        has_closed = re.search(r"\bclosed?\b", raw, re.I) is not None
        if has_open != has_closed:
            state = "open" if has_open else "closed"
    for k in ("since", "state_since", "time", "timestamp", "updated", "updated_at", "state_update",
              "last_update", "last_change", "changed", "at", "when", "date"):
        v = picked.get(k)
        if isinstance(v, (str, int, float)) and str(v).strip():
            since = str(v).strip()
            break
    if since is None and not isinstance(d, dict):
        # a line such as "2026-11-14 00:58:33 Roof Status: CLOSED" or
        # "11/14/2026 12:58:33 AM Roof Status: CLOSED": the time stands alone
        m = (re.search(r"\d{4}-\d{2}-\d{2}[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:[AaPp][Mm]\b)?(?:\s*(?:Z|[+-]\d{2}:?\d{2}))?", raw)
             or re.search(r"\d{1,2}/\d{1,2}/\d{4}[ ,T]+\d{1,2}:\d{2}(?::\d{2})?\s*(?:[AaPp][Mm]\b)?", raw))
        if m:
            since = m.group(0).strip()
    return state, since

def read_roof(now=None):
    """The roof's state from the customer share: the file is opened read
    only, read, and closed at once (a `with` block, nothing else: a client
    that held a roof file open made Starfront add a lock cleaner, FACTS
    section 3). Returns {state, since, raw, readAt, file}; `state` is open,
    closed or unknown. Each reading is appended to starfront-roof.jsonl with
    the raw text, so rollout step 1 can fix the parser against real files
    and a night can show its roof-open hours."""
    global _SF_ROOF_LAST
    read_at = _utc_iso(now)
    path, why = sf_roof_file()
    raw, state, since, file_time = "", "unknown", None, None
    if path:
        try:
            # when the file was last written (a look at the folder's entry: no
            # handle is held). Starfront writes it when the roof moves, so with
            # no time in the text this is when the roof last changed.
            file_time = _utc_iso(datetime.fromtimestamp(os.stat(path).st_mtime, timezone.utc))
        except (OSError, OverflowError, ValueError):
            file_time = None
        try:
            with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
                _SF_ROOF_LAST = f
                raw = f.read(65536)
            state, since = sf_parse_roof(raw)
        except OSError as e:
            why = f"the roof file could not be read ({path}): {e}"
    out = {"state": state, "since": since, "raw": raw, "readAt": read_at, "file": path, "why": why or None,
           "fileTime": file_time}
    try:
        prev = sf_roof_log(limit=1)
        if since is None and state != "unknown" and file_time:
            out["since"] = file_time
        elif since is None and prev and prev[-1].get("state") == state and prev[-1].get("since"):
            out["since"] = prev[-1]["since"]          # unchanged since the earlier reading
        elif since is None and state != "unknown":
            out["since"] = read_at
        log_path = sf_state_path(SF_ROOF_LOG)
        _confine(log_path, "the Starfront roof log")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": read_at, "state": state, "since": out["since"], "file": path,
                                "raw": raw[:4000], "why": why or None, "fileTime": file_time},
                               ensure_ascii=False) + "\n")
    except OSError as e:
        debug(f"roof log not written: {e}")
    return out

def sf_roof_log(limit=5000):
    """The last `limit` rows of starfront-roof.jsonl, oldest first."""
    rows = []
    try:
        with open(sf_state_path(SF_ROOF_LOG), encoding="utf-8") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get("at"), str):
                    rows.append(r)
    except OSError:
        pass
    return rows[-limit:]

def sf_roof_open_hours(rows, start, end, cap_minutes=40):
    """Hours the roof was open between two aware times, from the log's
    readings: an 'open' reading counts until the next reading, at most
    `cap_minutes` (readings are 20 minutes apart; a gap is not assumed open)."""
    pts = []
    for r in rows:
        at = _parse_utc(r.get("at"))
        if at:
            pts.append((at, r.get("state")))
    pts.sort(key=lambda x: x[0])
    total = 0.0
    for i, (at, state) in enumerate(pts):
        if state != "open":
            continue
        nxt = pts[i + 1][0] if i + 1 < len(pts) else at + timedelta(minutes=cap_minutes)
        a, b = max(at, start), min(min(nxt, at + timedelta(minutes=cap_minutes)), end)
        if b > a:
            total += (b - a).total_seconds() / 3600.0
    return round(total, 2)

# ── the share: listing, headers, the inventory cache ─────────────────────────

def _sf_scandir(path):
    """One os.scandir of one folder, as (name, is_dir, size, mtime_ns, is_link)
    rows. Never os.walk: over a 120 ms tunnel every round trip counts. Any
    OSError is the caller's to treat as 'incomplete'. In test mode
    ASTRO_TEST_SF_FAIL_LIST names a folder whose listing fails."""
    global _SF_DENIED_ONCE
    if TEST_ROOT and os.environ.get("ASTRO_TEST_SF_FAIL_LIST") \
            and os.path.basename(path.rstrip("\\/")) == os.environ.get("ASTRO_TEST_SF_FAIL_LIST"):
        raise OSError(errno.EIO, "test: the share stopped answering while it was listed", path)
    if TEST_ROOT and os.environ.get("ASTRO_TEST_SF_DENY_ONCE") and not _SF_DENIED_ONCE \
            and sf_inside(path, STARFRONT_SHARE):
        # test: the share's first listing is refused, as Windows refuses a
        # Seestar share before a guest session is open (error 5)
        _SF_DENIED_ONCE = True
        e = PermissionError(errno.EACCES, "test: access is denied (no guest session yet)", path)
        e.winerror = 5
        raise e
    out = []
    with os.scandir(path) as it:
        for e in it:
            link = e.is_symlink()
            if link:
                out.append((e.name, False, 0, 0, True))
                continue
            st = e.stat(follow_symlinks=False)
            out.append((e.name, e.is_dir(follow_symlinks=False), int(st.st_size), int(st.st_mtime_ns), False))
    if _SF_LIVE_CTX["project"] and _SF_LIVE_CTX["stage"] in ("starting", "listing"):
        sf_live_listed(_SF_LIVE_CTX["listed"] + sum(1 for row in out if not row[1]))
    return out

_SF_DENIED_ONCE = False                       # the ASTRO_TEST_SF_DENY_ONCE hook has fired
_SF_GUEST_TRIED = set()                       # hosts a guest session was opened for, this process
_SF_DENIED_WINERRORS = {5, 86, 1219, 1326, 2202}
# 5 access is denied, 86 the network password is not correct, 1219 several
# connections to one server under different names, 1326 the user name or
# password is incorrect, 2202 the user name is not valid: what Windows says
# when it tried this account on the Seestar instead of guest (FACTS section 2)

def sf_is_access_denied(exc):
    """Did a listing fail because the share would not let this account in?"""
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in _SF_DENIED_WINERRORS

def sf_guest_session(share):
    """Open the guest session a Seestar's share needs, by itself: Windows
    tries the signed-in account first and gets "access is denied" until a
    guest session to the telescope exists. Two commands, the ones Brett
    typed by hand (guest, with an empty password: the Seestar has none):
        net use \\\\HOST\\IPC$ /user:guest ""
        net use "\\\\HOST\\EMMC Images" /user:guest ""
    Once per host per run. Windows only; elsewhere it does nothing. In test
    mode net is never run: the call is recorded (kind "net-use"). True when
    the commands were run (or recorded), so the caller lists again."""
    host = sf_unc_host(share)
    key = (host or str(share)).lower()
    if key in _SF_GUEST_TRIED:
        return False
    _SF_GUEST_TRIED.add(key)
    m = re.match(r"^\\\\(?:\?\\UNC\\)?[^\\]+\\([^\\]+)", str(share or ""))
    root = f"\\\\{host}\\{m.group(1)}" if host and m else str(share)
    cmds = [["net", "use", f"\\\\{host or 'HOST'}\\IPC$", "/user:guest", ""],
            ["net", "use", root, "/user:guest", ""]]
    if TEST_ROOT:
        _test_record("net-use", share=str(share), host=host or "", commands=cmds)
        return True
    if not IS_WINDOWS or not host:
        return False
    ok = True
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=60,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode != 0:
                ok = False
                debug(f"{' '.join(cmd[:3])} answered {r.returncode}: {((r.stdout or '') + (r.stderr or '')).strip()[:200]}")
        except (OSError, subprocess.SubprocessError) as e:
            ok = False
            debug(f"net use could not be run: {e}")
    info(f"Signed in to the telescope's share as guest ({host})." if ok else
         f"Tried to sign in to the telescope's share as guest ({host}); listing it again.")
    return True

def sf_signed_in(fn, share=None):
    """Run one listing; when the share refuses this account, open the guest
    session and run it once more. Any other failure, or a second refusal,
    is the caller's to handle."""
    try:
        return fn()
    except OSError as e:
        if sf_is_access_denied(e) and sf_guest_session(share or STARFRONT_SHARE):
            return fn()
        raise

def sf_disk_usage(path):
    """shutil.disk_usage on the share root (Windows accepts a UNC root), as
    (total, used, free) bytes, or None. A function of its own so a test can
    stand in a disk of a known size."""
    if TEST_ROOT and os.environ.get("ASTRO_TEST_SF_DISK"):
        # a test's disk of a known size: "total,used,free" in bytes
        try:
            t, u, f = (int(x) for x in os.environ["ASTRO_TEST_SF_DISK"].split(","))
            return (t, u, f)
        except ValueError:
            return None
    try:
        u = shutil.disk_usage(path)
        return (int(u.total), int(u.total - u.free), int(u.free))
    except OSError:
        return None

def sf_project_folder(name):
    """What a MyWorks folder is: (project name, part). The project is the
    folder's base: 'M 42' for 'M 42' and 'M 42_sub'; 'M 45_mosaic' for
    'M 45_mosaic', 'M 45_mosaic_sub' and 'M 45_mosaic_pt'. Parts: 'stacks',
    'subs', 'panels'. The Seestar's mode folders and anything else are
    (None, None), listed but never counted as a project."""
    n = str(name)
    if n.lower() in {m.lower() for m, _l in SEESTAR_NON_DSO_MAP} or n.lower().startswith("."):
        return None, None
    if n.endswith("_mosaic_pt"):
        return n[:-3], "panels"
    if n.endswith("_sub"):
        return n[:-4], "subs"
    return n, "stacks"

def sf_file_kind(name):
    """sub (a .fit light), jpg, thn (a thumbnail) or other, from the name."""
    low = str(name).lower()
    if "_thn" in low:
        return "thn"
    if _SF_FIT_RE.search(low):
        return "fit"
    if low.endswith((".jpg", ".jpeg", ".png")):
        return "jpg"
    return "other"

def sf_parse_sub_name(name):
    """{exp, filter, stamp, n, target} from a sub's name, the fields the
    name carries (exposure optional: a bare-stamp name has only the stamp)."""
    m = _SF_SUB_RE.match(str(name))
    if m:
        return {"exp": float(m.group("exp")), "filter": (m.group("filter") or "").upper() or None,
                "stamp": m.group("stamp"), "n": int(m.group("n")), "target": m.group("target")}
    st = _SEESTAR_STAMP_RE.search(str(name))
    sess = _STACK_SESSION_RE.search(str(name))
    return {"exp": float(sess.group(1)) if sess else None,
            "filter": sess.group(2).upper() if sess else None,
            "stamp": (st.group(1) + "-" + st.group(2)) if st else None, "n": None, "target": None}

def sf_read_header(path, blocks=4):
    """The FITS header's cards as {KEY: value} from ONE read of the first
    `blocks` 2880-byte blocks (11.5 KB, one round trip over SMB; a Seestar
    header is longer than one block, so one block alone would miss the site
    and pointing cards). Strings unquoted, numbers as floats, T/F as bools.
    No astropy. Raises OSError when the file can't be read."""
    with open(path, "rb") as f:
        data = f.read(2880 * max(1, int(blocks)))
    out = {}
    for i in range(0, len(data) - 79, 80):
        card = data[i:i + 80].decode("ascii", "replace")
        key = card[:8].strip()
        if key == "END":
            break
        if card[8:10] != "= " or not key:
            continue
        rest = card[10:]
        if rest.lstrip().startswith("'"):
            m = re.match(r"\s*'((?:[^']|'')*)'", rest)
            out[key] = m.group(1).replace("''", "'").strip() if m else rest.strip()
            continue
        val = rest.split("/", 1)[0].strip()
        if val in ("T", "F"):
            out[key] = val == "T"
        else:
            try:
                out[key] = float(val)
            except ValueError:
                out[key] = val
    return out

def sf_header_facts(h):
    """The sanity fields from a header: {exptime, gain, dateObs, siteLat,
    siteLong, ra, dec} with None where a card is missing. RA/DEC are taken
    as degrees; OBJCTRA/OBJCTDEC as 'HH MM SS' and '+DD MM SS'."""
    def num(k):
        v = h.get(k)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) else None

    def sexa(k, hours=False):
        v = h.get(k)
        if v is None:
            return None
        parts = re.split(r"[\s:]+", str(v).strip())
        try:
            sign = -1.0 if parts[0].startswith("-") else 1.0
            nums = [abs(float(p)) for p in parts[:3]]
            val = nums[0] + (nums[1] if len(nums) > 1 else 0) / 60 + (nums[2] if len(nums) > 2 else 0) / 3600
            return sign * val * (15.0 if hours else 1.0)
        except (ValueError, IndexError):
            return None
    ra, dec = num("RA"), num("DEC")
    if ra is None or dec is None:
        ra, dec = sexa("OBJCTRA", hours=True), sexa("OBJCTDEC")
    d = h.get("DATE-OBS")
    return {"exptime": num("EXPTIME"), "gain": num("GAIN"),
            "dateObs": str(d)[:23] if isinstance(d, str) and d else None,
            "siteLat": num("SITELAT"), "siteLong": num("SITELONG"), "ra": ra, "dec": dec}

def sf_separation_deg(ra1, dec1, ra2, dec2):
    """Angular distance between two sky positions, degrees."""
    r1, d1, r2, d2 = (math.radians(x) for x in (ra1, dec1, ra2, dec2))
    c = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(r1 - r2)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))

def sf_list_share(share):
    """The limited listing DESIGN.md step 2 asks for: MyWorks' top level,
    then one scandir of each project folder (stacks), *_sub, *_mosaic_sub
    and *_mosaic_pt folder, and darklibrary's top level (count and size
    only). Returns {"files": {relpath: (size, mtimeNs, project, part)},
    "darklibrary": {...}, "skipped": [...]} (a link, or a name that climbs
    out of MyWorks, is skipped and named, never followed). Raises OSError on
    any listing error: the caller then ends 'incomplete'. Phase 2 adds
    "folders" ({project: [the parts it has a folder for]}: a project with no
    subs folder is stacks only), "darkPairs" (the dark library's top-level
    (name, size) pairs, for the telescope's fingerprint) and "darkListed"
    (False when the telescope has no darklibrary folder at all)."""
    myworks = os.path.join(share, "MyWorks")
    files, skipped, folders = {}, [], {}
    top = _sf_scandir(myworks)
    for name, is_dir, _size, _m, link in sorted(top):
        if link:
            skipped.append(f"MyWorks/{name} (a link: not followed)")
            continue
        if not is_dir:
            continue
        project, part = sf_project_folder(name)
        if project is None:
            continue
        folder = os.path.join(myworks, name)
        if not sf_inside(folder, myworks):
            skipped.append(f"MyWorks/{name} (outside MyWorks)")
            continue
        folders.setdefault(project, []).append(part)
        for fname, f_is_dir, size, mtime_ns, f_link in _sf_scandir(folder):
            if f_link or f_is_dir or fname.startswith("."):
                continue
            rel = f"MyWorks/{name}/{fname}"
            if not sf_inside(os.path.join(folder, fname), myworks):
                skipped.append(f"{rel} (outside MyWorks)")
                continue
            files[rel] = (size, mtime_ns, project, part)
    dark = {"files": 0, "bytes": 0, "newestMtime": None}
    dark_dir = os.path.join(share, "darklibrary")
    pairs, dark_listed = [], True
    try:
        rows = _sf_scandir(dark_dir)
    except (FileNotFoundError, NotADirectoryError) as e:
        # no darklibrary folder on this device. A dropped link also reads as
        # "not found" on Windows (errors 53 and 67): that is "cannot tell",
        # a listing failure like any other, never "this device has no darks"
        if sf_is_link_drop(e):
            raise
        rows, dark_listed = [], False
    newest = 0
    for fname, f_is_dir, size, mtime_ns, f_link in rows:
        if f_link or f_is_dir:
            continue
        dark["files"] += 1
        dark["bytes"] += size
        newest = max(newest, mtime_ns)
        pairs.append((fname, size))
    dark["newestMtime"] = _utc_iso(datetime.fromtimestamp(newest / 1e9, timezone.utc)) if newest else None
    dark["gb"] = round(dark["bytes"] / 1e9, 2)      # the page reads gb (DESIGN.md); bytes stay for exactness
    return {"files": files, "darklibrary": dark, "skipped": skipped,
            "folders": {k: sorted(set(v)) for k, v in folders.items()},
            "darkPairs": sorted(pairs), "darkListed": dark_listed}

# ── which telescope is this? (Phase 2) ───────────────────────────────────────
# On 16 Nov 2026 the Seestar's address changed, and the old address answered
# as someone else's empty Seestar: the scan listed it and said "No projects".
# So the importer remembers the telescope it met (starfront-status.json,
# "device") by what only that unit holds: its dark library's top-level names
# and sizes, hashed, and the size of its storage. A different device at the
# address stops the scan, raises an alarm, and can never be pulled from.

def sf_device_fingerprint(dark_pairs, total_bytes):
    """{darkHash, darkFiles, totalBytes} for the device a listing saw."""
    pairs = sorted([str(n), int(sz)] for n, sz in (dark_pairs or []))
    h = hashlib.sha256(json.dumps(pairs, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {"darkHash": h, "darkFiles": len(pairs),
            "totalBytes": int(total_bytes) if isinstance(total_bytes, (int, float)) and total_bytes else None}

def sf_device_words(fp):
    """'darklibrary of 12 files, 111.5 GB' for a fingerprint."""
    if not isinstance(fp, dict):
        return "nothing"
    n = fp.get("darkFiles")
    gb = f"{fp['totalBytes'] / 1e9:.1f} GB" if fp.get("totalBytes") else "storage size not read"
    return f"darklibrary of {n} file{'' if n == 1 else 's'}, {gb}"

def sf_device_remembered(status):
    """The fingerprint the importer remembers, or None: nothing remembered
    yet, or --starfront-accept-device said to forget it."""
    d = status.get("device") if isinstance(status.get("device"), dict) else None
    if not d or d.get("acceptNext") or not isinstance(d.get("darkHash"), str):
        return None
    return d

def sf_device_overlap(files, inv_old):
    """How many files the last scan listed are still there with the same
    size and modification time: the same telescope still holds them."""
    n = 0
    for rel, row in files.items():
        old = inv_old.get(rel) if isinstance(inv_old, dict) else None
        if isinstance(old, dict) and old.get("size") == row[0] and old.get("mtimeNs") == row[1]:
            n += 1
    return n

def sf_device_verdict(remembered, seen, files, inv_old):
    """Is the device a listing saw the telescope the importer knows?
    'new' (nothing remembered: remember it), 'match', 'changed' (the same
    telescope with a changed dark library: files the last scan listed are
    still there) or 'wrong' (a different device). Returns (verdict, overlap).
    Two cautions beyond the plain comparison: with nothing remembered but a
    list of files from an earlier scan, a device holding none of them is
    'wrong' too (the importer knows a telescope by its files even before it
    has a fingerprint); and an EMPTY dark library tells one Seestar of a
    model from another no better than nothing, so a match on it also needs
    one of the earlier files, when there were any."""
    known = isinstance(inv_old, dict) and len(inv_old) > 0
    overlap = sf_device_overlap(files, inv_old) if known else 0
    if remembered is None:
        return ("wrong" if known and not overlap else "new"), overlap
    same_dark = remembered.get("darkHash") == seen.get("darkHash")
    a, b = remembered.get("totalBytes"), seen.get("totalBytes")
    same_size = (a == b) if (a and b) else None            # None: one of the two was not read
    if same_dark and same_size is not False:
        if (remembered.get("darkFiles") or 0) > 0 or not known or overlap:
            return "match", overlap
        return "wrong", overlap
    return ("changed" if overlap else "wrong"), overlap

def sf_device_alarm(wrong, short=None, text=None, said=None):
    """Raise or clear the 'starfront-device' alarm (the 1.10.1 alarms: the
    status line, the panel, the Observatory, a notification and a push, once
    a day while it stands; it clears by itself on the next scan that finds
    the right telescope)."""
    d = _watch_load()
    before = json.dumps(d, sort_keys=True)
    if wrong:
        _alarm_set(d, "starfront-device", short, text)
    else:
        _alarm_clear(d, "starfront-device", said or "The device at the Starfront telescope's address is the "
                                                    "telescope the importer knows again.")
    if json.dumps(d, sort_keys=True) != before:
        _watch_save(d)

SF_DEVICE_ALARM_SHORT = "Check the Starfront telescope: the device at its address is not the one the importer knows"
SF_DEVICE_ALARM_EMPTIED_SHORT = ("Check the Starfront telescope: none of its files from the last scan are there. "
                                 "If you deleted them in the Seestar app, run --starfront-accept-device")

def sf_device_refusal(remembered, seen, overlap, inv_old, doing="counted", emptied=False):
    """The plain words for a wrong device, said and raised as an alarm.
    Returns the one-line reason. `emptied`: the device has the remembered
    storage size and dark library but none of the last scan's files, which
    is what the telescope looks like after its projects were deleted in the
    Seestar app (1.10.7): said so, and the choice left to Brett, because an
    empty Seestar of the same model looks the same."""
    known = len(inv_old) if isinstance(inv_old, dict) else 0
    was = sf_device_words(remembered) if remembered else f"the {known:,} files of the last scan"
    if emptied:
        text = (f"The telescope at {STARFRONT_SHARE} has the same storage size and dark library as yours "
                f"({sf_device_words(seen)}), but none of the {known:,} files the last scan listed (what went, and "
                f"whether it was home, is listed above). That is what your telescope looks like after its "
                f"projects were deleted in the Seestar app, but an empty Seestar of the same model looks the same, "
                f"so the importer does not decide this. Nothing was {doing} and nothing was changed. If you "
                f"deleted them, run --starfront-accept-device and scan again. If you did not, check the "
                f"telescope's address in the Seestar app and tell Starfront.")
        error(text)
        sf_device_alarm(True, SF_DEVICE_ALARM_EMPTIED_SHORT, text)
        return "the telescope holds none of the files the last scan listed: emptied in the Seestar app, or another unit"
    text = (f"The device answering at {STARFRONT_SHARE} is not the telescope the importer knows "
            f"(remembered: {was}; found: {sf_device_words(seen)}"
            + (f", and none of the {known:,} files the last scan listed" if known and not overlap else "")
            + f"). Nothing was {doing} and nothing was changed. Starfront may have given the telescope a "
              f"new address: check it, and put the right one in config.json (STARFRONT_SEESTAR_IP or "
              f"STARFRONT_SHARE). If the telescope itself was replaced or wiped, run --starfront-accept-device "
              f"and scan again.")
    error(text)
    sf_device_alarm(True, SF_DEVICE_ALARM_SHORT, text)
    return "the device at the telescope's address is not the telescope the importer knows"

def run_starfront_accept_device():
    """--starfront-accept-device: forget the remembered telescope, so the
    next scan remembers whatever it finds (for a replaced or wiped unit).
    Says what it forgot. Nothing is deleted or renamed: one field in
    starfront-status.json tells the next scan to start afresh, and that scan
    then writes its own lists over the old ones."""
    st = sf_status_read()
    dev = st.get("device") if isinstance(st.get("device"), dict) else {}
    inv = _read_json_file(sf_state_path(SF_INVENTORY_FILE))
    n_inv = len(inv.get("entries") or {}) if isinstance(inv.get("entries"), dict) else 0
    if dev.get("acceptNext"):
        info("The importer has already been told to forget the telescope: the next scan remembers "
             "whatever it finds.")
        return True
    had = isinstance(dev.get("darkHash"), str)
    forgot = {k: dev.get(k) for k in ("darkHash", "darkFiles", "totalBytes", "rememberedAt", "share") if k in dev}
    st["device"] = {"acceptNext": True, "acceptedAt": _utc_iso(), "forgot": forgot or None,
                    "forgotInventoryFiles": n_inv}
    sf_status_write(st)
    if had:
        info(f"Forgotten: the telescope with a {sf_device_words(dev)}, remembered on "
             f"{str(dev.get('rememberedAt') or '?')[:10]}.")
    else:
        info("No telescope was remembered yet.")
    info(f"Forgotten too: the list of {n_inv:,} file{'' if n_inv == 1 else 's'} from the last scan, as a way "
         f"to recognise the telescope. The files in the state folder stay where they are; the next scan "
         f"writes its own lists over them.")
    info(f"The next scan remembers whatever telescope it finds at {STARFRONT_SHARE}. Nothing already "
         f"pulled is touched.")
    return True

def sf_targets_read():
    d = _read_json_file(sf_state_path(SF_TARGETS_FILE))
    return {k: v for k, v in d.items() if isinstance(k, str) and not k.startswith("schema")
            and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0}

def sf_target_hours(targets, display, tid, name):
    """The hours a project is measured against: an override keyed by the
    contract's canonical name (then its id, then the folder name), else
    STARFRONT_DEFAULT_HOURS. A mosaic shares its object's target: 'M 45'
    covers the M 45_mosaic project too."""
    plain = re.sub(r"\s+\(mosaic\)$", "", str(display or ""))
    base = re.sub(r"_mosaic$", "", str(name or ""))
    for k in (display, plain, tid, name, base):
        if k and k in targets:
            return float(targets[k])
    return float(STARFRONT_DEFAULT_HOURS)

def run_starfront_target(name, hours):
    """--starfront-target NAME HOURS: set one project's target in
    starfront-targets.json, keyed by the contract's canonical name (the raw
    name when the contract doesn't know it). 0 removes the override."""
    try:
        h = float(str(hours).strip())
        if not math.isfinite(h) or h < 0:
            raise ValueError
    except (TypeError, ValueError):
        error(f"HOURS must be a number of hours (0 removes the override), not {hours!r}.")
        return False
    contract = load_contract()
    t, how = resolve_target(contract, str(name))
    key = target_display(t) if t else str(name).strip()
    if not t:
        warn(f"The contract doesn't know {name!r} ({how}); the target is kept under that name as it is.")
    path = sf_state_path(SF_TARGETS_FILE)
    d = _read_json_file(path)
    d = {k: v for k, v in d.items() if k != "schema"}
    if h == 0:
        d.pop(key, None)
        info(f"Target removed for {key}: the default of {STARFRONT_DEFAULT_HOURS} h applies.")
    else:
        d[key] = h
        info(f"Target set: {key} = {h:g} h.")
    _write_json_file(path, {"schema": SF_TARGETS_SCHEMA, **d})
    return True

def _sf_num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None

def sf_mixed_words(exps, filters, gains):
    """What is mixed, in words, for the mixed-settings flag: 'exposure 10.0s
    and 30.0s', 'filter IRCUT and LP', 'gain 80 and 200'; more than one kind
    joined with '; '. Empty when nothing is mixed."""
    def join(xs):
        xs = list(xs)
        return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]
    bits = []
    if len(exps) > 1:
        bits.append("exposure " + join(f"{e:.1f}s" for e in sorted(exps)))
    if len(filters) > 1:
        bits.append("filter " + join("none in the name" if f == "none" else str(f) for f in sorted(filters)))
    if len(gains) > 1:
        bits.append("gain " + join(str(int(g)) if g == int(g) else f"{g:g}" for g in sorted(gains)))
    return "; ".join(bits)

def sf_fit_signature(rows):
    """One short mark for a project's .fit files as a listing saw them
    (path, size and modification time of each): the pull writes it down, and
    while a later scan finds the same mark, nothing on the telescope has
    changed since that pull."""
    fits = sorted((rel, int(size), int(mtime_ns)) for rel, size, mtime_ns, _part in rows
                  if sf_file_kind(rel) == "fit")
    return hashlib.sha256(json.dumps(fits, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()[:24]

def sf_pull_running(status=None):
    """Is a pull from the telescope running right now? The import lock held
    by a live pull, or a project marked 'pulling' by a process that is still
    alive. A mark left by a pull that died says nothing."""
    try:
        with open(LOCK_PATH, encoding="utf-8") as f:
            lk = json.load(f)
        if isinstance(lk, dict) and lk.get("what") == "starfront-pull" and pid_alive(lk.get("pid")):
            return True
    except (OSError, ValueError):
        pass
    st = status if isinstance(status, dict) else sf_status_read()
    for rec in (st.get("projects") or {}).values():
        if isinstance(rec, dict) and rec.get("status") == "pulling" and pid_alive(rec.get("pullPid")):
            return True
    return False

def sf_build_projects(files, inv, headers, contract, targets, tz, tonight, status_projects, folders=None):
    """The per-project facts from the listing and the caches (DESIGN step 6),
    as the record's `projects[]`. `inv` is the inventory cache's entries
    after this listing was folded in, `headers` the header cache; both keyed
    by relpath. `folders` ({project: parts}) says which projects have a subs
    folder: one with stacks and no subs folder is 'stacks-only' (no target,
    no per cent, no ETA, never ready). The pull's facts for a project
    (`pulled`, `sourceRehashed`, 'pulling' and 'pulled-awaiting-clear') come
    from the status file's entry for it."""
    by_project = {}
    for rel, (size, mtime_ns, project, part) in files.items():
        by_project.setdefault(project, []).append((rel, size, mtime_ns, part))
    try:
        today = date.fromisoformat(tonight)
    except (TypeError, ValueError):
        today = date.today()
    window_from = (today - timedelta(days=13)).isoformat()      # the last 14 calendar nights
    out = []
    for project in sorted(by_project):
        rows = by_project[project]
        mosaic = project.endswith("_mosaic")
        base = project[:-7] if mosaic else project
        catalog = SEESTAR_CATALOG_RE.match(base)
        lookup = SEESTAR_HIP_REMAP.get(catalog.group(1), catalog.group(1)) if catalog else base
        t, _how = resolve_target(contract, lookup)
        tid = t.get("id") if t else None
        display = (target_display(t) if t else base) + (" (mosaic)" if mosaic else "")
        codes = [c for c in (t.get("codes") or []) if isinstance(c, str)] if t else []
        flags = []
        if not t:
            flags.append("unknown-name")
        nights, by_filter, by_gain = {}, {}, {}
        subs = stacks = panels = 0
        gb_bytes = 0
        exps, filters, gains = set(), set(), set()
        night_first = {}                                 # night -> (stamp, rel) of the first sub
        for rel, size, mtime_ns, part in sorted(rows):
            gb_bytes += size
            kind = sf_file_kind(rel)
            if kind != "fit":
                continue
            if part == "stacks":
                stacks += 1
                continue
            if part == "panels":
                panels += 1
                continue
            e = inv.get(rel) or {}
            subs += 1
            exp = _sf_num(e.get("exp"))
            night = e.get("night")
            if night:
                n = nights.setdefault(night, {"night": night, "hours": 0.0, "subs": 0})
                n["subs"] += 1
                if exp:
                    n["hours"] += exp / 3600.0
                key = (e.get("stamp") or "", rel)
                if night not in night_first or key < night_first[night]:
                    night_first[night] = key
            if exp:
                exps.add(round(exp, 3))
                filt = e.get("filter") or "none"
                filters.add(filt)
                by_filter[filt] = by_filter.get(filt, 0.0) + exp / 3600.0
        hours = sum(n["hours"] for n in nights.values())
        # the night's first sub carries the sanity header (read once, cached)
        clock, positions = None, {}
        for night in sorted(nights):
            if night not in night_first:
                continue
            rel = night_first[night][1]
            h = headers.get(rel) or {}
            if not h:
                continue
            g = _sf_num(h.get("gain"))
            if g is not None:
                gains.add(g)
                by_gain[str(int(g) if g == int(g) else g)] = by_gain.get(str(int(g) if g == int(g) else g), 0.0) + nights[night]["hours"]
            lat, lon = _sf_num(h.get("siteLat")), _sf_num(h.get("siteLong"))
            if lat is not None and lon is not None and "site-mismatch" not in flags \
                    and (abs(lat - STARFRONT_LAT) > 0.1 or abs(lon - STARFRONT_LON) > 0.1):
                flags.append("site-mismatch")
            stamp = (inv.get(rel) or {}).get("stamp")
            d_obs = sf_dateobs_dt(h.get("dateObs"))
            s_dt = sf_stamp_dt(stamp, tz) if stamp else None
            if d_obs and s_dt:
                diff_min = (s_dt - d_obs).total_seconds() / 60.0
                clock = {"night": night, "stamp": stamp, "dateObs": h.get("dateObs"),
                         "stampAsUtc": _utc_iso(s_dt.astimezone(timezone.utc)),
                         "differenceMinutes": round(diff_min, 1), "agree": abs(diff_min) <= 5.0}
                if abs(diff_min) > 5.0 and "clock-mismatch" not in flags:
                    flags.append("clock-mismatch")
            ra, dec = _sf_num(h.get("ra")), _sf_num(h.get("dec"))
            if ra is not None and dec is not None:
                positions[night] = (ra, dec)
        flag_notes = {}
        if len(exps) > 1 or len(filters) > 1 or len(gains) > 1:
            flags.append("mixed-settings")
            flag_notes["mixed-settings"] = sf_mixed_words(exps, filters, gains)
        if not mosaic and len(positions) > 1:
            pts = [positions[n] for n in sorted(positions)]
            if any(sf_separation_deg(*pts[i], *pts[i + 1]) > 10.0 / 60.0 for i in range(len(pts) - 1)):
                flags.append("pointing-moved")
        prev = status_projects.get(project) or {}
        prev = prev if isinstance(prev, dict) else {}
        signature = sf_fit_signature(rows)
        has_subs_folder = "subs" in (folders.get(project) or ()) if isinstance(folders, dict) else True
        stacks_only = subs == 0 and (stacks + panels) > 0 and not has_subs_folder
        if stacks_only:
            # the Seestar's own stacks with no saved subs (the real 'M 42'):
            # nothing to count hours from, so no target, per cent or ETA
            target_hours, percent, eta, status = None, None, None, "stacks-only"
        else:
            target_hours = sf_target_hours(targets, display, tid, project)
            percent = round(100.0 * hours / target_hours, 1) if target_hours else None
            status = "ready" if hours >= target_hours else "collecting"
            window = [n for n in nights.values() if n["night"] >= window_from]
            rate = (sum(n["hours"] for n in window) / len(window)) if window else 0.0
            eta = None
            if status == "collecting" and rate > 0:
                left = max(1, math.ceil((target_hours - hours) / rate))
                eta = {"nights": left, "date": (today + timedelta(days=left)).isoformat(),
                       "hoursPerClearNight": round(rate, 2)}
            # a pull's mark stands while the telescope holds exactly what that
            # pull saw; a project that has grown since is judged by its hours again
            if prev.get("status") == "pulled-awaiting-clear" and prev.get("pulledSignature") == signature:
                status, eta = "pulled-awaiting-clear", None
            elif prev.get("status") == "pulling" and pid_alive(prev.get("pullPid")):
                status, eta = "pulling", None
        rec = {"name": project, "tid": tid, "target": display, "codes": codes, "mosaic": mosaic,
               "hours": round(hours, 2), "subs": subs, "stacks": stacks, "panels": panels,
               "gb": round(gb_bytes / 1e9, 2), "targetHours": target_hours, "percent": percent,
               "eta": eta, "status": status, "flags": flags, "flagNotes": flag_notes,
               "nights": [{"night": n["night"], "hours": round(n["hours"], 3), "subs": n["subs"]}
                          for n in sorted(nights.values(), key=lambda x: x["night"])],
               "byFilter": {k: round(v, 2) for k, v in sorted(by_filter.items())},
               "byGain": {k: round(v, 2) for k, v in sorted(by_gain.items())},
               "firstNight": min(nights) if nights else None, "lastNight": max(nights) if nights else None,
               "notifiedReadyAt": prev.get("notifiedReadyAt"), "clock": clock, "signature": signature}
        if isinstance(prev.get("pulled"), dict):
            rec["pulled"] = prev["pulled"]
            rec["sourceRehashed"] = int(prev.get("sourceRehashed") or 0)
            rec["pulledAt"] = prev.get("pulledAt")
        out.append(rec)
    return out

# ── what changed on the telescope since the last scan (1.10.7) ─────────────
# Brett, 26 Nov 2026: "make sure the script is curious and firstly asks what's
# on it, and then comes back to me with fact, as it's possible I do things
# directly via the Seestar app". Every scan compares what it finds with what
# the last scan listed, before anything is judged, and says what is gone (and
# whether the importer had brought it home), what is new, and what is there.
# Only the frames count: a .fit, and a stack's JPG (the picture of the
# night's stack); a sub's JPG and a thumbnail are left out.

def sf_counted(rel, part, kind=None):
    """'fit', 'stack-jpg' or None (a file the changes report leaves out)."""
    kind = kind or sf_file_kind(rel)
    if kind == "fit":
        return "fit"
    if kind == "jpg" and part == "stacks":
        return "stack-jpg"
    return None

def sf_tally(entries):
    """{project: {"fits", "stackJpgs", "bytes", "subRels": set}} from
    (relpath, size, project, part, kind or None) rows. `subRels` holds the
    subs and mosaic panels only: the Seestar re-saves a stack under a new
    name as it grows, so a stack that is no longer there is not a loss."""
    out = {}
    for rel, size, project, part, kind in entries:
        what = sf_counted(rel, part, kind)
        if not what or not project:
            continue
        t = out.setdefault(project, {"fits": 0, "stackJpgs": 0, "bytes": 0, "subRels": set(), "stackRels": set(),
                                     "sizes": {}})
        t["fits" if what == "fit" else "stackJpgs"] += 1
        t["bytes"] += int(size or 0)
        t["sizes"][rel] = int(size or 0)
        if what == "fit" and part in ("subs", "panels"):
            t["subRels"].add(rel)
        elif what == "fit":
            t["stackRels"].add(rel)
    return out

def sf_home_words_exact(subs, stacks, sizes, home):
    """(safe, words) from the home index (1.11.0): each file gone from the
    telescope looked up, by its path and size, among the Starfront files this
    computer has home. Safe when every sub is home; a stack the Seestar
    re-saved after the pull is said apart."""
    def is_home(rel):
        return sf_home_has(home, rel, sizes.get(rel, -1))
    sh = sum(1 for r in subs if is_home(r))
    kh = sum(1 for r in stacks if is_home(r))
    n, k = len(subs), len(stacks)
    stack_words = ""
    if k and kh < k:
        stack_words = (f"; {k - kh} of its {k} stack{'' if k == 1 else 's'} {'was' if k - kh == 1 else 'were'} not "
                       f"(the Seestar's own stacked picture, re-made from the subs)")
    if not n:
        return (kh == k), ("all of it was home" if kh == k else f"{k - kh} of its {k} stacks were not home"), 0
    if sh == n:
        return True, f"all {n:,} sub{'' if n == 1 else 's'} {'was' if n == 1 else 'were'} home{stack_words}", 0
    if sh == 0:
        return False, (f"none of its {n:,} sub{'' if n == 1 else 's'} had been brought home by the importer "
                       f"(not kept anywhere unless you copied them by hand){stack_words}"), n
    return False, (f"{n - sh:,} of its {n:,} subs had not been brought home by the importer (not kept anywhere "
                   f"unless you copied them by hand){stack_words}"), n - sh

def sf_home_has(home, rel, size, mtime_ns=None):
    """Is this file of the telescope (its path, size and, when known on both
    sides, its time) among the Starfront files home here?"""
    h = home.get(rel) if isinstance(home, dict) else None
    if h is None:
        return False
    h_size, h_mtime = (h[0], h[1] if len(h) > 1 else None) if isinstance(h, (list, tuple)) else (h, None)
    try:
        if int(h_size) != int(size):
            return False
    except (TypeError, ValueError):
        return False
    return mtime_ns is None or h_mtime is None or int(h_mtime) == int(mtime_ns)

def sf_home_index_read():
    """{path on the telescope: [size, mtimeNs]} of every Starfront file home
    here, or None before the first ship or pull of 1.11 has written it."""
    d = _read_json_file(sf_state_path(SF_HOME_INDEX))
    return d.get("files") if d.get("schema") in ("starfront-home/1", "starfront-home/2") and isinstance(d.get("files"), dict) else None

def sf_home_words(rec, fits_listed):
    """(safe, words): what the importer had brought home of a project, from
    its status record (the pull's own count; the scan never reads the
    ledger). `fits_listed` is how many .fit files the last scan listed."""
    pulled = rec.get("pulled") if isinstance(rec, dict) and isinstance(rec.get("pulled"), dict) else None
    if not pulled or not int(pulled.get("files") or 0):
        return False, "never pulled through the importer (if you did not copy it by hand, it is not kept anywhere)"
    fits = int(pulled.get("fits") if pulled.get("fits") is not None else pulled.get("files") or 0)
    when = str(rec.get("pulledAt") or "")[:10]
    when = f" on {when}" if when else ""
    if fits >= fits_listed:
        return True, f"all of it was home: the importer brought {fits:,} .fit file{'' if fits == 1 else 's'} home{when}"
    # the status record counts only the LAST pull's listing (a later pull of a thinned project counts
    # less), so a smaller number here is not proof of a loss: said as such (26 Nov 2026, Rosette)
    return None, (f"pulled through the importer{when} ({fits:,} .fit files at its last pull); the exact count, "
                  f"file by file, shows after the next ship")

def sf_telescope_changes(inv_before, files, status_projects, last_at=None, home=None):
    """The facts of what changed since the last scan: gone projects, files
    gone from a project still there, new projects, and what is there now.
    Pure: reads only its arguments. `home` (the home index, 1.11.0) makes
    "was it home?" exact, file by file; without it the words come from the
    status record's count of the last pull, said as such."""
    before = sf_tally((rel, e.get("size"), e.get("project"), e.get("part"), e.get("kind"))
                      for rel, e in (inv_before or {}).items() if isinstance(e, dict))
    now = sf_tally((rel, row[0], row[2], row[3], None) for rel, row in (files or {}).items())
    sp = status_projects if isinstance(status_projects, dict) else {}
    gone, thinner, new = [], [], []
    for name in sorted(before):
        b = before[name]
        if name not in now:
            lost_n = None
            if home is not None:
                safe, words, lost_n = sf_home_words_exact(b["subRels"], b["stackRels"], b["sizes"], home)
            else:
                safe, words = sf_home_words(sp.get(name), b["fits"])
            gone.append({"project": name, "fits": b["fits"], "stackJpgs": b["stackJpgs"],
                         "gb": round(b["bytes"] / 1e9, 2), "home": safe, "words": words, "lost": lost_n})
            continue
        lost = b["subRels"] - now[name]["subRels"]
        if lost:
            lost_n = None
            if home is not None:
                safe, words, lost_n = sf_home_words_exact(lost, set(), b["sizes"], home)
            else:
                safe, words = sf_home_words(sp.get(name), b["fits"])
            thinner.append({"project": name, "goneFits": len(lost), "home": safe, "words": words, "lost": lost_n})
    for name in sorted(now):
        if name not in before:
            n = now[name]
            new.append({"project": name, "fits": n["fits"], "gb": round(n["bytes"] / 1e9, 2)})
    there = [{"project": name, "fits": now[name]["fits"], "stackJpgs": now[name]["stackJpgs"],
              "gb": round(now[name]["bytes"] / 1e9, 2)} for name in sorted(now)]
    return {"since": last_at, "known": bool(before), "gone": gone, "thinner": thinner, "new": new, "there": there,
            "changed": bool(gone or thinner or new),
            "notHome": [g["project"] for g in gone + thinner if g["home"] is False]}

def sf_changes_record(ch):
    """The changes report as it is kept in the scan file (no file lists)."""
    if not isinstance(ch, dict):
        return None
    return {k: ch.get(k) for k in ("since", "known", "changed", "gone", "thinner", "new", "there", "notHome")}

def sf_say_changes(ch, disk=None):
    """Say the changes report, plainly, before anything is judged."""
    if not ch.get("known"):
        return
    since = f" ({str(ch['since'])[:16].replace('T', ' ')} UTC)" if ch.get("since") else ""
    if not ch["changed"]:
        info(f"Since the last scan{since}: nothing was deleted from the telescope and no new project started.")
        return
    info(f"Since the last scan{since}, on the telescope:")
    for g in ch["gone"]:
        line = (f"  gone: {g['project']}, {g['fits']:,} .fit file{'' if g['fits'] == 1 else 's'}"
                + (f" and {g['stackJpgs']} stack JPG{'' if g['stackJpgs'] == 1 else 's'}" if g["stackJpgs"] else "")
                + f", {g['gb']} GB; {g['words']}")
        (warn if g["home"] is False else info)(line)
    for t in ch["thinner"]:
        line = (f"  {t['goneFits']:,} sub{'' if t['goneFits'] == 1 else 's'} gone from {t['project']} (the project "
                f"is still there); {t['words']}")
        (warn if t["home"] is False else info)(line)
    for n in ch["new"]:
        info(f"  new: {n['project']}, {n['fits']:,} .fit file{'' if n['fits'] == 1 else 's'}, {n['gb']} GB")
    if ch["notHome"]:
        warn("Deleted on the telescope before the importer had all of it: " + ", ".join(ch["notHome"])
             + ". If you copied those frames by hand, they are wherever you put them.")
    if disk:
        info(f"  now: {len(ch['there'])} project{'' if len(ch['there']) == 1 else 's'} on the telescope, "
             f"{disk[2] / 1e9:.1f} GB free of {disk[0] / 1e9:.1f} GB")

def sf_same_unit_words(remembered, seen):
    """True when the found device has the remembered storage size and dark
    library: what an emptied telescope looks like (and also, a caution, an
    empty Seestar of the same model)."""
    if not isinstance(remembered, dict) or not isinstance(seen, dict):
        return False
    a, b = remembered.get("totalBytes"), seen.get("totalBytes")
    return remembered.get("darkHash") == seen.get("darkHash") and bool(a and b and a == b)

def run_starfront_scan(now=None):
    """--starfront-scan, DESIGN.md's steps 1 to 9: the zone, the tunnel, the
    limited listing against the inventory cache, hours from filenames (a
    header block read once as the fallback, and once per project per night
    for the sanity checks), projects, nights at the site, flags, storage
    and the forecast, targets and the one-time ready push, then
    starfront-last-scan.json. Reads the share, writes only the state
    folder. A listing error anywhere ends the scan 'incomplete' with the
    caches left as they were. Returns {"ok", ...}; --projects reads the
    file this leaves and adds the record's `starfront` section."""
    tz = sf_require_zone("--starfront-scan")
    for w in CONFIG_WARNINGS:
        warn(w)
    ok, why = _starfront_share_ok(STARFRONT_SHARE)
    if not ok:
        error(why)
        return {"ok": False, "reason": why}
    now_utc = (now or _sf_now())
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    tonight = sf_night_of(now_utc, tz)
    paused = sf_flag(SF_PAUSE_FLAG)
    if paused:
        info("The starfront-pause flag is set: the scan still lists the share (read only) and says so in the record.")
    tun = ensure_tunnel()
    if not tun["up"]:
        error(f"The Starfront tunnel is down, so nothing was listed: {tun['reason']}")
        return {"ok": False, "reason": tun["reason"], "tunnel": tun}
    inv_path, hdr_path = sf_state_path(SF_INVENTORY_FILE), sf_state_path(SF_HEADERS_FILE)
    inv_doc = _read_json_file(inv_path)
    inv_old = inv_doc.get("entries") if inv_doc.get("schema") == SF_INVENTORY_SCHEMA and isinstance(inv_doc.get("entries"), dict) else {}
    inv_before, last_at = inv_old, inv_doc.get("at")       # for the changes report, whatever happens below
    hdr_old = _read_json_file(hdr_path)
    hdr_old = hdr_old.get("entries") if hdr_old.get("schema") == SF_HEADERS_SCHEMA and isinstance(hdr_old.get("entries"), dict) else {}
    contract = load_contract()
    for w in contract.get("warnings") or []:
        warn(w)
    targets = sf_targets_read()
    status = sf_status_read()
    accepting = bool((status.get("device") or {}).get("acceptNext")) if isinstance(status.get("device"), dict) else False
    projects_before = dict(status.get("projects") or {})
    if accepting:
        # --starfront-accept-device: whatever is there is the telescope now,
        # and nothing the old lists said about another unit is reused
        inv_old, hdr_old = {}, {}
        status["previousProjects"] = status.get("projects") or {}
        status["projects"] = {}
    remembered = sf_device_remembered(status)
    t0 = time.monotonic()
    try:
        if _SF_LIVE_CTX["project"]:
            info("Listing the telescope's files (a minute or two over the tunnel)...")
            sf_live_file_write(stage="listing", force=True)
        listing = sf_signed_in(lambda: sf_list_share(STARFRONT_SHARE))
        if _SF_LIVE_CTX["project"]:
            _SF_LIVE_CTX["listed"] = len(listing.get("files") or {})
            sf_live_file_write(stage="listing", force=True)
        files = listing["files"]
        disk = sf_disk_usage(STARFRONT_SHARE)
        # first the facts: what is there, and what changed since the last
        # scan (1.10.7), said before anything is judged
        changes = sf_telescope_changes(inv_before, files, projects_before, last_at, home=sf_home_index_read())
        sf_say_changes(changes, disk)
        # which telescope is this? Decided before a single file is opened
        seen = sf_device_fingerprint(listing["darkPairs"], disk[0] if disk else None)
        verdict, overlap = sf_device_verdict(remembered, seen, files, inv_old)
        if verdict == "wrong":
            why = sf_device_refusal(remembered, seen, overlap, inv_old,
                                    emptied=sf_same_unit_words(remembered, seen) and not overlap)
            st2 = sf_status_read()
            st2["deviceMismatch"] = {"at": _utc_iso(now_utc), "found": seen, "share": STARFRONT_SHARE,
                                     "changes": sf_changes_record(changes)}
            sf_status_write(st2)
            return {"ok": False, "wrongDevice": True, "reason": why, "changes": changes}
        # fold the listing into the inventory: an entry unchanged in size and
        # mtime keeps its facts; a new or changed one is parsed from its name
        inv, reused, parsed = {}, 0, 0
        for rel, (size, mtime_ns, project, part) in files.items():
            old = inv_old.get(rel) if isinstance(inv_old.get(rel), dict) else None
            if old and old.get("size") == size and old.get("mtimeNs") == mtime_ns:
                inv[rel] = old
                reused += 1
                continue
            parsed += 1
            e = {"size": size, "mtimeNs": mtime_ns, "project": project, "part": part, "kind": sf_file_kind(rel)}
            if e["kind"] == "fit" and part == "subs":
                p = sf_parse_sub_name(os.path.basename(rel))
                e.update({"exp": p["exp"], "filter": p["filter"], "stamp": p["stamp"], "n": p["n"],
                          "night": sf_night_from_stamp(p["stamp"], tz) if p["stamp"] else None})
            inv[rel] = e
        # the header reads: a sub with no exposure in its name (once, cached),
        # and the first sub of every project per night for the sanity fields
        headers, reads = {}, []
        want = set()
        first = {}
        for rel, e in inv.items():
            if e.get("kind") != "fit" or e.get("part") != "subs":
                continue
            if e.get("exp") is None:
                want.add(rel)
            if e.get("night"):
                key = (e["project"], e["night"])
                cand = (e.get("stamp") or "", rel)
                if key not in first or cand < first[key]:
                    first[key] = cand
        want |= {rel for _stamp, rel in first.values()}
        for rel in sorted(want):
            e = inv[rel]
            old = hdr_old.get(rel) if isinstance(hdr_old.get(rel), dict) else None
            if old and old.get("size") == e["size"] and old.get("mtimeNs") == e["mtimeNs"]:
                headers[rel] = old
            else:
                h = sf_read_header(os.path.join(STARFRONT_SHARE, *rel.split("/")))
                facts = sf_header_facts(h)
                headers[rel] = {"size": e["size"], "mtimeNs": e["mtimeNs"], "readAt": _utc_iso(now_utc), **facts}
                reads.append(rel)
            if e.get("exp") is None and _sf_num(headers[rel].get("exptime")):
                e["exp"] = float(headers[rel]["exptime"])
                e["expFrom"] = "header"
            if not e.get("night") and headers[rel].get("dateObs"):
                d = sf_dateobs_dt(headers[rel]["dateObs"])
                if d:
                    e["night"] = sf_night_of(d, tz)
                    e["nightFrom"] = "DATE-OBS"
    except OSError as e:
        error(f"The listing stopped ({e}): the scan is incomplete and the caches were left as they were."
              + (" The link dropped." if sf_is_link_drop(e) else "")
              + (" The share would not let this computer in, even as guest." if sf_is_access_denied(e) else ""))
        return {"ok": False, "incomplete": True, "reason": str(e)}
    # the telescope is the right one (or the first one met): remember it
    if verdict in ("new", "changed"):
        status["device"] = {**seen, "rememberedAt": _utc_iso(now_utc), "share": STARFRONT_SHARE}
        if verdict == "new":
            info(f"Remembering this telescope: {sf_device_words(seen)}")
        else:
            info(f"The telescope's dark library has changed ({sf_device_words(seen)}); it still holds "
                 f"{overlap:,} of the files from the last scan, so it is the same telescope. Remembered.")
    else:
        status["device"] = {**remembered, "seenAt": _utc_iso(now_utc),
                            "totalBytes": remembered.get("totalBytes") or seen.get("totalBytes")}
    status.pop("deviceMismatch", None)
    sf_device_alarm(False, said="The alarm about the Starfront telescope is cleared: this telescope is the one "
                                "the importer knows now." if verdict == "new" else None)
    projects = sf_build_projects(files, inv, headers, contract, targets, tz, tonight, status["projects"],
                                 folders=listing.get("folders"))
    # the ready push: once, when a project first crosses its target; raising
    # the target above the hours clears the mark, so a later crossing tells again
    pushed = []
    for p in projects:
        rec = status["projects"].setdefault(p["name"], {})
        if p["status"] == "ready" and not rec.get("notifiedReadyAt"):
            text = f"{p['name']} ready: {p['hours']:.1f} of {p['targetHours']:g} h on the Starfront Seestar"
            notify_push("Starfront", text)
            notify(text, "Starfront")
            rec["notifiedReadyAt"] = _utc_iso(now_utc)
            pushed.append(p["name"])
        elif p["status"] == "collecting" and rec.get("notifiedReadyAt"):
            rec["notifiedReadyAt"] = None        # (a pulled or pulling project keeps its mark)
        rec.update({"status": p["status"], "hours": p["hours"], "targetHours": p["targetHours"],
                    "at": _utc_iso(now_utc)})
        rec.pop("gone", None)
        p["notifiedReadyAt"] = rec.get("notifiedReadyAt")
    for name in list(status["projects"]):
        if name not in {p["name"] for p in projects} and isinstance(status["projects"][name], dict):
            status["projects"][name]["gone"] = True
    # frames deleted on the telescope before they were home: kept on the
    # project's record, because the changes report is replaced by the next scan (1.11.1)
    for g in (changes.get("gone") or []) + (changes.get("thinner") or []):
        if g.get("home") is False and g.get("lost"):
            rec = status["projects"].setdefault(g["project"], {})
            was = rec.get("notHomeLoss") if isinstance(rec.get("notHomeLoss"), dict) else {}
            rec["notHomeLoss"] = {"lost": int(was.get("lost") or 0) + int(g["lost"]), "at": _utc_iso(now_utc)}
    # the daily scan (the watch runs one a night): a scan that worked after
    # the night's roof close or after sunrise is that night's scan, whoever ran it
    owed = sf_daily_owed(now_utc, tz, status)
    if owed["due"]:
        status["dailyScanNight"] = owed["night"]
        status["dailyScanAt"] = _utc_iso(now_utc)
    # storage: GB per night with data in the last 14 nights, and the forecast
    try:
        today = date.fromisoformat(tonight)
    except (TypeError, ValueError):
        today = date.today()
    window_from = (today - timedelta(days=13)).isoformat()
    night_bytes = {}
    for rel, e in inv.items():
        n = e.get("night")
        if n and n >= window_from:
            night_bytes[n] = night_bytes.get(n, 0) + int(e.get("size") or 0)
    gb_per_night = (sum(night_bytes.values()) / len(night_bytes) / 1e9) if night_bytes else 0.0
    storage = {"usedGb": None, "freeGb": None, "totalGb": None, "gbPerNight": round(gb_per_night, 2),
               "fullInNights": None, "pullNow": False}
    if disk:
        total, used, free = disk
        storage.update({"usedGb": round(used / 1e9, 1), "freeGb": round(free / 1e9, 1), "totalGb": round(total / 1e9, 1)})
        if gb_per_night > 0 and free / 1e9 / gb_per_night < 3650:      # a near-zero rate forecasts nothing
            storage["fullInNights"] = int(free / 1e9 / gb_per_night)
            storage["pullNow"] = storage["fullInNights"] < STARFRONT_FULL_WARN_NIGHTS
    scan = {"schema": SF_SCAN_SCHEMA, "scannedAt": _utc_iso(now_utc), "share": STARFRONT_SHARE,
            "camera": STARFRONT_CAMERA, "site": STARFRONT_SITE, "timezone": STARFRONT_TZ,
            "tonight": tonight, "clock": SF_CLOCK_NOTE, "tunnelUp": True, "paused": paused,
            "storage": storage, "projects": projects, "darklibrary": listing["darklibrary"],
            "skipped": listing["skipped"], "files": len(files), "reused": reused, "parsed": parsed,
            "headerReads": len(reads), "seconds": round(time.monotonic() - t0, 1), "incomplete": False,
            "changes": sf_changes_record(changes)}
    # written only now, after every read succeeded: the caches, the status, the summary
    _write_json_file(inv_path, {"schema": SF_INVENTORY_SCHEMA, "at": scan["scannedAt"], "entries": inv})
    _write_json_file(hdr_path, {"schema": SF_HEADERS_SCHEMA, "at": scan["scannedAt"], "entries": headers})
    sf_status_write(status)
    _write_json_file(sf_state_path(SF_LAST_SCAN_FILE), scan)
    # one line per project, the storage line, and the clock line rollout
    # step 1 judges the stamp by
    for p in projects:
        info(sf_project_line(p))
    if not projects:
        info("No projects under MyWorks yet.")
    if disk:
        full = f"full in about {storage['fullInNights']} nights" if storage["fullInNights"] is not None else "no nightly rate yet"
        info(f"Storage: {storage['usedGb']} GB used, {storage['freeGb']} GB free of {storage['totalGb']} GB; "
             f"{storage['gbPerNight']} GB per night; {full}" + (" (pull now)" if storage["pullNow"] else ""))
    else:
        warn("Storage: free space could not be read on the share.")
    for p in projects:
        c = p.get("clock")
        if c:
            info(f"{p['name']}: stamp {c['stamp']} (as site time = {c['stampAsUtc']}) vs DATE-OBS {c['dateObs']} UTC: "
                 f"{'agree' if c['agree'] else 'differ'} by {c['differenceMinutes']:.0f} min")
    for s in listing["skipped"]:
        warn(f"Skipped: {s}")
    log(f"{len(files)} files listed ({reused} unchanged, {parsed} parsed), {len(reads)} header reads, "
        f"{scan['seconds']} s" + (f"; pushed: {', '.join(pushed)}" if pushed else ""))
    return {"ok": True, "scan": scan, "pushed": pushed, "changes": changes}

def sf_project_line(p):
    """One project's line in the scan's output."""
    notes = p.get("flagNotes") if isinstance(p.get("flagNotes"), dict) else {}
    flags = ", ".join(f + (f" ({notes[f]})" if notes.get(f) else "") for f in p.get("flags") or [])
    tail = f"  flags: {flags}" if flags else ""
    if p.get("status") == "stacks-only":
        n = int(p.get("stacks") or 0) + int(p.get("panels") or 0)
        return f"{p['name']}: stacks only ({n} stack{'' if n == 1 else 's'}, {p['gb']} GB)" + tail
    if p.get("status") == "pulled-awaiting-clear":
        eta = "pulled, waiting for the clear"
    elif p.get("status") == "pulling":
        eta = "being pulled now"
    elif p.get("eta"):
        eta = f"ready in about {p['eta']['nights']} night{'s' if p['eta']['nights'] != 1 else ''}"
    else:
        eta = "ready" if p.get("status") == "ready" else "no data in the last 14 nights"
    home = p.get("pulled") if isinstance(p.get("pulled"), dict) else None
    return (f"{p['name']}: {p['hours']:.1f} of {p['targetHours']:g} h ({p['percent']:.0f}%), "
            f"{p['subs']} subs, {len(p['nights'])} night{'s' if len(p['nights']) != 1 else ''}, "
            f"{p['gb']} GB; {eta} [{p['status']}]"
            + (f"  home: {home.get('files', 0)} files, {float(home.get('hours') or 0):.1f} h" if home else "") + tail)

def sf_newest_activity(share):
    """When the Seestar last wrote a sub, from the *_sub folders' own
    modification times (one scandir of MyWorks: a folder's mtime moves when
    a file is added to it). An aware UTC time, or None with no sub folder."""
    newest = 0
    for name, is_dir, _size, mtime_ns, link in _sf_scandir(os.path.join(share, "MyWorks")):
        if link or not is_dir:
            continue
        if sf_project_folder(name)[1] == "subs":
            newest = max(newest, mtime_ns)
    return datetime.fromtimestamp(newest / 1e9, timezone.utc) if newest else None

def sf_daily_owed(now_utc, tz, status):
    """The daily scan (Brett, 16 Nov 2026: once a day, not every two hours):
    which site night's scan is in question now, and is it due? In daytime
    at the site the night is the one that ended this morning, and its scan
    is due from sunrise until the sun sets again (then that night is given
    up). At night it is the night under way, and its scan is due only once
    the roof has been read closed twice in a row after being read open that
    night (the watch keeps that count in the status file's `daily`).
    {"night", "due", "why", "done"}: `due` is never true for a night whose
    scan is already done."""
    done = status.get("dailyScanNight") if isinstance(status.get("dailyScanNight"), str) else ""
    if sf_sun_altitude(STARFRONT_LAT, STARFRONT_LON, now_utc) > 0:
        night = (now_utc.astimezone(tz).date() - timedelta(days=1)).isoformat()
        return {"night": night, "due": done < night, "why": "the sun is up at the site", "done": done >= night}
    night = sf_night_of(now_utc, tz)
    d = status.get("daily") if isinstance(status.get("daily"), dict) else {}
    closed = d.get("night") == night and bool(d.get("sawOpen")) and int(d.get("closedRun") or 0) >= 2
    return {"night": night, "due": closed and done < night,
            "why": "the roof has been closed on two readings in a row", "done": done >= night}

def sf_daily_scan(owed, now_utc, st):
    """Run the night's one scan from the watch, or say why it waits: a try
    less than an hour ago, or a pull that is running. A scan that fails is
    not marked done, so a later watch run tries again (at most once an
    hour, until the next evening at the site). Returns {"ran", ...}."""
    night = owed["night"]
    words = _day_words(night)
    last = _parse_utc(st.get("dailyScanLastTry")) if st.get("dailyScanTryNight") == night else None
    if last is not None and timedelta(0) <= (now_utc - last) < timedelta(hours=1):
        mins = int((now_utc - last).total_seconds() // 60)
        info(f"The daily scan for the night of {words} is still owed. The last try was {mins} min ago, "
             f"so this run waits (one try an hour).")
        return {"ran": False, "waiting": "hour", "night": night}
    if sf_pull_running(st):
        info("A pull from the telescope is running, so the daily scan waits for the next watch run.")
        return {"ran": False, "waiting": "pull", "night": night}
    info(f"Daily scan for the night of {words}: {owed['why']}.")
    st["dailyScanLastTry"] = _utc_iso(now_utc)
    st["dailyScanTryNight"] = night
    sf_status_write(st)
    r = run_starfront_scan(now=now_utc)
    if r.get("ok"):
        st2 = sf_status_read()
        if (st2.get("dailyScanNight") or "") < night:       # (the scan marks it itself; belt and braces)
            st2["dailyScanNight"], st2["dailyScanAt"] = night, _utc_iso(now_utc)
            sf_status_write(st2)
        success(f"Daily scan done for the night of {words}.")
        return {"ran": True, "ok": True, "night": night}
    warn(f"The daily scan for the night of {words} did not finish ({r.get('reason') or 'see above'}). "
         f"The watch tries again in about an hour, until the next evening at the site.")
    return {"ran": True, "ok": False, "night": night, "reason": r.get("reason")}

def run_starfront_watch(now=None):
    """--starfront-watch, the 20-minute task, and the one thing that decides
    when the scan runs. In daytime at the site it exits at once (no tunnel,
    nothing read), unless the scan for the night just ended is still owed:
    then it runs that scan, once, and goes back to exiting at once. At night
    it appends the roof reading and, with the roof open, the sky
    astronomically dark and no new sub for STARFRONT_SILENT_MINUTES, pushes
    'B15 open but no new subs since 02:10' once per night, so Brett can
    power-cycle the Seestar; and once the roof has been read closed twice in
    a row after being open that night, it runs the night's scan then."""
    tz = sf_require_zone("--starfront-watch")
    now_utc = now or _sf_now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    alt = sf_sun_altitude(STARFRONT_LAT, STARFRONT_LON, now_utc)
    if alt > 0:
        st = sf_status_read()
        owed = sf_daily_owed(now_utc, tz, st)
        if not owed["due"]:
            info(f"Daytime at the site (the sun is {alt:.0f} degrees up): nothing to do.")
            return {"ok": True, "daytime": True}
        ok, why = _starfront_share_ok(STARFRONT_SHARE)
        if not ok:
            error(why)
            return {"ok": False, "daytime": True, "reason": why}
        daily = sf_daily_scan(owed, now_utc, st)
        return {"ok": not daily.get("ran") or bool(daily.get("ok")), "daytime": True, "dailyScan": daily}
    ok, why = _starfront_share_ok(STARFRONT_SHARE)
    if not ok:
        error(why)
        return {"ok": False, "reason": why}
    tun = ensure_tunnel()
    if not tun["up"]:
        error(f"The Starfront tunnel is down, so the roof was not read: {tun['reason']}")
        return {"ok": False, "reason": tun["reason"]}
    roof = read_roof(now=now_utc)
    dark = alt < SF_DARK_DEGREES
    night = sf_night_of(now_utc, tz)
    try:
        newest = sf_signed_in(lambda: sf_newest_activity(STARFRONT_SHARE))
    except OSError as e:
        error(f"The share could not be listed: {e}")
        return {"ok": False, "reason": str(e), "roof": roof}
    silent_min = ((now_utc - newest).total_seconds() / 60.0) if newest else None
    silent = dark and roof["state"] == "open" and (newest is None or silent_min >= STARFRONT_SILENT_MINUTES)
    st = sf_status_read()
    pushed = False
    if silent and st.get("silentAlertedNight") != night:
        since = newest.astimezone(tz).strftime("%H:%M") if newest else "the start of the night"
        text = f"B15 open but no new subs since {since}"
        notify_push("Starfront", text)
        notify(text, "Starfront")
        st["silentAlertedNight"] = night
        pushed = True
    st["lastWatch"] = {"at": _utc_iso(now_utc), "roof": roof["state"], "dark": dark,
                       "newestSub": _utc_iso(newest) if newest else None, "silent": silent}
    # the night's roof, for the daily scan: open seen, then closed twice in a row
    d = st.get("daily") if isinstance(st.get("daily"), dict) and st["daily"].get("night") == night \
        else {"night": night, "sawOpen": False, "closedRun": 0}
    if roof["state"] == "open":
        d["sawOpen"], d["closedRun"] = True, 0
    elif roof["state"] == "closed":
        d["closedRun"] = int(d.get("closedRun") or 0) + 1
    else:
        d["closedRun"] = 0
    st["daily"] = d
    sf_status_write(st)
    info(f"Roof {roof['state']}; {'dark' if dark else 'twilight'} (sun {alt:.0f} degrees); newest sub "
         + (newest.astimezone(tz).strftime("%H:%M") if newest else "none") + (" (silent, pushed)" if pushed else ""))
    out = {"ok": True, "daytime": False, "roof": roof, "dark": dark, "silent": silent, "pushed": pushed}
    owed = sf_daily_owed(now_utc, tz, st)
    if owed["due"]:
        out["dailyScan"] = sf_daily_scan(owed, now_utc, st)
        if out["dailyScan"].get("ran") and not out["dailyScan"].get("ok"):
            out["ok"] = False
    return out

# ── the pull (Phase 2) ───────────────────────────────────────────────────────
# --starfront-pull PROJECT brings one project's FITS home: subs, the mosaic's
# panel stacks and the Seestar's own stacks, never a JPG or a thumbnail. It
# reads the telescope and writes this computer only. A file counts as home
# when the engine's verified copy finished, a second read of the local copy
# gave the same hash, and its ledger row is saved. A second read of the
# SOURCE (the telescope's file, unbuffered) is the proof the clear will ask
# for in Phase 3; it doubles the traffic, so it is a step of its own that
# --rehash-only can run another day.

_SF_HOOK_COUNT = {}                           # test hooks: how often each file was tried

def _sf_test_hook(var, job):
    """Test mode only. ASTRO_TEST_SF_DROP / ASTRO_TEST_SF_STALL name a part
    of a file name, optionally with ':N' for 'the first N tries only': is
    this try of this file one of them? Never true outside a test."""
    spec = os.environ.get(var) if TEST_ROOT else None
    if not spec:
        return False
    word, _, n = spec.partition(":")
    if not word or word not in job["filename"]:
        return False
    key = (var, job["rel"])
    _SF_HOOK_COUNT[key] = _SF_HOOK_COUNT.get(key, 0) + 1
    return (not n.strip().isdigit()) or _SF_HOOK_COUNT[key] <= int(n)

def _sf_test_damage(path):
    """Test mode only (ASTRO_TEST_SF_CORRUPT_LOCAL names a part of a file
    name): change one byte of the local copy after the engine's own check,
    as a disk that wrote it badly would, so the second read has something
    to catch. Never outside a test, never on a share."""
    word = os.environ.get("ASTRO_TEST_SF_CORRUPT_LOCAL") if TEST_ROOT else None
    if not word or word not in os.path.basename(path):
        return
    with open(sf_guard_write(path), "r+b") as f:
        b = f.read(1)
        f.seek(0)
        f.write(bytes([(b[0] + 1) % 256]) if b else b"x")

def sf_parse_when(text, tz, now_utc):
    """A time from a roof file as an aware UTC time, or None: ISO with a zone
    or a Z, seconds or milliseconds since 1970, or ISO without a zone. That
    last one could be UTC or the site's clock; the later of the two that is
    not in the future is taken, which gives the shorter 'closed for'."""
    s = str(text or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{10}(\.\d+)?", s) or re.fullmatch(r"\d{13}", s):
        try:
            v = float(s) / (1000.0 if len(s.split(".")[0]) == 13 else 1.0)
            return datetime.fromtimestamp(v, timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    d = None
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})[ ,T]+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?", s)
    m2 = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])", s)
    if m or m2:
        # month first, as the site writes a date; AM / PM when it is there
        g = (m or m2).groups()
        mo, dy, yr = (g[0], g[1], g[2]) if m else (g[1], g[2], g[0])
        hh, ampm = int(g[3]), (g[6] or "").lower()
        if ampm:
            if not 1 <= hh <= 12:
                return None
            hh = (hh % 12) + (12 if ampm == "pm" else 0)
        try:
            d = datetime(int(yr), int(mo), int(dy), hh, int(g[4]), int(g[5] or 0))
        except ValueError:
            return None
    else:
        try:
            d = datetime.fromisoformat(re.sub(r"\s+(?=[+-]\d{2}:?\d{2}$)", "", s).replace("Z", "+00:00").replace(" ", "T", 1))
        except ValueError:
            return None
    if d.tzinfo is not None:
        return d.astimezone(timezone.utc)
    cands = [d.replace(tzinfo=timezone.utc), d.replace(tzinfo=tz).astimezone(timezone.utc)]
    cands = [c for c in cands if c <= now_utc + timedelta(minutes=2)]
    return max(cands) if cands else None

def sf_roof_closed_hours(roof, now_utc, tz, rows=None):
    """How long the roof is known to have been closed, in hours; None when
    this reading does not say closed. From the roof log: the first of the
    unbroken run of 'closed' readings that ends with this one. The roof
    file's own time is used instead when it stays the same from one closed
    reading to the next (then it is the time of the change), or when this is
    the first closed reading (the only evidence there is); a file time that
    moves while the roof stays closed is only when the file was refreshed,
    and the readings decide."""
    if roof.get("state") != "closed":
        return None
    rows = sf_roof_log() if rows is None else rows
    run = []
    for r in reversed(rows):
        if r.get("state") != "closed":
            break
        run.append(r)
    run.reverse()
    start = (_parse_utc(run[0].get("at")) if run else None) or now_utc

    def own_time(r):
        # the time written in the file, else when the file itself was last written
        return sf_parse_roof(r.get("raw") or "")[1] or r.get("fileTime") or None
    own = own_time(roof)
    t_file = sf_parse_when(own, tz, now_utc) if own else None
    if t_file is not None:
        prev_own = own_time(run[-2]) if len(run) >= 2 else None
        if len(run) < 2 or prev_own == own:
            start = t_file
    return max(0.0, (now_utc - min(start, now_utc)).total_seconds() / 3600.0)

SF_LOCAL_FREE_MARGIN = 5 * 1024 ** 3          # a pull leaves this much free on this computer's disk

def sf_local_free(path):
    """Free bytes on the disk a local folder is (or will be) on, or None
    when it can't be told: asked of the nearest folder that exists."""
    p = os.path.abspath(path)
    for _ in range(64):
        if os.path.isdir(p):
            try:
                return int(shutil.disk_usage(p).free)
            except OSError:
                return None
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent
    return None

def _sf_pull_refused(why, refused_for=None):
    """refused_for: "roof" when only the roof stood in the way (the panel then
    offers the one-day override beside the reason)."""
    error(f"Pull refused: {why}")
    r = {"ok": False, "refused": True, "reason": why}
    if refused_for:
        r["refusedFor"] = refused_for
    return r

def sf_recent_frame(files, now_utc, hours=None):
    """The roof file is one witness that the telescope is idle; the
    telescope's own files are a second, and the only one at night (1.10.6:
    a pull may run at any hour). When the newest file on the share was
    saved less than STARFRONT_QUIET_HOURS ago, the telescope is
    working or has only just stopped, whatever the roof file says: the
    words of the refusal, else None. A file dated more than ten minutes
    after now is not a fresh frame (a clock that is off, or a test's own
    files) and decides nothing."""
    need = STARFRONT_QUIET_HOURS if hours is None else hours
    t_now = now_utc.timestamp()
    # (a file dated well ahead of now must not hide a frame that really is fresh)
    newest = max((row[1] for row in files.values() if row[1] and t_now - row[1] / 1e9 >= -600), default=None)
    if not newest or need <= 0:
        return None
    age = t_now - newest / 1e9
    if age < need * 3600:
        mins = max(0, int(age // 60))
        return (f"the telescope saved a frame {mins} minute{'' if mins == 1 else 's'} ago, so it is working or has "
                f"only just stopped. A pull waits until it has been quiet for {need} hour{'' if need == 1 else 's'}.")
    return None

# ── "ignore the roof today" (1.10.8) ────────────────────────────────────────
# Brett, 26 Nov 2026: the roof file still read open after dawn in Texas, the
# telescope had stopped, and he wanted to pull before leaving the house. The
# way round that day was a pretend roof file; this is the switch in its
# place. --starfront-ignore-roof lets pulls go ahead whatever the roof file
# says until midnight on this computer, then it ends by itself; "off" ends
# it at once. The telescope's own files still decide: a frame saved within
# STARFRONT_ROOF_CLOSED_HOURS still refuses a pull (sf_recent_frame). It is
# said at the start of every pull and kept in the pull's statistics. Scans
# and the watch's roof alerts never look at it.
SF_ROOF_OVERRIDE_FILE = "starfront-roof-override.json"

def sf_roof_override(now_utc=None):
    """{"until", "setAt"} while the switch is on, else None."""
    d = _read_json_file(sf_state_path(SF_ROOF_OVERRIDE_FILE))
    until = _parse_utc(d.get("until")) if isinstance(d, dict) and d.get("until") else None
    if until is None:
        return None
    now = now_utc or _sf_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return {"until": d["until"], "setAt": d.get("setAt")} if now < until else None

def sf_roof_override_words(ov):
    """'until 23:59 tonight (this computer's time)'."""
    until = _parse_utc(ov.get("until")) if isinstance(ov, dict) else None
    if until is None:
        return "for now"
    return f"until {until.astimezone().strftime('%H:%M')} tonight (this computer's time)"

def run_starfront_ignore_roof(what="today", now=None):
    """--starfront-ignore-roof [today|off]."""
    now_utc = now or _sf_now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    path = sf_state_path(SF_ROOF_OVERRIDE_FILE)
    if str(what or "today").lower() == "off":
        was = sf_roof_override(now_utc)
        _write_json_file(path, {"until": None, "offAt": _utc_iso(now_utc)})
        info("The roof check is on again: a pull waits for the roof to be closed."
             if was else "The roof check was already on: a pull waits for the roof to be closed.")
        return True
    local = now_utc.astimezone()
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    until = midnight.astimezone(timezone.utc)
    _write_json_file(path, {"until": _utc_iso(until), "setAt": _utc_iso(now_utc), "machine": socket.gethostname()})
    ov = sf_roof_override(now_utc)
    warn(f"The roof check is OFF for pulls {sf_roof_override_words(ov)}: a pull goes ahead whatever the B"
         f"{STARFRONT_BUILDING} roof file says, and a roof that opens during a pull does not stop it. The "
         f"telescope's own files still decide: a frame saved in the last {STARFRONT_QUIET_HOURS:g} "
         f"hour{'' if STARFRONT_QUIET_HOURS == 1 else 's'} still refuses a pull. It ends by itself at "
         f"midnight; --starfront-ignore-roof off ends it now.")
    return True

def sf_source_check_later():
    """Is the second read of the source left out of this run's pulls, and why
    (the words for it), or None when it runs as part of the pull."""
    if _SF_CHECK_LATER_RUN:
        return "--source-check-later"
    if STARFRONT_SOURCE_CHECK == "later":
        return "STARFRONT_SOURCE_CHECK is later"
    return None

def sf_pull_guards(now_utc, tz):
    """The pull's guards that need neither the lock nor the listing, each
    re-checked at the start of every pull and each refusing with one plain
    sentence: the pause flag, a telescope the importer has met, daytime at
    the site, the tunnel, the roof closed for STARFRONT_ROOF_CLOSED_HOURS
    and readable. Returns (None, facts) when all pass, else (why, facts)."""
    status = sf_status_read()
    if sf_flag(SF_PAUSE_FLAG):
        return ("the starfront-pause flag is set (a ticket or night work is open at Starfront). Remove the "
                "flag file when that is over, then pull."), {}
    remembered = sf_device_remembered(status)
    if remembered is None:
        return ("the importer has not met the telescope yet. Run a scan first (--starfront-scan), "
                "then pull."), {}
    alt = sf_sun_altitude(STARFRONT_LAT, STARFRONT_LON, now_utc)
    if alt <= 0 and STARFRONT_DAYTIME_ONLY:
        return (f"it is night at the site (the sun is {abs(alt):.0f} degrees below the horizon). A pull runs "
                f"only in Texas daytime, so the telescope is left alone while it works."), {}
    tun = ensure_tunnel()
    if not tun["up"]:
        return f"the tunnel to Starfront is down: {tun['reason']}.", {}
    if not STARFRONT_WAIT_FOR_ROOF:
        # just run (1.11.5): the roof is read for the page's record and said, never obeyed
        state = None
        try:
            state = read_roof(now=now_utc).get("state")
        except Exception as e:
            debug(f"the roof was not read: {e}")
        if state == "open":
            info(f"The B{STARFRONT_BUILDING} roof is open, so the telescope may be working: this pull may be slow. "
                 f"Nothing on the telescope is changed.")
        return None, {"status": status, "remembered": remembered, "roofClosedHours": None, "sunAltitude": alt,
                      "roofState": state, "justRun": True}
    ov = sf_roof_override(now_utc)
    if ov:
        warn(f"The roof check is off {sf_roof_override_words(ov)} (--starfront-ignore-roof): this pull does "
             f"not wait for the roof.")
        return None, {"status": status, "remembered": remembered, "roofClosedHours": None, "sunAltitude": alt,
                      "roofOverride": ov["until"]}
    roof = read_roof(now=now_utc)
    need = STARFRONT_ROOF_CLOSED_HOURS
    if roof["state"] == "open":
        return ("the B15 roof is open. A pull waits until the roof "
                + (f"has been closed for {need} hour{'' if need == 1 else 's'}." if need > 0 else "is closed.")), \
               {"refusedFor": "roof"}
    if roof["state"] != "closed":
        return (f"the roof could not be read ({roof.get('why') or 'its file says neither open nor closed'}), "
                f"and a pull needs to know the roof is closed."), {"refusedFor": "roof"}
    hours = sf_roof_closed_hours(roof, now_utc, tz)
    if need > 0 and (hours is None or hours < need):
        return (f"the B15 roof has been closed for {hours or 0:.1f} h as far as the importer has seen, and a "
                f"pull waits for {need} hour{'' if need == 1 else 's'}. Try again later."), {"refusedFor": "roof"}
    return None, {"status": status, "remembered": remembered, "roofClosedHours": hours, "sunAltitude": alt}

def sf_local_days(project_dir, label, tz):
    """The Day folders already in a project's folder on this computer:
    ({night: Day number}, the highest number). One listing of the project
    folder and one of each Day folder; a night is told from a file's stamp."""
    nights, top = {}, 0
    try:
        entries = _sf_scandir(project_dir)
    except OSError:
        return nights, top
    for name, is_dir, _size, _m, _link in entries:
        m = re.match(r"^" + re.escape(label) + r" Day (\d+)$", name)
        if not m or not is_dir:
            continue
        n = int(m.group(1))
        top = max(top, n)
        try:
            inside = _sf_scandir(os.path.join(project_dir, name))
        except OSError:
            continue
        for fname, f_is_dir, _s, _mt, _l in inside:
            if f_is_dir or not _SF_FIT_RE.search(fname):
                continue
            stamp = sf_parse_sub_name(fname)["stamp"]
            night = (sf_night_from_stamp(stamp, tz) if stamp else None) or ""
            nights.setdefault(night, n)
    return nights, top

def sf_row_home(e, size, mtime_ns):
    """Does this ledger row prove a verified copy of the telescope's file as
    it is now (the Starfront camera, the same size, the same modification
    time to the nanosecond)? "changed" when the row is this camera's and
    verified but the telescope's file is not the one it was made from."""
    if not isinstance(e, dict) or e.get("camera") != STARFRONT_CAMERA or e.get("device") != "seestar":
        return "no"
    if not e.get("verifiedAtImport") or not e.get("sha256"):
        return "no"
    if e.get("size") == size and e.get("cameraMtimeNs") == mtime_ns:
        return "yes"
    return "changed"

def sf_pull_plan(state, project, rows, inv, tz, dest_root, folders):
    """What a pull of `project` would do, from one listing (`rows`: the
    project's (relpath, size, mtimeNs, part) entries) and the ledger: every
    .fit with where it goes, and whether it is already home. Nothing is
    written. Returns the plan dict; "todo" is the list to copy."""
    display = seestar_display(state, project, ask=False, dry_run=True)
    project_dir = os.path.join(dest_root, display)
    sub_label = project + "_sub"
    items, problems = [], []
    # a stack's JPG (the picture of the night's stack, beside its .fit in the
    # project folder) comes home with it, as the home Seestar import brings
    # it (Brett, 26 Nov 2026: "I don't care about the JPGs, only the FITs, but
    # I do care about the JPG of the stacked image from the night"); never a
    # sub's JPG, a thumbnail or anything else
    stack_stems = {rel.rsplit(".", 1)[0] for rel, _s, _m, part in rows
                   if part == "stacks" and sf_file_kind(rel) == "fit"}
    for rel, size, mtime_ns, part in sorted(rows):
        fkind = sf_file_kind(rel)
        if fkind == "jpg" and part == "stacks" and rel.rsplit(".", 1)[0] in stack_stems:
            kind = "stack-jpg"
        elif fkind != "fit":
            continue
        else:
            kind = {"subs": "sub", "panels": "panel", "stacks": "stack"}[part]
        name = rel.rsplit("/", 1)[-1]
        facts = sf_parse_sub_name(name)
        cached = inv.get(rel) if isinstance(inv.get(rel), dict) and inv[rel].get("size") == size \
            and inv[rel].get("mtimeNs") == mtime_ns else {}
        stamp = facts["stamp"] or cached.get("stamp")
        night = (sf_night_from_stamp(stamp, tz) if stamp else None) or cached.get("night") or None
        exp = facts["exp"] if facts["exp"] is not None else _sf_num(cached.get("exp"))
        e = state.file_entry(rel, STARFRONT_CAMERA) if state.ledger else None
        home = sf_row_home(e, size, mtime_ns)
        items.append({"rel": rel, "path": os.path.join(STARFRONT_SHARE, *rel.split("/")), "filename": name,
                      "size": size, "mtimeNs": mtime_ns, "mtime": mtime_ns / 1e9, "part": part, "kind": kind,
                      "night": night, "exp": exp if kind == "sub" else None,
                      "filter": facts["filter"] or cached.get("filter"), "home": home, "drops": 0,
                      "relpath": rel})
    # a sub or a panel whose file changed on the telescope after it was pulled
    # is never copied over the copy that is home: it is said, and left
    todo = []
    for it in items:
        if it["home"] == "yes":
            continue
        if it["home"] == "changed" and it["kind"] not in ("stack", "stack-jpg"):
            problems.append((it["rel"], "changed on the telescope since it was pulled; the copy that is home "
                                        "was left as it is"))
            continue
        todo.append(it)
    # Day folders by the site's night, continuing what the ledger and the
    # folders on this computer already number
    known, top = sf_local_days(project_dir, sub_label, tz)
    top = max(top, state.max_day_number(project, device="seestar", camera=STARFRONT_CAMERA) if state.ledger else 0)
    if state.ledger:
        for e in state.ledger["files"].values():
            if e.get("camera") == STARFRONT_CAMERA and e.get("target") == project and e.get("sourceType") == "sub" \
                    and isinstance(e.get("dayNumber"), int):
                known[e.get("night") or ""] = e["dayNumber"]
    days = {}
    for night in sorted({it["night"] or "" for it in todo if it["kind"] == "sub"}):
        if night in known:
            days[night] = known[night]
        else:
            top += 1
            days[night] = top
    for it in todo:
        if it["kind"] == "sub":
            it["day"] = days[it["night"] or ""]
            it["destDir"] = os.path.join(project_dir, f"{sub_label} Day {it['day']}")
            it["target"] = project
        elif it["kind"] == "panel":
            it["day"], it["destDir"] = None, os.path.join(project_dir, "panels")
            it["target"] = project.split("_mosaic")[0]
        else:
            it["day"], it["destDir"], it["target"] = None, project_dir, project
        it["dst"] = os.path.join(it["destDir"], it["filename"])
    return {"project": project, "display": display, "projectDir": project_dir, "subLabel": sub_label,
            "items": items, "todo": todo, "days": days, "problems": problems,
            "signature": sf_fit_signature(rows),
            "stacksOnly": not any(i["kind"] == "sub" for i in items) and "subs" not in (folders.get(project) or ())}

def _sf_worker(job, ctx, work, out_q):
    try:
        res = ("ok", work(job, ctx))
    except BaseException as e:               # every failure goes back to the one thread that decides
        res = ("error", e)
    out_q.put((ctx, res))

def sf_run_jobs(jobs, work, workers, on_ok, on_problem, doing="copying", watch_stall=True, tick=None):
    """Run work(job, ctx) for every job on at most `workers` threads. The
    calling thread alone hears the answers and calls on_ok(job, result) or
    on_problem(job, exception): it is the ONE thread that touches the ledger.
    A dropped link (one of the Windows network errors, or a copy that moves
    no bytes for STARFRONT_STALL_SECONDS) brings ensure_tunnel() and another
    try of that file after 5, 15 and 45 seconds; a fourth drop of one file
    stops the run: no new file is started, the ones in flight finish or
    fail by themselves, and what finished is kept. `tick(drops)` is called
    on this thread a few times a second (the statistics line); when it
    answers with words, they are why the run stops, in the same clean way
    (night has fallen at the site, the roof has opened: 1.10.5). Returns
    {"done", "stopped" (why, or None), "maxActive", "drops"}."""
    scale = _sf_scale()
    stall_s = STARFRONT_STALL_SECONDS * scale
    waits = [w * scale for w in SF_RETRY_WAITS]
    pending, delayed, active, zombies = deque(jobs), [], {}, []
    out_q = queue.Queue()
    st = {"stopped": None, "done": 0, "max": 0, "drops": 0, "ensured": 0.0, "n": 0}

    def drop(job, exc, thread=None):
        st["drops"] += 1
        job["drops"] = job.get("drops", 0) + 1
        if st["stopped"]:
            return
        if job["drops"] > len(waits):
            st["stopped"] = (f"the link to the telescope dropped {job['drops']} times while {doing} "
                             f"{job['filename']} ({exc})")
            return
        wait_s = SF_RETRY_WAITS[job["drops"] - 1]
        warn(f"The link dropped while {doing} {job['filename']} ({exc.__class__.__name__}: "
             f"{str(exc)[:100]}). Trying it again in {wait_s} s (try {job['drops'] + 1} of {len(waits) + 1}).")
        if time.monotonic() - st["ensured"] >= 1.0 * scale or not st["ensured"]:
            tun = ensure_tunnel(timeout=60 * scale, poll=5 * scale)
            st["ensured"] = time.monotonic()
            if not tun["up"]:
                warn(f"The tunnel is not answering: {tun['reason']}")
        job["zombie"] = thread
        delayed.append([time.monotonic() + waits[job["drops"] - 1], job])

    while pending or delayed or active:
        now = time.monotonic()
        if st["stopped"] is None:
            for d in sorted(delayed, key=lambda x: x[0]):
                if d[0] > now:
                    break
                z = d[1].get("zombie")
                if z is not None and z.is_alive():
                    # the try that stalled still holds its .partial: wait for it
                    # to let go; a copy stuck for good ends the run
                    if now - d[0] > max(3 * stall_s, 1.0):
                        st["stopped"] = (f"a copy of {d[1]['filename']} stopped moving and never came back")
                    continue
                delayed.remove(d)
                pending.appendleft(d[1])
        if st["stopped"] is None:
            while pending and len(active) < workers:
                job = pending.popleft()
                st["n"] += 1
                ctx = {"job": job, "last": time.monotonic(), "cancel": False, "id": st["n"]}
                t = threading.Thread(target=_sf_worker, args=(job, ctx, work, out_q), daemon=True,
                                     name=f"starfront-{st['n']}")
                ctx["thread"] = t
                active[ctx["id"]] = ctx
                t.start()
            st["max"] = max(st["max"], len(active))
        elif not active:
            break
        try:
            ctx, (kind, val) = out_q.get(timeout=min(0.25, max(0.01, stall_s / 4.0)))
        except queue.Empty:
            ctx = None
        if ctx is not None and ctx["id"] in active:      # (a late answer from a try already given up on is ignored)
            del active[ctx["id"]]
            job = ctx["job"]
            if kind == "ok":
                st["done"] += 1
                on_ok(job, val)
            elif isinstance(val, Exception) and sf_is_link_drop(val):
                drop(job, val)
            elif isinstance(val, Exception):
                on_problem(job, val)
            else:
                raise val                                    # Ctrl+C or an exit: not ours to swallow
        if tick is not None:
            why_stop = tick(st["drops"])
            if why_stop and st["stopped"] is None:
                st["stopped"] = str(why_stop)
        if watch_stall:
            for cid, c in list(active.items()):
                if time.monotonic() - c["last"] >= stall_s:
                    c["cancel"] = True                       # its next block raises, and it clears its own .partial
                    del active[cid]
                    zombies.append(c)
                    drop(c["job"], StarfrontStall(errno.ETIMEDOUT, f"no bytes for {STARFRONT_STALL_SECONDS} s"),
                         thread=c.get("thread"))
    # tries that stalled get a moment to notice and clear their own .partial
    deadline = time.monotonic() + min(30.0, max(1.0, stall_s))
    for c in zombies:
        t = c.get("thread")
        if t is not None and t.is_alive():
            t.join(max(0.0, deadline - time.monotonic()))
            if t.is_alive():
                warn(f"A copy of {c['job']['filename']} is still stuck. If a file ending .partial is left "
                     f"beside it, it is not a frame; the next pull writes over it.")
    return {"done": st["done"], "stopped": st["stopped"], "maxActive": st["max"], "drops": st["drops"]}

def _sf_copy_work(job, ctx):
    """One file, on a worker thread: the engine's verified copy, then the
    second read of the local copy (unbuffered on Windows, so it comes from
    the disk and not from memory). Touches no ledger."""
    stall = _sf_test_hook("ASTRO_TEST_SF_STALL", job)        # (a test: this try moves no bytes)

    def progress(_n):
        if stall:
            while not ctx["cancel"]:
                time.sleep(0.01)
        else:
            ctx["last"] = time.monotonic()
            sf_stats_moved(_SF_STAGE["stats"], _n)
        if ctx["cancel"]:
            raise StarfrontStall(errno.ETIMEDOUT, "the copy stopped moving and was given up", job["path"])
    if _sf_test_hook("ASTRO_TEST_SF_DROP", job):
        e = OSError(errno.ENETRESET, "test: the specified network name is no longer available", job["path"])
        e.winerror = 64
        raise e
    with _SF_ACTIVE_LOCK:
        _SF_ACTIVE["now"] += 1
        _SF_ACTIVE["max"] = max(_SF_ACTIVE["max"], _SF_ACTIVE["now"])
    try:
        if TEST_ROOT and os.environ.get("ASTRO_TEST_SF_SLOW_MS"):
            time.sleep(float(os.environ["ASTRO_TEST_SF_SLOW_MS"]) / 1000.0)    # a test: copies overlap
            ctx["last"] = time.monotonic()
        sha, size = _sf_local_copy(job["path"], job["dst"], progress=progress)
        ctx["last"] = time.monotonic()
        _sf_test_damage(job["dst"])
        sha2, size2, read = hash_file_unbuffered(job["dst"])
        ctx["last"] = time.monotonic()
    finally:
        with _SF_ACTIVE_LOCK:
            _SF_ACTIVE["now"] -= 1
    return {"sha": sha, "size": size, "localSha": sha2, "localSize": size2, "localRead": read}

_SF_ACTIVE = {"now": 0, "max": 0}             # copies in flight right now, and the most at once
_SF_ACTIVE_LOCK = threading.Lock()

# ── the pull's statistics (1.10.4) ───────────────────────────────────────────
# Brett, 16 Nov 2026: "when we do actually pull anything down, I need to see
# statistics of the file copy". While a pull copies (and while it reads the
# source again) one line a minute says how far it is and how fast; at the end
# a block says what was copied, how fast, what was checked and what went
# wrong; the same numbers are kept in starfront-pulls.jsonl and in the
# status file. Sizes are in the scan's units (1 GB = 1,000,000,000 bytes),
# so a project reads the same in the scan, the dry run and the statistics.

SF_STATS_EVERY = 60.0                         # seconds between two progress lines
_SF_STATS_LOCK = threading.Lock()
_SF_STAGE = {"stats": None}                   # the stage whose bytes the worker threads are counting, or None

def sf_size(n):
    """A size in the scan's units: '17.24 GB', '15.8 MB', '37 KB'."""
    n = float(n or 0)
    if n >= 1e9:
        return f"{n / 1e9:.2f} GB"
    if n >= 1e6:
        return f"{n / 1e6:.1f} MB"
    return f"{n / 1e3:.0f} KB"

def sf_duration(seconds):
    """'42 s', '12 min', '1 h 27 min'."""
    s = max(0.0, float(seconds or 0))
    if s < 90:
        return f"{s:.0f} s"
    m = int(round(s / 60.0))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"

def sf_speed(bytes_per_second):
    """'3.3 MB/s' (two decimals under 1 MB/s)."""
    v = max(0.0, float(bytes_per_second or 0)) / 1e6
    return f"{v:.2f} MB/s" if v < 1 else f"{v:.1f} MB/s"

def sf_stats_every():
    """Seconds between progress lines (a test may shorten it)."""
    if TEST_ROOT and os.environ.get("ASTRO_TEST_SF_STATS_EVERY"):
        try:
            return max(0.0, float(os.environ["ASTRO_TEST_SF_STATS_EVERY"]))
        except ValueError:
            pass
    return SF_STATS_EVERY

SF_PULL_SUN_EVERY = 60.0                      # while a pull runs: is it still day at the site? (seconds)
SF_PULL_ROOF_EVERY = 1200.0                   # ...and is the roof still closed? (the watch's own 20 minutes)

def sf_pull_watcher(now_utc):
    """What a running pull asks, a few times a second, and what is really
    looked at every 20 minutes (the roof file, read as the watch reads it)
    and, only with STARFRONT_DAYTIME_ONLY, once a minute (the sun, worked
    out here): may the pull go on? The start-of-pull guards promise that
    the telescope is left alone while it works; a roof that opens part way
    means it is about to. Returns check() -> None, or the words of why the pull
    must stop now. A roof that cannot be read part way stops nothing (the
    link's own troubles are the copy's to report); a roof that reads open does."""
    t0 = time.monotonic()
    scale = _sf_scale()
    last = {"sun": t0, "roof": t0}

    def check():
        t = time.monotonic()
        now = now_utc + timedelta(seconds=t - t0)
        if t - last.get("stop", 0.0) >= 1.0 * scale:
            last["stop"] = t
            if sf_stop_requested():
                return SF_STOP_WORDS
        if STARFRONT_DAYTIME_ONLY and t - last["sun"] >= SF_PULL_SUN_EVERY * scale:
            last["sun"] = t
            if sf_sun_altitude(STARFRONT_LAT, STARFRONT_LON, now) <= 0:
                return ("night has fallen at the site, and a pull runs only in Texas daytime, so the telescope "
                        "is left alone while it works")
        if t - last["roof"] >= SF_PULL_ROOF_EVERY * scale:
            last["roof"] = t
            # (read either way: the readings are the page's roof history)
            if read_roof(now=now).get("state") == "open" and STARFRONT_WAIT_FOR_ROOF and not sf_roof_override(now):
                return (f"the B{STARFRONT_BUILDING} roof has opened, and a pull leaves the telescope alone while "
                        f"the roof is open")
        return None
    return check

# The live bar (1.10.5; Brett: "have you remembered to add the visual copying
# so I know what's what?"). On a screen, one line under the last printed line
# is rewritten every second while a stage runs: a bar, the per cent, files,
# bytes, the speed, the time left. It is wiped before anything else is
# printed (log, info, warn... ask _LIVE_CLEAR first), so it never ends up in
# the middle of another line, and never in a file or a pipe.
SF_LIVE_EVERY = 1.0
_SF_LIVE = {"shown": 0, "last": 0.0}

def sf_live_on():
    """Is the output a screen that can rewrite a line? (A test says so
    itself with ASTRO_TEST_SF_LIVE=1; a file or a pipe never is.)"""
    if TEST_ROOT:
        return os.environ.get("ASTRO_TEST_SF_LIVE") == "1"
    try:
        return bool(sys.stdout.isatty())
    except (AttributeError, ValueError, OSError):
        return False

def sf_live_clear():
    """Wipe the live bar, if one is on the screen."""
    n = _SF_LIVE["shown"]
    if n:
        _SF_LIVE["shown"] = 0
        try:
            sys.stdout.write("\r" + " " * n + "\r")
            sys.stdout.flush()
        except (OSError, ValueError):
            pass

def sf_live_text(stats, now=None, width=28):
    """The live bar's words: 'Copying [███░░░] 11% · 120 of 865 files ·
    1.90 GB of 17.24 GB · 3.3 MB/s · about 1 h 17 min left'. The bar follows the bytes
    that have crossed the link, so it moves while a big file is on its way."""
    now = time.monotonic() if now is None else now
    recent, whole = sf_stats_rates(stats, now)
    with _SF_STATS_LOCK:
        moved = stats["moved"]
    total = stats["bytes"]
    frac = 1.0 if not total else max(0.0, min(1.0, max(moved, stats["doneBytes"]) / total))
    if stats["doneFiles"] < stats["files"]:
        frac = min(frac, 0.999)                       # never 'all there' while a file is still to come
    filled = int(frac * width)
    left = total - stats["doneBytes"]
    rate = recent if recent > 0 else whole
    eta = f"about {sf_duration(left / rate)} left" if left > 0 and rate > 0 else ("done" if left <= 0 else "starting")
    return (f"{stats['label']} [{'█' * filled}{'░' * (width - filled)}] {int(frac * 100)}% · {stats['doneFiles']:,} of "
            f"{stats['files']:,} files · {sf_size(stats['doneBytes'])} of {sf_size(total)} · "
            f"{sf_speed(recent)} · {eta}")

def sf_live_show(stats, force=False):
    """Rewrite the live bar (at most once every SF_LIVE_EVERY seconds)."""
    if not sf_live_on():
        return
    now = time.monotonic()
    if not force and now - _SF_LIVE["last"] < SF_LIVE_EVERY * _sf_scale():
        return
    _SF_LIVE["last"] = now
    try:
        cols = shutil.get_terminal_size((120, 24)).columns
    except (OSError, ValueError):
        cols = 120
    text = ("  " + sf_live_text(stats, now))[:max(20, cols - 1)]
    pad = max(0, _SF_LIVE["shown"] - len(text))
    try:
        sys.stdout.write("\r" + text + " " * pad + ("\r" + text if pad else ""))
        sys.stdout.flush()
        _SF_LIVE["shown"] = len(text)
    except (OSError, ValueError):
        _SF_LIVE["shown"] = 0

_LIVE_CLEAR = sf_live_clear

def sf_stats_new(label, files, total_bytes):
    """A running count for one stage of a pull (the copies, or the second
    read of the source). `moved` counts every byte that crossed the link
    (worker threads add to it, under the lock); the rest belongs to the one
    thread that prints."""
    t = time.monotonic()
    return {"label": label, "files": int(files), "bytes": int(total_bytes), "doneFiles": 0, "doneBytes": 0,
            "moved": 0, "t0": t, "t1": None, "startedAt": _utc_iso(), "samples": deque([(t, 0)]),
            "minutes": [(t, 0)], "lastSaid": t, "saidAt": (-1, -1), "lines": 0}

def sf_stats_moved(stats, n):
    """Bytes that crossed the link, from any thread."""
    if stats is not None and n:
        with _SF_STATS_LOCK:
            stats["moved"] += int(n)

def sf_stats_done(stats, size):
    """One file finished and recorded (the printing thread)."""
    if stats is not None:
        stats["doneFiles"] += 1
        stats["doneBytes"] += int(size or 0)

def sf_stats_rates(stats, now=None):
    """(bytes a second over the last minute, bytes a second since the
    start), from the bytes that crossed the link."""
    now = time.monotonic() if now is None else now
    with _SF_STATS_LOCK:
        moved = stats["moved"]
    t_old, b_old = stats["samples"][0]
    recent = (moved - b_old) / (now - t_old) if now - t_old > 0.5 else None
    whole = moved / (now - stats["t0"]) if now - stats["t0"] > 0 else 0.0
    return (whole if recent is None else recent), whole

def sf_stats_text(stats, drops=0, now=None):
    """The progress line: files, bytes, the speed now and on average, the
    time left, the link drops so far."""
    now = time.monotonic() if now is None else now
    recent, whole = sf_stats_rates(stats, now)
    pct = int(stats["doneBytes"] * 100 // stats["bytes"]) if stats["bytes"] else 100
    left = stats["bytes"] - stats["doneBytes"]
    rate = recent if recent > 0 else whole
    eta = f"about {sf_duration(left / rate)} left" if left > 0 and rate > 0 else ("done" if left <= 0 else "time left not known yet")
    return (f"{stats['label']}: {stats['doneFiles']:,} of {stats['files']:,} files · {sf_size(stats['doneBytes'])} of "
            f"{sf_size(stats['bytes'])} ({pct}%) · {sf_speed(recent)} now, {sf_speed(whole)} average · {eta} · "
            f"{drops} link drop{'' if drops == 1 else 's'}")

def sf_stats_tick(stats, drops=0, force=False):
    """Called by the printing thread a few times a second while a stage
    runs: keeps the last minute's samples and the minute marks, and prints
    the progress line once every sf_stats_every() seconds (never the same
    line twice)."""
    if stats is None:
        return
    now = time.monotonic()
    with _SF_STATS_LOCK:
        moved = stats["moved"]
    stats["samples"].append((now, moved))
    while len(stats["samples"]) > 2 and now - stats["samples"][1][0] >= 60.0:
        stats["samples"].popleft()
    if now - stats["minutes"][-1][0] >= 60.0:
        stats["minutes"].append((now, moved))
    at = (stats["doneFiles"], moved)
    if (force or now - stats["lastSaid"] >= sf_stats_every()) and at != stats["saidAt"]:
        stats["lastSaid"], stats["saidAt"] = now, at
        stats["lines"] += 1
        log(sf_stats_text(stats, drops, now))
    if not force:
        sf_live_show(stats)
    sf_live_file_write(stats=stats, drops=drops, force=force)

# ── the live file and the Stop flag (1.11.0, the panel's Starfront page) ──────
# Brett, 28 Nov 2026: "does the FITS importer web page give me indication as
# to what's going on?" A pull, whoever started it (the panel's buttons, the
# scheduled task, PowerShell), keeps starfront-pull-live.json in the state
# folder: the stage, the project and its place in a series, files and bytes
# done of the total, the speed, the time left, the link drops, at most every
# SF_LIVE_FILE_EVERY seconds. At the end it says running false and how it
# ended; it is never deleted. A dry run writes nothing. The flag file
# starfront-stop (the panel's Stop) ends a pull cleanly, as an open roof
# does: what finished is kept, and running it again carries on. Nothing here
# deletes anything, the flag included: a Stop counts only when the flag was
# written after the pull (or the series) began, so an old one is left alone.
SF_LIVE_FILE_EVERY = 2.0
_SF_LIVE_CTX = {"project": None, "index": None, "of": None, "series": False, "startedAt": None,
                "startedWall": None, "last": 0.0, "stage": None, "listed": 0, "doc": None, "beat": False,
                "kind": "pull"}

def sf_live_file_write(stage=None, stats=None, drops=0, force=False, counts=None):
    """Write what the running pull is doing (only inside a pull). counts:
    (done, total) for a stage that counts files and nothing else (1.11.4: the
    archive's read-back)."""
    ctx = _SF_LIVE_CTX
    if not ctx["project"]:
        return
    now = time.monotonic()
    if not force and now - ctx["last"] < SF_LIVE_FILE_EVERY * _sf_scale():
        return
    with _SF_LIVE_LOCK:
        _sf_live_file_write_locked(ctx, now, stage, stats, drops, counts)

def _sf_live_file_write_locked(ctx, now, stage, stats, drops, counts=None):
    if not ctx["project"]:
        return
    ctx["last"] = now
    if stage:
        ctx["stage"] = stage
    elif stats is not None:
        ctx["stage"] = "copying" if str(stats.get("label", "")).lower().startswith("copy") else "checking"
    doc = {"running": True, "pid": os.getpid(), "project": ctx["project"], "index": ctx["index"], "of": ctx["of"],
           "stage": ctx["stage"], "startedAt": ctx["startedAt"], "at": _utc_iso(), "drops": int(drops),
           "kind": ctx.get("kind") or "pull"}
    if counts is not None:
        doc.update({"filesDone": int(counts[0]), "files": int(counts[1])})
    if ctx["stage"] == "listing":
        doc["listed"] = ctx["listed"]
    if stats is not None:
        recent, whole = sf_stats_rates(stats, now)
        left = stats["bytes"] - stats["doneBytes"]
        rate = recent if recent > 0 else whole
        doc.update({"files": stats["files"], "filesDone": stats["doneFiles"], "bytes": stats["bytes"],
                    "bytesDone": stats["doneBytes"], "rateNow": round(recent or 0), "rateAvg": round(whole or 0),
                    "etaSeconds": round(left / rate) if left > 0 and rate > 0 else (0 if left <= 0 else None)})
    ctx["doc"] = doc
    try:
        _write_json_file(sf_state_path(SF_LIVE_FILE), doc)
    except OSError as e:
        debug(f"the live file was not written: {e}")

_SF_LIVE_LOCK = threading.RLock()
SF_LIVE_HEARTBEAT = 15.0                     # a stage that says nothing (the ship) still shows the pull is alive
SF_LIVE_STALE_SECONDS = 300.0                # a 'running' file not touched for this long reads as ended

def _sf_live_heartbeat():
    """While a pull runs, keep the live file's `at` fresh through the stages
    that do not report by themselves (filing into the archive)."""
    ctx = _SF_LIVE_CTX
    while True:
        time.sleep(SF_LIVE_HEARTBEAT)
        with _SF_LIVE_LOCK:
            doc = ctx.get("doc")
            if not ctx["project"] or not isinstance(doc, dict):
                continue
            if time.monotonic() - ctx["last"] < SF_LIVE_HEARTBEAT:
                continue
            ctx["last"] = time.monotonic()
            doc = {**doc, "at": _utc_iso()}
            ctx["doc"] = doc
            try:
                _write_json_file(sf_state_path(SF_LIVE_FILE), doc)
            except OSError:
                pass

def sf_live_listed(n):
    """Files found so far while the share is listed at a pull's start: kept
    for the panel, and said on a screen, so the minute of listing is not a
    silent one (Brett, 27 Nov 2026: "how do I know if it is doing something?")."""
    ctx = _SF_LIVE_CTX
    if not ctx["project"]:
        return
    ctx["listed"] = int(n)
    sf_live_file_write(stage="listing")
    if sf_live_on():
        now = time.monotonic()
        if now - _SF_LIVE["last"] >= SF_LIVE_EVERY * _sf_scale():
            _SF_LIVE["last"] = now
            text = f"  Listing the telescope: {n:,} files so far"
            pad = max(0, _SF_LIVE["shown"] - len(text))
            try:
                sys.stdout.write("\r" + text + " " * pad)
                sys.stdout.flush()
                _SF_LIVE["shown"] = len(text) + pad
            except (OSError, ValueError):
                pass

def sf_live_begin(project, index=None, of=None, kind="pull"):
    """A pull of `project` starts (a series sets index and of). kind
    "archive": the file-and-check job, which the page shows in the same box."""
    ctx = _SF_LIVE_CTX
    if not ctx["series"]:
        ctx["startedAt"], ctx["startedWall"] = _utc_iso(), time.time()
    ctx.update({"project": str(project), "index": index, "of": of, "stage": "starting", "listed": 0, "kind": kind})
    if not ctx.get("beat"):
        ctx["beat"] = True
        threading.Thread(target=_sf_live_heartbeat, name="starfront-live", daemon=True).start()
    sf_live_file_write(stage="starting", force=True)

def sf_live_end(ok, words, project=None, final=False, refused_for=None):
    """A pull (or, final, the whole series) has ended: running false, how it
    ended. refused_for "roof": only the roof stood in the way."""
    ctx = _SF_LIVE_CTX
    if ctx["series"] and not final:
        return
    doc = {"running": False, "at": _utc_iso(), "startedAt": ctx["startedAt"],
           "last": {"project": project or ctx["project"], "ok": bool(ok), "words": str(words or ""),
                    "of": ctx["of"], "finishedAt": _utc_iso(), "kind": ctx.get("kind") or "pull"}}
    if refused_for:
        doc["last"]["refusedFor"] = refused_for
    with _SF_LIVE_LOCK:
        ctx.update({"project": None, "index": None, "of": None, "series": False, "stage": None, "listed": 0,
                    "startedWall": None, "doc": None, "kind": "pull"})
        try:
            _write_json_file(sf_state_path(SF_LIVE_FILE), doc)
        except OSError as e:
            debug(f"the live file was not written: {e}")

def sf_live_read():
    """The live file as the panel reads it; a 'running' file whose pull is no
    longer alive (a closed window, a crash) reads as not running."""
    d = _read_json_file(sf_state_path(SF_LIVE_FILE))
    if not d:
        return {}
    if d.get("running"):
        at = _parse_utc(d.get("at"))
        dead = isinstance(d.get("pid"), int) and not pid_alive(d["pid"])
        # a pid alone is not proof: after a restart of the PC another program can carry it (1.11.1)
        old = at is None or (datetime.now(timezone.utc) - at).total_seconds() > SF_LIVE_STALE_SECONDS
        if dead or old:
            d = {**d, "running": False, "ended": "The last pull ended without saying how: its window was closed, "
                                                 "or the PC restarted. Pull again to carry on."}
    return d

def sf_stop_requested():
    """Was Stop pressed for THIS pull (or series)? Only a flag written after it
    began counts; one from before, which nothing was running to see, is left
    alone and never stops a later pull."""
    began = _SF_LIVE_CTX.get("startedWall")
    if began is None:
        return False
    try:
        return os.stat(sf_state_path(SF_STOP_FLAG)).st_mtime >= began
    except OSError:
        return False

SF_STOP_WORDS = "stopped from the panel (Stop was pressed)"

def sf_stats_close(stats, drops=0):
    """The stage is over: its facts as a plain dict (what is saved)."""
    sf_live_clear()
    stats["t1"] = time.monotonic()
    secs = max(0.0, stats["t1"] - stats["t0"])
    with _SF_STATS_LOCK:
        moved = stats["moved"]
    marks = stats["minutes"] + [(stats["t1"], moved)]
    per_min = [(b2 - b1) / (t2 - t1) for (t1, b1), (t2, b2) in zip(marks, marks[1:]) if t2 - t1 >= 30.0]
    return {"files": stats["doneFiles"], "bytes": stats["doneBytes"], "of": stats["files"], "ofBytes": stats["bytes"],
            "movedBytes": moved, "seconds": round(secs, 1), "startedAt": stats["startedAt"], "finishedAt": _utc_iso(),
            "bytesPerSecond": round(stats["doneBytes"] / secs) if secs > 0 else None,
            "fastestMinute": round(max(per_min)) if per_min else None,
            "slowestMinute": round(min(per_min)) if per_min else None,
            "drops": int(drops), "progressLines": stats["lines"]}

def sf_stop_is_watch(why):
    """Did a pull stop because of the hour or the roof (sf_pull_watcher),
    and not because the link failed?"""
    w = str(why or "")
    return w.startswith("night has fallen") or "roof has opened" in w or w == SF_STOP_WORDS

def sf_stats_block(st):
    """The lines of the statistics block, from the saved facts."""
    def rate(part):
        v = part.get("bytesPerSecond")
        return sf_speed(v) if v else "too quick to time"
    rows = []
    c, r, d = st.get("copy"), st.get("sourceCheck"), st.get("dark") or {}
    if c:
        rows.append(("Copied", f"{c['files']:,} file{'' if c['files'] == 1 else 's'}, {sf_size(c['bytes'])}, in "
                               f"{sf_duration(c['seconds'])}"
                               + ("" if c["files"] == c["of"] else f" ({c['of'] - c['files']:,} of {c['of']:,} did not come)")))
        sp = f"{rate(c)} on average"
        if c.get("fastestMinute") is not None and c.get("slowestMinute") is not None and c["fastestMinute"] != c["slowestMinute"]:
            sp += f" (fastest minute {sf_speed(c['fastestMinute'])}, slowest {sf_speed(c['slowestMinute'])})"
        rows.append(("Speed", sp + f"; up to {st.get('maxActive') or 1} file{'' if (st.get('maxActive') or 1) == 1 else 's'} at once"))
        rows.append(("Already home", f"{st.get('alreadyHome', 0):,} file{'' if st.get('alreadyHome', 0) == 1 else 's'}, not copied again"))
        rows.append(("Checked here", f"{c['files']:,} cop{'y' if c['files'] == 1 else 'ies'} read back twice on this "
                                     f"computer and matched" + (f"; {st['setAside']} did not and "
                                     f"{'was' if st['setAside'] == 1 else 'were'} set aside" if st.get("setAside") else "")))
    if r:
        if r.get("read") and r["read"] != "unbuffered":
            rows.append(("Source check", "not counted: this computer read the telescope through its own cache"))
        elif r["files"] or r.get("mismatch"):
            rows.append(("Source check", f"{r['files']:,} file{'' if r['files'] == 1 else 's'} ({sf_size(r['bytes'])}) read again "
                                         f"from the telescope in {sf_duration(r['seconds'])}, {rate(r)}: "
                                         + ("all matched" if not r.get("mismatch") and r.get("proven") == r["files"]
                                            else f"{r.get('proven', 0):,} matched, {r.get('mismatch', 0)} did not")))
        elif r.get("already"):
            rows.append(("Source check", f"already done for {r['already']:,} file{'' if r['already'] == 1 else 's'}; nothing read again"))
    elif st.get("sourceCheckLater"):
        rows.append(("Source check", "left for later; --rehash-only reads the copies again from the telescope"))
    drops = (c or {}).get("drops", 0) + (r or {}).get("drops", 0)
    by_drop = bool(st.get("stopped")) and not sf_stop_is_watch(st.get("stoppedWhy"))
    rows.append(("Link drops", "none" if not drops else f"{drops}, " + ("the pull stopped on the last" if by_drop
                               else "each recovered on another try")))
    if st.get("stopped") and sf_stop_is_watch(st.get("stoppedWhy")):
        rows.append(("Stopped", str(st["stoppedWhy"]).split(",")[0] + "; run it again to carry on"))
    rows.append(("Problems", "none" if not st.get("problems") else f"{st['problems']} file{'' if st['problems'] == 1 else 's'} "
                             f"to look at (listed above)"))
    if d.get("files"):
        rows.append(("Dark library", f"{d.get('copied', 0)} file{'' if d.get('copied', 0) == 1 else 's'} copied "
                                     f"({sf_size(d.get('bytes', 0))}), {d.get('kept', 0)} already here"))
    if st.get("seconds") is not None:
        rows.append(("Whole run", f"{sf_duration(st['seconds'])}, {st.get('startedLocal', '')} to {st.get('finishedLocal', '')} "
                                  f"on this computer's clock"))
    width = max(len(k) for k, _ in rows)
    return [f"  {k.ljust(width)}   {v}" for k, v in rows]

def sf_stats_say(st):
    """Print the statistics block and keep it: one row in
    starfront-pulls.jsonl (the state folder). A log that can't be written
    is said and never stops a pull."""
    info(f"Copy statistics for {st.get('project')}" + (" (the source check only)" if st.get("rehashOnly") else "")
         + (" (stopped part way)" if st.get("stopped") else ""))
    for ln in sf_stats_block(st):
        log(ln)
    try:
        path = sf_state_path(SF_PULLS_LOG)
        _confine(path, "the Starfront pull log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(st, ensure_ascii=False) + "\n")
    except OSError as e:
        warn(f"The pull's statistics could not be kept ({e}); they are the lines above.")

def sf_pulls_log(limit=200):
    """The last `limit` rows of starfront-pulls.jsonl, oldest first."""
    out = []
    try:
        with open(sf_state_path(SF_PULLS_LOG), encoding="utf-8") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    out.append(r)
    except OSError:
        return []
    return out[-limit:]

def sf_last_speed():
    """Bytes a second of the last timed copy and of the last timed source
    check, (None, None) before the first pull: what a dry run's estimate
    stands on."""
    copy = check = None
    for r in sf_pulls_log():
        c, k = r.get("copy") or {}, r.get("sourceCheck") or {}
        if c.get("bytesPerSecond") and c.get("seconds", 0) >= 60:
            copy = c["bytesPerSecond"]
        if k.get("bytesPerSecond") and k.get("seconds", 0) >= 60:
            check = k["bytesPerSecond"]
    return copy, check

def _sf_rehash_work(job, _ctx):
    """One source file read again from the telescope, on a worker thread."""
    if _sf_test_hook("ASTRO_TEST_SF_DROP", job):
        e = OSError(errno.ENETRESET, "test: the specified network name is no longer available", job["path"])
        e.winerror = 64
        raise e
    sha, size, read = hash_file_unbuffered(job["path"])
    sf_stats_moved(_SF_STAGE["stats"], size)
    return {"sha": sha, "size": size, "read": read}

def sf_ledger_row(state, it, plan, res):
    """Add (or replace) one pulled file's ledger row, the way the home
    Seestar import writes a row, with the Starfront camera from the
    configuration, the site's night, and the facts of the second read. An
    earlier row for the same file is kept inside the new one ('earlier'),
    with any mark that blocks a clear: rows are added to, never lost."""
    old = state.file_entry(it["rel"], STARFRONT_CAMERA)
    old = old if isinstance(old, dict) and old.get("camera") == STARFRONT_CAMERA else None
    _seestar_ledger_add(state, it, STARFRONT_SHARE, STARFRONT_CAMERA, it["kind"], it["target"], plan["display"],
                        it["destDir"], res["sha"], day=it["day"], exposure=it["exp"], night=it["night"],
                        sub_count=_stack_n(it["filename"]) if it["kind"] in ("stack", "stack-jpg") else None)
    row = state.file_entry(it["rel"], STARFRONT_CAMERA)
    row.update({"site": STARFRONT_SITE, "cameraMtimeNs": it["mtimeNs"], "localRehash": res["localRead"],
                "localRehashedAt": _utc_iso(), "sourceRehashed": False})
    if it.get("filter"):
        row["filter"] = it["filter"]
    if old:
        keep = {k: old[k] for k in ("sha256", "size", "importedAt", "dest", "verifiedAtImport", "cameraMtimeNs",
                                    "sourceRehashed", "sourceSha256", "sourceRehashedAt", "archiveLocation",
                                    "archiveShippedAt", "archiveVerifiedAt", "setAside") if k in old}
        row["earlier"] = list(old.get("earlier") or []) + [keep]
        for k in ("clearBlocked", "sourceMismatches"):
            if k in old:
                row[k] = old[k]
    state._dirty = True
    return row

def sf_source_rehash(state, plan, dest_root, workers, keep_going=None):
    """The second read of the SOURCE: every .fit of the project that is home
    is read again from the telescope and its hash compared with the ledger
    row's. It is proof only when the read was unbuffered (Windows; a normal
    read can be answered from this computer's memory and proves nothing
    about the telescope): then the row gets sourceRehashed, sourceSha256 and
    sourceRehashedAt. A different hash sets the local copy aside, marks the
    row so a clear can never take that file (clearBlocked) and is reported.
    Returns {"proven", "already", "unproven", "mismatch": [...], "stopped",
    "read": the mode seen}."""
    forced = (os.environ.get("ASTRO_TEST_UNBUFFERED") or "").strip() if TEST_ROOT else ""
    forced = {"1": "unbuffered", "0": "buffered"}.get(forced)       # a test says how the read counts
    out = {"proven": 0, "already": 0, "unproven": 0, "mismatch": [], "stopped": None, "read": None,
           "changed": 0}
    jobs = []
    for it in plan["items"]:
        e = state.file_entry(it["rel"], STARFRONT_CAMERA)
        if sf_row_home(e, it["size"], it["mtimeNs"]) != "yes":
            out["changed" if isinstance(e, dict) and e.get("camera") == STARFRONT_CAMERA
                and e.get("verifiedAtImport") else "unproven"] += 1
            continue
        if e.get("sourceRehashed") and e.get("sourceSha256") == e.get("sha256"):
            out["already"] += 1
            continue
        jobs.append(it)

    def on_ok(it, res):
        read = forced or res["read"]
        out["read"] = read
        e = state.file_entry(it["rel"], STARFRONT_CAMERA)
        if res["sha"] == e.get("sha256") and res["size"] == e.get("size"):
            if read == "unbuffered":
                e.update({"sourceRehashed": True, "sourceSha256": res["sha"], "sourceRehashedAt": _utc_iso(),
                          "sourceRead": "unbuffered"})
                out["proven"] += 1
                state._dirty = True
                if out["proven"] % SF_LEDGER_SAVE_EVERY == 0:
                    state.save_ledger()                      # a check that is interrupted keeps what it proved
            else:
                out["unproven"] += 1
            return
        # the telescope's file does not read as the copy did: neither can be trusted
        local = os.path.join(e.get("dest") or "", e.get("filename") or "")
        aside = None
        try:
            if os.path.isfile(local):
                aside = sf_set_aside(local, dest_root)
        except (OSError, StarfrontRefused) as ex:
            warn(f"{it['filename']}: the local copy could not be set aside ({ex}).")
        e["sourceMismatches"] = list(e.get("sourceMismatches") or []) + [{
            "at": _utc_iso(), "sourceSha256": res["sha"], "sourceSize": res["size"], "read": read,
            "copySha256": e.get("sha256"), "setAside": aside}]
        e.update({"verifiedAtImport": False, "sourceRehashed": False, "clearBlocked": "source-mismatch"})
        if aside:
            e["setAside"] = aside
        state._dirty = True
        out["mismatch"].append(it["rel"])
        warn(f"{it['filename']}: read again from the telescope it is not the file that was copied. The local "
             f"copy was set aside" + (f" ({aside})" if aside else "") + ". The file stays on the telescope, and "
             f"the importer will not clear it. Pull again to fetch it afresh.")
        state.save_ledger()

    def on_problem(it, ex):
        out["unproven"] += 1
        warn(f"{it['filename']}: could not be read again from the telescope ({ex}).")

    if not jobs:
        return out
    info(f"Reading {len(jobs)} file{'' if len(jobs) == 1 else 's'} again from the telescope, to prove "
         f"the cop{'y' if len(jobs) == 1 else 'ies'} (this doubles the traffic).")
    stats = sf_stats_new("Reading again", len(jobs), sum(j["size"] for j in jobs))
    drops = [0]

    def counted(it, res):
        sf_stats_done(stats, res["size"])
        on_ok(it, res)

    def tick(n):
        drops[0] = n
        sf_stats_tick(stats, n)
        return keep_going() if keep_going is not None else None

    def close():
        _SF_STAGE["stats"] = None
        if stats["doneFiles"] > 1:
            sf_stats_tick(stats, drops[0], force=True)
        out["stats"] = dict(sf_stats_close(stats, drops[0]), proven=out["proven"], mismatch=len(out["mismatch"]),
                            already=out["already"], read=out["read"])
        return out

    _SF_STAGE["stats"] = stats
    try:
        # the first file says whether this computer can read without its cache;
        # if it can't, reading the rest would double the traffic and prove nothing
        first = jobs[0]
        try:
            res = _sf_rehash_work(first, None)
        except OSError as ex:
            if sf_is_link_drop(ex):
                run = sf_run_jobs(jobs, _sf_rehash_work, workers, counted, on_problem, doing="reading again",
                                  watch_stall=False, tick=tick)
                out["stopped"], drops[0] = run["stopped"], run["drops"]
                return close()
            on_problem(first, ex)
            res = None
        if res is not None:
            counted(first, res)
            if out["read"] != "unbuffered":
                out["unproven"] += len(jobs) - 1
                return close()
        run = sf_run_jobs(jobs[1:], _sf_rehash_work, workers, counted, on_problem, doing="reading again",
                          watch_stall=False, tick=tick)
        out["stopped"], drops[0] = run["stopped"], run["drops"]
        return close()
    finally:
        _SF_STAGE["stats"] = None

def sf_dark_listing(share, depth=4):
    """Every file under the telescope's darklibrary as [(relpath, size,
    mtimeNs)], one listing per folder, links never followed, at most
    `depth` folders deep. Raises OSError as any listing does."""
    out, stack = [], [("", 0)]
    root = os.path.join(share, "darklibrary")
    while stack:
        rel, d = stack.pop()
        folder = os.path.join(root, *rel.split("/")) if rel else root
        for name, is_dir, size, mtime_ns, link in _sf_scandir(folder):
            if link or name.startswith("."):
                continue
            sub = f"{rel}/{name}" if rel else name
            if not sf_inside(os.path.join(root, *sub.split("/")), root):
                continue
            if is_dir:
                if d + 1 < depth:
                    stack.append((sub, d + 1))
            else:
                out.append((sub, size, mtime_ns))
    return sorted(out)

def sf_pull_darklibrary(dest_root, workers, dry_run=False):
    """Copy the telescope's dark library to <workbench>\\darklibrary, so the
    darks are at hand for Siril: verified copies, only files that are new or
    changed, nothing deleted here or there. A dark that changed on the
    telescope keeps its earlier copy under darklibrary\\_earlier\\<time>\\.
    Returns {"files", "copied", "bytes", "kept", "problems"}."""
    out = {"files": 0, "copied": 0, "bytes": 0, "kept": 0, "replaced": 0, "problems": [], "stopped": None}
    try:
        rows = sf_dark_listing(STARFRONT_SHARE)
    except (FileNotFoundError, NotADirectoryError) as e:
        if sf_is_link_drop(e):
            out["problems"].append(("darklibrary", str(e)))
        return out                                           # this telescope has no dark library folder
    except OSError as e:
        out["problems"].append(("darklibrary", str(e)))
        return out
    out["files"] = len(rows)
    local_root = os.path.join(dest_root, "darklibrary")
    stamp = now_stamp().replace("T", "-")
    jobs = []
    for rel, size, mtime_ns in rows:
        dst = os.path.join(local_root, *rel.split("/"))
        try:
            st_ = os.stat(dst)
            if st_.st_size == size and abs(st_.st_mtime_ns - mtime_ns) < 2_000_000_000:
                out["kept"] += 1
                continue
            changed = True
        except OSError:
            changed = False
        jobs.append({"rel": "darklibrary/" + rel, "path": os.path.join(STARFRONT_SHARE, "darklibrary", *rel.split("/")),
                     "filename": rel.rsplit("/", 1)[-1], "size": size, "mtimeNs": mtime_ns, "dst": dst,
                     "drops": 0, "changed": changed,
                     "earlier": os.path.join(local_root, "_earlier", stamp, *rel.split("/"))})
    out["bytes"] = sum(j["size"] for j in jobs)
    if dry_run or not jobs:
        out["wouldCopy"] = len(jobs)
        return out

    def work(job, ctx):
        if job["changed"] and os.path.isfile(job["dst"]):
            _sf_local_move(job["dst"], job["earlier"])       # the earlier dark is kept, inside the dark library
        return _sf_copy_work(job, ctx)

    def on_ok(job, res):
        if res["localSha"] != res["sha"] or res["localSize"] != res["size"] or res["size"] != job["size"]:
            aside = None
            try:
                aside = sf_set_aside(job["dst"], local_root)
            except (OSError, StarfrontRefused) as ex:
                warn(f"{job['filename']}: the copy could not be set aside ({ex}).")
            out["problems"].append((job["rel"], f"the copy did not read back the same; set aside ({aside})"))
            return
        out["copied"] += 1
        out["replaced"] += 1 if job["changed"] else 0

    def on_problem(job, ex):
        out["problems"].append((job["rel"], str(ex)))

    _sf_local_makedirs(local_root)
    for d in sorted({os.path.dirname(j["dst"]) for j in jobs}):
        _sf_local_makedirs(d)
    run = sf_run_jobs(jobs, work, workers, on_ok, on_problem, doing="copying the dark")
    out["stopped"] = run["stopped"]
    return out

def sf_project_home(state, plan):
    """Where a project stands after a pull, from the ledger and the listing
    the pull used: files and hours home, files whose source was read again
    and matched, and whether that is all of them."""
    files = subs = proven = fits = 0
    hours = 0.0
    for it in plan["items"]:
        e = state.file_entry(it["rel"], STARFRONT_CAMERA) if state.ledger else None
        if sf_row_home(e, it["size"], it["mtimeNs"]) != "yes":
            continue
        files += 1
        if it["kind"] != "stack-jpg":
            fits += 1
        if it["kind"] == "sub":
            subs += 1
            hours += float(e.get("exposureSeconds") or 0) / 3600.0
        if e.get("sourceRehashed") and e.get("sourceSha256") == e.get("sha256"):
            proven += 1
    total = len(plan["items"])
    return {"files": files, "fits": fits, "subs": subs, "hours": round(hours, 2), "of": total, "sourceRehashed": proven,
            "allHome": total > 0 and files == total, "allProven": total > 0 and proven == total}

def sf_write_receipt(state, plan, copied, home, complete, now_utc):
    """The AstroLog receipt for a pull, as the Seestar import writes one
    (same file, same folder rules, one session per Day folder touched), with
    the three things a hosted telescope adds: site, hours and nights."""
    scope_name = STARFRONT_CAMERA.replace("ZWO ", "")
    by_day = {}
    for it in copied:
        if it["kind"] != "sub":
            continue
        d = by_day.setdefault(it["day"], {"night": it["night"], "frames": 0, "seconds": 0.0, "dir": it["destDir"]})
        d["frames"] += 1
        d["seconds"] += float(it["exp"] or 0)
    stacks = [it for it in copied if it["kind"] == "stack"]
    panels = [it for it in copied if it["kind"] == "panel"]
    in_day = {}
    for e in state.ledger["files"].values():
        if e.get("camera") == STARFRONT_CAMERA and e.get("target") == plan["project"] and e.get("sourceType") == "sub" \
                and e.get("verifiedAtImport"):
            in_day[e.get("dayNumber")] = in_day.get(e.get("dayNumber"), 0) + 1
    sessions = []
    for day in sorted(by_day, key=lambda x: (x is None, x)):
        d = by_day[day]
        sessions.append({"targetDisplayName": plan["display"], "seestarProjectName": plan["project"],
                         "isMosaic": "_mosaic" in plan["project"], "dayNumber": day, "night": d["night"],
                         "framesCopied": d["frames"], "framesInFolder": in_day.get(day, d["frames"]),
                         "hours": round(d["seconds"] / 3600.0, 2),
                         "stackedCount": max([_stack_n(s["filename"]) or 0 for s in stacks], default=0),
                         "stacks": [{"night": s["night"], "subCount": _stack_n(s["filename"]),
                                     "filename": s["filename"]} for s in stacks],
                         "fitsFolderPath": d["dir"]})
    if not sessions and (stacks or panels):
        sessions.append({"targetDisplayName": plan["display"], "seestarProjectName": plan["project"],
                         "isMosaic": "_mosaic" in plan["project"], "dayNumber": None, "night": None,
                         "framesCopied": 0, "framesInFolder": 0, "hours": 0.0,
                         "stackedCount": max([_stack_n(s["filename"]) or 0 for s in stacks], default=0),
                         "stacks": [{"night": s["night"], "subCount": _stack_n(s["filename"]),
                                     "filename": s["filename"]} for s in stacks],
                         "fitsFolderPath": plan["projectDir"]})
    if not sessions:
        return None
    nights = sorted({s["night"] for s in sessions if s["night"]})
    receipt = {"version": 1, "source": "seestar-import", "via": "starfront-pull", "telescope": scope_name,
               "site": STARFRONT_SITE, "timezone": STARFRONT_TZ, "importedAt": now_stamp(),
               "hours": round(sum(s["hours"] for s in sessions), 2), "nights": nights, "nightCount": len(nights),
               "panelsCopied": len(panels), "complete": bool(complete),
               "project": {"name": plan["project"], "filesHome": home["files"], "hoursHome": home["hours"],
                           "filesOnTelescope": home["of"], "sourceRehashed": home["sourceRehashed"]},
               "sessions": sessions}
    rdir = os.path.join(RECEIPT_BASE, scope_name)
    _sf_local_makedirs(rdir)
    rpath = _unique_receipt_path(rdir, f"seestar-{receipt['importedAt']}")
    _atomic_write_json(sf_guard_write(rpath), receipt)
    success(f"AstroLog receipt saved → {scope_name}/{os.path.basename(rpath)}")
    return rpath

def run_starfront_pull(project, dry_run=False, rehash_only=False, now=None, have_lock=False, index=None, of=None):
    """One project's pull with the live file around it (1.11.0): the panel's
    Starfront page reads it while the pull runs. A dry run writes nothing."""
    if dry_run:
        return _starfront_pull_inner(project, dry_run=dry_run, rehash_only=rehash_only, now=now,
                                         have_lock=have_lock)
    sf_live_begin(str(project or "").strip() or "?", index=index, of=of)
    r = {"ok": False, "reason": "the pull ended without a result"}
    try:
        r = _starfront_pull_inner(project, dry_run=dry_run, rehash_only=rehash_only, now=now, have_lock=have_lock)
        return r
    finally:
        sf_live_end(r.get("ok"), sf_pull_all_line(str(project or ""), r), project=str(project or ""),
                    refused_for=r.get("refusedFor"))

def _starfront_pull_inner(project, dry_run=False, rehash_only=False, now=None, have_lock=False):
    """--starfront-pull PROJECT [--dry-run] [--rehash-only]. Every guard is
    checked again at the start (the pause flag, a telescope the importer has
    met, daytime at the site, the tunnel, the roof closed for two hours, the
    import lock, the telescope is the one remembered, the project is there
    and has subs); a dry run stops after saying what it would copy. Then the
    copies (STARFRONT_WORKERS at once; this thread alone writes the ledger),
    the second read of the source, the dark library, the receipt, the ship
    and the push. Nothing on the telescope is written, renamed or deleted.
    Returns {"ok", ...}; ok is False for a refusal, a pull that stopped, or
    one that left a problem to look at. `have_lock`: the caller already
    holds the import lock (the panel takes it for every job it runs), so it
    is neither taken nor released here."""
    tz = sf_require_zone("--starfront-pull")
    for w in CONFIG_WARNINGS:
        warn(w)
    ok, why = _starfront_share_ok(STARFRONT_SHARE)
    if not ok:
        return _sf_pull_refused(why)
    now_utc = now or _sf_now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    name = str(project or "").strip()
    if not name:
        return _sf_pull_refused("no project was named. Say which, for example --starfront-pull \"M 45_mosaic\".")
    why, facts = sf_pull_guards(now_utc, tz)
    if why:
        return _sf_pull_refused(why, refused_for=(facts or {}).get("refusedFor"))
    if have_lock:
        return _sf_pull_locked(name, dry_run, rehash_only, now_utc, tz, facts)
    if not acquire_lock("starfront-pull"):
        return _sf_pull_refused("another job holds the import lock (it is named above). Wait for it to "
                                "finish, then pull.")
    try:
        return _sf_pull_locked(name, dry_run, rehash_only, now_utc, tz, facts)
    finally:
        release_lock()

def _sf_pull_locked(name, dry_run, rehash_only, now_utc, tz, facts):
    state = State()
    if getattr(state, "ledger_corrupt", False):
        return _sf_pull_refused("this computer's ledger can't be read. Restore it first, then pull.")
    if state.ledger is not None and state.ledger_too_new():
        return _sf_pull_refused("this computer's ledger was written by a newer importer. Update this copy "
                                "first, then pull.")
    if state.ledger is None:
        if os.path.isfile(os.path.join(MIRROR_DIR, "ledger.json")):
            return _sf_pull_refused("this computer has no ledger, but its mirror folder holds one. Restore it "
                                    "first (--restore-ledger), then pull.")
        if not dry_run:
            state.new_ledger()
    dest_root = SEESTAR_DEST_S50PRO_STARFRONT
    sf_guard_write(dest_root)
    try:
        if _SF_LIVE_CTX["project"]:
            info("Listing the telescope's files (a minute or two over the tunnel)...")
            sf_live_file_write(stage="listing", force=True)
        listing = sf_signed_in(lambda: sf_list_share(STARFRONT_SHARE))
        if _SF_LIVE_CTX["project"]:
            _SF_LIVE_CTX["listed"] = len(listing.get("files") or {})
            sf_live_file_write(stage="listing", force=True)
        disk = sf_disk_usage(STARFRONT_SHARE)
    except OSError as e:
        return _sf_pull_refused(f"the telescope's share could not be listed ({e})."
                                + (" The link dropped." if sf_is_link_drop(e) else ""))
    inv = _read_json_file(sf_state_path(SF_INVENTORY_FILE))
    inv = inv.get("entries") if inv.get("schema") == SF_INVENTORY_SCHEMA and isinstance(inv.get("entries"), dict) else {}
    files, folders = listing["files"], listing.get("folders") or {}
    seen = sf_device_fingerprint(listing["darkPairs"], disk[0] if disk else None)
    verdict, overlap = sf_device_verdict(facts["remembered"], seen, files, inv)
    if verdict == "wrong":
        return {"ok": False, "refused": True, "wrongDevice": True,
                "reason": sf_device_refusal(facts["remembered"], seen, overlap, inv, doing="copied")}
    if verdict != "match":
        return _sf_pull_refused("the telescope's dark library has changed since the last scan. Run a scan first "
                                "(--starfront-scan), so the importer can check it is the same telescope, then pull.")
    busy = sf_recent_frame(files, now_utc)
    if busy and not STARFRONT_WAIT_FOR_ROOF:
        info(f"{busy.split(',')[0][0].upper()}{busy.split(',')[0][1:]}, so it may be working: this pull may be slow.")
        busy = None
    if busy and _SF_EVEN_IF_BUSY_RUN:
        # Brett, 29 Nov 2026: "if I want to pull then and there I can". His to decide; reading changes nothing there.
        warn(f"{busy[0].upper()}{busy[1:]} Pulling anyway (--even-if-busy): the pull may be slow while the "
             f"telescope works. Nothing on the telescope is changed.")
        busy = None
    if busy:
        return _sf_pull_refused(busy, refused_for="busy")
    by_project = {}
    for rel, (size, mtime_ns, proj, part) in files.items():
        by_project.setdefault(proj, []).append((rel, size, mtime_ns, part))
    proj = name if name in by_project else None
    if proj is None:
        close = [p for p in by_project if p.lower() == name.lower()]
        proj = close[0] if len(close) == 1 else None
    if proj is None:
        have = ", ".join(sorted(by_project)) or "no projects at all"
        return _sf_pull_refused(f"there is no project called {name!r} on the telescope. It holds: {have}.")
    plan = sf_pull_plan(state, proj, by_project[proj], inv, tz, dest_root, folders)
    if clean_target_name(plan["display"]) != plan["display"] or not sf_inside(plan["projectDir"], dest_root) \
            or os.path.normpath(plan["projectDir"]) == os.path.normpath(dest_root):
        return _sf_pull_refused(f"the project's name ({proj}) can't be used as a folder name on this computer.")
    if plan["stacksOnly"]:
        return _sf_pull_refused(f"{proj} holds only the Seestar's own stacks, with no saved subs, so there is "
                                f"no project to pull.")
    if not plan["items"]:
        return _sf_pull_refused(f"{proj} has no FITS files on the telescope yet, so there is nothing to pull.")
    workers = STARFRONT_WORKERS
    todo = plan["todo"]
    n_home = sum(1 for i in plan["items"] if i["home"] == "yes")
    total_bytes = sum(i["size"] for i in todo)
    free = sf_local_free(dest_root)
    margin = 0 if TEST_ROOT else SF_LOCAL_FREE_MARGIN         # (a test's disk is a temp folder, as for the ship)
    if free is not None and not rehash_only and total_bytes and free - total_bytes < margin:
        return _sf_pull_refused(f"this computer has {human_size(free)} free where the frames go ({dest_root}), and "
                                f"{proj} needs {human_size(total_bytes)} with {human_size(margin)} to spare. Make "
                                f"room first, then pull.")
    nights = sorted({i["night"] for i in todo if i["kind"] == "sub" and i["night"]})
    info(f"{proj} → {plan['projectDir']}")
    info(f"{len(todo)} file{'' if len(todo) == 1 else 's'} to bring home ({sf_size(total_bytes)}, "
         f"{len(nights)} night{'' if len(nights) == 1 else 's'}); {n_home} already home and checked.")
    for night in sorted(plan["days"]):
        group = [i for i in todo if i["kind"] == "sub" and (i["night"] or "") == night]
        log(f"{plan['subLabel']} Day {plan['days'][night]}" + (f" (night of {night})" if night else " (night unknown)")
            + f": {len(group)} sub{'' if len(group) == 1 else 's'}, {sf_size(sum(i['size'] for i in group))}")
    for kind, word in (("stack", "stack"), ("stack-jpg", "stack JPG"), ("panel", "mosaic panel")):
        group = [i for i in todo if i["kind"] == kind]
        if group:
            log(f"{len(group)} {word}{'' if len(group) == 1 else 's'}, {sf_size(sum(i['size'] for i in group))}")
    for rel, what in plan["problems"]:
        warn(f"{rel}: {what}")
    if rehash_only:
        return _sf_rehash_only(state, plan, proj, dest_root, workers, dry_run, now_utc)
    if dry_run:
        dark = sf_pull_darklibrary(dest_root, workers, dry_run=True)
        log(f"dark library: {dark.get('wouldCopy', 0)} of {dark['files']} file{'' if dark['files'] == 1 else 's'} "
            f"would be copied to {os.path.join(dest_root, 'darklibrary')} ({sf_size(dark['bytes'])})")
        v_copy, v_check = sf_last_speed()
        later = sf_source_check_later()
        if v_copy and total_bytes:
            log(f"at the last pull's speed ({sf_speed(v_copy)}) the copy would take about "
                f"{sf_duration(total_bytes / v_copy)}"
                + (f"; the second read of the source is left for later ({later})" if later else
                   f", and the second read of the source about {sf_duration(total_bytes / (v_check or v_copy))} more"))
        elif total_bytes:
            log("no pull has been timed yet, so there is no estimate of how long this takes; the first pull's "
                "statistics give one")
        info("Dry run: every guard passed. Nothing was copied and nothing was changed.")
        return {"ok": True, "dryRun": True, "project": proj, "wouldCopy": len(todo), "bytes": total_bytes,
                "nights": nights, "dest": plan["projectDir"], "alreadyHome": n_home,
                "days": {k: v for k, v in plan["days"].items()}, "darkWouldCopy": dark.get("wouldCopy", 0)}
    # ── the copies ──
    status = sf_status_read()
    rec = status["projects"].setdefault(proj, {})
    before_status = rec.get("status") if rec.get("status") not in ("pulling",) else rec.get("statusBeforePull")
    rec.update({"status": "pulling", "pullPid": os.getpid(), "pullStartedAt": _utc_iso(),
                "statusBeforePull": before_status})
    sf_status_write(status)
    copied, problems = [], list(plan["problems"])
    _SF_ACTIVE.update(now=0, max=0)
    run = {"stopped": None, "maxActive": 0, "drops": 0}
    t_run, started_local = time.monotonic(), datetime.now()
    cstats = sf_stats_new("Copying", len(todo), total_bytes)
    copy_facts, set_aside = None, [0]
    keep_going = sf_pull_watcher(now_utc)
    reread = {"proven": 0, "already": 0, "unproven": 0, "mismatch": [], "stopped": None, "read": None, "changed": 0}
    dark = {"files": 0, "copied": 0, "bytes": 0, "kept": 0, "problems": [], "stopped": None}
    try:
        _sf_local_makedirs(dest_root)
        for d in sorted({i["destDir"] for i in todo}):
            _sf_local_makedirs(d)

        def on_ok(it, res):
            if res["localSha"] != res["sha"] or res["localSize"] != res["size"] or res["size"] != it["size"]:
                # the copy on this computer does not read back as it was written
                # (or the telescope's file is not the size it was listed at):
                # it is set aside, never recorded, and the telescope keeps its file
                aside = None
                try:
                    aside = sf_set_aside(it["dst"], dest_root)
                except (OSError, StarfrontRefused) as ex:
                    warn(f"{it['filename']}: the copy could not be set aside ({ex}).")
                why_ = ("the local copy did not read back the same a second time" if res["size"] == it["size"]
                        else f"the telescope's file was {res['size']} bytes, not the {it['size']} listed")
                problems.append((it["rel"], f"{why_}; set aside" + (f" ({aside})" if aside else "")))
                set_aside[0] += 1
                warn(f"{it['filename']}: {why_}. It was set aside and not recorded; the file stays on the "
                     f"telescope. Pull again to fetch it afresh.")
                state.history_event("starfront-pull-problem", file=it["rel"], why=why_, setAside=aside)
                return
            sf_ledger_row(state, it, plan, res)
            copied.append(it)
            sf_stats_done(cstats, it["size"])
            if len(copied) % SF_LEDGER_SAVE_EVERY == 0:
                state.save_ledger()                          # an interrupted pull keeps what it finished

        def on_problem(it, ex):
            problems.append((it["rel"], str(ex)))
            warn(f"Copy FAILED for {it['filename']}: {ex}")

        if todo:
            _SF_STAGE["stats"] = cstats
            try:
                run = sf_run_jobs(todo, _sf_copy_work, workers, on_ok, on_problem, doing="copying",
                                  tick=lambda n: (sf_stats_tick(cstats, n), keep_going())[1])
            finally:
                _SF_STAGE["stats"] = None
                if cstats["doneFiles"] or cstats["lines"]:
                    sf_stats_tick(cstats, run.get("drops", 0), force=True)     # the last line: where it ended
                copy_facts = sf_stats_close(cstats, run.get("drops", 0))
            run["maxActive"] = _SF_ACTIVE["max"]
        state.save_ledger()
        if copied:
            state.history_event("import", device="seestar", target=proj, displayName=plan["display"],
                                scope=STARFRONT_CAMERA.replace("ZWO ", ""), frames=len(copied),
                                site=STARFRONT_SITE, via="starfront-pull")
        if copied:
            success(f"{len(copied)} file{'' if len(copied) == 1 else 's'} came home and "
                    f"{'was' if len(copied) == 1 else 'were'} checked twice on this computer "
                    f"({sf_size(sum(i['size'] for i in copied))}).")
        if run["stopped"]:
            warn(f"The pull stopped: {run['stopped']}.")
        else:
            # ── the second read of the source, then the dark library ──
            later = sf_source_check_later()
            if later:
                reread["later"] = True
                info(f"Source check left for later ({later}): every copy was checked on this computer; "
                     f"to read them again from the telescope, run --starfront-pull \"{proj}\" --rehash-only.")
            else:
                reread = sf_source_rehash(state, plan, dest_root, workers, keep_going=keep_going)
                state.save_ledger()
            if reread["stopped"]:
                warn(f"The source check stopped: {reread['stopped']}.")
            for rel in reread["mismatch"]:
                problems.append((rel, "read again from the telescope it was not the file that was copied; "
                                      "the copy was set aside"))
            if not reread["stopped"]:
                t_dark = time.monotonic()
                dark = sf_pull_darklibrary(dest_root, workers)
                dark["seconds"] = round(time.monotonic() - t_dark, 1)
    finally:
        # whatever happened, the ledger holds what finished and the project is
        # no longer marked as being pulled
        try:
            state.save_ledger()
        finally:
            home = sf_project_home(state, plan)
            status = sf_status_read()
            rec = status["projects"].setdefault(proj, {})
            rec.pop("pullPid", None)
            rec.update({"pulled": {"files": home["files"], "fits": home["fits"], "hours": home["hours"],
                                   "subs": home["subs"], "of": home["of"]},
                        "sourceRehashed": home["sourceRehashed"], "pulledAt": _utc_iso(),
                        "status": "pulled-awaiting-clear" if home["allHome"] else (rec.get("statusBeforePull") or "collecting")})
            rec.pop("statusBeforePull", None)
            if home["allHome"]:
                rec["pulledSignature"] = plan["signature"]
            if dark.get("files") or dark.get("copied"):
                status["darklibrary"] = {"files": dark["files"], "copied": dark["copied"], "kept": dark["kept"],
                                         "at": _utc_iso(), "folder": os.path.join(dest_root, "darklibrary")}
            sf_status_write(status)
            sf_archive_tally_quietly(state)     # 1.11.0: the page's columns and the home index, as fresh as the pull
    stopped = run["stopped"] or reread["stopped"] or dark.get("stopped")
    for rel, what in dark.get("problems") or []:
        problems.append((rel, what))
        warn(f"{rel}: {what}")
    if dark.get("files"):
        info(f"Dark library: {dark['copied']} file{'' if dark['copied'] == 1 else 's'} copied, {dark['kept']} "
             f"already here ({os.path.join(dest_root, 'darklibrary')}).")
    sf_say_source_check(reread, home)
    if copied:
        sf_write_receipt(state, plan, copied, home, complete=home["allHome"], now_utc=now_utc)
    if copied:
        sf_live_file_write(stage="shipping", force=True)
    shipped = ship_after_import(state) if copied else None
    if shipped is not True:
        state.publish_mirror()
        rebuild_projects_quietly(state)
    stats = None
    if copy_facts or reread.get("stats") or reread.get("later"):
        # the statistics Brett asked to see for every pull: said last, so they
        # are what is on the screen when it ends, and kept (the log, the status file)
        stats = {"project": proj, "at": _utc_iso(), "importer": VERSION, "roofOverride": facts.get("roofOverride"),
                 "copy": copy_facts,
                 "sourceCheck": reread.get("stats"), "sourceCheckLater": bool(reread.get("later")), "alreadyHome": n_home, "setAside": set_aside[0],
                 "maxActive": run.get("maxActive", 0), "workers": workers, "problems": len(problems),
                 "stopped": bool(stopped), "stoppedWhy": stopped or None,
                 "dark": {k: dark.get(k) for k in ("files", "copied", "bytes", "kept", "seconds") if k in dark},
                 "seconds": round(time.monotonic() - t_run, 1),
                 "startedLocal": started_local.strftime("%H:%M"), "finishedLocal": datetime.now().strftime("%H:%M")}
        sf_stats_say(stats)
        try:
            status = sf_status_read()
            status["projects"].setdefault(proj, {})["pullStats"] = stats
            sf_status_write(status)
        except OSError as e:
            debug(f"pull statistics not kept in the status file: {e}")
    if stopped:
        text = (f"{proj}: the pull stopped part way. {home['files']} of {home['of']} files are home and recorded. "
                f"Run it again to carry on from there."
                + ((f" It will start again once the roof has been closed for {STARFRONT_ROOF_CLOSED_HOURS} "
                    f"hour{'' if STARFRONT_ROOF_CLOSED_HOURS == 1 else 's'}" if STARFRONT_ROOF_CLOSED_HOURS > 0
                    else " It will start again once the roof is closed")
                   + (" and it is daytime at the site." if STARFRONT_DAYTIME_ONLY else ".")
                   if sf_stop_is_watch(stopped) and stopped != SF_STOP_WORDS else ""))
        error(text)
        notify_push("Starfront", text)
        notify(text, "Starfront")
    elif home["allHome"] and (copied or reread["proven"]):
        text = f"{proj} pulled and verified" if home["allProven"] else f"{proj} pulled; source check still to do"
        success(text + f" ({home['files']} files, {home['hours']:.1f} h).")
        notify_push("Starfront", text)
        notify(text, "Starfront")
    elif home["allHome"]:
        info(f"{proj}: everything on the telescope is already home ({home['files']} files, {home['hours']:.1f} h)."
             + ("" if home["allProven"] else " The source check is still to do."))
    if problems:
        text = (f"{proj}: {len(problems)} file{' needs' if len(problems) == 1 else 's need'} a look after the pull "
                f"(listed in the importer's output). Nothing on the telescope was changed.")
        warn(text)
        if not stopped:
            notify_push("Starfront", text)
            notify(text, "Starfront")
    return {"ok": not stopped and not problems, "project": proj, "copied": len(copied),
            "skipped": n_home, "problems": problems, "stopped": stopped, "home": home, "reread": reread,
            "maxActive": run.get("maxActive", 0), "drops": run.get("drops", 0), "dark": dark,
            "dest": plan["projectDir"], "shipped": shipped, "stats": stats}

def sf_pull_wants_all(name):
    """Is `--starfront-pull NAME` the word for every project ('all', in
    any case)? Not when the telescope really holds a project of that name."""
    if str(name or "").strip().lower() != "all":
        return False
    scan = _read_json_file(sf_state_path(SF_LAST_SCAN_FILE))
    return not any(isinstance(p, dict) and str(p.get("name") or "").strip().lower() == "all"
                   for p in (scan.get("projects") or []))

def sf_pull_all_line(name, r):
    """One project's line in the summary of --starfront-pull all."""
    home = r.get("home") if isinstance(r.get("home"), dict) else {}
    st = r.get("stats") if isinstance(r.get("stats"), dict) else {}
    c, k = st.get("copy") or {}, st.get("sourceCheck") or {}
    if r.get("dryRun") and "wouldRead" in r:
        return f"{r['wouldRead']:,} file{'' if r['wouldRead'] == 1 else 's'} would be read again from the telescope"
    if r.get("dryRun"):
        return (f"{r.get('wouldCopy', 0):,} file{'' if r.get('wouldCopy') == 1 else 's'}, {sf_size(r.get('bytes', 0))} "
                f"to bring home; {r.get('alreadyHome', 0):,} already home")
    if r.get("refused"):
        return "not pulled: " + str(r.get("reason") or "refused").rstrip(".")
    if r.get("stopped"):
        return (f"stopped part way: {home.get('files', 0):,} of {home.get('of', 0):,} files home "
                f"({str(r['stopped']).split(',')[0]})")
    if r.get("rehashOnly"):
        return (f"source check: {home.get('sourceRehashed', 0):,} of {home.get('of', 0):,} files proven"
                + ("" if r.get("ok") else "; some did not match (see above)"))
    if r.get("problems"):
        return f"{r.get('copied', 0):,} files copied; {len(r['problems'])} to look at (listed above)"
    proof = "pulled and verified" if home.get("allProven") else "pulled; source check still to do"
    if c.get("files"):
        rate = f", {sf_speed(c['bytesPerSecond'])}" if c.get("bytesPerSecond") else ""
        return f"{c['files']:,} file{'' if c['files'] == 1 else 's'}, {sf_size(c['bytes'])} in {sf_duration(c['seconds'])}{rate}: {proof}"
    if k.get("files"):
        return f"already home ({home.get('files', 0):,} files); source check done now: {proof}"
    return f"already home ({home.get('files', 0):,} files), {proof}"

def run_starfront_pull_all(dry_run=False, rehash_only=False, now=None):
    """--starfront-pull all [--dry-run] [--rehash-only] (1.10.5; Brett, 16
    Nov 2026: "I want to pull it all down"). Every project of the last scan
    that has subs, one after the other, the smallest first (so the most
    projects are safe soonest), each through run_starfront_pull with every
    guard of its own; a project already home costs one listing. The series
    stops at the first project that does not come through clean (refused,
    stopped part way, or a file to look at): what is wrong with the link,
    the hour or the roof for one is wrong for the next. Ends with one line
    per project. Returns {"ok", "all": True, "results": [...], ...}."""
    scan = _read_json_file(sf_state_path(SF_LAST_SCAN_FILE))
    projects = [p for p in (scan.get("projects") or []) if isinstance(p, dict) and p.get("name")]
    if not projects:
        return _sf_pull_refused("there is no scan to take the projects from. Run a scan first (--starfront-scan), "
                                "then pull.")
    todo = sorted((p for p in projects if p.get("status") != "stacks-only" and int(p.get("subs") or 0) > 0),
                  key=lambda p: (float(p.get("gb") or 0), int(p.get("subs") or 0), str(p["name"])))
    left_out = [str(p["name"]) for p in projects if p not in todo]
    if not todo:
        return _sf_pull_refused("the last scan found no project with saved subs, so there is nothing to pull.")
    names = [str(p["name"]) for p in todo]
    info(f"All projects, smallest first: {', '.join(names)}"
         + (f" (from the scan of {str(scan.get('scannedAt'))[:16].replace('T', ' ')} UTC)" if scan.get("scannedAt") else "")
         + (f". Left out, no saved subs: {', '.join(left_out)}." if left_out else "."))
    t0, results = time.monotonic(), []
    if not dry_run:
        _SF_LIVE_CTX.update({"series": True, "startedAt": _utc_iso(), "startedWall": time.time(), "of": len(names)})
    for i, name in enumerate(names):
        if not dry_run and i and sf_stop_requested():
            info(f"Stop was pressed: the series ends here, before {name}.")
            break
        print()
        info(f"Project {i + 1} of {len(names)}: {name}")
        r = run_starfront_pull(name, dry_run=dry_run, rehash_only=rehash_only, now=now, index=i + 1, of=len(names))
        results.append((name, r))
        nothing_home = rehash_only and r.get("refused") and str(r.get("reason") or "").startswith("nothing of ")
        if not r.get("ok") and not nothing_home:
            break
    done = [n for n, r in results if r.get("ok")]
    failed = next((n for n, r in results if not r.get("ok") and not (
        rehash_only and r.get("refused") and str(r.get("reason") or "").startswith("nothing of "))), None)
    not_started = names[len(results):]
    print()
    if dry_run:
        head = f"All projects, dry run: {len(done)} of {len(names)} passed every guard"
    elif rehash_only:
        head = f"All projects, the source check only: {len(done)} of {len(names)} done"
    else:
        head = f"All projects: {len(done)} of {len(names)} home and clean"
    info(head + (f"; stopped at {failed}" if failed else "") + ".")
    width = max(len(n) for n in names + ["Together"])
    for name, r in results:
        log(f"  {name.ljust(width)}   {sf_pull_all_line(name, r)}")
    for name in not_started:
        log(f"  {name.ljust(width)}   not started")
    if dry_run and not rehash_only:
        n_files = sum(int(r.get("wouldCopy") or 0) for _n, r in results)
        n_bytes = sum(int(r.get("bytes") or 0) for _n, r in results)
        est = ""
        v_copy, v_check = sf_last_speed()
        if v_copy and n_bytes:
            est = (f"; at the last pull's speed about {sf_duration(n_bytes / v_copy)} to copy"
                   + ("; the source check is left for later" if sf_source_check_later() else
                      f" and {sf_duration(n_bytes / (v_check or v_copy))} more for the source check"))
        log(f"  {'Together'.ljust(width)}   {n_files:,} file{'' if n_files == 1 else 's'}, {sf_size(n_bytes)} to bring home{est}")
    elif not rehash_only:
        copies = [(r.get("stats") or {}).get("copy") or {} for _n, r in results]
        n_files, n_bytes = sum(int(c.get("files") or 0) for c in copies), sum(int(c.get("bytes") or 0) for c in copies)
        log(f"  {'Together'.ljust(width)}   {n_files:,} file{'' if n_files == 1 else 's'}, {sf_size(n_bytes)} copied; "
            f"the whole run took {sf_duration(time.monotonic() - t0)}")
    ok = failed is None and not not_started
    if not dry_run and len(names) > 1:
        if ok and not rehash_only:
            text = f"All {len(names)} Starfront projects are home"
        elif ok:
            text = f"Source check done for all {len(names)} Starfront projects"
        else:
            text = (f"Starfront: {len(done)} of {len(names)} projects done; stopped at {failed}"
                    + (f", {len(not_started)} not started" if not_started else ""))
        notify_push("Starfront", text)
        notify(text, "Starfront")
    if not dry_run:
        _why = next((r for n, r in results if n == failed), {})
        sf_live_end(ok, head + (f"; stopped at {failed}" if failed else "")
                    + (f": {_why['reason']}" if _why.get("refused") and _why.get("reason") else "."),
                    project=failed, final=True, refused_for=_why.get("refusedFor"))
    return {"ok": ok, "all": True, "projects": names, "leftOut": left_out, "done": done, "failedAt": failed,
            "notStarted": not_started, "results": [dict(r, project=r.get("project") or n) for n, r in results]}

def sf_say_source_check(reread, home):
    """The source check's line, in plain words."""
    if reread["mismatch"]:
        warn(f"Source check: {len(reread['mismatch'])} file{'' if len(reread['mismatch']) == 1 else 's'} did not "
             f"read the same from the telescope a second time (set aside, see above).")
    if home["allProven"] and (reread["proven"] or not reread["already"]):
        success(f"Source check: all {home['of']} files read again from the telescope and matched.")
    elif home["allProven"]:
        info(f"Source check: already done for all {home['of']} files (nothing was read again).")
    elif reread["read"] is not None and reread["read"] != "unbuffered":
        info("Source check: this computer read the telescope's file through its own cache, so the second read "
             "proves nothing here and was not counted"
             + (" (the share would not allow a read past the cache)." if IS_WINDOWS
                else ". Only the Windows PC can read past the cache."))
    elif reread["stopped"]:
        info(f"Source check: stopped part way ({home['sourceRehashed']} of {home['of']} files proven). "
             f"Run --starfront-pull with --rehash-only to finish it.")
    elif home["of"]:
        info(f"Source check: {home['sourceRehashed']} of {home['of']} files proven. "
             f"Run --starfront-pull with --rehash-only to finish it.")

def _sf_rehash_only(state, plan, proj, dest_root, workers, dry_run, now_utc):
    """--rehash-only: the second read of the source by itself, for a
    project already home (it doubles the traffic, so it may run another day)."""
    before = sf_project_home(state, plan)
    if dry_run:
        info(f"Dry run: {before['files'] - before['sourceRehashed']} of {before['files']} files that are home would "
             f"be read again from the telescope. Nothing was read and nothing was changed.")
        return {"ok": True, "dryRun": True, "project": proj, "wouldRead": before["files"] - before["sourceRehashed"]}
    if not before["files"]:
        return _sf_pull_refused(f"nothing of {proj} is home yet, so there is nothing to check. Pull it first.")
    info(f"{proj}: the source check only; nothing is copied.")
    t_run, started_local = time.monotonic(), datetime.now()
    reread = sf_source_rehash(state, plan, dest_root, workers, keep_going=sf_pull_watcher(now_utc))
    state.save_ledger()
    home = sf_project_home(state, plan)
    status = sf_status_read()
    rec = status["projects"].setdefault(proj, {})
    rec.update({"pulled": {"files": home["files"], "fits": home["fits"], "hours": home["hours"], "subs": home["subs"],
                           "of": home["of"]},
                "sourceRehashed": home["sourceRehashed"]})
    if home["allHome"]:
        rec.update({"status": "pulled-awaiting-clear", "pulledSignature": plan["signature"]})
    elif rec.get("status") == "pulled-awaiting-clear":
        rec["status"] = "collecting"                         # a copy was set aside: no longer all home
    sf_status_write(status)
    sf_archive_tally_quietly(state)          # 1.11.1: the page's counts and the home index, after a check too
    sf_say_source_check(reread, home)
    state.publish_mirror()
    rebuild_projects_quietly(state)
    stats = None
    if reread.get("stats"):
        stats = {"project": proj, "at": _utc_iso(), "importer": VERSION, "rehashOnly": True, "copy": None,
                 "sourceCheck": reread["stats"], "workers": workers, "problems": len(reread["mismatch"]),
                 "stopped": bool(reread["stopped"]), "stoppedWhy": reread["stopped"] or None,
                 "seconds": round(time.monotonic() - t_run, 1),
                 "startedLocal": started_local.strftime("%H:%M"), "finishedLocal": datetime.now().strftime("%H:%M")}
        sf_stats_say(stats)
    if home["allProven"] and reread["proven"]:
        text = f"{proj} pulled and verified"
        notify_push("Starfront", text)
        notify(text, "Starfront")
    if reread["stopped"]:
        error(f"{proj}: the source check stopped part way ({reread['stopped']}). {home['sourceRehashed']} of "
              f"{home['of']} files are proven. Run it again to carry on.")
    return {"ok": not reread["stopped"] and not reread["mismatch"], "project": proj, "rehashOnly": True,
            "reread": reread, "home": home, "stopped": reread["stopped"], "stats": stats}

# ── the record: the `starfront` section and the unit card ────────────────────

def starfront_section(now=None):
    """The Observatory record's top-level `starfront` section, from the last
    scan, the roof log and the status file (DESIGN.md 'The record'). None
    when no scan has run here: then nothing is added and an old record
    stays as it was. Night dates are the site's."""
    scan = _read_json_file(sf_state_path(SF_LAST_SCAN_FILE))
    if scan.get("schema") != SF_SCAN_SCHEMA or not isinstance(scan.get("projects"), list):
        return None
    st = sf_status_read()
    tz = sf_zone()
    now_utc = now or _utc_now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    roof_rows = sf_roof_log()
    roof = {"state": None, "since": None, "readAt": None}
    if roof_rows:
        last = roof_rows[-1]
        roof = {"state": last.get("state"), "since": last.get("since"), "readAt": last.get("at")}
    projects = []
    for p in scan["projects"]:
        if not isinstance(p, dict):
            continue
        # Phase 2: what a pull has brought home, and where the project stands,
        # from the status file (a pull writes it; the scan file may be older)
        p = dict(p)
        sp = st["projects"].get(p.get("name"))
        sp = sp if isinstance(sp, dict) else {}
        pulled = sp.get("pulled") if isinstance(sp.get("pulled"), dict) else {}
        p["pulled"] = {"files": int(pulled.get("files") or 0), "hours": float(pulled.get("hours") or 0)}
        p["sourceRehashed"] = int(sp.get("sourceRehashed") or 0)
        p["pulledAt"] = sp.get("pulledAt")
        p.setdefault("flagNotes", {})
        if p.get("status") != "stacks-only":
            if sp.get("status") == "pulling" and pid_alive(sp.get("pullPid")):
                p["status"], p["eta"] = "pulling", None
            elif sp.get("status") == "pulled-awaiting-clear" and sp.get("pulledSignature") \
                    and sp.get("pulledSignature") == p.get("signature"):
                p["status"], p["eta"] = "pulled-awaiting-clear", None
            elif p.get("status") in ("pulling", "pulled-awaiting-clear"):
                # the scan file says so, but the status file no longer does
                tgt = float(p.get("targetHours") or 0)
                p["status"] = "ready" if tgt and float(p.get("hours") or 0) >= tgt else "collecting"
        projects.append(p)
    dev = st.get("device") if isinstance(st.get("device"), dict) else {}
    nights_log = []
    if tz is not None:
        captured = {}
        for p in projects:
            for n in p.get("nights") or []:
                if isinstance(n, dict) and isinstance(n.get("night"), str):
                    captured[n["night"]] = captured.get(n["night"], 0.0) + float(n.get("hours") or 0)
        nights = set(captured)
        for r in roof_rows:
            at = _parse_utc(r.get("at"))
            if at:
                nights.add(sf_night_of(at, tz))
        tonight = sf_night_of(now_utc, tz)
        keep = sorted(n for n in nights if _iso_ord(n) and _iso_ord(tonight) - _iso_ord(n) < 30)
        for n in keep:
            d = date.fromisoformat(n)
            start = datetime(d.year, d.month, d.day, 12, 0, tzinfo=tz)
            nights_log.append({"night": n, "darkHours": sf_dark_hours(n, tz),
                               "roofOpenHours": sf_roof_open_hours(roof_rows, start, start + timedelta(hours=24)),
                               "capturedHours": round(captured.get(n, 0.0), 2)})
    return {"camera": scan.get("camera") or STARFRONT_CAMERA, "site": STARFRONT_SITE,
            "timezone": scan.get("timezone") or STARFRONT_TZ,
            "scannedAt": scan.get("scannedAt"), "scanAge": _hours_since(scan.get("scannedAt")),
            "tunnel": {"up": bool(scan.get("tunnelUp")), "lastOk": st["tunnel"].get("lastOk"),
                       "mode": STARFRONT_VPN_MODE, "hold": sf_flag(SF_VPN_HOLD_FLAG)},
            "paused": sf_flag(SF_PAUSE_FLAG), "clock": scan.get("clock") or SF_CLOCK_NOTE,
            "storage": scan.get("storage") or {}, "roof": roof, "projects": projects,
            "nightsLog": nights_log, "darklibrary": scan.get("darklibrary") or {},
            "share": scan.get("share"), "incomplete": bool(scan.get("incomplete")),
            # Phase 2: which telescope the importer remembers, a wrong device seen
            # at its address, and the night the last daily scan was for
            "device": {"remembered": isinstance(dev.get("darkHash"), str) and not dev.get("acceptNext"),
                       "words": sf_device_words(dev) if isinstance(dev.get("darkHash"), str) else None,
                       "rememberedAt": dev.get("rememberedAt"),
                       "mismatchAt": (st.get("deviceMismatch") or {}).get("at")
                       if isinstance(st.get("deviceMismatch"), dict) else None},
            "dailyScanNight": st.get("dailyScanNight"),
            "darklibraryHome": st.get("darklibrary") if isinstance(st.get("darklibrary"), dict) else None}

def sf_unit_rows(section, sid, scope_name):
    """The Starfront projects as the (programme, {night: {hours, frames}})
    rows _obs_unit builds a card from, with dataset summaries whose state is
    capturing (collecting) or ready_to_process (ready) and a nextAction in
    DESIGN.md's words."""
    rows = []
    for p in section.get("projects") or []:
        if p.get("status") == "stacks-only":
            continue                    # the Seestar's own stacks with no subs: no hours, not a dataset
        status = "ready_to_process" if p.get("status") in ("ready", "pulled-awaiting-clear") else "capturing"
        hours, target = float(p.get("hours") or 0), float(p.get("targetHours") or 0)
        eta = p.get("eta") if isinstance(p.get("eta"), dict) else None
        if p.get("status") == "pulled-awaiting-clear":
            nxt = f"Home and checked · {hours:.1f} h · waiting for the clear"
            reason = f"pulled · {hours:.1f} h home from the Starfront Seestar"
        elif p.get("status") == "pulling":
            nxt = f"Being pulled now · {hours:.1f} of {target:g} h"
            reason = f"pulling · {hours:.1f} of {target:g} h on the Starfront Seestar"
        elif status == "ready_to_process":
            nxt = f"Ready to pull · {hours:.1f} of {target:g} h"
            reason = f"ready · {hours:.1f} of {target:g} h on the Starfront Seestar"
        else:
            nxt = f"Collecting · {hours:.1f} of {target:g} h" + \
                (f" · ready in about {eta['nights']} night{'s' if eta['nights'] != 1 else ''}" if eta else "")
            reason = f"collecting · {hours:.1f} of {target:g} h on the Starfront Seestar"
        ready_since = str(p.get("notifiedReadyAt") or "")[:10] or None if status == "ready_to_process" else None
        prog = {"tid": p.get("tid") or f"starfront:{p.get('name')}", "target": p.get("target"),
                "codes": list(p.get("codes") or []), "camera": scope_name, "scopeId": sid,
                "status": status, "stateWord": OBS_STATE_WORDS.get(status, status),
                "hours": round(hours, 2), "lights": int(p.get("subs") or 0), "nights": len(p.get("nights") or []),
                "firstNight": p.get("firstNight"), "lastNight": p.get("lastNight"),
                "readySince": ready_since, "reason": reason, "nextAction": nxt, "calMissing": False,
                "mosaic": bool(p.get("mosaic")), "starfront": True, "sfStatus": p.get("status"),
                "name": p.get("name"), "targetHours": target, "percent": p.get("percent"), "flags": list(p.get("flags") or [])}
        nights = {n["night"]: {"hours": float(n.get("hours") or 0), "frames": int(n.get("subs") or 0)}
                  for n in (p.get("nights") or []) if isinstance(n, dict) and isinstance(n.get("night"), str)}
        rows.append((prog, nights))
    return rows

def sf_unit_and_scope(section, contract, units, out_scopes, in_window, unit_rows=None):
    """The Starfront unit card and scope entry for the record. While no
    ledger rows resolve to the Starfront scope they are built from the scan
    alone and the card goes after the home S50 Pro's. Once a pull has
    written rows (Phase 2) the ordinary unit logic has already made a card
    and a scope from the ledger: then the card is rebuilt from both sources,
    so nothing still on the telescope drops off it. A project the telescope
    is still collecting (or that waits to be pulled, or is being pulled) is
    shown by the scan's facts; a project that is home is shown by its ledger
    rows, with its ledger hours. `unit_rows` are the record's (scope id,
    programme, nights) rows. Returns (units, scopes)."""
    if not section:
        return units, out_scopes
    entry = next((s for s in (contract.get("scopes") or []) if isinstance(s, dict)
                  and (s.get("match") or {}).get("camera") == section.get("camera")), None)
    sid = (entry or {}).get("id") or SF_UNIT_ID
    name = str((entry or {}).get("name") or str(section.get("camera") or "").replace("ZWO ", ""))
    colour = OBS_COLOURS.get(str((entry or {}).get("colour") or "").lower())
    have_unit = any(u.get("id") == sid for u in units)
    have_scope = any(s.get("id") == sid for s in out_scopes)
    if not section.get("projects") and not (have_unit or have_scope):
        return units, out_scopes                  # nothing on the telescope and nothing pulled: no card
    rows = sf_unit_rows(section, sid, name)
    me = {"id": sid, "name": name, "colour": colour}
    if have_unit or have_scope:
        ledger = [(prog, nights) for s_id, prog, nights in (unit_rows or []) if s_id == sid]
        live = [(prog, nights) for prog, nights in rows if prog.get("sfStatus") in ("collecting", "ready", "pulling")]
        live_tids = {prog.get("tid") for prog, _n in live}
        ledger_tids = {prog.get("tid") for prog, _n in ledger}
        kept = [(prog, nights) for prog, nights in ledger if prog.get("tid") not in live_tids]
        rest = [(prog, nights) for prog, nights in rows
                if prog.get("sfStatus") not in ("collecting", "ready", "pulling") and prog.get("tid") not in ledger_tids]
        unit = _obs_unit(sid, SF_UNIT_LABEL, name, "seestar", [me], {sid: kept + live + rest}, in_window)
        unit.update({"site": STARFRONT_SITE, "starfront": True, "short": "SF S50P"})
        units = [u for u in units if u.get("id") != sid]
        pos = next((i + 1 for i, u in enumerate(units) if u.get("id") == "S50P"), len(units))
        units = units[:pos] + [unit] + units[pos:]
        out_scopes = [dict(s, site=STARFRONT_SITE, starfront=True) if s.get("id") == sid else s for s in out_scopes]
        return units, out_scopes
    unit = _obs_unit(sid, SF_UNIT_LABEL, name, "seestar", [me], {sid: rows}, in_window)
    unit["site"] = STARFRONT_SITE
    unit["starfront"] = True
    unit["short"] = "SF S50P"                     # the card's tag: the contract id is too long on a phone
    pos = next((i + 1 for i, u in enumerate(units) if u.get("id") == "S50P"), len(units))
    units = units[:pos] + [unit] + units[pos:]
    nights = {}
    frames = 0
    for prog, nts in rows:
        frames += int(prog.get("lights") or 0)
        for nt, hf in nts.items():
            nights[nt] = nights.get(nt, 0.0) + hf["hours"]
    scope = {"camera": name, "id": sid, "frames": frames, "hours": round(sum(nights.values()), 1),
             "nights": len(nights), "bytes": int(sum(float(p.get("gb") or 0) for p in section["projects"]) * 1e9),
             "first": min(nights) if nights else None, "last": max(nights) if nights else None,
             "colour": colour, "order": next((i + 1 for i, s in enumerate(contract.get("scopes") or [])
                                              if isinstance(s, dict) and s.get("id") == sid), 99),
             "kind": "seestar", "active": any(in_window(nt) for nt in nights),
             "lastOut": max(nights) if nights else None, "site": STARFRONT_SITE, "starfront": True}
    return units, out_scopes + [scope]

# ── the Starfront page (1.11.0) ─────────────────────────────────────────────
# One page in the panel for the hosted telescope: what is on it, what is home,
# what is on the archive and checked there, what to do with each project, the
# pull running now and the last pulls. The panel never loads the ledger for
# it: the ship (and so every pull, which ships) counts the Starfront ledger
# rows per Seestar project into starfront-status.json (sf_archive_tally), and
# starfront_page_doc() joins small files only.

def sf_row_blocked(e):
    """Is this ledger row still held back by a mismatch found when its file
    was read again from the telescope? The mark is carried onto a copy
    fetched afresh; it stops counting once that copy has itself been read
    again from the telescope and matched, and been read back on the archive."""
    if not e.get("clearBlocked"):
        return False
    return not (e.get("verifiedAtImport") and e.get("sourceRehashed") and e.get("sourceSha256") == e.get("sha256")
                and e.get("archiveVerifiedAt"))

def sf_archive_tally(state, write=True):
    """{project: {home, sourceChecked, shipped, verified, clearBlocked,
    stackJpgs, display}} from this computer's Starfront ledger rows: every
    file the pull brings home counts, a stack's JPG included (1.11.1), and
    `clearBlocked` counts only the rows a mismatch still holds back. With
    write, kept per project in the status file as `archive` with the time,
    beside the home index ({path on the telescope: [size, mtimeNs]} of every
    file home and not held back). Nothing is written with no Starfront rows."""
    if not getattr(state, "ledger", None):
        return {}
    out, home_index = {}, {}
    for key, e in (state.ledger.get("files") or {}).items():
        if not isinstance(e, dict) or e.get("camera") != STARFRONT_CAMERA:
            continue
        rel = str(key).split("|cam=")[0]
        blocked = sf_row_blocked(e)
        if e.get("verifiedAtImport") and not blocked and isinstance(e.get("size"), int):
            home_index[rel] = [e["size"], e.get("cameraMtimeNs") if isinstance(e.get("cameraMtimeNs"), int) else None]
        parts = rel.split("/")
        if len(parts) < 3 or parts[0] != "MyWorks":
            continue
        proj = sf_project_folder(parts[1])[0]
        if not proj:
            continue
        t = out.setdefault(proj, {"home": 0, "sourceChecked": 0, "shipped": 0, "verified": 0, "clearBlocked": 0,
                                  "stackJpgs": 0, "display": None})
        if e.get("displayName") and not t["display"]:
            t["display"] = e["displayName"]
        if e.get("sourceType") == "stack-jpg":
            t["stackJpgs"] += 1
        if e.get("verifiedAtImport"):
            t["home"] += 1
        if e.get("sourceRehashed") and e.get("sourceSha256") == e.get("sha256"):
            t["sourceChecked"] += 1
        if e.get("archiveLocation"):
            t["shipped"] += 1
        if e.get("archiveVerifiedAt"):
            t["verified"] += 1
        if blocked:
            t["clearBlocked"] += 1
    if write and out:
        st = sf_status_read()
        at = _utc_iso()
        for proj, t in out.items():
            st["projects"].setdefault(proj, {})["archive"] = {**t, "at": at}
        sf_status_write(st)
        _write_json_file(sf_state_path(SF_HOME_INDEX), {"schema": "starfront-home/2", "at": at, "files": home_index})
    return out

def sf_archive_tally_quietly(state):
    """The tally, never in the way of the ship that asked for it."""
    try:
        sf_archive_tally(state)
    except Exception as e:                  # a page's numbers are a courtesy; the ship is the work
        debug(f"the Starfront archive tally was not kept: {e}")

def sf_on_seestar(inv, home):
    """{project: {files, bytes, notHome, notHomeBytes}} from the last scan's
    inventory: the files a pull brings home (every .fit, and a stack's JPG),
    each looked up by path, size and time in the home index. notHome is None
    when there is no home index yet. Pure."""
    stems = {rel.rsplit(".", 1)[0] for rel, e in inv.items()
             if isinstance(e, dict) and e.get("kind") == "fit" and e.get("part") == "stacks"}
    out = {}
    for rel, e in inv.items():
        if not isinstance(e, dict) or not e.get("project"):
            continue
        kind = e.get("kind")
        if not (kind == "fit" or (kind == "jpg" and e.get("part") == "stacks" and rel.rsplit(".", 1)[0] in stems)):
            continue
        t = out.setdefault(e["project"], {"files": 0, "bytes": 0, "notHome": 0 if home is not None else None,
                                          "notHomeBytes": 0})
        size = int(e.get("size") or 0)
        t["files"] += 1
        t["bytes"] += size
        if home is not None and not sf_home_has(home, rel, size, e.get("mtimeNs")):
            t["notHome"] += 1
            t["notHomeBytes"] += size
    return out

_SF_ON_CACHE = {"sig": None, "value": None}

def sf_on_seestar_cached():
    """sf_on_seestar for the files in the state folder, worked out again only
    when the inventory or the home index has changed (the panel asks often)."""
    paths = (sf_state_path(SF_INVENTORY_FILE), sf_state_path(SF_HOME_INDEX))
    sig = []
    for pth in paths:
        try:
            st_ = os.stat(pth)
            sig.append((st_.st_mtime_ns, st_.st_size))
        except OSError:
            sig.append(None)
    if _SF_ON_CACHE["sig"] == sig and _SF_ON_CACHE["value"] is not None:
        return _SF_ON_CACHE["value"]
    inv = _read_json_file(paths[0])
    inv = inv.get("entries") if inv.get("schema") == SF_INVENTORY_SCHEMA and isinstance(inv.get("entries"), dict) else None
    home = sf_home_index_read()
    value = (sf_on_seestar(inv, home) if inv is not None else None, home is not None)
    _SF_ON_CACHE.update({"sig": sig, "value": value})
    return value

def sf_scan_fresh(scan_at, now_utc):
    """May "Safe to delete" rest on this scan? Yes when it is under an hour
    old, or when the sun has been up at the site at every moment from the
    scan until now: the telescope cannot have taken a frame since. A scan
    from before the last night, or from before dawn, is not enough (the
    Seestar adds to a project night after night; found by review, 28 Nov
    2026: Safe was being said on yesterday's look at the telescope)."""
    at = _parse_utc(scan_at)
    if at is None:
        return False
    age = (now_utc - at).total_seconds()
    if age < 0:
        return False
    if age <= 3600:
        return True
    if age > 86400:
        return False
    t = at
    while t <= now_utc:
        if sf_sun_altitude(STARFRONT_LAT, STARFRONT_LON, t) <= 0:
            return False
        t += timedelta(minutes=10)
    return sf_sun_altitude(STARFRONT_LAT, STARFRONT_LON, now_utc) > 0

# ── the roof and the sky, for the page (1.11.5) ─────────────────────────────
def sf_roof_spans(rows, start, end, cap_minutes=45):
    """The roof's state over [start, end] from the log's readings, as spans
    [{"from", "to", "state"}] (ISO, UTC), oldest first. A reading says the
    state at its own time AND, in `since`, when the roof last moved (the
    file's own date), so the state is known from max(since, the reading
    before) up to the reading; after a reading it is trusted for
    cap_minutes (the watch reads every 20), then unknown until the next.
    Pure."""
    pts = []
    for r in rows:
        at = _parse_utc(r.get("at"))
        if at is None or r.get("state") not in ("open", "closed"):
            continue
        since = _parse_utc(r.get("since"))
        pts.append((at, r["state"], since if since is not None and since <= at else None))
    pts.sort(key=lambda x: x[0])
    spans = []
    def add(a, b, state):
        a, b = max(a, start), min(b, end)
        if b <= a:
            return
        if spans and spans[-1][2] == state and spans[-1][1] >= a:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            if spans and spans[-1][1] > a:           # never overlap: the later knowledge wins
                spans[-1][1] = a
                if spans[-1][1] <= spans[-1][0]:
                    spans.pop()
            spans.append([a, b, state])
    cap = timedelta(minutes=cap_minutes)
    prev_at = None
    for i, (at, state, since) in enumerate(pts):
        begin = since if since is not None else at
        if prev_at is not None and begin < prev_at and since is not None:
            # the roof has not moved since before the last reading: one unbroken state
            begin = prev_at if pts[i - 1][1] == state else since
        if prev_at is not None and begin > prev_at:
            # what was true after the reading before, up to its cap, then not known
            add(prev_at, min(prev_at + cap, begin), pts[i - 1][1])
            if prev_at + cap < begin:
                add(prev_at + cap, begin, "unknown")
        add(begin, at, state)
        prev_at = at
    if pts:
        last_at, last_state = pts[-1][0], pts[-1][1]
        add(last_at, min(last_at + cap, end), last_state)
        if last_at + cap < end:
            add(last_at + cap, end, "unknown")
        if spans and spans[0][0] > start:
            spans.insert(0, [start, spans[0][0], "unknown"])
    else:
        spans = [[start, end, "unknown"]]
    return [{"from": _utc_iso(a), "to": _utc_iso(b), "state": st_} for a, b, st_ in spans if b > a]

def sf_sun_events(start, end, lat=None, lon=None, step_minutes=5):
    """When the sun crosses the horizon at the site between two aware UTC
    times: [(time, "sunrise"|"sunset")], to the minute. Pure."""
    lat = STARFRONT_LAT if lat is None else lat
    lon = STARFRONT_LON if lon is None else lon
    out, t, step = [], start, timedelta(minutes=step_minutes)
    up = sf_sun_altitude(lat, lon, t) > 0
    while t < end:
        nxt = min(t + step, end)
        now_up = sf_sun_altitude(lat, lon, nxt) > 0
        if now_up != up:
            a, b = t, nxt
            while (b - a).total_seconds() > 60:
                mid = a + (b - a) / 2
                if (sf_sun_altitude(lat, lon, mid) > 0) == up:
                    a = mid
                else:
                    b = mid
            out.append((b.replace(second=0, microsecond=0), "sunrise" if now_up else "sunset"))
            up = now_up
        t = nxt
    return out

def sf_sky_doc(now_utc, hours=24):
    """The roof and the site's sky for the Starfront page: the roof now and
    since when, its spans over the last `hours`, the nights in that window,
    day or night now and the next sunrise or sunset. Small files only."""
    start = now_utc - timedelta(hours=hours)
    rows = [r for r in sf_roof_log(limit=2000)
            if (_parse_utc(r.get("at")) or start) >= start - timedelta(hours=6)]
    last = rows[-1] if rows else {}
    events = sf_sun_events(start, now_utc)
    up_at_start = sf_sun_altitude(STARFRONT_LAT, STARFRONT_LON, start) > 0
    nights, t0, up = [], start, up_at_start
    for at, kind in events:
        if not up:
            nights.append({"from": _utc_iso(t0), "to": _utc_iso(at)})
        t0, up = at, kind == "sunrise"
    if not up:
        nights.append({"from": _utc_iso(t0), "to": _utc_iso(now_utc)})
    ahead = sf_sun_events(now_utc, now_utc + timedelta(hours=26))
    alt = sf_sun_altitude(STARFRONT_LAT, STARFRONT_LON, now_utc)
    return {"place": STARFRONT_PLACE, "tz": STARFRONT_TZ, "building": STARFRONT_BUILDING,
            "from": _utc_iso(start), "to": _utc_iso(now_utc),
            "night": alt <= 0, "sunAltitude": round(alt, 1),
            "next": {"kind": ahead[0][1], "at": _utc_iso(ahead[0][0])} if ahead else None,
            "nights": nights,
            "roof": {"state": last.get("state"), "at": last.get("at"),
                     "since": last.get("since") if last.get("state") in ("open", "closed") else None,
                     "why": last.get("why")},
            "spans": sf_roof_spans(rows, start, now_utc),
            "waitForRoof": bool(STARFRONT_WAIT_FOR_ROOF)}

def run_starfront_roof(now=None):
    """--starfront-roof: read the roof once, now, and say it (1.11.5: the
    page's 'Check now', and its own check every few minutes while it is
    open). Read only, as the watch reads it. True when the roof was read."""
    now_utc = now or _sf_now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    tun = ensure_tunnel()
    if not tun["up"]:
        warn(f"The roof was not read: the tunnel to Starfront is down ({tun['reason']}).")
        return False
    roof = read_roof(now=now_utc)
    if roof["state"] not in ("open", "closed"):
        warn(f"The roof could not be read ({roof.get('why') or 'its file says neither open nor closed'}).")
        return False
    since = _parse_utc(roof.get("since"))
    tz = sf_zone()
    when = (f" since {since.astimezone(tz).strftime('%H:%M')} at the site" if since is not None and tz is not None else "")
    info(f"The B{STARFRONT_BUILDING} roof is {roof['state'].upper()}{when}.")
    return True

def sf_page_verdict(name, on, rec, live, ctx=None):
    """(key, words, action, note) for one project on the Starfront page.
    `on`: {files, notHome, status} for a project the last scan found, None
    for one no longer on the telescope. ctx: fresh (may Safe rest on the last
    scan), mismatchAt (a different device answered), needSource. key: pulling,
    check, stale, more, not-pulled, shipping, waiting, source, safe, stacks,
    gone; action: pull, check or scan when that button belongs on the row.

    Safe is said only when every file the last scan saw in the project is
    home by its path, size and time; every file of the project that is home
    has been read back on the archive; no mismatch holds a file back; the
    telescope the importer knows answered; and it cannot have taken a frame
    since the scan."""
    ctx = ctx or {}
    rec = rec if isinstance(rec, dict) else {}
    ar = rec.get("archive") if isinstance(rec.get("archive"), dict) else {}
    pulled = rec.get("pulled") if isinstance(rec.get("pulled"), dict) else {}
    home, shipped, verified = int(ar.get("home") or 0), int(ar.get("shipped") or 0), int(ar.get("verified") or 0)
    src, blocked = int(ar.get("sourceChecked") or 0), int(ar.get("clearBlocked") or 0)
    s = lambda n: "" if n == 1 else "s"
    if isinstance(live, dict) and live.get("running") and live.get("project") == name:
        return "pulling", "Being pulled now", None, ""
    have_index = ctx.get("haveIndex", True)
    pulled_n = int(pulled.get("files") or 0)
    if on is None:
        if not home and not have_index:
            # nothing has been counted yet (the first hours after 1.11.0 was installed): never "it never came home"
            if pulled_n:
                return "gone", (f"No longer on the Seestar · {pulled_n:,} file{s(pulled_n)} were pulled; not counted "
                                f"file by file yet (the next pull or archive copy counts them)"), None, ""
            return "gone", "No longer on the Seestar · not counted yet whether it came home", None, ""
        if not home:
            return "gone", "No longer on the Seestar · the importer never brought it home", None, ""
        if verified >= home:
            return "gone", (f"No longer on the Seestar · the {home:,} file{s(home)} the importer brought home "
                            f"{'is' if home == 1 else 'are all'} on the archive and read back there"), None, ""
        return "gone", (f"No longer on the Seestar · {verified:,} of the {home:,} files the importer brought home "
                        f"are read back on the archive so far"), None, ""
    if blocked:
        return ("check", f"{blocked} file{s(blocked)} did not match when read again from the telescope: read the "
                         f"project again from the telescope before deleting anything", "check", "")
    if ctx.get("mismatchAt"):
        return ("stale", "A different device answered at the telescope's address: scan again before deleting "
                         "anything", "scan", "")
    not_home, files = on.get("notHome"), int(on.get("files") or 0)
    stacks_only = on.get("status") == "stacks-only"
    if not_home is None:
        # no file-by-file count yet: say so, and never that it is all home. One thing can still be
        # said for certain: more files on the telescope than were ever home means some are not home.
        base = max(home, pulled_n)
        if base and files > base and not stacks_only:
            more = files - base
            return ("more", f"At least {more:,} file{s(more)} not home yet", "pull",
                    "a rough count: the file-by-file count comes with the next pull or archive copy")
        if base:
            return ("uncounted", "Pulled before. Not counted file by file yet: the next pull or archive copy "
                                 "(09:30 and 21:30) counts it", None, "")
        if stacks_only:
            return "stacks", "Only the Seestar's own stacked pictures are here: nothing to pull", None, ""
        return "not-pulled", "Not pulled yet", "pull", ""
    if not_home > 0:
        if stacks_only:
            return ("stacks", "Only the Seestar's own stacked pictures are left, and they are not home (a pull needs "
                              "saved subs)", None, "")
        if not_home >= files:
            return "not-pulled", "Not pulled yet", "pull", ""
        return "more", f"{not_home:,} file{s(not_home)} not home yet", "pull", ""
    if not files:
        return "stacks", "Nothing here to pull", None, ""
    if shipped < home:
        return "shipping", "Home: waiting to be filed into the archive (09:30 and 21:30, or the next pull)", None, ""
    if verified < home:
        return "waiting", "Home and on the archive: waiting for the night check to read it back there", None, ""
    if ctx.get("needSource") and src < home:
        return ("source", "Home and read back on the archive: read it again from the telescope before deleting",
                "check", "")
    if not ctx.get("fresh"):
        return "stale", "Home and read back on the archive. Scan again before deleting", "scan", ""
    return ("safe", "Safe to delete in the Seestar app", None,
            "" if src >= home else "not read a second time from the telescope")

def starfront_page_doc(now=None):
    """Everything the panel's Starfront page shows, from small files only:
    the last scan and its inventory, the home index, the status file (with
    the archive tallies), the roof and its override, the remembered
    telescope, the live file, the last pulls."""
    now_utc = now or _sf_now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    scan = _read_json_file(sf_state_path(SF_LAST_SCAN_FILE))
    scan = scan if scan.get("schema") == SF_SCAN_SCHEMA else {}
    st = sf_status_read()
    live = sf_live_read()
    roof_rows = sf_roof_log(limit=1)
    by_scan = {str(p.get("name")): p for p in (scan.get("projects") or []) if isinstance(p, dict) and p.get("name")}
    recs = st.get("projects") if isinstance(st.get("projects"), dict) else {}
    on_all, have_index = sf_on_seestar_cached()
    mismatch_at = (st.get("deviceMismatch") or {}).get("at") if isinstance(st.get("deviceMismatch"), dict) else None
    fresh = sf_scan_fresh(scan.get("scannedAt"), now_utc) if scan else False
    ctx = {"fresh": fresh, "mismatchAt": mismatch_at, "needSource": STARFRONT_SAFE_NEEDS_SOURCE_CHECK,
           "haveIndex": bool(have_index)}
    names = list(by_scan) + [n for n, r in recs.items() if n not in by_scan and isinstance(r, dict)
                             and (r.get("pulled") or r.get("archive"))]
    rows = []
    for name in names:
        sp = by_scan.get(name)
        rec = recs.get(name) if isinstance(recs.get(name), dict) else {}
        ar = rec.get("archive") if isinstance(rec.get("archive"), dict) else {}
        loss = rec.get("notHomeLoss") if isinstance(rec.get("notHomeLoss"), dict) else {}
        on = None
        if sp is not None:
            t = (on_all or {}).get(name) if on_all is not None else None
            if t is None:
                # no inventory row for it: the scan's own counts, and nothing known file by file
                t = {"files": int(sp.get("subs") or 0) + int(sp.get("stacks") or 0) + int(sp.get("panels") or 0),
                     "bytes": int(float(sp.get("gb") or 0) * 1e9), "notHome": None, "notHomeBytes": 0}
            on = {"files": t["files"], "gb": round(t["bytes"] / 1e9, 2), "notHome": t["notHome"],
                  "notHomeGb": round(t["notHomeBytes"] / 1e9, 2), "status": sp.get("status"),
                  "subs": int(sp.get("subs") or 0), "hours": sp.get("hours"), "targetHours": sp.get("targetHours"),
                  "lastNight": sp.get("lastNight"), "nights": len(sp.get("nights") or [])}
        key, words, action, note = sf_page_verdict(name, on, rec, live, ctx)
        rows.append({
            "name": name, "display": ar.get("display") or (sp or {}).get("target") or name, "onSeestar": on,
            "home": int(ar.get("home") or 0), "sourceChecked": int(ar.get("sourceChecked") or 0),
            "shipped": int(ar.get("shipped") or 0), "verified": int(ar.get("verified") or 0),
            "archiveAt": ar.get("at"), "pulledAt": rec.get("pulledAt"),
            "lost": int(loss.get("lost") or 0), "lostAt": loss.get("at"),
            "verdict": key, "words": words, "action": action, "note": note})
    order = {"pulling": 0, "check": 1, "more": 2, "not-pulled": 3, "uncounted": 4, "shipping": 4, "waiting": 5,
             "source": 6, "stale": 7, "safe": 8, "stacks": 9, "gone": 10}
    rows.sort(key=lambda r: (order.get(r["verdict"], 5), str(r["name"]).lower()))
    on_rows = [r for r in rows if r["onSeestar"]]
    summary = {
        "safe": sum(1 for r in on_rows if r["verdict"] == "safe"),
        "safeGb": round(sum(r["onSeestar"]["gb"] for r in on_rows if r["verdict"] == "safe"), 1),
        "todo": sum(1 for r in on_rows if r["verdict"] in ("more", "not-pulled", "pulling", "check")),
        "todoGb": round(sum((r["onSeestar"]["notHomeGb"] if r["onSeestar"]["notHome"] is not None else r["onSeestar"]["gb"])
                            for r in on_rows if r["verdict"] in ("more", "not-pulled", "pulling", "check")), 1),
        "waiting": sum(1 for r in on_rows if r["verdict"] in ("shipping", "waiting", "source", "stale")),
        "uncounted": sum(1 for r in on_rows if r["verdict"] == "uncounted"),
        "lost": sum(r["lost"] for r in rows)}
    pulls = []
    for r in reversed(sf_pulls_log(limit=10)):
        c = r.get("copy") if isinstance(r.get("copy"), dict) else {}
        sc = r.get("sourceCheck") if isinstance(r.get("sourceCheck"), dict) else {}
        pulls.append({"at": r.get("at"), "project": r.get("project"), "files": c.get("files"), "of": c.get("of"),
                      "bytes": c.get("bytes"), "rate": c.get("bytesPerSecond"),
                      "drops": int(c.get("drops") or 0) + int(sc.get("drops") or 0), "problems": r.get("problems"),
                      "stopped": r.get("stopped"), "stoppedWhy": r.get("stoppedWhy"),
                      "byUser": r.get("stoppedWhy") == SF_STOP_WORDS,
                      "check": ("later" if r.get("sourceCheckLater") else ("done" if sc.get("files") else None)),
                      "rehashOnly": bool(r.get("rehashOnly")), "roofOverride": r.get("roofOverride"),
                      "seconds": r.get("seconds")})
    roof = roof_rows[-1] if roof_rows else {}
    closed_h = None
    if roof.get("state") == "closed":
        try:
            tz = sf_zone()
            closed_h = sf_roof_closed_hours(roof, now_utc, tz) if tz else None
        except Exception as e:              # the page shows 'closed' without the hours
            debug(f"roof hours not worked out for the page: {e}")
    return {"schema": "starfront-page/2", "now": _utc_iso(now_utc), "configured": bool(STARFRONT_SHARE),
            "camera": STARFRONT_CAMERA, "building": STARFRONT_BUILDING,
            "scan": {"at": scan.get("scannedAt"), "fresh": fresh, "storage": scan.get("storage"),
                     "changes": scan.get("changes"), "files": scan.get("files"),
                     "incomplete": scan.get("incomplete")} if scan else None,
            "haveIndex": bool(have_index), "summary": summary,
            "tunnel": st.get("tunnel") or {},
            "roof": {"state": roof.get("state"), "at": roof.get("at"), "since": roof.get("since"),
                     "closedHours": round(closed_h, 1) if isinstance(closed_h, (int, float)) else None},
            "override": sf_roof_override(now_utc),
            "sky": sf_sky_doc(now_utc), "waitForRoof": bool(STARFRONT_WAIT_FOR_ROOF),
            "sourceCheck": STARFRONT_SOURCE_CHECK, "safeNeedsSource": STARFRONT_SAFE_NEEDS_SOURCE_CHECK,
            "device": sf_device_words(st.get("device")) if sf_device_remembered(st) else None,
            "deviceRememberedAt": (st.get("device") or {}).get("rememberedAt") if isinstance(st.get("device"), dict) else None,
            "deviceMismatchAt": mismatch_at,
            "darklibrary": st.get("darklibrary"), "live": live, "pulls": pulls, "projects": rows}

def starfront_panel_status():
    """What the panel's Starfront line shows: the last scan and its age, the
    tunnel's last good time, the roof, the flags."""
    scan = _read_json_file(sf_state_path(SF_LAST_SCAN_FILE))
    st = sf_status_read()
    rows = sf_roof_log(limit=1)
    return {"configured": bool(STARFRONT_SHARE), "share": STARFRONT_SHARE,
            "lastScan": scan.get("scannedAt") if scan.get("schema") == SF_SCAN_SCHEMA else None,
            "scanAge": _hours_since(scan.get("scannedAt")) if scan.get("schema") == SF_SCAN_SCHEMA else None,
            "projects": len(scan.get("projects") or []) if scan.get("schema") == SF_SCAN_SCHEMA else 0,
            "tunnelLastOk": st["tunnel"].get("lastOk"), "tunnelReason": st["tunnel"].get("lastReason"),
            "vpnMode": STARFRONT_VPN_MODE, "hold": sf_flag(SF_VPN_HOLD_FLAG), "paused": sf_flag(SF_PAUSE_FLAG),
            "roof": rows[-1].get("state") if rows else None, "roofReadAt": rows[-1].get("at") if rows else None,
            "storage": scan.get("storage") if scan.get("schema") == SF_SCAN_SCHEMA else None,
            # Phase 2: the telescope remembered, the last daily scan, a pull under way
            "device": sf_device_words(st.get("device")) if sf_device_remembered(st) else None,
            "deviceMismatchAt": (st.get("deviceMismatch") or {}).get("at") if isinstance(st.get("deviceMismatch"), dict) else None,
            "dailyScanNight": st.get("dailyScanNight"), "pulling": sf_pull_running(st),
            # 1.11.0: the live file, for the Starfront page's bar (read every second by the panel)
            "live": sf_live_read()}


def run_projects(state, extra_ledgers=(), dry_run=False):
    """--projects: rebuild projects.json and observatory.json (the Observatory's
    dataset, from the same pass). Safe to repeat; writes nothing else.
    A ledger that can't be read writes nothing: an empty list must never
    replace a good one."""
    if getattr(state, "ledger_corrupt", False):
        error("The ledger can't be read, so projects.json was left as it is.")
        return None
    out = os.path.join(STATE_DIR, "projects.json")
    if state.ledger is None:
        # a computer that has not imported yet: its own sessions are none, and
        # the list comes from the other computer's snapshot
        warn("This computer has no ledger yet (nothing has been imported here): "
             "only the other computer's sessions can be listed.")
    extra, names = projects_inputs(state, extra_ledgers)
    collect = {}
    previous = _read_json_file(out) if os.path.isfile(out) else {}
    doc = build_projects(state, extra_ledgers=extra, custom_names=names, collect=collect,
                         previous=previous or None)      # §6.1: states kept when an input is unreadable
    if not doc["sources"]["rows"] and previous.get("projects"):
        warn("No ledger rows could be read from this computer or from the other computer's "
             "snapshot on the archive; projects.json was left as it is.")
        return None
    had_snapshot = bool((previous.get("sources") or {}).get("snapshots"))
    got_snapshot = any(m.get("rows") for m in doc["sources"]["snapshots"])
    if had_snapshot and not got_snapshot and not extra_ledgers and not dry_run:
        warn("The other computer's record on the archive wasn't read this time (is the archive "
             "connected?), so the list would lose its sessions; projects.json was left as it is.")
        return None
    counts, n_ds = {}, 0
    for p in doc["projects"]:
        for e in p["datasets"]:
            n_ds += 1
            counts[e["status"]] = counts.get(e["status"], 0) + 1
    bits = [f"{counts.get(k, 0)} {k.replace('_', ' ')}" for k in
            ("ready_to_process", "in_progress", "capturing", "done") if counts.get(k)]
    info(f"{len(doc['projects'])} objects, {n_ds} datasets (an object on one scope): "
         + (", ".join(bits) or "nothing yet"))
    sc = doc.get("state_counts") or {}
    info("States: " + " · ".join([f"{sc.get('capturing', 0)} still capturing",
                                  f"{sc.get('ready_to_process', 0)} ready to process",
                                  f"{sc.get('in_progress', 0)} finish it", f"{sc.get('done', 0)} done",
                                  f"{sc.get('sample', 0)} sample" + ("" if sc.get("sample", 0) == 1 else "s")]))
    for w in doc["warnings"]:
        warn(w)
    if dry_run:
        info(f"Dry run: {out} was not written.")
        return doc
    _confine(out, "--projects")
    _atomic_write_json(out, doc)
    # the Observatory's dataset, from the same pass: the two views never disagree
    obs_out = os.path.join(STATE_DIR, "observatory.json")
    _confine(obs_out, "--projects")
    _atomic_write_json(obs_out, observatory_from(doc, collect, state, pending=read_scan_summary(),
                                                 starfront=starfront_section()))
    success(f"Wrote {out} and observatory.json")
    # The mirror copy, only into a mirror this computer has already claimed
    # (publish_mirror claims; this never does — one writer per folder)
    ok, owner = mirror_owner_ok(MIRROR_DIR)
    if ok and isinstance(owner, dict) and owner.get("id") == machine_id():
        try:
            mpath = os.path.join(MIRROR_DIR, "projects.json")
            _confine(mpath, "--projects mirror")
            _atomic_write_json(mpath, doc)
        except OSError:
            pass
    if publish_phone():                                   # 1.7.6
        info("Phone copy refreshed (the AstroLog app's iCloud folder).")
    return doc

def main():
    global VERBOSE
    p = argparse.ArgumentParser(description="BrettjoAstro FITS Importer — backup-first (ASIAir + Seestar)")
    p.add_argument("--targets", nargs="+", metavar="NAME",
                   help="import only these targets (camera folder names)")
    p.add_argument("--pick", action="store_true")
    p.add_argument("--menu", action="store_true")
    p.add_argument("--export-settings", nargs="?", const="", metavar="FILE",
                   help="write this computer's settings (names, never-import list, "
                        "equipment, portable config — NOT the ledger) to a file to "
                        "carry to your other computer (default: Desktop)")
    p.add_argument("--import-settings", metavar="FILE",
                   help="merge settings exported on another computer (adds what is "
                        "missing, never overwrites; --dry-run to preview)")
    p.add_argument("--version", action="version",
                   version=f"BrettjoAstro FITS Importer {VERSION} ({PLATFORM})")
    p.add_argument("--app-owner", action="store_true",
                   help="who runs this computer's importer: prints 'app PATH' (exit 0), "
                        "'web' (exit 1) or 'stale PATH' (exit 2)")
    p.add_argument("--archive-stale", action="store_true",
                   help="with --app-owner: rename a stale owner record aside (never deleted)")
    p.add_argument("--status", action="store_true",
                   help="one line: everything safe, or how many frames are only on this "
                        "computer (--json for the details; no lock, no camera)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--scan-only", action="store_true")
    p.add_argument("--report", action="store_true")
    p.add_argument("--reconcile", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--deep", action="store_true")
    p.add_argument("--baseline", action="store_true")
    p.add_argument("--unbaseline", metavar="NAME")
    p.add_argument("--restore-ledger", action="store_true")
    p.add_argument("--dashboard", action="store_true",
                   help="regenerate and open the status page (no camera needed)")
    p.add_argument("--refresh-metadata", action="store_true",
                   help="back-fill ledger metadata from filenames/FITS (safe, repeatable)")
    p.add_argument("--ship", action="store_true",
                   help="file verified frames into the archive on the PC over the mounted share "
                        "(no camera needed; safe to repeat; --dry-run lists only)")
    p.add_argument("--adopt-archive", action="store_true",
                   help="frames this computer imported that reached the archive without a ship "
                        "(moved there by hand): record them in the ledger with proof from the PC's "
                        "inventory hashes; a dry run unless --apply (1.7.3)")
    p.add_argument("--apply", action="store_true",
                   help="with --adopt-archive: write the ledger; with --rejoin-verify: do the join; "
                        "with --rebuild-verify: queue the copies and clear the alarm")
    p.add_argument("--capture-state", nargs=2, metavar=("DATASET", "STATE"),
                   help="say that a dataset is ready to process now (complete), still capturing (open) or back to "
                        "the rule (auto); DATASET is its 'TARGET|SCOPE|SITE' key from projects.json; the list is "
                        "then worked out again. The To process tab has it as a button (1.11.6)")
    p.add_argument("--file-and-check", action="store_true",
                   help="archive PC: file what is home into the archive, read back every copy nobody has "
                        "checked yet, and mark the passes, in one go (the ship, the night check and the ship "
                        "again); the panel's Starfront page has it as a button (1.11.4)")
    p.add_argument("--rebuild-verify", action="store_true",
                   help="after the archive's _verify folder was lost: queue again, from this computer's own "
                        "ledger, every copy it filed that is in no record on the archive, so the PC's night "
                        "check reads it back; --all also queues the copies checked before; a dry run unless "
                        "--apply (1.11.2)")
    p.add_argument("--rejoin-verify", metavar="FOLDER",
                   help="archive PC: join a _verify folder that was moved aside back into the live one "
                        "(old log rows first, then the live rows; files only the old one has come back; "
                        "the old folder is only read); a dry run unless --apply (1.10.1)")
    p.add_argument("--hash-here", action="store_true",
                   help="with --adopt-archive: read back over the share the copies the PC has not "
                        "hashed yet (slow)")
    p.add_argument("--no-ship", action="store_true",
                   help="do not file frames to the archive after this import")
    p.add_argument("--space", action="store_true",
                   help="read-only: what on this computer is safe to delete (its archive "
                        "copy re-checked by the PC), what is waiting, and what to keep")
    p.add_argument("--projects", action="store_true",
                   help="read-only: rebuild projects.json (what is ready to process, "
                        "in progress, still capturing, done) and observatory.json (the "
                        "Observatory's data) from the ledger, the PC's archive inventory "
                        "and Final Astro Images")
    p.add_argument("--with-ledger", action="append", default=[], metavar="FILE",
                   help="with --projects: also read another computer's ledger.json "
                        "(a read-only snapshot; may repeat)")
    p.add_argument("--observatory", nargs="?", const="", metavar="FILE",
                   help="read-only: write the Observatory (the archive's story as one page: "
                        "targets, pipeline, nights, sky, scopes) as a standalone HTML file; "
                        "FILE defaults to observatory.html in the state folder. The panel's "
                        "Observatory tab shows the same page live")
    p.add_argument("--targets-draft", action="store_true",
                   help="read-only: list this ledger's target names against "
                        "contract/targets.json and write targets-draft.json with "
                        "the ones the contract doesn't know yet")
    p.add_argument("--tidy-stacks", action="store_true",
                   help="list archived Seestar stacks outranked by a higher stack from "
                        "the SAME night and offer to remove them (typed DELETE; "
                        "--dry-run lists only)")
    p.add_argument("--set-filter", nargs=2, metavar=("TARGET", "FILTER"),
                   help="correct the recorded filter on a target's ledger entries "
                        "('none' clears); add --night YYYY-MM-DD to limit to one night")
    p.add_argument("--discard", metavar="TARGET",
                   help="delete a Seestar target from the CAMERA without importing it "
                        "(never-backed-up frames: typed DISCARD confirmation, refused if "
                        "anything is already backed up; --night limits it to one night; "
                        "--dry-run lists only). Never touches the ASIAir.")
    p.add_argument("--reason", metavar="TEXT",
                   help="why a --discard was done (kept in the ledger and the report)")
    p.add_argument("--night", metavar="YYYY-MM-DD",
                   help="restrict --set-filter or --discard to a single observing night")
    p.add_argument("--skip-target", metavar="NAME")
    p.add_argument("--unskip-target", metavar="NAME")
    p.add_argument("--merge-days", nargs="+", metavar="ARG",
                   help="TARGET DAY DAY ... — merge the listed Day folders into "
                        "the lowest (heals a night split by interrupted imports)")
    p.add_argument("--renumber-day", nargs=3, metavar=("TARGET", "FROM", "TO"),
                   help="rename one Day folder to a different number "
                        "(folder + ledger), e.g. after removing empty fragments")
    p.add_argument("--explain-cal", action="store_true")
    p.add_argument("--loose-cal", action="store_true")
    p.add_argument("--no-checksum", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--all", action="store_true")
    # 1.7.0: the archive PC's own jobs, and the Mac's side of them
    p.add_argument("--sweep", action="store_true",
                   help="archive PC: re-read every shipped frame from its own disk into "
                        "_verify\\pc\\verified.jsonl, and set aside copies a ship never finished")
    p.add_argument("--move-old-partials", action="store_true",
                   help="with --sweep: also move the .partial and .BAD files a 1.6 ship left "
                        "into _Quarantine\\old-partials")
    p.add_argument("--inventory", action="store_true",
                   help="list every file under --root (the archive, on the PC; else this "
                        "computer's frame folders) with what its path says about it")
    p.add_argument("--hash", action="store_true",
                   help="hash the files under --root that this computer's hash cache lacks")
    p.add_argument("--root", metavar="DIR")
    p.add_argument("--max-minutes", type=int, metavar="N",
                   help="with --hash: stop at a file after N minutes")
    p.add_argument("--rolling", action="store_true",
                   help="with --hash on the PC: also re-read the 1/30th checked longest ago")
    p.add_argument("--pc-tick", action="store_true",
                   help="archive PC, every 5 minutes: the heartbeat, then the Mac's requests")
    p.add_argument("--pc-nightly", action="store_true",
                   help="archive PC, at logon and 03:30: sweep, inventory, hash")
    p.add_argument("--request", metavar="KIND", choices=list(REQUEST_KINDS_HANDLED),
                   help="ask the archive PC for a sweep or an inventory")
    p.add_argument("--check-share-rights", action="store_true",
                   help="try what this computer may and may not do on the archive share, in "
                        "the test folder the PC set up (_rights-check)")
    p.add_argument("--starfront-scan", action="store_true",
                   help="Starfront (PC): list the Seestar's share over the tunnel and count hours "
                        "per project, read only; writes starfront-last-scan.json")
    p.add_argument("--starfront-target", nargs=2, metavar=("NAME", "HOURS"),
                   help="Starfront: the hours a project is measured against (0 removes the override)")
    p.add_argument("--starfront-watch", action="store_true",
                   help="Starfront (PC), every 20 minutes: at night read the roof and say when "
                        "the Seestar has gone silent; run the scan once a day (after the roof "
                        "closes, or at sunrise); otherwise exit at once in daytime")
    p.add_argument("--starfront-pull", metavar="PROJECT",
                   help="Starfront (PC): copy one project's FITS home from the hosted Seestar, "
                        "verified, once the roof has been closed two hours and the telescope "
                        "has saved no frame for as long; with --dry-run only "
                        "says what it would copy; nothing on the telescope is changed. "
                        "PROJECT may be the word all: every project of the last scan, the "
                        "smallest first, stopping at the first that does not come through clean")
    p.add_argument("--rehash-only", action="store_true",
                   help="with --starfront-pull: only read the project's files again from the "
                        "telescope and compare (the proof a later clear needs); copies nothing")
    p.add_argument("--source-check-later", action="store_true",
                   help="with --starfront-pull: leave the second read of the telescope's files for later "
                        "(--rehash-only does it); every copy is still checked on this computer")
    p.add_argument("--starfront-roof", action="store_true",
                   help="Starfront: read the roof once, now, and say it (read only; the panel's Starfront "
                        "page does this by itself while it is open)")
    p.add_argument("--even-if-busy", action="store_true",
                   help="with --starfront-pull: do not wait for the telescope to have been quiet for "
                        "STARFRONT_QUIET_HOURS (it saved a frame lately); this run only. The pull may be slow "
                        "while the telescope works; nothing on it is changed (1.11.4)")
    p.add_argument("--starfront-ignore-roof", nargs="?", const="today", choices=["today", "off"],
                   help="Starfront: let pulls go ahead whatever the roof file says until midnight on this "
                        "computer (a frame saved lately still refuses one); 'off' ends it now")
    p.add_argument("--starfront-accept-device", action="store_true",
                   help="Starfront: forget the telescope the importer remembers, so the next scan "
                        "remembers the one it finds (after a replaced or wiped unit)")
    args = p.parse_args()
    VERBOSE = args.verbose

    # Read-only answers for the installers, watchers and the app: no lock,
    # no camera, no astropy (1.5.3)
    if args.app_owner:
        owner, rec = app_owner_state()
        if owner == "stale" and args.archive_stale:
            try:
                print(f"archived {archive_stale_owner()}")
                sys.exit(0)
            except OSError as e:
                error(f"Could not archive {APP_OWNER_FILE}: {e}")
        print("web" if rec is None else f"{owner} {rec.get('appPath') or ''}")
        sys.exit({"app": 0, "web": 1, "stale": 2}[owner])
    if args.status:
        with contextlib.redirect_stdout(sys.stderr if args.json else sys.stdout):
            st = State()            # load warnings never mix into --json
        s = status_summary(st)
        print(json.dumps(s) if args.json else s["text"])
        sys.exit(0)

    # The archive PC's jobs and the Mac's side of them (1.7.0): they read the
    # archive, its logs and this computer's caches, never the ledger (the
    # nightly's last step, projects.json, is the one read-only exception)
    if args.sweep:
        _pc_role("--sweep")
        sys.exit(0 if run_sweep(move_old_partials=args.move_old_partials).get("ok") else 1)
    if args.inventory:
        sys.exit(0 if run_inventory(args.root).get("ok") else 1)
    if args.hash:
        sys.exit(0 if run_hash(args.root, max_minutes=args.max_minutes,
                               rolling=args.rolling).get("ok") else 1)
    if args.pc_tick:
        run_pc_tick()
        sys.exit(0)
    if args.pc_nightly:
        r = run_pc_nightly(max_minutes=args.max_minutes)
        sys.exit(0 if r.get("ok") else 1)        # Task Scheduler's Last Run Result says so
    if args.rejoin_verify:
        sys.exit(0 if run_rejoin_verify(args.rejoin_verify, apply=args.apply) else 1)
    if args.request:
        run_request(args.request)
    if args.check_share_rights:
        sys.exit(0 if run_check_share_rights() else 1)
    # The Starfront source (1.10.0, Phase 1): reads the share and the state
    # folder, never the ledger or a camera
    if args.starfront_scan:
        _starfront_role("--starfront-scan")
        sys.exit(0 if run_starfront_scan().get("ok") else 1)
    if args.starfront_target:
        sys.exit(0 if run_starfront_target(args.starfront_target[0], args.starfront_target[1]) else 2)
    if args.starfront_watch:
        _starfront_role("--starfront-watch")
        sys.exit(0 if run_starfront_watch().get("ok") else 1)
    if args.starfront_roof:
        _starfront_role("--starfront-roof")
        sys.exit(0 if run_starfront_roof() else 1)
    if args.starfront_ignore_roof:
        _starfront_role("--starfront-ignore-roof")
        sys.exit(0 if run_starfront_ignore_roof(args.starfront_ignore_roof) else 1)
    if args.starfront_accept_device:
        _starfront_role("--starfront-accept-device")
        sys.exit(0 if run_starfront_accept_device() else 1)
    if args.starfront_pull is not None:
        # (the pull takes the import lock and loads the ledger under it itself)
        _starfront_role("--starfront-pull")
        if args.source_check_later:
            globals()["_SF_CHECK_LATER_RUN"] = True
        if args.even_if_busy:
            globals()["_SF_EVEN_IF_BUSY_RUN"] = True
        if sf_pull_wants_all(args.starfront_pull):
            r = run_starfront_pull_all(dry_run=args.dry_run, rehash_only=args.rehash_only)
        else:
            r = run_starfront_pull(args.starfront_pull, dry_run=args.dry_run, rehash_only=args.rehash_only)
        sys.exit(0 if r.get("ok") else 1)
    if args.rehash_only:
        error("--rehash-only goes with --starfront-pull PROJECT.")
        sys.exit(2)

    refresh_camera_volumes(force=True)

    if args.targets is not None and len(args.targets) == 0:
        error("--targets given with no names.")
        sys.exit(2)

    state = State()
    if state.ledger_too_new():
        sys.exit(2)

    def reload():
        """Re-read the ledger under the lock (H2), and refuse it again if a
        newer importer replaced it since the check above: before anything is
        copied, tagged or deleted (U3)."""
        state.load()
        if state.ledger_too_new():
            sys.exit(2)

    def locked(fn):
        """Every command that SAVES the ledger holds the import lock and
        re-reads the ledger under it — a whole-ledger save from a command that
        loaded it earlier would otherwise wipe what a concurrent import just
        wrote (1.4.3 review finding H2)."""
        if not acquire_lock():
            sys.exit(1)
        try:
            reload()
            return fn()
        finally:
            release_lock()

    # State-only commands that don't need the camera:
    if args.export_settings is not None:
        run_export_settings(state, args.export_settings or None)
        return
    if args.import_settings:
        if args.dry_run:
            run_import_settings(state, args.import_settings, dry_run=True)
        else:
            locked(lambda: run_import_settings(state, args.import_settings))
        return
    if args.dashboard:
        open_dashboard(state)
        return
    if args.restore_ledger:
        locked(state.restore_from_mirror)
        return
    if args.refresh_metadata:
        locked(lambda: run_refresh_metadata(state))
        return
    if args.space:
        run_space(state)
        return
    if args.targets_draft:
        run_targets_draft(state)
        return
    if args.capture_state:
        ok, words = set_capture_state(args.capture_state[0], args.capture_state[1])
        (success if ok else error)(words)
        if not ok:
            sys.exit(1)
        run_projects(state, extra_ledgers=args.with_ledger)
        return
    if args.projects:
        run_projects(state, extra_ledgers=args.with_ledger, dry_run=args.dry_run)
        return
    if args.observatory is not None:
        run_observatory(state, out=args.observatory or None, extra_ledgers=args.with_ledger,
                        dry_run=args.dry_run)
        return
    if args.tidy_stacks:
        if args.dry_run:
            run_tidy_stacks(state, dry_run=True)
        else:
            locked(lambda: run_tidy_stacks(state))
        return
    if args.file_and_check:
        _pc_role("--file-and-check")
        def _one_ship():
            if not acquire_lock("ship"):
                return False
            try:
                reload()
                run_ship(state)
            finally:
                release_lock()
            return True
        sys.exit(0 if run_file_and_check(_one_ship).get("ok") else 1)
    if args.rebuild_verify:
        if not acquire_lock("rebuild-verify"):
            sys.exit(1)
        try:
            reload()
            got = run_rebuild_verify(state, apply=args.apply, everything=args.all)
        finally:
            release_lock()
        sys.exit(0 if got.get("ok") else 1)
    if args.adopt_archive:
        if not acquire_lock("adopt"):
            sys.exit(1)
        try:
            reload()
            got = run_adopt_archive(state, apply=args.apply, hash_here=args.hash_here)
        finally:
            release_lock()
        sys.exit(0 if got.get("ok") else 1)
    if args.ship:
        if not acquire_lock("ship"):
            sys.exit(1)
        try:
            reload()
            run_ship(state, dry_run=args.dry_run, checksum=not args.no_checksum)
        finally:
            release_lock()
        return
    if args.discard:
        if not acquire_lock("discard"):
            sys.exit(1)
        try:
            reload()
            res = run_discard(state, args.discard, night=args.night,
                              reason=args.reason or "", dry_run=args.dry_run)
            if res in ("done", "partial", "cleared"):
                snapshot_quietly(state)
        finally:
            release_lock()
        sys.exit(1 if res in ("refused", "partial") else 0)
    if args.merge_days:
        if len(args.merge_days) < 3:
            error("--merge-days wants: TARGET DAY DAY ...")
            sys.exit(2)
        locked(lambda: (run_merge_days(state, args.merge_days[0], args.merge_days[1:]),
                        snapshot_quietly(state)))
        return
    if args.renumber_day:
        locked(lambda: run_renumber_day(state, args.renumber_day[0],
                                        args.renumber_day[1], args.renumber_day[2]))
        return
    if args.set_filter:
        locked(lambda: (run_set_filter(state, args.set_filter[0], args.set_filter[1],
                                       night=args.night), snapshot_quietly(state)))
        return
    if args.unbaseline:
        locked(lambda: run_unbaseline(state, args.unbaseline))
        return
    if args.skip_target:
        def _skip():
            if args.skip_target not in state.skiplist:
                state.skiplist.append(args.skip_target)
                state.save_skiplist()
                state.history_event("skiplist", target=args.skip_target, skipped=True)
            success(f"Never import: {args.skip_target}")
            state.publish_mirror()
        locked(_skip)
        return
    if args.unskip_target:
        def _unskip():
            if args.unskip_target in state.skiplist:
                state.skiplist.remove(args.unskip_target)
                state.save_skiplist()
                state.history_event("skiplist", target=args.unskip_target, skipped=False)
            success(f"Un-skipped: {args.unskip_target}")
            state.publish_mirror()
        locked(_unskip)
        return

    # Everything else needs a camera (either device):
    asiair_here = os.path.isdir(ASIAIR_VOLUME)
    svol = seestar_volume()
    if not asiair_here and not svol:
        if IS_WINDOWS or os.environ.get("ASTRO_DRIVE_ROOTS") is not None:
            error("No camera found — no drive letter carries an ASIAir (Autorun\\) "
                  "or a Seestar (MyWorks\\). Checked: "
                  + (", ".join(_drive_roots()) or "no drives besides the system drive") + ".")
        else:
            error(f"No camera found — looked for ASIAir at {ASIAIR_VOLUME} "
                  f"and a Seestar (MyWorks) at {', '.join(SEESTAR_VOLUMES)}.")
        error("Connect a camera via USB and make sure the drive is mounted.")
        sys.exit(1)

    if args.scan_only:
        run_scan_only(state)   # read-only, no lock, no prompts
        return

    if not acquire_lock():
        sys.exit(1)
    try:
        reload()       # re-read under the lock (H2), refused if newer (U3)
        print("═══════════════════════════════════════════════════════════════")
        print("  BrettjoAstro FITS Importer — backup-first (ASIAir + Seestar)")
        print("═══════════════════════════════════════════════════════════════")
        print()
        if asiair_here:
            info(f"ASIAir:      {ASIAIR_VOLUME} → {DEST_DIR}")
        if svol:
            info(f"Seestar:     {svol}")
        info(f"Ledger:      {STATE_DIR}")
        if args.dry_run:
            warn("DRY RUN MODE — no files will be changed")
        if args.loose_cal:
            warn("LOOSE CALIBRATION MATCHING (v1 rules) for this run")
        print()

        os.makedirs(DEST_DIR, exist_ok=True)

        # First run: no ledger → offer restore, then baseline
        if not state.has_ledger():
            if getattr(state, "ledger_corrupt", False):
                error("ledger.json EXISTS but is unreadable (and no usable "
                      ".bak). Refusing to treat this as a first run — a "
                      "baseline now would mark never-copied files as "
                      "imported. Restore the ledger from the iCloud mirror "
                      "or a backup, then rerun.")
                sys.exit(1)
            warn("No import ledger found.")
            if os.path.isfile(os.path.join(MIRROR_DIR, "ledger.json")):
                if state.restore_from_mirror():
                    pass
            if not state.has_ledger():
                if args.baseline or safe_input(
                        "Mark everything currently on the camera as already imported, "
                        "WITHOUT copying it? Only say yes if you already have copies of "
                        f"these files on this {MACHINE_LABEL} (no = back everything up) [y/N] ",
                        default="n").lower() == "y":
                    run_baseline(state, assume_yes=args.baseline)
                    if not (args.report or args.reconcile or args.verify):
                        return
                else:
                    state.new_ledger()
                    info("Starting with an empty ledger — everything on camera counts as new.")

        if args.baseline:
            run_baseline(state, assume_yes=True)
            return
        if args.reconcile:
            run_reconcile(state, deep=not args.no_checksum)
            return
        if args.verify:
            run_verify(state, deep=args.deep)
            return
        if args.report:
            run_report(state)
            return
        if args.menu:
            run_menu(state, args)
            return
        if args.pick:
            run_pick(state, args)
            offer_eject(args)
            return

        # --all guard (spec §10)
        if args.all and asiair_here:
            scan = scan_camera(state)
            dup_files = sum(len(t["files"]) - len(t["new"]) for t in scan["targets"])
            dup_bytes = sum(sum(f["size"] for f in t["files"]) - t["new_bytes"]
                            for t in scan["targets"])
            if dup_files:
                warn(f"--all will RE-COPY {dup_files} already-imported frames "
                     f"({human_size(dup_bytes)}) into new Day folders.")
                if safe_input("Continue? [y/N] ", default="n").lower() != "y":
                    info("Cancelled.")
                    return

        only = set(args.targets) if args.targets else None
        if asiair_here:
            run_import(state, args, only_targets=only)
        if svol:
            try:
                sscan = scan_seestar(state)
            except RuntimeError as e:
                # The designed identity refusal — a clean message, never a
                # traceback (pass-2 finding). Nothing was scanned or written.
                error(f"Seestar NOT imported: {e}")
                sscan = None
                if not asiair_here:
                    sys.exit(1)
        if svol and sscan:
            if not args.dry_run:
                state.seestar_seen(sscan)
                if sscan["disk"]:
                    state.ledger["lastSeestarDisk"] = sscan["disk"]
                state._dirty = True
            run_seestar_import(state, sscan, args, only_targets=only)
        # File what just arrived into the archive on the PC while the lock is
        # still held (1.4.0). Quiet no-op when the share is not mounted.
        if not args.dry_run and not args.no_ship:
            ship_after_import(state, checksum=not args.no_checksum)
        offer_eject(args)
    finally:
        release_lock()


def _platform_bootstrap(script_path):
    """Windows only: run in UTF-8 mode (every report, log and ledger line is
    UTF-8, and a cp1252 console can't print a ✓), send output somewhere when
    started windowless by pythonw, and switch on console colours."""
    if not IS_WINDOWS:
        return
    if not sys.flags.utf8_mode and not getattr(sys, "frozen", False):
        # the launchers all pass -X utf8; this is only the safety net (never
        # in a frozen app: its executable is the app, not Python). Wait
        # for the child through Ctrl+C (it gets the Ctrl+C too, and must be
        # allowed to finish its cleanup — lock release, ledger save).
        child = subprocess.Popen([sys.executable, "-X", "utf8", script_path, *sys.argv[1:]])
        while True:
            try:
                sys.exit(child.wait())
            except KeyboardInterrupt:
                continue
    if sys.stdout is None or sys.stderr is None:            # pythonw: no console
        logdir = os.path.join(STATE_DIR, "Logs")
        os.makedirs(logdir, exist_ok=True)
        name = os.path.splitext(os.path.basename(script_path))[0]
        f = open(os.path.join(logdir, f"{name}.console.log"), "a", encoding="utf-8",
                 buffering=1)
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f
        return
    try:
        # ANSI colours in a real console only (NUL also reports isatty, and
        # os.system("") there would flash a window) — ENABLE_VIRTUAL_TERMINAL
        import ctypes
        import msvcrt
        k32 = ctypes.windll.kernel32
        h = msvcrt.get_osfhandle(sys.stdout.fileno())
        mode = ctypes.c_uint32()
        if k32.GetConsoleMode(h, ctypes.byref(mode)):
            k32.SetConsoleMode(h, mode.value | 0x0004)
    except Exception:
        pass


if __name__ == "__main__":
    _platform_bootstrap(os.path.abspath(__file__))
    main()
