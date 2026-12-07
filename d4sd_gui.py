#!/usr/bin/env python3
"""d4sd Downloader: a desktop front-end for the d4sd command line tool.

d4sd (https://github.com/garzj/d4sd) downloads the books on your digi4school /
Scook / Trauner shelf as PDFs. This app collects the options in a form, runs the
CLI for you and shows its output live. It only needs the Python standard library.

Runs `d4sd` if it is installed (npm i -g d4sd), otherwise `npx d4sd@latest`.
Set D4SD_COMMAND to use a different command (handy for testing).
"""

from __future__ import annotations

import codecs
import json
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk

APP_NAME = "d4sd Downloader"
REPO_URL = "https://github.com/garzj/d4sd"
NODE_URL = "https://nodejs.org/"
HERE = Path(__file__).resolve().parent
CONFIG_PATH = Path.home() / ".config" / "d4sd-gui" / "config.json"

SHELVES = {"Digi4school": "digi", "Scook": "scook", "Trauner DigiBox": "trauner"}
SHELF_HINTS = {
    "digi": "One per line: a book title (wildcards like  Englisch *  work) or a "
    "digi4school.at/ebook/... link.",
    "scook": "One per line: Scook books can only be downloaded by link "
    "(https://www.scook.at/produkt/...).",
    "trauner": "One per line: a book title (wildcards like  Englisch *  work).",
}
PAGE_FORMATS = [
    "(default)",
    "letter",
    "legal",
    "tabloid",
    "ledger",
    "a0",
    "a1",
    "a2",
    "a3",
    "a4",
    "a5",
    "a6",
]

DEFAULTS = {
    "shelf": "Digi4school",
    "user": "",
    "remember_user": True,
    "books": "",
    "whole_shelf": False,
    "out_dir": str(Path.home() / "Downloads" / "d4sd"),
    "open_when_done": True,
    "concurrency": 10,
    "retries": 10,
    "timeout": 300,
    "format": "(default)",
}

# Node versions d4sd works with, best first (22 LTS is what we test against).
SUPPORTED_NODE_MAJORS = (22, 24, 20)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
PROGRESS_RE = re.compile(r"(\d+)\s*/\s*(\d+)\s*\|\s*(\d+)\s*%")
RESOLVING_RE = re.compile(r'^(Resolving|Downloading) "(.*)"\.\.\.$')


# ---------------------------------------------------------------- helpers ----


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text("utf-8")))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), "utf-8")
    except OSError:
        pass


def tool_env() -> dict[str, str]:
    """Environment for the child process.

    Apps started from Finder get a bare PATH without Homebrew/nvm, so node and
    d4sd would not be found. Append the usual install locations.
    """
    env = os.environ.copy()
    home = Path.home()
    extra = [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        str(home / ".volta" / "bin"),
        str(home / ".npm-global" / "bin"),
        str(home / ".local" / "bin"),
    ]
    if os.environ.get("APPDATA"):
        extra.append(str(Path(os.environ["APPDATA"]) / "npm"))
    nvm = home / ".nvm" / "versions" / "node"
    if nvm.is_dir():
        extra += [str(p / "bin") for p in sorted(nvm.iterdir(), reverse=True)]
    current = env.get("PATH", "").split(os.pathsep)
    # d4sd's PDF library (muhammara) only ships prebuilt binaries up to Node 24,
    # so a newer default Node (e.g. 25) fails with "Cannot find module
    # ...muhammara.node". Put a supported Node first when one is installed.
    preferred: list[str] = []
    for major in SUPPORTED_NODE_MAJORS:
        preferred += [
            f"/opt/homebrew/opt/node@{major}/bin",
            f"/usr/local/opt/node@{major}/bin",
        ]
        if nvm.is_dir():
            preferred += [
                str(p / "bin") for p in sorted(nvm.glob(f"v{major}.*"), reverse=True)
            ]
    ordered: list[str] = []
    for p in preferred + current + extra:
        usable = p in current or os.path.isdir(p)
        if p and usable and p not in ordered:
            ordered.append(p)
    env["PATH"] = os.pathsep.join(ordered)
    env["NO_COLOR"] = "1"
    env["FORCE_COLOR"] = "0"
    return env


def find_runner(env: dict[str, str]) -> tuple[list[str] | None, str]:
    """Return (command prefix, human label) for running d4sd, or (None, '')."""
    override = os.environ.get("D4SD_COMMAND")
    if override:
        return shlex.split(override), "custom command"
    found = shutil.which("d4sd", path=env["PATH"])
    if found:
        return [found], "d4sd"
    npx = shutil.which("npx", path=env["PATH"])
    if npx:
        return [npx, "--yes", "d4sd@latest"], "npx d4sd@latest"
    return None, ""


def parse_books(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def build_args(v: dict, *, mask_password: bool = False) -> list[str]:
    """CLI arguments (without the runner prefix) for the given form values."""
    books = ["*"] if v["whole_shelf"] else parse_books(v["books"])
    args = [
        "--shelf",
        v["shelf_id"],
        "--user",
        v["user"],
        "--password=" + ("********" if mask_password else v["password"]),
        "--out-dir",
        v["out_dir"],
        "--concurrency",
        str(v["concurrency"]),
        "--max-retries",
        str(v["retries"]),
        "--timeout",
        str(int(v["timeout"]) * 1000),
    ]
    if v.get("format") and v["format"] != "(default)":
        args += ["--format", v["format"]]
    return args + ["--"] + books


def classify(line: str) -> str | None:
    low = line.lower().strip()
    if low.startswith("successfully"):
        return "ok"
    if low.startswith("at ") or low.startswith("node:"):
        return "dim"
    if "retrying" in low:
        return "warn"
    if (
        low.startswith(("error", "failed", "no items", "invalid", "please specify"))
        or "failed to" in low
    ):
        return "err"
    if low.startswith(("resolving", "downloading")):
        return "info"
    return None


def reveal_folder(path: str) -> None:
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", path])
        elif os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])
    except OSError:
        pass


# -------------------------------------------------------------------- app ----


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_NAME)
        self.minsize(700, 600)

        self.cfg = load_config()
        self.env = tool_env()
        self.runner, self.runner_label = find_runner(self.env)
        self.proc: subprocess.Popen | None = None
        self.events: queue.Queue = queue.Queue()
        self.cancelled = False
        self.ok_count = 0
        self.err_count = 0
        self.last_out_dir = ""
        self._ttk_inputs: list[ttk.Widget] = []

        self._load_icon()
        self._style()
        self._build()
        self._apply_config()
        self._refresh_state()
        self.update_idletasks()
        self.geometry(f"760x{self._fit_height(self.winfo_reqheight())}")

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(80, self._pump)

    # ----- look & feel

    def _load_icon(self) -> None:
        icon = HERE / "icon.png"
        if icon.exists():
            try:
                self._icon = tk.PhotoImage(file=str(icon))
                self.iconphoto(True, self._icon)
            except tk.TclError:
                pass

    def _style(self) -> None:
        style = ttk.Style(self)
        if sys.platform != "darwin":
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
        base = tkfont.nametofont("TkDefaultFont")
        self.f_title = base.copy()
        self.f_title.configure(size=base.cget("size") + 9, weight="bold")
        self.f_sub = base.copy()
        self.f_sub.configure(size=base.cget("size") - 1)
        self.f_card = base.copy()
        self.f_card.configure(weight="bold")
        self.f_mono = tkfont.nametofont("TkFixedFont").copy()
        style.configure("Title.TLabel", font=self.f_title)
        style.configure("Sub.TLabel", font=self.f_sub, foreground="#8e8e93")
        style.configure("Hint.TLabel", font=self.f_sub, foreground="#8e8e93")
        style.configure("Card.TLabelframe.Label", font=self.f_card)

    # ----- widgets

    def _build(self) -> None:
        self.v_shelf = tk.StringVar()
        self.v_user = tk.StringVar()
        self.v_pass = tk.StringVar()
        self.v_show = tk.BooleanVar(value=False)
        self.v_remember = tk.BooleanVar()
        self.v_whole = tk.BooleanVar()
        self.v_out = tk.StringVar()
        self.v_open = tk.BooleanVar()
        self.v_conc = tk.StringVar()
        self.v_retries = tk.StringVar()
        self.v_timeout = tk.StringVar()
        self.v_format = tk.StringVar()
        self.v_status = tk.StringVar(value="Ready")

        root = ttk.Frame(self, padding=(18, 14, 18, 12))
        root.pack(fill="both", expand=True)

        # header
        head = ttk.Frame(root)
        head.pack(fill="x")
        titles = ttk.Frame(head)
        titles.pack(side="left")
        ttk.Label(titles, text="Digi4school Downloader", style="Title.TLabel").pack(
            anchor="w"
        )
        ttk.Label(
            titles, text="Save the books on your shelf as PDFs", style="Sub.TLabel"
        ).pack(anchor="w")
        self.lbl_runner = ttk.Label(head, style="Sub.TLabel", cursor="hand2")
        self.lbl_runner.pack(side="right", anchor="n")
        if self.runner:
            self.lbl_runner.configure(
                text=f"●  {self.runner_label}", foreground="#30a46c"
            )
        else:
            self.lbl_runner.configure(
                text="●  Node.js not found (click to install)", foreground="#e5484d"
            )
            self.lbl_runner.bind("<Button-1>", lambda _e: webbrowser.open(NODE_URL))

        # account
        acct = ttk.LabelFrame(
            root, text="Account", padding=12, style="Card.TLabelframe"
        )
        acct.pack(fill="x", pady=(14, 0))
        acct.columnconfigure(1, weight=1)
        ttk.Label(acct, text="Shelf").grid(row=0, column=0, sticky="w", pady=3)
        shelf = ttk.Combobox(
            acct, textvariable=self.v_shelf, values=list(SHELVES), state="readonly"
        )
        shelf.grid(row=0, column=1, columnspan=2, sticky="ew", pady=3, padx=(10, 0))
        shelf.bind("<<ComboboxSelected>>", lambda _e: self._refresh_state())
        ttk.Label(acct, text="Username").grid(row=1, column=0, sticky="w", pady=3)
        user = ttk.Entry(acct, textvariable=self.v_user)
        user.grid(row=1, column=1, columnspan=2, sticky="ew", pady=3, padx=(10, 0))
        ttk.Label(acct, text="Password").grid(row=2, column=0, sticky="w", pady=3)
        self.ent_pass = ttk.Entry(acct, textvariable=self.v_pass, show="•")
        self.ent_pass.grid(row=2, column=1, sticky="ew", pady=3, padx=(10, 0))
        self.ent_pass.bind("<Return>", lambda _e: self.start())
        show = ttk.Checkbutton(
            acct, text="Show", variable=self.v_show, command=self._toggle_password
        )
        show.grid(row=2, column=2, padx=(8, 0))
        remember = ttk.Checkbutton(
            acct, text="Remember my username", variable=self.v_remember
        )
        remember.grid(row=3, column=1, sticky="w", padx=(10, 0), pady=(4, 0))
        self._ttk_inputs += [shelf, user, self.ent_pass, show, remember]

        # books
        books = ttk.LabelFrame(root, text="Books", padding=12, style="Card.TLabelframe")
        books.pack(fill="x", pady=(10, 0))
        books.columnconfigure(0, weight=1)
        whole = ttk.Checkbutton(
            books,
            text="Download my whole shelf",
            variable=self.v_whole,
            command=self._refresh_state,
        )
        whole.grid(row=0, column=0, sticky="w")
        box = ttk.Frame(books)
        box.grid(row=1, column=0, sticky="ew", pady=(6, 4))
        box.columnconfigure(0, weight=1)
        self.txt_books = tk.Text(
            box,
            height=3,
            wrap="none",
            relief="solid",
            borderwidth=1,
            padx=6,
            pady=4,
            undo=True,
        )
        sb = ttk.Scrollbar(box, orient="vertical", command=self.txt_books.yview)
        self.txt_books.configure(yscrollcommand=sb.set)
        self.txt_books.grid(row=0, column=0, sticky="ew")
        sb.grid(row=0, column=1, sticky="ns")
        self.lbl_hint = ttk.Label(
            books, style="Hint.TLabel", wraplength=660, justify="left"
        )
        self.lbl_hint.grid(row=2, column=0, sticky="w")
        self._ttk_inputs.append(whole)

        # destination
        dest = ttk.LabelFrame(
            root, text="Save to", padding=12, style="Card.TLabelframe"
        )
        dest.pack(fill="x", pady=(10, 0))
        dest.columnconfigure(0, weight=1)
        out = ttk.Entry(dest, textvariable=self.v_out)
        out.grid(row=0, column=0, sticky="ew")
        browse = ttk.Button(dest, text="Choose…", command=self._browse)
        browse.grid(row=0, column=1, padx=(8, 0))
        opn = ttk.Checkbutton(
            dest, text="Open the folder when finished", variable=self.v_open
        )
        opn.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self._ttk_inputs += [out, browse, opn]

        # advanced (collapsible)
        self.adv_open = False
        self.btn_adv = ttk.Button(
            root, text="Advanced options  ▸", command=self._toggle_adv
        )
        self.btn_adv.pack(anchor="w", pady=(8, 0))
        self.adv = ttk.Frame(root, padding=(4, 8, 0, 0))
        spin = {"width": 6}
        ttk.Label(self.adv, text="Pages at once").grid(
            row=0, column=0, sticky="w", pady=3
        )
        s1 = ttk.Spinbox(self.adv, from_=1, to=50, textvariable=self.v_conc, **spin)
        s1.grid(row=0, column=1, padx=(10, 24))
        ttk.Label(self.adv, text="Retries").grid(row=0, column=2, sticky="w")
        s2 = ttk.Spinbox(self.adv, from_=0, to=50, textvariable=self.v_retries, **spin)
        s2.grid(row=0, column=3, padx=(10, 0))
        ttk.Label(self.adv, text="Timeout (seconds)").grid(
            row=1, column=0, sticky="w", pady=3
        )
        s3 = ttk.Spinbox(
            self.adv,
            from_=30,
            to=7200,
            increment=30,
            textvariable=self.v_timeout,
            **spin,
        )
        s3.grid(row=1, column=1, padx=(10, 24))
        ttk.Label(self.adv, text="Paper format").grid(row=1, column=2, sticky="w")
        fmt = ttk.Combobox(
            self.adv,
            textvariable=self.v_format,
            values=PAGE_FORMATS,
            state="readonly",
            width=10,
        )
        fmt.grid(row=1, column=3, padx=(10, 0))
        self._ttk_inputs += [s1, s2, s3, fmt]

        # actions
        actions = ttk.Frame(root)
        actions.pack(fill="x", pady=(14, 0))
        self.btn_start = ttk.Button(
            actions, text="Start download", default="active", command=self.start
        )
        self.btn_start.pack(side="left")
        self.btn_cancel = ttk.Button(actions, text="Cancel", command=self.cancel)
        self.btn_cancel.pack(side="left", padx=(8, 0))
        # Only ever determinate: macOS redraws an animated indeterminate bar
        # through CoreAnimation and it used >100% CPU. A text spinner is cheap.
        self.bar = ttk.Progressbar(actions, mode="determinate", maximum=100)
        self.bar.pack(side="left", fill="x", expand=True, padx=(14, 0))
        status_row = ttk.Frame(root)
        status_row.pack(anchor="w", fill="x", pady=(4, 0))
        self.v_spin = tk.StringVar()
        ttk.Label(status_row, textvariable=self.v_spin, width=2).pack(side="left")
        ttk.Label(status_row, textvariable=self.v_status, style="Sub.TLabel").pack(
            side="left"
        )

        # footer: packed before the log so that, when the window is short,
        # the log gets squeezed and the footer stays visible
        foot = ttk.Frame(root)
        foot.pack(side="bottom", fill="x", pady=(8, 0))
        link = ttk.Label(
            foot, text="Front-end for d4sd by garzj", style="Sub.TLabel", cursor="hand2"
        )
        link.pack(side="left")
        link.bind("<Button-1>", lambda _e: webbrowser.open(REPO_URL))
        ttk.Label(
            foot, text="Only download books you have access to.", style="Sub.TLabel"
        ).pack(side="right")

        # log
        logf = ttk.LabelFrame(
            root, text="Activity", padding=8, style="Card.TLabelframe"
        )
        logf.pack(fill="both", expand=True, pady=(8, 0))
        logf.columnconfigure(0, weight=1)
        logf.rowconfigure(0, weight=1)
        self.log_box = tk.Text(
            logf,
            height=6,
            wrap="word",
            state="disabled",
            relief="flat",
            borderwidth=0,
            padx=6,
            pady=4,
            font=self.f_mono,
        )
        lsb = ttk.Scrollbar(logf, orient="vertical", command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=lsb.set)
        self.log_box.grid(row=0, column=0, sticky="nsew")
        lsb.grid(row=0, column=1, sticky="ns")
        for tag, color in {
            "ok": "#30a46c",
            "err": "#e5484d",
            "warn": "#f5a524",
            "info": "#3b82f6",
            "dim": "#8e8e93",
        }.items():
            self.log_box.tag_configure(tag, foreground=color)

    def _toggle_password(self) -> None:
        self.ent_pass.configure(show="" if self.v_show.get() else "•")

    def _fit_height(self, wanted: int) -> int:
        """Window height that fits the content but stays on small screens."""
        limit = self.maxsize()[1] - (0 if sys.platform == "darwin" else 80)
        return max(600, min(wanted + 8, limit))

    def _toggle_adv(self) -> None:
        self.adv_open = not self.adv_open
        if self.adv_open:
            self.adv.pack(anchor="w", after=self.btn_adv)
            self.btn_adv.configure(text="Advanced options  ▾")
            self.update_idletasks()
            # grow only if the content no longer fits; never shrink the window
            wanted = self._fit_height(self.winfo_reqheight())
            if self.winfo_height() < wanted:
                self.geometry(f"{self.winfo_width()}x{wanted}")
        else:
            self.adv.pack_forget()
            self.btn_adv.configure(text="Advanced options  ▸")

    def _browse(self) -> None:
        start = (
            self.v_out.get() if os.path.isdir(self.v_out.get()) else str(Path.home())
        )
        chosen = filedialog.askdirectory(initialdir=start, title="Save books to")
        if chosen:
            self.v_out.set(chosen)

    # ----- config <-> form

    def _apply_config(self) -> None:
        c = self.cfg
        self.v_shelf.set(c["shelf"] if c["shelf"] in SHELVES else "Digi4school")
        self.v_user.set(c["user"] if c["remember_user"] else "")
        self.v_remember.set(bool(c["remember_user"]))
        self.v_whole.set(bool(c["whole_shelf"]))
        self.txt_books.insert("1.0", c["books"])
        self.v_out.set(c["out_dir"])
        self.v_open.set(bool(c["open_when_done"]))
        self.v_conc.set(str(c["concurrency"]))
        self.v_retries.set(str(c["retries"]))
        self.v_timeout.set(str(c["timeout"]))
        self.v_format.set(c["format"] if c["format"] in PAGE_FORMATS else "(default)")

    def _form(self) -> dict:
        """Current form values. Raises ValueError with a friendly message."""

        def num(var: tk.StringVar, label: str, lo: int, hi: int) -> int:
            try:
                n = int(var.get())
            except ValueError:
                raise ValueError(f"{label} must be a whole number.") from None
            if not lo <= n <= hi:
                raise ValueError(f"{label} must be between {lo} and {hi}.")
            return n

        v = {
            "shelf": self.v_shelf.get(),
            "shelf_id": SHELVES.get(self.v_shelf.get(), "digi"),
            "user": self.v_user.get().strip(),
            "password": self.v_pass.get(),
            "books": self.txt_books.get("1.0", "end").strip(),
            "whole_shelf": self.v_whole.get(),
            "out_dir": os.path.expanduser(self.v_out.get().strip()),
            "format": self.v_format.get(),
            "concurrency": num(self.v_conc, "Pages at once", 1, 50),
            "retries": num(self.v_retries, "Retries", 0, 50),
            "timeout": num(self.v_timeout, "Timeout", 10, 86400),
        }
        if not v["user"]:
            raise ValueError("Enter your username.")
        if not v["password"]:
            raise ValueError("Enter your password.")
        if not v["whole_shelf"] and not parse_books(v["books"]):
            raise ValueError(
                "Add at least one book, or tick “Download my whole shelf”."
            )
        if not v["out_dir"]:
            raise ValueError("Choose a folder to save into.")
        return v

    def _remember(self, v: dict) -> None:
        keep = self.v_remember.get()
        save_config(
            {
                "shelf": v["shelf"],
                "user": v["user"] if keep else "",
                "remember_user": keep,
                "books": self.txt_books.get("1.0", "end").strip(),
                "whole_shelf": v["whole_shelf"],
                "out_dir": v["out_dir"],
                "open_when_done": self.v_open.get(),
                "concurrency": v["concurrency"],
                "retries": v["retries"],
                "timeout": v["timeout"],
                "format": v["format"],
            }
        )  # the password is never written to disk

    # ----- enabled / disabled state

    def _refresh_state(self) -> None:
        running = self.proc is not None
        for w in self._ttk_inputs:
            w.state(["disabled"] if running else ["!disabled"])
        self.txt_books.configure(
            state="disabled" if running or self.v_whole.get() else "normal"
        )
        self.lbl_hint.configure(
            text=SHELF_HINTS[SHELVES.get(self.v_shelf.get(), "digi")]
        )
        self.btn_start.state(
            ["disabled"] if running or not self.runner else ["!disabled"]
        )
        self.btn_cancel.state(["!disabled"] if running else ["disabled"])

    # ----- running d4sd

    def start(self) -> None:
        if self.proc is not None:
            return
        if not self.runner:
            messagebox.showerror(
                APP_NAME,
                "Node.js was not found. Install it from "
                f"{NODE_URL} and reopen this app.",
            )
            return
        try:
            v = self._form()
            os.makedirs(v["out_dir"], exist_ok=True)
        except ValueError as e:
            messagebox.showwarning(APP_NAME, str(e))
            return
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Can't use that folder:\n{e}")
            return
        self._remember(v)

        self._clear_log()
        shown = " ".join(
            shlex.quote(a) for a in self.runner + build_args(v, mask_password=True)
        )
        self._log(f"$ {shown}", "dim")
        node = shutil.which("node", path=self.env["PATH"])
        if node:
            self._log(f"node: {node}", "dim")
        if self.runner_label.startswith("npx"):
            self._log(
                "d4sd isn't installed, so it's fetched with npx. The first run can "
                "take a few minutes while it downloads a browser.",
                "warn",
            )

        kwargs: dict = dict(
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=self.env,
            bufsize=0,
        )
        if os.name == "posix":
            kwargs["start_new_session"] = True  # so Cancel can stop Chromium too
        else:
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            )
        try:
            self.proc = subprocess.Popen(self.runner + build_args(v), **kwargs)
        except OSError as e:
            self._log(f"Could not start d4sd: {e}", "err")
            self.v_status.set("Could not start")
            return

        self.cancelled = False
        self.ok_count = self.err_count = 0
        self.last_out_dir = v["out_dir"]
        self.bar.configure(value=0)
        self.v_status.set("Starting…")
        self._refresh_state()
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        self._spin_i = 0
        self._spin(self.proc)

    def _spin(self, proc: subprocess.Popen) -> None:
        """Tiny text spinner shown while d4sd runs."""
        if proc is not self.proc:
            self.v_spin.set("")
            return
        self.v_spin.set("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[self._spin_i % 10])
        self._spin_i += 1
        self.after(130, self._spin, proc)

    def cancel(self) -> None:
        proc = self.proc
        if proc is None:
            return
        self.cancelled = True
        self.v_status.set("Cancelling…")
        self._signal(proc, signal.SIGTERM if os.name == "posix" else None)
        self.after(
            4000,
            lambda: proc.poll() is None
            and self._signal(proc, signal.SIGKILL if os.name == "posix" else None),
        )

    @staticmethod
    def _signal(proc: subprocess.Popen, sig: int | None) -> None:
        try:
            if os.name == "posix" and sig is not None:
                os.killpg(proc.pid, sig)
            else:
                proc.terminate()
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def _reader(self, proc: subprocess.Popen) -> None:
        """Background thread: split the child's output into lines."""
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        fd = proc.stdout.fileno()  # type: ignore[union-attr]
        buf = ""
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += decoder.decode(chunk)
            *lines, buf = re.split(r"[\r\n]+", buf)
            for line in lines:
                self.events.put(("line", proc, line))
        buf += decoder.decode(b"", final=True)
        if buf.strip():
            self.events.put(("line", proc, buf))
        self.events.put(("exit", proc, proc.wait()))

    def _pump(self) -> None:
        try:
            while True:
                kind, proc, payload = self.events.get_nowait()
                if proc is not self.proc:
                    continue
                if kind == "line":
                    self._on_line(payload)
                else:
                    self._on_exit(payload)
        except queue.Empty:
            pass
        self.after(80, self._pump)

    def _on_line(self, raw: str) -> None:
        line = ANSI_RE.sub("", raw).rstrip()
        if not line.strip():
            return
        tag = classify(line)
        if tag == "ok":
            self.ok_count += 1
        elif tag == "err":
            self.err_count += 1

        m = PROGRESS_RE.search(line)
        if m and int(m.group(2)) > 0:
            self.bar.configure(value=int(m.group(3)))
            self.v_status.set(f"Page {m.group(1)} of {m.group(2)}")
            return  # progress ticks would flood the log
        m = RESOLVING_RE.match(line)
        if m:
            verb = "Looking up" if m.group(1) == "Resolving" else "Downloading"
            self.v_status.set(f"{verb} “{m.group(2)}”…")
        elif tag == "ok":
            self.v_status.set(line)
        self._log(line, tag)

    def _on_exit(self, code: int) -> None:
        self.proc = None
        self.bar.configure(value=0)
        self.v_spin.set("")
        if self.cancelled:
            status, tag = "Cancelled", "warn"
        elif self.ok_count and not self.err_count:
            n = self.ok_count
            status, tag = f"Done: {n} download{'s' if n != 1 else ''} finished", "ok"
        elif self.ok_count:
            status, tag = (
                f"Finished with problems: {self.ok_count} downloaded, "
                f"{self.err_count} issue(s). See the log."
            ), "warn"
        elif self.err_count or code != 0:
            status, tag = "Nothing was downloaded. See the log for details.", "err"
        else:
            status, tag = "Finished, but nothing was downloaded.", "warn"
        self.v_status.set(status)
        self._log(status, tag)
        self._refresh_state()
        if self.ok_count and not self.cancelled:
            self.bell()
            if self.v_open.get():
                reveal_folder(self.last_out_dir)

    def _on_close(self) -> None:
        if self.proc is not None:
            if not messagebox.askyesno(
                APP_NAME, "A download is still running. Stop it and quit?"
            ):
                return
            self._signal(self.proc, signal.SIGKILL if os.name == "posix" else None)
        self.destroy()

    # ----- log

    def _clear_log(self) -> None:
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _log(self, text: str, tag: str | None = None) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n", tag or ())
        if int(self.log_box.index("end-1c").split(".")[0]) > 3000:
            self.log_box.delete("1.0", "500.0")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
