"""What a brand-new FreeHand starts with (Dec 2026): its scribble pad had
examples in it, and the sweep made a real to-do of one, "Task to remember"."""
import cli
import server
from core import scheduler


def test_a_new_pad_makes_no_tasks_or_notes(tmp_path, monkeypatch):
    pad = tmp_path / "00_Scribble.md"
    monkeypatch.setattr(scheduler, "SCRIBBLE_PATH", pad)
    monkeypatch.setattr(scheduler, "SWEEP_STATE_PATH", tmp_path / ".sweep_state.json")
    pad.write_text(scheduler.NEW_PAD)
    swept = scheduler.process_scribble()
    assert not any(swept.values()), swept
    assert pad.read_text() == scheduler.NEW_PAD


def test_both_ways_of_starting_use_it():
    import inspect
    for start in (cli._initialize_workspace, server.startup_event):
        source = inspect.getsource(start)
        assert "write_text(NEW_PAD)" in source and "- [ ]" not in source


def test_the_page_speaks_of_freehand_not_an_agent():
    page = (server.Path(server.__file__).parent / "freehand/static/index.html").read_text(encoding="utf-8")
    assert "showStatus('FreeHand has answered.', 'success')" in page
    assert "Agent responded" not in page


def test_the_menu_triangle_is_not_read_out():
    page = (server.Path(server.__file__).parent / "freehand/static/index.html").read_text(encoding="utf-8")
    for triangle in ("25BE", "25B4"):
        plain, silent = f'content: "\\{triangle}";', f'content: "\\{triangle}" / "";'
        assert 0 < page.index(plain) < page.index(silent)  # the last one a browser knows wins
