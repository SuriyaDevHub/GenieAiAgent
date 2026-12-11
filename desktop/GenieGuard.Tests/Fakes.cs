using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using GenieGuard.Core;

namespace GenieGuard.Tests
{
    public sealed class FakeClock : IClock
    {
        public DateTime UtcNow { get; set; } = DateTime.UtcNow;
    }

    /// <summary>A scripted bot run: log lines appear and the process exits at given seconds after start.</summary>
    public sealed class BotScript
    {
        public List<(double At, string Line)> Lines { get; } = new List<(double, string)>();
        public double? ExitAt { get; set; }
        public int ExitCode { get; set; }

        public BotScript Log(double at, string level, string msg)
        {
            Lines.Add((at, $"5/20/2026 2:17:{(int)at % 60:00} AM\t[{level}] : {msg};"));
            return this;
        }
        public BotScript Raw(double at, string line) { Lines.Add((at, line)); return this; }
        public BotScript Exit(double at, int code) { ExitAt = at; ExitCode = code; return this; }
    }

    public sealed class FakeProcess : IBotProcess
    {
        readonly BotScript _script; readonly string _logFile; readonly FakeClock _clock; readonly DateTime _start;
        int _written;
        public bool Killed { get; private set; }
        public FakeProcess(BotScript s, string logFile, FakeClock clock) { _script = s; _logFile = logFile; _clock = clock; _start = clock.UtcNow; }

        public void Tick()
        {
            var t = (_clock.UtcNow - _start).TotalSeconds;
            var due = _script.Lines.Skip(_written).TakeWhile(l => l.At <= t).ToList();
            if (due.Count > 0)
            {
                File.AppendAllText(_logFile, string.Join("", due.Select(d => d.Line + "\r\n")), Encoding.UTF8);
                _written += due.Count;
            }
        }
        public bool HasExited => Killed || (_script.ExitAt.HasValue && (_clock.UtcNow - _start).TotalSeconds >= _script.ExitAt);
        public int? ExitCode => Killed ? -1 : HasExited ? _script.ExitCode : (int?)null;
        public void KillTree() => Killed = true;
    }

    public sealed class FakeLauncher : IBotLauncher
    {
        readonly Queue<BotScript> _scripts; readonly string _logFile; readonly FakeClock _clock;
        public List<FakeProcess> Started { get; } = new List<FakeProcess>();
        public FakeLauncher(IEnumerable<BotScript> scripts, string logFile, FakeClock clock)
        { _scripts = new Queue<BotScript>(scripts); _logFile = logFile; _clock = clock; }
        public FakeProcess? Current => Started.LastOrDefault();
        public IBotProcess Start(LaunchSpec spec)
        {
            var p = new FakeProcess(_scripts.Dequeue(), _logFile, _clock);
            Started.Add(p);
            p.Tick();
            return p;
        }
    }

    /// <summary>Folder mailbox + a fake central service that answers each upload with the next scripted status.</summary>
    public sealed class FakeCentral : IMailbox
    {
        public FolderMailbox Box { get; }
        public Queue<Func<string, StatusDoc?>> Answers { get; } = new Queue<Func<string, StatusDoc?>>();
        public List<string> Puts { get; } = new List<string>();
        public bool Fail { get; set; }
        public FakeCentral(string root) { Box = new FolderMailbox(root); }

        public async Task PutAsync(string key, byte[] data, string contentType, CancellationToken ct)
        {
            if (Fail) throw new IOException("network down");
            Puts.Add(key);
            await Box.PutAsync(key, data, contentType, ct);
            if (key.EndsWith("/meta.json") && Answers.Count > 0)
            {
                var meta = Json.Deserialize<RunMeta>(Encoding.UTF8.GetString(data));
                var status = Answers.Dequeue()(meta.RunId);
                if (status != null)
                {
                    status.RunId = meta.RunId;
                    await Box.PutAsync(MailboxKeys.Status(meta.RunId), Encoding.UTF8.GetBytes(Json.Serialize(status)), "application/json", ct);
                }
            }
        }

        public Task<string?> GetTextAsync(string key, CancellationToken ct)
        {
            if (Fail) throw new IOException("network down");
            return Box.GetTextAsync(key, ct);
        }

        public T Read<T>(string key) => Json.Deserialize<T>(Box.GetTextAsync(key, CancellationToken.None).Result!);
        public string? Text(string key) => Box.GetTextAsync(key, CancellationToken.None).Result;
        public string PilotMode { get; set; } = "live";

        public void SetDependencies(params DependencyStatus[] deps) =>
            Box.PutAsync(MailboxKeys.Dependencies, Encoding.UTF8.GetBytes(Json.Serialize(
                             new DependenciesDoc { Dependencies = deps.ToList(), PilotMode = PilotMode })),
                         "application/json", CancellationToken.None).Wait();
    }

    public sealed class ScriptedUi : IGuardUi
    {
        public PreflightChoice Preflight { get; set; } = PreflightChoice.RunAnyway;
        public Queue<ResultChoice> Results { get; } = new Queue<ResultChoice>();
        public ResultChoice Fallback { get; set; } = ResultChoice.Close;
        public TicketSubmission? Ticket { get; set; }
        public List<string> Shown { get; } = new List<string>();
        public List<ResultOptions> Options { get; } = new List<ResultOptions>();
        public Func<TimeSpan, CancellationToken, Task>? Delay { get; set; }

        public Task<PreflightChoice> AskPreflightAsync(string task, IReadOnlyList<DependencyStatus> down, CancellationToken ct)
        { Shown.Add("preflight:" + string.Join(",", down.Select(d => d.Name))); return Task.FromResult(Preflight); }
        public IDisposable ShowBusy(string title, string message) { Shown.Add("busy"); return new Noop(); }
        public Task<ResultChoice> ShowResultAsync(StatusDoc status, ResultOptions options, CancellationToken ct)
        { Shown.Add("result:" + status.Category); Options.Add(options); return Task.FromResult(Results.Count > 0 ? Results.Dequeue() : ResultChoice.Close); }
        public Task<ResultChoice> ShowFallbackAsync(string runId, string reason, CancellationToken ct)
        { Shown.Add("fallback"); return Task.FromResult(Fallback); }
        public Task<TicketSubmission?> ReviewTicketAsync(StatusDoc? status, RunMeta meta, CancellationToken ct)
        { Shown.Add("ticket"); return Task.FromResult(Ticket); }
        public async Task<bool> WaitAsync(string title, string message, Func<CancellationToken, Task<bool>> condition, TimeSpan every, TimeSpan max, CancellationToken ct)
        {
            Shown.Add("wait:" + title);
            for (var i = 0; i < 1000; i++)
            {
                if (await condition(ct)) return true;
                await Delay!(every, ct);
            }
            return false;
        }
        public void Notify(string title, string message) => Shown.Add("notify:" + title);
        public void OpenEmail(string to, string subject, string body) => Shown.Add("email:" + subject);
        sealed class Noop : IDisposable { public void Dispose() { } }
    }
}
