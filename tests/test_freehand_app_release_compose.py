"""The FreeHand app (helper/windows) installs the release's checked images,
and the Helper doesn't pair over plain http without asking. These checks
read the code, so they run anywhere; the app runs the same checks for real
with --selftest-safety on every Helper build (.github/workflows/helper.yml)."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
ENGINE = (ROOT / "helper" / "windows" / "Engine.cs").read_text(encoding="utf-8")
HELPER = (ROOT / "helper" / "windows" / "FreeHandHelper.cs").read_text(encoding="utf-8")
WORKFLOW = (ROOT / ".github" / "workflows" / "helper.yml").read_text(encoding="utf-8")


def _body(source, signature):
    start = source.index(signature)
    end = source.find("\n        }\r\n", start)
    if end < 0:
        end = source.index("\n        }\n", start)
    return source[start:end]


def test_settings_are_written_before_the_compose_file_is_checked():
    write = _body(ENGINE, "public static void WriteSettings()")
    assert write.index('test -s " + AppDir + "/.env') < write.index("WriteCompose();")


def test_the_release_compose_file_comes_from_the_latest_release_over_https():
    assert 'ReleaseFiles = "https://github.com/TracySmithConsulting/freehand/releases/latest/download/"' in ENGINE
    fetch = _body(ENGINE, "public static string ReleaseComposeFile()")
    assert 'ReleaseFiles + "SHA256SUMS"' in fetch and 'ReleaseFiles + "compose.yml"' in fetch


def test_the_release_compose_file_must_match_its_fingerprint_and_pin_every_image():
    fetch = _body(ENGINE, "public static string ReleaseComposeFile()")
    assert "SHA256.Create()" in fetch and "listed.Groups[1].Value != got" in fetch
    assert "ImagesPinned(text)" in fetch
    pinned = _body(ENGINE, "public static bool ImagesPinned(string compose)")
    assert "@sha256:[0-9a-f]{64}$" in pinned
    assert '"freehand", "freehand-whatsapp-bridge"' in pinned


def test_the_release_compose_file_is_tried_with_this_freehands_settings_first():
    write = _body(ENGINE, "static void WriteCompose()")
    tried = write.index('Compose("-f compose.yml.new config --quiet"')
    moved = write.index('mv -f " + AppDir + "/compose.yml.new " + AppDir + "/compose.yml"')
    assert tried < moved
    # Anything wrong: the built-in one, as before, and the log says why.
    assert write.rstrip().endswith('WriteFile(AppDir + "/compose.yml", ComposeFile());')
    assert write.count("Note(") >= 3


def test_updates_take_the_newest_release_compose_file():
    update = _body(ENGINE, "public static void Update(Action<int, string> progress)")
    assert update.index("WriteSettings();") < update.index("Pull(progress")


def test_only_this_computer_counts_as_this_computer():
    this = _body(HELPER, "public static bool IsThisComputer(string url)")
    assert "IPAddress.IsLoopback(ip)" in this
    assert ".local" not in this and ".localhost" not in this


def test_plain_http_to_another_computer_at_home_asks_first_with_no_as_the_default():
    pair = _body(HELPER, "void Pair()")
    asked = re.search(r"IsHomeNetwork\(server\).*?MB_YESNO \| Native\.MB_ICONWARNING \| Native\.MB_DEFBUTTON2\) != Native\.IDYES", pair, re.S)
    assert asked, "the warning must default to No"
    assert "pictures of this screen" in pair
    # On the internet it's still refused outright.
    assert "the address must start with https://" in pair


def test_tls_12_is_on_before_any_self_test_downloads():
    main = _body(HELPER, "static int Main(string[] args)")
    assert main.index("SecurityProtocolType.Tls12") < main.index('"--selftest"')


def test_every_helper_build_runs_the_safety_self_test():
    assert "'--selftest-safety', 'safety.json'" in WORKFLOW
    assert "built_in_compose_pinned" in WORKFLOW
