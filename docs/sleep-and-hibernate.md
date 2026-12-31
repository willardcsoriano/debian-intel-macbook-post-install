# Sleep and Hibernate: what happens when the lid closes

## Overview

Closing the lid keeps your session in memory, the way a Mac does. On a MacBookAir7,2 the laptop sleeps in deep mode (S3, suspend to RAM). Every other model keeps s2idle until deep sleep has been seen to wake on it. Hibernate to disk is only a guard, because resuming from it is unreliable on these MacBooks. Over eight months on one MacBookAir7,2, 17 of about 520 resumes failed: the firmware had moved part of its memory map by one 4 KiB page, so the kernel refused the saved session and started fresh. In deep sleep, systemd wakes hourly to check the battery and hibernates once it finds it at 5% or below; as of 2026-12-31 such a check has not been observed hibernating on this hardware. Deep sleep has one known risk: in April and May 2026 it failed to wake only on boots that had already resumed from hibernate. So after such a resume the laptop goes back to s2idle, with hibernate after 3 hours, until the next restart. This page explains the design at three levels: what you see, which parts of the system are involved, and what the kernel checks. It also records why the settings were chosen, what is still unexplained, and how to check each part yourself.

## Table of Contents

- [Overview](#overview)
- [High level: what you see](#high-level-what-you-see)
- [Mid level: the parts involved](#mid-level-the-parts-involved)
- [The low-battery guard](#the-low-battery-guard)
- [Low level: why hibernate resumes fail](#low-level-why-hibernate-resumes-fail)
- [The deep-sleep record](#the-deep-sleep-record)
- [Decision: deep sleep, with s2idle after a hibernate resume](#decision-deep-sleep-with-s2idle-after-a-hibernate-resume)
- [Still unexplained](#still-unexplained)
- [Checking it yourself](#checking-it-yourself)
- [Sources](#sources)

## High level: what you see

On a MacBookAir7,2:

| Situation | What happens | Waking up |
|---|---|---|
| Lid closed, on battery or plugged in | Sleeps in memory, in deep mode. About once an hour it wakes briefly to check the battery and sleeps again | Instant; nothing lost |
| A check finds the battery at 5% or below, on battery | Hibernates to the swap partition. Not yet observed on this hardware (see [The low-battery guard](#the-low-battery-guard)) | Slower, because the session is read back from disk. About 1 time in 30, it can't be read back, and the laptop starts fresh without your session. |
| Lid closed after the laptop has resumed from hibernate, until the next restart | Sleeps in s2idle, with a battery check every 30 minutes. On battery it hibernates after 3 hours, or at 5%; plugged in, it never does | Instant before it hibernates; after that, as above |
| Battery critically low while awake | UPower's critical action (`HybridSleep`) saves the session to disk, then sleeps, now in deep mode: systemd applies `MemorySleepMode=` to hybrid sleep too. The deep-sleep record below does not cover this path | Instant if the battery lasts. If not, the session is read back from disk, which failed often in the logs (see "Still unexplained") |

On every other model, nothing changes from earlier releases: s2idle, hibernate after 3 hours on battery or at 5%, never while plugged in. Deep sleep is left off because it has been seen to wake only on a MacBookAir7,2, and reports for other models are mixed ([omarchy#1840](https://github.com/basecamp/omarchy/issues/1840)).

A real Mac keeps the session in memory too. On portables, `pmset` defaults to `hibernatemode 3`, with an image on disk as the backup for power loss, and Apple's standby moves a sleeping notebook to that image after 3 hours on battery. This setup does not copy the 3-hour step for deep sleep: macOS resumes from its image every time, and here about 1 hibernate in 30 loses the session.

What this costs:
- **Battery in deep sleep:** drain not yet measured on this hardware.
- **Timer wakes:** the closed laptop wakes briefly once an hour to check the battery.
- **In s2idle** (other models, and after a hibernate resume): it draws a few watts, so a laptop closed in a bag stays warm for 3 hours or more. This laptop's worn battery holds about 35 Wh, so a 3-hour close uses roughly 15–25% of a full charge. Two measurements of the draw disagree, 3 W from UPower's history and about 1.75 W from systemd's own estimate. A wake partway through, such as a brief lid open, starts the 3 hours again, and the journal has shown a closed lid take 6 hours to hibernate instead of 3 (#108, not fixed).

One deep sleep of real length so far: on 2026-12-31 (kernel 6.12.122), on a boot with no hibernate resume, a lid close of 2 h 8 min woke on lid open with the session intact. Its battery level is not a drain figure, because the charger was connected at the close.

## Mid level: the parts involved

| Layer | File | What it does | Set by |
|---|---|---|---|
| XFCE power manager | xfconf `xfce4-power-manager` | Hands the lid switch to logind (`logind-handle-lid-switch=true`), because XFCE has no suspend-then-hibernate action | setup.sh, Battery and Power Management |
| logind | `/etc/systemd/logind.conf.d/10-lid.conf` | A lid close runs `suspend-then-hibernate`, on battery and on AC alike. It applies after a reboot. | setup.sh, Battery and Power Management |
| Model list | `/sys/class/dmi/id/product_name` | Deep sleep and the three rows marked "deep" apply only when the whole name is `MacBookAir7,2` | setup.sh (`deep_sleep_model`) |
| systemd-sleep | `/etc/systemd/sleep.conf` | Deep: `MemorySleepMode=deep`, `HibernateDelaySec=7d`, `HibernateOnACPower=no`, `SuspendEstimationSec=1h`. Otherwise: `MemorySleepMode=s2idle`, `HibernateDelaySec=3h`, `HibernateOnACPower=no`. Read on every sleep, so a change applies from the next one | setup.sh, Battery and Power Management |
| Fixed battery checks (deep) | `/etc/systemd/system/systemd-suspend-then-hibernate.service.d/20-fixed-battery-checks.conf` | `InaccessiblePaths=-/var/lib/systemd/sleep`, so every check comes `SuspendEstimationSec=` after the last | setup.sh (`fixed_battery_checks`) |
| Fallback sleep action (deep) | `/usr/local/sbin/s2idle-after-hibernate`, run by `s2idle-after-hibernate.service` | Before each sleep and after the wake, looks in the kernel log for a hibernate resume. If there is one, or the log can't be read, writes the drop-in below. setup.sh also looks once, in this boot's journal | setup.sh, Battery and Power Management |
| Fallback drop-in (deep) | `/run/systemd/sleep.conf.d/90-after-hibernate.conf` | `MemorySleepMode=s2idle`, `HibernateDelaySec=3h`, `HibernateOnACPower=no`, `SuspendEstimationSec=30min`. It overrides `sleep.conf`, and `/run` is emptied at boot, so a restart returns to deep sleep | the sleep action |
| UPower | `/etc/UPower/UPower.conf` | Its critical-battery action, `HybridSleep`, triggers when little time remains, not at a percentage (`UsePercentageForPolicy=false`) | setup.sh (`upower_time_policy`) |
| Kernel | `/etc/default/grub`; `/etc/initramfs-tools/conf.d/resume` | Deep: the command line names no sleep mode (setup.sh removes `mem_sleep_default=s2idle`, which earlier versions added; from the next boot). Otherwise: `mem_sleep_default=s2idle`. The resume file names the swap partition to resume from at boot | setup.sh sets the GRUB parameter; the Debian installer wrote the resume file |

Deep sleep is switched on only when the fallback action and the fixed-checks drop-in are both in place. If either fails, the s2idle settings are written and the run lists the failure. After writing `sleep.conf`, setup.sh warns if another file in `sleep.conf.d` sets a different `MemorySleepMode=`.

How the fallback knows: the kernel logs `PM: hibernation: hibernation exit` when a hibernation is over, and after a resume that is the running system. It logs the same line when a hibernate attempt fails without powering off, and when a hybrid sleep wakes from memory (`kernel/power/hibernate.c`, `hibernate()`). The action falls back in those cases too, from the next sleep: the sleep that follows a failed hibernate at once runs in the same `systemd-sleep` process, with the settings it had already loaded (`execute_s2h`).

How systemd 257 runs suspend-then-hibernate with `HibernateDelaySec=` set, as it is here in both cases (`man 5 systemd-sleep.conf`, and `src/sleep/sleep.c`):
1. It suspends with a wake-up timer on the real-time clock.
2. Each time the timer fires, it reads the battery level, works out when to check next (never later than the hibernate time), and suspends again. With the deep settings the next check is always `SuspendEstimationSec=` later (see [The low-battery guard](#the-low-battery-guard)). The s2idle settings let systemd estimate it from a saved discharge rate, except after a hibernate resume on a model with deep sleep, where the drop-in also hides that rate.
3. It hibernates once the battery is at 5% or below, or `HibernateDelaySec` has passed, whichever comes first.
4. On AC power, with `HibernateOnACPower=no`, each check moves the hibernate time a full delay ahead, so it never arrives while plugged in. After you unplug, hibernate comes at the first check that finds the laptop on battery with the time passed. With the 3-hour delay, that can be anywhere from soon after unplugging to 3 hours later, depending on when the last check on AC happened.
5. Any wake that isn't systemd's own timer ends the cycle, such as opening the lid briefly. The next lid close starts the delay again.
6. If hibernating fails, it suspends again and doesn't retry. A failed hibernate at 5% therefore ends with a flat battery.

The 5% floor depends on the kernel's reported battery level. `setup.sh` (`upower_time_policy`) notes that these batteries can misreport their full capacity, which skews percentages. A level that reads too low would make every lid close hibernate at once, and one that reads too high would let the battery run flat.

Two neighbours also matter:
- **The trackpad and keyboard-backlight hooks:** these run on every sleep and wake, through `install_sleep_action`.
- **The sessions-unfrozen drop-in (#65):** it stops systemd freezing user programs before sleep, which once made every suspend fail.

## The low-battery guard

This section is about deep sleep. It rests on systemd 257.13's source, read 2026-12-31.

**Why there is a hibernate delay.** `execute_s2h` in `src/sleep/sleep.c` has two ways to run suspend-then-hibernate:

- **No `HibernateDelaySec=`, and the battery reports an `alarm`,** as this laptop's does: it suspends once, with no timer. After the wake it hibernates only if the firmware's SMBIOS wake-up type says APM Timer. That field records what powered the machine on, so a wake from sleep is not expected to change it, and this path is not expected to hibernate.
- **A delay set:** `custom_timer_suspend` wakes on a timer (`CLOCK_BOOTTIME_ALARM`), and at the top of every cycle checks whether the battery is discharging and at 5% or below (`battery_is_discharging_and_low`). If it is, it hibernates.

The delay is 7 days: it is there to select the timed checks, and is longer than a charge is expected to last asleep, so that in practice only the battery check hibernates. `HibernateOnACPower=no` keeps a plugged-in laptop from hibernating when the 7 days pass.

**Why the checks come at a fixed interval.** Left alone, systemd plans the next check from a discharge rate it saves in `/var/lib/systemd/sleep/`, aiming 30 minutes before the battery would be empty (`get_total_suspend_interval` in `src/sleep/battery-capacity.c`). The rate is stored in whole percent per hour, rounded down (`estimate_battery_discharge_rate_per_hour`), so the check can be planned after the battery is already flat. When the file can't be read (`get_battery_discharge_rate`), `custom_timer_suspend` uses `SuspendEstimationSec=` for that cycle, and a failure to write it (`put_battery_discharge_rate`) is logged and ignored. A drop-in for `systemd-suspend-then-hibernate.service` therefore makes the directory inaccessible to it, so every cycle is `SuspendEstimationSec=` long.

As of 2026-12-31, neither a check hibernating at low battery nor the service sleeping with that directory inaccessible has been observed on this hardware.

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

## The deep-sleep record

From the kernel journal for 2026-04-07 to 2026-05-24, when this laptop slept in deep mode, counted 2026-12-31: 40 attempts, 36 woke.

| When it went to sleep | Woke | Never woke |
|---|---|---|
| No resume from hibernate earlier in that boot | 22 | 0 |
| At least one resume from hibernate earlier in that boot | 14 | 4 |

- **All 4 failures followed a hibernate resume in the same boot** (2026-05-14, 05-16, 05-18 and 05-24). Successful deep sleeps came in between, on boots that had not hibernated.
- **Something changed on 2026-05-14.** Before it, deep sleep after a hibernate resume woke 14 of 14 times; from then on, 0 of 4. Docker was installed that day and has stayed installed, so this data cannot separate it from the cause.
- **The kernel upgrade alone does not explain it:** deep sleep after a hibernate resume still woke on 6.12.85 on 05-11 and 05-12.
- **The first failure differs in kind.** The next boot found the hardware clock reset to 2023-01-01, which points to a power loss or a controller reset, not a hang on wake.

The split was found by looking at these same attempts, and the counts are small, so it is a lead, not a tested result.

**Re-tests, 2026-12-31** (kernel 6.12.122, systemd 257): one short deep sleep entered S3 and resumed cleanly, and a lid close of 2 h 8 min woke with the session intact.

To count again (sudo, or the `adm` or `systemd-journal` group):

```
journalctl _TRANSPORT=kernel --no-pager -o short-iso --since "2026-04-04" --until "2026-05-27" -g "Linux version|PM: suspend entry|PM: suspend exit|ACPI: PM: Waking up from system sleep state|Image signature found"
```

A deep attempt counts as woken when a `PM: suspend exit` follows its `PM: suspend entry (deep)` before the next `Linux version` line. The journal drops its oldest entries as it grows, so a later count can find fewer sleeps.

## Decision: deep sleep, with s2idle after a hibernate resume

**The choice:** on a MacBookAir7,2, a closed lid sleeps in deep mode. `suspend-then-hibernate` runs with `HibernateDelaySec=7d`, so that systemd checks the battery on a timer, and with systemd kept from its saved discharge rate, so that the timer is a fixed hour. Once a boot has resumed from hibernate, s2idle and the 3-hour hibernate come back until the next restart. Deep sleep is switched on only with both safeguards in place, and on no other model.

**Why:** a closed lid should cost little battery and wake at once. Each hibernate risks the session, about 1 in 30 for a lid close, so it should happen only when the session would otherwise be lost. The record does not show deep sleep failing on its own, only after a hibernate resume.

**Rejected:**
- **Keeping s2idle and fixing the 6-hour restart (#108):** every long close would still drain and heat the laptop for 3 hours.
- **A short hibernate delay (10 minutes, and 30 minutes before that):** most lid closes became hibernates, and each one risked the session.
- **No hibernate delay:** systemd then relies on the battery's alarm, and is not expected to hibernate (see [The low-battery guard](#the-low-battery-guard)).
- **Letting systemd estimate when to check:** its rounded-down rate can put the check after the battery is flat.
- **Deep sleep on every Intel MacBook:** all the evidence is from one MacBookAir7,2, and other models have reports of deep sleep not waking.
- **Deep sleep with macOS's 3-hour standby:** hibernate still loses the session about 1 time in 30, and deep sleep after a hibernate resume is the combination that failed.
- **Plain suspend with no hibernate:** a battery that runs flat loses the session with no warning.
- **A hook in `/usr/lib/systemd/system-sleep`:** the manual calls these hacks and the folder belongs to packages; `install_sleep_action` is this repo's route.
- **Patching or relaxing the kernel's check:** that would let a resume run over memory the firmware has moved, which risks corrupting memory.
- **Kernel parameters (`memmap=`, `add_efi_memmap`, `nokaslr`):** they can't change the map the check covers (see the low level).

systemd's `MemorySleepMode=`, suspend-then-hibernate and `InaccessiblePaths=` do the main job as built in. No setting turns the estimate off, so the drop-in denies it its input. Nothing built in changes the sleep mode after a hibernate resume, so that part is a small sleep action.

**What would change it:**
- deep sleep failing to wake on a boot that had not resumed from hibernate, which would break the lead
- deep sleep waking after hibernate resumes on a newer kernel, which would make the fallback unnecessary
- the 5% check not firing, or the service not sleeping with its directory inaccessible
- deep sleep seen to wake on another model, which adds it to the list
- a newer systemd that plans its checks differently
- the measured drain of deep sleep being too high for the battery
- the awake-hibernate investigation (#95) finding a trigger that can be avoided, or `HibernateMode=shutdown` (#95) proving to avoid the shifted map

## Still unexplained

Not yet known about deep sleep:
- **Why it fails after a hibernate resume,** if the lead holds at all.
- **Whether the 5% check fires** (see [The low-battery guard](#the-low-battery-guard)).
- **What it draws** while the lid is closed.

These are tracked in #95:
- **What starts the hibernates while awake.** The likely cause is UPower's critical-battery action (`HybridSleep`), or systemd finding a low or misread battery. Confirming it needs the system journal (`sudo journalctl -b <boot> -u systemd-logind -u upower`). These hibernates lose the session about half the time, far more often than lid closes do, and this design doesn't change them.
- **Whether `HibernateMode=shutdown` avoids the shift.** It powers off (ACPI S5) instead of entering S4. Since the shift follows boots that didn't end normally, it might help, but it is untested.
- **Other losses outside the 17 failures:** one session ended in a hibernate whose image wasn't found on the next boot. Three hibernates failed because swap was full (`Image saving failed: -28`).

## Checking it yourself

Commands marked "sudo" need it, because the kernel log is readable only by root or the `adm` or `systemd-journal` groups.

Checked on 2026-12-31 (Debian 13, kernel 6.12, systemd 257):

- **The sleep settings systemd uses:** `systemd-analyze cat-config systemd/sleep.conf`. Files listed later win.
- **Sleep mode and hibernate method:** `cat /sys/power/mem_sleep /sys/power/disk`. The one in brackets is active.
- **The model name:** `cat /sys/class/dmi/id/product_name`
- **Which mode each sleep used (sudo):** `sudo journalctl _TRANSPORT=kernel -g 'PM: suspend entry'`, ending `(deep)` or `(s2idle)`.
- **The battery's alarm and full charge:** `cat /sys/class/power_supply/BAT0/alarm /sys/class/power_supply/BAT0/charge_full`
- **The discharge rate systemd has saved:** `cat /var/lib/systemd/sleep/battery_discharge_percentage_rate_per_hour`. The second number is percent per hour.

Not yet run on a laptop with this design installed:

- **That the service still sleeps with the directory inaccessible (to be confirmed on the laptop):** close the lid, open it, then `sudo journalctl -b -u systemd-suspend-then-hibernate.service` shows no failure.
- **What the service is denied:** `systemctl show -p InaccessiblePaths systemd-suspend-then-hibernate.service`
- **The settings and the fallback:** `systemd-analyze cat-config systemd/sleep.conf` shows deep, and the fallback drop-in too while it is on.
- **The kernel command line:** `cat /proc/cmdline`. On a MacBookAir7,2, after setup and a restart, it has no `mem_sleep_default=`.
- **Whether the fallback is on:** `cat /run/systemd/sleep.conf.d/90-after-hibernate.conf`. No such file means deep sleep.
- **The fallback's service:** `systemctl status s2idle-after-hibernate.service`
- **Whether this boot's log shows a hibernate resume (sudo):** `sudo journalctl -k -b 0 | grep 'PM: hibernation: hibernation exit'`
- **Whether a closed laptop checked its battery and hibernated (sudo):** `sudo journalctl -b -u systemd-suspend-then-hibernate.service`

Checked on 2026-12-03:

- **Where the kernel resumes from:** `cat /etc/initramfs-tools/conf.d/resume`
- **Each boot:** `journalctl --list-boots`. A resume that worked continues the same boot, and a failed one starts a new boot.
- **Whether a boot began with a failed resume (sudo):** `sudo journalctl -k -b <boot> | grep -E 'Image signature found|inconsistent memory map'`
- **This boot's firmware memory map, in order:** `for i in $(ls -v /sys/firmware/memmap); do d=/sys/firmware/memmap/$i; echo "$(cat $d/start) $(cat $d/end) $(cat $d/type)"; done`
- **Any past boot's map, as the kernel logged it (sudo):** `sudo journalctl -k -b <boot> | grep BIOS-e820`. Compare two boots with `diff`.
- **What started a hibernate (sudo):** `sudo journalctl -b <boot> -u systemd-logind -u upower`
- **Battery size and current draw:** `upower -i /org/freedesktop/UPower/devices/battery_BAT0`, the `energy-full` and `energy-rate` lines.

## Sources

- Linux v6.12: `kernel/power/hibernate.c` (the `hibernation exit` line), `arch/x86/power/hibernate.c` (the e820 checksum), `arch/x86/kernel/setup.c` (`e820__memory_setup` before `parse_early_param`), and `Documentation/admin-guide/pm/sleep-states.rst`
- Linux commits 62a03defeabd (the check) and f5d1499ae209 (CRC32)
- `man 5 systemd-sleep.conf`, and `src/sleep/sleep.c` and `src/sleep/battery-capacity.c` in systemd 257.13: suspend-then-hibernate, `MemorySleepMode=`, `HibernateDelaySec=`, `HibernateOnACPower=`, `SuspendEstimationSec=`
- Apple `pmset(1)` (`hibernatemode`, `standbydelayhigh`/`standbydelaylow`) and Apple Support HT202124 (standby after 3 hours, notebooks on battery)
- Reports of the same one-page shift on other Macs: omacom/omarchy#12466 (MacBookAir5,2) and omacom/omarchy-pkgs#968 (MacBookPro10,1)
