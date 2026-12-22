"""Manual check of the Helper's windows on a real desktop (not part of pytest).

Opens the status window, asks one question from a worker thread, then stops, and prints what a
screen reader's interface (AT-SPI) sees at each step. Run from helper/linux:
    python3 check_windows.py
It makes no sound and sends nothing anywhere. The Stop socket is a temporary one.
"""
import subprocess, sys, tempfile, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def harness(sock):
    sys.path.insert(0, str(HERE))
    from freehand_helper import control
    from freehand_helper.consent import Consent
    from freehand_helper.window import HelperWindow, load_gtk
    Gtk, GLib, _ = load_gtk()

    def activate(app):
        helper = HelperWindow(app, lambda **kw: Consent(log=lambda t: print("LOG", t, flush=True), **kw))
        server = control.ControlServer(helper.consent, helper.text, sock)
        server.start()

        def asker():
            time.sleep(6)
            try:
                helper.consent.require_look("To read the page you have open.")
                print("RESULT yes", flush=True)
            except Exception as refusal:
                print("RESULT", refusal, flush=True)
        threading.Thread(target=asker, daemon=True).start()
        GLib.timeout_add_seconds(26, app.quit)

    app = Gtk.Application(application_id="org.example.freehandcheck")
    app.connect("activate", activate)
    app.run([])


def tree(app_name):
    sys.path.insert(0, str(HERE))
    from freehand_helper.atspi import AtspiDesktop
    from freehand_helper.tree import write_tree
    for w in AtspiDesktop().windows():
        if w.app == app_name:
            print(f"--- window {w.title!r} in_front={w.in_front}")
            print(write_tree(w.root).text)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--harness":
        harness(sys.argv[2])
        sys.exit(0)
    folder = tempfile.mkdtemp(prefix="fhw")
    sock = Path(folder) / "h.sock"
    app = subprocess.Popen([sys.executable, __file__, "--harness", str(sock)], stdout=subprocess.PIPE, text=True)
    try:
        time.sleep(4); print("== 1. window just opened"); tree("python3")
        time.sleep(4); print("== 2. question open"); tree("python3")
        print("== 3. press Stop by the command while the question is open")
        sys.path.insert(0, str(HERE)); from freehand_helper import control
        print("reply:", control.send("stop", sock)); time.sleep(1.5); tree("python3")
        print("== 4. resume by the command"); print("reply:", control.send("resume", sock)); time.sleep(1.5); tree("python3")
    finally:
        app.terminate(); out = app.communicate(timeout=10)[0]; print("== harness said:\n" + out)
        for p in Path(folder).glob("*"): p.unlink()
        Path(folder).rmdir()
