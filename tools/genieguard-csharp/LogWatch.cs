// FR-3..FR-5: watch the bot from OUTSIDE – its process and its log file. A frozen bot can't report itself.
using System.Diagnostics;
using System.Text.RegularExpressions;

namespace Genie.Guard;

public sealed record RunResult(int? ExitCode, bool Hung, string LogText, DateTimeOffset Ended);

public static partial class LogWatch
{
    /// <summary>Wait for the bot to exit, or stop it when its log stays silent too long (HANG).</summary>
    public static async Task<RunResult> WatchAsync(Process bot, string logFile, TimeSpan hang, TimeSpan startup, CancellationToken ct = default)
    {
        long size = 0;
        var lastGrow = DateTime.UtcNow;
        while (!bot.HasExited)
        {
            await Task.Delay(500, ct);
            var now = File.Exists(logFile) ? new FileInfo(logFile).Length : 0;
            if (now > size) { size = now; lastGrow = DateTime.UtcNow; }
            var limit = size > 0 ? hang : (startup > hang ? startup : hang); // still loading before the first line
            if (DateTime.UtcNow - lastGrow > limit)
            {
                try { bot.Kill(entireProcessTree: true); } catch (InvalidOperationException) { /* already gone */ }
                return new RunResult(null, true, ReadShared(logFile), DateTimeOffset.Now);
            }
        }
        await Task.Delay(300, ct); // let the last write land
        return new RunResult(bot.ExitCode, false, ReadShared(logFile), DateTimeOffset.Now);
    }

    /// <summary>The bot still has the file open – read it with FileShare.ReadWrite.</summary>
    public static string ReadShared(string path)
    {
        if (!File.Exists(path)) return "";
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        using var sr = new StreamReader(fs, detectEncodingFromByteOrderMarks: true); // UTF-8 or UTF-16
        return sr.ReadToEnd();
    }

    [GeneratedRegex(@"\t\[(ERROR|FATAL)\]", RegexOptions.IgnoreCase)] private static partial Regex ErrorLine();
    [GeneratedRegex(@"\t\[INFO\] : (.*?);?$")] private static partial Regex InfoLine();
    [GeneratedRegex(@"Bot Run (Partially )?Completed", RegexOptions.IgnoreCase)] private static partial Regex Completed();

    /// <summary>HANG | CRASH | ERROR_EXIT, or null for a clean run (same rules as guard.js classify()).</summary>
    public static string? Classify(RunResult r)
    {
        if (r.Hung) return "HANG";
        var lines = r.LogText.Split('\n');
        var errors = lines.Any(l => ErrorLine().IsMatch(l));
        var done = lines.Any(l => Completed().IsMatch(l));
        if (r.ExitCode != 0 && !errors && !done) return "CRASH";
        if (r.ExitCode != 0 || errors) return "ERROR_EXIT";
        return null;
    }

    public static string LastStep(string log) =>
        log.Split('\n').Select(l => InfoLine().Match(l.TrimEnd('\r'))).Where(m => m.Success).Select(m => m.Groups[1].Value).LastOrDefault() ?? "";
}
