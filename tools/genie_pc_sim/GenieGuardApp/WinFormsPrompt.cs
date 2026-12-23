// What the user sees, as real Windows windows (TopMost, so they sit above the bot's frozen window).
namespace Genie.Guard.App;

sealed class WinFormsPrompt(SynchronizationContext ui, NotifyIcon tray, IMailbox mailbox, bool unattended) : IAnswerPrompt
{
    Form? checking;
    string runId = "";
    readonly List<Task> open = [];

    T OnUi<T>(Func<T> f)
    {
        T result = default!;
        using var done = new ManualResetEventSlim();
        ui.Post(_ => { try { result = f(); } finally { done.Set(); } }, null);
        done.Wait();
        return result;
    }

    public void Info(string text)
    {
        if (unattended) return;
        ui.Post(_ => tray.ShowBalloonTip(8000, "GenieGuard", text, ToolTipIcon.Info), null);
    }

    public void Checking(string id)
    {
        runId = id;
        if (unattended) return;
        ui.Post(_ =>
        {
            checking = Ui.Small("GenieGuard", "Your task stopped with a problem.",
                "Checking what happened… this takes up to a minute. You don't need to report it.");
            checking.Show();
        }, null);
    }

    public bool RunAnyway(string text) => OnUi(() =>
        MessageBox.Show(new Form { TopMost = true }, text + "\n\nRun the task anyway?", "GenieGuard – before you start",
            MessageBoxButtons.YesNo, MessageBoxIcon.Warning) == DialogResult.Yes);

    public UserChoice Show(Answer a)
    {
        ui.Post(_ => { checking?.Close(); checking = null; }, null);
        if (a.Shadow) { Info("Genie Pulse is in shadow mode – no answer is shown to users yet."); return UserChoice.Close; }
        var tcs = new TaskCompletionSource<UserChoice>();
        ui.Post(_ =>
        {
            var f = new AnswerForm(a, mailbox, runId, following: false);
            f.FormClosed += (_, _) => tcs.TrySetResult(f.Choice);
            f.Show();
            f.Activate();
        }, null);
        return tcs.Task.Result;
    }

    public void Follow(string id)
    {
        var tcs = new TaskCompletionSource();
        ui.Post(_ =>
        {
            var f = new AnswerForm(null, mailbox, id, following: true);
            f.FormClosed += (_, _) => tcs.TrySetResult();
            f.Show();
        }, null);
        lock (open) open.Add(tcs.Task);
    }

    public void WaitForWindows()
    {
        Task[] t;
        lock (open) t = [.. open];
        Task.WaitAll(t);
    }
}
