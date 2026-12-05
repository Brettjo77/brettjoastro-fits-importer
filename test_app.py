#!/usr/bin/env python3
"""End-to-end test of the unified Astro Import control panel against BOTH
simulated cameras: boots the real server, drives it through the HTTP API,
answers the inline questions, and verifies the imports on disk + in the ledger."""

import sys
sys.dont_write_bytecode = True   # nothing is written beside the sources
import contextlib
import gc
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_env_helper as teh  # noqa: E402
teh.isolate_runner()   # test mode for this process too

BUILD = os.path.dirname(os.path.abspath(__file__))
PASS = FAIL = SKIPPED = 0
FAILURES = []
DETAIL_CAP = 8000
import atexit, traceback
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass

def check(name, cond, detail=""):
    """One check; a callable `cond` is called here and an exception is a FAIL, not a
    crash. Failures are listed again in the summary, whole (1.7.0)."""
    global PASS, FAIL
    if callable(cond):
        try:
            cond = cond()
        except Exception:
            cond, detail = False, traceback.format_exc() + (f"\n{detail}" if detail else "")
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"   {str(detail)[:400]}"))
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILURES.append((f"{name}  [test_app.py:{sys._getframe(1).f_lineno}]", str(detail)))

def skip(name):
    global SKIPPED
    SKIPPED += 1
    print(f"  SKIP  {name}")

_SUMMARY_DONE = False
def summary(crash=None):
    global _SUMMARY_DONE
    if _SUMMARY_DONE:
        return
    _SUMMARY_DONE = True
    if crash:
        FAILURES.append(("CRASH: the suite stopped here, later checks did not run", crash))
    if FAILURES:
        try:
            show_panel_logs()
        except Exception:
            pass
    print("\n" + "=" * 51)   # plain ASCII: a PowerShell pipe shows box characters as mojibake
    print(f"  {PASS} passed, {FAIL + (1 if crash else 0)} failed"
          + (f", {SKIPPED} skipped" if SKIPPED else ""))
    for name, detail in FAILURES:
        d = detail if len(detail) <= DETAIL_CAP else detail[:DETAIL_CAP] + f"… [{len(detail) - DETAIL_CAP} more]"
        print(f"  ✗ {name}: {d}")
    sys.stdout.flush()

def _excepthook(tp, val, tb):
    summary("".join(traceback.format_exception(tp, val, tb)))
    sys.exit(1)
sys.excepthook = _excepthook
atexit.register(lambda: summary() if not _SUMMARY_DONE and (PASS or FAIL) else None)

TOKEN = {"v": ""}   # the per-launch token, read from the page like a browser would

def api(path, body=None, url=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request((url or URL) + path, data=data,
                                 headers={"Content-Type": "application/json",
                                          "X-Astro-Token": TOKEN["v"]},
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            out = json.loads(e.read().decode())
        except ValueError:
            out = {}
        out["_status"] = e.code
        return out

def load_token(url=None):
    page = urllib.request.urlopen((url or URL) + "/", timeout=10).read().decode()
    m = re.search(r'const TOKEN="([^"]+)"', page)
    TOKEN["v"] = m.group(1) if m else ""
    return page

def wait_for(pred, timeout=60, step=0.3):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = api("/api/state")
        if pred(s):
            return s
        time.sleep(step)
    raise TimeoutError("condition not met; last status: " + s.get("status", "?"))

PANEL_LOGS = []   # each panel's own output, printed when anything fails


def node_script(node, js, **kw):
    """Run a JavaScript program with node from a FILE in the session's test
    root, never as `node -e <program>`: a Windows command line is capped at
    about 32 KB, and the phase 2 page harness is bigger than that (the PC run
    of 1.9.0 crashed with "The filename or extension is too long")."""
    import tempfile
    fd, path = tempfile.mkstemp(prefix="node-", suffix=".js", dir=os.environ.get("ASTRO_TEST_ROOT"))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(js)
    try:
        return subprocess.run([node, path], capture_output=True, text=True, **kw)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

def start_panel(env, port):
    """Boot the real panel for `env`; its output goes to a log in the root."""
    log = os.path.join(env.root, "panel.log")
    PANEL_LOGS.append(log)
    with open(log, "w") as out:
        return subprocess.Popen([sys.executable, os.path.join(BUILD, "astro-app.py"),
                                 "--no-browser", "--port", str(port)],
                                env=dict(env.env, PYTHONUNBUFFERED="1"),   # log survives a kill
                                stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

def show_panel_logs():
    for log in PANEL_LOGS:
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                print(f"\n── {log} ──\n{f.read()[-3000:]}")
        except OSError:
            pass

def own_panel(url, env, proc, label):
    """Wait for the panel, then make sure it is OURS (/api/ping names this
    env's state folder) before any token is read or request sent: a leftover
    or real panel answering on the port is never driven (1.5.2)."""
    ping = {}
    for _ in range(40):
        try:
            ping = api("/api/ping", url=url)
            if ping.get("ok"):
                break
        except Exception:
            pass
        time.sleep(0.25)
    want = teh.instance_id(env.state)
    check(label, ping.get("instance") == want, f"got {ping.get('instance')!r}, want {want!r}")
    if ping.get("instance") != want:
        proc.terminate()
        print(f"  another panel is answering on {url} — not driving it. Stopping.")
        show_panel_logs()
        sys.exit(1)

# ── The status line (U9, 1.5.3) ─────────────────────────────────────────────
HERE_WORDS = "this PC" if os.name == "nt" else "the Mac"
HERE_MACHINE = "PC" if os.name == "nt" else "Mac"
STATUS_KEYS = {"safe", "onlyHere", "text", "machine"}

def status_line(url=None):
    """GET /api/status with no token, as the page and the app do."""
    try:
        with urllib.request.urlopen((url or URL) + "/api/status", timeout=15) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        return {"error": repr(e)}

def wait_status(pred, timeout=20):
    """The status line once pred(it) holds (it is computed off the request
    thread, so it can trail an operation a little); else the last one seen."""
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        last = status_line()
        if isinstance(last, dict) and STATUS_KEYS <= set(last) and pred(last):
            return last
        time.sleep(0.3)
    return last

def in_state(s):
    """The status object /api/state carries, found by its shape ("status"
    there already names the operation: idle, scanning, ...)."""
    return next((v for v in s.values() if isinstance(v, dict) and STATUS_KEYS <= set(v)), None)

def answers(url):
    try:
        urllib.request.urlopen(url + "/api/ping", timeout=2).close()
        return True
    except Exception:
        return False

# ── Build the fake two-camera world (shared helpers) ────────────────────────
env = teh.Env("APP", asiair=True, seestar=True)
PORT = int(env.env["ASTRO_PANEL_PORT"])   # a free port, never 8765
URL = f"http://127.0.0.1:{PORT}"
# the fake OS commands first on PATH: <root>/EXECUTED means one ran
env.env["PATH"] = teh.fake_os_commands(env.root) + os.pathsep + env.env["PATH"]
# ASIAir: known target with fresh matching cal + one UNKNOWN target (naming question)
env.add_light("Plan", "M 81", "0001", dt="20260720-221000", focallen=749)
env.add_light("Plan", "M 81", "0002", dt="20260720-222000", focallen=749)
env.add_light("Live", "MYSTERY 42", "0001", dt="20260721-231500", focallen=402)
env.add_cal("Bias", "1.0ms", "20260719-090000")
env.add_cal("Dark", "300.0s", "20260719-091000")
# in-window but rotation-mismatched flat → questionable → confirm card expected
env.add_cal("Flat", "20.0ms", "20260710-090000", filt="LUltimate", rot="10.0deg")
# CLEAN flat matching MYSTERY 42 (402mm, same rot) → Yes-default consent card
env.add_cal("Flat", "20.0ms", "20260721-100000", filt="LUltimate", rot="120.0deg",
            focallen=402, seq="0050")
# Seestar S30 Pro: one DSO project
env.add_seestar_sub("M 42", "20260119-210000")
env.add_seestar_sub("M 42", "20260119-210500")
env.add_seestar_stack("M 42", 30, "20260119-213000")

r = subprocess.run([sys.executable, teh.SCRIPT, "--baseline"],
                   env=env.env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                   stdin=subprocess.DEVNULL, timeout=120)
assert "Baseline complete" in r.stdout, r.stdout[-400:]
# a NEW calibration set taken after the baseline → must show in calSummary
env.add_cal("Bias", "1.0ms", "20260801-090000", seq="0099")
# make the targets NEW again (baseline marked them imported)
for t in ["M 81", "MYSTERY 42", "M 42"]:
    subprocess.run([sys.executable, teh.SCRIPT, "--unbaseline", t],
                   env=env.env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                   stdin=subprocess.DEVNULL, timeout=120)

# ── T0 (1.5.2): a test panel never binds the real panel's port 8765 ─────────
def refuses_8765(args, extra):
    try:
        r = subprocess.run([sys.executable, os.path.join(BUILD, "astro-app.py"), "--no-browser",
                            *args], env=dict(env.env, **extra), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=30)
    except subprocess.TimeoutExpired:
        return "still running after 30 s (it started serving)"
    out = r.stdout + r.stderr
    return "" if r.returncode == 3 and "TEST MODE:" in out and "panel →" not in out \
        else f"rc={r.returncode} {out[-300:]}"
why = refuses_8765(["--port", "8765"], {}) + refuses_8765([], {"ASTRO_PANEL_PORT": "8765"})
check("T0 under a test the panel refuses port 8765 (--port or ASTRO_PANEL_PORT): exit 3, never serves",
      not why, why)
r = subprocess.run([sys.executable, os.path.join(BUILD, "astro-app.py"), "--port", str(PORT), "--help"],
                   env=dict(env.env, ASTRO_PANEL_PORT="abc"), capture_output=True, text=True,
                   encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=30)
check("T0 an ASTRO_PANEL_PORT that isn't a number never stops the panel (it means 8765)",
      r.returncode == 0 and "usage:" in r.stdout, f"rc={r.returncode} {(r.stdout + r.stderr)[-300:]}")

# ── T0b (1.5.2): without --no-browser a test panel records the browser, opens nothing ──
envb = teh.Env("APPB", asiair=False, seestar=False)
fake = teh.fake_os_commands(envb.root)
logb = os.path.join(envb.root, "panel.log")
PANEL_LOGS.append(logb)
eb = dict(envb.env, PYTHONUNBUFFERED="1", PATH=fake + os.pathsep + envb.env["PATH"])
if os.name != "nt":
    eb["BROWSER"] = os.path.join(fake, "browser")   # what webbrowser would run
with open(logb, "w") as out:
    procb = subprocess.Popen([sys.executable, os.path.join(BUILD, "astro-app.py"),
                              "--port", envb.env["ASTRO_PANEL_PORT"]],
                             env=eb, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
try:
    t0 = time.time()
    while time.time() - t0 < 20 and not teh.os_calls(envb.root, "browser"):
        time.sleep(0.25)
    time.sleep(1.0)                  # past the 0.4 s a real browser open waits
finally:
    procb.terminate()
    procb.wait(timeout=30)
check("T0b without --no-browser a test panel records the browser and opens nothing",
      len(teh.os_calls(envb.root, "browser")) == 1 and (os.name == "nt" or not teh.executed(envb.root)),
      json.dumps(teh.os_calls(envb.root)) + teh.executed(envb.root)[-200:])

# ── Boot the panel server ────────────────────────────────────────────────────
proc = start_panel(env, PORT)
try:
    own_panel(URL, env, proc, "T1 /api/ping carries this panel's instance id (it is OUR panel)")
    check("T1 server pings", api("/api/ping").get("ok") is True)

    page = load_token()
    check("T1 panel page serves", "FITS Importer" in page and "Import selected" in page)
    check("T1 the page carries a per-launch token", len(TOKEN["v"]) >= 24, TOKEN["v"])

    s = api("/api/state")
    check("T1 camera present in state", s["cameraPresent"] is True)
    check("T1 both devices listed", s["devices"] == ["ASIAir", "Seestar"], str(s["devices"]))

    # ── U9 (1.5.3): the status line, served with no token like every GET ──
    st0 = wait_status(lambda x: True)
    check("U9 /api/status (no token) serves the status line: 'Everything is safe' here",
          st0 == {"safe": True, "onlyHere": 0, "text": "Everything is safe",
                  "machine": HERE_MACHINE}, json.dumps(st0))
    s = api("/api/state")
    check("U9 /api/state carries the same object, beside the operation's own 'status'",
          in_state(s) == st0 and s.get("status") == "idle",
          json.dumps({k: v for k, v in s.items() if k != "log"})[:300])

    # ── U7 (1.5.3): a second panel on the same port steps aside (since
    #    1.5.0 W2; checked now because the app relies on it) ──
    envc = teh.Env("APPC", asiair=False, seestar=False)
    try:
        r = subprocess.run([sys.executable, os.path.join(BUILD, "astro-app.py"), "--no-browser",
                            "--port", str(PORT)], env=envc.env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=30)
        second = r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        second = "still running after 30 s (it bound the port too)"
    check("U7 a second panel on the same port steps aside, saying the port is in use; "
          "the first still answers as itself",
          "in use" in second and "panel →" not in second
          and api("/api/ping").get("instance") == teh.instance_id(env.state)
          and api("/api/state").get("status") == "idle", second[-300:])

    # ── U6 (1.5.3): the panel's own banner names what holds the lock ──
    lockp = os.path.join(env.state, "import.lock")
    said = {}
    try:
        for what in ("ship", "panel"):
            with open(lockp, "w") as f:         # held by a live process (this runner)
                json.dump({"pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H%M%S"), "what": what}, f)
            api("/api/report", {})
            s = wait_for(lambda s: s["status"] == "idle", timeout=30)
            said[what] = str(s.get("lastResult"))
    finally:
        os.remove(lockp)
    check("U6 the panel's banner says what holds the lock in the engine's own words: "
          "'The ship to the archive is running right now', 'The panel is busy right now'",
          said.get("ship", "").startswith("The ship to the archive is running right now. ")
          and said.get("panel", "").startswith("The panel is busy right now. ")
          and not s.get("hasReport"), json.dumps(said))

    # ── Scan ────────────────────────────────────────────────────────────
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    names = {t["name"]: t for t in s["scan"]["targets"]}
    check("T2 scan lists both new ASIAir targets",
          names.get("M 81", {}).get("new") == 2 and names.get("MYSTERY 42", {}).get("new") == 1,
          json.dumps(s["scan"])[:300])
    check("T2 scan lists the Seestar project with device tag",
          names.get("M 42", {}).get("device") == "seestar" and names["M 42"]["new"] == 2,
          json.dumps(names.get("M 42", {})))
    try:
        with open(os.path.join(env.state, "last-scan.json"), encoding="utf-8") as f:
            _ls = json.load(f)
    except (OSError, ValueError) as e:
        _ls = {"error": str(e)}
    check("OB5 (1.7.5) the scan summary the panel writes names every target with new frames by its display name, "
          "biggest first, and says no other computer holds any (none has a record here)",
          _ls.get("targetNames") == [t["display"] for t in sorted((t for t in s["scan"]["targets"] if t["new"] and not t["skipped"]),
                                                                  key=lambda t: -t["new"])]
          and len(_ls.get("targetNames") or []) >= 3 and _ls.get("elsewhereMachine") is None,
          json.dumps(_ls)[:300])
    check("T2 storage covers both volumes",
          len(s["scan"]["disks"]) == 2 and s["scan"]["disk"] is not None,
          json.dumps(s["scan"].get("disks", [])))
    cs = s["scan"]["calSummary"]
    check("T2 calSummary present with counts",
          cs and cs["total"] == 5 and cs["inLibrary"] == 4, json.dumps(cs))
    check("T2 new calibration set surfaced (post-baseline bias)",
          len(cs["newSets"]) == 1 and cs["newSets"][0]["type"] == "Bias"
          and cs["newSets"][0]["count"] == 1 and cs["newSets"][0]["night"] == "2026-08-01"
          and cs["newSets"][0].get("setKey"),
          json.dumps(cs["newSets"]))
    # ── Pairing preview: real gates, per target ─────────────────────────
    pr = cs.get("pairings") or {}
    mys_rows = {x["type"]: x for x in pr.get("MYSTERY 42", [])}
    m81_rows = {x["type"]: x for x in pr.get("M 81", [])}
    check("T2 pairings cover both ASIAir targets",
          "MYSTERY 42" in pr and "M 81" in pr, json.dumps(list(pr.keys())))
    check("T2 clean flat pairs with MYSTERY 42 only, not questionable",
          mys_rows.get("Flat") and mys_rows["Flat"]["count"] == 1
          and mys_rows["Flat"]["questionable"] is False
          and mys_rows["Flat"]["rotation"] == 120.0,
          json.dumps(pr.get("MYSTERY 42", [])))
    check("T2 M 81 flat pairing flagged questionable (rotation probation)",
          m81_rows.get("Flat") and m81_rows["Flat"]["questionable"] is True,
          json.dumps(pr.get("M 81", [])))
    check("T2 darks and biases pair with M 81",
          m81_rows.get("Dark", {}).get("count") == 1
          and m81_rows.get("Bias", {}).get("count", 0) >= 1,
          json.dumps(pr.get("M 81", [])))
    check("T2 inventory data covers backed-up targets",
          all(k in s["scan"]["targets"][0] for k in ("files", "totalBytes", "display")),
          json.dumps(s["scan"]["targets"][0]))
    check("T2 lastStamp present for date ordering (newest file wins)",
          names["M 81"].get("lastStamp") == "20260720-222000"
          and names["M 42"].get("lastStamp") == "20260119-213000",
          json.dumps({t: names.get(t, {}).get("lastStamp") for t in ("M 81", "M 42")}))
    check("T2 scope badge follows the INCOMING frames' focal length",
          names["M 81"].get("scope") == "Askar 107PHQ"
          and names["MYSTERY 42"].get("scope") == "Askar FRA400",
          json.dumps({t: names.get(t, {}).get("scope") for t in ("M 81", "MYSTERY 42")}))
    # ── Destination preview: predicted Day folders, both devices ────────
    dp = {e["target"]: e for e in s["scan"].get("destPlan", [])}
    check("T2 destPlan covers all three targets",
          {"M 81", "MYSTERY 42", "M 42"} <= set(dp), json.dumps(list(dp)))
    check("T2 M 81 lands in its catalog-named Day 1",
          dp["M 81"]["dayFolder"] == "M 81 - Bode's Galaxy Day 1"
          and dp["M 81"]["askName"] is False and dp["M 81"]["files"] == 2,
          json.dumps(dp.get("M 81")))
    check("T2 unknown target flagged as will-ask-name",
          dp["MYSTERY 42"]["askName"] is True
          and dp["MYSTERY 42"]["dayFolder"] == "MYSTERY 42 Day 1",
          json.dumps(dp.get("MYSTERY 42")))
    check("T2 Seestar day folder predicted",
          dp["M 42"]["device"] == "seestar"
          and dp["M 42"]["dayFolder"] == "M 42_sub Day 1"
          and dp["M 42"]["display"] == "M 42 - Orion Nebula"
          and dp["M 42"]["stack"] and dp["M 42"]["stack"]["subs"] == 30,
          json.dumps(dp.get("M 42")))

    # ── Import ASIAir targets with scan-card decisions:
    #    MYSTERY 42's clean flat TICKED  → links with NO question card
    #    M 81's dark set UNTICKED        → backed up but not linked
    #    M 81's questionable flat        → still asks (No default)
    decisions = {"MYSTERY 42": {mys_rows["Flat"]["setKey"]: True},
                 "M 81": {m81_rows["Dark"]["setKey"]: False}}
    api("/api/import", {"names": ["M 81", "MYSTERY 42"], "calDecisions": decisions})
    s = wait_for(lambda s: s["question"] is not None or s["status"] == "idle", timeout=90)
    seen_kinds, seen_defaults, no_prompts = [], [], []
    while s["question"] is not None:
        q = s["question"]
        seen_kinds.append(q["kind"])
        if q["kind"] == "confirm":
            seen_defaults.append(q.get("default"))
            if q.get("default") == "n":
                no_prompts.append(q["prompt"])
        if q["kind"] == "text":
            api("/api/answer", {"id": q["id"], "value": "Test Nebula"})
        elif q.get("default") == "y":
            api("/api/answer", {"id": q["id"], "value": "y"})
        else:
            api("/api/answer", {"id": q["id"], "value": "n"})   # decline questionable ones
        time.sleep(0.4)
        s = wait_for(lambda s: s["question"] is not None or s["status"] == "idle", timeout=90)
    check("T3 questions were asked inline", "text" in seen_kinds and "confirm" in seen_kinds,
          str(seen_kinds))
    check("T3 pre-ticked flats skipped their card; questionable still asked No-default",
          "n" in seen_defaults and "y" not in seen_defaults, str(seen_defaults))
    check("T3 questionable card is self-describing (set, rotation, vs lights)",
          any("°" in p and "another project" in p.lower() and "lights at" in p
              for p in no_prompts), str(no_prompts))
    s = wait_for(lambda s: s["status"] == "idle", timeout=120)
    check("T3 import finished", "Imported" in (s["lastResult"] or ""), str(s["lastResult"]))
    check("T3 completion payload for the banner",
          bool(s.get("lastDone")) and s["lastDone"]["op"] == "import"
          and s["lastDone"]["frames"] == 3 and s["lastDone"]["targets"] == 2
          and "finishedAt" in s["lastDone"] and "seconds" in s["lastDone"],
          json.dumps(s.get("lastDone")))
    done_notes = [c for c in teh.os_calls(env.root, "notify")
                  if "import complete" in str(c.get("title", ""))]
    check("T3 the panel's own 'import complete' notification is recorded, never shown (1.5.2)",
          bool(done_notes) and (os.name == "nt" or not teh.executed(env.root)),
          json.dumps(teh.os_calls(env.root))[:300] + teh.executed(env.root)[-200:])
    with open(os.path.join(BUILD, "astro-app.py"), encoding="utf-8") as f:
        panel_src = f.read()
    check("U5 ...it goes through eng.notify with the chime (recorded with sound true); "
          "no osascript left in the panel",
          bool(done_notes) and all(c.get("sound") is True for c in done_notes)
          and "osascript" not in panel_src, json.dumps(done_notes)[:300])

    led = env.ledger()
    m81 = [e for e in led["files"].values() if e["target"] == "M 81" and e["origin"] == "import"]
    mys = [e for e in led["files"].values() if e["target"] == "MYSTERY 42" and e["origin"] == "import"]
    check("T4 M 81 frames imported + verified", len(m81) == 2 and all(e["verifiedAtImport"] for e in m81))
    check("T4 naming answer applied", mys and mys[0]["displayName"] == "MYSTERY 42 - Test Nebula",
          str(mys[:1]))
    m81_day = os.path.join(env.dest, "M 81 - Bode's Galaxy", "lights",
                           "M 81 - Bode's Galaxy Day 1", "calibration")
    def n_in(base, sub):
        d = os.path.join(base, sub)
        return len(os.listdir(d)) if os.path.isdir(d) else 0
    check("T4 questionable flats declined via panel", n_in(m81_day, "flats") == 0,
          str(n_in(m81_day, "flats")))
    check("T4 UNTICKED dark set not linked to M 81", n_in(m81_day, "darks") == 0,
          str(n_in(m81_day, "darks")))
    check("T4 biases (no decision) still link silently", n_in(m81_day, "biases") == 1,
          str(n_in(m81_day, "biases")))
    mys_day = os.path.join(env.dest, "MYSTERY 42 - Test Nebula", "lights",
                           "MYSTERY 42 - Test Nebula Day 1", "calibration")
    check("T4 TICKED clean flats linked with no question card",
          n_in(mys_day, "flats") == 1, str(n_in(mys_day, "flats")))
    check("T4 darks link to MYSTERY 42 (untick was target-scoped)",
          n_in(mys_day, "darks") == 1, str(n_in(mys_day, "darks")))
    check("T4 preview matched reality (M 81 Day folder)",
          os.path.isdir(os.path.join(env.dest, "M 81 - Bode's Galaxy", "lights",
                                     dp["M 81"]["dayFolder"])))
    check("T4 Seestar untouched by ASIAir-only selection",
          not [e for e in led["files"].values()
               if e.get("device") == "seestar" and e["origin"] == "import"])

    # ── Import the Seestar project; cleanup question card must appear ───
    api("/api/import", {"names": ["M 42"]})
    s = wait_for(lambda s: s["question"] is not None or s["status"] == "idle", timeout=90)
    cleanup_seen, cleanup_prompt = False, ""
    while s["question"] is not None:
        q = s["question"]
        if "Delete these SAFE" in q["prompt"]:
            cleanup_seen = True
            cleanup_prompt = q["prompt"]
        api("/api/answer", {"id": q["id"], "value": "n"})
        time.sleep(0.4)
        s = wait_for(lambda s: s["question"] is not None or s["status"] == "idle", timeout=90)
    s = wait_for(lambda s: s["status"] == "idle", timeout=120)
    check("T5 SAFE cleanup arrived as a question card", cleanup_seen)
    check("T5 ...and the card itself names the folders it would delete (1.4.3)",
          cleanup_seen and "M 42_sub" in cleanup_prompt
          and "verified byte for byte" in cleanup_prompt, cleanup_prompt)
    check("T5 declining kept the source on the Seestar",
          os.path.isdir(os.path.join(env.myworks, "M 42_sub")))
    led = env.ledger()
    s42 = [e for e in led["files"].values()
           if e.get("device") == "seestar" and e["origin"] == "import"]
    check("T5 Seestar frames imported + verified (subs + stack)",
          len(s42) == 3 and all(e["verifiedAtImport"] for e in s42), str(len(s42)))
    day1 = os.path.join(env.sdest30, "M 42 - Orion Nebula", "M 42_sub Day 1")
    check("T5 Seestar files on disk", os.path.isdir(day1) and len(os.listdir(day1)) == 2)
    check("T5 preview matched reality (Seestar Day folder)",
          os.path.isdir(os.path.join(env.sdest30, dp["M 42"]["display"],
                                     dp["M 42"]["dayFolder"])))
    check("T5 completion payload after Seestar import",
          bool(s.get("lastDone")) and s["lastDone"]["frames"] == 2
          and s["lastDone"]["targets"] == 1, json.dumps(s.get("lastDone")))
    # (2 = the sub lights; the stacked file is reported separately in the log)
    # banner must SURVIVE a rescan (only a new import/report clears it) ──
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    check("T5 banner survives a rescan", bool(s.get("lastDone")),
          json.dumps(s.get("lastDone")))

    # ── Report + dashboard through the panel ────────────────────────────
    api("/api/report", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["hasReport"], timeout=60)
    check("T6 a new operation clears the banner", s.get("lastDone") is None,
          json.dumps(s.get("lastDone")))
    text = api("/api/report-text")["text"]
    check("T6 report available in panel", "SAFE TO CLEAR" in text and "M 81" in text)
    check("T6 report has the Seestar section", "SEESTAR" in text.upper())
    dash = urllib.request.urlopen(URL + "/dashboard", timeout=15).read().decode()
    check("T6 dashboard serves with data", "__DATA__" not in dash and "M 81" in dash)

    # ── Idempotence: rescan shows nothing new ───────────────────────────
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    check("T7 rescan shows nothing new",
          all(t["new"] == 0 for t in s["scan"]["targets"]), json.dumps(s["scan"])[:200])
    check("T7 scan payload carries the honesty notes field",
          "notes" in s["scan"], json.dumps(list(s["scan"].keys())))

    # ── T8: only the local page may drive the panel (Host/Origin gate) ──
    import http.client

    def raw_status(method, path, host_hdr, origin=None, body=None,
                   ctype="application/json", token=True, want_headers=False):
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
        headers = {"Host": host_hdr, "Content-Type": ctype}
        if token:
            headers["X-Astro-Token"] = TOKEN["v"]
        if origin:
            headers["Origin"] = origin
        c.request(method, path,
                  body=json.dumps(body) if body is not None else None,
                  headers=headers)
        resp = c.getresponse()
        st, hdrs = resp.status, dict(resp.getheaders())
        resp.read()
        c.close()
        return (st, hdrs) if want_headers else st

    check("T8 spoofed Host is refused (DNS rebinding shield)",
          raw_status("POST", "/api/scan", "evil.example.com", body={}) == 403)
    check("T8 foreign Origin is refused (drive-by POST shield)",
          raw_status("POST", "/api/answer", f"127.0.0.1:{PORT}",
                     origin="https://evil.example.com",
                     body={"value": "y"}) == 403)
    check("T8 the local page itself still passes",
          raw_status("GET", "/api/ping", f"127.0.0.1:{PORT}",
                     origin=f"http://127.0.0.1:{PORT}") == 200)
    # 1.4.3 (review V1/V2/V8)
    check("T8 a page on ANOTHER localhost port is refused (exact origin, V1)",
          raw_status("POST", "/api/scan", f"127.0.0.1:{PORT}",
                     origin=f"http://localhost:{PORT + 1}", body={}) == 403)
    check("T8 a text/plain 'simple request' is refused (no preflight dodge)",
          raw_status("POST", "/api/scan", f"127.0.0.1:{PORT}", body={},
                     ctype="text/plain") == 403)
    check("T8 a POST without the per-launch token is refused",
          raw_status("POST", "/api/scan", f"127.0.0.1:{PORT}", body={}, token=False) == 403)
    check("T8 an answer that doesn't name its card is refused",
          api("/api/answer", {"value": "y"}).get("_status") == 400)
    check("T8 a non-object JSON body is refused, not crashed on",
          raw_status("POST", "/api/import", f"127.0.0.1:{PORT}", body=["M 42"]) == 400)
    check("T8 names must be a list (a string was once imported letter by letter)",
          api("/api/import", {"names": "M 42"}).get("_status") == 400)
    st, hdrs = raw_status("GET", "/", f"127.0.0.1:{PORT}", want_headers=True)
    check("T8 the panel can't be framed by another site (clickjacking, V2)",
          "frame-ancestors 'none'" in hdrs.get("Content-Security-Policy", "")
          and hdrs.get("X-Frame-Options") == "DENY", json.dumps(hdrs))

    # ── T9: an answer only lands on the question that is actually pending ──
    check("T9 an answer with no question pending is ignored",
          api("/api/answer", {"id": 1, "value": "y"}).get("ok") is False)
    env.add_seestar_sub("M 42", "20260620-231500")
    api("/api/scan", {})
    wait_for(lambda s: s["status"] == "idle" and s["scan"])
    api("/api/import", {"names": ["M 42"]})
    s = wait_for(lambda s: s["question"] is not None, timeout=90)
    qid = s["question"]["id"]
    try:
        with open(os.path.join(env.state, "import.lock"), encoding="utf-8") as f:
            held = json.load(f)
    except (OSError, ValueError):
        held = {}
    check("U6 while the panel works, import.lock says the panel holds it (what: panel)",
          held.get("what") == "panel", json.dumps(held))
    no_token = raw_status("POST", "/api/quit", f"127.0.0.1:{PORT}", body={}, token=False)
    busy = api("/api/quit", {})
    check("U8 /api/quit needs the token (403) and is refused mid-import (409 busy); a card on its "
          "own and an operation on its own are each checked in-process (U8 below)",
          no_token == 403 and busy.get("_status") == 409 and busy.get("ok") is False
          and busy.get("reason") == "busy", json.dumps([no_token, busy]))
    stale = api("/api/answer", {"id": 999999, "value": "y"})
    s2 = api("/api/state")
    check("T9 a stale-id answer is refused and the card survives",
          stale.get("ok") is False and s2["question"] is not None
          and s2["question"]["id"] == qid, json.dumps(s2.get("question")))
    check("T9 the matching-id answer resolves the card",
          api("/api/answer", {"id": qid, "value": "n"}).get("ok") is True)
    wait_for(lambda s: s["status"] == "idle", timeout=120)
    check("T9 declining kept the source on the Seestar (default-No intact)",
          os.path.isdir(os.path.join(env.myworks, "M 42_sub")))

    # ── T10 (1.4.2): a JPEG preview beside an imported FIT is NOT new work ──
    with open(os.path.join(env.myworks, "M 42_sub", "20260620-231500.jpg"),
              "wb") as jf:
        jf.write(b"\xff\xd8\xff\xe0panel-jpg" + b"k" * 300)
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    m42 = [t for t in s["scan"]["targets"] if t["name"] == "M 42"]
    check("T10 a preview beside an imported FIT shows no new work on the panel",
          m42 and m42[0]["new"] == 0, json.dumps(m42))
    check("T10 ...and raises no attention note (it has its FIT twin)",
          not any("JPEG" in n for n in s["scan"].get("notes", [])),
          json.dumps(s["scan"].get("notes")))
    led = env.ledger()
    check("T10 nothing was ledgered for the preview",
          not [e for e in led["files"].values() if e.get("sourceType") == "sub-jpg"])
    # ── T11 (1.4.2): rows say what the new files ARE ──
    env.add_seestar_sub("M 76", "20260923-221000")
    env.add_seestar_sub("M 76", "20260923-221100")
    env.add_seestar_stack("M 97", 458, "20260923-230000")      # stack-only project
    env.add_seestar_panel("M 76_mosaic", "20260923-224000")    # its panels row is "M 76" too
    env.add_seestar_nondso("Lunar_photo", "Lunar_20260923-220000.fit",
                           creator="ZWO Seestar S30 Pro")
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    m76 = [t for t in s["scan"]["targets"] if t["name"] == "M 76"]
    m97 = [t for t in s["scan"]["targets"] if t["name"] == "M 97"]
    check("T11 a subs row says how many subs and how much integration",
          m76 and m76[0]["new"] == 2 and "2 subs" in m76[0]["what"]
          and "integration" in m76[0]["what"] and m76[0]["unit"] == "frames", json.dumps(m76))
    check("T11 a stack-only row says 'stack · up to N subs', not '1 frame'",
          m97 and m97[0]["unit"] == "stack" and "1 stack of up to 458 subs" in m97[0]["what"],
          json.dumps(m97))
    rows = s["scan"]["targets"]
    dso76 = [t for t in m76 if "(panels)" not in t["display"]]
    others = [t for t in rows if t["device"] == "seestar"
              and ("(panels)" in t["display"] or "Lunar" in t["display"])]
    check("T11 every discard link is keyed by its own camera folder (never a shared name)",
          dso76 and dso76[0].get("discardId") == "M 76_sub" and len(others) == 2
          and sorted(t.get("discardId") for t in others) == ["Lunar_photo", "M 76_mosaic_pt"],
          json.dumps([(t["display"], t.get("discardId")) for t in rows]))

    # ── T12 (1.4.2): discard from the panel, typed confirmation ──
    api("/api/discard", {"name": "M 76_sub"})
    s = wait_for(lambda s: s["question"] is not None or s["status"] == "idle", timeout=90)
    q = s["question"] or {}
    check("T12 discard asks on a typed card that says NEVER backed up",
          q.get("kind") == "typed" and q.get("expect") == "DISCARD"
          and "NEVER been backed up" in q.get("prompt", ""), json.dumps(q))
    api("/api/answer", {"id": q.get("id"), "value": "yes please"})
    s = wait_for(lambda s: s["status"] == "idle", timeout=90)
    check("T12 anything but DISCARD cancels and deletes nothing",
          os.path.isfile(os.path.join(env.myworks, "M 76_sub", "20260923-221000.fit"))
          and "cancelled" in (s.get("lastResult") or ""), json.dumps(s.get("lastResult")))
    api("/api/discard", {"name": "M 76_sub"})
    s = wait_for(lambda s: s["question"] is not None, timeout=90)
    typed_id = s["question"]["id"]
    first = api("/api/answer", {"id": typed_id, "value": "DISCARD"})
    second = api("/api/answer", {"id": typed_id, "value": "nope"})   # a double click
    check("T12 the first answer wins; a second answer to the same card is refused",
          first.get("ok") is True and second.get("ok") is False, json.dumps([first, second]))
    s = wait_for(lambda s: (s["question"] is not None and s["question"]["id"] != typed_id)
                 or s["status"] == "idle", timeout=90)
    if s["question"] is not None:                     # the never-import-list offer
        api("/api/answer", {"id": s["question"]["id"], "value": "n"})
    s = wait_for(lambda s: s["status"] == "idle", timeout=90)
    led = env.ledger()
    disc = [v for v in (led.get("discarded") or {}).values() if v.get("target") == "M 76"]
    check("T12 typed DISCARD deletes from the camera and records both files first",
          not os.path.isdir(os.path.join(env.myworks, "M 76_sub")) and len(disc) == 2
          and all(v.get("sha256") for v in disc), json.dumps(s.get("lastResult")))
    check("T12 ...only that target: the same-named mosaic panels are untouched",
          os.path.isfile(os.path.join(env.myworks, "M 76_mosaic_pt", "20260923-224000.fit"))
          and (s.get("lastResult") or "").startswith("Discarded M 76 - "),
          json.dumps(s.get("lastResult")))
    api("/api/discard", {"name": "M 42"})               # imported + verified earlier
    s = wait_for(lambda s: s["question"] is not None or s["status"] == "idle", timeout=90)
    q = s["question"] or {}
    check("T12 an already-backed-up target gets the ordinary SAFE card, not the typed one",
          q.get("kind") == "confirm" and "Delete these SAFE source folders" in q.get("prompt", ""),
          json.dumps(q))
    if q:
        api("/api/answer", {"id": q["id"], "value": "n"})
    s = wait_for(lambda s: s["status"] == "idle" and s["question"] is None, timeout=90)
    check("T12 ...declining it keeps the folder, and the panel says why",
          os.path.isdir(os.path.join(env.myworks, "M 42_sub"))
          and "already backed up" in (s.get("lastResult") or ""), json.dumps(s.get("lastResult")))

    # ── T13 (1.4.3): the inventory tells the truth, and a declined SAFE
    #    clear can be reached again from the panel ──
    with open(os.path.join(env.myworks, "M 42_sub", "20260119-210000.jpg"), "wb") as jf:
        jf.write(b"\xff\xd8\xff\xe0preview" + b"p" * 50)      # a preview: fine
    with open(os.path.join(env.myworks, "M 42_sub", "stray-no-fit.jpg"), "wb") as jf:
        jf.write(b"\xff\xd8\xff\xe0orphan" + b"o" * 50)       # the only copy of something
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    m42 = [t for t in s["scan"]["targets"] if t["name"] == "M 42"]
    check("T13 a target with no new frames but an unproven file is NOT 'backed up'",
          m42 and m42[0]["new"] == 0 and m42[0]["safeState"] == "notsafe"
          and m42[0]["unproven"] == 1 and not m42[0].get("clearId"), json.dumps(m42))
    api("/api/discard", {"name": "M 42_sub"})
    s = wait_for(lambda s: s["question"] is not None or s["status"] == "idle", timeout=90)
    q = s["question"] or {}
    check("T13 discard on a mix offers ONLY the never-backed-up file",
          q.get("kind") == "typed" and "1 JPEG with no FIT" in q.get("prompt", "")
          and "stay on the camera" in q.get("prompt", ""), json.dumps(q))
    if q:
        api("/api/answer", {"id": q["id"], "value": "DISCARD"})
    s = wait_for(lambda s: s["status"] == "idle" and s["question"] is None, timeout=90)
    check("T13 ...which goes, and the backed-up frames stay",
          not os.path.exists(os.path.join(env.myworks, "M 42_sub", "stray-no-fit.jpg"))
          and os.path.isfile(os.path.join(env.myworks, "M 42_sub", "20260119-210000.fit")),
          json.dumps(s.get("lastResult")))
    check("T13 a discard shows a banner, not just a grey line",
          (s.get("lastDone") or {}).get("op") == "discard", json.dumps(s.get("lastDone")))
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    m42 = [t for t in s["scan"]["targets"] if t["name"] == "M 42"]
    check("T13 now everything left is proven: the row offers clear…",
          m42 and m42[0]["safeState"] == "safe" and m42[0].get("clearId") == "M 42_sub",
          json.dumps(m42))
    api("/api/clear", {"name": "M 42_sub"})
    s = wait_for(lambda s: s["question"] is not None or s["status"] == "idle", timeout=90)
    q = s["question"] or {}
    check("T13 clear… asks on the SAFE card, which lists the folders",
          q.get("kind") == "confirm" and q.get("default") == "n"
          and "M 42_sub" in q.get("prompt", ""), json.dumps(q))
    if q:
        api("/api/answer", {"id": q["id"], "value": "y"})
    s = wait_for(lambda s: s["status"] == "idle" and s["question"] is None, timeout=90)
    check("T13 ...Yes clears it the SAFE way and says so",
          not os.path.isdir(os.path.join(env.myworks, "M 42_sub"))
          and (s.get("lastDone") or {}).get("op") == "clear"
          and "Cleared" in (s.get("lastResult") or ""), json.dumps(s.get("lastResult")))
    r = subprocess.run([sys.executable, teh.SCRIPT, "--status", "--json"], env=env.env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       stdin=subprocess.DEVNULL, timeout=120)
    try:
        want = json.loads(r.stdout)
    except ValueError:
        want = {"error": (r.stdout + r.stderr)[-200:]}
    st1 = wait_status(lambda x: x == want)
    n = st1.get("onlyHere") if isinstance(st1, dict) else None
    check("U9 after the SAFE clear the status line counts the frames now only here "
          "(the same as the CLI's --status)",
          isinstance(n, int) and n >= 1 and st1 == want and st1.get("safe") is False
          and st1.get("text") == f"{n:,} frame{'' if n == 1 else 's'} only on {HERE_WORDS}",
          json.dumps([st1, want]))
    # never-import list: a skipped target with new frames is NOT backed up
    env.add_seestar_sub("NGC 7000", "20260924-213000")
    r = api("/api/skip", {"name": "NGC 7000", "skip": True})
    s = wait_for(lambda s: s["status"] == "idle", timeout=30)
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    ngc = [t for t in s["scan"]["targets"] if t["name"] == "NGC 7000"]
    check("T13 a never-import target with new frames is flagged as such, not 'backed up'",
          ngc and ngc[0]["skipped"] and ngc[0]["new"] == 1
          and ngc[0]["safeState"] == "notsafe", json.dumps(ngc))
    api("/api/skip", {"name": "NGC 7000", "skip": False})
    s = wait_for(lambda s: s["status"] == "idle", timeout=30)
    api("/api/scan", {})
    s = wait_for(lambda s: s["status"] == "idle" and s["scan"])
    ngc = [t for t in s["scan"]["targets"] if t["name"] == "NGC 7000"]
    check("T13 'import again' takes it off the list — offered as new work",
          ngc and not ngc[0]["skipped"] and ngc[0]["new"] == 1, json.dumps(ngc))

    # ── U9: the status line follows ledger.json (the PC sweep's stamps) ──
    led_path = os.path.join(env.state, "ledger.json")
    led = env.ledger()
    for row in led["files"].values():
        if row.get("clearedFromCamera") and row.get("verifiedAtImport"):
            row["archiveVerifiedAt"] = "2026-09-26T120000"
    with open(led_path + ".u9", "w") as f:
        json.dump(led, f)
    os.replace(led_path + ".u9", led_path)
    st2 = wait_status(lambda x: x["safe"])
    check("U9 ...and recomputed when ledger.json changes (all now PC-verified): 'Everything is safe'",
          st2 == {"safe": True, "onlyHere": 0, "text": "Everything is safe",
                  "machine": HERE_MACHINE}, json.dumps(st2))

    # ── U8 (1.5.3): an idle panel quits on /api/quit ──
    bye = api("/api/quit", {})
    t0 = time.time()
    while answers(URL) and time.time() - t0 < 15:
        time.sleep(0.2)
    check("U8 an idle panel quits on /api/quit (200, ok) and the port then stops answering",
          bye.get("ok") is True and "_status" not in bye and not answers(URL), json.dumps(bye))
finally:
    proc.terminate()
    proc.wait(timeout=30)

# ── T14 (1.4.3): a brand-new user imports from the panel with no ledger ──
env2 = teh.Env("APP2", asiair=False, seestar=True)
env2.add_seestar_sub("M 33", "20260924-213000")
env2.add_seestar_sub("M 33", "20260924-213100")
PORT2 = int(env2.env["ASTRO_PANEL_PORT"])
URL2 = f"http://127.0.0.1:{PORT2}"
env2.env["ASTRO_ARCHIVE_URL"] = "smb://astro@TESTPC/AstroImageData"   # test mode only records a mount
proc2 = start_panel(env2, PORT2)
try:
    own_panel(URL2, env2, proc2, "T14 the second panel answers with its own instance id")
    load_token(URL2)
    api("/api/scan", {}, url=URL2)
    t0 = time.time()
    while time.time() - t0 < 60:
        s = api("/api/state", url=URL2)
        if s["status"] == "idle" and s["scan"]:
            break
        time.sleep(0.3)
    m33 = [t for t in s["scan"]["targets"] if t["name"] == "M 33"]
    check("T14 with no ledger the scan offers everything as new (no baseline needed)",
          m33 and m33[0]["new"] == 2 and not s["scan"]["hasLedger"], json.dumps(m33))
    api("/api/import", {"names": ["M 33"]}, url=URL2)
    t0 = time.time()
    while time.time() - t0 < 90:
        s = api("/api/state", url=URL2)
        if s.get("question"):
            api("/api/answer", {"id": s["question"]["id"], "value": "n"}, url=URL2)
        elif s["status"] == "idle" and time.time() - t0 > 1:
            break
        time.sleep(0.3)
    led = env2.ledger()
    copied = [e for e in led["files"].values() if e.get("verifiedAtImport")]
    check("T14 ...and the first import really copies and verifies them",
          len(copied) == 2 and any(os.path.isdir(os.path.join(env2.sdest30, d))
                                   for d in os.listdir(env2.sdest30)),
          json.dumps(s.get("lastResult")))

    # ── fix c (1.7.0): the panel's import ships straight away when the share
    #    is already up, as a Terminal import does; it never asks Finder to connect ──
    log1 = [str(x) for x in s.get("log") or []]
    check("T14 with the share down the panel's import says nothing about the archive and "
          "doesn't ask Finder to connect (1.7.0)",
          not any(w in x for x in log1 for w in ("not reachable", "Finder", "Shipped"))
          and not teh.os_calls(env2.root, "mount"),
          json.dumps(log1[-4:]) + json.dumps(teh.os_calls(env2.root))[:300])
    os.makedirs(os.path.join(env2.archive, "S30P"))
    env2.add_seestar_sub("M 33", "20260925-213000")
    api("/api/scan", {}, url=URL2)
    t0 = time.time()
    while time.time() - t0 < 60:
        s = api("/api/state", url=URL2)
        if s["status"] == "idle" and s["scan"]:
            break
        time.sleep(0.3)
    api("/api/import", {"names": ["M 33"]}, url=URL2)
    t0 = time.time()
    while time.time() - t0 < 90:
        s = api("/api/state", url=URL2)
        if s.get("question"):
            api("/api/answer", {"id": s["question"]["id"], "value": "n"}, url=URL2)
        elif s["status"] == "idle" and time.time() - t0 > 1:
            break
        time.sleep(0.3)
    ship_log = os.path.join(env2.archive, "_verify", *(("pc", "shipped-pc.jsonl") if os.name == "nt"
                                                      else ("mac", "shipped.jsonl")))
    try:
        with open(ship_log, encoding="utf-8") as f:
            shipped = [r for r in (json.loads(x) for x in f if x.strip()) if r.get("state") == "shipped"]
    except OSError:
        shipped = []
    on_e = [f for _dp, _dn, fs in os.walk(os.path.join(env2.archive, "S30P")) for f in fs]
    check("T14 with the share up the panel's import files every frame not yet shipped into the "
          "archive straight away, and says so (fix c, 1.7.0)",
          len(shipped) == 3 and len(on_e) == 3
          and any("Shipped 3 file(s)" in str(x) for x in s.get("log") or [])
          and not teh.os_calls(env2.root, "mount"),
          json.dumps([str(x) for x in s.get("log") or []][-6:]) + str(on_e))
finally:
    proc2.terminate()
    proc2.wait(timeout=30)

# ── U3 (1.5.3): the panel never works on a ledger from a newer importer ──
# The engine refuses to save it; the panel must refuse before it copies or
# deletes anything, not only at the save (like the CLI): an import, the SAFE
# clear, a discard and the report. M 51 is backed up first (under ledger v1,
# kept on the camera) so a clear there would really delete; M 52 is new.
# Every card a refused operation should never show is answered YES here.
env3 = teh.Env("APP3", asiair=False, seestar=True)
m51 = env3.add_seestar_sub("M 51", "20260924-213000")
r = subprocess.run([sys.executable, teh.SCRIPT, "--no-ship"], input="n\nn\nn\nn\n",
                   env=dict(env3.env, ASTRO_STDIN_PROMPTS="1"), capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=120)
m52 = env3.add_seestar_sub("M 52", "20260925-213000")
led3 = os.path.join(env3.state, "ledger.json")
with open(led3, encoding="utf-8") as f:
    newer3 = json.load(f)
backed = [e for e in newer3.get("files", {}).values()
          if e.get("target") == "M 51" and e.get("verifiedAtImport")]
newer3["version"] = 2                          # the app's newer ledger, rows and all
with open(led3, "w", encoding="utf-8") as f:
    json.dump(newer3, f)
def u3_bytes():
    out = {}
    for p in (led3, led3 + ".bak"):
        if os.path.exists(p):
            with open(p, "rb") as f:
                out[os.path.basename(p)] = f.read()
    return out
led3_bytes = u3_bytes()
def u3_copies():
    return sorted(os.path.join(d, n) for d, _, fs in os.walk(env3.sdest30) for n in fs
                  if n.lower().endswith(".fit"))
copies3 = u3_copies()
PORT3 = int(env3.env["ASTRO_PANEL_PORT"])
URL3 = f"http://127.0.0.1:{PORT3}"
proc3 = start_panel(env3, PORT3)
u3 = {"setup": bool(backed) and len(copies3) == 1, "said": {}}

def u3_op(path, body):
    """Run one operation on panel 3 to the end, saying yes to any card."""
    api(path, body, url=URL3)
    t0, s = time.time(), {}
    while time.time() - t0 < 60:
        s = api("/api/state", url=URL3)
        q = s.get("question")
        if q:
            val = q.get("expect") or ("y" if q.get("kind") == "confirm" else "")
            api("/api/answer", {"id": q["id"], "value": val}, url=URL3)
        elif s["status"] == "idle" and time.time() - t0 > 1:
            break
        time.sleep(0.3)
    return s

try:
    own_panel(URL3, env3, proc3, "U3 a panel on a newer importer's ledger (v2) answers as itself")
    load_token(URL3)
    api("/api/scan", {}, url=URL3)
    t0 = time.time()
    while time.time() - t0 < 60:
        s = api("/api/state", url=URL3)
        if s["status"] == "idle" and s["scan"]:
            break
        time.sleep(0.3)
    s = u3_op("/api/import", {"names": ["M 52"]})
    u3["said"]["import"] = s.get("lastResult")
    u3["log"] = [ln for ln in s.get("log") or [] if "newer version" in str(ln)][-2:]
    u3["copied"] = u3_copies() != copies3
    for what, path, body in (("clear", "/api/clear", {"name": "M 51_sub"}),
                             ("discard", "/api/discard", {"name": "M 52_sub"}),
                             ("report", "/api/report", {})):
        u3["said"][what] = u3_op(path, body).get("lastResult")
    u3["same"] = u3_bytes() == led3_bytes
    u3["camera"] = [os.path.isfile(m51), os.path.isfile(m52)]
    u3["copies"] = u3_copies() == copies3
finally:
    proc3.terminate()
    proc3.wait(timeout=30)
check("U3 ...an import there is refused before anything is copied, and says why; "
      "the ledger and its .bak byte-identical",
      u3.get("setup") is True and u3.get("same") is True and u3.get("copied") is False
      and "newer version" in str(u3["said"].get("import")) and bool(u3.get("log")),
      json.dumps(u3)[:600])
check("U3 ...and so are the panel's SAFE clear, discard and report: each says why, both "
      "camera files stay, nothing is copied and the ledger is byte-identical",
      u3.get("setup") is True
      and all("newer version" in str(u3["said"].get(k)) for k in ("clear", "discard", "report"))
      and u3.get("camera") == [True, True] and u3.get("copies") is True
      and u3.get("same") is True, json.dumps(u3)[:600])

# ── U9 (1.5.3): the status line tells the truth when the ledger can't be read ──
# The panel shows status_summary's own words, and never keeps an earlier line
# ("Everything is safe", "1 frame only on the Mac") after it fails to work one out.
env4 = teh.Env("APP4", asiair=False, seestar=False)
os.makedirs(env4.state)
led4 = os.path.join(env4.state, "ledger.json")
def put4(path, data):
    with open(path + ".t", "wb") as f:
        f.write(data)
    os.replace(path + ".t", path)
ONE_HERE = json.dumps({"version": 1, "calibration": {}, "files": {
    "MyWorks/M 42_sub/20260901-000000.fit": {
        "target": "M 42", "filename": "20260901-000000.fit", "device": "seestar",
        "camera": "ZWO Seestar S50 Pro", "sourceType": "sub", "origin": "import",
        "size": 2880, "verifiedAtImport": True, "clearedFromCamera": True}}}).encode()
UNKNOWN = {"safe": False, "onlyHere": None, "text": "Status unknown: the ledger can't be read",
           "machine": HERE_MACHINE}
put4(led4, json.dumps({"version": 1, "files": {}, "calibration": {}}).encode())
PORT4 = int(env4.env["ASTRO_PANEL_PORT"])
URL4 = f"http://127.0.0.1:{PORT4}"
proc4 = start_panel(env4, PORT4)
u4, page4 = {}, ""

def status4(pred, timeout=30):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        last = status_line(URL4)
        if isinstance(last, dict) and STATUS_KEYS <= set(last) and pred(last):
            break
        time.sleep(0.3)
    return last

try:
    own_panel(URL4, env4, proc4, "U9 a panel for the status-line checks answers as itself")
    page4 = load_token(URL4)
    u4["good"] = status4(lambda x: True)
    put4(led4, b"{not json")
    put4(led4 + ".bak", b"{not json")
    u4["corrupt"] = status4(lambda x: x["text"] != (u4.get("good") or {}).get("text"))
    u4["corruptState"] = in_state(api("/api/state", url=URL4))
    put4(led4, ONE_HERE)
    u4["one"] = status4(lambda x: x["onlyHere"] == 1)
    put4(led4, ONE_HERE + b"\xff")          # the engine can't even open it (exit 1)
    u4["broken"] = status4(lambda x: x["onlyHere"] != 1)
    u4["brokenState"] = in_state(api("/api/state", url=URL4))
    for p in (led4, led4 + ".bak"):
        os.remove(p)
    u4["none"] = status4(lambda x: x["text"] != UNKNOWN["text"])
finally:
    proc4.terminate()
    proc4.wait(timeout=30)
check("U9 ledger and .bak unreadable: the panel shows status_summary's own 'Status unknown: "
      "the ledger can't be read' (never hidden, never safe), in /api/status and /api/state",
      (u4.get("good") or {}).get("text") == "Everything is safe" and u4.get("corrupt") == UNKNOWN
      and u4.get("corruptState") == UNKNOWN, json.dumps(u4)[:600])
check("U9 ...a ledger the engine can't even open (a stray byte, a crash): 'Status unknown', "
      "never the line from before ('1 frame only …')",
      (u4.get("one") or {}).get("text") == f"1 frame only on {HERE_WORDS}"
      and u4.get("broken") == UNKNOWN and u4.get("brokenState") == UNKNOWN, json.dumps(u4)[:600])
check("U9 ...and no ledger at all: 'Nothing imported yet'",
      u4.get("none") == {"safe": True, "onlyHere": 0, "text": "Nothing imported yet",
                         "machine": HERE_MACHINE}, json.dumps(u4.get("none")))
TIP = (f"Cleared from the camera; the only verified copy is on this {HERE_MACHINE} "
       "until the archive's sweep checks it" + (" (the 03:30 sweep, then the next ship)" if os.name == "nt" else ""))
check("U9 the status line's tooltip, worded for this computer, explains a count "
      "('… only on this Mac/PC until the archive's sweep checks it')",
      f'const STATUS_TIP="{TIP}";' in page4 and "sl.title=sum.onlyHere?STATUS_TIP" in page4,
      re.findall(r"const STATUS_TIP=.*", page4)[:1])

# ── AP (1.5.4, backlog 13): an astropy that won't load fails only the one job ──
# A fake astropy that raises on import comes first on the panel's PYTHONPATH.
# Before 1.5.4 the engine's sys.exit ended the worker thread: an empty banner,
# no reason, and the page's automatic rescan printed the same red lines again
# every second. Now each job fails with the real reason in the banner, and
# the log says it once.
env5 = teh.Env("APP5", asiair=False, seestar=True)
env5.add_seestar_sub("M 42", "20260119-210000")
FAKE_WHY = "dlopen(_compiler.so): Library not loaded: libfake.dylib (a fake astropy for the test)"
fake5 = os.path.join(env5.root, "fake-astropy")
os.makedirs(os.path.join(fake5, "astropy"))
with open(os.path.join(fake5, "astropy", "__init__.py"), "w", encoding="utf-8") as f:
    f.write(f"raise ImportError({FAKE_WHY!r})\n")
env5.env["PYTHONPATH"] = fake5
PORT5 = int(env5.env["ASTRO_PANEL_PORT"])
URL5 = f"http://127.0.0.1:{PORT5}"
proc5 = start_panel(env5, PORT5)
ap, page5 = {"jobs": []}, ""

def ap_job(path, body):
    """One job on panel 5, to the end: what it started, and the state after."""
    started = api(path, body, url=URL5).get("started")
    t0, s = time.time(), {}
    while time.time() - t0 < 60:
        s = api("/api/state", url=URL5)
        if s.get("status") == "idle" and time.time() - t0 > 0.5:
            break
        time.sleep(0.3)
    red = [ln for ln in s.get("log") or [] if str(ln).startswith("✗")]
    ap["jobs"].append({"started": started, "status": s.get("status"),
                       "lastResult": s.get("lastResult"), "red": len(red)})
    return s

try:
    own_panel(URL5, env5, proc5, "AP a panel whose astropy won't load starts, and answers as itself")
    page5 = load_token(URL5)
    for path, body in (("/api/scan", {}), ("/api/scan", {}), ("/api/import", {"names": ["M 42"]}),
                       ("/api/scan", {})):
        s = ap_job(path, body)
    ap["log"] = [str(ln) for ln in s.get("log") or []]
    ap["alive"] = proc5.poll() is None and api("/api/ping", url=URL5).get("ok") is True
    ap["copied"] = [n for _d, _s, fs in os.walk(env5.sdest30) for n in fs]
finally:
    proc5.terminate()
    proc5.wait(timeout=30)
with open(os.path.join(env5.root, "panel.log"), encoding="utf-8", errors="replace") as f:
    ap["traceback"] = "Traceback" in f.read()
WHY5 = f"ImportError: {FAKE_WHY}"
jobs = ap["jobs"]
check("AP each job fails on its own with the real reason in the banner ('scanning failed: "
      "astropy could not be loaded (ImportError: …)'), and the panel stays up for the next",
      len(jobs) == 4 and all(j["started"] is True and j["status"] == "idle" for j in jobs)
      and all(str(j["lastResult"]).startswith(
          f"{w} failed: astropy could not be loaded ({WHY5}). ")
          for j, w in zip(jobs, ("scanning", "scanning", "importing", "scanning")))
      and ap.get("alive") is True and ap.get("copied") == [] and ap.get("traceback") is False,
      json.dumps(ap)[:700])
fix5 = [ln for ln in ap.get("log", []) if sys.executable in ln and "-m pip install" in ln]
check("AP the log says why once, with the command for this Python; later jobs add no red "
      "lines, and a failed scan stops the page's automatic rescan",
      sum(FAKE_WHY in ln for ln in ap.get("log", [])) == 1 and len(fix5) == 1
      and len(jobs) == 4 and jobs[0]["red"] > 0 and len({j["red"] for j in jobs}) == 1
      and '!(s.lastResult||"").startsWith("scanning failed")' in page5,
      json.dumps({"jobs": jobs, "log": ap.get("log", [])[-8:]})[:700])

# ── U10 (1.5.3): the app runs the panel in-process — make_server() / serve() ──
u10, said = {}, io.StringIO()
computed = []                     # each time the status line is worked out (U9 below)
try:
    with contextlib.redirect_stdout(said):
        spec = importlib.util.spec_from_file_location("astro_app_u10",
                                                      os.path.join(BUILD, "astro-app.py"))
        panel = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(panel)
        # U9 below: the status line then moves only when an operation (or a
        # test) asks it to look, never on its 2-second poll
        panel.STATUS.poll_s = 3600
        real_compute = panel.compute_status

        def spy_compute():
            computed.append(time.time())
            return real_compute()
        panel.compute_status = spy_compute
        u10["instance"] = teh.instance_id(panel.eng.STATE_DIR)
        port = teh.free_port()
        url = f"http://127.0.0.1:{port}"
        srv = panel.make_server(port)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        u10.update(ping=api("/api/ping", url=url), port=panel.PORT == port)
        srv.shutdown()
        srv.server_close()
        t.join(10)
        u10["closed"] = not answers(url)
        port = teh.free_port()
        url = f"http://127.0.0.1:{port}"
        t = threading.Thread(target=panel.serve, args=(port,), kwargs={"open_browser": False},
                             daemon=True)
        t.start()
        t0 = time.time()
        while not answers(url) and time.time() - t0 < 15:
            time.sleep(0.2)
        u10["ping2"] = api("/api/ping", url=url)
        TOKEN["v"] = panel.TOKEN
        u10["quit"] = api("/api/quit", {}, url=url)
        t.join(15)
        u10["ended"] = not t.is_alive() and not answers(url)
except Exception as x:
    u10["error"] = repr(x)
u10["said"] = said.getvalue()[-200:]
check("U10 make_server(port) in-process answers as this panel with PORT set; shutdown() stops it",
      u10.get("instance") and (u10.get("ping") or {}).get("instance") == u10["instance"]
      and u10.get("port") is True and u10.get("closed") is True, json.dumps(u10)[:400])
check("U10 serve(port, open_browser=False) in a thread: it pings, opens no browser, "
      "and returns after /api/quit",
      (u10.get("ping2") or {}).get("ok") is True and (u10.get("quit") or {}).get("ok") is True
      and u10.get("ended") is True
      and not teh.os_calls(os.environ["ASTRO_TEST_ROOT"], "browser"), json.dumps(u10)[:400])

# ── In-process: port 0, /api/quit while busy, and how the status line is
#    worked out (the same panel module, driven directly) ──
ip = {}
IP_LEDGER = None

def ip_ledger(n):
    """A ledger with n frames only on this computer, in the runner's own state."""
    rows = {f"MyWorks/M 42_sub/20260901-{i:06d}.fit": {
        "target": "M 42", "filename": f"20260901-{i:06d}.fit", "device": "seestar",
        "camera": "ZWO Seestar S50 Pro", "sourceType": "sub", "origin": "import",
        "size": 2880, "verifiedAtImport": True, "clearedFromCamera": True} for i in range(n)}
    os.makedirs(panel.eng.STATE_DIR, exist_ok=True)
    tmp = IP_LEDGER + ".t"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "files": rows, "calibration": {}}, f)
    os.replace(tmp, IP_LEDGER)

def ip_status(url, pred, timeout=20):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        last = status_line(url)
        if isinstance(last, dict) and pred(last):
            break
        time.sleep(0.2)
    return last

def ip_idle(timeout=20):
    t0 = time.time()
    while panel.APP.status != "idle" and time.time() - t0 < timeout:
        time.sleep(0.1)
    return panel.APP.status == "idle"

def only_here(n):
    return {"safe": n == 0, "onlyHere": n, "machine": HERE_MACHINE,
            "text": "Everything is safe" if n == 0 else
            f"{n} frame{'' if n == 1 else 's'} only on {HERE_WORDS}"}

try:
    with contextlib.redirect_stdout(said):
        IP_LEDGER = os.path.join(panel.eng.STATE_DIR, "ledger.json")
        srv = panel.make_server(0)                      # port 0: any free one
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        TOKEN["v"] = panel.TOKEN
        ip["port0"] = [panel.PORT, srv.server_address[1]]
        ip["ping0"] = api("/api/ping", url=url)        # the browser's Host names the real port

        # U9: worked out again only when ledger.json changes, and straight
        # after an operation (the 2-second poll is off here)
        ip["first"] = ip_status(url, lambda x: "text" in x)
        n0 = len(computed)
        panel.APP._run("testing", lambda: None, need_camera=False)   # writes nothing
        ip["idle1"] = ip_idle()
        time.sleep(1.5)
        ip["unchanged"] = len(computed) - n0
        panel.APP._run("testing", lambda: ip_ledger(1), need_camera=False)
        ip["idle2"] = ip_idle()
        ip["afterOp"] = ip_status(url, lambda x: x.get("onlyHere") == 1, timeout=15)

        # a failure to work it out: "Status unknown", never the line before
        panel.STATUS_CMD = [sys.executable, "-c", "import sys; sys.exit(3)"]
        ip_ledger(2)
        panel.STATUS.refresh()
        ip["failed"] = ip_status(url, lambda x: x.get("onlyHere") != 1)
        # the app's own command is used when set
        panel.STATUS_CMD = [sys.executable, "-c", "import json; print(json.dumps({'safe': True, "
                            "'onlyHere': 0, 'text': 'from the app', 'machine': 'Mac'}))"]
        ip_ledger(3)
        panel.STATUS.refresh()
        ip["appCmd"] = ip_status(url, lambda x: x.get("text") == "from the app")

        # the default: the engine's --status --json in a child, so this
        # process never builds a State (the whole parsed ledger) for it...
        RealState = panel.eng.State
        made = []

        class CountingState(RealState):
            def __init__(self, *a, **k):
                made.append(1)
                super().__init__(*a, **k)
        panel.eng.State = CountingState
        panel.STATUS_CMD = None
        ip_ledger(4)
        panel.STATUS.refresh()
        ip["child"] = ip_status(url, lambda x: x.get("onlyHere") == 4)
        ip["madeByChild"] = len(made)
        # ...and a frozen app (no Python to run) works it out here, keeping nothing
        sys.frozen = True
        try:
            ip_ledger(5)
            panel.STATUS.refresh()
            ip["frozen"] = ip_status(url, lambda x: x.get("onlyHere") == 5)
        finally:
            del sys.frozen
            panel.eng.State = RealState
        ip["madeFrozen"] = len(made)
        gc.collect()
        ip["alive"] = sum(isinstance(o, RealState) for o in gc.get_objects())

        # U8: /api/quit is refused while an operation runs, and the operation finishes
        gate = threading.Event()

        def slow():
            gate.wait(20)
            panel.APP.last_result = "the slow operation finished"
        panel.APP._run("testing", slow, need_camera=False)
        ip["quitBusy"] = api("/api/quit", {}, url=url)
        ip["stillUp"] = answers(url)
        gate.set()
        ip["idle3"] = ip_idle()
        ip["finished"] = panel.APP.last_result
        # ...and while a card waits for an answer, even with no operation holding the lock
        panel.APP.question = {"id": 424242, "kind": "confirm", "prompt": "test card",
                              "default": "n", "expect": ""}
        try:
            ip["quitCard"] = api("/api/quit", {}, url=url)
            ip["stillUp2"] = answers(url)
        finally:
            panel.APP.question = None
        ip["quitIdle"] = api("/api/quit", {}, url=url)
        t.join(15)
        ip["ended"] = not t.is_alive() and not answers(url)
except Exception as x:
    ip["error"] = repr(x)
check("U10 make_server(0) binds a free port and sets PORT to it, so the page's own requests pass",
      ip.get("port0", [0, 0])[0] == ip.get("port0", [0, 1])[1] != 0
      and (ip.get("ping0") or {}).get("ok") is True, json.dumps(ip)[:400])
check("U9 the status line is not worked out again after an operation that left ledger.json "
      "alone; after one that changed it, it is, straight away (not on a poll)",
      ip.get("idle1") is True and ip.get("unchanged") == 0 and ip.get("idle2") is True
      and ip.get("afterOp") == only_here(1), json.dumps(ip)[:600])
check("U9 when working it out fails, the line says 'Status unknown', never the line before; "
      "an app's own STATUS_CMD is used when set",
      ip.get("failed") == UNKNOWN and (ip.get("appCmd") or {}).get("text") == "from the app",
      json.dumps(ip)[:600])
check("U9 by default the engine's --status --json works it out in a short-lived child: this "
      "process never builds a State (the parsed ledger) for it",
      ip.get("child") == only_here(4) and ip.get("madeByChild") == 0, json.dumps(ip)[:600])
check("U9 ...a frozen app works it out in-process, and no State is kept afterwards",
      ip.get("frozen") == only_here(5) and ip.get("madeFrozen") == 1 and ip.get("alive") == 0,
      json.dumps(ip)[:600])
check("U8 /api/quit while an operation runs: 409 busy, the panel stays up, and the operation "
      "finishes",
      (ip.get("quitBusy") or {}).get("_status") == 409
      and (ip.get("quitBusy") or {}).get("reason") == "busy" and ip.get("stillUp") is True
      and ip.get("idle3") is True and ip.get("finished") == "the slow operation finished",
      json.dumps(ip)[:600])
check("U8 ...and while a question card is pending (no operation holding the lock): 409 busy; "
      "idle again, it quits",
      (ip.get("quitCard") or {}).get("_status") == 409 and ip.get("stillUp2") is True
      and (ip.get("quitIdle") or {}).get("ok") is True and ip.get("ended") is True,
      json.dumps(ip)[:600])

# ── AP (1.5.4): a job the engine ends with sys.exit stops only that job ──
# (the engine's other sys.exit calls, a newer importer's ledger at the save
# for one, reach the panel's worker thread the same way)
apx = {}
try:
    with contextlib.redirect_stdout(said):
        apx["started"] = panel.APP._run("testing", lambda: sys.exit(2), need_camera=False)
        apx["idle"] = ip_idle()
        apx["said"] = panel.APP.last_result
        apx["log"] = [ln for ln in list(panel.APP.log)[-3:] if ln.startswith("✗")]
        apx["next"] = panel.APP._run("testing", lambda: None, need_camera=False)
        apx["idle2"] = ip_idle()
except Exception as x:
    apx["error"] = repr(x)
# 1.10.1: a job that has said "idle" but not yet let go of the lock (its last instant) must not
# cost the next click a "busy (idle)"; a lock held by a job that is really running still refuses
gdr = {}
try:
    with contextlib.redirect_stdout(said):
        panel.APP.oplock.acquire()
        threading.Timer(0.4, panel.APP.oplock.release).start()
        gdr["tail"] = panel.APP._run("testing", lambda: None, need_camera=False)
        gdr["idle"] = ip_idle()
        _gd_hold = threading.Event()
        gdr["slow"] = panel.APP._run("testing", _gd_hold.wait, need_camera=False)
        gdr["busy"] = panel.APP._run("testing", lambda: None, need_camera=False)
        gdr["said"] = panel.APP.last_result
        _gd_hold.set()
        gdr["idle2"] = ip_idle()
except Exception as x:
    gdr["error"] = repr(x)
check("GD panel (1.10.1): a job started in the instant after the last one said idle (its lock not yet let go) "
      "starts all the same; one started while a job is really running is still refused with the reason",
      gdr.get("tail") is True and gdr.get("idle") is True and gdr.get("slow") is True and gdr.get("busy") is False
      and gdr.get("said") == "The importer is busy (testing); try again when it has finished."
      and gdr.get("idle2") is True, json.dumps(gdr))

check("AP a job the engine ends with sys.exit fails on its own: idle again, the banner and "
      "one red line say so, and the next job runs",
      apx.get("started") is True and apx.get("idle") is True
      and apx.get("said") == "testing failed: the engine stopped it (exit code 2). The log says why."
      and apx.get("log") == ["✗ testing stopped by the engine (exit code 2)"]
      and apx.get("next") is True and apx.get("idle2") is True, json.dumps(apx))

# ── AP (1.5.4): in the app the astropy banner fits the app ──
# The app runs this panel in-process, frozen: there is no pip to run against
# it, and no panel to restart. sys.frozen is forced here for one job.
apf, had_frozen = {}, hasattr(sys, "frozen")

def no_astropy():
    raise panel.eng.FitsUnavailable("ImportError: libfake.dylib (the test)")

try:
    with contextlib.redirect_stdout(said):
        for key, frozen in (("web", False), ("app", True)):
            try:
                if frozen:
                    sys.frozen = True
                apf[key + "Started"] = panel.APP._run("scanning", no_astropy, need_camera=False)
                apf[key + "Idle"] = ip_idle()
                apf[key] = panel.APP.last_result
            finally:
                if not had_frozen and hasattr(sys, "frozen"):
                    del sys.frozen
except Exception as x:
    apf["error"] = repr(x)
AP_BANNER = "scanning failed: astropy could not be loaded (ImportError: libfake.dylib (the test)). "
check("AP in the app (sys.frozen forced) the astropy banner says to reinstall FITs Importer App, "
      "then restart the app (no pip command, no panel to restart); the web panel's words are "
      "unchanged",
      apf.get("web") == AP_BANNER + "Install or repair it (the log shows the command), then "
                                    "restart the panel."
      and apf.get("app") == AP_BANNER + "Reinstall FITs Importer App, then restart the app."
      and all(apf.get(k) is True for k in ("webStarted", "webIdle", "appStarted", "appIdle"))
      and hasattr(sys, "frozen") == had_frozen, json.dumps(apf))

# ── U12 (1.5.4): the panel binds without a reverse DNS lookup ──
# http.server's own bind asks socket.getfqdn() for the host's name. In the
# packaged app on the Mac nothing answered, and the panel started 35 s late.
# Here the lookup hangs for 3 s and every call is counted.
u12, asked = {}, []
real_getfqdn = socket.getfqdn

def hanging_getfqdn(name=""):
    asked.append(name)
    time.sleep(3)
    return name

socket.getfqdn = hanging_getfqdn
try:
    with contextlib.redirect_stdout(said):
        t0 = time.time()
        srv = panel.make_server(0)
        u12["secs"] = round(time.time() - t0, 2)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        u12["ping"] = api("/api/ping", url=url)
        u12["want"] = teh.instance_id(panel.eng.STATE_DIR)
        u12["name"] = [srv.server_name, srv.server_port, srv.server_address[1], panel.PORT]
        so = socket.SOL_SOCKET
        if os.name == "nt":      # one panel per port: exclusive, and no SO_REUSEADDR
            u12["rules"] = [bool(srv.socket.getsockopt(so, socket.SO_EXCLUSIVEADDRUSE)),
                            bool(srv.socket.getsockopt(so, socket.SO_REUSEADDR))] == [True, False]
        else:                    # ...and no SO_REUSEPORT, which lets a second process bind it too
            u12["rules"] = [bool(srv.socket.getsockopt(so, socket.SO_REUSEADDR)),
                            bool(srv.socket.getsockopt(so, socket.SO_REUSEPORT))] == [True, False]
        srv.shutdown()
        srv.server_close()
        t.join(10)
except Exception as x:
    u12["error"] = repr(x)
finally:
    socket.getfqdn = real_getfqdn
u12["asked"] = asked
check("U12 make_server never asks socket.getfqdn (made to hang 3 s): it returns in under "
      "1 s, and the panel answers as itself",
      u12.get("asked") == [] and u12.get("secs", 99) < 1
      and (u12.get("ping") or {}).get("ok") is True and u12.get("want")
      and (u12.get("ping") or {}).get("instance") == u12["want"], json.dumps(u12))
check("U12 ...with today's bind rules (SO_REUSEADDR and no SO_REUSEPORT on the Mac; "
      "SO_EXCLUSIVEADDRUSE and no SO_REUSEADDR on Windows: one panel per port), server_name "
      "the address itself and server_port the port bound",
      u12.get("rules") is True and u12.get("name", [0])[0] == "127.0.0.1"
      and len(set(u12.get("name", [0, 1])[1:])) == 1, json.dumps(u12))

# ── AD (1.6.0): Astro Desk, the Archive tab, opens the archive read-only ──
# The tab lists what is still to process and opens folders, image files and
# Siril there. A request without the token, a path outside the archive or a
# program file is refused; in test mode every open is recorded, never done.
envd = teh.Env("APPAD", asiair=False, seestar=False)
ad_arch = envd.archive
def ad_put(*parts):
    p = os.path.join(ad_arch, *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b"\0" * 16)
ad_wiz = ("ZWO Askar Scopes", "Wizard Nebula (NGC 7380)")
ad_put(*ad_wiz, "Wizard Nebula Day 1", "Light_001.fit")
ad_put(*ad_wiz, "WBPP", "masterLight_LUltimate.xisf")
ad_put(*ad_wiz, "Run me.exe")
ad_put(*ad_wiz, "shortcut.lnk")
for r in ("S30P", "S30", "S50", "S50P"):
    os.makedirs(os.path.join(ad_arch, r), exist_ok=True)
ad_ds = os.path.join(envd.root, "obs", "dataset.json")
os.makedirs(os.path.dirname(ad_ds))
with open(ad_ds, "w", encoding="utf-8") as f:
    json.dump({"generatedAt": "2026-10-02 08:00", "targets": [{
        "name": "Wizard Nebula", "codes": ["NGC 7380"], "state": "stacked",
        "programmes": [{"camera": "ASIAir", "hours": 7.5, "nights": 1,
                        "path": "D:\\Astro Image Data\\ZWO Askar Scopes\\Wizard Nebula (NGC 7380)"}],
        "statusCards": [{"camera": "ASIAir", "state": "stacked", "evidence": "1 master"}]}]}, f)
ad_siril = os.path.join(envd.root, "apps", "siril")
os.makedirs(os.path.dirname(ad_siril))
with open(ad_siril, "w") as f:
    f.write("#!/bin/sh\n")
envd.env.update({"ASTRO_OBSERVATORY_DATASET": ad_ds, "ASTRO_SIRIL_EXE": ad_siril})
# 1.15.0: a Final Astro Images folder with a JPG, a TIF and something that is not a picture
ad_fin = os.path.join(envd.root, "finals")
os.makedirs(os.path.join(ad_fin, "prints"))
for _n, _b in (("Wizard final.jpg", b"\xff\xd8\xff a jpg, not a real one"), ("prints/Wizard print.tif", b"II*\0 a tif, not a real one"),
               ("run-me.exe", b"MZ")):
    with open(os.path.join(ad_fin, *_n.split("/")), "wb") as f:
        f.write(_b)
envd.env["ASTRO_FINALS_DIR"] = ad_fin

def ad_tree():
    out = {}
    for root, dirs, fns in os.walk(ad_arch):
        for n in dirs + fns:
            p = os.path.join(root, n)
            out[p] = (os.path.getsize(p) if os.path.isfile(p) else -1, os.path.getmtime(p))
    return out

PORTD = int(envd.env["ASTRO_PANEL_PORT"])
URLD = f"http://127.0.0.1:{PORTD}"
procd = start_panel(envd, PORTD)
try:
    own_panel(URLD, envd, procd, "AD the Astro Desk panel answers with its own instance id")
    tree0 = ad_tree()
    page = urllib.request.urlopen(URLD + "/archive?target=Wizard%20Nebula", timeout=10).read().decode()
    check("AD /archive serves the panel page with its token and the Archive tab",
          'data-tab="archive"' in page and 'id="tab-archive"' in page
          and re.search(r'const TOKEN="[^"]{24,}"', page) is not None)
    load_token(URLD)
    idx = api("/api/archive/index", url=URLD)
    wiz = [i for i in idx.get("items", []) if i.get("rel") == "/".join(ad_wiz)]
    check("AD /api/archive/index joins the dataset (state stacked, 7.5 h) to this archive",
          idx.get("datasetFound") is True and wiz and wiz[0]["state"] == "stacked"
          and wiz[0]["hours"] == 7.5 and idx.get("sirilFound") is True, json.dumps(idx)[:400])
    lst = api("/api/archive/list?rel=" + urllib.parse.quote("/".join(ad_wiz)), url=URLD)
    check("AD /api/archive/list sorts the folder: 1 night with 1 frame, 1 master",
          [n["frames"] for n in lst.get("nights", [])] == [1]
          and [m_["name"] for m_ in lst.get("masters", [])] == ["masterLight_LUltimate.xisf"],
          json.dumps(lst)[:400])
    bad_list = api("/api/archive/list?rel=" + urllib.parse.quote("../state"), url=URLD)
    check("AD listing a path outside the archive is a 404", bad_list.get("_status") == 404, json.dumps(bad_list))

    tok = TOKEN["v"]
    TOKEN["v"] = ""
    no_tok = api("/api/archive/open", {"rel": "/".join(ad_wiz)}, url=URLD)
    TOKEN["v"] = tok
    check("AD opening without the per-launch token is refused (403) and opens nothing",
          no_tok.get("_status") == 403 and not teh.os_calls(envd.root, "open"), json.dumps(no_tok))
    r_folder = api("/api/archive/open", {"rel": "/".join(ad_wiz)}, url=URLD)
    r_master = api("/api/archive/open", {"rel": "/".join(ad_wiz + ("WBPP", "masterLight_LUltimate.xisf"))}, url=URLD)
    r_exe = api("/api/archive/open", {"rel": "/".join(ad_wiz + ("Run me.exe",))}, url=URLD)
    r_lnk = api("/api/archive/open", {"rel": "/".join(ad_wiz + ("shortcut.lnk",))}, url=URLD)
    r_out = api("/api/archive/open", {"rel": "../state"}, url=URLD)
    r_abs = api("/api/archive/open", {"rel": envd.state}, url=URLD)
    opens = teh.os_calls(envd.root, "open")
    check("AD a folder and a master open (recorded in test mode, inside the archive); a program, "
          "a shortcut, a path outside and an absolute path are refused and open nothing",
          r_folder.get("ok") is True and r_master.get("ok") is True
          and [r.get("_status") for r in (r_exe, r_lnk, r_out, r_abs)] == [400] * 4
          and len(opens) == 2 and all(o.get("target", "").startswith(ad_arch) for o in opens),
          json.dumps([r_folder, r_master, r_exe, r_lnk, r_out, r_abs, opens])[:600])
    r_siril = api("/api/archive/siril", {"rel": "/".join(ad_wiz)}, url=URLD)
    launches = teh.os_calls(envd.root, "launch")
    check("AD 'Start Siril here' runs Siril with -d and the target folder (recorded, not started)",
          r_siril.get("ok") is True and len(launches) == 1
          and launches[0].get("args") == ["-d", os.path.join(ad_arch, *ad_wiz)]
          and r_siril.get("workdir") == os.path.join(ad_arch, *ad_wiz) and idx.get("sirilWorkRoot") is None,
          json.dumps([r_siril, launches]))
    os.rename(ad_siril, ad_siril + ".moved")
    r_nosiril = api("/api/archive/siril", {"rel": "/".join(ad_wiz)}, url=URLD)
    r_sfile = api("/api/archive/siril", {"rel": "/".join(ad_wiz + ("WBPP", "masterLight_LUltimate.xisf"))}, url=URLD)
    check("AD with Siril missing the answer says where to set ASTRO_SIRIL_EXE; Siril only starts in a folder",
          r_nosiril.get("ok") is False and "ASTRO_SIRIL_EXE" in (r_nosiril.get("error") or "")
          and r_sfile.get("_status") == 400 and len(teh.os_calls(envd.root, "launch")) == 1,
          json.dumps([r_nosiril, r_sfile]))
    # ── the project layer on the Archive tab (1.7) ─────────────────────────
    check("PL the Archive tab carries the To-process section and its loader",
          'id="deskProjects"' in page and "loadProjects" in page and "data-xopen" in page)
    # The page's script, parse-checked and the new section rendered, in node
    # (a syntax slip anywhere in the inline script would blank every tab)
    import shutil as _sh
    node = _sh.which("node") or next((p for p in ("/opt/node22/bin/node", "/usr/local/bin/node")
                                      if os.path.isfile(p)), None)
    script = re.search(r"<script>(.*?)</script>", page, re.S)
    if node and script:
        r_parse = subprocess.run([node, "-e", "new Function(require('fs').readFileSync(0,'utf8'))"],
                                 input=script.group(1), capture_output=True, text=True, timeout=30)
        check("PL the panel's inline script parses (node)", r_parse.returncode == 0,
              r_parse.stderr[-300:])
        js = script.group(1)
        pieces = [re.search(p_, js, re.S).group(0) for p_ in
                  (r"const MONTHS=[^\n]*", r"const esc=[^\n]*", r"const fmtNight=[^\n]*",
                   r"const PROJ_WHERE=.*?\nfunction projectsHtml\(pj, opts\)\{.*?\n\}\n")]
        fixture = {"ok": True, "opener": "Finder", "command": "python3 ~/bin/astro-import.py --projects",
                   "projects": {"schema": "projects/1", "generated_at": "2026-10-10T08:00:00+00:00",
                                "quiet_period_days": 14, "warnings": ["one warning"],
                                "projects": [{"target_id": "NGC7380", "name": "Wizard <b>Nebula</b>",
                                              "datasets": [
                       {"scope": "FRA400", "scope_name": "Askar FRA400", "site": "Shinfield",
                        "status": "ready_to_process", "nights": 3, "integration_seconds": 27000,
                        "last_session": "2026-09-01", "locations": ["chillblast_archive"],
                        "archive_rel": "/".join(ad_wiz)},
                       {"scope": "S50P", "scope_name": "Seestar S50 Pro", "site": "Shinfield",
                        "status": "in_progress", "nights": 1, "integration_seconds": 100,
                        "last_session": "2026-09-10", "locations": ["chillblast_archive"],
                        "archive_rel": "S50P/Wizard Nebula (NGC 7380)", "calibration": {"applies": False}},
                       {"scope": "S30P", "status": "capturing", "nights": 1, "integration_seconds": 100,
                        "last_session": "2026-10-08", "locations": ["mac-unchecked"], "archive_rel": None}]}]}}
        fixture["projects"]["sources"] = {"snapshots": [{"machine": "Mac", "at": "2026-10-01T08:00:00Z",
                                                          "rows": 5, "age_hours": 240.0}]}
        fixture["projects"]["projects"][0]["datasets"][1]["masters"] = ["masterLight_HOO.xisf"]
        fixture["projects"]["projects"][0]["datasets"][0]["calibration"] = {"applies": True, "darks": 20, "flats": 0, "biases": 50, "shipped": 20, "nights_with": 2, "nights": 3, "missing": ["flats"]}
        fixture["projects"]["warnings"].append("43 unrecognised targets · 624 frames not counted (run --targets-draft to list them)")
        harness = ("let deskSel=null;\n" + "\n".join(pieces) +
                   f"\nprocess.stdout.write(projectsHtml({json.dumps(fixture)}));\n"
                   f"process.stdout.write('\\n---\\n'+projectsHtml({{ok:false,why:'missing',command:'py -3 x'}}));\n"
                   f"process.stdout.write('\\n---\\n'+projectsHtml({json.dumps(fixture)}, {{scope:'Askar FRA400'}}));\n"
                   f"process.stdout.write('\\n---\\n'+projectsHtml({{ok:false,why:'unreadable'}}));\n")
        r_html = node_script(node, harness, timeout=30)
        html, _, rest = r_html.stdout.partition("\n---\n")
        missing, _, rest = rest.partition("\n---\n")
        filtered, _, unreadable = rest.partition("\n---\n")
        check("PL projectsHtml renders the fixture: the name escaped, the dataset's folder on the "
              "button labelled for this computer, hours and nights, the warning, when it was worked "
              "out, and the capturing one's ready-from date; nothing reads 'undefined'",
              r_html.returncode == 0 and "Wizard &lt;b&gt;Nebula&lt;/b&gt;" in html
              and "<b>" not in html and f'data-xopen="{"/".join(ad_wiz)}"' in html
              and "Open in Finder" in html and "7.5 h" in html and "3 nights" in html
              and "⚠ one warning" in html and "Worked out 10 Oct 2026" in html
              and "ready from 23 Oct 2026" in html and "2 min" in html
              and "undefined" not in html and "To process · 1" in html
              and "calibration: 20 darks · 50 bias · no flats" in html and html.count(">calibration:") == 1
              and "In progress · 1" in html and "1 still capturing" in html,
              (r_html.stderr or html)[-500:])
        # 1.11.6 (Brett, 29 Nov 2026: "To process isn't updating as to what it has on local disk")
        fx2 = json.loads(json.dumps(fixture))
        fx2["canMark"] = True
        fx2["sides"] = {"here": "PC", "hereSide": "pc", "there": "Mac", "thereSide": "mac"}
        _d = fx2["projects"]["projects"][0]["datasets"]
        _d[0].update(key="NGC7380|FRA400|Shinfield", capture_state="complete", locations=["chillblast_archive"])
        _d[1].update(key="NGC7380|S50P|Shinfield", capture_state="auto", locations=["chillblast_archive", "pc"])
        _d[2].update(key="NGC7380|S30P|Shinfield", capture_state="auto", locations=["chillblast_archive", "pc"], scope_name="Seestar S30 Pro")
        fx2["projects"]["projects"][0]["datasets"].append(
            {"key": "NGC7380|S30|Shinfield", "scope": "S30", "scope_name": "Seestar S30", "status": "capturing", "capture_state": "open",
             "nights": 1, "integration_seconds": 100, "last_session": "2026-10-08", "locations": [], "archive_rel": None})
        fx2["projects"]["projects"][0]["datasets"].append(
            {"key": "NGC7380|S50|Shinfield", "scope": "S50", "scope_name": "Seestar S50", "status": "done", "capture_state": "auto",
             "nights": 2, "integration_seconds": 7200, "last_session": "2026-08-01", "locations": [], "archive_rel": None,
             "reason": "finished · final of Sun 2 Aug", "done_by": "picture", "printed": "2026-08-09",
             "final_files": [{"name": "Wizard <i>final</i>.jpg", "rel": "prints/Wizard \"final\".jpg", "saved": "2026-08-02", "linked": True}]})
        fx3 = json.loads(json.dumps(fx2)); fx3["canMark"] = False
        h2 = ("let deskSel=null;\n" + "\n".join(pieces) +
              f"\nprocess.stdout.write(projectsHtml({json.dumps(fx2)}));\n"
              f"process.stdout.write('\\n---\\n'+projectsHtml({json.dumps(fx2)}, {{hereOnly:true}}));\n"
              f"process.stdout.write('\\n---\\n'+projectsHtml({json.dumps(fx3)}));\n"
              f"process.stdout.write('\\n---\\n'+projectsHtml({json.dumps(fx2)}, {{hereOnly:true, scope:'Askar FRA400'}}));\n")
        r2 = node_script(node, h2, timeout=30)
        m_all, _, rest2 = r2.stdout.partition("\n---\n")
        m_here, _, rest2 = rest2.partition("\n---\n")
        m_nomark, _, m_none = rest2.partition("\n---\n")
        check("PL (1.11.6) where each project's frames are is a badge on its row ('on this PC' in green, 'on the archive', "
              "or 'not found' when nowhere); 'Only what's on this PC (2)' keeps just those rows; Still capturing is open, "
              "not folded away; a still-capturing row has 'Mark ready to process', one marked by hand says so with Undo, "
              "one kept open likewise; on a computer showing the other's published list there are no such buttons; "
              "and with nothing on this PC for a scope the page says so",
              r2.returncode == 0 and m_all.count('<span class="chip where here">on this PC</span>') == 2
              and m_all.count('<span class="chip where arch">on the archive</span>') == 3
              and '<span class="chip where none" title="Not found on either computer or the archive.">not found anywhere</span>' in m_all
              and "Only what's on this PC (2)</label>" in m_all and 'id="deskHere">' in m_all and 'id="deskHere" checked>' in m_here
              and '<details class="ad-sec" id="adsec-capturing" open><summary class="eyebrow">Still capturing · 2' in m_all
              and m_all.count('data-cstate="complete"') == 1 and 'data-ckey="NGC7380|S30P|Shinfield" data-cstate="complete"' in m_all
              and ">Mark ready to process</button>" in m_all
              and 'Marked ready by you.<button type="button" data-ckey="NGC7380|FRA400|Shinfield" data-cstate="auto"' in m_all
              and 'Kept open by you.<button type="button" data-ckey="NGC7380|S30|Shinfield" data-cstate="auto"' in m_all
              and "To process · 1" not in m_here and "In progress · 1" in m_here and "Still capturing · 1" in m_here
              and m_here.count('class="ad-row') == 2 and "data-ckey" not in m_nomark and "Mark ready to process" not in m_nomark
              and "Nothing of Askar FRA400 is on this PC now." in m_none and "undefined" not in m_all + m_here + m_none,
              (r2.stderr or m_all)[-1500:])
        check("FM (1.15.0) a Done row shows its finished picture as a preview that opens it (the name and path escaped), "
              "Open picture and Open its folder, a 'Printed' badge with the day and 'Not printed' to undo; a row that is "
              "not done has Mark done; every row that may be marked has 'Link a picture…'; on a computer showing the "
              "other's published list the picture and the badge still show, the marking buttons do not",
              r2.returncode == 0
              and 'class="ad-thumb" data-fopen="prints/Wizard &quot;final&quot;.jpg"' in m_all
              and 'src="/api/finals/thumb?rel=prints%2FWizard%20%22final%22.jpg"' in m_all and "<i>final</i>" not in m_all
              and ">Open picture</button>" in m_all and 'data-ffolder="prints/Wizard &quot;final&quot;.jpg">Open its folder</button>' in m_all
              and '<span class="printed">✓ Printed 9 Aug 2026</span>' in m_all
              and 'data-mkey="NGC7380|S50|Shinfield" data-mwhat="not-printed">Not printed</button>' in m_all
              and m_all.count('data-mwhat="done"') == 4 and 'data-mkey="NGC7380|S50|Shinfield" data-mwhat="done"' not in m_all
              and m_all.count("data-mpick=") == 5
              and 'class="ad-thumb" data-fopen=' in m_nomark and "✓ Printed 9 Aug 2026" in m_nomark
              and "data-mkey" not in m_nomark and "data-mpick" not in m_nomark,
              (r2.stderr or m_all)[-2500:])
        # 1.16.0 (the 5 Dec review): with the archive out of reach, 'on the archive' is the record's word and Open is off
        h_down = ("let deskSel=null;\n" + "\n".join(pieces) +
                  f"\nprocess.stdout.write(projectsHtml({json.dumps(fx2)}, {{archiveUp:false}}));\n"
                  f"process.stdout.write('\\n---\\n'+projectsHtml({json.dumps(fx2)}, {{archiveUp:true}}));\n")
        r_down = node_script(node, h_down, timeout=30)
        m_down, _, m_up = r_down.stdout.partition("\n---\n")
        check("RV (1.16.0) with the archive out of reach a row's badge says 'on the archive (per the record)', its button "
              "is off and says 'Archive unavailable' with the reason, and the row can't be opened (no failing click); with "
              "the archive there it is as before",
              r_down.returncode == 0 and m_down.count(">on the archive (per the record)</span>") == 3
              and "data-xopen=" not in m_down and "Archive unavailable from this" not in m_down
              and m_down.count(">Archive unavailable</button>") == m_up.count("data-xopen=") > 0
              and "isn't reachable from this PC now" in m_down
              and "(per the record)" not in m_up and "Archive unavailable" not in m_up and "data-prow=" in m_up and "data-prow=" in m_down,
              (r_down.stderr or m_down)[-1500:])
        # 1.17.0 (the review's step 2): search, stage chips, the right-hand pane, a row that is no longer a button
        _p17 = fx2["projects"]["projects"]
        _n17 = lambda t: re.sub(r"[\s._()-]+", "", str(t or "").lower())
        _q17 = "s30 PRO"                      # one scope's name, typed any old way
        _k17 = next(d["key"] for d in _p17[0]["datasets"] if d.get("key"))
        _want17 = sum(1 for p in _p17 for d in p["datasets"]
                      if d.get("key") and _n17(_q17) in _n17(d.get("scope_name")))
        h17 = ("let deskSel=null, projSel=null;\n" + "\n".join(pieces) +
               f"\nconst out=[projectsHtml({json.dumps(fx2)}), projectsHtml({json.dumps(fx2)}, {{find:{json.dumps(_q17)}}}),"
               f" projectsHtml({json.dumps(fx2)}, {{find:'WIZARD'}}), projectsHtml({json.dumps(fx2)}, {{find:'ngc 7380'}}),"
               f" projectsHtml({json.dumps(fx2)}, {{find:'zzzz nothing'}})];\n"
               f"projectsHtml({json.dumps(fx2)}); out.push(projectSummaryHtml(), projectDetailHtml({json.dumps(_k17)}), projectDetailHtml('nope'));\n"
               "process.stdout.write(out.join('\\n---\\n'));\n")
        r17 = node_script(node, h17, timeout=30)
        _o17 = (r17.stdout.split("\n---\n") + [""] * 8)[:8]
        a17, b17, n17, t17, c17, d17, e17, f17 = _o17
        check("TP (1.17.0) the list opens with Search projects and the stage chips (each a link to its section, none for an "
              "empty stage); the legend is folded into 'How readiness works'; the notes are one folded line; searching by "
              "name (any case, spaces aside) keeps only the matching projects and opens their sections; a search with no "
              "match says so",
              r17.returncode == 0 and 'id="deskFind"' in a17 and 'placeholder="Search projects"' in a17
              and '<div class="ad-stages"' in a17 and re.search(r'<a class="chip stage" href="#adsec-\w+" data-stage="\w+">[^<]+ <span class="n">\d+</span></a>', a17)
              and all(f'id="adsec-{k}"' in a17 for k in re.findall(r'href="#adsec-(\w+)"', a17))
              and '<span class="n">0</span>' not in a17
              and '<details class="ad-how"><summary>How readiness works</summary>' in a17
              and a17.count("<p class=\"ad-legend\">") == 1
              and 1 == b17.count("data-prow=") == _want17 < a17.count("data-prow=")
              and n17.count("data-prow=") == t17.count("data-prow=") == a17.count("data-prow=")
              and '<details class="ad-sec"' in b17 and not re.search(r'<details class="ad-sec[^"]*" id="adsec-\w+">', b17)
              and "No project matches" in c17 and "data-prow=" not in c17,
              (r17.stderr or b17)[-1500:])
        _btn_in_btn = re.search(r"<button\b[^>]*>(?:(?!</button>).)*<button\b", a17, re.S)
        check("TP (1.17.0) a row is not a button and holds no button inside a button: the name is the link to the details, "
              "named for the target and the scope; every action in a row names its target",
              'role="button"' not in a17 and not _btn_in_btn
              and a17.count('class="tlink" data-pkey=') == a17.count("data-prow=") > 0
              and all(m.startswith("Details of ") and " on the " in m for m in re.findall(r'class="tlink" data-pkey="[^"]*" aria-label="([^"]*)"', a17))
              and len(re.findall(r'class="tlink" data-pkey="[^"]*" aria-label="', a17)) == a17.count('class="tlink" data-pkey=')
              and all("aria-label=" in b for b in re.findall(r"<button type=\"button\"[^>]*data-(?:xopen|mkey|mpick|ckey)=[^>]*>", a17) if 'data-cstate="auto"' not in b),
              a17[-1500:])
        check("TP (1.17.0) the right-hand pane: before a pick it says what is ready on this computer; for a picked project "
              "its state and why, its numbers, where the files are, and Back to the list; a key no longer in the list says so",
              "Ready on this" in d17 and 'class="ad-title"' in d17
              and 'id="deskBack"' in e17 and 'class="ad-state2 st-' in e17 and 'class="ad-nums"' in e17
              and '<span class="k">Files</span>' in e17 and 'id="deskActMsg"' in e17
              and "no longer in the list" in f17 and "ad-state2" not in f17,
              (r17.stderr or e17)[-1500:])
        _li = node_script(node, re.search(r"const logIdle=[^\n]*", js).group(0) +
                          "\nconsole.log(JSON.stringify([logIdle(['▸ start','──────────','✓ done',''],false,null), logIdle(['a'],true,null),"
                          " logIdle(['✗ failed','next'],false,null), logIdle(['a'],true,false), logIdle(['a'],false,true), logIdle([],false,null)]));\n", timeout=30)
        _lv = json.loads(_li.stdout) if _li.returncode == 0 and _li.stdout.strip() else []
        check("TP (1.17.0) the Activity log, idle, is its latest line; it opens during a job and when the last job left a ✗; "
              "Show / Hide wins over both; Rescan, Refresh report and Eject sit in one group",
              len(_lv) == 6 and _lv[0]["quiet"] is True and _lv[0]["last"] == "✓ done" and _lv[1]["quiet"] is False
              and _lv[2]["quiet"] is False and _lv[2]["bad"] is True and _lv[3]["quiet"] is True and _lv[4]["quiet"] is False
              and _lv[5]["quiet"] is True and _lv[5]["last"]
              and '<span class="hbtns"><button id="btnScan">' in page and 'id="logToggle"' in page and "#logcard.quiet #log{display:none}" in page,
              (_li.stderr or _li.stdout)[-800:])
        # ── what 1.17.0 and 1.18.0 added that no check above would miss (the coverage review of 5 Dec 2026) ──
        _x_rows = [r_.split("</details>")[0] for r_ in re.split(r'(?=<div class="ad-row)', a17)[1:]]
        _x_chips = lambda h: dict(re.findall(r'data-stage="(\w+)">[^<]+ <span class="n">(\d+)</span></a>', h))
        _x_secs = lambda h: dict(re.findall(r'id="adsec-(\w+)"[^>]*><summary class="eyebrow">[^<]* · (\d+)</summary>', h))
        _x_at = [a17.find(s_) for s_ in ('id="deskFind"', 'class="ad-stages"', '<details class="ad-warns', 'id="adsec-ready_to_process"',
                                       'class="ad-note ad-worked"', 'id="deskRefresh"', '<details class="ad-how"')]
        _x_w = node_script(node, "let deskSel=null, projSel=null;\n" + "\n".join(pieces) + r"""
const f=__FX__, out={sp:projectsHtml(f,{find:"s30 "}), scoped:projectsHtml(f,{scope:"Askar FRA400"})};
f.projects.warnings=["one mild note"]; out.one=projectsHtml(f); f.projects.warnings=[]; out.none=projectsHtml(f);
f.projects.projects[0].name="Barnard’s Loop (Sh 2-276)"; out.apos=[projectsHtml(f,{find:"barnards loop"}), projectsHtml(f,{find:"Barnard's"}), projectsHtml(f,{find:"sh2 276"})].map(h=>h.split("data-prow=").length-1);
process.stdout.write(JSON.stringify(out));
""".replace("__FX__", json.dumps(fx2)), timeout=30)
        _x_wo = json.loads(_x_w.stdout) if _x_w.returncode == 0 and _x_w.stdout.strip() else {}
        check("TP (1.17.0) the list, held tighter: what was typed stays in Search projects when the list is drawn again, a "
              "space at the end too (the next letter would join the last word without it); an apostrophe, a hyphen or a "
              "bracket in a name need not be typed (1.18.0); a search opens the sections "
              "that start folded (In progress, Done); each stage chip carries its section's count, and a search leaves "
              "chips only for the stages it found; the notes are ONE folded line with their number ('2 notes', '1 note', "
              "nothing at all with nothing to say) and the note that matters keeps its colour; the order is Search, chips, "
              "notes, the sections, then 'Worked out …' with Refresh now (once, and not in the head) and How readiness "
              "works last; with a scope chosen the line under the list counts that scope only",
              'id="deskFind" type="search" placeholder="Search projects" aria-label="Search projects" value="s30 PRO">' in b17
              and _x_w.returncode == 0 and 'aria-label="Search projects" value="s30 ">' in _x_wo.get("sp", "")
              and _x_wo["sp"].count("data-prow=") == 2 and _x_wo["apos"] == [5, 5, 5]
              and 'id="adsec-in_progress">' in a17 and 'id="adsec-done">' in a17
              and 'id="adsec-in_progress" open>' in n17 and 'id="adsec-done" open>' in n17
              and _x_chips(a17) == _x_secs(a17) == {"ready_to_process": "1", "in_progress": "1", "capturing": "2", "done": "1"}
              and _x_chips(b17) == _x_secs(b17) == {"capturing": "1"}
              and '<details class="ad-warns bad"><summary>⚠ 2 notes about this list · View details</summary>'
                  '<p class="ad-note">⚠ one warning</p><p class="ad-warn">⚠ 43 unrecognised targets' in a17
              and a17.count("⚠ one warning") == 1
              and '<details class="ad-warns"><summary>⚠ 1 note about this list · View details</summary>' in _x_wo["one"]
              and "ad-warns" not in _x_wo["none"] and "⚠" not in _x_wo["none"]
              and all(i_ >= 0 for i_ in _x_at) and _x_at == sorted(_x_at)
              and a17.count('id="deskRefresh"') == 1
              and 'id="deskRefresh"' not in a17[a17.find('<div class="ad-head">'):a17.find('class="ad-stages"')]
              and "2 still capturing (the first is ready from 23 Oct 2026), 1 done.</p>" in a17
              and ">0 still capturing, 0 done.</p>" in _x_wo["scoped"],
              (_x_w.stderr or json.dumps([_x_at, _x_chips(a17), _x_secs(a17), _x_chips(b17)]))[-800:])
        _x_inline = lambda r_: all(r_.find('<div class="ad-fin">') < m_.start() < r_.find('<div class="tstats">') for m_ in re.finditer(
            r'data-xopen=|data-ckey=|data-mkey=|data-mpick=|data-ffolder=|class="ad-nowhere"|class="donepill"|class="printed"', r_))
        _x_btns = [b_ for r_ in _x_rows for b_ in re.findall(r"<button\b[^>]*>", r_)]
        _x_s30 = next((r_ for r_ in _x_rows if 'data-prow="NGC7380|S30|Shinfield"' in r_), "")
        _x_s30p = next((r_ for r_ in _x_rows if 'data-prow="NGC7380|S30P|Shinfield"' in r_), "")
        check("TP (1.17.0) the compact row, held tighter: ONE action line per row, and the mark, the picture links, the "
              "badges and Open in Finder are all on it (nothing beside or under the row); the reason line carries its "
              "whole text, calibration too, as its tooltip; every button of a row, the picture's preview and its two links "
              "included, is named for its project (the Undo of a hand-set ready or open mark is not held to that yet); "
              "a row found nowhere says so once, in its chip, and a row with frames and no "
              "archive folder says that",
              len(_x_rows) == a17.count("data-prow=") == 5
              and all(r_.count('<div class="ad-fin">') == 1 and _x_inline(r_) for r_ in _x_rows)
              and a17.count('<div class="tnote" title="') == 5
              and '<div class="tnote" title="nothing new since 1 Sep 2026 · marked complete by you · calibration: 20 darks · 50 bias · no flats">' in a17
              and len(_x_btns) == 18
              and all("Wizard &lt;b&gt;Nebula&lt;/b&gt;" in (re.search(r'aria-label="([^"]*)"', b_) or [0, ""])[1]
                      for b_ in _x_btns if 'data-cstate="auto"' not in b_)      # drop this "if" once the two Undo buttons are named
              and "ad-nowhere" not in _x_s30 and _x_s30.count("not found anywhere") == 1
              and '<span class="ad-nowhere">no folder on the archive</span>' in _x_s30p,
              json.dumps([len(_x_btns)] + _x_btns)[-1500:])
        # the right-hand pane, each branch (the TP check above sees one project's page and the "nothing here" summary only)
        _x_fr = json.loads(json.dumps(fx2))
        _x_fr["projects"]["projects"][0]["datasets"][0]["locations"] = ["chillblast_archive", "pc"]
        _x_fr["projects"]["projects"].append({"target_id": "M31", "name": "Andromeda", "datasets": [
            {"key": "M31|FRA400|Shinfield", "scope": "FRA400", "scope_name": "Askar FRA400", "status": "ready_to_process", "capture_state": "auto",
             "nights": 1, "integration_seconds": 3600, "last_session": "2026-09-02", "locations": ["mac"], "archive_rel": None},
            {"key": "M31|S50|Shinfield", "scope": "S50", "scope_name": "Seestar S50", "status": "ready_to_process", "sample": True,
             "capture_state": "auto", "nights": 1, "integration_seconds": 600, "last_session": "2026-09-03", "locations": ["pc"],
             "archive_rel": None, "calibration": {"applies": False}},
            {"scope": "S30P", "scope_name": "Seestar S30 Pro", "status": "ready_to_process", "nights": 1, "integration_seconds": 1800,
             "last_session": "2026-09-04", "locations": ["pc"], "archive_rel": None}]})      # an older list: no key, so no page to link to
        _x_fn = json.loads(json.dumps(fx2)); _x_fn["projects"]["projects"][0]["datasets"][0]["status"] = "capturing"
        _x_keys = ["NGC7380|FRA400|Shinfield", "NGC7380|S50P|Shinfield", "NGC7380|S30P|Shinfield", "NGC7380|S30|Shinfield",
                   "NGC7380|S50|Shinfield", "M31|FRA400|Shinfield", "M31|S50|Shinfield"]
        _x_p = node_script(node, "let deskSel=null, projSel=null;\n" + "\n".join(pieces) + r"""
const fr=__FR__, fn=__FN__, f2=__F2__, f3=__F3__, keys=__KEYS__, out={};
projectsHtml(fr); out.sum=projectSummaryHtml(); out.det=keys.map(k=>projectDetailHtml(k));
projectsHtml(f2); out.sumElse=projectSummaryHtml();
projectsHtml(fn); out.sumNone=projectSummaryHtml();
projectsHtml(fr,{archiveUp:false}); out.down=projectDetailHtml(keys[0]);
projectsHtml(f3); out.nomark=projectDetailHtml(keys[4]);
process.stdout.write(JSON.stringify(out));
""".replace("__FR__", json.dumps(_x_fr)).replace("__FN__", json.dumps(_x_fn)).replace("__F2__", json.dumps(fx2))
   .replace("__F3__", json.dumps(fx3)).replace("__KEYS__", json.dumps(_x_keys)), timeout=30)
        _x_o = json.loads(_x_p.stdout) if _x_p.returncode == 0 and _x_p.stdout.strip() else {}
        _x_d = (_x_o.get("det") or []) + [""] * 7
        check("TP (1.17.0) 'Ready on this PC', each way: with projects ready on this disk it counts only those (2 projects · "
              "8.0 h), names each (escaped), as a link to its page when the list gives it a key and as plain words when it "
              "does not, and says how many more are ready elsewhere; a sample is not counted; with all of them elsewhere "
              "it says so, and with none ready it says that",
              _x_p.returncode == 0 and '<div class="eyebrow">Ready on this PC</div><div class="ad-title">2 projects · 8.0 h</div>' in _x_o.get("sum", "")
              and _x_o["sum"].count("data-pkey=") == 1
              and '<a href="#" class="tlink" data-pkey="NGC7380|FRA400|Shinfield">Wizard &lt;b&gt;Nebula&lt;/b&gt;</a>' in _x_o["sum"]
              and '<span class="nm">Andromeda</span><span class="mt">Seestar S30 Pro · 30 min</span>' in _x_o["sum"]
              and _x_o["sum"].count("Andromeda") == 1 and "1 more ready elsewhere" in _x_o["sum"] and "<b>Nebula" not in _x_o["sum"]
              and "Nothing ready here yet" in _x_o["sumElse"] and "1 project is ready to process, with its frames on the archive or the other computer." in _x_o["sumElse"]
              and "data-pkey=" not in _x_o["sumElse"]
              and "Nothing ready here yet" in _x_o["sumNone"] and "No project is ready to process yet." in _x_o["sumNone"],
              (_x_p.stderr or json.dumps([_x_o.get("sum"), _x_o.get("sumElse"), _x_o.get("sumNone")]))[-1500:])
        check("TP (1.17.0) a project's page, each part: the name escaped; the state with the row's reason; hours and nights; "
              "calibration (in the warning colour when something is missing; 'done in the camera' for a Seestar); where "
              "the files are, in the full words when nowhere; the finished picture (its path escaped) with the day it was "
              "saved and the printed day; the same buttons as the row for the state it is in, and none on a list this "
              "computer may not mark or on a sample; then the archive folder to be listed, or why there is none (not sent "
              "yet, none recorded, the archive out of reach)",
              '<div class="ad-title">Wizard &lt;b&gt;Nebula&lt;/b&gt;</div>' in _x_d[0] and "<b>Nebula" not in "".join(_x_d)
              and '<div class="eyebrow">Askar FRA400 · Shinfield</div>' in _x_d[0]
              and '<div class="ad-state2 st-ready_to_process"><b>To process</b><span>nothing new since 1 Sep 2026 · marked complete by you</span></div>' in _x_d[0]
              and '<div class="n"><b>7.5 h</b><span>integration</span></div><div class="n"><b>3</b><span>nights</span></div>' in _x_d[0]
              and '<span class="k">Calibration</span><span class="ad-calmiss">20 darks · 50 bias · no flats</span>' in _x_d[0]
              and '<span class="chip where arch">on the archive</span> <span class="chip where here">on this PC</span>' in _x_d[0]
              and 'data-cstate="auto">Undo ready mark</button>' in _x_d[0] and 'data-mwhat="done">Mark done</button>' in _x_d[0]
              and 'data-mpick="NGC7380|FRA400|Shinfield"' in _x_d[0]
              and f'<div id="deskFolderBox" data-rel="{"/".join(ad_wiz)}">' in _x_d[0]
              and '<span class="k">Calibration</span><span>done in the camera (a Seestar)</span>' in _x_d[1]
              and 'data-cstate="complete">Mark ready to process</button>' in _x_d[2] and "No folder on the archive is recorded for it." in _x_d[2]
              and 'data-cstate="auto">Stop keeping it open</button>' in _x_d[3]
              and '<span class="chip where none">not found on either computer or the archive</span>' in _x_d[3]
              and 'class="ad-state2 st-done"><b>Done</b>' in _x_d[4]
              and 'data-fopen="prints/Wizard &quot;final&quot;.jpg"' in _x_d[4] and "<i>final</i>" not in _x_d[4]
              and "saved 2 Aug 2026" in _x_d[4] and '<span class="k">Printed</span><span class="printed">✓ 9 Aug 2026</span>' in _x_d[4]
              and 'data-mwhat="not-printed">Not printed</button>' in _x_d[4] and 'data-mwhat="done"' not in _x_d[4]
              and "Not sent to the archive yet, so there is no archive folder to list." in _x_d[5] and "deskFolderBox" not in _x_d[5]
              and 'class="ad-state2 st-sample"><b>Sample</b>' in _x_d[6] and 'id="deskActs"' not in _x_d[6]
              and "Archive unavailable from this PC: its folder (" in _x_o.get("down", "") and "deskFolderBox" not in _x_o["down"]
              and "on the archive (per the record)</span>" in _x_o["down"]
              and 'id="deskActs"' not in _x_o.get("nomark", "X") and "data-mkey" not in _x_o["nomark"] and "data-mpick" not in _x_o["nomark"]
              and "✓ 9 Aug 2026" in _x_o["nomark"] and "undefined" not in "".join(_x_d) + _x_o["down"] + _x_o["nomark"],
              (_x_p.stderr or json.dumps(_x_d))[-2500:])
        # 1.18.0, pure: the Done pill, the sections as Brett left them, the section of a row just marked
        _x_fm = json.loads(json.dumps(fx2))
        _x_fm["projects"]["projects"][0]["datasets"][1].update(status="done", done_marked=True, done_by="you")
        _x_fm["projects"]["projects"][0]["datasets"].append(
            {"key": "NGC7380|S30x|Shinfield", "scope": "S30", "scope_name": "Seestar S30", "status": "done", "sample": True, "capture_state": "auto",
             "nights": 1, "integration_seconds": 60, "last_session": "2026-07-01", "locations": [], "archive_rel": None})
        _x_18 = node_script(node, "let deskSel=null, projSel=null;\n" + "\n".join(pieces) + r"""
const f3=__F3__, fm=__FM__, K="NGC7380|S50|Shinfield";
const open=h=>Object.fromEntries([...h.matchAll(/<details class="ad-sec[^"]*" id="adsec-(\w+)"( open)?>/g)].map(m=>[m[1],!!m[2]]));
process.stdout.write(JSON.stringify({marked:projectsHtml(fm), nomark:projectsHtml(f3),
  dflt:open(projectsHtml(fm)),
  left:open(projectsHtml(fm,{open:{ready_to_process:false,capturing:false,done:true,sample:true}})),
  shut:open(projectsHtml(fm,{open:{sample:false,done:false}})),
  junk:[open(projectsHtml(fm,{open:"yes"})), open(projectsHtml(fm,{open:{done:"yes",capturing:0,ready_to_process:null,sample:1}})), open(projectsHtml(fm,{open:null}))],
  just:open(projectsHtml(fm,{open:{done:false,capturing:false},just:K})),
  justSample:open(projectsHtml(fm,{open:{sample:false},just:"NGC7380|S30x|Shinfield"})),
  justGone:open(projectsHtml(fm,{open:{done:false},just:"No|Such|Key"})),
  find:open(projectsHtml(fm,{open:{ready_to_process:false,capturing:false,done:false,sample:false},find:"wizard"}))}));
""".replace("__F3__", json.dumps(fx3)).replace("__FM__", json.dumps(_x_fm)), timeout=30)
        _x_8 = json.loads(_x_18.stdout) if _x_18.returncode == 0 and _x_18.stdout.strip() else {}
        _x_dflt = {"ready_to_process": True, "capturing": True, "done": False, "sample": False}
        check("DL (1.18.0) a Done row says so: a green '✓ Done' first on its action line, '· marked by you' when the mark is "
              "Brett's (with Undo Mark done on the same line), on a list this computer may not mark too; never on a row "
              "that is not done, or on a sample",
              _x_18.returncode == 0 and m_all.count('class="donepill"') == 1
              and '<div class="ad-fin"><span class="donepill">✓ Done</span><button type="button" aria-label="Open the finished picture of' in m_all
              and '<div class="ad-fin"><span class="donepill">✓ Done</span>' in _x_8.get("nomark", "")
              and _x_8["marked"].count('class="donepill"') == 2
              and '<div class="ad-fin"><span class="donepill">✓ Done · marked by you</span><button type="button" aria-label="Mark Wizard' in _x_8["marked"]
              and 'data-mkey="NGC7380|S50P|Shinfield" data-mwhat="not-done"' in _x_8["marked"]
              and ".ad-fin .donepill{" in page,                    # its colour is CSS: read, as node draws nothing
              (_x_18.stderr or m_all)[-1500:])
        check("DL (1.18.0) the sections as Brett left them, in projectsHtml: {open: {stage: true | false}} wins over the "
              "starting state (To process and Still capturing open, the rest folded); Samples opens only on a yes; anything "
              "that is neither a yes nor a no is ignored; a search still opens everything; and the section holding the row "
              "a mark was just set on is open whatever was remembered, Samples included, and no other section is",
              _x_8.get("dflt") == _x_dflt
              and _x_8["left"] == {"ready_to_process": False, "capturing": False, "done": True, "sample": True}
              and _x_8["shut"] == _x_dflt and _x_8["junk"] == [_x_dflt] * 3
              and _x_8["just"] == {"ready_to_process": True, "capturing": False, "done": True, "sample": False}
              and _x_8["justSample"] == {"ready_to_process": True, "capturing": True, "done": False, "sample": True}
              and _x_8["justGone"] == _x_dflt
              and _x_8["find"] == {"ready_to_process": True, "capturing": True, "done": True, "sample": True},
              (_x_18.stderr or json.dumps({k_: v_ for k_, v_ in _x_8.items() if k_ not in ("marked", "nomark")}))[-1500:])
        # The glue, in node with a small fake DOM (as the Starfront glue is driven). The fake does what a browser does
        # where it matters here: a click on a section's heading runs the click listeners BEFORE the section changes
        # (userClick), and a <details> drawn OPEN sends "toggle" after the draw (seen in Chrome 158; settle() delivers
        # those, so a listener that took every toggle for Brett's choice would be caught).
        _x_dom = r"""
const DOC={focus:null}, BODY={}, SCROLLS=[], OPENED=[], TIMERS=[];
const setTimeout=(f,ms)=>{ TIMERS.push([f,ms]); return TIMERS.length; }, clearTimeout=()=>{};
const runTimers=()=>TIMERS.splice(0).map(t=>{ t[0](); return t[1]; });
const EL=o=>{ const s=new Set(), e={dataset:{}, style:{}, on:{}, attrs:{}, textContent:"", focused:0, scrolled:0, nextElementSibling:null,
    classList:{add:c=>{s.add(c);}, remove:c=>{s.delete(c);}, contains:c=>s.has(c), toggle:(c,on)=>{ if(on===undefined) on=!s.has(c); if(on) s.add(c); else s.delete(c); return on; }},
    addEventListener(t,f){ this.on[t]=f; }, setAttribute(k,v){ this.attrs[k]=v; }, getAttribute(k){ return this.attrs[k]; },
    focus(){ this.focused++; DOC.focus=this; }, scrollIntoView(){ this.scrolled++; },
    after(m){ const me=this; me.nextElementSibling=m; m.remove=()=>{ if(me.nextElementSibling===m) me.nextElementSibling=null; }; }, remove(){},
    closest(){ return null; }, querySelector(){ return null; }, querySelectorAll(){ return []; }};
  Object.defineProperty(e,"className",{get:()=>[...s].join(" "), set:v=>{ s.clear(); String(v).split(/\s+/).filter(Boolean).forEach(c=>s.add(c)); }});
  return Object.assign(e,o||{}); };
let VISIBLE=true, NARROW=false;
const box=EL({_h:"", sets:0, secs:[], rows:[], chips:[], marks:[], find:null,
  querySelectorAll(q){ return q==="details.ad-sec"?this.secs:q==="details.ad-sec>summary"?this.secs.map(s=>s.sum):q==="[data-prow]"?this.rows
    :q==="[data-pkey]"?this.rows.map(r=>r.link):q==="a.stage"?this.chips:q==="[data-ckey]"?this.marks:[]; }});
Object.defineProperty(box,"offsetParent",{get(){ return VISIBLE?{}:null; }});
Object.defineProperty(box,"innerHTML",{get(){ return this._h; }, set(v){ this._h=String(v); this.sets++; this.secs=[]; this.rows=[]; let cur=null;
  if(DOC.focus&&DOC.focus.inBox) DOC.focus=null;                      // what had the keyboard is gone with the old list
  for(const m of this._h.matchAll(/<details class="ad-sec[^"]*" id="(adsec-\w+)"( open)?>|<\/details>|data-prow="([^"]*)"/g)){
    if(m[1]){ const sum=EL({inBox:true}), sec=EL({id:m[1], open:!!m[2], pending:!!m[2], sum, querySelector(){ return sum; }}); sum.parentNode=sec; this.secs.push(sec); cur=sec; }
    else if(m[3]===undefined) cur=null;
    else{ const sec=cur, row=EL({dataset:{prow:m[3]}}); row.closest=q=>q==="details.ad-sec"?sec:null;
      row.link=EL({inBox:true, dataset:{pkey:m[3]}}); row.link.closest=q=>q===".ad-row"?row:null; row.firstElementChild=row.link; row.querySelector=()=>row.link; this.rows.push(row); } }
  this.chips=[...this._h.matchAll(/<a class="chip stage" href="(#adsec-\w+)"/g)].map(m=>EL({attrs:{href:m[1]}}));
  this.marks=[...this._h.matchAll(/data-ckey="([^"]*)" data-cstate="(\w+)"/g)].map(m=>EL({inBox:true, dataset:{ckey:m[1], cstate:m[2]}, textContent:"label", disabled:false, closest:q=>q===".ad-row"?rowOf(m[1]):null}));
  const f=/id="deskFind"[^>]*value="([^"]*)"/.exec(this._h); this.find=f?EL({inBox:true, id:"deskFind", value:f[1], sel:null, setSelectionRange(a,b){ this.sel=[a,b]; }}):null; }});
const det=EL({_h:"", sets:0, scrollTop:9, kids:{}});
Object.defineProperty(det,"innerHTML",{get(){ return this._h; }, set(v){ this._h=String(v); this.sets++; this.kids={}; }});
const kid=(id,mark)=>{ if(!det._h.includes(mark||`id="${id}"`)) return null;
  if(!det.kids[id]){ const m=new RegExp(`id="${id}" data-rel="([^"]*)"`).exec(det._h); det.kids[id]=EL({id, dataset:m?{rel:m[1]}:{}, closest:q=>q==="#deskDetail"?det:null}); } return det.kids[id]; };
const $=q=>q==="#deskProjects"?box:q==="#deskDetail"?det:q==="#deskFind"?box.find:(q==="#deskBack"||q==="#deskFolderBox"||q==="#deskActMsg")?kid(q.slice(1)):null;
const cols=EL();
const document={body:BODY, get activeElement(){ return DOC.focus||BODY; }, createElement:()=>EL(), getElementById:id=>box.secs.find(s=>s.id===id)||null,
  querySelector(q){ if(q===".ad-cols") return cols; if(q==="#deskDetail .ad-title") return kid("title",'class="ad-title"');
    if(q==="#deskProjects .ad-row.just") return box.rows.find(r=>r.classList.contains("just"))||null;
    const m=/^#deskProjects \[data-pkey="(.*)"\]$/.exec(q); const r=m&&box.rows.find(x=>x.dataset.prow===m[1]); return r?r.link:null; },
  querySelectorAll(q){ return q==="#deskProjects [data-prow]"?box.rows:q==="#deskProjects .ad-row.just"?box.rows.filter(r=>r.classList.contains("just")):[]; }};
const window={scrollY:0, scrollTo(x,y){ SCROLLS.push(y); }}, matchMedia=()=>({matches:NARROW}), CSS={escape:s=>s};
let NOW=1.8e12; Date.now=()=>NOW;
let API={}, FAIL=false, HOLD=null; const calls=[];
async function api(path, body){ calls.push([path, body||null]); if(FAIL) throw new Error("down");
  const ans=JSON.parse(JSON.stringify(API[path]||{})); if(HOLD) await new Promise(go=>HOLD.push(go)); return ans; }
const obsShowing=()=>false, loadObservatory=()=>{}, finOpen=async()=>({ok:true}), finPick=()=>{}, renderDeskList=()=>{};
async function deskOpen(rel, into){ OPENED.push([rel, !!into]); }
let deskSel=null, desk=null;
const settle=()=>box.secs.forEach(s=>{ if(s.pending){ s.pending=false; if(s.on.toggle) s.on.toggle(); } });
const userClick=id=>{ const s=box.secs.find(x=>x.id===id); if(s.sum.on.click) s.sum.on.click({}); s.open=!s.open; if(s.on.toggle) s.on.toggle(); };
const openMap=()=>Object.fromEntries(box.secs.map(s=>[s.id.slice(6), s.open]));
const rowOf=k=>box.rows.find(r=>r.dataset.prow===k)||null;
"""
        _x_glue = [re.search(p_, js, re.S) for p_ in
                   (r"let PJ=null, deskScopeSel.*?\nfunction renderProjects\([^)]*\)\{.*?\n\}\n", r"async function projMark\(.*?\n\}\n",
                    r"function deskJustShow\(row\)\{.*?\n\}\n",
                    r"function projPane\(\)\{.*?\n\}\nfunction projOpen\(key\)\{.*?\n\}\nfunction projBack\(\)\{.*?\n\}\n",
                    r"(?:let pjSeq=0;\n)?async function loadProjects\(\)\{.*?\n\}\n")]
        _x_gsrc = _x_dom + "\n".join(pieces) + "\n" + "\n".join(g_.group(0) if g_ else "" for g_ in _x_glue)
        _x_fdone = json.loads(json.dumps(fx2))
        _x_fdone["projects"]["projects"][0]["datasets"][2].update(status="done", done_marked=True, done_by="you")
        _x_ack = node_script(node, _x_gsrc + r"""
(async()=>{
  const out={}, K="NGC7380|S30P|Shinfield", MIN=60000, FX=__FX__;
  const seen=k=>{ const r=rowOf(k), m=r&&r.nextElementSibling; return r?{cls:r.classList.contains("just"), msg:m?m.textContent:null, jumps:r.scrolled+(m?m.scrolled:0), open:openMap().done}:null; };
  API["/api/projects"]=FX; await loadProjects(); settle();
  out.quiet=box.rows.every(r=>!r.classList.contains("just")&&!r.nextElementSibling);
  // a mark the engine refuses, and a panel that is not answering: no acknowledgement, no reload
  API["/api/projects/mark"]={ok:false, error:"no such dataset"}; let n=calls.length;
  let r=await projMark(K,"done"); out.refused=[r.ok, r.error, deskJust===null, calls.slice(n).filter(c=>c[0]==="/api/projects").length];
  FAIL=true; r=await projMark(K,"done"); FAIL=false; out.down=[r.ok, /isn't answering/.test(r.error||""), deskJust===null];
  // a mark that worked: the list comes back with the row under Done, a section that starts folded
  API["/api/projects/mark"]={ok:true}; API["/api/projects"]=__FDONE__; n=calls.length;
  r=await projMark(K,"done");
  out.sent=calls.slice(n).map(c=>[c[0], c[1]&&c[1].what||null]);
  out.first=seen(K); const m0=rowOf(K).nextElementSibling; out.firstMsg=[m0.className, m0.attrs["aria-live"]];
  out.onlyOne=box.rows.filter(x=>x.classList.contains("just")||x.nextElementSibling).length;
  out.keyboard=DOC.focus===rowOf(K).link;                              // nothing had the keyboard: it goes to that row's name
  settle(); const old=rowOf(K);
  // the list is drawn again (the archive answered, a letter typed in Search, the scope changed): still there, still in an open section, no second jump
  renderProjects(); out.again=seen(K); out.newRow=rowOf(K)!==old; out.oneTimer=TIMERS.map(t=>t[1]); settle();
  // thirty seconds after it was seen it goes, from the page as it stands
  runTimers(); out.after30=[seen(K), deskJust===null]; renderProjects(); out.clean=seen(K); settle();
  // set from the Observatory, with this tab hidden: its section is open and waiting, nothing jumps or starts counting until the tab is shown
  deskSecs={}; VISIBLE=false; await projMark(K,"printed"); out.hidden=[seen(K), deskJust.shown, TIMERS.length];
  renderProjects(); out.hiddenAgain=[seen(K), deskJust.shown];
  // never seen at all: gone after ten minutes
  NOW+=11*MIN; renderProjects(); out.expired=[seen(K).cls, seen(K).msg, deskJust===null];
  await projMark(K,"printed"); VISIBLE=true; renderProjects(); out.shown=[seen(K), deskJust.shown, TIMERS.length]; renderProjects(); out.shownOnce=seen(K);
  // a second mark before the first answer's thirty seconds are up: the first one's clock does not take the second answer away
  await projMark(K,"not-printed"); out.second=[seen(K).msg, TIMERS.length]; TIMERS.shift()[0](); out.staleClock=[seen(K).cls, seen(K).msg, deskJust!==null]; runTimers();
  // each mark's own words
  out.words={}; for(const w of ["done","not-done","printed","not-printed","link","zzz"]){ await projMark(K,w); out.words[w]=deskJust.words; } runTimers();
  // 'Mark ready to process' on the row itself is answered the same way; refused, the row says why and keeps no answer
  API["/api/projects"]=FX; API["/api/projects/capture-state"]={ok:true}; await loadProjects();
  let b=box.marks.find(x=>x.dataset.ckey===K&&x.dataset.cstate==="complete"); await b.on.click({stopPropagation(){}});
  out.ready=[seen(K).cls, seen(K).msg]; runTimers(); renderProjects();
  API["/api/projects/capture-state"]={ok:false, error:"The list is another computer's."};
  b=box.marks.find(x=>x.dataset.ckey===K&&x.dataset.cstate==="complete"); await b.on.click({stopPropagation(){}});
  const m1=rowOf(K).nextElementSibling; out.readyNo=[rowOf(K).classList.contains("just"), m1&&m1.textContent, m1&&m1.classList.contains("bad"), b.disabled, b.textContent, deskJust===null];
  // the row searched away: nothing breaks, and nothing else is ringed
  await projMark(K,"done"); deskFind="zzzz"; renderProjects(); out.searched=[box.rows.length, box.innerHTML.includes("No project matches")];
  console.log(JSON.stringify(out));
})().catch(e=>{ console.log(JSON.stringify({crash:String(e&&e.stack||e)})); });
""".replace("__FX__", json.dumps(fx2)).replace("__FDONE__", json.dumps(_x_fdone)), timeout=30)
        try:
            _x_a = json.loads(_x_ack.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            _x_a = {}
        _x_said = {"cls": True, "msg": "Marked done. It is under Done now.", "jumps": 0, "open": True}
        _x_prn = {"cls": True, "msg": "Marked printed.", "jumps": 0, "open": True}
        _x_none = {"cls": False, "msg": None, "jumps": 0, "open": True}
        check("DL (1.18.0) a mark is answered where Brett is looking: after Mark done the list comes back with that row "
              "ringed, 'Marked done. It is under Done now.' under it (polite), its section opened, the row brought into "
              "view once and the keyboard on its name; the answer is still there, in a section still open, when the list "
              "is drawn again; it goes thirty seconds after it was seen; a refused mark or a panel that is not answering "
              "leaves none; set while the tab is hidden it waits (ten minutes at most), and is shown once when the tab "
              "is; a second mark's answer is not taken away by the first one's clock; each mark has its own words, 'Mark "
              "ready to process' too, and a refusal is said under the row instead",
              all(_x_glue) and _x_ack.returncode == 0 and _x_a.get("quiet") is True
              and _x_a["refused"] == [False, "no such dataset", True, 0] and _x_a["down"] == [False, True, True]
              and _x_a["sent"] == [["/api/projects/mark", "done"], ["/api/projects", None]]
              and _x_a["first"] == {**_x_said, "jumps": 1} and _x_a["firstMsg"] == ["ad-rowmsg", "polite"] and _x_a["onlyOne"] == 1
              and _x_a["keyboard"] is True
              and _x_a["newRow"] is True and _x_a["again"] == _x_said and _x_a["oneTimer"] == [30000]
              and _x_a["after30"] == [_x_none, True] and _x_a["clean"] == _x_none
              and _x_a["hidden"] == [_x_prn, False, 0] and _x_a["hiddenAgain"] == [_x_prn, False]
              and _x_a["expired"] == [False, None, True]
              and _x_a["shown"] == [{**_x_prn, "jumps": 1}, True, 1] and _x_a["shownOnce"] == _x_prn
              and _x_a["second"] == ["Printed mark taken away.", 2] and _x_a["staleClock"] == [True, "Printed mark taken away.", True]
              and _x_a["words"] == {"done": "Marked done. It is under Done now.", "not-done": "Done mark taken away.",
                                    "printed": "Marked printed.", "not-printed": "Printed mark taken away.",
                                    "link": "Picture linked.", "zzz": "Done."}
              and _x_a["ready"] == [True, "Marked ready. It is under To process now."]
              and _x_a["readyNo"] == [False, "The list is another computer's.", True, False, "label", True]
              and _x_a["searched"] == [0, True]
              # the tab button's own line is top-level wiring on the real tab strip (no function to call), and the ring is CSS: both are read
              and 'if(b.dataset.tab==="archive"){ loadDesk(); if(deskJust&&!deskJust.shown&&PJ) renderProjects(); }' in page
              and "#deskProjects .ad-row.just{" in page,
              (_x_ack.stderr[-600:] + json.dumps(_x_a)[:2200]))
        _x_mem = node_script(node, _x_gsrc + r"""
(async()=>{
  const out={}, KD="NGC7380|S50|Shinfield", MIN=60000;
  API["/api/projects"]=__FX__; API["/api/projects/mark"]={ok:true};
  await loadProjects(); settle(); out.start=openMap();
  // Brett folds Still capturing and opens In progress; the list is drawn again, then fetched again
  userClick("adsec-capturing"); userClick("adsec-in_progress"); out.clicked=openMap();
  renderProjects(); settle(); out.redrawn=openMap();
  await loadProjects(); settle(); out.reloaded=openMap();
  // a stage chip opens its section, puts the keyboard on its heading, and that is remembered
  const chip=box.chips.find(c=>c.attrs.href==="#adsec-done"), ev={n:0, preventDefault(){ this.n++; }};
  chip.on.click(ev); const s=box.secs.find(x=>x.id==="adsec-done");
  out.chip=[ev.n, s.open, s.sum.focused, s.scrolled]; if(s.on.toggle) s.on.toggle();
  renderProjects(); settle(); out.afterChip=openMap();
  userClick("adsec-done"); renderProjects(); settle(); out.foldedAgain=openMap();
  // typing in Search: the box keeps the keyboard and the caret, the list narrows, and the pane on the right is left as it is
  const paneSets=det.sets;
  DOC.focus=box.find; box.find.value="s30 pro"; box.find.selectionStart=7; box.find.on.input();
  out.typed=[deskFind, box.find.value, box.find.focused, box.find.sel, box.rows.length, det.sets-paneSets]; settle();
  // a search opens every section; when it is cleared they are as Brett left them
  deskFind="wizard"; renderProjects(); out.searching=openMap(); settle();
  deskFind=""; renderProjects(); settle(); out.afterSearch=openMap();
  // a mark opens its row's section, and it is left open when the answer has gone (the row is still there to see)
  await projMark(KD,"printed"); out.marked=openMap(); settle();
  NOW+=11*MIN; renderProjects(); settle(); out.afterMark=openMap();
  console.log(JSON.stringify(out));
})().catch(e=>{ console.log(JSON.stringify({crash:String(e&&e.stack||e)})); });
""".replace("__FX__", json.dumps(fx2)), timeout=30)
        try:
            _x_m = json.loads(_x_mem.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            _x_m = {}
        _x_left = {"ready_to_process": True, "in_progress": True, "capturing": False, "done": False}
        check("DL (1.18.0) the page remembers the sections: one Brett folded stays folded and one he opened stays open when "
              "the list is drawn again and when it is fetched again; a stage chip opens its section, moves the keyboard to "
              "its heading, and that is remembered until he folds it; a section the page opened by itself for a search is "
              "NOT taken for his choice (cleared, they are as he left them); the section opened for a mark stays open; "
              "typing in Search keeps the keyboard and the caret in the box and does not redraw the right-hand pane",
              all(_x_glue) and _x_mem.returncode == 0
              and _x_m.get("start") == {"ready_to_process": True, "in_progress": False, "capturing": True, "done": False}
              and _x_m["clicked"] == _x_left and _x_m["redrawn"] == _x_left and _x_m["reloaded"] == _x_left
              and _x_m["chip"] == [1, True, 1, 1] and _x_m["afterChip"] == {**_x_left, "done": True} and _x_m["foldedAgain"] == _x_left
              and _x_m["typed"] == ["s30 pro", "s30 pro", 1, [7, 7], 1, 0]
              and _x_m["searching"] == {k_: True for k_ in _x_left} and _x_m["afterSearch"] == _x_left
              and _x_m["marked"] == {**_x_left, "done": True} and _x_m["afterMark"] == {**_x_left, "done": True},
              (_x_mem.stderr[-600:] + json.dumps(_x_m)[:1800]))
        # 1.17.0's own glue: the pane, a pick, Back; and (1.18.0) two answers that cross
        _x_pane = node_script(node, _x_gsrc + r"""
(async()=>{
  const out={}, K="NGC7380|FRA400|Shinfield", FX=__FX__, FEW=__FEW__;
  projPane(); out.noList=det.sets;                                   // nothing fetched yet: the pane is left alone
  API["/api/projects"]={ok:false, why:"missing", command:"py -3 x"}; projSel="Old|Key|Here"; await loadProjects();
  out.notWorkedOut=[det.innerHTML.includes("hasn't been worked out yet"), projSel];
  API["/api/projects"]=FX; await loadProjects();
  out.summary=[det.innerHTML.includes("Ready on this PC"), cols.classList.contains("detail-open")];
  // an archive folder is open in the pane: a redraw of the list leaves it
  deskSel="Some/Folder"; let n=det.sets; renderProjects(); out.folderKept=det.sets===n;
  // a pick, in a narrow window
  NARROW=true; window.scrollY=340; n=OPENED.length; projOpen(K);
  out.pick=[projSel, deskSel, cols.classList.contains("detail-open"), det.innerHTML.includes('class="ad-state2 st-ready_to_process"'),
            box.rows.filter(r=>r.classList.contains("on")).map(r=>r.dataset.prow), OPENED.slice(n), det.scrollTop, SCROLLS.slice(), DOC.focus&&DOC.focus.id];
  // Back: the list again, where it was, the keyboard on that project's name
  kid("deskBack").on.click(); out.back=[cols.classList.contains("detail-open"), SCROLLS.slice(), DOC.focus===rowOf(K).link, projSel];
  // a wide window: no jump to the top, the keyboard stays where it was
  NARROW=false; SCROLLS.length=0; DOC.focus=null; projOpen("NGC7380|S50|Shinfield"); out.wide=[SCROLLS.slice(), DOC.focus];
  // a pick made from inside the pane (a name under 'Ready on this PC'): the keyboard goes to the new page's title, not nowhere
  DOC.focus=EL({closest:q=>q==="#deskDetail"?det:null}); projOpen(K); out.fromPane=[DOC.focus===kid("title",'class="ad-title"'), DOC.focus.tabIndex];
  // a mark set from a project's page in a narrow window (the list is not on screen): the page says it, and Back goes to that row, not to where the list was
  NARROW=true; VISIBLE=false; API["/api/projects/mark"]={ok:true}; await projMark(K,"done");
  out.saidInPage=[kid("deskActMsg").textContent, deskJust.shown, rowOf(K).classList.contains("just")];
  SCROLLS.length=0; DOC.focus=null; VISIBLE=true; kid("deskBack").on.click();
  out.backToMark=[cols.classList.contains("detail-open"), DOC.focus===rowOf(K).link, rowOf(K).scrolled, SCROLLS.slice(), deskJust.shown]; runTimers(); NARROW=false;
  // two fetches whose answers cross (Refresh pressed twice, a mark during a reload): the later request wins, whichever lands last
  HOLD=[]; API["/api/projects"]=FX; const p1=loadProjects(); API["/api/projects"]=FEW; const p2=loadProjects();
  await null; HOLD[1](); await p2; HOLD[0](); await p1; HOLD=null; out.crossed=(/All scopes \((\d+)\)/.exec(box.innerHTML)||[])[1];
  // the list came back without the picked project
  out.goneKey=det.innerHTML.includes("no longer in the list");
  console.log(JSON.stringify(out));
})().catch(e=>{ console.log(JSON.stringify({crash:String(e&&e.stack||e)})); });
""".replace("__FX__", json.dumps(fx2)).replace("__FEW__", json.dumps(fixture)), timeout=30)
        try:
            _x_pn = json.loads(_x_pane.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            _x_pn = {}
        check("TP (1.17.0) the pane's glue: with no list worked out it says so; before a pick it shows what is ready; a "
              "folder opened from the archive list is not replaced when the list is drawn again; a pick shows that "
              "project's page, lights its row only, asks for its archive folder inside the page, and in a narrow window "
              "goes to the top with the keyboard on Back; Back returns to the list where it was with the keyboard on that "
              "project's name; in a wide window nothing jumps; a pick made inside the pane moves the keyboard to the new "
              "title; a mark set on a project's page in a narrow window is said on the page, and Back then goes to that row; "
              "of two answers that cross the later request's wins; a picked project that left the list says so. "
              "Under 1000 px the page shows the list or the details, never both",
              all(_x_glue) and _x_pane.returncode == 0 and _x_pn.get("noList") == 0
              and _x_pn["notWorkedOut"] == [True, None]
              and _x_pn["summary"] == [True, False] and _x_pn["folderKept"] is True
              and _x_pn["pick"] == ["NGC7380|FRA400|Shinfield", None, True, True, ["NGC7380|FRA400|Shinfield"],
                                    [["/".join(ad_wiz), True]], 0, [0], "deskBack"]
              and _x_pn["back"] == [False, [0, 340], True, "NGC7380|FRA400|Shinfield"]
              and _x_pn["wide"] == [[], None] and _x_pn["fromPane"] == [True, -1]
              and _x_pn["saidInPage"] == ["Marked done. It is under Done now.", False, True]
              and _x_pn["backToMark"] == [False, True, 1, [], True]
              and _x_pn["crossed"] == "3" and _x_pn["goneKey"] is True
              # CSS and static markup: node lays nothing out, so these are read
              and "@media(max-width:1000px){\n  .ad-cols.detail-open>.card:first-child{display:none}\n  .ad-cols:not(.detail-open)>#deskDetail{display:none}\n  .ad-back{display:inline-block}" in page
              and '<details class="ad-sec" id="deskFolders">' in page and 'placeholder="Find an archive folder" aria-label="Find an archive folder"' in page
              and "#tab-archive button:focus-visible,#tab-archive a:focus-visible" in page,
              (_x_pane.stderr[-600:] + json.dumps(_x_pn)[:1500]))
        # the Activity log's glue
        _x_lg = re.search(r"let logOpen=null, logWasBusy=false;\nfunction renderLogState\(lines\)\{.*?\n\}\n", js, re.S)
        _x_log = node_script(node, re.search(r"const logIdle=[^\n]*", js).group(0) + "\n" + r"""
const E={};
const $=q=>{ if(!E[q]){ const cls=new Set(); E[q]={textContent:"", attrs:{}, scrollTop:0, scrollHeight:999, cls, setAttribute(k,v){ this.attrs[k]=v; },
  classList:{contains:c=>cls.has(c), toggle:(c,on)=>{ if(on) cls.add(c); else cls.delete(c); }}}; } return E[q]; };
let busy=false;
""" + (_x_lg.group(0) if _x_lg else "") + r"""
const out=[], snap=()=>[$("#logcard").cls.has("quiet"), $("#logLast").textContent, $("#logToggle").textContent, $("#logToggle").attrs["aria-expanded"], $("#log").scrollTop];
const press=()=>{ logOpen=$("#logcard").classList.contains("quiet"); renderLogState(L); };     // what #logToggle's click does (read below)
const clean=Array.from({length:13},(_,i)=>"line "+i);
let L=["▸ scan","✓ done"];
renderLogState(L); out.push(snap());                                   // 0 idle: one line
busy=true; renderLogState(L); out.push(snap());                        // 1 a job: opens, at its newest line
press(); renderLogState(L); out.push(snap());                          // 2 Hide the log, and the next poll of the same job: still hidden
busy=false; L=L.concat(["✗ failed"]); renderLogState(L); out.push(snap());   // 3 the job ends with an error: it opens, hidden or not
press(); renderLogState(L); out.push(snap());                          // 4 hidden by hand while idle: stays hidden
busy=true; renderLogState(L); out.push(snap());                        // 5 the next job: open again
busy=false; L=clean; renderLogState(L); out.push(snap());              // 6 it ends clean: one line again
out.push(logIdle(["✗ old"].concat(clean.slice(1)),false,null).quiet, logIdle(["✗ old"].concat(clean.slice(2)),false,null).quiet);   // 7, 8: a ✗ thirteen lines back, and twelve
out.push(logIdle(["✓ shipped","──────────","==========",""],false,null).last);                                                        // 9: a rule under the last job is not "the latest line"
console.log(JSON.stringify(out));
""", timeout=30)
        _x_l = json.loads(_x_log.stdout) if _x_log.returncode == 0 and _x_log.stdout.strip() else []
        check("TP (1.17.0, 1.18.0) the Activity log's glue: idle it is one line with 'Show the log'; a job opens it at its "
              "newest line; Hide the log holds while that job runs; a job that ends with a ✗ opens it even so; hidden by "
              "hand while idle it stays hidden until the next job, which opens it; a clean end folds it; a ✗ further back "
              "than twelve lines no longer holds it open; a ruled line is never the latest line; the three header buttons are inside the one group that never wraps",
              _x_lg and len(_x_l) == 10
              and _x_l[0] == [True, "✓ done", "Show the log", "false", 0]
              and _x_l[1] == [False, "Running now.", "Hide the log", "true", 999]
              and _x_l[2][:4] == [True, "✓ done", "Show the log", "false"]
              and _x_l[3][:4] == [False, "", "Hide the log", "true"]
              and _x_l[4][:4] == [True, "✗ failed", "Show the log", "false"]
              and _x_l[5][:4] == [False, "Running now.", "Hide the log", "true"]
              and _x_l[6][:4] == [True, "line 12", "Show the log", "false"] and _x_l[7:] == [True, False, "✓ shipped"]
              and '$("#logToggle").addEventListener("click",()=>{ logOpen=$("#logcard").classList.contains("quiet"); renderLogState(LOGLINES); });' in page
              and "renderLogState(s.log); LOGLINES=s.log;" in page
              and re.search(r'<span class="hbtns"><button id="btnScan">Rescan</button>\s*<button id="btnReport">Refresh report</button>\s*<button id="btnEject">Eject</button></span>', page)
              and re.search(r"\.hbtns\{[^}]*flex:none[^}]*white-space:nowrap", page),
              (_x_log.stderr or _x_log.stdout)[-800:])
        # 1.18.0, one light look: the Observatory page and the Ledger
        with open(os.path.join(BUILD, "astro-observatory.html"), encoding="utf-8") as _f:
            _x_obs = _f.read()
        with open(os.path.join(BUILD, "astro-import.py"), encoding="utf-8") as _f:
            _x_eng = _f.read()
        _x_boot = re.search(r"let mem=\{\};\n.*?\ndocument\.documentElement\.dataset\.theme=[^\n]*", _x_obs, re.S)
        _x_th = node_script(node, "const boot=" + json.dumps(_x_boot.group(0) if _x_boot else "throw 0") + r""";
const run=stored=>{ const document={documentElement:{dataset:{}}};
  const localStorage={getItem(){ if(stored==="THROW") throw new Error("no storage"); return stored; }, setItem(){}};
  try{ new Function("localStorage","document",boot)(localStorage,document); }catch(e){ return "crash: "+e; }
  return document.documentElement.dataset.theme; };
console.log(JSON.stringify([null,'{}','{"theme":"dark"}','{"theme":"light"}','{"theme":"auto"}','{"tab":"nights"}','not json','[]',"THROW"].map(run)));
""", timeout=30)
        _x_t = json.loads(_x_th.stdout) if _x_th.returncode == 0 and _x_th.stdout.strip() else []
        _x_decl = lambda css: dict(re.findall(r"(--[\w-]+)\s*:\s*([^;}]+?)\s*[;}]", css or ""))
        _x_blk = lambda pat, s_: _x_decl((re.search(pat, s_, re.S) or [None, ""])[1])
        _x_lm = _x_blk(r'@media \(prefers-color-scheme: light\)\{\s*:root:not\(\[data-theme="dark"\]\)\{(.*?)\}', _x_obs)
        _x_lt = _x_blk(r'\n:root\[data-theme="light"\]\{\s*color-scheme:light;(.*?)\}', _x_obs)
        _x_pp = _x_blk(r"<style>\s*:root\{(.*?)\}", page)
        _x_pd = _x_blk(r"@media \(prefers-color-scheme: dark\)\{:root\{(.*?)\}\}", page)
        _x_led = _x_blk(r"\.viz-root\{color-scheme:light;(.*?)\}", _x_eng)
        _x_ld1 = _x_blk(r'@media \(prefers-color-scheme: dark\)\{:root:where\(:not\(\[data-theme="light"\]\)\) \.viz-root\{color-scheme:dark;(.*?)\}\}', _x_eng)
        _x_ld2 = _x_blk(r'\n:root\[data-theme="dark"\] \.viz-root\{color-scheme:dark;(.*?)\}', _x_eng)
        _x_same = lambda a_, ka, b_, kb: all(a_.get(x_) for x_ in ka) and [a_.get(x_) for x_ in ka] == [b_.get(x_) for x_ in kb]
        check("DL (1.18.0) one light look: the Observatory opens light unless Brett chose dark with its switch (nothing "
              "remembered, another view's memory, a broken or a blocked memory: light; his dark: dark); its two light "
              "blocks (the one the switch sets, and the one a light system gets before the script has run) say the same; "
              "page, card, ink, second ink and muted are the Import tab's own values on the Observatory and on the Ledger; "
              "the Ledger's dark is the Import tab's dark, in both of its dark blocks",
              _x_boot and _x_t == ["light", "light", "dark", "light", "light", "light", "light", "light", "light"]
              and len(_x_lt) >= 40 and _x_lm == _x_lt and _x_pp.get("--page") == "#f4f5f8"
              and _x_same(_x_lt, ("--page", "--card", "--card2", "--ink", "--ink2", "--muted", "--led"),
                          _x_pp, ("--page", "--surface", "--surface2", "--ink", "--ink2", "--muted", "--good"))
              and _x_lt.get("--sky1") == _x_lt.get("--card") and _x_lt.get("--sky-ink") == _x_lt.get("--ink")
              and _x_same(_x_led, ("--page", "--surface-1", "--ink", "--ink-2", "--muted", "--good"),
                          _x_pp, ("--page", "--surface", "--ink", "--ink2", "--muted", "--good"))
              and len(_x_ld1) >= 8 and _x_ld1 == _x_ld2
              and _x_same(_x_ld1, ("--page", "--surface-1", "--ink", "--ink-2", "--muted"), _x_pd, ("--page", "--surface", "--ink", "--ink2", "--muted")),
              (_x_th.stderr[-300:] + json.dumps([_x_t, sorted(set(_x_lm.items()) ^ set(_x_lt.items()))[:8], len(_x_lt),
                                                  {k_: _x_led.get(k_) for k_ in ("--page", "--surface-1", "--ink")}, _x_ld1 == _x_ld2]))[-1200:])
        _x_px = sorted(float(x_) for x_ in re.findall(r"font(?:-size)?:\s*(?:(?:italic|bold|\d00)\s+)*([\d.]+)px", page))
        check("DL (1.18.0) no text on the panel's page is set under 12 px, in its stylesheet or in a style written by the script",
              len(_x_px) > 80 and _x_px[0] >= 12, str(_x_px[:6]))
        _rv_page = page
        check("RV (1.16.0) the page's words: the first tab is Import; the folder list never says '0' or 'Nothing waiting' "
              "for an archive it can't reach ('Not known…'); times are written '16 Nov 2026, 09:25', from the engine's "
              "compact stamp too; the Starfront page has no 'Tunnel not seen up yet'; the Report tab has its own "
              "Generate report button",
              '>Import</button>' in _rv_page and 'data-tab="panel"' in _rv_page and ">Panel</button>" not in _rv_page
              and "Not known: the archive isn't reachable from this" in _rv_page and 'const cut=desk.reachable===false;' in _rv_page
              and "not seen up yet" not in _rv_page and "Connection to Starfront not confirmed yet" in _rv_page
              and 'id="btnReport2"' in _rv_page and "Generate report</button>" in _rv_page,
              "")
        r_when = node_script(node, re.search(r"const MONTHS=[^\n]*", js).group(0) + "\n" + re.search(r"const fmtWhen=[^\n]*", js).group(0)
                             + "\nconsole.log(JSON.stringify([fmtWhen('2026-11-16T092555'), fmtWhen('2026-11-16T09:25:55'), fmtWhen('nonsense')]));\n", timeout=30)
        check("RV (1.16.0) fmtWhen reads the engine's compact stamp (it used to show nothing for it)",
              json.loads(r_when.stdout.strip() or "[]") == ["16 Nov 2026, 09:25", "16 Nov 2026, 09:25", ""], r_when.stdout + r_when.stderr[-300:])
        check("PL without projects.json the section says plainly what to run, and where",
              "hasn't been worked out on this computer yet" in missing and "py -3 x" in missing
              and 'id="deskRefresh"' in missing, missing[-300:])
        check("PL (12 Oct) each row says why it is where it is, the sections are collapsible with "
              "To process open, there is a legend, a scope filter with counts, a Refresh button, the "
              "Mac's record and its age, the unknown-names warning stands out, and 'per its ledger' "
              "is said for a frame the Mac's snapshot could not vouch for",
              "nothing new since 1 Sep 2026" in html and "master saved on the archive: masterLight_HOO.xisf" in html
              and "last night 8 Oct 2026 · ready from 23 Oct 2026" in html
              and '<details class="ad-sec" id="adsec-ready_to_process" open><summary class="eyebrow">To process · 1' in html
              and '<details class="ad-sec" id="adsec-in_progress"><summary class="eyebrow">In progress · 1' in html
              and "Still capturing · 1" in html and 'class="ad-legend"' in html
              and '<select id="deskScope"' in html and "All scopes (3)" in html and "Askar FRA400 (1)" in html
              and 'id="deskRefresh"' in html and "from Mac's record as of 1 Oct 2026 (10 days old)" in html
              and '<p class="ad-warn">⚠ 43 unrecognised targets' in html
              and "on this Mac (per its ledger)" in html,      # rendered as the Mac (the page's default sides, 1.7.1)
              html[-1200:])
        check("PL the scope filter keeps only that scope's rows, and an unreadable list says so without a crash",
              "To process · 1" in filtered and "In progress · " not in filtered and "Still capturing · " not in filtered
              and "couldn't be read" in unreadable and 'id="deskRefresh"' in unreadable,
              filtered[-300:] + unreadable[-300:])
    else:
        skip("PL node isn't installed: the inline script's parse check and the rendered "
              "To-process section")
    statuses = set(re.findall(r'sect\("[^"]+","([a-z_]+)"\)', page)) | \
        set(re.findall(r'status==="([a-z_]+)"', page))
    check("PL every status string the page uses is one the engine writes",
          statuses and statuses <= {"capturing", "ready_to_process", "in_progress", "done", "sample"},   # "sample" since phase 1 (25 Oct)
          str(statuses))
    pj0 = api("/api/projects", url=URLD)
    check("PL /api/projects before --projects has run: ok false, so the tab says to run it "
          "and falls back to the Observatory list",
          pj0.get("ok") is False and pj0.get("projects") is None, json.dumps(pj0))
    os.makedirs(envd.state, exist_ok=True)
    with open(os.path.join(envd.state, "projects.json"), "w", encoding="utf-8") as f:
        json.dump({"schema": "projects/1", "generated_at": "2026-10-10T08:00:00+00:00",
                   "quiet_period_days": 14, "sources": {}, "warnings": [],
                   "projects": [{"target_id": "NGC7380", "name": "Wizard Nebula",
                                 "status": "ready_to_process", "to_process": True,
                                 "last_captured": "2026-09-01", "integration_seconds": 27000,
                                 "datasets": [
                       {"scope": "FRA400", "scope_name": "Askar FRA400", "site": "Shinfield",
                        "status": "ready_to_process", "capture_state": "auto", "nights": 3,
                        "frames": 90, "integration_seconds": 27000,
                        "first_session": "2026-08-20", "last_session": "2026-09-01",
                        "locations": ["chillblast_archive"],
                        "archive_rel": "/".join(ad_wiz)},
                       {"scope": "S30P", "scope_name": "Seestar S30 Pro", "site": "Shinfield",
                        "status": "capturing", "capture_state": "auto", "nights": 1,
                        "frames": 10, "integration_seconds": 100,
                        "first_session": "2026-10-08", "last_session": "2026-10-08",
                        "locations": ["mac"], "archive_rel": None}]}]}, f)
    pj = api("/api/projects", url=URLD)
    pj_ds = (pj.get("projects") or {}).get("projects", [{}])[0].get("datasets", [{}])[0]
    check("PL /api/projects serves projects.json once it exists, with the opener's name "
          "for the button",
          pj.get("ok") is True and pj.get("opener") in ("Explorer", "Finder")
          and pj_ds.get("archive_rel") == "/".join(ad_wiz), json.dumps(pj)[:300])
    # 1.11.6: the mark, over the API (the list is this computer's own, so it may be marked)
    _pjf = os.path.join(envd.state, "projects.json")
    _pj_was = open(_pjf, encoding="utf-8").read()
    _pj_doc = json.loads(_pj_was)
    _pj_doc["projects"][0]["datasets"][1]["key"] = "NGC7380|S30P|Shinfield"
    with open(_pjf, "w", encoding="utf-8") as f:
        json.dump(_pj_doc, f)
    _csf = os.path.join(envd.state, "capture-state.json")
    def _cs_raw(body, token=True):
        h = {"Content-Type": "application/json", **({"X-Astro-Token": TOKEN["v"]} if token else {})}
        req = urllib.request.Request(URLD + "/api/projects/capture-state", data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r_:
                return r_.status, json.loads(r_.read().decode())
        except urllib.error.HTTPError as e_:
            return e_.code, (json.loads(e_.read().decode() or "{}") if e_.code != 403 else {})
    _cm0 = api("/api/projects", url=URLD).get("canMark")
    _cm_no = _cs_raw({"key": "NGC7380|S30P|Shinfield", "state": "complete"}, token=False)[0]
    _cm_bad = [_cs_raw({"key": 7, "state": "complete"})[0], _cs_raw({"key": "No|Such|Thing", "state": "complete"}),
               _cs_raw({"key": "NGC7380|S30P|Shinfield", "state": "sideways"})]
    _cm_none = os.path.exists(_csf)
    _cm_ok = _cs_raw({"key": "NGC7380|S30P|Shinfield", "state": "complete"})
    _cm_file = json.load(open(_csf, encoding="utf-8")) if os.path.exists(_csf) else None
    if os.path.exists(_csf):
        os.remove(_csf)
    with open(_pjf, "w", encoding="utf-8") as f:
        f.write(_pj_was)
    check("PL (1.11.6) /api/projects says this list may be marked (it is this computer's own); 'Mark ready to process' "
          "needs the panel's token; a key that is not text, a dataset the list does not hold and a word that is not a "
          "state are refused in words and write nothing; a good one writes the mark into this computer's "
          "capture-state.json and works the list out again",
          _cm0 is True and _cm_no == 403 and _cm_bad[0] == 400
          and _cm_bad[1][0] == 409 and "has no dataset called" in str(_cm_bad[1][1].get("error"))
          and _cm_bad[2][0] == 409 and "is not a state" in str(_cm_bad[2][1].get("error")) and _cm_none is False
          and _cm_ok[0] == 200 and _cm_ok[1].get("ok") is True and "marked ready to process" in str(_cm_ok[1].get("words"))
          and _cm_file == {"NGC7380|S30P|Shinfield": "complete"},
          json.dumps([_cm0, _cm_no, _cm_bad, _cm_ok, _cm_file])[:900])
    # ── 1.15.0: the finished picture and the hand-set marks ──
    def _fm_raw(path, body=None, token=True):
        h = {"Content-Type": "application/json", **({"X-Astro-Token": TOKEN["v"]} if token else {})}
        req = urllib.request.Request(URLD + path, data=None if body is None else json.dumps(body).encode(),
                                     headers=h if body is not None else {}, method="GET" if body is None else "POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r_:
                raw = r_.read()
                return r_.status, r_.headers.get("Content-Type"), raw
        except urllib.error.HTTPError as e_:
            return e_.code, e_.headers.get("Content-Type"), e_.read()
    _q = urllib.parse.quote
    _fm_t1 = _fm_raw("/api/finals/thumb?rel=" + _q("Wizard final.jpg"))
    _fm_t_bad = [_fm_raw("/api/finals/thumb?rel=" + _q(r_))[0] for r_ in
                 ("prints/Wizard print.tif", "run-me.exe", "../finals/Wizard final.jpg", "/etc/passwd", "nothing.jpg", "")]
    _fm_rec = api("/api/finals/recent", url=URLD)
    _fm_opens0 = len(teh.os_calls(envd.root, "open"))
    _fm_o = [_fm_raw("/api/finals/open", {"rel": "Wizard final.jpg"}, token=False)[0],
             _fm_raw("/api/finals/open", {"rel": "run-me.exe"})[0], _fm_raw("/api/finals/open", {"rel": "../x.jpg"})[0],
             json.loads(_fm_raw("/api/finals/open", {"rel": "Wizard final.jpg"})[2]),
             json.loads(_fm_raw("/api/finals/open", {"rel": "prints/Wizard print.tif", "folder": True})[2])]
    _fm_opened = [c_.get("target") for c_ in teh.os_calls(envd.root, "open")[_fm_opens0:]]
    check("FM (1.15.0) a finished picture's preview is served only for a picture inside Final Astro Images (the JPG as "
          "an image; a TIF with no preview, a program, a path that climbs out, an absolute path, a missing file and no "
          "name at all are 404); the chooser's list holds the two pictures; Open picture needs the panel's token, "
          "refuses anything but such a picture, and opens the file or, asked for the folder, its folder",
          _fm_t1[0] == 200 and str(_fm_t1[1]).startswith("image/") and len(_fm_t1[2]) > 0
          and _fm_t_bad == [404] * 6
          and _fm_rec.get("ok") is True and sorted(f_["rel"] for f_ in _fm_rec["files"]) == ["Wizard final.jpg", "prints/Wizard print.tif"]
          and _fm_o[:3] == [403, 400, 400] and _fm_o[3].get("ok") is True and _fm_o[4].get("ok") is True
          and _fm_opened == [os.path.join(ad_fin, "Wizard final.jpg"), os.path.join(ad_fin, "prints")],
          json.dumps([_fm_t1[:2], _fm_t_bad, _fm_rec, _fm_o, _fm_opened], default=str)[:1200])
    with open(_pjf, "w", encoding="utf-8") as f:
        json.dump(_pj_doc, f)
    _mkf = os.path.join(envd.state, "project-marks.json")
    _K = "NGC7380|S30P|Shinfield"
    def _mk(body, token=True):
        st_, _ct, raw_ = _fm_raw("/api/projects/mark", body, token=token)
        return st_, (json.loads(raw_.decode() or "{}") if st_ != 403 else {})
    _mk_bad = [_mk({"key": _K, "what": "done"}, token=False)[0], _mk({"key": 7, "what": "done"})[0],
               _mk({"key": _K, "what": "framed"}), _mk({"key": "No|Such|Thing", "what": "done"}),
               _mk({"key": _K, "what": "link", "rel": "run-me.exe"})]
    _mk_none = os.path.exists(_mkf)
    _mk_ok = [_mk({"key": _K, "what": "printed"}), _mk({"key": _K, "what": "link", "rel": "prints/Wizard print.tif"})]
    _mk_file = json.load(open(_mkf, encoding="utf-8")) if os.path.exists(_mkf) else None
    if os.path.exists(_mkf):
        os.remove(_mkf)
    with open(_pjf, "w", encoding="utf-8") as f:
        f.write(_pj_was)
    check("FM (1.15.0) /api/projects/mark: Mark printed and Link a picture need the panel's token; a key that is not "
          "text, a word that is not a mark, a dataset the list does not hold and a file that is not a picture in Final "
          "Astro Images are refused in words and write nothing; good ones are written into this computer's "
          "project-marks.json and the list is worked out again",
          _mk_bad[0] == 403 and _mk_bad[1] == 400 and _mk_bad[2][0] == 409 and "is not a mark" in str(_mk_bad[2][1].get("error"))
          and _mk_bad[3][0] == 409 and "has no dataset called" in str(_mk_bad[3][1].get("error"))
          and _mk_bad[4][0] == 409 and "is not a picture inside Final Astro Images" in str(_mk_bad[4][1].get("error"))
          and _mk_none is False and all(r_[0] == 200 and r_[1].get("ok") is True for r_ in _mk_ok)
          and "marked printed" in str(_mk_ok[0][1].get("words"))
          and isinstance(_mk_file, dict) and list(_mk_file["datasets"]) == [_K]
          and _mk_file["datasets"][_K]["finals"] == ["prints/Wizard print.tif"] and "at" in _mk_file["datasets"][_K]["printed"],
          json.dumps([_mk_bad, _mk_ok, _mk_file])[:1200])
    opens_before = len(teh.os_calls(envd.root, "open"))
    r_open = api("/api/archive/open", {"rel": pj_ds["archive_rel"]}, url=URLD)
    opens_now = teh.os_calls(envd.root, "open")
    check("PL Open in Explorer/Finder from a To-process row opens the dataset's target "
          "folder on the archive (recorded in test mode)",
          r_open.get("ok") is True and len(opens_now) == opens_before + 1
          and opens_now[-1].get("target") == os.path.join(ad_arch, *ad_wiz),
          json.dumps([r_open, opens_now[-2:]]))
    with open(os.path.join(envd.state, "projects.json"), "w", encoding="utf-8") as f:
        json.dump({"schema": "projects/1", "generated_at": "x", "quiet_period_days": 14,
                   "sources": {}, "warnings": [], "projects": [
                       {"target_id": "X", "name": "X", "status": "ready_to_process",
                        "to_process": True, "last_captured": "2026-09-01",
                        "integration_seconds": 0, "datasets": [
                            {"scope": "S30P", "status": "ready_to_process",
                             "archive_rel": "../state"}]}]}, f)
    r_bad = api("/api/archive/open", {"rel": "../state"}, url=URLD)
    check("PL a hand-edited projects.json cannot point the open outside the archive",
          r_bad.get("_status") == 400 and len(teh.os_calls(envd.root, "open")) == opens_before + 1,
          json.dumps(r_bad))
    os.remove(os.path.join(envd.state, "projects.json"))
    # (12 Oct) the page knows when it is stale; a failed open never reads "Opened"
    st = api("/api/state", url=URLD)
    check("PL /api/state carries the panel's boot id and version, and the page carries the same boot id",
          isinstance(st.get("boot"), str) and len(st["boot"]) == 16 and st.get("version") == api("/api/ping", url=URLD).get("version")
          and f'const BOOT="{st["boot"]}"' in page and "function showStale" in page
          and "s.boot!==BOOT" in page, json.dumps([st.get("boot"), st.get("version")]))
    r_rebuild = api("/api/projects/rebuild", {}, url=URLD)
    check("PL the Refresh button rebuilds projects.json in the panel (the engine's own --projects, one at a time)",
          r_rebuild.get("ok") is True and os.path.isfile(os.path.join(envd.state, "projects.json"))
          and "Wrote" in (r_rebuild.get("said") or ""), json.dumps(r_rebuild)[-400:])
    os.remove(os.path.join(envd.state, "projects.json"))
    check("AD read-only: after all of it the archive is exactly as it was (no _verify probe)",
          ad_tree() == tree0 and not os.path.exists(os.path.join(ad_arch, "_verify")))
finally:
    procd.terminate()
    procd.wait(timeout=30)


print("\n── Chain NL: a panel on a computer that never imported (the archive PC) ──")
envn = teh.Env("NL", asiair=False, seestar=False)
shutil.copytree(os.path.join(BUILD, "contract"), os.path.join(envn.root, "contract"))
shutil.copy(os.path.join(BUILD, "astro-observatory.html"), os.path.join(envn.root, "astro-observatory.html"))
envn.env.update({"ASTRO_CONTRACT_DIR": os.path.join(envn.root, "contract"), "ASTRO_SHIP_FOLDER": "pc",
                 "ASTRO_OBSERVATORY_TEMPLATE": os.path.join(envn.root, "astro-observatory.html"),
                 # the fixture's one 10 s frame must still read as a real dataset, not a
                 # sample (the 1.8.0 rule); the HN checks cover samples with their own fixture
                 "ASTRO_SAMPLE_MINUTES": "0"})
os.makedirs(os.path.join(envn.archive, "S30P"), exist_ok=True)
PORTN = int(envn.env["ASTRO_PANEL_PORT"])
URLN = f"http://127.0.0.1:{PORTN}"
procn = start_panel(envn, PORTN)
try:
    own_panel(URLN, envn, procn, "NL the no-ledger panel answers with its own instance id")
    def get_dash():
        with urllib.request.urlopen(URLN + "/dashboard?t=1", timeout=15) as resp:
            return resp.status, resp.headers.get("X-Frame-Options"), resp.read().decode()
    code, xfo, body = get_dash()
    check("NL the Dashboard tab on a computer with no ledger is a plain sentence (200, framable), not a browser error page",
          code == 200 and xfo == "SAMEORIGIN" and "Nothing has been imported on this" in body
          and "NoneType" not in body, f"{code} {xfo} {body[-200:]}")
    def get_obs():
        with urllib.request.urlopen(URLN + "/observatory?t=1", timeout=30) as resp:
            return resp.status, resp.headers.get("X-Frame-Options"), resp.read().decode()
    code, xfo, body = get_obs()
    check("OB the Observatory tab before anything was worked out is a plain sentence naming Refresh (200, framable)",
          code == 200 and xfo == "SAMEORIGIN" and "hasn't been worked out" in body and "Refresh" in body
          and "<script id=\"dataset\"" not in body, f"{code} {xfo} {body[-200:]}")
    with urllib.request.urlopen(URLN + "/", timeout=15) as resp:
        _pagen = resp.read().decode()
    check("OB the panel's tabs lead with the job (Panel, To process, Observatory, Starfront from 1.11.0, Ledger, Report), each with a "
          "tooltip; the Observatory tab frames /observatory, has its own Refresh, fills the window (flex), and "
          "listens only to its own frame for open / show requests",
          lambda: [m.group(1) for m in re.finditer(r'data-tab="([a-z]+)"[^>]*title="', _pagen)]
                  == ["panel", "archive", "observatory", "starfront", "dash", "report"]
          and ">To process</button>" in _pagen and 'id="obsFrame"' in _pagen and '"/observatory?t="' in _pagen
          and 'id="obsRefresh"' in _pagen and "#tab-observatory{flex:1;min-height:0" in _pagen
          and "e.source!==fr.contentWindow" in _pagen and 'd.kind==="archive-open"' in _pagen
          and 'd.kind==="archive-show"' in _pagen and 'd.kind==="observatory-ready"' in _pagen,
          _pagen[:200])
    check("OB5 (1.7.5) the panel's own 'Worked out … Refresh now' row goes once the page says it is ready (the "
          "page carries the freshness line and Refresh), comes back while the frame loads or is a note; the page's "
          "Refresh and 'Open the Panel' arrive as observatory-refresh and open-panel and nothing else is accepted; "
          "the footer line is off the Observatory tab; 'see Data checks', never 'Data health'",
          lambda: 'd.kind==="observatory-refresh"' in _pagen and '$("#obsRefresh").click()' in _pagen
          and 'd.kind==="open-panel"' in _pagen and "data-tab=\"panel\"]'); if(b) b.click();" in _pagen
          and '$("#obsHead").style.display="none"' in _pagen and '$("#obsHead").style.display=""' in _pagen
          and 'b.dataset.tab==="observatory"?"none":""' in _pagen and "(see Data health)" not in _pagen,
          _pagen[:200])
    os.makedirs(os.path.join(envn.archive, "_verify", "mac"))
    with open(os.path.join(envn.archive, "_verify", "mac", "ledger-snapshot.json"), "w") as f:
        json.dump({"schema": "ledger-snapshot/1", "machine": "Mac", "machineId": "mac", "machineUid": "m",
                   "at": "2026-10-01T08:00:00Z", "customNames": {},
                   "files": {"a": {"filename": "Light_M 31_10.0s_20260901-220000.fit", "target": "M 31",
                                   "displayName": "M 31 - Andromeda", "night": "2026-09-01", "sourceType": "sub",
                                   "exposureSeconds": 10.0, "size": 4, "sha256": "aa" * 32, "device": "seestar",
                                   "scope": "Seestar S30 Pro", "here": True}}}, f)
    code, xfo, body = get_dash()
    check("NL with the Mac's snapshot on the archive the Dashboard shows the Mac's record, with a banner saying so and how old it is",
          code == 200 and xfo == "SAMEORIGIN" and "This is the Mac's record" in body and "2026-10-01" in body
          and "day(s) ago" in body and "M 31" in body and "__DATA__" not in body, f"{code} {xfo} {body[:300]}")
    # the Refresh button's endpoint writes projects.json and observatory.json; the tab reads the file
    load_token(URLN)
    _rb = api("/api/projects/rebuild", {}, url=URLN)
    code, xfo, body = get_obs()
    _m = re.search(r'<script id="dataset" type="application/json">(.*?)</script>', body, re.S)
    _dsn = {}
    try:
        _dsn = json.loads(_m.group(1)) if _m else {}
    except ValueError as e:
        _dsn = {"error": str(e)}
    check("OB after Refresh the Observatory renders the Mac's record from observatory.json: the page, its "
          "dataset, Andromeda by its code, one session, the snapshot named, no slot left",
          lambda: _rb.get("ok") is True and os.path.isfile(os.path.join(envn.state, "observatory.json"))
          and code == 200 and xfo == "SAMEORIGIN" and "Astro Archive Observatory" in body and "__DATASET__" not in body
          and _dsn.get("schema") == "observatory/1" and [x["name"] for x in _dsn.get("targets", [])] == ["Andromeda Galaxy (M 31)"]
          and len(_dsn.get("sessions", [])) == 1 and _dsn["inputs"]["snapshot"]["machine"] == "Mac"
          and _dsn["targets"][0]["statusCards"][0]["state"] == "stacked" and "<" not in _m.group(1)
          and "What each scope captured" in body and "Needs your attention" in body,
          f"{code} {xfo} rb={json.dumps(_rb)[:200]} " + (json.dumps(_dsn)[:400] if _dsn else body[:300]))
    check("OB (1.7.2) every scope row opens the scope: a scope's name in the six-scope strip, its share-bar "
          "slice and its Equipment card open the scope panel (openScope -> scopePanelFor: one row per object, "
          "90 nights / a year / everything, the quiet band), and every dot opens the night panel (openNight)",
          lambda: "function openScope(cam)" in body and "function scopePanelFor(cam" in body
          and body.count("openScope(") >= 4 and "function openNight(cam,night,target,host" in body
          and "function nightPanelFor(cam,night,target)" in body
          and '["90","90 nights",90],["365","a year",365],["all","everything",' in body
          and "what it has been doing" in body and "Timeline of its projects" in body,
          body[:200])
    check("OB5 (1.7.5) the page opens on the history: the Recent nights ledger (a week / 14 / 30 nights, blank "
          "nights collapsed, the pending-import line naming the targets with 'Open the Panel to import'), the scope "
          "chart rebuilt (tiles, the moon from the date, all-scopes columns, one row per scope, a selected night with "
          "Previous / Next, resting scopes folded), What each scope shot, cards with one row per scope and one lane "
          "per scope, one freshness line, Refresh and Key in the bar; no 'Data health', no stamp in the bar",
          lambda: "function renderRecent(card,changed)" in body and 'id="pendLine"' in body
          and "Open Import" in body and "no frames on any scope" in body
          and "nights after it are not in this list" in body and "function chartData(N)" in body
          and "function moonAt(night)" in body and "29.530588853" in body
          and "Nights with the moon under half lit" in body and "Biggest night" in body
          and "Resting this period" in body and "length is hours imaged" in body
          and "function renderShotBars(box,d)" in body and "What each scope shot" in body
          and "function latestTxt(t)" in body and "mosaic on the " in body and '"srow"' in body
          and "Built on the " in body and 'id="refreshBtn"' in body and 'id="keyBtn"' in body
          and 'kind:"observatory-refresh"' in body and 'kind:"open-panel"' in body
          and "ready to process from " in body and "Data health" not in body and 'id="asof"' not in body
          and "a grey dot is a night on more than one" not in body and "http://" not in body.replace("http://www.w3.org/2000/svg", ""),
          body[:200])
    check("OB (16 Oct, 1.7.2) the page normalises a thin dataset (missing keys filled once, a null pendingImport "
          "stays null so the page never claims a camera is empty, an unknown state falls back), the drawer is a "
          "dialog, the tooltip is hidden from readers, and scope colour comes only from the dataset (no palette)",
          lambda: "function normalise(d)" in body and "reconciliation:[],warnings:[]" in body
          and "v===null?null:" in body and "stageOf(" in body and "function showDrawer(" in body
          and '<div class="tt" id="tt" aria-hidden="true" role="tooltip">' in body
          and "const CAMORDER" not in body and "--cam-s30p" not in body
          and 'const col=cam=>(BY[cam]&&BY[cam].colour)||"var(--muted)"' in body,
          body[:200])
    # 1.7.2: the page's live refresh: the status carries the Observatory's stamp, and the dataset
    # alone is one GET away (same token and origin rules as the page)
    _stq = {"observatory": api("/api/observatory/status", url=URLN)}
    with urllib.request.urlopen(URLN + "/observatory?json=1&t=2", timeout=30) as resp:
        _dsj = json.loads(resp.read().decode())
    check("OB (1.7.2) /api/observatory/status carries the Observatory's stamp (the dataset's generatedAtIso) and "
          "whether a rebuild is running, and /observatory?json=1 returns the dataset itself with the new facts",
          lambda: isinstance(_stq.get("observatory"), dict) and _stq["observatory"]["generatedAtIso"] == _dsn.get("generatedAtIso")
          and _stq["observatory"]["rebuilding"] is False
          and _dsj.get("schema") == "observatory/1" and _dsj.get("generatedAtIso") == _dsn.get("generatedAtIso")
          and isinstance(_dsj.get("notCounted"), dict) and isinstance(_dsj.get("notices"), list)
          and "scopeOrder" in _dsj and "pendingImport" in _dsj
          and _dsj["targets"][0]["programmes"][0].get("captureState") == "auto"
          and isinstance(_dsj["targets"][0]["programmes"][0].get("sessions"), list),
          json.dumps([_stq.get("observatory"), {k: _dsj.get(k) for k in ("schema", "notCounted", "scopeOrder", "pendingImport")}])[:600])
    # the review round of 17 Oct: a scan with no camera leaves no scan summary; what is still on a
    # camera is THIS computer's last scan, merged at serve time even into a published record
    api("/api/scan", {}, url=URLN)
    _t0 = time.time()
    while time.time() - _t0 < 60 and api("/api/state", url=URLN).get("status") != "idle":
        time.sleep(0.3)
    _no_sum = not os.path.isfile(os.path.join(envn.state, "last-scan.json"))
    with open(os.path.join(envn.state, "last-scan.json"), "w") as f:
        json.dump({"schema": "scan-summary/1", "files": 3559, "targets": 29, "camera": "Seestar",
                   "failedEject": True, "seenAt": "2026-10-16T08:50:00+00:00", "machine": "PC"}, f)
    with urllib.request.urlopen(URLN + "/observatory?json=1&t=3", timeout=30) as resp:
        _dsp = json.loads(resp.read().decode())
    check("OB (review, 1.7.2) a scan with no camera writes no scan summary (so the page says 'not checked', never "
          "'nothing left'); this computer's last scan is merged into the served record at serve time",
          lambda: _no_sum and (_dsp.get("pendingImport") or {}).get("files") == 3559
          and _dsp["pendingImport"]["failedEject"] is True and isinstance(_dsp["pendingImport"].get("ageHours"), (int, float)),
          json.dumps([_no_sum, _dsp.get("pendingImport")])[:400])
    # every script block of the page parses (node), so a slip in the template can't blank the tab
    import shutil as _sh2
    _node = _sh2.which("node") or next((p for p in ("/opt/node22/bin/node", "/usr/local/bin/node")
                                        if os.path.isfile(p)), None)
    _blocks = re.findall(r"<script>(.*?)</script>", body, re.S)
    if _node and _blocks:
        _bad = []
        for i, b in enumerate(_blocks):
            rp = subprocess.run([_node, "-e", "new Function(require('fs').readFileSync(0,'utf8'))"],
                                input=b, capture_output=True, text=True, timeout=30)
            if rp.returncode != 0:
                _bad.append(f"block {i}: {rp.stderr[-200:]}")
        check(f"OB the Observatory page's {len(_blocks)} script blocks parse (node)", not _bad, "; ".join(_bad))
        rj = subprocess.run([_node, "-e", "JSON.parse(require('fs').readFileSync(0,'utf8'))"],
                            input=_m.group(1) if _m else "x", capture_output=True, text=True, timeout=30)
        check("OB the dataset block parses with a browser's JSON.parse (node)", rj.returncode == 0, rj.stderr[-200:])
    else:
        skip("OB the Observatory page's script blocks parse (needs node)")
    # ── HN: phase 1, honest numbers (25 Oct 2026, Observatory_UX_Plan §6) ──────────────────────
    # The page's pure layer (orderDatasets, pipelineGroups, stateTotals, ruleLine, finalsChecks,
    # statesKeptText, newFramesNote, the §9.1 formats) is cut out of the SERVED page and run in node,
    # and the panel's projectsHtml is rendered from the SAME datasets written the projects.json way,
    # so one fixture proves the two lists agree. The expected order is worked out by hand from the
    # rule (most recent capture first; a ready list newest readySince first; ties by hours), not by
    # either implementation.
    import datetime as _hn_dt
    _hn_year = _hn_dt.date.today().year
    _hn_date = lambda dow_d_mon, year: dow_d_mon + ("" if year == _hn_year else " %d" % year)   # "Fri 16 Oct", the year only when not this year
    _HN = [   # one dataset per row: the target, its scope, the engine's facts and phase 1 fields; `old` is the row's 1.7.6 shape
        dict(t="Wizard Nebula (NGC 7380)", tid="wiz", sc="FRA400", cam="Askar FRA400", status="ready_to_process",
             h=12.5, f=900, n=5, last="2026-10-01", readySince="2026-10-16", reason="ready since Fri 16 Oct · 12.5 h on the FRA400"),
        dict(t="Wizard Nebula (NGC 7380)", tid="wiz", sc="S30P", cam="Seestar S30 Pro", status="capturing",
             h=0.75, f=600, n=2, last="2026-10-20", reason="still capturing · ready from Wed 4 Nov"),
        dict(t="Black Eye Galaxy (M 64)", tid="m64", sc="S50", cam="Seestar S50", status="ready_to_process",         # the same night and ready day as the Wizard: more hours wins
             h=29.4, f=3000, n=9, last="2026-10-01", readySince="2026-10-16", reason="ready since Fri 16 Oct · 29.4 h on the S50"),
        dict(t="Great Globular (M 13)", tid="m13", sc="S30P", cam="Seestar S30 Pro", status="ready_to_process",       # closed by hand that night: an older readySince sorts after
             h=4.0, f=400, n=2, last="2026-10-01", readySince="2026-10-01", captureState="complete", reason="ready since Thu 1 Oct · 4.0 h on the S30 Pro"),
        dict(t="Helix Nebula (NGC 7293)", tid="hel", sc="107PHQ", cam="Askar 107PHQ", status="in_progress",
             h=6.0, f=500, n=3, last="2026-10-18", masters=["masterLight_FRA.xisf"], reason="master in the folder · 6.0 h on the 107PHQ"),
        dict(t="Beehive Cluster (M 44)", tid="bee", sc="FRA400", cam="Askar FRA400", status="done",
             h=3.2, f=200, n=2, last="2026-10-19", finals=["Beehive FRA400.jpg"], finalDate="2026-10-16", newFramesSinceFinal=True, reason="finished · final of Fri 16 Oct"),
        dict(t="NGC 6229", tid="n6229", sc="S30P", cam="Seestar S30 Pro", status="sample", sample=True,                 # the rule's sample (3 min): status "sample" since phase 1
             h=0.05, f=30, n=1, last="2026-10-21", reason="sample · 3 min on the S30 Pro", old=dict(status="capturing", sample=False)),
        dict(t="Betelgeuse", tid="betel", sc="S50", cam="Seestar S50", status="sample", sample=True, captureState="sample",   # Brett's quick-look flag
             h=0.1, f=36, n=1, last="2026-09-01", reason="sample · 6 min on the S50", old=dict(status="ready_to_process")),
        dict(t="Tadpoles Nebula (IC 410)", tid="tad", sc="S30P", cam="Seestar S30 Pro", status="capturing",
             h=1.5, f=540, n=1, last="2026-10-22", readyOn="2026-11-06"),
    ]
    _HN_EXPECT = [("ready_to_process", "Black Eye Galaxy (M 64)", "Seestar S50"), ("ready_to_process", "Wizard Nebula (NGC 7380)", "Askar FRA400"),
                  ("ready_to_process", "Great Globular (M 13)", "Seestar S30 Pro"), ("in_progress", "Helix Nebula (NGC 7293)", "Askar 107PHQ"),
                  ("capturing", "Tadpoles Nebula (IC 410)", "Seestar S30 Pro"), ("capturing", "Wizard Nebula (NGC 7380)", "Seestar S30 Pro"),
                  ("done", "Beehive Cluster (M 44)", "Askar FRA400")]
    _HN_RULES = {"quietDays": 10, "sampleMinutes": 20, "activeWindowNights": 30}      # not the defaults, so the line proves it reads them

    def _hn_obs(rows, **top):
        """the Observatory record (observatory/1) for the rows: programmes under their targets"""
        tg = {}
        for r in rows:
            t = tg.setdefault(r["tid"], {"id": r["tid"], "name": r["t"], "programmes": [], "statusCards": [], "codes": [], "cameras": [],
                                         "hours": 0, "lights": 0, "nights": 0, "lastNight": ""})
            p = {"camera": r["cam"], "status": r["status"], "hours": r["h"], "lights": r["f"], "nights": r["n"], "lastNight": r["last"],
                 "firstNight": r["last"], "captureState": r.get("captureState", "auto"), "captureStateSource": "rule", "sample": r.get("sample", False),
                 "mastersNamed": r.get("masters", []), "finalsNamed": r.get("finals", [])}
            for k in ("readySince", "reason", "finalDate", "newFramesSinceFinal", "readyOn"):
                if k in r:
                    p[k] = r[k]
            t["programmes"].append(p); t["cameras"].append(r["cam"]); t["hours"] += r["h"]; t["lights"] += r["f"]; t["nights"] += r["n"]
            t["lastNight"] = max(t["lastNight"], r["last"])
        d = {"schema": "observatory/1", "asOfNight": "2026-10-23", "quietPeriodDays": 14, "targets": list(tg.values()), "sessions": [], "scopes": []}
        d.update(top)
        return d

    def _hn_pj(rows, **top):
        """the same datasets as projects.json (the panel's list)"""
        pj = {}
        for r in rows:
            t = pj.setdefault(r["tid"], {"target_id": r["tid"], "name": r["t"], "datasets": []})
            d = {"scope": r["sc"], "scope_name": r["cam"], "site": "Shinfield", "status": r["status"], "nights": r["n"], "frames": r["f"],
                 "integration_seconds": int(round(r["h"] * 3600)), "last_session": r["last"], "locations": ["chillblast_archive"],
                 "archive_rel": r["sc"] + "/" + r["tid"], "sample": r.get("sample", False)}
            if r.get("captureState") == "complete":
                d["capture_state"] = "complete"
            for k in ("masters", "finals"):
                if k in r:
                    d[k] = r[k]
            for k, pk in (("readySince", "ready_since"), ("reason", "reason"), ("finalDate", "final_date"), ("newFramesSinceFinal", "new_frames_since_final")):
                if k in r:
                    d[pk] = r[k]
            t["datasets"].append(d)
        doc = {"schema": "projects/1", "generated_at": "2026-10-23T08:00:00+00:00", "quiet_period_days": 14, "warnings": [], "projects": list(pj.values())}
        doc.update(top)
        return {"ok": True, "opener": "Finder", "projects": doc}

    _HN_PAGE_PATS = (r"const DEFAULTS = \{.*?\nconst STATE_OF_STATUS=[^\n]*\n", r"const dayMs=864e5;\n.*?const nightIdx=[^\n]*\n",
                     r"const ST=\{.*?\nconst stKey=[^\n]*\n",
                     r"/\* ---------- formatting: ONE rounding function.*?/\* ==== end of the phase 1 pure layer ==== \*/")
    _HN_HARNESS = r"""
let D=JSON.parse(require('fs').readFileSync(0,'utf8')); D=normalise(D);
let SESS=D.sessions, TG=D.targets, PROGS=[]; for(const t of TG) for(const p of t.programmes) PROGS.push({...p,target:t.name,tid:t.id,t});
const out={}; const pg=pipelineGroups();
out.order=pg.groups.flatMap(g=>g.list.map(p=>[g.k,p.target,p.camera])); out.samples=pg.samples.map(p=>p.target);
out.queueReady=orderDatasets(PROGS.filter(p=>!isSample(p)&&stKey(p)==="ready_to_process")).map(p=>p.target);
out.targetsDefault=orderDatasets(TG.filter(t=>!sampleOnly(t))).map(t=>t.name); out.sampleOnly=TG.filter(sampleOnly).map(t=>t.name);
out.totals=stateTotals(); out.rule=ruleLine(); out.kept=statesKeptText(); out.fc=finalsChecks(); out.samplesLine=samplesLine(); out.quiet=RULES().quietDays;
out.reasons=Object.fromEntries(PROGS.map(p=>[p.target+"|"+p.camera,reasonTxt(p)])); out.notes=Object.fromEntries(PROGS.filter(p=>newFramesNote(p)).map(p=>[p.target,newFramesNote(p)]));
out.fmt=[fmtH(0.75),fmtH(0.05),fmtH(1),fmtH(3.24),fmtH(0),fmtDate("2026-10-16"),fmtDate("2025-12-03"),sumH([0.5,0.5,1.04]),fmtHp(0.5).u];
process.stdout.write(JSON.stringify(out));
"""
    _hn_page_pieces = [re.search(p_, body, re.S) for p_ in _HN_PAGE_PATS]
    _hn_panel_m = re.search(r"<script>(.*?)</script>", _pagen, re.S)
    _hn_panel_pieces = [re.search(p_, _hn_panel_m.group(1) if _hn_panel_m else "", re.S) for p_ in
                        (r"const MONTHS=[^\n]*", r"const esc=[^\n]*", r"const fmtNight=[^\n]*",
                         r"const PROJ_WHERE=.*?\nfunction projectsHtml\(pj, opts\)\{.*?\n\}\n")]
    if _node:
        check("HN (phase 1) the served page carries the phase 1 pure layer (DEFAULTS and normalise, the night helpers, the ST "
              "vocabulary with stKey, the formatting helpers through 'end of the phase 1 pure layer') and the panel its "
              "projectsHtml, so the checks below can cut them out and run them in node",
              all(_hn_page_pieces) and all(_hn_panel_pieces), str([bool(m_) for m_ in _hn_page_pieces + _hn_panel_pieces]))
    if _node and all(_hn_page_pieces) and all(_hn_panel_pieces):
        _hn_js = "\n".join(m_.group(0) for m_ in _hn_page_pieces) + _HN_HARNESS

        def _hn_run(record):
            r_ = node_script(_node, _hn_js, input=json.dumps(record), timeout=30)
            if r_.returncode != 0:
                return {"error": r_.stderr[-400:]}
            try:
                return json.loads(r_.stdout)
            except ValueError as e_:
                return {"error": str(e_) + r_.stdout[-200:]}

        def _hn_panel(pj):
            h_ = "let deskSel=null;\n" + "\n".join(m_.group(0) for m_ in _hn_panel_pieces) + f"\nprocess.stdout.write(projectsHtml({json.dumps(pj)}));\n"
            r_ = node_script(_node, h_, timeout=30)
            return r_.stdout if r_.returncode == 0 else "ERROR " + r_.stderr[-400:]

        _hn_fc = {"finalsUnmatched": [{"file": "Soul Nebula HOO.jpg", "folder": "ZWO Askar Scopes", "why": "no target named Soul in the importer's list"}],
                  "finalsAmbiguous": [{"file": "Elephant Trunk.tif", "target": "Elephant's Trunk (IC 1396)", "scopes": ["Askar FRA400", "Askar 107PHQ"]}],
                  "statesKeptFrom": "2026-10-21T03:38:00+00:00", "rules": _HN_RULES,
                  "notices": [{"kind": "finals_unmatched", "count": 1, "text": "1 finished picture(s) match no dataset"},       # the engine's spellings
                              {"kind": "finals-ambiguous", "count": 1, "text": "1 finished picture(s) could be of either Askar"},
                              {"kind": "states_kept", "count": 3, "text": "states kept from 2026-10-21T03:38:00+00:00: Final Astro Images could not be read, so 3 dataset(s) keep the done / in progress state they had"}]}
        _o1 = _hn_run(_hn_obs(_HN, **_hn_fc))                                 # counts added up by the page (no stateCounts)
        _o2 = _hn_run(_hn_obs(_HN, stateCounts={"capturing": 2, "ready_to_process": 3, "in_progress": 1, "done": 7, "sample": 2},
                              stateHours={"capturing": 2.3, "ready_to_process": 45.9, "in_progress": 6.0, "done": 30.0, "sample": 0.15}, **_hn_fc))
        _h1 = _hn_panel(_hn_pj(_HN, rules=_HN_RULES))
        _h_names = re.findall(r'<div class="tname">(?:<a [^>]*>)?(.*?)(?:</a>)?</div>', _h1)
        _h_secs = re.findall(r'<summary class="eyebrow">(.*?)</summary>', _h1)
        _h_notes = re.findall(r'<div class="tnote"[^>]*>(.*?)</div>', _h1)
        _p_order = [tuple(x) for x in (_o1.get("order") or [])]
        check("HN (phase 1) one order everywhere: the page's orderDatasets (What to do next, the Pipeline board, the Targets "
              "default, the lanes) and the panel's To process tab put the same first five datasets in the same order, and it "
              "is the engine's rule worked out by hand (most recent capture first; the same night, newest readySince first; "
              "then hours; then name); the Ready column is the Pipeline's Ready group",
              lambda: _p_order[:5] == _HN_EXPECT[:5] and _p_order == _HN_EXPECT
              and _h_names[:5] == [x[1] for x in _HN_EXPECT[:5]] and _h_names[:7] == [x[1] for x in _HN_EXPECT]
              and _o1["queueReady"] == [x[1] for x in _HN_EXPECT[:3]]
              and _o1["targetsDefault"] == ["Tadpoles Nebula (IC 410)", "Wizard Nebula (NGC 7380)", "Beehive Cluster (M 44)", "Helix Nebula (NGC 7293)",
                                            "Black Eye Galaxy (M 64)", "Great Globular (M 13)"],
              json.dumps([_p_order, _h_names, _o1.get("error"), _h1[:300] if _h1.startswith("ERROR") else ""])[:900])
        check("HN (phase 1) every queue row carries the engine's reason when the record has one, else the page's own words "
              "('ready since', 'ready to process from', 'nothing new for'); the panel row shows the same reason",
              lambda: _o1["reasons"]["Black Eye Galaxy (M 64)|Seestar S50"] == "ready since Fri 16 Oct · 29.4 h on the S50"
              and _o1["reasons"]["Great Globular (M 13)|Seestar S30 Pro"] == "ready since Thu 1 Oct · 4.0 h on the S30 Pro"
              and _o1["reasons"]["Tadpoles Nebula (IC 410)|Seestar S30 Pro"] == "ready to process from " + _hn_date("Fri 6 Nov", 2026) + " unless you add frames"
              and _o1["reasons"]["Betelgeuse|Seestar S50"] == "sample · 6 min on the S50"
              and _h_notes[0] == "ready since Fri 16 Oct · 29.4 h on the S50" and "ready since Fri 16 Oct · 12.5 h on the FRA400" in _h_notes
              and "last night 22 Oct 2026 · ready from 6 Nov 2026" in _h_notes,
              json.dumps([_o1.get("reasons"), _h_notes])[:900])
        check("HN (phase 1, §6.2) samples leave every count, total and queue: the rule's sample (status 'sample', 3 min) and Brett's "
              "quick look are in no Pipeline group and in no Ready/Finish/Capturing list, only in the Samples group (newest first); "
              "the counts the page adds up exclude them (2 · 3 · 1 · 1, samples 2) and the engine's stateCounts win when the record "
              "carries them; the Targets default leaves a sample-only target out; the panel shows 'Samples · 2' as the last, closed "
              "section, 'To process · 3', and the tail says '2 samples set aside'",
              lambda: _o1["samples"] == ["NGC 6229", "Betelgeuse"] and not any(x[1] in ("NGC 6229", "Betelgeuse") for x in _p_order)
              and _o1["totals"]["counts"] == {"capturing": 2, "ready_to_process": 3, "in_progress": 1, "done": 1, "sample": 2}
              and _o1["totals"]["fromEngine"] is False and _o1["totals"]["samples"]["n"] == 2 and _o1["samplesLine"] == "2 samples set aside"
              and _o2["totals"]["counts"]["done"] == 7 and _o2["totals"]["hours"]["done"] == 30.0 and _o2["totals"]["fromEngine"] is True
              and _o1["sampleOnly"] == ["NGC 6229", "Betelgeuse"] and "NGC 6229" not in _o1["targetsDefault"]
              and _h_secs == ["To process · 3", "In progress · 1", "Still capturing · 2", "Done · 1", "Samples · 2"]
              and '<details class="ad-sec ad-samples" id="adsec-sample"><summary class="eyebrow">Samples · 2' in _h1
              and _h_names[7:] == ["NGC 6229", "Betelgeuse"] and "2 still capturing" in _h1 and "1 done, 2 samples set aside." in _h1
              and "Under 20 minutes of integration" in _h1
              and '"Samples ("' in body and "details.samples-grp" in body and "function samplesGroup(" in body
              and "Quick looks, kept out of the queue" not in body,
              json.dumps([_o1.get("samples"), _o1.get("totals"), _o2.get("totals"), _h_secs, _h_names])[:900])
        check("HN (phase 1) Data checks: the rule line comes from the record's rules ('Ready: nothing new for 10 days, or closed by "
              "you. Samples under 20 minutes are set aside.'), QUIET follows it, the unmatched finals (file, folder, why) and the "
              "either-Askar finals (file, target, scopes) come through, the kept-states notice names the date, and the page carries "
              "the headings and the 'no action yet' note",
              lambda: _o1["rule"] == "Ready: nothing new for 10 days, or closed by you. Samples under 20 minutes are set aside."
              and _o1["quiet"] == 10
              and _o1["fc"]["unmatched"] == [{"file": "Soul Nebula HOO.jpg", "folder": "ZWO Askar Scopes", "why": "no target named Soul in the importer's list"}]
              and _o1["fc"]["ambiguous"] == [{"file": "Elephant Trunk.tif", "target": "Elephant's Trunk (IC 1396)", "scopes": ["Askar FRA400", "Askar 107PHQ"]}]
              and _o1["kept"].startswith("states kept from 2026-10-21T03:38:00+00:00: Final Astro Images could not be read")
              and _o1["kept"].endswith("Nothing slipped back; the next rebuild that can read them moves on.")
              and ("kept the state they had on " + _hn_date("Wed 21 Oct", 2026)) in _hn_run(_hn_obs(_HN, statesKeptFrom="2026-10-21T03:38:00+00:00"))["kept"]
              and "Finished pictures that match nothing" in body and "Pictures that could be either Askar" in body
              and "No action yet: the scope can be set later" in body and "States kept from the last build" in body
              and "/^finals[-_](unmatched|ambiguous)$/" in body and 'finals_unmatched:"Finished pictures that match nothing"' in body and "function finalsChecks()" in body and "function ruleLine" in body.replace("const ruleLine=", "function ruleLine"),
              json.dumps([_o1.get("rule"), _o1.get("quiet"), _o1.get("fc"), _o1.get("kept")])[:900])
        check("HN (phase 1, §6.1) Done with nights newer than the final stays Done with 'new frames since {finalDate}' in the §9.1 "
              "date format, on the page and on the panel row; nothing else gets the note",
              lambda: _o1["notes"] == {"Beehive Cluster (M 44)": "new frames since " + _hn_date("Fri 16 Oct", 2026)}
              and _o1["reasons"]["Beehive Cluster (M 44)|Askar FRA400"] == "finished · final of Fri 16 Oct"
              and _p_order[-1][0] == "done"
              and any(n_.startswith("finished · final of Fri 16 Oct") and n_.endswith("· new frames since 16 Oct 2026") for n_ in _h_notes)
              and "function newFramesNote" in body.replace("const newFramesNote=", "function newFramesNote"),
              json.dumps([_o1.get("notes"), _h_notes])[:600])
        check("HN (phase 1, §9.1) one format for durations and dates: minutes under an hour ('45 min', '3 min'), one decimal from an "
              "hour ('1.0 h', '3.2 h'), a total keeps its minute parts, 'Fri 16 Oct' with the year only when it isn't this year; the "
              "panel's fmtHours agrees ('45 min' for 2700 s, '29.4 h')",
              lambda: _o1["fmt"] == ["45 min", "3 min", "1.0 h", "3.2 h", "0.0 h", _hn_date("Fri 16 Oct", 2026), "Wed 3 Dec 2025", 2, "min"]
              and re.findall(r'class="big">(.*?)<', _h1)[:3] == ["29.4 h", "12.5 h", "4.0 h"] and '<div class="big">45 min</div>' in _h1
              and '<div class="big">3 min</div>' in _h1 and "fmtDate(" in body and "const MIN_H=1;" in body,
              json.dumps([_o1.get("fmt"), re.findall(r'class="big">(.*?)<', _h1)])[:600])
        # an OLD record (1.7.6, none of the phase 1 fields) still renders: no script error, the defaults, nothing set aside
        _old_rows = [dict([(k, v) for k, v in r.items() if k not in ("readySince", "reason", "finalDate", "newFramesSinceFinal", "old")] + list(r.get("old", {}).items())) for r in _HN]
        _o3 = _hn_run(_hn_obs(_old_rows))
        _h3 = _hn_panel(_hn_pj(_old_rows))
        check("HN (phase 1) an OLD record (1.7.6 shape, none of the new fields) still renders with no script error: the lists keep "
              "the one order from lastNight and hours alone, the rule line falls back to 14 days / 30 minutes, the quick look is the only sample, no "
              "finals checks, no kept-states notice, no 'undefined'; the panel renders it too",
              lambda: "error" not in _o3 and _o3["order"][0] == ["ready_to_process", "Black Eye Galaxy (M 64)", "Seestar S50"]
              and [x[1] for x in _o3["order"]] == ["Black Eye Galaxy (M 64)", "Wizard Nebula (NGC 7380)", "Great Globular (M 13)", "Helix Nebula (NGC 7293)",
                                                   "Tadpoles Nebula (IC 410)", "NGC 6229", "Wizard Nebula (NGC 7380)", "Beehive Cluster (M 44)"]
              and _o3["reasons"]["Betelgeuse|Seestar S50"] == "nothing new for 52 nights" and _o3["reasons"]["Wizard Nebula (NGC 7380)|Askar FRA400"] == "nothing new for 22 nights"
              and _o3["samples"] == ["Betelgeuse"] and _o3["rule"] == "Ready: nothing new for 14 days, or closed by you. Samples under 30 minutes are set aside."
              and _o3["kept"] == "" and _o3["fc"] == {"unmatched": [], "ambiguous": [], "keptFrom": None} and _o3["notes"] == {}
              and _o3["totals"]["fromEngine"] is False and _o3["totals"]["counts"]["sample"] == 1
              and "undefined" not in json.dumps(_o3) and not _h3.startswith("ERROR") and "undefined" not in _h3
              and "Samples · 1" in _h3 and "To process · 3" in _h3 and "1 sample set aside." in _h3,
              json.dumps(_o3)[:700] + _h3[:200])
    else:
        skip("HN (phase 1) the page's pure layer and the panel's projectsHtml in node (needs node and the marked regions)")
    # ── P2 panel ── (phase 2 "scope first", docs/ux-observatory-25oct/PHASE2-CONTRACT.md, the panel's items):
    # `status` and `space` beside pendingImport in the served record, Dashboard → Ledger, the Observatory
    # in its own tab, pendingImport.scope from the dest plan. Inputs are set by hand and put back after.
    _p2_scan_path = os.path.join(envn.state, "last-scan.json")
    _p2_scan_before = open(_p2_scan_path, encoding="utf-8").read() if os.path.isfile(_p2_scan_path) else None
    import inspect as _p2_inspect
    _p2_pan = globals().get("panel")                 # the U10 in-process panel module, for the pure pieces
    _p2_takes_scope = _p2_pan is not None and "scope" in _p2_inspect.signature(_p2_pan.eng.save_scan_summary).parameters
    with open(_p2_scan_path, "w", encoding="utf-8") as f:
        json.dump({"schema": "scan-summary/1", "files": 7, "targets": 1, "camera": "ASIAir", "failedEject": False,
                   "seenAt": "2026-10-28T20:15:00+00:00", "machine": "PC", "targetNames": ["Wizard Nebula (NGC 7380)"],
                   "scope": "Askar FRA400"}, f)
    _p2_t0 = time.time()                             # the Ledger worker has built once (space comes from its build)
    while time.time() - _p2_t0 < 30 and not api("/api/state", url=URLN).get("dashboardAt"):
        time.sleep(0.3)
    def _p2_get(path, headers=None):
        """A GET as a browser would send it; (status, body)."""
        req = urllib.request.Request(URLN + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
    _p2_rec = json.loads(_p2_get("/observatory?json=1&t=p2a")[1])
    _p2s = _p2_rec.get("status") if isinstance(_p2_rec.get("status"), dict) else {}
    check("P2 panel: the served record carries `status` beside pendingImport in the contract's shape: checked true "
          "with onlyHere from the cached status line (SafeStatus, no child process per request), this computer's "
          "label, the last scan's files / camera / seenAt, the record's age in hours (just built: under 24) and "
          "publishedFrom null for its own record; no reason while checked",
          lambda: set(_p2s) == {"checked", "onlyHere", "machine", "pendingFiles", "pendingCamera", "pendingSeenAt",
                                "servedAgeHours", "publishedFrom"}
          and _p2s["checked"] is True and _p2s["onlyHere"] == 0 and _p2s["machine"] in ("Mac", "PC")
          and _p2s["pendingFiles"] == 7 and _p2s["pendingCamera"] == "ASIAir"
          and _p2s["pendingSeenAt"] == "2026-10-28T20:15:00+00:00"
          and isinstance(_p2s["servedAgeHours"], (int, float)) and 0 <= _p2s["servedAgeHours"] < 24
          and _p2s["publishedFrom"] is None and (_p2_rec.get("pendingImport") or {}).get("files") == 7,
          json.dumps(_p2s))
    _p2sp = _p2_rec.get("space")
    check("P2 panel: `space` is this computer's Space figures (the engine's mac_space, as the Ledger's build worked "
          "them out: machine, totals safe / waiting / onlyHere / changed / yours, folders, unknown null), read back "
          "from the Ledger worker's build, never worked out per request",
          lambda: "space" in _p2_rec and isinstance(_p2sp, dict) and _p2sp["machine"] in ("Mac", "PC")
          and set(_p2sp["totals"]) == {"safe", "waiting", "onlyHere", "changed", "yours"}
          and all(set(v) == {"files", "bytes"} for v in _p2sp["totals"].values())
          and isinstance(_p2sp["folders"], list) and _p2sp["unknown"] is None,
          json.dumps(_p2sp)[:400])
    # the amber inputs the panel can't see here: an old record (the file's stamp moved 30 h back, put back after)
    _p2_obs_path = os.path.join(envn.state, "observatory.json")
    with open(_p2_obs_path, encoding="utf-8") as f:
        _p2_obs_text = f.read()
    _p2_old = json.loads(_p2_obs_text)
    _p2_old["generatedAtIso"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 30 * 3600))
    with open(_p2_obs_path, "w", encoding="utf-8") as f:
        json.dump(_p2_old, f)
    _p2_aged = (json.loads(_p2_get("/observatory?json=1&t=p2b")[1]).get("status") or {}).get("servedAgeHours")
    with open(_p2_obs_path, "w", encoding="utf-8") as f:
        f.write(_p2_obs_text)
    check("P2 panel: servedAgeHours is the age of the record being served, from its generatedAtIso (a record "
          "stamped 30 h ago serves as 30 h old: over the page's 24 h amber line)",
          lambda: isinstance(_p2_aged, (int, float)) and 29.9 <= _p2_aged <= 30.2, json.dumps(_p2_aged))
    if _p2_pan is not None and hasattr(_p2_pan, "observatory_status"):
        _p2a = _p2_pan.observatory_status({"generatedAtIso": "2026-10-01T00:00:00+00:00",
                                           "servedFrom": {"machine": "PC", "ageHours": 3.0}}, None, None)
        _p2b = _p2_pan.observatory_status({}, {"files": 0, "camera": None, "seenAt": None},
                                          _p2_pan.eng.status_unknown("the ledger can't be read"))
        _p2c = _p2_pan.observatory_status({}, {"files": 12, "camera": "Seestar", "seenAt": "2026-10-20T21:00:00+00:00"},
                                          {"safe": False, "onlyHere": 41, "text": "41 frames only on the Mac", "machine": "Mac"})
        check("P2 panel: the status derivation (observatory_status) — no status line yet: checked false, reason "
              "'still working it out', onlyHere null, publishedFrom names the other side when its published copy is "
              "served, no scan: pendingFiles 0 and pendingSeenAt null; 'Status unknown: …': checked false with the "
              "engine's reason; a line: onlyHere as counted, the scan's figures, no reason key",
              lambda: _p2a["checked"] is False and _p2a["reason"] == "still working it out" and _p2a["onlyHere"] is None
              and _p2a["publishedFrom"] == "PC" and _p2a["servedAgeHours"] > 24 and _p2a["pendingFiles"] == 0
              and _p2a["pendingSeenAt"] is None and _p2a["pendingCamera"] is None
              and _p2b["checked"] is False and _p2b["reason"] == "the ledger can't be read" and _p2b["onlyHere"] is None
              and _p2c["checked"] is True and _p2c["onlyHere"] == 41 and "reason" not in _p2c and _p2c["machine"] == "Mac"
              and _p2c["pendingFiles"] == 12 and _p2c["pendingCamera"] == "Seestar" and _p2c["servedAgeHours"] is None
              and _p2c["publishedFrom"] is None,
              json.dumps([_p2a, _p2b, _p2c]))
        _gd_line = {"safe": False, "onlyHere": 652, "machine": "Mac", "alarm": "Check the archive: its records folder (_verify) has lost history",
                    "text": "Check the archive: its records folder (_verify) has lost history · 652 frames only on the Mac"}
        _gd_a = _p2_pan.observatory_status({}, None, _gd_line)
        check("GD panel (1.10.1): a status line carrying an alarm passes it to the page's `status` (alarm), with the count "
              "and checked as before; a line without one adds no alarm key",
              lambda: _gd_a.get("alarm") == _gd_line["alarm"] and _gd_a["checked"] is True and _gd_a["onlyHere"] == 652
              and "alarm" not in _p2c and "alarm" not in _p2a, json.dumps([_gd_a, _p2c]))
        _gd_nf = _p2_pan.observatory_status({}, None, {"safe": True, "onlyHere": 0, "machine": "Mac", "notFound": 421,
                                                       "notFoundSent": 45,
                                                       "text": "Everything on the Mac is safe · 421 frames not on the Mac and not yet verified on the archive"})
        check("GD panel (1.10.2): the status line's notFound count reaches the page's `status` (no such key when the line has none), "
              "and the panel page explains it in a tooltip of its own",
              lambda: _gd_nf["notFound"] == 421 and _gd_nf.get("notFoundSent") == 45 and _gd_nf["onlyHere"] == 0 and _gd_nf["checked"] is True
              and "notFound" not in _p2c and "notFound" not in _p2a
              and "sum.onlyHere?STATUS_TIP:(sum.notFound?notFoundTip(sum):\"\")" in open(os.path.join(BUILD, "astro-app.py"), encoding="utf-8").read(),
              json.dumps([_gd_nf, _p2c]))
    else:
        skip("P2 panel: the status derivation in-process (the U10 panel module isn't loaded)")
        skip("GD panel (1.10.2): notFound in the page's status (the U10 panel module isn't loaded)")
        skip("GD panel (1.10.1): the alarm in the page's status (the U10 panel module isn't loaded)")
    _p2_page = _p2_get("/")[1]
    _p2_lcode, _p2_led = _p2_get("/dashboard?t=p2c")
    check("P2 panel: the Dashboard tab is Ledger (same data-tab and /dashboard route, so the frame and bookmarks keep "
          "working; the tooltip names the ledger); the page served there keeps the verdicts, events and Recent "
          "activity and loses 'Space on this computer' and 'Camera storage' (hidden at serve time, so the page's own "
          "script still runs: Space reaches the Observatory as `space`, the header pill has storage); titled Ledger",
          lambda: ">Ledger</button>" in _p2_page and ">Dashboard</button>" not in _p2_page
          and 'data-tab="dash" title="This computer\'s ledger' in _p2_page
          and _p2_lcode == 200 and "#spaceCard,#storageCard{display:none!important}" in _p2_led
          and "<title>BrettjoAstro FITS Importer — Ledger</title>" in _p2_led and "— Status</title>" not in _p2_led
          and 'id="events"' in _p2_led and "Recent activity" in _p2_led and "M 31" in _p2_led
          and 'id="spaceCard"' in _p2_led and "__DATA__" not in _p2_led,
          _p2_page[:120] + " | " + _p2_led[:300])
    _p2_nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    _p2_fetch = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
    _p2_c1, _p2_b1 = _p2_get("/observatory?t=p2d", _p2_nav)
    _p2_codes = [_p2_get("/observatory?t=p2e")[0],                                               # typed, no Fetch Metadata
                 _p2_get("/observatory?t=p2f", {"Sec-Fetch-Site": "none", "Sec-Fetch-Dest": "document"})[0],   # bookmark / typed
                 _p2_get("/observatory?t=p2g", {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "iframe"})[0],  # the panel's frame
                 _p2_get("/observatory?json=1&t=p2h", _p2_nav)[0],                               # the dataset, cross-site: refused
                 _p2_get("/observatory?json=1&t=p2i", {"Sec-Fetch-Site": "cross-site"})[0],
                 _p2_get("/observatory?t=p2j", _p2_fetch)[0],                                    # fetch() from another site: refused
                 _p2_get("/observatory?t=p2k", {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "iframe"})[0],  # framed by another site
                 _p2_get("/dashboard?t=p2l", _p2_nav)[0], _p2_get("/api/state", _p2_nav)[0],    # every other costly GET
                 _p2_get("/api/archive/index", _p2_nav)[0],
                 _p2_get("/observatory?t=p2m", {"Host": f"skylarkpc:{PORTN}"})[0]]              # the Host check, untouched
    check("P2 panel: GET /observatory opened in its own tab serves the full page — typed or bookmarked (no Fetch "
          "Metadata, or Sec-Fetch-Site none / same-origin) and a link clicked from another page (cross-site, "
          "Sec-Fetch-Dest: document) — while the dataset (?json=1), a cross-site fetch() or frame of the page, and "
          "every other costly GET stay refused (403); the Host check, the bind and the token are untouched",
          lambda: _p2_c1 == 200 and "Astro Archive Observatory" in _p2_b1 and "__DATASET__" not in _p2_b1
          and 'const TOKEN="' not in _p2_b1 and "__ASTRO_BOOT__" not in _p2_b1
          and _p2_codes == [200, 200, 200, 403, 403, 403, 403, 403, 403, 403, 403],
          json.dumps([_p2_c1, _p2_codes]))
    if _p2_pan is not None:
        _p2_plan = [{"device": "seestar", "target": "M 31", "scope": "Seestar S30 Pro"},
                    {"device": "asiair", "target": "NGC 7380", "scope": "Askar FRA400"},
                    {"device": "asiair", "target": "IC 410", "scope": "Askar 107PHQ"}]
        _p2_kw = _p2_pan.App._summary_extras({"destPlan": _p2_plan}) if hasattr(_p2_pan.App, "_summary_extras") else None
        check("P2 panel: pendingImport.scope — the dest plan's scope is the FIRST ASIAir entry's (a Seestar entry never "
              "counts; a plan with no ASIAir entry, an unknown scope or no plan gives null), passed to save_scan_summary "
              "as scope= only when this engine's signature takes it (an older engine gets nothing new)",
              lambda: _p2_pan.App._plan_scope(_p2_plan) == "Askar FRA400"
              and _p2_pan.App._plan_scope([{"device": "seestar", "target": "M 31", "scope": "Seestar S30 Pro"}]) is None
              and _p2_pan.App._plan_scope([{"device": "asiair", "target": "X", "scope": None}]) is None
              and _p2_pan.App._plan_scope(None) is None and _p2_pan.App._summary_extras(None) == ({"scope": None} if _p2_takes_scope else {})
              and _p2_kw == ({"scope": "Askar FRA400"} if _p2_takes_scope else {}),
              json.dumps([_p2_kw, _p2_takes_scope]))
    else:
        skip("P2 panel: the dest plan's scope in-process (the U10 panel module isn't loaded)")
    if _p2_pan is not None and _p2_takes_scope:
        # the round trip, in the runner's own state folder (test mode confines the engine to its root): the
        # panel's keyword reaches last-scan.json and read_scan_summary gives it back; the served record carries it
        os.makedirs(_p2_pan.eng.STATE_DIR, exist_ok=True)
        _p2_pan.eng.save_scan_summary(5, 2, camera="ASIAir", **_p2_pan.App._summary_extras({"destPlan": _p2_plan}))
        _p2_rt = _p2_pan.eng.read_scan_summary() or {}
        _p2_pan.eng.save_scan_summary(5, 2, camera="Seestar", **_p2_pan.App._summary_extras({"destPlan": _p2_plan[:1]}))
        _p2_rt2 = _p2_pan.eng.read_scan_summary() or {}
        check("P2 panel: the scope reaches last-scan.json through save_scan_summary(scope=) and comes back from "
              "read_scan_summary ('Askar FRA400'; null for a Seestar-only plan), and the panel serves it as "
              "pendingImport.scope in the record",
              lambda: _p2_rt.get("scope") == "Askar FRA400" and _p2_rt.get("files") == 5
              and "scope" in _p2_rt2 and _p2_rt2["scope"] is None
              and (_p2_rec.get("pendingImport") or {}).get("scope") == "Askar FRA400",
              json.dumps([_p2_rt, _p2_rt2, _p2_rec.get("pendingImport")])[:500])
    else:
        skip("P2 panel: the scope's round trip through last-scan.json (this engine's save_scan_summary doesn't take scope= yet)")
    if _p2_scan_before is None:
        os.remove(_p2_scan_path)
    else:
        with open(_p2_scan_path, "w", encoding="utf-8") as f:
            f.write(_p2_scan_before)
    # ── P2 page ── (phase 2 "scope first", Observatory_UX_Plan §7, PHASE2-CONTRACT.md: the page's side).
    # The served page's phase 2 pure layer (unitsOf / cardModel, statusLine, nextActionTxt, exploreItems,
    # findMatches, unitRows, projectModel, the lines under the cards) is cut out of `body` like the HN checks
    # do and run in node on a fixture that carries the new fields (units[], status, thisMonth, recordsUpTo,
    # nextAction) and on the same rows in the 1.8.0 and 1.7.6 shapes; the DOM side is checked by its markers.
    _P2_SCOPES = [{"camera": "Askar FRA400", "id": "FRA400", "colour": "#D55E00", "kind": "askar", "order": 1, "hours": 15.7, "frames": 1100, "nights": 7, "first": "2025-01-10", "last": "2026-10-19"},
                  {"camera": "Askar 107PHQ", "id": "107PHQ", "colour": "#009E73", "kind": "askar", "order": 2, "hours": 6.0, "frames": 500, "nights": 3, "first": "2025-03-02", "last": "2026-10-18"},
                  {"camera": "Seestar S30 Pro", "id": "S30P", "colour": "#E69F00", "kind": "seestar", "order": 3, "hours": 6.3, "frames": 1570, "nights": 6, "first": "2025-06-01", "last": "2026-10-22"},
                  {"camera": "Seestar S50", "id": "S50", "colour": "#1A1A1A", "kind": "seestar", "order": 4, "hours": 29.5, "frames": 3036, "nights": 10, "first": "2024-11-11", "last": "2026-10-01"},
                  {"camera": "Seestar S30", "id": "S30", "colour": "#0072B2", "kind": "seestar", "order": 5, "hours": 40.0, "frames": 9000, "nights": 30, "first": "2024-09-01", "last": "2025-08-30"}]
    _P2_SESS = [("2026-10-01", "Wizard Nebula (NGC 7380)", "Askar FRA400", 900, 12.5, {"L-eXtreme": 900}, {"300": 900}),
                ("2026-10-20", "Wizard Nebula (NGC 7380)", "Seestar S30 Pro", 600, 0.75, {"LP": 600}, {"10": 600}),
                ("2026-10-01", "Black Eye Galaxy (M 64)", "Seestar S50", 3000, 29.4, {"IRCUT": 3000}, {"10": 3000}),
                ("2026-10-01", "Great Globular (M 13)", "Seestar S30 Pro", 400, 4.0, {"IRCUT": 400}, {"10": 400}),
                ("2026-10-18", "Helix Nebula (NGC 7293)", "Askar 107PHQ", 500, 6.0, {"UV/IR": 500}, {"120": 500}),
                ("2026-10-19", "Beehive Cluster (M 44)", "Askar FRA400", 200, 3.2, {"UV/IR": 200}, {"60": 200}),
                ("2026-10-21", "NGC 6229", "Seestar S30 Pro", 30, 0.05, {"IRCUT": 30}, {"10": 30}),
                ("2026-09-01", "Betelgeuse", "Seestar S50", 36, 0.1, {"IRCUT": 36}, {"10": 36}),
                ("2026-10-22", "Tadpoles Nebula (IC 410)", "Seestar S30 Pro", 540, 1.5, {"LP": 540}, {"10": 540})]
    _p2_sess = lambda: [{"night": n, "target": t, "camera": c, "frames": f, "hours": h, "filters": fl, "exps": ex} for n, t, c, f, h, fl, ex in _P2_SESS]
    _p2_sum = lambda tid, target, cam, state, h, f, n, last, **kw: dict({"tid": tid, "target": target, "codes": [], "camera": cam, "scopeId": cam.split()[-1], "state": state, "hours": h, "frames": f, "nights": n, "firstNight": last, "lastNight": last, "readySince": None, "reason": "", "nextAction": "", "calMissing": False, "mosaic": False}, **kw)
    _P2_UNITS = [   # the engine's units[] (contract): the ZWO unit says "last on the 107PHQ" and the S50 rests, whatever the sessions say
        {"id": "ZWO", "label": "ZWO", "name": "ZWO ASI585MC Air", "kind": "askar", "scopeIds": ["FRA400", "107PHQ"], "scopes": ["Askar FRA400", "Askar 107PHQ"], "colour": "#009E73", "short": "ZWO",
         "onScope": "Askar 107PHQ", "onScopeId": "107PHQ", "onScopeCurrent": False, "active": True, "lastOut": "2026-10-19",
         "current": [_p2_sum("hel", "Helix Nebula (NGC 7293)", "Askar 107PHQ", "in_progress", 6.0, 500, 3, "2026-10-18", nextAction="In progress · master in the folder")],
         "moreReady": 2, "moreReadyHours": 15.7, "strip": [{"night": "2026-10-18", "hours": 6.0}, {"night": "2026-10-19", "hours": 3.2}],
         "latestDone": {"tid": "bee", "target": "Beehive Cluster (M 44)", "camera": "Askar FRA400", "finalDate": "2026-10-16"}},
        {"id": "S30P", "label": "S30 Pro", "name": "Seestar S30 Pro", "kind": "seestar", "scopeIds": ["S30P"], "scopes": ["Seestar S30 Pro"], "colour": "#E69F00", "short": "S30P",
         "onScope": "Seestar S30 Pro", "onScopeId": "S30P", "onScopeCurrent": True, "active": True, "lastOut": "2026-10-22",
         "current": [_p2_sum("tad", "Tadpoles Nebula (IC 410)", "Seestar S30 Pro", "capturing", 1.5, 540, 1, "2026-10-22", nextAction="Darks or flats missing: no flats filed with these lights", calMissing=True)],
         "moreReady": 1, "moreReadyHours": 4.0, "strip": [{"night": "2026-10-22", "hours": 1.5}], "latestDone": None},
        {"id": "S50", "label": "S50", "name": "Seestar S50", "kind": "seestar", "scopeIds": ["S50"], "scopes": ["Seestar S50"], "colour": "#1A1A1A", "short": "S50",
         "onScope": "Seestar S50", "onScopeId": "S50", "onScopeCurrent": False, "active": False, "lastOut": "2026-10-01", "current": [], "moreReady": 1, "moreReadyHours": 29.4, "strip": [], "latestDone": None}]
    def _p2_obs(rows, **top):
        """the record for the rows with scopes, their order and one session per row (the derived path); `top` adds the engine's / panel's phase 2 fields"""
        return _hn_obs(rows, scopes=json.loads(json.dumps(_P2_SCOPES)), scopeOrder=["FRA400", "107PHQ", "S30P", "S50", "S30"], sessions=_p2_sess(), **top)
    _P2_PATS = _HN_PAGE_PATS[:3] + (r"/\* ---------- scopes: colour and order from the engine only ---------- \*/\n.*?\nconst CAMSHORT=[^\n]*\n",) + _HN_PAGE_PATS[3:] + (
        r"const WINDOW=\(\)=>RULES\(\)\.activeWindowNights;.*?/\* ==== end of the phase 2 pure layer ==== \*/",
        r"function splitName\(n\)\{[^\n]*\n", r"const commonName=[^\n]*\n",
        r"function filtLabel\(f\)[^\n]*\nfunction filtersTxt\(filters\)[^\n]*\nfunction subsTxt\(exps\)[^\n]*\n")
    _P2_HARNESS = r"""
let WARN_N=2; const out={};
out.units=unitsOf().map(u=>[u.id,u.cams,u.onScope,u.onScopeCurrent,u.active,u.fromEngine]);
out.cards=landingCards().map(c=>({id:c.id,label:c.label,title:c.title,onTxt:c.onTxt,active:c.active,current:c.current.map(p=>[p.target,p.camera,p.hoursTxt,p.nightsTxt,p.scope]),next:c.next,nextCal:c.nextCal,more:c.more,done:c.done,empty:c.empty,strip:c.strip.length,lastOut:c.lastOut,colour:c.colour}));
out.status=statusLine(); out.explore=exploreItems().map(i=>[i.id,i.label,i.holds,i.count||0]);
out.find=findMatches("7380").map(h=>[h.name,h.anchor,h.cams]); out.findNone=findMatches("zzz").length;
const wiz=TG.find(t=>t.name.startsWith("Wizard")); const pm=wiz?projectModel(wiz,"Askar FRA400"):null;
out.proj=pm&&{target:pm.target,camera:pm.camera,unit:pm.unit&&pm.unit.id,state:pm.state,stateWord:pm.stateWord,reason:pm.reason,next:pm.next,hoursTxt:pm.hoursTxt,nights:pm.nights,first:pm.first,last:pm.last,filters:pm.filters,perNight:pm.perNight.length,others:pm.others.map(o=>[o.camera,o.hours,o.nights]),chips:pm.chips};
out.also=wiz?alsoOnDisk(wiz,["Askar FRA400","Askar 107PHQ"]):""; out.anchor=wiz?anchorScope(wiz):null;
const zwo=unitsOf().find(u=>u.id==="ZWO"); out.rows=zwo?Object.fromEntries(Object.entries(unitRows(zwo,{})).map(([k,v])=>[k,Array.isArray(v)?v.map(p=>p.target+"|"+p.camera):v])):null;
out.rowsFiltered=zwo?unitRows(zwo,{states:["done"]}).total:null;
out.month=thisMonthLine(); out.ready=readyLine(); out.recent=recentNights(3).map(r=>r.text);
out.next=Object.fromEntries(PROGS.map(p=>[p.target+"|"+p.camera,nextActionTxt(p)]));
process.stdout.write(JSON.stringify(out));
"""
    _p2_pieces = [re.search(p_, body, re.S) for p_ in _P2_PATS]
    check("P2 page: the served page carries the phase 2 layers and controls: the landing (RENDER.overview with unit cards), "
          "the unit layer (openUnit, RENDER.unit) and the project layer (openProjectLayer, RENDER.project) with a way back, "
          "Explore / Find / Filter in the bar, the status line in the header, the build time and the server pill in the footer, "
          "container queries at 600 and 840 px, the reduced-motion rule, the layer slide, the pure layer's markers, orderDatasets "
          "still the one order, the Nights heatmap shared with the unit layer, and every §10 string of SPEC-2",
          lambda: all(_p2_pieces)
          and "function openUnit(" in body and "function openProjectLayer(" in body and "function backFrom(" in body
          and "RENDER.overview=function" in body and "RENDER.unit=function" in body and "RENDER.project=function" in body
          and "RENDER.ready=function" in body and "RENDER.archive=function" in body and "RENDER.scopes=function" in body
          and "function unitsOf()" in body and "function cardModel(" in body and "function statusLine()" in body and "function nextActionTxt(" in body
          and "function exploreItems()" in body and "function findMatches(" in body and "function unitRows(" in body and "function projectModel(" in body
          and 'id="status"' in body and 'id="exploreBtn"' in body and 'id="exploreMenu"' in body and 'id="find"' in body and 'id="filterBtn"' in body and 'id="filterPop"' in body
          and re.search(r'<footer class="foot"><div class="wrap"><div class="fresh" id="fresh"></div>', body) and 'lv.id="live"' in body
          and "@container cards (min-width:600px)" in body and "@container cards (min-width:840px)" in body and "container-type:inline-size" in body
          and "@media (prefers-reduced-motion: reduce)" in body and "section.view.entering.fwd" in body and "section.view.entering.back" in body and "if(reduced()) instant=true;" in body
          and body.count("orderDatasets(") >= 10 and "function heatmapInto(" in body and "heatmapInto(hb,new Set(u.cams)" in body
          and "units:[],thisMonth:null,recordsUpTo:null,status:null,space:null" in body and 'kind:"archive-show",rel:pm.rel' in body
          and "function openScope(cam)" in body and "function scopePanelFor(cam" in body and body.count("openScope(") >= 4
          and "function openNight(cam,night,target,host" in body and "function nightPanelFor(cam,night,target)" in body
          and '["90","90 nights",90],["365","a year",365],["all","everything",' in body and "what it has been doing" in body and "Timeline of its projects" in body
          and "function normalise(d)" in body and "reconciliation:[],warnings:[]" in body and "What each scope captured" in body and "Needs your attention" in body
          and "Astro Archive Observatory" in body and body.count('<script id="dataset" type="application/json">') == 1 and "__DATASET__" not in body
          and 'kind:"observatory-ready"' in body and "Nothing captured in " in body and "The importer isn't answering. Showing the build from " in body
          and "Couldn't check data safety: " in body and "Everything's safe" in body and "records up to " in body and "more ready to process" in body,
          str([bool(m_) for m_ in _p2_pieces]))
    if _node and all(_p2_pieces):
        _p2_js = ("let D=JSON.parse(require('fs').readFileSync(0,'utf8'));\n" + _p2_pieces[0].group(0) + _p2_pieces[1].group(0) + "D=normalise(D);\n"
                  + "\n".join(m_.group(0) for m_ in _p2_pieces[2:]) + _P2_HARNESS)

        def _p2_run(record):
            r_ = node_script(_node, _p2_js, input=json.dumps(record), timeout=30)
            if r_.returncode != 0:
                return {"error": r_.stderr[-500:]}
            try:
                return json.loads(r_.stdout)
            except ValueError as e_:
                return {"error": str(e_) + r_.stdout[-200:]}
        _d1 = _p2_run(_p2_obs(_HN))                                                   # a 1.8.0 panel: no units[], no status
        _d2 = _p2_run(_p2_obs(_HN, units=_P2_UNITS, recordsUpTo="2026-10-23", thisMonth={"month": "2026-10", "movedForward": 5, "finished": 2, "items": []},
                              status={"checked": True, "reason": "", "onlyHere": 0, "machine": "PC", "pendingFiles": 0, "pendingCamera": None, "pendingSeenAt": None, "servedAgeHours": 2.0, "publishedFrom": None}))
        _c1 = {c["id"]: c for c in _d1.get("cards", [])}
        check("P2 page: the landing worked out from scopes[] and sessions[] alone (no units[] in the record): one card per unit in the "
              "fixed order (the two Askars collapsed into the ZWO unit where the first Askar sits, then the Seestars), the ZWO card names "
              "its scope from the newest Askar session ('ZWO · on the FRA400'), each card carries its current project(s) newest first with "
              "hours and nights (the Askar per project on the ZWO card), one next action in words (calibration first), '{n} more ready "
              "to process', and the idle S30 is the Resting row with 'Nothing captured in 30 nights. Last out: Sat 30 Aug 2025'",
              lambda: "error" not in _d1 and [c["id"] for c in _d1["cards"]] == ["ZWO", "S30P", "S50", "S30"]
              and [c["active"] for c in _d1["cards"]] == [True, True, True, False] and all(not u[5] for u in _d1["units"])
              and _c1["ZWO"]["title"] == "ZWO · on the FRA400" and _c1["ZWO"]["onTxt"] == "on the FRA400" and _c1["ZWO"]["colour"] == "#D55E00"
              and [p[0] for p in _c1["ZWO"]["current"]] == ["Beehive Cluster (M 44)", "Helix Nebula (NGC 7293)"] and _c1["ZWO"]["current"][1][4] == "107PHQ" and _c1["ZWO"]["current"][0][2:4] == ["3.2 h", "2 nights"]
              and _c1["ZWO"]["more"] == "1 more ready to process · 12.5 h" and _c1["ZWO"]["strip"] == 3
              and [p[0] for p in _c1["S30P"]["current"]] == ["Tadpoles Nebula (IC 410)", "Wizard Nebula (NGC 7380)"] and _c1["S30P"]["current"][0][4] == ""
              and _c1["S30P"]["next"] == "Still capturing · ready from " + _hn_date("Fri 6 Nov", 2026) and _c1["S30P"]["more"] == "1 more ready to process · 4.0 h"
              and _c1["S50"]["current"][0][0] == "Black Eye Galaxy (M 64)" and _c1["S50"]["next"] == "Next step: collect the lights (9 nights, 3,000 frames)" and _c1["S50"]["more"] == ""
              and _c1["S30"]["current"] == [] and _c1["S30"]["empty"] == "Nothing captured in 30 nights. Last out: " + _hn_date("Sat 30 Aug", 2025)
              and _c1["S30"]["lastOut"] == "2025-08-30" and _c1["S30"]["title"] == "S30",
              json.dumps(_d1.get("error") or _d1.get("cards"))[:1200])
        _c2 = {c["id"]: c for c in _d2.get("cards", [])}
        check("P2 page: the engine's units[] win when the record carries them (they are the contract): the ZWO card says 'last on the "
              "107PHQ' with the engine's current project, '2 more ready to process · 15.7 h' and a calm Done note naming the object and "
              "its final's date; the S30 Pro's next action is the engine's calibration line first; the S50 rests on the engine's word; "
              "'This month' and 'records up to' come from the record",
              lambda: "error" not in _d2 and [c["id"] for c in _d2["cards"]] == ["ZWO", "S30P", "S50"] and all(u[5] for u in _d2["units"])
              and _c2["ZWO"]["title"] == "ZWO · last on the 107PHQ" and _c2["ZWO"]["colour"] == "#009E73"
              and [p[0] for p in _c2["ZWO"]["current"]] == ["Helix Nebula (NGC 7293)"] and _c2["ZWO"]["next"] == "In progress · master in the folder"
              and _c2["ZWO"]["more"] == "2 more ready to process · 15.7 h" and _c2["ZWO"]["done"] == "Done · Beehive Cluster · final of " + _hn_date("Fri 16 Oct", 2026)
              and _c2["S30P"]["next"] == "Darks or flats missing: no flats filed with these lights" and _c2["S30P"]["nextCal"] is True
              and _c2["S50"]["active"] is False and _c2["S50"]["empty"] == "Nothing captured in 30 nights. Last out: " + _hn_date("Thu 1 Oct", 2026) and _c2["S50"]["more"] == "1 more ready to process · 29.4 h"
              and _d2["month"]["text"] == "This month: 5 projects moved forward · 2 finished" and _d2["month"]["fromEngine"] is True
              and _d2["status"] == {"level": "quiet", "text": "Everything's safe", "more": "records up to " + _hn_date("Fri 23 Oct", 2026), "upTo": "2026-10-23", "facts": []},
              json.dumps(_d2.get("error") or [_d2.get("cards"), _d2.get("month"), _d2.get("status")])[:1200])
        _st = lambda **st: _p2_run(_p2_obs(_HN, status=dict({"checked": True, "reason": "", "onlyHere": 0, "machine": "PC", "pendingFiles": 0, "pendingCamera": None, "pendingSeenAt": None, "servedAgeHours": 2.0, "publishedFrom": None}, **st)))["status"]
        _s_quiet, _s_risk, _s_stale, _s_unch = (_st(), _st(onlyHere=1204, machine="Mac", pendingFiles=87, pendingCamera="ASIAir", pendingSeenAt="2026-10-18T08:50:00+00:00"),
                                                _st(servedAgeHours=41.0, publishedFrom="PC"), _st(checked=False, reason="the ledger is locked by an import"))
        check("P2 page: the status line's four variants from the panel's `status`: quiet 'Everything's safe · records up to Thu 22 Oct' "
              "(the newest night with frames when the record has no recordsUpTo); amber for frames only on this computer and files waiting "
              "on a camera with its last scan; amber for a served record over 24 h old; amber 'Couldn't check data safety: {reason}'; and "
              "a record from an older panel (no status) is amber too, saying the facts weren't checked, never 'safe'",
              lambda: _s_quiet == {"level": "quiet", "text": "Everything's safe", "more": "records up to " + _hn_date("Thu 22 Oct", 2026), "upTo": "2026-10-22", "facts": []}
              and _s_risk["level"] == "amber" and _s_risk["text"] == "1,204 frames only on the Mac"
              and _s_risk["more"] == "87 files waiting on the ASIAir, last scan " + _hn_date("Sun 18 Oct", 2026) + " · records up to " + _hn_date("Thu 22 Oct", 2026)
              and _s_stale["level"] == "amber" and _s_stale["text"] == "this record is 2 days old (the PC's copy)"
              and _s_unch["level"] == "amber" and _s_unch["text"] == "Couldn't check data safety: the ledger is locked by an import"
              and _d1["status"]["level"] == "amber" and _d1["status"]["text"] == "Couldn't check data safety: this record doesn't carry the safety facts",
              json.dumps([_s_quiet, _s_risk, _s_stale, _s_unch, _d1.get("status")])[:1200])
        _gd_alarm = "Check the archive: its records folder (_verify) has lost history"
        _s_al, _s_al2 = _st(alarm=_gd_alarm, onlyHere=652, machine="Mac"), _st(alarm=_gd_alarm, checked=False, reason="still working it out")
        check("GD page (1.10.1): a standing alarm in the panel's `status` leads the status line, amber, with the frames-only-here "
              "count after it; it leads too when the safety facts couldn't be checked; without one the line is as before",
              lambda: _s_al["level"] == "amber" and _s_al["text"] == _gd_alarm
              and _s_al["more"].startswith("652 frames only on the Mac · ")
              and _s_al2["level"] == "amber" and _s_al2["text"] == _gd_alarm
              and "Couldn't check data safety: still working it out" in _s_al2["more"]
              and _s_quiet["level"] == "quiet",
              json.dumps([_s_al, _s_al2])[:900])
        _s_nf, _s_nf2 = _st(notFound=421), _st(notFound=421, onlyHere=5, machine="Mac")
        check("GD page (1.10.2): frames in the ledger that are not on this computer or the archive are said apart: with "
              "nothing only here the line stays quiet ('Everything's safe') and names them beside the date; with frames "
              "only here it is amber for those, and the not-found count follows",
              lambda: _s_nf["level"] == "quiet" and _s_nf["text"] == "Everything's safe"
              and _s_nf["more"].startswith("421 not on this computer and not yet verified on the archive · records up to ")
              and _s_nf2["level"] == "amber" and _s_nf2["text"] == "5 frames only on the Mac"
              and "421 not on this computer and not yet verified on the archive" in _s_nf2["more"],
              json.dumps([_s_nf, _s_nf2])[:900])
        _ex = {x[1]: x for x in _d1.get("explore", [])}
        _holds = " ".join(x[2] for x in _d1.get("explore", []))
        check("P2 page: the Explore menu names every view of the before record (Ready to process = What to do next, Imaging nights = Nights, "
              "What each scope captured + What each scope shot + Projects that moved lately, Sky = Sky coverage, Footprints, Coverage, "
              "Equipment, Data checks with its count and Needs your attention, Archive = the header totals + Where the hours went, Pipeline, "
              "Targets = Projects); Find opens a project anchored to the scope with the most recent capture and says when nothing matches",
              lambda: [x[1] for x in _d1["explore"]] == ["Ready to process", "Imaging nights", "What each scope captured", "Sky", "Footprints", "Coverage", "Equipment", "Data checks", "Archive", "Pipeline", "Targets"]
              and all(s in _holds for s in ("What to do next", "Nights", "What each scope shot", "Projects that moved lately", "Sky coverage", "Needs your attention", "Where the hours went", "Projects", "the header totals"))
              and _ex["Data checks"][3] == 2 and _ex["Ready to process"][3] == 3
              and _d1["find"] == [["Wizard Nebula (NGC 7380)", "Seestar S30 Pro", ["Askar FRA400", "Seestar S30 Pro"]]] and _d1["findNone"] == 0 and _d1["anchor"] == "Seestar S30 Pro",
              json.dumps([_d1.get("explore"), _d1.get("find")])[:1200])
        check("P2 page: the layers' models: a unit's rows are grouped Ready / Finish it / Still capturing / Done, most recent capture first, "
              "without its current projects, and the Filter narrows them; a project on one scope carries its state and reason, the next step, "
              "hours, nights, first and last imaged, integration by filter, one row per night and the other scopes' data; 'Also on disk' names "
              "the other scopes' hours; the lines under the cards add up (Ready to process, Recent nights, This month)",
              lambda: _d1["rows"] == {"ready": ["Wizard Nebula (NGC 7380)|Askar FRA400"], "finish": [], "capturing": [], "done": [], "samples": [], "total": 1} and _d1["rowsFiltered"] == 0
              and _d1["proj"]["camera"] == "Askar FRA400" and _d1["proj"]["unit"] == "ZWO" and _d1["proj"]["stateWord"] == "Ready to process"
              and _d1["proj"]["reason"] == "ready since Fri 16 Oct · 12.5 h on the FRA400" and _d1["proj"]["next"] == "Next step: collect the lights (5 nights, 900 frames)"
              and _d1["proj"]["hoursTxt"] == "12.5 h" and _d1["proj"]["first"] == "2026-10-01" and _d1["proj"]["last"] == "2026-10-01"
              and _d1["proj"]["filters"] == [{"filter": "L-eXtreme", "hours": 12.5}] and _d1["proj"]["perNight"] == 1
              and _d1["proj"]["others"] == [["Seestar S30 Pro", 0.75, 2]] and _d1["proj"]["chips"] == ["Askar FRA400", "Seestar S30 Pro"]
              and _d1["also"] == "Also on disk: 45 min on the S30 Pro"
              and _d1["ready"]["text"] == "Ready to process: 3 datasets · 45.9 h" and _d1["month"]["text"] == "This month: 3 projects moved forward · 1 finished"
              and _d1["recent"][0] == _hn_date("Thu 22 Oct", 2026) + " · 1.5 h · S30 Pro: Tadpoles Nebula" and len(_d1["recent"]) == 3
              and _d1["next"]["Helix Nebula (NGC 7293)|Askar 107PHQ"] == "In progress · master in the folder" and _d1["next"]["Beehive Cluster (M 44)|Askar FRA400"] == "Done · final of " + _hn_date("Fri 16 Oct", 2026)
              and _d1["next"]["NGC 6229|Seestar S30 Pro"] == "Sample · 3 min",
              json.dumps([_d1.get("rows"), _d1.get("proj"), _d1.get("also"), _d1.get("ready"), _d1.get("month"), _d1.get("recent"), _d1.get("next")])[:1500])
        _d3 = _p2_run(_hn_obs(_old_rows))                      # 1.7.6 rows, no scopes, no sessions: nothing to derive from
        _d4 = _p2_run(_p2_obs(_old_rows))                      # 1.7.6 rows with scopes and sessions: everything derived
        check("P2 page: an OLD record renders with no script error and no 'undefined': with no scopes or sessions at all the landing is empty "
              "(no cards, the status line amber and honest); with scopes and sessions but none of the phase 1 or 2 fields the cards, the "
              "next actions (from readyOn or the last night plus the quiet period), the lines and the layers' models are worked out by the page",
              lambda: "error" not in _d3 and "error" not in _d4 and "undefined" not in json.dumps(_d3) and "undefined" not in json.dumps(_d4)
              and _d3["cards"] == [] and _d3["status"]["level"] == "amber"
              and [c["id"] for c in _d4["cards"]] == ["ZWO", "S30P", "S50", "S30"] and _d4["cards"][0]["title"] == "ZWO · on the FRA400"
              and _d4["next"]["Tadpoles Nebula (IC 410)|Seestar S30 Pro"] == "Still capturing · ready from " + _hn_date("Fri 6 Nov", 2026)
              and _d4["next"]["Wizard Nebula (NGC 7380)|Seestar S30 Pro"] == "Still capturing · ready from " + _hn_date("Wed 4 Nov", 2026)
              and _d4["next"]["Black Eye Galaxy (M 64)|Seestar S50"] == "Next step: collect the lights (9 nights, 3,000 frames)"
              and _d4["proj"]["reason"] == "nothing new for 22 nights" and _d4["month"]["text"] == "This month: 0 projects moved forward · 0 finished"
              and _d4["ready"]["n"] == 3,
              json.dumps([_d3.get("error"), _d4.get("error"), _d3.get("cards"), _d3.get("status"), [c["id"] for c in _d4.get("cards", [])], _d4.get("next")])[:1200])
    else:
        skip("P2 page: the phase 2 pure layer in node (needs node and the marked regions)")
    # ── P2 panel (1 Nov): a browser that drops the connection mid-reply ─────────
    # The Mac's panel printed two tracebacks on 1 Nov 2026 when Safari closed the
    # socket while the 390 KB Observatory page was on its way (BrokenPipeError,
    # then again from the error page). Loopback buffers here swallow a real
    # drop, so the handler's send is driven in-process with a socket file that
    # breaks: it must let the client go quietly and mark the connection closed.
    _bp_mod = globals().get("panel")
    if _bp_mod is None:
        skip("P2 panel: a client that drops the connection mid-reply is let go quietly (the in-process panel module is not loaded)")
    else:
        class _BrokenPipe:
            def write(self, b):
                raise BrokenPipeError(32, "Broken pipe")
            def flush(self):
                pass
        _bh = _bp_mod.Handler.__new__(_bp_mod.Handler)
        _bh.request_version = "HTTP/1.1"; _bh.command = "GET"; _bh.path = "/observatory"
        _bh.requestline = "GET /observatory HTTP/1.1"
        _bh.client_address = ("127.0.0.1", 1); _bh.close_connection = False
        _bh.wfile = _BrokenPipe(); _bh.headers = {}
        try:
            _bh._html("<p>page</p>", frame_self=True)
            _bh._json({"ok": True})
            _bp_ok, _bp_why = _bh.close_connection is True, "closed"
        except Exception as e_:
            _bp_ok, _bp_why = False, f"{type(e_).__name__}: {e_}"
        check("P2 panel: a client that closes the connection while a page or a JSON reply is being sent is let go "
              "quietly (BrokenPipeError / ConnectionResetError never reach the server's handler, which would print "
              "a traceback), and the handler marks the connection closed",
              _bp_ok, _bp_why)
    # ── SF (starfront) ── (phase 1, read only; docs/starfront/DESIGN.md "The page" and "The panel", 6 Nov 2026).
    # The page: the Starfront pure layer (SF, sfHoursLine, sfEtaTxt, sfNights, sfStorageModel, sfStatusLines, the tables,
    # sfUnit / sfUnitRows / sfLayerFor) sits inside the phase 2 pure region, so it is cut out of the served page with the
    # P2 pieces and run in node on a record carrying a `starfront` section (two projects: one ready with a flag, one
    # collecting with an ETA; storage, roof, tunnel, nightsLog, darklibrary) and the engine's S50P-STARFRONT unit, then on
    # the same rows without the section (an old record). The panel: its own env with a share folder in the root, a
    # hand-written starfront-last-scan.json and the two flags, /api/state.starfront, Scan now as a job that runs the
    # engine's --starfront-scan, then a rebuild so the served record carries the section and the card.
    _SF_CAM = "ZWO Seestar S50 Pro (Starfront)"
    _SF_PROJECTS = [
        {"name": "M 42", "tid": "M42", "target": "Orion Nebula (M 42)", "codes": ["M 42", "NGC 1976"], "mosaic": False, "hours": 20.3, "subs": 7308, "stacks": 2, "gb": 61.2,
         "targetHours": 20, "percent": 102, "eta": None, "status": "ready", "flags": ["mixed-settings"],
         "nights": [{"night": "2026-10-30", "hours": 6.1, "subs": 2196}, {"night": "2026-10-31", "hours": 7.0, "subs": 2520}, {"night": "2026-11-02", "hours": 7.2, "subs": 2592}],
         "byFilter": {"LP": 20.3}, "byGain": {"200": 14.3, "80": 6.0}, "firstNight": "2026-10-30", "lastNight": "2026-11-02", "notifiedReadyAt": "2026-11-03T13:02:00+00:00"},
        {"name": "M 45", "tid": "M45", "target": "Pleiades (M 45)", "codes": ["M 45"], "mosaic": False, "hours": 14.1, "subs": 5076, "stacks": 1, "gb": 42.5,
         "targetHours": 20, "percent": 61, "eta": {"nights": 3, "date": "2026-11-10"}, "status": "collecting", "flags": [],
         "nights": [{"night": "2026-11-03", "hours": 4.5, "subs": 1620}, {"night": "2026-11-04", "hours": 5.4, "subs": 1944}, {"night": "2026-11-05", "hours": 4.2, "subs": 1512}],
         "byFilter": {"LP": 14.1}, "byGain": {"200": 14.1}, "firstNight": "2026-11-03", "lastNight": "2026-11-05", "notifiedReadyAt": None}]
    _SF_SECTION = {"camera": _SF_CAM, "site": "Starfront", "timezone": "America/Chicago", "scannedAt": "2026-11-06T14:10:00+00:00", "scanAge": 2.0,
                   "tunnel": {"up": True, "lastOk": "2026-11-06T14:10:00+00:00", "mode": "on-demand", "hold": False}, "paused": False, "clock": "filename, unconfirmed",
                   "storage": {"usedGb": 118.4, "freeGb": 109.6, "totalGb": 228.0, "gbPerNight": 12.2, "fullInNights": 9, "pullNow": False},
                   "roof": {"state": "open", "since": "2026-11-06T01:30:00+00:00", "readAt": "2026-11-06T14:05:00+00:00"}, "projects": _SF_PROJECTS,
                   "nightsLog": [{"night": "2026-11-03", "darkHours": 9.6, "roofOpenHours": 8.1, "capturedHours": 4.5}, {"night": "2026-11-04", "darkHours": 9.6, "roofOpenHours": 9.0, "capturedHours": 5.4},
                                 {"night": "2026-11-05", "darkHours": 9.7, "roofOpenHours": 7.5, "capturedHours": 4.2}, {"night": "2026-11-01", "darkHours": 9.5, "roofOpenHours": 0.0, "capturedHours": 0.0}],
                   "darklibrary": {"files": 120, "gb": 3.4, "newestMtime": "2026-11-01T09:00:00+00:00"}}
    _SF_UNIT = {"id": "S50P-STARFRONT", "label": "S50 Pro · Starfront", "name": "Seestar S50 Pro (Starfront)", "kind": "seestar", "site": "Starfront", "short": "S50P-STARFRONT",
                "scopeIds": ["S50P-STARFRONT"], "scopes": [_SF_CAM], "colour": "#56B4E9", "onScope": _SF_CAM, "onScopeId": "S50P-STARFRONT", "onScopeCurrent": True, "active": True, "lastOut": "2026-11-05",
                "current": [_p2_sum("M45", "Pleiades (M 45)", _SF_CAM, "capturing", 14.1, 5076, 3, "2026-11-05", scopeId="S50P-STARFRONT", nextAction="Collecting · 14.1 of 20 h · ready in about 3 nights"),
                            _p2_sum("M42", "Orion Nebula (M 42)", _SF_CAM, "ready_to_process", 20.3, 7308, 3, "2026-11-02", scopeId="S50P-STARFRONT", nextAction="Ready to pull · 20.3 of 20 h")],
                "moreReady": 0, "moreReadyHours": 0.0, "strip": [{"night": "2026-11-03", "hours": 4.5}, {"night": "2026-11-04", "hours": 5.4}, {"night": "2026-11-05", "hours": 4.2}], "latestDone": None}
    def _sf_obs(section):
        rec = _p2_obs(_HN, asOfNight="2026-11-05", units=_P2_UNITS + [_SF_UNIT], **({"starfront": section} if section else {}))
        rec["scopes"].append({"camera": _SF_CAM, "id": "S50P-STARFRONT", "colour": "#56B4E9", "kind": "seestar", "order": 9, "hours": 0, "frames": 0, "nights": 0, "site": "Starfront"})
        rec["scopeOrder"].append("S50P-STARFRONT")
        return rec
    _SF_HARNESS = r"""
let WARN_N=0; const out={}; const sf=SF(); out.has=!!sf; out.explore=exploreItems().map(i=>i.id);
if(sf){
  out.projects=sf.projects.map(p=>({name:p.name,tid:p.tid,status:p.status,stKey:p.stKey,word:p.stateWord,line:sfHoursLine(p),eta:sfEtaTxt(p),next:sfNextAction(p),flags:p.flags.map(f=>f.word),why:p.flags.map(f=>!!f.why),cum:sfCumulative(p).map(x=>[x.night,r1(x.cum)]),colour:sfColour(p.stKey)}));
  out.nights=sfNights(sf).map(sfNightTxt); out.lastScan=sfLastScanTxt(sf); const sm=sfStorageModel(sf); out.storage={line:sm.line,pct:sm.pct,warn:sm.warn}; out.status=sfStatusLines(sf);
  out.barsTable=sfBarsTable(sf); out.cumTable=sfCumTable(sf); out.unitSub=sfUnitSub(sf);
  out.proj=(sfProject("M42")||{}).name; out.prefixed=(sfProject("starfront:M 45")||{}).tid; out.layerSf=(sfLayerFor("M42",sf.camera)||{}).tid; out.layerHome=sfLayerFor("wiz","Askar FRA400");
}
const u=unitsOf().find(x=>x.id==="S50P-STARFRONT"); out.unit=u?{site:u.site,isSf:sfUnit(u),cams:u.cams,short:short(u.cams[0]),rows:sfUnitRows(u).map(p=>[p.name,sfHoursLine(p),sfEtaTxt(p),p.flags.map(f=>f.word)])}:null;
const c=landingCards().find(x=>x.id==="S50P-STARFRONT"); out.card=c?{title:c.title,site:c.site,current:c.current.map(p=>[p.target,p.hoursTxt,p.nightsTxt,p.state]),next:c.next,strip:c.strip.length}:null;
process.stdout.write(JSON.stringify(out));
"""
    check("SF page: the served page carries the Starfront view and layers: RENDER.starfront, the view in VIEWS, the Explore item, "
          "the pure layer's markers and its functions (SF, sfHoursLine, sfEtaTxt, sfNights, sfStorageModel, sfStatusLines, sfUnit, "
          "sfUnitRows, sfLayerFor), the unit's site chip, the scan block on layer 2, the project layer from the scan, two more "
          "'view as table' toggles, the record's `starfront` default, and the 'No Starfront scan yet' words",
          lambda: "RENDER.starfront=function" in body and '["starfront","Starfront"]' in body and 'id:"starfront",label:"Starfront"' in body
          and "/* ==== Starfront pure layer" in body and "/* ==== end of the Starfront pure layer ==== */" in body
          and body.index("/* ==== end of the Starfront pure layer ==== */") < body.index("/* ==== end of the phase 2 pure layer ==== */")
          and all(("function " + f + "(") in body or ("const " + f + "=") in body for f in
                  ("SF", "sfHoursLine", "sfEtaTxt", "sfNextAction", "sfCumulative", "sfNights", "sfNightTxt", "sfLastScanTxt", "sfStorageModel",
                   "sfStatusLines", "sfBarsTable", "sfCumTable", "sfUnit", "sfProject", "sfUnitRows", "sfLayerFor", "sfUnitSub", "siteChipTxt",
                   "sfBarsCard", "sfCumChart", "sfCumCard", "sfNightsStrip", "sfNightsCard", "sfStorageCard", "sfStatusCard", "sfProjectsBlock", "renderSfProject"))
          and 'el("span","site",m.site)' in body and "if(sfu) root.append(sfProjectsBlock(u));" in body and "renderSfProject(root,sfp,t)" in body
          and body.count('el("button","btn","view as table")') >= 5 and "starfront:null};" in body and "No Starfront scan yet" in body
          and "units:[],thisMonth:null,recordsUpTo:null,status:null,space:null" in body,
          body[:120])
    if _node and all(_p2_pieces):
        _sf_js = ("let D=JSON.parse(require('fs').readFileSync(0,'utf8'));\n" + _p2_pieces[0].group(0) + _p2_pieces[1].group(0) + "D=normalise(D);\n"
                  + "\n".join(m_.group(0) for m_ in _p2_pieces[2:]) + _SF_HARNESS)

        def _sf_run(record):
            r_ = node_script(_node, _sf_js, input=json.dumps(record), timeout=30)
            if r_.returncode != 0:
                return {"error": r_.stderr[-500:]}
            try:
                return json.loads(r_.stdout)
            except ValueError as e_:
                return {"error": str(e_) + r_.stdout[-200:]}
        _s1 = _sf_run(_sf_obs(_SF_SECTION))
        _s1p = {p["name"]: p for p in _s1.get("projects", [])}
        check("SF page: the Starfront view's blocks from the fixture: (a) the projects most recent night first, each 'hours of target · per cent' "
              "(14.1 of 20 h · 61 %; 20.3 of 20 h · 102 %), coloured by status (collecting = the capturing hue, ready = the ready hue), the ETA "
              "'about 3 nights, Tue 10 Nov' and the flag 'mixed settings' with its reason; (b) the cumulative hours per night; (c) the nights "
              "with dark and roof-open hours and 'last scan Fri 6 Nov 14:10, 2 h ago'; (d) storage used, free, total, GB a night, 'full in "
              "about 9 nights'; (e) the tunnel with its last OK, mode and hold, the roof and when read, paused, the clock note, the dark library",
              lambda: "error" not in _s1 and _s1["has"] is True
              and [p["name"] for p in _s1["projects"]] == ["M 45", "M 42"]
              and _s1p["M 45"]["line"] == "14.1 of 20 h · 61 %" and _s1p["M 42"]["line"] == "20.3 of 20 h · 102 %"
              and _s1p["M 45"]["stKey"] == "capturing" and _s1p["M 45"]["colour"] == "var(--st-live-ink)" and _s1p["M 45"]["word"] == "Collecting"
              and _s1p["M 42"]["stKey"] == "ready_to_process" and _s1p["M 42"]["colour"] == "var(--st-action-bg)" and _s1p["M 42"]["word"] == "Ready to pull"
              and _s1p["M 45"]["eta"] == "about 3 nights, " + _hn_date("Tue 10 Nov", 2026) and _s1p["M 42"]["eta"] == ""
              and _s1p["M 45"]["next"] == "Collecting · 14.1 of 20 h · ready in about 3 nights" and _s1p["M 42"]["next"] == "Ready to pull · 20.3 of 20 h"
              and _s1p["M 42"]["flags"] == ["mixed settings"] and _s1p["M 42"]["why"] == [True] and _s1p["M 45"]["flags"] == []
              and _s1p["M 45"]["cum"] == [["2026-11-03", 4.5], ["2026-11-04", 9.9], ["2026-11-05", 14.1]]
              and _s1["nights"][-1] == _hn_date("Thu 5 Nov", 2026) + " · 4.2 h captured · dark 9.7 h · roof open 7.5 h · M 45"
              and _s1["nights"][0] == _hn_date("Fri 30 Oct", 2026) + " · 6.1 h captured · M 42" and len(_s1["nights"]) == 7
              and _s1["lastScan"] == "last scan " + _hn_date("Fri 6 Nov", 2026) + " 14:10, 2 h ago"
              and _s1["storage"] == {"line": "118 GB used · 110 GB free of 228 GB · 12.2 GB a night · full in about 9 nights", "pct": 52, "warn": ""}
              and [(l["k"], l["v"], l["warn"]) for l in _s1["status"]][:5] == [
                  ("Tunnel", "up · last OK " + _hn_date("Fri 6 Nov", 2026) + " 14:10 · on-demand", False),
                  ("Roof", "open since " + _hn_date("Fri 6 Nov", 2026) + " 01:30 · read " + _hn_date("Fri 6 Nov", 2026) + " 14:05", False),
                  ("Scanning", "on, once a day from the PC (after the roof closes, or at dawn)", False), ("Clock", "filename clock, unconfirmed", True),
                  ("Dark library", "120 files · 3.4 GB · newest " + _hn_date("Sun 1 Nov", 2026) + " 09:00", False)]
              and _s1["barsTable"][0] == ["Pleiades (M 45)", "Collecting", "14.1 h", "20 h", "61 %", "about 3 nights, " + _hn_date("Tue 10 Nov", 2026), "·"]
              and _s1["barsTable"][1][6] == "mixed settings" and _s1["cumTable"]["head"] == ["Night", "M 45", "M 42"]
              and _s1["cumTable"]["rows"][-1] == [_hn_date("Thu 5 Nov", 2026), "14.1 h", "20.3 h"],
              json.dumps(_s1)[:2000])
        check("SF page: the Explore menu lists Starfront right after What each scope captured when the record carries the section; the unit "
              "card from the engine's units[] is the Starfront unit (site Starfront, the camera short name 'S50 Pro · Starfront', its current "
              "projects from the summaries with no programme behind them, the engine's next action); layer 2 shows the scan's projects (object, "
              "hours of target, ETA, flags); layer 3 for a Starfront project comes from the scan (sfLayerFor), a home project never does",
              lambda: "error" not in _s1 and _s1["explore"][:4] == ["ready", "nights", "scopes", "starfront"]
              and _s1["unit"] and _s1["unit"]["site"] == "Starfront" and _s1["unit"]["isSf"] is True and _s1["unit"]["short"] == "S50 Pro · Starfront"
              and _s1["unit"]["rows"] == [["M 45", "14.1 of 20 h · 61 %", "about 3 nights, " + _hn_date("Tue 10 Nov", 2026), []],
                                          ["M 42", "20.3 of 20 h · 102 %", "", ["mixed settings"]]]
              and _s1["card"] and _s1["card"]["title"] == "S50 Pro · Starfront" and _s1["card"]["site"] == ""
              and _s1["card"]["current"] == [["Pleiades (M 45)", "14.1 h", "3 nights", "capturing"], ["Orion Nebula (M 42)", "20.3 h", "3 nights", "ready_to_process"]]
              and _s1["card"]["next"] == "Collecting · 14.1 of 20 h · ready in about 3 nights" and _s1["card"]["strip"] == 3
              and _s1["unitSub"].startswith("34.4 h on the scope · 12,384 subs · 6 nights · on the sky " + _hn_date("Fri 30 Oct", 2026) + " to " + _hn_date("Thu 5 Nov", 2026))
              and _s1["proj"] == "M 42" and _s1["prefixed"] == "M45" and _s1["layerSf"] == "M42" and _s1["layerHome"] is None,
              json.dumps([_s1.get("error"), _s1.get("explore"), _s1.get("unit"), _s1.get("card"), _s1.get("unitSub")])[:1500])
        _s0 = _sf_run(_sf_obs(None))                                  # the same record without the section
        _s2 = _sf_run(_p2_obs(_HN))                                   # a 1.8.0 record: no units, no section
        check("SF page: without the section (an old record) nothing breaks: no script error, no 'undefined', SF() is null, the Explore menu "
              "doesn't name Starfront, the Starfront unit (when the engine still lists one) has no scan rows",
              lambda: "error" not in _s0 and "error" not in _s2 and "undefined" not in json.dumps(_s0) and "undefined" not in json.dumps(_s2)
              and _s0["has"] is False and _s2["has"] is False and "starfront" not in _s0["explore"] and "starfront" not in _s2["explore"]
              and _s0["unit"]["isSf"] is False and _s0["unit"]["rows"] == [] and _s2["unit"] is None,
              json.dumps([_s0.get("error"), _s2.get("error"), _s0.get("explore"), _s0.get("unit")])[:800])
    else:
        skip("SF page: the Starfront pure layer in node (needs node and the marked regions)")
    # ── the panel: its own env, a share folder in the root, the scan file and the flags, Scan now ──
    envs = teh.Env("SF", asiair=False, seestar=False)
    shutil.copytree(os.path.join(BUILD, "contract"), os.path.join(envs.root, "contract"))
    shutil.copy(os.path.join(BUILD, "astro-observatory.html"), os.path.join(envs.root, "astro-observatory.html"))
    _sf_share = os.path.join(envs.root, "starfront-share")
    os.makedirs(os.path.join(_sf_share, "MyWorks", "M 45_sub"))
    os.makedirs(os.path.join(_sf_share, "darklibrary"))

    def _sf_fits(**kv):
        cards = ["SIMPLE  =                    T", "BITPIX  =                   16", "NAXIS   =                    2", "NAXIS1  =                 3840", "NAXIS2  =                 2160"]
        for k_, v_ in kv.items():
            cards.append(f"{k_:<8}= {v_!r:>20}" if isinstance(v_, str) else f"{k_:<8}= {v_:>20}")
        cards.append("END")
        return "".join(c_.ljust(80) for c_ in cards).ljust(2880).encode("ascii") + b"\0" * 2880
    with open(os.path.join(_sf_share, "MyWorks", "M 45_sub", "Light_M 45_10.0s_IRCUT_20261105-213000_0001.fit"), "wb") as f:
        f.write(_sf_fits(EXPTIME=10.0, GAIN=200, **{"DATE-OBS": "2026-11-06T03:30:00"}))
    with open(os.path.join(envs.root, "starfront-tunnel-up"), "w") as f:
        f.write("")
    # the share's subs are stamped 5 Nov 2026 and the scan runs at the real time: the unit's card must not
    # depend on today's date (5 Dec 2026: 30 nights on, the card lost its current project and two checks failed)
    envs.env["ASTRO_ACTIVE_WINDOW_NIGHTS"] = "3650"
    envs.env.update({"ASTRO_CONTRACT_DIR": os.path.join(envs.root, "contract"), "ASTRO_SHIP_FOLDER": "pc",
                     "ASTRO_OBSERVATORY_TEMPLATE": os.path.join(envs.root, "astro-observatory.html"),
                     "ASTRO_SAMPLE_MINUTES": "0", "STARFRONT_SHARE": _sf_share})
    os.makedirs(os.path.join(envs.archive, "S30P"), exist_ok=True)

    def _sf_tree(root_):
        out_ = {}
        for r_, ds_, fs_ in os.walk(root_):
            for n_ in ds_ + fs_:
                p_ = os.path.join(r_, n_)
                out_[p_] = (os.path.getsize(p_) if os.path.isfile(p_) else -1, os.path.getmtime(p_))
        return out_
    _sf_tree0 = _sf_tree(_sf_share)
    PORTS = int(envs.env["ASTRO_PANEL_PORT"])
    URLS = f"http://127.0.0.1:{PORTS}"
    procs = start_panel(envs, PORTS)
    try:
        own_panel(URLS, envs, procs, "SF the Starfront panel answers with its own instance id")
        _sfpage = load_token(URLS)
        check("SF panel: the Panel tab carries the Starfront line (the card, its last-scan eyebrow, the line, Scan now) and the script that "
              "draws it from /api/state.starfront on every poll and starts the scan through /api/starfront/scan",
              'id="sfCard"' in _sfpage and 'id="sfScanned"' in _sfpage and 'id="sfLine"' in _sfpage and 'id="btnSfScan"' in _sfpage
              and ">Scan now</button>" in _sfpage and 'startOp("/api/starfront/scan",{})' in _sfpage and "function renderStarfront(" in _sfpage
              and "renderStarfront(s.starfront,busy);" in _sfpage and "starfront-pause" in _sfpage and "starfront-vpn-hold" in _sfpage, _sfpage[:200])
        _sfs0 = api("/api/state", url=URLS).get("starfront")
        check("SF panel: before any scan, /api/state.starfront is present because the config names a share (STARFRONT_SHARE), with no scan "
              "time, the tunnel not up, the roof unknown and both flags off",
              isinstance(_sfs0, dict) and _sfs0.get("scannedAt") is None and _sfs0.get("tunnelUp") is False and _sfs0.get("roof") == "unknown"
              and _sfs0.get("paused") is False and _sfs0.get("hold") is False and _sfs0.get("share") == _sf_share, json.dumps(_sfs0))
        with open(os.path.join(envs.state, "starfront-last-scan.json"), "w", encoding="utf-8") as f:
            json.dump({"schema": "starfront-scan/1", "scannedAt": "2026-11-06T14:10:00+00:00", "tunnelUp": True,
                       "roof": {"state": "open", "since": "2026-11-06T01:30:00+00:00", "readAt": "2026-11-06T14:05:00+00:00"},
                       "projects": [{"name": "M 45", "tid": "M45", "hours": 14.1}]}, f)
        with open(os.path.join(envs.state, "starfront-pause"), "w") as f:
            f.write("")
        _sfs1 = api("/api/state", url=URLS).get("starfront")
        os.remove(os.path.join(envs.state, "starfront-pause"))
        with open(os.path.join(envs.state, "starfront-vpn-hold"), "w") as f:
            f.write("")
        _sfs2 = api("/api/state", url=URLS).get("starfront")
        os.remove(os.path.join(envs.state, "starfront-vpn-hold"))
        check("SF panel: /api/state.starfront reads a hand-written starfront-last-scan.json (scannedAt and its age, tunnelUp, the roof state "
              "and when read) and reports the two flags by their files: starfront-pause → paused, starfront-vpn-hold → hold",
              isinstance(_sfs1, dict) and _sfs1.get("scannedAt") == "2026-11-06T14:10:00+00:00" and isinstance(_sfs1.get("scanAge"), (int, float))
              and _sfs1.get("tunnelUp") is True and _sfs1.get("roof") == "open" and _sfs1.get("paused") is True and _sfs1.get("hold") is False
              and _sfs2.get("paused") is False and _sfs2.get("hold") is True, json.dumps([_sfs1, _sfs2])[:800])
        _sfr = api("/api/starfront/scan", {}, url=URLS)
        if _sfr.get("started") is True:
            _sf_t0 = time.time()
            _sfst = api("/api/state", url=URLS)
            while time.time() - _sf_t0 < 120 and _sfst.get("status") != "idle":
                time.sleep(0.3)
                _sfst = api("/api/state", url=URLS)
            _sf_log = "\n".join(str(l_) for l_ in _sfst.get("log", []))
            _sf_res = str(_sfst.get("lastResult") or "")
            check("SF panel: Scan now starts the engine's --starfront-scan as a job (no camera needed, under the oplock, its lines in the Activity "
                  "log, the verdict in the banner, never a traceback), and the share is exactly as it was (read only)",
                  _sfst.get("status") == "idle" and "Starfront scan" in _sf_log and _sf_res.startswith("Starfront scan")
                  and "Traceback" not in _sf_log and "Traceback" not in _sf_res and _sf_tree(_sf_share) == _sf_tree0,
                  json.dumps([_sf_res, _sf_log[-600:]]))
            if _sf_res.startswith("Starfront scan finished"):
                _sfs3 = api("/api/state", url=URLS).get("starfront")
                check("SF panel: after the scan the line reads the scan the engine just wrote (a new scan time, the tunnel up by the test probe)",
                      isinstance(_sfs3, dict) and _sfs3.get("scannedAt") not in (None, "2026-11-06T14:10:00+00:00") and _sfs3.get("tunnelUp") is True,
                      json.dumps(_sfs3))
                # the round trip: a rebuild with a snapshot on the archive, then the served record carries the section and the card,
                # and the page's pure layer draws them from the REAL record
                os.makedirs(os.path.join(envs.archive, "_verify", "mac"), exist_ok=True)
                with open(os.path.join(envs.archive, "_verify", "mac", "ledger-snapshot.json"), "w") as f:
                    json.dump({"schema": "ledger-snapshot/1", "machine": "Mac", "machineId": "mac", "machineUid": "m", "at": "2026-11-01T08:00:00Z", "customNames": {},
                               "files": {"a": {"filename": "Light_M 31_10.0s_20261101-220000.fit", "target": "M 31", "displayName": "M 31 - Andromeda", "night": "2026-11-01",
                                               "sourceType": "sub", "exposureSeconds": 10.0, "size": 4, "sha256": "aa" * 32, "device": "seestar", "scope": "Seestar S30 Pro", "here": True}}}, f)
                _sfrb = api("/api/projects/rebuild", {}, url=URLS)
                _sfds = {}
                try:
                    with urllib.request.urlopen(URLS + "/observatory?json=1&t=sf", timeout=30) as resp:
                        _sfds = json.loads(resp.read().decode())
                except Exception as e_:
                    _sfds = {"error": str(e_)}
                if isinstance(_sfds.get("starfront"), dict):
                    _sfu = next((u_ for u_ in _sfds.get("units", []) if u_.get("id") == "S50P-STARFRONT"), None)
                    check("SF round trip: after Refresh the served record carries the `starfront` section the scan filled (M 45, one sub, the "
                          "storage line, the camera) and the S50P-STARFRONT unit card with its site",
                          _sfrb.get("ok") is True and [p_.get("name") for p_ in _sfds["starfront"]["projects"]] == ["M 45"]
                          and _sfds["starfront"]["projects"][0].get("subs") == 1 and isinstance(_sfds["starfront"].get("storage"), dict)
                          and _sfu is not None and _sfu.get("site") == "Starfront" and [c_.get("target") for c_ in _sfu.get("current", [])] == ["Pleiades (M 45)"],
                          json.dumps([_sfrb, _sfds.get("starfront"), _sfu])[:1200])
                    if _node and all(_p2_pieces):
                        _s3 = _sf_run(_sfds)
                        check("SF round trip: the page's Starfront layer draws the real record: the view has the project with its hours of target, "
                              "the nights, the storage and the status lines; Explore names Starfront; the card is the Starfront unit with its scan rows",
                              lambda: "error" not in _s3 and _s3["has"] is True and [p_["name"] for p_ in _s3["projects"]] == ["M 45"]
                              and _s3["projects"][0]["line"].endswith(" of 20 h · 0 %") and "starfront" in _s3["explore"] and _s3["storage"]["line"]
                              and _s3["unit"] and _s3["unit"]["isSf"] is True and _s3["unit"]["rows"][0][0] == "M 45"
                              and _s3["card"] and _s3["card"]["current"][0][0] == "Pleiades (M 45)" and "undefined" not in json.dumps(_s3),
                              json.dumps(_s3)[:1500])
                else:
                    skip("SF round trip: --projects doesn't add the `starfront` section to the served record yet (" + json.dumps(_sfds)[:200] + ")")
            else:
                skip("SF panel: the scan the engine ran did not finish here, so the round trip is not checked: " + _sf_res[:200])
        else:
            check("SF panel: on an engine without the Starfront scan, Scan now is refused in words naming --starfront-scan (no job, no traceback)",
                  _sfr.get("started") is False and "--starfront-scan" in str(_sfr.get("error")), json.dumps(_sfr))
            skip("SF panel: Scan now runs the engine's --starfront-scan (the engine flag is not there yet)")
        # ── 1.11.3: the status line follows an alarm raised or cleared, though the ledger did not move ──
        def _sl_text():
            return str((api("/api/state", url=URLS).get("statusSummary") or {}).get("text"))
        def _sl_wait(want, secs=12):
            t0 = time.time()
            while time.time() - t0 < secs:
                if want(_sl_text()):
                    return True
                time.sleep(0.5)
            return False
        _sl_watch = os.path.join(envs.state, "archive-watch.json")
        _sl_was = open(_sl_watch, encoding="utf-8").read() if os.path.exists(_sl_watch) else None
        _sl_before = _sl_text()
        with open(_sl_watch, "w", encoding="utf-8") as f:
            json.dump({"schema": "archive-watch/1", "files": {}, "alarms": {"history-lost": {
                "since": "2026-11-27T22:00:00+00:00", "short": "Check the archive: its records folder (_verify) has lost history",
                "text": "The importer's records on the archive have lost history.", "notifiedAt": "2099-01-01T00:00:00+00:00"}}}, f)
        _sl_up = _sl_wait(lambda t: t.startswith("Check the archive"))
        with open(_sl_watch, "w", encoding="utf-8") as f:
            json.dump({"schema": "archive-watch/1", "files": {}, "alarms": {}}, f)
        _sl_down = _sl_wait(lambda t: not t.startswith("Check the archive"))
        if _sl_was is None:
            os.remove(_sl_watch)
        else:
            with open(_sl_watch, "w", encoding="utf-8") as f:
                f.write(_sl_was)
        check("GD the panel's status line follows the alarm file (29 Nov 2026: after --rebuild-verify cleared the alarm the "
              "line still said 'lost history', because it was only worked out again when the ledger changed): an alarm "
              "raised shows within seconds, and one cleared goes within seconds, with the ledger untouched",
              not _sl_before.startswith("Check the archive") and _sl_up and _sl_down, f"{_sl_before!r} up={_sl_up} down={_sl_down}")
        # ── 1.12.0: what about this computer's set-up stops a job is said at the top of every tab ──
        _su = api("/api/state", url=URLS)
        _su_html = load_token(URLS)
        check("PM the panel's state carries the set-up problems (none here: an empty list), and the page has the red line "
              "that shows them under the status line, on every tab",
              _su.get("setupProblems") == [] and 'id="setupLine" role="alert" hidden' in _su_html and "s.setupProblems" in _su_html,
              json.dumps(_su.get("setupProblems")))
        # ── 1.13.0: the Starfront page's live terminal (/api/starfront/console) ──
        _cn_log = os.path.join(envs.state, "starfront-pull-panel.log")
        _cn_earlier = open(_cn_log, encoding="utf-8").read() if os.path.exists(_cn_log) else ""
        if os.path.exists(_cn_log):
            os.remove(_cn_log)                           # the scans above wrote theirs (checked below)
        _cn_none = api("/api/starfront/console", url=URLS)
        _cn_alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        try:
            with open(_cn_log, "w", encoding="utf-8") as f:
                f.write("\n=== 2026-11-30 21:00:00 · the pull of M 31 (from the panel) · pid 999999 ===\nold line\n"
                        "=== 2026-11-30 21:40:00 · finished ===\n"
                        f"\n=== 2026-12-01 13:30:02 · Scan now (from the panel) · pid {_cn_alive.pid} ===\n"
                        "▸ Listing the telescope's files over the tunnel, one folder at a time (a minute or two)...\n"
                        "  [3/12] M 1_sub: 219 files (1,204 so far)\n"
                        "  Copying 1%\rCopying 40%\r\n")
            _cn_run = api("/api/starfront/console", url=URLS)
            with open(_cn_log, "a", encoding="utf-8") as f:
                f.write("✓ Starfront scan done.\n=== 2026-12-01 13:33:10 · finished ===\n")
            _cn_done = api("/api/starfront/console", url=URLS)
            with open(_cn_log, "a", encoding="utf-8") as f:
                f.write("\n=== 2026-12-01 14:00:00 · the sunrise pull for the night of Sun 30 Nov (automatic, try 1 of 3) · pid 999999 ===\n"
                        "▸ Pulling M 31\n")
            _cn_dead = api("/api/starfront/console", url=URLS)
            with open(_cn_log, "a", encoding="utf-8") as f:
                f.write(f"\n=== 2026-12-04 15:20:00 · the sunrise pull for the night of Thu 3 Dec (automatic, try 1 of 3) · pid {_cn_alive.pid} ===\n"
                        "▸ Project 1 of 3: NGC 2182\n  [6/6] NGC 2182_sub: 1,503 files (6,846 so far)\n"
                        "  NGC 2182_sub Day 2 (night of 2026-12-03): 501 subs, 8.31 GB\n"
                        "  Copying: 170 of 503 files · 2.83 GB of 8.37 GB (34%) · 1.1 MB/s now, 1.0 MB/s average · about 1 h 20 min left · 0 link drops\n")
            _cn_copy = api("/api/starfront/console", url=URLS)
        finally:
            _cn_alive.kill()
            _cn_alive.wait()
            try:
                os.remove(_cn_log)
            except OSError:
                pass
        _cn_page = load_token(URLS)
        check("CN the Starfront page's live terminal: /api/starfront/console reads the newest job of the jobs' log. "
              "None yet: no job. A job whose process is alive and has no footer is running, with what it is, the kind "
              "(a scan), when it started, its lines (a line redrawn in place shows its last state) and its progress "
              "('[3/12] M 1_sub'); with the footer it has finished (no progress shown); a job with no footer whose "
              "process is gone 'ended without saying how'. The page polls it every second and has the box's slot. "
              "And the panel's own Scan now, earlier in this run, wrote its section: header, folder lines, footer",
              re.search(r"=== \d{4}-\d\d-\d\d \d\d:\d\d:\d\d · Scan now \(from the panel\) · pid \d+ ===", _cn_earlier)
              and re.search(r"\[1/\d+\] [^\n]*: \d+ files? \(\d+ so far\)", _cn_earlier)
              and re.search(r"=== \d{4}-\d\d-\d\d \d\d:\d\d:\d\d · finished ===", _cn_earlier)
              and _cn_none.get("job") is None and _cn_none.get("running") is False
              and _cn_run.get("running") is True and _cn_run["job"]["what"] == "Scan now (from the panel)"
              and _cn_run["job"]["kind"] == "scan" and isinstance(_cn_run["job"]["startedAt"], int)
              and _cn_run["lines"][-1].strip() == "Copying 40%" and "old line" not in _cn_run["lines"]
              and _cn_run["progress"] == {"done": 3, "total": 12, "label": "M 1_sub: 219 files (1,204 so far)", "pct": 25.0}
              and _cn_done.get("running") is False and _cn_done["job"]["ended"] == "finished" and _cn_done["job"]["ok"] is True
              and _cn_done["lines"][-1] == "✓ Starfront scan done." and _cn_done.get("progress") is None
              and _cn_dead.get("running") is False and _cn_dead["job"]["kind"] == "pull"
              and "ended without saying how" in _cn_dead["job"]["ended"] and _cn_dead["job"]["ok"] is False
              and 'setInterval(sfConTick, 1000)' in _cn_page and '"/api/starfront/console"' in _cn_page
              and 'id="sfConSlot"' in _cn_page and ".sfcontext{" in _cn_page,
              json.dumps([_cn_none, _cn_run, _cn_done, _cn_dead])[:1500])
        check("CN (1.14.2) while a pull copies, the bar follows the copy, from the engine's once-a-minute line: 'NGC 2182 · "
              "Copying 170 of 503 files' at 34% (4 Dec 2026: it stayed on the listing's '6 of 6 · 100%' for the whole copy)",
              _cn_copy.get("running") is True
              and _cn_copy.get("progress") == {"done": 170, "total": 503, "label": "NGC 2182 · Copying 170 of 503 files", "pct": 34.0},
              json.dumps(_cn_copy)[:900])
        def _sfargv(a):
            """A started job's command line without its --console-log NAME (1.13.0)."""
            a = list(a)
            if "--console-log" in a:
                i = a.index("--console-log")
                del a[i:i + 2]
            return a
        # ── 1.11.0: the Starfront page (the sixth tab), its document and its buttons ──
        _sfp_html = load_token(URLS)
        check("SF page: the panel has a sixth tab, Starfront (shown when Starfront is set up), its page and the script that draws it "
              "from /api/starfront/page; the small Starfront card links to it",
              'data-tab="starfront"' in _sfp_html and 'id="tab-starfront"' in _sfp_html and "function sfPageHtml(" in _sfp_html
              and "function sfLiveHtml(" in _sfp_html and '"/api/starfront/page"' in _sfp_html and 'id="btnSfOpenPage"' in _sfp_html
              and '["panel","report","dash","observatory","archive","starfront"]' in _sfp_html
              and "#tab-starfront{flex:1;min-height:0;overflow-y:auto" in _sfp_html and 'id="sfToast"' in _sfp_html
              and 'aria-live="polite"' in _sfp_html.split('id="sfToast"')[1][:200] + _sfp_html.split('id="sfToast"')[0][-200:],
              _sfp_html[:200])
        _sfpd = api("/api/starfront/page", url=URLS)
        check("SF page: GET /api/starfront/page answers the page's document (schema starfront-page/2, the projects of the last scan "
              "each with a verdict in words, the three tiles' counts, whether the scan is fresh, whether this panel can start a pull: "
              "yes here, in test mode on the 'PC')",
              _sfpd.get("schema") == "starfront-page/2" and isinstance(_sfpd.get("projects"), list) and _sfpd.get("canPull") is True
              and "pulls" in _sfpd and "live" in _sfpd and set(_sfpd.get("summary") or {}) >= {"safe", "todo", "waiting", "lost"}
              and all(r_.get("verdict") and r_.get("words") for r_ in _sfpd["projects"])
              and (_sfpd.get("scan") is None or isinstance(_sfpd["scan"].get("fresh"), bool)), json.dumps(_sfpd)[:900])
        def _sfp_raw(path, headers=None, body=None, token=True):
            h = {"Content-Type": "application/json", **({"X-Astro-Token": TOKEN["v"]} if token else {}), **(headers or {})}
            req = urllib.request.Request(URLS + path, data=json.dumps(body).encode() if body is not None else None,
                                         headers=h, method="POST" if body is not None else "GET")
            try:
                with urllib.request.urlopen(req, timeout=10) as r_:
                    return r_.status, r_.read().decode()
            except urllib.error.HTTPError as e_:
                return e_.code, e_.read().decode()
        _sfx = [_sfp_raw("/api/starfront/page", {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"})[0],
                _sfp_raw("/api/starfront/pull", body={"project": "all"}, token=False)[0],
                _sfp_raw("/api/starfront/stop", body={}, token=False)[0],
                _sfp_raw("/api/starfront/ignore-roof", body={"on": True}, token=False)[0]]
        check("SF page: the page's document is refused to another site, and Pull, Stop and the roof switch are refused without the "
              "panel's token (nothing started, nothing written)",
              _sfx[0] in (403, 404) and all(c_ == 403 for c_ in _sfx[1:])
              and not teh.os_calls(envs.root, "starfront-pull") and not os.path.exists(os.path.join(envs.state, "starfront-stop")),
              json.dumps(_sfx))
        _sf_scanf = os.path.join(envs.state, "starfront-last-scan.json")
        _sf_scan_was = None
        if os.path.exists(_sf_scanf):
            _sf_scan_was = open(_sf_scanf, encoding="utf-8").read()
            os.rename(_sf_scanf, _sf_scanf + ".aside")
        _sfp_noscan = api("/api/starfront/pull", {"project": "all"}, url=URLS)
        _sfp_noscan_calls = len(teh.os_calls(envs.root, "starfront-pull"))
        if _sf_scan_was is not None:
            os.rename(_sf_scanf + ".aside", _sf_scanf)
        else:
            with open(_sf_scanf, "w", encoding="utf-8") as f:
                json.dump({"schema": "starfront-scan/1", "at": "2026-11-28T14:05:00+00:00", "projects": [{"name": "M 45"}]}, f)
        check("SF page: Pull everything with no scan yet is refused in words that say what to press (nothing started)",
              _sfp_noscan.get("started") is False and "Press Scan now first" in str(_sfp_noscan.get("error")) and _sfp_noscan_calls == 0,
              json.dumps(_sfp_noscan))
        _sfpa = api("/api/starfront/pull", {"project": "all"}, url=URLS)
        _sfpc = teh.os_calls(envs.root, "starfront-pull")
        _sfpb = api("/api/starfront/pull", {"project": "No Such Thing"}, url=URLS)
        _sfpr = api("/api/starfront/pull", {"project": "M 45", "rehashOnly": True}, url=URLS)
        _sfpc2 = teh.os_calls(envs.root, "starfront-pull")
        check("SF page: Pull everything starts the engine's --starfront-pull all as its own process (recorded in test mode, never run); "
              "a project the last scan doesn't know is refused in words; 'Check against the telescope' starts the same with "
              "--rehash-only",
              _sfpa.get("started") is True and len(_sfpc) == 1 and _sfargv(_sfpc[0]["argv"])[-2:] == ["--starfront-pull", "all"]
              and _sfpc[0]["argv"][-2:] == ["--console-log", "The pull of every project (from the panel)"]
              and _sfpb.get("started") is False and "doesn't know a project called No Such Thing" in str(_sfpb.get("error"))
              and _sfpr.get("started") is True and len(_sfpc2) == 2 and _sfargv(_sfpc2[1]["argv"])[-3:] == ["--starfront-pull", "M 45", "--rehash-only"],
              json.dumps([_sfpa, _sfpb, _sfpr, _sfpc2])[:900])
        _sf_live = os.path.join(envs.state, "starfront-pull-live.json")
        _sf_stop0 = api("/api/starfront/stop", {}, url=URLS)
        with open(_sf_live, "w", encoding="utf-8") as f:
            json.dump({"running": True, "pid": os.getpid(), "project": "M 45", "index": 1, "of": 2, "stage": "copying",
                       "files": 10, "filesDone": 4, "bytes": 1000, "bytesDone": 400, "rateNow": 2000000, "rateAvg": 1900000,
                       "etaSeconds": 300, "drops": 0, "startedAt": "2026-11-28T14:10:00+00:00", "at": "2026-11-01T00:00:00+00:00"}, f)
        _sf_old_state = (api("/api/state", url=URLS).get("starfront") or {}).get("live") or {}
        _sf_old_pull = api("/api/starfront/pull", {"project": "M 45"}, url=URLS)
        check("SF page: a live file that still says 'running' but has not been touched for five minutes is a pull that died (the PC "
              "restarted, its window was closed): the page is told it ended, in words, and Pull works again instead of being refused "
              "for ever",
              _sf_old_state.get("running") is False and "ended without saying how" in str(_sf_old_state.get("ended"))
              and _sf_old_pull.get("started") is True, json.dumps([_sf_old_state, _sf_old_pull])[:700])
        with open(_sf_live, "w", encoding="utf-8") as f:
            json.dump({"running": True, "pid": os.getpid(), "project": "M 45", "index": 1, "of": 2, "stage": "copying",
                       "files": 10, "filesDone": 4, "bytes": 1000, "bytesDone": 400, "rateNow": 2000000, "rateAvg": 1900000,
                       "etaSeconds": 300, "drops": 0, "startedAt": "2026-11-28T14:10:00+00:00",
                       "at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}, f)
        _sf_busy = api("/api/starfront/pull", {"project": "all"}, url=URLS)
        _sf_live_state = (api("/api/state", url=URLS).get("starfront") or {}).get("live") or {}
        _sf_stop1 = api("/api/starfront/stop", {}, url=URLS)
        _sf_flag = os.path.exists(os.path.join(envs.state, "starfront-stop"))
        for _f in (_sf_live, os.path.join(envs.state, "starfront-stop")):
            if os.path.exists(_f):
                os.remove(_f)
        check("SF page: while a pull runs (its live file, its process alive) /api/state.starfront carries it for the bar, a second "
              "Pull is refused ('A pull is already running (M 45). Wait for it, or stop it first.'), and Stop writes the flag the pull obeys; with nothing running, "
              "Stop says so and writes nothing",
              _sf_stop0.get("ok") is False and "Nothing is being pulled" in str(_sf_stop0.get("error"))
              and _sf_live_state.get("running") is True and _sf_live_state.get("filesDone") == 4
              and _sf_busy.get("started") is False and "A pull is already running (M 45). Wait for it, or stop it first." in str(_sf_busy.get("error"))
              and _sf_stop1.get("ok") is True and _sf_flag,
              json.dumps([_sf_stop0, _sf_busy, _sf_stop1, _sf_live_state])[:900])
        # ── 1.11.5: the roof, read on demand ──
        _sfr_n0 = len(teh.os_calls(envs.root, "starfront-roof"))
        _sfr_no = _sfp_raw("/api/starfront/roof", body={}, token=False)[0]
        _sfr1 = api("/api/starfront/roof", {}, url=URLS)
        _sfr2 = api("/api/starfront/roof", {}, url=URLS)
        _sfr_calls = teh.os_calls(envs.root, "starfront-roof")[_sfr_n0:]
        _sfr_doc = api("/api/starfront/page", url=URLS)
        check("SF page (1.11.5): 'Check now' reads the roof as its own short process (--starfront-roof; recorded in test mode), "
              "needs the panel's token, and a second ask within 45 seconds starts nothing ('a moment ago'); the page's document "
              "carries the sky (the place, its zone, the roof, its spans, the nights) and says pulls do not wait for the roof",
              _sfr_no == 403 and _sfr1.get("started") is True and _sfr2.get("started") is False and _sfr2.get("soon") is True
              and "_status" not in _sfr2 and len(_sfr_calls) == 1 and _sfr_calls[0]["argv"][-1] == "--starfront-roof"
              and isinstance(_sfr_doc.get("sky"), dict) and _sfr_doc["sky"].get("place") == "Rockwood, Texas"
              and _sfr_doc["sky"].get("tz") == "America/Chicago" and isinstance(_sfr_doc["sky"].get("spans"), list)
              and isinstance(_sfr_doc["sky"].get("nights"), list) and _sfr_doc.get("waitForRoof") is False,
              json.dumps([_sfr_no, _sfr1, _sfr2, _sfr_calls, _sfr_doc.get("sky")])[:1200])
        # ── 1.11.4: Pull anyway, and file and check ──
        _sfa_n0 = len(teh.os_calls(envs.root, "starfront-pull"))
        _sfa_bad = [_sfp_raw("/api/starfront/file-and-check", body={}, token=False)[0],
                    _sfp_raw("/api/starfront/pull", body={"project": "all", "ignoreRoof": "yes"})[0],
                    _sfp_raw("/api/starfront/pull", body={"project": "all", "evenIfBusy": 1})[0]]
        _sfa_none = len(teh.os_calls(envs.root, "starfront-pull")) - _sfa_n0
        _sfa1 = api("/api/starfront/pull", {"project": "all", "ignoreRoof": True, "evenIfBusy": True}, url=URLS)
        _sfa_ov = json.load(open(os.path.join(envs.state, "starfront-roof-override.json"), encoding="utf-8"))
        api("/api/starfront/ignore-roof", {"on": False}, url=URLS)
        _sfa2 = api("/api/starfront/pull", {"project": "all", "evenIfBusy": True}, url=URLS)
        _sfa_ov2 = json.load(open(os.path.join(envs.state, "starfront-roof-override.json"), encoding="utf-8"))
        _sfa3 = api("/api/starfront/file-and-check", {}, url=URLS)
        _sfa_calls = teh.os_calls(envs.root, "starfront-pull")[_sfa_n0:]
        with open(_sf_live, "w", encoding="utf-8") as f:
            json.dump({"running": True, "pid": os.getpid(), "kind": "archive", "project": "the archive", "stage": "reading-back",
                       "files": 40, "filesDone": 10, "at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}, f)
        _sfa_busy = [api("/api/starfront/pull", {"project": "all"}, url=URLS), api("/api/starfront/file-and-check", {}, url=URLS)]
        os.remove(_sf_live)
        check("SF page: 'Pull anyway' starts the pull with the roof wait switched off until midnight and --even-if-busy "
              "(after a refusal for the telescope alone: --even-if-busy only, the roof wait untouched); 'File on the archive "
              "and check it now' starts the engine's --file-and-check as its own process; both need the panel's token and "
              "true/false flags; while the archive is being filed and checked neither a pull nor a second one starts, in words",
              _sfa_bad == [403, 400, 400] and _sfa_none == 0
              and _sfa1.get("started") is True and _sfa_ov.get("until") and "roof wait off until midnight" in str(_sfa1.get("words"))
              and _sfa2.get("started") is True and _sfa_ov2.get("until") is None
              and _sfa3.get("started") is True and "filing and checking on the archive" in str(_sfa3.get("words"))
              and [_sfargv(c_["argv"])[-3:] for c_ in _sfa_calls[:2]] == [["--starfront-pull", "all", "--even-if-busy"]] * 2
              and _sfargv(_sfa_calls[2]["argv"])[-1] == "--file-and-check"
              and all(b_.get("started") is False and "The archive is being filed and checked" in str(b_.get("error")) for b_ in _sfa_busy),
              json.dumps([_sfa_bad, _sfa1, _sfa2, _sfa3, _sfa_ov, _sfa_calls, _sfa_busy])[:1500])
        _sfo1 = api("/api/starfront/ignore-roof", {"on": True}, url=URLS)
        _sfo_f1 = json.load(open(os.path.join(envs.state, "starfront-roof-override.json"), encoding="utf-8"))
        _sfo2 = api("/api/starfront/ignore-roof", {"on": False}, url=URLS)
        _sfo_f2 = json.load(open(os.path.join(envs.state, "starfront-roof-override.json"), encoding="utf-8"))
        check("SF page: 'Pull even if the roof is open (today only)' switches the roof check off until midnight, in the page's own words "
              "(no command line; and that a pull is still refused while the telescope is saving frames), and 'Wait for a closed roof "
              "again' ends it",
              _sfo1.get("ok") is True and "Pulls no longer wait for the roof, until midnight tonight" in str(_sfo1.get("words"))
              and "still refused while the telescope has saved a frame" in str(_sfo1.get("words")) and "--starfront" not in str(_sfo1.get("words"))
              and _sfo_f1.get("until") and _sfo2.get("ok") is True and _sfo2.get("words") == "Pulls wait for a closed roof again."
              and _sfo_f2.get("until") is None,
              json.dumps([_sfo1, _sfo2, _sfo_f1, _sfo_f2])[:700])
        if _node:
            _cnm = re.search(r"// <sfpage>(.*?)// </sfpage>", _sfp_html, re.S)
            _cn_js = (_cnm.group(1) if _cnm else "") + r"""
const now=Date.parse("2026-12-01T12:00:00");
const run={job:{id:"=== a",what:"Scan now (from the panel)",kind:"scan",startedAt:now-75000,endedAt:null,ended:null,ok:null},running:true,
  lines:["▸ Listing","  [3/12] M 1_sub: 219 files (1,204 so far)","<img src=x onerror=alert(1)>"],count:3,
  progress:{done:3,total:12,label:"M 1_sub: 219 files (1,204 so far)",pct:25}};
const done={job:{id:"=== b",what:"The pull of M 1 (from the panel)",kind:"pull",startedAt:now-600000,endedAt:now-60000,ended:"finished",ok:true},running:false,lines:["✓ done"],count:1};
const bad={job:{id:"=== c",what:"the sunrise pull",kind:"pull",startedAt:now-600000,endedAt:null,ended:"ended without saying how",ok:false},running:false,lines:["✗ x"],count:1};
const doc={camera:"ZWO Seestar S50 Pro (Starfront)",building:15,scan:{at:"2026-11-28T14:05:00+00:00",fresh:true,storage:{}},projects:[],summary:{}};
console.log(JSON.stringify({run:sfConParts(run,now), done:sfConParts(done,now), bad:sfConParts(bad,now), none:sfConParts(null,now),
  html:sfConLinesHtml(run.lines), order:sfConLinesHtml(["first line","newest line"]), page:sfPageHtml(doc,{scanning:true}), page2:sfPageHtml(doc,{})}));
"""
            _cn_r = subprocess.run([_node, "-e", _cn_js], capture_output=True, text=True, timeout=30)
            try:
                _cn_o = json.loads(_cn_r.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                _cn_o = {}
            check("CN the terminal's words, rendered in node: a running job shows a busy dot, 'running 1 min 15 s · "
                  "started …', a bar at 25% with '3 of 12' and its step; a finished one 'Last: …', 'finished · … · took "
                  "9 min 0 s' and a green dot; one that ended without a word a red dot; none yet says what will show "
                  "there; each line is escaped and coloured by its mark, the newest first (1.14.2); the page has the slot, and Scan now says "
                  "'Scanning…' and is off while a scan runs",
                  _cn_o.get("run", {}).get("dot") == "busy" and _cn_o["run"]["when"].startswith("running 1 min 15 s · started ")
                  and _cn_o["run"]["bar"] == {"pct": 25, "label": "M 1_sub: 219 files (1,204 so far)", "nums": "3 of 12"}
                  and _cn_o["done"]["what"] == "Last: The pull of M 1 (from the panel)" and _cn_o["done"]["dot"] == "fresh"
                  and _cn_o["done"]["when"].startswith("finished · ") and _cn_o["done"]["when"].endswith(" · took 9 min 0 s")
                  and _cn_o["done"]["bar"] is None and _cn_o["bad"]["dot"] == "bad"
                  and _cn_o["none"]["what"] == "Nothing has run here yet"
                  and '<div class="cl hd">▸ Listing</div>' in _cn_o["html"] and '<div class="cl st">' in _cn_o["html"]
                  and "<img" not in _cn_o["html"] and "&lt;img" in _cn_o["html"]
                  and 0 <= _cn_o.get("order", "").find("newest line") < _cn_o.get("order", "").find("first line")
                  and 'id="sfConSlot"' in _cn_o["page"] and "Scanning…</button>" in _cn_o["page"]
                  and 'data-sf="scan" class="primary" disabled' not in _cn_o["page2"] and ">Scan now</button>" in _cn_o["page2"],
                  (_cn_r.stderr[-500:] + json.dumps(_cn_o)[:1500]))
            _sfm = re.search(r"// <sfpage>(.*?)// </sfpage>", _sfp_html, re.S)
            _sfg = re.search(r"// <sfglue>(.*?)// </sfglue>", _sfp_html, re.S)
            _sf_fix = {"schema": "starfront-page/2", "camera": "ZWO Seestar S50 Pro (Starfront)", "building": 15, "canPull": True, "haveIndex": True,
                       "scan": {"at": "2026-11-28T14:05:00+00:00", "fresh": True,
                                "storage": {"usedGb": 82.0, "freeGb": 29.5, "totalGb": 111.5, "fullInNights": 3},
                                "changes": {"known": True, "gone": [{"project": "M 42", "home": False, "lost": 361}],
                                            "thinner": [{"project": "Helix", "goneFits": 832, "home": True}], "new": [{"project": "M 81"}]}},
                       "summary": {"safe": 1, "safeGb": 14.0, "todo": 1, "todoGb": 19.2, "waiting": 0, "lost": 2},
                       "tunnel": {"lastOk": "2026-11-28T14:05:00+00:00"}, "roof": {"state": "closed", "closedHours": 3.1, "at": "2026-11-28T14:02:00+00:00"},
                       "override": None, "sourceCheck": "later", "device": "darklibrary of 0 files, 111.5 GB",
                       "live": {"running": False, "at": "2026-11-28T13:00:00+00:00", "last": {"project": "Helix", "ok": True, "words": "pulled and verified"}},
                       "pulls": [{"at": "2026-11-27T15:40:00+00:00", "project": "M 31_mosaic", "files": 111, "bytes": 1.9e9, "rate": 2.3e6, "drops": 2,
                                  "problems": 0, "stopped": False, "check": "later"},
                                 {"at": "2026-11-27T08:41:00+00:00", "project": "M 31_mosaic", "files": 1093, "bytes": 18.4e9, "rate": 1.9e6, "drops": 42,
                                  "problems": 112, "stopped": False, "check": "done", "roofOverride": True},
                                 {"at": "2026-11-26T20:00:00+00:00", "project": "M 44", "stopped": True, "byUser": True}],
                       "projects": [{"name": "Helix", "display": "Helix Nebula (NGC 7293)",
                                     "onSeestar": {"files": 838, "gb": 14.0, "notHome": 0, "notHomeGb": 0, "hours": 6.9, "targetHours": 20},
                                     "home": 838, "shipped": 838, "verified": 838, "verdict": "safe", "words": "Safe to delete in the Seestar app",
                                     "action": None, "note": "not read a second time from the telescope"},
                                    {"name": "NGC 2244 Satellite Cluster_mosaic", "onSeestar": {"files": 1154, "gb": 19.2, "notHome": 1154, "notHomeGb": 19.2},
                                     "home": 0, "shipped": 0, "verified": 0, "verdict": "not-pulled", "words": "Not pulled yet", "action": "pull", "lost": 2},
                                    {"name": "M 31_mosaic", "onSeestar": {"files": 1205, "gb": 20.3, "notHome": 0, "notHomeGb": 0}, "home": 1205, "shipped": 1205,
                                     "verified": 1205, "verdict": "check", "words": "1 copy did not match the telescope. Look before deleting anything",
                                     "action": "check"},
                                    {"name": "<script>", "onSeestar": None, "home": 3, "shipped": 3, "verified": 1, "verdict": "gone", "words": "No longer on the Seestar"}]}
            _sf_live_fix = {"running": True, "project": "M 31_mosaic", "index": 5, "of": 6, "stage": "copying", "files": 1204, "filesDone": 812,
                            "bytes": 20.3e9, "bytesDone": 13.9e9, "rateNow": 2.1e6, "rateAvg": 1.9e6, "etaSeconds": 3300, "drops": 0,
                            "startedAt": "2026-11-28T14:10:00+00:00", "at": "2026-11-28T14:40:00+00:00"}
            _sf_run_fix = {**_sf_fix, "live": _sf_live_fix}
            _sf_stale_fix = {**_sf_fix, "scan": {**_sf_fix["scan"], "fresh": False}, "deviceMismatchAt": None,
                             "summary": {"safe": 0, "todo": 0, "waiting": 1, "lost": 0},
                             "override": {"until": "2026-11-28T23:59:00+00:00"},
                             "projects": [{**_sf_fix["projects"][0], "verdict": "stale", "action": "scan",
                                           "words": "Home and read back on the archive. Scan again before deleting"}]}
            # 29 Nov 2026: the morning after the update, nothing counted file by file yet
            _sf_unc_fix = {**_sf_fix, "haveIndex": False, "summary": {"safe": 0, "todo": 0, "waiting": 0, "uncounted": 2, "lost": 0},
                           "projects": [{"name": "IC 1805_mosaic", "onSeestar": {"files": 1629, "gb": 27.1, "notHome": None, "notHomeGb": 0},
                                         "home": 0, "shipped": 0, "verified": 0, "verdict": "uncounted", "action": None,
                                         "words": "Pulled before. Not counted file by file yet: the next pull or archive copy (09:30 and 21:30) counts it"},
                                        {"name": "M 31_mosaic", "onSeestar": None, "home": 0, "shipped": 0, "verified": 0, "verdict": "gone",
                                         "words": "No longer on the Seestar · 1,208 files were pulled; not counted file by file yet (the next pull or archive copy counts them)"}]}
            # 1.11.5: the roof, live. 04:10:30 UTC on 29 Nov = 22:10:30 on the 28th in Rockwood
            _sky_now = 1795925430000
            _sf_sky = {"place": "Rockwood, Texas", "tz": "America/Chicago", "building": 15, "from": "2026-11-28T04:10:30+00:00",
                       "to": "2026-11-29T04:10:30+00:00", "night": True, "sunAltitude": -40.0,
                       "next": {"kind": "sunrise", "at": "2026-11-29T13:12:00+00:00"},
                       "nights": [{"from": "2026-11-28T04:10:30+00:00", "to": "2026-11-28T13:11:00+00:00"},
                                  {"from": "2026-11-28T23:38:00+00:00", "to": "2026-11-29T04:10:30+00:00"}],
                       "roof": {"state": "open", "at": "2026-11-29T04:08:00+00:00", "since": "2026-11-29T00:21:00+00:00"},
                       "spans": [{"from": "2026-11-28T04:10:30+00:00", "to": "2026-11-28T12:40:00+00:00", "state": "open"},
                                 {"from": "2026-11-28T12:40:00+00:00", "to": "2026-11-29T00:21:00+00:00", "state": "closed"},
                                 {"from": "2026-11-29T00:21:00+00:00", "to": "2026-11-29T04:10:30+00:00", "state": "open"}],
                       "waitForRoof": False}
            _sf_sky_fix = {**_sf_fix, "sky": _sf_sky, "waitForRoof": False, "live": _sf_live_fix}
            _sf_glue_js = r"""
const els={}, calls=[], timers=[];
function mkEl(id){ if(!els[id]) els[id]={id, style:{}, dataset:{}, hidden:false, textContent:"", _h:"", sets:0, attrs:{}, kids:{},
  set innerHTML(v){ this._h=v; this.sets++; }, get innerHTML(){ return this._h; },
  setAttribute(k,v){ this.attrs[k]=v; }, querySelector(q){ return this.kids[q]||null; }, firstElementChild:null}; return els[id]; }
const $=q=>mkEl(q);
let NOW=1.8e12; Date.now=()=>NOW;
const setTimeout=(f,ms)=>{ timers.push(ms); return 1; }, clearTimeout=()=>{};
let API={}, FAIL=false;
async function api(path, body){ calls.push([path, body||null]); if(FAIL) throw new Error("down"); return JSON.parse(JSON.stringify(API[path]||{})); }
async function startOp(path, body){ calls.push([path, body||null]); return {started:true}; }
"""
            _sf_glue_drive = r"""
(async()=>{
  const out={};
  const doc=__RUN__, live=doc.live, sf={live, scannedAt:"a"};
  API["/api/starfront/page"]=doc; API["/api/starfront/pull"]={started:true, words:"Started the pull of every project."};
  API["/api/starfront/stop"]={ok:true, words:"The pull stops after the files on their way."};
  $("#tab-starfront").style.display="";
  // 1. the first tick draws the page once
  sfTick(sf, {status:"idle"}); await null; await null; await null;
  const page=$("#sfPage"); out.firstDraw=page.sets;
  // the live box as the browser would have built it
  const fill={style:{}}, bar={attrs:{}, setAttribute(k,v){this.attrs[k]=v;}, querySelector(){ return fill; }};
  const box=$("#sfLiveBox"); box.firstElementChild={dataset:{key:sfLiveParts(live).key}}; box.kids["#sfLiveMeter .sfmeter"]=bar;
  // 2. sixty seconds of ticks with the numbers moving: the box is never redrawn, only its bar and numbers change
  for(let i=1;i<=28;i++){ NOW+=1000; sf.live={...live, filesDone:812+i, bytesDone:13.9e9+i*1e8, at:"2026-11-28T14:41:00+00:00"}; sfTick(sf, {status:"idle"}); await null; }
  out.afterTicks=page.sets; out.nums=$("#sfLiveNums").textContent; out.pct=$("#sfLivePct").textContent; out.fill=fill.style.width; out.now=bar.attrs["aria-valuenow"];
  // 3. two clicks on Stop before the answer comes back send one request, and the page says it is stopping
  const b={disabled:false}; const n0=calls.length;
  const p1=sfAct(b,"stop"), p2=sfAct(b,"stop"); await p1; await p2;
  out.stopCalls=calls.slice(n0).filter(c=>c[0]==="/api/starfront/stop").length; out.stopBtn=b.disabled; out.toastStop=$("#sfToast").textContent;
  await loadStarfront(true); out.stoppingShown=page.innerHTML.includes("Stopping after the files on their way") && !page.innerHTML.includes('data-sf="stop"');
  // 4. a stage change (a new key) redraws
  const s0=page.sets; NOW+=1000; sf.live={...live, stage:"shipping"}; sfTick(sf, {status:"idle"}); await null; await null; await null; out.redrawOnStage=page.sets>s0;
  // 5. the panel gone: a click says so instead of nothing
  FAIL=true; const b2={disabled:false}; await sfAct(b2,"pull-all"); out.toastDown=$("#sfToast").textContent; FAIL=false;
  // 6. a scan that ends (here: failed) is reported on this page, in the engine's words
  const b3={disabled:false}; await sfAct(b3,"scan"); out.toastScan=$("#sfToast").textContent;
  NOW+=1000; sfTick(sf, {status:"idle", lastResult:"old words"}); await null; out.tooSoon=$("#sfToast").textContent;
  NOW+=3000; sfTick(sf, {status:"idle", lastResult:"The scan did not finish: the tunnel is down."}); await null; await null; out.toastScanEnd=$("#sfToast").textContent;
  // 7. the tab hidden without Starfront, and nothing fetched while another tab is open
  $("#tab-starfront").style.display="none"; const c0=calls.length; NOW+=60000; sfTick(sf, {status:"idle"}); await null; out.quietWhenClosed=calls.length===c0;
  sfTick(null, {}); out.tabHidden=$("#tabBtnStarfront").hidden;
  // 8. (1.11.5) the clocks tick, and the page reads the roof by itself when its reading is over five minutes old
  $("#tab-starfront").style.display="";
  SFDOC={canPull:true, sky:__SKY__}; const base=Date.parse("2026-11-29T04:10:30Z"); NOW=base; API["/api/starfront/roof"]={started:true};
  const r0=calls.filter(c=>c[0]==="/api/starfront/roof").length;
  sfClockTick(); out.clockSite=$("#sfClockSite").textContent; out.roofFor=$("#sfRoofFor").textContent; out.chk=$("#sfRoofChk").textContent;
  out.noAskYet=calls.filter(c=>c[0]==="/api/starfront/roof").length-r0;
  NOW=base+1000; sfClockTick(); out.clockSite2=$("#sfClockSite").textContent;
  NOW=base+4*60000; sfClockTick(); await null; await null; out.chkLater=$("#sfRoofChk").textContent;
  out.askedAt7min=calls.filter(c=>c[0]==="/api/starfront/roof").length-r0;
  out.checkingText=$("#sfRoofChk").textContent===out.chkLater?"same":$("#sfRoofChk").textContent;
  NOW=base+4*60000+2000; sfClockTick(); await null; out.checking=$("#sfRoofChk").textContent; out.dot=$("#sfRoofDot").className;
  out.askedOnce=calls.filter(c=>c[0]==="/api/starfront/roof").length-r0;
  NOW=base+5*60000; SFDOC.sky.roof.at="2026-11-29T04:15:20Z"; sfClockTick(); await null; out.afterNew=$("#sfRoofChk").textContent;
  out.askedStillOnce=calls.filter(c=>c[0]==="/api/starfront/roof").length-r0;
  $("#tab-starfront").style.display="none"; NOW=base+30*60000; sfClockTick(); await null;
  out.quietClosedTab=calls.filter(c=>c[0]==="/api/starfront/roof").length-r0;
  console.log(JSON.stringify(out));
})();
"""
            _sfn = node_script(_node, (_sfm.group(1) if _sfm else "") + "\nconsole.log(JSON.stringify({page: sfPageHtml(" + json.dumps(_sf_fix)
                               + "), running: sfPageHtml(" + json.dumps(_sf_run_fix) + "), stale: sfPageHtml(" + json.dumps(_sf_stale_fix)
                               + "), first: sfPageHtml(" + json.dumps({"schema": "starfront-page/2", "canPull": True, "scan": None, "projects": [], "pulls": [],
                                                                    "live": {"running": False}, "summary": {}})
                               + "), wrong: sfPageHtml(" + json.dumps({**_sf_fix, "deviceMismatchAt": "2026-11-28T14:05:00+00:00"})
                               + "), uncounted: sfPageHtml(" + json.dumps(_sf_unc_fix)
                               + "), sky: sfPageHtml(" + json.dumps(_sf_sky_fix) + ", {now: " + str(_sky_now) + "}"
                               + "), skyClosed: sfSkyHtml(" + json.dumps({"canPull": False, "sky": {**_sf_sky, "night": False, "waitForRoof": True, "roof": {"state": "closed", "at": "2026-11-29T03:00:00+00:00", "since": "2026-11-28T12:40:00+00:00"}}}) + ", " + str(_sky_now) + ", false"
                               + "), skyUnread: sfSkyHtml(" + json.dumps({"canPull": True, "sky": {**_sf_sky, "roof": {"state": "unknown", "at": None, "since": None, "why": "the roof file could not be read"}}}) + ", " + str(_sky_now) + ", true"
                               + "), live: sfLiveHtml(" + json.dumps(_sf_live_fix) + ", true, ''), listing: sfLiveHtml({running:true,project:'M 44',stage:'listing',listed:4210}, true, ''),"
                               + " shipping: sfLiveHtml({running:true,project:'M 44',stage:'shipping'}, true, ''),"
                               + " ended: sfLiveHtml({running:false,ended:'The pull ended without saying how. Look at the log.'}, true, '', {todo:1,hasScan:true}),"
                               + " mac: sfLiveHtml({running:false}, false, 'Pulls run on the Windows PC.', {todo:1,hasScan:true}),"
                               + " roofStop: sfLiveHtml({running:false,at:'2026-11-29T07:40:00Z',last:{project:'M 44',ok:false,refusedFor:'roof',words:'stopped at M 44: the B15 roof is open.'}}, true, '', {todo:2,hasScan:true}),"
                               + " busyStop: sfLiveHtml({running:false,at:'2026-11-29T08:15:00Z',last:{project:'M 44',ok:false,refusedFor:'busy',words:'stopped at M 44: the telescope saved a frame 78 minutes ago'}}, true, '', {todo:2,hasScan:true}),"
                               + " allHome: sfLiveHtml({running:false}, true, '', {todo:0,hasScan:true}),"
                               + " arch1: sfLiveHtml({running:true,kind:'archive',project:'the archive',stage:'shipping'}, true, ''),"
                               + " arch2: sfLiveHtml({running:true,kind:'archive',project:'the archive',stage:'reading-back',files:1820,filesDone:455}, true, ''),"
                               + " arch3: sfLiveHtml({running:true,kind:'archive',project:'the archive',stage:'marking'}, true, ''),"
                               + " archEnd: sfLiveHtml({running:false,at:'2026-11-29T09:00:00Z',last:{kind:'archive',ok:true,words:'Filed and checked on the archive: 1,820 copies read back and passed'}}, true, '', {todo:0,hasScan:true}),"
                               + " err: sfPageHtml({error: 'x <b>'})}));\n", timeout=60)
            try:
                _sfo = json.loads(_sfn.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                _sfo = {"error": _sfn.stdout[-400:] + _sfn.stderr[-400:]}
            _pg = _sfo.get("page", "")
            check("SF page: the page draws (in node, the served code): the header with the tunnel, 'Roof closed for 3.1 h', the storage bar "
                  "and the changes since the last look in plain words; frames deleted before they came home are said in red, at the top "
                  "and on the project; three tiles count what is safe, what is not home and what is being checked; a project safe to "
                  "delete says so with its note; one not pulled has a Pull button; one with a mismatch has no green tick; 'Read again "
                  "from the telescope' only where files are home; recent pulls say how each ended; names are escaped; no 'undefined', "
                  "no long dash",
                  _sfm is not None and "Roof closed for 3.1 h" in _pg and "29.5 GB free of 111.5 GB" in _pg and "full in about 3 nights" in _pg
                  and "M 42 is no longer there" in _pg and "832 subs gone from Helix" in _pg and "new: M 81" in _pg
                  and "Deleted from the telescope before they came home: 361 frames of M 42." in _pg
                  and "2 frames were deleted from the telescope before they came home" in _pg
                  and "<b>1 safe to delete</b><span>frees 14.0 GB on the Seestar" in _pg and "<b>1 not home yet</b><span>19.2 GB only on the Seestar: do not delete" in _pg
                  and "<b>0 home, still being checked</b>" in _pg
                  and 'sfverdict safe">Safe to delete in the Seestar app</span><div class="sub">not read a second time from the telescope' in _pg
                  and 'data-sf="pull" data-p="NGC%202244%20Satellite%20Cluster_mosaic"' in _pg and _pg.count('data-sf="check"') == 2
                  and _pg.count("read back ✓") == 1 and '<tr class="v-check">' in _pg
                  and 'data-sf="pull-all"' in _pg and "Nothing is running" in _pg and "pulled and verified" in _pg
                  and "111 files · 1.9 GB" in _pg and "2 connection drops" in _pg and "112 files with problems" in _pg and "the roof check was off" in _pg
                  and "Stopped by you" in _pg and "Clean" in _pg and "second read left for later" in _pg
                  and "dark library of 0 files" in _pg and "Nothing on this page deletes anything" in _pg
                  and "&lt;script&gt;" in _pg and "<script>" not in _pg and "undefined" not in _pg and "NaN" not in _pg and "—" not in _pg,
                  json.dumps(_sfo)[:2500])
            _rn, _stl = _sfo.get("running", ""), _sfo.get("stale", "")
            check("SF page: while a pull runs nothing else can be started from the page (no Pull, no 'Read again', Scan greyed) and Stop "
                  "is there; with an old look at the telescope the page says 'Scan again before deleting anything', the project's own "
                  "button is Scan now, Scan is the main button and no tile counts it safe; with the roof check off there is a banner "
                  "and its one button; before the first scan the page says to press Scan now and offers no Pull; a different device at "
                  "the address is an alert",
                  _rn.count('data-sf="stop"') == 1 and 'data-sf="pull"' not in _rn and 'data-sf="check"' not in _rn and 'data-sf="pull-all"' not in _rn
                  and 'data-sf="scan" disabled' in _rn
                  and "Scan again before deleting anything" in _stl and 'data-sf="scan" class="primary"' in _stl and _stl.count('data-sf="scan"') == 2
                  and "<b>0 safe to delete</b>" in _stl and 'sfverdict stale"' in _stl
                  and "Pulls are not waiting for the roof" in _stl and 'data-sf="roof-on"' in _stl and 'data-sf="roof-off"' not in _stl
                  and 'data-sf="roof-off"' in _pg
                  and "press Scan now" in _sfo.get("first", "") and 'data-sf="pull-all"' not in _sfo.get("first", "") and "sftiles" not in _sfo.get("first", "")
                  and 'role="alert">A different device answered' in _sfo.get("wrong", ""),
                  json.dumps({k_: _sfo.get(k_) for k_ in ("running", "stale", "first")})[:2500])
            _unc = _sfo.get("uncounted", "")
            check("SF page: before anything is counted file by file (29 Nov 2026: the page said '0 not home yet · Everything the "
                  "last scan saw is home' with a night's frames on the telescope) the page says it has not counted yet, shows no "
                  "tiles and no '0 not home', never says everything is home, and offers Pull everything",
                  "This page has not counted your files yet" in _unc and "sftiles" not in _unc and "not home yet</b>" not in _unc
                  and "Everything the last scan saw is home" not in _unc and 'class="primary" data-sf="pull-all"' in _unc
                  and 'sfverdict uncounted">Pulled before. Not counted file by file yet' in _unc and "never brought" not in _unc
                  and _unc.count('<span class="sfmuted">not counted yet</span>') == 4 and '<span class="sfmuted">none</span>' not in _unc
                  and ".sfverdict.uncounted" in _sfp_html,
                  _unc[:1500])
            _lv = _sfo.get("live", "")
            check("SF page: the live box while a pull runs: 'Pulling now · M 31_mosaic · project 5 of 6', Copying, a bar at 68%, files, GB, "
                  "the speeds, about 55 min left, connection drops, and 'Stop the pull'; while it lists the telescope, and while it files "
                  "into the archive, the bar is a moving stripe that claims no per cent; a pull that died says so; on the Mac the box says "
                  "why there is no button",
                  "Pulling now · M 31_mosaic · project 5 of 6" in _lv and ">Copying<" in _lv and 'aria-valuenow="68"' in _lv and "812 of 1,204 files" in _lv
                  and "13.9 GB of 20.3 GB" in _lv and "2.1 MB/s now, 1.9 MB/s average" in _lv and "about 55 min left" in _lv
                  and "0 connection drops" in _lv and 'data-sf="stop"' in _lv and ">Stop the pull<" in _lv
                  and "4,210 files found so far" in _sfo.get("listing", "") and "aria-valuenow" not in _sfo.get("listing", "") and " busy" in _sfo.get("listing", "")
                  and "Filing into the archive on E:" in _sfo.get("shipping", "") and "aria-valuenow" not in _sfo.get("shipping", "")
                  and "ended without saying how" in _sfo.get("ended", "") and 'data-sf="pull-all"' in _sfo.get("ended", "")
                  and "Pulls run on the Windows PC." in _sfo.get("mac", "") and "data-sf" not in _sfo.get("mac", "")
                  and "x &lt;b&gt;" in _sfo.get("err", ""),
                  json.dumps(_sfo)[:1500])
            _sk, _skc, _sku = _sfo.get("sky", ""), _sfo.get("skyClosed", ""), _sfo.get("skyUnread", "")
            check("SF page (1.11.5): the roof, live, at the top of the page: OPEN in big letters, for how long and since when in "
                  "the site's own time ('for 3 h 49 min · since 18:21 there'), when it was last checked ('checked 3 min ago', a "
                  "green pulse while fresh) with Check now; the little observatory drawn open under a night sky; a clock for "
                  "Rockwood, Texas (22:10:30, Sat 28 Nov, night, sunrise at 07:12 there) and one for here; a 24-hour strip of "
                  "open and closed spans with the nights under it and the site's hours along it; 'Pulls run whatever the roof "
                  "says', and no roof-wait switch; a pull under an open roof says it may be slow. A closed roof by day reads "
                  "CLOSED with an amber dot when the reading is over ten minutes old; an unread roof says so and why",
                  '<div class="card sfsky night roof-open" id="sfSky">' in _sk and 'id="sfRoofState">OPEN<' in _sk
                  and "for 3 h 49 min · since 18:21 there" in _sk and ">checked 3 min ago<" in _sk and 'class="sfpulse fresh"' in _sk
                  and 'data-sf="roof-check"' in _sk and 'class="sfroofart open"' in _sk
                  and ">Rockwood, Texas<" in _sk and 'id="sfClockSite">22:10:30<' in _sk and 'id="sfClockSiteD">Sat 28 Nov</span> · night' in _sk
                  and "sunrise at 07:12 there" in _sk and 'id="sfClockHere">' in _sk
                  and _sk.count('<i class="open"') == 2 and _sk.count('<i class="closed"') == 1 and _sk.count('<i class="n"') == 2
                  and ">00:00<" in _sk and ">06:00<" in _sk and ">12:00<" in _sk and 'class="now"' in _sk
                  and "Pulls run whatever the roof says." in _sk and 'data-sf="roof-off"' not in _sk and "Pulls wait for a closed roof." not in _sk
                  and "The roof is open, so the telescope may be working: this pull may be slower than usual." in _sk
                  and _sk.index('id="sfSky"') < _sk.index("Seestar S50 Pro in Texas")
                  and 'class="card sfsky day roof-closed"' in _skc and ">CLOSED<" in _skc and 'class="sfpulse "' in _skc
                  and "checked 1 h 11 min ago" in _skc and "data-sf" not in _skc and "Pulls wait for a closed roof (your setting)." in _skc
                  and ">NOT READ<" in _sku and "the roof file could not be read" in _sku and "checking now…" in _sku and 'class="sfpulse busy"' in _sku
                  and "undefined" not in _sk + _skc + _sku and "NaN" not in _sk + _skc + _sku,
                  json.dumps([_sk[:2600], _skc[:600], _sku[:600]]))
            _rs, _bs = _sfo.get("roofStop", ""), _sfo.get("busyStop", "")
            check("SF page (1.11.4): buttons for what was typed by hand on 29 Nov 2026. After a pull the roof refused, the reason and "
                  "'Pull anyway' (the roof wait off for today and not waiting for the telescope) sit in the box, and it is the main "
                  "button; after one the telescope's fresh frame refused, 'Pull anyway' (that pull only); 'Pull everything' is always "
                  "there once a scan exists, also when everything is home; 'File on the archive and check it now' is always there; "
                  "the roof wait is a real button ('Turn the roof wait off for today'); none of them on a Mac",
                  'class="primary" data-sf="pull-anyway-roof"' in _rs and "The roof stood in the way of the last pull" in _rs
                  and "roof is open" in _rs and 'class="primary" data-sf="pull-all"' not in _rs and 'data-sf="pull-all"' in _rs
                  and 'class="primary" data-sf="pull-anyway"' in _bs and "saved a frame lately" in _bs and "pull-anyway-roof" not in _bs
                  and 'data-sf="pull-all"' in _sfo.get("allHome", "") and "Everything the last scan saw is home." in _sfo.get("allHome", "")
                  and 'class="primary" data-sf="pull-all"' not in _sfo.get("allHome", "")
                  and all('data-sf="archive"' in _sfo.get(k_, "") and "File on the archive and check it now" in _sfo.get(k_, "")
                          for k_ in ("roofStop", "busyStop", "allHome", "ended"))
                  and ">Turn the roof wait off for today<" in _pg and ">Turn the roof wait back on<" in _stl
                  and "data-sf" not in _sfo.get("mac", ""),
                  json.dumps({k_: _sfo.get(k_) for k_ in ("roofStop", "busyStop", "allHome")})[:2500])
            _a1, _a2, _a3 = _sfo.get("arch1", ""), _sfo.get("arch2", ""), _sfo.get("arch3", "")
            check("SF page (1.11.4): the live box while the archive is filed and checked: 'Filing and checking on the archive', step "
                  "1 of 3 as a moving stripe, step 2 of 3 as a bar with '455 of 1,820 copies read back' at 25%, step 3 of 3; no Stop "
                  "(it ends by itself) and no other button; when it ends the box says 'The last file and check ended … 1,820 copies "
                  "read back and passed' in green",
                  all("Filing and checking on the archive" in a_ and "data-sf" not in a_ and "It ends by itself" in a_ for a_ in (_a1, _a2, _a3))
                  and "Step 1 of 3" in _a1 and "aria-valuenow" not in _a1 and " busy" in _a1
                  and "Step 2 of 3" in _a2 and 'aria-valuenow="25"' in _a2 and "455 of 1,820 copies read back" in _a2
                  and "Step 3 of 3" in _a3
                  and "The last file and check ended" in _sfo.get("archEnd", "") and 'class="sfgood">Filed and checked on the archive: 1,820 copies' in _sfo.get("archEnd", ""),
                  json.dumps({k_: _sfo.get(k_) for k_ in ("arch1", "arch2", "arch3", "archEnd")})[:2500])
            _sfgn = node_script(_node, _sf_glue_js + (_sfm.group(1) if _sfm else "") + (_sfg.group(1) if _sfg else "")
                                + _sf_glue_drive.replace("__RUN__", json.dumps(_sf_run_fix)).replace("__SKY__", json.dumps(_sf_sky)), timeout=60)
            try:
                _sfgo = json.loads(_sfgn.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                _sfgo = {"error": _sfgn.stdout[-600:] + _sfgn.stderr[-900:]}
            check("SF page: the page's own script, driven by a pretend browser (the review of 28 Nov 2026): the page is drawn once and then "
                  "28 seconds of progress change only the bar and the numbers, never the box with Stop in it (a redraw under the mouse lost "
                  "the click); two clicks on Stop send one request, the button greys and the page says it is stopping; a new stage redraws; "
                  "with the importer gone a click says so; a scan's end is reported on this page in the engine's words (not before it can "
                  "have run); nothing is fetched while another tab is open; the tab hides without Starfront. And (1.11.5) every second the clocks "
                  "tick (22:10:30, then 22:10:31 in Rockwood), the roof's 'for 3 h 49 min' and 'checked 3 min ago' are worked out "
                  "again, and once the reading is over five minutes old the page asks for a new one by itself, once ('checking "
                  "now…', a blue pulse), says 'checked just now' when it lands, and asks nothing while another tab is open",
                  _sfg is not None and _sfgo.get("firstDraw") == 1 and _sfgo.get("afterTicks") == 1
                  and "840 of 1,204 files" in str(_sfgo.get("nums")) and _sfgo.get("pct") == "82%" and _sfgo.get("fill") == "82.3%" and _sfgo.get("now") == 82
                  and _sfgo.get("stopCalls") == 1 and _sfgo.get("stopBtn") is True and "stops after the files on their way" in str(_sfgo.get("toastStop"))
                  and _sfgo.get("stoppingShown") is True and _sfgo.get("redrawOnStage") is True
                  and "The importer did not answer" in str(_sfgo.get("toastDown"))
                  and "Looking at the telescope now" in str(_sfgo.get("toastScan")) and "Looking at the telescope now" in str(_sfgo.get("tooSoon"))
                  and _sfgo.get("toastScanEnd") == "The scan did not finish: the tunnel is down."
                  and _sfgo.get("quietWhenClosed") is True and _sfgo.get("tabHidden") is True
                  # 1.11.5: the clocks and the page's own roof check
                  and _sfgo.get("clockSite") == "22:10:30" and _sfgo.get("clockSite2") == "22:10:31"
                  and str(_sfgo.get("roofFor")).startswith("for 3 h 49 min · since 18:21 there") and _sfgo.get("chk") == "checked 3 min ago"
                  and _sfgo.get("noAskYet") == 0 and _sfgo.get("askedAt7min") == 1 and _sfgo.get("checking") == "checking now…"
                  and _sfgo.get("dot") == "sfpulse busy" and _sfgo.get("askedOnce") == 1
                  and _sfgo.get("afterNew") == "checked just now" and _sfgo.get("askedStillOnce") == 1
                  and _sfgo.get("quietClosedTab") == 1,
                  json.dumps(_sfgo)[-1400:])
        else:
            skip("SF page: node is not installed here, so the page's drawing is not checked")
    finally:
        procs.terminate()
        procs.wait(timeout=30)
finally:
    procn.terminate()
    procn.wait(timeout=30)

# ═══════════════ CHAIN OT: two importing computers, one truth (1.7.1) ════════
# The panel on the PC, with the Mac's record on the archive: rows the Mac
# verified are a third state (no clear, no discard from here), the scan card
# names the record and its age, a panel import files into the archive at once
# and says so, the Dashboard shows both computers, and the page's labels come
# from the engine (so the same page is right on both machines).
from datetime import datetime as _otdt, timezone as _ottz
envo = teh.Env("APPOT", asiair=True, seestar=True)
envo.env.update({"ASTRO_SHIP_FOLDER": "pc", "ASTRO_SHIP_LOG": "shipped-pc.jsonl", "ASTRO_MACHINE_ID": "pc"})
for _r in ("ZWO Askar Scopes", "S30P"):
    os.makedirs(os.path.join(envo.archive, _r), exist_ok=True)
_oto_mac = os.path.join(envo.archive, "_verify", "mac"); os.makedirs(_oto_mac, exist_ok=True)
_oto_l1 = envo.add_light("Plan", "M 81", "0001", dt="20261001-220000")   # the Mac's, verified on the archive
_oto_l2 = envo.add_light("Plan", "M 81", "0002", dt="20261001-221000")   # new to both
_oto_a = envo.add_seestar_sub("M 42", "20261001-210000")                 # the Mac's
_oto_b = envo.add_seestar_sub("M 42", "20261001-210500")                 # new
_oto_m33 = [envo.add_seestar_sub("M 33", f"20261002-21{i}000") for i in (0, 1)]   # all the Mac's
def _oto_rel(p, root):
    return os.path.relpath(p, root).replace("\\", "/")
def _oto_row(p, root, **kw):
    r = {"filename": os.path.basename(p), "size": os.path.getsize(p), "sha256": "a" * 64,
         "origin": "import", "verifiedAtImport": True, "archiveVerifiedAt": "2026-10-05T030000"}
    r.update(kw); return r
_oto_files = {_oto_rel(_oto_l1, envo.cam): _oto_row(_oto_l1, envo.cam, target="M 81", sourceType="Plan"),
              _oto_rel(_oto_a, envo.svol): _oto_row(_oto_a, envo.svol, target="M 42", device="seestar",
                                                    camera="ZWO Seestar S30 Pro", sourceType="sub")}
for p in _oto_m33:
    _oto_files[_oto_rel(p, envo.svol)] = _oto_row(p, envo.svol, target="M 33", device="seestar",
                                                  camera="ZWO Seestar S30 Pro", sourceType="sub")
with open(os.path.join(_oto_mac, "ledger-snapshot.json"), "w", encoding="utf-8") as f:
    json.dump({"schema": "ledger-snapshot/1", "machine": "Mac", "machineId": "mac", "machineUid": "mac-uid",
               "at": _otdt.now(_ottz.utc).isoformat(timespec="seconds"), "files": _oto_files,
               "calibration": {}, "library": {}, "discarded": {}, "customNames": {}, "skiplist": [],
               "equipment": {}}, f)
PORTO = int(envo.env["ASTRO_PANEL_PORT"])
URLO = f"http://127.0.0.1:{PORTO}"
proco = start_panel(envo, PORTO)
try:
    own_panel(URLO, envo, proco, "OT the two-computer panel answers with its own instance id")
    pageo = load_token(URLO)
    def wait_o(pred, timeout=90):
        t0 = time.time()
        while time.time() - t0 < timeout:
            st = api("/api/state", url=URLO)
            if pred(st):
                return st
            time.sleep(0.3)
        raise TimeoutError("OT: condition not met; last status " + str(st.get("status")))
    api("/api/scan", {}, url=URLO)
    so = wait_o(lambda st: st["status"] == "idle" and st["scan"])
    rows = {t["name"]: t for t in so["scan"]["targets"]}
    check("OT the scan's rows carry the third state: M 81 one new, one backed up by the Mac (verified on the "
          "archive); M 42 one new, one the Mac's; M 33 nothing new, both the Mac's; the scan names the record",
          rows.get("M 81", {}).get("new") == 1 and rows["M 81"].get("elsewhere") == 1
          and rows["M 81"].get("elsewhereArchived") == 1 and rows["M 81"].get("elsewhereMachine") == "Mac"
          and rows.get("M 42", {}).get("new") == 1 and rows["M 42"].get("elsewhere") == 1
          and rows.get("M 33", {}).get("new") == 0 and rows["M 33"].get("elsewhere") == 2
          and (so["scan"].get("other") or {}).get("machine") == "Mac" and so["scan"].get("elsewhereFiles") == 4
          and so["scan"]["sides"]["hereSide"] == "pc" and so["scan"]["sides"]["there"] == "Mac",
          json.dumps({k: {x: v.get(x) for x in ("new", "elsewhere", "elsewhereArchived", "elsewhereMachine")}
                      for k, v in rows.items()}) + json.dumps(so["scan"].get("other")))
    check("OT the scan's log line counts what the Mac already holds and names its record",
          any("already backed up by the Mac" in ln and "its record from" in ln for ln in so["log"]),
          json.dumps([ln for ln in so["log"] if "Scan:" in ln])[:400])
    check("OT /api/state carries the two computers' names, and the page builds its 'where' labels from them "
          "(no hard-coded Mac/PC), with the third-state pill and 'clear it from the …'",
          so.get("sides", {}).get("there") == "Mac" and "function projWhere(" in pageo
          and "backed up by the ${esc(otherWho(t))}" in pageo and "clear it from the" in pageo
          and "on the ${SIDES.there}" not in pageo and 'pc:"on this PC"' not in pageo,
          json.dumps(so.get("sides")))
    pj = api("/api/projects", url=URLO)
    check("OT /api/projects carries the same names", pj.get("sides", {}).get("hereSide") == "pc", json.dumps(pj.get("sides")))
    with urllib.request.urlopen(URLO + "/dashboard?t=1", timeout=15) as resp:
        dash0 = resp.read().decode()
    check("OT the Dashboard with no ledger here shows the Mac's record and says so",
          "Nothing has been imported on this" in dash0 and "This is the Mac's record" in dash0 and "NoneType" not in dash0,
          dash0[-300:])
    # import the one new Seestar sub: the first import here, filed into the (local) archive at once
    api("/api/import", {"names": ["M 42"]}, url=URLO)
    t0 = time.time()
    while time.time() - t0 < 120:
        st = api("/api/state", url=URLO)
        if st["status"] == "idle":
            break
        if st.get("question"):
            api("/api/answer", {"id": st["question"]["id"], "value": "n"}, url=URLO)
        time.sleep(0.3)
    so = st
    check("OT the first import on this computer names the Mac's record in the log, copies only the new sub, "
          "files into the archive at once and says so, and leaves this computer's record on the archive",
          any("First import on this" in ln and "The Mac's record from" in ln for ln in so["log"])
          and "filed into the archive" in str(so.get("lastResult"))
          and os.path.isfile(os.path.join(envo.archive, "_verify", "pc", "ledger-snapshot.json"))
          and _oto_rel(_oto_b, envo.svol) in json.load(open(os.path.join(envo.state, "ledger.json")))["files"]
          and _oto_rel(_oto_a, envo.svol) not in json.load(open(os.path.join(envo.state, "ledger.json")))["files"],
          json.dumps([so.get("lastResult")] + [ln for ln in so["log"] if "First import" in ln or "already backed up" in ln])[:600])
    with urllib.request.urlopen(URLO + "/dashboard?t=2", timeout=15) as resp:
        dash1 = resp.read().decode()
    check("OT the Dashboard now shows this computer's imports and the Mac's record together",
          "and the Mac's record together" in dash1 and "NoneType" not in dash1, dash1[-300:])
    api("/api/scan", {}, url=URLO)
    so = wait_o(lambda st: st["status"] == "idle" and st["scan"] and st.get("scannedAt"))
    rows = {t["name"]: t for t in so["scan"]["targets"]}
    check("OT after the import M 42 is all backed up (one here, one the Mac's): no new frames, still one 'elsewhere'",
          rows.get("M 42", {}).get("new") == 0 and rows["M 42"].get("elsewhere") == 1, json.dumps(rows.get("M 42")))
    api("/api/discard", {"name": "M 33_sub"}, url=URLO)
    so = wait_o(lambda st: st["status"] == "idle" and st.get("lastResult"))
    check("OT DISCARD of a target the Mac verified is refused from here ('clear it from the Mac'), no card, "
          "nothing leaves the camera",
          str(so.get("lastResult")).startswith("Discard refused") and so.get("question") is None
          and all(os.path.isfile(p) for p in _oto_m33)
          and any("clear it from the Mac" in ln for ln in so["log"]),
          json.dumps([so.get("lastResult")] + [ln for ln in so["log"] if "Mac" in ln][-3:]))
finally:
    proco.terminate()
    proco.wait(timeout=30)

# ═══════════════ CHAIN PR: the panel after the 1.7.1 review (16 Oct) ═════════
# The Mac's panel with a reachable archive on which the PC holds the ship
# lock: the import's banner says the ship didn't finish (not "filed"); a
# request while the importer is busy is answered with why; cross-site GETs
# that act or cost are refused; an application bundle on the archive is never
# opened; bad calDecisions are a 400; the Dashboard is built off the request
# thread and /api/state says when; the page keeps ticks across rescans, polls
# one at a time and takes the two computers' names from /api/projects.
envp = teh.Env("APPPR", asiair=True, seestar=False)
envp.env["ASTRO_SHIP_FOLDER"] = "mac"
_pr_root = os.path.join(envp.archive, "ZWO Askar Scopes")
os.makedirs(_pr_root, exist_ok=True)                       # the archive is reachable
_pr_m81 = envp.add_light("Plan", "M 81", "0001", dt="20261003-220000")
_pr_mys = envp.add_light("Live", "MYSTERY 9", "0001", dt="20261003-230000", focallen=402)  # asks its name
# folders on the archive: a plain one, an application bundle, a bundle in disguise
_pr_plain = os.path.join(_pr_root, "Wizard Nebula (NGC 7380)")
_pr_app = os.path.join(_pr_root, "Evil.APP")
_pr_plist = os.path.join(_pr_root, "Looks Plain")
for _d in (_pr_plain, _pr_app, os.path.join(_pr_plist, "Contents")):
    os.makedirs(_d, exist_ok=True)
with open(os.path.join(_pr_plist, "Contents", "Info.plist"), "w") as f:
    f.write("<plist/>")
# the PC is shipping right now: a live lock (renewed this second, another machine)
_pr_lockdir = os.path.join(envp.archive, "_verify", "lock")
os.makedirs(_pr_lockdir, exist_ok=True)
_pr_now = _otdt.now(_ottz.utc).isoformat(timespec="seconds")
with open(os.path.join(_pr_lockdir, "ship.lock"), "w", encoding="utf-8") as f:
    json.dump({"schema": "ship-lock/1", "machineId": "pc", "machine": "pc-machine-uid", "host": "SKYLARKPC",
               "platform": "windows", "pid": os.getpid(), "op": "ship", "startedAt": _pr_now, "renewedAt": _pr_now}, f)
with open(teh.SCRIPT, encoding="utf-8") as f:
    _pr_engine_reports = "SHIP_AFTER_IMPORT_REPORTS = True" in f.read()
PORTP = int(envp.env["ASTRO_PANEL_PORT"])
URLP = f"http://127.0.0.1:{PORTP}"
procp = start_panel(envp, PORTP)

def _pr_get(path, headers=None):
    """A GET as a browser would send it; (status, body)."""
    req = urllib.request.Request(URLP + path, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")

try:
    own_panel(URLP, envp, procp, "PR the reviewed panel answers with its own instance id")
    pagep = load_token(URLP)
    def wait_p(pred, timeout=90):
        t0 = time.time()
        while time.time() - t0 < timeout:
            st = api("/api/state", url=URLP)
            if pred(st):
                return st
            time.sleep(0.3)
        raise TimeoutError("PR: condition not met; last status " + str(st.get("status")))
    # ── the page (static) ───────────────────────────────────────────────────
    check("PR the page polls one at a time and drops an older answer, keeps ticks and pairing decisions "
          "across rescans, draws a scan that can't be shown as a note, loads the Dashboard frame once and "
          "again only when dashboardAt changes, takes the sides /api/projects gives, reloads the Report when "
          "a report finished (no 1.5 s timer), gives focus back after a card, takes Space on row buttons, "
          "says what to do when the Observatory frame is a note, and tells the banner why a button did nothing",
          "tickBusy" in pagep and "seq!==tickSeq" in pagep and "wasTicked" in pagep and "wasCal" in pagep
          and "The scan couldn't be shown:" in pagep and "s.dashboardAt!==dashAt" in pagep
          and 'if(b.dataset.tab==="dash" && !dashShown) showDash();' in pagep
          and "if(pj&&pj.sides) SIDES=pj.sides;" in pagep and 'prevStatus==="reporting"' in pagep
          and "setTimeout(loadReport,1500)" not in pagep and "qPrevFocus=document.activeElement" in pagep
          and pagep.count('e.key===" "') == 1 and 'class="tlink" data-pkey=' in pagep and "See the note in the frame." in pagep
          and "function startOp(" in pagep and 'startOp("/api/import"' in pagep and 'startOp("/api/scan"' in pagep
          and "importedHere" in pagep and "so anything the ${esc(SIDES.there)} imported shows as new here" in pagep,
          "")
    import shutil as _shp
    _nodep = _shp.which("node") or next((p for p in ("/opt/node22/bin/node", "/usr/local/bin/node")
                                         if os.path.isfile(p)), None)
    _scriptp = re.search(r"<script>(.*?)</script>", pagep, re.S)
    if _nodep and _scriptp:
        _jsp = _scriptp.group(1)
        r_parse = subprocess.run([_nodep, "-e", "new Function(require('fs').readFileSync(0,'utf8'))"],
                                 input=_jsp, capture_output=True, text=True, timeout=30)
        check("PR the panel's inline script still parses (node)", r_parse.returncode == 0, r_parse.stderr[-300:])
        # projectsHtml rendered as the PC, from the sides the answer carries; the pill as the Mac
        _piecesp = [re.search(p_, _jsp, re.S).group(0) for p_ in
                    (r"const MONTHS=[^\n]*", r"const esc=[^\n]*", r"const fmtNight=[^\n]*",
                     r"const PROJ_WHERE=.*?\nfunction projectsHtml\(pj, opts\)\{.*?\n\}\n",
                     r"const otherAll=.*?\nfunction pillFor\(t\)\{.*?\n\}\n")]
        _fixp = {"ok": True, "opener": "Explorer",
                 "sides": {"here": "PC", "hereSide": "pc", "there": "Mac", "thereSide": "mac"},
                 "projects": {"schema": "projects/1", "generated_at": "2026-10-16T08:00:00+00:00", "quiet_period_days": 14,
                              "projects": [{"target_id": "M31", "name": "Andromeda", "datasets": [
                                  {"scope_name": "Askar FRA400", "status": "capturing", "nights": 1, "integration_seconds": 600,
                                   "last_session": "2026-10-10", "locations": ["pc-unchecked", "mac"], "archive_rel": None}]}]}}
        _harp = ("let deskSel=null;\n" + "\n".join(_piecesp)
                 + f"\nprocess.stdout.write(projectsHtml({json.dumps(_fixp)}));\n"
                 + "process.stdout.write('\\n---\\n'+pillFor({device:'asiair',new:0,elsewhere:3,importedHere:5,elsewhereMachine:'Mac'}));\n"
                 + "process.stdout.write('\\n---\\n'+pillFor({device:'asiair',new:0,elsewhere:3,elsewhereMachine:'Mac'}));\n"
                 + "process.stdout.write('\\n---\\n'+pillFor({device:'asiair',new:0,elsewhere:0,importedHere:5}));\n")
        r_pr = node_script(_nodep, _harp, timeout=30)
        _outp = r_pr.stdout.split("\n---\n")
        check("PR projectsHtml takes the sides it is given (rendered as the PC: the badges 'on this PC (per its ledger)' "
              "and 'on the Mac'; from 1.11.6 badges, and only a copy found on this PC's disk is the green one); the ASIAir "
              "pill splits what each computer holds, and reads as before when the engine doesn't say (nothing 'undefined')",
              r_pr.returncode == 0 and len(_outp) == 4
              and '<span class="chip where ">on this PC (per its ledger)</span><span class="chip where ">on the Mac</span>' in _outp[0]
              and 'chip where here' not in _outp[0] and "Only what's on this PC (0)" in _outp[0]
              and _outp[1] == '<span class="bak">backed up: 5 on this PC, 3 by the Mac · kept on ASIAir</span>'
              and "backed up by the Mac" in _outp[2] and "undefined" not in r_pr.stdout
              and "kept on ASIAir" in _outp[3] and "by the" not in _outp[3],
              (r_pr.stderr or r_pr.stdout)[-600:])
    else:
        skip("PR node isn't installed: the inline script's parse check and the rendered pieces")
    # ── cross-site GETs (item 9) ────────────────────────────────────────────
    _cs = {"Sec-Fetch-Site": "cross-site"}
    check("PR a GET that acts or costs is refused when the browser says it came from another site "
          "(Sec-Fetch-Site: cross-site → 403 for /api/state, /dashboard, /api/archive/index), allowed "
          "without the header, same-origin, or for /api/ping",
          _pr_get("/api/state", _cs)[0] == 403 and _pr_get("/dashboard?t=1", _cs)[0] == 403
          and _pr_get("/api/archive/index", _cs)[0] == 403
          and _pr_get("/api/state")[0] == 200 and _pr_get("/api/state", {"Sec-Fetch-Site": "same-origin"})[0] == 200
          and _pr_get("/api/ping", _cs)[0] == 200,
          json.dumps([_pr_get("/api/state", _cs)[0], _pr_get("/dashboard?t=1", _cs)[0], _pr_get("/api/state")[0]]))
    _stp = status_line(URLP)
    check("PR /api/status always has the status line's shape (the line itself, or 'Status unknown: still working it out')",
          isinstance(_stp, dict) and STATUS_KEYS <= set(_stp) and isinstance(_stp.get("text"), str), json.dumps(_stp))
    # ── the archive open (item 11) ──────────────────────────────────────────
    r_app = api("/api/archive/open", {"rel": "ZWO Askar Scopes/Evil.APP"}, url=URLP)
    r_plist = api("/api/archive/open", {"rel": "ZWO Askar Scopes/Looks Plain"}, url=URLP)
    r_plain = api("/api/archive/open", {"rel": "ZWO Askar Scopes/Wizard Nebula (NGC 7380)"}, url=URLP)
    _opens = teh.os_calls(envp.root, "open")
    check("PR a folder named *.app (any case) or carrying Contents/Info.plist is refused by /api/archive/open "
          "(400, 'application') and nothing is opened; a plain folder still opens",
          r_app.get("_status") == 400 and "application" in str(r_app.get("error"))
          and r_plist.get("_status") == 400 and r_plain.get("ok") is True
          and len(_opens) == 1 and _opens[0].get("target") == _pr_plain,
          json.dumps([r_app, r_plist, r_plain, _opens]))
    # ── bad calDecisions (item 20) ──────────────────────────────────────────
    r_bad = api("/api/import", {"names": ["M 81"], "calDecisions": {"M 81": True}}, url=URLP)
    check("PR calDecisions whose values aren't maps are a 400, nothing starts",
          r_bad.get("_status") == 400 and r_bad.get("started") is False
          and api("/api/state", url=URLP)["status"] == "idle", json.dumps(r_bad))
    # ── the scan: no record from the PC, said once (items 12, 14) ───────────
    api("/api/scan", {}, url=URLP)
    sp = wait_p(lambda st: st["status"] == "idle" and st["scan"])
    api("/api/scan", {}, url=URLP)
    sp = wait_p(lambda st: st["status"] == "idle" and st["scan"] and st.get("scannedAt"))
    _norec = [ln for ln in sp["log"] if "record isn't on the archive" in ln]
    check("PR with no record from the PC the scan says so once per panel run ('anything the PC imported shows "
          "as new here'), the rows carry importedHere (None from an engine that doesn't say it), and the "
          "other computer is named by its side",
          sp["scan"].get("other") is None and len(_norec) == 1 and "anything the PC imported shows as new here" in _norec[0]
          and all("importedHere" in t for t in sp["scan"]["targets"])
          and all(t.get("importedHere") in (None, 0) for t in sp["scan"]["targets"])
          and sp["scan"]["sides"]["there"] == "PC",
          json.dumps([_norec, [{k: t.get(k) for k in ("name", "new", "importedHere")} for t in sp["scan"]["targets"]]])[:500])
    # ── the Dashboard, built by the worker (item 2) ─────────────────────────
    sp = wait_p(lambda st: st.get("dashboardAt"), timeout=20)
    _dash_at0 = sp["dashboardAt"]
    _code0, _dash0 = _pr_get("/dashboard?t=1")
    check("PR /api/state says when the Dashboard was built; with nothing imported anywhere /dashboard is the note page",
          bool(_dash_at0) and _code0 == 200 and "Nothing has been imported on this Mac yet, and the PC's record" in _dash0,
          json.dumps([_dash_at0, _code0, _dash0[-200:]]))
    # ── import while the PC holds the ship lock; a request while busy (items 1, 6, 13) ─
    r_imp = api("/api/import", {"names": ["M 81", "MYSTERY 9"]}, url=URLP)
    sp = wait_p(lambda st: st["question"] is not None or st["status"] == "idle")
    _busy = None
    _kinds = []
    while sp["question"] is not None:
        q = sp["question"]
        _kinds.append(q["kind"])
        if _busy is None:
            _busy = api("/api/scan", {}, url=URLP)        # the card is up: the importer is busy
            _busy_state = api("/api/state", url=URLP)
        api("/api/answer", {"id": q["id"], "value": "" if q["kind"] == "text" else "n"}, url=URLP)
        time.sleep(0.3)
        sp = wait_p(lambda st: st["question"] is not None or st["status"] == "idle")
    sp = wait_p(lambda st: st["status"] == "idle")
    check("PR a request while the importer is busy is answered with why (started: false, 'The importer is busy "
          "(importing)…'), and the banner says the same",
          r_imp.get("started") is True and _busy is not None and _busy.get("started") is False
          and "busy (importing)" in str(_busy.get("error")) and "busy (importing)" in str(_busy_state.get("lastResult")),
          json.dumps([r_imp, _kinds, _busy, (_busy_state or {}).get("lastResult") if _busy else None]))
    _lockline = [ln for ln in sp["log"] if "shipping into the archive right now" in ln]
    check("PR the import copied both frames, honoured the PC's live ship lock (nothing shipped, said in the log), "
          "and cleared the scan for fresh counts",
          "Imported 2 frame(s) across 2 target(s)" in str(sp.get("lastResult")) and len(_lockline) == 1
          and sp.get("scan") is None and not os.listdir(os.path.join(envp.archive, "ZWO Askar Scopes", "Wizard Nebula (NGC 7380)")),
          json.dumps([sp.get("lastResult"), _lockline]))
    if _pr_engine_reports:
        check("PR the banner is worded on the ship's REAL result: the ship didn't finish (the lock was held), so it "
              "never says 'filed into the archive'",
              "the ship to the archive didn't finish — see the log; the scheduled ship files them later" in str(sp.get("lastResult"))
              and "filed into the archive" not in str(sp.get("lastResult")), str(sp.get("lastResult")))
    else:
        skip("PR the banner on the ship's real result: the engine doesn't report it yet (SHIP_AFTER_IMPORT_REPORTS; "
             "run panel_engine_patch.py)")
    sp = wait_p(lambda st: st.get("dashboardAt") and st["dashboardAt"] != _dash_at0, timeout=30)
    _code1, _dash1 = _pr_get("/dashboard?t=2")
    check("PR after the import the worker rebuilt the Dashboard (dashboardAt changed) and /dashboard is this "
          "computer's dashboard, served from its file",
          sp["dashboardAt"] != _dash_at0 and _code1 == 200 and "Nothing has been imported" not in _dash1
          and "__DATA__" not in _dash1 and '"frames": 2' in _dash1,
          json.dumps([_dash_at0, sp.get("dashboardAt"), _code1, _dash1[:200]]))
    # ── a failed import leaves no stale scan (item 13): a newer importer's ledger ─
    api("/api/scan", {}, url=URLP)
    sp = wait_p(lambda st: st["status"] == "idle" and st["scan"])
    _ledp = os.path.join(envp.state, "ledger.json")
    with open(_ledp, encoding="utf-8") as f:
        _newer = json.load(f)
    _newer["version"] = (_newer.get("version") or 1) + 1
    with open(_ledp, "w", encoding="utf-8") as f:
        json.dump(_newer, f)
    envp.add_light("Plan", "M 81", "0002", dt="20261004-220000")
    api("/api/import", {"names": ["M 81"]}, url=URLP)
    sp = wait_p(lambda st: st["status"] == "idle" and st.get("lastResult"))
    check("PR an import refused before it starts (a newer importer's ledger) still clears the scan: no stale "
          "counts and no live Import button",
          "newer version" in str(sp.get("lastResult")) and sp.get("scan") is None, json.dumps([sp.get("lastResult"), bool(sp.get("scan"))]))
    # ── 1.12.0: the Restart button's polite stop (astro-app.py --quit-panel) ──
    def _quit_panel(env):
        return subprocess.run([sys.executable, os.path.join(BUILD, "astro-app.py"), "--quit-panel", "--port", str(PORTP)],
                              env=dict(env), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    _qp_other = _quit_panel(envd.env)                    # another importer's state folder: not its panel to stop
    _qp_still = api("/api/ping", url=URLP).get("ok") is True
    _qp_own = _quit_panel(envp.env)
    try:
        procp.wait(timeout=20)
        _qp_gone = True
    except subprocess.TimeoutExpired:
        _qp_gone = False
    _qp_none = _quit_panel(envp.env)
    check("PM --quit-panel (what the Desktop Restart button asks first, so a restart never cuts an import in half): "
          "a panel that belongs to another state folder is left alone (exit 1); this importer's own idle panel "
          "stops through its own /api/quit and its process ends (exit 0); with no panel running it says so (exit 0)",
          _qp_other.returncode == 1 and "left alone" in _qp_other.stdout and _qp_still
          and _qp_own.returncode == 0 and "The panel has stopped" in _qp_own.stdout and _qp_gone
          and _qp_none.returncode == 0 and "No panel is running" in _qp_none.stdout,
          json.dumps([_qp_other.returncode, _qp_other.stdout, _qp_still, _qp_own.returncode, _qp_own.stdout, _qp_gone,
                      _qp_none.returncode, _qp_none.stdout, _qp_own.stderr[-300:]]))
finally:
    procp.terminate()
    procp.wait(timeout=30)

summary()
sys.exit(1 if FAIL else 0)
