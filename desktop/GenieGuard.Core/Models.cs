using System;
using System.Collections.Generic;
using Newtonsoft.Json;

namespace GenieGuard.Core
{
    /// <summary>Why a run is reported. Matches failure_type in meta.json (TECHNICAL_WORKFLOW §7.2).</summary>
    public enum FailureType { None, ErrorExit, Hang, StuckAfterError, Crash, LaunchFailed }

    public static class FailureTypeNames
    {
        public static string ToWire(FailureType t) => t switch
        {
            FailureType.ErrorExit => "ERROR_EXIT",
            FailureType.Hang => "HANG",
            FailureType.StuckAfterError => "STUCK_AFTER_ERROR",
            FailureType.Crash => "CRASH",
            FailureType.LaunchFailed => "LAUNCH_FAILED",
            _ => "",
        };
    }

    /// <summary>meta.json – written LAST to incidents/incoming/&lt;run_id&gt;/ (marks the upload complete).</summary>
    public sealed class RunMeta
    {
        [JsonProperty("schema")] public int Schema { get; set; } = 1;
        [JsonProperty("run_id")] public string RunId { get; set; } = "";
        [JsonProperty("parent_run_id")] public string? ParentRunId { get; set; }
        [JsonProperty("bot")] public string Bot { get; set; } = "";
        [JsonProperty("bot_version")] public string BotVersion { get; set; } = "";
        [JsonProperty("user_id")] public string UserId { get; set; } = "";
        [JsonProperty("machine")] public string Machine { get; set; } = "";
        [JsonProperty("mode")] public string Mode { get; set; } = "attended";
        [JsonProperty("started_at")] public string StartedAt { get; set; } = "";
        [JsonProperty("ended_at")] public string EndedAt { get; set; } = "";
        [JsonProperty("exit_code")] public int? ExitCode { get; set; }
        [JsonProperty("failure_type")] public string FailureType { get; set; } = "";
        [JsonProperty("last_step")] public string LastStep { get; set; } = "";
        [JsonProperty("write_step_reached")] public bool WriteStepReached { get; set; }
        [JsonProperty("preflight")] public PreflightInfo? Preflight { get; set; }
        [JsonProperty("guard_version")] public string GuardVersion { get; set; } = "";
    }

    public sealed class PreflightInfo
    {
        [JsonProperty("checked")] public bool Checked { get; set; }
        [JsonProperty("open_dependencies")] public List<string> OpenDependencies { get; set; } = new List<string>();
        [JsonProperty("user_choice")] public string UserChoice { get; set; } = "";
    }

    /// <summary>incidents/status/&lt;run_id&gt;.json – the central service's answer (TECHNICAL_WORKFLOW §7.3).</summary>
    public sealed class StatusDoc
    {
        [JsonProperty("run_id")] public string RunId { get; set; } = "";
        [JsonProperty("state")] public string State { get; set; } = "";
        [JsonProperty("category")] public string Category { get; set; } = "UNKNOWN";
        [JsonProperty("owner")] public string Owner { get; set; } = "";
        [JsonProperty("source")] public string Source { get; set; } = "";
        [JsonProperty("verified")] public bool Verified { get; set; }
        [JsonProperty("ai_generated")] public bool AiGenerated { get; set; }
        [JsonProperty("title")] public string Title { get; set; } = "";
        [JsonProperty("message")] public string Message { get; set; } = "";
        [JsonProperty("user_steps")] public List<string> UserSteps { get; set; } = new List<string>();
        [JsonProperty("dependency_incident")] public DependencyRef? DependencyIncident { get; set; }
        [JsonProperty("rerun")] public RerunDecision Rerun { get; set; } = new RerunDecision();
        [JsonProperty("ticket")] public TicketDecision Ticket { get; set; } = new TicketDecision();
        [JsonProperty("kill_switch")] public KillSwitch KillSwitch { get; set; } = new KillSwitch();
        /// <summary>Pilot shadow mode: the service diagnosed the run but the user must see today's process only.</summary>
        [JsonProperty("shadow")] public bool Shadow { get; set; }
    }

    public sealed class DependencyRef
    {
        [JsonProperty("id")] public int? Id { get; set; }
        [JsonProperty("dependency")] public string Dependency { get; set; } = "";
        [JsonProperty("status")] public string Status { get; set; } = "";
    }

    public sealed class RerunDecision
    {
        [JsonProperty("allowed")] public bool Allowed { get; set; }
        /// <summary>auto | on_recovery | offer | after_user_fix | none</summary>
        [JsonProperty("mode")] public string Mode { get; set; } = "none";
        [JsonProperty("delay_s")] public int DelaySeconds { get; set; }
        [JsonProperty("reason")] public string Reason { get; set; } = "";
    }

    public sealed class TicketDecision
    {
        [JsonProperty("recommended")] public bool Recommended { get; set; }
        [JsonProperty("auto_submit")] public bool AutoSubmit { get; set; }
        [JsonProperty("key")] public string? Key { get; set; }
    }

    public sealed class KillSwitch
    {
        [JsonProperty("auto_rerun")] public bool AutoRerun { get; set; } = true;
    }

    /// <summary>status/dependencies.json – read before every launch (pre-flight).</summary>
    public sealed class DependenciesDoc
    {
        [JsonProperty("generated_at")] public string GeneratedAt { get; set; } = "";
        /// <summary>shadow | live. In shadow mode GenieGuard shows no outage warnings and acts on nothing.</summary>
        [JsonProperty("pilot_mode")] public string PilotMode { get; set; } = "live";
        [JsonProperty("dependencies")] public List<DependencyStatus> Dependencies { get; set; } = new List<DependencyStatus>();
    }

    public sealed class DependencyStatus
    {
        [JsonProperty("id")] public string Id { get; set; } = "";
        [JsonProperty("name")] public string Name { get; set; } = "";
        [JsonProperty("status")] public string Status { get; set; } = "OK";
        [JsonProperty("since")] public string? Since { get; set; }
        [JsonProperty("message")] public string Message { get; set; } = "";
        [JsonProperty("used_by_bots")] public List<string> UsedByBots { get; set; } = new List<string>();

        public bool IsDown => Status == "OPEN" || Status == "SUSPECTED";
        public bool UsedBy(string bot) => UsedByBots.Count == 0 || UsedByBots.Contains(bot);
    }

    /// <summary>incidents/outcome/&lt;failed run_id&gt;.json – what happened after the advice (fix verification).</summary>
    public sealed class OutcomeDoc
    {
        [JsonProperty("schema")] public int Schema { get; set; } = 1;
        [JsonProperty("run_id")] public string RunId { get; set; } = "";
        [JsonProperty("rerun_run_id")] public string? RerunRunId { get; set; }
        /// <summary>success | failed | not_rerun</summary>
        [JsonProperty("result")] public string Result { get; set; } = "";
        [JsonProperty("trigger")] public string Trigger { get; set; } = "";
        [JsonProperty("exit_code")] public int? ExitCode { get; set; }
        [JsonProperty("at")] public string At { get; set; } = "";
    }

    /// <summary>incidents/submitted/&lt;run_id&gt;.json – the user reviewed the pre-filled ticket and submitted it.</summary>
    public sealed class TicketSubmission
    {
        [JsonProperty("schema")] public int Schema { get; set; } = 1;
        [JsonProperty("run_id")] public string RunId { get; set; } = "";
        [JsonProperty("user_id")] public string UserId { get; set; } = "";
        [JsonProperty("comments")] public string Comments { get; set; } = "";
        [JsonProperty("urgency")] public string Urgency { get; set; } = "normal";
        [JsonProperty("submitted_at")] public string SubmittedAt { get; set; } = "";
        [JsonProperty("source")] public string Source { get; set; } = "user";
    }

    public static class Json
    {
        static readonly JsonSerializerSettings Settings = new JsonSerializerSettings
        {
            NullValueHandling = NullValueHandling.Include,
            MissingMemberHandling = MissingMemberHandling.Ignore,
            Formatting = Formatting.Indented,
        };

        public static string Serialize(object o) => JsonConvert.SerializeObject(o, Settings);
        public static T Deserialize<T>(string s) => JsonConvert.DeserializeObject<T>(s, Settings)
            ?? throw new InvalidOperationException("empty JSON");
        public static string Now(DateTimeOffset t) => t.ToString("yyyy-MM-ddTHH:mm:sszzz");
    }
}
