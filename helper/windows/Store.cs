// The Microsoft Store version of the FreeHand app (an MSIX package).
//
// Windows gives a Store app its own private copy of what it writes in
// %LOCALAPPDATA%, %APPDATA% and the registry. Microsoft turned down our
// request to switch that off (unvirtualizedResources, December 2026), so the
// Store version doesn't need it: FreeHand's Linux is kept in the user's own
// folder (Engine.Root), and Windows starts the app with a startup task
// (msix/AppxManifest.xml) instead of the registry's Run key.
using System;
using System.Reflection;
using System.Threading.Tasks;

namespace FreeHand.Helper
{
    static class Store
    {
        const string TaskId = "FreeHandStart";  // the same as in AppxManifest.xml

        [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        static extern int GetCurrentPackageFullName(ref int length, System.Text.StringBuilder name);

        /// Installed from the Microsoft Store? Windows answers 15700
        /// (APPMODEL_ERROR_NO_PACKAGE) for a plain FreeHand.exe.
        public static bool Packaged
        {
            get
            {
                try { int length = 0; return GetCurrentPackageFullName(ref length, null) != 15700; }
                catch (Exception) { return false; }
            }
        }

        /// Start with Windows, or not. True if Windows did as asked: someone
        /// who switched FreeHand off in Windows' own Startup settings has to
        /// switch it on there again.
        public static bool StartWithWindows(bool on)
        {
            var state = Startup(on);
            return on == state.StartsWith("Enabled");
        }

        /// Enabled, Disabled, DisabledByUser, DisabledByPolicy or EnabledByPolicy.
        /// With true or false, first asks Windows to switch it on or off.
        public static string Startup(bool? on)
        {
            // Not on the window's own thread, which would wait for itself.
            var work = Task.Run(() =>
            {
                var type = Win("StartupTask");
                var task = Answer(type.GetMethod("GetAsync").Invoke(null, new object[] { TaskId }), type);
                if (on == true) Answer(type.GetMethod("RequestEnableAsync").Invoke(task, null), Win("StartupTaskState"));
                if (on == false) type.GetMethod("Disable").Invoke(task, null);
                task = Answer(type.GetMethod("GetAsync").Invoke(null, new object[] { TaskId }), type);
                return type.GetProperty("State").GetValue(task, null).ToString();
            });
            if (!work.Wait(15000)) throw new TimeoutException("Windows didn't answer about starting FreeHand.");
            return work.Result;
        }

        [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        static extern int RegisterApplicationRestart(string commandLine, int flags);

        /// The Store closes the app to update it, and FreeHand stops with it.
        /// Ask Windows to open it again afterwards, by the clock. Not after a
        /// crash, a hang or a restart of the computer (1, 2 and 8).
        public static void ComeBackAfterAnUpdate()
        {
            try { if (Packaged) RegisterApplicationRestart("--background", 1 | 2 | 8); }
            catch (Exception) { }
        }

        /// Did Windows start the app at sign-in? A startup task can't pass
        /// "--background" along, so ask Windows why the app was started.
        public static bool StartedAtSignIn()
        {
            try
            {
                var why = Win("AppInstance").GetMethod("GetActivatedEventArgs").Invoke(null, null);
                if (why == null) return false;
                var kind = Win("Activation.IActivatedEventArgs").GetProperty("Kind").GetValue(why, null);
                return kind.ToString() == "StartupTask";
            }
            catch (Exception) { return false; }  // the window opens, and FreeHand starts all the same
        }

        // Windows' own app features, found while running, so the app still
        // builds with nothing but the compiler that comes with Windows.
        static Type Win(string name)
        {
            return Type.GetType("Windows.ApplicationModel." + name + ", Windows.ApplicationModel, ContentType=WindowsRuntime", true);
        }

        static object Answer(object operation, Type type)
        {
            var helpers = Type.GetType("System.WindowsRuntimeSystemExtensions, System.Runtime.WindowsRuntime, Version=4.0.0.0, " +
                "Culture=neutral, PublicKeyToken=b77a5c561934e089", true);
            foreach (var m in helpers.GetMethods())
            {
                if (m.Name != "AsTask" || !m.IsGenericMethodDefinition || m.GetGenericArguments().Length != 1) continue;
                var p = m.GetParameters();
                if (p.Length != 1 || p[0].ParameterType.Name != "IAsyncOperation`1") continue;
                var task = (Task)m.MakeGenericMethod(type).Invoke(null, new[] { operation });
                task.Wait();
                return task.GetType().GetProperty("Result").GetValue(task, null);
            }
            throw new MissingMethodException("AsTask");
        }
    }
}
