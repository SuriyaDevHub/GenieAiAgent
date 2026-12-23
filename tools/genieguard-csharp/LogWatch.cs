// FR-3..FR-5, FR-25: watch the bot from OUTSIDE – its process tree and its log file. A frozen bot can't report itself.
// Silent log + no CPU activity = HUNG (stop it). Silent log + busy CPU = LONG RUN (report it, never stop it).
using System.Diagnostics;
using System.Text.RegularExpressions;

namespace Genie.Guard;

public sealed record RunResult(int? ExitCode, bool Hung, string LogText, DateTimeOffset Ended, bool LongRun);

/// <summary>What the watcher knows at one moment – used for a long-run report.</summary>
public sealed record WatchState(string Phase, TimeSpan Running, TimeSpan Silent, bool Busy, double CpuSecondsRecent,
    IReadOnlyList<string> Processes, string LogText);

public static partial class LogWatch
{
    public static async Task<RunResult> WatchAsync(Process bot, string logFile, TimeSpan hang, TimeSpan startup,
        TimeSpan longAfter, TimeSpan reportEvery, Func<WatchState, Task>? onLongRun = null, CancellationToken ct = default)
    {
        long size = 0;
        var started = DateTime.UtcNow;
        var lastGrow = started;
        var lastBusy = started;
        double? lastCpu = null;
        var lastSample = DateTime.MinValue;
        double cpuSinceReport = 0;
        DateTime? longSince = null, lastReport = null;
        var sampleEvery = TimeSpan.FromSeconds(Math.Clamp(hang.TotalSeconds / 10, 1, 60));
        IReadOnlyList<string> names = [];
        while (!bot.HasExited)
        {
            await Task.Delay(500, ct);
            var now = DateTime.UtcNow;
            var len = File.Exists(logFile) ? new FileInfo(logFile).Length : 0;
            if (len > size) { size = len; lastGrow = now; }
            if (now - lastSample >= sampleEvery) // CPU of the bot and everything it started
            {
                var (cpu, n) = TreeCpu(bot);
                if (lastCpu is { } prev)
                {
                    var delta = cpu - prev;
                    cpuSinceReport += delta;
                    if (delta >= 0.05 * (now - lastSample).TotalSeconds) lastBusy = now; // ≥ 5 % of one core
                }
                lastCpu = cpu; names = n; lastSample = now;
            }
            var silent = now - lastGrow;
            var busy = now - lastBusy < sampleEvery * 2;
            if (longSince is null && size > 0 && busy && silent >= longAfter) longSince = now; // long run: never stop it
            lastReport ??= started;
            if (onLongRun is not null && now - lastReport >= reportEvery) // FR-26: every run reports every few minutes
            {
                lastReport = now;
                var phase = longSince is null ? "running" : busy ? "long_run" : "quiet";
                await onLongRun(new WatchState(phase, now - started, silent, busy, cpuSinceReport, names, ReadShared(logFile)));
                cpuSinceReport = 0;
            }
            var limit = size > 0 ? hang : (startup > hang ? startup : hang); // still loading before the first line
            var quietFor = now - (lastGrow > lastBusy ? lastGrow : lastBusy);
            if (silent > limit && quietFor > limit) // silent AND idle: really hung
            {
                try { bot.Kill(entireProcessTree: true); } catch (InvalidOperationException) { /* already gone */ }
                return new RunResult(null, true, ReadShared(logFile), DateTimeOffset.Now, longSince is not null);
            }
        }
        await Task.Delay(300, ct); // let the last write land
        return new RunResult(bot.ExitCode, false, ReadShared(logFile), DateTimeOffset.Now, longSince is not null);
    }

    /// <summary>CPU seconds used so far by the bot and its child processes (Excel, ICON client …).</summary>
    public static (double Seconds, IReadOnlyList<string> Names) TreeCpu(Process root)
    {
        var ids = OperatingSystem.IsWindows() ? TreeIds(root.Id) : [root.Id];
        double total = 0;
        var names = new List<string>();
        foreach (var id in ids)
        {
            try
            {
                using var p = Process.GetProcessById(id);
                total += p.TotalProcessorTime.TotalSeconds;
                if (!names.Contains(p.ProcessName)) names.Add(p.ProcessName);
            }
            catch (Exception e) when (e is ArgumentException or InvalidOperationException) { /* ended meanwhile */ }
        }
        return (total, names);
    }

    [System.Runtime.Versioning.SupportedOSPlatform("windows")]
    static List<int> TreeIds(int rootId)
    {
        var ids = new List<int> { rootId };
        try
        {
            using var q = new System.Management.ManagementObjectSearcher("SELECT ProcessId, ParentProcessId FROM Win32_Process");
            var all = q.Get().Cast<System.Management.ManagementObject>()
                .Select(o => (Id: Convert.ToInt32(o["ProcessId"]), Parent: Convert.ToInt32(o["ParentProcessId"]))).ToList();
            for (var grew = true; grew;)
            {
                grew = false;
                foreach (var p in all.Where(p => ids.Contains(p.Parent) && !ids.Contains(p.Id))) { ids.Add(p.Id); grew = true; }
            }
        }
        catch (System.Management.ManagementException) { /* WMI unavailable: the bot alone */ }
        return ids;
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
    [GeneratedRegex(@"Processed\s+([\d,]+\s*/\s*[\d,]+)", RegexOptions.IgnoreCase)] private static partial Regex ProgressLine();

    /// <summary>HANG | CRASH | ERROR_EXIT, or null for a clean run (same rules as guard.js classify()).</summary>
    public static string? Classify(RunResult r)
    {
        if (r.Hung) return "HANG";
        var lines = r.LogText.Split('\n');
        var errors = lines.Any(l => ErrorLine().IsMatch(l));
        var done = lines.Any(l => Completed().IsMatch(l));
        if (r.ExitCode != 0 && !errors && !done) return "CRASH";
        // FR-4: finished ("Bot Run Partially Completed") with only [WARNING] [DATA] lines – not a failure. The bot's
        // own BOT_LOG upload carries the data warnings to Genie Pulse (console only, for L2).
        if (!errors && done) return null;
        if (r.ExitCode != 0 || errors) return "ERROR_EXIT";
        return null;
    }

    public static string LastStep(string log) =>
        log.Split('\n').Select(l => InfoLine().Match(l.TrimEnd('\r'))).Where(m => m.Success).Select(m => m.Groups[1].Value).LastOrDefault() ?? "";

    /// <summary>"500 / 20000" from the bot's last "Processed 500 / 20000" line, if it logs progress.</summary>
    public static string Progress(string log) =>
        log.Split('\n').Select(l => ProgressLine().Match(l)).Where(m => m.Success).Select(m => m.Groups[1].Value).LastOrDefault() ?? "";
}
