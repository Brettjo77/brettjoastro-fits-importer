#!/usr/bin/env python3
"""
BrettjoAstro FITS Importer — Control Panel (the app)
==============================================================================
One obvious surface replacing every popup: scan the camera, tick targets,
import with live progress, answer naming/flats questions inline, see the
report and dashboard, eject. Runs the PROVEN import engine in-process
(~/bin/astro-import.py) — this file is presentation only.

Serves http://127.0.0.1:8765 (localhost only). Start:
    python3 ~/bin/astro-app.py            # opens your browser
    python3 ~/bin/astro-app.py --no-browser
Tip: in Safari, File → Add to Dock turns the panel into a Dock app with its
own window. The watcher opens/focuses the panel when the camera is plugged in.
==============================================================================
"""

import argparse
import contextlib
import io
import hashlib
import importlib.util
import inspect
import json
import os
import re
import secrets
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENGINE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "astro-import.py")

# ── Load the engine as a module ──────────────────────────────────────────────
_spec = importlib.util.spec_from_file_location("asiair_engine", ENGINE_PATH)
eng = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eng)
APP_VERSION = eng.VERSION        # one version for engine, panel and platform


# ═══════════════════════════════════════════════════════════════════════════
# Shared app state
# ═══════════════════════════════════════════════════════════════════════════

class App:
    def __init__(self):
        self.oplock = threading.Lock()        # one engine operation at a time
        self.loglock = threading.Lock()
        self.log = deque(maxlen=1200)         # captured engine output lines
        self.status = "idle"                  # idle | scanning | importing | reporting | ejecting
        self.phase = None                     # from engine emit()
        self.scan = None                      # last scan summary (JSON-safe)
        self.scanned_at = None
        self.question = None                  # {id, kind, prompt, default}
        self._answer = None
        self._answer_evt = threading.Event()
        self._qlock = threading.Lock()
        self._qid = 0
        self.last_result = None               # human summary of last op
        self.last_done = None                 # completion banner payload
        self.report_text = None

    # ── log capture ──────────────────────────────────────────────────────
    def write(self, text):                    # file-like for redirect_stdout
        if not text:
            return
        with self.loglock:
            for piece in text.replace("\r", "\n").split("\n"):
                piece = piece.rstrip()
                if not piece:
                    continue
                # ANY progress line overwrites the previous line of the same
                # label — matched by shape, not by a hardcoded label list
                # (the "319 stacked JPEG bars" incident, 2026-09-05)
                m = re.match(r"^(.*?) \[[█░]+\] \d+/\d+ \(\d+%\)$", piece.lstrip())
                if m and self.log and \
                        self.log[-1].lstrip().startswith(m.group(1) + " ["):
                    self.log.pop()
                self.log.append(piece)

    def flush(self):
        pass

    def logline(self, s):
        self.write(s + "\n")

    # ── engine hooks ─────────────────────────────────────────────────────
    def on_event(self, ev):
        self.phase = ev

    def on_prompt(self, q):
        with self._qlock:
            self._qid += 1
            self._answer = None
            self._answer_evt.clear()        # before the card is visible
            self.question = {"id": self._qid, "kind": q.get("kind", "confirm"),
                             "prompt": q.get("prompt", ""),
                             "default": q.get("default", ""),
                             "expect": q.get("expect", "")}
            my_id = self._qid
        got = self._answer_evt.wait(timeout=3600)
        with self._qlock:
            ans = self._answer if got else None
            if self.question is not None and self.question.get("id") == my_id:
                self.question = None
            self._answer = None
        return ans

    def answer(self, value, qid=None):
        """Accept an answer only for the question that is actually pending —
        a stale click must never resolve a later, more dangerous prompt
        (e.g. a flats answer landing on the delete-from-camera card). The
        FIRST answer wins: the card is withdrawn as it is answered, so a
        second click (or a second tab) cannot overwrite a typed DISCARD with
        something else, or vice versa (1.4.2)."""
        with self._qlock:
            q = self.question
            if q is None:
                return False
            if qid is not None and str(qid) != str(q.get("id")):
                return False
            self._answer = value
            self.question = None
            self._answer_evt.set()
            return True

    # ── engine operations (each runs in a worker thread) ────────────────
    @staticmethod
    def _else(t):
        """What the other computer already holds of this row (1.7.1): frames
        it verified, of which verified on the archive, and who it is."""
        els = t.get("elsewhere") or []
        return {"elsewhere": len(els), "elsewhereBytes": t.get("elsewhere_bytes") or 0,
                "elsewhereArchived": t.get("elsewhere_archived") or 0,
                "elsewhereMachine": App._other_name(t.get("elsewhere_machine")),
                # frames of this row this computer's own ledger holds (ASIAir rows,
                # engines that say it); None from an older engine
                "importedHere": t.get("imported_here"),
                "otherSkip": bool(t.get("other_skip"))}

    @staticmethod
    def _other_name(name):
        """The other computer's name as the engine's record gives it, or the
        side's name (PC / Mac) when the record doesn't say (1.7.1 review)."""
        if isinstance(name, str) and name and name != "the other computer":
            return name
        return App._sides()["there"]

    @staticmethod
    def _other_all(t, unproven):
        """Every file this computer can't prove is one the other computer
        verified (1.7.1): judged by names, where the SAFE gate's list is."""
        els = {f.get("filename") for f in (t.get("elsewhere") or [])}
        if not els or t.get("new") or t.get("new_stacks") or t.get("new_jpgs"):
            return False
        names = unproven if isinstance(unproven, (list, set, tuple)) else None
        if names is None:
            return True
        return all(os.path.basename(str(u)) in els for u in names)

    def _pending_names(self):
        """1.7.5: the targets with new frames on the camera, display names,
        biggest first, for the Observatory's 'still on the camera' line."""
        ts = [t for t in (self.scan or {}).get("targets") or [] if t.get("new") and not t.get("skipped")]
        return [str(t.get("display") or t.get("name") or "") for t in sorted(ts, key=lambda t: -int(t.get("new") or 0))]

    @staticmethod
    def _plan_scope(dest_plan):
        """Phase 2 (PHASE2-CONTRACT, pendingImport.scope): the scope the
        ASIAir's new frames are for — the first ASIAir entry of the dest
        plan, whose `scope` the scan read from the incoming frames' FOCALLEN
        (a Seestar entry is its own scope and never counts here); None when
        the plan has no ASIAir entry or couldn't tell."""
        for e in dest_plan or []:
            if isinstance(e, dict) and e.get("device") == "asiair":
                sc = e.get("scope")
                return sc if isinstance(sc, str) and sc else None
        return None

    @staticmethod
    def _summary_extras(scan):
        """The keywords for save_scan_summary beyond 1.7.5's that THIS engine
        takes: `scope` (phase 2) from the scan's dest plan. Read from the
        function's signature, so a panel beside an older engine passes
        nothing new and never crashes on it."""
        try:
            takes = inspect.signature(eng.save_scan_summary).parameters
        except (TypeError, ValueError):
            return {}
        out = {}
        if "scope" in takes:
            out["scope"] = App._plan_scope((scan or {}).get("destPlan"))
        return out

    @staticmethod
    def _sides():
        """This computer's name and the other's, as the engine labels them."""
        here, there = eng.ship_sides()
        return {"here": eng.MACHINE_LABEL, "hereSide": here,
                "there": "PC" if there == "pc" else "Mac", "thereSide": there}

    def _camera_ok(self):
        eng.refresh_camera_volumes()
        if os.path.isdir(eng.ASIAIR_VOLUME) or eng.seestar_volume():
            self._no_cam_warned = False
            return True
        if not getattr(self, "_no_cam_warned", False):
            self.logline("⚠ No camera connected — plug in the ASIAir or the Seestar first.")
            self._no_cam_warned = True
        self.last_result = "No camera connected."
        return False

    def _state_to_write(self):
        """eng.State() for an operation that writes, or None when a newer
        importer wrote the ledger: refused before anything is copied or
        deleted, not only at the save (U3, like the CLI). Says so."""
        state = eng.State()
        if state.ledger_too_new():            # its message goes to the log
            self.last_result = ("This ledger was written by a newer version of the "
                                "importer. Update this copy first; nothing was done.")
            return None
        return state

    @staticmethod
    def _lock_holder():
        """What holds the engine lock: import / ship / panel / discard (U6);
        "import" for a pre-1.5.3 lock, or one gone just now."""
        try:
            with open(eng.LOCK_PATH, encoding="utf-8") as f:
                what = json.load(f).get("what")
        except (OSError, ValueError, AttributeError):
            what = None
        return what if isinstance(what, str) and what else "import"

    def _run(self, label, fn, need_camera=True):
        if need_camera and not self._camera_ok():
            return False
        if not self.oplock.acquire(blocking=False):
            # A job in its last instant has already said "idle" and is about to
            # let go of the lock: wait for that rather than answer "busy (idle)"
            # (1.10.1; the panel suite caught it once on 16 Nov 2026).
            if not (self.status == "idle" and self.oplock.acquire(timeout=2)):
                # the answer says why (and the banner, next poll), instead of a
                # silent False that left the button looking pressed (1.7.1 review)
                self.last_result = (f"The importer is busy ({self.status}); try again when it "
                                    f"has finished.")
                return False
        # status flips BEFORE the request returns, so a poll right after
        # "started" can never read the previous op's idle (T6)
        self.status = label
        if label != "scanning":
            self.last_done = None   # banner survives rescans, not new ops
            self.last_result = ""   # never show the previous op's verdict (S10)
        def work():
            eng.PROMPT_FN = self.on_prompt
            eng.EVENT_FN = self.on_event
            got_lock = False
            try:
                with contextlib.redirect_stdout(self), contextlib.redirect_stderr(self):
                    if label in ("importing", "reporting", "discarding", "clearing",
                                 "saving"):
                        # The report saves the ledger too — saving over a
                        # running CLI import would drop its entries, so both
                        # take the same engine lock.
                        got_lock = eng.acquire_lock(what="panel")
                        if not got_lock:
                            holder = self._lock_holder()   # the engine's own words (U6)
                            self.last_result = (
                                eng.lock_busy_text(holder)
                                + (" (perhaps in Terminal)" if holder == "import" else "")
                                + ". Let it finish, then try again.")
                            return
                    fn()
            except eng.ConfigRefused as e:
                # 1.12.0: the settings file cannot be read (or a set-up guard said no):
                # only this job stops, and the banner says why in the engine's words
                self.last_result = f"{label} did not start. {e.why}"
            except eng.FitsUnavailable as e:
                # astropy would not load: only this job stops, and the panel
                # stays up. The engine said why in the log, once; the banner
                # says it after every job, adding no red lines (1.5.4). In the
                # app (frozen) there is no pip command and no panel to restart
                if getattr(sys, "frozen", False):
                    fix = "Reinstall FITs Importer App, then restart the app."
                else:
                    fix = "Install or repair it (the log shows the command), then restart the panel."
                self.last_result = f"{label} failed: astropy could not be loaded ({e.why}). {fix}"
            except SystemExit as e:
                # the engine ended the job the CLI way. Uncaught, that ends
                # this thread silently with an empty banner (1.5.4)
                code = 0 if e.code is None else e.code
                why = code if isinstance(code, str) else f"exit code {code}"
                self.logline(f"✗ {label} stopped by the engine ({why})")
                self.last_result = f"{label} failed: the engine stopped it ({why}). The log says why."
            except Exception as e:
                self.logline(f"✗ {label} failed: {e}")
                self.last_result = f"{label} failed: {e}"
                if "Operation not permitted" in str(e) and sys.platform == "darwin":
                    real = os.path.realpath(sys.executable)
                    app = (real.split("/Contents/MacOS/")[0]
                           if "/Contents/MacOS/" in real else real)
                    fm = re.match(r"(.*?\.framework/Versions/[^/]+)/", real)
                    if fm:  # framework python → its draggable Python.app sibling
                        cand = os.path.join(fm.group(1), "Resources", "Python.app")
                        if os.path.isdir(cand):
                            app = cand
                    # narrowest grant first: the importer's own app wrapper,
                    # not the whole Python (review V6)
                    wrapper = os.path.expanduser("~/Applications/BrettjoAstro FITS Importer.app")
                    if os.path.isdir(wrapper):
                        app = wrapper
                    self.logline("▸ macOS is blocking disk access for this panel "
                                 "process. Permanent fix: System Settings → Privacy "
                                 f"& Security → Full Disk Access → add: {app} "
                                 "(drag it in from Finder), then restart the panel. "
                                 "Quick fix: relaunch the panel from Terminal.")
            finally:
                if got_lock:
                    eng.release_lock()
                # no question can reach a card once the operation is over: the
                # engine falls back to its safe defaults (1.7.1 review)
                eng.PROMPT_FN = None
                eng.EVENT_FN = None
                self.phase = None
                self.status = "idle"
                self.oplock.release()
                STATUS.refresh()          # the status line, after every operation (U9)
                DASH.refresh()            # ...and the Dashboard, when the ledger changed
        threading.Thread(target=work, daemon=True).start()
        return True

    def do_scan(self):
        STAMP = re.compile(r"20\d{6}-\d{6}")

        def last_stamp(files):
            # newest capture stamp in a file list — lexicographic == chronological
            best = ""
            for f in files:
                m = STAMP.search(f.get("filename", ""))
                if m and m.group(0) > best:
                    best = m.group(0)
            return best

        def fn():
            state = eng.State()
            targets, disks = [], []
            scan_a = None
            scope_by_target = {}
            if state.has_ledger():
                for e in state.ledger["files"].values():
                    t = e.get("target")
                    if e.get("scope") and t and t not in scope_by_target:
                        scope_by_target[t] = e["scope"]
            cal_frames = 0
            cal_summary = None
            if os.path.isdir(eng.ASIAIR_VOLUME):
                scan = scan_a = eng.scan_camera(state)
                cal_frames = len(scan["calibration"])
                new_sets, in_lib = {}, 0
                for c in scan["calibration"]:
                    if state.has_ledger() and state.cal_entry(c["relpath"]) is not None:
                        in_lib += 1
                        continue
                    key = eng.cal_set_key(c)
                    g = new_sets.setdefault(key, {
                        "setKey": key,
                        "type": c["frame_type"], "count": 0,
                        "exposureSeconds": c.get("exposure_seconds"),
                        "filter": c.get("filter") or "",
                        "rotation": c.get("rotation"),
                        "night": key.rsplit("|", 1)[-1]})
                    g["count"] += 1
                cal_summary = {"total": len(scan["calibration"]), "inLibrary": in_lib,
                               "inOtherLibrary": sum(1 for c in scan["calibration"] if c.get("other")),
                               "otherMachine": (scan.get("other") or {}).get("machine"),
                               "newSets": sorted(new_sets.values(),
                                                 key=lambda g: (g["night"], g["type"]))}
                try:
                    # which sets pair with which target, via the real gates
                    cal_summary["pairings"] = eng.preview_cal_pairings(state, scan)
                except Exception as e:
                    cal_summary["pairings"] = {}
                    self.logline(f"⚠ pairing preview failed: {e}")
                for t in scan["targets"]:
                    targets.append({
                        "otherAll": bool(t.get("elsewhere")) and not t["new"]
                                    and len(t["elsewhere"]) >= len(t["files"]) - sum(
                                        1 for f in t["files"] if state.has_ledger()
                                        and state.is_imported(f["relpath"], f["size"]) == "yes"),
                        "name": t["name"], "device": "asiair",
                        "display": eng.display_name_for(state, t["name"]),
                        "source": t["source_label"], "skipped": t["skipped"],
                        "scope": scope_by_target.get(t["name"]),
                        "files": len(t["files"]), "new": len(t["new"]),
                        "newBytes": t["new_bytes"], "totalBytes": t["total_bytes"],
                        "hours": round(t["integration_s"] / 3600.0, 1),
                        "lastStamp": last_stamp(t["files"]),
                        **self._else(t),
                    })
                if scan["disk"]:
                    disks.append({"label": "ASIAir", **scan["disk"]})
            scan_notes = []
            s = eng.scan_seestar(state)
            if s:
                scope_s = s["camera"].replace("ZWO ", "")
                groups = {g["id"]: g for g in eng.seestar_groups(state, s)}
                _unp = {}            # the SAFE gate's unproven names per group (1.7.1, otherAll)

                def safety(gid):
                    """The pill must say what the SAFE gate says, not what
                    "no new frames" suggests (1.4.3 review B2): unproven files
                    — orphan JPEGs, a failed copy, a baseline-only row — mean
                    NOT backed up, whatever the new-frame count."""
                    g = groups.get(gid)
                    if not g or not state.has_ledger():
                        return "notsafe", 0
                    try:
                        unproven, _b = eng._seestar_unproven_files(
                            state, s["volume"], g["dirs"], exempt_superseded=g["exempt"],
                            camera=s["camera"])
                    except Exception as ex:
                        self.logline(f"⚠ SAFE check failed for {g['display']}: {ex}")
                        return "notsafe", 0
                    _unp[gid] = list(unproven)
                    return ("safe" if not unproven else "notsafe"), len(unproven)

                for t in s["targets"]:
                    # a target with only new stacks (sub saving off) or only
                    # new JPEG riders (catch-up) is still importable work —
                    # and stacks + JPEGs together count together
                    n_new = (len(t["new"])
                             or (len(t.get("new_stacks") or [])
                                 + len(t.get("new_jpgs") or [])))
                    nb = (sum(f["size"] for f in t["new"])
                          or (sum(f["size"] for f in t.get("new_stacks") or [])
                              + sum(f["size"] for f in t.get("new_jpgs") or [])))
                    what, unit = "", "frames"
                    if n_new:
                        try:
                            d = eng.describe_seestar_files(
                                [f["path"] for f in t["new"] + (t.get("new_stacks") or [])])
                            what = d["label"]
                            if not d["subs"] and d["stacks"]:
                                unit = "stack" if d["stacks"] == 1 else "stacks"
                        except Exception as ex:
                            self.logline(f"⚠ could not describe {t['name']}: {ex}")
                    st, nun = safety(t["sub_name"])
                    targets.append({
                        "otherAll": self._other_all(t, _unp.get(t["sub_name"])),
                        "name": t["name"], "device": "seestar", "kind": "target",
                        "display": eng.seestar_display(state, t["project_name"]),
                        "source": "", "skipped": t["skipped"],
                        "scope": scope_s,
                        "files": len(t["files"]) + len(t.get("stacks") or []),
                        "new": n_new,
                        "what": what, "unit": unit,
                        # the camera folder name: unique on the card, so the
                        # discard link can never pick the wrong target (1.4.2)
                        "discardId": t["sub_name"],
                        "safeState": st, "unproven": nun,
                        "clearId": t["sub_name"] if st == "safe" else None,
                        "newBytes": nb,
                        "totalBytes": sum(f["size"] for f in t["files"] + (t.get("stacks") or [])),
                        "hours": None,
                        "lastStamp": last_stamp(t["files"] + t.get("stacks", [])),
                        **self._else(t),
                    })
                # panel sets and mode folders are rows too — also once
                # imported, so they can be cleared (and never just vanish, S11)
                for p in s["panel_sets"]:
                    st, nun = safety(p["pt_name"])
                    targets.append({
                        "otherAll": self._other_all(p, _unp.get(p["pt_name"])),
                        "name": p["mosaic_name"].split("_mosaic")[0],
                        "device": "seestar", "kind": "panels",
                        "display": eng.seestar_display(state, p["mosaic_name"]) + " (panels)",
                        "source": "", "skipped": False,
                        "scope": scope_s,
                        "files": len(p["files"]), "new": len(p["new"]),
                        "discardId": p["pt_name"],
                        "safeState": st, "unproven": nun,
                        "clearId": p["pt_name"] if st == "safe" else None,
                        "newBytes": sum(f["size"] for f in p["new"]),
                        "totalBytes": sum(f["size"] for f in p["files"]),
                        "hours": None,
                        "lastStamp": last_stamp(p["files"]),
                        **self._else(p),
                    })
                for nd in s["non_dso"]:
                    # Mode folders (Solar/Lunar/…) are ordinary tickable
                    # rows now — no more invisible riders on an import
                    st, nun = safety(nd["src_name"])
                    targets.append({
                        "otherAll": self._other_all(nd, _unp.get(nd["src_name"])),
                        "name": nd["dest_name"], "device": "seestar", "kind": "mode",
                        "display": f"{nd['dest_name']} — "
                                   f"{nd['src_name'].replace('_', ' ')}",
                        "source": "", "skipped": False,
                        "scope": scope_s,
                        "files": len(nd["files"]), "new": len(nd["new"]),
                        "discardId": nd["src_name"],
                        "safeState": st, "unproven": nun,
                        "clearId": nd["src_name"] if st == "safe" else None,
                        "newBytes": sum(f["size"] for f in nd["new"]),
                        "totalBytes": sum(f["size"] for f in nd["files"]),
                        "hours": None,
                        "lastStamp": last_stamp(nd["files"]),
                        **self._else(nd),
                    })
                if s["disk"]:
                    disks.append({"label": f"Seestar {s['model']}", **s["disk"]})
                notes = []
                for u in s.get("unhandled", []):
                    notes.append(f"On camera, NOT handled by this tool: "
                                 f"{u['name']} ({u['files']} file(s)) — not "
                                 f"backed up, left untouched")
                for xv in s.get("extra_volumes", []):
                    notes.append(f"Another Seestar is mounted at {xv} — one "
                                 f"camera at a time (this scan: {s['volume']})")
                scan_notes = notes
            try:
                dest_plan = eng.preview_dest_plan(state, scan_a, s or None)
            except Exception as e:
                dest_plan = []
                self.logline(f"⚠ destination preview failed: {e}")
            # badge truth: targets with new frames wear the INCOMING scope,
            # not the oldest ledger entry's (multi-rig targets, 2026-08-12)
            plan_scope = {e["target"]: e["scope"]
                          for e in dest_plan if e.get("scope")}
            for t in targets:
                if t["name"] in plan_scope:
                    t["scope"] = plan_scope[t["name"]]
            self.scan = {
                "targets": targets,
                "newTargets": len([t for t in targets if t["new"] and not t["skipped"]]),
                "newFiles": sum(t["new"] for t in targets if not t["skipped"]),
                "newBytes": sum(t["newBytes"] for t in targets if not t["skipped"]),
                "calFrames": cal_frames,
                "calSummary": cal_summary,
                "destPlan": dest_plan,
                "disks": disks,
                "disk": disks[0] if disks else None,
                "hasLedger": state.has_ledger(),
                "notes": scan_notes,
                # the other computer's record (1.7.1): who, when, how old
                "other": (scan_a or {}).get("other") or (s or {}).get("other"),
                "elsewhereFiles": sum(t["elsewhere"] for t in targets if not t["skipped"]),
                "sides": self._sides(),
            }
            self.labels = getattr(self, "labels", {})
            for t in targets:
                for k in ("discardId", "clearId"):
                    if t.get(k):
                        self.labels[t[k]] = t["display"]
            self.scanned_at = time.strftime("%H:%M:%S")
            try:                                     # 1.7.2: the Observatory's "still on a camera" line
                if scan_a is not None or s:
                        eng.save_scan_summary(self.scan["newFiles"], self.scan["newTargets"],
                                          camera=" + ".join(x for x, ok in (("ASIAir", scan_a is not None), ("Seestar", bool(s))) if ok) or None,
                                          failed_eject=bool(getattr(self, "eject_failed", False)),
                                          elsewhere=self.scan["elsewhereFiles"],
                                          target_names=self._pending_names(),
                                          elsewhere_machine=(self.scan.get("other") or {}).get("machine"),
                                          **self._summary_extras(self.scan))
            except Exception as e:
                self.logline(f"⚠ scan summary not saved: {e}")
            o = self.scan["other"]
            who = self._other_name((o or {}).get("machine"))
            self.logline(f"▸ Scan: {self.scan['newTargets']} target(s) with new frames, "
                         f"{self.scan['newFiles']} files"
                         + (f" · {self.scan['elsewhereFiles']} already backed up by the {who}"
                            if self.scan["elsewhereFiles"] else "")
                         + (f" (its record from {str(o.get('at') or '')[:10]}"
                            f"{', ' + str(int(o['ageHours'] // 24)) + ' day(s) old' if o.get('stale') and o.get('ageHours') else ''})"
                            if o else ""))
            if o is None and not getattr(self, "_no_record_said", False):
                # once per panel run: without the other computer's record, its
                # imports look new here (1.7.1 review)
                self._no_record_said = True
                self.logline(f"▸ The {who}'s record isn't on the archive (or the archive isn't "
                             f"reachable), so anything the {who} imported shows as new here.")
        return self._run("scanning", fn)

    def do_import(self, names, cal_decisions=None):
        t0 = time.time()

        def fn():
            try:
                body()
            finally:
                # fresh counts after ANY import, a failed one too: the old
                # counts and a live Import button never outlive it (1.7.1 review)
                self.scan = None

        def body():
            state = self._state_to_write()
            if state is None:
                return
            if not state.has_ledger():
                if getattr(state, "ledger_corrupt", False):
                    self.logline("✗ ledger.json exists but can't be read — nothing "
                                 "imported. Restore it (python3 ~/bin/astro-import.py "
                                 "--restore-ledger) before importing.")
                    self.last_result = "The ledger can't be read — restore it first."
                    return
                if os.path.isfile(os.path.join(eng.MIRROR_DIR, "ledger.json")):
                    self.logline("⚠ No ledger here, but a mirror copy exists — restore "
                                 "it first (python3 ~/bin/astro-import.py "
                                 "--restore-ledger), or everything would import again.")
                    self.last_result = "Restore the ledger from its mirror first."
                    return
                # First run: back EVERYTHING up. (The baseline — "I already
                # have copies" — stays a deliberate Terminal step, S1.)
                state.new_ledger()
                o = (self.scan or {}).get("other")
                if o:
                    self.logline(f"▸ First import on this {eng.MACHINE_LABEL}: starting a new ledger. "
                                 f"The {self._other_name(o.get('machine'))}'s record from "
                                 f"{str(o.get('at') or '')[:10]} says "
                                 f"what it already holds; the rest counts as new.")
                else:
                    self.logline("▸ First import: starting a new ledger — everything "
                                 "on the camera counts as new.")
            # scan-card checkbox decisions → engine pre-consent map
            eng.CAL_DECISIONS = {
                t: {str(k): bool(v) for k, v in (m or {}).items()}
                for t, m in (cal_decisions or {}).items()
            }
            args = argparse.Namespace(
                dry_run=False, no_checksum=False, loose_cal=False, explain_cal=False,
                all=False, clean_source_previews=False, targets=None, verbose=False)
            sel = set(names) if names else None
            total_t = total_f = 0
            if os.path.isdir(eng.ASIAIR_VOLUME):
                asel = sel
                if sel is not None:
                    known = {t["name"] for t in (self.scan or {}).get("targets", [])
                             if t.get("device") == "asiair"}
                    asel = sel & known if known else sel
                if asel is None or asel:
                    totals = eng.run_import(state, args, only_targets=asel)
                    total_t += totals["targets"]; total_f += totals["files"]
            s = eng.scan_seestar(state)
            if s:
                ssel = sel
                if sel is not None:
                    known = {t["name"] for t in (self.scan or {}).get("targets", [])
                             if t.get("device") == "seestar"}
                    ssel = sel & known if known else sel
                if ssel is None or ssel:
                    state.seestar_seen(s)
                    totals = eng.run_seestar_import(state, s, args, only_targets=ssel)
                    total_t += totals["targets"]; total_f += totals["files"]
            # then straight into the archive when the share is already up,
            # as a Terminal import does (1.7.0); quiet when it isn't, and
            # never asks Finder to connect from here
            shipped = eng.ship_after_import(state, mount_share=False)
            self.last_result = (f"Imported {total_f} frame(s) across {total_t} target(s)"
                                + self._ship_words(shipped))
            dur = int(time.time() - t0)
            self.last_done = {
                "op": "import", "targets": total_t, "frames": total_f,
                "seconds": dur,
                "finishedAt": time.strftime("%H:%M:%S"),
            }
            if total_f:  # a chime for imports finished while you're elsewhere (U5)
                eng.notify(f"{total_f} frame(s) imported and verified across "
                           f"{total_t} target(s).", "FITS Importer — import complete",
                           sound=True)
        return self._run("importing", fn)

    @staticmethod
    def _ship_words(shipped):
        """How the import banner ends, from the ship's REAL result (1.7.1
        review). An engine that reports it (SHIP_AFTER_IMPORT_REPORTS) says
        finished / didn't finish / unreachable / failed; an older one returns
        nothing, and the archive's reachability is the best that can be said."""
        later = " the scheduled ship files them later."
        filed = f", filed into the archive ({eng.ARCHIVE_LABEL})."
        if getattr(eng, "SHIP_AFTER_IMPORT_REPORTS", False):
            if shipped is True:
                return filed
            if shipped is False:
                return "; the ship to the archive didn't finish — see the log;" + later
            if shipped is None:
                return ". The archive isn't reachable from here right now;" + later
            return "; the ship to the archive failed — see the log;" + later
        try:
            ok, _why = eng.archive_check(eng.ARCHIVE_MOUNT, write_test=False)
        except Exception:
            ok = False
        return filed if ok else ". The archive isn't reachable from here right now;" + later

    def do_report(self):
        def fn():
            state = self._state_to_write()
            if state is None:
                return
            text = eng.build_report(state)
            state.save_ledger()
            state.publish_mirror()
            try:
                with open(state.report_path, "w") as f:
                    f.write(text + "\n")
            except OSError:
                pass
            self.report_text = text
            self.report_at = time.time()
            self.last_result = "Report refreshed."
        return self._run("reporting", fn, need_camera=False)

    def do_starfront_scan(self):
        """Scan now (Starfront, phase 1): the engine's --starfront-scan here,
        read only. It lists the Seestar's share over the tunnel, reads headers
        and the roof file and writes starfront-last-scan.json in the state
        folder; nothing on the Seestar is written or deleted. No camera is
        needed; one engine operation at a time (the oplock); its output goes
        to the Activity log like the rebuild's, and a scan the engine stops
        (the tunnel down, the zone missing) is this job's error, never a
        traceback (_run catches SystemExit and Exception)."""
        fn = _starfront_scan_fn()
        if fn is None:
            self.last_result = ("This importer has no Starfront scan yet (--starfront-scan): "
                                "update it first. Nothing was done.")
            return False
        if not _starfront_scan_here():
            self.last_result = ("The Starfront scan runs on the PC (the proof it needs is Windows "
                                "only); the Mac sees Starfront through the PC's record.")
            return False

        def work():
            # 1.13.0: the scan's output also goes into the Starfront jobs' log, which the
            # Starfront page shows live (an engine without it: the Activity log only)
            job_ctx = (eng.console_job("Scan now (from the panel)") if callable(getattr(eng, "console_job", None))
                       else contextlib.nullcontext())
            with job_ctx as job:
                self.logline("▸ Starfront scan: listing the share over the tunnel (read only)")
                try:
                    params = [p for p in inspect.signature(fn).parameters.values()
                              if p.default is p.empty
                              and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
                except (TypeError, ValueError):
                    params = []
                res = fn(eng.State()) if params else fn()
                failed = (res is False or (isinstance(res, int) and not isinstance(res, bool) and res != 0)
                          or (isinstance(res, dict) and res.get("ok") is False))
                if failed:
                    why = (res.get("reason") if isinstance(res, dict) else "") or "the Activity log says why"
                    self.last_result = (f"Starfront scan did not finish: {why}. "
                                        "Nothing on the Seestar was touched.")
                    if job is not None and hasattr(job, "outcome"):
                        job.outcome = f"did not finish: {why}"
                else:
                    self.last_result = ("Starfront scan finished: see the Activity log, and the "
                                        "Observatory's Starfront view after the next rebuild.")
        return self._run("starfront scan", work, need_camera=False)

    def do_discard(self, name, night=None, reason=""):
        """Delete one Seestar target from the camera without importing it.
        The engine does all the refusing and asks for the typed DISCARD on the
        question card; this only runs it and rescans."""
        def fn():
            state = self._state_to_write()
            if state is None:
                return
            res = eng.run_discard(state, name, night=night or None, reason=reason or "")
            if res in ("done", "partial", "cleared"):
                eng.snapshot_quietly(state)
            label = self._label_for(name)
            self.last_result = {
                "done": f"Discarded {label} from the camera — recorded as never backed up.",
                "partial": f"Discard of {label} was PARTIAL — some files could not be "
                           f"removed and are still on the camera (see the log).",
                "cancelled": "Discard cancelled — nothing deleted.",
                "refused": "Discard refused — see the log for why. Nothing deleted.",
                "safe": f"{label} is already backed up — the SAFE clear was offered "
                        f"and you kept it on the camera.",
                "cleared": f"{label} was already backed up — cleared from the camera "
                           f"the SAFE way.",
            }.get(res, "")
            if res in ("done", "partial", "cleared"):
                self.last_done = {"op": "discard" if res != "cleared" else "clear",
                                  "text": self.last_result,
                                  "warn": res == "partial",
                                  "finishedAt": time.strftime("%H:%M:%S")}
            self.scan = None
        return self._run("discarding", fn)

    def _label_for(self, folder_id):
        """The friendly name the panel showed for a camera folder id (kept
        across rescans — a discard clears the scan before it reports)."""
        lab = getattr(self, "labels", {}).get(folder_id)
        if lab:
            return lab
        return folder_id[:-4] if folder_id.endswith("_sub") else folder_id

    def do_clear(self, folder_id):
        """The SAFE clear for one thing already backed up (panel "clear…")."""
        def fn():
            state = self._state_to_write()
            if state is None:
                return
            res = eng.run_clear(state, folder_id)
            label = self._label_for(folder_id)
            self.last_result = {
                "cleared": f"Cleared {label} from the camera — it was backed up and verified.",
                "kept": f"{label} left on the camera.",
                "refused": "Clear refused — see the log for why. Nothing deleted.",
            }.get(res, "")
            if res == "cleared":
                self.last_done = {"op": "clear", "text": self.last_result,
                                  "finishedAt": time.strftime("%H:%M:%S")}
            self.scan = None
        return self._run("clearing", fn)

    def do_skip(self, name, skip):
        """Add a target to, or take it off, the never-import list."""
        def fn():
            state = eng.State()
            changed = False
            if skip and name not in state.skiplist:
                state.skiplist.append(name); changed = True
            elif not skip and name in state.skiplist:
                state.skiplist.remove(name); changed = True
            if changed:
                state.save_skiplist()
                state.history_event("skiplist", target=name, skipped=skip)
                state.publish_mirror()
            self.last_result = (f"{name} is on the never-import list." if skip else
                                f"{name} will be imported again.")
            self.scan = None
        return self._run("saving", fn, need_camera=False)

    def do_eject(self):
        def fn():
            vols = []
            if os.path.isdir(eng.ASIAIR_VOLUME):
                vols.append(("ASIAir", eng.ASIAIR_VOLUME))
            svol = eng.seestar_volume()
            if svol:
                vols.append(("Seestar", svol))
            ok = bad = 0
            for label, vol in vols:
                if eng.eject_volume(vol):
                    self.logline(f"✓ {label} ejected safely.")
                    ok += 1
                else:
                    self.logline(f"⚠ Could not eject {label} — is an import still running?")
                    bad += 1
            self.last_result = "Ejected." if not bad else "Eject failed."
            self.eject_failed = bool(bad)        # 1.7.2: the Observatory's freshness line says so
            if bad and self.scan:
                try:
                    eng.save_scan_summary(self.scan["newFiles"], self.scan["newTargets"],
                                          camera=" + ".join(l for l, _v in vols) or None,
                                          failed_eject=True, elsewhere=self.scan.get("elsewhereFiles", 0),
                                          target_names=self._pending_names(),
                                          elsewhere_machine=(self.scan.get("other") or {}).get("machine"),
                                          **self._summary_extras(self.scan))
                except Exception as e:
                    self.logline(f"⚠ scan summary not saved: {e}")
            if ok and not bad:
                self.scan = None
        return self._run("ejecting", fn)

    # ── state for the UI ─────────────────────────────────────────────────
    def snapshot(self):
        eng.refresh_camera_volumes()          # Windows: drive letters come and go
        with self.loglock:
            tail = list(self.log)[-250:]
        asiair = os.path.isdir(eng.ASIAIR_VOLUME)
        svol = eng.seestar_volume()           # once per poll: it walks the volumes (1.7.1 review)
        return {
            "version": APP_VERSION,
            "status": self.status,
            "phase": self.phase,
            "cameraPresent": asiair or bool(svol),
            "devices": (["ASIAir"] if asiair else []) + (["Seestar"] if svol else []),
            "scan": self.scan,
            "scannedAt": self.scanned_at,
            "question": self.question,
            "log": tail,
            "lastResult": self.last_result,
            "lastDone": self.last_done,
            "hasReport": self.report_text is not None,
            "reportAt": getattr(self, "report_at", None),
            # when the Dashboard was last built (the page reloads its frame on a change)
            "dashboardAt": DASH.at,
            # "status" above is the operation; this is the status line (U9)
            "statusSummary": STATUS.value,
            "sides": self._sides(),
            # 1.12.0: what about this computer's set-up stops an import, a pull or a ship
            # (the settings file unreadable…): a list of sentences, usually empty
            "setupProblems": _setup_problems(),
            # Starfront (phase 1): the last scan's summary and the two flags, or null
            "starfront": starfront_state(),
        }


def _setup_problems():
    try:
        return list(eng.setup_problems())
    except Exception:
        return []


APP = App()


# ── Starfront (phase 1, 6 Nov 2026; docs/starfront/DESIGN.md "The panel") ──
# The Panel tab's Starfront line reads the last scan's summary, which the
# engine's --starfront-scan writes to the state folder, and the two flag files
# Brett creates and removes by hand. Read only: nothing here opens the share.
STARFRONT_SCAN_FILE = "starfront-last-scan.json"
STARFRONT_FLAGS = (("paused", "starfront-pause"), ("hold", "starfront-vpn-hold"))


def _starfront_scan_fn():
    """The engine's --starfront-scan as a callable, or None on an engine
    without it (then the line shows but Scan now says so)."""
    for name in ("run_starfront_scan", "starfront_scan"):
        fn = getattr(eng, name, None)
        if callable(fn):
            return fn
    return None


def _starfront_scan_here():
    """PC only, by design (DESIGN decision 3); in test mode the suite's own
    share folder stands in on any OS."""
    return bool(eng.IS_WINDOWS or getattr(eng, "TEST_ROOT", None))


def _starfront_share():
    share = getattr(eng, "STARFRONT_SHARE", None)
    if share is None:          # an engine before the Starfront source: the usual loader's order
        share = os.environ.get("STARFRONT_SHARE") or (getattr(eng, "_CONFIG", None) or {}).get("STARFRONT_SHARE")
    return share if isinstance(share, str) and share.strip() else ""


def _hours_since(iso):
    try:
        return eng._hours_since(iso)
    except Exception:
        return None


def starfront_state():
    """What the Starfront line shows, or None when nothing names Starfront
    here: no scan yet and no share in the config. The file may be the scan's
    summary itself or wrap it under "starfront"; a missing or unreadable file
    is "no scan yet", never an error."""
    path = os.path.join(eng.STATE_DIR, STARFRONT_SCAN_FILE)
    doc = None
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        doc = None
    if isinstance(doc, dict) and isinstance(doc.get("starfront"), dict):
        doc = doc["starfront"]
    if not isinstance(doc, dict):
        doc = None
    share = _starfront_share()
    if doc is None and not share:
        return None
    d = doc or {}
    # the engine's own reading of its files (the roof log, the status file's tunnel.lastOk, the
    # flags) when this engine has the Starfront source; the scan file alone on an older one
    es = {}
    try:
        es = eng.starfront_panel_status() if callable(getattr(eng, "starfront_panel_status", None)) else {}
    except Exception:
        es = {}
    if not isinstance(es, dict):
        es = {}
    tunnel = d.get("tunnel") if isinstance(d.get("tunnel"), dict) else {}
    roof = d.get("roof") if isinstance(d.get("roof"), dict) else {}
    s = lambda v: v.strip() if isinstance(v, str) and v.strip() else None
    scanned = s(es.get("lastScan")) or s(d.get("scannedAt"))
    out = {"scannedAt": scanned,
           "scanAge": _hours_since(scanned) if scanned else None,
           "tunnelUp": d.get("tunnelUp") is True or tunnel.get("up") is True,
           "tunnelLastOk": s(es.get("tunnelLastOk")) or s(tunnel.get("lastOk")),
           "tunnelMode": s(es.get("vpnMode")) or s(tunnel.get("mode")),
           "roof": s(es.get("roof")) or s(roof.get("state")) or "unknown",
           "roofReadAt": s(es.get("roofReadAt")) or s(roof.get("readAt")),
           "paused": False, "hold": False, "share": share or None,
           "canScan": _starfront_scan_fn() is not None and _starfront_scan_here(),
           "scanWhy": ("" if _starfront_scan_fn() is not None and _starfront_scan_here()
                       else "This importer has no Starfront scan yet (--starfront-scan)."
                       if _starfront_scan_fn() is None else "The Starfront scan runs on the PC.")}
    for key, name in STARFRONT_FLAGS:
        out[key] = os.path.exists(os.path.join(eng.STATE_DIR, name))
    # 1.11.0: the running pull, for the Starfront page's bar (one small file)
    live = es.get("live") if isinstance(es.get("live"), dict) else {}
    out["live"] = live
    out["canPull"] = _starfront_pull_why() is None
    out["pullWhy"] = _starfront_pull_why() or ""
    return out


# ── the Starfront page's buttons (1.11.0) ───────────────────────────────────
# A pull runs for hours, so the panel never runs one itself: it starts the
# engine as its own process, as the scheduled task and PowerShell do, with
# the output kept in starfront-pull-panel.log in the state folder. The pull's
# live file (starfront-pull-live.json) is what the page watches; Stop is the
# flag file the pull checks every second; the import lock still allows one
# pull at a time, whoever started it. The desktop app sets its own command
# (STARFRONT_PULL_CMD: a list the project and flags are added to).
STARFRONT_PULL_CMD = None
STARFRONT_PULL_LOG = "starfront-pull-panel.log"
_SF_CHILD = {"proc": None, "at": None, "what": None}


def _starfront_pull_why():
    """None when this panel can start a pull, else why not (plain words)."""
    if not callable(getattr(eng, "starfront_page_doc", None)):
        return "This importer can't pull from the panel yet: update it."
    if not _starfront_scan_here():
        return "The Starfront pull runs on the PC."
    if STARFRONT_PULL_CMD is None and getattr(sys, "frozen", False):
        return "This app can't start a pull itself yet: run it from PowerShell."
    return None


def _starfront_child_alive():
    proc = _SF_CHILD.get("proc")
    return proc is not None and proc.poll() is None


def _starfront_busy():
    """Words when a pull or a file-and-check is running (one at a time), else None."""
    live = {}
    try:
        live = eng.sf_live_read()
    except Exception:
        live = {}
    if (isinstance(live, dict) and live.get("running")) or _starfront_child_alive():
        if isinstance(live, dict) and live.get("kind") == "archive":
            return "The archive is being filed and checked. Wait for it to finish."
        what = live.get("project") if isinstance(live, dict) else None
        return "A pull is already running" + (f" ({what})" if what else "") + ". Wait for it, or stop it first."
    return None


_SF_ROOF_ASK = {"at": 0.0, "proc": None}
STARFRONT_ROOF_ASK_EVERY = 45.0       # at most one roof read per this many seconds, whoever asks


def starfront_check_roof():
    """Read the roof now (1.11.5): --starfront-roof as its own short process,
    so a slow tunnel never holds a request. It may run beside a pull (the
    pull reads the roof itself every 20 minutes). {"started": bool, ...}."""
    why = _starfront_pull_why()
    if why:
        return {"started": False, "error": why.replace("Pulls run", "The roof is read")}
    now = time.time()
    proc = _SF_ROOF_ASK.get("proc")
    if (proc is not None and proc.poll() is None) or now - _SF_ROOF_ASK["at"] < STARFRONT_ROOF_ASK_EVERY:
        return {"started": False, "soon": True, "words": "The roof was read a moment ago."}
    _SF_ROOF_ASK["at"] = now
    cmd = (list(STARFRONT_PULL_CMD) if STARFRONT_PULL_CMD is not None
           else [_python_with_console(), "-X", "utf8", ENGINE_PATH]) + ["--starfront-roof"]
    if getattr(eng, "TEST_ROOT", None):
        eng._test_record("starfront-roof", argv=cmd)
        return {"started": True, "words": "Reading the roof now."}
    try:
        flags = 0
        if eng.IS_WINDOWS:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        _SF_ROOF_ASK["proc"] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags)
    except OSError as e:
        return {"started": False, "error": f"The roof could not be read: {e}"}
    return {"started": True, "words": "Reading the roof now."}


def starfront_file_and_check():
    """Start --file-and-check as its own process (1.11.4): file what is home
    into the archive, read the copies back, mark the passes."""
    why = _starfront_pull_why()
    if why:
        return {"started": False, "error": why.replace("Pulls run", "This runs")}
    busy = _starfront_busy()
    if busy:
        return {"started": False, "error": busy}
    return _starfront_spawn(["--file-and-check"], "filing and checking on the archive")


def starfront_start_pull(project, rehash_only=False, ignore_roof=False, even_if_busy=False):
    """Start --starfront-pull PROJECT|all [--rehash-only] as its own process.
    Returns {"started": bool, "error"/"words"}. Refused while a pull runs.
    ignore_roof (1.11.4, the page's 'Pull anyway'): the one-day roof override
    is switched on first, as --starfront-ignore-roof does. even_if_busy: this
    pull does not wait for the telescope to have been quiet (--even-if-busy)."""
    why = _starfront_pull_why()
    if why:
        return {"started": False, "error": why}
    busy = _starfront_busy()
    if busy:
        return {"started": False, "error": busy}
    name = str(project or "").strip()
    if not name or len(name) > 200:
        return {"started": False, "error": "no project named"}
    scan = eng._read_json_file(eng.sf_state_path(eng.SF_LAST_SCAN_FILE))
    names = {str(p.get("name")) for p in (scan.get("projects") or []) if isinstance(p, dict)}
    if name.lower() == "all" and "all" not in {n.lower() for n in names}:
        if not names:
            return {"started": False, "error": "There is no scan to take the projects from yet. Press Scan now first."}
    else:
        recs = (eng.sf_status_read().get("projects") or {})
        if name not in names and name not in recs:
            return {"started": False, "error": f"The last scan doesn't know a project called {name}. Scan first."}
    args = ["--starfront-pull", name] + (["--rehash-only"] if rehash_only else []) \
        + (["--even-if-busy"] if even_if_busy else [])
    what = ("the check against the telescope for " if rehash_only else "the pull of ") + \
           ("every project" if name.lower() == "all" else name)
    if ignore_roof:
        r = starfront_ignore_roof(True)
        if not r.get("ok"):
            return {"started": False, "error": r.get("error") or "The roof wait could not be switched off."}
        what += ", with the roof wait off until midnight"
    if even_if_busy:
        what += ", without waiting for the telescope to be quiet"
    return _starfront_spawn(args, what)


def _starfront_spawn(args, what):
    # 1.13.0: the engine writes its own section of the jobs' log (header, every line, how it ended),
    # which the page's live terminal shows; an engine without it gets its output appended as before
    own_log = STARFRONT_PULL_CMD is None and callable(getattr(eng, "console_job", None))
    if own_log:
        args = list(args) + ["--console-log", what[:1].upper() + what[1:] + " (from the panel)"]
    cmd = (list(STARFRONT_PULL_CMD) + args if STARFRONT_PULL_CMD is not None
           else [_python_with_console(), "-X", "utf8", ENGINE_PATH] + args)
    if getattr(eng, "TEST_ROOT", None):
        eng._test_record("starfront-pull", argv=cmd)
        _SF_CHILD.update({"proc": None, "at": time.time(), "what": what})
        return {"started": True, "words": f"Started {what} (test mode: recorded, not run)."}
    log_path = os.path.join(eng.STATE_DIR, STARFRONT_PULL_LOG)
    try:
        flags = 0
        if eng.IS_WINDOWS:
            flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                     | getattr(subprocess, "DETACHED_PROCESS", 0))
        if own_log:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    close_fds=True, creationflags=flags, start_new_session=not eng.IS_WINDOWS)
        else:
            logf = open(log_path, "a", encoding="utf-8")
            logf.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')}  started from the panel: {' '.join(args)} ===\n")
            logf.flush()
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                                    close_fds=True, creationflags=flags, start_new_session=not eng.IS_WINDOWS)
            logf.close()
    except OSError as e:
        return {"started": False, "error": f"It could not be started: {e}"}
    _SF_CHILD.update({"proc": proc, "at": time.time(), "what": what})
    return {"started": True, "words": f"Started {what}. Its progress shows here; its full output is in {log_path}."}


def _python_with_console():
    """The Python to run the engine with: python.exe beside pythonw.exe on the
    PC (the panel runs under pythonw), else this one."""
    exe = sys.executable or "python"
    if eng.IS_WINDOWS and os.path.basename(exe).lower() == "pythonw.exe":
        cand = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(cand):
            return cand
    return exe


# ── the Starfront page's live terminal (1.13.0) ─────────────────────────────
# Brett, 1 Dec 2026: "I need to see more detail when I click Scan now... Can I
# have a dynamic terminal". The engine writes every Starfront job into one log
# in the state folder, a section each (a header with the pid, the lines, a
# footer saying how it ended). This reads the newest section: whatever started
# it (this panel, the 20-minute watch's daily scan or sunrise pull, PowerShell).
SF_CONSOLE_TAIL = 256 * 1024          # only the end of the log is read, each second
SF_CONSOLE_LINES = 400                # the page shows at most this many of a section's last lines
_SF_HDR = re.compile(r"^=== (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) · (.*) · pid (\d+) ===$")
_SF_FTR = re.compile(r"^=== (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) · (.*) ===$")
_SF_STEP = re.compile(r"^\s*\[(\d+)/(\d+)\]\s+(.*)$")
_SF_PCT = re.compile(r"\]\s+(\d+)%\s*·\s*([\d,]+) of ([\d,]+) (files|copies)")
# the engine's once-a-minute line while a pull copies or checks (sf_stats_text), as it reaches the log:
# "Copying: 170 of 503 files · 2.83 GB of 8.37 GB (34%) · …" (1.14.2: the bar used to stay on the listing's 100%)
_SF_STATS = re.compile(r"^\s*([A-Z][^:·]{0,40}): ([\d,]+) of ([\d,]+) (files|copies) · .*?\((\d+)%\)")
_SF_PROJ = re.compile(r"Project (\d+) of (\d+): (.+?)\s*$")


def _local_epoch_ms(text):
    try:
        return int(time.mktime(time.strptime(text, "%Y-%m-%d %H:%M:%S")) * 1000)
    except (ValueError, OverflowError):
        return None


def starfront_console():
    """The newest job of the Starfront jobs' log: {"job": {...} or None,
    "running", "lines", "count", "progress"}. Reads the last 256 KB only."""
    name = getattr(eng, "SF_CONSOLE_LOG", STARFRONT_PULL_LOG)
    path = os.path.join(eng.STATE_DIR, name)
    out = {"job": None, "running": False, "lines": [], "count": 0, "progress": None}
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - SF_CONSOLE_TAIL))
            data = f.read(SF_CONSOLE_TAIL)
    except OSError:
        return out
    raw = data.decode("utf-8", "replace").split("\n")
    if size > SF_CONSOLE_TAIL and raw:
        raw = raw[1:]                                    # the first line may be cut in half
    lines = []
    for ln in raw:
        ln = ln.rstrip("\r")
        if "\r" in ln:                                  # a progress line redrawn in place: its last state
            parts = [x for x in ln.split("\r") if x.strip()]
            ln = parts[-1] if parts else ""
        lines.append(ln.rstrip())
    hi, m = None, None
    for i in range(len(lines) - 1, -1, -1):
        m = _SF_HDR.match(lines[i])
        if m:
            hi = i
            break
    if hi is None:
        return out
    body, footer = lines[hi + 1:], None
    for j, ln in enumerate(body):
        fm = _SF_FTR.match(ln)
        if fm and " · pid " not in ln:
            footer, body = fm, body[:j]
            break
    while body and not body[-1].strip():
        body.pop()
    pid = int(m.group(3))
    if footer is not None:
        running = False
    elif pid == os.getpid():
        running = APP.status == "starfront scan"          # this panel's own scan
    else:
        running = bool(eng.pid_alive(pid))
    what = m.group(2)
    ended = footer.group(2) if footer else (None if running else
                                            "ended without saying how (its window was closed, or the computer slept)")
    progress = None
    proj = next((pm_.group(3) for pm_ in (_SF_PROJ.search(ln) for ln in reversed(body)) if pm_), None)
    for ln in reversed(body):
        tm = _SF_STATS.match(ln)
        if tm:
            done, total = int(tm.group(2).replace(",", "")), int(tm.group(3).replace(",", ""))
            progress = {"done": done, "total": total,
                        "label": (f"{proj} · " if proj else "") + f"{tm.group(1)} {done:,} of {total:,} {tm.group(4)}",
                        "pct": float(tm.group(5))}
            break
        sm = _SF_STEP.match(ln)
        if sm:
            done, total = int(sm.group(1)), int(sm.group(2))
            progress = {"done": done, "total": total, "label": sm.group(3)[:120],
                        "pct": round(100.0 * done / total, 1) if total else 0.0}
            break
        pm = _SF_PCT.search(ln)
        if pm:
            done, total = int(pm.group(2).replace(",", "")), int(pm.group(3).replace(",", ""))
            progress = {"done": done, "total": total, "label": f"{done:,} of {total:,} {pm.group(4)}",
                        "pct": float(pm.group(1))}
            break
    kind = "scan" if re.search(r"\bscan\b", what, re.I) else ("pull" if re.search(r"\bpull", what, re.I)
                                                              else ("archive" if "archive" in what.lower() else "job"))
    out.update({"job": {"id": lines[hi], "what": what, "kind": kind, "pid": pid,
                        "startedAt": _local_epoch_ms(m.group(1)),
                        "endedAt": _local_epoch_ms(footer.group(1)) if footer else None,
                        "ended": ended, "ok": (ended == "finished") if ended else None},
                "running": running, "lines": body[-SF_CONSOLE_LINES:], "count": len(body),
                "progress": progress if running else None})
    return out


# ── Finished pictures (1.15.0): a small preview for a Done card ──
FINAL_THUMB_PX = 480
FINAL_RAW_MAX = 60 * 1024 * 1024          # a JPG or PNG up to this size is sent as it is when Pillow isn't there
_FINAL_CTYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}

def final_thumb(rel):
    """(bytes, content type) of a preview of one finished picture, or (None,
    why). The picture is found through the engine's one gate (finals_resolve:
    inside Final Astro Images, a picture, no links). With Pillow it is a
    small JPEG kept in <state>/final-thumbs (by path, size and date); without
    it a JPG or PNG is sent as it is and a TIF has no preview."""
    path = eng.finals_resolve(rel) if callable(getattr(eng, "finals_resolve", None)) else None
    if not path:
        return None, "not a picture in Final Astro Images"
    try:
        st = os.stat(path)
    except OSError as e:
        return None, str(e)
    ext = os.path.splitext(path)[1].lower()
    cache_dir = os.path.join(eng.STATE_DIR, "final-thumbs")
    name = hashlib.sha256(f"{rel}|{st.st_size}|{st.st_mtime_ns}|{FINAL_THUMB_PX}".encode()).hexdigest()[:32] + ".jpg"
    cached = os.path.join(cache_dir, name)
    try:
        with open(cached, "rb") as f:
            return f.read(), "image/jpeg"
    except OSError:
        pass
    try:
        from PIL import Image                      # optional: the panel works without it
        Image.MAX_IMAGE_PIXELS = None              # Brett's own mosaics are large; the file is his
        with Image.open(path) as im:
            im.draft("RGB", (FINAL_THUMB_PX * 2, FINAL_THUMB_PX * 2))
            if im.mode not in ("RGB", "L"):
                if im.mode.startswith("I;16") or im.mode in ("I", "F"):
                    im = im.point(lambda v: v / 256).convert("L")      # 16-bit TIFs
                else:
                    im = im.convert("RGB")
            im.thumbnail((FINAL_THUMB_PX, FINAL_THUMB_PX))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=82)
        data = buf.getvalue()
        try:
            os.makedirs(cache_dir, exist_ok=True)
            tmp = cached + f".{os.getpid()}.tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, cached)
        except OSError:
            pass
        return data, "image/jpeg"
    except ImportError:
        pass
    except Exception as e:
        if ext not in _FINAL_CTYPES:
            return None, f"no preview could be made ({e})"
    if ext in _FINAL_CTYPES and st.st_size <= FINAL_RAW_MAX:
        try:
            with open(path, "rb") as f:
                return f.read(), _FINAL_CTYPES[ext]
        except OSError as e:
            return None, str(e)
    return None, "no preview for this kind of file on this computer"


def starfront_stop():
    """Ask the running pull to stop (the flag file). Never kills anything."""
    try:
        live = eng.sf_live_read()
    except Exception:
        live = {}
    if not (isinstance(live, dict) and live.get("running")):
        return {"ok": False, "error": "Nothing is being pulled right now."}
    try:
        with open(eng.sf_state_path(eng.SF_STOP_FLAG), "w", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " from the panel\n")
    except OSError as e:
        return {"ok": False, "error": f"Stop could not be asked for: {e}"}
    return {"ok": True, "words": "Stop asked: the pull finishes the files on their way, keeps everything that "
                                 "came home, and stops. Pull again later to carry on."}


def starfront_ignore_roof(on):
    """--starfront-ignore-roof today|off, here (it only writes one small file)."""
    if not callable(getattr(eng, "run_starfront_ignore_roof", None)):
        return {"ok": False, "error": "This importer has no roof override: update it."}
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            eng.run_starfront_ignore_roof("today" if on else "off")
    except Exception as e:
        return {"ok": False, "error": f"The roof setting could not be changed: {e}"}
    # the page's own words (the engine's name a command line Brett does not use here)
    words = ("Pulls no longer wait for the roof, until midnight tonight. A pull is still refused while the telescope "
             "has saved a frame in the last two hours." if on else "Pulls wait for a closed roof again.")
    return {"ok": True, "words": words}


# The status line's command (U9). None: this engine's own --status --json, run
# in a short-lived child process, so the parsed ledger (~100 MB on disk, far
# more in memory) never stays in the panel; a frozen app with no command works
# it out in-process instead, keeping nothing. The app may set its own: a list,
# run the same way, printing the same JSON.
STATUS_CMD = None
STATUS_KEYS = ("safe", "onlyHere", "text", "machine")


def _status_in_process():
    """status_summary() in this process, returning only the dict: the State
    (the whole parsed ledger) is dropped as this returns, never kept."""
    return eng.status_summary(eng.State())


def compute_status():
    """The status line as status_summary() words it, worked out without
    keeping the ledger in this process. Raises when it can't be."""
    cmd = STATUS_CMD
    if cmd is None:
        if getattr(sys, "frozen", False):     # no Python here to run the engine with
            return _status_in_process()
        cmd = [sys.executable, "-X", "utf8", ENGINE_PATH, "--status", "--json"]
    r = subprocess.run(list(cmd), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", stdin=subprocess.DEVNULL, timeout=600,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise RuntimeError(f"exit {r.returncode}: {r.stderr.strip()[-300:]}")
    return json.loads(r.stdout)


class SafeStatus:
    """The status line: "Everything is safe" / "N frames only on the Mac"
    (U9). The ledger is ~100 MB, so it is never loaded per request, nor kept:
    one thread works it out (compute_status) at start and whenever
    ledger.json's (mtime, size) changes, looking straight after each
    operation (never during one); requests read the cached line."""

    poll_s = 2                                # how often ledger.json is looked at

    def __init__(self):
        self.value = None                     # status_summary()'s dict, None until computed
        self.ready = threading.Event()        # set after the first computation
        self._kick = threading.Event()
        self._started = False

    def start(self):
        if not self._started:
            self._started = True
            threading.Thread(target=self._loop, daemon=True).start()

    def refresh(self):
        """Look at ledger.json now (after an operation): the line is worked
        out again only if the file changed."""
        self._kick.set()

    @staticmethod
    def signature():
        """ledger.json's, and archive-watch.json's (1.11.3): an alarm raised
        or cleared changes the line although the ledger did not move (after
        --rebuild-verify the line kept saying 'lost history' until the next
        import)."""
        sig = []
        for name in ("ledger.json", eng.ARCHIVE_WATCH_NAME):
            try:
                s = os.stat(os.path.join(eng.STATE_DIR, name))
                sig.append((s.st_mtime_ns, s.st_size))
            except OSError:
                sig.append(None)
        return None if sig[0] is None and sig[1] is None else tuple(sig)

    @staticmethod
    def compute():
        """compute_status(), or "Status unknown" when it fails in any way: a
        line from before the failure (say "Everything is safe") is never kept."""
        try:
            got = compute_status()
            if isinstance(got, dict) and all(k in got for k in STATUS_KEYS) \
                    and isinstance(got["text"], str) and got["text"]:
                return got
        except Exception:
            pass
        return eng.status_unknown()

    def _loop(self):
        seen, first = None, True
        while True:
            sig = self.signature()
            if (first or sig != seen) and not APP.oplock.locked():
                first, seen = False, sig
                self.value = self.compute()
                self.ready.set()
            self._kick.wait(self.poll_s)
            self._kick.clear()


STATUS = SafeStatus()


def observatory_status(dataset, pend, status):
    """Phase 2 (PHASE2-CONTRACT, `status`): this computer's live safety facts,
    injected into the served Observatory record beside pendingImport. `status`
    is the cached status line (SafeStatus: the engine's --status --json,
    worked out off the request thread when the ledger changes — never a child
    process per request), `pend` read_scan_summary()'s dict or None, `dataset`
    the record about to be served. The page derives the colour: amber when
    onlyHere > 0, or pendingFiles > 0, or servedAgeHours > 24, or checked is
    false ("Couldn't check data safety: {reason}"); else quiet."""
    known = isinstance(status, dict) and isinstance(status.get("onlyHere"), int)
    machine = status.get("machine") if isinstance(status, dict) and isinstance(status.get("machine"), str) \
        else ("PC" if eng.IS_WINDOWS else "Mac")
    served = (dataset or {}).get("servedFrom") if isinstance(dataset, dict) else None
    out = {"checked": known,
           "onlyHere": status["onlyHere"] if known else None,
           "machine": machine,
           "pendingFiles": int((pend or {}).get("files") or 0),
           "pendingCamera": pend.get("camera") if isinstance(pend, dict) and isinstance(pend.get("camera"), str) else None,
           "pendingSeenAt": pend.get("seenAt") if isinstance(pend, dict) and isinstance(pend.get("seenAt"), str) else None,
           "servedAgeHours": eng._hours_since((dataset or {}).get("generatedAtIso")) if isinstance(dataset, dict) else None,
           # the other side's label when load_observatory(prefer_published=True) served its copy
           "publishedFrom": served.get("machine") if isinstance(served, dict) and isinstance(served.get("machine"), str) else None}
    # 1.10.1: a standing alarm (the archive's records lost history, the PC's
    # nightly failed) leads the page's status line, whatever else is so
    if isinstance(status, dict) and isinstance(status.get("alarm"), str) and status["alarm"]:
        out["alarm"] = status["alarm"]
    # 1.10.2: ledger frames no longer on this computer and never verified on the
    # archive, said apart; the key is there only when there are any
    if known and isinstance(status.get("notFound"), int) and status["notFound"] > 0:
        out["notFound"] = status["notFound"]
        if isinstance(status.get("notFoundSent"), int):
            out["notFoundSent"] = status["notFoundSent"]
    if not known:
        if status is None:
            out["reason"] = "still working it out"
        else:
            # status_unknown() words it "Status unknown: {why}"; keep the why
            text = str(status.get("text") or "") if isinstance(status, dict) else ""
            out["reason"] = text.partition(": ")[2] or text or "the status line couldn't be read"
    return out


def _observatory_stamp():
    """The engine's stamp of the Observatory dataset this panel would serve."""
    try:
        return eng.observatory_stamp()
    except Exception:
        return None


class DashboardCache:
    """The Dashboard tab's page (1.7.1 review): built by one thread, never on
    a request thread per click (it loads the whole ledger). Like SafeStatus:
    worked out at start and whenever ledger.json or the other computer's
    snapshot changes (mtime, size), looking straight after each operation and
    never during one; /dashboard serves the file it last wrote, and /api/state
    says when (dashboardAt) so the page reloads the frame only then."""

    poll_s = 3

    def __init__(self):
        self.result = None                    # ("file", path) | ("note", text) | ("error", text)
        self.space = None                     # this computer's Space figures from the last build (phase 2)
        self.at = None                        # when `result` was built; None until the first
        self.ready = threading.Event()
        self._kick = threading.Event()
        self._started = False
        self._n = 0                           # builds so far
        self._seen = None                     # the signature the last build was made from

    def start(self):
        if not self._started:
            self._started = True
            threading.Thread(target=self._loop, daemon=True).start()

    def refresh(self):
        DashboardCache._snap_at = 0.0         # look at the archive again on the next signature
        self._kick.set()

    def wait_fresh(self, timeout):
        """Before serving: when the inputs changed since the last build (a
        click right after an import), ask the worker for one and wait for it
        a little, so the tab shows the new state; still nothing is built on
        the request thread, and during an operation the last build is served.
        A request looks at the archive once (the poll looks once a minute)."""
        self.ready.wait(timeout)
        DashboardCache._snap_at = 0.0
        if self.signature() == self._seen:
            return
        gen = self._n
        self._kick.set()
        end = time.time() + timeout
        while time.time() < end and self._n == gen:
            time.sleep(0.05)

    _snap_at, _snap_path = 0.0, None

    @staticmethod
    def signature():
        """(ledger mtime, size, snapshot mtime, size): the two inputs. The
        snapshot sits on the archive (an SMB share on the Mac), so it is looked
        for at most once a minute: a stale mount must never stall the poll."""
        now = time.time()
        if now - DashboardCache._snap_at < 60:
            snap = DashboardCache._snap_path
        else:
            try:
                snap = eng.other_ledger_snapshot()
            except Exception:
                snap = None
            DashboardCache._snap_at, DashboardCache._snap_path = now, snap
        sig = []
        for p in (os.path.join(eng.STATE_DIR, "ledger.json"), snap):
            try:
                st = os.stat(p)
                sig.append((st.st_mtime_ns, st.st_size))
            except (OSError, TypeError):
                sig.append(None)
        return tuple(sig)

    @staticmethod
    def build():
        """The dashboard as the two computers' records stand: ("file", path)
        or ("note", text). Both computers import (1.7.1): this one's rows and
        the other's record together, the other's as its last ship left it."""
        state = eng.State()
        here_side, there_side = eng.ship_sides()
        here = "PC" if here_side == "pc" else "Mac"
        other = "PC" if there_side == "pc" else "Mac"
        snap = eng.other_ledger_snapshot()
        files, meta = (eng.load_ledger_snapshot(snap, []) if snap else ({}, {}))
        own = (state.ledger or {}).get("files") or {}
        if not files and not own:
            return ("note", f"Nothing has been imported on this {here} yet, and the {other}'s record "
                            f"isn't on the archive. Once either computer has imported and shipped, "
                            f"the dashboard shows here. Meanwhile the To process tab lists what is "
                            f"ready to process.")
        age = meta.get("age_hours")
        when = (meta.get("at") or "")[:10]
        kw = {}
        if files:
            merged = dict(files)
            merged.update(own)          # the same camera file on both: this computer's row
            kw["files"] = merged
            # this computer's calibration count, which `files` alone drops
            # (engines that take it; an older one shows 0 as before)
            try:
                takes_cal = "calibration" in inspect.signature(eng.generate_dashboard).parameters
            except (TypeError, ValueError):
                takes_cal = False
            if takes_cal:
                kw["calibration"] = (state.ledger or {}).get("calibration") or {}
            if own:
                kw["banner"] = (f"This {here}'s imports and the {other}'s record together (the {other}'s "
                                f"as its last ship left it on the archive on {when}"
                                + (f", {int(age // 24)} day(s) ago" if isinstance(age, float) and age >= 24 else "")
                                + "). Space and calibration figures are this computer's.")
            else:
                kw["banner"] = (f"Nothing has been imported on this {here} yet. This is the {other}'s "
                                f"record, as its last ship left it on the archive on {when}"
                                + (f" ({int(age // 24)} day(s) ago)" if isinstance(age, float) and age >= 24 else "")
                                + ". Space figures are this computer's.")
        path = eng.generate_dashboard(state, **kw)
        if not path:
            return ("note", "The dashboard couldn't be saved in the state folder; see the Activity log.")
        return ("file", path)

    @staticmethod
    def space_of(result):
        """Phase 2 (PHASE2-CONTRACT, `space`): this computer's Space figures —
        what the Ledger page's "Space on this computer" section showed, the
        engine's mac_space — for the Observatory's Data checks. Read back from
        the page the build just wrote (generate_dashboard works them out once,
        into its DATA payload), so they cost no second walk of the workbench
        and are never worked out on a request thread or more often than the
        Ledger is built. None when there is no page (nothing imported anywhere)
        or the figures can't be read."""
        kind, what = result if isinstance(result, tuple) and len(result) == 2 else (None, None)
        if kind != "file":
            return None
        try:
            with open(what, encoding="utf-8") as f:
                html = f.read()
            m = re.search(r"\nconst DATA = (\{.*?\});\n", html)
            sp = (json.loads(m.group(1)) if m else {}).get("space")
            return sp if isinstance(sp, dict) and "totals" in sp else None
        except (OSError, ValueError, AttributeError):
            return None

    def _loop(self):
        seen, first = None, True
        while True:
            sig = self.signature()
            if (first or sig != seen) and not APP.oplock.locked():
                first, seen = False, sig
                try:
                    res = self.build()
                except Exception as e:
                    res = ("error", f"The dashboard couldn't be built ({e}).")
                self.result = res
                self.space = self.space_of(res)   # before `at`: a page that sees the stamp sees the figures
                self._seen = sig
                self._n += 1
                self.at = f"{time.strftime('%H:%M:%S')}#{self._n}"
                self.ready.set()
            self._kick.wait(self.poll_s)
            self._kick.clear()


DASH = DashboardCache()


# ═══════════════════════════════════════════════════════════════════════════
# HTTP server
# ═══════════════════════════════════════════════════════════════════════════

# A fresh secret per launch, written into the page this server serves. Every
# state-changing request must echo it in a header: another page — even one on
# another localhost port, which shares the "local" hostname — can neither read
# it nor (without a CORS preflight this server never answers) send the header
# (1.4.3 review finding V1).
TOKEN = secrets.token_urlsafe(24)
# ...and a boot id the page can compare against /api/state: a tab left open
# across a restart or an update would otherwise press buttons that are all
# refused (403) with no word why (1.7.0, found on the PC 12 Oct)
BOOT = secrets.token_hex(8)
# Which panel this is (a hash of its state folder, sent by /api/ping): a test
# checks it is talking to its OWN panel before it trusts the token (1.5.2)
INSTANCE = hashlib.sha256(os.path.realpath(eng.STATE_DIR).encode("utf-8")).hexdigest()[:16]
PORT = 8765
MAX_BODY = 64 * 1024
# the status line's tooltip: what "N frames only on the Mac" means (U9)
STATUS_TIP = (f"Cleared from the camera; the only verified copy is on this "
              f"{'PC' if eng.IS_WINDOWS else 'Mac'} until the archive's sweep checks it"
              + (" (the 03:30 sweep, then the next ship)" if eng.IS_WINDOWS else ""))
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
# GET routes that build a page, read the archive or carry state: refused when
# the browser says the request came from another site (1.7.1 review). One
# exception, phase 2 (plan §2 "Opening the Observatory on its own", §7.6
# "Opened on its own"): the Observatory's HTML face opened as a top-level page
# — a bookmark, a typed URL, or a link clicked from another page — see
# _observatory_page and Handler._cross_site_costly. "/observatory?json=1" stays
# refused with the rest.
COSTLY_GET = ("/dashboard", "/observatory", "/api/archive/", "/api/finals/", "/api/state", "/api/status",
              "/api/report-text", "/report", "/api/starfront/")


def _observatory_page(path):
    """True for the Observatory's HTML face (/observatory, with any query but
    json=1), false for its dataset (?json=1) and everything else."""
    if path != "/observatory" and not path.startswith("/observatory?"):
        return False
    return "json=1" not in urllib.parse.urlsplit(path).query.split("&")


def _app_bundle(path):
    """A folder macOS would LAUNCH rather than show (1.7.1 review): named
    *.app, or carrying Contents/Info.plist. Never opened from the panel."""
    try:
        name = os.path.basename(os.path.normpath(path)).lower()
        return name.endswith(".app") or os.path.isfile(os.path.join(path, "Contents", "Info.plist"))
    except (OSError, ValueError):
        return True


def _split_hostport(raw):
    raw = (raw or "").strip().lower()
    if raw.startswith("["):                        # [::1]:8765
        host, _, rest = raw[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
    else:
        host, _, port = raw.partition(":")
    return host, port


def _note_page(text, title="Ledger"):
    """A one-sentence page in the panel's own colours, for a framed tab."""
    safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{title}</title>"
            "<style>body{margin:0;padding:28px;font:15px/1.5 system-ui,-apple-system,sans-serif;"
            "color:#1f2937;background:#f8fafc}@media(prefers-color-scheme:dark){body{color:#e5e7eb;"
            "background:#0b1220}}p{max-width:60ch}</style></head><body><p>" + safe + "</p></body></html>")

# the engine's status page carries these two sections; the Ledger tab leaves
# them out (phase 2): Space reaches the Observatory's Data checks as `space`,
# the header pill has the camera's storage. Hidden at serve time, never cut
# from the markup: the page's own script fills those nodes and would stop at
# a missing one, taking the verdicts and Recent activity with it.
LEDGER_CSS = "<style>#spaceCard,#storageCard{display:none!important}</style>"


def _ledger_face(html):
    """The Ledger tab's face of the engine's status page (phase 2): the SAFE
    verdicts, discards, events and Recent activity as before, without the
    Space and camera-storage sections, titled Ledger."""
    html = html.replace("<title>BrettjoAstro FITS Importer — Status</title>",
                        "<title>BrettjoAstro FITS Importer — Ledger</title>", 1)
    html = html.replace("<h1>BrettjoAstro FITS Importer — Status</h1>",
                        "<h1>BrettjoAstro FITS Importer — Ledger</h1>", 1)
    return html.replace("</head>", LEDGER_CSS + "</head>", 1) if "</head>" in html else LEDGER_CSS + html


def _started(ok):
    """The answer to a request that starts an operation: when it didn't start,
    the reason the panel just put in its banner (busy, no camera) goes back
    with it, so the page can say so at once (1.7.1 review)."""
    if ok:
        return {"started": True}
    return {"started": False,
            "error": APP.last_result or "The importer couldn't start that; see the Activity log."}


class Handler(BaseHTTPRequestHandler):
    timeout = 15                              # a stalled client can't hold a thread

    def log_message(self, *a):                # silence request logging
        pass

    def _local_ok(self):
        """Only the local panel page may talk to this server. Any web page in
        the same browser can POST to 127.0.0.1 blind (and DNS rebinding fakes
        the host), so every request must carry a local Host on THIS port — and,
        if a browser sent an Origin at all, exactly this server's origin
        (scheme, local host AND port: a page on another localhost port is not
        us, V1)."""
        host, port = _split_hostport(self.headers.get("Host"))
        if host not in LOCAL_HOSTS or (port and port != str(PORT)):
            return False
        origin = self.headers.get("Origin")
        if origin:
            # "null" (sandboxed iframes) is spoofable and never sent by our
            # own page — refuse it like any foreign origin (pass-2 finding)
            try:
                u = urllib.parse.urlsplit(origin.lower())
                ohost, oport = u.hostname, u.port
            except ValueError:
                return False
            if u.scheme != "http" or ohost not in LOCAL_HOSTS or oport != PORT:
                return False
        return True

    def _cross_site_costly(self):
        """A GET that acts or costs, sent from another site: the browser says so
        in Sec-Fetch-Site (absent = allowed: our own page, curl, older browsers)."""
        if (self.headers.get("Sec-Fetch-Site") or "").strip().lower() != "cross-site":
            return False
        p = self.path
        if _observatory_page(p) and (self.headers.get("Sec-Fetch-Dest") or "").strip().lower() == "document":
            # Phase 2: the Observatory in its own tab. A link to /observatory on
            # another page (a note, a chat, a bookmark bar's folder) is a
            # cross-site top-level navigation (Sec-Fetch-Dest: document), and it
            # serves the full page. Safe to serve top-level: the page holds no
            # token and no boot id (only the panel's page does), so it can POST
            # nothing; it reads the record it was built with, never the archive;
            # its only words to the panel go by postMessage to a same-origin
            # parent, and framing by another site stays refused (frame-ancestors
            # 'self'). A fetch() from another site (Sec-Fetch-Dest: empty) and
            # the dataset (?json=1) are refused as before: the body would be
            # opaque anyway, and the GET still costs the read.
            return False
        return any(p == r or p.startswith(r + "?") or (r.endswith("/") and p.startswith(r))
                   for r in COSTLY_GET)

    def _post_ok(self):
        """State-changing requests: JSON only (a text/plain 'simple request'
        from another page is refused) and the per-launch token."""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return False
        return secrets.compare_digest(self.headers.get("X-Astro-Token") or "", TOKEN)

    def _security_headers(self, frame_self=False):
        # never framed by another site (clickjacking, V2); the dashboard is
        # framed by the panel's own Ledger tab
        self.send_header("Content-Security-Policy",
                         "frame-ancestors 'self'" if frame_self else "frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "SAMEORIGIN" if frame_self else "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")

    def _send(self, body, ctype, code, frame_self=False):
        """Headers and body in one go. A browser that closed the connection
        while the reply was on its way (a reload mid-page; the Observatory is
        390 KB from 1.9.0) is not an error: the traceback it used to print on
        the Mac on 1 Nov 2026, twice, because the error page could not be
        sent either, is now nothing at all."""
        try:
            self.send_response(code)
            self._security_headers(frame_self)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True          # the client went away: nothing to tell anyone

    def _json(self, obj, code=200):
        self._send(json.dumps(obj).encode(), "application/json", code)

    def _html(self, text, code=200, frame_self=False):
        self._send(text.encode(), "text/html; charset=utf-8", code, frame_self)

    def _read_body(self):
        """A JSON object, or None for anything malformed or oversized (V8)."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n < 0 or n > MAX_BODY:
            return None
        if n == 0:
            return {}
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError, OSError):
            return None
        return data if isinstance(data, dict) else None

    def do_GET(self):
        if not self._local_ok() or self._cross_site_costly():
            self._json({"error": "forbidden"}, 403)
            return
        if self.path == "/" or self.path.startswith("/index"):
            self._html(PAGE.replace("__ASTRO_TOKEN__", TOKEN).replace("__ASTRO_BOOT__", BOOT)
                       .replace("__STATUS_TIP__", STATUS_TIP))
        elif self.path == "/api/ping":
            self._json({"ok": True, "app": "astro-import", "version": APP_VERSION,
                        "instance": INSTANCE})
        elif self.path == "/api/state":
            snap = APP.snapshot()
            snap["boot"] = BOOT
            snap["version"] = APP_VERSION
            self._json(snap)
        elif self.path == "/api/status":
            STATUS.ready.wait(5)               # just after start: the first computation
            self._json(STATUS.value if STATUS.value is not None
                       else eng.status_unknown("still working it out"))
        elif self.path == "/api/observatory/status":
            # 1.7.2: the Observatory page polls this (cheap, cached by the files'
            # mtimes) to know when its record changed or a rebuild is running
            self._json({"generatedAtIso": _observatory_stamp(),
                        "rebuilding": APP.status == "rebuilding", "busy": APP.status})
        elif self.path == "/api/report-text":
            self._json({"text": APP.report_text or ""})
        elif self.path == "/archive" or self.path.startswith("/archive?"):
            # Astro Desk: the same page, opened on its Archive tab (AstroLog's
            # "Open in Astro Desk" link lands here with ?target=&code=&scope=)
            self._html(PAGE.replace("__ASTRO_TOKEN__", TOKEN).replace("__ASTRO_BOOT__", BOOT)
                       .replace("__STATUS_TIP__", STATUS_TIP))
        elif self.path == "/api/starfront/console":
            # 1.13.0: the live terminal (small: the end of one log)
            self._json(starfront_console())
        elif self.path == "/api/starfront/page":
            # 1.11.0: the Starfront page's document (small files only; never the ledger)
            try:
                doc = eng.starfront_page_doc() if callable(getattr(eng, "starfront_page_doc", None)) else None
            except Exception as e:
                doc = {"error": f"The Starfront page could not be read: {e}"}
            if doc is None:
                doc = {"error": "This importer has no Starfront page yet: update it."}
            # 1.16.0: whether THIS computer can look at the telescope (a Mac cannot: the scan is the PC's)
            _can_scan = _starfront_scan_fn() is not None and _starfront_scan_here()
            doc["canScan"] = _can_scan
            doc["scanWhy"] = "" if _can_scan else ("This importer has no Starfront scan yet." if _starfront_scan_fn() is None
                                                   else "The telescope is read from the PC, not from this computer.")
            doc["canPull"] = _starfront_pull_why() is None
            doc["pullWhy"] = _starfront_pull_why() or ""
            doc["childRunning"] = _starfront_child_alive()
            self._json(doc)
        elif self.path == "/api/projects":
            # The project layer's own file (projects.json, written by
            # --projects). Read-only; None when it hasn't been built yet.
            try:
                doc = eng.load_projects(prefer_published=True)
            except Exception:
                doc = None
            why = None
            if doc is None:
                why = "missing" if not os.path.exists(
                    os.path.join(eng.STATE_DIR, "projects.json")) else "unreadable"
            # 1.11.6: a dataset can be marked ready only on the computer whose own list this is
            # (the mark lives in that computer's capture-state.json)
            own = bool(doc) and not ((doc.get("sources") or {}).get("published_by"))
            self._json({"ok": doc is not None, "why": why, "projects": doc, "canMark": own,
                        "sides": APP._sides(),
                        "opener": "Explorer" if eng.IS_WINDOWS else "Finder",
                        "command": eng.PROJECTS_COMMAND_HINT})
        elif self.path.startswith("/api/finals/thumb?"):
            # 1.15.0: the preview on a Done card (the Observatory page and the To process tab)
            rel = (urllib.parse.parse_qs(self.path.split("?", 1)[1]).get("rel") or [""])[0]
            data, ctype = final_thumb(rel)
            if data is None:
                self._json({"ok": False, "error": ctype}, 404)
            else:
                self._send(data, ctype, 200, frame_self=True)
        elif self.path == "/api/finals/recent":
            try:
                self._json(eng.finals_recent())
            except Exception as e:
                self._json({"ok": False, "files": [], "why": str(e)})
        elif self.path == "/api/archive/index":
            try:
                self._json(eng.archive_index())
            except Exception as e:
                self._json({"error": f"archive unavailable: {e}"}, 500)
        elif self.path.startswith("/api/archive/list?"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            listing = eng.archive_folder_listing((query.get("rel") or [""])[0])
            if listing is None:
                self._json({"error": "not a folder in the archive"}, 404)
            else:
                self._json(listing)
        elif self.path == "/observatory" or self.path.startswith("/observatory?"):
            # The Observatory (1.7.0): the Astro Archive Observatory's page, filled
            # from observatory.json, which --projects (and the Refresh button, the
            # ship, the PC's nightly job) writes beside projects.json. On the Mac
            # the PC's published copy wins while it is recent (it sees the masters
            # and the finished pictures). Framed by its own tab, so always framable;
            # a problem is a readable note, never a refused frame.
            try:
                dataset = eng.load_observatory(prefer_published=True)
                if isinstance(dataset, dict):
                    # 1.7.2: what is still on a camera is THIS computer's last scan, even
                    # when the record served is the PC's published copy
                    pend = eng.read_scan_summary()
                    if pend is not None:
                        dataset["pendingImport"] = pend
                    # phase 2 (PHASE2-CONTRACT): this computer's live safety facts for the
                    # page's status line, and its Space figures for the Data checks, both
                    # from the panel's caches (SafeStatus, DashboardCache): nothing is
                    # worked out on this thread
                    dataset["status"] = observatory_status(dataset, pend, STATUS.value)
                    dataset["space"] = DASH.space
                if "json=1" in urllib.parse.urlsplit(self.path).query.split("&"):
                    # 1.7.2: the dataset alone, for the page's in-place refresh
                    self._json(dataset if dataset is not None else {"error": "not built yet"},
                               200 if dataset is not None else 404)
                    return
                if dataset is None:
                    corrupt = False
                    try:
                        corrupt = bool(getattr(eng.State(), "ledger_corrupt", False))
                    except Exception:
                        pass
                    self._html(_note_page(
                        "This computer's ledger can't be read, so the Observatory can't be worked out; "
                        "see the Activity log." if corrupt else
                        "The Observatory hasn't been worked out on this computer yet. Press Refresh "
                        "now (above), or run --projects in Terminal: it reads your records and writes "
                        "the To process list and this page's data.", "Observatory"), frame_self=True)
                    return
                if not dataset.get("targets"):
                    warns = [w for w in (dataset.get("warnings") or []) if isinstance(w, str)]
                    self._html(_note_page(
                        "Nothing to show yet: no light frames in this computer's ledger"
                        + ("" if dataset.get("snapshotRows") else
                           f" and no snapshot from the {'PC' if eng.ship_sides()[1] == 'pc' else 'Mac'} on the archive")
                        + ". The Observatory fills in once frames have been imported and shipped."
                        + ((" Warnings: " + " ".join(warns)) if warns else ""), "Observatory"), frame_self=True)
                    return
                try:
                    page = eng.observatory_html(dataset)
                except (OSError, ValueError) as e:
                    self._html(_note_page(f"The Observatory page (astro-observatory.html) isn't beside the "
                                          f"engine: {e}. Please {eng._template_fix_hint()}.", "Observatory"),
                               500, frame_self=True)
                    return
                self._html(page, frame_self=True)
            except Exception as e:
                self._html(_note_page(f"The Observatory couldn't be shown ({e}).", "Observatory"), 500, frame_self=True)
        elif self.path == "/dashboard" or self.path.startswith("/dashboard?"):
            # The Ledger tab (Dashboard until phase 2; the route keeps its name
            # for bookmarks). Framable always (it lives in the panel's own tab): a
            # reply that forbids framing shows as "refused to connect". Served
            # from the file the worker last built (DashboardCache), never
            # built here: a click costs nothing (1.7.1 review).
            DASH.wait_fresh(5)
            kind, what = DASH.result or (None, None)
            if kind == "file":
                try:
                    with open(what, encoding="utf-8") as f:
                        self._html(_ledger_face(f.read()), frame_self=True)
                except OSError as e:
                    self._html(_note_page(f"The dashboard couldn't be read ({e})."), 500, frame_self=True)
            elif kind == "note":
                self._html(_note_page(what), frame_self=True)
            elif kind == "error":
                self._html(_note_page(what), 500, frame_self=True)
            else:
                self._html(_note_page("The dashboard is being worked out from your records; "
                                      "it shows here in a moment."), frame_self=True)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._local_ok() or not self._post_ok():
            self._json({"error": "forbidden"}, 403)
            return
        body = self._read_body()
        if body is None:
            self._json({"error": "bad request"}, 400)
            return
        if self.path == "/api/scan":
            self._json(_started(APP.do_scan()))
        elif self.path == "/api/import":
            names = body.get("names") or []
            decisions = body.get("calDecisions") or {}
            if not isinstance(names, list) or not all(isinstance(x, str) for x in names) \
                    or not isinstance(decisions, dict) \
                    or not all(isinstance(m, dict) for m in decisions.values()):
                self._json({"started": False, "error": "bad request"}, 400)
            elif not names:
                self._json({"started": False, "error": "no targets selected"}, 400)
            else:
                self._json(_started(APP.do_import(names, decisions)))
        elif self.path == "/api/report":
            self._json(_started(APP.do_report()))
        elif self.path == "/api/starfront/scan":
            # Starfront (phase 1): Scan now, read only; no camera needed
            self._json(_started(APP.do_starfront_scan()))
        elif self.path == "/api/starfront/pull":
            project, rehash, anyway = body.get("project"), body.get("rehashOnly", False), body.get("ignoreRoof", False)
            busy_ok = body.get("evenIfBusy", False)
            if not isinstance(project, str) or not all(isinstance(v, bool) for v in (rehash, anyway, busy_ok)):
                self._json({"started": False, "error": "bad request"}, 400)
            else:
                r = starfront_start_pull(project, rehash_only=rehash, ignore_roof=anyway, even_if_busy=busy_ok)
                self._json(r, 200 if r.get("started") else 409)
        elif self.path == "/api/starfront/roof":
            r = starfront_check_roof()
            self._json(r, 200 if r.get("started") or r.get("soon") else 409)
        elif self.path == "/api/starfront/file-and-check":
            r = starfront_file_and_check()
            self._json(r, 200 if r.get("started") else 409)
        elif self.path == "/api/starfront/stop":
            r = starfront_stop()
            self._json(r, 200 if r.get("ok") else 409)
        elif self.path == "/api/starfront/ignore-roof":
            on = body.get("on")
            if not isinstance(on, bool):
                self._json({"ok": False, "error": "bad request"}, 400)
            else:
                self._json(starfront_ignore_roof(on))
        elif self.path == "/api/discard":
            name, night, reason = body.get("name"), body.get("night"), body.get("reason")
            if not isinstance(name, str) or not name.strip() \
                    or not isinstance(night, (str, type(None))) \
                    or not isinstance(reason, (str, type(None))):
                self._json({"started": False, "error": "no target named"}, 400)
            else:
                self._json(_started(APP.do_discard(name.strip(), night or None,
                                                   (reason or "")[:500])))
        elif self.path == "/api/skip":
            name, skip = body.get("name"), body.get("skip")
            if not isinstance(name, str) or not name.strip() or not isinstance(skip, bool):
                self._json({"started": False, "error": "bad request"}, 400)
            else:
                self._json(_started(APP.do_skip(name.strip(), skip)))
        elif self.path == "/api/clear":
            name = body.get("name")
            if not isinstance(name, str) or not name.strip():
                self._json({"started": False, "error": "bad request"}, 400)
            else:
                self._json(_started(APP.do_clear(name.strip())))
        elif self.path == "/api/eject":
            self._json(_started(APP.do_eject()))
        elif self.path in ("/api/archive/open", "/api/archive/siril"):
            # Astro Desk opens folders and image files inside the archive only,
            # and never runs anything it finds there (no programs or shortcuts)
            rel = body.get("rel")
            path = eng.archive_resolve(rel) if isinstance(rel, str) else None
            if not path or not os.path.exists(path):
                self._json({"ok": False, "error": "not in the archive"}, 400)
            elif os.path.isdir(path) and _app_bundle(path):
                # a folder named *.app (or with Contents/Info.plist) is a program
                # to macOS: "open" would run it (1.7.1 review)
                self._json({"ok": False, "error": "that folder is an application; it isn't opened from here"}, 400)
            elif self.path == "/api/archive/siril":
                if not os.path.isdir(path):
                    self._json({"ok": False, "error": "Siril starts in a folder"}, 400)
                elif not eng.siril_workdir(rel)[0]:
                    self._json({"ok": False, "error": "Siril was not started: " + str(eng.siril_workdir(rel)[1])}, 400)
                elif eng.launch_app(eng.SIRIL_EXE, ["-d", eng.siril_workdir(rel)[0]]):
                    # 1.12.0: with a processing folder set, Siril works there, never in the archive
                    self._json({"ok": True, "workdir": eng.siril_workdir(rel)[0]})
                else:
                    self._json({"ok": False, "error": f"Siril wasn't found at {eng.SIRIL_EXE}. "
                                "Put the path to siril.exe in config.json as ASTRO_SIRIL_EXE."}, 400)
            elif os.path.isfile(path) and \
                    os.path.splitext(path)[1].lower() not in eng.DESK_OPENABLE:
                self._json({"ok": False, "error": "that kind of file isn't opened from here"}, 400)
            elif not (os.path.isdir(path) or os.path.isfile(path)):
                self._json({"ok": False, "error": "not a folder or file"}, 400)
            else:
                if eng.open_path(path):
                    self._json({"ok": True, "abs": path})
                else:
                    self._json({"ok": False, "error": f"{'Windows' if eng.IS_WINDOWS else 'macOS'} "
                                f"couldn't open {os.path.basename(path)}; see the Activity log."}, 500)
        elif self.path == "/api/finals/open":
            # 1.15.0: open a finished picture (or its folder) in the computer's own viewer.
            # Only a picture inside Final Astro Images, found through the engine's one gate.
            rel = body.get("rel")
            path = eng.finals_resolve(rel) if isinstance(rel, str) else None
            if not path or body.get("folder") not in (None, True, False):
                self._json({"ok": False, "error": "not a picture in Final Astro Images"}, 400)
            else:
                what = os.path.dirname(path) if body.get("folder") else path
                if eng.open_path(what):
                    self._json({"ok": True, "abs": what})
                else:
                    self._json({"ok": False, "error": f"{'Windows' if eng.IS_WINDOWS else 'macOS'} "
                                f"couldn't open {os.path.basename(what)}; see the Activity log."}, 500)
        elif self.path in ("/api/projects/capture-state", "/api/projects/mark"):
            # 1.11.6, the To process tab's "Ready to process now": write the one
            # human-set fact for one dataset, then work the list out again.
            # 1.15.0, /api/projects/mark: done / printed / a linked picture, the same way.
            is_mark = self.path == "/api/projects/mark"
            key, word = body.get("key"), body.get("what" if is_mark else "state")
            mrel = body.get("rel") if is_mark else None
            if not isinstance(key, str) or not isinstance(word, str) or len(key) > 400 \
                    or not (mrel is None or (isinstance(mrel, str) and len(mrel) <= 1000)):
                self._json({"ok": False, "error": "bad request"}, 400)
                return
            if not APP.oplock.acquire(blocking=False):
                self._json({"ok": False, "error": f"The importer is busy ({APP.status}); try again "
                            "when it has finished."}, 409)
                return
            APP.status = "rebuilding"
            try:
                ok, words = eng.set_project_mark(key, word, mrel) if is_mark else eng.set_capture_state(key, word)
                if not ok:
                    self._json({"ok": False, "error": words}, 409)
                    return
                APP.logline(words)
                buf = io.StringIO()
                eng.PROMPT_FN = lambda q: None
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    try:
                        got = eng.run_projects(eng.State())
                    except SystemExit as e:
                        got = None
                        buf.write(f"stopped: {e}\n")
                APP.write(buf.getvalue())
                self._json({"ok": True, "words": words, "rebuilt": got is not None})
            except Exception as e:
                self._json({"ok": False, "error": f"The mark could not be set: {e}"}, 500)
            finally:
                eng.PROMPT_FN = None
                APP.status = "idle"
                APP.oplock.release()
        elif self.path == "/api/projects/rebuild":
            # The Refresh button: rebuild projects.json here and now. The
            # engine's own command, in this process; reads, writes that one
            # file. One at a time, never while an import or ship runs.
            if not APP.oplock.acquire(blocking=False):
                self._json({"ok": False, "error": f"The importer is busy ({APP.status}); try again "
                            "when it has finished."}, 409)
                return
            APP.status = "rebuilding"       # the page shows it, and refuses nothing silently

            def no_card(q):
                # a question has no card here: the engine takes its safe default
                APP.logline("⚠ The rebuild asked a question it can't ask here; answered with its "
                            f"default: {str(q.get('prompt', ''))[:120]}")
                return None
            try:
                eng.PROMPT_FN = no_card
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    try:
                        got = eng.run_projects(eng.State())
                    except SystemExit as e:
                        got = None
                        buf.write(f"stopped: {e}\n")
                said = buf.getvalue()
                APP.write(said)
                self._json({"ok": got is not None, "said": said[-2000:]})
            except Exception as e:
                self._json({"ok": False, "error": f"The list couldn't be rebuilt: {e}"}, 500)
            finally:
                eng.PROMPT_FN = None
                APP.status = "idle"
                APP.oplock.release()
                DASH.refresh()
        elif self.path == "/api/answer":
            qid, value = body.get("id"), body.get("value", "")
            if qid is None or not isinstance(value, (str, int, float)):
                # an answer must name the card it answers (V1/T6)
                self._json({"ok": False, "error": "question id required"}, 400)
            else:
                self._json({"ok": bool(APP.answer(str(value), qid=qid))})
        elif self.path == "/api/quit":
            # only when idle: never mid-operation, never with a card on
            # screen (U8). Holding oplock, no new operation can start.
            if APP.question is not None or not APP.oplock.acquire(blocking=False):
                self._json({"ok": False, "reason": "busy"}, 409)
            else:
                self._json({"ok": True})
                srv = self.server

                def stop():
                    srv.shutdown()
                    srv.server_close()
                    APP.oplock.release()
                threading.Thread(target=stop, daemon=True).start()
        else:
            self._json({"error": "not found"}, 404)


# ═══════════════════════════════════════════════════════════════════════════
# The panel page — "instrument panel for the night sky"
# (dataviz reference palette for data colors; light + dark, dark is the hero)
# ═══════════════════════════════════════════════════════════════════════════

PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BrettjoAstro FITS Importer</title>
<link rel="icon" href='data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="%230b1020"/><circle cx="22" cy="24" r="1.6" fill="%23cfe0ff"/><circle cx="44" cy="16" r="1.1" fill="%23cfe0ff"/><circle cx="50" cy="38" r="1.4" fill="%23cfe0ff"/><circle cx="14" cy="44" r="1.1" fill="%23cfe0ff"/><path d="M32 14l4.2 10.6L47 28l-10.8 3.4L32 42l-4.2-10.6L17 28l10.8-3.4z" fill="%233987e5"/></svg>'>
<style>
:root{
  --page:#f4f5f8; --surface:#ffffff; --surface2:#f8f9fb;
  --ink:#101318; --ink2:#4d545f; --muted:#646a74;
  --line:rgba(16,19,24,.09); --line2:rgba(16,19,24,.14);
  --accent:#216bc6; --accent-ink:#ffffff;
  --good:#0ca30c; --warning:#b97900; --serious:#ad4c26;
  --chip1:#2a78d6; --chip2:#c94d1e; --chip3:#12855e;
  --star-op:.35; --shadow:0 10px 30px rgba(16,19,24,.06);
  --logbg:#0e1420; --logink:#c9d4e6;
}
@media (prefers-color-scheme: dark){:root{
  --page:#080b12; --surface:#10151f; --surface2:#0c1019;
  --ink:#eef2f9; --ink2:#aeb6c4; --muted:#7c8494;
  --line:rgba(238,242,249,.08); --line2:rgba(238,242,249,.16);
  --accent:#3987e5; --accent-ink:#ffffff;
  --good:#0ca30c; --warning:#fab219; --serious:#ec835a;
  --chip1:#3987e5; --chip2:#d95926; --chip3:#199e70;
  --star-op:.8; --shadow:0 14px 40px rgba(0,0,0,.45);
  --logbg:#0a0e16; --logink:#c9d4e6;
}}
*{box-sizing:border-box;margin:0}
html,body{height:100%}
body{font:14px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,"Segoe UI",sans-serif;
  background:var(--page);color:var(--ink);letter-spacing:.1px}
/* ── starfield ── */
#sky{position:fixed;inset:0;pointer-events:none;opacity:var(--star-op);z-index:0;
  background-image:
    radial-gradient(1.4px 1.4px at 8% 12%, #9db8e8 50%, transparent 51%),
    radial-gradient(1px 1px at 22% 68%, #8aa6d6 50%, transparent 51%),
    radial-gradient(1.6px 1.6px at 34% 28%, #cfe0ff 50%, transparent 51%),
    radial-gradient(1px 1px at 47% 82%, #9db8e8 50%, transparent 51%),
    radial-gradient(1.2px 1.2px at 58% 10%, #cfe0ff 50%, transparent 51%),
    radial-gradient(1px 1px at 66% 52%, #8aa6d6 50%, transparent 51%),
    radial-gradient(1.7px 1.7px at 78% 24%, #cfe0ff 50%, transparent 51%),
    radial-gradient(1px 1px at 86% 72%, #9db8e8 50%, transparent 51%),
    radial-gradient(1.2px 1.2px at 94% 40%, #8aa6d6 50%, transparent 51%),
    radial-gradient(1px 1px at 15% 90%, #cfe0ff 50%, transparent 51%),
    radial-gradient(1.3px 1.3px at 72% 92%, #9db8e8 50%, transparent 51%),
    radial-gradient(1px 1px at 40% 50%, #cfe0ff 50%, transparent 51%);
}
@media (prefers-color-scheme: light){#sky{filter:invert(.75) opacity(.5)}}
#twinkle{position:fixed;inset:0;pointer-events:none;z-index:0;opacity:var(--star-op);
  background-image:
    radial-gradient(2px 2px at 30% 18%, #ffffff 50%, transparent 51%),
    radial-gradient(1.8px 1.8px at 82% 60%, #ffffff 50%, transparent 51%),
    radial-gradient(2px 2px at 12% 55%, #ffffff 50%, transparent 51%);
  animation:tw 7s ease-in-out infinite}
@keyframes tw{0%,100%{opacity:calc(var(--star-op)*.25)}50%{opacity:var(--star-op)}}
.wrap{position:relative;z-index:1;max-width:min(1780px,96vw);margin:0 auto;padding:26px 30px 40px}
/* ── header ── */
header{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:20px}
.brand{display:flex;align-items:center;gap:12px}
.brand svg{width:34px;height:34px;flex:none}
.brand h1{font-size:20px;font-weight:700;letter-spacing:.2px}
.brand .sub{font-size:12.5px;color:var(--muted);margin-top:1px}
/* the status line (U9): green when safe, amber otherwise — mixed toward ink for contrast */
.brand .safe{font-size:12.5px;font-weight:600;margin-top:1px;
  color:color-mix(in srgb, var(--good) 75%, var(--ink))}
.brand .safe.warn{color:color-mix(in srgb, var(--warning) 75%, var(--ink))}
.brand .safe::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;
  background:currentColor;margin-right:6px;vertical-align:1px}
.pill{display:inline-flex;align-items:center;gap:7px;font-size:12.5px;font-weight:500;color:var(--ink2);
  border:1px solid var(--line2);border-radius:999px;padding:5px 12px;background:var(--surface)}
.dot{width:8px;height:8px;border-radius:50%;background:var(--muted)}
.dot.on{background:var(--good);box-shadow:0 0 0 3px color-mix(in srgb, var(--good) 22%, transparent)}
.dot.busy{background:var(--accent);animation:pulse 1.1s ease-in-out infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
.minimeter{width:84px;height:6px;border-radius:3px;overflow:hidden;display:inline-block;
  background:color-mix(in srgb, var(--ink) 12%, transparent);vertical-align:middle}
.minimeter>span{display:block;height:100%;background:var(--accent);border-radius:3px}
#scanEyebrow{display:flex;justify-content:space-between;align-items:baseline}
#scanEyebrow #scannedAt{font-weight:500;letter-spacing:.02em;text-transform:none;
  color:var(--muted);font-size:12.5px}
.spacer{flex:1}
.hbtns{display:inline-flex;gap:16px;flex:none;white-space:nowrap}
button{font:inherit;font-weight:500;border:1px solid var(--line2);background:var(--surface);
  color:var(--ink);border-radius:9px;padding:8px 15px;cursor:pointer;transition:all .15s}
button:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}
button:disabled{opacity:.55;cursor:default}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink);
  font-weight:600;padding:11px 20px;border-radius:10px;font-size:14.5px;
  box-shadow:0 6px 18px color-mix(in srgb, var(--accent) 35%, transparent)}
button.primary:hover:not(:disabled){color:var(--accent-ink);filter:brightness(1.08)}
/* ── tabs (segmented) ── */
.tabs{display:inline-flex;background:var(--surface2);border:1px solid var(--line);
  border-radius:11px;padding:3px;gap:2px;margin-bottom:18px}
.tabs button{border:none;background:transparent;color:var(--ink2);border-radius:8px;padding:7px 18px}
.tabs button:hover{color:var(--ink)}
.tabs button.on{background:var(--surface);color:var(--ink);font-weight:600;
  box-shadow:0 2px 8px rgba(0,0,0,.14);border:1px solid var(--line)}
/* ── layout ── */
.cols{display:grid;grid-template-columns:minmax(440px,5fr) minmax(430px,7fr);gap:18px}
@media(max-width:1000px){.cols{grid-template-columns:minmax(0,1fr)}}
/* ── one-page app layout: page never scrolls, panes scroll inside ── */
@media(min-width:1001px){
  html,body{height:100%;overflow:hidden}
  .wrap{height:100vh;display:flex;flex-direction:column;overflow:hidden;
    padding-top:18px;padding-bottom:10px}
  header{margin-bottom:14px}
  .tabs{margin-bottom:12px}
  #tab-panel{flex:1;min-height:0;display:flex;flex-direction:column}
  .cols{flex:1;min-height:0}
  .cols>div:first-child{display:flex;flex-direction:column;min-height:0}
  .cols>div:first-child>.card:first-child{flex:1;min-height:0;overflow-y:auto}
  #logcard{min-height:0}
  #log{height:auto;flex:1;min-height:0}
  #tab-report{flex:1;min-height:0;overflow:auto}
  #tab-dash{flex:1;min-height:0}
  #tab-observatory{flex:1;min-height:0;display:flex;flex-direction:column}
  #tab-observatory iframe{flex:1;min-height:0}
  #tab-dash iframe{height:100%}
  .foot{margin-top:10px}
}
.ad-calmiss{color:var(--warn,#c65b32)}
/* ── Archive tab (Astro Desk, 1.6.0) ── */
.ad-cols{display:grid;grid-template-columns:minmax(380px,1fr) minmax(400px,1fr);gap:18px}
/* 1.17.0: the To process tab after the review of 5 Dec 2026 */
#tab-archive button:focus-visible,#tab-archive a:focus-visible,#tab-archive input:focus-visible,#tab-archive select:focus-visible,#tab-archive summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
#deskProjects .tname a:focus-visible,#deskDetail .ad-file .nm a:focus-visible{outline-offset:-2px}
.ad-head .ad-search{flex:1 1 180px;min-width:150px;margin:0}
.ad-stages{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 4px}
.ad-stages .stage{font-size:12.5px;text-decoration:none;color:var(--ink);padding:2px 8px;border-radius:999px;border:1px solid var(--line2);background:var(--surface2);white-space:nowrap}
.ad-stages a.stage:hover{border-color:var(--accent)}
.ad-stages .stage .n{font-variant-numeric:tabular-nums;font-weight:650;margin-left:3px}
.ad-stages .stage.none{color:var(--muted);background:none}
.ad-how,.ad-warns{margin:8px 0 2px;font-size:12.5px;color:var(--muted)}
.ad-how summary,.ad-warns summary{cursor:pointer}
.ad-warns.bad summary{color:var(--warning);font-weight:600}
.ad-worked{margin-top:12px}
.tlink{color:inherit;text-decoration:none}.tlink:hover{text-decoration:underline}
#deskProjects .ad-row{cursor:default;align-items:flex-start;padding:5px 10px}
#deskProjects .ad-row .tname{line-height:1.3}#deskProjects .ad-row .tmeta{font-size:12.5px;line-height:1.35}
.ad-row .tmain{flex:1;min-width:0}
.ad-row .tmeta{display:flex;flex-wrap:wrap;gap:2px 7px;align-items:center;margin-top:0}
.ad-row .tnote{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:0;font-size:12.5px;line-height:1.4}
.ad-row .tstats{flex:none;text-align:right}
.ad-row .tstats .small{white-space:nowrap}
.ad-row .ad-thumb{width:46px;height:46px;padding:0}
#deskProjects .ad-row>button.ad-thumb{padding:0}
.ad-row .ad-fin{margin-top:0;gap:0 12px;line-height:1.4}
.ad-row .ad-fin .ad-mark,.ad-row .ad-fin .ad-marked{margin:0;padding:0}
.ad-row .ad-fin .ad-marked{display:inline-flex;font-size:12.5px}
.ad-row .ad-fin button:disabled{color:var(--muted);text-decoration:none;cursor:default}
.ad-row .ad-fin button{font-size:12.5px}
.ad-worked button{margin-left:6px;padding:2px 9px;font-size:12.5px;border-radius:8px}
.ad-stages{gap:4px}.ad-hereonly{margin-left:auto}
.ad-head select{max-width:150px}.ad-head .ad-search{flex:1 1 120px;min-width:110px}
#deskProjects details.ad-sec{margin-top:6px}#deskProjects .ad-sec .eyebrow{margin-bottom:0}
.ad-back{display:none;margin-bottom:10px}
.ad-state2{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;margin:8px 0 2px;padding:8px 12px;border-radius:10px;background:var(--surface2);border:1px solid var(--line);font-size:13px}
.ad-state2 b{font-size:14px}.ad-state2 span{color:var(--ink2)}
.ad-state2.st-ready_to_process{border-color:var(--accent)}.ad-state2.st-done{border-color:var(--good)}
.ad-nums{display:flex;flex-wrap:wrap;gap:6px 22px;margin:12px 0 6px}
.ad-nums .n b{display:block;font-size:17px;font-weight:650;font-variant-numeric:tabular-nums}
.ad-nums .n span{font-size:12.5px;color:var(--muted)}
.ad-line{display:flex;gap:12px;align-items:flex-start;padding:7px 0;border-top:1px solid var(--line);font-size:13px}
.ad-line .k{flex:none;width:118px;color:var(--muted)}
.ad-finrow{display:flex;gap:10px;align-items:flex-start}.ad-finrow .mt{color:var(--muted);font-size:12.5px}
.ad-line .printed{background:#e5f4e4;color:#1d5a23;border-radius:999px;padding:1px 9px;font-weight:600}
#deskActs{margin-top:12px;flex-wrap:wrap}
@media(max-width:1000px){
  .ad-cols.detail-open>.card:first-child{display:none}
  .ad-cols:not(.detail-open)>#deskDetail{display:none}
  .ad-back{display:inline-block}
}
@media(max-width:1000px){.ad-cols{grid-template-columns:minmax(0,1fr)}}
@media(min-width:1001px){
  #tab-archive{flex:1;min-height:0;display:flex;flex-direction:column}
  .ad-cols{flex:1;min-height:0}
  .ad-cols>.card{min-height:0;overflow-y:auto}
}
.ad-rowmsg{font-size:12.5px;margin:-4px 10px 8px;color:var(--muted)}
.ad-rowmsg.bad{color:var(--serious,#dc2626)}
.ad-legend{font-size:12.5px;color:var(--muted);margin:4px 0 8px;line-height:1.45}
.ad-warn{font-size:13px;margin:6px 0;padding:7px 10px;border-radius:8px;background:rgba(245,158,11,.14);border:1px solid rgba(245,158,11,.5)}
.ad-head{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:2px 0 6px}
.ad-head select{font:inherit;padding:4px 8px;border-radius:8px;border:1px solid var(--line2);background:var(--surface2);color:var(--ink)}
details.ad-sec>summary{cursor:pointer;list-style:none}
details.ad-sec>summary::-webkit-details-marker{display:none}
details.ad-sec>summary::before{content:"▸ ";opacity:.6}
details.ad-sec[open]>summary::before{content:"▾ "}
.tnote{font-size:13px;color:var(--muted);margin-top:2px}
#staleBar{position:sticky;top:0;z-index:50;padding:10px 14px;background:#fde68a;color:#422006;font-size:14px;display:flex;gap:12px;align-items:center}
#staleBar button{font:inherit;padding:5px 10px;border-radius:8px;border:1px solid #92400e;background:#fff;color:#422006;cursor:pointer}
.ad-search{width:100%;font:inherit;padding:8px 11px;border-radius:9px;border:1px solid var(--line2);
  background:var(--surface2);color:var(--ink);margin:6px 0 8px}
.ad-opt{display:flex;align-items:center;gap:7px;font-size:12.5px;color:var(--ink2);margin-bottom:8px}
.ad-note{font-size:12.5px;color:var(--muted);margin-bottom:6px}
.ad-row{display:flex;align-items:center;gap:10px;padding:9px 10px;border-radius:10px;
  border:1px solid transparent;cursor:pointer}
.ad-row:hover{background:var(--surface2);border-color:var(--line)}
.ad-row.on{background:var(--surface2);border-color:var(--accent)}
.ad-row .tmain .tname{font-size:15px}
.ad-state{font-size:12.5px;font-weight:650;padding:2px 8px;border-radius:999px;color:#fff;white-space:nowrap}
.ad-state.todo{background:#7a849b}.ad-state.captured{background:#5f4fbe}.ad-state.stacked{background:#8f80ea}
.ad-state.processing{background:#beb3fa;color:#1d1640}.ad-state.complete{background:#0ca30c}
.ad-state.none{background:transparent;color:var(--muted);border:1px solid var(--line2)}
.ad-title{font-size:22px;font-weight:700;letter-spacing:-.01em;margin:2px 0 6px}
.ad-facts{font-size:13px;color:var(--ink2);margin:8px 0;font-variant-numeric:tabular-nums}
.ad-path{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}
.ad-path code{font:12.5px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--surface2);
  border:1px solid var(--line);border-radius:8px;padding:6px 9px;word-break:break-all;flex:1;min-width:220px}
.ad-btns{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0 4px}
.ad-hint{font-size:12.5px;color:var(--muted);margin:6px 0 12px}
.ad-sec{margin-top:16px}
.ad-sec .eyebrow{margin-bottom:6px}
.ad-file{display:flex;align-items:center;gap:10px;padding:6px 8px;border-radius:8px;font-size:13px}
.ad-file:hover{background:var(--surface2)}
.ad-file .nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ad-file .mt{color:var(--muted);font-size:12.5px;font-variant-numeric:tabular-nums;white-space:nowrap}
.ad-file button{padding:4px 11px;font-size:12.5px;border-radius:8px}
.ad-row>button{flex:none;padding:4px 11px;font-size:12.5px;border-radius:8px}
.ad-nowhere{flex:none;font-size:12.5px;color:var(--muted)}
/* 1.11.6: where a dataset's frames are, as badges; the "only on this computer" switch; the hand-set mark */
.chip.where{padding:1px 8px;border-radius:999px;font-size:12.5px;font-weight:600;border:1px solid color-mix(in srgb,var(--muted) 45%,transparent);color:var(--ink2);background:transparent}
.chip.where.here{background:#0a7a0a;border-color:#0a7a0a;color:#fff}
.chip.where.arch{background:color-mix(in srgb,var(--accent) 14%,var(--surface));border-color:color-mix(in srgb,var(--accent) 45%,transparent);color:var(--ink)}
.chip.where.none{border-style:dashed}
.ad-hereonly{display:inline-flex;gap:6px;align-items:center;font-size:12.5px;cursor:pointer}
.ad-mark{margin-top:6px;padding:3px 10px;font-size:12.5px;border-radius:8px;white-space:nowrap}
.ad-marked{font-size:13px;color:var(--ink2);margin-top:5px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.ad-marked button{background:none;border:0;padding:0;color:var(--accent);text-decoration:underline;text-underline-offset:2px;font-size:12.5px;cursor:pointer}
/* 1.15.0: the finished picture on a row, the printed tick, the chooser */
.ad-thumb{flex:none;width:64px;height:64px;padding:0;border-radius:8px;overflow:hidden;border:1px solid var(--line);background:var(--surface2);cursor:pointer;position:relative}
.ad-thumb img{width:100%;height:100%;object-fit:cover;display:block}
.ad-thumb span{display:none;position:absolute;inset:0;align-items:center;justify-content:center;font-size:12.5px;color:var(--ink2);text-transform:uppercase}
.ad-thumb.noimg img{display:none}.ad-thumb.noimg span{display:flex}
.ad-fin{font-size:13px;color:var(--ink2);margin-top:5px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.ad-fin button{background:none;border:0;padding:0;color:var(--accent);text-decoration:underline;text-underline-offset:2px;font-size:12.5px;cursor:pointer}
.ad-fin .donepill{background:#e5f4e4;color:#1d5a23;border-radius:999px;padding:1px 9px;font-weight:600}
#deskProjects .ad-row.just+.ad-rowmsg{margin-top:5px}
#deskProjects .ad-row.just+.ad-rowmsg:not(.bad){color:#1d5a23;font-weight:600}
#deskProjects .ad-note{overflow-wrap:anywhere}
#finPick .pic small{font-size:12.5px}
#deskProjects .ad-row.just{border-color:var(--good);box-shadow:0 0 0 3px color-mix(in srgb,var(--good) 25%,transparent)}
.ad-fin .printed{background:#e5f4e4;color:#1d5a23;border-radius:999px;padding:1px 9px;font-weight:600}
#finPick{position:fixed;inset:0;background:rgba(10,12,24,.55);z-index:50;display:flex;align-items:center;justify-content:center;padding:20px}
#finPick .box{background:var(--card,#fff);border-radius:14px;max-width:880px;width:100%;max-height:86vh;display:flex;flex-direction:column;padding:16px 18px}
#finPick h3{margin:0 0 4px}#finPick .grid{overflow:auto;display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin-top:10px;padding:2px}
#finPick .pic b,#finPick .pic small{overflow-wrap:anywhere}
#finPick .pic{min-width:0;display:flex;flex-direction:column;gap:4px;padding:6px;border:1px solid var(--line);border-radius:10px;background:none;cursor:pointer;text-align:left;font-size:12.5px}
#finPick .pic:hover,#finPick .pic:focus-visible{border-color:var(--accent)}
#finPick .pic .ad-thumb{width:100%;height:110px;cursor:inherit}#finPick .pic small{color:var(--ink2)}
#deskProjects .ad-sec:first-of-type{margin-top:8px}
#deskMsg{min-height:18px;font-size:12.5px;margin-top:6px}
#deskCount{text-transform:none;letter-spacing:.02em;font-variant-numeric:tabular-nums}
#deskMsg.bad{color:color-mix(in srgb, var(--serious) 80%, var(--ink))}
.card{background:var(--surface);border:1px solid var(--line);border-radius:16px;
  padding:18px 20px;box-shadow:var(--shadow)}
.eyebrow{font-size:12.5px;font-weight:650;letter-spacing:.09em;text-transform:uppercase;
  color:var(--muted);margin-bottom:10px}
/* ── targets ── */
.trow{display:flex;align-items:center;gap:13px;padding:11px 12px;border-radius:12px;
  border:1px solid transparent;transition:all .12s}
.trow:hover{background:var(--surface2);border-color:var(--line)}
.trow + .trow{margin-top:2px}
.elsw{color:var(--muted);font-size:12.5px}
.bak.part{color:var(--warn,#b36b00)}
.scannote.rec{color:var(--muted)}
.scannote.rec.stale{color:var(--warn,#b36b00)}
.cb{appearance:none;width:21px;height:21px;border:1.5px solid var(--line2);border-radius:7px;
  background:var(--surface);cursor:pointer;flex:none;position:relative;transition:all .12s}
.cb:checked{background:var(--accent);border-color:var(--accent)}
.cb:checked::after{content:"";position:absolute;left:6.5px;top:2.5px;width:5px;height:10px;
  border:solid #fff;border-width:0 2px 2px 0;transform:rotate(42deg)}
.tmain{flex:1;min-width:0}
.tname{font-weight:600;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tmeta{display:flex;gap:4px 8px;align-items:center;flex-wrap:wrap;margin-top:3px;font-size:13px;color:var(--muted)}
.tmeta .chip{white-space:nowrap;flex:none}
.chip{display:inline-flex;align-items:center;gap:5px;font-size:12.5px;font-weight:600;
  padding:2px 9px;border-radius:999px;color:#fff}
.chip.c1{background:var(--chip1)}.chip.c2{background:var(--chip2)}.chip.c3{background:var(--chip3)}
.chip.plain{background:transparent;color:var(--muted);border:1px solid var(--line2);font-weight:500}
.tstats{text-align:right;font-variant-numeric:tabular-nums;flex:none}
.tstats .big{font-size:16px;font-weight:650}
.tstats .small{font-size:12.5px;color:var(--muted);margin-top:1px}
/* ── all-clear state ── */
.clear{display:flex;flex-direction:column;align-items:center;text-align:center;padding:34px 10px 30px}
.clear .ring{width:64px;height:64px;border-radius:50%;display:flex;align-items:center;justify-content:center;
  background:color-mix(in srgb, var(--good) 14%, transparent);margin-bottom:14px}
.clear .ring svg{width:32px;height:32px}
.clear b{font-size:16.5px;font-weight:650}
.clear span{color:var(--muted);font-size:13px;margin-top:4px}
/* ── storage ── */
.meter{height:9px;border-radius:5px;background:color-mix(in srgb, var(--ink) 9%, transparent);
  overflow:hidden;margin:9px 0 7px}
.meter>div{height:100%;background:linear-gradient(90deg,var(--accent),color-mix(in srgb, var(--accent) 65%, #7db4f0));border-radius:5px}
.legend{display:flex;gap:16px;font-size:12.5px;color:var(--muted)}
.legend i{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:5px}
/* ── activity ── */
#logcard{display:flex;flex-direction:column}
#livebarbox{display:none;margin-bottom:10px}
#livebarlabel{font-size:12.5px;color:var(--ink2);margin-bottom:5px;display:flex;justify-content:space-between}
#livebar{height:8px;border-radius:4px;background:color-mix(in srgb, var(--ink) 9%, transparent);overflow:hidden}
#livebar>div{height:100%;background:var(--accent);border-radius:4px;transition:width .3s}
#log{background:var(--logbg);color:var(--logink);border:1px solid var(--line);border-radius:12px;
  padding:11px 13px;height:clamp(420px,calc(100vh - 430px),860px);overflow-y:auto;
  font:12.5px/1.5 ui-monospace,"SF Mono",Menlo,monospace}
#logQuiet{display:flex;gap:10px;align-items:center;font-size:13px;color:var(--ink2);margin:2px 0 6px}
#logLast{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px}
#logToggle{flex:none;padding:3px 10px;font-size:12.5px;border-radius:8px}
#logcard.quiet #log{display:none}
#logcard.quiet{flex:none}
#log .ll{white-space:pre-wrap;overflow-wrap:anywhere;padding-left:2ch;text-indent:-2ch;margin:1.5px 0}
#log .ok{color:#63c76a}#log .wa{color:#e8b34b}#log .er{color:#e8756b;font-weight:600}#log .hd{color:#8fb6f2}
#log .lr{border-top:1px solid color-mix(in srgb, var(--logink) 22%, transparent);margin:9px 2px}
#log .lsp{height:7px}
.result{font-size:12.5px;color:var(--ink2);margin-top:10px;min-height:18px}
.result.sfwarn{color:var(--serious)} .sfnote{font-size:12.5px;color:var(--muted)}
/* 1.11.0: the Starfront page (1.11.1: after three reviews: it scrolls, verdicts are colour blocks, rows stack when narrow) */
.linkish{background:none;border:0;color:var(--accent);padding:0 4px;cursor:pointer;font:inherit;font-size:12.5px}
@media(min-width:1001px){ #tab-starfront{flex:1;min-height:0;overflow-y:auto;padding:0 4px 12px} }
.sfpage{display:flex;flex-direction:column;gap:14px;max-width:1180px;margin:0 auto}
.sfpage .card{padding:16px 18px}
.sfmuted{color:var(--muted)}
.sfgood{color:color-mix(in srgb,var(--good) 75%,var(--ink))} .sfwarnc{color:color-mix(in srgb,var(--warning) 75%,var(--ink))}
.sfbad{color:color-mix(in srgb,var(--serious) 80%,var(--ink))}
.sfhead{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
.sfhead h2{margin:0;font-size:18px}
.sfrow{display:flex;gap:8px 16px;flex-wrap:wrap;align-items:center;margin-top:8px;font-size:13.5px}
.sfdot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;vertical-align:baseline;background:var(--muted)}
.sfdot.ok{background:var(--good)} .sfdot.warn{background:var(--warning)} .sfdot.bad{background:var(--serious)}
.sfbanner{margin-top:10px;padding:10px 12px;border-radius:10px;font-size:13.5px;font-weight:600;color:var(--ink);display:flex;gap:8px 14px;flex-wrap:wrap;align-items:center;
  border-left:6px solid var(--warning);background:color-mix(in srgb,var(--warning) 16%,var(--surface))}
.sfbanner.bad{border-left-color:#b3261e;background:color-mix(in srgb,#b3261e 14%,var(--surface))}
.sfmeter{position:relative;height:12px;border-radius:6px;background:color-mix(in srgb,var(--ink) 10%,transparent);overflow:hidden;min-width:120px;flex:1}
.sfmeter>i{position:absolute;left:0;top:0;bottom:0;background:var(--accent);border-radius:6px}
.sfmeter.big{height:18px;border-radius:9px} .sfmeter.big>i{border-radius:9px}
.sfmeter.good>i{background:var(--good)} .sfmeter.warn>i{background:var(--warning)}
.sfmeter.busy>i{width:100%!important;background-image:repeating-linear-gradient(45deg,transparent 0 10px,rgba(255,255,255,.28) 10px 20px);background-size:28px 28px;animation:sfstripe 1s linear infinite}
@keyframes sfstripe{from{background-position:0 0}to{background-position:28px 0}}
@media (prefers-reduced-motion:reduce){ .sfmeter.busy>i{animation:none} }
.sflive.on{border:2px solid var(--accent);background:color-mix(in srgb,var(--accent) 6%,var(--surface))}
.sflive.on .sfmeter.big{height:22px;border-radius:11px}
.sflive .sfpct{font-size:26px;font-weight:700;font-variant-numeric:tabular-nums;min-width:3.2ch;text-align:right}
.sflive .sfnums{font-variant-numeric:tabular-nums;font-size:13.5px;margin-top:6px}
button[data-sf="stop"]{border-color:var(--serious);color:color-mix(in srgb,var(--serious) 80%,var(--ink));font-weight:600}
button.sflink{background:none;border:0;padding:2px 0;color:var(--accent);text-decoration:underline;text-underline-offset:2px;font-size:12.5px;cursor:pointer}
.sfroofsw{display:inline-flex;gap:8px;align-items:center;flex-wrap:wrap}
.sfjobs{margin-top:12px;padding-top:12px;border-top:1px solid var(--border,rgba(128,128,128,.25));gap:10px;align-items:center;flex-wrap:wrap}
.sflive .sfbanner{margin-top:10px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
/* the roof, live (1.11.5): a small observatory whose roof slides, two clocks, a day of roof history */
.setupbad{margin-top:6px;padding:8px 12px;border-radius:10px;background:#b3261e;color:#fff;font-size:13px;font-weight:600;max-width:760px;line-height:1.35}
.sfsky{padding:16px 18px}
.sfskytop{display:grid;grid-template-columns:auto minmax(190px,1.3fr) minmax(150px,1fr) minmax(150px,1fr);gap:14px 22px;align-items:center}
.sfroofart{width:168px;height:101px;display:block;border-radius:12px}
.sfroofart .sky{fill:#bfe0ff}.sfsky.night .sfroofart .sky{fill:#0d1730}
.sfroofart .ground{fill:#7a8a6a}.sfsky.night .sfroofart .ground{fill:#1c2a22}
.sfroofart .wall{fill:#e9ecf1;stroke:#9aa3b2;stroke-width:1.2}.sfsky.night .sfroofart .wall{fill:#3a4356;stroke:#566079}
.sfroofart .rail,.sfroofart .post{fill:#8a93a3}
.sfroofart .lid path{fill:#c2493b;stroke:#8f3227;stroke-width:1.2;stroke-linejoin:round}
.sfroofart .lid{transition:transform 1.6s cubic-bezier(.2,.75,.2,1)}
.sfroofart.open .lid{transform:translateX(50px)}
.sfroofart .scope .body,.sfroofart .scope .arm rect{fill:#1d2129;stroke:#0c0e12;stroke-width:.8}
.sfsky.night .sfroofart .scope .body,.sfsky.night .sfroofart .scope .arm rect{fill:#e4e8ef;stroke:#aab2c0}
.sfroofart .scope .base{fill:#0c0e12}.sfsky.night .sfroofart .scope .base{fill:#aab2c0}
.sfroofart .scope .lens{fill:#8fc1ff;stroke:#2a78d6;stroke-width:1}
.sfroofart .scope .led{fill:#3ddc84}
/* the arm: folded into the body while the roof is closed, swung up when it is open */
.sfroofart .scope .arm{transform-origin:66px 60px;transition:transform 1.6s cubic-bezier(.2,.75,.2,1);transform:rotate(0deg) scaleY(.2)}
.sfroofart.open .scope .arm{transform:rotate(-24deg) scaleY(1)}
.sfroofart .sun{fill:#ffd24a}.sfsky.night .sfroofart .sun{display:none}
.sfroofart .stars{display:none}.sfsky.night .sfroofart .stars{display:block}
.sfroofart .stars circle{fill:#fff;animation:sftwinkle 3.2s ease-in-out infinite}
.sfroofart .stars circle:nth-child(2n){animation-delay:1.1s}.sfroofart .stars circle:nth-child(3n){animation-delay:2s}
.sfroofart.unknown .lid{opacity:.45}
@keyframes sftwinkle{0%,100%{opacity:.35}50%{opacity:1}}
.sfroofstate{font-size:34px;font-weight:800;line-height:1.05;letter-spacing:.02em}
.sfsky.roof-open .sfroofstate{color:var(--accent)}
.sfsky.roof-unknown .sfroofstate{color:var(--muted)}
.sfrooffor{font-size:13.5px;margin-top:4px;font-variant-numeric:tabular-nums}
.sfroofchk{font-size:12.5px;margin-top:6px;color:var(--ink2);display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-variant-numeric:tabular-nums}
.sfpulse{width:9px;height:9px;border-radius:50%;background:var(--warning);flex:none}
.sfpulse.fresh{background:var(--good);box-shadow:0 0 0 0 color-mix(in srgb,var(--good) 60%,transparent);animation:sfpulse 2.4s ease-out infinite}
.sfpulse.busy{background:var(--accent);animation:sfpulse 1s ease-out infinite}
.sfpulse.bad{background:var(--serious)}
/* 1.13.0: the live terminal */
.sfcon{padding-bottom:14px}
.sfconhead{display:flex;align-items:center;gap:9px;flex-wrap:wrap;margin-bottom:9px}
.sfconhead b{font-size:14px}
.sfconhead .sfmuted{font-size:12.5px;margin-left:auto}
.sfconbar{margin:0 0 9px}
.sfconlbl{display:flex;justify-content:space-between;gap:12px;font-size:12.5px;color:var(--ink2);margin-bottom:4px}
.sfconlbl span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sfcontext{background:var(--logbg);color:var(--logink);border:1px solid var(--line);border-radius:10px;padding:10px 12px;
  height:260px;min-height:120px;max-height:80vh;overflow:auto;resize:vertical;font:12.5px/1.5 ui-monospace,"SF Mono",Menlo,Consolas,monospace}
.sfcontext .cl{white-space:pre-wrap;overflow-wrap:anywhere}
.sfcontext .ok{color:#63c76a}.sfcontext .wa{color:#e8b34b}.sfcontext .er{color:#e8756b;font-weight:600}
.sfcontext .hd{color:#8fb6f2}.sfcontext .st{color:#a9b7cc}
@keyframes sfpulse{0%{box-shadow:0 0 0 0 color-mix(in srgb,currentColor 0%,rgba(12,163,12,.55))}70%{box-shadow:0 0 0 8px rgba(12,163,12,0)}100%{box-shadow:0 0 0 0 rgba(12,163,12,0)}}
.sfclock{border-left:1px solid color-mix(in srgb,var(--muted) 30%,transparent);padding-left:18px}
.sfclockt{font-size:32px;font-weight:700;line-height:1.1;font-variant-numeric:tabular-nums;font-feature-settings:"tnum";letter-spacing:.01em}
.sfclockd{font-size:13px;margin-top:2px}
.sfclocks{font-size:12.5px;color:var(--ink2);margin-top:4px}
.sftl{margin-top:16px}
.sftlbar,.sftlnight{position:relative;height:16px;border-radius:5px;overflow:hidden;background:color-mix(in srgb,var(--muted) 14%,var(--surface))}
.sftlnight{height:6px;margin-top:3px;background:#f0d67a}
.sftlbar i,.sftlnight i{position:absolute;top:0;bottom:0}
.sftlbar i.open{background:var(--accent)}
.sftlbar i.closed{background:#6b7686}
.sftlbar i.unknown{background:repeating-linear-gradient(135deg,color-mix(in srgb,var(--muted) 30%,transparent) 0 4px,transparent 4px 8px)}
.sftlnight i{background:#17203c}
.sftlticks{position:relative;height:16px;margin-top:3px;font-size:12.5px;color:var(--ink2);font-variant-numeric:tabular-nums}
.sftlticks span{position:absolute;transform:translateX(-50%);white-space:nowrap}
.sftlticks span.now{transform:translateX(-100%);font-weight:650;color:var(--ink)}
.sftlkey{display:flex;gap:6px 16px;flex-wrap:wrap;font-size:12.5px;color:var(--ink2);margin-top:6px;align-items:center}
.sftlkey b{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-2px;margin-right:5px}
@media(max-width:900px){.sfskytop{grid-template-columns:auto 1fr}.sfclock{border-left:0;padding-left:0}.sfclockt{font-size:26px}}
@media(max-width:520px){.sfskytop{grid-template-columns:1fr}.sfroofart{width:140px;height:84px}}
@media(prefers-reduced-motion:reduce){.sfroofart .lid,.sfroofart .scope .arm{transition:none}.sfroofart .stars circle,.sfpulse{animation:none}}
.sftiles{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.sftile{border-radius:12px;padding:12px 14px;color:var(--ink);border-left:6px solid var(--muted);background:color-mix(in srgb,var(--muted) 10%,var(--surface))}
.sftile b{display:block;font-size:22px;line-height:1.15;font-variant-numeric:tabular-nums}
.sftile span{font-size:12.5px;color:var(--ink2)}
.sftile.safe{background:#0a7a0a;border-left-color:#0a7a0a;color:#fff} .sftile.safe span{color:#fff}
.sftile.todo{background:color-mix(in srgb,var(--accent) 12%,var(--surface));border-left-color:var(--accent)}
.sftile.wait{background:color-mix(in srgb,var(--warning) 16%,var(--surface));border-left-color:var(--warning)}
.sftile.lost{background:color-mix(in srgb,#b3261e 14%,var(--surface));border-left-color:#b3261e}
.sftable{width:100%;border-collapse:collapse;font-size:13.5px}
.sftable th{text-align:left;font-size:12.5px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);padding:6px 8px;border-bottom:1px solid var(--line)}
.sftable td{padding:10px 8px;border-bottom:1px solid var(--line);vertical-align:top}
.sftable td.n{font-variant-numeric:tabular-nums;white-space:nowrap}
.sftable td:first-child{overflow-wrap:anywhere;min-width:160px}
.sftable .sub{font-size:12.5px;color:var(--muted);white-space:normal}
.sftable tr.v-safe td{background:color-mix(in srgb,var(--good) 7%,transparent)}
.sfverdict{display:block;max-width:38ch;padding:7px 10px;border-radius:8px;border:0;border-left:4px solid var(--muted);font-size:13px;font-weight:650;line-height:1.35;color:var(--ink);background:color-mix(in srgb,var(--muted) 12%,var(--surface))}
.sfverdict.safe{background:#0a7a0a;border-left-color:#0a7a0a;color:#fff}
.sfverdict.check{background:#b3261e;border-left-color:#b3261e;color:#fff}
.sfverdict.waiting,.sfverdict.shipping,.sfverdict.stale,.sfverdict.source,.sfverdict.uncounted{background:color-mix(in srgb,var(--warning) 16%,var(--surface));border-left-color:var(--warning)}
.sfverdict.pulling,.sfverdict.more,.sfverdict.not-pulled{background:color-mix(in srgb,var(--accent) 12%,var(--surface));border-left-color:var(--accent)}
.sfmini{margin-top:4px;max-width:170px}
.sfmini .sfmeter{flex:none;height:6px;min-width:0;background:color-mix(in srgb,var(--ink) 14%,transparent)}
.sfacts{display:flex;gap:6px 12px;flex-wrap:wrap;align-items:center;margin-top:6px}
.sfacts button,.sfhead button,.sflive button{font-size:12.5px}
.sfwide{overflow-x:auto}
#sfToast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:50;max-width:min(680px,calc(100vw - 32px));padding:11px 16px;border-radius:12px;
  background:var(--ink);color:var(--surface);font-size:13.5px;font-weight:550;box-shadow:0 6px 24px rgba(0,0,0,.28)}
#sfToast:empty{display:none}
@media (max-width:900px){
  .sftiles{grid-template-columns:1fr}
  .sfwide{overflow:visible}
  .sfproj thead{position:absolute;left:-9999px}
  .sfproj,.sfproj tbody{display:block}
  .sfproj tr{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px 12px;padding:14px 0;border-bottom:1px solid var(--line)}
  .sfproj td{display:block;padding:0;border:0;min-width:0}
  .sfproj td.n{white-space:normal}
  .sfproj td:first-child{grid-column:1/-1}
  .sfproj td:last-child{grid-column:1/-1;grid-row:2}
  .sfproj td[data-l]::before{content:attr(data-l);display:block;font-size:12px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin-bottom:2px}
  .sfproj tr.v-safe{background:color-mix(in srgb,var(--good) 7%,transparent);margin:0 -10px;padding:14px 10px;border-radius:10px}
  .sfproj tr.v-safe td{background:none}
  .sfverdict{max-width:none}
}
@media (max-width:700px){ .tabs{display:flex;overflow-x:auto;max-width:100%} .tabs button{flex:none;white-space:nowrap} .sfpulls .hide-narrow{display:none} }
#sfScanned{font-weight:500;letter-spacing:.02em;text-transform:none;color:var(--muted)}
/* ── question ── */
.q{border:1px solid color-mix(in srgb, var(--warning) 55%, transparent);
  background:color-mix(in srgb, var(--warning) 7%, var(--surface));
  border-radius:16px;padding:16px 18px;margin-bottom:16px;box-shadow:var(--shadow)}
.q .qh{display:flex;gap:10px;align-items:center;font-weight:650;margin-bottom:8px}
/* ── completion banner ── */
.done{border:1px solid color-mix(in srgb, var(--good) 55%, transparent);
  background:color-mix(in srgb, var(--good) 8%, var(--surface));
  border-radius:16px;padding:16px 18px;margin-bottom:16px;box-shadow:var(--shadow)}
.done .dh{display:flex;gap:10px;align-items:center;font-weight:650;margin-bottom:6px;
  font-size:15.5px}
.done .dh svg{width:21px;height:21px;flex:none}
.done p{color:var(--ink2);margin-bottom:12px}
.q .qh svg{width:20px;height:20px;flex:none}
.q.danger{border-color:color-mix(in srgb, var(--serious) 60%, transparent);
  background:color-mix(in srgb, var(--serious) 7%, var(--surface))}
.q p.pre{white-space:pre-line}
.q .qfolders{font:12.5px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace}
button.dangerbtn{background:#b3261e;border-color:#b3261e;color:#fff;font-weight:600}   /* 6.5:1 in both themes (S9) */
button.dangerbtn:hover:not(:disabled){color:#fff;filter:brightness(1.08)}
button.disc{font-size:12.5px;font-weight:500;color:var(--muted);background:none;border:none;
  padding:0 2px;margin-left:auto;border-radius:4px;text-decoration:underline;
  text-underline-offset:2px;box-shadow:none}
button.disc:hover:not(:disabled){color:var(--serious);border:none}
.q p{color:var(--ink2);margin-bottom:12px}
.q input[type=text]{font:inherit;width:100%;padding:9px 11px;border:1px solid var(--line2);
  border-radius:9px;background:var(--surface);color:var(--ink);margin-bottom:11px}
.row{display:flex;gap:9px;align-items:center;flex-wrap:wrap}
/* ── tabs content ── */
iframe{width:100%;height:calc(100vh - 180px);border:1px solid var(--line);border-radius:16px;background:var(--surface)}
#reportPre{font:12.5px/1.55 ui-monospace,"SF Mono",Menlo,monospace;white-space:pre-wrap;background:var(--surface);
  border:1px solid var(--line);border-radius:16px;padding:18px 20px;overflow-x:auto;box-shadow:var(--shadow)}
.foot{color:var(--muted);font-size:12.5px;margin-top:20px;text-align:center}

.calcard{margin-top:12px;font-size:13px;color:var(--muted);line-height:1.55}
.calcard b{color:var(--ink)}
.calset{display:flex;gap:8px;align-items:center;padding-top:3px}
.calset .dot2{width:6px;height:6px;border-radius:50%;background:var(--warning);flex:0 0 auto}
.pairhead{margin-top:11px;font-weight:650;color:var(--ink);font-size:13px}
.pairtarget{margin-top:8px;font-weight:600;color:var(--ink2);font-size:12.5px;
  letter-spacing:.02em}
.pairrow{display:flex;gap:8px;align-items:center;padding:3px 0 0 8px;cursor:pointer;
  color:var(--muted)}
.pairrow input.caldec{appearance:none;width:16px;height:16px;border:1.5px solid var(--line2);
  border-radius:5px;background:var(--surface);cursor:pointer;flex:0 0 auto;position:relative;
  transition:all .12s;margin:0}
.pairrow input.caldec:checked{background:var(--accent);border-color:var(--accent)}
.pairrow input.caldec:checked::after{content:"";position:absolute;left:4.5px;top:1.5px;
  width:4px;height:8px;border:solid #fff;border-width:0 2px 2px 0;transform:rotate(42deg)}
.pairrow input.caldec:checked+span{color:var(--ink)}
.pairrow.qrow{cursor:default}
.qdot{width:8px;height:8px;border-radius:50%;background:var(--warning);flex:0 0 auto}
.scannote{border:1px solid color-mix(in srgb, var(--warning) 55%, transparent);
  background:color-mix(in srgb, var(--warning) 7%, var(--surface));
  border-radius:9px;padding:7px 10px;margin:0 0 8px;font-size:12.5px;line-height:1.45}
.qnote{font-size:12.5px;font-weight:600;color:var(--warning);margin-left:4px;
  background:color-mix(in srgb, var(--warning) 12%, transparent);
  padding:1px 8px;border-radius:999px}
.libtag{font-size:12px;font-weight:700;letter-spacing:.03em;color:var(--accent);
  background:color-mix(in srgb, var(--accent) 13%, transparent);
  padding:1px 7px;border-radius:999px}
.pairnote{padding:2px 0 0 8px;font-size:12.5px;color:var(--muted);font-style:italic}
/* ── destination preview tree ── */
.dest{margin-top:16px;border:1px solid var(--line2);border-radius:12px;
  padding:12px 14px;background:var(--surface2)}
.dest .eyebrow{margin-bottom:8px}
.droot{font:600 12.5px/1.75 ui-monospace,"SF Mono",Menlo,monospace;color:var(--ink);
  margin-top:4px}
.droot:first-of-type{margin-top:0}
.drow{font:12.5px/1.75 ui-monospace,"SF Mono",Menlo,monospace;color:var(--muted);
  white-space:pre-wrap;overflow-wrap:anywhere}
.dfold{color:var(--ink);font-weight:600}
.dmeta{color:var(--muted)}
.dnote{font-size:12px;font-weight:700;color:var(--accent);
  background:color-mix(in srgb, var(--accent) 13%, transparent);
  padding:1px 7px;border-radius:999px}
.dask{font-size:12px;font-weight:700;color:var(--warning);
  background:color-mix(in srgb, var(--warning) 12%, transparent);
  padding:1px 7px;border-radius:999px}
details.inv{margin-top:16px}
details.inv summary{cursor:pointer;font-size:13.5px;font-weight:600;color:var(--ink);
  list-style:none;display:flex;align-items:center;gap:10px;padding:11px 14px;
  border:1px solid var(--line2);border-radius:12px;background:var(--surface2)}
details.inv summary:hover{border-color:color-mix(in srgb, var(--accent) 40%, var(--line2))}
details.inv summary::-webkit-details-marker{display:none}
details.inv summary::before{content:"▸";transition:transform .15s;display:inline-block;
  color:var(--muted)}
details.inv[open] summary{border-bottom-left-radius:0;border-bottom-right-radius:0}
details.inv[open] summary::before{transform:rotate(90deg)}
details.inv summary .cnt{margin-left:auto;font-size:12.5px;font-weight:700;
  color:var(--accent);background:color-mix(in srgb, var(--accent) 13%, transparent);
  padding:3px 10px;border-radius:999px;font-variant-numeric:tabular-nums}
.invlist{border:1px solid var(--line2);border-top:none;border-radius:0 0 12px 12px;
  max-height:320px;overflow-y:auto;padding:4px 8px;background:var(--surface2)}
.irow{display:flex;align-items:center;gap:12px;padding:10px 8px;
  border-bottom:1px solid var(--line2)}
.irow:last-child{border-bottom:none}
.irow .nm{flex:1;font-size:14.5px;font-weight:600;color:var(--ink);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.irow .sz{color:var(--muted);font-size:12.5px;flex:0 0 auto;font-variant-numeric:tabular-nums}
.irow .dt{color:var(--ink2);font-size:12.5px;font-weight:600;flex:0 0 78px;text-align:right;
  font-variant-numeric:tabular-nums}
.bak{font-size:12px;font-weight:700;letter-spacing:.04em;padding:2px 9px;border-radius:999px;
  flex:0 0 auto;color:var(--accent);background:color-mix(in srgb, var(--accent) 14%, transparent)}
.bak.skip{color:var(--muted);background:color-mix(in srgb, var(--muted) 16%, transparent)}
.bak.no{color:var(--serious);background:color-mix(in srgb, var(--serious) 14%, transparent)}
button.linkbtn{font-size:12.5px;font-weight:600;color:var(--accent);background:none;border:none;
  padding:2px 4px;cursor:pointer;text-decoration:underline;text-underline-offset:2px;flex:0 0 auto}
button.linkbtn:disabled{opacity:.5;cursor:default}
.skipbox{margin-top:16px;border:1px solid color-mix(in srgb, var(--serious) 45%, transparent);
  border-radius:12px;padding:8px 10px}
.skipbox .eyebrow{color:var(--serious);margin-bottom:4px}
.importrow{position:sticky;bottom:0;background:var(--surface);padding:10px 0 2px;z-index:2}
.done.warnd{border-color:color-mix(in srgb, var(--warning) 55%, transparent)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
@media(max-width:520px){
  .irow{flex-wrap:wrap;row-gap:4px}
  .irow .nm{flex:1 1 100%}
  .irow .dt{flex:0 0 auto;text-align:left}
  header{flex-wrap:wrap}
}
</style></head>
<body><div id="sky"></div><div id="twinkle"></div><div class="wrap">
<header>
  <div class="brand">
    <svg viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#0b1020"/>
      <circle cx="22" cy="24" r="1.6" fill="#cfe0ff"/><circle cx="44" cy="16" r="1.1" fill="#cfe0ff"/>
      <circle cx="50" cy="38" r="1.4" fill="#cfe0ff"/><circle cx="14" cy="44" r="1.1" fill="#cfe0ff"/>
      <path d="M32 14l4.2 10.6L47 28l-10.8 3.4L32 42l-4.2-10.6L17 28l10.8-3.4z" fill="#3987e5"/></svg>
    <div><h1>FITS Importer</h1><div class="sub">by BrettjoAstro · backup-first · everything local</div>
      <div class="safe" id="safeLine" hidden></div>
      <div class="setupbad" id="setupLine" role="alert" hidden></div></div>
  </div>
  <span class="pill"><span class="dot" id="camDot"></span><span id="camText">checking…</span></span>
  <span class="pill"><span class="dot" id="busyDot"></span><span id="statusText">idle</span></span>
  <span class="pill" id="storPill" style="display:none" title="camera storage"><span id="storageText"></span>
    <span class="minimeter"><span id="storageBar" style="width:0%"></span></span></span>
  <span class="spacer"></span>
  <span class="hbtns"><button id="btnScan">Rescan</button>
  <button id="btnReport">Refresh report</button>
  <button id="btnEject">Eject</button></span>
</header>
<div class="tabs">
  <button class="on" data-tab="panel" title="Import from a camera; the activity log">Import</button>
  <button data-tab="archive" title="What is ready to process, in progress, still capturing or done, with a button that opens each folder; and every folder on the archive">To process</button>
  <button data-tab="observatory" title="The whole archive at a glance: targets, coverage, pipeline, nights, sky, scopes">Observatory</button>
  <button data-tab="starfront" id="tabBtnStarfront" hidden title="The Starfront Seestar in Texas: what is on it, what is home and on the archive, what is safe to delete, and the pull running now">Starfront</button>
  <button data-tab="dash" title="This computer's ledger: SAFE verdicts, discards, events and recent activity">Ledger</button>
  <button data-tab="report" title="The ledger's report">Report</button>
</div>

<div id="qbox" aria-live="assertive"></div>
<div id="doneBox" aria-live="polite"></div>

<div id="tab-panel">
  <div class="cols">
    <div>
      <div class="card">
        <div class="eyebrow" id="scanEyebrow"><span>Targets with new frames</span><span id="scannedAt"></span></div>
        <div id="notesBox"></div>
        <div id="targetList"></div>
        <div class="row importrow" style="margin-top:14px">
          <button class="primary" id="btnImport" disabled style="flex:1">Import selected</button>
        </div>
        <div class="result" id="calNote"></div>
        <div id="destBox"></div>
        <div id="invBox"></div>
      </div>
      <div class="card" id="sfCard" hidden>
        <div class="eyebrow" style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap"><span>Starfront</span><span id="sfScanned"></span></div>
        <div class="result" id="sfLine" aria-live="polite"></div>
        <div class="row" style="margin-top:10px">
          <button id="btnSfScan" title="List the Starfront Seestar's share over the tunnel and write the scan's summary; read only, nothing on the Seestar is changed">Scan now</button>
          <span class="sfnote" id="sfNote"></span>
          <button type="button" class="linkish" id="btnSfOpenPage" title="The Starfront page: what is on the Seestar, what is home, what is safe to delete, and the pull running now">Open the Starfront page ›</button>
        </div>
      </div>
    </div>
    <div class="card" id="logcard">
      <div class="eyebrow">Activity</div>
      <div id="livebarbox">
        <div id="livebarlabel"><span id="livebarname"></span><span id="livebarpct"></span></div>
        <div id="livebar"><div style="width:0%"></div></div>
      </div>
      <div id="logQuiet"><span id="logLast"></span><button type="button" id="logToggle" aria-expanded="false" aria-controls="log">Show the log</button></div>
      <div id="log"></div>
      <div class="result" id="lastResult" aria-live="polite"></div>
    </div>
  </div>
</div>

<div id="tab-report" style="display:none">
  <div id="reportEmpty" class="card"><p style="margin:0 0 6px"><b>No report yet.</b></p>
    <p class="ad-note" style="margin:0 0 10px">The report checks, camera attached, whether every frame on the camera has a verified copy, target by target. The Ledger's "safe to clear" verdicts come from the last one.</p>
    <button type="button" id="btnReport2" class="primary">Generate report</button></div>
  <pre id="reportPre" hidden></pre>
</div>
<div id="tab-dash" style="display:none">
  <iframe id="dashFrame" title="ledger"></iframe>
</div>
<div id="tab-observatory" style="display:none">
  <div class="ad-head" id="obsHead"><span class="ad-note" id="obsNote" aria-live="polite">Working it out…</span><button type="button" id="obsRefresh" title="Rebuild the To process list and this page from your records now">Refresh now</button></div>
  <iframe id="obsFrame" title="Observatory"></iframe>
</div>
<div id="tab-starfront" style="display:none">
  <div id="sfPage" class="sfpage"><p class="sfmuted">Reading the Starfront records…</p></div>
  <div id="sfToast" role="status" aria-live="polite"></div>
</div>
<div id="tab-archive" style="display:none">
  <div class="ad-cols">
    <div class="card">
      <div id="deskProjects"><p class="ad-note">Working out what's ready…</p></div>
      <details class="ad-sec" id="deskFolders">
        <summary class="eyebrow"><span id="deskListTitle">Folders on the archive</span> · <span id="deskCount"></span></summary>
        <div class="ad-note" id="deskNote">Reading the archive…</div>
        <input class="ad-search" id="deskSearch" type="search" placeholder="Find an archive folder" aria-label="Find an archive folder">
        <label class="ad-opt"><input type="checkbox" id="deskAll"> Show every folder, finished ones too</label>
        <div id="deskList"></div>
      </details>
    </div>
    <div class="card" id="deskDetail">
      <div class="eyebrow">Projects</div>
      <p class="ad-note">Working out what's ready…</p>
    </div>
  </div>
</div>

<div class="foot">Engine: astro-import.py (backup-first, ASIAir + Seestar) · the ASIAir is never modified · the Seestar is only cleared with your Yes (SAFE: backed up and verified) or a typed DISCARD ·
<span id="macTip">tip: Safari → File → Add to Dock turns this into a Dock app</span></div>
</div>
<script>
const $=s=>document.querySelector(s);
const fmtGB=b=>b>=1073741824?(b/1073741824).toFixed(1)+" GB":Math.round(b/1048576)+" MB";
const MONTHS=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const fmtStamp=st=>{ // "20260808-231544" → "8 Aug 26"
  if(!st||st.length<8) return "";
  return `${+st.slice(6,8)} ${MONTHS[+st.slice(4,6)-1]} ${st.slice(2,4)}`;
};
const byNewest=(a,b)=>(b.lastStamp||"").localeCompare(a.lastStamp||"");
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
let LOGLINES=[];
let busy=false, lastLogSig="", lastScanStamp="", curScan=null;

document.querySelectorAll(".tabs button").forEach(b=>b.addEventListener("click",()=>{
  document.querySelectorAll(".tabs button").forEach(x=>x.classList.remove("on"));
  b.classList.add("on");
  ["panel","report","dash","observatory","archive","starfront"].forEach(t=>$("#tab-"+t).style.display = b.dataset.tab===t?"":"none");
  // 1.7.5: the Observatory fills the window; the panel's footer line stays off it
  document.querySelectorAll(".foot").forEach(f=>f.style.display = b.dataset.tab==="observatory"?"none":"");
  if(b.dataset.tab==="dash" && !dashShown) showDash();
  if(b.dataset.tab==="observatory") loadObservatory();
  if(b.dataset.tab==="report") loadReport();
  if(b.dataset.tab==="archive"){ loadDesk(); if(deskJust&&!deskJust.shown&&PJ) renderProjects(); }
  if(b.dataset.tab==="starfront") loadStarfront(true);
}));

// The Ledger (the Dashboard until phase 2) is built by the importer in the background (dashboardAt in
// /api/state says when): the frame is loaded once, and again only when that
// changes, never per click (1.7.1 review).
let dashShown=false, dashAt=null;
function showDash(){ dashShown=true; $("#dashFrame").src="/dashboard?t="+Date.now(); }
// Start an operation: when it didn't start (busy, no camera, bad request) the
// reason goes straight into the banner instead of a button that does nothing.
async function startOp(path, body){
  const r=await api(path, body||{});
  if(r && !r.started && r.error) $("#lastResult").textContent=r.error;
  return r;
}
const TOKEN="__ASTRO_TOKEN__";
const BOOT="__ASTRO_BOOT__";
const STATUS_TIP="__STATUS_TIP__";
// 1.10.2: what "N frames in the ledger not found here or on the archive" means
const NOTFOUND_TIP="Frames the importer once copied, verified and cleared from a camera that are no longer on this computer and have no checked copy on the archive: moved or deleted by hand at some point. Nothing on this computer is at risk from them.";
// 1.16.0: the two kinds, and what to run for each (the status line's tooltip and the Observatory's Data checks)
function notFoundTip(sum){
  const n=+sum.notFound||0, sent=+sum.notFoundSent||0, never=Math.max(0,n-sent);
  if(sum.notFoundSent==null) return NOTFOUND_TIP;
  const bits=[];
  if(sent) bits.push(`${sent.toLocaleString()} were sent to the archive and wait for its night check to read them (if the archive's records folder was lost, run --rebuild-verify, then the night check)`);
  if(never) bits.push(`${never.toLocaleString()} were never sent from this computer: --adopt-archive (a dry run, it changes nothing) looks for them on the archive`);
  return NOTFOUND_TIP+" Of these: "+bits.join("; ")+".";
}
// The importer was restarted or updated since this page opened (its token is
// gone): say so once, at the top, instead of every button failing silently.
function showStale(){
  if($("#staleBar")) return;
  const d=document.createElement("div"); d.id="staleBar"; d.setAttribute("role","alert");
  d.innerHTML='The FITS Importer was restarted or updated since this page opened, so its buttons won\'t work here. <button type="button" onclick="location.reload()">Reload this page</button>';
  document.body.prepend(d);
}
async function api(path, body){
  const r=await fetch(path,{method:body!==undefined?"POST":"GET",
    headers:{"Content-Type":"application/json","X-Astro-Token":TOKEN},
    body:body!==undefined?JSON.stringify(body):undefined});
  if(r.status===403&&body!==undefined){ showStale(); return {ok:false,error:"This page is out of date: reload it (the importer was restarted)."}; }
  let j; try{ j=await r.json(); }catch(e){ j={ok:false,error:`The importer answered with something that isn't JSON (${r.status}).`}; }
  if(j&&typeof j==="object"&&!("_status" in j)) j._status=r.status;
  return j;
}

function scopeChip(t){
  if(!t.scope) return t.source ? '<span class="chip plain">'+esc(t.source)+'</span>' : '';
  const cls = t.scope.includes("FRA400") ? "c1" : (t.scope.includes("107PHQ") ? "c2" : "c3");
  return `<span class="chip ${cls}">${esc(t.scope.replace("Askar ",""))}</span>`
         + (t.source ? `<span class="chip plain">${esc(t.source)}</span>` : "");
}

function notesHtml(scan){
  if(!scan.notes||!scan.notes.length) return "";
  return scan.notes.map(n=>`<div class="scannote">⚠ ${esc(n)}</div>`).join("");
}
const unitFor=t=>(t.unit==="frames"||!t.unit)?(t.new===1?"frame":"frames"):t.unit;
// The third state (1.7.1): every file of this row that this computer can't
// prove is held, verified, by the other computer. Not a proof for a clear
// (only this ledger is), so no clear and no discard: "clear it from the Mac".
const otherAll=t=>!!(t.otherAll!=null ? t.otherAll : (t.elsewhere>0 && t.new===0 && (t.unproven||0)<=t.elsewhere));
const otherWho=t=>t.elsewhereMachine||SIDES.there;
function pillFor(t){
  if(t.skipped) return `<span class="bak skip">never import</span>`;
  if(t.device!=="seestar" && (t.importedHere||0)>0 && t.elsewhere>0)   // importedHere: engines that say it
    return `<span class="bak">backed up: ${(t.importedHere||0).toLocaleString()} on this ${esc(SIDES.here)}, ${t.elsewhere.toLocaleString()} by the ${esc(otherWho(t))} · kept on ASIAir</span>`;
  if(otherAll(t)){
    const arch=t.elsewhereArchived>=t.elsewhere;
    return `<span class="bak${arch?"":" part"}">backed up by the ${esc(otherWho(t))} · ${arch?"verified on the archive":"not yet on the archive"}${t.device==="seestar"?` · clear it from the ${esc(otherWho(t))}`:""}</span>`;
  }
  if(t.device!=="seestar") return `<span class="bak">backed up on this ${esc(SIDES.here)} · kept on ASIAir</span>`;
  if(t.safeState==="safe") return `<span class="bak">backed up on this ${esc(SIDES.here)}</span>`;
  return `<span class="bak no">NOT backed up${t.unproven?` · ${t.unproven} file${t.unproven===1?"":"s"}`:""}</span>`;
}
function invSection(scan){
  const rest=scan.targets.filter(t=>!(t.new>0 && !t.skipped)).sort(byNewest);
  const skippedNew=rest.filter(t=>t.skipped && t.new>0);
  const others=rest.filter(t=>!(t.skipped && t.new>0));
  let h="";
  if(skippedNew.length){
    // a never-import target with new frames is NOT backed up — never listed
    // under "all backed up" again (1.4.3 review B1)
    h+=`<div class="skipbox"><div class="eyebrow">On the never-import list — NOT backed up</div>`+
      skippedNew.map(t=>`<div class="irow"><div class="nm">${esc(t.display)}</div>
        <div class="dt">${fmtStamp(t.lastStamp)}</div>
        <div class="sz">${t.new.toLocaleString()} new · ${fmtGB(t.newBytes||0)}</div>
        <button type="button" class="linkbtn unskip" data-name="${encodeURIComponent(t.name)}"
          aria-label="Take ${esc(t.display)} off the never-import list">import again</button></div>`).join("")+
      `</div>`;
  }
  if(!others.length) return h;
  const notSafe=others.filter(t=>t.device==="seestar"&&!t.skipped&&t.safeState!=="safe"&&!otherAll(t)).length;
  const byOther=others.filter(t=>otherAll(t)).length;
  const tot=others.reduce((a,t)=>a+(t.totalBytes||0),0);
  const wasOpen=!!document.querySelector("#invBox details.inv[open]");
  const who=(others.find(t=>otherAll(t))||{}).elsewhereMachine||SIDES.there;
  const split=byOther?` · ${others.length-byOther} by this ${esc(SIDES.here)}, ${byOther} by the ${esc(who)}`:"";
  h+=`<details class="inv"${wasOpen||notSafe?" open":""}><summary>${notSafe?"Also on camera":"Also on camera — all backed up"}
      <span class="cnt">${others.length} item${others.length>1?"s":""} · ${fmtGB(tot)}${split}${notSafe?` · ${notSafe} not backed up`:""}</span></summary>
    <div class="invlist">
    ${others.map(t=>{
      let act="";
      if(t.clearId && !t.skipped)
        act=`<button type="button" class="linkbtn clr" data-id="${encodeURIComponent(t.clearId)}"
               aria-label="Clear ${esc(t.display)} from the camera (backed up and verified)"
               title="Delete from the Seestar — everything in it is backed up and verified">clear…</button>`;
      else if(t.device==="seestar" && t.safeState!=="safe" && t.discardId && !otherAll(t))
        act=`<button type="button" class="disc" data-name="${encodeURIComponent(t.discardId)}"
               aria-label="Discard the never-backed-up files of ${esc(t.display)}"
               title="Delete the files that were NEVER backed up — asks you to type DISCARD">discard…</button>`;
      return `<div class="irow"><div class="nm">${esc(t.display)}</div>
      <div class="dt">${fmtStamp(t.lastStamp)}</div>
      <div class="sz">${(t.files||0).toLocaleString()} file${t.files===1?"":"s"} · ${fmtGB(t.totalBytes||0)}</div>
      ${pillFor(t)}${act}</div>`;}).join("")}
    </div>
  </details>`;
  return h;
}
function bindRowActions(root){
  root.querySelectorAll(".disc").forEach(b=>b.addEventListener("click",e=>{
    e.preventDefault(); e.stopPropagation();          // never toggles the row's checkbox
    if(busy) return;
    startOp("/api/discard",{name:decodeURIComponent(b.dataset.name)});
  }));
  root.querySelectorAll(".clr").forEach(b=>b.addEventListener("click",e=>{
    e.preventDefault(); if(busy) return;
    startOp("/api/clear",{name:decodeURIComponent(b.dataset.id)});
  }));
  root.querySelectorAll(".unskip").forEach(b=>b.addEventListener("click",e=>{
    e.preventDefault(); if(busy) return;
    startOp("/api/skip",{name:decodeURIComponent(b.dataset.name),skip:false});
  }));
}
function setEyebrow(text){ $("#scanEyebrow").firstElementChild.textContent=text; }
function renderTargets(scan){
  const box=$("#targetList");
  const withNew=scan.targets.filter(t=>t.new>0 && !t.skipped)
      .sort((a,b)=>byNewest(a,b)||b.new-a.new);   // most recent night first
  $("#notesBox").innerHTML = notesHtml(scan);
  const recNote=scan.other?`<div class="scannote rec${scan.other.stale?" stale":""}">${scan.other.stale?"⚠ ":""}The ${esc(scan.other.machine)}'s record from ${esc(String(scan.other.at||"").slice(0,10))}${typeof scan.other.ageHours==="number"&&scan.other.ageHours>=24?` (${Math.floor(scan.other.ageHours/24)} day${Math.floor(scan.other.ageHours/24)===1?"":"s"} old)`:""} says what it already holds${scan.elsewhereFiles?`: ${scan.elsewhereFiles.toLocaleString()} file${scan.elsewhereFiles===1?"":"s"} on the camera`:""}.${scan.other.stale?` It is old: frames the ${esc(scan.other.machine)} imported since may show as new here.`:""}</div>`
    :`<div class="scannote rec">The ${esc(SIDES.there)}'s record isn't on the archive (or the archive isn't reachable), so anything the ${esc(SIDES.there)} imported shows as new here.</div>`;
  $("#notesBox").innerHTML += recNote;
  if(!withNew.length){
    const notSafe=scan.targets.filter(t=>t.device==="seestar"&&!t.skipped&&t.safeState!=="safe"&&!otherAll(t)).length;
    const skippedNew=scan.targets.filter(t=>t.skipped&&t.new>0).length;
    const attn=(scan.notes||[]).length+notSafe+skippedNew;
    box.innerHTML = !scan.targets.length
      ? `<div class="clear"><b>Nothing on the camera</b><span>No frames found to back up.</span></div>`
      : attn
      ? `<div class="clear"><b>Nothing new to import</b><span>${attn} item(s) on the camera are NOT backed up — see below.</span></div>`
      : `<div class="clear"><div class="ring">
           <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4.5 12.5l5 5 10-11" stroke="var(--good)" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
         </div><b>All backed up</b><span>Every file on the camera is backed up and verified.</span></div>`;
    $("#invBox").innerHTML = invSection(scan);
    bindRowActions($("#invBox"));
    $("#btnImport").disabled=true;
    $("#btnImport").textContent="Import selected";
    setEyebrow("Targets");
    return;
  }
  setEyebrow(scan.hasLedger?"Targets with new frames":(scan.other?`First import on this ${SIDES.here} — new to both computers`:"First import — everything on the camera is new"));
  // what was ticked stays ticked across a rescan; a row new to the list is
  // ticked unless it is on the other computer's never-import list (1.7.1 review)
  const wasTicked=new Map([...box.querySelectorAll(".sel")].map(c=>[c.dataset.name,c.checked]));
  box.innerHTML = withNew.map(t=>`
    <label class="trow">
      <input type="checkbox" class="cb sel" data-name="${encodeURIComponent(t.name)}"${t.otherSkip?"":" checked"}
        aria-label="Import ${esc(t.display)}">
      <div class="tmain">
        <div class="tname">${esc(t.display)}</div>
        <div class="tmeta">${scopeChip(t)}${t.what?`<span>${esc(t.what)}</span>`:(t.hours==null?"":`<span>${t.hours.toFixed(1)} h integration</span>`)}${t.elsewhere?`<span class="elsw">${t.elsewhere.toLocaleString()} more already backed up by the ${esc(otherWho(t))}</span>`:""}${t.otherSkip?`<span class="bak skip">on the ${esc(otherWho(t))}'s never-import list</span>`:""}${t.discardId&&scan.hasLedger?`<button type="button" class="disc" data-name="${encodeURIComponent(t.discardId)}" aria-label="Discard ${esc(t.display)} without importing" title="Delete from the Seestar WITHOUT importing — asks you to type DISCARD">discard…</button>`:""}</div>
      </div>
      <div class="tstats">
        <div class="big">${t.new.toLocaleString()}</div>
        <div class="small">${esc(unitFor(t))} · ${fmtGB(t.newBytes)}</div>
      </div>
    </label>`).join("");
  $("#invBox").innerHTML = invSection(scan);
  box.querySelectorAll(".sel").forEach(c=>{
    if(wasTicked.has(c.dataset.name)) c.checked=wasTicked.get(c.dataset.name);
    c.addEventListener("change",updateImportBtn);
  });
  bindRowActions(box); bindRowActions($("#invBox"));
  updateImportBtn();
}
function updateImportBtn(){
  const sel=[...document.querySelectorAll(".sel:checked")];
  const all=[...document.querySelectorAll(".sel")];
  if(!all.length){ $("#btnImport").disabled=true; return; }
  $("#btnImport").disabled = busy || !sel.length;
  $("#btnImport").textContent = sel.length
    ? `Import ${sel.length} target${sel.length>1?"s":""}` : "Import selected";
}

const stripYN=p=>String(p||"").replace(/\s*\[[yYnN]\/[yYnN]\]\s*$/,"");
function qTitle(q){
  const p=q.prompt||"";
  if(q.kind==="text") return "Name this target";
  if(/SAFE source folders/.test(p)) return "Clear from the camera?";
  if(/^Never import/.test(p)) return "Never import this target?";
  if(/flat/i.test(p)) return "Flats need your decision";
  return "A question before continuing";
}
function wireKeys(card, yes, no, okToSubmit){
  card.addEventListener("keydown",e=>{
    if(e.key==="Escape"){ e.preventDefault(); no.click(); }
    else if(e.key==="Enter" && e.target.tagName==="INPUT" && okToSubmit()){ e.preventDefault(); yes.click(); }
  });
}
let qPrevFocus=null;
function renderQuestion(q){
  const box=$("#qbox");
  if(!q){
    if(box.dataset.qid){            // a card was up: take it down and give focus back
      box.innerHTML=""; box.dataset.qid="";
      const el=qPrevFocus; qPrevFocus=null;
      if(el && el!==document.body && document.contains(el) && !el.disabled){ try{ el.focus(); }catch(e){} }
    }
    return;
  }
  if(box.dataset.qid==String(q.id)) return;
  if(!box.dataset.qid) qPrevFocus=document.activeElement;   // remember where focus was before the first card
  box.dataset.qid=q.id;
  const isText=q.kind==="text";
  if(q.kind==="typed"){
    const want=q.expect||"DISCARD";
    box.innerHTML=`<div class="q danger" role="alertdialog" aria-labelledby="qtitle"><div class="qh" id="qtitle">
      <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3l9.5 17h-19L12 3z" stroke="var(--serious)" stroke-width="1.8" stroke-linejoin="round"/><path d="M12 10v4.5" stroke="var(--serious)" stroke-width="1.8" stroke-linecap="round"/><circle cx="12" cy="17.4" r="1.1" fill="var(--serious)"/></svg>
      Delete from the camera — these were never backed up</div>
      <p class="pre">${esc(q.prompt.replace(/\n> $/,""))}</p>
      <input type="text" id="qval" autocomplete="off" spellcheck="false" placeholder="type ${esc(want)} to confirm"
        aria-label="Type ${esc(want)} to confirm">
      <div class="row"><button class="dangerbtn" id="qyes" disabled>Delete from camera</button><button class="primary" id="qno">Cancel</button></div></div>`;
    const inp=$("#qval"), yes=$("#qyes"), no=$("#qno");
    inp.addEventListener("input",()=>{ yes.disabled = inp.value.trim()!==want; });
    yes.onclick=()=>{ if(inp.value.trim()===want) api("/api/answer",{id:q.id,value:inp.value.trim()}); };
    no.onclick=()=>api("/api/answer",{id:q.id,value:""});
    wireKeys(box.firstElementChild, yes, no, ()=>inp.value.trim()===want);
    inp.focus();
    return;
  }
  const p=stripYN(q.prompt);
  const safeCard=/SAFE source folders/.test(q.prompt), neverCard=/^Never import/.test(q.prompt);
  let buttons;
  if(isText) buttons='<button class="primary" id="qyes">Save name</button><button id="qno">Skip</button>';
  else if(safeCard) buttons='<button class="dangerbtn" id="qyes">Delete from camera</button><button class="primary" id="qno">Keep on camera</button>';
  else if(neverCard) buttons='<button id="qyes">Never import</button><button class="primary" id="qno">Keep importing it</button>';
  else if(q.default==="n") buttons='<button id="qyes">Yes</button><button class="primary" id="qno">No</button>';
  else buttons='<button class="primary" id="qyes">Yes</button><button id="qno">No</button>';
  box.innerHTML=`<div class="q" role="alertdialog" aria-labelledby="qtitle"><div class="qh" id="qtitle">
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3l9.5 17h-19L12 3z" stroke="var(--warning)" stroke-width="1.8" stroke-linejoin="round"/><path d="M12 10v4.5" stroke="var(--warning)" stroke-width="1.8" stroke-linecap="round"/><circle cx="12" cy="17.4" r="1.1" fill="var(--warning)"/></svg>
    ${esc(qTitle(q))}</div>
    <p class="pre${safeCard?" qfolders":""}">${esc(p)}</p>
    ${isText?'<input type="text" id="qval" placeholder="(leave blank to keep the folder name)" aria-label="Target name">':""}
    <div class="row">${buttons}</div></div>`;
  const yes=$("#qyes"), no=$("#qno");
  yes.onclick=()=>api("/api/answer",{id:q.id,value:isText?($("#qval").value||""):"y"});
  no.onclick=()=>api("/api/answer",{id:q.id,value:isText?"":"n"});
  wireKeys(box.firstElementChild, yes, no, ()=>true);
  if(isText) $("#qval").focus();
  else (box.querySelector("button.primary")||no).focus();
}

function calCountsFor(target){
  // Sum the currently TICKED pairing rows per frame type for one target.
  const out={Bias:0,Dark:0,Flat:0,ask:false};
  const rows=(((curScan||{}).calSummary||{}).pairings||{})[target]||[];
  for(const x of rows){
    if(x.questionable){ if(x.type==="Flat") out.ask=true; continue; }
    const cb=document.querySelector(
      `.caldec[data-t="${encodeURIComponent(target)}"][data-k="${encodeURIComponent(x.setKey)}"]`);
    if(!cb||cb.checked) out[x.type]=(out[x.type]||0)+x.count;
  }
  return out;
}

function renderDestPlan(){
  const box=$("#destBox");
  const plan=(curScan||{}).destPlan||[];
  if(!plan.length){box.innerHTML="";return;}
  const groups={};
  plan.forEach(e=>{(groups[e.deviceRoot]=groups[e.deviceRoot]||[]).push(e)});
  let h=`<div class="dest"><div class="eyebrow">Where files will land</div>`;
  for(const root of Object.keys(groups)){
    h+=`<div class="droot">${esc(root)}/</div>`;
    const es=groups[root];
    es.forEach((e,i)=>{
      const last=i===es.length-1, l1=last?"└─":"├─", pipe=last?"&nbsp;&nbsp;&nbsp;":"│&nbsp;&nbsp;";
      const nameNote=e.askName?` <span class="dnote">will ask for a friendly name</span>`:"";
      h+=`<div class="drow">${l1} <span class="dfold">${esc(e.treeRoot.join("/"))}/</span>${nameNote}</div>`;
      if(e.device==="asiair"){
        const nights=e.nights.length>1?` · ${e.nights.length} nights`:"";
        const cont=e.continuing?` <span class="dnote">continues the existing folder</span>`:"";
        h+=`<div class="drow">${pipe}└─ <span class="dfold">lights/${esc(e.dayFolder)}/</span> `+
           `<span class="dmeta">${e.files.toLocaleString()} lights · ${fmtGB(e.bytes)}${nights}</span>${cont}</div>`;
        const c=calCountsFor(e.target);
        const parts=[];
        if(c.Bias) parts.push(`${c.Bias.toLocaleString()} biases`);
        if(c.Dark) parts.push(`${c.Dark.toLocaleString()} darks`);
        if(c.Flat) parts.push(`${c.Flat.toLocaleString()} flats`);
        let cal=parts.length
          ?`<span class="dfold">calibration/</span> <span class="dmeta">${parts.join(" · ")} linked${e.sharedCal?" (shared, target level)":""}</span>`
          :`<span class="dmeta">no calibration linked</span>`;
        if(c.ask) cal+=` <span class="dask">flats ask at import</span>`;
        h+=`<div class="drow">${pipe}&nbsp;&nbsp;&nbsp;└─ ${cal}</div>`;
      } else {
        if(e.files && e.dayFolder)
          h+=`<div class="drow">${pipe}${e.stack?"├─":"└─"} <span class="dfold">${esc(e.dayFolder)}/</span> `+
             `<span class="dmeta">${e.files.toLocaleString()} lights · ${fmtGB(e.bytes)}${(e.nights||[]).length>1?` · ${e.nights.length} nights, one Day each`:""}</span></div>`;
        else if(e.files)
          h+=`<div class="drow">${pipe}${e.stack?"├─":"└─"} <span class="dmeta">${e.files.toLocaleString()} file(s) · ${fmtGB(e.bytes)}${e.continuing?" · joins existing folder":""}</span></div>`;
        if(e.stack)
          h+=`<div class="drow">${pipe}└─ <span class="dfold">${esc(e.stack.filename)}</span> `+
             `<span class="dmeta">${e.stack.count>1?`${e.stack.count} stacks, one per session`:`${e.stack.subs.toLocaleString()} subs`} · kept beside earlier stacks</span></div>`;
      }
    });
  }
  box.innerHTML=h+"</div>";
}
document.addEventListener("change",e=>{
  if(e.target && e.target.classList && e.target.classList.contains("caldec")) renderDestPlan();
});

let dismissedDone="";
function renderDone(d){
  const box=$("#doneBox");
  if(d && d.op && d.op!=="import" && !busy && d.finishedAt!==dismissedDone){
    const title=d.op==="clear"?"Cleared from the camera":(d.warn?"Discard only partly done":"Discarded");
    if(box.dataset.sig===d.finishedAt+title) return;
    box.dataset.sig=d.finishedAt+title;
    box.innerHTML=`<div class="done${d.warn?" warnd":""}"><div class="dh">
      <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="10" stroke="var(--${d.warn?"warning":"good"})" stroke-width="1.8"/><path d="M7.5 12.5l3 3 6-7" stroke="var(--${d.warn?"warning":"good"})" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
      ${esc(title)}</div><p>${esc(d.text||"")}</p><button id="doneOk">Dismiss</button></div>`;
    $("#doneOk").onclick=()=>{dismissedDone=d.finishedAt; box.dataset.sig=""; renderDone(null);};
    return;
  }
  box.dataset.sig="";
  if(!d || !d.frames || busy || d.finishedAt===dismissedDone){
    box.innerHTML=""; document.title="BrettjoAstro FITS Importer"; return;
  }
  const mins=Math.floor(d.seconds/60), secs=d.seconds%60;
  const dur=d.seconds>=60?`${mins}m ${secs}s`:`${d.seconds}s`;
  document.title="✓ Import complete — BrettjoAstro FITS Importer";
  box.innerHTML=`<div class="done"><div class="dh">
    <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" stroke="var(--good)" stroke-width="1.8"/><path d="M7.5 12.5l3 3 6-7" stroke="var(--good)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
    Import complete</div>
    <p><b>${d.frames.toLocaleString()}</b> frame${d.frames===1?"":"s"} imported and verified across <b>${d.targets.toLocaleString()}</b> target${d.targets===1?"":"s"} · took ${dur} · finished ${esc(d.finishedAt)}</p>
    <button id="doneOk">Nice — dismiss</button></div>`;
  $("#doneOk").onclick=()=>{dismissedDone=d.finishedAt; renderDone(null);};
}

// 1.17.0: idle, the Activity log is one line (its latest); it opens by itself during a job and when the last job left a ✗
const logIdle=(lines,busy,open)=>{ const real=(lines||[]).filter(l=>String(l).trim()&&!/^\s*[─—=_-]{6,}\s*$/.test(l)); const last=real.length?String(real[real.length-1]).trim():""; const bad=real.slice(-12).some(l=>String(l).trim().startsWith("✗")); const quiet=open===null?(!busy&&!bad):!open; return {quiet,last:last||"Nothing has run since the importer started.",bad}; };
let logOpen=null, logWasBusy=false;
function renderLogState(lines){
  if(busy!==logWasBusy) logOpen=null;          // a job starting or ending: back to automatic (a ✗ at the end opens it)
  logWasBusy=busy;
  const st=logIdle(lines,busy,logOpen), card=$("#logcard"); if(!card) return;
  const was=card.classList.contains("quiet");
  card.classList.toggle("quiet",st.quiet);
  $("#logLast").textContent=st.quiet?st.last:(busy?"Running now.":"");
  const b=$("#logToggle"); b.textContent=st.quiet?"Show the log":"Hide the log"; b.setAttribute("aria-expanded",st.quiet?"false":"true");
  if(was&&!st.quiet){ const el=$("#log"); el.scrollTop=el.scrollHeight; }
}
function renderLog(lines){
  const el=$("#log");
  el.innerHTML = lines.map(l=>{
    // display only: shorten /Users/<name>/ to ~/ so paths fit on one line
    const raw=l.replace(/\/(?:Users|home)\/[^\/\s]+\//g,"~/");
    if(/^\s*[─—=_-]{6,}\s*$/.test(raw)) return '<div class="lr"></div>';
    if(!raw.trim()) return '<div class="lsp"></div>';
    let cls="";
    if(raw.startsWith("✓")) cls=" ok";
    else if(raw.startsWith("⚠")||raw.startsWith("△")) cls=" wa";
    else if(raw.startsWith("✗")) cls=" er";
    else if(raw.startsWith("▸")) cls=" hd";
    return `<div class="ll${cls}">${esc(raw)}</div>`;
  }).join("");
  el.scrollTop=el.scrollHeight;
}

function renderLiveBar(lines){
  const box=$("#livebarbox");
  for(let i=lines.length-1;i>=Math.max(0,lines.length-3);i--){
    const m=lines[i].match(/^\s*(.+?)\s*\[[█░]*\]\s*(\d+)\/(\d+)\s*\((\d+)%\)/);
    if(m && busy){
      box.style.display="";
      $("#livebarname").textContent=m[1];
      $("#livebarpct").textContent=`${(+m[2]).toLocaleString()} / ${(+m[3]).toLocaleString()} · ${m[4]}%`;
      $("#livebar>div") && ($("#livebar").firstElementChild.style.width=m[4]+"%");
      return;
    }
  }
  box.style.display="none";
}

async function loadReport(){
  const r=await api("/api/report-text");
  if(r.text){ $("#reportPre").textContent=r.text; $("#reportPre").hidden=false; const e=$("#reportEmpty"); if(e) e.hidden=true; }
}

// ── Archive tab (Astro Desk, 1.6.0): read-only view of the archive, ready
//    for processing. Opens folders and image files; never changes anything. ──
let desk=null, deskSel=null, deskWant=null;
const DESK_TODO=new Set(["captured","stacked","processing"]);
const deskState=s=>`<span class="ad-state ${esc(s||"none")}" title="from the August 2026 drive scan">${esc(s?(s==="processing"?"in processing":s):"no state")} (Aug scan)</span>`;
// the live list's status for a folder on the archive (projects.json's archive_rel), when it has one
function liveState(rel){
  const doc=PJ&&PJ.ok&&PJ.projects; if(!doc||!rel) return "";
  const want=String(rel).replace(/\\/g,"/").replace(/\/+$/,"").toLowerCase();
  for(const p of (doc.projects||[])) for(const d of (p.datasets||[])){
    if(d&&d.archive_rel&&String(d.archive_rel).replace(/\\/g,"/").replace(/\/+$/,"").toLowerCase()===want)
      return `<span class="ad-state ${esc(d.status)}" title="from the live To process list">${esc(PROJ_STATUS[d.status]||d.status)}</span>`;
  }
  return "";
}
const fmtNight=iso=>{ if(!iso) return ""; const [y,m,d]=iso.split("-"); return `${+d} ${MONTHS[+m-1]} ${y}`; };
const fmtSize=b=>b>=1073741824?(b/1073741824).toFixed(1)+" GB":b>=1048576?Math.round(b/1048576)+" MB":Math.max(1,Math.round(b/1024))+" KB";
// The project layer (1.7): To process and In progress, from projects.json.
// projectsHtml is pure (no DOM), so a test can render the fixture and look.
// Where a frame is, in words for THIS computer (1.7.1): the labels come from
// the engine's sides (here/there), so the same page is right on both machines.
// (PROJ_WHERE first: test_app renders projectsHtml from this line onward.)
const PROJ_WHERE=new Proxy({}, {get:(_o,k)=>projWhere(String(k))});
let SIDES={here:"Mac",hereSide:"mac",there:"PC",thereSide:"pc"};
function projWhere(k){
  const self=SIDES.hereSide, oth=SIDES.thereSide;
  const W={chillblast_archive:"on the archive"};
  W[self]="on this "+SIDES.here; W[oth]="on the "+SIDES.there;
  W[self+"-unchecked"]="on this "+SIDES.here+" (per its ledger)"; W[oth+"-unchecked"]="on the "+SIDES.there+" (per its ledger)";
  return W[k]||k;
}
// one format for durations (Observatory_UX_Plan §9.1, 25 Oct): minutes under an hour, one decimal from an hour
const fmtHours=s=>!s?"":s<3600?Math.max(1,Math.round(s/60))+" min":(s/3600).toFixed(1)+" h";
// "16 Nov 2026, 09:25" from an ISO time or the engine's compact stamp (2026-11-16T092555), "" when it is neither
const fmtWhen=iso=>{ let s=String(iso||""); const c=/^(\d{4}-\d\d-\d\d)T(\d\d)(\d\d)(\d\d)?$/.exec(s); if(c) s=`${c[1]}T${c[2]}:${c[3]}:${c[4]||"00"}`; const t=new Date(s); if(isNaN(t)) return ""; const d=t.getDate(), m=MONTHS[t.getMonth()], y=t.getFullYear(); return `${d} ${m} ${y}, ${String(t.getHours()).padStart(2,"0")}:${String(t.getMinutes()).padStart(2,"0")}`; };
const PROJ_STATUS={ready_to_process:"To process",in_progress:"In progress",capturing:"Still capturing",done:"Done"};
// a finished picture's preview: the picture, or its kind in letters when no preview can be made
function finThumbHtml(f, attrs){
  const ext=(String(f.name||f.rel).split(".").pop()||"").slice(0,4);
  return `<button type="button" class="ad-thumb" ${attrs||""}><img loading="lazy" alt="" src="/api/finals/thumb?rel=${encodeURIComponent(f.rel)}" onerror="this.parentNode.classList.add('noimg')"><span>${esc(ext)}</span></button>`;
}
// 1.17.0: the right-hand pane. Before anything is picked: what is ready on this computer. For a picked project:
// its state and why, its numbers, calibration, where the files are, the finished picture, and the same actions as its row.
function projectSummaryHtml(){
  const rows=(projectsHtml.rows||[]), here=(typeof SIDES!=="undefined"&&SIDES.here)||"computer";
  const ready=rows.filter(r=>!r.sample&&r.d.status==="ready_to_process");
  const local=ready.filter(r=>r.here), secs=local.reduce((n,r)=>n+(+r.d.integration_seconds||0),0);
  const line=r=>`<div class="ad-file"><span class="nm">${r.key?`<a href="#" class="tlink" data-pkey="${esc(r.key)}">${esc(r.name)}</a>`:esc(r.name)}</span><span class="mt">${esc(r.scope)} · ${esc(fmtHours(r.d.integration_seconds))}</span></div>`;
  return `<div class="eyebrow">Ready on this ${esc(here)}</div>`
    +(local.length?`<div class="ad-title">${local.length} project${local.length===1?"":"s"} · ${esc(fmtHours(secs))}</div><p class="ad-note">Their frames are on this ${esc(here)}'s disk now, and nothing new has come in for a while. Pick one to see its nights and calibration.</p>`+local.map(line).join("")
      :`<div class="ad-title">Nothing ready here yet</div><p class="ad-note">${ready.length?`${ready.length} project${ready.length===1?" is":"s are"} ready to process, with ${ready.length===1?"its":"their"} frames on the archive or the other computer.`:"No project is ready to process yet."} Pick any project on the left for its details.</p>`)
    +(ready.length>local.length&&local.length?`<p class="ad-note" style="margin-top:10px">${ready.length-local.length} more ready elsewhere (on the archive or the other computer).</p>`:"");
}
function projectDetailHtml(key){
  const r=(projectsHtml.rows||[]).find(x=>x.key===key), c=projectsHtml.ctx||{};
  if(!r) return `<div class="eyebrow">Project</div><p class="ad-note">That project is no longer in the list. Pick another on the left.</p>`;
  const d=r.d, n=esc(r.name), locs=Array.isArray(d.locations)?d.locations:[];
  const word=r.sample?"Sample":(PROJ_STATUS[d.status]||d.status||"");
  const fact=(k,v)=>v?`<div class="n"><b>${esc(v)}</b><span>${k}</span></div>`:"";
  const ff=Array.isArray(d.final_files)?d.final_files.filter(f=>f&&typeof f.rel==="string"):[];
  const acts=[];
  if(c.canMark&&d.key&&!r.sample){
    if(d.status==="capturing"&&d.capture_state!=="open") acts.push(`<button type="button" data-ckey="${esc(d.key)}" data-cstate="complete">Mark ready to process</button>`);
    else if(d.capture_state==="complete"||d.capture_state==="open") acts.push(`<button type="button" data-ckey="${esc(d.key)}" data-cstate="auto">${d.capture_state==="open"?"Stop keeping it open":"Undo ready mark"}</button>`);
    if(d.status==="done"){ acts.push(d.printed?`<button type="button" data-mkey="${esc(d.key)}" data-mwhat="not-printed">Not printed</button>`:`<button type="button" data-mkey="${esc(d.key)}" data-mwhat="printed">Mark printed</button>`);
      if(d.done_marked) acts.push(`<button type="button" data-mkey="${esc(d.key)}" data-mwhat="not-done">Undo Mark done</button>`); }
    else acts.push(`<button type="button" data-mkey="${esc(d.key)}" data-mwhat="done">Mark done</button>`);
    acts.push(`<button type="button" data-mpick="${esc(d.key)}" data-mname="${n}">Link a picture…</button>`);
  }
  const where=locs.length?locs.map(l=>`<span class="chip where ${l===SIDES.hereSide?"here":(l==="chillblast_archive"?"arch":"")}">${esc(PROJ_WHERE[l]||l)}${l==="chillblast_archive"&&c.archDown?" (per the record)":""}</span>`).join(" ")
    :`<span class="chip where none">not found on either computer or the archive</span>`;
  const folder=!d.archive_rel?`<p class="ad-note">${locs.length&&!locs.includes("chillblast_archive")?"Not sent to the archive yet, so there is no archive folder to list.":"No folder on the archive is recorded for it."}</p>`
    :(c.archDown?`<p class="ad-warn">Archive unavailable from this ${esc(SIDES.here||"computer")}: its folder (${esc(d.archive_rel)}) can't be listed now.</p>`
      :`<div id="deskFolderBox" data-rel="${esc(d.archive_rel)}"><p class="ad-note">Reading the folder on the archive…</p></div>`);
  return `<button type="button" class="ad-back" id="deskBack">← Back to the list</button>`
    +`<div class="eyebrow">${esc(r.scope)}${d.site?" · "+esc(d.site):""}</div><div class="ad-title">${n}</div>`
    +`<div class="ad-state2 st-${esc(r.sample?"sample":d.status)}"><b>${esc(word)}</b><span>${esc(r.reason)}</span></div>`
    +`<div class="ad-nums">${fact("integration",fmtHours(d.integration_seconds))}${fact("nights",d.nights?String(d.nights):"")}${fact("frames",d.frames?Number(d.frames).toLocaleString():"")}${fact("first night",d.first_session?fmtNight(d.first_session):"")}${fact("last night",d.last_session?fmtNight(d.last_session):"")}</div>`
    +(r.cal?`<div class="ad-line"><span class="k">Calibration</span><span class="${(d.calibration&&((d.calibration.missing||[]).length||(!d.calibration.darks&&!d.calibration.flats)))?"ad-calmiss":""}">${esc(r.cal.replace(/^calibration: /,""))}</span></div>`:(d.calibration&&d.calibration.applies===false?`<div class="ad-line"><span class="k">Calibration</span><span>done in the camera (a Seestar)</span></div>`:""))
    +`<div class="ad-line"><span class="k">Files</span><span>${where}</span></div>`
    +(ff.length?`<div class="ad-line"><span class="k">Finished picture</span><span class="ad-finrow">${finThumbHtml(ff[0],`data-fopen="${esc(ff[0].rel)}" title="Open ${esc(ff[0].name||ff[0].rel)}"`)}<span><b>${esc(ff[0].name||ff[0].rel)}</b>${ff[0].saved?`<br><span class="mt">saved ${esc(fmtNight(ff[0].saved))}${ff.length>1?" · and "+(ff.length-1)+" more":""}</span>`:""}<br><button type="button" class="linkbtn" data-fopen="${esc(ff[0].rel)}">Open picture</button> <button type="button" class="linkbtn" data-ffolder="${esc(ff[0].rel)}">Open its folder</button></span></span></div>`:"")
    +(d.printed?`<div class="ad-line"><span class="k">Printed</span><span class="printed">✓ ${esc(fmtNight(String(d.printed).slice(0,10)))}</span></div>`:"")
    +(acts.length?`<div class="ad-btns" id="deskActs">${acts.join("")}</div>`:"")
    +`<div id="deskActMsg" class="ad-note" aria-live="polite"></div>`
    +`<div class="ad-sec"><div class="eyebrow">On the archive</div>${folder}</div>`;
}
function projectsHtml(pj, opts){
  opts=opts||{};
  if(pj&&pj.sides) SIDES=pj.sides;   // the engine's names for the two computers
  if(!pj||!pj.ok||!pj.projects){
    const cmd=pj&&pj.command?` In Terminal: <code>${esc(pj.command)}</code>, or press <strong>Refresh now</strong> below.`:"";
    return `<div class="ad-head"><button type="button" id="deskRefresh">Refresh now</button></div><p class="ad-note">${pj&&pj.why==="unreadable"
      ?"The To-process list on this computer couldn't be read. Rebuild it: it only reads your records and writes this one list."
      :"The To-process list hasn't been worked out on this computer yet. Build it: it only reads your records and writes this one list. Until then, use the folder list below."}${cmd}</p>`;
  }
  const label=`Open in ${esc(pj.opener||"Finder")}`;
  const doc=pj.projects, rows=[];
  for(const p of (Array.isArray(doc.projects)?doc.projects:[])) for(const d of (Array.isArray(p.datasets)?p.datasets:[]))
    if(d&&typeof d==="object") rows.push({name:p.name||p.target_id||"Unnamed target", tid:String(p.target_id||""), d});
  const quiet=Number.isFinite(+doc.quiet_period_days)?+doc.quiet_period_days:14;
  const readyFrom=d=>{ const t=Date.parse(String(d.last_session||"")+"T12:00:00Z"); if(isNaN(t)) return "";
    return new Date(t+(quiet+1)*864e5).toISOString().slice(0,10); };
  const scopeOf=d=>d.scope_name||d.scope||"?";
  const scopes={}; rows.forEach(r=>{ const k=scopeOf(r.d); scopes[k]=(scopes[k]||0)+1; });
  const pick=opts.scope&&scopes[opts.scope]?opts.scope:"";
  // 1.11.6 (Brett, 29 Nov 2026: "To process isn't updating as to what it has on local disk"): which datasets have
  // their frames on THIS computer (checked on its disk when the list was worked out), as a switch
  const isHere=d=>Array.isArray(d.locations)&&d.locations.includes(SIDES.hereSide);
  const inScope=pick?rows.filter(r=>scopeOf(r.d)===pick):rows;
  const nHere=inScope.filter(r=>isHere(r.d)).length;
  // 1.17.0: Search projects, over the queue itself (name or catalogue code, spaces and case aside), as the Observatory's Find does
  const norm=t=>String(t||"").toLowerCase().replace(/[\s._()'’‘-]+/g,"");
  const findRaw=String(opts.find||""), find=findRaw.trim(), q=norm(find);
  const hit=r=>!q||norm(r.name).includes(q)||norm(r.tid).includes(q)||norm(scopeOf(r.d)).includes(q);
  const vis=(opts.hereOnly?inScope.filter(r=>isHere(r.d)):inScope).filter(hit);
  const canMark=!!(pj.canMark&&opts.mark!==false);
  const secOpen=(opts.open&&typeof opts.open==="object")?opts.open:{};   // 1.18.0: the sections stay as Brett left them
  const archDown=opts.archiveUp===false;        // 1.16.0: the archive can't be looked at from here now
  const calText=d=>{ const c=d.calibration; if(!c||c.applies===false) return "";
    if(!c.darks&&!c.flats&&!c.biases) return "no darks, flats or bias linked";
    const bits=[c.darks?`${c.darks} dark${c.darks===1?"":"s"}`:"", c.flats?`${c.flats} flat${c.flats===1?"":"s"}`:"", c.biases?`${c.biases} bias`:""].filter(Boolean);
    const miss=(c.missing||[]).length?` · no ${c.missing.join(" or ")}`:"";
    return `calibration: ${bits.join(" · ")}${miss}`; };
  // phase 1 (25 Oct, honest numbers): the engine's own fields when the list carries them (an older list has none)
  const isSample=d=>!!d.sample||d.status==="sample";                      // the rule's sample (status "sample") or Brett's flag
  const readySince=d=>String(d.readySince||d.ready_since||"").slice(0,10);
  const newFrames=d=>+(d.newFramesSinceFinal!=null?d.newFramesSinceFinal:d.new_frames_since_final)||0;
  const finalDate=d=>String(d.finalDate||d.final_date||"").slice(0,10);
  const rules=(doc.rules&&typeof doc.rules==="object")?doc.rules:{};
  const sampleMin=Number.isFinite(+rules.sampleMinutes)&&+rules.sampleMinutes>0?+rules.sampleMinutes:(Number.isFinite(+rules.sample_minutes)&&+rules.sample_minutes>0?+rules.sample_minutes:30);
  // ONE order (§6.3), the engine's dataset_sort_key and the Observatory's orderDatasets mirrored exactly: the most
  // recent capture first; captured the same night, the newest ready_since first; then the most hours; then the name
  const orderRows=list=>list.slice().sort((a,b)=>String(b.d.last_session||"").localeCompare(String(a.d.last_session||""))||readySince(b.d).localeCompare(readySince(a.d))
    ||((+b.d.integration_seconds||0)-(+a.d.integration_seconds||0))||String(a.name).toLowerCase().localeCompare(String(b.name).toLowerCase()));
  const reason=d=>{ const last=fmtNight(d.last_session), rf=readyFrom(d);
    if(typeof d.reason==="string"&&d.reason.trim()) return d.reason.trim()+(d.status==="done"&&newFrames(d)>0?` · new frames since ${finalDate(d)?fmtNight(finalDate(d)):"the finished picture"}`:"");
    if(d.status==="done") return `finished picture${d.finals&&d.finals[0]?": "+d.finals[0]:""}${newFrames(d)>0?` · new frames since ${finalDate(d)?fmtNight(finalDate(d)):"the finished picture"}`:""}`;
    if(d.status==="in_progress") return `master saved on the archive${d.masters&&d.masters[0]?": "+d.masters[0]:""}${(d.attribution||[]).includes("shared-folder")?" (shared Askar folder: may be the other Askar's)":""}`;
    if(d.status==="capturing") return `last night ${last}${d.capture_state==="open"?" · kept open by you":rf?" · ready from "+fmtNight(rf):""}`;
    return `nothing new since ${last}${d.capture_state==="complete"?" · marked complete by you":(readySince(d)?" · ready since "+fmtNight(readySince(d)):"")}`; };
  const rowHtml=r=>{
        const d=r.d, locs=Array.isArray(d.locations)?d.locations:[];
        const chips=locs.length?locs.slice().sort((a,b)=>(b===SIDES.hereSide)-(a===SIDES.hereSide)).map(l=>`<span class="chip where ${l===SIDES.hereSide?"here":(l==="chillblast_archive"?"arch":"")}"${l==="chillblast_archive"&&archDown?` title="The records say it is on the archive. The archive isn't reachable from this ${esc(SIDES.here||"computer")} now, so that can't be looked at."`:""}>${esc(PROJ_WHERE[l]||l)}${l==="chillblast_archive"&&archDown?" (per the record)":""}</span>`).join("")
          :`<span class="chip where none" title="Not found on either computer or the archive.">not found anywhere</span>`;
        // the hand-set mark: ready now, whatever the quiet period says; and the way back
        let mark="";
        if(canMark&&d.key&&!isSample(d)){
          if(d.status==="capturing"&&d.capture_state!=="open") mark=`<button type="button" class="ad-mark" data-ckey="${esc(d.key)}" data-cstate="complete" aria-label="Mark ${esc(r.name)} ready to process" title="Moves this to To process now. Without it, a project moves there by itself after ${quiet} nights with no new frames. Nothing is copied, moved or deleted; you can undo it.">Mark ready to process</button>`;
          else if(d.capture_state==="complete") mark=`<div class="ad-marked">Marked ready by you.<button type="button" data-ckey="${esc(d.key)}" data-cstate="auto" aria-label="Undo the ready mark on ${esc(r.name)}" title="Hands this back to the rule: ready after ${quiet} nights with no new frames.">Undo</button></div>`;
          else if(d.capture_state==="open") mark=`<div class="ad-marked">Kept open by you.<button type="button" data-ckey="${esc(d.key)}" data-cstate="auto" aria-label="Stop keeping ${esc(r.name)} open" title="Hands this back to the rule: ready after ${quiet} nights with no new frames.">Undo</button></div>`;
        }
        // 1.15.0: the finished picture (a preview that opens it), printed, done by hand, link a picture
        const ff=Array.isArray(d.final_files)?d.final_files.filter(f=>f&&typeof f.rel==="string"):[];
        const thumb=ff.length?finThumbHtml(ff[0],`data-fopen="${esc(ff[0].rel)}" title="Open ${esc(ff[0].name||ff[0].rel)} in this computer's viewer" aria-label="Open the finished picture of ${esc(r.name)}"`):"";
        let fin="";
        if(d.key&&!isSample(d)){
          const bits=[];
          if(ff.length) bits.push(`<button type="button" aria-label="Open the finished picture of ${esc(r.name)}" data-fopen="${esc(ff[0].rel)}">Open picture</button><button type="button" aria-label="Open the folder of ${esc(r.name)}'s finished picture" data-ffolder="${esc(ff[0].rel)}">Open its folder</button>`);
          if(d.status==="done") bits.unshift(`<span class="donepill">✓ Done${d.done_marked?" · marked by you":""}</span>`);
          if(d.printed) bits.push(`<span class="printed">✓ Printed ${esc(fmtNight(String(d.printed).slice(0,10)))}</span>`);
          if(canMark){
            if(d.status==="done"){
              bits.push(d.printed?`<button type="button" aria-label="Mark ${esc(r.name)} as not printed" data-mkey="${esc(d.key)}" data-mwhat="not-printed">Not printed</button>`:`<button type="button" aria-label="Mark ${esc(r.name)} printed" data-mkey="${esc(d.key)}" data-mwhat="printed" title="Ticks this project as printed, with today's date. You can undo it.">Mark printed</button>`);
              if(d.done_marked) bits.push(`<button type="button" aria-label="Undo Mark done for ${esc(r.name)}" data-mkey="${esc(d.key)}" data-mwhat="not-done" title="Takes your Done mark away${ff.length?"; the finished picture still keeps it Done":""}.">Undo Mark done</button>`);
            } else bits.push(`<button type="button" aria-label="Mark ${esc(r.name)} done" data-mkey="${esc(d.key)}" data-mwhat="done" title="Moves this to Done now, with or without a picture. You can undo it.">Mark done</button>`);
            bits.push(`<button type="button" aria-label="Link a picture to ${esc(r.name)}" data-mpick="${esc(d.key)}" data-mname="${esc(r.name)}" title="Choose this project's finished picture from Final Astro Images. No renaming needed.">Link a picture…</button>`);
          }
          fin=bits.join("");
        }
        const nights=d.nights?d.nights+" night"+(d.nights===1?"":"s"):"";
        const frames=d.frames?` · ${Number(d.frames).toLocaleString("en-GB")} frames`:"";
        const btn=d.archive_rel?(archDown?`<button type="button" disabled title="The archive isn't reachable from this ${esc(SIDES.here||"computer")} now. Mount it, then press Refresh now.">Archive unavailable</button>`
            :`<button type="button" data-xopen="${esc(d.archive_rel)}" aria-label="Open ${esc(r.name)} in ${esc(pj.opener||"Finder")}">${label}</button>`)
          :(locs.length?`<span class="ad-nowhere">${!locs.includes("chillblast_archive")?"not shipped to the archive yet":"no folder on the archive"}</span>`:"");
        const isOn=d.key&&typeof projSel!=="undefined"&&projSel===d.key;
        const nameHtml=d.key?`<a href="#" class="tlink" data-pkey="${esc(d.key)}" aria-label="Details of ${esc(r.name)} on the ${esc(scopeOf(d))}">${esc(r.name)}</a>`:esc(r.name);
        // 1.17.0: a compact row. Name and hours; scope and where; why (one line, the whole of it in the details); one line of actions
        const why=reason(d)+(calText(d)?" · "+calText(d):"");
        return `<div class="ad-row${isOn?" on":""}"${d.key?` data-prow="${esc(d.key)}"`:""}>${thumb}
          <div class="tmain"><div class="tname">${nameHtml}</div><div class="tmeta"><span>${esc(scopeOf(d))}</span>${chips}</div><div class="tnote" title="${esc(why)}">${esc(reason(d))}${calText(d)?` · <span class="${(d.calibration.missing||[]).length||(!d.calibration.darks&&!d.calibration.flats)?"ad-calmiss":""}">${esc(calText(d))}</span>`:""}</div><div class="ad-fin">${mark}${fin}${btn}</div></div>
          <div class="tstats"><div class="big">${esc(fmtHours(d.integration_seconds))}</div><div class="small">${esc(nights+frames)}</div></div></div>`;
      };
  const sect=(status,open)=>{
    const list=orderRows(vis.filter(r=>r.d.status===status&&!isSample(r.d)));   // samples leave every section and count (§6.2)
    if(!list.length) return "";
    const want=secOpen[status]; open=typeof want==="boolean"?want:open;
    return `<details class="ad-sec" id="adsec-${status}"${open||q||list.some(r=>r.d.key&&r.d.key===opts.just)?" open":""}><summary class="eyebrow">${PROJ_STATUS[status]} · ${list.length}</summary>`+list.map(rowHtml).join("")+"</details>";
  };
  // the samples: one closed group at the bottom, never in a count
  const sampSect=()=>{ const list=orderRows(vis.filter(r=>isSample(r.d))); if(!list.length) return "";
    return `<details class="ad-sec ad-samples" id="adsec-sample"${q||secOpen.sample===true||list.some(r=>r.d.key&&r.d.key===opts.just)?" open":""}><summary class="eyebrow">Samples · ${list.length}</summary><p class="ad-note">Under ${sampleMin} minutes of integration, or flagged by you as a quick look: set aside from every count and queue.</p>`+list.map(rowHtml).join("")+"</details>"; };
  const when=(doc.generated_at||"").slice(0,10), whenFull=fmtWhen(doc.generated_at);
  const snaps=(doc.sources&&Array.isArray(doc.sources.snapshots))?doc.sources.snapshots.filter(m=>m&&m.rows):[];
  const snapNote=snaps.map(m=>`${esc(m.machine||"the other computer")}'s record as of ${esc(fmtNight(String(m.at||"").slice(0,10))||"an unknown time")}${typeof m.age_hours==="number"&&m.age_hours>=36?` (${Math.floor(m.age_hours/24)} day${Math.floor(m.age_hours/24)===1?"":"s"} old)`:""}`).join("; ");
  const warnList=(doc.warnings||[]).map(w=>/doesn't know|unrecognised target|could not be read|day\(s\) old|newer importer/.test(w)?`<p class="ad-warn">⚠ ${esc(w)}</p>`:`<p class="ad-note">⚠ ${esc(w)}</p>`);
  const nBad=warnList.filter(w=>w.includes('class="ad-warn"')).length;
  const warns=warnList.length?`<details class="ad-warns${nBad?" bad":""}"><summary>⚠ ${warnList.length} note${warnList.length===1?"":"s"} about this list · View details</summary>${warnList.join("")}</details>`:"";
  const scopeSel=`<select id="deskScope" aria-label="Scope"><option value="">All scopes (${rows.length})</option>${Object.keys(scopes).sort().map(k=>`<option value="${esc(k)}"${k===pick?" selected":""}>${esc(k)} (${scopes[k]})</option>`).join("")}</select>`;
  const nOf=k=>vis.filter(r=>k==="sample"?isSample(r.d):(r.d.status===k&&!isSample(r.d))).length;
  const stages=`<div class="ad-stages" role="navigation" aria-label="Stages">`+[["ready_to_process","To process"],["in_progress","In progress"],["capturing","Still capturing"],["done","Done"],["sample","Samples"]]
      .map(([k,w])=>nOf(k)?`<a class="chip stage" href="#adsec-${k}" data-stage="${k}">${w} <span class="n">${nOf(k)}</span></a>`:"").join("")+`</div>`;
  const head=`<div class="ad-head"><input class="ad-search" id="deskFind" type="search" placeholder="Search projects" aria-label="Search projects" value="${esc(findRaw)}">${scopeSel}`
    +`<label class="ad-hereonly" title="Shows only the projects whose frames are in this computer's own import folders now (looked for on its disk when the list was worked out)."><input type="checkbox" id="deskHere"${opts.hereOnly?" checked":""}> Only what's on this ${esc(SIDES.here)} (${nHere})</label></div>`;
  const legend=`<details class="ad-how"><summary>How readiness works</summary><p class="ad-legend">Each ASIAir row also says what calibration (darks, flats, bias) is linked to its lights; the Seestar calibrates itself. <strong>To process</strong>: no new frames for ${quiet} nights and no master saved, newest ready first. <strong>In progress</strong>: a master of yours is in the object's folder on the archive. <strong>Still capturing</strong>: frames within the last ${quiet} nights, or kept open by you. <strong>Done</strong>: a finished picture in Final Astro Images names the object and the scope. <strong>Samples</strong>: under ${sampleMin} minutes of integration, or your quick-look flag; set aside from every count and queue. Each section is most recent capture first, the same order as the Observatory.</p></details>`;
  // Still capturing is open too (1.11.6): folded shut it hid everything pulled in the last fortnight
  const body=sect("ready_to_process",true)+sect("in_progress",false)+sect("capturing",true)+sect("done",false)+sampSect();
  const real=inScope.filter(r=>!isSample(r.d)), nSamp=inScope.length-real.length;
  const cap=real.filter(r=>r.d.status==="capturing"), done=real.filter(r=>r.d.status==="done").length;
  const soonest=cap.map(r=>readyFrom(r.d)).filter(Boolean).sort()[0];
  const tail=rows.length?`<p class="ad-note" style="margin-top:8px">${cap.length} still capturing${soonest?` (the first is ready from ${esc(fmtNight(soonest))})`:""}, ${done} done${nSamp?`, ${nSamp} sample${nSamp===1?"":"s"} set aside`:""}.</p>`
    :`<p class="ad-note">No captures were counted on this computer yet.</p>`;
  const pub=doc.sources&&doc.sources.published_by?` This is the ${esc(String(doc.sources.published_by).toUpperCase()==="PC"?"PC":"Mac")}'s list (it sees the masters and the finished pictures), published on the archive; complete up to the other computer's last ship.`:"";
  // what the detail pane and the summary read (1.17.0): every dataset with its words, by key
  projectsHtml.rows=rows.map(r=>({key:r.d.key||"",name:r.name,tid:r.tid,d:r.d,scope:scopeOf(r.d),reason:reason(r.d),cal:calText(r.d),sample:isSample(r.d),here:isHere(r.d)}));
  projectsHtml.ctx={canMark,archDown,opener:pj.opener||"Finder",quiet};
  const none=q?`<p class="ad-note">No project matches “${esc(find)}”${pick||opts.hereOnly?" with these filters":""}. The search looks at names, catalogue codes and scopes.</p>`
    :(rows.length?`<p class="ad-note">${opts.hereOnly?`Nothing of ${pick?esc(pick):"any scope"} is on this ${esc(SIDES.here)} now. Untick the box to see what is on the archive.`:"Nothing is waiting to process."}</p>`:"");
  return head+stages+`<div class="ad-note" id="deskProjMsg" aria-live="polite"></div>`+warns+(body||none)+tail
    +`<div class="ad-note ad-worked">Worked out ${whenFull?esc(whenFull):(when?esc(fmtNight(when)):"at an unknown time")}${snapNote?` from ${snapNote}`:""}.${pub} <button type="button" id="deskRefresh" title="Works the list out again from your records. It only reads them and writes this one list.">Refresh now</button></div>`+legend;
}
let PJ=null, deskScopeSel="", deskHereOnly=false, deskFind="", projSel=null, deskBackY=0;
let deskSecs={}, deskJust=null;      // 1.18.0: which sections are open; the project a mark was just set on {key, words}
const READY_WORDS={complete:"Marked ready. It is under To process now.",open:"Kept open. It stays under Still capturing.",auto:"Mark taken away. The rule decides again."};
const MARK_WORDS={done:"Marked done. It is under Done now.","not-done":"Done mark taken away.",printed:"Marked printed.","not-printed":"Printed mark taken away.",link:"Picture linked."};
try{ deskHereOnly=localStorage.getItem("deskHereOnly")==="1"; }catch(e){}
function renderProjects(keepPane){
  const box=$("#deskProjects");
  const hadFocus=document.activeElement&&document.activeElement.id==="deskFind", caret=hadFocus?document.activeElement.selectionStart:null;
  if(deskJust&&Date.now()-deskJust.at>600000) deskJust=null;      // the acknowledgement stays ten minutes, so it is still there after a change of tab
  const just=deskJust;
  try{ box.innerHTML=projectsHtml(PJ,{scope:deskScopeSel,hereOnly:deskHereOnly,find:deskFind,open:deskSecs,just:(just&&!just.shown)?just.key:null,archiveUp:desk&&typeof desk.reachable==="boolean"?desk.reachable:undefined}); }
  catch(e){ box.innerHTML=`<p class="ad-note">The To-process list couldn't be shown (${esc(String(e))}). Press Refresh now, or run the importer with --projects.</p>`; return; }
  // feedback lands right under the row that was pressed, never at the top of the list
  const rowSay=(b,t,bad,quiet)=>{ const row=b.closest(".ad-row"); if(!row) return;
    let m=row.nextElementSibling; if(!m||!m.classList.contains("ad-rowmsg")){
      m=document.createElement("div"); m.className="ad-rowmsg"; m.setAttribute("aria-live","polite"); row.after(m); }
    m.textContent=t; m.classList.toggle("bad",!!bad); if(!quiet){ try{ m.scrollIntoView({block:"nearest"}); }catch(e){} } };
  box.querySelectorAll("[data-xopen]").forEach(b=>b.addEventListener("click",async ev=>{
    ev.stopPropagation(); const lbl=b.textContent; b.disabled=true; b.textContent="Opening…";
    let res; try{ res=await api("/api/archive/open",{rel:b.dataset.xopen}); }
    catch(e){ res={error:"The FITS Importer isn't answering. Use Restart FITS Importer on the Desktop."}; }
    b.disabled=false; b.textContent=lbl;
    rowSay(b, res.ok?`Opened in ${PJ&&PJ.opener||"Finder"}. If you can't see it, it is behind this window: look for it on the taskbar (the Dock on a Mac).`
      :res.error==="not in the archive"?"That folder isn't on the archive right now. Is the archive drive (or share) connected, or was the folder renamed?"
      :(res.error||"Couldn't open that folder."), !res.ok);
  }));
  // only a real click (or Enter / Space) on a section's heading is Brett's choice; a search or a mark that opens one is not
  box.querySelectorAll("details.ad-sec>summary").forEach(sm=>sm.addEventListener("click",()=>{ const dt=sm.parentNode; deskSecs[dt.id.replace("adsec-","")]=!dt.open; }));
  if(just){ const row=[...box.querySelectorAll("[data-prow]")].find(r=>r.dataset.prow===just.key);
    if(row){ row.classList.add("just"); rowSay(row.querySelector("a")||row.firstElementChild, just.words, false, true);
      if(!just.shown&&box.offsetParent!==null) deskJustShow(row); } }
  // 1.17.0: the name is the link to the details (a click anywhere else on the row does the same, for the mouse)
  box.querySelectorAll("[data-pkey]").forEach(a=>a.addEventListener("click",ev=>{ ev.preventDefault(); ev.stopPropagation(); projOpen(a.dataset.pkey); }));
  box.querySelectorAll("[data-prow]").forEach(r=>r.addEventListener("click",ev=>{ if(ev.target.closest("button,a,input,select,summary")) return; projOpen(r.dataset.prow); }));
  box.querySelectorAll("a.stage").forEach(a=>a.addEventListener("click",ev=>{ ev.preventDefault(); const t=document.getElementById(a.getAttribute("href").slice(1)); if(t){ t.open=true; deskSecs[t.id.replace("adsec-","")]=true; try{ t.scrollIntoView({block:"start",behavior:"smooth"}); }catch(e){} const sm=t.querySelector("summary"); if(sm) sm.focus({preventScroll:true}); } }));
  const fi=$("#deskFind"); if(fi){ fi.addEventListener("input",()=>{ deskFind=fi.value; renderProjects(true); });
    if(hadFocus){ fi.focus(); try{ fi.setSelectionRange(caret,caret); }catch(e){} } }
  if(!keepPane) projPane();
  const sel=$("#deskScope"); if(sel) sel.addEventListener("change",()=>{ deskScopeSel=sel.value; renderProjects(true); });
  const hb=$("#deskHere"); if(hb) hb.addEventListener("change",()=>{ deskHereOnly=hb.checked; try{ localStorage.setItem("deskHereOnly",deskHereOnly?"1":"0"); }catch(e){} renderProjects(true); });
  // the hand-set mark: one request, the button greyed while the list is worked out again
  box.querySelectorAll("[data-ckey]").forEach(b=>b.addEventListener("click",async ev=>{
    ev.stopPropagation(); if(b.disabled) return;
    const lbl=b.textContent; b.disabled=true; b.textContent="Working it out…";
    let res; try{ res=await api("/api/projects/capture-state",{key:b.dataset.ckey,state:b.dataset.cstate}); }catch(e){ res={ok:false,error:"The FITS Importer isn't answering."}; }
    if(!res||!res.ok){ b.disabled=false; b.textContent=lbl; rowSay(b,(res&&res.error)||"That could not be done; see the Activity log.",true); return; }
    deskJust={key:b.dataset.ckey,words:READY_WORDS[b.dataset.cstate]||"Done.",at:Date.now(),shown:false};
    await loadProjects();
  }));
  // 1.15.0: the finished picture and the hand-set marks
  box.querySelectorAll("[data-fopen],[data-ffolder]").forEach(b=>b.addEventListener("click",async ev=>{
    ev.stopPropagation();
    const res=await finOpen(b.dataset.fopen||b.dataset.ffolder, !b.dataset.fopen);
    if(!res.ok) rowSay(b,res.error||"That could not be opened; see the Activity log.",true);
  }));
  box.querySelectorAll("[data-mkey]").forEach(b=>b.addEventListener("click",async ev=>{
    ev.stopPropagation(); if(b.disabled) return;
    const lbl=b.textContent; b.disabled=true; b.textContent="Working it out…";
    const res=await projMark(b.dataset.mkey,b.dataset.mwhat);
    if(!res.ok){ b.disabled=false; b.textContent=lbl; rowSay(b,res.error||"That could not be done; see the Activity log.",true); }
  }));
  box.querySelectorAll("[data-mpick]").forEach(b=>b.addEventListener("click",ev=>{ ev.stopPropagation(); finPick(b.dataset.mpick,b.dataset.mname); }));
  const rb=$("#deskRefresh"); if(rb) rb.addEventListener("click",async()=>{
    rb.disabled=true; const lbl=rb.textContent; rb.textContent="Working it out…";
    let res; try{ res=await api("/api/projects/rebuild",{}); }catch(e){ res={ok:false,error:"The FITS Importer isn't answering."}; }
    rb.disabled=false; rb.textContent=lbl;
    if(!res.ok){ const m=$("#deskProjMsg"); if(m) m.textContent=res.error||"The list couldn't be rebuilt; see the Activity log."; return; }
    await loadProjects();
  });
}
// ── 1.15.0: open a finished picture, set a mark, choose a picture (the To process tab and the Observatory use these) ──
async function finOpen(rel, folder){
  try{ return await api("/api/finals/open",{rel,folder:!!folder})||{ok:false}; }catch(e){ return {ok:false,error:"The FITS Importer isn't answering."}; }
}
function obsShowing(){ const f=$("#obsFrame"); return !!(f&&f.offsetParent!==null&&/\/observatory/.test(f.getAttribute("src")||"")); }
async function projMark(key, what, rel){
  let res; try{ res=await api("/api/projects/mark",rel?{key,what,rel}:{key,what}); }catch(e){ res={ok:false,error:"The FITS Importer isn't answering."}; }
  res=res||{ok:false};
  if(res.ok){ deskJust={key,words:MARK_WORDS[what]||"Done.",at:Date.now(),shown:false}; await loadProjects(); if(obsShowing()) loadObservatory(); }
  return res;
}
let finPickKey="";
function finPickKeys(e){ const d=$("#finPick"); if(!d) return;
  if(e.key==="Escape"){ e.preventDefault(); finPickClose(); return; }
  if(e.key!=="Tab") return;
  const f=[...d.querySelectorAll("button")]; if(!f.length) return;
  const first=f[0], last=f[f.length-1], inside=d.contains(document.activeElement);
  if(!inside){ e.preventDefault(); first.focus(); }
  else if(e.shiftKey&&document.activeElement===first){ e.preventDefault(); last.focus(); }
  else if(!e.shiftKey&&document.activeElement===last){ e.preventDefault(); first.focus(); } }
function finPickClose(){ const d=$("#finPick"); if(!d) return; d.remove(); document.removeEventListener("keydown",finPickKeys,true);
  const b=finPickKey&&document.querySelector('[data-mpick="'+CSS.escape(finPickKey)+'"]'); if(b) b.focus(); }
async function finPick(key, name){
  finPickClose(); finPickKey=key||"";
  const d=document.createElement("div"); d.id="finPick"; d.setAttribute("role","dialog"); d.setAttribute("aria-modal","true"); d.setAttribute("aria-label","Choose the finished picture");
  d.innerHTML=`<div class="box"><h3>The finished picture of ${esc(name||"this project")}</h3><div class="ad-note" id="finPickNote">Looking in Final Astro Images…</div><div class="grid" id="finPickGrid"></div><div style="margin-top:10px;text-align:right"><button type="button" id="finPickCancel">Cancel</button></div></div>`;
  document.body.appendChild(d);
  d.addEventListener("click",e=>{ if(e.target===d) finPickClose(); });
  document.addEventListener("keydown",finPickKeys,true);
  $("#finPickCancel").addEventListener("click",finPickClose); $("#finPickCancel").focus();
  let r; try{ r=await api("/api/finals/recent"); }catch(e){ r={ok:false,why:"The FITS Importer isn't answering."}; }
  if(!$("#finPick")) return;
  const files=(r&&r.files)||[];
  $("#finPickNote").textContent=!r||!r.ok?("Final Astro Images could not be read: "+((r&&r.why)||"unknown")):(files.length?`The newest ${files.length} picture${files.length===1?"":"s"} in ${r.folder}, newest first. Click the one that is this project's.`:`No pictures in ${r.folder} yet. Save the JPG or TIF there first.`);
  $("#finPickGrid").innerHTML=files.map((f,i)=>`<button type="button" class="pic" data-i="${i}"><span class="ad-thumb"><img loading="lazy" alt="" src="/api/finals/thumb?rel=${encodeURIComponent(f.rel)}" onerror="this.parentNode.classList.add('noimg')"><span>${esc((f.name.split(".").pop()||"").slice(0,4))}</span></span><b>${esc(f.name)}</b><small>${esc(f.folder?f.folder+" · ":"")}saved ${esc(fmtNight(f.saved))}${(f.of||[]).length?" · already a project's picture":""}</small></button>`).join("");
  $("#finPickGrid").querySelectorAll(".pic").forEach(b=>b.addEventListener("click",async()=>{
    const f=files[+b.dataset.i]; $("#finPickNote").textContent="Linking "+f.name+"…";
    const res=await projMark(key,"link",f.rel);
    if(res.ok) finPickClose(); else if($("#finPickNote")) $("#finPickNote").textContent=res.error||"That could not be done; see the Activity log.";
  }));
}
// 1.18.0: the acknowledgement is brought into view once, then left alone; it goes 30 s after it was seen
function deskJustShow(row){
  const just=deskJust; if(!just||just.shown) return; just.shown=true;
  const sec=row.closest("details.ad-sec"); if(sec){ sec.open=true; deskSecs[sec.id.replace("adsec-","")]=true; }
  try{ row.scrollIntoView({block:"center"}); }catch(e){}
  if(!document.activeElement||document.activeElement===document.body){ const a=row.querySelector("a.tlink"); if(a) a.focus({preventScroll:true}); }
  setTimeout(()=>{ if(deskJust!==just) return; deskJust=null;
    document.querySelectorAll("#deskProjects .ad-row.just").forEach(r=>{ r.classList.remove("just"); const m=r.nextElementSibling; if(m&&m.classList.contains("ad-rowmsg")&&m.textContent===just.words) m.remove(); }); }, 30000);
}
// ── 1.17.0: the right-hand pane ──
function projPane(){
  const box=$("#deskDetail"); if(!box||!PJ) return;
  if(!PJ.ok){ if(!deskSel){ projSel=null; box.innerHTML=`<div class="eyebrow">Projects</div><p class="ad-note">The list hasn't been worked out yet. Press Refresh now on the left, or pick a folder under Folders on the archive.</p>`; } return; }
  if(deskSel&&!projSel) return;                       // an archive folder is open there: leave it
  const cols=document.querySelector(".ad-cols");
  if(!projSel){ box.innerHTML=projectSummaryHtml(); if(cols) cols.classList.remove("detail-open"); }
  else box.innerHTML=projectDetailHtml(projSel);
  box.querySelectorAll("[data-pkey]").forEach(a=>a.addEventListener("click",ev=>{ ev.preventDefault(); projOpen(a.dataset.pkey); }));
  const say=(t,bad)=>{ const m=$("#deskActMsg"); if(m){ m.textContent=t; m.className="ad-note"+(bad?" bad":""); } };
  const back=$("#deskBack"); if(back) back.addEventListener("click",projBack);
  box.querySelectorAll("[data-fopen],[data-ffolder]").forEach(b=>b.addEventListener("click",async()=>{ const res=await finOpen(b.dataset.fopen||b.dataset.ffolder,!b.dataset.fopen); say(res.ok?"Opened. If you can't see it, it is behind this window.":(res.error||"That could not be opened."),!res.ok); }));
  box.querySelectorAll("[data-mkey]").forEach(b=>b.addEventListener("click",async()=>{ b.disabled=true; say("Working it out…"); const res=await projMark(b.dataset.mkey,b.dataset.mwhat); if(!res.ok){ b.disabled=false; say(res.error||"That could not be done.",true); } }));
  box.querySelectorAll("[data-ckey]").forEach(b=>b.addEventListener("click",async()=>{ b.disabled=true; say("Working it out…");
    let res; try{ res=await api("/api/projects/capture-state",{key:b.dataset.ckey,state:b.dataset.cstate}); }catch(e){ res={ok:false,error:"The FITS Importer isn't answering."}; }
    if(!res||!res.ok){ b.disabled=false; say((res&&res.error)||"That could not be done.",true); return; }
    deskJust={key:b.dataset.ckey,words:READY_WORDS[b.dataset.cstate]||"Done.",at:Date.now(),shown:false}; await loadProjects(); }));
  box.querySelectorAll("[data-mpick]").forEach(b=>b.addEventListener("click",()=>finPick(b.dataset.mpick,b.dataset.mname)));
  if(deskJust&&projSel&&deskJust.key===projSel) say(deskJust.words);
  const fb=$("#deskFolderBox"); if(fb) deskOpen(fb.dataset.rel, fb);
}
function projOpen(key){
  const cols=document.querySelector(".ad-cols");
  if(cols&&!cols.classList.contains("detail-open")) deskBackY=window.scrollY||0;
  const inPane=!!(document.activeElement&&document.activeElement.closest&&document.activeElement.closest("#deskDetail"));
  projSel=key; deskSel=null; if(desk&&!desk.error) renderDeskList();
  document.querySelectorAll("#deskProjects [data-prow]").forEach(r=>r.classList.toggle("on",r.dataset.prow===key));
  if(cols) cols.classList.add("detail-open");
  projPane();
  if(inPane){ const t=document.querySelector("#deskDetail .ad-title"); if(t){ t.tabIndex=-1; t.focus(); } }
  const box=$("#deskDetail"); if(box){ box.scrollTop=0; if(matchMedia("(max-width:1000px)").matches){ try{ window.scrollTo(0,0); }catch(e){} const b=$("#deskBack"); if(b) b.focus(); } }
}
function projBack(){
  const key=projSel, cols=document.querySelector(".ad-cols");
  if(cols) cols.classList.remove("detail-open");
  const jr=deskJust&&!deskJust.shown&&document.querySelector("#deskProjects .ad-row.just");
  if(jr){ const a=jr.querySelector("a.tlink"); if(a) a.focus({preventScroll:true}); deskJustShow(jr); return; }     // a mark was just set: go to its row
  try{ window.scrollTo(0,deskBackY); }catch(e){}
  const a=key&&document.querySelector(`#deskProjects [data-pkey="${CSS.escape(key)}"]`); if(a) a.focus({preventScroll:true});
}
function loadObservatory(){
  $("#obsNote").textContent="Working it out…";
  $("#obsHead").style.display="";          // shown while the frame loads or is a note (1.7.5)
  $("#obsFrame").src="/observatory?t="+Date.now();
}
// The frame loaded but said nothing (a note page, not the Observatory): the
// note above it must not keep saying "Working it out…" (1.7.1 review). A
// late observatory-ready message still overwrites this.
$("#obsFrame").addEventListener("load",()=>{ setTimeout(()=>{ if($("#obsNote").textContent==="Working it out…") $("#obsNote").textContent="See the note in the frame."; }, 600); });
try{ if(!/Mac|iPhone|iPad/.test(navigator.platform||"")){ const mt=$("#macTip"); if(mt) mt.style.display="none"; } }catch(e){}
$("#logToggle").addEventListener("click",()=>{ logOpen=$("#logcard").classList.contains("quiet"); renderLogState(LOGLINES); });
$("#obsRefresh").addEventListener("click",async()=>{
  const b=$("#obsRefresh"); b.disabled=true; $("#obsNote").textContent="Rebuilding from your records…";
  let res; try{ res=await api("/api/projects/rebuild",{}); }catch(e){ res={ok:false,error:"The FITS Importer isn't answering."}; }
  b.disabled=false;
  if(res&&res.ok){ loadObservatory(); loadProjects(); }
  else $("#obsNote").textContent=(res&&(res.error||res.said))?String(res.error||res.said).trim().split("\n").pop():"The list couldn't be rebuilt.";
});
// The Observatory page is framed from this same panel; it asks for two things
// only: open a folder on the archive (the same archive-only open as the To
// process list), or show a dataset on the To process tab. Nothing else is
// accepted, and only from that frame.
window.addEventListener("message",async e=>{
  const fr=$("#obsFrame");
  if(e.origin!==location.origin || !fr || e.source!==fr.contentWindow || !e.data || typeof e.data!=="object") return;
  const d=e.data;
  if(d.kind==="observatory-ready"){
    const from=d.servedFrom&&d.servedFrom.machine?` · the ${esc(d.servedFrom.machine)}'s complete list`:"";
    $("#obsNote").textContent=`Worked out ${d.generatedAt||"?"}${from}${d.warnings?` · ${d.warnings} warning${d.warnings===1?"":"s"} (see Data checks)`:""}`;
    // 1.7.5: the page carries its own freshness line and Refresh, so this row goes
    $("#obsHead").style.display="none";
  } else if(d.kind==="observatory-refresh"){
    $("#obsRefresh").click();              // the page's Refresh now: the same rebuild (1.7.5)
  } else if(d.kind==="open-panel"){
    const b=document.querySelector('.tabs button[data-tab="panel"]'); if(b) b.click();
  } else if(d.kind==="archive-open" && typeof d.rel==="string"){
    let res; try{ res=await api("/api/archive/open",{rel:d.rel}); }catch(err){ res={ok:false,error:"The FITS Importer isn't answering."}; }
    try{ fr.contentWindow.postMessage({kind:"archive-opened",rel:d.rel,ok:!!(res&&res.ok),error:res&&res.error||""},location.origin); }catch(err){}
  } else if((d.kind==="final-open"||d.kind==="final-folder") && typeof d.rel==="string"){
    const res=await finOpen(d.rel, d.kind==="final-folder");
    try{ fr.contentWindow.postMessage({kind:"project-said",key:d.key||"",ok:!!res.ok,text:res.ok?"Opened.":("Couldn't open: "+(res.error||"see the panel"))},location.origin); }catch(err){}
  } else if(d.kind==="project-mark" && typeof d.key==="string" && typeof d.what==="string" && ["done","not-done","printed","not-printed"].includes(d.what)){
    const res=await projMark(d.key,d.what);          // a mark that worked reloads the frame with the new record
    if(!res.ok){ try{ fr.contentWindow.postMessage({kind:"project-said",key:d.key,ok:false,text:res.error||"That could not be done; see the panel."},location.origin); }catch(err){} }
  } else if(d.kind==="finals-pick" && typeof d.key==="string"){
    finPick(d.key, typeof d.name==="string"?d.name:"");
  } else if(d.kind==="archive-show" && typeof d.rel==="string"){
    const b=document.querySelector('.tabs button[data-tab="archive"]'); if(b) b.click();
    deskSel=d.rel; try{ await deskOpen(d.rel); }catch(err){}
  }
});
let pjSeq=0;
async function loadProjects(){
  const n=++pjSeq; let r;
  try{ r=await api("/api/projects"); }catch(e){ r={ok:false,why:"unreadable"}; }
  if(n!==pjSeq) return;                 // a newer request is on its way: its answer wins
  PJ=r; renderProjects();
}
async function loadDesk(){
  loadProjects();
  try{
    desk=await api("/api/archive/index");
  }catch(e){ desk={error:String(e)}; }
  if(desk.error){ $("#deskNote").textContent=desk.error; const dc=$("#deskCount"); if(dc) dc.textContent="couldn't be read"; const df=$("#deskFolders"); if(df) df.open=true; return; }
  if(PJ) renderProjects();              // the rows now know whether the archive can be reached
  const note=[];
  note.push(desk.reachable?`Archive: ${desk.archive}.`:`The archive isn't reachable at ${desk.archive}.`);
  note.push(desk.datasetFound?`Folder states come from the live list above where the folder is known to it, otherwise from the August 2026 drive scan of ${desk.generatedAt||"?"} (older than the list above).`
    :`Folder states come from the live list above where the folder is known to it; there is no August 2026 drive scan at ${desk.datasetPath}.`);
  $("#deskNote").textContent=note.join(" ");
  if(deskWant===null && location.pathname==="/archive"){
    const q=new URLSearchParams(location.search);
    deskWant={target:(q.get("target")||"").toLowerCase(), code:(q.get("code")||"").toLowerCase(),
              scope:(q.get("scope")||"").toLowerCase()};
    const hit=deskPick(deskWant);
    if(hit){ $("#deskAll").checked=!DESK_TODO.has(hit.state); deskOpen(hit.rel); }
  }
  renderDeskList();
}
function deskPick(w){
  if(!w||(!w.target&&!w.code)) return null;
  const items=desk.items||[];
  const scored=items.map(it=>{
    let sc=0;
    const name=(it.target||"").toLowerCase(), rel=it.rel.toLowerCase();
    if(w.target && name===w.target) sc+=4; else if(w.target && rel.includes(w.target)) sc+=2;
    if(w.code && ((it.codes||[]).some(c=>c.toLowerCase()===w.code) || rel.includes(w.code))) sc+=3;
    if(w.scope && (((it.camera||"")+" "+(it.root||"")).toLowerCase().includes(w.scope.replace("seestar ","")))) sc+=1;
    return [sc,it];
  }).filter(([sc])=>sc>=2).sort((a,b)=>b[0]-a[0]);
  return scored.length?scored[0][1]:null;
}
function renderDeskList(){
  if(!desk||!desk.items) return;
  const all=$("#deskAll").checked, q=$("#deskSearch").value.trim().toLowerCase();
  let rows=desk.items.filter(it=>all||DESK_TODO.has(it.state));
  if(q) rows=rows.filter(it=>(it.target+" "+(it.codes||[]).join(" ")+" "+it.rel).toLowerCase().includes(q));
  rows.sort((a,b)=>(b.hours||0)-(a.hours||0)||a.target.localeCompare(b.target));
  $("#deskListTitle").textContent=all?"Every folder on the archive":"Folders still to process";
  const hours=rows.reduce((n,it)=>n+(it.hours||0),0);
  // 1.16.0: with the archive out of reach its folders are NOT KNOWN: never "0" and never "nothing waiting"
  const cut=desk.reachable===false;
  $("#deskCount").textContent=cut&&!rows.length?"—":`${rows.length} · ${hours.toFixed(1)} h${cut?" (from the August scan; the archive isn't reachable now)":""}`;
  $("#deskList").innerHTML=rows.length?rows.map(it=>`<div class="ad-row${deskSel===it.rel?" on":""}" data-rel="${esc(it.rel)}" tabindex="0" role="button">
      <div class="tmain"><div class="tname">${esc(it.target)}</div>
        <div class="tmeta"><span class="chip plain">${esc(it.root)}</span>${liveState(it.rel)||deskState(it.state)}${it.exists===false?'<span class="chip plain">folder missing</span>':""}</div></div>
      <div class="tstats"><div class="big">${it.hours?it.hours.toFixed(1)+" h":""}</div><div class="small">${it.nights?it.nights+" night"+(it.nights===1?"":"s"):""}</div></div>
    </div>`).join("")
    :(cut?`<p class="ad-warn">Not known: the archive isn't reachable from this ${esc(SIDES.here||"computer")}, so its folders can't be listed. The list above is from the records and is still right.</p>`
      :`<p class="ad-note">${all?"No target folders found.":"Nothing waiting to process. Tick “Show every folder” to see the rest."}</p>`);
  document.querySelectorAll("#deskList .ad-row").forEach(r=>{
    r.addEventListener("click",()=>deskOpen(r.dataset.rel));
    r.addEventListener("keydown",e=>{ if(e.key==="Enter"||e.key===" "){ e.preventDefault(); deskOpen(r.dataset.rel); } });
  });
}
async function deskOpen(rel, into){
  if(!into){ deskSel=rel; projSel=null; renderDeskList();
    document.querySelectorAll("#deskProjects [data-prow]").forEach(r=>r.classList.remove("on"));
    const cols=document.querySelector(".ad-cols"); if(cols) cols.classList.add("detail-open"); }
  const it=((desk&&desk.items)||[]).find(x=>x.rel===rel)||{target:rel.split("/").pop(),rel};
  const box=into||$("#deskDetail");
  const backBtn=into?"":`<button type="button" class="ad-back" id="deskBack">← Back to the list</button>`;
  if(!into) box.innerHTML=`${backBtn}<div class="eyebrow">${esc(it.root||"Archive")}</div><div class="ad-title">${esc(it.target)}</div><p class="ad-note">Reading the folder…</p>`;
  if(!into){ const bk0=box.querySelector("#deskBack"); if(bk0) bk0.addEventListener("click",()=>{ const c=document.querySelector(".ad-cols"); if(c) c.classList.remove("detail-open"); }); }
  const r=await fetch("/api/archive/list?rel="+encodeURIComponent(rel)).then(x=>x.json()).catch(e=>({error:String(e)}));
  if(into&&!into.isConnected) return;                 // another project was picked meanwhile
  if(!into&&(deskSel!==rel||projSel)) return;         // another folder or a project was picked meanwhile
  const wireBack=()=>{ const bk=box.querySelector("#deskBack"); if(bk) bk.addEventListener("click",()=>{ const c=document.querySelector(".ad-cols"); if(c) c.classList.remove("detail-open"); const on=document.querySelector("#deskList .ad-row.on"); if(on) on.focus(); }); };
  if(r.error){ if(!into){ box.insertAdjacentHTML("beforeend",`<p class="ad-note">${esc(r.error)}</p>`); const rd=box.querySelector(".ad-note"); if(rd&&rd.textContent==="Reading the folder…") rd.remove(); return; } if(into) box.innerHTML=`<p class="ad-note">${esc(r.error==="not a folder in the archive"?"Its folder isn't on the archive right now. Is the archive drive (or share) connected, or was the folder renamed?":r.error)}</p>`; return; }
  const filters=Object.entries(it.filters||{}).map(([k,v])=>`${esc(k)} ${v}`).join(", ");
  const facts=[it.hours?it.hours.toFixed(1)+" h":"", it.lights?it.lights.toLocaleString()+" lights":"",
    it.nights?it.nights+" night"+(it.nights===1?"":"s"):"", it.lastNight?"last "+fmtNight(it.lastNight):"", filters].filter(Boolean).join(" · ");
  const fileRows=(list,label)=>list.length?`<div class="ad-sec"><div class="eyebrow">${label} · ${list.length}</div>`+
    list.map(f=>`<div class="ad-file"><span class="nm" title="${esc(f.name)}">${esc(f.name)}</span><span class="mt">${esc(f.date||"")} · ${fmtSize(f.size||0)}</span><button data-open="${esc(f.rel)}">Open</button></div>`).join("")+`</div>`:"";
  const folderRows=(list,label)=>list.length?`<div class="ad-sec"><div class="eyebrow">${label} · ${list.length}</div>`+
    list.map(f=>`<div class="ad-file"><span class="nm">${esc(f.name)}</span><span class="mt">${f.frames} frame${f.frames===1?"":"s"}</span><button data-open="${esc(f.rel)}">Open</button></div>`).join("")+`</div>`:"";
  box.innerHTML=(into?"":`${backBtn}<div class="eyebrow">${esc(it.root||"Archive")}</div>
    <div class="ad-title">${esc(it.target)}</div>
    <div class="tmeta">${deskState(it.state)}${it.evidence?`<span>${esc(it.evidence)}</span>`:""}</div>
    ${facts?`<div class="ad-facts">${facts}</div>`:""}`)+`
    <div class="ad-path"><code id="deskPath">${esc(r.abs)}</code><button id="deskCopy">Copy path</button></div>
    <div class="ad-btns"><button class="primary" data-open="${esc(r.rel)}">Open folder</button>
      <button id="deskSiril"${desk&&desk.sirilFound?(desk.sirilWorkRoot?` title="Siril works in ${esc(desk.sirilWorkRoot)}, in a folder named after this one. Nothing is written in the archive."`:""):` title="Siril not found at ${esc((desk&&desk.sirilPath)||"")}"`}>${desk&&desk.sirilWorkRoot?"Start Siril on the processing disk":"Start Siril here"}</button></div>
    <div id="deskMsg" aria-live="polite"></div>
    <p class="ad-hint">For PixInsight WBPP, SyQon or Lightroom: open the folder and drag the nights in. A master opens in PixInsight and a finished picture in its usual app, from the lists below.</p>
    ${folderRows(r.nights,"Nights")}
    ${fileRows(r.masters,"Masters")}
    ${fileRows(r.processed,"Processed files")}
    ${fileRows(r.finals,"Finished pictures")}
    ${r.autostacks?`<div class="ad-sec"><div class="eyebrow">Seestar autostacks</div><p class="ad-note">${r.autostacks} in this folder (the scope's own live stacks).</p></div>`:""}
    ${folderRows(r.folders,"Other folders")}
    ${r.working?`<p class="ad-note">Also here: ${esc("_Working Files")} (regenerable, safe to delete by hand).</p>`:""}
    ${r.truncated?`<p class="ad-note">This folder is very large; the lists stop after the first few hundred items.</p>`:""}
    ${r.frames===0&&!r.nights.length?`<p class="ad-note">No light frames found in this folder.</p>`:""}`;
  wireBack();
  const msg=(t,bad)=>{ const m=$("#deskMsg"); m.textContent=t; m.className=bad?"bad":""; };
  box.querySelectorAll("[data-open]").forEach(b=>b.addEventListener("click",async()=>{
    let res; try{ res=await api("/api/archive/open",{rel:b.dataset.open}); }
    catch(e){ res={error:"The FITS Importer isn't answering."}; }
    msg(res.ok?"Opened. If you can't see it, it is behind this window.":(res.error||"Couldn't open that."),!res.ok);
  }));
  $("#deskSiril").addEventListener("click",async()=>{
    const res=await api("/api/archive/siril",{rel:r.rel});
    msg(res.ok?(desk&&desk.sirilWorkRoot&&res.workdir?"Siril is starting in "+res.workdir+" (not in the archive).":"Siril is starting in this folder."):(res.error||"Couldn't start Siril."),!res.ok);
  });
  $("#deskCopy").addEventListener("click",async()=>{
    try{ await navigator.clipboard.writeText(r.abs); msg("Path copied."); }
    catch(e){ const sel=window.getSelection(), rg=document.createRange(); rg.selectNodeContents($("#deskPath"));
      sel.removeAllRanges(); sel.addRange(rg); msg("Path selected: press Ctrl+C (⌘C on a Mac)."); }
  });
}
$("#deskSearch").addEventListener("input",renderDeskList);
$("#deskAll").addEventListener("change",renderDeskList);
if(location.pathname==="/archive"){
  const b=document.querySelector('.tabs button[data-tab="archive"]');
  if(b) b.click();
}

// One poll in flight at a time, and an older answer never paints over a newer
// one (1.7.1 review). The Report tab reloads when a report finished (the status
// leaves "reporting", or a new report exists), not on a timer.
let tickBusy=false, tickSeq=0, prevStatus=null, prevReportAt=undefined, prevHasReport=undefined;
async function tick(){
  if(tickBusy) return;
  tickBusy=true;
  const seq=++tickSeq;
  try{
    const s=await api("/api/state");
    if(seq!==tickSeq) return;
    if(s.boot&&s.boot!==BOOT) showStale();
    if(s.sides) SIDES=s.sides;
    if(s.dashboardAt!==undefined && s.dashboardAt!==dashAt){ dashAt=s.dashboardAt; if(dashShown) showDash(); }
    if((prevStatus==="reporting" && s.status!=="reporting") || (prevHasReport!==undefined && s.hasReport!==prevHasReport)
       || (prevReportAt!==undefined && s.reportAt!==prevReportAt)) loadReport();
    prevStatus=s.status; prevHasReport=s.hasReport; prevReportAt=s.reportAt;
  $("#camDot").className="dot"+(s.cameraPresent?" on":"");
    $("#camText").textContent=s.cameraPresent?((s.devices||[]).join(" + ")||"camera")+" connected":"no camera connected";
    busy = s.status!=="idle";
    $("#busyDot").className="dot"+(busy?" busy":"");
    $("#statusText").textContent=busy?s.status+"…":"idle";
    ["btnScan","btnEject"].forEach(id=>$("#"+id).disabled=busy||!s.cameraPresent);
    $("#btnReport").disabled=busy;
    const sp=Array.isArray(s.setupProblems)?s.setupProblems:[], spl=$("#setupLine");
    if(spl){ spl.hidden=!sp.length; const t=sp.join("  "); if(spl.textContent!==t) spl.textContent=t; }
    const sum=s.statusSummary, sl=$("#safeLine");
    sl.hidden=!sum;
    if(sum){ sl.textContent=sum.text; sl.className="safe"+(sum.safe?"":" warn");
             sl.title=sum.onlyHere?STATUS_TIP:(sum.notFound?notFoundTip(sum):""); }
    if(s.scan && (s.scannedAt!==lastScanStamp)){
      lastScanStamp=s.scannedAt;      // kept even if the drawing fails: no retry every second
      curScan=s.scan;
      try{
      renderTargets(s.scan);
      const cs=s.scan.calSummary;
      // pairing decisions survive a rescan (1.7.1 review)
      const wasCal=new Map([...document.querySelectorAll(".caldec")].map(cb=>[cb.dataset.t+"|"+cb.dataset.k,cb.checked]));
      if(cs && cs.total){
        const exp=x=>x.exposureSeconds==null?"":(x.exposureSeconds>=1?` ${x.exposureSeconds}s`:` ${Math.round(x.exposureSeconds*1000)}ms`);
        const setLabel=x=>`${x.count} × ${esc(x.type)}${exp(x)}${x.filter?" · "+esc(x.filter):""}${x.type==="Flat"&&x.rotation!=null?" · "+x.rotation+"°":""} · ${esc(x.night)}`;
        let h=`<b>${cs.total.toLocaleString()}</b> calibration frames on camera · <b>${cs.inLibrary.toLocaleString()}</b> already in this ${esc(SIDES.here)}'s Library${cs.inOtherLibrary?` · <b>${cs.inOtherLibrary.toLocaleString()}</b> in the ${esc(cs.otherMachine||SIDES.there)}'s (kept here too, for matching)`:""}`;
        const nNew=cs.newSets.reduce((a,x)=>a+x.count,0);
        if(nNew){
          h+=` · <b>${nNew.toLocaleString()} new</b> — backed up to the Library on next import:`;
          h+=cs.newSets.map(x=>`<div class="calset"><span class="dot2"></span>${setLabel(x)}</div>`).join("");
        }
        const pr=cs.pairings||{};
        const tn=Object.keys(pr);
        if(tn.length){
          h+=`<div class="pairhead">Pairings for this import — untick anything that isn't for that target:</div>`;
          for(const t of tn){
            const disp=((s.scan.targets||[]).find(x=>x.name===t)||{}).display||t;
            h+=`<div class="pairtarget">${esc(disp)}</div>`;
            const rows=pr[t]||[];
            if(!rows.length){h+=`<div class="pairnote">no matching calibration — imports without cal links</div>`;continue;}
            h+=rows.map(x=>{
              const lib=x.inLibrary>=x.count?` <span class="libtag">from Library</span>`:"";
              if(x.questionable)
                return `<div class="pairrow qrow"><span class="qdot"></span>${setLabel(x)}${lib}<span class="qnote">asks during import</span></div>`;
              return `<label class="pairrow"><input type="checkbox" class="caldec" `+
                     `data-t="${encodeURIComponent(t)}" data-k="${encodeURIComponent(x.setKey)}" checked>`+
                     `<span>${setLabel(x)}${lib}</span></label>`;
            }).join("");
            if(!rows.some(x=>x.type==="Flat"))
              h+=`<div class="pairnote">no matching flats — imports without flats</div>`;
          }
          h+=`<div style="margin-top:6px">Ticked pairings link without asking · untick = don't link (frames still back up) · amber ones ask during the import.</div>`;
        } else if(nNew){
          h+=`<div style="margin-top:5px">Flats always ask before linking to a target's Day folder.</div>`;
        }
        $("#calNote").innerHTML=h;
        $("#calNote").className="result calcard";
        $("#calNote").querySelectorAll(".caldec").forEach(cb=>{ const k=cb.dataset.t+"|"+cb.dataset.k; if(wasCal.has(k)) cb.checked=wasCal.get(k); });
      } else {
        $("#calNote").textContent="";
      }
      renderDestPlan();
      if(s.scan.disks && s.scan.disks.length){
        const parts=s.scan.disks.map(d=>d.label+" "+fmtGB(d.used)+" / "+fmtGB(d.total)+" · "+fmtGB(d.free)+" free");
        $("#storageText").textContent=parts.join("  ·  ");
        const d=s.scan.disks[0], pct=Math.round(100*d.used/d.total);
        $("#storageBar").style.width=pct+"%";
        $("#storPill").style.display="";
      } else if(s.scan.disk){
        const d=s.scan.disk, pct=Math.round(100*d.used/d.total);
        $("#storageText").textContent=fmtGB(d.used)+" / "+fmtGB(d.total)+" · "+fmtGB(d.free)+" free";
        $("#storageBar").style.width=pct+"%";
        $("#storPill").style.display="";
      }
      $("#scannedAt").textContent = s.scannedAt ? "scanned "+s.scannedAt : "";
      }catch(e){
        // a slip in drawing one scan is a readable note, not a dead page (1.7.1 review)
        $("#targetList").innerHTML=`<div class="clear"><b>The scan couldn't be shown</b><span>The scan couldn't be shown: ${esc(String(e&&e.message||e))} — press Rescan.</span></div>`;
        $("#btnImport").disabled=true;
      }
    }
    if(!s.scan && !busy && s.cameraPresent && !(s.lastResult||"").startsWith("scanning failed")){ /* fresh state after import → rescan */ api("/api/scan",{}); }
    if(!s.cameraPresent && !busy && !s.question){
      if(!$("#targetList").dataset.nocam){
        $("#targetList").dataset.nocam="1";
        $("#targetList").innerHTML=`<div class="clear"><b>Plug in your Seestar or ASIAir</b><span>It is scanned automatically — nothing is copied or changed until you press Import.</span></div>`;
        $("#notesBox").innerHTML=""; $("#invBox").innerHTML=""; $("#destBox").innerHTML="";
        $("#btnImport").disabled=true; lastScanStamp=""; setEyebrow("Targets");
      }
    } else { $("#targetList").dataset.nocam=""; }
    updateImportBtn();
    renderQuestion(s.question);
    renderDone(s.lastDone);
    renderStarfront(s.starfront,busy);
    sfTick(s.starfront, s);
    // progress lines REPLACE the last entry, so compare content, not length
    const logSig=s.log.length+"|"+(s.log[s.log.length-1]||"");
    if(logSig!==lastLogSig){ lastLogSig=logSig; renderLog(s.log); }
    renderLiveBar(s.log);
    renderLogState(s.log); LOGLINES=s.log;
    $("#lastResult").textContent=s.lastResult||"";
  }catch(e){
    // only the poll itself failing lands here
    $("#camText").textContent="panel disconnected — is the app running?";
    $("#camDot").className="dot";
  }finally{
    tickBusy=false;
  }
}

$("#btnScan").onclick=()=>{lastScanStamp="";startOp("/api/scan",{})};
$("#btnReport").onclick=()=>startOp("/api/report",{});
$("#btnReport2").onclick=()=>$("#btnReport").click();
$("#btnEject").onclick=()=>startOp("/api/eject",{});
$("#btnSfScan").onclick=()=>startOp("/api/starfront/scan",{});
// Starfront (phase 1): the line reads the last scan's summary and the two flags (starfront-pause,
// starfront-vpn-hold in the state folder); hidden while nothing names Starfront on this computer
const SF_MON=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"], SF_DOW=["Sun","Mon","Tue","Wed","Thu","Fri","Sat"];
function sfWhen(iso){ if(!iso) return "?"; const s=String(iso); const t=Date.parse(s.slice(0,10)+"T12:00:00Z"); const d=isNaN(t)?null:new Date(t); const day=d?SF_DOW[d.getUTCDay()]+" "+d.getUTCDate()+" "+SF_MON[d.getUTCMonth()]:s.slice(0,10); return day+(s.length>=16&&s[10]==="T"?" "+s.slice(11,16):""); }
function sfAge(h){ h=+h||0; if(h<1) return Math.max(1,Math.round(h*60))+" min"; if(h<36) return Math.round(h)+" h"; const d=Math.round(h/24); return d+" day"+(d===1?"":"s"); }
// the Starfront page (1.11.0; 1.11.1 after three reviews): pure functions, no DOM; test_app runs them in node
// <sfpage>
const SFP_DOW=["Sun","Mon","Tue","Wed","Thu","Fri","Sat"], SFP_MON=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
function sfpEsc(v){ return String(v==null?"":v).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }
function sfpN(n){ return (n==null||isNaN(+n))?"?":Math.round(+n).toLocaleString("en-GB"); }
function sfpS(n){ return (+n===1)?"":"s"; }
function sfpGb(g){ if(g==null||isNaN(+g)) return "?"; g=+g; return g>=1?g.toFixed(1)+" GB":Math.round(g*1000)+" MB"; }
function sfpGB(b){ return (b==null||isNaN(+b))?"?":sfpGb(+b/1e9); }
function sfpRate(bps){ if(!bps) return "?"; bps=+bps; return bps>=1e6?(bps/1e6).toFixed(1)+" MB/s":Math.round(bps/1e3)+" KB/s"; }
function sfpDur(sec){ if(sec==null||isNaN(+sec)) return "?"; sec=Math.round(+sec); if(sec<60) return sec+" s"; const m=Math.round(sec/60); if(m<60) return m+" min"; const h=Math.floor(m/60); return h+" h "+(m%60)+" min"; }
function sfpWhen(iso){ if(!iso) return "?"; const d=new Date(iso); if(isNaN(d)) return sfpEsc(String(iso).slice(0,16)); return SFP_DOW[d.getDay()]+" "+d.getDate()+" "+SFP_MON[d.getMonth()]+" "+String(d.getHours()).padStart(2,"0")+":"+String(d.getMinutes()).padStart(2,"0"); }
function sfpDay(ymd){ const t=Date.parse(String(ymd||"").slice(0,10)+"T12:00:00Z"); if(isNaN(t)) return sfpEsc(ymd||"?"); const d=new Date(t); return SFP_DOW[d.getUTCDay()]+" "+d.getUTCDate()+" "+SFP_MON[d.getUTCMonth()]; }
function sfpPct(a,b){ a=+a||0; b=+b||0; return b>0?Math.max(0,Math.min(100,100*a/b)):0; }
function sfpMeter(pct,cls,label,text){ const busy=/\bbusy\b/.test(cls||""); return `<div class="sfmeter ${cls||""}" role="progressbar" aria-label="${sfpEsc(label||"progress")}" aria-valuemin="0" aria-valuemax="100"${busy?"":` aria-valuenow="${Math.round(pct)}"`}${text?` aria-valuetext="${sfpEsc(text)}"`:""}><i style="width:${pct.toFixed(1)}%"></i></div>`; }
// what the live box says for a running pull: {key, pct, busy, pctText, stage, nums}
function sfLiveParts(live){
  live=live||{};
  const series=live.of?` · project ${sfpN(live.index)} of ${sfpN(live.of)}`:"";
  const key=[live.running?1:0,live.project,live.stage,live.index,live.of].join("|");
  let pct=0,busy=false,stage="Working",nums="";
  if(live.kind==="archive"){
    // file and check (1.11.4): the ship, the read-back, the ship again
    if(live.stage==="reading-back"&&live.files>0){ pct=sfpPct(live.filesDone,live.files); stage="Step 2 of 3 · reading the archive copies back"; nums=`${sfpN(live.filesDone)} of ${sfpN(live.files)} copies read back`; }
    else if(live.stage==="reading-back"){ busy=true; stage="Step 2 of 3 · reading the archive copies back"; nums="Finding which copies have not been checked yet."; }
    else if(live.stage==="marking"){ busy=true; pct=100; stage="Step 3 of 3 · marking what passed"; nums="Nearly done."; }
    else { busy=true; stage="Step 1 of 3 · filing what is home into the archive on E:"; nums="This part has no count: it ends by itself."; }
    return {key,pct,busy,pctText:busy?"":Math.round(pct)+"%",stage,nums,title:"Filing and checking on the archive",archive:true};
  }
  if(live.stage==="listing"){ busy=true; stage="Listing the telescope's files"; nums=`${sfpN(live.listed||0)} file${sfpS(live.listed||0)} found so far`; }
  else if(live.stage==="shipping"){ busy=true; pct=100; stage="Copied. Filing into the archive on E:"; nums="This part has no count: it ends by itself."; }
  else if(live.stage==="copying"||live.stage==="checking"){
    pct=live.bytes?sfpPct(live.bytesDone,live.bytes):sfpPct(live.filesDone,live.files);
    stage=live.stage==="copying"?"Copying":"Reading the files again from the telescope";
    const left=(live.etaSeconds==null)?"time left not known yet":(+live.etaSeconds<=5?"nearly done":`about ${sfpDur(live.etaSeconds)} left`);
    const d=live.drops||0;
    nums=`${sfpN(live.filesDone)} of ${sfpN(live.files)} files · ${sfpGB(live.bytesDone)} of ${sfpGB(live.bytes)} · ${sfpRate(live.rateNow)} now, ${sfpRate(live.rateAvg)} average · ${left} · ${sfpN(d)} connection drop${sfpS(d)}`;
  }
  else { busy=true; stage="Starting"; nums="Checking the roof, the tunnel and the telescope."; }
  return {key,pct,busy,pctText:busy?"":Math.round(pct)+"%",stage,nums,title:`Pulling now · ${live.project||"?"}${series}`};
}
function sfLiveHtml(live, canPull, pullWhy, opts){
  live=live||{}; opts=opts||{};
  if(!live.running){
    const last=live.last||null;
    const lastLine=last?`<div class="sfrow sfmuted">${last.kind==="archive"?"The last file and check":"The last pull "+sfpEsc(last.project?("("+last.project+") "):"")} ended ${sfpWhen(live.at)}: <span class="${last.ok?"sfgood":"sfwarnc"}">${sfpEsc(last.words||(last.ok?"done":"stopped"))}</span></div>`:(live.ended?`<div class="sfrow sfwarnc">${sfpEsc(live.ended)}</div>`:"");
    let right="", more="";
    const roofStop=!!(last&&!last.ok&&last.refusedFor==="roof"), busyStop=!!(last&&!last.ok&&last.refusedFor==="busy");
    if(!canPull) right=`<span class="sfmuted">${sfpEsc(pullWhy||"")}</span>`;
    else{
      const want=opts.todo>0||opts.uncounted;
      // always there (Brett, 29 Nov 2026: "if I want to pull then and there I can"); the main button when there is something to bring
      right=(opts.hasScan&&!want?`<span class="sfmuted">Everything the last scan saw is home.</span> `:"")
        +(opts.hasScan?`<button type="button"${want&&!roofStop&&!busyStop?' class="primary"':""} data-sf="pull-all" title="Pull every project of the last scan, the smallest first. The roof and the telescope are checked first. Nothing on the telescope is changed.">Pull everything</button>`:"");
      if(roofStop) more+=`<div class="sfbanner" role="status">The roof stood in the way of the last pull. <button type="button" class="primary" data-sf="pull-anyway-roof" title="Switches the roof wait off until midnight tonight on this PC and pulls everything now, without waiting for the telescope to be quiet either. Reading never changes anything on the telescope. If it is working, the pull will be slow.">Pull anyway</button></div>`;
      if(busyStop) more+=`<div class="sfbanner" role="status">The telescope saved a frame lately, so the last pull waited. <button type="button" class="primary" data-sf="pull-anyway" title="Pulls everything now, without waiting for the telescope to have been quiet for two hours. Reading never changes anything on the telescope. If it is still working, the pull will be slow.">Pull anyway</button></div>`;
      more+=`<div class="sfrow sfjobs"><button type="button" data-sf="archive" title="Three steps in one: files what is home into the archive on E:, reads every unchecked copy back from E:, and marks what passed. It is what the 09:30 / 21:30 copy and the 03:30 night check do, now. Nothing on the telescope is touched.">File on the archive and check it now</button><span class="sfmuted">Rows can only turn green after this. It also runs by itself at 09:30, 21:30 and 03:30.</span></div>`;
    }
    return `<div class="card sflive" data-key="idle"><div class="sfhead"><h2>Nothing is running</h2><span>${right}</span></div>${lastLine}${more}</div>`;
  }
  const p=sfLiveParts(live);
  return `<div class="card sflive on" data-key="${sfpEsc(p.key)}"><div class="sfhead"><h2>${sfpEsc(p.title)}</h2>`
    +(p.archive?`<span class="sfmuted">It ends by itself. What it has checked so far is kept.</span>`:(opts.stopping?`<span class="sfwarnc">Stopping after the files on their way…</span>`:`<button type="button" data-sf="stop" title="Stops after the files on their way. Everything that came home is kept, and pulling again carries on from there.">Stop the pull</button>`))+`</div>`
    +`<div class="sfrow"><span id="sfLiveStage">${sfpEsc(p.stage)}</span></div>`
    +`<div class="sfrow"><span id="sfLiveMeter" style="display:flex;flex:1">${sfpMeter(p.pct,"big"+(p.busy?" busy":""),p.archive?"Filing and checking on the archive":"The pull of "+(live.project||"the project"),p.busy?p.stage:p.pctText)}</span><span class="sfpct" id="sfLivePct">${p.pctText}</span></div>`
    +`<div class="sfnums" id="sfLiveNums">${sfpEsc(p.nums)}</div>`
    +(opts.roofOpen&&!p.archive?`<div class="sfrow sfmuted">The roof is open, so the telescope may be working: this pull may be slower than usual. Nothing on the telescope is changed.</div>`:"")
    +`<div class="sfrow sfmuted">Started ${sfpWhen(live.startedAt)} · <span id="sfLiveUpd">updated ${sfpWhen(live.at)}</span></div></div>`;
}
// a clock in a time zone (tz undefined: this computer's): {t "02:41:07", hm "02:41", d "Sun 29 Nov", off minutes east of UTC}
function sfpClock(ms, tz){
  const d=new Date(ms), o=tz?{timeZone:tz}:{};
  let parts={};
  try{ new Intl.DateTimeFormat("en-GB",{...o,hour12:false,weekday:"short",day:"numeric",month:"short",year:"numeric",hour:"2-digit",minute:"2-digit",second:"2-digit"}).formatToParts(d).forEach(p=>{ parts[p.type]=p.value; }); }
  catch(e){ return sfpClock(ms); }
  const hh=parts.hour==="24"?"00":parts.hour;
  const asUtc=Date.UTC(+parts.year, SFP_MON.indexOf(parts.month.slice(0,3)), +parts.day, +hh, +parts.minute, +parts.second);
  return {t:`${hh}:${parts.minute}:${parts.second}`, hm:`${hh}:${parts.minute}`, d:`${parts.weekday} ${parts.day} ${parts.month.slice(0,3)}`, hour:+hh, off:Math.round((asUtc-Math.floor(ms/1000)*1000)/60000)};
}
function sfpAgo(sec){ sec=Math.max(0,Math.round(sec)); if(sec<45) return "just now"; if(sec<90) return "1 min ago"; if(sec<3600) return Math.round(sec/60)+" min ago"; const h=Math.floor(sec/3600), m=Math.round((sec%3600)/60); return h+" h "+m+" min ago"; }
function sfpSpan(sec){ sec=Math.max(0,Math.round(sec)); const m=Math.floor(sec/60); if(m<1) return "under a minute"; if(m<60) return m+" min"; const h=Math.floor(m/60); if(h<48) return h+" h "+(m%60)+" min"; return Math.floor(h/24)+" days "+(h%24)+" h"; }
// the words under the roof and the clocks, worked out again every second by the page: {state, forText, chk, fresh, site, here, behind, next}
function sfSkyParts(sky, nowMs, checking){
  sky=sky||{}; const roof=sky.roof||{};
  const state=(roof.state==="open"||roof.state==="closed")?roof.state:"unknown";
  const site=sfpClock(nowMs, sky.tz), here=sfpClock(nowMs);
  const since=roof.since?Date.parse(roof.since):NaN, at=roof.at?Date.parse(roof.at):NaN;
  const forText=(state!=="unknown"&&!isNaN(since))?`for ${sfpSpan((nowMs-since)/1000)} · since ${sfpClock(since, sky.tz).hm} there (${sfpClock(since).hm} here)`:(state==="unknown"?(roof.why?String(roof.why):"No roof readings yet."):"");
  const age=isNaN(at)?null:(nowMs-at)/1000;
  const chk=checking?"checking now…":(age==null?"not checked yet":"checked "+sfpAgo(age));
  const diff=Math.round((here.off-site.off)/60*10)/10;
  const behind=diff===0?"the same time as here":`${Math.abs(diff)} h ${diff>0?"behind":"ahead of"} here`;
  let next="";
  if(sky.next&&sky.next.at){ const t=Date.parse(sky.next.at); next=`${sky.next.kind} at ${sfpClock(t, sky.tz).hm} there (${sfpClock(t).hm} here)`; }
  return {state, forText, chk, fresh:!checking&&age!=null&&age<600, checking:!!checking, site, here, behind, next, night:!!sky.night};
}
function sfSkyHtml(doc, nowMs, checking){
  const sky=doc&&doc.sky; if(!sky) return "";
  const p=sfSkyParts(sky, nowMs, checking);
  const t0=Date.parse(sky.from), t1=Date.parse(sky.to), W=Math.max(1,t1-t0);
  const pos=iso=>Math.max(0,Math.min(100,100*(Date.parse(iso)-t0)/W));
  const seg=(a,cls)=>a.map(x=>{ const l=pos(x.from), r=pos(x.to); return r>l?`<i class="${cls||sfpEsc(x.state)}" style="left:${l.toFixed(2)}%;width:${(r-l).toFixed(2)}%"></i>`:""; }).join("");
  let ticks="";
  for(let t=Math.ceil(t0/3600000)*3600000; t<t1-3600000*1.2; t+=3600000){ const c=sfpClock(t, sky.tz); if(c.hour%6===0&&(t-t0)/W<0.9) ticks+=`<span style="left:${(100*(t-t0)/W).toFixed(2)}%">${c.hm}</span>`; }
  ticks+=`<span class="now" style="left:100%">now</span>`;
  const openH=(sky.spans||[]).filter(x=>x.state==="open").reduce((n,x)=>n+(Date.parse(x.to)-Date.parse(x.from)),0)/3600000;
  const word=p.state==="open"?"OPEN":(p.state==="closed"?"CLOSED":"NOT READ");
  const stars=[[20,14,1.2],[44,26,.9],[70,10,1.1],[96,22,.8],[118,12,1.2],[140,30,.9],[150,12,.8],[12,34,.8],[128,44,.9]].map(s=>`<circle cx="${s[0]}" cy="${s[1]}" r="${s[2]}"/>`).join("");
  return `<div class="card sfsky ${p.night?"night":"day"} roof-${p.state}" id="sfSky">`
    +`<div class="sfskytop">`
    +`<svg class="sfroofart ${p.state}" id="sfRoofArt" viewBox="0 0 160 96" aria-hidden="true"><rect class="sky" width="160" height="96"/><g class="stars">${stars}</g><circle class="sun" cx="132" cy="22" r="10"/>`
    +`<rect class="ground" y="78" width="160" height="18"/><rect class="wall" x="34" y="48" width="64" height="30" rx="2"/>`
    +`<g class="scope"><g class="arm"><rect x="61" y="30" width="10" height="34" rx="5"/><circle class="lens" cx="66" cy="36.5" r="3.1"/></g>`
    +`<ellipse class="base" cx="66" cy="77" rx="12" ry="2.4"/><rect class="body" x="58" y="50" width="16" height="27" rx="5"/><circle class="led" cx="66" cy="70.5" r="1.3"/></g>`
    +`<rect class="rail" x="34" y="45" width="116" height="3"/><rect class="post" x="146" y="45" width="4" height="33"/>`
    +`<g class="lid"><path d="M29 46 L66 27 L103 46 Z"/></g></svg>`
    +`<div><div class="eyebrow">Building ${sfpEsc(sky.building||"?")} roof</div><div class="sfroofstate" id="sfRoofState">${word}</div>`
    +`<div class="sfrooffor" id="sfRoofFor">${sfpEsc(p.forText)}</div>`
    +`<div class="sfroofchk"><span class="sfpulse ${p.checking?"busy":(p.fresh?"fresh":"")}" id="sfRoofDot"></span><span id="sfRoofChk">${sfpEsc(p.chk)}</span>`
    +(doc.canPull?`<button type="button" class="sflink" data-sf="roof-check" title="Reads the roof file at Starfront now. Read only. The page also does this by itself every few minutes while it is open.">Check now</button>`:"")+`</div></div>`
    +`<div class="sfclock"><div class="eyebrow">${sfpEsc(sky.place||"The site")}</div><div class="sfclockt" id="sfClockSite">${p.site.t}</div><div class="sfclockd"><span id="sfClockSiteD">${p.site.d}</span> · ${p.night?"night":"day"}</div><div class="sfclocks" id="sfClockNext">${sfpEsc(p.next)}</div></div>`
    +`<div class="sfclock"><div class="eyebrow">Here</div><div class="sfclockt" id="sfClockHere">${p.here.t}</div><div class="sfclockd" id="sfClockHereD">${p.here.d}</div><div class="sfclocks" id="sfClockBehind">${sfpEsc((sky.place||"The site").split(",").pop().trim())} is ${sfpEsc(p.behind)}</div></div>`
    +`</div>`
    +`<div class="sftl" role="img" aria-label="The roof over the last 24 hours: open for ${openH.toFixed(1)} hours.">`
    +`<div class="sftlbar">${seg(sky.spans||[])}</div><div class="sftlnight">${seg(sky.nights||[],"n")}</div><div class="sftlticks">${ticks}</div></div>`
    +`<div class="sftlkey"><span><b style="background:var(--accent)"></b>open</span><span><b style="background:#6b7686"></b>closed</span><span><b style="background:repeating-linear-gradient(135deg,color-mix(in srgb,var(--muted) 40%,transparent) 0 3px,transparent 3px 6px)"></b>not checked</span><span><b style="background:#17203c"></b>night there</span><span>The last 24 hours, in ${sfpEsc((sky.place||"site").split(",")[0])} time · open for ${openH.toFixed(1)} h</span>`
    +`<span style="margin-left:auto">${sky.waitForRoof?"Pulls wait for a closed roof (your setting).":"Pulls run whatever the roof says."}</span></div>`
    +`</div>`;
}
// the live terminal's words (1.13.0): pure, from /api/starfront/console
function sfConDur(ms){ const s=Math.max(0,Math.round(ms/1000)); if(s<60) return s+" s"; const m=Math.floor(s/60); if(m<60) return m+" min "+(s%60)+" s"; return Math.floor(m/60)+" h "+(m%60)+" min"; }
function sfConClock(ms){ const d=new Date(ms); return String(d.getHours()).padStart(2,"0")+":"+String(d.getMinutes()).padStart(2,"0"); }
function sfConCls(line){
  const t=String(line||"").trimStart(), c=t.charAt(0);
  if(c==="✓") return "ok"; if(c==="⚠") return "wa"; if(c==="✗") return "er"; if(c==="▸") return "hd";
  return /^\[\d+\/\d+\]/.test(t)?"st":"";
}
function sfConParts(c, now){
  c=c||{}; const j=c.job;
  if(!j) return {dot:"", what:"Nothing has run here yet", when:"Press Scan now, Pull everything or File on the archive: what it does shows here, line by line, as it happens.", bar:null, lines:[], key:""};
  const run=!!c.running, started=j.startedAt||0;
  let when;
  if(run) when="running "+sfConDur(now-started)+" · started "+sfConClock(started);
  else when=(j.ended||"ended")+(j.endedAt?" · "+sfConClock(j.endedAt)+(started?" · took "+sfConDur(j.endedAt-started):""):"");
  const p=run?c.progress:null;
  return {dot:run?"busy":(j.ok?"fresh":"bad"), what:(run?"":"Last: ")+j.what, when,
          bar:p?{pct:Math.max(0,Math.min(100,p.pct||0)), label:p.label||"", nums:p.total?(p.done+" of "+p.total):""}:null,
          lines:c.lines||[], key:j.id+"|"+(c.count||0)+"|"+run};
}
// newest line first (Brett, 4 Dec 2026: "can I have this logging the other way... so newest at the top")
function sfConLinesHtml(lines){
  return (lines||[]).slice().reverse().map(l=>{ const k=sfConCls(l); return `<div class="cl${k?" "+k:""}">${sfpEsc(l)||"&nbsp;"}</div>`; }).join("");
}
function sfPageHtml(doc, opts){
  doc=doc||{}; opts=opts||{};
  if(doc.error) return `<div class="card"><p class="sfbad">${sfpEsc(doc.error)}</p></div>`;
  const scan=doc.scan||null, st=(scan&&scan.storage)||{}, roof=doc.roof||{}, tun=doc.tunnel||{}, ov=doc.override||null, sum=doc.summary||{};
  const running=!!(doc.live&&doc.live.running);
  const roofCls=roof.state==="closed"?"ok":(roof.state==="open"?"warn":"");
  const roofWords=roof.state?("Roof "+sfpEsc(roof.state)+(roof.closedHours!=null?" for "+roof.closedHours+" h":"")+(roof.at?" (read "+sfpWhen(roof.at)+")":"")):"Roof not read yet";
  const usedPct=st.totalGb?sfpPct(st.usedGb,st.totalGb):0, full=usedPct>=85;
  const ch=(scan&&scan.changes)||{};
  const bits=[], lostBits=[];
  if(ch.known){
    (ch.gone||[]).forEach(g=>{ bits.push(`${sfpEsc(g.project)} is no longer there`); if(g.home===false&&g.lost) lostBits.push(`${sfpN(g.lost)} frame${sfpS(g.lost)} of ${sfpEsc(g.project)}`); });
    (ch.thinner||[]).forEach(t=>{ bits.push(`${sfpN(t.goneFits)} sub${sfpS(t.goneFits)} gone from ${sfpEsc(t.project)}`); if(t.home===false&&t.lost) lostBits.push(`${sfpN(t.lost)} frame${sfpS(t.lost)} of ${sfpEsc(t.project)}`); });
    (ch.new||[]).forEach(n=>bits.push(`new: ${sfpEsc(n.project)}`));
  }
  const noScan=doc.canScan===false;             // 1.16.0: this computer cannot look at the telescope (the Mac)
  const scanPrimary=(!scan||!scan.fresh)&&!noScan;
  const waits=doc.waitForRoof!==false;          // (an engine before 1.11.5 always waited)
  let h=sfSkyHtml(doc, opts.now||Date.now(), opts.roofChecking)
    +`<div class="card"><div class="sfhead"><h2>${sfpEsc((doc.camera||"The Seestar").replace("ZWO ","").replace(" (Starfront)",""))} in Texas · building ${sfpEsc(doc.building||"?")}</h2>`
    +`<span><button type="button" data-sf="scan"${scanPrimary?' class="primary"':""}${running||opts.scanning||noScan?" disabled":""} title="${noScan?sfpEsc(doc.scanWhy||"Not available on this computer."):"Look at what is on the Seestar now, over the tunnel. Read only: nothing on the telescope is changed."}">${opts.scanning?"Scanning…":"Scan now"}</button></span></div>`;
  if(doc.deviceMismatchAt) h+=`<div class="sfbanner bad" role="alert">A different device answered at the telescope's address (${sfpWhen(doc.deviceMismatchAt)}). Nothing is called safe to delete until a scan finds your telescope again.</div>`;
  if(ov&&waits) h+=`<div class="sfbanner" role="status">Pulls are not waiting for the roof, until ${sfpWhen(ov.until)}. <button type="button" data-sf="roof-on">Turn the roof wait back on</button></div>`;
  h+=`<div class="sfrow"><span><span class="sfdot ${tun.lastOk?"ok":""}"></span>${tun.lastOk?"Connection to Starfront last up "+sfpWhen(tun.lastOk):(noScan?"Starfront is read from the PC, not from this computer":"Connection to Starfront not confirmed yet")}</span>`
    +(doc.sky?"":`<span><span class="sfdot ${roofCls}"></span>${roofWords}</span>`)
    +(ov||!waits?"":`<span class="sfroofsw"><span class="sfmuted">Pulls wait for a closed roof.</span> <button type="button" data-sf="roof-off" title="For today only: pulls go ahead whatever the roof file says, until midnight on this PC. A pull is still refused while the telescope has saved a frame in the last two hours.">Turn the roof wait off for today</button></span>`)
    +`</div>`
    +(st.totalGb?`<div class="sfrow"><span>Seestar storage</span>${sfpMeter(usedPct,full?"warn":"","Seestar storage used",st.usedGb+" of "+st.totalGb+" GB")}<span${full?' class="sfwarnc" style="font-weight:650"':""}>${st.freeGb} GB free of ${st.totalGb} GB${st.fullInNights!=null?" · full in about "+st.fullInNights+" night"+sfpS(st.fullInNights):""}</span></div>`:"")
    +`<div class="sfrow sfmuted">${scan&&scan.at?"Last look at the telescope: "+sfpWhen(scan.at):(noScan?"No look at the telescope is recorded on this computer. The PC does the looking.":"The telescope has not been looked at yet: press Scan now.")}${bits.length?" · since the one before: "+bits.join(" · "):(ch.known?" · nothing deleted, nothing new since the one before":"")}</div>`
    +(lostBits.length?`<div class="sfrow sfbad" style="font-weight:650">Deleted from the telescope before they came home: ${lostBits.join(", ")}.</div>`:"")
    +(scan&&scan.at&&!scan.fresh&&!doc.deviceMismatchAt?`<div class="sfrow sfwarnc">The telescope may have taken frames since that look. Scan again before deleting anything.</div>`:"")
    +(doc.sourceCheck==="later"?`<div class="sfrow sfmuted">The second read from the telescope is not done during pulls (your setting). “Read again from the telescope” on a project does it.</div>`:"")
    +`</div>`
    +`<div id="sfConSlot"></div>`;
  const rows=doc.projects||[];
  if(rows.some(r=>r.onSeestar)&&!doc.haveIndex){
    // nothing counted file by file yet (the first hours after the update): no tiles, no "0 not home"
    h+=`<div class="sfbanner" role="status" style="margin:0 0 12px">This page has not counted your files yet, so it cannot say what is home or what is safe to delete. It counts them, file by file, at the next pull or archive copy (09:30 and 21:30). Pull everything checks the telescope file by file and brings whatever is missing.</div>`;
  } else if(rows.some(r=>r.onSeestar)){
    h+=`<div class="sftiles">`
      +`<div class="sftile ${sum.safe?"safe":""}"><b>${sfpN(sum.safe||0)} safe to delete</b><span>${sum.safe?"frees "+sfpGb(sum.safeGb)+" on the Seestar":"nothing can go from the Seestar yet"}</span></div>`
      +`<div class="sftile ${sum.todo?"todo":""}"><b>${sfpN(sum.todo||0)} not home yet</b><span>${sum.todo?sfpGb(sum.todoGb)+" only on the Seestar: do not delete":"nothing is waiting to be pulled"}</span></div>`
      +`<div class="sftile ${sum.waiting?"wait":""}"><b>${sfpN(sum.waiting||0)} home, still being checked</b><span>${sum.waiting?"leave on the Seestar for now":"nothing is waiting on a check"}</span></div>`
      +`</div>`;
  }
  h+=`<div id="sfLiveBox">${sfLiveHtml(doc.live,doc.canPull,doc.pullWhy,{stopping:opts.stopping,todo:sum.todo||0,hasScan:!!scan,uncounted:!!scan&&!doc.haveIndex,roofOpen:!!(doc.sky&&doc.sky.roof&&doc.sky.roof.state==="open")})}</div>`;
  h+=`<div class="card"><div class="eyebrow">Projects</div><p style="margin:6px 0 10px;font-size:13px">Nothing on this page deletes anything. You clear the Seestar yourself, in its app.</p>`;
  if(!rows.length) h+=`<p class="sfmuted">No projects yet: press Scan now.</p>`;
  else{
    h+=`<div class="sfwide"><table class="sftable sfproj"><thead><tr><th scope="col">Project</th><th scope="col">On the Seestar</th><th scope="col">Home on this PC</th><th scope="col">On the archive (E:)</th><th scope="col">What to do</th></tr></thead><tbody>`;
    rows.forEach(r=>{
      const on=r.onSeestar, calm=r.verdict!=="check";
      let homeCell, archCell;
      if(on&&on.notHome!=null){
        const got=on.files-on.notHome, all=on.notHome===0&&on.files>0&&calm;
        homeCell=`<span class="${all?"sfgood":""}">${sfpN(got)} of ${sfpN(on.files)}${all?" ✓":""}</span><div class="sfmini">${sfpMeter(sfpPct(got,on.files),all?"good":"",(r.display||r.name)+": home",sfpN(got)+" of "+sfpN(on.files)+" files home")}</div>`;
      } else if(r.home>0) homeCell=`${sfpN(r.home)} file${sfpS(r.home)}`;
      else homeCell=`<span class="sfmuted">${doc.haveIndex?"none":"not counted yet"}</span>`;
      if(r.pulledAt&&r.home>0) homeCell+=`<div class="sub">last pull ${sfpWhen(r.pulledAt)}</div>`;
      if(r.home>0){
        const allv=r.verified>=r.home&&calm;
        archCell=`<span class="${allv?"sfgood":""}">${sfpN(r.verified)} of ${sfpN(r.home)} read back${allv?" ✓":""}</span><div class="sfmini">${sfpMeter(sfpPct(r.verified,r.home),allv?"good":"warn",(r.display||r.name)+": read back on the archive",sfpN(r.verified)+" of "+sfpN(r.home))}</div>`
          +(r.shipped<r.home?`<div class="sub">${sfpN(r.shipped)} on the archive so far</div>`:"")+(r.archiveAt?`<div class="sub">counted ${sfpWhen(r.archiveAt)}</div>`:"");
      } else archCell=`<span class="sfmuted">${doc.haveIndex?"none":"not counted yet"}</span>`;
      const acts=[];
      if(doc.canPull&&!running){
        if(r.action==="pull") acts.push(`<button type="button" data-sf="pull" data-p="${sfpEsc(encodeURIComponent(r.name))}">Pull</button>`);
        if(r.action==="scan") acts.push(`<button type="button" data-sf="scan">Scan now</button>`);
        if(on&&r.home>0&&r.verdict!=="more"&&r.verdict!=="not-pulled") acts.push(`<button type="button" class="sflink" data-sf="check" data-p="${sfpEsc(encodeURIComponent(r.name))}" title="Reads this project's files again from the telescope and compares them with the copies at home. It copies nothing and changes nothing on the telescope.">Read again from the telescope</button>`);
      }
      h+=`<tr class="v-${sfpEsc(r.verdict)}"><td><b>${sfpEsc(r.display||r.name)}</b><div class="sub">${sfpEsc(r.name)}${on&&on.hours!=null&&on.targetHours?" · "+(+on.hours).toFixed(1)+" of "+sfpEsc(on.targetHours)+" h":""}${on&&on.lastNight?" · last night "+sfpDay(on.lastNight):""}</div></td>`
        +`<td class="n" data-l="On the Seestar">${on?sfpN(on.files)+" file"+sfpS(on.files)+"<div class=\"sub\">"+sfpGb(on.gb)+"</div>":"<span class=\"sfmuted\">not there any more</span>"}</td>`
        +`<td class="n" data-l="Home on this PC">${homeCell}</td>`
        +`<td class="n" data-l="On the archive (E:)">${archCell}</td>`
        +`<td><span class="sfverdict ${sfpEsc(r.verdict)}">${sfpEsc(r.words)}</span>`
        +(r.note?`<div class="sub">${sfpEsc(r.note)}</div>`:"")
        +(r.lost?`<div class="sub sfbad" style="font-weight:650">${sfpN(r.lost)} frame${sfpS(r.lost)} ${r.lost===1?"was":"were"} deleted from the telescope before ${r.lost===1?"it":"they"} came home</div>`:"")
        +(acts.length?`<div class="sfacts">${acts.join("")}</div>`:"")+`</td></tr>`;
    });
    h+=`</tbody></table></div><p class="sfmuted" style="font-size:12.5px;margin:8px 0 0">“Safe to delete” means: every file the last look saw in the project is home, every copy has been read back on the archive by the PC's night check, and the telescope cannot have taken a frame since that look.${doc.haveIndex?"":" The file-by-file count starts after the next ship (09:30 and 21:30)."}</p>`;
  }
  h+=`</div>`;
  const pulls=doc.pulls||[];
  h+=`<div class="card"><div class="eyebrow">Recent pulls</div>`;
  if(!pulls.length) h+=`<p class="sfmuted">No pulls yet.</p>`;
  else{
    h+=`<div class="sfwide"><table class="sftable sfpulls"><thead><tr><th scope="col">When</th><th scope="col">Project</th><th scope="col">Copied</th><th scope="col" class="hide-narrow">Speed</th><th scope="col">How it ended</th></tr></thead><tbody>`;
    pulls.forEach(q=>{
      const ended=q.stopped?`<span class="sfwarnc">${q.byUser?"Stopped by you":"Stopped: "+sfpEsc(q.stoppedWhy||"")}</span>`:(q.problems?`<span class="sfbad">${sfpN(q.problems)} file${sfpS(q.problems)} with problems</span>`:(q.check==="unproven"?`<span class="sfwarnc">Second read proved ${q.checkProven?"only "+sfpN(q.checkProven):"nothing here (0"} of ${sfpN(q.checkFiles||0)}${q.checkProven?"":")"}</span>`:`<span class="sfgood">Clean</span>`));
      const sub=[q.check==="later"?"second read left for later":(q.check==="done"?"read again from the telescope":""),q.roofOverride?"the roof check was off":"",q.seconds?"took "+sfpDur(q.seconds):""].filter(Boolean).join(" · ");
      h+=`<tr><td class="n">${sfpWhen(q.at)}</td><td>${sfpEsc(q.project)}${q.rehashOnly?" <span class=\"sub\">(second read only)</span>":""}</td>`
        +`<td class="n">${q.files!=null?sfpN(q.files)+" file"+sfpS(q.files)+" · "+sfpGB(q.bytes):"n/a"}</td>`
        +`<td class="n hide-narrow">${q.rate?sfpRate(q.rate):"n/a"}${q.drops?" · "+sfpN(q.drops)+" connection drop"+sfpS(q.drops):""}</td>`
        +`<td>${ended}${sub?`<div class="sub">${sub}</div>`:""}</td></tr>`;
    });
    h+=`</tbody></table></div>`;
  }
  h+=`</div>`;
  h+=`<div class="card sfmuted" style="font-size:12.5px">${doc.device?"The importer knows your telescope by its storage size and its dark library ("+sfpEsc(doc.device).replace("darklibrary of","dark library of")+")"+(doc.deviceRememberedAt?", since "+sfpWhen(doc.deviceRememberedAt):"")+".":"The importer has not met the telescope yet: press Scan now."}${doc.darklibrary&&doc.darklibrary.files!=null?" Dark library files home: "+sfpN(doc.darklibrary.files)+".":""}</div>`;
  return h;
}
// </sfpage>

// <sfglue>
// the Starfront page's glue: fetch the document when the tab opens and when
// a pull starts or ends or a scan lands; between those, only the live box's
// bar and numbers are touched (never its buttons: a redraw under the mouse
// loses the click, found by review 28 Nov 2026)
let SFDOC=null, sfSig="", sfFetchedAt=0, sfBusy=false, sfStopping=false, sfScanPending=0, sfToastTimer=null;
// the live terminal (1.13.0): one box, made once and moved into the page's slot after each redraw,
// so its text and where it is scrolled to survive the page's own refreshes
let SFCON=null, sfConAt=0, sfConFast=0, sfConKey="", sfConEl=null, sfConWasRun=false;
function sfConBox(){
  if(sfConEl) return sfConEl;
  if(typeof document==="undefined"||typeof document.createElement!=="function") return null;
  const d=document.createElement("div");
  d.className="card sfcon"; d.id="sfCon";
  d.innerHTML=`<div class="sfconhead"><span class="sfpulse" id="sfConDot"></span><b id="sfConWhat"></b><span class="sfmuted" id="sfConWhen"></span></div>`
    +`<div class="sfconbar" id="sfConBar" hidden><div class="sfconlbl"><span id="sfConLbl"></span><span id="sfConPct"></span></div><div class="sfmeter"><i style="width:0%"></i></div></div>`
    +`<div class="sfcontext" id="sfConText" role="log" aria-label="What the Starfront job is doing" tabindex="0"></div>`;
  sfConEl=d; return d;
}
function sfConPlace(){
  const slot=$("#sfConSlot"); if(!slot||typeof slot.appendChild!=="function") return;
  const box=sfConBox(); if(!box) return;
  if(box.parentNode!==slot) slot.appendChild(box);
  sfConDraw(true);
}
function sfConDraw(force){
  if(!sfConEl) return;
  const p=sfConParts(SFCON, Date.now()), set=(id,v)=>{ const e=sfConEl.querySelector(id); if(e&&e.textContent!==v) e.textContent=v; };
  const dot=sfConEl.querySelector("#sfConDot"); if(dot) dot.className="sfpulse "+p.dot;
  set("#sfConWhat",p.what); set("#sfConWhen",p.when);
  const bar=sfConEl.querySelector("#sfConBar");
  if(bar){ bar.hidden=!p.bar; if(p.bar){ set("#sfConLbl",p.bar.label); set("#sfConPct",p.bar.nums?p.bar.nums+" · "+Math.round(p.bar.pct)+"%":Math.round(p.bar.pct)+"%"); const fill=bar.querySelector(".sfmeter i"); if(fill) fill.style.width=p.bar.pct.toFixed(1)+"%"; } }
  if(force||p.key!==sfConKey){
    const t=sfConEl.querySelector("#sfConText"); if(!t) return;
    // the newest line is at the top: stay there while it was in view; someone reading further
    // down keeps their place as new lines come in above
    const atTop=t.scrollTop<=30, h0=t.scrollHeight, s0=t.scrollTop;
    t.innerHTML=sfConLinesHtml(p.lines);
    if(atTop||p.key.split("|")[0]!==sfConKey.split("|")[0]) t.scrollTop=0;
    else t.scrollTop=s0+(t.scrollHeight-h0);
    sfConKey=p.key;
  }
}
async function sfConTick(){
  if(!sfTabOpen()) return;
  const now=Date.now(), fast=(SFCON&&SFCON.running)||now<sfConFast;
  if(sfConEl) sfConDraw(false);                     // the running clock, every second
  if(now-sfConAt<(fast?1000:8000)) return;
  sfConAt=now;
  try{ SFCON=await api("/api/starfront/console"); }catch(e){ return; }
  const run=!!(SFCON&&SFCON.running);
  if(sfConWasRun&&!run) loadStarfront(true);         // a job ended: the page's numbers change
  else if(run!==sfConWasRun) loadStarfront(true);    // one started (the Scan now button says so)
  sfConWasRun=run;
  if(sfConEl) sfConDraw(false);
}
let sfRoofAsked=0, sfRoofChecking=0, sfRoofSeen=null, sfRoofWas=null;
const SF_ROOF_EVERY=300000;            // while the page is open the roof is read again when its reading is this old
// every second: the two clocks, how long the roof has been as it is, how long ago it was read; and the page's own roof check
function sfClockTick(){
  if(!SFDOC||!SFDOC.sky||!sfTabOpen()) return;
  const now=Date.now(), sky=SFDOC.sky;
  if(sfRoofChecking&&(now-sfRoofChecking>40000||(sky.roof&&sky.roof.at!==sfRoofSeen))) sfRoofChecking=0;
  const p=sfSkyParts(sky, now, !!sfRoofChecking), set=(id,v)=>{ const e=$(id); if(e&&e.textContent!==v) e.textContent=v; };
  set("#sfClockSite",p.site.t); set("#sfClockSiteD",p.site.d); set("#sfClockHere",p.here.t); set("#sfClockHereD",p.here.d);
  set("#sfRoofFor",p.forText); set("#sfRoofChk",p.chk);
  const dot=$("#sfRoofDot"); if(dot) dot.className="sfpulse "+(p.checking?"busy":(p.fresh?"fresh":""));
  const at=sky.roof&&sky.roof.at?Date.parse(sky.roof.at):0;
  if(SFDOC.canPull&&!sfRoofChecking&&now-at>SF_ROOF_EVERY&&now-sfRoofAsked>SF_ROOF_EVERY) sfRoofCheck(true);
}
async function sfRoofCheck(quiet){
  sfRoofAsked=Date.now(); sfRoofChecking=Date.now(); sfRoofSeen=SFDOC&&SFDOC.sky&&SFDOC.sky.roof?SFDOC.sky.roof.at:null;
  let r=null;
  try{ r=await api("/api/starfront/roof",{}); }catch(e){ r={error:"The importer did not answer."}; }
  if(!(r&&r.started)){ sfRoofChecking=0; if(!quiet) sfToast((r&&(r.words||r.error))||"The roof was not read."); return; }
  [5000,12000,25000].forEach(ms=>setTimeout(()=>{ if(sfRoofChecking) loadStarfront(true); }, ms));
}
function sfToast(text){
  const t=$("#sfToast"); if(!t) return;
  t.textContent=text||"";
  if(sfToastTimer) clearTimeout(sfToastTimer);
  if(text) sfToastTimer=setTimeout(()=>{ t.textContent=""; }, 14000);
}
async function loadStarfront(force){
  if(!force && Date.now()-sfFetchedAt<1500) return;
  sfFetchedAt=Date.now();
  try{ SFDOC=await api("/api/starfront/page"); }catch(e){ SFDOC={error:"The importer did not answer. Is it running? Use Restart FITS Importer on the Desktop, then reload this page."}; }
  if(!(SFDOC&&SFDOC.live&&SFDOC.live.running)) sfStopping=false;
  const roofNow=SFDOC&&SFDOC.sky&&SFDOC.sky.roof?SFDOC.sky.roof.state:null;
  if(sfRoofChecking&&SFDOC&&SFDOC.sky&&SFDOC.sky.roof&&SFDOC.sky.roof.at!==sfRoofSeen) sfRoofChecking=0;
  $("#sfPage").innerHTML=sfPageHtml(SFDOC,{stopping:sfStopping,roofChecking:!!sfRoofChecking,
    scanning:!!(SFCON&&SFCON.running&&SFCON.job&&SFCON.job.kind==="scan")});
  sfConPlace();
  // the roof slides when its state has changed since the page last drew it
  const art=$("#sfRoofArt");
  if(art&&art.classList&&sfRoofWas&&roofNow&&sfRoofWas!==roofNow&&(roofNow==="open"||roofNow==="closed")&&typeof requestAnimationFrame==="function"){
    art.classList.remove(roofNow); art.classList.add(sfRoofWas);
    requestAnimationFrame(()=>requestAnimationFrame(()=>{ art.classList.remove(sfRoofWas==="open"?"open":"closed"); art.classList.add(roofNow); }));
  }
  if(roofNow) sfRoofWas=roofNow;
}
function sfTabOpen(){ return $("#tab-starfront") && $("#tab-starfront").style.display!=="none"; }
function sfTick(sf, s){
  const btn=$("#tabBtnStarfront"); if(btn) btn.hidden=!sf;
  if(!sf || !sfTabOpen()) return;
  const live=sf.live||{};
  if(sfScanPending && s && !(s.status!=="idle") && Date.now()-sfScanPending>2500){
    sfScanPending=0; sfToast(s.lastResult||"The scan has ended."); loadStarfront(true); return;
  }
  const sig=[live.running,live.project,live.stage,(live.last||{}).finishedAt,sf.scannedAt,sf.roofReadAt].join("|");
  if(sig!==sfSig || Date.now()-sfFetchedAt>30000){ sfSig=sig; loadStarfront(true); return; }
  const box=$("#sfLiveBox"); if(!box || !SFDOC || !live.running) return;
  const card=box.firstElementChild, p=sfLiveParts(live);
  if(!card || card.dataset.key!==p.key){ loadStarfront(true); return; }
  const bar=box.querySelector("#sfLiveMeter .sfmeter"), fill=bar&&bar.querySelector("i");
  if(fill && !p.busy){ fill.style.width=p.pct.toFixed(1)+"%"; bar.setAttribute("aria-valuenow",Math.round(p.pct)); bar.setAttribute("aria-valuetext",p.pctText); }
  if($("#sfLivePct")) $("#sfLivePct").textContent=p.pctText;
  if($("#sfLiveNums")) $("#sfLiveNums").textContent=p.nums;
  if($("#sfLiveUpd")) $("#sfLiveUpd").textContent="updated "+sfpWhen(live.at);
}
async function sfAct(b, act, project){
  if(act==="roof-check"){ sfRoofCheck(false); return; }
  if(sfBusy) return;
  sfBusy=true; b.disabled=true;
  sfConFast=Date.now()+20000; sfConAt=0;           // the terminal follows at once
  let r=null;
  try{
    if(act==="scan"){ r=await startOp("/api/starfront/scan",{}); if(r&&r.started) sfScanPending=Date.now(); sfToast(r&&r.started?"Looking at the telescope now: watch it below, line by line.":(r&&r.error)||"The scan did not start."); return; }
    if(act==="pull-all") r=await api("/api/starfront/pull",{project:"all"});
    else if(act==="pull-anyway-roof") r=await api("/api/starfront/pull",{project:"all",ignoreRoof:true,evenIfBusy:true});
    else if(act==="pull-anyway") r=await api("/api/starfront/pull",{project:"all",evenIfBusy:true});
    else if(act==="archive") r=await api("/api/starfront/file-and-check",{});
    else if(act==="pull") r=await api("/api/starfront/pull",{project});
    else if(act==="check") r=await api("/api/starfront/pull",{project,rehashOnly:true});
    else if(act==="stop"){ r=await api("/api/starfront/stop",{}); if(r&&r.ok) sfStopping=true; }
    else if(act==="roof-off") r=await api("/api/starfront/ignore-roof",{on:true});
    else if(act==="roof-on") r=await api("/api/starfront/ignore-roof",{on:false});
    sfToast((r&&(r.words||r.error))||"");
  }catch(e){
    sfToast("The importer did not answer. Is it running? Use Restart FITS Importer on the Desktop, then reload this page.");
  }finally{
    sfBusy=false;
    setTimeout(()=>loadStarfront(true), act==="scan"?0:1200);
  }
}
// </sfglue>
document.addEventListener("click",ev=>{
  const b=ev.target.closest && ev.target.closest("#tab-starfront button[data-sf]"); if(!b || b.disabled) return;
  sfAct(b, b.dataset.sf, b.dataset.p?decodeURIComponent(b.dataset.p):undefined);
});
if($("#btnSfOpenPage")) $("#btnSfOpenPage").onclick=()=>{ const t=$("#tabBtnStarfront"); if(t){ t.hidden=false; t.click(); } };
function renderStarfront(sf,busy){
  const card=$("#sfCard"); if(!card) return;
  if(!sf){ card.hidden=true; return; }
  card.hidden=false;
  $("#sfScanned").textContent=sf.scannedAt?"last scan "+sfWhen(sf.scannedAt)+(sf.scanAge!=null?", "+sfAge(sf.scanAge)+" ago":""):"no scan yet";
  const parts=["tunnel "+(sf.tunnelUp?"up":"down")+(sf.tunnelLastOk?" (last OK "+sfWhen(sf.tunnelLastOk)+")":""),
               "roof "+(sf.roof||"unknown")+(sf.roofReadAt?" (read "+sfWhen(sf.roofReadAt)+")":"")];
  if(sf.paused) parts.push("scans paused (starfront-pause)");
  if(sf.hold) parts.push("VPN on hold (starfront-vpn-hold)");
  const line=$("#sfLine"); line.textContent=parts.join(" · ");
  line.className="result"+((!sf.tunnelUp||sf.paused||sf.hold)?" sfwarn":"");
  const b=$("#btnSfScan"); b.disabled=busy||!sf.canScan;
  $("#sfNote").textContent=sf.canScan?"read only":(sf.scanWhy||"");
}
$("#btnImport").onclick=()=>{
  const names=[...document.querySelectorAll(".sel:checked")].map(x=>decodeURIComponent(x.dataset.name));
  if(!names.length) return;
  const dec={};
  document.querySelectorAll(".caldec").forEach(cb=>{
    const t=decodeURIComponent(cb.dataset.t);
    (dec[t]=dec[t]||{})[decodeURIComponent(cb.dataset.k)]=cb.checked;
  });
  startOp("/api/import",{names,calDecisions:dec});
};

tick(); setInterval(tick, 1000); setInterval(sfClockTick, 1000); setInterval(sfConTick, 1000);
</script></body></html>
"""


# ═══════════════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════════════

class PanelServer(ThreadingHTTPServer):
    """On Windows, SO_REUSEADDR lets a SECOND process bind the same port —
    so it is off there, and SO_EXCLUSIVEADDRUSE is on: one panel per port.
    SO_REUSEPORT would do the same on the Mac, so it is off, said here (1.5.4:
    server_bind below is socketserver's, which sets it when this is true)."""
    allow_reuse_address = not eng.IS_WINDOWS
    allow_reuse_port = False
    daemon_threads = True

    def server_bind(self):
        if eng.IS_WINDOWS:
            import socket as _s
            opt = getattr(_s, "SO_EXCLUSIVEADDRUSE", None)
            if opt is not None:
                self.socket.setsockopt(_s.SOL_SOCKET, opt, 1)
        # socketserver's bind (the same reuse rules), not http.server's: that
        # one also asks socket.getfqdn() for a host name nothing here uses, a
        # reverse DNS lookup that held the packaged app's panel start for
        # 35 s on the Mac (U12, 1.5.4)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_server(port):
    """The panel bound to 127.0.0.1:port, with PORT set to the port bound
    (port 0: a free one); None if the port is in use. The app runs
    serve_forever() on it in its own thread (U10)."""
    global PORT
    if eng.TEST_ROOT and port == 8765:
        # 8765 is the real panel's port: a test panel never binds it (1.5.2)
        eng._test_refuse("the panel never uses port 8765 under a test "
                         "(pass --port or set ASTRO_PANEL_PORT)")
    try:
        server = PanelServer(("127.0.0.1", port), Handler)
    except OSError as e:
        # one panel per port: a second one (a watcher racing the installer,
        # a double-clicked restart) steps aside instead of splitting the
        # tokens and question cards between two processes (1.5.0 review W2)
        print(f"FITS Importer panel not started: port {port} is in use "
              f"(a panel is probably running already): {e}")
        return None
    PORT = server.server_address[1]        # the port bound: port 0 means any free one
    STATUS.start()
    DASH.start()
    return server


def serve(port=None, open_browser=False):
    """Run the panel until Ctrl-C or /api/quit (blocking)."""
    server = make_server(eng.panel_port() if port is None else port)
    if server is None:
        return
    url = f"http://127.0.0.1:{PORT}"
    print(f"FITS Importer panel → {url}   (Ctrl-C to quit)")
    APP.logline(f"▸ Panel started at {url}")
    if open_browser:
        if eng.TEST_ROOT:                                   # test mode: recorded, never opened
            eng._test_record("browser", url=url)
        else:
            threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def quit_running_panel(port, wait_s=15):
    """--quit-panel (1.12.0): ask THIS importer's panel on this computer to
    stop the polite way, through its own /api/quit, as the page would. The
    Desktop Restart button asks this first, so a restart never cuts an import
    in half. Returns 0 when it stopped or none was running, 3 when it is busy
    (mid-job, or a question on screen: it is left alone), 1 when something
    answers on the port that is not this importer's panel or will not stop."""
    import urllib.request, urllib.error
    if eng.TEST_ROOT and int(port) == 8765:
        print("TEST MODE: port 8765 is never used under a test.")
        return 1
    base = f"http://127.0.0.1:{port}"
    try:
        with urllib.request.urlopen(base + "/api/ping", timeout=4) as r:
            ping = json.loads(r.read().decode("utf-8", "replace"))
    except (OSError, ValueError):
        print("No panel is running.")
        return 0
    if ping.get("app") != "astro-import" or ping.get("instance") != INSTANCE:
        print("Something else answers on the panel's port; it was left alone.")
        return 1
    try:
        with urllib.request.urlopen(base + "/", timeout=6) as r:
            page = r.read().decode("utf-8", "replace")
        m = re.search(r'const TOKEN="([^"]+)"', page)
        req = urllib.request.Request(base + "/api/quit", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "X-Astro-Token": m.group(1) if m else ""})
        with urllib.request.urlopen(req, timeout=6) as r:
            ok = bool(json.loads(r.read().decode("utf-8", "replace")).get("ok"))
    except urllib.error.HTTPError as e:
        if e.code == 409:
            print("The importer is in the middle of a job (or is asking a question). It was left running: "
                  "nothing was interrupted. Try again when it has finished.")
            return 3
        print(f"The panel would not stop (HTTP {e.code}).")
        return 1
    except (OSError, ValueError) as e:
        print(f"The panel did not answer ({e}).")
        return 1
    if not ok:
        return 1
    t0 = time.time()
    while time.time() - t0 < wait_s:
        try:
            urllib.request.urlopen(base + "/api/ping", timeout=2).close()
        except (OSError, ValueError):
            print("The panel has stopped.")
            return 0
        time.sleep(0.3)
    print("The panel said yes but is still there.")
    return 1


def main():
    p = argparse.ArgumentParser(description="BrettjoAstro FITS Importer control panel")
    p.add_argument("--port", type=int, default=eng.panel_port())
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--quit-panel", action="store_true",
                   help="ask the running panel to stop (only when it is idle), then exit: 0 stopped or none "
                        "running, 3 busy and left alone, 1 it would not stop")
    args = p.parse_args()
    if args.quit_panel:
        sys.exit(quit_running_panel(args.port))
    serve(args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    eng._platform_bootstrap(os.path.abspath(__file__))   # Windows: UTF-8, pythonw logs
    main()
