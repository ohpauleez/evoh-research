# In-session ask/tell

1. Start: `asta evolve start TASK --run RUN --work-root ~/.asta/evolve/work --json`.
   Use `--set` for agreed budgets; cap at 100 proposals. State both profiles.
2. `asta evolve ask RUN --n 3 --mode files --json`. Cap K by harness concurrency
   and available leases/budget. A partial batch includes `unfilled`; process the
   packets actually returned. Without subagents, use K=1 and work serially.
3. For each packet give a subagent this fixed prompt:

   > Work only in WORKSPACE. Read packet.md there and follow it. Write the complete
   > candidate files into response/files/ and a short summary into
   > response/summary.md. Read only files inside the workspace. If packet.md offers
   > a self-check, run `asta evolve self-check RUN PACKET`; run no other evaluator.
   > Reply with one line when done.

   These are cooperative instructions, not enforced read restrictions. Keep
   agents away from the run directory and all private/final evaluator data.
4. `asta evolve tell RUN PACKET --json`. Optional `--usage FILE` records actual
   harness usage; do not invent zero cost or physical attempt counts. Keep only
   outcome JSON, not the entire child conversation, in context. Exit 9 means
   in progress; do not start another evaluation. Terminal tells replay safely.
5. For long proposals use `renew RUN PACKET --by 30m` (at least 30 minutes from now;
   renewals never stack); use `abandon` for work you give up. Leases consume
   proposal budget permanently, even after expiry.
6. On exit 4, limits **drain**: issue nothing new, tell/abandon outstanding packets,
   then `work RUN --json` if `pending_evaluations` is nonzero. Do not call stop
   merely because the last batch reached the proposal cap. Explicit `stop` gives
   the configured grace period and then cancels work.

Inspect status every 10 tells and audit the top candidates every 25. In-session
physical call histories remain unknown unless the harness supplies them; never
label such a record complete or treat unknown effort as free.
