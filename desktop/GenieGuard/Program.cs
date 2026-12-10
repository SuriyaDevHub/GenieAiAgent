using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using GenieGuard.Core;

namespace GenieGuard
{
    /// <summary>
    /// Started by Wrapper.exe instead of the bot:
    ///   GenieGuard.exe --task "IM PROD" --exe "C:\Genie\IMPROD\IMPROD.exe" [--args "..."] [--workdir DIR]
    ///                  [--mode attended|unattended] [--log-folder DIR]
    /// Returns the bot's exit code, so the wrapper behaves exactly as before.
    /// If GenieGuard cannot set itself up, it simply runs the bot (pass-through) – it must never stop a user working.
    /// </summary>
    static class Program
    {
        [STAThread]
        static int Main(string[] argv)
        {
            Dictionary<string, string> args;
            try { args = ParseArgs(argv); }
            catch (ArgumentException e) { MessageBox.Show(e.Message, "GenieGuard"); return 2; }

            var spec = new LaunchSpec
            {
                Task = Get(args, "task"),
                ExePath = Get(args, "exe"),
                Arguments = Get(args, "args"),
            };
            spec.WorkingDirectory = Get(args, "workdir") is { Length: > 0 } wd ? wd : Path.GetDirectoryName(spec.ExePath) ?? "";
            if (spec.Task.Length == 0 || spec.ExePath.Length == 0)
            {
                MessageBox.Show("Usage: GenieGuard.exe --task NAME --exe PATH [--args ...]", "GenieGuard");
                return 2;
            }

            var mode = Get(args, "mode");
            var unattended = mode == "unattended" || (mode.Length == 0 && !Environment.UserInteractive);
            var baseDir = AppDomain.CurrentDomain.BaseDirectory;
            var log = new GuardLog(Path.Combine(LocalDir(), "guard.log"));

            GuardConfig cfg;
            IMailbox mailbox;
            try
            {
                cfg = GuardConfig.Load(Path.Combine(baseDir, "GenieGuard.json"));
                if (!cfg.Enabled) return PassThrough(spec);
                mailbox = CreateMailbox(cfg);
            }
            catch (Exception e)
            {
                log.Write("setup failed, running bot without GenieGuard: " + e.GetType().Name + " " + e.Message);
                return PassThrough(spec);
            }

            var task = cfg.For(spec.Task);
            var logFolder = Get(args, "log-folder") is { Length: > 0 } lf ? lf
                : Path.IsPathRooted(task.LogFolder) ? task.LogFolder : Path.Combine(spec.WorkingDirectory, task.LogFolder);
            var options = new SessionOptions
            {
                Launch = spec, Unattended = unattended, UserId = Environment.UserName, Machine = Environment.MachineName,
                LogFolder = logFolder, GuardVersion = typeof(Program).Assembly.GetName().Version?.ToString(3) ?? "0.1.0",
            };

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using var ui = new WinFormsUi(unattended);
            var session = new GuardSession(cfg, options, mailbox, new ProcessLauncher(), ui,
                                           new LocalState(Path.Combine(LocalDir(), "state.json")), new SystemClock());
            var exitCode = 1;
            // the session runs on a background thread; this (UI) thread only pumps messages for dialogs,
            // so GenieGuard stays responsive even when the bot's window is frozen
            Task.Run(async () =>
            {
                try { exitCode = await session.RunAsync(CancellationToken.None).ConfigureAwait(false); }
                catch (Exception e) { log.Write("session failed: " + e); }
                finally
                {
                    foreach (var t in session.Trace) log.Write(t);
                    ui.Exit();
                }
            });
            Application.Run(ui.Context);
            return exitCode;
        }

        static IMailbox CreateMailbox(GuardConfig cfg)
        {
            if (cfg.Mailbox.Type == "folder") return new FolderMailbox(cfg.Mailbox.Folder);
            using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(cfg.Mailbox.TimeoutSeconds) };
            var creds = CredentialFactory.GetAsync(cfg.Mailbox.Credentials, http, CancellationToken.None).GetAwaiter().GetResult();
            return S3Mailbox.Create(cfg.Mailbox, creds);
        }

        static int PassThrough(LaunchSpec spec)
        {
            using var p = Process.Start(new ProcessStartInfo(spec.ExePath, spec.Arguments)
            {
                UseShellExecute = false, WorkingDirectory = spec.WorkingDirectory,
            });
            p!.WaitForExit();
            return p.ExitCode;
        }

        static string LocalDir() =>
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "GenieGuard");

        static string Get(Dictionary<string, string> a, string k) => a.TryGetValue(k, out var v) ? v : "";

        static Dictionary<string, string> ParseArgs(string[] argv)
        {
            var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            for (var i = 0; i < argv.Length; i++)
            {
                if (!argv[i].StartsWith("--")) throw new ArgumentException("Unexpected argument: " + argv[i]);
                var key = argv[i].Substring(2);
                d[key] = i + 1 < argv.Length && !argv[i + 1].StartsWith("--") ? argv[++i] : "true";
            }
            return d;
        }
    }

    /// <summary>Starts the bot and can stop exactly that process tree – never anything else.</summary>
    sealed class ProcessLauncher : IBotLauncher
    {
        public IBotProcess Start(LaunchSpec spec)
        {
            var p = Process.Start(new ProcessStartInfo(spec.ExePath, spec.Arguments)
            {
                UseShellExecute = false, WorkingDirectory = spec.WorkingDirectory,
            }) ?? throw new InvalidOperationException("bot did not start");
            return new BotProcess(p);
        }

        sealed class BotProcess : IBotProcess
        {
            readonly Process _p;
            public BotProcess(Process p) { _p = p; }
            public bool HasExited { get { try { return _p.HasExited; } catch (InvalidOperationException) { return true; } } }
            public int? ExitCode => HasExited ? _p.ExitCode : (int?)null;
            public void KillTree()
            {
                if (HasExited) return;
                // taskkill /T stops the bot and the child processes IT started (by PID) – not ICON or Excel
                // sessions the user opened separately.
                using var k = Process.Start(new ProcessStartInfo("taskkill", $"/PID {_p.Id} /T /F")
                {
                    UseShellExecute = false, CreateNoWindow = true,
                });
                k?.WaitForExit(15000);
                if (!_p.HasExited) _p.Kill();
            }
        }
    }

    sealed class GuardLog
    {
        readonly string _path;
        public GuardLog(string path) { _path = path; }
        public void Write(string line)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(_path)!);
                File.AppendAllText(_path, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss} {line}{Environment.NewLine}");
            }
            catch (Exception) { /* logging must never break the run */ }
        }
    }
}
