// GenieGuard core – the same flow as tools/genieguard-node/guard.js, in C#. Each step names its requirement.
using System.Diagnostics;
using System.Text.Json;

namespace Genie.Guard;

public sealed record TaskStart(string Bot, string Task, string Exe, string Args, string LogDir, string Mode = "attended",
    string? ParentRunId = null, string Trigger = "user");

public sealed class GenieGuard(IMailbox mailbox, IAnswerPrompt ui, string user, string machine)
{
    public TimeSpan Hang { get; init; } = TimeSpan.FromMinutes(30);      // silent AND idle → hung (FR-4)
    public TimeSpan LongAfter { get; init; } = TimeSpan.FromMinutes(15); // silent but busy → long run, reported (FR-25)
    public TimeSpan ReportEvery { get; init; } = TimeSpan.FromMinutes(5);
    public bool UsePulseLimits { get; init; } = true; // false when the limits were given on the command line (tests, demos)
    public TimeSpan Startup { get; init; } = TimeSpan.FromSeconds(180);
    public TimeSpan AnswerWait { get; init; } = TimeSpan.FromMinutes(2);
    public string BotVersion { get; init; } = "";

    /// <summary>FR-2: a GUID without dashes – 32 hex characters.</summary>
    public static string NewRunId() => Guid.NewGuid().ToString("N");

    public async Task RunAsync(TaskStart t, CancellationToken ct = default)
    {
        var runId = NewRunId();
        // FR-14 / FR-23: before the start – systems down, and this user's open failure of this task (never blocks)
        var open = Json.Read<OpenFailures>(await mailbox.GetTextAsync($"incidents/users/{user}/open.json", ct));
        var mine = open?.Tasks.FirstOrDefault(x => x.Bot == t.Bot && x.Task == t.Task);
        if (mine is not null) { ui.Info(mine.Message); t = t with { ParentRunId = t.ParentRunId ?? mine.RunId, Trigger = "next_run" }; }

        // FR-14: a system this bot uses is down – say so before the start; the user may still run it
        var deps = await ReadAsync<DependencyFile>("status/dependencies.json", ct);
        var down = deps?.Dependencies.FirstOrDefault(d => d.Status == "OPEN" &&
            (d.UsedByBots.Count == 0 || d.UsedByBots.Any(b => string.Equals(b, t.Bot, StringComparison.OrdinalIgnoreCase))));
        if (down is not null && t.Mode == "attended" && !ui.RunAnyway(
                $"{down.Name} is not available. {down.Message}{(down.Eta is null ? "" : $" Expected back: {down.Eta}.")} " +
                "The task will probably fail until it is back."))
            return;

        // Start the bot exactly as the wrapper does today – the bot itself is unchanged
        var started = DateTimeOffset.Now;
        var logPath = Path.Combine(t.LogDir, $"{user}_Log_{started:ddMMMyyyy hh.mm.ss_tt}.txt");
        var psi = new ProcessStartInfo(t.Exe, t.Args.Replace("{log}", $"\"{logPath}\"")) { UseShellExecute = false };
        using var bot = Process.Start(psi) ?? throw new InvalidOperationException("bot did not start");
        var log = t.Args.Contains("{log}") ? logPath : await FindLogAsync(t.LogDir, started, ct);

        // FR-25: Genie Pulse publishes the limits per bot task in status/dependencies.json – no GenieGuard release needed
        var (hang, longAfter, reportEvery) = await LimitsAsync(t.Bot, t.Task, ct);
        // FR-26: every run is reported – at its start, every few minutes (LogWatch) and at its end – for the Run monitor
        await ReportSafeAsync(runId, t, started, new WatchState("started", TimeSpan.Zero, TimeSpan.Zero, true, 0, [], ""), ct);
        var r = await LogWatch.WatchAsync(bot, log, hang, Startup, longAfter, reportEvery,
            w => ReportSafeAsync(runId, t, started, w, ct), ct);
        var failure = LogWatch.Classify(r);
        var end = failure is not null ? (r.Hung ? "hung" : "failed") : r.ExitCode == 2 ? "partial" : "completed";
        await ReportSafeAsync(runId, t, started, new WatchState(end, r.Ended - started, TimeSpan.Zero, true, 0, [], r.LogText), ct);

        if (t.ParentRunId is not null) // FR-12: report the rerun against the FAILED run
            await mailbox.PutTextAsync($"incidents/outcome/{t.ParentRunId}.json",
                Json.Write(new Outcome(t.ParentRunId, failure is null ? "success" : "failed", runId, t.Trigger, r.ExitCode)), ct);
        if (failure is null) return; // clean run: nothing to upload

        // FR-6..FR-8: log.txt FIRST, then meta.json (its arrival tells Genie Pulse the upload is complete)
        var bytes = System.Text.Encoding.UTF8.GetBytes(r.LogText);
        const int max = 20 * 1024 * 1024;
        await mailbox.PutAsync($"incidents/incoming/{runId}/log.txt", bytes.Length > max ? bytes[^max..] : bytes, ct);
        var meta = new Meta(runId, t.ParentRunId, t.Bot, t.Task, BotVersion, user, machine, t.Mode, failure, r.ExitCode,
            LogWatch.LastStep(r.LogText), r.LogText.Contains("Saving to ICON") || r.LogText.Contains("Creating ICON record"),
            started.ToString("yyyy-MM-ddTHH:mm:sszzz"), r.Ended.ToString("yyyy-MM-ddTHH:mm:sszzz"), started.ToString("zzz"));
        await mailbox.PutTextAsync($"incidents/incoming/{runId}/meta.json", Json.Write(meta), ct);

        // FR-9: wait for the answer and show it
        if (t.Mode == "attended") ui.Checking(runId);
        var answer = await WaitForAnswerAsync(runId, ct);
        if (answer is null) { ui.Info("No answer yet – use 'Email support'."); return; }
        if (t.Mode == "unattended") // FR-16: no window; ticket raised automatically when the answer says so
        {
            if (answer.Ticket.AutoSubmit && answer.Ticket.Key is null)
                await mailbox.PutTextAsync($"incidents/submitted/{runId}.json", Json.Write(new TicketRequest(runId, user, "Overnight run", "normal")), ct);
            return;
        }
        switch (ui.Show(answer))
        {
            case UserChoice.Rerun: // FR-11: same task, NEW run ID, parent_run_id = this run
                await RunAsync(t with { ParentRunId = runId, Trigger = "user" }, ct);
                break;
            case UserChoice.RaiseTicket or UserChoice.AddMe: // FR-10 / FR-21
                await mailbox.PutTextAsync($"incidents/submitted/{runId}.json", Json.Write(new TicketRequest(runId, user, "", "normal")), ct);
                ui.Info("Ticket requested – the ticket number appears in this window when Genie Pulse has it.");
                ui.Follow(runId);
                break;
            default: // FR-12: the user did not rerun
                await mailbox.PutTextAsync($"incidents/outcome/{runId}.json", Json.Write(new Outcome(runId, "not_rerun", null, "user", null)), ct);
                break;
        }
    }

    async Task<T?> ReadAsync<T>(string key, CancellationToken ct)
    {
        try { return Json.Read<T>(await mailbox.GetTextAsync(key, ct)); }
        catch (JsonException) { return default; }
    }

    /// <summary>FR-26: incidents/watch/&lt;run_id&gt;.json, rewritten at each report – L2 sees every run on the Run monitor; the user is not contacted.</summary>
    /// <summary>A report that can't be sent is skipped – the next one replaces it; it never stops the watch.</summary>
    async Task ReportSafeAsync(string runId, TaskStart t, DateTimeOffset started, WatchState w, CancellationToken ct)
    {
        try { await ReportAsync(runId, t, started, w, ct); }
        catch (Exception e) when (e is not OperationCanceledException) { Console.Error.WriteLine($"report {w.Phase} not sent: {e.Message}"); }
    }

    Task ReportAsync(string runId, TaskStart t, DateTimeOffset started, WatchState w, CancellationToken ct) =>
        mailbox.PutTextAsync($"incidents/watch/{runId}.json", Json.Write(new WatchReport(1, runId, t.Bot, t.Task, BotVersion, user,
            machine, t.Mode, started.ToString("yyyy-MM-ddTHH:mm:sszzz"), started.ToString("zzz"),
            DateTimeOffset.Now.ToString("yyyy-MM-ddTHH:mm:sszzz"), w.Phase, Math.Round(w.Running.TotalMinutes, 1),
            Math.Round(w.Silent.TotalMinutes, 1), w.Busy, Math.Round(w.CpuSecondsRecent, 1),
            w.LogText.Split('\n', StringSplitOptions.RemoveEmptyEntries).Length, LogWatch.LastStep(w.LogText),
            LogWatch.Progress(w.LogText), w.Processes)), ct);

    async Task<(TimeSpan Hang, TimeSpan LongAfter, TimeSpan ReportEvery)> LimitsAsync(string bot, string task, CancellationToken ct)
    {
        if (!UsePulseLimits) return (Hang, LongAfter, ReportEvery);
        try
        {
            using var doc = System.Text.Json.JsonDocument.Parse(await mailbox.GetTextAsync("status/dependencies.json", ct) ?? "{}");
            if (doc.RootElement.TryGetProperty("long_run", out var lr))
            {
                var lim = lr.GetProperty("default").Deserialize<LongRunLimits>(Json.Options) ?? new LongRunLimits();
                if (lr.TryGetProperty("tasks", out var tasks) && tasks.TryGetProperty($"{bot}|{task}", out var mine))
                {
                    if (mine.TryGetProperty("long_after_min", out var a)) lim.LongAfterMin = a.GetInt32();
                    if (mine.TryGetProperty("hang_idle_min", out var h)) lim.HangIdleMin = h.GetInt32();
                    if (mine.TryGetProperty("report_every_min", out var e)) lim.ReportEveryMin = e.GetInt32();
                }
                return (TimeSpan.FromMinutes(lim.HangIdleMin), TimeSpan.FromMinutes(lim.LongAfterMin), TimeSpan.FromMinutes(lim.ReportEveryMin));
            }
        }
        catch (System.Text.Json.JsonException) { /* fall back to the built-in limits */ }
        return (Hang, LongAfter, ReportEvery);
    }

    async Task<Answer?> WaitForAnswerAsync(string runId, CancellationToken ct)
    {
        var until = DateTime.UtcNow + AnswerWait;
        while (DateTime.UtcNow < until)
        {
            if (Json.Read<Answer>(await mailbox.GetTextAsync($"incidents/status/{runId}.json", ct)) is { } a) return a;
            await Task.Delay(3000, ct);
        }
        return null;
    }

    /// <summary>The bot names its own log; take the newest *_Log_*.txt written after the start.</summary>
    static async Task<string> FindLogAsync(string dir, DateTimeOffset started, CancellationToken ct)
    {
        for (var i = 0; i < 600; i++)
        {
            var f = new DirectoryInfo(dir).EnumerateFiles("*_Log_*.txt", SearchOption.AllDirectories)
                .Where(x => x.LastWriteTime >= started.LocalDateTime.AddSeconds(-2)).OrderByDescending(x => x.LastWriteTime).FirstOrDefault();
            if (f is not null) return f.FullName;
            await Task.Delay(500, ct);
        }
        return Path.Combine(dir, "no-log-found.txt");
    }
}
