"""The GenieGuard window, as the user would see it (requirements UX-2 … UX-7). Standard library only (tkinter).

show() opens the window, keeps checking for Genie Pulse's answer in the background (the window never freezes) and
returns what the user chose: {"action": "rerun" | "ticket" | "close", "comments": "...", "urgency": "normal"}.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

BLUE, INK, MUTED, AMBER, AMBER_BG, RED_BG = "#1f3a93", "#1b1f2a", "#5b6273", "#8a5a00", "#fff4d6", "#fde8e8"


def show(title: str, fetch: Callable[[], dict | None], *, write_step: bool = False, wait_s: int = 120,
         poll_s: float = 3.0, support: str = "Genie support mailbox", sim_note: str = "") -> dict:
    import tkinter as tk
    from tkinter import messagebox, ttk

    result: dict = {"action": "close", "comments": "", "urgency": "normal"}
    root = tk.Tk()
    root.title(f"GenieGuard – {title}")
    root.attributes("-topmost", True)  # on top of the (frozen) bot window
    root.geometry("560x400")
    root.minsize(460, 320)
    root.configure(bg="white")
    root.option_add("*Font", "{Segoe UI} 10")

    top = tk.Frame(root, bg=BLUE)
    top.pack(fill="x")
    tk.Label(top, text="GenieGuard", fg="white", bg=BLUE, font="{Segoe UI} 12 bold", padx=14, pady=8).pack(side="left")
    tk.Label(top, text=title, fg="#dfe6ff", bg=BLUE, padx=6).pack(side="left")
    if sim_note:
        tk.Label(top, text=sim_note, fg=BLUE, bg="#ffd54d", font="{Segoe UI} 8 bold", padx=6).pack(side="right", padx=10)

    body = tk.Frame(root, bg="white", padx=16, pady=12)
    body.pack(fill="both", expand=True)
    buttons = tk.Frame(root, bg="#f3f5fa", padx=12, pady=10)
    buttons.pack(fill="x", side="bottom")

    def clear() -> None:
        for w in (*body.winfo_children(), *buttons.winfo_children()):
            w.destroy()

    def label(parent, text, **kw):
        lb = tk.Label(parent, text=text, bg=kw.pop("bg", "white"), fg=kw.pop("fg", INK), justify="left", anchor="w",
                      wraplength=500, **kw)
        lb.pack(fill="x", anchor="w")
        lb.bind("<Configure>", lambda e: lb.configure(wraplength=max(200, e.width - 4)))
        return lb

    def finish(action: str, **extra) -> None:
        result.update(action=action, **extra)
        root.destroy()

    def email_support() -> None:
        messagebox.showinfo("Email support", f"Send an email to {support}.\nThe failed run has already been "
                                             "uploaded – no need to attach the log.", parent=root)

    # ── waiting for the answer (UX-7) ────────────────────────────────────────────────────────────
    label(body, "Checking the problem…", font="{Segoe UI} 13 bold")
    label(body, "The bot stopped. Genie Pulse is looking at what happened – this usually takes less than a minute.",
          fg=MUTED)
    bar = ttk.Progressbar(body, mode="indeterminate", length=300)
    bar.pack(anchor="w", pady=10)
    bar.start(12)
    late = label(body, "", fg=MUTED)
    tk.Button(buttons, text="Email support", command=email_support).pack(side="right")
    state = {"elapsed": 0.0, "doc": None, "busy": False}

    def check() -> None:
        if state["doc"] is not None:
            return render(state["doc"])
        if not state["busy"]:
            state["busy"] = True

            def work() -> None:
                try:
                    state["doc"] = fetch()
                except Exception:  # noqa: BLE001 – a late or broken status file never crashes GenieGuard
                    state["doc"] = None
                state["busy"] = False

            threading.Thread(target=work, daemon=True).start()
        state["elapsed"] += 0.5
        if state["elapsed"] >= wait_s and late.winfo_exists():
            late.configure(text=f"No answer yet. You can email {support} – GenieGuard keeps checking.")
        root.after(500, check)

    # ── the answer (UX-2 … UX-6) ─────────────────────────────────────────────────────────────────
    def render(doc: dict) -> None:
        if doc.get("_shadow"):
            return finish("shadow")
        clear()
        view = doc.get("user_view") or {}
        ticket, rerun = doc.get("ticket") or {}, doc.get("rerun") or {}
        dep = doc.get("dependency_incident")
        if dep or ticket.get("key"):
            box = tk.Frame(body, bg=AMBER_BG, padx=10, pady=6)
            box.pack(fill="x", pady=(0, 8))
            text = (f"{dep.get('dependency', 'A system')} is not available – this is not a problem with your PC or the "
                    "bot. The owning team is working on it." if dep else
                    f"Known issue {ticket['key']} – Genie support is working on it, no need to report it.")
            label(box, text, bg=AMBER_BG, fg=AMBER, font="{Segoe UI} 10 bold")
        label(body, doc.get("title") or "The bot stopped", font="{Segoe UI} 13 bold")
        if doc.get("ai_generated"):
            label(body, "AI suggestion – not verified", fg=AMBER, font="{Segoe UI} 9 bold")
        label(body, view.get("what") or doc.get("message", ""), pady=4)
        steps = view.get("steps") or doc.get("user_steps") or []
        if steps:
            label(body, "What to do", font="{Segoe UI} 10 bold", pady=2)
            for i, st in enumerate(steps[:5], 1):
                label(body, f"{i}.  {st}", padx=6)
        who = view.get("who") or doc.get("owner")
        if who:
            label(body, f"Who fixes this: {who}", fg=MUTED, pady=4)
        if view.get("next"):
            label(body, view["next"], fg=MUTED)
        if doc.get("partial"):
            label(body, f"The run finished, but {doc['partial'].get('failed_items', 0)} item(s) were not processed.",
                  fg=AMBER)

        allowed = bool(rerun.get("allowed")) and rerun.get("mode") in ("offer", "auto")
        auto = rerun.get("mode") == "auto" and (doc.get("kill_switch") or {}).get("auto_rerun") and not write_step
        if rerun.get("mode") == "on_recovery":
            label(body, "Run the task again once the system is back – you will be told.", fg=MUTED, pady=4)
        elif not allowed and rerun.get("reason"):
            label(body, f"Rerun not offered: {rerun['reason']}", fg=MUTED, pady=4)

        def do_rerun() -> None:
            if write_step and not messagebox.askyesno(
                    "Before you run it again", "Some records may already be created in ICON – check them before "
                                               "running the task again.\n\nRun the task again now?", parent=root):
                return
            finish("rerun")

        tk.Button(buttons, text="Close", command=lambda: finish("close")).pack(side="right", padx=(6, 0))
        tk.Button(buttons, text="Email support", command=email_support).pack(side="right", padx=(6, 0))
        if ticket.get("recommended") and not ticket.get("key"):
            tk.Button(buttons, text="Raise ticket", command=lambda: ticket_form(doc)).pack(side="right", padx=(6, 0))
        if allowed:
            rb = tk.Button(buttons, text="Rerun", bg=BLUE, fg="white", activebackground="#2a4bb5",
                           command=do_rerun)
            rb.pack(side="left")
            if auto:  # UX-6: visible countdown with Cancel
                left = {"s": int(rerun.get("delay_s") or 60)}
                cd = tk.Label(buttons, bg="#f3f5fa", fg=INK)
                cd.pack(side="left", padx=8)
                cancel = tk.Button(buttons, text="Cancel", command=lambda: left.update(s=-1))
                cancel.pack(side="left")

                def tick() -> None:
                    if not cd.winfo_exists():
                        return
                    if left["s"] < 0:
                        cd.configure(text="Automatic rerun cancelled")
                        cancel.destroy()
                        return
                    if left["s"] == 0:
                        return finish("rerun")
                    cd.configure(text=f"Running the task again in {left['s'] // 60}:{left['s'] % 60:02d}")
                    left["s"] -= 1
                    root.after(1000, tick)

                tick()

    # ── raise ticket (UX-5) ──────────────────────────────────────────────────────────────────────
    def ticket_form(doc: dict) -> None:
        clear()
        label(body, "Raise a ticket", font="{Segoe UI} 13 bold")
        label(body, "Genie support already has the log and the diagnosis. Add anything useful, such as how urgent it "
                    "is – this is optional.", fg=MUTED, pady=4)
        label(body, f"Problem: {doc.get('title', '')}", pady=2)
        txt = tk.Text(body, height=5, wrap="word", relief="solid", bd=1)
        txt.pack(fill="x", pady=6)
        urg = tk.StringVar(value="normal")
        row = tk.Frame(body, bg="white")
        row.pack(anchor="w")
        for v, t in (("normal", "Normal"), ("urgent", "Urgent")):
            tk.Radiobutton(row, text=t, value=v, variable=urg, bg="white").pack(side="left", padx=(0, 12))

        def send() -> None:
            result.update(action="ticket", comments=txt.get("1.0", "end").strip()[:2000], urgency=urg.get(), sent=True)
            clear()
            label(body, "Ticket requested", font="{Segoe UI} 13 bold")
            label(body, "You will get an email with the ticket number. You can close this window.", fg=MUTED, pady=4)
            tk.Button(buttons, text="Close", command=root.destroy).pack(side="right")

        tk.Button(buttons, text="Cancel", command=lambda: render(doc)).pack(side="right", padx=(6, 0))
        tk.Button(buttons, text="Send", bg=BLUE, fg="white", command=send).pack(side="right")

    root.protocol("WM_DELETE_WINDOW", lambda: root.destroy() if result.get("sent") else finish("close"))
    root.after(300, check)
    root.mainloop()
    result.pop("sent", None)
    return result
