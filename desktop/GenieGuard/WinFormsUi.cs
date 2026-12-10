using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using GenieGuard.Core;

namespace GenieGuard
{
    /// <summary>
    /// All dialogs. Calls arrive on the session's background thread and are marshalled to the UI thread.
    /// In unattended mode nothing is shown.
    /// </summary>
    sealed class WinFormsUi : IGuardUi, IDisposable
    {
        readonly bool _silent;
        readonly Control _host;
        readonly NotifyIcon _tray;
        public ApplicationContext Context { get; } = new ApplicationContext();

        public WinFormsUi(bool silent)
        {
            _silent = silent;
            _host = new Control();
            _host.CreateControl(); // binds the handle to the UI thread
            _ = _host.Handle;
            _tray = new NotifyIcon { Icon = SystemIcons.Shield, Text = "GenieGuard – watching your Genie Bot task", Visible = !silent };
        }

        public void Exit() => OnUi(() => { _tray.Visible = false; Context.ExitThread(); });

        void OnUi(Action a)
        {
            if (_host.InvokeRequired) _host.BeginInvoke(a); else a();
        }

        Task<T> Dialog<T>(Func<Form> make, Func<Form, T> result, T silentDefault)
        {
            if (_silent) return Task.FromResult(silentDefault);
            var tcs = new TaskCompletionSource<T>(TaskCreationOptions.RunContinuationsAsynchronously);
            OnUi(() =>
            {
                try
                {
                    using var f = make();
                    f.ShowDialog();
                    tcs.SetResult(result(f));
                }
                catch (Exception e) { tcs.SetException(e); }
            });
            return tcs.Task;
        }

        public Task<PreflightChoice> AskPreflightAsync(string task, IReadOnlyList<DependencyStatus> down, CancellationToken ct) =>
            Dialog<PreflightChoice>(() => new PreflightForm(task, down), f => ((PreflightForm)f).Choice, PreflightChoice.RunAnyway);

        public IDisposable ShowBusy(string title, string message)
        {
            if (_silent) return new Noop();
            BusyForm? form = null;
            OnUi(() => { form = new BusyForm(title, message); form.Show(); });
            return new Closer(() => OnUi(() => { form?.Close(); form?.Dispose(); }));
        }

        public Task<ResultChoice> ShowResultAsync(StatusDoc status, ResultOptions options, CancellationToken ct) =>
            Dialog<ResultChoice>(() => new ResultForm(status, options), f => ((ResultForm)f).Choice, ResultChoice.Close);

        public Task<ResultChoice> ShowFallbackAsync(string runId, string reason, CancellationToken ct)
        {
            var status = new StatusDoc
            {
                Category = "UNKNOWN", Title = "The task stopped",
                Message = reason + " You can contact Prod Support by email – the run number is filled in for you.",
                Owner = "Prod Support",
            };
            var options = new ResultOptions { CanRerun = true, RerunLabel = "Rerun now", CanRaiseTicket = false };
            return ShowResultAsync(status, options, ct);
        }

        public Task<TicketSubmission?> ReviewTicketAsync(StatusDoc? status, RunMeta meta, CancellationToken ct) =>
            Dialog<TicketSubmission?>(() => new TicketForm(status, meta), f => ((TicketForm)f).Submission, null);

        public Task<bool> WaitAsync(string title, string message, Func<CancellationToken, Task<bool>> condition,
                                    TimeSpan every, TimeSpan max, CancellationToken ct) =>
            _silent ? Task.FromResult(false)
                    : Dialog<bool>(() => new WaitForm(title, message, condition, every, max), f => ((WaitForm)f).Met, false);

        public void Notify(string title, string message)
        {
            if (_silent) return;
            OnUi(() => _tray.ShowBalloonTip(8000, title, message, ToolTipIcon.Info));
            Thread.Sleep(1500); // let the balloon appear before the process exits
        }

        public void OpenEmail(string to, string subject, string body)
        {
            if (_silent) return;
            var url = $"mailto:{Uri.EscapeDataString(to)}?subject={Uri.EscapeDataString(subject)}&body={Uri.EscapeDataString(body)}";
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
            catch (Exception) { OnUi(() => MessageBox.Show($"Please email {to} and mention: {subject}", "Contact Prod Support")); }
        }

        public void Dispose() { _tray.Dispose(); _host.Dispose(); }

        sealed class Noop : IDisposable { public void Dispose() { } }
        sealed class Closer : IDisposable
        {
            readonly Action _a; public Closer(Action a) { _a = a; }
            public void Dispose() => _a();
        }
    }

    // ── shared look ──────────────────────────────────────────────────────────────────────
    static class Look
    {
        public static readonly Font Title = new Font("Segoe UI", 12f, FontStyle.Bold);
        public static readonly Font Body = new Font("Segoe UI", 10f);
        public static readonly Font Small = new Font("Segoe UI", 9f);

        public static (Color Band, string Who) ForCategory(string category) => category switch
        {
            "EXTERNAL_DEPENDENCY" => (Color.FromArgb(0xC2, 0x5E, 0x00), "Not a bot problem – a system the bot uses is down"),
            "ENVIRONMENT" => (Color.FromArgb(0x10, 0x7C, 0x10), "Something on your PC – you can fix it"),
            "ACCESS" => (Color.FromArgb(0x10, 0x7C, 0x10), "Your login or access"),
            "DATA" => (Color.FromArgb(0x10, 0x7C, 0x10), "The input data"),
            "BOT_DEFECT" => (Color.FromArgb(0xB1, 0x0E, 0x1C), "A Genie bot problem – for the Genie support team"),
            _ => (Color.FromArgb(0x61, 0x61, 0x61), "Not identified yet"),
        };

        public static FlowLayoutPanel Stack(int width) => new FlowLayoutPanel
        {
            FlowDirection = FlowDirection.TopDown, WrapContents = false, AutoSize = true, Width = width, Dock = DockStyle.Fill,
        };

        public static Label Text(string text, int width, Font? font = null, Color? color = null) => new Label
        {
            Text = text, AutoSize = true, MaximumSize = new Size(width, 0), Font = font ?? Body,
            ForeColor = color ?? Color.FromArgb(0x24, 0x24, 0x24), Margin = new Padding(0, 4, 0, 4),
        };

        public static FlowLayoutPanel Buttons(int width) => new FlowLayoutPanel
        {
            FlowDirection = FlowDirection.RightToLeft, AutoSize = true, Width = width, Margin = new Padding(0, 12, 0, 0),
        };

        public static Button Button(string text, Action onClick, bool primary = false)
        {
            var b = new Button
            {
                Text = text, AutoSize = true, MinimumSize = new Size(110, 34), Padding = new Padding(8, 2, 8, 2),
                FlatStyle = FlatStyle.System, Margin = new Padding(8, 0, 0, 0),
            };
            b.Click += (_, __) => onClick();
            if (primary) b.Font = new Font(Body, FontStyle.Bold);
            return b;
        }
    }

    sealed class BusyForm : Form
    {
        public BusyForm(string title, string message)
        {
            Text = title; Width = 460; FormBorderStyle = FormBorderStyle.FixedDialog; ControlBox = false;
            StartPosition = FormStartPosition.CenterScreen; TopMost = true; AutoSize = true; Padding = new Padding(16);
            BackColor = Color.White; Font = Look.Body; AutoSizeMode = AutoSizeMode.GrowAndShrink;
            var s = Look.Stack(420);
            s.Controls.Add(Look.Text(message, 420));
            s.Controls.Add(new ProgressBar { Style = ProgressBarStyle.Marquee, Width = 420, Height = 14, Margin = new Padding(0, 8, 0, 0) });
            Controls.Add(s);
        }
    }

    sealed class PreflightForm : Form
    {
        public PreflightChoice Choice { get; private set; } = PreflightChoice.Cancel;

        public PreflightForm(string task, IReadOnlyList<DependencyStatus> down)
        {
            Text = "Genie Bot – before you start"; StartPosition = FormStartPosition.CenterScreen; TopMost = true;
            FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = MinimizeBox = false; BackColor = Color.White;
            Font = Look.Body; Padding = new Padding(16); AutoSize = true; AutoSizeMode = AutoSizeMode.GrowAndShrink;
            const int w = 480;
            var s = Look.Stack(w);
            var names = string.Join(", ", down.Select(d => d.Name));
            s.Controls.Add(Look.Text($"{names} is not available right now", w, Look.Title, Color.FromArgb(0xC2, 0x5E, 0x00)));
            foreach (var d in down.Where(d => !string.IsNullOrEmpty(d.Message)))
                s.Controls.Add(Look.Text(d.Message + (d.Since != null ? $" (since {Since(d.Since)})" : ""), w, Look.Small));
            s.Controls.Add(Look.Text($"The task \"{task}\" uses it, so it will probably fail if you start it now. " +
                                     "This is not a problem with the bot or your PC.", w));
            var b = Look.Buttons(w);
            b.Controls.Add(Look.Button("Cancel", () => Done(PreflightChoice.Cancel)));
            b.Controls.Add(Look.Button("Start anyway", () => Done(PreflightChoice.RunAnyway)));
            b.Controls.Add(Look.Button("Wait and start automatically", () => Done(PreflightChoice.Wait), primary: true));
            s.Controls.Add(b);
            Controls.Add(s);
        }

        static string Since(string iso) => DateTimeOffset.TryParse(iso, out var t) ? t.ToLocalTime().ToString("HH:mm") : iso;
        void Done(PreflightChoice c) { Choice = c; Close(); }
    }

    sealed class ResultForm : Form
    {
        public ResultChoice Choice { get; private set; } = ResultChoice.Close;

        public ResultForm(StatusDoc st, ResultOptions o)
        {
            Text = "Genie Bot – what happened"; StartPosition = FormStartPosition.CenterScreen; TopMost = true;
            FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = MinimizeBox = false; BackColor = Color.White;
            Font = Look.Body; Padding = new Padding(0, 0, 0, 16); AutoSize = true; AutoSizeMode = AutoSizeMode.GrowAndShrink;
            const int w = 520;
            var (band, who) = Look.ForCategory(st.Category);
            var outer = Look.Stack(w + 32);
            var header = new Panel { BackColor = band, Width = w + 32, Height = 44, Margin = new Padding(0) };
            header.Controls.Add(new Label
            {
                Text = who, ForeColor = Color.White, Font = new Font(Look.Body, FontStyle.Bold), AutoSize = false,
                Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft, Padding = new Padding(16, 0, 0, 0),
            });
            outer.Controls.Add(header);

            var s = Look.Stack(w);
            s.Margin = new Padding(16, 12, 16, 0);
            if (st.AiGenerated)
                s.Controls.Add(Look.Text("AI suggestion – not yet verified by Prod Support", w, Look.Small, Color.FromArgb(0x8A, 0x57, 0x00)));
            if (o.IsRepeat)
                s.Controls.Add(Look.Text("The same task failed again after the rerun.", w, Look.Small, Color.FromArgb(0xB1, 0x0E, 0x1C)));
            s.Controls.Add(Look.Text(st.Title, w, Look.Title));
            s.Controls.Add(Look.Text(st.Message, w));
            if (st.UserSteps.Count > 0)
            {
                s.Controls.Add(Look.Text("What to do:", w, new Font(Look.Body, FontStyle.Bold)));
                for (var i = 0; i < st.UserSteps.Count; i++)
                    s.Controls.Add(Look.Text($"{i + 1}.  {st.UserSteps[i]}", w));
            }
            if (!string.IsNullOrEmpty(st.Rerun.Reason) && st.Rerun.Mode != "offer")
                s.Controls.Add(Look.Text(st.Rerun.Reason, w, Look.Small, Color.FromArgb(0x61, 0x61, 0x61)));
            if (!string.IsNullOrEmpty(st.Owner))
                s.Controls.Add(Look.Text("Who fixes it: " + st.Owner, w, Look.Small, Color.FromArgb(0x61, 0x61, 0x61)));

            var b = Look.Buttons(w);
            b.Controls.Add(Look.Button("Close", () => Done(ResultChoice.Close)));
            if (!o.CanRaiseTicket) b.Controls.Add(Look.Button("Email support", () => Done(ResultChoice.EmailSupport)));
            if (o.CanRaiseTicket) b.Controls.Add(Look.Button("Review and raise ticket", () => Done(ResultChoice.RaiseTicket), primary: !o.CanRerun));
            if (o.CanRerun) b.Controls.Add(Look.Button(o.RerunLabel, () => Done(ResultChoice.RerunNow), primary: true));
            s.Controls.Add(b);
            outer.Controls.Add(s);
            Controls.Add(outer);
        }

        void Done(ResultChoice c) { Choice = c; Close(); }
    }

    sealed class TicketForm : Form
    {
        public TicketSubmission? Submission { get; private set; }

        public TicketForm(StatusDoc? st, RunMeta meta)
        {
            Text = "Genie Bot – raise a ticket"; StartPosition = FormStartPosition.CenterScreen; TopMost = true;
            FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = MinimizeBox = false; BackColor = Color.White;
            Font = Look.Body; Padding = new Padding(16); AutoSize = true; AutoSizeMode = AutoSizeMode.GrowAndShrink;
            const int w = 520;
            var s = Look.Stack(w);
            s.Controls.Add(Look.Text("We have filled in the ticket for you", w, Look.Title));
            s.Controls.Add(Look.Text("The bot log and the details below are attached automatically. Add anything that helps the Genie team.", w, Look.Small));
            var summary = new TextBox
            {
                Multiline = true, ReadOnly = true, Width = w, Height = 110, ScrollBars = ScrollBars.Vertical, BackColor = Color.FromArgb(0xFA, 0xFA, 0xFA),
                Text = $"Task: {meta.Bot}\r\nRun: {meta.RunId}\r\nWhen: {meta.EndedAt}\r\nWhat happened: {st?.Title}\r\n{st?.Message}",
            };
            s.Controls.Add(summary);
            s.Controls.Add(Look.Text("What were you doing? Anything else we should know? (optional)", w));
            var comments = new TextBox { Multiline = true, Width = w, Height = 90, ScrollBars = ScrollBars.Vertical, MaxLength = 2000 };
            s.Controls.Add(comments);
            s.Controls.Add(Look.Text("How urgent is it?", w));
            var urgency = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Width = 300 };
            urgency.Items.AddRange(new object[] { "Normal", "Urgent – it blocks my work today" });
            urgency.SelectedIndex = 0;
            s.Controls.Add(urgency);
            var b = Look.Buttons(w);
            b.Controls.Add(Look.Button("Cancel", Close));
            b.Controls.Add(Look.Button("Submit ticket", () =>
            {
                Submission = new TicketSubmission { Comments = comments.Text.Trim(), Urgency = urgency.SelectedIndex == 1 ? "urgent" : "normal" };
                Close();
            }, primary: true));
            s.Controls.Add(b);
            Controls.Add(s);
        }
    }

    sealed class WaitForm : Form
    {
        readonly CancellationTokenSource _cts = new CancellationTokenSource();
        public bool Met { get; private set; }

        public WaitForm(string title, string message, Func<CancellationToken, Task<bool>> condition, TimeSpan every, TimeSpan max)
        {
            Text = "Genie Bot"; StartPosition = FormStartPosition.CenterScreen; TopMost = false;
            FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = false; BackColor = Color.White;
            Font = Look.Body; Padding = new Padding(16); AutoSize = true; AutoSizeMode = AutoSizeMode.GrowAndShrink;
            const int w = 460;
            var s = Look.Stack(w);
            s.Controls.Add(Look.Text(title, w, Look.Title));
            s.Controls.Add(Look.Text(message, w));
            s.Controls.Add(new ProgressBar { Style = ProgressBarStyle.Marquee, Width = w, Height = 12 });
            var b = Look.Buttons(w);
            b.Controls.Add(Look.Button("Stop waiting", Close));
            s.Controls.Add(b);
            Controls.Add(s);
            FormClosed += (_, __) => _cts.Cancel();
            Shown += async (_, __) =>
            {
                var deadline = DateTime.UtcNow + max;
                while (!_cts.IsCancellationRequested && DateTime.UtcNow < deadline)
                {
                    try
                    {
                        if (await Task.Run(() => condition(_cts.Token)))
                        {
                            Met = true;
                            Close();
                            return;
                        }
                        await Task.Delay(every, _cts.Token);
                    }
                    catch (OperationCanceledException) { return; }
                    catch (Exception) { /* network blip – keep waiting */ }
                }
                if (!IsDisposed) Close();
            };
        }
    }
}
