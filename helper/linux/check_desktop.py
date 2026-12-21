"""Check the Helper's reader against the real desktop. Run by hand:

    python3 helper/linux/check_desktop.py            # list windows, read the one in front
    python3 helper/linux/check_desktop.py "Notes"    # read the window with "Notes" in its title

Nothing is sent anywhere. It prints what the Helper would answer to `windows`
and `look`, how long it took, and any role AT-SPI has that the role table does
not know (a sign the table needs a line).
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from freehand_helper.atspi import AtspiDesktop  # noqa: E402
from freehand_helper.desktop import Refusal  # noqa: E402
from freehand_helper.look import list_windows, look  # noqa: E402
from freehand_helper.roles import _WINDOWS_WORD  # noqa: E402


def main() -> int:
    try:
        desktop = AtspiDesktop()
        started = time.monotonic()
        print("windows:", json.dumps(list_windows(desktop), indent=2))
        answer = look(desktop, sys.argv[1] if len(sys.argv) > 1 else "")
    except Refusal as refusal:
        print("Refused:", refusal)
        return 1
    seconds = time.monotonic() - started
    print(f'\nlook: "{answer["window"]}" ({answer["app"]})\n{answer["tree"]}')
    if "note" in answer:
        print("note:", answer["note"])
    print(f"{answer['tree'].count(chr(10))} lines in {seconds:.1f} seconds")
    unknown = {w.root.role for w in desktop.windows()} - set(_WINDOWS_WORD)
    print("window roles missing from the table:", sorted(unknown) or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
