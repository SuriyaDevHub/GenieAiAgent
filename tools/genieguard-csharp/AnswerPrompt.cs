// What the user sees. The real GenieGuard shows a WinForms window ON TOP of the bot (TopMost = true), even when the
// bot window is frozen – GenieGuard runs its own UI thread in its own process. This console version keeps the
// skeleton runnable anywhere; implement IAnswerPrompt with a Form for the real thing.
namespace Genie.Guard;

public enum UserChoice { Rerun, RaiseTicket, AddMe, Close }

public interface IAnswerPrompt
{
    void Checking(string runId);
    UserChoice Show(Answer a);
    void Info(string text);
    /// <summary>FR-14: a system the bot uses is down. true = run anyway, false = wait. Never blocks without asking.</summary>
    bool RunAnyway(string text) => true;
    /// <summary>FR-21: after Raise ticket / Add me, keep showing the answer until the ticket number arrives.</summary>
    void Follow(string runId) { }
}

public sealed class ConsolePrompt : IAnswerPrompt
{
    public bool RunAnyway(string text)
    {
        Console.Write($"[GenieGuard] {text}\n  [r] Run anyway  [w] Wait > ");
        return (Console.ReadLine() ?? "w").Trim().ToLowerInvariant() == "r";
    }

    public void Checking(string runId) => Console.WriteLine($"[GenieGuard] Checking the problem… (run {runId[..8]}…)");
    public void Info(string text) => Console.WriteLine($"[GenieGuard] {text}");

    public UserChoice Show(Answer a)
    {
        if (a.Shadow) { Info("Pilot in shadow mode – the real window shows nothing yet."); }
        Console.WriteLine($"\n== {a.Title} ==");
        if (a.AiGenerated) Console.WriteLine("(AI suggestion – not verified)");
        Console.WriteLine(a.Message);
        for (var i = 0; i < a.UserSteps.Count; i++) Console.WriteLine($"  {i + 1}. {a.UserSteps[i]}");
        if (a.Owner != "") Console.WriteLine($"Who fixes this: {a.Owner}");
        if (a.Ticket.Message != "") Console.WriteLine(a.Ticket.Message);
        var options = new List<(string key, string label, UserChoice c)>();
        if (a.Rerun.Allowed) options.Add(("r", "Rerun", UserChoice.Rerun));
        if (a.Ticket.Action == "add_me") options.Add(("a", $"Add me to {a.Ticket.Key}", UserChoice.AddMe));
        else if (a.Ticket.Recommended && a.Ticket.Key is null && a.Ticket.State != "already_on") options.Add(("t", "Raise ticket", UserChoice.RaiseTicket));
        options.Add(("c", "Close", UserChoice.Close));
        Console.Write(string.Join("  ", options.Select(o => $"[{o.key}] {o.label}")) + " > ");
        var k = (Console.ReadLine() ?? "c").Trim().ToLowerInvariant();
        return options.FirstOrDefault(o => o.key == k, options[^1]).c;
    }
}
