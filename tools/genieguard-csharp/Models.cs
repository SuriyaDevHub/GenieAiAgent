// The JSON files of the mailbox. Names match docs/GENIEGUARD_REQUIREMENTS.md exactly (snake_case on the wire).
using System.Text.Json;

namespace Genie.Guard;

public static class Json
{
    public static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower, WriteIndented = true, // nulls are written (parent_run_id: null)
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping, // "+05:30", not "\u002B05:30"
    };
    public static string Write<T>(T value) => JsonSerializer.Serialize(value, Options);
    public static T? Read<T>(string? text) => text is null ? default : JsonSerializer.Deserialize<T>(text, Options);
}

/// <summary>incidents/incoming/&lt;run_id&gt;/meta.json – written AFTER log.txt; its arrival means "upload complete".</summary>
public sealed record Meta(
    string RunId, string? ParentRunId, string Bot, string Task, string BotVersion, string UserId, string Machine,
    string Mode, string FailureType, int? ExitCode, string LastStep, bool WriteStepReached,
    string StartedAt, string EndedAt, string UtcOffset);

/// <summary>incidents/status/&lt;run_id&gt;.json – Genie Pulse's answer. Unknown fields are ignored.</summary>
public sealed class Answer
{
    public string State { get; set; } = "";          // DIAGNOSED | FIX_READY
    public string Title { get; set; } = "";
    public string Message { get; set; } = "";
    public List<string> UserSteps { get; set; } = [];
    public string Owner { get; set; } = "";
    public bool AiGenerated { get; set; }
    public string AnsweredBy { get; set; } = "";
    public RerunInfo Rerun { get; set; } = new();
    public TicketInfo Ticket { get; set; } = new();
    public bool Shadow { get; set; }
}
public sealed class RerunInfo { public bool Allowed { get; set; } public string Mode { get; set; } = "none"; public int DelayS { get; set; } public string Reason { get; set; } = ""; }
public sealed class TicketInfo
{
    public bool Recommended { get; set; } public bool AutoSubmit { get; set; } public string? Key { get; set; }
    public string State { get; set; } = ""; public string Action { get; set; } = ""; public string Message { get; set; } = "";
}

/// <summary>incidents/submitted/&lt;run_id&gt;.json – Raise ticket / Add me.</summary>
public sealed record TicketRequest(string RunId, string UserId, string Comments, string Urgency);

/// <summary>incidents/outcome/&lt;failed run_id&gt;.json – named after the FAILED run, not the rerun.</summary>
public sealed record Outcome(string RunId, string Result, string? RerunRunId, string Trigger, int? ExitCode);

/// <summary>incidents/users/&lt;emp&gt;/open.json – this user's open failures, one per bot + task (FR-23).</summary>
public sealed class OpenFailures { public List<OpenTask> Tasks { get; set; } = []; }
public sealed class OpenTask
{
    public string Bot { get; set; } = ""; public string Task { get; set; } = ""; public string RunId { get; set; } = "";
    public string Phase { get; set; } = ""; public string Ticket { get; set; } = ""; public string Message { get; set; } = "";
}

/// <summary>incidents/watch/&lt;run_id&gt;.json – a long run: busy, silent log. Rewritten every report_every_min (FR-26).</summary>
public sealed record WatchReport(
    int Schema, string RunId, string Bot, string Task, string BotVersion, string UserId, string Machine, string Mode,
    string StartedAt, string UtcOffset, string UpdatedAt, string Phase, double MinutesRunning, double SilentMinutes,
    bool Busy, double CpuSecondsRecent, int Lines, string LastStep, string Progress, IReadOnlyList<string> Processes);

/// <summary>status/dependencies.json → "long_run": limits per bot task, set by L2 in Genie Pulse (FR-25).</summary>
public sealed class LongRunLimits
{
    public int LongAfterMin { get; set; } = 15;
    public int HangIdleMin { get; set; } = 30;
    public int ReportEveryMin { get; set; } = 5;
}

/// <summary>status/dependencies.json – systems that are down (FR-14) and the long-run limits (FR-25).</summary>
public sealed class DependencyFile { public List<SystemStatus> Dependencies { get; set; } = []; }
public sealed class SystemStatus
{
    public string Id { get; set; } = ""; public string Name { get; set; } = ""; public string Status { get; set; } = "OK";
    public string Message { get; set; } = ""; public string? Eta { get; set; } public List<string> UsedByBots { get; set; } = [];
}
