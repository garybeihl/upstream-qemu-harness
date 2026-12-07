#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Copyright (c) 2026 Gary Beihl
"""Judge a qemu-boot.py run, or compare two runs.

  check.py RUN [--expect REGEX ...]      summary.json + verdict, exit 0 = PASS
  check.py --compare BASE NEW            differences in tables and findings

A run FAILS on: no end marker (timeout), a firmware ASSERT, an unexpected kernel panic,
any ACPI error line from Linux, acpiview errors > 0, or a missing --expect pattern.
ACPI warnings and acpiview warnings are reported, not failed: compare them with --compare
against upstream master's run instead.
"""
import argparse, json, os, re, sys

FW_ASSERT = re.compile(r"ASSERT \S+|ASSERT_EFI_ERROR")
PANIC = re.compile(r"Kernel panic - not syncing: (.*)")
NO_ROOT = "VFS: Unable to mount root fs"
ACPI_ERR = re.compile(r"ACPI (BIOS )?Error|ACPI Error|ACPI: .*[Ff]ailed")
ACPI_WARN = re.compile(r"ACPI (BIOS )?Warning|ACPI Warning|\[Firmware Bug\]")
AV_TABLE = re.compile(r"-{3,}\s+([A-Z0-9]{4})\s+Table\s+-{3,}")
AV_ERR = re.compile(r"^\s*ERROR\s*:?(.*)", re.M)
AV_WARN = re.compile(r"^\s*WARNING\s*:?(.*)", re.M)
AV_STATS = re.compile(r"(\d+)\s+Error\(s\).*?(\d+)\s+Warning\(s\)", re.S)
HEX = re.compile(r"0x[0-9A-Fa-f]{6,}")
FW_STATUS_ERR = re.compile(r"^ERROR: C[0-9A-F]+:V[0-9A-F]+ .*", re.M)
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# KEY: acpiview findings that are gaps in acpiview itself, not firmware faults. Each entry
# names why. Reported as "known"; they do not fail a run (use --strict to fail them too).
KNOWN_ACPIVIEW = [
    # ShellPkg MadtParser.c has no parser for the RISC-V MADT structures that
    # MdePkg Acpi66.h defines: RINTC 0x18, IMSIC 0x19, APLIC 0x1A, PLIC 0x1B.
    re.compile(r"Unknown Interrupt Controller Structure, Type = (24|25|26|27)\b"),
]


def read_log(run):
    with open(os.path.join(run, "console.log"), "rb") as f:
        raw = f.read().decode("utf-8", "replace")
    return ANSI.sub("", raw.replace("\r", ""))


def summarize(run, expects, no_root_ok, strict=False):
    log = read_log(run)
    meta = json.load(open(os.path.join(run, "run.json")))
    s = {"run": run, "mode": meta["mode"], "end": meta["end"], "wall_s": meta["wall_s"],
         "fw_asserts": FW_ASSERT.findall(log)}
    panics = PANIC.findall(log)
    if no_root_ok:
        panics = [p for p in panics if NO_ROOT not in p]
    s["panics"] = panics
    lines = log.splitlines()
    s["acpi_errors"] = [l.strip() for l in lines if ACPI_ERR.search(l)]
    s["acpi_warnings"] = [l.strip() for l in lines if ACPI_WARN.search(l)]
    s["tables"] = sorted(set(AV_TABLE.findall(log)))
    s["fw_status_errors"] = sorted(set(FW_STATUS_ERR.findall(log)))
    # NOTE: acpiview's own output runs from its first table banner to "Table Statistics";
    # firmware status-code lines ("ERROR: C...:V...") outside it are not acpiview findings
    m = AV_TABLE.search(log)
    av = log[m.start():log.find("Table Statistics", m.start()) + 200] if m else ""
    errs = [HEX.sub("0x*", e.strip()) for e in AV_ERR.findall(av)]
    s["acpiview_known"] = [e for e in errs if any(k.search(e) for k in KNOWN_ACPIVIEW)]
    s["acpiview_errors"] = [e for e in errs if e not in s["acpiview_known"]]
    s["acpiview_warnings"] = [HEX.sub("0x*", w.strip()) for w in AV_WARN.findall(av)]
    st = AV_STATS.findall(log)
    s["acpiview_stats"] = [list(map(int, x)) for x in st]
    s["expect"] = {e: bool(re.search(e, log)) for e in expects}
    fails = []
    if not s["end"]:
        fails.append("no end marker (timeout or crash)")
    if s["fw_asserts"]:
        fails.append("firmware ASSERT")
    if s["panics"]:
        fails.append("kernel panic")
    if s["acpi_errors"]:
        fails.append("ACPI errors in the kernel log")
    if s["mode"] == "shell":
        if not s["tables"]:
            fails.append("acpiview printed no tables (missing --acpiview?)")
        if s["acpiview_errors"]:
            fails.append("acpiview errors: %d" % len(s["acpiview_errors"]))
        if strict and s["acpiview_known"]:
            fails.append("acpiview known-gap errors (--strict): %d" % len(s["acpiview_known"]))
    fails += ["missing expected: " + e for e, ok in s["expect"].items() if not ok]
    s["fails"] = fails
    s["verdict"] = "PASS" if not fails else "FAIL"
    return s


def compare(base, new):
    a = json.load(open(os.path.join(base, "summary.json")))
    b = json.load(open(os.path.join(new, "summary.json")))
    out = []
    for k in ("tables", "acpiview_errors", "acpiview_known", "fw_status_errors", "acpiview_warnings", "acpi_errors", "acpi_warnings"):
        sa, sb = set(a.get(k, [])), set(b.get(k, []))
        for x in sorted(sb - sa):
            out.append("+ %s: %s" % (k, x))
        for x in sorted(sa - sb):
            out.append("- %s: %s" % (k, x))
    out.append("verdict: base %s, new %s" % (a["verdict"], b["verdict"]))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", nargs="?")
    ap.add_argument("--expect", action="append", default=[],
                    help="regex that must appear in the console log (e.g. nvme0n1)")
    ap.add_argument("--no-root-ok", action="store_true",
                    help="a kernel booted without an initrd may end in the no-root panic")
    ap.add_argument("--strict", action="store_true", help="also fail on known acpiview gaps")
    ap.add_argument("--compare", nargs=2, metavar=("BASE", "NEW"))
    a = ap.parse_args()
    if a.compare:
        print("\n".join(compare(*a.compare)))
        return 0
    if not a.run:
        ap.error("give RUN or --compare BASE NEW")
    s = summarize(a.run, a.expect, a.no_root_ok, a.strict)
    with open(os.path.join(a.run, "summary.json"), "w") as f:
        json.dump(s, f, indent=1)
    print("%s: %s  tables=%d acpiview err/known/warn=%d/%d/%d acpi err/warn=%d/%d" % (
        a.run, s["verdict"], len(s["tables"]), len(s["acpiview_errors"]), len(s["acpiview_known"]),
        len(s["acpiview_warnings"]), len(s["acpi_errors"]), len(s["acpi_warnings"])))
    for f_ in s["fails"]:
        print("  FAIL: " + f_)
    return 0 if s["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
