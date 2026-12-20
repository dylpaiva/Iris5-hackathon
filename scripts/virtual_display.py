#!/usr/bin/env python3
"""Run BRLTTY with its built-in "tt" (text terminal) braille driver and show that
"display" live in this terminal.

Why: it lets you exercise BRIDGE's *real* hardware path (BrlAPI -> BRLTTY -> driver)
without a physical display. BRIDGE will report it as "TTY via BRLTTY", never as a
physical device. Typing letters in this window acts like pressing keys on the display.

Usage:
    python3 scripts/virtual_display.py            # 40 cells, BrlAPI socket :7
    BRLAPI_HOST=:7 python -m bridge               # in another terminal

Requires: brltty (sudo apt install brltty).
"""

from __future__ import annotations

import argparse
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import time
import tty

ANSI = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][0-9A-Za-z]|\x1b[=>]|[\x0e\x0f]")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", default=":7", help="BrlAPI socket (default :7, so it won't clash with a system BRLTTY on :0)")
    ap.add_argument("--cells", type=int, default=40)
    args = ap.parse_args()
    if not shutil.which("brltty"):
        print("brltty is not installed. On Debian/Ubuntu: sudo apt install brltty", file=sys.stderr)
        return 1
    master, slave = pty.openpty()
    os.set_blocking(master, False)
    # size the pseudo-terminal so the tt driver renders a 1-line display of N cells
    import fcntl
    import struct
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, args.cells, 0, 0))
    proc = subprocess.Popen(
        ["brltty", "-n", "-q", "-b", "tt", "-d", os.ttyname(slave), "-B", "lines=1", "-x", "no",
         "-A", f"auth=none,host={args.socket}", "-e"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"Virtual braille display (BRLTTY tt driver) on BrlAPI socket {args.socket}.")
    print(f"Start BRIDGE with:  BRLAPI_HOST={args.socket} python -m bridge")
    print("Type letters here to press keys on the 'display'. Ctrl+C quits.\n")
    old = termios.tcgetattr(sys.stdin) if sys.stdin.isatty() else None
    if old:
        tty.setcbreak(sys.stdin)
    last = ""
    try:
        while proc.poll() is None:
            r, _, _ = select.select([master] + ([sys.stdin] if old else []), [], [], 0.2)
            if master in r:
                try:
                    data = os.read(master, 65536)
                except BlockingIOError:
                    data = b""
                text = ANSI.sub(b"", data).decode("utf-8", errors="replace")
                cells = "".join(ch for ch in text if "\u2800" <= ch <= "\u28ff")
                if cells and cells != last:
                    last = cells[-args.cells:]
                    stamp = time.strftime("%H:%M:%S")
                    print(f"\r[{stamp}] |{last}|", flush=True)
            if sys.stdin in r:
                ch = os.read(sys.stdin.fileno(), 32)
                os.write(master, ch)
    except KeyboardInterrupt:
        pass
    finally:
        if old:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old)
        proc.send_signal(signal.SIGTERM)
        proc.wait(5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
