"""Cmd+Q must never leave a modifier held (#83), and Escape must clear one
that is. Runs mac-quit's key sending and release-modifiers against a real X
server (Xvfb), with keys pressed and released through XTEST the way keyd's
shortcut and the user's fingers interleave with them.

    python3 -m unittest discover -s tests -p test_stuck_modifiers.py

Needs Xvfb, xdotool and python3-xlib (CI installs them).
"""
import os
import re
import subprocess
import sys
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import setup_extract  # noqa: E402

QUIT_SOURCE = setup_extract.heredoc(r"^MAC_QUIT_SCRIPT=\$\(cat << 'MACQUIT'$", "MACQUIT")
RELEASE_SOURCE = setup_extract.heredoc(r"^RELEASE_MODIFIERS_SCRIPT=\$\(cat << 'RELEASEMODS'$", "RELEASEMODS")
QUIT = types.ModuleType("mac_quit")
exec(compile(QUIT_SOURCE, "mac-quit", "exec"), QUIT.__dict__)
WATCHED = ("Super_L", "Shift_L", "Control_L", "Alt_L")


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
        self.mac_quit().send_ctrl_q()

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
        self.mac_quit().send_ctrl_q()
        self.assertEqual(self.held(), [])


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

    def test_installed_through_ensure_file(self):
        self.assertIn('ensure_file "$RELEASE_MODIFIERS" "$RELEASE_MODIFIERS_SCRIPT" ', setup_extract.setup_text())

    def test_mac_quit_never_restores_modifiers(self):
        self.assertNotIn("--clearmodifiers", re.sub(r"(?m)^\s*#.*$", "", QUIT_SOURCE))


if __name__ == "__main__":
    unittest.main()
