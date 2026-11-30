"""Cmd+Q (#83) and the emoji picker (#86) must never leave a modifier held,
and Escape must clear one that is. Runs mac-quit's key sending, the emoji
picker and release-modifiers against a real X server (Xvfb), with keys
pressed and released through XTEST the way keyd's shortcut and the user's
fingers interleave with them.

    python3 -m unittest discover -s tests -p test_stuck_modifiers.py

Needs Xvfb, xdotool and python3-xlib (CI installs them).
"""
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import setup_extract  # noqa: E402

QUIT_SOURCE = setup_extract.helper("mac-quit")
SHORTCUT_SOURCE = setup_extract.helper("mac-shortcut")
RELEASE_SOURCE = setup_extract.helper("release-modifiers")
QUIT = types.ModuleType("mac_quit")
exec(compile(QUIT_SOURCE, "mac-quit", "exec"), QUIT.__dict__)
WATCHED = ("Super_L", "Shift_L", "Control_L", "Alt_L", "ISO_Level3_Shift")


class XServer(unittest.TestCase):
    """A private Xvfb for the whole class. -noreset keeps XTEST presses
    across clients, as on the real desktop."""

    @classmethod
    def setUpClass(cls):
        read, write = os.pipe()
        cls.xvfb = subprocess.Popen(["Xvfb", "-displayfd", str(write), "-noreset", "-nolisten", "tcp",
                                     "-screen", "0", "640x480x24"], pass_fds=(write,),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(write)
        with os.fdopen(read) as f:
            cls.display = ":" + f.readline().strip()
        cls.saved_display = os.environ.get("DISPLAY")
        os.environ["DISPLAY"] = cls.display
        from Xlib import display
        cls.d = display.Display(cls.display)

    @classmethod
    def tearDownClass(cls):
        cls.d.close()
        cls.xvfb.terminate()
        cls.xvfb.wait(timeout=10)
        if cls.saved_display is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = cls.saved_display

    def setUp(self):
        self.addCleanup(self.xdotool, "keyup", *WATCHED, "Super_R", "Shift_R")

    def xdotool(self, *args):
        subprocess.run(["xdotool", *args], check=True, timeout=30,
                       env=dict(os.environ, DISPLAY=self.display))

    def held(self):
        from Xlib import XK
        XK.load_keysym_group("xkb")   # ISO_Level3_Shift (AltGr)
        keymap = self.d.query_keymap()
        return [n for n in WATCHED
                if any(keymap[c // 8] & (1 << (c % 8)) for c, _ in self.d.keysym_to_keycodes(XK.string_to_keysym(n)))]

    def focused_window(self):
        """A window that has the focus and records the keys it gets."""
        from Xlib import X
        screen = self.d.screen()
        w = screen.root.create_window(0, 0, 100, 100, 0, screen.root_depth,
                                      event_mask=X.KeyPressMask | X.StructureNotifyMask)
        w.map()
        while self.d.next_event().type != X.MapNotify:
            pass
        w.set_input_focus(X.RevertToParent, X.CurrentTime)
        self.d.sync()
        self.addCleanup(w.destroy)
        return w

    def key_presses(self):
        from Xlib import X
        presses, deadline = [], time.monotonic() + 1
        while time.monotonic() < deadline:
            while self.d.pending_events():
                e = self.d.next_event()
                if e.type == X.KeyPress:
                    presses.append((self.d.keycode_to_keysym(e.detail, 0), e.state))
            time.sleep(0.02)
        return presses


class TheHazard(XServer):
    def test_clearmodifiers_restores_a_released_shortcut(self):
        # The instrument: what mac-quit used to run, with Cmd+Q let go while
        # it ran, leaves Super and Shift held. If this ever stops holding,
        # the test below proves nothing.
        self.xdotool("keydown", "Super_L", "Shift_L")
        old = subprocess.Popen(["xdotool", "key", "--clearmodifiers", "--delay", "400", "ctrl+q"],
                               env=dict(os.environ, DISPLAY=self.display))
        time.sleep(0.15)
        self.xdotool("keyup", "Super_L", "Shift_L")
        old.wait(timeout=30)
        self.assertEqual(self.held(), ["Super_L", "Shift_L"])


class MacQuitTypesCtrlQ(XServer):
    def ctrl_q_while_releasing(self, release_after):
        self.xdotool("keydown", "Super_L", "Shift_L")
        if release_after is not None:
            threading.Timer(release_after, self.xdotool, ("keyup", "Super_L", "Shift_L")).start()
        self.assertTrue(self.mac_quit().send_ctrl_q(None))

    def mac_quit(self):
        x = QUIT.X()
        self.addCleanup(x.d.close)
        return x

    def test_shortcut_let_go_meanwhile_leaves_nothing_held(self):
        self.focused_window()
        self.ctrl_q_while_releasing(0.15)
        time.sleep(0.3)
        self.assertEqual(self.held(), [])
        from Xlib import X, XK
        presses = self.key_presses()
        self.assertIn((XK.string_to_keysym("q"), X.ControlMask), presses,
                      "the app gets Ctrl+Q with no Super or Shift")

    def test_keys_never_coming_up_adds_no_press_of_its_own(self):
        start = time.monotonic()
        self.ctrl_q_while_releasing(None)
        self.assertLess(time.monotonic() - start, QUIT.KEYS_UP_WAIT + 1, "it gives up waiting")
        self.xdotool("keyup", "Super_L", "Shift_L")   # the user lets go late
        self.assertEqual(self.held(), [])

    def test_ctrl_is_released_too(self):
        self.mac_quit().send_ctrl_q(None)
        self.assertEqual(self.held(), [])

    def test_focus_moved_meanwhile_types_nothing(self):
        self.focused_window()
        x = self.mac_quit()
        root = self.d.screen().root
        root.change_property(self.d.intern_atom("_NET_ACTIVE_WINDOW"), self.d.intern_atom("WINDOW"), 32, [0x123])
        self.d.sync()
        self.addCleanup(lambda: (root.delete_property(self.d.intern_atom("_NET_ACTIVE_WINDOW")), self.d.sync()))
        self.assertFalse(x.send_ctrl_q(0x456))
        self.assertEqual(self.key_presses(), [])

    def test_no_keycode_for_ctrl_types_nothing(self):
        self.focused_window()
        x = self.mac_quit()
        x.d.keysym_to_keycode = lambda keysym: 0
        self.assertFalse(x.send_ctrl_q(None))
        self.assertEqual(self.key_presses(), [])


class EmojiPicker(XServer):
    """mac-shortcut emoji with the real xdotool. rofi and xclip are stubs:
    rofi picks at once, xclip keeps what it was given."""

    CHORD = ("Super_L", "Shift_L", "Control_L", "Alt_L", "ISO_Level3_Shift")

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.copied = os.path.join(self.dir, "copied")
        for name, body in (("rofi", "cat > /dev/null; echo '😀 grinning face'"),
                           ("xclip", f"cat > '{self.copied}'")):
            path = os.path.join(self.dir, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"#!/bin/sh\n{body}\n")
            os.chmod(path, 0o755)

    def start(self):
        env = dict(os.environ, DISPLAY=self.display, PATH=self.dir + ":" + os.environ["PATH"])
        p = subprocess.Popen([sys.executable, "-c", SHORTCUT_SOURCE, "emoji"], env=env,
                             stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stderr.close()))
        return p

    def wait_until_copied(self):
        deadline = time.monotonic() + 10
        while not (os.path.exists(self.copied) and os.path.getsize(self.copied)):
            self.assertLess(time.monotonic(), deadline, "the emoji was never copied")
            time.sleep(0.01)
        with open(self.copied, encoding="utf-8") as f:
            self.assertEqual(f.read(), "😀")

    def test_the_old_command_leaves_a_released_modifier_held(self):
        # The instrument, as in TheHazard: what the picker used to run.
        self.xdotool("keydown", "Super_L")
        old = subprocess.Popen(["xdotool", "type", "--clearmodifiers", "--delay", "800", "--", "😀"],
                               env=dict(os.environ, DISPLAY=self.display))
        time.sleep(0.15)
        self.xdotool("keyup", "Super_L")
        old.wait(timeout=30)
        self.assertEqual(self.held(), ["Super_L"])

    def test_each_modifier_let_go_meanwhile_leaves_nothing_held(self):
        self.focused_window()
        for keys in [(k,) for k in self.CHORD] + [self.CHORD]:
            with self.subTest(keys=keys):
                if os.path.exists(self.copied):
                    os.remove(self.copied)
                self.xdotool("keydown", *keys)
                self.key_presses()   # drop the modifiers' own presses
                p = self.start()
                self.wait_until_copied()
                time.sleep(0.2)
                self.xdotool("keyup", *keys)
                _, err = p.communicate(timeout=30)
                self.assertEqual((p.returncode, err), (0, ""))
                self.assertEqual([state for _, state in self.key_presses()], [0],
                                 "one key, typed with no modifier")
                self.assertEqual(self.held(), [])

    def test_a_modifier_that_stays_down_types_nothing(self):
        self.focused_window()
        self.xdotool("keydown", "Control_L")
        self.key_presses()
        p = self.start()
        _, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 1)
        self.assertIn("clipboard", err)
        self.wait_until_copied()
        self.assertEqual(self.key_presses(), [])
        self.xdotool("keyup", "Control_L")
        self.assertEqual(self.held(), [])


class RealAdapter(XServer):
    """mac-quit's X adapter against windows a separate process owns."""

    CHILD = r"""
import sys, time
from Xlib import display, X
d = display.Display()
root = d.screen().root
parent = d.create_resource_object("window", int(sys.argv[1])) if len(sys.argv) > 1 else root
w = parent.create_window(0, 0, 10, 10, 0, d.screen().root_depth)
w.set_wm_class("app", "App")
w.change_property(d.intern_atom("_NET_WM_WINDOW_TYPE"), d.intern_atom("ATOM"), 32,
                  [d.intern_atom("_NET_WM_WINDOW_TYPE_NORMAL")])
d.sync()
print(w.id, flush=True)
time.sleep(60)
"""

    def child_window(self, *args):
        p = subprocess.Popen([sys.executable, "-c", self.CHILD, *args], stdout=subprocess.PIPE, text=True,
                             env=dict(os.environ, DISPLAY=self.display))
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p, int(p.stdout.readline())

    def client_list(self, *ids):
        root = self.d.screen().root
        atom = self.d.intern_atom("_NET_CLIENT_LIST")
        root.change_property(atom, self.d.intern_atom("WINDOW"), 32, list(ids))
        self.d.sync()
        self.addCleanup(lambda: (root.delete_property(atom), self.d.sync()))

    def test_owner_class_and_windows_come_from_the_x_server(self):
        p, wid = self.child_window()
        other, other_wid = self.child_window()
        self.client_list(wid, other_wid)
        x = QUIT.X(self.display)
        self.addCleanup(x.d.close)
        self.assertEqual(x.owner_pid(wid), p.pid)
        self.assertEqual(x.wm_class(wid), ("app", "App"))
        self.assertEqual(x.window_type(wid), "_NET_WM_WINDOW_TYPE_NORMAL")
        self.assertEqual(x.windows_of(p.pid), [wid])
        self.assertEqual(x.windows_of(p.pid, ("app", "App")), [wid])
        self.assertEqual(x.windows_of(p.pid, ("other", "Other")), [])

    def test_an_icon_docked_in_the_xembed_tray_counts(self):
        from Xlib import X
        screen = self.d.screen()
        tray = screen.root.create_window(0, 0, 50, 50, 0, screen.root_depth)
        tray.set_selection_owner(self.d.intern_atom("_NET_SYSTEM_TRAY_S0"), X.CurrentTime)
        self.d.sync()
        self.addCleanup(tray.destroy)
        docked, _ = self.child_window(str(tray.id))
        loose, _ = self.child_window()
        x = QUIT.X(self.display)
        self.addCleanup(x.d.close)
        self.assertTrue(x.has_tray_icon(docked.pid))
        self.assertEqual(QUIT.sni_pids() & {loose.pid}, set())
        self.assertFalse(x.has_tray_icon(loose.pid))


class ReleaseModifiers(XServer):
    def run_release(self):
        r = subprocess.run([sys.executable, "-c", RELEASE_SOURCE], capture_output=True, text=True,
                           timeout=30, env=dict(os.environ, DISPLAY=self.display))
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_clears_a_stuck_super_and_shift(self):
        self.xdotool("keydown", "Super_L", "Shift_L", "Alt_L")
        self.assertEqual(self.held(), ["Super_L", "Shift_L", "Alt_L"])
        self.run_release()
        self.assertEqual(self.held(), [])

    def test_clears_a_stuck_altgr(self):
        self.xdotool("keydown", "ISO_Level3_Shift")
        self.assertEqual(self.held(), ["ISO_Level3_Shift"])
        self.run_release()
        self.assertEqual(self.held(), [])

    def test_nothing_held_is_fine(self):
        self.run_release()
        self.assertEqual(self.held(), [])


class EscapeReachesIt(unittest.TestCase):
    def test_escape_with_super_stuck_runs_release_modifiers(self):
        text = setup_extract.setup_text()
        loop = re.search(r"for combo in ([^;]+); do\n\s+xfconf_set [^\n]*-s \"\$RELEASE_MODIFIERS\"", text)
        self.assertIsNotNone(loop)
        combos = re.findall(r"'([^']+)'", loop.group(1))
        for combo in ("<Super>Escape", "<Super><Shift>Escape", "<Super><Alt>Escape"):
            self.assertIn(combo, combos)

    def test_keyd_leaves_plain_escape_alone(self):
        section = None
        for line in setup_extract.keyd_config().split("\n"):
            if line.startswith("["):
                section = line.strip("[]").split(":")[0]
            elif section == "main":
                self.assertNotEqual(line.split("=")[0].strip(), "escape")

    def test_installed_through_install_helper(self):
        text = setup_extract.setup_text()
        self.assertIn('RELEASE_MODIFIERS="/usr/local/bin/release-modifiers"', text)
        self.assertIn('install_helper "$RELEASE_MODIFIERS" ', text)

    def test_mac_quit_never_restores_modifiers(self):
        self.assertNotIn("--clearmodifiers", re.sub(r"(?m)^\s*#.*$", "", QUIT_SOURCE))


if __name__ == "__main__":
    unittest.main()
