// The answer window (UX-2). While it is open it re-reads incidents/status/<run_id>.json every 5 seconds, so a ticket
// number, "Ticket already raised – Add me" or "A fix is ready" appears by itself (FR-20, FR-21).
namespace Genie.Guard.App;

sealed class AnswerForm : Form
{
    readonly IMailbox mailbox;
    readonly string runId;
    readonly bool following;
    readonly FlowLayoutPanel body = new() { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, WrapContents = false, AutoScroll = true, Padding = new Padding(16) };
    readonly FlowLayoutPanel buttons = new() { Dock = DockStyle.Bottom, FlowDirection = FlowDirection.RightToLeft, Height = 52, Padding = new Padding(10) };
    readonly System.Windows.Forms.Timer poll = new() { Interval = 5000 };
    string shown = "";
    public UserChoice Choice { get; private set; } = UserChoice.Close;

    public AnswerForm(Answer? a, IMailbox mailbox, string runId, bool following)
    {
        this.mailbox = mailbox; this.runId = runId; this.following = following;
        Text = "GenieGuard"; TopMost = true; StartPosition = FormStartPosition.CenterScreen;
        Width = 560; Height = 460; MinimizeBox = false; MaximizeBox = false; Font = new Font("Segoe UI", 10f);
        Icon = SystemIcons.Shield;
        Controls.Add(body); Controls.Add(buttons);
        poll.Tick += async (_, _) => await ReloadAsync();
        poll.Start();
        if (a is not null) Render(a); else _ = ReloadAsync();
    }

    async Task ReloadAsync()
    {
        try
        {
            if (Json.Read<Answer>(await mailbox.GetTextAsync($"incidents/status/{runId}.json")) is { } a) Render(a);
        }
        catch (Exception) { /* keep what is shown; try again in 5 s */ }
    }

    void Render(Answer a)
    {
        var sig = Json.Write(a);
        if (sig == shown) return;
        shown = sig;
        body.SuspendLayout(); body.Controls.Clear(); buttons.Controls.Clear();
        var fix = a.State == "FIX_READY";
        BackColor = fix ? Color.FromArgb(232, 245, 233) : SystemColors.Window;
        Add(fix ? "A fix is ready – please run the task again" : a.Title, 13f, bold: true);
        if (a.AiGenerated) Add("AI suggestion – not verified", 9f, color: Color.DimGray);
        Add(a.Message);
        if (a.UserSteps.Count > 0)
        {
            Add("What to do", bold: true);
            for (var i = 0; i < a.UserSteps.Count; i++) Add($"{i + 1}. {a.UserSteps[i]}");
        }
        if (a.Owner != "") Add($"Who fixes this: {a.Owner}", color: Color.DimGray);
        if (a.Ticket.Message != "") Add(a.Ticket.Message, bold: true, color: Color.FromArgb(0, 90, 158));
        else if (following) Add("Ticket requested – the ticket number appears here when Genie support has it.", color: Color.DimGray);
        body.ResumeLayout();

        Button("Close", UserChoice.Close);
        if (following) return;
        if (a.Ticket.Action == "add_me" && a.Ticket.Key is not null) Button($"Add me to {a.Ticket.Key}", UserChoice.AddMe);
        else if (a.Ticket.Recommended && a.Ticket.Key is null && a.Ticket.State != "already_on") Button("Raise ticket", UserChoice.RaiseTicket);
        if (a.Rerun.Allowed || fix) Button(fix ? "Run the task again" : "Rerun", UserChoice.Rerun);
    }

    void Add(string text, float size = 10f, bool bold = false, Color? color = null) => body.Controls.Add(new Label
    {
        Text = text, AutoSize = true, MaximumSize = new Size(500, 0), Margin = new Padding(0, 0, 0, 8),
        Font = new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular), ForeColor = color ?? SystemColors.ControlText,
    });

    void Button(string text, UserChoice c)
    {
        var b = new Button { Text = text, AutoSize = true, Height = 32, Padding = new Padding(8, 0, 8, 0) };
        b.Click += (_, _) => { Choice = c; Close(); };
        buttons.Controls.Add(b);
    }

    protected override void OnFormClosed(FormClosedEventArgs e) { poll.Stop(); poll.Dispose(); base.OnFormClosed(e); }
}

static class Ui
{
    public static Form Small(string title, string head, string text)
    {
        var f = new Form { Text = title, TopMost = true, Width = 420, Height = 170, StartPosition = FormStartPosition.CenterScreen,
            FormBorderStyle = FormBorderStyle.FixedDialog, MinimizeBox = false, MaximizeBox = false, Icon = SystemIcons.Shield,
            Font = new Font("Segoe UI", 10f) };
        var p = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, Padding = new Padding(16) };
        p.Controls.Add(new Label { Text = head, AutoSize = true, Font = new Font("Segoe UI", 11f, FontStyle.Bold) });
        p.Controls.Add(new Label { Text = text, AutoSize = true, MaximumSize = new Size(370, 0) });
        f.Controls.Add(p);
        return f;
    }
}
