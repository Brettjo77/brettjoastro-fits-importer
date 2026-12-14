# Mac and Windows: one importer, kept in step

From 1.5.0 the FITS Importer runs on **macOS** and **Windows 11**. Both are
built from **one codebase**, carry **one version number**, and must have
**the same capabilities**. This page is the contract that keeps them that
way. Every release updates it.

## The rules

1. **One engine, one panel, one version.** `astro-import.py` and
   `astro-app.py` are the same files on both platforms. `VERSION` in the
   engine is the only version number; the panel, `--version`, the self-test
   and the changelog all read or quote it.
2. **Platform differences live in one place.** They are confined to the
   *platform layer* at the top of the engine, plus each platform's installer,
   watcher and restart button. The layer covers finding camera drives,
   checking whether a process is running, notifications, ejecting,
   opening files, the Terminal-fallback dialogs and the default folders.
   Everything else (the SAFE rule, the ledger, discard, ship, the panel) is
   the same code.
3. **A feature isn't done until it works on both.** Any change that touches
   the platform layer, the installers or anything in the table below updates
   this page in the same commit. A capability that one platform genuinely
   can't have is listed under "Differences by design", with the reason.
4. **Both test runs pass before a release.**
   - `test_v2.py` and `test_app.py` run on the build machine. Chain W1
     simulates the Windows drive-letter layer, so it runs everywhere.
   - On the Windows PC: `selftest.py`, then the same two suites
     (`py -3 -X utf8 test_v2.py`, `py -3 -X utf8 test_app.py`). The engine
     total is a little lower there: a few Mac-only checks print SKIP, and two
     Windows-only ones run instead.
   - The release zip is one package with both installers, built from one commit.
   - Every test runs in test mode (`test_env_helper.make_env`), so it can't
     touch the real archive, state, cameras, installs or the panel on 8765.
     On Windows the proof that nothing ran is the `os-calls.jsonl` records;
     the Mac additionally has the `EXECUTED` stand-ins and `sandbox-exec`.
     Suites from before 1.5.2 have no test mode: never run them on a real
     Mac or PC.
5. **Each computer keeps its own ledger.** Ledgers are never shared, and no
   file is ever written by both machines (see "Per-machine data").

## Capabilities

| Capability | macOS | Windows 11 | Shared code |
|---|---|---|---|
| Import ASIAir (lights + calibration library) | ✓ | ✓ | engine |
| Import Seestar S30 / S30 Pro / S50 / S50 Pro | ✓ | ✓ | engine |
| Byte-for-byte verified copies, ledger, receipts | ✓ | ✓ | engine |
| SAFE clear (checked again at deletion; from 1.19.3 every camera file is read again and its hash compared with the ledger row before it is deleted, and the emptied folder is removed only if it is empty) | ✓ | ✓ | engine |
| A verified copy never replaces a file already at its destination (1.19.3): the same bytes are taken as the copy, other bytes are left and the frame is not recorded; a re-saved stack goes beside the earlier one as `<name>__r2` | ✓ a hard link claims the name (look-then-rename only on a disk with no hard links, such as exFAT) | ✓ Windows' rename refuses a taken name | engine (`rename_new`) |
| Discard (typed DISCARD, recorded first) | ✓ | ✓ | engine |
| JPEG preview rules, one stack per session, Day per night | ✓ | ✓ | engine |
| Ship to the archive: each frame created under its final name only if that name is free, read back, never deleted, renamed or written over there; "started" and "shipped" rows in the machine's own log (1.7.0, D7) | ✓ over SMB | ✓ local E: | engine |
| Calibration frames ship with their lights, into the Day's `calibration\{biases,darks,flats}`; Collect Lights copies (`lights/lights`, prefixed names) are found by name, size and ledger hash (1.7.0) | ✓ | ✓ | engine |
| A panel import ships straight away when the share is up (1.7.0) | ✓ (a mounted share; never asks Finder to connect) | ✓ local E: | panel + engine |
| "Not reachable" says why (not mounted, no camera folders, `_verify` folder not writable) | ✓ | ✓ ("the folder isn't there") | engine |
| The archive PC's own jobs: `--sweep` (re-reads shipped frames unbuffered, sets aside copies a ship never finished), `--inventory` and `--hash` of the archive, `--pc-tick`, `--pc-nightly` (1.7.0) | — asks with `--request` (see below) | ✓ Scheduled Tasks "Astro archive sweep" (logon, 03:30) and "Astro sync requests" (every 5 min) | engine + installer |
| Inventory and hash cache of this computer's own frame folders (`--inventory --root`, `--hash --root`) | ✓ | ✓ | engine |
| Short name and label for the computer (`ASTRO_MACHINE_ID`, `ASTRO_MACHINE_LABEL`), checked before anything is written | ✓ | ✓ | engine |
| The share's rights for D7: tried with `--check-share-rights`, set with `pc\set-archive-rights.ps1` | ✓ tries them | ✓ sets them | engine + PC script |
| Control panel (localhost:8765, token, same UI) | ✓ | ✓ | panel |
| Report, dashboard, mirror | ✓ | ✓ | engine |
| Camera detection | `/Volumes/…` | drive letters, by what's on them (`Autorun\` / `MyWorks\`) | platform layer |
| Auto-open panel when a camera is plugged in | launchd + `astro-watch.sh` | Startup-folder `astro-watch.py` | platform |
| The panel is always on (1.7.4): started at login, camera or not, and brought back if it stops; a silent start never notifies or opens a tab; nothing while the app is in charge | `astro-watch.sh` at load, on `/Volumes` changes and every 5 min (`StartInterval`), `ensure_panel_silently` | `astro-watch.py` at logon, `keep_panel_up()` every 30 s, a failed start retried after 10 min | platform |
| Notifications | Notification Centre | Windows toast | platform layer |
| Eject from the panel / CLI | `diskutil` | Shell "Eject" | platform layer |
| Twice-daily ship | LaunchAgent, 09:00 / 21:00 | Scheduled Task, 09:30 / 21:30 | installers |
| Restart button on the Desktop | `.command` | `.cmd` | installers |
| Install / update | `install-scripts.sh` | `Install on Windows.cmd` / `install-windows.ps1` | installers |
| Install check (`--toast` tries a notification) | `selftest.py` | `selftest.py` | self-test |
| Move settings between computers | `--export-settings` / `--import-settings` | same | engine |
| Terminal fallback (`--pick`, naming) | AppleScript dialogs | numbered list / prompt in the console | platform layer |
| Status line ("Everything is safe" / "N frames only on the Mac" or "…on this PC", with a tooltip; from 1.10.2 frames in the ledger that are no longer on this computer and never verified on the archive are counted apart, `notFound`, and an import folder that is missing or empty never makes a frame "not found"; `--status [--json]`, `GET /api/status`, and the `statusSummary` field of `/api/state`). Worked out by `--status --json` in a short-lived child process, only when `ledger.json` changes (`STATUS_CMD` lets the app use its own command; a frozen app works it out in-process) | ✓ | ✓ | engine + panel |
| Space on this computer (dashboard section and `--space`): read-only; "safe to delete" only for frames whose archive copy the PC has re-hashed; never deletes | ✓ Finder | ✓ File Explorer | engine |
| Astro Desk, the Archive tab (1.6.0): read-only list of what is still to process, a target's nights, masters and pictures; opens folders and image files inside the archive only (never programs or shortcuts, token required); Start Siril here (`siril -d <folder>`, detached; with `ASTRO_PROCESSING_DIR` set, 1.12.0, the folder is `<processing folder>/<archive folder name>` and nothing is written in the archive) | ✓ when the share is mounted; Finder, `open` | ✓ local E:; File Explorer, `os.startfile` | engine + panel |
| The Observatory (1.7.0): the panel's Observatory tab and `--observatory [FILE]`, the Astro Archive Observatory page filled from `observatory.json`, which `--projects` writes beside `projects.json`; `astro-observatory.html` beside the engine; nothing loaded from the web (no web fonts, no outside scripts) | ✓ (its own ledger; the PC's published list preferred while under 48 h old) | ✓ complete up to the Mac's last ship: the Mac's sessions through its snapshot, the archive inventory and finals; `--pc-nightly` publishes both files into `_verify\pc` | engine + panel + installers |
| The project layer (1.7.0): `contract/` beside the engine, `--targets-draft`, `--projects` → `projects.json`, and the Archive tab's To-process and In-progress sections with Open in Explorer / Open in Finder (through the same archive-only open) | ✓ (In progress needs the share mounted: the masters come from the PC's inventory; Open in Finder) | ✓ local E:, rebuilt nightly by `--pc-nightly`; Open in Explorer | engine + panel + installers |
| The ledger snapshot (1.7.0): each ship writes `ledger-snapshot.json` in its own `_verify` folder, and only ever replaces its own (same machine id); `--projects` reads the other side's and flags one older than 36 h or from a newer importer; `--pc-nightly` writes `_verify/pc/nightly-status.json` | ✓ writes `_verify/mac`, reads `_verify/pc` | ✓ writes `_verify/pc`, reads `_verify/mac`; nightly status is the PC's only | engine |
| The panel's Dashboard shows this computer's imports and the other side's snapshot together, with a banner saying how old the snapshot is (1.7.1; with no ledger here, the other's alone); `/api/projects/rebuild` (the Refresh button); a restarted panel asks the page to reload (`BOOT` id) | ✓ | ✓ | panel |
| The other computer's record (1.7.1): each ship, import, discard, merge and filter fix leaves `ledger-snapshot.json` with every row (verified or not), the Library, the DISCARD register, names, never-import list and scopes; both scans read the other side's (`other_record`, camera path + size, Seestar rows per camera) and offer only what no computer verified; a name the other saved is used without the question; DISCARD refuses the other's verified files; `ASTRO_OTHER_RECORD=off` ignores it | ✓ reads `_verify/pc` | ✓ reads `_verify/mac` | engine + panel |
| Receipts published to the archive (1.7.1): each ship copies this computer's AstroLog receipts into `_verify\<side>\receipts\<scope>\`, exclusive create | ✓ | ✓ | engine |
| A fixed drive kept out of the camera search: `ASTRO_DRIVE_EXCLUDE` (1.7.1; from 1.12.0 a JSON list works too, and a drive holding any Seestar tree, the receipts or the processing folder is the importer's own) | — (the Mac uses /Volumes) | ✓ `"D:"`, `"P:,D:"` or `["P:", "D:"]` | engine |
| Move the import folders to another disk (1.12.0): `--move-workbench NEW [--apply]` copies every import folder (frames, library, receipts, mirror, scope table), proves each copy against the ledger's fingerprint (unledgered files against their original), re-links hard links, respells the ledger (`destBefore` kept), writes every folder into config.json and ends in a fresh process; `--move-workbench-hold [--apply]` reads each new copy again and moves the originals into a holding folder on their own disk with a manifest. Resumable; nothing deleted | ✓ (same command; no system-drive rule to write) | ✓ the case it was built for (C: to P:); holding defaults to `C:\_hold\<date>` | engine |
| The disk guards (1.12.0): an import or a Starfront pull is refused when a landing or processing folder is on the system drive (`ASTRO_OFF_SYSTEM_DRIVE` true), when the import folder's marker note or id is missing, when the disk has not the room (what would be copied plus 5 GB), or when config.json changed under a running panel; the panel shows the reason in a red line on every tab | ✓ marker, room and changed-config; no system-drive rule | ✓ all four | engine + panel |
| A config.json that is there and cannot be read (1.12.0) | a warning: the defaults are the Mac's real folders | imports, pulls and ships are refused: the defaults would be C: | engine |
| A note in the state folder saying what it is and not to delete it (1.12.0), made once | ✓ | ✓ | engine |
| The Starfront jobs' log and the page's live terminal (1.13.0): `console_job` / `--console-log WHAT` write each job's output between a header and a footer in `starfront-pull-panel.log` (state folder); GET `/api/starfront/console` and the box on the Starfront page show the newest job live | ✓ (the log and the flag; Starfront jobs themselves are the PC's) | ✓ | engine + panel |
| The sunrise pull (1.13.0, `STARFRONT_AUTO_PULL`, default true): after sunrise at the site, once the night's scan is done, the watch starts `--starfront-pull all` as its own process, once a night, up to three tries | — (the Starfront source is the PC's) | ✓ | engine |
| `--relink-calibration "TARGET" [--apply]` (1.12.1): re-matches an imported ASIAir target's Day folders against this computer's Library, links the right calibration in, unlinks the wrong in the ledger (`unlinkedFrom`), deletes nothing | ✓ prints `mv … ~/.Trash/` lines | ✓ names the files to move to the Recycle Bin | engine |
| `--refill-library [--apply]` (1.12.0): calibration frames the ledger places in the Library that are missing are copied back from the archive, each checked against its fingerprint; never writes over a file; the archive is only read | ✓ over the share | ✓ local E: | engine |
| The Restart button asks the panel to stop first (`astro-app.py --quit-panel`, 1.12.0): a panel in the middle of a job says no and nothing is restarted | ✓ `Restart FITS Importer.command`, then `pkill` for a panel that does not answer | ✓ `Restart FITS Importer.cmd`; it restarts the camera watcher too, so both reread config.json | panel + installers |
| An import folder under a cloud sync is warned about before copying: iCloud Desktop & Documents on the Mac, OneDrive on Windows (1.7.1) | ✓ | ✓ | engine |
| The hand-set fact from the page (1.11.6): "Mark ready to process" and Undo on the To process tab, `--capture-state KEY complete\|open\|auto`, and the "on this computer" badge and filter | ✓ its own list | ✓ its own list | engine + panel |
| The Observatory's facts (1.7.2): `observatory.json` carries each dataset's capture state and its source, the sample flag and the exposure note from `capture-state.json`, one row per night (morning, exposures, filters, gains, which computer imported it, what the archive verified, the Day folders here and on the archive, autostacks and working files from the inventory, the calibration linked that night in detail), the unknown names, every count of what was not counted, notices with a kind and a count, the scopes in the contract's order, and the local time | ✓ | ✓ (the archive's Day folder sizes come from the PC's inventory, so on the Mac they appear through the PC's published copy) | engine |
| What the last scan left on a camera (1.7.2): `last-scan.json` in the state folder, written by the panel after each scan and by `--scan-only`, read into the Observatory's freshness line (`pendingImport`) | ✓ | ✓ | engine + panel |
| `--adopt-archive` (1.7.3): frames this computer imported that reached the archive without a ship are matched to the PC's inventory by hash and recorded as adopted (ledger marks, a "shipped" row in this computer's own log); `--hash-here` reads back un-hashed copies; dry run by default | ✓ over the share | ✓ local E: | engine |
| The phone copy of the Observatory record (1.7.6): `publish_phone` writes `observatory.json` into the AstroLog iOS app's iCloud folder after each `--projects` and on the panel's stamp check | ✓ `~/Library/Mobile Documents/iCloud~Brettjo~Astrolog/Documents` (`ASTRO_PHONE_DIR`) | ✗ no iCloud Drive on the PC; the Mac's panel carries the PC's record to the phone | engine |
| Scope first (1.9.0, Observatory UX plan phase 2): the page opens on a status line and one card per active unit (the ZWO camera as one unit over both Askars), a scope's projects one tap down and a project's detail one more; every earlier view behind Explore; the panel injects this computer's live safety facts (`status`) and Space (`space`) into the served record; the Dashboard tab is Ledger; `/observatory` works in its own tab | ✓ (`status.onlyHere` = frames only on the Mac; Space on the Mac) | ✓ (frames only on the PC; Space on C:) | engine + panel + page |
| The three guards (1.10.1): each computer remembers the size of its own logs on the archive (`archive-watch.json`, state folder) and raises an alarm when one has shrunk or gone (`_verify` moved or replaced); the alarm leads the status line (`--status`, the panel, the Observatory), is a notification and a push once a day, and clears by itself; a ship is never refused | ✓ looks at each ship | ✓ looks at each ship, every 5 minutes (`--pc-tick`) and each night; also watches `verified.jsonl` | engine + panel + page |
| The note in `_verify` (`READ ME - do not move this folder.txt`), made once (1.10.1) | — (the Mac may not write in `_verify` itself) | ✓ `--pc-tick`, `--pc-nightly` | engine |
| `--rebuild-verify [--all] [--apply]` (1.11.2): after `_verify` was deleted, each computer queues again in its own ship log, from its own ledger, the copies it filed that are in no record on the archive (`--all`: every copy), puts its snapshot and receipts back and clears the lost-history alarm; the PC's night check then reads them back; it stamps nothing itself | ✓ its own copies | ✓ its own copies | engine |
| `--rejoin-verify FOLDER [--apply]` (1.10.1): joins a `_verify` that was moved aside back into the live one (old log rows, then live rows; old-only files brought back; the old folder only read; the joined logs as they stood and a manifest kept in `_verify\pc\rejoin-<stamp>`) | — (says it runs on the archive PC) | ✓ under the ship lock and the PC's job locks | engine |
| A failed nightly is an alarm (1.10.1): `nightly-status.json` carries `failedRuns` and each failed step's `why` | — (the nightly is the PC's job) | ✓ | engine |
| The install check asks whether the start-up jobs are really there (1.10.1) | ✓ asks launchd whether the watcher and the ship agent are loaded (`launch_agent_loaded`); the installer asks after each `launchctl load` and tries `bootstrap` once | ✓ asks Task Scheduler for its tasks (since 1.7.0) | self-test + installers |
| The finals harvest (1.19.0): `--harvest-finals` (`--dry-run`) copies the finals of each finished project (a Seestar landing folder's, or a hand-made folder under `ASTRO_HARVEST_ROOTS`) into Final Astro Images/<telescope>/<project>/, read back, never over anything; and reports, reading only, what a clean-up would free. It deletes nothing | ✓ by hand, when Final Astro Images is reachable | ✓ by hand, and each night as a step of the night job (the night job is the PC's) | engine |
| The Starfront pull, phase 2 (1.10.3): `--starfront-pull PROJECT` (`--dry-run`, `--rehash-only`) brings one project's FITS home, each file verified copying, read back on the PC, then read again from the telescope to prove it, before a receipt, a ship to `S50P-Starfront` and a push; `--starfront-accept-device`; the scan checks the device is the remembered telescope (fingerprint of `darklibrary` + capacity) and refuses a stranger (alarm `starfront-device`); guest sign-in by itself; the dark library copied and never deletable; a new workbench `Seestar S50 Pro (Starfront)` (`SEESTAR_DEST_S50PRO_STARFRONT`); nothing ever written or deleted on the telescope; 1.10.4: a progress line a minute and statistics at the end of every pull, kept in `starfront-pulls.jsonl`; 1.10.5: `--starfront-pull all` (every project, the smallest first), and a running pull stops itself when the roof opens; 1.10.6: a pull may run at any hour with the roof closed, and is refused while the telescope has saved a frame in the last `STARFRONT_QUIET_HOURS` (2); 1.11.4: the roof only has to read closed (`STARFRONT_ROOF_CLOSED_HOURS` 0; a number brings the watched wait back), `--even-if-busy` skips the quiet rule for one pull, and `--file-and-check` runs the ship, the night check's read-back and the ship again in one go (the Starfront page's buttons); 1.11.5: a pull just runs (`STARFRONT_WAIT_FOR_ROOF` false; true brings the roof and quiet waits back), `--starfront-roof` reads the roof once, and the page shows the roof live with its last 24 hours and clocks for the site (`STARFRONT_PLACE`, "Rockwood, Texas") and here; 1.10.7: every scan says what changed on the telescope first, and a stack's JPG comes home with it; 1.10.8: the roof share signs in as guest by itself, and `--starfront-ignore-roof [off]` lets pulls go ahead whatever the roof file says until midnight on the PC (a frame saved lately still refuses one); 1.10.9: `STARFRONT_SOURCE_CHECK` (`now` or `later`) and `--source-check-later` leave the second read of the telescope out of a pull, for `--rehash-only` to do later; 1.11.0: the panel's Starfront tab (live pull bar, Stop, Pull and Check buttons that start the engine as its own process, the roof switch, per-project archive counts kept by each ship in `starfront-status.json`, the home index `starfront-home-index.json`, the live file `starfront-pull-live.json`, the Stop flag `starfront-stop`); 1.11.1: "Safe to delete" needs a fresh scan and a file-by-file match (`sf_scan_fresh`, `sf_on_seestar`), `STARFRONT_SAFE_NEEDS_SOURCE_CHECK` (default false) makes it wait for the second read too, the live file is touched every 15 s and read as ended after 5 min | ✗ runs on the PC only, like the scan | ✓ | engine |
| The Starfront scan runs once a day (1.10.3): `--starfront-watch` runs the scan once per site night, after the roof closes or at dawn; the two-hourly `Astro Starfront scan` task is removed | — | ✓ Scheduled Task `Astro Starfront watch` (every 20 min) | engine + installer |
| The Starfront source, phase 1 (1.10.0, read only): `--starfront-scan`, `--starfront-watch`, `--starfront-target`; the record's `starfront` section and the "S50 Pro · Starfront" unit card; the page's Starfront view and the panel's Starfront card with Scan now; pushes to an ntfy topic (`NOTIFY_PUSH_URL`) | ✗ the commands say the source runs on the PC and exit; the card arrives through the PC's published record | ✓ over the WireGuard tunnel; Scheduled Tasks "Astro Starfront scan" (every 2 h) and "Astro Starfront watch" (every 20 min), limited rights | engine + panel + page + installer |
| Honest numbers (1.8.0, Observatory UX plan phase 1): finals matched by code or any contract name, scope from tag → folder → root, the ambiguous and unmatched pictures listed; done / in-progress states kept when the finals folder or the inventory can't be read; samples under 30 minutes set aside; one order for every list (engine, page, To process tab) with a `readySince` date and a reason in words; the two new config keys | ✓ (finals still need `ASTRO_FINALS_DIR` on the Mac) | ✓ local E: | engine + panel + page |
| The Observatory, history first (1.7.5): the Recent nights ledger, the scope chart with the moon row and the selected-night panel, What each scope shot, the card rows and lanes per scope, the compact header; `pendingImport.targetNames` and `elsewhereMachine` from the scan summary; the page's Refresh and Open the Panel reach the panel as `observatory-refresh` / `open-panel`; the panel hides its own row and footer while the page shows | ✓ | ✓ | engine + panel + page |
| The Observatory's live refresh (1.7.2): `GET /api/observatory/status` answers `{generatedAtIso, rebuilding}`; `GET /observatory?json=1` returns the dataset alone; the page polls and redraws in place. The archive is looked at for the stamp every ten minutes and for the Dashboard's snapshot once a minute, never on every poll | ✓ (the share: a stale mount must not stall the panel) | ✓ local E: | panel + page |
| Long paths (1.7.1): a copy or ship destination over 240 characters gets the `\\?\` prefix; a typed target name is capped at 80 characters | — (no limit) | ✓ `_win_long` | engine |
| The creation date of a copied frame (1.7.1): `os.stat` birth time; `SetFile` only when installed, looked up once | ✓ | — (NTFS keeps it through `preserve_creation_time`'s Windows path) | engine |
| A camera unplugged mid-import or mid-scan stops the run with one plain sentence; nothing that failed is marked imported (1.7.1) | ✓ `/Volumes` gone | ✓ drive letter gone | engine |
| Before `open smb://…` the Mac checks the PC answers on port 445 (2 s), so a PC that is off costs no Finder sheet and no wait | ✓ `_share_host_up` | — (the archive is a local drive) | engine |
| The installer refuses an Administrator window and names the three tasks to unregister; one helper registers all three; `sweep.ps1` is set aside only after the Python sweep task registered; the sync tick is cut after 15 min | — (no equivalent: launchd agents are per user) | ✓ `-AllowElevated` to override | installers |
| Contract files: an installed copy whose hash is in `contract/shipped.sha256` is updated in place; an edited one is kept with the new copy as `.new` | ✓ `shasum -a 256` | ✓ SHA-256 through .NET (`Get-Sha256Hex`; not `Get-FileHash`, which is missing when the installer is started from a PowerShell 7 window, 1.10.1) | installers |
| The ship agent / task can't be interrupted by sleep: `caffeinate -i` on the Mac; the task's own settings on Windows | ✓ | ✓ | installers |
| `config.json` with a byte-order mark (Notepad) is read | ✓ | ✓ | engine |
| `Final Astro Images` for the project layer's "done": it sits at the archive DRIVE's root, which the Mac's share (`…\Astro Image Data`) doesn't carry — so the default is Windows-only, and on the Mac `--projects` says finals were not checked unless `ASTRO_FINALS_DIR` is set | needs `ASTRO_FINALS_DIR` | ✓ `E:\Final Astro Images` | engine |
| Quit the panel from another program (`POST /api/quit`: token, JSON and origin rules; 409 `busy` while an operation runs or a question card is up) | ✓ | ✓ | panel |
| Stands aside while the desktop app is in charge (`app-takeover.json`, with an absolute `appPath`; `--app-owner`) | ✓ watcher, Restart, installer, app wrapper | ✓ watcher, Restart, installer | engine + installers |
| Test mode (`ASTRO_TEST_ROOT`): everything stays inside one folder, and dialogs, notifications, ejects, mounts and "open" are logged, not done | ✓ | ✓ | engine, panel, watcher, self-test |
| Refuses a ledger written by a newer importer: changes nothing, before any copy, clear, discard, ship or restore | ✓ | ✓ | engine |
| astropy that won't load: the job stops (`FitsUnavailable`, exit 1 on the command line) with the line that says why (never numpy's page of advice) and the install or repair command for the running Python, said once. An import checks it before it copies anything (ASIAir lights and calibration frames, Seestar). In the panel only that job fails, with a banner, and the panel stays up; the install check gives the same reason and command. In the desktop app (frozen) it says to reinstall the app, and the banner to restart the app (1.5.4) | ✓ `python3 -m pip …` | ✓ a PowerShell line for Terminal, `& "…\python.exe" -m pip install --user …` (python.exe, never the panel's pythonw.exe) | engine + panel + self-test |
| Processed, saved, printed (1.15.0): Mark done, Link a picture, Mark printed (`project-marks.json` in the state folder); a finished picture's preview on its Done card and Open picture / Open its folder, only for pictures inside Final Astro Images. Pillow is optional on both: with it every picture gets a small preview (TIFs too), without it a JPG or PNG is shown as it is and a TIF shows a tile | ✓ needs `ASTRO_FINALS_DIR` in config.json; opens in Preview | ✓ `E:\Final Astro Images` by default; opens in the Windows viewer | engine + panel + Observatory page |
| The panel binds without a reverse DNS lookup (no `socket.getfqdn`), keeping one panel per port (1.5.4) | ✓ no `SO_REUSEPORT` | ✓ `SO_EXCLUSIVEADDRUSE`, no `SO_REUSEADDR` | panel |

## Settings (config.json)

The same keys on both, in `config.json` next to the ledger:

- **macOS:** `~/Library/Application Support/Astro Import/`
- **Windows:** `%LOCALAPPDATA%\Astro Import\`

| Key | Meaning | macOS default | Windows default |
|---|---|---|---|
| `ASIAIR_DEST` | ASIAir frames | `~/Documents/Astro/ZWO ASI AIR` | `%USERPROFILE%\Documents\Astro\ZWO ASI AIR` (on C: until `--move-workbench` writes another disk, 1.12.0) |
| `ASIAIR_CAL_LIBRARY` | calibration library | `~/Documents/Astro/ASIAir Calibration Library` | same under `%USERPROFILE%\Documents\Astro` |
| `SEESTAR_DEST_S30` / `_S30_ORIG` / `_S50` / `_S50PRO` | Seestar trees | `~/Documents/Astro/Seestar …` | same under `%USERPROFILE%\Documents\Astro` |
| `SEESTAR_DEST_S50PRO_STARFRONT` | where Starfront pulls land | beside the S50 Pro tree | beside the S50 Pro tree; written in full by `--move-workbench` |
| `ASTRO_PROCESSING_DIR` (1.12.0) | where processing happens; Start Siril works in a folder there | unset (Siril starts in the archive folder) | unset; `--move-workbench` writes `<disk>\Astro\Processing` |
| `ASTRO_OFF_SYSTEM_DRIVE` (1.12.0) | true: refuse imports and pulls while a landing or processing folder is on the system drive | no effect (the Mac's Documents is its real workbench) | unset = a note only; `--move-workbench` writes true |
| `ASTRO_IMPORT_ROOT` / `ASTRO_IMPORT_ROOT_ID` (1.12.0) | the import folder and the id in its marker note; refuse when the folder, note or id is missing | unset | written by `--move-workbench` |
| `ASIAIR_STATE` | ledger folder | `~/Library/Application Support/Astro Import` | `%LOCALAPPDATA%\Astro Import` |
| `ASIAIR_MIRROR` | published copy of the ledger | `~/Documents/Astro/Import Status` | same (**must differ** from the other machine's) |
| `ASIAIR_RECEIPTS` | AstroLog receipts | `~/Documents/Astro/astrolog-receipts` | same; PC receipts are named `…-pc-…` |
| `ASIAIR_EQUIPMENT` | scope table | `~/Documents/Astro/equipment.json` | same |
| `ASTRO_ARCHIVE_MOUNT` | the archive | `/Volumes/AstroImageData` | `E:\Astro Image Data` |
| `ASTRO_ARCHIVE_URL` | share to mount on demand | empty (set for SMB) | not used (the archive is local) |
| `ASTRO_PHONE_DIR` | the AstroLog iOS app's iCloud folder, where the phone's copy of the Observatory record goes (1.7.6) | `~/Library/Mobile Documents/iCloud~Brettjo~Astrolog/Documents` | empty (no copy) |
| `ASTRO_ARCHIVE_LABEL` | how the archive is named in messages | `E:\Astro Image Data` | same |
| `ASTRO_SHIP_LOG` | this machine's ship log, in its folder under `_verify` | `shipped.jsonl` | `shipped-pc.jsonl` |
| `ASTRO_SHIP_FOLDER` | that folder (1.7.0) | `mac` | `pc` |
| `ASTRO_MACHINE_ID` | the computer's short name (a to z, 0 to 9 and -, at most 32), in log rows and request names | `mac` | `pc` |
| `ASTRO_MACHINE_LABEL` | the name people read | `Mac` | `PC` |
| `ASTRO_ARCHIVE_MIN_FREE_GB` | a ship that would leave less free on the archive sends nothing | `10` | `10` |
| `ASTRO_PC_HASH_MINUTES` | the nightly hash stops at a file after this long | not used | `360` |
| `ASIAIR_VOLUME` / `SEESTAR_VOLUME` | pin a camera path by hand | auto | auto (drive letters) |
| `SEESTAR_IMPORT_SUB_JPEGS` | import per-sub previews | `false` | `false` |
| `ASTRO_SIRIL_EXE` | Siril, for "Start Siril here" | `/Applications/Siril.app/Contents/MacOS/Siril` | `C:\Program Files\Siril\bin\siril.exe` |
| `ASTRO_OBSERVATORY_DATASET` | the August 2026 Observatory scan's dataset (states, hours), read by the folder list under To process; not the Observatory tab | `~/Library/Application Support/Astro Import/observatory-dataset.json` | `<archive drive>\Astro Config Data\Observatory\dataset.json` |
| `ASTRO_CONTRACT_DIR` | the contract (`targets.json`, `scopes.json`) (1.7.0) | `contract/` beside the engine | same |
| `ASTRO_OBSERVATORY_TEMPLATE` | the Observatory page (1.7.0) | `astro-observatory.html` beside the engine | same |
| `ASTRO_FINALS_DIR` | finished pictures, for the project layer's "done" (1.7.0) | empty: finals not checked (the share doesn't carry the folder) | `<archive drive>\Final Astro Images` |
| `ASTRO_QUIET_PERIOD_DAYS` | days without a session before a dataset is ready to process (1.7.0) | 14 | 14 |
| `ASTRO_SAMPLE_MINUTES` | under this much integration a dataset with no master and no final is a sample, set aside from the counts and queues; 0 switches the rule off (1.8.0) | 30 | 30 |
| `ASTRO_ACTIVE_WINDOW_NIGHTS` | the window that makes a scope "active" on the Observatory; reported in the record from 1.8.0, used by the page from phase 2 | 30 | 30 |
| `STARFRONT_SHARE` | the hosted Seestar's share, UNC only (1.10.0; a drive letter is refused) | — (PC only) | `\\10.15.10.212\EMMC Images` |
| `STARFRONT_CAMERA` | the camera name on every Starfront row; must equal the contract's `match.camera` | — | `ZWO Seestar S50 Pro (Starfront)` |
| `STARFRONT_TZ`, `STARFRONT_LAT`, `STARFRONT_LON` | the site's zone (tzdata must be installed) and position | — | `America/Chicago`, 31.54733, -99.38273 |
| `STARFRONT_DEFAULT_HOURS` | a project's target unless `--starfront-target` set one | — | 20 |
| `STARFRONT_VPN_MODE`, `STARFRONT_VPN_TUNNEL`, `STARFRONT_SEESTAR_IP` | `on-demand` (the scan starts the tunnel service when it is down), `always` or `never`; the WireGuard tunnel name (service `WireGuardTunnel$<name>`); the host probed on port 445 | — | `on-demand`, `BrettJohnson-B15`, `10.15.10.212` |
| `ASTRO_HARVEST_ROOTS` | 1.19.1: folders of project folders made by hand that `--harvest-finals` also looks in (`;` between several); only a final directly in a project folder counts there | the same | none |
| `ASTRO_HARVEST_GRACE_HOURS`, `ASTRO_HARVEST_FINAL_MARKER` | 1.19.0, `--harvest-finals`: how long after the newest final was saved before it is copied; the word in a file name that makes it a final | the same | 24, `final` |
| `STARFRONT_TRUST_WIPED` | 1.18.1: an emptied telescope (empty dark library, same storage size, none of the last scan's files) at the address set is taken as the same unit; false asks for `--starfront-accept-device` every time | — (PC only) | true |
| `STARFRONT_VPN_ALERT_HOURS` | one push after the tunnel has been down this long, one on recovery | — | 12 |
| `STARFRONT_ROOF_SHARE`, `STARFRONT_ROOF_FILE`, `STARFRONT_BUILDING` | the observatory's share; the roof file is `roof\building-<n>\RoofStatusFile.txt` for this building (1.10.4), and another building's file is never read; a file name set here overrides that | — | `\\172.16.5.21\sfro-customer`, empty, 15 |
| `STARFRONT_SILENT_MINUTES` | roof open, sky dark, no new sub for this long: one push a night | — | 90 |
| `STARFRONT_FULL_WARN_NIGHTS` | "pull soon" when the scope is full in fewer nights than this | — | 5 |
| `STARFRONT_STALL_SECONDS`, `STARFRONT_ROOF_CLOSED_HOURS`, `STARFRONT_WORKERS`, `STARFRONT_AUTO_CLEAR` | read now, used by phase 2 (the pull) and phase 3 (the clear) | — | 120, 2, 8, false |
| `STARFRONT_DAYTIME_ONLY` | false (1.10.6): a pull may run at any hour while the roof has been closed `STARFRONT_ROOF_CLOSED_HOURS` and the telescope has saved no frame for as long; true: only in the site's daytime, and a running pull stops at nightfall | — | false |
| `NOTIFY_PUSH_URL` | an ntfy topic URL for the Starfront pushes; empty means no push (1.10.0) | empty | empty |

Paths never cross between machines. `--export-settings` / `--import-settings`
carry the portable part instead: custom target names, the never-import list,
the scope table, and the non-path keys.

## Per-machine data (never shared)

- **Ledger, history, locks, identity:** in each machine's state folder.
  `machine.json` holds a stable id for that computer.
- **Mirror:** each machine publishes only to a mirror folder it owns
  (`mirror-owner.json`). It refuses to publish into another computer's. It
  refuses to restore another computer's ledger as its own, unless you confirm
  that it is the same computer, rebuilt.
- **Archive ship logs (1.7.0):** each machine writes only in its own folder
  under `_verify`: the Mac `_verify\mac\shipped.jsonl` (and its requests in
  `_verify\mac\requests`), the PC `_verify\pc\shipped-pc.jsonl`, and beside
  each log the `ledger-snapshot.json` its ship leaves for the other computer. The old
  logs in `_verify` are history: read, never written again.
- **The project layer's files (1.7.0):** `projects.json` and `targets-draft.json`
  in each machine's state folder (and `projects.json` in its own mirror).
  Each machine's rollup counts its own ledger and, by itself, the other
  computer's `ledger-snapshot.json` (left by each ship in that computer's own
  `_verify` folder, read only); `--with-ledger` adds any other.
- **What the PC writes:** everything in `_verify\pc` (the share's user may
  only read there): `verified.jsonl`, `problems.jsonl`, `status.json`,
  `quarantine.jsonl`, the sweep logs, the inventory generations and
  `inventory-E.status.json`, `pc-heartbeat.json` and `responses\`. The
  PC's sweep is the only writer of `verified.jsonl`. It still reads the old
  `_verify\verified.jsonl` and `problems.jsonl`, for one release.
- **Shipping into one archive:** only one computer ships at a time. The lock
  is `_verify\lock\ship.lock`: the holder renews it every minute, and
  another computer may break it after ten minutes without renewal, noting
  that in its own log. A 1.6 lock (`_verify\ship.lock`) still stops a ship
  for 6 hours. There are no partial copies any more: a frame is created
  under its final name, and an unfinished one is set aside by the PC. The
  two schedules are half an hour apart.
- **Hash cache and inventory of a computer's own frames:** in its own state
  folder (`hash-cache.jsonl`, `inventory-<short name>.jsonl`).
- **Receipts:** the PC's carry `-pc` in the name, so one receipts folder can
  take both machines' receipts without a clash; from 1.7.1 each ship also
  publishes them into the machine's own `_verify\<side>\receipts` folder.

## Differences by design

- **The project layer's "done" and "in progress" (1.7.0)** need what only
  the PC sees by default: `Final Astro Images` sits at the archive drive's
  root, outside the share the Mac mounts, and the masters come from the PC's
  inventory in `_verify\pc`, which the Mac reads only while the share is
  mounted. So the PC's `projects.json` is the complete one (and `--pc-nightly`
  rebuilds it each night, with the Mac's sessions from the snapshot its ship
  leaves); the Mac's says what it could not check.
- **The Starfront source (1.10.0)** runs on the PC only. The hosted Seestar is
  reached over the PC's WireGuard tunnel, the two tasks are the PC's, and
  phase 2's proof that a pulled frame is on disk (an unbuffered re-read,
  `FILE_FLAG_NO_BUFFERING`) exists only on Windows. On a Mac `--starfront-scan`,
  `--starfront-watch` and `--starfront-target` say so and exit; the Mac sees
  the Starfront card through the PC's published record, as it sees finals.
- **Finder "done" tags** on imported ASIAir folders are macOS-only. NTFS has
  no Finder labels; the ledger is the real record on both.
- **The Windows watcher's notification** names the camera but not the new
  frame counts. The panel shows the counts a second later.
- **macOS permissions (TCC, Full Disk Access, the app wrapper)** have no
  Windows equivalent, and Windows needs none of it.
- **The Terminal fallback dialogs** are AppleScript on the Mac and plain
  console prompts on Windows. The panel is the main route on both.
- **The archive PC's jobs** (the sweep, the archive's inventory and hashing,
  the heartbeat, answering requests) run only on the PC: only its own reads
  of its own disk count as proof that a frame is safe (spec P1). The Mac asks
  for a sweep or an inventory with `--request`, and never reads the archive
  to prove anything.
- **Unbuffered reads and background disk priority** are Windows-only, for
  those jobs. Elsewhere a read is ordinary and is recorded as "buffered".
- **The owner check on the PC's own files** is Windows-only: file owners
  don't travel over SMB (decision 10).
- **A sweep request after a ship leaves an unfinished copy** is the Mac's:
  the PC's own unfinished copies wait for its next sweep (logon, 03:30).
- **`--check-share-rights`** runs on the Mac, because it tests the share
  from the Mac's side; the PC sets the rights (`pc\set-archive-rights.ps1`).
- **Connecting the share:** a Terminal import asks Finder to connect it
  first; a panel import ships only if it is already connected. On the PC
  the archive is a local disk.

## Release checklist

1. Bump `VERSION` in `astro-import.py`, and add a CHANGELOG entry with a
   "Mac / Windows" line.
2. Update this page if a capability, setting or platform detail changed.
3. Run `test_v2.py` and `test_app.py` on the build machine.
4. On the PC, run `selftest.py` and both suites.
5. Build one zip from one commit, containing both installers.
6. Push to GitHub, once Brett says yes.
