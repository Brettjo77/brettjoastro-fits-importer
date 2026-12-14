# Changelog

## 1.19.3 (2026-12-14): the outside review

Another reviewer read 1.19.2 and listed 24 findings. Each was checked here against a throw-away copy of the importer: 21 were real, 2 are deliberate choices that stay (the one-hour scan freshness; per-machine partial names), 1 was not a fault. Brett's decisions: fix them; read every camera file again before a Seestar clear; keep both copies when a camera re-saves a stack; keep un-baselined rows; keep the Starfront set-aside, for the importer's own proven copy only; "final" in the name stays the rule for a finished picture.

**Clearing a camera**
- **The clear reads every file again first.** At the moment of deletion each file on the Seestar is read and its hash compared with the ledger row. A file whose bytes are not the ones that were backed up is not deleted, whatever its size and date say. This takes about as long as the copy did, with a progress bar.
- **A frame saved while the clear runs is never taken with the folder.** The emptied folder is removed only if it is really empty (macOS litter aside); before, the whole folder was removed with whatever had arrived in it.
- **Discard checks again before deleting:** the same camera, and each file still the one that was recorded a moment before (same size and time, inside the camera).

**Copies**
- **A copy never replaces a file that is already there.** The same bytes there are taken as the copy. Different bytes are left exactly as they are, the frame is not recorded, and its camera copy can never be cleared.
- **A stack the camera re-saved under the same name is kept beside the earlier one** as `<name>__r2.fit` (then `__r3` ...), on the home Seestars and from Starfront, the way the archive already files such a pair. The ledger row names the copy it proves.
- **Merging Days refuses when two frames would land on one name** (also names that differ only in letter case), before anything moves, and never moves a file over another.
- **Commands with no preview refuse `--dry-run`** instead of doing the real thing: `--merge-days`, `--renumber-day`, `--set-filter`, `--unbaseline`, `--skip-target`, `--unskip-target`.

**Starfront**
- **"Safe" needs an archive count.** A project whose archive count is missing or behind its file list reads "not counted yet", never Safe.
- **The set-aside moves only the importer's own copy**, proven by the ledger row's size and hash. Any other file at that place is yours and is left where it is; the message now says what was done, not what was meant.
- **A wide-field frame that cannot be put where its header says** is not recorded under the guessed target: a taken name gets a free one beside it, and a move that fails leaves the frame on the telescope, listed under Problems.
- **Hours are flagged when they are incomplete:** subs with no exposure known make the figure a lower bound ("hours incomplete", with the count), and hours with no night known are in the total.
- **Recent pulls:** a second read that proved nothing (a Mac's read can be answered from memory) says "Second read proved nothing here (0 of 6)", not "read again from the telescope".
- **The share guard goes by the place, not its spelling:** the telescope's share under a drive letter, a link or another host name is refused like the share itself.

**The finals harvest**
- **A remembered hash never proves a copy.** Before a project is called clear, its finals and their copies in Final Astro Images are read in that run (with a progress bar); a copy that no longer matches blocks the report and is said.
- **A hand-made folder with two telescopes' frames is left alone** whichever frames come first: every frame's ledger rows are looked at before any is read.
- **A folder holding two objects** is "would clear" only when every one of them is Done.
- **A frame that is there and cannot be read** blocks the clean-up report (it used to vanish from the count).
- **A root set inside a landing folder or the archive** is refused and said.
- **The one rename cannot replace a file** that appears at that instant (on a Mac it could, in a gap of microseconds).

**The ledger and the lock**
- **Un-baselining keeps the row** (rule 4): it leaves the working list and is kept whole, dated, under `unbaselined` in the ledger.
- **A lock file made this instant is "starting", not stale;** a job removes its own lock and never another job's.

**Mac / Windows:** the same on both. "Never over a file" is asked of the disk itself: Windows' rename refuses a taken name; on the Mac a hard link does, with a look-then-rename only on disks that have no hard links (exFAT). `pc/set-archive-rights.ps1` is now stored the way the others are, so a fresh checkout no longer shows it as changed.

1284 end-to-end checks (1003 engine + 281 panel). On Linux here: engine 997 passed, 4 skipped, the two Mac/PC-only owner lines; panel 281 passed. Not run on a Mac or on Windows yet.

## 1.19.2 (2026-12-14): eight reviewers before the install

Brett, before installing 1.18.1 to 1.19.1: "spin up a ton of agents and just go and check all the logic". Eight reviewers went through it: the harvest's code line by line; the harvest run for real against a copy of his layout; a safety audit of every place the new code can write; the formatted-telescope rule through three full cycles; names and the target list; Windows behaviour; the tests (the code broken on purpose to see whether a test notices); and every tab in a browser. **None found a way for anything to be deleted, overwritten, moved or misfiled.** What they did find is fixed here.

**The finals copy**
- **A picture another program has open no longer stops everything.** It is "left for the next run", the other projects carry on, and the night job does not raise an alarm for it. One project that cannot be read never costs the others.
- **A copy can never sit half-written under a picture's name.** Each is written as `<name>.<number>.harvest-partial`, read back, and only then given its real name. If a copy is cut short (a full disk, the drive dropping), what is left is plainly not a picture, and the next run says it is there and is yours to delete. This is the one rename in the harvest: of the file it has just written, onto a name that is free.
- **It remembers what it has read.** A steady night re-read every final twice, and far more when pictures share a size (180 same-size finals: 86 GB of reading a night). Hashes are now remembered by path, size and date, so a night with nothing new reads nothing.
- **`_telescope.txt` works however Windows saves it** (PowerShell's `>` writes UTF-16; Notepad may add a marker), in any letter case, and is matched against the real folders under Final Astro Images. A value such as `C:` can no longer point outside that folder.
- **Hand-made roots:** a root in quotes works, `P:` means `P:\`, a root that is not there is said, and Final Astro Images, the landing folders, the archive and the state folder are never offered as projects.
- **Not finals:** an empty file (a save that failed, said), a link, and anything under `PIX\master`, `PIX\registered` and the other regenerable folders (a master called "masterLight_final_integration" was being taken for a finished picture). A PNG named final is one now.
- **Which finals make a project Done:** a picture (JPEG, TIFF or PNG) whose name or folder names the object. A FITS or XISF final is copied too but does not by itself mark the project Done; the guide now says so.
- **One at a time:** a second harvest started while one runs stops at once (two at once could write a picture twice).
- **A grace of 0 in config.json is 0** (it read as 24). A final dated in the future says so.
- **`--harvest-finals` exits 0 when projects were only left alone**; 1 means a copy failed.
- **The clean-up report is truer:** it finds frames Collect Lights has gathered into `lights`, counts per-sub JPEG previews apart (they are never sent to the archive, and used to block it for ever), and is worked out after the list knows about tonight's copies. Still a report: nothing is deleted.

**Names**
- **A finals folder named for two telescopes** ("FRA400 or 107PHQ") marked BOTH projects Done from one picture. It now marks neither and lists the picture as "could be either", as a shared archive folder always did. A file name that names one telescope still decides.
- **"Texas" means the Starfront Seestar** ("S50 Pro (Texas)" read as the home S50 Pro). **"PHQ107"** is the 107PHQ. **"Elephant"** is the Elephant's Trunk. A five-word name ("Seestar S50 Pro at Starfront") is read whole. A folder named as the archive root ("ZWO Askar Scopes") is accepted for the Askars.
- **If your target list was edited by hand,** the installer keeps yours and leaves the new one beside it as `.new`. The importer now says so, and what the new one adds, in its warnings.

**A formatted telescope**
- **A format takes the dark library too.** 1.18.1 only trusted a telescope whose dark library was already empty, so the refusal would have come back once the Seestar had built darks. Same address and same storage size is the rule, whatever the darks were or are.
- **A project name used again after a format** starts clean: the earlier batch's pull record no longer sits beside files that are not home.
- **An empty telescope:** Pull everything says "the last scan found the telescope empty", not "there is no scan"; the sunrise pull says "nothing to pull". A pull refused only because the telescope changed since the scan makes the sunrise pull scan again and try once more, without using up one of its three tries.

**Pages**
- Done rows' thumbnails were squashed to a sliver. Link a picture: long file names ran into the next tile.
- "Mark ready" then "Undo" left a false "1 note about this list".
- Observatory: Data checks printed `[object Object]` and a raw time; Footprints drew nothing for the Starfront Seestar; hours could differ by 0.1 inside one row.
- "Worked out" said the date twice; frame counts read "1,120"; the Ledger said "landed on the Mac" on the PC; the Safari tip showed on the PC.

**Test mode** now confines `ASTRO_HARVEST_ROOTS` like every other path.

Not changed, for Brett to decide: a computer in dark mode shows a light Observatory inside a dark panel; the Starfront page keeps every earlier batch as a "no longer on the Seestar" row; hours for a project name used again count the current batch only.

Tests: chain HG (6), chain HF2 (10, written by the test reviewer after breaking the code 63 ways and finding 16 breaks no check noticed), two more SF12 checks; the HF checks that pinned the old behaviour were changed with it.

Mac / Windows: the same on both.

1253 end-to-end checks (972 engine + 281 panel). On Linux here: engine 966 passed, 4 skipped, the two Mac/PC-only owner lines; panel 281 passed.

## 1.19.1 (2026-12-14): the Giraffe, folders made by hand, and no second copy

The first dry run on the PC found Helix but not the Giraffe Nebula Brett had just finished: its folder, `P:\LDN 1295`, was made by hand, and the importer's list of targets had no LDN 1295.

- **LDN 1295 is the Giraffe Nebula** in the importer's list of targets now (on Brett's word; 131 targets). Its frames are counted, and a final named for it marks it Done.
- **Project folders made by hand.** Add `"ASTRO_HARVEST_ROOTS": "P:\\"` to config.json (several folders with `;`) and the harvest also looks at each folder directly inside it. In these, only a final lying **directly in the project folder** counts, so a folder of old pictures with "final" somewhere deep inside it is never taken for a project.
- **Which telescope?** For a hand-made folder the harvest hashes up to three of its frames and looks them up in this computer's ledger. If that can't tell (no frames there, or frames this computer never imported), put a file named `_telescope.txt` in the folder, holding the name of that telescope's folder under Final Astro Images. A name that is not a folder directly under Final Astro Images is refused.
- **No second copy.** A final whose exact bytes are already anywhere in Final Astro Images, under any name, is not copied again; the run says where it already is.
- **A folder shared by two telescopes** under Final Astro Images (the two Askars') is used when it is the only one naming that telescope, so ASIAir finals can be copied too. The clean-up report stays Seestar-only, and is not given for hand-made folders.
- Still copies only: nothing is deleted, moved or renamed.
- Tests: chain HF (9, was 6).

Mac / Windows: the same on both.

1235 end-to-end checks (954 engine + 281 panel). On Linux here: engine 948 passed, 4 skipped, the two Mac/PC-only owner lines; panel 281 passed.

## 1.19.0 (2026-12-14): finished pictures go to Final Astro Images by themselves

Step 2 of Brett's "P: processing workflow" spec (14 Dec 2026), after a review of it against what the importer already does. This release copies and reports. **It deletes nothing.**

- **`--harvest-finals`** looks in each Seestar landing folder for project folders that hold a file with **final** in its name (FITS, XISF, JPEG or TIFF). It copies each one into `Final Astro Images\<that telescope's folder>\<project>\`, reads the copy back and compares it. The originals stay where they are.
- **It runs by itself each night on the PC**, straight after the night check, and can be run by hand. `--dry-run` shows what it would copy and copies nothing.
- **Nothing in Final Astro Images is ever written over.** The same picture already there is skipped. A picture saved again under the same name is written beside the first as "… v2", "… v3".
- **It waits 24 hours** after the newest final was saved (`ASTRO_HARVEST_GRACE_HOURS`), so it does not copy a picture you are still working on.
- **It never guesses the telescope.** The ledger says which telescope a project's frames came from. The folder under Final Astro Images must already exist and be named for that telescope ("S50 Pro at Starfront" now counts as the Starfront Seestar's; before, that name read as either S50 Pro). No folder, two telescopes in one project, or a telescope the importer does not know: the project is left alone and the run says why.
- **A copied final marks its project Done** the usual way, because Final Astro Images is where the importer already looks.
- **The clean-up is a report only.** For each finished project it says what a clean-up would free (the frames, and `cosmetized`, `debayered`, `logs` and `registered` under `PIX`, never `PIX\master`) and what stands in the way: frames not yet verified on the archive, a project the To process list does not have as Done, or new frames since its final. The report is in `harvest-last.json` in the state folder. Switching the clean-up on is a later release and needs Brett's agreement to a new exception to rule 7.
- Not in this release: ASIAir projects, receipts for the harvest, and a line on the panel.
- Tests: chain HF (6), including a check that the harvest's code holds no delete, move or rename call.

Mac / Windows: the command works on both; the nightly run is the PC's, as the night job is.

1232 end-to-end checks (951 engine + 281 panel). On Linux here: engine 945 passed, 4 skipped, the two Mac/PC-only owner lines; panel 281 passed.

## 1.18.1 (2026-12-10): a formatted telescope is still your telescope

On 9 Dec 2026 the Starfront Seestar went onto the observatory's cable (station mode off; its address changed, set with `STARFRONT_SEESTAR_IP` in config.json). Brett formats its storage after each batch, and its dark library has been empty every time it was looked at, so each format made the scan stop and ask for `--starfront-accept-device`, and the sunrise pull waited behind that.

- **The scan now carries on after a wipe.** A telescope at the address you set, with the same storage size, an empty dark library and none of the last scan's files is taken as yours, emptied. The scan still says first what went and whether each project was home, then says "The telescope was emptied since the last scan… taken as your telescope", and counts what is on it now. No alarm, no command to run.
- **It still stops** when the storage size is different or could not be read, and when a dark library that held files has gone: those are left to you, with `--starfront-accept-device`, as before.
- **A pull straight after a wipe, before any scan, is refused** with "Run a scan first". Nothing is copied on an old list.
- `STARFRONT_TRUST_WIPED` (default true). Set it to false to be asked every time, as before.
- What this gives up: if Starfront ever put another empty Seestar of the same model at that address, the importer would no longer stop to ask. It would list and pull that telescope's frames. It never deletes or overwrites anything on a telescope either way.
- Measured the same morning, the first pull over the cable: 27 MB/s with no drops (6.3 MB/s on Wi-Fi on 16 Nov).
- Tests: chain SF12 (2).

Mac / Windows: the Starfront source runs on the PC only, as before; nothing else changed.

1226 end-to-end checks (945 engine + 281 panel). On Linux here: engine 939 passed, 4 skipped, the two Mac/PC-only owner lines; panel 281 passed.

## 1.18.0 (2026-12-05): one light look, a mark you can see, and a five-reviewer pass (the usability review, step 3)

Brett: "when I mark done in the Observatory... I want marked done to also have been acknowledged here" (the To process tab), then "spin up a load of reviewer / code fixing agents". Five reviewers went through 1.17.0 and this release: the changed code, the To process tab in a browser, the Observatory in light and dark, the look across all six tabs, and the tests.

**A mark is answered where you are looking**
- After Mark done, Mark printed, Link a picture or Mark ready to process, from the To process tab, a project's page or the Observatory, the To process list comes back with that row ringed in green, its section open, and the words under it ("Marked done. It is under Done now."). It waits up to ten minutes for you to come to the tab, is brought into view once, and goes 30 seconds after you have seen it.
- A Done row carries a green **✓ Done** pill ("· marked by you" when it was your mark).
- The sections stay as you left them: one you folded stays folded when the list is redrawn. A search opens them all while you type and puts them back after.

**One light look**
- The Observatory's cream page and navy header are now the Import tab's cool grey page, white cards and charcoal text, header included. It opens light; the moon button still switches to dark and remembers.
- The Ledger has the same greys, card shape, headings and shadows.
- A status light is a small square; a round dot is always a telescope.
- Text contrast: link blue and warning orange are a shade darker (both were just under the 4.5:1 line); greyed-out buttons are less washed out. No text on the panel is under 12 px now (1.16.0 said 12.5 and was wrong: tags were 10.5).

**Found by the reviewers and fixed**
- The search box ate the spaces you typed.
- With a project open, every keystroke in the search re-read its archive folder.
- A slow folder listing could overwrite the project you had clicked since.
- In a narrow window, a folder that could not be read left a Back button that did nothing.
- The right side said "Working out what's ready…" for ever when the list had not been built.
- An archive that could not be read was only said inside the folded Folders section.
- The focus ring on a project's name was cut off.
- Link a picture: Escape only worked with the focus inside the box, and Tab walked out of it.
- A log hidden by hand during a job stayed hidden when the job failed.
- The line "N still capturing, N done" counted every scope while the chips counted the one picked.
- The Observatory's amber warning line was pale yellow on the new white header (1.4:1), and three chips in its Key were unreadable.
- "Bodes" now finds Bode's Galaxy.
- The button reads **← Back to the list**.

Left as it is, for Brett to decide: a computer set to dark mode shows the panel and Ledger dark and the Observatory light; a picture already linked to one project can be linked to a second without a question.

Tests: 12 new panel checks (rows, the project page, the summary, the acknowledgement, section memory, the pane's and the log's glue in a fake DOM, the light look's colours, the font floor), each shown to fail when its behaviour is removed.

Mac / Windows: the same on both.

1224 end-to-end checks (943 engine + 281 panel). On Linux here: engine 937 passed, 4 skipped, the two Mac/PC-only owner lines; panel 281 passed.

## 1.17.0 (2026-12-05): To process, redesigned (the usability review, step 2)

The review's four checks for this tab were: can I find a project by typing, can I see three projects without scrolling, does the right side tell me something before I click, can I do it all from the keyboard.

- **Search projects** at the top: type a name, a catalogue code or a scope (any case, spaces don't matter) and the list narrows as you type.
- **Stage chips** under it: To process 3 · In progress 1 · Still capturing 7 · Done 1 (and Samples when there are any). Click one to jump to that section. The long explanation is folded into **How readiness works** at the bottom, and the warnings into one line ("2 notes about this list · View details").
- **Compact rows.** Name and hours; scope and where the frames are; the reason on one line; the actions on one line. At 1280 × 720 the first project row used to start 397 px down and only one fitted; now three fit (measured in a browser).
- **The right side is useful before you click:** "Ready on this PC" lists what you can process now from this computer's disk. Click a project's name and it shows that project: its state and why, hours, nights, frames, calibration, where the files are, the finished picture, the same buttons as its row, then its folder on the archive with nights and masters. A project with no archive folder yet still has its page.
- **Folders on the archive** (the old list) is a closed section under the projects; its box is labelled "Find an archive folder".
- **Narrow windows:** a project's details open as their own view with **← Back to the list**; your search and place in the list are kept.
- **Keyboard:** a row is no longer one big button with buttons inside it. The project's name is the link to its details, every action is its own stop and says which project it is for ("Open California Nebula in Finder"), and the focus ring is drawn on purpose.
- **Refresh now** sits beside "Worked out …" at the bottom of the list, where the date it refreshes is.
- **Import tab:** when nothing is running the Activity log is one line (its latest), with **Show the log**; it opens by itself during a job and when the last job left an error. Rescan, Refresh report and Eject stay together when the header wraps.
- Tests: four TP checks in the panel suite; the checks that pinned the old row were changed with it.

Not in this step: the one light look (1.18.0).

Mac / Windows: the same on both.

1212 end-to-end checks (943 engine + 269 panel). On Linux here: engine 937 passed, 4 skipped, the two Mac/PC-only owner lines; panel 269 passed.

## 1.16.0 (2026-12-05): what the app says is true (the usability review, step 1)

Brett had the six screens reviewed from the Mac with the archive out of reach, and chose its option B in two steps. Three reviewers here checked every finding against the code: all confirmed. This is step 1: wrong or unclear words, no layout change.

- **An archive that can't be reached is "not known", never zero.** The To process tab's folder list said "0 · 0.0 h" and "Nothing waiting to process"; it now says "Not known: the archive isn't reachable from this Mac". A project's badge says "on the archive (per the record)", and its button reads "Archive unavailable" with the reason, in place of a button that failed when pressed.
- **The status line's second count** used to read "421 frames in the ledger not found here or on the archive", though the archive is never looked at for it. It now reads "not on the Mac and not yet verified on the archive", and its tooltip (and the Observatory) splits it in two: frames sent to the archive and waiting for its night check, and frames never sent, with the command for each (`--rebuild-verify`; `--adopt-archive`, a dry run).
- **Ledger:** the column is "Camera and backup status", with a note that the verdicts are as of the last report with the camera attached, when that was, and that "Cleared from camera" is not a backup verdict. "Verified 27%" is now two figures over the frames this importer copied: **Checked at import** and **Verified on the archive**, each explained (old baseline rows used to pull the one figure down).
- **One way of writing a time:** "16 Nov 2026, 09:25" on the panel, the Ledger and the report; no more `2026-11-16T092555` (and the Ledger's event list no longer shows a cut-off time).
- **Names:** the status is **In progress** everywhere (the Observatory said "Finish it"); the button is **Mark ready to process**; the first tab is **Import**; "3 unrecognised targets · 624 frames not counted"; "Connection to Starfront not confirmed yet".
- **Starfront on the Mac:** Scan now is off with the reason (the telescope is read from the PC), and the page says so in place of "press Scan now".
- **Report tab:** its empty state says what the report is for and has its own Generate report button.
- **Text sizes:** nothing in the panel is under 12.5 px now; project names 15 px, their details 13 px.
- Tests: engine chain RV (2), panel RV checks (3); the checks that pinned the old words were changed with them.

Not in this step: the To process redesign (1.17.0) and the one light look (1.18.0). The panel's day format ("10 Oct 2026") is unchanged.

Mac / Windows: the same on both.

1208 end-to-end checks (943 engine + 265 panel). On Linux here: engine 937 passed, 4 skipped, the two Mac/PC-only owner lines; panel 265 passed.

## 1.15.0 (2026-12-05): processed, saved, printed, and the finished picture on the card

Brett: "What's the best way of me telling you I have processed, saved the JPGs/TIFs and have printed... and then when marked complete, it gives me the link to open the final image." His choices: Done stays automatic, with a picker and a Mark done button; printed is a tick on the Done card; the picture is a preview on the card that opens it.

- **Done still happens by itself**: save the JPG or TIF in `Final Astro Images` with the object and the scope in its name. For the Starfront Seestar, "S50 Pro Starfront", "S50P Starfront" or just "Starfront" in the name now works (before, only "S50P-Starfront" did, and "S50 Pro Starfront" was credited to the home S50 Pro).
- **Link a picture…** on every card and row: the newest pictures in Final Astro Images, with previews; click the one that is this project's. No renaming. A linked picture is that project's finished picture whatever its name says, and leaves the "match nothing" list.
- **Mark done**: moves a project to Done now, with or without a picture ("finished · marked done Sat 5 Dec"). **Undo Mark done** takes it back.
- **Mark printed** on a Done card: a green "✓ Printed Sat 5 Dec" badge. **Not printed** undoes it. Printed never changes where the card sits.
- **The finished picture on the Done card**: a small preview. Click it, or **Open picture**, and it opens in the computer's own viewer; **Open its folder** opens the folder it is in. On the Observatory board, the list, and the To process tab.
- These facts are kept in `project-marks.json` in this computer's state folder, and set from the page or with `--project-mark DATASET done|not-done|printed|not-printed|link|unlink [PICTURE]`. They travel to the other computer and the phone inside the published list, as the states do. Marks are set on the computer whose own list it is (the PC).
- Previews: with Pillow installed (`py -3 -m pip install --user pillow`) every picture gets a small preview, TIFs included, kept in the state folder's `final-thumbs`. Without it a JPG or PNG is shown as it is and a TIF shows "TIF" in a tile; everything else works the same.
- Only a picture inside Final Astro Images can be opened or previewed (`finals_resolve`: no absolute paths, no `..`, no links or junctions, pictures only).
- Tests: engine chain FM (4), panel FM checks (3). One old panel check no longer depends on today's date (its pretend frames were dated 5 Nov, and 30 nights later the card it reads emptied).

Mac / Windows: the same on both (on the Mac, `ASTRO_FINALS_DIR` must name the folder, as before).

1203 end-to-end checks (941 engine + 262 panel). On Linux here: engine 935 passed, 4 skipped, the two Mac/PC-only owner lines; panel 262 passed.

## 1.14.2 (2026-12-04): the live terminal shows the newest line at the top

Brett, watching the sunrise pull on the Starfront page: "can I have this logging the other way... so newest at the top..?"

- **The newest line is at the top** of the live terminal. While the top is in view it stays there as lines come in; when you scroll down to read something, your place is kept.
- **The bar follows the copy.** It used to stay on the folder listing's "6 of 6 · 100%" for the whole pull, because the copy's progress reached the log only as the once-a-minute line, which the panel did not read. It now reads that line: "NGC 2182 · Copying 170 of 503 files", 34%. Until the first such line (a minute into the copy) it still shows the listing.
- Two panel checks in chain CN: the bar from the copy's line, and the order of the lines.

Mac / Windows: the same on both.

1196 end-to-end checks (937 engine + 259 panel). On Linux here: engine 931 passed, 4 skipped, the two Mac/PC-only owner lines; panel 259 passed.

## 1.14.1 (2026-12-04): the nightly scan no longer reads every wide-field frame

The first scan on 1.14.0, on the PC on 4 Dec, read the header of all 1,257 wide-field frames over the tunnel: 98 minutes, almost 5 seconds each over the Seestar's Wi-Fi. The automatic scan runs inside the 20-minute watch, which Windows stops after 10 minutes, and each night with the wide-field camera on adds about 1,250 frames. So the daily scan would have been cut off every such night, and the sunrise pull would never have started.

- **The scan reads only what it needs** in the wide-field folder: the first frame of each night (its exposure then counts for that night's other wide-field frames, whose names carry none), and the stacks (a handful, for their target). Other projects are read as before. It never reads every wide-field frame. Header reads in one scan stop after 5 minutes; the rest wait for the next scan.
- **The pull pairs each wide-field frame in two steps.** First a guess: the main camera's frame nearest in time (within 15 minutes) names the target. Then the copy's own header, read on this computer as it comes home (no network, no wait), settles it. A wrong guess is moved, on this computer and never over a file, to the folder its header names before the ledger records it. A header the earlier scan already read is used straight away. A wide-field stack missing from the scan's record has its header read by the pull.
- The ledger row of a wide-field frame says how it was paired (`pairedBy`). The pull says how many frames went where their header said rather than where the time suggested.
- Chain WF now covers the guess, a frame a minute after M 33's frames whose header says NGC 2182, frames with no main frames near, a scan out of header time, and a stack read by the pull.

Mac / Windows: the same on both (the Starfront source is the PC's).

1195 end-to-end checks (937 engine + 258 panel). On Linux here: engine 931 passed, 4 skipped, the two Mac/PC-only owner lines; panel 258 passed.

## 1.14.0 (2026-12-04): the wide-field camera's frames filed inside their target

Brett, after a night at Starfront with M 33 and NGC 2182 and the wide-field camera on as well: "those objects from the wide field camera are being displayed as Milky Way, but in reality they're actually looking at 2 different parts of the sky... when we copy them down, I also need to make sure that that's differentiated somehow".

What the telescope does: the S50 Pro's second, wide-field camera saves every frame in `MyWorks/MilkyWay_sub` (stacks in `MyWorks/MilkyWay`), named by time only (`20261203-183657.fit`), whatever the target. Its header says what it was shot beside: `WIDECAM = 1`, `OBJECT = M 33`, focal length 6 mm (the main camera: 260 mm, `WIDECAM = 0`). The report from Brett's telescope on 4 Dec: 610 wide-field frames with M 33, 643 with NGC 2182, 2 stacks, one per target.

- **Each wide-field frame goes inside the target it was shot beside**, in a `Wide-field` folder next to the main camera's Day folders, with its own Day numbers: `M 33 - Triangulum Galaxy\Wide-field\M 33 wide-field Day 1\`. The file names are kept. The wide-field stack and its JPG sit loose in `Wide-field`. On the archive the same: `S50P-Starfront\Triangulum Galaxy (M 33)\Wide-field\M 33 wide-field Day 1\`. (Brett's choice: "Inside the target".)
- **Never mixed with the main camera's frames,** and their hours are kept apart: the project list and the Observatory do not count a wide-field frame as a light of its target, and the wide-field Days never push the main camera's Day numbers on.
- **The same on both Seestars** (Brett: "Yes, the same everywhere"): the home Seestar's USB import reads each wide-field frame's header and files it the same way. A frame with no target in its header (a real Milky Way frame) is filed as before. Frames already imported stay where they are: nothing filed is ever moved.
- **Starfront:** the daily scan now reads the header of every `.fit` in the wide-field folders, once (cached). A pull of `MilkyWay` reads any header the scan has not seen yet; a frame whose header can't be read stays on the telescope, said as a problem, rather than be filed in the wrong place. (1.14.1 replaced this: it took 98 minutes on the real link.)
- The AstroLog receipt names each wide-field session apart: `"M 33 - Triangulum Galaxy (wide-field)"`, with `isWideField: true` and `pairedDso`.
- Ledger rows of these frames carry `wideField: true` and `pairedDso`; their `target` stays the telescope's folder (`MilkyWay`), so the Starfront page counts what is home exactly as before.
- New chain WF (8 checks): the scan, the pull (both targets, the stack, a real Milky Way frame, a second night read by the pull), the ledger, the archive, the receipt, the project list and the home import.

Mac / Windows: the same on both.

1195 end-to-end checks (937 engine + 258 panel). On Linux here: engine 931 passed, 4 skipped, the two Mac/PC-only owner lines; panel 258 passed.

## 1.13.1 (2026-12-03): the Starfront pulls land in a Starfront Inbox on P:

Brett: "I want the copy from Rockwood to go to a Starfront Inbox on P: which I can process... and then when done DEL, knowing there is a copy on E:".

- `--move-workbench` now puts the Starfront landing folder at `<new folder>\Starfront Inbox` (on the PC, `P:\Astro\Import\Starfront Inbox`) in place of `Seestar S50 Pro (Starfront)`. The archive is unchanged: Starfront frames are still filed into `E:\Astro Image Data\S50P-Starfront`.
- Emptying the inbox is safe once a project's copies are read back on the archive: a pull decides what is home from the importer's records, not from the files on disk, so nothing is pulled again, and the Day numbers carry on from the records. INSTALL.md says when a folder there may go.
- One check in chain PM3 now expects the new name; a new check in chain CN proves the rest: a project's Day folders deleted from the inbox are not pulled again, and the next night lands in the next Day number.

Mac / Windows: the same on both (the Starfront source is the PC's).

1187 end-to-end checks (929 engine + 258 panel). On Linux here: engine 923 passed, 4 skipped, the two Mac/PC-only owner lines; panel 258 passed.

## 1.13.0 (2026-12-01): a live terminal on the Starfront page, and the pull at sunrise

Brett, pressing Scan now: "I need to see more detail when I click Scan now... there is no visual representation as to what is going on... Can I have a dynamic terminal, that I can see progress". And: "the autopull should happen at sunrise".

**The live terminal**

- **Under the telescope's card on the Starfront page**, a dark box shows what the Starfront job is doing, line by line, as it happens: a scan, a pull, the sunrise pull, File on the archive and check it. Its head says what it is, "running 1 min 15 s · started 13:30", and a bar when the job knows how far it is ("3 of 12 · 25%"). When it ends: "finished · 13:33 · took 3 min", with a green dot (red when it did not end well). It keeps the last job on show until the next one.
- It follows the job wherever it was started: this page, the 20-minute watch at sunrise, or PowerShell with `--console-log`. Every Starfront job writes its output into one log in the state folder (`starfront-pull-panel.log`, a section per job with a header and a footer saying how it ended); the page reads the newest section once a second while a job runs. Past 4 MB the log is renamed `.1` when the next job starts.
- **The scan now says where it is.** It was silent for the minute or two it lists the telescope. Now: "Listing the telescope's files over the tunnel, one folder at a time", then a line per folder ("[3/12] M 1_sub: 219 files (1,204 so far)"), then "[2/5] header of …" for each file header it reads. A pull's listing says the same.
- **Scan now reads "Scanning…" and is off while a scan runs**, so a second press no longer gets "The importer is busy".

**The pull at sunrise**

- Once the night's scan is done, the 20-minute watch starts a pull of everything not home yet, after sunrise at the site, once a night. It runs as its own process (a pull can take hours; the watch runs for ten minutes) and shows in the live terminal.
- A pull that did not end well is tried again an hour after it started, up to three times; then the watch gives up for that night and sends a push ("Press Pull everything"). With nothing on the telescope that is not home, nothing is started.
- `STARFRONT_AUTO_PULL` (true) switches it off when false.
- Five checks in a new chain CN; two more in the panel suite.

Mac / Windows: the Starfront source is the PC's; the job log, `--console-log` and the terminal work on both.

1186 end-to-end checks (928 engine + 258 panel). On Linux here: engine 922 passed, 4 skipped, the two Mac/PC-only owner lines; panel 258 passed. Not tried here: that a pull started by the scheduled watch on Windows keeps running after the watch task ends (watch the terminal at the first sunrise).

## 1.12.3 (2026-12-01): the move's dry run always shows the plan

On the PC, the first `--move-workbench` dry run was refused: "The archive's night check is running (hash)". A dry run only reads, so it has nothing to wait for. It now shows the whole plan whatever else is running, and ends with one line saying what `--apply` must wait for. `--apply` still waits for a Starfront pull or the night check (sweep, inventory, hash) to finish.

- One more check in chain PM3.

Mac / Windows: the same on both.

1179 end-to-end checks (923 engine + 256 panel). On Linux here: engine 917 passed, 4 skipped, the two Mac/PC-only owner lines; panel 256 passed.

## 1.12.2 (2026-11-30): flats are not turned away for their gain; a closer set passed over is said

The first dry run of `--relink-calibration` on Brett's M 1 was right for last night and showed two things about the October night. Its own flats, shot the same morning at the same camera angle, were at gain 0, so they had been skipped for not matching the lights' gain 200. And the command was about to link an older set at another camera angle, which an import would have asked about first. Brett: "Gain, Date are the priority... with other sanity checks", and for flats: use them, with a note.

- **A flat is chosen by date, with filter, focal length, camera angle and age as checks. Its gain no longer turns it away.** When the chosen flats were shot at another gain than the lights, the import says so in one line and links them. Darks and bias must still match the gain.
- **A closer set that was turned away is said.** When darks, bias or flats shot within three days of the night fail a check and an older set is used (or none), the import names them and gives the reason: "40 darks shot on 2026-11-30 are closer to this night than the ones chosen (2026-10-24) and were NOT used: gain gain252 != gain200."
- **`--relink-calibration` never links flats an import would ask about** (another camera angle, or more than 7 days from the night). It names them and leaves them, and it never takes away flats of that kind you linked yourself. Each Day now shows its night's date and any notes.
- Two more checks in chain CG (5).

Mac / Windows: the same on both.

1178 end-to-end checks (922 engine + 256 panel). On Linux here: engine 916 passed, 4 skipped, the two Mac/PC-only owner lines; panel 256 passed.

## 1.12.1 (2026-11-30): the right darks, bias and flats for a night with two gains

Brett imported M 1 from the ASIAir with the darks, bias and flats he had shot that morning on the card, and the folders came back with last month's darks and bias and no flats at all: "This is serious... I NEED to make sure I have the right calibration files."

The night had 6 test frames at gain 200 in front of 213 at gain 252. The importer took a session's gain from its **first frame by name**, and "gain200" sorts before "gain252". So the whole night was matched as gain 200: that morning's gain 252 set was turned away, and the nearest gain 200 set (24 October) was linked instead. Nothing was lost: every calibration frame is backed into the Library whatever is linked, and nothing is ever deleted from the ASIAir.

- **A session's gain is the gain of most of its frames.** With two gains the import says so ("213 at gain252, 6 at gain200"), matches calibration for the larger group, and links none for the few (two gains' darks in one folder would be stacked together).
- **Flats shot on one side of a meridian flip fit the whole night.** A rotation half a circle away from the lights' is the mount having flipped, not the camera having turned; such flats are no longer questioned as "another project's".
- **`--relink-calibration "M 1"`** repairs a night already imported. It shows, per Day folder, what is right for that night, what it would link in and what is linked and wrong (a dry run). With `--apply` it links the right frames in from the Library (the camera need not be plugged in) and takes the wrong ones out of the record, so they are never filed into the archive. It deletes nothing: the wrong files in the Day folder are only extra names for the Library's copies, and it prints the line that moves them to the Trash for you to run.
- Three checks in a new chain CG.

Mac / Windows: the same on both (on Windows the closing lines name the files to move to the Recycle Bin).

1176 end-to-end checks (920 engine + 256 panel). On Linux here: engine 914 passed, 4 skipped, the two Mac/PC-only owner lines; panel 256 passed.

## 1.12.0 (2026-11-30): the PC's frames move to a disk of their own, and stay there

Brett fitted a 2 TB NVMe (P:) to the PC on 30 Nov: "C: is never used for astro data or processing." This release moves the importer's folders there safely, keeps them there, and fixes four faults the move would have walked into.

**Moving**

- **`--move-workbench "P:\Astro\Import"`** shows the whole plan first (a dry run: every folder, where it goes, the files, the size, the room). With `--apply` it copies every import folder (frames, the calibration library, receipts, the mirror, the scope table), with a bar showing the per cent, files, GB, speed and time left. It walks the folders, not the ledger, so masters, finals, the Starfront dark library and `.imported_files` travel too.
- **Every copy is proven.** A file in the ledger must match its fingerprint there; anything else is compared with its original. Modified times are kept. A file that is one file under two names (a calibration frame and its Library copy) is one file under two names again on the new disk.
- An **empty file standing where the ledger expects a frame** (the two 0-byte placeholders left in the PC's library) is not copied and not a failure: it is said, and left where it is.
- **A frame that no longer matches the ledger is not taken across as if it were good.** It is named, nothing is switched, and the same command run again retries; what is already proven is not copied twice.
- Then the ledger is respelled (every row, old spelling kept as `destBefore`; mixed `\` and `/` in old Windows rows are read) and config.json is written with **every** folder in full, your notes and other settings kept, and the old file kept beside it. The ledger is copied to the new disk first.
- **The originals are not touched by the move.** `--move-workbench-hold` is a second, separate step: it reads every new copy a second time, and only then moves each original into a holding folder on its own disk (`C:\_hold\<date>`), with `manifest.csv` saying where each proven copy is. Nothing is deleted; the holding folder is yours to delete. The dark library's originals stay.
- **`--refill-library`** brings back from the archive the calibration frames the ledger says are in the Library and are not (the PC's was emptied by a hand tidy-up on 23 Nov), each checked against its fingerprint. A frame this computer still holds in a Day folder is linked back (no more room taken); the rest come from E:. It never writes over a file, and only reads the archive.

**Staying there**

- An import or a Starfront pull is **refused before anything is copied** when a landing folder or the processing folder is on the system drive (once the move has set the rule), when the import disk is unplugged or another disk has taken its letter (a marker note with an id sits in the import folder), or when the disk has not the room for what is about to be copied plus 5 GB.
- A panel left open while config.json changed says so in red, on every tab, and imports nothing until it is restarted.
- **A config.json that cannot be read no longer quietly becomes "no settings".** One backslash in a hand-typed path was enough to send every folder back to its default on C:. On Windows nothing is imported, pulled or filed until it is put right, and the message says how.
- The folder that holds the ledger and the settings now carries a plain note saying what it is and not to delete it. It stays on C: on purpose: small, no images in it.

**Four faults found in review, each fixed**

- A frame missing from an import folder outside the home folder was passed over by the ship without a word. It is said now.
- Setting a mismatched Starfront copy aside could crash when the copy was on another drive from its destination. It is set aside beside itself.
- A JPEG preview was written beside its FIT's *recorded* folder, which after a move would have brought the old disk's folders back. It goes under the folder as it is set now.
- The unreadable config.json above.

**Smaller**

- **Start Siril** works on the processing disk when one is set (`ASTRO_PROCESSING_DIR`): in a folder named after the archive folder, never in the archive.
- **Restart FITS Importer** (both Desktops) asks the panel to stop first. A panel in the middle of an import says no, and nothing is restarted. On Windows it restarts the camera watcher too.
- `ASTRO_DRIVE_EXCLUDE` may be a list; a drive holding any import folder is never taken for a camera.
- The install check looks at every landing folder (Starfront and the library too), the disk rules, free space and the `Astro sync requests` task.
- 29 checks in four new chains (PM1 to PM4); two more in the panel suite.

Mac / Windows: one command on both. The system-drive rule is Windows' (a Mac's Documents folder is its real workbench, and an unreadable config.json only warns there); everything else is the same.

Not built, and said so: free space in the import preview, and the set-up notes on the panel (the install check shows them).

1173 end-to-end checks (917 engine + 256 panel). On Linux here: engine 911 passed, 4 skipped, the two Mac/PC-only owner lines; panel 256 passed. The Windows installer and its Restart button were changed and could not be run here: check them on the PC.

## 1.11.6 (2026-11-29): To process shows what is on this computer, and "Ready to process now"

Brett, looking at the To process tab after a week of pulls: "To process isn't updating as to what it has on local disk." The list was current. It showed one project, the only one 14 nights old, and it was on the archive only; everything pulled that week was on the PC but folded away under Still capturing, and the only way to move one across was a hand-edited file.

- **Where a project's frames are is a badge on its row**: "on this PC" in green (found on this computer's disk when the list was worked out), "on the archive", "on the Mac". The one on this computer comes first.
- **"Only what's on this PC (4)"**: a tick box beside the scope filter that keeps just the projects whose frames are on this computer now. It is remembered.
- **Still capturing is open**, not folded shut.
- **Ready to process now**: a button on every still-capturing row. It moves the project to To process at once, without waiting out the 14 nights; **Undo** hands it back to the rule. Nothing is copied, moved or deleted: it sets the one hand-set fact (`capture-state.json`) for that project and works the list out again. On the command line: `--capture-state "TARGET|SCOPE|SITE" complete` (or `open`, or `auto`).
- The mark keeps everything else in `capture-state.json` (other projects, an exposure note); a file that cannot be read is left exactly as it is, and said.
- The buttons show on the computer whose own list it is. On the Mac, while it shows the PC's published list, there are none.
- Two checks in a new chain CS; two more in the panel suite.

Mac / Windows: the same on both; each computer marks its own list.

1142 end-to-end checks (888 engine + 254 panel). On Linux here: engine 882 passed, 4 skipped, the two Mac/PC-only owner lines; panel 254 passed.

## 1.11.5 (2026-11-29): pulls just run; the roof, live; two clocks

Brett, six hours ahead of Texas and refused three times in a morning: "I need to know when the roof is open and closed, and a visual as to when it was last checked, something cool and dynamic would be nice. That being said, I just want to get on and copy stuff. The default experience should be to just run. Also a dynamic digital clock as to the time in Rockwood, Texas and here. This needs to be a frictionless experience."

- **Pulls just run.** By default a pull no longer waits for the roof, or for the telescope to have been quiet, and a running pull is not stopped when the roof opens. When the roof is open or a frame was saved lately it says so in one line (the telescope may be working, the pull may be slow) and carries on. Reading changes nothing on the telescope. `STARFRONT_WAIT_FOR_ROOF` (false) brings every wait of 1.11.4 back, with its Pull anyway buttons.
- **The roof, live, at the top of the Starfront page.** OPEN or CLOSED in big letters, for how long and since when (in the site's time and yours); a small observatory whose roof slides open and shut with the real one, under a night or day sky; "checked 3 min ago", counted every second, with a pulse while the reading is fresh. The page reads the roof again by itself when its reading is five minutes old, and **Check now** reads it at once (`--starfront-roof` on the command line).
- **The roof's last 24 hours** as a strip: open, closed, not checked, with the nights at the site under it and the site's hours along it. A change is drawn at the minute the roof moved (the roof file's own date), not at the minute it was read.
- **Two clocks**, ticking: Rockwood, Texas (with day or night and the next sunrise or sunset, in both times) and here, and how far behind Texas is.
- Three checks in a new chain SF11; two more in the panel suite, and the pretend-browser check now also runs the clocks and the page's own roof check.

Mac / Windows: the PC's page, as before. The roof is read on the PC, where the tunnel is; a Mac shows what the PC last read.

1138 end-to-end checks (886 engine + 252 panel). On Linux here: engine 880 passed, 4 skipped, the two Mac/PC-only owner lines; panel 252 passed.

## 1.11.4 (2026-11-29): the roof only has to read closed; Pull anyway; file and check in one go

Brett, refused twice in one morning with the roof closed and a night's frames waiting: "this roof thing is killing me", and then: "on the Starfront page it would be useful to have buttons I can press that will run the code we have just discussed, so if I want to pull then and there I can, roof override button etc."

- **The roof rule.** A pull starts as soon as the roof file reads closed. It no longer waits until the importer has watched it closed for two hours (`STARFRONT_ROOF_CLOSED_HOURS` is 0 now; a number brings the wait back). What says the telescope is idle is its own files: none saved for two hours, which has its own setting, `STARFRONT_QUIET_HOURS` (2).
- **Pull anyway.** When a pull is refused for the roof, or because the telescope saved a frame lately, the Starfront page shows the reason with a **Pull anyway** button beside it. For the roof it switches the roof wait off until midnight; either way that pull does not wait for the telescope to be quiet (`--even-if-busy` on the command line, one run only). Reading changes nothing on the telescope; while it works, the pull is slow.
- **Pull everything is always on the page** once a scan exists, the main button when something is not home.
- **File on the archive and check it now** (`--file-and-check` on the PC): files what is home into the archive, reads every unchecked copy back from E:, and marks what passed, in one go: what the 09:30 and 21:30 copy and the 03:30 night check do by themselves. The page shows the three steps with a bar ("455 of 1,820 copies read back"). A row can turn green only after it.
- **The roof wait is a real button** ("Turn the roof wait off for today" / "Turn the roof wait back on").
- A refused "pull everything" now says why in its closing line and on the page.
- Five checks in a new chain SF10; three more in the panel suite.

Mac / Windows: the PC's, as the rest of Starfront; `--file-and-check` is a PC job (the Mac asks the PC with `--request`, as before).

1133 end-to-end checks (883 engine + 250 panel). On Linux here: engine 877 passed, 4 skipped, the two Mac/PC-only owner lines; panel 250 passed.

## 1.11.3 (2026-11-29): the Starfront page says when it has not counted yet

The morning after the page was installed, with a night's new frames on the telescope, it said "0 not home yet · Everything the last scan saw is home", offered no Pull button, and said of M 31 (pulled on 26 and 27 Nov) "the importer never brought it home". No ship or pull had run on the new version yet, so nothing had been counted file by file, and the page read "not counted" as "nothing".

- **Until the first count the page says so**: "This page has not counted your files yet, so it cannot say what is home or what is safe to delete", in place of the three tiles. A project pulled before reads "Not counted file by file yet"; nothing is called home, checked or safe.
- **Pull everything is offered** in that state: the pull checks the telescope file by file itself and brings whatever is missing.
- **One thing it can still say for certain**: more files on the telescope than were ever home means some are not home ("At least 1,070 files not home yet", with a Pull button).
- A project gone from the telescope reads "1,208 files were pulled; not counted file by file yet", never "never brought it home", until the count exists.
- **The status line follows an alarm**, raised or cleared, within seconds. After `--rebuild-verify --apply` it kept saying "lost history" until the next import, because it was only worked out again when the ledger changed.
- One more check in chain SF9 (13) and two in the panel suite.

Mac / Windows: the same code on both; the page shows on the PC.

1125 end-to-end checks (878 engine + 247 panel). On Linux here: engine 872 passed, 4 skipped, the two Mac/PC-only owner lines; panel 247 passed.

## 1.11.2 (2026-11-28): the archive's records rebuilt after `_verify` was deleted

On 27 Nov the archive's `_verify` folder was deleted by hand, for good (not moved, so there was nothing to rejoin). No image was in it and both computers' ledgers are their own, so nothing was lost; the importer began an empty one and raised its alarm. Most of it comes back by itself: each computer's snapshot and receipts at its next ship, the inventory and the project list at the PC's nightly. One part does not: the ship logs. The PC's night check reads only what a ship log calls shipped, so a copy filed before the folder went, and not yet read back, would have waited for the night check for ever.

- **`--rebuild-verify`** looks, from this computer's own ledger, at every copy it filed on the archive, and says how many are in no record there now. It is a dry run: nothing is written.
- **`--rebuild-verify --apply`** writes those copies again into this computer's own ship log (marked `requeued`), puts its snapshot and receipts back, and clears the lost-history alarm. The PC's night check then reads each copy from the archive and passes it only when its bytes match the ledger, as after any ship; the ship after that marks them checked. The rebuild itself proves nothing and stamps nothing.
- **`--all`** with it also queues the copies that were checked before, so the archive's own checked list is whole again (the night check then reads every one of them once more).
- A copy that is not at its recorded place, or has another size, is named and never queued. Nothing on the archive is touched. While a ship is running it writes nothing and says to try again. Running it twice queues nothing twice.
- Run it once on each computer: each rebuilds only its own (rule 6).
- Nine checks in a new chain RV.

Mac / Windows: the same command on both; each computer queues its own copies, and the PC's night check does the reading.

1122 end-to-end checks (877 engine + 245 panel). On Linux here: engine 871 passed, 4 skipped, the two Mac/PC-only owner lines; panel 245 passed.

## 1.11.1 (2026-11-28): the Starfront page, after its review

Before installing the page Brett asked for it to be checked: "make sure this thing works, is accurate and looks great". Three reviews (does it work, is it right, how does it look) used the page against pretend telescopes and found real faults. All fixed here.

- **"Safe to delete" is now only said when it is true today.** It needs every file the last look saw on the Seestar to be home (matched one by one: path, size and the camera's time, never one count against another), every copy read back on the archive, no copy that failed its check, your own telescope at the address, and a look that is still fresh: under an hour old, or taken in the site's daylight with the sun up ever since. After a night the page says "Scan again before deleting" with the button to do it. In 1.11.0 a project read Safe on yesterday's scan while last night's frames sat only on the telescope.
- **Deleting part of a project in the Seestar app no longer confuses it.** What is left is compared with what is home, so a thinned project is still safe and needs no pull, and one new sub reads "1 file not home yet".
- **Frames deleted before they came home stay said**, on the project and at the top of the page, until you have seen them (1.11.0 lost the warning at the next scan).
- **The second read on its own** ("Read again from the telescope", `--rehash-only`) now updates the page's counts; a night's stack JPG counts as a file to bring home; one bad copy no longer blocks a project for ever once its fresh copy is proven.
- **`STARFRONT_SAFE_NEEDS_SOURCE_CHECK`** in config.json (default false): true makes Safe wait for the second read from the telescope as well. Without it, Safe says under it "not read a second time from the telescope".
- **The page scrolls** (on a wide screen 1.11.0 cut it off at the window's edge with no way down).
- **Stop and Pull everything always take the click.** The live box was redrawn every second, under the mouse; now only its bar and numbers change. A second click while the first is on its way does nothing; while a pull runs the other buttons are put away.
- **A pull that died no longer reads as running for ever.** The live file is touched every 15 seconds; one not touched for five minutes is a pull that ended, and the page says so.
- **Every button answers where you can see it** (a message at the bottom of the window), and a scan started here reports its result here, a failed one too.
- **Looks:** colour blocks for each project's state (green safe, amber wait, red not home), three tiles that count them, bars you can see, text that passes contrast in light and dark, a moving stripe while a stage has no count, one main button at a time, and a layout that stacks on a narrow window. Plain words: "connection drops", "read back", "Pull even if the roof is open (today only)".
- Pull everything with no scan yet says to press Scan now.
- Chain SF9 is now 12 checks; the panel's Starfront page block is 12, one of them driving the page's own script with a pretend browser for 28 seconds of a pull.

Known, not in this release: when a copy that failed the check against the telescope had already been filed on the archive, the fresh copy fetched afterwards is not filed (nothing on the archive is ever overwritten). The project stays "look first", never Safe.

Mac / Windows: the PC's page, as before; the same code on both.

1113 end-to-end checks (868 engine + 245 panel). On Linux here: engine 862 passed, 4 skipped, the two Mac/PC-only owner lines; panel 245 passed.

## 1.11.0 (2026-11-28): the Starfront page

Brett: "does the FITS importer web page give me indication as to what's going on?", then "can we plan and agree what a sixth page could look like dedicated to Starfront, the data on the Seestar, what's pulled, what's not?" Planned and agreed first; he chose buttons from the start.

- **A sixth tab, Starfront.** The tunnel, the roof (and Ignore the roof today), the Seestar's storage as a bar, and what changed since the last scan. The pull running now: a progress bar, the project and its place in the run, files and GB done, the speed, the time left, the link drops, and **Stop**. Every project: on the Seestar, home on C:, on the archive and checked there, and what to do (Pull, Pull N more, new frames since the pull, waiting for the ship or the night check, **Safe to delete in the Seestar app**, or look first after a mismatch), with Pull and **Check against the telescope** buttons. The last ten pulls. The remembered telescope. Nothing on the page deletes anything.
- **The buttons start the importer as its own process** (its output in `starfront-pull-panel.log`), so a panel restart never stops a pull; one pull at a time, whoever started it. **Stop** is a flag file the pull reads every second: it stops after the files on their way and keeps everything. Only a Stop pressed after the pull began counts, so the flag is never deleted and an old one never stops a later pull.
- **Every pull keeps a live file** (`starfront-pull-live.json`): the stage (listing, copying, checking, filing into the archive), counts, speeds and time left. The minute of listing the telescope at a project's start now says so and counts the files found, on the screen too.
- **Each ship and each pull count the Starfront files** per project (home, checked against the telescope, filed, checked on the archive) into `starfront-status.json`, and keep a list of every Starfront file home (`starfront-home-index.json`).
- **Fixed: the scan's "was it home?" for files deleted on the telescope** is now exact, file by file, from that list. On 28 Nov it said only 1 of Rosette's 353 files had been brought home: it had compared the last pull's count (a re-run after Brett had thinned the project counted only what was left) with the scan before. Without the list (before the first ship of 1.11.0) a smaller count is no longer called a loss.
- The Observatory's Starfront card no longer says pulls come later.
- Eight checks in a new chain SF9; SF6 updated; nine Starfront-page checks in the panel suite.

Mac / Windows: the page shows on the PC, where the Starfront pull runs; a Mac shows no Starfront tab unless its config names the share.

1105 end-to-end checks (864 engine + 241 panel). On Linux here: engine 858 passed, 4 skipped, the two Mac/PC-only owner lines; panel 241 passed.

## 1.10.9 (2026-11-27): the second read of the telescope can wait

Watching M 31's 1,204 files being read again from the telescope after the copy, Brett asked: "do we have to do this? Is there not a better, more efficient way?" The second read proves the telescope's bytes are the copy's, the proof a clear would need; but nothing deletes from the Starfront telescope yet (Brett clears it in the Seestar app after the archive's check), every copy is already checked twice on the PC, and the link is WireGuard, which checks every packet. It doubled every pull's traffic.

- **`STARFRONT_SOURCE_CHECK`** in config.json: `now` (the default, as before) or `later`. **`--source-check-later`** does the same for one pull. With it, a pull copies, checks every copy twice on the PC, ships, and says "Source check left for later"; the statistics say so, and the project reads "pulled; source check still to do".
- **`--starfront-pull "PROJECT" --rehash-only`** does the check when you want it, as before. A later pull without the setting does the check it skipped.
- Any other value keeps the check in the pull.
- Three checks in a new chain SF8.

Mac / Windows: the PC's, as before.

1089 end-to-end checks (856 engine + 233 panel). On Linux here: engine 850 passed, 4 skipped, the two Mac/PC-only owner lines; panel 233 passed.

## 1.10.8 (2026-11-26): the roof share signs in by itself, and "ignore the roof today"

The same afternoon: the first pull of six new projects was refused twice. First the roof share answered "the user name or password is incorrect": Windows had tried Brett's own account, and the guest session had to be opened by hand. Then the roof file still read open after dawn in Texas, with the telescope stopped hours before; Brett wanted to pull before leaving the house, and the way round it was a pretend roof file.

- **The roof share signs in as guest by itself,** as the telescope's share has since 1.10.3: when it refuses this account, the importer opens the guest session and reads the roof again.
- **`--starfront-ignore-roof`** lets pulls go ahead whatever the roof file says, until midnight on the PC, and then ends by itself; `--starfront-ignore-roof off` ends it at once. While it is on, a pull says so at its start, a roof that opens during a pull does not stop it, and the pull's statistics keep `roofOverride`. The telescope's own files still decide: a frame saved in the last two hours still refuses a pull. Scans and the watch's roof alerts never look at it.
- Four checks in a new chain SF7.

Mac / Windows: the PC's, as before.

1086 end-to-end checks (853 engine + 233 panel). On Linux here: engine 844 passed, 4 skipped, the five Mac/PC-only lines as before; panel 233 passed.

## 1.10.7 (2026-11-26): the scan says what changed on the telescope first, and a stack's JPG comes home with it

On 25 Nov the Seestar moved back to its own address, now reserved for it. Brett had deleted M 42, M 45 and the California Nebula in the Seestar app, so the scan found none of the files it knew and refused, with only "this is not the telescope the importer knows" to go on. Brett: "make sure the script is curious and firstly asks what's on it, and then comes back to me with fact, as it's possible I do things directly via the Seestar app."

- **Every scan first says what changed since the last one,** before it judges anything: each project deleted on the telescope, its .fit files and stack JPGs, and whether the importer had brought it home ("all of it was home: the importer brought 1,951 .fit files home on 2026-11-16", or "never pulled through the importer", as a warning); subs gone from a project that is still there; new projects; and how many projects and how much free space are there now. A stack the Seestar re-saves under a new name as it grows is not counted as a loss. The report is kept in the scan file (`changes`).
- **A telescope emptied in the app is told apart from a stranger in plain words.** When the device has the same storage size and dark library but none of the last scan's files, the scan says that is what your telescope looks like after its projects were deleted in the Seestar app, that an empty Seestar of the same model looks the same, and to run `--starfront-accept-device` if you deleted them. It still counts nothing and changes nothing until you say so. A telescope whose dark library holds files is known by them, as before, and carries on.
- **A stack's JPG comes home with it** (Brett: "I don't care about the JPGs, only the FITs, but I do care about the JPG of the stacked image from the night"). It gets its own ledger row (kind `stack-jpg`, as the home Seestar import writes one), is read again from the telescope like every other file, and ships beside its stack. A sub's JPG and a thumbnail still stay on the telescope. The dry run lists it on its own line.
- Eight checks in a new chain SF6.

Mac / Windows: the scan and the pull are the PC's, as before.

1082 end-to-end checks (849 engine + 233 panel). On Linux here: engine 840 passed, 4 skipped, the five Mac/PC-only lines as before; panel 233 passed.

## 1.10.6 (2026-11-17): a pull at any hour, while the roof is closed and the telescope is quiet

The first real pull came home on 16 Nov: the California Nebula, 1,951 files, 32.79 GB, 6.3 MB/s, every file proven against the telescope and re-checked on the archive. The next morning a pull was refused because it was night in Texas, although the roof had been closed for three days. Brett: the roof is what matters.

- **A pull may run at any hour.** The rule is now: the roof has been closed for two hours, at any time of day. The "only in Texas daytime" rule is off; `STARFRONT_DAYTIME_ONLY` set to true brings it back, with the stop at nightfall.
- **A second witness: the telescope's own files.** With the daytime rule gone, the roof file would be the only sign that the telescope is idle. So a pull is also refused when the newest file on the telescope was saved less than two hours ago: "the telescope saved a frame 12 minutes ago, so it is working or has only just stopped". The dry run and the source check follow the same rule.
- **A running pull still stops when the roof opens** (it reads the roof file every twenty minutes), after the file it is on, and carries on at the next run. Nightfall alone no longer stops it.
- Three more checks in chain SF.

Mac / Windows: the pull is the PC's, as before. On a Mac the Starfront commands say so and exit.

1074 end-to-end checks (841 engine + 233 panel). On Linux here: engine 832 passed, 4 skipped, the five Mac/PC-only lines as before; panel 233 passed.

## 1.10.5 (2026-11-16): every Starfront project in one go, a live bar, and a pull that stops when night falls

Brett, after the first dry run passed: "I want to pull it all down... not just M42". Three projects come to about 65 GB, some eleven hours with the proof read, and Texas daytime in November is ten and a half. Until now "daytime, roof closed" was checked only when a pull started.

- **`--starfront-pull all`** pulls every project of the last scan that has saved subs, one after the other, the smallest first, so the most projects are safe soonest. Each goes through its own guards, copies, proof read, receipt and ship, exactly as a single pull does. A project already home costs one listing. The series stops at the first project that does not come through clean (refused, stopped part way, or a file to look at), and ends with one line per project, the total, and one push. `--dry-run` and `--rehash-only` work with it. A folder of stacks with no subs is left out and named.
- **A running pull stops itself when night falls at the site, or when the roof opens.** Once a minute it works out where the sun is in Texas; every twenty minutes it reads the roof file, as the watch does. When either says stop, the file in flight finishes, no new one starts, the ledger is saved and the pull says why. The second read of the source stops the same way. Run it again in Texas daytime and it carries on from where it stopped. A roof file that cannot be read part way stops nothing.
- **A live bar while it copies** (Brett: "have you remembered to add the visual copying so I know what's what?"). On the screen, one line is rewritten every second: `Copying [███░░░░░░░] 11% · 120 of 865 files · 1.90 GB of 17.24 GB · 3.3 MB/s · about 1 h 17 min left`. The bar follows the bytes on their way, so it moves while a big file is still coming. The once-a-minute lines stay above it as a history, and the bar is wiped before any other line is printed. It shows only on a screen, never in a file or a log. The second read of the source has its own bar.
- The statistics of a pull that stopped for the hour or the roof say so in a row of their own, and no longer read as if the link had failed.
- Eleven more checks in chain SF.

Mac / Windows: the pull is the PC's, as before. On a Mac the Starfront commands say so and exit.

1071 end-to-end checks (838 engine + 233 panel). On Linux here: engine 829 passed, 4 skipped, the five Mac/PC-only lines as before; panel 233 passed.

## 1.10.4 (2026-11-16): the roof file where Starfront keeps it, and statistics for every pull

The first dry run of a pull on the PC was refused: "the roof could not be read". The importer looked for a roof file directly inside the share's `roof` folder, and Starfront keeps one folder per building there, each with its own `RoofStatusFile.txt`. And Brett asked that a pull always shows the statistics of its file copy.

- **The roof file is this building's own.** It is `roof\building-15\RoofStatusFile.txt`. The share holds every building's roof, so another building's file is never read in place of ours: with building folders there and none for building 15, the roof counts as unreadable and a pull is refused. `STARFRONT_BUILDING` (default 15) names the building; `STARFRONT_ROOF_FILE` still overrides everything.
- **The roof file's own date counts.** Starfront writes the file when the roof moves, so when its text carries no time, the date the file was last written is "closed since". A first look at a roof that closed two days ago now counts as closed for two days, not for zero hours. A time written in the text is still preferred, and month-first dates with AM or PM are read too.
- **Progress while a pull copies.** One line a minute: files and gigabytes done, the speed over the last minute and since the start, the time left at that speed, and how often the link dropped. The second read of the source has its own lines.
- **Statistics at the end of every pull,** the last thing on the screen before the closing line: what was copied and how long it took, the average speed with the fastest and slowest minute, how many files copied at once, what was already home, that every copy was read back twice, the source check (files, time, speed, all matched or not), link drops, problems, the dark library, and the whole run with its start and finish. A pull that stops part way still prints them. `--rehash-only` prints the source check's alone.
- **The statistics are kept**: one row per pull in `starfront-pulls.jsonl` in the state folder, and on the project in `starfront-status.json` (`pullStats`). A dry run uses the last timed pull to say how long the copy and the source check would take.
- **One unit for sizes.** The pull's lines count a gigabyte as the scan does (1,000,000,000 bytes), so a project reads "17.24 GB" in the scan, the dry run and the statistics alike.
- Sixteen more checks in chain SF. One older check changed on purpose: the proof that the Starfront code writes nothing on a share now also allows the statistics log in the state folder.

Mac / Windows: the pull is the PC's, as before. On a Mac the Starfront commands say so and exit.

1060 end-to-end checks (827 engine + 233 panel). On Linux here: engine 818 passed, 4 skipped, the five Mac/PC-only lines as before; panel 233 passed.

## 1.10.3 (2026-11-16): the Starfront pull, and a telescope-identity check

The first real scan of Brett's hosted Seestar (and a scare: its network address had changed, and the old address now answers as a different owner's empty Seestar) drove this release.

- **It checks the device is your telescope.** The scan remembers a fingerprint of the Seestar (its dark library and its storage size) and refuses to count, copy or clear anything if the device at the address is not the one it knows. It stops, says so, raises an alarm (the status line, a notification, a push) and changes nothing. `--starfront-accept-device` is the way to tell it a telescope was genuinely replaced. This is exactly the situation of 16 Nov, when the old address silently became a stranger's scope.
- **`--starfront-pull PROJECT`** brings one project's frames home to the PC. It copies the FITS only, each file verified as it copies and read back once on this computer, then every file read again from the telescope to prove the copy, before a receipt, a ship to the archive and a push. A dry run (`--dry-run`) shows what it would do and changes nothing; `--rehash-only` runs the telescope re-read alone. Nothing is ever deleted, renamed or written on the telescope: the clear is a later phase. It refuses unless the device matches, the tunnel is up, the roof has been closed two hours, it is Texas daytime, no pause flag is set and the import lock is free.
- **The scan runs once a day, not every two hours** (Brett, 16 Nov), at the first check after the roof closes for the night, or at Texas dawn. The twenty-minute watch still runs and still sends the "roof open but the Seestar is quiet" push. The two-hourly task is gone; the installer removes it.
- **Smaller things:** a stacks-only folder shows as "stacks only", not a project at 0 of 20 hours; "mixed settings" now says what is mixed; the importer signs in to the Seestar's share as guest by itself; the dark library is copied home and can never be deleted by anything; a new workbench folder, "Seestar S50 Pro (Starfront)", and the archive root "S50P-Starfront" keep the hosted scope's frames apart from the home S50 Pro's.
- Chain SF in the engine suite grew from 49 to 115 checks, including a source-level proof that nothing in the Starfront code can write to or delete from the telescope.

Mac / Windows: the pull and the daily scan are the PC's, as the scan is. On a Mac the Starfront commands say so and exit.

Not in this release: the clear (deleting a verified project from the telescope), the Observatory's Pull button and its phase-2 card, and the morning digest. These wait for Brett's first confirmed pull.

1044 end-to-end checks (811 engine + 233 panel). On Linux here: engine 802 passed, 4 skipped, the five Mac/PC-only lines as before; panel 233 passed.

## 1.10.2 (2026-11-16): "only on the Mac" is said only of frames that are on the Mac

On Brett's Mac the line at the top read "421 frames only on the Mac" after everything had shipped and been checked. None of the 421 was on the Mac: 376 light frames and 45 stacks that the importer had once copied, verified and cleared from a Seestar, and that were later moved or deleted by hand without ever being recorded on the archive. The ledger never forgets a row, so the line kept counting them as if they sat on the Mac at risk.

- **The count is split.** A frame is "only on the Mac" ("only on this PC") when its copy is on this computer, or when the importer can't look for it. A frame whose copy is no longer here, with no checked copy on the archive, is counted apart: "Everything on the Mac is safe · 421 frames in the ledger not found here or on the archive", or "12 frames only on the Mac · 421 frames in the ledger not found here or on the archive".
- **It never guesses "gone".** A copy counts as not found only when its folder is there without the file, or when its folder has gone from an import folder that is itself there. An import folder that is missing or empty (a disk not connected), a row with no path, a folder that would not answer: all of those stay "only on this computer", as before.
- `--status --json` and the panel's status gain `notFound` when there are any (nothing changes when there are none); the panel's line has a tooltip of its own for it; the Observatory's status line stays quiet for them and names them beside the date.
- The ship's closing figure ("Frames cleared from a camera and not yet verified on the archive") is unchanged: it counts both kinds, as its words say.
- Three more GD checks in the engine suite and two in the panel suite.

Mac / Windows: the same on both.

978 end-to-end checks (745 engine + 233 panel). On Linux here: engine 736 passed, 4 skipped, the five Mac/PC-only lines as before; panel 233 passed.

## 1.10.1 (2026-11-16): three guards, after the archive's records folder was moved

What happened. On 31 Oct the archive's `_verify` folder was moved into a tidy-up folder by hand. `_verify` is the importer's memory on the archive: each computer's ship log, the PC's proof of which copies it has re-checked, and each computer's record for the other to read. The importer found none and started an empty one without a word. For sixteen days the PC's nightly job failed at its project list and nobody was told; the Observatory on the PC stood at 31 Oct. Separately, the Mac's twice-daily ship had sat installed but not loaded since 11 Oct, behind a green install check, so frames reached the archive only through the panel's ship after an import. No frame was lost by either. Found on 16 Nov by a check of both computers.

- **A note in `_verify`.** The PC leaves `READ ME - do not move this folder.txt` there: what the folder is, that it must stay exactly where it is, and what to do if it has been moved. Made once, by the PC only, never rewritten.
- **Lost history is an alarm.** Each computer remembers how big its own logs on the archive were (its ship log; on the PC the sweep's `verified.jsonl` too), in `archive-watch.json` in its state folder. Those files only ever grow, so smaller or gone means `_verify` was moved, renamed or replaced. The ship looks (both computers), and the PC's five-minute tick and its nightly. An archive that simply isn't reachable is never an alarm. While it stands: the status line leads with "Check the archive: its records folder (_verify) has lost history" in the panel's header, `--status` and the Observatory's status line (amber, never "safe"); a notification and a push (when `NOTIFY_PUSH_URL` is set), said again once a day; the install check prints it in full. It clears by itself when the folder is back. Nothing is refused: a ship carries on. A dry run says it and keeps nothing.
- **A failed nightly is an alarm.** `_verify\pc\nightly-status.json` gains `failedRuns` (how many runs in a row) and each failed step's own words (`why`). A failure, other than "another job was running", raises "Check the PC's nightly job: it failed at projects (3 runs in a row)" the same way; a clean night clears it.
- **Is the Mac's ship really loaded.** The install check asks launchd whether the camera watcher and the twice-daily ship are loaded; a job that is installed but not loaded is a FAIL with the line that loads it (skipped for the ship while the desktop app is in charge). The Mac installer no longer trusts `launchctl load`'s exit code (it prints "Load failed" and still exits 0): after each load it asks launchd whether the job is there, tries `bootstrap` once, and reports launchctl's own words as a problem.
- **Why the Mac's ship would not load, found the same day.** macOS said: "Refusing to execute/trust quarantined program/file". The ship's file in `~/Library/LaunchAgents` carried the quarantine flag that downloads get, and launchd will not load such a file. The installer now clears the flag from both of its files before loading them, and when a job is not loaded for this reason the install check says so and gives the one line that clears it.
- **Joining the two `_verify` folders: `--rejoin-verify FOLDER`** (on the PC). Since 31 Oct there are two: the one that was moved aside, with the history to that day, and the one the importer began, with everything since. The command makes the live one whole: each log that is only ever added to (`shipped*.jsonl`, `verified.jsonl`, `problems.jsonl`, `quarantine.jsonl`) becomes the old rows, then the live rows; a file only the old folder has comes back under its own name; a file both have stays as the live one; temp files, locks and old inventory listings stay behind. A dry run unless `--apply`. The old folder is only ever read. Each joined log as it stood is kept, with a manifest, in `_verify\pc\rejoin-<stamp>`. It runs under the archive's ship lock and the PC's job locks, and refuses while a ship or a sweep is running. Run again, it finds nothing to do. Afterwards the Mac's next ship marks the frames whose proof was in the moved folder (414 on Brett's Mac).
- **The Windows installer started from a PowerShell 7 window.** There `Get-FileHash` is "not recognized" (Windows PowerShell inherits PowerShell 7's module path), so on 16 Nov the installer took both contract files for edited ones, kept them and left the new copies beside them as `.new`. It now works the hash out through .NET, says so when a hash can't be worked out instead of guessing, removes a stale `.new` beside an up-to-date file, and `Install on Windows.cmd` clears the inherited module path first. Double-clicking the installer, as before, was never affected.
- **The panel:** a job started in the instant after the last one said "idle" (its lock not yet let go) no longer gets "The importer is busy (idle)"; it starts. Found by the panel suite on 16 Nov.
- Chain GD in the engine suite (27 checks: 31 Oct replayed on a simulated archive for the Mac's ship and the PC's nightly, the note, the day-later repeat, the agents, the quarantine flag, and the join byte for byte) and three GD checks in the panel suite.

Mac / Windows: the alarm and the status line are the same on both. The note, the nightly alarm and `--rejoin-verify` are the PC's (the Mac may not write in `_verify` itself, and the nightly is the PC's job). The loaded check is the Mac's; the Windows install check already asks Task Scheduler for its tasks.

973 end-to-end checks (742 engine + 231 panel). On Linux here: engine 733 passed, 4 skipped, the five Mac/PC-only lines as before; panel 231 passed.

## 1.10.0 (2026-11-06): the Starfront source, phase 1 (read only)

Brett's hosted Seestar S50 Pro at Starfront Observatories (Texas) joins the importer. Phase 1 looks and counts: nothing is downloaded, nothing on that Seestar is written or deleted, and the ledger is never touched. The pull (phase 2) and the clear (phase 3) are built after the first real scan has been read.

- **`--starfront-scan`** (the PC, every 2 hours as the task "Astro Starfront scan"): brings the WireGuard tunnel up when it is down (`on-demand`), lists the Seestar's `EMMC Images` share one folder at a time (`os.scandir` only, so a night's listing is a handful of round trips) and counts integration hours per project from the file names alone, with one header read per project per night to check the clock, the site and the pointing. It prints one line per project ("M 42: 7.5 of 20 h (38%), 900 subs, 3 nights; ready in about 6 nights"), the storage line (used, free, GB a night, full in N nights) and the file-name stamp beside DATE-OBS. A listing that fails leaves the caches exactly as they were.
- **`--starfront-watch`** (every 20 minutes, "Astro Starfront watch"): by day at the site it exits before the tunnel is touched; at night it reads the roof file from the observatory's share and, with the roof open, the sky dark and no new sub for 90 minutes, sends one push per night ("B15 open but no new subs since 21:00").
- **`--starfront-target "M 45" 12`** sets a project's target hours (default 20); 0 removes it.
- **Pushes** go to an ntfy topic (`NOTIFY_PUSH_URL` in config.json): a project reaching its target, the tunnel down for 12 hours and its recovery, the silent night. No topic, no push.
- **The record** gains a `starfront` section (projects with hours against target, ETA, status and flags; nights; storage; tunnel; roof; dark library) and a unit card "S50 Pro · Starfront" after the home S50 Pro's, all additive; a record from before the first scan is byte for byte as before. **The page** shows the card, a Starfront view under Explore (hours against target, cumulative hours over nights, nights at the site, storage on the scope, tunnel and roof) and the project's detail one tap down. **The panel** shows a Starfront card with a Scan now button.
- **The contract**: the `S50P-STARFRONT` scope is switched on, with its own archive root `S50P-Starfront`, the camera name `ZWO Seestar S50 Pro (Starfront)`, the time zone America/Chicago and the colour orange. The installer replaces an unedited `scopes.json`.
- Settings: the `STARFRONT_*` keys and `NOTIFY_PUSH_URL` (PARITY.md). Flags in the state folder: `starfront-pause`, `starfront-vpn-hold`. The Windows installer registers the two tasks with limited rights (so the tunnel service must be set to start by itself, once, as administrator); `selftest.py` lists them and checks that the site's time zone loads (`py -3 -m pip install --user tzdata`, once).
- 16 Nov: NGC 7331 (the Deer Lick Galaxy in Pegasus, also C 30) added to the target list on Brett's word; the Mac's `--targets-draft` had 19 frames under that name. 130 targets.
- Chain SF in the engine suite (49 checks: the listing from a simulated share, the caches, hours and ETA, the clock check, the tunnel's four answers, the roof, the silent night, the pushes, the record, the contract, the installer) and the SF block in the panel suite (12).

Mac / Windows: PC-only by design. The hosted scope is reached over the PC's tunnel, and phase 2's proof that a pulled frame is on disk (an unbuffered re-read) exists only on Windows; on a Mac the three commands say so and exit, and the Mac sees the Starfront card through the PC's published record. Rollout: install on the PC, run the first scan by hand and read its lines (the file-name format, the stamp against DATE-OBS, the headers, free space, the roof file) before phase 2 is built.

943 end-to-end checks (715 engine + 228 panel). On Linux here: engine 706 passed, 4 skipped, the five Mac/PC-only lines as before; panel 228 passed.

## 1.9.0 (2026-10-29): scope first (Observatory UX plan, phase 2)

Brett, 29 Oct: "I need the new design in there now." Phase 2 of his plan rebuilds the Observatory around the telescope: scope first, then project, then detail. The first screen answers "what is each scope doing, and what's ready?" without scrolling, on the desktop and at phone width.

- **One status line** at the top, always there: "Everything's safe · records up to Fri 16 Oct" in quiet text, or amber when frames are only on this computer, files are still waiting on a camera ("87 files waiting on the ASIAir, last scan Fri 16 Oct"), the record shown is over 24 hours old, or the safety facts couldn't be read. The rest of the old header moved to the Archive view.
- **One card per active scope**, in a fixed order: the ZWO camera (one card for both Askars, saying "on the FRA400" or "last on the FRA400"), the S50 Pro, the S30 Pro, then any other scope out in the last 30 nights. Each card: the current project with hours and nights (a second one smaller beneath), a 30-night activity strip in the scope's colour, one next step in words ("Still capturing · ready from Sat 31 Oct", "Next step: collect the lights (3 nights, 650 frames)", "Darks or flats missing" first when that is so), "{n} more ready to process", and a calm Done note when a picture was finished since the scope's last night out. Resting scopes fold into one row.
- **Under the cards:** "Ready to process: n datasets · hours ›", Recent nights as a three-night strip that expands into the full ledger, and "This month: n projects moved forward · n finished".
- **Tap a card** for the scope's projects (its current ones, then Ready / Finish it / Done rows, its Imaging nights, and "Also on disk: 59.9 h on the S30" when other scopes hold the object). **Tap a project** for its detail: "ZWO › Stephan's Quintet", the summary first, then integration by filter, hours per night, frames and calibration, the sessions table, the other scopes' data and the file paths one tap further; "Open files" goes to the panel's Archive view.
- **Nothing lost:** every earlier view is one tap away under **Explore** (Ready to process, Imaging nights, What each scope captured, Sky, Footprints, Coverage, Equipment, Data checks, Archive, Pipeline, Targets). Find opens any project; one Filter control; the build time (UK time) and the "importer answering" dot sit in the footer. Brief transitions between layers, instant with reduced motion; one, two or three cards across by the page's own width.
- **The panel:** the Dashboard tab is now **Ledger** (verdicts, discards, events); Space on this computer shows in the page's Data checks instead. The Observatory opens in its own browser tab as well as in the panel.
- **The record** gains `units[]`, `nextAction`, `thisMonth`, `recordsUpTo`, `status`, `space` and `pendingImport.scope` (all additive; the iPhone app keeps reading it). The scope order in `contract/scopes.json` is now the card order: FRA400, 107PHQ, S50 Pro, S30 Pro, S30, S50, so legends, charts and cards agree.
- Measured here: the landing paints in under 0.2 s; at 390 × 844 the status line and three cards fit the first screen (the page is 1,543 px tall, against 11,796 before); 1,092 px on the desktop (6,355 before). Screenshots at phone, iPad and desktop widths in `docs/ux-observatory-25oct/built/`.
- Chain P2 in the engine suite, P2 panel and page blocks in the panel suite.
- 1 Nov, after the Mac install: a browser that closes the connection while the 390 KB page is on its way (a reload mid-page) no longer prints two tracebacks in the panel's log; the handler lets the client go quietly. A test-only fix for the PC: node programs run from a file, not the command line (Windows caps it at 32 KB).

Mac / Windows: the same on both. After updating: install as before on each computer, press Refresh now, and the new page is there; the PC's 03:30 build and the phone copy carry the new fields. Phase 3 (pictures on the cards, goals, park, the list behind "This month") waits for a week or two of use and Brett's notes.

882 end-to-end checks (666 engine + 216 panel). On Linux here: engine 657 passed, 4 skipped, the five Mac/PC-only lines as before; panel 216 passed.

## 1.8.0 (2026-10-25): honest numbers (Observatory UX plan, phase 1)

Brett's Observatory UX plan v2 of 25 Oct (`docs/ux-observatory-25oct/`, with the iPhone brief and the step-1 report) rebuilds the Observatory around the telescope: scope first, then project, then detail. Phase 1 fixes the numbers first, because the counts drive the overwhelm: 89 "ready" datasets included finished pictures the page could not match and test snaps of a few minutes.

- **Finished pictures matched properly.** A picture in `Final Astro Images` now matches its object by catalogue code OR any name the target table knows ("Black Eye", "M 64", "M64"), and its scope from a rig tag in the name, then the per-scope folder, then the root. A picture that could be either Askar marks neither and is listed in Data checks ("Pictures that could be either Askar"); every picture that matches nothing is listed with why ("Finished pictures that match nothing"). A done dataset with nights newer than its picture stays done and says "new frames since …".
- **Nothing slips back.** When the finals folder or the archive's inventory can't be read during a rebuild, done and in-progress datasets keep the previous build's state, and Data checks says so.
- **Samples set aside.** Under 30 minutes of integration with no master and no final is a sample: outside every count and queue, in a closed Samples group in the Pipeline and Targets views and the panel's To process tab. `ASTRO_SAMPLE_MINUTES` in config.json changes the cut-off (0 switches it off).
- **One order for every list.** The Observatory's queue, its Pipeline, the Targets view, "Projects that moved lately" and the panel's To process tab all sort the same way: most recent capture first, ready items newest ready first, ties by hours. Each ready dataset carries the date it became ready and a reason in words ("ready since Fri 16 Oct · 29.4 h on the FRA400"). A test proves the engine, the page and the panel agree.
- **Words and formats** (plan §9.1): minutes under an hour ("45 min"), one decimal from an hour ("3.2 h"), dates "Fri 16 Oct"; the rule line "Ready: nothing new for 14 days, or closed by you. Samples under 30 minutes are set aside." in Data checks.
- **Config:** `ASTRO_SAMPLE_MINUTES` (30) and `ASTRO_ACTIVE_WINDOW_NIGHTS` (30, reported only until phase 2) beside `ASTRO_QUIET_PERIOD_DAYS` (14; it stays calendar days). `--projects` ends with a per-state count line.
- **The target table:** Middle Heart (LDN 1373) and Fish on a Platter (Barnard 144) get their type and constellation; the fourteen bare "Nebula" types become one spelling per kind (`docs/ux-observatory-25oct/PHASE1-CONTRACT-CHANGES.md` lists every change and 19 suggested fills left for Brett).
- Decided with Brett on 25 Oct: sites and time zones are deferred (no frame says which unit took it); states come from files, so there is no hand "processed" mark; the Dashboard tab becomes Ledger and the hand-set facts (park, goals, open/complete) get one panel endpoint in phase 2.
- Chain HN in both suites (18 engine checks, 8 panel checks).
- 29 Oct, on the PC's first run: M 103 (NGC 581), Neptune and Uranus added to the target table on Brett's word (the 213 frames under those names now count; "Planet" is a new kind); a test-only fix for a check that assumed it was not on Windows.

Mac / Windows: the same on both; finals are still checked on the PC (and on the Mac only with `ASTRO_FINALS_DIR`). After updating: install as before on each computer, then Refresh now on the Observatory (or wait for the PC's 03:30 build) and compare the per-state counts with the 1.7.6 page.

851 end-to-end checks (651 engine + 200 panel). On Linux here: engine 643 passed, 4 skipped, the four Mac/PC-only lines as before; panel 200 passed.

## 1.7.6 (2026-10-21): the Observatory on the phone

Brett asked for the Observatory on his iPhone, done properly: a native read-only screen in the AstroLog iOS app, fed by the importer's own record, live, with the importer never handling a credential (rule 8).

- **The phone copy** (`publish_phone`). On the Mac the AstroLog app's iCloud folder appears under `~/Library/Mobile Documents/iCloud~Brettjo~Astrolog/Documents` (iCloud Drive → AstroLog). The importer writes `observatory.json` there: the record this computer would serve (the PC's complete copy while it is fresh, else its own), after every `--projects` rebuild (so after every import and ship) and whenever the panel's ten-minute stamp check finds a newer PC copy. Only when the record changed; atomic; nothing else is ever written in that folder; a missing iCloud Drive means no copy and no complaint. `ASTRO_PHONE_DIR` in config.json points it elsewhere. The PC has no iCloud Drive: no copy there (PARITY).
- Chain PH in the engine suite: the copy is written once per record and atomically; the PC's newer copy reaches the phone through the stamp check, labelled as the PC's, with nothing written on the archive; no folder configured or iCloud Drive off means nothing written; `ASTRO_PHONE_DIR` outside the test root is refused at start.
- The app side is in the AstroLog-iOS repo (branch `claude/observatory-phone`, `spec/08-observatory-phone.md`, DECISIONS #18).

Mac / Windows: the copy is Mac-only by design (the iCloud folder lives there); everything else the same. After updating on the Mac: install as before; open the app once on the phone so the folder exists; the next `--projects` (or Refresh) writes the copy.

825 end-to-end checks (633 engine + 192 panel). On Linux here: engine 625 passed, 4 skipped, the four Mac/PC-only lines as before; panel 192 passed.

## 1.7.5 (2026-10-19): the Observatory, history first

Brett, after a day with the rebuilt page: the history of what was captured recently and on which scope is what he opens it for; the header took too much space; it should look top class; and some of the 16 Oct design round (the donuts) seemed missing. Five reviewers (hierarchy, history, charts, craft, truth; `docs/ux-observatory-19oct/`) and Brett's own mockup of the scope chart → `SPEC-2.md`, built as one release. The rules hold: every mark means something, colour is the scope and never without its name, unknown hours are hatched, the page reads and never writes.

- **Recent nights** opens the page: one row per night, newest first, one column per scope in the fixed order; each cell names the objects with frames, hours, exposure and filter and, for the ZWO scopes, the darks and flats filed; empty nights collapse to one row; a resting scope shrinks to a narrow column; a week / 14 / 30 nights. Frames still on a camera are one line above it, naming the targets, with "Open the Panel to import".
- **What each scope captured, rebuilt from Brett's mockup**: bars (height = hours) instead of dots, one stacked column for all scopes, one row per scope in the fixed order (never sorted), the moon's illumination over each night (computed from the date in the page), four summary tiles, a selected-night panel with Previous / Next, resting scopes folded into one line, weeks and months at the longer ranges.
- **What each scope shot**: under the chart, one bar per scope split by object for the range, every object named beneath.
- **Project cards**: the ring keeps its place and gets its key, one row per scope (name, hours, next step) replaces the stack of pills, and the mini timeline is one lane per scope in its own colour.
- **The header** is a third of its height: one freshness line, the camera chip, the hours, a thin share strip and one key line; the panel's own "Worked out … Refresh now" row and footer leave the Observatory tab (the page's Refresh reaches the panel as `observatory-refresh`). The time stamp appears once.
- **Truth**: week columns always carry their night count; one rounding rule for hours; no numbered ticks on the share bar (the "1 Seestar S50 Pro" of 18 Oct); the pending-import line names the targets and the other computer (`pendingImport.targetNames`, `elsewhereMachine`, from the scan summary); no truncated labels; "Data checks" everywhere.
- Engine: `save_scan_summary(target_names=, elsewhere_machine=)`; panel: `_pending_names()`, the two new messages, the row and footer rules. OB5 checks in both suites.

Mac / Windows: the same on both. After updating: install as before on each computer; the next Refresh (or the PC's 03:30 build) shows the new page. The page was checked here in Chromium; look once in Safari and Edge.

821 end-to-end checks (629 engine + 192 panel): OB5 in both suites, and the page check in the panel suite. On Linux here: engine 621 passed, 4 skipped, the four Mac/PC-only lines as before; panel 192 passed.

## 1.7.4 (2026-10-18): the panel is always on

Brett opened the Observatory on the PC with no camera plugged in and got "can't reach this page": the panel only ever started when a camera arrived, or from the Restart button. The Observatory has to be there whenever it is wanted.

- **The watcher keeps the panel up.** On Windows `astro-watch.py` (started at logon) starts the panel as it starts, camera or not, and every 30 s checks it still answers; a panel that was quit or died comes back by itself. A start that fails is logged once, naming the Restart button, and tried again after ten minutes, never in a tight loop. On the Mac `astro-watch.sh` does the same on its no-camera path, and its LaunchAgent now also runs every five minutes (`StartInterval`), besides at login and on every `/Volumes` change, so the same holds there. Nothing is notified and no tab is opened by a silent start; open tabs reconnect by themselves. While the FITs Importer App is in charge the web watcher starts nothing, as before.
- The installers and the install check say so; the Mac installer no longer says the panel waits for the next plug-in (it comes back within a few seconds of the install).
- Engine suite: the U4 keep-alive check (in test mode the start is recorded, never done) and two IN checks (the Mac watcher's no-camera path and its agent; the installers' words).

Mac / Windows: the same on both. **After updating**: install as before on each computer; the panel is up a few seconds later and stays up. `http://127.0.0.1:8765` any time.

816 end-to-end checks (627 engine + 189 panel).

## 1.7.3 (2026-10-18): the ledger catches up with frames moved to the archive by hand

Installing 1.7.2 on the Mac, the ship's dry run listed 11,695 frames "missing on this computer": imported and verified between June and August, cleared from the cameras, their Mac copies gone, and never recorded as reaching the archive. They are on E: (2,966 Teddy Bear frames, 5,135 Veil frames and the rest, moved there by hand over the summer before the ship existed); the ledger was never told, so the Observatory, the Space view and the status line counted them as not on the archive.

- **`--adopt-archive`** (both computers). For each such frame the PC's inventory is searched for the same bytes: a row with the sha256 the PC's `--hash` computed is proof, and the ledger is marked as a ship marks an adopted copy (`archiveLocation`, `archiveShippedAt`, `archiveVerifiedAt` from the PC's hash time, `adoptedFromArchive`), with a "shipped" row (adopted) in this computer's own ship log so the PC's sweep keeps checking it. A copy with the same name and size the PC hasn't hashed yet is adopted only with `--hash-here`, by reading it back over the share (the ship's own standard; slow). A copy whose bytes differ is never adopted and is named. Nothing on the archive is created, renamed or removed; a dry run (the default) writes nothing anywhere; `--apply` writes the ledger. Safe to repeat.
- **The contract, five merges on Brett's word (18 Oct).** `contract/targets.json`: NGC 1893 (the cluster) into IC 410, now *Tadpoles Nebula*; NGC 6910 (the Rocking Horse cluster) into IC 1318, *Sadr Region*; NGC 7822 and Ced 214 into Sh2-171, now *Teddy Bear Nebula*; LDN 386 into M 16, *Eagle Nebula* (the Eagle is in the frame); the Squid (Ou 4, which the Seestar recorded as a Gaia star number) into Sh2-129, now *Flying Bat and Squid Nebulae*. Each pair was two projects in the Observatory for one picture; folder names that carried both codes ("Ced 214 and NGC 7822 complex (Sh2-171)") resolved to nothing. An unedited installed copy is updated by the installer; an edited one gets the new file beside it as `targets.json.new`. Run `--projects` (or the panel's Refresh) afterwards.
- Chain AA in the engine suite: dry run writes nothing; apply marks only the proven frames; the un-hashed one waits for `--hash-here`; the differing one never; the ship then has nothing to send again; idempotent; under the share's D7 rights nothing but this computer's own log and record is touched.

**After updating** (the Mac, where the frames were imported): install as for 1.7.2, then
```
/usr/local/bin/python3 ~/bin/astro-import.py --adopt-archive
```
reads the list and writes nothing. When it says what it would prove, `--adopt-archive --apply` records it; `--adopt-archive --apply --hash-here` also reads back the copies the PC hasn't hashed yet (hours over the share; the PC's nightly `--hash` closes that gap by itself over time, so it can also just wait). Mac / Windows: the same on both.

813 end-to-end checks (624 engine + 189 panel).

## 1.7.2 (2026-10-17): the Observatory, rebuilt

Brett's words on 16 and 17 Oct: "it's just a lot of text and numbers, like looking at Excel", "this type of thing is the right direction" (the scope timeline), "be creative and colourful", "the devil is in the detail", "dynamic impact that looks professional", and "there is a macro view, project view, micro view". Three design directions, then five detail reviews (type, colour, motion, truth of every label, layout), then one specification (`docs/ux-observatory-16oct/SPEC.md`). Nothing in the rules changes: the page reads, never writes.

- **The page says facts, never guesses from sentences.** The engine now gives it: each dataset's capture state and where it came from (the 14-night rule, or your `capture-state.json`); a **sample** state for quick looks and test snaps, kept out of the queue (your flag, never an hour rule; a sample with a master stays a project); an **exposure note** for frames whose headers carry none, so their hours add up and are marked as from your note; the unknown target names themselves and every count of what was not counted (names, frames, no scope, no night, duplicates, rows that are not light frames); every warning with a kind and a count; the scopes in the contract's order with their kind; what the last scan found still on a camera (files, targets, a failed eject) and when; the local time the page was built; and the night's facts (see next).
- **The three levels of the archive.** Macro: the archive. Project: one object across its scopes. Micro: one night. Each dataset carries one row per night: the morning it ended, frames and seconds, exposures, filters, gains, which computer imported it, how many copies the archive verified, its Day folder keys here and on the archive, what sits in that archive folder (autostacks, working files) and, for the ZWO scopes, the calibration linked that night in detail: darks with their exposures and gains, flats with their filters, biases, and how many the archive verified. A Seestar dataset says "in camera" rather than "not needed". The shared-Askar warning is a field (`masterOwnerUncertain`) naming the candidates, not a phrase.
- **The panel** saves a one-line summary of every scan (`last-scan.json` in the state folder) for the Observatory's "still on the camera" line; `GET /api/observatory/status` gives the Observatory's stamp and whether a rebuild is running; `GET /observatory?json=1` returns the dataset alone, so the page refreshes in place.
- **The page itself, rebuilt** (`astro-observatory.html`, same file, same slot, nothing loaded from the web). Top to bottom: a night-sky header with the hero, every number wearing its word, the share bar by scope with every slice labelled, one freshness line with a pill (live · N min ago, a day old, rebuilding…, updated just now, importer not answering) and the line that says what the last scan left on a camera (never a green tick when it wasn't checked); a legend that explains every colour and mark once; **Last night** (evening → morning, one row per scope); **Needs your attention** as jobs with counts and a verb each, from the record's own counts, a dealt-with job collapsing with Undo; **What each scope captured**: six lanes in one fixed order, a dot per night sized by hours, hollow when hours are unknown, the quiet band, ranges 30 / 90 / a year / everything, the dots sliding when the range changes and becoming week or month bins when they would touch; **What to do next** in three columns (Ready to process, Finish it, Still capturing) with the calibration mark on every ZWO card and quick looks listed under, never in; **Projects that moved lately** with a ring of hours by scope, one pill per scope, a mini timeline, and a header that opens a full-width panel: one lane per scope with its three marks (capture, processing, calibration) and a table of nights. Three levels like the disk: every dot, Day row or heatmap cell opens the **night panel** (frames, hours, exposure, filter, gain; the darks, flats and bias filed that night with their exposures, gains and filters and how many the archive verified; what sits in the Day folder on the archive; which computer imported it; Open folder), every lane opens the project, every scope name opens the scope's timeline. Colour means scope (from the contract), status is a glyph and a word (Still capturing, Ready to process, Finish it, Done, Quick look), warnings are ink on a warm wash. Dark by default, light when the system says so or by the toggle in the bar. Eight type sizes, three weights, one spacing ladder; breakpoints at 1100, 900 and 700; a View selector and nothing under 44 px to tap on a phone; one anchored tooltip on marks only, on hover, keyboard and touch. Motion that means something: a one-time load-in, dots that move, panels that slide open, a hero that counts up only when the record really changed, all off under reduced motion. Live refresh: inside the panel the page asks every 30 s whether the record changed and redraws in place with a toast saying what arrived. The other views (Targets, Coverage, Pipeline with a list under 900, Nights with a numeric legend, Sky, "Approximate footprints", Equipment, Data checks with the subtraction that explains every row) keep their logic in the new style.
- **Review of 17 Oct (engine and panel), fixed.** The other computer's nights carry their gain (it travels in the ledger snapshot from the next ship). A quick look never drives its project's state, the target's state or the pending count, and the Archive tab never lists one. The panel writes a scan summary only when a camera was scanned (so the page says "not checked", never "nothing left"), a failed eject is remembered in it, and what is still on a camera is this computer's own last scan even when the record shown is the PC's published copy. An unreadable row is not also counted as "not a light frame". The Observatory's stamp re-reads at least every ten minutes (the published copy ages out at 48 h). A corrupt `last-scan.json` reads as zeros, never a crash. `true` is not a sub length. One notice per warning, in the warnings' order.
- **Review of 17 Oct (the page), fixed.** Opening a second project while one was open threw and left its panel behind; "Timeline of its projects" from the Equipment tab did nothing on a fresh load; a real 80-second capture read "0.0 h" (minutes now, everywhere); a name with words after its code lost them; the night panel claimed calibration was "matched" even with none filed; a record without the new counts read "0 of 9 nights" and "0 verified" instead of "not in this record"; the engine's plain warnings vanished from Needs your attention on such a record; the strip binned nights by week on a phone at 30 nights; small buttons under 44 px on a phone; a missing-calibration line that read backwards; a camera name invented for the ZWO scopes; the last-night calibration fact cut short at the panel's width; the footer's retired words; "1 days", "1 need", "six scopes", a 0% share for real hours. Safari: no "instant" scrolls, ring arcs in real units, the count-up finishes on a hidden tab. Tooltips on marks only. The "still on a camera" line names the computer whose scan it was.
- **Review of 17 Oct (the three releases as a stack).** No rule broken: every path written under the archive is written by one computer in its own folder, the ship creates frames with exclusive create only, the SAFE gate still reads only this computer's ledger. Fixed: the Mac's panel looked at the share on every poll (the Dashboard's snapshot check and the Observatory's stamp); a stale mount with the PC asleep could stall it. Now the archive is looked at once a minute and every ten minutes respectively. The install order below is the review's.
- **Not in this release**: the Observatory as its own route with one scrollbar (it still opens in the panel's tab; the page is ready for it), an endpoint to mark a job dealt with or set a quick look or an exposure note from the page (the page shows the exact `capture-state.json` line to add), sensor temperature and binning per night, and Coverage's "not planned on this scope".

Mac / Windows: the same on both. The page is ready for Safari and Edge but was checked here in Chromium only: look at it once on each machine.

**After updating**, in this order (from the review of the three releases as a stack, 17 Oct):
1. **Mac first**, at a quiet hour (not 09:00 or 21:00, when the ship runs): unzip, then `cd ~/Downloads/importer-1.7.2 && bash install-scripts.sh`. The twice-daily ship starts a run by itself as soon as the installer finishes (it sends the calibration frames and the ZWO frames, so it can take a while): let it finish, then `--ship --dry-run` and `--ship` for what is left, and check `E:\Astro Image Data\_verify\mac\ledger-snapshot.json` is there.
2. **No camera into the PC until step 3 is done.** A PC on an older importer, or one that hasn't read the Mac's record yet, sees every frame the Mac holds as new.
3. **PC**, from a normal window (never "Run as administrator", and not right after logon): double-click `Install on Windows.cmd`; then in Terminal `Start-ScheduledTask -TaskName 'Astro archive sweep'`, so the PC reads the Mac's record, rebuilds the list and publishes it for the Mac's Observatory (the hashing after that runs for hours in the background; fine).
4. Self-test on both; if the PC's "drives checked" lists D:, add `"ASTRO_DRIVE_EXCLUDE": "D:"` to its config.json. Then both test suites on each computer.
5. Once: `--export-settings` on the Mac, `--import-settings --dry-run` then `--import-settings` on the PC.
6. Leave the FITs Importer App alone until it has merged this release: its engine is 1.5.3 and its ship still needs Delete on the archive.
To flag a quick look or give a sub length, edit `capture-state.json` as HOW-IT-WORKS shows (the page prints the exact line).

802 end-to-end checks (613 engine + 189 panel): chain OB4 and its review check in the engine suite, the "OB (1.7.2)" and "OB (review, 1.7.2)" checks in the panel suite. On Linux here: engine 609 passed, 4 skipped, the four Mac/PC-only lines as before; panel 189 passed.

## 1.7.1 (2026-10-16): two importing computers, one truth

On 14 and 16 Oct Brett plugged the Seestars and the ASIAir into the Chillblast and imported there. The PC had no ledger, so everything on the cameras looked new, and he decided the PC becomes a second importing computer. The rules stay: each computer keeps its own ledger and writes only its own files; the SAFE gate and DISCARD trust only the ledger of the computer doing it. The archive is the one truth: each computer leaves its record there, and every screen reads both.

- **The scan reads the other computer's record.** A frame the other computer imported *and verified* is not offered again: the row says "already backed up by the Mac" (or by the PC), "verified on the archive" or "not yet on the archive". Only a verified copy counts: a baseline row never does. Stacks, panels and riders are recognised too. Off with `ASTRO_OTHER_RECORD=off`. The record is the ledger snapshot each ship leaves in `_verify\<mac|pc>\`; it now carries every row (with whether its copy was verified), the calibration Library, the DISCARD register, the target names, the never-import list and the scope table, and is refreshed after every import, discard, merge and filter fix as well as every ship.
- **No clear and no discard on what the other computer holds.** On the panel such a row is a third state with no clear and no discard button; DISCARD from the command line refuses ("clear it from the Mac"), and a mix offers only the files no computer holds. The SAFE gate itself is unchanged. Frames you binned with DISCARD on one computer are not imported by the other.
- **One name, one folder.** A target name the other computer already saved is used without the question, and kept in this computer's own names file. The other computer's never-import list unticks a target here (it stays importable).
- **Counted once.** Calibration frames linked on both computers count once per night in the To process list. A night one computer's ship started into a Day folder stays in that Day whichever computer retries it (the Day seed now comes from every ship log).
- **A re-saved Seestar stack** whose name the archive already holds with different bytes is filed beside it as `<name>__pc.fit` (or `__mac`), both kept, nothing written over, and the ship stops reporting it as a problem every run.
- **Receipts on the archive.** Each ship copies this computer's AstroLog receipts into `_verify\<mac|pc>\receipts\<scope>\` (never written over), so AstroLog can read both computers' from one place. AstroLog itself still reads the Mac's Documents folder: that change is next, on the AstroLog side.
- **The panel** says a PC import is filed into E: at once; the scan card shows whose record it read and how old it is (and warns when the archive, or the record, isn't there); the Dashboard shows this computer's imports and the other's record together; "on this PC" and "on the Mac" come from the engine, so the same page is right on both machines; the calibration card counts the other computer's Library. Wording: "the ship to the archive", "missing on this computer", "backed up on this PC/Mac".
- **Windows**: `ASTRO_DRIVE_EXCLUDE` in config.json (for example `"D:"`) keeps a fixed drive out of the camera search; an import folder under OneDrive is warned about (Files On-Demand can move frames off the disk after import).
- **Adversarial review of this change (16 Oct), fixed.** A copy the other computer verified at import but no longer holds (its record says `here: false`) proves nothing: the frame is new again here. The Seestar scan names the record and its age too (the first-import line and the scan card were silent with only a Seestar plugged in). The other computer's scope table is read when a focal length is unknown here (this computer's table wins). A scan or a dry run adopts the other computer's target name in memory only; the import saves it. The beside-filing of a re-saved stack uses only a valid machine name and never the same suffixed name twice. The OneDrive check judges the import folders, not Documents. `ASTRO_DRIVE_EXCLUDE` accepts `D` as well as `D:`. Whether every file of a camera folder is the other computer's is decided where the SAFE gate's list is (by file name, on the server), not by counts on the page.
- **The panel (review of 16 Oct).** "Filed into the archive" is said only when the ship really finished; otherwise the banner says the ship didn't finish, or that the archive isn't reachable. The Dashboard is built in the background when the ledger or the other computer's record changes, never on a click, and keeps this computer's calibration count; the page re-loads it only when it is newer. Ticks and calibration pairings survive the rescans the panel itself triggers. A busy importer says so when a button is pressed early, and the Refresh rebuild shows as busy. A render error names itself in the target list instead of reading "panel disconnected". One poll in flight at a time; an older answer is dropped. A request marked cross-site by the browser is refused on the routes that cost or act; a folder named `.app` is never opened. "No record from the other computer" is said whenever the record can't be read. ASIAir rows say "backed up: N on this PC, M by the Mac". Space works like Enter on the To process rows; focus returns after a question card; the Report tab reloads when the report is ready; the Observatory note never sticks on "Working it out…"; calibration decisions are validated; the prompt hooks are reset after every operation; `/api/status` says "still working it out" instead of nothing.
- **The Observatory page (review of 16 Oct).** A dataset from another engine version (missing keys, a session with no hours, a target with no state or no declination) never blanks a tab; a corrupted saved tab or range is ignored; the drawer is a dialog (focus in, Esc, focus back, the page behind doesn't scroll, no tooltip left over); a scope only the sessions know gets a column and its colour; a share of nothing reads "—"; nights before 2015 or in the future are left out of the heatmap and the streaks and said; the quiet band never covers the whole timeline silently; the Coverage grid and the Targets rows fit the frame at every width; tooltips are built once per hover and hidden from screen readers (marks carry labels instead); a failed tab is retried on the next visit; long sky labels are cut with the full name on hover; empty charts say so; the Instagram leftovers are gone.
- **Robustness (review of 16 Oct).**
  - `--reconcile --no-checksum` no longer marks a row verified: the same size proves nothing (rule 2), so the row is `checksumSkipped`, the SAFE gate keeps the file unproven and the ship leaves it out, and the run says to reconcile without `--no-checksum`.
  - A frame the PC's sweep found damaged or missing on the archive (`_verify\pc\problems.jsonl`) goes back into the ship's to-do: its archive location moves into `archiveProblem`, the status line and the Space view count it as only on this computer (never "waiting"), the ship says how many are being re-sent, and a damaged copy at the path is left for the PC while the good one is filed beside it. The sweep checks such a path again once a ship sent the frame after the problem was noted.
  - A camera that cannot be read completely (a folder the walk could not open, a file it could not size) marks nothing cleared, and says so; a file that is there but unreadable is never taken for gone. A frame that re-appears on the camera stops counting as only on this computer (`reappearedAt`).
  - A camera unplugged mid-import (its volume gone, or three copies in a row failing) stops the run with one plain warning; nothing that failed is marked imported, what was copied is recorded, and no clear is offered.
  - A `ledger.json` that parses as something other than a ledger counts as unreadable (the `.bak`, else "status unknown", never a baseline over it); a row that is not a record is set aside under `malformedRows`; a never-import list or names file of the wrong shape is ignored, each with a warning naming what was dropped.
  - A frame name whose numbers don't parse (`…_1.2.3s_…`) no longer stops the scan: it is counted, named as unrecognised in the report, and imports by its FITS headers.
  - The ship plan lists each archive root once and looks a target folder up once, not once per frame.
  - A long import or ship saves the ledger at most once a minute (and at the end), and takes the `.bak` once per run.
  - The sweep tries a shipped frame's path as written, in NFC and in NFD before calling it MISSING.
  - A camera that stops answering while a scan lists it is the same clean "NOT scanned" refusal as the identity check, on the command line, in the report and on the panel.
  - The Mac's creation-date copy uses `os.stat` and looks SetFile up once; without SetFile nothing is run per frame.
  - The DISCARD refusal over files the other computer holds never sizes a file inside its message.
  - The SAFE gate calls a file it cannot stat unproven at once.
  - A lock older than a day is stale, whoever holds its process number; the lock names what holds it and the host.
  - `seestar_volume()` answers from a 1.5 s cache (scans look again).
  - Windows: paths over 240 characters get the `\\?\` prefix in the copy and the ship; a typed target name is capped at 80 characters.

**After updating** (both computers): install as for 1.7.0. On the PC, add `"ASTRO_DRIVE_EXCLUDE": "D:"` to `%LOCALAPPDATA%\Astro Import\config.json` if a data drive shows in the self-test's "drives checked". Bring the Mac's settings over once (`--export-settings` on the Mac, `--import-settings` on the PC: names, the never-import list, the scope table). The 14 to 16 Oct imports on the PC happened before the scan read the Mac's record, so those frames sit in both ledgers; the ship adopted the copies already on E: by their hash and opened no second folders, and the To process list counts a frame once. Mac / Windows: the same on both.

795 end-to-end checks (608 engine + 187 panel): chains OT and RB in the engine suite, OT and PR in the panel suite. On Linux here: engine 604 passed, 4 skipped, the four Mac/PC-only lines as before; panel 187 passed.

## 1.7.0 (2026-10-13): shipping without Delete, the PC's jobs in Python, the project layer and the Observatory

One release, built in four steps on the same branch and run as one. Nothing from any step has shipped before this.

**After updating, do this once** (both computers, in this order; the PC switched on and the share reachable):
1. Mac: unzip, then in Terminal `cd ~/Downloads/<the folder you got> && bash install-scripts.sh`. See the ship plan first, `/usr/local/bin/python3 ~/bin/astro-import.py --ship --dry-run` (this first ship also sends the calibration frames), then ship for real: `/usr/local/bin/python3 ~/bin/astro-import.py --ship`. The ship leaves the Mac's ledger snapshot on the archive (`_verify/mac/ledger-snapshot.json`; check it is there); the PC reads it from there. Double-click **Restart FITS Importer** on the Desktop and open the **Observatory** tab.
2. PC: unzip, double-click `Install on Windows.cmd` from a normal window (never "Run as administrator"; the installer refuses that and says what to do). Then in Terminal: `py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --projects`, or press **Refresh now** on the To process or Observatory tab, and reload the panel page. The Observatory shows the Mac's record once step 1's ship has run.
3. Run both test suites on each computer (see Testing below) before the branch is merged.

### Shipping without Delete, and the PC's own jobs in Python (3 Oct)

Phase 0 of the Sync View plan. The share's user can now be denied Delete on the archive (decision D7) without breaking anything, and the PC's side runs in the same Python engine as the Mac's.

- **The ship never deletes, renames or writes over anything on the archive.**
  - Each frame is created under its final name, and only if that name is free. Its bytes are read back before it counts as shipped. There are no more `.partial` or `.BAD` files.
  - The frame on this computer is checked against the ledger before anything is sent. A frame that changed since import is not sent at all.
  - Each computer's ship log now lives in its own folder: `_verify\mac\shipped.jsonl` on the Mac, `_verify\pc\shipped-pc.jsonl` on the PC. It has a "started" row before each frame and a "shipped" row after its read-back.
  - The old logs in `_verify` stay as history. They are read, never written.
- **A copy cut off half-way is set aside, not left as if it were the frame.**
  - It stays "started", never "shipped", so the frame isn't counted, and the Mac asks the PC for a sweep straight away.
  - The PC moves that copy, and only it, into `_Quarantine\ship-incomplete`, once no ship is running and ten minutes have passed. The Mac's next ship sends the frame again, to the same path and Day.
  - A copy that turns out whole and correct (only the row, or the read-back over the share, failed) stays where it is, and the Mac's next ship records it without sending it again.
  - A shipped frame the PC can't read just now (in use, or a read error) is read again by the next sweep, not written down as a problem.
  - Frames copied by hand, processing files and anything that doesn't look like that ship's copy are never moved: they become a line in `problems.jsonl` instead. Moving those copies aside is the one thing the PC moves by itself (agreed 3 Oct).
- **One ship at a time, with a lock that can't get stuck.** The lock is `_verify\lock\ship.lock`. The computer holding it renews it every minute. Another may break it after ten minutes without renewal, and notes that in its own log. A 1.6 importer's lock still counts. The ship also used to ship without the lock when it had to connect the share first; that's fixed.
- **Why the 865 ZWO frames never reached the archive, fixed.**
  - Calibration frames now ship with their lights, into the Day's `calibration\{biases,darks,flats}` (mosaics into the target's `calibration`). Before, the ship never sent calibration frames at all.
  - Frames that Collect Lights renamed into `lights/lights` are found by their original name at the end of the new one, with the same size and the ledger's bytes, and filed under the original name. Before, they were "missing on Mac".
- **A panel import ships straight away** when the share is already connected, as a Terminal import does. It never asks Finder to connect from the panel.
- **"Not reachable" says why:** the share isn't mounted, the folder has no camera folders, or `_verify\mac` can't be written (with a hint when macOS's Privacy & Security is the cause).
- **A ship that would leave the archive with less than 10 GB free sends nothing** and says so (`ASTRO_ARCHIVE_MIN_FREE_GB`).
- **The PC's sweep is Python now** (`--sweep`). `pc\sweep.ps1` and `pc\install_sweep.ps1` are retired.
  - It re-reads every shipped frame from the PC's own disk, bypassing Windows' cache (`FILE_FLAG_NO_BUFFERING`), from every computer's log.
  - It writes only in `_verify\pc`: `verified.jsonl`, `problems.jsonl`, `status.json` (the same fields as before, plus new ones), `quarantine.jsonl` and its log.
  - Copies a 1.6 ship left (`.partial`, `.BAD`) are listed, and moved into `_Quarantine\old-partials` only with `--sweep --move-old-partials`.
- **The PC's other jobs, for the Sync tab to come:**
  - `--inventory` lists the archive in generations (`_verify\pc\inventory-E-<time>.jsonl`, then `inventory-E.status.json`).
  - `--hash` keeps a hash cache, low priority and unbuffered, with a nightly re-read of a 30th of it to catch bit rot.
  - `--pc-tick`, every 5 minutes, writes a heartbeat and does what the Mac asked for. On the Mac, `--request sweep` or `--request inventory` asks.
  - `--pc-nightly` runs the sweep, the inventory and the hash.
- **The Windows installer** sets up "Astro archive sweep" (logon and 03:30, `--pc-nightly`) and "Astro sync requests" (every 5 minutes, `--pc-tick`), both Python, as you. It also makes the new folders under `_verify`.
- **The share's rights:**
  - On the PC, `pc\set-archive-rights.ps1` sets them. It only shows what it would do unless you add `-Apply`, saves today's rights first, and has `-Scratch` (a test folder only) and `-Undo`. It says if the share itself gives the share's user Full Control (Change is all the importer needs), and lists any folder the new rule can't reach.
  - On the Mac, `--check-share-rights` tries each allowed and refused operation in that test folder.
  - See PC-SYNC.md, Part C. Leave the rights as they are until both computers run 1.7.0.
- **Each computer has a short name and a label** (`ASTRO_MACHINE_ID`, `ASTRO_MACHINE_LABEL`) beside its id. A short name that breaks the rule (a to z, 0 to 9 and -, at most 32) stops anything that would write it.

### The project layer — "you captured this, now process it" (10 Oct)

Step 1 and step 2 of the Project Layer Spec, then a five-reviewer pass (safety, correctness, Mac/Windows parity, the panel, and the owner's eye) whose findings are folded in. Once frames ship to the archive they are safe but forgotten; now one regenerable file, `projects.json`, remembers per project what is ready to process, in progress, still capturing or done — derived from the facts, never typed in.

- **The contract ships beside the engine** (`contract/`): `targets.json` (one entry per object, with every catalogue code that is the same object — M 31 and NGC 224 are one Andromeda, NGC 7380 and Sh2-142 one Wizard; the common names Brett uses as aliases) and `scopes.json` (each scope, its archive root, and how a frame is recognised as it). Brett edits the installed copy; an update replaces it only while it is unedited (see 12 Oct), otherwise the newer shipped copy lands beside it as `targets.json.new`.
- **`--targets-draft`**: checks every target name in this computer's ledger, and in the other computer's ledger snapshot with its custom names, against the contract and writes `targets-draft.json` with the ones the contract doesn't know (and why, and how many frames), for Brett to add as targets or aliases. It never changes the contract.
- **`--projects`**: writes `projects.json` in the state folder (and a copy in Import Status, once this computer has published there). Per dataset (target + scope): nights, frames, integration, first and last session, where the frames are, the archive folder, and a status —
  - **capturing** while the last session is within the quiet period (14 observing nights, `ASTRO_QUIET_PERIOD_DAYS`);
  - **ready to process** once the quiet period has passed and nothing has been started;
  - **in progress** when the target's folder on the archive holds one of Brett's own masters (from the PC's inventory; every folder that is that target counts, even a renamed one; the Seestar's own `Stacked_*` files never do);
  - **done** when a finished picture in `Final Astro Images` names the target's code and, by filename or folder, the scope. A picture that names no scope counts only for an object with one dataset. A filename naming both Askars marks both.
  - "On this Mac" (or "on this PC") is checked on the disk right now, not remembered: Brett clears his own disks by hand. "On the archive" comes from the ledger. The other computer's frames show as "per its ledger".
  - The one human-set fact is `capture-state.json` (per dataset: auto, open or complete — the format is in HOW-IT-WORKS). A project rolls up to its least advanced dataset, and is flagged for the To-process list as soon as any dataset is ready.
  - Each ship leaves `ledger-snapshot.json` (this computer's ledger rows) in its own `_verify` folder on the archive, and the other computer's `--projects` reads it by itself: the PC's nightly list carries the Mac's sessions without anyone copying a file. A computer that has never imported (the PC, usually) says so and lists the other's. `--with-ledger FILE` adds any other snapshot; a frame in both is counted once (by its bytes). Merged and baseline rows that carry no night are dated from their filename; rows with no scope are warned about, not counted.
  - A ledger that can't be read writes nothing, and with nothing to list from anywhere a good `projects.json` is left alone: an empty list never replaces a good one.
- **`--pc-nightly` ends by rebuilding `projects.json`** from the fresh inventory, so the PC's To-process list is never older than last night. It is the one PC job that reads the ledger, and it only reads it.
- **Astro Desk starts with the projects.** The Archive tab now opens with **To process** and **In progress** from `projects.json`, newest capture first, with the date the list was worked out, its warnings and when the first capturing dataset becomes ready. Each row shows the scope, where the data is, hours and nights, and has an **Open in Explorer** (**Open in Finder** on the Mac) button straight to the target's folder on the archive — through the same archive-only open as before, which never runs anything it finds; it says when it has opened, and why when it can't. A row not yet on the archive says so. Without a `projects.json` the tab names the command to run. The 1.6.0 folder list, with states from the August Observatory scan, sits below as before.
- The installers put `contract/` beside the engine, and the self-test checks it is there. The 1.6.0 folder list, with states from the August Observatory scan, sits under the new sections.

**Found while building, for Brett (the spec asked for mismatches to be flagged):**
- No canonical target id or site existed anywhere; `targets.json` and `scopes.json` are the first.
- A second Seestar of the same model can't be told apart: the ledger records the camera model, never the unit. The Starfront S50 Pro and the Tenerife S30 Pro entries exist but are switched off; their frames count under Shinfield until the importer records the unit at import.
- The two Askars share one archive folder, so a master there that doesn't name the rig counts for both (and says so).
- `Final Astro Images` sits at the archive drive's root, outside the share the Mac mounts, so only the PC checks "done" by default.
- Receipts aren't read: the ledger already holds every session the receipts describe.
- The Mac's sessions reach the PC's rollup through the ledger snapshot each ship leaves on the archive (12 Oct); `--with-ledger` is for any other file.
- 55 of the 131 targets had no sky position after 12 Oct (most came from the Mac's draft); the 13 Oct review added 30 more, so about 25 still sit off the sky map and footprints until `ra` and `dec` are added.
- Open for Brett: whether "open" should beat an old final when a target is re-started for a new season (today the final wins); whether Sh2-171 (Teddy Bear) and NGC 7822 should be one target; colours for the S50 Pro and the Starfront S50 Pro; and the targets seed itself, built from the importer's own name list plus a merge pass, which wants his eye. 12 Oct: the Mac's `--targets-draft` listed 48 names the seed didn't know; 37 targets added (132 then; 131 after the 12 Oct merges), every name from the draft resolves except 'Unknown'. Flagged in the file's `review` note: 'NGC 1893 - Flaming Star' files under NGC 1893 (the Tadpoles' cluster) because the code wins; Fish on a Platter, Middle Heart and Markarian's Chain are name-only until Brett gives them a code; possible merges NGC 6910 with IC 1318 and NGC 6823 with NGC 6820.

### After the ten-reviewer pass (12 Oct)

Brett tried the first build on the PC and found no Dashboard and Open buttons that did nothing. Ten independent reviews (safety, correctness, parity, the panel, the installers, the tests, the docs, the contract, the owner's eye, the archive PC) went over the branch; everything that stood up is folded in. The main ones:

- **The PC's Dashboard works on a computer with no ledger.** It shows the Mac's record (from the ledger snapshot the ship leaves) with a banner saying so and how old it is. The error page is no longer refused inside the panel's frame.
- **Open in Explorer tells the truth.** After a reinstall the panel's old page carried a stale token and every button failed silently. The page now notices a restarted panel and asks to be reloaded; a button that fails says why under the row; one that works says "Opening…" then "Opened".
- **The list itself**: reasons on every row (why it's ready, what's in progress, where the final is), a **Refresh** button that rebuilds `projects.json` on the spot, a scope filter with counts, a legend, warnings you can't miss (an old snapshot, names the contract doesn't know, rows that couldn't be read), and the Done and Still-capturing sections folded away so To process is what you see first.
- **Safety and correctness in the rollup**: a frame in two ledgers is counted once even when its rows differ; a damaged ledger row is reported, not a crash; calibration masters (`master_dark…`) never count as "in progress"; a snapshot from a newer importer is a warning, not a guess; a snapshot older than 36 hours is flagged; `--pc-nightly` runs each step on its own, writes `_verify\pc\nightly-status.json`, and rebuilds the projects after the inventory so the list matches the disk; no computer ever replaces another computer's snapshot; a temporary file left by a crash is cleaned up; the ship log setting must be a plain `shipped….jsonl` name.
- **The contract**: Sadr region, Double Cluster (NGC 869 + 884 as one target), NGC 7822 with Ced 214, Barnard numbers written out, Caldwell numbers on many targets, Melotte 15 on the Heart; long catalogue forms (MESSIER 42, CALDWELL 25) and leading zeros (`NGC 0869`) resolve; scope aliases (`S30Pro`, `30P`); duplicate codes in the file are warned about.
- **The installers**: the Windows installer refuses an Administrator window (it leaves tasks nobody can replace) and prints the three `Unregister-ScheduledTask` lines when an old one is in the way; it takes the account name from Windows itself; the three tasks go through one helper; `sweep.ps1` is set aside only once the Python sweep task is really in place; a stuck sync tick is cut after 15 minutes. Both installers now update an **unedited** installed contract file in place (`contract/shipped.sha256` lists every shipped hash) and leave a `.new` beside the file only when it carries your edits. Mac: the Restart button loses its quarantine flag, the ship agent runs under `caffeinate` so the Mac can't sleep mid-ship, and stays off while the FITs Importer App is in charge. The Mac no longer asks Finder to connect to a PC that is off (a two-second check on port 445 first). `config.json` saved by Notepad (with a byte-order mark) is read.
- **The tests**: a crash half-way now still prints the summary with the crash in it; failure details are kept whole with the line number; skipped checks are counted; the real-rights D7 check is a failure, not a skip, when it can't be set up on a Mac or the PC; both suites print UTF-8 on Windows. New chain IN covers the installers' contract block, the Windows installer's rules, the host probe and the suite's own plumbing.

### The Observatory, fed from the same pass as projects.json (13 Oct)

The Astro Archive Observatory (the August dashboard built from a one-off scan of D:) is now the panel's **Observatory** tab on both computers, and the tabs now lead with the job: Panel, To process, Observatory, Dashboard, Report.

- `--projects` writes `observatory.json` beside `projects.json`, from one pass, and the tab reads it; the two views never disagree and a click costs nothing. `--observatory [FILE]` writes the same page as one standalone file (never under the archive, never over a record file or a file that isn't an Observatory page; `--dry-run` writes nothing). `astro-observatory.html` ships beside the engine; the page loads nothing from the web.
- **The PC's list reaches the Mac.** The PC's nightly job publishes its `projects.json` and `observatory.json` into its own `_verify\pc` folder, and the Mac's To process and Observatory tabs show the PC's complete list while it is under 48 hours old, saying so.
- **Calibration goes with the session** (Brett, 13 Oct): each ASIAir dataset carries the darks, flats and bias linked to its lights (from the Day folder's links, a mosaic's shared set on the target folder, and the archive copies the PC has verified), on the To process row, in the Observatory's drawer night by night and in its latest-sessions card; a ready set with no darks or flats linked says so in its reason. The Seestar calibrates itself and says so. The ledger snapshot now carries each light row's Day folder key and the calibration links, so the PC sees the Mac's. `projects.json` datasets gain `calibration`.
- **What each scope captured last** (Brett, 13 Oct): the Overview opens on it: the last three sessions on each scope, newest first (a session is one object on one night; with UK skies they can be days apart), each a click to the object. Then what to process next, and only then the headline figure and the stats (Brett, 13 Oct, later: "interesting, but not serving my purpose").
- **Click a scope for its timeline** (Brett, 13 Oct): on that first card, each scope's name is a button. It turns the card into a calendar of that scope's projects: one row per object, newest first, a dot per session sized by hours, a thin line across each project's span, the night-by-night activity on top, the quiet period as a shaded band on the right (a dataset whose last dot leaves it becomes To process) and the dataset's state as the dot at the end of each row. Ranges: the last 90 nights, a year, all time (remembered). Hover a dot for the session (hours, frames, filter, calibration); click a row for the object's story; "‹ all scopes" comes back. The hero's per-scope rows and each Equipment card open the same timeline.
- **The page**, after a ten-reviewer pass on the first cut: the four states in the To process list's words everywhere; To process and In progress are the first two figures; a warning strip at the top whenever something changes the answer (an old snapshot, names the contract doesn't know, finals not checked), and the count on the Data health tab; Data health says what was read and where every uncounted row went; every dataset in a target's drawer has **Open in Explorer / Finder** and **Show in To process**; a scope the page didn't know gets its contract colour instead of vanishing; a zero-exposure scope, an empty page or a target with no position can't freeze or blank a tab; the Instagram tracker and the August-era wording are gone.
- **The feed**: targets keyed by the contract's id (two objects sharing a plain name stay two); a Seestar's filter read from its filename and every frame accounted for in the filter mix; ASIAir mosaics flagged; `projects.json` entries carry a stable `key` and, for capturing datasets, the `ready_on` night; `sources.dropped` says why rows weren't counted.
- `contract/targets.json` gained `type`, `constellation`, `ra` and `dec`: the 77 targets the Observatory knew, checked against the catalogues (two region positions corrected, the Double Cluster placed), and 30 more positions added.

**Mac / Windows:** the ship, the calibration and Collect Lights fixes, the panel ship, the inventory of your own frames, the contract, both project commands, the Desk sections, the Observatory tab and `--observatory` are the same on both; on the Mac "in progress" and "done" have the same limits as `--projects`, which is why the PC's published list is preferred there. The PC's jobs (sweep, the archive's inventory and hashing, answering requests) run only on the archive PC, because only its own reads of its own disk count as proof; the Mac asks with `--request` and tries the share's rights with `--check-share-rights`. `Final Astro Images` and the archive inventory are the PC's by default: on the Mac `--projects` says finals were not checked unless `ASTRO_FINALS_DIR` points at a share of that folder, and "in progress" needs the share mounted. PARITY.md lists each difference and why.

717 end-to-end checks (556 engine + 161 panel), 155 new engine checks and 24 new panel checks since 1.6.0 (the panel's inline script and every script block of the Observatory page are parse-checked, and the Desk sections rendered, in node when node is installed; SKIP otherwise). On Linux every check runs except the real-ACL one and the Windows-only owner checks, and all pass except the four U1 and AP lines that only pass on a Mac or a PC (two self-test lines and two astropy ones). Three test bugs found on the PC on 11 Oct are fixed (chain P1 read the Mac's ship log instead of the PC's; the `--hash` check over-counted on Windows; the real-rights D7 check built the `icacls` user from USERDOMAIN/USERNAME, which test mode empties, and now asks `whoami`), and the self-test looks for the Restart button where Windows says the Desktop is (OneDrive on the PC). Last runs on Brett's machines were at an earlier commit (11 Oct: PC 496 engine + 148 panel, Mac 507 engine + 148 panel, all green); both suites must be run again on both computers at this release's commit. PC, 13 Oct, at c72af23: 544 engine checks passed, 0 failed, 9 skipped (the Mac-only lines), and 160 panel checks green; 1.7.0 installed there the same morning, the three tasks registering on the second run of the installer.

## 1.6.0 (2026-10-02): Astro Desk, the archive ready to process

- **A new Archive tab in the panel.** It answers "what haven't I processed yet, and where is it?" after weeks of cloud.
  - **Still to process:** every target folder on the archive that the Observatory last saw as captured, stacked or in processing, biggest first, with a search box. A tick shows every folder, finished ones too.
  - **Click a target** to see its state and the reason for it, hours, lights, nights and filters (from the Observatory's dataset), then what the folder holds: each night (Day folder) with its frame count, the masters, processed files, finished pictures and the Seestar's own live stacks.
  - **Buttons:** Open folder (then drag the nights into PixInsight WBPP, SyQon or Lightroom), Open on any master or picture (it opens in its usual app, so a master opens in PixInsight), Start Siril here (Siril starts with that folder as its working folder), and Copy path.
- **`/archive?target=&code=&scope=`** opens the panel straight on a target. AstroLog's project page links here on the PC.
- **Read-only.** The Archive tab never writes, moves or deletes anything in the archive. It doesn't even use the ship's write probe.
- **Safe opening.** Only folders and image files inside the archive open (FITS, XISF, TIFF, JPEG, PNG, PSD, PixInsight projects). Programs and shortcuts never do, and a path that climbs out of the archive, or a link pointing outside it, is refused. Every open needs the panel's per-launch token.
- **Two new settings** in `config.json`:
  - `ASTRO_SIRIL_EXE`: where Siril is (default `C:\Program Files\Siril\bin\siril.exe`).
  - `ASTRO_OBSERVATORY_DATASET`: the Observatory's dataset (default `E:\Astro Config Data\Observatory\dataset.json` on the PC). Its `D:\` paths are matched to this machine's archive by their last two folders, so the drive letter doesn't matter.

  Without the dataset the tab still lists every folder, just without states.

**Mac / Windows:** the same on both. On the Mac it works when the archive share is mounted. Windows opens with File Explorer and the file's default app; the Mac uses Finder.

538 end-to-end checks (401 engine + 137 panel), all passed on the Mac on 2 Oct 2026, including the 9 new engine checks and 10 new panel checks.

## 1.5.5 — 2026-09-27 — what you can delete from the Mac

- **Space on this Mac.** The dashboard (the Dashboard tab in the panel) has a new section at the top.
  - **What it shows:** how much of what the importer filed on this computer you can delete.
  - **Why it's safe:** a frame counts as **safe to delete** only when the PC's sweep has re-hashed its copy in the archive and it matched. That is the same proof that takes a frame out of the "only on the Mac" count.
  - **Everything else:**
    - Shipped but not yet re-checked: **waiting**.
    - Not in the archive: **only on this Mac**.
    - A different size from the one imported: **changed here**.
    - Anything in those folders that the importer didn't file, such as WBPP or PixInsight work, notes or a leftover `.partial`: **your other files**.

    All of these are always kept.
  - **Each target folder gets:**
    - a coloured bar
    - its path
    - one verdict: the whole folder is safe to delete, or which Day folders are safe on their own, or keep

    A folder that holds anything not safe is never called safe as a whole.
- **`--space`** prints the same thing as text, with the paths of the safe folders.
- **Read-only.** The importer never deletes anything from this computer. You delete green folders yourself in Finder or File Explorer.
- **When it can't tell,** for example because the ledger can't be read, it says so and marks nothing safe.
- **Moved frames are still counted.** Frames gathered into a `lights/` folder by hand or by Collect Lights are found as the ship finds them.
- **Other rows don't count as here.** Back-catalogue rows, and frames already gone from the Mac, are left out of the view.

**Mac / Windows:** the same on both ("this PC" and File Explorer on Windows).

519 end-to-end checks (392 engine + 127 panel), including the 7 new engine checks. Released with 1.6.0, whose full suites passed on the Mac on 2 Oct 2026.

## 1.5.4 — 2026-09-27 — clearer astropy errors, and a quicker panel start

A few small fixes. Normal use is unchanged.

- **When astropy won't load, the importer says why.** astropy is the
  library that reads FITS headers. If it can't be loaded, the message now
  gives the real error (a missing library file, say), not just "astropy
  not installed". When numpy is what fails (on Windows, usually "DLL load
  failed"), that's the line you see, not the first line of numpy's page of
  advice. It also gives the right command for the Python that's running:
  install astropy if it's missing, or reinstall it if it's there but broken.
  - On Windows the command is a line to paste into Terminal (PowerShell),
    `& "…\python.exe" -m pip install --user …`. It names python.exe even
    though the panel runs under pythonw.exe, which shows no pip output.
    Before, the command started with the quoted path alone, which
    PowerShell refuses. The installer's own hint has the same fix.
  - The install check (`selftest.py`) now checks astropy the same way and
    gives the same reason and command. Before, it said "pip install" for an
    astropy that was there but broken, and stopped with an error on any
    failure other than a missing module, skipping its other checks.
- **Nothing is copied until astropy loads.** An import now checks astropy
  before it copies anything, ASIAir and Seestar alike. Before, an ASIAir
  import copied the calibration frames into the Library first and then
  stopped at the first header, leaving them unrecorded; the next import
  took them over without checking their bytes.
- **Only that job fails; the panel stays up.** Before, a scan or import
  that hit this stopped with an empty banner, and the page's automatic
  rescan printed the same red lines again every second. Now:
  - the banner says what happened, for example "scanning failed: astropy
    could not be loaded (…). Install or repair it (the log shows the
    command), then restart the panel.";
  - the log explains once, and later jobs add no more red lines;
  - any other job the engine stops early also gets a banner that says so,
    instead of a blank one.

  On the command line the importer still stops with exit code 1, now with
  the real reason. In the coming desktop app there's no pip command to
  give: it says to reinstall the app, and the banner says to restart the
  app rather than the panel.
- **The panel starts without a network lookup.** Python's built-in web
  server looks up the computer's network name as it starts. The panel never
  uses that name, and in the coming desktop app on the Mac nothing answered
  the lookup, so the panel started 35 seconds late. The panel now skips it.
  How it listens is unchanged: this computer only, one panel per port. The
  Mac's setting that would let a second panel share the port now stays off
  by name, and the tests check it.

**Mac / Windows:** the same on both, except the form of the repair command:
a Terminal command on the Mac, a PowerShell line on Windows (checked on the
Mac by simulating Windows; paste-test it on the PC). The quicker start
matters most for the desktop app on the Mac. On Windows the panel keeps its
one-panel-per-port setting; the Windows half of the new check for that runs
on the PC.

512 end-to-end checks (385 engine + 127 panel), all green on the Mac.

## 1.5.3 — 2026-09-26 — ready for the desktop app, and a status line

The web version carries on as it is. This release adds what the coming
desktop app (FITs Importer App, a separate repo) needs from the shared
engine and panel. The web version gets two things from it: a status line,
and a newer-ledger guard.

- **Status line.** The panel's header now says **"Everything is safe"**
  (green) or **"N frames only on the Mac"** (amber; "only on this PC" on
  Windows). It counts frames already cleared from a camera whose only
  verified copy is on this computer, the same count the ship summary gives.
  - Hover over a count to see what it means: "Cleared from the camera; the
    only verified copy is on this Mac until the PC's sweep checks it"
    ("this PC" on Windows).
  - It says "Nothing imported yet" on a new machine, and "Status unknown:
    the ledger can't be read" (amber) if the ledger can't be read, or if
    working the line out fails for any reason. It never says "safe" when
    it can't tell, and never keeps showing an earlier line.
  - It is light on memory. The panel never holds the ledger (about 100 MB)
    itself: the line is worked out by a short-lived `--status --json`
    process, and only when `ledger.json` changes. With a 116 MB ledger the
    idle panel stays at about 59 MB, as in 1.5.2.
  - Also available as `--status` (or `--status --json`),
    `GET /api/status`, and the `statusSummary` field of `/api/state`.
- **Newer ledger, older importer.** An older importer now refuses to work
  on a ledger written by a newer one, and changes nothing, instead of
  saving over it. This matters once the app and the web version share a
  computer. The refusal comes before anything is copied, tagged or deleted,
  on every path: an import, a SAFE clear, a discard, a ship, a restore from
  the mirror (a first run, or `--restore-ledger`), recovery from
  `ledger.json.bak`, and a ledger replaced while the importer waited for
  its lock.
- **Taking turns with the app.** The app will leave a note in the state
  folder while it is in charge (`app-takeover.json`). While that note is
  there:
  - the web watchers and Restart buttons stand aside;
  - the installers update files only: no watcher, no panel, no browser;
  - the install check says who is in charge.

  If the app was thrown away without handing back, the next web install
  notices, puts the web version back and keeps the note (renamed, never
  deleted). `--app-owner` answers the question for scripts. Only a note
  naming the app by a full path counts, so every script gets the same
  answer wherever it runs from. While the app is in charge, the
  installers end with one line: open the FITs Importer App. On Windows
  the Restart button's window then stays open for a few seconds, so the
  message can be read.
- **Stopping the panel stops only the web version's own panel.** The
  installers' and Restart buttons' stop commands now match only the web
  version's own files, never another program's Python.
- **Clearer "busy" messages.** A command that finds the importer busy now
  says what is busy, in the same words on the command line and on the
  panel: "Another import is already running", "The twice-daily ship to
  the PC is running right now", or "The panel is busy right now".
- **For the app:**
  - a notification hook;
  - the Windows watcher, now importable and able to run on the Mac too,
    with the 10-minute flap guard inside `poll_once` (a camera re-plugged
    within it gives a `rearrived` event, never a second arrival);
  - `POST /api/quit` (token required, refused while busy);
  - a proper way to start the panel from another program
    (`make_server` / `serve`; `make_server(0)` picks a free port);
  - `STATUS_CMD`, for the app's own status-line command;
  - a packaged app is never relaunched as a script.

**Mac / Windows:** the same on both. On Windows the installer's changes
(Startup shortcut, Restart button, panel start) follow the same three
cases as the Mac's. PowerShell lines changed: to be parse-checked on the PC.
The Windows installer's and Restart button's owner checks have tests that
run only on Windows (through `powershell.exe` and `cmd.exe`); on the Mac
they print SKIP.

495 end-to-end checks (375 engine + 120 panel), all green on the Mac.

## 1.5.2 — 2026-09-25 — the tests can never touch real data

Normal use is unchanged apart from the three small points below. This
release makes the test suites safe to run on a real Mac or PC.

- **Why:** the 1.5.1 suites, run for the first time on the real Mac, reached
  real things. They shipped 13 fake frames into the real archive (removed
  since, nothing overwritten). They moved the old iCloud `ASIAir Import` note
  folder. They showed real dialogs, notifications and Finder labels, and they
  asked the real panel on port 8765 whether it was running. On the PC they
  would have shipped into `E:\Astro Image Data` on every run, and sent
  Explorer's "Eject" to drive C:.
- **Test mode.** Setting `ASTRO_TEST_ROOT` to a folder marks a test run.
  The engine, panel, watcher and install check then:
  - keep every default inside that folder, including a pretend home;
  - stop before reading or writing anything if a setting points outside it;
  - never look at the real `/Volumes` or real drive letters;
  - never use port 8765;
  - write dialogs, notifications, Finder labels, ejects, share mounts,
    "open", PowerShell and the browser to a log instead of doing them.
  Every destructive step that follows a path from the ledger or the camera
  (ship, merge, renumber, discard, SAFE clear, tidy, previews, receipts)
  checks that path as well, including where a linked folder really leads.
- **One test environment.** Every test run starts from a short list of basic
  settings and a new temporary folder. Nothing else comes from the real
  shell or computer.
- **The one-time move of the pre-July folders** no longer moves into a folder
  that an environment variable points at. A test's temporary mirror did
  exactly that. A mirror chosen in `config.json` still counts.
- **The panel and the install check** read the panel's port from
  `ASTRO_PANEL_PORT` (the panel when `--port` isn't given), as the Windows
  watcher already did. A value that isn't a number now means the usual 8765
  everywhere, where it used to stop the watcher.
- **`/api/ping`** now names which panel is answering, so a test only talks
  to its own panel.
- **Test fixes:**
  - W1's install check failed on every Mac, because it filled its pretend
    install with the Windows file list.
  - Four tests fed a stray "y" into the eject question.
- **New chain I1:** 60 checks that the protections work.

**Mac / Windows:** the same test mode on both. It replaces `osascript`,
`diskutil` and `open` on the Mac, and PowerShell, Shell "Eject" and
`os.startfile` on Windows. Tests never mount disks or create drive letters.

421 end-to-end checks (328 engine + 93 panel), all green on the Mac.

## 1.5.1 — 2026-09-24 — install check fix

- **The Mac's install check reported a false FAIL** for `astro-watch.py`.
  That file is the Windows watcher and the Mac installer rightly doesn't
  install it; the Mac's watcher is `astro-watch.sh`. `selftest.py` now checks
  for exactly what each platform's installer installs.
- The check names this machine's ship log with the right separator on the
  Mac (it printed `_verify\shipped.jsonl`).
- New W1 checks compare the install check's file lists with
  `install-scripts.sh` and `install-windows.ps1`, and run the check from an
  installed folder rather than the source folder. That is how this slipped
  through: the check had only ever been run from the source folder.

**Mac / Windows:** same version on both; nothing else changed.

355 end-to-end checks (268 engine + 87 panel), all green.

## 1.5.0 — 2026-09-24 — the Windows 11 edition

The importer now runs on **Windows 11** as well as the Mac: one codebase,
one version number, the same capabilities. Everything that differs by
platform lives in one small layer at the top of the engine plus each
platform's installer and watcher. `PARITY.md` lists every capability and
setting on both, and the rules that keep them in step.

**Windows 11**
- Cameras arrive as drive letters and are recognised by what is on them:
  `Autorun\` is the ASIAir, `MyWorks\` is a Seestar.
- `Install on Windows.cmd` / `install-windows.ps1` needs no administrator
  rights. It:
  - finds Python and adds astropy if missing;
  - copies the importer to `%LOCALAPPDATA%\BrettjoAstro\bin`;
  - starts the camera watcher at logon (`astro-watch.py`);
  - puts **Restart FITS Importer** on the Desktop;
  - schedules the ship to `E:\Astro Image Data` at 09:30 and 21:30 (the
    Mac's run at 09:00 and 21:00) when that folder exists;
  - points an existing archive-sweep task at the new sweep, and updates the
    old sweep.ps1 in place so a task it can't see still runs the new one.
- Frames land on the C: workbench (`Documents\Astro`) and are shipped into
  the archive on E:, exactly as the Mac's ship does over the share.
- Windows toasts, Shell eject, console versions of the Terminal fallbacks,
  and `selftest.py` to check an install (on the Mac too).
- Windows pitfalls handled:
  - `os.kill(pid, 0)` *terminates* a process on Windows, so the lock's
    liveness check has its own safe version.
  - The consoles default to cp1252, so everything runs in UTF-8 mode.
  - pythonw has no console, so output goes to a log.
  - Empty card readers could pop "insert a disk" dialogs; these are
    suppressed.
  - Drive-root paths (`F:\`) are handled in the delete containment checks.

**Both platforms**
- **One computer ships into the archive at a time:** a lock on the archive
  (`_verify\ship.lock`), per-machine partial files, and each ship-log row
  written before its frame is stamped, so no frame is shipped without being
  swept.
- **Each computer keeps its own ledger:**
  - A `machine.json` identity per computer.
  - A mirror folder is owned by one machine; the importer refuses to publish
    into another's, and refuses to restore another computer's ledger unless
    you confirm it's the same computer, rebuilt.
  - Per-machine ship logs on the archive (`shipped.jsonl` for the Mac,
    `shipped-pc.jsonl` for the PC).
  - The PC's receipts carry `-pc` in the name.
- `--export-settings` / `--import-settings` carry custom target names, the
  never-import list, the scope table and portable config keys to the other
  computer. They add what's missing, never overwrite, and never touch the
  ledger.
- `--version`; the panel shows the same version as the engine.
- Ledger keys are always `/`-separated, so a Windows ledger describes a card
  exactly as a Mac ledger does.
- The PC sweep reads every `shipped*.jsonl` with shared reads. It writes
  UTF-8 even under Windows PowerShell 5.1, never stops on a malformed row or
  an unparseable name, and refuses any path that leaves the archive. It
  writes sizes as numbers, and the ship's read of `verified.jsonl` skips
  stray lines and accepts a size written as text.
- Review leftovers closed:
  - The astropy hint names the Python that's actually running.
  - The macOS disk-access hint points at the importer's own app first.
  - The no-ledger scan message matches the new first-run flow.

**Mac / Windows:** identical except where `PARITY.md` lists a difference by
design: Finder tags, the watcher's notification wording, macOS permissions,
and the Terminal dialogs.

352 end-to-end checks (265 engine + 87 panel), all green, including the new chain
W1 that simulates the Windows drive-letter layer. The PowerShell scripts parse
under PowerShell 7 and the sweep was run against a test archive. Not yet run on
real Windows: `selftest.py` and both suites on the PC are the first step
after installing there. (Since 1.5.2: never run the 1.5.0 or 1.5.1 suites
on a real Mac or PC. They have no test mode; run 1.5.2's or later.)

## 1.4.3 — 2026-09-24

The five-persona review of 1.4.2 (owner, data-safety auditor, maintainer,
security reviewer, new user) found two ways the SAFE clear could delete the
only copy of data — both older than 1.4.2 — plus a panel that sometimes said
"backed up" when it wasn't. This release fixes them. Each data-safety finding has a
regression test that fails on 1.4.2 and passes here.

**Data safety**
- **Two Seestars on the same target no longer share a ledger row.** Rows were
  keyed by the camera path alone; two units stamping a sub in the same second
  (at the same size, when the sensors match) made the second camera's frame
  read "already imported" — never copied, then cleared as SAFE — or overwrote
  the first camera's row. Every lookup is now camera-aware; the first camera
  keeps its row, another camera's row for the same path is kept beside it.
- **One stack per stacking *session*, not per night.** A second session on the
  same night — after a filter change, or a restarted stack whose N began
  again — was treated as "outranked", never copied, and cleared. A stack now
  only supersedes another when it continues it: same night, exposure and
  filter, a higher N *and* a later time. `--tidy-stacks` uses the same rule.
- **The SAFE clear checks again at the moment it deletes.** The panel's card
  can wait an hour; if the camera is swapped meanwhile, nothing is deleted.
  After a Yes the camera is re-identified, every folder re-checked, and only
  the files that passed are removed — never a blind folder delete.
- **A stack the camera re-saves in place at the same size** is recognised
  (the camera's file time is recorded at import), copied again, and never
  cleared while the Mac holds the older bytes.
- **Every command that writes the ledger takes the import lock** and re-reads
  the ledger under it (`--tidy-stacks`, `--merge-days`, `--renumber-day`,
  `--set-filter`, `--unbaseline`, `--refresh-metadata`, `--restore-ledger`,
  `--skip-target`/`--unskip-target`); each save uses its own temp file.
- `--no-checksum` copies are no longer "verified" (so they can't clear the
  camera). A new frame at a path you once discarded is checked by fingerprint,
  not name and size. Discard records left "still on camera" by a crash settle
  on the next scan. A card with no readable FITS (identity guessed) never flags
  another camera's frames as cleared. An unreadable ledger is never published
  over the mirror. `--clean-source-previews` is gone — it deleted JPEGs from
  the ASIAir, which this tool promises never to touch.
- Typed target names can't become paths (no `/ \ : < > " | ? *`, no leading
  dot), `--ship` refuses any path that would leave the archive, and a camera
  folder named `.._sub` is not a target.

**Discard and clear**
- A discard on a **mix** now offers exactly the never-backed-up files and
  leaves the backed-up ones (tonight's cloudy frames on a target whose earlier
  nights are imported; stray JPEGs beside imported subs) — 1.4.2 refused,
  which left no way out on the panel.
- Discard reaches mosaic panel sets and mode folders (Lunar, Solar, …) by
  their camera folder name.
- **clear…** on any row the panel shows as backed up runs the SAFE clear on
  demand; the SAFE card now lists the folders and says what SAFE means.
- The never-import question after a discard now says what it really does
  (every *future* session would be skipped); the panel lists never-import
  targets that have new frames under "NOT backed up", with **import again**.

**Panel**
- Row pills come from the SAFE check: a target with an orphan JPEG or a failed
  copy says **NOT backed up · N files**, never "backed up". "All backed up"
  only appears when it's true. Imported panel sets and mode folders stay listed.
- The panel only accepts requests from its own page: exact origin (another
  localhost port is refused), JSON only, a per-launch token, answers must
  name their card; it can't be framed by another site; bodies are capped and
  type-checked.
- Card titles say what they're asking; no raw `[y/N]`; Enter/Escape work;
  focus lands on the safe button; a banner confirms a discard or clear; the
  result line never shows a previous operation's verdict.
- "Panel disconnected" no longer flashes after every scan (a JavaScript error
  wiped the scan time). Works at phone width; muted text and the red button
  meet contrast guidelines; screen-reader labels on every row action.
- A first-time user can import from the panel with no ledger (the first import
  starts one); the baseline is now clearly "only if you already have copies".
  "Refresh report" works without a camera.

**Filing and reports**
- An import that brings two nights of subs files them as two Day folders.
- The report's first block is labelled as the ASIAir's; discards list the
  nights they were shot.
- Watcher, panel and Terminal-fallback logs moved from `/tmp` to
  `~/Library/Logs`; the watcher's state to Application Support.

**Install and docs**
- `INSTALL.md` is now a newcomer's install guide; Brett's PC runbook is
  `PC-SYNC.md` and is optional. The ship agent is installed only when an
  archive URL is configured (or it was already installed); the example
  config no longer carries Brett's share address.
- The installer survives `|` or `&` in your home path; restarting only stops
  the running panel, never an editor with the file open.

339 end-to-end checks (252 engine + 87 panel), all green. New chain S22 and
panel checks T13–T14; T8 extended for the new request rules.

## 1.4.2 — 2026-09-24

Two things Brett asked for twice, and the ship log moved somewhere that
survives a reboot.

- **JPEG previews are no longer imported.** The S50 Pro writes a JPEG beside
  every sub; since 1.3.0 each one was copied, verified, ledgered — and from
  1.4.0 shipped to the PC — as a "rider" (about 2,250 so far, 734 from one
  Elephant Trunk mosaic). The rule now: *a JPEG that is a preview of a proven
  frame is not data.* A preview whose FIT twin (same name, same folder) is
  ledger-verified is not imported, not shipped, and does not block the SAFE
  cleanup offer. A JPEG with **no** FIT beside it is the only copy of
  whatever it shows: it is never silently ignored — it is listed as "on
  camera, NOT handled" on the panel, in the report and in the watcher's
  attention count, and it keeps its folder out of SAFE. The stack's own JPG
  and Solar/Lunar/Planetary/Scenery JPEGs still import as before. Riders
  already in the ledger stay where they are (nothing is deleted) and simply
  stop shipping. `SEESTAR_IMPORT_SUB_JPEGS=1` in config restores the old
  behaviour.
- **Discard: delete a Seestar target from the camera without importing it.**
  For the three-frames-before-cloud nights. A quiet *discard…* link on each
  Seestar target row (and `--discard "<target>" [--night YYYY-MM-DD] [--reason
  "..."] [--dry-run]` in Terminal). It is the one path in the tool that
  destroys frames with no backup, so: Seestar only — the ASIAir is refused
  outright; it sorts the target's files with the same gate the SAFE cleanup
  uses, and if *everything* is already backed up it simply hands over to the
  ordinary SAFE clear (default No) — until now that offer only ever appeared
  at the end of an import, so a declined one could never be reached again;
  a mix of backed-up and never-backed-up files is refused untouched, with
  the way forward (`--night` for the unimported night, or import first); a
  red card that says what the files are and
  that they were never backed up; confirmation by **typing DISCARD** — a
  click or a "yes" is not enough; every file is hashed and recorded in the
  ledger's separate `discarded` register *before* it is deleted. Nothing in
  that register ever counts as backed up; the report lists it under
  "Deliberately discarded from camera (NEVER backed up — by your choice)";
  and if the same bytes ever turn up again they are recognised, not offered
  as new. After a whole-target discard it offers to add the target to the
  never-import list. Refused, too, before a first import has created a
  ledger — the ledger is what remembers a discard.
- **Target rows say what the files are.** A Seestar row used to read "1
  frames · 47 MB" for a 458-sub stack. Rows now read, for example, "3 subs
  (1.5 min integration)" or "1 stack of up to 458 subs", with the unit
  ("stack", "frames") beside the size.
- **Ship log moved to `~/Library/Logs/astro-ship.log`.** `/tmp` is wiped on
  reboot, which is what lost the evidence after the September power cut. The
  installer now writes the ship agent with your home path substituted.

Not in this release, despite the 22 Sep runbook: clearing the ~3,700 Teddy
Bear "missing on Mac" ship warnings. Those are bookkeeping for frames the
rescue kit already put on E:; the fix depends on the PC sweep's records and
moves to 1.4.3.

**Hardened after an adversarial review of this release** (before it left
the building):
- The preview exemption applies only to per-sub previews in a `_sub`
  folder, and only with riders off. A Lunar/Solar JPEG is data — if its copy
  fails, the folder stays NOT SAFE (the first draft would have cleared it).
  The FIT twin is matched whatever the extension's case (`.FIT`).
- Discard picks its target by the camera folder name (`M 76_sub`), which is
  unique on the card; the panel shows the link only on DSO target rows (not
  on a mosaic's panels row or a Lunar/Solar row, whose names can collide).
  A typed name that matches two targets is refused with the folder names.
- Discard refuses if a second Seestar is mounted, or if any folder or file
  it would delete resolves outside the camera (a link on the card).
- Every discard record is written "still on camera" and flipped only after
  its delete succeeds. A delete that fails is reported as PARTIAL (exit 1),
  the frame keeps showing as new work, and the report doesn't count it.
- A discard record only hides frames from the camera it came from.
- On the panel, the first answer to a question card wins; a double click can
  no longer overwrite a typed DISCARD (or be overwritten by one).
- A folder literally named `_sub` is not a target (it once adopted the whole
  MyWorks folder); it is reported as not handled.
- Integration adds up each sub's own exposure, so a mixed 10 s / 30 s night
  reads right.

301 end-to-end checks (234 engine + 67 panel), all green. New chains S19
(previews), S20 (discard, including the SAFE hand-over, the mixed case and
every review fix) and S21 (what the preview exemption may not cover); S16
kept as the opt-in rider path; panel checks T10–T12.

## 1.4.1 — 2026-09-19

Hardening from the first real ship (11,261 files), which met a power cut
half way through.

- **A stale share is now detected.** After the PC went down, the SMB mount
  still listed folders from cache but refused writes, and the ship run died
  with a traceback on `makedirs`. The reachability check now also writes and
  removes a scratch file under `_verify`, so a dead mount reads as "not
  reachable" and the run is a quiet no-op. If the share dies mid-run, the run
  stops cleanly; what shipped is recorded, the rest waits.
- **Frames moved out of their Day folder are found.** The ledger says where a
  frame was put; Collect Lights or a hand tidy may have gathered it into a
  flat `lights/` folder since. `--ship` now looks for the file by name and
  size anywhere under the target folder before calling it missing. On this
  archive that turns 5,161 "missing on Mac" lines into shipped frames,
  including the whole ASIAir July to August run (Ced 214, Middle Heart, Veil,
  Fish Head, Lion) that had never reached the PC.
- **Targets match by name when the camera's token differs.** `LDN 1163 -
  Lion Nebula` now joins the archive's `Lion Nebula (Sh2-132)` rather than
  opening `Lion Nebula (LDN 1163)`; `C 9 - Cave Nebula` joins
  `Cave Nebula (Sh2-155)`. A display with no separator that contains an
  existing folder's code (`SH2-171 Teddy Bear`) also matches. Generic names
  (Globular Cluster, Open Cluster) never match by name. This is a stopgap
  until the shared targets table; folders already created by 1.4.0 under the
  old rule are left where they are.
- Resuming after an interruption is unchanged and safe: the ledger is saved
  every 50 files, `shipped.jsonl` is appended only after a verified copy,
  and a re-run adopts anything already on the archive with matching bytes.

249 end-to-end checks (193 engine + 56 panel), all green. New chain P4 pins
both the moved-file lookup and the name match.

## 1.4.0 — 2026-09-19

The Mac and the PC stay in sync on their own.

The Mac takes frames off the cameras and holds the ledger; the Chillblast
holds the archive and does the processing. Until now the gap between them
was crossed by hand, one bespoke copy at a time. 1.4.0 makes it a standing
part of the tool.

**`--ship` (Mac).** Files every frame that is verified on this Mac and not
yet verified on the archive into `E:\Astro Image Data` over the mounted
share (`/Volumes/AstroImageData`). Ledger-driven, so it needs no folder
scan and cannot be fooled by frames you have flattened into `lights`
folders by hand. The archive's own naming and numbering win: a target that
already exists there is reused whatever the Mac calls it; a night that
already has a Day folder there is merged into it; a new night takes the
next free number. So `M 27 - Dumbbell Nebula` on the Mac lands in
`S30P\Dumbbell Nebula (M 27)\M 27_sub Day 3\`, and the ASIAir's
`lights\<target> Day N` level becomes the archive's flat
`ZWO Askar Scopes\<Name (CODE)>\<Name (CODE)> Day N\` (mosaic panels keep
their panel folder). Loose stacks stay loose at the target root, mode
folders (Lunar, Solar...) go to the scope root, anything else goes to the
`_Working Files` shelf. Every copy goes through a `.partial` name, is read
back from the share and compared to the ledger hash, and only then is the
entry stamped `archiveLocation` + `archiveShippedAt` and a line appended to
the archive's `_verify\shipped.jsonl`. A file already on the archive with
the same bytes is adopted; one with different bytes is reported and left
alone. Nothing is deleted anywhere, ever. `--dry-run` lists the plan.
Quiet no-op when the share is not mounted.

**Runs by itself.** After every import, while the lock is still held, the
engine ships what just arrived if the share is up (`--no-ship` to skip).
A new LaunchAgent, `com.brettjohnson.astro-ship`, runs `--ship` at 09:00 and
21:00 (and on wake if the Mac slept through one). With `ASTRO_ARCHIVE_URL`
in `config.json` the engine mounts the share on demand via Finder and the
keychain, so the connection does not have to be kept open. The installer
loads the agent.

**The PC verifies independently (`pc\sweep.ps1`).** A scheduled task (at
logon and 03:30, `pc\install_sweep.ps1`) re-hashes every shipped file from
E: in a fresh process and appends the good ones to `_verify\verified.jsonl`,
the bad or missing ones to `_verify\problems.jsonl`, and a summary to
`_verify\status.json`. The Mac's next `--ship` reads `verified.jsonl` and
stamps `archiveVerifiedAt`. That stamp, not the Mac's own read-back, is
what "Safe" will mean from here on. The ship report ends with the count of
frames cleared from a camera and not yet PC-verified: the number that
should read zero.

**Known in this release.** Back-catalogue ledger rows (origin `backfill`)
are skipped; `--repoint` will reconcile them against the archive by hash
later. Frames you have moved by hand out of their Day folders on the Mac
are reported as "missing on Mac" and skipped (they are already on the
archive from the Cyprus import; the same `--repoint` will stamp them). The
Mac's own Day numbering can put two nights of one import run in one Day
folder; the archive numbering corrects that on the way in. Target naming
falls back to the `Name (CODE)` rule when no matching archive folder
exists; the shared targets table will replace that rule.

247 end-to-end checks (191 engine + 56 panel), all green. New chains P1 to
P3 pin: dry run names the archive target and copies nothing; a same night
merges into the archive's existing Day and a new night takes the next
number; stacks land loose; pre-existing archive files are untouched; ledger
stamps and `shipped.jsonl` lines per file; a `filed` receipt; re-run ships
nothing; `verified.jsonl` from the PC stamps exactly the listed files;
nothing on the Mac is deleted or moved; an ordinary import ships by itself
when the share is up; ASIAir frames take the archive's flat Day convention;
an import with the share down neither ships nor complains; `--ship` on an
unreachable share is a quiet no-op; a conflicting
archive file is reported, left untouched and not stamped.

## 1.3.1 — 2026-09-17

One stack per night, and the archive is never pruned.

**The bug this closes (data loss, live).** Since 1.0 the Seestar import kept
only the single highest `Stacked_N` per target and then deleted every other
`Stacked_*.fit` (plus JPG and thumbnail) at the destination whose name
differed. Two consequences: the stack from every earlier night was removed
as each new one arrived, so "Day 1's stack, Day 2's stack" never existed on
disk; and because the camera's `N` restarts when a project is recreated after
a clear, a fresh low-N stack would have deleted the archived cumulative stack
of all the nights before it, silently, logged as one grey line. Reported by
Brett on 12 Sep 2026 (`Importer_Backlog.md` item 3).

- **Never delete at the destination.** The removal loop is gone. An import
  only ever adds files to the archive. Deletion is Brett's hand.
- **One keeper per observing night.** Stacks on the camera are grouped by the
  night in their filename stamp (noon-to-noon, the same rule as subs) and the
  highest `N` within each night is imported and verified. Different nights'
  stacks coexist at the target root under their own stamped names.
- **Ledger entries for stacks carry `night` and `subCount`** (the camera's
  running N), so the archive can answer "how deep was each night's stack"
  and the dashboard can chart integration growth for free.
- **Receipts list the per-night stacks** (`sessions[].stacks[]` with night,
  subCount, filename). `stackedCount` stays as the overall highest.
- **Same-night supersession is reported, never acted on.** When a later
  import brings a higher `N` for a night that already has an archived stack,
  the older one is left in place and named in the log.
- **`--tidy-stacks`** lists archived stacks outranked by a higher stack from
  the *same* night in the same target folder and offers to remove them (and
  their JPG siblings). Typed `DELETE`, default keep, `--dry-run` lists only.
  Ledger rows are kept and marked `tidiedAt`, never removed. Stacks from
  different nights are never offered.
- **SAFE gate exemption narrowed to match.** A stack on the camera is only
  treated as disposable when a higher stack from the *same night* in the
  same folder is itself ledger-verified. The old exemption was per directory
  and unconditional. Milky Way folders still never exempt (one keeper per
  session).
- **Receipt filenames can no longer collide.** Two runs inside the same
  second (a quick re-run) used to overwrite each other's receipt; a `-2`
  suffix now keeps both.

232 end-to-end checks (176 engine + 56 panel), all green. New chain S18
pins: both nights' stacks archived and the same-night loser not; ledger
night and subCount; SAFE not blocked by a verified-outranked same-night
stack; archived stacks survive an import whose camera stack has a lower N;
nothing ever logged as removed; same-night higher stack imported with the
older reported and left in place; `--tidy-stacks` dry-run lists only the
same-night loser, a non-DELETE answer keeps everything, DELETE removes it
and marks the ledger row.

Already on the PC archive: the E: layout has always allowed several loose
`Stacked_*.fit` per target, so earlier nights' stacks may still exist there
even where the Mac copy lost them. Worth checking before assuming history
is gone.

## 1.3.0 — 2026-09-05

The Seestar S50 Pro joined the family — the fourth camera, and the second
dual-camera model (260mm f/5.2 telephoto + 63° wide-angle, both 4K). Before
release, the whole application went through two adversarial review rounds
(an astrophotographer's eye and an engineer's eye); everything they caught
is fixed below.

**S50 Pro**
- Recognised from its FITS identity with the Pro check deliberately ahead of
  the bare-S50 check (the original-S30 lesson: a Pro variant must never be
  misfiled into its base model's tree). Spacing/case variants all map to the
  same camera, and token matching is bounded so "S50 PRO-anything-else" can
  never sneak in.
- Its **own destination tree** (`Seestar S50 Pro/`), own per-target day
  numbering, own presence tracking — four cameras, four clean stories.
- Four-worlds modes (Lunar / Solar / Planetary / Scenery, photo and video)
  import — and not just for the S50 family: **every** model now backs up
  whatever mode folders it carries (an S30 Pro's Moon shots were silently
  ignored before; review finding).
- Reconcile/verify walk the new tree; Milky Way pairing, night continuation,
  SAFE cleanup, and the panel inherit the new camera automatically.

**Identity honesty (review findings)**
- Model detection now takes **one vote per project folder** instead of
  trusting the first FITS file `os.walk` happens upon — a stale leftover
  from another camera can no longer classify the whole volume.
- **Mixed identities on one volume refuse the import** outright, naming the
  folders; an **unrecognised identity refuses** rather than guessing a tree
  (a ledger that never forgets must never memorise a wrong camera).
- MyWorks folders this tool does not understand are **loudly listed** — on
  the panel, in the report, in the watcher summary — as "on camera, NOT
  backed up", instead of hiding behind "Nothing new. Every frame is backed
  up." A second mounted Seestar is announced too (one camera at a time).
- Volume discovery now matches any `/Volumes/Seestar*` name, so a unit that
  mounts as "Seestar 1" (or a future model's own name) is still found.

**SAFE now means every file (review finding, the big one)**
- The cleanup gate previously ignored JPEGs and unknown file types when
  deciding a folder was SAFE — it could delete a Solar shot's JPEG that had
  never been backed up. Now **every file gates** (only camera thumbnails,
  macOS litter, and superseded stacks are exempt), Solar/Lunar/etc. **JPEG
  siblings are imported, verified, and ledgered** like any frame, and the
  stacked keeper's JPEG rides along verified instead of best-effort.
- Clearing a folder flags **only the scanned camera's** ledger entries —
  relpaths repeat across Seestars, and one unit's cleanup must not falsify
  another's presence record.

**Panel + engine hardening (review findings)**
- The panel server now refuses requests with a non-local Host or foreign
  Origin (drive-by-POST / DNS-rebinding shield), and every answer carries
  the id of the question it answers — a stale click can never resolve a
  later, more dangerous card.
- Panel "Report" takes the same lock as imports (a report save can no longer
  race a running CLI import); the lock itself is created atomically.
- Ledger writes fsync before the atomic rename; a corrupt `ledger.json`
  recovers loudly from its `.bak` instead of falling through to a baseline
  offer.
- Milky Way sessions now use the same ledger-aware, night-continuing Day
  numbering as everything else (an interrupted MW import resumes into the
  same night; archiving MW folders no longer restarts numbering).
- Unparseable calibration filenames in `Autorun/` force a NOT-SAFE verdict
  and are named in the report (they used to vanish from the arithmetic).
- Non-DSO modes appear as ordinary tickable rows on the panel — no more
  invisible riders on an import — and `--targets` governs them too.

**Second review round (fresh adversarial pass on the revision)**
- **Fixed a data-loss bug the first revision introduced**: the SAFE gate's
  superseded-stack exemption was wrong for Milky Way folders, which hold one
  keeper *per session* — an unledgered lower-N keeper could have been
  deleted on a Yes. MW/panel/mode folders now never exempt stacks; only DSO
  project dirs (where import itself enforces keep-highest) do. A test
  reproduces the exact scenario.
- Stack/keeper JPGs are registered in the scan's relpath set, so a report
  right after an import can no longer falsely mark them "cleared from
  camera"; the report's per-target SAFE verdict now runs the same
  every-file walk as the cleanup gate; a blocked folder **names** the
  unproven files instead of going quiet.
- **Stack-only projects import** (sub-frame saving is OFF by default on
  Seestars): a project folder with `Stacked_*.fit` and no `_sub` sibling
  imports through the normal path — naming, keep-highest, JPG rider.
  (MilkyWay stack-only folders stay visibly "NOT handled" — their
  per-session keepers don't fit keep-highest.)
- Identity votes filter AppleDouble litter *before* sampling (a Finder-
  touched card could burn the tries and fall back to a guess); loose root
  FITs vote too; the refusal is a clean message — never a traceback — on
  every path (import, --baseline, --pick), and the panel keeps scanning the
  other camera.
- The watcher notification and the panel's green banner no longer say "all
  backed up" over unhandled folders (new ATTENTION count in the scan tags);
  project-dir matching is exact ("M 8" can no longer adopt "M 81"'s
  folder); non-.fit strays in Autorun weigh on its verdict; reconcile can
  upgrade baselined JPEG/video media; --pick lists mode folders and
  --targets accepts both their names; the destination preview shows mode
  imports; Origin "null" is refused; a corrupt ledger with no usable .bak
  refuses to baseline over itself, and a recovery no longer overwrites the
  good .bak.

**First light (2026-09-05, 724 frames, flawless identity) taught us one thing**
- The S50 Pro writes a **JPEG preview beside every sub** — no earlier Seestar
  did. The every-file SAFE gate caught them on night one (refused cleanup and
  named all 724, exactly as designed). Now they import as **verified,
  ledgered riders** into their sibling FIT's Day folder — including catch-up
  for FITs imported before this existed (a ledger sibling lookup supplies
  the right Day folder, so a later night can never misfile them). Its sub
  names also carry the filter (IRCUT/LP) — first Seestar to tell us.
- JPEG-only and stack-only work now shows as an importable row on the panel
  and in the picker, and counts in the watcher summary.
- The S50 Pro also **re-saves its stack after a session** (an annotation
  pass on shutdown). A camera stack that changed since it was ledgered is
  now re-copied atomically and re-verified — before, it was skipped and the
  SAFE gate (rightly) blocked the folder forever. MW keepers get the same
  treatment.
- The panel's Activity log folds ANY progress bar into one updating line,
  matched by shape rather than a hardcoded label list (the 319-stacked-
  JPEG-bars incident).

222 end-to-end checks (166 engine + 56 panel), all green — including the
fourth-camera chain, the every-file SAFE gate with the MW-keeper repro,
camera-scoped clearing, the identity refusals, MW night continuation,
stack-only imports, JPEG riders fresh + catch-up, the re-saved-stack
refresh, and the panel's Host/Origin and stale-answer shields.

## 1.2.0 — 2026-08-18

A second Seestar joined the family and a yanked USB cable taught the importer
some manners.

- **Original Seestar S30 support**: detected from its own FITS identity, with
  its own destination tree (`Seestar S30/`), its own per-target day numbering,
  and its own camera-presence tracking — two Seestars shooting the same target
  never interleave. Proven live on first contact: five targets, clean scan,
  correct tree.
- **Night continuation for Seestar imports**: an interrupted/resumed import
  now lands in the *same observing night's* Day folder instead of fragmenting
  one night across several (the rule the ASIAir path always had).
- **Repair commands**: `--merge-days "<target>" N M …` folds split Day folders
  back together (files moved, ledger rewritten, empties removed, root-dwelling
  stacks left in place); `--renumber-day "<target>" FROM TO` renames a Day and
  its ledger entries to close numbering gaps.
- **Friendlier install**: a double-clickable
  `Install BrettjoAstro FITS Importer.command` for the download-ZIP route — no
  terminal, no git required.
- **HOW-IT-WORKS.md**: the entire logic in plain English for astronomers —
  the backup-first promise, the ledger, Day folders, calibration consent,
  what SAFE means, and what can never happen.

179 end-to-end checks (133 engine + 46 panel), all green — including a
two-Seestar simulation and the interrupted-night resume.

## 1.1.0 — 2026-08-14

Two weeks of nightly real-world use (a Mac rebuild included) fed straight back
into the tool.

**Panel**
- Calibration **pairing preview with consent checkboxes**: the scan runs the real
  matching gates and shows which bias/dark/flat sets pair with which target;
  everything pre-ticked, unticking skips the link (frames still back up), and
  ticked pairings import with no interruptions. Only questionable pairings still
  ask — and the question now names the set, its date and rotation versus the
  lights' ("self-describing cards").
- **"Where files will land"**: live destination tree computed by the same
  Day-numbering code the import uses; updates as you tick. Tests pin that the
  preview equals the folders the import then creates.
- One-page app layout (page never scrolls; panes do), camera storage as a live
  header meter, wider Activity log with hanging indents and `~`-shortened paths,
  date-ordered target and inventory lists (newest first, last-shot dates shown),
  calibration summary card with new-set breakdown, collapsible backed-up
  inventory.
- **Completion banner** (frames, targets, duration — survives rescans until
  dismissed), tab-title flip, and a macOS notification with chime.
- Scope badges read the *incoming* frames' focal length, so multi-rig targets
  are labelled by tonight's setup, not their history.

**Engine**
- `--set-filter "<target>" "<filter>" [--night YYYY-MM-DD]` records the true
  glass when the ASIAir filename carries no filter token.
- Panel pre-consent map (`CAL_DECISIONS`) honoured at link time; CLI behaviour
  unchanged when empty. Probation-mark hygiene between match runs.

**macOS permissions, solved properly**
- All launchers prefer **python.org Python** when installed (Apple's Python is a
  platform binary: silently denied removable-volume access from background
  launches and never allowed to ask; python.org Python asks once).
- New **app wrapper** (`BrettjoAstro FITS Importer.app`) — ad-hoc signed by the
  installer — gives the panel a stable, grantable identity; the watcher launches
  the panel through it.
- Desktop **Restart FITS Importer.command**: one double-click, Terminal context,
  always works.
- The panel's permission hint now names the exact binary macOS is blocking.

**Watcher**
- Camera *swaps* always announce (flap guard now applies per camera set, not
  globally); honest notification wording when the pre-scan is blocked; panel
  launches route through the app wrapper when present.

**Installer v5**
- Installs and signs the app wrapper, installs the Desktop restart button,
  checks astropy against the preferred Python, documents the permission model.

166 end-to-end checks (120 engine + 46 panel), all green.

## 1.0.0 — 2026-07-25

First public release as **BrettjoAstro FITS Importer**.

- One engine, one ledger, one panel, one watcher for ZWO ASIAir **and** Seestar (S30 Pro / S50)
- SHA-256-verified, crash-safe copies; lifetime ledger; honest backup report; HTML dashboard
- ASIAir: per-scope recognition, calibration library with configuration-matched hard-links,
  ask-before-linking gate for questionable flats, mosaic support, backup-of-record stance
- Seestar: CREATOR-based model detection, full MyWorks semantics, Milky Way ↔ DSO session
  pairing, keep-highest stacks, S50 non-DSO modes, SAFE-aware cleanup (default No)
- Generalised for any Mac: $HOME-derived paths + optional config.json overrides
- 136 end-to-end checks against simulated cameras
- Proven on real hardware the day of release: 686-frame Seestar import, verified and
  safely cleared from the camera
