# Installing and updating

The same package installs on a **Mac** or a **Windows 11 PC** — one version,
the same features on both ([PARITY.md](PARITY.md)). Each computer keeps its
own ledger. A second computer is **not** needed.

- [Mac](#first-install-mac)
- [Windows 11](#windows-11)

## First install (Mac)

You need Python from [python.org](https://www.python.org/downloads/) (not
Apple's built-in one — [why](README.md#macos-permissions--read-this-once-save-a-week))
and `astropy`.


1. Install Python from python.org (download, double-click, follow the steps).
2. Open Terminal: press ⌘-Space, type *Terminal*, press Return.
3. Paste this and press Return — it adds the one library the importer needs:

       /usr/local/bin/python3 -m pip install astropy

4. Download the importer (the green **Code** button → **Download ZIP**, or a
   release zip) and double-click it in Downloads to unpack it.
5. In Terminal, paste (use the folder name you actually got):

       cd ~/Downloads/importer-1.7.2 && bash install-scripts.sh

   It copies the engine, panel, camera watcher, the Observatory page and the
   `contract` folder into `~/bin`, installs the
   app wrapper and a **Restart FITS Importer** button on your Desktop, and
   loads the watcher that notices when a camera is plugged in. Your ledger and
   any `config.json` are never touched.

6. Plug in your Seestar or ASIAir. The panel opens in your browser and scans
   the camera — scanning only reads. Tick what you want and press **Import**.
   The first import starts the ledger and backs everything up, verified byte
   for byte.

macOS may ask once whether Python (or the importer app) may read files on a
removable volume: click **Allow**. If the panel ever says
`Operation not permitted`, double-click **Restart FITS Importer** on your
Desktop — that route always works — and see the permissions section of the
README.

**Already have copies of everything on this Mac?** Before your first import,
run `python3 ~/bin/astro-import.py --baseline` instead: it records what is on
the camera *without copying*, and prints an audit of anything it could not
find on disk. Don't use it otherwise — baselined files are not backed up by
this tool.

## Updating (Mac)

1. Quit the panel if it is running (or just carry on — the installer stops it).
2. Download and unpack the new zip in Downloads, then in Terminal:

       cd ~/Downloads/importer-1.7.2 && bash install-scripts.sh

3. Start the panel again: double-click **Restart FITS Importer** on your
   Desktop, or plug a camera in.
4. From 1.7.0 the installer also updates `~/bin/contract/targets.json` and
   `scopes.json` in place while they are the ones we shipped. A copy you
   have edited is kept, and the newer one lands beside it as `targets.json.new`
   for you to merge. The new **Observatory** tab needs one ship after the
   update (it reads the record the ship leaves on the archive).

Nothing in your ledger, config, or backed-up frames changes during an update.

To check an install any time: `/usr/local/bin/python3 ~/bin/selftest.py` (every line should say PASS or SKIP).

## Optional extras

- **An archive on another computer** (the author ships to a Windows PC):
  [PC-SYNC.md](PC-SYNC.md). Skip it otherwise — nothing about it is installed
  until you configure it.
- **Moving where files go**: copy `config.example.json` to
  `~/Library/Application Support/Astro Import/config.json` and edit.

## Windows 11

No administrator rights are needed, and the installer must **not** be run from
an Administrator window ("Run as administrator"): tasks made that way can't be
replaced later from a normal window. From 1.7.0 the installer refuses an
Administrator window and prints what to do.

1. **Python.** If you don't already have Python 3 from
   [python.org](https://www.python.org/downloads/windows/), install it. On
   the first screen, tick **Add python.exe to PATH**.
2. **Unzip.** Download the importer zip, right-click it → **Extract All…**.
   Windows makes a folder with the zip's name and puts the importer's own
   folder inside it, so you may need to open two folders to reach
   `Install on Windows.cmd`. Either is fine.
3. **Install.** Open the extracted folder and double-click
   **Install on Windows.cmd**.
   - If Windows says "Windows protected your PC", click **More info** →
     **Run anyway**. The scripts aren't code-signed.
   - The installer adds `astropy` if it's missing. If you have just
     installed a newer Python, run it again, or add astropy yourself in
     Terminal (PowerShell):

         py -3 -m pip install --user astropy
   - It copies the importer to `%LOCALAPPDATA%\BrettjoAstro\bin`, with the
     Observatory page and the `contract` folder.
   - It starts the camera watcher now and at every logon.
   - It puts **Restart FITS Importer** on your Desktop.
   - When `E:\Astro Image Data` exists, it schedules the ship to it at 09:30
     and 21:30, half an hour after the Mac's.
   - With that archive, it also sets up the PC's own jobs (1.7.0), in Python,
     as you: **Astro archive sweep** at logon and 03:30 (checks every shipped
     frame, lists the archive, hashes new files) and **Astro sync requests**
     every 5 minutes (answers what the Mac asks for). An older sweep task
     under that name is replaced. One set up from an Administrator window
     can't be: the installer then prints the three `Unregister-ScheduledTask`
     lines to run once as administrator (see PC-SYNC.md), after which you
     close that window and run the installer again from a normal one.
   - The contract files (`contract\targets.json`, `scopes.json`) are updated
     in place when yours are the ones we shipped. A file you have edited is
     kept, and the newer shipped copy lands beside it as `targets.json.new`
     for you to merge.
4. **Plug in the Seestar or ASIAir.** A notification appears and the panel
   opens (`http://127.0.0.1:8765`). Tick what you want and press **Import**.
   The panel is always running from 1.7.4, so that address works any time,
   camera or not: the Observatory lives there.
   The first import starts this PC's own ledger.
   - Frames the Mac already imported and verified show as "backed up by the
     Mac", unticked (1.7.1): the PC reads the Mac's record on the archive.
   - Frames go to `%USERPROFILE%\Documents\Astro\…` on C: unless config.json
     says otherwise. To keep them off C: for good, see "Moving the import
     folders to another disk" below (1.12.0).
   - Verified frames are then filed into `E:\Astro Image Data` at once, the
     same as the Mac's ship does, and the panel says so.
   - If the self-test's "drives checked" line lists a data drive (say D:),
     add `"ASTRO_DRIVE_EXCLUDE": "D:"` to `%LOCALAPPDATA%\Astro Import\config.json`.
5. **Check the install** any time. Open **Terminal** (right-click Start →
   Terminal; it opens PowerShell) and paste this line as it is:

       py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\selftest.py"

   Lines in these docs that start with `/usr/local/bin/python3` are the Mac's;
   PowerShell doesn't know them. The PC's lines start with `py -3`.

   (In the old Command Prompt, write `%LOCALAPPDATA%` instead of
   `$env:LOCALAPPDATA`.)

   Every line should say PASS or SKIP. If anything is red, paste the output
   back to Claude.

**Bring your Mac's settings over** (custom target names, the never-import
list, the scope table — never the ledger):

1. On the Mac:

       python3 ~/bin/astro-import.py --export-settings

   This writes `fits-importer-settings.json` to your Desktop.
2. Copy that file to the PC, for example through the E: share.
3. On the PC, in Terminal:

       py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --import-settings "C:\path\to\fits-importer-settings.json"

   Add `--dry-run` first to preview. It only adds what's missing and never
   overwrites a name the PC already has.

**Updating on Windows:** unzip the new version and double-click
**Install on Windows.cmd** again. Your ledger, config and frames are never
touched.

### Moving the import folders to another disk (1.12.0)

For a PC whose frames should land on a disk of their own (say `P:`) and never
on C:. One command copies everything, proves every copy, and switches the
importer over. Your originals are not touched by it. A second, separate
command moves the originals into a holding folder on their own disk once you
are happy; nothing is ever deleted, and the holding folder is yours to delete.

The ledger and the settings stay where they are, in
`%LOCALAPPDATA%\Astro Import` on C:. They are small, they are not images, and
from 1.12.0 a note in that folder says not to delete it.

Paste each line into **Terminal** (PowerShell), one at a time.

1. **Look first** (a dry run: nothing changes). It lists every folder, where
   it would go, how many files, and how much room it needs:

       py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --move-workbench "P:\Astro\Import" --exclude-drives "D:"

2. **Do it.** A bar shows the per cent, the files, the GB, the speed and the
   time left. It can be stopped and run again: what is already proven is not
   copied twice.

       py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --move-workbench "P:\Astro\Import" --exclude-drives "D:" --apply

   If it says some files could not be copied and proven, nothing has been
   switched. Paste the output back to Claude.
3. **Restart the importer:** double-click **Restart FITS Importer** on the
   Desktop. A panel opened before the move still has the old folders in mind
   and refuses to import until it is restarted.
4. **Check:** run the install check (step 5 above), then import something
   without clearing the camera and see it land on `P:`.
5. **The originals, when you are ready.** Look first, then do it:

       py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --move-workbench-hold

       py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --move-workbench-hold --apply

   Every new copy is read a second time first. An original goes to
   `C:\_hold\<date>\` only when its new copy still matches; `manifest.csv`
   in there lists each file and where its proven copy is. The Starfront dark
   library's originals stay where they are.

The Starfront pulls land in `P:\Astro\Import\Starfront Inbox` (1.13.1). Process
from it, and empty it yourself when you are done: a project's folder there can go
once the Starfront page shows every copy of that project **read back on the
archive (E:)**. The archive keeps its own copy in `E:\Astro Image Data\S50P-Starfront`.
Emptying the inbox never makes the importer pull those frames again, and the next
night still gets the next Day number. Keep anything you made while processing
(stacks, masters, finals) somewhere else first: only the frames the importer
brought home are on the archive.

What the move writes into config.json: every folder in full (the Starfront
one too), the processing folder (`P:\Astro\Processing` unless you give
`--processing`), and three guards. From then on an import or a Starfront pull
is **refused**, before anything is copied, when a landing folder is on C:
(`ASTRO_OFF_SYSTEM_DRIVE`), when `P:` is unplugged or another disk has taken
its letter (a marker note in `P:\Astro\Import` carries an id), or when the
disk has not the room. A config.json that cannot be read is refused the same
way on Windows, instead of quietly falling back to C:.

**The calibration library, from the archive.** If the library on this PC has
lost frames (the ledger says they are there and they are not), bring them
back from E:, each checked against the ledger. Look first, then do it:

       py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --refill-library

       py -3 -X utf8 "$env:LOCALAPPDATA\BrettjoAstro\bin\astro-import.py" --refill-library --apply

