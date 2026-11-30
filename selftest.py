#!/usr/bin/env python3
"""
BrettjoAstro FITS Importer — install check, Mac and Windows (1.5.0).

Run it after installing (it changes nothing on your cameras, your ledger or
your archive):

    Windows:  py -3 -X utf8 "$env:LOCALAPPDATA\\BrettjoAstro\\bin\\selftest.py"   (Terminal / PowerShell)
    Mac:      /usr/local/bin/python3 ~/bin/selftest.py
    ... add --toast to also try a desktop notification

It prints one line per check and a summary to paste back if anything is red.
Checks that belong to the other platform are skipped.
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = {"PASS": 0, "WARN": 0, "FAIL": 0, "SKIP": 0}
# What each platform's installer puts beside this file. Each has its own
# watcher: launchd runs astro-watch.sh on the Mac, the Startup shortcut runs
# astro-watch.py on Windows (PARITY.md). test_v2 checks these lists against
# install-scripts.sh and install-windows.ps1, so the two can't drift again.
INSTALLED = {
    "mac": ("astro-import.py", "astro-app.py", "astro-watch.sh", "selftest.py",
            "astro-observatory.html", "contract/targets.json", "contract/scopes.json"),
    "windows": ("astro-import.py", "astro-app.py", "astro-watch.py", "selftest.py",
                "astro-observatory.html", "contract/targets.json", "contract/scopes.json"),
}


def desktop_dir(test_mode=False, shell=None):
    """Where the Restart button lives. On Windows the installer asks the shell
    ([Environment]::GetFolderPath('Desktop')), and with OneDrive that is
    OneDrive\\Desktop, not Users\\<name>\\Desktop: ask the same way (1.7.0). In
    test mode the plain folder under the test's home, so nothing outside the
    root is ever looked at."""
    if os.name == "nt" and not test_mode:
        try:
            if shell is None:
                import ctypes
                buf = ctypes.create_unicode_buffer(1024)
                # CSIDL_DESKTOPDIRECTORY, the user's own, as the shell resolves it
                if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0:
                    shell = lambda: buf.value
            got = shell() if shell else ""
            if got:
                return got
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop")

def line(kind, name, detail=""):
    RESULTS[kind] += 1
    print(f"  {kind:<4}  {name}" + (f"  — {detail}" if detail else ""))


def check(name, cond, detail="", warn_only=False):
    line("PASS" if cond else ("WARN" if warn_only else "FAIL"), name, "" if cond else detail)
    return cond


def agent_loaded(eng, name, label, plist):
    """1.10.1: a LaunchAgent's file being there is not the job running. Ask
    launchd; a job it has not loaded is a FAIL with the line that loads it."""
    loaded = eng.launch_agent_loaded(label)
    if loaded is None:
        line("SKIP", f"{name} loaded", "couldn't ask launchd")
        return None
    if not loaded and eng.file_quarantined(plist):
        # launchd: "Refusing to execute/trust quarantined program/file" (16 Nov 2026)
        return check(f"{name} loaded", False,
                     f"it is installed but macOS refuses to load it: its file carries the quarantine flag "
                     f"(it came from a download). In Terminal: xattr -d com.apple.quarantine \"{plist}\" "
                     f"&& launchctl bootstrap gui/$(id -u) \"{plist}\"")
    return check(f"{name} loaded", loaded,
                 f"it is installed but macOS has not loaded it, so it never runs. In Terminal: "
                 f"launchctl bootstrap gui/$(id -u) \"{plist}\"  (and paste what it says if it refuses)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--toast", action="store_true", help="also show a test notification")
    args = ap.parse_args()

    print(f"FITS Importer install check — Python {sys.version.split()[0]} at {sys.executable}")
    check("Python 3.9 or newer", sys.version_info >= (3, 9), sys.version)
    check("UTF-8 mode on (-X utf8)", bool(sys.flags.utf8_mode) or os.name != "nt",
          "run with: py -3 -X utf8 selftest.py", warn_only=True)

    engine = os.path.join(HERE, "astro-import.py")
    if not check("engine present next to this file", os.path.isfile(engine), engine):
        return summary()
    spec = importlib.util.spec_from_file_location("astro_engine_t", engine)
    eng = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(eng)
    print(f"  ----  engine {eng.VERSION} on {eng.PLATFORM}")
    # the panel's port, as the watcher sees it. Under a test (eng.TEST_ROOT)
    # the real panel's 8765 is never contacted
    port = eng.panel_port()
    test_8765 = bool(eng.TEST_ROOT) and port == 8765
    for f in INSTALLED.get(eng.PLATFORM, INSTALLED["windows"]):
        if f not in ("astro-import.py", "selftest.py"):
            check(f"{f} present", os.path.isfile(os.path.join(HERE, f)))

    # astropy, loaded the engine's own way (1.5.4): any failure, not only an
    # ImportError, with the real reason and the engine's command, which
    # reinstalls a broken astropy rather than "install" one that is there
    try:
        with contextlib.redirect_stderr(io.StringIO()):   # its ✗ lines: said here instead
            eng.get_fits()
        check("astropy loads (reads FITS headers)", True)
    except eng.FitsUnavailable as e:
        check("astropy loads (reads FITS headers)", False, e.why)
        for ln in e.how:
            print(f"        {ln}")

    # state, config, identity
    check("state folder", os.path.isdir(eng.STATE_DIR) or not os.path.exists(eng.STATE_DIR),
          eng.STATE_DIR)
    print(f"  ----  ledger lives in {eng.STATE_DIR}")
    cfg = eng._CONFIG_PATH
    if os.path.isfile(cfg):
        # the engine's own reading (1.12.0): a file that is there and does not
        # read makes every folder fall back to its default on the system drive
        check("config.json parses", not eng.CONFIG_BROKEN, f"{cfg}: {eng.CONFIG_BROKEN}")
    else:
        line("SKIP", "config.json", "none yet (defaults in use)")
    mid = eng.machine_id()
    check("this computer has an importer identity", bool(mid), mid)
    # who runs this machine: the web version or the FITs Importer App (U1)
    owner, rec = eng.app_owner_state()
    app_path = (rec or {}).get("appPath")
    print("  ----  owner: " + (f"FITs Importer App ({app_path})" if owner == "app"
                               else "web version"))
    if owner == "stale":
        line("WARN", "owner record", f"names the FITs Importer App at {app_path}, which "
             "is gone — run the web installer, or reinstall the app")
    app_note = "the FITs Importer App is in charge"

    # the lock check must never kill (os.kill(pid, 0) terminates on Windows)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(6)"])
    try:
        alive = eng.pid_alive(child.pid)
        time.sleep(0.3)
        check("lock check sees a running process", alive)
        check("lock check does NOT stop that process", child.poll() is None,
              "the process died — pid_alive must not use os.kill on Windows")
    finally:
        child.kill()
        child.wait()
    check("lock check sees a finished process as gone", not eng.pid_alive(child.pid))

    # drives and cameras
    roots = eng._drive_roots()
    if eng.IS_WINDOWS:
        check("drive letters listed", bool(roots) or True,
              "no removable/extra drives right now")
        print(f"  ----  drives checked: {', '.join(roots) or '(none besides the system drive)'}")
    eng.refresh_camera_volumes(force=True)
    cams = []
    if os.path.isdir(eng.ASIAIR_VOLUME):
        cams.append(f"ASIAir at {eng.ASIAIR_VOLUME}")
    sv = eng.seestar_volume()
    if sv:
        cams.append(f"Seestar at {sv}")
    line("PASS" if cams else "SKIP", "camera detection",
         ", ".join(cams) if cams else "no camera plugged in — plug one in and run again")
    if sv:
        try:
            s = eng.scan_seestar(eng.State())
            check("Seestar identified and scanned (read-only)", bool(s),
                  "scan returned nothing")
            if s:
                print(f"  ----  {s['camera']}: {len(s['targets'])} target(s), "
                      f"{sum(len(t['new']) for t in s['targets'])} new sub(s)")
        except RuntimeError as e:
            check("Seestar identified and scanned (read-only)", False, str(e))

    # where frames land (every tree: 1.12.0) and the archive
    problems = eng.setup_problems()
    check("nothing in this computer's set-up stops an import", not problems,
          problems[0] if problems else "")
    for extra in problems[1:]:
        line("FAIL", "set-up", extra)
    for note in eng.setup_warnings():
        line("WARN", "set-up", note)
    if eng.ASTRO_IMPORT_ROOT:
        check("the import folder's marker note is there", bool(eng.read_import_marker()),
              eng.import_marker_path(), warn_only=bool(problems))
    for _key, what, path in eng.import_roots():
        label = f"where {what} land" if what.endswith("frames") else what
        parent = path
        while parent and not os.path.isdir(parent):
            nxt = os.path.dirname(parent)
            if nxt == parent:
                break
            parent = nxt
        try:
            fd, tmp = tempfile.mkstemp(dir=parent, prefix=".astro-selftest-")
            os.close(fd)
            os.remove(tmp)
            check(f"{label} is writable", True)
        except OSError as e:
            check(f"{label} is writable", False, f"{parent}: {e}")
    print(f"  ----  frames go under {eng.ASTRO_IMPORT_ROOT or os.path.dirname(eng.SEESTAR_DEST_S50PRO)}")
    free = eng.local_free(eng.SEESTAR_DEST_S50PRO)
    if free is not None:
        print(f"  ----  free space there: {eng.human_size(free)}")
    if os.path.isdir(eng.ARCHIVE_MOUNT):
        ok, why = eng.archive_check(eng.ARCHIVE_MOUNT)
        check(f"archive reachable ({eng.ARCHIVE_MOUNT})", ok, why)
        print(f"  ----  this machine's ship log: {eng.ship_log_path(eng.ARCHIVE_MOUNT)}")
    else:
        line("SKIP", "archive", f"{eng.ARCHIVE_MOUNT} not present (shipping is optional)")

    # Windows plumbing
    if eng.IS_WINDOWS:
        startup = os.path.join(os.environ.get("APPDATA", ""),
                               r"Microsoft\Windows\Start Menu\Programs\Startup",
                               "BrettjoAstro FITS Importer watcher.lnk")
        if owner == "app":
            check(f"web watcher does not start at logon ({app_note})",
                  not os.path.isfile(startup), f"{startup} is back — open the app, "
                  "it offers to take over again", warn_only=True)
        else:
            check("camera watcher starts at logon", os.path.isfile(startup), startup)
        desk = os.path.join(desktop_dir(bool(eng.TEST_ROOT)), "Restart FITS Importer.cmd")
        if owner == "app":                     # the installer leaves it out then (U1)
            line("SKIP", "Restart FITS Importer on the Desktop", f"not needed: {app_note}")
        else:
            check("Restart FITS Importer on the Desktop", os.path.isfile(desk), desk,
                  warn_only=True)
        for task, needed in (("BrettjoAstro FITS Importer ship", os.path.isdir(eng.ARCHIVE_MOUNT)),
                             ("Astro archive sweep", os.path.isdir(eng.ARCHIVE_MOUNT)),
                             ("Astro sync requests", os.path.isdir(eng.ARCHIVE_MOUNT)),
                             # every 20 minutes; it also runs the scan once a day (the
                             # two-hourly "Astro Starfront scan" task is gone, and not asked for)
                             ("Astro Starfront watch", True)):
            if eng.TEST_ROOT:
                line("SKIP", f"scheduled task '{task}'",
                     "TEST MODE: the real Task Scheduler is never queried")
                continue
            r = subprocess.run(["schtasks", "/Query", "/TN", task], capture_output=True,
                               text=True, errors="replace",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if needed:
                check(f"scheduled task '{task}'", r.returncode == 0, "not registered",
                      warn_only=True)
            else:
                line("SKIP", f"scheduled task '{task}'", "no archive on this machine")
        # the Starfront source (1.10.0) needs the site's zone: python.org's Python
        # has no zone database until tzdata is installed
        check(f"Starfront time zone {eng.STARFRONT_TZ} loads (tzdata)", eng.sf_zone() is not None,
              "run: py -3 -m pip install --user tzdata", warn_only=True)
        if test_8765:                          # the watcher would refuse (exit 3)
            line("SKIP", "watcher runs", "TEST MODE: port 8765 is never used under a test")
        else:
            w = subprocess.run([sys.executable, "-X", "utf8", os.path.join(HERE, "astro-watch.py"),
                                "--once"], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60)
            check("watcher runs", w.returncode == 0, (w.stderr or w.stdout)[-200:])
        if args.toast:
            eng.notify("Test notification from the FITS Importer install check.",
                       "FITS Importer")
            line("PASS", "notification sent", "did a toast appear bottom-right?")
    elif eng.IS_MAC:
        la = os.path.expanduser("~/Library/LaunchAgents")
        plist = os.path.join(la, "com.brettjohnson.astro-import.plist")
        if owner == "app":
            disabled = False                   # a test never asks the real launchd
            if not eng.TEST_ROOT and os.path.isfile(plist):
                try:
                    r = subprocess.run(["launchctl", "print-disabled", f"gui/{os.getuid()}"],
                                       capture_output=True, text=True, timeout=10)
                    m = re.search(r'"com\.brettjohnson\.astro-import"\s*=>\s*(\w+)', r.stdout)
                    disabled = bool(m) and m.group(1) in ("disabled", "true")
                except (OSError, subprocess.SubprocessError):
                    pass
            check(f"web watcher does not start at login ({app_note})",
                  not os.path.isfile(plist) or disabled,
                  "its LaunchAgent is on again — open the app, it offers to take over "
                  "again", warn_only=True)
        else:
            if check("camera watcher LaunchAgent installed", os.path.isfile(plist)):
                agent_loaded(eng, "camera watcher LaunchAgent", "com.brettjohnson.astro-import", plist)
        ship_plist = os.path.join(la, "com.brettjohnson.astro-ship.plist")
        ship = os.path.isfile(ship_plist)
        if eng.ARCHIVE_URL or os.path.isdir(eng.ARCHIVE_MOUNT):
            check("twice-daily ship LaunchAgent installed", ship, warn_only=True)
            if ship and owner != "app":        # while the app is in charge its own ship runs, and this one stays off
                agent_loaded(eng, "twice-daily ship LaunchAgent", "com.brettjohnson.astro-ship", ship_plist)
        else:
            line("SKIP", "ship LaunchAgent", "no archive configured")
        check("app wrapper installed",
              os.path.isdir(os.path.expanduser("~/Applications/BrettjoAstro FITS Importer.app")),
              warn_only=True)
        if owner == "app":                     # the installer leaves it out then (U1)
            line("SKIP", "Restart FITS Importer on the Desktop", f"not needed: {app_note}")
        else:
            check("Restart FITS Importer on the Desktop",
                  os.path.isfile(os.path.expanduser("~/Desktop/Restart FITS Importer.command")),
                  warn_only=True)
        if args.toast:
            eng.notify("Test notification from the FITS Importer install check.",
                       "FITS Importer")
            line("PASS", "notification sent", "did one appear top-right?")
    else:
        line("SKIP", "logon / scheduled tasks", f"not Windows or macOS ({eng.PLATFORM})")

    # 1.10.1: an alarm standing on this computer (the archive's records lost
    # history, the PC's nightly failed) is said here too, in full
    try:
        alarms = eng.active_alarms()
    except Exception:
        alarms = []
    for a in alarms:
        line("WARN", "alarm: " + a["short"], a["text"])

    # the panel
    url = f"http://127.0.0.1:{port}"
    if test_8765:
        line("SKIP", "panel", "TEST MODE: port 8765 is never used under a test")
        return summary()
    try:
        with urllib.request.urlopen(url + "/api/ping", timeout=2) as r:
            ping = json.loads(r.read().decode())
        check(f"panel running on {url}", ping.get("ok") is True)
        check("panel is the same version as the engine", ping.get("version") == eng.VERSION,
              f"panel {ping.get('version')} vs engine {eng.VERSION} — restart the panel")
    except Exception:
        line("SKIP", "panel", "not running right now (the watcher starts it within a minute; "
             "or use Restart FITS Importer on the Desktop)")
    return summary()


def summary():
    print()
    print(f"  {RESULTS['PASS']} passed, {RESULTS['WARN']} warnings, {RESULTS['FAIL']} failed, "
          f"{RESULTS['SKIP']} skipped")
    if RESULTS["FAIL"]:
        print("  Something is red — paste this output back to Claude.")
    return 1 if RESULTS["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
