#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Copyright (c) 2026 Gary Beihl
"""Boot RISC-V EDK2 firmware on QEMU virt and keep the serial console log.

Two modes:
  shell  boot to the UEFI shell; startup.nsh runs AcpiViewApp.efi (EDK2 ShellPkg)
         to print and validate every ACPI table, then powers off.
  linux  boot a kernel (and optional initrd) through the firmware via fw_cfg.

Every run writes OUT/console.log, OUT/qemu-cmd.txt and OUT/run.json.
Only the Python standard library is used. Written from QEMU's
docs/system/riscv/virt.rst and the EDK2 ShellPkg sources.
"""
import argparse, json, os, re, shutil, subprocess, sys, threading, time

END_LINUX = [r"reboot: Power down", r"HARNESS-INIT done", r"Kernel panic - not syncing",
             r"VFS: Unable to mount root fs"]
END_SHELL = [r"HARNESS-DONE"]
PFLASH_SIZE = 32 * 1024 * 1024


def build_cmd(a, out):
    # NOTE: QEMU virt needs pflash images of exactly 32 MiB (virt.rst); EDK2 builds them
    # smaller, so pad copies. VARS is written by the guest: never touch the input file.
    code_copy = os.path.join(out, "code.fd")
    vars_copy = os.path.join(out, "vars.fd")
    for src, dst in ((a.code, code_copy), (a.vars, vars_copy)):
        shutil.copyfile(src, dst)
        if os.path.getsize(dst) > PFLASH_SIZE:
            sys.exit("%s is larger than 32 MiB" % src)
        os.truncate(dst, PFLASH_SIZE)
    machine = "virt,pflash0=pflash0,pflash1=pflash1,acpi=on"
    if a.aia:
        machine += ",aia=" + a.aia
        # KEY: Linux rejects an IMSIC with 0 guest interrupt identities ("imsic: invalid
        # number of guest interrupt identities"); MSI, the APLIC and every PCI device
        # behind them then fail to probe. QEMU's default is aia-guests=0.
        if a.aia_guests:
            machine += ",aia-guests=%d" % a.aia_guests
    cmd = [a.qemu, "-M", machine, "-cpu", a.cpu, "-smp", str(a.smp), "-m", a.mem,
           "-nographic", "-no-reboot", "-nic", "none",
           "-blockdev", "node-name=pflash0,driver=file,read-only=on,filename=" + code_copy,
           "-blockdev", "node-name=pflash1,driver=file,filename=" + vars_copy]
    if a.iommu:
        cmd += ["-device", "riscv-iommu-pci"]
    if a.nvme:
        img = os.path.join(out, "nvme.img")
        with open(img, "wb") as f:
            f.truncate(64 * 1024 * 1024)
        cmd += ["-drive", "file=%s,if=none,id=nvm0,format=raw" % img,
                "-device", "nvme,serial=harness0,drive=nvm0"]
    if a.mode == "shell":
        esp = os.path.join(out, "esp")
        os.makedirs(esp, exist_ok=True)
        if a.acpiview:
            shutil.copyfile(a.acpiview, os.path.join(esp, "acpiview.efi"))
        nsh = ["@echo -off", "fs0:"]
        if a.acpiview:
            nsh.append("acpiview.efi")
        nsh += ["echo HARNESS-DONE", "reset -s"]
        with open(os.path.join(esp, "startup.nsh"), "w") as f:
            f.write("\r\n".join(nsh) + "\r\n")
        cmd += ["-drive", "file=fat:%s,format=raw,if=none,id=esp,readonly=on" % esp,
                "-device", "virtio-blk-pci,drive=esp"]
    else:
        cmd += ["-kernel", os.path.abspath(a.kernel), "-append", a.append]
        if a.initrd:
            cmd += ["-initrd", os.path.abspath(a.initrd)]
    cmd += a.extra
    return cmd


def run(cmd, log_path, ends, timeout):
    pat = re.compile("|".join(ends))
    t0 = time.time()
    state = {"end": None}
    with open(log_path, "wb") as log:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
        timer = threading.Timer(timeout, p.kill)
        timer.start()
        buf = b""
        for chunk in iter(lambda: p.stdout.read1(4096), b""):
            log.write(chunk)
            log.flush()
            buf = (buf + chunk)[-8192:]
            m = pat.search(buf.decode("utf-8", "replace"))
            if m and state["end"] is None:
                state["end"] = m.group(0)
                # NOTE: give the guest a moment to power off by itself
                threading.Timer(5, p.kill).start()
        rc = p.wait()
        timer.cancel()
    return {"rc": rc, "end": state["end"], "wall_s": round(time.time() - t0, 2),
            "timed_out": state["end"] is None and time.time() - t0 >= timeout - 1}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["shell", "linux"])
    ap.add_argument("--out", required=True, help="fresh output directory")
    ap.add_argument("--qemu", default="qemu-system-riscv64")
    ap.add_argument("--code", required=True, help="RISCV_VIRT_CODE.fd (32 MiB)")
    ap.add_argument("--vars", required=True, help="RISCV_VIRT_VARS.fd (copied, never modified)")
    ap.add_argument("--cpu", default="rva23s64")
    ap.add_argument("--smp", type=int, default=4)
    ap.add_argument("--mem", default="4G")
    ap.add_argument("--aia", default="aplic-imsic", help="'' for the PLIC")
    ap.add_argument("--aia-guests", type=int, default=1, help="0 = QEMU default (see KEY)")
    ap.add_argument("--iommu", action="store_true", help="add riscv-iommu-pci")
    ap.add_argument("--nvme", action="store_true", help="add an NVMe disk (64 MiB, blank)")
    ap.add_argument("--acpiview", help="AcpiViewApp.efi (shell mode)")
    ap.add_argument("--kernel", help="Linux Image (linux mode)")
    ap.add_argument("--initrd")
    ap.add_argument("--append", default="console=ttyS0 earlycon loglevel=8 acpi=force")
    ap.add_argument("--end", action="append", default=[], help="extra end-of-run regex")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("extra", nargs="*", help="after --: extra QEMU arguments")
    a = ap.parse_args()
    if a.mode == "linux" and not a.kernel:
        ap.error("linux mode needs --kernel")
    if os.path.exists(a.out) and os.listdir(a.out):
        ap.error("--out must be a new or empty directory: " + a.out)
    os.makedirs(a.out, exist_ok=True)
    cmd = build_cmd(a, a.out)
    with open(os.path.join(a.out, "qemu-cmd.txt"), "w") as f:
        f.write(" ".join(cmd) + "\n")
    ends = (END_SHELL if a.mode == "shell" else END_LINUX) + a.end
    res = run(cmd, os.path.join(a.out, "console.log"), ends, a.timeout)
    res.update({"mode": a.mode, "cmd": cmd})
    with open(os.path.join(a.out, "run.json"), "w") as f:
        json.dump(res, f, indent=1)
    print("%s: end=%r rc=%s wall=%ss%s" % (a.out, res["end"], res["rc"], res["wall_s"],
                                         " TIMEOUT" if res["timed_out"] else ""))
    return 0 if res["end"] else 1


if __name__ == "__main__":
    sys.exit(main())
