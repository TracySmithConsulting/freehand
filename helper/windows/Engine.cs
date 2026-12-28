// FreeHand's own small Linux, and the free Docker engine in it (option A2
// of docs/design/granny-installer.md, proven on a real PC on 16 November
// 2026). The FreeHand app uses this to install, start, update and remove
// FreeHand, so nobody needs Docker Desktop, a terminal or a licence.
//
//   %LOCALAPPDATA%\FreeHand\linux     the Linux's disk (WSL keeps it here)
//   %LOCALAPPDATA%\FreeHand\download  the Linux system, while installing
//   /opt/freehand (inside the Linux)  compose.yml, .env and FreeHand's data
//
// FreeHand's data lives inside the Linux's own disk, not on a Windows
// folder shared into it: databases on shared folders are slow and can be
// damaged by file locking.
//
// Nothing here runs by itself. The FreeHand app calls it when the person
// presses Install, Update, Stop or Uninstall, and it says what it's doing
// through the progress callback, in plain words.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

namespace FreeHand.Helper
{
    class EngineError : Exception { public EngineError(string m) : base(m) { } }

    static class Engine
    {
        public const string Distro = "FreeHand";
        public const string AppDir = "/opt/freehand";
        public const int Port = 8000;

        // Alpine Linux's minimal system: 3.7 MB, checked against Alpine's
        // published SHA-256 before it's used.
        const string AlpineFile = "alpine-minirootfs-3.24.4-x86_64.tar.gz";
        const string AlpineUrl = "https://dl-cdn.alpinelinux.org/alpine/v3.24/releases/x86_64/" + AlpineFile;
        const string AlpineSha256 = "cdaa38cb8de3537967ee5b6c9b6cd00cc962da2b018e6eea48696bb274923012";

        // What FreeHand's images download, compressed (measured on 18 November
        // 2026: 1.79 GB). Once unpacked they take about 7 GB of disk. Used
        // only to say how far a download has got before every part's size
        // is known; the real sizes take over as they arrive.
        const long DownloadBytes = 1800000000;

        // Its own network ranges, so it can't clash with Docker Desktop or
        // the home network.
        const string DockerdArgs = "--bip 172.31.200.1/24 --default-address-pool base=172.31.208.0/20,size=24";

        /// Where FreeHand's Linux and the install log are kept. The Microsoft
        /// Store version uses the user's own folder: what a Store app writes in
        /// %LOCALAPPDATA% goes to a private copy, which WSL can't see and
        /// Windows deletes with the app.
        public static string Root
        {
            get
            {
                return Store.Packaged
                    ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "FreeHand App")
                    : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "FreeHand");
            }
        }

        /// What happened while installing, step by step, so a person can send
        /// it to whoever helps them. It never holds secrets: commands aren't
        /// written to it, only the steps and what went wrong.
        public static string LogFile { get { return Path.Combine(Root, "install-log.txt"); } }

        public static void Note(string text)
        {
            try
            {
                Directory.CreateDirectory(Root);
                File.AppendAllText(LogFile, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  " + text + Environment.NewLine);
            }
            catch (Exception) { }
        }

        // ── Checks ──────────────────────────────────────────────────────

        public class Readiness
        {
            public bool WindowsOk, WslReady, Installed, Running;
            public double MemoryGb, FreeDiskGb;
            public List<string> Problems = new List<string>();
            public List<string> Warnings = new List<string>();
        }

        /// What this computer has, and anything in the way, in plain words.
        public static Readiness Check()
        {
            var r = new Readiness();
            // Environment.OSVersion says "Windows 8" to apps without a
            // compatibility manifest, so read the real build number.
            r.WindowsOk = WindowsBuild() >= 19041;
            if (!r.WindowsOk)
                r.Problems.Add("FreeHand needs Windows 10 (version 2004 or newer) or Windows 11. Windows Update can bring this computer up to date.");
            r.MemoryGb = TotalMemoryGb();
            if (r.MemoryGb > 0 && r.MemoryGb < 6)
                r.Problems.Add(string.Format("FreeHand needs a computer with at least 8 GB of memory; this one has about {0:0} GB.", r.MemoryGb));
            else if (r.MemoryGb > 0 && r.MemoryGb < 8)
                r.Warnings.Add(string.Format("This computer has about {0:0} GB of memory. FreeHand will work, but may be slow.", r.MemoryGb));
            try
            {
                var drive = new DriveInfo(Path.GetPathRoot(Root));
                r.FreeDiskGb = drive.AvailableFreeSpace / 1073741824.0;
                if (r.FreeDiskGb < 12)
                    r.Problems.Add(string.Format("FreeHand needs about 12 GB of free space on drive {0}; there's about {1:0} GB. Free some space, then try again.",
                        drive.Name.TrimEnd('\\'), r.FreeDiskGb));
            }
            catch (Exception) { }
            r.WslReady = WslReady();
            r.Installed = r.WslReady && DistroExists();
            r.Running = r.Installed && Answers();
            return r;
        }

        /// Is WSL 2 there and working? (It needs switching on once, with a
        /// Windows "allow changes?" prompt and a restart.)
        public static bool WslReady()
        {
            var o = Run("wsl.exe", "--status", 30);
            return o.Code == 0 && !o.Text.ToLowerInvariant().Contains("not installed");
        }

        public static bool DistroExists()
        {
            var o = Run("wsl.exe", "--list --quiet", 30);
            foreach (var line in o.Text.Split('\n'))
                if (line.Trim() == Distro) return true;
            return false;
        }

        /// Does FreeHand answer at its usual address?
        public static bool Answers()
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create("http://localhost:" + Port + "/api/page-version");
                req.Timeout = 4000;
                using (var resp = (HttpWebResponse)req.GetResponse()) return resp.StatusCode == HttpStatusCode.OK;
            }
            catch (Exception) { return false; }
        }

        // ── Installing ──────────────────────────────────────────────────

        /// Switch WSL on. Windows asks "allow changes?" (the person answers),
        /// and a restart is needed afterwards. Returns false if they said no.
        public static bool EnableWsl()
        {
            var psi = new ProcessStartInfo("wsl.exe", "--install --no-distribution") { UseShellExecute = true, Verb = "runas" };
            try
            {
                using (var p = Process.Start(psi)) { p.WaitForExit(); return p.ExitCode == 0; }
            }
            catch (System.ComponentModel.Win32Exception ex)
            {
                if (ex.NativeErrorCode == 1223) return false;  // the person said no
                throw new EngineError("Windows couldn't switch WSL on: " + ex.Message);
            }
        }

        /// Everything after WSL is on: the Linux, the engine, FreeHand's
        /// settings and images, then start it. Safe to run again: each step
        /// is skipped if it's already done.
        public static void Install(Action<int, string> report, CancellationToken cancel)
        {
            // With words, a step is said and logged; without (null), only the bar moves.
            Action<int, string> progress = (pct, text) => { if (text != null) Note(pct + "%: " + text); report(pct, text); };
            Note("Installing, on Windows build " + WindowsBuild() + string.Format(" with {0:0.0} GB of memory.", TotalMemoryGb()));
            Note("WSL: " + Run("wsl.exe", "--version", 30).Text.Trim().Replace("\r", "").Replace("\n", "; "));
            if (!WslReady()) throw new EngineError("WSL isn't switched on yet. Press Install again to switch it on.");
            if (!DistroExists())
            {
                progress(5, "Downloading FreeHand's small Linux system (about 4 MB)...");
                var file = DownloadAlpine(cancel);
                progress(10, "Setting up FreeHand's small Linux...");
                Directory.CreateDirectory(Path.Combine(Root, "linux"));  // WSL says "path not found" otherwise
                AddWslConf(file);
                SkipWslWelcome();
                Must(Run("wsl.exe", string.Format("--import {0} \"{1}\" \"{2}\" --version 2", Distro, Path.Combine(Root, "linux"), file), 300),
                    "Windows couldn't set up FreeHand's Linux");
                try { File.Delete(file); } catch (Exception) { }
            }
            cancel.ThrowIfCancellationRequested();
            if (!Yes("command -v dockerd >/dev/null", 60))
            {
                progress(15, "Downloading the engine that runs FreeHand (about 100 MB)...");
                // A download stopped part-way last time may still be running.
                var pace = new Pacer(20);
                Must(ShLines("pkill -x apk 2>/dev/null; for i in 1 2 3; do apk update && apk add --no-progress docker docker-cli-compose && exit 0; sleep 10; done; exit 1", 3600,
                    line =>
                    {
                        // apk says "(12/45) Installing containerd (...)" for each part.
                        var m = Regex.Match(line, @"^\((\d+)/(\d+)\) Installing");
                        if (!m.Success) return;
                        int n = int.Parse(m.Groups[1].Value), of = Math.Max(1, int.Parse(m.Groups[2].Value));
                        progress(15 + 9 * n / of, pace.Due() || n == of ? string.Format("Downloading the engine: part {0} of {1}.", n, of) : null);
                    }),
                    "The engine couldn't be downloaded. Check the internet connection, then press Install again");
            }
            cancel.ThrowIfCancellationRequested();
            progress(25, "Writing FreeHand's settings...");
            WriteSettings();
            progress(28, "Starting the engine...");
            StartEngine(text => progress(28, text));
            progress(30, "Downloading FreeHand: about 1.8 GB, which takes about 7 GB of space once unpacked. On a slow connection this can take an hour or more. "
                + "This list says how far it has got about once a minute.");
            Pull(progress, 30, 89);
            cancel.ThrowIfCancellationRequested();
            progress(90, "Starting FreeHand...");
            Must(Beating(() => Compose("up -d", 900), 45, () => progress(90, "Still starting FreeHand. The first time can take a few minutes on an older computer.")),
                "FreeHand didn't start");
            progress(95, "Waiting for FreeHand to answer...");
            var waiting = new Pacer(30);
            for (int i = 0; i < 90 && !Answers(); i++)
            {
                cancel.ThrowIfCancellationRequested();
                if (waiting.Due()) progress(95, "Still waiting for FreeHand to answer. The first start can take a few minutes.");
                Thread.Sleep(2000);
            }
            if (!Answers()) throw new EngineError("FreeHand started, but isn't answering yet. Wait a minute, then choose Open FreeHand.");
            progress(100, "FreeHand is ready.");
        }

        /// Download FreeHand's images, moving the bar from `from` to `to` and
        /// saying how far it has got about once a minute. The engine reports
        /// each part (layer) it downloads as a line of JSON.
        static void Pull(Action<int, string> progress, int from, int to)
        {
            var meter = new PullMeter(progress, from, to, 60);
            var o = ComposeLines("--progress json pull", 6 * 3600, meter.Feed);
            if (o.Code != 0 && !meter.Heard)
            {
                // This engine can't report its progress: download without it.
                Note("The download couldn't report its progress here (" + Last(o.Text) + "), so it carries on without.");
                o = Beating(() => Compose("pull --quiet", 6 * 3600), 60, () => progress(meter.Shown, "Still downloading FreeHand..."));
            }
            Must(o, "FreeHand couldn't be downloaded. Check the internet connection, then try again");
        }

        /// Turns the engine's download reports into the bar and, every
        /// `every` seconds, words. (Public so --selftest-pull can feed it
        /// recorded reports.)
        public class PullMeter
        {
            readonly Action<int, string> progress;
            readonly int from, to;
            readonly Pacer pace;
            readonly Dictionary<string, long[]> layers = new Dictionary<string, long[]>();  // part -> { downloaded, size }
            long said;
            public int Shown;
            public bool Heard;

            public PullMeter(Action<int, string> progress, int from, int to, int every)
            {
                this.progress = progress; this.from = from; this.to = to; Shown = from;
                pace = new Pacer(every);
            }

            public void Feed(string line)
            {
                var id = Field(line, "id");
                var text = Field(line, "text");
                if (id == null || text == null || id.StartsWith("Image ")) return;
                lock (layers)
                {
                    Heard = true;
                    long[] part;
                    layers.TryGetValue(id, out part);
                    long current, total;
                    if (text == "Downloading" && long.TryParse(Number(line, "current"), out current) && long.TryParse(Number(line, "total"), out total) && total > 0)
                        layers[id] = new[] { current, total };
                    else if ((text == "Download complete" || text == "Pull complete") && part != null)
                        part[0] = part[1];
                    else return;
                    long got = 0, known = 0;
                    foreach (var v in layers.Values) { got += v[0]; known += v[1]; }
                    long all = Math.Max(known, DownloadBytes);
                    int pct = from + (int)((to - from) * Math.Min(1.0, got / (double)all));
                    bool say = got > said && pace.Due();
                    if (pct > Shown || say)
                    {
                        Shown = Math.Max(Shown, pct);
                        if (say) said = got;
                        progress(Shown, say ? "Downloaded " + Size(got) + " of about " + Size(all) + "." : null);
                    }
                }
            }
        }

        static string Field(string json, string name)
        {
            var m = Regex.Match(json, "\"" + name + "\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");
            return m.Success ? m.Groups[1].Value : null;
        }

        static string Number(string json, string name)
        {
            var m = Regex.Match(json, "\"" + name + "\"\\s*:\\s*(\\d+)");
            return m.Success ? m.Groups[1].Value : "";
        }

        /// "350 MB" or "1.2 GB", with this computer's own decimal mark.
        static string Size(long bytes)
        {
            return bytes < 1000000000 ? string.Format("{0:0} MB", bytes / 1e6) : string.Format("{0:0.0} GB", bytes / 1e9);
        }

        static string Last(string text)
        {
            text = text.Trim();
            return text.Length > 200 ? text.Substring(text.Length - 200) : text;
        }

        /// Says something now and then while a long, silent step works.
        class Pacer
        {
            readonly int seconds;
            DateTime last = DateTime.Now;
            public Pacer(int seconds) { this.seconds = seconds; }
            public bool Due()
            {
                if ((DateTime.Now - last).TotalSeconds < seconds) return false;
                last = DateTime.Now;
                return true;
            }
        }

        /// Run a long step that says nothing itself, calling `still` every
        /// `seconds` until it finishes.
        static Output Beating(Func<Output> work, int seconds, Action still)
        {
            using (var timer = new Timer(_ => { try { still(); } catch (Exception) { } }, null, seconds * 1000, seconds * 1000))
                return work();
        }

        static string DownloadAlpine(CancellationToken cancel)
        {
            var dir = Path.Combine(Root, "download");
            Directory.CreateDirectory(dir);
            var file = Path.Combine(dir, AlpineFile);
            for (int attempt = 1; ; attempt++)
            {
                try
                {
                    using (var web = new WebClient())
                    {
                        var task = web.DownloadFileTaskAsync(new Uri(AlpineUrl), file);
                        while (!task.Wait(500)) if (cancel.IsCancellationRequested) { web.CancelAsync(); cancel.ThrowIfCancellationRequested(); }
                    }
                    break;
                }
                catch (AggregateException ex)
                {
                    var why = ex.GetBaseException();
                    Note("The Linux download didn't work (try " + attempt + "): " + why.Message);
                    if (attempt >= 3)
                    {
                        var web = why as WebException;
                        if (web != null && (web.Status == WebExceptionStatus.NameResolutionFailure || web.Status == WebExceptionStatus.ConnectFailure))
                            throw new EngineError("This computer couldn't reach the internet to download FreeHand's Linux. Check the connection, then try again.");
                        throw new EngineError("FreeHand's Linux couldn't be downloaded: " + why.Message + " Try again in a little while.");
                    }
                    Thread.Sleep(5000);
                }
            }
            if (Sha256(file) != AlpineSha256)
            {
                File.Delete(file);
                throw new EngineError("The Linux system that was downloaded isn't the one FreeHand expects, so it wasn't used. Try again later.");
            }
            return file;
        }

        // ── Not taking the keyboard away ────────────────────────────────
        //
        // The first Linux on a computer makes WSL open two windows of its
        // own, and both can take the keyboard from whatever the person is
        // using. A screen reader then stops reading how the setup is going.

        // WSL can show Linux programs' windows on the Windows desktop. It
        // does that through a hidden Remote Desktop window (msrdc.exe), which
        // takes the keyboard when it starts. FreeHand's Linux has no windows
        // to show, so it says so. WSL reads this before it starts a Linux.
        const string WslConf = "[general]\nguiApplications=false\n";

        /// Put /etc/wsl.conf into the downloaded Linux system, so it's there
        /// the first time WSL starts it. A .tar.gz can be two put together:
        /// this one file first (without an end mark), then the original.
        static void AddWslConf(string tarGz)
        {
            var text = Encoding.ASCII.GetBytes(WslConf);
            var tar = new byte[1024];  // a 512-byte header, then the text, padded to 512
            Action<int, string> put = (at, s) => Encoding.ASCII.GetBytes(s, 0, s.Length, tar, at);
            put(0, "etc/wsl.conf");
            put(100, "0000644\0" + "0000000\0" + "0000000\0");  // rw-r--r--, owned by root
            put(124, Convert.ToString(text.Length, 8).PadLeft(11, '0') + "\0" + "00000000000\0");  // size, time
            put(148, "        0");  // the checksum counts as spaces; an ordinary file
            put(257, "ustar\0" + "00");
            int sum = 0;
            for (int i = 0; i < 512; i++) sum += tar[i];
            put(148, Convert.ToString(sum, 8).PadLeft(6, '0') + "\0 ");
            text.CopyTo(tar, 512);

            var original = File.ReadAllBytes(tarGz);
            using (var f = File.Create(tarGz))
            {
                using (var gz = new GZipStream(f, CompressionMode.Compress, true)) gz.Write(tar, 0, tar.Length);
                f.Write(original, 0, original.Length);
            }
        }

        /// The same setting for a FreeHand installed before this was added.
        /// It counts from the next time its Linux starts.
        static void EnsureWslConf()
        {
            Sh("grep -q guiApplications /etc/wsl.conf 2>/dev/null || { echo; echo '[general]'; echo guiApplications=false; } >> /etc/wsl.conf", 60);
        }

        /// WSL opens its own "Welcome to Windows Subsystem for Linux" tour
        /// after the first Linux is added. Nobody installing FreeHand asked
        /// for it, so mark it as seen, exactly as WSL does itself.
        static void SkipWslWelcome()
        {
            // A Store app can't change WSL's settings. The tour may open then,
            // and the setup window takes the keyboard back (Setup.cs, Install).
            if (Store.Packaged) return;
            try
            {
                using (var key = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Lxss"))
                    if (key.GetValue("OOBEComplete") == null) key.SetValue("OOBEComplete", 1, RegistryValueKind.DWord);
            }
            catch (Exception ex) { Note("WSL's welcome couldn't be skipped: " + ex.Message); }
        }

        /// .env (random secrets, made once and kept: changing them later
        /// would lock FreeHand out of its own connections), then compose.yml.
        public static void WriteSettings()
        {
            Must(Sh("mkdir -p " + AppDir + "/vault", 30), "FreeHand's folder couldn't be made");
            if (!Yes("test -s " + AppDir + "/.env", 60))
            {
                var env = new StringBuilder();
                env.Append("OC_ADMIN_TOKEN=").Append(RandomHex(32)).Append('\n');
                env.Append("OC_RUNTIME_TOKEN=").Append(RandomHex(32)).Append('\n');
                env.Append("OC_ENCRYPTION_KEY=").Append(RandomBase64(32)).Append('\n');
                env.Append("FREEHAND_LLM_PROXY_TOKEN=").Append(RandomHex(32)).Append('\n');
                env.Append("BRIDGE_SECRET=").Append(RandomHex(32)).Append('\n');
                WriteFile(AppDir + "/.env", env.ToString());
                Must(Sh("chmod 600 " + AppDir + "/.env", 30), "FreeHand's secrets couldn't be protected");
                // A new FreeHand: the person chose on the Ready to install screen.
                if (ShareFolders) AddFoldersToEnv(FoundFolders());
            }
            WriteCompose();
        }

        /// The newest release's compose.yml when it can be had and checks
        /// out, so the engine downloads exactly the images that release
        /// checked; otherwise the one built into this app (which asks for
        /// the newest images by name, as before).
        static void WriteCompose()
        {
            var release = ReleaseComposeFile();
            if (release != null)
            {
                WriteFile(AppDir + "/compose.yml.new", release);
                // With this FreeHand's own .env: a newer release might need a
                // setting this app doesn't make yet.
                var check = Compose("-f compose.yml.new config --quiet", 120);
                if (check.Code == 0)
                {
                    Must(Sh("mv -f " + AppDir + "/compose.yml.new " + AppDir + "/compose.yml", 30), "FreeHand's settings couldn't be written");
                    Note("Using the newest release's compose.yml, which names FreeHand's images by fingerprint.");
                    return;
                }
                Note("The newest release's compose.yml doesn't work with this FreeHand's settings: " + Last(check.Text));
                Sh("rm -f " + AppDir + "/compose.yml.new", 30);
            }
            Note("Using the compose.yml built into this app.");
            WriteFile(AppDir + "/compose.yml", ComposeFile());
        }

        // Where each FreeHand release keeps its files.
        const string ReleaseFiles = "https://github.com/TracySmithConsulting/freehand/releases/latest/download/";

        /// compose.yml from the newest FreeHand release, or null (with the
        /// reason in the log). Before publishing it, the release checked
        /// that FreeHand's images were built and signed by FreeHand's own
        /// workflow, and named them by fingerprint. Here it must match the
        /// release's SHA256SUMS, and name every image by fingerprint.
        public static string ReleaseComposeFile()
        {
            try
            {
                byte[] file;
                string sums;
                using (var web = new WebClient())
                {
                    sums = Encoding.UTF8.GetString(web.DownloadData(ReleaseFiles + "SHA256SUMS"));
                    file = web.DownloadData(ReleaseFiles + "compose.yml");
                }
                var listed = Regex.Match(sums, @"^([0-9a-f]{64}) [ *]?compose\.yml\r?$", RegexOptions.Multiline);
                string got;
                using (var sha = SHA256.Create())
                    got = BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "").ToLowerInvariant();
                if (!listed.Success || listed.Groups[1].Value != got)
                {
                    Note("The newest release's compose.yml didn't match its fingerprint list, so it wasn't used.");
                    return null;
                }
                var text = Encoding.UTF8.GetString(file).Replace("\r\n", "\n");
                if (!ImagesPinned(text))
                {
                    Note("The newest release's compose.yml doesn't name FreeHand's images by fingerprint, so it wasn't used.");
                    return null;
                }
                return text;
            }
            catch (Exception ex)
            {
                Note("The newest release's compose.yml couldn't be downloaded: " + ex.Message);
                return null;
            }
        }

        /// Every image named by fingerprint, FreeHand's two included.
        public static bool ImagesPinned(string compose)
        {
            var images = Regex.Matches(compose, @"^[ \t]*image:[ \t]*(\S+)[ \t]*$", RegexOptions.Multiline);
            if (images.Count == 0) return false;
            foreach (Match m in images)
                if (!Regex.IsMatch(m.Groups[1].Value, @"@sha256:[0-9a-f]{64}$")) return false;
            foreach (var name in new[] { "freehand", "freehand-whatsapp-bridge" })
                if (!Regex.IsMatch(compose, @"^[ \t]*image:[ \t]*ghcr\.io/tracysmithconsulting/" + name + @":\d+\.\d+\.\d+@sha256:[0-9a-f]{64}[ \t]*$", RegexOptions.Multiline))
                    return false;
            return true;
        }

        // ── Hermes and OpenClaw (core/folders.py) ───────────────────────
        // FreeHand reads them, never changes them, to bring in their
        // memories. compose.yml shows them to FreeHand read-only, from .env.

        /// Set by the Ready to install screen's tick box.
        public static bool ShareFolders = true;

        /// Hermes and OpenClaw on this computer: .env name -> Windows folder.
        public static Dictionary<string, string> FoundFolders()
        {
            var found = new Dictionary<string, string>();
            var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            var roaming = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
            Found(found, "FREEHAND_HERMES_DIR", Path.Combine(local, "hermes"), "SOUL.md");
            foreach (var place in new[] { Path.Combine(home, ".openclaw"), Path.Combine(roaming, "openclaw") })
                if (!found.ContainsKey("FREEHAND_OPENCLAW_DIR"))
                    Found(found, "FREEHAND_OPENCLAW_DIR", place, Path.Combine("workspace", "SOUL.md"));
            return found;
        }

        static void Found(Dictionary<string, string> found, string key, string folder, string marker)
        {
            if (!string.IsNullOrEmpty(folder) && File.Exists(Path.Combine(folder, marker))) found[key] = folder;
        }

        /// "Hermes", "OpenClaw" or "Hermes and OpenClaw".
        public static string FolderNames(ICollection<string> keys)
        {
            var names = new List<string>();
            if (keys.Contains("FREEHAND_HERMES_DIR")) names.Add("Hermes");
            if (keys.Contains("FREEHAND_OPENCLAW_DIR")) names.Add("OpenClaw");
            return string.Join(" and ", names.ToArray());
        }

        /// C:\Users\Thandi\AppData\Local\hermes -> /mnt/c/Users/Thandi/AppData/Local/hermes
        /// (where FreeHand's Linux sees Windows' drives). Null for other places.
        public static string WslPath(string windowsPath)
        {
            if (string.IsNullOrEmpty(windowsPath) || windowsPath.Length < 3 || windowsPath[1] != ':' || !char.IsLetter(windowsPath[0]))
                return null;
            return "/mnt/" + char.ToLowerInvariant(windowsPath[0]) + windowsPath.Substring(2).Replace('\\', '/');
        }

        static bool InEnv(string key)
        {
            return Yes("grep -q '^" + key + "=' " + AppDir + "/.env", 30);
        }

        static void AddFoldersToEnv(Dictionary<string, string> folders)
        {
            foreach (var kv in folders)
            {
                var path = WslPath(kv.Value);
                if (path == null || InEnv(kv.Key)) continue;
                // As base64, so a space or quote in a name can't break the command.
                var line = Convert.ToBase64String(Encoding.UTF8.GetBytes(kv.Key + "=" + path + "\n"));
                Must(Sh("echo " + line + " | base64 -d >> " + AppDir + "/.env", 30), "FreeHand's settings couldn't be written");
            }
        }

        /// The folders found that FreeHand can't read yet.
        public static Dictionary<string, string> UnsharedFolders()
        {
            var unshared = new Dictionary<string, string>();
            foreach (var kv in FoundFolders())
                if (!InEnv(kv.Key)) unshared[kv.Key] = kv.Value;
            return unshared;
        }

        /// The person said yes (tray menu): let FreeHand read them, and
        /// restart it so it sees them.
        public static void ShareFoldersNow(Dictionary<string, string> folders)
        {
            StartEngine();
            AddFoldersToEnv(folders);
            Must(Compose("up -d", 900), "FreeHand didn't restart");
        }

        public static string ComposeFile()
        {
            using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("compose.yml"))
            {
                if (s == null) throw new EngineError("This copy of the FreeHand app is incomplete (compose.yml is missing). Download it again.");
                using (var reader = new StreamReader(s)) return reader.ReadToEnd().Replace("\r\n", "\n");
            }
        }

        // ── Running ─────────────────────────────────────────────────────

        static Process engine;

        /// Start the Docker engine and keep it running while this app runs.
        /// Alpine has no service manager under WSL, so dockerd only runs
        /// while something holds it: this app does.
        public static void StartEngine(Action<string> say = null)
        {
            EnsureWslConf();
            if (Yes("docker info >/dev/null 2>&1", 60)) return;
            if (Yes("pgrep -x dockerd >/dev/null", 60))
                Note("The engine is already starting; waiting for it rather than starting a second one.");
            else
            {
                Sh("rm -f /var/run/docker.pid", 30);  // left behind if the computer was switched off
                var psi = new ProcessStartInfo("wsl.exe", "-d " + Distro + " -- sh -c \"mkdir -p /var/log; exec dockerd " + DockerdArgs + " > /var/log/dockerd.log 2>&1\"")
                { UseShellExecute = false, CreateNoWindow = true, WindowStyle = ProcessWindowStyle.Hidden };
                engine = Process.Start(psi);
            }
            // An older computer can take a few minutes to start it the first time.
            var until = DateTime.Now.AddMinutes(4);
            var still = new Pacer(30);
            while (DateTime.Now < until)
            {
                Thread.Sleep(3000);
                if (say != null && still.Due()) say("Still starting the engine. On an older computer this can take a few minutes.");
                if (Yes("docker info >/dev/null 2>&1", 60)) return;
                if (engine != null && engine.HasExited) break;  // it stopped by itself: waiting longer won't help
            }
            var why = Sh("tail -n 25 /var/log/dockerd.log", 30).Text.Trim();
            Note("The engine didn't start. Its last words:" + Environment.NewLine + why);
            Note("What the check saw: " + Sh("docker info 2>&1 | tail -n 15", 60).Text.Trim());
            throw new EngineError("The engine that runs FreeHand didn't start. Restarting the computer usually helps." + Reason(why));
        }

        /// Start FreeHand (when the app starts with Windows, for example).
        public static void Start()
        {
            StartEngine();
            Must(Compose("up -d", 900), "FreeHand didn't start");
        }

        /// Download the newest FreeHand and restart it. The data stays.
        public static void Update(Action<int, string> progress)
        {
            StartEngine();
            WriteSettings();  // the newest release's compose.yml
            progress(10, "Downloading the newest FreeHand. Only what changed is downloaded...");
            Pull(progress, 10, 79);
            progress(80, "Restarting FreeHand...");
            Must(Compose("up -d", 900), "FreeHand didn't restart");
            progress(100, "FreeHand is up to date.");
        }

        // ── The page's Update now button (core/app_update.py) ───────────
        //
        // FreeHand can't update itself, so its page leaves a note, and the
        // app asks for it. The note only says "update": what's downloaded,
        // and checking it, stays in Update above.

        static string pageKey;

        /// What proves to FreeHand that this is the app that installed it:
        /// made from a secret the installer made, never the secret itself.
        static string PageKey()
        {
            if (pageKey != null) return pageKey;
            var secret = Sh("sed -n s/^FREEHAND_LLM_PROXY_TOKEN=//p " + AppDir + "/.env", 60).Out.Trim();
            if (secret.Length == 0) return "";
            using (var sha = SHA256.Create())
                return pageKey = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes("freehand-app:" + secret))).Replace("-", "").ToLowerInvariant();
        }

        static string AskPage(string method, string body)
        {
            var req = (HttpWebRequest)WebRequest.Create("http://localhost:" + Port + "/api/windows-app/update");
            req.Method = method;
            req.Timeout = req.ReadWriteTimeout = 5000;
            req.Headers["X-FreeHand-App"] = PageKey();
            // So FreeHand's page can say when this app is too old (core/windows_app.py).
            req.Headers["X-FreeHand-App-Version"] = typeof(Engine).Assembly.GetName().Version.ToString(3);
            req.Headers["X-FreeHand-App-Store"] = Store.Packaged ? "1" : "0";
            if (body != null)
            {
                var bytes = Encoding.UTF8.GetBytes(body);
                req.ContentType = "application/json";
                req.ContentLength = bytes.Length;
                using (var s = req.GetRequestStream()) s.Write(bytes, 0, bytes.Length);
            }
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var r = new StreamReader(resp.GetResponseStream(), Encoding.UTF8)) return r.ReadToEnd();
        }

        /// The update the page asks for, or "" (also when FreeHand is off,
        /// or is a version from before the button).
        public static string UpdateAsked()
        {
            try
            {
                if (pageKey == null && !Answers()) return "";  // off: don't wake its Linux to ask
                var m = Regex.Match(AskPage("GET", null), "\"update\"\\s*:\\s*\"([0-9a-f]{32})\"");
                return m.Success ? m.Groups[1].Value : "";
            }
            catch (WebException ex)
            {
                // Refused: perhaps installed again since, with a new secret.
                var resp = ex.Response as HttpWebResponse;
                if (resp != null && resp.StatusCode == HttpStatusCode.Unauthorized) pageKey = null;
                return "";
            }
            catch (Exception) { return ""; }
        }

        /// What went wrong, without the technical details a screen reader would
        /// read out letter by letter. Those are in the log.
        public static string InPlainWords(string message)
        {
            int details = message.IndexOf(" (Details: ", StringComparison.Ordinal);
            return details < 0 ? message : message.Substring(0, details) + Reason(message.Substring(details));
        }

        /// Tell the page how it's going. False when FreeHand isn't there to hear it.
        public static bool TellPage(string update, string state, string message)
        {
            try
            {
                AskPage("POST", new System.Web.Script.Serialization.JavaScriptSerializer().Serialize(
                    new Dictionary<string, string> { { "update", update }, { "state", state }, { "message", message } }));
                return true;
            }
            catch (Exception) { return false; }
        }

        /// Stop FreeHand and the engine. The data stays.
        public static void Stop()
        {
            if (DistroExists()) Compose("down", 300);
            Run("wsl.exe", "--terminate " + Distro, 60);
            engine = null;
        }

        /// Remove FreeHand. With keepData, FreeHand's data (memories,
        /// settings, connections) is first copied to a Windows folder; the
        /// folder's path is returned.
        public static string Uninstall(bool keepData)
        {
            string kept = null;
            if (DistroExists() && keepData)
            {
                kept = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "FreeHand data " + DateTime.Now.ToString("yyyy-MM-dd"));
                Directory.CreateDirectory(kept);
                var tar = Path.Combine(kept, "freehand-data.tar");
                Compose("down", 300);
                Must(Sh("tar -cf \"$(wslpath -a '" + tar.Replace("'", "'\\''") + "')\" -C " + AppDir + " .env vault", 1800),
                    "FreeHand's data couldn't be copied, so nothing was removed");
            }
            Stop();
            if (DistroExists()) Must(Run("wsl.exe", "--unregister " + Distro, 300), "Windows couldn't remove FreeHand's Linux");
            try { Directory.Delete(Path.Combine(Root, "linux"), true); } catch (Exception) { }
            return kept;
        }

        // ── Helpers ─────────────────────────────────────────────────────

        // Text is everything, for error messages; Out is only the command's
        // own answer. On some computers WSL adds notices of its own (about a
        // proxy, or a Windows path it can't use), so checks read only Out.
        public class Output { public int Code; public string Text = ""; public string Out = ""; }

        /// Does this check say yes? Only the command's own answer counts.
        static bool Yes(string check, int seconds)
        {
            var o = Sh(check + " && echo yes", seconds);
            foreach (var line in o.Out.Split('\n'))
                if (line.Trim() == "yes") return true;
            return false;
        }

        public static Output Run(string file, string args, int seconds)
        {
            var psi = new ProcessStartInfo(file, args)
            {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
            };
            if (file == "wsl.exe") psi.EnvironmentVariables["WSL_UTF8"] = "1";  // wsl.exe's own messages, as plain text
            using (var p = Process.Start(psi))
            {
                var stdout = p.StandardOutput.ReadToEndAsync();
                var stderr = p.StandardError.ReadToEndAsync();
                if (!p.WaitForExit(seconds * 1000))
                {
                    try { p.Kill(); } catch (Exception) { }
                    return new Output { Code = -1, Text = "It took too long." };
                }
                return new Output { Code = p.ExitCode, Text = (stdout.Result + stderr.Result).Replace("\0", ""), Out = stdout.Result.Replace("\0", "") };
            }
        }

        /// Like Run, but hands over each line (of either stream) as it comes.
        public static Output RunLines(string file, string args, int seconds, Action<string> onLine)
        {
            var psi = new ProcessStartInfo(file, args)
            {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
            };
            if (file == "wsl.exe") psi.EnvironmentVariables["WSL_UTF8"] = "1";
            var all = new StringBuilder();
            var answer = new StringBuilder();
            using (var p = new Process { StartInfo = psi })
            {
                Action<string, bool> got = (data, isOut) =>
                {
                    if (data == null) return;
                    var line = data.Replace("\0", "");
                    lock (all)
                    {
                        all.AppendLine(line);
                        if (isOut) answer.AppendLine(line);
                        if (all.Length > 100000) all.Remove(0, 50000);  // only the end matters for errors
                        if (answer.Length > 100000) answer.Remove(0, 50000);
                    }
                    try { onLine(line); } catch (Exception) { }
                };
                p.OutputDataReceived += (s, e) => got(e.Data, true);
                p.ErrorDataReceived += (s, e) => got(e.Data, false);
                p.Start();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                if (!p.WaitForExit(seconds * 1000))
                {
                    try { p.Kill(); } catch (Exception) { }
                    return new Output { Code = -1, Text = "It took too long." };
                }
                p.WaitForExit();  // the last lines
                lock (all) return new Output { Code = p.ExitCode, Text = all.ToString(), Out = answer.ToString() };
            }
        }

        static Output ShLines(string command, int seconds, Action<string> onLine)
        {
            return RunLines("wsl.exe", "-d " + Distro + " -- sh -c \"" + command.Replace("\"", "\\\"") + "\"", seconds, onLine);
        }

        static Output ComposeLines(string args, int seconds, Action<string> onLine)
        {
            return ShLines("cd " + AppDir + " && docker compose " + args, seconds, onLine);
        }

        static Output Sh(string command, int seconds)
        {
            return Run("wsl.exe", "-d " + Distro + " -- sh -c \"" + command.Replace("\"", "\\\"") + "\"", seconds);
        }

        static Output Compose(string args, int seconds)
        {
            return Sh("cd " + AppDir + " && docker compose " + args, seconds);
        }

        static void WriteFile(string path, string text)
        {
            var b64 = Convert.ToBase64String(Encoding.UTF8.GetBytes(text));
            Must(Sh("echo " + b64 + " | base64 -d > " + path, 60), "FreeHand's settings couldn't be written");
        }

        static void Must(Output o, string plain)
        {
            if (o.Code != 0)
            {
                var detail = o.Text.Trim();
                Note(plain + ". " + detail);
                if (detail.Length > 300) detail = detail.Substring(detail.Length - 300);
                throw new EngineError(plain + "." + (detail.Length > 0 ? " (Details: " + detail + ")" : ""));
            }
        }

        /// The engine's own reason, when it's one a person can do something about.
        static string Reason(string log)
        {
            var l = log.ToLowerInvariant();
            if (l.Contains("iptables") || l.Contains("nf_tables") || l.Contains("kernel"))
                return " (The engine says this computer's Linux is missing a part it needs. Updating WSL can fix that: the FreeHand team can help.)";
            if (l.Contains("no space left"))
                return " (The computer's disk is full. Free some space, then try again.)";
            return "";
        }

        static string Sha256(string file)
        {
            using (var sha = SHA256.Create())
            using (var s = File.OpenRead(file))
                return BitConverter.ToString(sha.ComputeHash(s)).Replace("-", "").ToLowerInvariant();
        }

        static byte[] RandomBytes(int n)
        {
            var b = new byte[n];
            using (var rng = RandomNumberGenerator.Create()) rng.GetBytes(b);
            return b;
        }

        static string RandomHex(int n) { return BitConverter.ToString(RandomBytes(n)).Replace("-", "").ToLowerInvariant(); }

        static string RandomBase64(int n) { return Convert.ToBase64String(RandomBytes(n)); }

        [StructLayout(LayoutKind.Sequential)]
        class MemoryStatus
        {
            public uint Length = (uint)Marshal.SizeOf(typeof(MemoryStatus));
            public uint MemoryLoad;
            public ulong TotalPhys, AvailPhys, TotalPageFile, AvailPageFile, TotalVirtual, AvailVirtual, AvailExtendedVirtual;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        static extern bool GlobalMemoryStatusEx([In, Out] MemoryStatus status);

        static int WindowsBuild()
        {
            try
            {
                using (var key = Microsoft.Win32.Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion"))
                {
                    int build;
                    return key != null && int.TryParse(Convert.ToString(key.GetValue("CurrentBuildNumber")), out build) ? build : 0;
                }
            }
            catch (Exception) { return 0; }
        }

        static double TotalMemoryGb()
        {
            var m = new MemoryStatus();
            return GlobalMemoryStatusEx(m) ? m.TotalPhys / 1073741824.0 : 0;
        }
    }
}
