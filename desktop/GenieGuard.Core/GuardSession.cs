using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace GenieGuard.Core
{
    public enum PreflightChoice { Wait, RunAnyway, Cancel }
    public enum ResultChoice { Close, RerunNow, RaiseTicket, EmailSupport }

    public sealed class ResultOptions
    {
        public bool CanRerun { get; set; }
        public string RerunLabel { get; set; } = "Done – Rerun now";
        public bool CanRaiseTicket { get; set; }
        public bool IsRepeat { get; set; }
    }

    /// <summary>Everything the user sees. WinForms in the app, a scripted fake in tests, silent when unattended.</summary>
    public interface IGuardUi
    {
        Task<PreflightChoice> AskPreflightAsync(string task, IReadOnlyList<DependencyStatus> down, CancellationToken ct);
        IDisposable ShowBusy(string title, string message);
        Task<ResultChoice> ShowResultAsync(StatusDoc status, ResultOptions options, CancellationToken ct);
        Task<ResultChoice> ShowFallbackAsync(string runId, string reason, CancellationToken ct);
        /// <summary>Pre-filled ticket; returns the user's comments/urgency, or null when cancelled.</summary>
        Task<TicketSubmission?> ReviewTicketAsync(StatusDoc? status, RunMeta meta, CancellationToken ct);
        /// <summary>Shows a cancellable waiting window while condition is polled. True = condition met.</summary>
        Task<bool> WaitAsync(string title, string message, Func<CancellationToken, Task<bool>> condition,
                             TimeSpan every, TimeSpan max, CancellationToken ct);
        void Notify(string title, string message);
        void OpenEmail(string to, string subject, string body);
    }

    public sealed class SessionOptions
    {
        public LaunchSpec Launch { get; set; } = new LaunchSpec();
        public bool Unattended { get; set; }
        public string UserId { get; set; } = "";
        public string Machine { get; set; } = "";
        public string LogFolder { get; set; } = "";
        public string GuardVersion { get; set; } = "0.1.0";
    }

    /// <summary>One wrapper launch: pre-flight → run → report → answer → (rerun | ticket | close).</summary>
    public sealed class GuardSession
    {
        const int MaxUserReruns = 3;
        readonly GuardConfig _cfg;
        readonly SessionOptions _o;
        readonly IMailbox _mailbox;
        readonly IBotLauncher _launcher;
        readonly IGuardUi _ui;
        readonly LocalState _state;
        readonly IClock _clock;
        readonly TaskConfig _task;

        public Func<TimeSpan, CancellationToken, Task> Delay { get; set; } = (t, ct) => Task.Delay(t, ct);
        public Func<string> NewRunId { get; set; } = () => Guid.NewGuid().ToString("N");
        public List<string> Trace { get; } = new List<string>();

        public GuardSession(GuardConfig cfg, SessionOptions options, IMailbox mailbox, IBotLauncher launcher,
                            IGuardUi ui, LocalState state, IClock clock)
        {
            _cfg = cfg; _o = options; _mailbox = mailbox; _launcher = launcher; _ui = ui; _state = state; _clock = clock;
            _task = cfg.For(options.Launch.Task);
        }

        string Mode => _o.Unattended ? "unattended" : "attended";

        public async Task<int> RunAsync(CancellationToken ct)
        {
            var task = _o.Launch.Task;
            var pending = _state.Pending(task, _clock.UtcNow, TimeSpan.FromHours(_cfg.LinkRelaunchWithinHours));
            string? parent = pending?.RunId;
            string trigger = parent != null ? "user_relaunch" : "";
            int autoReruns = 0, userReruns = 0;

            var preflight = await PreflightAsync(ct).ConfigureAwait(false);
            if (preflight == null) { Trace.Add("cancelled at pre-flight"); return 0; }

            while (true)
            {
                var runId = NewRunId();
                var (result, log) = await RunOnceAsync(ct).ConfigureAwait(false);
                Trace.Add($"run {runId}: {result.Failure} exit={result.ExitCode}");

                if (!result.Failed)
                {
                    if (parent != null)
                    {
                        await WriteOutcomeAsync(parent, runId, "success", trigger, result.ExitCode, ct).ConfigureAwait(false);
                        if (!_o.Unattended) _ui.Notify("Genie Bot", "The task completed successfully after the rerun.");
                    }
                    _state.Clear(task);
                    return result.ExitCode ?? 0;
                }

                var meta = BuildMeta(runId, parent, result, log, preflight);
                _state.SetFailure(task, runId, _clock.UtcNow, autoReruns + userReruns);
                if (parent != null)
                    await WriteOutcomeAsync(parent, runId, "failed", trigger, result.ExitCode, ct).ConfigureAwait(false);

                StatusDoc? status = null;
                string? problem = null;
                using (_o.Unattended ? null : _ui.ShowBusy("Genie Bot stopped", "Checking what went wrong… this usually takes less than a minute."))
                {
                    try
                    {
                        await ReportAsync(meta, log, ct).ConfigureAwait(false);
                        status = await WaitForStatusAsync(runId, ct).ConfigureAwait(false);
                        if (status == null) problem = "No answer from the support service yet.";
                        else if (status.Shadow)
                        {
                            // pilot shadow mode: the run was reported and diagnosed, but the user follows today's process
                            Trace.Add("shadow mode: answer not shown");
                            status = null;
                            problem = "Please contact Genie support as usual.";
                        }
                    }
                    catch (Exception e) when (!(e is OperationCanceledException))
                    {
                        problem = "The support service could not be reached.";
                        Trace.Add("report failed: " + e.GetType().Name);
                    }
                }
                var exitCode = result.ExitCode ?? 1;

                // ── what next ──────────────────────────────────────────────────────────────
                ResultChoice choice;
                if (status == null)
                {
                    if (_o.Unattended) return exitCode;
                    choice = await _ui.ShowFallbackAsync(runId, problem ?? "", ct).ConfigureAwait(false);
                }
                else if (_o.Unattended)
                {
                    choice = CanAutoRerun(status, autoReruns) ? ResultChoice.RerunNow : ResultChoice.Close;
                }
                else
                {
                    var options = new ResultOptions
                    {
                        CanRerun = status.Rerun.Mode != "none" && userReruns < MaxUserReruns,
                        RerunLabel = status.Rerun.Mode == "on_recovery" ? "Rerun when it is back" : "Done – Rerun now",
                        CanRaiseTicket = status.Ticket.Recommended || parent != null,
                        IsRepeat = parent != null,
                    };
                    choice = await _ui.ShowResultAsync(status, options, ct).ConfigureAwait(false);
                }
                Trace.Add($"choice {choice}");

                switch (choice)
                {
                    case ResultChoice.RerunNow:
                        var automatic = _o.Unattended || status?.Rerun.Mode == "on_recovery";
                        if (status?.Rerun.Mode == "on_recovery" && !await WaitForRecoveryAsync(status, ct).ConfigureAwait(false))
                            return exitCode;
                        if (_o.Unattended && status != null && status.Rerun.DelaySeconds > 0)
                            await Delay(TimeSpan.FromSeconds(status.Rerun.DelaySeconds), ct).ConfigureAwait(false);
                        if (automatic) autoReruns++; else userReruns++;
                        parent = runId;
                        trigger = automatic ? "auto" : "user_button";
                        continue;

                    case ResultChoice.RaiseTicket:
                        var ticket = await _ui.ReviewTicketAsync(status, meta, ct).ConfigureAwait(false);
                        if (ticket != null)
                        {
                            ticket.RunId = runId;
                            ticket.UserId = _o.UserId;
                            ticket.SubmittedAt = Json.Now(DateTimeOffset.Now);
                            await PutJsonAsync(MailboxKeys.Submitted(runId), ticket, ct).ConfigureAwait(false);
                            _ui.Notify("Ticket submitted",
                                "Your ticket was sent to the Genie support team. You will get an email with the ticket number.");
                        }
                        return exitCode;

                    case ResultChoice.EmailSupport:
                        _ui.OpenEmail(_cfg.SupportEmail, $"Genie Bot problem – {task} – run {runId}",
                            $"Task: {task}\r\nRun: {runId}\r\nTime: {Json.Now(DateTimeOffset.Now)}\r\n\r\nWhat happened:\r\n");
                        return exitCode;

                    default:
                        return exitCode;
                }
            }
        }

        // ── steps ──────────────────────────────────────────────────────────────────────────

        /// <summary>Returns pre-flight info, or null when the user cancelled.</summary>
        async Task<PreflightInfo?> PreflightAsync(CancellationToken ct)
        {
            var info = new PreflightInfo();
            if (!_cfg.PreflightEnabled) return info;
            List<DependencyStatus> down;
            try
            {
                down = await DownDependenciesAsync(ct).ConfigureAwait(false);
                info.Checked = true;
            }
            catch (Exception e) when (!(e is OperationCanceledException))
            {
                Trace.Add("pre-flight skipped: " + e.GetType().Name);
                return info; // never block a run because the check failed
            }
            if (down.Count == 0) return info;
            info.OpenDependencies = down.Select(d => d.Name).ToList();

            if (_o.Unattended)
            {
                var back = await PollUntilAsync(async c => (await DownDependenciesAsync(c).ConfigureAwait(false)).Count == 0,
                    TimeSpan.FromSeconds(_cfg.RecoveryPollSeconds), TimeSpan.FromMinutes(_cfg.MaxWaitForRecoveryMinutes), ct)
                    .ConfigureAwait(false);
                info.UserChoice = back ? "waited" : "ran_anyway_after_wait";
                return info;
            }
            var choice = await _ui.AskPreflightAsync(_o.Launch.Task, down, ct).ConfigureAwait(false);
            if (choice == PreflightChoice.Cancel) return null;
            if (choice == PreflightChoice.Wait)
            {
                var ok = await _ui.WaitAsync("Waiting for " + string.Join(", ", info.OpenDependencies),
                    "Your task will start automatically when it is available again.",
                    async c => (await DownDependenciesAsync(c).ConfigureAwait(false)).Count == 0,
                    TimeSpan.FromSeconds(_cfg.RecoveryPollSeconds), TimeSpan.FromMinutes(_cfg.MaxWaitForRecoveryMinutes), ct)
                    .ConfigureAwait(false);
                if (!ok) return null;
                info.UserChoice = "waited";
            }
            else info.UserChoice = "ran_anyway";
            return info;
        }

        async Task<List<DependencyStatus>> DownDependenciesAsync(CancellationToken ct)
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(TimeSpan.FromSeconds(_cfg.PreflightTimeoutSeconds));
            var text = await _mailbox.GetTextAsync(MailboxKeys.Dependencies, cts.Token).ConfigureAwait(false);
            if (text == null) return new List<DependencyStatus>();
            var doc = Json.Deserialize<DependenciesDoc>(text);
            if (doc.PilotMode == "shadow") return new List<DependencyStatus>(); // shadow: warn nobody
            return doc.Dependencies.Where(d => d.IsDown && d.UsedBy(_o.Launch.Task)).ToList();
        }

        async Task<(RunResult, LogTailer)> RunOnceAsync(CancellationToken ct)
        {
            var started = _clock.UtcNow;
            var markers = _task.WriteStepMarkers ?? _cfg.WriteStepMarkers;
            var log = new LogTailer(_o.LogFolder, _task.LogPattern, started, markers);
            IBotProcess process;
            try
            {
                process = _launcher.Start(_o.Launch);
            }
            catch (Exception e) when (!(e is OperationCanceledException))
            {
                Trace.Add("launch failed: " + e.GetType().Name);
                return (new RunResult { Failure = FailureType.LaunchFailed, StartedUtc = started, EndedUtc = _clock.UtcNow }, log);
            }
            var monitor = new RunMonitor(_clock, TimeSpan.FromMilliseconds(_cfg.PollIntervalMs),
                TimeSpan.FromMinutes(_task.HangMinutes ?? _cfg.HangMinutes),
                TimeSpan.FromSeconds(_task.StuckAfterErrorSeconds ?? _cfg.StuckAfterErrorSeconds), _cfg.ReportErrorsOnSuccess)
            { Delay = Delay };
            return (await monitor.WatchAsync(process, log, started, ct).ConfigureAwait(false), log);
        }

        RunMeta BuildMeta(string runId, string? parent, RunResult r, LogTailer log, PreflightInfo preflight) => new RunMeta
        {
            RunId = runId, ParentRunId = parent, Bot = _o.Launch.Task, BotVersion = log.BotVersion,
            UserId = _o.UserId, Machine = _o.Machine, Mode = Mode,
            StartedAt = Json.Now(r.StartedUtc.ToLocalTime()), EndedAt = Json.Now(r.EndedUtc.ToLocalTime()),
            ExitCode = r.ExitCode, FailureType = FailureTypeNames.ToWire(r.Failure),
            LastStep = log.LastStep, WriteStepReached = log.WriteStepReached, Preflight = preflight,
            GuardVersion = _o.GuardVersion,
        };

        async Task ReportAsync(RunMeta meta, LogTailer log, CancellationToken ct)
        {
            var bytes = log.ReadRunLog(_cfg.MaxUploadBytes);
            await _mailbox.PutAsync(MailboxKeys.IncomingLog(meta.RunId), bytes, "text/plain", ct).ConfigureAwait(false);
            // meta.json LAST – it tells the central service the upload is complete
            await PutJsonAsync(MailboxKeys.IncomingMeta(meta.RunId), meta, ct).ConfigureAwait(false);
        }

        async Task<StatusDoc?> WaitForStatusAsync(string runId, CancellationToken ct)
        {
            StatusDoc? found = null;
            await PollUntilAsync(async c =>
            {
                var text = await _mailbox.GetTextAsync(MailboxKeys.Status(runId), c).ConfigureAwait(false);
                if (text == null) return false;
                found = Json.Deserialize<StatusDoc>(text);
                return true;
            }, TimeSpan.FromSeconds(_cfg.StatusPollSeconds), TimeSpan.FromSeconds(_cfg.StatusTimeoutSeconds), ct).ConfigureAwait(false);
            return found;
        }

        bool CanAutoRerun(StatusDoc s, int autoReruns) =>
            s.Rerun.Allowed && (s.Rerun.Mode == "auto" || s.Rerun.Mode == "on_recovery")
            && s.KillSwitch.AutoRerun && _cfg.AutoRerun && autoReruns < _cfg.MaxAutoReruns
            && !s.AiGenerated; // the AI only advises – never an automatic action on its answer

        async Task<bool> WaitForRecoveryAsync(StatusDoc s, CancellationToken ct)
        {
            var name = s.DependencyIncident?.Dependency ?? "";
            async Task<bool> Back(CancellationToken c)
            {
                var text = await _mailbox.GetTextAsync(MailboxKeys.Dependencies, c).ConfigureAwait(false);
                if (text == null) return false;
                var dep = Json.Deserialize<DependenciesDoc>(text).Dependencies.FirstOrDefault(d => d.Name == name);
                return dep == null || !dep.IsDown;
            }
            var every = TimeSpan.FromSeconds(_cfg.RecoveryPollSeconds);
            var max = TimeSpan.FromMinutes(_cfg.MaxWaitForRecoveryMinutes);
            return _o.Unattended
                ? await PollUntilAsync(Back, every, max, ct).ConfigureAwait(false)
                : await _ui.WaitAsync($"Waiting for {name}", "Your task will rerun automatically when it is back. You can close this window to stop waiting.",
                                      Back, every, max, ct).ConfigureAwait(false);
        }

        async Task<bool> PollUntilAsync(Func<CancellationToken, Task<bool>> condition, TimeSpan every, TimeSpan max, CancellationToken ct)
        {
            var deadline = _clock.UtcNow + max;
            while (true)
            {
                try { if (await condition(ct).ConfigureAwait(false)) return true; }
                catch (Exception e) when (!(e is OperationCanceledException)) { Trace.Add("poll error: " + e.GetType().Name); }
                if (_clock.UtcNow >= deadline) return false;
                await Delay(every, ct).ConfigureAwait(false);
            }
        }

        async Task WriteOutcomeAsync(string failedRunId, string rerunRunId, string result, string trigger, int? exitCode, CancellationToken ct)
        {
            try
            {
                await PutJsonAsync(MailboxKeys.Outcome(failedRunId), new OutcomeDoc
                {
                    RunId = failedRunId, RerunRunId = rerunRunId, Result = result, Trigger = trigger,
                    ExitCode = exitCode, At = Json.Now(DateTimeOffset.Now),
                }, ct).ConfigureAwait(false);
            }
            catch (Exception e) when (!(e is OperationCanceledException)) { Trace.Add("outcome upload failed: " + e.GetType().Name); }
        }

        Task PutJsonAsync(string key, object doc, CancellationToken ct) =>
            _mailbox.PutAsync(key, Encoding.UTF8.GetBytes(Json.Serialize(doc)), "application/json", ct);
    }
}
