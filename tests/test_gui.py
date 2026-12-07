#!/usr/bin/env python3
"""End-to-end smoke test for d4sd_gui using tests/fake_d4sd.py (needs a display).

python3 tests/test_gui.py
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ["D4SD_COMMAND"] = f"{sys.executable} {HERE / 'fake_d4sd.py'}"

import d4sd_gui  # noqa: E402

tmp = Path(tempfile.mkdtemp())
d4sd_gui.CONFIG_PATH = tmp / "config.json"  # never touch the real config
d4sd_gui.reveal_folder = lambda path: None  # don't pop open Finder
argv_file = tmp / "argv.json"
os.environ["FAKE_ARGV_OUT"] = str(argv_file)


def wait_until(app, cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def fill(app, books="Englisch *\nhttps://digi4school.at/ebook/abc"):
    app.v_user.set("me@example.com")
    app.v_pass.set("-pa=ss word")
    app.txt_books.configure(state="normal")
    app.txt_books.delete("1.0", "end")
    app.txt_books.insert("1.0", books)
    app.v_out.set(str(tmp / "out"))


def log_text(app):
    return app.log_box.get("1.0", "end")


# --- pure helpers -----------------------------------------------------------
args = d4sd_gui.build_args(
    {
        "shelf_id": "digi",
        "user": "u",
        "password": "pw",
        "out_dir": "/o",
        "concurrency": 4,
        "retries": 2,
        "timeout": 60,
        "format": "a4",
        "whole_shelf": False,
        "books": "A\n\n B \n",
    }
)
assert args == [
    "--shelf",
    "digi",
    "--user",
    "u",
    "--password=pw",
    "--out-dir",
    "/o",
    "--concurrency",
    "4",
    "--max-retries",
    "2",
    "--timeout",
    "60000",
    "--format",
    "a4",
    "--",
    "A",
    "B",
], args
assert d4sd_gui.build_args(
    {
        **{
            "shelf_id": "digi",
            "user": "u",
            "password": "pw",
            "out_dir": "/o",
            "concurrency": 1,
            "retries": 1,
            "timeout": 1,
            "format": "(default)",
            "books": "",
            "whole_shelf": True,
        }
    }
)[-2:] == ["--", "*"]
assert d4sd_gui.classify('Successfully downloaded "x"!') == "ok"
assert d4sd_gui.classify("Error: nope") == "err"
assert d4sd_gui.classify("Download failed. Retrying. (1/10)") == "warn"

# --- success run ------------------------------------------------------------
app = d4sd_gui.App()
app.withdraw()
assert app.runner, "fake runner not picked up"
fill(app)
app.start()
assert app.proc is not None
wait_until(app, lambda: app.proc is None)
sent = json.loads(argv_file.read_text())
assert "--password=-pa=ss word" in sent and sent[-3:] == [
    "--",
    "Englisch *",
    "https://digi4school.at/ebook/abc",
], sent
assert "********" in log_text(app) and "-pa=ss word" not in log_text(
    app
), "password leaked into log"
assert app.ok_count == 1 and app.err_count == 0
assert app.v_status.get().startswith("Done"), app.v_status.get()
assert (tmp / "out").is_dir()
saved = json.loads(d4sd_gui.CONFIG_PATH.read_text())
assert (
    saved["user"] == "me@example.com"
    and "password" not in saved
    and "-pa=ss word" not in json.dumps(saved)
)

# --- failure run ------------------------------------------------------------
app.env["FAKE_MODE"] = "fail"
app.start()
wait_until(app, lambda: app.proc is None)
assert app.err_count >= 1 and app.ok_count == 0
assert app.v_status.get().startswith("Nothing was downloaded"), app.v_status.get()

# --- cancel -----------------------------------------------------------------
app.env["FAKE_MODE"] = "slow"
app.start()
wait_until(app, lambda: "Downloading" in log_text(app))
t0 = time.time()
app.cancel()
wait_until(app, lambda: app.proc is None)
assert time.time() - t0 < 10, "cancel was too slow"
assert app.v_status.get() == "Cancelled", app.v_status.get()

# --- validation -------------------------------------------------------------
app.v_pass.set("")
try:
    app._form()
    raise AssertionError("empty password should be rejected")
except ValueError:
    pass

app.destroy()
print("all GUI tests passed")

# --- Node selection: a supported Node must come first on PATH ----------------
if os.path.isdir("/opt/homebrew/opt/node@22/bin"):
    os.environ["PATH"] = "/usr/bin:/bin"  # what an app started from Finder gets
    env = d4sd_gui.tool_env()
    assert env["PATH"].split(os.pathsep)[0] == "/opt/homebrew/opt/node@22/bin", env["PATH"]
    assert env["PATH"].split(os.pathsep).count("/usr/bin") == 1
    print("node preference test passed")
