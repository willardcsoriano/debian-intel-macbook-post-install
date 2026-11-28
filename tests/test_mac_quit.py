"""mac-quit, the helper behind Cmd+Q: how it escalates from Ctrl+Q to closing
the windows to SIGTERM against apps that behave in each way, that it never
signals what it must not, and that the key keyd emits is the one XFCE binds
to it.

    python3 -m unittest discover -s tests -p test_mac_quit.py
"""
import os
import re
import subprocess
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import setup_extract  # noqa: E402
from test_mac_hide import xfce_key  # noqa: E402

SOURCE = setup_extract.heredoc(r"^MAC_QUIT_SCRIPT=\$\(cat << 'MACQUIT'$", "MACQUIT")
QUIT = types.ModuleType("mac_quit")
exec(compile(SOURCE, "mac-quit", "exec"), QUIT.__dict__)

NORMAL, DIALOG = "_NET_WM_WINDOW_TYPE_NORMAL", "_NET_WM_WINDOW_TYPE_DIALOG"
NOTIFICATION, DESKTOP = "_NET_WM_WINDOW_TYPE_NOTIFICATION", "_NET_WM_WINDOW_TYPE_DESKTOP"


class FakeApp:
    """One app (pid 500) with windows, behaving as told on Ctrl+Q and close.

    on_ctrl_q: "ignore", "quit", "confirm" (opens a dialog)
    on_close:  "exit", "tray" (hides, keeps running), "ask" (a save dialog)
    """

    PID = 500

    def __init__(self, on_ctrl_q, on_close, windows=(1, 2), front=1, front_type=NORMAL, pid=PID):
        self.on_ctrl_q, self.on_close = on_ctrl_q, on_close
        self.windows = {w: NORMAL for w in windows}
        self.windows[front] = front_type
        self.front, self.pid = front, pid
        self.running, self.events, self.now = True, [], 0.0
        self.terminated = []

    # the X adapter's interface
    def active_window(self):
        return self.front

    def window_type(self, wid):
        return self.windows.get(wid)

    def owner_pid(self, wid):
        return self.pid

    def windows_of(self, pid):
        return [w for w, t in self.windows.items() if t in QUIT.SHOWN_TYPES] if self.running else []

    def send_ctrl_q(self):
        self.events.append("ctrl+q")
        if self.on_ctrl_q == "quit":
            self.running = False
        elif self.on_ctrl_q == "confirm":
            self.windows[99] = DIALOG

    def close(self, wid):
        self.events.append(f"close {wid}")
        if self.on_close == "ask":
            self.windows[98] = DIALOG
            return
        self.windows.pop(wid, None)
        if not any(t in QUIT.SHOWN_TYPES for t in self.windows.values()) and self.on_close == "exit":
            self.running = False

    def alive(self, pid):
        return self.running

    # a clock the loops advance
    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def run(self):
        terminate = QUIT.quit_front_app.__globals__["terminate"]
        QUIT.quit_front_app.__globals__["terminate"] = lambda pid: self.terminated.append(pid) or True
        try:
            return QUIT.quit_front_app(self, clock=self.clock, sleep=self.sleep)
        finally:
            QUIT.quit_front_app.__globals__["terminate"] = terminate


class Escalation(unittest.TestCase):
    def test_an_app_that_quits_on_ctrl_q_gets_nothing_else(self):
        app = FakeApp("quit", "exit")
        self.assertEqual(app.run(), "quit")
        self.assertEqual((app.events, app.terminated), (["ctrl+q"], []))

    def test_an_app_without_ctrl_q_has_its_windows_closed(self):
        app = FakeApp("ignore", "exit")
        self.assertEqual(app.run(), "closed")
        self.assertEqual(sorted(app.events), ["close 1", "close 2", "ctrl+q"])
        self.assertEqual(app.terminated, [])

    def test_a_tray_app_is_asked_to_exit(self):
        app = FakeApp("ignore", "tray")
        self.assertEqual(app.run(), "terminated")
        self.assertEqual(app.terminated, [FakeApp.PID])

    def test_a_save_prompt_stops_it(self):
        app = FakeApp("ignore", "ask")
        self.assertEqual(app.run(), "left open")
        self.assertEqual(app.terminated, [])

    def test_a_confirm_dialog_on_ctrl_q_is_left_to_the_user(self):
        app = FakeApp("confirm", "tray")
        self.assertEqual(app.run(), "app answered")
        self.assertEqual((app.events, app.terminated), (["ctrl+q"], []))

    def test_a_notification_is_not_the_app_answering(self):
        app = FakeApp("ignore", "tray")
        original = app.send_ctrl_q

        def ctrl_q_and_a_notification():
            original()
            app.windows[97] = NOTIFICATION
        app.send_ctrl_q = ctrl_q_and_a_notification
        self.assertEqual(app.run(), "terminated")

    def test_the_desktop_in_front_does_nothing(self):
        app = FakeApp("ignore", "tray", front_type=DESKTOP)
        self.assertEqual(app.run(), "nothing")
        self.assertEqual((app.events, app.terminated), ([], []))

    def test_no_front_window_does_nothing(self):
        app = FakeApp("ignore", "tray")
        app.front = None
        self.assertEqual(app.run(), "nothing")
        self.assertEqual(app.events, [])

    def test_an_unknown_owner_gets_ctrl_q_only(self):
        app = FakeApp("ignore", "tray", pid=None)
        self.assertEqual(app.run(), "ctrl-q only")
        self.assertEqual((app.events, app.terminated), (["ctrl+q"], []))

    def test_it_waits_before_escalating(self):
        app = FakeApp("ignore", "tray")
        app.run()
        self.assertGreaterEqual(app.now, QUIT.CTRL_Q_WAIT + QUIT.TRAY_GRACE)


class RealProcesses(unittest.TestCase):
    """alive() and terminate() against real processes."""

    def spawn(self):
        p = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def test_terminate_ends_a_process_of_this_user(self):
        p = self.spawn()
        self.assertTrue(QUIT.alive(p.pid))
        self.assertTrue(QUIT.terminate(p.pid))
        self.assertEqual(p.wait(timeout=10), -15)

    def test_a_zombie_is_not_alive(self):
        p = subprocess.Popen(["true"])
        deadline = time.monotonic() + 10
        while QUIT.alive(p.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(QUIT.alive(p.pid))   # exited, not yet reaped
        p.wait()

    def test_never_signals_init_itself_or_a_missing_pid(self):
        self.assertFalse(QUIT.terminate(1))
        self.assertFalse(QUIT.terminate(0))
        self.assertFalse(QUIT.terminate(os.getpid()))
        self.assertFalse(QUIT.terminate(2 ** 22 + 1))   # above pid_max's ceiling

    @unittest.skipIf(os.getuid() == 0, "root owns every process")
    def test_never_signals_another_users_process(self):
        other = next(int(d) for d in os.listdir("/proc")
                     if d.isdigit() and int(d) > 1 and os.stat(f"/proc/{d}").st_uid != os.getuid())
        self.assertFalse(QUIT.terminate(other))
        self.assertTrue(QUIT.alive(other))


class Script(unittest.TestCase):
    def test_bad_usage(self):
        r = subprocess.run([sys.executable, "-c", SOURCE, "--all"], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)

    def test_installed_through_ensure_file(self):
        text = setup_extract.setup_text()
        self.assertIn('ensure_file "$MAC_QUIT" "$MAC_QUIT_SCRIPT" ', text)
        self.assertNotIn('tee "$MAC_QUIT"', text)


class KeysReachTheHelper(unittest.TestCase):
    def test_cmd_q_runs_mac_quit(self):
        conf = setup_extract.keyd_config()
        section, emitted = None, None
        for line in conf.split("\n"):
            if line.startswith("["):
                section = line.strip("[]").split(":")[0]
            elif section == "cmd" and line.split("=")[0].strip() == "q":
                emitted = line.split("=", 1)[1].strip()
        self.assertIsNotNone(emitted, "[cmd] has no q")
        bound = dict(re.findall(r"-p '/commands/custom/([^']+)' -s \"(\$MAC_QUIT)\"", setup_extract.setup_text()))
        self.assertEqual(bound.get(xfce_key(emitted)), "$MAC_QUIT")

    def test_the_terminal_keeps_its_own_close(self):
        self.assertIn("cmd.q = C-S-q", setup_extract.app_conf())


if __name__ == "__main__":
    unittest.main()
