using System;
using System.Collections.Generic;
using System.IO;
using Newtonsoft.Json;

namespace GenieGuard.Core
{
    /// <summary>GenieGuard.json next to GenieGuard.exe. Shipped with the task download; no secrets inside.</summary>
    public sealed class GuardConfig
    {
        /// <summary>Master switch: false = start the bot exactly as before (no monitoring, no upload).</summary>
        public bool Enabled { get; set; } = true;
        public MailboxConfig Mailbox { get; set; } = new MailboxConfig();

        // Monitoring
        public int PollIntervalMs { get; set; } = 2000;
        public int HangMinutes { get; set; } = 15;               // no new log line while the bot runs
        public int StuckAfterErrorSeconds { get; set; } = 120;   // error logged, then nothing (the frozen-window case)
        public bool ReportErrorsOnSuccess { get; set; }          // exit code 0 but ERROR lines → report anyway
        public List<string> WriteStepMarkers { get; set; } = new List<string>();
        public long MaxUploadBytes { get; set; } = 5 * 1024 * 1024;

        // Answer
        public int StatusPollSeconds { get; set; } = 5;
        public int StatusTimeoutSeconds { get; set; } = 120;

        // Rerun
        public bool AutoRerun { get; set; } = true;
        public int MaxAutoReruns { get; set; } = 1;
        public int RecoveryPollSeconds { get; set; } = 60;
        public int MaxWaitForRecoveryMinutes { get; set; } = 120;
        public int LinkRelaunchWithinHours { get; set; } = 24;   // a manual relaunch counts as the rerun of the last failure

        // Pre-flight
        public bool PreflightEnabled { get; set; } = true;
        public int PreflightTimeoutSeconds { get; set; } = 5;

        public string SupportEmail { get; set; } = "";
        public Dictionary<string, TaskConfig> Tasks { get; set; } = new Dictionary<string, TaskConfig>(StringComparer.OrdinalIgnoreCase);

        public TaskConfig For(string task) =>
            Tasks.TryGetValue(task, out var t) ? t : new TaskConfig();

        public static GuardConfig Load(string path)
        {
            if (!File.Exists(path)) return new GuardConfig();
            return JsonConvert.DeserializeObject<GuardConfig>(File.ReadAllText(path)) ?? new GuardConfig();
        }
    }

    public sealed class TaskConfig
    {
        /// <summary>Folder (relative to the task folder, or absolute) where the bot writes its log.</summary>
        public string LogFolder { get; set; } = "";
        public string LogPattern { get; set; } = "*.log";
        public int? HangMinutes { get; set; }
        public int? StuckAfterErrorSeconds { get; set; }
        public List<string>? WriteStepMarkers { get; set; }
    }

    public sealed class MailboxConfig
    {
        /// <summary>s3 | folder (UNC share or local folder – for tests and offline demos)</summary>
        public string Type { get; set; } = "s3";
        public string Bucket { get; set; } = "";
        public string Prefix { get; set; } = "";
        public string Region { get; set; } = "";
        public string Folder { get; set; } = "";
        public int TimeoutSeconds { get; set; } = 20;
        public CredentialsConfig Credentials { get; set; } = new CredentialsConfig();
    }

    /// <summary>
    /// default      – standard AWS chain (profile / environment)
    /// genie_server – ask the Genie server for short-lived keys with the passkey, as the bots do today
    ///                (request and response field names to be confirmed with the Genie team)
    /// </summary>
    public sealed class CredentialsConfig
    {
        public string Mode { get; set; } = "genie_server";
        public string Url { get; set; } = "";
        public string Method { get; set; } = "POST";
        /// <summary>Where the passkey is read from: env:NAME or file:path (never stored in this config).</summary>
        public string PasskeySource { get; set; } = "";
        public string PasskeyField { get; set; } = "passkey";
        public string AccessKeyField { get; set; } = "accessKeyId";
        public string SecretKeyField { get; set; } = "secretAccessKey";
        public string SessionTokenField { get; set; } = "sessionToken";
    }
}
