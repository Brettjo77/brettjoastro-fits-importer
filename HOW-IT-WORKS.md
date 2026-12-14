# How it works — in plain English

*No code in this document. This is the logic of the BrettjoAstro FITS Importer,
written for astronomers rather than programmers.*

---

## The one promise

Every decision in this tool flows from a single rule: **a frame only counts as
backed up when the copy on your Mac has been proven, byte for byte, to match
the camera.** Not "the copy finished without an error message" — proven, by
reading the file back off your disk and comparing its cryptographic
fingerprint (SHA-256) with the original. Until that proof exists, the tool
treats the frame as *not backed up*, whatever else may have happened.

Everything else — the ledger, the reports, the cleanup offers, the refusal to
ever delete from the ASIAir — is that promise applied consistently.

## What happens when you plug a camera in

A small watcher notices the drive mount, sends a notification, and opens the
control panel in your browser. (The panel itself is always running, from
1.7.4: the watcher starts it when you log in and brings it back if it stops,
so `http://127.0.0.1:8765` and the Observatory are there camera or not.)
The panel scans the camera — reading only —
and shows you three things: which targets have new frames (newest night at
the top), which calibration frames would pair with them, and a preview of
exactly which folders the import would create. Nothing has been copied yet;
you are looking at a plan, not a result.

You tick what you want, press Import, and watch. If the tool needs a decision
from you — naming a new target, or linking flats it isn't sure about — it
asks in plain language and waits. When it finishes you get a green banner, a
chime, and a report you can trust.

## The ledger — a memory that never forgets

At the heart of the system is one file: the **ledger**, a lifetime register of
every frame ever imported — its fingerprint, exposure, night, camera, filter,
and where it went. Entries are *never deleted*. When you archive a finished
target off your Mac, its history stays in the ledger, which is why the tool
never re-imports things you archived, and why it can tell you months later
exactly what a given night produced.

The ledger lives in your Mac's Application Support folder, and a mirror copy
is continuously published to a second folder of your choosing. Point that
mirror at iCloud Drive (a one-line setting, and how the author runs it) and
even a full machine rebuild can't erase the tool's memory — tested by fire:
one full Mac wipe, zero history lost. Left at its default, the mirror is
another folder on the same disk: browsable, but not rebuild-proof.

## Day folders

Each target's frames are filed by *observing night*: `M 8_sub Day 1`,
`Day 2`, and so on. A night that gets interrupted — a yanked cable, a crash —
resumes into the **same** Day folder, not a new one; the Day number belongs
to the night, not to the import attempt — and an import that brings two
nights at once files them as two Days. Each camera numbers its own days,
so the same nebula shot on two telescopes keeps two clean, separate stories.

A Seestar also saves *stacks*. Every stacking session keeps its own: a later
stack that simply carries on the same session (same exposure and filter, more
subs) supersedes the earlier one, but a filter change or a restarted stack is
a new session with its own keeper — never "the biggest number tonight wins".
Stacks are only ever added to your Mac, never pruned by an import.

## Calibration — matched, then asked

For ASIAir sessions, the tool keeps a library of every dark, flat, and bias
you've ever shot, and pairs each night's lights with calibration that
actually fits. **Gain first, then date:** darks and bias must be at the
lights' gain (the gain of most of the night's frames, when it was changed
part way), and of the sets that fit, the one shot closest to the night is
taken. The sanity checks: a dark's exposure and sensor temperature; a flat's
filter, focal length, rotator angle and age (a meridian flip is the same
angle). A flat is not turned away for its gain, only noted (1.12.2). When a
set shot within three days of the night is turned away and an older one is
used, the import says which and why. `--relink-calibration "TARGET"` puts a
night right afterwards (1.12.1). Matching pairs are shown on
the scan card **before** the import, each with a tick-box — untick anything
you disagree with. Darks and biases are exact science and link quietly;
flats are where mistakes hurt, so a flat set that looks like it belongs to a
different setup stops the import and asks you directly, describing itself:
how many frames, what date, what rotation, versus what your lights used.

## What SAFE means

The Seestar fills up, and sooner or later you'll want to clear it. The tool
will only ever offer to delete a camera folder when **every single file in
it** is proven: copied to your Mac and fingerprint-checked there at import,
by *this* camera (two Seestars can write files with identical names), and
unchanged on the camera since — a stack the camera re-saved is copied again
first, beside the earlier copy (as `<name>__r2.fit`; no copy ever replaces a
file that is already there). When you say Yes, every file is read again on
the camera and compared with its fingerprint before it is deleted (1.19.3),
which takes about as long as the copy did. One unproven file makes the whole
folder NOT SAFE. That's what the
word SAFE means in the offer. The default answer is always No; nothing is
deleted without your explicit Yes. You get the offer after an import, and
any time after that from **clear…** on a row the panel shows as backed up.

Because that Yes can come a while after the question, the tool checks
**again** at the moment of deletion — the same camera still plugged in, every
file still proven — and deletes exactly the files that passed, nothing that
appeared since.

There is exactly one kind of file that doesn't have to be backed up itself:
a JPEG *preview* of a frame that already is. The S50 Pro writes a small JPEG
beside every sub; when the FIT it previews is proven, the JPEG isn't data,
so it isn't imported and it doesn't hold the folder back. A JPEG with no FIT
beside it is different — it's the only copy of whatever it shows, so it
counts like anything else, and the tool tells you it's there.

And when the camera holds something the tool does not understand — a new
firmware folder, a file type it has never seen — it says so, plainly, on
the panel and in every report: *on camera, not backed up by this tool*.
What it cannot read, it will never call safe.

The ASIAir is different: it is treated as a **backup of record**, and the
tool will never offer to delete anything from it, full stop.

## Binning a bad night

Some nights aren't worth keeping — three frames before the cloud came in, a
test slew, a target you'll never process. Importing those just to clear
them clutters the archive, so each Seestar row on the panel has a quiet
*discard…* link. It is the one place in the tool that deletes frames that
were never backed up, so it is built to be hard to do by accident: a red
card tells you exactly what the files are and that they have never been
backed up, and it only proceeds when you **type the word DISCARD** — a click
or a "yes" won't do. It never touches the ASIAir. And it only ever offers
files that were **never** backed up: if everything you picked is in fact
already backed up, it just offers the normal SAFE clear instead; if it's a
mix — tonight's three cloudy frames on a target whose earlier nights are
safely imported, or a few stray JPEGs — it offers exactly the never-backed-up
files and leaves the rest where they are.

Afterwards it may ask whether to never import that target again. Say yes
only if you mean it: *every* future session of it would then be left on the
camera. The panel lists anything on that list with new frames under its own
"NOT backed up" heading, with an **import again** button.

Even then, the tool doesn't forget. Before deleting anything it fingerprints
every file and writes it into a separate part of the ledger for things you
chose to bin — marked "still on the camera" until each delete actually
succeeds, so a file the camera refused to let go of is never counted as
gone. The report lists them under their own heading — never as
backed up — and if those same bytes (fingerprint and all) ever turn up on
the same camera again, they're recognised rather than offered as new.

## Several telescopes, one system

The same importer serves the ZWO ASIAir (recognising which telescope shot
each session from the optics' focal length) and multiple Seestars — S30 Pro,
original S30, S50, S50 Pro — each identified from its own files and given its own
folder tree, its own day numbering, and its own presence-tracking. Plug in
whichever camera you like; the tool works out the rest.

## Mac or Windows — or both

The same importer runs on a Mac and on a Windows 11 PC, built from one set
of files with one version number, so both do exactly the same things (the
few unavoidable differences, like how a plugged-in camera is noticed, are
listed in PARITY.md). On Windows a camera arrives as a drive letter, and the
tool recognises it by what is on it — an `Autorun` folder is the ASIAir, a
`MyWorks` folder is a Seestar.

Both computers import (since 16 Oct 2026 the author plugs the cameras into
whichever is nearer). Each computer keeps **its own ledger**. They are never
merged or shared: a ledger describes copies on *that* machine, and the SAFE
rule must never trust a copy that lives somewhere else. Each publishes to its
own mirror folder, writes its own ship log on the archive, and refuses to
adopt the other's ledger.

What ties them together is the archive. Each ship (and each import, discard,
merge and filter fix, when the archive is reachable) leaves that computer's
**record** there: `_verify\mac\ledger-snapshot.json` or `_verify\pc\…`, a
slim copy of its ledger rows saying what it holds and which copies were
verified, plus its calibration Library, what it binned with DISCARD, its
target names, its never-import list and its scope table. A scan reads the
*other* computer's record: a frame the other computer imported and verified
is not offered again, and its row says "already backed up by the Mac, verified
on the archive" (or "not yet on the archive"). Only a verified copy counts;
a baseline row proves nothing. Such a row has no clear and no discard button:
only the computer that holds the copy can clear the camera (its ledger is the
proof), so the panel says "clear it from the Mac". A target name the other
computer saved is used without the question. Settings can still be carried
over whole, with one export and one import.

In the author's setup the PC holds the archive (E:) and does its stacking on
a fast disk of its own (P:, from 1.12.0; C: before that). A Windows import
lands in the import folders there, like the Mac's does in Documents, and is
then filed into the archive on E: at once and verified there by the nightly
sweep. Nothing astro is kept on C: but the importer's own small records (the
ledger and the settings), which carry a note saying not to delete them.

Three guards keep it that way once the folders have been moved
(`--move-workbench`, INSTALL.md). An import or a Starfront pull is refused,
before anything is copied, when a landing folder is on the system drive,
when the import disk is not there or is not the disk the importer was set up
on (a marker note with an id sits in the import folder), or when the disk has
not the room for what is about to be copied plus 5 GB. A panel left open
across a change to config.json says so and imports nothing until it is
restarted.

## Filing into the archive

Each computer files its verified frames into the archive after an import
and twice a day: the Mac over the share (PC-SYNC.md), the PC from its own
import folders into E:. Calibration frames go with their lights, into the night's
`calibration` folder. The archive's own names and Day numbers always win,
whichever computer files: a night one computer started into a Day stays in
that Day, and a frame already there is adopted when its bytes match, never
copied twice. A Seestar stack re-saved under a name the archive already holds
with different bytes is filed beside it as `<name>__pc.fit` (or `__mac`).
Each ship also copies that computer's AstroLog receipts into its own
`_verify\…\receipts` folder on the archive.

From 1.7.0 no computer ever deletes, renames or writes over anything on the
archive. It creates each frame under its final name, only if that name is
free, then reads it back. Its log on the archive says "started" before each
frame and "shipped" only after the read-back matched. Because nothing needs
deleting, the share can be set up so that it *can't* delete anything there.

Then the PC checks. It re-reads every shipped frame from its own disk,
bypassing Windows' cache, and only that check makes a frame count as safe in
two places. Every night it also lists the archive and hashes new files, so
the Sync tab still to come can tell what is where. Every five minutes it does
what the Mac asked for and leaves a heartbeat, so the Mac can tell it's awake.

Only one computer files into the archive at a time. The one doing it holds a
lock and renews it every minute, so a lock left by a crash goes stale after
ten minutes instead of blocking the archive for hours.

## The line at the top of the panel

The top of the panel answers one question: are you safe? **Everything is
safe** means every frame you have cleared off a camera also has a checked
copy in the archive. Otherwise it counts the ones that don't yet: **N
frames only on the Mac** (*only on this PC* on Windows) are frames already
cleared from a camera whose one verified copy is still on this computer.
They drop out of the count once the PC's sweep has re-checked their copy in
the archive. Without an archive on another computer they stay in it,
because their only copy really is here. Hover over the count to read this
in a sentence.

From 1.10.2 the count is only of frames that are really on this computer (or that it can't look for). If the ledger also remembers frames that were cleared from a camera, are no longer on this computer and were never checked on the archive (moved or deleted by hand at some point), the line says so apart: *Everything on the Mac is safe · 421 frames in the ledger not found here or on the archive*. Those are not at risk on this computer; they are simply not anywhere the importer can see.

A new computer says *Nothing imported yet*. And if the tool can't read its
own ledger, the line says *Status unknown* rather than guess: it never says
safe when it can't tell.

## What you can delete from this computer

The Dashboard tab has a section called **Space on this computer**. It shows which folders the importer filed on this computer you can now delete. A frame counts as safe to delete only when the PC's sweep has re-hashed its copy in the archive and it matched. The Dashboard itself shows this computer's imports and the other computer's record together.

Everything else is kept:
- frames shipped but not yet re-checked
- frames that aren't in the archive
- frames that have changed since import
- anything in those folders the importer didn't file, such as your processing work

A folder is only ever called safe as a whole when everything in it is safe; otherwise the view names the Day folders that are. The importer never deletes anything from your Mac. You delete the green folders yourself.

## Astro Desk: what is still to process

The panel's **To process** tab (the Archive tab until 1.7.0) opens with the live list from `projects.json` (below): a search box, the stage chips, then the projects (1.17.0). Under it, folded shut, sits a list of every folder on the archive. A folder's state there comes from the live list when the folder is known to it; otherwise from the August 2026 drive scan (the `dataset.json` that scan left on E:, which the importer never updates), marked "(Aug scan)": captured, stacked, or in processing. The biggest come first.

Click a target to see:
- its state and the reason for it
- its hours, nights and filters
- what the folder holds: each night with its frames, the masters, processed files and finished pictures

From there:
- **Open folder:** opens it in File Explorer (Finder on a Mac), ready to drag the nights into PixInsight, SyQon or Lightroom.
- **Open** next to a master or picture: opens it in its usual app, so a master opens in PixInsight.
- **Start Siril here:** starts Siril with that folder as its working folder. With a processing folder set (`ASTRO_PROCESSING_DIR`, 1.12.0) the button reads **Start Siril on the processing disk** and Siril works in a folder of the same name there, never in the archive.
- **Copy path:** copies where the folder is.

The tab only reads. It never changes anything in the archive. It only opens folders and pictures that are inside the archive, never programs.

## The project layer: "you captured this, now process it"

Once frames ship to the archive they are safe — and easily forgotten. `--projects` writes one small file, `projects.json`, that remembers for you. It changes nothing in your frames or the archive: it reads, and writes that one file (plus a copy in Import Status once this computer has published there). It is safe to delete and rebuild at any time.

Where it lands: on the Mac `~/Library/Application Support/Astro Import/projects.json`, on the PC `%LOCALAPPDATA%\Astro Import\projects.json`. To rebuild it:

- Mac, in Terminal: `python3 ~/bin/astro-import.py --projects`
- PC, in Terminal (PowerShell): `py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --projects`

The PC rebuilds it by itself every night (at logon and 03:30, after the archive sweep and inventory), so the PC's list is never older than last night. The PC's list is the complete one: it can see the masters on E: and the finished pictures. The Mac's list says what it could not check.

A **project** is one object in the sky. A **dataset** is that object on one scope (a wide Seestar mosaic and an Askar close-up are two pieces of work). Each dataset gets a status, worked out from facts, never typed in:

- **Capturing** — the last session is recent (within the quiet period, 14 days by default), so you're probably still adding nights. The Archive tab says when the first capturing dataset becomes ready.
- **Ready to process** — the quiet period has passed and nothing has been started. This is the list to look at in front of the telly. From 1.8.0 each ready dataset carries the date it became ready ("ready since Fri 16 Oct · 29.4 h on the FRA400"), and every list — the Observatory's queue, its Pipeline, the Targets view and the panel's To process tab — is in one order: the most recent capture first, ready items newest ready first, ties by hours.
- **In progress** — a master (a file named master…, …integration…, …_stacked…) is saved in the target's folder on the archive (E:). The Seestar's own `Stacked_…` files never count; only your work does. Processing on this computer that hasn't been saved to the target's folder isn't seen.
- **Done** — a finished picture in `E:\Final Astro Images` names the object: its catalogue code (`NGC7023_Iris_Nebula__2026-10_FRA400.jpg`) or any name the target table knows ("Black Eye", "M 64", "M64"). The scope comes from the filename (FRA400, 107PHQ, S30Pro…) or from the folder it sits in (a folder called `Askar FRA400` or `ZWO Askar Scopes`). A picture that names no scope counts only when the object has one dataset; if it could be either Askar it marks neither and is listed in Data checks under "Pictures that could be either Askar". A picture that matches nothing is listed under "Finished pictures that match nothing", with why. A done dataset with nights newer than its picture stays done and says "new frames since …". For the Starfront Seestar, write "Starfront" in the name ("M33 S50 Pro Starfront.jpg" or "M33 Starfront.jpg").

**Finals copied for you (1.19.0).** Save your finished picture in the project's own folder with the word "final" in its name (FITS, JPEG, TIFF or XISF). The night job on the PC copies it at its first run at least 24 hours after you last saved a final (so one to two days later) into `Final Astro Images`, in that telescope's folder, in a folder named for the project, and reads the copy back. Your original stays where it is, nothing already in Final Astro Images is written over (a second version becomes "… v2"), and the project becomes Done when one of the finals is a picture (JPEG, TIFF or PNG) whose file name or folder names the object; a FITS or XISF final is copied too but does not by itself mark the project Done. By hand: `--harvest-finals`, or `--harvest-finals --dry-run` to see what it would do. It deletes nothing; it only reports what a clean-up of the project would free. A project folder you made by hand (for example on P:) is looked at too when its parent folder is listed in `ASTRO_HARVEST_ROOTS`; there the final must lie directly in the project folder, and if the importer cannot tell the telescope from the frames in it, put a file named `_telescope.txt` in the folder holding the name of that telescope's folder under Final Astro Images. A picture another program has open is left for the next night. A copy is written under a temporary name ending `.harvest-partial` and only given its real name once it has been read back, so a cut-off copy can never look like a picture; if you ever see a `.harvest-partial` file there, it is an unfinished copy and yours to delete.

**By hand, when you want to (1.15.0).** Every card on the Observatory board and every row on the To process tab has three small links. **Link a picture…** shows the newest pictures in Final Astro Images with previews: click the one that is this project's, and it is done, whatever the file is called. **Mark done** moves a project to Done with no picture at all. On a Done card, **Mark printed** adds a green "✓ Printed" badge with the day. Each has its undo. A Done card shows a small preview of its finished picture: click it and the picture opens in your usual viewer; "Open its folder" opens where it is saved. These facts live in `project-marks.json` in the importer's state folder on the computer where you set them.
- **Sample** (1.8.0) — under 30 minutes of integration with no master and no final: a test snap, set aside from every count and queue, listed only in a closed Samples group in the Pipeline and Targets views. Change the cut-off with `"ASTRO_SAMPLE_MINUTES": 20` (say) in config.json; 0 switches it off.

Nights are noon to noon, like the Day folders; the quiet period is 14 calendar days from the last night. To change it, put `"ASTRO_QUIET_PERIOD_DAYS": 21` (say) in config.json. If the finals folder or the archive's inventory can't be read during a rebuild, done and in-progress datasets keep the state of the previous build, and Data checks says so; nothing slips back because a folder was briefly unreachable.

**Calibration goes with the session** (Brett, 13 Oct). For an ASIAir dataset the To process row and the Observatory say what darks, flats and bias are linked to its lights (the frames the import paired with that night, in the Day folder's `calibration` folder, and a mosaic's shared set on the target folder), night by night in a target's drawer. A ready set with no darks or flats linked says so in its reason, because it can't be processed without them. The Seestar calibrates itself, so its rows say nothing about calibration. The Mac's calibration links travel to the PC in the ledger snapshot with the lights.

**Where the data is** says "on this Mac" (or "on this PC") only when the frame is still in the importer's folder on this computer right now — you clear your own disks by hand, and the importer checks the disk, not its memory. "On the archive" means the ship has filed it. "On the PC (per its ledger)" means the other computer's ledger says so and this one can't look.

The one fact you can set by hand is per dataset: **open** ("I'm keeping this going all season — leave it as capturing"), **complete** ("that's enough light — count it as ready now") or, from 1.7.2, **sample** ("a quick look or a test, not a project — keep it out of the queue"). From 1.11.6 the To process tab sets **complete** for you: every still-capturing row has a **Mark ready to process** button, and **Undo** hands it back to the rule. Each row also carries a badge for where its frames are ("on this PC", "on the archive"), and a tick box keeps only what is on this computer. For **open** and **sample**, and on the command line (`--capture-state "TARGET|SCOPE|SITE" complete`), the fact lives in a file called `capture-state.json` in the same folder as `projects.json`, for example:

```
{"datasets": {"NGC7023|FRA400|Shinfield": "open", "M42|S30P|Shinfield": "complete",
              "NGC6229|S30P|Shinfield": "sample",
              "MW|S30P|Shinfield": {"state": "auto", "exposure": 10}}}
```

The key is target id, scope id and site, exactly as `projects.json` writes them. A finished picture or a saved master still wins: an object with a final reads done whatever the file says, and a sample with a master of yours stays a project (the list says so). The object form with `"exposure"` is for frames whose headers carry no exposure (the Seestar's Milky Way frames, say): give the sub length in seconds once, and their hours are added up and marked as "from your note" instead of showing as nothing. The Observatory shows which of these facts you set and which the 14-night rule worked out.

The facts come from this computer's ledger, the PC's inventory of the archive, and the `Final Astro Images` folder.

**How the PC knows what the Mac captured.** Each ship leaves a copy of that computer's ledger rows, `ledger-snapshot.json`, in its own folder under the archive's `_verify` (the Mac's in `_verify\mac`). The other computer's `--projects` reads it by itself, so each computer's list carries the other's sessions without anyone copying a file. A computer that has not imported yet says so and lists the other's. A frame in both ledgers (the PC's first imports of October 2026) is counted once, and so are calibration frames both computers linked. A snapshot older than 36 hours, or written by a newer importer, is flagged at the top of the list. Another snapshot can still be added with `--with-ledger <file>`; a frame in both is counted once.

**The first time on the PC.** Install on the Mac first and run one ship, so the Mac's record is on the archive. Then install on the PC and run `--projects` once (or press **Refresh** on the To process tab); after that the nightly sweep keeps it fresh. The panel's **Dashboard** shows this computer's imports and the other's record together, with a banner saying how old the record is.

**The names** come from `contract/targets.json` and `contract/scopes.json` beside the engine (`~/bin/contract` on the Mac, `%LOCALAPPDATA%\BrettjoAstro\bin\contract` on the PC): one list of what each object and each scope is called. `--targets-draft` writes `targets-draft.json` beside `projects.json` with every name in your ledger (and in the other computer's snapshot, so it works on the PC too, with the Mac's custom names) the contract doesn't know. Open it, add each one to `targets.json` as a new target or as an alias on an existing one, and run `--targets-draft` again.

**Editing the contract, and updates.** The file carries its own editing notes at the top. An update replaces your installed copy only when it is still the one we shipped, unchanged (the installer checks its hash against `contract/shipped.sha256`). A copy you have edited is kept, and the newer shipped copy lands beside it as `targets.json.new`: open both, carry your additions across, then delete the `.new`.

**Messages on the Archive tab.** Warnings (an old snapshot, names the contract doesn't know, ledger rows that couldn't be read) sit at the top of the list, in a box you can't miss. What a button did, or why it couldn't, appears under its own row.

Not yet: the rented Tenerife S30 Pro can't be told apart from the home S30 Pro, because the importer doesn't record which unit a frame came from. Until it does, its frames count under the Shinfield entry. (The Starfront S50 Pro has its own entry from 1.10.0: its hours come from the PC's scan of the scope, not the ledger, until phase 2 pulls the frames.).

On the Mac, "done" isn't checked unless `E:\Final Astro Images` is shared and `"ASTRO_FINALS_DIR": "/Volumes/Final Astro Images"` is in config.json; until then a finished object can show as ready on the Mac. "In progress" needs the share mounted (the masters come from the PC's inventory).

On the To process tab, **To process** and **In progress** sit at the top, newest capture first; the date the list was worked out, **Refresh now** and "How readiness works" are at the bottom. Type in **Search projects** to narrow the list. Click a project's name for its page on the right (state, numbers, calibration, where the files are, its archive folder); before you pick one the right side lists what is ready on this computer. Each row shows the scope, where the data is, hours and nights, and has an **Open in Explorer** (**Open in Finder** on the Mac) button straight to that object's folder on the archive. A row not yet on the archive says so instead. The folder list below it is the Observatory's view, for everything else.

## The Observatory: the whole archive at a glance

The panel's **Observatory** tab is the Astro Archive Observatory, rebuilt in 1.7.2 around the way the archive is laid out: the whole archive, one project, one night.

**The whole archive** is the Overview, and from 1.7.5 it opens on the history. First **Recent nights**: one row per night, newest first, one column per scope in the importer's fixed order, and in each cell what that scope captured that night: the objects, frames, hours, exposure and filter, and for the ZWO scopes the darks and flats filed with it. Nights with no frames collapse into one thin row; a scope that was not out in the range shrinks to a narrow column saying when it was last out. If a camera still holds frames that were not imported, a line above the rows says so, names the targets, and opens the Panel. Then **What each scope captured**: a column per night whose height is the hours (hatched when the hours are unknown), one stacked column for all scopes and one row per scope, the moon drawn over each night (a glow for how lit it was) at the 30-night range, four tiles (nights out, hours captured, nights with the moon under half lit, the biggest night), and a panel beside the chart for the night you select, with its hours per scope and the objects named; at 90 nights a column is a week, at a year a month. Under it **What each scope shot**: one bar per scope split by object, the objects named beneath. Then **Projects that moved lately**: each card with its ring of hours by scope, one row per scope naming it with its hours and next step, and one lane per scope of its nights. Then **Needs your attention**: the things only you can decide, each with a count and a button (names the importer doesn't know, frames with no exposure in their headers, a master in the shared Askar folder that could belong to either Askar, waiting projects with no darks or flats filed). Then **What to do next** in three columns: ready to process (biggest first), finish it (a master saved, no final yet), still capturing (soonest ready first); quick looks you flagged sit under the columns, never in them. Then where the hours went. The header is one short band: when the record was built and on which computer, how old it is, the hours of integration, and one key line of the scopes' shares, so the lists never look more settled than they are.

**One project** opens from any card: one lane per scope with the same dots and band, and beside each lane three marks: capture (active, kept open by you, closed by you, quiet), processing (not started, master saved, final found) and calibration (complete, missing flats, missing darks and flats; "calibrates in the camera" for a Seestar). Under it, one row per night.

**One night** opens from any dot, night row or heatmap cell: the frames, hours, exposure, filter and gain; for the ZWO scopes the darks, flats and bias filed with that night, with their exposures, gains and filters and how many the archive has verified; what sits in that Day folder on the archive (autostacks, working files); which computer imported it; and **Open folder**, straight to the night's folder on the archive.

Colour always means the scope (the contract's colours, in the key at the top). A status is a glyph and a word: Still capturing, Ready to process, In progress, Done, Quick look. The page is dark by default (night, by the scope) and light when your computer is set to light, or by the sun/moon button in the bar. On a phone the View menu replaces the tabs. The other views stay: Targets, Coverage, Pipeline (a list on narrow screens), Nights, Sky, Footprints, Equipment and Data checks, which shows the subtraction from every row in the record to the frames counted on the page.

Its facts are the To process list's. `--projects` writes two files side by side from one pass, `projects.json` and `observatory.json`, so the two views never disagree; the tab reads the second. They are rebuilt after each import and each ship on the Mac, each night on the PC, and whenever you press **Refresh now** on either tab. The states are the four you know: still capturing, to process, in progress, done. Names, codes and sky positions come from `contract/targets.json`; a target name the contract doesn't know isn't on the page at all (Data health says how many, `--targets-draft` lists them). Nothing is typed in apart from `capture-state.json`, and nothing on the archive is touched.

**Which computer's list you see.** The PC's is the complete one: it sees the masters on the archive and the finished pictures. Each night, after its sweep, the PC publishes its `projects.json` and `observatory.json` into its own folder on the archive (`_verify\pc`). The Mac's panel shows that published list while it is under 48 hours old, and says so at the top; otherwise it shows the Mac's own, with the Mac's limits: "in progress" needs the share mounted and "done" needs `ASTRO_FINALS_DIR`. The PC's list is complete up to the Mac's last ship (that is when the Mac's sessions reach the archive).

**Scope first (1.9.0).** The Observatory opens on one line that says whether your data is safe ("Everything's safe · records up to Fri 16 Oct", or amber when frames are only on one computer, files are still waiting on a camera, or the record it shows is over a day old), then one card per telescope that has been out in the last 30 nights: the ZWO camera as one card saying which Askar it is on, the S50 Pro, the S30 Pro, and so on in a fixed order. Each card shows the current project (hours, nights), a strip of the last 30 nights, one next step in words, and how many more datasets are ready on that scope. Telescopes that haven't been out fold into a Resting row. Tap a card for that scope's projects; tap a project for its detail, with Open files taking you to the panel's Archive view. Everything else (Imaging nights, Sky, Footprints, Coverage, Equipment, Pipeline, Targets, Data checks, and the old totals as Archive) is one tap away under Explore; Find opens any project. The panel's Dashboard tab is now called Ledger (the SAFE verdicts, discards and events); Space on this computer shows in the page's Data checks.

**On the phone.** From 1.7.6 the Mac keeps a copy of the record in the AstroLog iPhone app's iCloud folder (iCloud Drive → AstroLog → `observatory.json`), refreshed after every rebuild and whenever the PC's nightly copy is newer. The app's Observatory screen reads it; iCloud carries it across within a minute or two. The importer writes that one file and nothing else there, and never touches a credential.

**A copy as one file**, to open on another computer or to send: on the Mac, in Terminal, `/usr/local/bin/python3 ~/bin/astro-import.py --observatory`; on the PC, in Terminal (PowerShell), `py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --observatory`. It writes `observatory.html` beside `projects.json` (add a file name after `--observatory` to put it elsewhere; it will never write under the archive, over one of the importer's own files, or over a file that isn't an Observatory page).

**Sky positions.** A target with no position in `contract/targets.json` is listed but sits off the sky map and the footprints. To place it, add `"ra"` (hours, as a decimal) and `"dec"` (degrees, as a decimal) to its entry, as on Andromeda: `"ra": 0.712, "dec": 41.27`. Your copy then counts as edited, so the next update leaves `targets.json.new` beside it to merge.

**The Starfront Seestar (1.10.0, the pull 1.10.3).** The S50 Pro hosted at Starfront in Texas sits on the PC's WireGuard tunnel. Once a day, after the roof closes for the night or at Texas dawn, the PC lists the scope's share and counts, from the file names, how many hours each project has against its target ("M 42: 7.5 of 20 h, ready in about 6 nights"); every twenty minutes at night it reads the observatory's roof file and sends a push to your phone when the roof is open but the Seestar has gone quiet. Before it trusts the scope at all, it checks the device at the address is the one it knows, so a changed address can never point it at someone else's telescope. The Observatory shows it as a card of its own, "S50 Pro · Starfront". `--starfront-pull` brings a project's frames home: each file is verified as it copies, read back on the PC, then read again from the telescope to prove the copy, before it is filed into the archive. While it runs it says once a minute how far it is and how fast, and it ends with the statistics of the copy (files, size, time, speed, checks, link drops), which are also kept in `starfront-pulls.jsonl` (1.10.4). The roof it waits for is your building's own file, `roof\building-15\RoofStatusFile.txt`. `--starfront-pull all` pulls every project in turn, the smallest first, and stops the series at the first one that does not come through clean. From 1.13.0 the PC does that by itself after sunrise in Texas, once the night's list is made: once a night, tried again an hour later if it did not finish, up to three times (`STARFRONT_AUTO_PULL` false switches it off). Every Starfront job, started by a button, at sunrise or with `--console-log`, writes what it does into one log in the state folder, and the Starfront page shows the newest one live, line by line, in a dark box under the telescope's card: what it is, how long it has run, a bar when it knows how far it is, and how it ended. A pull may run at any hour, as long as the roof reads closed and the telescope has saved no frame for two hours (1.10.6; from 1.11.4 the roof only has to read closed, with no two-hour wait). When one of the two refuses a pull, the Starfront page shows the reason with a Pull anyway button: your telescope, your call, and reading changes nothing on it. The same page has "File on the archive and check it now", which does at once what the 09:30 and 21:30 copy and the 03:30 night check do by themselves. From 1.11.5 a pull simply runs, whatever the roof says: the roof is something the page shows you (open or closed, since when, when it was last checked, its last 24 hours, and the time in Rockwood beside your own), not something that stops you. If you would rather a pull waited for a closed roof and a quiet telescope, `STARFRONT_WAIT_FOR_ROOF` in config.json brings that back. A pull brings the FITS home (the subs, the Seestar's own stacks, the mosaic panels) and, from 1.10.7, each stack's JPG with it, the picture of the night's stack; never a sub's JPG or a thumbnail. Every scan first says what changed on the telescope since the last one: a project deleted in the Seestar app, and whether the importer had brought it home, subs gone from a project, a new project, and how much space is free (1.10.7). A telescope you emptied (formatted, or every project deleted in the app) is recognised by its address and storage size and needs no command; `--starfront-accept-device` is only for a replaced telescope, or when `STARFRONT_TRUST_WIPED` is set to false. When the roof file still says open but you know the telescope has stopped, `--starfront-ignore-roof` lets pulls go ahead until midnight on the PC; the telescope's own files still refuse a pull if it saved a frame in the last two hours, and `--starfront-ignore-roof off` ends it early. The roof share is signed in to as guest by itself, as the telescope is (1.10.8). The second read of every file from the telescope doubles a pull's traffic; `STARFRONT_SOURCE_CHECK` set to `later` in config.json, or `--source-check-later` for one pull, leaves it out (every copy is still checked twice on the PC, and the link is WireGuard's, which checks every packet), and `--starfront-pull "PROJECT" --rehash-only` does it when you want it; the clear, when it is built, will ask for it (1.10.9). From 1.11.0 the panel has a sixth tab, **Starfront**: the tunnel, the roof and the Seestar's storage; the pull running now with a progress bar and a Stop button (it stops after the files on their way and keeps everything that came home); every project with what is on the Seestar, what is home, what is on the archive and checked there, and what to do (Pull, waiting for the night check, or "Safe to delete in the Seestar app"); and the last ten pulls. "Safe to delete" is said only when every file the last look saw on the Seestar is home, matched file by file, every copy has been read back on the archive, and that look is fresh (under an hour old, or taken in the site's daylight with the sun up since: the telescope cannot have taken a frame); after a night it says "Scan again before deleting" (1.11.1). Its Pull and Check buttons start the importer as its own process, so a pull carries on if the panel restarts; the scheduled task and PowerShell pulls show on the same page. Each ship counts the Starfront files home and on the archive for it, and keeps a list of every Starfront file home, which the scan uses to say exactly whether files deleted on the telescope were home. A pull that is still running when the roof opens stops by itself after the file it is on; run it again later and it carries on. Nothing is ever deleted from the Seestar; clearing a project you have safely pulled is a later phase. From 1.18.1 a telescope you formatted (or emptied in the app) is recognised by its address and storage size and the scan carries on, saying first what went and whether it was home; it still stops for a device of another size.

**The wide-field camera (1.14.0).** The S50 Pro (and the S30 Pro) has a second, wide-field camera. When you switch it on beside a target, the Seestar saves its frames in its `MilkyWay` folders, named by time only, whatever the target, so they look like Milky Way frames. They are not: each frame's header names the target it was shot beside (`WIDECAM = 1`, `OBJECT = M 33`). The importer reads that and files each frame inside its target, in a `Wide-field` folder next to the main camera's Day folders, with its own Day numbers: `M 33 - Triangulum Galaxy\Wide-field\M 33 wide-field Day 1\`, and the same on the archive. The wide-field stack and its JPG sit loose in `Wide-field`. They never mix with the main camera's frames (a different lens and pixel size: never stack the two together), and their hours are not added to the target's. A frame whose header names no target, a real Milky Way shot, is filed as before. This is the same for the home Seestar by USB and for the Starfront pull. Reading a header over the tunnel to Starfront takes seconds (1,257 of them took 98 minutes), so from 1.14.1 the pull first places each wide-field frame beside the main camera's frame nearest in time, then reads the header of the copy on your own disk as it comes home; a frame the guess placed wrongly is moved to where its header says before it is recorded. The nightly scan reads only the first frame of each night and the wide-field stacks.

## Frames that reached the archive without a ship

Before the ship existed, frames were moved from the Mac onto the archive by hand, and the ledger was never told. It still says they were imported and verified here, and nothing else; the Space view, the status line and the Observatory count them as not on the archive, and the ship's dry run lists them as "missing on this computer". From 1.7.3, `--adopt-archive` catches the ledger up: it looks each such frame up in the PC's inventory of the archive, and a copy with the same bytes (the hash the PC computed) is proof. The ledger is then marked exactly as a ship marks a copy it found already there, and the PC's sweep keeps checking it. A copy the PC hasn't hashed yet can be read back over the share with `--hash-here` (slow), or left for the PC's nightly hashing to reach. A copy whose bytes differ is named and never adopted. The command writes nothing on the archive and, without `--apply`, nothing at all.

## When things go wrong

**The `_verify` folder on the archive must stay where it is.** It is the importer's memory there: each computer's ship log, the PC's proof of which copies it has read back, and each computer's record for the other to read. If it is moved, renamed or tidied away, no image is lost, but the importer can no longer tell what was shipped and checked, and the list of what is ready to process stops updating. From 1.10.1 the PC leaves a note inside it saying so, and both computers notice within a ship (the PC within five minutes): the line at the top of the panel and of the Observatory says "Check the archive: its records folder (_verify) has lost history", with a notification, until the folder is back where it was. The same goes for the PC's nightly job: when it fails, the line says which step, instead of failing quietly night after night. And the install check on the Mac now says whether the twice-daily ship is really loaded, not only installed. If the folder was moved and the importer has since begun a new one, don't drag the old one back over it: on the PC, `--rejoin-verify "<the old folder>"` shows how it would join the two (old history first, then everything since), and the same line with `--apply` does it, reading the old folder and never changing it. If the folder was deleted and there is no old one to join (27 Nov 2026), run `--rebuild-verify` on each computer: it shows how many copies that computer filed are in no record on the archive now, and with `--apply` it queues them again for the PC's night check, which reads each one back from the archive before anything is called checked (1.11.2).

Interruptions are expected, not exceptional. A copy that dies mid-file leaves
only a `.partial` that the next run overwrites — never a half-file counted
as a backup. A resumed import picks up exactly where the last one stopped,
skipping everything already proven. And if history ever does get untidy,
repair commands exist to merge split nights, renumber folders, and re-verify
the whole library against the ledger — the same audit you can run any time
for reassurance:

*"5,126 files checked, zero problems"* is what a healthy library says.

A copy into the archive that is cut off half-way (the PC sleeps, the network
drops) stays "started" in the log and is never counted. The PC moves that
copy, and only it, into `_Quarantine\ship-incomplete`, and the Mac sends the
frame again to the same place. If every byte got there after all, the copy
stays and the Mac's next ship simply records it. The PC never moves anything
else on its own.

## What can never happen

No frame is marked imported without byte-level proof. The cleanup never
offers a folder unless everything in it is proven backed up, and nothing is
cleared without your Yes. The only way to delete frames that were never
backed up is a discard you ask for yourself and confirm by typing the word —
and even that is recorded. The ASIAir is never deleted from at all. An empty or half-mounted
scan can never convince the ledger that files vanished. And the ledger itself
never forgets — archiving your finished work is safe by design.

That's the whole idea: **your photons, provably safe, with a memory.**
