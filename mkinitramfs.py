#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Copyright (c) 2026 Gary Beihl
"""Build the probe initramfs: compile probe-init.c static for riscv64 and pack it as
/init in a newc cpio archive (no cpio tool needed).

  mkinitramfs.py OUT.cpio [--cc riscv64-linux-gnu-gcc]
"""
import argparse, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def newc_entry(name, mode, data=b"", ino=1, rdev=(0, 0)):
    name_b = name.encode() + b"\0"
    hdr = "070701" + "".join("%08X" % v for v in (
        ino, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1], len(name_b), 0))
    out = hdr.encode() + name_b
    out += b"\0" * ((4 - len(out) % 4) % 4)
    out += data
    out += b"\0" * ((4 - len(out) % 4) % 4)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("--cc", default="riscv64-linux-gnu-gcc")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as td:
        exe = os.path.join(td, "init")
        subprocess.check_call([a.cc, "-static", "-O2", "-o", exe,
                               os.path.join(HERE, "probe-init.c")])
        init = open(exe, "rb").read()
    arc = b""
    ino = 1
    for d in ("dev", "proc", "sys"):
        arc += newc_entry(d, 0o040755, ino=ino)
        ino += 1
    # KEY: the kernel opens /dev/console before running /init; without it init has no stdout
    arc += newc_entry("dev/console", 0o020600, ino=ino, rdev=(5, 1))
    ino += 1
    arc += newc_entry("init", 0o100755, init, ino=ino)
    arc += newc_entry("TRAILER!!!", 0, ino=0)
    arc += b"\0" * ((512 - len(arc) % 512) % 512)
    with open(a.out, "wb") as f:
        f.write(arc)
    print("%s: %d bytes" % (a.out, len(arc)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
