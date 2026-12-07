#!/usr/bin/env python3
"""Build "d4sd Downloader.app" so the GUI opens with a double click (macOS).

    python3 build_app.py            # creates ./d4sd Downloader.app
    python3 build_app.py --install  # also copies it to ~/Applications

The app bundle is self-contained: it carries its own copy of d4sd_gui.py, so
you can move it anywhere. Re-run this script after editing d4sd_gui.py.
"""

from __future__ import annotations

import argparse
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_NAME = "d4sd Downloader"
BUNDLE_ID = "local.d4sd.downloader"

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>{name}</string>
  <key>CFBundleDisplayName</key><string>{name}</string>
  <key>CFBundleIdentifier</key><string>{bundle_id}</string>
  <key>CFBundleExecutable</key><string>launcher</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
"""

LAUNCHER = """#!/bin/bash
# Starts the d4sd GUI without opening a Terminal window.
DIR="$(cd "$(dirname "$0")/../Resources" && pwd)"
PY="{python}"
[ -x "$PY" ] || PY="$(command -v python3)"
exec "$PY" "$DIR/d4sd_gui.py" "$@"
"""


# ------------------------------------------------------------------ icon ----


def _in_triangle(px, py, a, b, c) -> bool:
    d1 = (px - b[0]) * (a[1] - b[1]) - (a[0] - b[0]) * (py - b[1])
    d2 = (px - c[0]) * (b[1] - c[1]) - (b[0] - c[0]) * (py - c[1])
    d3 = (px - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (py - a[1])
    neg = d1 < 0 or d2 < 0 or d3 < 0
    pos = d1 > 0 or d2 > 0 or d3 > 0
    return not (neg and pos)


def _glyph(x: float, y: float) -> bool:
    """White download arrow + tray, in 1024x1024 icon coordinates."""
    if 462 <= x <= 562 and 250 <= y <= 540:  # shaft
        return True
    if _in_triangle(x, y, (330, 510), (694, 510), (512, 700)):  # arrow head
        return True
    if 296 <= x <= 728 and 770 <= y <= 822:  # tray bottom
        return True
    return (296 <= x <= 348 or 676 <= x <= 728) and 690 <= y <= 822  # tray sides


def draw_icon(size: int = 1024) -> bytes:
    """Rounded-square gradient with a download glyph, as PNG bytes (pure Python)."""
    s = size / 1024
    margin, radius = 100 * s, 185 * s
    half = size / 2 - margin
    top, bottom = (79, 139, 255), (112, 70, 235)
    rows = bytearray()
    offsets = [(-0.33, -0.33), (0.33, -0.33), (-0.33, 0.33), (0.33, 0.33), (0, 0)]
    for yi in range(size):
        rows.append(0)  # PNG filter byte
        for xi in range(size):
            cx, cy = xi + 0.5 - size / 2, yi + 0.5 - size / 2
            # signed distance to the rounded square -> anti-aliased alpha
            qx, qy = abs(cx) - (half - radius), abs(cy) - (half - radius)
            dist = (
                (max(qx, 0) ** 2 + max(qy, 0) ** 2) ** 0.5
                + min(max(qx, qy), 0)
                - radius
            )
            alpha = min(max(0.5 - dist, 0.0), 1.0)
            if alpha <= 0:
                rows += b"\x00\x00\x00\x00"
                continue
            t = (xi + yi) / (2 * size)
            r, g, b = (top[i] + (bottom[i] - top[i]) * t for i in range(3))
            gx, gy = xi / s, yi / s
            if 290 <= gx <= 735 and 240 <= gy <= 830:
                cover = sum(_glyph(gx + dx / s, gy + dy / s) for dx, dy in offsets) / 5
                r, g, b = (c + (255 - c) * cover for c in (r, g, b))
            rows += bytes((int(r), int(g), int(b), int(alpha * 255)))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def make_icns(png_1024: Path, out: Path) -> bool:
    """Create an .icns from a 1024px PNG using macOS sips + iconutil."""
    if not (shutil.which("sips") and shutil.which("iconutil")):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        for base in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                px = base * scale
                name = f"icon_{base}x{base}{'@2x' if scale == 2 else ''}.png"
                subprocess.run(
                    [
                        "sips",
                        "-z",
                        str(px),
                        str(px),
                        str(png_1024),
                        "--out",
                        str(iconset / name),
                    ],
                    check=True,
                    capture_output=True,
                )
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(out)],
            check=True,
            capture_output=True,
        )
    return True


# ------------------------------------------------------------------- app ----


def ensure_icon() -> Path:
    """Write icon.png (256px, used for the Dock icon) and return the 1024px master."""
    master = HERE / "icon-1024.png"
    if not master.exists():
        print("Drawing icon…")
        master.write_bytes(draw_icon(1024))
    small = HERE / "icon.png"
    if not small.exists() and shutil.which("sips"):
        subprocess.run(
            ["sips", "-z", "256", "256", str(master), "--out", str(small)],
            check=True,
            capture_output=True,
        )
    return master


def build(dest_dir: Path) -> Path:
    app = dest_dir / f"{APP_NAME}.app"
    if app.exists():
        shutil.rmtree(app)
    macos, res = app / "Contents" / "MacOS", app / "Contents" / "Resources"
    macos.mkdir(parents=True)
    res.mkdir(parents=True)

    (app / "Contents" / "Info.plist").write_text(
        PLIST.format(name=APP_NAME, bundle_id=BUNDLE_ID), "utf-8"
    )
    launcher = macos / "launcher"
    launcher.write_text(LAUNCHER.format(python=sys.executable), "utf-8")
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    shutil.copy2(HERE / "d4sd_gui.py", res / "d4sd_gui.py")
    master = ensure_icon()
    if (HERE / "icon.png").exists():
        shutil.copy2(HERE / "icon.png", res / "icon.png")
    if not make_icns(master, res / "AppIcon.icns"):
        print("(sips/iconutil not found, so the app has no Finder icon)")
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--install", action="store_true", help="also copy the app to ~/Applications"
    )
    args = ap.parse_args()

    if sys.platform != "darwin":
        sys.exit("This builder is for macOS. On other systems run: python3 d4sd_gui.py")

    app = build(HERE)
    print(f"Built {app}")
    if args.install:
        target = Path.home() / "Applications"
        target.mkdir(exist_ok=True)
        installed = target / app.name
        if installed.exists():
            shutil.rmtree(installed)
        shutil.copytree(app, installed, symlinks=True)
        print(f"Installed {installed}")
    print(f"Python used by the launcher: {sys.executable}")


if __name__ == "__main__":
    main()
