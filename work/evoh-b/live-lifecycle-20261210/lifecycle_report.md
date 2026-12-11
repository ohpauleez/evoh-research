| Machine | Transition | Observed | Evidence (first) |
|---|---|---:|---|
| C11 | `c11.offered`: the executor's settings offered the program tool (`+programs` profile) | 97 | stream-f4/block-000/gson-56283e3343/gson-56283e3343-main-abl-u2 |
| C11 | `c11.listed.seed`: the sidecar listed a seed program to the executor | 96 | stream-f4/block-000/gson-56283e3343/gson-56283e3343-main-abl-u2 |
| C11 | `c11.listed.delivered`: the sidecar listed a program delivered by the run's tree | 1 | c11-matrix/oracle_rejected |
| C11 | `c11.called`: the executor called `evoh_program` | 47 | stream-f4/block-000/gson-56283e3343/gson-56283e3343-main-abl-u2 |
| C11 | `c11.accepted`: a call returned verified output | 40 | stream-f4/block-000/gson-56283e3343/gson-56283e3343-main-abl-u2#call1 |
| C11 | `c11.abstained`: a call abstained (its contract's abstention) | 6 | stream2/block-000/gson-b8bc58254c/gson-b8bc58254c-main-a2-base1#call1 |
| C11 | `c11.oracle_rejected`: the kernel oracle rejected a call's output (shown as an unverified abstention) | 1 | c11-matrix/oracle_rejected#call1 |
| C11 | `c11.refused`: the sub-call envelope refused a sub-call before dispatch | 1 | c11-matrix/refused#call1 |
| C11 | `c11.failed`: a call failed to execute | 0 | — |
| C11 | `c11.subcalls_dispatched`: program sub-calls reached the provider on the stream's program_sub model | 37 | stream-f4/block-000/gson-56283e3343/gson-56283e3343-main-abl3-2#call1 (4 on github-copilot/gpt-6-luna#medium) |
| C11 | `c11.envelope_settled`: the run's sub-call envelope was settled from its journal | 97 | stream-f4/block-000/gson-56283e3343/gson-56283e3343-main-abl-u2 |
| C11 | `c11.lid_b_measured`: LID condition (b) was measured from oracle-checked sub-calls | 6 | stream-r2/block-000/gson-56283e3343/gson-56283e3343-main-base1 |
| C11 | `c11.b3_lid_feature`: B3 saw a measured LID status (not unavailable) | 1 | stream-f2/block-003/gson-2bc8b5ea5b/b3_purchase lid_satisfied=False |
| C11 | `c11.reliability_staged`: program reliability staged with a task | 9 | stream-f4/block-000/gson-56283e3343 |
| C11 | `c11.reliability_committed`: program reliability committed per program hash | 5 | stream-f4/v0001: 1 program hash(es) |
| C11 | `c11.editor_program`: an editor's candidate tree carried a program | 0 | — |
| C11 | `c11.program_in_derived_tree`: a validated derived generic tree carried a program | 0 | — |
| C11 | `c11.program_inherited`: a run executed a program inherited from its parent tree | 0 | — |
| improver | `imp.ablation_bought.forced`: ablations bought by the forced qualification setting | 6 | stream-f4/block-000/gson-56283e3343 |
| improver | `imp.ablation_bought.randomized`: ablations bought by B3's randomized purchase | 0 | — |
| improver | `imp.ablation_skipped.randomized`: B3's randomized purchase skipped ablations | 2 | stream-r2/block-000/gson-56283e3343 (p=0.925) |
| improver | `imp.intervention_supported`: an ablation produced an intervention-supported row | 2 | stream-f2/block-001/gson-c616243d1d: skills/entry-point-matrix |
| improver | `imp.intervention_inconclusive`: an ablation was inconclusive | 7 | stream-f4/block-000/gson-56283e3343: skills/reproduce-first (inconclusive) |
| improver | `imp.reflection_candidate`: B2 reflection wrote a lesson candidate | 0 | — |
| improver | `imp.reflection_no_entry`: B2 reflection answered NO_ENTRY for a component | 45 | stream-f4/block-000/gson-56283e3343: skills/reproduce-first/SKILL.md |
| improver | `imp.reflection_failed`: B2 reflection failed (recorded; the task kept its other results) | 0 | — |
| improver | `imp.admitted`: the block-end consolidator admitted a lesson (add) | 1 | stream2/v0001: cand:ede3395f39ad → les:18e919d144a8 |
| improver | `imp.updated`: the consolidator updated an existing lesson | 0 | — |
| improver | `imp.merged`: the consolidator merged lessons | 0 | — |
| improver | `imp.skipped`: the consolidator skipped a candidate | 0 | — |
| improver | `imp.archived`: the consolidator archived a lesson | 0 | — |
| improver | `imp.cap_archived`: a lesson was archived at the active cap | 0 | — |
| improver | `imp.retrieved`: lessons were retrieved for a later block's editors | 2 | stream2/block-000/gson-b8bc58254c: propose1 ['les:18e919d144a8'] |
| improver | `imp.exposure`: an improver lesson's exposure channel was recorded | 3 | stream2/v0002: 3 exposure(s) |
| improver | `imp.application`: an editor cited an applied lesson and its application was recorded | 0 | — |
| improver | `imp.outcome_association`: an applied lesson's outcome association was recorded | 0 | — |
| improver | `imp.promotion_candidate`: an executor lesson became a promotion candidate | 0 | — |
| improver | `imp.promoted`: an executor lesson was promoted into the improver library | 0 | — |
