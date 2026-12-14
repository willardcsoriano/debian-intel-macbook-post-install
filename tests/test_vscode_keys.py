"""VS Code's Mac keys: Cmd+Backspace and Cmd+\\ must do what they do in
macOS VS Code, in the terminal and in the editor. keyd can't tell the two
apart (one window), so the chain is keyd -> app.conf -> a local VS Code
extension whose keybindings choose by focus. These tests hold every link of
that chain to what setup.sh writes, and run install_vscode_extension against
a stub `code` that installs the way VS Code does.

    python3 -m unittest discover -s tests -p test_vscode_keys.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
import setup_extract  # noqa: E402
from test_setup_checks import PRELUDE, function  # noqa: E402

AK = types.ModuleType("mac_app_keys")
exec(compile(setup_extract.helper("mac-app-keys"), "mac-app-keys", "exec"), AK.__dict__)

# VS Code's WM_CLASS class, as xprop reports it for VS Code 1.150
VSCODE_CLASS = "com.microsoft.VSCode"
KEYD_TO_VSCODE = {"C": "ctrl", "S": "shift", "A": "alt", "M": "meta"}


def manifest_text():
    return setup_extract.heredoc(r"^read -r -d '' VSCODE_MAC_KEYS << 'VSCODEKEYS'$", "VSCODEKEYS")


def manifest():
    return json.loads(manifest_text())


def bindings(key):
    return [b for b in manifest()["contributes"]["keybindings"] if b["key"] == key]


def vscode_key(keyd_sequence):
    """keyd's M-backspace -> VS Code's meta+backspace."""
    *mods, key = keyd_sequence.split("-")
    return "+".join([KEYD_TO_VSCODE[m] for m in mods] + [key])


def keyd_section(name):
    """{key: action} for one [section] of the default.conf setup.sh writes."""
    found, current = {}, None
    for raw in setup_extract.keyd_config().splitlines():
        line = raw.strip()
        if line.startswith("["):
            current = line
        elif current == f"[{name}]" and "=" in line and not line.startswith("#"):
            key, _, action = line.partition("=")
            found[key.strip()] = action.strip()
    return found


def vscode_app_keys():
    sections, problems = AK.parse_config(setup_extract.app_conf())
    assert not problems, problems
    found = {}
    for line in AK.bindings_for(sections, AK.normalize_class(VSCODE_CLASS)):
        key, _, action = line.partition("=")
        found[key.strip()] = action.strip()
    return found


class Manifest(unittest.TestCase):
    def test_is_a_valid_extension_manifest(self):
        m = manifest()
        for field in ("name", "publisher", "version", "engines"):
            self.assertIn(field, m)
        self.assertRegex(m["version"], r"^\d+\.\d+\.\d+$")
        # VS Code lowercases ids; keep them lowercase so the installed folder
        # name matches what install_vscode_extension looks for
        self.assertEqual(m["publisher"], m["publisher"].lower())
        self.assertEqual(m["name"], m["name"].lower())

    def test_cmd_backspace_in_the_terminal_deletes_to_line_start(self):
        term = [b for b in bindings("meta+backspace") if b["when"] == "terminalFocus"]
        self.assertEqual(len(term), 1)
        self.assertEqual(term[0]["command"], "workbench.action.terminal.sendSequence")
        self.assertEqual(term[0]["args"], {"text": "\x15"})  # Ctrl+U, as macOS VS Code sends

    def test_cmd_backspace_in_the_editor_deletes_all_left(self):
        edit = [b for b in bindings("meta+backspace") if b["command"] == "deleteAllLeft"]
        self.assertEqual(len(edit), 1)
        # Never both at once: the terminal rule must not depend on order
        self.assertIn("!terminalFocus", edit[0]["when"])
        self.assertIn("textInputFocus", edit[0]["when"])

    def test_cmd_backslash_splits_the_terminal_only(self):
        split = bindings("ctrl+\\")
        self.assertEqual(len(split), 1)
        self.assertEqual(split[0]["command"], "workbench.action.terminal.split")
        self.assertEqual(split[0]["when"], "terminalFocus")


class Chain(unittest.TestCase):
    """What keyd sends for each Mac key in VS Code is what the extension binds."""

    def test_cmd_backspace_reaches_the_extension(self):
        sent = vscode_app_keys().get("cmd.backspace")
        self.assertIsNotNone(sent, "no cmd.backspace for VS Code in app.conf")
        self.assertEqual(len(bindings(vscode_key(sent))), 2)

    def test_cmd_backslash_reaches_the_extension_as_ctrl(self):
        # Unbound in the Cmd layer and in app.conf, so the layer's Ctrl applies
        self.assertNotIn("backslash", keyd_section("cmd:C"))
        self.assertNotIn("cmd.backslash", vscode_app_keys())
        self.assertEqual(len(bindings("ctrl+\\")), 1)

    def test_screenshot_keys_are_unchanged(self):
        shots = keyd_section("cmd+shift")
        self.assertEqual(shots["4"], "C-A-s")
        self.assertEqual(shots["5"], "C-A-s")
        self.assertNotIn("cmd+shift.5", vscode_app_keys())

    def test_option_backspace_is_still_word_delete(self):
        # VS Code's terminal turns Ctrl+Backspace into ^W itself
        self.assertEqual(keyd_section("option")["backspace"], "C-backspace")
        self.assertNotIn("option.backspace", vscode_app_keys())

    def test_other_apps_keep_their_cmd_backspace(self):
        self.assertEqual(keyd_section("cmd:C")["backspace"], "macro(S-home delete)")
        sections, _ = AK.parse_config(setup_extract.app_conf())
        term = AK.bindings_for(sections, "xfce4-terminal")
        self.assertIn("cmd.backspace = C-u", term)


# A stand-in for the code CLI: --install-extension unpacks the .vsix the way
# VS Code does, adding __metadata to package.json; --list-extensions prints
# what is installed. FAIL_INSTALL makes the install fail.
CODE_STUB = r'''#!/usr/bin/env python3
import json, os, sys, zipfile
home = os.environ["HOME"]
exts = os.path.join(home, ".vscode", "extensions")
listing = os.path.join(home, "installed")
with open(os.path.join(home, "calls"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
if "--list-extensions" in sys.argv:
    if os.path.exists(listing):
        print(open(listing).read(), end="")
elif "--install-extension" in sys.argv:
    if os.environ.get("FAIL_INSTALL"):
        sys.exit(1)
    vsix = sys.argv[sys.argv.index("--install-extension") + 1]
    with zipfile.ZipFile(vsix) as z:
        m = json.loads(z.read("extension/package.json"))
    ref = "%s.%s@%s" % (m["publisher"], m["name"], m["version"])
    d = os.path.join(exts, ref.replace("@", "-"))
    os.makedirs(d, exist_ok=True)
    m["__metadata"] = {"installedTimestamp": 1, "size": 1}
    with open(os.path.join(d, "package.json"), "w") as f:
        json.dump(m, f, indent="\t")
    with open(os.path.join(home, "vsix-content"), "wb") as f:
        with zipfile.ZipFile(vsix) as z:
            f.write(z.read("extension/package.json"))
    with open(listing, "w") as f:
        f.write(ref + "\n")
'''


class InstallVscodeExtension(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.bin = os.path.join(self.home, "bin")
        os.mkdir(self.bin)
        path = os.path.join(self.bin, "code")
        with open(path, "w") as f:
            f.write(CODE_STUB)
        os.chmod(path, 0o755)
        self.manifest = manifest_text().rstrip("\n")
        m = manifest()
        self.ref = "%s.%s@%s" % (m["publisher"], m["name"], m["version"])
        self.installed = os.path.join(self.home, ".vscode", "extensions",
                                      self.ref.replace("@", "-"), "package.json")

    def install(self, manifest=None, **env):
        script = (PRELUDE + function("install_vscode_extension")
                  + 'ACTUAL_HOME=$HOME\n'
                  + 'install_vscode_extension "$1" label; echo "rc=$? failed=${#FAILED[@]}"')
        r = subprocess.run(["bash", "-c", script, "_", manifest or self.manifest],
                           capture_output=True, text=True, timeout=60,
                           env={**os.environ, "HOME": self.home,
                                "PATH": self.bin + os.pathsep + os.environ["PATH"], **env})
        return r.stdout

    def installs(self):
        path = os.path.join(self.home, "calls")
        if not os.path.exists(path):
            return 0
        with open(path) as f:
            return sum("--install-extension" in line for line in f)

    def test_fresh_install_packs_the_manifest_unchanged(self):
        out = self.install()
        self.assertIn("OK: label", out)
        self.assertIn("rc=0 failed=0", out)
        with open(os.path.join(self.home, "vsix-content")) as f:
            self.assertEqual(json.loads(f.read()), manifest())
        self.assertEqual(self.installs(), 1)

    def test_rerun_with_the_same_manifest_is_a_skip(self):
        self.install()
        out = self.install()
        self.assertIn("SKIP: label", out)
        self.assertIn("rc=1", out)
        self.assertEqual(self.installs(), 1)

    def test_changed_bindings_are_reinstalled(self):
        self.install()
        old = json.loads(self.manifest)
        old["contributes"]["keybindings"].pop()
        with open(self.installed, "w") as f:
            json.dump({**old, "__metadata": {}}, f)
        out = self.install()
        self.assertIn("rc=0", out)
        self.assertEqual(self.installs(), 2)

    def test_listed_but_folder_gone_is_reinstalled(self):
        self.install()
        os.remove(self.installed)
        self.assertIn("rc=0", self.install())

    def test_folder_left_behind_but_not_listed_is_reinstalled(self):
        self.install()
        os.remove(os.path.join(self.home, "installed"))  # uninstalled in VS Code
        self.assertIn("rc=0", self.install())

    def test_failed_install_is_reported(self):
        out = self.install(FAIL_INSTALL="1")
        self.assertIn("FAIL: label", out)
        self.assertIn("rc=2 failed=1", out)

    def test_bad_manifest_fails_without_calling_code(self):
        for bad in ("{not json", '{"name": "x"}', ""):
            with self.subTest(bad=bad):
                out = self.install(manifest=bad or " ")
                self.assertIn("rc=2 failed=1", out)
        self.assertEqual(self.installs(), 0)

    def test_leaves_no_temporary_files(self):
        tmp = os.path.join(self.home, "tmp")
        os.mkdir(tmp)
        self.install(TMPDIR=tmp)
        self.assertEqual(os.listdir(tmp), [])


if __name__ == "__main__":
    unittest.main()
