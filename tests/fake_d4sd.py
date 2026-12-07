#!/usr/bin/env python3
"""Stand-in for the d4sd CLI so the GUI can be tested without a network or account.

FAKE_MODE=ok    prints a normal successful run (default)
FAKE_MODE=fail  prints errors only
FAKE_MODE=slow  prints one line, then hangs (for the cancel test)
FAKE_ARGV_OUT   if set, the received argv is written there as JSON
"""

import json
import os
import sys
import time

mode = os.environ.get("FAKE_MODE", "ok")
if os.environ.get("FAKE_ARGV_OUT"):
    with open(os.environ["FAKE_ARGV_OUT"], "w") as fh:
        json.dump(sys.argv[1:], fh)

print('Resolving "Englisch 1"...', flush=True)
if mode == "fail":
    print("Error: Login failed", flush=True)
elif mode == "slow":
    print('Downloading "Englisch 1"...', flush=True)
    time.sleep(60)
else:
    print('Downloading "Englisch 1"...', flush=True)
    for pct in (25, 50, 100):
        sys.stdout.write(f" ##### | {pct}/100 | {pct}% | ETA: 0s | Book: Englisch 1\r")
        sys.stdout.flush()
        time.sleep(0.05)
    print('\nSuccessfully downloaded "Englisch 1"!', flush=True)
