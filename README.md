# upstream-qemu-harness

Boot test for RISC-V EDK2 firmware (OvmfPkg/RiscVVirt, DynamicTablesPkg) on QEMU `virt`,
for checking upstream EDK2 changes. Python 3 standard library plus a riscv64 cross gcc.
Written from QEMU's docs/system/riscv/virt.rst and EDK2's ShellPkg; no other sources.

Licence: BSD-2-Clause-Patent (the EDK2 licence). Copyright (c) 2026 Gary Beihl.

## Files

| file | what it does |
|---|---|
| `qemu-boot.py` | runs QEMU (pflash firmware, AIA, optional riscv-iommu-pci + NVMe), saves the serial log |
| `check.py` | judges a run (PASS/FAIL + summary.json), or compares two runs |
| `mkinitramfs.py` | builds a tiny initramfs whose /init is `probe-init.c` |
| `probe-init.c` | waits for the IOMMU and NVMe, reads one disk block, lists ACPI tables, powers off |

## Prerequisites

```
sudo apt install gcc-riscv64-linux-gnu python3
# QEMU from a release tag (distro QEMU is too old):
git clone https://gitlab.com/qemu-project/qemu.git && cd qemu && git checkout v11.0.0
./configure --target-list=riscv64-softmmu --disable-docs && make -j"$(nproc)"
# EDK2's ACPI table viewer/validator, built from the same EDK2 tree:
build -a RISCV64 -t GCC -b DEBUG -p ShellPkg/ShellPkg.dsc \
      -m ShellPkg/Application/AcpiViewApp/AcpiViewApp.inf
# -> Build/Shell/DEBUG_GCC/RISCV64/AcpiViewApp.efi
```

A Linux kernel `Image` for riscv64 with ACPI, `CONFIG_RISCV_IOMMU(_PCI)` and
`CONFIG_BLK_DEV_NVME` built in (=y). A mainline `defconfig` build is a good start.

## 1. ACPI tables from the UEFI shell (no OS needed)

```
./qemu-boot.py shell --out runs/master-shell --qemu QEMU \
    --code FV/RISCV_VIRT_CODE.fd --vars FV/RISCV_VIRT_VARS.fd \
    --iommu --nvme --acpiview AcpiViewApp.efi
./check.py runs/master-shell
```

The shell runs `startup.nsh` from a read-only FAT drive: acpiview prints and validates every
table, then `reset -s`. PASS needs: the run ends, no firmware ASSERT, at least one table,
and no acpiview error outside the known-gap list.

Known acpiview gap (reported as `known`, not failed; `--strict` fails them): ShellPkg's MADT
parser has no RISC-V structures (RINTC 0x18, IMSIC 0x19, APLIC 0x1A, PLIC 0x1B), so it
prints "Unknown Interrupt Controller Structure, Type = 24/25/26". That is an acpiview
limitation, not a firmware fault.

## 2. Linux boot with device checks

```
./mkinitramfs.py runs/probe.cpio
./qemu-boot.py linux --out runs/master-linux --qemu QEMU \
    --code FV/RISCV_VIRT_CODE.fd --vars FV/RISCV_VIRT_VARS.fd \
    --iommu --nvme --kernel Image --initrd runs/probe.cpio
./check.py runs/master-linux --expect 'HARNESS iommu_count=[1-9]' \
                             --expect 'HARNESS nvme0n1=present read=4096'
```

PASS needs: the run ends (the probe init powers off), no ASSERT, no kernel panic, no
`ACPI Error` line, and every `--expect` pattern present. ACPI warnings are counted, not
failed (compare them against master instead).

## 3. A PR against upstream master

Run 1 and 2 on firmware built from upstream master, then on the PR branch, then:

```
./check.py --compare runs/master-shell runs/pr-shell
./check.py --compare runs/master-linux runs/pr-linux
```

Every `+` line (new table, new acpiview finding, new kernel ACPI message) should be one the
PR intends; every `-` line one it fixes.

## Defaults and why

- `-M virt,acpi=on,aia=aplic-imsic,aia-guests=1`, `-cpu rva23s64`, `-smp 4`, `-m 4G`.
- `aia-guests=1`: with QEMU's default of 0 guest interrupt files, Linux rejects the IMSIC
  ("imsic: invalid number of guest interrupt identities"), and then MSI, the APLIC and every
  PCI device fail to probe. `--aia-guests 0` reproduces that, and is the harness's negative
  control: the Linux check must FAIL with it.
- pflash images are padded to 32 MiB on copies (QEMU requires exactly 32 MiB); the input
  .fd files are never modified. Each run needs a new, empty `--out` directory.

## Seen on first use (12-06)

- Every Linux boot logs `[Firmware Bug]: Unsupported FADT revision 6.5, should be 6.6+`.
  Check whether upstream master's firmware shows it too before attributing it to a PR.
