// SPDX-License-Identifier: BSD-2-Clause-Patent
// Copyright (c) 2026 Gary Beihl
//
// Minimal /init for the QEMU boot test: mount the kernel filesystems, wait for the
// IOMMU and NVMe devices to probe, read one block from the disk (DMA through the IOMMU
// when one translates it), list the ACPI tables, print one HARNESS line per fact, and
// power off. Built static: riscv64-linux-gnu-gcc -static -O2 -o init probe-init.c

#include <dirent.h>
#include <stdarg.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <unistd.h>

static int kmsg = -1;

// KEY: every result line goes to stdout AND to /dev/kmsg, so it reaches the serial log
// through the kernel even when the initial console cannot be opened
static void say(const char *fmt, ...)
{
  char line[1200];
  va_list ap;

  va_start(ap, fmt);
  vsnprintf(line, sizeof line, fmt, ap);
  va_end(ap);
  fputs(line, stdout);
  fflush(stdout);
  if (kmsg >= 0)
    if (write(kmsg, line, strlen(line)) < 0)
      kmsg = -1;
}

static int count_dir(const char *path, char *names, size_t len)
{
  DIR *d = opendir(path);
  struct dirent *e;
  int n = 0;

  names[0] = 0;
  if (!d)
    return -1;
  while ((e = readdir(d)) != NULL) {
    if (e->d_name[0] == '.')
      continue;
    n++;
    if (strlen(names) + strlen(e->d_name) + 2 < len) {
      strcat(names, e->d_name);
      strcat(names, " ");
    }
  }
  closedir(d);
  return n;
}

int main(void)
{
  char names[1024];
  unsigned char block[4096];
  int i, n_iommu = 0, fd;
  ssize_t got = -1;
  struct stat st;

  mount("proc", "/proc", "proc", 0, NULL);
  mount("sysfs", "/sys", "sysfs", 0, NULL);
  mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
  // NOTE: reopen the console on the devtmpfs node in case the initramfs one was missing
  fd = open("/dev/console", O_RDWR);
  if (fd >= 0) {
    dup2(fd, 0);
    dup2(fd, 1);
    dup2(fd, 2);
    if (fd > 2)
      close(fd);
  }
  kmsg = open("/dev/kmsg", O_WRONLY);
  say("HARNESS-INIT start\n");

  // NOTE: probes may be deferred until the IOMMU is up; poll for up to 20 s
  for (i = 0; i < 40; i++) {
    n_iommu = count_dir("/sys/class/iommu", names, sizeof names);
    if (stat("/dev/nvme0n1", &st) == 0 && n_iommu > 0)
      break;
    usleep(500000);
  }
  n_iommu = count_dir("/sys/class/iommu", names, sizeof names);
  say("HARNESS iommu_count=%d names=%s\n", n_iommu, names);

  fd = open("/dev/nvme0n1", O_RDONLY);
  if (fd >= 0) {
    got = read(fd, block, sizeof block);
    close(fd);
  }
  say("HARNESS nvme0n1=%s read=%zd\n", fd >= 0 ? "present" : "absent", got);

  count_dir("/sys/kernel/iommu_groups", names, sizeof names);
  say("HARNESS iommu_groups=%s\n", names);
  count_dir("/sys/firmware/acpi/tables", names, sizeof names);
  say("HARNESS acpi_tables=%s\n", names);

  say("HARNESS-INIT done\n");
  fflush(stdout);
  sync();
  reboot(RB_POWER_OFF);
  return 0;
}
