# Sleep and Hibernate: what happens when the lid closes

## Overview

Closing the lid keeps your session in memory, the way a Mac does. On battery, the laptop hibernates to disk after 3 hours of sleep, or once the battery reaches 5%. Plugged in, it never hibernates. Hibernate is kept as a fallback because resuming from it is unreliable on these MacBooks. Over eight months on one MacBookAir7,2, 17 of about 520 resumes failed: the firmware had moved part of its memory map by one 4 KiB page, so the kernel refused the saved session and started fresh. Sleep is s2idle, because deep sleep (S3) stopped waking reliably on this hardware in May 2026, and s2idle draws a few watts. This page explains the design at three levels: what you see, which parts of the system are involved, and what the kernel checks. It also records why the settings were chosen, what is still unexplained, and how to check each part yourself.

## Table of Contents

- [Overview](#overview)
- [High level: what you see](#high-level-what-you-see)
- [Mid level: the parts involved](#mid-level-the-parts-involved)
- [Low level: why hibernate resumes fail](#low-level-why-hibernate-resumes-fail)
- [Decision: hibernate only as the fallback](#decision-hibernate-only-as-the-fallback)
- [Still unexplained](#still-unexplained)
- [Checking it yourself](#checking-it-yourself)
- [Sources](#sources)

## High level: what you see

| Situation | What happens | Waking up |
|---|---|---|
| Lid closed on battery, for less than 3 hours | Sleeps in memory (s2idle) | Instant; nothing lost |
| Lid closed on battery, for 3 hours or more | Wakes briefly and hibernates to the swap partition | Slower, because the session is read back from disk. About 1 time in 30, it can't be read back, and the laptop starts fresh without your session. |
| Battery reaches 5% while asleep | Hibernates, however long the lid has been closed | As above |
| Lid closed while plugged in | Sleeps in memory for as long as it stays plugged in | Instant |
| Battery critically low while awake | UPower's critical action (`HybridSleep`) saves the session to disk, then sleeps | Instant if the battery lasts. If not, the session is read back from disk, which failed often in the logs (see "Still unexplained") |

A real Mac does almost the same. On portables, `pmset` defaults to `hibernatemode 3`: the session stays in memory, and an image on disk is only the backup for power loss. Apple's standby moves a sleeping notebook to that image after 3 hours, and only on battery. The difference is that macOS resumes from its image every time, and here about 1 hibernate in 30 loses the session. So hibernate stays the fallback, never the normal path.

What this costs:
- **Heat:** a laptop closed in a bag stays warm for 3 hours or more, because s2idle keeps drawing power. A wake partway through, such as a brief lid open, starts the 3 hours again (see the mid level).
- **Battery:** this laptop's worn battery holds about 35 Wh, so a 3-hour close uses roughly 15–25% of a full charge.
- **Draw:** two measurements disagree, 3 W from UPower's history and about 1.75 W from systemd's own estimate.

## Mid level: the parts involved

| Layer | File | What it does | Set by |
|---|---|---|---|
| XFCE power manager | xfconf `xfce4-power-manager` | Hands the lid switch to logind (`logind-handle-lid-switch=true`), because XFCE has no suspend-then-hibernate action | setup.sh, Battery and Power Management |
| logind | `/etc/systemd/logind.conf.d/10-lid.conf` | A lid close runs `suspend-then-hibernate`, on battery and on AC alike. It applies after a reboot. | setup.sh, Battery and Power Management |
| systemd-sleep | `/etc/systemd/sleep.conf` | Decides when suspend becomes hibernate: `HibernateDelaySec=3h`, `HibernateOnACPower=no`, `MemorySleepMode=s2idle`. It is read on every sleep, so a change applies from the next one. | setup.sh, Battery and Power Management |
| UPower | `/etc/UPower/UPower.conf` | Its critical-battery action, `HybridSleep`, triggers when little time remains, not at a percentage (`UsePercentageForPolicy=false`) | setup.sh (`upower_time_policy`) |
| Kernel | GRUB's `mem_sleep_default=s2idle`; `/etc/initramfs-tools/conf.d/resume` | Sleeps in s2idle rather than deep sleep, and finds the swap partition to resume from at boot | setup.sh sets the GRUB parameter; the Debian installer wrote the resume file |

How systemd 257 runs suspend-then-hibernate (`man 5 systemd-sleep.conf`, and `src/sleep/sleep.c`):
1. It suspends with a wake-up timer on the real-time clock.
2. Each time the timer fires, it reads the battery level and discharge rate, works out when to check next (never later than the hibernate time), and suspends again.
3. It hibernates once the battery is below 5% or `HibernateDelaySec` has passed, whichever comes first.
4. On AC power, with `HibernateOnACPower=no`, each check moves the hibernate time to 3 hours ahead, so it never arrives while plugged in. After you unplug, hibernate comes at the first check that finds the laptop on battery with the time passed. That can be anywhere from soon after unplugging to 3 hours later, depending on when the last check on AC happened.
5. Any wake that isn't systemd's own timer ends the cycle, such as opening the lid briefly. The next lid close starts a new 3 hours.
6. If hibernating fails, it suspends again and doesn't retry. A failed hibernate at 5% therefore ends with a flat battery.

The 5% floor depends on the kernel's reported battery level. `setup.sh` (`upower_time_policy`) notes that these batteries can misreport their full capacity, which skews percentages. A level that reads too low would make every lid close hibernate at once, and one that reads too high would let the battery run flat.

Two neighbours also matter:
- **The trackpad and keyboard-backlight hooks:** these run on every sleep and wake, through `install_sleep_action`.
- **The sessions-unfrozen drop-in (#65):** it stops systemd freezing user programs before sleep, which once made every suspend fail.

## Low level: why hibernate resumes fail

**The check.** When x86 Linux hibernates, it stores a CRC32 of the firmware's memory map (`e820_table_firmware`) in the image header. On the next boot, the kernel loading the image computes the same checksum over the map the firmware gave that boot. If they differ, it prints `Hibernate inconsistent memory map detected!` and refuses the image (`arch/x86/power/hibernate.c`, `arch_hibernation_header_restore`). The check was added in commit 62a03defeabd as an MD5, and moved to CRC32 in f5d1499ae209. Its stated purpose is that an image restored over memory the firmware now uses differently can crash the machine or corrupt memory.

Kernel parameters can't help. The firmware copy of the map is taken in `e820__memory_setup` before early parameters are parsed, so `memmap=` and `add_efi_memmap` change only the kernel's working copy. `nokaslr` doesn't touch the map at all.

**What moves on this MacBook.** The map comes from the UEFI firmware through the EFI stub. It is the `BIOS-e820:` lines at the top of each boot's kernel log. Across 170 boots from 2026-04-04 to 2026-12-03, it took 4 forms, and they differ only in two firmware-reserved regions:
- **An occasional shift:** a reserved region starting near `0x8afa7000` moves up one page as a whole. It appeared on 11 boots.
- **A permanent change:** from 2026-07-16, a reserved region near `0x8ae37000` starts one page lower. The first resume after that change failed.

The occasional shift follows boots that didn't end normally. Every shifted boot came after a resume from hibernate, a failed resume, a session that died while asleep, or a deep-sleep wake that never happened. Of 145 boots that followed a normally running session, only 1 was shifted, and it came straight after a failed resume. A resume fails when the boot that hibernated and the boot that resumes saw different forms of the map. All 17 failures were such a mismatch, which is also why failures often come in pairs: a shifted boot that hibernates fails on its next resume too.

**The numbers this design rests on**, from this laptop's kernel logs, 2026-04-04 to 2026-12-03:
- **Overall:** about 504 resumes from hibernate worked, and 17 failed.
- **Lid closes:** 9 of the failures followed a lid close that hibernated after the delay, out of about 410 such closes.
- **Hibernates started while awake:** the other 8 failures followed a hibernate started while the laptop was in use, with no sleep before it. Those failed about half the time (see "Still unexplained").
- **Short closes:** about 40% of the lid closes that hibernated after the delay lasted less than 3 hours. Under this design they no longer hibernate, and neither do closes while plugged in.

## Decision: hibernate only as the fallback

**The choice:** suspend-then-hibernate with `HibernateDelaySec=3h`, `HibernateOnACPower=no`, and systemd's 5% battery floor.

**Why:** each hibernate risks the session, about 1 in 30 for a lid close, while sleeping in memory risks nothing. So hibernate should happen only when it saves something: a battery that would otherwise run flat, or a long drain. 3 hours on battery is macOS's own standby delay.

**Rejected:**
- **A short delay (10 minutes, and 30 minutes before that):** most lid closes became hibernates, and each one risked the session. The README also said nothing was lost.
- **Plain suspend with no hibernate:** at a few watts, the battery would run flat, and the session would be lost to a cold boot anyway.
- **Deep sleep (S3):** it worked on 38 of 42 tries in April and May 2026, then failed the last 4 (May 14–24). A failed wake needs a forced power-off. `setup.sh` links an outside report of the same.
- **Patching or relaxing the kernel's check:** that would let a resume run over memory the firmware has moved, which risks corrupting memory.
- **Kernel parameters (`memmap=`, `add_efi_memmap`, `nokaslr`):** they can't change the map the check covers (see the low level).

**What would change it:**
- the awake-hibernate investigation (#95) finding a trigger that can be avoided
- `HibernateMode=shutdown` (#95) proving to avoid the shifted map
- deep sleep waking reliably again on a newer kernel
- a battery replacement, which changes how long s2idle can last

## Still unexplained

These are tracked in #95:
- **What starts the hibernates while awake.** The likely cause is UPower's critical-battery action (`HybridSleep`), or systemd finding a low or misread battery. Confirming it needs the system journal (`sudo journalctl -b <boot> -u systemd-logind -u upower`). These hibernates lose the session about half the time, far more often than lid closes do, and this design doesn't change them.
- **Whether `HibernateMode=shutdown` avoids the shift.** It powers off (ACPI S5) instead of entering S4. Since the shift follows boots that didn't end normally, it might help, but it is untested.
- **Other losses outside the 17 failures:** one session ended in a hibernate whose image wasn't found on the next boot. Three hibernates failed because swap was full (`Image saving failed: -28`).

## Checking it yourself

These were checked on 2026-12-03 (Debian 13, kernel 6.12, systemd 257). Commands marked "sudo" need it, because the kernel log is readable only by root or the `adm` or `systemd-journal` groups.

- **The sleep settings systemd uses:** `systemd-analyze cat-config systemd/sleep.conf`
- **Sleep mode and hibernate method:** `cat /sys/power/mem_sleep /sys/power/disk`. The one in brackets is active, and `[s2idle]` is expected.
- **Where the kernel resumes from:** `cat /etc/initramfs-tools/conf.d/resume`
- **Each boot:** `journalctl --list-boots`. A resume that worked continues the same boot, and a failed one starts a new boot.
- **Whether a boot began with a failed resume (sudo):** `sudo journalctl -k -b <boot> | grep -E 'Image signature found|inconsistent memory map'`
- **This boot's firmware memory map, in order:** `for i in $(ls -v /sys/firmware/memmap); do d=/sys/firmware/memmap/$i; echo "$(cat $d/start) $(cat $d/end) $(cat $d/type)"; done`
- **Any past boot's map, as the kernel logged it (sudo):** `sudo journalctl -k -b <boot> | grep BIOS-e820`. Compare two boots with `diff`.
- **What started a hibernate (sudo):** `sudo journalctl -b <boot> -u systemd-logind -u upower`
- **Battery size and current draw:** `upower -i /org/freedesktop/UPower/devices/battery_BAT0`, the `energy-full` and `energy-rate` lines.

## Sources

- Linux v6.12: `arch/x86/power/hibernate.c` (the e820 checksum), `arch/x86/kernel/setup.c` (`e820__memory_setup` before `parse_early_param`), and `Documentation/admin-guide/pm/sleep-states.rst`
- Linux commits 62a03defeabd (the check) and f5d1499ae209 (CRC32)
- `man 5 systemd-sleep.conf` and `src/sleep/sleep.c` in systemd 257: suspend-then-hibernate, `HibernateDelaySec=`, `HibernateOnACPower=`, `SuspendEstimationSec=`
- Apple `pmset(1)` (`hibernatemode`, `standbydelayhigh`/`standbydelaylow`) and Apple Support HT202124 (standby after 3 hours, notebooks on battery)
- Reports of the same one-page shift on other Macs: omacom/omarchy#12466 (MacBookAir5,2) and omacom/omarchy-pkgs#968 (MacBookPro10,1)
