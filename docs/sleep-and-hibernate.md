# Sleep and Hibernate: what happens when the lid closes

## Overview

Closing the lid keeps your session in memory, as a Mac does. On a MacBookAir7,2 that is one deep sleep (S3, suspend to RAM) until the lid is opened: no timer wakes it and nothing hibernates it, so a close long enough to empty the battery loses the session. A low-battery timer was dropped because deep sleep failed to wake when entered straight after a wake. Deep sleep has also failed after a resume from hibernate, so after one the laptop goes back to s2idle, with hibernate after 3 hours, until the next restart. Every other model keeps s2idle all the time.

## Table of Contents

- [Overview](#overview)
- [High level: what you see](#high-level-what-you-see)
- [Mid level: the parts involved](#mid-level-the-parts-involved)
- [Why there is no timer](#why-there-is-no-timer)
- [Low level: why hibernate resumes fail](#low-level-why-hibernate-resumes-fail)
- [The deep-sleep record](#the-deep-sleep-record)
- [Decision: one deep sleep, no timers](#decision-one-deep-sleep-no-timers)
- [Still unexplained](#still-unexplained)
- [Checking it yourself](#checking-it-yourself)
- [Sources](#sources)

## High level: what you see

On a MacBookAir7,2:

| Situation | What happens | Waking up |
|---|---|---|
| Lid closed, on battery or plugged in | One deep sleep until the lid is opened: no timed wake-ups, no hibernate | Instant; nothing lost while the battery lasts |
| The battery runs flat while the lid is closed | Nothing acts first | The session is lost |
| Lid closed after the laptop has resumed from hibernate, until the next restart | Sleeps in s2idle, waking now and then to check the battery. On battery it hibernates after 3 hours, or at 5%; plugged in, it never does | Instant before it hibernates. After that the session is read back from disk, and about 1 time in 30 it can't be |
| Battery critically low while awake | UPower's critical action (`HybridSleep`) saves the session to disk, then sleeps, now in deep mode: systemd applies `MemorySleepMode=` to hybrid sleep too. If the hybrid sleep fails, `systemd-sleep` tries a plain suspend at once in the same process, which is then deep too. The journal has no such failure since April 2026 (counted 2027-01-01), and hybrid sleep in deep mode is untested here. The deep-sleep record below does not cover this path | Instant if the battery lasts. If not, the session is read back from disk, which failed often in the logs (see "Still unexplained") |

On every other model, nothing changes from earlier releases: s2idle, hibernate after 3 hours on battery or at 5%, never while plugged in. Deep sleep is left off because it has been seen to wake only on a MacBookAir7,2, and reports for other models are mixed ([omarchy#1840](https://github.com/basecamp/omarchy/issues/1840)).

A real Mac keeps the session in memory too. On portables, `pmset` defaults to `hibernatemode 3`, with an image on disk as the backup for power loss, and Apple's standby moves a sleeping notebook to that image after 3 hours on battery. Deep sleep here has neither: macOS resumes from its image every time, and here about 1 hibernate in 30 loses the session.

What this costs:
- **No low-battery guard in deep sleep:** save your work before leaving the lid closed for a long time on battery. A guard is tracked in #111.
- **Battery in deep sleep:** drain not yet measured on this hardware.
- **In s2idle** (other models, and after a hibernate resume): it draws a few watts, so a laptop closed in a bag stays warm for 3 hours or more. This laptop's worn battery holds about 35 Wh, so a 3-hour close uses roughly 15–25% of a full charge. Two measurements of the draw disagree, 3 W from UPower's history and about 1.75 W from systemd's own estimate. A wake partway through, such as a brief lid open, starts the 3 hours again, and the journal has shown a closed lid take 6 hours to hibernate instead of 3 (#108, not fixed).

One deep sleep of real length that was ended by opening the lid: on 2026-12-31 (kernel 6.12.122), on a boot with no hibernate resume, a lid close of 2 h 8 min woke with the session intact. Its battery level is not a drain figure, because the charger was connected at the close.

## Mid level: the parts involved

| Layer | File | What it does | Set by |
|---|---|---|---|
| XFCE power manager | xfconf `xfce4-power-manager` | Hands the lid switch to logind (`logind-handle-lid-switch=true`), because XFCE has no suspend-then-hibernate action | setup.sh, Battery and Power Management |
| logind | `/etc/systemd/logind.conf.d/10-lid.conf` | A lid close asks for `suspend-then-hibernate`, on battery and on AC alike. Where `sleep.conf` disallows it, logind runs a plain suspend instead. It applies after a reboot | setup.sh, Battery and Power Management |
| Model list | `/sys/class/dmi/id/product_name` | Deep sleep and the rows marked "deep" apply only when the whole name is `MacBookAir7,2` | setup.sh (`deep_sleep_model`) |
| systemd-sleep and logind | `/etc/systemd/sleep.conf` | Deep: `AllowSuspendThenHibernate=no`, `MemorySleepMode=deep`. Otherwise: `AllowSuspendThenHibernate=yes`, `MemorySleepMode=s2idle`, `HibernateDelaySec=3h`, `HibernateOnACPower=no`. Read on every sleep, so a change applies from the next one | setup.sh, Battery and Power Management |
| Fallback sleep action (deep) | `/usr/local/sbin/s2idle-after-hibernate`, run by `s2idle-after-hibernate.service` | Before each sleep and after the wake, looks in the kernel log for a hibernate resume. If there is one, or the log can't be read, writes the drop-in below. setup.sh also looks once, in this boot's journal | setup.sh, Battery and Power Management |
| Fallback drop-in (deep) | `/run/systemd/sleep.conf.d/90-after-hibernate.conf` | `AllowSuspendThenHibernate=yes`, `MemorySleepMode=s2idle`, `HibernateDelaySec=3h`, `HibernateOnACPower=no`. It overrides `sleep.conf`, and `/run` is emptied at boot, so a restart returns to deep sleep | the sleep action |
| UPower | `/etc/UPower/UPower.conf` | Its critical-battery action, `HybridSleep`, triggers when little time remains, not at a percentage (`UsePercentageForPolicy=false`) | setup.sh (`upower_time_policy`) |
| Kernel | `/etc/default/grub`; `/etc/initramfs-tools/conf.d/resume` | Deep: the command line names no sleep mode (setup.sh removes `mem_sleep_default=s2idle`, which earlier versions added; from the next boot). Otherwise: `mem_sleep_default=s2idle`. The resume file names the swap partition to resume from at boot | setup.sh sets the GRUB parameter; the Debian installer wrote the resume file |

Deep sleep is switched on only when the fallback action is in place. If it fails, the s2idle settings are written and the run lists the failure. After writing `sleep.conf`, setup.sh names any setting that another file in `sleep.conf.d` overrides. That matters in deep mode: a file that sets `AllowSuspendThenHibernate=yes` would bring the timed wake-ups back.

How the fallback knows: the kernel logs `PM: hibernation: hibernation exit` when a hibernation is over, and after a resume that is the running system. It logs the same line when a hibernate attempt fails without powering off, and when a hybrid sleep wakes from memory (`kernel/power/hibernate.c`, `hibernate()`). The action falls back in those cases too. logind chooses the operation before the action first runs, so if the drop-in is first written there, that one sleep is a plain suspend in s2idle, and suspend-then-hibernate starts from the next lid close.

How systemd 257 runs suspend-then-hibernate with `HibernateDelaySec=` set, on the other models and after a hibernate resume (`man 5 systemd-sleep.conf`, and `src/sleep/sleep.c`):
1. It suspends with a wake-up timer on the real-time clock.
2. Each time the timer fires, it reads the battery level, works out when to check next (never later than the hibernate time, from a discharge rate it saved earlier or else `SuspendEstimationSec=`), and suspends again in the same second.
3. It hibernates once the battery is at 5% or below, or `HibernateDelaySec` has passed, whichever comes first.
4. On AC power, with `HibernateOnACPower=no`, each check moves the hibernate time a full delay ahead, so it never arrives while plugged in. After you unplug, hibernate comes at the first check that finds the laptop on battery with the time passed. With the 3-hour delay, that can be anywhere from soon after unplugging to 3 hours later, depending on when the last check on AC happened.
5. Any wake that isn't systemd's own timer ends the cycle, such as opening the lid briefly. The next lid close starts the delay again.
6. If hibernating fails, it suspends again and doesn't retry. A failed hibernate at 5% therefore ends with a flat battery.

The 5% floor depends on the kernel's reported battery level. `setup.sh` (`upower_time_policy`) notes that these batteries can misreport their full capacity, which skews percentages. A level that reads too low would make every lid close hibernate at once, and one that reads too high would let the battery run flat.

Two neighbours also matter:
- **The trackpad and keyboard-backlight hooks:** these run on every sleep and wake, through `install_sleep_action`.
- **The sessions-unfrozen drop-in (#65):** it stops systemd freezing user programs before sleep, which once made every suspend fail.

## Why there is no timer

**What happened on 2026-12-31** (kernel 6.12.122, systemd 257.13, on a boot with no hibernate resume, local times):

1. At 16:44 the lid closed and the laptop entered deep sleep. It was on a trial `sleep.conf`: deep mode with a 7-day hibernate delay, and systemd's own estimate of when to check the battery.
2. At 23:26:38, after 6 h 42 min, that estimate's timer woke it.
3. 0.3 s after `PM: suspend exit`, the same `systemd-sleep` process suspended again. `PM: suspend entry (deep)` is the last line of that boot. The lid did not wake it, and it took a forced power-off.

The second suspend is how suspend-then-hibernate works: after every timer wake that does not hibernate, it suspends again at once (`custom_timer_suspend` and `execute_s2h`). So no interval makes it safe in deep sleep.

**How a lid close becomes one suspend.** logind still asks for `suspend-then-hibernate`. With `AllowSuspendThenHibernate=no`, systemd reports that operation as unsupported, and logind logs `Requested suspend-then-hibernate operation is not supported, using regular suspend instead.` and suspends (`src/login/logind-action.c`, `handle_action_sleep_execute`; `src/shared/sleep-config.c`, `sleep_supported_internal`, which reads `sleep.conf` on each call). This is from the systemd 257.13 source, read 2027-01-01.

**Not yet observed on this hardware** (2027-01-01):
- logind falling back to a regular suspend with this file;
- the drain in deep sleep.

**A wake with the lid still closed.** No timer wakes the laptop, but other things can: the USB controller, for one, is an enabled wake source on this model (`cat /proc/acpi/wakeup`). logind then puts it to sleep again:
- **From the source** (systemd 257.13, read 2027-01-01): logind asks again for a lid that is still closed once 30 seconds of awake time, the default `HoldoffTimeoutSec=`, have passed since it last asked (`src/login/logind-button.c`, `button_recheck`; `src/login/logind-dbus.c`).
- **From the journal, seen once** (read 2027-01-01): on 2026-04-27 the laptop woke with the lid closed, deep sleep began again 32.4 s after `PM: suspend exit`, and that sleep woke.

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

## The deep-sleep record

From the kernel journal from 2026-04-08, counted 2027-01-01. 36 deep sleeps woke and 5 never did. One more attempt is not counted: a device refused to suspend, so it never slept.

| When it went to sleep | Woke | Never woke |
|---|---|---|
| No resume from hibernate earlier in that boot | 21 | 1 |
| At least one resume from hibernate earlier in that boot | 15 | 4 |

- **The one failure with no hibernate resume** is the sleep of 2026-12-31 entered 0.3 s after a wake. It is the only deep sleep entered within 5 s of a wake. Deep sleeps entered 9.3 s and 32.4 s after a `suspend exit` woke, once each (the first of those two followed the attempt that never slept). s2idle was re-entered within 5 s of a wake 147 times, and once it was the last event of its boot.
- **The other 4 failures followed a hibernate resume in the same boot** (2026-05-14, 05-16, 05-18 and 05-24). Successful deep sleeps came in between, on boots that had not hibernated. In April and May alone, deep sleep after a resume failed 4 times in 18 (counted 2026-12-31).
- **Something changed on 2026-05-14.** Before it, deep sleep after a hibernate resume woke 14 of 14 times; from then to 05-24, 0 of 4. Docker was installed that day and has stayed installed, so this data cannot separate it from the cause.
- **The kernel upgrade alone does not explain it:** deep sleep after a hibernate resume still woke on 6.12.85 on 05-11 and 05-12.
- **The first of those failures differs in kind.** The next boot found the hardware clock reset to 2023-01-01, which points to a power loss or a controller reset, not a hang on wake.
- **9 of the sleeps that woke lasted more than 6 hours**, the longest 19.8 hours.

Both splits were found by looking at these same attempts, and the counts are small, so they are leads, not tested results.

To count again (sudo, or the `adm` or `systemd-journal` group):

```
journalctl _TRANSPORT=kernel --no-pager -o short-iso-precise -g "Linux version|PM: suspend entry|PM: suspend exit|ACPI: PM: Waking up from system sleep state"
```

A `Linux version` line starts a boot. A deep sleep woke when `Waking up from system sleep state S3` follows its `PM: suspend entry (deep)`; a `suspend exit` without that line means it never slept. A `Waking up from system sleep state S4` line marks a resume from hibernate. The journal drops its oldest entries as it grows, so a later count can find fewer sleeps.

## Decision: one deep sleep, no timers

**The choice:** on a MacBookAir7,2, a closed lid is one deep sleep until it is opened, with no timed wake-up and no hibernate while asleep. Once a boot has resumed from hibernate, s2idle and the 3-hour hibernate come back until the next restart. Deep sleep is switched on only with that fallback in place, and on no other model.

**Why:** a closed lid should cost little battery and wake at once. The two ways deep sleep has been seen to fail here are after a hibernate resume (4 of 19) and when entered straight after a wake (1 of 1), counted 2027-01-01. The fallback covers the first, and having no timer avoids the second on a lid close.

**Rejected:**
- **Timed battery checks, by systemd's estimate or at a fixed interval:** each timer wake is followed by a suspend in the same second.
- **Hibernate after 3 hours, as macOS does:** it needs such a timer, about 1 resume in 30 fails, and deep sleep after a hibernate resume fails.
- **s2idle:** the drain (#108).
- **Changing logind's lid action to `suspend`:** the fallback needs suspend-then-hibernate back without restarting anything, and `sleep.conf` is read on every sleep.
- **Deep sleep on every Intel MacBook:** all the evidence is from one MacBookAir7,2, and other models have reports of deep sleep not waking.
- **A hook in `/usr/lib/systemd/system-sleep`:** the manual calls these hacks and the folder belongs to packages; `install_sleep_action` is this repo's route.
- **Patching or relaxing the kernel's hibernate check, or kernel parameters (`memmap=`, `add_efi_memmap`, `nokaslr`):** the first would let a resume run over memory the firmware has moved, and the parameters can't change the map the check covers (see the low level).

`AllowSuspendThenHibernate=`, `MemorySleepMode=` and logind's own fallback to a regular suspend do the main job as built in. Nothing built in changes the sleep mode after a hibernate resume, so that part is a small sleep action.

**What would change it:**
- a low-battery guard shown on hardware not to suspend straight after a wake (#111)
- deep sleep failing to wake on a boot that had not resumed from hibernate and not straight after a wake
- deep sleep waking after hibernate resumes on a newer kernel, which would make the fallback unnecessary
- the measured drain of deep sleep being too high for the battery
- deep sleep seen to wake on another model, which adds it to the list
- the awake-hibernate investigation (#95) finding a trigger that can be avoided, or `HibernateMode=shutdown` (#95) proving to avoid the shifted map

## Still unexplained

Not yet known about deep sleep:
- **Why it fails after a hibernate resume,** if the lead holds at all.
- **Why it failed straight after a wake.** It is one event, and testing it again risks another forced power-off.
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

Not yet run on a laptop with this design installed:

- **The settings:** `systemd-analyze cat-config systemd/sleep.conf` shows deep, and the fallback drop-in too while it is on.
- **That a lid close ran a plain suspend (sudo):** `sudo journalctl -b -u systemd-logind -g 'using regular suspend instead'`
- **The kernel command line:** `cat /proc/cmdline`. On a MacBookAir7,2, after setup and a restart, it has no `mem_sleep_default=`.
- **Whether the fallback is on:** `cat /run/systemd/sleep.conf.d/90-after-hibernate.conf`. No such file means deep sleep.
- **The fallback's service:** `systemctl status s2idle-after-hibernate.service`
- **Whether this boot's log shows a hibernate resume (sudo):** `sudo journalctl -k -b 0 | grep 'PM: hibernation: hibernation exit'`
- **The drain in deep sleep:** `cat /sys/class/power_supply/BAT0/charge_now` before and after a long close on battery.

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
- `man 5 systemd-sleep.conf`, and in systemd 257.13 `src/sleep/sleep.c` (suspend-then-hibernate), `src/shared/sleep-config.c` (`Allow…=`), `src/login/logind-action.c` (the fallback to a regular suspend) and `src/login/logind-button.c` (the closed-lid recheck)
- Apple `pmset(1)` (`hibernatemode`, `standbydelayhigh`/`standbydelaylow`) and Apple Support HT202124 (standby after 3 hours, notebooks on battery)
- Reports of the same one-page shift on other Macs: omacom/omarchy#12466 (MacBookAir5,2) and omacom/omarchy-pkgs#968 (MacBookPro10,1)
