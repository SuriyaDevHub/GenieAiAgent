// The GenieGuard process: a tray icon on its own UI thread, and the flow (Guard.RunAsync) on a worker thread.
// Because this is a separate process with its own UI thread, its windows work even while the bot's window is frozen.
namespace Genie.Guard.App;

sealed class GuardContext : ApplicationContext
{
    readonly NotifyIcon tray;
    readonly WinFormsPrompt prompt;
    public int ExitCode { get; private set; }

    public GuardContext(IMailbox mailbox, string user, TaskStart task, string botVersion)
    {
        tray = new NotifyIcon
        {
            Icon = SystemIcons.Shield, Visible = true,
            Text = Trim($"GenieGuard – watching {task.Bot} · {task.Task}"),
            ContextMenuStrip = new ContextMenuStrip(),
        };
        tray.ContextMenuStrip.Items.Add("What is GenieGuard?", null, (_, _) => MessageBox.Show(
            "GenieGuard watches your Genie Bot task. If the task fails or stops responding, it tells you what happened " +
            "and what to do – you don't need to report it.", "GenieGuard", MessageBoxButtons.OK, MessageBoxIcon.Information));
        var ui = SynchronizationContext.Current ?? new WindowsFormsSynchronizationContext();
        prompt = new WinFormsPrompt(ui, tray, mailbox, task.Mode == "unattended");
        var guard = new GenieGuard(mailbox, prompt, user, Environment.MachineName) { BotVersion = botVersion };
        Task.Run(async () =>
        {
            try { await guard.RunAsync(task); }
            catch (Exception e)
            {
                ExitCode = 1;
                prompt.Info($"GenieGuard could not reach Genie Pulse ({e.GetType().Name}). Your task was not affected. " +
                            "If it failed, use 'Email support'.");
                await Task.Delay(6000);
            }
            prompt.WaitForWindows();
            ui.Post(_ => { tray.Visible = false; tray.Dispose(); ExitThread(); }, null);
        });
    }

    static string Trim(string s) => s.Length <= 63 ? s : s[..62] + "…"; // tray text limit
}
