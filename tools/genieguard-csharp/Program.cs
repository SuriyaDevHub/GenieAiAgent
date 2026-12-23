// genieguard --mailbox folder:<path> | s3:<bucket>[/<prefix>] | pulse:<Genie Pulse URL> (PC simulator, key in GENIE_SIM_KEY)  --bot IM --task "DMDS Bond Set-up"
//            --exe <bot .exe> [--args "..."] --log-dir <task folder> [--mode attended|unattended] [--user <emp>]
// In --args, {log} is replaced with the log path GenieGuard expects (only for test bots; real bots name their own log).
using Amazon.S3;
using Genie.Guard;

string Arg(string k, string? d = null)
{
    var i = Array.IndexOf(args, $"--{k}");
    return i >= 0 && i + 1 < args.Length ? args[i + 1] : d ?? throw new ArgumentException($"--{k} is required");
}

var mb = Arg("mailbox");
IMailbox mailbox = mb.StartsWith("pulse:")
    ? new PulseMailbox(new HttpClient(), mb[6..], Environment.GetEnvironmentVariable("GENIE_SIM_KEY") ?? "")
    : mb.StartsWith("s3:")
    ? new S3Mailbox(new AmazonS3Client(), mb[3..].Split('/', 2)[0], mb[3..].Contains('/') ? mb[3..].Split('/', 2)[1] : "")
    : new FolderMailbox(mb.StartsWith("folder:") ? mb[7..] : mb);
var user = Arg("user", Environment.UserName); // Windows login = employee number
var guard = new GenieGuard(mailbox, new ConsolePrompt(), user, Environment.MachineName)
{
    Hang = TimeSpan.FromSeconds(int.Parse(Arg("hang-seconds", "1800"))),
    LongAfter = TimeSpan.FromSeconds(int.Parse(Arg("long-run-seconds", "900"))),
    ReportEvery = TimeSpan.FromSeconds(int.Parse(Arg("report-seconds", "300"))),
    UsePulseLimits = !args.Any(a => a is "--hang-seconds" or "--long-run-seconds" or "--report-seconds"),
    BotVersion = Arg("bot-version", ""),
};
Console.WriteLine($"GenieGuard · mailbox {mailbox.Where} · user {user}");
await guard.RunAsync(new TaskStart(Arg("bot"), Arg("task"), Arg("exe"), Arg("args", ""), Arg("log-dir"), Arg("mode", "attended")));
