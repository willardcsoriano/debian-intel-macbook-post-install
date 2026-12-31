"""setup.sh's "already done" checks must test the goal, not just that a file
exists or a word appears in it. Each function is pulled out of setup.sh and
run in bash against real files in a temporary directory, with sudo stubbed to
run the command as the test user, so nothing outside that directory changes.

    python3 -m unittest discover -s tests
"""
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import setup_extract  # noqa: E402

# Stand-ins for the helpers the functions call
PRELUDE = r'''
sudo() { "$@"; }
print_ok()   { echo "OK: $1"; }
print_skip() { echo "SKIP: $1"; }
print_fail() { echo "FAIL: $1"; }
print_info() { echo "INFO: $1"; }
print_warning() { echo "WARN: $1"; }
FAILED=()
LOG_FILE=/dev/null
'''


def function(name):
    """The body of `name() {` ... `}` from setup.sh, exactly once."""
    lines = setup_extract.setup_text().split("\n")
    starts = [i for i, line in enumerate(lines) if line == f"{name}() {{"]
    if len(starts) != 1:
        raise LookupError(f"{len(starts)} definitions of {name} in setup.sh")
    end = lines.index("}", starts[0])
    return "\n".join(lines[starts[0]:end + 1]) + "\n"


def run(script, *args):
    """Run setup.sh functions plus script; returns (rc, stdout)."""
    code = PRELUDE + "".join(function(f) for f in ("ensure_file", "vscode_source_ok", "deep_sleep_model", "grub_has_s2idle",
                                                  "grub_drop_s2idle", "grub_cfg_has_s2idle", "grub_sets_s2idle",
                                                  "drop_forced_s2idle", "fixed_battery_checks",
                                                  "fall_back_if_already_resumed", "warn_if_sleep_conf_overridden", "upower_time_policy",
                                                  "sleep_keeps_sessions_unfrozen", "managed_launcher",
                                                  "install_sleep_action"))
    r = subprocess.run(["bash", "-c", code + script, "_", *args],
                       capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout


class EnsureFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "etc", "thing.conf")

    def ensure(self, content="a\nb"):
        return run('ensure_file "$1" "$2" label; rc=$?; echo "rc=$rc failed=${#FAILED[@]}"',
                   self.path, content)

    def read(self):
        with open(self.path) as f:
            return f.read()

    def test_missing_file_is_written(self):
        rc, out = self.ensure()
        self.assertIn("OK: label", out)
        self.assertIn("rc=0 failed=0", out)
        self.assertEqual(self.read(), "a\nb\n")

    def test_matching_file_is_left_alone(self):
        self.ensure()
        before = os.stat(self.path).st_mtime_ns
        _, out = self.ensure()
        self.assertIn("SKIP: label", out)
        self.assertIn("rc=1", out)
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)

    def test_edited_file_is_rewritten_not_reported_done(self):
        self.ensure()
        with open(self.path, "w") as f:
            f.write("a\nsomething else\n")
        _, out = self.ensure()
        self.assertIn("OK: label", out)
        self.assertEqual(self.read(), "a\nb\n")

    def test_empty_file_is_rewritten(self):
        # what a download or write cut short leaves behind
        os.makedirs(os.path.dirname(self.path))
        open(self.path, "w").close()
        _, out = self.ensure()
        self.assertIn("OK: label", out)
        self.assertEqual(self.read(), "a\nb\n")

    def test_failed_write_is_a_failure(self):
        os.makedirs(os.path.dirname(self.path))
        os.chmod(os.path.dirname(self.path), 0o500)
        self.addCleanup(os.chmod, os.path.dirname(self.path), 0o700)
        if os.access(os.path.dirname(self.path), os.W_OK):
            self.skipTest("running as root: a read-only directory is still writable")
        _, out = self.ensure()
        self.assertIn("FAIL: label", out)
        self.assertNotIn("OK: label", out)
        self.assertIn("rc=2 failed=1", out)


class VscodeSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        home = os.path.join(cls.dir, "gnupg")
        os.mkdir(home, 0o700)
        env = dict(os.environ, GNUPGHOME=home)
        subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key",
                        "test <test@example.invalid>", "ed25519", "sign", "never"],
                       env=env, check=True, capture_output=True, timeout=60)
        cls.key = os.path.join(cls.dir, "valid.gpg")
        with open(cls.key, "wb") as f:
            f.write(subprocess.run(["gpg", "--export"], env=env, check=True,
                                   capture_output=True, timeout=60).stdout)
        cls.empty = os.path.join(cls.dir, "empty.gpg")
        open(cls.empty, "w").close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def check(self, text):
        path = os.path.join(self.dir, "vscode.list")
        if text is None:
            if os.path.exists(path):
                os.remove(path)
        else:
            with open(path, "w") as f:
                f.write(text)
        return run('if vscode_source_ok "$1"; then echo true; else echo false; fi', path)[1].strip()

    def line(self, keyring, repo="https://packages.microsoft.com/repos/code"):
        return f"deb [arch=amd64,arm64,armhf signed-by={keyring}] {repo} stable main\n"

    def test_valid_key_passes(self):
        self.assertEqual(self.check(self.line(self.key)), "true")

    def test_another_keyring_path_passes_if_valid(self):
        # VS Code's own package writes its own keyring path: that is fine
        other = os.path.join(self.dir, "microsoft.gpg")
        shutil.copy(self.key, other)
        self.assertEqual(self.check(self.line(other)), "true")

    def test_empty_or_missing_key_fails(self):
        self.assertEqual(self.check(self.line(self.empty)), "false")
        self.assertEqual(self.check(self.line(os.path.join(self.dir, "nope.gpg"))), "false")

    def test_no_source_or_wrong_repo_or_no_key_fails(self):
        self.assertEqual(self.check(None), "false")
        self.assertEqual(self.check(self.line(self.key, "https://example.com/other")), "false")
        self.assertEqual(self.check("deb https://packages.microsoft.com/repos/code stable main\n"), "false")


def step(first_line, last_line):
    """The lines of setup.sh from first_line to the next last_line, both
    included; first_line must occur exactly once."""
    lines = setup_extract.setup_text().split("\n")
    starts = [i for i, line in enumerate(lines) if line == first_line]
    if len(starts) != 1:
        raise LookupError(f"{len(starts)} lines of setup.sh are {first_line!r}")
    return "\n".join(lines[starts[0]:lines.index(last_line, starts[0]) + 1]) + "\n"


P = "mem_sleep_default=s2idle"


def default_line(value):
    return f'GRUB_CMDLINE_LINUX_DEFAULT="{value}"\n'


class GrubDropS2idle(unittest.TestCase):
    """Issue #109: take the forced s2idle parameter off the kernel command
    line again, and touch nothing else."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "grub")

    def apply(self, text):
        """(first rc, second rc, file afterwards) for a file holding text."""
        with open(self.path, "w") as f:
            f.write(text)
        _, out = run('grub_drop_s2idle "$1"; echo "$?"; cp "$1" "$1.first"; grub_drop_s2idle "$1"; echo "$?"',
                     self.path)
        first, second = out.split()
        with open(self.path) as f, open(self.path + ".first") as g:
            after = f.read()
            self.assertEqual(after, g.read(), "the second run changed the file")
        return int(first), int(second), after

    def removed(self, value, expected):
        self.assertEqual(self.apply(default_line(value)), (0, 1, default_line(expected)))

    def untouched(self, text):
        self.assertEqual(self.apply(text), (1, 1, text))

    def test_alone(self):
        self.removed(P, "")

    def test_first(self):
        self.removed(f"{P} quiet splash", "quiet splash")

    def test_last(self):
        self.removed(f"quiet {P}", "quiet")

    def test_in_the_middle(self):
        self.removed(f"quiet {P} splash", "quiet splash")

    def test_no_doubled_or_stray_space_is_left(self):
        for value, expected in ((f" {P}", ""), (f"{P} ", ""), (f"  {P}  quiet", "quiet"),
                                (f"quiet  {P}  ", "quiet"), (f"quiet\t{P}\tsplash", "quiet\tsplash")):
            with self.subTest(value=value):
                self.removed(value, expected)

    def test_twice_over(self):
        for value, expected in ((f"{P} {P}", ""), (f"quiet {P} {P} splash", "quiet splash"),
                                (f"{P} quiet {P}", "quiet")):
            with self.subTest(value=value):
                self.removed(value, expected)

    def test_absent(self):
        for value in ("", "quiet splash", "mem_sleep_default=deep"):
            with self.subTest(value=value):
                self.untouched(default_line(value))

    def test_longer_words_are_other_parameters(self):
        for word in (f"{P}x", f"x{P}", f"foo.{P}", f"{P},deep"):
            with self.subTest(word=word):
                self.untouched(default_line(f"quiet {word}"))

    def test_a_longer_word_stays_when_the_parameter_goes(self):
        self.removed(f"{P}x {P} quiet", f"{P}x quiet")

    def test_comments_and_other_variables_are_left_alone(self):
        others = (f'#GRUB_CMDLINE_LINUX_DEFAULT="quiet {P}"\n'
                  f'# {P} was added here\n'
                  f'GRUB_CMDLINE_LINUX="{P}"\n'
                  f'GRUB_CMDLINE_LINUX_DEFAULT_OLD="quiet {P}"\n')
        self.untouched(others + default_line("quiet"))
        self.assertEqual(self.apply(others + default_line(f"quiet {P}") + "GRUB_TIMEOUT=5\n"),
                         (0, 1, others + default_line("quiet") + "GRUB_TIMEOUT=5\n"))

    def test_text_after_the_closing_quote_is_left_alone(self):
        comment = f' # was "quiet {P}"'
        self.untouched('GRUB_CMDLINE_LINUX_DEFAULT="quiet"' + comment + "\n")
        self.assertEqual(self.apply(f'GRUB_CMDLINE_LINUX_DEFAULT="quiet {P}"' + comment + "\n"),
                         (0, 1, 'GRUB_CMDLINE_LINUX_DEFAULT="quiet"' + comment + "\n"))

    def test_undoes_exactly_what_older_versions_did(self):
        """The sed earlier releases ran, on Debian's default line."""
        add = r"""sed -i 's/^\(GRUB_CMDLINE_LINUX_DEFAULT="[^"]*\)"/\1 mem_sleep_default=s2idle"/' "$1" """
        for value in ("quiet", "quiet splash", ""):
            with self.subTest(value=value):
                with open(self.path, "w") as f:
                    f.write(default_line(value))
                _, out = run(add + '; grub_drop_s2idle "$1"; echo "$?"', self.path)
                self.assertEqual(out.strip(), "0")
                with open(self.path) as f:
                    self.assertEqual(f.read(), default_line(value))

    def test_no_file_is_nothing_to_remove(self):
        _, out = run('grub_drop_s2idle "$1"; echo "$?"', self.path)
        self.assertEqual(out.strip(), "1")
        self.assertFalse(os.path.exists(self.path))

    def test_a_failed_edit_is_a_failure(self):
        with open(self.path, "w") as f:
            f.write(default_line(f"quiet {P}"))
        for broken in ("sed() { return 1; }", "sed() { return 0; }"):  # fails, or changes nothing
            with self.subTest(broken=broken):
                _, out = run(broken + '; grub_drop_s2idle "$1"; echo "$?"', self.path)
                self.assertEqual(out.strip(), "2")

    def test_an_unreadable_file_is_a_failure(self):
        with open(self.path, "w") as f:
            f.write(default_line(f"quiet {P}"))
        os.chmod(self.path, 0o000)
        if os.access(self.path, os.R_OK):
            self.skipTest("running as root: the file is still readable")
        _, out = run('grub_drop_s2idle "$1" 2>/dev/null; echo "$?"', self.path)
        self.assertEqual(out.strip(), "2")


# Stands in for grub-mkconfig: it sources the defaults file, as the real one
# does, and writes the kernel line into grub.cfg. $T is the test directory.
FAKE_UPDATE_GRUB = r"""
update-grub() {
    echo ran >> "$T/updates"
    [ -z "${UPDATE_FAILS:-}" ] || return 1
    ( unset GRUB_CMDLINE_LINUX GRUB_CMDLINE_LINUX_DEFAULT
      . "$T/grub"
      printf 'menuentry x {\n\tlinux\t/vmlinuz root=UUID=x ro %s %s\n}\n' \
          "${GRUB_CMDLINE_LINUX:-}" "${GRUB_CMDLINE_LINUX_DEFAULT:-}" ) > "$T/grub.cfg"
    [ -z "${CUSTOM_ENTRY:-}" ] || printf '\tlinux\t/vmlinuz ro %s\n' "$CUSTOM_ENTRY" >> "$T/grub.cfg"
}
"""


def cfg_line(value):
    return f"menuentry x {{\n\tlinux\t/vmlinuz root=UUID=x ro  {value}\n}}\n"


class GrubS2idle(unittest.TestCase):
    """The check behind the step that forces s2idle where deep sleep is not
    switched on."""

    def check(self, text):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        path = os.path.join(d, "grub")
        if text is not None:
            with open(path, "w") as f:
                f.write(text)
        return run('if grub_has_s2idle "$1"; then echo true; else echo false; fi', path)[1].strip()

    def test_active_default_line(self):
        self.assertEqual(self.check(default_line(f"quiet {P}")), "true")
        self.assertEqual(self.check(default_line(f"{P} quiet")), "true")

    def test_comment_other_variable_or_lookalike_does_not_count(self):
        self.assertEqual(self.check("#" + default_line(f"quiet {P}") + default_line("quiet")), "false")
        self.assertEqual(self.check(f'GRUB_CMDLINE_LINUX="{P}"\n' + default_line("quiet")), "false")
        self.assertEqual(self.check(default_line(f"{P}x")), "false")

    def test_missing_file(self):
        self.assertEqual(self.check(None), "false")


class DropForcedS2idle(unittest.TestCase):
    """The whole removal: the defaults file, update-grub, the generated
    grub.cfg, and what is said."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, text):
        with open(self.path(name), "w") as f:
            f.write(text)

    def read(self, name):
        with open(self.path(name)) as f:
            return f.read()

    def apply(self, env=""):
        """(stdout, number of update-grub runs)."""
        if os.path.exists(self.path("updates")):
            os.remove(self.path("updates"))
        _, out = run(f'set -uo pipefail; T="$1"; REBOOT_REQUIRED=false; {env}' + FAKE_UPDATE_GRUB +
                     'drop_forced_s2idle "$T/grub" "$T/grub.cfg"\n'
                     'echo "reboot=$REBOOT_REQUIRED failed=${#FAILED[@]}"', self.dir)
        return out, self.read("updates").count("ran") if os.path.exists(self.path("updates")) else 0

    def previous_release(self):
        self.write("grub", default_line(f"quiet {P}"))
        self.write("grub.cfg", cfg_line(f"quiet {P}"))

    def test_removal_updates_grub_and_asks_for_a_reboot(self):
        self.previous_release()
        out, updates = self.apply()
        self.assertEqual(updates, 1)
        self.assertIn("OK: Removed the forced s2idle", out)
        self.assertIn("reboot=true failed=0", out)
        self.assertEqual(self.read("grub"), default_line("quiet"))
        self.assertNotIn(P, self.read("grub.cfg"))

    def test_the_second_run_is_a_skip(self):
        self.previous_release()
        self.apply()
        out, updates = self.apply()
        self.assertEqual(updates, 0)
        self.assertIn("SKIP: No forced s2idle", out)
        self.assertIn("reboot=false failed=0", out)

    def test_a_failed_update_grub_is_finished_by_the_next_run(self):
        self.previous_release()
        out, _ = self.apply("UPDATE_FAILS=1; ")
        self.assertIn("FAIL: update-grub", out)
        self.assertNotIn("OK:", out)
        self.assertIn("reboot=true failed=1", out)
        self.assertEqual(self.read("grub"), default_line("quiet"))
        self.assertIn(P, self.read("grub.cfg"))
        out, updates = self.apply()
        self.assertEqual(updates, 1)
        self.assertNotIn("SKIP:", out)
        self.assertIn("OK: Removed the forced s2idle", out)
        self.assertIn("reboot=true failed=0", out)
        self.assertNotIn(P, self.read("grub.cfg"))

    def test_a_form_it_does_not_edit_is_named_and_left(self):
        forms = {
            "single-quoted": f"GRUB_CMDLINE_LINUX_DEFAULT='quiet {P}'\n",
            "unquoted": f"GRUB_CMDLINE_LINUX_DEFAULT={P}\n",
            "exported": f'export GRUB_CMDLINE_LINUX_DEFAULT="quiet {P}"\n',
            "indented": f'  GRUB_CMDLINE_LINUX_DEFAULT="quiet {P}"\n',
            "continued": f'GRUB_CMDLINE_LINUX_DEFAULT="quiet \\\n{P}"\n',
            "other variable": f'GRUB_CMDLINE_LINUX="{P}"\n' + default_line("quiet"),
            "recovery entries": f'GRUB_CMDLINE_LINUX_RECOVERY="single {P}"\n' + default_line("quiet"),
            "through a variable": f'MODE="{P}"\nGRUB_CMDLINE_LINUX_DEFAULT="quiet $MODE"\n',
        }
        for name, text in forms.items():
            with self.subTest(form=name):
                self.write("grub", text)
                self.write("grub.cfg", cfg_line(f"quiet {P}"))
                out, updates = self.apply()
                self.assertIn("WARN: ", out)
                self.assertIn("remove it there, then run: sudo update-grub", out)
                self.assertNotIn("SKIP:", out)
                self.assertNotIn("OK:", out)
                self.assertIn("reboot=false failed=0", out)
                self.assertEqual(updates, 0)
                self.assertEqual(self.read("grub"), text)

    def test_a_variable_grub_does_not_use_does_not_stop_the_retry(self):
        unused = f'GRUB_CMDLINE_LINUX_DEFAULT_OLD="{P}"\n'
        self.write("grub", default_line(f"quiet {P}") + unused)
        self.write("grub.cfg", cfg_line(f"quiet {P}"))
        self.apply("UPDATE_FAILS=1; ")
        self.assertIn(P, self.read("grub.cfg"))
        out, updates = self.apply()
        self.assertEqual(updates, 1)
        self.assertIn("OK: Removed the forced s2idle", out)
        self.assertNotIn("WARN:", out)
        self.assertNotIn(P, self.read("grub.cfg"))
        self.assertEqual(self.read("grub"), default_line("quiet") + unused)

    def test_a_kernel_line_from_somewhere_else_is_named_without_a_reboot(self):
        self.write("grub", default_line("quiet"))
        self.write("grub.cfg", cfg_line(P))
        out, updates = self.apply(f"CUSTOM_ENTRY={P}; ")
        self.assertEqual(updates, 1)
        self.assertIn("WARN: mem_sleep_default=s2idle is still on a kernel line", out)
        self.assertIn("reboot=false failed=0", out)

    def test_only_kernel_lines_of_grub_cfg_count(self):
        self.write("grub", default_line("quiet"))
        self.write("grub.cfg", f"# {P}\n\techo 'linux {P}'\n\tlinux\t/vmlinuz ro {P}x\n")
        out, updates = self.apply()
        self.assertEqual(updates, 0)
        self.assertIn("SKIP:", out)

    def test_no_grub_at_all_is_a_skip(self):
        out, updates = self.apply()
        self.assertEqual(updates, 0)
        self.assertIn("SKIP:", out)
        self.assertIn("reboot=false failed=0", out)

    def test_a_failed_removal_is_a_failure_and_no_update(self):
        self.previous_release()
        out, updates = self.apply("sed() { return 1; }; ")
        self.assertEqual(updates, 0)
        self.assertIn("reboot=false failed=1", out)


class UpowerTimePolicy(unittest.TestCase):
    """Debian's UPower.conf as shipped, and the shapes it can drift into."""

    DEBIAN = ("[UPower]\nEnableWattsUpPro=false\nNoPollBatteries=false\nIgnoreLid=false\n"
              "UsePercentageForPolicy=true\nPercentageLow=20.0\nPercentageCritical=5.0\n"
              "PercentageAction=2.0\nTimeLow=1200\nTimeCritical=300\nTimeAction=120\n"
              "AllowRiskyCriticalPowerAction=false\nCriticalPowerAction=HybridSleep\n")

    def apply(self, text):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        path = os.path.join(d, "UPower.conf")
        if text is not None:
            with open(path, "w") as f:
                f.write(text)
        rc = run('upower_time_policy "$1"; echo "rc=$?"', path)[1].strip()
        after = open(path).read() if os.path.exists(path) else None
        return rc, after

    def test_debian_default_is_switched_and_nothing_else_changes(self):
        rc, after = self.apply(self.DEBIAN)
        self.assertEqual(rc, "rc=0")
        self.assertEqual(after, self.DEBIAN.replace("UsePercentageForPolicy=true", "UsePercentageForPolicy=false"))

    def test_already_set_is_left_alone(self):
        text = self.DEBIAN.replace("UsePercentageForPolicy=true", "UsePercentageForPolicy=false")
        self.assertEqual(self.apply(text), ("rc=1", text))

    def test_missing_line_is_added_to_the_section(self):
        rc, after = self.apply("[UPower]\nCriticalPowerAction=HybridSleep\n")
        self.assertEqual(rc, "rc=0")
        self.assertEqual(after, "[UPower]\nUsePercentageForPolicy=false\nCriticalPowerAction=HybridSleep\n")

    def test_a_comment_does_not_count_as_set(self):
        rc, after = self.apply("[UPower]\n# UsePercentageForPolicy=false\nUsePercentageForPolicy=true\n")
        self.assertEqual(rc, "rc=0")
        self.assertIn("\nUsePercentageForPolicy=false\n", after)
        self.assertNotIn("UsePercentageForPolicy=true", after)

    def test_no_section_or_no_file_fails(self):
        self.assertEqual(self.apply("CriticalPowerAction=HybridSleep\n")[0], "rc=2")
        self.assertEqual(self.apply(None), ("rc=2", None))


class DeepSleepModel(unittest.TestCase):
    def check(self, text):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        path = os.path.join(d, "product_name")
        if text is not None:
            with open(path, "w") as f:
                f.write(text)
        return run('set -uo pipefail; if deep_sleep_model "$1"; then echo deep; else echo s2idle; fi',
                   path)[1].strip()

    def test_the_listed_model_with_the_padding_sysfs_or_firmware_adds(self):
        for text in ("MacBookAir7,2\n", "MacBookAir7,2", "MacBookAir7,2   \n", "MacBookAir7,2\t\n\n"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "deep")

    def test_anything_else_keeps_s2idle(self):
        for text in (None, "", "\n", "MacBookPro16,1\n", "MacBookAir7,21\n", "MacBookAir7,1\n",
                     "xMacBookAir7,2\n", " MacBookAir7,2\n", "MacBookAir7,2 rev\n", "MacBookAir7,\n",
                     "MacBookAir?,2\n", "*\n", "MacBookAir7,2\nMacBookPro16,1\n"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "s2idle")


DEEP = ("[Sleep]\nAllowSuspendThenHibernate=yes\nMemorySleepMode=deep\nHibernateDelaySec=7d\n"
        "HibernateOnACPower=no\nSuspendEstimationSec=1h\n")
S2IDLE = ("[Sleep]\nAllowSuspendThenHibernate=yes\nHibernateDelaySec=3h\n"
          "HibernateOnACPower=no\nMemorySleepMode=s2idle\n")
FALLBACK = ("[Sleep]\nMemorySleepMode=s2idle\nHibernateDelaySec=3h\nHibernateOnACPower=no\n"
            "SuspendEstimationSec=30min\n")
CHECKS_DROPIN = "etc/systemd/system/systemd-suspend-then-hibernate.service.d/20-fixed-battery-checks.conf"
RUN_DROPIN = "run/systemd/sleep.conf.d/90-after-hibernate.conf"
BOOT_LOG = "Linux version 6.12\nPM: suspend entry (deep)\nPM: suspend exit\n"
RESUMED = BOOT_LOG + "PM: hibernation: hibernation exit\n"

# systemctl for the section: "enabled" is a file, and "show" answers from the
# drop-ins in the test tree, as systemd would after a daemon-reload.
SECTION_SYSTEMCTL = r"""
SLEEP_ACTION_DIR="$T/sbin" SLEEP_UNIT_DIR="$T/units" LEGACY_SLEEP_HOOK_DIR="$T/system-sleep"
systemctl() {
    echo "systemctl $*" >> "$T/calls"
    case "$1" in
        is-enabled) [ -f "$T/enabled" ] ;;
        enable) [ -z "${ENABLE_FAILS:-}" ] && touch "$T/enabled" ;;
        show)
            [ -z "${NOT_APPLIED:-}" ] || { echo "InaccessiblePaths="; return 0; }
            grep -h '^InaccessiblePaths=' "$T"/etc/systemd/system/systemd-suspend-then-hibernate.service.d/*.conf \
                2>/dev/null || echo "InaccessiblePaths=" ;;
    esac
}
"""


@unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd-analyze")
class SleepModeSection(unittest.TestCase):
    """setup.sh's own lines, from the fallback's script to the check of what
    systemd will use, run on a temp tree with the real functions, the real
    systemd-analyze cat-config, and stubs for the rest."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        os.makedirs(self.path("bin"))
        os.makedirs(self.path("etc/systemd"))
        self.model("MacBookAir7,2\n")
        self.stub("dmesg", "exit 0")
        self.journal(BOOT_LOG)
        self.write("grub", default_line("quiet"))
        self.write("grub.cfg", cfg_line("quiet"))

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, text):
        os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
        with open(self.path(name), "w") as f:
            f.write(text)

    def read(self, name):
        with open(self.path(name)) as f:
            return f.read()

    def exists(self, name):
        return os.path.exists(self.path(name))

    def stub(self, name, body):
        self.write(f"bin/{name}", "#!/bin/sh\n" + body + "\n")
        os.chmod(self.path(f"bin/{name}"), 0o755)

    def journal(self, text, rc=0):
        self.write("journal.log", text)
        self.stub("journalctl", f'echo "$@" >> "{self.dir}/journalctl-calls"; '
                                f'cat "{self.dir}/journal.log"; exit {rc}')

    def model(self, text):
        self.write("product_name", text)

    def previous_release(self):
        self.write("grub", default_line(f"quiet {P}"))
        self.write("grub.cfg", cfg_line(f"quiet {P}"))
        self.write("etc/systemd/sleep.conf", S2IDLE)

    def tree(self):
        """Every file setup could have touched, with its content."""
        found = {}
        for root, _, names in os.walk(self.dir):
            for name in names:
                relative = os.path.relpath(os.path.join(root, name), self.dir)
                if not relative.startswith(("bin/", "calls", "updates", "journalctl-calls", "journal.log")):
                    found[relative] = self.read(relative)
        return found

    def apply(self, env=""):
        for name in ("calls", "updates"):
            if self.exists(name):
                os.remove(self.path(name))
        block = step("AFTER_HIBERNATE_HOOK=$(cat << 'EOF'",
                     '[ "$sleep_conf_rc" -eq 2 ] || warn_if_sleep_conf_overridden "$SLEEP_CONF"')
        for old, new in (("/sys/class/dmi/id/product_name", "$T/product_name"),
                         ("/etc/default/grub", "$T/grub"),
                         ("/boot/grub/grub.cfg", "$T/grub.cfg"),
                         (" /etc/systemd/system /var/lib/systemd/sleep ",
                          ' "$T/etc/systemd/system" "$T/var/lib/systemd/sleep" '),
                         ("ensure_file /etc/systemd/sleep.conf ", 'ensure_file "$T/etc/systemd/sleep.conf" '),
                         ("\nDIR=/run/systemd/sleep.conf.d\n", f"\nDIR={self.dir}/run/systemd/sleep.conf.d\n")):
            self.assertIn(old, block)
            block = block.replace(old, new)
        prelude = ('set -uo pipefail; T="$1"; REBOOT_REQUIRED=false; PATH="$T/bin:$PATH"; '
                   'systemd-analyze() { command systemd-analyze --root="$T" "$@"; }\n')
        _, out = run(prelude + env + SECTION_SYSTEMCTL + FAKE_UPDATE_GRUB + block +
                     'echo "reboot=$REBOOT_REQUIRED failed=${#FAILED[@]}"', self.dir)
        return out

    def assert_deep(self, out):
        self.assertEqual(self.read("etc/systemd/sleep.conf"), DEEP)
        self.assertEqual(self.read(CHECKS_DROPIN),
                         f"[Service]\nInaccessiblePaths=-{self.dir}/var/lib/systemd/sleep\n")
        self.assertTrue(os.path.isdir(self.path("var/lib/systemd/sleep")))
        self.assertTrue(self.exists("sbin/s2idle-after-hibernate"))
        self.assertTrue(self.exists("units/s2idle-after-hibernate.service"))
        self.assertIn("failed=0", out)
        self.assertNotIn("WARN:", out)

    def assert_no_safeguards(self):
        for name in ("sbin", "units", "etc/systemd/system", "var", "run"):
            self.assertFalse(self.exists(name), name)

    def test_listed_model_upgraded_from_the_last_release(self):
        self.previous_release()
        out = self.apply()
        self.assert_deep(out)
        self.assertEqual(self.read("grub"), default_line("quiet"))
        self.assertNotIn(P, self.read("grub.cfg"))
        self.assertFalse(self.exists(RUN_DROPIN))
        self.assertIn("reboot=true", out)
        self.assertIn("OK: systemd: deep sleep; battery checked hourly", out)
        self.assertEqual(self.read("journalctl-calls"), "-k -b 0 -q -o cat\n")

    def test_listed_model_rerun_changes_nothing(self):
        self.previous_release()
        self.apply()
        before = self.tree()
        out = self.apply()
        self.assertEqual(self.tree(), before)
        self.assertFalse(self.exists("updates"))
        self.assertNotIn("daemon-reload", self.read("calls"))
        self.assertNotIn("OK:", out)
        self.assertIn("reboot=false failed=0", out)
        self.assertNotIn("WARN:", out)

    def test_a_boot_that_already_resumed_gets_the_fallback_at_once(self):
        self.journal(RESUMED)  # dmesg, stubbed empty of it, no longer has the line
        out = self.apply()
        self.assert_deep(out)
        self.assertEqual(self.read(RUN_DROPIN), FALLBACK)
        self.assertIn("INFO: This boot has resumed from hibernate", out)

    def test_a_journal_that_cannot_tell_means_the_fallback(self):
        for name, log, rc in (("unreadable", BOOT_LOG, 1), ("empty", "", 0),
                              ("start of the boot gone", "PM: suspend exit\n", 0)):
            with self.subTest(journal=name):
                shutil.rmtree(self.path("run"), ignore_errors=True)
                self.journal(log, rc)
                out = self.apply()
                self.assertEqual(self.read(RUN_DROPIN), FALLBACK)
                self.assertIn("WARN: Cannot read this whole boot's kernel log", out)

    def assert_kept_s2idle(self, out, grub_before):
        self.assertEqual(self.read("etc/systemd/sleep.conf"), S2IDLE)
        self.assertEqual((self.read("grub"), self.read("grub.cfg")), grub_before)
        self.assertFalse(self.exists("updates"))
        self.assertIn("deep sleep NOT switched on", out)
        self.assertIn("failed=1", out)

    def test_no_fallback_action_no_deep_sleep(self):
        for before in (None, S2IDLE, DEEP):
            with self.subTest(before=before):
                self.previous_release()
                os.remove(self.path("etc/systemd/sleep.conf"))
                if before:
                    self.write("etc/systemd/sleep.conf", before)
                grub = self.read("grub"), self.read("grub.cfg")
                self.assert_kept_s2idle(self.apply("ENABLE_FAILS=1; "), grub)

    def test_an_unwritable_fallback_script_also_keeps_deep_sleep_off(self):
        self.previous_release()
        os.makedirs(self.path("sbin"))
        os.chmod(self.path("sbin"), 0o555)
        self.addCleanup(os.chmod, self.path("sbin"), 0o755)
        if os.geteuid() == 0:
            self.skipTest("root can write a read-only directory")
        grub = self.read("grub"), self.read("grub.cfg")
        self.assert_kept_s2idle(self.apply(), grub)

    def test_no_fixed_checks_no_deep_sleep(self):
        dropin_dir = os.path.dirname(CHECKS_DROPIN)
        for name, env, block in (("drop-in cannot be written", "", dropin_dir),
                                 ("state directory cannot be made", "", "var/lib/systemd"),
                                 ("systemd does not apply it", "NOT_APPLIED=1; ", None)):
            with self.subTest(name):
                self.setUp()
                self.previous_release()
                if block:
                    self.write(block, "a file where a directory goes\n")
                grub = self.read("grub"), self.read("grub.cfg")
                out = self.apply(env)
                self.assert_kept_s2idle(out, grub)
                self.assertIn("FAIL: Battery checks while asleep", out)

    def test_a_fallback_needed_now_and_not_writable_keeps_deep_sleep_off(self):
        self.previous_release()
        self.journal(RESUMED)
        self.write("run", "a file where a directory goes\n")
        grub = self.read("grub"), self.read("grub.cfg")
        self.assert_kept_s2idle(self.apply(), grub)

    def test_an_overriding_file_is_named_and_left(self):
        self.write("etc/systemd/sleep.conf.d/50-mine.conf", "[Sleep]\nMemorySleepMode=s2idle\n")
        out = self.apply()
        warning = [l for l in out.splitlines() if l.startswith("WARN:")]
        self.assertEqual(len(warning), 1, out)
        self.assertIn("etc/systemd/sleep.conf.d/50-mine.conf sets MemorySleepMode=s2idle", warning[0])
        self.assertIn("failed=0", out)
        self.assertEqual(self.read("etc/systemd/sleep.conf.d/50-mine.conf"), "[Sleep]\nMemorySleepMode=s2idle\n")

    def test_unlisted_model_as_the_last_release_left_it_is_untouched(self):
        self.model("MacBookPro16,1\n")
        self.previous_release()
        before = self.tree()
        out = self.apply()
        self.assertEqual(self.tree(), before)
        self.assertFalse(self.exists("updates"))
        self.assertIn("reboot=false failed=0", out)
        self.assertNotIn("OK:", out)
        self.assertNotIn("WARN:", out)
        self.assertIn("SKIP: s2idle kernel parameter already set", out)
        self.assertEqual(out.count("Deep sleep is not switched on for this model"), 1)

    def test_unlisted_model_on_a_fresh_install(self):
        for name, text in (("another model", "MacBookPro16,1\n"), ("a longer name", "MacBookAir7,21\n"),
                           ("empty", ""), ("unreadable", None)):
            with self.subTest(name):
                self.setUp()
                if text is None:
                    os.remove(self.path("product_name"))
                else:
                    self.model(text)
                out = self.apply()
                self.assertEqual(self.read("etc/systemd/sleep.conf"), S2IDLE)
                self.assertEqual(self.read("grub"), default_line(f"quiet {P}"))
                self.assertIn(P, self.read("grub.cfg"))
                self.assert_no_safeguards()
                self.assertFalse(self.exists("journalctl-calls"))
                self.assertIn("reboot=true failed=0", out)

    def test_listed_model_with_padding_in_the_name(self):
        for text in ("MacBookAir7,2", "MacBookAir7,2  \n"):
            with self.subTest(text=text):
                self.setUp()
                self.model(text)
                self.previous_release()
                self.assert_deep(self.apply())
                self.assertEqual(self.read("grub"), default_line("quiet"))


class FixedBatteryChecks(unittest.TestCase):
    """The drop-in that keeps suspend-then-hibernate away from systemd's saved
    drain rate, so it checks the battery every SuspendEstimationSec=."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.state = os.path.join(self.dir, "var", "lib", "systemd", "sleep")
        self.dropin = os.path.join(self.dir, CHECKS_DROPIN)

    def apply(self, env=""):
        calls = os.path.join(self.dir, "calls")
        if os.path.exists(calls):
            os.remove(calls)
        _, out = run(f'set -uo pipefail; T="$1"; {env}' + SECTION_SYSTEMCTL +
                     'fixed_battery_checks "$T/etc/systemd/system" "$T/var/lib/systemd/sleep"\n'
                     'echo "rc=$? failed=${#FAILED[@]}"', self.dir)
        with open(calls) if os.path.exists(calls) else open(os.devnull) as f:
            return out, f.read()

    def test_written_where_the_unit_reads_it_and_loaded(self):
        out, calls = self.apply()
        self.assertIn("rc=0 failed=0", out)
        with open(self.dropin) as f:
            self.assertEqual(f.read(), f"[Service]\nInaccessiblePaths=-{self.state}\n")
        self.assertTrue(os.path.isdir(self.state))
        self.assertIn("systemctl daemon-reload", calls)
        self.assertIn("systemctl show -p InaccessiblePaths systemd-suspend-then-hibernate.service", calls)

    def test_a_second_run_changes_nothing(self):
        self.apply()
        before = os.stat(self.dropin).st_mtime_ns
        out, calls = self.apply()
        self.assertIn("rc=1 failed=0", out)
        self.assertNotIn("daemon-reload", calls)
        self.assertEqual(os.stat(self.dropin).st_mtime_ns, before)

    def test_a_failed_write_is_a_failure(self):
        os.makedirs(os.path.dirname(os.path.dirname(self.dropin)))
        with open(os.path.dirname(self.dropin), "w"):
            pass
        out, _ = self.apply()
        self.assertIn("rc=2 failed=1", out)

    def test_written_but_not_applied_is_a_failure(self):
        out, _ = self.apply("NOT_APPLIED=1; ")
        self.assertIn("FAIL: Battery checks while asleep", out)
        self.assertIn("rc=2 failed=1", out)

    def test_setup_points_it_at_systemds_directories(self):
        self.assertIn("fixed_battery_checks /etc/systemd/system /var/lib/systemd/sleep ",
                      setup_extract.setup_text())

    def test_this_systemd_sleep_saves_its_rate_there(self):
        """The path the drop-in hides is the one the installed binary uses."""
        binary = "/usr/lib/systemd/systemd-sleep"
        if not os.path.exists(binary):
            self.skipTest("no systemd-sleep on this machine")
        with open(binary, "rb") as f:
            self.assertIn(b"/var/lib/systemd/sleep/battery_discharge_percentage_rate_per_hour", f.read())

    @unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd-analyze")
    def test_systemd_accepts_the_dropin(self):
        self.apply()
        unit = os.path.join(self.dir, "probe.service")
        with open(unit, "w") as f:
            f.write("[Unit]\nDescription=x\n\n[Service]\nType=oneshot\nExecStart=/bin/true\n")
        shutil.copytree(os.path.dirname(self.dropin), unit + ".d")
        r = subprocess.run(["systemd-analyze", "verify", unit], capture_output=True, text=True, timeout=60)
        self.assertEqual([l for l in r.stderr.splitlines() if "probe.service" in l], [], r.stderr)


class SleepConfOverride(unittest.TestCase):
    """The warning when another file decides a setting setup.sh wrote. S2IDLE
    holds one setting of each kind systemd-sleep reads here."""

    MAIN = "# /etc/systemd/sleep.conf\n" + S2IDLE
    OTHER = "/etc/systemd/sleep.conf.d/50-a.conf"
    QUIET = ["rc=0 failed=0"]

    def warn(self, listing, content=S2IDLE):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        path = os.path.join(d, "listing")
        with open(path, "w") as f:
            f.write(listing)
        return run('set -uo pipefail; L="$1"; systemd-analyze() { cat "$L"; }\n'
                   'warn_if_sleep_conf_overridden "$2"; echo "rc=$? failed=${#FAILED[@]}"',
                   path, content.rstrip("\n"))[1].splitlines()

    def other(self, *lines, file=OTHER):
        return f"\n# {file}\n[Sleep]\n" + "".join(line + "\n" for line in lines)

    def override(self, *lines):
        return self.warn(self.MAIN + self.other(*lines))

    def message(self, key, got, want, file=OTHER):
        return (f"WARN: {file} sets {key}={got}, which overrides the {key}={want} "
                "just written to /etc/systemd/sleep.conf")

    def test_no_other_file_no_warning(self):
        self.assertEqual(self.warn(self.MAIN), self.QUIET)

    def test_an_override_of_each_key_is_named(self):
        cases = (("AllowSuspendThenHibernate", "no", "yes"), ("HibernateDelaySec", "7d", "3h"),
                 ("HibernateOnACPower", "yes", "no"), ("MemorySleepMode", "deep", "s2idle"))
        self.assertEqual([key for key, _, _ in cases],
                         [line.split("=")[0] for line in S2IDLE.splitlines()[1:]])
        for key, got, want in cases:
            with self.subTest(key=key):
                self.assertEqual(self.override(f"{key}={got}"),
                                 [self.message(key, got, want), "rc=0 failed=0"])

    def test_each_file_is_named_for_its_own_setting(self):
        second = "/run/systemd/sleep.conf.d/60-b.conf"
        out = self.warn(self.MAIN + self.other("MemorySleepMode=deep")
                        + self.other("HibernateDelaySec=1h", file=second))
        self.assertEqual(out, [self.message("HibernateDelaySec", "1h", "3h", second),
                               self.message("MemorySleepMode", "deep", "s2idle"), "rc=0 failed=0"])

    def test_an_empty_assignment(self):
        # It resets these, so systemd goes back to its own default...
        for key, want in (("AllowSuspendThenHibernate", "yes"), ("MemorySleepMode", "s2idle")):
            with self.subTest(key=key):
                self.assertEqual(self.override(f"  {key} = "), [self.message(key, "", want), "rc=0 failed=0"])
        # ...and is ignored for a time span or a boolean, which keep their value.
        for key in ("HibernateDelaySec", "HibernateOnACPower"):
            with self.subTest(key=key):
                self.assertEqual(self.override(f"{key}="), self.QUIET)

    def test_a_boolean_systemd_cannot_read_is_dropped(self):
        self.assertEqual(self.override("AllowSuspendThenHibernate=maybe", "HibernateOnACPower=2"), self.QUIET)
        self.assertEqual(self.override("AllowSuspendThenHibernate=no", "AllowSuspendThenHibernate=maybe"),
                         [self.message("AllowSuspendThenHibernate", "no", "yes"), "rc=0 failed=0"])

    def test_the_same_boolean_spelled_differently(self):
        self.assertEqual(self.override("AllowSuspendThenHibernate=True", "HibernateOnACPower=off"), self.QUIET)

    def test_the_last_setting_wins(self):
        out = self.warn(self.MAIN + self.other("MemorySleepMode=deep")
                        + self.other(" MemorySleepMode = s2idle ", file="/etc/systemd/sleep.conf.d/60-b.conf"))
        self.assertEqual(out, self.QUIET)

    def test_comments_and_the_fallbacks_own_dropin_do_not_count(self):
        out = self.warn(self.MAIN + "#MemorySleepMode=deep\n; HibernateDelaySec=1h\n\n# /" + RUN_DROPIN
                        + "\n[Sleep]\nMemorySleepMode=deep\nHibernateDelaySec=1h\n")
        self.assertEqual(out, self.QUIET)

    def test_nothing_to_read_is_said(self):
        out = self.warn("")
        self.assertEqual(len(out), 2, out)
        self.assertIn("WARN: Could not check which sleep settings", out[0])
        self.assertEqual(out[1], "rc=0 failed=0")


AFTER_HIBERNATE = setup_extract.heredoc(r"^AFTER_HIBERNATE_HOOK=\$\(cat << 'EOF'$", "EOF")
MARKER = "[ 5012.345678] PM: hibernation: hibernation exit\n"
NO_MARKER = ("[    0.000000] Linux version 6.12\n[  100.000000] PM: suspend entry (deep)\n"
             "[  160.000000] PM: suspend exit\n[  200.000000] PM: hibernation: hibernation entry\n")


class SleepAfterHibernate(unittest.TestCase):
    """The sleep action that brings back s2idle once this boot has resumed
    from hibernate. The script setup.sh writes is run as a program, with a
    stub dmesg first on PATH. Its one change for the test is the line naming
    the drop-in directory, pointed into a temp directory: the script stays
    free of any override a root service could be steered with."""

    DIR_LINE = "DIR=/run/systemd/sleep.conf.d\n"
    DROPIN = FALLBACK

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.run_dir = os.path.join(self.dir, "run", "systemd")
        self.confd = os.path.join(self.run_dir, "sleep.conf.d")
        self.path = os.path.join(self.confd, "90-after-hibernate.conf")
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.run_dir)
        os.makedirs(self.bin)
        self.assertEqual(AFTER_HIBERNATE.count(self.DIR_LINE), 1)
        self.script = os.path.join(self.dir, "action")
        with open(self.script, "w") as f:
            f.write(AFTER_HIBERNATE.replace(self.DIR_LINE, f"DIR={shlex.quote(self.confd)}\n"))
        os.chmod(self.script, 0o755)
        self.kernel_log(NO_MARKER)

    def stub(self, name, body):
        with open(os.path.join(self.bin, name), "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(os.path.join(self.bin, name), 0o755)

    def kernel_log(self, text, rc=0):
        log = os.path.join(self.dir, "dmesg.log")
        with open(log, "w") as f:
            f.write(text)
        self.stub("dmesg", f"cat {shlex.quote(log)}; exit {rc}")

    def act(self, when="post", command=None):
        env = dict(os.environ, PATH=self.bin + ":/usr/bin:/bin")
        return subprocess.run(command or [self.script, when], env=env, capture_output=True,
                              text=True, timeout=30).returncode

    def files(self):
        return sorted(os.listdir(self.confd)) if os.path.isdir(self.confd) else []

    def read(self):
        with open(self.path) as f:
            return f.read()

    def read_only(self, directory):
        os.chmod(directory, 0o555)
        self.addCleanup(os.chmod, directory, 0o755)
        if os.geteuid() == 0:
            self.skipTest("root can write a read-only directory")

    def test_a_hibernate_resume_writes_the_dropin_before_and_after_sleep(self):
        self.kernel_log(NO_MARKER + MARKER + "[ 5013.000000] wlp2s0: associated\n")
        for when in ("pre", "post"):
            with self.subTest(when=when):
                shutil.rmtree(self.confd, ignore_errors=True)
                self.assertEqual(self.act(when), 0)
                self.assertEqual(self.files(), ["90-after-hibernate.conf"])
                self.assertEqual(self.read(), self.DROPIN)
                self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o644)

    def test_no_hibernate_resume_writes_nothing(self):
        for when in ("pre", "post"):
            with self.subTest(when=when):
                self.assertEqual(self.act(when), 0)
                self.assertFalse(os.path.exists(self.confd))

    def test_a_second_wake_leaves_the_file_alone(self):
        self.kernel_log(MARKER)
        self.act("post")
        before = os.stat(self.path)
        for when in ("pre", "post"):
            self.assertEqual(self.act(when), 0)
        after = os.stat(self.path)
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(self.read(), self.DROPIN)
        self.assertEqual(self.files(), ["90-after-hibernate.conf"])

    def test_the_dropin_stays_when_the_marker_has_left_the_log(self):
        self.kernel_log(MARKER)
        self.act("post")
        self.kernel_log(NO_MARKER)
        self.assertEqual(self.act("pre"), 0)
        self.assertEqual(self.read(), self.DROPIN)

    def test_a_kernel_log_that_cannot_be_read_means_the_fallback(self):
        for log, rc in ((NO_MARKER, 1), ("", 1), ("", 0)):
            for when in ("pre", "post"):
                with self.subTest(log=log[:10], rc=rc, when=when):
                    shutil.rmtree(self.confd, ignore_errors=True)
                    self.kernel_log(log, rc=rc)
                    r = subprocess.run([self.script, when], capture_output=True, text=True, timeout=30,
                                       env=dict(os.environ, PATH=self.bin + ":/usr/bin:/bin"))
                    self.assertEqual(r.returncode, 0)
                    self.assertEqual(r.stderr, "s2idle-after-hibernate: cannot read the kernel log, "
                                               "falling back to s2idle\n")
                    self.assertEqual(self.read(), self.DROPIN)

    def test_fallback_writes_without_looking(self):
        self.stub("dmesg", f"touch {shlex.quote(self.dir)}/looked; exit 1")
        self.assertEqual(self.act("fallback"), 0)
        self.assertEqual(self.read(), self.DROPIN)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "looked")))

    def test_anything_else_at_the_path_is_replaced(self):
        """Whatever the log says: something there that is not the settings."""
        elsewhere = os.path.join(self.dir, "elsewhere")
        with open(elsewhere, "w") as f:
            f.write("[Sleep]\n")
        cases = {
            "empty file": lambda: open(self.path, "w").close(),
            "an older version's settings": lambda: self.put(self.DROPIN.replace("SuspendEstimationSec=30min\n", "")),
            "half a file": lambda: self.put("[Sleep]\nMemorySleepMo"),
            "link to /dev/null": lambda: os.symlink("/dev/null", self.path),
            "link to another file": lambda: os.symlink(elsewhere, self.path),
            "dangling link": lambda: os.symlink(self.path + ".nope", self.path),
            "a pipe": lambda: os.mkfifo(self.path),
        }
        for name, make in cases.items():
            for when in ("pre", "post", "fallback"):
                with self.subTest(name, when=when):
                    shutil.rmtree(self.confd, ignore_errors=True)
                    os.makedirs(self.confd)
                    make()
                    self.assertEqual(self.act(when), 0)
                    self.assertFalse(os.path.islink(self.path))
                    self.assertTrue(os.path.isfile(self.path))
                    self.assertEqual(self.read(), self.DROPIN)
                    self.assertEqual(self.files(), ["90-after-hibernate.conf"])
        with open(elsewhere) as f:
            self.assertEqual(f.read(), "[Sleep]\n", "wrote through the link")

    def put(self, text):
        with open(self.path, "w") as f:
            f.write(text)

    def test_a_directory_at_the_path_fails_and_is_left(self):
        os.makedirs(self.path)
        for when in ("pre", "post", "fallback"):
            with self.subTest(when=when):
                self.assertNotEqual(self.act(when), 0)
                self.assertEqual(self.files(), ["90-after-hibernate.conf"])
                self.assertEqual(os.listdir(self.path), [])
    def test_a_link_to_a_directory_is_replaced_not_followed(self):
        target = os.path.join(self.dir, "a-directory")
        os.makedirs(target)
        os.makedirs(self.confd)
        os.symlink(target, self.path)
        self.assertEqual(self.act("fallback"), 0)
        self.assertFalse(os.path.islink(self.path))
        self.assertEqual(self.read(), self.DROPIN)
        self.assertEqual(os.listdir(target), [])

    def test_a_folder_that_cannot_be_made_fails(self):
        self.kernel_log(MARKER)
        self.read_only(self.run_dir)
        for when in ("pre", "post"):
            self.assertNotEqual(self.act(when), 0)
        self.assertEqual(os.listdir(self.run_dir), [])

    def test_a_folder_that_cannot_be_written_fails_with_nothing_left(self):
        self.kernel_log(MARKER)
        os.makedirs(self.confd)
        self.read_only(self.confd)
        for when in ("pre", "post"):
            self.assertNotEqual(self.act(when), 0)
        self.assertEqual(self.files(), [])

    def test_a_write_cut_short_leaves_nothing(self):
        """A file size limit of zero: the temp file is made, then writing to
        it fails, as on a full disk."""
        self.kernel_log(MARKER)
        limited = ["bash", "-c", 'trap "" XFSZ; ulimit -f 0; exec "$0" post', self.script]
        self.assertNotEqual(self.act(command=limited), 0)
        self.assertTrue(os.path.isdir(self.confd))
        self.assertEqual(self.files(), [])

    def test_a_failed_rename_leaves_nothing(self):
        self.kernel_log(MARKER)
        self.stub("mv", "exit 1")
        self.assertNotEqual(self.act(), 0)
        self.assertEqual(self.files(), [])

    def test_the_drop_in_directory_in_production(self):
        self.assertIn("\n" + self.DIR_LINE + "DROPIN=$DIR/90-after-hibernate.conf\n", AFTER_HIBERNATE)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd-analyze")
    def test_systemd_reads_it_after_the_etc_files(self):
        """systemd's own listing of the sleep config, on a tree with the file
        setup.sh writes, a drop-in of the user's and this one: the later a
        file is listed, the more it counts."""
        self.kernel_log(MARKER)
        self.act()
        etc = os.path.join(self.dir, "etc", "systemd")
        os.makedirs(os.path.join(etc, "sleep.conf.d"))
        for name in ("sleep.conf", os.path.join("sleep.conf.d", "50-user.conf")):
            with open(os.path.join(etc, name), "w") as f:
                f.write("[Sleep]\nMemorySleepMode=deep\n")
        r = subprocess.run(["systemd-analyze", f"--root={self.dir}", "cat-config", "systemd/sleep.conf"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        listed = [os.path.relpath(l[2:], self.dir) for l in r.stdout.splitlines()
                  if l.startswith("# /") and l.endswith(".conf")]
        self.assertEqual(listed, ["etc/systemd/sleep.conf", "etc/systemd/sleep.conf.d/50-user.conf",
                                  "run/systemd/sleep.conf.d/90-after-hibernate.conf"])

    @unittest.skipUnless(shutil.which("shellcheck"), "needs shellcheck")
    def test_the_script_passes_shellcheck(self):
        r = subprocess.run(["shellcheck", self.script], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class SleepKeepsSessionsUnfrozen(unittest.TestCase):
    """Issue #65: systemd's user.slice freeze deadlocked on the document
    portal, so every unit that runs systemd-sleep gets a drop-in that skips it."""

    DROPIN = "[Service]\nEnvironment=SYSTEMD_SLEEP_FREEZE_USER_SESSIONS=0\n"

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.src = os.path.join(self.dir, "lib")
        self.etc = os.path.join(self.dir, "etc")
        os.mkdir(self.src)

    def unit(self, name, execstart):
        with open(os.path.join(self.src, name), "w") as f:
            f.write(f"[Unit]\nDescription=x\n\n[Service]\nType=oneshot\nExecStart={execstart}\n")

    def apply(self):
        return run('sleep_keeps_sessions_unfrozen "$1" "$2"; echo "rc=$? failed=${#FAILED[@]}"',
                   self.src, self.etc)[1]

    def dropins(self):
        found = {}
        for root, _, files in os.walk(self.etc):
            for name in files:
                with open(os.path.join(root, name)) as f:
                    found[os.path.relpath(os.path.join(root, name), self.etc)] = f.read()
        return found

    def test_every_sleep_unit_gets_the_dropin_and_nothing_else_does(self):
        self.unit("systemd-suspend.service", "/usr/lib/systemd/systemd-sleep suspend")
        self.unit("systemd-suspend-then-hibernate.service",
                  "/usr/lib/systemd/systemd-sleep suspend-then-hibernate")
        self.unit("systemd-logind.service", "/usr/lib/systemd/systemd-logind")
        self.unit("sleep-lookalike.service", "/usr/bin/echo systemd-sleep suspend")
        out = self.apply()
        self.assertIn("rc=0 failed=0", out)
        self.assertEqual(self.dropins(), {
            "systemd-suspend.service.d/10-no-session-freeze.conf": self.DROPIN,
            "systemd-suspend-then-hibernate.service.d/10-no-session-freeze.conf": self.DROPIN,
        })

    def test_second_run_changes_nothing_and_says_so(self):
        self.unit("systemd-suspend.service", "/usr/lib/systemd/systemd-sleep suspend")
        self.apply()
        self.assertIn("rc=1 failed=0", self.apply())

    def test_one_missing_dropin_is_restored(self):
        self.unit("systemd-suspend.service", "/usr/lib/systemd/systemd-sleep suspend")
        self.unit("systemd-hibernate.service", "/usr/lib/systemd/systemd-sleep hibernate")
        self.apply()
        os.remove(os.path.join(self.etc, "systemd-hibernate.service.d", "10-no-session-freeze.conf"))
        self.assertIn("rc=0 failed=0", self.apply())
        self.assertEqual(len(self.dropins()), 2)

    def test_no_sleep_units_is_a_failure_not_a_silent_skip(self):
        self.unit("systemd-logind.service", "/usr/lib/systemd/systemd-logind")
        out = self.apply()
        self.assertIn("rc=2 failed=1", out)
        self.assertEqual(self.dropins(), {})

    def test_a_failed_write_wins_over_a_successful_one(self):
        self.unit("a-sleep.service", "/usr/lib/systemd/systemd-sleep suspend")
        self.unit("b-sleep.service", "/usr/lib/systemd/systemd-sleep hibernate")
        os.makedirs(self.etc)
        open(os.path.join(self.etc, "b-sleep.service.d"), "w").close()  # a file where the dir goes
        out = self.apply()
        self.assertIn("rc=2 failed=1", out)
        self.assertIn("a-sleep.service.d/10-no-session-freeze.conf", self.dropins())

    def test_this_systemd_reads_the_variable(self):
        """The switch exists in the installed systemd-sleep, not just in docs."""
        binary = "/usr/lib/systemd/systemd-sleep"
        if not os.path.exists(binary):
            self.skipTest("no systemd-sleep on this machine")
        with open(binary, "rb") as f:
            self.assertIn(b"SYSTEMD_SLEEP_FREEZE_USER_SESSIONS", f.read())

    def test_setup_applies_it_to_the_real_unit_directories(self):
        self.assertIn("sleep_keeps_sessions_unfrozen /usr/lib/systemd/system /etc/systemd/system",
                      setup_extract.setup_text())


class EnsureFileReadsAsRoot(unittest.TestCase):
    """ensure_file compares through sudo, so a file only root can read (the
    polkit rules directory is root:polkitd 0750) is still recognised as done
    instead of being rewritten on every run."""

    def test_comparison_goes_through_sudo(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = os.path.join(directory, "rule")
        with open(path, "w") as f:
            f.write("same\n")
        calls = os.path.join(directory, "calls")
        # Only a cat run through this sudo can read the file, as with a
        # root-only directory; without sudo it reads as missing.
        script = (f'CALLS={calls}\n'
                  'sudo() { echo "$*" >> "$CALLS"; IN_SUDO=1 "$@"; }\n'
                  'cat() { case "$*" in *rule*) [ -n "${IN_SUDO:-}" ] || return 1 ;; esac; command cat "$@"; }\n')
        rc, out = run(script + 'ensure_file "$1" same label; echo "rc=$?"', path)
        self.assertIn("rc=1", out)
        with open(calls) as f:
            self.assertIn(f"cat {path}", f.read())


class ManagedLauncher(unittest.TestCase):
    """managed_launcher: per-user launcher copies (the Terminal name)."""

    GEN = ('gen() { sed "1a # Managed by debian-intel-macbook-post-install" "$1"; }\n'
           'broken() { echo partial; return 1; }\n')

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.src = os.path.join(self.dir, "usr", "app.desktop")
        os.makedirs(os.path.dirname(self.src))
        with open(self.src, "w") as f:
            f.write("[Desktop Entry]\nName=App\n")
        self.dest = os.path.join(self.dir, "home", ".local", "share", "applications", "app.desktop")

    def apply(self, gen="gen"):
        return run(self.GEN + f'managed_launcher {gen} "$1" "$2" label; echo "rc=$? failed=${{#FAILED[@]}}"',
                   self.src, self.dest)[1]

    def read(self):
        with open(self.dest) as f:
            return f.read()

    def test_written_into_a_missing_directory(self):
        self.assertIn("rc=0 failed=0", self.apply())
        self.assertEqual(self.read(), "[Desktop Entry]\n# Managed by debian-intel-macbook-post-install\nName=App\n")

    def test_rerun_rewrites_its_own_copy(self):
        self.apply()
        with open(self.src, "a") as f:
            f.write("Comment=new in the package\n")
        self.assertIn("rc=0", self.apply())
        self.assertIn("Comment=new in the package", self.read())

    def test_the_users_own_launcher_is_left_alone(self):
        os.makedirs(os.path.dirname(self.dest))
        with open(self.dest, "w") as f:
            f.write("[Desktop Entry]\nName=Mine\n")
        out = self.apply()
        self.assertIn("SKIP: label (you have your own", out)
        self.assertIn("rc=1 failed=0", out)
        self.assertEqual(self.read(), "[Desktop Entry]\nName=Mine\n")

    def test_missing_package_is_skipped(self):
        os.remove(self.src)
        out = self.apply()
        self.assertIn("SKIP: label (app not installed)", out)
        self.assertIn("rc=1 failed=0", out)
        self.assertFalse(os.path.exists(self.dest))

    def test_failed_write_is_reported_and_leaves_no_file(self):
        out = self.apply("broken")
        self.assertIn("FAIL: label", out)
        self.assertIn("rc=2 failed=1", out)
        self.assertFalse(os.path.exists(self.dest))
        self.assertFalse(os.path.exists(self.dest + ".tmp"))
        # so the next run writes it, rather than taking a leftover for the user's own
        self.assertIn("rc=0 failed=0", self.apply())

    def test_failed_rewrite_keeps_the_previous_copy(self):
        self.apply()
        before = self.read()
        self.assertIn("rc=2", self.apply("broken"))
        self.assertEqual(self.read(), before)


class NoExistenceOnlyChecks(unittest.TestCase):
    """The files setup.sh owns are checked by content, not by existence."""

    def test_owned_files_go_through_ensure_file(self):
        text = setup_extract.setup_text()
        for path in ("$BLACKLIST_FILE", "/etc/modules-load.d/broadcom.conf", "$UU_EXTRA", "$AUTO_UPGRADES",
                     "$ACPOWER_OVERRIDE_FILE", "/etc/modules-load.d/facetimehd.conf",
                     "/etc/modprobe.d/alsa-base.conf", "/etc/systemd/sleep.conf",
                     "/etc/polkit-1/rules.d/50-networkmanager-inactive-session.rules",
                     "/etc/systemd/logind.conf.d/10-lid.conf",
                     "/etc/polkit-1/rules.d/50-disable-hibernate.rules"):
            with self.subTest(path=path):
                self.assertIn(f'ensure_file {path if path.startswith("/") else chr(34) + path + chr(34)} ', text)
                self.assertNotRegex(text, re.escape(f'[ ! -f "{path}" ]'))


    def test_owned_files_are_not_rewritten_unchecked(self):
        text = setup_extract.setup_text()
        for path in ("/etc/polkit-1/rules.d/50-networkmanager-inactive-session.rules",
                     "/etc/systemd/logind.conf.d/10-lid.conf",
                     "/etc/polkit-1/rules.d/50-disable-hibernate.rules"):
            with self.subTest(path=path):
                self.assertNotIn(f"sudo tee {path}", text)



class InstallSleepAction(unittest.TestCase):
    """install_sleep_action: sleep hooks as units tied to sleep.target.
    systemd 257 runs hook scripts only from /usr/lib/systemd/system-sleep, so
    the old /etc/systemd/system-sleep hooks never ran."""

    SCRIPT = '#!/bin/sh\necho "$1" >> "$(dirname "$0")/ran"'
    # $T is the test directory; the stub systemctl records calls there and
    # tracks "enabled" as a file.
    STUB = r"""
SLEEP_ACTION_DIR="$T/sbin" SLEEP_UNIT_DIR="$T/units" LEGACY_SLEEP_HOOK_DIR="$T/system-sleep"
systemctl() {
    echo "systemctl $*" >> "$T/calls"
    case "$1" in
        is-enabled) [ -f "$T/enabled" ] ;;
        enable) [ -z "${ENABLE_FAILS:-}" ] && touch "$T/enabled" ;;
    esac
}
"""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.legacy = os.path.join(self.dir, "system-sleep", "act")

    def apply(self, env=""):
        return run(f'T="$1"; {env}' + self.STUB +
                   'install_sleep_action act "$2" "Label"; echo "rc=$? failed=${#FAILED[@]}"',
                   self.dir, self.SCRIPT)[1]

    def calls(self):
        try:
            with open(os.path.join(self.dir, "calls")) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def unit(self):
        with open(os.path.join(self.dir, "units", "act.service")) as f:
            return f.read()

    def test_first_run_installs_enables_and_does_not_start(self):
        out = self.apply()
        self.assertIn("rc=0 failed=0", out)
        script = os.path.join(self.dir, "sbin", "act")
        self.assertTrue(os.access(script, os.X_OK))
        unit = self.unit()
        for line in ("Before=sleep.target", "StopWhenUnneeded=yes", "Type=oneshot", "RemainAfterExit=yes",
                     f"ExecStart={script} pre", f"ExecStop={script} post", "WantedBy=sleep.target"):
            self.assertIn(line + "\n", unit)
        calls = self.calls()
        self.assertIn("systemctl daemon-reload", calls)
        self.assertIn("systemctl enable act.service", calls)
        self.assertNotIn("--now", calls)
        self.assertNotIn("start", calls)

    def test_rerun_changes_nothing(self):
        self.apply()
        open(os.path.join(self.dir, "calls"), "w").close()
        out = self.apply()
        self.assertIn("rc=0 failed=0", out)
        self.assertNotIn("OK:", out)
        self.assertEqual(self.calls(), "systemctl is-enabled --quiet act.service\n")

    def test_lost_exec_bit_is_restored(self):
        self.apply()
        script = os.path.join(self.dir, "sbin", "act")
        os.chmod(script, 0o644)
        self.apply()
        self.assertTrue(os.access(script, os.X_OK))

    def test_old_hook_that_is_still_ours_is_removed(self):
        os.makedirs(os.path.dirname(self.legacy))
        with open(self.legacy, "w") as f:
            f.write(self.SCRIPT + "\n")
        out = self.apply()
        self.assertFalse(os.path.exists(self.legacy))
        self.assertIn("OK: Removed the unused old hook", out)

    def test_old_hook_someone_changed_is_left(self):
        os.makedirs(os.path.dirname(self.legacy))
        with open(self.legacy, "w") as f:
            f.write("#!/bin/sh\n# edited\n")
        out = self.apply()
        self.assertTrue(os.path.exists(self.legacy))
        self.assertIn("INFO: Left", out)
        self.assertIn("rc=0 failed=0", out)

    def test_failed_enable_is_a_failure_and_retried_next_run(self):
        out = self.apply("ENABLE_FAILS=1; ")
        self.assertIn("FAIL: Label (enabling act.service)", out)
        self.assertIn("rc=2 failed=1", out)
        out = self.apply()
        self.assertIn("rc=0 failed=0", out)
        self.assertIn("systemctl enable act.service", self.calls())

    def test_failed_script_write_stops_before_the_unit(self):
        os.makedirs(os.path.join(self.dir, "sbin"))
        os.chmod(os.path.join(self.dir, "sbin"), 0o555)
        self.addCleanup(os.chmod, os.path.join(self.dir, "sbin"), 0o755)
        if os.geteuid() == 0:
            self.skipTest("root can write a read-only directory")
        out = self.apply()
        self.assertIn("rc=2 failed=1", out)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "units", "act.service")))

    @unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd-analyze")
    def test_unit_passes_systemd_analyze_verify(self):
        self.apply()
        r = subprocess.run(["systemd-analyze", "verify", os.path.join(self.dir, "units", "act.service")],
                           capture_output=True, text=True, timeout=60)
        own = [l for l in r.stderr.splitlines() if "act.service" in l]
        self.assertEqual(own, [], r.stderr)

    def test_the_unit_runs_the_script_with_pre_and_post(self):
        """Run ExecStart and ExecStop exactly as written in the unit."""
        self.apply()
        for key in ("ExecStart=", "ExecStop="):
            cmd = next(l for l in self.unit().splitlines() if l.startswith(key))[len(key):]
            subprocess.run(shlex.split(cmd), check=True, timeout=30)
        with open(os.path.join(self.dir, "sbin", "ran")) as f:
            self.assertEqual(f.read(), "pre\npost\n")

    def test_setup_never_writes_into_the_unread_hook_directory(self):
        text = setup_extract.setup_text()
        self.assertNotRegex(text, r"(ensure_file|tee|cp|install) +\S*/etc/systemd/system-sleep/")
        for name, var in (("touchpad-resume", "TOUCHPAD_RESUME_HOOK"), ("kbd-backlight-suspend", "KBD_SUSPEND_HOOK"),
                          ("s2idle-after-hibernate", "AFTER_HIBERNATE_HOOK")):
            with self.subTest(name=name):
                self.assertIn(f'install_sleep_action {name} "${var}" ', text)


class RebootOnlyWhenNeeded(unittest.TestCase):
    """The run asks for a reboot exactly when a change needs one."""

    def test_lid_setting_flags_a_reboot_only_when_it_changed(self):
        self.assertRegex(setup_extract.setup_text(),
                         r'if ensure_file /etc/systemd/logind\.conf\.d/10-lid\.conf "\$LOGIND_LID_CONF" "[^"]*"; then\n'
                         r'\s+REBOOT_REQUIRED=true\n')

    def test_no_unconditional_after_reboot_claims(self):
        # Every success line that promises an effect "after reboot" sits right
        # after the change that sets REBOOT_REQUIRED.
        lines = setup_extract.setup_text().split("\n")
        for i, line in enumerate(lines):
            if re.search(r'print_ok ".*after (a )?reboot', line):
                with self.subTest(line=line.strip()):
                    self.assertTrue(any("REBOOT_REQUIRED=true" in l for l in lines[max(0, i - 3):i + 3]))


class OutputWording(unittest.TestCase):
    def test_skip_and_fail_wording_fits_every_step(self):
        # Most skips are not packages ("wpa_supplicant was not active"), and
        # most failures are not installs.
        text = setup_extract.setup_text()
        helpers = "".join(re.search(rf"(?m)^{name}\(\) +\{{.*\}}$", text).group(0) + "\n"
                          for name in ("print_skip", "print_fail"))
        r = subprocess.run(["bash", "-c", helpers + 'print_skip "Thing"; print_fail "Other"'],
                           capture_output=True, text=True, timeout=30)
        out = r.stdout
        self.assertIn("⊘ Thing — already done", out)
        self.assertIn("✘ Other — failed", out)
        self.assertNotIn("already installed", out)
        self.assertNotIn("failed to install", out)


class AutomaticUpdatesSwitchedOn(unittest.TestCase):
    """The file that switches on apt's periodic timers is written by setup.sh
    itself and checked by content, so a missing one is rewritten."""

    def written(self):
        text = setup_extract.setup_text()
        path = re.search(r'(?m)^AUTO_UPGRADES="([^"]+)"$', text)
        content = re.search(r"(?m)^AUTO_UPGRADES_CONTENT=(\$'.*')$", text)
        self.assertIsNotNone(path)
        self.assertIsNotNone(content)
        # bash expands the $'...' string exactly as setup.sh does
        r = subprocess.run(["bash", "-c", "printf '%s\\n' " + content.group(1)],
                           capture_output=True, text=True, timeout=30)
        return path.group(1), r.stdout

    def test_both_timers_switched_on(self):
        path, content = self.written()
        self.assertEqual(path, "/etc/apt/apt.conf.d/20auto-upgrades")
        self.assertEqual(content.splitlines(), ['APT::Periodic::Update-Package-Lists "1";',
                                                'APT::Periodic::Unattended-Upgrade "1";'])

    def test_not_left_to_an_unchecked_dpkg_reconfigure(self):
        self.assertNotIn("dpkg-reconfigure -f noninteractive unattended-upgrades",
                         setup_extract.setup_text())

    def test_missing_file_is_written_and_a_second_run_changes_nothing(self):
        path, content = self.written()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        target = os.path.join(directory, "apt.conf.d", "20auto-upgrades")
        script = (f"AUTO_UPGRADES={shlex.quote(target)}\n"
                  + re.search(r"(?m)^AUTO_UPGRADES_CONTENT=.*$", setup_extract.setup_text()).group(0) + "\n"
                  + 'ensure_file "$AUTO_UPGRADES" "$AUTO_UPGRADES_CONTENT" label; a=$?\n'
                  + 'ensure_file "$AUTO_UPGRADES" "$AUTO_UPGRADES_CONTENT" label; echo "$a $?"')
        _, out = run(script)
        self.assertEqual(out.splitlines()[-1], "0 1")
        with open(target) as f:
            self.assertEqual(f.read(), content)


if __name__ == "__main__":
    unittest.main()
