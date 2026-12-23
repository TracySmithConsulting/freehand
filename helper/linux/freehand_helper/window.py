"""The Helper's own windows: a status window with Stop and Resume, and the question.

Drawn and approved before building (sheet UI-HELPER-001, window A and dialog B). GTK 4 through
PyGObject, with the desktop theme owning colour, corners, title bar and font, so the windows
follow the person's own settings, including high contrast and large text.

What the screen reader hears is the point of the design:
- The status window opens with focus on Stop. The status line is a label that wraps and is never
  cut short. Stop and Resume are real buttons; the one that does not apply is disabled, so the
  screen reader says it is unavailable.
- The question is modal and takes focus at once. Focus starts on "No", so a stray Enter refuses.
  Escape is also No. Only this dialog can say yes.
- Stopping while a question is open closes it, and a late yes would not count anyway.

`gi` is imported inside the functions, so this file imports on a computer without GTK.
"""
from __future__ import annotations

import threading
from typing import Callable

from .consent import Consent, split_question

TITLE = "FreeHand Helper"
YES, NO = "Yes, let it look", "No"
WINDOW_PADDING, STACK_GAP, BUTTON_GAP, BUTTON_HEIGHT = 16, 12, 8, 36  # S1, S3, S4, H3 on the sheet
WINDOW_WIDTH = 420  # W1


def name_new_windows(before, after, parent, name: str) -> int:
    """Give a name to the windows that opened on top of `parent` since `before` was taken.

    Gtk.AlertDialog makes its window itself and offers no way to name it, so a screen reader
    announced the question as a dialog with no name. Its window is new, and stands on top of
    the Helper's window; its title is the name a screen reader reads. Returns how many were named.
    """
    known = [id(w) for w in before]
    named = 0
    for window in after:
        if id(window) not in known and window.get_transient_for() is parent:
            window.set_title(name)
            named += 1
    return named


class GtkUnavailable(Exception):
    """GTK 4 or PyGObject is not installed. The message says what to install."""


def load_gtk():
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gio, GLib, Gtk
    except (ImportError, ValueError) as error:
        raise GtkUnavailable("The Helper's window needs GTK 4. On Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0") from error
    return Gtk, GLib, Gio


class HelperWindow:
    """The status window. Build it on the GTK main thread; `ask` may be called from any other."""

    def __init__(self, app, consent_factory: Callable[..., Consent], paired: bool = True, connection: Callable[[], str] = lambda: ""):
        self.Gtk, self.GLib, self.Gio = load_gtk()
        Gtk = self.Gtk
        self.paired, self.connection = paired, connection
        self.consent = consent_factory(ask=self.ask, on_change=self.changed)
        self._question = None  # Cancellable of the question on the screen
        self._question_stops = 0  # the Stop count when that question was shown

        self.window = Gtk.ApplicationWindow(application=app, title=TITLE)
        self.window.set_default_size(WINDOW_WIDTH, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=STACK_GAP)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(WINDOW_PADDING)
        self.status = Gtk.Label(wrap=True, xalign=0, selectable=False)
        self.stop_button = Gtk.Button(label="Stop")
        self.resume_button = Gtk.Button(label="Resume")
        for button in (self.stop_button, self.resume_button):
            button.set_size_request(-1, BUTTON_HEIGHT)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=BUTTON_GAP)
        row.append(self.stop_button)
        row.append(self.resume_button)
        box.append(self.status)
        box.append(row)
        self.window.set_child(box)
        self.stop_button.connect("clicked", lambda _b: self.consent.stop("You pressed the Stop button."))
        self.resume_button.connect("clicked", lambda _b: self.consent.resume())
        self.refresh()
        self.window.present()
        self.stop_button.grab_focus()

    # --- what the person sees -------------------------------------------

    def text(self) -> str:
        return self.consent.status(self.paired, self.connection())

    def refresh(self) -> None:
        stopped = self.consent.stopped
        self.status.set_label(self.text())
        self.stop_button.set_sensitive(self.paired and not stopped)
        self.resume_button.set_sensitive(self.paired and stopped)
        self.window.set_title(TITLE + (" - helping" if self.consent.allowed else ""))

    def changed(self) -> None:
        """Called from any thread when permission changes."""
        self.GLib.idle_add(self._changed_on_main)

    def _changed_on_main(self) -> bool:
        self.refresh()
        if self._question is not None and self.consent.stops != self._question_stops:
            self._question.cancel()  # every Stop closes the open question, even if Resume has come since
        if self.consent.stopped:
            self.resume_button.grab_focus()
        elif self.window.get_focus() is None or not self.stop_button.get_sensitive():
            self.stop_button.grab_focus()
        return False

    # --- the question ----------------------------------------------------

    def ask(self, question: str) -> bool:
        """Show the question and wait for the answer. Call from a worker thread, never the main one."""
        answer: dict[str, bool] = {}
        done = threading.Event()

        def show() -> bool:
            Gtk, Gio = self.Gtk, self.Gio
            heading, detail = split_question(question)
            dialog = Gtk.AlertDialog()
            dialog.set_message(heading)
            dialog.set_detail(detail)
            dialog.set_buttons([NO, YES])
            dialog.set_default_button(0)  # focus starts on No
            dialog.set_cancel_button(0)  # Escape is No
            dialog.set_modal(True)
            self._question = Gio.Cancellable()
            self._question_stops = self.consent.stops
            if self.consent.stopped:  # stopped between the request and the dialog: do not show it
                self._question.cancel()

            def finished(source, result):
                self._question = None
                try:
                    answer["yes"] = source.choose_finish(result) == 1
                except self.GLib.Error:
                    answer["yes"] = False  # closed, cancelled or dismissed
                done.set()

            before = list(Gtk.Window.get_toplevels())
            dialog.choose(self.window, self._question, finished)
            name_new_windows(before, list(Gtk.Window.get_toplevels()), self.window, heading)
            return False

        self.GLib.idle_add(show)
        while not done.wait(0.1):
            if self.consent.closed:  # closing: the question is answered No (the dialog goes with the window)
                return False
        return answer.get("yes", False)


def run(store=None) -> int:
    """Open the status window and the Stop command, connect to FreeHand, and run until the window is closed."""
    from . import about, control
    from .connection import Connection, answer, missing_library
    from .settings import Store

    if missing_library():
        print(missing_library())
        return 1

    Gtk, GLib, _ = load_gtk()
    store = store or Store()
    settings, token = store.load(), store.token()
    holder: dict = {}

    def desktop():
        if "desktop" not in holder:
            from .atspi import AtspiDesktop
            holder["desktop"] = AtspiDesktop()
        return holder["desktop"]

    def make_consent(ask, on_change):
        def changed():
            on_change()
            if "connection" in holder:
                holder["connection"].changed()  # Stop closes the connection; Resume opens it again
        return Consent(ask=ask, on_change=changed, log=print)

    def activate(app):
        if "helper" in holder:
            holder["helper"].window.present()
            return
        connection_state = lambda: holder["connection"].state if "connection" in holder else ""
        helper = HelperWindow(app, make_consent, settings.paired and bool(token), connection_state)
        server = control.ControlServer(helper.consent, helper.text)
        try:
            server.start()
        except control.ControlUnavailable as problem:
            print(problem)
            app.quit()
            return
        holder.update(helper=helper, server=server)
        if not helper.paired:
            return

        def handle(message):
            return answer(message, helper.consent, desktop, about.about, log=print)

        def on_state(text):
            print(text)
            helper.changed()

        def removed():
            store.forget()
            helper.paired = False
            print("FreeHand no longer knows this computer (it was removed there). Pair it again.")
            helper.changed()

        connection = Connection(settings.server, token, helper.consent, handle, on_state, removed)
        holder["connection"] = connection
        connection.start()

    def shutdown(_app):
        if "helper" in holder:
            holder["helper"].consent.close()  # any open question is answered No
        if "connection" in holder:
            holder["connection"].close()
        if "server" in holder:
            holder["server"].close()

    app = Gtk.Application(application_id="org.freehand.Helper")
    app.connect("activate", activate)
    app.connect("shutdown", shutdown)
    return app.run([])


if __name__ == "__main__":
    raise SystemExit(run())
