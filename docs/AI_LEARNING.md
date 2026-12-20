# How the service learns from the AI (with L2 in the loop)

The AI answers every failure that nothing else catches. What it learns is reused, but nothing becomes
"verified" or permanent without one L2 click.

```
New error ──► AI answers (unverified, costs tokens)
   │
   ├─ same error again within 14 days ──► the earlier AI answer is reused (source "ai_reuse", no AI cost)
   │        not reused if: L2 judged it wrong · a rerun after it failed · L2 rejected its suggestion
   │
   └─ the user's rerun succeeds ──► AI suggestion (Requests → AI suggestions)
            • KB entry  RUN-<signature>  Tier B, L2 only, masked
            • rule draft  (exception type + stable message phrase, the AI's message and steps)
                    │
                    ├─ L2 Approve ──► rule goes live (Runbooks → Known-error rules) + KB entry Tier A
                    │                 next time: answered by the rule, instantly, no AI cost
                    └─ L2 Reject  ──► KB entry rejected, the AI answer is no longer reused
```

## Exception glossary (Runbooks → Exception glossary)
The Genie team lists their own exception types (e.g. `Genie.Bot.CounterpartyException`) with one line on what each
means, optionally how it is usually fixed and its usual category. When a failed run's exception type – or a type named
in its message or stack – matches, up to 5 entries are sent to the AI in a separate `<genie_glossary>` block (outside
the untrusted `<incident>` data). Entries with personal data are refused; the whole prompt still passes the leak gate.

## Notes
- The rule draft's match conditions are built deterministically from the incident (not written by the AI); L2 can edit
  them before approving, and test them on the last 30 days.
- An approved KB entry is used in search after the next index build (the index rebuilds automatically after an article changes).
- Who can act: admin (L2 / bot team) and manager. Every approval, rejection and glossary change is in the Audit log.
