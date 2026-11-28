"""The helper programs in files/ and how setup.sh gets them onto the system:
each file is installed by setup.sh and lints clean, install_helper writes it
executable and reports what changed, and the bootstrap at the top of
setup.sh fetches the same release when the script is run on its own
(bash <(curl ...)).

    python3 -m unittest discover -s tests -p test_helpers.py
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import setup_extract  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BIN = os.path.join(ROOT, "files", "usr", "local", "bin")
TEXT = setup_extract.setup_text()


def helpers():
    return sorted(os.listdir(BIN))


def shebang(name):
    with open(os.path.join(BIN, name), encoding="utf-8") as f:
        return f.readline().strip()


def installed_paths():
    """/usr/local/bin/... for every install_helper call, through the variable
    it names (VAR="/usr/local/bin/x" ... install_helper "$VAR")."""
    paths = []
    for var in re.findall(r'(?m)^\s*install_helper "\$(\w+)" ', TEXT):
        assigned = re.findall(rf'(?m)^\s*{var}="([^"]+)"$', TEXT)
        if len(assigned) != 1:
            raise LookupError(f"{var} is assigned {len(assigned)} times in setup.sh")
        paths.append(assigned[0])
    return paths


class TheFiles(unittest.TestCase):
    def test_every_helper_is_installed_and_every_install_has_its_file(self):
        self.assertEqual(sorted(installed_paths()), [f"/usr/local/bin/{n}" for n in helpers()])

    def test_executable_with_a_known_interpreter(self):
        for name in helpers():
            with self.subTest(name=name):
                self.assertTrue(os.access(os.path.join(BIN, name), os.X_OK))
                self.assertIn(shebang(name), ("#!/usr/bin/python3", "#!/usr/bin/env bash", "#!/bin/sh"))

    def test_shell_helpers_pass_shellcheck(self):
        shell = [os.path.join(BIN, n) for n in helpers() if "python" not in shebang(n)]
        self.assertTrue(shell)
        r = subprocess.run(["shellcheck", *shell], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_python_helpers_compile(self):
        for name in helpers():
            if "python" in shebang(name):
                with self.subTest(name=name):
                    with open(os.path.join(BIN, name), encoding="utf-8") as f:
                        compile(f.read(), name, "exec")

    def test_no_helper_is_left_inside_setup_sh(self):
        for name in helpers():
            with self.subTest(name=name):
                first_lines = "\n".join(setup_extract.helper(name).splitlines()[:3])
                self.assertNotIn(first_lines, TEXT)


PRELUDE = r'''
FAILED=()
print_ok() { echo "ok: $1"; }
print_skip() { echo "skip: $1"; }
print_fail() { echo "fail: $1"; }
sudo() { "$@"; }
'''


def function(name):
    return re.search(rf"(?ms)^{name}\(\) \{{\n.*?^\}}\n", TEXT).group(0)


class SnapshotVersion(unittest.TestCase):
    """The hash a snapshot is recorded under covers setup.sh and files/, so a
    changed helper alone still counts as a new version."""

    def sum_of(self, checkout):
        line = re.search(r"(?ms)^SCRIPT_SUM=\$\(.*?cut -c1-12\)\n", TEXT).group(0)
        r = subprocess.run(["bash", "-c", 'SETUP_SELF="$1/setup.sh" SETUP_FILES="$1/files"\n' + line +
                            'echo "$SCRIPT_SUM"', "_", checkout], capture_output=True, text=True, timeout=30)
        return r.stdout.strip()

    def test_a_change_to_either_is_a_new_version(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        os.makedirs(os.path.join(d, "files", "bin"))
        for name, text in (("setup.sh", "a\n"), ("files/bin/tool", "b\n")):
            with open(os.path.join(d, name), "w") as f:
                f.write(text)
        first = self.sum_of(d)
        self.assertRegex(first, r"^[0-9a-f]{12}$")
        self.assertEqual(self.sum_of(d), first)
        with open(os.path.join(d, "files", "bin", "tool"), "a") as f:
            f.write("c\n")
        second = self.sum_of(d)
        self.assertNotEqual(second, first)
        with open(os.path.join(d, "setup.sh"), "a") as f:
            f.write("d\n")
        self.assertNotIn(self.sum_of(d), (first, second))

    def test_the_same_release_in_another_place_has_the_same_version(self):
        sums = []
        for _ in range(2):
            d = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, d, ignore_errors=True)
            os.makedirs(os.path.join(d, "files"))
            for name, text in (("setup.sh", "a\n"), ("files/tool", "b\n")):
                with open(os.path.join(d, name), "w") as f:
                    f.write(text)
            sums.append(self.sum_of(d))
        self.assertEqual(sums[0], sums[1])


class InstallHelper(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.files = os.path.join(self.dir, "files")
        self.target = os.path.join(self.dir, "root", "bin", "tool")
        os.makedirs(os.path.join(self.files + os.path.dirname(self.target)))
        with open(self.files + self.target, "w") as f:
            f.write("#!/bin/sh\necho tool\n")

    def install(self):
        script = (PRELUDE + function("ensure_file") + function("install_helper") +
                  'SETUP_FILES="$1"; install_helper "$2" "Tool"; echo "rc=$? failed=${#FAILED[@]}"')
        r = subprocess.run(["bash", "-c", script, "_", self.files, self.target],
                           capture_output=True, text=True, timeout=30)
        return r.stdout

    def test_first_run_writes_it_executable(self):
        self.assertIn("rc=0 failed=0", self.install())
        with open(self.target) as f:
            self.assertEqual(f.read(), "#!/bin/sh\necho tool\n")
        self.assertTrue(os.access(self.target, os.X_OK))

    def test_rerun_reports_unchanged(self):
        self.install()
        self.assertIn("rc=1 failed=0", self.install())

    def test_its_mode_comes_back_to_755(self):
        self.install()
        for mode in (0o644, 0o700):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.target, mode)
                self.assertIn("rc=1 failed=0", self.install())
                self.assertEqual(os.stat(self.target).st_mode & 0o777, 0o755)

    def test_an_edited_copy_is_rewritten(self):
        self.install()
        with open(self.target, "a") as f:
            f.write("rm -rf ~\n")
        self.assertIn("rc=0", self.install())
        with open(self.target) as f:
            self.assertEqual(f.read(), "#!/bin/sh\necho tool\n")

    def test_a_failed_write_is_one_failure(self):
        # The target's directory is a file: the write fails, and nothing more
        # is tried on top of it.
        os.makedirs(os.path.dirname(os.path.dirname(self.target)), exist_ok=True)
        with open(os.path.dirname(self.target), "w") as f:
            f.write("")
        out = self.install()
        self.assertIn("rc=2 failed=1", out)
        self.assertEqual(out.count("fail:"), 1)

    def test_a_missing_source_fails_and_writes_nothing(self):
        os.remove(self.files + self.target)
        out = self.install()
        self.assertIn("rc=2 failed=1", out)
        self.assertIn("missing from", out)
        self.assertFalse(os.path.exists(self.target))


def bootstrap():
    """The OPTIONS and SOURCE FILES blocks at the top of setup.sh."""
    m = re.search(r"(?ms)^# OPTIONS\n.*?^# COLORS\n", TEXT)
    self_check = "SETUP_SELF" in m.group(0) and m.group(0).index("# OPTIONS") < m.group(0).index("# SOURCE FILES")
    if not self_check:
        raise LookupError("OPTIONS then SOURCE FILES not found at the top of setup.sh")
    return m.group(0)


class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        self.calls = os.path.join(self.dir, "curl-calls")

    def tarball(self, with_files=True):
        """A release tarball as GitHub serves it: one top directory."""
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            def add(name, text):
                data = text.encode()
                info = tarfile.TarInfo("debian-intel-macbook-post-install-1.0.0/" + name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            add("setup.sh", 'echo "released setup.sh ran with: $*"\n')
            if with_files:
                add("files/usr/local/bin/tool", "#!/bin/sh\n")
        path = os.path.join(self.dir, "release.tar.gz")
        with open(path, "wb") as f:
            f.write(buf.getvalue())
        return path

    def write_script(self, where, curl_body):
        with open(os.path.join(self.bin, "curl"), "w") as f:
            f.write(f'#!/bin/sh\necho "$@" >> "{self.calls}"\n{curl_body}\n')
        os.chmod(os.path.join(self.bin, "curl"), 0o755)
        script = os.path.join(where, "setup.sh")
        with open(script, "w") as f:
            f.write("set -uo pipefail\n" + bootstrap() + 'echo "local setup.sh carried on with: $*"\n')
        return script

    def run_script(self, where, curl_body, *args, how=None):
        script = self.write_script(where, curl_body)
        args = args or ("--no-snapshot",)
        command = how(script, args) if how else ["bash", script, *args]
        return subprocess.run(command, capture_output=True, text=True, timeout=60, cwd=self.dir,
                              env=dict(os.environ, PATH=self.bin + ":/usr/bin:/bin", TMPDIR=self.dir))

    def curl_calls(self):
        if not os.path.exists(self.calls):
            return []
        with open(self.calls) as f:
            return f.read().splitlines()

    def test_a_checkout_runs_as_it_is(self):
        checkout = os.path.join(self.dir, "checkout")
        os.makedirs(os.path.join(checkout, "files"))
        r = self.run_script(checkout, "exit 99")
        self.assertIn("local setup.sh carried on with: --no-snapshot", r.stdout)
        self.assertEqual(self.curl_calls(), [])

    def test_alone_it_runs_the_release_it_belongs_to(self):
        alone = os.path.join(self.dir, "alone")
        os.makedirs(alone)
        r = self.run_script(alone, f'cat "{self.tarball()}"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("released setup.sh ran with: --no-snapshot", r.stdout)
        self.assertNotIn("local setup.sh carried on", r.stdout)
        version = re.search(r'^SETUP_VERSION="(v[^"]+)"', TEXT, re.M).group(1)
        self.assertEqual(len(self.curl_calls()), 1)
        self.assertIn(f"/archive/refs/tags/{version}.tar.gz", self.curl_calls()[0])
        self.assertIn("-f", self.curl_calls()[0].split()[0])

    def test_from_a_pipe_it_runs_the_release(self):
        # The Quick Start's bash <(curl …): the script is /dev/fd/N.
        alone = os.path.join(self.dir, "alone")
        os.makedirs(alone)
        r = self.run_script(alone, f'cat "{self.tarball()}"',
                            how=lambda script, args: ["bash", "-c", 'bash <(cat "$0") "$@"', script, *args])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("released setup.sh ran with: --no-snapshot", r.stdout)

    def test_from_stdin_it_runs_the_release(self):
        # curl | bash: no path at all, and set -u must not trip over that.
        alone = os.path.join(self.dir, "alone")
        os.makedirs(alone)
        os.makedirs(os.path.join(self.dir, "files"))   # a files/ in the cwd is not ours
        r = self.run_script(alone, f'cat "{self.tarball()}"',
                            how=lambda script, args: ["bash", "-c", 'bash -s -- "$@" < "$0"', script, *args])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("unbound variable", r.stderr)
        self.assertIn("released setup.sh ran with: --no-snapshot", r.stdout)

    def test_a_symlink_to_a_checkout_runs_the_checkout(self):
        checkout = os.path.join(self.dir, "checkout")
        os.makedirs(os.path.join(checkout, "files"))
        script = self.write_script(checkout, "exit 99")
        link = os.path.join(self.dir, "bin", "setup-link.sh")
        os.symlink(script, link)
        r = subprocess.run(["bash", link, "--no-snapshot"], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, PATH=self.bin + ":/usr/bin:/bin"))
        self.assertIn("local setup.sh carried on with: --no-snapshot", r.stdout)
        self.assertEqual(self.curl_calls(), [])

    def test_a_bad_option_stops_before_any_download(self):
        alone = os.path.join(self.dir, "alone")
        os.makedirs(alone)
        r = self.run_script(alone, f'cat "{self.tarball()}"', "--bogus")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.curl_calls(), [])

    def test_a_failed_download_stops(self):
        alone = os.path.join(self.dir, "alone")
        os.makedirs(alone)
        r = self.run_script(alone, "exit 22")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Could not download", r.stderr)
        self.assertNotIn("carried on", r.stdout)

    def test_a_tarball_without_files_stops(self):
        alone = os.path.join(self.dir, "alone")
        os.makedirs(alone)
        r = self.run_script(alone, f'cat "{self.tarball(with_files=False)}"')
        self.assertEqual(r.returncode, 1)
        self.assertIn("has no setup.sh and files/", r.stderr)
        self.assertNotIn("ran with", r.stdout)

    def test_the_version_is_the_release_and_release_please_keeps_it(self):
        line = re.search(r'(?m)^SETUP_VERSION="v([^"]+)" # x-release-please-version$', TEXT)
        self.assertIsNotNone(line, "release-please updates only an annotated line")
        with open(os.path.join(ROOT, "version.txt")) as f:
            self.assertEqual(line.group(1), f.read().strip())
        with open(os.path.join(ROOT, "release-please-config.json")) as f:
            extra = json.load(f)["packages"]["."]["extra-files"]
        self.assertIn({"type": "generic", "path": "setup.sh"}, extra)


if __name__ == "__main__":
    unittest.main()
