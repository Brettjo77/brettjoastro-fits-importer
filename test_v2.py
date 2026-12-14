#!/usr/bin/env python3
"""Sandbox test suite for asiair-import.py v2 (spec §12).
Simulated ASIAIR volume with real (minimal) FITS files; every scenario runs
the actual script as a subprocess with env-redirected paths."""

import sys
sys.dont_write_bytecode = True   # nothing is written beside the sources
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_env_helper as teh  # noqa: E402
teh.isolate_runner()   # test mode for this process too, before any in-process engine load

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "astro-import.py")
# the one shared version, read from the engine: a release changes only its
# VERSION line, never these checks (1.5.4)
with open(SCRIPT, encoding="utf-8") as _f:
    VERSION = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"$', _f.read(), re.M).group(1)
PASS, FAIL, SKIPPED = 0, 0, 0
FAILURES = []
DETAIL_CAP = 8000     # a failure's detail is kept whole up to this (1.7.0: 1400 hid the cause)
import atexit, traceback
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows consoles (1.7.0)
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass

def check(name, cond, detail=""):
    """One check. `cond` may be a callable: it is called here, and an exception is a
    FAIL with the traceback, never a crash of the suite (1.7.0)."""
    global PASS, FAIL
    if callable(cond):
        try:
            cond = cond()
        except Exception:
            cond, detail = False, traceback.format_exc() + (f"\n{detail}" if detail else "")
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        line = sys._getframe(1).f_lineno
        FAILURES.append((f"{name}  [test_v2.py:{line}]", str(detail)))
        print(f"  FAIL  {name}   {str(detail)[:400]}")

def skip(name):
    """A check this OS or account can't run: printed and counted, never silent (1.7.0)."""
    global SKIPPED
    SKIPPED += 1
    print(f"  SKIP  {name}")

_SUMMARY_DONE = False
def summary(crash=None):
    """The one summary, printed once, also when the suite dies early (1.7.0): a crash
    half-way used to leave no summary at all, and the last FAIL lines scrolled away."""
    global _SUMMARY_DONE
    if _SUMMARY_DONE:
        return
    _SUMMARY_DONE = True
    print("\n" + "=" * 51)   # plain ASCII: a PowerShell pipe shows box characters as mojibake
    if crash:
        FAILURES.append(("CRASH: the suite stopped here, later checks did not run", crash))
    print(f"  {PASS} passed, {FAIL + (1 if crash else 0)} failed, {SKIPPED} skipped"
          + (f"  ({PASS + FAIL + SKIPPED} checks on this OS)" if SKIPPED else ""))
    for name, detail in FAILURES:
        d = detail if len(detail) <= DETAIL_CAP else detail[:DETAIL_CAP] + f"… [{len(detail) - DETAIL_CAP} more]"
        print(f"  ✗ {name}: {d}")
    sys.stdout.flush()

def _excepthook(tp, val, tb):
    summary("".join(traceback.format_exception(tp, val, tb)))
    sys.exit(1)
sys.excepthook = _excepthook
atexit.register(lambda: summary() if not _SUMMARY_DONE and (PASS or FAIL) else None)

# ── Minimal FITS generator ───────────────────────────────────────────────────
def _card(key, value, string=False):
    if string:
        v = f"'{value}'"
        return f"{key:<8}= {v:<20}".ljust(80)
    return f"{key:<8}= {str(value):>20}".ljust(80)

def make_fits(path, focallen=749, gain=200, exptime=300.0, dateobs="2026-07-20T22:05:12",
              uniq=""):
    cards = [
        _card("SIMPLE", "T"), _card("BITPIX", 8), _card("NAXIS", 0),
        _card("FOCALLEN", focallen), _card("GAIN", gain), _card("EXPTIME", exptime),
        _card("DATE-OBS", dateobs, string=True),
        _card("INSTRUME", "ZWO ASI585MC Air", string=True),
        _card("TELESCOP", "ZWO AM3N", string=True),
        ("COMMENT " + (uniq or os.path.basename(path))).ljust(80),
        "END".ljust(80),
    ]
    header = "".join(cards)
    header += " " * (2880 - len(header) % 2880 if len(header) % 2880 else 0)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(header)

def light_name(target, exp="300.0s", gain=200, dt="20260720-220512", rot="120.0deg",
               temp="-10.0C", filt="LUltimate", seq="0001"):
    return f"Light_{target}_{exp}_Bin1_585MC_gain{gain}_{dt}_{rot}_{temp}_{filt}_{seq}.fit"

def cal_name(kind, exp, dt, rot="120.0deg", temp="-10.0C", filt=None, seq="0001", gain=200):
    f = f"{filt}_" if filt else ""
    return f"{kind}_{exp}_Bin1_585MC_gain{gain}_{dt}_{rot}_{temp}_{f}{seq}.fit"

# ── Environment ──────────────────────────────────────────────────────────────
class Env:
    def __init__(self, name):
        self.root = tempfile.mkdtemp(prefix=f"v2test-{name}-")
        self.cam = os.path.join(self.root, "ASIAIR")
        self.dest = os.path.join(self.root, "dest", "ZWO ASI AIR")
        self.lib = os.path.join(self.root, "dest", "ASIAir Calibration Library")
        self.state = os.path.join(self.root, "state")
        self.mirror = os.path.join(self.root, "mirror")
        self.receipts = os.path.join(self.root, "receipts")
        os.makedirs(self.cam, exist_ok=True)
        eqp = os.path.join(self.root, "equipment.json")
        with open(eqp, "w") as f:
            json.dump({"telescopes": []}, f)
        # (make_env also puts the archive, Seestar trees and home in the root)
        self.env = teh.make_env(self.root, **{
            "ASIAIR_VOLUME": self.cam, "ASIAIR_DEST": self.dest,
            "ASIAIR_CAL_LIBRARY": self.lib, "ASIAIR_STATE": self.state,
            "ASIAIR_MIRROR": self.mirror, "ASIAIR_EQUIPMENT": eqp,
            "ASIAIR_RECEIPTS": self.receipts,
            "ASIAIR_LEGACY_NAMES": os.path.join(self.root, "no-legacy.json"),
            "ASIAIR_CONFIG": os.path.join(self.root, "no-config.json"),
            # keep the unified engine blind to any real Seestar in these chains
            "SEESTAR_VOLUME": os.path.join(self.root, "no-seestar"),
            "ASTRO_DRIVE_ROOTS": os.path.join(self.root, "no-real-drives"),
        })

    def run(self, *args, stdin=""):
        r = subprocess.run([sys.executable, SCRIPT, *args], env=self.env,
                           input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        return r

    def ledger(self):
        with open(os.path.join(self.state, "ledger.json")) as f:
            return json.load(f)

    def add_light(self, subdir, target, seq, dt="20260720-220512", exp="300.0s",
                  focallen=749, filt="LUltimate", rot="120.0deg"):
        name = light_name(target, exp=exp, dt=dt, filt=filt, seq=seq, rot=rot)
        path = os.path.join(self.cam, subdir, "Light", target, name)
        make_fits(path, focallen=focallen,
                  exptime=float(exp[:-1]) if exp.endswith("s") and not exp.endswith("ms") else 0.02,
                  uniq=f"{target}-{subdir}-{seq}-{dt}")
        return path

    def add_cal(self, kind, exp, dt, filt=None, rot="120.0deg", focallen=749, seq="0001"):
        name = cal_name(kind, exp, dt, rot=rot, filt=filt, seq=seq)
        path = os.path.join(self.cam, "Autorun", kind, name)
        make_fits(path, focallen=focallen, uniq=f"cal-{kind}-{exp}-{dt}-{seq}")
        return path

def day_dir(env, display, day, panel=None):
    if panel:
        return os.path.join(env.dest, display, panel, "lights", f"{panel} Day {day}")
    return os.path.join(env.dest, display, "lights", f"{display} Day {day}")

def count_fits(d):
    if not os.path.isdir(d):
        return 0
    return sum(1 for f in os.listdir(d) if f.lower().endswith(".fit"))


# ═══════════════ CHAIN A: baseline → import → archive → day numbering ═══════
print("\n── Chain A: lifecycle ─────────────────────────────────────────")
A = Env("A")
for seq in ["0001", "0002", "0003"]:
    A.add_light("Plan", "M 81", seq, dt=f"20260501-22{seq[-2:]}00", focallen=749)
    A.add_light("Live", "Sh2-129", seq, dt=f"20260502-23{seq[-2:]}00", focallen=402)
A.add_cal("Bias", "1.0ms", "20260719-090000")
A.add_cal("Dark", "300.0s", "20260719-091000")
A.add_cal("Flat", "20.0ms", "20260720-090000", filt="LUltimate")

r = A.run("--baseline")
led = A.ledger()
check("A1 baseline records 6 lights", len(led["files"]) == 6, f"got {len(led['files'])}")
check("A1 baseline records 3 cal", len(led["calibration"]) == 3)
check("A1 audit flags missing local copies", "NO local copy found" in r.stdout)
check("A1 baseline entries unverified",
      all(not e["verifiedAtImport"] and e["origin"] == "baseline" for e in led["files"].values()))
check("A1 mirror published", os.path.isfile(os.path.join(A.mirror, "ledger.json")))

# A2: new frames → import
A.add_light("Plan", "M 81", "0004", dt="20260721-010000")
A.add_light("Plan", "M 81", "0005", dt="20260721-011000")
r = A.run(stdin="n\n")
d1 = day_dir(A, "M 81 - Bode's Galaxy", 1)
check("A2 Day 1 created with 2 frames", count_fits(d1) == 2, d1)
led = A.ledger()
imported = [e for e in led["files"].values() if e["origin"] == "import"]
check("A2 2 import entries, verified + sha", len(imported) == 2 and
      all(e["verifiedAtImport"] and e["sha256"] for e in imported))
check("A2 scope recorded", all(e.get("scope") == "Askar 107PHQ" for e in imported))
check("A2 capture detail recorded",
      all(e.get("gain") == 200 and e.get("exposureSeconds") == 300.0 and
          e.get("filter") == "LUltimate" for e in imported))
check("A2 manifest written", os.path.isfile(
    os.path.join(A.dest, "M 81 - Bode's Galaxy", ".imported_files")))
check("A2 library ingested all 3 cal",
      sum(count_fits(os.path.join(A.lib, s)) for s in ["biases", "darks", "flats"]) == 3)
caldir = os.path.join(d1, "calibration")
n_linked = sum(count_fits(os.path.join(caldir, s)) for s in ["biases", "darks", "flats"])
check("A2 calibration linked into Day 1", n_linked == 3, f"linked={n_linked}")
flat_link = os.path.join(caldir, "flats", cal_name("Flat", "20.0ms", "20260720-090000", filt="LUltimate"))
check("A2 links are hardlinks", os.path.isfile(flat_link) and os.stat(flat_link).st_nlink >= 2)
scopes = os.listdir(A.receipts) if os.path.isdir(A.receipts) else []
check("A2 receipt under scope dir", scopes == ["Askar 107PHQ"], str(scopes))
dash_path = os.path.join(A.mirror, "dashboard.html")
check("A2 dashboard generated + mirrored", os.path.isfile(dash_path))
dash = open(dash_path).read()
check("A2 dashboard data injected", "__DATA__" not in dash and "M 81" in dash)

# A3: idempotent
r = A.run(stdin="n\n")
check("A3 re-run imports nothing", "Nothing new" in r.stdout and count_fits(d1) == 2)

# A4: archive the whole target — THE original bug
shutil.move(os.path.join(A.dest, "M 81 - Bode's Galaxy"),
            os.path.join(A.root, "archived-M81"))
r = A.run(stdin="n\n")
check("A4 archived target does NOT re-import", "Nothing new" in r.stdout,
      r.stdout[-400:])
check("A4 no resurrected folder", not os.path.isdir(os.path.join(A.dest, "M 81 - Bode's Galaxy")))

# A5: new frames after archiving → Day 2, not Day 1
A.add_light("Plan", "M 81", "0006", dt="20260722-010000")
r = A.run(stdin="n\n")
d2 = day_dir(A, "M 81 - Bode's Galaxy", 2)
check("A5 day numbering continues after archive (Day 2)", count_fits(d2) == 1,
      f"day2={count_fits(d2)} out={r.stdout[-300:]}")

# A6: report categories
r = A.run("--report")
out = r.stdout
check("A6 report runs", r.returncode == 0, r.stderr[-300:])
m81_zone = out.split("NOT SAFE")[0] if "NOT SAFE" in out else out
check("A6 M 81 not in SAFE section",
      "M 81" not in out.split("BACKED UP")[0].split("SAFE TO CLEAR")[1] if "BACKED UP" in out else True)
check("A6 unverified category present", "BACKED UP, UNVERIFIED" in out)
check("A6 Autorun verdict present", "Autorun/ calibration:" in out)
check("A6 report saved + mirrored",
      os.path.isfile(os.path.join(A.mirror, "last-report.txt")))

# A7: reconcile upgrades entries whose dest copies exist (it also walks the
# Seestar trees: before 1.5.2 those were the REAL workbench; now the Env's own)
legacy = os.path.join(A.dest, "Sh2-129 - Flying Bat Nebula", "lights", "legacy Day 1")
os.makedirs(legacy, exist_ok=True)
for seq in ["0001", "0002", "0003"]:
    src = os.path.join(A.cam, "Live", "Light", "Sh2-129",
                       light_name("Sh2-129", dt=f"20260502-23{seq[-2:]}00", seq=seq))
    shutil.copy2(src, legacy)
r = A.run("--reconcile")
led = A.ledger()
sh_entries = [e for e in led["files"].values() if e["target"] == "Sh2-129"]
check("A7 reconcile upgrades Sh2-129", all(e["verifiedAtImport"] for e in sh_entries),
      r.stdout[-300:])
r = A.run("--report")
safe_zone = r.stdout.split("SAFE TO CLEAR")[1].split("BACKED UP")[0] if "BACKED UP" in r.stdout \
    else r.stdout.split("SAFE TO CLEAR")[1]
check("A7 Sh2-129 now SAFE", "Sh2-129" in safe_zone, r.stdout[:800])
dash = open(os.path.join(A.mirror, "dashboard.html")).read()
check("A7 dashboard carries report verdicts", '"status": "safe"' in dash
      or '"status":"safe"' in dash)

# A8: cleared-from-camera tracking
shutil.rmtree(os.path.join(A.cam, "Live", "Light", "Sh2-129"))
r = A.run("--report")
led = A.ledger()
sh_entries = [e for e in led["files"].values() if e["target"] == "Sh2-129"]
check("A8 cleared flags set", all(e.get("clearedFromCamera") for e in sh_entries))
check("A8 cleared section in report", "Recently cleared from camera" in r.stdout)

# ═══════════════ CHAIN B: crash recovery + adopt + continuation ═════════════
print("\n── Chain B: crash recovery / adopt / night continuation ──────")
B = Env("B")
f1 = B.add_light("Plan", "NGC 6888", "0001", dt="20260710-230000")
f2 = B.add_light("Plan", "NGC 6888", "0002", dt="20260710-231000")
# simulate a crashed previous run: file1 fully copied, file2 left as .partial; no ledger
crash_day = day_dir(B, "NGC 6888 - Crescent Nebula", 1)
os.makedirs(crash_day, exist_ok=True)
shutil.copy2(f1, os.path.join(crash_day, os.path.basename(f1)))
with open(os.path.join(crash_day, os.path.basename(f2) + ".partial"), "w") as fh:
    fh.write("TRUNCATED")
r = B.run(stdin="n\n")   # first run: declines baseline → empty ledger → all new
led = B.ledger()
e1 = [e for e in led["files"].values() if e["filename"] == os.path.basename(f1)]
e2 = [e for e in led["files"].values() if e["filename"] == os.path.basename(f2)]
check("B1 complete file adopted as merged", e1 and e1[0]["origin"] == "merged")
check("B1 partial re-imported properly", e2 and e2[0]["origin"] == "import" and e2[0]["sha256"])
check("B1 no .partial left", not any(x.endswith(".partial") for x in os.listdir(crash_day)))
check("B1 single Day folder", count_fits(crash_day) == 2 and
      not os.path.isdir(day_dir(B, "NGC 6888 - Crescent Nebula", 2)))

# B2: same-night continuation
B.add_light("Plan", "NGC 6888", "0003", dt="20260711-003000")  # same observing night (after midnight)
r = B.run(stdin="n\n")
check("B2 same-night frames continue into Day 1", count_fits(crash_day) == 3 and
      not os.path.isdir(day_dir(B, "NGC 6888 - Crescent Nebula", 2)),
      r.stdout[-300:])
# B3: different night → Day 2
B.add_light("Plan", "NGC 6888", "0004", dt="20260715-221500")
r = B.run(stdin="n\n")
check("B3 new night creates Day 2",
      count_fits(day_dir(B, "NGC 6888 - Crescent Nebula", 2)) == 1)

# ═══════════════ CHAIN C: mosaic panels + filename collision ════════════════
print("\n── Chain C: mosaic + filename collision ──────────────────────")
C = Env("C")
n = light_name("Squid", seq="0001", dt="20260718-220000")   # IDENTICAL name both panels
for panel in ["Squid_1-2", "Squid_2-2"]:
    make_fits(os.path.join(C.cam, "Plan", "Light", panel, n),
              focallen=402, uniq=f"panel-{panel}")
C.add_cal("Dark", "300.0s", "20260718-100000", focallen=402)
r = C.run(stdin="n\n")
led = C.ledger()
check("C1 both panels imported despite same filename", len(
    [e for e in led["files"].values() if e["origin"] == "import"]) == 2, r.stdout[-400:])
p1 = day_dir(C, "Squid", 1, panel="Squid_1-2")
p2 = day_dir(C, "Squid", 1, panel="Squid_2-2")
check("C1 panel Day folders under parent", count_fits(p1) == 1 and count_fits(p2) == 1,
      f"{p1}={count_fits(p1)} {p2}={count_fits(p2)}")
parent_cal = os.path.join(C.dest, "Squid", "calibration", "darks")
check("C1 shared calibration at mosaic parent", count_fits(parent_cal) == 1)
r = C.run("--report")
check("C2 report resolves mosaic panel names", "Squid · 1-2" in r.stdout, r.stdout[:600])

# ═══════════════ CHAIN D: mixed exposure + probation gates ══════════════════
print("\n── Chain D: mixed exposure + probation ───────────────────────")
D = Env("D")
D.add_light("Plan", "M 42", "0001", dt="20260719-220000", exp="300.0s", rot="120.0deg")
D.add_light("Plan", "M 42", "0002", dt="20260719-221000", exp="30.0s", rot="120.0deg")
D.add_cal("Dark", "300.0s", "20260719-100000")
D.add_cal("Dark", "30.0s", "20260719-101000")
D.add_cal("Flat", "20.0ms", "20260719-102000", filt="LUltimate", rot="10.0deg")  # rotation mismatch
r = D.run(stdin="n\n")
check("D1 mixed-exposure groups detected", "(filter, exposure) groups" in r.stdout)
darks_dir = os.path.join(day_dir(D, "M 42 - Orion Nebula", 1), "calibration", "darks")
check("D1 darks for BOTH exposures linked", count_fits(darks_dir) == 2,
      f"got {count_fits(darks_dir)}")
check("D1 probation warning recorded (aggregated)", "probation:" in r.stdout
      and "rotation" in r.stdout and "-frame flat set" in r.stdout)
flats_dir = os.path.join(day_dir(D, "M 42 - Orion Nebula", 1), "calibration", "flats")
check("D1 questionable flats DECLINED headless (ask-gate)", count_fits(flats_dir) == 0
      and "Flats skipped" in r.stdout, r.stdout[-400:])

# ═══════════════ CHAIN E: skiplist, scan-only, --all guard, receipts ════════
print("\n── Chain E: skiplist / scan-only / --all guard / receipts ────")
E = Env("E")
E.add_light("Plan", "M 31", "0001", dt="20260720-220000", focallen=402)
E.add_light("Live", "M 97", "0001", dt="20260720-223000", focallen=749)
E.add_light("Live", "junk_test", "0001", dt="20260720-224500", focallen=749)
r = E.run("--skip-target", "junk_test")
check("E1 skip-target", r.returncode == 0 and "Never import" in r.stdout)
r = E.run("--scan-only")
def tag(out, key):
    for ln in out.splitlines():
        if ln.startswith(f"ASIAIR-SCAN|{key}|"):
            return ln.split("|", 2)[2]
    return None
check("E2 scan-only tagged lines present", all(tag(r.stdout, k) is not None
      for k in ["COUNT", "SUMMARY", "STORAGE"]), r.stdout)
check("E2 scan-only excludes skipped (2 targets)", tag(r.stdout, "COUNT") == "2",
      str(tag(r.stdout, "COUNT")))
check("E2 storage line (two-device format)",
      "ASIAir" in (tag(r.stdout, "STORAGE") or "") and "free" in (tag(r.stdout, "STORAGE") or ""),
      tag(r.stdout, "STORAGE") or "no tag")
# pollution immunity: extra stdout before the tags must not break parsing
check("E2 tags survive stray output", tag("junk line\n" + r.stdout, "COUNT") == "2")
r = E.run(stdin="n\n")   # decline baseline offer → empty ledger → import both
led = E.ledger()
check("E3 skipped target not imported",
      not any(e["target"] == "junk_test" for e in led["files"].values()))
scopes = sorted(os.listdir(E.receipts)) if os.path.isdir(E.receipts) else []
check("E3 one receipt PER SCOPE in one run", scopes == ["Askar 107PHQ", "Askar FRA400"],
      str(scopes))
r = E.run("--all", stdin="n\n")
check("E4 --all guard cancels without confirmation", "Cancelled" in r.stdout, r.stdout[-300:])
check("E4 no duplicate Day folders",
      not os.path.isdir(day_dir(E, "M 31 - Andromeda Galaxy", 2)))
r = E.run("--pick")
check("E5 --pick degrades gracefully headless",
      r.returncode == 0 and ("cancelled" in r.stdout.lower() or "Nothing new" in r.stdout))
r = E.run("--unbaseline", "M 31")
check("E6 unbaseline touches only baseline entries",
      "0 baseline-only entries" in r.stdout.replace("Removed 0", "Removed 0 baseline-only")
      or "Removed 0" in r.stdout)

# ═══════════════ CHAIN F: ledger size-mismatch = treat as new ════════════════
print("\n── Chain F: key-hit size mismatch ─────────────────────────────")
F = Env("F")
p = F.add_light("Plan", "IC 1396", "0001", dt="20260721-220000")
F.run("--baseline")
# same relpath, different content/size (simulates run-scoped names colliding)
with open(p, "a") as fh:
    fh.write(" " * 2880)
r = F.run(stdin="n\n")
led = F.ledger()
entries = [e for e in led["files"].values() if e["target"] == "IC 1396"]
check("F1 mismatch warned + treated as new", "treating as NEW" in r.stdout
      and any(e["origin"] == "import" for e in entries), r.stdout[-400:])

# ═══════════════ CHAIN P: parser + rotation pure checks ═════════════════════
print("\n── Chain P: parsers ──────────────────────────────────────────")
import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("engmod", SCRIPT)
eng = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(eng)
p1 = eng.parse_light_filename("Light_M 31_180.0s_Bin1_585MC_gain200_20260710-233354_0deg_-9.8C_0001.fit")
check("P1 no-filter light filename parses", p1 is not None and p1["exposure_seconds"] == 180.0
      and p1["filter"] == "" and p1["rotation"] == 0.0, str(p1))
p2 = eng.parse_light_filename("Light_M 81_300.0s_Bin1_585MC_gain200_20260509-081535_359deg_-10.0C_LUltimate_0001.fit")
check("P1 filtered light filename still parses", p2 is not None and p2["filter"] == "LUltimate")
p3 = eng.parse_light_filename("Light_M 81_300.0s_Bin1_585MC_gain200_20260509-081535_359deg_-10.0C__0001.fit")
check("P1 empty-segment variant still parses", p3 is not None and p3["filter"] == "")
rot = eng.dominant_rotation([0.0, 230.0, 231.0])
check("P2 pre-solve 0deg dropped, circular mean used", rot is not None and 229.5 <= rot <= 231.5, str(rot))
check("P2 wraparound mean sane", 358.0 <= (eng.dominant_rotation([359.0, 1.0]) or -1) or
      (eng.dominant_rotation([359.0, 1.0]) or 999) <= 2.0, str(eng.dominant_rotation([359.0, 1.0])))
check("P2 legit all-zero rotation kept", eng.dominant_rotation([0.0, 0.0]) == 0.0)
_filtered_flat = {"frame_type": "Flat", "gain": "gain200", "exposure_seconds": 0.02,
                  "sensor_temp": -9.8, "filter": "LUltimate", "rotation": None,
                  "capture_datetime": None, "filename": "f.fit", "source_path": "/nope"}
_gi = {"gain": "gain200", "exposure_seconds": 300.0, "sensor_temp": -10.0, "filter": "",
       "rotation": None, "focal_length": None, "scope": "x",
       "earliest_dt": None, "latest_dt": None}
_m = eng.match_calibration_group(_gi, [_filtered_flat])
check("P3 named-filter flat rejected for no-filter lights", _m["flats"] == [])

# ═══════════════ CHAIN H: no-filter baseline + refresh-metadata ═════════════
print("\n── Chain H: no-filter targets + refresh ──────────────────────")
H = Env("H")
for seq, dt, rot in [("0001", "20260710-233354", "0deg"), ("0002", "20260710-235659", "231deg")]:
    nm = f"Light_M 31_180.0s_Bin1_585MC_gain200_{dt}_{rot}_-9.8C_{seq}.fit"
    make_fits(os.path.join(H.cam, "Plan", "Light", "M 31", nm), focallen=402, uniq="nf" + seq)
r = H.run("--baseline")
led = H.ledger()
es = list(led["files"].values())
check("H1 no-filter baseline carries exposure + night",
      all(e.get("exposureSeconds") == 180.0 and e.get("night") == "2026-07-10" for e in es),
      str(es[:1]))
# strip metadata to simulate pre-patch baseline, then refresh
for e in led["files"].values():
    for k in ["exposureSeconds", "night", "scope", "gain"]:
        e.pop(k, None)
with open(os.path.join(H.state, "ledger.json"), "w") as f:
    json.dump(led, f)
r = H.run("--refresh-metadata")
led = H.ledger()
es = list(led["files"].values())
check("H2 refresh back-fills exposure/night/gain",
      all(e.get("exposureSeconds") == 180.0 and e.get("night") == "2026-07-10"
          and e.get("gain") == 200 for e in es), r.stdout[-300:])
check("H2 refresh fills scope from camera FITS",
      all(e.get("scope") == "Askar FRA400" for e in es), str(es[:1]))

# ═══════════════ CHAIN G: display-name hygiene ══════════════════════════════
print("\n── Chain G: display-name hygiene ─────────────────────────────")
G = Env("G")
os.makedirs(G.state, exist_ok=True)
with open(os.path.join(G.state, "custom-names.json"), "w") as f:
    json.dump({"Fish on the platter nebula": "Fish on a Platter Nebula",
               "NGC 9999": "Globular Cluster NGC 9999"}, f)
G.add_light("Live", "Fish on the platter nebula", "0001", dt="20260722-220000")
G.add_light("Live", "NGC 9999", "0001", dt="20260722-221500")
G.add_light("Plan", "NGC 9999", "0002", dt="20260723-221500")
r = G.run("--baseline")
led = G.ledger()
disp = {e["target"]: e["displayName"] for e in led["files"].values()}
check("G1 stopword-equal custom name not doubled",
      disp.get("Fish on the platter nebula") == "Fish on a Platter Nebula", str(disp))
check("G1 containment collapses to custom",
      disp.get("NGC 9999") == "Globular Cluster NGC 9999", str(disp))
r = G.run("--report")
check("G2 no doubled name in report", "nebula - Fish" not in r.stdout)
check("G2 Live/Plan duplicates disambiguated",
      "(Live)" in r.stdout and "(Plan)" in r.stdout, r.stdout[:800])

# ═══════════════ CHAIN S: Seestar adapter (unified engine) ══════════════════
print("\n── Chain S1: Seestar detect + scan + baseline ────────────────")
S1 = teh.Env("S1", asiair=False, seestar=True)
S1.add_seestar_sub("M 27", "20260618-224402")
S1.add_seestar_sub("M 27", "20260618-224502")
S1.add_seestar_stack("M 27", 120, "20260618-231500")
# S30 Pro shoots Lunar too — folder present must NOT flip model detection
# (Lunar is not an S50-only mode), but since 1.3.0 its files DO back up
S1.add_seestar_nondso("Lunar_photo", "Moon_001.fit", creator="ZWO Seestar S30 Pro")

r = S1.run("--scan-only")
def tag_s(out, key):
    for line in out.splitlines():
        if line.startswith(f"ASIAIR-SCAN|{key}|"):
            return line.split("|", 2)[2]
    return None
check("S1 scan-only emits tags for a Seestar-only session (Lunar counts now)",
      tag_s(r.stdout, "COUNT") == "2" and "Seestar" in (tag_s(r.stdout, "STORAGE") or ""),
      r.stdout[:300])

r = S1.run("--baseline")
check("S1 baseline sees the S30 Pro", "Seestar (S30 Pro)" in r.stdout, r.stdout[:400])
led = S1.ledger()
sees = [e for e in led["files"].values() if e.get("device") == "seestar"]
# 1.3.0: backup-first means Lunar is scanned on EVERY model, S30 Pro included
check("S1 baseline records Seestar files (subs+stack+Lunar — all models)",
      len(sees) == 4 and all(e["origin"] == "baseline" for e in sees),
      f"got {len(sees)}")
check("S1 baseline entries carry camera + scope",
      all(e["camera"] == "ZWO Seestar S30 Pro" and e["scope"] == "Seestar S30 Pro"
          for e in sees), str(sees[:1]))
check("S1 audit flags missing local copy", "NO local copy found" in r.stdout)

print("\n── Chain S2: Seestar DSO import (keep-highest, ledger, receipt) ──")
S2 = teh.Env("S2", asiair=False, seestar=True)
S2.add_seestar_sub("M 27", "20260618-224402")
S2.add_seestar_sub("M 27", "20260618-225402")
S2.add_seestar_stack("M 27", 20, "20260618-223000")   # superseded
S2.add_seestar_stack("M 27", 50, "20260618-230000")   # highest — the keeper
r = S2.run()   # headless: baseline offer + cleanup both default to No
disp27 = "M 27 - Dumbbell Nebula"
d1 = os.path.join(S2.sdest30, disp27, "M 27_sub Day 1")
check("S2 Day 1 created with 2 subs", count_fits(d1) == 2, d1)
root_stacks = [f for f in os.listdir(os.path.join(S2.sdest30, disp27))
               if f.startswith("Stacked_")] if os.path.isdir(os.path.join(S2.sdest30, disp27)) else []
check("S2 only the highest stack copied", root_stacks == ["Stacked_50_M 27_10.0s_IRCUT_20260618-230000.fit"],
      str(root_stacks))
led = S2.ledger()
subs = [e for e in led["files"].values()
        if e.get("device") == "seestar" and e.get("sourceType") == "sub"]
check("S2 sub entries verified with sha + header metadata",
      len(subs) == 2 and all(e["verifiedAtImport"] and e["sha256"] and
                             e["exposureSeconds"] == 10.0 and e["night"] == "2026-06-18" and
                             e["dayNumber"] == 1 for e in subs), str(subs[:1]))
stk = [e for e in led["files"].values() if e.get("sourceType") == "stack"]
check("S2 stack entry ledgered", len(stk) == 1 and stk[0]["displayName"] == disp27)
check("S2 manifest written",
      os.path.isfile(os.path.join(S2.sdest30, disp27, ".imported_files")))
rdir = os.path.join(S2.receipts, "Seestar S30 Pro")
receipts = os.listdir(rdir) if os.path.isdir(rdir) else []
check("S2 receipt under Seestar scope dir",
      len(receipts) == 1 and receipts[0].startswith("seestar-"), str(receipts))
check("S2 cleanup offered but declined leaves source intact",
      "SAFE" in r.stdout and os.path.isdir(os.path.join(S2.myworks, "M 27_sub")),
      r.stdout[-500:])
check("S2 superseded stack did not block the offer",
      "M 27 - Dumbbell Nebula" in r.stdout.split("fully imported + verified")[-1],
      r.stdout[-500:])

r = S2.run()   # second run: ledger exists → no baseline prompt
led2 = S2.ledger()
check("S2 re-run imports nothing new",
      len(led2["files"]) == len(led["files"]) and
      not os.path.isdir(os.path.join(S2.sdest30, disp27, "M 27_sub Day 2")),
      r.stdout[-300:])

print("\n── Chain S3: Milky Way pairing ───────────────────────────────")
S3 = teh.Env("S3", asiair=False, seestar=True)
S3.add_seestar_sub("NGC 6960", "20260618-230000")
S3.add_seestar_stack("NGC 6960", 80, "20260618-231500")
S3.add_seestar_sub("MilkyWay", "20260618-225010")
S3.add_seestar_sub("MilkyWay", "20260618-225510")
S3.add_seestar_stack("MilkyWay", 60, "20260618-231000")
r = S3.run()
mw_disp = "Milky Way Core - NGC 6960"
mw_day = os.path.join(S3.sdest30, mw_disp, f"{mw_disp} Day 1")
check("S3 MW paired to the simultaneous DSO", os.path.isdir(mw_day), r.stdout[-600:])
mw_files = sorted(os.listdir(mw_day)) if os.path.isdir(mw_day) else []
check("S3 MW frames renamed with DSO + stamp",
      mw_files == ["MilkyWay_NGC 6960_20260618-225010.fit",
                   "MilkyWay_NGC 6960_20260618-225510.fit"], str(mw_files))
keeper = os.path.join(S3.sdest30, mw_disp, "MilkyWay_NGC 6960_20260618-231000.fit")
check("S3 stacked keeper copied beside the Day folder", os.path.isfile(keeper))
led = S3.ledger()
mw_entries = [e for e in led["files"].values() if e.get("sourceType") in ("mw", "mw-stack")]
check("S3 MW ledger entries (2 subs + keeper)",
      len(mw_entries) == 3 and all(e["displayName"] == mw_disp for e in mw_entries),
      str(len(mw_entries)))
veil_day = os.path.join(S3.sdest30, "NGC 6960 - Western Veil Nebula", "NGC 6960_sub Day 1")
check("S3 the DSO itself imported normally too", count_fits(veil_day) == 1)

print("\n── Chain S4: S50 fallback detection + non-DSO modes ──────────")
S4 = teh.Env("S4", asiair=False, seestar=True)
# no CREATOR header anywhere → detection falls back to S50-only mode folders
S4.add_seestar_sub("M 45", "20260201-201000", creator=None)
S4.add_seestar_nondso("Solar_photo", "Solar_20260201.fit", creator=None)
S4.add_seestar_nondso("Lunar_video", "Moon_20260201.mp4")
r = S4.run()
check("S4 fallback detects S50 from Solar_photo", "Seestar: S50" in r.stdout, r.stdout[:600])
check("S4 DSO lands in the S50 destination",
      count_fits(os.path.join(S4.sdest50, "M 45 - Pleiades", "M 45_sub Day 1")) == 1)
check("S4 Solar photo imported", count_fits(os.path.join(S4.sdest50, "Solar")) == 1)
check("S4 Lunar video imported",
      os.path.isfile(os.path.join(S4.sdest50, "Lunar Video", "Moon_20260201.mp4")))
led = S4.ledger()
check("S4 entries say S50",
      all(e["camera"] == "ZWO Seestar S50" for e in led["files"].values()
          if e.get("device") == "seestar"), "")

print("\n── Chain S5: SAFE cleanup accept + mixed-device scoping ──────")
S5 = teh.Env("S5", asiair=True, seestar=True)
S5.add_light("Plan", "M 81", "0001", dt="20260720-221000", focallen=749)
S5.add_seestar_sub("M 42", "20260119-210000")
S5.add_seestar_sub("M 42", "20260119-210500")
r = S5.run()   # headless: every prompt takes its default
check("S5 both devices in one run",
      "ASIAir:" in r.stdout and "Seestar:" in r.stdout, r.stdout[:600])
check("S5 headless cleanup defaults to No (source intact)",
      "SAFE" in r.stdout and os.path.isdir(os.path.join(S5.myworks, "M 42_sub")),
      r.stdout[-400:])
check("S5 ASIAir source never offered for cleanup",
      os.path.isdir(os.path.join(S5.cam, "Plan", "Light", "M 81")) and
      "ASIAir" not in r.stdout.split("fully imported + verified")[-1].split("Delete")[0])
led = S5.ledger()
a_entries = [e for e in led["files"].values() if e.get("device", "asiair") == "asiair"]
s_entries = [e for e in led["files"].values() if e.get("device") == "seestar"]
check("S5 ledger split by device", len(a_entries) == 1 and len(s_entries) == 2,
      f"a={len(a_entries)} s={len(s_entries)}")

# Accept path: drive the cleanup confirm through PROMPT_FN (app-mode contract)
S5B = teh.Env("S5B", asiair=False, seestar=True)
S5B.add_seestar_sub("M 42", "20260119-210000")
S5B.add_seestar_sub("M 42", "20260119-210500")
driver = r"""
import argparse, importlib.util, sys
spec = importlib.util.spec_from_file_location("eng", sys.argv[1])
eng = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eng)
def prompt_fn(q):
    return "y" if "Delete these SAFE" in q["prompt"] else q.get("default", "n")
eng.PROMPT_FN = prompt_fn
state = eng.State()
if not state.has_ledger():
    state.new_ledger()
sscan = eng.scan_seestar(state)
args = argparse.Namespace(dry_run=False, no_checksum=False, loose_cal=False,
                          explain_cal=False, all=False, clean_source_previews=False,
                          targets=None, verbose=False)
state.mark_cleared(sscan["relpaths"], device="seestar")
eng.run_seestar_import(state, sscan, args)
"""
r = subprocess.run([sys.executable, "-c", driver, SCRIPT], env=S5B.env,
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
check("S5 accepted cleanup removed the SAFE source folder",
      "Cleared" in r.stdout and not os.path.isdir(os.path.join(S5B.myworks, "M 42_sub")),
      r.stdout[-400:] + r.stderr[-400:])
led_b = S5B.ledger()
check("S5 cleared-from-camera flags set at deletion time",
      all(e.get("clearedFromCamera") for e in led_b["files"].values()
          if e.get("device") == "seestar"), str(list(led_b["files"].values())[:1]))
hist = open(os.path.join(S5B.state, "history.jsonl")).read()
check("S5 history logs the clear", "seestar-cleared" in hist)

r = S5.run("--report")
check("S5 report shows the Seestar section", "SEESTAR" in r.stdout.upper(), r.stdout[:400])
check("S5 cleared flags never leak to ASIAir entries",
      not any(e.get("clearedFromCamera")
              for e in S5.ledger()["files"].values()
              if e.get("device", "asiair") == "asiair"))

print("\n── Chain S6: mosaic panels + panel dedup ─────────────────────")
S6 = teh.Env("S6", asiair=False, seestar=True)
S6.add_seestar_sub("NGC 7000_mosaic", "20260701-220000")
S6.add_seestar_panel("NGC 7000_mosaic", "20260701-221500")
S6.add_seestar_panel("NGC 7000_mosaic", "20260701-223000")
S6.add_seestar_stack("NGC 7000_mosaic", 40, "20260701-224500")
r = S6.run()
disp70 = "NGC 7000 - North America Nebula (mosaic)"
check("S6 mosaic display name applied",
      os.path.isdir(os.path.join(S6.sdest30, disp70)), str(os.listdir(S6.sdest30)
      if os.path.isdir(S6.sdest30) else []))
check("S6 subs in mosaic Day folder",
      count_fits(os.path.join(S6.sdest30, disp70, "NGC 7000_mosaic_sub Day 1")) == 1)
check("S6 panels land in panels/",
      count_fits(os.path.join(S6.sdest30, disp70, "panels")) == 2)
r = S6.run()
check("S6 panels not re-imported on re-run",
      count_fits(os.path.join(S6.sdest30, disp70, "panels")) == 2, r.stdout[-300:])


print("\n── Chain S7: Seestar reconcile (old-script history) ──────────")
# Simulates Brett's real rollout: frames already imported to disk by the OLD
# bash script (incl. a renamed MW frame), then --baseline, then --reconcile.
S7 = teh.Env("S7", asiair=False, seestar=True)
p1 = S7.add_seestar_sub("M 27", "20260618-224402")
p2 = S7.add_seestar_sub("M 27", "20260618-224502")
mw = S7.add_seestar_sub("MilkyWay", "20260618-225010")
S7.add_seestar_stack("MilkyWay", 60, "20260618-231000")
# old-script layout at dest: subs under Day folder, MW renamed with DSO+stamp
old_day = os.path.join(S7.sdest30, "M 27 - Dumbbell Nebula", "M 27_sub Day 1")
os.makedirs(old_day, exist_ok=True)
shutil.copy2(p1, old_day)
shutil.copy2(p2, old_day)
old_mw = os.path.join(S7.sdest30, "Milky Way Core - M 27",
                      "Milky Way Core - M 27 Day 1")
os.makedirs(old_mw, exist_ok=True)
shutil.copy2(mw, os.path.join(old_mw, "MilkyWay_M 27_20260618-225010.fit"))

r = S7.run("--baseline")
check("S7 baseline audit sees the old-script folder",
      "M 27 - Dumbbell Nebula: destination folder present" in r.stdout, r.stdout[-600:])
r = S7.run("--reconcile")
check("S7 reconcile runs", r.returncode == 0, r.stderr[-300:])
led = S7.ledger()
subs = [e for e in led["files"].values()
        if e.get("device") == "seestar" and e.get("target") == "M 27"]
check("S7 Seestar subs upgraded to verified + sha",
      len(subs) == 2 and all(e["verifiedAtImport"] and e["sha256"] for e in subs),
      str(subs[:1]))
mws = [e for e in led["files"].values()
       if e.get("device") == "seestar" and e.get("target") == "MilkyWay"
       and e["filename"] == "20260618-225010.fit"]
check("S7 renamed MW frame matched via stamp index",
      mws and mws[0]["verifiedAtImport"], str(mws[:1]))
stk = [e for e in led["files"].values()
       if e.get("device") == "seestar" and e["filename"].startswith("Stacked_")]
check("S7 never-imported stack stays honest (unverified)",
      stk and not stk[0]["verifiedAtImport"])

# Mixed-target rescue (the Lion scenario): unbaseline strips ONLY unverified
r = S7.run("--unbaseline", "M 27")
led = S7.ledger()
m27 = [e for e in led["files"].values() if e.get("target") == "M 27"]
check("S7 unbaseline keeps verified entries", len(m27) == 2 and "kept 2 verified" in r.stdout,
      r.stdout[-300:])
r = S7.run("--unbaseline", "MilkyWay")
led = S7.ledger()
mw_left = [e for e in led["files"].values() if e.get("target") == "MilkyWay"]
check("S7 unbaseline removes only the unverified straggler",
      len(mw_left) == 1 and mw_left[0]["filename"] == "20260618-225010.fit",
      str([e["filename"] for e in mw_left]))

print("\n── Chain S8: night continuation + --merge-days ───────────────")
S8 = teh.Env("S8", asiair=False, seestar=True)
S8.add_seestar_sub("M 8", "20260817-205403")
S8.add_seestar_sub("M 8", "20260817-205843")
S8.add_seestar_stack("M 8", 30, "20260817-205900")   # stack lives at ROOT
r = S8.run()   # first (interrupted-equivalent) import → Day 1
disp8 = "M 8 - Lagoon Nebula"
d1 = os.path.join(S8.sdest30, disp8, "M 8_sub Day 1")
check("S8 first partial import lands in Day 1", count_fits(d1) == 2, r.stdout[-300:])
S8.add_seestar_sub("M 8", "20260817-210202")   # the resume: same night,
S8.add_seestar_sub("M 8", "20260817-210234")   # more frames on camera
r = S8.run()
check("S8 resumed import CONTINUES into Day 1 (same observing night)",
      count_fits(d1) == 4
      and not os.path.isdir(os.path.join(S8.sdest30, disp8, "M 8_sub Day 2")),
      r.stdout[-300:])
S8.add_seestar_sub("M 8", "20260818-213000")   # genuinely new night
r = S8.run()
d2 = os.path.join(S8.sdest30, disp8, "M 8_sub Day 2")
check("S8 a new night still opens Day 2", count_fits(d2) == 1, r.stdout[-300:])
# fabricate the historic damage: strand one Day-1 file in a fake Day 3
d3 = os.path.join(S8.sdest30, disp8, "M 8_sub Day 3")
os.makedirs(d3)
led = S8.ledger()
entmv = next(e for e in led["files"].values()
             if e.get("dayNumber") == 1 and e["filename"].endswith("205843.fit"))
shutil.move(os.path.join(d1, entmv["filename"]), os.path.join(d3, entmv["filename"]))
entmv["dest"] = d3
entmv["dayNumber"] = 3
# live-bug reproduction: the root-dwelling STACK also carries a merged-day
# number — merge must leave it at the project root untouched
entstk = next(e for e in led["files"].values() if e.get("sourceType") == "stack")
entstk["dayNumber"] = 3
with open(os.path.join(S8.state, "ledger.json"), "w") as f:
    json.dump(led, f)
r = S8.run("--merge-days", "M 8", "1", "3")
check("S8 --merge-days moves the strays home and removes the empty Day",
      count_fits(d1) == 4 and not os.path.isdir(d3), r.stdout[-400:])
led = S8.ledger()
check("S8 merge rewrote ledger dest + dayNumber for subs",
      all(e.get("dayNumber") == 1 and e.get("dest") == d1
          for e in led["files"].values()
          if e.get("target") == "M 8" and e.get("sourceType") == "sub"
          and "20260817" in e["filename"]),
      r.stdout[-300:])
stk_after = next(e for e in led["files"].values() if e.get("sourceType") == "stack")
proot = os.path.join(S8.sdest30, disp8)
check("S8 merge left the ROOT stack untouched (live-bug regression)",
      stk_after["dest"].rstrip("/") == proot.rstrip("/")
      and os.path.isfile(os.path.join(proot, stk_after["filename"])),
      str(stk_after["dest"]))
check("S8 merge logged a history event", "days-merged" in
      open(os.path.join(S8.state, "history.jsonl")).read(), "no event")
# renumber: close a gap by renaming Day 2 → Day 5 and back
r = S8.run("--renumber-day", "M 8", "2", "5")
d5 = os.path.join(S8.sdest30, disp8, "M 8_sub Day 5")
led = S8.ledger()
check("S8 --renumber-day renames folder and rewrites ledger",
      os.path.isdir(d5) and not os.path.isdir(d2) and count_fits(d5) == 1
      and all(e.get("dayNumber") == 5 and e.get("dest") == d5
              for e in led["files"].values()
              if e.get("target") == "M 8" and "20260818" in e.get("filename", "")
              and e.get("sourceType") == "sub"),
      r.stdout[-300:])

# C2 / H5 of the 14 Dec review (1.19.3): two Days that each hold a file of
# one name are never merged (the second move wrote over the first), letter
# case does not make two names; and --dry-run is refused by the commands that
# have no preview, before anything is touched
def s8_days(tag, names):
    e = teh.Env(tag, asiair=False, seestar=True)
    base = os.path.join(e.sdest30, "T"); rows = {}; dirs = {}
    for day, (fn, data) in names.items():
        d = os.path.join(base, f"T_sub Day {day}"); os.makedirs(d, exist_ok=True); dirs[day] = d
        with open(os.path.join(d, fn), "wb") as f:
            f.write(data)
        rows[f"MyWorks/T_sub/night{day}/{fn}"] = {
            "target": "T", "dayNumber": day, "dest": d, "filename": fn, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "verifiedAtImport": True, "device": "seestar"}
    os.makedirs(e.state, exist_ok=True)
    with open(os.path.join(e.state, "ledger.json"), "w") as f:
        json.dump({"version": 1, "files": rows, "calibration": {}}, f)
    return e, dirs
def s8_tree(dirs):
    return {day: {n: open(os.path.join(d, n), "rb").read() for n in sorted(os.listdir(d))} if os.path.isdir(d) else None
            for day, d in dirs.items()}
for tag, n2, n3 in (("S8c", "x.fit", "x.fit"), ("S8d", "x.fit", "X.FIT")):
    e8, d8 = s8_days(tag, {1: ("y.fit", b"Y" * 10), 2: (n2, b"night two " * 5), 3: (n3, b"night three" * 5)})
    before, led_before = s8_tree(d8), e8.ledger()
    r = e8.run("--merge-days", "T", "1", "2", "3")
    check(f"C2 two Days each holding {n2} / {n3}: the merge is refused, every file and the ledger as they were",
          "Merge aborted" in r.stdout + r.stderr and s8_tree(d8) == before and e8.ledger()["files"] == led_before["files"],
          (r.stdout + r.stderr)[-400:])
e8, d8 = s8_days("S8e", {1: ("a.fit", b"a" * 9), 2: ("b.fit", b"b" * 9)})
before = s8_tree(d8)
r = e8.run("--dry-run", "--merge-days", "T", "1", "2")
check("H5 --dry-run --merge-days is refused (exit 2) and nothing moves",
      r.returncode == 2 and "not supported" in r.stdout + r.stderr and s8_tree(d8) == before, (r.stdout + r.stderr)[-300:])
led8 = open(os.path.join(e8.state, "ledger.json"), "rb").read()
h5 = [e8.run("--dry-run", *a) for a in (["--renumber-day", "T", "1", "7"], ["--set-filter", "T", "Ha"],
                                        ["--unbaseline", "T"], ["--skip-target", "T"], ["--unskip-target", "T"])]
check("H5 ...and so are --renumber-day, --set-filter, --unbaseline, --skip-target and --unskip-target: "
      "the folders, the ledger and the skip list untouched",
      all(x.returncode == 2 and "not supported" in x.stdout + x.stderr for x in h5) and s8_tree(d8) == before
      and open(os.path.join(e8.state, "ledger.json"), "rb").read() == led8
      and not os.path.exists(os.path.join(e8.state, "skiplist.json")),
      " | ".join((x.stdout + x.stderr)[-120:] for x in h5))
r = e8.run("--merge-days", "T", "1", "2")
check("C2 control: a merge with no clash still works",
      s8_tree(d8) == {1: {"a.fit": b"a" * 9, "b.fit": b"b" * 9}, 2: None}, (r.stdout + r.stderr)[-300:])

print("\n── Chain S9: two Seestars, one sky (original S30) ────────────")
S9 = teh.Env("S9", asiair=False, seestar=True)
S9.add_seestar_sub("M 8", "20260817-210000")
S9.add_seestar_sub("M 8", "20260817-210500")
r = S9.run()   # the S30 Pro's night
disp9 = "M 8 - Lagoon Nebula"
pro_d1 = os.path.join(S9.sdest30, disp9, "M 8_sub Day 1")
check("S9 Pro import lands in the Pro tree Day 1", count_fits(pro_d1) == 2,
      r.stdout[-300:])
# swap cameras: the ORIGINAL S30 arrives carrying its own night of M 8
shutil.rmtree(os.path.join(S9.myworks, "M 8_sub"))
S9.add_seestar_sub("M 8", "20260818-220000", creator="ZWO Seestar S30")
S9.add_seestar_sub("M 8", "20260818-220500", creator="ZWO Seestar S30")
r = S9.run()
check("S9 original S30 detected with its own destination",
      "Seestar: S30 — destination" in r.stdout and S9.sdest30o in r.stdout,
      r.stdout[-400:])
orig_d1 = os.path.join(S9.sdest30o, disp9, "M 8_sub Day 1")
check("S9 original S30 gets its OWN tree and its OWN Day 1",
      count_fits(orig_d1) == 2 and count_fits(pro_d1) == 2, r.stdout[-300:])
led = S9.ledger()
pro_ents = [e for e in led["files"].values()
            if e.get("camera") == "ZWO Seestar S30 Pro" and e.get("origin") == "import"]
s30_ents = [e for e in led["files"].values()
            if e.get("camera") == "ZWO Seestar S30" and e.get("origin") == "import"]
check("S9 entries carry their own camera identity + independent Day numbers",
      len(pro_ents) == 2 and len(s30_ents) == 2
      and all(e["dayNumber"] == 1 for e in s30_ents), str(len(s30_ents)))
check("S9 the S30's import did NOT flag the Pro's files as cleared",
      not any(e.get("clearedFromCamera") for e in pro_ents),
      str([e.get("clearedFromCamera") for e in pro_ents]))

print("\n── Chain S10: Seestar S50 Pro — fourth camera, own identity ──")
S10 = teh.Env("S10", asiair=False, seestar=True)
# Phase A: a brand-new S50 Pro arrives — DSO subs + a Solar photo (four worlds)
S10.add_seestar_sub("M 8", "20260904-213000", creator="Seestar S50 Pro")
S10.add_seestar_sub("M 8", "20260904-213500", creator="Seestar S50 Pro")
S10.add_seestar_nondso("Solar_photo", "Sun_20260904-120000.fit",
                       creator="Seestar S50 Pro")
r = S10.run()
disp10 = "M 8 - Lagoon Nebula"
check("S10 S50 Pro detected with its OWN destination (not the S50's)",
      f"Seestar: S50 Pro — destination {S10.sdest50p}" in r.stdout,
      r.stdout[-400:])
p50_d1 = os.path.join(S10.sdest50p, disp10, "M 8_sub Day 1")
check("S10 subs land in the S50 Pro tree Day 1", count_fits(p50_d1) == 2,
      r.stdout[-300:])
check("S10 non-DSO modes are live for the S50 Pro (Solar photo imported)",
      count_fits(os.path.join(S10.sdest50p, "Solar")) == 1, r.stdout[-400:])
led = S10.ledger()
p50_ents = [e for e in led["files"].values()
            if e.get("camera") == "ZWO Seestar S50 Pro" and e.get("origin") == "import"]
check("S10 ledger entries carry the S50 Pro camera + scope identity",
      len(p50_ents) == 3 and all(e.get("scope") == "Seestar S50 Pro"
                                 for e in p50_ents), str(len(p50_ents)))
# Phase B: swap to a PLAIN S50 shooting the same target — must stay separate
shutil.rmtree(os.path.join(S10.myworks, "M 8_sub"))
shutil.rmtree(os.path.join(S10.myworks, "Solar_photo"))
S10.add_seestar_sub("M 8", "20260905-220000", creator="ZWO Seestar S50")
r = S10.run()
check("S10 plain S50 still detected as S50 with its own destination",
      f"Seestar: S50 — destination {S10.sdest50}" in r.stdout,
      r.stdout[-400:])
s50_d1 = os.path.join(S10.sdest50, disp10, "M 8_sub Day 1")
check("S10 S50 gets its OWN tree and OWN Day 1; Pro tree untouched",
      count_fits(s50_d1) == 1 and count_fits(p50_d1) == 2, r.stdout[-300:])
led = S10.ledger()
p50_ents = [e for e in led["files"].values()
            if e.get("camera") == "ZWO Seestar S50 Pro" and e.get("origin") == "import"]
check("S10 the S50's import did NOT flag the S50 Pro's files as cleared",
      not any(e.get("clearedFromCamera") for e in p50_ents),
      str([e.get("clearedFromCamera") for e in p50_ents]))
# Phase C: CREATOR spelling variant ("SeestarS50Pro", no spaces) must map to
# the SAME S50 Pro identity — and continue its day numbering, not restart it
shutil.rmtree(os.path.join(S10.myworks, "M 8_sub"))
S10.add_seestar_sub("M 8", "20260906-213000", creator="SeestarS50Pro")
r = S10.run()
p50_d2 = os.path.join(S10.sdest50p, disp10, "M 8_sub Day 2")
check("S10 creator-spelling variant maps to the same S50 Pro identity (Day 2)",
      "Seestar: S50 Pro — destination" in r.stdout and count_fits(p50_d2) == 1,
      r.stdout[-400:])

print("\n── Chain S11: SAFE means EVERY file (JPEGs, rogue files) ─────")
S11 = teh.Env("S11", asiair=False, seestar=True)
# Solar shots land as FIT + JPG pairs — both must back up, both must clear
S11.add_seestar_nondso("Solar_photo", "Sun_20260905-110000.fit",
                       creator="Seestar S50 Pro")
with open(os.path.join(S11.myworks, "Solar_photo", "Sun_20260905-110000.jpg"),
          "wb") as f:
    f.write(b"\xff\xd8\xff\xe0JPGDATA-sun" + b"x" * 500)
STDIN_Y = {"ASTRO_STDIN_PROMPTS": "1"}   # let piped answers reach prompts
# first prompt is the baseline offer (decline), second the cleanup card (YES)
r = S11.run(stdin="n\ny\n", extra_env=STDIN_Y)
check("S11 Solar FIT and JPG both imported (JPEGs are data too)",
      os.path.isfile(os.path.join(S11.sdest50p, "Solar", "Sun_20260905-110000.fit"))
      and os.path.isfile(os.path.join(S11.sdest50p, "Solar", "Sun_20260905-110000.jpg")),
      r.stdout[-500:])
led = S11.ledger()
check("S11 the JPG is ledgered + verified like any frame",
      any(e.get("filename") == "Sun_20260905-110000.jpg" and e.get("verifiedAtImport")
          for e in led["files"].values()))
check("S11 fully-proven Solar folder cleared on Yes (nothing left behind)",
      not os.path.isdir(os.path.join(S11.myworks, "Solar_photo")), r.stdout[-500:])
# A folder holding ANY file the tool did not prove backed up is NEVER offered
S11.add_seestar_sub("M 42", "20260905-210000", creator="Seestar S50 Pro")
rogue = os.path.join(S11.myworks, "M 42_sub", "focus-notes.txt")
with open(rogue, "w") as f:
    f.write("HFD 2.1 at 220am")
r = S11.run(stdin="y\n", extra_env=STDIN_Y)
check("S11 folder with an unproven file is NOT offered as SAFE (survives a Yes)",
      os.path.isdir(os.path.join(S11.myworks, "M 42_sub")) and os.path.isfile(rogue)
      and count_fits(os.path.join(S11.sdest50p, "M 42 - Orion Nebula",
                                  "M 42_sub Day 1")) == 1,
      r.stdout[-500:])
# Unknown MyWorks folders: on camera, unreadable by this tool — say so loudly
os.makedirs(os.path.join(S11.myworks, "WideField_live"), exist_ok=True)
teh.make_seestar_fits(os.path.join(S11.myworks, "WideField_live", "pano_001.fit"),
                      creator="Seestar S50 Pro", uniq="wf-pano-1")
r = S11.run("--scan-only")
check("S11 unrecognised MyWorks folders are loudly reported, never silent",
      "NOT handled" in r.stdout and "WideField_live/" in r.stdout,
      r.stdout[:400])
check("S11 scan-only emits an ATTENTION count for the watcher notification",
      "ASIAIR-SCAN|ATTENTION|1" in r.stdout, r.stdout[:400])
# Stack JPGs must be in the scan's relpath set — a --report right after an
# import must NOT flag them "cleared from camera" while they still sit there
S11.add_seestar_sub("M 45", "20260906-201000", creator="Seestar S50 Pro")
S11.add_seestar_stack("M 45", 25, "20260906-203000", creator="Seestar S50 Pro")
sjpg = os.path.join(S11.myworks, "M 45",
                    "Stacked_25_M 45_10.0s_IRCUT_20260906-203000.jpg")
with open(sjpg, "wb") as f:
    f.write(b"\xff\xd8\xff\xe0JPG-m45" + b"y" * 300)
r = S11.run()
r = S11.run("--report")
led = S11.ledger()
sj = [e for e in led["files"].values() if e.get("sourceType") == "stack-jpg"]
check("S11 stack JPG imported+ledgered and NOT falsely marked cleared by --report",
      len(sj) == 1 and sj[0].get("verifiedAtImport")
      and not sj[0].get("clearedFromCamera"),
      str(sj))

print("\n── Chain S12: cleanup cleared-flags are camera-scoped ────────")
S12 = teh.Env("S12", asiair=False, seestar=True)
S12.add_seestar_sub("M 45", "20260901-201000", creator="Seestar S50 Pro")
r = S12.run()                     # Pro imports M 45; card untouched (default No)
shutil.rmtree(os.path.join(S12.myworks, "M 45_sub"))
S12.add_seestar_sub("M 45", "20260902-201000", creator="ZWO Seestar S50")
r = S12.run(stdin="y\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
# ^ the S50 imports the same-named target and the user clears ITS card
led = S12.ledger()
pro12 = [e for e in led["files"].values()
         if e.get("camera") == "ZWO Seestar S50 Pro" and e.get("origin") == "import"]
s5012 = [e for e in led["files"].values()
         if e.get("camera") == "ZWO Seestar S50" and e.get("origin") == "import"]
check("S12 clearing the S50's folder flags ONLY the S50's ledger entries",
      s5012 and all(e.get("clearedFromCamera") for e in s5012)
      and pro12 and not any(e.get("clearedFromCamera") for e in pro12),
      f"pro={[e.get('clearedFromCamera') for e in pro12]} "
      f"s50={[e.get('clearedFromCamera') for e in s5012]}")

print("\n── Chain S13: identity refusals (unknown / mixed creators) ───")
S13 = teh.Env("S13", asiair=False, seestar=True)
S13.add_seestar_sub("M 51", "20260903-221000", creator="Seestar X99")
r = S13.run()
check("S13 unknown Seestar identity REFUSES to import (no guessed tree)",
      r.returncode != 0 and "unrecognised Seestar identity"
      in (r.stdout + r.stderr)
      and "Traceback" not in r.stderr   # a designed refusal, not a crash
      and not os.path.isdir(os.path.join(S13.sdest30, "M 51 - Whirlpool Galaxy")),
      (r.stdout + r.stderr)[-400:])
shutil.rmtree(os.path.join(S13.myworks, "M 51_sub"))
S13.add_seestar_sub("M 51", "20260903-221000", creator="ZWO Seestar S30 Pro")
S13.add_seestar_sub("M 52", "20260903-222000", creator="ZWO Seestar S50")
r = S13.run()
check("S13 two identities on one volume refuse the import (mixed leftovers)",
      r.returncode != 0 and "two different Seestar identities"
      in (r.stdout + r.stderr), (r.stdout + r.stderr)[-400:])

print("\n── Chain S14: Milky Way nights continue + survive archiving ──")
S14 = teh.Env("S14", asiair=False, seestar=True)
S14.add_seestar_sub("M 8", "20260910-220000")
S14.add_seestar_stack("M 8", 40, "20260910-221500")
S14.add_seestar_sub("MilkyWay", "20260910-221000")
r = S14.run()
mwd = "Milky Way Core - M 8"
mw_day1 = os.path.join(S14.sdest30, mwd, f"{mwd} Day 1")
check("S14 MW night lands in Day 1", count_fits(mw_day1) == 1, r.stdout[-400:])
# resumed import, SAME night (the yanked-cable case) → same Day folder
S14.add_seestar_sub("MilkyWay", "20260910-234500")
r = S14.run()
check("S14 same-night MW resume continues into Day 1 (no fragmentation)",
      count_fits(mw_day1) == 2
      and not os.path.isdir(os.path.join(S14.sdest30, mwd, f"{mwd} Day 2")),
      r.stdout[-400:])
# archive the MW folder off disk; a NEW night must become Day 2, not Day 1
shutil.move(os.path.join(S14.sdest30, mwd),
            os.path.join(S14.sdest30, mwd + " ARCHIVED"))
S14.add_seestar_stack("M 8", 60, "20260911-222000")   # night-2 pairing anchor
S14.add_seestar_sub("MilkyWay", "20260911-221000")
r = S14.run()
led = S14.ledger()
mw_new = [e for e in led["files"].values()
          if e.get("sourceType") == "mw" and "20260911" in e.get("filename", "")]
check("S14 archived MW history still counts — new night is Day 2",
      mw_new and all(e.get("dayNumber") == 2 for e in mw_new)
      and os.path.isdir(os.path.join(S14.sdest30, mwd, f"{mwd} Day 2")),
      str([e.get("dayNumber") for e in mw_new]) + r.stdout[-300:])
# THE pass-2 BLOCKER repro: an MW folder holds one keeper PER SESSION. A
# lower-N keeper whose own session never bucketed (no subs) stays unledgered
# — the old "superseded stack" exemption would have let a Yes DELETE it.
S14.add_seestar_stack("MilkyWay", 10, "20260912-200000")   # orphan session
S14.add_seestar_sub("MilkyWay", "20260912-221000")
S14.add_seestar_stack("MilkyWay", 200, "20260912-223000")  # this session's keeper
S14.add_seestar_stack("M 8", 80, "20260912-221500")        # pairing anchor
r = S14.run(stdin="y\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
check("S14 MW folder with an unledgered session keeper is NOT SAFE, survives a Yes",
      os.path.isdir(os.path.join(S14.myworks, "MilkyWay"))
      and os.path.isfile(os.path.join(
          S14.myworks, "MilkyWay",
          "Stacked_10_MilkyWay_10.0s_IRCUT_20260912-200000.fit"))
      and "NOT SAFE" in r.stdout and "Stacked_10" in r.stdout,
      r.stdout[-600:])

print("\n── Chain S15: stack-only projects (sub saving OFF, the default) ──")
S15 = teh.Env("S15", asiair=False, seestar=True)
S15.add_seestar_stack("M 101", 30, "20260913-221000")
with open(os.path.join(S15.myworks, "M 101",
                       "Stacked_30_M 101_10.0s_IRCUT_20260913-221000.jpg"),
          "wb") as f:
    f.write(b"\xff\xd8\xff\xe0JPG-m101" + b"z" * 200)
# an unrelated _sub target with no project dir must NOT adopt "M 101"
# via prefix matching (M 1 is a prefix of M 101 — the pass-2 matcher fix)
S15.add_seestar_sub("M 1", "20260913-220000")
r = S15.run(stdin="n\ny\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
d101 = os.path.join(S15.sdest30, "M 101 - Pinwheel Galaxy")
check("S15 stack-only project imports (stack + JPG, no Day folder)",
      count_fits(d101) == 1
      and os.path.isfile(os.path.join(
          d101, "Stacked_30_M 101_10.0s_IRCUT_20260913-221000.jpg"))
      and not any("Day" in x for x in os.listdir(d101)),
      r.stdout[-500:])
check("S15 stack-only folder cleared on Yes (fully proven, ledgered)",
      not os.path.isdir(os.path.join(S15.myworks, "M 101")), r.stdout[-400:])
led = S15.ledger()
m1 = [e for e in led["files"].values()
      if e.get("target") == "M 1" and e.get("origin") == "import"]
check("S15 'M 1' did NOT adopt 'M 101' as its project dir (exact match only)",
      len(m1) == 1 and m1[0].get("sourceType") == "sub"
      and count_fits(os.path.join(S15.sdest30, "M 1 - Crab Nebula",
                                  "M 1_sub Day 1")) == 1,
      str(m1))

print("\n── Chain S16: per-sub JPEG riders, OPT-IN since 1.4.2 ─────────")
S16 = teh.Env("S16", asiair=False, seestar=True)
S16.env["SEESTAR_IMPORT_SUB_JPEGS"] = "1"   # riders are off by default since 1.4.2

def s16_add(stamp, jpg=True, target="M 33"):
    """S50 Pro naming form: Light_<t>_30.0s_IRCUT_<stamp>.fit (+ .jpg twin)."""
    base = f"Light_{target}_30.0s_IRCUT_{stamp}"
    fp = os.path.join(S16.myworks, f"{target}_sub", base + ".fit")
    teh.make_seestar_fits(fp, creator="Seestar S50 Pro", exptime=30.0,
                          dateobs=teh.stamp_to_dateobs(stamp),
                          uniq=f"s16-{stamp}")
    if jpg:
        with open(os.path.join(S16.myworks, f"{target}_sub", base + ".jpg"),
                  "wb") as f:
            f.write(b"\xff\xd8\xff\xe0" + stamp.encode() + b"j" * 400)

# Phase A — fresh import: FITs and their JPEG twins land together
s16_add("20260905-013205")
s16_add("20260905-013238")
r = S16.run(stdin="n\ny\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
d16 = os.path.join(S16.sdest50p, "M 33 - Triangulum Galaxy", "M 33_sub Day 1")
check("S16 JPEG twins land in the Day folder beside their FITs",
      count_fits(d16) == 2
      and os.path.isfile(os.path.join(
          d16, "Light_M 33_30.0s_IRCUT_20260905-013205.jpg"))
      and os.path.isfile(os.path.join(
          d16, "Light_M 33_30.0s_IRCUT_20260905-013238.jpg")),
      r.stdout[-500:])
led = S16.ledger()
sjp = [e for e in led["files"].values() if e.get("sourceType") == "sub-jpg"]
check("S16 sub-jpg entries verified, camera-tagged, day-numbered",
      len(sjp) == 2 and all(e.get("verifiedAtImport") and e.get("dayNumber") == 1
                            and e.get("camera") == "ZWO Seestar S50 Pro"
                            for e in sjp), str(sjp[:1]))
check("S16 fully-proven folder (FITs + JPEGs) cleared on Yes",
      not os.path.isdir(os.path.join(S16.myworks, "M 33_sub")), r.stdout[-400:])

# Phase B — CATCH-UP (Brett's live 2026-09-05 state): FITs imported on an
# older build, JPEG twins still on camera. They must join the FITs' OWN Day
# folder via the ledger sibling lookup — never a fresh Day number.
s16_add("20260906-013205", jpg=False)
r = S16.run()                              # night 2 FITs alone → Day 2
s16_add("20260906-013205", jpg=True)       # ...now the twin appears
r = S16.run(stdin="y\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
d16b = os.path.join(S16.sdest50p, "M 33 - Triangulum Galaxy", "M 33_sub Day 2")
led = S16.ledger()
catchup = [e for e in led["files"].values()
           if e.get("sourceType") == "sub-jpg" and "20260906" in e.get("filename", "")]
check("S16 catch-up JPEG joins its sibling FIT's Day 2 (not a new day)",
      os.path.isfile(os.path.join(
          d16b, "Light_M 33_30.0s_IRCUT_20260906-013205.jpg"))
      and len(catchup) == 1 and catchup[0].get("dayNumber") == 2,
      r.stdout[-500:])
check("S16 catch-up run re-arms the cleanup offer and Yes clears the folder",
      not os.path.isdir(os.path.join(S16.myworks, "M 33_sub")), r.stdout[-400:])

print("\n── Chain S17: camera re-saves its stack → re-copy, re-verify ──")
S17 = teh.Env("S17", asiair=False, seestar=True)
S17.add_seestar_sub("M 27", "20260907-213000", creator="Seestar S50 Pro")
spath = S17.add_seestar_stack("M 27", 120, "20260907-215500",
                              creator="Seestar S50 Pro")
r = S17.run()                       # first import: sub + stack, default No
disp17 = "M 27 - Dumbbell Nebula"
sdst = os.path.join(S17.sdest50p, disp17, os.path.basename(spath))
size0 = os.path.getsize(sdst)
# The S50 Pro re-saves the stack after a session (annotation pass) — the
# camera copy changes while our dest copy holds the OLD bytes
with open(spath, "ab") as f:
    f.write(b"ANNOTATED-LAYER" * 64)
newsize = os.path.getsize(spath)
r = S17.run(stdin="y\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
led = S17.ledger()
sent = [e for e in led["files"].values() if e.get("sourceType") == "stack"
        and e.get("target") == "M 27"]
sdst2 = sdst[:-4] + "__r2.fit"       # 1.19.3 (C3): the earlier copy is never replaced; the new one goes beside it
check("S17 changed stack copied again and re-verified, beside the earlier copy (which is not replaced)",
      os.path.isfile(sdst2) and os.path.getsize(sdst2) == newsize and newsize > size0
      and os.path.getsize(sdst) == size0, r.stdout[-400:])
check("S17 ledger updated to the camera's new stack bytes",
      len(sent) == 1 and sent[0].get("size") == newsize and sent[0].get("filename") == os.path.basename(sdst2)
      and sent[0].get("verifiedAtImport"), str(sent))
check("S17 with the refreshed stack proven, Yes clears the folder",
      not os.path.isdir(os.path.join(S17.myworks, "M 27_sub"))
      and not os.path.isdir(os.path.join(S17.myworks, "M 27")),
      r.stdout[-400:])

print("\n── Chain S18: one stack per night, archive never pruned (1.3.1) ──")
S18 = teh.Env("S18", asiair=False, seestar=True)
# Night 1: two stacks on the camera (20 then 50). Night 2: one stack (90).
S18.add_seestar_sub("M 27", "20260901-224402")
S18.add_seestar_stack("M 27", 20, "20260901-223000")   # night 1, superseded
S18.add_seestar_stack("M 27", 50, "20260901-230000")   # night 1 keeper
S18.add_seestar_sub("M 27", "20260902-224402")
S18.add_seestar_stack("M 27", 90, "20260902-231500")   # night 2 keeper
r = S18.run()
disp = "M 27 - Dumbbell Nebula"
tdir = os.path.join(S18.sdest30, disp)
def stacks_on_disk():
    return sorted(f for f in os.listdir(tdir) if f.startswith("Stacked_") and f.endswith(".fit"))
check("S18 one keeper per night: both nights' stacks archived, night-1 loser not",
      stacks_on_disk() == ["Stacked_50_M 27_10.0s_IRCUT_20260901-230000.fit",
                           "Stacked_90_M 27_10.0s_IRCUT_20260902-231500.fit"],
      str(stacks_on_disk()) + r.stdout[-300:])
led = S18.ledger()
stk = {e["filename"]: e for e in led["files"].values() if e.get("sourceType") == "stack"}
check("S18 stack entries carry night and subCount",
      stk.get("Stacked_50_M 27_10.0s_IRCUT_20260901-230000.fit", {}).get("night") == "2026-09-01"
      and stk["Stacked_50_M 27_10.0s_IRCUT_20260901-230000.fit"].get("subCount") == 50
      and stk.get("Stacked_90_M 27_10.0s_IRCUT_20260902-231500.fit", {}).get("subCount") == 90,
      str(stk))
check("S18 night-1 superseded stack on camera does not block SAFE (winner verified)",
      "NOT SAFE" not in r.stdout and disp in r.stdout.split("fully imported + verified")[-1],
      r.stdout[-500:])
# THE regression: camera cleared, fresh project starts at a LOW N on a new night.
# The archived higher-N stacks must survive the next import untouched.
shutil.rmtree(os.path.join(S18.myworks, "M 27_sub"))
shutil.rmtree(os.path.join(S18.myworks, "M 27"))
S18.add_seestar_sub("M 27", "20260910-224402")
S18.add_seestar_stack("M 27", 7, "20260910-230000")    # night 3, low N
r = S18.run()
check("S18 archived stacks survive an import whose camera stack has a lower N",
      stacks_on_disk() == ["Stacked_50_M 27_10.0s_IRCUT_20260901-230000.fit",
                           "Stacked_7_M 27_10.0s_IRCUT_20260910-230000.fit",
                           "Stacked_90_M 27_10.0s_IRCUT_20260902-231500.fit"],
      str(stacks_on_disk()) + r.stdout[-300:])
check("S18 nothing is ever logged as removed", "Removed older stack" not in r.stdout,
      r.stdout[-300:])
# Same night, higher N arrives later (camera re-stacked): the older keeper is
# reported as superseded and LEFT IN PLACE, then --tidy-stacks offers it.
S18.add_seestar_stack("M 27", 12, "20260910-234500")   # night 3, outranks 7
r = S18.run()
check("S18 same-night higher stack imported, older left in place and reported",
      "Stacked_7_M 27_10.0s_IRCUT_20260910-230000.fit" in stacks_on_disk()
      and "Stacked_12_M 27_10.0s_IRCUT_20260910-234500.fit" in stacks_on_disk()
      and "Superseded stack left in place" in r.stdout,
      str(stacks_on_disk()) + r.stdout[-400:])
r = S18.run("--tidy-stacks", "--dry-run")
check("S18 --tidy-stacks --dry-run lists only the same-night loser",
      "Stacked_7_" in r.stdout and "Stacked_50_" not in r.stdout
      and "Stacked_90_" not in r.stdout and "Nothing removed" in r.stdout
      and "Stacked_7_M 27_10.0s_IRCUT_20260910-230000.fit" in stacks_on_disk(),
      r.stdout[-500:])
r = S18.run("--tidy-stacks", stdin="no\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
check("S18 --tidy-stacks without typed DELETE keeps everything",
      "Stacked_7_M 27_10.0s_IRCUT_20260910-230000.fit" in stacks_on_disk(), r.stdout[-300:])
r = S18.run("--tidy-stacks", stdin="DELETE\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
led = S18.ledger()
tid = [e for e in led["files"].values() if e.get("filename", "").startswith("Stacked_7_")]
check("S18 typed DELETE removes the loser; ledger row kept and marked tidied",
      "Stacked_7_M 27_10.0s_IRCUT_20260910-230000.fit" not in stacks_on_disk()
      and len(stacks_on_disk()) == 3 and tid and tid[0].get("tidiedAt"),
      str(stacks_on_disk()) + str(tid))
rp = os.path.join(S18.receipts, "Seestar S30 Pro")
recs = [json.load(open(os.path.join(rp, f))) for f in sorted(os.listdir(rp))]
nights_seen = {x["night"] for rc in recs for ss in rc["sessions"] for x in ss.get("stacks", [])}
check("S18 receipts list per-night stacks",
      nights_seen == {"2026-09-01", "2026-09-02", "2026-09-10"}, str(nights_seen))

print("\n── Chain S19: per-sub JPEG previews are NOT imported (1.4.2) ──")
def s19_add(env, stamp, jpg=True, target="M 33"):
    base = f"Light_{target}_30.0s_IRCUT_{stamp}"
    fp = os.path.join(env.myworks, f"{target}_sub", base + ".fit")
    teh.make_seestar_fits(fp, creator="Seestar S50 Pro", exptime=30.0,
                          dateobs=teh.stamp_to_dateobs(stamp), uniq=f"{env.root}-{stamp}")
    if jpg:
        with open(os.path.join(env.myworks, f"{target}_sub", base + ".jpg"), "wb") as f:
            f.write(b"\xff\xd8\xff\xe0" + stamp.encode() + b"p" * 300)
    return base

S19 = teh.Env("S19", asiair=False, seestar=True)
Y19 = {"ASTRO_STDIN_PROMPTS": "1"}
s19_add(S19, "20260919-013205")
s19_add(S19, "20260919-013238")
stk = S19.add_seestar_stack("M 33", 2, "20260919-020000", creator="Seestar S50 Pro")
with open(stk[:-4] + ".jpg", "wb") as f:
    f.write(b"\xff\xd8\xff\xe0stackjpg" + b"s" * 200)
r = S19.run(stdin="n\ny\n", extra_env=Y19)
d19 = os.path.join(S19.sdest50p, "M 33 - Triangulum Galaxy", "M 33_sub Day 1")
check("S19 FITs import; their JPEG previews do not",
      count_fits(d19) == 2 and not [x for x in os.listdir(d19) if x.lower().endswith(".jpg")],
      str(os.listdir(d19)) + r.stdout[-300:])
led = S19.ledger()
check("S19 no sub-jpg ledger entries by default",
      not [e for e in led["files"].values() if e.get("sourceType") in ("sub-jpg", "mw-jpg")])
check("S19 the stack's own JPG still imports, verified",
      any(e.get("sourceType") == "stack-jpg" and e.get("verifiedAtImport")
          for e in led["files"].values()))
check("S19 cleanup still offered and clears: previews of proven FITs are not data",
      not os.path.isdir(os.path.join(S19.myworks, "M 33_sub")), r.stdout[-400:])
# a second night, cleanup declined: its previews must not show as new work
s19_add(S19, "20260920-013205")
r = S19.run()
r = S19.run("--scan-only")
check("S19 a target whose only leftovers are previews reports nothing new",
      "ASIAIR-SCAN|COUNT|0" in r.stdout, r.stdout[:300])
# a JPEG with NO FIT twin is the only copy of something: it still blocks
orphan = "Light_M 33_30.0s_IRCUT_20260920-030000.jpg"
with open(os.path.join(S19.myworks, "M 33_sub", orphan), "wb") as f:
    f.write(b"\xff\xd8\xff\xe0orphan" + b"o" * 200)
r = S19.run(stdin="y\n", extra_env=Y19)
check("S19 a JPEG with no FIT twin is never silent: reported NOT handled, left on camera",
      os.path.isfile(os.path.join(S19.myworks, "M 33_sub", orphan))
      and "NOT handled" in r.stdout and "JPEGs with no FIT" in r.stdout, r.stdout[-500:])
r = S19.run("--scan-only")
check("S19 the orphan raises the watcher's attention count",
      "ASIAIR-SCAN|ATTENTION|1" in r.stdout, r.stdout[:400])
r = S19.run("--report")
check("S19 the report will not call that folder SAFE",
      "M 33" in r.stdout and "NOT SAFE" in r.stdout and orphan in r.stdout, r.stdout[-700:])

# --ship: previews ledgered by an older build stay on the Mac
S19b = teh.Env("S19b", asiair=False, seestar=True)
s19_add(S19b, "20260921-013205")
r = S19b.run("--no-ship", extra_env={"SEESTAR_IMPORT_SUB_JPEGS": "1"})   # 1.4.1-style riders
legacy = [e for e in S19b.ledger()["files"].values() if e.get("sourceType") == "sub-jpg"]
os.makedirs(os.path.join(S19b.archive, "_verify"))
os.makedirs(os.path.join(S19b.archive, "S50P"))
r = S19b.run("--ship")
landed = [os.path.join(dp, f) for dp, _d, fs in os.walk(S19b.archive) for f in fs]
check("S19 --ship files the FIT but leaves legacy rider JPEGs on the Mac",
      len(legacy) == 1 and any(x.endswith(".fit") for x in landed)
      and not any(x.lower().endswith(".jpg") for x in landed),
      str([os.path.relpath(x, S19b.archive) for x in landed]) + r.stdout[-300:])
check("S19 --ship reports nothing outstanding afterwards",
      "Ship: 0 file(s)" in S19b.run("--ship", "--dry-run").stdout)

print("\n── Chain S20: discard — delete from camera WITHOUT importing (1.4.2) ──")
Y20 = {"ASTRO_STDIN_PROMPTS": "1"}
def s20_target(env, name, stamps, stack=None):
    for st in stamps:
        env.add_seestar_sub(name, st, creator="Seestar S50 Pro")
        with open(os.path.join(env.myworks, f"{name}_sub", f"{st}.jpg"), "wb") as f:
            f.write(b"\xff\xd8\xff\xe0" + st.encode() + b"d" * 100)
    if stack:
        env.add_seestar_stack(name, stack[0], stack[1], creator="Seestar S50 Pro")

def s20_seed_ledger(env):
    os.makedirs(env.state, exist_ok=True)
    with open(os.path.join(env.state, "ledger.json"), "w") as f:
        json.dump({"version": 1, "files": {}, "calibration": {}}, f)

S20 = teh.Env("S20", asiair=False, seestar=True)
S20n = teh.Env("S20n", asiair=False, seestar=True)
s20_target(S20n, "M 101", ["20260923-213000"])
r = S20n.run("--discard", "M 101", stdin="DISCARD\n", extra_env=Y20)
check("S20 with no ledger at all, discard refuses (nothing could remember it)",
      r.returncode == 1 and "No import ledger yet" in (r.stdout + r.stderr)
      and os.path.isfile(os.path.join(S20n.myworks, "M 101_sub", "20260923-213000.fit")), r.stdout[-300:])
s20_seed_ledger(S20)
s20_target(S20, "M 101", ["20260923-213000", "20260923-213100", "20260923-213200"],
           stack=(3, "20260923-214000"))
sub_dir = os.path.join(S20.myworks, "M 101_sub")
keep = os.path.join(S20.root, "keep.fit")
shutil.copy2(os.path.join(sub_dir, "20260923-213000.fit"), keep)
r = S20.run("--discard", "M 101", "--dry-run")
check("S20 dry run describes what the files ARE and deletes nothing",
      "3 subs" in r.stdout and "1 stack of up to 3 subs" in r.stdout
      and "NEVER been backed up" in r.stdout and "Nothing deleted" in r.stdout
      and len(os.listdir(sub_dir)) == 6 and r.returncode == 0, r.stdout[-600:])
r = S20.run("--discard", "M 101")                       # headless: nobody typed anything
check("S20 no typed DISCARD → cancelled, nothing deleted",
      "Cancelled" in r.stdout and len(os.listdir(sub_dir)) == 6, r.stdout[-300:])
r = S20.run("--discard", "M 101", stdin="yes\n", extra_env=Y20)
check("S20 anything but the exact word cancels (a 'yes' is not enough)",
      "Cancelled" in r.stdout and len(os.listdir(sub_dir)) == 6, r.stdout[-300:])
r = S20.run("--discard", "M 101", "--reason", "3 frames, clouds",
            stdin="DISCARD\nn\n", extra_env=Y20)
check("S20 typed DISCARD deletes the target's folders from the camera",
      not os.path.isdir(sub_dir) and not os.path.isdir(os.path.join(S20.myworks, "M 101"))
      and r.returncode == 0, r.stdout[-400:])
led = S20.ledger()
reg = led.get("discarded", {})
check("S20 every discarded file recorded first: hash, size, night, reason",
      len(reg) == 7 and all(v.get("sha256") and v.get("size") and v.get("reason") == "3 frames, clouds"
                            and v.get("origin") == "discarded" and not v.get("verifiedAtImport")
                            for v in reg.values()), str(list(reg.values())[:1]))
check("S20 discarded files never enter the backed-up register",
      not [e for e in led["files"].values() if e.get("target") == "M 101"])
check("S20 nothing was copied anywhere",
      not os.path.isdir(os.path.join(S20.sdest50p, "M 101 - Pinwheel Galaxy")))
r = S20.run("--report")
check("S20 the report shows discards in their own never-backed-up category",
      "Deliberately discarded" in r.stdout and "M 101" in r.stdout.split("Deliberately discarded")[1]
      and "3 frames, clouds" in r.stdout, r.stdout[-600:])
os.makedirs(sub_dir)
shutil.copy2(keep, os.path.join(sub_dir, "20260923-213000.fit"))   # the same bytes turn up again
r = S20.run("--scan-only")
check("S20 bytes that were discarded are recognised, not offered as new",
      "ASIAIR-SCAN|COUNT|0" in r.stdout, r.stdout[:300])

S20b = teh.Env("S20b", asiair=False, seestar=True)
s20_target(S20b, "M 102", ["20260923-220000", "20260923-220100"])
r = S20b.run()                                           # imported + verified
r = S20b.run("--discard", "M 102", stdin="n\n", extra_env=Y20)
check("S20 an all-backed-up target is handed to the SAFE clear (default No keeps it)",
      "SAFE clear, not a discard" in r.stdout and "Delete these SAFE source folders" in r.stdout
      and os.path.isfile(os.path.join(S20b.myworks, "M 102_sub", "20260923-220000.fit")),
      r.stdout[-400:])
r = S20b.run("--discard", "M 102", stdin="y\n", extra_env=Y20)
led = S20b.ledger()
m102 = [e for e in led["files"].values() if e.get("target") == "M 102"]
check("S20 ...and Yes clears it the SAFE way: flagged cleared, nothing 'discarded'",
      not os.path.isdir(os.path.join(S20b.myworks, "M 102_sub")) and m102
      and all(e.get("clearedFromCamera") for e in m102) and not led.get("discarded"),
      r.stdout[-400:])
S20f = teh.Env("S20f", asiair=False, seestar=True)
s20_target(S20f, "M 57", ["20260922-213000"])
r = S20f.run()                                           # night 22 imported + verified
s20_target(S20f, "M 57", ["20260923-213000"])            # night 23 never imported
r = S20f.run("--discard", "M 57", stdin="DISCARD\nn\n", extra_env=Y20)
left = sorted(os.listdir(os.path.join(S20f.myworks, "M 57_sub")))
check("S20 a mix offers ONLY the never-backed-up files; the backed-up night stays (1.4.3)",
      r.returncode == 0 and "is a mix" in r.stdout and "stay on the camera" in r.stdout
      and left == ["20260922-213000.fit", "20260922-213000.jpg"]
      and "Never import" not in r.stdout, str(left) + r.stdout[-400:])
s20_target(S20f, "M 57", ["20260923-213000"])            # night 23 re-shot
r = S20f.run("--discard", "M 57", "--night", "2026-09-23", stdin="DISCARD\n", extra_env=Y20)
left = sorted(os.listdir(os.path.join(S20f.myworks, "M 57_sub")))
check("S20 ...and --night on the never-imported night discards just that",
      left == ["20260922-213000.fit", "20260922-213000.jpg"], str(left) + r.stdout[-300:])

S20c = teh.Env("S20c", asiair=False, seestar=True)
s20_seed_ledger(S20c)
s20_target(S20c, "M 51", ["20260922-213000", "20260923-213000", "20260923-213100"])
r = S20c.run("--discard", "M 51", "--night", "2026-09-23", stdin="DISCARD\n", extra_env=Y20)
left = sorted(os.listdir(os.path.join(S20c.myworks, "M 51_sub")))
check("S20 --night discards only that night; the other night stays on the camera",
      left == ["20260922-213000.fit", "20260922-213000.jpg"], str(left) + r.stdout[-300:])

S20d = teh.Env("S20d", asiair=False, seestar=True)
s20_seed_ledger(S20d)
s20_target(S20d, "M 13", ["20260923-230000"])
with open(os.path.join(S20d.myworks, "M 13_sub", "20260923-230000_thn.jpg"), "wb") as f:
    f.write(b"thumb")                                   # camera thumbnail: neutral
r = S20d.run("--discard", "M 13", stdin="DISCARD\ny\n", extra_env=Y20)
check("S20 a camera thumbnail does not turn a clean discard into a 'mix'",
      not os.path.isdir(os.path.join(S20d.myworks, "M 13_sub")), r.stdout[-300:])
sk = json.load(open(os.path.join(S20d.state, "skiplist.json")))
check("S20 after a whole-target discard, Yes adds it to the never-import list",
      "M 13" in sk, str(sk) + r.stdout[-300:])

S20e = teh.Env("S20e", asiair=True, seestar=False)
S20e.add_light("Plan", "M 31", "0001")
r = S20e.run("--discard", "M 31", stdin="DISCARD\n", extra_env=Y20)
check("S20 the ASIAir is never deleted from — discard refuses outright",
      r.returncode == 1 and "Seestar-only" in (r.stdout + r.stderr)
      and any(f.endswith(".fit") for _dp, _d, fs in os.walk(S20e.cam) for f in fs), r.stdout[-300:])

# ── review fixes (1.4.2): exact target, containment, partial, one camera ──
S20g = teh.Env("S20g", asiair=False, seestar=True)
s20_seed_ledger(S20g)
s20_target(S20g, "M 81", ["20260923-213000"])
s20_target(S20g, "M 81 wide", ["20260923-223000"])     # same object, second project
r = S20g.run("--discard", "M 81", "--dry-run")
disp = r.stdout.split("DISCARD — ")[1].split(" (")[0] if "DISCARD — " in r.stdout else "?"
r = S20g.run("--discard", disp, stdin="DISCARD\n", extra_env=Y20)
check("S20 a name that matches two targets is refused and lists the camera folders",
      r.returncode == 1 and "matches more than one" in (r.stdout + r.stderr)
      and "M 81 wide_sub" in r.stdout
      and os.path.isdir(os.path.join(S20g.myworks, "M 81_sub"))
      and os.path.isdir(os.path.join(S20g.myworks, "M 81 wide_sub")), disp + r.stdout[-400:])
r = S20g.run("--discard", "M 81 wide_sub", stdin="DISCARD\nn\n", extra_env=Y20)
check("S20 ...and the camera folder name picks exactly one (the other stays)",
      not os.path.isdir(os.path.join(S20g.myworks, "M 81 wide_sub"))
      and os.path.isfile(os.path.join(S20g.myworks, "M 81_sub", "20260923-213000.fit")),
      r.stdout[-300:])

S20h = teh.Env("S20h", asiair=False, seestar=True)
s20_seed_ledger(S20h)
outside = os.path.join(S20h.root, "outside")
os.makedirs(outside)
S20h_keep = os.path.join(outside, "20260923-213000.fit")
teh.make_fits(S20h_keep, uniq="outside-precious")
CAN_LINK = True
try:
    os.symlink(outside, os.path.join(S20h.myworks, "M 3_sub"))  # a folder link off the card
except (OSError, NotImplementedError):
    CAN_LINK = False     # Windows without Developer Mode: links need admin
if CAN_LINK:
    r = S20h.run("--discard", "M 3", stdin="DISCARD\nn\n", extra_env=Y20)
    check("S20 a camera folder that links OFF the card is refused, nothing deleted",
          r.returncode == 1 and "Nothing was touched" in (r.stdout + r.stderr)
          and os.path.isfile(S20h_keep), (r.stdout + r.stderr)[-300:])
    os.remove(os.path.join(S20h.myworks, "M 3_sub"))
    s20_target(S20h, "M 3", ["20260923-213000"])
    os.symlink(S20h_keep, os.path.join(S20h.myworks, "M 3_sub", "20260923-213500.fit"))
    r = S20h.run("--discard", "M 3", stdin="DISCARD\nn\n", extra_env=Y20)
    check("S20 a file link inside a camera folder is refused, nothing deleted",
          r.returncode == 1 and os.path.isfile(S20h_keep)
          and os.path.isfile(os.path.join(S20h.myworks, "M 3_sub", "20260923-213000.fit")),
          (r.stdout + r.stderr)[-300:])
else:
    skip("S20 link containment (this OS needs admin rights to make links)")

# The two faults a subprocess can't stage on its own (a delete that fails, a
# second Seestar mounted) are injected through a tiny wrapper.
PATCHED = os.path.join(tempfile.mkdtemp(prefix="v2test-wrap-"), "patched.py")
with open(PATCHED, "w") as f:
    f.write(f'''import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("astro_import", {SCRIPT!r})
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
if os.environ.get("FAIL_REMOVE"):
    _rm = os.remove
    def rm(p, *a, **k):
        if os.environ["FAIL_REMOVE"] in os.path.basename(p):
            raise PermissionError(1, "Operation not permitted", p)
        return _rm(p, *a, **k)
    os.remove = rm
if os.environ.get("EXTRA_SEESTAR"):
    m.seestar_extra_volumes = lambda primary: [os.environ["EXTRA_SEESTAR"]]
m.main()
''')
def run_patched(env, *args, stdin="", extra=None):
    e = dict(env.env); e.update(Y20); e.update(extra or {})
    return subprocess.run([sys.executable, PATCHED, *args], env=e, input=stdin,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)

S20i = teh.Env("S20i", asiair=False, seestar=True)
s20_seed_ledger(S20i)
s20_target(S20i, "M 92", ["20260923-213000", "20260923-213100"])
r = run_patched(S20i, "--discard", "M 92", stdin="DISCARD\nn\n",
                extra={"FAIL_REMOVE": "213100.fit"})
reg = S20i.ledger().get("discarded", {})
stuck = [v for v in reg.values() if v["filename"] == "20260923-213100.fit"]
gone = [v for v in reg.values() if v["filename"] == "20260923-213000.fit"]
check("S20 ...it says how many could NOT be removed and are still on the Seestar",
      r.returncode == 1 and "could NOT be removed" in (r.stdout + r.stderr)
      and "Discarded 1 file(s)" not in r.stdout, (r.stdout + r.stderr)[-400:])
check("S20 ...the stuck file's record says stillOnCamera; the deleted one's doesn't",
      stuck and stuck[0].get("stillOnCamera") is True
      and gone and gone[0].get("stillOnCamera") is False, str(stuck) + str(gone))
r = S20i.run("--scan-only")
check("S20 ...and the frame still on the camera keeps showing as new work",
      "ASIAIR-SCAN|COUNT|1" in r.stdout, r.stdout[:300])
r = S20i.run("--report")
check("S20 ...and the report doesn't count it as discarded",
      "NOT deleted — still on the" in r.stdout
      and "M 92" in r.stdout.split("Deliberately discarded")[1], r.stdout[-500:])

S20j = teh.Env("S20j", asiair=False, seestar=True)
s20_seed_ledger(S20j)
s20_target(S20j, "M 15", ["20260923-213000"])
r = run_patched(S20j, "--discard", "M 15", stdin="DISCARD\nn\n",
                extra={"EXTRA_SEESTAR": os.path.join(S20j.root, "Seestar 1")})
check("S20 with two Seestars mounted, discard refuses (one camera at a time)",
      r.returncode == 1 and "one camera" in (r.stdout + r.stderr)
      and os.path.isfile(os.path.join(S20j.myworks, "M 15_sub", "20260923-213000.fit")),
      (r.stdout + r.stderr)[-300:])

S20k = teh.Env("S20k", asiair=False, seestar=True)
s20_seed_ledger(S20k)
for st, exp in (("20260923-213000", "10.0"), ("20260923-213100", "30.0")):
    p = S20k.add_seestar_sub("M 5", st, creator="Seestar S50 Pro")
    os.rename(p, os.path.join(os.path.dirname(p), f"Light_M 5_{exp}s_IRCUT_{st}.fit"))
r = S20k.run("--discard", "M 5", "--dry-run")
check("S20 integration adds up each sub's own exposure (10 s + 30 s = 0.7 min)",
      "2 subs (0.7 min integration)" in r.stdout, r.stdout[-400:])
S20k.add_seestar_sub("", "20260923-210000", creator="Seestar S50 Pro")   # MyWorks/_sub/
r = S20k.run("--discard", "_sub", stdin="DISCARD\nn\n", extra_env=Y20)
r2 = S20k.run("--scan-only")
check("S20 a folder literally named '_sub' is no target: not discardable, reported unhandled",
      r.returncode == 1 and os.path.isfile(os.path.join(S20k.myworks, "_sub", "20260923-210000.fit"))
      and os.path.isdir(os.path.join(S20k.myworks, "M 5_sub")) and "_sub/" in r2.stdout,
      (r.stdout + r.stderr)[-300:] + r2.stdout[:400])

print("\n── Chain S21: review fixes — what the preview exemption may NOT cover (1.4.2) ──")
# A Lunar_photo JPEG is data (the camera's processed image), not a preview:
# if its copy fails, the folder must stay NOT SAFE even though the FIT twin is proven.
S21 = teh.Env("S21", asiair=False, seestar=True)
s20_seed_ledger(S21)
S21.add_seestar_nondso("Lunar_photo", "Lunar_20260923-220000.fit", creator="Seestar S50 Pro")
with open(os.path.join(S21.myworks, "Lunar_photo", "Lunar_20260923-220000.jpg"), "wb") as f:
    f.write(b"\xff\xd8\xff\xe0moon-processed" + b"L" * 500)
os.makedirs(os.path.join(S21.sdest50p, "Lunar", "Lunar_20260923-220000.jpg.partial"))
r = S21.run("--no-ship", stdin="y\n", extra_env=Y20)
check("S21 a mode-folder JPEG whose copy FAILED keeps the folder NOT SAFE (twin or not)",
      "NOT SAFE" in r.stdout and os.path.isfile(
          os.path.join(S21.myworks, "Lunar_photo", "Lunar_20260923-220000.jpg")), r.stdout[-500:])
# The preview exemption matches its FIT twin whatever the extension's case.
S21b = teh.Env("S21b", asiair=False, seestar=True)
s20_seed_ledger(S21b)
p = S21b.add_seestar_sub("M 2", "20260923-213000", creator="Seestar S50 Pro")
os.rename(p, p[:-4] + ".FIT")
with open(os.path.join(S21b.myworks, "M 2_sub", "20260923-213000.jpg"), "wb") as f:
    f.write(b"\xff\xd8\xff\xe0prev" + b"p" * 100)
r = S21b.run("--no-ship", stdin="y\n", extra_env=Y20)
check("S21 a preview beside an upper-case .FIT twin still clears SAFE",
      not os.path.isdir(os.path.join(S21b.myworks, "M 2_sub")), r.stdout[-500:])

print("\n── Chain S22: 1.4.3 review fixes — the SAFE rule, the ledger, the camera ──")
Y22 = {"ASTRO_STDIN_PROMPTS": "1"}
def s22_env(tag):
    e = teh.Env(tag, asiair=False, seestar=True)
    s20_seed_ledger(e)
    return e
def s22_sub(env, target, stamp, creator, tag, exp="10.0"):
    p = os.path.join(env.myworks, f"{target}_sub", f"Light_{target}_{exp}s_IRCUT_{stamp}.fit")
    teh.make_seestar_fits(p, creator=creator, dateobs=teh.stamp_to_dateobs(stamp),
                          uniq=f"{tag}-{stamp}")
    return p

# H1 — two Seestars, same target, same second, same size: two frames, two rows
H1 = s22_env("S22a")
s22_sub(H1, "M 31", "20260923-213000", "ZWO Seestar S30", "S30")
H1.run("--no-ship", stdin="n\n", extra_env=Y22)
shutil.rmtree(H1.myworks); os.makedirs(H1.myworks)
b = s22_sub(H1, "M 31", "20260923-213000", "ZWO Seestar S50", "S50-other-photons")
r = H1.run("--scan-only")
check("S22 an S50 frame with the S30's name and size is NEW, not 'already imported' (H1)",
      "ASIAIR-SCAN|COUNT|1" in r.stdout, r.stdout[:300])
r = H1.run("--no-ship", stdin="y\n", extra_env=Y22)
s50copy = os.path.join(H1.sdest50, "M 31 - Andromeda Galaxy", "M 31_sub Day 1",
                       "Light_M 31_10.0s_IRCUT_20260923-213000.fit")
rows = [e for e in H1.ledger()["files"].values() if e["filename"].endswith("20260923-213000.fit")]
check("S22 ...it is copied and verified before the camera is cleared",
      os.path.isfile(s50copy) and not os.path.exists(b), r.stdout[-400:])
check("S22 ...and both cameras keep their own ledger row (none overwritten)",
      sorted(e["camera"] for e in rows) == ["ZWO Seestar S30", "ZWO Seestar S50"], str(rows))

# H6 — a second stacking session on the same night keeps its own stack
H6 = s22_env("S22b")
H6.add_seestar_stack("M 33", 100, "20260923-220000", creator="Seestar S50 Pro")
lp = os.path.join(H6.myworks, "M 33", "Stacked_150_M 33_10.0s_LP_20260923-233000.fit")
teh.make_seestar_fits(lp, creator="Seestar S50 Pro", uniq="lp-session")
r = H6.run("--no-ship", stdin="y\n", extra_env=Y22)
dest33 = os.path.join(H6.sdest50p, "M 33 - Triangulum Galaxy")
got = sorted(f for f in os.listdir(dest33) if f.startswith("Stacked_")) if os.path.isdir(dest33) else []
check("S22 a filter change mid-night: BOTH sessions' stacks are copied before any clear (H6)",
      any("_IRCUT_" in f and f.endswith(".fit") for f in got)
      and any("_LP_" in f and f.endswith(".fit") for f in got), str(got) + r.stdout[-300:])
H6b = s22_env("S22c")
H6b.add_seestar_stack("M 33", 180, "20260923-220000", creator="Seestar S50 Pro")
H6b.add_seestar_stack("M 33", 120, "20260924-010000", creator="Seestar S50 Pro")   # restarted, N reset
H6b.run("--no-ship", stdin="y\n", extra_env=Y22)
d = os.path.join(H6b.sdest50p, "M 33 - Triangulum Galaxy")
got = sorted(f for f in os.listdir(d) if f.startswith("Stacked_") and f.endswith(".fit")) if os.path.isdir(d) else []
check("S22 a restarted stack (lower N, later) is its own keeper, never 'outranked'",
      len(got) == 2, str(got))
r = H6b.run("--tidy-stacks", "--dry-run")
check("S22 ...and --tidy-stacks does not offer either one for removal",
      "No superseded" in r.stdout, r.stdout[-300:])

# H3 — the camera is swapped while the SAFE question waits: nothing is deleted
H3 = s22_env("S22d")
for st in ("20260923-213000", "20260923-213100"):
    H3.add_seestar_sub("M 51", st, creator="ZWO Seestar S30")
SWAP = os.path.join(tempfile.mkdtemp(prefix="v2test-wrap-"), "swap.py")
with open(SWAP, "w") as f:
    f.write(f"""import importlib.util, os, sys, shutil
sys.path.insert(0, {os.path.dirname(SCRIPT)!r})
import test_env_helper as teh
spec = importlib.util.spec_from_file_location("astro_import", {SCRIPT!r})
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
_real = m.safe_input
def swapping(prompt, default=""):
    if "SAFE source folders" in prompt:
        mw = os.path.join(os.environ["SEESTAR_VOLUME"], "MyWorks")
        shutil.rmtree(mw); os.makedirs(mw)
        for st in ("20260924-220000", "20260924-220100"):
            teh.make_seestar_fits(os.path.join(mw, "M 51_sub", st + ".fit"),
                                  creator="ZWO Seestar S50", uniq="S50-" + st)
        return "y"
    return _real(prompt, default)
m.safe_input = swapping
m.main()
""")
e = dict(H3.env); e.update(Y22)
r = subprocess.run([sys.executable, SWAP, "--no-ship"], env=e, input="n\n",
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
left = sorted(os.listdir(os.path.join(H3.myworks, "M 51_sub"))) \
    if os.path.isdir(os.path.join(H3.myworks, "M 51_sub")) else []
check("S22 a camera swapped while the SAFE card waited: the new camera's frames survive (H3)",
      left == ["20260924-220000.fit", "20260924-220100.fit"]
      and "no longer the" in (r.stdout + r.stderr), str(left) + (r.stdout + r.stderr)[-300:])

# H4 — the camera re-saves a stack in place at the same size: re-copied, never cleared stale
H4 = s22_env("S22e")
H4.add_seestar_sub("M 27", "20260923-213000", creator="Seestar S50 Pro")
stk = H4.add_seestar_stack("M 27", 1, "20260923-213500", creator="Seestar S50 Pro")
H4.run("--no-ship", stdin="n\n", extra_env=Y22)
h4_first = open(stk, "rb").read()
data = bytearray(h4_first); data[-50:] = b"R" * 50
open(stk, "wb").write(bytes(data))
later = os.path.getmtime(stk) + 1234   # not a whole quarter-hour (that reads as a DST/travel shift)
os.utime(stk, (later, later))                       # re-saved at the end of the session
r = H4.run("--scan-only")
check("S22 a stack re-saved at the same size shows as new work (H4)",
      "ASIAIR-SCAN|COUNT|1" in r.stdout, r.stdout[:300])
r = H4.run("--no-ship", stdin="y\n", extra_env=Y22)
mac = os.path.join(H4.sdest50p, "M 27 - Dumbbell Nebula", os.path.basename(stk))
mac2 = mac[:-4] + "__r2.fit"
check("S22 ...the import copies the NEW bytes before the SAFE clear, BESIDE the earlier stack: the first "
      "copy is not replaced (C3, 1.19.3)",
      os.path.isfile(mac2) and open(mac2, "rb").read() == bytes(data)
      and open(mac, "rb").read() == h4_first, r.stdout[-300:])
h4_row = [e for e in H4.ledger()["files"].values() if e.get("sourceType") == "stack"]
check("S22 ...and the ledger row names the copy it proves (filename = the name on this computer, "
      "cameraFilename = the camera's, the new hash)",
      len(h4_row) == 1 and h4_row[0]["filename"] == os.path.basename(mac2)
      and h4_row[0].get("cameraFilename") == os.path.basename(stk)
      and h4_row[0]["sha256"] == hashlib.sha256(bytes(data)).hexdigest(), str(h4_row))
r = H4.run("--scan-only")
check("S22 ...and nothing is new on the next scan (it is not copied a third time)",
      "ASIAIR-SCAN|COUNT|0" in r.stdout or "Nothing new" in r.stdout, r.stdout[:300])

# C3 (1.19.3) — a verified copy never replaces a file that is already at its
# destination: other bytes there are left alone and the frame is NOT recorded
# (so its camera copy can never be cleared); the same bytes are taken as the copy
C3 = s22_env("S22c3")
s22_sub(C3, "M 27", "20260923-213000", "Seestar S50 Pro", "c3")
C3.run("--no-ship", stdin="n\n", extra_env=Y22)
c3_day = os.path.join(C3.sdest50p, "M 27 - Dumbbell Nebula", "M 27_sub Day 1")
c3_b = s22_sub(C3, "M 27", "20260923-213100", "Seestar S50 Pro", "c3")
c3_c = s22_sub(C3, "M 27", "20260923-213200", "Seestar S50 Pro", "c3")
c3_hand = os.path.join(c3_day, os.path.basename(c3_b))
with open(c3_hand, "wb") as f:
    f.write(b"a file Brett put here by hand" * 100)
shutil.copy2(c3_c, os.path.join(c3_day, os.path.basename(c3_c)))        # the same bytes, already there
r = C3.run("--no-ship", stdin="y\n", extra_env=Y22)
c3_rows = {e["filename"]: e for e in C3.ledger()["files"].values()}
check("C3 a different file already at a frame's destination is left exactly as it is; the frame is not "
      "recorded, the import says so, and its camera copy is not cleared",
      open(c3_hand, "rb").read() == b"a file Brett put here by hand" * 100
      and os.path.basename(c3_b) not in c3_rows and os.path.isfile(c3_b)
      and "left as it is" in (r.stdout + r.stderr)
      and not [n for n in os.listdir(c3_day) if n.endswith(".partial")],
      (r.stdout + r.stderr)[-500:] + str(sorted(c3_rows)))
check("C3 ...and the same bytes already there are taken as the copy: recorded with their hash, verified",
      c3_rows.get(os.path.basename(c3_c), {}).get("sha256") == hashlib.sha256(open(c3_c, "rb").read()).hexdigest()
      if os.path.isfile(c3_c) else
      c3_rows.get(os.path.basename(c3_c), {}).get("verifiedAtImport") is True, str(c3_rows.get(os.path.basename(c3_c))))

# C4 (1.19.3) — the clear reads every file again at the moment of deletion: a
# camera file whose BYTES are not the ones the ledger row was written from is
# never deleted, whatever its size and time say (review of 14 Dec 2026)
def c4_case(tag, shift, change=True, legacy=False):
    """Import one sub (clear declined), change the camera's copy, add a second
    sub so the next import ends by offering the clear, answer Yes. Returns
    (the changed file's path, the second run)."""
    e = s22_env(tag)
    a = s22_sub(e, "M 27", "20260923-213000", "Seestar S50 Pro", tag)
    e.run("--no-ship", stdin="n\n", extra_env=Y22)
    st = os.stat(a)
    if change:
        d = bytearray(open(a, "rb").read()); d[-200:] = b"\x55" * 200   # same size, other bytes
        open(a, "wb").write(bytes(d))
    os.utime(a, (st.st_atime, st.st_mtime + shift))
    if legacy:
        led = e.ledger()
        for row in led["files"].values():
            row.pop("cameraMtime", None); row.pop("cameraMtimeNs", None)
        with open(os.path.join(e.state, "ledger.json"), "w") as f:
            json.dump(led, f)
    s22_sub(e, "M 27", "20260923-213100", "Seestar S50 Pro", tag)
    return a, e.run("--no-ship", stdin="y\n", extra_env=Y22)
a, r = c4_case("C4a", 0, change=False)
check("C4 control: an unchanged folder is still cleared on Yes",
      not os.path.exists(a) and "Cleared" in r.stdout, r.stdout[-400:])
for tag, shift, legacy, what in (("C4b", 900, False, "its time moved by a whole quarter-hour"),
                                 ("C4c", 0, False, "its time kept"),
                                 ("C4d", 12345, True, "a row from before camera times were recorded")):
    a, r = c4_case(tag, shift, legacy=legacy)
    check(f"C4 a camera file changed at the same size, {what}, is NOT deleted",
          os.path.exists(a) and "NOT SAFE any more" in r.stdout and "Cleared" not in r.stdout,
          r.stdout[-500:])

# C5 (1.19.3) — an emptied camera folder is removed with a call that refuses a
# folder holding anything: a frame that lands after the listing stays
C5 = s22_env("C5")
c5a = s22_sub(C5, "M 27", "20260923-213000", "Seestar S50 Pro", "C5")
r = C5.run("--no-ship", stdin="y\n", extra_env=dict(Y22, ASTRO_TEST_LATE_FRAME="Light_M 27_10.0s_IRCUT_20260923-235959.fit"))
c5late = os.path.join(C5.myworks, "M 27_sub", "Light_M 27_10.0s_IRCUT_20260923-235959.fit")
check("C5 a frame that arrives as the emptied folder is removed survives (no recursive removal)",
      os.path.isfile(c5late) and not os.path.exists(c5a), r.stdout[-400:])
C5d = s22_env("C5d")
s20_target(C5d, "M 101", ["20260923-210000"])
r = C5d.run("--discard", "M 101", stdin="DISCARD\n",
            extra_env=dict(Y20, ASTRO_TEST_LATE_FRAME="20260923-235959.fit"))
c5dl = os.path.join(C5d.myworks, "M 101_sub", "20260923-235959.fit")
check("C5 ...and the same after a discard",
      os.path.isfile(c5dl) and "Discarded" in r.stdout, r.stdout[-400:])

# H2 of the 14 Dec review (1.19.3) — a file replaced between being recorded and
# being deleted is left on the camera, and the discard says it was partial
D2 = s22_env("D2")
s20_target(D2, "M 101", ["20260923-210000", "20260923-210100"])
r = D2.run("--discard", "M 101", stdin="DISCARD\n",
           extra_env=dict(Y20, ASTRO_TEST_DISCARD_SWAP="20260923-210000.fit"))
d2a = os.path.join(D2.myworks, "M 101_sub", "20260923-210000.fit")
d2rec = [v for v in D2.ledger().get("discarded", {}).values() if v["filename"] == "20260923-210000.fit"]
check("H2r a file replaced after it was recorded is NOT deleted by the discard",
      os.path.isfile(d2a) and open(d2a, "rb").read().startswith(b"another file")
      and not os.path.exists(os.path.join(D2.myworks, "M 101_sub", "20260923-210100.fit"))
      and r.returncode == 1 and "not the file that was recorded" in r.stdout, r.stdout[-500:])
check("H2r ...and its record still says it is on the camera",
      len(d2rec) == 1 and d2rec[0].get("stillOnCamera") is True, str(d2rec))

# H2 — a ledger-writing command waits for the lock (it never saves over an import)
H2 = s22_env("S22f")
H2.add_seestar_stack("M 8", 10, "20260923-220000", creator="Seestar S50 Pro")
with open(os.path.join(H2.state, "import.lock"), "w") as f:
    json.dump({"pid": os.getpid(), "started": "now"}, f)
r = H2.run("--tidy-stacks", stdin="DELETE\n", extra_env=Y22)
r2 = H2.run("--skip-target", "M 8")
check("S22 --tidy-stacks and --skip-target refuse while an import holds the lock (H2)",
      r.returncode == 1 and r2.returncode == 1
      and "already running" in (r.stdout + r.stderr + r2.stdout + r2.stderr),
      (r.stdout + r.stderr)[-200:])
os.remove(os.path.join(H2.state, "import.lock"))

# H10 — a copy without a checksum is not "verified", so it can't clear the camera
H10 = s22_env("S22g")
H10.add_seestar_sub("M 57", "20260923-213000", creator="Seestar S50 Pro")
r = H10.run("--no-ship", "--no-checksum", stdin="y\n", extra_env=Y22)
row = [e for e in H10.ledger()["files"].values() if e["filename"].startswith("2026")][0]
check("S22 --no-checksum rows are not 'verified' and the SAFE clear is not offered (H10)",
      row.get("verifiedAtImport") is False and row.get("checksumSkipped")
      and os.path.isdir(os.path.join(H10.myworks, "M 57_sub")), str(row))

# H11 — different bytes at a binned path are new work, not "already discarded"
H11 = s22_env("S22h")
p11 = H11.add_seestar_sub("M 45", "20260923-213000", creator="Seestar S50 Pro")
H11.run("--discard", "M 45", stdin="DISCARD\nn\n", extra_env=Y22)
teh.make_seestar_fits(p11, creator="Seestar S50 Pro", uniq="a-different-frame")
r = H11.run("--scan-only")
check("S22 a new frame at a discarded path (same name and size) is offered, not hidden (H11)",
      "ASIAIR-SCAN|COUNT|1" in r.stdout, r.stdout[:300])

# H7 — a card with no FITS (identity guessed) never flags another camera's frames
H7 = s22_env("S22i")
for st in ("20260920-213000", "20260920-213100"):
    H7.add_seestar_sub("M 13", st, creator="ZWO Seestar S30 Pro")
H7.run("--no-ship", stdin="n\n", extra_env=Y22)
shutil.rmtree(H7.myworks); os.makedirs(H7.myworks)
H7.add_seestar_nondso("Lunar_video", "Lunar_20260923-230000.mp4", creator="ZWO Seestar S50 Pro")
H7.run("--no-ship", stdin="n\n", extra_env=Y22)
flagged = [e for e in H7.ledger()["files"].values()
           if e.get("target") == "M 13" and e.get("clearedFromCamera")]
check("S22 a FITS-less card never marks the S30 Pro's frames 'cleared from camera' (H7)",
      not flagged, str(len(flagged)))

# H8 — an unreadable ledger is never published over the mirror
H8 = s22_env("S22j")
H8.add_seestar_sub("M 2", "20260923-213000", creator="Seestar S50 Pro")
H8.run("--no-ship", stdin="n\n", extra_env=Y22)
mirror_ledger = os.path.join(H8.mirror, "ledger.json")
good = open(mirror_ledger).read()
for n in ("ledger.json", "ledger.json.bak"):
    with open(os.path.join(H8.state, n), "w") as f:
        f.write("{ not json")
H8.run("--skip-target", "M 99")
check("S22 a corrupt ledger (and .bak) never overwrites the good mirror copy (H8)",
      open(mirror_ledger).read() == good)

# H9 — the ASIAir-deleting flag is gone
r = teh.Env("S22k").run("--clean-source-previews", "--scan-only")
check("S22 --clean-source-previews no longer exists (it deleted from the ASIAir, H9)",
      r.returncode == 2 and "unrecognized" in r.stderr, r.stderr[-200:])

# V3 / V4 — names never become paths
check("S22 typed target names that are paths are refused (V3)",
      eng.clean_target_name("../../etc") is None and eng.clean_target_name("/Users/x") is None
      and eng.clean_target_name("Sh2-132: Lion") is None
      and eng.clean_target_name("  Lion   Nebula ") == "Lion Nebula")
V4 = s22_env("S22l")
V4.add_seestar_sub("M 20", "20260923-213000", creator="Seestar S50 Pro")
V4.add_seestar_sub("..", "20260923-213500", creator="Seestar S50 Pro")      # MyWorks/.._sub/
r = V4.run("--no-ship", stdin="y\n", extra_env=Y22)
check("S22 a folder named '.._sub' is not a target and the card root is never touched (V4)",
      os.path.isdir(V4.myworks) and os.path.isdir(os.path.join(V4.myworks, ".._sub"))
      and not os.path.isdir(os.path.join(V4.myworks, "M 20_sub"))
      and ".._sub/" in V4.run("--scan-only").stdout, r.stdout[-300:])

# discard reaches panel sets and mode folders by their camera folder name
DP = s22_env("S22m")
DP.add_seestar_panel("M 31_mosaic", "20260923-224000", creator="Seestar S50 Pro")
DP.add_seestar_nondso("Lunar_photo", "Lunar_20260923-220000.fit", creator="Seestar S50 Pro")
r = DP.run("--discard", "M 31_mosaic_pt", stdin="DISCARD\n", extra_env=Y22)
r2 = DP.run("--discard", "Lunar_photo", stdin="DISCARD\n", extra_env=Y22)
check("S22 discard reaches a mosaic's panels and a mode folder by camera folder name",
      not os.path.isdir(os.path.join(DP.myworks, "M 31_mosaic_pt"))
      and not os.path.isdir(os.path.join(DP.myworks, "Lunar_photo"))
      and "Never import" not in r.stdout + r2.stdout, (r.stdout + r2.stdout)[-400:])

print("\n── Chain W1: the Windows edition's platform layer, simulated (1.5.0) ──")
# Cameras as "drive letters": found by what is ON them, not by /Volumes names
W1 = teh.Env("W1", asiair=False, seestar=False)
drives = {n: os.path.join(W1.root, "drives", n) for n in ("F", "G", "H")}
for d in drives.values():
    os.makedirs(d)
teh.make_seestar_fits(os.path.join(drives["F"], "MyWorks", "M 42_sub", "20260924-210000.fit"),
                      creator="Seestar S50 Pro", uniq="w1-sub")
teh.make_fits(os.path.join(drives["G"], "Autorun", "Light", "M 81",
                           teh.light_name("M 81", seq="0001")), uniq="w1-light")
wenv = dict(W1.env)
# no fixed Seestar path: a missing one (removed, the Mac's /Volumes/Seestar
# default would return outside test mode). ASIAIR_VOLUME is unset: any value
# pins the ASIAir and switches off the drive-letter search tested here.
wenv["SEESTAR_VOLUME"] = os.path.join(W1.root, "no-seestar-volume")
wenv.pop("ASIAIR_VOLUME")
wenv["ASTRO_DRIVE_ROOTS"] = os.pathsep.join(drives[n] for n in ("F", "G", "H"))
def wrun(*args, stdin="", script=SCRIPT, extra=None):
    e = dict(wenv); e.update(extra or {})
    return subprocess.run([sys.executable, script, *args], env=e, input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
r = wrun("--version")
check("W1 --version names the one shared version", f"FITS Importer {VERSION} (" in r.stdout,
      r.stdout + r.stderr)
r = wrun("--once", script=os.path.join(os.path.dirname(SCRIPT), "astro-watch.py"))
check("W1 the watcher finds the Seestar and the ASIAir by what is on each drive",
      f"ASIAir at {drives['G']}" in r.stdout and f"Seestar at {drives['F']}" in r.stdout,
      r.stdout + r.stderr[-300:])
r = wrun("--scan-only")
check("W1 the engine scans both cameras found on drive letters",
      "|STORAGE|ASIAir" in r.stdout and "· Seestar" in r.stdout
      and "No camera found" not in r.stdout + r.stderr, r.stdout[:400] + r.stderr[-300:])
r = wrun("--no-ship", "--targets", "M 42", stdin="n\n", extra={"ASTRO_STDIN_PROMPTS": "1"})
keys = list(W1.ledger()["files"].keys()) if os.path.isfile(os.path.join(W1.state, "ledger.json")) else []
check("W1 ledger keys are relative to the drive root and '/'-separated (same as a Mac ledger)",
      "MyWorks/M 42_sub/20260924-210000.fit" in keys, str(keys) + r.stdout[-300:])
# the lock's liveness check must never harm the process it looks at
spec_w = importlib.util.spec_from_file_location("engw", SCRIPT)
engw = importlib.util.module_from_spec(spec_w); spec_w.loader.exec_module(engw)
kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
alive = engw.pid_alive(kid.pid); time.sleep(0.2)
check("W1 the lock's process check sees a live process and leaves it running",
      alive and kid.poll() is None)
kid.kill(); kid.wait()
check("W1 ...and sees a finished one as gone", not engw.pid_alive(kid.pid))
check("W1 drive-root prefixes get exactly one separator ('F:\\\\' stays 'F:\\\\')",
      engw._prefix("F:\\") == "F:\\" and engw._prefix("/a/b") == "/a/b" + os.sep)
# each machine publishes its own mirror; another machine's is left alone
W2state = os.path.join(W1.root, "second-machine-state")
r = wrun("--skip-target", "X", extra={"ASIAIR_STATE": W2state})
owner = json.load(open(os.path.join(W1.mirror, "mirror-owner.json")))
check("W1 a second machine pointed at the same mirror does NOT publish over it",
      "belongs to another computer" in r.stdout + r.stderr
      and owner["id"] == json.load(open(os.path.join(W1.state, "machine.json")))["id"],
      (r.stdout + r.stderr)[-300:])
r = wrun("--restore-ledger", stdin="n\n", extra={"ASIAIR_STATE": W2state, "ASTRO_STDIN_PROMPTS": "1"})
check("W1 ...and won't restore another machine's ledger as its own without being told",
      "Not restored" in r.stdout + r.stderr and not os.path.isfile(os.path.join(W2state, "ledger.json")),
      (r.stdout + r.stderr)[-300:])
# per-machine ship log on a local archive (the PC case: E:\Astro Image Data),
# in the PC's own _verify folder from 1.7.0 (decision D7)
arch = os.path.join(W1.root, "E-archive")
os.makedirs(os.path.join(arch, "S50P")); os.makedirs(os.path.join(arch, "_verify"))
PC_SHIP = {"ASTRO_ARCHIVE_MOUNT": arch, "ASTRO_SHIP_LOG": "shipped-pc.jsonl", "ASTRO_SHIP_FOLDER": "pc"}
r = wrun("--ship", extra=PC_SHIP)
vfiles = sorted(os.listdir(os.path.join(arch, "_verify")))
pcfiles = sorted(os.listdir(os.path.join(arch, "_verify", "pc"))) \
    if os.path.isdir(os.path.join(arch, "_verify", "pc")) else []
check("W1 the PC ships into a local archive and writes its OWN ship log",
      "shipped-pc.jsonl" in pcfiles and not any(f.startswith("shipped") for f in vfiles)
      and "mac" not in vfiles
      and any(f.endswith(".fit") for _dp, _d, fs in os.walk(os.path.join(arch, "S50P")) for f in fs),
      str(vfiles) + str(pcfiles) + r.stdout[-300:])
# the sweep's verified.jsonl stamps the PC's ledger too — a stray line or a
# size written as text never stops a ship (the 1.6 place, still read)
_rows = [x for x in (json.loads(l) for l in open(os.path.join(arch, "_verify", "pc", "shipped-pc.jsonl"),
                                                encoding="utf-8") if l.strip())
         if x.get("state") == "shipped"]
with open(os.path.join(arch, "_verify", "verified.jsonl"), "w", encoding="utf-8") as vf:
    vf.write("[1, 2]\nnot json\n")
    for i, x in enumerate(_rows):
        vf.write(json.dumps({"relpath": x["relpath"], "sha256": x.get("sha256"),
                             "size": str(x["size"]) if i == 0 else x["size"],
                             "verifiedAt": "2026-09-24T210000"}) + "\n")
r = wrun("--ship", extra=PC_SHIP)
_led = json.load(open(os.path.join(W1.state, "ledger.json"), encoding="utf-8"))["files"]
_shipped = [e for e in _led.values() if e.get("archiveLocation")]
check("W1 the sweep's verified.jsonl stamps the PC's ledger (stray lines and text sizes tolerated)",
      r.returncode == 0 and _rows and _shipped
      and all(e.get("archiveVerifiedAt") == "2026-09-24T210000" for e in _shipped),
      f"rc={r.returncode} rows={len(_rows)} shipped={len(_shipped)} " + (r.stdout + r.stderr)[-300:])

# carrying settings to the other computer (names, never-import, equipment)
json.dump({"IC 1396": "Elephant's Trunk", "Sh2-132": "Lion Nebula"},
          open(os.path.join(W1.state, "custom-names.json"), "w"))
json.dump(["NGC 7000"], open(os.path.join(W1.state, "skiplist.json"), "w"))
eqf = os.path.join(W1.root, "equipment.json")
json.dump({"telescopes": [{"name": "Askar FRA400", "focal": 400}]}, open(eqf, "w"))
bundle = os.path.join(W1.root, "settings.json")
r = wrun("--export-settings", bundle)
b = json.load(open(bundle))
check("W1 --export-settings carries names, never-import list and equipment — not the ledger",
      b["customNames"].get("IC 1396") == "Elephant's Trunk" and b["skiplist"] == ["NGC 7000"]
      and b["equipment"]["telescopes"][0]["focal"] == 400
      and "ledger" not in b and "files" not in b, json.dumps(b)[:300])
PC = teh.Env("W1pc", asiair=False, seestar=True)
os.makedirs(PC.state, exist_ok=True)
json.dump({"IC 1396": "IC 1396 (kept here)"}, open(os.path.join(PC.state, "custom-names.json"), "w"))
pc_eq = os.path.join(PC.root, "pc-equipment.json")
pc_bundle = os.path.join(PC.root, "settings.json")   # carried over to the PC
shutil.copy2(bundle, pc_bundle)
r = PC.run("--import-settings", pc_bundle, extra_env={"ASIAIR_EQUIPMENT": pc_eq})
names = json.load(open(os.path.join(PC.state, "custom-names.json")))
check("W1 --import-settings adds what is missing and never overwrites what the PC has",
      names.get("Sh2-132") == "Lion Nebula" and names.get("IC 1396") == "IC 1396 (kept here)"
      and json.load(open(os.path.join(PC.state, "skiplist.json"))) == ["NGC 7000"]
      and json.load(open(pc_eq))["telescopes"][0]["focal"] == 400
      and not os.path.isfile(os.path.join(PC.state, "ledger.json")), r.stdout[-400:])

# the install check looks for exactly what each installer installs (1.5.0:
# the Mac's selftest looked for astro-watch.py, which only Windows installs)
_here = os.path.dirname(SCRIPT)
_st_spec = importlib.util.spec_from_file_location("selftest_w1", os.path.join(_here, "selftest.py"))
_st = importlib.util.module_from_spec(_st_spec); _st_spec.loader.exec_module(_st)
_sh_text = open(os.path.join(_here, "install-scripts.sh"), encoding="utf-8").read()
_mac_inst = set(re.findall(r'install_file "\$SCRIPT_DIR/([^"]+)"', _sh_text))
# the contract files go through the marked `contract update` loop (1.7.0)
_m = re.search(r'for f in ([^;]+); do\s*\n\s*src="\$SCRIPT_DIR/contract/\$f"', _sh_text)
if _m:
    _mac_inst |= {"contract/" + f for f in _m.group(1).split()}
_ps = open(os.path.join(_here, "install-windows.ps1"), encoding="utf-8-sig").read()
_m = re.search(r"foreach \(\$f in @\(([^)]*'astro-import\.py'[^)]*)\)\)", _ps)
_win_inst = set(re.findall(r"'([^']+)'", _m.group(1))) if _m else set()
_m = re.search(r"foreach \(\$f in @\(([^)]*'targets\.json'[^)]*)\)\)", _ps)   # the contract (1.7)
if _m:
    _win_inst |= {"contract/" + f for f in re.findall(r"'([^']+)'", _m.group(1))}
check("W1 the Mac install check expects only files install-scripts.sh installs",
      set(_st.INSTALLED["mac"]) <= _mac_inst, f"{_st.INSTALLED['mac']} vs {sorted(_mac_inst)}")
check("W1 the Windows install check expects only files install-windows.ps1 installs",
      set(_st.INSTALLED["windows"]) <= _win_inst, f"{_st.INSTALLED['windows']} vs {sorted(_win_inst)}")
_pip_hints = [ln.strip() for ln in _ps.splitlines() if "Warn" in ln and "-m pip install" in ln]
check("W1 the Windows installer's astropy hint pastes into Terminal's PowerShell: & before the "
      "quoted python.exe (1.5.4)",
      bool(_pip_hints) and all('& `"$py`" -m pip install' in ln for ln in _pip_hints), str(_pip_hints))
# 1.7.0: the PC's jobs are Python, started by two tasks (read, never run here)
_s7 = _ps[_ps.index("# ── 7. The archive PC's own jobs"):_ps.index("# ── 8. Start")] \
    if "# ── 7. The archive PC's own jobs" in _ps else ""
check("W1 the Windows installer schedules the PC's jobs in Python, as Brett: 'Astro archive "
      "sweep' runs --pc-nightly at logon and 03:30, 'Astro sync requests' runs --pc-tick every "
      "5 minutes, neither twice at once; it makes _verify\\pc, _verify\\mac\\requests, "
      "_verify\\lock and _Quarantine\\ship-incomplete; sweep.ps1 is gone",
      "--pc-nightly" in _s7 and "--pc-tick" in _s7 and "'Astro archive sweep'" in _s7
      and "'Astro sync requests'" in _s7 and "-At 03:30" in _s7 and "-AtLogOn" in _s7
      and "New-TimeSpan -Minutes 5" in _s7 and _s7.count("-MultipleInstances IgnoreNew") == 2
      and "-RunLevel Limited" in _ps and "powershell.exe" not in _s7
      and all(d in _s7 for d in ("'_verify\\pc'", "'_verify\\mac\\requests'", "'_verify\\lock'",
                                 "'_Quarantine\\ship-incomplete'"))
      and not os.path.exists(os.path.join(_here, "pc", "sweep.ps1"))
      and not os.path.exists(os.path.join(_here, "pc", "install_sweep.ps1")), _s7[:300])
with open(os.path.join(_here, "pc", "set-archive-rights.ps1"), "rb") as _f:
    _rraw = _f.read()
_rights = _rraw.decode("utf-8-sig")
_body = _rights[_rights.index("param("):]
_gate = _body.index("if (-not $Apply)")
_changes = [m.start() for m in re.finditer(r"& icacls\.exe \$s\.Path", _body)]
_saves = [m.start() for m in re.finditer(r"/save", _body)]
check("W1 set-archive-rights.ps1 changes nothing without -Apply, saves today's rights before its "
      "first change, names the share's user by SID (no password anywhere), and refuses Brett's "
      "own account, a group or an administrator (UTF-8 with a BOM, CRLF)",
      _rraw.startswith(b"\xef\xbb\xbf") and b"\n" not in _rraw.replace(b"\r\n", b"")
      and _changes and _saves and all(c > _gate for c in _changes + _saves)
      and max(_saves) < min(_changes) and "Translate([System.Security.Principal.SecurityIdentifier])" in _body
      and '$u = "*$sid"' in _body and "password" not in _body.lower().replace("never a password", "")
      and "is the account you are signed in with" in _body and "not a local user account" in _body
      and "is an administrator on this PC" in _body and "/deny" in _body and "(DE,DC)" in _body,
      f"gate {_gate} saves {_saves} changes {_changes}")
_full_save = _body[_body.index("archive-all.acl"):_body.index("Today's rights saved")]
check("W1 ...on Windows PowerShell 5.1 its save of every file's rights can't stop it half-way (that "
      "one icacls call runs under Continue, its exit code decides); _verify\\mac and _verify\\lock get "
      "Modify inside but no Delete on the folder itself, never a /deny that would strip their grant; "
      "it says when the share itself gives Full Control",
      "$ErrorActionPreference = 'Continue'" in _full_save and "$LASTEXITCODE" in _full_save
      and "2>$null" not in _body and "(OI)(CI)(IO)(M)" in _body
      and not re.search(r"Path = \$(mac|lock);[^\n]*'/deny'", _body)
      and "Get-SmbShareAccess" in _body and "AccessRight Change" in _body
      and "TrimEnd('\\')" in _body, _full_save[:300])
_bin = os.path.join(W1.root, "installed-bin")
os.makedirs(_bin, exist_ok=True)
for _f in _st.INSTALLED.get(engw.PLATFORM, _st.INSTALLED["windows"]):   # what THIS OS installs
    _dst = os.path.join(_bin, _f)                 # contract/… keeps its folder
    os.makedirs(os.path.dirname(_dst), exist_ok=True)
    shutil.copy2(os.path.join(_here, _f), _dst)
# The Desktop as the installer names it: with OneDrive it is OneDrive\Desktop (the PC,
# 11 Oct 2026, warned about a button that was there). In test mode never the real one.
_home_desk = os.path.join(os.path.expanduser("~"), "Desktop")
_shell_desk = lambda: os.path.join("X:\\", "OneDrive", "Desktop")
check("W1 the self-test looks for the Restart button where Windows says the Desktop is (OneDrive "
      "may move it), and only under the test home in test mode",
      _st.desktop_dir(test_mode=True, shell=_shell_desk) == _home_desk
      and _st.desktop_dir(test_mode=False, shell=lambda: "") == _home_desk
      and (_st.desktop_dir(test_mode=False, shell=_shell_desk) == _shell_desk()
           if os.name == "nt" else _st.desktop_dir(test_mode=False, shell=_shell_desk) == _home_desk),
      _st.desktop_dir(test_mode=False, shell=_shell_desk))
r = wrun(script=os.path.join(_bin, "selftest.py"))
check("W1 the install check passes from an installed folder (not only the source folder)",
      " present" in r.stdout and not re.search(r"FAIL\s+\S+ present", r.stdout),
      ("\n".join(ln for ln in r.stdout.splitlines() if "FAIL" in ln) or r.stdout[-600:])
      + r.stderr[-300:])

print("\n── Chain P1: --ship files Seestar frames into the archive (1.4.0) ──")
# Ship as the Mac on every OS (1.7.0): on the PC the engine's own log is
# _verify\pc\shipped-pc.jsonl, and this chain reads the Mac's. D7 and PC do the same.
D7_MAC = {"ASTRO_SHIP_FOLDER": "mac", "ASTRO_SHIP_LOG": "shipped.jsonl"}
P1 = teh.Env("P1", asiair=False, seestar=True)
P1.env.update(D7_MAC)
# The archive already holds Dumbbell Nebula (M 27) with Day 1 (night 1 Sep) and Day 2 (night 2 Sep)
arch = P1.archive
tE = os.path.join(arch, "S30P", "Dumbbell Nebula (M 27)")
for n, stamp in ((1, "20260901-223000"), (2, "20260902-223000")):
    d = os.path.join(tE, f"M 27_sub Day {n}"); os.makedirs(d)
    open(os.path.join(d, f"Light_M 27_10.0s_IRCUT_{stamp}.fit"), "wb").write(b"old")
os.makedirs(os.path.join(arch, "_verify"))
# The Mac imports night 2 Sep (again, resumed) and a new night 10 Sep, plus a stack
P1.add_seestar_sub("M 27", "20260902-231000")
P1.add_seestar_sub("M 27", "20260910-224402")
P1.add_seestar_stack("M 27", 60, "20260910-230000")
r = P1.run("--no-ship")            # import only; ship is exercised explicitly below
r = P1.run("--ship", "--dry-run")
check("P1 dry run names the archive target and copies nothing",
      "Dumbbell Nebula (M 27)" in r.stdout and "Nothing copied" in r.stdout
      and not os.path.isdir(os.path.join(tE, "M 27_sub Day 3")), r.stdout[-500:])
r = P1.run("--ship")
d2 = os.path.join(tE, "M 27_sub Day 2"); d3 = os.path.join(tE, "M 27_sub Day 3")
check("P1 same night merges into the archive's Day 2, new night becomes Day 3",
      os.path.isfile(os.path.join(d2, "20260902-231000.fit"))
      and os.path.isfile(os.path.join(d2, "Light_M 27_10.0s_IRCUT_20260902-223000.fit"))
      and count_fits(d3) == 1, r.stdout[-500:])
check("P1 stack lands loose at the archive target root",
      os.path.isfile(os.path.join(tE, "Stacked_60_M 27_10.0s_IRCUT_20260910-230000.fit")), r.stdout[-300:])
check("P1 the archive's pre-existing file is untouched",
      open(os.path.join(tE, "M 27_sub Day 1", "Light_M 27_10.0s_IRCUT_20260901-223000.fit"), "rb").read() == b"old")
led = P1.ledger()
shipped = [e for e in led["files"].values() if e.get("archiveShippedAt")]
check("P1 ledger entries stamped with archiveLocation and archiveShippedAt, not yet verified",
      len(shipped) == 3 and all(e.get("archiveLocation", "").startswith("S30P\\") for e in shipped)
      and not any(e.get("archiveVerifiedAt") for e in shipped), str([e.get("archiveLocation") for e in shipped]))
sl = os.path.join(arch, "_verify", "mac", "shipped.jsonl")      # this machine's own folder (1.7.0)
lines = [x for x in (json.loads(y) for y in open(sl)) if x.get("state") == "shipped"] \
    if os.path.isfile(sl) else []
check("P1 shipped.jsonl written for the PC sweep, one line per file with sha and size",
      len(lines) == 3 and all(l["sha256"] and l["size"] and l["relpath"] for l in lines), str(lines[:1]))
rdir = os.path.join(P1.receipts, "_ship")
check("P1 a filed receipt v2 was written", os.path.isdir(rdir) and any(f.startswith("filed-") for f in os.listdir(rdir)))
_snap = os.path.join(arch, "_verify", "mac", "ledger-snapshot.json")
_sj = json.load(open(_snap, encoding="utf-8")) if os.path.isfile(_snap) else {}
check("P1 the ship leaves a copy of this computer's ledger rows in its own _verify folder "
      "(ledger-snapshot.json), for the other computer's --projects (1.7.0)",
      _sj.get("schema") == "ledger-snapshot/1" and _sj.get("machineId") and _sj.get("machineUid")
      and set(_sj.get("files") or {}) == set(P1.ledger()["files"])      # every row since 1.7.1
      and all(r.get("here") is True and "dest" not in r for r in _sj["files"].values())
      and all(r.get("verifiedAtImport") is True for k, r in _sj["files"].items()
              if P1.ledger()["files"][k].get("verifiedAtImport")),
      f"schema={_sj.get('schema')} uid={bool(_sj.get('machineUid'))} rows={sorted(_sj.get('files') or {})} "
      f"ledger={sorted(P1.ledger()['files'])} here={[r.get('here') for r in (_sj.get('files') or {}).values()]}")
r = P1.run("--ship")
check("P1 re-run ships nothing (already shipped, awaiting the sweep)",
      "Ship: 0 file(s)" in r.stdout and "3 already shipped" in r.stdout, r.stdout[-400:])
# The PC sweep verifies three of the four; the Mac stamps them on the next ship
with open(os.path.join(arch, "_verify", "verified.jsonl"), "w") as f:
    for l in lines[:2]:
        f.write(json.dumps({"sha256": l["sha256"], "size": l["size"], "relpath": l["relpath"], "verifiedAt": "2026-09-19T030000"}) + "\n")
r = P1.run("--ship")
led = P1.ledger()
ver = [e for e in led["files"].values() if e.get("archiveVerifiedAt")]
check("P1 verified.jsonl from the PC stamps archiveVerifiedAt on exactly those files",
      len(ver) == 2 and "2 frame(s) confirmed verified" in r.stdout, r.stdout[-400:])
# (1.4.3: one import run files each night in its own Mac Day folder too)
check("P1 nothing on the Mac was deleted or moved — and each night got its own Day",
      os.path.isfile(os.path.join(P1.sdest30, "M 27 - Dumbbell Nebula", "M 27_sub Day 1", "20260902-231000.fit"))
      and os.path.isfile(os.path.join(P1.sdest30, "M 27 - Dumbbell Nebula", "M 27_sub Day 2", "20260910-224402.fit")))

print("\n── Chain P2: --ship ASIAir naming and archive Day convention ──")
P2 = teh.Env("P2")
os.makedirs(os.path.join(P2.archive, "ZWO Askar Scopes"))
os.makedirs(os.path.join(P2.archive, "_verify"))
P2.add_light("Plan", "M 27", "0001", dt="20260720-220512")
P2.add_light("Plan", "M 27", "0002", dt="20260721-221512")
r = P2.run(stdin="n\n")           # a plain import ships by itself when the share is up
tE2 = os.path.join(P2.archive, "ZWO Askar Scopes", "Dumbbell Nebula (M 27)")
check("P2 an ordinary import ships automatically when the archive is mounted",
      "Shipped 2 file(s)" in r.stdout and os.path.isdir(tE2), r.stdout[-500:])
check("P2 ASIAir frames land under ZWO Askar Scopes\\Name (CODE)\\Name (CODE) Day N, one Day per night, no lights level",
      os.path.isdir(os.path.join(tE2, "Dumbbell Nebula (M 27) Day 1")) and os.path.isdir(os.path.join(tE2, "Dumbbell Nebula (M 27) Day 2"))
      and not os.path.isdir(os.path.join(tE2, "lights")), r.stdout[-500:] + str(os.listdir(tE2) if os.path.isdir(tE2) else "no dir"))

print("\n── Chain P3: --ship with the archive unreachable, and a conflicting file ──")
P3 = teh.Env("P3", asiair=False, seestar=True)
P3.add_seestar_sub("M 27", "20260910-224402")
shutil.rmtree(P3.archive, ignore_errors=True)   # share not mounted
r = P3.run()
check("P3 an import with the share down neither ships nor complains", "not reachable" not in r.stdout and "Shipped" not in r.stdout, r.stdout[-300:])
r = P3.run("--ship")
check("P3 unreachable archive is a quiet no-op", "not reachable" in r.stdout and r.returncode == 0, r.stdout[-300:])
os.makedirs(os.path.join(P3.archive, "S30P", "Dumbbell Nebula (M 27)", "M 27_sub Day 1"))
open(os.path.join(P3.archive, "S30P", "Dumbbell Nebula (M 27)", "M 27_sub Day 1", "20260910-224402.fit"), "wb").write(b"different bytes")
r = P3.run("--ship")
check("P3 an archive file with different content is reported and left untouched, entry not stamped",
      "different" in r.stdout and open(os.path.join(P3.archive, "S30P", "Dumbbell Nebula (M 27)", "M 27_sub Day 1", "20260910-224402.fit"), "rb").read() == b"different bytes"
      and not any(e.get("archiveShippedAt") for e in P3.ledger()["files"].values()), r.stdout[-400:])

print("\n── Chain P4: --ship finds frames moved by hand, matches targets by name (1.4.1) ──")
P4 = teh.Env("P4", asiair=False, seestar=True)
os.makedirs(os.path.join(P4.archive, "S30P", "Cave Nebula (Sh2-155)", "Sh2-155_sub Day 1"))
os.makedirs(os.path.join(P4.archive, "_verify"))
P4.add_seestar_sub("C 9", "20260910-224402")     # the camera calls it C 9; the archive says Sh2-155
P4.add_seestar_sub("C 9", "20260910-225402")
r = P4.run("--no-ship")
# Brett gathers the night into a flat lights/ folder by hand (Collect Lights style)
tmac = os.path.join(P4.sdest30, "C 9 - Cave Nebula")
ld = [d for d in os.listdir(tmac) if d.endswith("Day 1")][0]
os.makedirs(os.path.join(tmac, "lights"))
for fn in os.listdir(os.path.join(tmac, ld)):
    shutil.move(os.path.join(tmac, ld, fn), os.path.join(tmac, "lights", fn))
r = P4.run("--ship")
tE4 = os.path.join(P4.archive, "S30P", "Cave Nebula (Sh2-155)")
check("P4 frames moved into a flat lights folder are still found and shipped",
      "Shipped 2 file(s)" in r.stdout and "missing on Mac" not in r.stdout, r.stdout[-500:])
check("P4 a target whose camera token differs joins the archive's existing folder by name, next Day",
      os.path.isdir(os.path.join(tE4, "Sh2-155_sub Day 2"))
      and count_fits(os.path.join(tE4, "Sh2-155_sub Day 2")) == 2
      and not os.path.isdir(os.path.join(P4.archive, "S30P", "Cave Nebula (C 9)")),
      str(os.listdir(os.path.join(P4.archive, "S30P"))))

# ═══════════════ CHAIN D7: shipping without Delete rights (1.7.0) ════════════
print("\n── Chain D7: shipping without Delete rights (1.7.0, decision D7) ──")
# From 1.7.0 the archive's share user may create and write in the archive tree
# but never delete or rename there (spec P8), and in _verify only mac/ and
# lock/ are its own (10.1). teh.no_delete_env runs the real engine with those
# rights simulated, recording every refused attempt. 1.6.0 fails every check
# here: its probe, its .partial rename and its lock release all need Delete.
import hashlib
from datetime import datetime as _dt, timedelta as _td, timezone as _tz

def d7_tree(root):
    """Every file (size, mtime) and folder under root, '/'-separated."""
    out = {}
    for dp, dns, fns in os.walk(root):
        for d in dns:
            out[os.path.relpath(os.path.join(dp, d), root).replace(os.sep, "/") + "/"] = "dir"
        for fn in fns:
            p = os.path.join(dp, fn)
            st = os.stat(p)
            out[os.path.relpath(p, root).replace(os.sep, "/")] = (st.st_size, st.st_mtime_ns)
    return out

def d7_rows(path, state=None):
    try:
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(x) for x in f if x.strip()]
    except OSError:
        return []
    return [x for x in rows if state is None or x.get("state") == state]

def d7_bad(root):
    """Refused attempts, except the harmless try at taking the 1.6 lock in _verify."""
    return [d for d in teh.denied(root)
            if not (d["op"] == "write" and d["path"].replace(os.sep, "/").endswith("_verify/ship.lock"))]

def d7_sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()

# These checks are the Mac's ship over the share, run on any computer: the
# PC's own log lives in _verify/pc, which the share user may only read.
# D7_MAC is defined before chain P1 (the ship chains all run as the Mac)

def d7_at(arch, rel):
    return os.path.join(arch, *rel.split("\\"))

def d7_probe(env, code):
    """Load the engine in a child (as m), run `code`; the JSON it printed last."""
    head = ("import importlib.util, json, os, sys\n"
            "s = importlib.util.spec_from_file_location('eng', sys.argv[1])\n"
            "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n")
    r = subprocess.run([sys.executable, "-c", head + code, SCRIPT], env=env, input="",
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (r.stdout + r.stderr)[-300:]}

D7 = teh.Env("D7", asiair=False, seestar=True)
D7.env.update(D7_MAC)
d7a = D7.archive
os.makedirs(os.path.join(d7a, "S30P")); os.makedirs(os.path.join(d7a, "_verify"))
with open(os.path.join(d7a, "_verify", "shipped.jsonl"), "w", encoding="utf-8") as f:
    # the 1.6 Mac's ship log: history now, never written again
    f.write(json.dumps({"relpath": "S30P\\old.fit", "size": 1, "sha256": "0" * 64}) + "\n")
for st in ("20260910-224402", "20260910-225402", "20260911-224402"):
    D7.add_seestar_sub("M 27", st)
D7.run("--no-ship")
ND = teh.no_delete_env(D7.root, d7a)
d7_before = d7_tree(d7a)
r = D7.run("--ship", extra_env=ND)
d7_after = d7_tree(d7a)
mlog = os.path.join(d7a, "_verify", "mac", "shipped.jsonl")
d7_started, d7_shipped = d7_rows(mlog, "started"), d7_rows(mlog, "shipped")
check("D7 without Delete rights the ship still files every frame under its final name",
      "Shipped 3 file(s)" in r.stdout and len(d7_shipped) == 3
      and all(os.path.isfile(d7_at(d7a, x["relpath"])) for x in d7_shipped),
      r.stdout[-500:] + r.stderr[-300:])
check("D7 ...and never tries to delete, rename or write over anything on the archive "
      "(its one refused try is the 1.6 lock in _verify)",
      d7_bad(D7.root) == [], str(teh.denied(D7.root))[:400])
_new = sorted(set(d7_after) - set(d7_before))
_changed = sorted(k for k in d7_before if k in d7_after and d7_before[k] != d7_after[k])
_gone = sorted(set(d7_before) - set(d7_after))
check("D7 all it writes is on the spec's allow-list: frames in the archive tree, its log in "
      "_verify/mac, its lock in _verify/lock; no .partial anywhere (10.1)",
      _new and not _gone and not _changed
      and all(p.startswith(("S30P/", "_verify/mac/", "_verify/lock/")) for p in _new)
      and not any(".partial" in p for p in d7_after),
      f"new={_new} changed={_changed} gone={_gone}")
check("D7 the 1.6 ship log in _verify is left exactly as it was",
      "_verify/shipped.jsonl" in d7_after
      and d7_before["_verify/shipped.jsonl"] == d7_after["_verify/shipped.jsonl"])
check("D7 a 'started' row before each frame and a 'shipped' row after its read-back, "
      "with the schema, size and hash",
      len(d7_started) == 3 and {x["relpath"] for x in d7_started} == {x["relpath"] for x in d7_shipped}
      and all(x.get("schema") == "ship-row/1" and x.get("sha256") and x.get("size")
              for x in d7_started + d7_shipped), str(d7_rows(mlog))[:400])
check("D7 the archive lock lives in _verify/lock and is released afterwards",
      not os.path.exists(os.path.join(d7a, "_verify", "lock", "ship.lock"))
      and not os.path.exists(os.path.join(d7a, "_verify", "ship.lock")))

# a copy cut off mid-file (the share went away), the PC sets it aside, the retry
D7b = teh.Env("D7b", asiair=False, seestar=True)
D7b.env.update(D7_MAC)
b_arch = D7b.archive
os.makedirs(os.path.join(b_arch, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260911-224402"):
    D7b.add_seestar_sub("M 27", st)
D7b.run("--no-ship")
r = D7b.run("--ship", extra_env=teh.no_delete_env(D7b.root, b_arch, cut_ship=3))
blog = os.path.join(b_arch, "_verify", "mac", "shipped.jsonl")
_failed = d7_rows(blog, "failed")
cut_rel = _failed[0]["relpath"] if _failed else "missing"
cut_path = d7_at(b_arch, cut_rel)
check("D7 a copy cut off mid-file stays under its final name, logged 'failed'; nothing is "
      "renamed or deleted",
      "Shipped 2 file(s)" in r.stdout and len(_failed) == 1 and "cut off" in _failed[0].get("why", "")
      and os.path.isfile(cut_path) and os.path.getsize(cut_path) < _failed[0]["size"]
      and d7_bad(D7b.root) == [], r.stdout[-400:] + str(_failed))
check("D7 ...and that frame is not stamped shipped in the ledger",
      sum(1 for e in D7b.ledger()["files"].values() if e.get("archiveShippedAt")) == 2)
D7b.add_seestar_sub("M 27", "20260912-224402")          # a new night meanwhile
D7b.run("--no-ship")
_size_cut = os.path.getsize(cut_path) if os.path.isfile(cut_path) else -1
r = D7b.run("--ship", extra_env=teh.no_delete_env(D7b.root, b_arch))
check("D7 the next ship leaves the unfinished copy alone for the PC and says so; the new "
      "night still ships",
      "1 file(s) wait for the archive sweep to set aside an unfinished copy" in r.stdout
      and "Shipped 1 file(s)" in r.stdout and os.path.getsize(cut_path) == _size_cut
      and len(d7_rows(blog, "started")) == 4, r.stdout[-500:])
# the PC's sweep sets it aside (the PC may move files on the archive; the Mac may not)
_q = os.path.join(b_arch, "_Quarantine", "ship-incomplete", *cut_rel.split("\\"))
os.makedirs(os.path.dirname(_q), exist_ok=True)
shutil.move(cut_path, _q)
r = D7b.run("--ship", extra_env=teh.no_delete_env(D7b.root, b_arch))
_again = [x for x in d7_rows(blog, "shipped") if x["relpath"] == cut_rel]
check("D7 once the PC has set it aside, the frame goes again to the same path",
      "Shipped 1 file(s)" in r.stdout and len(_again) == 1 and os.path.isfile(cut_path)
      and d7_sha(cut_path) == _again[0]["sha256"] and d7_bad(D7b.root) == [], r.stdout[-400:])
_days = {}
for x in d7_rows(blog, "shipped"):
    _days.setdefault(x["relpath"].split("\\")[-2], set()).add(
        re.search(r"(\d{8})-\d{6}", x["relpath"]).group(1))
check("D7 ...so its night keeps its Day folder, and the new night took the next Day",
      len(_days) == 3 and all(len(v) == 1 for v in _days.values()), str(_days))

# every byte arrived but the "shipped" row (and the ledger stamp) didn't
D7.add_seestar_sub("M 27", "20260913-224402")
D7.run("--no-ship")
D7.run("--ship", extra_env=ND)
_rows = d7_rows(mlog)
_last = [x for x in _rows if x.get("state") == "shipped"][-1]["relpath"]
with open(mlog, "w", encoding="utf-8") as f:
    for x in _rows:
        if not (x.get("state") == "shipped" and x["relpath"] == _last):
            f.write(json.dumps(x) + "\n")
_ledp = os.path.join(D7.state, "ledger.json")
_led = json.load(open(_ledp, encoding="utf-8"))
for e in _led["files"].values():
    if e.get("archiveLocation") == _last:
        e.pop("archiveLocation"); e.pop("archiveShippedAt")
json.dump(_led, open(_ledp, "w", encoding="utf-8"))
r = D7.run("--ship", extra_env=ND)
_adopted = [x for x in d7_rows(mlog, "shipped") if x["relpath"] == _last]
check("D7 a complete copy whose 'shipped' row was lost is recognised by its hash, not left waiting",
      "Shipped 1 file(s)" in r.stdout and len(_adopted) == 1 and _adopted[0].get("adopted") is True
      and any(e.get("archiveLocation") == _last for e in D7.ledger()["files"].values()),
      r.stdout[-400:])

# the Mac's copy changed since import: nothing is started for it
D7.add_seestar_sub("M 27", "20260914-224402")
D7.run("--no-ship")
_e14 = [e for e in D7.ledger()["files"].values() if e["filename"] == "20260914-224402.fit"][0]
_p14 = os.path.join(_e14["dest"], _e14["filename"])
_b = bytearray(open(_p14, "rb").read()); _b[-10] ^= 0xFF
open(_p14, "wb").write(bytes(_b))
_n_started = len(d7_rows(mlog, "started"))
r = D7.run("--ship", extra_env=ND)
check("D7 a frame changed on this computer since import is not sent, and nothing is started "
      "for it on the archive (1.6 renamed such a copy .BAD after writing it)",
      "no longer matches the ledger" in r.stdout and len(d7_rows(mlog, "started")) == _n_started
      and not any("20260914-224402" in p for p in d7_tree(d7a)), r.stdout[-400:])
open(_p14, "wb").write(bytes(_b[:-10]) + bytes([_b[-10] ^ 0xFF]) + bytes(_b[-9:]))  # put it back

# the archive lock (spec 11): live, stale, and a 1.6 machine's
_lockp = os.path.join(d7a, "_verify", "lock", "ship.lock")
def d7_put_lock(minutes_ago):
    t = (_dt.now(_tz.utc) - _td(minutes=minutes_ago)).isoformat(timespec="seconds")
    with open(_lockp, "w", encoding="utf-8") as f:
        json.dump({"schema": "ship-lock/1", "machineId": "chillblast", "machine": "the-pc",
                   "host": "CHILLBLAST", "pid": 4242, "op": "ship", "startedAt": t,
                   "renewedAt": t}, f)
d7_put_lock(1)
r = D7.run("--ship", extra_env=ND)
check("D7 another computer's live lock (renewed a minute ago): nothing shipped, its lock left alone",
      "CHILLBLAST is shipping into the archive right now" in r.stdout and "Shipped" not in r.stdout
      and json.load(open(_lockp, encoding="utf-8"))["host"] == "CHILLBLAST", r.stdout[-300:])
d7_put_lock(11)
r = D7.run("--ship", extra_env=ND)
check("D7 a lock not renewed for ten minutes is broken, that is written in the ship log, and "
      "the ship goes ahead",
      "Breaking a stale archive ship lock" in r.stdout and "Shipped 1 file(s)" in r.stdout
      and any(x.get("state") == "lock-broken" and (x.get("held") or {}).get("host") == "CHILLBLAST"
              for x in d7_rows(mlog)) and not os.path.exists(_lockp), r.stdout[-400:])
_legacy = os.path.join(d7a, "_verify", "ship.lock")
with open(_legacy, "w", encoding="utf-8") as f:
    json.dump({"machine": "old-mac", "host": "OLDMAC", "pid": 1, "at": "2026-10-03T090000"}, f)
D7.add_seestar_sub("M 27", "20260916-224402")
D7.run("--no-ship")
r = D7.run("--ship", extra_env=ND)
check("D7 a 1.6 importer's fresh _verify/ship.lock still stops this ship",
      "OLDMAC (an older importer) is shipping" in r.stdout and "Shipped" not in r.stdout
      and not os.path.exists(_lockp), r.stdout[-300:])
_old = time.time() - 7 * 3600
os.utime(_legacy, (_old, _old))
r = D7.run("--ship", extra_env=ND)
check("D7 ...but not once it is six hours old; the old lock file is left where it is",
      "Shipped 1 file(s)" in r.stdout and os.path.isfile(_legacy), r.stdout[-300:])
os.remove(_legacy)
got = d7_probe(D7.env, "\n".join([
    "p = os.path.join(m.ARCHIVE_MOUNT, '_verify', 'lock', 'ship.lock')",
    "L = m._archive_ship_lock(m.ARCHIVE_MOUNT)",
    "L.rec['renewedAt'] = '2000-01-01T00:00:00+00:00'",
    "ok1 = L.renew()",
    "fresh = json.load(open(p))['renewedAt'] != '2000-01-01T00:00:00+00:00'",
    "json.dump(dict(json.load(open(p)), pid=999999, host='OTHER'), open(p, 'w'))",
    "ok2 = L.renew()",
    "lost = L.lost",
    "L.release()",
    "print(json.dumps({'ok1': ok1, 'fresh': fresh, 'ok2': ok2, 'lost': lost,",
    "                  'kept': json.load(open(p))['host'] == 'OTHER'}))"]))
check("D7 the holder renews its lock, notices when another run has taken it over, and then "
      "leaves that run's lock alone",
      got == {"ok1": True, "fresh": True, "ok2": False, "lost": True, "kept": True}, str(got))
if os.path.exists(_lockp):
    os.remove(_lockp)

# why the archive isn't reachable (fix d)
D7d = teh.Env("D7d", asiair=False, seestar=True)
D7d.env.update(D7_MAC)
D7d.add_seestar_sub("M 27", "20260910-224402")
D7d.run("--no-ship")
r1 = D7d.run("--ship")
os.makedirs(D7d.archive)
r2 = D7d.run("--ship")
os.makedirs(os.path.join(D7d.archive, "S30P")); os.makedirs(os.path.join(D7d.archive, "_verify"))
open(os.path.join(D7d.archive, "_verify", "mac"), "w").close()       # can't be a folder now
r3 = D7d.run("--ship")
check("D7 'not reachable' says why: not mounted, no camera folders, or _verify/mac can't be "
      "written (fix d)",
      ("the folder isn't there" if os.name == "nt" else "the share isn't mounted") in r1.stdout
      and "none of S30P" in r2.stdout and "can't write in _verify" in r3.stdout
      and all(x.returncode == 0 and "not reachable" in x.stdout for x in (r1, r2, r3)),
      r1.stdout[-200:] + r2.stdout[-200:] + r3.stdout[-200:])
D7d.add_seestar_sub("M 27", "20260911-224402")
shutil.rmtree(D7d.archive)
r = D7d.run(extra_env={"ASTRO_ARCHIVE_URL": "smb://astro@TESTPC/AstroImageData"})
check("D7 a Terminal import with the share down still asks Finder to connect without a word, "
      "as 1.6 did",
      [c.get("url") for c in teh.os_calls(D7d.root, "mount")] == ["smb://astro@TESTPC/AstroImageData"]
      and "Finder" not in r.stdout and "not reachable" not in r.stdout and "Shipped" not in r.stdout,
      r.stdout[-300:])

# the archive's free space, and the PC's verified rows in _verify/pc
D7.add_seestar_sub("M 27", "20260917-224402")
D7.run("--no-ship")
_n_started = len(d7_rows(mlog, "started"))
r = D7.run("--ship", extra_env=dict(ND, ASTRO_ARCHIVE_MIN_FREE_GB="100000000"))
check("D7 a ship that would leave the archive short of space sends nothing and says so",
      "Nothing shipped: free up space on the archive" in r.stdout
      and len(d7_rows(mlog, "started")) == _n_started, r.stdout[-300:])
_ship_rows = d7_rows(mlog, "shipped")
with open(os.path.join(d7a, "_verify", "pc", "verified.jsonl"), "w", encoding="utf-8") as f:
    for x in _ship_rows[:2]:
        f.write(json.dumps({"schema": "verified-row/1", "relpath": x["relpath"], "sha256": x["sha256"],
                            "size": x["size"], "verifiedAt": "2026-10-04T033000"}) + "\n")
r = D7.run("--ship", extra_env=ND)
_ver = [e for e in D7.ledger()["files"].values() if e.get("archiveVerifiedAt") == "2026-10-04T033000"]
check("D7 the PC's verified rows, now in _verify/pc, stamp archiveVerifiedAt",
      len(_ver) == 2 and "2 frame(s) confirmed verified" in r.stdout, r.stdout[-300:])

# this computer's names (spec section 2)
_mid = json.load(open(os.path.join(D7.state, "machine.json"), encoding="utf-8"))["id"]
_idcode = "print(json.dumps(m.machine_identity()))"
g1 = d7_probe(D7.env, _idcode)
g2 = d7_probe(dict(D7.env, ASTRO_MACHINE_ID="Chill Blast"), _idcode)
g3 = d7_probe(dict(D7.env, ASTRO_MACHINE_ID="chillblast", ASTRO_MACHINE_LABEL="Chillblast"), _idcode)
_slug = "mac" if sys.platform == "darwin" else ("pc" if os.name == "nt" else "linux")
check("D7 each computer has a short name and a label beside its unchanged id; a name that "
      "breaks the rule is flagged",
      g1.get("id") == _mid and g1.get("slug") == _slug and g1.get("slugValid") is True
      and g2.get("slugValid") is False and g3.get("slug") == "chillblast"
      and g3.get("label") == "Chillblast" and g3.get("slugValid") is True and g3.get("id") == _mid,
      f"{g1} {g2} {g3}")
D7.add_seestar_sub("M 27", "20260918-224402")
D7.run("--no-ship")
_n_rows = len(d7_rows(mlog))
r = D7.run("--ship", extra_env=dict(ND, ASTRO_MACHINE_ID="Chill Blast"))
check("D7 ...and with such a name the ship writes nothing and says what to change",
      "Nothing shipped: this computer's short name 'Chill Blast' breaks the rule" in r.stdout
      and "ASTRO_MACHINE_ID" in r.stdout and len(d7_rows(mlog)) == _n_rows
      and not os.path.exists(_lockp), r.stdout[-300:])
r = D7.run("--ship", extra_env=dict(ND, ASTRO_MACHINE_ID="chillblast"))
_last = d7_rows(mlog, "shipped")[-1:]
check("D7 ...while a good one goes into each row it writes",
      "Shipped 1 file(s)" in r.stdout and _last and _last[0].get("machineId") == "chillblast",
      r.stdout[-300:])

# Collect Lights copies (fix b)
D7e = teh.Env("D7e", asiair=False, seestar=True)
D7e.env.update(D7_MAC)
os.makedirs(os.path.join(D7e.archive, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260910-230402"):
    D7e.add_seestar_sub("C 9", st)
D7e.run("--no-ship")
_tmac = os.path.join(D7e.sdest30, "C 9 - Cave Nebula")
_day = [d for d in os.listdir(_tmac) if d.endswith("Day 1")][0]
os.makedirs(os.path.join(_tmac, "lights", "lights"))
for fn in sorted(os.listdir(os.path.join(_tmac, _day))):
    _dst = os.path.join(_tmac, "lights", "lights", f"{_day.replace(' ', '_')}_{fn}")
    shutil.move(os.path.join(_tmac, _day, fn), _dst)
    if fn.startswith("20260910-230402"):          # same size, other bytes: not the frame
        _b = bytearray(open(_dst, "rb").read()); _b[-5] ^= 0xFF
        open(_dst, "wb").write(bytes(_b))
r = D7e.run("--ship", extra_env=teh.no_delete_env(D7e.root, D7e.archive))
_on_e = sorted(f for _dp, _d, fs in os.walk(os.path.join(D7e.archive, "S30P")) for f in fs)
check("D7 a frame Collect Lights renamed into lights/lights is found and filed under its own "
      "name (fix b)",
      "Shipped 2 file(s)" in r.stdout and "missing on Mac" not in r.stdout
      and _on_e == ["20260910-224402.fit", "20260910-225402.fit"], r.stdout[-400:] + str(_on_e))
check("D7 ...but a renamed file of the same size with other bytes is not taken for the frame",
      "no longer matches the ledger" in r.stdout and d7_bad(D7e.root) == [], r.stdout[-300:])

# calibration frames go with their lights (fix a)
D7c = teh.Env("D7c")
D7c.env.update(D7_MAC)
os.makedirs(os.path.join(D7c.archive, "ZWO Askar Scopes"))
D7c.add_light("Plan", "M 27", "0001", dt="20260721-010000")
D7c.add_light("Plan", "M 27", "0002", dt="20260721-011000")
D7c.add_cal("Bias", "1.0ms", "20260719-090000")
D7c.add_cal("Dark", "300.0s", "20260719-091000")
D7c.add_cal("Flat", "20.0ms", "20260720-090000", filt="LUltimate")
D7c.run("--no-ship", stdin="n\n")
r = D7c.run("--ship", "--dry-run")
check("D7 a dry run lists the calibration frames that would go, on their own line",
      "of which calibration frames: 3 file(s)" in r.stdout, r.stdout[-400:])
r = D7c.run("--ship", extra_env=teh.no_delete_env(D7c.root, D7c.archive))
_tE = os.path.join(D7c.archive, "ZWO Askar Scopes", "Dumbbell Nebula (M 27)", "Dumbbell Nebula (M 27) Day 1")
_cal_on_e = {k: os.listdir(os.path.join(_tE, "calibration", k))
             for k in ("biases", "darks", "flats") if os.path.isdir(os.path.join(_tE, "calibration", k))}
_cled = D7c.ledger()["calibration"]
check("D7 calibration frames now go with their lights, into the archive Day folder's "
      "calibration/biases, darks and flats (fix a)",
      "Shipped 5 file(s)" in r.stdout and sorted(_cal_on_e) == ["biases", "darks", "flats"]
      and all(len(v) == 1 for v in _cal_on_e.values()) and d7_bad(D7c.root) == []
      and all(len(c.get("archive") or {}) == 1 and all(x.get("shippedAt") and "\\calibration\\" in x["location"]
                                                       for x in c["archive"].values())
              for c in _cled.values()),
      r.stdout[-400:] + str(_cal_on_e))
_crows = [x for x in d7_rows(os.path.join(D7c.archive, "_verify", "mac", "shipped.jsonl"), "shipped")
          if "\\calibration\\" in x["relpath"]]
with open(os.path.join(D7c.archive, "_verify", "pc", "verified.jsonl"), "w", encoding="utf-8") as f:
    for x in _crows:
        f.write(json.dumps({"relpath": x["relpath"], "sha256": x["sha256"], "size": x["size"],
                            "verifiedAt": "2026-10-04T033000"}) + "\n")
r = D7c.run("--ship", extra_env=teh.no_delete_env(D7c.root, D7c.archive))
check("D7 ...the PC's check stamps each calibration copy, and nothing is sent twice",
      len(_crows) == 3 and "Ship: 0 file(s)" in r.stdout
      and all(x.get("verifiedAt") == "2026-10-04T033000"
              for c in D7c.ledger()["calibration"].values() for x in c["archive"].values()),
      r.stdout[-300:])

# The same under the operating system's own rights (plan, phase 0): a camera
# folder whose Delete is refused by an ACL (a Mac) or icacls (the PC), so a
# delete or rename anywhere in the ship would fail for real. Not on Linux
# (no such ACLs, and a test there may run as root, which ignores them).
D7r = teh.Env("D7r", asiair=False, seestar=True)
D7r.env.update(D7_MAC)
_rcam = os.path.join(D7r.archive, "S30P")
os.makedirs(_rcam); os.makedirs(os.path.join(D7r.archive, "_verify", "mac"))
for st in ("20260910-224402", "20260911-224402"):
    D7r.add_seestar_sub("M 27", st)
D7r.run("--no-ship")
# Who runs this test, asked of the OS: the suite wipes its own environment for
# test mode (isolate_runner), so USERDOMAIN and USERNAME are empty here. An
# empty name made icacls put the rule on the group "BUILTIN", which binds
# nobody, and the delete went through (first PC run, 11 Oct).
_me = ""
if os.name == "nt":
    _me = subprocess.run(["whoami"], capture_output=True, text=True).stdout.strip()
    if not _me:
        try:
            _me = os.getlogin()
        except OSError:
            _me = ""
if sys.platform == "darwin":
    _deny = ["chmod", "+a", "everyone deny delete,delete_child,file_inherit,directory_inherit", _rcam]
    _undo = ["chmod", "-R", "-N", _rcam]
elif os.name == "nt" and _me:
    _deny = ["icacls", _rcam, "/deny", f"{_me}:(OI)(CI)(DE,DC)"]
    _undo = ["icacls", _rcam, "/remove:d", _me, "/t", "/c", "/q"]
else:
    _deny = _undo = None
if _deny:
    _dr = subprocess.run(_deny, capture_output=True, text=True)
    try:
        r = D7r.run("--ship")
        _shipped = [os.path.join(dp, f) for dp, _d, fs in os.walk(_rcam) for f in fs]
        _acl = ""
        if _shipped and os.name == "nt":          # what the rule really put on the file
            _acl = " || ".join(subprocess.run(["icacls", q], capture_output=True, text=True).stdout.strip()[:220]
                               for q in (_shipped[0], os.path.dirname(_shipped[0]), _rcam))
        try:
            os.remove(_shipped[0])
            _refused = False
        except (OSError, IndexError):
            _refused = bool(_shipped)
        check("D7 under a real no-Delete rule from the operating system (an ACL on a Mac, icacls "
              "on the PC) the ship still files every frame, and a delete there is refused",
              _dr.returncode == 0 and "Shipped 2 file(s)" in r.stdout and len(_shipped) == 2
              and _refused,
              f"refused={_refused} shipped-on-disk={len(_shipped)} said-shipped-2={'Shipped 2 file(s)' in r.stdout} "
              f"ship rc={r.returncode} rights rc={_dr.returncode} | {r.stdout[-300:]!r} | {r.stderr[-300:]!r} "
              f"| {(_dr.stdout + _dr.stderr)[-120:]!r} | acl: {_acl}")
    finally:
        subprocess.run(_undo, capture_output=True, text=True)
elif os.name == "nt" or sys.platform == "darwin":
    # on Brett's machines this check must run: a skip there is a failure (1.7.0)
    check("D7 a real no-Delete folder from the operating system could be set up on this "
          "Mac or PC (the check above needs it)", False,
          "this PC could not say who runs the test (whoami failed)" if os.name == "nt"
          else "chmod +a / the ACL test could not be set up on this Mac")
else:
    skip("D7 a real no-Delete folder from the operating system (a Mac or the PC only)")

# ═══════════════ CHAIN PC: the archive PC's own jobs (1.7.0, phase 0) ════════
print("\n── Chain PC: the PC's sweep, inventory, hash cache and requests (1.7.0) ──")
# The PC runs this same engine (Sync View spec, section 2): --sweep replaces
# sweep.ps1 and writes only in _verify/pc; it sets aside only copies a ship
# started and never finished (decision 1), never the hand-copied ones. Test
# mode stands in for the PC on any computer.
import glob as _glob
PCX = {"ASTRO_SHIP_FOLDER": "pc", "ASTRO_SHIP_LOG": "shipped-pc.jsonl",
       "ASTRO_MACHINE_ID": "chillblast", "ASTRO_MACHINE_LABEL": "Chillblast"}
_READ = "unbuffered" if os.name == "nt" else "buffered"

def pc_rows(arch, name, **match):
    return [r for r in d7_rows(os.path.join(arch, "_verify", "pc", name))
            if all(r.get(k) == v for k, v in match.items())]

def pc_json(arch, *parts):
    try:
        with open(os.path.join(arch, "_verify", "pc", *parts), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

def pc_file(arch, rel, data):
    p = os.path.join(arch, *rel.replace("\\", "/").split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p

def pc_sha(b):
    return hashlib.sha256(b).hexdigest()

def pc_utc(minutes_ago=0):
    return (_dt.now(_tz.utc) - _td(minutes=minutes_ago)).isoformat(timespec="seconds")

def pc_put_rows(path, rows, mode="a"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode, encoding="utf-8") as f:
        for x in rows:
            f.write(json.dumps(x) + "\n")

# the Mac ships four frames into the archive (D7 rights) ...
PCS = teh.Env("PCS", asiair=False, seestar=True)
PCS.env.update(D7_MAC)
pa = PCS.archive
os.makedirs(os.path.join(pa, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260911-224402", "20260911-225402"):
    PCS.add_seestar_sub("M 27", st)
PCS.run("--no-ship")
ND_S = teh.no_delete_env(PCS.root, pa)
r = PCS.run("--ship", extra_env=ND_S)
assert "Shipped 4 file(s)" in r.stdout, r.stdout[-400:]
# ... beside the 1.6 logs, now history, and the PC's own 1.7 log
_old_dir = "S30P\\Old (X 1)\\X 1_sub Day 1\\"
pc_file(pa, _old_dir + "old.fit", b"old frame")
pc_file(pa, _old_dir + "done.fit", b"done")
pc_file(pa, _old_dir + "bad.fit", b"wrong bytes")
pc_file(pa, _old_dir + "short.fit", b"12345")
_zwo = "ZWO Askar Scopes\\T (T 1)\\T (T 1) Day 1\\Light_T_1.fit"
pc_file(pa, _zwo, b"PC frame")
pc_put_rows(os.path.join(pa, "_verify", "shipped.jsonl"), [
    {"relpath": _old_dir + "old.fit", "size": 9, "sha256": pc_sha(b"old frame"), "machine": "Mac"},
    {"relpath": _old_dir + "done.fit", "size": 4, "sha256": pc_sha(b"done"), "machine": "Mac"},
    {"relpath": _old_dir + "bad.fit", "size": 11, "sha256": pc_sha(b"right bytes"), "machine": "Mac"},
    {"relpath": _old_dir + "short.fit", "size": 9, "sha256": pc_sha(b"123456789"), "machine": "Mac"},
    {"relpath": _old_dir + "gone.fit", "size": 3, "sha256": pc_sha(b"abc"), "machine": "Mac"},
    {"relpath": "..\\..\\outside.fit", "size": 3, "sha256": pc_sha(b"abc"), "machine": "Mac"}], "w")
pc_put_rows(os.path.join(pa, "_verify", "verified.jsonl"), [
    {"relpath": _old_dir + "done.fit", "sha256": pc_sha(b"done"), "size": 4,
     "verifiedAt": "2026-09-27T033000"}], "w")
pc_put_rows(os.path.join(pa, "_verify", "pc", "shipped-pc.jsonl"), [
    {"schema": "ship-row/1", "state": s_, "relpath": _zwo, "size": 8, "sha256": pc_sha(b"PC frame"),
     "machine": "PC", "machineId": "chillblast", "shipId": "p1", "at": pc_utc(90)}
    for s_ in ("started", "shipped")], "w")
_leg = {n: d7_sha(os.path.join(pa, "_verify", n)) for n in ("shipped.jsonl", "verified.jsonl")}
r = PCS.run("--sweep", extra_env=PCX)
_ver = pc_rows(pa, "verified.jsonl")
_prob = pc_rows(pa, "problems.jsonl")
_st = pc_json(pa, "status.json")
_mac_rels = {x["relpath"] for x in d7_rows(os.path.join(pa, "_verify", "mac", "shipped.jsonl"), "shipped")}
check("PC the sweep re-reads every frame each computer's log calls shipped (the 1.6 Mac's in "
      "_verify, the Mac's in _verify/mac, the PC's own in _verify/pc) from the PC's disk, and "
      "records each match in _verify/pc/verified.jsonl: schema, how it was read, by whom",
      r.returncode == 0 and {x["relpath"] for x in _ver} == _mac_rels | {_old_dir + "old.fit", _zwo}
      and len(_ver) == 6
      and all(x.get("schema") == "verified-row/1" and x.get("read") == _READ
              and x.get("hashedBy") == "chillblast" for x in _ver), r.stdout[-400:] + str(_ver)[:300])
check("PC ...a frame the old sweep verified isn't read again, and the 1.6 files in _verify are "
      "left exactly as they were",
      not any(x["relpath"].endswith("done.fit") for x in _ver)
      and _leg == {n: d7_sha(os.path.join(pa, "_verify", n)) for n in _leg}
      and not _glob.glob(os.path.join(pa, "_verify", "sweep_*.log")), str(_leg))
check("PC a wrong hash, a wrong size, a missing file and a path that leaves the archive each "
      "become one problem row, and the sweep says where to look",
      sorted(x["problem"] for x in _prob) == ["hash", "missing", "outside archive", "size 5"]
      and next(x for x in _prob if x["problem"] == "hash").get("found") == pc_sha(b"wrong bytes")
      and all(x.get("schema") == "problem-row/1" for x in _prob) and "ATTENTION" in r.stdout,
      str(_prob)[:400])
check("PC status.json keeps the old sweep's fields (Brett's PowerShell checks read them) and adds "
      "the new ones; the sweep's log is in _verify/pc",
      _st.get("verifiedThisRun") == 6 and _st.get("failedThisRun") == 3
      and _st.get("missingThisRun") == 1 and _st.get("pendingBefore") == 10
      and _st.get("totalVerified") == 7 and _st.get("totalProblems") == 4
      and _st.get("schema") == "sweep-status/1" and _st.get("machineId") == "chillblast"
      and _st.get("read") == _READ and _st.get("sweptAt") and _st.get("sweptAtUtc")
      and len(_glob.glob(os.path.join(pa, "_verify", "pc", "sweep_*.log"))) == 1, str(_st))
r = PCS.run("--sweep", extra_env=PCX)
check("PC a second sweep has nothing left to check: a problem is never retried by itself",
      len(pc_rows(pa, "verified.jsonl")) == 6 and len(pc_rows(pa, "problems.jsonl")) == 4
      and pc_json(pa, "status.json").get("pendingBefore") == 0, r.stdout[-300:])
r = PCS.run("--ship", extra_env=ND_S)
check("PC ...and the Mac's next ship stamps its four frames verified from _verify/pc",
      "4 frame(s) confirmed verified by the PC sweep" in r.stdout
      and sum(1 for e in PCS.ledger()["files"].values() if e.get("archiveVerifiedAt")) == 4,
      r.stdout[-300:])

# copies a ship never finished: set aside, only those, and only when it's safe
PCQ = teh.Env("PCQ", asiair=False, seestar=True)
PCQ.env.update(D7_MAC)
qa = PCQ.archive
os.makedirs(os.path.join(qa, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260911-224402"):
    PCQ.add_seestar_sub("M 27", st)
PCQ.run("--no-ship")
r = PCQ.run("--ship", extra_env=teh.no_delete_env(PCQ.root, qa, cut_ship=2))
qlog = os.path.join(qa, "_verify", "mac", "shipped.jsonl")
_cut = d7_rows(qlog, "failed")
_cut_rel = _cut[0]["relpath"] if _cut else "?"
_cut_path = d7_at(qa, _cut_rel)
_rd = os.path.join(qa, "_verify", "mac", "requests")
_reqs = sorted(os.listdir(_rd)) if os.path.isdir(_rd) else []
check("PC a ship that leaves a copy unfinished asks the PC for a sweep straight away "
      "(a request in _verify/mac/requests)",
      "Shipped 2 file(s)" in r.stdout and len(_cut) == 1 and len(_reqs) == 1
      and re.fullmatch(r"sweep-\d{8}T\d{6}Z-[a-z0-9-]+-[0-9a-f]{8}\.json", _reqs[0] or "")
      and "Asked the PC" in r.stdout, r.stdout[-400:] + str(_reqs))
_hand = pc_file(qa, "S30P/Hand (H 1)/H 1_sub Day 1/Light_hand.fit", b"hand copy")   # like the 865
_dss = pc_file(qa, "S30P/Dumbbell Nebula (M 27)/M 27_sub Day 1/.DS_Store", b"x")
r = PCQ.run("--sweep", extra_env=PCX)
check("PC the sweep leaves an unfinished copy alone for ten minutes after its ship",
      os.path.isfile(_cut_path) and not os.path.exists(os.path.join(qa, "_Quarantine"))
      and "less than ten minutes" in r.stdout, r.stdout[-300:])
r = PCQ.run("--pc-tick", extra_env=PCX)
_resp = pc_json(qa, "responses", _reqs[0] if _reqs else "?")
check("PC ...so the Mac's request is answered 'queued' and tried again at the next tick",
      _resp.get("status") == "queued" and _resp.get("schema") == "response/1", str(_resp))
_rows = d7_rows(qlog)
for x in _rows:
    x["at"] = pc_utc(60)                  # an hour passes (the copy was written after its row)
pc_put_rows(qlog, _rows, "w")
_qlock = os.path.join(qa, "_verify", "lock", "ship.lock")
with open(_qlock, "w", encoding="utf-8") as f:
    json.dump({"schema": "ship-lock/1", "machineId": "mac", "host": "BRETTS-MAC", "pid": 1,
               "op": "ship", "startedAt": pc_utc(2), "renewedAt": pc_utc(1)}, f)
r = PCQ.run("--sweep", extra_env=PCX)
check("PC ...and alone while any ship holds the archive lock",
      os.path.isfile(_cut_path) and "a ship is running" in r.stdout, r.stdout[-300:])
os.remove(_qlock)
r = PCQ.run("--pc-tick", extra_env=PCX)
_qdest = os.path.join(qa, "_Quarantine", "ship-incomplete", *_cut_rel.split("\\"))
_qrows = pc_rows(qa, "quarantine.jsonl")
check("PC then it moves that copy, and only it, into _Quarantine/ship-incomplete under the same "
      "path, and logs it; the hand-copied frame and Finder's file stay where they are",
      not os.path.exists(_cut_path) and os.path.isfile(_qdest) and len(_qrows) == 1
      and _qrows[0].get("relpath") == _cut_rel and _qrows[0].get("state") == "failed"
      and _qrows[0].get("schema") == "quarantine-row/1"
      and _qrows[0].get("expectedSize", 0) > _qrows[0].get("size", 0)
      and os.path.isfile(_hand) and os.path.isfile(_dss), str(_qrows)[:400])
_resp = pc_json(qa, "responses", _reqs[0] if _reqs else "?")
check("PC ...and answers the Mac's request: done, with what it did",
      _resp.get("status") == "done" and (_resp.get("result") or {}).get("setAside") == 1
      and os.path.isfile(os.path.join(_rd, _reqs[0] if _reqs else "?")), str(_resp))
r = PCQ.run("--ship", extra_env=teh.no_delete_env(PCQ.root, qa))
check("PC the Mac's next ship sends that frame again, to the same path",
      "Shipped 1 file(s)" in r.stdout and os.path.isfile(_cut_path)
      and os.path.getsize(_cut_path) == _cut[0].get("size"), r.stdout[-300:])
r = PCQ.run("--sweep", extra_env=PCX)
check("PC ...and the next sweep verifies it",
      any(x["relpath"] == _cut_rel for x in pc_rows(qa, "verified.jsonl")), r.stdout[-300:])
PCQ.add_seestar_sub("M 27", "20260912-224402")
PCQ.run("--no-ship")
PCQ.run("--ship", extra_env=teh.no_delete_env(PCQ.root, qa))
_urel = d7_rows(qlog, "shipped")[-1]["relpath"]
_up = d7_at(qa, _urel)
with teh.held_exclusively(_up):
    r = PCQ.run("--sweep", extra_env=dict(PCX, **teh.read_error_env(PCQ.root, [_up])))
check("PC a shipped frame that can't be read just now (in use, or a disk error) gets no problem "
      "row: the sweep says so and reads it again next time",
      "couldn't be read just now" in r.stdout
      and not any(x["relpath"] == _urel for x in pc_rows(qa, "problems.jsonl"))
      and not any(x["relpath"] == _urel for x in pc_rows(qa, "verified.jsonl"))
      and pc_json(qa, "status.json").get("unreadableThisRun") == 1, r.stdout[-300:])
r = PCQ.run("--sweep", extra_env=PCX)
check("PC ...and once it can be read, the next sweep verifies it",
      any(x["relpath"] == _urel for x in pc_rows(qa, "verified.jsonl")), r.stdout[-300:])
# every byte arrived, but the read-back over the share said otherwise
PCQ.add_seestar_sub("M 27", "20260914-224402")
PCQ.run("--no-ship")
PCQ.run("--ship", extra_env=teh.no_delete_env(PCQ.root, qa))
_rows = d7_rows(qlog)
_whole = [x for x in _rows if x.get("state") == "shipped"][-1]
for x in _rows:
    if x is _whole:
        x.update(state="failed", why="read back differs from what was sent")
    if x.get("relpath") == _whole["relpath"]:
        x["at"] = pc_utc(60)
pc_put_rows(qlog, _rows, "w")
_ledp = os.path.join(PCQ.state, "ledger.json")
_led = json.load(open(_ledp, encoding="utf-8"))
for e in _led["files"].values():
    if e.get("archiveLocation") == _whole["relpath"]:
        e.pop("archiveLocation"); e.pop("archiveShippedAt")
json.dump(_led, open(_ledp, "w", encoding="utf-8"))
r = PCQ.run("--sweep", extra_env=PCX)
check("PC a copy whose read-back failed but whose bytes are all there is left where it is "
      "(the PC reads it whole and correct), with no problem row",
      os.path.isfile(d7_at(qa, _whole["relpath"])) and "whole and correct" in r.stdout
      and not any(x["relpath"] == _whole["relpath"] for x in pc_rows(qa, "quarantine.jsonl"))
      and not any(x["relpath"] == _whole["relpath"] for x in pc_rows(qa, "problems.jsonl")),
      r.stdout[-300:])
r = PCQ.run("--ship", extra_env=teh.no_delete_env(PCQ.root, qa))
check("PC ...and the Mac's next ship records it as shipped without sending it again",
      "Shipped 1 file(s)" in r.stdout
      and [x.get("adopted") for x in d7_rows(qlog, "shipped") if x["relpath"] == _whole["relpath"]] == [True]
      and any(e.get("archiveLocation") == _whole["relpath"] for e in PCQ.ledger()["files"].values()),
      r.stdout[-300:])
_odd1 = pc_file(qa, "S30P/Odd (O 1)/O 1_sub Day 1/older.fit", b"older")
teh.backdate(_odd1, 3 * 3600)
_odd2 = pc_file(qa, "S30P/Odd (O 1)/O 1_sub Day 1/bigger.fit", b"far too many bytes")
pc_put_rows(qlog, [{"schema": "ship-row/1", "state": "started", "relpath": rel, "size": size,
                    "sha256": "0" * 64, "machine": "Mac", "machineId": "mac", "shipId": "odd",
                    "at": pc_utc(60)}
                   for rel, size in (("S30P\\Odd (O 1)\\O 1_sub Day 1\\older.fit", 5),
                                     ("S30P\\Odd (O 1)\\O 1_sub Day 1\\bigger.fit", 4))])
PCQ.run("--sweep", extra_env=PCX)
r = PCQ.run("--sweep", extra_env=PCX)
_oddp = [x for x in pc_rows(qa, "problems.jsonl")
         if str(x.get("problem")).startswith("unfinished copy left where it is")]
check("PC a 'started' copy older than its ship, or bigger than its frame, is never moved: one "
      "problem row each, not repeated",
      os.path.isfile(_odd1) and os.path.isfile(_odd2) and len(_oddp) == 2
      and any("older than the ship" in x["problem"] for x in _oddp)
      and any("bigger than the frame" in x["problem"] for x in _oddp), str(_oddp)[:400])
_twice = "S30P\\Odd (O 1)\\O 1_sub Day 2\\twice.fit"
for n in (1, 2):
    pc_file(qa, _twice, b"half")
    pc_put_rows(qlog, [{"schema": "ship-row/1", "state": s_, "relpath": _twice, "size": 8,
                        "sha256": "1" * 64, "machine": "Mac", "machineId": "mac",
                        "shipId": f"t{n}", "at": pc_utc(60 - n)} for s_ in ("started", "failed")])
    PCQ.run("--sweep", extra_env=PCX)
_qd = os.path.join(qa, "_Quarantine", "ship-incomplete", "S30P", "Odd (O 1)", "O 1_sub Day 2")
check("PC a second unfinished copy under the same path is set aside beside the first, never over it",
      sorted(os.listdir(_qd)) == ["twice (2).fit", "twice.fit"] if os.path.isdir(_qd) else False,
      str(os.listdir(_qd)) if os.path.isdir(_qd) else "no folder")
_day1 = "S30P/Dumbbell Nebula (M 27)/M 27_sub Day 1/"
_op1 = pc_file(qa, _day1 + "20260910-224402.fit.mac.partial", b"p" * 10)
_op2 = pc_file(qa, _day1 + "20260910-224402.fit.BAD", b"b" * 20)
r = PCQ.run("--sweep", extra_env=PCX)
_st = pc_json(qa, "status.json")
check("PC partial and .BAD copies a 1.6 ship left are listed (status and log) and left where they are",
      (_st.get("oldPartials") or {}).get("count") == 2 and (_st.get("oldPartials") or {}).get("bytes") == 30
      and os.path.isfile(_op1) and os.path.isfile(_op2) and "--move-old-partials" in r.stdout,
      str(_st.get("oldPartials")) + r.stdout[-300:])
with open(os.path.join(qa, "_verify", "ship.lock"), "w") as f:
    f.write("{}")
PCQ.run("--sweep", "--move-old-partials", extra_env=PCX)
_kept = os.path.isfile(_op1) and os.path.isfile(_op2)
os.remove(os.path.join(qa, "_verify", "ship.lock"))
r = PCQ.run("--sweep", "--move-old-partials", extra_env=PCX)
_od = os.path.join(qa, "_Quarantine", "old-partials", *_day1.rstrip("/").split("/"))
check("PC --move-old-partials waits while a 1.6 ship may be running, and otherwise moves them "
      "into _Quarantine/old-partials, logged; nothing is deleted",
      _kept and not os.path.exists(_op1) and not os.path.exists(_op2)
      and sorted(os.listdir(_od)) == ["20260910-224402.fit.BAD", "20260910-224402.fit.mac.partial"]
      and (pc_json(qa, "status.json").get("oldPartials") or {}).get("movedThisRun") == 2
      and sum(1 for x in pc_rows(qa, "quarantine.jsonl") if "1.6" in str(x.get("why"))) == 2,
      r.stdout[-300:])
# a job lock that a stopped job left behind, its process number since reused
# (here: this test's own, which is alive) only blocks while it is renewed
_jl = os.path.join(PCQ.state, "sweep.lock")
with open(_jl, "w", encoding="utf-8") as f:
    json.dump({"pid": os.getpid(), "since": pc_utc(20)}, f)
r_fresh = PCQ.run("--sweep", extra_env=PCX)
teh.backdate(_jl, 20 * 60)
r_old = PCQ.run("--sweep", extra_env=PCX)
check("PC a running job's lock blocks a second sweep, but one not renewed for ten minutes is a "
      "leftover, even when its process number now belongs to a live program",
      "already running" in r_fresh.stdout and "Sweep:" not in r_fresh.stdout
      and "Sweep:" in r_old.stdout and not os.path.exists(_jl),
      r_fresh.stdout[-200:] + r_old.stdout[-200:])
_pcb = d7_tree(os.path.join(qa, "_verify", "pc"))
r = PCQ.run("--sweep", extra_env=dict(PCX, ASTRO_MACHINE_ID="Chill Blast"))
check("PC with a short name that breaks the rule the sweep does nothing and says what to change",
      r.returncode == 2 and "ASTRO_MACHINE_ID" in r.stderr
      and d7_tree(os.path.join(qa, "_verify", "pc")) == _pcb, r.stderr[-300:])

# the inventory (spec 7.1)
pc_file(pa, "_Index/sweep/sweep.ps1", b"x")
pc_file(pa, "_rights-check/tree/canary.fit", b"c")
pc_file(pa, "_Quarantine/ship-incomplete/S30P/q.fit", b"q")
_ret = "_to_delete/S30P/Gone (G 1)/G 1_sub Day 3/20260801-220000.fit"
pc_file(pa, _ret, b"retired")
_dark = "ZWO Askar Scopes/T (T 1)/T (T 1) Day 1/calibration/darks/Dark_300.0s_Bin1_20260720-090000_0001.fit"
teh.backdate(pc_file(pa, _dark, b"dark frame"), 2 * 86400)
_stack = "S30P/Dumbbell Nebula (M 27)/Stacked_30_M 27_10.0s_IRCUT_20260910-230000.fit"
pc_file(pa, _stack, b"stack")
_jpg = "S30P/Dumbbell Nebula (M 27)/preview.jpg"
teh.backdate(pc_file(pa, _jpg, b"jpg"), 86400)
if os.name != "nt":
    os.symlink(PCS.state, os.path.join(pa, "S30P", "link-out"))
r = PCS.run("--inventory", "--root", pa, extra_env=PCX)
_ist = pc_json(pa, "inventory-E.status.json")
_gen = os.path.join(pa, "_verify", "pc", str(_ist.get("file")))
_irows = d7_rows(_gen)
_by = {x["relpath"]: x for x in _irows}
check("PC --inventory of the archive writes a new generation in _verify/pc, then the status file "
      "naming it, with its row count and its sha256",
      r.returncode == 0 and _ist.get("schema") == "inventory-status/1"
      and _ist.get("file") == f"inventory-E-{_ist.get('generation')}.jsonl"
      and _ist.get("rows") == len(_irows) > 0 and _ist.get("sha256OfJsonl") == d7_sha(_gen)
      and _ist.get("shipInProgress") is False, str(_ist))
check("PC ...it lists the frames and leaves out _verify, _Index, _Quarantine, the rights check "
      "and links",
      _old_dir.replace("\\", "/") + "old.fit" in _by
      and not any(k.split("/")[0] in ("_verify", "_Index", "_Quarantine", "_rights-check") for k in _by)
      and not any("link-out" in k for k in _by), str(sorted(_by))[:400])
_m27 = [x for x in _irows if x.get("target") == "Dumbbell Nebula (M 27)" and x.get("kind") == "light"]
check("PC ...each row says what its path says: camera and target folders, Day, night (from the "
      "name, noon to noon) and kind; _to_delete rows are marked retired",
      len(_m27) == 4 and all(x["camera"] == "S30P" and x["schema"] == "inventory-row/1"
                             and (x["day"], x["night"]) in ((1, "2026-09-10"), (2, "2026-09-11"))
                             and x["nightSource"] == "filename" for x in _m27)
      and (_by.get(_dark) or {}).get("kind") == "dark" and (_by.get(_stack) or {}).get("kind") == "stack"
      and (_by.get(_jpg) or {}).get("kind") == "other"
      and (_by.get(_ret) or {}).get("retired") is True and (_by.get(_ret) or {}).get("camera") == "S30P"
      and (_by.get(_ret) or {}).get("target") == "Gone (G 1)"
      and (_by.get(_ret) or {}).get("day") == 3, str(_m27)[:300] + str(_by.get(_ret)))
check("PC ...and no row has a hash yet: those come only from the PC's own hash cache",
      all(x.get("sha256") is None and x.get("read") is None for x in _irows), "")
r = PCS.run("--hash", "--root", pa, extra_env=PCX)
_cache = d7_rows(os.path.join(PCS.state, "hash-cache.jsonl"))
_seed = [x for x in _cache if x.get("source") == "verified.jsonl"]
_mine = [x for x in _cache if not x.get("source")]
_order = [x["relpath"] for x in _mine]
# Windows re-reads, unbuffered, only the seeded rows the old sweep read buffered
# (done.fit, from the 1.6 verified.jsonl); the PC's own sweep rows were read
# unbuffered already and are not read again. 6 files are new to the cache.
_n_own = 6 + (sum(1 for x in _seed if x.get("read") != "unbuffered") if os.name == "nt" else 0)
check("PC --hash starts the PC's cache from verified.jsonl (sizes that still match), then hashes "
      "the rest of the archive itself, newest first",
      r.returncode == 0 and len(_seed) == 7 and len(_mine) == _n_own
      and all(x["root"] == "E" and x["hashedBy"] == "chillblast" and x["read"] == _READ
              and x["sha256"] == d7_sha(d7_at(pa, x["relpath"])) for x in _mine)
      and _jpg in _order and _dark in _order and _order.index(_jpg) < _order.index(_dark)
      and f"Hashed {_n_own} file(s)" in r.stdout, r.stdout[-300:] + str(_order))
r = PCS.run("--inventory", "--root", pa, extra_env=PCX)
_irows = d7_rows(os.path.join(pa, "_verify", "pc", pc_json(pa, "inventory-E.status.json").get("file", "?")))
check("PC ...so the next inventory carries every file's hash, who made it and how it was read",
      _irows and all(x.get("sha256") == d7_sha(d7_at(pa, x["relpath"])) and x.get("hashedBy")
                     for x in _irows), str([x for x in _irows if not x.get("sha256")])[:300])
with open(d7_at(pa, _old_dir + "old.fit"), "ab") as f:
    f.write(b" and more")
PCS.run("--hash", "--root", pa, "--max-minutes", "0", extra_env=PCX)
r = PCS.run("--hash", "--root", pa, "--max-minutes", "0", extra_env=PCX)
_chg = [x for x in pc_rows(pa, "problems.jsonl") if x.get("problem") == "changed since it was hashed"]
check("PC a hashed file whose size or time changes is a problem (P7), written once; "
      "--max-minutes 0 hashes nothing and says what is left",
      len(_chg) == 1 and _chg[0]["relpath"].endswith("old.fit") and "Hashed 0 file(s)" in r.stdout
      and "1 left for next time" in r.stdout, r.stdout[-300:] + str(_chg))
_victim = d7_at(pa, _old_dir + "done.fit")
_vst = os.stat(_victim)
with open(_victim, "r+b") as f:
    f.write(b"DONE")                                 # same size, other bytes
os.utime(_victim, ns=(_vst.st_atime_ns, _vst.st_mtime_ns))
_last = [x for x in d7_rows(os.path.join(PCS.state, "hash-cache.jsonl"))
         if x["relpath"].endswith("done.fit")][-1]
pc_put_rows(os.path.join(PCS.state, "hash-cache.jsonl"),
            [dict(_last, checkedAt="2000-01-01T00:00:00+00:00")])      # checked longest ago
r = PCS.run("--hash", "--root", pa, "--rolling", extra_env=PCX)
_rot = [x for x in pc_rows(pa, "problems.jsonl")
        if x.get("problem") == "content changed since it was hashed"]
check("PC --rolling re-reads the 1/30th checked longest ago; a frame whose bytes changed under "
      "the same size and time is a problem (P7, bit rot)",
      len(_rot) == 1 and _rot[0]["relpath"].endswith("done.fit")
      and _rot[0].get("found") == d7_sha(_victim), r.stdout[-300:] + str(_rot))
_nfd = "S30P/Cafe\u0301 (C 1)/C 1_sub Day 1/20260801-210000.fit"       # é stored as e + accent
pc_file(pa, _nfd, b"accent")
r = PCS.run("--hash", "--root", pa, extra_env=PCX)
_crow = [x for x in d7_rows(os.path.join(PCS.state, "hash-cache.jsonl"))
         if x["relpath"] == "S30P/Caf\u00e9 (C 1)/C 1_sub Day 1/20260801-210000.fit"]
check("PC a name stored decomposed (é as e + accent) is read as it is on the disk, and listed "
      "in its composed (NFC) spelling",
      bool(_crow) and _crow[-1]["sha256"] == pc_sha(b"accent") and "couldn't be read" not in r.stdout,
      r.stdout[-300:])
_g_old = os.path.join(pa, "_verify", "pc", "inventory-E-20200101T000000Z.jsonl")
open(_g_old, "w").close()
_g_prev = pc_json(pa, "inventory-E.status.json").get("file")
r = PCS.run("--inventory", "--root", pa, extra_env=PCX)
_gens = sorted(os.path.basename(p) for p in _glob.glob(os.path.join(pa, "_verify", "pc", "inventory-E-*.jsonl")))
check("PC each inventory is a new generation; the one before stays for a day, older ones go",
      not os.path.exists(_g_old) and len(_gens) == 2 and _g_prev in _gens
      and pc_json(pa, "inventory-E.status.json").get("file") == _gens[-1], str(_gens))
with open(os.path.join(pa, "_verify", "lock", "ship.lock"), "w", encoding="utf-8") as f:
    json.dump({"schema": "ship-lock/1", "machineId": "mac", "pid": 1, "op": "ship",
               "startedAt": pc_utc(1), "renewedAt": pc_utc(0)}, f)
r = PCS.run("--inventory", "--root", pa, extra_env=PCX)
os.remove(os.path.join(pa, "_verify", "lock", "ship.lock"))
check("PC an inventory taken while a ship runs says so (shipInProgress), so newer files count as "
      "not yet listed",
      pc_json(pa, "inventory-E.status.json").get("shipInProgress") is True
      and "a ship was running" in r.stdout, r.stdout[-300:])
if os.name != "nt":
    _bad1 = pc_file(pa, "S30P/Odd/trailing.fit ", b"x")
    _bad2 = pc_file(pa, "S30P/Odd/NUL.fit", b"y")
    PCS.run("--inventory", "--root", pa, extra_env=PCX)
    r = PCS.run("--inventory", "--root", pa, extra_env=PCX)
    _uns = [x for x in pc_rows(pa, "problems.jsonl") if str(x.get("problem")).startswith("unsafe name")]
    _irows = d7_rows(os.path.join(pa, "_verify", "pc", pc_json(pa, "inventory-E.status.json").get("file", "?")))
    check("PC a file whose name breaks the spec's path rules (a trailing space, NUL.fit) is left out "
          "of the inventory and counted, and is one problem row, never opened",
          pc_json(pa, "inventory-E.status.json").get("skippedRows") == 2 and len(_uns) == 2
          and not any("/Odd/" in x["relpath"] for x in _irows), str(_uns)[:300])
    os.remove(_bad1); os.remove(_bad2)
else:
    skip("PC unsafe names in the archive (Windows can't make them)")
_wb_before = d7_tree(pa)
r1 = PCS.run("--inventory", "--root", PCS.sdest30)
r2 = PCS.run("--hash", "--root", PCS.sdest30)
_local = _glob.glob(os.path.join(PCS.state, "inventory-*.jsonl"))
_lrows = d7_rows(_local[0]) if len(_local) == 1 else []
check("PC on the Mac, --inventory and --hash of its own frame folders write only into its state "
      "folder (inventory-<short name>.jsonl, the hash cache), never on the archive",
      r1.returncode == 0 and r2.returncode == 0 and len(_local) == 1 and len(_lrows) == 4
      and any(x.get("root") == "workbench" for x in d7_rows(os.path.join(PCS.state, "hash-cache.jsonl")))
      and os.path.isfile(_local[0].replace(".jsonl", ".status.json")) and d7_tree(pa) == _wb_before,
      r1.stdout[-200:] + r2.stdout[-200:] + str(_local))

# path rules (spec 12) and the PC's reads
_cases = ["S30P/M 27/Day 1/a.fit", "S30P\\M 27\\a.fit", "/abs/a.fit", "C:/x.fit", "//server/share/a.fit",
          "S30P/../a.fit", "S30P/a\u0001.fit", "S30P/a:b.fit", "S30P/a.fit.", "S30P/a.fit ",
          "x/" + "a" * 300, "S30P/NUL.txt", "S30P/con", "S30P/CONIN$", "S30P/COM\u00b9.fit",
          "S30P/lpt3.fit", "Cafe\u0301/a.fit", "", "S30P//a.fit"]
_got = d7_probe(PCS.env, "print(json.dumps([m.safe_relpath(x) for x in " + json.dumps(_cases) + "]))")
check("PC paths read from any file follow spec 12: '/' and NFC; absolute, drive, UNC, '..', "
      "control characters, ':', a trailing dot or space, over 260, reserved names (NUL.txt, "
      "CONIN$, COM¹, LPT3) are refused",
      _got == ["S30P/M 27/Day 1/a.fit", "S30P/M 27/a.fit"] + [None] * 14 + ["Caf\u00e9/a.fit", None, None],
      str(_got))
_blob = os.urandom(3 * 1024 * 1024 + 123)
_hp = pc_file(PCS.root, "blob.fit", _blob)
_got = d7_probe(PCS.env, f"print(json.dumps(m.hash_file_unbuffered({_hp!r})))")
check("PC the PC's own reads bypass Windows' cache (FILE_FLAG_NO_BUFFERING, P1) and agree with an "
      "ordinary sha256, odd sizes too; elsewhere they say 'buffered'",
      _got == [pc_sha(_blob), len(_blob), _READ], str(_got))

# requests, answers and the heartbeat (spec 10)
_rdir = os.path.join(pa, "_verify", "mac", "requests")
r = PCS.run("--request", "sweep", extra_env=ND_S)
_rq = sorted(os.listdir(_rdir)) if os.path.isdir(_rdir) else []
_body = {}
if len(_rq) == 1:
    with open(os.path.join(_rdir, _rq[0]), encoding="utf-8") as f:
        _body = json.load(f)
check("PC --request on the Mac files <kind>-<UTC time>-<short name>-<8 hex>.json in "
      "_verify/mac/requests (spec 10.2)",
      r.returncode == 0 and len(_rq) == 1
      and re.fullmatch(r"sweep-\d{8}T\d{6}Z-[a-z0-9-]+-[0-9a-f]{8}\.json", _rq[0] if _rq else "")
      and _body.get("schema") == "request/1" and _body.get("kind") == "sweep"
      and _body.get("id") == (_rq[0][:-5] if _rq else None) and d7_bad(PCS.root) == [],
      r.stdout[-300:] + str(_rq))
r = PCS.run("--request", "sweep", extra_env=ND_S)
check("PC ...asked again while that one waits, it is reused, not repeated",
      sorted(os.listdir(_rdir)) == _rq and "already waiting" in r.stdout, r.stdout[-200:])
r = PCS.run("--pc-tick", extra_env=PCX)
_resp = pc_json(pa, "responses", _rq[0] if _rq else "?")
check("PC --pc-tick runs the sweep the Mac asked for and answers it (started, then done, with "
      "the result); the PC never moves or deletes the request",
      _resp.get("status") == "done" and _resp.get("kind") == "sweep" and _resp.get("startedAt")
      and _resp.get("finishedAt") and (_resp.get("result") or {}).get("ok") is True
      and os.path.isfile(os.path.join(_rdir, _rq[0] if _rq else "?")), str(_resp))
_t0 = d7_tree(pa)
r = PCS.run("--pc-tick", extra_env=PCX)
_t1 = d7_tree(pa)
_hb = pc_json(pa, "pc-heartbeat.json")
_hbt = _dt.fromisoformat(_hb.get("generatedAt", "2000-01-01T00:00:00+00:00"))
check("PC with nothing to do a tick writes only the heartbeat: who, when, and that nothing runs",
      sorted(k for k in set(_t0) | set(_t1) if _t0.get(k) != _t1.get(k)) == ["_verify/pc/pc-heartbeat.json"]
      and _hb.get("schema") == "pc-heartbeat/1" and _hb.get("job") == "idle"
      and _hb.get("sweepRunning") is False and _hb.get("inventoryRunning") is False
      and _hb.get("machineId") == "chillblast" and _hb.get("machineLabel") == "Chillblast"
      and abs((_dt.now(_tz.utc) - _hbt).total_seconds()) < 120, str(_hb))
_now = _dt.now(_tz.utc).strftime("%Y%m%dT%H%M%SZ")
_bad = {"expired": ("sweep-20200101T000000Z-macbook-0123abcd.json", "{}"),
        "big": (f"inventory-{_now}-macbook-11111111.json", json.dumps({"pad": "x" * 5000})),
        "notjson": (f"sweep-{_now}-macbook-22222222.json", "nope"),
        "later": (f"hash-{_now}-macbook-33333333.json", "{}"),
        "badname": ("sweep-now.json", "{}"),
        "unknown": (f"delete-{_now}-macbook-44444444.json", "{}")}
for _n, (_fn, _txt) in _bad.items():
    with open(os.path.join(_rdir, _fn), "w", encoding="utf-8") as f:
        f.write(_txt)
r = PCS.run("--pc-tick", extra_env=PCX)
_answers = {k: pc_json(pa, "responses", fn).get("status") for k, (fn, _t) in _bad.items()}
check("PC requests are checked before anything runs: over a day old is expired; too big, not "
      "JSON, or a kind for a later version is rejected; a name that isn't a request gets no answer",
      _answers == {"expired": "expired", "big": "rejected", "notjson": "rejected",
                   "later": "rejected", "badname": None, "unknown": None}, str(_answers))
r = PCS.run("--request", "inventory", extra_env=ND_S)
_left = sorted(os.listdir(_rdir))
_inv = [x for x in _left if x.startswith("inventory-") and "-macbook-" not in x]
check("PC the Mac's next --request tidies away its own requests the PC has finished with, and "
      "leaves other computers' alone",
      (_rq[0] if _rq else "?") not in _left and _bad["expired"][0] in _left and len(_inv) == 1,
      str(_left))
r = PCS.run("--pc-tick", extra_env=PCX)
_resp = pc_json(pa, "responses", _inv[0] if _inv else "?")
check("PC ...and an inventory request gets a new generation and is answered done",
      _resp.get("status") == "done" and ((_resp.get("result") or {}).get("rows") or 0) > 0,
      str(_resp))
r = PCS.run("--pc-nightly", extra_env=PCX)
check("PC --pc-nightly runs the sweep, the inventory and the hash (and the inventory again when "
      "it hashed anything), and leaves the heartbeat idle",
      r.returncode == 0 and "Sweep:" in r.stdout and r.stdout.count("Inventory:") >= 1
      and "Hashed" in r.stdout and pc_json(pa, "pc-heartbeat.json").get("job") == "idle",
      r.stdout[-400:])

# the share's rights, tried from the Mac on the PC's test folder
CR = teh.Env("CR", asiair=False, seestar=True)
r0 = CR.run("--check-share-rights")
_rc = os.path.join(CR.archive, "_rights-check")
pc_file(_rc, "tree/canary.fit", b"PC canary")
pc_file(_rc, "_verify/canary.jsonl", b"{}\n")
pc_file(_rc, "_verify/pc/canary.json", b"{}\n")
r1 = CR.run("--check-share-rights", extra_env=teh.no_delete_env(CR.root, _rc))
r2 = CR.run("--check-share-rights")
check("PC --check-share-rights with no test folder says to run the PC's script first",
      r0.returncode == 1 and "set-archive-rights.ps1 -Scratch" in r0.stderr, r0.stderr[-200:])
check("PC ...under D7's rights every answer is right (create and write, never delete or rename; "
      "in _verify only mac and lock) and it says so",
      r1.returncode == 0 and "FAIL" not in r1.stdout and r1.stdout.count("PASS") == 24
      and "what D7 needs" in r1.stdout, r1.stdout[-600:] + r1.stderr[-200:])
check("PC ...with the old rights it names each wrong answer and says not to apply them; it never "
      "touches anything outside the test folder",
      r2.returncode == 1 and r2.stdout.count("FAIL") == 11 and "Don't apply" in r2.stderr
      and os.listdir(CR.archive) == ["_rights-check"], r2.stdout[-400:] + str(os.listdir(CR.archive)))

print("\n── Chain F2: --set-filter ledger correction ─────────────────")
F2 = teh.Env("F2")
F2.add_light("Plan", "NGC 7822", "0001", dt="20260623-235000", filt=None)
F2.add_light("Plan", "NGC 7822", "0002", dt="20260624-231500", filt=None)
F2.add_light("Plan", "M 81", "0001", dt="20260623-221000")
r = F2.run("--baseline")
led = F2.ledger()
check("F2 no-token lights recorded as no filter",
      all(e["filter"] == "" for e in led["files"].values() if e["target"] == "NGC 7822"))
r = F2.run("--set-filter", "NGC 7822", "LeNhance", "--night", "2026-06-23")
led = F2.ledger()
by_night = {e["night"]: e["filter"] for e in led["files"].values()
            if e["target"] == "NGC 7822"}
check("F2 night-limited correction",
      by_night.get("2026-06-23") == "LeNhance" and by_night.get("2026-06-24") == "",
      str(by_night) + r.stdout[-200:])
r = F2.run("--set-filter", "NGC 7822", "LeNhance")
led = F2.ledger()
check("F2 full-target correction",
      all(e["filter"] == "LeNhance" for e in led["files"].values()
          if e["target"] == "NGC 7822"))
check("F2 other targets untouched",
      all(e["filter"] == "LUltimate" for e in led["files"].values()
          if e["target"] == "M 81"))
r = F2.run("--set-filter", "NGC 7822", "none")
led = F2.ledger()
check("F2 'none' clears the filter",
      all(e["filter"] == "" for e in led["files"].values()
          if e["target"] == "NGC 7822"))
hist = open(os.path.join(F2.state, "history.jsonl")).read()
check("F2 history logs corrections", hist.count("filter-corrected") >= 3)

# ═══════════════ CHAIN I1: test mode (1.5.2) ══════════════════════════════════
print("\n── Chain I1: test mode — nothing outside the test root, no OS side effects (1.5.2) ──")
# 25 Sep 2026: the 1.5.1 suites, run on the real Mac, shipped fake frames into
# the real archive, moved a real iCloud folder and popped real dialogs. Every
# check here but the last fails on 1.5.1. "Outside" is a sibling temp folder.
HERE = os.path.dirname(SCRIPT)

def irun(env, *args, script=SCRIPT, stdin=""):
    return subprocess.run([sys.executable, script, *args], env=env, input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)

def probe(env, code, before=""):
    """Load the engine in a child (as m), run `code`; the JSON it printed last."""
    head = ("import importlib.util, json, os, sys\n"
            "s = importlib.util.spec_from_file_location('eng', sys.argv[1])\n"
            "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n")
    # stdin: an empty pipe, never a tty (Windows' NUL claims to be one)
    r = subprocess.run([sys.executable, "-c", before + head + code, SCRIPT], env=env,
                       input="", capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (r.stdout + r.stderr)[-300:]}

def inside(path, root):
    p, r = (os.path.normcase(os.path.realpath(x)) for x in (path, root))
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)

def mentions(call, path):
    """Does a recorded OS call name `path` (or something inside it)?"""
    return any(isinstance(v, str) and inside(v, path)
               for k, v in call.items() if k not in ("kind", "at"))

# every configured path outside the root stops the engine before it does anything
I1 = teh.Env("I1", asiair=False, seestar=False)
outside = tempfile.mkdtemp(prefix="v2test-I1-outside-")
for var in ("ASIAIR_CONFIG", "ASIAIR_VOLUME", "ASIAIR_DEST", "ASIAIR_CAL_LIBRARY",
            "ASIAIR_STATE", "ASIAIR_MIRROR", "ASTRO_ARCHIVE_MOUNT", "SEESTAR_VOLUME",
            "SEESTAR_DEST_S30", "SEESTAR_DEST_S50", "SEESTAR_DEST_S30_ORIG",
            "SEESTAR_DEST_S50PRO", "ASIAIR_EQUIPMENT", "ASIAIR_RECEIPTS",
            "ASIAIR_LEGACY_NAMES", "ASTRO_DRIVE_ROOTS", "ASTRO_WATCH_LOG", "ASTRO_WATCH_STATE",
            "ASTRO_SHIP_LOG", "ASTRO_PHONE_DIR"):
    r = I1.run("--version", extra_env={var: os.path.join(outside, var)})
    out = r.stdout + r.stderr
    check(f"I1 {var} outside the test root is refused at start (exit 3), nothing written there",
          r.returncode == 3 and "TEST MODE:" in out and var in out and not os.listdir(outside),
          f"rc={r.returncode} {out[-300:]}")
# a config.json outside stops the run; the same file inside is honoured
cfg_out = os.path.join(tempfile.mkdtemp(prefix="v2test-I1-config-"), "config.json")
cfg_in = os.path.join(I1.root, "config.json")
named = os.path.join(outside, "archive-named-by-config")
for p in (cfg_out, cfg_in):
    with open(p, "w") as f:
        json.dump({"ASTRO_ARCHIVE_MOUNT": named}, f)
r = irun(teh.make_env(I1.root, ASIAIR_CONFIG=cfg_out, ASTRO_ARCHIVE_MOUNT=None), "--version")
out = r.stdout + r.stderr
check("I1 an outside config.json stops the run, exit 3",
      r.returncode == 3 and "ASIAIR_CONFIG" in out and "ASTRO_ARCHIVE_MOUNT" not in out
      and named not in out, f"rc={r.returncode} {out[-300:]}")
r = irun(teh.make_env(I1.root, ASIAIR_CONFIG=cfg_in, ASTRO_ARCHIVE_MOUNT=None), "--version")
out = r.stdout + r.stderr
check("I1 ...the same file inside the root IS read, and the outside archive it names refused",
      r.returncode == 3 and "ASTRO_ARCHIVE_MOUNT" in out, f"rc={r.returncode} {out[-300:]}")
# a path typed on the command line is judged too
r = I1.run("--export-settings", os.path.join(outside, "settings.json"))
check("I1 --export-settings to a file outside the test root stops (exit 3), nothing written",
      r.returncode == 3 and "TEST MODE:" in r.stdout + r.stderr and not os.listdir(outside),
      f"rc={r.returncode} " + (r.stdout + r.stderr)[-300:])
# make_env takes only the allowlisted keys from the runner's own environment
saved = dict(os.environ)
try:
    os.environ.update(ASTRO_LEAK_SENTINEL="1", HOME="/nonexistent-real")
    leak = teh.make_env(I1.root)
finally:
    os.environ.clear()
    os.environ.update(saved)
check("I1 make_env passes on no stray parent key (ASTRO_LEAK_SENTINEL) and never the real HOME",
      "ASTRO_LEAK_SENTINEL" not in leak and leak.get("HOME") == os.path.join(I1.root, "home"),
      str({k: leak.get(k) for k in ("ASTRO_LEAK_SENTINEL", "HOME")}))

# with no path set at all and HOME elsewhere, every default lands in the root
I1d = teh.Env("I1d", asiair=False, seestar=False)
away = tempfile.mkdtemp(prefix="v2test-I1-home-")
got = probe(teh.make_env(I1d.root, HOME=away, USERPROFILE=away,
                         LOCALAPPDATA=os.path.join(away, "AppData", "Local"),
                         APPDATA=os.path.join(away, "AppData", "Roaming"),
                         **{v: None for v in (
                             "ASIAIR_VOLUME", "ASIAIR_DEST", "ASIAIR_CAL_LIBRARY", "ASIAIR_STATE",
                             "ASIAIR_MIRROR", "ASIAIR_EQUIPMENT", "ASIAIR_RECEIPTS",
                             "ASIAIR_LEGACY_NAMES", "ASIAIR_CONFIG", "SEESTAR_VOLUME",
                             "SEESTAR_DEST_S30", "SEESTAR_DEST_S50", "SEESTAR_DEST_S30_ORIG",
                             "SEESTAR_DEST_S50PRO", "ASTRO_ARCHIVE_MOUNT", "ASTRO_DRIVE_ROOTS")}),
            "names = ('_CONFIG_PATH', 'ASIAIR_VOLUME', 'DEST_DIR', 'LIBRARY_DIR', 'STATE_DIR',\n"
            "         'MIRROR_DIR', 'ARCHIVE_MOUNT', 'SEESTAR_DEST_S30', 'SEESTAR_DEST_S50',\n"
            "         'SEESTAR_DEST_S30_ORIG', 'SEESTAR_DEST_S50PRO', 'EQUIPMENT_JSON',\n"
            "         'RECEIPT_BASE', 'LEGACY_CUSTOM_NAMES')\n"
            "print(json.dumps({'paths': {n: getattr(m, n) for n in names},\n"
            "                  'seestar': m.SEESTAR_VOLUMES, 'drives': m._drive_roots(),\n"
            "                  'home': os.path.expanduser('~')}))\n")
paths = got.get("paths") or {}
bad = {k: v for k, v in paths.items() if not inside(v, I1d.root)}
check("I1 with no path set, every engine default lands inside the test root (no /Volumes, E:\\, real home)",
      bool(paths) and not bad, str(bad or got)[:300])
check("I1 ...no default Seestar volumes and no drive letters to look at",
      got.get("seestar") == [] and got.get("drives") == [], str(got)[:300])
check("I1 ...and a HOME outside the root is swapped for a fake one inside it",
      inside(got.get("home") or away, I1d.root) and not os.listdir(away), str(got)[:300])

# the one-time legacy migration (the pre-July-2026 state and iCloud folders)
def legacy_folders(home):
    """The two pre-unification folders under `home`, each holding a ledger."""
    out = []
    for parts in (("Library", "Application Support", "ASIAir Import"),
                  ("Library", "Mobile Documents", "com~apple~CloudDocs", "Astro Tools",
                   "ASIAir Import")):
        d = os.path.join(home, *parts)
        os.makedirs(d)
        with open(os.path.join(d, "ledger.json"), "w") as f:
            json.dump({"version": 1, "files": {}, "calibration": {}}, f)
        out.append(d)
    return out

def stayed(d):
    return os.path.isfile(os.path.join(d, "ledger.json")) \
        and not os.path.exists(os.path.join(d, "MOVED.txt"))

I1m = teh.Env("I1mig", asiair=False, seestar=False)
old_state, old_mirror = legacy_folders(os.path.join(I1m.root, "home"))
# state at its default (in the fake home), so only test mode can stop that move
r = irun(teh.make_env(I1m.root, ASIAIR_STATE=None), "--version")
check("I1 under a test the legacy migration never runs (both old folders stay put)",
      r.returncode == 0 and stayed(old_state) and stayed(old_mirror), (r.stdout + r.stderr)[-300:])
# a REAL run (no test root) with HOME, config, state and mirror all in a temp folder
mig = tempfile.mkdtemp(prefix="v2test-I1-migrate-")
old_state, old_mirror = legacy_folders(os.path.join(mig, "home"))
r = irun(teh.make_env(mig, ASTRO_TEST_ROOT=None), "--version")
check("I1 a real run never migrates into a redirected state or mirror folder",
      r.returncode == 0 and stayed(old_state) and stayed(old_mirror), (r.stdout + r.stderr)[-300:])
mig = tempfile.mkdtemp(prefix="v2test-I1-migrate-")
old_state, old_mirror = legacy_folders(os.path.join(mig, "home"))
r = irun(teh.make_env(mig, ASTRO_TEST_ROOT=None, ASIAIR_MIRROR=None), "--version")
new_mirror = os.path.join(mig, "home", "Documents", "Astro", "Import Status")
check("I1 ...but still migrates into the DEFAULT mirror folder (breadcrumb left), pair by pair",
      os.path.isfile(os.path.join(new_mirror, "ledger.json"))
      and os.path.isfile(os.path.join(old_mirror, "MOVED.txt")) and stayed(old_state),
      (r.stdout + r.stderr)[-300:])
# ...and into a mirror chosen in config.json (Brett's own set-up: the iCloud
# mirror). A user's setting is not a redirect; only the environment is.
mig = tempfile.mkdtemp(prefix="v2test-I1-migrate-")
old_state, old_mirror = legacy_folders(os.path.join(mig, "home"))
cfg_mirror = os.path.join(mig, "home", "iCloud", "Astro Import")
cfg_path = os.path.join(mig, "config.json")
with open(cfg_path, "w") as f:
    json.dump({"ASIAIR_MIRROR": cfg_mirror}, f)
r = irun(teh.make_env(mig, ASTRO_TEST_ROOT=None, ASIAIR_MIRROR=None,
                      ASIAIR_CONFIG=cfg_path), "--version")
check("I1 ...and into a mirror set in config.json (a user's choice, not a redirect)",
      os.path.isfile(os.path.join(cfg_mirror, "ledger.json"))
      and os.path.isfile(os.path.join(old_mirror, "MOVED.txt")) and stayed(old_state),
      (r.stdout + r.stderr)[-300:])

# an ASIAir import: notification, Finder label and the name dialog are recorded,
# never shown. The fake OS commands first on PATH prove nothing ran.
I1i = teh.Env("I1imp")
I1i.add_light("Plan", "M 81", "0001", dt="20260720-221000")
I1i.add_light("Plan", "MYSTERY 7", "0001", dt="20260720-223000")
e = dict(I1i.env)
e["PATH"] = teh.fake_os_commands(I1i.root) + os.pathsep + e["PATH"]
r = irun(e, stdin="n\n")
calls = teh.os_calls(I1i.root)
check("I1 an import's notification and Finder label are recorded, not shown",
      any(c["kind"] == "notify" for c in calls)
      and any(c["kind"] == "tag" and mentions(c, I1i.cam) for c in calls),
      json.dumps(calls)[:300] + r.stdout[-300:])
check("I1 an unknown target's name dialog is recorded; the import goes on under the folder name",
      any(c["kind"] == "dialog" and "MYSTERY 7" in c.values() for c in calls)
      and count_fits(day_dir(I1i, "MYSTERY 7", 1)) == 1, json.dumps(calls)[:300] + r.stdout[-300:])
if os.name == "nt":
    skip("I1 no fake OS command ran (Windows runs no shell scripts; "
          "the records above are the proof)")
else:
    check("I1 ...and no OS command ran (the fake ones first on PATH stayed silent)",
          not teh.executed(I1i.root), teh.executed(I1i.root)[-300:])

# the S11 case: a piped 'y' meant for a SAFE card that never came lands on the
# eject offer. Recorded; the temp card is never ejected.
I1e = teh.Env("I1ej", asiair=False, seestar=True)
s20_seed_ledger(I1e)                                   # no baseline offer to answer first
I1e.add_seestar_sub("M 42", "20260905-210000", creator="Seestar S50 Pro")
with open(os.path.join(I1e.myworks, "M 42_sub", "focus-notes.txt"), "w") as f:
    f.write("HFD 2.1")                                 # unproven: no SAFE card
e = dict(I1e.env, ASTRO_STDIN_PROMPTS="1")
e["PATH"] = teh.fake_os_commands(I1e.root) + os.pathsep + e["PATH"]
r = irun(e, "--no-ship", stdin="y\n")
ej = teh.os_calls(I1e.root, "eject")
check("I1 a stray 'y' on the eject offer is recorded and nothing is ejected (the S11 case)",
      any(mentions(c, I1e.svol) for c in ej) and not teh.executed(I1e.root),
      json.dumps(ej) + r.stdout[-300:])

# every OS gate called directly (most are out of the suites' reach otherwise)
I1g = teh.Env("I1gate", asiair=False, seestar=False)
e = dict(I1g.env)
e["PATH"] = teh.fake_os_commands(I1g.root) + os.pathsep + e["PATH"]
GATE_PROBE = """
import ctypes, types
root = m.TEST_ROOT
err = {}
for kind, call in (
        ('notify', lambda: m.notify('hi')),
        ('eject', lambda: m.eject_volume(os.path.join(root, 'Seestar'))),
        ('open', lambda: m.open_path(os.path.join(root, 'dashboard.html'))),
        ('mount', lambda: m._try_mount_archive(os.path.join(root, 'archive-mount'),
                                               'smb://example.invalid/x', wait=0)),
        ('powershell', lambda: m._powershell('Write-Output hi')),
        ('choose', lambda: m._choose_from_list(['a'], 'p', 't')),
        ('dialog', lambda: m.ask_target_name('X')),
        ('tag', lambda: m.tag_purple(root))):
    try:
        call()
    except Exception as x:
        err[kind] = repr(x)
within = [m._within(root, root), m._within(os.path.join(root, 'a'), root),
          m._within(root + '-other', root), m._within(os.path.dirname(root), root)]
# Windows forced, no ASTRO_DRIVE_ROOTS: a stand-in ctypes that reports a
# removable E: shows whether the real drive letters would be looked at
os.environ.pop('ASTRO_DRIVE_ROOTS', None)
touched = []
class _K32:
    def __getattr__(self, n):
        touched.append(n)
        return lambda *a: {'GetLogicalDrives': 1 << 4, 'GetDriveTypeW': 2}.get(n, 0)
sys.modules['ctypes'] = types.SimpleNamespace(windll=types.SimpleNamespace(kernel32=_K32()),
                                              c_wchar_p=str)
was, m.IS_WINDOWS = m.IS_WINDOWS, True
try:
    drives = m._drive_roots()
finally:
    m.IS_WINDOWS = was
    sys.modules['ctypes'] = ctypes
# the real console fallbacks (test mode off, not a Mac): stdin is not a tty,
# so they return at once, asking and running nothing
tty = bool(sys.stdin and sys.stdin.isatty())
m.TEST_ROOT, m.IS_MAC = '', False
console = None if tty else [m._choose_from_list(['a', 'b'], 'p', 't'),
                            list(m.ask_target_name('X'))]
print(json.dumps({'err': err, 'within': within, 'drives': drives, 'ctypes': touched,
                  'tty': tty, 'console': console}))
"""
got = probe(e, GATE_PROBE)
calls = teh.os_calls(I1g.root)
for kind in ("notify", "eject", "open", "mount", "powershell", "choose", "dialog", "tag"):
    n = sum(c.get("kind") == kind for c in calls)
    check(f"I1 gate '{kind}' called directly: recorded exactly once, not performed",
          n == 1 and kind not in (got.get("err") or {}), f"{n} record(s) {json.dumps(got)[:300]}")
if os.name == "nt":
    skip("I1 ...none of them ran a fake OS command (Windows runs no shell scripts)")
else:
    check("I1 ...none of them ran an OS command (the fake ones stayed silent)",
          not teh.executed(I1g.root), teh.executed(I1g.root)[-300:])
check("I1 _within: the root and inside it yes; a same-named sibling and the parent no",
      got.get("within") == [True, True, False, False], str(got)[:300])
check("I1 _drive_roots under a test, Windows forced, no ASTRO_DRIVE_ROOTS: [] and ctypes untouched",
      got.get("drives") == [] and got.get("ctypes") == [], str(got)[:300])
check("I1 the console fallbacks with no tty: the chooser gives None, the name question (None, False)",
      got.get("tty") is False and got.get("console") == [None, [None, False]], str(got)[:300])

# Seestar discovery never lists /Volumes (SEESTAR_VOLUME missing or unset, no drive roots)
I1s = teh.Env("I1see", asiair=False, seestar=False)
wrap = ("import os\nseen = []\n"
        "for _n in ('listdir', 'scandir'):\n"
        "    def _w(p='.', _f=getattr(os, _n)):\n"
        "        seen.append(str(p)); return _f(p)\n"
        "    setattr(os, _n, _w)\n")
found = [probe(teh.make_env(I1s.root, SEESTAR_VOLUME=sv, ASTRO_DRIVE_ROOTS=None),
               "print(json.dumps({'vol': m.seestar_volume(), 'seen': seen}))", before=wrap)
         for sv in (os.path.join(I1s.root, "no-seestar-here"), None)]
check("I1 Seestar discovery under a test never lists /Volumes and finds no camera",
      all("seen" in x and x["vol"] is None
          and not any(p.replace("\\", "/").startswith("/Volumes") for p in x["seen"])
          for x in found), json.dumps(found)[:400])

# a ledger row pointing outside the root (camera- or ledger-made paths are not
# config, so the start guard can't see them): the operation stops before it
I1c = teh.Env("I1conf", asiair=False, seestar=True)
day1 = os.path.join(I1c.sdest30, "M 8 - Lagoon Nebula", "M 8_sub Day 1")
day3 = os.path.join(tempfile.mkdtemp(prefix="v2test-I1-outside-"), "M 8_sub Day 3")
os.makedirs(day1); os.makedirs(day3); os.makedirs(I1c.state)
teh.make_seestar_fits(os.path.join(day1, "20260817-205403.fit"), uniq="in-the-root")
stray = os.path.join(day3, "20260817-205843.fit")
teh.make_seestar_fits(stray, uniq="outside-the-root")
stray_bytes = open(stray, "rb").read()
with open(os.path.join(I1c.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": {
        f"MyWorks/M 8_sub/{os.path.basename(p)}": {
            "target": "M 8", "filename": os.path.basename(p), "dest": os.path.dirname(p),
            "dayNumber": n, "device": "seestar", "sourceType": "sub"}
        for p, n in ((os.path.join(day1, "20260817-205403.fit"), 1), (stray, 3))}}, f)
r = I1c.run("--merge-days", "M 8", "1", "3")
check("I1 --merge-days on a ledger row outside the test root stops (exit 3), that file untouched",
      r.returncode == 3 and "TEST MODE:" in r.stdout + r.stderr and os.path.isfile(stray)
      and open(stray, "rb").read() == stray_bytes and os.listdir(day1) == ["20260817-205403.fit"],
      f"rc={r.returncode} " + (r.stdout + r.stderr)[-300:])
r = I1c.run("--renumber-day", "M 8", "3", "2")
check("I1 --renumber-day on a ledger row outside the test root stops (exit 3), that folder untouched",
      r.returncode == 3 and "TEST MODE:" in r.stdout + r.stderr and os.path.isfile(stray)
      and not os.path.exists(os.path.join(os.path.dirname(day3), "M 8_sub Day 2")),
      f"rc={r.returncode} " + (r.stdout + r.stderr)[-300:])

# a Seestar in the root whose MyWorks is a link out of it: the SAFE clear and
# discard judge where the deletes would really land, and stop before any
I1l = teh.Env("I1link", asiair=False, seestar=False)
card = tempfile.mkdtemp(prefix="v2test-I1-outside-")
os.makedirs(os.path.join(card, "MyWorks"))
os.makedirs(I1l.svol)
try:
    os.symlink(os.path.join(card, "MyWorks"), I1l.myworks, target_is_directory=True)
except (OSError, NotImplementedError):
    I1l = None
if I1l is None:
    skip("I1 a MyWorks linked out of the root (this account can't make symlinks)")
else:
    s20_seed_ledger(I1l)
    subs = [I1l.add_seestar_sub("M 42", st, creator="Seestar S50 Pro")
            for st in ("20260905-210000", "20260905-210500")]
    r = I1l.run("--no-ship", stdin="y\ny\ny\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
    out = r.stdout + r.stderr
    check("I1 the SAFE clear of a MyWorks linked out of the root stops (exit 3), the files there stay",
          r.returncode == 3 and "the SAFE clear would touch" in out
          and all(os.path.isfile(p) for p in subs), f"rc={r.returncode} {out[-300:]}")
    r = I1l.run("--discard", "M 42_sub")
    out = r.stdout + r.stderr
    check("I1 ...and so does --discard of it (exit 3), nothing deleted",
          r.returncode == 3 and "--discard would touch" in out
          and all(os.path.isfile(p) for p in subs), f"rc={r.returncode} {out[-300:]}")

# the self-test and the watcher never touch the real panel's port under a test
I1t = teh.Env("I1port", asiair=False, seestar=False)
for port, why in (("8765", ""), ("abc", ", and a port that isn't a number means 8765, no crash")):
    r = irun(teh.make_env(I1t.root, ASTRO_PANEL_PORT=port), script=os.path.join(HERE, "selftest.py"))
    check(f"I1 the install check under a test skips the panel on 8765 (never connects){why}",
          re.search(r"SKIP\s+panel\b.*TEST MODE", r.stdout) is not None
          and "127.0.0.1:8765" not in r.stdout, r.stdout[-400:] + r.stderr[-200:])
    r = irun(teh.make_env(I1t.root, ASTRO_PANEL_PORT=port), "--once",
             script=os.path.join(HERE, "astro-watch.py"))
    check(f"I1 the watcher under a test refuses port 8765 (exit 3){why}",
          r.returncode == 3 and "TEST MODE:" in r.stdout + r.stderr,
          f"rc={r.returncode} " + (r.stdout + r.stderr)[-300:])

# the watcher's own gates, in-process (the suites only ever run --once):
# Popen and webbrowser are stand-ins that fail the check if they are reached
I1w = teh.Env("I1watch", asiair=False, seestar=False)
e = dict(I1w.env)
e["PATH"] = teh.fake_os_commands(I1w.root) + os.pathsep + e["PATH"]
WATCH_PROBE = """
import ctypes, types
spec = importlib.util.spec_from_file_location(
    'watch', os.path.join(os.path.dirname(sys.argv[1]), 'astro-watch.py'))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
ran, out = [], {}
def _popen(*a, **k):
    ran.append('Popen'); raise RuntimeError('a process was started')
w.subprocess = types.SimpleNamespace(Popen=_popen)
w.webbrowser = types.SimpleNamespace(open=lambda url: ran.append('webbrowser'))
try:
    out['start'] = w.start_panel()
except Exception as x:
    out['start'] = repr(x)
w.panel_up = lambda: True             # as if the panel were up: on to the browser
try:
    w.on_arrival({'Seestar': os.path.join(m.TEST_ROOT, 'Seestar')}, {}, open_browser=True)
except Exception as x:
    out['arrival'] = repr(x)
touched = []
class _Ctypes:
    def __getattr__(self, n):
        touched.append(n); raise AttributeError(n)
sys.modules['ctypes'] = _Ctypes()
os.makedirs(os.path.dirname(w.STATE_PATH), exist_ok=True)
was, w.eng.IS_WINDOWS = w.eng.IS_WINDOWS, True
try:
    out['single'] = w.single_instance()
finally:
    w.eng.IS_WINDOWS = was
    sys.modules['ctypes'] = ctypes
try:
    out['pid'] = open(w.STATE_PATH + '.pid').read().strip() == str(os.getpid())
except OSError:
    out['pid'] = False
out.update(ran=ran, ctypes=touched)
print(json.dumps(out))
"""
got = probe(e, WATCH_PROBE)
calls = teh.os_calls(I1w.root)
def kinds(k):
    return sum(c.get("kind") == k for c in calls)
check("I1 watcher start_panel() under a test records panel-start and starts nothing",
      got.get("start") is False and kinds("panel-start") == 1 and "Popen" not in (got.get("ran") or []),
      json.dumps(got)[:300])
check("I1 watcher on_arrival() records the notification and the browser, opens nothing",
      "arrival" not in got and kinds("notify") == 1 and kinds("browser") == 1
      and "webbrowser" not in (got.get("ran") or []), json.dumps(got)[:300] + json.dumps(calls)[:200])
check("I1 watcher single_instance() under a test, Windows forced: the pid file, never the mutex",
      got.get("single") is True and got.get("pid") is True and got.get("ctypes") == [],
      json.dumps(got)[:300])
if os.name == "nt":
    skip("I1 ...and the watcher ran no fake OS command (Windows runs no shell scripts)")
else:
    check("I1 ...and the watcher ran no OS command (the fake ones stayed silent)",
          not teh.executed(I1w.root), teh.executed(I1w.root)[-300:])

# no test mounts volumes or makes drive letters: cameras are temp folders
# only. The whole text of each test file is scanned, on both OSes' commands
# (each name is split here, so this list never matches itself).
NO_MOUNT = re.compile("|".join((
    "hdi" "util", "mount" "_smbfs", r"\bmount" " ", "disk" "util", r"\bsub" r"st\b",
    "disk" "part", "mount" "vol", "Mount-" "DiskImage", "Mount-" "VHD", "New-" "VHD",
    "New-" "PSDrive", r"\bnet\s+" r"use\b")), re.IGNORECASE)
# the one allowed mention: the helper that makes the harmless stand-in
# (it only writes <root>/EXECUTED)
NO_MOUNT_OK = {("test_env_helper.py",
                'for name in ("osascript", "disk' 'util", "open", "browser"):')}
hits = []
for name in ("test_v2.py", "test_app.py", "test_env_helper.py"):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        hits += [f"{name}:{n}: {ln.strip()[:80]}" for n, ln in enumerate(f, 1)
                 if NO_MOUNT.search(ln) and (name, ln.strip()) not in NO_MOUNT_OK]
check("I1 no test file names a command that mounts a disk or makes a drive letter",
      not hits, str(hits))

# ═══════════════ CHAIN U: what the FITs Importer App needs (1.5.3) ═══════════
print("\n── Chain U: what the FITs Importer App needs from the web version (1.5.3) ──")
# The app (app repo, PLAN.md "Upstream first") runs this same engine, panel and
# watcher. Every check here fails on 1.5.2; where only part of a check is new,
# the rest keeps it honest (a watcher that always stood aside would pass alone).
HERE_WORDS = "this PC" if os.name == "nt" else "the Mac"      # the status line's
HERE_MACHINE = "PC" if os.name == "nt" else "Mac"

def upr(env, code, before=""):
    """probe(), but a watcher that never returns is a failed check, not a hang."""
    try:
        return probe(env, code, before)
    except subprocess.TimeoutExpired:
        return {"error": "timed out"}

def owner_record(env, app_path, owner="app", path=None):
    """The app's owner record (only the app writes it; here the test does)."""
    os.makedirs(env.state, exist_ok=True)
    with open(path or os.path.join(env.state, "app-takeover.json"), "w", encoding="utf-8") as f:
        json.dump({"owner": owner, "appPath": app_path, "appVersion": "0.1.0",
                   "engine": "1.5.3", "at": "2026-09-26T101500", "steps": []}, f)

def the_app(env):
    """The app in this root, on disk; and where a trashed one used to be."""
    p = os.path.join(env.root, "Applications", "BrettjoAstro FITs Importer.app")
    os.makedirs(p, exist_ok=True)
    return p, os.path.join(env.root, "Trash", "BrettjoAstro FITs Importer.app")

def hold_lock(env, what="import"):
    """import.lock held by a live process (this runner)."""
    os.makedirs(env.state, exist_ok=True)
    p = os.path.join(env.state, "import.lock")
    with open(p, "w") as f:
        json.dump({"pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H%M%S"), "what": what}, f)
    return p

# U1 — the owner record: --app-owner answers the installers, watchers and app
U1 = teh.Env("U1", asiair=False, seestar=False)
OWNER = os.path.join(U1.state, "app-takeover.json")
U1_APP, U1_GONE = the_app(U1)

def app_owner(*extra, flags=(), cwd=None):
    r = subprocess.run([sys.executable, *flags, SCRIPT, "--app-owner", *extra], env=U1.env,
                       input="", capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120, cwd=cwd)
    return r.returncode, r.stdout.strip()

def handed_back():
    return sorted(f for f in os.listdir(U1.state) if f.startswith("app-takeover.handed-back-"))

os.makedirs(U1.state)
got = app_owner()
check("U1 --app-owner with no record: 'web', exit 1", got == (1, "web"), str(got))
owner_record(U1, U1_APP)
lock = hold_lock(U1)
got = app_owner(flags=("-S",))                  # -S: no site-packages, so no astropy
check("U1 ...the app's record, its app on disk: 'app <path>', exit 0 (a lock held, no astropy)",
      got == (0, f"app {U1_APP}") and os.path.isfile(lock), str(got))
os.remove(lock)
owner_record(U1, U1_GONE)
got = app_owner()
check("U1 ...its app gone (trashed without handing back): 'stale <path>', exit 2",
      got == (2, f"stale {U1_GONE}"), str(got))
with open(OWNER, "w") as f:
    f.write('{"owner": "app", "appPath": ')                # cut short
bad = app_owner()
owner_record(U1, U1_APP, owner="web")
other = app_owner()
check("U1 ...an unreadable record, or one not owned by 'app', means 'web', exit 1",
      bad == (1, "web") and other == (1, "web"), str([bad, other]))
# an appPath that isn't absolute means 'web' wherever it is asked from: the
# installer (run from the home folder) and the watcher (run from /) never
# disagree. Asked from the root, where the relative app path exists:
rel = os.path.relpath(U1_APP, U1.root)
got_rel = []
for p in (rel, ".", os.path.join("Trash", "gone.app")):
    owner_record(U1, p)
    got_rel.append(app_owner(cwd=U1.root))
check("U1 ...an appPath that isn't absolute (an existing relative one, '.', a missing one) "
      "means 'web', exit 1: never app or stale",
      os.path.isdir(os.path.join(U1.root, rel)) and got_rel == [(1, "web")] * 3, str(got_rel))
owner_record(U1, U1_GONE)
stale_bytes = open(OWNER, "rb").read()
got = app_owner("--archive-stale")
named = re.fullmatch(r"archived (app-takeover\.handed-back-[^\\/]+\.json)", got[1])
kept = os.path.join(U1.state, named.group(1)) if named else ""
after = app_owner()
check("U1 --app-owner --archive-stale renames a stale record aside, exit 0 (never deleted), then 'web'",
      got[0] == 0 and named is not None and handed_back() == [named.group(1)]
      and not os.path.exists(OWNER) and open(kept, "rb").read() == stale_bytes
      and after == (1, "web"), str([got, after, sorted(os.listdir(U1.state))]))
owner_record(U1, U1_APP)
got = app_owner("--archive-stale")
still = os.path.isfile(OWNER)
os.remove(OWNER)
none = app_owner("--archive-stale")
check("U1 ...and is plain --app-owner otherwise: the app's own record is never archived",
      got == (0, f"app {U1_APP}") and still and none == (1, "web") and len(handed_back()) == 1,
      str([got, none, handed_back()]))

# the watcher, in-process in test mode, run through main() with time.sleep
# replaced: each nap runs the next step, and after the last it stops the loop
WATCH_LOOP = """
import time
spec = importlib.util.spec_from_file_location(
    'watch', os.path.join(os.path.dirname(sys.argv[1]), 'astro-watch.py'))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
class Stop(BaseException):
    pass
polls = []
if hasattr(w, 'poll_once'):           # main() is the loop around poll_once (U4)
    def _spy(*a, _poll=w.poll_once, **k):
        polls.append(1)
        return _poll(*a, **k)
    w.poll_once = _spy
w.panel_up = lambda: True             # as if the panel were up: on to the notification
def _nap(s):
    if not STEPS:
        raise Stop()
    STEPS.pop(0)()
time.sleep = _nap
sys.argv = ['astro-watch.py']
try:
    out = {'rc': w.main()}
except Stop:
    out = {'rc': 'still polling'}
out['polls'] = len(polls)
print(json.dumps(out))
"""

def acted(env):
    return {k: len(teh.os_calls(env.root, k)) for k in ("notify", "browser", "panel-start")}

def watch_log(env):
    try:
        with open(os.path.join(env.state, "Logs", "astro-watch.log"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""

U1wa = teh.Env("U1wapp")                                # a camera is plugged in
owner_record(U1wa, the_app(U1wa)[0])
got_a = upr(U1wa.env, WATCH_LOOP, before="STEPS = []\n")
U1ws = teh.Env("U1wstale")
owner_record(U1ws, the_app(U1ws)[1])
got_s = upr(U1ws.env, WATCH_LOOP, before="STEPS = []\n")
check("U1 the watcher exits 0 and does nothing while the app owns the machine (one log line); "
      "on a stale record it acts as before",
      got_a.get("rc") == 0 and "in charge" in watch_log(U1wa)
      and acted(U1wa) == {"notify": 0, "browser": 0, "panel-start": 0}
      and got_s.get("rc") == "still polling" and acted(U1ws)["notify"] == 1
      and acted(U1ws)["browser"] == 1,
      json.dumps([got_a, acted(U1wa), got_s, acted(U1ws)]) + watch_log(U1wa)[-200:])
# the app takes over while the watcher runs: the next arrival is left alone
U1wb = teh.Env("U1wlate", asiair=False)
staged = os.path.join(U1wb.root, "app-takeover.staged.json")
owner_record(U1wb, the_app(U1wb)[0], path=staged)
got_b = upr(U1wb.env, WATCH_LOOP, before=(
    f"STEPS = [lambda: (os.replace({staged!r}, "
    f"{os.path.join(U1wb.state, 'app-takeover.json')!r}), os.makedirs({U1wb.cam!r}))]\n"))
check("U1 ...and an arrival after the app took over is left alone (no panel, notification or browser)",
      got_b.get("rc") in (0, "still polling") and not os.path.exists(staged)
      and acted(U1wb) == {"notify": 0, "browser": 0, "panel-start": 0},
      json.dumps([got_b, acted(U1wb)]) + watch_log(U1wb)[-200:])

# the install check names the owner, and WARNs when both would run
U1t = teh.Env("U1self", asiair=False, seestar=False)
os.makedirs(U1t.state)
set_to_start = (   # the web watcher's autostart: the Mac's LaunchAgent, the PC's Startup shortcut
    os.path.join(U1t.root, "home", "Library", "LaunchAgents", "com.brettjohnson.astro-import.plist"),
    os.path.join(U1t.env["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Startup",
                 "BrettjoAstro FITS Importer watcher.lnk"))

def selftest():
    r = irun(U1t.env, script=os.path.join(HERE, "selftest.py"))
    return r.stdout + r.stderr

def warns(out, word=""):
    return [ln.strip() for ln in out.splitlines()
            if ln.strip().startswith("WARN") and word in ln.lower()]

out_web = selftest()
t_app, t_gone = the_app(U1t)
owner_record(U1t, t_app)
out_off = selftest()
for p in set_to_start:
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").close()
out_on = selftest()
owner_record(U1t, t_gone)
out_stale = selftest()
check("U1 the install check names the owner: 'web version' with no record",
      "web version" in out_web, out_web[-600:])
check("U1 ...'FITs Importer App (<path>)' when the app owns it, and WARNs only while "
      "the web watcher is still set to start",
      f"FITs Importer App ({t_app})" in out_off and not warns(out_off, "watcher")
      and warns(out_on, "watcher"), str(warns(out_off) + warns(out_on)) + out_off[-400:])
check("U1 ...and no Restart-button WARN while the app owns it (the installer leaves the "
      "button out then); with no record the WARN stays",
      not warns(out_off, "restart") and not warns(out_on, "restart")
      and warns(out_web, "restart"), str(warns(out_off) + warns(out_web)))
check("U1 ...a stale record is a WARN, with the fix",
      any("run the web installer, or reinstall the app" in ln for ln in warns(out_stale)),
      str(warns(out_stale)) + out_stale[-400:])

# The scripts' own owner checks. Tests never run the installers, the Restart
# buttons, astro-watch.sh or the launcher: each script marks its owner check
# ("# >>> app-owner check" ... "# <<< app-owner check"; "rem app-owner check:
# begin/end" in the Windows Restart .cmd), and only that block runs here, in
# a temp script with every path in a test root, launchctl and "open" stubbed,
# and a fake engine answering as the app, a stale record, the web version, a
# crash, or an engine too old to know --app-owner (exit 2, usage on stderr).
U1g = teh.Env("U1gate", asiair=False, seestar=False)
G_BIN = os.path.join(U1g.root, "home", "bin")                # ~/bin, the web version's
G_WINBIN = os.path.join(U1g.env["LOCALAPPDATA"], "BrettjoAstro", "bin")
G_APP = os.path.join(U1g.root, "Applications", "BrettjoAstro FITs Importer.app")
G_CALLS = os.path.join(U1g.root, "engine-calls.jsonl")
G_LAUNCHCTL = os.path.join(U1g.root, "launchctl.log")
G_STUBS = os.path.join(U1g.root, "stubs")
FAKE_ENGINE = '''import json, os, sys
with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
mode, app = os.environ["FAKE_OWNER"], os.environ["FAKE_APP"]
if mode == "crash":
    raise RuntimeError("the engine crashed")
if mode == "old":                        # 1.5.2's engine: no --app-owner at all
    sys.stderr.write("usage: astro-import.py [-h] ...\\n"
                     "astro-import.py: error: unrecognized arguments: --app-owner\\n")
    sys.exit(2)
if mode == "app":
    print("app " + app)
    sys.exit(0)
if mode == "stale":
    if "--archive-stale" in sys.argv:
        print("archived app-takeover.handed-back-20260926T120000.json")
        sys.exit(0)
    print("stale " + app)
    sys.exit(2)
print("web")
sys.exit(1)
'''
for d in (G_BIN, G_WINBIN, G_STUBS, G_APP):
    os.makedirs(d, exist_ok=True)
for d in (G_BIN, G_WINBIN):
    with open(os.path.join(d, "astro-import.py"), "w", encoding="utf-8") as f:
        f.write(FAKE_ENGINE)
with open(os.path.join(G_STUBS, "launchctl"), "w") as f:
    f.write(f'#!/bin/sh\necho "$*" >> "{G_LAUNCHCTL}"\n')
os.chmod(os.path.join(G_STUBS, "launchctl"), 0o755)
OWNER_MODES = ("app", "stale", "web", "crash", "old")

def owner_block(path, begin="# >>> app-owner check", end="# <<< app-owner check"):
    """The lines between a script's owner-check markers (None if not exactly one block)."""
    with open(path, encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    a = [i for i, ln in enumerate(lines) if ln.strip().startswith(begin)]
    b = [i for i, ln in enumerate(lines) if ln.strip().startswith(end)]
    if len(a) != 1 or len(b) != 1 or b[0] <= a[0] + 1:
        return None
    return lines[a[0] + 1:b[0]]

def gate_env(mode):
    for p in (G_CALLS, G_LAUNCHCTL):
        if os.path.exists(p):
            os.remove(p)
    return dict(U1g.env, FAKE_OWNER=mode, FAKE_CALLS=G_CALLS, FAKE_APP=G_APP,
                PATH=G_STUBS + os.pathsep + teh.fake_os_commands(U1g.root)
                + os.pathsep + U1g.env["PATH"])

def gate_calls():
    """The fake engine's calls (argv lists) and launchctl's, since gate_env()."""
    calls = []
    if os.path.exists(G_CALLS):
        with open(G_CALLS, encoding="utf-8") as f:
            calls = [json.loads(ln) for ln in f if ln.strip()]
    lc = open(G_LAUNCHCTL).read().split("\n") if os.path.exists(G_LAUNCHCTL) else []
    return calls, [x for x in lc if x]

shq = lambda p: "'" + p.replace("'", "'\\''") + "'"         # a bash single-quoted word
BASH_GATES = {   # script: (what the block needs set first, what it prints after)
    "install-scripts.sh": (
        "set -euo pipefail\n"
        'info() { echo "INFO $1"; }; success() { echo "OK $1"; }; warn() { echo "WARN $1"; }\n'
        f"BIN_DIR={shq(G_BIN)}\nPYCHECK={shq(sys.executable)}\n",
        'echo "DECISION APP_OWNS=[$APP_OWNS]"\n'),
    "astro-watch.sh": (
        'wlog() { echo "LOG $1"; }\n'
        f"PYTHON={shq(sys.executable)}\nIMPORT_SCRIPT={shq(os.path.join(G_BIN, 'astro-import.py'))}\n",
        'echo "DECISION normal"\n'),
    "Restart FITS Importer.command": (
        f"PYTHON={shq(sys.executable)}\n", 'echo "DECISION normal"\n'),
    os.path.join("BrettjoAstro FITS Importer.app", "Contents", "MacOS", "launcher"): (
        'open() { echo "OPEN $*"; }\n'                  # never the real open
        f"PYTHON={shq(sys.executable)}\n", 'echo "DECISION normal"\n'),
}

def bash_decision(name, rc, out):
    calls, lc = gate_calls()
    archived = ["--app-owner", "--archive-stale"] in calls
    enabled = any(x.startswith("enable gui/") and x.endswith("/com.brettjohnson.astro-import")
                  for x in lc)
    if name == "install-scripts.sh":
        m = re.search(r"^DECISION APP_OWNS=\[(.*)\]$", out, re.M)
        if rc != 0 or not m:
            return f"broken (rc={rc})"
        if m.group(1):
            return "skip web setup" if m.group(1) == G_APP and not archived and not lc \
                else f"skip web setup?? {m.group(1)} {archived} {lc}"
        if archived and enabled and len(lc) == 1:
            return "archive+enable"
        return "normal" if not archived and not lc else f"normal?? {archived} {lc}"
    if "DECISION normal" in out:
        return "normal" if "OPEN" not in out else "normal??"
    if rc != 0:
        return f"broken (rc={rc})"
    if name.endswith("launcher"):
        return "open the app" if f"OPEN -a {G_APP}" in out else "stand aside??"
    return "stand aside"

if os.name == "nt" or not shutil.which("bash"):
    for name in BASH_GATES:
        skip(f"U1 {os.path.basename(name)}'s owner check (no bash here)")
else:
    for name, (pre, post) in BASH_GATES.items():
        block = owner_block(os.path.join(HERE, name))
        want = {"app": "open the app" if name.endswith("launcher") else
                ("skip web setup" if name == "install-scripts.sh" else "stand aside"),
                "stale": "archive+enable" if name == "install-scripts.sh" else "normal",
                "web": "normal", "crash": "normal", "old": "normal"}
        got = {}
        if block is not None:
            path = os.path.join(U1g.root, "block-" + os.path.basename(name).replace(" ", "-") + ".sh")
            with open(path, "w", encoding="utf-8") as f:
                f.write("#!/bin/bash\n" + pre + "\n".join(block) + "\n" + post)
            for mode in OWNER_MODES:
                r = subprocess.run(["bash", path], env=gate_env(mode), cwd=U1g.root,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=60)
                got[mode] = bash_decision(name, r.returncode, r.stdout)
        check(f"U1 {os.path.basename(name)}'s own owner check, run on its own: app → "
              f"{want['app']}; stale → {want['stale']}; web, a crash or an old engine → normal",
              got == want, json.dumps(got) if block is not None else "no marked block")

# The Windows installer's owner check and the Restart .cmd it writes: the same,
# through powershell.exe and cmd.exe (Windows only: they can't run here)
with open(os.path.join(HERE, "install-windows.ps1"), encoding="utf-8-sig") as f:
    PS_TEXT = f.read()
CMD_BLOCK = owner_block(os.path.join(HERE, "install-windows.ps1"),
                        begin="rem app-owner check: begin", end="rem app-owner check: end")
cmd_exit = [ln.strip().lower() for ln in (CMD_BLOCK or [])]
check("U1 the Restart .cmd's owner check waits before it closes (its message can be read)",
      "exit /b 0" in cmd_exit and any(ln.startswith("timeout /t ") for ln in
                                      cmd_exit[:cmd_exit.index("exit /b 0")]),
      str(CMD_BLOCK))
if os.name != "nt":
    skip("U1 install-windows.ps1's owner check through powershell.exe (Windows only)")
    skip("U1 the Restart .cmd's owner check through cmd.exe (Windows only)")
else:
    SYSROOT = os.environ.get("SYSTEMROOT") or r"C:\Windows"
    POWERSHELL = os.path.join(SYSROOT, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    POWERSHELL = POWERSHELL if os.path.isfile(POWERSHELL) else "powershell.exe"
    CMD = os.environ.get("COMSPEC") or "cmd.exe"
    ps_block = owner_block(os.path.join(HERE, "install-windows.ps1"))
    got = {}
    if ps_block is not None:
        path = os.path.join(U1g.root, "block-install-windows.ps1")
        psq = lambda p: "'" + p.replace("'", "''") + "'"
        with open(path, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write("$ErrorActionPreference = 'Continue'\n"
                    "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false\n"
                    'function Ok($m)   { Write-Output "OK $m" }\n'
                    'function Info($m) { Write-Output "INFO $m" }\n'
                    'function Warn($m) { Write-Output "WARN $m" }\n'
                    f"$py = {psq(sys.executable)}\n$bin = {psq(G_WINBIN)}\n"
                    + "\n".join(ps_block) + '\nWrite-Output "DECISION appOwns=$appOwns"\n')
        for mode in OWNER_MODES:
            r = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive",
                                "-ExecutionPolicy", "Bypass", "-File", path],
                               env=gate_env(mode), cwd=U1g.root, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=120)
            calls, _ = gate_calls()
            archived = ["--app-owner", "--archive-stale"] in calls
            if "DECISION appOwns=True" in r.stdout:
                got[mode] = "skip web setup" if not archived else "skip web setup??"
            elif "DECISION appOwns=False" in r.stdout:
                got[mode] = "archive" if archived else "normal"
            else:
                got[mode] = f"broken (rc={r.returncode}) {(r.stdout + r.stderr)[-200:]}"
    check("U1 install-windows.ps1's own owner check, run on its own: app → skip web setup; "
          "stale → archive; web, a crash or an old engine → normal",
          got == {"app": "skip web setup", "stale": "archive", "web": "normal",
                  "crash": "normal", "old": "normal"},
          json.dumps(got) if ps_block is not None else "no marked block")
    got = {}
    if CMD_BLOCK is not None:
        path = os.path.join(U1g.root, "block-restart.cmd")
        # the installer's here-string fills in $py; nothing else in the block is PowerShell's
        text = "\n".join(CMD_BLOCK).replace('"$py"', f'"{sys.executable}"')
        with open(path, "w", encoding="oem", errors="replace", newline="\r\n") as f:
            f.write("@echo off\n" + text + "\necho DECISION normal\n")
        for mode in OWNER_MODES:
            r = subprocess.run([CMD, "/d", "/c", path], env=gate_env(mode), cwd=U1g.root,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               encoding="oem", errors="replace", timeout=120)
            if "DECISION normal" in r.stdout:
                got[mode] = "normal"
            elif "in charge here" in r.stdout:
                got[mode] = "stand aside"
            else:
                got[mode] = f"broken (rc={r.returncode}) {(r.stdout + r.stderr)[-200:]}"
    check("U1 the Restart .cmd's own owner check, run on its own: app → stand aside; "
          "stale, web, a crash or an old engine → normal",
          got == {"app": "stand aside", "stale": "normal", "web": "normal",
                  "crash": "normal", "old": "normal"},
          json.dumps(got) if CMD_BLOCK is not None else "no marked block")

# ...and what the installers do with the answer: every web-only step (the
# watcher, the Restart button, stopping the panel, starting it, the first-run
# text) sits under an "only when the app isn't in charge" guard
def bash_unguarded(path, steps):
    """Lines doing one of `steps` (regexes) outside an if whose condition is
    [ -z "$APP_OWNS" ] (or the else of [ -n "$APP_OWNS" ]), or an inline guard."""
    stack, bad, heredoc = [], [], None
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    for n, ln in enumerate(lines, 1):
        t = ln.strip()
        if heredoc:
            heredoc = None if t == heredoc else heredoc
            continue
        if t.startswith("#") or not t:
            continue
        m = re.search(r"<<-?\s*'?(\w+)'?", t)
        if m:
            heredoc = m.group(1)
        if t.startswith("if "):
            stack.append([t, False])
        elif t.startswith("elif "):
            stack[-1] = [t, False]
        elif (t == "else" or t.startswith("else ")) and stack:
            stack[-1][1] = True
        guarded = any(('-z "$APP_OWNS"' in c and not e) or ('-n "$APP_OWNS"' in c and e)
                      for c, e in stack)
        for rx in steps:
            hit = re.search(rx, ln)
            if hit and not guarded and '-z "$APP_OWNS"' not in ln[:hit.start()]:
                bad.append(f"{n}: {t[:70]}")
        if re.search(r"(^|[;\s])fi$", t) and stack:
            stack.pop()
    return bad

def ps_unguarded(text, steps):
    """The same for PowerShell: outside a { } block whose header says -not $appOwns
    (here-string bodies are the .cmd's text, not code)."""
    stack, bad, here = [], [], False
    for n, ln in enumerate(text.splitlines(), 1):
        t = ln.strip()
        if here:
            here = not t.startswith('"@')
            continue
        if t.startswith("#"):
            continue
        for rx in steps:
            if re.search(rx, ln) and not any("-not $appOwns" in h for h in stack):
                bad.append(f"{n}: {t[:70]}")
        for i, ch in enumerate(ln):
            if ch == "{":
                stack.append(ln[:i])
            elif ch == "}" and stack:
                stack.pop()
        if t.endswith('@"'):
            here = True
    return bad

mac_bad = bash_unguarded(os.path.join(HERE, "install-scripts.sh"), (
    r'cp "\$SCRIPT_DIR/Restart FITS Importer\.command"', r"\bpkill\b",
    r'launchctl load "\$new_plist"', r'log "First run:"'))
win_bad = ps_unguarded(PS_TEXT, (
    r"\$lnk\.Save\(\)", r"WriteAllText\(\(Join-Path \$desktop", r"\bStop-Process\b",
    r"Start-Process -FilePath \$pyw", r"Start-Process 'http", r'Write-Host "Next:"'))
with open(os.path.join(HERE, "install-scripts.sh"), encoding="utf-8") as f:
    SH_TEXT = f.read()
check("U1 while the app is in charge, the installers only update files: the watcher, the "
      "Restart button, the panel stop and start, and the first-run text are all guarded "
      "(one line says to open the app instead)",
      not mac_bad and not win_bad and "Open the FITs Importer App" in PS_TEXT
      and "Open the FITs Importer App" in SH_TEXT, str(mac_bad + win_bad))

# U2 — every kill pattern matches only the web version's own files. The Mac's
# are real patterns (pkill -f is an extended regex on the whole command line):
# fill in $HOME and the script's own variables, and try them on command lines
U2_HOME = "/Users/brett"
U2_WEB = [f"/usr/local/bin/python3 {U2_HOME}/bin/astro-app.py --no-browser",
          "/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/"
          f"Contents/MacOS/Python {U2_HOME}/bin/astro-app.py --no-browser"]
U2_OLD = f"/usr/local/bin/python3 {U2_HOME}/bin/asiair-app.py"      # the old panel name
U2_NOT = [  # the app's own Python, its own copies, a source folder, an editor (V9)
    "/Applications/BrettjoAstro FITs Importer.app/Contents/Resources/python/bin/python3 "
    "/Applications/BrettjoAstro FITs Importer.app/Contents/Resources/app/astro-app.py",
    "/Applications/BrettjoAstro FITs Importer.app/Contents/MacOS/python3 "
    f"{U2_HOME}/Library/Application Support/BrettjoAstro FITs Importer App/bin/astro-app.py",
    f"/usr/local/bin/python3 {U2_HOME}/Code/brettjoastro-fits-importer/astro-app.py --port 50123",
    f"vim {U2_HOME}/bin/astro-app.py"]

def kill_patterns(path):
    """Every pkill/pgrep -f pattern in a shell script, its variables filled in."""
    vals = {"HOME": U2_HOME}
    def fill(s):
        return re.sub(r"\$\{?([A-Za-z_]\w*)\}?", lambda v: vals.get(v.group(1), v.group(0)), s)
    pats = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            if ln.lstrip().startswith("#"):
                continue
            a = re.match(r"\s*(?:export\s+|local\s+)?([A-Za-z_]\w*)="
                         r"(?:\"([^\"]*)\"|'([^']*)'|([^\s;]*))", ln)
            if a:
                vals[a.group(1)] = a.group(3) if a.group(3) is not None \
                    else fill(a.group(2) if a.group(2) is not None else a.group(4))
            for k in re.finditer(r"\b(?:pkill|pgrep)\b(?:\s+-\w+)*?\s+-f\s+(?:--\s+)?"
                                 r"(?:\"([^\"]*)\"|'([^']*)'|(\S+))", ln):
                pats.append(k.group(2) if k.group(2) is not None
                            else fill(k.group(1) if k.group(1) is not None else k.group(3)))
    return pats

u2 = {n: kill_patterns(os.path.join(HERE, n)) for n in (
    "install-scripts.sh", "Restart FITS Importer.command", "astro-watch.sh",
    os.path.join("BrettjoAstro FITS Importer.app", "Contents", "MacOS", "launcher"))}
bad = []
for n, pats in u2.items():
    for p in pats:
        try:
            rx = re.compile(p)
        except re.error as x:
            bad.append(f"{n}: {p!r} ({x})")
            continue
        need = U2_WEB + ([U2_OLD] if n == "install-scripts.sh" else [])
        miss = [c for c in need if not rx.search(c)]
        hit = [c for c in U2_NOT if rx.search(c)]
        if miss or hit:
            bad.append(f"{n}: {p!r} misses {miss} / matches {hit}")
check("U2 the Mac kill patterns (installer, Restart .command) match only ~/bin's panel: "
      "never the app's own Python, a source folder or an editor",
      u2["install-scripts.sh"] and u2["Restart FITS Importer.command"] and not bad,
      str(bad or u2))
# Windows: no pwsh here, so the filter lines are read: each names the web bin
with open(os.path.join(HERE, "install-windows.ps1"), encoding="utf-8-sig") as f:
    ps_filters = [ln.strip() for ln in f.read().splitlines() if "CommandLine" in ln]
bare = [ln for ln in ps_filters
        if "astro-" not in ln or not re.search(r"BrettjoAstro\\{1,2}bin|\$bin\b", ln)]
check("U2 the Windows kill filters (installer and its Restart .cmd) name "
      "%LOCALAPPDATA%\\BrettjoAstro\\bin: no bare astro-app.py match left",
      len(ps_filters) >= 2 and not bare, str(bare or ps_filters))

# U3 — a ledger from a newer version is never written by this one
U3 = Env("U3")
U3.add_light("Plan", "M 81", "0001", dt="20260720-221000")
os.makedirs(U3.state)
u3_ledger = os.path.join(U3.state, "ledger.json")
newer = (json.dumps({"version": 2, "files": {}, "calibration": {}, "futureRows": {}},
                    indent=1) + "\n").encode()
with open(u3_ledger, "wb") as f:
    f.write(newer)
r = U3.run(stdin="n\n")
out = r.stdout + r.stderr
check("U3 an import refuses a ledger from a newer version (v2): exit 2, says so, "
      "the ledger byte-identical, nothing copied",
      r.returncode == 2 and "newer version of the importer" in out and "nothing was written" in out
      and open(u3_ledger, "rb").read() == newer and not os.path.exists(u3_ledger + ".bak")
      and count_fits(day_dir(U3, "M 81 - Bode's Galaxy", 1)) == 0,
      f"rc={r.returncode} {out[-300:]}")
rv, rs, ro = U3.run("--version"), U3.run("--status"), U3.run("--app-owner")
check("U3 ...while --version, --status and --app-owner still answer (status: unknown, "
      "never 'safe', for a newer ledger)",
      rv.returncode == 0 and f"FITS Importer {VERSION} (" in rv.stdout
      and (rs.returncode, rs.stdout.strip())
      == (0, "Status unknown: the ledger is from a newer version of the importer")
      and (ro.returncode, ro.stdout.strip()) == (1, "web") and open(u3_ledger, "rb").read() == newer,
      str([(x.returncode, (x.stdout + x.stderr)[-150:]) for x in (rv, rs, ro)]))

def dest_fits(env):
    return sum(1 for _d, _s, fs in os.walk(env.dest) for f in fs if f.lower().endswith(".fit"))

# ...and every path that restores or re-reads the ledger refuses a newer one
# before anything is copied, tagged or deleted: the mirror (a first run, or
# --restore-ledger), the .bak, and a ledger replaced after the first look
U3m = Env("U3mirror")
U3m.add_light("Plan", "M 81", "0001", dt="20260720-221000")
U3m.run("--baseline")
m_led = os.path.join(U3m.mirror, "ledger.json")
with open(m_led, encoding="utf-8") as f:
    mled = json.load(f)
mled["version"] = 2                                     # the app's newer ledger, mirrored
with open(m_led, "w", encoding="utf-8") as f:
    json.dump(mled, f)
with open(m_led, "rb") as f:
    m_bytes = f.read()
for n in ("ledger.json", "ledger.json.bak"):           # this Mac's own copy lost
    if os.path.exists(os.path.join(U3m.state, n)):
        os.remove(os.path.join(U3m.state, n))
u3_new = [U3m.add_light("Plan", "M 81", "0002", dt="20260721-220512"),
          U3m.add_light("Plan", "M 81", "0003", dt="20260721-221012")]

def u3_yes(env, *args):
    """A run that answers yes to everything it is asked."""
    return subprocess.run([sys.executable, SCRIPT, *args], env=dict(env.env, ASTRO_STDIN_PROMPTS="1"),
                          input="y\ny\ny\ny\n", capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)

r1, r2 = u3_yes(U3m, "--no-ship"), u3_yes(U3m, "--restore-ledger")
out1, out2 = r1.stdout + r1.stderr, r2.stdout + r2.stderr
check("U3 a newer importer's ledger in the mirror is never restored: a first-run import "
      "stops (exit 2) before it copies or tags anything, and --restore-ledger copies nothing",
      r1.returncode == 2 and "newer version of the importer" in out1 and dest_fits(U3m) == 0
      and "Tagging" not in out1 and all(os.path.isfile(p) for p in u3_new)
      and r2.returncode == 2 and "newer version of the importer" in out2
      and not os.path.exists(os.path.join(U3m.state, "ledger.json"))
      and open(m_led, "rb").read() == m_bytes,
      f"rc={r1.returncode}/{r2.returncode} fits={dest_fits(U3m)} {out1[-300:]} | {out2[-200:]}")
U3b = Env("U3bak")
U3b.add_light("Plan", "M 81", "0001", dt="20260720-221000")
os.makedirs(U3b.state)
with open(os.path.join(U3b.state, "ledger.json"), "w") as f:
    f.write("{not json")                                   # unreadable: the .bak is used
with open(os.path.join(U3b.state, "ledger.json.bak"), "wb") as f:
    f.write(newer)
r = u3_yes(U3b, "--no-ship")
check("U3 ...an unreadable ledger whose .bak is a newer importer's: refused (exit 2), nothing "
      "copied, both files as they were",
      r.returncode == 2 and "newer version of the importer" in r.stdout + r.stderr
      and dest_fits(U3b) == 0 and open(os.path.join(U3b.state, "ledger.json")).read() == "{not json"
      and open(os.path.join(U3b.state, "ledger.json.bak"), "rb").read() == newer,
      f"rc={r.returncode} {(r.stdout + r.stderr)[-300:]}")
# the ledger is fine at the first look, and a newer importer saves it before
# the lock is taken: re-read under the lock, it is refused again
U3r = Env("U3race")
U3r.add_light("Plan", "M 81", "0001", dt="20260720-221000")
os.makedirs(U3r.state)
got = probe(dict(U3r.env, ASTRO_STDIN_PROMPTS="1"), """
led = os.path.join(m.STATE_DIR, 'ledger.json')
v1 = json.dumps({'version': 1, 'files': {}, 'calibration': {}})
v2 = json.dumps({'version': 2, 'files': {}, 'calibration': {}})
real = m.acquire_lock
def acquire(what='import'):
    ok = real(what)
    with open(led, 'w') as f:
        f.write(v2)                        # a newer importer saved it just now
    return ok
m.acquire_lock = acquire
out = {}
for argv in (['--no-ship'], ['--ship'], ['--discard', 'M 81'], ['--skip-target', 'M 81']):
    with open(led, 'w') as f:
        f.write(v1)
    sys.argv = ['astro-import.py'] + argv
    try:
        m.main()
        out[argv[0]] = 'ran'
    except SystemExit as e:
        out[argv[0]] = e.code
out['after'] = open(led).read() == v2
print(json.dumps(out))
""")
check("U3 ...a ledger a newer importer saves after the first look is refused again under the "
      "lock (exit 2) by an import, --ship, --discard and --skip-target; nothing copied",
      got == {"--no-ship": 2, "--ship": 2, "--discard": 2, "--skip-target": 2, "after": True}
      and dest_fits(U3r) == 0, json.dumps(got)[:300] + f" fits={dest_fits(U3r)}")

# U4 — the watcher imports cleanly and polls through poll_once(), on this OS too
U4 = teh.Env("U4", asiair=False, seestar=False)
u4_drive = os.path.join(U4.root, "drives", "F")
u4_out = os.path.join(U4.root, "unplugged-F")        # a Seestar card, out of its slot
teh.make_seestar_fits(os.path.join(u4_out, "MyWorks", "M 42_sub", "20260926-210000.fit"),
                      creator="Seestar S50 Pro", uniq="u4-sub")
os.makedirs(os.path.dirname(u4_drive))
u4env = dict(U4.env, SEESTAR_VOLUME=os.path.join(U4.root, "no-seestar-volume"),
             ASTRO_DRIVE_ROOTS=u4_drive)
u4env.pop("ASIAIR_VOLUME")                           # the drive-root search, as W1
POLL_PROBE = """
def files():
    return sorted(os.path.join(d, f) for d, _s, fs in os.walk(m.TEST_ROOT) for f in fs)
before = files()
spec = importlib.util.spec_from_file_location(
    'watch', os.path.join(os.path.dirname(sys.argv[1]), 'astro-watch.py'))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
out = {'quiet': files() == before}
calls = []
st = w.load_state()
def look():
    ev = w.poll_once(st, on_arrival=lambda *a, **k: calls.append(['arrival', list(a), k]),
                     on_removed=lambda *a, **k: calls.append(['removed', list(a), k]),
                     on_rearrived=lambda *a, **k: calls.append(['rearrived', list(a), k]))
    try:
        with open(w.STATE_PATH, encoding='utf-8') as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    return [ev, len(calls), saved.get('presence'),
            [saved.get('notifiedSet'), bool(saved.get('notifiedAt'))]]
steps = [look()]
os.rename(OUT, DRIVE)
steps += [look(), look()]
os.rename(DRIVE, OUT)
steps += [look()]
os.rename(OUT, DRIVE)                 # the same card back seconds later: a loose cable
steps += [look()]
os.rename(DRIVE, OUT)
steps += [look()]
w.FLAP_GUARD_S = 0                    # the guard has run out
os.rename(OUT, DRIVE)
steps += [look()]
out.update(steps=steps, calls=calls)
print(json.dumps(out))
"""
got = upr(u4env, POLL_PROBE, before=f"OUT, DRIVE = {u4_out!r}, {u4_drive!r}\n")
steps = (got.get("steps") or []) + [[None, 0, None, None]] * 7
calls = (got.get("calls") or []) + [[None, [], {}]] * 5

def event(step):
    """A look's only event as (kind, payload), else (None, None)."""
    ev = step[0]
    if isinstance(ev, list) and len(ev) == 1 and isinstance(ev[0], list) and len(ev[0]) == 2:
        return tuple(ev[0])
    return None, None

def same(a, b):
    n = lambda p: os.path.normcase(os.path.realpath(p)).rstrip("\\/")
    return isinstance(a, str) and n(a) == n(b)

def passed(call, found):
    """Was `found` handed to this callback?"""
    return found in call[1] + list(call[2].values())

kind, found = event(steps[1])
found = found if isinstance(found, dict) else {}
check("U4 the watcher imports with no side effects (no file, no OS call); "
      "poll_once() with no camera: []",
      got.get("quiet") is True and steps[0][0] == [] and not teh.os_calls(U4.root),
      json.dumps(got)[:400])
check("U4 poll_once on a fake drive root: an arrival → [('arrived', found)], on_arrival(found), "
      "the state file saved; no change → []",
      kind == "arrived" and set(found) == {"Seestar"} and same(found.get("Seestar"), u4_drive)
      and steps[1][1] == 1 and calls[0][0] == "arrival" and passed(calls[0], found)
      and steps[1][2] not in (None, "none") and steps[2][:2] == [[], 1],
      json.dumps(got)[:400])
check("U4 ...and a removal → [('gone', previous)], on_removed(previous), saved as none",
      bool(found) and event(steps[3]) == ("gone", found) and steps[3][1] == 2
      and calls[1][0] == "removed" and passed(calls[1], found) and steps[3][2] == "none",
      json.dumps(got)[:400])
check("U4 poll_once keeps the flap guard itself (for the app too): the arrival acted on is "
      "saved with it (notifiedSet, notifiedAt) in the same save; back within FLAP_GUARD_S → "
      "[('rearrived', found)] and on_rearrived, never a second on_arrival; later, an arrival",
      bool(found) and steps[1][3] == [steps[1][2], True]
      and event(steps[4]) == ("rearrived", found) and event(steps[6]) == ("arrived", found)
      and [c[0] for c in calls[:5]] == ["arrival", "removed", "rearrived", "removed", "arrival"]
      and passed(calls[2], found), json.dumps(got)[-600:])
U4f = teh.Env("U4flap")                              # a camera is plugged in
unplugged = U4f.cam + "-unplugged"
got = upr(U4f.env, WATCH_LOOP, before=(
    f"STEPS = [lambda: os.rename({U4f.cam!r}, {unplugged!r}), "
    f"lambda: os.rename({unplugged!r}, {U4f.cam!r})]\n"))
check("U4 main() is the loop around poll_once: an arrival is acted on as before (notification, "
      "browser); re-plugged within 10 minutes, no second one (flap guard)",
      got.get("polls", 0) >= 3 and got.get("rc") == "still polling"
      and acted(U4f) == {"notify": 1, "browser": 1, "panel-start": 0},
      json.dumps([got, acted(U4f)]) + watch_log(U4f)[-300:])

# 1.7.4: the panel is always on. With no camera the watcher starts the panel as it
# starts and keeps checking; while the app owns the machine it never does
WATCH_KEEP = WATCH_LOOP.replace("w.panel_up = lambda: True", "w.panel_up = lambda: False")
U4k = teh.Env("U4keep", asiair=False, seestar=False)
u4k_env = dict(U4k.env, ASTRO_KEEP_PANEL_S="0", ASTRO_PANEL_RETRY_S="0")
got_k = upr(u4k_env, WATCH_KEEP, before="STEPS = [lambda: None, lambda: None]\n")
U4ka = teh.Env("U4keepapp", asiair=False, seestar=False)
owner_record(U4ka, the_app(U4ka)[0])
got_ka = upr(dict(U4ka.env, ASTRO_KEEP_PANEL_S="0", ASTRO_PANEL_RETRY_S="0"), WATCH_KEEP,
             before="STEPS = [lambda: None]\n")
check("U4 the panel is always on (1.7.4): with no camera the watcher starts the panel as it "
      "starts and again at every check while it is not answering, with no notification and no "
      "browser; a start that fails names the Restart button in the log; while the app is in "
      "charge it starts nothing",
      got_k.get("rc") == "still polling" and got_k.get("polls") == 3
      and acted(U4k) == {"notify": 0, "browser": 0, "panel-start": 4}
      and "Restart FITS Importer" in watch_log(U4k)
      and got_ka.get("rc") == 0 and acted(U4ka)["panel-start"] == 0,
      json.dumps([got_k, acted(U4k), got_ka, acted(U4ka)]) + watch_log(U4k)[-300:])

# U5 — NOTIFY_FN: the app shows notifications itself
U5 = teh.Env("U5", asiair=False, seestar=False)
e = dict(U5.env)
e["PATH"] = teh.fake_os_commands(U5.root) + os.pathsep + e["PATH"]
got = probe(e, """
got = []
m.NOTIFY_FN = lambda message, title: got.append([message, title])
m.notify('3 frames imported', 'FITS Importer - import complete', sound=True)
def _boom(message, title):
    raise RuntimeError('the app is closing')
m.NOTIFY_FN = _boom
try:
    m.notify('into a closing app')
    quiet = True
except Exception as x:
    quiet = repr(x)
m.NOTIFY_FN = None
m.notify('plain')
m.notify('chime', 'FITS Importer', sound=True)
print(json.dumps({'got': got, 'quiet': quiet}))
""")
notes = teh.os_calls(U5.root, "notify")
check("U5 NOTIFY_FN receives message and title; nothing is recorded or run",
      got.get("got") == [["3 frames imported", "FITS Importer - import complete"]]
      and not [c for c in notes if c.get("message") in ("3 frames imported", "into a closing app")]
      and (os.name == "nt" or not teh.executed(U5.root)),
      json.dumps(got)[:300] + json.dumps(notes)[:300])
check("U5 ...a NOTIFY_FN that fails never stops the engine", got.get("quiet") is True,
      json.dumps(got)[:300])
check("U5 without one, test mode records the notification with its sound (False, True when asked)",
      [(c.get("message"), c.get("sound")) for c in notes] == [("plain", False), ("chime", True)],
      json.dumps(notes)[:300])

# U6 — import.lock says what holds it
U6 = teh.Env("U6", asiair=True, seestar=False)   # a camera, so an import gets as far as the lock
got = probe(U6.env, """
out = {}
for what in (None, 'ship'):
    ok = m.acquire_lock() if what is None else m.acquire_lock(what)
    with open(m.LOCK_PATH, encoding='utf-8') as f:
        out[str(what)] = [ok, json.load(f).get('what')]
    m.release_lock()
seen = []
m.acquire_lock = lambda what='import': seen.append(what) or False
for argv in (['--ship'], ['--discard', 'M 42'], ['--no-ship']):
    sys.argv = ['astro-import.py'] + argv
    try:
        m.main()
    except SystemExit:
        pass
out['callers'] = seen
print(json.dumps(out))
""")
check("U6 import.lock records what holds it ('import' by default, else as passed)",
      got.get("None") == [True, "import"] and got.get("ship") == [True, "ship"],
      json.dumps(got)[:300])
check("U6 ...and the engine's callers pass the right word: ship, discard, import",
      got.get("callers") == ["ship", "discard", "import"], json.dumps(got)[:300])
lock = hold_lock(U6, "ship")
r = U6.run("--skip-target", "M 42")
check("U6 a command meeting the held lock says what holds it ('The ship to the archive "
      "is running right now')",
      r.returncode == 1
      and "The ship to the archive is running right now" in r.stdout + r.stderr,
      f"rc={r.returncode} " + (r.stdout + r.stderr)[-300:])
os.remove(lock)
lock = hold_lock(U6, "panel")
r = U6.run("--skip-target", "M 42")
check("U6 ...and a lock the panel holds reads 'The panel is busy right now', not 'another panel'",
      r.returncode == 1 and "The panel is busy right now" in r.stdout + r.stderr
      and "Another panel" not in r.stdout + r.stderr,
      f"rc={r.returncode} " + (r.stdout + r.stderr)[-300:])
os.remove(lock)

# U9 — the status line: frames whose only copy is on this computer
U9 = teh.Env("U9", asiair=False, seestar=False)
os.makedirs(U9.state)

def u9_ledger(counted):
    """`counted` frames only here, and one of each kind that must not count."""
    rows = {}
    def row(name, **kw):
        e = {"target": "M 42", "filename": name, "device": "seestar",
             "camera": "ZWO Seestar S50 Pro", "sourceType": "sub", "origin": "import",
             "size": 2880, "verifiedAtImport": True, "clearedFromCamera": True}
        e.update(kw)
        rows[f"MyWorks/M 42_sub/{name}"] = e
    for i in range(counted):
        row(f"20260901-{i:06d}.fit")
    row("20260902-210000.fit", clearedFromCamera=False)              # still on the camera
    row("20260902-210100.fit", archiveVerifiedAt="2026-09-03T090000")  # the PC has it too
    row("20260902-210200.fit", verifiedAtImport=False)               # never proven (baseline)
    row("20260902-210300.jpg", sourceType="sub-jpg")                 # a preview rider: never ships
    with open(os.path.join(U9.state, "ledger.json"), "w", encoding="utf-8") as f:
        json.dump({"version": 1, "files": rows, "calibration": {}}, f)

def u9_status(*extra):
    r = U9.run("--status", *extra)
    if "--json" not in extra:
        return r.returncode, r.stdout.strip()
    try:
        return r.returncode, json.loads(r.stdout)
    except ValueError:
        return r.returncode, (r.stdout + r.stderr)[-200:]

u9_ledger(0)
a, b = u9_status(), u9_status("--json")
check("U9 --status: 'Everything is safe' when nothing is only here (uncleared, PC-verified, "
      "unproven and rider rows don't count)",
      a == (0, "Everything is safe") and b == (0, {"safe": True, "onlyHere": 0,
                                                   "text": "Everything is safe",
                                                   "machine": HERE_MACHINE}), str([a, b]))
u9_ledger(1)
a = u9_status()
check(f"U9 ...one frame: '1 frame only on {HERE_WORDS}'", a == (0, f"1 frame only on {HERE_WORDS}"),
      str(a))
u9_ledger(2769)
lock = hold_lock(U9)
a, b = u9_status(), u9_status("--json")
check("U9 ...2,769 frames, with the thousands separator; --json gives the dict; "
      "no lock taken (one is held), exit 0",
      a == (0, f"2,769 frames only on {HERE_WORDS}")
      and b == (0, {"safe": False, "onlyHere": 2769, "text": f"2,769 frames only on {HERE_WORDS}",
                    "machine": HERE_MACHINE}) and os.path.isfile(lock), str([a, b]))
os.remove(lock)
FORCE = """
out = []
for win in (True, False):
    m.IS_WINDOWS, m.IS_MAC = win, not win
    m.PLATFORM, m.MACHINE_LABEL = ('windows', 'PC') if win else ('mac', 'Mac')
    out.append(m.status_summary(m.State()))
print(json.dumps(out))
"""
many = probe(U9.env, FORCE)
os.makedirs(os.path.join(U9.archive, "S50P"))        # a reachable archive, nothing to ship
r = U9.run("--ship")
u9_ledger(1)
one = probe(U9.env, FORCE)
both = (one if isinstance(one, list) else [one]) + (many if isinstance(many, list) else [many])
check("U9 the platform forced in-process: '1 frame only on this PC', '2,769 frames only on "
      "this PC', machine PC (and the Mac's wording forced the other way)",
      [(x.get("text"), x.get("machine")) for x in both]
      == [("1 frame only on this PC", "PC"), ("1 frame only on the Mac", "Mac"),
          ("2,769 frames only on this PC", "PC"), ("2,769 frames only on the Mac", "Mac")],
      json.dumps(both)[:400])
check("U9 the ship summary line is unchanged (2769, no separator), the same count as --status",
      "✓ Shipped 0 file(s). Problems: 0. Frames cleared from a camera and not yet "
      "verified on the archive: 2769." in r.stdout.splitlines()
      and isinstance(b[1], dict) and b[1].get("onlyHere") == 2769, r.stdout[-400:])
# never "safe" when it can't tell: no ledger yet, an unreadable ledger, and the
# .bak recovery warning never mixed into --json (the app parses it)
U9n = teh.Env("U9n", asiair=False, seestar=False)
r = U9n.run("--status")
check("U9 with no ledger yet: 'Nothing imported yet', not 'Everything is safe'",
      r.returncode == 0 and r.stdout.strip() == "Nothing imported yet", (r.stdout + r.stderr)[-200:])
with open(os.path.join(U9.state, "ledger.json"), "w") as f:
    f.write("{not json")
shutil.copy(os.path.join(U9.state, "ledger.json"), os.path.join(U9.state, "ledger.json.bak"))
a, b = u9_status(), u9_status("--json")
check("U9 ledger and .bak unreadable: 'Status unknown: the ledger can't be read', safe false, "
      "and --json is still pure JSON",
      a[0] == 0 and a[1].splitlines()[-1] == "Status unknown: the ledger can't be read"
      and b[0] == 0 and isinstance(b[1], dict) and b[1].get("safe") is False
      and b[1].get("onlyHere") is None, str([a, b]))
u9_ledger(1)
shutil.copy(os.path.join(U9.state, "ledger.json"), os.path.join(U9.state, "ledger.json.bak"))
with open(os.path.join(U9.state, "ledger.json"), "w") as f:
    f.write("{not json")
r = U9.run("--status", "--json")
try:
    rec = json.loads(r.stdout)
except ValueError:
    rec = None
check("U9 recovering from ledger.json.bak: the warning goes to stderr, --json stays parseable",
      isinstance(rec, dict) and rec.get("onlyHere") == 1 and "ledger.json.bak" in r.stderr,
      (r.stdout + " | " + r.stderr)[-300:])

# U11 — a frozen app is never re-launched as "python -X utf8"
U11 = teh.Env("U11", asiair=False, seestar=False)
got = probe(dict(U11.env, PYTHONUTF8="0"), """
import subprocess
class _Spawned(Exception):
    pass
def _popen(*a, **k):
    raise _Spawned()
subprocess.Popen = _popen
m.IS_WINDOWS = True                  # the only platform that re-launches
out = {'utf8': sys.flags.utf8_mode}
for frozen in (False, True):
    if frozen:
        sys.frozen = True
    try:
        m._platform_bootstrap(sys.argv[1])
        out[str(frozen)] = 'no relaunch'
    except _Spawned:
        out[str(frozen)] = 'relaunched'
print(json.dumps(out))
""")
check("U11 with sys.frozen set, _platform_bootstrap never re-launches "
      "(Windows forced, UTF-8 mode off; without sys.frozen it does)",
      got == {"utf8": 0, "False": "relaunched", "True": "no relaunch"}, json.dumps(got))

# ═══════════════ CHAIN AP: an astropy that won't load (1.5.4) ═══════════════
print("\n── Chain AP: an astropy that won't load says why, and stops only the job (1.5.4) ──")
# Backlog 13. A fake astropy that raises on import comes first on PYTHONPATH.
# Before 1.5.4 the engine said "astropy not installed", whatever the real
# reason, and called sys.exit, which in the panel ended the worker thread.
AP = teh.Env("AP", asiair=False, seestar=True)
AP.add_seestar_sub("M 42", "20260119-210000")
AP_WHY = "dlopen(_compiler.so): Library not loaded: libfake.dylib (a fake astropy for the test)"
ap_site = os.path.join(AP.root, "fake-astropy")
os.makedirs(os.path.join(ap_site, "astropy"))
with open(os.path.join(ap_site, "astropy", "__init__.py"), "w", encoding="utf-8") as f:
    f.write(f"raise ImportError({AP_WHY!r})\n")
ap_env = dict(AP.env, PYTHONPATH=ap_site)

def ap_command(fix, exe=sys.executable, windows=os.name == "nt"):
    """The line that installs or repairs astropy, as the engine words it for
    each platform: on Windows for PowerShell, & before the quoted python.exe."""
    return (f'  & "{exe}" -m pip install --user {fix}' if windows
            else f"  {exe} -m pip install {fix}")

AP_REPAIR = "--upgrade --force-reinstall astropy"
runs = [irun(ap_env, "--scan-only"), irun(ap_env, stdin="n\nn\nn\n")]   # the watcher's scan; an import
check("AP the CLI says why astropy won't load (the real ImportError) and how to repair it for "
      "this Python, then exits 1: no traceback, no scan result, nothing copied",
      all(x.returncode == 1 and f"ImportError: {AP_WHY}" in x.stderr
          and "To repair it, run" in x.stderr and ap_command(AP_REPAIR) in x.stderr
          and "Traceback" not in x.stdout + x.stderr
          and "ASIAIR-SCAN|COUNT" not in x.stdout for x in runs)
      and not [n for _d, _s, fs in os.walk(AP.sdest30) for n in fs],
      " | ".join(f"rc={x.returncode} {(x.stdout + x.stderr)[-250:]}" for x in runs))
AP_CODE = """
import contextlib, io
err, out = io.StringIO(), {}
with contextlib.redirect_stderr(err):
    for i in range(3):
        try:
            m.get_fits()
            out[str(i)] = 'loaded'
        except m.FitsUnavailable as e:
            out[str(i)] = [isinstance(e, SystemExit), e.code, e.why]
    try:
        out['model'] = list(m.seestar_model_ex(%r)[:2])
    except m.FitsUnavailable:
        out['model'] = 'stopped'
out['said'] = err.getvalue()
print(json.dumps(out))
""" % AP.svol
got = probe(ap_env, AP_CODE)
ap_said = str(got.get("said", "")) if isinstance(got, dict) else ""
check("AP in the engine: every FITS read stops with FitsUnavailable, a SystemExit(1) carrying "
      "the real reason, said once; the engine's own `except Exception` guards never swallow it "
      "(a Seestar is never named from its folder names instead)",
      isinstance(got, dict) and all(got.get(str(i)) == [True, 1, f"ImportError: {AP_WHY}"]
                                    for i in range(3))
      and got.get("model") == "stopped" and ap_said.count(AP_WHY) == 1
      and ap_said.count("-m pip install") == 1, json.dumps(got)[:500])
# not installed at all: this child can't see any site-packages folder
NO_SITE = "import sys; sys.path[:] = [p for p in sys.path if 'site-packages' not in p]\n"
got = probe(AP.env, AP_CODE, before=NO_SITE)
ap_said = str(got.get("said", "")) if isinstance(got, dict) else ""
check("AP astropy not installed at all: 'To install it', and the plain pip install for this "
      "Python (no --force-reinstall), in this platform's form",
      isinstance(got, dict)
      and got.get("0") == [True, 1, "ModuleNotFoundError: No module named 'astropy'"]
      and "To install it, run" in ap_said and ap_command("astropy") in ap_said
      and "--force-reinstall" not in ap_said, json.dumps(got)[:500])

# The advice as each platform words it, and the app: the platform, sys.frozen
# and sys.executable forced in-process, one case after another
AP_AS = """
import contextlib, io
out = {}
for key, win, frozen, exe in %r:
    m._fits = m._fits_error = None
    m.IS_WINDOWS, sys.executable = win, exe
    if frozen:
        sys.frozen = True
    elif hasattr(sys, 'frozen'):
        del sys.frozen
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            m.get_fits()
            out[key] = 'loaded'
        except m.FitsUnavailable as e:
            out[key] = {'how': e.how, 'said': err.getvalue()}
print(json.dumps(out))
"""
PYW = "C:\\Users\\Brett\\AppData\\Local\\Programs\\Python\\Python314\\pythonw.exe"   # the panel's
PYX = PYW[:-len("pythonw.exe")] + "python.exe"
MAC_PY = "/usr/local/bin/python3"
AS_PY = [("pythonw", True, False, PYW), ("python", True, False, PYX), ("mac", False, False, MAC_PY)]
as_py = {"broken": probe(ap_env, AP_AS % (AS_PY,)),
         "missing": probe(AP.env, AP_AS % (AS_PY,), before=NO_SITE)}

def ap_how(windows, missing):
    """The two lines the log and the install check show, for python.exe on
    Windows (never pythonw.exe) and python.org's python3 on the Mac."""
    return [("To install it, run" if missing else "To repair it, run")
            + (" this in Terminal (PowerShell):" if windows else ":"),
            ap_command("astropy" if missing else AP_REPAIR, PYX if windows else MAC_PY, windows)]

check("AP on Windows (forced in-process) the command pastes into Terminal's PowerShell: "
      "& \"…\\python.exe\" -m pip install --user …, naming python.exe even when the panel runs "
      "under pythonw.exe (no pip output there); on the Mac the command is as before",
      all(isinstance(got, dict) and isinstance(got.get(key), dict)
          and got[key]["how"] == ap_how(win, kind == "missing")
          and all(ln in got[key]["said"] for ln in got[key]["how"])
          for kind, got in as_py.items() for key, win, _frozen, _exe in AS_PY),
      json.dumps(as_py)[:900])
APP_MAC = "/Users/brett/Applications/FITs Importer App.app/Contents/MacOS/FITs Importer App"
APP_WIN = "C:\\Users\\Brett\\AppData\\Local\\FITs Importer App\\FITs Importer App.exe"
got = probe(ap_env, AP_AS % ([("mac", False, True, APP_MAC), ("windows", True, True, APP_WIN)],))
AP_REINSTALL = ["The FITS header reader built into this app is missing or damaged: "
                "reinstall FITs Importer App."]
check("AP in the app (sys.frozen forced, Mac and Windows) no pip command aimed at the app's "
      "own executable: the log says to reinstall FITs Importer App",
      isinstance(got, dict)
      and all(isinstance(got.get(k), dict) and got[k]["how"] == AP_REINSTALL
              and AP_REINSTALL[0] in got[k]["said"] and "by this app (" in got[k]["said"]
              and "pip" not in got[k]["said"] for k in ("mac", "windows")),
      json.dumps(got)[:600])

# numpy's own failure to load (on Windows, the usual "DLL load failed") wraps
# the real error in a page of advice; its first line said nothing useful
NP_CAUSE = "DLL load failed while importing _multiarray_umath: The specified module could not be found."
NP_MSG = ("\n\nIMPORTANT: PLEASE READ THIS FOR ADVICE ON HOW TO SOLVE THIS ISSUE!\n\n"
          "Importing the numpy C-extensions failed. This error can happen for\n"
          "many reasons, often due to issues with your setup or how NumPy was\n"
          "installed.\n\nWe have compiled some common reasons and troubleshooting tips at:\n\n"
          "    https://numpy.org/devdocs/user/troubleshooting-importerror.html\n\n"
          "Please note and check the following:\n\n"
          '  * The Python version is: Python 3.14 from "C:\\Python314\\pythonw.exe"\n'
          '  * The NumPy version is: "2.5.2"\n\n'
          "and make sure that they are the versions you expect.\n\n"
          f"Original error was: {NP_CAUSE}\n")
np_site = os.path.join(AP.root, "fake-astropy-numpy")
os.makedirs(os.path.join(np_site, "astropy"))
with open(os.path.join(np_site, "astropy", "__init__.py"), "w", encoding="utf-8") as f:
    f.write("import os\n"
            f"cause, msg = {NP_CAUSE!r}, {NP_MSG!r}\n"
            "if os.environ.get('AP_NUMPY_FROM') == '1':\n"
            "    try:\n"
            "        raise ImportError(cause)\n"
            "    except ImportError as exc:\n"
            "        raise ImportError(msg) from exc     # as numpy/_core/__init__.py does\n"
            "raise ImportError(msg)                      # the text alone\n")
got = probe(dict(AP.env, PYTHONPATH=np_site), """
import contextlib, io
out = {}
for style in ('1', '0'):
    os.environ['AP_NUMPY_FROM'] = style
    m._fits = m._fits_error = None
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            m.get_fits()
            out[style] = 'loaded'
        except m.FitsUnavailable as e:
            out[style] = [e.why, err.getvalue()]
print(json.dumps(out))
""")
check("AP numpy's page of advice ('IMPORTANT: PLEASE READ THIS…') is skipped: the banner's "
      "reason and the log give the line that says why (the DLL error), whether it was raised "
      "`from` that error (as numpy does) or only quotes it",
      isinstance(got, dict)
      and all(isinstance(got.get(k), list) and got[k][0] == f"ImportError: {NP_CAUSE}"
              and f"  ImportError: {NP_CAUSE}" in got[k][1] and "IMPORTANT" not in got[k][1]
              for k in ("1", "0")), json.dumps(got)[:700])

# An import checks astropy before it copies anything (1.5.4). An ASIAir's
# calibration frames go to the Library before the first header is read, so a
# broken astropy stopped the import after copying them, unrecorded (adopted
# by size alone, unverified, next time). Here a healthy import first, so
# there's a ledger to keep, then new lights and calibration frames.
APA = teh.Env("APasiair", asiair=True, seestar=False)
APA.add_light("Plan", "M 81", "0001", dt="20260501-220100")
APA.add_cal("Bias", "1.0ms", "20260430-090000")
r0 = APA.run(stdin="n\nn\nn\nn\n")
apa_ledger = os.path.join(APA.state, "ledger.json")

def apa_now():
    """Every file in the workbench and the Calibration Library, and the ledger's bytes."""
    files = sorted(os.path.relpath(os.path.join(d, n), APA.root)
                   for top in (APA.dest, APA.lib) for d, _s, fs in os.walk(top) for n in fs)
    return files, (open(apa_ledger, "rb").read() if os.path.isfile(apa_ledger) else None)

apa_before = apa_now()
for seq in ("0002", "0003"):
    APA.add_light("Plan", "M 81", seq, dt=f"20260502-22{seq[-2:]}00")
APA.add_cal("Bias", "1.0ms", "20260719-090000")
APA.add_cal("Dark", "300.0s", "20260719-091000")
APA.add_cal("Flat", "20.0ms", "20260720-090000", filt="LUltimate")
r = irun(dict(APA.env, PYTHONPATH=ap_site), stdin="n\nn\nn\nn\n")
apa_after = apa_now()
check("AP an ASIAir import checks astropy before it copies anything: exit 1 with the reason, no "
      "new file in the workbench or the Calibration Library (lights and calibration frames), "
      "and the ledger unchanged",
      r0.returncode == 0 and apa_before[1] is not None
      and any(f.startswith(os.path.join("dest", "ASIAir Calibration Library")) for f in apa_before[0])
      and r.returncode == 1 and f"ImportError: {AP_WHY}" in r.stderr and apa_after == apa_before,
      f"rc0={r0.returncode} rc={r.returncode} new="
      f"{sorted(set(apa_after[0]) - set(apa_before[0]))} ledger same: {apa_after[1] == apa_before[1]} "
      + (r.stdout + r.stderr)[-300:])
got = probe(AP.env, """
import argparse
out = {}
state = m.State()
state.new_ledger()
s = m.scan_seestar(state)                    # astropy loads: the Seestar is known
out['scanned'] = bool(s)
m._fits, m._fits_error = None, 'ImportError: gone after the scan (the test)'
args = argparse.Namespace(dry_run=False, no_checksum=False, loose_cal=False, explain_cal=False,
                          all=False, clean_source_previews=False, targets=None, verbose=False)
try:
    m.run_seestar_import(state, s, args)
    out['import'] = 'finished'
except m.FitsUnavailable as e:
    out['import'] = e.why
out['copied'] = [n for d, _s, fs in os.walk(%r) for n in fs]
print(json.dumps(out))
""" % os.path.join(AP.root, "dest"))
check("AP ...and so does a Seestar import (astropy gone after the scan): stopped before its first "
      "copy, nothing copied",
      isinstance(got, dict) and got.get("scanned") is True
      and got.get("import") == "ImportError: gone after the scan (the test)"
      and got.get("copied") == [], json.dumps(got)[:500])

# The install check loads astropy the engine's way (1.5.4). Before, it caught
# only an ImportError (anything else ended it with a traceback, skipping every
# later check), and said "pip install" for an astropy that was there but broken
APS = teh.Env("APself", asiair=False, seestar=False)
RT_WHY = "module compiled against ABI version 0x1000009 but this version of numpy is 0x2000000"
rt_site = os.path.join(APS.root, "fake-astropy")
os.makedirs(os.path.join(rt_site, "astropy"))
with open(os.path.join(rt_site, "astropy", "__init__.py"), "w", encoding="utf-8") as f:
    f.write(f"raise RuntimeError({RT_WHY!r})\n")
st = {}
for key, env in (("healthy", APS.env), ("ImportError", dict(APS.env, PYTHONPATH=ap_site)),
                 ("RuntimeError", dict(APS.env, PYTHONPATH=rt_site))):
    r = irun(env, script=os.path.join(HERE, "selftest.py"))
    st[key] = r.stdout + r.stderr

def st_says(out, why):
    """The astropy FAIL line with the real reason, then the engine's two lines;
    and the checks after it still ran, to the summary."""
    lines = [ln.strip() for ln in out.splitlines()]
    i = next((n for n, ln in enumerate(lines) if "astropy loads (reads FITS headers)" in ln), None)
    return (i is not None
            and lines[i:i + 3] == [f"FAIL  astropy loads (reads FITS headers)  — {why}",
                                   ap_how(os.name == "nt", False)[0],   # this platform's words
                                   ap_command(AP_REPAIR).strip()]       # ...for this Python
            and "Traceback" not in out and "this computer has an importer identity" in out
            and re.search(r"\d+ passed, \d+ warnings, \d+ failed", out) is not None)

check("AP the install check loads astropy the engine's way: the real reason (a RuntimeError too, "
      "which used to end it with a traceback) and the command that reinstalls it; the checks "
      "after it still run",
      "PASS  astropy loads (reads FITS headers)" in st["healthy"]
      and st_says(st["ImportError"], f"ImportError: {AP_WHY}")
      and st_says(st["RuntimeError"], f"RuntimeError: {RT_WHY}"),
      json.dumps({k: v[-600:] for k, v in st.items()})[:1500])

# ═══════════════ CHAIN SP: space on this Mac (1.5.5) ════════════════════════
print("\n── Chain SP: what on this computer is safe to delete, read-only (1.5.5) ──")
# Brett asked for a picture of what he can delete off the Mac. "Safe" means the
# PC's sweep re-hashed the archive copy (archiveVerifiedAt). Shipped-but-unchecked,
# never-shipped, edited-here and Brett's own files are always kept.
SP = teh.Env("SP", asiair=False, seestar=False)
os.makedirs(SP.state)
SP_ROWS = {}

def sp_file(root, target, day, name, size=2880, **kw):
    """A frame on disk plus its ledger row (kw can change what the ledger says)."""
    d = os.path.join(root, target, day) if day else os.path.join(root, target)
    os.makedirs(d, exist_ok=True)
    if kw.pop("on_disk", True):
        with open(os.path.join(d, name), "wb") as f:
            f.write(b"\0" * kw.pop("disk_size", size))
    kw.pop("disk_size", None)
    e = {"target": target, "displayName": target, "filename": name, "dest": kw.pop("dest", d),
         "device": "asiair", "camera": "ZWO ASI585MC Air", "origin": "import", "size": size,
         "verifiedAtImport": True}
    e.update(kw)
    SP_ROWS[f"{target}/{day}/{name}"] = e

VER = {"archiveLocation": "x", "archiveVerifiedAt": "2026-09-27T033000"}
sp_file(SP.dest, "M 31", "M 31 Day 1", "a1.fit", **VER)
sp_file(SP.dest, "M 31", "M 31 Day 1", "a2.fit", **VER)
sp_file(SP.dest, "M 31", "M 31 Day 1", "gone.fit", on_disk=False, **VER)     # already deleted
sp_file(SP.dest, "M 31", "M 31 Day 2", "b1.fit", **VER)
sp_file(SP.dest, "M 31", "M 31 Day 2", "b2.fit", archiveLocation="x")          # not yet re-checked
os.makedirs(os.path.join(SP.dest, "M 31", "WBPP"))
with open(os.path.join(SP.dest, "M 31", "WBPP", "master.xisf"), "wb") as f:   # Brett's own work
    f.write(b"\0" * 5000)
sp_file(SP.dest, "M 81", "M 81 Day 1", "c1.fit", **VER)
sp_file(SP.dest, "M 81", "M 81 Day 1", "c2.fit", **VER)
with open(os.path.join(SP.dest, "M 81", "M 81 Day 1", ".DS_Store"), "wb") as f:
    f.write(b"\0" * 10)                                                         # Finder's, not Brett's
# a frame gathered by hand into lights/ (Collect Lights) is still found, and still safe
sp_file(SP.dest, "M 81", "lights", "c3.fit", dest=os.path.join(SP.dest, "M 81", "M 81 Day 1"), **VER)
sp_file(SP.sdest30, "M 42", "M 42 Day 1", "d1.fit", device="seestar",
        camera="ZWO Seestar S30 Pro")                                           # never shipped
sp_file(SP.sdest30, "M 42", "M 42 Day 1", "d2.fit", device="seestar", camera="ZWO Seestar S30 Pro",
        disk_size=3000, **VER)                                                  # edited here
sp_file(SP.sdest30, "M 42", "M 42 Day 1", "d3.jpg", device="seestar", camera="ZWO Seestar S30 Pro",
        sourceType="sub-jpg", **VER)                                            # a rider never ships
sp_file(SP.dest, "M 45", "M 45 Day 1", "e1.fit", origin="backfill", archivePath="x", **VER)
with open(os.path.join(SP.state, "ledger.json"), "w", encoding="utf-8") as f:
    json.dump({"version": 1, "files": SP_ROWS, "calibration": {}}, f)

def sp_snapshot():
    """Every file on the workbench (both camera trees), with size and time."""
    out = {}
    for root, _d, fns in os.walk(os.path.join(SP.root, "dest")):
        for n in fns:
            p = os.path.join(root, n)
            out[p] = (os.path.getsize(p), os.path.getmtime(p))
    return out

before = sp_snapshot()
got = probe(SP.env, "sp = m.mac_space(m.State()); print(json.dumps(sp))")
tot = got.get("totals") or {}
fold = {os.path.basename(f["path"]): f for f in got.get("folders", [])} if isinstance(got, dict) else {}
check("SP totals: 6 frames safe (the PC re-checked them, one gathered into lights/), 1 waiting, "
      "2 only here (never shipped, and a preview rider), 1 edited here, 1 of Brett's own; "
      "Finder's .DS_Store, a back-catalogue row and a frame already gone don't count as here",
      [tot.get(k, {}).get("files") for k in ("safe", "waiting", "onlyHere", "changed", "yours")]
      == [6, 1, 2, 1, 1] and tot["safe"]["bytes"] == 6 * 2880 and tot["yours"]["bytes"] == 5000
      and got.get("gone") == 1 and got.get("unknown") is None, json.dumps(got)[:600])
check("SP M 81: every file checked on the archive, so the whole folder is safe; M 31: only Day 1 "
      "is safe on its own (Day 2 has an unchecked frame, WBPP is Brett's); M 42: nothing safe",
      fold.get("M 81", {}).get("wholeSafe") is True and fold["M 81"]["safeDays"] == []
      and fold.get("M 31", {}).get("wholeSafe") is False
      and [d["name"] for d in fold["M 31"]["safeDays"]] == ["M 31 Day 1"]
      and fold["M 31"]["safeDays"][0]["bytes"] == 2 * 2880
      and fold.get("M 42", {}).get("wholeSafe") is False and fold["M 42"]["safeDays"] == []
      and "M 45" not in fold, json.dumps(fold)[:600])
check("SP folders come most-safe-first (M 81 and M 31 before M 42)",
      [os.path.basename(f["path"]) for f in got.get("folders", [])][-1] == "M 42", str(list(fold)))
r = SP.run("--space")
check("SP --space says the importer never deletes, then lists the whole folder and the Day "
      "folder that are safe, with their paths; exit 0",
      r.returncode == 0 and "never deletes" in r.stdout
      and "Whole folders safe to delete:" in r.stdout
      and os.path.join(SP.dest, "M 81") in r.stdout
      and os.path.join(SP.dest, "M 31", "M 31 Day 1") in r.stdout
      and os.path.join(SP.sdest30, "M 42") not in r.stdout, (r.stdout + r.stderr)[-600:])
got_d = probe(SP.env, "p = m.generate_dashboard(m.State()); print(json.dumps(open(p, encoding='utf-8').read()))")
check("SP the dashboard carries the same figures and draws the Space card",
      isinstance(got_d, str) and '"wholeSafe": true' in got_d and 'id="spaceCard"' in got_d
      and "Safe to delete" in got_d, str(got_d)[:300])
calls = teh.os_calls(SP.root) if hasattr(teh, "os_calls") else []
check("SP read-only: no file under the workbench changed or vanished, and no OS call was made",
      sp_snapshot() == before and not calls, str(calls)[:300])
with open(os.path.join(SP.state, "ledger.json"), "w", encoding="utf-8") as f:
    f.write("{not json")
got = probe(SP.env, "sp = m.mac_space(m.State()); print(json.dumps(sp))")
r = SP.run("--space")
check("SP an unreadable ledger (no .bak): 'can't tell', nothing marked safe, in the view and in --space",
      isinstance(got, dict) and got.get("unknown") == "the ledger can't be read"
      and got.get("folders") == [] and got["totals"]["safe"]["files"] == 0
      and "Can't tell what is safe to delete" in r.stdout and "Whole folders" not in r.stdout,
      json.dumps(got)[:300] + " | " + r.stdout[-200:])

# ═══════════════ CHAIN AD: Astro Desk, the archive read-only (1.6.0) ═══════════
print("\n── Chain AD: Astro Desk lists the archive for processing, read-only (1.6.0) ──")
# Brett forgets, after weeks of cloud, what is still to process on the PC and
# where it is. The Archive tab joins the Observatory's states with the archive's
# own folders and opens them; it must never write to the archive.
AD = teh.Env("AD", asiair=False, seestar=False)
AD_ARCH = AD.archive

def ad_file(*parts, size=16):
    p = os.path.join(AD_ARCH, *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b"\0" * size)

AD_WIZ = ("ZWO Askar Scopes", "Wizard Nebula (NGC 7380)")
for _d in (1, 2, 3, 10):
    for _i in range(_d + 3 if _d < 10 else 1):
        ad_file(*AD_WIZ, f"Wizard Nebula Day {_d}", f"Light_Wizard_{_d}_{_i:03d}.fit")
ad_file(*AD_WIZ, "WBPP", "master", "masterLight_BIN-1_FILTER-LUltimate.xisf")
ad_file(*AD_WIZ, "Wizard_Nebula_Final_V2.jpg")
ad_file(*AD_WIZ, "Wizard.psd")
ad_file(*AD_WIZ, "Wizard.xosm")
ad_file(*AD_WIZ, "notes.txt")
ad_file(*AD_WIZ, "Run me.exe")
ad_file(*AD_WIZ, "_Working Files (regenerable - safe to delete)", "registered", "r_0001.xisf")
ad_file("S30P", "Iris Nebula (NGC 7023)", "NGC 7023_sub Day 1", "Light_NGC 7023_10.0s_IRCUT_20260920-220000.fit")
ad_file("S30P", "Iris Nebula (NGC 7023)", "Stacked_540_NGC 7023_10.0s_IRCUT_20260920-235959.fit")
ad_file("S30P", "_Quarantine", "odd.fit")
ad_file("S50", "Helix Nebula (NGC 7293)", "Exports", "Helix.jpg")
for _r in ("S30", "S50P"):
    os.makedirs(os.path.join(AD_ARCH, _r), exist_ok=True)
AD_DS = os.path.join(AD.root, "obs", "dataset.json")
os.makedirs(os.path.dirname(AD_DS))
with open(AD_DS, "w", encoding="utf-8") as f:
    json.dump({"generatedAt": "2026-10-02 08:00", "targets": [
        {"name": "Wizard Nebula", "codes": ["NGC 7380"], "state": "stacked",
         "programmes": [{"camera": "ASIAir", "hours": 7.5, "lights": 15, "nights": 3,
                         "lastNight": "2026-09-11", "filters": {"LUltimate": 15}, "masters": 1,
                         "path": "D:\\Astro Image Data\\ZWO Askar Scopes\\Wizard Nebula (NGC 7380)"}],
         "statusCards": [{"camera": "ASIAir", "state": "stacked", "evidence": "1 master, no final"}]},
        {"name": "Gone Nebula", "codes": [], "state": "captured",
         "programmes": [{"camera": "Seestar S50", "hours": 1, "path": "D:\\Astro Image Data\\S50\\Gone Nebula"}],
         "statusCards": []}]}, f)
AD_SIRIL = os.path.join(AD.root, "apps", "siril")
os.makedirs(os.path.dirname(AD_SIRIL))
with open(AD_SIRIL, "w") as f:
    f.write("#!/bin/sh\n")
AD.env.update({"ASTRO_OBSERVATORY_DATASET": AD_DS, "ASTRO_SIRIL_EXE": AD_SIRIL})

def ad_snapshot():
    out = {}
    for root, dirs, fns in os.walk(AD_ARCH):
        for n in dirs + fns:
            p = os.path.join(root, n)
            out[p] = (os.path.isdir(p), os.path.getsize(p) if os.path.isfile(p) else 0,
                      os.path.getmtime(p))
    return out

ad_before = ad_snapshot()
idx = probe(AD.env, "print(json.dumps(m.archive_index()))")
items = {i["rel"]: i for i in idx.get("items", [])} if isinstance(idx, dict) else {}
wiz = items.get("ZWO Askar Scopes/Wizard Nebula (NGC 7380)", {})
check("AD the index joins the Observatory's view to this archive: a D:\\ path lands on this "
      "machine's mount, with its state, evidence and hours; a folder the dataset no longer finds "
      "is flagged missing",
      idx.get("datasetFound") is True and idx.get("generatedAt") == "2026-10-02 08:00"
      and wiz.get("state") == "stacked" and wiz.get("evidence") == "1 master, no final"
      and wiz.get("hours") == 7.5 and wiz.get("exists") is True and wiz.get("root") == "ASIAir (Askar)"
      and items.get("S50/Gone Nebula", {}).get("exists") is False, json.dumps(idx)[:700])
check("AD folders the dataset doesn't know are listed from the archive itself (no state); "
      "_Quarantine and other '_' shelves are not targets",
      items.get("S30P/Iris Nebula (NGC 7023)", {}).get("state") is None
      and "S50/Helix Nebula (NGC 7293)" in items
      and not any("/_" in r for r in items), str(sorted(items)))
lst = probe(AD.env, "print(json.dumps(m.archive_folder_listing('ZWO Askar Scopes/Wizard Nebula (NGC 7380)')))")
names = lambda k: [x["name"] for x in lst.get(k, [])] if isinstance(lst, dict) else []
check("AD a target folder is sorted for processing: its nights in order (Day 10 last) with "
      "frame counts, the master, processed files, the finished picture, the working folder noted",
      [(n["name"], n["frames"]) for n in lst.get("nights", [])]
      == [("Wizard Nebula Day 1", 4), ("Wizard Nebula Day 2", 5), ("Wizard Nebula Day 3", 6),
          ("Wizard Nebula Day 10", 1)]
      and lst.get("frames") == 16 and names("masters") == ["masterLight_BIN-1_FILTER-LUltimate.xisf"]
      and sorted(names("processed")) == ["Wizard.psd", "Wizard.xosm"]
      and names("finals") == ["Wizard_Nebula_Final_V2.jpg"] and lst.get("working") is True
      and "Run me.exe" not in json.dumps(lst), json.dumps(lst)[:700])
other = probe(AD.env, "print(json.dumps([m.archive_folder_listing('S30P/Iris Nebula (NGC 7023)')['autostacks'], "
                      "[f['name'] for f in m.archive_folder_listing('S50/Helix Nebula (NGC 7293)')['finals']]]))")
check("AD a Seestar's own live stacks are counted as autostacks; a picture in an Exports folder "
      "is a finished one", other == [1, ["Helix.jpg"]], str(other))
bad = probe(AD.env, "print(json.dumps([m.archive_resolve(x) for x in "
                    "['../x', '/etc', 'C:/Windows', 'S30P/../../state', 'S30P/a:b', 7, None]] "
                    "+ [m.archive_folder_listing('../state'), m.archive_folder_listing('S30P/nope')]))")
check("AD only paths inside the archive resolve: climbing out, absolute paths, drive letters, "
      "':' streams and non-text are refused; an unknown folder lists as nothing",
      bad == [None] * 9, str(bad))
check("AD read-only: listing the archive changed nothing in it (no _verify probe either) and "
      "made no OS call",
      ad_snapshot() == ad_before and not os.path.exists(os.path.join(AD_ARCH, "_verify"))
      and not teh.os_calls(AD.root), str(teh.os_calls(AD.root))[:300])
if os.name != "nt":
    os.symlink(AD.state, os.path.join(AD_ARCH, "S30", "escape"))
    esc_ = probe(AD.env, "print(json.dumps([m.archive_resolve('S30/escape'), "
                         "m.archive_folder_listing('S30/escape')]))")
    os.remove(os.path.join(AD_ARCH, "S30", "escape"))
    check("AD a link inside the archive that points outside it is refused", esc_ == [None, None], str(esc_))
la = probe(AD.env, "print(json.dumps([m.launch_app(os.path.join(os.path.dirname(m.SIRIL_EXE), 'nope'), ['-d', 'x']), "
                   "m.launch_app(m.SIRIL_EXE, ['-d', m.ARCHIVE_MOUNT])]))")
launches = teh.os_calls(AD.root, "launch")
check("AD launch_app: a missing program is False and starts nothing; Siril is recorded (test "
      "mode) with -d and the folder, never started",
      la == [False, True] and len(launches) == 1 and launches[0].get("args") == ["-d", AD_ARCH]
      and inside(launches[0].get("exe", ""), AD.root), str(la) + str(launches))
r = AD.run("--help", extra_env={"ASTRO_SIRIL_EXE": os.path.join(tempfile.gettempdir(), "not-in-root", "siril")})
check("AD test mode refuses a Siril path outside the test root before anything runs",
      r.returncode == 3 and "ASTRO_SIRIL_EXE is outside the test root" in r.stderr, r.stderr[-300:])

# ═══════════════ CHAIN PL: the project layer, read-only (1.7) ═════════════════
print("\n── Chain PL: projects.json — what is ready to process, derived, read-only (1.7) ──")
# After the frames ship, nothing says "you captured this, now process it".
# --projects derives a status per dataset (target + scope + site) from the
# ledger(s), the PC's inventory and Final Astro Images, and writes ONE
# regenerable file. Status is derived, never typed in (spec: Project_Layer_Spec).
PL = teh.Env("PL", asiair=False, seestar=False)
PL_TODAY = "2026-10-10"
PL_SRC = os.path.dirname(SCRIPT)

# the shipped contract, copied INTO the root (test mode reads nothing outside)
PL_CON = os.path.join(PL.root, "contract")
os.makedirs(PL_CON)
for _f in ("targets.json", "scopes.json"):
    shutil.copy(os.path.join(PL_SRC, "contract", _f), PL_CON)
PL.env.update({"ASTRO_CONTRACT_DIR": PL_CON,
               "ASTRO_FINALS_DIR": os.path.join(PL.root, "finals"),
               "ASTRO_SHIP_FOLDER": "mac",    # runs as the Mac on every OS, like D7
               "ASTRO_SAMPLE_MINUTES": "0"})  # these chains use 10-second frames: the sample
NO_SAMPLE = {"ASTRO_SAMPLE_MINUTES": "0"}     # rule (chain HN) is off, so the four states show

def pl_row(target, display, night, *, scope=None, device=None, st="sub", exp=10.0,
           here=False, arch=None, sha=None):
    """A ledger row the way the import writes one: `dest` is the folder, the
    frame is `dest/filename`. here=True also puts the file on this computer."""
    fn = f"Light_{target}_{exp}s_{night.replace('-', '')}-220000.fit"
    r = {"filename": fn, "target": target, "displayName": display, "night": night,
         "sourceType": st, "exposureSeconds": exp, "size": 4,
         "sha256": sha or hashlib.sha256(fn.encode()).hexdigest()}
    if device:
        r.update(device="seestar", scope=scope)
    else:
        r.update(camera="ZWO ASI585MC Air", scope=scope)
    r["dest"] = os.path.join(PL.root, "dest", target)
    if here:
        os.makedirs(r["dest"], exist_ok=True)
        with open(os.path.join(r["dest"], fn), "wb") as f:
            f.write(b"\0\0\0\0")
    if arch:
        r["archiveLocation"] = arch
    return r

PL_LED = {"version": 1, "calibration": {}, "files": {
    # Iris on the FRA400: archived and still here, a master AND a final → done
    "i1": pl_row("NGC 7023", "NGC 7023 - Iris Nebula", "2026-09-01", st="Plan",
                 scope="Askar FRA400", exp=300.0, here=True,
                 arch="ZWO Askar Scopes\\Iris Nebula (NGC 7023)\\Iris Day 1\\i1.fit"),
    "i2": pl_row("NGC 7023", "NGC 7023 - Iris Nebula", "2026-09-20", st="Plan",
                 scope="Askar FRA400", exp=300.0,
                 arch="ZWO Askar Scopes\\Iris Nebula (NGC 7023)\\Iris Day 2\\i2.fit"),
    # Iris on the 107PHQ: same shared Askar folder, no rig on the master → in progress, shared
    "i3": pl_row("NGC 7023", "NGC 7023 - Iris Nebula", "2026-09-05", st="Live",
                 scope="Askar 107PHQ", exp=120.0,
                 arch="ZWO Askar Scopes\\Iris Nebula (NGC 7023)\\Iris Day 1\\i3.fit"),
    # M 42 on the S30 Pro: two days ago, still here, only its autostack on the archive → capturing
    "m1": pl_row("M 42", "M 42 - Orion Nebula", "2026-10-08",
                 device=True, scope="Seestar S30 Pro", here=True),
    # Wizard on the S50 Pro: 39 quiet days → ready to process; cleared from this Mac by hand
    "w1": pl_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-09-01",
                 device=True, scope="Seestar S50 Pro", sha="w1" * 32,
                 arch="S50P\\Wizard Nebula (NGC 7380)\\Wizard Day 1\\w1.fit"),
    # the quiet-period boundary: day 14 still capturing, day 15 ready
    "b1": pl_row("NGC 1499", "NGC 1499 - California Nebula", "2026-09-26",
                 device=True, scope="Seestar S50", here=True),
    "b2": pl_row("NGC 2244", "NGC 2244 - Rosette Nebula", "2026-09-25",
                 device=True, scope="Seestar S50", here=True),
    # overrides: open keeps capturing after 40 days; complete is ready inside 5
    "o1": pl_row("NGC 281", "NGC 281 - Pacman Nebula", "2026-08-31",
                 device=True, scope="Seestar S30 Pro", here=True),
    "o2": pl_row("Sh2-129", "Sh2-129 - Flying Bat Nebula", "2026-10-05",
                 device=True, scope="Seestar S30 Pro", here=True),
    # Bubble on the S30 Pro: its final sits in a folder named for the scope → done
    "u2": pl_row("NGC 7635", "NGC 7635 - Bubble Nebula", "2026-08-20",
                 device=True, scope="Seestar S30 Pro", here=True),
    # a row with the home S50 Pro's camera name: the home S50P (the Starfront unit has its own name, 1.10.0)
    "sf1": pl_row("NGC 6888", "NGC 6888 - Crescent Nebula", "2026-09-02",
                  device=True, scope="Seestar S50 Pro",
                  arch="S50P\\Crescent Nebula (NGC 6888)\\Crescent Day 1\\c1.fit"),
    # a merged ASIAir row (no night in the row: the filename's stamp is used),
    # and a baseline ASIAir row with no scope at all (warned, not counted)
    "g1": {"filename": "Light_NGC 7023_300.0s_20260910-221500.fit", "target": "NGC 7023",
           "displayName": "NGC 7023 - Iris Nebula", "sourceType": "Plan", "origin": "merged",
           "camera": "ZWO ASI585MC Air", "scope": "Askar 107PHQ", "exposureSeconds": 300.0},
    "g2": {"filename": "Light_NGC 7023_300.0s_20260911-221500.fit", "target": "NGC 7023",
           "sourceType": "Live", "origin": "baseline", "camera": "ZWO ASI585MC Air",
           "night": "2026-09-11"},
    # never lights: a stack, a jpg, a mosaic panel stack and a Milky Way frame
    "x1": {"filename": "Stacked_120_M 42.fit", "target": "M 42", "device": "seestar",
           "scope": "Seestar S30 Pro", "sourceType": "stack", "night": "2026-10-08"},
    "x2": {"filename": "M 42.jpg", "target": "M 42", "device": "seestar",
           "scope": "Seestar S30 Pro", "sourceType": "sub-jpg", "night": "2026-10-08"},
    "x3": {"filename": "M 42_mosaic_pt1.fit", "target": "M 42", "device": "seestar",
           "scope": "Seestar S30 Pro", "sourceType": "panel", "night": "2026-10-08"},
    "x4": {"filename": "Light_MW_10.0s_20261008-221500.fit", "target": "MilkyWay",
           "device": "seestar", "scope": "Seestar S30 Pro", "sourceType": "mw",
           "night": "2026-10-08"},
    # names the contract doesn't know, and one that names several objects
    "u1": pl_row("Nannys Favourite", "Nannys Favourite", "2026-09-02",
                 device=True, scope="Seestar S30 Pro", here=True),
    "u3": pl_row("Leo Triplet", "Leo Triplet (M 65, M 66, NGC 3628)", "2026-03-02",
                 device=True, scope="Seestar S30 Pro", here=True),
}}
os.makedirs(PL.state, exist_ok=True)
with open(os.path.join(PL.state, "ledger.json"), "w") as f:
    json.dump(PL_LED, f)
with open(os.path.join(PL.state, "capture-state.json"), "w") as f:
    json.dump({"datasets": {"NGC281|S30P|Shinfield": "open",
                            "Sh2-129|S30P|Shinfield": "complete",
                            "M42|S30P|Shinfield": "sideways"}}, f)   # junk value ignored

# the PC's inventory: a plain master for Iris (shared folder), an autostack
# for M 42, a rig-tagged master in the Wizard's Askar folder, and a master
# for the Wizard in a second, renamed folder of the same target
PL_PC = os.path.join(PL.archive, "_verify", "pc")
os.makedirs(PL_PC)
def pl_inv_row(rel, root, folder):
    return {"schema": "inventory-row/1", "relpath": rel, "camera": root,
            "target": folder, "size": 1, "mtimeNs": 1, "kind": "light", "retired": False}
with open(os.path.join(PL_PC, "inventory-E-20261009T000000Z.jsonl"), "w") as f:
    for r in [pl_inv_row("ZWO Askar Scopes/Iris Nebula (NGC 7023)/processed/master_integration.fit",
                         "ZWO Askar Scopes", "Iris Nebula (NGC 7023)"),
              pl_inv_row("S30P/Orion Nebula (M 42)/Stacked_120_M 42.fit",
                         "S30P", "Orion Nebula (M 42)"),
              pl_inv_row("ZWO Askar Scopes/Wizard Nebula (NGC 7380)/masterLight_107PHQ.fit",
                         "ZWO Askar Scopes", "Wizard Nebula (NGC 7380)"),
              pl_inv_row("S30P/NGC 7635 - Bubble/WBPP/master/masterLight.xisf",
                         "S30P", "NGC 7635 - Bubble")]:
        f.write(json.dumps(r) + "\n")
    f.write("this line is not JSON\n")
with open(os.path.join(PL_PC, "inventory-E.status.json"), "w") as f:
    json.dump({"schema": "inventory-status/1", "generation": "20261009T000000Z"}, f)
# finals: Iris finished on the FRA400 (named rig, named scope-root folder); the
# Bubble in a folder named for its scope; a loose Iris picture that names no
# scope (two Iris datasets: it marks neither); a Crescent one (one dataset: done)
os.makedirs(os.path.join(PL.root, "finals", "ZWO Askar Scopes"))
os.makedirs(os.path.join(PL.root, "finals", "Seestar S30 Pro"))
for _p in (("ZWO Askar Scopes", "NGC7023_Iris_Nebula__2026-10_FRA400.jpg"),
           ("Seestar S30 Pro", "NGC7635_Bubble_Nebula.jpg"),
           ("NGC7023_Iris_loose.jpg",), ("NGC6888_Crescent_Nebula.jpg",),
           ("._NGC6888_Crescent_Nebula.jpg",)):
    with open(os.path.join(PL.root, "finals", *_p), "w") as f:
        f.write("x")

def pl_build(extra=""):
    return probe(PL.env, "st = m.State()\n"
                 f"doc = m.build_projects(st{extra}, today='{PL_TODAY}')\n"
                 "print(json.dumps(doc))\n")

def pl_ds(doc, tid, sid):
    for p in doc.get("projects", []):
        if p.get("target_id") == tid:
            for d in p.get("datasets", []):
                if d.get("scope") == sid:
                    return p, d
    return {}, {}

names = probe(PL.env, "c = m.load_contract()\n"
              "r = lambda x: (m.resolve_target(c, x)[0] or {}).get('id')\n"
              "print(json.dumps({'a': [r(x) for x in ['NGC 7380', 'NGC 7380 - Wizard Nebula', "
              "'Wizard Nebula (NGC 7380)', 'Wizard', 'M 31_1-2', 'M 31 - Andromeda Galaxy · 1-2', "
              "'Sh 2-129', 'SH2 129', 'HIP 24727', 'IC 1318A', 'IC 1318', 'LDN 1622', "
              "'Horsehead (IC 434 / B33)', 'Leo Triplet (M 65, M 66, NGC 3628)', "
              "'Reflection Nebula', 'MUSIC 42', 'the b4 crop']], "
              "'rigs': [m._rigs_in(x, c) for x in ['NGC7023_Iris_Nebula__2026-10_FRA400', "
              "'M45_Pleiades_15s_500subs', 'M31_10s_300x', 'NGC7023_FRA400_107PHQ', 'IC1396_S30Pro']],"
              "'codes': m._codes_in('NGC7023_Iris_B33_crop vdB142 IC1318A')}))\n")
check("PL names resolve as Brett writes them: codes in any spelling, display and folder "
      "forms, mosaic panels, an alias, a letter suffix, LDN; the HIP goto star maps to IC 405; "
      "a name for several objects, a generic name and a false code don't resolve",
      names.get("a") == ["NGC7380", "NGC7380", "NGC7380", "NGC7380", "M31", "M31", "Sh2-129",
                         "Sh2-129", "IC405", "IC1318A", "IC1318", "LDN1622", "IC434", None, None,
                         None, None], json.dumps(names.get("a")))
check("PL a scope in a filename is a whole word: S30Pro is the S30 Pro and never the S30, "
      "'500subs' is not the S50, and a final named for both Askars names both",
      names.get("rigs") == [["FRA400"], [], [], ["FRA400", "107PHQ"], ["S30P"]]
      and names.get("codes") == ["NGC7023", "BARNARD33", "VDB142", "IC1318A", "IC1318"],
      json.dumps([names.get("rigs"), names.get("codes")]))

pl_state0 = {f: os.path.getsize(os.path.join(PL.state, f)) for f in os.listdir(PL.state)}
doc = pl_build()
_, d_fra = pl_ds(doc, "NGC7023", "FRA400")
_, d_107 = pl_ds(doc, "NGC7023", "107PHQ")
check("PL done beats everything: the Iris FRA400 final (code + rig in the filename, in the "
      "scope's folder) makes that dataset done; its frames are both on the archive and here",
      d_fra.get("status") == "done"
      and d_fra.get("finals") == ["NGC7023_Iris_Nebula__2026-10_FRA400.jpg"]
      and d_fra.get("locations") == ["chillblast_archive", "mac"], json.dumps(d_fra))
check("PL a master with no rig in a shared Askar folder: the 107PHQ dataset is in progress "
      "and says the folder is shared; the FRA400 final and the loose Iris final never mark it "
      "done (a final that names no scope counts only for a one-dataset target)",
      d_107.get("status") == "in_progress" and "shared-folder" in (d_107.get("attribution") or [])
      and "unscoped-final" in (d_107.get("attribution") or [])
      and d_107.get("masters") == ["master_integration.fit"], json.dumps(d_107))
check("PL a merged row with no night is dated from its filename (107PHQ Iris: 2 nights); "
      "a baseline row with no scope is warned about, not counted",
      d_107.get("nights") == 2 and d_107.get("first_session") == "2026-09-05"
      and any("no scope recorded" in w for w in doc.get("warnings", [])),
      json.dumps([d_107.get("nights"), doc.get("warnings")]))
p_iris, _ = pl_ds(doc, "NGC7023", "FRA400")
check("PL the project rolls up to its least advanced dataset (Iris: in progress, not done) "
      "and is named with its code",
      p_iris.get("status") == "in_progress" and p_iris.get("to_process") is False
      and p_iris.get("name") == "Iris Nebula (NGC 7023)",
      json.dumps({k: v for k, v in p_iris.items() if k != "datasets"}))
_, d_m42 = pl_ds(doc, "M42", "S30P")
check("PL a Seestar autostack is the scope's own work, not Brett's: M 42 stays capturing, "
      "still on this Mac, with 1 frame (stack, preview, panel stack and Milky Way rows are "
      "never sessions), and its archive folder is named from the inventory",
      d_m42.get("status") == "capturing" and not d_m42.get("masters")
      and d_m42.get("locations") == ["mac"] and d_m42.get("frames") == 1
      and d_m42.get("archive_rel") == "S30P/Orion Nebula (M 42)", json.dumps(d_m42))
p_wiz, d_wiz = pl_ds(doc, "NGC7380", "S50P")
_, d_wiz_ask = pl_ds(doc, "NGC7380", "107PHQ")
check("PL 39 quiet days make the Wizard S50P ready to process (and the project says so); "
      "cleared from this Mac by hand, it is only on the archive; the rig-tagged Askar master "
      "touches no S50P dataset",
      d_wiz.get("status") == "ready_to_process" and p_wiz.get("to_process") is True
      and d_wiz.get("locations") == ["chillblast_archive"]
      and not d_wiz.get("masters") and not d_wiz_ask, json.dumps(d_wiz))
_, d_b14 = pl_ds(doc, "NGC1499", "S50")
_, d_b15 = pl_ds(doc, "NGC2237", "S50")
check("PL the quiet period boundary: 14 days without a session is still capturing, 15 is "
      "ready (and 'NGC 2244' resolves to the merged Rosette target NGC2237)",
      d_b14.get("status") == "capturing" and d_b15.get("status") == "ready_to_process",
      json.dumps([d_b14, d_b15]))
_, d_open = pl_ds(doc, "NGC281", "S30P")
_, d_comp = pl_ds(doc, "Sh2-129", "S30P")
check("PL capture_state: 'open' holds capturing through 40 quiet days, 'complete' is ready "
      "after 5, and a junk value is ignored",
      d_open.get("status") == "capturing" and d_open.get("capture_state") == "open"
      and d_comp.get("status") == "ready_to_process"
      and d_m42.get("capture_state") == "auto", json.dumps([d_open, d_comp]))
_, d_bub = pl_ds(doc, "NGC7635", "S30P")
check("PL a final in a folder named for the scope marks that scope's dataset done; a master "
      "in a renamed folder of the same target still counts as that target's",
      d_bub.get("status") == "done" and d_bub.get("finals") == ["NGC7635_Bubble_Nebula.jpg"]
      and d_bub.get("masters") == ["masterLight.xisf"]
      and d_bub.get("archive_rel") == "S30P/NGC 7635 - Bubble", json.dumps(d_bub))
_, d_sf = pl_ds(doc, "NGC6888", "S50P")
_, d_sf2 = pl_ds(doc, "NGC6888", "S50P-STARFRONT")
check("PL a row with the home S50 Pro's camera name is the home S50P at Shinfield (the Starfront "
      "entry matches only its own camera name, 1.10.0); its loose final counts because "
      "the target has one dataset, and a ._ sidecar is not a second final",
      d_sf.get("site") == "Shinfield" and d_sf.get("status") == "done" and not d_sf2
      and d_sf.get("finals") == ["NGC6888_Crescent_Nebula.jpg"], json.dumps([d_sf, d_sf2]))
check("PL two unknown names become one warning, not a crash, and neither is counted",
      any("2 unrecognised targets" in w for w in doc.get("warnings", []))
      and not pl_ds(doc, "NGC3628", "S30P")[1], json.dumps(doc.get("warnings")))
check("PL build_projects wrote nothing: the state folder is untouched and no OS call was made",
      {f: os.path.getsize(os.path.join(PL.state, f)) for f in os.listdir(PL.state)} == pl_state0
      and not teh.os_calls(PL.root), str(teh.os_calls(PL.root))[:200])

# another computer's ledger (--with-ledger): the PC's copy of the Wizard adds
# a night, repeats w1 (same bytes: never counted twice) and says the frames
# are on the PC, which this Mac can't check
PL_PC_LED = os.path.join(PL.root, "pc-ledger.json")
with open(PL_PC_LED, "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": {
        "w1-again": dict(PL_LED["files"]["w1"], dest="C:\\Astro\\S50P"),
        "w2": pl_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-09-03",
                     device=True, scope="Seestar S50 Pro")}}, f)
doc2 = pl_build(extra=f", extra_ledgers=[{PL_PC_LED!r}]")
_, d_wiz2 = pl_ds(doc2, "NGC7380", "S50P")
check("PL --with-ledger merges another computer's sessions into the same dataset: 2 nights "
      "and 2 frames (the repeated frame counted once), on the archive and 'on the PC per its "
      "ledger'",
      d_wiz2.get("nights") == 2 and d_wiz2.get("frames") == 2
      and d_wiz2.get("locations") == ["chillblast_archive", "pc-unchecked"],
      json.dumps(d_wiz2))
r_out = PL.run("--projects", "--with-ledger", os.path.join(tempfile.gettempdir(), "not-in-root", "ledger.json"))
check("PL test mode refuses a --with-ledger file outside the test root (exit 3), and writes nothing",
      r_out.returncode == 3 and not os.path.exists(os.path.join(PL.state, "projects.json")),
      r_out.stderr[-300:])

r = PL.run("--projects")
pj_path = os.path.join(PL.state, "projects.json")
with open(pj_path) as f:
    pj1 = json.load(f)
no_mirror = not os.path.exists(os.path.join(PL.mirror, "projects.json"))
probe(PL.env, "print(json.dumps(m.mirror_owner_ok(m.MIRROR_DIR, claim=True)[0]))")
r2 = PL.run("--projects")
with open(pj_path) as f:
    pj2 = json.load(f)
pj1.pop("generated_at"), pj2.pop("generated_at")
check("PL --projects writes projects.json, says the counts, and a re-run is identical apart "
      "from the timestamp; the mirror copy only once this computer has claimed its mirror",
      r.returncode == 0 and "ready to process" in r.stdout and pj1 == pj2 and no_mirror
      and os.path.isfile(os.path.join(PL.mirror, "projects.json")), r.stdout[-300:])
check("PL projects.json carries the schema, the quiet period, the night it was worked out for "
      "and its sources (the inventory the status file names)",
      pj1.get("schema") == "projects/1" and pj1.get("quiet_period_days") == 14
      and re.fullmatch(r"\d{4}-\d{2}-\d{2}", pj1.get("as_of_night", ""))
      and pj1["sources"].get("inventory") == "inventory-E-20261009T000000Z.jsonl",
      json.dumps(pj1.get("sources")))
# The archive PC has never imported: no ledger.json at all. Its --projects must
# not mistake that for a broken ledger (the real PC, 12 Oct 2026, said "can't be
# read" and listed nothing); it reads the Mac's snapshot from _verify/mac by itself.
PLp = teh.Env("PLp", asiair=False, seestar=False)
PLp_CON = os.path.join(PLp.root, "contract")
shutil.copytree(PL_CON, PLp_CON)
PLp.env.update({"ASTRO_CONTRACT_DIR": PLp_CON, "ASTRO_SHIP_FOLDER": "pc",
                "ASTRO_FINALS_DIR": os.path.join(PLp.root, "finals"), **NO_SAMPLE})
os.makedirs(os.path.join(PLp.archive, "_verify", "mac"))
with open(os.path.join(PLp.archive, "_verify", "mac", "ledger-snapshot.json"), "w") as f:
    json.dump({"schema": "ledger-snapshot/1", "machineId": "mac",
               "customNames": {"Nannys Favourite": "M 31 - Andromeda"},   # the Mac's custom name
               "files": {k: {kk: vv for kk, vv in r.items() if kk != "dest"}
                         for k, r in PL_LED["files"].items()}}, f)
r = PLp.run("--projects")
_pjp_path = os.path.join(PLp.state, "projects.json")
_pjp = json.load(open(_pjp_path)) if os.path.isfile(_pjp_path) else {}
check("PL on a computer that has never imported (no ledger.json) --projects says so, reads the "
      "other computer's ledger-snapshot.json from its _verify folder by itself, and writes the list",
      r.returncode == 0 and "no ledger yet" in (r.stdout + r.stderr)
      and "ledger-snapshot.json" in json.dumps(_pjp.get("sources", {}))
      and len(_pjp.get("projects") or []) >= 5
      and sum(1 for p in _pjp["projects"] for e in p["datasets"]) == sum(1 for p in pj1["projects"] for e in p["datasets"]) + 1
      and any(p.get("target_id") == "M31" for p in _pjp["projects"]),      # the snapshot's custom name resolved it
      (r.stdout + r.stderr)[-300:] + json.dumps(_pjp.get("sources")))
r = PLp.run("--targets-draft")
_drp = os.path.join(PLp.state, "targets-draft.json")
_dr = json.load(open(_drp)) if os.path.isfile(_drp) else {}
check("PL ...and --targets-draft there reads the same snapshot: the Mac's names, resolved with the "
      "Mac's custom names, and the unknown ones listed",
      r.returncode == 0 and any(x.get("target_id") == "NGC7023" for x in _dr.get("resolved", []))
      and any(x.get("target_id") == "M31" and x["raw"] == "Nannys Favourite" for x in _dr.get("resolved", []))
      and any(x["raw"].startswith("Leo Triplet") for x in _dr.get("unresolved", []))
      and any("ledger-snapshot.json" in str(x) for x in _dr.get("ledgers", [])),
      (r.stdout + r.stderr)[-300:] + str(_dr.get("unresolved"))[:200])
# ...and with no snapshot either, a good projects.json is never replaced by an empty one
PLq = teh.Env("PLq", asiair=False, seestar=False)
shutil.copytree(PL_CON, os.path.join(PLq.root, "contract"))
PLq.env.update({"ASTRO_CONTRACT_DIR": os.path.join(PLq.root, "contract"), "ASTRO_SHIP_FOLDER": "pc", **NO_SAMPLE})
os.makedirs(PLq.state, exist_ok=True)
with open(os.path.join(PLq.state, "projects.json"), "w") as f:
    f.write('{"schema": "projects/1", "projects": [{"keep": "me"}]}')
r = PLq.run("--projects")
check("PL ...and with no ledger and no snapshot the last good projects.json is left alone, with a reason",
      "left as it is" in (r.stdout + r.stderr)
      and json.load(open(os.path.join(PLq.state, "projects.json")))["projects"] == [{"keep": "me"}],
      (r.stdout + r.stderr)[-300:])

# ── the ten-reviewer pass, 12 Oct 2026: each fix with the input that broke it ──
def pl_pc_env(name, snapshot_files, **snap_extra):
    """A PC that never imported, with the contract and the Mac's snapshot."""
    e = teh.Env(name, asiair=False, seestar=False)
    # the shipped contract (PL_CON is gone once chain PL has cleaned up)
    shutil.copytree(PL_CON if os.path.isdir(PL_CON) else os.path.join(PL_SRC, "contract"),
                    os.path.join(e.root, "contract"))
    e.env.update({"ASTRO_CONTRACT_DIR": os.path.join(e.root, "contract"), "ASTRO_SHIP_FOLDER": "pc",
                  "ASTRO_FINALS_DIR": os.path.join(e.root, "finals"), **NO_SAMPLE})
    os.makedirs(os.path.join(e.archive, "_verify", "mac"), exist_ok=True)
    os.makedirs(e.state, exist_ok=True)
    snap = {"schema": "ledger-snapshot/1", "machine": "Mac", "machineId": "mac", "machineUid": "mac-1",
            "at": "2026-10-10T08:00:00Z", "files": snapshot_files, "customNames": {}}
    snap.update(snap_extra)
    with open(os.path.join(e.archive, "_verify", "mac", "ledger-snapshot.json"), "w") as f:
        json.dump(snap, f)
    return e

def pl_snap_row(target, display, night, sha, scope="Seestar S30 Pro", key=None, size=4, **extra):
    r = {"filename": f"Light_{target}_10.0s_{night.replace('-', '')}-220000.fit", "target": target,
         "displayName": display, "night": night, "sourceType": "sub", "exposureSeconds": 10.0,
         "size": size, "sha256": sha, "device": "seestar", "scope": scope}
    r.update(extra)
    return r

# 1. a dataset whose first copy was dropped (unknown name) and whose second copy is
#    a duplicate by bytes crashed build_projects (IndexError on an empty nights dict);
#    and the same frame with a sha on one side and none on the other was counted twice
PLd = pl_pc_env("PLd", {
    "a": pl_snap_row("Old Seestar Name", "Old Seestar Name", "2026-09-01", "aa" * 32),
    "b": pl_snap_row("NGC 7023", "NGC 7023 - Iris Nebula", "2026-09-01", "aa" * 32),
    "S30P/M 27/x1.fit": pl_snap_row("M 27", "M 27 - Dumbbell", "2026-09-02", "bb" * 32, size=7),
    "S30P/M 27/x1.fit|cam=ZWO Seestar S30 Pro": pl_snap_row("M 27", "M 27 - Dumbbell", "2026-09-02", None, size=7),
    "junk1": {"filename": "Light_M 42_10.0s_20260903-220000.fit", "target": "M 42", "night": "2026-09-03",
              "sourceType": ["sub"], "size": [4], "device": "seestar", "scope": "Seestar S30 Pro"},
    "junk2": pl_snap_row("M 42", "M 42 - Orion", "2026-09-03", "cc" * 32, exposureSeconds=float("inf")),
    "junk3": pl_snap_row("M 42", "M 42 - Orion", "2026-09-03", "dd" * 32, exposureSeconds=10 ** 400),
    "junk4": pl_snap_row("M 42", "M 42 - Orion", "2026-09-03", "ee" * 32, size="four"),
}, customNames=["not", "a", "dict"])
r = PLd.run("--projects")
_pjd = json.load(open(os.path.join(PLd.state, "projects.json"))) if os.path.isfile(os.path.join(PLd.state, "projects.json")) else {}
_, _iris = pl_ds(_pjd, "NGC7023", "S30P")
_, _m27 = pl_ds(_pjd, "M27", "S30P")
_, _m42 = pl_ds(_pjd, "M42", "S30P")
check("PL a frame whose first copy had an unknown name and whose second copy is the same bytes "
      "is one frame in the dataset that resolved (no crash); the same frame with and without a sha "
      "is one frame; rows that are not ledger rows (lists, inf, 10**400, 'four') are not counted and "
      "do not crash; a garbage customNames is ignored",
      r.returncode == 0 and _iris.get("frames") == 1 and _m27.get("frames") == 1
      and _m42.get("frames") == 3 and _m42.get("integration_seconds") == 10
      and any("could not be read" in w for w in _pjd.get("warnings", [])),
      f"rc={r.returncode} iris={_iris.get('frames')} m27={_m27.get('frames')} m42={_m42.get('frames')}/"
      f"{_m42.get('integration_seconds')} warn={_pjd.get('warnings')} | {(r.stdout + r.stderr)[-400:]!r}")

# 2. a snapshot a newer importer wrote is not read; a stale one is said to be stale
PLv = pl_pc_env("PLv", {"a": pl_snap_row("M 31", "M 31", "2026-09-01", "aa" * 32)}, schema="ledger-snapshot/9")
r = PLv.run("--projects")
_pjv = json.load(open(os.path.join(PLv.state, "projects.json"))) if os.path.isfile(os.path.join(PLv.state, "projects.json")) else {}
check("PL a snapshot written by a newer importer is a warning and not counted",
      r.returncode == 0 and any("newer importer" in w for w in _pjv.get("warnings", []))
      and not _pjv.get("projects") and _pjv["sources"]["snapshots"][0]["rows"] == 0,
      f"rc={r.returncode} {_pjv.get('warnings')} | {(r.stdout + r.stderr)[-300:]!r}")
PLo = pl_pc_env("PLo", {"a": pl_snap_row("M 31", "M 31", "2026-09-01", "aa" * 32)}, at="2026-09-20T08:00:00Z")
r = PLo.run("--projects")
_pjo = json.load(open(os.path.join(PLo.state, "projects.json")))
check("PL a snapshot older than 36 hours is said to be stale (its age is in sources.snapshots) and still counted",
      r.returncode == 0 and any("day(s) old" in w for w in _pjo.get("warnings", []))
      and _pjo["sources"]["snapshots"][0]["age_hours"] > 24 * 10 and len(_pjo["projects"]) == 1,
      f"{_pjo.get('warnings')} {_pjo['sources'].get('snapshots')}")

# 3. capture-state.json with a byte-order mark (PowerShell 5, Notepad) and a capitalised value
PLb = pl_pc_env("PLb", {"a": pl_snap_row("NGC 281", "NGC 281 - Pacman", "2026-08-20", "aa" * 32)})
with open(os.path.join(PLb.state, "capture-state.json"), "wb") as f:
    f.write(b"\xef\xbb\xbf" + json.dumps({"datasets": {"NGC281|S30P|Shinfield": "Open ", "NGC9999|S30P|Shinfield": "open",
                                                        "NGC281|S30|Shinfield": "maybe"}}).encode())
r = PLb.run("--projects")
_pjb = json.load(open(os.path.join(PLb.state, "projects.json")))
_, _pac = pl_ds(_pjb, "NGC281", "S30P")
check("PL capture-state.json with a BOM and 'Open ' still holds the Pacman capturing after 50 quiet days; a key "
      "for a dataset that doesn't exist and a value that isn't auto/open/complete are warnings",
      _pac.get("status") == "capturing" and _pac.get("capture_state") == "open"
      and any("NGC9999" in w for w in _pjb["warnings"]) and any("maybe" in w for w in _pjb["warnings"]),
      f"{_pac.get('status')}/{_pac.get('capture_state')} {_pjb.get('warnings')}")

# 4. calibration masters are not Brett's processing; a final names its scope as '30P' or by a
#    folder on the way; an unscoped final in the scope's own root folder marks the one dataset there
PLm = pl_pc_env("PLm", {
    "a": pl_snap_row("M 42", "M 42 - Orion", "2026-08-01", "aa" * 32),
    "b": pl_snap_row("NGC 7000", "NGC 7000 - North America", "2026-08-01", "bb" * 32),
    "c": pl_snap_row("NGC 7000", "NGC 7000 - North America", "2026-08-02", "cc" * 32, scope="Seestar S30",
                     camera="ZWO Seestar S30"),
    "d": pl_snap_row("NGC 7380", "NGC 7380 - Wizard", "2026-08-01", "dd" * 32, scope="Askar FRA400",
                     device=None, camera="ZWO ASI585MC Air", sourceType="Plan"),
    "e": pl_snap_row("NGC 7380", "NGC 7380 - Wizard", "2026-08-01", "ee" * 32),
})
_mpc = os.path.join(PLm.archive, "_verify", "pc"); os.makedirs(_mpc)
with open(os.path.join(_mpc, "inventory-E-20261010T000000Z.jsonl"), "w") as f:
    for rel, root, folder in [("S30P/Orion Nebula (M 42)/calibration/darks/masterDark_10s.fit", "S30P", "Orion Nebula (M 42)"),
                              ("S30P/Orion Nebula (M 42)/masterFlat_x.xisf", "S30P", "Orion Nebula (M 42)")]:
        f.write(json.dumps({"schema": "inventory-row/1", "relpath": rel, "camera": root, "target": folder,
                            "size": 1, "mtimeNs": 1, "kind": "light", "retired": False}) + "\n")
with open(os.path.join(_mpc, "inventory-E.status.json"), "w") as f:
    json.dump({"schema": "inventory-status/1", "generation": "20261010T000000Z"}, f)
for sub_, name in (("S30P Final Images/NGC 7000 North America", "NGC7000_NorthAmerican_Nebula_30P_August_2026.jpg"),
                   ("ZWO Askar Scopes", "NGC7380_Wizard_HOO.jpg")):
    os.makedirs(os.path.join(PLm.root, "finals", sub_), exist_ok=True)
    open(os.path.join(PLm.root, "finals", sub_, name), "wb").write(b"x")
r = PLm.run("--projects")
_pjm = json.load(open(os.path.join(PLm.state, "projects.json")))
_, _m42m = pl_ds(_pjm, "M42", "S30P"); _, _na30p = pl_ds(_pjm, "NGC7000", "S30P"); _, _na30 = pl_ds(_pjm, "NGC7000", "S30")
_, _wfra = pl_ds(_pjm, "NGC7380", "FRA400"); _, _ws30p = pl_ds(_pjm, "NGC7380", "S30P")
check("PL masterDark and masterFlat never make a dataset 'in progress'; '30P' in a final's name (and 'S30P' two "
      "folders up) marks the S30 Pro dataset done and not the S30's; a final with no scope in the Askar root folder "
      "marks the one Askar dataset done and not the S30P's",
      _m42m.get("status") == "ready_to_process" and _na30p.get("status") == "done" and _na30.get("status") != "done"
      and _wfra.get("status") == "done" and _ws30p.get("status") == "ready_to_process",
      f"m42={_m42m.get('status')} na30p={_na30p.get('status')} na30={_na30.get('status')} "
      f"wfra={_wfra.get('status')} ws30p={_ws30p.get('status')} {(r.stdout + r.stderr)[-200:]!r}")

# 5. names: an unknown letter suffix falls back to its code; long catalogue names and leading
#    zeros; the Double Cluster is one target; a generic name is nobody's; the Sadr Region is the nebula
_nm = probe(PLd.env, "c = m.load_contract()\n"
            "r = lambda x: (m.resolve_target(c, x)[0] or {}).get('id')\n"
            "print(json.dumps([r(x) for x in ['NGC 7023B', 'IC 1396A', 'Messier 31', 'NGC 0224', 'Caldwell 25', "
            "'Double Cluster', 'NGC 869/884', 'Sadr Region', 'Reflection Nebula', 'Sharpless 157', 'HIP 106890 - Elephant Trunk Nebula (mosaic)']] + c['warnings']))\n")
check("PL 'NGC 7023B' (unknown suffix) is NGC 7023, 'IC 1396A' is IC 1396, 'Messier 31' and 'NGC 0224' are M 31, "
      "'Caldwell 25' is NGC 2419, the Double Cluster is NGC 869 whichever way it is written, 'Sadr Region' is the "
      "nebula, a generic name is nobody's, and the contract loads without a warning",
      _nm == ["NGC7023", "IC1396", "M31", "M31", "NGC2419", "NGC869", "NGC869", "IC1318", None, "Sh2-157", "IC1396"],
      json.dumps(_nm))

# 6. the Mac with the share gone: a list that had the PC's half is left alone, not replaced by a Mac-only one
PLu = teh.Env("PLu", asiair=False, seestar=False)
shutil.copytree(PL_CON, os.path.join(PLu.root, "contract"))
PLu.env.update({"ASTRO_CONTRACT_DIR": os.path.join(PLu.root, "contract"), "ASTRO_SHIP_FOLDER": "mac", **NO_SAMPLE,
                "ASTRO_ARCHIVE_MOUNT": os.path.join(PLu.root, "not-mounted")})
os.makedirs(PLu.state, exist_ok=True)
with open(os.path.join(PLu.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": {"a": pl_snap_row("M 31", "M 31", "2026-09-01", "aa" * 32)}}, f)
with open(os.path.join(PLu.state, "projects.json"), "w") as f:
    json.dump({"schema": "projects/1", "projects": [{"keep": "me"}], "sources": {"snapshots": [{"rows": 9}]}}, f)
r = PLu.run("--projects")
check("PL on the Mac with the archive not mounted, a projects.json that carried the PC's record is left alone "
      "and the reason is said; --projects never asks Finder to mount",
      "wasn't read this time" in (r.stdout + r.stderr)
      and json.load(open(os.path.join(PLu.state, "projects.json")))["projects"] == [{"keep": "me"}]
      and teh.os_calls(PLu.root, "mount") == [], (r.stdout + r.stderr)[-300:])

# 7. the PC's nightly on a PC that never imported: the list is built right after the inventory,
#    the status file says which step did what, and a step that fails doesn't cost the night its list
PLn = pl_pc_env("PLn", {"a": pl_snap_row("M 31", "M 31", "2026-09-01", "aa" * 32)})
PLn.env.update(PCX)
os.makedirs(os.path.join(PLn.archive, "S30P"), exist_ok=True)
r = PLn.run("--pc-nightly", "--max-minutes", "0")
_ns = pc_json(PLn.archive, "nightly-status.json")
_pjn_path = os.path.join(PLn.state, "projects.json")
_pjn = json.load(open(_pjn_path)) if os.path.isfile(_pjn_path) else {}
check("PL --pc-nightly on a PC with no ledger builds projects.json from the Mac's snapshot right after the "
      "inventory (before the hash), writes _verify/pc/nightly-status.json with each step's result, exits 0, "
      "and creates no ledger of its own",
      r.returncode == 0 and len(_pjn.get("projects") or []) == 1 and _ns.get("ok") is True
      and list(_ns.get("steps", {}))[:3] == ["sweep", "inventory", "projects"]
      and _ns.get("projectsGeneratedAt") and not os.path.isfile(os.path.join(PLn.state, "ledger.json")),
      f"rc={r.returncode} steps={_ns.get('steps')} ok={_ns.get('ok')} n={len(_pjn.get('projects') or [])} "
      f"| {(r.stdout + r.stderr)[-300:]!r}")

# 8. --ship on a computer that never imported (the PC's scheduled 09:30 ship) says so and takes no lock
PLs = teh.Env("PLs", asiair=False, seestar=True)
os.makedirs(os.path.join(PLs.archive, "S30P"), exist_ok=True)
r = PLs.run("--ship")
check("PL --ship on a computer with no ledger says there is nothing to ship, exits 0, and never touches the archive",
      r.returncode == 0 and "nothing to ship" in r.stdout
      and not os.path.exists(os.path.join(PLs.archive, "_verify")), (r.stdout + r.stderr)[-300:])

# 9. the snapshot is one computer's: another computer's file in the same folder is never replaced;
#    an atomic write that fails leaves no temp file behind
PLw = teh.Env("PLw", asiair=False, seestar=False)
PLw.env.update({"ASTRO_SHIP_FOLDER": "mac"})
os.makedirs(os.path.join(PLw.archive, "S30P")); os.makedirs(os.path.join(PLw.archive, "_verify", "mac"))
os.makedirs(PLw.state, exist_ok=True)
with open(os.path.join(PLw.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": {"a": pl_snap_row("M 31", "M 31", "2026-09-01", "aa" * 32)}}, f)
_foreign = os.path.join(PLw.archive, "_verify", "mac", "ledger-snapshot.json")
with open(_foreign, "w") as f:
    json.dump({"schema": "ledger-snapshot/1", "machineUid": "someone-else", "machine": "Other Mac", "files": {"z": {}}}, f)
_w = probe(PLw.env, "st = m.State()\n"
           "got = m.write_ledger_snapshot(st)\n"
           "d = os.path.join(m.STATE_DIR, 'adir'); os.makedirs(d); open(os.path.join(d, 'x'), 'w').close()\n"
           "err = None\n"
           "try: m._atomic_write_json(d, {'a': 1})\n"
           "except OSError as e: err = type(e).__name__\n"
           "print(json.dumps({'got': got, 'err': err, 'tmp': [n for n in os.listdir(m.STATE_DIR) if n.endswith('.tmp')]}))\n")
check("PL the ledger snapshot never replaces another computer's, and an atomic write that fails leaves no .tmp behind",
      _w.get("got") is None and json.load(open(_foreign))["machineUid"] == "someone-else"
      and _w.get("err") and _w.get("tmp") == [], json.dumps(_w))
with open(os.path.join(PL.state, "ledger.json"), "w") as f:
    f.write("{ not json")
with open(os.path.join(PL.state, "ledger.json.bak"), "w") as f:
    f.write("{ not json either")
r3 = PL.run("--projects")
with open(pj_path) as f:
    pj3 = json.load(f)
pj3.pop("generated_at")
check("PL a ledger that can't be read leaves the last good projects.json alone",
      r3.returncode == 0 and "left as it is" in r3.stdout + r3.stderr and pj3 == pj2,
      (r3.stdout + r3.stderr)[-300:])
with open(os.path.join(PL.state, "ledger.json"), "w") as f:
    json.dump(PL_LED, f)
os.remove(os.path.join(PL.state, "ledger.json.bak"))

rd = PL.run("--targets-draft")
with open(os.path.join(PL.state, "targets-draft.json")) as f:
    draft = json.load(f)
check("PL --targets-draft resolves every known name and lists the unknown ones for Brett "
      "(with why), and never touches the contract",
      rd.returncode == 0
      and sorted(u["raw"] for u in draft["unresolved"]) == ["Leo Triplet (M 65, M 66, NGC 3628)",
                                                           "Nannys Favourite"]
      and any(x["raw"] == "NGC 7380 - Wizard Nebula" and x["target_id"] == "NGC7380"
              for x in draft["resolved"])
      and json.load(open(os.path.join(PL_CON, "targets.json")))
      == json.load(open(os.path.join(PL_SRC, "contract", "targets.json"))),
      rd.stdout[-300:])

# no inventory and no finals: warnings, never a crash, statuses still derived;
# a contract file that isn't JSON is one warning, not a crash
PL2 = teh.Env("PL2", asiair=False, seestar=False)
os.makedirs(os.path.join(PL2.root, "contract"))
for _f in ("targets.json", "scopes.json"):
    shutil.copy(os.path.join(PL_SRC, "contract", _f), os.path.join(PL2.root, "contract"))
PL2.env.update({"ASTRO_CONTRACT_DIR": os.path.join(PL2.root, "contract"), **NO_SAMPLE})
os.makedirs(PL2.state, exist_ok=True)
with open(os.path.join(PL2.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": {
        "w1": {"filename": "Light_NGC 7380_20.0s_20260901-220000.fit", "target": "NGC 7380",
               "device": "seestar", "scope": "Seestar S50 Pro", "sourceType": "sub",
               "night": "2026-09-01", "exposureSeconds": 20.0}}}, f)
doc3 = probe(PL2.env, "st = m.State()\n"
             "doc = m.build_projects(st, today='2026-10-10')\n"
             "print(json.dumps(doc))\n")
_, d3 = pl_ds(doc3, "NGC7380", "S50P")
check("PL with no inventory and no finals folder the rollup still derives Ready, and says "
      "what it could not check",
      d3.get("status") == "ready_to_process"
      and any("inventory" in w for w in doc3.get("warnings", []))
      and any("finished pictures" in w.lower() for w in doc3.get("warnings", [])),
      json.dumps(doc3.get("warnings")))
with open(os.path.join(PL2.root, "contract", "targets.json"), "w") as f:
    f.write("[1, 2, 3]")
doc4 = probe(PL2.env, "st = m.State()\n"
             "doc = m.build_projects(st, today='2026-10-10')\n"
             "print(json.dumps(doc))\n")
check("PL a contract file of the wrong shape is a warning and an empty list, not a crash",
      doc4.get("projects") == [] and any("targets.json" in w for w in doc4.get("warnings", [])),
      json.dumps(doc4.get("warnings") or doc4)[:300])
shutil.rmtree(PL2.root, ignore_errors=True)
shutil.rmtree(PL.root, ignore_errors=True)

# ═══════════════ CHAIN OB: the Observatory, fed from the same pass as projects.json ═══
print("\n── Chain OB: the Observatory page, written with projects.json, served by the panel ──")
from datetime import date as _date
_ob_n = lambda back: (_date.today() - _td(days=back)).isoformat()   # nights relative to today: the
OB_N = {"m1": _ob_n(5), "m2": _ob_n(4), "i1": _ob_n(70), "i2": _ob_n(69)}  # statuses stay the same all year
OB = pl_pc_env("OB", {
    "a1": pl_snap_row("M 31", "Andromeda Galaxy (M 31) (mosaic)", OB_N["m1"], "a1" * 32, size=1000),
    "a2": pl_snap_row("M 31", "Andromeda Galaxy (M 31) (mosaic)", OB_N["m1"], "a2" * 32, size=1000),
    "a3": pl_snap_row("M 31", "Andromeda Galaxy (M 31) (mosaic)", OB_N["m2"], "a3" * 32, size=1000, filter="LP"),
    "b1": pl_snap_row("NGC 7023", "NGC 7023 - Iris Nebula", OB_N["i1"], "b1" * 32, scope="Seestar S50",
                      exposureSeconds=20.0, archiveLocation="S50/NGC 7023 - Iris Nebula/Day 1/x.fit"),
    "b2": pl_snap_row("NGC 7023", "NGC 7023 - Iris Nebula", OB_N["i2"], "b2" * 32, scope="Seestar S50",
                      exposureSeconds=20.0),
    # the Seestar's filter sits in the filename, never in a row field
    "b3": dict(pl_snap_row("NGC 7023", "NGC 7023 - Iris Nebula", OB_N["i2"], "b3" * 32, scope="Seestar S50",
                           exposureSeconds=20.0), filename=f"Light_NGC 7023_20.0s_IRCUT_{OB_N['i2'].replace('-', '')}-221000.fit"),
    # two contract targets that share a plain name ('Spiral Galaxy'): never one on the page
    "g1": pl_snap_row("M 106", "M 106 - Spiral Galaxy", OB_N["i1"], "g1" * 32),
    "g2": pl_snap_row("NGC 2403", "NGC 2403 - Spiral Galaxy", OB_N["i1"], "g2" * 32),
    "c1": pl_snap_row("Nobody Knows", "Nobody Knows", OB_N["i2"], "c1" * 32),
    "c2": pl_snap_row("Odd <!--<script> \u2028 name", "Odd <!--<script> \u2028 name", OB_N["i2"], "c2" * 32),
}, at=_dt.now(_tz.utc).isoformat(timespec="seconds"), machine="Mac<!--<script>")   # a hostile label reaches the page
shutil.copy(os.path.join(PL_SRC, "astro-observatory.html"), os.path.join(OB.root, "astro-observatory.html"))
OB.env.update({"ASTRO_OBSERVATORY_TEMPLATE": os.path.join(OB.root, "astro-observatory.html"),
               "ASTRO_ARCHIVE_LABEL": "E:\\Astro Image Data", "ASTRO_QUIET_PERIOD_DAYS": "14"})
def ob_listing(root):
    """relpath -> sha256 of every file (folders too), so a rewrite in place shows."""
    out = {}
    for dp, dn, fn in os.walk(root):
        for d in dn:
            out[os.path.relpath(os.path.join(dp, d), root) + os.sep] = "dir"
        for f in fn:
            q = os.path.join(dp, f)
            with open(q, "rb") as fh:
                out[os.path.relpath(q, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out
def ob_dataset(path):
    html = open(path, encoding="utf-8").read()
    m = re.search(r'<script id="dataset" type="application/json">(.*?)</script>', html, re.S)
    return (json.loads(m.group(1)) if m else None), html
_strict = lambda s: json.loads(s, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))

# --projects writes projects.json AND observatory.json, from one pass
_before = ob_listing(OB.root)
r = OB.run("--projects")
_after = ob_listing(OB.root)
_changed = {k for k in set(_before) | set(_after) if _before.get(k) != _after.get(k)} - {os.path.join("state", "machine.json")}   # the identity, made on first run
_pj_rel, _oj_rel = (os.path.relpath(os.path.join(OB.state, n), OB.root) for n in ("projects.json", "observatory.json"))
_oj = json.load(open(os.path.join(OB.state, "observatory.json"))) if os.path.isfile(os.path.join(OB.state, "observatory.json")) else {}
_pj = json.load(open(os.path.join(OB.state, "projects.json"))) if os.path.isfile(os.path.join(OB.state, "projects.json")) else {}
check("OB --projects writes projects.json and observatory.json in the state folder, and changes nothing else",
      lambda: r.returncode == 0 and _changed == {_pj_rel, _oj_rel} and "observatory.json" in r.stdout
      and _oj.get("schema") == "observatory/1",
      f"rc={r.returncode} changed={sorted(_changed)} {r.stdout[-300:]}")
_tg = {x["id"]: x for x in _oj.get("targets", [])}
_m31, _iris, _m106, _n2403 = (_tg.get(k, {}) for k in ("M31", "NGC7023", "M106", "NGC2403"))
check("OB targets are keyed by the contract's id and named with their code: two 'Spiral Galaxy' "
      "entries stay two targets, each with its own position",
      lambda: _m106["name"] == "Spiral Galaxy (M 106)" and _n2403["name"] == "Spiral Galaxy (NGC 2403)"
      and _m106["ra"] != _n2403["ra"] and _oj["totals"]["targets"] == 4
      and _m31["name"] == "Andromeda Galaxy (M 31)" and "M 31" in _m31["codes"]
      and _m31["constellation"] == "Andromeda" and isinstance(_m31["ra"], float) and _m31["mosaic"] is True
      and "Nobody Knows" not in {x["name"] for x in _oj["targets"]},
      json.dumps([_m106.get("name"), _n2403.get("name"), (_oj or {}).get("totals")]))
_card = lambda tg: (tg.get("statusCards") or [{}])[0]
check("OB the statuses are the project layer's, in the page's words, with a reason, a next step and "
      "where the frames are; a frame 4 nights ago is Still capturing with its ready-from night",
      lambda: _m31["state"] == "captured" and _iris["state"] == "stacked"
      and _card(_m31)["camera"] == "Seestar S30 Pro" and _card(_iris)["camera"] == "Seestar S50"
      and _card(_iris)["action"] == "Process it" and "no new frames since" in _card(_iris)["evidence"]
      and f"({(_date.fromisoformat(_oj['asOfNight']) - _date.fromisoformat(OB_N['i2'])).days} nights)" in _card(_iris)["evidence"]
      and _card(_iris)["badges"] == ["on the archive"]
      and _card(_m31)["action"] == "Keep capturing" and "ready to process from" in _card(_m31)["evidence"]
      and _card(_m31)["readyOn"] == (_date.fromisoformat(OB_N["m2"]) + _td(days=15)).isoformat()
      and _card(_m31)["label"] == "Andromeda Galaxy (M 31) (mosaic)" and _m31["programmes"][0]["mosaic"] is True
      and _card(_m31)["lights"] == 3,
      json.dumps([_card(_m31), _card(_iris)]))
_sess = sorted((s["target"], s["camera"], s["night"], s["frames"], s["hours"]) for s in _oj.get("sessions", []))
check("OB sessions are one target, one scope, one night; filters add up to the frames (a Seestar's "
      "filter read from its filename, the rest 'unrecorded'); exposures and bytes per dataset",
      lambda: _sess == [("Andromeda Galaxy (M 31)", "Seestar S30 Pro", OB_N["m1"], 2, round(20 / 3600, 3)),
                        ("Andromeda Galaxy (M 31)", "Seestar S30 Pro", OB_N["m2"], 1, round(10 / 3600, 3)),
                        ("Iris Nebula (NGC 7023)", "Seestar S50", OB_N["i1"], 1, round(20 / 3600, 3)),
                        ("Iris Nebula (NGC 7023)", "Seestar S50", OB_N["i2"], 2, round(40 / 3600, 3)),
                        ("Spiral Galaxy (M 106)", "Seestar S30 Pro", OB_N["i1"], 1, round(10 / 3600, 3)),
                        ("Spiral Galaxy (NGC 2403)", "Seestar S30 Pro", OB_N["i1"], 1, round(10 / 3600, 3))]
      and next(s for s in _oj["sessions"] if s["night"] == OB_N["m2"] and s["target"].startswith("Andromeda"))["filters"] == {"LP": 1}
      and _m31["programmes"][0]["filters"] == {"LP": 1, "unrecorded": 2}
      and _iris["programmes"][0]["filters"] == {"IRCUT": 1, "unrecorded": 2}
      and _m31["programmes"][0]["exposures"] == {"10": 3} and _m31["programmes"][0]["bytes"] == 3000,
      json.dumps(_sess) + json.dumps([_m31.get("programmes"), _iris.get("programmes")])[:600])
_sc = {s["camera"]: s for s in _oj.get("scopes", [])}
check("OB per-scope totals carry the contract colour; the grand totals; the archive path and rel the "
      "drawer's buttons use; a dataset not on the archive says so",
      lambda: _sc["Seestar S30 Pro"]["frames"] == 5 and _sc["Seestar S30 Pro"]["colour"] == "#eda100"
      and _sc["Seestar S50"]["nights"] == 2 and _sc["Seestar S50"]["first"] == OB_N["i1"]
      and _oj["totals"]["lights"] == 8 and _oj["totals"]["nights"] == 4 and _oj["totals"]["sessions"] == 6
      and _iris["programmes"][0]["path"] == "E:\\Astro Image Data\\S50\\NGC 7023 - Iris Nebula"
      and _iris["programmes"][0]["rel"] == "S50/NGC 7023 - Iris Nebula"
      and _m31["programmes"][0]["rel"] is None and _m31["programmes"][0]["path"] == "",
      json.dumps([_sc, (_oj or {}).get("totals"), (_iris.get("programmes") or [{}])[0].get("path")]))
check("OB Data health says what was read and what was not, the unknown names are a warning, and "
      "'how the numbers add up' explains every row not counted (never a MATCH over different numbers)",
      lambda: _oj["health"][0]["severity"] == "info" and "'s record" in _oj["health"][0]["detail"]
      and "not checked here" in _oj["health"][0]["detail"]
      and any(h["severity"] == "warn" and "unrecognised targets" in h["detail"] for h in _oj["health"])
      and sum(1 for h in _oj["health"] if "snapshot is old" in h.get("title", "")) == 0
      and _oj["reconciliation"][0]["expected"] == 10 and _oj["reconciliation"][0]["computed"] == 8
      and "2 not counted: 2 names the contract doesn't know" in _oj["reconciliation"][0]["note"]
      and all(x["ok"] for x in _oj["reconciliation"]) and len(_oj["reconciliation"]) == 3
      and _oj["inputs"]["snapshot"]["rows"] == 10 and _oj["inputs"]["finals"] is False
      and _pj["sources"]["dropped"] == {"unknown_names": 2, "no_scope": 0, "no_night": 0, "unreadable": 0, "duplicates": 0}
      and all("key" in e for p in _pj["projects"] for e in p["datasets"]),
      json.dumps([(_oj or {}).get("health"), (_oj or {}).get("reconciliation"), (_pj.get("sources") or {}).get("dropped")])[:900])

# --observatory: the standalone page, and the dataset block as a browser reads it
_before = ob_listing(OB.root)
r = OB.run("--observatory")
_after = ob_listing(OB.root)
_changed = {k for k in set(_before) | set(_after) if _before.get(k) != _after.get(k)}
_obf = os.path.join(OB.state, "observatory.html")
_ds, _html = ob_dataset(_obf) if os.path.isfile(_obf) else (None, "")
check("OB --observatory writes one standalone page in the state folder and changes nothing else",
      lambda: r.returncode == 0 and _changed == {os.path.relpath(_obf, OB.root)} and "Observatory written" in r.stdout
      and _ds["totals"]["lights"] == 8, f"rc={r.returncode} changed={sorted(_changed)} {r.stdout[-300:]}")
_blob = re.search(r'<script id="dataset" type="application/json">(.*?)</script>', _html, re.S)
_blob = _blob.group(1) if _blob else ""
check("OB the dataset block can't end the script or open a comment (a hostile name from the other "
      "computer's snapshot), is strict JSON (no NaN), and __DATASET__ is gone",
      lambda: bool(_blob) and "<" not in _blob and ">" not in _blob and "&" not in _blob
      and any("Mac<!--<script>" in h["detail"] for h in _strict(_blob)["health"]) and "__DATASET__" not in _html,
      _blob[:300])
# the output path: a custom file inside the root; never the archive, a record file, or a file that isn't a page
_custom = os.path.join(OB.root, "out", "obs.html")
_outx = OB.root + "-outside.html"
_arc = os.path.join(OB.archive, "obs.html")
_rec = os.path.join(OB.state, "ledger.json")
_other = os.path.join(OB.root, "notes.txt")
open(_other, "w").write("Brett's notes")
try:
    r2 = OB.run("--observatory", _custom)
    r3 = OB.run("--observatory", _outx)
    r4 = OB.run("--observatory", extra_env={"ASTRO_OBSERVATORY_TEMPLATE": os.path.join(OB.root, "missing.html")})
    r5 = OB.run("--observatory", _arc)
    r6 = OB.run("--observatory", _rec)
    r7 = OB.run("--observatory", _other)
    r8 = OB.run("--observatory", os.path.join(OB.root, "dry.html"), "--dry-run")
    r9 = OB.run("--observatory", _custom)                       # replacing its own page is fine
    check("OB --observatory FILE writes where it is told (inside the root), replaces only an Observatory page, "
          "never writes under the archive or over a record file, refuses outside the root, honours --dry-run, "
          "and says plainly when the page template is missing",
          lambda: r2.returncode == 0 and os.path.isfile(_custom) and ob_dataset(_custom)[0]["totals"]["lights"] == 8
          and r3.returncode == 3 and "outside the test root" in (r3.stdout + r3.stderr) and not os.path.exists(_outx)
          and r4.returncode == 1 and "run the installer again" in (r4.stdout + r4.stderr)
          and r5.returncode == 0 and "inside the archive" in (r5.stdout + r5.stderr) and not os.path.exists(_arc)
          and r6.returncode == 0 and "own record files" in (r6.stdout + r6.stderr) and not os.path.exists(_rec)
          and r7.returncode == 0 and "isn't an Observatory page" in (r7.stdout + r7.stderr)
          and open(_other).read() == "Brett's notes"
          and r8.returncode == 0 and "Dry run" in r8.stdout and not os.path.exists(os.path.join(OB.root, "dry.html"))
          and r9.returncode == 0 and not any(f.endswith(".tmp") for f in os.listdir(os.path.dirname(_custom))),
          " | ".join(f"rc{i}={x.returncode} {(x.stdout + x.stderr)[-120:]!r}" for i, x in
                     enumerate((r2, r3, r4, r5, r6, r7, r8, r9), 2)))
finally:
    if os.path.exists(_outx):
        os.remove(_outx)

# every state from the facts, through build_observatory itself at a fixed night
OB2_DK = "ZWO ASI AIR/Wizard Nebula/2026-09-26 Day 1"
OB2_ASI = dict(device="asiair", camera="ZWO ASI585MC Air", scope="Askar FRA400", sourceType="Plan", dayKey=OB2_DK)
OB2 = pl_pc_env("OB2", {
    "w1": pl_snap_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-09-26", "w1" * 32, exposureSeconds=1800.0, here=True, **OB2_ASI),
    "w2": pl_snap_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-09-26", "w2" * 32, exposureSeconds=1800.0, filter="Ha", **OB2_ASI),
    "r1": pl_snap_row("NGC 2244", "NGC 2244 - Rosette Nebula", "2026-09-25", "r1" * 32, exposureSeconds=900.0,
                      dest=os.path.join(tempfile.gettempdir(), "x")),
    "p1": pl_snap_row("M 42", "M 42 - Orion Nebula", "2026-09-01", "p1" * 32,
                      archiveLocation="S30P/Orion Nebula (M 42)/Day 1/p1.fit"),
    "d1": pl_snap_row("NGC 7635", "NGC 7635 - Bubble Nebula", "2026-08-20", "d1" * 32),
    "q1": pl_snap_row("M 45", "M 45 - Pleiades", "20260815", "q1" * 32, exposureSeconds=0),   # a bare night spelling, no exposure
}, at="2026-10-01T08:00:00Z",
   calibration={"d1": {"frameType": "Dark", "filename": "Dark_1800s.fit", "linkedInto": [OB2_DK], "shipped": [OB2_DK]},
                "b1": {"frameType": "Bias", "filename": "Bias.fit", "linkedInto": [OB2_DK], "shipped": []},
                "f1": {"frameType": "Flat", "filename": "Flat_1.fit", "linkedInto": ["ZWO ASI AIR/Wizard Nebula"], "shipped": []},
                "f2": {"frameType": "Flat", "filename": "Flat_2.fit", "linkedInto": ["ZWO ASI AIR/Wizard Nebula"], "shipped": []},
                "x1": {"frameType": "Flat", "filename": "Other.fit", "linkedInto": ["ZWO ASI AIR/Elsewhere/2026-09-26 Day 1"], "shipped": []}})
_pc2 = os.path.join(OB2.archive, "_verify", "pc"); os.makedirs(_pc2, exist_ok=True)
with open(os.path.join(_pc2, "inventory-E-20261009T033000Z.jsonl"), "w") as f:
    f.write(json.dumps(pl_inv_row("S30P/Orion Nebula (M 42)/WBPP/master/masterLight.xisf", "S30P", "Orion Nebula (M 42)")) + "\n")
with open(os.path.join(_pc2, "inventory-E.status.json"), "w") as f:
    json.dump({"schema": "inventory-status/1", "generation": "20261009T033000Z"}, f)
os.makedirs(os.path.join(OB2.root, "finals", "Seestar S30 Pro"))
open(os.path.join(OB2.root, "finals", "Seestar S30 Pro", "NGC7635_Bubble_Nebula.jpg"), "w").write("x")
_o = probe(OB2.env, "st = m.State()\nextra, names = m.projects_inputs(st)\n"
           f"print(json.dumps(m.build_observatory(st, extra, today='{PL_TODAY}', custom_names=names)))\n")
_by = {c: x for x in _o.get("targets", []) for c in x["codes"]}
_cd = lambda c: _by[c]["statusCards"][0]
check("OB2 all four states from the facts, with the page's actions, reasons, badges and real hours; a bare "
      "night spelling is one night; the old snapshot is one warning, not two",
      lambda: [_by[c]["state"] for c in ("NGC 7380", "NGC 2244", "M 42", "NGC 7635")] == ["captured", "stacked", "processing", "complete"]
      and _by["NGC 7380"]["cameras"] == ["Askar FRA400"]
      and [_cd(c)["action"] for c in ("NGC 7380", "NGC 2244", "M 42", "NGC 7635")]
          == ["Keep capturing", "Process it", "Finish it: process to a final", ""]
      and _cd("M 42")["evidence"].startswith("master saved: masterLight.xisf")
      and _cd("NGC 7635")["evidence"] == "finished picture NGC7635_Bubble_Nebula.jpg"
      and _cd("NGC 7380")["badges"] == ["on the Mac"] and _cd("NGC 2244")["badges"] == ["on the Mac (per its ledger)"]
      and _cd("M 42")["badges"] == ["on the archive"]
      and _by["NGC 7380"]["programmes"][0]["hours"] == 1.0 and _cd("NGC 7380")["hours"] == 1.0
      and _by["NGC 7380"]["programmes"][0]["filters"] == {"Ha": 1, "unrecorded": 1}
      and _by["M 42"]["programmes"][0]["processedFiles"] == 1 and _by["NGC 7635"]["pendingProgrammes"] == 0
      and _by["M 45"]["lastNight"] == "2026-08-15" and _by["M 45"]["statusCards"][0]["lights"] == 1
      and sum(1 for h in _o["health"] if "snapshot is old" in h.get("title", "") or "day(s) old" in h.get("detail", "")) == 1
      and _o["inputs"]["inventoryAt"] == "2026-10-09T03:30:00+00:00" and _o["inputs"]["finals"] is True
      and "Final Astro Images" in _o["health"][0]["detail"] and "archive's inventory of 9 Oct 2026" in _o["health"][0]["detail"]
      and _o["asOfNight"] == PL_TODAY and _o["quietPeriodDays"] == 14
      and all(x["ok"] for x in _o["reconciliation"]),
      json.dumps(_o)[:900] if isinstance(_o, dict) else str(_o))
_pr_cal = probe(OB2.env, "st = m.State()\nextra, names = m.projects_inputs(st)\n"
                f"d = m.build_projects(st, extra, today='{PL_TODAY}', custom_names=names)\n"
                "print(json.dumps({p['target_id']: [e.get('calibration') for e in p['datasets']] for p in d['projects']}))\n")
check("OB2 calibration follows the lights: an ASIAir session counts the darks and bias linked into its "
      "Day folder and the flats linked to the target folder above it (a mosaic's shared set), never "
      "another target's; a Seestar dataset says none of ours applies",
      lambda: _pr_cal["NGC7380"] == [{"applies": True, "mode": "tracked", "biases": 1, "darks": 1, "flats": 2, "shipped": 1,
                                      "nights_with": 1, "nights": 1, "nights_without": 0, "missing": []}]
      and _pr_cal["M42"] == [{"applies": False, "mode": "inCamera"}]
      and _pr_cal["NGC2237"][0]["applies"] is False     # the Rosette (its id is NGC 2237), a Seestar row: pl_snap_row's default device
      and next(s for s in _o["sessions"] if s["target"].startswith("Wizard"))["cal"] == {"darks": 1, "flats": 2, "biases": 1}
      and next(s for s in _o["sessions"] if s["target"].startswith("Orion"))["cal"] is None
      and _by["NGC 7380"]["programmes"][0]["calibration"]["flats"] == 2
      and "linked to its lights" not in _cd("NGC 7380")["evidence"],
      json.dumps([_pr_cal, [s for s in _o["sessions"] if s["target"].startswith("Wizard")]]))
# an ASIAir dataset with no calibration at all is flagged where it matters: when it is ready
OB2b = pl_pc_env("OB2b", {
    "n1": pl_snap_row("NGC 2244", "NGC 2244 - Rosette Nebula", "2026-08-20", "n1" * 32, exposureSeconds=300.0,
                      **dict(OB2_ASI, dayKey="ZWO ASI AIR/Rosette Nebula/2026-08-20 Day 1")),
}, at="2026-10-01T08:00:00Z")
_o2 = probe(OB2b.env, "st = m.State()\nextra, names = m.projects_inputs(st)\n"
            f"print(json.dumps(m.build_observatory(st, extra, today='{PL_TODAY}', custom_names=names)))\n")
check("OB2b a ready ASIAir dataset with no darks or flats linked says so in its reason, and the "
      "dataset's calibration names what is missing",
      lambda: "no darks or flats linked to its lights" in _o2["targets"][0]["statusCards"][0]["evidence"]
      and _o2["targets"][0]["programmes"][0]["calibration"]["missing"] == ["darks", "flats"]
      and _o2["targets"][0]["statusCards"][0]["state"] == "stacked",
      json.dumps(_o2.get("targets"))[:600])
shutil.rmtree(OB2b.root, ignore_errors=True)
shutil.rmtree(OB2.root, ignore_errors=True)

# the PC publishes its list in its own _verify folder; the Mac's panel prefers it while it is fresh
OB3 = teh.Env("OB3", asiair=False, seestar=False)      # a Mac (ASTRO_SHIP_FOLDER=mac) with its own small ledger
shutil.copytree(PL_CON if os.path.isdir(PL_CON) else os.path.join(PL_SRC, "contract"), os.path.join(OB3.root, "contract"))
OB3.env.update({"ASTRO_CONTRACT_DIR": os.path.join(OB3.root, "contract"), "ASTRO_SHIP_FOLDER": "mac", **NO_SAMPLE})
os.makedirs(OB3.state, exist_ok=True)
_ob3_day = os.path.join(OB3.env["ASIAIR_DEST"], "Wizard Nebula", "2026-09-01 Day 1")
with open(os.path.join(OB3.state, "ledger.json"), "w") as f:
    json.dump({"version": 1,
               "calibration": {"Autorun/Dark/d.fit": {"frameType": "Dark", "filename": "d.fit", "sha256": "d" * 64,
                                                      "verifiedAtImport": True, "linkedInto": ["Wizard Nebula/2026-09-01 Day 1"],
                                                      "archive": {"Wizard Nebula/2026-09-01 Day 1": {"verifiedAt": "2026-09-02T090000"}}},
                               "Autorun/Flat/f.fit": {"frameType": "Flat", "filename": "f.fit", "linkedInto": ["Wizard Nebula/2026-09-01 Day 1"]},
                               "Autorun/Flat/unlinked.fit": {"frameType": "Flat", "filename": "u.fit", "linkedInto": []}},
               "files": {"w1": {
        "filename": "Light_NGC 7380_300.0s_Bin1_gain200_20260901-220000.fit", "target": "NGC 7380", "device": "asiair",
        "camera": "ZWO ASI585MC Air", "scope": "Askar FRA400", "sourceType": "Plan", "night": "2026-09-01",
        "exposureSeconds": 300.0, "dest": _ob3_day}}}, f)
r = OB3.run("--projects")
_own = json.load(open(os.path.join(OB3.state, "projects.json")))
_pr_own = probe(OB3.env, "st = m.State()\nimport json\n"
                "print(json.dumps({'links': m._calibration_links(st.ledger), 'day': m._day_key(st.ledger['files']['w1']['dest'])}))\n")
check("OB3 this computer's own ledger: a light row's Day folder is keyed as the calibration links name "
      "it, the linked dark (its archive copy verified) and flat count, the unlinked flat does not",
      lambda: _pr_own["day"] == "Wizard Nebula/2026-09-01 Day 1"
      and set(_pr_own["links"]) == {"Autorun/Dark/d.fit", "Autorun/Flat/f.fit"}
      and _pr_own["links"]["Autorun/Dark/d.fit"]["shipped"] == ["Wizard Nebula/2026-09-01 Day 1"]
      and _own["projects"][0]["datasets"][0]["calibration"] == {"applies": True, "mode": "tracked", "biases": 0, "darks": 1,
                                                               "flats": 1, "shipped": 1, "nights_with": 1, "nights": 1,
                                                               "nights_without": 0, "missing": []},
      json.dumps([_pr_own, _own["projects"][0]["datasets"][0].get("calibration")]))
_pcdir = os.path.join(OB3.archive, "_verify", "pc"); os.makedirs(_pcdir, exist_ok=True)
_pub = dict(_own); _pub["generated_at"] = _dt.now(_tz.utc).isoformat(timespec="seconds")
_pub["projects"] = [{"target_id": "M42", "name": "Orion Nebula (M 42)", "status": "done", "to_process": False,
                     "last_captured": "2026-09-01", "integration_seconds": 100,
                     "datasets": [{"key": "M42|S30P|Shinfield", "scope": "S30P", "scope_name": "Seestar S30 Pro",
                                   "site": "Shinfield", "status": "done", "nights": 1, "frames": 1,
                                   "integration_seconds": 100, "first_session": "2026-09-01",
                                   "last_session": "2026-09-01", "locations": ["chillblast_archive"],
                                   "archive_rel": "S30P/Orion Nebula (M 42)", "finals": ["x.jpg"]}]}]
json.dump(_pub, open(os.path.join(_pcdir, "projects.json"), "w"))
_obs_pub = {"schema": "observatory/1", "generatedAtIso": _pub["generated_at"], "generatedAt": "now", "targets": [{"id": "M42"}],
            "scopes": [], "sessions": [], "totals": {}, "health": [], "reconciliation": [], "warnings": [], "sources": {}}
json.dump(_obs_pub, open(os.path.join(_pcdir, "observatory.json"), "w"))
_pr = probe(OB3.env, "a = m.load_projects(); b = m.load_projects(prefer_published=True); c = m.load_observatory(prefer_published=True)\n"
            "print(json.dumps({'own': [p['target_id'] for p in a['projects']], 'pref': [p['target_id'] for p in b['projects']],"
            " 'by': (b.get('sources') or {}).get('published_by'), 'obs': (c or {}).get('servedFrom'), 'obsT': [t['id'] for t in (c or {}).get('targets', [])]}))\n")
_old = dict(_pub); _old["generated_at"] = (_dt.now(_tz.utc) - _td(hours=72)).isoformat(timespec="seconds")
json.dump(_old, open(os.path.join(_pcdir, "projects.json"), "w"))
_pr2 = probe(OB3.env, "b = m.load_projects(prefer_published=True)\nprint(json.dumps({'pref': [p['target_id'] for p in b['projects']], 'by': (b.get('sources') or {}).get('published_by')}))\n")
check("OB3 on the Mac, the PC's published list (its own _verify/pc folder on the archive) is preferred while "
      "it is under 48 h old, and named as the PC's; an old one gives way to the Mac's own; the Observatory the same",
      lambda: _pr["own"] == ["NGC7380"] and _pr["pref"] == ["M42"] and _pr["by"] == "pc"
      and isinstance(_pr["obs"], dict) and _pr["obs"].get("machine") == "PC" and _pr["obsT"] == ["M42"]
      and _pr2["pref"] == ["NGC7380"] and _pr2["by"] is None,
      json.dumps([_pr, _pr2]))
# the PC's nightly job publishes both files (chain PC runs the job; here the publisher alone)
_pr3 = probe(OB.env, "n = m.publish_projects()\nimport os\n"
             "print(json.dumps({'n': n, 'files': sorted(os.listdir(os.path.join(m.ARCHIVE_MOUNT, '_verify', 'pc')))}))\n")
check("OB publish_projects puts projects.json and observatory.json in this computer's own _verify folder, nothing else",
      lambda: _pr3["n"] == 2 and _pr3["files"] == ["observatory.json", "projects.json"], str(_pr3))
shutil.rmtree(OB3.root, ignore_errors=True)
shutil.rmtree(OB.root, ignore_errors=True)

# ═══════════════ CHAIN IN: the installers and the suite itself (1.7.0) ════════
print("\n── Chain IN: the installers and the suite itself (1.7.0, ten-reviewer pass) ──")
IN_ROOT = tempfile.mkdtemp(prefix="v2test-IN-")
teh.make_env(IN_ROOT)
with open(os.path.join(HERE, "install-windows.ps1"), encoding="utf-8-sig") as f:
    IN_PS = f.read()
with open(os.path.join(HERE, "install-scripts.sh"), encoding="utf-8") as f:
    IN_SH = f.read()
with open(os.path.join(HERE, "com.brettjohnson.astro-ship.plist"), encoding="utf-8") as f:
    IN_PLIST = f.read()

# every contract file we ship is in shipped.sha256, so an unedited installed copy
# is updated instead of being left behind with a .new beside it
with open(os.path.join(HERE, "contract", "shipped.sha256"), encoding="utf-8") as f:
    IN_SHIPPED = {ln.split()[0].lower() for ln in f if ln.strip() and not ln.startswith("#")}
_missing = []
for _f in ("targets.json", "scopes.json"):
    with open(os.path.join(HERE, "contract", _f), "rb") as f:
        h = hashlib.sha256(f.read()).hexdigest()
    if h not in IN_SHIPPED:
        _missing.append(f"{h}  {_f}")
check("IN contract/shipped.sha256 lists the hash of every contract file in this build "
      "(add the new line when a contract file changes)", not _missing,
      "add to contract/shipped.sha256: " + "; ".join(_missing))

# the Mac installer's contract block, run on its own: new → installed; an unedited
# shipped copy → replaced (no .new); Brett's edits → kept, the new copy beside it
_cblock = owner_block(os.path.join(HERE, "install-scripts.sh"),
                      begin="# >>> contract update", end="# <<< contract update")
if os.name == "nt" or not shutil.which("bash") or not shutil.which("shasum"):
    skip("IN the Mac installer's contract update block (needs bash and shasum)")
elif _cblock is None:
    check("IN install-scripts.sh has exactly one marked contract update block", False, "no block")
else:
    src = os.path.join(IN_ROOT, "zip", "contract")
    bin_ = os.path.join(IN_ROOT, "bin", "contract")
    os.makedirs(src); os.makedirs(bin_)
    shutil.copy(os.path.join(HERE, "contract", "scopes.json"), src)
    with open(os.path.join(src, "targets.json"), "w") as f:
        f.write('{"shipped": "new"}')
    with open(os.path.join(src, "shipped.sha256"), "w") as f:
        f.write("# test list\n" + hashlib.sha256(b'{"shipped": "old"}').hexdigest() + "  targets.json\n")
    _script = os.path.join(IN_ROOT, "contract-block.sh")
    with open(_script, "w", encoding="utf-8") as f:
        f.write("#!/bin/bash\nset -euo pipefail\n"
                'success() { echo "OK $1"; }; warn() { echo "WARN $1"; }\n'
                'install_file() { cp "$1" "$2"; echo "INSTALL $(basename "$2")"; }\n'
                f"SCRIPT_DIR={shq(os.path.join(IN_ROOT, 'zip'))}\nBIN_DIR={shq(os.path.join(IN_ROOT, 'bin'))}\n"
                + "\n".join(_cblock) + "\n")
    def _run_block():
        return subprocess.run(["bash", _script], capture_output=True, text=True, timeout=60)
    r1 = _run_block()                                  # nothing installed yet
    _t = os.path.join(bin_, "targets.json")
    check("IN contract block: a first install copies both contract files, no .new",
          r1.returncode == 0 and open(_t).read() == '{"shipped": "new"}'
          and os.path.exists(os.path.join(bin_, "scopes.json")) and not os.path.exists(_t + ".new"),
          r1.stdout + r1.stderr)
    with open(_t, "w") as f:
        f.write('{"shipped": "old"}')                  # an older shipped copy, unedited
    with open(_t + ".new", "w") as f:
        f.write("stale")
    r2 = _run_block()
    check("IN contract block: an unedited older shipped copy is simply updated, and a stale .new "
          "beside it removed", r2.returncode == 0 and open(_t).read() == '{"shipped": "new"}'
          and not os.path.exists(_t + ".new") and "updated" in r2.stdout, r2.stdout + r2.stderr)
    with open(_t, "w") as f:
        f.write('{"mine": "edited by Brett"}')
    r3 = _run_block()
    check("IN contract block: Brett's edited copy is kept, the shipped one lands as .new, "
          "and the installer carries on", r3.returncode == 0
          and open(_t).read() == '{"mine": "edited by Brett"}'
          and os.path.exists(_t + ".new") and open(_t + ".new").read() == '{"shipped": "new"}'
          and "your edits" in r3.stdout, r3.stdout + r3.stderr)

# the Windows installer: what the reviews asked for, read from the script
check("IN install-windows.ps1 refuses an Administrator window unless -AllowElevated, and names "
      "the three tasks to unregister",
      "IsInRole" in IN_PS and "AllowElevated" in IN_PS
      and all(f"'{n}'" in IN_PS for n in ("BrettjoAstro FITS Importer ship", "Astro archive sweep",
                                           "Astro sync requests")))
check("IN install-windows.ps1 takes the account from WindowsIdentity, never USERDOMAIN\\USERNAME",
      "WindowsIdentity]::GetCurrent()" in IN_PS and "$env:USERDOMAIN" not in IN_PS)
check("IN install-windows.ps1 registers all four tasks (ship, sweep, tick, and the Starfront watch; the "
      "two-hourly Starfront scan task is gone since the watch runs the scan once a day) "
      "through one helper with the Unregister hint",
      IN_PS.count("Register-AstroTask ") == 4 and IN_PS.count("function Register-AstroTask") == 1
      and IN_PS.count("Register-ScheduledTask ") == 1 and "Unregister-ScheduledTask -TaskName '$name'" in IN_PS)
_sw = IN_PS.find("if ($sweepOk) {")
check("IN install-windows.ps1 sets sweep.ps1 aside only after the Python sweep task registered",
      _sw > 0 and "Rename-Item" in IN_PS[_sw:_sw + 600] and IN_PS.count("sweep.ps1.retired") == 0
      and IN_PS.count("'sweep.ps1', 'install_sweep.ps1'") == 1)
check("IN install-windows.ps1 reads contract\\shipped.sha256 and replaces only unedited shipped copies",
      "shipped.sha256" in IN_PS and "$shipped -contains $have" in IN_PS)
check("IN install-windows.ps1 cuts a stuck sync tick after 15 minutes, not 2 hours",
      "--pc-tick" in IN_PS and "ExecutionTimeLimit (New-TimeSpan -Minutes 15)" in IN_PS)
check("IN install-windows.ps1 is still UTF-8 with a BOM and CRLF",
      open(os.path.join(HERE, "install-windows.ps1"), "rb").read()[:3] == b"\xef\xbb\xbf"
      and "\r\n" in open(os.path.join(HERE, "install-windows.ps1"), newline="").read()
      and "\n" not in open(os.path.join(HERE, "install-windows.ps1"), newline="").read().replace("\r\n", ""))

# the Mac installer and the ship agent
check("IN install-scripts.sh strips the quarantine flag from the Desktop Restart button",
      "xattr -d com.apple.quarantine" in IN_SH)
check("IN install-scripts.sh reads config.json with the same Python as the owner check, and "
      "a failure there can't stop the installer (set -e)",
      '"$PYCHECK" - <<\'PY\' 2>/dev/null || true' in IN_SH and "/usr/bin/python3 - <<'PY'" not in IN_SH)
check("IN install-scripts.sh leaves the web ship agent off while the FITs Importer App is in charge",
      'if [ -n "$APP_OWNS" ]; then' in IN_SH
      and IN_SH.find('if [ -n "$APP_OWNS" ]; then') < IN_SH.find('elif [ -z "$ARCHIVE_CONFIGURED" ]; then'))
_wsh = open(os.path.join(HERE, "astro-watch.sh"), encoding="utf-8").read()
_wsh_none = _wsh[_wsh.find('if [ "$CUR" = "none" ]; then'):]
_wsh_none = _wsh_none[:_wsh_none.find("\nfi\n")]
_plist = open(os.path.join(HERE, "com.brettjohnson.astro-import.plist"), encoding="utf-8").read()
check("IN the Mac watcher keeps the panel up too (1.7.4): its no-camera branch calls "
      "ensure_panel_silently (ping, start only when silent, never a tab), and the LaunchAgent "
      "runs it at load, on /Volumes changes and every five minutes (StartInterval 300)",
      "ensure_panel_silently" in _wsh_none and "<key>WatchPaths</key>" in _plist
      and "<key>RunAtLoad</key>\n    <true/>" in _plist
      and "<key>StartInterval</key>\n    <integer>300</integer>" in _plist)
check("IN both installers say the panel is always running, the Mac installer no longer says the "
      "panel waits for the next plug-in, and the install check says the watcher starts it",
      "any time, camera or not" in IN_SH and "any time, camera or not" in IN_PS
      and "next plug-in" not in IN_SH
      and "the watcher starts it within a minute" in open(os.path.join(HERE, "selftest.py"),
                                                           encoding="utf-8").read())
check("IN the ship agent runs under caffeinate -i, from a plain bash -c, and still falls back "
      "to Apple's python3",
      "/usr/bin/caffeinate -i" in IN_PLIST and "<string>-c</string>" in IN_PLIST
      and "<string>-lc</string>" not in IN_PLIST and "P=/usr/bin/python3" in IN_PLIST)
check("IN .gitattributes keeps .ps1 and .cmd files CRLF on every clone",
      os.path.exists(os.path.join(HERE, ".gitattributes"))
      and "*.ps1 text eol=crlf" in open(os.path.join(HERE, ".gitattributes")).read()
      and "*.cmd text eol=crlf" in open(os.path.join(HERE, ".gitattributes")).read())

# the share-host probe before `open smb://`: a PC that is off answers nothing, so the
# Mac asks Finder for nothing (no "connecting" sheet, no 20-second wait)
import socket as _sock
_srv = _sock.socket(); _srv.bind(("127.0.0.1", 0)); _srv.listen(1)
_open_port = _srv.getsockname()[1]
_closed = _sock.socket(); _closed.bind(("127.0.0.1", 0)); _closed_port = _closed.getsockname()[1]; _closed.close()
_env_in = teh.make_env(IN_ROOT)
_t0 = time.time()
_pr = probe(_env_in, "print(json.dumps({"
            f"'up': m._share_host_up('smb://astro@127.0.0.1:{_open_port}/AstroImageData'),"
            f"'down': m._share_host_up('smb://astro@127.0.0.1:{_closed_port}/AstroImageData'),"
            "'bad': m._share_host_up('not a url'), 'none': m._share_host_up(None),"
            "'nohost': m._share_host_up('smb:///share')}))\n")
_took = time.time() - _t0
_srv.close()
check("IN _share_host_up: a listening host is up, a closed port, no URL or no host is down, "
      "and it answers in seconds",
      _pr.get("up") is True and _pr.get("down") is False and _pr.get("bad") is False
      and _pr.get("none") is False and _pr.get("nohost") is False and _took < 15,
      f"{_pr} took {_took:.1f}s")
check("IN _try_mount_archive asks Finder only after the probe (the probe comes first in the code)",
      "if not _share_host_up(url):" in open(SCRIPT, encoding="utf-8").read()
      and open(SCRIPT, encoding="utf-8").read().find("if not _share_host_up(url):")
      < open(SCRIPT, encoding="utf-8").read().find('subprocess.run(["open", url]'))

# a config.json saved by Notepad (UTF-8 with a byte-order mark) is read, not ignored
_cfg = os.path.join(IN_ROOT, "config.json")
with open(_cfg, "w", encoding="utf-8-sig") as f:
    json.dump({"ASTRO_QUIET_PERIOD_DAYS": 5}, f)
_pr = probe(teh.make_env(IN_ROOT, ASIAIR_CONFIG=_cfg), "print(json.dumps({'q': m.QUIET_PERIOD_DAYS}))\n")
check("IN a config.json with a byte-order mark (Notepad) is honoured", _pr.get("q") == 5, str(_pr))

# the suite's own plumbing: a check given a callable that raises is a FAIL with the
# traceback, not a crash of the whole suite (checked through a child, so this run's
# own count stays honest)
_plumb = os.path.join(IN_ROOT, "plumb.py")
with open(_plumb, "w", encoding="utf-8") as f:
    f.write("import sys, re, os\n"
            f"__file__ = {os.path.join(HERE, 'test_v2.py')!r}\n"
            f"src = open({os.path.join(HERE, 'test_v2.py')!r}, encoding='utf-8').read()\n"
            "head = src[:src.index('# ── Minimal FITS generator')]\n"
            "head = head.replace('teh.isolate_runner()', 'pass')\n"
            "exec(compile(head, 'head', 'exec'))\n"
            "check('a check that raises', lambda: 1 // 0)\n"
            "skip('something this OS cannot do')\n"
            "check('a plain pass', True)\n"
            "raise RuntimeError('the suite died here')\n")
_r = subprocess.run([sys.executable, _plumb], capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=120, cwd=HERE,
                    env=dict(os.environ, PYTHONPATH=HERE))
check("IN the suite's check() turns a raising callable into a FAIL with the traceback, counts "
      "skips, and a crash still ends in a summary that names it",
      _r.returncode == 1 and "FAIL  a check that raises" in _r.stdout and "ZeroDivisionError" in _r.stdout
      and "1 passed, 2 failed, 1 skipped" in _r.stdout and "CRASH: the suite stopped here" in _r.stdout
      and "the suite died here" in _r.stdout and "[test_v2.py:" in _r.stdout
      and _r.stdout.count("passed,") == 1,
      (_r.stdout + _r.stderr)[-1500:])
shutil.rmtree(IN_ROOT, ignore_errors=True)

# the Observatory's 1.7.2 fields: facts the page used to regex out of sentences (SPEC §6)
OB4_DK1 = "ZWO ASI AIR/Wizard Nebula/2026-09-26 Day 1"
OB4_DK2 = "ZWO ASI AIR/Wizard Nebula/2026-09-28 Day 2"
OB4_ASI = dict(device="asiair", camera="ZWO ASI585MC Air", scope="Askar FRA400", sourceType="Plan")
OB4 = pl_pc_env("OB4", {
    "w1": pl_snap_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-09-26", "w1" * 32, exposureSeconds=300.0, gain=100,
                      archiveLocation="ZWO Askar Scopes/Wizard Nebula (NGC 7380)/Wizard Nebula Day 1/w1.fit",
                      archiveVerifiedAt="2026-09-27T030000", dayKey=OB4_DK1, **OB4_ASI),
    "w2": pl_snap_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-09-26", "w2" * 32, exposureSeconds=300.0, gain=100,
                      filter="Ha", dayKey=OB4_DK1, **OB4_ASI),
    "w3": pl_snap_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-09-28", "w3" * 32, exposureSeconds=180.0, gain=200,
                      dayKey=OB4_DK2, **OB4_ASI),
    "s1": pl_snap_row("M 13", "M 13 - Hercules Cluster", "2026-08-01", "s1" * 32),      # a sample, by Brett's flag
    "m1": pl_snap_row("M 27", "M 27 - Dumbbell Nebula", "2026-08-10", "m1" * 32, exposureSeconds=0),   # no exposure recorded
    "m2": pl_snap_row("M 27", "M 27 - Dumbbell Nebula", "2026-08-10", "m2" * 32, exposureSeconds=0),
    "u1": pl_snap_row("Old Name Nobody Knows", "Old Name Nobody Knows", "2026-08-11", "u1" * 32),
    "k1": pl_snap_row("M 42", "M 42 - Orion Nebula", "2026-08-12", "k1" * 32, sourceType="stack"),   # not a light frame
}, at="2026-10-09T08:00:00Z",
   calibration={"d1": {"frameType": "Dark", "filename": "Dark_300s.fit", "linkedInto": [OB4_DK1], "shipped": [OB4_DK1],
                       "exposureSeconds": 300.0, "gain": 100, "filter": ""},
                "f1": {"frameType": "Flat", "filename": "Flat_Ha.fit", "linkedInto": [OB4_DK1], "shipped": [],
                       "exposureSeconds": 2.0, "gain": 100, "filter": "Ha"},
                "b1": {"frameType": "Bias", "filename": "Bias.fit", "linkedInto": [OB4_DK1], "shipped": [], "gain": 100}})
_pc4 = os.path.join(OB4.archive, "_verify", "pc"); os.makedirs(_pc4, exist_ok=True)
with open(os.path.join(_pc4, "inventory-E-20261009T033000Z.jsonl"), "w") as f:
    for r in [pl_inv_row("ZWO Askar Scopes/Wizard Nebula (NGC 7380)/Wizard Nebula Day 1/w1.fit", "ZWO Askar Scopes", "Wizard Nebula (NGC 7380)"),
              pl_inv_row("ZWO Askar Scopes/Wizard Nebula (NGC 7380)/Wizard Nebula Day 1/Stacked_60_x.fit", "ZWO Askar Scopes", "Wizard Nebula (NGC 7380)"),
              pl_inv_row("ZWO Askar Scopes/Wizard Nebula (NGC 7380)/Wizard Nebula Day 1/_Working Files (regenerable - safe to delete)/tmp.xisf", "ZWO Askar Scopes", "Wizard Nebula (NGC 7380)")]:
        r["size"] = 10
        f.write(json.dumps(r) + "\n")
with open(os.path.join(_pc4, "inventory-E.status.json"), "w") as f:
    json.dump({"schema": "inventory-status/1", "generation": "20261009T033000Z"}, f)
with open(os.path.join(OB4.state, "capture-state.json"), "w") as f:
    json.dump({"M13|S30P|Shinfield": "sample", "M27|S30P|Shinfield": {"state": "complete", "exposure": 10},
               "NGC7380|FRA400|Shinfield": {"state": "open"}}, f)
_o4 = probe(OB4.env, "st = m.State()\nextra, names = m.projects_inputs(st)\n"
            "m.save_scan_summary(3559, 29, camera='Seestar', failed_eject=True, elsewhere=12, "
            "target_names=['Tadpoles Nebula (IC 410)', 'Western Veil Nebula (NGC 6960)', 7, ''], elsewhere_machine='PC')\n"
            f"print(json.dumps(m.build_observatory(st, extra, today='{PL_TODAY}', custom_names=names)))\n")
_by4 = {c: x for x in _o4.get("targets", []) for c in x["codes"]}
_wiz = _by4.get("NGC 7380", {}).get("programmes", [{}])[0]
_wn = {x["night"]: x for x in _wiz.get("sessions", [])}
check("OB4 (1.7.2) every dataset carries its capture state and where it came from, Brett's sample flag "
      "keeps a quick look out of the queue, an exposure note turns unrecorded exposures into hours "
      "(marked as from the note), and the one rule for the quiet period still stands",
      lambda: _wiz.get("captureState") == "open" and _wiz.get("captureStateSource") == "capture-state.json"
      and _wiz.get("status") == "capturing" and _wiz.get("sample") is False
      and _by4["M 13"]["programmes"][0]["sample"] is True and _by4["M 13"]["programmes"][0]["status"] == "sample"
      and _by4["M 13"]["statusCards"][0]["sample"] is True
      and _by4["M 27"]["programmes"][0]["exposureOverride"] == 10 and _by4["M 27"]["programmes"][0]["hours"] == round(20 / 3600, 2)
      and _by4["M 27"]["programmes"][0]["sessions"][0]["integrationFromNote"] is True
      and _by4["M 27"]["programmes"][0]["framesWithoutExposure"] == 2
      and _by4["M 27"]["programmes"][0]["captureState"] == "complete",
      json.dumps([_wiz.get("captureState"), _wiz.get("status"), (_by4.get("M 13") or {}).get("programmes"),
                  (_by4.get("M 27") or {}).get("programmes")])[:900])
check("OB4 (1.7.2) the night panel's facts: one row per night with the morning date, gains, which computer "
      "imported it, how many copies the archive verified, the Day folder keys, the archive's Day folder with "
      "what sits in it (autostacks, working files), and the calibration linked that night in detail",
      lambda: _wn["2026-09-26"]["morning"] == "2026-09-27" and _wn["2026-09-26"]["gains"] == [100]
      and _wn["2026-09-26"]["importedOn"] == ["mac"] and _wn["2026-09-26"]["archived"] == 1
      and _wn["2026-09-26"]["dayKeys"] == [OB4_DK1]
      and _wn["2026-09-26"]["archiveDays"] == ["ZWO Askar Scopes/Wizard Nebula (NGC 7380)/Wizard Nebula Day 1"]
      and _wn["2026-09-26"]["archive"] == {"files": 3, "bytes": 30, "autostacks": 1, "autostackBytes": 10, "workingBytes": 10}
      and _wn["2026-09-26"]["calibration"] == {"darks": 1, "flats": 1, "biases": 1, "shipped": 1,
                                                "darkExposures": [300.0], "darkGains": [100], "flatFilters": ["Ha"], "biasGains": [100]}
      and _wn["2026-09-28"]["calibration"]["darks"] == 0 and _wn["2026-09-28"]["gains"] == [200]
      and "archive" not in _wn["2026-09-28"]
      and _wiz["calibration"]["mode"] == "tracked" and _wiz["calibration"]["nights_without"] == 1
      and _by4["M 13"]["programmes"][0]["calibration"] == {"applies": False, "mode": "inCamera"}
      and next(x for x in _o4["sessions"] if x["target"].startswith("Wizard") and x["night"] == "2026-09-26")["calDetail"]["flatFilters"] == ["Ha"]
      and next(x for x in _o4["sessions"] if x["target"].startswith("Wizard") and x["night"] == "2026-09-26")["morning"] == "2026-09-27",
      json.dumps(_wn)[:1200])
check("OB4 (1.7.2) the page counts facts, not sentences: what was not counted (names, frames, duplicates, rows "
      "that are not light frames), the unknown names themselves, notices with a kind and a count, the scopes "
      "in the contract's order with their kind, what the last scan left on the camera, and the local time",
      lambda: _o4["notCounted"] == {"unknownNames": {"names": 1, "frames": 1}, "noScope": 0, "noNight": 0,
                                    "unreadable": 0, "duplicates": 0, "notLightFrames": 1}
      and _o4["unknownNames"] == ["Old Name Nobody Knows"]
      and any(n["kind"] == "unknown_names" and n["count"] == 1 and n["frames"] == 1 for n in _o4["notices"])
      and all(set(n) == {"kind", "count", "frames", "text"} for n in _o4["notices"])
      and len(_o4["notices"]) == len(_o4["warnings"])
      and [x["id"] for x in _o4["scopes"]] == ["FRA400", "S30P"] and _o4["scopeOrder"] == ["FRA400", "S30P"]
      and [x["kind"] for x in _o4["scopes"]] == ["askar", "seestar"] and [x["order"] for x in _o4["scopes"]] == [1, 4]
      and _o4["pendingImport"]["files"] == 3559 and _o4["pendingImport"]["targets"] == 29
      and _o4["pendingImport"]["failedEject"] is True and _o4["pendingImport"]["camera"] == "Seestar"
      and _o4["pendingImport"]["elsewhere"] == 12 and isinstance(_o4["pendingImport"]["ageHours"], (int, float))
      and isinstance(_o4["generatedAtLocal"], str) and "T" in _o4["generatedAtLocal"]
      and all(k in _o4["reconciliation"][0]["note"] for k in ("1 not counted",)),
      json.dumps([_o4.get("notCounted"), _o4.get("unknownNames"), _o4.get("notices"), _o4.get("scopeOrder"),
                  _o4.get("pendingImport"), _o4.get("generatedAtLocal")])[:1200])
check("OB5 (1.7.5) the scan summary names the targets still on the camera (display names, strings only, at most "
      "12) and the other computer that already holds the rest, and the Observatory carries both",
      lambda: _o4["pendingImport"]["targetNames"] == ["Tadpoles Nebula (IC 410)", "Western Veil Nebula (NGC 6960)"]
      and _o4["pendingImport"]["elsewhereMachine"] == "PC",
      json.dumps(_o4.get("pendingImport"))[:400])
_o5 = probe(OB4.env, "import json, os\n"
            "p = os.path.join(m.STATE_DIR, 'last-scan.json')\n"
            "json.dump({'schema': 'scan-summary/1', 'files': 5, 'targets': 1, 'elsewhere': 0, 'camera': 'ASIAir',"
            " 'failedEject': False, 'seenAt': '2026-10-16T08:50:00+00:00', 'machine': 'Mac'}, open(p, 'w'))\n"
            "old = m.read_scan_summary()\n"
            "json.dump({'schema': 'scan-summary/1', 'files': 5, 'targets': 1, 'targetNames': 'M 31',"
            " 'elsewhereMachine': 7, 'seenAt': '2026-10-16T08:50:00+00:00'}, open(p, 'w'))\n"
            "bad = m.read_scan_summary()\n"
            "m.save_scan_summary(3559, 29, camera='Seestar', failed_eject=True, elsewhere=12, "
            "target_names=['Tadpoles Nebula (IC 410)', 'Western Veil Nebula (NGC 6960)'], elsewhere_machine='PC')\n"
            "print(json.dumps({'old': old, 'bad': bad}))\n")
check("OB5 a 1.7.2 scan summary without the new fields reads as no names and no other computer, and fields of "
      "the wrong type read the same way, never a crash",
      lambda: _o5["old"]["targetNames"] == [] and _o5["old"]["elsewhereMachine"] is None and _o5["old"]["files"] == 5
      and _o5["bad"]["targetNames"] == [] and _o5["bad"]["elsewhereMachine"] is None,
      json.dumps(_o5)[:400])
# ── Chain PH: the phone's copy of the Observatory record (1.7.6) ──────────────
PH = teh.Env("PH", asiair=False, seestar=False)
ph_dir = os.path.join(PH.root, "Mobile Documents", "iCloud~Brettjo~Astrolog", "Documents")
ph_env = dict(PH.env, ASTRO_PHONE_DIR=ph_dir, ASTRO_SHIP_FOLDER="mac")
os.makedirs(os.path.join(PH.root, "Mobile Documents"))                 # iCloud Drive is on
os.makedirs(PH.state, exist_ok=True)
_ph_doc = {"schema": "observatory/1", "generatedAtIso": "2026-10-20T03:38:00+00:00", "generatedAt": "20 Oct",
           "targets": [{"id": "M31"}], "scopes": [], "sessions": [], "totals": {}, "health": [],
           "reconciliation": [], "warnings": [], "sources": {}}
with open(os.path.join(PH.state, "observatory.json"), "w") as f:
    json.dump(_ph_doc, f)
_ph = probe(ph_env, "import json, os\n"
            "a = m.publish_phone(); b = m.publish_phone()\n"
            "p = os.path.join(m.PHONE_DIR, 'observatory.json')\n"
            "got = json.load(open(p))\n"
            "print(json.dumps({'a': a, 'b': b, 'same': got == json.load(open(os.path.join(m.STATE_DIR, 'observatory.json'))),"
            " 'files': sorted(os.listdir(m.PHONE_DIR)), 'tmp': [x for x in os.listdir(m.PHONE_DIR) if x.endswith('.tmp')]}))\n")
check("PH (1.7.6) publish_phone writes this computer's Observatory record, and only that, into the phone folder "
      "(created under Mobile Documents), atomically; a second call with the same record writes nothing",
      lambda: _ph["a"] is True and _ph["b"] is False and _ph["same"] is True
      and _ph["files"] == ["observatory.json"] and _ph["tmp"] == [], json.dumps(_ph)[:400])
_ph_pc = os.path.join(PH.archive, "_verify", "pc"); os.makedirs(_ph_pc, exist_ok=True)
_ph_pub = dict(_ph_doc); _ph_pub["generatedAtIso"] = _dt.now(_tz.utc).isoformat(timespec="seconds"); _ph_pub["targets"] = [{"id": "M42"}]
with open(os.path.join(_ph_pc, "observatory.json"), "w") as f:
    json.dump(_ph_pub, f)
_ph2 = probe(ph_env, "import json, os\n"
             "s = m.observatory_stamp()\n"
             "got = json.load(open(os.path.join(m.PHONE_DIR, 'observatory.json')))\n"
             "print(json.dumps({'stamp': s, 'ids': [t['id'] for t in got['targets']], 'from': (got.get('servedFrom') or {}).get('machine'),"
             " 'arch': sorted(os.listdir(os.path.join(m.ARCHIVE_MOUNT, '_verify', 'pc')))}))\n")
check("PH the PC's newer published copy reaches the phone through the panel's stamp check (observatory_stamp), "
      "labelled as the PC's; nothing is written on the archive",
      lambda: _ph2["stamp"] == _ph_pub["generatedAtIso"] and _ph2["ids"] == ["M42"] and _ph2["from"] == "PC"
      and _ph2["arch"] == ["observatory.json"], json.dumps(_ph2)[:400])
_ph3 = probe(dict(PH.env, ASTRO_SHIP_FOLDER="mac"), "import os\n"
             "print(json.dumps({'dir': m.PHONE_DIR, 'wrote': m.publish_phone(),"
             " 'nothing': not os.path.exists(os.path.join(m.TEST_ROOT, 'unset', 'ASTRO_PHONE_DIR'))}))\n")
_ph4 = probe(dict(ph_env, ASTRO_PHONE_DIR=os.path.join(PH.root, "no-icloud", "iCloud~Brettjo~Astrolog", "Documents")),
             "import os\nprint(json.dumps({'wrote': m.publish_phone(), 'made': os.path.exists(os.path.join(m.TEST_ROOT, 'no-icloud'))}))\n")
check("PH with no phone folder configured (the PC, or a Mac without the app) nothing is written anywhere; with "
      "iCloud Drive off (no Mobile Documents folder) nothing is created either",
      lambda: _ph3["wrote"] is False and _ph3["nothing"] is True
      and _ph4["wrote"] is False and _ph4["made"] is False, json.dumps([_ph3, _ph4])[:400])

# a sample that has a master stays a project, with a notice saying so; the scan summary is confined and read back
with open(os.path.join(_pc4, "inventory-E-20261009T033000Z.jsonl"), "a") as f:
    f.write(json.dumps(dict(pl_inv_row("S30P/Hercules Cluster (M 13)/masterLight.xisf", "S30P", "Hercules Cluster (M 13)"), size=5)) + "\n")
_o4b = probe(OB4.env, "st = m.State()\nextra, names = m.projects_inputs(st)\n"
             f"d = m.build_observatory(st, extra, today='{PL_TODAY}', custom_names=names)\n"
             "import os\n"
             "print(json.dumps({'m13': [p for t in d['targets'] if t['id'] == 'M13' for p in t['programmes']],"
             " 'notes': [n for n in d['notices'] if n['kind'] == 'capture_state_bad'],"
             " 'read': m.read_scan_summary(), 'file': sorted(os.listdir(m.STATE_DIR))}))\n")
check("OB4 (1.7.2) a sample with a master of Brett's stays a project (a notice says so) and the scan summary is "
      "one small file in the state folder that reads back as it was written",
      lambda: _o4b["m13"][0]["sample"] is False and _o4b["m13"][0]["status"] == "in_progress"
      and any("marks M13|S30P|Shinfield as a sample" in n["text"] for n in _o4b["notes"])
      and _o4b["read"]["files"] == 3559 and _o4b["read"]["targets"] == 29
      and "last-scan.json" in _o4b["file"],
      json.dumps(_o4b)[:900])
shutil.rmtree(OB4.root, ignore_errors=True)

# the review round of 17 Oct: a quick look never drives its project's state; gain travels in the
# snapshot; an unreadable row is not also "not a light frame"; a corrupt scan summary never crashes
OB4c = pl_pc_env("OB4c", {
    "a1": pl_snap_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-08-01", "a1" * 32, exposureSeconds=300.0, **OB4_ASI),
    "a2": pl_snap_row("NGC 7380", "NGC 7380 - Wizard Nebula", "2026-08-02", "a2" * 32),     # the same object on the S30P, old, a sample
    "bad": {"filename": "x.fit", "sourceType": ["not", "a", "string"], "night": "2026-08-03"},
}, at="2026-10-09T08:00:00Z")
_pc4c = os.path.join(OB4c.archive, "_verify", "pc"); os.makedirs(_pc4c, exist_ok=True)
with open(os.path.join(_pc4c, "inventory-E-20261009T033000Z.jsonl"), "w") as f:
    f.write(json.dumps(pl_inv_row("ZWO Askar Scopes/Wizard Nebula (NGC 7380)/masterLight_FRA400.xisf", "ZWO Askar Scopes", "Wizard Nebula (NGC 7380)")) + "\n")
with open(os.path.join(_pc4c, "inventory-E.status.json"), "w") as f:
    json.dump({"schema": "inventory-status/1", "generation": "20261009T033000Z"}, f)
with open(os.path.join(OB4c.state, "capture-state.json"), "w") as f:
    json.dump({"NGC7380|S30P|Shinfield": "sample"}, f)
with open(os.path.join(OB4c.state, "last-scan.json"), "w") as f:
    json.dump({"schema": "scan-summary/1", "files": "abc", "targets": None, "camera": 7, "seenAt": "garbage"}, f)
_o4c = probe(OB4c.env, "st = m.State()\nextra, names = m.projects_inputs(st)\n"
             f"d = m.build_projects(st, extra, today='{PL_TODAY}', custom_names=names)\n"
             f"o = m.build_observatory(st, extra, today='{PL_TODAY}', custom_names=names)\n"
             "print(json.dumps({'p': [(p['target_id'], p['status'], p['to_process'], [(e['scope'], e['status'], e['sample'], e['capture_state_source']) for e in p['datasets']]) for p in d['projects']],"
             " 't': [(t['id'], t['state'], t['pendingProgrammes']) for t in o['targets']], 'nc': o['notCounted'],"
             " 'pend': o['pendingImport'], 'gain': 'gain' in m._SNAPSHOT_FIELDS, 'n': len(o['notices']) == len(o['warnings'])}))\n")
check("OB4 (review) a quick look never drives its project's state or the target's (the FRA400 master makes "
      "it In progress, the S30P sample stays out of the pending count and names capture-state.json as its "
      "source); gain travels in the snapshot; an unreadable row is counted once; a corrupt last-scan.json reads "
      "as zeros, never a crash; one notice per warning",
      lambda: _o4c["p"] == [["NGC7380", "in_progress", False, [["S30P", "sample", True, "capture-state.json"], ["FRA400", "in_progress", False, "rule"]]]]
      and _o4c["t"] == [["NGC7380", "processing", 1]]
      and _o4c["nc"]["unreadable"] == 1 and _o4c["nc"]["notLightFrames"] == 0
      and _o4c["pend"]["files"] == 0 and _o4c["pend"]["camera"] is None and _o4c["pend"]["ageHours"] is None
      and _o4c["gain"] is True and _o4c["n"] is True,
      json.dumps(_o4c)[:900])
shutil.rmtree(OB4c.root, ignore_errors=True)

# ═══════════════ CHAIN HN: honest numbers (Observatory UX plan, phase 1) ═══════
print("\n── Chain HN: honest numbers — finals matched by name and scope, kept states, samples, one order ──")
# Each check guards one fix from the plan's §6. The sample rule is ON here
# (the earlier chains switch it off with ASTRO_SAMPLE_MINUTES=0).
HN_ASI = dict(device="asiair", camera="ZWO ASI585MC Air", sourceType="Plan")
def hn_rows(target, display, scope, nights, n, exp, tag, **extra):
    """n frames of exp seconds on each night, on one scope."""
    out = {}
    for i, nt in enumerate(nights):
        for j in range(n):
            out[f"{tag}{i}{j}"] = pl_snap_row(target, display, nt, hashlib.sha256(f"{tag}{i}{j}".encode()).hexdigest(),
                                              scope=scope, exposureSeconds=exp, **extra)
    return out
HN_FILES = {}
HN_FILES.update(hn_rows("M 64", "M 64 - Black Eye Galaxy", "Seestar S50", ["2026-08-01", "2026-08-02"], 2, 600.0, "be"))
HN_FILES.update(hn_rows("M 64", "M 64 - Black Eye Galaxy", "Seestar S50", ["2026-09-20"], 1, 600.0, "bn"))   # after the final
HN_FILES.update(hn_rows("M 44", "M 44 - Beehive Cluster", "Askar FRA400", ["2026-03-01"], 2, 600.0, "bh", **HN_ASI))
HN_FILES.update(hn_rows("M 81", "M 81 - Bode's Galaxy", "Askar FRA400", ["2026-02-01"], 4, 600.0, "bf", **HN_ASI))
HN_FILES.update(hn_rows("M 81", "M 81 - Bode's Galaxy", "Askar 107PHQ", ["2026-02-02"], 4, 600.0, "b7", **HN_ASI))
HN_FILES.update(hn_rows("M 31", "M 31 - Andromeda", "Seestar S30 Pro", ["2026-09-01"], 29, 60.0, "an"))       # 29 min
HN_FILES.update(hn_rows("M 42", "M 42 - Orion", "Seestar S30 Pro", ["2026-09-01"], 31, 60.0, "or"))           # 31 min
HN_FILES.update(hn_rows("M 13", "M 13 - Hercules", "Seestar S30 Pro", ["2026-08-01"], 10, 600.0, "hc"))       # Brett's flag
HN_FILES.update(hn_rows("M 27", "M 27 - Dumbbell", "Seestar S30 Pro", ["2026-08-01"], 1, 60.0, "du"))         # 1 min + a master
HN_FILES.update(hn_rows("NGC 7380", "NGC 7380 - Wizard", "Seestar S50 Pro", ["2026-10-05"], 2, 600.0, "wz"))  # complete by hand
HN_FILES.update(hn_rows("NGC 1499", "NGC 1499 - California", "Seestar S50", ["2026-10-08"], 4, 600.0, "ca"))  # capturing
HN = pl_pc_env("HN", HN_FILES, at="2026-10-10T08:00:00Z")
HN.env.pop("ASTRO_SAMPLE_MINUTES", None)                      # the rule is on: the default 30 min
_hn_pc = os.path.join(HN.archive, "_verify", "pc"); os.makedirs(_hn_pc, exist_ok=True)
with open(os.path.join(_hn_pc, "inventory-E-20261009T033000Z.jsonl"), "w") as f:
    f.write(json.dumps(pl_inv_row("S30P/Dumbbell Nebula (M 27)/processed/master_M27.xisf", "S30P", "Dumbbell Nebula (M 27)")) + "\n")
with open(os.path.join(_hn_pc, "inventory-E.status.json"), "w") as f:
    json.dump({"schema": "inventory-status/1", "generation": "20261009T033000Z"}, f)
with open(os.path.join(HN.state, "capture-state.json"), "w") as f:
    json.dump({"M13|S30P|Shinfield": "sample", "NGC7380|S50P|Shinfield": "complete"}, f)
# finished pictures: an alias with a rig tag (Black_Eye_S50, saved 20 Aug: older than the 20 Sep
# night); a scope from the folder (Beehive under ZWO Askar Scopes/FRA400); Bode's in the shared Askar
# root with datasets on both Askars; and three that fit no dataset, one for each reason
_hn_fin = os.path.join(HN.root, "finals")
os.makedirs(os.path.join(_hn_fin, "ZWO Askar Scopes", "FRA400"))
for _p in (("Black_Eye_S50.jpg",), ("ZWO Askar Scopes", "FRA400", "M44_Beehive.jpg"),
           ("ZWO Askar Scopes", "M81_Bodes_Galaxy.jpg"), ("NGC9999_x.jpg",), ("holiday_snap.png",),
           ("M44_Beehive_S30Pro.jpg",)):
    with open(os.path.join(_hn_fin, *_p), "w") as f:
        f.write("x")
_hn_t = _dt(2026, 8, 20, 12, 0).timestamp()
os.utime(os.path.join(_hn_fin, "Black_Eye_S50.jpg"), (_hn_t, _hn_t))
def hn_build(env=None, extra=""):
    """projects.json and observatory/1 from one pass, the way run_projects makes them."""
    return probe(env or HN.env, "st = m.State()\nextra, names = m.projects_inputs(st)\ncollect = {}\n"
                 f"d = m.build_projects(st, extra, today='{PL_TODAY}', custom_names=names, collect=collect{extra})\n"
                 "o = m.observatory_from(d, collect, st)\n"
                 "print(json.dumps({'d': d, 'o': o, 'doc': m.dataset_sort_key.__doc__}))\n")
_hn = hn_build()
_hd, _ho = _hn.get("d") or {}, _hn.get("o") or {}
def hn_ds(tid, sid):
    return pl_ds(_hd, tid, sid)[1]
_be, _bh = hn_ds("M64", "S50"), hn_ds("M44", "FRA400")
_bf, _b7 = hn_ds("M81", "FRA400"), hn_ds("M81", "107PHQ")
_hn_by = {x["id"]: x for x in _ho.get("targets", [])}
_hn_prog = lambda tid, cam: next((p for p in _hn_by.get(tid, {}).get("programmes", []) if p["camera"] == cam), {})

# §6.1 — before: finals matched by catalogue code only, so Black_Eye_S50.jpg marked nothing
check("HN a final named by an alias ('Black_Eye', no code) with a rig tag marks the S50 Black Eye done; "
      "the picture's day is kept, and new frames after it leave it Done with newFramesSinceFinal",
      lambda: _be["status"] == "done" and _be["finals"] == ["Black_Eye_S50.jpg"]
      and _be["final_date"] == "2026-08-20" and _be["new_frames_since_final"] is True
      and _be["reason"] == "finished · final of Thu 20 Aug"
      and _hn_prog("M64", "Seestar S50")["finalDate"] == "2026-08-20"
      and _hn_prog("M64", "Seestar S50")["newFramesSinceFinal"] is True
      and "new frames since" in _hn_prog("M64", "Seestar S50")["evidence"],
      json.dumps([_be, _hn_prog("M64", "Seestar S50").get("evidence")])[:700])
check("HN a final with no rig in its name takes its scope from the per-scope folder it sits in "
      "(ZWO Askar Scopes/FRA400/M44_Beehive.jpg): the FRA400 Beehive is done",
      lambda: _bh["status"] == "done" and _bh["finals"] == ["M44_Beehive.jpg"]
      and _bh["new_frames_since_final"] is False,
      json.dumps(_bh)[:400])
# before: a loose picture in the shared root with two Askar datasets vanished silently
check("HN a final in the shared Askar root for a target shot on BOTH Askars marks neither, is listed in "
      "finalsAmbiguous with the file, the target and the two scopes, and raises a 'finals-ambiguous' notice",
      lambda: _bf["status"] != "done" and _b7["status"] != "done"
      and "shared-final" in _bf["attribution"] and "shared-final" in _b7["attribution"]
      and _hd["finals_ambiguous"] == [{"file": "ZWO Askar Scopes/M81_Bodes_Galaxy.jpg", "target": "M81",
                                      "scopes": ["FRA400", "107PHQ"]}]
      and _ho["finalsAmbiguous"] == _hd["finals_ambiguous"] and _ho["finalsAmbiguousCount"] == 1
      and any(n["kind"] == "finals-ambiguous" and n["count"] == 1 for n in _ho["notices"]),
      json.dumps([_bf.get("status"), _b7.get("status"), _hd.get("finals_ambiguous"), [n["kind"] for n in _ho.get("notices", [])]]))
# before: a picture that matched no dataset was invisible
check("HN every final that fits no dataset is listed in finalsUnmatched with its reason: an unknown code, "
      "no code or name at all, and a known object on a scope it was never shot with; one notice with the count",
      lambda: sorted(_hd["finals_unmatched"], key=lambda x: x["file"]) == [
          {"file": "M44_Beehive_S30Pro.jpg", "folder": "", "why": "no dataset for that object on that scope"},
          {"file": "NGC9999_x.jpg", "folder": "", "why": "name not in the contract"},
          {"file": "holiday_snap.png", "folder": "", "why": "no catalogue code or known name in the file name"}]
      and _ho["finalsUnmatched"] == _hd["finals_unmatched"] and _ho["finalsUnmatchedCount"] == 3
      and any(n["kind"] == "finals_unmatched" and n["count"] == 3 for n in _ho["notices"]),
      json.dumps([_hd.get("finals_unmatched"), [n["kind"] for n in _ho.get("notices", [])]]))
_hn_names = probe(HN.env, "c = m.load_contract()\n"
                  "r = lambda x: (m.resolve_target(c, x)[0] or {}).get('id')\n"
                  "print(json.dumps([r(x) for x in ['M64', 'M 64', 'Black Eye', 'Black Eye Galaxy', "
                  "\"Cat's Eye\", 'Nebula', 'Galaxy']]))\n")
check("HN the one resolver finds M 64 by 'M64', 'M 64', 'Black Eye' and 'Black Eye Galaxy'; a short name two "
      "objects share (Cat's Eye: a galaxy and a nebula) and a bare kind word match nothing",
      lambda: _hn_names == ["M64", "M64", "M64", "M64", None, None, None], json.dumps(_hn_names))

# §6.2 — before: no cut-off existed; a 3-minute test sat in the queue as Ready to process
_an, _or, _hc, _du, _wz, _ca = (hn_ds(t, s) for t, s in (("M31", "S30P"), ("M42", "S30P"), ("M13", "S30P"),
                                                        ("M27", "S30P"), ("NGC7380", "S50P"), ("NGC1499", "S50")))
check("HN 29 minutes of light with no master and no final is a sample (state 'sample', source 'sample-rule', "
      "a reason in words); 31 minutes is not; the card and programme say sample too",
      lambda: _an["status"] == "sample" and _an["sample"] is True and _an["capture_state_source"] == "sample-rule"
      and _an["reason"] == "sample · 29 min on the S30 Pro" and _an["ready_since"] is None
      and _or["status"] == "ready_to_process" and _or["sample"] is False and _or["capture_state_source"] == "rule"
      and _hn_prog("M31", "Seestar S30 Pro")["status"] == "sample"
      and _hn_by["M31"]["statusCards"][0]["state"] == "sample" and _hn_by["M31"]["state"] == "sample"
      and _hn_by["M31"]["pendingProgrammes"] == 0,
      json.dumps([_an, _or, _hn_by.get("M31", {}).get("statusCards")])[:800])
check("HN Brett's hand mark in capture-state.json still makes a sample (100 minutes, source "
      "'capture-state.json'); a 1-minute dataset with a master of his is In progress, never a sample",
      lambda: _hc["status"] == "sample" and _hc["capture_state_source"] == "capture-state.json"
      and _hc["reason"] == "sample · 1.7 h on the S30 Pro"
      and _du["status"] == "in_progress" and _du["sample"] is False
      and _du["reason"] == "master in the folder · 1 min on the S30 Pro",
      json.dumps([_hc, _du])[:600])
check("HN stateCounts and stateHours count datasets per state with samples outside the four, in "
      "projects.json and observatory/1 alike; rules carries the three settings",
      lambda: _hd["state_counts"] == {"capturing": 1, "ready_to_process": 4, "in_progress": 1, "done": 2, "sample": 2}
      and _ho["stateCounts"] == _hd["state_counts"] and _ho["stateHours"] == _hd["state_hours"]
      and _hd["state_hours"]["done"] == round((5 * 600 + 2 * 600) / 3600, 1) and _hd["state_hours"]["in_progress"] == 0.0
      and abs(_hd["state_hours"]["sample"] - (29 * 60 + 10 * 600) / 3600) <= 0.05
      and _hd["rules"] == {"quietDays": 14, "sampleMinutes": 30, "activeWindowNights": 30}
      and _ho["rules"] == _hd["rules"] and "Sample:" in _ho["provenance"],
      json.dumps([_hd.get("state_counts"), _hd.get("state_hours"), _hd.get("rules")]))

# §6.3 — before: no 'ready since' date existed, and the reason was prose the page regexed
check("HN readySince: the day after the quiet period ended for a rule-ready dataset, the last night for one "
      "marked complete by hand (which also beats the sample rule), null while capturing; each with its reason",
      lambda: _or["ready_since"] == "2026-09-16" and _or["reason"] == "ready since Wed 16 Sep · 31 min on the S30 Pro"
      and _wz["status"] == "ready_to_process" and _wz["ready_since"] == "2026-10-05"
      and _wz["reason"] == "ready since Mon 5 Oct · 20 min on the S50 Pro"
      and _ca["status"] == "capturing" and _ca["ready_since"] is None and _ca["ready_on"] == "2026-10-23"
      and _ca["reason"] == "still capturing · ready from Fri 23 Oct"
      and _hn_prog("M42", "Seestar S30 Pro")["readySince"] == "2026-09-16"
      and _hn_prog("M42", "Seestar S30 Pro")["reason"] == _or["reason"]
      and _hn_by["M42"]["statusCards"][0]["readySince"] == "2026-09-16" and _hn_by["M42"]["readySince"] == "2026-09-16",
      json.dumps([_or.get("ready_since"), _or.get("reason"), _wz.get("reason"), _ca.get("reason"), _hn_prog("M42", "Seestar S30 Pro").get("readySince")]))
_hn_order = ["NGC1499", "NGC7380", "M64", "M42", "M31", "M13", "M27", "M44", "M81"]
_hn_shuffled = probe(HN.env, "import random\n"
                     f"o = json.loads({json.dumps([p for t in _ho.get('targets', []) for p in t['programmes']])!r})\n"
                     "random.Random(7).shuffle(o)\n"
                     "o.sort(key=m.dataset_sort_key)\n"
                     "print(json.dumps([[p['target'], p['camera']] for p in o]))\n") if _ho else None
check("HN one order for every list the engine writes (dataset_sort_key): most recent capture first, then the "
      "newest readySince, then hours, then name — projects.json projects and the Observatory's targets agree, "
      "a shuffled list of programmes sorts back to the engine's order, and the docstring states the rule",
      lambda: [p["target_id"] for p in _hd["projects"]] == _hn_order
      and [t["id"] for t in _ho["targets"]] == _hn_order
      and [p["scope"] for p in pl_ds(_hd, "M81", "FRA400")[0]["datasets"]] == ["107PHQ", "FRA400"]
      and _hn_shuffled == [[t["name"], p["camera"]] for t in _ho["targets"] for p in t["programmes"]]
      and all(w in _hn["doc"] for w in ("most recent capture first", "readySince", "hours", "name")),
      json.dumps([[p["target_id"] for p in _hd.get("projects", [])], [t["id"] for t in _ho.get("targets", [])], _hn_shuffled])[:600])

# §6.1 — before: an unreadable Final Astro Images or a missing inventory rewrote projects.json with
# degraded states (Done fell back to Ready), so a folder briefly offline undid finished work
_hn_prev = json.dumps(_hd)
_hn_gone = dict(HN.env, ASTRO_FINALS_DIR=os.path.join(HN.root, "finals-not-there"))
_k1 = hn_build(_hn_gone, extra=f", previous=json.loads({_hn_prev!r})")
_k1d, _k1o = _k1.get("d") or {}, _k1.get("o") or {}
_k1_be, _k1_bh, _k1_bf = (pl_ds(_k1d, t, s)[1] for t, s in (("M64", "S50"), ("M44", "FRA400"), ("M81", "FRA400")))
check("HN with Final Astro Images unreadable the done datasets keep their state (and their finals and date) from "
      "the previous projects.json, say where it came from, and a 'states kept from' notice names what failed; "
      "a dataset that was not done is judged afresh",
      lambda: _k1_be["status"] == "done" and _k1_be["finals"] == ["Black_Eye_S50.jpg"] and _k1_be["final_date"] == "2026-08-20"
      and _k1_be["state_kept_from"] == _hd["generated_at"] and _k1_bh["status"] == "done"
      and _k1_bf["status"] == "ready_to_process" and "state_kept_from" not in _k1_bf
      and _k1d["states_kept_from"] == _hd["generated_at"] and _k1o["statesKeptFrom"] == _hd["generated_at"]
      and any(n["kind"] == "states_kept" and n["count"] == 2 and "Final Astro Images could not be read" in n["text"]
              for n in _k1d["notices"])
      and any(n["kind"] == "finals_unchecked" for n in _k1d["notices"])
      and next(p for p in _k1o["targets"] if p["id"] == "M64")["programmes"][0]["stateKeptFrom"] == _hd["generated_at"],
      json.dumps([_k1_be, _k1d.get("states_kept_from"), [n["text"] for n in _k1d.get("notices", [])]])[:900])
_k0 = hn_build(_hn_gone)
check("HN ...but with no previous file nothing is kept (a fresh build): the Black Eye reads Ready to process",
      lambda: pl_ds(_k0.get("d") or {}, "M64", "S50")[1]["status"] == "ready_to_process"
      and (_k0.get("d") or {}).get("states_kept_from") is None,
      json.dumps(pl_ds(_k0.get("d") or {}, "M64", "S50")[1])[:300])
os.rename(os.path.join(_hn_pc, "inventory-E.status.json"), os.path.join(_hn_pc, "inventory-E.status.bak"))
os.rename(os.path.join(_hn_pc, "inventory-E-20261009T033000Z.jsonl"), os.path.join(_hn_pc, "inventory.bak"))
_k2 = hn_build(extra=f", previous=json.loads({_hn_prev!r})")
_k2_du = pl_ds(_k2.get("d") or {}, "M27", "S30P")[1]
_k2n = (_k2.get("d") or {}).get("notices", [])
os.rename(os.path.join(_hn_pc, "inventory-E.status.bak"), os.path.join(_hn_pc, "inventory-E.status.json"))
os.rename(os.path.join(_hn_pc, "inventory.bak"), os.path.join(_hn_pc, "inventory-E-20261009T033000Z.jsonl"))
check("HN with the archive inventory missing an In progress dataset keeps its state and its master from the "
      "previous build (a 1-minute set stays In progress, not a sample), with the notice; finals are still read",
      lambda: _k2_du["status"] == "in_progress" and _k2_du["masters"] == ["master_M27.xisf"] and _k2_du["sample"] is False
      and _k2_du["state_kept_from"] == _hd["generated_at"]
      and any(n["kind"] == "states_kept" and n["count"] == 1 and "inventory could not be read" in n["text"] for n in _k2n)
      and any(n["kind"] == "inventory_missing" for n in _k2n)
      and pl_ds(_k2.get("d") or {}, "M64", "S50")[1]["status"] == "done",
      json.dumps([_k2_du, [n["text"] for n in _k2n]])[:700])
# the same, end to end through --projects (run_projects hands the previous file to the build)
HNk = pl_pc_env("HNk", {"a": pl_snap_row("M 31", "M 31 - Andromeda", OB_N["i1"], "a" * 64, exposureSeconds=600.0),
                        "b": pl_snap_row("M 31", "M 31 - Andromeda", OB_N["i1"], "b" * 64, exposureSeconds=600.0)},
               at=_dt.now(_tz.utc).isoformat(timespec="seconds"))
os.makedirs(os.path.join(HNk.root, "finals")); open(os.path.join(HNk.root, "finals", "M31_S30Pro.jpg"), "w").write("x")
r1 = HNk.run("--projects")
_hk1 = json.load(open(os.path.join(HNk.state, "projects.json")))
shutil.rmtree(os.path.join(HNk.root, "finals"))
r2 = HNk.run("--projects")
_hk2 = json.load(open(os.path.join(HNk.state, "projects.json")))
HNf = pl_pc_env("HNf", {"a": pl_snap_row("M 31", "M 31 - Andromeda", OB_N["i1"], "a" * 64, exposureSeconds=600.0)},
                at=_dt.now(_tz.utc).isoformat(timespec="seconds"))
r3 = HNf.run("--projects")
_hk3 = json.load(open(os.path.join(HNf.state, "projects.json")))
check("HN --projects itself keeps a Done dataset when the finals folder has gone (the notice is printed), and "
      "prints the per-state 'States:' line; a computer with no previous projects.json keeps nothing",
      lambda: r1.returncode == 0 and r2.returncode == 0 and r3.returncode == 0
      and pl_ds(_hk1, "M31", "S30P")[1]["status"] == "done"
      and pl_ds(_hk2, "M31", "S30P")[1]["status"] == "done" and _hk2["states_kept_from"] == _hk1["generated_at"]
      and "states kept from" in r2.stdout and "States: 0 still capturing · 0 ready to process · 0 in progress · 1 done · 0 samples" in r2.stdout
      and pl_ds(_hk3, "M31", "S30P")[1]["status"] == "ready_to_process" and _hk3["states_kept_from"] is None,
      f"rc={r1.returncode}/{r2.returncode}/{r3.returncode} {(r2.stdout + r2.stderr)[-500:]!r} "
      f"{pl_ds(_hk2, 'M31', 'S30P')[1].get('status')} {pl_ds(_hk3, 'M31', 'S30P')[1].get('status')}")
shutil.rmtree(HNk.root, ignore_errors=True); shutil.rmtree(HNf.root, ignore_errors=True)

# §6.5 — before: only the quiet period was a setting; the sample cut-off and the active window did not exist
_c1 = hn_build(dict(HN.env, ASTRO_SAMPLE_MINUTES="20", ASTRO_QUIET_PERIOD_DAYS="5", ASTRO_ACTIVE_WINDOW_NIGHTS="7"))
_c1d = _c1.get("d") or {}
check("HN ASTRO_SAMPLE_MINUTES=20 makes the 29-minute Andromeda a project again; ASTRO_QUIET_PERIOD_DAYS=5 moves "
      "Orion's readySince to 7 Sep and California's ready-from to 14 Oct; ASTRO_ACTIVE_WINDOW_NIGHTS reaches rules",
      lambda: pl_ds(_c1d, "M31", "S30P")[1]["status"] == "ready_to_process"
      and pl_ds(_c1d, "M42", "S30P")[1]["ready_since"] == "2026-09-07"
      and pl_ds(_c1d, "NGC1499", "S50")[1]["ready_on"] == "2026-10-14"
      and pl_ds(_c1d, "NGC1499", "S50")[1]["reason"] == "still capturing · ready from Wed 14 Oct"
      and _c1d["rules"] == {"quietDays": 5, "sampleMinutes": 20, "activeWindowNights": 7}
      and (_c1.get("o") or {}).get("rules") == _c1d["rules"],
      json.dumps([pl_ds(_c1d, "M31", "S30P")[1].get("status"), pl_ds(_c1d, "M42", "S30P")[1].get("ready_since"), _c1d.get("rules")]))
_hn_cfg = os.path.join(HN.root, "config.json")
with open(_hn_cfg, "w", encoding="utf-8") as f:
    f.write('﻿{"ASTRO_SAMPLE_MINUTES": 45, "ASTRO_ACTIVE_WINDOW_NIGHTS": "lots", "ASTRO_QUIET_PERIOD_DAYS": -3}')
_c2 = hn_build(dict(HN.env, ASIAIR_CONFIG=_hn_cfg))
_c2d = _c2.get("d") or {}
check("HN the three rules read from config.json like the quiet period (Notepad's BOM is fine): 45 sample minutes "
      "makes the 31-minute Orion a sample; a value that isn't a whole number in range ('lots', -3) falls back to "
      "the default with a 'config' notice naming the key",
      lambda: pl_ds(_c2d, "M42", "S30P")[1]["status"] == "sample"
      and _c2d["rules"] == {"quietDays": 14, "sampleMinutes": 45, "activeWindowNights": 30}
      and sum(1 for n in _c2d["notices"] if n["kind"] == "config") == 2
      and any("ASTRO_ACTIVE_WINDOW_NIGHTS" in n["text"] and "default of 30" in n["text"] for n in _c2d["notices"])
      and any("ASTRO_QUIET_PERIOD_DAYS" in n["text"] and "default of 14" in n["text"] for n in _c2d["notices"]),
      json.dumps([pl_ds(_c2d, "M42", "S30P")[1].get("status"), _c2d.get("rules"), [n["text"] for n in _c2d.get("notices", []) if n["kind"] == "config"]]))
check("HN build_projects wrote nothing (only the identity, machine.json, made on first use) and made no OS call",
      lambda: set(os.listdir(HN.state)) <= {"capture-state.json", "machine.json"} and not teh.os_calls(HN.root),
      str(os.listdir(HN.state)) + str(teh.os_calls(HN.root))[:200])
shutil.rmtree(HN.root, ignore_errors=True)

# §6.6 — the contract: types and constellations filled, one spelling per kind, the new hash shipped
with open(os.path.join(HERE, "contract", "targets.json"), "rb") as f:
    _hn_con_bytes = f.read()
_hn_con = {t["id"]: t for t in json.loads(_hn_con_bytes.decode("utf-8-sig"))["targets"]}
_HN_KINDS = {"Emission nebula", "Dark nebula", "Reflection nebula", "Planetary nebula", "Supernova remnant",
             "Galaxy", "Open cluster", "Globular cluster", "Cluster + nebula", "Wolf-Rayet nebula",
             "Interstellar comet", "Star", "Galaxy group", "Milky Way region", "Planet"}
with open(os.path.join(HERE, "contract", "shipped.sha256"), encoding="utf-8") as f:
    _hn_ship = [ln for ln in f if ln.strip() and not ln.startswith("#")]
check("HN contract: the Middle Heart (LDN 1373) and Fish on a Platter (Barnard 144) carry a type and a "
      "constellation, no target is a bare 'Nebula' any more (one spelling per kind), and the changed "
      "targets.json's hash is listed in shipped.sha256 with its date, so the installers update an unedited copy",
      lambda: _hn_con["LDN1373"]["type"] == "Dark nebula" and _hn_con["LDN1373"]["constellation"] == "Cassiopeia"
      and _hn_con["FISHONAPLATTER"]["type"] == "Dark nebula" and _hn_con["FISHONAPLATTER"]["constellation"] == "Cygnus"
      and not any(t.get("type") == "Nebula" for t in _hn_con.values())
      and {t["type"] for t in _hn_con.values() if t.get("type")} <= _HN_KINDS
      and _hn_con["NGC7023"]["type"] == "Reflection nebula" and _hn_con["IC1805"]["type"] == "Emission nebula"
      and any(ln.split()[0] == hashlib.sha256(_hn_con_bytes).hexdigest() and "targets.json" in ln
              and re.search(r"\d{1,2} \w{3} 20\d\d", ln)      # dated, whichever shipped copy this is
              for ln in _hn_ship),
      json.dumps([_hn_con.get("LDN1373"), _hn_con.get("FISHONAPLATTER"),
                  sorted({t.get("type") for t in _hn_con.values()} - _HN_KINDS, key=str), hashlib.sha256(_hn_con_bytes).hexdigest()]))

# ═══════════════ CHAIN P2: scope first (Observatory UX plan, phase 2) ═══════════
print("\n── Chain P2: scope first — units, next actions, this month, the window (UX plan phase 2) ──")
# The engine's side of docs/ux-observatory-25oct/PHASE2-CONTRACT.md. The as-of
# night is PL_TODAY (2026-10-10), so the 30-night window runs from 11 Sep.
# Both Askars have frames (the FRA400's newest), two Seestars are out this
# month, and the S50 rested since August. Each check guards one field group.
P2_ASI = dict(device="asiair", camera="ZWO ASI585MC Air", sourceType="Plan")
P2_DK = {"NGC 7380": {"2026-09-30": "ZWO ASI AIR/Wizard Nebula/2026-09-30 Day 1",
                      "2026-10-02": "ZWO ASI AIR/Wizard Nebula/2026-10-02 Day 2"},
         "M 81": {"2026-09-20": "ZWO ASI AIR/Bodes Galaxy/2026-09-20 Day 1"}}
def p2_rows(target, display, scope, nights, n, exp, tag, **extra):
    """n frames of exp seconds on each night; an ASIAir row carries its night's Day key."""
    out = {}
    for i, nt in enumerate(nights):
        for j in range(n):
            dk = (P2_DK.get(target) or {}).get(nt)
            out[f"{tag}{i}{j}"] = pl_snap_row(target, display, nt, hashlib.sha256(f"p2{tag}{i}{j}".encode()).hexdigest(),
                                              scope=scope, exposureSeconds=exp, **({"dayKey": dk} if dk else {}), **extra)
    return out
def p2_files(askar_wizard=("2026-09-30", "2026-10-02"), askar_m81=("2026-09-20",), iris=("2026-10-04",)):
    f = {}
    f.update(p2_rows("NGC 7380", "NGC 7380 - Wizard", "Askar FRA400", list(askar_wizard), 2, 600.0, "wz", **P2_ASI))  # capturing, cal linked
    f.update(p2_rows("M 44", "M 44 - Beehive", "Askar FRA400", ["2026-06-01"], 4, 600.0, "bh", **P2_ASI))            # ready, no cal
    f.update(p2_rows("M 81", "M 81 - Bode's Galaxy", "Askar 107PHQ", list(askar_m81), 4, 600.0, "bo", **P2_ASI))     # ready, darks only
    f.update(p2_rows("M 101", "M 101 - Pinwheel", "Askar 107PHQ", ["2026-05-01"], 4, 600.0, "pw", **P2_ASI))         # ready, old
    f.update(p2_rows("M 31", "M 31 - Andromeda", "Seestar S30 Pro", ["2026-10-01"], 16, 60.0, "an"))                 # kept open by hand
    f.update(p2_rows("M 31", "M 31 - Andromeda", "Seestar S30 Pro", ["2026-10-03"], 15, 60.0, "ab"))
    f.update(p2_rows("M 42", "M 42 - Orion", "Seestar S30 Pro", ["2026-09-15"], 40, 60.0, "or"))                     # ready, 40 min
    f.update(p2_rows("M 27", "M 27 - Dumbbell", "Seestar S30 Pro", ["2026-09-12"], 10, 600.0, "du"))                 # a master: Finish it
    f.update(p2_rows("M 13", "M 13 - Hercules", "Seestar S30 Pro", ["2026-07-01"], 10, 600.0, "hc"))                 # ready, old
    f.update(p2_rows("M 45", "M 45 - Pleiades", "Seestar S30 Pro", ["2026-10-05"], 5, 60.0, "pl"))                   # a sample, 5 min
    f.update(p2_rows("NGC 7023", "NGC 7023 - Iris", "Seestar S50 Pro", list(iris), 6, 600.0, "ir"))                   # capturing by rule
    f.update(p2_rows("M 64", "M 64 - Black Eye", "Seestar S50 Pro", ["2026-08-01"], 2, 600.0, "be"))                 # done: a final of 6 Oct
    f.update(p2_rows("NGC 1499", "NGC 1499 - California", "Seestar S50", ["2026-08-20"], 4, 600.0, "ca"))            # the resting S50
    return f
P2_CAL = {"d1": {"frameType": "Dark", "filename": "Dark_300s.fit", "linkedInto": [P2_DK["NGC 7380"]["2026-09-30"]],
                 "shipped": [], "exposureSeconds": 300.0, "gain": 100, "filter": ""},
          "f1": {"frameType": "Flat", "filename": "Flat_L.fit", "linkedInto": [P2_DK["NGC 7380"]["2026-09-30"]],
                 "shipped": [], "exposureSeconds": 2.0, "gain": 100, "filter": "L"},
          "d2": {"frameType": "Dark", "filename": "Dark_600s.fit", "linkedInto": [P2_DK["M 81"]["2026-09-20"]],
                 "shipped": [], "exposureSeconds": 600.0, "gain": 100, "filter": ""}}
P2 = pl_pc_env("P2", p2_files(), at="2026-10-10T08:00:00Z", calibration=P2_CAL)
P2.env.pop("ASTRO_SAMPLE_MINUTES", None)                      # the sample rule is on (the default 30 min)
_p2_pc = os.path.join(P2.archive, "_verify", "pc"); os.makedirs(_p2_pc, exist_ok=True)
with open(os.path.join(_p2_pc, "inventory-E-20261009T033000Z.jsonl"), "w") as f:
    f.write(json.dumps(pl_inv_row("S30P/Dumbbell Nebula (M 27)/processed/master_M27.xisf", "S30P", "Dumbbell Nebula (M 27)")) + "\n")
with open(os.path.join(_p2_pc, "inventory-E.status.json"), "w") as f:
    json.dump({"schema": "inventory-status/1", "generation": "20261009T033000Z"}, f)
with open(os.path.join(P2.state, "capture-state.json"), "w") as f:
    json.dump({"M31|S30P|Shinfield": "open"}, f)
_p2_fin = os.path.join(P2.root, "finals"); os.makedirs(_p2_fin, exist_ok=True)
with open(os.path.join(_p2_fin, "Black_Eye_S50P.jpg"), "w") as f:
    f.write("x")
_p2_t = _dt(2026, 10, 6, 15, 0).timestamp()
os.utime(os.path.join(_p2_fin, "Black_Eye_S50P.jpg"), (_p2_t, _p2_t))
def p2_build(env=None, now="m.datetime(2026, 10, 10, 12, 0)", before=""):
    """observatory/1 from one pass, with the build's own date fixed (This month)."""
    return probe(env or P2.env, before + "st = m.State()\nextra, names = m.projects_inputs(st)\ncollect = {}\n"
                 f"d = m.build_projects(st, extra, today='{PL_TODAY}', custom_names=names, collect=collect)\n"
                 f"o = m.observatory_from(d, collect, st, now={now}, pending=m.read_scan_summary())\n"
                 "print(json.dumps(o))\n")
_p2 = p2_build(before="m.save_scan_summary(5, 1, camera='ASIAir', target_names=['Wizard Nebula (NGC 7380)'], scope='Askar FRA400')\n")
_p2u = {u.get("id"): u for u in _p2.get("units", [])}
_p2s = {s.get("id"): s for s in _p2.get("scopes", [])}
_p2p = {(p["tid"], p["scopeId"]): p for t in _p2.get("targets", []) for p in t.get("programmes", []) if "scopeId" in p}
P2_SUMMARY_KEYS = {"tid", "target", "codes", "camera", "scopeId", "state", "stateWord", "hours", "frames", "nights",
                   "firstNight", "lastNight", "readySince", "reason", "nextAction", "calMissing", "mosaic"}

# before: the page had scopes[] only, one per Askar, and worked the ZWO card out itself
check("P2 units[] come in the card order: scopeOrder with the two Askars collapsed into ONE 'ZWO' unit at the "
      "first Askar's position, both scope ids on it (the contract's Askars), the camera's name, kind 'askar'; each "
      "Seestar is its own unit with its short label and id",
      lambda: _p2["scopeOrder"] == ["FRA400", "107PHQ", "S50P", "S30P", "S50"]      # the plan's card order (contract, 1.9.0)
      and [u["id"] for u in _p2["units"]] == ["ZWO", "S50P", "S30P", "S50"]
      and _p2u["ZWO"]["scopeIds"] == ["FRA400", "107PHQ"] and _p2u["ZWO"]["scopes"] == ["Askar FRA400", "Askar 107PHQ"]
      and _p2u["ZWO"]["name"] == "ZWO ASI585MC Air" and _p2u["ZWO"]["kind"] == "askar"
      and _p2u["ZWO"]["label"] == "ZWO" and _p2u["ZWO"]["short"] == "ZWO"
      and _p2u["S30P"]["label"] == "S30 Pro" and _p2u["S30P"]["short"] == "S30P"
      and _p2u["S30P"]["name"] == "Seestar S30 Pro" and _p2u["S30P"]["kind"] == "seestar"
      and _p2u["S30P"]["scopeIds"] == ["S30P"] and _p2u["S30P"]["scopes"] == ["Seestar S30 Pro"],
      json.dumps([_p2.get("scopeOrder"), [(u.get("id"), u.get("scopeIds")) for u in _p2.get("units", [])]])[:600])
check("P2 the ZWO unit is on the Askar of its newest ASIAir session (the FRA400, 2 Oct), 'on' it since that night "
      "is inside the window, and wears that Askar's colour; a Seestar unit is on its own scope",
      lambda: _p2u["ZWO"]["onScope"] == "Askar FRA400" and _p2u["ZWO"]["onScopeId"] == "FRA400"
      and _p2u["ZWO"]["onScopeCurrent"] is True and _p2u["ZWO"]["colour"] == "#e05a5a"
      and _p2u["ZWO"]["active"] is True and _p2u["ZWO"]["lastOut"] == "2026-10-02"
      and _p2u["S30P"]["onScope"] == "Seestar S30 Pro" and _p2u["S30P"]["onScopeId"] == "S30P"
      and _p2u["S30P"]["onScopeCurrent"] is True and _p2u["S30P"]["colour"] == "#eda100",
      json.dumps({k: {x: u.get(x) for x in ("onScope", "onScopeId", "onScopeCurrent", "colour", "active", "lastOut")}
                  for k, u in _p2u.items()})[:800])
check("P2 current: the unit's datasets with frames inside the window, newest first, at most two (the S30 Pro's "
      "third, the Dumbbell, is cut) and never a sample (the 5-minute Pleiades of 5 Oct is left out); each is a "
      "dataset summary with exactly the contract's keys",
      lambda: [c["tid"] for c in _p2u["S30P"]["current"]] == ["M31", "M42"]
      and [c["tid"] for c in _p2u["ZWO"]["current"]] == ["NGC7380", "M81"]
      and [c["scopeId"] for c in _p2u["ZWO"]["current"]] == ["FRA400", "107PHQ"]
      and [c["tid"] for c in _p2u["S50P"]["current"]] == ["NGC7023"] and _p2u["S50"]["current"] == []
      and all(set(c) == P2_SUMMARY_KEYS for u in _p2u.values() for c in u["current"])
      and _p2u["S30P"]["current"][0]["state"] == "capturing" and _p2u["S30P"]["current"][0]["stateWord"] == "Still capturing"
      and _p2u["S30P"]["current"][0]["frames"] == 31 and _p2u["S30P"]["current"][0]["nights"] == 2
      and _p2u["S30P"]["current"][0]["hours"] == 0.52 and _p2u["S30P"]["current"][0]["codes"] == ["M 31", "NGC 224"]
      and _p2u["S30P"]["current"][0]["camera"] == "Seestar S30 Pro" and _p2u["S30P"]["current"][0]["mosaic"] is False,
      json.dumps({k: u.get("current") for k, u in _p2u.items()})[:1200])
check("P2 moreReady counts the unit's other Ready to process datasets (not in current) with their hours: the "
      "S30 Pro's Hercules (1.7 h), the ZWO's Beehive and Pinwheel (1.3 h); the Dumbbell (Finish it) and the "
      "Pleiades (sample) count for nothing",
      lambda: _p2u["S30P"]["moreReady"] == 1 and _p2u["S30P"]["moreReadyHours"] == 1.7
      and _p2u["ZWO"]["moreReady"] == 2 and _p2u["ZWO"]["moreReadyHours"] == 1.3
      and _p2u["S50P"]["moreReady"] == 0 and _p2u["S50"]["moreReady"] == 1,
      json.dumps({k: (u.get("moreReady"), u.get("moreReadyHours")) for k, u in _p2u.items()}))
check("P2 strip: one entry per night with frames inside the window, oldest first, hours per night (the S30 Pro's "
      "five nights; the ZWO's three across both Askars); a resting unit's strip is empty",
      lambda: [x["night"] for x in _p2u["S30P"]["strip"]] == ["2026-09-12", "2026-09-15", "2026-10-01", "2026-10-03", "2026-10-05"]
      and [x["hours"] for x in _p2u["S30P"]["strip"]] == [1.67, 0.67, 0.27, 0.25, 0.08]
      and [x["night"] for x in _p2u["ZWO"]["strip"]] == ["2026-09-20", "2026-09-30", "2026-10-02"]
      and [x["hours"] for x in _p2u["ZWO"]["strip"]] == [0.67, 0.33, 0.33]
      and _p2u["S50"]["strip"] == [],
      json.dumps({k: u.get("strip") for k, u in _p2u.items()})[:800])
check("P2 a resting unit (the S50, last out 20 Aug) stays in units[] with active false, its last night out, no "
      "current project; scopes[] carry active and lastOut too",
      lambda: _p2u["S50"]["active"] is False and _p2u["S50"]["lastOut"] == "2026-08-20"
      and _p2u["S50"]["onScope"] == "Seestar S50" and _p2u["S50"]["onScopeCurrent"] is False
      and _p2s["S50"]["active"] is False and _p2s["S50"]["lastOut"] == "2026-08-20"
      and _p2s["S30P"]["active"] is True and _p2s["S30P"]["lastOut"] == "2026-10-05"
      and _p2s["FRA400"]["active"] is True and _p2s["FRA400"]["lastOut"] == "2026-10-02"
      and _p2s["107PHQ"]["active"] is True and _p2s["107PHQ"]["lastOut"] == "2026-09-20",
      json.dumps({k: (s.get("active"), s.get("lastOut")) for k, s in _p2s.items()}))
check("P2 latestDone: the S50 Pro's Black Eye (final of 6 Oct) shows on its card because the unit has not been out "
      "since (last night 4 Oct); the ZWO and the S30 Pro have none",
      lambda: _p2u["S50P"]["latestDone"] == {"tid": "M64", "target": "Black Eye Galaxy (M 64)", "codes": ["M 64", "NGC 4826"],
                                              "camera": "Seestar S50 Pro", "scopeId": "S50P", "finalDate": "2026-10-06"}
      and _p2u["ZWO"]["latestDone"] is None and _p2u["S30P"]["latestDone"] is None,
      json.dumps({k: u.get("latestDone") for k, u in _p2u.items()}))

# before: the page composed its own next step from status and dates
check("P2 programmes carry nextAction in the contract's words for every state: capturing by rule ('ready from "
      "Sat 17 Oct'), kept open by hand, ready ('collect the lights (1 night, 40 frames)'), Finish it, Done with "
      "its final's day, Sample with its minutes; plus scopeId, codes and the state word",
      lambda: _p2p[("NGC7380", "FRA400")]["nextAction"] == "Still capturing · ready from Sat 17 Oct"
      and _p2p[("NGC7380", "FRA400")]["calMissing"] is False
      and _p2p[("M31", "S30P")]["nextAction"] == "Still capturing · kept open by hand"
      and _p2p[("M42", "S30P")]["nextAction"] == "Next step: collect the lights (1 night, 40 frames)"
      and _p2p[("M27", "S30P")]["nextAction"] == "In progress · master in the folder"
      and _p2p[("M64", "S50P")]["nextAction"] == "Done · final of Tue 6 Oct"
      and _p2p[("M45", "S30P")]["nextAction"] == "Sample · 5 min" and _p2p[("M45", "S30P")]["status"] == "sample"
      and _p2p[("NGC7023", "S50P")]["nextAction"] == "Still capturing · ready from Mon 19 Oct"
      and _p2p[("M42", "S30P")]["stateWord"] == "Ready to process" and _p2p[("M27", "S30P")]["stateWord"] == "In progress"
      and _p2p[("M64", "S50P")]["stateWord"] == "Done" and _p2p[("M45", "S30P")]["stateWord"] == "Sample"
      and _p2p[("M42", "S30P")]["scopeId"] == "S30P" and _p2p[("M42", "S30P")]["codes"] == ["M 42", "NGC 1976"],
      json.dumps({f"{k[0]}|{k[1]}": (p.get("status"), p.get("nextAction"), p.get("calMissing")) for k, p in _p2p.items()})[:1200])
check("P2 missing darks or flats come first, for an ASIAir dataset still capturing or ready: the Beehive has "
      "neither, Bode's has darks only; the Wizard, with both linked, reads its capturing step; a Seestar never "
      "has calMissing",
      lambda: _p2p[("M44", "FRA400")]["nextAction"] == "Darks or flats missing: darks and flats"
      and _p2p[("M44", "FRA400")]["calMissing"] is True
      and _p2p[("M81", "107PHQ")]["nextAction"] == "Darks or flats missing: flats"
      and _p2p[("M81", "107PHQ")]["calMissing"] is True and _p2p[("M81", "107PHQ")]["status"] == "ready_to_process"
      and _p2p[("M101", "107PHQ")]["calMissing"] is True
      and all(p["calMissing"] is False for k, p in _p2p.items() if k[1] in ("S30P", "S50", "S50P"))
      and _p2u["ZWO"]["current"][1]["nextAction"] == "Darks or flats missing: flats",
      json.dumps({f"{k[0]}|{k[1]}": (p.get("status"), p.get("nextAction"), p.get("calMissing")) for k, p in _p2p.items()})[:1200])

# before: no month view existed
check("P2 thisMonth (the build's own date, Oct 2026): Bode's became ready on 5 Oct, the Black Eye's final appeared "
      "on 6 Oct; movedForward 1, finished 1, items newest first as dataset summaries with 'what' and 'date'",
      lambda: _p2["thisMonth"]["month"] == "2026-10" and _p2["thisMonth"]["movedForward"] == 1
      and _p2["thisMonth"]["finished"] == 1
      and [(x["tid"], x["what"], x["date"]) for x in _p2["thisMonth"]["items"]] == [("M64", "final", "2026-10-06"),
                                                                                  ("M81", "ready", "2026-10-05")]
      and all(set(x) == P2_SUMMARY_KEYS | {"what", "date"} for x in _p2["thisMonth"]["items"]),
      json.dumps(_p2.get("thisMonth"))[:800])
_p2_sep = p2_build(now="m.datetime(2026, 9, 30, 12, 0)")
check("P2 thisMonth follows the build's date: built on 30 Sep, the month is 2026-09 with Orion ready since 30 Sep "
      "and the California Nebula since 4 Sep, nothing finished",
      lambda: _p2_sep["thisMonth"]["month"] == "2026-09" and _p2_sep["thisMonth"]["finished"] == 0
      and [(x["tid"], x["what"], x["date"]) for x in _p2_sep["thisMonth"]["items"]] == [("M42", "ready", "2026-09-30"),
                                                                                      ("NGC1499", "ready", "2026-09-04")]
      and _p2_sep["thisMonth"]["movedForward"] == 2,
      json.dumps(_p2_sep.get("thisMonth"))[:600])
check("P2 recordsUpTo is the newest night with frames (the Pleiades sample of 5 Oct counts: frames are frames), "
      "activeWindow says which nights the active flags were judged by, and the scan summary's scope reaches "
      "pendingImport",
      lambda: _p2["recordsUpTo"] == "2026-10-05"
      and _p2["activeWindow"] == {"nights": 30, "from": "2026-09-11", "to": "2026-10-10"}
      and _p2["pendingImport"]["scope"] == "Askar FRA400" and _p2["pendingImport"]["files"] == 5
      and _p2["pendingImport"]["targetNames"] == ["Wizard Nebula (NGC 7380)"],
      json.dumps([_p2.get("recordsUpTo"), _p2.get("activeWindow"), _p2.get("pendingImport")])[:600])
_p2_scan = probe(P2.env, "import json, os\n"
                 "p = os.path.join(m.STATE_DIR, 'last-scan.json')\n"
                 "json.dump({'schema': 'scan-summary/1', 'files': 5, 'targets': 1, 'camera': 'ASIAir',"
                 " 'seenAt': '2026-10-16T08:50:00+00:00', 'machine': 'Mac'}, open(p, 'w'))\n"
                 "old = m.read_scan_summary()\n"
                 "json.dump({'schema': 'scan-summary/1', 'files': 5, 'targets': 1, 'scope': 7}, open(p, 'w'))\n"
                 "bad = m.read_scan_summary()\n"
                 "m.save_scan_summary(5, 1, camera='ASIAir', scope='   ')\n"
                 "blank = m.read_scan_summary()\n"
                 "m.save_scan_summary(3559, 29, camera='Seestar', failed_eject=True, elsewhere=12,"
                 " target_names=['Tadpoles Nebula (IC 410)'], elsewhere_machine='PC')\n"
                 "noscope = m.read_scan_summary()\n"
                 "m.save_scan_summary(5, 1, camera='ASIAir', scope='Askar 107PHQ')\n"
                 "new = m.read_scan_summary()\n"
                 "print(json.dumps({'old': old, 'bad': bad, 'blank': blank, 'noscope': noscope, 'new': new,"
                 " 'raw': json.load(open(p))}))\n")
check("P2 save_scan_summary(scope=) writes 'scope' into last-scan.json and read_scan_summary returns it; a 1.8.0 "
      "file without it, a wrong type and a blank read as null; every 1.7.5 argument and default still works",
      lambda: _p2_scan["old"]["scope"] is None and _p2_scan["old"]["files"] == 5
      and _p2_scan["bad"]["scope"] is None and _p2_scan["blank"]["scope"] is None
      and _p2_scan["noscope"]["scope"] is None and _p2_scan["noscope"]["targetNames"] == ["Tadpoles Nebula (IC 410)"]
      and _p2_scan["noscope"]["elsewhereMachine"] == "PC" and _p2_scan["noscope"]["failedEject"] is True
      and _p2_scan["new"]["scope"] == "Askar 107PHQ" and _p2_scan["raw"]["scope"] == "Askar 107PHQ"
      and _p2_scan["raw"]["schema"] == "scan-summary/1",
      json.dumps(_p2_scan)[:800])

# the record stays additive: every 1.8.0 field is still there, with the 1.7.x ones the page and the phone read
_P2_TOP = {"schema", "generatedAt", "generatedAtIso", "generatedAtLocal", "timezone", "notCounted", "unknownNames",
           "notices", "pendingImport", "scopeOrder", "machine", "sourceNote", "provenance", "quietPeriodDays",
           "asOfNight", "inputs", "rules", "stateCounts", "stateHours", "finalsUnmatched", "finalsUnmatchedCount",
           "finalsAmbiguous", "finalsAmbiguousCount", "statesKeptFrom", "snapshotRows", "scopes", "askarSplit",
           "targets", "sessions", "events", "calibration", "shelves", "quarantine", "junk", "totals", "colourMeaning",
           "parseFailures", "ledgerMeta", "askarRigs", "rigAttribution", "health", "delta", "reconciliation", "warnings"}
_P2_PROG = {"camera", "target", "tid", "folder", "path", "rel", "lights", "autostacks", "autostackFrames", "processedFiles",
            "processedFinals", "masters", "working", "thumbs", "other", "mosaic", "collectFiles", "collected", "hours",
            "bytes", "sizeAll", "nights", "firstNight", "lastNight", "filters", "exposures", "panels", "gains", "askar",
            "where", "status", "readyOn", "evidence", "action", "calibration", "captureState", "captureStateSource",
            "sample", "framesWithoutExposure", "exposureOverride", "mastersNamed", "finalsNamed", "masterOwnerUncertain",
            "sessions", "readySince", "reason", "finalDate", "newFramesSinceFinal", "stateKeptFrom"}
_P2_CARD = {"target", "label", "camera", "state", "hours", "nights", "lights", "lastNight", "readyOn", "evidence", "action",
            "source", "badges", "rel", "captureState", "sample", "readySince", "reason"}
_P2_SCOPE = {"camera", "id", "frames", "hours", "nights", "bytes", "first", "last", "colour", "order", "kind"}
check("P2 nothing removed or renamed: the record still carries every 1.7.x and 1.8.0 top-level field, programme "
      "field, status-card field and scope field (the phone app reads them), and the four new top-level fields "
      "sit beside them",
      lambda: _P2_TOP <= set(_p2) and {"units", "thisMonth", "recordsUpTo", "activeWindow"} <= set(_p2)
      and all(_P2_PROG <= set(p) for t in _p2["targets"] for p in t["programmes"])
      and all(_P2_CARD <= set(c) for t in _p2["targets"] for c in t["statusCards"])
      and all(_P2_SCOPE <= set(s) for s in _p2["scopes"])
      and all({"id", "name", "codes", "programmes", "statusCards", "readySince", "state", "pendingProgrammes",
               "lastNight"} <= set(t) for t in _p2["targets"])
      and _p2["rules"] == {"quietDays": 14, "sampleMinutes": 30, "activeWindowNights": 30}
      and _p2["stateCounts"] == {"capturing": 3, "ready_to_process": 6, "in_progress": 1, "done": 1, "sample": 1},
      json.dumps([sorted(_P2_TOP - set(_p2)), sorted(set().union(*(_P2_PROG - set(p) for t in _p2.get("targets", [])
                                                                   for p in t.get("programmes", [])))),
                  _p2.get("stateCounts")])[:600])

# after a quiet spell: the camera was LAST on the FRA400, the ZWO rests, and a night out ends the Done moment
with open(os.path.join(P2.archive, "_verify", "mac", "ledger-snapshot.json")) as f:
    _p2_snap = json.load(f)
_p2_snap["files"] = p2_files(askar_wizard=("2026-07-30", "2026-08-02"), askar_m81=("2026-07-20",),
                             iris=("2026-10-04", "2026-10-07"))
with open(os.path.join(P2.archive, "_verify", "mac", "ledger-snapshot.json"), "w") as f:
    json.dump(_p2_snap, f)
_p2b = p2_build()
_p2bu = {u.get("id"): u for u in _p2b.get("units", [])}
check("P2 after a quiet spell the ZWO unit was 'last on' the FRA400 (its newest session, 2 Aug, is outside the "
      "window): onScope still names it, onScopeCurrent is false, the unit rests with no current project; the "
      "S50 Pro's night out of 7 Oct ends the Black Eye's Done moment (latestDone null); the card order holds",
      lambda: [u["id"] for u in _p2b["units"]] == ["ZWO", "S50P", "S30P", "S50"]
      and _p2bu["ZWO"]["onScope"] == "Askar FRA400" and _p2bu["ZWO"]["onScopeId"] == "FRA400"
      and _p2bu["ZWO"]["onScopeCurrent"] is False and _p2bu["ZWO"]["active"] is False
      and _p2bu["ZWO"]["lastOut"] == "2026-08-02" and _p2bu["ZWO"]["current"] == [] and _p2bu["ZWO"]["strip"] == []
      and _p2bu["ZWO"]["moreReady"] == 4 and _p2bu["ZWO"]["colour"] == "#e05a5a"
      and _p2bu["S50P"]["latestDone"] is None and _p2bu["S50P"]["lastOut"] == "2026-10-07"
      and [c["tid"] for c in _p2bu["S50P"]["current"]] == ["NGC7023"]
      and _p2b["recordsUpTo"] == "2026-10-07",
      json.dumps({k: {x: u.get(x) for x in ("onScope", "onScopeCurrent", "active", "lastOut", "moreReady", "latestDone")}
                  for k, u in _p2bu.items()})[:800])
shutil.rmtree(P2.root, ignore_errors=True)

print("\n── Chain SF: the Starfront source, Phase 1 (read only): hours from listings, the tunnel, the roof, the record (1.10.0) ──")
# The hosted S50 Pro's share is a folder in the test root (STARFRONT_SHARE); the
# tunnel probe is the file <root>/starfront-tunnel-up; sc is recorded, never run
# (ASTRO_TEST_SC says what it would have answered); the push is recorded. Each
# check guards one rule of docs/starfront/DESIGN.md. The share's nights are fixed
# (5 to 7 Nov 2026) and the scans that judge windows get a fixed `now`, so the
# checks hold whenever they run.
import math as _sfmath
from datetime import datetime as _sfdt, timezone as _sftz, timedelta as _sftd
SF_NOW = "m.datetime(2026, 11, 7, 9, 0, tzinfo=m.timezone.utc)"        # 03:00 in Texas on 7 Nov: the night of 6 Nov
SF_PUSH = "https://ntfy.example/astro"

def sf_card(key, value, string=False):
    """One 80-column header card (the suite's _card is rebound by an earlier chain)."""
    return (f"{key:<8}= {chr(39) + str(value) + chr(39):<20}" if string else f"{key:<8}= {str(value):>20}").ljust(80)

def sf_fits(path, exptime=30.0, dateobs="2026-11-07T03:00:00", gain=200, lat=31.547, lon=-99.383, ra=83.8, dec=-5.4):
    """A Seestar sub as the Starfront scan reads it: the header cards the sanity
    checks look at (EXPTIME, GAIN, DATE-OBS, SITELAT, SITELONG, RA, DEC)."""
    cards = [sf_card("SIMPLE", "T"), sf_card("BITPIX", 8), sf_card("NAXIS", 0), sf_card("EXPTIME", exptime),
             sf_card("GAIN", gain), sf_card("DATE-OBS", dateobs, string=True)]
    if lat is not None:
        cards += [sf_card("SITELAT", lat), sf_card("SITELONG", lon)]
    if ra is not None:
        cards += [sf_card("RA", ra), sf_card("DEC", dec)]
    cards += [sf_card("CREATOR", "ZWO Seestar S50 Pro", string=True), "END".ljust(80)]
    h = "".join(cards)
    h += " " * (2880 - len(h) % 2880 if len(h) % 2880 else 0)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(h)

def sf_name(target, stamp, exp="30.0", filt="LP", n=1):
    """The real sub name: Light_<target>_<exposure>s_<filter>_<stamp>_<n>.fit"""
    return f"Light_{target}_{exp}s_{filt + '_' if filt else ''}{stamp}_{n}.fit"

def sf_stamp_utc(stamp):
    """DATE-OBS (UTC) that agrees with a stamp on the Texas clock (CST in November)."""
    d = _sfdt.strptime(stamp, "%Y%m%d-%H%M%S") + _sftd(hours=6)
    return d.strftime("%Y-%m-%dT%H:%M:%S")

def sf_env(name):
    e = teh.Env(name, asiair=False, seestar=True)
    shutil.copytree(os.path.join(HERE, "contract"), os.path.join(e.root, "contract"))
    e.share = os.path.join(e.root, "starfront-share")
    e.mw = os.path.join(e.share, "MyWorks")
    e.roof = os.path.join(e.root, "roof-share")
    e.tunnel = os.path.join(e.root, "starfront-tunnel-up")
    os.makedirs(e.mw); os.makedirs(os.path.join(e.roof, "roof"))
    e.env.update({"STARFRONT_SHARE": e.share, "STARFRONT_ROOF_SHARE": e.roof,
                  "ASTRO_CONTRACT_DIR": os.path.join(e.root, "contract"), "ASTRO_SHIP_FOLDER": "pc",
                  "NOTIFY_PUSH_URL": SF_PUSH, "STARFRONT_ROOF_CLOSED_HOURS": "2",
                  "STARFRONT_WAIT_FOR_ROOF": "1",        # the chains below were written when a pull waited for the roof
                  "STARFRONT_AUTO_PULL": "0",            # ...and before the watch pulled at sunrise (1.13.0; chain CN sets it)
                  "STARFRONT_TRUST_WIPED": "0"})         # ...and when an emptied telescope was always left to Brett (1.18.1; chain SF12 pops it)
    return e

def sf_tree(e):
    """Every file on the share with its size and mtime (the test may walk; the engine may not)."""
    out = {}
    for root, _d, files in os.walk(e.share):
        for f in files:
            p = os.path.join(root, f)
            st = os.stat(p)
            out[os.path.relpath(p, e.share)] = (st.st_size, st.st_mtime_ns)
    return out

def sf_last(e):
    return json.load(open(os.path.join(e.state, "starfront-last-scan.json"), encoding="utf-8"))

def sf_scan(e, extra=""):
    """The scan in a child with the fixed now and a known disk (2 MB, 1 MB free)."""
    return probe(e.env, extra + "m.sf_disk_usage = lambda p: (2_000_000, 1_000_000, 1_000_000)\n"
                 f"r = m.run_starfront_scan(now={SF_NOW})\n"
                 "print(json.dumps({'ok': r.get('ok'), 'pushed': r.get('pushed'), 'reason': r.get('reason'),"
                 " 'incomplete': r.get('incomplete'), 'scan': r.get('scan')}))\n")

SF = sf_env("SF")
# M 42: 60 subs of 30 s on the night of 5 Nov, 120 on the night of 6 Nov, plus one
# at 02:00 Texas time on 7 Nov (the night of 6 Nov); its stack, a preview and a
# thumbnail are counted in GB, never as subs
for i in range(60):
    st = f"20261105-21{i // 60:02d}{i % 60:02d}"
    sf_fits(os.path.join(SF.mw, "M 42_sub", sf_name("M 42", st, n=i + 1)), dateobs=sf_stamp_utc(st))
for i in range(120):
    st = f"20261106-2{i // 60}{i % 60:02d}00"
    sf_fits(os.path.join(SF.mw, "M 42_sub", sf_name("M 42", st, n=100 + i)), dateobs=sf_stamp_utc(st))
sf_fits(os.path.join(SF.mw, "M 42_sub", sf_name("M 42", "20261107-020000", n=300)), dateobs=sf_stamp_utc("20261107-020000"))
sf_fits(os.path.join(SF.mw, "M 42", "Stacked_181_M 42_30.0s_LP_20261107-020000.fit"))
with open(os.path.join(SF.mw, "M 42", "Stacked_181_M 42_30.0s_LP_20261107-020000.jpg"), "w") as f:
    f.write("jpeg" * 100)
with open(os.path.join(SF.mw, "M 42_sub", "Light_M 42_30.0s_LP_20261106-200000_100_thn.jpg"), "w") as f:
    f.write("thumb")
# NGC 7023: bare-stamp names (no exposure in the name): the header gives 120 s
for i in range(3):
    sf_fits(os.path.join(SF.mw, "NGC 7023_sub", f"20261106-22{i:02d}00.fit"), exptime=120.0,
            dateobs=sf_stamp_utc(f"20261106-22{i:02d}00"), ra=315.4, dec=68.2)
# M 45 mosaic: _mosaic_sub subs, _mosaic_pt panels and the _mosaic stack are one project
for i in range(6):
    st = f"20261106-2130{i:02d}"
    sf_fits(os.path.join(SF.mw, "M 45_mosaic_sub", sf_name("M 45", st, exp="10.0", filt="IRCUT", n=i + 1)),
            exptime=10.0, dateobs=sf_stamp_utc(st), ra=56.8 + i * 0.5, dec=24.1)
for i in range(2):
    sf_fits(os.path.join(SF.mw, "M 45_mosaic_pt", f"20261106-2140{i:02d}.fit"), exptime=10.0)
sf_fits(os.path.join(SF.mw, "M 45_mosaic", "Stacked_6_M 45_10.0s_IRCUT_20261106-214000.fit"), exptime=10.0)
# Sh2-129: every sanity flag at once (a site 20 degrees off, DATE-OBS 6 h from
# the stamp, 30 s and 60 s mixed, the pointing a degree away the second night)
sf_fits(os.path.join(SF.mw, "Sh2-129_sub", sf_name("Sh2-129", "20261105-230000", n=1)),
        dateobs="2026-11-05T23:00:00", lat=51.4, lon=-0.9, ra=312.0, dec=60.0)
sf_fits(os.path.join(SF.mw, "Sh2-129_sub", sf_name("Sh2-129", "20261106-230000", exp="60.0", n=2)), exptime=60.0,
        dateobs="2026-11-06T23:00:00", lat=51.4, lon=-0.9, ra=313.0, dec=60.0)
# a name the contract doesn't know, a Seestar mode folder, the dark library
sf_fits(os.path.join(SF.mw, "Blobby Thing_sub", sf_name("Blobby Thing", "20261106-200000", n=1)), dateobs=sf_stamp_utc("20261106-200000"))
sf_fits(os.path.join(SF.mw, "Lunar_photo", "Moon_001.fit"))
os.makedirs(os.path.join(SF.share, "darklibrary"))
for i in range(3):
    with open(os.path.join(SF.share, "darklibrary", f"dark_{i}.fit"), "wb") as f:
        f.write(b"d" * 1000)
# a home S50 Pro, plugged into this PC, with a sub of the same name as a Starfront one
teh.make_seestar_fits(os.path.join(SF.myworks, "M 42_sub", sf_name("M 42", "20261106-200000", n=100)),
                      creator="ZWO Seestar S50 Pro", exptime=30.0, dateobs="2026-11-06T20:00:00")
SF_TREE0 = sf_tree(SF)
_sf_home0 = SF.run("--scan-only")

# 1. fail closed without the zone
_r = SF.run("--starfront-scan", extra_env={"STARFRONT_TZ": "Nowhere/Nothing"})
_rw = SF.run("--starfront-watch", extra_env={"STARFRONT_TZ": "Nowhere/Nothing"})
check("SF the zone check fails closed: with a zone that can't be loaded the scan and the watch stop with exit 1, "
      "say to install tzdata (the py -3 -m pip line), and write no Starfront state",
      _r.returncode == 1 and "tzdata" in _r.stdout + _r.stderr and "pip install --user tzdata" in _r.stdout + _r.stderr
      and _rw.returncode == 1 and "tzdata" in _rw.stdout + _rw.stderr
      and not any(f.startswith("starfront-") for f in (os.listdir(SF.state) if os.path.isdir(SF.state) else [])),
      f"rc={_r.returncode} {(_r.stdout + _r.stderr)[-300:]}")

# 2. the share path rules
_sfp = probe(SF.env, "print(json.dumps({'drive': m._starfront_share_ok('Z:\\\\MyWorks'), 'unc': m._starfront_share_ok('\\\\\\\\10.15.10.212\\\\EMMC Images'),"
                     " 'long': m._starfront_share_ok('\\\\\\\\?\\\\UNC\\\\10.15.10.212\\\\EMMC Images'), 'plain': m._starfront_share_ok('/Volumes/Seestar'),"
                     " 'root': m._starfront_share_ok(m.STARFRONT_SHARE),"
                     " 'esc': m.sf_inside('\\\\\\\\h\\\\s\\\\MyWorks\\\\..\\\\darklibrary\\\\x.fit', '\\\\\\\\h\\\\s\\\\MyWorks'),"
                     " 'esc2': m.sf_inside('/share/MyWorks/../darklibrary', '/share/MyWorks'),"
                     " 'in': m.sf_inside('/share/MyWorks/M 42_sub/x.fit', '/share/MyWorks')}))\n")
check("SF a mapped drive letter is refused in plain words (the UNC path is named), a UNC path is accepted, "
      "a plain Mac path is not, and in test mode the folder inside the root stands in for the share",
      lambda: _sfp["drive"][0] is False and "mapped drive" in _sfp["drive"][1] and "\\\\10.15.10.212\\EMMC Images" in _sfp["drive"][1]
      and _sfp["unc"][0] is True and _sfp["long"][0] is True and _sfp["plain"][0] is False and _sfp["root"][0] is True,
      json.dumps(_sfp))
check("SF a path that climbs out of MyWorks ('..', on a UNC root or any other) is refused by its spelling; a "
      "path inside is accepted", lambda: _sfp["esc"] is False and _sfp["esc2"] is False and _sfp["in"] is True, json.dumps(_sfp))

# 3. the tunnel must be up before anything is listed
_r = SF.run("--starfront-scan")
check("SF with the tunnel down (no probe, no service: ASTRO_TEST_SC missing) the scan says why, exits 1 and "
      "lists nothing: no inventory, no last scan; the missing service is said once (one notify, one push)",
      _r.returncode == 1 and "not installed" in _r.stdout + _r.stderr
      and not os.path.exists(os.path.join(SF.state, "starfront-inventory.json"))
      and not os.path.exists(os.path.join(SF.state, "starfront-last-scan.json"))
      and len(teh.os_calls(SF.root, "notify")) == 1 and len(teh.os_calls(SF.root, "push")) == 1
      and [c["verb"] for c in teh.os_calls(SF.root, "sc")] == ["query"],
      f"rc={_r.returncode} {(_r.stdout + _r.stderr)[-300:]} {teh.os_calls(SF.root)}")
open(SF.tunnel, "w").close()

# 4. the scan itself
_s1 = sf_scan(SF)
_sc = _s1.get("scan") or {}
_pr = {p["name"]: p for p in _sc.get("projects", [])}
check("SF hours come from the filenames alone: M 42 has 181 subs of 30 s (1.51 h) over two nights, its stack, "
      "preview and thumbnail count in GB (0.0 here) but not as subs; one stack; the Lunar mode folder is not a project",
      lambda: _s1["ok"] is True and _pr["M 42"]["subs"] == 181 and _pr["M 42"]["hours"] == 1.51
      and _pr["M 42"]["stacks"] == 1 and _pr["M 42"]["panels"] == 0
      and _pr["M 42"]["gb"] == 0.0 and "Lunar_photo" not in _pr and _pr["M 42"]["tid"] == "M42"
      and _pr["M 42"]["target"] == "Orion Nebula (M 42)" and _pr["M 42"]["codes"] == ["M 42", "NGC 1976"]
      and _pr["M 42"]["flags"] == [] and _pr["M 42"]["byFilter"] == {"LP": 1.51},
      json.dumps(_s1)[:1500])
check("SF nights are the site's: the sub stamped 02:00 on 7 Nov belongs to the night of 6 Nov (121 subs, 1.01 h), "
      "the 5 Nov night has 60 (0.5 h); firstNight and lastNight follow",
      lambda: [(n["night"], n["subs"], n["hours"]) for n in _pr["M 42"]["nights"]] == [("2026-11-05", 60, 0.5), ("2026-11-06", 121, 1.008)]
      and _pr["M 42"]["firstNight"] == "2026-11-05" and _pr["M 42"]["lastNight"] == "2026-11-06",
      json.dumps(_pr.get("M 42", {}).get("nights")))
check("SF a name without an exposure is read for its header block (EXPTIME 120 s), once, and cached: NGC 7023's "
      "three bare-stamp subs give 0.1 h; the header cache holds them; the first sub of every project per night "
      "was read too (one read per project per night: 9 reads in all, one bare-stamp sub being both)",
      lambda: _pr["NGC 7023"]["hours"] == 0.1 and _pr["NGC 7023"]["subs"] == 3 and _sc["headerReads"] == 9
      and set(json.load(open(os.path.join(SF.state, "starfront-headers.json")))["entries"]) >= {
          "MyWorks/NGC 7023_sub/20261106-220000.fit", "MyWorks/NGC 7023_sub/20261106-220100.fit",
          "MyWorks/NGC 7023_sub/20261106-220200.fit", "MyWorks/M 42_sub/" + sf_name("M 42", "20261105-210000", n=1)},
      json.dumps([_pr.get("NGC 7023"), _sc.get("headerReads")])[:800])
check("SF a mosaic is one project from its three folders: M 45_mosaic has the 6 subs of _mosaic_sub (0.1 h, IRCUT), "
      "the 2 panel stacks of _mosaic_pt and the stack of _mosaic; it is marked mosaic and named so",
      lambda: _pr["M 45_mosaic"]["subs"] == 6 and _pr["M 45_mosaic"]["panels"] == 2 and _pr["M 45_mosaic"]["stacks"] == 1
      and _pr["M 45_mosaic"]["mosaic"] is True and _pr["M 45_mosaic"]["target"] == "Pleiades (M 45) (mosaic)"
      and _pr["M 45_mosaic"]["byFilter"] == {"IRCUT": 0.02} and _pr["M 45_mosaic"]["hours"] == 0.02
      and "pointing-moved" not in _pr["M 45_mosaic"]["flags"],
      json.dumps(_pr.get("M 45_mosaic"))[:600])
check("SF the sanity flags: Sh2-129 is flagged site-mismatch (SITELAT 51.4), clock-mismatch (DATE-OBS 6 h from the "
      "stamp), mixed-settings (30 s and 60 s) and pointing-moved (a degree between its nights); a name the contract "
      "doesn't know is flagged unknown-name and kept as it is; M 42 has no flag",
      lambda: set(_pr["Sh2-129"]["flags"]) == {"site-mismatch", "clock-mismatch", "mixed-settings", "pointing-moved"}
      and _pr["Blobby Thing"]["flags"] == ["unknown-name"] and _pr["Blobby Thing"]["target"] == "Blobby Thing"
      and _pr["Blobby Thing"]["tid"] is None and _pr["M 42"]["flags"] == [] and _pr["NGC 7023"]["flags"] == [],
      json.dumps({k: p.get("flags") for k, p in _pr.items()}))
check("SF the clock line: each project carries the stamp beside DATE-OBS so rollout step 1 can judge the Seestar's "
      "clock (M 42 agrees to the minute, Sh2-129 differs by 360 min), and the record says 'filename, unconfirmed'",
      lambda: _pr["M 42"]["clock"]["agree"] is True and _pr["M 42"]["clock"]["differenceMinutes"] == 0
      and _pr["M 42"]["clock"]["stamp"] == "20261106-200000" and _pr["M 42"]["clock"]["dateObs"] == "2026-11-07T02:00:00"
      and _pr["Sh2-129"]["clock"]["agree"] is False and abs(_pr["Sh2-129"]["clock"]["differenceMinutes"]) == 360
      and _sc["clock"] == "filename, unconfirmed",
      json.dumps([_pr.get("M 42", {}).get("clock"), _pr.get("Sh2-129", {}).get("clock")]))
_sf_rate = (0.5 + 1.008) / 2
check("SF target, per cent and ETA: 20 h by default, 7.5%, and the ETA from the hours per night with data in the "
      "last 14 nights (two nights, 0.75 h each: about 25 more nights, dated from tonight); the mosaic's 0.02 h "
      "gives a long ETA; the status is collecting",
      lambda: _pr["M 42"]["targetHours"] == 20 and _pr["M 42"]["percent"] == 7.5 and _pr["M 42"]["status"] == "collecting"
      and _pr["M 42"]["eta"]["nights"] == _sfmath.ceil((20 - 1.51) / _sf_rate)
      and _pr["M 42"]["eta"]["date"] == "2026-12-01" and _pr["M 45_mosaic"]["eta"]["nights"] > 100,
      json.dumps([_pr.get("M 42", {}).get("eta"), _pr.get("M 42", {}).get("percent")]))
check("SF storage and the forecast: used, free and total from the share's disk (2 MB here), GB per night from the "
      "last 14 nights, 'full in N nights' from the free space and that rate, and pullNow when N is under 5; the "
      "dark library is counted (3 files, 3 KB) but never listed below its top level",
      lambda: _sc["storage"]["totalGb"] == 0.0 and _sc["storage"]["freeGb"] == 0.0
      and _sc["storage"]["fullInNights"] is not None and _sc["storage"]["fullInNights"] < 5 and _sc["storage"]["pullNow"] is True
      and _sc["darklibrary"]["files"] == 3 and _sc["darklibrary"]["bytes"] == 3000 and _sc["darklibrary"]["newestMtime"],
      json.dumps([_sc.get("storage"), _sc.get("darklibrary")]))
check("SF the scan writes only its own four state files (inventory, headers, status, last scan), never a ledger, "
      "and every listed file sits in the inventory keyed by path with its size and mtime",
      lambda: {f for f in os.listdir(SF.state) if f.startswith("starfront-")} == {
          "starfront-inventory.json", "starfront-headers.json", "starfront-status.json", "starfront-last-scan.json"}
      and not os.path.exists(os.path.join(SF.state, "ledger.json"))
      and all(e.get("size") and e.get("mtimeNs") for e in json.load(open(os.path.join(SF.state, "starfront-inventory.json")))["entries"].values())
      and len(json.load(open(os.path.join(SF.state, "starfront-inventory.json")))["entries"]) == _sc["files"],
      str(sorted(os.listdir(SF.state))))

# 5. the cache: an unchanged file is not re-parsed, a changed one is
_sf_bare = os.path.join(SF.mw, "NGC 7023_sub", "20261106-220100.fit")
_sf_st = os.stat(_sf_bare)
sf_fits(_sf_bare, exptime=600.0, dateobs=sf_stamp_utc("20261106-220100"), ra=315.4, dec=68.2)     # same size, new bytes
os.utime(_sf_bare, ns=(_sf_st.st_atime_ns, _sf_st.st_mtime_ns))                                    # ...mtime put back
_s2 = sf_scan(SF)
_pr2 = {p["name"]: p for p in _s2["scan"]["projects"]}
check("SF an entry unchanged in size and mtime keeps its cached facts: the second scan parses nothing, reads no "
      "header, and NGC 7023 still counts the cached 120 s although the file's bytes now say 600 s",
      lambda: _s2["scan"]["parsed"] == 0 and _s2["scan"]["reused"] == _s1["scan"]["files"] and _s2["scan"]["headerReads"] == 0
      and _pr2["NGC 7023"]["hours"] == 0.1,
      json.dumps([_s2["scan"].get("parsed"), _s2["scan"].get("reused"), _s2["scan"].get("headerReads"), _pr2.get("NGC 7023", {}).get("hours")]))
os.utime(_sf_bare, ns=(_sf_st.st_atime_ns, _sf_st.st_mtime_ns + 2_000_000_000))                    # a newer mtime: changed
SF_TREE0[os.path.relpath(_sf_bare, SF.share)] = (os.stat(_sf_bare).st_size, os.stat(_sf_bare).st_mtime_ns)   # the test's own change
_s3 = sf_scan(SF)
_pr3 = {p["name"]: p for p in _s3["scan"]["projects"]}
check("SF a changed file (a newer mtime) is parsed and its header read again: NGC 7023 now counts 600 s for that "
      "sub (0.23 h); nothing else was re-read",
      lambda: _s3["scan"]["parsed"] == 1 and _s3["scan"]["headerReads"] == 1 and _pr3["NGC 7023"]["hours"] == 0.23,
      json.dumps([_s3["scan"].get("parsed"), _s3["scan"].get("headerReads"), _pr3.get("NGC 7023", {}).get("hours")]))

# 6. targets and the one-time push
_n_push0 = len(teh.os_calls(SF.root, "push"))
_rt = SF.run("--starfront-target", "M 42", "1")
_rt2 = SF.run("--starfront-target", "Blobby Thing", "0.005")
_rt4 = SF.run("--starfront-target", "M 45", "0.01")            # the object's target covers its mosaic project
_s4 = sf_scan(SF)
_pr4 = {p["name"]: p for p in _s4["scan"]["projects"]}
_pushes = teh.os_calls(SF.root, "push")[_n_push0:]
check("SF --starfront-target writes starfront-targets.json keyed by the contract's canonical name ('Orion Nebula "
      "(M 42)' for 'M 42'; an unknown name as given), and the override wins over the default: M 42 at 1 h is "
      "ready (150.8%), the Blobby Thing at 0.005 h is ready too; a mosaic shares its object's target ('M 45' at "
      "0.01 h makes M 45_mosaic ready)",
      lambda: _rt.returncode == 0 and _rt2.returncode == 0 and _rt4.returncode == 0
      and _pr4["M 45_mosaic"]["targetHours"] == 0.01 and _pr4["M 45_mosaic"]["status"] == "ready"
      and json.load(open(os.path.join(SF.state, "starfront-targets.json")))["Orion Nebula (M 42)"] == 1
      and json.load(open(os.path.join(SF.state, "starfront-targets.json")))["Blobby Thing"] == 0.005
      and _pr4["M 42"]["status"] == "ready" and _pr4["M 42"]["targetHours"] == 1 and _pr4["M 42"]["percent"] == 150.8
      and _pr4["M 42"]["eta"] is None and _pr4["Blobby Thing"]["status"] == "ready" and _pr4["NGC 7023"]["status"] == "collecting",
      f"{_rt.stdout + _rt.stderr} {json.dumps({k: (p.get('status'), p.get('targetHours')) for k, p in _pr4.items()})}")
check("SF one push per crossing: the scan that first finds M 42, the Blobby Thing and the M 45 mosaic ready pushes "
      "once each ('M 42 ready: 1.5 of 1 h on the Starfront Seestar') and records notifiedReadyAt; the push went to "
      "NOTIFY_PUSH_URL and was recorded, never sent",
      lambda: sorted(p["text"] for p in _pushes) == ["Blobby Thing ready: 0.0 of 0.005 h on the Starfront Seestar",
                                                     "M 42 ready: 1.5 of 1 h on the Starfront Seestar",
                                                     "M 45_mosaic ready: 0.0 of 0.01 h on the Starfront Seestar"]
      and all(p["url"] == SF_PUSH and p["title"] == "Starfront" for p in _pushes)
      and _pr4["M 42"]["notifiedReadyAt"] and sorted(_s4["pushed"]) == ["Blobby Thing", "M 42", "M 45_mosaic"],
      json.dumps(_pushes))
_s5 = sf_scan(SF)
check("SF a second scan with the project still ready pushes nothing more",
      lambda: _s5["pushed"] == [] and len(teh.os_calls(SF.root, "push")) == _n_push0 + 3, json.dumps(_s5.get("pushed")))
SF.run("--starfront-target", "M 42", "100")
_s6 = sf_scan(SF)
SF.run("--starfront-target", "M 42", "1")
_s7 = sf_scan(SF)
check("SF raising the target above the hours clears the mark (M 42 collecting again at 100 h, notifiedReadyAt "
      "null), so the next crossing, when the target comes back down, pushes again",
      lambda: {p["name"]: p for p in _s6["scan"]["projects"]}["M 42"]["status"] == "collecting"
      and {p["name"]: p for p in _s6["scan"]["projects"]}["M 42"]["notifiedReadyAt"] is None and _s6["pushed"] == []
      and _s7["pushed"] == ["M 42"] and len(teh.os_calls(SF.root, "push")) == _n_push0 + 4,
      json.dumps([_s6.get("pushed"), _s7.get("pushed")]))
SF.run("--starfront-target", "M 42", "0")
SF.run("--starfront-target", "M 45", "0")
_rt3 = SF.run("--starfront-target", "M 42", "lots")
check("SF a target of 0 removes the override (the default 20 h is back) and a target that isn't a number is "
      "refused (exit 2)", lambda: "Orion Nebula (M 42)" not in json.load(open(os.path.join(SF.state, "starfront-targets.json")))
      and _rt3.returncode == 2 and "number of hours" in _rt3.stdout + _rt3.stderr, _rt3.stdout + _rt3.stderr)

# 7. the sun and the site's night
_sun = probe(SF.env, "tz = m.sf_zone()\n"
                     "d = lambda *a: m.datetime(*a, tzinfo=tz)\n"
                     "print(json.dumps({'dusk': m.sf_sun_altitude(31.54733, -99.38273, d(2026, 10, 30, 20, 12)),"
                     " 'dawn': m.sf_sun_altitude(31.54733, -99.38273, d(2026, 10, 31, 6, 30)),"
                     " 'noon': m.sf_is_daytime(d(2026, 10, 30, 13, 0)), 'night': m.sf_is_daytime(d(2026, 10, 30, 22, 0)),"
                     " 'dark': m.sf_is_dark(d(2026, 10, 30, 22, 0)), 'twilight': m.sf_is_dark(d(2026, 10, 30, 19, 30)),"
                     " 'darkHours': m.sf_dark_hours('2026-10-30', tz),"
                     " 'nightUtc': m.sf_night_of(m.datetime(2026, 11, 7, 15, 0, tzinfo=m.timezone.utc), tz),"
                     " 'nightStamp': m.sf_night_from_stamp('20261107-020000', tz),"
                     " 'nightEve': m.sf_night_from_stamp('20261106-230000', tz)}))\n")
check("SF the sun at the site (NOAA's steps, no dependency): astronomical dusk and dawn on 30 Oct 2026 fall at "
      "20:12 and 06:30 Texas time as time.starfront.tools says (minus 18 degrees within a quarter of a degree); "
      "noon is daytime, 22:00 is dark, 19:30 is twilight; the night holds about 10.3 dark hours",
      lambda: abs(_sun["dusk"] + 18) < 0.25 and abs(_sun["dawn"] + 18) < 0.25 and _sun["noon"] is True
      and _sun["night"] is False and _sun["dark"] is True and _sun["twilight"] is False and 10.0 <= _sun["darkHours"] <= 10.6,
      json.dumps(_sun))
check("SF a night is the site's, not this PC's: 15:00 UTC on 7 Nov is 09:00 in Texas, the night of 6 Nov (the UK "
      "clock would say 7 Nov); a stamp of 02:00 on 7 Nov is the night of 6 Nov; 23:00 on 6 Nov is too",
      lambda: _sun["nightUtc"] == "2026-11-06" and _sun["nightStamp"] == "2026-11-06" and _sun["nightEve"] == "2026-11-06",
      json.dumps(_sun))

# 8. the tunnel: every branch of ensure_tunnel, with sc recorded, never run
_tun = probe(SF.env,
    "import threading, time\n"
    "probe_f = os.path.join(m.TEST_ROOT, 'starfront-tunnel-up'); hold = os.path.join(m.STATE_DIR, 'starfront-vpn-hold')\n"
    "calls = os.path.join(m.TEST_ROOT, 'os-calls.jsonl')\n"
    "def n(): return sum(1 for _ in open(calls)) if os.path.exists(calls) else 0\n"
    "res, marks = {}, {}\n"
    "def step(k, fn):\n"
    "    a = n(); res[k] = fn(); marks[k] = (a, n())\n"
    "step('up', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05))\n"
    "os.remove(probe_f)\n"
    "open(hold, 'w').close(); step('hold', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05)); os.remove(hold)\n"
    "m.STARFRONT_VPN_MODE = 'never'; step('never', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05)); m.STARFRONT_VPN_MODE = 'on-demand'\n"
    "os.environ['ASTRO_TEST_SC'] = 'missing'\n"
    "step('missing1', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05)); step('missing2', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05))\n"
    "os.environ['ASTRO_TEST_SC'] = 'denied'\n"
    "step('denied1', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05)); step('denied2', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05))\n"
    "os.environ['ASTRO_TEST_SC'] = 'running'; step('running', lambda: m.ensure_tunnel(timeout=0.3, poll=0.05))\n"
    "os.environ['ASTRO_TEST_SC'] = 'stopped'\n"
    "t = threading.Timer(0.4, lambda: open(probe_f, 'w').close()); t.start()\n"
    "t0 = time.monotonic(); step('started', lambda: m.ensure_tunnel(timeout=10, poll=0.05)); res['startedIn'] = time.monotonic() - t0\n"
    "os.remove(probe_f)\n"
    "st = m.sf_status_read(); st['tunnel']['lastOk'] = m._utc_iso(m._utc_now() - m.timedelta(hours=13)); st['tunnel']['downAlertedAt'] = None; m.sf_status_write(st)\n"
    "m.STARFRONT_VPN_MODE = 'never'\n"
    "step('long1', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05)); step('long2', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05))\n"
    "open(probe_f, 'w').close(); step('recover', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05)); step('recover2', lambda: m.ensure_tunnel(timeout=0.1, poll=0.05))\n"
    "res['status'] = m.sf_status_read()['tunnel']\n"
    "print(json.dumps({'res': res, 'marks': marks}))\n")
_sfc = teh.os_calls(SF.root)
def _tc(k, kind):
    a, b = _tun["marks"][k]
    return [c for c in _sfc[a:b] if c["kind"] == kind]
_tr = _tun["res"]
check("SF tunnel up by the probe: with the probe answering (the file in test mode) the tunnel is up at once, "
      "no sc call, lastOk written",
      lambda: _tr["up"]["up"] is True and _tc("up", "sc") == [] and _tr["status"]["lastOk"], json.dumps(_tun)[:600])
check("SF the hold flag (starfront-vpn-hold) and mode 'never' each mean the tunnel is not started: False with the "
      "reason, no sc call, no alert",
      lambda: _tr["hold"]["up"] is False and "vpn-hold" in _tr["hold"]["reason"] and _tc("hold", "sc") == [] and _tc("hold", "notify") == []
      and _tr["never"]["up"] is False and "never" in _tr["never"]["reason"] and _tc("never", "sc") == [] and _tc("never", "notify") == [],
      json.dumps([_tr.get("hold"), _tr.get("never")]))
check("SF a missing tunnel service: sc query recorded (never run), the reason 'WireGuard tunnel service not "
      "installed', one alert (a notify and a push) the first time and none the second",
      lambda: _tr["missing1"]["up"] is False and "not installed" in _tr["missing1"]["reason"]
      and [c["verb"] for c in _tc("missing1", "sc")] == ["query"] and _tc("missing1", "sc")[0]["service"] == "WireGuardTunnel$BrettJohnson-B15"
      and len(_tc("missing1", "notify")) == 1 and len(_tc("missing1", "push")) == 1
      and _tc("missing2", "notify") == [] and _tc("missing2", "push") == [] and [c["verb"] for c in _tc("missing2", "sc")] == ["query"],
      json.dumps([_tr.get("missing1"), _tc("missing1", "sc"), _tc("missing1", "notify")]))
check("SF sc start is recorded, never run: a stopped service gets sc query then sc start recorded, and once the "
      "probe answers the tunnel is up with started true (this run started it; the tool never stops one)",
      lambda: _tr["started"]["up"] is True and _tr["started"]["started"] is True
      and [c["verb"] for c in _tc("started", "sc")] == ["query", "start"] and 0.3 < _tr["startedIn"] < 8,
      json.dumps([_tr.get("started"), _tc("started", "sc")]))
check("SF access denied from sc start means 'start the tunnel yourself' (with the one-off sc config start= auto "
      "line), one alert, none the second time; a running service with the Seestar silent polls to the timeout "
      "and says the service is running",
      lambda: _tr["denied1"]["up"] is False and "start the tunnel yourself" in _tr["denied1"]["reason"]
      and "start= auto" in _tr["denied1"]["reason"] and len(_tc("denied1", "notify")) == 1 and _tc("denied2", "notify") == []
      and [c["verb"] for c in _tc("denied1", "sc")] == ["query", "start"]
      and _tr["running"]["up"] is False and "running" in _tr["running"]["reason"] and [c["verb"] for c in _tc("running", "sc")] == ["query"],
      json.dumps([_tr.get("denied1"), _tr.get("running")]))
check("SF lastOk and the 12 h alert: down for 13 h gives one alert (not two); the recovery gives one alert and "
      "clears the mark; lastOk moves to now",
      lambda: len(_tc("long1", "notify")) == 1 and "13 h" in _tc("long1", "notify")[0]["message"] and _tc("long2", "notify") == []
      and _tr["recover"]["up"] is True and len(_tc("recover", "notify")) == 1 and "back up" in _tc("recover", "notify")[0]["message"]
      and _tc("recover2", "notify") == [] and _tr["status"]["downAlertedAt"] is None,
      json.dumps([_tc("long1", "notify"), _tc("recover", "notify"), _tr.get("status")]))
_drop = probe(SF.env, "e = OSError(53, 'x'); e.winerror = 53\n"
                      "f = OSError(2, 'x'); f.winerror = 2\n"
                      "print(json.dumps({'w53': m.sf_is_link_drop(e), 'w2': m.sf_is_link_drop(f), 'plain': m.sf_is_link_drop(OSError(5, 'x')),"
                      " 'stall': m.sf_is_link_drop(m.StarfrontStall()), 'word': m.sf_is_link_drop('stall'),"
                      " 'secs': m.sf_is_link_drop(130), 'few': m.sf_is_link_drop(5), 'none': m.sf_is_link_drop(None),"
                      " 'all': [m.sf_is_link_drop(type('E', (OSError,), {})(1, 'x')) for _ in [0]][0]}))\n")
check("SF a dropped link is classified by progress and by the Windows errors 53, 59, 64, 67, 121 and 1231: winerror 53 "
      "is a drop, winerror 2 and a plain OSError are not; a StarfrontStall, the word 'stall' and 130 s without "
      "progress are drops, 5 s is not",
      lambda: _drop["w53"] is True and _drop["w2"] is False and _drop["plain"] is False and _drop["stall"] is True
      and _drop["word"] is True and _drop["secs"] is True and _drop["few"] is False and _drop["none"] is False,
      json.dumps(_drop))

# 9. the roof reader
_sf_roof_dir = os.path.join(SF.roof, "roof")
with open(os.path.join(_sf_roof_dir, "B15.json"), "w") as f:
    json.dump({"building": 15, "roof": "open", "state_update": "2026-11-07T01:00:00Z"}, f)
_roof = probe(SF.env, f"sys.path.insert(0, {json.dumps(HERE)})\nimport test_env_helper as teh2\n"
                      "r1 = m.read_roof(); closed = m._SF_ROOF_LAST.closed\n"
                      "held = True\n"
                      "try:\n    with teh2.held_exclusively(r1['file']): pass\nexcept OSError as e: held = str(e)\n"
                      "import time\n"
                      "p2 = os.path.join(m.STARFRONT_ROOF_SHARE, 'roof', 'status.txt'); open(p2, 'w').write('building=15\\nroof=closed\\nupdated=2026-11-07T02:00:00Z\\n')\n"
                      "t = time.time() + 10; os.utime(p2, (t, t))\n"
                      "r2 = m.read_roof()\n"
                      "p3 = os.path.join(m.STARFRONT_ROOF_SHARE, 'roof', 'roof.txt'); open(p3, 'w').write('Roof B15 is OPEN\\n')\n"
                      "t = time.time() + 20; os.utime(p3, (t, t))\n"
                      "r3 = m.read_roof()\n"
                      "os.remove(p2); os.remove(p3)\n"
                      "rows = m.sf_roof_log()\n"
                      "print(json.dumps({'r1': r1, 'closed': closed, 'held': held, 'r2': r2, 'r3': r3, 'rows': rows}))\n")
check("SF read_roof opens the roof file read only and closes it at once: after the read the file object is closed "
      "and (on Windows) the file can be held exclusively; it parses JSON ({'roof': 'open'} with its state_update "
      "as 'since'), key=value lines ('roof=closed') and plain words ('Roof B15 is OPEN'); the newest file under "
      "roof\\ is the one read",
      lambda: _roof["r1"]["state"] == "open" and _roof["r1"]["since"] == "2026-11-07T01:00:00Z" and _roof["closed"] is True
      and _roof["held"] is True and _roof["r2"]["state"] == "closed" and _roof["r2"]["since"] == "2026-11-07T02:00:00Z"
      and _roof["r3"]["state"] == "open" and os.path.basename(_roof["r3"]["file"]) == "roof.txt",
      json.dumps(_roof)[:900])
check("SF every reading is appended to starfront-roof.jsonl with its time, state, since and the raw text, so "
      "rollout step 1 can fix the parser against the real file",
      lambda: [r["state"] for r in _roof["rows"]] == ["open", "closed", "open"]
      and "roof=closed" in _roof["rows"][1]["raw"] and '"roof": "open"' in _roof["rows"][0]["raw"]
      and all(r.get("at") and r.get("file") for r in _roof["rows"]),
      json.dumps(_roof.get("rows"))[:600])

# 10. the watch: daytime exits at once; at night the silent alert once per night
for d in os.listdir(SF.mw):
    if d.endswith("_sub"):
        _t = _sfdt(2026, 11, 7, 3, 0, tzinfo=_sftz.utc).timestamp()        # the newest sub at 21:00 Texas time
        os.utime(os.path.join(SF.mw, d), (_t, _t))
os.remove(SF.tunnel)
# (Phase 2: the watch also runs the scan once a day; here the scan for the night
# of 6 Nov is marked as already done, so this check is the plain daytime exit.
# The daily scan has its own checks further down.)
probe(SF.env, "st = m.sf_status_read(); st['dailyScanNight'] = '2026-11-06'; m.sf_status_write(st)\nprint('{}')\n")
_n_calls = len(teh.os_calls(SF.root))
_wd = probe(SF.env, "r = m.run_starfront_watch(now=m.datetime(2026, 11, 7, 18, 0, tzinfo=m.timezone.utc))\nprint(json.dumps(r))\n")
check("SF the watch in daytime at the site (12:00 Texas time), with the night's scan already done, exits at "
      "once: no tunnel probe, no sc, no roof reading, no push, exit 0",
      lambda: _wd["ok"] is True and _wd["daytime"] is True and len(teh.os_calls(SF.root)) == _n_calls
      and [r["state"] for r in _roof["rows"]] == [r["state"] for r in (json.loads(ln) for ln in open(os.path.join(SF.state, "starfront-roof.jsonl")))],
      json.dumps(_wd))
open(SF.tunnel, "w").close()
_wn = probe(SF.env,
    "res = {}\n"
    "res['a'] = m.run_starfront_watch(now=m.datetime(2026, 11, 7, 6, 0, tzinfo=m.timezone.utc))\n"     # 00:00 Texas, dark, roof open, 3 h silent
    "res['b'] = m.run_starfront_watch(now=m.datetime(2026, 11, 7, 6, 20, tzinfo=m.timezone.utc))\n"    # the same night: no second push
    "open(os.path.join(m.STARFRONT_ROOF_SHARE, 'roof', 'B15.json'), 'w').write('{\"roof\": \"closed\"}')\n"
    "res['c'] = m.run_starfront_watch(now=m.datetime(2026, 11, 8, 6, 0, tzinfo=m.timezone.utc))\n"     # next night, roof closed: not silent
    "open(os.path.join(m.STARFRONT_ROOF_SHARE, 'roof', 'B15.json'), 'w').write('{\"roof\": \"open\"}')\n"
    "res['d'] = m.run_starfront_watch(now=m.datetime(2026, 11, 8, 6, 20, tzinfo=m.timezone.utc))\n"    # next night, open, silent: once more
    "t = m.datetime(2026, 11, 9, 5, 50, tzinfo=m.timezone.utc).timestamp()\n"
    "[os.utime(os.path.join(m.STARFRONT_SHARE, 'MyWorks', d), (t, t)) for d in os.listdir(os.path.join(m.STARFRONT_SHARE, 'MyWorks')) if d.endswith('_sub')]\n"
    "res['e'] = m.run_starfront_watch(now=m.datetime(2026, 11, 9, 6, 0, tzinfo=m.timezone.utc))\n"     # a sub 10 min ago: not silent
    "res['f'] = m.run_starfront_watch(now=m.datetime(2026, 11, 9, 0, 30, tzinfo=m.timezone.utc))\n"    # 18:30 Texas: twilight, not dark
    "res['status'] = m.sf_status_read().get('silentAlertedNight')\n"
    "print(json.dumps(res))\n")
_wp = [c for c in teh.os_calls(SF.root, "push") if c["text"].startswith("B15 open")]
check("SF the 'Seestar silent' alert: at night with the roof open, the sky dark and no new sub for 90 minutes the "
      "watch pushes 'B15 open but no new subs since 21:00' once; the same night again pushes nothing; the next "
      "night with the roof closed nothing; open again, once more; a sub 10 minutes old is not silent; twilight "
      "(18:30 Texas time) is not dark",
      lambda: _wn["a"]["pushed"] is True and _wn["a"]["silent"] is True and _wn["a"]["dark"] is True
      and _wn["b"]["pushed"] is False and _wn["b"]["silent"] is True
      and _wn["c"]["pushed"] is False and _wn["c"]["silent"] is False and _wn["c"]["roof"]["state"] == "closed"
      and _wn["d"]["pushed"] is True and _wn["e"]["pushed"] is False and _wn["e"]["silent"] is False
      and _wn["f"]["dark"] is False and _wn["f"]["silent"] is False and _wn["f"]["daytime"] is False
      and [p["text"] for p in _wp] == ["B15 open but no new subs since 21:00", "B15 open but no new subs since 21:00"]
      and _wn["status"] == "2026-11-07",
      json.dumps(_wn)[:1200])

# 11. the pause flag, the listing error, nothing written on the share
open(os.path.join(SF.state, "starfront-pause"), "w").close()
_s8 = sf_scan(SF)
_sec = probe(SF.env, f"print(json.dumps(m.starfront_section(now={SF_NOW})))\n")
check("SF the pause flag (starfront-pause in the state folder) is reported: the scan still lists (read only) and "
      "says so, the scan file and the record's section carry paused true, and the hold flag false",
      lambda: _s8["ok"] is True and _s8["scan"]["paused"] is True and _sec["paused"] is True and _sec["tunnel"]["hold"] is False,
      json.dumps([_s8.get("ok"), _s8["scan"].get("paused"), _sec.get("paused")]))
os.remove(os.path.join(SF.state, "starfront-pause"))
_inv_before = open(os.path.join(SF.state, "starfront-inventory.json"), "rb").read()
_last_before = open(os.path.join(SF.state, "starfront-last-scan.json"), "rb").read()
_hdr_before = open(os.path.join(SF.state, "starfront-headers.json"), "rb").read()
_s9 = sf_scan(SF, "os.environ['ASTRO_TEST_SF_FAIL_LIST'] = 'M 42_sub'\n")
check("SF a listing error anywhere (M 42_sub stops answering) ends the scan 'incomplete' with exit 1 and leaves "
      "the inventory, the header cache and the last scan exactly as they were",
      lambda: _s9["ok"] is False and _s9["incomplete"] is True
      and open(os.path.join(SF.state, "starfront-inventory.json"), "rb").read() == _inv_before
      and open(os.path.join(SF.state, "starfront-headers.json"), "rb").read() == _hdr_before
      and open(os.path.join(SF.state, "starfront-last-scan.json"), "rb").read() == _last_before,
      json.dumps(_s9)[:400])
_r9 = SF.run("--starfront-scan", extra_env={"ASTRO_TEST_SF_FAIL_LIST": "MyWorks"})
check("SF ...and from the command line the same: exit 1 and 'incomplete' in the output",
      _r9.returncode == 1 and "incomplete" in _r9.stdout + _r9.stderr, (_r9.stdout + _r9.stderr)[-300:])
_sf_home1 = SF.run("--scan-only")
check("SF nothing was written on the share: every file's size and mtime is as it was before the first scan, and "
      "test mode recorded only pushes, notifications and sc calls (no eject, dialog, open or PowerShell)",
      lambda: sf_tree(SF) == SF_TREE0 and {c["kind"] for c in teh.os_calls(SF.root)} <= {"push", "notify", "sc"},
      json.dumps([sorted({c["kind"] for c in teh.os_calls(SF.root)}),
                  [k for k in set(sf_tree(SF)) | set(SF_TREE0) if sf_tree(SF).get(k) != SF_TREE0.get(k)][:5]]))
check("SF the home S50 Pro plugged into this PC is untouched: --scan-only sees the same camera and files before "
      "and after the Starfront scans (its M 42 sub of the same name is still new), and no ledger was written",
      lambda: _sf_home0.stdout.splitlines()[:3] == _sf_home1.stdout.splitlines()[:3] and "Seestar" in _sf_home1.stdout
      and "COUNT|1" in _sf_home1.stdout
      and not os.path.exists(os.path.join(SF.state, "ledger.json")),
      _sf_home1.stdout[-300:] + _sf_home0.stdout[-300:])

# 12. the engine's Starfront section never walks
with open(SCRIPT, encoding="utf-8") as _f:
    _eng = _f.read()
_sfsrc = _eng[_eng.index("# STARFRONT SOURCE (1.10.0"):_eng.index("def run_projects(")]
check("SF the Starfront listing never calls os.walk or os.listdir (one os.scandir per folder: over a 120 ms "
      "tunnel every round trip counts); its functions are prefixed sf_ or starfront_",
      "os.walk(" not in _sfsrc and "os.listdir(" not in _sfsrc and "os.scandir(" in _sfsrc
      and all(re.match(r"(sf_|starfront_|_starfront_|_sf_|run_starfront_|ensure_tunnel|read_roof|Starfront[A-Z][a-z]+$)", n)
              for n in re.findall(r"^def (\w+)|^class (\w+)", _sfsrc, re.M) for n in [n[0] or n[1]]),
      str(re.findall(r"^def (\w+)", _sfsrc, re.M)))

# 13. the record: --projects adds the section, the unit card and the scope; an old record is unchanged
SF2 = pl_pc_env("SF2", {
    **{f"ir{i}": pl_snap_row("NGC 7023", "NGC 7023 - Iris", "2026-10-04", hashlib.sha256(f"sfir{i}".encode()).hexdigest(),
                             scope="Seestar S50 Pro", exposureSeconds=600.0) for i in range(6)},
    **{f"an{i}": pl_snap_row("M 31", "M 31 - Andromeda", "2026-10-01", hashlib.sha256(f"sfan{i}".encode()).hexdigest(),
                             scope="Seestar S30 Pro", exposureSeconds=60.0) for i in range(16)},
}, at="2026-11-06T08:00:00Z")
SF2.env.update({"STARFRONT_SHARE": os.path.join(SF2.root, "starfront-share"), "STARFRONT_ROOF_SHARE": os.path.join(SF2.root, "roof-share")})
def sf2_build(today="2026-11-06"):
    return probe(SF2.env, "st = m.State()\nextra, names = m.projects_inputs(st)\ncollect = {}\n"
                 f"d = m.build_projects(st, extra, today='{today}', custom_names=names, collect=collect)\n"
                 f"o = m.observatory_from(d, collect, st, now=m.datetime(2026, 11, 7, 12, 0), pending=None, starfront=m.starfront_section(now={SF_NOW}))\n"
                 "print(json.dumps(o))\n")
_o0 = sf2_build()
for _f in ("starfront-last-scan.json", "starfront-status.json", "starfront-roof.jsonl"):
    shutil.copy(os.path.join(SF.state, _f), os.path.join(SF2.state, _f))
_o1 = sf2_build()
_o1u = {u["id"]: u for u in _o1.get("units", [])}
_sfu = _o1u.get("S50P-STARFRONT") or {}
def _strip(o):
    o = dict(o)
    for k in ("generatedAt", "generatedAtIso", "generatedAtLocal", "sourceNote", "starfront"):
        o.pop(k, None)
    o["units"] = [u for u in o["units"] if u.get("id") != "S50P-STARFRONT"]
    o["scopes"] = [s for s in o["scopes"] if s.get("id") != "S50P-STARFRONT"]
    return o
check("SF with no scan file nothing is added: the record has no 'starfront' key, no Starfront unit and no Starfront "
      "scope (an old record stays as it was)",
      lambda: "starfront" not in _o0 and "S50P-STARFRONT" not in {u["id"] for u in _o0["units"]}
      and "S50P-STARFRONT" not in {s["id"] for s in _o0["scopes"]},
      json.dumps([list(_o0.get("starfront", {}))[:3], [u["id"] for u in _o0.get("units", [])]]))
check("SF with a scan the record gains the top-level 'starfront' section in DESIGN.md's shape (camera, site, "
      "timezone, scannedAt, scanAge, tunnel {up, lastOk, mode, hold}, paused, clock, storage, roof, projects, "
      "nightsLog, darklibrary), with the site's night dates, and everything else is exactly as without it",
      lambda: {"camera", "site", "timezone", "scannedAt", "scanAge", "tunnel", "paused", "clock", "storage", "roof",
               "projects", "nightsLog", "darklibrary"} <= set(_o1["starfront"])
      and _o1["starfront"]["camera"] == "ZWO Seestar S50 Pro (Starfront)" and _o1["starfront"]["site"] == "Starfront"
      and _o1["starfront"]["timezone"] == "America/Chicago" and set(_o1["starfront"]["tunnel"]) == {"up", "lastOk", "mode", "hold"}
      and _o1["starfront"]["tunnel"]["mode"] == "on-demand" and _o1["starfront"]["clock"] == "filename, unconfirmed"
      and set(_o1["starfront"]["storage"]) >= {"usedGb", "freeGb", "totalGb", "gbPerNight", "fullInNights", "pullNow"}
      and set(_o1["starfront"]["roof"]) >= {"state", "since", "readAt"} and _o1["starfront"]["roof"]["state"] == "open"
      and {p["name"] for p in _o1["starfront"]["projects"]} == {"M 42", "NGC 7023", "M 45_mosaic", "Sh2-129", "Blobby Thing"}
      and all({"name", "tid", "target", "codes", "mosaic", "hours", "subs", "stacks", "gb", "targetHours", "percent", "eta",
               "status", "flags", "nights", "byFilter", "byGain", "firstNight", "lastNight", "notifiedReadyAt"} <= set(p)
              for p in _o1["starfront"]["projects"])
      and _strip(_o0) == _strip(_o1),
      json.dumps([sorted(_o1.get("starfront", {})), [k for k in _strip(_o0) if _strip(_o0)[k] != _strip(_o1).get(k)]])[:800])
check("SF nightsLog: one row per site night with data in the last 30 (dark hours from the sun, roof-open hours from "
      "the log's readings, captured hours from the subs): the night of 6 Nov holds about 10.4 dark hours and "
      "1.28 captured hours; the night of 7 Nov has roof-open hours from the watch's readings",
      lambda: {r["night"] for r in _o1["starfront"]["nightsLog"]} >= {"2026-11-05", "2026-11-06", "2026-11-07"}
      and all(set(r) == {"night", "darkHours", "roofOpenHours", "capturedHours"} for r in _o1["starfront"]["nightsLog"])
      and 10.0 <= next(r for r in _o1["starfront"]["nightsLog"] if r["night"] == "2026-11-06")["darkHours"] <= 10.8
      and abs(next(r for r in _o1["starfront"]["nightsLog"] if r["night"] == "2026-11-06")["capturedHours"] - 1.28) < 0.02
      and next(r for r in _o1["starfront"]["nightsLog"] if r["night"] == "2026-11-07")["roofOpenHours"] > 0,
      json.dumps(_o1.get("starfront", {}).get("nightsLog")))
check("SF the Starfront unit card sits in units[] right after the home S50 Pro's: id S50P-STARFRONT, label "
      "'S50 Pro · Starfront', kind seestar, site Starfront, on its own scope, active (nights inside the window), "
      "a strip from the hours per night, and the contract's colour",
      lambda: [u["id"] for u in _o1["units"]] == ["S50P", "S50P-STARFRONT", "S30P"]
      and _sfu["label"] == "S50 Pro · Starfront" and _sfu["kind"] == "seestar" and _sfu["site"] == "Starfront"
      and _sfu["name"] == "Seestar S50 Pro (Starfront)" and _sfu["onScope"] == "Seestar S50 Pro (Starfront)"
      and _sfu["onScopeId"] == "S50P-STARFRONT" and _sfu["scopeIds"] == ["S50P-STARFRONT"] and _sfu["active"] is True
      and _sfu["lastOut"] == "2026-11-06" and _sfu["colour"] == "#ec835a"
      and [x["night"] for x in _sfu["strip"]] == ["2026-11-05", "2026-11-06"] and _sfu["strip"][1]["hours"] > 1.0
      and _sfu["latestDone"] is None,
      json.dumps([[u["id"] for u in _o1.get("units", [])], {k: v for k, v in _sfu.items() if k not in ("current",)}])[:900])
check("SF the card's current projects are dataset summaries with exactly the phase 2 keys, at most two, in the one "
      "order (the ready Blobby Thing first by its readySince, then M 42 by hours): state ready_to_process with "
      "'Ready to pull · 0.0 of 0.005 h', state capturing with 'Collecting · 1.5 of 20 h · ready in about 25 nights'; "
      "moreReady counts the ready ones left over (none)",
      lambda: all(set(c) == P2_SUMMARY_KEYS for c in _sfu["current"])
      and [c["tid"] for c in _sfu["current"]] == ["starfront:Blobby Thing", "M42"]
      and _sfu["current"][0]["state"] == "ready_to_process" and _sfu["current"][0]["stateWord"] == "Ready to process"
      and _sfu["current"][0]["nextAction"] == "Ready to pull · 0.0 of 0.005 h" and _sfu["current"][0]["readySince"] == "2026-11-07"
      and _sfu["current"][1]["state"] == "capturing" and _sfu["current"][1]["stateWord"] == "Still capturing"
      and _sfu["current"][1]["nextAction"] == "Collecting · 1.5 of 20 h · ready in about 25 nights"
      and _sfu["current"][1]["camera"] == "Seestar S50 Pro (Starfront)" and _sfu["current"][1]["scopeId"] == "S50P-STARFRONT"
      and _sfu["current"][1]["frames"] == 181 and _sfu["current"][1]["nights"] == 2 and _sfu["current"][1]["hours"] == 1.51
      and _sfu["current"][1]["mosaic"] is False and _sfu["current"][1]["reason"] == "collecting · 1.5 of 20 h on the Starfront Seestar"
      and _sfu["moreReady"] == 0,
      json.dumps(_sfu.get("current"))[:1000] + json.dumps(_sfu.get("moreReady")))
check("SF scopes[] gains the Starfront scope with its site (camera 'Seestar S50 Pro (Starfront)', kind seestar, "
      "the contract's order, frames and hours from the scan), scopeOrder is untouched, and the home S50 Pro's "
      "unit and rows are exactly as without the scan",
      lambda: any(s["id"] == "S50P-STARFRONT" and s["site"] == "Starfront" and s["kind"] == "seestar"
                  and s["camera"] == "Seestar S50 Pro (Starfront)" and s["frames"] == 193 and abs(s["hours"] - 1.8) < 0.15
                  and s["active"] is True and s["colour"] == "#ec835a" for s in _o1["scopes"])
      and _o1["scopeOrder"] == _o0["scopeOrder"] == ["S50P", "S30P"]
      and _o1u["S50P"] == {u["id"]: u for u in _o0["units"]}["S50P"]
      and _o1["targets"] == _o0["targets"] and _o1["totals"] == _o0["totals"] and _o1["reconciliation"] == _o0["reconciliation"],
      json.dumps([_o1.get("scopeOrder"), [s for s in _o1.get("scopes", []) if s.get("id") == "S50P-STARFRONT"]])[:600])
_r2 = SF2.run("--projects")
_obs2 = json.load(open(os.path.join(SF2.state, "observatory.json"), encoding="utf-8"))
check("SF --projects writes the section and the card into observatory.json (the record the panel and the phone read)",
      lambda: _r2.returncode == 0 and "starfront" in _obs2 and "S50P-STARFRONT" in [u["id"] for u in _obs2["units"]]
      and _obs2["starfront"]["projects"], (_r2.stdout + _r2.stderr)[-300:])

# 14. the contract: the Starfront entry is on, by its own camera name and archive root
_con = probe(SF.env, "c = m.load_contract()\n"
                     "a = m.resolve_scope(c, {'device': 'seestar', 'camera': 'ZWO Seestar S50 Pro (Starfront)', 'scope': 'Seestar S50 Pro (Starfront)'})\n"
                     "b = m.resolve_scope(c, {'device': 'seestar', 'camera': 'ZWO Seestar S50 Pro', 'scope': 'Seestar S50 Pro'})\n"
                     "r = m.scopes_for_root(c, 'S50P-Starfront'); h = m.scopes_for_root(c, 'S50P')\n"
                     "st = m.State(); st.new_ledger()\n"
                     "st.add_file('MyWorks/M 42_sub/x.fit', device='seestar', camera='ZWO Seestar S50 Pro', size=1)\n"
                     "st.add_file('MyWorks/M 42_sub/x.fit', device='seestar', camera='ZWO Seestar S50 Pro (Starfront)', size=2)\n"
                     "print(json.dumps({'a': (a or {}).get('id'), 'b': (b or {}).get('id'), 'r': [x['id'] for x in r], 'h': [x['id'] for x in h],"
                     " 'tz': (a or {}).get('timezone'), 'arch': (a or {}).get('archive_root'), 'keys': sorted(st.ledger['files']),"
                     " 'ten': [x['id'] for x in c['scopes'] if 'unit' in (x.get('match') or {})]}))\n")
check("SF contract: S50P-STARFRONT is switched on (no unit key) and matches only its own camera name 'ZWO Seestar S50 "
      "Pro (Starfront)' with timezone America/Chicago and archive root S50P-Starfront; the home name still resolves "
      "to S50P; the roots are separate; Tenerife stays off; a Starfront row and a home row at the same path get "
      "two ledger keys (they never collide)",
      lambda: _con["a"] == "S50P-STARFRONT" and _con["b"] == "S50P" and _con["r"] == ["S50P-STARFRONT"] and _con["h"] == ["S50P"]
      and _con["tz"] == "America/Chicago" and _con["arch"] == "S50P-Starfront" and _con["ten"] == ["S30P-TENERIFE"]
      and _con["keys"] == ["MyWorks/M 42_sub/x.fit", "MyWorks/M 42_sub/x.fit|cam=ZWO Seestar S50 Pro (Starfront)"],
      json.dumps(_con))

# 15. the installer and the install check
_sfps = open(os.path.join(HERE, "install-windows.ps1"), encoding="utf-8-sig").read()
_sfst = open(os.path.join(HERE, "selftest.py"), encoding="utf-8").read()
_sf6b = _sfps[_sfps.index("# ── 6b. The Starfront source"):_sfps.index("# ── 7. The archive PC")]
check("SF install-windows.ps1 registers only 'Astro Starfront watch' (--starfront-watch, every 20 minutes) through "
      "Register-AstroTask with the one limited principal, -StartWhenAvailable (run as soon as possible after a "
      "missed start), never twice at once; the two-hourly 'Astro Starfront scan' task is no longer registered",
      lambda: "Register-AstroTask 'Astro Starfront watch' '--starfront-watch'" in _sf6b
      and "Register-AstroTask 'Astro Starfront scan'" not in _sfps and "'--starfront-scan'" not in _sfps
      and "New-TimeSpan -Hours 2" not in _sf6b and "New-TimeSpan -Minutes 20" in _sf6b
      and _sfps.count("-RunLevel Limited") == 1 and "RunLevel Highest" not in _sfps
      and _sf6b.count("Register-AstroTask ") == 1
      and _sf6b.count("-StartWhenAvailable") == 1 and _sf6b.count("-MultipleInstances IgnoreNew") == 1,
      _sf6b[:600])
check("SF install-windows.ps1 takes the old 'Astro Starfront scan' task away when an earlier install left one "
      "(Unregister-ScheduledTask, only when Get-ScheduledTask finds it, quietly when it is not there, with the "
      "administrator advice when Windows refuses), and still names it among the tasks an administrator window "
      "must remove",
      lambda: "$oldScan = 'Astro Starfront scan'" in _sf6b
      and "if (Get-ScheduledTask -TaskName $oldScan -ErrorAction SilentlyContinue) {" in _sf6b
      and "Unregister-ScheduledTask -TaskName $oldScan -Confirm:$false -ErrorAction Stop" in _sf6b
      and _sf6b.index("Unregister-ScheduledTask -TaskName $oldScan") < _sf6b.index("Register-AstroTask 'Astro Starfront watch'")
      and all(f"'{n}'" in _sfps[_sfps.index("foreach ($tn in"):_sfps.index("foreach ($tn in") + 300]
              for n in ("Astro Starfront scan", "Astro Starfront watch")),
      _sf6b[:900])
check("SF selftest.py lists only the Starfront watch task beside the others (the scan task is not asked for, so "
      "its absence is neither a failure nor a warning) and warns when the site's zone can't be loaded (tzdata)",
      "\"Astro Starfront watch\", True" in _sfst and "(\"Astro Starfront scan\"" not in _sfst
      and "sf_zone() is not None" in _sfst and "tzdata" in _sfst)
shutil.rmtree(SF.root, ignore_errors=True)
shutil.rmtree(SF2.root, ignore_errors=True)

print("\n── Chain SF, Phase 2: the telescope's identity, the daily scan, the pull (verified copies, two more reads, receipt, ship) ──")
# The share, the roof share and the tunnel are folders and a file in the test
# root, as in Phase 1. The clock is fixed: probes pass `now`, and a run of the
# command line gets ASTRO_TEST_SF_NOW. The share's disk is ASTRO_TEST_SF_DISK
# (111.5 GB, the real S50 Pro's), so the telescope's fingerprint is the same
# from a probe and from the command line. net, sc and the push are recorded,
# never run. Hooks used: ASTRO_TEST_SF_DENY_ONCE, ASTRO_TEST_SF_FAIL_LIST,
# ASTRO_TEST_SF_DROP / _STALL (a part of a file name, ':N' for the first N
# tries), ASTRO_TEST_SF_TIME_SCALE, ASTRO_TEST_SF_SLOW_MS,
# ASTRO_TEST_SF_CORRUPT_LOCAL, ASTRO_TEST_UNBUFFERED (1 or 0).
import hashlib as _sfhash
SFP_DAY = "m.datetime(2026, 11, 7, 18, 0, tzinfo=m.timezone.utc)"        # 12:00 in Texas on 7 Nov
SFP_NIGHT = "m.datetime(2026, 11, 7, 6, 0, tzinfo=m.timezone.utc)"       # 00:00 in Texas: the night of 6 Nov
SFP_DAY_ENV = {"ASTRO_TEST_SF_NOW": "2026-11-07T18:00:00+00:00"}
SFP_CAM = "ZWO Seestar S50 Pro (Starfront)"
SFP_SINCE = "2026-11-07T13:00:00Z"                                       # the roof closed at 07:00 in Texas

def sfp_env(name, darks=3):
    e = sf_env(name)
    e.sfdest = os.path.join(e.root, "dest", "Seestar S50 Pro (Starfront)")
    e.env.update({"SEESTAR_DEST_S50PRO_STARFRONT": e.sfdest, "ASTRO_SAMPLE_MINUTES": "0",
                  "ASTRO_TEST_SF_DISK": "111500000000,77500000000,34000000000"})
    if darks:
        os.makedirs(os.path.join(e.share, "darklibrary"))
        for i in range(darks):
            with open(os.path.join(e.share, "darklibrary", f"dark_{30 * (i + 1)}s_gain200.fit"), "wb") as f:
                f.write(bytes([65 + i]) * (2000 + i))
    open(e.tunnel, "w").close()
    return e

def sfp_sub(e, project, stamp, exp="30.0", filt="IRCUT", gain=200):
    """A sub named as the real telescope names one: Light_[mosaic_]<target>_<exp>s_<filter>_<stamp>.fit"""
    base = project[:-7] if project.endswith("_mosaic") else project
    name = f"Light_{'mosaic_' if project.endswith('_mosaic') else ''}{base}_{exp}s_{filt}_{stamp}.fit"
    p = os.path.join(e.mw, project + "_sub", name)
    sf_fits(p, exptime=float(exp), dateobs=sf_stamp_utc(stamp), gain=gain)
    return p

def sfp_roof(e, state="closed", since="2026-11-07T12:00:00Z"):
    d = {"building": 15, "roof": state}
    if since:
        d["state_update"] = since
    with open(os.path.join(e.roof, "roof", "B15.json"), "w") as f:
        json.dump(d, f)

def sfp_scan(e, now=SFP_DAY, before="", env=None):
    return probe(env or e.env, before + f"r = m.run_starfront_scan(now={now})\n"
                 "print('\\n' + json.dumps({k: r.get(k) for k in ('ok', 'pushed', 'reason', 'incomplete', 'wrongDevice', 'scan')}))\n")

def sfp_pull(e, project, now=SFP_DAY, before="", env=None, after="", **kw):
    args = "".join(f", {k}={v!r}" for k, v in kw.items())
    return probe(env or e.env, "extra = {}\n" + before + f"r = m.run_starfront_pull({project!r}, now={now}{args})\n" + after
                 + "r['extra'] = extra\nprint('\\n' + json.dumps(r, default=str))\n")

def sfp_watch(e, when, before="", env=None):
    """The watch at a UTC time given as (y, m, d, H, M)."""
    return probe(env or e.env, before + f"r = m.run_starfront_watch(now=m.datetime{when + (0,)!r}.replace(tzinfo=m.timezone.utc))\n"
                 "print('\\n' + json.dumps(r, default=str))\n")

def sfp_status(e):
    return json.load(open(os.path.join(e.state, "starfront-status.json"), encoding="utf-8"))

def sfp_files(root):
    """Every file under a folder, '/'-separated, relative."""
    out = []
    for dp, _d, fns in os.walk(root):
        out += [os.path.relpath(os.path.join(dp, f), root).replace(os.sep, "/") for f in fns]
    return sorted(out)

def sfp_share_tree(e):
    """The share as a listing sees it: every file's size and mtime, and every folder's mtime (a file made
    and taken away again would move its folder's)."""
    out = {}
    for dp, dns, fns in os.walk(e.share):
        out[os.path.relpath(dp, e.share) + "/"] = os.stat(dp).st_mtime_ns
        for f in fns:
            st = os.stat(os.path.join(dp, f))
            out[os.path.relpath(os.path.join(dp, f), e.share)] = (st.st_size, st.st_mtime_ns)
    return out

def sfp_sha(path):
    with open(path, "rb") as f:
        return _sfhash.sha256(f.read()).hexdigest()

def sfp_cache_bytes(e):
    return {n: open(os.path.join(e.state, n), "rb").read() for n in
            ("starfront-inventory.json", "starfront-headers.json", "starfront-last-scan.json")}

def sfp_alarms(e):
    return probe(e.env, "st = m.State()\nprint(json.dumps({'alarms': m.active_alarms(), 'status': m.status_summary(st)}))\n")

# ── A1. which telescope is this? ──
SFD = sfp_env("SFD")
for i in range(4):
    sfp_sub(SFD, "M 45_mosaic", f"20261105-21{i:02d}00")
sfp_roof(SFD)
_d1 = SFD.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_dev1 = sfp_status(SFD).get("device") or {}
check("SF2 the first scan remembers the telescope it met and says so in one line ('Remembering this telescope: "
      "darklibrary of 3 files, 111.5 GB'); starfront-status.json keeps the fingerprint: the hash of the dark "
      "library's (name, size) pairs, the count and the storage's size",
      lambda: _d1.returncode == 0 and "Remembering this telescope: darklibrary of 3 files, 111.5 GB" in _d1.stdout
      and re.fullmatch(r"[0-9a-f]{64}", _dev1["darkHash"]) and _dev1["darkFiles"] == 3
      and _dev1["totalBytes"] == 111500000000 and _dev1["rememberedAt"]
      and _dev1["darkHash"] == _sfhash.sha256(json.dumps(
          sorted([f, os.path.getsize(os.path.join(SFD.share, "darklibrary", f))] for f in os.listdir(os.path.join(SFD.share, "darklibrary"))),
          ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(),
      _d1.stdout + _d1.stderr + json.dumps(_dev1))
_d2 = SFD.run("--starfront-scan", extra_env=SFP_DAY_ENV)
check("SF2 a second scan of the same telescope matches: exit 0, nothing is remembered anew, no alarm stands",
      lambda: _d2.returncode == 0 and "Remembering" not in _d2.stdout and "has changed" not in _d2.stdout
      and sfp_status(SFD)["device"]["darkHash"] == _dev1["darkHash"] and sfp_alarms(SFD)["alarms"] == [],
      _d2.stdout + _d2.stderr)
_d_cache0 = sfp_cache_bytes(SFD)
_d2b = SFD.run("--starfront-scan", extra_env={**SFP_DAY_ENV, "ASTRO_TEST_SF_FAIL_LIST": "darklibrary"})
check("SF2 a remembered telescope whose dark library cannot be listed is 'cannot tell', a listing failure like any "
      "other: the scan is incomplete (exit 1), the caches are byte for byte as they were, it is NOT called a "
      "different device and no alarm is raised",
      lambda: _d2b.returncode == 1 and "incomplete" in _d2b.stdout + _d2b.stderr
      and "not the telescope" not in _d2b.stdout + _d2b.stderr and sfp_cache_bytes(SFD) == _d_cache0
      and sfp_alarms(SFD)["alarms"] == [],
      _d2b.stdout + _d2b.stderr)
with open(os.path.join(SFD.share, "darklibrary", "dark_10s_gain80.fit"), "wb") as f:
    f.write(b"Z" * 1234)
_d3 = SFD.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_dev3 = sfp_status(SFD)["device"]
check("SF2 a changed dark library on the same telescope is accepted: the fingerprint differs, but files the last "
      "scan listed are still there with the same size and time, so the scan runs, says so, and remembers the new "
      "fingerprint (4 dark files)",
      lambda: _d3.returncode == 0 and "dark library has changed" in _d3.stdout and "same telescope" in _d3.stdout
      and _dev3["darkFiles"] == 4 and _dev3["darkHash"] != _dev1["darkHash"] and sfp_alarms(SFD)["alarms"] == [],
      _d3.stdout + _d3.stderr)
# the address now answers as someone else's empty Seestar (16 Nov 2026)
_d_cache = sfp_cache_bytes(SFD)
_d_calls0 = len(teh.os_calls(SFD.root))
os.rename(SFD.share, SFD.share + ".mine")
os.makedirs(SFD.mw)
_d4 = SFD.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_d4a = sfp_alarms(SFD)
_d4c = teh.os_calls(SFD.root)[_d_calls0:]
check("SF2 a different device at the telescope's address stops the scan: a plain explanation (what was "
      "remembered, what was found, to check the address, and --starfront-accept-device for a replaced unit), "
      "exit 1, and the inventory, the header cache and the last scan are byte for byte as they were",
      lambda: _d4.returncode == 1 and "is not the telescope the importer knows" in _d4.stderr
      and "remembered: darklibrary of 4 files, 111.5 GB" in _d4.stderr and "found: darklibrary of 0 files" in _d4.stderr
      and "Nothing was counted" in _d4.stderr and "--starfront-accept-device" in _d4.stderr
      and "STARFRONT_SEESTAR_IP" in _d4.stderr and "No projects under MyWorks" not in _d4.stdout
      and sfp_cache_bytes(SFD) == _d_cache,
      _d4.stdout + _d4.stderr)
check("SF2 ...and it raises the alarm 'starfront-device' through the 1.10.1 alarms: active_alarms() lists it, the "
      "status line leads with 'Check the Starfront telescope: the device at its address is not the one the "
      "importer knows' and is not safe, and it was said once (one notification, one push)",
      lambda: [a["kind"] for a in _d4a["alarms"]] == ["starfront-device"]
      and _d4a["alarms"][0]["short"] == "Check the Starfront telescope: the device at its address is not the one the importer knows"
      and _d4a["status"]["safe"] is False and _d4a["status"]["text"].startswith("Check the Starfront telescope")
      and [c["kind"] for c in _d4c].count("notify") == 1 and [c["kind"] for c in _d4c].count("push") == 1
      and "is not the telescope the importer knows" in [c for c in _d4c if c["kind"] == "push"][0]["text"],
      json.dumps(_d4a)[:900] + json.dumps(_d4c)[:600])
os.makedirs(os.path.join(SFD.share, "darklibrary"))
for i in range(4):          # the stranger has darks of its own, as many, on the same model's storage
    with open(os.path.join(SFD.share, "darklibrary", f"other_dark_{i}.fit"), "wb") as f:
        f.write(b"q" * 2000)
sfp_sub(SFD, "NGC 7000", "20261106-210000")
_d5 = SFD.run("--starfront-scan", extra_env=SFP_DAY_ENV)
sfp_roof(SFD)
_d5p = sfp_pull(SFD, "NGC 7000")
check("SF2 ...whatever the other device holds (darks of its own, a project): still refused, the caches still "
      "untouched, the alarm not said a second time the same day; and a pull from it is refused too, before "
      "anything is copied",
      lambda: _d5.returncode == 1 and sfp_cache_bytes(SFD) == _d_cache
      and [c["kind"] for c in teh.os_calls(SFD.root)[_d_calls0:]].count("push") == 1
      and _d5p["ok"] is False and _d5p.get("wrongDevice") is True and not os.path.exists(SFD.sfdest)
      and not os.path.exists(os.path.join(SFD.state, "ledger.json")),
      _d5.stdout + _d5.stderr + json.dumps(_d5p))
shutil.rmtree(SFD.share)
os.rename(SFD.share + ".mine", SFD.share)
_d6 = SFD.run("--starfront-scan", extra_env=SFP_DAY_ENV)
check("SF2 the alarm clears by itself on the next scan that finds the right telescope: exit 0, no alarm stands, "
      "the status line is quiet again",
      lambda: _d6.returncode == 0 and sfp_alarms(SFD)["alarms"] == [] and "alarm" not in sfp_alarms(SFD)["status"]
      and "telescope the importer knows again" in _d6.stdout,
      _d6.stdout + _d6.stderr)
# a replaced telescope: --starfront-accept-device
os.rename(SFD.share, SFD.share + ".mine")
os.makedirs(SFD.mw)
os.makedirs(os.path.join(SFD.share, "darklibrary"))
with open(os.path.join(SFD.share, "darklibrary", "new_unit_dark.fit"), "wb") as f:
    f.write(b"n" * 999)
_d_cache2 = sfp_cache_bytes(SFD)
_d7 = SFD.run("--starfront-accept-device")
_d7s = sfp_status(SFD)["device"]
check("SF2 --starfront-accept-device forgets the remembered telescope and says what it forgot (its dark library "
      "and storage, the day it was remembered, and the list of files from the last scan); it deletes and renames "
      "nothing: the three cache files are byte for byte as they were, and one field in starfront-status.json "
      "tells the next scan",
      lambda: _d7.returncode == 0 and "Forgotten: the telescope with a darklibrary of 4 files, 111.5 GB" in _d7.stdout
      and "the list of 4 files from the last scan" in _d7.stdout and sfp_cache_bytes(SFD) == _d_cache2
      and _d7s["acceptNext"] is True and _d7s["forgot"]["darkFiles"] == 4,
      _d7.stdout + _d7.stderr + json.dumps(_d7s))
_d8 = SFD.run("--starfront-scan", extra_env=SFP_DAY_ENV)
check("SF2 ...and the next scan remembers whatever is there (the new unit: 1 dark file), counts it, reuses nothing "
      "from the old telescope's lists, and the alarm is gone",
      lambda: _d8.returncode == 0 and "Remembering this telescope: darklibrary of 1 file, 111.5 GB" in _d8.stdout
      and sfp_status(SFD)["device"]["darkFiles"] == 1 and "acceptNext" not in sfp_status(SFD)["device"]
      and sf_last(SFD)["projects"] == [] and sf_last(SFD)["reused"] == 0
      and json.load(open(os.path.join(SFD.state, "starfront-inventory.json")))["entries"] == {}
      and sfp_alarms(SFD)["alarms"] == [],
      _d8.stdout + _d8.stderr)
with open(os.path.join(SFD.share, "darklibrary", "new_unit_dark.fit"), "wb") as f:
    f.write(b"n" * 1000)                 # a different dark library, and the last scan listed no file at all
_d9 = SFD.run("--starfront-scan", extra_env=SFP_DAY_ENV)
check("SF2 when the last scan listed nothing and the fingerprint differs, there is nothing to recognise the "
      "telescope by: refused as a different device (exit 1)",
      _d9.returncode == 1 and "is not the telescope the importer knows" in _d9.stderr, _d9.stdout + _d9.stderr)
_dv = probe(SFD.env,
    "v, fp = m.sf_device_verdict, m.sf_device_fingerprint\n"
    "A, B, E = fp([('a.fit', 10)], 100), fp([('b.fit', 10)], 100), fp([], 100)\n"
    "A2, An = fp([('a.fit', 10)], 200), fp([('a.fit', 10)], None)\n"
    "files = {'MyWorks/x_sub/1.fit': (5, 7, 'x', 'subs')}\n"
    "same = {'MyWorks/x_sub/1.fit': {'size': 5, 'mtimeNs': 7}}; other = {'MyWorks/y_sub/9.fit': {'size': 5, 'mtimeNs': 7}}\n"
    "moved = {'MyWorks/x_sub/1.fit': {'size': 5, 'mtimeNs': 8}}\n"
    "print(json.dumps({'new': v(None, A, files, {})[0], 'newKnown': v(None, A, files, same)[0],\n"
    " 'firstStranger': v(None, A, files, other)[0], 'match': v(A, A, files, other)[0], 'matchNoSize': v(A, An, files, other)[0],\n"
    " 'changed': v(A, B, files, same)[0], 'wrong': v(A, B, files, other)[0], 'wrongNoInv': v(A, B, files, {})[0],\n"
    " 'wrongTime': v(A, B, files, moved)[0], 'sizeDiffers': v(A, A2, files, other)[0], 'sizeDiffersSameFiles': v(A, A2, files, same)[0],\n"
    " 'weak': v(E, E, files, same)[0], 'weakStranger': v(E, E, files, other)[0], 'weakNothing': v(E, E, files, {})[0],\n"
    " 'order': fp([('b', 2), ('a', 1)], 5) == fp([('a', 1), ('b', 2)], 5)}))\n")
check("SF2 the identity rule, case by case: nothing remembered is 'new' (but 'wrong' when the importer already "
      "holds a list of files and the device has none of them); the same dark library is 'match' (also when the "
      "storage size was not read); a different one is 'changed' only when a file of the last scan is still there "
      "at the same size and time, else 'wrong' (also with an empty list, a moved time, or a different storage "
      "size); an empty dark library proves nothing by itself, so it also needs a known file when there are any",
      lambda: _dv == {"new": "new", "newKnown": "new", "firstStranger": "wrong", "match": "match", "matchNoSize": "match",
                      "changed": "changed", "wrong": "wrong", "wrongNoInv": "wrong", "wrongTime": "wrong",
                      "sizeDiffers": "wrong", "sizeDiffersSameFiles": "changed", "weak": "match",
                      "weakStranger": "wrong", "weakNothing": "match", "order": True},
      json.dumps(_dv))
shutil.rmtree(SFD.root, ignore_errors=True)

# ── A2. the address in one place ──
SFA = sfp_env("SFA")
_a2 = probe(SFA.env,
    "s = m.sf_share_setting\n"
    "res = {'ipOnly': s(None, '10.15.10.214'), 'both': s('\\\\\\\\10.15.10.214\\\\EMMC Images', '10.15.10.214'),\n"
    " 'disagree': s('\\\\\\\\10.15.10.212\\\\EMMC Images', '10.15.10.214'), 'shareOnly': s('\\\\\\\\10.15.10.214\\\\EMMC Images', None),\n"
    " 'neither': s(None, None), 'badIp': s(None, 'not an address!')}\n"
    "m.STARFRONT_SHARE = '\\\\\\\\10.15.10.212\\\\EMMC Images'; m.STARFRONT_SEESTAR_IP = '10.15.10.214'\n"
    "res['hostFromShare'] = m.sf_share_host()\n"
    "m.STARFRONT_SHARE = os.path.join(m.TEST_ROOT, 'starfront-share'); res['hostFromIp'] = m.sf_share_host()\n"
    "res['long'] = m.sf_unc_host('\\\\\\\\?\\\\UNC\\\\10.15.10.214\\\\EMMC Images\\\\MyWorks')\n"
    "res['src'] = 'create_connection((sf_share_host(), 445)' in open(sys.argv[1], encoding='utf-8').read()\n"
    "print(json.dumps(res))\n")
check("SF2 the address in one place: with only STARFRONT_SEESTAR_IP set the share is built from it "
      "(\\\\10.15.10.214\\EMMC Images); with both set and agreeing there is no warning; when they disagree the "
      "share's host is the one used and a CONFIG warning says so; sf_share_host() is the share's host (also in "
      "the long \\\\?\\UNC form), or the IP when the share has none, and the tunnel probe connects to it",
      lambda: _a2["ipOnly"] == ["\\\\10.15.10.214\\EMMC Images", None] and _a2["both"][1] is None
      and _a2["disagree"][0] == "\\\\10.15.10.212\\EMMC Images" and "disagree" in _a2["disagree"][1]
      and "10.15.10.212" in _a2["disagree"][1] and "10.15.10.214" in _a2["disagree"][1]
      and _a2["shareOnly"] == ["\\\\10.15.10.214\\EMMC Images", None] and _a2["neither"] == [None, None]
      and _a2["badIp"][0] is None and "isn't an address" in _a2["badIp"][1]
      and _a2["hostFromShare"] == "10.15.10.212" and _a2["hostFromIp"] == "10.15.10.214" and _a2["long"] == "10.15.10.214"
      and _a2["src"] is True,
      json.dumps(_a2))
_a2cam = probe({**SFA.env, "STARFRONT_CAMERA": "ZWO Seestar S50 Pro"},
               "print(json.dumps({'cam': m.STARFRONT_CAMERA, 'warn': m.CONFIG_WARNINGS, 'root': m.SHIP_ROOTS.get(m.STARFRONT_CAMERA),"
               " 'home': m.SHIP_ROOTS['ZWO Seestar S50 Pro']}))\n")
check("SF2 a STARFRONT_CAMERA set to a home camera's name is refused (the default is used, with a warning), so "
      "the hosted unit and the home S50 Pro can never share ledger rows or an archive folder: the Starfront "
      "camera ships to S50P-Starfront, the home one to S50P",
      lambda: _a2cam["cam"] == SFP_CAM and any("STARFRONT_CAMERA" in w for w in _a2cam["warn"])
      and _a2cam["root"] == "S50P-Starfront" and _a2cam["home"] == "S50P", json.dumps(_a2cam))
_a2name = ("SF2 the engine really builds the share from the IP when it loads: with STARFRONT_SHARE unset and "
           "STARFRONT_SEESTAR_IP=10.9.9.9, test mode refuses to start because the share would be \\\\10.9.9.9\\EMMC "
           "Images, outside the test root (exit 3)")
if os.name == "nt":
    skip(_a2name + " [not on Windows: resolving a UNC path there would try the network]")
else:
    _a2env = dict(SFA.env)
    _a2env.pop("STARFRONT_SHARE")
    _a2env["STARFRONT_SEESTAR_IP"] = "10.9.9.9"
    _a2r = irun(_a2env, "--starfront-scan")
    check(_a2name, lambda: _a2r.returncode == 3 and "\\\\10.9.9.9\\EMMC Images" in _a2r.stderr and "STARFRONT_SHARE" in _a2r.stderr,
          _a2r.stderr[-300:])

# ── A3. guest sign-in by itself ──
sfp_sub(SFA, "M 31", "20261105-210000")
_a3 = SFA.run("--starfront-scan", extra_env={**SFP_DAY_ENV, "ASTRO_TEST_SF_DENY_ONCE": "1"})
_a3n = teh.os_calls(SFA.root, "net-use")
check("SF2 when the share's first listing is refused (access denied: ASTRO_TEST_SF_DENY_ONCE) the scan opens the "
      "guest session by itself and lists again: exit 0, the project counted, and exactly one 'net-use' call "
      "recorded (never run in a test) with the two commands, IPC$ first, each as guest with an empty password",
      lambda: _a3.returncode == 0 and "M 31:" in _a3.stdout and len(_a3n) == 1
      and [c[:2] for c in _a3n[0]["commands"]] == [["net", "use"], ["net", "use"]]
      and _a3n[0]["commands"][0][2].endswith("\\IPC$") and all(c[3:] == ["/user:guest", ""] for c in _a3n[0]["commands"]),
      _a3.stdout + _a3.stderr + json.dumps(_a3n))
_a3b = SFA.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_a3p = probe(SFA.env,
    "def E(n):\n    e = OSError(5, 'x'); e.winerror = n; return e\n"
    "res = {'kinds': {n: m.sf_is_access_denied(E(n)) for n in (5, 86, 1219, 1326, 2202, 53, 64, 2)},\n"
    "       'perm': m.sf_is_access_denied(PermissionError(13, 'x')), 'io': m.sf_is_access_denied(OSError(5, 'x'))}\n"
    "res['first'] = m.sf_guest_session('\\\\\\\\10.15.10.214\\\\EMMC Images\\\\MyWorks')\n"
    "res['again'] = m.sf_guest_session('\\\\\\\\10.15.10.214\\\\EMMC Images')\n"
    "def refuse(path):\n    raise PermissionError(13, 'access is denied', path)\n"
    "m._sf_scandir = refuse\n"
    f"r = m.run_starfront_scan(now={SFP_DAY})\n"
    "res['scan'] = {k: r.get(k) for k in ('ok', 'incomplete')}\n"
    "print('\\n' + json.dumps(res))\n")
_a3n2 = teh.os_calls(SFA.root, "net-use")[len(_a3n):]
check("SF2 without a refusal no guest session is opened; the Windows errors 5, 86, 1219, 1326 and 2202 (and a "
      "PermissionError) count as 'would not let this account in', 53, 64 and 2 do not; for a real UNC share the "
      "two commands are the 'net' command's 'use' of \\\\HOST\\IPC$ and then of \\\\HOST\\EMMC Images, each with "
      "/user:guest and an empty password, once per run; and a share that still refuses after the guest session "
      "ends the scan incomplete (one more net-use record, no loop)",
      lambda: _a3b.returncode == 0
      and _a3p["kinds"] == {"5": True, "86": True, "1219": True, "1326": True, "2202": True, "53": False, "64": False, "2": False}
      and _a3p["perm"] is True and _a3p["io"] is False and _a3p["first"] is True and _a3p["again"] is False
      and len(_a3n2) == 2
      and _a3n2[0]["commands"] == [["net", "use", "\\\\10.15.10.214\\IPC$", "/user:guest", ""],
                                   ["net", "use", "\\\\10.15.10.214\\EMMC Images", "/user:guest", ""]]
      and _a3n2[0]["host"] == "10.15.10.214" and _a3p["scan"] == {"ok": False, "incomplete": True},
      json.dumps(_a3p) + json.dumps(_a3n2))
shutil.rmtree(SFA.root, ignore_errors=True)

# ── the main fixture: a mosaic with subs, a stack and a panel; a stacks-only folder; a project with mixed settings ──
SFP = sfp_env("SFP")
SFP.env["STARFRONT_WORKERS"] = "3"
_sfp_m45 = [sfp_sub(SFP, "M 45_mosaic", f"20261105-21{i:02d}00") for i in range(4)]
_sfp_m45 += [sfp_sub(SFP, "M 45_mosaic", f"20261106-21{i:02d}00") for i in range(2)]
_sfp_m45 += [sfp_sub(SFP, "M 45_mosaic", "20261107-020000")]           # 02:00 on 7 Nov: the night of 6 Nov
for p in _sfp_m45[:2]:
    with open(p[:-4] + ".jpg", "w") as f:
        f.write("preview")
with open(_sfp_m45[0][:-4] + "_thn.jpg", "w") as f:
    f.write("thumb")
sf_fits(os.path.join(SFP.mw, "M 45_mosaic", "Stacked_7_M 45_30.0s_IRCUT_20261107-020100.fit"), dateobs="2026-11-07T08:01:00")
with open(os.path.join(SFP.mw, "M 45_mosaic", "Stacked_7_M 45_30.0s_IRCUT_20261107-020100.jpg"), "w") as f:
    f.write("stack preview")
sf_fits(os.path.join(SFP.mw, "M 45_mosaic_pt", "20261106-214000.fit"), dateobs="2026-11-07T03:40:00")
sf_fits(os.path.join(SFP.mw, "M 42", "Stacked_12_M 42_30.0s_IRCUT_20261106-230000.fit"), dateobs="2026-11-07T05:00:00")
with open(os.path.join(SFP.mw, "M 42", "Stacked_12_M 42_30.0s_IRCUT_20261106-230000.jpg"), "w") as f:
    f.write("stack preview")
sfp_sub(SFP, "NGC 1499_mosaic", "20261105-220000", exp="10.0", filt="IRCUT", gain=80)
sfp_sub(SFP, "NGC 1499_mosaic", "20261105-220100", exp="10.0", filt="IRCUT", gain=80)
sfp_sub(SFP, "NGC 1499_mosaic", "20261106-220000", exp="30.0", filt="LP", gain=200)
sfp_sub(SFP, "NGC 1499_mosaic", "20261106-220100", exp="30.0", filt="LP", gain=200)
SFP_REL = "MyWorks/M 45_mosaic_sub/" + os.path.basename(_sfp_m45[0])
# the home S50 Pro has a ledger row at the very same camera path (another unit of the same model)
probe(SFP.env, "st = m.State(); st.new_ledger()\n"
               f"st.add_file({SFP_REL!r}, filename={os.path.basename(_sfp_m45[0])!r}, size=2880, sha256='a' * 64, origin='import',"
               " device='seestar', target='M 45_mosaic', displayName='M 45 - Pleiades (mosaic)', sourceType='sub',"
               " camera='ZWO Seestar S50 Pro', scope='Seestar S50 Pro', night='2026-10-01', dayNumber=1,"
               " importedAt='2026-10-02T080000', dest=os.path.join(m.SEESTAR_DEST_S50PRO, 'M 45 - Pleiades (mosaic)', 'M 45_mosaic_sub Day 1'),"
               " verifiedAtImport=True)\nst.save_ledger()\nprint('{}')\n")
_sfp_home_row = SFP.ledger()["files"][SFP_REL]

# before any scan: the importer has not met the telescope
sfp_roof(SFP, "closed", SFP_SINCE)
_g0 = sfp_pull(SFP, "M 45_mosaic")
check("SF2 pull guard: a telescope the importer has never met is refused ('Run a scan first')",
      lambda: _g0["ok"] is False and _g0["refused"] is True and "Run a scan first" in _g0["reason"], json.dumps(_g0))
SFP.run("--starfront-target", "M 42", "0.001")
_n_push_p = len(teh.os_calls(SFP.root, "push"))
_p1 = SFP.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_pp = {p["name"]: p for p in sf_last(SFP)["projects"]}

# ── A4. stacks-only folders ──
check("SF2 a MyWorks folder with stacks and no subs folder (the real 'M 42') is 'stacks-only': no target, no per "
      "cent, no ETA, never ready and never a push even with a target of 0.001 h; its line reads 'M 42: stacks only "
      "(1 stack, 0.0 GB)'; it stays in the record's project list with that status",
      lambda: _pp["M 42"]["status"] == "stacks-only" and _pp["M 42"]["targetHours"] is None
      and _pp["M 42"]["percent"] is None and _pp["M 42"]["eta"] is None and _pp["M 42"]["stacks"] == 1
      and _pp["M 42"]["subs"] == 0 and _pp["M 42"]["hours"] == 0 and _pp["M 42"]["notifiedReadyAt"] is None
      and "▸ M 42: stacks only (1 stack, 0.0 GB)" in _p1.stdout and " of 20 h" not in [ln for ln in _p1.stdout.splitlines() if ln.startswith("▸ M 42:")][0]
      and len(teh.os_calls(SFP.root, "push")) == _n_push_p
      and sfp_status(SFP)["projects"]["M 42"]["status"] == "stacks-only"
      and _pp["M 45_mosaic"]["status"] == "collecting" and _pp["M 45_mosaic"]["targetHours"] == 20,
      _p1.stdout + json.dumps(_pp.get("M 42")))

# ── A5. mixed settings say what is mixed ──
check("SF2 the mixed-settings flag comes with words, in the record ('flagNotes') and on the scan's line: NGC 1499 "
      "mixes 10 s and 30 s, IRCUT and LP, gain 80 and 200; a project with nothing mixed has an empty flagNotes",
      lambda: "mixed-settings" in _pp["NGC 1499_mosaic"]["flags"]
      and _pp["NGC 1499_mosaic"]["flagNotes"] == {"mixed-settings": "exposure 10.0s and 30.0s; filter IRCUT and LP; gain 80 and 200"}
      and "flags: mixed-settings (exposure 10.0s and 30.0s; filter IRCUT and LP; gain 80 and 200)" in _p1.stdout
      and _pp["M 45_mosaic"]["flagNotes"] == {} and "mixed-settings" not in _pp["M 45_mosaic"]["flags"],
      _p1.stdout + json.dumps(_pp.get("NGC 1499_mosaic", {}).get("flagNotes")))
_a5 = probe(SFP.env, "w = m.sf_mixed_words\n"
                     "print(json.dumps([w({10.0, 30.0}, {'LP'}, set()), w({30.0}, {'IRCUT', 'LP'}, {200.0}), w({30.0}, {'LP'}, {80.0, 200.0}),"
                     " w({10.0, 30.0, 60.0}, {'LP'}, set()), w({30.0}, {'none', 'LP'}, set()), w({30.0}, {'LP'}, {200.0})]))\n")
check("SF2 ...one kind at a time: 'exposure 10.0s and 30.0s', 'filter IRCUT and LP', 'gain 80 and 200'; three "
      "values read '10.0s, 30.0s and 60.0s'; nothing mixed gives no words",
      lambda: _a5 == ["exposure 10.0s and 30.0s", "filter IRCUT and LP", "gain 80 and 200",
                      "exposure 10.0s, 30.0s and 60.0s", "filter LP and none in the name", ""], json.dumps(_a5))

# ── B. the pull's guards, each alone ──
_sfp_ledger0 = open(os.path.join(SFP.state, "ledger.json"), "rb").read()
_sfp_tree0 = sfp_share_tree(SFP)
open(os.path.join(SFP.state, "starfront-pause"), "w").close()
_g1 = sfp_pull(SFP, "M 45_mosaic")
os.remove(os.path.join(SFP.state, "starfront-pause"))
_g2 = sfp_pull(SFP, "M 45_mosaic", now=SFP_NIGHT, env={**SFP.env, "STARFRONT_DAYTIME_ONLY": "1"})
os.remove(SFP.tunnel)
_g3 = sfp_pull(SFP, "M 45_mosaic")
open(SFP.tunnel, "w").close()
_g6 = sfp_pull(SFP, "M 45_mosaic", now="m.datetime(2026, 11, 7, 13, 30, tzinfo=m.timezone.utc)")   # 07:30 in Texas: closed for half an hour
sfp_roof(SFP, "open", "2026-11-07T01:00:00Z")
_g4 = sfp_pull(SFP, "M 45_mosaic")
os.remove(os.path.join(SFP.roof, "roof", "B15.json"))
_g5 = sfp_pull(SFP, "M 45_mosaic")
sfp_roof(SFP, "closed", SFP_SINCE)
with open(os.path.join(SFP.state, "import.lock"), "w") as f:
    json.dump({"pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H%M%S"), "what": "import", "host": "test"}, f)
_g7 = sfp_pull(SFP, "M 45_mosaic")
_g7lock = os.path.exists(os.path.join(SFP.state, "import.lock"))
os.remove(os.path.join(SFP.state, "import.lock"))
_g8 = sfp_pull(SFP, "M 99")
_g9 = sfp_pull(SFP, "M 42")
_g10 = SFP.run("--starfront-pull", "M 99", extra_env=SFP_DAY_ENV)
_g11 = sfp_pull(SFP, "M 45_mosaic", before="m.sf_local_free = lambda p: 1000\n")
check("SF2 pull guards, one at a time, each a refusal in one plain sentence: the starfront-pause flag; night at "
      "the site (00:00 in Texas; since 1.10.6 only with STARFRONT_DAYTIME_ONLY); the tunnel down",
      lambda: all(g["ok"] is False and g["refused"] is True for g in (_g1, _g2, _g3))
      and "starfront-pause" in _g1["reason"] and "night at the site" in _g2["reason"] and "Texas daytime" in _g2["reason"]
      and "tunnel to Starfront is down" in _g3["reason"],
      json.dumps([_g1, _g2, _g3]))
check("SF2 pull guards: the roof open; the roof unreadable (no roof file); the roof closed only half an hour ago "
      "(a pull waits for 2 hours)",
      lambda: all(g["ok"] is False and g["refused"] is True for g in (_g4, _g5, _g6))
      and "roof is open" in _g4["reason"] and "roof could not be read" in _g5["reason"]
      and "closed for 0.5 h" in _g6["reason"] and "waits for 2 hours" in _g6["reason"],
      json.dumps([_g4, _g5, _g6]))
check("SF2 pull guards: the import lock held by another job (and that job's lock is left alone); a project that "
      "is not on the telescope (the names it holds are listed); a stacks-only project; too little room on this "
      "computer's disk for the project; from the command line a refusal is 'Pull refused: ...' and exit 1",
      lambda: all(g["ok"] is False and g["refused"] is True for g in (_g7, _g8, _g9, _g11))
      and "free where the frames go" in _g11["reason"] and "Make room first" in _g11["reason"]
      and "import lock" in _g7["reason"] and _g7lock is True
      and "no project called 'M 99'" in _g8["reason"] and "M 45_mosaic" in _g8["reason"] and "NGC 1499_mosaic" in _g8["reason"]
      and "only the Seestar's own stacks" in _g9["reason"]
      and _g10.returncode == 1 and "Pull refused: there is no project called 'M 99'" in _g10.stderr,
      json.dumps([_g7, _g8, _g9]) + _g10.stderr)
_rc = probe(SFP.env,
    "tz = m.sf_zone(); now = m.datetime(2026, 11, 7, 18, 0, tzinfo=m.timezone.utc)\n"
    "def row(h, mi, state, since=None):\n"
    "    raw = json.dumps({'roof': state, **({'state_update': since} if since else {})})\n"
    "    return {'at': m._utc_iso(m.datetime(2026, 11, 7, h, mi, tzinfo=m.timezone.utc)), 'state': state, 'raw': raw}\n"
    "def hours(rows):\n"
    "    r = rows[-1]; return m.sf_roof_closed_hours({'state': r['state'], 'raw': r['raw']}, now, tz, rows=rows)\n"
    "res = {\n"
    " 'open': hours([row(18, 0, 'open')]),\n"
    " 'firstNoTime': hours([row(18, 0, 'closed')]),\n"
    " 'firstFileTime': hours([row(18, 0, 'closed', '2026-11-07T12:00:00Z')]),\n"
    " 'byReadings': hours([row(11, 0, 'open'), row(12, 0, 'closed'), row(12, 20, 'closed'), row(18, 0, 'closed')]),\n"
    " 'stableFileTime': hours([row(13, 0, 'closed', '2026-11-07T12:30:00Z'), row(18, 0, 'closed', '2026-11-07T12:30:00Z')]),\n"
    " 'refreshTime': hours([row(13, 0, 'closed', '2026-11-07T13:00:00Z'), row(18, 0, 'closed', '2026-11-07T18:00:00Z')]),\n"
    " 'reopened': hours([row(12, 0, 'closed'), row(16, 0, 'open'), row(17, 30, 'closed'), row(18, 0, 'closed')]),\n"
    " 'siteClock': m.sf_parse_when('2026-11-07 06:30:00', tz, now).isoformat(),\n"
    " 'epoch': m.sf_parse_when('1794052800', tz, now).isoformat(), 'junk': m.sf_parse_when('soon', tz, now)}\n"
    "print(json.dumps(res))\n")
check("SF2 'closed for how long' is worked out from the roof log's unbroken run of closed readings, or from the "
      "roof file's own time when that time stays the same between readings (the time of the change); a file time "
      "that moves while the roof stays closed is only a refresh and the readings decide; a single closed reading "
      "with no time counts as 0 h; a roof seen open in between starts the count again; a time with no zone is "
      "taken the cautious way (the later of UTC and the site's clock)",
      lambda: _rc["open"] is None and _rc["firstNoTime"] == 0 and _rc["firstFileTime"] == 6 and _rc["byReadings"] == 6
      and _rc["stableFileTime"] == 5.5 and _rc["refreshTime"] == 5 and _rc["reopened"] == 0.5
      and _rc["siteClock"] == "2026-11-07T12:30:00+00:00" and _rc["epoch"].startswith("2026-11-07T") and _rc["junk"] is None,
      json.dumps(_rc))
check("SF2 none of those refusals copied or changed anything: no Starfront folder on this computer, the ledger "
      "byte for byte as it was, the share untouched, no project marked as being pulled",
      lambda: not os.path.exists(SFP.sfdest) and open(os.path.join(SFP.state, "ledger.json"), "rb").read() == _sfp_ledger0
      and sfp_share_tree(SFP) == _sfp_tree0
      and all(p.get("status") != "pulling" and "pulled" not in p for p in sfp_status(SFP)["projects"].values()),
      str(sfp_files(os.path.join(SFP.root, "dest"))))

# ── the dry run ──
_sfp_st0 = sfp_status(SFP)["projects"]
_n_push_p = len(teh.os_calls(SFP.root, "push"))            # (the tunnel-down guard above said its alert once)
_dr = SFP.run("--starfront-pull", "M 45_mosaic", "--dry-run", extra_env=SFP_DAY_ENV)
check("SF2 --dry-run runs every guard, says what it would copy (10 files: 7 subs over 2 nights in Day 1 and Day 2, "
      "1 stack and its JPG, 1 mosaic panel; where to; the dark library's 3 files) and changes nothing: no folder made, the "
      "ledger and the project statuses as they were, the share untouched, no receipt, no push, the lock released",
      lambda: _dr.returncode == 0 and "10 files to bring home" in _dr.stdout and "2 nights" in _dr.stdout
      and "1 stack JPG," in _dr.stdout
      and "M 45_mosaic_sub Day 1 (night of 2026-11-05): 4 subs" in _dr.stdout
      and "M 45_mosaic_sub Day 2 (night of 2026-11-06): 3 subs" in _dr.stdout
      and "1 stack," in _dr.stdout and "1 mosaic panel," in _dr.stdout and "dark library: 3 of 3 files would be copied" in _dr.stdout
      and os.path.join(SFP.sfdest, "M 45 - Pleiades (mosaic)") in _dr.stdout
      and "Nothing was copied and nothing was changed" in _dr.stdout
      and not os.path.exists(SFP.sfdest) and open(os.path.join(SFP.state, "ledger.json"), "rb").read() == _sfp_ledger0
      and sfp_status(SFP)["projects"] == _sfp_st0 and sfp_share_tree(SFP) == _sfp_tree0
      and not os.path.isdir(os.path.join(SFP.receipts, "Seestar S50 Pro (Starfront)"))
      and len(teh.os_calls(SFP.root, "push")) == _n_push_p and not os.path.exists(os.path.join(SFP.state, "import.lock")),
      _dr.stdout + _dr.stderr)

# ── the pull itself ──
_SFP_SPY = (
    "import threading\n"
    "extra.update({'copyThreads': set(), 'ledgerThreads': set(), 'during': []})\n"
    "_copy, _add, _jobs = m.copy_file_verified, m.State.add_file, m.sf_run_jobs\n"
    "def copy(*a, **k):\n    extra['copyThreads'].add(threading.current_thread().name); return _copy(*a, **k)\n"
    "def add(self, *a, **k):\n    extra['ledgerThreads'].add(threading.current_thread().name); return _add(self, *a, **k)\n"
    "def jobs(*a, **k):\n"
    "    extra['during'].append(m.sf_status_read()['projects'].get('M 45_mosaic', {}).get('status')); return _jobs(*a, **k)\n"
    "m.copy_file_verified, m.State.add_file, m.sf_run_jobs = copy, add, jobs\n")
_n_notify_p = len(teh.os_calls(SFP.root, "notify"))
_pl = sfp_pull(SFP, "M 45_mosaic", before=_SFP_SPY,
               after="extra['copyThreads'] = sorted(extra['copyThreads']); extra['ledgerThreads'] = sorted(extra['ledgerThreads'])\n",
               env={**SFP.env, "ASTRO_TEST_SF_SLOW_MS": "60", "ASTRO_TEST_UNBUFFERED": "0"})
_sfp_proj = os.path.join(SFP.sfdest, "M 45 - Pleiades (mosaic)")
_sfp_got = sfp_files(SFP.sfdest)
check("SF2 the pull copies the FITS (7 subs, the stack, the mosaic panel) and, since 1.10.7, the stack's own JPG "
      "beside it (Brett, 26 Nov 2026); never a sub's JPG preview or a thumbnail; laid out as the home Seestar "
      "import lays out a project: <display>/<project>_sub Day N by night, the stack and its JPG at the project's "
      "root, the panel in panels/",
      lambda: _pl["ok"] is True and _pl["copied"] == 10
      and sorted(f for f in _sfp_got if not f.startswith("darklibrary/")) == sorted(
          [f"M 45 - Pleiades (mosaic)/M 45_mosaic_sub Day 1/{os.path.basename(p)}" for p in _sfp_m45[:4]]
          + [f"M 45 - Pleiades (mosaic)/M 45_mosaic_sub Day 2/{os.path.basename(p)}" for p in _sfp_m45[4:]]
          + ["M 45 - Pleiades (mosaic)/Stacked_7_M 45_30.0s_IRCUT_20261107-020100.fit",
             "M 45 - Pleiades (mosaic)/Stacked_7_M 45_30.0s_IRCUT_20261107-020100.jpg",
             "M 45 - Pleiades (mosaic)/panels/20261106-214000.fit"])
      and not any(f.lower().endswith(("_thn.jpg", ".partial")) for f in _sfp_got)
      and [f for f in _sfp_got if f.lower().endswith(".jpg")] == ["M 45 - Pleiades (mosaic)/Stacked_7_M 45_30.0s_IRCUT_20261107-020100.jpg"],
      json.dumps(_pl)[:1500] + str(_sfp_got))
check("SF2 nights are the site's: the sub stamped 02:00 on 7 Nov went into Day 2 with the night of 6 Nov's subs, "
      "and its ledger row says night 2026-11-06",
      lambda: os.path.isfile(os.path.join(_sfp_proj, "M 45_mosaic_sub Day 2", os.path.basename(_sfp_m45[6])))
      and [r["night"] for k, r in SFP.ledger()["files"].items() if "20261107-020000" in k and r["camera"] == SFP_CAM] == ["2026-11-06"],
      str(_sfp_got))
_sfp_rows = {k: r for k, r in SFP.ledger()["files"].items() if r.get("camera") == SFP_CAM}
_sfp_sub_row = next(r for k, r in _sfp_rows.items() if "20261105-210100" in k)
check("SF2 every pulled file has a ledger row with the Starfront camera from the configuration (the FITS header "
      "says CREATOR 'ZWO Seestar S50 Pro'; it is never asked), device seestar, the site, the project as target, "
      "the display name, the kind (sub, stack, panel), the Day, the exposure from the name, the hash of the "
      "bytes on this computer, verified, and the second local read's mode",
      lambda: len(_sfp_rows) == 10 and all(r["device"] == "seestar" and r["site"] == "Starfront" and r["verifiedAtImport"] is True
                                          and r["scope"] == "Seestar S50 Pro (Starfront)" and r["origin"] == "import"
                                          and r["displayName"] == "M 45 - Pleiades (mosaic)"
                                          and r["sha256"] == sfp_sha(os.path.join(r["dest"], r["filename"]))
                                          and r["localRehash"] in ("buffered", "unbuffered") and isinstance(r["cameraMtimeNs"], int)
                                          for r in _sfp_rows.values())
      and sorted(r["sourceType"] for r in _sfp_rows.values()) == ["panel", "stack", "stack-jpg"] + ["sub"] * 7
      and _sfp_sub_row["target"] == "M 45_mosaic" and _sfp_sub_row["dayNumber"] == 1 and _sfp_sub_row["exposureSeconds"] == 30.0
      and _sfp_sub_row["night"] == "2026-11-05" and _sfp_sub_row["filter"] == "IRCUT"
      and next(r for r in _sfp_rows.values() if r["sourceType"] == "panel")["target"] == "M 45"
      and next(r for r in _sfp_rows.values() if r["sourceType"] == "stack")["subCount"] == 7,
      json.dumps(_sfp_sub_row))
check("SF2 Starfront and home rows never collide: the home S50 Pro's row at the very same camera path is exactly "
      "as it was under the plain key, and the Starfront row for that path sits under '<path>|cam=ZWO Seestar S50 "
      "Pro (Starfront)'; every other Starfront row has the plain key (no home row there)",
      lambda: SFP.ledger()["files"][SFP_REL] == _sfp_home_row
      and SFP.ledger()["files"][SFP_REL + "|cam=" + SFP_CAM]["camera"] == SFP_CAM
      and SFP.ledger()["files"][SFP_REL + "|cam=" + SFP_CAM]["sha256"] == sfp_sha(_sfp_m45[0])
      and sum(1 for k in _sfp_rows if "|cam=" in k) == 1,
      str(sorted(SFP.ledger()["files"]))[:900])
check("SF2 parallel copies respect STARFRONT_WORKERS (3 here): never more than 3 copies at once, and with slowed "
      "copies exactly 3 ran together; the copies ran on worker threads, and ONE thread (the main one) added every "
      "ledger row",
      lambda: _pl["maxActive"] == 3 and _pl["extra"]["ledgerThreads"] == ["MainThread"]
      and all(t.startswith("starfront-") for t in _pl["extra"]["copyThreads"]) and len(_pl["extra"]["copyThreads"]) == 10,
      json.dumps([_pl.get("maxActive"), _pl.get("extra")]))
_sfp_stp = sfp_status(SFP)["projects"]["M 45_mosaic"]
_sfp_push = [c["text"] for c in teh.os_calls(SFP.root, "push")[_n_push_p:]]
check("SF2 the project's status: 'pulling' while the copies run, then 'pulled-awaiting-clear' with what is home "
      "(10 files, 9 of them .fit, 7 subs, 0.06 h) and no leftover mark of a running pull; the read of the source was buffered here "
      "(ASTRO_TEST_UNBUFFERED=0), so NO row is marked sourceRehashed and the push says 'M 45_mosaic pulled; "
      "source check still to do'",
      lambda: _pl["extra"]["during"][0] == "pulling" and _sfp_stp["status"] == "pulled-awaiting-clear"
      and _sfp_stp["pulled"] == {"files": 10, "fits": 9, "hours": 0.06, "subs": 7, "of": 10} and "pullPid" not in _sfp_stp
      and _sfp_stp["sourceRehashed"] == 0 and _sfp_stp["pulledSignature"]
      and not any(r.get("sourceRehashed") for r in _sfp_rows.values()) and not any("sourceSha256" in r for r in _sfp_rows.values())
      and _sfp_push == ["M 45_mosaic pulled; source check still to do"]
      and _pl["reread"]["proven"] == 0 and _pl["reread"]["read"] == "buffered",
      json.dumps([_pl.get("extra"), _sfp_stp, _sfp_push, _pl.get("reread")]))
_sfp_rcpt_dir = os.path.join(SFP.receipts, "Seestar S50 Pro (Starfront)")
_sfp_rcpt = json.load(open(os.path.join(_sfp_rcpt_dir, sorted(os.listdir(_sfp_rcpt_dir))[0]), encoding="utf-8"))
check("SF2 the AstroLog receipt is written as the Seestar import writes one (telescope, importedAt, sessions with "
      "the display name, the project, the Day and its folder), with the site ('Starfront'), the hours and the "
      "nights added",
      lambda: len(os.listdir(_sfp_rcpt_dir)) == 1 and _sfp_rcpt["version"] == 1 and _sfp_rcpt["source"] == "seestar-import"
      and _sfp_rcpt["telescope"] == "Seestar S50 Pro (Starfront)" and _sfp_rcpt["site"] == "Starfront"
      and _sfp_rcpt["hours"] == 0.06 and _sfp_rcpt["nights"] == ["2026-11-05", "2026-11-06"] and _sfp_rcpt["nightCount"] == 2
      and [(s["dayNumber"], s["night"], s["framesCopied"], s["hours"]) for s in _sfp_rcpt["sessions"]]
      == [(1, "2026-11-05", 4, 0.03), (2, "2026-11-06", 3, 0.03)]
      and all(s["targetDisplayName"] == "M 45 - Pleiades (mosaic)" and s["seestarProjectName"] == "M 45_mosaic"
              and s["isMosaic"] is True for s in _sfp_rcpt["sessions"])
      and _sfp_rcpt["sessions"][0]["fitsFolderPath"] == os.path.join(_sfp_proj, "M 45_mosaic_sub Day 1")
      and _sfp_rcpt["sessions"][0]["stacks"][0]["filename"] == "Stacked_7_M 45_30.0s_IRCUT_20261107-020100.fit",
      json.dumps(_sfp_rcpt)[:1500])
_sfp_dark = os.path.join(SFP.sfdest, "darklibrary")
check("SF2 the pull also brings the dark library home (3 files, the same bytes) into <workbench>/darklibrary, and "
      "nothing on the share was written, renamed or deleted by any of it: every file's size and time, and every "
      "folder's time, is as before the first scan",
      lambda: sorted(os.listdir(_sfp_dark)) == sorted(os.listdir(os.path.join(SFP.share, "darklibrary")))
      and all(sfp_sha(os.path.join(_sfp_dark, f)) == sfp_sha(os.path.join(SFP.share, "darklibrary", f)) for f in os.listdir(_sfp_dark))
      and _pl["dark"]["copied"] == 3 and sfp_share_tree(SFP) == _sfp_tree0
      and {c["kind"] for c in teh.os_calls(SFP.root)} <= {"push", "notify", "sc"},
      json.dumps(_pl.get("dark")))

# ── the second read of the source ──
_rh0 = SFP.run("--starfront-pull", "M 45_mosaic", "--rehash-only", extra_env={**SFP_DAY_ENV, "ASTRO_TEST_UNBUFFERED": "0"})
_rh0rows = [r for r in SFP.ledger()["files"].values() if r.get("camera") == SFP_CAM]
_rh1 = SFP.run("--starfront-pull", "M 45_mosaic", "--rehash-only", extra_env={**SFP_DAY_ENV, "ASTRO_TEST_UNBUFFERED": "1"})
_rh1rows = [r for r in SFP.ledger()["files"].values() if r.get("camera") == SFP_CAM]
check("SF2 --rehash-only reads the source again and copies nothing; a buffered read is NOT proof (no row marked, "
      "and the reading stops after the first file since it could prove nothing), an unbuffered one is: every row "
      "then carries sourceRehashed true, sourceSha256 equal to its sha256, and sourceRehashedAt; the push says "
      "'M 45_mosaic pulled and verified'",
      lambda: _rh0.returncode == 0 and not any(r.get("sourceRehashed") for r in _rh0rows)
      and "proves nothing here" in _rh0.stdout
      and _rh1.returncode == 0 and len(_rh1rows) == 10
      and all(r["sourceRehashed"] is True and r["sourceSha256"] == r["sha256"] and r["sourceRehashedAt"]
              and r["sourceRead"] == "unbuffered" for r in _rh1rows)
      and "all 10 files read again from the telescope and matched" in _rh1.stdout
      and [c["text"] for c in teh.os_calls(SFP.root, "push")[_n_push_p:]] == ["M 45_mosaic pulled; source check still to do",
                                                                              "M 45_mosaic pulled and verified"]
      and sfp_status(SFP)["projects"]["M 45_mosaic"]["sourceRehashed"] == 10
      and sfp_files(SFP.sfdest) == _sfp_got and sfp_share_tree(SFP) == _sfp_tree0,
      _rh0.stdout + _rh0.stderr + _rh1.stdout + _rh1.stderr)

# ── the record: the pulled project on the Starfront unit, by its ledger hours ──
SFP.run("--starfront-scan", extra_env=SFP_DAY_ENV)
def sfp_record(e):
    return probe(e.env, "st = m.State()\nextra, names = m.projects_inputs(st)\ncollect = {}\n"
                 "d = m.build_projects(st, extra, today='2026-11-08', custom_names=names, collect=collect)\n"
                 f"o = m.observatory_from(d, collect, st, now=m.datetime(2026, 11, 8, 12, 0), pending=None, starfront=m.starfront_section(now={SFP_DAY}))\n"
                 "print(json.dumps(o))\n")
_rec = sfp_record(SFP)
_rec_u = [u for u in _rec.get("units", []) if u.get("id") == "S50P-STARFRONT"]
_rec_p = {p["name"]: p for p in (_rec.get("starfront") or {}).get("projects", [])}
check("SF2 once pulled rows exist the Starfront unit card is still ONE card ('S50 Pro · Starfront', site "
      "Starfront), now showing the pulled project by its ledger rows (7 frames, 0.06 h, 2 nights, from the "
      "project layer) beside the project still collecting on the telescope (by the scan's facts); the "
      "stacks-only folder is not a dataset on it",
      lambda: len(_rec_u) == 1 and _rec_u[0]["label"] == "S50 Pro · Starfront" and _rec_u[0]["site"] == "Starfront"
      and _rec_u[0]["starfront"] is True and _rec_u[0]["kind"] == "seestar"
      and {c["tid"]: (c["frames"], c["hours"], c["nights"]) for c in _rec_u[0]["current"]}["M45"] == (7, 0.06, 2)
      and "Starfront Seestar" not in {c["tid"]: c["reason"] for c in _rec_u[0]["current"]}["M45"]
      and {c["tid"]: c["nextAction"] for c in _rec_u[0]["current"]}["NGC1499"].startswith("Collecting · 0.0 of 20 h")
      and all(set(c) == P2_SUMMARY_KEYS for c in _rec_u[0]["current"])
      and [c["tid"] for c in _rec_u[0]["current"]].count("M42") == 0
      and len([s for s in _rec["scopes"] if s["id"] == "S50P-STARFRONT" and s.get("site") == "Starfront" and s["frames"] == 7]) == 1
      # the home S50 Pro's frame at the very same camera path and size is another frame, counted on its own scope
      and [s["frames"] for s in _rec["scopes"] if s["id"] == "S50P"] == [1],
      json.dumps(_rec_u)[:1500] + json.dumps([(s["id"], s["frames"]) for s in _rec.get("scopes", [])]))
check("SF2 the record's starfront section: the pulled project carries 'pulled' (10 files, 0.06 h home), "
      "'sourceRehashed' (10) and the status 'pulled-awaiting-clear'; a project not pulled carries zeros; the "
      "stacks-only folder keeps its status; flagNotes and the remembered telescope are there",
      lambda: _rec_p["M 45_mosaic"]["pulled"] == {"files": 10, "hours": 0.06} and _rec_p["M 45_mosaic"]["sourceRehashed"] == 10
      and _rec_p["M 45_mosaic"]["status"] == "pulled-awaiting-clear" and _rec_p["M 45_mosaic"]["eta"] is None
      and _rec_p["NGC 1499_mosaic"]["pulled"] == {"files": 0, "hours": 0.0} and _rec_p["NGC 1499_mosaic"]["sourceRehashed"] == 0
      and _rec_p["NGC 1499_mosaic"]["status"] == "collecting" and _rec_p["M 42"]["status"] == "stacks-only"
      and _rec_p["NGC 1499_mosaic"]["flagNotes"]["mixed-settings"].startswith("exposure 10.0s and 30.0s")
      and _rec["starfront"]["device"]["remembered"] is True
      and _rec["starfront"]["device"]["words"] == "darklibrary of 3 files, 111.5 GB",
      json.dumps(_rec_p)[:1500])

_rec0 = probe(SFP.env, "st = m.State()\nextra, names = m.projects_inputs(st)\ncollect = {}\n"
              "d = m.build_projects(st, extra, today='2026-11-08', custom_names=names, collect=collect)\n"
              f"sec = m.starfront_section(now={SFP_DAY}); sec['projects'] = []\n"
              "o = m.observatory_from(d, collect, st, now=m.datetime(2026, 11, 8, 12, 0), pending=None, starfront=sec)\n"
              "print(json.dumps([u for u in o['units'] if u['id'] == 'S50P-STARFRONT']))\n")
check("SF2 ...and when the telescope holds no project any more (all of it home), the card made from the ledger "
      "keeps its Starfront label and site and still shows the pulled project",
      lambda: len(_rec0) == 1 and _rec0[0]["label"] == "S50 Pro · Starfront" and _rec0[0]["site"] == "Starfront"
      and _rec0[0]["starfront"] is True and [c["tid"] for c in _rec0[0]["current"]] == ["M45"],
      json.dumps(_rec0)[:600])

# ── a second pull of a project that has grown ──
_sfp_rows1 = {k: dict(r) for k, r in SFP.ledger()["files"].items() if r.get("camera") == SFP_CAM}
_sfp_new = [sfp_sub(SFP, "M 45_mosaic", "20261107-210000"), sfp_sub(SFP, "M 45_mosaic", "20261107-210100"),
            sfp_sub(SFP, "M 45_mosaic", "20261106-230000")]
with open(os.path.join(SFP.share, "darklibrary", "dark_120s_gain200.fit"), "wb") as f:
    f.write(b"N" * 2222)                                        # a new dark
_sfp_old_dark = open(os.path.join(SFP.share, "darklibrary", "dark_30s_gain200.fit"), "rb").read()
with open(os.path.join(SFP.share, "darklibrary", "dark_30s_gain200.fit"), "wb") as f:
    f.write(b"C" * 2100)                                        # a dark the Seestar took again
_sfp_tree1 = sfp_share_tree(SFP)
SFP.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_sfp_grown = {p["name"]: p for p in sf_last(SFP)["projects"]}["M 45_mosaic"]
_pl2 = sfp_pull(SFP, "M 45_mosaic", before=(
    "extra['copied'] = []\n_copy = m.copy_file_verified\n"
    "def copy(src, dst, **k):\n    extra['copied'].append(os.path.basename(src)); return _copy(src, dst, **k)\n"
    "m.copy_file_verified = copy\n"), env={**SFP.env, "ASTRO_TEST_UNBUFFERED": "1"})
_sfp_rows2 = {k: r for k, r in SFP.ledger()["files"].items() if r.get("camera") == SFP_CAM}
check("SF2 a project that grew after its pull goes back to being judged by its hours at the next scan (the mark "
      "'pulled-awaiting-clear' stands only while the telescope holds exactly what the pull saw), still saying "
      "what is home",
      lambda: _sfp_grown["status"] == "collecting" and _sfp_grown["pulled"]["files"] == 10 and _sfp_grown["subs"] == 10,
      json.dumps({k: _sfp_grown.get(k) for k in ("status", "pulled", "subs")}))
check("SF2 a second pull continues: the 10 files whose ledger rows are proven are skipped without being copied "
      "again (only the 3 new subs and the 2 darks are copied), the new night gets Day 3 (the numbering carries "
      "on), the new sub of an earlier night joins that night's Day 2, and the first pull's rows are untouched",
      lambda: _pl2["ok"] is True and _pl2["copied"] == 3 and _pl2["skipped"] == 10
      and sorted(_pl2["extra"]["copied"]) == sorted([os.path.basename(p) for p in _sfp_new]
                                                    + ["dark_120s_gain200.fit", "dark_30s_gain200.fit"])
      and sorted(os.listdir(os.path.join(_sfp_proj, "M 45_mosaic_sub Day 3"))) == sorted(os.path.basename(p) for p in _sfp_new[:2])
      and os.path.isfile(os.path.join(_sfp_proj, "M 45_mosaic_sub Day 2", os.path.basename(_sfp_new[2])))
      and not os.path.isdir(os.path.join(_sfp_proj, "M 45_mosaic_sub Day 4"))
      and all(_sfp_rows2[k] == r for k, r in _sfp_rows1.items()) and len(_sfp_rows2) == 13
      and sorted({r["dayNumber"] for r in _sfp_rows2.values() if r["sourceType"] == "sub"}) == [1, 2, 3]
      and sfp_status(SFP)["projects"]["M 45_mosaic"]["status"] == "pulled-awaiting-clear"
      and sfp_status(SFP)["projects"]["M 45_mosaic"]["pulled"]["files"] == 13
      and all(r["sourceRehashed"] is True for r in _sfp_rows2.values()),
      json.dumps(_pl2)[:1200])
_sfp_earlier = [f for f in sfp_files(_sfp_dark) if f.startswith("_earlier/")]
check("SF2 the dark library: only the new and the changed dark were copied; the changed one's earlier copy was "
      "kept (moved under darklibrary/_earlier/<time>/ with its old bytes, never deleted), the copy at the top is "
      "the new one, the untouched darks were left alone, and the share's darks are as the Seestar wrote them",
      lambda: _pl2["dark"]["copied"] == 2 and _pl2["dark"]["kept"] == 2
      and len(_sfp_earlier) == 1 and _sfp_earlier[0].endswith("/dark_30s_gain200.fit")
      and open(os.path.join(_sfp_dark, _sfp_earlier[0]), "rb").read() == _sfp_old_dark
      and open(os.path.join(_sfp_dark, "dark_30s_gain200.fit"), "rb").read() == b"C" * 2100
      and open(os.path.join(_sfp_dark, "dark_120s_gain200.fit"), "rb").read() == b"N" * 2222
      and sfp_share_tree(SFP) == _sfp_tree1,
      json.dumps(_pl2.get("dark")) + str(sfp_files(_sfp_dark)))

# ── the dark library is never deletable; nothing is ever written on a share ──
_gw = probe(SFP.env,
    "res = {}\n"
    "def tried(k, fn):\n"
    "    try:\n        fn(); res[k] = 'allowed'\n"
    "    except m.StarfrontRefused as e:\n        res[k] = 'refused: ' + str(e)[:60]\n"
    "    except Exception as e:\n        res[k] = type(e).__name__\n"
    "share, dest = m.STARFRONT_SHARE, m.SEESTAR_DEST_S50PRO_STARFRONT\n"
    "sdark = os.path.join(share, 'darklibrary', 'dark_60s_gain200.fit'); ldark = os.path.join(dest, 'darklibrary', 'dark_60s_gain200.fit')\n"
    "sub = os.path.join(share, 'MyWorks', 'M 45_mosaic_sub', 'x.fit')\n"
    "tried('deleteShareDark', lambda: m.sf_guard_write(sdark, deleting=True))\n"
    "tried('deleteLocalDark', lambda: m.sf_guard_write(ldark, deleting=True))\n"
    "tried('deleteDarkFolder', lambda: m.sf_guard_write(os.path.join(dest, 'darklibrary'), deleting=True))\n"
    "tried('writeShare', lambda: m.sf_guard_write(sub))\n"
    "tried('writeShareRoot', lambda: m.sf_guard_write(share))\n"
    "tried('writeRoofShare', lambda: m.sf_guard_write(os.path.join(m.STARFRONT_ROOF_SHARE, 'roof', 'B15.json')))\n"
    "tried('climb', lambda: m.sf_guard_write(os.path.join(dest, '..', '..', 'starfront-share', 'MyWorks', 'x.fit')))\n"
    "tried('writeLocal', lambda: m.sf_guard_write(os.path.join(dest, 'M 45 - Pleiades (mosaic)', 'x.fit')))\n"
    "tried('moveDarkOut', lambda: m._sf_local_move(ldark, os.path.join(dest, 'elsewhere', 'd.fit')))\n"
    "tried('setAsideDarkOut', lambda: m.sf_set_aside(ldark, dest))\n"
    "tried('copyOntoShare', lambda: m._sf_local_copy(ldark, sub))\n"
    "tried('mkdirOnShare', lambda: m._sf_local_makedirs(os.path.join(share, 'MyWorks', 'new')))\n"
    "tried('moveFromShare', lambda: m._sf_local_move(sdark, os.path.join(dest, 'darklibrary', 'moved.fit')))\n"
    "res['darkStillThere'] = os.path.isfile(ldark) and os.path.isfile(sdark)\n"
    "print(json.dumps(res))\n")
check("SF2 the dark library is never deletable: the guard every Starfront write goes through refuses a deletion "
      "of any path under a darklibrary folder (the telescope's or this computer's copy), refuses to move a dark "
      "out of its dark library or set it aside elsewhere, and refuses ANY write on the telescope's share or the "
      "roof share (a file, a folder, a move, also by a path that climbs there); a normal local path is allowed",
      lambda: all(_gw[k].startswith("refused") for k in ("deleteShareDark", "deleteLocalDark", "deleteDarkFolder", "writeShare",
                                                         "writeShareRoot", "writeRoofShare", "climb", "moveDarkOut",
                                                         "setAsideDarkOut", "copyOntoShare", "mkdirOnShare", "moveFromShare"))
      and _gw["writeLocal"] == "allowed" and _gw["darkStillThere"] is True and sfp_share_tree(SFP) == _sfp_tree1,
      json.dumps(_gw))
with open(SCRIPT, encoding="utf-8") as _f:
    _eng2 = _f.read()
_sf2src = _eng2[_eng2.index("# STARFRONT SOURCE (1.10.0"):_eng2.index("def run_projects(")]
def _sf2_owner(pos):
    """The function a position in the Starfront section sits in."""
    found = re.findall(r"^def (\w+)", _sf2src[:pos], re.M)
    return found[-1] if found else ""
_sf2_calls = {pat: sorted({_sf2_owner(mm.start()) for mm in re.finditer(pat, _sf2src)})
              for pat in (r"os\.rename\(", r"os\.replace\(", r"os\.makedirs\(", r"os\.mkdir\(", r"copy_file_verified\(",
                          r"\bopen\(.*[\"'](?:[wax]|r\+)b?\+?[\"']", r"_atomic_write_json\(", r"_write_json_file\(")}
_sf2_json = re.findall(r"_write_json_file\(([^,]+),", _sf2src)
check("SF2 the Starfront section's source holds no delete and no write aimed at a share: no os.remove, os.unlink, "
      "os.rmdir, shutil.rmtree, shutil.move, shutil.copy, os.truncate or os.utime anywhere in it; os.rename only "
      "in _sf_local_move (through rename_new, never over a file), os.makedirs only in _sf_local_makedirs (and for the state folder of the roof log and "
      "of the pull's statistics log, 1.10.4), the verified copy only in _sf_local_copy, each behind sf_guard_write; "
      "files opened for writing only those two logs (state folder) and the test-only damage hook; JSON written "
      "only to the state folder and the receipt",
      lambda: not any(tok in _sf2src for tok in ("os.remove(", "os.unlink(", "os.rmdir(", "os.removedirs(", "shutil.rmtree(",
                                                 "shutil.move(", "shutil.copy", "os.truncate(", "os.utime(", ".unlink(",
                                                 "send2trash", "os.walk(", "os.listdir("))
      and _sf2_calls[r"os\.rename\("] == []          # 1.19.3: the move asks rename_new, which never replaces a file
      and "rename_new(src, dst)" in _sf2src[_sf2src.index("def _sf_local_move"):_sf2src.index("def sf_is_own_copy")] and _sf2_calls[r"os\.replace\("] == [] and _sf2_calls[r"os\.mkdir\("] == []
      and _sf2_calls[r"os\.makedirs\("] == ["_sf_local_makedirs", "read_roof", "sf_stats_say"]
      and _sf2_calls[r"copy_file_verified\("] == ["_sf_local_copy"]
      and _sf2_calls[r"\bopen\(.*[\"'](?:[wax]|r\+)b?\+?[\"']"] == ["_sf_test_damage", "read_roof", "sf_stats_say"]
      and "sf_state_path(SF_PULLS_LOG)" in _sf2src[_sf2src.index("def sf_stats_say"):_sf2src.index("def sf_pulls_log")]
      and _sf2_calls[r"_atomic_write_json\("] == ["sf_write_receipt"]
      and set(a.strip() for a in _sf2_json) <= {"sf_state_path(SF_STATUS_FILE)", "path", "inv_path", "hdr_path", "sf_state_path(SF_LAST_SCAN_FILE)",
                                                "sf_state_path(SF_LIVE_FILE)", "sf_state_path(SF_HOME_INDEX)"}     # 1.11.0: the page's files
      and "sf_guard_write(" in _sf2src[_sf2src.index("def _sf_local_move"):_sf2src.index("def sf_set_aside")]
      and "sf_guard_write(path)" in _sf2src[_sf2src.index("def _sf_local_makedirs"):_sf2src.index("def _sf_local_copy")]
      and "sf_guard_write(dst)" in _sf2src[_sf2src.index("def _sf_local_copy"):_sf2src.index("def _sf_local_move")]
      and "TEST_ROOT" in _sf2src[_sf2src.index("def _sf_test_damage"):_sf2src.index("def sf_parse_when")],
      json.dumps(_sf2_calls) + str(_sf2_json))
shutil.rmtree(SFP.root, ignore_errors=True)

# ── a dropped link, a stall, a bad local copy, a source that reads differently ──
SFR = sfp_env("SFR")
SFR.env.update({"STARFRONT_WORKERS": "4", "ASTRO_TEST_UNBUFFERED": "1"})
for proj in ("M 31", "M 33", "NGC 7000", "IC 1396", "M 81", "M 82", "M 101"):
    for i in range(4):
        sfp_sub(SFR, proj, f"20261105-21{i:02d}00")
sfp_roof(SFR)
SFR.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_SFR_FAST = {"STARFRONT_STALL_SECONDS": "3600", "ASTRO_TEST_SF_TIME_SCALE": "0.002"}     # waits of 0.01, 0.03 and 0.09 s
_SFR_STALL = {"STARFRONT_STALL_SECONDS": "10", "ASTRO_TEST_SF_TIME_SCALE": "0.05"}       # a stall after 0.5 s
_SFR_SPY = ("extra['tunnel'] = 0\n_et = m.ensure_tunnel\n"
            "def et(*a, **k):\n    extra['tunnel'] += 1; return _et(*a, **k)\nm.ensure_tunnel = et\n")
_dr1 = sfp_pull(SFR, "M 31", before=_SFR_SPY, env={**SFR.env, **_SFR_FAST, "ASTRO_TEST_SF_DROP": "210100:2"})
check("SF2 a dropped link (Windows error 64 while copying one file, twice) brings ensure_tunnel and another try "
      "of that file each time; the third try works and the pull finishes with all 4 files home",
      lambda: _dr1["ok"] is True and _dr1["copied"] == 4 and _dr1["drops"] == 2 and _dr1["stopped"] is None
      and _dr1["extra"]["tunnel"] >= 2 and _dr1["home"]["allHome"] is True,
      json.dumps(_dr1)[:900])
_dr2 = SFR.run("--starfront-pull", "M 33", extra_env={**SFP_DAY_ENV, **_SFR_FAST, "ASTRO_TEST_SF_DROP": "210100"})
_dr2rows = [r for r in SFR.ledger()["files"].values() if r.get("target") == "M 33"]
_dr2st = sfp_status(SFR)["projects"]["M 33"]
check("SF2 a file whose copy drops four times (the first try and the retries after 5, 15 and 45 seconds) stops "
      "the pull cleanly: exit 1 with one plain sentence (how many files are home, and that running it again "
      "carries on), the other 3 files home with saved ledger rows, no stray .partial, the project not left "
      "marked as being pulled",
      lambda: _dr2.returncode == 1
      and "M 33: the pull stopped part way. 3 of 4 files are home and recorded. Run it again to carry on from there." in _dr2.stderr
      and all(f"Trying it again in {n} s" in _dr2.stdout for n in (5, 15, 45)) and "try 4 of 4" in _dr2.stdout
      and len(_dr2rows) == 3 and all(r["verifiedAtImport"] for r in _dr2rows)
      and not any(f.endswith(".partial") for f in sfp_files(SFR.sfdest))
      and len([f for f in sfp_files(SFR.sfdest) if f.startswith("M 33 - ")]) == 3
      and _dr2st["status"] == "collecting" and "pullPid" not in _dr2st and _dr2st["pulled"]["files"] == 3
      and not os.path.exists(os.path.join(SFR.state, "import.lock")),
      _dr2.stdout[-900:] + _dr2.stderr)
_dr3 = SFR.run("--starfront-pull", "M 33", extra_env=SFP_DAY_ENV)
check("SF2 ...and the next run resumes from the ledger: 1 file to bring home, 3 already home, exit 0, the project "
      "pulled and verified",
      lambda: _dr3.returncode == 0 and "1 file to bring home" in _dr3.stdout and "3 already home and checked" in _dr3.stdout
      and len([r for r in SFR.ledger()["files"].values() if r.get("target") == "M 33"]) == 4
      and sfp_status(SFR)["projects"]["M 33"]["status"] == "pulled-awaiting-clear" and "M 33 pulled and verified" in _dr3.stdout,
      _dr3.stdout + _dr3.stderr)
_st1 = sfp_pull(SFR, "NGC 7000", before=_SFR_SPY, env={**SFR.env, **_SFR_STALL, "ASTRO_TEST_SF_STALL": "210200:1"})
check("SF2 a stall counts as a drop: a copy that moves no bytes for STARFRONT_STALL_SECONDS is given up (it is "
      "told to stop, and clears its own .partial), ensure_tunnel is asked, the file is tried again and comes "
      "home; no stray .partial",
      lambda: _st1["ok"] is True and _st1["copied"] == 4 and _st1["drops"] == 1 and _st1["extra"]["tunnel"] >= 2
      and not any(f.endswith(".partial") for f in sfp_files(SFR.sfdest)),
      json.dumps(_st1)[:900])
_st2 = SFR.run("--starfront-pull", "IC 1396", extra_env={**SFP_DAY_ENV, **_SFR_STALL, "ASTRO_TEST_SF_STALL": "210200"})
_st2files = sfp_files(SFR.sfdest)
_st3 = SFR.run("--starfront-pull", "IC 1396", extra_env=SFP_DAY_ENV)
check("SF2 a file that stalls on every try stops the pull the same way (exit 1, 3 of 4 files home and recorded, "
      "'no bytes for 10 s' said, no stray .partial), and the next run resumes with that one file",
      lambda: _st2.returncode == 1 and "3 of 4 files are home and recorded" in _st2.stderr and "no bytes for 10 s" in _st2.stdout
      and not any(f.endswith(".partial") for f in _st2files)
      and len([f for f in _st2files if f.startswith("IC 1396")]) == 3
      and _st3.returncode == 0 and "1 file to bring home" in _st3.stdout
      and len([r for r in SFR.ledger()["files"].values() if r.get("target") == "IC 1396" and r["verifiedAtImport"]]) == 4,
      _st2.stdout[-700:] + _st2.stderr + _st3.stdout[-300:])
_sfr_tree = sfp_share_tree(SFR)
_lm = sfp_pull(SFR, "M 81", env={**SFR.env, "ASTRO_TEST_SF_CORRUPT_LOCAL": "210300"})
_lm_files = sfp_files(SFR.sfdest)
_lm_rows = [k for k, r in SFR.ledger()["files"].items() if r.get("target") == "M 81"]
check("SF2 a local copy that does not read back the same a second time (one byte changed after the engine's own "
      "check) is set aside, not recorded as verified, and reported: it is moved into _Quarantine/"
      "starfront-mismatch/ under its own path (never deleted), it has no ledger row, the other 3 files are home, "
      "the pull ends not ok, the project is not marked pulled, and nothing on the telescope was touched",
      lambda: _lm["ok"] is False and _lm["copied"] == 3 and len(_lm["problems"]) == 1 and "210300" in _lm["problems"][0][0]
      and "did not read back the same" in _lm["problems"][0][1]
      and len([f for f in _lm_files if f.startswith("_Quarantine/starfront-mismatch/M 81") and "210300" in f]) == 1
      and not any("210300" in f for f in _lm_files if f.startswith("M 81"))
      and len(_lm_rows) == 3 and not any("210300" in k for k in _lm_rows)
      and sfp_status(SFR)["projects"]["M 81"]["status"] == "collecting" and sfp_share_tree(SFR) == _sfr_tree,
      json.dumps(_lm)[:900] + str([f for f in _lm_files if "M 81" in f]))
_lm2 = sfp_pull(SFR, "M 81")
check("SF2 ...and a later pull fetches that file afresh: 1 copied, all 4 home, the copy set aside earlier still "
      "where it was put",
      lambda: _lm2["ok"] is True and _lm2["copied"] == 1 and _lm2["home"]["allHome"] is True
      and len([f for f in sfp_files(SFR.sfdest) if f.startswith("_Quarantine/starfront-mismatch/M 81")]) == 1,
      json.dumps(_lm2)[:600])
# the second read of the source disagrees during the pull itself (the read is made to lie for one file)
_n_push_r = len(teh.os_calls(SFR.root, "push"))
_sp = sfp_pull(SFR, "M 101", before=(
    "_h = m.hash_file_unbuffered\n"
    "def h(path, *a, **k):\n"
    "    sha, size, read = _h(path, *a, **k)\n"
    "    return ('0' * 64 if m.sf_inside(path, m.STARFRONT_SHARE) and '210100' in path else sha), size, read\n"
    "m.hash_file_unbuffered = h\n"))
_sp_row = next(r for k, r in SFR.ledger()["files"].items() if "M 101" in k and "210100" in k)
check("SF2 a source that reads differently in the pull's own second read makes the pull end not ok: that file is "
      "listed as a problem, its copy set aside, its row blocked for a clear and no longer verified; the project "
      "is not marked pulled and no 'pulled and verified' push goes out; the other 3 files are home and proven",
      lambda: _sp["ok"] is False and len(_sp["reread"]["mismatch"]) == 1 and "210100" in _sp["reread"]["mismatch"][0]
      and any("210100" in pr[0] and "not the file that was copied" in pr[1] for pr in _sp["problems"])
      and _sp["home"]["allHome"] is False and _sp["home"]["files"] == 3 and _sp["home"]["sourceRehashed"] == 3
      and _sp_row["clearBlocked"] == "source-mismatch" and _sp_row["verifiedAtImport"] is False
      and os.path.isfile(_sp_row["setAside"]) and sfp_status(SFR)["projects"]["M 101"]["status"] == "collecting"
      and not any("pulled and verified" in c["text"] or "source check still to do" in c["text"]
                  for c in teh.os_calls(SFR.root, "push")[_n_push_r:]),
      json.dumps(_sp)[:900])
# a dark whose copy does not read back the same: set aside INSIDE the dark library folder, never out of it
with open(os.path.join(SFR.share, "darklibrary", "newdark_10s.fit"), "wb") as f:
    f.write(b"k" * 1500)
SFR.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_dm = sfp_pull(SFR, "M 81", env={**SFR.env, "ASTRO_TEST_SF_CORRUPT_LOCAL": "newdark"})
_dm_files = sfp_files(os.path.join(SFR.sfdest, "darklibrary"))
check("SF2 a dark that does not read back the same is reported and set aside inside the dark library's own "
      "folder (darklibrary/_Quarantine/starfront-mismatch/), not left at the top as if it were good and never "
      "taken out of the dark library; the telescope's dark is untouched",
      lambda: _dm["ok"] is False and len(_dm["dark"]["problems"]) == 1 and "newdark_10s.fit" in _dm["dark"]["problems"][0][0]
      and "_Quarantine/starfront-mismatch/newdark_10s.fit" in _dm_files and "newdark_10s.fit" not in _dm_files
      and open(os.path.join(SFR.share, "darklibrary", "newdark_10s.fit"), "rb").read() == b"k" * 1500,
      json.dumps(_dm.get("dark")) + str(_dm_files))
_sfr_tree = sfp_share_tree(SFR)
# the source: pulled without proof, then one file on the telescope no longer reads as it was copied
_sm0 = sfp_pull(SFR, "M 82", env={**SFR.env, "ASTRO_TEST_UNBUFFERED": "0"})
_sm_src = os.path.join(SFR.mw, "M 82_sub", "Light_M 82_30.0s_IRCUT_20261105-210200.fit")
_sm_stat = os.stat(_sm_src)
_sm_old = sfp_sha(_sm_src)
with open(_sm_src, "r+b") as f:                                   # the test stands in for a bad read: same size, other bytes
    f.seek(100); f.write(b"X")
os.utime(_sm_src, ns=(_sm_stat.st_atime_ns, _sm_stat.st_mtime_ns))
os.utime(os.path.dirname(_sm_src), ns=(_sfr_tree[os.path.join("MyWorks", "M 82_sub") + "/"],) * 2)
_sm_tree = sfp_share_tree(SFR)
_sm1 = SFR.run("--starfront-pull", "M 82", "--rehash-only", extra_env=SFP_DAY_ENV)
_sm_row = next(r for k, r in SFR.ledger()["files"].items() if "M 82" in k and "210200" in k)
_sm_others = [r for k, r in SFR.ledger()["files"].items() if r.get("target") == "M 82" and "210200" not in k]
check("SF2 a source file that reads differently from its copy blocks: the local copy is set aside (moved, not "
      "deleted), the row is marked so a clear can never take that file (clearBlocked 'source-mismatch', no longer "
      "verified, the two hashes kept), the other 3 rows are proven, the command says so and exits 1, the project "
      "is no longer 'pulled-awaiting-clear', and the telescope's file is exactly as it was",
      lambda: _sm0["ok"] is True and _sm1.returncode == 1 and "is not the file that was copied" in _sm1.stdout
      and _sm_row["clearBlocked"] == "source-mismatch" and _sm_row["verifiedAtImport"] is False
      and _sm_row["sourceRehashed"] is False and _sm_row["sourceMismatches"][0]["sourceSha256"] == sfp_sha(_sm_src)
      and _sm_row["sourceMismatches"][0]["copySha256"] == _sm_old == _sm_row["sha256"]
      and os.path.isfile(_sm_row["setAside"]) and "_Quarantine" in _sm_row["setAside"] and sfp_sha(_sm_row["setAside"]) == _sm_old
      and not os.path.exists(os.path.join(_sm_row["dest"], _sm_row["filename"]))
      and len(_sm_others) == 3 and all(r["sourceRehashed"] is True for r in _sm_others)
      and sfp_status(SFR)["projects"]["M 82"]["status"] == "collecting" and sfp_share_tree(SFR) == _sm_tree,
      _sm1.stdout + _sm1.stderr + json.dumps(_sm_row)[:700])
_sm2 = sfp_pull(SFR, "M 82")
_sm_row2 = next(r for k, r in SFR.ledger()["files"].items() if "M 82" in k and "210200" in k)
check("SF2 ...a later pull fetches that file afresh and proves the new copy, the earlier row is kept inside the "
      "new one ('earlier', with the first hash), and the mark that blocks a clear stays on the row for Phase 3 "
      "to judge",
      lambda: _sm2["copied"] == 1 and _sm_row2["verifiedAtImport"] is True and _sm_row2["sha256"] == sfp_sha(_sm_src)
      and _sm_row2["sourceRehashed"] is True and _sm_row2["clearBlocked"] == "source-mismatch"
      and _sm_row2["earlier"][0]["sha256"] == _sm_old and len(_sm_row2["sourceMismatches"]) == 1,
      json.dumps(_sm2)[:500] + json.dumps(_sm_row2)[:700])
# H8 (1.19.3): the set-aside moves only the importer's OWN copy, proven by the
# ledger row's size and hash. A file Brett put at that place is never moved,
# and the message does not say that it was.
_h8_src = os.path.join(SFR.mw, "M 82_sub", "Light_M 82_30.0s_IRCUT_20261105-210000.fit")
_h8_led = SFR.ledger()
_h8_key = next(k for k in _h8_led["files"] if "M 82" in k and "210000" in k)
for _k in ("sourceRehashed", "sourceSha256", "sourceRehashedAt"):
    _h8_led["files"][_h8_key].pop(_k, None)
with open(os.path.join(SFR.state, "ledger.json"), "w") as f:
    json.dump(_h8_led, f)
_h8_local = os.path.join(_h8_led["files"][_h8_key]["dest"], _h8_led["files"][_h8_key]["filename"])
with open(_h8_local, "wb") as f:
    f.write(b"Brett's own file, put here by hand " * 50)
_h8_stat = os.stat(_h8_src)
with open(_h8_src, "r+b") as f:
    f.seek(100); f.write(b"Y")
os.utime(_h8_src, ns=(_h8_stat.st_atime_ns, _h8_stat.st_mtime_ns))
_h8 = SFR.run("--starfront-pull", "M 82", "--rehash-only", extra_env=SFP_DAY_ENV)
_h8_row = SFR.ledger()["files"][_h8_key]
check("H8 a source mismatch where the file at the copy's place is NOT the importer's copy (other bytes): that "
      "file is left exactly where it is, nothing goes to _Quarantine for it, the row is still blocked for a "
      "clear, and the message says nothing was moved",
      lambda: open(_h8_local, "rb").read() == b"Brett's own file, put here by hand " * 50
      and _h8_row["clearBlocked"] == "source-mismatch" and _h8_row["sourceMismatches"][-1]["setAside"] is None
      and "Nothing was moved" in _h8.stdout and "210000.fit: read again" in _h8.stdout
      and "was moved (not deleted)" not in _h8.stdout.split("210000.fit: read again", 1)[1].split("\n", 1)[0],
      _h8.stdout[-900:] + json.dumps(_h8_row)[:500])
shutil.rmtree(SFR.root, ignore_errors=True)

# ── the ship: each camera to its own archive root, both ways ──
SFS = sfp_env("SFS")
SFS.env["ASTRO_TEST_UNBUFFERED"] = "1"
for i in range(3):
    sfp_sub(SFS, "M 31", f"20261105-21{i:02d}00")
sfp_roof(SFS)
os.makedirs(os.path.join(SFS.archive, "S50P"))
_ss_home_dir = os.path.join(SFS.sdest50p, "M 31 - Andromeda Galaxy", "M 31_sub Day 1")
_ss_home_name = "Light_M 31_30.0s_IRCUT_20261105-210000.fit"                        # the same name as a Starfront sub
sf_fits(os.path.join(_ss_home_dir, _ss_home_name), dateobs="2026-10-01T21:00:00")
probe(SFS.env, "st = m.State(); st.new_ledger()\n"
               f"p = os.path.join({_ss_home_dir!r}, {_ss_home_name!r})\n"
               f"st.add_file('MyWorks/M 31_sub/' + {_ss_home_name!r}, filename={_ss_home_name!r}, size=os.path.getsize(p), sha256=m.sha256_of(p),"
               " origin='import', device='seestar', target='M 31', displayName='M 31 - Andromeda Galaxy', sourceType='sub',"
               " camera='ZWO Seestar S50 Pro', scope='Seestar S50 Pro', night='2026-10-01', dayNumber=1, exposureSeconds=30.0,"
               f" importedAt='2026-10-02T080000', dest={_ss_home_dir!r}, verifiedAtImport=True)\nst.save_ledger()\nprint('{{}}')\n")
SFS.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_ss = sfp_pull(SFS, "M 31")
_ss_arch = sfp_files(SFS.archive)
_ss_rows = SFS.ledger()["files"]
_ss_con = probe(SFS.env, "c = m.load_contract()\nprint(json.dumps({'root': next(s['archive_root'] for s in c['scopes'] if s['id'] == 'S50P-STARFRONT'),"
                         " 'ship': m.SHIP_ROOTS[m.STARFRONT_CAMERA], 'const': m.STARFRONT_ARCHIVE_ROOT}))\n")
check("SF2 the ship knows the Starfront camera and files it into its own archive root, S50P-Starfront (the "
      "contract's archive_root for the scope): after the pull's ship the 3 Starfront subs are under "
      "S50P-Starfront and nowhere under S50P, and their rows say so",
      lambda: _ss["ok"] is True and _ss["shipped"] is True
      and _ss_con == {"root": "S50P-Starfront", "ship": "S50P-Starfront", "const": "S50P-Starfront"}
      and len([f for f in _ss_arch if f.startswith("S50P-Starfront/") and f.endswith(".fit")]) == 3
      and all(r["archiveLocation"].startswith("S50P-Starfront\\") for r in _ss_rows.values() if r["camera"] == SFP_CAM)
      and not any(f.startswith("S50P/") and "/M 31_sub Day" in f and sfp_sha(os.path.join(SFS.archive, f)) in
                  {r["sha256"] for r in _ss_rows.values() if r["camera"] == SFP_CAM} for f in _ss_arch),
      json.dumps(_ss)[:600] + str(_ss_arch))
check("SF2 ...and the other way: the home S50 Pro's frame of the same file name, shipped in the same run, is "
      "under S50P and not under S50P-Starfront (a Starfront frame can never land in the home root, nor a home "
      "frame in Starfront's)",
      lambda: len([f for f in _ss_arch if f.startswith("S50P/") and f.endswith(".fit")]) == 1
      and sfp_sha(os.path.join(SFS.archive, [f for f in _ss_arch if f.startswith("S50P/") and f.endswith(".fit")][0])) == sfp_sha(os.path.join(_ss_home_dir, _ss_home_name))
      and [r["archiveLocation"].split("\\")[0] for r in _ss_rows.values() if r["camera"] == "ZWO Seestar S50 Pro"] == ["S50P"]
      and sfp_sha(os.path.join(_ss_home_dir, _ss_home_name)) not in
      {sfp_sha(os.path.join(SFS.archive, f)) for f in _ss_arch if f.startswith("S50P-Starfront/") and f.endswith(".fit")}
      and sorted(k for k in _ss_rows if "210000" in k) == ["MyWorks/M 31_sub/" + _ss_home_name,
                                                           "MyWorks/M 31_sub/" + _ss_home_name + "|cam=" + SFP_CAM],
      str(_ss_arch))
shutil.rmtree(SFS.root, ignore_errors=True)

# ── A6. the daily scan: the watch decides, once a night ──
SFW = sfp_env("SFW")
for i in range(3):
    sfp_sub(SFW, "M 31", f"20261106-21{i:02d}00")
def sfw_scanned(e):
    p = os.path.join(e.state, "starfront-last-scan.json")
    return json.load(open(p, encoding="utf-8")).get("scannedAt") if os.path.exists(p) else None
sfp_roof(SFW, "open", None)
_w1 = sfp_watch(SFW, (2026, 11, 7, 3, 0))                          # 21:00 in Texas, the night of 6 Nov, roof open
check("SF2 daily scan: at night with the roof open the watch reads the roof and runs no scan",
      lambda: _w1["ok"] is True and _w1["daytime"] is False and _w1["roof"]["state"] == "open" and "dailyScan" not in _w1
      and sfw_scanned(SFW) is None, json.dumps(_w1)[:400])
sfp_roof(SFW, "closed", None)
_w2 = sfp_watch(SFW, (2026, 11, 7, 3, 20))                         # closed once: not yet confirmed
_w2s = sfw_scanned(SFW)
_w3 = SFW.run("--starfront-watch", extra_env={"ASTRO_TEST_SF_NOW": "2026-11-07T03:40:00+00:00"})    # closed twice
_w3st = sfp_status(SFW)
check("SF2 daily scan: one closed reading after the roof was open is not enough; the second in a row is "
      "'confirmed' and the watch runs the night's scan then, saying so ('Daily scan for the night of Fri 6 Nov: "
      "the roof has been closed on two readings in a row.' ... 'Daily scan done for the night of Fri 6 Nov.'), "
      "and remembers the night in starfront-status.json (dailyScanNight)",
      lambda: "dailyScan" not in _w2 and _w2s is None and _w3.returncode == 0
      and re.search(r"▸ Daily scan for the night of Fri 6 Nov( 2026)?: the roof has been closed on two readings in a row\.", _w3.stdout)
      and re.search(r"✓ Daily scan done for the night of Fri 6 Nov( 2026)?\.", _w3.stdout) and "M 31:" in _w3.stdout
      and _w3st["dailyScanNight"] == "2026-11-06" and sfw_scanned(SFW) == "2026-11-07T03:40:00+00:00",
      json.dumps(_w2)[:300] + _w3.stdout + _w3.stderr)
_w_calls = len(teh.os_calls(SFW.root))
_w_roof_rows = sum(1 for _ in open(os.path.join(SFW.state, "starfront-roof.jsonl")))
_w4 = sfp_watch(SFW, (2026, 11, 7, 4, 0))                          # later the same night
_w5 = sfp_watch(SFW, (2026, 11, 7, 18, 0))                         # the next day, 12:00 in Texas
_w5b = sfp_watch(SFW, (2026, 11, 7, 23, 0))                        # 17:00 in Texas, still daytime
check("SF2 daily scan: not a second scan later the same night or the same day; in daytime, with the night's scan "
      "done, the watch exits at once as before (no tunnel probe, no roof reading, nothing recorded)",
      lambda: "dailyScan" not in _w4 and _w5 == {"ok": True, "daytime": True} and _w5b == {"ok": True, "daytime": True}
      and sfw_scanned(SFW) == "2026-11-07T03:40:00+00:00" and len(teh.os_calls(SFW.root)) == _w_calls
      and sum(1 for _ in open(os.path.join(SFW.state, "starfront-roof.jsonl"))) == _w_roof_rows + 1,
      json.dumps([_w4, _w5, _w5b])[:500])
os.remove(os.path.join(SFW.roof, "roof", "B15.json"))             # the next night the roof file can't be read at all
_w6 = sfp_watch(SFW, (2026, 11, 8, 3, 0))
_w7 = SFW.run("--starfront-watch", extra_env={"ASTRO_TEST_SF_NOW": "2026-11-08T14:00:00+00:00"})    # 08:00 in Texas: the sun is up
_w8 = sfp_watch(SFW, (2026, 11, 8, 15, 0))
check("SF2 daily scan: when the roof was never seen open (or its file is unreadable) the night's scan runs at "
      "sunrise instead, once ('Daily scan for the night of Sat 7 Nov: the sun is up at the site.'), bringing the "
      "tunnel up through ensure_tunnel, and the next daytime run exits at once again",
      lambda: "dailyScan" not in _w6 and _w6["roof"]["state"] == "unknown" and _w7.returncode == 0
      and re.search(r"▸ Daily scan for the night of Sat 7 Nov( 2026)?: the sun is up at the site\.", _w7.stdout)
      and sfp_status(SFW)["dailyScanNight"] == "2026-11-07" and sfw_scanned(SFW) == "2026-11-08T14:00:00+00:00"
      and _w8 == {"ok": True, "daytime": True},
      json.dumps(_w6)[:300] + _w7.stdout + _w7.stderr)
_w9 = sfp_watch(SFW, (2026, 11, 9, 14, 0), env={**SFW.env, "ASTRO_TEST_SF_FAIL_LIST": "MyWorks"})   # the scan fails
_w9st = sfp_status(SFW)
_w10 = SFW.run("--starfront-watch", extra_env={"ASTRO_TEST_SF_NOW": "2026-11-09T14:20:00+00:00"})   # 20 minutes later
_w10s = sfw_scanned(SFW)
_w11 = sfp_watch(SFW, (2026, 11, 9, 15, 1))                        # over an hour after the failed try
check("SF2 daily scan: a scan that fails is NOT marked done (the watch run exits not ok); the next watch run "
      "20 minutes later does not try again ('still owed ... one try an hour'); a run over an hour after the "
      "failed try does, and that one marks the night done",
      lambda: _w9["ok"] is False and _w9["dailyScan"]["ran"] is True and _w9["dailyScan"]["ok"] is False
      and _w9st["dailyScanNight"] == "2026-11-07" and _w9st["dailyScanTryNight"] == "2026-11-08"
      and _w10.returncode == 0 and "is still owed. The last try was 20 min ago" in _w10.stdout and "one try an hour" in _w10.stdout
      and _w10s == "2026-11-08T14:00:00+00:00"
      and _w11["dailyScan"] == {"ran": True, "ok": True, "night": "2026-11-08"}
      and sfp_status(SFW)["dailyScanNight"] == "2026-11-08" and sfw_scanned(SFW) == "2026-11-09T15:01:00+00:00",
      json.dumps([_w9, _w11])[:600] + _w10.stdout)
_w12 = sfp_watch(SFW, (2026, 11, 10, 14, 0), env={**SFW.env, "ASTRO_TEST_SF_FAIL_LIST": "MyWorks"})  # the 9 Nov night's scan fails
_w13 = sfp_watch(SFW, (2026, 11, 11, 1, 0))                        # 19:00 in Texas on 10 Nov: the next evening has begun
_w13s = sfw_scanned(SFW)
_w14 = sfp_watch(SFW, (2026, 11, 11, 14, 0))                       # the next morning: the scan is for the night of 10 Nov
check("SF2 daily scan: a night whose scan kept failing is given up once the next evening begins at the site (no "
      "try for it after sunset); the next morning's scan is for the new night",
      lambda: _w12["dailyScan"]["ok"] is False and _w13["daytime"] is False and "dailyScan" not in _w13
      and _w13s == "2026-11-09T15:01:00+00:00" and _w14["dailyScan"] == {"ran": True, "ok": True, "night": "2026-11-10"}
      and sfp_status(SFW)["dailyScanNight"] == "2026-11-10",
      json.dumps([_w12, _w13, _w14])[:700])
# nothing while a pull is running
with open(os.path.join(SFW.state, "import.lock"), "w") as f:
    json.dump({"pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H%M%S"), "what": "starfront-pull", "host": "test"}, f)
_w15 = SFW.run("--starfront-watch", extra_env={"ASTRO_TEST_SF_NOW": "2026-11-12T14:00:00+00:00"})
os.remove(os.path.join(SFW.state, "import.lock"))
_w_st = sfp_status(SFW)
_w_st["projects"]["M 31"].update({"status": "pulling", "pullPid": os.getpid()})
with open(os.path.join(SFW.state, "starfront-status.json"), "w") as f:
    json.dump(_w_st, f)
_w16 = sfp_watch(SFW, (2026, 11, 12, 14, 20))
_w_dead = subprocess.Popen([sys.executable, "-c", "pass"])
_w_dead.wait()
_w_st = sfp_status(SFW)
_w_st["projects"]["M 31"].update({"status": "pulling", "pullPid": _w_dead.pid})
with open(os.path.join(SFW.state, "starfront-status.json"), "w") as f:
    json.dump(_w_st, f)
_w16s = sfw_scanned(SFW)
_w17 = sfp_watch(SFW, (2026, 11, 12, 14, 40))
check("SF2 daily scan: the watch starts no scan while a pull is running, whether it sees the import lock held by "
      "a pull or a project marked 'pulling' by a live process ('A pull from the telescope is running, so the "
      "daily scan waits for the next watch run.'); a mark left by a pull that died does not hold it up",
      lambda: _w15.returncode == 0 and "A pull from the telescope is running, so the daily scan waits for the next watch run." in _w15.stdout
      and _w16["dailyScan"] == {"ran": False, "waiting": "pull", "night": "2026-11-11"} and _w16s == "2026-11-11T14:00:00+00:00"
      and _w17["dailyScan"] == {"ran": True, "ok": True, "night": "2026-11-11"} and sfp_status(SFW)["dailyScanNight"] == "2026-11-11",
      _w15.stdout + json.dumps([_w16, _w17])[:500])
_w18 = SFW.run("--starfront-scan", extra_env={"ASTRO_TEST_SF_NOW": "2026-11-13T14:00:00+00:00"})     # by hand, after sunrise
_w18n = sfp_status(SFW)["dailyScanNight"]
_w19 = sfp_watch(SFW, (2026, 11, 13, 14, 20))
_w20 = SFW.run("--starfront-scan", extra_env={"ASTRO_TEST_SF_NOW": "2026-11-14T03:00:00+00:00"})     # by hand, at night, roof not confirmed closed
_w20n = sfp_status(SFW)["dailyScanNight"]
_w21 = sfp_watch(SFW, (2026, 11, 14, 14, 0))
check("SF2 daily scan: a scan run by hand always works; one that worked after sunrise counts as that night's "
      "scan (the watch then exits at once), one run at night before the roof's close was confirmed does not (the "
      "watch still runs the night's scan at sunrise)",
      lambda: _w18.returncode == 0 and _w18n == "2026-11-12" and _w19 == {"ok": True, "daytime": True}
      and _w20.returncode == 0 and _w20n == "2026-11-12"
      and _w21.get("dailyScan") == {"ran": True, "ok": True, "night": "2026-11-13"},
      json.dumps([_w18n, _w19, _w20n, _w21])[:500] + _w20.stdout[-200:])
shutil.rmtree(SFW.root, ignore_errors=True)


# ═══════════════ CHAIN AA: --adopt-archive (1.7.3) ═══════════════════════════
# Frames this computer imported and verified that reached the archive without
# a ship (moved there by hand in the summer): the ledger catches up with proof
# from the PC's inventory hashes, or a read-back over the share; nothing on the
# archive is created, renamed or removed; a dry run writes nothing anywhere.
import hashlib as _adh
AD = teh.Env("AD", asiair=False, seestar=True)
AD.env.update(D7_MAC)
ad_arch = AD.archive
os.makedirs(os.path.join(ad_arch, "S30P", "Dumbbell by hand"), exist_ok=True)
for st in ("20260801-224402", "20260801-225402", "20260802-224402", "20260802-225402", "20260803-224402"):
    AD.add_seestar_sub("M 27", st)
AD.run("--no-ship")
_adl = AD.ledger()["files"]
_ad_rows = sorted((k, e) for k, e in _adl.items() if e.get("sourceType") == "sub")
check("AA five subs imported and verified, none located on the archive yet",
      len(_ad_rows) == 5 and all(e.get("verifiedAtImport") and not e.get("archiveLocation") for _k, e in _ad_rows),
      json.dumps(_ad_rows)[:400])
def _ad_sha(p):
    h = _adh.sha256()
    with open(p, "rb") as f:
        h.update(f.read())
    return h.hexdigest()
# A: moved by hand, the PC hashed it; B: moved by hand, not hashed yet; C: moved by hand but the
# archive's copy differs (a re-save); D: still here AND a copy on the archive, hashed; E: gone, nowhere
_ad = {}
for tag, (k, e) in zip("ABCDE", _ad_rows):
    src = os.path.join(e["dest"], e["filename"])
    dst = os.path.join(ad_arch, "S30P", "Dumbbell by hand", e["filename"])
    if tag in "ABC":
        os.replace(src, dst)
    elif tag == "D":
        shutil.copy(src, dst)
    else:
        os.remove(src)
    if tag == "C":                        # the same size, different bytes (a re-save)
        with open(dst, "r+b") as f:
            f.seek(-1, 2); last = f.read(1); f.seek(-1, 2); f.write(b"\x01" if last != b"\x01" else b"\x02")
    _ad[tag] = (k, e, dst)
_ad_pc = os.path.join(ad_arch, "_verify", "pc"); os.makedirs(_ad_pc, exist_ok=True)
with open(os.path.join(_ad_pc, "inventory-E-20261018T030000Z.jsonl"), "w", encoding="utf-8") as f:
    for tag in "ABCD":
        k, e, dst = _ad[tag]
        row = {"schema": "inventory-row/1", "relpath": "S30P/Dumbbell by hand/" + e["filename"], "camera": "S30P",
               "target": "Dumbbell by hand", "size": os.path.getsize(dst), "mtimeNs": 1, "kind": "light",
               "retired": False, "sha256": None, "hashedAt": None}
        if tag in "AD":
            row["sha256"], row["hashedAt"], row["hashedBy"] = _ad_sha(dst), "2026-10-18T03:10:00+00:00", "pc"
        if tag == "C":
            row["sha256"], row["hashedAt"] = _ad_sha(dst), "2026-10-18T03:10:00+00:00"     # the archive's bytes, not the ledger's
        f.write(json.dumps(row) + "\n")
with open(os.path.join(_ad_pc, "inventory-E.status.json"), "w") as f:
    json.dump({"schema": "inventory-status/1", "generation": "20261018T030000Z"}, f)
ADN = teh.no_delete_env(AD.root, ad_arch)
_ad_before_tree = d7_tree(ad_arch)
_ad_before = json.dumps(AD.ledger(), sort_keys=True)
r = AD.run("--adopt-archive", extra_env=ADN)
_ad_mlog = os.path.join(ad_arch, "_verify", "mac", "shipped.jsonl")
check("AA a dry run reads the inventory and says what it would prove (2 by the PC's hash, 1 not hashed "
      "yet, 1 whose bytes differ, 1 not on the archive) and writes nothing: not the ledger, not the "
      "ship log, nothing on the archive",
      r.returncode == 0 and "Proven on the archive: 2" in r.stdout and "by the PC's hash: 2" in r.stdout
      and "not yet hashed by the PC: 1" in r.stdout and "--hash-here" in r.stdout
      and "Bytes differ: 1" in r.stdout and "Not on the archive at all: 1" in r.stdout
      and "Dry run: nothing written" in r.stdout
      and json.dumps(AD.ledger(), sort_keys=True) == _ad_before and not os.path.exists(_ad_mlog)
      and d7_tree(ad_arch) == _ad_before_tree,
      r.stdout[-900:] + r.stderr[-300:])
r = AD.run("--adopt-archive", "--apply", extra_env=ADN)
_adl2 = AD.ledger()["files"]
_ad_after_tree = d7_tree(ad_arch)
_new = sorted(set(_ad_after_tree) - set(_ad_before_tree))
_gone = sorted(set(_ad_before_tree) - set(_ad_after_tree))
_changed = sorted(k for k in _ad_before_tree if k in _ad_after_tree and _ad_before_tree[k] != _ad_after_tree[k])
_shipped = d7_rows(_ad_mlog, "shipped")
check("AA --apply records the two proven frames as a ship records an adopted copy: archiveLocation with "
      "the archive's separators, archiveShippedAt, archiveVerifiedAt from the PC's hash time, adoptedFromArchive; "
      "a 'shipped' row (adopted, by the PC's hash) in this computer's own log; the other three untouched",
      r.returncode == 0 and "Recorded 2 frame(s)" in r.stdout
      and all(_adl2[_ad[t][0]].get("archiveLocation") == "S30P\\Dumbbell by hand\\" + _ad[t][1]["filename"]
              and _adl2[_ad[t][0]].get("archiveShippedAt") and _adl2[_ad[t][0]].get("archiveVerifiedAt") == "2026-10-18T03:10:00+00:00"
              and _adl2[_ad[t][0]].get("archiveVerifiedBy") == "pc-inventory"
              and _adl2[_ad[t][0]].get("adoptedFromArchive", {}).get("by") == "pc-inventory-hash" for t in "AD")
      and all(not _adl2[_ad[t][0]].get("archiveLocation") and not _adl2[_ad[t][0]].get("archiveVerifiedAt") for t in "BCE")
      and len(_shipped) == 2 and all(x.get("adopted") is True and x.get("adoptedBy") == "pc-inventory-hash"
                                     and x.get("sha256") == _adl2[_ad["A"][0]]["sha256"] or x.get("sha256") == _adl2[_ad["D"][0]]["sha256"]
                                     for x in _shipped),
      json.dumps([{t: {k: _adl2[_ad[t][0]].get(k) for k in ("archiveLocation", "archiveShippedAt", "archiveVerifiedAt", "adoptedFromArchive")} for t in "ABCDE"}, _shipped])[:900]
      + r.stdout[-400:])
check("AA nothing on the archive is created, renamed or removed apart from this computer's own log and "
      "record in _verify/mac (the share's rights refused nothing)",
      not _gone and all(p.startswith("_verify/mac/") for p in _new + _changed) and d7_bad(AD.root) == [],
      f"new={_new} changed={_changed} gone={_gone} denied={teh.denied(AD.root)}"[:600])
r = AD.run("--adopt-archive", "--apply", "--hash-here", extra_env=ADN)
_adl3 = AD.ledger()["files"]
_shipped3 = d7_rows(_ad_mlog, "shipped")
check("AA --hash-here reads the un-hashed copy back over the share and adopts it on this computer's own "
      "read-back (located and shipped, verification left to the PC's sweep); the differing copy is never "
      "adopted; the missing one stays missing",
      r.returncode == 0 and "read back here: 1" in r.stdout and "Bytes differ: 1" in r.stdout
      and _adl3[_ad["B"][0]].get("archiveLocation") and not _adl3[_ad["B"][0]].get("archiveVerifiedAt")
      and _adl3[_ad["B"][0]].get("adoptedFromArchive", {}).get("by") == "mac-readback"
      and not _adl3[_ad["C"][0]].get("archiveLocation") and not _adl3[_ad["E"][0]].get("archiveLocation")
      and len(_shipped3) == 3 and d7_bad(AD.root) == [],
      r.stdout[-700:] + json.dumps({t: _adl3[_ad[t][0]].get("archiveLocation") for t in "BCE"}))
r = AD.run("--ship", "--dry-run", extra_env=ADN)
check("AA after adoption the ship has nothing to send: the frame still on this computer whose copy was "
      "adopted is not shipped again (no second copy on the archive)",
      r.returncode == 0 and "Ship: 0 file(s)" in r.stdout and _adl3[_ad["D"][0]].get("archiveLocation"),
      r.stdout[-600:])
r = AD.run("--adopt-archive", extra_env=ADN)
check("AA a second dry run finds nothing more to prove for the adopted ones (idempotent)",
      r.returncode == 0 and "Proven on the archive: 0" in r.stdout and "Bytes differ: 1" in r.stdout
      and "Not on the archive at all: 1" in r.stdout, r.stdout[-400:])
shutil.rmtree(AD.root, ignore_errors=True)

# ═══════════════ CHAIN OT: two importing computers, one truth (1.7.1) ════════
# The PC imports too (Brett, 16 Oct 2026). Each computer keeps its own ledger;
# the archive carries each one's record; a scan reads the OTHER computer's
# record so a frame it verified is not offered again, named for what it is,
# and never a proof for a clear or a discard here.
import hashlib as _hl
from datetime import datetime as _otdt, timezone as _ottz, timedelta as _ottd

def _ot_sha(p):
    h = _hl.sha256()
    with open(p, "rb") as f:
        h.update(f.read())
    return h.hexdigest()

OT = teh.Env("OT", asiair=True, seestar=True)          # the PC: ASTRO_SHIP_FOLDER=pc
OT.env.update({"ASTRO_SHIP_FOLDER": "pc", "ASTRO_SHIP_LOG": "shipped-pc.jsonl", "ASTRO_MACHINE_ID": "pc"})
for _r in ("ZWO Askar Scopes", "S30P"):
    os.makedirs(os.path.join(OT.archive, _r), exist_ok=True)
_ot_macdir = os.path.join(OT.archive, "_verify", "mac"); os.makedirs(_ot_macdir, exist_ok=True)
# the camera: M 81 (three lights: one the Mac verified AND the PC checked on the
# archive, one the Mac verified but hasn't shipped, one new), NGC 7000 (the
# Mac only has a BASELINE row: never copied, so new), M 101 (new; on the Mac's
# never-import list), MYSTERY 7 (unknown here; the Mac named it)
_ot_m81 = [OT.add_light("Plan", "M 81", f"000{i}", dt=f"20261001-22000{i}") for i in (1, 2, 3)]
_ot_n7000 = OT.add_light("Plan", "NGC 7000", "0001", dt="20261002-220000")
_ot_m101 = OT.add_light("Live", "M 101", "0001", dt="20261002-221000")
_ot_myst = OT.add_light("Plan", "MYSTERY 7", "0001", dt="20261003-220000")
_ot_dark = OT.add_cal("Dark", "300.0s", "20261001-090000")          # in the Mac's Library
_ot_flat = OT.add_cal("Flat", "20.0ms", "20261001-100000", filt="LUltimate")   # new to both
# the Seestar S30 Pro: M 42 (sub A the Mac verified, sub B new, the stack the
# Mac verified, sub C binned on the Mac, sub D that another Seestar model
# imported at the same path and size), M 33 (every sub the Mac verified)
_ot_a = OT.add_seestar_sub("M 42", "20261001-210000")
_ot_b = OT.add_seestar_sub("M 42", "20261001-210500")
_ot_c = OT.add_seestar_sub("M 42", "20261001-211000")
_ot_d = OT.add_seestar_sub("M 42", "20261001-211500")
_ot_stack = OT.add_seestar_stack("M 42", 40, "20261001-213000")
_ot_m33 = [OT.add_seestar_sub("M 33", f"20261002-21{i}000") for i in (0, 1)]
_ot_cam = os.path.join(OT.root, "ASIAIR")
def _ot_rel(p, root):
    return os.path.relpath(p, root).replace("\\", "/")
def _ot_row(p, root, **kw):
    r = {"filename": os.path.basename(p), "size": os.path.getsize(p), "sha256": "a" * 64,
         "origin": "import", "verifiedAtImport": True}
    r.update(kw); return r
_ot_files = {
    _ot_rel(_ot_m81[0], _ot_cam): _ot_row(_ot_m81[0], _ot_cam, target="M 81", sourceType="Plan",
                                         archiveVerifiedAt="2026-10-05T030000"),
    _ot_rel(_ot_m81[1], _ot_cam): _ot_row(_ot_m81[1], _ot_cam, target="M 81", sourceType="Plan"),
    _ot_rel(_ot_n7000, _ot_cam): _ot_row(_ot_n7000, _ot_cam, target="NGC 7000", sourceType="Plan",
                                        origin="baseline", verifiedAtImport=False),
    _ot_rel(_ot_a, OT.svol): _ot_row(_ot_a, OT.svol, target="M 42", device="seestar",
                                    camera="ZWO Seestar S30 Pro", sourceType="sub", archiveVerifiedAt="2026-10-05T030000"),
    _ot_rel(_ot_stack, OT.svol): _ot_row(_ot_stack, OT.svol, target="M 42", device="seestar",
                                        camera="ZWO Seestar S30 Pro", sourceType="stack"),
    _ot_rel(_ot_d, OT.svol): _ot_row(_ot_d, OT.svol, target="M 42", device="seestar",
                                    camera="ZWO Seestar S50", sourceType="sub"),
}
for p in _ot_m33:
    _ot_files[_ot_rel(p, OT.svol)] = _ot_row(p, OT.svol, target="M 33", device="seestar",
                                            camera="ZWO Seestar S30 Pro", sourceType="sub",
                                            archiveVerifiedAt="2026-10-05T030000")
_ot_snapshot = {
    "schema": "ledger-snapshot/1", "machine": "Mac", "machineId": "mac", "machineUid": "mac-uid",
    "at": _otdt.now(_ottz.utc).isoformat(timespec="seconds"),
    "files": _ot_files, "calibration": {},
    "library": {_ot_rel(_ot_dark, _ot_cam): {"frameType": "Dark", "size": os.path.getsize(_ot_dark),
                                             "verifiedAtImport": True}},
    "discarded": {f"{_ot_rel(_ot_c, OT.svol)}|{os.path.getsize(_ot_c)}": {
        "relpath": _ot_rel(_ot_c, OT.svol), "size": os.path.getsize(_ot_c), "sha256": _ot_sha(_ot_c),
        "camera": "ZWO Seestar S30 Pro", "stillOnCamera": False}},
    "customNames": {"MYSTERY 7": "Fuzzy Blob"}, "skiplist": ["M 101"], "equipment": {"1000": "Big Scope"},
}
_ot_snap_path = os.path.join(_ot_macdir, "ledger-snapshot.json")
with open(_ot_snap_path, "w", encoding="utf-8") as f:
    json.dump(_ot_snapshot, f)

_OT_SCAN = ("st = m.State()\n"
            "a = m.scan_camera(st); s = m.scan_seestar(st)\n"
            "def tg(name): return next(t for t in a['targets'] if t['name'] == name)\n"
            "def sg(name): return next(t for t in s['targets'] if t['name'] == name)\n"
            "print(json.dumps({"
            " 'm81_new': [f['filename'] for f in tg('M 81')['new']],"
            " 'm81_else': len(tg('M 81')['elsewhere']), 'm81_arch': tg('M 81')['elsewhere_archived'],"
            " 'm81_who': tg('M 81')['elsewhere_machine'],"
            " 'n7000_new': len(tg('NGC 7000')['new']), 'n7000_else': len(tg('NGC 7000')['elsewhere']),"
            " 'm101_new': len(tg('M 101')['new']), 'm101_skip': tg('M 101')['other_skip'],"
            " 'dark_other': bool(next(c for c in a['calibration'] if c['frame_type']=='Dark').get('other')),"
            " 'flat_other': bool(next(c for c in a['calibration'] if c['frame_type']=='Flat').get('other')),"
            " 'other': a['other'],"
            " 'm42_new': sorted(os.path.basename(f['path']) for f in sg('M 42')['new']),"
            " 'm42_new_stacks': len(sg('M 42')['new_stacks']),"
            " 'm42_else': sorted(os.path.basename(f['path']) for f in sg('M 42')['elsewhere']),"
            " 'm33_new': len(sg('M 33')['new']), 'm33_else': len(sg('M 33')['elsewhere']),"
            " 'myst': m.display_name_for(st, 'MYSTERY 7')}))\n")
_ot = probe(OT.env, _OT_SCAN)
check("OT the ASIAir scan reads the Mac's record: the two M 81 lights the Mac VERIFIED are not new "
      "(one of them checked on the archive), the third is; the Mac's BASELINE row proves nothing, "
      "so NGC 7000 stays new; M 101 is new and flagged as on the Mac's never-import list",
      lambda: _ot["m81_new"] == [os.path.basename(_ot_m81[2])] and _ot["m81_else"] == 2 and _ot["m81_arch"] == 1
      and _ot["m81_who"] == "Mac" and _ot["n7000_new"] == 1 and _ot["n7000_else"] == 0
      and _ot["m101_new"] == 1 and _ot["m101_skip"] is True, json.dumps(_ot)[:600])
check("OT the calibration frames know the Mac's Library (the dark), a flat new to both does not; the scan "
      "names the record (machine, when, not stale)",
      lambda: _ot["dark_other"] is True and _ot["flat_other"] is False
      and _ot["other"]["machine"] == "Mac" and _ot["other"]["stale"] is False and _ot["other"]["files"] == len(_ot_files),
      json.dumps(_ot)[:600])
check("OT the Seestar scan: sub A and the stack the Mac verified are not new, sub B is; sub C binned on the "
      "Mac (its bytes match) is neither new nor 'elsewhere'; sub D that another Seestar model holds at "
      "the same path and size is new here (a row belongs to one camera); M 33 is all the Mac's",
      lambda: _ot["m42_new"] == sorted([os.path.basename(_ot_b), os.path.basename(_ot_d)])
      and _ot["m42_new_stacks"] == 0
      and _ot["m42_else"] == sorted([os.path.basename(_ot_a), os.path.basename(_ot_stack)])
      and _ot["m33_new"] == 0 and _ot["m33_else"] == 2, json.dumps(_ot)[:600])
check("OT a name the Mac already saved is used here without a question; a scan only reads it (nothing "
      "written by a read-only path), the import below saves it",
      lambda: _ot["myst"] == "MYSTERY 7 - Fuzzy Blob"
      and not os.path.isfile(os.path.join(OT.state, "custom-names.json")),
      json.dumps(_ot.get("myst")))
r = OT.run("--scan-only")
check("OT --scan-only (the watcher's line) counts what the Mac already holds",
      "already backed up by the Mac" in r.stdout, r.stdout[-400:])
# switched off, or no record: everything is new again (more copying is the safe direction)
_ot_off = probe(dict(OT.env, ASTRO_OTHER_RECORD="off"), _OT_SCAN)
check("OT ASTRO_OTHER_RECORD=off: the record is ignored, every frame is new, no 'elsewhere'",
      lambda: len(_ot_off["m81_new"]) == 3 and _ot_off["m81_else"] == 0 and _ot_off["other"] is None
      and _ot_off["m33_new"] == 2, json.dumps(_ot_off)[:400])
_ot_old = dict(_ot_snapshot); _ot_old["at"] = (_otdt.now(_ottz.utc) - _ottd(days=3)).isoformat(timespec="seconds")
with open(_ot_snap_path, "w", encoding="utf-8") as f:
    json.dump(_ot_old, f)
_ot_stale = probe(OT.env, _OT_SCAN)
_ot_new_schema = dict(_ot_snapshot); _ot_new_schema["schema"] = "ledger-snapshot/2"
with open(_ot_snap_path, "w", encoding="utf-8") as f:
    json.dump(_ot_new_schema, f)
_ot_newer = probe(OT.env, _OT_SCAN)
with open(_ot_snap_path, "w", encoding="utf-8") as f:
    json.dump(_ot_snapshot, f)
check("OT an old record is still read but said to be stale; one from a newer importer is not read at all "
      "(every frame new), and the scan says so",
      lambda: _ot_stale["other"]["stale"] is True and _ot_stale["m81_else"] == 2
      and _ot_newer["other"] is None and len(_ot_newer["m81_new"]) == 3,
      json.dumps([_ot_stale.get("other"), _ot_newer.get("other"), _ot_newer.get("m81_new")])[:400])

# the import: copies only what is new here, says what the Mac holds, never asks
# the question the Mac answered; then files into the (local) archive at once,
# leaves THIS computer's record and its receipts there
r = OT.run(stdin="n\n")
_ot_led = OT.ledger()
_ot_keys = set(_ot_led["files"])
check("OT the import copies the new frames only: M 81's third light, NGC 7000, M 101, MYSTERY 7 (as Fuzzy "
      "Blob, no 'Unknown target' question); not the two M 81 lights the Mac verified",
      r.returncode == 0 and _ot_rel(_ot_m81[2], _ot_cam) in _ot_keys and _ot_rel(_ot_n7000, _ot_cam) in _ot_keys
      and _ot_rel(_ot_m101, _ot_cam) in _ot_keys and _ot_rel(_ot_myst, _ot_cam) in _ot_keys
      and _ot_rel(_ot_m81[0], _ot_cam) not in _ot_keys and _ot_rel(_ot_m81[1], _ot_cam) not in _ot_keys
      and "Unknown target" not in r.stdout
      and "Using the Mac's name: MYSTERY 7" in r.stdout
      and json.load(open(os.path.join(OT.state, "custom-names.json"))).get("MYSTERY 7") == "Fuzzy Blob"
      and "Fuzzy Blob" in str(_ot_led["files"][_ot_rel(_ot_myst, _ot_cam)].get("displayName")),
      f"rc={r.returncode} keys={sorted(_ot_keys)[:8]} " + r.stdout[-500:])
check("OT ...and says what it skipped: 'already backed up by the Mac (1 verified on the archive)'",
      "already backed up by the Mac" in r.stdout and "verified on the archive" in r.stdout, r.stdout[-600:])
_ot_sub_keys = {k for k in _ot_keys if k.startswith("MyWorks/")}
check("OT the Seestar import copies sub B and sub D, not sub A, the stack or binned sub C; M 33 nothing",
      _ot_rel(_ot_b, OT.svol) in _ot_keys and any(k.startswith(_ot_rel(_ot_d, OT.svol)) for k in _ot_keys)
      and _ot_rel(_ot_a, OT.svol) not in _ot_keys and _ot_rel(_ot_stack, OT.svol) not in _ot_keys
      and _ot_rel(_ot_c, OT.svol) not in _ot_keys and not any("M 33_sub" in k for k in _ot_keys),
      str(sorted(_ot_sub_keys)))
_ot_pc_snap = os.path.join(OT.archive, "_verify", "pc", "ledger-snapshot.json")
_ot_pcs = json.load(open(_ot_pc_snap)) if os.path.isfile(_ot_pc_snap) else {}
check("OT the import filed into the archive at once and left THIS computer's record there, with every row "
      "(lights and the Seestar's sub), the Library, the binned register, the never-import list and the "
      "scopes, and each row says whether its copy was verified",
      lambda: _ot_pcs.get("schema") == "ledger-snapshot/1" and _ot_pcs.get("machineId") == "pc"
      and _ot_rel(_ot_b, OT.svol) in _ot_pcs["files"] and _ot_rel(_ot_myst, _ot_cam) in _ot_pcs["files"]
      and _ot_pcs["files"][_ot_rel(_ot_myst, _ot_cam)].get("verifiedAtImport") is True
      and isinstance(_ot_pcs.get("library"), dict) and _ot_rel(_ot_dark, _ot_cam) in _ot_pcs["library"]
      and isinstance(_ot_pcs.get("discarded"), dict) and isinstance(_ot_pcs.get("skiplist"), list)
      and isinstance(_ot_pcs.get("equipment"), dict),
      json.dumps({k: (len(v) if isinstance(v, (dict, list)) else v) for k, v in _ot_pcs.items()})[:400])
_ot_rc = os.path.join(OT.archive, "_verify", "pc", "receipts")
_ot_rcs = [os.path.join(dp, f) for dp, _d, fs in os.walk(_ot_rc) for f in fs] if os.path.isdir(_ot_rc) else []
check("OT the AstroLog receipts of this import are published into this computer's own _verify folder on "
      "the archive (one per scope, the same files as in Documents)",
      lambda: len(_ot_rcs) >= 2 and all(json.load(open(p)).get("version") == 1 for p in _ot_rcs)
      and any("asiair-" in os.path.basename(p) for p in _ot_rcs) and any("seestar-" in os.path.basename(p) for p in _ot_rcs),
      str(_ot_rcs))
r2 = OT.run("--ship")
_ot_rcs2 = [os.path.join(dp, f) for dp, _d, fs in os.walk(_ot_rc) for f in fs]
check("OT a second ship publishes nothing twice (exclusive create, by name)",
      r2.returncode == 0 and sorted(_ot_rcs2) == sorted(_ot_rcs), r2.stdout[-300:])

# discard: never bins what the Mac holds verified; the SAFE clear is the Mac's to do
r = OT.run("--discard", "M 33", stdin="DISCARD\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
check("OT DISCARD on a Seestar target the Mac verified is refused — 'backed up by the Mac ... clear it from "
      "the Mac' — and nothing leaves the camera",
      r.returncode == 1 and "backed up by the Mac" in r.stdout + r.stderr
      and "clear it from the Mac" in r.stdout + r.stderr
      and all(os.path.isfile(p) for p in _ot_m33), (r.stdout + r.stderr)[-400:])
r = OT.run("--discard", "M 42", "--dry-run")
check("OT a mix (sub C never backed up anywhere, A and the stack the Mac's, B and D this computer's): the "
      "dry run offers sub C only and says the Mac's stay",
      "backed up by the Mac" in r.stdout and os.path.basename(_ot_c) in r.stdout
      and os.path.basename(_ot_a) not in r.stdout.split("would delete")[-1]
      and "would delete" in r.stdout and r.stdout.count("would delete: ") == 1, r.stdout[-700:])

# the SAFE gate itself is untouched: only THIS ledger's verified copies prove a clear
_ot_safe = probe(OT.env, "st = m.State(); s = m.scan_seestar(st)\n"
                 "g = next(x for x in m.seestar_groups(st, s) if x['id'] == 'M 33_sub')\n"
                 "un, _b = m._seestar_unproven_files(st, s['volume'], g['dirs'], exempt_superseded=g['exempt'], camera=s['camera'])\n"
                 "print(json.dumps({'unproven': len(un)}))\n")
check("OT the SAFE gate still judges by this ledger alone: M 33's subs (the Mac's) are UNPROVEN here, so no "
      "clear from this computer, whatever the record says",
      lambda: _ot_safe.get("unproven") == 2, json.dumps(_ot_safe))

# calibration linked on both computers is one set, not two
_ot_cal = probe(OT.env, "idx = m._calibration_index(["
                "{'Autorun/Dark/d1.fit': {'frameType': 'Dark', 'linkedInto': ['T/Day 5'], 'shipped': ['T/Day 5']},"
                " 'Autorun/Dark/d2.fit': {'frameType': 'Dark', 'linkedInto': ['T/Day 5']}},"
                "{'Autorun/Dark/d1.fit': {'frameType': 'Dark', 'linkedInto': ['T/Day 1'], 'shipped': []},"
                " 'Autorun/Flat/f1.fit': {'frameType': 'Flat', 'linkedInto': ['T/Day 1']}}])\n"
                "print(json.dumps(m._calibration_for(idx, ['T/Day 5', 'T/Day 1'])))\n")
check("OT the same dark linked by both computers (into their own Day folders of one night) counts once: "
      "2 darks, 1 flat, 1 shipped",
      lambda: _ot_cal == {"biases": 0, "darks": 2, "flats": 1, "shipped": 1}, json.dumps(_ot_cal))

# the Day a night was started into, by EITHER computer, is where it stays
_ot_tdir = os.path.join(OT.archive, "ZWO Askar Scopes", "Seed Target")
os.makedirs(os.path.join(_ot_tdir, "Seed Target Day 3"), exist_ok=True)      # the Mac's started, set-aside copy left it empty
with open(os.path.join(_ot_macdir, "shipped.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps({"schema": "ship-row/1", "state": "started", "machine": "Mac",
                        "relpath": "ZWO Askar Scopes\\Seed Target\\Seed Target Day 3\\Light_Seed_300.0s_Bin1_gain200_20260901-220000.fit",
                        "size": 1, "sha256": "b" * 64}) + "\n")
_ot_seed = probe(OT.env, "arch = m.ARCHIVE_MOUNT\n"
                 "seeds = m._ship_seeds(m._all_ship_rows(arch, m.own_ship_rows(arch)), arch)\n"
                 "tdir = os.path.normcase(os.path.normpath(os.path.join(arch, 'ZWO Askar Scopes', 'Seed Target')))\n"
                 "dm = m._DayMap(tdir, False, seed=seeds.get(tdir))\n"
                 "print(json.dumps({'day': dm.day_for('2026-09-01'), 'next': dm.day_for('2026-09-02')}))\n")
check("OT a night the Mac's ship started into Day 3 (and the sweep emptied) goes back into Day 3 from this "
      "computer too, not into a new Day; the next night gets Day 4",
      lambda: _ot_seed == {"day": 3, "next": 4}, json.dumps(_ot_seed))

# the Windows cloud-sync guard, on any OS
_ot_cloud = probe(OT.env, "m.IS_WINDOWS = True\n"
                  "m.DEST_DIR = os.path.join(m.TEST_ROOT, 'OneDrive', 'Documents', 'Astro')\n"
                  "a = m.documents_under_icloud()\n"
                  "m.DEST_DIR = os.path.join(m.TEST_ROOT, 'Local', 'Astro'); m.LIBRARY_DIR = m.DEST_DIR\n"
                  "print(json.dumps({'onedrive': a, 'plain': m.documents_under_icloud()}))\n")
check("OT on Windows an import folder under OneDrive is noticed (Files On-Demand evicts frames), a plain "
      "one is not",
      lambda: _ot_cloud == {"onedrive": True, "plain": False}, json.dumps(_ot_cloud))

# a Seestar stack re-saved under a name the other computer already filed with
# different bytes: filed beside it with this computer's tag, nothing written over
OT2 = teh.Env("OT2", asiair=False, seestar=True)
OT2.env.update({"ASTRO_SHIP_FOLDER": "pc", "ASTRO_SHIP_LOG": "shipped-pc.jsonl", "ASTRO_MACHINE_ID": "pc"})
OT2.add_seestar_sub("M 45", "20261003-210000")
_ot2_stack = OT2.add_seestar_stack("M 45", 20, "20261003-213000")
r = OT2.run(stdin="n\n")                      # the archive folder doesn't exist yet: imported, not shipped
os.makedirs(os.path.join(OT2.archive, "S30P"), exist_ok=True)
_ot2_plan = probe(OT2.env, "st = m.State(); items, notes = m.ship_plan(st, m.ARCHIVE_MOUNT)\n"
                  "print(json.dumps([i['rel'] for i in items if i['entry'].get('filename', '').startswith('Stacked_')]))\n")
_ot2_rel = _ot2_plan[0] if isinstance(_ot2_plan, list) and _ot2_plan else None
if _ot2_rel:
    _ot2_dst = os.path.join(OT2.archive, _ot2_rel.replace("\\", "/"))
    os.makedirs(os.path.dirname(_ot2_dst), exist_ok=True)
    with open(_ot2_dst, "wb") as f:
        f.write(b"the Mac's earlier stack, different bytes")
r = OT2.run("--ship")
_ot2_led = OT2.ledger()
_ot2_row = next((e for e in _ot2_led["files"].values() if e.get("filename", "").startswith("Stacked_")), {})
_ot2_loc = str(_ot2_row.get("archiveLocation") or "")
_ot2_beside = os.path.join(OT2.archive, _ot2_loc.replace("\\", "/")) if _ot2_loc else ""
check("OT a re-saved stack whose name the archive already holds with different bytes is filed BESIDE it "
      "as <name>__pc.fit: the first file untouched, the row's archive location is the new name, the ship "
      "says so, and the problem does not recur",
      lambda: _ot2_rel is not None and r.returncode == 0 and "__pc" in _ot2_loc and os.path.isfile(_ot2_beside)
      and open(_ot2_dst, "rb").read() == b"the Mac's earlier stack, different bytes"
      and "filed beside it" in r.stdout and "Problems: 0" in r.stdout,
      f"rel={_ot2_rel} loc={_ot2_loc} " + r.stdout[-500:])

# ═══════════════ CHAIN RB: robustness (review of 16 Oct 2026, 1.7.1) ════════
# Sixteen findings from a review of the engine, each with the check that
# fails without its fix: a --no-checksum reconcile proving nothing, the PC's
# problem rows sending a frame again, a camera that stops answering half-way
# (scan, import, SAFE gate), a ledger file of the wrong shape, a file name
# whose numbers don't parse, the ship plan listing the archive once, the
# ledger saved once a minute, NFC/NFD spellings on the archive, a stale lock,
# the Seestar volume cache and Windows' long paths.
import hashlib as _rbhl
import unicodedata as _rbud
from datetime import datetime as _rbdt, timezone as _rbtz, timedelta as _rbtd

def _rb_sha(data):
    return _rbhl.sha256(data).hexdigest()

def _rb_put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)

def _rb_code(template, **vals):
    """Probe code from a template: @name@ becomes repr(value)."""
    for k, v in vals.items():
        template = template.replace(f"@{k}@", repr(v))
    return template

def _rb_rel(p, root):
    return os.path.relpath(p, root).replace("\\", "/")

_RB_PCX = {"ASTRO_SHIP_FOLDER": "pc", "ASTRO_SHIP_LOG": "shipped-pc.jsonl",
           "ASTRO_MACHINE_ID": "chillblast", "ASTRO_MACHINE_LABEL": "Chillblast"}
_RB_CAPTURE = ("import io, contextlib\n"
               "_buf = io.StringIO()\n"
               "class _Cap:\n"
               "    def __enter__(self):\n"
               "        self.a = contextlib.redirect_stdout(_buf); self.b = contextlib.redirect_stderr(_buf)\n"
               "        self.a.__enter__(); self.b.__enter__(); return _buf\n"
               "    def __exit__(self, *x):\n"
               "        self.b.__exit__(*x); self.a.__exit__(*x)\n")

# ── 1. --reconcile --no-checksum: the same size proves nothing ──────────────
RB1 = teh.Env("RB1", asiair=False, seestar=True)
os.makedirs(RB1.archive, exist_ok=True)
_rb1_sub = RB1.add_seestar_sub("M 42", "20261001-210000")
_rb1_dest = os.path.join(RB1.sdest30, "M 42 - Orion Nebula", "M 42_sub Day 1")
_rb1_bytes = bytearray(open(_rb1_sub, "rb").read())
_rb1_bytes[-1] ^= 0xFF                                  # same size, one byte differs
_rb_put(os.path.join(_rb1_dest, os.path.basename(_rb1_sub)), bytes(_rb1_bytes))
_rb1 = probe(RB1.env, _RB_CAPTURE + _rb_code(
    "st = m.State(); st.new_ledger()\n"
    "rel = @REL@\n"
    "st.add_file(rel, filename=@FN@, size=os.path.getsize(@SUB@), sha256=None, origin='baseline',\n"
    "            device='seestar', camera='ZWO Seestar S30 Pro', target='M 42', displayName='M 42 - Orion Nebula',\n"
    "            sourceType='sub', dest=@DEST@, verifiedAtImport=False)\n"
    "st.save_ledger()\n"
    "with _Cap() as buf:\n"
    "    m.run_reconcile(st, deep=False)\n"
    "st2 = m.State(); e = st2.ledger['files'][rel]\n"
    "un, _b = m._seestar_unproven_files(st2, @VOL@, [os.path.dirname(@SUB@)], exempt_superseded=True,\n"
    "                                   camera='ZWO Seestar S30 Pro')\n"
    "items, notes = m.ship_plan(st2, m.ARCHIVE_MOUNT)\n"
    "print(json.dumps({'verified': e.get('verifiedAtImport'), 'skipped': e.get('checksumSkipped'),\n"
    "                  'reconciled': bool(e.get('reconciledAt')), 'unproven': un, 'plan': len(items),\n"
    "                  'said': \"size alone can't prove a backup\" in buf.getvalue()}))\n",
    REL=_rb_rel(_rb1_sub, RB1.svol), FN=os.path.basename(_rb1_sub), SUB=_rb1_sub, DEST=_rb1_dest, VOL=RB1.svol))
check("RB a --reconcile without checksums over a same-size copy with different bytes leaves the row "
      "UNVERIFIED (checksumSkipped, as a --no-checksum import's row) and says size alone can't prove a backup",
      lambda: _rb1["verified"] is False and _rb1["skipped"] is True and _rb1["reconciled"] is True
      and _rb1["said"] is True, json.dumps(_rb1)[:500])
check("RB ...so the SAFE gate lists that file as unproven and the ship plan leaves it out",
      lambda: _rb1["unproven"] == [os.path.basename(_rb1_sub)] and _rb1["plan"] == 0, json.dumps(_rb1)[:500])

# ── 2. the PC's problem rows send a frame again ─────────────────────────────
RB2 = teh.Env("RB2", asiair=True)
RB2.env.update({"ASTRO_SHIP_FOLDER": "mac", "ASTRO_MACHINE_ID": "mac"})
os.makedirs(os.path.join(RB2.archive, "ZWO Askar Scopes"), exist_ok=True)
os.makedirs(os.path.join(RB2.archive, "_verify", "pc"), exist_ok=True)
_rb2_dest = os.path.join(RB2.dest, "M 81 - Bode's Galaxy", "lights", "M 81 - Bode's Galaxy Day 1")
_rb2_fn = teh.light_name("M 81", dt="20260901-220000", seq="0001")
_rb2_data = b"RB2 frame, the one the PC found damaged"
_rb_put(os.path.join(_rb2_dest, _rb2_fn), _rb2_data)
_rb2_key = f"Plan/Light/M 81/{_rb2_fn}"
_rb2_row = {"filename": _rb2_fn, "size": len(_rb2_data), "sha256": _rb_sha(_rb2_data), "origin": "import",
            "target": "M 81", "displayName": "M 81 - Bode's Galaxy", "sourceType": "Plan",
            "camera": "ZWO ASI585MC Air", "dest": _rb2_dest, "night": "2026-09-01", "dayNumber": 1,
            "importedAt": "2026-09-02T010000", "verifiedAtImport": True, "clearedFromCamera": True}
os.makedirs(RB2.state, exist_ok=True)
with open(os.path.join(RB2.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "files": {_rb2_key: _rb2_row}, "calibration": {}}, f)
_rb2_plan = probe(RB2.env, "st = m.State(); items, _n = m.ship_plan(st, m.ARCHIVE_MOUNT)\n"
                           "print(json.dumps({'rel': items[0]['rel'] if items else None}))\n")
_rb2_loc = str(_rb2_plan.get("rel") or "").replace("/", "\\")
_rb2_row.update({"archiveLocation": _rb2_loc, "archiveShippedAt": "2026-09-03T020000"})   # shipped, then...
with open(os.path.join(RB2.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "files": {_rb2_key: _rb2_row}, "calibration": {}}, f)
_rb2_noted = _rbdt.now(_rbtz.utc) - _rbtd(seconds=120)
with open(os.path.join(RB2.archive, "_verify", "pc", "problems.jsonl"), "w", encoding="utf-8") as f:
    f.write(json.dumps({"schema": "problem-row/1", "relpath": _rb2_loc, "sha256": _rb_sha(_rb2_data),
                        "size": len(_rb2_data), "problem": "hash", "found": "f" * 64,
                        "at": _rb2_noted.strftime("%Y-%m-%dT%H%M%S"),
                        "atUtc": _rb2_noted.isoformat(timespec="seconds"), "machineId": "chillblast"}) + "\n")
_rb2 = probe(RB2.env, _rb_code(
    "st = m.State(); arch = m.ARCHIVE_MOUNT\n"
    "moved = m._ship_apply_problems(st, arch, m.own_ship_rows(arch))\n"
    "items, _n = m.ship_plan(st, arch)\n"
    "e = st.ledger['files'][@KEY@]\n"
    "sp = m.mac_space(st)['totals']\n"
    "print(json.dumps({'moved': moved, 'in_plan': [i['key'] for i in items], 'todo': [i['key'] for i in items if not m._item_shipped(i)],\n"
    "                  'problem': e.get('archiveProblem'), 'loc': e.get('archiveLocation'),\n"
    "                  'status': m.status_summary(st), 'onlyHere': sp['onlyHere']['files'], 'waiting': sp['waiting']['files']}))\n",
    KEY=_rb2_key))
check("RB a BADHASH row the PC's sweep wrote for a shipped frame puts it back into the ship's to-do: its "
      "archiveLocation/archiveShippedAt move into archiveProblem (why, at, location) and the row counts as "
      "only here, never 'waiting'",
      lambda: _rb2["moved"] == 1 and _rb2["todo"] == [_rb2_key] and _rb2["loc"] is None
      and (_rb2["problem"] or {}).get("why") == "hash" and (_rb2["problem"] or {}).get("location") == _rb2_loc
      and _rb2["status"]["onlyHere"] == 1 and _rb2["status"]["safe"] is False
      and _rb2["onlyHere"] == 1 and _rb2["waiting"] == 0, json.dumps(_rb2)[:700])
r = RB2.run("--ship", "--dry-run")
check("RB --ship --dry-run says so: '1 frame(s) the PC found damaged on the archive are being re-sent' and "
      "plans that one file",
      lambda: r.returncode == 0 and "1 frame(s) the PC found damaged on the archive are being re-sent" in r.stdout
      and "Ship: 1 file(s)" in r.stdout, r.stdout[-600:] + r.stderr[-300:])
r = RB2.run("--ship")
_rb2_led = RB2.ledger()["files"][_rb2_key]
check("RB the real ship sends it again (the problem goes into archiveProblems, the row is 'shipped' once more)",
      lambda: r.returncode == 0 and "Shipped 1 file(s)" in r.stdout and _rb2_led.get("archiveLocation")
      and not _rb2_led.get("archiveProblem") and len(_rb2_led.get("archiveProblems") or []) == 1,
      r.stdout[-500:] + json.dumps(_rb2_led)[:300])
r = RB2.run("--ship", "--dry-run")
check("RB ...and the old problem row is history: a problem noted BEFORE this computer's last 'shipped' row for "
      "that path is not applied again (no loop of re-sends)",
      lambda: "being re-sent" not in r.stdout and "Ship: 0 file(s)" in r.stdout, r.stdout[-500:])
r = RB2.run("--sweep", extra_env=_RB_PCX)
_rb2_ver = [json.loads(l) for l in open(os.path.join(RB2.archive, "_verify", "pc", "verified.jsonl"), encoding="utf-8")
            if l.strip()] if os.path.isfile(os.path.join(RB2.archive, "_verify", "pc", "verified.jsonl")) else []
check("RB the PC's sweep checks a path with a problem row again once a ship sent the frame again after the "
      "problem was noted, and verifies it",
      lambda: r.returncode == 0 and any(v.get("relpath") == _rb2_loc and v.get("sha256") == _rb_sha(_rb2_data)
                                         for v in _rb2_ver), r.stdout[-500:] + json.dumps(_rb2_ver)[:300])

# ── 3. mark_cleared: re-appeared frames, incomplete scans ───────────────────
_rb3 = probe(RB2.env, _RB_CAPTURE +
    "st = m.State(); st.new_ledger()\n"
    "for n in ('a', 'b'):\n"
    "    st.add_file(f'Plan/Light/M 81/{n}.fit', filename=f'{n}.fit', size=1, sha256='0' * 64, origin='import',\n"
    "                target='M 81', verifiedAtImport=True)\n"
    "st.mark_cleared({'Plan/Light/M 81/a.fit'})\n"
    "b = st.ledger['files']['Plan/Light/M 81/b.fit']\n"
    "one = (b.get('clearedFromCamera'), m.only_on_this_machine(st))\n"
    "st.mark_cleared({'Plan/Light/M 81/a.fit', 'Plan/Light/M 81/b.fit'})\n"
    "two = (b.get('clearedFromCamera'), bool(b.get('reappearedAt')), m.only_on_this_machine(st))\n"
    "st.add_file('MyWorks/M 42_sub/x.fit', filename='x.fit', size=1, sha256='0' * 64, origin='import', device='seestar',\n"
    "            camera='ZWO Seestar S30 Pro', target='M 42', verifiedAtImport=True)\n"
    "with _Cap() as buf:\n"
    "    st.seestar_seen({'volume': m.TEST_ROOT, 'camera': 'ZWO Seestar S30 Pro', 'relpaths': {'MyWorks/M 42_sub/other.fit'},\n"
    "                     'incomplete': True, 'identityGuessed': False})\n"
    "inc = (st.ledger['files']['MyWorks/M 42_sub/x.fit'].get('clearedFromCamera'), 'nothing was marked cleared' in buf.getvalue())\n"
    "print(json.dumps({'one': one, 'two': two, 'inc': inc}))\n")
check("RB mark_cleared({a}) flags b; mark_cleared({a, b}) un-flags it (reappearedAt) and nothing is 'only on "
      "this computer' any more",
      lambda: _rb3["one"] == [True, 1] and _rb3["two"] == [False, True, 0], json.dumps(_rb3))
check("RB a Seestar scan that could not read the whole card marks nothing cleared, and says so",
      lambda: _rb3["inc"] == [None, True], json.dumps(_rb3))
RB3 = teh.Env("RB3", asiair=True)
_rb3_light = RB3.add_light("Plan", "M 81", "0001")
_rb3_broken = os.path.join(RB3.cam, "Plan", "Light", "M 81", "broken.fit")
try:
    os.symlink(os.path.join(RB3.root, "nowhere.fit"), _rb3_broken)      # listed by the walk, unreadable
    _rb3_linked = True
except OSError:                      # Windows without Developer Mode can't make links (seen on the PC, 24 Oct)
    _rb3_linked = False
if _rb3_linked:
    _rb3s = probe(RB3.env, _rb_code(
        "st = m.State(); st.new_ledger()\n"
        "st.add_file('Plan/Light/M 81/gone.fit', filename='gone.fit', size=1, sha256='0' * 64, origin='import',\n"
        "            target='M 81', verifiedAtImport=True)\n"
        "st.save_ledger()\n"
        "s = m.scan_camera(st)\n"
        "print(json.dumps({'incomplete': s['incomplete'], 'broken_in': 'Plan/Light/M 81/broken.fit' in s['relpaths'],\n"
        "                  'files': len(s['targets'][0]['files'])}))\n"))
    check("RB scan_camera: a file the walk lists but cannot size is in the relpath set (never 'gone') and the "
          "scan is marked incomplete",
          lambda: _rb3s == {"incomplete": True, "broken_in": True, "files": 1}, json.dumps(_rb3s))
    r = RB3.run("--report")
    _rb3_gone = RB3.ledger()["files"]["Plan/Light/M 81/gone.fit"]
    check("RB --report over an incomplete scan marks nothing cleared and says 'the camera could not be read "
          "completely; nothing was marked cleared'",
          lambda: r.returncode == 0 and "nothing was marked cleared" in r.stdout
          and not _rb3_gone.get("clearedFromCamera"), r.stdout[-400:] + r.stderr[-200:])
    os.remove(_rb3_broken)
else:
    skip("RB scan_camera: a file the walk lists but cannot size (needs a broken link: Windows without Developer Mode)")
    skip("RB --report over an incomplete scan marks nothing cleared (needs a broken link: Windows without Developer Mode)")
    _rb3s = probe(RB3.env, _rb_code(
        "st = m.State(); st.new_ledger()\n"
        "st.add_file('Plan/Light/M 81/gone.fit', filename='gone.fit', size=1, sha256='0' * 64, origin='import',\n"
        "            target='M 81', verifiedAtImport=True)\n"
        "st.save_ledger()\nprint(json.dumps({'ok': True}))\n"))
r = RB3.run("--report")
check("RB ...and once the card reads completely the missing frame is flagged as before",
      lambda: RB3.ledger()["files"]["Plan/Light/M 81/gone.fit"].get("clearedFromCamera") is True,
      r.stdout[-300:])

# ── 4. a camera unplugged mid-copy ──────────────────────────────────────────
RB4 = teh.Env("RB4", asiair=True)
for i in (1, 2, 3, 4):
    RB4.add_light("Plan", "M 81", f"000{i}", dt=f"20260901-22000{i}")
_RB4_ARGS = ("import argparse\n"
             "args = argparse.Namespace(dry_run=False, no_checksum=False, loose_cal=False, explain_cal=False, all=False)\n")
_rb4 = probe(RB4.env, _RB_CAPTURE + _RB4_ARGS +
    "st = m.State(); st.new_ledger(); st.save_ledger()\n"
    "orig, done = m.copy_file_verified, [0]\n"
    "def wrapped(src, dst, **kw):\n"
    "    r = orig(src, dst, **kw); done[0] += 1\n"
    "    if done[0] == 2:\n"
    "        shutil.rmtree(m.ASIAIR_VOLUME)          # the ASIAir goes away after the second frame\n"
    "    return r\n"
    "m.copy_file_verified = wrapped\n"
    "with _Cap() as buf:\n"
    "    totals = m.run_import(st, args)\n"
    "out = buf.getvalue()\n"
    "print(json.dumps({'warned': out.count('The ASIAir stopped answering (unplugged?)'), 'rows': len(m.State().ledger['files']),\n"
    "                  'stopped': totals.get('stoppedEarly'), 'files': totals['files'], 'summary': 'Import stopped early' in out,\n"
    "                  'tail': out[-300:]}))\n", before="import shutil\n")
check("RB ASIAir unplugged after the second frame: one plain-words warning, the run stops, exactly the two "
      "verified frames are in the ledger, and the summary says it stopped early",
      lambda: _rb4["warned"] == 1 and _rb4["rows"] == 2 and _rb4["files"] == 2 and _rb4["stopped"] is True
      and _rb4["summary"] is True, json.dumps(_rb4)[:700])
RB4s = teh.Env("RB4s", asiair=False, seestar=True)
for i in (0, 1, 2, 3):
    RB4s.add_seestar_sub("M 42", f"20261001-21{i}000")
_rb4s = probe(RB4s.env, _RB_CAPTURE + _RB4_ARGS +
    "st = m.State(); st.new_ledger(); st.save_ledger()\n"
    "scan = m.scan_seestar(st)\n"
    "orig, done = m.copy_file_verified, [0]\n"
    "def wrapped(src, dst, **kw):\n"
    "    r = orig(src, dst, **kw); done[0] += 1\n"
    "    if done[0] == 2:\n"
    "        shutil.rmtree(scan['volume'])\n"
    "    return r\n"
    "m.copy_file_verified = wrapped\n"
    "with _Cap() as buf:\n"
    "    totals = m.run_seestar_import(st, scan, args)\n"
    "out = buf.getvalue()\n"
    "print(json.dumps({'warned': out.count('stopped answering (unplugged?)'), 'rows': len(m.State().ledger['files']),\n"
    "                  'stopped': totals.get('stoppedEarly'), 'tail': out[-300:]}))\n",
    before="import shutil\n")
check("RB Seestar unplugged after the second sub: one warning, two ledger rows, the run stops early (and offers "
      "no clear on a camera that has gone)",
      lambda: _rb4s["warned"] == 1 and _rb4s["rows"] == 2 and _rb4s["stopped"] is True
      and not teh.os_calls(RB4s.root, "dialog"), json.dumps(_rb4s)[:600])

# ── 5. State.load: a file of the wrong shape ────────────────────────────────
RB5 = teh.Env("RB5", asiair=True)
RB5.add_light("Plan", "M 81", "0001")
os.makedirs(RB5.state, exist_ok=True)
with open(os.path.join(RB5.state, "ledger.json"), "w") as f:
    f.write("[]")
_rb5a = probe(RB5.env, _RB_CAPTURE +
    "with _Cap() as buf:\n"
    "    st = m.State()\n"
    "print(json.dumps({'corrupt': st.ledger_corrupt, 'has': st.has_ledger(), 'status': m.status_summary(st),\n"
    "                  'said': 'not a ledger' in buf.getvalue()}))\n")
check("RB a ledger.json that parses as a list is treated like one that doesn't parse: ledger_corrupt, "
      "'Status unknown', never 'safe', never a baseline offer",
      lambda: _rb5a["corrupt"] is True and _rb5a["has"] is False and _rb5a["status"]["safe"] is False
      and "Status unknown" in _rb5a["status"]["text"] and _rb5a["said"] is True, json.dumps(_rb5a))
_rb5_fn = os.path.basename(RB5.add_light("Plan", "M 81", "0002", dt="20260901-220002"))
with open(os.path.join(RB5.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "files": {"x": 1, "Plan/Light/M 81/old.fit": {
        "filename": "old.fit", "size": 1, "sha256": "0" * 64, "origin": "import", "target": "M 81",
        "verifiedAtImport": True}}, "calibration": {}}, f)
with open(os.path.join(RB5.state, "skiplist.json"), "w") as f:
    json.dump({"a": 1}, f)
with open(os.path.join(RB5.state, "custom-names.json"), "w") as f:
    json.dump({"M 81": "Bode", "M 82": 7, "M 83": ["x"]}, f)
_rb5b = probe(RB5.env, _RB_CAPTURE +
    "with _Cap() as buf:\n"
    "    st = m.State()\n"
    "out = buf.getvalue()\n"
    "print(json.dumps({'skip': st.skiplist, 'names': st.custom_names, 'files': sorted(st.ledger['files']),\n"
    "                  'aside': st.ledger.get('malformedRows'), 'corrupt': st.ledger_corrupt,\n"
    "                  'warned_row': 'not records' in out and \"x\" in out, 'warned_skip': 'skiplist.json' in out,\n"
    "                  'warned_names': 'custom-names.json' in out}))\n")
check("RB a skiplist that is not a list is an empty list, a names file keeps only name → name, and a ledger "
      "row that is not a record is set aside (malformedRows) — each with a warning naming what was dropped",
      lambda: _rb5b["skip"] == [] and _rb5b["names"] == {"M 81": "Bode"} and _rb5b["files"] == ["Plan/Light/M 81/old.fit"]
      and _rb5b["aside"] == {"x": 1} and _rb5b["corrupt"] is False
      and _rb5b["warned_row"] and _rb5b["warned_skip"] and _rb5b["warned_names"], json.dumps(_rb5b)[:600])
r1 = RB5.run("--scan-only"); r2 = RB5.run("--report")
check("RB ...and every command still runs over that ledger (--scan-only, --report)",
      lambda: r1.returncode == 0 and "ASIAIR-SCAN|SUMMARY" in r1.stdout and r2.returncode == 0
      and "BACKUP REPORT" in r2.stdout, r1.stderr[-300:] + r2.stderr[-300:])

# ── 6. a Light file whose numbers don't parse ───────────────────────────────
RB6 = teh.Env("RB6", asiair=True)
RB6.add_light("Plan", "M 81", "0001", dt="20260901-220001")
_rb6_odd = "Light_M 81_1.2.3s_Bin1_585MC_gain200_20260901-220002_120.0deg_-10.0C_LUltimate_0002.fit"
teh.make_fits(os.path.join(RB6.cam, "Plan", "Light", "M 81", _rb6_odd), dateobs="2026-09-01T22:00:02", uniq="rb6-odd")
_rb6 = probe(RB6.env, _rb_code(
    "st = m.State(); s = m.scan_camera(st)\n"
    "print(json.dumps({'files': len(s['targets'][0]['files']), 'odd': s['light_unparseable'],\n"
    "                  'parsed': m.parse_light_filename(@ODD@), 'cal': m.parse_calibration_filename('Dark_1.2.3s_Bin1_585MC_gain200_20260901-090000_120.0deg_-10.0C_0001.fit')}))\n",
    ODD=_rb6_odd))
check("RB a Light_…_1.2.3s_… name no longer crashes the scan: parse_light_filename is None, the scan completes "
      "with the file counted, and names it as unrecognised",
      lambda: _rb6["files"] == 2 and _rb6["odd"] == [f"M 81/{_rb6_odd}"] and _rb6["parsed"] is None
      and _rb6["cal"] is None, json.dumps(_rb6)[:500])
r = RB6.run("--report")
check("RB the report lists it: 'unrecognised name: M 81/Light_M 81_1.2.3s_…'",
      lambda: r.returncode == 0 and f"unrecognised name: M 81/{_rb6_odd}" in r.stdout, r.stdout[-600:] + r.stderr[-200:])
r = RB6.run("--no-ship")
check("RB ...and the import still backs it up, by its FITS headers (two verified rows)",
      lambda: r.returncode == 0 and sum(1 for e in RB6.ledger()["files"].values() if e.get("verifiedAtImport")) == 2,
      r.stdout[-400:] + r.stderr[-300:])

# ── 7 + 8. the ship plan lists the archive once; the ledger is saved once a minute
RB7 = teh.Env("RB7", asiair=True)
RB7.env.update({"ASTRO_SHIP_FOLDER": "mac", "ASTRO_MACHINE_ID": "mac"})
os.makedirs(os.path.join(RB7.archive, "ZWO Askar Scopes"), exist_ok=True)
_rb7_dest = os.path.join(RB7.dest, "M 81 - Bode's Galaxy", "lights", "M 81 - Bode's Galaxy Day 1")
_rb7_rows = {}
for i in range(400):
    fn = f"Light_M 81_300.0s_Bin1_585MC_gain200_20260901-22{i // 60:02d}{i % 60:02d}_120.0deg_-10.0C_LUltimate_{i:04d}.fit"
    data = b"RB7 frame %d" % i
    _rb_put(os.path.join(_rb7_dest, fn), data)
    _rb7_rows[f"Plan/Light/M 81/{fn}"] = {
        "filename": fn, "size": len(data), "sha256": _rb_sha(data), "origin": "import", "target": "M 81",
        "displayName": "M 81 - Bode's Galaxy", "sourceType": "Plan", "camera": "ZWO ASI585MC Air",
        "dest": _rb7_dest, "night": "2026-09-01", "dayNumber": 1, "importedAt": "2026-09-02T010000",
        "verifiedAtImport": True}
os.makedirs(RB7.state, exist_ok=True)
with open(os.path.join(RB7.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "files": _rb7_rows, "calibration": {}}, f)
_rb7 = probe(RB7.env,
    "calls, orig = [], os.listdir\n"
    "os.listdir = lambda p: (calls.append(str(p)), orig(p))[1]\n"
    "st = m.State(); items, notes = m.ship_plan(st, m.ARCHIVE_MOUNT)\n"
    "os.listdir = orig\n"
    "root = os.path.join(m.ARCHIVE_MOUNT, 'ZWO Askar Scopes')\n"
    "print(json.dumps({'items': len(items), 'listdir': len(calls), 'root_listed': calls.count(root)}))\n")
check("RB ship_plan over 400 rows of one target lists the archive root once (and a handful of folders), not "
      "once per row",
      lambda: _rb7["items"] == 400 and _rb7["root_listed"] == 1 and _rb7["listdir"] <= 10, json.dumps(_rb7))
_rb8 = probe(RB7.env, _RB_CAPTURE +
    "saves, orig_save = [0], m.State.save_ledger\n"
    "def counting(self):\n"
    "    saves[0] += 1\n"
    "    return orig_save(self)\n"
    "m.State.save_ledger = counting\n"
    "st = m.State()\n"
    "with _Cap() as buf:\n"
    "    ok = m.run_ship(st)\n"
    "during = saves[0]\n"
    "led = json.load(open(st.ledger_path)); bak = json.load(open(st.ledger_path + '.bak'))\n"
    "shipped = sum(1 for e in led['files'].values() if e.get('archiveLocation'))\n"
    "bak_shipped = sum(1 for e in bak['files'].values() if e.get('archiveLocation'))\n"
    "st.ledger['rbMarker'] = 1; st.save_ledger(); st.ledger['rbMarker'] = 2; st.save_ledger()\n"
    "bak2 = json.load(open(st.ledger_path + '.bak')); led2 = json.load(open(st.ledger_path))\n"
    "print(json.dumps({'ok': ok, 'shipped': shipped, 'saves': during, 'bak_shipped': bak_shipped,\n"
    "                  'bak_marker': bak2.get('rbMarker'), 'led_marker': led2.get('rbMarker'), 'tail': buf.getvalue()[-200:]}))\n")
check("RB a 400-file ship saves the ledger at most once a minute plus once at the end (not every 50 files)",
      lambda: _rb8["ok"] is True and _rb8["shipped"] == 400 and 1 <= _rb8["saves"] <= 2, json.dumps(_rb8)[:500])
check("RB ...and the .bak is taken once per run: it holds the ledger as the run found it, and later saves in "
      "the same run leave it alone",
      lambda: _rb8["bak_shipped"] == 0 and _rb8["bak_marker"] is None and _rb8["led_marker"] == 2, json.dumps(_rb8)[:500])

# ── 9. the sweep finds a frame whose name is spelled NFD on disk ────────────
RB9 = teh.Env("RB9", asiair=False, seestar=True)
_rb9_nfc = _rbud.normalize("NFC", "Caf\u00e9 (M 1)")
_rb9_nfd = _rbud.normalize("NFD", _rb9_nfc)
_rb9_data = b"an NFD-named frame on the archive"
_rb_put(os.path.join(RB9.archive, "S30P", _rb9_nfd, f"{_rb9_nfd}_sub Day 1", "20261001-210000.fit"), _rb9_data)
_rb9_rel = f"S30P\\{_rb9_nfc}\\{_rb9_nfc}_sub Day 1\\20261001-210000.fit"
os.makedirs(os.path.join(RB9.archive, "_verify", "mac"), exist_ok=True)
with open(os.path.join(RB9.archive, "_verify", "mac", "shipped.jsonl"), "w", encoding="utf-8") as f:
    f.write(json.dumps({"schema": "ship-row/1", "state": "shipped", "relpath": _rb9_rel, "size": len(_rb9_data),
                        "sha256": _rb_sha(_rb9_data), "machine": "Mac", "machineId": "mac", "shipId": "r9",
                        "at": (_rbdt.now(_rbtz.utc) - _rbtd(minutes=30)).isoformat(timespec="seconds")}) + "\n")
r = RB9.run("--sweep", extra_env=_RB_PCX)
_rb9_pc = os.path.join(RB9.archive, "_verify", "pc")
_rb9_ver = [json.loads(l) for l in open(os.path.join(_rb9_pc, "verified.jsonl"), encoding="utf-8") if l.strip()] \
    if os.path.isfile(os.path.join(_rb9_pc, "verified.jsonl")) else []
_rb9_prob = [json.loads(l) for l in open(os.path.join(_rb9_pc, "problems.jsonl"), encoding="utf-8") if l.strip()] \
    if os.path.isfile(os.path.join(_rb9_pc, "problems.jsonl")) else []
check("RB the sweep tries the row's spelling, NFC and NFD before calling a frame MISSING: a file stored "
      "decomposed is verified under the row's composed name",
      lambda: r.returncode == 0 and any(v.get("relpath") == _rb9_rel for v in _rb9_ver)
      and not any(p.get("problem") == "missing" for p in _rb9_prob) and _rb9_nfc != _rb9_nfd,
      r.stdout[-400:] + json.dumps(_rb9_prob)[:200])

# ── 10. a camera that stops answering while it is listed ────────────────────
RB10 = teh.Env("RB10", asiair=True)
RB10.add_light("Plan", "M 81", "0001")
RB10.add_light("Live", "M 82", "0001")
_rb10 = probe(RB10.env, _RB_CAPTURE +
    "orig, hits, cam = os.listdir, [0], m.ASIAIR_VOLUME\n"
    "def ld(p):\n"
    "    if str(p).startswith(cam):\n"
    "        hits[0] += 1\n"
    "        if hits[0] >= 2:\n"
    "            raise OSError(errno.EIO, 'Input/output error', str(p))\n"
    "    return orig(p)\n"
    "os.listdir = ld\n"
    "st = m.State()\n"
    "with _Cap() as buf:\n"
    "    m.run_scan_only(st)\n"
    "hits[0] = 0\n"
    "try:\n"
    "    m.scan_camera(st); msg = None\n"
    "except RuntimeError as e:\n"
    "    msg = str(e)\n"
    "os.listdir = orig\n"
    "print(json.dumps({'out': buf.getvalue(), 'msg': msg}))\n", before="import errno\n")
check("RB os.listdir raising EIO on the second camera folder: scan_camera refuses with 'the ASIAir stopped "
      "answering while it was being read (unplugged?)', run_scan_only prints 'NOT scanned' and ends cleanly, "
      "never 'Every frame is backed up'",
      lambda: "ASIAir NOT scanned" in _rb10["out"] and "stopped answering while it was being read" in (_rb10["msg"] or "")
      and "ASIAIR-SCAN|ATTENTION|1" in _rb10["out"] and "Every frame is backed up" not in _rb10["out"]
      and "first import backs everything up" not in _rb10["out"], json.dumps(_rb10)[:600])
_rb10s = probe(RB1.env,
    "orig, hits, mw = os.listdir, [0], os.path.join(m.seestar_volume(), 'MyWorks')\n"
    "def ld(p):\n"
    "    if str(p).startswith(mw):\n"
    "        hits[0] += 1\n"
    "        if hits[0] >= 2:\n"
    "            raise OSError(errno.EIO, 'Input/output error', str(p))\n"
    "    return orig(p)\n"
    "os.listdir = ld\n"
    "st = m.State()\n"
    "try:\n"
    "    m.scan_seestar(st); msg = None\n"
    "except RuntimeError as e:\n"
    "    msg = str(e)\n"
    "os.listdir = orig\n"
    "print(json.dumps({'msg': msg}))\n", before="import errno\n")
check("RB the same for a Seestar: 'the Seestar stopped answering while it was being read' (the refusal every "
      "scan path already handles)",
      lambda: "the Seestar stopped answering while it was being read" in (_rb10s.get("msg") or ""), json.dumps(_rb10s))

# ── 11. creation time without SetFile ───────────────────────────────────────
_rb11 = probe(RB10.env, _rb_code(
    "calls = []\n"
    "class R:\n"
    "    returncode = 0\n"
    "    stdout = '1700000000\\n'\n"
    "m.subprocess.run = lambda *a, **k: (calls.append(list(a[0])), R())[1]\n"
    "m.IS_MAC = True; m._SETFILE = None\n"
    "m.preserve_creation_time(@SRC@, @SRC@)\n"
    "none = len(calls)\n"
    "m._SETFILE = '/fake/bin/SetFile'\n"
    "m.preserve_creation_time(@SRC@, @SRC@)\n"
    "print(json.dumps({'none': none, 'last': calls[-1][0] if calls else None, 'date': calls[-1][2] if calls else None}))\n",
    SRC=os.path.join(RB10.cam, "Plan", "Light", "M 81", os.listdir(os.path.join(RB10.cam, "Plan", "Light", "M 81"))[0])))
check("RB preserve_creation_time runs no subprocess when SetFile is absent, and calls the SetFile it found once "
      "when present (birth time from os.stat where Python has it)",
      lambda: _rb11["none"] == 0 and _rb11["last"] == "/fake/bin/SetFile" and "/" in str(_rb11["date"]), json.dumps(_rb11))

# ── 12. the discard refusal over files the other computer holds ─────────────
RB12 = teh.Env("RB12", asiair=False, seestar=True)
RB12.env.update({"ASTRO_SHIP_FOLDER": "pc", "ASTRO_SHIP_LOG": "shipped-pc.jsonl", "ASTRO_MACHINE_ID": "pc"})
os.makedirs(os.path.join(RB12.archive, "S30P"), exist_ok=True)
os.makedirs(os.path.join(RB12.archive, "_verify", "mac"), exist_ok=True)
_rb12_subs = [RB12.add_seestar_sub("M 42", f"20261001-21{i}000") for i in (0, 1)]
_rb12_files = {_rb_rel(p, RB12.svol): {"filename": os.path.basename(p), "size": os.path.getsize(p), "sha256": "a" * 64,
                                       "origin": "import", "verifiedAtImport": True, "archiveVerifiedAt": "2026-10-05T030000",
                                       "device": "seestar", "camera": "ZWO Seestar S30 Pro", "target": "M 42", "sourceType": "sub"}
               for p in _rb12_subs}
with open(os.path.join(RB12.archive, "_verify", "mac", "ledger-snapshot.json"), "w", encoding="utf-8") as f:
    json.dump({"schema": "ledger-snapshot/1", "machine": "Mac", "machineId": "mac", "machineUid": "mac-uid",
               "at": _rbdt.now(_rbtz.utc).isoformat(timespec="seconds"), "files": _rb12_files, "calibration": {},
               "library": {}, "discarded": {}, "customNames": {}, "skiplist": [], "equipment": {}}, f)
_rb12 = probe(RB12.env, _RB_CAPTURE +
    "st = m.State(); st.new_ledger(); st.save_ledger()\n"
    "rec = m.other_record(); orig = rec.backed_up\n"
    "def bu(rel, size, camera=None):\n"
    "    h = orig(rel, size, camera)\n"
    "    if h and sys._getframe(1).f_code.co_name == 'run_discard':\n"
    "        p = os.path.join(m.seestar_volume(), rel)        # gone between the look and the message\n"
    "        if os.path.exists(p):\n"
    "            os.remove(p)\n"
    "    return h\n"
    "rec.backed_up = bu\n"
    "with _Cap() as buf:\n"
    "    try:\n"
    "        res = m.run_discard(st, 'M 42')\n"
    "    except Exception as e:\n"
    "        res = 'CRASH ' + repr(e)\n"
    "print(json.dumps({'res': res, 'refused': 'clear it from the Mac' in buf.getvalue(), 'tail': buf.getvalue()[-300:]}))\n")
check("RB the discard refusal ('clear it from the Mac') still prints when a judged file vanished between the "
      "look and the message: sizes come from the dict, never a fresh getsize in the message",
      lambda: _rb12["res"] == "refused" and _rb12["refused"] is True, json.dumps(_rb12)[:600])

# ── 13. the SAFE gate: a file that cannot be stat'ed is unproven ─────────────
RB13 = teh.Env("RB13", asiair=False, seestar=True)
_rb13_s20 = RB13.add_seestar_stack("M 42", 20, "20261001-213000")
_rb13_s40 = RB13.add_seestar_stack("M 42", 40, "20261001-214000")
_rb13 = probe(RB13.env, _rb_code(
    "st = st_ = m.State(); st.new_ledger(); vol = m.seestar_volume()\n"
    "p40, p20 = @P40@, @P20@\n"
    "s40 = os.stat(p40)\n"
    "st.add_file(m._rel(p40, vol), filename=os.path.basename(p40), size=s40.st_size, sha256='0' * 64, origin='import',\n"
    "            device='seestar', camera='ZWO Seestar S30 Pro', target='M 42', sourceType='stack', verifiedAtImport=True,\n"
    "            cameraMtime=s40.st_mtime)\n"
    "orig_walk, n = os.walk, [0]\n"
    "def w(d, **k):\n"
    "    items = list(orig_walk(d, **k)); n[0] += 1\n"
    "    if n[0] == 2 and os.path.exists(p20):\n"
    "        os.remove(p20)                 # listed, then gone before its stat\n"
    "    yield from items\n"
    "os.walk = w\n"
    "un, _b = m._seestar_unproven_files(st, vol, [os.path.dirname(p20)], exempt_superseded=True, camera='ZWO Seestar S30 Pro')\n"
    "os.walk = orig_walk\n"
    "print(json.dumps({'unproven': un}))\n", P40=_rb13_s40, P20=_rb13_s20))
check("RB a stack listed by the walk but gone before its stat is UNPROVEN at once, even though a verified later "
      "stack would have made it 'superseded'",
      lambda: _rb13.get("unproven") == [os.path.basename(_rb13_s20)], json.dumps(_rb13))

# ── 14. a stale lock ─────────────────────────────────────────────────────────
_rb14 = probe(RB10.env, _RB_CAPTURE +
    "from datetime import datetime, timedelta\n"
    "os.makedirs(m.STATE_DIR, exist_ok=True)\n"
    "def lock(age_days):\n"
    "    with open(m.LOCK_PATH, 'w') as f:\n"
    "        json.dump({'pid': os.getpid(), 'started': (datetime.now() - timedelta(days=age_days)).strftime('%Y-%m-%dT%H%M%S'),\n"
    "                   'what': 'import'}, f)\n"
    "lock(2)\n"
    "with _Cap() as buf:\n"
    "    old = m.acquire_lock('ship')\n"
    "rec = json.load(open(m.LOCK_PATH)); said = 'Stale lock' in buf.getvalue()\n"
    "m.release_lock(); lock(0)\n"
    "with _Cap() as buf:\n"
    "    fresh = m.acquire_lock('ship')\n"
    "m.release_lock()\n"
    "print(json.dumps({'old': old, 'said': said, 'what': rec.get('what'), 'host': bool(rec.get('host')), 'fresh': fresh}))\n")
check("RB a lock whose pid is alive but whose 'started' is two days old is stale (taken, 'Stale lock' said), the "
      "new lock names what holds it and the host; a fresh live lock is still refused",
      lambda: _rb14["old"] is True and _rb14["said"] is True and _rb14["what"] == "ship" and _rb14["host"] is True
      and _rb14["fresh"] is False, json.dumps(_rb14))

# ── 15. seestar_volume() from a 1.5 s cache ──────────────────────────────────
_rb15 = probe(RB10.env,
    "calls, orig = [0], m._volumes_named_seestar\n"
    "def counting():\n"
    "    calls[0] += 1\n"
    "    return orig()\n"
    "m._volumes_named_seestar = counting\n"
    "for _ in range(10):\n"
    "    m.seestar_volume()\n"
    "a = calls[0]\n"
    "m.seestar_volume(force=True)\n"
    "print(json.dumps({'cached': a, 'forced': calls[0]}))\n")
check("RB ten seestar_volume() calls within a second look at the volumes once; force=True looks again",
      lambda: _rb15 == {"cached": 1, "forced": 2}, json.dumps(_rb15))

# ── 16. long names and Windows' long paths ──────────────────────────────────
_rb16 = probe(RB10.env,
    "cut = m.clean_target_name('A' * 100)\n"
    "m.IS_WINDOWS = False\n"      # the 'off Windows' half, on every OS (the PC run of 1.8.0 hit this)
    "same = m._win_long('/tmp/' + 'y' * 300)\n"
    "m.IS_WINDOWS = True\n"
    "win = m._win_long('C:\\\\' + 'x' * 300 + '\\\\f.fit'); short = m._win_long('C:\\\\short\\\\f.fit')\n"
    "print(json.dumps({'cut': len(cut or ''), 'same': same == '/tmp/' + 'y' * 300, 'win': win[:4], 'short': short}))\n")
check("RB clean_target_name caps a 100-character name at 80; _win_long leaves a path alone off Windows",
      lambda: _rb16["cut"] == 80 and _rb16["same"] is True, json.dumps(_rb16))
if os.name == "nt":
    check("RB _win_long prefixes a 300-character Windows path with \\\\?\\ and leaves a short one alone",
          lambda: _rb16["win"] == "\\\\?\\" and _rb16["short"] == "C:\\short\\f.fit", json.dumps(_rb16))
else:
    skip("RB _win_long prefixes a 300-character Windows path with \\\\?\\ (Windows only)")

# ── Chain SF, 1.10.4: the roof file where Starfront keeps it, and the pull's statistics ──
print("\n── Chain SF, 1.10.4: this building's roof file and no other; the pull's statistics ──")

def sfq_roof(e, building, text, when=None, name="RoofStatusFile.txt"):
    """A roof file laid out as the real share lays one out (seen 16 Nov 2026):
    roof/building-<n>/RoofStatusFile.txt, written at `when` (UTC, (y, mo, d, h, mi))."""
    d = os.path.join(e.roof, "roof", f"building-{building}")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if when:
        t = _sfdt(*when, tzinfo=_sftz.utc).timestamp()
        os.utime(path, (t, t))
    return path

def _sfq_sz(n):
    """The statistics' sizes, worked out again here (1 GB = 1,000,000,000 bytes, as the scan counts)."""
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"

def _sfq_dur(sec):
    if sec < 90:
        return f"{sec:.0f} s"
    mins = int(round(sec / 60.0))
    return f"{mins} min" if mins < 60 else f"{mins // 60} h {mins % 60:02d} min"

SFQ = sfp_env("SFQ")
SFQ.env.update({"STARFRONT_WORKERS": "3", "ASTRO_TEST_UNBUFFERED": "1"})
_sfq_subs = [sfp_sub(SFQ, "M 45_mosaic", f"20261105-21{i:02d}00") for i in range(6)]
_sfq_bytes = sum(os.path.getsize(p) for p in _sfq_subs)
_sfq_size = _sfq_sz(_sfq_bytes)
for _b in (1, 16, 2):
    sfq_roof(SFQ, _b, "Roof Status: OPEN\n", (2026, 11, 7, 17, 59))
_sfq_mine = sfq_roof(SFQ, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 12, 0))
_q1 = probe(SFQ.env, f"r = m.read_roof(now={SFP_DAY})\nclosed = m._SF_ROOF_LAST.closed\n"
                     f"h = m.sf_roof_closed_hours(r, {SFP_DAY}, m.sf_zone(), rows=m.sf_roof_log())\n"
                     "print(json.dumps({'r': r, 'closed': closed, 'h': h}))\n")
check("SF3 the roof file is this building's own: roof/building-15/RoofStatusFile.txt (the layout on Starfront's "
      "share). Three other buildings' files say OPEN and are newer; building 15's says CLOSED and is the one "
      "read, read only and closed at once",
      lambda: os.path.normpath(_q1["r"]["file"]) == os.path.normpath(_sfq_mine) and _q1["r"]["state"] == "closed"
      and _q1["closed"] is True, json.dumps(_q1)[:600])
check("SF3 a roof file with no time in its text is dated by when the file itself was last written (Starfront "
      "writes it when the roof moves): the reading's fileTime and 'since' are that time, the roof log keeps it, "
      "and a first closed reading written 6 hours ago counts as closed for 6 hours",
      lambda: _q1["r"]["fileTime"] == "2026-11-07T12:00:00+00:00" and _q1["r"]["since"] == "2026-11-07T12:00:00+00:00"
      and _q1["h"] == 6
      and json.loads(open(os.path.join(SFQ.state, "starfront-roof.jsonl"), encoding="utf-8").read().splitlines()[-1])["fileTime"]
      == "2026-11-07T12:00:00+00:00", json.dumps(_q1)[:600])
_q2 = probe({**SFQ.env, "STARFRONT_BUILDING": "9"}, f"r = m.read_roof(now={SFP_DAY})\nprint(json.dumps(r))\n")
_q3 = probe({**SFQ.env, "STARFRONT_BUILDING": "16"}, f"r = m.read_roof(now={SFP_DAY})\nprint(json.dumps(r))\n")
check("SF3 another building's roof is NEVER read in place of this one's: with building folders there and none "
      "for this building (STARFRONT_BUILDING=9) there is no roof file, the state is unknown and the reason says "
      "so; STARFRONT_BUILDING=16 reads building 16's (open)",
      lambda: _q2["file"] is None and _q2["state"] == "unknown" and "no folder for building 9" in _q2["why"]
      and "building-16" in _q3["file"] and _q3["state"] == "open", json.dumps([_q2, _q3])[:700])
_q4dir = os.path.join(SFQ.root, "roof-other")
os.makedirs(os.path.join(_q4dir, "roof", "Building_15"))
os.makedirs(os.path.join(_q4dir, "roof", "building-16"))
with open(os.path.join(_q4dir, "roof", "building-16", "RoofStatusFile.txt"), "w") as f:
    f.write("Roof Status: OPEN\n")
with open(os.path.join(_q4dir, "roof", "Building_15", "status-old.txt"), "w") as f:
    f.write("roof=open\n")
os.utime(os.path.join(_q4dir, "roof", "Building_15", "status-old.txt"), (1794000000, 1794000000))
with open(os.path.join(_q4dir, "roof", "Building_15", "status.txt"), "w") as f:
    f.write("roof=closed\n")
_q4 = probe({**SFQ.env, "STARFRONT_ROOF_SHARE": _q4dir}, f"r = m.read_roof(now={SFP_DAY})\nprint(json.dumps(r))\n")
os.remove(os.path.join(_q4dir, "roof", "Building_15", "status.txt"))
os.remove(os.path.join(_q4dir, "roof", "Building_15", "status-old.txt"))
_q5 = probe({**SFQ.env, "STARFRONT_ROOF_SHARE": _q4dir}, f"r = m.read_roof(now={SFP_DAY})\nprint(json.dumps(r))\n")
check("SF3 inside this building's folder the file named RoofStatusFile.txt is taken; when that name is not there "
      "the newest file in that folder is (never one from another building's folder), and an empty folder is 'no "
      "file under <this building's folder>'",
      lambda: os.path.basename(_q4["file"]) == "status.txt" and _q4["state"] == "closed"
      and _q5["file"] is None and "no file under" in _q5["why"] and "Building_15" in _q5["why"],
      json.dumps([_q4, _q5])[:700])
_q6 = probe(SFQ.env,
    "tz = m.sf_zone(); now = m.datetime(2026, 11, 7, 18, 0, tzinfo=m.timezone.utc)\n"
    "def row(h, mi, state, ft):\n"
    "    return {'at': m._utc_iso(m.datetime(2026, 11, 7, h, mi, tzinfo=m.timezone.utc)), 'state': state, 'raw': 'Roof Status: ' + state.upper(), 'fileTime': ft}\n"
    "def hours(rows):\n"
    "    r = rows[-1]; return m.sf_roof_closed_hours(r, now, tz, rows=rows)\n"
    "w = lambda t: (lambda d: d.isoformat() if d else None)(m.sf_parse_when(t, tz, now))\n"
    "res = {\n"
    " 'stable': hours([row(13, 0, 'closed', '2026-11-07T12:30:00+00:00'), row(18, 0, 'closed', '2026-11-07T12:30:00+00:00')]),\n"
    " 'refreshed': hours([row(13, 0, 'closed', '2026-11-07T13:00:00+00:00'), row(18, 0, 'closed', '2026-11-07T18:00:00+00:00')]),\n"
    " 'reopened': hours([row(12, 0, 'closed', '2026-11-07T09:00:00+00:00'), row(16, 0, 'open', '2026-11-07T15:50:00+00:00'), row(18, 0, 'closed', '2026-11-07T17:30:00+00:00')]),\n"
    " 'us': w('11/07/2026 06:30:00 AM'), 'usPm': w('11/6/2026 11:15 PM'), 'usNoon': w('11/06/2026 12:05:00 PM'),\n"
    " 'isoAm': w('2026-11-07 06:30:00 AM'), 'bad': w('13/45/2026 06:30:00 AM'), 'badHour': w('11/07/2026 14:30:00 PM'),\n"
    " 'line1': m.sf_parse_roof('11/07/2026 06:30:00 AM Roof Status: CLOSED'),\n"
    " 'line2': m.sf_parse_roof('2026-11-07 06:30:00 Roof Status: OPEN\\n'),\n"
    " 'line3': m.sf_parse_roof('Roof Status: CLOSED')}\n"
    "print(json.dumps(res))\n")
check("SF3 'closed for how long' with the file's own date: a date that stays the same between closed readings is "
      "the time of the change (5.5 h); one that moves while the roof stays closed is only a refresh and the "
      "readings decide (5 h); a roof seen open in between starts again from the new file date (0.5 h)",
      lambda: _q6["stable"] == 5.5 and _q6["refreshed"] == 5 and _q6["reopened"] == 0.5, json.dumps(_q6))
check("SF3 a time written in the roof file's line is found and read: month first with AM or PM ('11/07/2026 "
      "06:30:00 AM' is 06:30 at the site, 12:30 UTC; 11:15 PM; 12:05 PM is just after noon), or year first; a "
      "date that cannot be one is no time; the state is read from the same line",
      lambda: _q6["us"] == "2026-11-07T12:30:00+00:00" and _q6["usPm"] == "2026-11-07T05:15:00+00:00"
      and _q6["usNoon"] == "2026-11-06T18:05:00+00:00" and _q6["isoAm"] == "2026-11-07T12:30:00+00:00"
      and _q6["bad"] is None and _q6["badHour"] is None
      and _q6["line1"] == ["closed", "11/07/2026 06:30:00 AM"] and _q6["line2"] == ["open", "2026-11-07 06:30:00"]
      and _q6["line3"] == ["closed", None], json.dumps(_q6))

# the pull's guards against the real layout
_qs = SFQ.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_qd0 = SFQ.run("--starfront-pull", "M 45_mosaic", "--dry-run", extra_env=SFP_DAY_ENV)
sfq_roof(SFQ, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 17, 30))
os.remove(os.path.join(SFQ.state, "starfront-roof.jsonl"))
_qd2 = sfp_pull(SFQ, "M 45_mosaic", dry_run=True)
sfq_roof(SFQ, 15, "Roof Status: OPEN\n", (2026, 11, 7, 12, 0))
_qd3 = sfp_pull(SFQ, "M 45_mosaic", dry_run=True)
sfq_roof(SFQ, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 12, 0))
os.remove(os.path.join(SFQ.state, "starfront-roof.jsonl"))
check("SF3 the pull's roof guard reads the real layout: with building 15's file saying CLOSED and written 6 hours "
      "ago a dry run passes every guard (other buildings open change nothing); written half an hour ago it is "
      "refused ('closed for 0.5 h'); saying OPEN it is refused ('roof is open')",
      lambda: _qd0.returncode == 0 and "Dry run: every guard passed" in _qd0.stdout
      and _qd2["ok"] is False and "closed for 0.5 h" in _qd2["reason"]
      and _qd3["ok"] is False and "roof is open" in _qd3["reason"],
      _qd0.stdout + _qd0.stderr + json.dumps([_qd2, _qd3])[:600])

# ── the statistics ──
_qu = probe(SFQ.env,
    "st = m.sf_stats_new('Copying', 865, 17_240_000_000)\n"
    "st['t0'] = 1000.0; st['samples'] = m.deque([(1540.0, 1_800_000_000)]); st['moved'] = 2_000_000_000\n"
    "st['doneFiles'] = 120; st['doneBytes'] = 1_900_000_000\n"
    "print(json.dumps({'size': [m.sf_size(n) for n in (37_000, 15_800_000, 17_240_000_000, 0)],\n"
    " 'dur': [m.sf_duration(n) for n in (42, 89, 90, 720, 3599, 5220, 86400)],\n"
    " 'speed': [m.sf_speed(n) for n in (3_300_000, 450_000, 0)],\n"
    " 'line': m.sf_stats_text(st, drops=1, now=1600.0), 'line0': m.sf_stats_text(m.sf_stats_new('Copying', 3, 300), now=m.time.monotonic())}))\n")
check("SF3 the statistics' words: sizes in the scan's units ('37 KB', '15.8 MB', '17.24 GB'), times as '42 s', "
      "'12 min', '1 h 27 min', speeds as '3.3 MB/s' (two decimals under one), and the progress line says files, "
      "bytes, per cent, the speed over the last minute and since the start, the time left at the present speed, "
      "and the link drops so far",
      lambda: _qu["size"] == ["37 KB", "15.8 MB", "17.24 GB", "0 KB"]
      and _qu["dur"] == ["42 s", "89 s", "2 min", "12 min", "1 h 00 min", "1 h 27 min", "24 h 00 min"]
      and _qu["speed"] == ["3.3 MB/s", "0.45 MB/s", "0.00 MB/s"]
      and _qu["line"] == ("Copying: 120 of 865 files · 1.90 GB of 17.24 GB (11%) · 3.3 MB/s now, 3.3 MB/s average · "
                          "about 1 h 17 min left · 1 link drop")
      and "0 of 3 files" in _qu["line0"] and "time left not known yet" in _qu["line0"] and "0 link drops" in _qu["line0"],
      json.dumps(_qu))
check("SF3 a dry run says there is no estimate before the first timed pull, and gives the project's size in the "
      "scan's units (1 GB = 1,000,000,000 bytes), so the scan, the dry run and the statistics say one number",
      lambda: "no pull has been timed yet" in _qd0.stdout
      and f"6 files to bring home ({_sfq_size}, 1 night)" in _qd0.stdout, _qd0.stdout)
_SFQ_EV = {**SFP_DAY_ENV, "ASTRO_TEST_SF_STATS_EVERY": "0", "ASTRO_TEST_SF_SLOW_MS": "40"}
_qp = SFQ.run("--starfront-pull", "M 45_mosaic", extra_env=_SFQ_EV)
_qlog = [json.loads(ln) for ln in open(os.path.join(SFQ.state, "starfront-pulls.jsonl"), encoding="utf-8")]
_qlines = [ln.strip() for ln in _qp.stdout.splitlines()]
_qprog = [ln for ln in _qlines if ln.startswith("Copying: ")]
_qblock = _qlines[_qlines.index("▸ Copy statistics for M 45_mosaic") + 1:] if "▸ Copy statistics for M 45_mosaic" in _qlines else []
_qrow = {ln.split("   ", 1)[0].strip(): ln.split("   ", 1)[1].strip() for ln in _qblock[:9] if "   " in ln}
check("SF3 while a pull copies, progress lines say how far and how fast ('Copying: n of 6 files · … MB/s now, … "
      "average · … · 0 link drops'); they never repeat, the count never goes down, and the last one says 6 of 6 "
      "files (100%); the second read of the source has its own ('Reading again: …')",
      lambda: _qp.returncode == 0 and len(_qprog) >= 2 and len(set(_qprog)) == len(_qprog)
      and all(re.fullmatch(r"Copying: \d of 6 files · .+ of .+ \(\d+%\) · [\d.]+ MB/s now, [\d.]+ MB/s average · .+ · 0 link drops", ln) for ln in _qprog)
      and [int(ln.split()[1]) for ln in _qprog] == sorted(int(ln.split()[1]) for ln in _qprog)
      and _qprog[-1].startswith("Copying: 6 of 6 files") and "(100%)" in _qprog[-1] and "· done ·" in _qprog[-1]
      and any(ln.startswith("Reading again: 6 of 6 files") for ln in _qlines),
      _qp.stdout[-2500:] + _qp.stderr)
check("SF3 at the end the pull prints its statistics, the last thing before its closing line: what was copied "
      "(files, size, time), the speed and how many at once, what was already home, that every copy was read "
      "back twice, the source check (files, time, all matched), link drops, problems, the dark library and the "
      "whole run with its start and finish on this computer's clock",
      lambda: list(_qrow) == ["Copied", "Speed", "Already home", "Checked here", "Source check", "Link drops", "Problems",
                              "Dark library", "Whole run"]
      and _qrow["Copied"].startswith(f"6 files, {_sfq_size}, in ") and "on average" in _qrow["Speed"]
      and "at once" in _qrow["Speed"] and _qrow["Already home"] == "0 files, not copied again"
      and _qrow["Checked here"] == "6 copies read back twice on this computer and matched"
      and _qrow["Source check"].startswith(f"6 files ({_sfq_size}) read again from the telescope in ")
      and _qrow["Source check"].endswith(": all matched") and _qrow["Link drops"] == "none" and _qrow["Problems"] == "none"
      and _qrow["Dark library"].startswith("3 files copied (") and _qrow["Dark library"].endswith("0 already here")
      and re.fullmatch(r".+, \d\d:\d\d to \d\d:\d\d on this computer's clock", _qrow["Whole run"])
      and _qlines[-1].startswith("✓ M 45_mosaic pulled and verified"),
      "\n".join(_qlines[-16:]))
check("SF3 the same numbers are kept: one row in starfront-pulls.jsonl (the state folder) and 'pullStats' on the "
      "project in the status file, with the copy's files, bytes, seconds and bytes a second, the source check's, "
      "the drops, the workers and the most copies at once (never more than STARFRONT_WORKERS)",
      lambda: len(_qlog) == 1 and _qlog[0]["project"] == "M 45_mosaic" and _qlog[0]["copy"]["files"] == 6
      and _qlog[0]["copy"]["of"] == 6 and _qlog[0]["copy"]["bytes"] == _sfq_bytes and _qlog[0]["copy"]["movedBytes"] == _sfq_bytes
      and _qlog[0]["copy"]["seconds"] > 0 and _qlog[0]["copy"]["bytesPerSecond"] > 0 and _qlog[0]["copy"]["drops"] == 0
      and _qlog[0]["sourceCheck"]["files"] == 6 and _qlog[0]["sourceCheck"]["bytes"] == _sfq_bytes
      and _qlog[0]["sourceCheck"]["proven"] == 6 and _qlog[0]["sourceCheck"]["mismatch"] == 0
      and _qlog[0]["sourceCheck"]["read"] == "unbuffered"
      and _qlog[0]["workers"] == 3 and 1 <= _qlog[0]["maxActive"] <= 3 and _qlog[0]["alreadyHome"] == 0
      and _qlog[0]["problems"] == 0 and _qlog[0]["stopped"] is False and _qlog[0]["dark"]["copied"] == 3
      and sfp_status(SFQ)["projects"]["M 45_mosaic"]["pullStats"] == _qlog[0],
      json.dumps(_qlog)[:1500])
_qp2 = SFQ.run("--starfront-pull", "M 45_mosaic", extra_env=_SFQ_EV)
check("SF3 a pull with nothing to bring and nothing to prove prints no statistics and adds no row (there is "
      "nothing to time)",
      lambda: _qp2.returncode == 0 and "everything on the telescope is already home" in _qp2.stdout
      and "Copy statistics" not in _qp2.stdout and "Copying: " not in _qp2.stdout
      and len(open(os.path.join(SFQ.state, "starfront-pulls.jsonl"), encoding="utf-8").read().splitlines()) == 1,
      _qp2.stdout + _qp2.stderr)
# a second project: a drop that recovers, then one that stops the pull, then the source check alone
for i in range(4):
    sfp_sub(SFQ, "M 33", f"20261105-22{i:02d}00")
    sfp_sub(SFQ, "M 81", f"20261105-23{i:02d}00")
SFQ.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_qp3 = SFQ.run("--starfront-pull", "M 33", extra_env={**_SFQ_EV, **_SFR_FAST, "ASTRO_TEST_SF_DROP": "220100:1"})
_qp4 = SFQ.run("--starfront-pull", "M 81", extra_env={**_SFQ_EV, **_SFR_FAST, "ASTRO_TEST_SF_DROP": "230100"})
_qlog2 = [json.loads(ln) for ln in open(os.path.join(SFQ.state, "starfront-pulls.jsonl"), encoding="utf-8")]
check("SF3 link drops are counted: a file that dropped once and came home on the next try gives 'Link drops   1, "
      "each recovered on another try' (and 1 in the kept row); a pull that stopped on a fourth drop still prints "
      "its statistics, headed '(stopped part way)', with 3 of 4 files copied ('1 of 4 did not come') and 'the "
      "pull stopped on the last', before its closing sentence",
      lambda: _qp3.returncode == 0 and re.search(r"Link drops\s+1, each recovered on another try", _qp3.stdout)
      and _qlog2[1]["project"] == "M 33" and _qlog2[1]["copy"]["drops"] == 1 and _qlog2[1]["copy"]["files"] == 4
      and _qp4.returncode == 1 and "▸ Copy statistics for M 81 (stopped part way)" in _qp4.stdout
      and re.search(r"Copied\s+3 files, .+ \(1 of 4 did not come\)", _qp4.stdout)
      and re.search(r"Link drops\s+4, the pull stopped on the last", _qp4.stdout)
      and _qlog2[2]["project"] == "M 81" and _qlog2[2]["stopped"] is True and _qlog2[2]["copy"]["files"] == 3
      and _qlog2[2]["copy"]["of"] == 4 and _qlog2[2]["sourceCheck"] is None
      and "M 81: the pull stopped part way. 3 of 4 files are home and recorded." in _qp4.stderr,
      _qp3.stdout[-1200:] + _qp4.stdout[-1500:] + _qp4.stderr)
_qp5 = SFQ.run("--starfront-pull", "M 81", "--rehash-only", extra_env=_SFQ_EV)
_qlog3 = [json.loads(ln) for ln in open(os.path.join(SFQ.state, "starfront-pulls.jsonl"), encoding="utf-8")]
check("SF3 --rehash-only prints the statistics of the source check alone ('Copy statistics for M 81 (the source "
      "check only)': files, size, time, speed, all matched) and keeps a row marked rehashOnly with no copy part",
      lambda: "▸ Copy statistics for M 81 (the source check only)" in _qp5.stdout
      and re.search(r"Source check\s+3 files \(.+\) read again from the telescope in .+: all matched", _qp5.stdout)
      and not re.search(r"^\s+Copied\s", _qp5.stdout, re.M)
      and len(_qlog3) == 4 and _qlog3[3]["rehashOnly"] is True and _qlog3[3]["copy"] is None
      and _qlog3[3]["sourceCheck"]["files"] == 3 and _qlog3[3]["sourceCheck"]["proven"] == 3,
      _qp5.stdout + _qp5.stderr)
with open(os.path.join(SFQ.state, "starfront-pulls.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps({"project": "M 42_mosaic", "copy": {"bytesPerSecond": 3_300_000, "seconds": 5220.0},
                        "sourceCheck": {"bytesPerSecond": 6_600_000, "seconds": 2610.0}}) + "\n")
    f.write("not json at all\n")
for i in range(3):
    sfp_sub(SFQ, "M 101", f"20261106-01{i:02d}00")
SFQ.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_qd10 = SFQ.run("--starfront-pull", "M 101", "--dry-run", extra_env=SFP_DAY_ENV)
_sfq_m101 = sum(os.path.getsize(os.path.join(SFQ.mw, "M 101_sub", f)) for f in os.listdir(os.path.join(SFQ.mw, "M 101_sub")))
check("SF3 once a pull has been timed (a copy and a source check of a minute or more; the tests' own split-second "
      "pulls do not count, and a broken row in the log is skipped), a dry run gives an estimate from those speeds: "
      "'at the last pull's speed (3.3 MB/s) the copy would take about …, and the second read of the source about … more'",
      lambda: _qd10.returncode == 0
      and (f"at the last pull's speed (3.3 MB/s) the copy would take about {_sfq_dur(_sfq_m101 / 3_300_000)}, and the "
           f"second read of the source about {_sfq_dur(_sfq_m101 / 6_600_000)} more") in _qd10.stdout
      and "no pull has been timed yet" not in _qd10.stdout, _qd10.stdout + _qd10.stderr)

# ── Chain SF, 1.10.5: every project in one go, and a pull that stops when night falls or the roof opens ──
print("\n── Chain SF, 1.10.5: --starfront-pull all; a pull stops cleanly at nightfall or when the roof opens ──")
SFU = sfp_env("SFU")
SFU.env.update({"STARFRONT_WORKERS": "3", "ASTRO_TEST_UNBUFFERED": "1"})
for i in range(4):
    sfp_sub(SFU, "M 31", f"20261105-21{i:02d}00")
for i in range(2):
    sfp_sub(SFU, "M 33", f"20261105-22{i:02d}00")
for i in range(6):
    sfp_sub(SFU, "NGC 7000", f"20261105-23{i:02d}00")
sf_fits(os.path.join(SFU.mw, "M 42", "Stacked_12_M 42_30.0s_IRCUT_20261106-230000.fit"), dateobs="2026-11-07T05:00:00")
sfq_roof(SFU, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 12, 0))
_ua0 = SFU.run("--starfront-pull", "all", "--dry-run", extra_env=SFP_DAY_ENV)
SFU.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_usz = {pr: sum(os.path.getsize(os.path.join(SFU.mw, pr + "_sub", f)) for f in os.listdir(os.path.join(SFU.mw, pr + "_sub")))
        for pr in ("M 31", "M 33", "NGC 7000")}
_ua1 = SFU.run("--starfront-pull", "ALL", "--dry-run", extra_env=SFP_DAY_ENV)
_uw = probe(SFU.env, "import shutil\na = m.sf_pull_wants_all('all'), m.sf_pull_wants_all(' All '), m.sf_pull_wants_all('M 31'), m.sf_pull_wants_all('')\n"
                     "p = m.sf_state_path(m.SF_LAST_SCAN_FILE); keep = open(p, encoding='utf-8').read()\n"
                     "d = json.loads(keep); d['projects'].append(dict(d['projects'][0], name='All')); open(p, 'w', encoding='utf-8').write(json.dumps(d))\n"
                     "b = m.sf_pull_wants_all('all')\nopen(p, 'w', encoding='utf-8').write(keep)\nprint(json.dumps([a, b]))\n")
check("SF4 '--starfront-pull all' needs a scan to take the projects from: with none it is refused ('Run a scan "
      "first'); the word is taken in any case ('ALL'), and not when the telescope really holds a project called All",
      lambda: _ua0.returncode == 1 and "Pull refused: there is no scan to take the projects from" in _ua0.stderr
      and _uw == [[True, True, False, False], False], _ua0.stderr + json.dumps(_uw))
check("SF4 '--starfront-pull all --dry-run' goes through every project of the last scan that has saved subs, the "
      "smallest first (M 33, M 31, NGC 7000), leaves the stacks-only folder out and says so, runs each project's "
      "own dry run with every guard, and ends with one line per project and the total to bring home (12 files); "
      "nothing is copied and no push goes out",
      lambda: _ua1.returncode == 0
      and "▸ All projects, smallest first: M 33, M 31, NGC 7000 (from the scan of 2026-11-07 18:00 UTC). Left out, no saved subs: M 42." in _ua1.stdout
      and [ln for ln in _ua1.stdout.splitlines() if ln.startswith("▸ Project ")]
      == ["▸ Project 1 of 3: M 33", "▸ Project 2 of 3: M 31", "▸ Project 3 of 3: NGC 7000"]
      and _ua1.stdout.count("Dry run: every guard passed") == 3
      and "▸ All projects, dry run: 3 of 3 passed every guard." in _ua1.stdout
      and re.search(r"M 33\s+2 files, %s to bring home; 0 already home" % re.escape(_sfq_sz(_usz["M 33"])), _ua1.stdout)
      and re.search(r"NGC 7000\s+6 files, %s to bring home; 0 already home" % re.escape(_sfq_sz(_usz["NGC 7000"])), _ua1.stdout)
      and re.search(r"Together\s+12 files, %s to bring home" % re.escape(_sfq_sz(sum(_usz.values()))), _ua1.stdout)
      and not os.path.exists(SFU.sfdest) and not teh.os_calls(SFU.root, "push"),
      _ua1.stdout + _ua1.stderr)
_ua2 = SFU.run("--starfront-pull", "all", extra_env={**SFP_DAY_ENV, **_SFR_FAST, "ASTRO_TEST_SF_DROP": "210100"})
_ua2rows = [r for r in SFU.ledger()["files"].values() if r.get("camera") == SFP_CAM]
_ua2push = [c["text"] for c in teh.os_calls(SFU.root, "push")]
check("SF4 the series stops at the first project that does not come through clean: M 33 is pulled and verified, "
      "M 31 stops part way (a file's link dropped four times), and NGC 7000 is NOT started (no row, no folder); "
      "exit 1; the summary says 1 of 3, where it stopped, a line per project ('not started' for the third) and "
      "what was copied together; one push says so",
      lambda: _ua2.returncode == 1 and "▸ All projects: 1 of 3 home and clean; stopped at M 31." in _ua2.stdout
      and re.search(r"M 33\s+2 files, .+ in .+: pulled and verified", _ua2.stdout)
      and re.search(r"M 31\s+stopped part way: 3 of 4 files home \(the link to the telescope dropped 4 times", _ua2.stdout)
      and re.search(r"NGC 7000\s+not started", _ua2.stdout) and re.search(r"Together\s+5 files, .+ copied; the whole run took ", _ua2.stdout)
      and sorted(r["target"] for r in _ua2rows) == ["M 31"] * 3 + ["M 33"] * 2
      and not any(f.startswith("NGC 7000") for f in sfp_files(SFU.sfdest))
      and "▸ Project 3 of 3" not in _ua2.stdout
      and _ua2push[-1] == "Starfront: 1 of 3 projects done; stopped at M 31, 1 not started",
      _ua2.stdout[-2500:] + _ua2.stderr[-600:] + str(_ua2push))
_ua3 = SFU.run("--starfront-pull", "all", extra_env=SFP_DAY_ENV)
_ua3rows = [r for r in SFU.ledger()["files"].values() if r.get("camera") == SFP_CAM]
check("SF4 run again, it carries on: M 33 is already home and costs nothing, M 31's last file comes, NGC 7000's 6 "
      "come; all 12 rows are home and proven, exit 0, 'All projects: 3 of 3 home and clean.', and one push says "
      "'All 3 Starfront projects are home'",
      lambda: _ua3.returncode == 0 and "▸ All projects: 3 of 3 home and clean." in _ua3.stdout
      and re.search(r"M 33\s+already home \(2 files\), pulled and verified", _ua3.stdout)
      and re.search(r"M 31\s+1 file, .+: pulled and verified", _ua3.stdout)
      and re.search(r"NGC 7000\s+6 files, .+: pulled and verified", _ua3.stdout)
      and re.search(r"Together\s+7 files, ", _ua3.stdout)
      and len(_ua3rows) == 12 and all(r["verifiedAtImport"] and r["sourceRehashed"] for r in _ua3rows)
      and [c["text"] for c in teh.os_calls(SFU.root, "push")][-1] == "All 3 Starfront projects are home",
      _ua3.stdout[-2500:] + _ua3.stderr[-600:])

# a pull that is running when night falls, or when the roof opens
SFN = sfp_env("SFN")
SFN.env.update({"STARFRONT_WORKERS": "1", "ASTRO_TEST_UNBUFFERED": "1", "ASTRO_TEST_SF_SLOW_MS": "40"})
for proj in ("M 31", "M 33", "M 81", "M 101"):
    for i in range(5):
        sfp_sub(SFN, proj, f"20261105-21{i:02d}00")
sfq_roof(SFN, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 12, 0))
SFN.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_SFN_COUNT = ("extra['n'] = 0\n_cfv = m.copy_file_verified\n"
              "def cfv(*a, **k):\n    extra['n'] += 1; return _cfv(*a, **k)\nm.copy_file_verified = cfv\n")
_SFN_DAY = {**SFN.env, "STARFRONT_DAYTIME_ONLY": "1"}          # (1.10.6: nightfall stops a pull only with this set)
_un1 = sfp_pull(SFN, "M 31", env=_SFN_DAY, before=_SFN_COUNT + "m.SF_PULL_SUN_EVERY = 0\n_alt = m.sf_sun_altitude\n"
                "m.sf_sun_altitude = lambda *a: -3.0 if extra['n'] >= 2 else _alt(*a)\n")
_un1st = sfp_status(SFN)["projects"]["M 31"]
check("SF4 with STARFRONT_DAYTIME_ONLY, a pull that is still copying when night falls at the site stops by itself, cleanly: the file in "
      "flight finishes, no new one starts (2 of 5 home, each with a saved ledger row), no stray .partial, the "
      "project is not left marked as being pulled, the source check is not started, and the reason is said "
      "('night has fallen at the site…')",
      lambda: _un1["ok"] is False and str(_un1["stopped"]).startswith("night has fallen at the site")
      and _un1["copied"] == 2 and _un1["home"]["files"] == 2 and _un1["home"]["of"] == 5
      and len([r for r in SFN.ledger()["files"].values() if r.get("target") == "M 31"]) == 2
      and not any(f.endswith(".partial") for f in sfp_files(SFN.sfdest))
      and _un1st["status"] == "collecting" and "pullPid" not in _un1st
      and _un1["stats"]["stopped"] is True and _un1["stats"]["stoppedWhy"].startswith("night has fallen")
      and _un1["stats"]["sourceCheck"] is None and _un1["reread"]["proven"] == 0,
      json.dumps(_un1)[:1500])
_un1b = SFN.run("--starfront-pull", "M 31", extra_env=SFP_DAY_ENV)
check("SF4 ...and the next day's run carries on from there: 3 files to bring home, 2 already home, pulled and "
      "verified",
      lambda: _un1b.returncode == 0 and "3 files to bring home" in _un1b.stdout and "2 already home and checked" in _un1b.stdout
      and "M 31 pulled and verified" in _un1b.stdout, _un1b.stdout[-1500:] + _un1b.stderr)
_un2 = sfp_pull(SFN, "M 33", before=_SFN_COUNT + "m.SF_PULL_ROOF_EVERY = 0\n_rr = m.read_roof\n"
                "def rr(*a, **k):\n    r = _rr(*a, **k)\n    return dict(r, state='open') if extra['n'] >= 2 else r\nm.read_roof = rr\n")
_un3 = sfp_pull(SFN, "M 81", before=_SFN_COUNT + "m.SF_PULL_ROOF_EVERY = 0\n_rr = m.read_roof\n"
                "def rr(*a, **k):\n    r = _rr(*a, **k)\n    return dict(r, state='unknown', why='test: the roof share is away') if extra['n'] >= 1 else r\nm.read_roof = rr\n")
check("SF4 the same when the roof opens part way (the roof file is read again while a pull runs): the pull stops "
      "after the file in flight ('the B15 roof has opened…', 2 of 5 home); a roof that cannot be READ part way "
      "stops nothing (the pull finishes: all 5 home and proven)",
      lambda: _un2["ok"] is False and "the B15 roof has opened" in str(_un2["stopped"]) and _un2["copied"] == 2
      and _un2["home"]["files"] == 2
      and _un3["ok"] is True and _un3["copied"] == 5 and _un3["stopped"] is None and _un3["home"]["allProven"] is True,
      json.dumps([_un2, _un3])[:1800])
_un4 = sfp_pull(SFN, "M 101", env=_SFN_DAY, before="extra['n'] = 0\n_rw = m._sf_rehash_work\n"
                "def rw(*a, **k):\n    extra['n'] += 1; return _rw(*a, **k)\nm._sf_rehash_work = rw\n"
                "m.SF_PULL_SUN_EVERY = 0\n_alt = m.sf_sun_altitude\n"
                "m.sf_sun_altitude = lambda *a: -3.0 if extra['n'] >= 2 else _alt(*a)\n")
_un4b = SFN.run("--starfront-pull", "M 101", "--rehash-only", extra_env=SFP_DAY_ENV)
check("SF4 (STARFRONT_DAYTIME_ONLY) night falling during the second read of the source stops that too: all 5 files are home, 2 are proven, "
      "the rest are left for another day, and the pull says it stopped; --rehash-only finishes the proof later "
      "('all 5 files read again from the telescope and matched')",
      lambda: _un4["ok"] is False and _un4["copied"] == 5 and _un4["home"]["files"] == 5
      and str(_un4["stopped"]).startswith("night has fallen") and _un4["home"]["sourceRehashed"] == 2
      and _un4["stats"]["sourceCheck"]["proven"] == 2
      and _un4b.returncode == 0 and "all 5 files read again from the telescope and matched" in _un4b.stdout,
      json.dumps(_un4)[:1500] + _un4b.stdout[-800:])
_un5 = probe(SFN.env, "c = {'files': 2, 'bytes': 31_600_000, 'of': 5, 'ofBytes': 79_000_000, 'seconds': 12.0, 'bytesPerSecond': 2_633_333, 'drops': 1}\n"
                      "a = m.sf_stats_block({'project': 'M 31', 'copy': c, 'sourceCheck': None, 'stopped': True, 'problems': 0,\n"
                      "  'stoppedWhy': 'night has fallen at the site, and a pull runs only in Texas daytime, so the telescope is left alone while it works'})\n"
                      "b = m.sf_stats_block({'project': 'M 31', 'copy': c, 'sourceCheck': None, 'stopped': True, 'problems': 0,\n"
                      "  'stoppedWhy': 'the link to the telescope dropped 4 times while copying x.fit (OSError)'})\n"
                      "print(json.dumps([a, b, m.sf_stop_is_watch('the B15 roof has opened, and so on'), m.sf_stop_is_watch(None)]))\n")
check("SF4 the statistics of a pull that stopped for the hour say so in a row of their own ('Stopped   night has "
      "fallen at the site; run it again to carry on') and do not blame the link (an earlier drop reads 'each "
      "recovered on another try'); a pull that stopped on a dropped link still reads 'the pull stopped on the last'",
      lambda: any(re.fullmatch(r"\s+Stopped\s+night has fallen at the site; run it again to carry on", ln) for ln in _un5[0])
      and any(re.fullmatch(r"\s+Link drops\s+1, each recovered on another try", ln) for ln in _un5[0])
      and any(re.fullmatch(r"\s+Link drops\s+1, the pull stopped on the last", ln) for ln in _un5[1])
      and not any("Stopped  " in ln for ln in _un5[1]) and _un5[2] is True and _un5[3] is False,
      json.dumps(_un5))

# the live bar
SFV = sfp_env("SFV")
SFV.env.update({"STARFRONT_WORKERS": "2", "ASTRO_TEST_UNBUFFERED": "1", "ASTRO_TEST_SF_SLOW_MS": "30"})
for i in range(8):
    sfp_sub(SFV, "M 31", f"20261105-21{i:02d}00")
    sfp_sub(SFV, "M 33", f"20261105-22{i:02d}00")
sfq_roof(SFV, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 12, 0))
SFV.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_uv = probe(SFV.env,
    "st = m.sf_stats_new('Copying', 865, 17_240_000_000)\n"
    "st['t0'] = 1000.0; st['samples'] = m.deque([(1540.0, 1_800_000_000)]); st['moved'] = 2_000_000_000\n"
    "st['doneFiles'] = 120; st['doneBytes'] = 1_900_000_000\n"
    "a = m.sf_live_text(st, now=1600.0)\n"
    "st['moved'] = st['doneBytes'] = 17_240_000_000; st['doneFiles'] = 864\n"
    "b = m.sf_live_text(st, now=1600.0)\n"
    "st['doneFiles'] = 865\n"
    "c = m.sf_live_text(st, now=1600.0)\n"
    "print(json.dumps([a, b, c, m.sf_live_on()]))\n")
check("SF4 the live bar's words: a bar of 28 squares that follows the bytes on their way, the per cent, files, "
      "bytes, the speed over the last minute and the time left ('Copying [███░…] 11% · 120 of 865 files · 1.90 GB "
      "of 17.24 GB · 3.3 MB/s · about 1 h 17 min left'); it never reads 100% while a file is still to come; and "
      "it is only for a screen: off when the output is a file or a pipe",
      lambda: _uv[0] == "Copying [" + "█" * 3 + "░" * 25 + "] 11% · 120 of 865 files · 1.90 GB of 17.24 GB · 3.3 MB/s · about 1 h 17 min left"
      and _uv[1].startswith("Copying [" + "█" * 27 + "░] 99% · 864 of 865 files")
      and _uv[2].startswith("Copying [" + "█" * 28 + "] 100% · 865 of 865 files") and _uv[2].endswith("· done")
      and _uv[3] is False, json.dumps(_uv, ensure_ascii=False))
_SFV_ENV = {**SFP_DAY_ENV, "STARFRONT_STALL_SECONDS": "3600", "ASTRO_TEST_SF_TIME_SCALE": "0.002", "ASTRO_TEST_SF_STATS_EVERY": "0"}
_uv1 = SFV.run("--starfront-pull", "M 31", extra_env={**_SFV_ENV, "ASTRO_TEST_SF_LIVE": "1"})
_uv2 = SFV.run("--starfront-pull", "M 33", extra_env=_SFV_ENV)
# (the suite reads output as text, so each rewrite of the bar's line arrives as a line of its own)
_uvseg = _uv1.stdout.split("\n")
_uvbar = [i for i, ln in enumerate(_uvseg) if ln.startswith("  Copying [") or ln.startswith("  Reading again [")]
check("SF4 on a screen (ASTRO_TEST_SF_LIVE=1) the pull rewrites a live bar while it copies and while it reads the "
      "source again; the bar is always wiped before any other line is printed (never a line of text straight "
      "after a bar), the once-a-minute lines and the statistics block are whole, and the pull ends as it should; "
      "with the output in a file or a pipe there is no bar at all",
      lambda: _uv1.returncode == 0 and len(_uvbar) >= 2 and any(_uvseg[i].startswith("  Copying [") for i in _uvbar)
      and all("█" in _uvseg[i] or "░" in _uvseg[i] for i in _uvbar)
      and all(i + 1 < len(_uvseg) and (i + 1 in _uvbar or _uvseg[i + 1].strip() == "") for i in _uvbar)
      and any(ln.startswith("  Copying: 8 of 8 files") for ln in _uvseg)
      and "▸ Copy statistics for M 31" in _uvseg and any(ln.startswith("✓ M 31 pulled and verified") for ln in _uvseg)
      and not any("█" in ln or "░" in ln for ln in _uvseg if not (ln.startswith("  Copying [") or ln.startswith("  Reading again [")))
      and _uv2.returncode == 0 and "█" not in _uv2.stdout and "░" not in _uv2.stdout and "Copying [" not in _uv2.stdout
      and "▸ Copy statistics for M 33" in _uv2.stdout,
      repr(_uv1.stdout[-1800:]) + _uv1.stderr + _uv2.stdout[-600:])

# ── Chain SF, 1.10.6: a pull at any hour while the roof is closed and the telescope is quiet ──
print("\n── Chain SF, 1.10.6: a pull may run at night with the roof closed; a frame saved lately refuses it ──")
SFM = sfp_env("SFM")
SFM.env.update({"STARFRONT_WORKERS": "2", "ASTRO_TEST_UNBUFFERED": "1"})
_sfm_subs = [sfp_sub(SFM, "M 31", f"20261105-21{i:02d}00") for i in range(4)]
for _p in _sfm_subs:                                   # saved on the evening of 5 Nov at the site, as their names say
    os.utime(_p, (_sfdt(2026, 11, 6, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)
sfq_roof(SFM, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 0, 0))          # closed six hours before 00:00 in Texas
_SFM_NIGHT = {"ASTRO_TEST_SF_NOW": "2026-11-07T06:00:00+00:00"}          # 00:00 in Texas: deep night
SFM.run("--starfront-scan", extra_env=_SFM_NIGHT)
_um1 = SFM.run("--starfront-pull", "M 31", "--dry-run", extra_env=_SFM_NIGHT)
_um2 = SFM.run("--starfront-pull", "M 31", "--dry-run", extra_env={**_SFM_NIGHT, "STARFRONT_DAYTIME_ONLY": "1"})
check("SF5 a pull may run at any hour (Brett, 17 Nov 2026): at midnight in Texas, with the roof closed for six "
      "hours and the telescope quiet, a dry run passes every guard; STARFRONT_DAYTIME_ONLY=1 brings the first "
      "rule back ('it is night at the site… only in Texas daytime')",
      lambda: _um1.returncode == 0 and "Dry run: every guard passed" in _um1.stdout
      and _um2.returncode == 1 and "Pull refused: it is night at the site" in _um2.stderr and "Texas daytime" in _um2.stderr,
      _um1.stdout + _um1.stderr + _um2.stderr)
os.utime(_sfm_subs[3], (_sfdt(2026, 11, 7, 5, 30, tzinfo=_sftz.utc).timestamp(),) * 2)       # a frame saved half an hour ago
_um3 = SFM.run("--starfront-pull", "M 31", "--dry-run", extra_env=_SFM_NIGHT)
_um3b = SFM.run("--starfront-pull", "M 31", extra_env=_SFM_NIGHT)
os.utime(_sfm_subs[3], (_sfdt(2026, 11, 7, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)        # three hours ago: quiet long enough
_um4 = SFM.run("--starfront-pull", "M 31", extra_env=_SFM_NIGHT)
check("SF5 the telescope's own files are the second witness: with a frame saved 30 minutes ago a pull is refused "
      "whatever the roof file says ('the telescope saved a frame 30 minutes ago… quiet for 2 hours'), as a dry "
      "run and for real, and nothing is copied; with the newest frame three hours old the pull runs, at night, "
      "to the end ('pulled and verified'), and nightfall stops nothing",
      lambda: _um3.returncode == 1 and "Pull refused: the telescope saved a frame 30 minutes ago" in _um3.stderr
      and "quiet for 2 hours" in _um3.stderr and _um3b.returncode == 1 and "saved a frame 30 minutes ago" in _um3b.stderr
      and _um4.returncode == 0 and "✓ M 31 pulled and verified" in _um4.stdout and "4 files to bring home" in _um4.stdout
      and len([r for r in SFM.ledger()["files"].values() if r.get("camera") == SFP_CAM]) == 4,
      _um3.stderr + _um3b.stderr + _um4.stdout[-900:] + _um4.stderr)
_um5 = probe(SFM.env,
    "now = m.datetime(2026, 11, 7, 6, 0, tzinfo=m.timezone.utc)\n"
    "f = lambda mins: {'a.fit': (10, int((now.timestamp() - 86400) * 1e9), 'P', 'sub'), 'b.fit': (10, int((now.timestamp() - mins * 60) * 1e9), 'P', 'sub')}\n"
    "r = lambda mins, **k: m.sf_recent_frame(f(mins), now, **k)\n"
    "g = f(30); g['c.fit'] = (10, int((now.timestamp() + 9 * 86400) * 1e9), 'P', 'sub')\n"
    "print(json.dumps({'m1': r(1), 'm30': r(30), 'm119': r(119), 'm120': r(120), 'ahead5': r(-5), 'ahead20': r(-20),\n"
    " 'masked': m.sf_recent_frame(g, now),\n"
    " 'none': m.sf_recent_frame({}, now), 'off': r(30, hours=0), 'h6': r(300, hours=6)}))\n")
check("SF5 'saved lately' is under STARFRONT_QUIET_HOURS (2): 1, 30 and 119 minutes refuse, 120 does not; a "
      "file dated a few minutes ahead (clocks differ a little) still counts as just saved, one dated 20 minutes "
      "ahead decides nothing, and cannot hide a frame that really is fresh; no files, or the rule set to 0 hours, "
      "decide nothing; the hours follow the setting",
      lambda: "saved a frame 1 minute ago" in _um5["m1"] and "30 minutes ago" in _um5["m30"] and "119 minutes ago" in _um5["m119"]
      and _um5["m120"] is None and "saved a frame 0 minutes ago" in _um5["ahead5"] and _um5["ahead20"] is None
      and _um5["none"] is None and _um5["off"] is None and "quiet for 6 hours" in _um5["h6"]
      and "30 minutes ago" in _um5["masked"],
      json.dumps(_um5))

# ── Chain SF, 1.10.7: the scan is curious first; a stack's JPG comes home with it ──
print("\n── Chain SF, 1.10.7: what changed on the telescope since the last scan, and the stack JPG ──")
# Brett, 26 Nov 2026: "make sure the script is curious and firstly asks what's on it, and then comes back to me
# with fact, as it's possible I do things directly via the Seestar app"; and "I don't care about the JPGs, only
# the FITs, but I do care about the JPG of the stacked image from the night".
SFC = sfp_env("SFC", darks=0)      # Brett's telescope: an empty dark library (seen 25 Nov 2026)
SFC.env.update({"STARFRONT_WORKERS": "2", "ASTRO_TEST_UNBUFFERED": "1"})
sfp_roof(SFC)
_sfc_m42 = [sfp_sub(SFC, "M 42", f"20261105-21{i:02d}00") for i in range(3)]
_sfc_m42_stack = os.path.join(SFC.mw, "M 42", "Stacked_3_M 42_30.0s_IRCUT_20261105-210000.fit")
sf_fits(_sfc_m42_stack, dateobs="2026-11-06T03:00:00")
_sfc_cal = [sfp_sub(SFC, "NGC 1499_mosaic", f"20261105-22{i:02d}00") for i in range(3)]
_sfc_cal_stack = os.path.join(SFC.mw, "NGC 1499_mosaic", "Stacked_3_NGC 1499_30.0s_IRCUT_20261105-220000.fit")
sf_fits(_sfc_cal_stack, dateobs="2026-11-06T04:00:00")
with open(_sfc_cal_stack[:-4] + ".jpg", "w") as f:
    f.write("the night's stacked picture")
with open(_sfc_cal_stack[:-4] + "_thn.jpg", "w") as f:
    f.write("thumb")
with open(_sfc_cal[0][:-4] + ".jpg", "w") as f:
    f.write("a sub's preview")
_sfc_m45 = [sfp_sub(SFC, "M 45", f"20261105-23{i:02d}00") for i in range(2)]
_sc1 = SFC.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_sc2 = SFC.run("--starfront-scan", extra_env=SFP_DAY_ENV)
check("SF6 the first scan has nothing to compare with and says nothing about changes; the next one says, before "
      "its project lines, that nothing was deleted from the telescope and no new project started",
      lambda: _sc1.returncode == 0 and "Since the last scan" not in _sc1.stdout
      and _sc2.returncode == 0 and "nothing was deleted from the telescope and no new project started" in _sc2.stdout
      and _sc2.stdout.index("Since the last scan") < _sc2.stdout.index("▸ M 42:"),
      _sc1.stdout + _sc2.stdout + _sc2.stderr)
_scd = SFC.run("--starfront-pull", "NGC 1499_mosaic", "--dry-run", extra_env=SFP_DAY_ENV)
_scp = sfp_pull(SFC, "NGC 1499_mosaic")
_sc_got = [f for f in sfp_files(SFC.sfdest) if not f.startswith("darklibrary/")]
_sc_rows = {k: r for k, r in SFC.ledger()["files"].items() if r.get("camera") == SFP_CAM}
_sc_jrow = [r for k, r in _sc_rows.items() if k.endswith("Stacked_3_NGC 1499_30.0s_IRCUT_20261105-220000.jpg")]
_sc_st = sfp_status(SFC)["projects"]["NGC 1499_mosaic"]
check("SF6 a pull brings the stack's JPG home beside its .fit (5 files: 3 subs, the stack, its JPG), with a ledger "
      "row of its own (kind stack-jpg, the stack's sub count, its hash; the source read again like every other "
      "file); never the sub's JPG or the thumbnail; the status counts 5 files home, 4 of them .fit",
      lambda: _scp["ok"] is True and _scp["copied"] == 5 and len(_sc_got) == 5
      and sum(1 for f in _sc_got if f.lower().endswith(".jpg")) == 1
      and any(f.endswith("Stacked_3_NGC 1499_30.0s_IRCUT_20261105-220000.jpg") for f in _sc_got)
      and len(_sc_jrow) == 1 and _sc_jrow[0]["sourceType"] == "stack-jpg" and _sc_jrow[0]["subCount"] == 3
      and _sc_jrow[0]["sha256"] == sfp_sha(_sfc_cal_stack[:-4] + ".jpg") and _sc_jrow[0]["sourceRehashed"] is True
      and _sc_st["pulled"]["files"] == 5 and _sc_st["pulled"]["fits"] == 4 and _sc_st["pulled"]["of"] == 5,
      json.dumps(_scp, default=str)[:900] + str(_sc_got) + json.dumps(_sc_st))
# what Brett does in the Seestar app: the California Nebula deleted whole (it was home), one sub of M 45 deleted
# (it never was), M 42's stack re-saved under a new name as it grew, and a new project started
shutil.rmtree(os.path.join(SFC.mw, "NGC 1499_mosaic"))
shutil.rmtree(os.path.join(SFC.mw, "NGC 1499_mosaic_sub"))
os.remove(_sfc_m45[1])
os.rename(_sfc_m42_stack, _sfc_m42_stack.replace("Stacked_3_", "Stacked_5_"))
sfp_sub(SFC, "IC 434", "20261106-210000")
_sc3 = SFC.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_sc3s = json.load(open(os.path.join(SFC.state, "starfront-last-scan.json"), encoding="utf-8"))["changes"]
check("SF6 projects deleted in the Seestar app are said, with facts, before anything else: the California Nebula "
      "gone (3 subs and the stack = 4 .fit, 1 stack JPG) and all of it was home; one sub gone from M 45, which the "
      "importer never brought home (a warning, and the closing warning names it); IC 434 is new; M 42's stack "
      "re-saved under a new name is NOT a loss; the scan itself goes on (exit 0) and the scan file keeps the report",
      lambda: _sc3.returncode == 0
      and "gone: NGC 1499_mosaic, 4 .fit files and 1 stack JPG" in _sc3.stdout
      and "all 3 subs were home" in _sc3.stdout
      and "1 sub gone from M 45 (the project is still there); none of its 1 sub had been brought home by the importer" in _sc3.stdout + _sc3.stderr
      and "new: IC 434, 1 .fit file" in _sc3.stdout
      and "Deleted on the telescope before the importer had all of it: M 45" in _sc3.stdout + _sc3.stderr
      and "gone from M 42" not in _sc3.stdout + _sc3.stderr
      and "now: 3 projects on the telescope, 34.0 GB free of 111.5 GB" in _sc3.stdout
      and [g["project"] for g in _sc3s["gone"]] == ["NGC 1499_mosaic"] and _sc3s["gone"][0]["home"] is True
      and [t["project"] for t in _sc3s["thinner"]] == ["M 45"] and _sc3s["notHome"] == ["M 45"]
      and [n["project"] for n in _sc3s["new"]] == ["IC 434"],
      _sc3.stdout + _sc3.stderr + json.dumps(_sc3s))
check("SF6 a dry run of a pull counts the stack JPG among the files to bring home (5) and lists it on its own "
      "line ('1 stack JPG')",
      lambda: _scd.returncode == 0 and "5 files to bring home" in _scd.stdout and "1 stack JPG," in _scd.stdout,
      _scd.stdout + _scd.stderr)
# everything deleted in the app: the same telescope, emptied
_sc_cache = sfp_cache_bytes(SFC)
for d in os.listdir(SFC.mw):
    shutil.rmtree(os.path.join(SFC.mw, d))
_sc4 = SFC.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_sc4a = sfp_alarms(SFC)
check("SF6 a telescope emptied in the Seestar app: the scan first says what went (M 42 never pulled through the "
      "importer, M 45 and IC 434 likewise, each a warning) and what is there now (0 projects, the free space), "
      "then says plainly that it has the same storage and dark library but none of the last scan's files, that "
      "an empty Seestar of the same model looks the same, and what to run if Brett deleted them; it counts "
      "nothing and changes nothing (exit 1, caches byte for byte), and the alarm says the same in short",
      lambda: _sc4.returncode == 1
      and "gone: M 42, 4 .fit files" in _sc4.stdout + _sc4.stderr and "none of its 3 subs had been brought home by the importer" in _sc4.stdout + _sc4.stderr
      and "gone: M 45, 1 .fit file" in _sc4.stdout + _sc4.stderr and "gone: IC 434" in _sc4.stdout + _sc4.stderr
      and "now: 0 projects on the telescope" in _sc4.stdout
      and "has the same storage size and dark library as yours" in _sc4.stdout + _sc4.stderr
      and "deleted in the Seestar app" in _sc4.stdout + _sc4.stderr and "an empty Seestar of the same model looks the same" in _sc4.stdout + _sc4.stderr
      and "If you deleted them, run --starfront-accept-device" in _sc4.stdout + _sc4.stderr
      and "Nothing was counted and nothing was changed" in _sc4.stdout + _sc4.stderr
      and sfp_cache_bytes(SFC) == _sc_cache
      and [a["kind"] for a in _sc4a["alarms"]] == ["starfront-device"]
      and _sc4a["alarms"][0]["short"].startswith("Check the Starfront telescope: none of its files from the last scan are there"),
      _sc4.stdout + _sc4.stderr + json.dumps(_sc4a)[:600])
_sc5 = SFC.run("--starfront-accept-device")
_sc6 = SFC.run("--starfront-scan", extra_env=SFP_DAY_ENV)
check("SF6 ...Brett says he deleted them (--starfront-accept-device), and the next scan takes the telescope as it "
      "is: exit 0, the alarm gone, no projects",
      lambda: _sc5.returncode == 0 and _sc6.returncode == 0 and sfp_alarms(SFC)["alarms"] == []
      and "No projects under MyWorks yet." in _sc6.stdout,
      _sc5.stdout + _sc6.stdout + _sc6.stderr)
SFC2 = sfp_env("SFC2")                   # a telescope whose dark library holds files: those prove which unit it is
SFC2.env.update({"STARFRONT_WORKERS": "2"})
sfp_sub(SFC2, "M 81", "20261105-210000")
SFC2.run("--starfront-scan", extra_env=SFP_DAY_ENV)
shutil.rmtree(os.path.join(SFC2.mw, "M 81_sub"))
_sc7 = SFC2.run("--starfront-scan", extra_env=SFP_DAY_ENV)
check("SF6 a telescope whose dark library holds files is known by them even after every project is deleted: the "
      "scan says what went ('gone: M 81… never pulled through the importer') and carries on (exit 0, no alarm)",
      lambda: _sc7.returncode == 0 and "gone: M 81, 1 .fit file" in _sc7.stdout + _sc7.stderr
      and sfp_alarms(SFC2)["alarms"] == [] and "No projects under MyWorks yet." in _sc7.stdout,
      _sc7.stdout + _sc7.stderr)
# ── 1.18.1: the telescope formatted between batches (Brett, 10 Dec 2026: "what I do is format the drive") ──
SFW = sfp_env("SFW", darks=0)            # his telescope: an empty dark library, so only its files and size tell
SFW.env.pop("STARFRONT_TRUST_WIPED")     # the default: an emptied telescope at this address, same size, is his
SFW.env.update({"STARFRONT_WORKERS": "2", "ASTRO_TEST_UNBUFFERED": "1"})
sfp_roof(SFW)
sfp_sub(SFW, "M 81", "20261105-210000")
_w1 = SFW.run("--starfront-scan", extra_env=SFP_DAY_ENV)
shutil.rmtree(os.path.join(SFW.mw, "M 81_sub"))
sfp_sub(SFW, "LDN 1295", "20261106-210000")
_w2 = SFW.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_w2o = _w2.stdout + _w2.stderr
check("SF12 (1.18.1) a telescope formatted and used again (empty dark library, the same storage size, none of the "
      "last scan's files): the scan says what went and what is new, says it was emptied and is taken as Brett's "
      "telescope, counts the new project and raises no alarm (exit 0, no --starfront-accept-device)",
      lambda: _w1.returncode == 0 and _w2.returncode == 0
      and "gone: M 81, 1 .fit file" in _w2o and "new: LDN 1295, 1 .fit file" in _w2o
      and "The telescope was emptied since the last scan" in _w2o and "taken as your telescope" in _w2o
      and "--starfront-accept-device" not in _w2o and "LDN 1295:" in _w2.stdout
      and sfp_alarms(SFW)["alarms"] == [],
      _w2o[-1500:])
shutil.rmtree(os.path.join(SFW.mw, "LDN 1295_sub"))
sfp_sub(SFW, "IC 443", "20261107-010000")
_w3 = sfp_pull(SFW, "IC 443")
_w4 = SFW.run("--starfront-scan", extra_env={**SFP_DAY_ENV, "ASTRO_TEST_SF_DISK": "64000000000,1000000000,63000000000"})
_w4o = _w4.stdout + _w4.stderr
_wv = probe(SFW.env,
    "v, fp = m.sf_device_verdict, m.sf_device_fingerprint\n"
    "E, En, E2, A = fp([], 100), fp([], None), fp([], 200), fp([('a.fit', 10)], 100)\n"
    "files = {'MyWorks/x_sub/1.fit': (5, 7, 'x', 'subs')}\n"
    "same = {'MyWorks/x_sub/1.fit': {'size': 5, 'mtimeNs': 7}}; other = {'MyWorks/y_sub/9.fit': {'size': 5, 'mtimeNs': 7}}\n"
    "out = {'wiped': v(E, E, files, other)[0], 'wipedEmpty': v(E, E, {}, other)[0], 'still': v(E, E, files, same)[0],\n"
    "       'noSize': v(E, En, files, other)[0], 'noSizeRemembered': v(En, E, files, other)[0], 'otherSize': v(E, E2, files, other)[0],\n"
    "       'darks': v(A, A, files, other)[0], 'darksGone': v(A, E, files, other)[0], 'darksNew': v(E, A, files, other)[0],\n"
    "       'darksGoneOtherSize': v(A, E2, files, other)[0], 'darksGoneNoSize': v(A, En, files, other)[0]}\n"
    "m.STARFRONT_TRUST_WIPED = False\n"
    "out['off'] = v(E, E, files, other)[0]\n"
    "print(json.dumps(out))\n")
check("SF12 (1.18.1) ...a pull straight after a wipe, before any scan, is refused with 'Run a scan first' (it copies "
      "nothing); a device of another storage size is still refused as a different unit (exit 1, the alarm); and the "
      "verdict alone: 'wiped' only with the size read on both sides and equal, whatever the dark library was or is "
      "(1.19.2: a format takes the darks too); 'wrong' when a size was not read, when the sizes differ, or with "
      "STARFRONT_TRUST_WIPED off",
      lambda: _w3.get("ok") is False and "has been emptied since the last scan" in str(_w3.get("reason")) and "Run a scan first" in str(_w3.get("reason"))
      and not os.path.isdir(os.path.join(SFW.sfdest, "IC 443"))
      and _w4.returncode == 1 and "is not the telescope the importer knows" in _w4o
      and [a["kind"] for a in sfp_alarms(SFW)["alarms"]] == ["starfront-device"]
      and _wv == {"wiped": "wiped", "wipedEmpty": "wiped", "still": "match", "noSize": "wrong", "noSizeRemembered": "wrong",
                  "otherSize": "wrong", "darks": "match", "darksGone": "wiped", "darksNew": "wiped",
                  "darksGoneOtherSize": "wrong", "darksGoneNoSize": "wrong", "off": "wrong"},
      json.dumps(_w3, default=str)[:500] + _w4o[-600:] + json.dumps(_wv))
_w5 = SFW.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_w5o = _w5.stdout + _w5.stderr
_w5st = json.load(open(os.path.join(SFW.state, "starfront-status.json"), encoding="utf-8"))
_w5al = sfp_alarms(SFW)["alarms"]
_w5home = os.listdir(SFW.sfdest) if os.path.isdir(SFW.sfdest) else []      # before the pull: nothing of IC 443 is home
_w6 = sfp_pull(SFW, "IC 443")
_w6home = os.listdir(SFW.sfdest) if os.path.isdir(SFW.sfdest) else []
check("SF12 (1.18.1) ...and the alarm that other device raised clears by itself at the next scan of the emptied "
      "telescope at its own size (exit 0, 'taken as your telescope', no alarm, no deviceMismatch left), which also "
      "notes when it was seen emptied (device.wipedSeenAt) and keeps the remembered fingerprint; and the pull that was "
      "refused before that scan now brings IC 443 home (format, scan, pull: no command in between)",
      lambda: _w5.returncode == 0 and "taken as your telescope" in _w5o and "new: IC 443, 1 .fit file" in _w5o
      and _w5al == [] and "deviceMismatch" not in _w5st
      and bool(_w5st["device"].get("wipedSeenAt")) and _w5st["device"].get("totalBytes") == 111500000000
      and "darkHash" in _w5st["device"]
      and not any(n.startswith("IC 443") for n in _w5home)
      and _w6.get("ok") is True and _w6.get("copied") == 1 and any(n.startswith("IC 443") for n in _w6home),
      _w5o[-900:] + json.dumps(_w5st.get("device")) + json.dumps([_w5al, _w5home, _w6home, _w6], default=str)[:700])
# ── Chain HF, 1.19.0: the finals harvest (copies only) and the clean-up report (reads only) ──
print("\n── Chain HF, 1.19.0: finished projects' finals into Final Astro Images; nothing deleted ──")
HF = sfp_env("HF", darks=0)
HF.finals = os.path.join(HF.root, "finals")
os.makedirs(os.path.join(HF.finals, "S50 Pro at Starfront"))
os.makedirs(os.path.join(HF.finals, "S50 Pro"))
HF.env.update({"ASTRO_FINALS_DIR": HF.finals})
_hf_old = time.time() - 3 * 86400
def hf_project(name, n=3, verified=True, finals=("final.jpg", "final.tif", "final.fit"), fresh=False, cam=True):
    proj = os.path.join(HF.sfdest, name)
    day = os.path.join(proj, f"{name}_sub Day 1")
    os.makedirs(day)
    rows = {}
    for i in range(n):
        fn = f"Light_{name}_30.0s_IRCUT_20261105-21{i:02d}00.fit"
        with open(os.path.join(day, fn), "wb") as f:
            f.write(f"{name}{i}".encode() * 10)
        r = {"filename": fn, "target": name, "displayName": name, "night": "2026-11-05", "sourceType": "sub",
             "exposureSeconds": 30.0, "size": os.path.getsize(os.path.join(day, fn)),
             "sha256": hashlib.sha256(f"{name}{i}".encode() * 10).hexdigest(), "device": "seestar",
             "camera": "ZWO Seestar S50 Pro (Starfront)" if cam else "ZWO Mystery Scope",
             "scope": "Seestar S50 Pro (Starfront)" if cam else "Mystery Scope", "dest": day}
        if verified:
            r.update({"archiveLocation": f"S50P-Starfront/{name}/{name}_sub Day 1/{fn}", "archiveVerifiedAt": "2026-11-07T04:00:00Z"})
        rows[f"{name}/{fn}"] = r
    for fin in finals:
        fp = os.path.join(proj, f"{name} {fin}")
        with open(fp, "wb") as f:
            f.write(f"picture of {name} as {fin}".encode())
        if not fresh:
            os.utime(fp, (_hf_old, _hf_old))
    return proj, rows
_hf_rows = {}
_hf_ldn, r = hf_project("LDN 1295"); _hf_rows.update(r)
for d in ("cosmetized", "registered", "master"):
    os.makedirs(os.path.join(_hf_ldn, "PIX", d))
    with open(os.path.join(_hf_ldn, "PIX", d, "x.xisf"), "wb") as f:
        f.write(b"x" * 100)
os.makedirs(os.path.join(_hf_ldn, "registered"))                       # the same name outside PIX: never counted
_hf_m33, r = hf_project("M 33", finals=()); _hf_rows.update(r)          # not finished: no final
_hf_ic, r = hf_project("IC 443", fresh=True); _hf_rows.update(r)         # a final saved just now: still changing
_hf_x, r = hf_project("NGC 7000", cam=False); _hf_rows.update(r)         # a telescope the contract does not know
_hf_un, r = hf_project("M 81", verified=False, finals=("final.jpg",)); _hf_rows.update(r)
os.makedirs(HF.state, exist_ok=True)
with open(os.path.join(HF.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": _hf_rows}, f)
def hf_tree(top):
    return sorted((os.path.relpath(os.path.join(dp, fn), top), os.path.getsize(os.path.join(dp, fn)))
                  for dp, _dn, fns in os.walk(top) for fn in fns)
_hf_before = hf_tree(HF.sfdest)
_h1 = HF.run("--harvest-finals", "--dry-run")
_h1o = _h1.stdout + _h1.stderr
check("HF (1.19.0) a dry run names each finished project and what it would copy where, leaves the unfinished one "
      "(M 33) unsaid, and copies nothing (Final Astro Images unchanged, no harvest-last.json)",
      lambda: _h1o.count("would copy:") == 4 and "LDN 1295 final.tif" in _h1o and "S50 Pro at Starfront" in _h1o
      and "M 33" not in _h1o and hf_tree(HF.finals) == [] and not os.path.exists(os.path.join(HF.state, "harvest-last.json"))
      and "Nothing of yours was deleted, moved or changed" in _h1o and _h1.returncode == 0,
      _h1o[-1500:])
_h2 = HF.run("--harvest-finals")
_h2o = _h2.stdout + _h2.stderr
_hf_to = os.path.join(HF.finals, "S50 Pro at Starfront", "LDN 1295")
_hf_last = json.load(open(os.path.join(HF.state, "harvest-last.json"))) if os.path.exists(os.path.join(HF.state, "harvest-last.json")) else {}
_hf_ldn_e = next((e for e in _hf_last.get("projects", []) if e["project"] == "LDN 1295"), {})
_hf_m81_e = next((e for e in _hf_last.get("projects", []) if e["project"] == "M 81"), {})
check("HF (1.19.0) the run copies LDN 1295's three finals (FITS, JPEG, TIFF) into Final Astro Images/<the Starfront "
      "telescope's folder>/LDN 1295/, byte for byte, and M 81's one; a project whose final was saved inside the grace "
      "period and one from a telescope the contract does not know are left alone, each with its reason (and that is "
      "no failure: exit 0)",
      lambda: _h2.returncode == 0 and sorted(os.listdir(_hf_to)) == ["LDN 1295 final.fit", "LDN 1295 final.jpg", "LDN 1295 final.tif"]
      and all(open(os.path.join(_hf_to, n), "rb").read() == open(os.path.join(_hf_ldn, n), "rb").read() for n in os.listdir(_hf_to))
      and os.listdir(os.path.join(HF.finals, "S50 Pro at Starfront", "M 81")) == ["M 81 final.jpg"]
      and os.listdir(os.path.join(HF.finals, "S50 Pro")) == []
      and "IC 443: left alone. A final was saved in the last 24 hours" in _h2o
      and "NGC 7000: left alone." in _h2o and "does not know" in _h2o
      and _hf_last.get("copied") == 4 and _hf_last.get("skipped") == 2 and _hf_last.get("failed") == 0,
      _h2o[-1800:])
check("HF (1.19.0) NOTHING on the processing disk is deleted, moved or changed by the harvest: every sub, every final, "
      "PIX/master and the regenerable folders are as they were, file for file",
      lambda: hf_tree(HF.sfdest) == _hf_before, "")
check("HF (1.19.0) the clean-up is only reported: for LDN 1295 its 3 frames (all verified on the archive) and the two "
      "regenerable folders under PIX, never PIX/master nor a 'registered' folder outside PIX; for M 81, whose frames "
      "are not verified on the archive, it says that stands in the way; every line says nothing is deleted",
      lambda: _hf_ldn_e["cleanup"]["subs"] == 3 and _hf_ldn_e["cleanup"]["subsNotVerified"] == 0
      and [x["name"] for x in _hf_ldn_e["cleanup"]["regenerable"]] == ["cosmetized", "registered"]
      and _hf_ldn_e["cleanup"]["regenerableBytes"] == 200
      and _hf_m81_e["cleanup"]["wouldClear"] is False
      and any("not verified on the archive" in b for b in _hf_m81_e["cleanup"]["blockedBy"])
      and _h2o.count("(Report only: nothing is deleted.)") == 2,
      json.dumps(_hf_last)[:1500])
_h3 = HF.run("--harvest-finals")
with open(os.path.join(_hf_ldn, "LDN 1295 final.jpg"), "wb") as f:
    f.write(b"a reprocessed picture")
os.utime(os.path.join(_hf_ldn, "LDN 1295 final.jpg"), (_hf_old, _hf_old))
_hf_first = open(os.path.join(_hf_to, "LDN 1295 final.jpg"), "rb").read()
_h4 = HF.run("--harvest-finals")
_h5 = HF.run("--harvest-finals")
check("HF (1.19.0) a second run copies nothing ('4 already there'); a final saved again with other bytes is written "
      "beside the first as '… v2.jpg', the first untouched (nothing on the archive side is ever overwritten); and the "
      "run after that copies nothing again",
      lambda: "0 finals copied · 4 already there" in _h3.stdout + _h3.stderr
      and open(os.path.join(_hf_to, "LDN 1295 final.jpg"), "rb").read() == _hf_first
      and open(os.path.join(_hf_to, "LDN 1295 final v2.jpg"), "rb").read() == b"a reprocessed picture"
      and "1 final copied · 3 already there" in _h4.stdout + _h4.stderr
      and "0 finals copied · 4 already there" in _h5.stdout + _h5.stderr and len(os.listdir(_hf_to)) == 4,
      (_h3.stdout + _h4.stdout + _h5.stdout + _h5.stderr)[-1500:])
shutil.rmtree(os.path.join(HF.finals, "S50 Pro at Starfront", "M 81"))
os.rename(os.path.join(HF.finals, "S50 Pro at Starfront"), os.path.join(HF.finals, "_parked"))
_h6 = HF.run("--harvest-finals")
_h7 = HF.run("--harvest-finals", extra_env={"ASTRO_FINALS_DIR": os.path.join(HF.root, "not-there")})
_hf_src = open(SCRIPT, encoding="utf-8").read()
_hf_sec = _hf_src[_hf_src.index("# ── 1.19.0: the finals harvest"):_hf_src.index("def _final_target(contract, stem, subs):")]
check("HF (1.19.0) with no folder for that telescope under Final Astro Images the project is left alone and told how "
      "to make one (no folder is guessed or made); with Final Astro Images not there the run stops before looking at "
      "any project; and the harvest's own code holds no delete, move or overwrite call at all, and exactly one rename (one that refuses a taken name): "
      "of the copy this run has just written, onto its real name",
      lambda: _h6.returncode == 0 and "LDN 1295: left alone. No folder under" in _h6.stdout + _h6.stderr
      and "Make one there" in _h6.stdout + _h6.stderr
      and sorted(os.listdir(HF.finals)) == ["S50 Pro", "_parked"]
      and _h7.returncode == 1 and "Final Astro Images isn't there" in _h7.stdout + _h7.stderr
      and "Looking for finished pictures" not in _h7.stdout
      and not re.search(r"os\.(remove|unlink|rmdir|replace|truncate|chmod)\(|shutil\.(rmtree|move|copy)", _hf_sec)
      and _hf_sec.count("os.rename(") == 0 and _hf_sec.count("rename_new(") == 1
      and "rename_new(_win_long(part), _win_long(dst))" in _hf_sec
      and '"wb"' not in _hf_sec and "'wb'" not in _hf_sec and '"w"' not in _hf_sec,
      (_h6.stdout + _h6.stderr + _h7.stdout + _h7.stderr)[-1200:])
# 1.19.1: project folders made by hand (P:\LDN 1295 before the workbench is moved), the same bytes already there, the Giraffe
os.makedirs(os.path.join(HF.finals, "S50 Pro at Starfront"))
HF.hand = os.path.join(HF.root, "pdrive")
_hf_g = os.path.join(HF.hand, "LDN 1295")
os.makedirs(os.path.join(_hf_g, "lights")); os.makedirs(os.path.join(_hf_g, "deep"))
for fn in sorted(os.listdir(os.path.join(_hf_ldn, "LDN 1295_sub Day 1"))):
    shutil.copy(os.path.join(_hf_ldn, "LDN 1295_sub Day 1", fn), os.path.join(_hf_g, "lights", fn))
def hf_final(path, data):
    with open(path, "wb") as f:
        f.write(data)
    os.utime(path, (_hf_old, _hf_old))
hf_final(os.path.join(_hf_g, "Giraffe_Nebula_Final_V1.jpg"), b"the giraffe")
hf_final(os.path.join(_hf_g, "deep", "an old final.jpg"), b"not at the top of the folder")
os.makedirs(os.path.join(HF.hand, "Mac Transfer", "old", "pics"))
hf_final(os.path.join(HF.hand, "Mac Transfer", "old", "pics", "M27 Final Image.jpg"), b"deep inside a folder that is no project")
_hf_e = os.path.join(HF.hand, "Elephant"); os.makedirs(_hf_e)
hf_final(os.path.join(_hf_e, "ET_09_SHO_final.jpg"), b"the trunk")
_hf_d = os.path.join(HF.hand, "Twice"); os.makedirs(_hf_d)
hf_final(os.path.join(_hf_d, "Twice final.jpg"), b"saved to the finals folder by hand already")
hf_final(os.path.join(HF.finals, "S50 Pro", "Another name.jpg"), b"saved to the finals folder by hand already")
with open(os.path.join(_hf_d, "_telescope.txt"), "w") as f:
    f.write("S50 Pro\n")
_hf_hand_env = {"ASTRO_HARVEST_ROOTS": HF.hand}
_hf_hand_before = hf_tree(HF.hand)
_h8 = HF.run("--harvest-finals", extra_env=_hf_hand_env)
_h8o = _h8.stdout + _h8.stderr
_hf_hand_after = hf_tree(HF.hand)
with open(os.path.join(_hf_e, "_telescope.txt"), "w") as f:
    f.write("S50 Pro")
_h9 = HF.run("--harvest-finals", extra_env=_hf_hand_env)
_h9o = _h9.stdout + _h9.stderr
with open(os.path.join(_hf_e, "_telescope.txt"), "w") as f:
    f.write("../outside")
hf_final(os.path.join(_hf_e, "ET_10_final.jpg"), b"another")
_h10 = HF.run("--harvest-finals", extra_env=_hf_hand_env)
_hf_t = probe(HF.env, "c = m.load_contract()\nt, how = m.resolve_target(c, 'LDN 1295')\nt2, _ = m.resolve_target(c, 'Giraffe Nebula')\n"
                      "print(json.dumps([t and t['id'], t and t['name'], t2 and t2['id']]))\n")
check("HF (1.19.1) a project folder made by hand (ASTRO_HARVEST_ROOTS): its telescope is found by hashing a few of its "
      "frames and looking them up in the ledger, and the final lying directly in it is copied to that telescope's "
      "folder; a 'final' deeper inside it, and a folder whose only finals are deep inside (Mac Transfer), are not "
      "touched or mentioned; nothing in the hand-made folders changes",
      lambda: os.listdir(os.path.join(HF.finals, "S50 Pro at Starfront", "LDN 1295")).count("Giraffe_Nebula_Final_V1.jpg") == 1
      and open(os.path.join(HF.finals, "S50 Pro at Starfront", "LDN 1295", "Giraffe_Nebula_Final_V1.jpg"), "rb").read() == b"the giraffe"
      and "an old final.jpg" not in _h8o and "Mac Transfer" not in _h8o
      and not any("M27" in n or "old final" in n for _dp, _dn, fns in os.walk(HF.finals) for n in fns)
      and "Giraffe_Nebula_Final_V1.jpg" in _h8o and _hf_hand_after == _hf_hand_before,
      _h8o[-1800:])
check("HF (1.19.1) a hand-made folder with no frames to tell by is left alone and told to put a _telescope.txt in it; "
      "with that file naming a folder directly under Final Astro Images its final is copied there; a _telescope.txt "
      "that points outside is refused and nothing more is copied",
      lambda: "Elephant: left alone." in _h8o and "_telescope.txt" in _h8o
      and os.listdir(os.path.join(HF.finals, "S50 Pro", "Elephant")) == ["ET_09_SHO_final.jpg"]
      and "copied and read back: ET_09_SHO_final.jpg" in _h9o
      and "Elephant: left alone." in _h10.stdout + _h10.stderr and "is not a folder directly under" in _h10.stdout + _h10.stderr
      and not os.path.exists(os.path.join(HF.root, "outside")),
      (_h9o + _h10.stdout + _h10.stderr)[-1500:])
check("HF (1.19.1) a final whose exact bytes are already somewhere in Final Astro Images, under another name, is not "
      "copied again and the run says where it is; and the contract knows LDN 1295 as the Giraffe Nebula",
      lambda: "already in Final Astro Images as S50 Pro/Another name.jpg: Twice final.jpg is not copied again" in _h8o
      and not os.path.exists(os.path.join(HF.finals, "S50 Pro", "Twice"))
      and _hf_t == ["LDN1295", "Giraffe Nebula", "LDN1295"],
      _h8o[-1200:] + json.dumps(_hf_t))
# ── Chain HF2 (the review of 1.19.x): the harvest's edges, one rule of the engine each ──
print("\n── Chain HF2: the harvest's edges (grace, names, links, folders, the copy itself, the report, the nightly) ──")
HG = sfp_env("HG", darks=0)
HG.finals = os.path.join(HG.root, "finals")
for _d in ("S50 Pro at Starfront", "_old S50 Pro at Starfront", "S30 Pro", "S30 Pro prints", "S50 and S30 together",
           os.path.join("S50 Pro", "Nested")):
    os.makedirs(os.path.join(HG.finals, _d))
HG.env.update({"ASTRO_FINALS_DIR": HG.finals})
HG_SF = ("ZWO Seestar S50 Pro (Starfront)", "Seestar S50 Pro (Starfront)")
_hg_rows = {}
_hg_soon = time.strftime("%Y-%m-%d", time.localtime(time.time() + 2 * 86400))     # a night after any final saved today
def hg_project(landing, name, cam=HG_SF, n=2, finals=("final.jpg",), night="2026-11-05", tweak=None):
    """A project folder in a landing folder: n frames in the ledger (verified on the archive unless tweaked) and its finals."""
    proj = os.path.join(landing, name)
    day = os.path.join(proj, f"{name}_sub Day 1")
    os.makedirs(day)
    for i in range(n):
        fn = f"Light_{name}_30.0s_IRCUT_{night.replace('-', '')}-21{i:02d}00.fit"
        data = f"{name}{i}".encode() * 10
        with open(os.path.join(day, fn), "wb") as f:
            f.write(data)
        r = {"filename": fn, "target": name, "displayName": name, "night": night, "sourceType": "sub",
             "exposureSeconds": 30.0, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "device": "seestar",
             "camera": cam[0], "scope": cam[1], "dest": day,
             "archiveLocation": f"X/{name}/{name}_sub Day 1/{fn}", "archiveVerifiedAt": "2026-11-07T04:00:00Z"}
        if tweak:
            tweak(i, r)
        _hg_rows[f"{name}/{fn}"] = r
    for fin in finals:
        hf_final(os.path.join(proj, f"{name} {fin}"), f"picture of {name} as {fin}".encode())
    return proj
_hg_ldn = hg_project(HG.sfdest, "LDN 1295")
hg_project(HG.sfdest, "_old M 81")                                   # a folder set aside with '_': never a project
hg_project(HG.sfdest, "Finale", finals=())                           # its FRAMES have 'final' in their names; no picture
_hg_ic = hg_project(HG.sfdest, "IC 443", finals=("final.jpg", "final.tif"))
os.utime(os.path.join(_hg_ic, "IC 443 final.tif"), None)             # one old final, one saved just now
def _hg_unproven(i, r):
    if i == 0: r.pop("archiveVerifiedAt")
    if i == 1: r.pop("archiveLocation")
    if i == 2: r["size"] += 1
hg_project(HG.sfdest, "M 31", n=3, tweak=_hg_unproven)
hg_project(HG.sfdest, "Zed 9")                                       # a name the contract does not know
hg_project(HG.sfdest, "M 33", night=_hg_soon)                        # frames from after its finished picture
hg_project(HG.sfdest, "NGC 7000", cam=("ZWO Mystery Scope", "Mystery Scope"))       # a telescope the contract does not know
def _hg_two(i, r):
    if i == 1: r.update({"camera": "ZWO Seestar S30 Pro", "scope": "Seestar S30 Pro"})
hg_project(HG.sfdest, "M 42", tweak=_hg_two)                         # frames from two telescopes in one folder
os.makedirs(os.path.join(HG.sfdest, "NoRows"))
hf_final(os.path.join(HG.sfdest, "NoRows", "NoRows final.jpg"), b"whose frames?")
hg_project(HG.sdest30, "M 1", cam=("ZWO Seestar S30 Pro", "Seestar S30 Pro"))        # two folders name the S30 Pro
_hg_m13 = hg_project(HG.sdest50, "M 13", cam=("ZWO Seestar S50", "Seestar S50"))     # only a shared folder names the S50
shutil.copy2(os.path.join(_hg_m13, "M 13 final.jpg"), os.path.join(_hg_m13, "M 13 final copy.jpg"))   # the same bytes twice
hg_project(HG.dest, "M 51", cam=("ZWO ASI585MC Air", "Askar FRA400"))                # an ASIAir project: not harvested yet
HG.hand = os.path.join(HG.root, "pdrive")
def hg_hand(name, telescope=None, frames=(), final=True):
    d = os.path.join(HG.hand, name)
    os.makedirs(d)
    for src in frames:
        shutil.copy(src, d)
    if final:
        hf_final(os.path.join(d, f"{name} final.jpg"), f"by hand: {name}".encode())
    if telescope is not None:
        with open(os.path.join(d, "_telescope.txt"), "w") as f:
            f.write(telescope)
    return d
_hg_f_ldn = os.path.join(_hg_ldn, "LDN 1295_sub Day 1", "Light_LDN 1295_30.0s_IRCUT_20261105-210000.fit")
_hg_f_m13 = os.path.join(_hg_m13, "M 13_sub Day 1", "Light_M 13_30.0s_IRCUT_20261105-210000.fit")
hg_hand("Hand", frames=(_hg_f_ldn,))
hg_hand("_archive", telescope="S50 Pro")
hg_hand("$RECYCLE.BIN", telescope="S50 Pro")
hg_hand("Deep", telescope="S50 Pro/Nested")
hg_hand("Dot", telescope=".")
hg_hand("Mixed", frames=(_hg_f_ldn, _hg_f_m13))
_hg_str = hg_hand("Stranger")
with open(os.path.join(_hg_str, "Light_unknown.fit"), "wb") as f:
    f.write(b"a frame no ledger knows")
_hg_links = True
try:                                                                 # links and junctions are never followed
    os.makedirs(os.path.join(HG.root, "elsewhere", "inner"))
    hf_final(os.path.join(HG.root, "elsewhere", "inner", "an older final.jpg"), b"behind a link")
    hf_final(os.path.join(HG.root, "elsewhere", "Linked project final.jpg"), b"a linked project")
    os.symlink(os.path.join(HG.root, "elsewhere", "inner"), os.path.join(_hg_ldn, "linked"), target_is_directory=True)
    os.symlink(os.path.join(HG.root, "elsewhere"), os.path.join(HG.sfdest, "Linked project"), target_is_directory=True)
    os.symlink(os.path.join(HG.finals, "S50 Pro"), os.path.join(HG.finals, "Linked finals"), target_is_directory=True)
    hg_hand("ToLink", telescope="Linked finals")
except (OSError, NotImplementedError):
    _hg_links = False
os.makedirs(HG.state, exist_ok=True)
with open(os.path.join(HG.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": _hg_rows}, f)
_hg_env = {"ASTRO_HARVEST_ROOTS": HG.hand}
def hg_last():
    try:
        d = json.load(open(os.path.join(HG.state, "harvest-last.json"), encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {e["project"]: e for e in d.get("projects", [])}
def hg_ds(tid):
    try:
        pj = json.load(open(os.path.join(HG.state, "projects.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return next((d for p in pj.get("projects", []) for d in p.get("datasets", []) if str(d.get("key", "")).startswith(tid + "|")), {})
def hg_said(out, name):
    """The lines a run printed under one project's heading."""
    lines, got, on = out.splitlines(), [], False
    for ln in lines:
        if re.search(r"\[\d+/\d+\] ", ln):
            on = f"] {name}: " in ln
        elif on or f"  {name}: a clean-up " in ln:      # 1.19.2: the clean-up lines come after every copy
            got.append(ln)
    return "\n".join(got)
def hg_under(*parts):
    p = os.path.join(HG.finals, *parts)
    return sorted(os.listdir(p)) if os.path.isdir(p) else None
def hg_exact(top):
    """Every file under top with its size, its date and its bytes' hash: 'unchanged' means all three."""
    return sorted((os.path.relpath(os.path.join(dp, fn), top), os.path.getsize(os.path.join(dp, fn)),
                   os.stat(os.path.join(dp, fn)).st_mtime_ns, hashlib.sha256(open(os.path.join(dp, fn), "rb").read()).hexdigest())
                  for dp, _dn, fns in os.walk(top) for fn in fns)
_hg_before = (hg_exact(os.path.join(HG.root, "dest")), hg_exact(HG.hand))
_g0 = HG.run("--projects")
_hg_ds0 = hg_ds("LDN1295")
_g1 = HG.run("--harvest-finals", extra_env=_hg_env)
_g1o = _g1.stdout + _g1.stderr
_hg1 = hg_last()
_hg_ds1, _hg_ds1z = hg_ds("LDN1295"), hg_ds("M33")
check("HF2 the grace period is counted from the NEWEST final (IC 443: one old, one saved just now, is left alone and "
      "neither is copied); a frame the ledger knows is never a final, whatever its name (Finale's frames, 'final' in "
      "every one, make no project); a project folder with a final and no frame in the ledger, one from a telescope the "
      "contract does not know, and one with frames from two telescopes are each left alone with their OWN reason",
      lambda: "IC 443: left alone. A final was saved in the last 24 hours" in _g1o and hg_under("S50 Pro at Starfront", "IC 443") is None
      and "Finale" not in _g1o and hg_under("S50 Pro at Starfront", "Finale") is None
      and "NoRows: left alone. The ledger has no frame in this folder" in _g1o
      and "NGC 7000: left alone. Its frames are from a telescope the contract does not know." in _g1o
      and "M 42: left alone. Its frames are from more than one telescope, or from one the contract does not know." in _g1o
      and hg_under("S50 Pro at Starfront", "NGC 7000") is None and hg_under("S50 Pro at Starfront", "M 42") is None,
      _g1o[-2500:])
check("HF2 names set aside with '_' (and '$' in a hand-made root) are never projects: in a landing folder, in a "
      "hand-made root (even with a _telescope.txt), and a '_' folder under Final Astro Images is never a telescope's "
      "folder (LDN 1295 goes to the one that counts, not 'more than one folder'); an ASIAir landing folder is not harvested",
      lambda: "_old M 81" not in _g1o and "_archive" not in _g1o and "RECYCLE" not in _g1o and "M 51" not in _g1o
      and hg_under("S50 Pro at Starfront", "LDN 1295") == ["LDN 1295 final.jpg"]
      and hg_under("_old S50 Pro at Starfront") == [] and hg_under("S50 Pro") == ["Nested"]
      and not any("M 51" in n or "_old" in n or "_archive" in n for _dp, dns, fns in os.walk(os.path.join(HG.finals, "S50 Pro at Starfront")) for n in dns + fns),
      _g1o[-2500:])
check("HF2 two folders under Final Astro Images that both name the telescope: the project is left alone and both are "
      "named, nothing goes into either; a folder shared by telescopes is used when it is the only one that names this "
      "one (M 13 on the S50); and the same bytes twice in one project are copied once (the second is 'already there')",
      lambda: "M 1: left alone. More than one folder under" in _g1o and "S30 Pro, S30 Pro prints" in _g1o
      and hg_under("S30 Pro") == [] and hg_under("S30 Pro prints") == []
      and len(hg_under("S50 and S30 together", "M 13")) == 1
      and sorted(x["did"] for x in _hg1["M 13"]["finals"]) == ["copied", "there"],
      _g1o[-2500:] + json.dumps(_hg1.get("M 13"))[:600])
check("HF2 by hand: a _telescope.txt may only name a folder DIRECTLY under Final Astro Images (a path inside one, and "
      "'.', are refused and nothing lands there); frames from two telescopes, or frames no ledger knows, leave the "
      "folder alone with the reason; a good one is copied, marked byHand, and gets no clean-up report",
      lambda: "Deep: left alone." in _g1o and "names 'S50 Pro/Nested', which is not a folder directly under" in _g1o
      and hg_under("S50 Pro", "Nested") == [] and "Dot: left alone." in _g1o and hg_under("Dot") is None
      and "Mixed: left alone. Its frames are from more than one telescope" in _g1o
      and "Stranger: left alone. None of its frames is in this computer's ledger" in _g1o
      and hg_under("S50 Pro at Starfront", "Hand") == ["Hand final.jpg"]
      and _hg1["Hand"].get("byHand") is True and _hg1["Hand"].get("cleanup", 0) is None
      and _hg1["LDN 1295"].get("byHand") is False,
      _g1o[-2500:])
if _hg_links:
    check("HF2 links are never followed: a final behind a linked folder inside a project is not copied, a linked "
          "project folder is not a project, and a _telescope.txt that names a link under Final Astro Images is refused",
          lambda: "an older final" not in _g1o and "Linked project" not in _g1o
          and not any("older final" in n or "Linked project" in n for _dp, _dn, fns in os.walk(HG.finals) for n in fns)
          and "ToLink: left alone." in _g1o and hg_under("S50 Pro") == ["Nested"],
          _g1o[-2500:])
else:
    skip("HF2 links are never followed (this account cannot make a link)")
check("HF2 the clean-up report's gates, one at a time: a frame counts as verified only with BOTH its archive place and "
      "its verified date and the ledger's size (M 31: 3 of 3 not verified); a project the To process list has as not "
      "Done is blocked with that word; one the list does not know (Zed 9) is blocked for that; and (1.19.2) the "
      "reports are worked out AFTER the list is rebuilt, so LDN 1295, not Done before this run, is clear in it",
      lambda: _hg1["M 31"]["cleanup"]["subs"] == 3 and _hg1["M 31"]["cleanup"]["subsNotVerified"] == 3
      and _hg_ds0.get("status") not in (None, "done")
      and _hg1["LDN 1295"]["cleanup"]["blockedBy"] == [] and _hg1["LDN 1295"]["cleanup"]["wouldClear"] is True
      and _hg1["Zed 9"]["cleanup"]["blockedBy"][0] == "the To process list does not know this project"
      and all("does not know" in b for b in _hg1["Zed 9"]["cleanup"]["blockedBy"])     # 1.19.3: its unknown name is said too
      and _hg1["M 31"]["cleanup"]["wouldClear"] is False and _hg1["Zed 9"]["cleanup"]["wouldClear"] is False,
      json.dumps({k: v.get("cleanup") for k, v in _hg1.items()})[:1800])
_g2 = HG.run("--harvest-finals", extra_env=_hg_env)
_g2o = _g2.stdout + _g2.stderr
_hg2 = hg_last()
_hg_after = (hg_exact(os.path.join(HG.root, "dest")), hg_exact(HG.hand))
check("HF2 after a --projects, a harvest that copied and one that did not, every file in every landing folder and "
      "every hand-made folder is as it was: the same names, sizes, DATES and BYTES (not only the same sizes)",
      lambda: _hg_after == _hg_before and len(_hg_before[0]) > 20 and len(_hg_before[1]) > 8, "")
hf_final(os.path.join(_hg_ldn, "LDN 1295 final print.tif"), b"one more, not copied yet")
_g3 = HG.run("--harvest-finals", "--dry-run", extra_env=_hg_env)
_g3o = _g3.stdout + _g3.stderr
check("HF2 the copy rebuilds the To process list by itself (LDN 1295 was not Done before the run and is Done after "
      "it); the next run then says what a clean-up WOULD free for it (2 frames, all verified; wouldClear) and still "
      "deletes nothing; M 33, whose frames came after its picture, is Done and blocked for the new frames; and with a "
      "final not copied yet (a dry run) the report says that stands in the way",
      lambda: _hg_ds1.get("status") == "done"
      and _hg2["LDN 1295"]["cleanup"]["wouldClear"] is True and _hg2["LDN 1295"]["cleanup"]["blockedBy"] == []
      and _hg2["LDN 1295"]["cleanup"]["subs"] == 2 and "a clean-up would free" in hg_said(_g2o, "LDN 1295")
      and "2 files the importer landed, all verified on the archive. (Report only: nothing is deleted.)" in hg_said(_g2o, "LDN 1295")
      and "a clean-up would free" not in hg_said(_g2o, "M 33") and "a clean-up would free" not in hg_said(_g2o, "Zed 9")
      and _hg_ds1z.get("status") == "done"
      and _hg2["M 33"]["cleanup"]["blockedBy"] == ["new frames have arrived since its finished picture"]
      and "would copy: LDN 1295 final print.tif" in hg_said(_g3o, "LDN 1295") and "a clean-up would free" not in hg_said(_g3o, "LDN 1295")
      and "a clean-up would not touch it yet: not every final is copied and read back yet" in hg_said(_g3o, "LDN 1295")
      and os.path.isfile(os.path.join(_hg_ldn, "LDN 1295_sub Day 1", os.path.basename(_hg_f_ldn))),
      (hg_said(_g2o, "LDN 1295") + " | " + hg_said(_g2o, "M 33") + " | " + hg_said(_g3o, "LDN 1295") + json.dumps([_hg_ds0.get("status"), _hg_ds1.get("status"), _hg_ds1z.get("status"), _hg_ds1z.get("new_frames_since_final")])))
_hg_c = probe(HG.env,
    f"d = os.path.join({HG.finals!r}, 'S50 Pro', 'Nested')\n"
    f"src = os.path.join({HG.root!r}, 'c final.jpg')\n"
    "open(src, 'wb').write(b'the new picture')\n"
    "out = {}\n"
    # 1. the same name and the same bytes there, with no index to lean on: nothing to do, no v2
    "open(os.path.join(d, 'c final.jpg'), 'wb').write(b'the new picture')\n"
    "out['same'] = m._harvest_copy(src, d, 'c final.jpg', False, index={})\n"
    "out['sameDir'] = sorted(os.listdir(d))\n"
    # 2. a file that appears under the chosen name between the look and the write is never written over
    "open(os.path.join(d, 'r final.jpg'), 'wb').write(b'someone else got there first')\n"
    # (M5, 1.19.3: the test used to hide the file from os.path.exists, which the copy never asks; it hides it
    # from lexists, the look the copy does make, so only a rename that refuses a taken name can save the file)
    "real = m.os.path.lexists\n"
    "m.os.path.lexists = lambda p: False if str(p).endswith('r final.jpg') else real(p)\n"
    "try:\n"
    "    out['race'] = m._harvest_copy(src, d, 'r final.jpg', False, index={})\n"
    "finally:\n"
    "    m.os.path.lexists = real\n"
    "out['raceBytes'] = open(os.path.join(d, 'r final.jpg'), 'rb').read().decode()\n"
    # 3. a copy that reads back differently is a failure, said so, and the next run writes a fresh one beside it
    "real_copy = m._copy_new\n"
    "m._copy_new = lambda s, t: open(t, 'xb').write(b'damaged on the way')\n"
    "out['bad'] = m._harvest_copy(src, d, 'b final.jpg', False, index={})\n"
    "m._copy_new = real_copy\n"
    "out['again'] = m._harvest_copy(src, d, 'b final.jpg', False, index={})\n"
    "out['dir'] = sorted(os.listdir(d))\n"
    "print(json.dumps(out))\n")
check("HF2 the copy itself: the same name with the same bytes is 'there' even without the index (no v2 written); a "
      "file that turns up under the name between the look and the write is NOT written over (that file's bytes "
      "stand); a copy that reads back differently is 'failed' with the reason and left as a .harvest-partial, never "
      "under the picture's name, so the next run writes the picture under its real name",
      lambda: _hg_c["same"]["did"] == "there" and _hg_c["same"]["as"].endswith("c final.jpg") and _hg_c["sameDir"] == ["c final.jpg"]
      and _hg_c["race"]["did"] == "failed" and "another program made" in _hg_c["race"]["why"]
      and _hg_c["raceBytes"] == "someone else got there first"
      and _hg_c["bad"]["did"] == "failed" and "read back differently" in _hg_c["bad"]["why"] and _hg_c["bad"]["partial"].endswith(".harvest-partial")
      and _hg_c["again"]["did"] == "copied" and _hg_c["again"]["as"] == "b final.jpg"
      and sum(n.endswith(".harvest-partial") for n in _hg_c["dir"]) == 2        # the race's and the damaged one's
      and [n for n in _hg_c["dir"] if not n.endswith(".harvest-partial")] == ["b final.jpg", "c final.jpg", "r final.jpg"],
      json.dumps(_hg_c)[:1500])
# the nightly: the harvest is a step of --pc-nightly, only with Final Astro Images there, and a project left alone is not a failed night
HFN = pl_pc_env("HFN", {"a": pl_snap_row("M 31", "M 31", "2026-09-01", "aa" * 32)})
HFN.env.update(PCX)
os.makedirs(os.path.join(HFN.archive, "S30P"), exist_ok=True)
HFN.hand = os.path.join(HFN.root, "pdrive")
os.makedirs(os.path.join(HFN.hand, "Elephant")); os.makedirs(os.path.join(HFN.hand, "No telescope"))
hf_final(os.path.join(HFN.hand, "Elephant", "ET final.jpg"), b"the trunk")
with open(os.path.join(HFN.hand, "Elephant", "_telescope.txt"), "w") as f:
    f.write("S50 Pro")
hf_final(os.path.join(HFN.hand, "No telescope", "NT final.jpg"), b"whose?")
_hfn_env = {"ASTRO_HARVEST_ROOTS": HFN.hand}
_n0 = HFN.run("--pc-nightly", "--max-minutes", "0", extra_env=_hfn_env)          # Final Astro Images is not there
_hfn0 = pc_json(HFN.archive, "nightly-status.json")
os.makedirs(os.path.join(HFN.root, "finals", "S50 Pro"))
_n1 = HFN.run("--pc-nightly", "--max-minutes", "0", extra_env=_hfn_env)
_hfn1 = pc_json(HFN.archive, "nightly-status.json")
_n2 = HFN.run("--pc-nightly", "--max-minutes", "0", extra_env=_hfn_env)
_hfn2 = pc_json(HFN.archive, "nightly-status.json")
_hfn_al = probe(HFN.env, "print(json.dumps([a['kind'] for a in m.active_alarms()]))\n")
check("HF2 --pc-nightly: with no Final Astro Images folder there is no harvest step and the night is clean; with it, "
      "the harvest runs after the first publish and before the hash, copies the final, and the list is published "
      "again (publish-harvest); a project left alone (no telescope known) is said and does NOT fail the step or the "
      "night (ok, exit 0, no alarm); a night with nothing new to copy has the step and no second publish",
      lambda: _n0.returncode == 0 and _hfn0.get("ok") is True and "harvest" not in _hfn0["steps"]
      and _n1.returncode == 0 and _hfn1.get("ok") is True and _hfn1["steps"]["harvest"]["ok"] is True
      and [s for s in _hfn1["steps"] if s in ("publish", "harvest", "publish-harvest", "hash")] == ["publish", "harvest", "publish-harvest", "hash"]
      and open(os.path.join(HFN.root, "finals", "S50 Pro", "Elephant", "ET final.jpg"), "rb").read() == b"the trunk"
      and "No telescope: left alone." in _n1.stdout + _n1.stderr
      and _n2.returncode == 0 and _hfn2.get("ok") is True and _hfn2["steps"]["harvest"]["ok"] is True
      and "publish-harvest" not in _hfn2["steps"] and _hfn2.get("failedRuns") == 0 and _hfn_al == [],
      f"{_n0.returncode} {_hfn0.get('steps')} | {_n1.returncode} {_hfn1.get('steps')} | {_hfn2.get('steps')} {_hfn_al} "
      + (_n1.stdout + _n1.stderr)[-700:])
# 1.19.2: what the eight reviewers of 14 Dec found in the harvest, each held by a check
HG = sfp_env("HG", darks=0)
HG.finals = os.path.join(HG.root, "finals")
os.makedirs(os.path.join(HG.finals, "S50 Pro at Starfront")); os.makedirs(os.path.join(HG.finals, "S50 Pro"))
HG.hand = os.path.join(HG.root, "pdrive"); os.makedirs(HG.hand)
HG.env.update({"ASTRO_FINALS_DIR": HG.finals, "ASTRO_HARVEST_ROOTS": '"' + HG.hand + '" ; ' + os.path.join(HG.root, "no-such-folder")})
def hg_project(name, finals):
    proj = os.path.join(HG.sfdest, name); day = os.path.join(proj, f"{name}_sub Day 1"); os.makedirs(day)
    fn = f"Light_{name}_30.0s_IRCUT_20261105-210000.fit"
    with open(os.path.join(day, fn), "wb") as f:
        f.write(name.encode() * 20)
    row = {"filename": fn, "target": name, "displayName": name, "night": "2026-11-05", "sourceType": "sub", "exposureSeconds": 30.0,
           "size": len(name.encode()) * 20, "sha256": hashlib.sha256(name.encode() * 20).hexdigest(), "device": "seestar",
           "camera": "ZWO Seestar S50 Pro (Starfront)", "scope": "Seestar S50 Pro (Starfront)", "dest": day,
           "archiveLocation": f"S50P-Starfront/{name}/{fn}", "archiveVerifiedAt": "2026-11-07T04:00:00Z"}
    jp = dict(row, filename=fn[:-4] + ".jpg", sourceType="sub-jpg", size=3, sha256=hashlib.sha256(b"jpg").hexdigest())
    jp.pop("archiveLocation"); jp.pop("archiveVerifiedAt")
    with open(os.path.join(day, jp["filename"]), "wb") as f:
        f.write(b"jpg")
    for fin, data in finals.items():
        hf_final(os.path.join(proj, fin), data)
    return proj, {f"{name}/{fn}": row, f"{name}/{jp['filename']}": jp}
_hg_rows = {}
_hg_a, r = hg_project("M 1", {"M 1 final.jpg": b"crab one", "M 1 final.fit": b"F" * 4096}); _hg_rows.update(r)
_hg_b, r = hg_project("M 2", {"M 2 final.jpg": b"locked away", "empty final.tif": b""}); _hg_rows.update(r)
_hg_c, r = hg_project("M 3", {"M 3 final.fit": b"G" * 4096}); _hg_rows.update(r)       # the same SIZE as M 1's fit
os.makedirs(os.path.join(_hg_a, "PIX", "registered"))
hf_final(os.path.join(_hg_a, "PIX", "registered", "Light_M1_final_r.xisf"), b"a registered frame, no finished picture")
os.makedirs(HG.state, exist_ok=True)
with open(os.path.join(HG.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": _hg_rows}, f)
# an earlier, cut-off copy under the real name, and an unfinished one under a partial's name
os.makedirs(os.path.join(HG.finals, "S50 Pro at Starfront", "M 1"))
with open(os.path.join(HG.finals, "S50 Pro at Starfront", "M 1", "M 1 final.jpg"), "wb") as f:
    f.write(b"crab")
with open(os.path.join(HG.finals, "S50 Pro at Starfront", "M 1", "M 1 final.fit.4242.harvest-partial"), "wb") as f:
    f.write(b"FFFF")
# hand-made folders: a UTF-16 _telescope.txt as PowerShell's '>' writes it; one that names a drive; one in Final Astro Images
for _n, _txt in (("Elephant", "S50 Pro\r\n".encode("utf-16")), ("Drive", b"C:"), ("Case", b"\xef\xbb\xbfs50 pro\r\nnotes below\r\n")):
    os.makedirs(os.path.join(HG.hand, _n))
    hf_final(os.path.join(HG.hand, _n, f"{_n} final.jpg"), f"picture of {_n}".encode())
    with open(os.path.join(HG.hand, _n, "_telescope.txt"), "wb") as f:
        f.write(_txt)
_hg1 = probe(HG.env,
    "real = m.sha256_of\n"
    "def sha(p, *a, **k):\n"
    "    if os.path.basename(p) == 'M 2 final.jpg' and 'dest' in p:\n"
    "        raise PermissionError(13, 'The process cannot access the file because it is being used by another process')\n"
    "    return real(p, *a, **k)\n"
    "m.sha256_of = sha\n"
    "r = m.run_harvest_finals(m.State())\n"
    "print(json.dumps({'ok': r['ok'], 'copied': r['copied'], 'busy': r['busy'], 'failed': r['failed'], 'skipped': r['skipped'], 'notes': r['notes'],\n"
    "                  'projects': {e['project']: e for e in r['projects']}}, default=str))\n")
_hg_m1 = os.path.join(HG.finals, "S50 Pro at Starfront", "M 1")
_hg_tree1 = hf_tree(HG.finals)
_hg_last1 = json.load(open(os.path.join(HG.state, "harvest-last.json"))) if os.path.exists(os.path.join(HG.state, "harvest-last.json")) else {}
check("HG (1.19.2) a final another program holds open is 'left for the next run': the other projects are still copied, "
      "the record is written, and it is no failure (ok, nothing failed); an empty file named final is no final and is "
      "said; a frame named '..._final_r.xisf' under PIX/registered is no final",
      lambda: _hg1.get("ok") is True and _hg1.get("busy") == 1 and _hg1.get("failed") == 0
      and [f["did"] for f in _hg1["projects"]["M 2"]["finals"]] == ["busy"]
      and "M 3 final.fit" in os.listdir(os.path.join(HG.finals, "S50 Pro at Starfront", "M 3"))
      and _hg_last1.get("busy") == 1 and not any("empty final" in f["name"] for e in _hg1["projects"].values() for f in e["finals"])
      and not any("final_r" in n for _dp, _dn, fns in os.walk(HG.finals) for n in fns),
      json.dumps(_hg1)[:1800])
check("HG (1.19.2) a copy never sits half-written under a picture's name: each is written as '<name>.<pid>.harvest-partial', "
      "read back, then given its real name (none is left after a good run except the one an earlier run left, which is "
      "named as unfinished and 'yours to delete'); a cut-off copy already under the real name is named too, left as it "
      "is, and the picture goes beside it as v2",
      lambda: sorted(os.listdir(_hg_m1)) == ["M 1 final v2.jpg", "M 1 final.fit", "M 1 final.fit.4242.harvest-partial", "M 1 final.jpg"]
      and open(os.path.join(_hg_m1, "M 1 final.jpg"), "rb").read() == b"crab"
      and open(os.path.join(_hg_m1, "M 1 final v2.jpg"), "rb").read() == b"crab one"
      and open(os.path.join(_hg_m1, "M 1 final.fit"), "rb").read() == b"F" * 4096
      and _hg1["projects"]["M 1"].get("partials") == ["M 1 final.fit.4242.harvest-partial"]
      and any(f.get("stub") == "M 1 final.jpg" for f in _hg1["projects"]["M 1"]["finals"])
      and sum(n.endswith(".harvest-partial") for _dp, _dn, fns in os.walk(HG.finals) for n in fns) == 1,
      json.dumps(_hg1["projects"].get("M 1"))[:1200] + str(os.listdir(_hg_m1)))
check("HG (1.19.2) _telescope.txt as Windows saves it (UTF-16 from PowerShell's '>', or UTF-8 with a BOM, CRLF, another "
      "letter case, notes on a second line) is read and matched to the real folder's own spelling; one that names a "
      "drive ('C:') is refused, with the real folders listed; a root in quotes works and one that is not there is said",
      lambda: os.listdir(os.path.join(HG.finals, "S50 Pro", "Elephant")) == ["Elephant final.jpg"]
      and os.listdir(os.path.join(HG.finals, "S50 Pro", "Case")) == ["Case final.jpg"]
      and "is not a folder directly under" in str(_hg1["projects"]["Drive"].get("skipped")) and "S50 Pro at Starfront" in str(_hg1["projects"]["Drive"].get("skipped"))
      and not any("Drive" in dp for dp, _dn, _fn in os.walk(HG.root) if "finals" in dp)
      and any("no-such-folder" in n and "not a folder" in n for n in _hg1.get("notes") or []),
      json.dumps(_hg1["projects"].get("Drive"))[:600] + json.dumps(_hg1.get("notes")))
_hg2 = HG.run("--harvest-finals")
_hg_last2 = json.load(open(os.path.join(HG.state, "harvest-last.json")))
_hg_m1e = next(e for e in _hg_last2["projects"] if e["project"] == "M 1")
check("HG (1.19.2) a second night reads no picture again (the hashes are remembered by path, size and date: 0 bytes "
      "read where the first run read them all), copies only what was left for it (M 2, now readable), changes nothing "
      "else, and exits 0 though projects were left alone; the clean-up report counts the frame, not its JPEG preview "
      "(never sent to the archive), so a preview blocks nothing",
      lambda: _hg2.returncode == 0 and "1 final copied" in _hg2.stdout + _hg2.stderr
      # 1.19.3 (M1): besides the one new picture, only the finals of projects about to be called clear are
      # read, each and its copy once, in this run; nothing else is read again
      and _hg_last2.get("bytesRead") == len(b"locked away") + 2 * sum(
          f["bytes"] for e in _hg_last2["projects"] if (e.get("cleanup") or {}).get("finalsRead")
          for f in e["finals"] if f["did"] == "there")
      and [x for x in hf_tree(HG.finals) if "M 2" not in x[0]] == [x for x in _hg_tree1 if "M 2" not in x[0]]
      and _hg_m1e["cleanup"]["subs"] == 1 and _hg_m1e["cleanup"]["previews"] == 1 and _hg_m1e["cleanup"]["subsNotVerified"] == 0,
      (_hg2.stdout + _hg2.stderr)[-1200:] + json.dumps(_hg_m1e.get("cleanup")))
_hg3 = HG.run("--harvest-finals", extra_env={"ASTRO_HARVEST_ROOTS": os.path.dirname(HG.root)})
_hg4 = HG.run("--harvest-finals", extra_env={"ASTRO_HARVEST_ROOTS": HG.root})
_hg5 = probe(HG.env,
    "c = m.load_contract()\n"
    "g = lambda v: (m._CONFIG.__setitem__('ASTRO_HARVEST_GRACE_HOURS', v), os.environ.pop('ASTRO_HARVEST_GRACE_HOURS', None), m.harvest_grace_hours())[2]\n"
    "f = lambda rigs, folder: m._final_candidates({'rigs': rigs, 'folder_scopes': folder, 'folder_roots': set()}, [('FRA400', {}), ('107PHQ', {})])\n"
    "open(os.path.join(m.CONTRACT_DIR, 'targets.json.new'), 'w').write(json.dumps({'targets': [{'id': 'M1'}, {'id': 'NEWONE'}]}))\n"
    "open(os.path.join(m.STATE_DIR, 'capture-state.json'), 'w').write('{}')\n"
    "print(json.dumps({'grace': [g(0), g('0'), g(None), g('abc'), g(float('inf')), g(-5), g(6)],\n"
    " 'rigs': [m._rigs_in(x, c) for x in ('S50 Pro (Texas)', 'Seestar S50 Pro at Starfront', 'PHQ107', 'S50 Pro', 'Seestar S50P-Starfront (Texas)')],\n"
    " 'shared': f([], ['FRA400', '107PHQ']), 'named': f(['107PHQ'], ['FRA400', '107PHQ']), 'both': f(['FRA400', '107PHQ'], []),\n"
    " 'elephant': (m._final_target(c, 'ET_09_SHO_final', ['ZWO', 'Elephant'])[0] or {}).get('id'),\n"
    " 'new': [w for w in m.load_contract()['warnings'] if '.new' in w],\n"
    " 'capnotes': m.load_capture_state(verbose=True)[1], 'hours': [m._hours_words(8100), m._hours_words(8099), m._hours_words(3600)]}))\n")
check("HG (1.19.2) test mode confines ASTRO_HARVEST_ROOTS (a root outside the test root stops the run, exit 3); a "
      "hand root that holds Final Astro Images, the landing folders and the state folder offers none of them as a "
      "project; a grace of 0 in config.json is 0 (it read as 24) and a value that is no number is 24",
      lambda: _hg3.returncode == 3 and "outside the test root" in _hg3.stdout + _hg3.stderr
      and _hg4.returncode == 0 and not re.search(r"\] (finals|dest|state|S50 Pro[^:]*): \d+ final", _hg4.stdout)
      and ": left alone." not in _hg4.stdout + _hg4.stderr
      and _hg5.get("grace") == [0.0, 0.0, 24.0, 24.0, 24.0, 0.0, 6.0],
      f"rc3={_hg3.returncode} rc4={_hg4.returncode} " + (_hg3.stdout + _hg3.stderr)[-300:] + (_hg4.stdout + _hg4.stderr)[-900:] + json.dumps(_hg5.get("grace")))
check("HG (1.19.2) names: 'Texas' means the Starfront S50 Pro ('S50 Pro (Texas)' read as the home one), five words are "
      "read as one name, 'PHQ107' is the 107PHQ; a FOLDER named for both Askars marks neither dataset (it is listed as "
      "shared) while a file name naming one still wins; 'Elephant' is the Elephant's Trunk; a contract file left "
      "beside an edited one as '.new' is said, with what it adds; an emptied capture-state.json is no fault; hours "
      "round half up as the page does",
      lambda: _hg5.get("rigs") == [["S50P-STARFRONT"], ["S50P-STARFRONT"], ["107PHQ"], ["S50P"], ["S50P-STARFRONT"]]
      and _hg5["shared"] == [[], ["shared-final", ["FRA400", "107PHQ"]], None] and _hg5["named"][0] == ["107PHQ"]
      and _hg5["both"][0] == ["FRA400", "107PHQ"] and _hg5["elephant"] == "IC1396"
      and len(_hg5["new"]) == 1 and "NEWONE" in _hg5["new"][0] and "M1," not in _hg5["new"][0]
      and _hg5["capnotes"] == [] and _hg5["hours"] == ["2.3 h", "2.2 h", "1.0 h"],
      json.dumps(_hg5)[:1500])
# 1.19.2, the Starfront side: a re-used project name after a format; an empty telescope
SFX = sfp_env("SFX", darks=2)                # this one HAS darks: a format takes them too
SFX.env.pop("STARFRONT_TRUST_WIPED")
SFX.env.update({"STARFRONT_WORKERS": "2", "ASTRO_TEST_UNBUFFERED": "1"})
sfp_roof(SFX)
sfp_sub(SFX, "M 33", "20261105-210000")
_x1 = SFX.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_x_status = os.path.join(SFX.state, "starfront-status.json")
_x_st = json.load(open(_x_status))
_x_st.setdefault("projects", {}).setdefault("M 33", {}).update({"pulled": {"files": 1, "fits": 1}, "pulledAt": "2026-11-06T10:00:00Z",
                                                                  "sourceRehashed": 1, "notifiedReadyAt": "2026-11-06T10:00:00Z"})
with open(_x_status, "w") as f:
    json.dump(_x_st, f)
shutil.rmtree(os.path.join(SFX.mw, "M 33_sub")); shutil.rmtree(os.path.join(SFX.share, "darklibrary")); os.makedirs(os.path.join(SFX.share, "darklibrary"))
sfp_sub(SFX, "M 33", "20261106-210000")
_x2 = SFX.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_x_st2 = json.load(open(_x_status))
shutil.rmtree(os.path.join(SFX.mw, "M 33_sub"))
_x3 = SFX.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_x4 = probe(SFX.env, "r = m.run_starfront_pull_all(now=" + SFP_DAY + ")\nprint(json.dumps(r, default=str))\n")
check("SF12 (1.19.2) a telescope whose dark library HELD files is formatted (darks gone too) and used again: still "
      "'emptied… taken as your telescope', exit 0, no alarm, the new dark library remembered; a project name that is "
      "back holds a new batch, so the old batch's pull record is gone from it; and Pull everything on a telescope the "
      "last scan found empty says that, not 'there is no scan'",
      lambda: _x1.returncode == 0 and _x2.returncode == 0 and "taken as your telescope" in _x2.stdout + _x2.stderr
      and sfp_alarms(SFX)["alarms"] == [] and _x_st2["device"].get("darkFiles") == 0
      and not any(k in _x_st2["projects"]["M 33"] for k in ("pulled", "pulledAt", "sourceRehashed", "notifiedReadyAt"))
      and _x3.returncode == 0 and _x4.get("ok") is False and "found the telescope empty" in str(_x4.get("reason"))
      and "there is no scan" not in str(_x4.get("reason")),
      (_x2.stdout + _x2.stderr)[-900:] + json.dumps(_x_st2.get("projects"))[:500] + json.dumps(_x4, default=str)[:400])
_scu = probe(SFC.env,
    "inv = {'MyWorks/A_sub/a1.fit': {'size': 10, 'project': 'A', 'part': 'subs', 'kind': 'fit'},\n"
    "       'MyWorks/A_sub/a1.jpg': {'size': 3, 'project': 'A', 'part': 'subs', 'kind': 'jpg'},\n"
    "       'MyWorks/A/Stacked_2_A.fit': {'size': 20, 'project': 'A', 'part': 'stacks', 'kind': 'fit'},\n"
    "       'MyWorks/A/Stacked_2_A_thn.jpg': {'size': 1, 'project': 'A', 'part': 'stacks', 'kind': 'thn'}}\n"
    "ch = m.sf_telescope_changes(inv, {}, {'A': {'pulled': {'files': 1, 'fits': 1}, 'pulledAt': '2026-11-20T10:00:00Z'}})\n"
    "print(json.dumps({'gone': ch['gone'], 'notHome': ch['notHome'],\n"
    "  'none': m.sf_telescope_changes({}, {}, {})['known'],\n"
    "  'w0': m.sf_home_words(None, 3), 'w1': m.sf_home_words({'pulled': {'files': 5}}, 5),\n"
    "  'x': m.sf_telescope_changes(inv, {}, {}, home={'MyWorks/A_sub/a1.fit': 10, 'MyWorks/A/Stacked_2_A.fit': 20})['gone'],\n"
    "  'y': m.sf_telescope_changes(inv, {}, {}, home={'MyWorks/A_sub/a1.fit': 10})['gone'],\n"
    "  'z': m.sf_telescope_changes(inv, {}, {}, home={'MyWorks/A_sub/a1.fit': 11})['gone']}))\n")
check("SF6 the report counts only the frames (a .fit, and a stack's JPG; a sub's JPG and a thumbnail are left out); "
      "with the home index (1.11.0) each file gone is looked up by its path and size: all home is safe, a stack "
      "not home is said apart and never makes a sub look lost, a different size is not home; without the index a "
      "smaller count from the last pull is NOT called a loss (Rosette, 28 Nov 2026: a later pull of a thinned "
      "project counts less), only 'never pulled' is; with no earlier scan there is nothing to report",
      lambda: _scu["gone"][0]["fits"] == 2 and _scu["gone"][0]["stackJpgs"] == 0 and _scu["gone"][0]["home"] is None
      and "pulled through the importer on 2026-11-20 (1 .fit files at its last pull)" in _scu["gone"][0]["words"]
      and _scu["notHome"] == [] and _scu["none"] is False
      and _scu["w0"][0] is False and _scu["w1"][0] is True
      and _scu["x"][0]["home"] is True and _scu["x"][0]["words"] == "all 1 sub was home"
      and _scu["y"][0]["home"] is True and "1 of its 1 stack was not" in _scu["y"][0]["words"]
      and _scu["z"][0]["home"] is False and "none of its 1 sub had been brought home" in _scu["z"][0]["words"],
      json.dumps(_scu))

# ── Chain SF, 1.10.8: the roof share's guest sign-in; "ignore the roof today" ──
print("\n── Chain SF, 1.10.8: the roof share signs in as guest by itself; a one-day roof override ──")
SFR = sfp_env("SFR", darks=0)
SFR.env.update({"STARFRONT_WORKERS": "2", "ASTRO_TEST_UNBUFFERED": "1"})
_sfr_subs = [sfp_sub(SFR, "M 31", f"20261105-21{i:02d}00") for i in range(3)]
for _p in _sfr_subs:
    os.utime(_p, (_sfdt(2026, 11, 6, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)
sfq_roof(SFR, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 0, 0))            # closed 18 hours before the test's now
SFR.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_rg = SFR.run("--starfront-pull", "M 31", "--dry-run", extra_env={**SFP_DAY_ENV, "ASTRO_TEST_SF_ROOF_DENY_ONCE": "1"})
_rgn = teh.os_calls(SFR.root, "net-use")
check("SF7 when the roof share refuses this account (Windows error 1326, 'the user name or password is "
      "incorrect', seen 26 Nov 2026) the guest session is opened by itself for the ROOF share and the roof is "
      "read again: the dry run passes every guard, and one 'net-use' call names the roof share",
      lambda: _rg.returncode == 0 and "Dry run: every guard passed" in _rg.stdout
      and "the roof could not be read" not in _rg.stdout + _rg.stderr
      and len(_rgn) == 1 and _rgn[0]["share"] == SFR.roof,
      _rg.stdout + _rg.stderr + json.dumps(_rgn))
sfq_roof(SFR, 15, "Roof Status: OPEN\n", (2026, 11, 7, 0, 0))
_ro1 = SFR.run("--starfront-pull", "M 31", "--dry-run", extra_env=SFP_DAY_ENV)
_ro2 = SFR.run("--starfront-ignore-roof", extra_env=SFP_DAY_ENV)
_ro_file = json.load(open(os.path.join(SFR.state, "starfront-roof-override.json"), encoding="utf-8"))
_ro_until = _sfdt.fromisoformat(_ro_file["until"].replace("Z", "+00:00"))
_ro_now = _sfdt(2026, 11, 7, 18, 0, tzinfo=_sftz.utc)
_ro3 = sfp_pull(SFR, "M 31")
_ro3row = json.loads(open(os.path.join(SFR.state, "starfront-pulls.jsonl"), encoding="utf-8").read().strip().splitlines()[-1])
check("SF7 with the roof open a pull is refused; --starfront-ignore-roof switches the roof check off until "
      "midnight on this computer (said plainly, a frame saved lately still refuses, 'off' ends it), and the pull "
      "then goes ahead with the roof open, says so at its start, and keeps the override in its statistics",
      lambda: _ro1.returncode == 1 and "the B15 roof is open" in _ro1.stderr
      and _ro2.returncode == 0 and "The roof check is OFF for pulls until" in _ro2.stdout + _ro2.stderr
      and "a frame saved in the last 2 hours still refuses a pull" in _ro2.stdout + _ro2.stderr
      and "--starfront-ignore-roof off ends it now" in _ro2.stdout + _ro2.stderr
      and _ro_now < _ro_until <= _ro_now + _sftd(hours=24)
      and _ro3["ok"] is True and _ro3["copied"] == 3 and _ro3row.get("roofOverride") == _ro_file["until"],
      _ro1.stderr + _ro2.stdout + _ro2.stderr + json.dumps(_ro3, default=str)[:900] + json.dumps(_ro3row)[:300])
sfp_sub(SFR, "M 31", "20261107-110000")
os.utime(os.path.join(SFR.mw, "M 31_sub", "Light_M 31_30.0s_IRCUT_20261107-110000.fit"),
         (_sfdt(2026, 11, 7, 17, 30, tzinfo=_sftz.utc).timestamp(),) * 2)              # saved half an hour ago
_ro4 = SFR.run("--starfront-pull", "M 31", "--dry-run", extra_env=SFP_DAY_ENV)
os.utime(os.path.join(SFR.mw, "M 31_sub", "Light_M 31_30.0s_IRCUT_20261107-110000.fit"),
         (_sfdt(2026, 11, 7, 12, 0, tzinfo=_sftz.utc).timestamp(),) * 2)
_ro5 = SFR.run("--starfront-ignore-roof", "off", extra_env=SFP_DAY_ENV)
_ro6 = SFR.run("--starfront-pull", "M 31", "--dry-run", extra_env=SFP_DAY_ENV)
check("SF7 the override never lifts the telescope's own word: with a frame saved 30 minutes ago the pull is still "
      "refused; 'off' ends the override at once ('The roof check is on again') and the open roof refuses again",
      lambda: _ro4.returncode == 1 and "saved a frame 30 minutes ago" in _ro4.stderr
      and _ro5.returncode == 0 and "The roof check is on again" in _ro5.stdout
      and _ro6.returncode == 1 and "the B15 roof is open" in _ro6.stderr,
      _ro4.stdout + _ro4.stderr + _ro5.stdout + _ro6.stderr)
_rw = probe(SFR.env,
    "now = m.datetime(2026, 11, 7, 18, 0, tzinfo=m.timezone.utc)\n"
    "m.SF_PULL_ROOF_EVERY = 0\n"
    "res = {'without': m.sf_pull_watcher(now)()}\n"
    "m.run_starfront_ignore_roof('today', now=now)\n"
    "ov = m.sf_roof_override(now)\n"
    "res['with'] = m.sf_pull_watcher(now)()\n"
    "u = m._parse_utc(ov['until'])\n"
    "res['before'] = bool(m.sf_roof_override(u - m.timedelta(seconds=1)))\n"
    "res['after'] = m.sf_roof_override(u + m.timedelta(seconds=1))\n"
    "print(json.dumps(res, default=str))\n")
check("SF7 a pull already running is not stopped by the open roof while the override is on (and is without it); "
      "the override ends by itself at midnight",
      lambda: "roof has opened" in str(_rw.get("without")) and _rw.get("with") is None
      and _rw.get("before") is True and _rw.get("after") is None,
      json.dumps(_rw))

# ── Chain SF, 1.10.9: the source check can be left for later ──
print("\n── Chain SF, 1.10.9: the second read of the telescope's files can wait ──")
# Brett, 27 Nov 2026, watching 1,204 files being read again: "do we have to do this? Is there not a better,
# more efficient way?" Nothing deletes from the Starfront telescope yet; the clear will need the proof.
SFL = sfp_env("SFL", darks=0)
SFL.env.update({"STARFRONT_WORKERS": "2", "ASTRO_TEST_UNBUFFERED": "1"})
for _i in range(3):
    os.utime(sfp_sub(SFL, "M 33", f"20261105-21{_i:02d}00"), (_sfdt(2026, 11, 6, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)
for _i in range(2):
    os.utime(sfp_sub(SFL, "M 81", f"20261105-22{_i:02d}00"), (_sfdt(2026, 11, 6, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)
sfq_roof(SFL, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 0, 0))
SFL.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_sl1 = SFL.run("--starfront-pull", "M 33", "--source-check-later", extra_env=SFP_DAY_ENV)
_sl1rows = [r for r in SFL.ledger()["files"].values() if r.get("camera") == SFP_CAM and r.get("target") == "M 33"]
_sl1st = sfp_status(SFL)["projects"]["M 33"]
_sl1log = json.loads(open(os.path.join(SFL.state, "starfront-pulls.jsonl"), encoding="utf-8").read().strip().splitlines()[-1])
check("SF8 --source-check-later: the pull copies and checks every copy on this computer, reads nothing again from "
      "the telescope, says so ('Source check left for later … --rehash-only'), the statistics say 'left for "
      "later', the rows are home but not marked proven, and the project is home ('pulled; source check still to do')",
      lambda: _sl1.returncode == 0 and "3 files came home" in _sl1.stdout
      and "Source check left for later (--source-check-later)" in _sl1.stdout and "--rehash-only" in _sl1.stdout
      and "Reading 3 files again from the telescope" not in _sl1.stdout
      and "left for later; --rehash-only reads the copies again" in _sl1.stdout
      and len(_sl1rows) == 3 and not any(r.get("sourceRehashed") for r in _sl1rows)
      and _sl1st["status"] == "pulled-awaiting-clear" and _sl1st["sourceRehashed"] == 0
      and _sl1log.get("sourceCheckLater") is True and _sl1log.get("sourceCheck") is None
      and "M 33 pulled; source check still to do" in _sl1.stdout,
      _sl1.stdout + _sl1.stderr + json.dumps(_sl1log)[:600])
_sl2 = SFL.run("--starfront-pull", "M 33", "--rehash-only", extra_env=SFP_DAY_ENV)
_sl2rows = [r for r in SFL.ledger()["files"].values() if r.get("camera") == SFP_CAM and r.get("target") == "M 33"]
_sl3 = SFL.run("--starfront-pull", "M 81", "--dry-run", extra_env={**SFP_DAY_ENV, "STARFRONT_SOURCE_CHECK": "later"})
_sl4 = SFL.run("--starfront-pull", "M 81", extra_env={**SFP_DAY_ENV, "STARFRONT_SOURCE_CHECK": "later"})
_sl4rows = [r for r in SFL.ledger()["files"].values() if r.get("camera") == SFP_CAM and r.get("target") == "M 81"]
_sl5 = SFL.run("--starfront-pull", "M 81", extra_env=SFP_DAY_ENV)
_sl5rows = [r for r in SFL.ledger()["files"].values() if r.get("camera") == SFP_CAM and r.get("target") == "M 81"]
check("SF8 --rehash-only does the check when wanted (all 3 proven); STARFRONT_SOURCE_CHECK=later in the settings "
      "does the same as the flag for every pull, and the dry run says the check is left for later; without it a "
      "later pull of a project already home runs the check it skipped (nothing copied, both rows proven)",
      lambda: _sl2.returncode == 0 and all(r.get("sourceRehashed") is True for r in _sl2rows)
      and _sl3.returncode == 0 and "Dry run: every guard passed" in _sl3.stdout
      and _sl4.returncode == 0 and "Source check left for later (STARFRONT_SOURCE_CHECK is later)" in _sl4.stdout
      and not any(r.get("sourceRehashed") for r in _sl4rows) and len(_sl4rows) == 2
      and _sl5.returncode == 0 and "0 files to bring home" in _sl5.stdout
      and all(r.get("sourceRehashed") is True for r in _sl5rows),
      _sl2.stdout[-400:] + _sl3.stdout[-500:] + _sl4.stdout[-500:] + _sl5.stdout[-500:] + _sl5.stderr)
_sl6 = probe({**SFL.env, "STARFRONT_SOURCE_CHECK": "sometimes"},
    "print(json.dumps({'v': m.STARFRONT_SOURCE_CHECK, 'later': m.sf_source_check_later()}))\n")
check("SF8 a setting that is neither 'now' nor 'later' keeps the check in the pull (the safe default)",
      lambda: _sl6.get("v") == "now" and _sl6.get("later") is None, json.dumps(_sl6))

# ── Chain SF, 1.11.0: the panel's Starfront page (the live file, Stop, the archive tally, the verdicts) ──
print("\n── Chain SF, 1.11.0: the live file, Stop, the archive tally and the page's verdicts ──")
# Brett, 28 Nov 2026: "does the FITS importer web page give me indication as to what's going on?"
SFQ = sfp_env("SFQ", darks=0)
SFQ.env.update({"STARFRONT_WORKERS": "2", "ASTRO_TEST_UNBUFFERED": "1", "ASTRO_TEST_SF_TIME_SCALE": "0.001"})
os.makedirs(os.path.join(SFQ.archive, "S50P"))                       # the archive is there, so the pulls ship
for _proj, _n in (("M 33", 3), ("M 81", 2), ("M 101", 2)):
    for _i in range(_n):
        os.utime(sfp_sub(SFQ, _proj, f"20261105-2{_i}0000"), (_sfdt(2026, 11, 6, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)
sfq_roof(SFQ, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 0, 0))
SFQ.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_SFQ_SPY = ("extra['live'] = []\n_w = m._write_json_file\n"
            "def spy(path, data):\n"
            "    if os.path.basename(path) == m.SF_LIVE_FILE: extra['live'].append(dict(data))\n"
            "    return _w(path, data)\n"
            "m._write_json_file = spy\n")
_q1 = sfp_pull(SFQ, "M 33", before=_SFQ_SPY)
_q1live = _q1["extra"]["live"]
_q1stages = [d.get("stage") for d in _q1live if d.get("running")]
_q1copy = [d for d in _q1live if d.get("stage") == "copying"]
check("SF9 a pull keeps the live file as it goes: it starts ('starting', the project, its pid), lists the telescope "
      "('listing', with a count of files found), copies (files and bytes done of the total, the speeds, the time "
      "left), ships, and ends with running false and how it ended ('pulled and verified'); a dry run writes none",
      lambda: _q1["ok"] is True and _q1stages[0] == "starting" and "listing" in _q1stages and "shipping" in _q1stages
      and any(d.get("listed", 0) >= 3 for d in _q1live if d.get("stage") == "listing")
      and _q1copy and _q1copy[-1]["files"] == 3 and _q1copy[-1]["project"] == "M 33"
      and isinstance(_q1copy[-1]["pid"], int) and "bytesDone" in _q1copy[-1] and "etaSeconds" in _q1copy[-1]
      and _q1live[-1]["running"] is False and _q1live[-1]["last"]["project"] == "M 33" and _q1live[-1]["last"]["ok"] is True
      and "pulled and verified" in _q1live[-1]["last"]["words"]
      and sfp_pull(SFQ, "M 81", dry_run=True, before=_SFQ_SPY)["extra"]["live"] == [],
      json.dumps(_q1live)[:1500])
_q2 = sfp_pull(SFQ, "M 81", before=_SFQ_SPY + (
    "_cw = m._sf_copy_work\nn_done = [0]\n"
    "def cw(job, ctx):\n"
    "    r = _cw(job, ctx); n_done[0] += 1\n"
    "    if n_done[0] == 1: open(m.sf_state_path(m.SF_STOP_FLAG), 'w').close()\n"
    "    return r\n"
    "m._sf_copy_work = cw\n"), env={**SFQ.env, "STARFRONT_WORKERS": "1", "ASTRO_TEST_SF_SLOW_MS": "80"})
_q2st = sfp_status(SFQ)["projects"]["M 81"]
check("SF9 Stop (the flag file starfront-stop, which the panel's button writes) ends a running pull cleanly: it stops "
      "after the file in flight, says it was stopped from the panel, keeps what came home (1 of 2), does not talk "
      "about the roof; the flag is left as it is (nothing here deletes anything)",
      lambda: _q2["ok"] is False and _q2.get("stopped") == "stopped from the panel (Stop was pressed)"
      and _q2st["pulled"]["files"] == 1 and _q2st["pulled"]["of"] == 2
      and os.path.exists(os.path.join(SFQ.state, "starfront-stop"))
      and _q2["extra"]["live"][-1]["running"] is False,
      json.dumps({k: _q2.get(k) for k in ("ok", "stopped", "reason")}) + json.dumps(_q2st))
_q3stop = os.path.join(SFQ.state, "starfront-stop")
os.utime(_q3stop, (time.time() - 600,) * 2)                                     # the Stop of the run before, ten minutes ago
_q3 = SFQ.run("--starfront-pull", "M 81", extra_env=SFP_DAY_ENV)
check("SF9 a Stop flag written before a pull began is not a Stop for it (only one written after the pull began "
      "counts): it is left alone, and the pull carries on to the end (the second file of M 81 comes home)",
      lambda: _q3.returncode == 0 and "stopped from the panel" not in _q3.stdout + _q3.stderr
      and sfp_status(SFQ)["projects"]["M 81"]["pulled"]["files"] == 2 and os.path.exists(_q3stop),
      _q3.stdout[-900:] + _q3.stderr)
_q4 = probe(SFQ.env, _SFQ_SPY.replace("extra['live']", "live") .replace("live = []", "live = []") +
    "_inner = m._starfront_pull_inner\n"
    "def inner(project, **kw):\n"
    "    r = _inner(project, **kw)\n"
    "    if project == 'M 101': open(m.sf_state_path(m.SF_STOP_FLAG), 'w').close()\n"
    "    return r\n"
    "m._starfront_pull_inner = inner\n"
    f"r = m.run_starfront_pull_all(now={SFP_DAY})\n"
    "print('\\n' + json.dumps({'ok': r['ok'], 'done': r['done'], 'flag': m.sf_stop_requested(),"
    " 'last': live[-1], 'mid': [d for d in live if d.get('running')][:1]}, default=str))\n")
check("SF9 in a series, Stop ends the series between projects: the project being pulled finishes, the next is not "
      "started, the live file kept 'project n of N' while it ran and ends with running false; once the series is over "
      "the flag no longer counts for anything",
      lambda: _q4.get("ok") is False and _q4.get("done") == ["M 101"] and _q4.get("flag") is False
      and _q4["last"]["running"] is False and _q4["mid"] and _q4["mid"][0]["index"] == 1 and _q4["mid"][0]["of"] == 3,
      json.dumps(_q4)[:1200])
_q5a = sfp_status(SFQ)["projects"]["M 33"].get("archive") or {}
_arch_files = [f for f in sfp_files(SFQ.archive) if f.startswith("S50P-Starfront/") and "M 33" in f]
pc_put_rows(os.path.join(SFQ.archive, "_verify", "pc", "verified.jsonl"),
            [{"relpath": f, "sha256": sfp_sha(os.path.join(SFQ.archive, f)), "size": os.path.getsize(os.path.join(SFQ.archive, f)),
              "verifiedAt": "2026-11-28T033000"} for f in _arch_files], "a")
_q5ship = SFQ.run("--ship")
_q5b = sfp_status(SFQ)["projects"]["M 33"].get("archive") or {}
check("SF9 the ship counts each Starfront project's ledger rows into the status file for the page: after the pull "
      "(which ships) M 33 has 3 home, 3 checked against the telescope, 3 shipped, none yet checked on the archive; "
      "once the night check has read them (verified.jsonl) the next ship counts 3 checked on the archive",
      lambda: _q5a.get("home") == 3 and _q5a.get("sourceChecked") == 3 and _q5a.get("shipped") == 3
      and _q5a.get("verified") == 0 and _q5a.get("at") and len(_arch_files) == 3
      and _q5ship.returncode == 0 and _q5b.get("verified") == 3 and _q5b.get("display"),
      json.dumps(_q5a) + json.dumps(_q5b) + str(_arch_files) + _q5ship.stdout[-400:])
SFQ.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_q6 = probe(SFQ.env, f"d = m.starfront_page_doc(now={SFP_DAY})\nprint(json.dumps(d, default=str))\n")
_q6rows = {r["name"]: r for r in _q6.get("projects", [])}
check("SF9 the page's document joins the small files: M 33 is 'safe' (every file the scan saw is home by path, size "
      "and time, every copy read back on the archive, the scan fresh); the others say where they stand; the tiles "
      "count them; the last pulls come newest first; the storage, the live file and the remembered telescope are there",
      lambda: _q6.get("schema") == "starfront-page/2" and _q6rows["M 33"]["verdict"] == "safe" and _q6rows["M 33"]["note"] == ""
      and _q6rows["M 33"]["onSeestar"]["files"] == 3 and _q6rows["M 33"]["onSeestar"]["notHome"] == 0
      and _q6rows["M 33"]["verified"] == 3 and _q6["haveIndex"] is True and _q6["scan"]["fresh"] is True
      and _q6rows["M 81"]["verdict"] in ("waiting", "shipping") and _q6rows["M 101"]["verdict"] in ("waiting", "shipping")
      and _q6["summary"]["safe"] == 1 and _q6["summary"]["waiting"] == 2 and _q6["summary"]["todo"] == 0
      and [p["project"] for p in _q6["pulls"]][:1] == ["M 101"] and _q6["pulls"][0]["files"] == 2
      and _q6["scan"]["storage"]["freeGb"] == 34.0 and _q6["live"]["running"] is False and _q6["device"],
      json.dumps(_q6, default=str)[:1800])
# the review of 28 Nov 2026: Safe must not rest on an old look at the telescope
_q6b = probe(SFQ.env,
    "D = lambda **k: m.datetime(2026, 11, 7, 18, 0, tzinfo=m.timezone.utc) + m.timedelta(**k)\n"
    "row = lambda d: {r['name']: r for r in d['projects']}['M 33']\n"
    "next_day = m.starfront_page_doc(now=D(hours=20))\n"
    "f = lambda at, now: m.sf_scan_fresh(m._utc_iso(at), now)\n"
    "st = m.sf_status_read(); st['deviceMismatch'] = {'at': '2026-11-07T17:00:00+00:00'}; m.sf_status_write(st)\n"
    "wrong = m.starfront_page_doc(now=D())\n"
    "st = m.sf_status_read(); st.pop('deviceMismatch'); m.sf_status_write(st)\n"
    "m.STARFRONT_SAFE_NEEDS_SOURCE_CHECK = True\n"
    "st = m.sf_status_read(); keep = st['projects']['M 33']['archive']['sourceChecked']; st['projects']['M 33']['archive']['sourceChecked'] = 0; m.sf_status_write(st)\n"
    "need = m.starfront_page_doc(now=D())\n"
    "m.STARFRONT_SAFE_NEEDS_SOURCE_CHECK = False\n"
    "noneed = m.starfront_page_doc(now=D())\n"
    "st = m.sf_status_read(); st['projects']['M 33']['archive']['sourceChecked'] = keep; m.sf_status_write(st)\n"
    "print(json.dumps({'nextDay': [row(next_day)['verdict'], row(next_day)['action'], next_day['scan']['fresh'], next_day['summary']['safe']],\n"
    " 'wrong': [row(wrong)['verdict'], row(wrong)['words']], 'need': [row(need)['verdict'], row(need)['action']],\n"
    " 'noneed': [row(noneed)['verdict'], row(noneed)['note']],\n"
    " 'fresh': {'noon+3h': f(D(), D(hours=3)), 'noon+8h': f(D(), D(hours=8)), 'night+30min': f(D(hours=12), D(hours=12, minutes=30)),\n"
    "           'night+2h': f(D(hours=12), D(hours=14)), 'predawn+3h': f(D(hours=-6), D(hours=-3)), 'ahead': f(D(hours=1), D()),\n"
    "           'none': m.sf_scan_fresh(None, D()), '2days': f(D(hours=-48), D())}}))\n")
check("SF9 Safe never rests on an old look at the telescope: the day after (a night at the site since the scan) the "
      "same project reads 'scan again before deleting' with a Scan button and counts under 'still being checked'; "
      "a scan is fresh for an hour, or for as long as the sun has been up at the site since it (noon + 3 h yes; "
      "noon + 8 h, past sunset, no; a scan before dawn, no); a different device at the address means nothing is "
      "safe; with STARFRONT_SAFE_NEEDS_SOURCE_CHECK the second read is asked for first, without it Safe carries "
      "the note 'not read a second time from the telescope'",
      lambda: _q6b["nextDay"] == ["stale", "scan", False, 0]
      and _q6b["wrong"][0] == "stale" and "different device" in _q6b["wrong"][1]
      and _q6b["need"] == ["source", "check"] and _q6b["noneed"] == ["safe", "not read a second time from the telescope"]
      and _q6b["fresh"] == {"noon+3h": True, "noon+8h": False, "night+30min": True, "night+2h": False,
                            "predawn+3h": False, "ahead": False, "none": False, "2days": False},
      json.dumps(_q6b))
# Brett's own case: part of a project deleted in the Seestar app, nothing new: still safe, without a pull
os.remove(os.path.join(SFQ.mw, "M 33_sub", sorted(os.listdir(os.path.join(SFQ.mw, "M 33_sub")))[0]))
_q6c_scan = SFQ.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_q6c = {r["name"]: r for r in probe(SFQ.env, f"print(json.dumps(m.starfront_page_doc(now={SFP_DAY}), default=str))\n")["projects"]}
os.utime(sfp_sub(SFQ, "M 33", "20261106-210000"), (_sfdt(2026, 11, 7, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)
os.remove(os.path.join(SFQ.mw, "M 81_sub", sorted(os.listdir(os.path.join(SFQ.mw, "M 81_sub")))[0]))
sfp_sub(SFQ, "M 51", "20261106-220000"); sfp_sub(SFQ, "M 51", "20261106-220100")
SFQ.run("--starfront-scan", extra_env=SFP_DAY_ENV)
os.remove(os.path.join(SFQ.mw, "M 51_sub", sorted(os.listdir(os.path.join(SFQ.mw, "M 51_sub")))[0]))
_q6d_scan = SFQ.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_q6d_doc = probe(SFQ.env, f"print(json.dumps(m.starfront_page_doc(now={SFP_DAY}), default=str))\n")
_q6d = {r["name"]: r for r in _q6d_doc["projects"]}
check("SF9 files are compared one by one, never count with count: after one of M 33's three subs is deleted in the "
      "Seestar app and nothing new has come, it is still safe (2 of 2 on the Seestar are home; the scan says 'all 1 "
      "sub was home') and needs no pull; when a new sub then lands it reads '1 file not home yet' with a Pull "
      "button, although 3 files are home in all and only 3 are on the Seestar",
      lambda: _q6c["M 33"]["verdict"] == "safe" and _q6c["M 33"]["onSeestar"]["files"] == 2 and _q6c["M 33"]["home"] == 3
      and "all 1 sub was home" in _q6c_scan.stdout
      and _q6d["M 33"]["verdict"] == "more" and _q6d["M 33"]["words"] == "1 file not home yet" and _q6d["M 33"]["action"] == "pull"
      and _q6d["M 33"]["onSeestar"]["files"] == 3 and _q6d["M 33"]["onSeestar"]["notHome"] == 1 and _q6d["M 33"]["home"] == 3,
      json.dumps([_q6c.get("M 33"), _q6d.get("M 33")]) + _q6c_scan.stdout[:600])
check("SF9 a sub deleted from the telescope before it came home is kept on the project's record (the scan's own "
      "report is replaced by the next scan): M 51, never pulled, lost 1 frame; the page carries it on the row and "
      "in the summary, and the scan said so as a warning",
      lambda: _q6d["M 51"]["lost"] == 1 and _q6d["M 51"]["verdict"] == "not-pulled" and _q6d_doc["summary"]["lost"] == 1
      and "none of its 1 sub had been brought home" in _q6d_scan.stdout + _q6d_scan.stderr
      and sfp_status(SFQ)["projects"]["M 51"]["notHomeLoss"]["lost"] == 1,
      json.dumps(_q6d.get("M 51")) + _q6d_scan.stdout[:500] + _q6d_scan.stderr[:300])
# C1 of the 14 Dec review (1.19.3): missing numbers are not zeros. With the
# archive count absent, or smaller than the files on the telescope, the page
# never says Safe, whatever the home index holds.
_c1 = probe(SFQ.env,
    "V = lambda *a, **k: list(m.sf_page_verdict(*a, **k))\n"
    "on = {'files': 100, 'notHome': 0, 'status': 'collecting'}\n"
    "F = {'fresh': True, 'haveIndex': True, 'needSource': True}\n"
    "print(json.dumps({\n"
    " 'norec': V('A', on, {}, {}, F),\n"
    " 'pulledOnly': V('A', on, {'pulled': {'files': 100}}, {}, F),\n"
    " 'emptyArchive': V('A', on, {'archive': {}}, {}, F),\n"
    " 'behind': V('A', on, {'archive': {'home': 60, 'shipped': 60, 'verified': 60, 'sourceChecked': 60}}, {}, F),\n"
    " 'full': V('A', on, {'archive': {'home': 100, 'shipped': 100, 'verified': 100, 'sourceChecked': 100}}, {}, F),\n"
    "}))\n")
check("C1 no archive count, or one behind the files on the telescope, is never 'Safe to delete' (the full count still is)",
      lambda: all(_c1[k][0] == "uncounted" and "Safe" not in _c1[k][1] for k in ("norec", "pulledOnly", "emptyArchive", "behind"))
      and _c1["full"][0] == "safe", json.dumps(_c1))
_q7 = probe(SFQ.env,
    "V = lambda *a, **k: list(m.sf_page_verdict(*a, **k))\n"
    "on = lambda nh, files=10, status='collecting': {'files': files, 'notHome': nh, 'status': status}\n"
    "A = lambda **k: {'archive': {'home': 10, 'shipped': 10, 'verified': 10, 'sourceChecked': 10, **k}}\n"
    "F = {'fresh': True}\n"
    "print(json.dumps({\n"
    " 'pulling': V('A', on(3), A(), {'running': True, 'project': 'A'}, F),\n"
    " 'notpulled': V('A', on(10), {}, {}, F),\n"
    " 'more': V('A', on(3), A(home=7, shipped=7, verified=7), {}, F),\n"
    " 'more1': V('A', on(1), A(), {}, F),\n"
    " 'noindex': V('A', on(None), {'pulled': {'files': 10}}, {}, {'fresh': True, 'haveIndex': False}),\n"
    " 'noindexMore': V('A', on(None, 1629), {'pulled': {'files': 559}}, {}, {'fresh': True, 'haveIndex': False}),\n"
    " 'noindexNever': V('A', on(None, 679), {}, {}, {'fresh': True, 'haveIndex': False}),\n"
    " 'goneNoIndex': V('A', None, {'pulled': {'files': 1208}}, {}, {'fresh': True, 'haveIndex': False}),\n"
    " 'goneNoIndexNoPull': V('A', None, {}, {}, {'fresh': True, 'haveIndex': False}),\n"
    " 'shipping': V('A', on(0), A(shipped=4, verified=0), {}, F),\n"
    " 'waiting': V('A', on(0), A(verified=9), {}, F),\n"
    " 'safe': V('A', on(0), A(), {}, F),\n"
    " 'safeNote': V('A', on(0), A(sourceChecked=0), {}, F),\n"
    " 'stale': V('A', on(0), A(), {}, {'fresh': False}),\n"
    " 'check': V('A', on(0), A(clearBlocked=1), {}, F),\n"
    " 'gone': V('A', None, A(), {}, F), 'gonePart': V('A', None, A(verified=4), {}, F), 'goneNever': V('A', None, {}, {}, F),\n"
    " 'stacksHome': V('A', on(0, 2, 'stacks-only'), A(home=12, shipped=12, verified=12), {}, F),\n"
    " 'stacksNot': V('A', on(2, 2, 'stacks-only'), A(), {}, F),\n"
    " 'blocked': [m.sf_row_blocked({'clearBlocked': True, 'verifiedAtImport': True}),\n"
    "             m.sf_row_blocked({'clearBlocked': True, 'verifiedAtImport': True, 'sourceRehashed': True, 'sourceSha256': 'a', 'sha256': 'a', 'archiveVerifiedAt': 'x'}),\n"
    "             m.sf_row_blocked({'verifiedAtImport': True})],\n"
    " 'on': m.sf_on_seestar({'MyWorks/A_sub/a.fit': {'size': 5, 'mtimeNs': 1, 'project': 'A', 'part': 'subs', 'kind': 'fit'},\n"
    "        'MyWorks/A_sub/a.jpg': {'size': 1, 'project': 'A', 'part': 'subs', 'kind': 'jpg'},\n"
    "        'MyWorks/A/Stacked_2_A.fit': {'size': 9, 'mtimeNs': 2, 'project': 'A', 'part': 'stacks', 'kind': 'fit'},\n"
    "        'MyWorks/A/Stacked_2_A.jpg': {'size': 3, 'mtimeNs': 3, 'project': 'A', 'part': 'stacks', 'kind': 'jpg'},\n"
    "        'MyWorks/A/Stacked_2_A_thn.jpg': {'size': 1, 'project': 'A', 'part': 'stacks', 'kind': 'thn'},\n"
    "        'MyWorks/A/lone.jpg': {'size': 1, 'project': 'A', 'part': 'stacks', 'kind': 'jpg'}},\n"
    "       {'MyWorks/A_sub/a.fit': [5, 1], 'MyWorks/A/Stacked_2_A.fit': [9, 7]}),\n"
    " 'has': [m.sf_home_has({'x': [5, 1]}, 'x', 5, 1), m.sf_home_has({'x': [5, 1]}, 'x', 5, 2), m.sf_home_has({'x': [5, None]}, 'x', 5, 2),\n"
    "         m.sf_home_has({'x': 5}, 'x', 5, 2), m.sf_home_has({'x': [5, 1]}, 'x', 6, 1), m.sf_home_has({}, 'x', 5)]}))\n")
check("SF9 every verdict in words: being pulled; not pulled (Pull); 3 files not home yet (Pull); pulled but not yet "
      "counted file by file; home but not yet filed; on the archive and waiting for the night check; safe only "
      "when every file is home and read back; the same with the note when the second read was left out; scan "
      "again when the look is old; a mismatch says look first (and stops counting once the copy fetched afresh "
      "has been proven and read back); a project gone from the Seestar says how much of what came home is read "
      "back, or that it never came home; stacks only. The files counted on the Seestar are every .fit and a "
      "stack's own JPG (never a sub's JPG, a thumbnail or a lone picture), each by path, size and time: a stack "
      "re-saved since (another time) is not home",
      lambda: _q7["pulling"][0] == "pulling" and _q7["notpulled"][:3] == ["not-pulled", "Not pulled yet", "pull"]
      and _q7["more"][:3] == ["more", "3 files not home yet", "pull"] and _q7["more1"][1] == "1 file not home yet"
      and _q7["noindex"][0] == "uncounted" and "Not counted file by file yet" in _q7["noindex"][1] and _q7["noindex"][2] is None
      and _q7["noindexMore"][:3] == ["more", "At least 1,070 files not home yet", "pull"] and "rough count" in _q7["noindexMore"][3]
      and _q7["noindexNever"][:3] == ["not-pulled", "Not pulled yet", "pull"]
      and _q7["goneNoIndex"][0] == "gone" and "1,208 files were pulled; not counted file by file yet" in _q7["goneNoIndex"][1]
      and "never brought" not in _q7["goneNoIndex"][1] and "not counted yet whether it came home" in _q7["goneNoIndexNoPull"][1]
      and _q7["shipping"][0] == "shipping" and _q7["waiting"][0] == "waiting"
      and _q7["safe"] == ["safe", "Safe to delete in the Seestar app", None, ""]
      and _q7["safeNote"][0] == "safe" and _q7["safeNote"][3] == "not read a second time from the telescope"
      and _q7["stale"][:3] == ["stale", "Home and read back on the archive. Scan again before deleting", "scan"]
      and _q7["check"][0] == "check" and _q7["check"][2] == "check" and "before deleting anything" in _q7["check"][1]
      and _q7["gone"][0] == "gone" and "the 10 files the importer brought home are all on the archive" in _q7["gone"][1]
      and "4 of the 10 files" in _q7["gonePart"][1] and "never brought it home" in _q7["goneNever"][1]
      and _q7["stacksHome"][0] == "safe" and _q7["stacksNot"][0] == "stacks"
      and _q7["blocked"] == [True, False, False]
      and _q7["on"] == {"A": {"files": 3, "bytes": 17, "notHome": 2, "notHomeBytes": 12}}
      and _q7["has"] == [True, False, True, True, False, False],
      json.dumps(_q7))
_q8 = probe({**SFQ.env}, "print(json.dumps(m.starfront_panel_status().get('live')))\n")
_q8b = probe(SFQ.env, "p = m.sf_state_path(m.SF_LIVE_FILE)\nres = {}\n"
                      "m._write_json_file(p, {'running': True, 'pid': 999999, 'project': 'X', 'at': m._utc_iso()})\n"
                      "res['dead'] = m.sf_live_read()\n"
                      "m._write_json_file(p, {'running': True, 'pid': os.getpid(), 'project': 'X', 'at': m._utc_iso()})\n"
                      "res['alive'] = m.sf_live_read()['running']\n"
                      "m._write_json_file(p, {'running': True, 'pid': os.getpid(), 'project': 'X', 'at': '2026-11-01T00:00:00+00:00'})\n"
                      "res['old'] = m.sf_live_read()\n"
                      "m._write_json_file(p, {'running': False, 'at': m._utc_iso(), 'last': {'ok': True}})\n"
                      "print(json.dumps(res))\n")
check("SF9 the panel's Starfront status carries the live file (read every second); a 'running' file reads as ended, "
      "in words, when its pull is no longer alive, and also when it has not been touched for five minutes whatever "
      "its process number says (after a restart of the PC another program can carry that number)",
      lambda: isinstance(_q8, dict) and _q8.get("running") is False
      and _q8b["dead"]["running"] is False and "ended without saying how" in _q8b["dead"]["ended"]
      and _q8b["alive"] is True and _q8b["old"]["running"] is False,
      json.dumps([_q8, _q8b])[:900])
_q9_index = os.path.join(SFQ.state, "starfront-home-index.json")
os.rename(_q9_index, _q9_index + ".was")
_q9 = SFQ.run("--starfront-pull", "M 101", "--rehash-only", extra_env=SFP_DAY_ENV)
_q9i = json.load(open(_q9_index, encoding="utf-8")) if os.path.exists(_q9_index) else {}
check("SF9 the second read on its own (--rehash-only, the page's 'Read again from the telescope') also counts the "
      "files for the page and writes the home index (schema starfront-home/2: each file's size and time)",
      lambda: _q9.returncode == 0 and _q9i.get("schema") == "starfront-home/2"
      and all(isinstance(v, list) and len(v) == 2 and isinstance(v[0], int) for v in _q9i["files"].values())
      and any(k.startswith("MyWorks/M 101_sub/") for k in _q9i["files"]),
      _q9.stdout[-500:] + _q9.stderr + json.dumps(_q9i)[:400])

# 29 Nov 2026, the morning after the page was installed: no ship or pull had run on the new version, so
# nothing had been counted file by file, and the page said "0 not home yet · Everything the last scan saw
# is home" while a night's frames sat on the telescope, and "never brought it home" of a project that was.
_q10_status = sfp_status(SFQ)
os.rename(_q9_index, _q9_index + ".aside")
with open(os.path.join(SFQ.state, "starfront-status.json"), encoding="utf-8") as f:
    _q10_st = json.load(f)
for _n, _r in _q10_st["projects"].items():
    _r.pop("archive", None)                          # as an engine before 1.11.0 left it
    if _n == "M 51":
        _r["pulled"] = {"files": 1, "fits": 1}       # pulled once; a second sub has landed since
with open(os.path.join(SFQ.state, "starfront-status.json"), "w", encoding="utf-8") as f:
    json.dump(_q10_st, f)
_q10 = probe(SFQ.env, f"print(json.dumps(m.starfront_page_doc(now={SFP_DAY}), default=str))\n")
os.rename(_q9_index + ".aside", _q9_index)
with open(os.path.join(SFQ.state, "starfront-status.json"), "w", encoding="utf-8") as f:
    json.dump(_q10_status, f)
_q10v = {r["name"]: (r["verdict"], r["words"], r["action"]) for r in _q10.get("projects", [])}
check("SF9 before anything has been counted file by file (the update installed, no ship or pull since) the page's "
      "document says so and claims nothing: haveIndex is false, no project is safe, none is 'home, being checked'; "
      "a project pulled before reads 'Not counted file by file yet'; one that never was reads 'Not pulled yet'; and "
      "the summary counts the uncounted, so the page can offer Pull everything",
      lambda: _q10.get("haveIndex") is False and _q10["summary"]["safe"] == 0 and _q10["summary"]["waiting"] == 0
      and _q10["summary"]["uncounted"] >= 1 and all(v[0] in ("uncounted", "more", "not-pulled", "stacks", "gone") for v in _q10v.values())
      and _q10v["M 33"][0] == "uncounted" and "Not counted file by file yet" in _q10v["M 33"][1]
      and not any("never brought" in v[1] or "Safe" in v[1] for v in _q10v.values()),
      json.dumps([_q10.get("haveIndex"), _q10.get("summary"), _q10v])[:1500])

print("\n── Chain GD: the guards — the note in _verify, lost history, a failed nightly, agents really loaded (1.10.1) ──")
# 31 Oct 2026: the archive's _verify folder was moved aside by hand. The
# importer started an empty one without a word; for sixteen days the PC's
# project list stood still. And the Mac's twice-daily ship had sat installed
# but unloaded since 11 Oct behind a green install check.
GD = teh.Env("GD", asiair=False, seestar=True)
GD.env.update(D7_MAC)
GD.env["NOTIFY_PUSH_URL"] = "https://ntfy.example/gd-topic"
os.makedirs(os.path.join(GD.archive, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260910-230402"):
    GD.add_seestar_sub("M 27", st)
GD.run("--no-ship")
r = GD.run("--ship")
assert "Shipped 3 file(s)" in r.stdout, r.stdout[-400:]
_gd_watch = os.path.join(GD.state, "archive-watch.json")
_gd_log = os.path.join(GD.archive, "_verify", "mac", "shipped.jsonl")

def gd_watch():
    try:
        with open(_gd_watch, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

def gd_said(root, kind):
    return [c for c in teh.os_calls(root, kind) if "look" in str(c.get("title", "")).lower()]

GD.run("--ship")                       # a second look remembers the log as the first ship left it
_gd_sizes = [v.get("size") for v in (gd_watch().get("files") or {}).values()]
_gd_st0 = GD.run("--status").stdout.strip()
check("GD after a ship this computer remembers how big its own ship log on the archive is "
      "(archive-watch.json in the state folder); no alarm, the status line as before, nothing said aloud",
      lambda: _gd_sizes == [os.path.getsize(_gd_log)] and not gd_watch().get("alarms")
      and "Check the archive" not in _gd_st0 and gd_said(GD.root, "notify") == [],
      f"{_gd_sizes} {gd_watch().get('alarms')} {_gd_st0!r}")

# the archive not reachable says nothing about its records
_gd_away = GD.archive + " (away)"
os.rename(GD.archive, _gd_away)
_gd_off = probe(GD.env, "print(json.dumps({'alarms': m.archive_watch()}))")
os.rename(_gd_away, GD.archive)
check("GD an archive that isn't reachable raises no alarm and forgets nothing",
      lambda: _gd_off == {"alarms": []} and [v.get("size") for v in gd_watch()["files"].values()] == _gd_sizes,
      json.dumps(_gd_off))

# the 31 Oct move: _verify goes into a tidy-up folder
_gd_tidy = os.path.join(GD.archive, "zzArchive Scripts and Stuff")
os.makedirs(_gd_tidy)
os.rename(os.path.join(GD.archive, "_verify"), os.path.join(_gd_tidy, "_verify"))
GD.add_seestar_sub("M 27", "20260911-224402")
GD.run("--no-ship")
r = GD.run("--ship", "--dry-run")
check("GD with _verify moved aside, a dry run says the records have lost history and where the folder belongs, "
      "and writes nothing: no alarm kept, nothing said aloud",
      lambda: "lost history" in r.stdout and os.path.join(GD.archive, "_verify") in r.stdout
      and not gd_watch().get("alarms") and gd_said(GD.root, "notify") == [],
      r.stdout[-500:])
r = GD.run("--ship")
_gd_al = (gd_watch().get("alarms") or {}).get("history-lost") or {}
_gd_n1, _gd_p1 = gd_said(GD.root, "notify"), gd_said(GD.root, "push")
check("GD the real ship raises the alarm (kept in archive-watch.json), says it once as a notification and "
      "once as a push with the file and both sizes, and still ships: nothing is refused",
      lambda: "lost history" in r.stdout and "Shipped 1 file(s)" in r.stdout
      and _gd_al.get("since") and "is not there now" in _gd_al.get("text", "")
      and len(_gd_n1) == 1 and "records folder" in _gd_n1[0]["message"]
      and len(_gd_p1) == 1 and "shipped.jsonl" in _gd_p1[0]["text"],
      f"{r.stdout[-400:]!r} {_gd_al} {_gd_n1} {_gd_p1}")
_gd_sj = json.loads(GD.run("--status", "--json").stdout)
_gd_st1 = GD.run("--status").stdout.strip()
check("GD while it stands the status line leads with it and is never 'safe'; --json carries alarm and alarms",
      lambda: _gd_st1.startswith("Check the archive: its records folder (_verify) has lost history")
      and _gd_sj["safe"] is False and _gd_sj["alarm"] == _gd_sj["alarms"][0]["short"]
      and _gd_sj["alarms"][0]["kind"] == "history-lost" and isinstance(_gd_sj["onlyHere"], int),
      f"{_gd_st1!r} {_gd_sj}")
GD.run("--ship")
check("GD a second look the same day keeps the alarm and does not say it again (once every 24 hours)",
      lambda: (gd_watch().get("alarms") or {}).get("history-lost")
      and len(gd_said(GD.root, "notify")) == 1 and len(gd_said(GD.root, "push")) == 1,
      f"{gd_watch().get('alarms')} {len(gd_said(GD.root, 'notify'))}")
# a day later it is said again
_w = gd_watch(); _w["alarms"]["history-lost"]["notifiedAt"] = "2026-01-01T00:00:00+00:00"
with open(_gd_watch, "w", encoding="utf-8") as f:
    json.dump(_w, f)
GD.run("--ship")
check("GD a day later, still standing, it is said once more",
      lambda: len(gd_said(GD.root, "notify")) == 2, str(len(gd_said(GD.root, "notify"))))
# put back: the folder the tidy-up took returns, and the alarm clears by itself
shutil.rmtree(os.path.join(GD.archive, "_verify"))
os.rename(os.path.join(_gd_tidy, "_verify"), os.path.join(GD.archive, "_verify"))
_gd_back = probe(GD.env, "print(json.dumps({'alarms': m.archive_watch()}))")
_gd_st2 = GD.run("--status").stdout.strip()
check("GD with the folder back where it was the alarm clears by itself and the status line is its old self",
      lambda: _gd_back == {"alarms": []} and not gd_watch().get("alarms") and "Check the archive" not in _gd_st2,
      f"{_gd_back} {_gd_st2!r}")

# the note: the PC writes it, once, and only the PC
_gd_note = os.path.join(GD.archive, "_verify", "READ ME - do not move this folder.txt")
GD.run("--ship")
_gd_mac_note = os.path.exists(_gd_note)
r = GD.run("--pc-tick", extra_env=PCX)
_gd_note_text = open(_gd_note, encoding="utf-8").read() if os.path.isfile(_gd_note) else ""
with open(_gd_note, "a", encoding="utf-8") as f:
    f.write("Brett's own line\n")
GD.run("--pc-tick", extra_env=PCX)
check("GD the PC's five-minute tick leaves one note in _verify saying what the folder is, that it must not be "
      "moved, and where it belongs; it is made once and never rewritten; the Mac never writes it",
      lambda: not _gd_mac_note and "DO NOT MOVE, RENAME OR DELETE THIS FOLDER" in _gd_note_text
      and os.path.join(GD.archive, "_verify") in _gd_note_text
      and open(_gd_note, encoding="utf-8").read().endswith("Brett's own line\n"),
      f"mac={_gd_mac_note} rc={r.returncode} {_gd_note_text[:120]!r} {(r.stdout + r.stderr)[-200:]!r}")

# the PC watches its verified.jsonl as well as its ship log
GDp = teh.Env("GDp", asiair=False, seestar=False)
GDp.env.update(PCX)
os.makedirs(os.path.join(GDp.archive, "S30P"))
pc_put_rows(os.path.join(GDp.archive, "_verify", "pc", "verified.jsonl"),
            [{"relpath": f"S30P\\x\\{i}.fit", "sha256": "ab" * 32, "size": 9} for i in range(20)], "w")
_gdp0 = probe(GDp.env, "print(json.dumps({'alarms': m.archive_watch()}))")
pc_put_rows(os.path.join(GDp.archive, "_verify", "pc", "verified.jsonl"),
            [{"relpath": "S30P\\x\\0.fit", "sha256": "ab" * 32, "size": 9}], "w")
_gdp1 = probe(GDp.env, "print(json.dumps({'alarms': m.archive_watch()}))")
check("GD on the PC the sweep's verified.jsonl is watched too: shorter than it was is the same alarm, naming it",
      lambda: _gdp0 == {"alarms": []} and [a["kind"] for a in _gdp1["alarms"]] == ["history-lost"]
      and "verified.jsonl" in _gdp1["alarms"][0]["text"], f"{_gdp0} {_gdp1}")

# the nightly: the real case. A PC whose list carried the Mac's record; _verify is moved; the night fails at
# projects, says why in the status file, counts the runs, raises the alarm; a clean night clears it. (This PC
# never imported, so the refusal is worded "No ledger rows could be read ..."; Brett's, with a ledger of its
# own, says "The other computer's record on the archive wasn't read this time". Both end the same way.)
GDn = pl_pc_env("GDn", {"a": pl_snap_row("M 31", "M 31", "2026-09-01", "aa" * 32)})
GDn.env.update(PCX)
os.makedirs(os.path.join(GDn.archive, "S30P"), exist_ok=True)
r = GDn.run("--pc-nightly", "--max-minutes", "0")
_gdn0 = pc_json(GDn.archive, "nightly-status.json")
_gdn_tidy = os.path.join(GDn.archive, "zzArchive Scripts and Stuff")
os.makedirs(_gdn_tidy)
os.rename(os.path.join(GDn.archive, "_verify"), os.path.join(_gdn_tidy, "_verify"))
r1 = GDn.run("--pc-nightly", "--max-minutes", "0")
_gdn1 = pc_json(GDn.archive, "nightly-status.json")
r2 = GDn.run("--pc-nightly", "--max-minutes", "0")
_gdn2 = pc_json(GDn.archive, "nightly-status.json")
_gdn_st = GDn.run("--status").stdout.strip()
_gdn_al = (json.load(open(os.path.join(GDn.state, "archive-watch.json"))).get("alarms") or {})
check("GD a clean nightly counts no failed runs; with _verify moved aside the next one fails at projects, the "
      "status file carries the step's own words and failedRuns 1 then 2, and the note is back in the new _verify",
      lambda: _gdn0.get("ok") is True and _gdn0.get("failedRuns") == 0
      and _gdn1["steps"]["projects"]["ok"] is False and "projects.json was left as it is" in _gdn1["steps"]["projects"].get("why", "")
      and _gdn1.get("failedRuns") == 1 and _gdn2.get("failedRuns") == 2
      and os.path.isfile(os.path.join(GDn.archive, "_verify", "READ ME - do not move this folder.txt")),
      f"{_gdn0.get('ok')} {_gdn0.get('failedRuns')} {_gdn1.get('steps')} {_gdn1.get('failedRuns')} {_gdn2.get('failedRuns')}")
check("GD the failed nightly is an alarm on the PC: the status line says which step and how many runs, the "
      "alarm's words carry the reason, and it was said aloud once (not once per run)",
      lambda: _gdn_st.startswith("Check the PC's nightly job: it failed at projects")
      and "(2 runs in a row)" in _gdn_al["nightly-failed"]["short"]
      and "projects.json was left as it is" in _gdn_al["nightly-failed"]["text"]
      and len([c for c in gd_said(GDn.root, "notify") if "nightly" in c["message"]]) == 1,
      f"{_gdn_st!r} {_gdn_al} {gd_said(GDn.root, 'notify')}")
# put back, and the next clean night clears it
shutil.rmtree(os.path.join(GDn.archive, "_verify"))
os.rename(os.path.join(_gdn_tidy, "_verify"), os.path.join(GDn.archive, "_verify"))
r3 = GDn.run("--pc-nightly", "--max-minutes", "0")
_gdn3 = pc_json(GDn.archive, "nightly-status.json")
check("GD with _verify back the next nightly is clean, failedRuns is 0 again and the alarm is gone",
      lambda: _gdn3.get("ok") is True and _gdn3.get("failedRuns") == 0
      and not (json.load(open(os.path.join(GDn.state, "archive-watch.json"))).get("alarms"))
      and "Check the PC" not in GDn.run("--status").stdout,
      f"{_gdn3.get('steps')} {_gdn3.get('failedRuns')} {(r3.stdout + r3.stderr)[-300:]!r}")
_gd_busy = probe(GDn.env,
    "st = {'steps': {'hash': {'ok': False, 'why': 'busy'}, 'sweep': {'ok': True}}, 'failedRuns': 1}\n"
    "print(json.dumps({'failed': m.nightly_alarm(st), 'alarms': m.active_alarms()}))\n")
check("GD a step that only found another job running ('busy') is not an alarm",
      lambda: _gd_busy == {"failed": [], "alarms": []}, json.dumps(_gd_busy))

# the agents: a plist on disk is not a job running
_gd_lc = os.path.join(GD.root, "launchctl-list.txt")
_gd_ag0 = probe(GD.env, "print(json.dumps([m.launch_agent_loaded('com.brettjohnson.astro-ship')]))")
with open(_gd_lc, "w", encoding="utf-8") as f:
    f.write("PID\tStatus\tLabel\n16634\t0\tcom.brettjohnson.astro-import\n-\t0\tcom.apple.something\n"
            "1505\t0\tapplication.com.brettjohnson.astro-import.app.37800777.37800780\n")
_gd_ag1 = probe(GD.env, "print(json.dumps([m.launch_agent_loaded('com.brettjohnson.astro-ship'), "
                        "m.launch_agent_loaded('com.brettjohnson.astro-import')]))")
with open(_gd_lc, "a", encoding="utf-8") as f:
    f.write("-\t0\tcom.brettjohnson.astro-ship\n")
_gd_ag2 = probe(GD.env, "print(json.dumps([m.launch_agent_loaded('com.brettjohnson.astro-ship')]))")
check("GD launch_agent_loaded reads launchd's own list: the Mac's list of 16 Nov (the watcher and the app wrapper, "
      "no ship) says the ship is NOT loaded and the watcher is; with its line there it is; with no list, unknown",
      lambda: _gd_ag0 == [None] and _gd_ag1 == [False, True] and _gd_ag2 == [True],
      f"{_gd_ag0} {_gd_ag1} {_gd_ag2}")
_gd_q0 = probe(GD.env, "print(json.dumps([m.file_quarantined(sys.argv[1])]))")
with open(os.path.join(GD.root, "quarantined.txt"), "w", encoding="utf-8") as f:
    f.write(os.path.join(GD.root, "ship.plist") + "\n")
_gd_q1 = probe(GD.env, "import os\nr = os.environ['ASTRO_TEST_ROOT']\n"
               "print(json.dumps([m.file_quarantined(os.path.join(r, 'ship.plist')), "
               "m.file_quarantined(os.path.join(r, 'watch.plist'))]))")
check("GD file_quarantined says whether a file carries macOS's quarantine flag (what made launchd refuse the "
      "ship's plist): the listed one does, another does not; with nothing to go on, unknown",
      lambda: _gd_q0 == [None] and _gd_q1 == [True, False], f"{_gd_q0} {_gd_q1}")
_gd_self = open(os.path.join(HERE, "selftest.py"), encoding="utf-8").read()
_gd_inst = open(os.path.join(HERE, "install-scripts.sh"), encoding="utf-8").read()
check("GD the install check asks launchd about both agents (a missing ship job is a FAIL with the line that "
      "loads it, skipped while the app is in charge) and prints a standing alarm in full",
      lambda: 'agent_loaded(eng, "twice-daily ship LaunchAgent", "com.brettjohnson.astro-ship", ship_plist)' in _gd_self
      and 'agent_loaded(eng, "camera watcher LaunchAgent", "com.brettjohnson.astro-import", plist)' in _gd_self
      and 'owner != "app"' in _gd_self and "launchctl bootstrap gui/$(id -u)" in _gd_self
      and "eng.active_alarms()" in _gd_self, "selftest.py")
check("GD when the job is not loaded and its plist carries the quarantine flag, the install check says that is "
      "why and gives the line that clears it; the Mac installer clears the flag from both plists before loading them",
      lambda: "eng.file_quarantined(plist)" in _gd_self and "xattr -d com.apple.quarantine" in _gd_self
      and re.search(r'> "\$ship_plist"\n(?:\s*#[^\n]*\n)*\s*xattr -d com\.apple\.quarantine "\$ship_plist"', _gd_inst)
      and re.search(r'> "\$new_plist"\n(?:\s*#[^\n]*\n)*\s*xattr -d com\.apple\.quarantine "\$new_plist"', _gd_inst)
      and _gd_inst.index('xattr -d com.apple.quarantine "$ship_plist"') < _gd_inst.index('launchctl load "$ship_plist"'),
      "selftest.py / install-scripts.sh")
check("GD the Mac installer no longer trusts launchctl load's exit code: after each load it asks launchd whether "
      "the job is there, tries bootstrap once, and counts a job that did not load as a problem with launchctl's words",
      lambda: len(re.findall(r"if launchctl load ", _gd_inst)) == 0
      and 'agent_loaded com.brettjohnson.astro-ship "$ship_plist"' in _gd_inst
      and 'agent_loaded com.brettjohnson.astro-import "$new_plist"' in _gd_inst
      and "launchctl bootstrap" in _gd_inst and _gd_inst.count("macOS did not load") == 2,
      "install-scripts.sh")
_gd_ps = open(os.path.join(HERE, "install-windows.ps1"), encoding="utf-8-sig").read()
_gd_cmd = open(os.path.join(HERE, "Install on Windows.cmd"), encoding="utf-8-sig").read()
check("GD the Windows installer works out a contract file's hash through .NET, never Get-FileHash (started from a "
      "PowerShell 7 window that command is missing, and both files were taken for edited ones on 16 Nov); a hash "
      "that can't be worked out is said, not guessed; a stale .new beside an up-to-date file goes; and the .cmd "
      "clears PSModulePath before it starts Windows PowerShell",
      lambda: not re.search(r"^[^#\n]*Get-FileHash\s+-", _gd_ps, re.M)
      and "$have = Get-Sha256Hex $dst" in _gd_ps and "$want = Get-Sha256Hex $src" in _gd_ps
      and "[System.Security.Cryptography.SHA256]::Create()" in _gd_ps and "could not be compared" in _gd_ps
      and re.search(r"if \(\$have -eq \$want\) \{\s*(?:#[^\n]*\n\s*)?if \(Test-Path -LiteralPath \"\$dst\.new\"\) \{ Remove-Item", _gd_ps)
      and 'set "PSModulePath="' in _gd_cmd
      and _gd_cmd.index('set "PSModulePath="') < _gd_cmd.index("powershell -NoProfile"),
      "install-windows.ps1 / Install on Windows.cmd")
if shutil.which("bash"):
    _gd_bn = subprocess.run(["bash", "-n", os.path.join(HERE, "install-scripts.sh")], capture_output=True, text=True)
    check("GD install-scripts.sh still parses (bash -n)", lambda: _gd_bn.returncode == 0, _gd_bn.stderr[-300:])
else:
    skip("GD install-scripts.sh still parses (bash -n): no bash here")


# ── the join: 31 Oct's two _verify folders made one again (--rejoin-verify, on the PC) ──
# The Mac ships three frames and the PC's sweep checks them; _verify is moved into a tidy-up folder; the Mac
# ships a fourth and the PC checks it, both into a NEW _verify that knows nothing of the first three.
GDj = teh.Env("GDj", asiair=False, seestar=True)
GDj.env.update(D7_MAC)
_gdj_pc = dict(PCX, ASIAIR_STATE=os.path.join(GDj.root, "pc-state"))     # the PC has its own state folder
os.makedirs(os.path.join(GDj.archive, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260910-230402"):
    GDj.add_seestar_sub("M 27", st)
GDj.run("--no-ship")
GDj.run("--ship")
GDj.run("--sweep", extra_env=_gdj_pc)
_gdj_live = os.path.join(GDj.archive, "_verify")
with open(os.path.join(_gdj_live, "askar_rig_map.csv"), "w") as f:
    f.write("rig,scope\n")                                                # a file of Brett's own, only in the old folder
with open(os.path.join(_gdj_live, "mac", "ledger-snapshot.json.21359.86.tmp"), "w") as f:
    f.write("half a snapshot")                                            # a dead temp file (there was one, 76 MB)
with open(os.path.join(_gdj_live, "pc", "inventory-E-20261031T111658Z.jsonl"), "w") as f:
    f.write("{}\n")                                                       # a superseded inventory listing
_gdj_old = os.path.join(GDj.archive, "zzArchive Scripts and Stuff", "_verify")
os.makedirs(os.path.dirname(_gdj_old))
os.rename(_gdj_live, _gdj_old)
GDj.add_seestar_sub("M 27", "20260911-224402")
GDj.run("--no-ship")
r = GDj.run("--ship")
assert "Shipped 1 file(s)" in r.stdout, r.stdout[-300:]
GDj.run("--sweep", extra_env=_gdj_pc)

def gdj_tree(d):
    out = {}
    for root, _dirs, files in os.walk(d):
        for fn in files:
            with open(os.path.join(root, fn), "rb") as f:
                out[os.path.relpath(os.path.join(root, fn), d).replace("\\", "/")] = f.read()
    return out

_gdj_old0, _gdj_live0 = gdj_tree(_gdj_old), gdj_tree(_gdj_live)
r = GDj.run("--rejoin-verify", _gdj_old, extra_env=_gdj_pc)
_gdj_dry = r.stdout.replace("\\", "/")
check("GD --rejoin-verify is a dry run unless --apply: it names the two logs to join (old rows, then live rows), "
      "the file only the old folder has, what stays as it is and what is left behind (a temp file, an old "
      "inventory listing), exits 0 and changes nothing in either folder",
      lambda: r.returncode == 0 and "join   mac/shipped.jsonl: 6 old rows" in _gdj_dry and "then the 2 live rows" in _gdj_dry
      and "join   pc/verified.jsonl: 3 old rows" in _gdj_dry and "askar_rig_map.csv" in _gdj_dry
      and "an unfinished temporary file" in _gdj_dry and "an old inventory listing" in _gdj_dry
      and "[dry-run] Nothing changed" in _gdj_dry
      and gdj_tree(_gdj_old) == _gdj_old0 and gdj_tree(_gdj_live) == _gdj_live0, (r.stdout + r.stderr)[-700:])
# refusals: a ship in progress (the lock held by another computer), a folder that is no _verify, the live one itself
_gdj_lock = probe(dict(GDj.env, **_gdj_pc),
    "p = os.path.join(m.ARCHIVE_MOUNT, '_verify', 'lock', 'ship.lock')\n"
    "os.makedirs(os.path.dirname(p), exist_ok=True)\n"
    "json.dump({'schema': m.SHIP_LOCK_SCHEMA, 'machineId': 'mac', 'machine': 'another-computer', 'host': 'Mac', "
    "'pid': 1, 'op': 'ship', 'startedAt': m._utc_iso(), 'renewedAt': m._utc_iso()}, open(p, 'w'))\n"
    "print(json.dumps({'ok': True}))\n")
r_busy = GDj.run("--rejoin-verify", _gdj_old, "--apply", extra_env=_gdj_pc)
_gdj_busy_same = gdj_tree(_gdj_live) == dict(_gdj_live0, **{"lock/ship.lock": gdj_tree(_gdj_live).get("lock/ship.lock")})
os.remove(os.path.join(_gdj_live, "lock", "ship.lock"))
os.makedirs(os.path.join(GDj.root, "not-a-verify"))
r_not = GDj.run("--rejoin-verify", os.path.join(GDj.root, "not-a-verify"), "--apply", extra_env=_gdj_pc)
r_self = GDj.run("--rejoin-verify", os.path.join(_gdj_live, "mac"), "--apply", extra_env=_gdj_pc)
check("GD --rejoin-verify --apply refuses, changing nothing: while a ship holds the archive's lock; for a folder "
      "that is no _verify; for the live _verify or a folder inside it (each exits 1 and says why)",
      lambda: _gdj_lock == {"ok": True} and r_busy.returncode == 1 and "nothing was changed" in r_busy.stdout and _gdj_busy_same
      and r_not.returncode == 1 and "doesn't look like a _verify folder" in r_not.stderr
      and r_self.returncode == 1 and "live _verify itself" in r_self.stderr and gdj_tree(_gdj_old) == _gdj_old0,
      f"{r_busy.returncode} {r_busy.stdout[-200:]!r} | {r_not.returncode} {r_not.stderr[-150:]!r} | {r_self.returncode} {r_self.stderr[-150:]!r}")
r = GDj.run("--rejoin-verify", _gdj_old, "--apply", extra_env=_gdj_pc)
_gdj_live1 = gdj_tree(_gdj_live)
check("GD --rejoin-verify --apply: each log is exactly the old bytes then the live bytes, the old-only file is back "
      "byte for byte, the live snapshot stays the live one, the temp file and the old inventory listing are not "
      "brought, the note is there, exit 0; and the old folder is unchanged, every byte",
      lambda: r.returncode == 0
      and _gdj_live1["mac/shipped.jsonl"] == _gdj_old0["mac/shipped.jsonl"] + _gdj_live0["mac/shipped.jsonl"]
      and _gdj_live1["pc/verified.jsonl"] == _gdj_old0["pc/verified.jsonl"] + _gdj_live0["pc/verified.jsonl"]
      and _gdj_live1["askar_rig_map.csv"] == b"rig,scope\n"
      and _gdj_live1["mac/ledger-snapshot.json"] == _gdj_live0["mac/ledger-snapshot.json"]
      and not any(k.endswith(".tmp") or "inventory-E-2026" in k for k in _gdj_live1)
      and "READ ME - do not move this folder.txt" in _gdj_live1 and gdj_tree(_gdj_old) == _gdj_old0,
      (r.stdout + r.stderr)[-600:])
_gdj_keep = sorted(k for k in _gdj_live1 if k.startswith("pc/rejoin-"))
_gdj_man = json.loads(next((_gdj_live1[k] for k in _gdj_keep if k.endswith("/manifest.json")), b"{}"))
_gdj_logs = probe(dict(GDj.env, **_gdj_pc), "print(json.dumps([p.replace(os.sep, '/') for p in m._ship_log_files(m.ARCHIVE_MOUNT)]))")
check("GD the join keeps each joined log as it stood, with a manifest, in _verify/pc/rejoin-<stamp> (the PC's own "
      "folder), and nothing that reads ship logs takes the kept copies for logs",
      lambda: len(_gdj_keep) == 3 and [j["file"].replace("\\", "/") for j in _gdj_man["joined"]] == ["mac/shipped.jsonl", "pc/verified.jsonl"]
      and _gdj_man["joined"][0]["bytes"] == len(_gdj_live1["mac/shipped.jsonl"]) and _gdj_man["failed"] == []
      and next(_gdj_live1[k] for k in _gdj_keep if k.endswith("/mac/shipped.jsonl")) == _gdj_live0["mac/shipped.jsonl"]
      and isinstance(_gdj_logs, list) and len(_gdj_logs) == 1 and not any("rejoin-" in x for x in _gdj_logs),
      f"{_gdj_keep} {_gdj_man} {_gdj_logs}")
r = GDj.run("--rejoin-verify", _gdj_old, "--apply", extra_env=_gdj_pc)
check("GD run again, the join finds nothing to do and changes nothing (the logs already begin with the old rows)",
      lambda: r.returncode == 0 and "Nothing to do" in r.stdout and gdj_tree(_gdj_live) == _gdj_live1,
      (r.stdout + r.stderr)[-300:])
r = GDj.run("--ship")
check("GD after the join the Mac's next ship marks all four frames as checked by the PC: the three whose proof "
      "was in the moved folder as well as the one since",
      lambda: "4 frame(s) confirmed verified by the PC sweep" in r.stdout
      and all(e.get("archiveVerifiedAt") for e in GDj.ledger()["files"].values() if e.get("archiveLocation")),
      r.stdout[:300])


# ── the status line (1.10.2): "only on the Mac" is said only of a copy that is on the Mac ──
# Brett's Mac, 16 Nov 2026: "421 frames only on the Mac" for 421 ledger rows whose files were not on the Mac
# at all (moved or deleted by hand long before, never recorded on the archive).
_gds_fit = next(os.path.join(r_, f_) for r_, _d, fs_ in os.walk(GD.sdest30) for f_ in fs_ if f_.lower().endswith(".fit"))
_GDS_CODE = (
    "import os\n"
    "day, fn = os.path.split(sys.argv[2])\n"
    "root = m.SEESTAR_DEST_S30\n"
    "base = {'clearedFromCamera': True, 'verifiedAtImport': True, 'sourceType': 'sub'}\n"
    "rows = {\n"
    " 'here':        dict(base, dest=day, filename=fn),\n"
    " 'file-gone':   dict(base, dest=day, filename='Light_gone_30.0s_LP_20260801-000000.fit'),\n"
    " 'folder-gone': dict(base, dest=os.path.join(root, 'Moved (X 1)', 'X 1_sub Day 1'), filename='a.fit'),\n"
    " 'elsewhere':   dict(base, dest=os.path.join(os.environ['ASTRO_TEST_ROOT'], 'not-a-workbench', 'Day 1'), filename='a.fit'),\n"
    " 'no-path':     dict(base),\n"
    " 'rider':       dict(base, sourceType='sub-jpg', dest=day, filename='gone.jpg'),\n"
    " 'archived':    dict(base, dest=day, filename='gone2.fit', archiveVerifiedAt='2026-10-01T033000'),\n"
    "}\n"
    "class S: pass\n"
    "def line(keys):\n"
    "    st = S(); st.ledger_corrupt = False\n"
    "    st.ledger = {'version': 1, 'files': {k: rows[k] for k in keys}}\n"
    "    return m.status_summary(st)\n"
    "out = {'all': line(rows), 'gone': line(['file-gone', 'folder-gone', 'rider', 'archived']),\n"
    "       'plain': line(['here', 'elsewhere', 'no-path']), 'none': line(['rider', 'archived']),\n"
    "       'old': m.only_on_this_machine(type('S', (), {'ledger': {'files': rows}})())}\n"
    "empty = os.path.join(os.environ['ASTRO_TEST_ROOT'], 'empty-workbench'); os.makedirs(empty, exist_ok=True)\n"
    "rows['folder-gone']['dest'] = os.path.join(empty, 'Moved (X 1)', 'X 1_sub Day 1')\n"
    "m.SEESTAR_DEST_S30 = empty\n"
    "out['emptyRoot'] = line(['folder-gone'])\n"
    "print(json.dumps(out))\n")
_r = subprocess.run([sys.executable, "-c",
                     "import importlib.util, json, os, sys\n"
                     "s = importlib.util.spec_from_file_location('eng', sys.argv[1])\n"
                     "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n" + _GDS_CODE,
                     SCRIPT, _gds_fit], env=GD.env, input="", capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=120)
try:
    _gds = json.loads(_r.stdout.strip().splitlines()[-1])
except (ValueError, IndexError):
    _gds = {"error": (_r.stdout + _r.stderr)[-400:]}
check("GD the status line counts a frame as 'only on the Mac' when its copy is there, or can't be looked for (a "
      "folder outside every import folder, a row with no path); a copy whose folder is there without the file, or "
      "whose folder has gone from an import folder that is there, is counted apart as not found; riders and "
      "archive-verified rows count as neither; the ship's own figure is unchanged",
      lambda: _gds["all"]["onlyHere"] == 3 and _gds["all"]["notFound"] == 2 and _gds["all"]["safe"] is False
      and _gds["all"]["text"] == "3 frames only on the Mac · 2 frames not on the Mac and not yet verified on the archive"
      and _gds["old"] == 5, json.dumps(_gds)[:900])
check("GD with nothing only here the line says this computer is safe and names the not-found frames apart "
      "(safe true, onlyHere 0, notFound 2); with none not found the line and its keys are exactly as before",
      lambda: _gds["gone"] == {"safe": True, "onlyHere": 0, "machine": "Mac", "notFound": 2, "notFoundSent": _gds["gone"].get("notFoundSent"),
                               "text": "Everything on the Mac is safe · 2 frames not on the Mac and not yet verified on the archive"}
      and _gds["gone"]["notFoundSent"] in (0, 1, 2)
      and _gds["plain"] == {"safe": False, "onlyHere": 3, "machine": "Mac", "text": "3 frames only on the Mac"}
      and _gds["none"] == {"safe": True, "onlyHere": 0, "machine": "Mac", "text": "Everything is safe"},
      json.dumps(_gds)[:900])
check("GD an import folder that is missing or empty (a disk not connected) tells nothing: a row under it is never "
      "taken for gone, it stays 'only on the Mac'",
      lambda: _gds["emptyRoot"] == {"safe": False, "onlyHere": 1, "machine": "Mac", "text": "1 frame only on the Mac"},
      json.dumps(_gds.get("emptyRoot")))


# ═══════════════ Summary ═════════════════════════════════════════════════════
print("\n── Chain SF, 1.11.4: the roof only has to read closed; Pull anyway; file and check in one go ──")
# Brett, 29 Nov 2026, refused twice in a morning with the roof closed and a night's frames waiting: "this roof
# thing is killing me", then "buttons that I can press… so if I want to pull then and there I can".
_rr_env = {k: v for k, v in SFM.env.items() if k != "STARFRONT_ROOF_CLOSED_HOURS"}     # the shipped default
_rr_keep, SFM.env = SFM.env, _rr_env
_rr_live = os.path.join(SFM.state, "starfront-pull-live.json")
def rr_last():
    try:
        return (json.load(open(_rr_live, encoding="utf-8")).get("last") or {})
    except (OSError, ValueError):
        return {}
_rr0 = probe(_rr_env, "print(json.dumps([m.STARFRONT_ROOF_CLOSED_HOURS, m.STARFRONT_QUIET_HOURS]))\n")
sfq_roof(SFM, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 5, 30))          # closed half an hour before 'now'
_rr1 = SFM.run("--starfront-pull", "M 31", "--dry-run", extra_env=_SFM_NIGHT)
_rr1_old = SFM.run("--starfront-pull", "M 31", "--dry-run", extra_env={**_SFM_NIGHT, "STARFRONT_ROOF_CLOSED_HOURS": "2"})
check("SF10 the roof only has to READ closed: with it closed for half an hour and the telescope quiet, a pull passes "
      "every guard (the default is no wait: STARFRONT_ROOF_CLOSED_HOURS 0, STARFRONT_QUIET_HOURS 2); the old wait is "
      "one setting away ('closed for 0.5 h… waits for 2 hours')",
      lambda: _rr0 == [0, 2] and _rr1.returncode == 0 and "Dry run: every guard passed" in _rr1.stdout
      and _rr1_old.returncode == 1 and "closed for 0.5 h" in _rr1_old.stderr and "waits for 2 hours" in _rr1_old.stderr,
      f"{_rr0} {_rr1.stdout[-300:]!r} {_rr1.stderr[-300:]!r} {_rr1_old.stderr[-300:]!r}")
sfq_roof(SFM, 15, "Roof Status: OPEN\n", (2026, 11, 7, 5, 30))
_rr2 = SFM.run("--starfront-pull", "M 31", extra_env=_SFM_NIGHT)
_rr2_last = rr_last()
check("SF10 an open roof still refuses, in words without a wait ('waits until the roof is closed'), and the live file "
      "says only the roof stood in the way (refusedFor roof), which is what the page's Pull anyway reads",
      lambda: _rr2.returncode == 1 and "Pull refused: the B15 roof is open. A pull waits until the roof is closed." in _rr2.stderr
      and _rr2_last.get("refusedFor") == "roof" and _rr2_last.get("ok") is False and "roof is open" in str(_rr2_last.get("words")),
      _rr2.stderr[-400:] + json.dumps(_rr2_last))
sfq_roof(SFM, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 5, 30))
os.utime(_sfm_subs[3], (_sfdt(2026, 11, 7, 5, 30, tzinfo=_sftz.utc).timestamp(),) * 2)       # a frame saved half an hour ago
_rr3 = SFM.run("--starfront-pull", "M 31", extra_env=_SFM_NIGHT)
_rr3_last = rr_last()
_rr3_all = SFM.run("--starfront-pull", "all", extra_env=_SFM_NIGHT)
_rr3_all_last = rr_last()
_rr4 = SFM.run("--starfront-pull", "M 31", "--dry-run", "--even-if-busy", extra_env=_SFM_NIGHT)
os.utime(_sfm_subs[3], (_sfdt(2026, 11, 7, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)        # three hours ago again
_rr5 = SFM.run("--starfront-pull", "M 31", "--dry-run", extra_env={**_SFM_NIGHT, "STARFRONT_QUIET_HOURS": "6"})
check("SF10 the telescope's own files still decide by themselves: a frame saved 30 minutes ago refuses the pull "
      "(refusedFor busy in the live file, for one project and for 'all', whose closing line carries the reason); "
      "--even-if-busy pulls anyway for that run and says so; the quiet time has its own setting now "
      "(STARFRONT_QUIET_HOURS 6: 'quiet for 6 hours' with the newest frame three hours old)",
      lambda: _rr3.returncode == 1 and "saved a frame 30 minutes ago" in _rr3.stderr and _rr3_last.get("refusedFor") == "busy"
      and _rr3_all.returncode == 1 and _rr3_all_last.get("refusedFor") == "busy" and "saved a frame 30 minutes ago" in str(_rr3_all_last.get("words"))
      and _rr4.returncode == 0 and "Pulling anyway (--even-if-busy)" in _rr4.stdout + _rr4.stderr and "Dry run: every guard passed" in _rr4.stdout
      and _rr5.returncode == 1 and "quiet for 6 hours" in _rr5.stderr,
      _rr3.stderr[-300:] + json.dumps([_rr3_last, _rr3_all_last]) + _rr4.stdout[-300:] + _rr4.stderr[-300:] + _rr5.stderr[-300:])
SFM.env = _rr_keep
# file and check: the ship, the read-back, the ship again, in one go
FC = teh.Env("FC", asiair=False, seestar=True)
FC.env.update(PCX)
os.makedirs(os.path.join(FC.archive, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260910-230402"):
    FC.add_seestar_sub("M 27", st)
FC.run("--no-ship")
_fc1 = FC.run("--file-and-check")
_fc_live = json.load(open(os.path.join(FC.state, "starfront-pull-live.json"), encoding="utf-8"))
_fc_led = [e for e in FC.ledger()["files"].values()]
_fc2 = FC.run("--file-and-check")
check("SF10 --file-and-check does in one go what otherwise waits for 09:30, 21:30 and 03:30: it files the three "
      "frames that are home, reads each archive copy back, and marks the passes in the ledger (three steps, said); "
      "the live file ends as an archive job that went well ('3 copies read back and passed'); run again there is "
      "nothing waiting and it says so",
      lambda: _fc1.returncode == 0 and "Step 1 of 3" in _fc1.stdout and "Shipped 3 file(s)" in _fc1.stdout
      and "Step 2 of 3" in _fc1.stdout and "3 shipped file(s) to check" in _fc1.stdout and "Step 3 of 3" in _fc1.stdout
      and "Filed and checked: 3 copies read back and passed." in _fc1.stdout
      and len(_fc_led) == 3 and all(e.get("archiveLocation") and e.get("archiveVerifiedAt") for e in _fc_led)
      and _fc_live.get("running") is False and _fc_live["last"].get("kind") == "archive" and _fc_live["last"].get("ok") is True
      and "3 copies read back and passed" in _fc_live["last"].get("words", "")
      and _fc2.returncode == 0 and "nothing was waiting to be checked" in _fc2.stdout,
      _fc1.stdout[-1200:] + _fc1.stderr[-400:] + json.dumps(_fc_live) + _fc2.stdout[-300:])
_fc_stages = probe(FC.env,
    "seen = []\n"
    "w = m._write_json_file\n"
    "def spy(path, doc):\n"
    "    if str(path).endswith(m.SF_LIVE_FILE) and doc.get('running'):\n"
    "        seen.append((doc.get('kind'), doc.get('stage'), doc.get('filesDone'), doc.get('files')))\n"
    "    return w(path, doc)\n"
    "m._write_json_file = spy\n"
    "m.sf_live_begin('the archive', kind='archive')\n"
    "b = m._LiveBeat(m.ARCHIVE_MOUNT)\n"
    "m._SF_LIVE_CTX['last'] = 0.0; b(progress='1/4', force=True)\n"
    "m._SF_LIVE_CTX['last'] = 0.0; b(progress='4/4')\n"
    "m.sf_live_end(True, 'done')\n"
    "print(json.dumps({'seen': seen, 'ended': m.sf_live_read()}))\n")
check("SF10 while the copies are read back the live file counts them for the page (kind archive, stage reading-back, "
      "1 of 4, then 4 of 4), and a pull's live file is told from it by its kind",
      lambda: ["archive", "reading-back", 1, 4] in _fc_stages["seen"] and ["archive", "reading-back", 4, 4] in _fc_stages["seen"]
      and _fc_stages["ended"]["last"]["kind"] == "archive",
      json.dumps(_fc_stages)[:700])

print("\n── Chain SF, 1.11.5: pulls just run; the roof is shown, not obeyed; the roof's day and the site's sky ──")
# Brett, 29 Nov 2026: "I just want to get on and copy stuff. The default experience should be to just run… I need
# to know when the roof is open and closed, and a visual as to when it was last checked… a dynamic digital clock
# as to the time in Rockwood, Texas and here… This needs to be a frictionless experience."
_jr_env = {k: v for k, v in SFM.env.items() if k not in ("STARFRONT_ROOF_CLOSED_HOURS", "STARFRONT_WAIT_FOR_ROOF")}
_jr_keep, SFM.env = SFM.env, _jr_env
_jr0 = probe(_jr_env, "print(json.dumps([m.STARFRONT_WAIT_FOR_ROOF, m.STARFRONT_PLACE]))\n")
sfq_roof(SFM, 15, "Roof Status: OPEN\n", (2026, 11, 7, 1, 0))                                 # open since dusk
os.utime(_sfm_subs[3], (_sfdt(2026, 11, 7, 5, 30, tzinfo=_sftz.utc).timestamp(),) * 2)       # and a frame saved half an hour ago
_jr1 = SFM.run("--starfront-pull", "M 31", "--dry-run", extra_env=_SFM_NIGHT)
_jr1_wait = SFM.run("--starfront-pull", "M 31", "--dry-run", extra_env={**_SFM_NIGHT, "STARFRONT_WAIT_FOR_ROOF": "1"})
_jr2 = probe({**_jr_env, **_SFM_NIGHT},
    "now = m.datetime(2026, 11, 7, 6, 0, tzinfo=m.timezone.utc)\n"
    "m.SF_PULL_ROOF_EVERY = 0.0\n"
    "c = m.sf_pull_watcher(now); a = c()\n"
    "m.STARFRONT_WAIT_FOR_ROOF = True\n"
    "c = m.sf_pull_watcher(now); b = c()\n"
    "print(json.dumps({'run': a, 'wait': b, 'log': len(m.sf_roof_log())}))\n")
os.utime(_sfm_subs[3], (_sfdt(2026, 11, 7, 3, 0, tzinfo=_sftz.utc).timestamp(),) * 2)
check("SF11 the default is to just run (STARFRONT_WAIT_FOR_ROOF false): with the roof OPEN and a frame saved half an "
      "hour ago a pull passes every guard, saying only that the telescope may be working and it may be slow; a "
      "running pull is not stopped by an open roof (the roof is still read, for the record); the setting brings "
      "the waits back ('the B15 roof is open', and the watcher stops the pull)",
      lambda: _jr0 == [False, "Rockwood, Texas"] and _jr1.returncode == 0 and "Dry run: every guard passed" in _jr1.stdout
      and "roof is open, so the telescope may be working: this pull may be slow" in _jr1.stdout
      and "saved a frame 30 minutes ago, so it may be working" in _jr1.stdout
      and _jr1_wait.returncode == 1 and "Pull refused: the B15 roof is open" in _jr1_wait.stderr
      and _jr2["run"] is None and "roof has opened" in str(_jr2["wait"]) and _jr2["log"] >= 2,
      _jr1.stdout[-600:] + _jr1.stderr[-200:] + _jr1_wait.stderr[-200:] + json.dumps(_jr2))
_jr3 = probe(_jr_env,
    "D = lambda h, mi=0, d=7: m.datetime(2026, 11, d, h, mi, tzinfo=m.timezone.utc)\n"
    "I = m._utc_iso\n"
    "R = lambda at, state, since=None: {'at': I(at), 'state': state, 'since': I(since) if since else None}\n"
    "S = lambda rows, a, b: [(x['from'][11:16], x['to'][11:16], x['state']) for x in m.sf_roof_spans(rows, a, b)]\n"
    "ev = m.sf_sun_events(D(0, 0, 29), D(0, 0, 30))\n"
    "print(json.dumps({\n"
    " 'steady': S([R(D(1), 'closed', D(0, 30, 6)), R(D(1, 20), 'closed', D(0, 30, 6)), R(D(1, 40), 'closed', D(0, 30, 6))], D(0), D(2)),\n"
    " 'change': S([R(D(1), 'closed', D(0, 30, 6)), R(D(1, 20), 'open', D(1, 12)), R(D(1, 40), 'open', D(1, 12))], D(0), D(2)),\n"
    " 'gap': S([R(D(1), 'closed', D(0, 30, 6)), R(D(5), 'closed', D(0, 30, 6))], D(0), D(6)),\n"
    " 'gapChange': S([R(D(1), 'open', D(0, 30)), R(D(5), 'closed', D(4))], D(0), D(6)),\n"
    " 'unread': S([R(D(1), 'unknown'), R(D(1, 20), 'closed')], D(0), D(2)),\n"
    " 'none': S([], D(0), D(2)),\n"
    " 'sun': [[t.strftime('%H:%M'), k] for t, k in ev]}))\n")
check("SF11 the roof's day, from the log's readings (each says the state then, and when the roof last moved): a "
      "steady closed roof is one span from the window's start; a change is put at the minute the roof moved, not "
      "at the reading; a roof that did not move across a long gap is one span (its file's date proves it); one "
      "that moved in the gap is 'not checked' between the last reading's reach and the move; an unreadable file "
      "claims nothing; no readings, nothing known. Sunrise and sunset at the site on 29 Nov come out at about "
      "13:12 and 23:38 UTC",
      lambda: _jr3["steady"] == [["00:00", "02:00", "closed"]]
      and _jr3["change"] == [["00:00", "01:12", "closed"], ["01:12", "02:00", "open"]]
      and _jr3["gap"] == [["00:00", "05:45", "closed"], ["05:45", "06:00", "unknown"]]
      and _jr3["gapChange"] == [["00:00", "00:30", "unknown"], ["00:30", "01:45", "open"], ["01:45", "04:00", "unknown"],
                               ["04:00", "05:45", "closed"], ["05:45", "06:00", "unknown"]]
      and _jr3["unread"] == [["00:00", "01:20", "unknown"], ["01:20", "02:00", "closed"]]
      and _jr3["none"] == [["00:00", "02:00", "unknown"]]
      and [k for _t, k in _jr3["sun"]] == ["sunrise", "sunset"]
      and abs(int(_jr3["sun"][0][0][:2]) * 60 + int(_jr3["sun"][0][0][3:]) - (13 * 60 + 12)) <= 12
      and abs(int(_jr3["sun"][1][0][:2]) * 60 + int(_jr3["sun"][1][0][3:]) - (23 * 60 + 38)) <= 12,
      json.dumps(_jr3))
sfq_roof(SFM, 15, "Roof Status: CLOSED\n", (2026, 11, 7, 5, 30))
_jr4 = SFM.run("--starfront-roof", extra_env=_SFM_NIGHT)
_jr4_rows = probe(_jr_env, "print(json.dumps(m.sf_roof_log()[-1]))\n")
os.remove(SFM.tunnel)
_jr4_down = SFM.run("--starfront-roof", extra_env=_SFM_NIGHT)
open(SFM.tunnel, "w").close()
_jr5 = probe({**_jr_env, **_SFM_NIGHT},
    "d = m.starfront_page_doc(now=m.datetime(2026, 11, 7, 6, 0, tzinfo=m.timezone.utc))\n"
    "print(json.dumps({'sky': d.get('sky'), 'waitForRoof': d.get('waitForRoof')}, default=str))\n")
_jr5s = _jr5.get("sky") or {}
check("SF11 --starfront-roof reads the roof once, says it with the time at the site ('The B15 roof is CLOSED since "
      "23:30 at the site') and adds the reading to the roof log; with the tunnel down it says so and reads nothing "
      "(exit 1). The page's document carries the sky: the place and its zone, night or day now, the next sunrise, "
      "the roof now with when it last moved and when it was read, its spans over the last 24 hours ending now, the "
      "nights in that window, and that pulls do not wait for the roof",
      lambda: _jr4.returncode == 0 and "The B15 roof is CLOSED since 23:30 at the site." in _jr4.stdout
      and _jr4_rows.get("state") == "closed" and _jr4_rows.get("since", "").startswith("2026-11-07T05:30")
      and _jr4_down.returncode == 1 and "tunnel to Starfront is down" in _jr4_down.stdout + _jr4_down.stderr
      and _jr5.get("waitForRoof") is False and _jr5s.get("place") == "Rockwood, Texas" and _jr5s.get("tz") == "America/Chicago"
      and _jr5s.get("night") is True and _jr5s["next"]["kind"] == "sunrise" and _jr5s["roof"]["state"] == "closed"
      and _jr5s["roof"]["since"].startswith("2026-11-07T05:30") and _jr5s["spans"][-1]["state"] == "closed"
      and _jr5s["spans"][-1]["to"].startswith("2026-11-07T06:00") and _jr5s["spans"][0]["from"].startswith("2026-11-06T06:00")
      and _jr5s["nights"] and _jr5s["nights"][-1]["to"].startswith("2026-11-07T06:00") and _jr5s["waitForRoof"] is False,
      _jr4.stdout[-300:] + _jr4_down.stdout[-200:] + _jr4_down.stderr[-200:] + json.dumps(_jr5, default=str)[:1500])
SFM.env = _jr_keep

print("\n── Chain RV: the archive's records rebuilt from the ledger after _verify was deleted (1.11.2) ──")
# 27 Nov 2026: the archive's _verify folder was deleted by hand, for good. The
# importer started an empty one and raised its alarm, but the copies filed
# before that and not yet read back had lost their place in the night check's
# queue for ever: the check reads only what a ship log calls shipped.
RV = teh.Env("RV", asiair=False, seestar=True)
RV.env.update(D7_MAC)
os.makedirs(os.path.join(RV.archive, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260910-230402"):
    RV.add_seestar_sub("M 27", st)
RV.run("--no-ship")
assert "Shipped 3 file(s)" in RV.run("--ship").stdout
RV.run("--sweep", extra_env=PCX)                 # the night check passes the three
RV.run("--ship")                                 # and this ship stamps them in the ledger
for st in ("20260911-224402", "20260911-225402"):
    RV.add_seestar_sub("M 27", st)
RV.run("--no-ship")
assert "Shipped 2 file(s)" in RV.run("--ship").stdout   # two more filed, not yet read back
_rv_log = os.path.join(RV.archive, "_verify", "mac", "shipped.jsonl")
_rv_ver = os.path.join(RV.archive, "_verify", "pc", "verified.jsonl")
_rv_watch = os.path.join(RV.state, "archive-watch.json")

def rv_rows(path, **match):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if all(r.get(k) == v for k, v in match.items()):
                    out.append(r)
    except OSError:
        pass
    return out

def rv_stamped():
    return sorted(e["filename"] for e in RV.ledger()["files"].values() if e.get("archiveVerifiedAt"))

def rv_alarm():
    try:
        with open(_rv_watch, encoding="utf-8") as f:
            return (json.load(f).get("alarms") or {}).get("history-lost")
    except (OSError, ValueError):
        return None

_rv_before = rv_stamped()
shutil.rmtree(os.path.join(RV.archive, "_verify"))          # the deletion (the test's own fixture)
RV.run("--ship")                                             # the alarm; an empty _verify starts
_rv_sweep0 = RV.run("--sweep", extra_env=PCX)
RV.run("--ship")
check("RV the fault: with _verify deleted the importer raises its alarm and starts an empty one, and the two copies "
      "filed before it went are never read back: the night check finds nothing to check, and no ship stamps them",
      lambda: len(_rv_before) == 3 and rv_alarm() and "0 shipped file(s) to check" in _rv_sweep0.stdout
      and rv_stamped() == _rv_before and rv_rows(_rv_ver) == [],
      f"{_rv_before} {rv_alarm()} {_rv_sweep0.stdout[-300:]!r}")
_rv_dry = RV.run("--rebuild-verify")
check("RV --rebuild-verify without --apply only looks and says: 5 copies filed, 3 passed before (as the ledger "
      "remembers), 2 in no record on the archive; nothing is written and the alarm stands",
      lambda: _rv_dry.returncode == 0 and "filed 5 copies" in _rv_dry.stdout and "3 were read back and passed before" in _rv_dry.stdout
      and "2 are in no record on the archive" in _rv_dry.stdout and "[dry-run] Nothing written" in _rv_dry.stdout
      and "clear the lost-history alarm" in _rv_dry.stdout
      and rv_rows(_rv_log, requeued=True) == [] and rv_alarm(),
      _rv_dry.stdout[-900:] + _rv_dry.stderr[-300:])
_rv_app = RV.run("--rebuild-verify", "--apply")
_rv_q = rv_rows(_rv_log, requeued=True)
_rv_led = {e["archiveLocation"]: e for e in RV.ledger()["files"].values()}
check("RV with --apply the two copies are written again into THIS computer's own ship log, as 'shipped' rows marked "
      "requeued, each with the ledger's own size, hash and ship time; the ledger's stamps are not touched (the "
      "rebuild proves nothing itself); the snapshot is back; the lost-history alarm is cleared and the status line "
      "is its old self",
      lambda: _rv_app.returncode == 0 and "Queued 2 copies" in _rv_app.stdout and len(_rv_q) == 2
      and all(r["state"] == "shipped" and r["requeuedBy"] == "ledger" and r["relpath"] in _rv_led
              and r["sha256"] == _rv_led[r["relpath"]]["sha256"] and r["size"] == _rv_led[r["relpath"]]["size"]
              and r["shippedAt"] == _rv_led[r["relpath"]]["archiveShippedAt"] for r in _rv_q)
      and rv_stamped() == _rv_before and not rv_alarm()
      and os.path.isfile(os.path.join(RV.archive, "_verify", "mac", "ledger-snapshot.json"))
      and "Check the archive" not in RV.run("--status").stdout,
      _rv_app.stdout[-900:] + _rv_app.stderr[-300:] + json.dumps(_rv_q)[:500])
_rv_again = RV.run("--rebuild-verify", "--apply")
check("RV run again it queues nothing twice: the two are 'in a ship log now, waiting for the night check'",
      lambda: len(rv_rows(_rv_log, requeued=True)) == 2 and "2 are in a ship log now" in _rv_again.stdout
      and "Nothing needed queueing" in _rv_again.stdout, _rv_again.stdout[-600:])
_rv_sweep1 = RV.run("--sweep", extra_env=PCX)
_rv_ship1 = RV.run("--ship")
check("RV the night check then reads the two from the archive's own bytes and passes them, and the next ship stamps "
      "them in the ledger: all five are checked again",
      lambda: "2 shipped file(s) to check" in _rv_sweep1.stdout and len(rv_rows(_rv_ver)) == 2
      and len(rv_stamped()) == 5, f"{_rv_sweep1.stdout[-300:]!r} {rv_stamped()}")
# --all: the archive's whole checked list comes back, from the bytes
_rv_all_dry = RV.run("--rebuild-verify", "--all")
_rv_all = RV.run("--rebuild-verify", "--all", "--apply")
_rv_sweep2 = RV.run("--sweep", extra_env=PCX)
check("RV --all also queues the three the ledger remembers as passed, so the archive's own list is whole again: "
      "the night check reads them and verified.jsonl holds all five",
      lambda: "3 are in no record on the archive" in _rv_all_dry.stdout and "Queued 3 copies" in _rv_all.stdout
      and len(rv_rows(_rv_log, requeued=True)) == 5 and "3 shipped file(s) to check" in _rv_sweep2.stdout
      and len({r["relpath"] for r in rv_rows(_rv_ver)}) == 5,
      _rv_all.stdout[-500:] + _rv_sweep2.stdout[-300:])
# a copy that is not where, or what, the ledger recorded is said and never queued
RV2 = teh.Env("RV2", asiair=False, seestar=True)
RV2.env.update(D7_MAC)
os.makedirs(os.path.join(RV2.archive, "S30P"))
for st in ("20260910-224402", "20260910-225402", "20260910-230402"):
    RV2.add_seestar_sub("M 27", st)
RV2.run("--no-ship")
RV2.run("--ship")
shutil.rmtree(os.path.join(RV2.archive, "_verify"))
_rv2_locs = sorted(e["archiveLocation"] for e in RV2.ledger()["files"].values())
_rv2_gone = os.path.join(RV2.archive, *_rv2_locs[0].split("\\"))
_rv2_cut = os.path.join(RV2.archive, *_rv2_locs[1].split("\\"))
os.rename(_rv2_gone, _rv2_gone + ".moved")
with open(_rv2_cut, "r+b") as f:
    f.truncate(os.path.getsize(_rv2_cut) - 2880)
_rv2 = RV2.run("--rebuild-verify", "--apply")
_rv2_q = rv_rows(os.path.join(RV2.archive, "_verify", "mac", "shipped.jsonl"), requeued=True)
_rv2_out = _rv2.stdout + _rv2.stderr
check("RV a copy moved from its recorded place and one with another size are named, counted and never queued; "
      "the one that is as the ledger says is; nothing on the archive is touched",
      lambda: [r["relpath"] for r in _rv2_q] == [_rv2_locs[2]]
      and "not at its recorded place on the archive: " + _rv2_locs[0] in _rv2_out
      and "another size on the archive" in _rv2_out and _rv2_locs[1] in _rv2_out
      and "2 copies are not queued" in _rv2_out
      and os.path.exists(_rv2_gone + ".moved") and os.path.exists(_rv2_cut) and teh.denied(RV2.root) == [],
      _rv2_out[-900:] + json.dumps(_rv2_q)[:300])
# a ship running: nothing is written
RV3 = teh.Env("RV3", asiair=False, seestar=True)
RV3.env.update(D7_MAC)
os.makedirs(os.path.join(RV3.archive, "S30P"))
RV3.add_seestar_sub("M 27", "20260910-224402")
RV3.run("--no-ship")
RV3.run("--ship")
shutil.rmtree(os.path.join(RV3.archive, "_verify"))
os.makedirs(os.path.join(RV3.archive, "_verify", "lock"))
with open(os.path.join(RV3.archive, "_verify", "lock", "ship.lock"), "w", encoding="utf-8") as f:
    json.dump({"schema": "ship-lock/1", "machineId": "chillblast", "machine": "Chillblast", "host": "pc", "platform": "win32",
               "pid": 4242, "op": "ship", "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
               "renewedAt": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}, f)
_rv3 = RV3.run("--rebuild-verify", "--apply")
check("RV while another computer's ship holds the archive lock nothing is written and it says to try again (exit 1)",
      lambda: _rv3.returncode == 1 and "nothing was written" in _rv3.stdout + _rv3.stderr
      and rv_rows(os.path.join(RV3.archive, "_verify", "mac", "shipped.jsonl"), requeued=True) == [],
      (_rv3.stdout + _rv3.stderr)[-500:])
_rv_src = open(os.path.join(HERE, "astro-import.py"), encoding="utf-8").read()
_rv_fn = _rv_src[_rv_src.index("def rebuild_verify_plan("):_rv_src.index("def _ship_mount(mount):")]
check("RV the rebuild's source: it stamps nothing in the ledger (no archiveVerifiedAt is written), deletes, renames "
      "and replaces nothing, and writes only the ship log (append), through the ship lock",
      lambda: not re.search(r'\[\s*"(archiveVerifiedAt|verifiedAt)"\s*\]\s*=', _rv_fn)
      and not re.search(r"os\.(remove|unlink|rename|replace|rmdir)\(|shutil\.", _rv_fn)
      and _rv_fn.count("open(") == 1 and 'open(slog, "a"' in _rv_fn and "_archive_ship_lock(mount, op=\"rebuild\")" in _rv_fn,
      "source guard")

print("\n── Chain PM1: the P: drive move, stage 1: four faults found in review, and the state folder's note (1.12.0) ──")
# 30 Nov 2026: the PC's workbench is moving off the system drive onto P:. Three reviews of the plan found four
# faults that only show once a frame's folder is no longer under the home folder, or the settings file is damaged.
PM1 = teh.Env("PM1", asiair=False, seestar=True)
PM1.env.update(D7_MAC)
os.makedirs(os.path.join(PM1.archive, "S30P"))
for st in ("20260910-224402", "20260910-225402"):
    PM1.add_seestar_sub("M 27", st)
PM1.run("--no-ship")
_pm1_rows = sorted(PM1.ledger()["files"].values(), key=lambda e: e["filename"])
_pm1_gone = os.path.join(_pm1_rows[0]["dest"], _pm1_rows[0]["filename"])
_pm1_home = PM1.env["HOME"]
os.remove(_pm1_gone)                                   # (the test's own fixture: a frame gone from the workbench)
_pm1_ship = PM1.run("--ship")
_pm1_note = os.path.join(PM1.state, "DO NOT DELETE - the importer's records.txt")
_pm1_note_text = open(_pm1_note, encoding="utf-8").read() if os.path.isfile(_pm1_note) else ""
with open(_pm1_note, "a", encoding="utf-8") as f:
    f.write("Brett's own line\n")
PM1.run("--ship")
check("PM1 a frame missing from an import folder that is NOT under the home folder (the PC's P: drive) is said by "
      "the ship ('missing on this computer'), not passed over without a word; the other frame still ships",
      lambda: not os.path.normcase(_pm1_rows[0]["dest"]).startswith(os.path.normcase(_pm1_home))
      and "missing on this computer" in _pm1_ship.stdout + _pm1_ship.stderr and "Shipped 1 file(s)" in _pm1_ship.stdout,
      f"{_pm1_rows[0]['dest']} home={_pm1_home} {_pm1_ship.stdout[-500:]!r} {_pm1_ship.stderr[-300:]!r}")
check("PM1 the state folder carries one plain note saying what it is and that it must not be deleted (the ledger "
      "and the settings stay on the system drive on purpose); it is made once and never rewritten",
      lambda: "DO NOT DELETE, MOVE OR RENAME THIS FOLDER" in _pm1_note_text and "ledger.json" in _pm1_note_text
      and PM1.state in _pm1_note_text and open(_pm1_note, encoding="utf-8").read().endswith("Brett's own line\n"),
      _pm1_note_text[:300])
_pm1_aside = probe(PM1.env,
    "a = os.path.join(m.TEST_ROOT, 'old-disk', 'M 27', 'Day 1'); os.makedirs(a)\n"
    "f1 = os.path.join(a, 'one.fit'); open(f1, 'wb').write(b'x' * 10)\n"
    "f2 = os.path.join(a, 'two.fit'); open(f2, 'wb').write(b'y' * 10)\n"
    "root = os.path.join(m.TEST_ROOT, 'new-disk'); os.makedirs(root)\n"
    "r1 = m.sf_set_aside(f1, root)\n"                       # not under the root at all
    "real = m.os.path.relpath\n"
    "def other_drive(p, start=None):\n"
    "    raise ValueError('path is on drive C:, start on drive P:')\n"
    "m.os.path.relpath = other_drive\n"
    "try:\n"
    "    r2 = m.sf_set_aside(f2, root); err = None\n"
    "except Exception as e:\n"
    "    r2, err = None, repr(e)\n"
    "m.os.path.relpath = real\n"
    "inside = os.path.join(root, 'M 27', 'x.fit'); os.makedirs(os.path.dirname(inside)); open(inside, 'wb').write(b'z')\n"
    "r3 = m.sf_set_aside(inside, root)\n"
    "rel = lambda q: os.path.relpath(q, m.TEST_ROOT).replace(os.sep, '/') if q else None\n"
    "print(json.dumps({'r1': rel(r1), 'r2': rel(r2), 'r3': rel(r3), 'err': err, 'left': sorted(os.listdir(a)), 'newdisk': sorted(os.listdir(root))}))\n")
check("PM1 setting a mismatched copy aside never fails because the copy is on another drive from the destination "
      "(Windows raises there; a row from before the move): it is set aside beside itself, on its own disk, and a "
      "copy inside the destination goes to the destination's own quarantine as before",
      lambda: _pm1_aside["err"] is None
      and _pm1_aside["r1"] == "old-disk/M 27/Day 1/_Quarantine/starfront-mismatch/one.fit"
      and _pm1_aside["r2"] == "old-disk/M 27/Day 1/_Quarantine/starfront-mismatch/two.fit"
      and _pm1_aside["r3"] == "new-disk/_Quarantine/starfront-mismatch/M 27/x.fit"
      and _pm1_aside["left"] == ["_Quarantine"], json.dumps(_pm1_aside))
# a JPEG preview whose sibling row points at the old disk
PMJ = teh.Env("PMJ", asiair=False, seestar=True)
PMJ.env["SEESTAR_IMPORT_SUB_JPEGS"] = "1"
def pmj_add(stamp, jpg, target="M 33"):
    base = f"Light_{target}_30.0s_IRCUT_{stamp}"
    fp = os.path.join(PMJ.myworks, f"{target}_sub", base + ".fit")
    if not os.path.exists(fp):
        teh.make_seestar_fits(fp, creator="Seestar S50 Pro", exptime=30.0, dateobs=teh.stamp_to_dateobs(stamp), uniq=f"pmj-{stamp}")
    if jpg:
        with open(os.path.join(PMJ.myworks, f"{target}_sub", base + ".jpg"), "wb") as f:
            f.write(b"\xff\xd8\xff\xe0" + stamp.encode() + b"j" * 400)
    return base
_pmj_b = pmj_add("20260905-013205", jpg=False)
PMJ.run(stdin="n\ny\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
_pmj_led = PMJ.ledger()
_pmj_old = os.path.join(PMJ.root, "old-disk", "Seestar S50 Pro", "M 33 - Triangulum Galaxy", "M 33_sub Day 1")
for _e in _pmj_led["files"].values():
    _e["dest"] = _pmj_old                               # the row as it stood before the workbench moved
with open(os.path.join(PMJ.state, "ledger.json"), "w") as f:
    json.dump(_pmj_led, f)
pmj_add("20260905-013205", jpg=True)
_pmj_r = PMJ.run(stdin="n\ny\n", extra_env={"ASTRO_STDIN_PROMPTS": "1"})
_pmj_new = os.path.join(PMJ.sdest50p, "M 33 - Triangulum Galaxy", "M 33_sub Day 1")
_pmj_row = [e for e in PMJ.ledger()["files"].values() if e.get("sourceType") == "sub-jpg"]
_pmj_rf = probe(PMJ.env,
    "r = '/disk/P/Seestar S50 Pro'\n"
    "print(json.dumps([m.rider_folder('/x/Seestar S50 Pro/M 33/M 33_sub Day 1', r), m.rider_folder('C:\\\\Users\\\\b/Documents/Astro/Seestar S50 Pro\\\\M 33\\\\Day 2', r),\n"
    "                  m.rider_folder('/elsewhere/M 33/Day 3', r), m.rider_folder('/a/../../etc/passwd', r)]))\n")
check("PM1 a JPEG preview whose sibling FIT's row points at the old disk lands under the destination as it is set "
      "now, in the same folder under it, and the old disk's folder is not brought back; the ledger records where "
      "it really went (mixed separators in an old row are read; nothing climbs out of the destination)",
      lambda: os.path.isfile(os.path.join(_pmj_new, _pmj_b + ".jpg")) and not os.path.exists(os.path.join(PMJ.root, "old-disk"))
      and len(_pmj_row) == 1 and _pmj_row[0]["dest"] == _pmj_new
      and _pmj_rf[0] == os.path.join("/disk/P/Seestar S50 Pro", "M 33", "M 33_sub Day 1")
      and _pmj_rf[1] == os.path.join("/disk/P/Seestar S50 Pro", "M 33", "Day 2")
      and _pmj_rf[2] == os.path.join("/disk/P/Seestar S50 Pro", "M 33", "Day 3")
      and _pmj_rf[3].startswith("/disk/P/Seestar S50 Pro") and ".." not in _pmj_rf[3],
      _pmj_r.stdout[-600:] + _pmj_r.stderr[-300:] + json.dumps([_pmj_row, _pmj_rf]))
# a settings file that is there and does not read
PMC = teh.Env("PMC", asiair=False, seestar=True)
PMC.env.update(D7_MAC)
os.makedirs(os.path.join(PMC.archive, "S30P"))
PMC.add_seestar_sub("M 27", "20260910-224402")
_pmc_cfg = os.path.join(PMC.root, "config.json")
PMC.env["ASIAIR_CONFIG"] = _pmc_cfg
with open(_pmc_cfg, "w", encoding="utf-8") as f:
    f.write('{"SEESTAR_DEST_S30": "P:\\Astro\\Import\\Seestar S30 Pro"}')       # one backslash each: not JSON
_PMC_STRICT = {"ASTRO_CONFIG_STRICT": "1"}
_pmc_imp = PMC.run("--no-ship", extra_env=_PMC_STRICT)
_pmc_rows_refused = len((PMC.ledger() if os.path.exists(os.path.join(PMC.state, "ledger.json")) else {"files": {}})["files"])
_pmc_sp = probe({**PMC.env, **_PMC_STRICT}, "print(json.dumps({'p': m.setup_problems(), 'broken': m.CONFIG_BROKEN}))\n")
_pmc_mac = probe(PMC.env, "print(json.dumps({'p': m.setup_problems(), 'refusal': m.config_refusal(), 'broken': bool(m.CONFIG_BROKEN), 'warn': m.CONFIG_WARNINGS}))\n")
with open(_pmc_cfg, "w", encoding="utf-8") as f:
    f.write('["not", "settings"]')
_pmc_list = probe({**PMC.env, **_PMC_STRICT}, "print(json.dumps(m.setup_problems()))\n")
os.remove(_pmc_cfg)
_pmc_none = probe({**PMC.env, **_PMC_STRICT}, "print(json.dumps([m.setup_problems(), m.CONFIG_BROKEN]))\n")
with open(_pmc_cfg, "w", encoding="utf-8") as f:
    json.dump({"//note": "fine"}, f)
_pmc_ok = PMC.run("--no-ship", extra_env=_PMC_STRICT)
with open(_pmc_cfg, "w", encoding="utf-8") as f:
    f.write("{broken")
_pmc_ship = PMC.run("--ship", extra_env=_PMC_STRICT)
_pmc_unshipped = [e for e in PMC.ledger()["files"].values() if not e.get("archiveLocation")]
check("PM1 a config.json that is THERE and does not read (one backslash in a hand-typed Windows path) no longer "
      "becomes 'no settings' in silence: on the PC (strict) nothing is imported ('Nothing imported… could not be "
      "read… two backslashes'), nothing is filed, and the set-up problems say so for the panel; a JSON list is "
      "refused the same way; no file at all is fine; a good file imports. On the Mac (not strict) it is a warning "
      "only, as its defaults are its real folders",
      lambda: _pmc_imp.returncode == 2 and "Nothing imported." in _pmc_imp.stderr and "could not be read" in _pmc_imp.stderr
      and "two backslashes" in _pmc_imp.stderr and _pmc_rows_refused == 0
      and len(_pmc_sp["p"]) == 1 and "not valid JSON" in _pmc_sp["broken"]
      and _pmc_mac["p"] == [] and _pmc_mac["refusal"] is None and _pmc_mac["broken"] is True
      and any("could not be read" in w for w in _pmc_mac["warn"])
      and len(_pmc_list) == 1 and "not a set of settings" in _pmc_list[0]
      and _pmc_none == [[], None]
      and _pmc_ok.returncode == 0 and len(PMC.ledger()["files"]) == 1
      and "Nothing shipped." in _pmc_ship.stdout + _pmc_ship.stderr and len(_pmc_unshipped) == 1,
      f"{_pmc_imp.returncode} {_pmc_imp.stderr[-400:]!r} {_pmc_sp} {_pmc_mac} {_pmc_list} {_pmc_none} {_pmc_ok.returncode} {(_pmc_ship.stdout + _pmc_ship.stderr)[-300:]!r}")
_pmc_pull_env = {**SFM.env, "ASIAIR_CONFIG": os.path.join(SFM.root, "config.json"), **_PMC_STRICT, **_SFM_NIGHT}
with open(_pmc_pull_env["ASIAIR_CONFIG"], "w", encoding="utf-8") as f:
    f.write("{broken")
_pmc_keep, SFM.env = SFM.env, _pmc_pull_env
_pmc_pull = SFM.run("--starfront-pull", "M 31", "--dry-run")
SFM.env = _pmc_keep
os.remove(_pmc_pull_env["ASIAIR_CONFIG"])
check("PM1 a Starfront pull is refused the same way while the settings file cannot be read (it would land on the "
      "system drive)",
      lambda: _pmc_pull.returncode == 1 and "Pull refused: the settings file" in _pmc_pull.stderr
      and "could not be read" in _pmc_pull.stderr, _pmc_pull.stderr[-400:])

print("\n── Chain PM2: the guards that keep astro data where it belongs (1.12.0) ──")
PM2 = teh.Env("PM2", asiair=False, seestar=True)
PM2.add_seestar_sub("M 27", "20260910-224402")
_pm2_dest = os.path.dirname(PM2.sdest50p)                 # <root>/dest: every destination is under it
_PM2_SYS = {"ASTRO_TEST_SYSTEM_ROOT": _pm2_dest}          # ...and here it stands in for the system drive
def pm2_n():
    f = os.path.join(PM2.state, "ledger.json")
    return len(json.load(open(f))["files"]) if os.path.exists(f) else 0
_pm2_a = probe({**PM2.env, **_PM2_SYS}, "print(json.dumps({'p': m.setup_problems(), 'w': m.setup_warnings(), 'n': len(m.system_drive_roots()), 'rule': m.ASTRO_OFF_SYSTEM_DRIVE}))\n")
_pm2_b = PM2.run("--no-ship", "--dry-run", extra_env={**_PM2_SYS, "ASTRO_OFF_SYSTEM_DRIVE": "1"})
_pm2_c = PM2.run("--no-ship", extra_env={**_PM2_SYS, "ASTRO_OFF_SYSTEM_DRIVE": "1"})
_pm2_c_n = pm2_n()
_pm2_d = probe({**PM2.env, **_PM2_SYS, "ASTRO_OFF_SYSTEM_DRIVE": "0"}, "print(json.dumps({'p': m.setup_problems(), 'w': m.setup_warnings()}))\n")
_pm2_e = probe({**PM2.env, "ASTRO_TEST_SYSTEM_ROOT": os.path.join(PM2.root, "sys"), "ASTRO_OFF_SYSTEM_DRIVE": "1",
                "ASTRO_PROCESSING_DIR": os.path.join(PM2.root, "sys", "Processing")},
               "print(json.dumps({'p': m.setup_problems(), 'roots': [k for k, _w, _f in m.system_drive_roots()]}))\n")
_pm2_f = probe(PM2.env, "print(json.dumps({'p': m.setup_problems(), 'w': m.setup_warnings(), 'mac': m.on_system_drive(m.DEST_DIR)}))\n")
check("PM2 the system-drive rule. Not chosen yet (a PC before its move): destinations on the system drive are a "
      "note, and imports run. ASTRO_OFF_SYSTEM_DRIVE true: an import is REFUSED before anything is copied, naming "
      "the folders, as a dry run and for real; false: allowed, without a word. The processing folder counts too. "
      "With no destination there, nothing is said",
      lambda: _pm2_a["p"] == [] and len(_pm2_a["w"]) == 1 and "on the system drive" in _pm2_a["w"][0] and _pm2_a["n"] == 7 and _pm2_a["rule"] is None
      and _pm2_b.returncode == 2 and "Nothing imported. Astro data is set to stay off the system drive" in _pm2_b.stderr
      and _pm2_c.returncode == 2 and "the Seestar S30 Pro's frames" in _pm2_c.stderr and _pm2_c_n == 0
      and _pm2_d == {"p": [], "w": []}
      and len(_pm2_e["p"]) == 1 and "the processing folder" in _pm2_e["p"][0] and _pm2_e["roots"] == ["ASTRO_PROCESSING_DIR"]
      and _pm2_f == {"p": [], "w": [], "mac": False},
      json.dumps([_pm2_a, _pm2_b.returncode, _pm2_b.stderr[-300:], _pm2_c.stderr[-300:], _pm2_c_n, _pm2_d, _pm2_e, _pm2_f]))
_pm2_pull_keep, SFM.env = SFM.env, {**SFM.env, "ASTRO_TEST_SYSTEM_ROOT": SFM.root, "ASTRO_OFF_SYSTEM_DRIVE": "1", **_SFM_NIGHT}
_pm2_pull = SFM.run("--starfront-pull", "M 31", "--dry-run")
SFM.env = _pm2_pull_keep
check("PM2 a Starfront pull is refused by the same rule while its landing folder is on the system drive",
      lambda: _pm2_pull.returncode == 1 and "Pull refused: astro data is set to stay off the system drive" in _pm2_pull.stderr
      and "Nothing is imported or pulled until config.json points them elsewhere" in _pm2_pull.stderr, _pm2_pull.stderr[:400])
# the marker in the import root
_pm2_m = probe(PM2.env,
    f"root = {_pm2_dest!r}\n"
    "a = m.write_import_marker(root); b = m.write_import_marker(root)\n"
    "text = open(m.import_marker_path(root), encoding='utf-8').read()\n"
    "print(json.dumps({'a': a, 'b': b, 'read': m.read_import_marker(root), 'text': text, 'state': m.STATE_DIR}))\n")
_PM2_ROOT = {"ASTRO_IMPORT_ROOT": _pm2_dest, "ASTRO_IMPORT_ROOT_ID": _pm2_m["a"]}
_pm2_ok = probe({**PM2.env, **_PM2_ROOT}, "print(json.dumps(m.setup_problems()))\n")
_pm2_wrong = probe({**PM2.env, **_PM2_ROOT, "ASTRO_IMPORT_ROOT_ID": "deadbeefdeadbeef"}, "print(json.dumps(m.setup_problems()))\n")
_pm2_marker = os.path.join(_pm2_dest, "BrettjoAstro import folder - do not delete.txt")
os.rename(_pm2_marker, _pm2_marker + ".aside")
_pm2_lost = PM2.run("--no-ship", extra_env=_PM2_ROOT)
_pm2_lost_n = pm2_n()
os.rename(_pm2_marker + ".aside", _pm2_marker)
_pm2_gone = probe({**PM2.env, "ASTRO_IMPORT_ROOT": os.path.join(PM2.root, "unplugged", "Import"), "ASTRO_IMPORT_ROOT_ID": _pm2_m["a"]},
                  "print(json.dumps(m.setup_problems()))\n")
check("PM2 the import folder carries a marker note with an id (and says where the ledger lives); it is made once and "
      "kept. Once the settings name that folder and id, an import is refused when the marker is gone, when it "
      "carries another id (another disk took the letter), or when the folder is not there (the drive unplugged): "
      "frames never land on the wrong disk",
      lambda: _pm2_m["a"] == _pm2_m["b"] == _pm2_m["read"] and len(_pm2_m["a"]) == 32
      and "THIS IS WHERE NEW FRAMES LAND" in _pm2_m["text"] and _pm2_m["state"] in _pm2_m["text"] and f"id: {_pm2_m['a']}" in _pm2_m["text"]
      and _pm2_ok == []
      and len(_pm2_wrong) == 1 and "not the one the importer was set up on" in _pm2_wrong[0]
      and _pm2_lost.returncode == 2 and "has lost its marker note" in _pm2_lost.stderr and _pm2_lost_n == 0
      and len(_pm2_gone) == 1 and "is not there (is the drive connected?)" in _pm2_gone[0],
      json.dumps([_pm2_m, _pm2_ok, _pm2_wrong, _pm2_lost.stderr[-300:], _pm2_gone]))
# room on the disk, asked before the first byte
_pm2_small = PM2.run("--no-ship", extra_env={"ASTRO_TEST_LOCAL_FREE": str(1024 ** 3)})
_pm2_small_n, _pm2_cam = pm2_n(), count_fits(os.path.join(PM2.myworks, "M 27_sub"))
_pm2_small_dry = PM2.run("--no-ship", "--dry-run", extra_env={"ASTRO_TEST_LOCAL_FREE": str(1024 ** 3)})
_pm2_room = PM2.run("--no-ship", extra_env={"ASTRO_TEST_LOCAL_FREE": str(6 * 1024 ** 3)})
_pm2_bytes = probe(PM2.env, "print(json.dumps([m.scan_new_bytes({'targets': [{'new': [{'size': 5}, {'size': 7}], 'new_stacks': [{'size': 100}], 'skipped': False},"
                            " {'new': [{'size': 1000}], 'skipped': True}], 'calibration': [{'size': 11}]}), m.scan_new_bytes({}), m.scan_new_bytes(None)]))\n")
check("PM2 an import asks first whether there is room where the frames land (what it would copy, and 5 GB to "
      "spare): with 1 GB free it is refused before the first byte ('Make room first… the camera is untouched'), "
      "nothing is imported and the frame is still on the camera; a dry run says the same as a warning and goes "
      "on; with 6 GB free it imports",
      lambda: _pm2_small.returncode == 2 and "Nothing imported. This computer has" in _pm2_small.stderr
      and "Make room first" in _pm2_small.stderr and _pm2_small_n == 0 and _pm2_cam == 1
      and _pm2_small_dry.returncode == 0 and "Make room first" in _pm2_small_dry.stdout + _pm2_small_dry.stderr
      and _pm2_room.returncode == 0 and pm2_n() == 1 and _pm2_bytes == [123, 0, 0],
      f"{_pm2_small.returncode} {_pm2_small.stderr[-300:]!r} {_pm2_small_n} {_pm2_cam} {_pm2_small_dry.returncode} {_pm2_room.returncode} {_pm2_bytes}")
# the settings changed under a running importer
_pm2_cfgp = os.path.join(PM2.root, "config.json")
with open(_pm2_cfgp, "w", encoding="utf-8") as f:
    json.dump({"//note": "before"}, f)
_pm2_chg = probe({**PM2.env, "ASIAIR_CONFIG": _pm2_cfgp},
    "a = [m.config_changed(), m.setup_problems()]\n"
    "open(m._CONFIG_PATH, 'w', encoding='utf-8').write(json.dumps({'//note': 'after', 'SEESTAR_DEST_S30': m.SEESTAR_DEST_S30}))\n"
    "b = [m.config_changed(), m.setup_problems()]\n"
    "open(m._CONFIG_PATH, 'w', encoding='utf-8').write(json.dumps({'//note': 'before'}))\n"
    "print(json.dumps({'a': a, 'b': b, 'back': m.config_changed()}))\n")
os.remove(_pm2_cfgp)
check("PM2 a panel or watcher that was started before config.json was changed still has the old folders in mind: "
      "it says so and imports nothing until it is restarted (a fresh process never sees this; the same bytes "
      "put back are not a change)",
      lambda: _pm2_chg["a"] == [False, []] and _pm2_chg["b"][0] is True
      and "has changed since the importer started" in _pm2_chg["b"][1][0] and _pm2_chg["back"] is False,
      json.dumps(_pm2_chg))

print("\n── Chain PM3: moving the workbench to another disk (1.12.0) ──")
PM3 = teh.Env("PM3", asiair=True, seestar=True)
for _seq in ("0001", "0002"):
    PM3.add_light("Plan", "M 81", _seq, dt=f"20260721-01{_seq[-2:]}00")
PM3.add_cal("Bias", "1.0ms", "20260719-090000")
PM3.add_cal("Dark", "300.0s", "20260719-091000")
PM3.add_cal("Flat", "20.0ms", "20260720-090000", filt="LUltimate")
PM3.add_seestar_sub("M 27", "20260910-224402")
_pm3_imp = PM3.run("--no-ship", stdin="n\nn\nn\n")
_pm3_old = os.path.join(PM3.root, "dest")
_pm3_sf_old = os.path.join(_pm3_old, "Seestar S50 Pro (Starfront)")
_pm3_m27 = os.path.join(PM3.sdest30, "M 27 - Dumbbell Nebula")
def _pm3_put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
_pm3_put(os.path.join(_pm3_m27, "masterLight M 27.xisf"), "a master the ledger has never heard of")
_pm3_put(os.path.join(_pm3_sf_old, "darklibrary", "dark_10s.fit"), "a dark from the telescope")
os.makedirs(os.path.join(_pm3_m27, "an empty folder"))
_PM3_KEYS = {"ASIAIR_DEST": PM3.dest, "ASIAIR_CAL_LIBRARY": PM3.lib, "SEESTAR_DEST_S30": PM3.sdest30,
             "SEESTAR_DEST_S30_ORIG": PM3.sdest30o, "SEESTAR_DEST_S50": PM3.sdest50, "SEESTAR_DEST_S50PRO": PM3.sdest50p,
             "SEESTAR_DEST_S50PRO_STARFRONT": _pm3_sf_old, "ASIAIR_MIRROR": PM3.mirror, "ASIAIR_RECEIPTS": PM3.receipts,
             "ASIAIR_EQUIPMENT": os.path.join(PM3.root, "equipment.json")}
_pm3_cfg = os.path.join(PM3.root, "config.json")
with open(_pm3_cfg, "w", encoding="utf-8") as f:
    json.dump({"//note": "Brett's own note", "SEESTAR_IMPORT_SUB_JPEGS": False, "ASTRO_DRIVE_EXCLUDE": "D:", **_PM3_KEYS}, f)
_pm3_env_keep, PM3.env = PM3.env, {**{k: v for k, v in PM3.env.items() if k not in _PM3_KEYS}, "ASIAIR_CONFIG": _pm3_cfg}
_pm3_new = os.path.join(PM3.root, "P", "Astro", "Import")
_pm3_hold = os.path.join(PM3.root, "_hold")
def _pm3_tree(top):
    out = {}
    for dp, _dn, fns in os.walk(top):
        for fn in fns:
            full = os.path.join(dp, fn)
            with open(full, "rb") as f:
                out[os.path.relpath(full, top)] = (f.read(), os.stat(full).st_mtime_ns)
    return out
_pm3_before = _pm3_tree(_pm3_old)
_pm3_led0 = PM3.ledger()
_pm3_cfg0 = open(_pm3_cfg, encoding="utf-8").read()

_pm3_pure = probe(PM3.env,
    "pairs = [('C:\\\\Users\\\\brett\\\\Documents\\\\Astro\\\\Seestar S50 Pro', 'P:\\\\Astro\\\\Import\\\\Seestar S50 Pro'),"
    "         ('C:\\\\Users\\\\brett\\\\Documents\\\\Astro\\\\Seestar S50 Pro (Starfront)', 'P:\\\\Astro\\\\Import\\\\Seestar S50 Pro (Starfront)')]\n"
    "print(json.dumps([m.mv_rewrite('C:\\\\Users\\\\brett/Documents/Astro/Seestar S50 Pro\\\\M 1\\\\M 1_sub Day 2', pairs, winlike=True),"
    " m.mv_rewrite('c:/users/BRETT/documents/astro/seestar s50 pro (starfront)/M 31', pairs, winlike=True),"
    " m.mv_rewrite('C:\\\\Users\\\\brett\\\\Documents\\\\Astro\\\\Seestar S50 Pro', pairs, winlike=True),"
    " m.mv_rewrite('C:\\\\Users\\\\brett\\\\Documents\\\\Astro\\\\Seestar S50 Professional\\\\x', pairs, winlike=True),"
    " m.mv_rewrite('E:\\\\Astro Image Data\\\\S50P', pairs, winlike=True),"
    " m.mv_rewrite('/a/b/c/d', [('/a/b', '/x')], winlike=False), m.mv_rewrite('/a/bb/c', [('/a/b', '/x')], winlike=False)]))\n")
check("PM3 a ledger folder is respelled from its old root to its new one the way Windows writes it: mixed "
      "separators and another case are read, the longer of two roots that start alike wins, a folder that only "
      "starts with a root's name is not under it, and a path under no old root is left alone",
      lambda: _pm3_pure == ["P:\\Astro\\Import\\Seestar S50 Pro\\M 1\\M 1_sub Day 2",
                            "P:\\Astro\\Import\\Seestar S50 Pro (Starfront)\\M 31",
                            "P:\\Astro\\Import\\Seestar S50 Pro", None, None, "/x/c/d", None], json.dumps(_pm3_pure))

_pm3_r1 = PM3.run("--move-workbench", _pm3_new, extra_env={"ASIAIR_DEST": PM3.dest})
_pm3_r2 = PM3.run("--move-workbench", os.path.join(PM3.sdest30, "inside"))
_pm3_r3 = PM3.run("--move-workbench", "P/Astro/Import")
_pm3_r4 = PM3.run("--move-workbench", _pm3_new, extra_env={"ASTRO_TEST_SYSTEM_ROOT": os.path.join(PM3.root, "P")})
_pm3_r5 = PM3.run("--move-workbench-hold", "--holding", _pm3_hold)
check("PM3 the move refuses, changing nothing: a folder setting held in the environment (config.json would not "
      "win), a new folder inside one being moved, a path that is not whole, a new folder on the system drive; and "
      "the holding step refuses before any move",
      lambda: all(r.returncode == 1 for r in (_pm3_r1, _pm3_r2, _pm3_r3, _pm3_r4, _pm3_r5))
      and "set in the environment" in _pm3_r1.stderr and "ASIAIR_DEST" in _pm3_r1.stderr
      and "is inside a folder that is being moved" in _pm3_r2.stderr and "is not a full path" in _pm3_r3.stderr
      and "is on the system drive" in _pm3_r4.stderr and "no finished move" in _pm3_r5.stderr
      and not os.path.exists(os.path.join(PM3.root, "P")) and not os.path.exists(os.path.join(PM3.state, "workbench-move.json")),
      f"{[r.returncode for r in (_pm3_r1, _pm3_r2, _pm3_r3, _pm3_r4, _pm3_r5)]} {_pm3_r1.stderr[-200:]!r} {_pm3_r4.stderr[-200:]!r}")

_pm3_dry = PM3.run("--move-workbench", _pm3_new)
check("PM3 a dry run (the default) says the whole plan: every setting with its old and new folder, the files and "
      "their size, how many are in the ledger and how many are not, the hard links, the rows to respell; and it "
      "copies nothing, makes nothing and changes nothing",
      lambda: _pm3_dry.returncode == 0 and "[dry-run] Nothing was copied" in _pm3_dry.stdout
      and f"{PM3.dest} → {os.path.join(_pm3_new, 'ZWO ASI AIR')}" in _pm3_dry.stdout
      and "SEESTAR_DEST_S50PRO_STARFRONT" in _pm3_dry.stdout and "are hard links" in _pm3_dry.stdout
      and "3 ledger rows name a folder under the old places" in _pm3_dry.stdout
      and "9 in the ledger" in _pm3_dry.stdout
      and not os.path.exists(os.path.join(PM3.root, "P")) and not os.path.exists(os.path.join(PM3.state, "workbench-move.json"))
      and PM3.ledger() == _pm3_led0 and open(_pm3_cfg, encoding="utf-8").read() == _pm3_cfg0,
      _pm3_dry.stdout[-1800:] + _pm3_dry.stderr[-300:])

# the archive's night check running (1.12.3, the PC on 1 Dec 2026): the dry run still shows the plan; --apply waits
_pm3_hl = os.path.join(PM3.state, "hash.lock")
with open(_pm3_hl, "w", encoding="utf-8") as f:
    json.dump({"pid": os.getpid()}, f)
_pm3_busy_dry = PM3.run("--move-workbench", _pm3_new)
_pm3_busy_go = PM3.run("--move-workbench", _pm3_new, "--apply")
os.remove(_pm3_hl)
check("PM3 while the archive's night check is running, the dry run still shows the whole plan and says --apply "
      "must wait for it; --apply is refused and nothing is made",
      lambda: _pm3_busy_dry.returncode == 0 and "[dry-run] Nothing was copied" in _pm3_busy_dry.stdout
      and "For --apply, wait: The archive's night check is running (hash)" in _pm3_busy_dry.stdout
      and "SEESTAR_DEST_S50PRO_STARFRONT" in _pm3_busy_dry.stdout
      and _pm3_busy_go.returncode == 1 and "Not moved: The archive's night check is running (hash)" in _pm3_busy_go.stderr
      and not os.path.exists(os.path.join(PM3.root, "P")),
      _pm3_busy_dry.stdout[-600:] + _pm3_busy_dry.stderr[-300:] + _pm3_busy_go.stderr[-300:])
# one ledgered frame has rotted on the old disk: same size, other bytes
_pm3_light = os.path.join(PM3.sdest30, "M 27 - Dumbbell Nebula", "M 27_sub Day 1", "20260910-224402.fit")
with open(_pm3_light, "rb") as f:
    _pm3_light_bytes = f.read()
_pm3_light_st = os.stat(_pm3_light)
with open(_pm3_light, "r+b") as f:
    f.seek(100)
    f.write(b"ROT!")
os.utime(_pm3_light, ns=(_pm3_light_st.st_atime_ns, _pm3_light_st.st_mtime_ns))
_pm3_bad = PM3.run("--move-workbench", _pm3_new, "--apply")
_pm3_bad_state = json.load(open(os.path.join(PM3.state, "workbench-move.json")))
_pm3_bad_new_has = os.path.exists(os.path.join(_pm3_new, "Seestar S30 Pro", "M 27 - Dumbbell Nebula", "M 27_sub Day 1", "20260910-224402.fit"))
_pm3_bad_tmp = [fn for dp, _dn, fns in os.walk(_pm3_new) for fn in fns if fn.endswith((".moving", ".partial"))]
check("PM3 a frame that no longer matches its fingerprint in the ledger is NOT taken across as if it were good: "
      "the move says which file and why, its copy is not left at the new place, and NOTHING is switched (the "
      "ledger and config.json are as they were, so imports still land in the old folders); everything else is "
      "copied and proven, and remembered",
      lambda: _pm3_bad.returncode == 1 and "no longer matches the fingerprint in the ledger" in _pm3_bad.stdout
      and "Nothing was switched" in _pm3_bad.stderr and not _pm3_bad_new_has and _pm3_bad_tmp == []
      and PM3.ledger() == _pm3_led0 and open(_pm3_cfg, encoding="utf-8").read() == _pm3_cfg0
      and _pm3_bad_state["stage"] == "copying" and "← NOT ALL" in _pm3_bad.stdout
      and os.path.isfile(os.path.join(PM3.state, "workbench-move-problems.txt")),
      _pm3_bad.stdout[-900:] + _pm3_bad.stderr[-400:])
with open(_pm3_light, "wb") as f:
    f.write(_pm3_light_bytes)
os.utime(_pm3_light, ns=(_pm3_light_st.st_atime_ns, _pm3_light_st.st_mtime_ns))
_pm3_other = PM3.run("--move-workbench", os.path.join(PM3.root, "Q", "Import"), "--apply")
_pm3_go = PM3.run("--move-workbench", _pm3_new, "--apply", "--exclude-drives", "d:")
_pm3_after_old = _pm3_tree(_pm3_old)
_pm3_names = {"ZWO ASI AIR": PM3.dest, "ASIAir Calibration Library": PM3.lib, "Seestar S30 Pro": PM3.sdest30,
              "Starfront Inbox": _pm3_sf_old}
def _pm3_same(name, old):
    a, b = _pm3_tree(old), _pm3_tree(os.path.join(_pm3_new, name))
    return a and {k: v for k, v in b.items()} == a
_pm3_led1 = PM3.ledger()
_pm3_cfg1 = json.load(open(_pm3_cfg, encoding="utf-8"))
_pm3_marker = probe(PM3.env, f"print(json.dumps([m.read_import_marker({_pm3_new!r}), m.DEST_DIR, m.setup_problems(), m.MIRROR_DIR]))\n")
def _pm3_ino(*parts):
    return os.stat(os.path.join(_pm3_new, *parts)).st_ino
_pm3_day = ("ZWO ASI AIR", "M 81 - Bode's Galaxy", "lights", "M 81 - Bode's Galaxy Day 1")
_pm3_dark = "Dark_300.0s_Bin1_585MC_gain200_20260719-091000_120.0deg_-10.0C_0001.fit"
check("PM3 a second folder is refused while a move is unfinished; the same command again carries on ('copied and "
      "proven before') and finishes. Every file is at the new place with the same bytes and the same modified "
      "time: frames, the master the ledger never knew, the dark library, .imported_files, an empty folder. A "
      "calibration frame and its Library copy are ONE file under two names again, not two copies. The originals "
      "are untouched",
      lambda: _pm3_other.returncode == 1 and "is not finished" in _pm3_other.stderr
      and _pm3_go.returncode == 0 and "Carrying on:" in _pm3_go.stdout and "✓ Moved." in _pm3_go.stdout
      and all(_pm3_same(n, o) for n, o in _pm3_names.items())
      and os.path.isdir(os.path.join(_pm3_new, "Seestar S30 Pro", "M 27 - Dumbbell Nebula", "an empty folder"))
      and os.path.isfile(os.path.join(_pm3_new, "equipment.json"))
      and _pm3_ino(*_pm3_day, "calibration", "darks", _pm3_dark) == _pm3_ino("ASIAir Calibration Library", "darks", _pm3_dark)
      and _pm3_after_old == _pm3_before,
      _pm3_go.stdout[-1500:] + _pm3_go.stderr[-400:])
check("PM3 the ledger says where the files are now: every row's folder is under the new place with the old "
      "spelling kept beside it (destBefore), no row is added or removed, and the fingerprints are untouched",
      lambda: set(_pm3_led1["files"]) == set(_pm3_led0["files"])
      and all(e["dest"].startswith(_pm3_new + os.sep) and e["destBefore"] == _pm3_led0["files"][k]["dest"]
              and e["sha256"] == _pm3_led0["files"][k]["sha256"] for k, e in _pm3_led1["files"].items())
      and _pm3_led1["calibration"] == _pm3_led0["calibration"],
      json.dumps({k: [e.get("dest"), e.get("destBefore")] for k, e in _pm3_led1["files"].items()})[:900])
check("PM3 config.json names EVERY folder in full (the Starfront one too), the processing folder, the import "
      "folder with its marker's id, the keep-off-the-system-drive rule only where there is a system drive to "
      "leave, the new disk's own drives added to the never-a-camera list; Brett's note and his other settings are "
      "kept, and the file as it was is kept beside it. A fresh importer uses the new folders and has no complaint",
      lambda: all(_pm3_cfg1[k] == os.path.join(_pm3_new, n) for k, n, _f in
                  [("ASIAIR_DEST", "ZWO ASI AIR", 0), ("ASIAIR_CAL_LIBRARY", "ASIAir Calibration Library", 0),
                   ("SEESTAR_DEST_S30", "Seestar S30 Pro", 0), ("SEESTAR_DEST_S30_ORIG", "Seestar S30", 0),
                   ("SEESTAR_DEST_S50", "Seestar S50", 0), ("SEESTAR_DEST_S50PRO", "Seestar S50 Pro", 0),
                   ("SEESTAR_DEST_S50PRO_STARFRONT", "Starfront Inbox", 0),
                   ("ASIAIR_MIRROR", "Import Status", 0), ("ASIAIR_RECEIPTS", "astrolog-receipts", 0),
                   ("ASIAIR_EQUIPMENT", "equipment.json", 1)])
      and _pm3_cfg1["ASTRO_PROCESSING_DIR"] == os.path.join(PM3.root, "P", "Astro", "Processing")
      and os.path.isdir(_pm3_cfg1["ASTRO_PROCESSING_DIR"])
      and _pm3_cfg1["ASTRO_IMPORT_ROOT"] == _pm3_new and _pm3_cfg1["ASTRO_IMPORT_ROOT_ID"] == _pm3_marker[0]
      and len(_pm3_marker[0]) == 32 and "ASTRO_OFF_SYSTEM_DRIVE" not in _pm3_cfg1
      and _pm3_cfg1["ASTRO_DRIVE_EXCLUDE"] == "D:" and _pm3_cfg1["//note"] == "Brett's own note"
      and _pm3_cfg1["SEESTAR_IMPORT_SUB_JPEGS"] is False
      and any(fn.startswith("config.json.before-the-move ") for fn in os.listdir(PM3.root))
      and any(fn.startswith("ledger before the move ") for fn in os.listdir(_pm3_new))
      and _pm3_marker[1] == os.path.join(_pm3_new, "ZWO ASI AIR") and _pm3_marker[2] == []
      and _pm3_marker[3] == os.path.join(_pm3_new, "Import Status"),
      json.dumps([_pm3_cfg1, _pm3_marker])[:1500])
_pm3_mirror_new = json.load(open(os.path.join(_pm3_new, "Import Status", "ledger.json")))
_pm3_mirror_old = json.load(open(os.path.join(PM3.mirror, "ledger.json")))
check("PM3 the move ends in a fresh process that reads the NEW settings: the mirror at the new place carries the "
      "respelled ledger, and nothing was published into the old mirror folder after the move",
      lambda: all(e["dest"].startswith(_pm3_new + os.sep) for e in _pm3_mirror_new["files"].values())
      and all(not e["dest"].startswith(_pm3_new + os.sep) for e in _pm3_mirror_old["files"].values())
      and os.path.isfile(os.path.join(PM3.state, "projects.json")),
      _pm3_go.stdout[-600:])
PM3.add_seestar_sub("M 27", "20260911-224402")
_pm3_imp2 = PM3.run("--no-ship", stdin="n\nn\nn\n")
_pm3_again = PM3.run("--move-workbench", _pm3_new, "--apply")
check("PM3 after the move a new frame lands on the new disk, in the same project's folder, and nothing new "
      "appears in the old folders; asking for the same move again says it is done and copies nothing",
      lambda: _pm3_imp2.returncode == 0
      and os.path.isfile(os.path.join(_pm3_new, "Seestar S30 Pro", "M 27 - Dumbbell Nebula", "M 27_sub Day 2", "20260911-224402.fit"))
      and _pm3_tree(_pm3_old) == _pm3_before
      and _pm3_again.returncode == 0 and "was already moved" in _pm3_again.stdout,
      _pm3_imp2.stdout[-500:] + _pm3_imp2.stderr[-300:] + _pm3_again.stdout[-300:])

# the holding step
_pm3_hd = PM3.run("--move-workbench-hold", "--holding", _pm3_hold)
_pm3_hd_ok = _pm3_tree(_pm3_old) == _pm3_before and not os.path.exists(_pm3_hold)
_pm3_master_new = os.path.join(_pm3_new, "Seestar S30 Pro", "M 27 - Dumbbell Nebula", "masterLight M 27.xisf")
_pm3_master_st = os.stat(_pm3_master_new)
with open(_pm3_master_new, "r+b") as f:
    f.write(b"X")
os.utime(_pm3_master_new, ns=(_pm3_master_st.st_atime_ns, _pm3_master_st.st_mtime_ns))
_pm3_h1 = PM3.run("--move-workbench-hold", "--holding", _pm3_hold, "--apply")
_pm3_held = _pm3_tree(_pm3_hold)
_pm3_left = _pm3_tree(_pm3_old)
import csv as _pm3_csv
with open(os.path.join(_pm3_hold, "manifest.csv"), encoding="utf-8-sig", newline="") as f:
    _pm3_manifest = list(_pm3_csv.reader(f))
_pm3_master_rel = os.path.join("Seestar S30 Pro", "M 27 - Dumbbell Nebula", "masterLight M 27.xisf")
_pm3_dark_rel = os.path.join("Seestar S50 Pro (Starfront)", "darklibrary", "dark_10s.fit")
check("PM3 the holding step is its own command and a dry run by default (nothing moves). With --apply it reads "
      "every new copy a SECOND time, and only an original whose new copy still matches is moved into the holding "
      "folder, with a manifest row saying where its proven copy is. A new copy that no longer matches keeps its "
      "original exactly where it was. A file the importer has gone on writing at the new place (.imported_files, "
      "its mirror) sends its older version to holding with a note in place of the second read. The dark library's "
      "originals stay. No file is deleted: every original is "
      "either in holding or still in its old folder, byte for byte",
      lambda: _pm3_hd.returncode == 0 and "[dry-run] Nothing was moved" in _pm3_hd.stdout and _pm3_hd_ok
      and _pm3_h1.returncode == 1 and "no longer matches its fingerprint" in _pm3_h1.stdout
      and set(_pm3_left) == {_pm3_master_rel, _pm3_dark_rel}
      and all(_pm3_left[k] == _pm3_before[k] for k in _pm3_left)
      and {k: v for k, v in _pm3_held.items() if k in _pm3_before} == {k: v for k, v in _pm3_before.items() if k not in _pm3_left}
      and len(_pm3_manifest) - 1 == len(_pm3_held) - 2
      and all(os.path.isfile(row[3]) for row in _pm3_manifest[1:])
      and [bool(row[4]) for row in _pm3_manifest[1:] if row[0].endswith("20260910-224402.fit")] == [True]
      and ["in use" in row[5] and not row[4] for row in _pm3_manifest[1:] if row[0].endswith(".imported_files") and "M 27" in row[0]] == [True]
      and os.path.isfile(os.path.join(_pm3_hold, "READ ME - what this folder is.txt"))
      and not os.path.exists(os.path.join(PM3.sdest30, "M 27 - Dumbbell Nebula", "M 27_sub Day 1"))
      and os.path.isfile(os.path.join(PM3.state, "workbench-move.json")),
      _pm3_h1.stdout[-900:] + _pm3_h1.stderr[-300:] + f" left={sorted(_pm3_left)} held={len(_pm3_held)} manifest={len(_pm3_manifest)}")
with open(_pm3_master_new, "r+b") as f:
    f.write(b"a")
os.utime(_pm3_master_new, ns=(_pm3_master_st.st_atime_ns, _pm3_master_st.st_mtime_ns))
_pm3_h2 = PM3.run("--move-workbench-hold", "--holding", _pm3_hold, "--apply")
_pm3_new_now = _pm3_tree(os.path.join(_pm3_new, "Seestar S30 Pro"))
check("PM3 run again once the copy is right, the last original follows; the move's record is kept under a dated "
      "name (never deleted) so the importer is free again, the new disk's files are untouched by the holding step, "
      "and the importer still has no complaint",
      lambda: _pm3_h2.returncode == 0 and set(_pm3_tree(_pm3_old)) == {_pm3_dark_rel}
      and not os.path.exists(os.path.join(PM3.state, "workbench-move.json"))
      and any(fn.startswith("workbench-move 2") and fn.endswith(".json") for fn in os.listdir(PM3.state))
      and any(fn.startswith("workbench-move-done 2") for fn in os.listdir(PM3.state))
      and len(_pm3_new_now) == 4
      and probe(PM3.env, "print(json.dumps(m.setup_problems()))\n") == [],
      _pm3_h2.stdout[-700:] + _pm3_h2.stderr[-300:] + f" old={sorted(_pm3_tree(_pm3_old))} new={sorted(_pm3_new_now)}")
_pm3_rw = probe(PM3.env,
    "class S: pass\n"
    "st = S(); st._dirty = False\n"
    "st.ledger = {'files': {"
    " 'a': {'dest': '/old/S50/M 1/Day 1', 'filename': 'a.fit', 'earlier': [{'dest': '/old/S50/M 1/Day 1'}],"
    "       'setAside': '/old/S50/_Quarantine/x/a.fit', 'sourceMismatches': [{'setAside': '/old/S50/_Quarantine/x/a.fit'}]},"
    " 'b': {'dest': '/old/S50/M 2/Day 1', 'filename': 'b.fit'},"
    " 'c': {'dest': '/elsewhere/M 3', 'filename': 'c.fit'},"
    " 'd': {'dest': '/old/S50/M 4/Day 9', 'filename': 'long-gone.fit', 'archiveVerifiedAt': '2026-10-01'}}}\n"
    "n = m.mv_rewrite_ledger(st, [('/old/S50', '/new/S50')], leave_keys=['b'])\n"
    "n2 = m.mv_rewrite_ledger(st, [('/old/S50', '/new/S50')], leave_keys=['b'])\n"
    "print(json.dumps([n, n2, st._dirty, st.ledger['files']]))\n")
check("PM3 the ledger rewrite: a row whose copy FAILED is left exactly as it is (--leave-problems); a row whose "
      "file is long gone and filed in the archive is respelled all the same; the earlier copies' folders and the "
      "set-aside paths go with the row, each keeping its old spelling; a row elsewhere is untouched; doing it "
      "twice changes nothing more",
      lambda: _pm3_rw[:3] == [2, 0, True]
      and _pm3_rw[3]["a"] == {"dest": "/new/S50/M 1/Day 1", "destBefore": "/old/S50/M 1/Day 1", "filename": "a.fit",
                              "earlier": [{"dest": "/new/S50/M 1/Day 1", "destBefore": "/old/S50/M 1/Day 1"}],
                              "setAside": "/new/S50/_Quarantine/x/a.fit", "setAsideBefore": "/old/S50/_Quarantine/x/a.fit",
                              "sourceMismatches": [{"setAside": "/new/S50/_Quarantine/x/a.fit",
                                                    "setAsideBefore": "/old/S50/_Quarantine/x/a.fit"}]}
      and _pm3_rw[3]["b"] == {"dest": "/old/S50/M 2/Day 1", "filename": "b.fit"}
      and _pm3_rw[3]["c"] == {"dest": "/elsewhere/M 3", "filename": "c.fit"}
      and _pm3_rw[3]["d"]["dest"] == "/new/S50/M 4/Day 9", json.dumps(_pm3_rw))
_pm3_src = open(SCRIPT, encoding="utf-8").read()
_pm3_sec = _pm3_src[_pm3_src.index("# MOVING THE WORKBENCH TO ANOTHER DISK"):_pm3_src.index("def refill_library_plan(")]
check("PM3 read from the source: the move's code deletes one thing only, the unfinished copy it made itself a "
      "moment before (.moving); it never removes a tree, never unlinks, and removes a folder only with rmdir, "
      "which cannot remove a folder that still holds anything",
      lambda: _pm3_sec.count("os.remove(") == 1 and "os.remove(moving)" in _pm3_sec and "rmtree" not in _pm3_sec
      and "os.unlink" not in _pm3_sec and _pm3_sec.count("os.rmdir(") == 1 and "send2trash" not in _pm3_sec
      and "os.replace(" not in _pm3_sec, f"{_pm3_sec.count('os.remove(')} {_pm3_sec.count('os.rmdir(')}")
PM3.env = _pm3_env_keep

print("\n── Chain PM4: the library refilled from the archive, the drive list, Siril's working folder (1.12.0) ──")
PM4 = teh.Env("PM4")
os.makedirs(os.path.join(PM4.archive, "ZWO Askar Scopes"))
os.makedirs(os.path.join(PM4.archive, "_verify"))
PM4.add_light("Plan", "M 27", "0001", dt="20260720-220512")
PM4.add_cal("Bias", "1.0ms", "20260719-090000")
PM4.add_cal("Dark", "300.0s", "20260719-091000")
PM4.add_cal("Flat", "20.0ms", "20260720-090000", filt="LUltimate")
_pm4_imp = PM4.run(stdin="n\n")
_pm4_led0 = PM4.ledger()
_pm4_lib = {c["frameType"]: os.path.join(PM4.lib, c["libraryPath"]) for c in _pm4_led0["calibration"].values()}
_pm4_sha = {c["frameType"]: c["sha256"] for c in _pm4_led0["calibration"].values()}
_pm4_shipped = all((c.get("archive") or {}) for c in _pm4_led0["calibration"].values())
_PM4_KIND = {"Bias": "biases", "Dark": "darks", "Flat": "flats"}
_pm4_day = {c["frameType"]: os.path.join(PM4.dest, c["linkedInto"][0], "calibration", _PM4_KIND[c["frameType"]], c["filename"])
            for c in _pm4_led0["calibration"].values()}
os.remove(_pm4_day["Dark"])                              # the dark has no copy left on this computer: the archive's it is
def _pm4_arch():
    return {os.path.relpath(os.path.join(dp, fn), PM4.archive): open(os.path.join(dp, fn), "rb").read()
            for dp, _dn, fns in os.walk(PM4.archive) for fn in fns if "_verify" not in dp}
_pm4_arch0 = _pm4_arch()
os.remove(_pm4_lib["Bias"])                              # the test stands in for the hand tidy-up of 23 Nov
open(_pm4_lib["Dark"], "wb").close()                     # an empty placeholder
os.remove(_pm4_lib["Flat"])
with open(_pm4_lib["Flat"], "wb") as f:
    f.write(b"another file of the same name")
_pm4_dry = PM4.run("--refill-library")
_pm4_dry_ok = not os.path.exists(_pm4_lib["Bias"]) and os.path.getsize(_pm4_lib["Dark"]) == 0
_pm4_go = PM4.run("--refill-library", "--apply")
def _pm4_h(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()
check("PM4 --refill-library brings back the calibration frames the ledger places in the Library that are not "
      "there: a dry run by default; a frame this computer still holds in a Day folder is LINKED back (the same "
      "file under two names again, no more room taken), the rest are copied from the archive; each lands only if "
      "it matches the ledger's fingerprint; an "
      "empty placeholder is set beside it (.empty-placeholder), another file of the same name is never written "
      "over; the archive is only read and the ledger is not changed",
      lambda: _pm4_shipped and _pm4_dry.returncode == 0 and "2 are missing and can be brought back" in _pm4_dry.stdout
      and "1 from this computer's own copy in a Day folder" in _pm4_dry.stdout and "1 from the archive" in _pm4_dry.stdout
      and os.stat(_pm4_lib["Bias"]).st_ino == os.stat(_pm4_day["Bias"]).st_ino
      and "[dry-run] Nothing was copied" in _pm4_dry.stdout and _pm4_dry_ok
      and _pm4_go.returncode == 0 and "2 frame(s) brought back" in _pm4_go.stdout
      and _pm4_h(_pm4_lib["Bias"]) == _pm4_sha["Bias"] and _pm4_h(_pm4_lib["Dark"]) == _pm4_sha["Dark"]
      and os.path.getsize(_pm4_lib["Dark"] + ".empty-placeholder") == 0
      and open(_pm4_lib["Flat"], "rb").read() == b"another file of the same name" and "never written over" in _pm4_go.stdout
      and _pm4_arch() == _pm4_arch0 and PM4.ledger() == _pm4_led0,
      _pm4_imp.stdout[-300:] + _pm4_dry.stdout[-500:] + _pm4_go.stdout[-600:] + _pm4_go.stderr[-300:])
os.remove(_pm4_lib["Bias"])
os.remove(_pm4_day["Bias"])                              # and no copy of it left on this computer either
_pm4_loc = next(c for c in _pm4_led0["calibration"].values() if c["frameType"] == "Bias")["archive"]
_pm4_arch_bias = os.path.join(PM4.archive, *list(_pm4_loc.values())[0]["location"].split("\\"))
with open(_pm4_arch_bias, "rb") as f:
    _pm4_good = f.read()
with open(_pm4_arch_bias, "r+b") as f:                   # the test's own stand-in for a copy gone bad on the archive
    f.seek(64)
    f.write(b"BAD!")
_pm4_bad = PM4.run("--refill-library", "--apply")
_pm4_bad_ok = not os.path.exists(_pm4_lib["Bias"]) and not os.path.exists(_pm4_lib["Bias"] + ".refill")
with open(_pm4_arch_bias, "wb") as f:
    f.write(_pm4_good)
check("PM4 an archive copy that no longer matches the ledger's fingerprint does not land in the Library: it is "
      "named, nothing is left behind, and the command says it did not finish clean",
      lambda: _pm4_bad.returncode == 1 and "does not match the fingerprint in the ledger" in _pm4_bad.stdout and _pm4_bad_ok,
      _pm4_bad.stdout[-500:] + _pm4_bad.stderr[-300:])
_pm4_ph = probe(PM4.env,
    "class S: pass\n"
    "st = S(); st.ledger = {'files': {}, 'calibration': {'k': {'sha256': 'ab' * 32, 'filename': 'Bias_gone.fit',"
    " 'frameType': 'Bias', 'libraryPath': 'biases/Bias_gone.fit', 'size': 100}}}\n"
    "open(os.path.join(m.LIBRARY_DIR, 'biases', 'Bias_gone.fit'), 'wb').close()\n"
    "open(os.path.join(m.LIBRARY_DIR, 'biases', 'notes.txt'), 'wb').close()\n"
    "entries = [{'key': 'ASIAIR_CAL_LIBRARY', 'old': m.LIBRARY_DIR, 'new': os.path.join(m.TEST_ROOT, 'N', 'lib'), 'isFile': False}]\n"
    "items, roots, passed = m._mv_plan(st, entries, {})\n"
    "print(json.dumps([sorted(os.path.basename(i['old']) for i in items if i['size'] == 0), [p for p in passed if 'Bias_gone' in p]]))\n")
check("PM4 the move does not trip over an EMPTY file standing where the ledger expects a frame (the two 0-byte "
      "placeholders the 23 Nov tidy-up left in the PC's library): it is not copied and not a failure, it is said "
      "and left where it is, with --refill-library named as what brings the real frame back; an empty file the "
      "ledger knows nothing of travels like any other",
      lambda: "notes.txt" in _pm4_ph[0] and "Bias_gone.fit" not in _pm4_ph[0] and len(_pm4_ph[1]) == 1 and "an EMPTY file where the ledger expects a frame" in _pm4_ph[1][0]
      and "--refill-library" in _pm4_ph[1][0], json.dumps(_pm4_ph))
_pm4_dr = probe(PM4.env,
    "print(json.dumps([sorted(m.drive_exclude_set('P:,D:')), sorted(m.drive_exclude_set('p:\\\\;d:')),"
    " sorted(m.drive_exclude_set(['P:', 'D:'])), sorted(m.drive_exclude_set('[\"P:\", \"D:\"]')), sorted(m.drive_exclude_set('')),"
    " sorted(m.drive_exclude_set(None)), sorted(m.own_drive_letters(['P:\\\\Astro\\\\Import', 'e:\\\\Astro Image Data', '/tmp/x'])),"
    " m.SEESTAR_DEST_S50PRO_STARFRONT in m.own_folders() and m.RECEIPT_BASE in m.own_folders() and m.SEESTAR_DEST_S30 in m.own_folders()]))\n")
check("PM4 the never-a-camera list reads 'P:,D:', 'p:\\;d:' and a JSON list alike (a list used to exclude nothing, "
      "without a word), and a drive that holds a Seestar tree, the receipts or the processing folder counts as "
      "the importer's own",
      lambda: _pm4_dr == [["D:", "P:"]] * 4 + [[], [], ["E:", "P:"], True], json.dumps(_pm4_dr))
_pm4_crab = os.path.join(PM4.archive, "S50P", "Crab Nebula (M 1)")
os.makedirs(_pm4_crab)
_pm4_proc = os.path.join(PM4.root, "P", "Astro", "Processing")
_pm4_code = "print(json.dumps([m.siril_workdir('S50P/Crab Nebula (M 1)'), m.siril_workdir('../state'), m.siril_workdir('S50P/none')]))\n"
_pm4_s0 = probe(PM4.env, _pm4_code)
_pm4_s1 = probe({**PM4.env, "ASTRO_PROCESSING_DIR": _pm4_proc}, _pm4_code)
_pm4_s2 = probe({**PM4.env, "ASTRO_PROCESSING_DIR": _pm4_proc, "ASTRO_TEST_SYSTEM_ROOT": os.path.join(PM4.root, "P"),
                 "ASTRO_OFF_SYSTEM_DRIVE": "1"}, _pm4_code)
check("PM4 'Start Siril': with no processing folder set Siril starts in the archive folder, as before; with one, "
      "in <processing folder>/<the archive folder's own name>, made if missing and never in the archive; a path "
      "outside the archive and a folder that is not there are refused; a processing folder on the system drive is "
      "refused while the keep-off rule is on",
      lambda: _pm4_s0 == [[_pm4_crab, None], [None, "not a folder in the archive"], [None, "not a folder in the archive"]]
      and _pm4_s1[0] == [os.path.join(_pm4_proc, "Crab Nebula (M 1)"), None] and os.path.isdir(os.path.join(_pm4_proc, "Crab Nebula (M 1)"))
      and _pm4_s1[1:] == _pm4_s0[1:] and os.listdir(_pm4_crab) == []
      and _pm4_s2[0][0] is None and "on the system drive" in _pm4_s2[0][1],
      json.dumps([_pm4_s0, _pm4_s1, _pm4_s2]))

print("\n── Chain CG: a session's gain, a meridian flip, and --relink-calibration (1.12.1) ──")
# Brett's M 1 of 29 Nov 2026 in miniature: two test frames at gain200, then the night at gain252, a
# meridian flip half way; darks, bias and flats shot the next morning at gain252; last month's gain200 set
# still on the card.
CG = teh.Env("CG")
def cg_light(env, target, seq, gain, dt, rot):
    name = teh.light_name(target, exp="120.0s", gain=gain, dt=dt, rot=rot, filt=None, seq=seq)
    teh.make_fits(os.path.join(env.cam, "Plan", "Light", target, name), focallen=749, exptime=120.0,
                  uniq=f"cg-{target}-{seq}-{gain}-{dt}")
def cg_cal(env, kind, exp, dt, gain, rot):
    name = teh.cal_name(kind, exp, dt, rot=rot, gain=gain)
    teh.make_fits(os.path.join(env.cam, "Autorun", kind, name), focallen=749, uniq=f"cgcal-{kind}-{exp}-{dt}-{gain}")
    return name
cg_light(CG, "M 1", "0001", 200, "20261129-210000", "106.8deg")
cg_light(CG, "M 1", "0002", 200, "20261129-210300", "106.9deg")
for _n, _dt in enumerate(("20261129-220000", "20261129-220300", "20261129-220600", "20261129-220900"), 3):
    cg_light(CG, "M 1", f"{_n:04d}", 252, _dt, "106.8deg")
for _n, _dt in enumerate(("20261130-010000", "20261130-010300", "20261130-010600"), 7):
    cg_light(CG, "M 1", f"{_n:04d}", 252, _dt, "286.3deg")
_cg_old_dark = cg_cal(CG, "Dark", "120.0s", "20261024-080000", 200, "348deg")
_cg_old_bias = cg_cal(CG, "Bias", "1.0ms", "20261024-080600", 200, "348deg")
_cg_new_dark = cg_cal(CG, "Dark", "120.0s", "20261130-090000", 252, "286.2deg")
_cg_new_bias = cg_cal(CG, "Bias", "1.0ms", "20261130-091000", 252, "286.2deg")
_cg_new_flat = cg_cal(CG, "Flat", "10.0ms", "20261130-092000", 252, "286.2deg")
_cg_imp = CG.run("--no-ship", stdin="n\nn\nn\n")
_cg_days = [os.path.join(dp, d) for dp, dn, _f in os.walk(CG.dest) for d in dn if d.endswith(" Day 1")]
_cg_cal = {k: sorted(os.listdir(os.path.join(_cg_days[0], "calibration", k)))
           if _cg_days and os.path.isdir(os.path.join(_cg_days[0], "calibration", k)) else None
           for k in ("darks", "biases", "flats")}
check("CG a night with a few frames at one gain in front of the rest at another is calibrated for the gain of "
      "MOST of its frames: the darks, bias and flats shot for it are linked, not last month's set at the test "
      "frames' gain (the first frame by name used to decide for the whole night); the import says there are "
      "two gains; and flats taken on one side of a meridian flip are linked without being asked about as "
      "'another project's'",
      lambda: _cg_imp.returncode == 0 and len(_cg_days) == 1
      and _cg_cal == {"darks": [_cg_new_dark], "biases": [_cg_new_bias], "flats": [_cg_new_flat]}
      and "more than one gain (7 at gain252, 2 at gain200)" in _cg_imp.stdout
      and "Calibration is matched for gain252" in _cg_imp.stdout
      and "another project's flats" not in _cg_imp.stdout and "ANOTHER project" not in _cg_imp.stdout
      and "passed over" not in _cg_imp.stdout,
      f"{_cg_cal} {_cg_imp.stdout[-900:]} {_cg_imp.stderr[-300:]}")
_cg_sg = probe(CG.env,
    "from datetime import datetime as D\n"
    "f = lambda g, h: {'gain': g, 'capture_datetime': D(2026, 11, 29, h), 'sensor_temp': -10.0 if g == 'gain252' else 5.0}\n"
    "a = m.session_gain([f('gain200', 20), f('gain252', 21), f('gain252', 22)])\n"
    "b = m.session_gain([f('gain200', 20), f('gain252', 21)])\n"
    "c = m.session_gain([f('gain252', 20), f('gain200', 21)])\n"
    "print(json.dumps([a[0], a[1], a[2]['sensor_temp'], b[0], c[0], m.session_gain([])[0],"
    " m._rot_delta(106.8, 286.2), m._rot_delta(359.0, 1.0)]))\n")
check("CG session_gain: the gain of most frames (with that gain's own sensor temperature, which the dark gate "
      "reads), a tie goes to the later frames, and no frames is no gain",
      lambda: _cg_sg[:6] == ["gain252", {"gain200": 1, "gain252": 2}, -10.0, "gain252", "gain200", ""]
      and abs(_cg_sg[6] - 179.4) < 0.01 and _cg_sg[7] == 2.0, json.dumps(_cg_sg))

# the repair for a night already imported with the wrong set
CG2 = teh.Env("CG2")
cg_light(CG2, "M 1", "0001", 200, "20261129-210000", "106.8deg")
cg_light(CG2, "M 1", "0002", 200, "20261129-210300", "106.8deg")
_cg2_old = cg_cal(CG2, "Dark", "120.0s", "20261024-080000", 200, "348deg")
_cg2_bias = cg_cal(CG2, "Bias", "1.0ms", "20261024-080600", 200, "348deg")
_cg2_flat = cg_cal(CG2, "Flat", "40.0ms", "20261120-090000", 200, "10deg")    # another camera angle, nine days off
_cg2_a = CG2.run("--no-ship", stdin="n\nn\nn\n")
_cg2_day = [os.path.join(dp, d) for dp, dn, _f in os.walk(CG2.dest) for d in dn if d.endswith(" Day 1")][0]
_cg2_linked0 = sorted(os.listdir(os.path.join(_cg2_day, "calibration", "darks")))
_cg2_new = cg_cal(CG2, "Dark", "120.0s", "20261130-090000", 200, "106.8deg")   # the right darks reach the Library later
cg_light(CG2, "M 2", "0001", 200, "20261130-200000", "10.0deg")
_cg2_b = CG2.run("--no-ship", stdin="n\nn\nn\n")
_cg2_led0 = CG2.ledger()
_cg2_dry = CG2.run("--relink-calibration", "M 1")
_cg2_dry_same = CG2.ledger() == _cg2_led0 and sorted(os.listdir(os.path.join(_cg2_day, "calibration", "darks"))) == _cg2_linked0
_cg2_go = CG2.run("--relink-calibration", "M 1", "--apply")
_cg2_led1 = CG2.ledger()
_cg2_key = os.path.relpath(_cg2_day, CG2.dest).replace("\\", "/")
_cg2_rows = {c["filename"]: c for c in _cg2_led1["calibration"].values()}
_cg2_again = CG2.run("--relink-calibration", "M 1", "--apply")
_cg2_none = CG2.run("--relink-calibration", "M 1000")
check("CG --relink-calibration puts right a night that was imported with the wrong set: a dry run by default "
      "(says what is right for the night, what it would link, what is linked and wrong; changes nothing); with "
      "--apply the right darks are linked in from the Library (no camera needed), the wrong ones leave the "
      "RECORD (not filed into the archive any more; the unlinking is kept as history) but stay on disk, and the "
      "command prints the line that moves them to the Trash; the bias that was right all along is untouched; "
      "flats an import would ASK about (another camera angle, days from the night) are named and never linked by "
      "the command; "
      "run again it has nothing to do; an unknown target is refused with the names it knows",
      lambda: _cg2_linked0 == [_cg2_old]
      and _cg2_dry.returncode == 0 and "to link in:           1 dark (120 s, gain200, 2026-11-30)" in _cg2_dry.stdout
      and "NOT linked by this command" in _cg2_dry.stdout and "1 flat (40 ms, gain200, 2026-11-20)" in _cg2_dry.stdout
      and "night of 2026-11-29" in _cg2_dry.stdout
      and not (os.path.isdir(os.path.join(_cg2_day, "calibration", "flats")) and os.listdir(os.path.join(_cg2_day, "calibration", "flats")))
      and _cg2_key not in _cg2_rows[_cg2_flat]["linkedInto"]
      and "linked now, and wrong: 1 dark (120 s, gain200, 2026-10-24)" in _cg2_dry.stdout
      and "[dry-run] Nothing was linked or changed" in _cg2_dry.stdout and _cg2_dry_same
      and _cg2_go.returncode == 0 and "1 calibration frame(s) linked in; 1 wrong one(s) taken out of the record" in _cg2_go.stdout
      and sorted(os.listdir(os.path.join(_cg2_day, "calibration", "darks"))) == sorted([_cg2_old, _cg2_new])
      and _cg2_key in _cg2_rows[_cg2_new]["linkedInto"] and _cg2_rows[_cg2_old]["linkedInto"] == []
      and _cg2_rows[_cg2_old]["unlinkedFrom"][0]["link"] == _cg2_key and _cg2_key in _cg2_rows[_cg2_bias]["linkedInto"]
      and len(_cg2_led1["calibration"]) == len(_cg2_led0["calibration"])
      and ("~/.Trash/" in _cg2_go.stdout and "Dark_120.0s_Bin1_585MC_gain200_20261024\"*" in _cg2_go.stdout
           if os.name != "nt" else "Recycle Bin" in _cg2_go.stdout)
      and _cg2_again.returncode == 0 and "already has the calibration the rules choose" in _cg2_again.stdout
      and _cg2_none.returncode == 1 and "M 1 - Crab Nebula" in _cg2_none.stdout,
      f"{_cg2_linked0} | {_cg2_dry.stdout[-700:]} | {_cg2_go.stdout[-900:]} {_cg2_go.stderr[-300:]} | {_cg2_none.stdout[-200:]}{_cg2_none.stderr[-200:]}")

# flats at another gain, and a closer set that was turned away (1.12.2)
CG3 = teh.Env("CG3")
cg_light(CG3, "M 1", "0001", 200, "20261023-220000", "348deg")
cg_light(CG3, "M 1", "0002", 200, "20261023-220300", "348deg")
cg_cal(CG3, "Dark", "120.0s", "20261024-080000", 200, "348deg")
cg_cal(CG3, "Bias", "1.0ms", "20261024-080600", 200, "348deg")
_cg3_flat0 = cg_cal(CG3, "Flat", "10.0ms", "20261024-081000", 0, "348deg")     # that morning's flats, shot at gain 0
cg_cal(CG3, "Flat", "40.0ms", "20261009-090000", 200, "326deg")               # the lights' gain, another project's
cg_light(CG3, "M 2", "0001", 200, "20261129-220000", "348deg")
cg_cal(CG3, "Dark", "120.0s", "20261130-080000", 252, "348deg")               # shot for M 2's night, at another gain
_cg3 = CG3.run("--no-ship", stdin="n\nn\nn\n")
def _cg3_dir(target, kind):
    days = [os.path.join(dp, d) for dp, dn, _f in os.walk(CG3.dest) for d in dn if d.endswith(" Day 1") and target in d]
    p = os.path.join(days[0], "calibration", kind) if days else ""
    return sorted(os.listdir(p)) if os.path.isdir(p) else None
check("CG flats are chosen by date (with filter, focal length and camera angle), and a different gain does not "
      "turn them away (Brett, 30 Nov 2026): the flats shot the morning after the night, at gain 0, are linked for "
      "gain 200 lights in place of an older set at the lights' gain and another angle, with one plain note; darks "
      "and bias still must match the gain",
      lambda: _cg3.returncode == 0 and _cg3_dir("M 1", "flats") == [_cg3_flat0]
      and "were shot at gain0 and these lights are gain200" in _cg3.stdout and "linked all the same" in _cg3.stdout
      and len(_cg3_dir("M 1", "darks") or []) == 1 and "gain200" in _cg3_dir("M 1", "darks")[0],
      f"{_cg3_dir('M 1', 'flats')} {_cg3_dir('M 1', 'darks')} {_cg3.stdout[-1200:]} {_cg3.stderr[-200:]}")
check("CG a set shot within three days of the night that a check turned away, while what was chosen is further "
      "off, is SAID, with the reason: M 2's night got last month's gain 200 darks, and the import names the "
      "darks of the next morning it did not use and why (their gain); a set from the same day as the chosen one, "
      "or weeks away, is not mentioned",
      lambda: "passed over: 1 dark(s) shot on 2026-11-30 are closer to this night than the ones chosen (2026-10-24) "
              "and were NOT used: gain gain252 != gain200." in _cg3.stdout
      and _cg3.stdout.count("passed over:") == 1 and "gain200_20261024" in (_cg3_dir("M 2", "darks") or [""])[0],
      f"{_cg3_dir('M 2', 'darks')} {_cg3.stdout[-1500:]}")

print("\n── Chain CN: the Starfront jobs' log, the scan's progress, the sunrise pull (1.13.0) ──")
CN = sfp_env("CN")
CN.env.pop("STARFRONT_AUTO_PULL", None)                  # Brett's default: on
for i in range(3):
    sfp_sub(CN, "M 31", f"20261106-21{i:02d}00")
for i in range(2):
    sfp_sub(CN, "M 1", f"20261106-22{i:02d}00")
sfp_roof(CN, "closed", None)
_cn_log = os.path.join(CN.state, "starfront-pull-panel.log")
def cn_log():
    return open(_cn_log, encoding="utf-8").read() if os.path.exists(_cn_log) else ""
def cn_last(text):
    """The newest section of the jobs' log: from its header line (the one with the pid) to the end."""
    heads = [mm.start() for mm in re.finditer(r"\n=== [^\n]* · pid \d+ ===\n", text)]
    return text[heads[-1]:] if heads else ""
def cn_calls():
    return [c for c in teh.os_calls(CN.root) if c.get("kind") == "starfront-auto-pull"]
# 1. a scan run as a child with --console-log writes its own section, folder by folder
_cn1 = CN.run("--starfront-scan", "--console-log", "Scan now (from the panel)", extra_env=SFP_DAY_ENV)
_cn1_log = cn_log()
_cn1_sec = cn_last(_cn1_log)
check("CN a job started with --console-log writes its own section of the jobs' log: a header with what it is and "
      "its process id, every line it prints (the scan now says where it is, folder by folder: '[1/2] M 1_sub: 2 "
      "files (2 so far)', and that it is listing over the tunnel), and a footer saying it finished; what it prints "
      "still reaches its own window too",
      lambda: _cn1.returncode == 0
      and re.search(r"\n=== \d{4}-\d\d-\d\d \d\d:\d\d:\d\d · Scan now \(from the panel\) · pid \d+ ===\n", _cn1_sec)
      and "Listing the telescope's files over the tunnel, one folder at a time" in _cn1_sec
      and "[1/2] M 1_sub: 2 files (2 so far)" in _cn1_sec and "[2/2] M 31_sub: 3 files (5 so far)" in _cn1_sec
      and re.search(r"\n=== \d{4}-\d\d-\d\d \d\d:\d\d:\d\d · finished ===\n$", _cn1_sec)
      and "[2/2] M 31_sub: 3 files (5 so far)" in _cn1.stdout and "--console-log" not in _cn1_sec,
      _cn1_sec[-1500:] + _cn1.stderr[-300:])
_cn2 = CN.run("--starfront-pull", "No Such Project", "--console-log", "The pull of No Such Project (from the panel)",
              extra_env=SFP_DAY_ENV)
_cn2_sec = cn_last(cn_log())
_cn3 = probe(CN.env, "with m.console_job('first') as j:\n    print('one line')\n"
             "try:\n    with m.console_job('second'):\n        print('before the fault')\n        raise ValueError('boom')\n"
             "except ValueError:\n    pass\n"
             "m.CONSOLE_MAX_BYTES = 10\n"
             "with m.console_job('third') as j:\n    j.outcome = 'did not finish: the tunnel was down'\n"
             "print(json.dumps([open(m.console_log_path() + '.1', encoding='utf-8').read(), open(m.console_log_path(), encoding='utf-8').read()]))\n")
check("CN a job that ends with an exit code says so in its footer ('ended (exit 1)'); one that raises writes the "
      "fault and its traceback and 'failed: ValueError: boom'; a caller can name the outcome; a log over its size is "
      "renamed .1 when the next job starts (an older .1 is replaced: it is only the log)",
      lambda: _cn2.returncode == 1 and "Pull refused" in _cn2_sec and re.search(r"· ended \(exit 1\) ===\n$", _cn2_sec)
      and "· first · pid" in _cn3[0] and "one line" in _cn3[0]
      and "before the fault" in _cn3[0] and "Traceback" in _cn3[0] and "· failed: ValueError: boom ===" in _cn3[0]
      and "· third · pid" in _cn3[1] and "first" not in _cn3[1]
      and "· did not finish: the tunnel was down ===" in _cn3[1],
      _cn2_sec[-600:] + json.dumps(_cn3)[-900:])
# 2. the sunrise pull
_cnw1 = sfp_watch(CN, (2026, 11, 8, 14, 0))               # 08:00 in Texas: the sun is up
_cnw1_calls = cn_calls()
_cnw1_st = sfp_status(CN)
_cnw2 = sfp_watch(CN, (2026, 11, 8, 14, 20))              # 20 minutes later
check("CN at sunrise the watch runs the night's scan (its own section in the jobs' log, 'the daily scan…') and "
      "then starts the sunrise pull: --starfront-pull all as its own process (a pull runs for hours; the watch task "
      "for ten minutes), with --console-log so the page shows it; the try is remembered; twenty minutes later "
      "nothing is started again",
      lambda: _cnw1["ok"] is True and _cnw1["dailyScan"]["ok"] is True and _cnw1["autoPull"]["ran"] is True
      and len(_cnw1_calls) == 1 and _cnw1_calls[0]["argv"][-4:-1] == ["--starfront-pull", "all", "--console-log"]
      and "sunrise pull for the night of Sat 7 Nov" in _cnw1_calls[0]["argv"][-1] and "try 1 of 3" in _cnw1_calls[0]["argv"][-1]
      and _cnw1_st["autoPull"]["night"] == "2026-11-07" and _cnw1_st["autoPull"]["tries"] == 1
      and "· the daily scan for the night of Sat 7 Nov (automatic) · pid" in cn_log()
      and _cnw2["autoPull"] == {"ran": False, "waiting": "hour"} and len(cn_calls()) == 1,
      json.dumps([_cnw1, _cnw2, _cnw1_calls], default=str)[:1500])
_cnw3 = sfp_watch(CN, (2026, 11, 8, 15, 5))                # over an hour later, and that try never said it ended well
_cnw3_n = len(cn_calls())
with open(os.path.join(CN.state, "starfront-pull-live.json"), "w", encoding="utf-8") as f:
    json.dump({"running": False, "at": "2026-11-08T15:30:00+00:00",
               "last": {"project": "M 31", "ok": True, "words": "2 projects pulled and verified", "finishedAt": "2026-11-08T15:30:00+00:00"}}, f)
_cnw4 = sfp_watch(CN, (2026, 11, 8, 15, 40))
_cnw5 = sfp_watch(CN, (2026, 11, 8, 16, 0))
check("CN a sunrise pull that did not end well is tried again an hour after it started (try 2 of 3); one that "
      "ended well marks the night done ('The sunrise pull for the night of … finished: …'), and then the watch is "
      "back to doing nothing in daytime",
      lambda: _cnw3["autoPull"]["ran"] is True and _cnw3["autoPull"]["try"] == 2 and _cnw3_n == 2
      and _cnw4["autoPull"] == {"ran": False, "done": True} and sfp_status(CN)["autoPull"]["done"] is True
      and sfp_status(CN)["autoPull"]["result"] == "2 projects pulled and verified"
      and _cnw5 == {"ok": True, "daytime": True} and len(cn_calls()) == 2,
      json.dumps([_cnw3, _cnw4, _cnw5])[:900])
_cn_gu = probe({**CN.env, "STARFRONT_AUTO_PULL": "1"},
    "st = {'schema': m.SF_STATUS_SCHEMA, 'dailyScanNight': '2026-11-09', 'autoPull': {'night': '2026-11-09', 'tries': 3, 'startedAt': '2026-11-10T16:00:00+00:00'}}\n"
    "a = m.sf_auto_pull('2026-11-09', m.datetime(2026, 11, 10, 17, 5, tzinfo=m.timezone.utc), st)\n"
    "c = m.sf_auto_pull_due('2026-11-09', m.sf_status_read())\n"
    "m.starfront_page_doc = lambda now=None: {'haveIndex': True, 'summary': {'todo': 0, 'uncounted': 0}}\n"
    "b = m.sf_auto_pull('2026-11-10', m.datetime(2026, 11, 11, 14, 0, tzinfo=m.timezone.utc), {'dailyScanNight': '2026-11-10'})\n"
    "print(json.dumps([a, b, c]))\n")
_cn_off = sfp_env("CNoff")
sfp_sub(_cn_off, "M 31", "20261106-210000")
_cn_off_w = sfp_watch(_cn_off, (2026, 11, 8, 14, 0))
check("CN after three tries the sunrise pull gives up for that night and says so (with a push: 'Press Pull "
      "everything'); with nothing on the telescope that is not home it starts nothing ('nothing to pull'); and with "
      "STARFRONT_AUTO_PULL off the watch only scans, as before",
      lambda: _cn_gu[0] == {"ran": False, "gaveUp": True} and _cn_gu[1] == {"ran": False, "done": True, "nothing": True}
      and _cn_gu[2] is False
      and any(c.get("kind") == "push" and "did not finish in 3 tries" in c.get("text", "") for c in teh.os_calls(CN.root))
      and _cn_off_w["dailyScan"]["ok"] is True and "autoPull" not in _cn_off_w
      and not [c for c in teh.os_calls(_cn_off.root) if c.get("kind") == "starfront-auto-pull"],
      json.dumps([_cn_gu, _cn_off_w])[:900])
shutil.rmtree(_cn_off.root, ignore_errors=True)
shutil.rmtree(CN.root, ignore_errors=True)
# the Starfront Inbox emptied by hand (1.13.1): nothing is pulled again, and Day numbers carry on
CNi = sfp_env("CNi")
sfp_roof(CNi)
for i in range(2):
    sfp_sub(CNi, "M 31", f"20261105-21{i:02d}00")
sfp_scan(CNi)                                              # the importer meets the telescope first
def cni_days():
    """Every Day folder under the inbox, relative, and the files in each."""
    out = {}
    for dp, dns, fns in os.walk(CNi.sfdest):
        if " Day " in os.path.basename(dp):
            out[os.path.relpath(dp, CNi.sfdest).replace(os.sep, "/")] = len([f for f in fns if f.endswith(".fit")])
    return out
_cni1 = sfp_pull(CNi, "M 31")
_cni_days1 = cni_days()
for _d in list(_cni_days1):                                # Brett empties the inbox after processing
    shutil.rmtree(os.path.join(CNi.sfdest, *_d.split("/")))
_cni2 = sfp_pull(CNi, "M 31")
_cni_days2 = cni_days()
sfp_sub(CNi, "M 31", "20261106-213000")                   # the next night
sfp_scan(CNi)
_cni3 = sfp_pull(CNi, "M 31")
_cni_days3 = cni_days()
check("CN a project's Day folders deleted from the Starfront Inbox after processing are not pulled again (the "
      "importer knows from its records what came home, not from the files on disk), and the next night's frames "
      "land in the next Day number, not in a new Day 1",
      lambda: _cni1["ok"] is True and _cni1["copied"] == 2 and list(_cni_days1.values()) == [2]
      and list(_cni_days1)[0].endswith("_sub Day 1")
      and _cni2["copied"] == 0 and _cni_days2 == {}
      and _cni3["copied"] == 1 and list(_cni_days3.values()) == [1] and list(_cni_days3)[0].endswith("_sub Day 2"),
      json.dumps([{k: r.get(k) for k in ("ok", "copied", "reason")} for r in (_cni1, _cni2, _cni3)]) + f" {_cni_days1} {_cni_days2} {_cni_days3}")
shutil.rmtree(CNi.root, ignore_errors=True)

print("\n── Chain CS: 'ready to process now', the one hand-set fact, set and undone (1.11.6) ──")
# Brett, 29 Nov 2026: the To process tab showed one project while everything pulled that week sat folded away
# under Still capturing for 14 nights. The mark that moves one across was a hand-edited file.
CS = teh.Env("CS", asiair=False, seestar=False)
_cs_con = os.path.join(CS.root, "contract")
os.makedirs(_cs_con)
for _f in ("targets.json", "scopes.json"):
    shutil.copy(os.path.join(os.path.dirname(SCRIPT), "contract", _f), _cs_con)
CS.env.update({"ASTRO_CONTRACT_DIR": _cs_con, "ASTRO_FINALS_DIR": os.path.join(CS.root, "finals"),
               "ASTRO_SHIP_FOLDER": "mac", "ASTRO_SAMPLE_MINUTES": "0"})
import datetime as _csdt
_cs_recent = (_csdt.date.today() - _csdt.timedelta(days=2)).isoformat()
def cs_row(target, display, night, n):
    fn = f"Light_{target}_10.0s_{night.replace('-', '')}-22{n:02d}00.fit"
    dest = os.path.join(CS.root, "dest", target)
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(dest, fn), "wb") as f:
        f.write(b"\0\0\0\0")
    return {"filename": fn, "target": target, "displayName": display, "night": night, "sourceType": "sub",
            "exposureSeconds": 10.0, "size": 4, "sha256": hashlib.sha256(fn.encode()).hexdigest(),
            "device": "seestar", "scope": "Seestar S30 Pro", "dest": dest}
os.makedirs(CS.state, exist_ok=True)
with open(os.path.join(CS.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": {
        "a1": cs_row("M 27", "Dumbbell Nebula (M 27)", _cs_recent, 1),
        "a2": cs_row("M 27", "Dumbbell Nebula (M 27)", _cs_recent, 2),
        "b1": cs_row("NGC 281", "Pacman Nebula (NGC 281)", "2026-09-02", 1)}}, f)
_cs_file = os.path.join(CS.state, "capture-state.json")
def cs_list():
    d = json.load(open(os.path.join(CS.state, "projects.json"), encoding="utf-8"))
    return {ds["key"]: (ds["status"], ds.get("capture_state"), ds.get("locations")) for p_ in d["projects"] for ds in p_["datasets"]}
def cs_marks():
    try:
        return json.load(open(_cs_file, encoding="utf-8"))
    except (OSError, ValueError):
        return None
CS.run("--projects")
_cs0 = cs_list()
_cs_m27 = next(k for k in _cs0 if k.startswith("M27|"))
_cs_281 = next(k for k in _cs0 if k.startswith("NGC281|"))
_cs1 = CS.run("--capture-state", _cs_m27, "complete")
_cs1_list, _cs1_marks = cs_list(), cs_marks()
_cs2 = CS.run("--capture-state", _cs_m27, "auto")
_cs2_list, _cs2_marks = cs_list(), cs_marks()
check("CS a dataset captured two nights ago is 'capturing' by the rule and on this computer's disk; "
      "--capture-state KEY complete marks it ready to process now (the list is worked out again, "
      "capture-state.json holds just that mark); 'auto' hands it back to the rule and the mark is gone",
      lambda: _cs0[_cs_m27][:2] == ("capturing", "auto") and "mac" in _cs0[_cs_m27][2] and _cs0[_cs_281][0] == "ready_to_process"
      and _cs1.returncode == 0 and "Dumbbell Nebula (M 27) on the Seestar S30 Pro: marked ready to process." in _cs1.stdout
      and _cs1_list[_cs_m27][:2] == ("ready_to_process", "complete") and _cs1_marks == {_cs_m27: "complete"}
      and _cs2.returncode == 0 and "back to the rule" in _cs2.stdout
      and _cs2_list[_cs_m27][:2] == ("capturing", "auto") and _cs2_marks == {},
      f"{_cs0} {_cs1.stdout[-300:]!r} {_cs1.stderr[-200:]!r} {_cs1_list} {_cs1_marks} {_cs2_list} {_cs2_marks}")
with open(_cs_file, "w", encoding="utf-8") as f:
    json.dump({"datasets": {_cs_281: {"state": "auto", "exposure": 20}, "Other|S30P|Shinfield": "open"}}, f)
_cs3 = CS.run("--capture-state", _cs_281, "open")
_cs3_marks, _cs3_list = cs_marks(), cs_list()
_cs4 = CS.run("--capture-state", "No|Such|Thing", "complete")
_cs5 = CS.run("--capture-state", _cs_m27, "sideways")
_cs45_marks = cs_marks()
with open(_cs_file, "w", encoding="utf-8") as f:
    f.write('{"datasets": {broken')
_cs6 = CS.run("--capture-state", _cs_m27, "complete")
_cs6_text = open(_cs_file, encoding="utf-8").read()
os.remove(_cs_file)
check("CS the mark keeps everything else in the file: an exposure note on the same dataset, another dataset's mark, "
      "the 'datasets' wrapper ('open' holds a quiet project as still capturing); a dataset the list does not hold "
      "and a word that is not a state are refused and change nothing; a capture-state.json that cannot be read is "
      "left exactly as it is",
      lambda: _cs3.returncode == 0 and _cs3_marks == {"datasets": {_cs_281: {"state": "open", "exposure": 20}, "Other|S30P|Shinfield": "open"}}
      and _cs3_list[_cs_281][:2] == ("capturing", "open")
      and _cs4.returncode == 1 and "has no dataset called" in _cs4.stderr
      and _cs5.returncode == 1 and "is not a state" in _cs5.stderr and _cs45_marks == _cs3_marks
      and _cs6.returncode == 1 and "could not be read" in _cs6.stderr and _cs6_text == '{"datasets": {broken',
      f"{_cs3_marks} {_cs3_list} {_cs4.stderr[-200:]!r} {_cs5.stderr[-200:]!r} {_cs6.stderr[-200:]!r} {_cs6_text!r}")

print("\n── Chain WF: the wide-field camera's frames filed inside their target (1.14.0) ──")
# Brett's night of 3 Dec 2026 at Starfront: M 33 and NGC 2182 on the main camera, the wide-field
# camera on as well; the telescope put every wide-field frame in MilkyWay_sub, named by time only.
# The header says which target each was shot beside (WIDECAM = 1, OBJECT = 'M 33').
def wf_fits(path, obj, wide=1, stamp=None, utc=True, exptime=30.0, creator="ZWO Seestar S50 Pro"):
    cards = [sf_card("SIMPLE", "T"), sf_card("BITPIX", 8), sf_card("NAXIS", 0), sf_card("EXPTIME", exptime),
             sf_card("GAIN", 200), sf_card("FOCALLEN", "6." if wide else "260."), sf_card("WIDECAM", wide)]
    if stamp:
        cards.append(sf_card("DATE-OBS", sf_stamp_utc(stamp) if utc else teh.stamp_to_dateobs(stamp), string=True))
    if obj is not None:
        cards.append(sf_card("OBJECT", obj, string=True))
    cards += [sf_card("CREATOR", creator, string=True), ("COMMENT " + os.path.basename(path)).ljust(80), "END".ljust(80)]
    h = "".join(cards)
    h += " " * (2880 - len(h) % 2880 if len(h) % 2880 else 0)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(h)
WF = sfp_env("WF")
WF.env["ASTRO_TEST_UNBUFFERED"] = "1"
sfp_roof(WF)
os.makedirs(os.path.join(WF.archive, "S50P"))
for i in range(3):
    sfp_sub(WF, "M 33", f"20261105-2100{i}0")
for i in range(4):
    wf_fits(os.path.join(WF.mw, "MilkyWay_sub", f"20261105-2101{i}0.fit"), "M 33", stamp=f"20261105-2101{i}0")
for i in range(3):
    wf_fits(os.path.join(WF.mw, "MilkyWay_sub", f"20261106-0300{i}0.fit"), "NGC 2182", stamp=f"20261106-0300{i}0")
# taken a minute after M 33's main frames, yet its header says NGC 2182: the header wins (1.14.1)
wf_fits(os.path.join(WF.mw, "MilkyWay_sub", "20261105-210140.fit"), "NGC 2182", stamp="20261105-210140")
wf_fits(os.path.join(WF.mw, "MilkyWay_sub", "20261105-220000.fit"), "MilkyWay", stamp="20261105-220000")   # a real Milky Way frame
wf_fits(os.path.join(WF.mw, "MilkyWay", "20261105-235959.fit"), "M 33", stamp="20261105-235959")             # the wide-field stack
with open(os.path.join(WF.mw, "MilkyWay", "20261105-235959.jpg"), "w") as f:
    f.write("jpeg" * 50)
_wf_disp = probe(WF.env, "st = m.State()\nprint(json.dumps({k: m.seestar_display(st, k, ask=False, dry_run=True) for k in ('M 33', 'NGC 2182', 'MilkyWay')}))\n")
_wf_scan = WF.run("--starfront-scan", extra_env=SFP_DAY_ENV)
_wf_hdr = json.load(open(os.path.join(WF.state, "starfront-headers.json"), encoding="utf-8"))["entries"]
check("WF the scan reads the wide-field folder's stacks' headers (OBJECT, WIDECAM) and, as for every project, "
      "only the first sub of each night, never every wide-field frame (1,257 reads took 98 minutes on Brett's "
      "link, and the watch that runs the daily scan has 10); the night's other subs take its exposure",
      lambda: _wf_scan.returncode == 0 and "the wide-field camera's stacks" in _wf_scan.stdout
      and _wf_hdr["MyWorks/MilkyWay/20261105-235959.fit"]["object"] == "M 33"
      and _wf_hdr["MyWorks/MilkyWay/20261105-235959.fit"]["wideCam"] is True
      and _wf_hdr["MyWorks/MilkyWay_sub/20261105-210100.fit"]["object"] == "M 33"
      and "MyWorks/MilkyWay_sub/20261106-030010.fit" not in _wf_hdr and "MyWorks/MilkyWay_sub/20261105-210110.fit" not in _wf_hdr
      and json.load(open(os.path.join(WF.state, "starfront-inventory.json"), encoding="utf-8"))["entries"]
          ["MyWorks/MilkyWay_sub/20261106-030010.fit"].get("exp") == 30.0,
      _wf_scan.stdout[-900:] + _wf_scan.stderr[-300:] + str(sorted(_wf_hdr)))
_wf1 = sfp_pull(WF, "MilkyWay")
_wf_m33 = os.path.join(WF.sfdest, _wf_disp["M 33"], "Wide-field")
_wf_ngc = os.path.join(WF.sfdest, _wf_disp["NGC 2182"], "Wide-field")
_wf_local = sfp_files(WF.sfdest)
_wf_rows = {k.split("|cam=")[0]: v for k, v in WF.ledger()["files"].items()}
check("WF a pull of MilkyWay files each wide-field frame inside the target it was shot beside, in a Wide-field "
      "folder with its own Day numbers ('M 33 wide-field Day 1'), names kept: guessed from the main camera's frame "
      "nearest in time, then settled by the copy's own header (a frame a minute after M 33's frames whose header "
      "says NGC 2182 goes to NGC 2182; NGC 2182's, with no main frames near, too); the wide-field stack and its JPG "
      "sit in that Wide-field folder; a real Milky Way frame (OBJECT 'MilkyWay') is filed as before",
      lambda: _wf1["ok"] is True
      and sorted(os.listdir(os.path.join(_wf_m33, "M 33 wide-field Day 1"))) == [f"20261105-2101{i}0.fit" for i in range(4)]
      and sorted(os.listdir(os.path.join(_wf_ngc, "NGC 2182 wide-field Day 1"))) == ["20261105-210140.fit"] + [f"20261106-0300{i}0.fit" for i in range(3)]
      and _wf_rows["MyWorks/MilkyWay_sub/20261105-210140.fit"]["pairedBy"] == "header"
      and os.path.isfile(os.path.join(_wf_m33, "20261105-235959.fit")) and os.path.isfile(os.path.join(_wf_m33, "20261105-235959.jpg"))
      and os.listdir(os.path.join(WF.sfdest, _wf_disp["MilkyWay"], "MilkyWay_sub Day 1")) == ["20261105-220000.fit"]
      and not [f for f in _wf_local if "/Wide-field/" not in f and f.split("/")[0] in (_wf_disp["M 33"], _wf_disp["NGC 2182"])],
      json.dumps(_wf1, default=str)[:700] + str(_wf_local))
check("WF ...their ledger rows say so (wideField, pairedDso, the target's display name; still the telescope's "
      "MilkyWay project, so what is home on the telescope is counted as before); the real Milky Way frame's row "
      "has neither mark",
      lambda: all(_wf_rows[f"MyWorks/MilkyWay_sub/20261105-2101{i}0.fit"].get("wideField") is True
                  and _wf_rows[f"MyWorks/MilkyWay_sub/20261105-2101{i}0.fit"]["pairedDso"] == "M 33"
                  and _wf_rows[f"MyWorks/MilkyWay_sub/20261105-2101{i}0.fit"]["displayName"] == _wf_disp["M 33"]
                  and _wf_rows[f"MyWorks/MilkyWay_sub/20261105-2101{i}0.fit"]["target"] == "MilkyWay" for i in range(4))
      and _wf_rows["MyWorks/MilkyWay/20261105-235959.fit"]["pairedDso"] == "M 33"
      and _wf_rows["MyWorks/MilkyWay/20261105-235959.jpg"]["pairedDso"] == "M 33"
      and "wideField" not in _wf_rows["MyWorks/MilkyWay_sub/20261105-220000.fit"]
      and sfp_status(WF)["projects"]["MilkyWay"]["archive"]["home"] == 11
      and _wf_rows["MyWorks/MilkyWay_sub/20261105-210120.fit"]["exposureSeconds"] == 30.0,
      json.dumps(_wf_rows, default=str)[:1500])
_wf_arch = sfp_files(WF.archive)
_wf_am33 = next((f.split("/")[1] for f in _wf_arch if "/Wide-field/M 33 wide-field Day 1/" in f), None)
check("WF the ship files them on the archive the same way: S50P-Starfront/<target's archive folder>/Wide-field/"
      "<target> wide-field Day N, with the wide-field stack loose in Wide-field; the real Milky Way frame as before",
      lambda: _wf1["shipped"] is True and _wf_am33 == "Triangulum Galaxy (M 33)"
      and len([f for f in _wf_arch if f.startswith(f"S50P-Starfront/{_wf_am33}/Wide-field/M 33 wide-field Day 1/")]) == 4
      and len([f for f in _wf_arch if re.match(r"S50P-Starfront/[^/]+/Wide-field/NGC 2182 wide-field Day 1/", f)]) == 4
      and f"S50P-Starfront/{_wf_am33}/Wide-field/20261105-235959.fit" in _wf_arch
      and len([f for f in _wf_arch if "/MilkyWay_sub Day 1/" in f and "/Wide-field/" not in f]) == 1,
      str(_wf_arch))
_wf2 = sfp_pull(WF, "M 33")
_wf_arch2 = sfp_files(WF.archive)
check("WF the main camera's frames of M 33 then come home as always, in 'M 33_sub Day 1' (the wide-field Days "
      "never push the main camera's numbers on), and on the archive into the same target folder, beside Wide-field",
      lambda: _wf2["ok"] is True and _wf2["copied"] == 3
      and len(os.listdir(os.path.join(WF.sfdest, _wf_disp["M 33"], "M 33_sub Day 1"))) == 3
      and len([f for f in _wf_arch2 if f.startswith(f"S50P-Starfront/{_wf_am33}/M 33_sub Day 1/")]) == 3,
      json.dumps(_wf2, default=str)[:600] + str(_wf_arch2))
_wf_rc = []
for _dp, _dn, _fn in os.walk(WF.receipts):
    for _f in _fn:
        if _f.endswith(".json"):
            _wf_rc += json.load(open(os.path.join(_dp, _f), encoding="utf-8")).get("sessions", [])
_wf_wide_s = [x for x in _wf_rc if x.get("isWideField")]
_wf_pl = probe(WF.env, "print(json.dumps([m._project_light({'sourceType': 'sub', 'wideField': True}), m._project_light({'sourceType': 'sub'})]))\n")
check("WF the AstroLog receipt names each wide-field session apart ('… (wide-field)', isWideField, pairedDso), "
      "and the project list never counts a wide-field frame as a light of its target (its hours are kept apart)",
      lambda: sorted((x["pairedDso"], x["framesCopied"], x["dayNumber"]) for x in _wf_wide_s) == [("M 33", 4, 1), ("NGC 2182", 4, 1)]
      and all(x["targetDisplayName"].endswith(" (wide-field)") for x in _wf_wide_s)
      and _wf_pl == [False, True],
      json.dumps(_wf_rc)[:1200] + str(_wf_pl))
# the next night: two more M 33 wide-field frames with no main frames near them, and a new wide-field stack;
# a scan whose header time is spent leaves the stack's for later, and the pull reads that one itself
for i in range(2):
    wf_fits(os.path.join(WF.mw, "MilkyWay_sub", f"20261106-2105{i}0.fit"), "M 33", stamp=f"20261106-2105{i}0")
wf_fits(os.path.join(WF.mw, "MilkyWay", "20261106-235959.fit"), "M 33", stamp="20261106-235959")
_wf_scan2 = sfp_scan(WF, before="m.SF_SCAN_HEADER_BUDGET = -1\n")
_wf_hdr2 = json.load(open(os.path.join(WF.state, "starfront-headers.json"), encoding="utf-8"))["entries"]
_wf3 = probe({**WF.env, **SFP_DAY_ENV, "STARFRONT_WAIT_FOR_ROOF": "0"},
             f"r = m.run_starfront_pull('MilkyWay', now=m.datetime(2026, 11, 8, 18, 0, tzinfo=m.timezone.utc))\n"
             "print('\\n' + json.dumps(r, default=str))\n", )
check("WF a scan past its header time leaves the rest for the next scan and still finishes; the next night's "
      "wide-field frames (no main frames near: their headers decide) go into 'M 33 wide-field Day 2', and the new "
      "stack, its header read by the pull, into M 33's Wide-field folder",
      lambda: _wf_scan2["ok"] is True and "MyWorks/MilkyWay/20261106-235959.fit" not in _wf_hdr2
      and _wf3["ok"] is True and _wf3["copied"] == 3
      and sorted(os.listdir(os.path.join(_wf_m33, "M 33 wide-field Day 2"))) == [f"20261106-2105{i}0.fit" for i in range(2)]
      and os.path.isfile(os.path.join(_wf_m33, "20261106-235959.fit")),
      json.dumps([_wf_scan2, _wf3], default=str)[:900])
shutil.rmtree(WF.root, ignore_errors=True)
# the home Seestar, by USB: the same rule
WH = teh.Env("WH", asiair=False, seestar=True)
WH.add_seestar_sub("NGC 6960", "20260618-230000")
WH.add_seestar_stack("NGC 6960", 80, "20260618-231500")
for i in range(3):
    wf_fits(os.path.join(WH.myworks, "MilkyWay_sub", f"20260618-2300{i}5.fit"), "NGC 6960", stamp=f"20260618-2300{i}5",
            utc=False, exptime=10.0, creator="ZWO Seestar S30 Pro")
wf_fits(os.path.join(WH.myworks, "MilkyWay", "20260618-231505.fit"), "NGC 6960", stamp="20260618-231505", utc=False,
        exptime=10.0, creator="ZWO Seestar S30 Pro")
WH.add_seestar_sub("MilkyWay", "20260618-225010")          # an older frame with no OBJECT: paired by time, as before
WH.add_seestar_stack("MilkyWay", 60, "20260618-231000")
_wh = WH.run()
_wh_veil = os.path.join(WH.sdest30, "NGC 6960 - Western Veil Nebula")
_wh_rows = list(WH.ledger()["files"].values())
check("WF the home Seestar's import files them the same way: NGC 6960's wide-field frames in its Wide-field folder "
      "('NGC 6960 wide-field Day 1', names kept), its wide-field stack beside them; a frame with no target in its "
      "header still goes the older way ('Milky Way Core - NGC 6960'); the Milky Way folders are offered for "
      "clearing once",
      lambda: _wh.returncode == 0
      and sorted(os.listdir(os.path.join(_wh_veil, "Wide-field", "NGC 6960 wide-field Day 1"))) == [f"20260618-2300{i}5.fit" for i in range(3)]
      and os.path.isfile(os.path.join(_wh_veil, "Wide-field", "20260618-231505.fit"))
      and os.listdir(os.path.join(WH.sdest30, "Milky Way Core - NGC 6960", "Milky Way Core - NGC 6960 Day 1")) == ["MilkyWay_NGC 6960_20260618-225010.fit"]
      and len([e for e in _wh_rows if e.get("wideField") and e.get("pairedDso") == "NGC 6960"]) == 4
      and all(e.get("dayNumber") == 1 for e in _wh_rows if e.get("wideField") and e.get("sourceType") == "mw")
      and len(os.listdir(os.path.join(_wh_veil, "NGC 6960_sub Day 1"))) == 1
      and _wh.stdout.count("Milky Way (paired) ← MilkyWay_sub") <= 1,
      _wh.stdout[-1500:] + _wh.stderr[-500:])
shutil.rmtree(WH.root, ignore_errors=True)

print("\n── Chain FM: processed, saved, printed: the hand-set marks and the finished pictures (1.15.0) ──")
# Brett, 5 Dec 2026: "What's the best way of me telling you I have processed, saved the JPGs/TIFs and have printed"
FM = teh.Env("FM", asiair=False, seestar=False)
_fm_con = os.path.join(FM.root, "contract")
os.makedirs(_fm_con)
for _f in ("targets.json", "scopes.json"):
    shutil.copy(os.path.join(os.path.dirname(SCRIPT), "contract", _f), _fm_con)
_fm_fin = os.path.join(FM.root, "finals")
os.makedirs(os.path.join(_fm_fin, "sub"))
FM.env.update({"ASTRO_CONTRACT_DIR": _fm_con, "ASTRO_FINALS_DIR": _fm_fin, "ASTRO_SHIP_FOLDER": "pc", "ASTRO_SAMPLE_MINUTES": "0"})
def fm_row(target, display, n, cam, scope):
    fn = f"Light_{target}_30.0s_20260902-22{n:02d}00_{scope[-4:]}.fit"
    dest = os.path.join(FM.root, "dest", scope, target)
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(dest, fn), "wb") as f:
        f.write(b"\0\0\0\0")
    return {"filename": fn, "target": target, "displayName": display, "night": "2026-09-02", "sourceType": "sub",
            "exposureSeconds": 30.0, "size": 4, "sha256": hashlib.sha256((fn + scope).encode()).hexdigest(),
            "device": "seestar", "camera": cam, "scope": scope, "dest": dest}
_FM_SF, _FM_HOME = ("ZWO Seestar S50 Pro (Starfront)", "Seestar S50 Pro (Starfront)"), ("ZWO Seestar S50 Pro", "Seestar S50 Pro")
os.makedirs(FM.state, exist_ok=True)
with open(os.path.join(FM.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "files": {
        "a": fm_row("M 33", "M 33 - Triangulum Galaxy", 1, *_FM_SF), "b": fm_row("M 33", "M 33 - Triangulum Galaxy", 2, *_FM_HOME),
        "c": fm_row("NGC 1499", "California Nebula", 3, *_FM_SF), "d": fm_row("NGC 7293", "Helix Nebula", 4, *_FM_SF)}}, f)
for _n in ("M33 S50 Pro Starfront.jpg", "sub/print-ready-final.tif", "notes.exe"):
    with open(os.path.join(_fm_fin, *_n.split("/")), "wb") as f:
        f.write(b"\xff\xd8\xff picture " + _n.encode())
def fm_list():
    d = json.load(open(os.path.join(FM.state, "projects.json"), encoding="utf-8"))
    return {ds["key"]: ds for p_ in d["projects"] for ds in p_["datasets"]}, d
def fm_obs():
    d = json.load(open(os.path.join(FM.state, "observatory.json"), encoding="utf-8"))
    out = {}
    def walk(x):
        if isinstance(x, dict):
            if "finalFiles" in x and x.get("key"):
                out[x["key"]] = x
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(d)
    return out
_fm0r = FM.run("--projects")
_fm0, _fm0doc = fm_list()
_fm_k = {n: next(k for k in _fm0 if k.startswith(n + "|")) for n in ("M33|S50P-STARFRONT", "M33|S50P", "NGC1499", "NGC7293")}
check("FM a picture named 'M33 S50 Pro Starfront.jpg' marks the Starfront dataset done, not the home S50 Pro's (it "
      "used to be read as the home 'S50 Pro'); the dataset carries the picture's place inside Final Astro Images",
      lambda: _fm0[_fm_k["M33|S50P-STARFRONT"]]["status"] == "done" and _fm0[_fm_k["M33|S50P"]]["status"] != "done"
      and _fm0[_fm_k["M33|S50P-STARFRONT"]]["final_files"][0]["rel"] == "M33 S50 Pro Starfront.jpg"
      and _fm0[_fm_k["M33|S50P-STARFRONT"]]["done_by"] == "picture"
      and _fm0doc["finals_unmatched_count"] == 1 and _fm0[_fm_k["NGC1499"]]["status"] == "ready_to_process",
      _fm0r.stdout[-400:] + _fm0r.stderr[-400:] + json.dumps({k: (v["status"], v.get("final_files")) for k, v in _fm0.items()}))
_fm1 = FM.run("--project-mark", _fm_k["NGC1499"], "link", "sub/print-ready-final.tif")
_fm1l, _fm1doc = fm_list()
_fm1o = fm_obs()
check("FM --project-mark KEY link PICTURE: a picture whose name matches nothing becomes that dataset's finished "
      "picture (done, 'finished · final of …'), and leaves the 'match nothing' list; the Observatory's record carries "
      "it as finalFiles with its place",
      lambda: _fm1.returncode == 0 and "print-ready-final.tif is its finished picture" in _fm1.stdout
      and _fm1l[_fm_k["NGC1499"]]["status"] == "done" and _fm1l[_fm_k["NGC1499"]]["final_files"] == [
          {"name": "print-ready-final.tif", "rel": "sub/print-ready-final.tif", "saved": _fm1l[_fm_k["NGC1499"]]["final_date"], "linked": True}]
      and _fm1l[_fm_k["NGC1499"]]["reason"].startswith("finished · final of ") and _fm1doc["finals_unmatched_count"] == 0
      and _fm1o[_fm_k["NGC1499"]]["finalFiles"][0]["rel"] == "sub/print-ready-final.tif" and _fm1o[_fm_k["NGC1499"]]["doneBy"] == "picture",
      _fm1.stdout[-300:] + _fm1.stderr[-300:] + json.dumps(_fm1l[_fm_k["NGC1499"]])[:600])
_fm2 = FM.run("--project-mark", _fm_k["NGC7293"], "done")
_fm2b = FM.run("--project-mark", _fm_k["NGC7293"], "printed")
_fm2l, _ = fm_list()
_fm2o = fm_obs()
_fm3 = FM.run("--project-mark", _fm_k["NGC7293"], "not-printed")
_fm3b = FM.run("--project-mark", _fm_k["NGC7293"], "not-done")
_fm3c = FM.run("--project-mark", _fm_k["NGC1499"], "unlink", "sub/print-ready-final.tif")
_fm3l, _fm3doc = fm_list()
_fm_marks3 = json.load(open(os.path.join(FM.state, "project-marks.json"), encoding="utf-8"))
check("FM 'done' marks a dataset finished with no picture ('finished · marked done …', doneBy you) and 'printed' "
      "adds the day it was printed without changing the state; 'not-printed', 'not-done' and 'unlink' put everything "
      "back, and the marks file holds nothing for them",
      lambda: _fm2.returncode == 0 and _fm2b.returncode == 0
      and _fm2l[_fm_k["NGC7293"]]["status"] == "done" and _fm2l[_fm_k["NGC7293"]]["done_by"] == "you"
      and _fm2l[_fm_k["NGC7293"]]["reason"].startswith("finished · marked done ")
      and re.match(r"^\d{4}-\d\d-\d\d$", _fm2l[_fm_k["NGC7293"]]["printed"]) and "final_files" not in _fm2l[_fm_k["NGC7293"]]
      and _fm2o[_fm_k["NGC7293"]]["printed"] == _fm2l[_fm_k["NGC7293"]]["printed"] and _fm2o[_fm_k["NGC7293"]]["doneBy"] == "you"
      and _fm3l[_fm_k["NGC7293"]]["status"] == "ready_to_process" and "printed" not in _fm3l[_fm_k["NGC7293"]]
      and _fm3l[_fm_k["NGC1499"]]["status"] == "ready_to_process" and _fm3doc["finals_unmatched_count"] == 1
      and _fm_marks3["datasets"] == {},
      json.dumps([_fm2l[_fm_k["NGC7293"]], _fm3l[_fm_k["NGC7293"]]["status"], _fm_marks3])[:900] + _fm3c.stderr[-200:])
os.symlink(os.path.join(FM.root, "dest"), os.path.join(_fm_fin, "way-out"))
with open(os.path.join(FM.root, "dest", "outside.jpg"), "wb") as f:
    f.write(b"x")
_fm_res = probe(FM.env, "print(json.dumps([bool(m.finals_resolve(r)) for r in ('M33 S50 Pro Starfront.jpg', 'sub/print-ready-final.tif',"
                        " '../dest/outside.jpg', 'way-out/outside.jpg', 'notes.exe', 'nothing-there.jpg', '/etc/passwd', 'C:/x.jpg', 'sub')]"
                        " + [[f['rel'] for f in m.finals_recent()['files']]]))\n")
_fm4 = [FM.run("--project-mark", _fm_k["NGC1499"], "link", "../dest/outside.jpg"), FM.run("--project-mark", "No|Such|Thing", "done"),
        FM.run("--project-mark", _fm_k["NGC1499"], "framed")]
with open(os.path.join(FM.state, "project-marks.json"), "w", encoding="utf-8") as f:
    f.write('{"datasets": {broken')
_fm5 = FM.run("--project-mark", _fm_k["NGC1499"], "done")
_fm5_text = open(os.path.join(FM.state, "project-marks.json"), encoding="utf-8").read()
check("FM the one gate for a finished picture (finals_resolve) passes only a picture that is inside Final Astro "
      "Images: not a path that climbs out, one behind a link, a file that is not a picture, one that is not there, "
      "an absolute path or a folder; the chooser's list holds the pictures only; a link to a file outside, a dataset "
      "the list does not hold and a word that is not a mark are refused; a marks file that cannot be read is left "
      "exactly as it is",
      lambda: _fm_res[:9] == [True, True, False, False, False, False, False, False, False]
      and sorted(_fm_res[9]) == ["M33 S50 Pro Starfront.jpg", "sub/print-ready-final.tif"]
      and [r.returncode for r in _fm4] == [1, 1, 1] and "is not a picture inside Final Astro Images" in _fm4[0].stderr
      and "has no dataset called" in _fm4[1].stderr and "is not a mark" in _fm4[2].stderr
      and _fm5.returncode == 1 and "could not be read" in _fm5.stderr and _fm5_text == '{"datasets": {broken',
      json.dumps(_fm_res) + "".join(r.stderr[-150:] for r in _fm4) + _fm5.stderr[-200:])
shutil.rmtree(FM.root, ignore_errors=True)

print("\n── Chain RV: what the app says is true (1.16.0, after the review of 5 Dec 2026) ──")
RVX = teh.Env("RVX", asiair=False, seestar=False)
os.makedirs(RVX.state, exist_ok=True)
def rvx_row(n, **kw):
    fn = f"Light_M 27_10.0s_20260902-22{n:02d}00.fit"
    return {"filename": fn, "target": "M 27", "displayName": "M 27 - Dumbbell Nebula", "night": "2026-09-02", "sourceType": "sub",
            "exposureSeconds": 10.0, "size": 4, "sha256": hashlib.sha256(fn.encode()).hexdigest(), "device": "seestar",
            "camera": "ZWO Seestar S30 Pro", "scope": "Seestar S30 Pro", "dest": os.path.join(RVX.sdest30, "gone", "M 27_sub Day 1"), **kw}
os.makedirs(os.path.join(RVX.sdest30, "kept"), exist_ok=True)          # the import folder is there and not empty: a missing folder in it is 'gone'
with open(os.path.join(RVX.sdest30, "kept", "x.txt"), "w") as f:
    f.write("x")
with open(os.path.join(RVX.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "calibration": {}, "lastReportAt": "2026-11-16T092555", "lastScanAt": "2026-11-16T091000",
               "history": [{"ts": "2026-11-16T092555", "type": "report"}],
               "files": {
        "a": rvx_row(1, origin="import", verifiedAtImport=True, clearedFromCamera=True, archiveLocation="S30P\\x\\a.fit"),
        "b": rvx_row(2, origin="import", verifiedAtImport=True, clearedFromCamera=True),
        "c": rvx_row(3, origin="import", verifiedAtImport=True, clearedFromCamera=True, archiveLocation="S30P\\x\\c.fit", archiveVerifiedAt="2026-09-04T03:30:00Z"),
        "d": rvx_row(4, origin="import", verifiedAtImport=True),
        "e": rvx_row(5, origin="baseline"), "f": rvx_row(6, origin="baseline")}}, f)
_rv = probe(RVX.env, "st = m.State()\np = m.generate_dashboard(st)\n"
                     "print(json.dumps({'parts': m.copies_here_parts(st), 'pair': m.copies_here(st), 'sum': m.status_summary(st),"
                     " 'dash': open(p, encoding='utf-8').read(), 'words': [m._stamp_words('2026-11-16T092555'), m._stamp_words('2026-11-16T09:25:55+00:00'), m._stamp_words('soon')]}))\n")
_rv_data = json.loads(re.search(r"const DATA\s*=\s*(\{.*?\});?\n", _rv["dash"], re.S).group(1)) if re.search(r"const DATA\s*=\s*(\{.*?\});?\n", _rv["dash"], re.S) else {}
check("RV the frames no longer on this computer and not yet verified on the archive are told apart: sent to the "
      "archive and waiting for its check, or never sent; the status line says what was looked at ('not on the Mac and "
      "not yet verified on the archive', never 'not found … on the archive': the archive is not read for it)",
      lambda: _rv["parts"] == [0, 2, 1] and _rv["pair"] == [0, 2] and _rv["sum"]["notFound"] == 2 and _rv["sum"]["notFoundSent"] == 1
      and _rv["sum"]["text"] == "Everything on the Mac is safe · 2 frames not on the Mac and not yet verified on the archive",
      json.dumps({k: _rv.get(k) for k in ("parts", "pair", "sum")}))
check("RV the Ledger says times one way ('16 Nov 2026, 09:25', never the raw stamp '2026-11-16T092555' or a cut one), "
      "has two honest percentages over the frames this importer copied (checked at import 100%, verified on the archive "
      "25%; the two old baseline rows no longer pull them down), and its status column is 'Camera and backup status' "
      "with a note that 'Cleared from camera' is not a backup verdict",
      lambda: _rv["words"] == ["16 Nov 2026, 09:25", "16 Nov 2026, 09:25", "soon"]
      and _rv_data["totals"]["verifiedPct"] == 100 and _rv_data["totals"]["archivePct"] == 25
      and not re.search(r"\d{4}-\d\d-\d\dT\d{6}", json.dumps(_rv_data.get("events")))
      and "Checked at import" in _rv["dash"] and "Verified on the archive" in _rv["dash"] and '"Verified",' not in _rv["dash"]
      and "<th>Camera and backup status</th>" in _rv["dash"] and "it is not a backup verdict" in _rv["dash"]
      and "whenWords(DATA.generatedAt)" in _rv["dash"] and "whenWords(DATA.lastReportAt)" in _rv["dash"],
      json.dumps([_rv["words"], _rv_data.get("totals"), _rv_data.get("events")])[:600])
shutil.rmtree(RVX.root, ignore_errors=True)

print("\n── Chain R14: the outside review of 14 Dec 2026 (1.19.3): the lock, un-baselining, the clean-up report, harvest roots ──")
R14 = teh.Env("R14", asiair=False, seestar=True)
# H3 — un-baselining keeps the row (rule 4): out of `files`, whole in `unbaselined`
os.makedirs(R14.state, exist_ok=True)
_r14_rows = {"MyWorks/M 31_sub/a.fit": {"target": "M 31", "origin": "baseline", "filename": "a.fit", "size": 5,
                                         "device": "seestar"},
             "MyWorks/M 31_sub/b.fit": {"target": "M 31", "origin": "baseline", "filename": "b.fit", "size": 5,
                                         "verifiedAtImport": True, "device": "seestar"}}
with open(os.path.join(R14.state, "ledger.json"), "w") as f:
    json.dump({"version": 1, "files": _r14_rows, "calibration": {}}, f)
r = R14.run("--unbaseline", "M 31")
_r14 = R14.ledger()
check("H3r --unbaseline takes the unverified baseline row out of `files` and keeps it, whole and dated, in `unbaselined`",
      list(_r14["files"]) == ["MyWorks/M 31_sub/b.fit"]
      and {k: v for k, v in _r14.get("unbaselined", {}).get("MyWorks/M 31_sub/a.fit", {}).items() if k != "unbaselinedAt"}
      == _r14_rows["MyWorks/M 31_sub/a.fit"]
      and _r14["unbaselined"]["MyWorks/M 31_sub/a.fit"].get("unbaselinedAt"), (r.stdout + r.stderr)[-300:] + json.dumps(_r14)[:400])
# H4 — a lock just created and not yet written is busy, not stale; a job never removes another job's lock
_r14l = probe(R14.env,
    "import time\n"
    "os.makedirs(m.STATE_DIR, exist_ok=True)\n"
    "open(m.LOCK_PATH, 'w').close()\n"                                  # created this instant, nothing in it yet
    "fresh = m.acquire_lock('ship')\n"
    "still = os.path.isfile(m.LOCK_PATH)\n"
    "old = time.time() - 600; os.utime(m.LOCK_PATH, (old, old))\n"      # unreadable for ten minutes: a leftover
    "stale = m.acquire_lock('ship')\n"
    "mine = json.load(open(m.LOCK_PATH))['pid'] == os.getpid()\n"
    "m.release_lock(); gone = not os.path.exists(m.LOCK_PATH)\n"
    "json.dump({'pid': 1, 'started': m.now_stamp(), 'what': 'import'}, open(m.LOCK_PATH, 'w'))\n"   # another job's
    "m.release_lock(); kept = os.path.isfile(m.LOCK_PATH)\n"
    "print(json.dumps({'fresh': fresh, 'still': still, 'stale': stale, 'mine': mine, 'gone': gone, 'kept': kept}))\n")
check("H4r an empty lock made this instant is 'starting', not stale (refused, left in place); one unreadable for "
      "ten minutes is cleared; a job removes its own lock and never another job's",
      lambda: _r14l == {"fresh": False, "still": True, "stale": True, "mine": True, "gone": True, "kept": True},
      json.dumps(_r14l))
# H10 — a frame that is there and cannot be read is not 'gone': it blocks the clean-up report
_r14h = probe(R14.env,
    "day = os.path.join(m.TEST_ROOT, 'dest', 'Seestar S30 Pro', 'M 31', 'Day 1'); os.makedirs(day)\n"
    "[open(os.path.join(day, n), 'wb').write(b'x' * 100) for n in ('a.fit', 'b.fit')]\n"
    "ok = {'archiveLocation': 'x', 'archiveVerifiedAt': '2026-12-01'}\n"
    "rows = lambda v: [dict(ok, dest=day, filename='a.fit', size=100), dict(ok if v else {}, dest=day, filename='b.fit', size=100)]\n"
    "rep = lambda v: m._harvest_cleanup_report(os.path.dirname(day), rows(v), True, {'status': 'done'})\n"
    "clean = rep(True)\n"
    "real = os.path.getsize\n"
    "def denied(p):\n"
    "    if os.path.basename(str(p)) == 'b.fit': raise PermissionError(13, 'Access is denied', p)\n"
    "    return real(p)\n"
    "os.path.getsize = denied\n"
    "print(json.dumps({'clean': clean, 'v': rep(True), 'nv': rep(False)}))\n")
check("H10r a frame that cannot be read (verified or not) blocks 'would clear' and is counted; a readable folder still clears",
      lambda: _r14h["clean"]["wouldClear"] is True and _r14h["clean"]["subsUnreadable"] == 0
      and all(_r14h[k]["wouldClear"] is False and _r14h[k]["subsUnreadable"] == 1
              and any("could not be read" in b for b in _r14h[k]["blockedBy"]) for k in ("v", "nv")),
      json.dumps(_r14h)[:600])
# M3 — a hand root set INSIDE a landing folder (or the archive) is refused, and said
_r14in = os.path.join(R14.sdest30, "M 13"); os.makedirs(os.path.join(_r14in, "M 13_sub Day 1"))
_r14arch = os.path.join(R14.archive, "S50P"); os.makedirs(os.path.join(_r14arch, "M 42"))
_r14out = os.path.join(R14.root, "handmade"); os.makedirs(os.path.join(_r14out, "Giraffe"))
_r14m = probe(dict(R14.env, ASTRO_HARVEST_ROOTS=";".join([_r14in, _r14arch, _r14out])),
    "probs = []\n"
    "found = [os.path.basename(p) for r, p in m.harvest_project_folders(probs) if r is None]\n"
    "print(json.dumps({'found': found, 'problems': probs}))\n")
check("M3r a hand root inside a landing folder or the archive is not looked at (and said); one beside them still is",
      lambda: _r14m["found"] == ["Giraffe"] and sum("or inside one: not looked at" in x for x in _r14m["problems"]) == 2,
      json.dumps(_r14m)[:600])

# ── the harvest findings (M1, M2, M6), each from a small harvest run in a child ──
_R14_HX = (
    "import hashlib, time, shutil\n"
    "R = m.TEST_ROOT; FIN = os.path.join(R, 'finals'); HAND = os.path.join(R, 'pdrive')\n"
    "SFDEST = m.SEESTAR_DEST_S50PRO_STARFRONT; OLD = time.time() - 3 * 86400\n"
    "SF = ('ZWO Seestar S50 Pro (Starfront)', 'Seestar S50 Pro (Starfront)'); S30 = ('ZWO Seestar S30 Pro', 'Seestar S30 Pro')\n"
    "def final(path, data):\n"
    "    os.makedirs(os.path.dirname(path), exist_ok=True)\n"
    "    open(path, 'wb').write(data); os.utime(path, (OLD, OLD))\n"
    "def frame(folder, name, i, cam, rows, target=None, night='2026-11-05'):\n"
    "    os.makedirs(folder, exist_ok=True)\n"
    "    fn = f\"Light_{name}_30.0s_IRCUT_{night.replace('-', '')}-21{i:04d}.fit\"\n"
    "    data = f'{name}{i}{cam[0]}'.encode() * 10\n"
    "    open(os.path.join(folder, fn), 'wb').write(data)\n"
    "    rows[f'{name}/{cam[1]}/{fn}'] = {'filename': fn, 'target': target or name, 'displayName': target or name,\n"
    "        'night': night, 'sourceType': 'sub', 'exposureSeconds': 30.0, 'size': len(data),\n"
    "        'sha256': hashlib.sha256(data).hexdigest(), 'device': 'seestar', 'camera': cam[0], 'scope': cam[1],\n"
    "        'dest': folder, 'archiveLocation': f'X/{name}/{fn}', 'archiveVerifiedAt': '2026-11-07T04:00:00Z'}\n"
    "def ledger(rows):\n"
    "    os.makedirs(m.STATE_DIR, exist_ok=True)\n"
    "    json.dump({'version': 1, 'calibration': {}, 'files': rows}, open(os.path.join(m.STATE_DIR, 'ledger.json'), 'w'))\n"
    "def brief(r):\n"
    "    return [{'project': e['project'], 'skipped': e.get('skipped'), 'did': [f['did'] for f in e['finals']],\n"
    "             'clear': (e.get('cleanup') or {}).get('wouldClear'), 'blocked': (e.get('cleanup') or {}).get('blockedBy')}\n"
    "            for e in r['projects']]\n"
    "rows = {}\n")
def r14_harvest_env(tag):
    e = teh.Env(tag, asiair=False, seestar=True)
    fin, hand = os.path.join(e.root, "finals"), os.path.join(e.root, "pdrive")
    for d in ("S50 Pro at Starfront", "S30 Pro"):
        os.makedirs(os.path.join(fin, d))
    os.makedirs(hand)
    shutil.copytree(os.path.join(os.path.dirname(SCRIPT), "contract"), os.path.join(e.root, "contract"))
    return dict(e.env, ASTRO_FINALS_DIR=fin, ASTRO_HARVEST_ROOTS=hand,
                ASTRO_CONTRACT_DIR=os.path.join(e.root, "contract"),
                SEESTAR_DEST_S50PRO_STARFRONT=os.path.join(e.root, "dest", "Seestar S50 Pro (Starfront)"))
_r14m1 = probe(r14_harvest_env("R14m1"), _R14_HX +
    "proj = os.path.join(SFDEST, 'LDN 1295')\n"
    "for i in range(2): frame(os.path.join(proj, 'LDN 1295_sub Day 1'), 'LDN 1295', i, SF, rows)\n"
    "final(os.path.join(proj, 'LDN 1295 final.tif'), b'THE REAL PICTURE ' * 100)\n"
    "ledger(rows)\n"
    "one = m.run_harvest_finals(m.State())\n"
    "dst = os.path.join(FIN, 'S50 Pro at Starfront', 'LDN 1295', 'LDN 1295 final.tif')\n"
    "st = os.stat(dst); b = bytearray(open(dst, 'rb').read()); b[5:9] = b'ROT!'\n"
    "open(dst, 'r+b').write(bytes(b)); os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))\n"      # same size, same date
    "two = m.run_harvest_finals(m.State())\n"
    "sys.stdout.flush(); print(); print(json.dumps({'one': brief(one), 'two': brief(two), 'twoOk': two['ok'], 'read': two['bytesRead']}))\n")
check("M1r a copy in Final Astro Images that rots (same size, same date) is no longer vouched for by the remembered "
      "hash: before a project is called clear its finals and their copies are read in that run, the damaged one "
      "blocks 'would clear' and the run says so; the clean first run still clears",
      lambda: _r14m1["one"][0]["clear"] is True and _r14m1["two"][0]["clear"] is False
      and any("did not read the same" in b for b in _r14m1["two"][0]["blocked"]) and _r14m1["twoOk"] is False
      and _r14m1["read"] > 0, json.dumps(_r14m1)[:900])
_r14m2e = r14_harvest_env("R14m2")
_r14m2 = probe(_r14m2e, _R14_HX +
    "g = os.path.join(HAND, 'Giraffe')\n"         # by hand: 3 Starfront frames sort first, then 40 S30 Pro frames
    "for i in range(3): frame(g, 'AAA Giraffe', i, SF, rows, target='LDN 1295')\n"
    "for i in range(40): frame(os.path.join(g, 'lights'), 'LDN 1295', i, S30, rows)\n"
    "final(os.path.join(g, 'Giraffe_Nebula_Final_V1.jpg'), b'the giraffe, mostly S30 Pro data')\n"
    "ledger(rows)\n"
    "r = m.run_harvest_finals(m.State())\n"
    "sys.stdout.flush(); print(); print(json.dumps({'r': brief(r), 'copied': r['copied'],\n"
    "    'fin': sorted(fn for _d, _s, fns in os.walk(FIN) for fn in fns)}))\n")
check("M2r a hand-made folder with frames of two telescopes is left alone whichever frames sort first (every "
      "frame's ledger rows are looked at, by name and size, before any is hashed): nothing is copied",
      lambda: "more than one telescope" in (_r14m2["r"][0]["skipped"] or "") and _r14m2["copied"] == 0
      and _r14m2["fin"] == [], json.dumps(_r14m2)[:700])
_r14m6 = probe(r14_harvest_env("R14m6"), _R14_HX +
    "proj = os.path.join(SFDEST, 'M 31')\n"       # one landing folder, two objects: M 31 finished, M 33 not
    "for i in range(3): frame(os.path.join(proj, 'M 31_sub Day 1'), 'M 31', i, SF, rows)\n"
    "for i in range(2): frame(os.path.join(proj, 'M 31_sub Day 2'), 'M 33', i, SF, rows, night='2026-11-06')\n"
    "final(os.path.join(proj, 'M 31 final.jpg'), b'andromeda, finished')\n"
    "ledger(rows)\n"
    "r = m.run_harvest_finals(m.State())\n"
    "sys.stdout.flush(); print(); print(json.dumps({'r': brief(r)}))\n")
check("M6r a folder holding a finished object's frames AND another object's is not 'would clear': the other "
      "object's state blocks it, by name",
      lambda: _r14m6["r"][0]["did"] == ["copied"] and _r14m6["r"][0]["clear"] is False
      and any("M 33" in b and "not Done" in b for b in _r14m6["r"][0]["blocked"]), json.dumps(_r14m6)[:700])
# M7 — a wide-field frame whose header disagrees with the guess: a taken name gets a free one; a move that
# fails leaves the frame unrecorded (flagged for the pull's problems), never recorded under the guess
_r14m7 = probe(R14.env,
    "base = os.path.join(m.TEST_ROOT, 'wf'); a, b = os.path.join(base, 'A'), os.path.join(base, 'B')\n"
    "os.makedirs(a); os.makedirs(b)\n"
    "m.STARFRONT_SHARE = os.path.join(m.TEST_ROOT, 'no-share'); m.STARFRONT_ROOF_SHARE = ''\n"
    "m.sf_read_header = lambda p: {'OBJECT': 'NGC 2182', 'WIDECAM': 1, 'EXPTIME': 10.0}\n"
    "def place(t, obj): t.update(destDir=b, dst=os.path.join(b, t['filename']), pairedDso=obj)\n"
    "def item(n):\n"
    "    open(os.path.join(a, n), 'wb').write(b'frame ' + n.encode())\n"
    "    return {'filename': n, 'rel': 'MyWorks/MilkyWay_sub/' + n, 'dst': os.path.join(a, n), 'destDir': a,\n"
    "            'pairedDso': 'M 33', 'pairedBy': 'time'}\n"
    "open(os.path.join(b, 'x.fit'), 'wb').write(b'already here')\n"
    "one = item('x.fit'); m.sf_wide_confirm(one, {'place': place})\n"
    "real = m._sf_local_move\n"
    "def broken(s, d): raise PermissionError(13, 'Access is denied', d)\n"
    "m._sf_local_move = broken\n"
    "two = item('y.fit'); m.sf_wide_confirm(two, {'place': place})\n"
    "print(json.dumps({'one': {k: one.get(k) for k in ('filename', 'cameraFilename', 'pairedDso', 'pairedBy', 'wideMoveFailed')},\n"
    "    'kept': open(os.path.join(b, 'x.fit'), 'rb').read().decode(), 'b': sorted(os.listdir(b)), 'a': sorted(os.listdir(a)),\n"
    "    'two': {k: two.get(k) for k in ('filename', 'pairedDso', 'wideMoveFailed')}}))\n")
check("M7r a wide-field frame whose header names another target: with its name taken there it goes beside that "
      "file under a free name (the file there untouched); when the move fails it is flagged so the pull does not "
      "record it under the guessed target",
      lambda: _r14m7["one"]["filename"] == "x__r2.fit" and _r14m7["one"]["cameraFilename"] == "x.fit"
      and _r14m7["one"]["pairedDso"] == "NGC 2182" and not _r14m7["one"]["wideMoveFailed"]
      and _r14m7["kept"] == "already here" and _r14m7["b"] == ["x.fit", "x__r2.fit"] and _r14m7["a"] == ["y.fit"]
      and "could not be moved" in (_r14m7["two"]["wideMoveFailed"] or "") and _r14m7["two"]["pairedDso"] == "M 33",
      json.dumps(_r14m7)[:800])
# M8 — subs with no exposure known make the hours a lower bound, flagged; hours with no night are in the total
_r14m8 = probe(R14.env,
    "files, inv = {}, {}\n"
    "def sub(n, exp, night):\n"
    "    rel = f'MyWorks/M 81_sub/{n}.fit'; files[rel] = (100, 1, 'M 81', 'subs')\n"
    "    inv[rel] = {'exp': exp, 'night': night, 'stamp': n, 'filter': 'IRCUT'}\n"
    "sub('a', 3600.0, '2026-11-04'); sub('b', 3600.0, '2026-11-04'); sub('c', None, '2026-11-05'); sub('d', 3600.0, None)\n"
    "p = m.sf_build_projects(files, inv, {}, m.load_contract(), {}, m.STARFRONT_TZ, '2026-11-06', {})[0]\n"
    "files2 = {k: v for k, v in files.items() if not k.endswith('c.fit')}\n"
    "q = m.sf_build_projects(files2, inv, {}, m.load_contract(), {}, m.STARFRONT_TZ, '2026-11-06', {})[0]\n"
    "print(json.dumps({k: [p.get(k), q.get(k)] for k in ('hours', 'flags', 'subsWithoutExposure', 'subsWithoutNight', 'flagNotes')}))\n")
check("M8r a sub with no exposure known flags the project 'hours-incomplete' (with the count, in words) and a sub "
      "with an exposure and no night is in the total; with every exposure known there is no flag",
      lambda: _r14m8["hours"] == [3.0, 3.0] and "hours-incomplete" in _r14m8["flags"][0]
      and "hours-incomplete" not in _r14m8["flags"][1] and _r14m8["subsWithoutExposure"] == [1, 0]
      and _r14m8["subsWithoutNight"] == [1, 1] and "1 of its 4 subs" in _r14m8["flagNotes"][0]["hours-incomplete"],
      json.dumps(_r14m8)[:700])
# M9 — Recent pulls: the second read is 'done' only when every file read was proven
_r14m9 = probe(R14.env,
    "os.makedirs(m.STATE_DIR, exist_ok=True)\n"
    "rows = [{'project': 'A', 'at': '2026-12-01T10:00:00Z', 'sourceCheck': {'files': 6, 'proven': 0}},\n"
    "        {'project': 'B', 'at': '2026-12-01T11:00:00Z', 'sourceCheck': {'files': 6, 'proven': 6}},\n"
    "        {'project': 'C', 'at': '2026-12-01T12:00:00Z', 'sourceCheck': None, 'sourceCheckLater': True}]\n"
    "open(m.sf_state_path(m.SF_PULLS_LOG), 'w').write(''.join(json.dumps(r) + chr(10) for r in rows))\n"
    "print(json.dumps({q['project']: [q['check'], q.get('checkProven'), q.get('checkFiles')] for q in m.starfront_page_doc()['pulls']}))\n")
check("M9r Recent pulls says 'done' for a second read only when every file read was proven; one that proved "
      "nothing is 'unproven' with its numbers (0 of 6); 'later' is unchanged",
      lambda: _r14m9 == {"A": ["unproven", 0, 6], "B": ["done", 6, 6], "C": ["later", None, None]},
      json.dumps(_r14m9)[:500])
check("M9r ...and the panel's page shows that as a warning, not as 'read again from the telescope'",
      lambda: 'q.check==="unproven"' in open(os.path.join(os.path.dirname(SCRIPT), "astro-app.py"), encoding="utf-8").read()
      and "Second read proved" in open(os.path.join(os.path.dirname(SCRIPT), "astro-app.py"), encoding="utf-8").read())
# H9 — the share guard goes by the place, not by its spelling
_r14h9 = probe(R14.env,
    "share = os.path.join(m.TEST_ROOT, 'h9share'); os.makedirs(os.path.join(share, 'MyWorks'))\n"
    "m.STARFRONT_SHARE = share; m.STARFRONT_ROOF_SHARE = ''\n"
    "alias = os.path.join(m.TEST_ROOT, 'Z')\n"
    "try:\n"
    "    os.symlink(share, alias, target_is_directory=True); linked = True\n"
    "except (OSError, NotImplementedError, AttributeError):\n"
    "    linked = False\n"
    "def tried(p):\n"
    "    try:\n"
    "        m.sf_guard_write(p); return 'allowed'\n"
    "    except m.StarfrontRefused:\n"
    "        return 'refused'\n"
    "home = os.path.join(m.TEST_ROOT, 'dest', 'S50P'); os.makedirs(home)\n"
    "print(json.dumps({'linked': linked, 'own': tried(os.path.join(share, 'MyWorks', 'x.fit')),\n"
    "    'alias': tried(os.path.join(alias, 'MyWorks', 'x.fit')) if linked else 'refused',\n"
    "    'aliasNew': tried(os.path.join(alias, 'New folder', 'deep', 'x.fit')) if linked else 'refused',\n"
    "    'home': tried(os.path.join(home, 'M 31', 'x.fit'))}))\n")
if _r14h9.get("linked") is False:
    skip("H9r the share under another name is refused (this computer cannot make a folder link)")
else:
    check("H9r the telescope's share reached under another name (a link standing in for a mapped drive) is refused "
          "like the share itself, a folder not yet made under it too; this computer's own folder is still allowed",
          lambda: _r14h9 == {"linked": True, "own": "refused", "alias": "refused", "aliasNew": "refused", "home": "allowed"},
          json.dumps(_r14h9)[:500])

summary()
sys.exit(1 if FAIL else 0)
