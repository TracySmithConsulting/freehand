"""The FreeHand app's setup screens and tray menu (helper/windows/Setup.cs,
FreeHandHelper.cs). These checks read the code, so they run anywhere; on
Windows, --selftest-setup builds every screen and reports its words,
buttons and first focus without changing anything."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
SETUP = (ROOT / "helper" / "windows" / "Setup.cs").read_text(encoding="utf-8")
APP = (ROOT / "helper" / "windows" / "FreeHandHelper.cs").read_text(encoding="utf-8")
BUILD = (ROOT / "helper" / "windows" / "build.cmd").read_text(encoding="utf-8")


def test_the_screens_are_built_into_the_app():
    assert '"%~dp0Setup.cs"' in BUILD


def test_people_already_using_the_helper_see_no_setup():
    # A paired Helper (with a FreeHand elsewhere) carries on exactly as before.
    start = APP[APP.index("bool background = Array.IndexOf"):APP.index("Application.Run(new MainForm(background))")]
    assert 'if (settings.Mode.Length == 0 && settings.Paired) { settings.Mode = "server"; settings.Save(); }' in start
    assert start.index('settings.Mode = "server"') < start.index("new SetupForm(settings)")


def test_hosted_freehand_needs_only_the_helper():
    assert "Somewhere else: FreeHand already runs on a server, or was set up another way" in SETUP
    assert 'settings.Mode = "server"' in SETUP


def test_each_screen_is_read_out_by_its_heading():
    assert "AccessibleName = heading" in SETUP
    assert 'Text = "Set up FreeHand: " + heading' in SETUP
    assert SETUP.count("words.Focus();") >= 5


def test_progress_is_read_out_step_by_step():
    assert "steps.SelectedIndex = steps.Items.Count - 1" in SETUP


def test_the_main_button_comes_first_when_tabbing():
    assert "TabIndex = main ? 0 : 10 + buttons.Controls.Count" in SETUP


def test_switching_wsl_on_carries_on_after_the_restart():
    assert r'@"Software\Microsoft\Windows\CurrentVersion\RunOnce"' in SETUP and '" --setup"' in SETUP
    assert "Restart later" in SETUP  # never forced


def test_it_starts_with_windows_in_the_background_and_can_be_switched_off():
    assert r'@"Software\Microsoft\Windows\CurrentVersion\Run"' in SETUP and '" --background"' in SETUP
    assert 'key.DeleteValue("FreeHand", false)' in SETUP
    assert "Start FreeHand when Windows starts" in SETUP


def test_the_store_version_needs_no_special_permission():
    # Microsoft turned down unvirtualizedResources, so what the Store version
    # writes in AppData and the registry is private to it: WSL can't see it.
    from xml.etree import ElementTree
    manifest = ElementTree.parse(ROOT / "helper" / "windows" / "msix" / "AppxManifest.xml").getroot()
    asked = [e.get("Name") for e in manifest.iter() if e.tag.endswith("}Capability")]
    assert asked == ["runFullTrust"]
    task = next(e for e in manifest.iter() if e.tag.endswith("}StartupTask"))
    assert task.get("Enabled") == "false"  # not before FreeHand is installed
    store = (ROOT / "helper" / "windows" / "Store.cs").read_text(encoding="utf-8")
    assert f'TaskId = "{task.get("TaskId")}"' in store
    engine = (ROOT / "helper" / "windows" / "Engine.cs").read_text(encoding="utf-8")
    assert 'SpecialFolder.UserProfile), "FreeHand App")' in engine
    # The app people download stays where it was.
    assert 'SpecialFolder.LocalApplicationData), "FreeHand")' in engine


def test_the_start_with_windows_box_says_what_is_true():
    # Installing the Store app again found FreeHand already there and showed
    # the box ticked, though nothing had switched it on.
    assert "Checked = PreviewOnly || StartWithWindows(true)" in SETUP


def test_the_store_version_comes_back_after_an_update():
    assert "Store.ComeBackAfterAnUpdate();" in APP


def test_every_registry_write_leaves_the_store_version_out():
    for text in (SETUP, (ROOT / "helper" / "windows" / "Engine.cs").read_text(encoding="utf-8")):
        for before in text.split("Registry.CurrentUser.CreateSubKey(")[:-1]:
            assert "Store.Packaged" in before[-700:]


def test_started_hidden_by_windows_it_still_starts_freehand():
    # A hidden window never gets its Load event, so the app used to sit by
    # the clock after a restart without starting FreeHand.
    hidden = APP[APP.index("if (startHidden && !IsHandleCreated)"):APP.index("public MainForm(bool background")]
    assert "BeginInvoke((Action)StartOnce);" in hidden
    assert "Load += delegate { StartOnce();" in APP
    once = APP[APP.index("void StartOnce()"):APP.index("void Startup()")]
    assert "if (started) return;" in once and "Startup();" in once


def test_the_tray_menu_runs_freehand_on_this_computer():
    for item in ("Open FreeHand", "Update FreeHand", "Turn FreeHand off", "Turn FreeHand on", "Uninstall FreeHand"):
        assert f'menu.Items.Add("{item}"' in APP, item
    startup = APP[APP.index("void Startup()"):]
    assert startup.index('if (settings.Mode == "local")') < startup.index("TurnOnLocal();") < startup.index("RegisterHotKey")


def test_uninstalling_asks_about_keeping_the_data():
    part = APP[APP.index("void UninstallLocal()"):]
    assert "MessageBoxButtons.YesNoCancel" in part and "Keep your FreeHand data" in part
    assert "Engine.Uninstall(keep)" in part


def test_messages_from_the_tray_come_to_the_front():
    assert "TopMost = true" in APP and "static DialogResult OnTop(" in APP


def test_the_preview_changes_nothing():
    done = SETUP[SETUP.index("void Done(string first)"):]
    assert done.index("if (!PreviewOnly)") < done.index("settings.Save()")
    assert "if (PreviewOnly || StartWithWindows(auto.Checked)" in SETUP


def test_the_app_is_published_as_freehand_exe_and_old_links_still_work():
    workflow = (ROOT / ".github" / "workflows" / "helper.yml").read_text(encoding="utf-8")
    assert "cp out/FreeHandHelper.exe out/FreeHand.exe" in workflow
    assert "gh release upload helper-latest out/FreeHand.exe out/FreeHandHelper.exe" in workflow
    link = "releases/download/helper-latest/FreeHand.exe"
    for doc in ("README.md", "helper/windows/README.md", "freehand/static/index.html"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert link in text, doc
        assert "helper-latest/FreeHandHelper.exe" not in text, doc
