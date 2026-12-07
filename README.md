# d4sd Downloader (GUI)

A desktop front-end for [d4sd](https://github.com/garzj/d4sd). Fill in the form, press
**Start download**, watch the log. Pure Python standard library (Tkinter), no `pip install`.

## Download

Grab `d4sd-Downloader-macOS.zip` from the [Releases](../../releases) page, unzip it and open
the app. macOS only. You need Python 3 with Tkinter (the installer from
[python.org](https://www.python.org/downloads/) includes it) and Node.js.

The app is not signed or notarized, so macOS blocks it the first time. Right-click the app and
choose **Open**. If that is not offered, open **System Settings > Privacy & Security** and click
**Open Anyway** next to the d4sd Downloader message.

## Open it

- **Double-click** `d4sd Downloader.app`. Right-click and choose Open the first time if macOS asks.
  Drag it to Applications or the Dock if you like; it carries its own copy of the script.
- Or from a terminal: `python3 d4sd_gui.py`

After editing `d4sd_gui.py`, run `python3 build_app.py` to refresh the app
(`--install` also copies it to `~/Applications`).

## Requirements

- [Node.js](https://nodejs.org/). The app uses `d4sd` if installed (`npm i -g d4sd@latest`),
  otherwise it falls back to `npx d4sd@latest`. The first npx run downloads a browser and can
  take a few minutes; installing globally avoids that wait.

## Notes

- The password is passed to d4sd as a command-line argument, so other programs running as you on
  this Mac could see it in the process list while a download runs. It is never saved to disk
  or shown in the log. Your username, folder and options are remembered in
  `~/.config/d4sd-gui/config.json`.
- Scook books can only be downloaded by link. Titles and `*` wildcards work for Digi4school
  and Trauner.
- Slow connection? Raise **Timeout** under Advanced options.
- `D4SD_COMMAND="..."` overrides the command that is run. `python3 tests/test_gui.py`
  runs the end-to-end tests against a fake d4sd (no account or network needed).
- d4sd's own disclaimer: use it only for books you have legitimate access to.
