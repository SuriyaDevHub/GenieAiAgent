// GenieGuard (Windows): started by the wrapper with the task; starts and watches the bot; shows Genie Pulse's answer.
//   GenieGuard.exe --mailbox pulse:http://localhost:8000 --bot IM --task "DMDS Bond Set-up" --user 4529001
//                  --exe py --args "-3 bot.py --task-dir \"C:\GenieSim\...\"" --log-dir "C:\GenieSim\..." [--mode unattended]
// The simulator key comes from the environment (GENIE_SIM_KEY), set by the wrapper – never on the command line.
using Amazon.S3;

namespace Genie.Guard.App;

static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        string Arg(string k, string? d = null)
        {
            var i = Array.IndexOf(args, $"--{k}");
            return i >= 0 && i + 1 < args.Length ? args[i + 1] : d ?? throw new ArgumentException($"--{k} is required");
        }

        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var mb = Arg("mailbox");
        IMailbox mailbox = mb.StartsWith("pulse:")
            ? new PulseMailbox(new HttpClient { Timeout = TimeSpan.FromSeconds(30) }, mb[6..], Environment.GetEnvironmentVariable("GENIE_SIM_KEY") ?? "")
            : mb.StartsWith("s3:")
                ? new S3Mailbox(new AmazonS3Client(), mb[3..].Split('/', 2)[0], mb[3..].Contains('/') ? mb[3..].Split('/', 2)[1] : "")
                : new FolderMailbox(mb.StartsWith("folder:") ? mb[7..] : mb);
        var user = Arg("user", Environment.UserName);
        var task = new TaskStart(Arg("bot"), Arg("task"), Arg("exe"), Arg("args", ""), Arg("log-dir"), Arg("mode", "attended"));
        var ctx = new GuardContext(mailbox, user, task, Arg("bot-version", ""));
        Application.Run(ctx);
        return ctx.ExitCode;
    }
}
