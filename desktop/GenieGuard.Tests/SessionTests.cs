using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using GenieGuard.Core;
using Xunit;

namespace GenieGuard.Tests
{
    public sealed class Harness : IDisposable
    {
        public string Root { get; } = Path.Combine(Path.GetTempPath(), "gg-" + Guid.NewGuid().ToString("N"));
        public string LogDir => Path.Combine(Root, "task", "Logs");
        public string LogFile => Path.Combine(LogDir, "bot.log");
        public FakeClock Clock { get; } = new FakeClock();
        public FakeCentral Central { get; }
        public ScriptedUi Ui { get; } = new ScriptedUi();
        public GuardConfig Config { get; } = new GuardConfig
        {
            HangMinutes = 10, StuckAfterErrorSeconds = 120, StatusTimeoutSeconds = 60, StatusPollSeconds = 5,
            WriteStepMarkers = new List<string> { "Creating ICON record" }, SupportEmail = "support@example.com",
        };
        public LocalState State { get; }
        public bool Unattended { get; set; }
        public FakeLauncher? Launcher { get; private set; }
        public Action? OnTick { get; set; }
        int _ids;

        public Harness()
        {
            Directory.CreateDirectory(LogDir);
            Central = new FakeCentral(Path.Combine(Root, "mailbox"));
            State = new LocalState(Path.Combine(Root, "state.json"));
        }

        public GuardSession Session(params BotScript[] runs)
        {
            Launcher = new FakeLauncher(runs, LogFile, Clock);
            var s = new GuardSession(Config, new SessionOptions
            {
                Launch = new LaunchSpec { Task = "IM PROD", ExePath = "bot.exe" }, Unattended = Unattended,
                UserId = "12345678", Machine = "PC-01", LogFolder = LogDir,
            }, Central, Launcher, Ui, State, Clock)
            { Delay = Advance, NewRunId = () => $"run{++_ids:0000}abcd" };
            Ui.Delay = Advance;
            return s;
        }

        Task Advance(TimeSpan t, CancellationToken ct)
        {
            Clock.UtcNow += t;
            Launcher?.Current?.Tick();
            OnTick?.Invoke();
            return Task.CompletedTask;
        }

        public static StatusDoc Status(string category, string mode, bool allowed = true, bool ticket = false, bool ai = false, string dep = "") =>
            new StatusDoc
            {
                Category = category, Title = "t", Message = "m", AiGenerated = ai,
                Rerun = new RerunDecision { Allowed = allowed, Mode = mode },
                Ticket = new TicketDecision { Recommended = ticket },
                DependencyIncident = dep.Length > 0 ? new DependencyRef { Dependency = dep, Status = "OPEN" } : null,
            };

        public void Dispose() { try { Directory.Delete(Root, true); } catch { } }
    }

    public class SessionTests
    {
        static BotScript Ok() => new BotScript().Log(1, "INFO", "IM PROD Bot triggered").Log(3, "INFO", "Done").Exit(5, 0);
        static BotScript ErrorExit() => new BotScript()
            .Log(1, "INFO", "IM PROD Bot triggered").Log(2, "INFO", "Bot Version:Ver. 1.0.5.14")
            .Log(4, "INFO", "Checking duplicate for I=US0378331005")
            .Log(6, "ERROR", "System.TimeoutException: timed out").Raw(6, "   at Bot.Run() in C:\\src\\Bot.cs:line 4")
            .Exit(8, 1);

        static Task<int> Run(GuardSession s) => s.RunAsync(CancellationToken.None);

        [Fact]
        public async Task Successful_run_uploads_nothing()
        {
            using var h = new Harness();
            Assert.Equal(0, await Run(h.Session(Ok())));
            Assert.Empty(h.Central.Puts);
            Assert.DoesNotContain("busy", h.Ui.Shown);
        }

        [Fact]
        public async Task Error_exit_uploads_only_this_run_log_then_meta_and_shows_answer()
        {
            using var h = new Harness();
            File.WriteAllText(h.LogFile, "5/19/2026 1:00:00 AM\t[INFO] : yesterday's run;\r\n");
            h.Central.Answers.Enqueue(_ => Harness.Status("ENVIRONMENT", "offer"));
            Assert.Equal(1, await Run(h.Session(ErrorExit())));

            Assert.Equal(new[] { "incidents/incoming/run0001abcd/log.txt", "incidents/incoming/run0001abcd/meta.json" }, h.Central.Puts.Take(2));
            var log = h.Central.Text("incidents/incoming/run0001abcd/log.txt")!;
            Assert.DoesNotContain("yesterday", log);
            Assert.Contains("TimeoutException", log);
            var meta = h.Central.Read<RunMeta>("incidents/incoming/run0001abcd/meta.json");
            Assert.Equal("ERROR_EXIT", meta.FailureType);
            Assert.Equal("1.0.5.14", meta.BotVersion);
            Assert.Equal("Checking duplicate for I=US0378331005", meta.LastStep);
            Assert.False(meta.WriteStepReached);
            Assert.Equal("attended", meta.Mode);
            Assert.Contains("result:ENVIRONMENT", h.Ui.Shown);
            Assert.True(h.Ui.Options[0].CanRerun);
            Assert.False(h.Ui.Options[0].CanRaiseTicket);
        }

        [Fact]
        public async Task Frozen_window_after_error_is_killed_and_reported()
        {
            using var h = new Harness();
            h.Central.Answers.Enqueue(_ => Harness.Status("ENVIRONMENT", "offer"));
            var stuck = new BotScript().Log(1, "INFO", "Opening ICON")
                .Log(5, "ERROR", "TestStack.White.AutomationException: Couldn't find window").Raw(6, "   at X.Y()");
            await Run(h.Session(stuck));
            Assert.True(h.Launcher!.Started[0].Killed);
            Assert.Equal("STUCK_AFTER_ERROR", h.Central.Read<RunMeta>("incidents/incoming/run0001abcd/meta.json").FailureType);
            Assert.True((h.Clock.UtcNow - DateTime.UtcNow).TotalSeconds < 600, "detected within minutes, not the 10 min hang timeout");
        }

        [Fact]
        public async Task Silent_hang_is_killed_after_hang_timeout()
        {
            using var h = new Harness();
            h.Central.Answers.Enqueue(_ => Harness.Status("ENVIRONMENT", "offer"));
            await Run(h.Session(new BotScript().Log(1, "INFO", "Opening ICON")));
            Assert.True(h.Launcher!.Started[0].Killed);
            Assert.Equal("HANG", h.Central.Read<RunMeta>("incidents/incoming/run0001abcd/meta.json").FailureType);
        }

        [Fact]
        public async Task User_rerun_success_writes_outcome_and_clears_state()
        {
            using var h = new Harness();
            h.Central.Answers.Enqueue(_ => Harness.Status("ENVIRONMENT", "offer"));
            h.Ui.Results.Enqueue(ResultChoice.RerunNow);
            Assert.Equal(0, await Run(h.Session(ErrorExit(), Ok())));
            var outcome = h.Central.Read<OutcomeDoc>("incidents/outcome/run0001abcd.json");
            Assert.Equal("success", outcome.Result);
            Assert.Equal("run0002abcd", outcome.RerunRunId);
            Assert.Equal("user_button", outcome.Trigger);
            Assert.Null(h.State.Pending("IM PROD", h.Clock.UtcNow, TimeSpan.FromDays(1)));
            Assert.Contains("notify:Genie Bot", h.Ui.Shown);
        }

        [Fact]
        public async Task Unattended_auto_rerun_happens_once_only()
        {
            using var h = new Harness { Unattended = true };
            h.Central.Answers.Enqueue(_ => Harness.Status("ENVIRONMENT", "auto"));
            h.Central.Answers.Enqueue(_ => Harness.Status("ENVIRONMENT", "auto"));
            Assert.Equal(1, await Run(h.Session(ErrorExit(), ErrorExit())));
            Assert.Equal(2, h.Launcher!.Started.Count);
            Assert.Equal("failed", h.Central.Read<OutcomeDoc>("incidents/outcome/run0001abcd.json").Result);
            Assert.Equal("run0001abcd", h.Central.Read<RunMeta>("incidents/incoming/run0002abcd/meta.json").ParentRunId);
            Assert.Empty(h.Ui.Shown);
        }

        [Fact]
        public async Task Ai_answer_never_triggers_automatic_rerun()
        {
            using var h = new Harness { Unattended = true };
            h.Central.Answers.Enqueue(_ => Harness.Status("ENVIRONMENT", "auto", ai: true));
            await Run(h.Session(ErrorExit()));
            Assert.Single(h.Launcher!.Started);
        }

        [Fact]
        public async Task Kill_switch_and_disallowed_status_block_auto_rerun()
        {
            using var h = new Harness { Unattended = true };
            h.Central.Answers.Enqueue(_ => Harness.Status("ENVIRONMENT", "auto", allowed: false));
            await Run(h.Session(ErrorExit()));
            Assert.Single(h.Launcher!.Started);
        }

        [Fact]
        public async Task Outage_recovery_wait_reruns_when_dependency_is_back()
        {
            using var h = new Harness { Unattended = true };
            h.Config.PreflightEnabled = false;
            h.Central.SetDependencies(new DependencyStatus { Id = "PRICING_API", Name = "Pricing API", Status = "OPEN" });
            h.Central.Answers.Enqueue(_ => Harness.Status("EXTERNAL_DEPENDENCY", "on_recovery", dep: "Pricing API"));
            var recoverAt = h.Clock.UtcNow + TimeSpan.FromMinutes(20); // the API comes back 20 minutes later
            h.OnTick = () =>
            {
                if (h.Clock.UtcNow >= recoverAt)
                    h.Central.SetDependencies(new DependencyStatus { Id = "PRICING_API", Name = "Pricing API", Status = "OK" });
            };
            var code = await Run(h.Session(ErrorExit(), Ok()));
            Assert.Equal(0, code);
            Assert.Equal(2, h.Launcher!.Started.Count);
            Assert.Equal("auto", h.Central.Read<OutcomeDoc>("incidents/outcome/run0001abcd.json").Trigger);
            Assert.True(h.Clock.UtcNow >= recoverAt, "rerun only after recovery");
        }

        [Fact]
        public async Task Preflight_cancel_does_not_start_the_bot()
        {
            using var h = new Harness();
            h.Central.SetDependencies(new DependencyStatus { Id = "ICON", Name = "ICON application", Status = "OPEN", UsedByBots = { "IM PROD" } });
            h.Ui.Preflight = PreflightChoice.Cancel;
            await Run(h.Session(Ok()));
            Assert.Empty(h.Launcher!.Started);
            Assert.Contains("preflight:ICON application", h.Ui.Shown);
        }

        [Fact]
        public async Task Preflight_ignores_dependencies_of_other_bots_and_unreachable_mailbox()
        {
            using var h = new Harness();
            h.Central.SetDependencies(new DependencyStatus { Id = "X", Name = "Other", Status = "OPEN", UsedByBots = { "BOT_X" } });
            h.Ui.Preflight = PreflightChoice.Cancel;
            Assert.Equal(0, await Run(h.Session(Ok())));
            Assert.Single(h.Launcher!.Started);

            using var h2 = new Harness();
            h2.Central.Fail = true;
            Assert.Equal(0, await Run(h2.Session(Ok())));
        }

        [Fact]
        public async Task Shadow_answer_is_not_shown_and_never_reruns()
        {
            using var h = new Harness();
            h.Central.Answers.Enqueue(_ => { var st = Harness.Status("ENVIRONMENT", "offer"); st.Shadow = true; return st; });
            h.Ui.Fallback = ResultChoice.EmailSupport;
            Assert.Equal(1, await Run(h.Session(ErrorExit(), Ok())));
            Assert.Single(h.Launcher!.Started);
            Assert.Contains("fallback", h.Ui.Shown);
            Assert.DoesNotContain(h.Ui.Shown, x => x.StartsWith("result"));
            Assert.NotNull(h.Central.Read<RunMeta>("incidents/incoming/run0001abcd/meta.json")); // still reported

            using var u = new Harness { Unattended = true };
            u.Central.Answers.Enqueue(_ => { var st = Harness.Status("ENVIRONMENT", "auto"); st.Shadow = true; return st; });
            await Run(u.Session(ErrorExit(), Ok()));
            Assert.Single(u.Launcher!.Started);
        }

        [Fact]
        public async Task Shadow_mode_shows_no_outage_warning()
        {
            using var h = new Harness();
            h.Central.PilotMode = "shadow";
            h.Central.SetDependencies(new DependencyStatus { Id = "ICON", Name = "ICON application", Status = "OPEN", UsedByBots = { "IM PROD" } });
            h.Ui.Preflight = PreflightChoice.Cancel;
            Assert.Equal(0, await Run(h.Session(Ok())));
            Assert.Single(h.Launcher!.Started);
            Assert.DoesNotContain(h.Ui.Shown, x => x.StartsWith("preflight"));
        }

        [Fact]
        public async Task No_answer_shows_fallback_and_email_support()
        {
            using var h = new Harness();
            h.Ui.Fallback = ResultChoice.EmailSupport;
            Assert.Equal(1, await Run(h.Session(ErrorExit())));
            Assert.Contains("fallback", h.Ui.Shown);
            Assert.Contains(h.Ui.Shown, s => s.StartsWith("email:") && s.Contains("run0001abcd"));
        }

        [Fact]
        public async Task Unreachable_mailbox_still_returns_bot_exit_code()
        {
            using var h = new Harness();
            h.Central.Fail = true;
            Assert.Equal(1, await Run(h.Session(ErrorExit())));
            Assert.Contains("fallback", h.Ui.Shown);
        }

        [Fact]
        public async Task Raise_ticket_writes_submission()
        {
            using var h = new Harness();
            h.Central.Answers.Enqueue(_ => Harness.Status("BOT_DEFECT", "none", allowed: false, ticket: true));
            h.Ui.Results.Enqueue(ResultChoice.RaiseTicket);
            h.Ui.Ticket = new TicketSubmission { Comments = "Happened on 3 trades", Urgency = "urgent" };
            await Run(h.Session(ErrorExit()));
            var t = h.Central.Read<TicketSubmission>("incidents/submitted/run0001abcd.json");
            Assert.Equal("Happened on 3 trades", t.Comments);
            Assert.Equal("12345678", t.UserId);
            Assert.False(h.Ui.Options[0].CanRerun);
            Assert.True(h.Ui.Options[0].CanRaiseTicket);
            Assert.Contains("notify:Ticket submitted", h.Ui.Shown);
        }

        [Fact]
        public async Task Relaunch_later_is_linked_to_the_previous_failure()
        {
            using var h = new Harness();
            h.Central.Answers.Enqueue(_ => Harness.Status("DATA", "after_user_fix", allowed: false));
            await Run(h.Session(ErrorExit()));               // user closes, fixes the input file…
            h.Clock.UtcNow += TimeSpan.FromMinutes(30);
            await Run(h.Session(Ok()));                      // …and starts the task again from the wrapper
            var o = h.Central.Read<OutcomeDoc>("incidents/outcome/run0001abcd.json");
            Assert.Equal("success", o.Result);
            Assert.Equal("user_relaunch", o.Trigger);
        }

        [Fact]
        public async Task Write_step_is_reported()
        {
            using var h = new Harness();
            h.Central.Answers.Enqueue(_ => Harness.Status("UNKNOWN", "none", allowed: false, ticket: true));
            var s = new BotScript().Log(1, "INFO", "Creating ICON record for X").Log(2, "ERROR", "System.Exception: boom").Exit(3, 1);
            await Run(h.Session(s));
            var m = h.Central.Read<RunMeta>("incidents/incoming/run0001abcd/meta.json");
            Assert.True(m.WriteStepReached);
            Assert.Equal("Creating ICON record for X", m.LastStep); // first line of a new UTF-8 file (BOM) is read
        }

        [Fact]
        public void Status_from_central_service_deserialises()
        {
            const string json = @"{""schema"":1,""run_id"":""run0001abcd"",""state"":""DIAGNOSED"",""category"":""ENVIRONMENT"",
              ""owner"":""You (your PC)"",""source"":""rule"",""verified"":true,""ai_generated"":false,
              ""title"":""The bot could not find the application window"",""message"":""m"",""user_steps"":[""a"",""b""],
              ""dependency_incident"":null,""rerun"":{""allowed"":true,""mode"":""offer"",""delay_s"":0,""reason"":""r""},
              ""ticket"":{""recommended"":false,""auto_submit"":false,""key"":null,""reason"":""""},
              ""kill_switch"":{""auto_rerun"":true},""support"":{""fallback"":""x""},""generated_at"":""2026-12-10T22:32:18+00:00""}";
            var s = Json.Deserialize<StatusDoc>(json);
            Assert.Equal("offer", s.Rerun.Mode);
            Assert.Equal(2, s.UserSteps.Count);
            Assert.True(s.KillSwitch.AutoRerun);
        }
    }
}
