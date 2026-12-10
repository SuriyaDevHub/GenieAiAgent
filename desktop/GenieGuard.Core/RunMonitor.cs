using System;
using System.Threading;
using System.Threading.Tasks;

namespace GenieGuard.Core
{
    /// <summary>The bot process GenieGuard started. GenieGuard only ever stops THIS process (and its children).</summary>
    public interface IBotProcess
    {
        bool HasExited { get; }
        int? ExitCode { get; }
        /// <summary>Stop the process tree started by GenieGuard. Never touches other processes (ICON, Excel…).</summary>
        void KillTree();
    }

    public interface IBotLauncher
    {
        IBotProcess Start(LaunchSpec spec);
    }

    public sealed class LaunchSpec
    {
        public string Task { get; set; } = "";
        public string ExePath { get; set; } = "";
        public string Arguments { get; set; } = "";
        public string WorkingDirectory { get; set; } = "";
    }

    public interface IClock { DateTime UtcNow { get; } }
    public sealed class SystemClock : IClock { public DateTime UtcNow => DateTime.UtcNow; }

    public sealed class RunResult
    {
        public FailureType Failure { get; set; }
        public int? ExitCode { get; set; }
        public DateTime StartedUtc { get; set; }
        public DateTime EndedUtc { get; set; }
        public bool Killed { get; set; }
        public bool Failed => Failure != FailureType.None;
    }

    /// <summary>
    /// Watches one bot run on a background thread. The bot's automation blocks its own window ("Not responding" is
    /// normal for these bots), so a hang is detected from the LOG: no new line for HangMinutes, or an error followed
    /// by silence for StuckAfterErrorSeconds (the frozen-window-after-error case).
    /// </summary>
    public sealed class RunMonitor
    {
        readonly IClock _clock;
        readonly TimeSpan _poll, _hang, _stuckAfterError;
        readonly bool _reportErrorsOnSuccess;

        public RunMonitor(IClock clock, TimeSpan poll, TimeSpan hang, TimeSpan stuckAfterError, bool reportErrorsOnSuccess)
        {
            _clock = clock; _poll = poll; _hang = hang; _stuckAfterError = stuckAfterError;
            _reportErrorsOnSuccess = reportErrorsOnSuccess;
        }

        public async Task<RunResult> WatchAsync(IBotProcess process, LogTailer log, DateTime startedUtc, CancellationToken ct)
        {
            var result = new RunResult { StartedUtc = startedUtc };
            while (true)
            {
                var now = _clock.UtcNow;
                SafePoll(log, now);
                if (process.HasExited)
                {
                    SafePoll(log, now); // pick up the last lines
                    result.ExitCode = process.ExitCode;
                    result.Failure = Classify(process.ExitCode, log);
                    break;
                }
                var quiet = now - log.LastActivityUtc;
                if (log.LastRecordIsError && quiet >= _stuckAfterError)
                {
                    result.Failure = FailureType.StuckAfterError;
                    break;
                }
                if (quiet >= _hang)
                {
                    result.Failure = FailureType.Hang;
                    break;
                }
                await Delay(_poll, ct).ConfigureAwait(false);
            }
            if (result.Failure == FailureType.Hang || result.Failure == FailureType.StuckAfterError)
            {
                try { process.KillTree(); result.Killed = true; } catch { /* already gone */ }
            }
            result.EndedUtc = _clock.UtcNow;
            return result;
        }

        FailureType Classify(int? exitCode, LogTailer log)
        {
            if (exitCode == 0)
                return _reportErrorsOnSuccess && log.ErrorCount > 0 ? FailureType.ErrorExit : FailureType.None;
            // unhandled .NET exception / access violation → crash
            if (exitCode == unchecked((int)0xE0434352) || exitCode == unchecked((int)0xC0000005) || exitCode == unchecked((int)0xC0000409))
                return FailureType.Crash;
            return FailureType.ErrorExit;
        }

        static void SafePoll(LogTailer log, DateTime now)
        {
            try { log.Poll(now); } catch (System.IO.IOException) { /* file briefly locked – next poll */ }
            catch (UnauthorizedAccessException) { }
        }

        /// <summary>Overridable for tests.</summary>
        public Func<TimeSpan, CancellationToken, Task> Delay { get; set; } = (t, ct) => Task.Delay(t, ct);
    }
}
