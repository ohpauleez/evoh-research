------------------------------ MODULE StreamCommit ------------------------------
(***************************************************************************)
(* EvoH-B block-frozen stream: stream definition and resume, immutable     *)
(* state versions, the publish protocol, recovery, operator actions,       *)
(* close_partial, and the commit-time decision journal, under process      *)
(* crash and power loss.                                                   *)
(*                                                                         *)
(* Code: prototypes/evoh-b/core/block_stream.py (BlockFrozenStreamRunner)  *)
(*       prototypes/evoh-b/core/durable.py                                 *)
(*                                                                         *)
(* One writer slot models the exclusive non-blocking flock on stream.lock  *)
(* (plus the per-thread RLock): at most one writer job (run_stream,        *)
(* operator_action, close_partial, or a constructor-only recover()) runs.  *)
(* A crash or power loss frees the lock. The variant constants turn the    *)
(* model into the negative controls and the findings F1-F3 (README.md).    *)
(***************************************************************************)
EXTENDS Integers, Sequences, FiniteSets, TLC

CONSTANTS
    InitTasks,        \* task ids of the first run (id order = task-time order)
    AppendTasks,      \* task ids offered by the --append request
    OtherTasks,       \* task ids of a resume request with another task list
    BlockSize,        \* block_size
    Ops,              \* operator-action invocations (each is invoked at most once)
    ModelTasks,       \* evidence items whose application calls a paid model role
    Answers,          \* possible answers of a paid model call (consolidator / deduplicator)
    MaxCrash,         \* bound on process crashes
    MaxPower,         \* bound on power losses
    MaxTaskFault,     \* bound on task failures / spend-cap stops
    MaxEnvJobs,       \* bound on other-list runs, append runs, close_partial, recover-only jobs
    ResumeMode,       \* "membership" (protocol) | "rechunk" (NC1a) | "position" (NC1b)
    InPlaceApply,     \* NC2: apply evidence to the CURRENT version in place, then publish a marker
    FsyncTree,        \* FALSE = NC3: no fsync_tree before the rename
    FsyncAfterRename, \* FALSE = NC7: no fsync of state/ between the rename and the CURRENT switch
    ReaderRecovers,   \* NC4: a process without the lock runs recovery while a writer holds it
    ExternalJournal,  \* FALSE = NC5: decisions live only inside the tmp version
    JournalDurable,   \* TRUE: decisions.jsonl and its directory entries are fsynced (fix F2);
                      \* FALSE (as implemented): a power loss may drop the journal file
    RecoverLoops,     \* TRUE: _recover() rolls forward while possible (fix F1); FALSE: one version per call
    TornTailFix,      \* TRUE: a torn last journal line is cut off before appending (fix F3)
    NONE

Tasks == InitTasks \cup AppendTasks \cup OtherTasks
Items == Tasks \cup Ops    \* evidence items: one per task, one per operator invocation

ASSUME InitTasks # {} /\ InitTasks \subseteq Nat
ASSUME AppendTasks \subseteq Nat /\ OtherTasks \subseteq Nat /\ Ops \subseteq Nat
ASSUME Tasks \cap Ops = {}
ASSUME Answers # {} /\ NONE \notin Answers
ASSUME ModelTasks \subseteq Tasks
ASSUME BlockSize \in Nat /\ BlockSize > 0
ASSUME {MaxCrash, MaxPower, MaxTaskFault, MaxEnvJobs} \subseteq Nat
ASSUME ResumeMode \in {"membership", "rechunk", "position"}
ASSUME {InPlaceApply, FsyncTree, FsyncAfterRename, ReaderRecovers,
        ExternalJournal, JournalDurable, RecoverLoops, TornTailFix} \subseteq BOOLEAN
ASSUME NONE \notin Nat

-----------------------------------------------------------------------------
(* Helpers                                                                   *)
-----------------------------------------------------------------------------
Range(s) == {s[i] : i \in DOMAIN s}
Min(S) == CHOOSE x \in S : \A y \in S : x <= y
Max(S) == CHOOSE x \in S : \A y \in S : x >= y

RECURSIVE SortedSeq(_)
SortedSeq(S) == IF S = {} THEN <<>> ELSE <<Min(S)>> \o SortedSeq(S \ {Min(S)})

RECURSIVE Chunk(_)
Chunk(s) == IF s = <<>> THEN <<>>
            ELSE LET n == IF Len(s) < BlockSize THEN Len(s) ELSE BlockSize
                 IN  <<Range(SubSeq(s, 1, n))>> \o Chunk(SubSeq(s, n + 1, Len(s)))

\* _blocks_of: sort by task time, cut into blocks of BlockSize (the last one may be short).
Blocks(S) == Chunk(SortedSeq(S))
TasksOf(bs) == UNION Range(bs)

MaxBlocks == LET a == Len(Blocks(InitTasks)) + Len(Blocks(AppendTasks))
                 b == Len(Blocks(OtherTasks))
             IN  IF a >= b THEN a ELSE b
BlkIdx == 0..(MaxBlocks - 1)
MaxVer == MaxBlocks + Cardinality(Ops)
VerIdx == 0..MaxVer

Zero == [x \in Items |-> 0]
NoAns == [x \in Items |-> NONE]
Plus(c, S) == [x \in Items |-> IF x \in S THEN c[x] + 1 ELSE c[x]]
ItemsIn(c) == {x \in Items : c[x] > 0}

\* commit.json
MetaSet == [from : VerIdx \cup {-1}, kind : {"init", "block", "operator"},
            bc : 0..MaxBlocks, blk : -1..(MaxBlocks - 1), op : Ops \cup {NONE},
            tasks : SUBSET Tasks, skipped : SUBSET Tasks]
InitMeta == [from |-> -1, kind |-> "init", bc |-> 0, blk |-> -1, op |-> NONE,
             tasks |-> {}, skipped |-> {}]
\* A version directory: evidence counts c, decision answer a used per item, commit.json m
\* (NONE = absent), data durable (sync), data intact (ok).
VRec == [c : [Items -> 0..9], a : [Items -> Answers \cup {NONE}], m : MetaSet \cup {NONE},
         sync : BOOLEAN, ok : BOOLEAN]
TmpRec == [c : [Items -> 0..9], a : [Items -> Answers \cup {NONE}], m : MetaSet \cup {NONE},
           sync : BOOLEAN]
V0 == [c |-> Zero, a |-> NoAns, m |-> InitMeta, sync |-> TRUE, ok |-> TRUE]

DeltaM(m) == IF m.kind = "block" THEN m.tasks
             ELSE IF m.kind = "operator" THEN {m.op} ELSE {}

\* Decision-journal key: (block, evidence item, base version). The base version stands for
\* the canonical input, which includes the state the commit applies to.
Keys == [b : BlkIdx, t : ModelTasks, base : VerIdx]
JEntry == [k : Keys, ans : Answers]

Req(id, ts, app) == [id |-> id, tasks |-> ts, append |-> app]
InitReq == Req("A", InitTasks, FALSE)
EnvReqs == {Req("A", OtherTasks, FALSE),   \* another task list, same identity
            Req("B", InitTasks, FALSE),    \* same tasks, another identity
            Req("A", AppendTasks, TRUE)}   \* --append with the new tasks

PCs == {"idle", "rec", "rrec", "crec", "define", "refused", "loop", "block", "cprep",
        "begin", "apply", "copy", "meta", "fsync", "rename", "dsync1", "cur", "dsync2",
        "corrupt", "clash", "overflow"}
CommitPCs == {"crec", "begin", "apply", "copy", "meta", "fsync", "rename",
              "dsync1", "cur", "dsync2"}

-----------------------------------------------------------------------------
VARIABLES
    \* ---- disk ----
    D,        \* stream.json: NONE or [id, blocks]
    ver,      \* state/vNNNN directories (volatile view): VerIdx -> VRec or NONE
    durVer,   \* versions whose directory entry in state/ is durable
    curV,     \* state/CURRENT, volatile view
    curD,     \* state/CURRENT, durable view
    tmp,      \* state/v(k+1).tmp: NONE or TmpRec
    snap,     \* blocks/<i>/snapshot.json: BlkIdx -> version index or NONE
    stg,      \* blocks/<i>/staging/<t>.json: BlkIdx -> Tasks -> NONE or [st, rv, rc]
    journal,  \* blocks/<i>/decisions.jsonl, all blocks: set of readable JEntry lines
    torn,     \* blocks whose decisions.jsonl ends with an incomplete line (crash mid-append)
    \* ---- writer process memory (lost on crash) ----
    wpc, job, req, rdef, bi, what, cbase, left, inflight,
    \* ---- environment budgets and history ----
    crashes, powers, tfaults, envJobs, opsUsed,
    slack,    \* Keys -> 1 + (calls lost in flight by a crash) - (paid calls made)
    refAns    \* Keys -> first answer recorded for the key (the reference decision)

diskVars == <<D, ver, durVer, curV, curD, tmp, snap, stg, journal, torn>>
memVars == <<wpc, job, req, rdef, bi, what, cbase, left, inflight>>
budgetVars == <<crashes, powers, tfaults, envJobs, opsUsed>>
histVars == <<slack, refAns>>
vars == <<diskVars, memVars, budgetVars, histVars>>

-----------------------------------------------------------------------------
(* Derived views                                                             *)
-----------------------------------------------------------------------------
NoStg == [t \in Tasks |-> NONE]
DTasks == IF D = NONE THEN {} ELSE TasksOf(D.blocks)
\* Plain resume with the stream's full task list.
ExactReq == IF D = NONE THEN InitReq ELSE Req(D.id, DTasks, FALSE)

HasMeta(j) == j \in VerIdx /\ ver[j] # NONE /\ ver[j].m # NONE   \* dir + commit.json exist
Complete(j) == HasMeta(j) /\ ver[j].ok
DurablyComplete(j) == Complete(j) /\ ver[j].sync /\ j \in durVer
BCof(j) == IF HasMeta(j) THEN ver[j].m.bc ELSE -1
BCcur == BCof(curV)
Present == {j \in VerIdx : ver[j] # NONE}

\* One _recover() call: v(k+1) has commit.json with from_version == k.
RollForwardable == HasMeta(curV + 1) /\ ver[curV + 1].m.from = curV
\* What repeated recovery reaches (each _recover() call advances at most one version).
RECURSIVE RolledFrom(_)
RolledFrom(k) == IF HasMeta(k + 1) /\ ver[k + 1].m.from = k THEN RolledFrom(k + 1) ELSE k
RecoveredCur == RolledFrom(curV)

\* _block_meta(block_id): newest block-kind version <= CURRENT for that block
BlockMetaOf(i) ==
    LET J == {j \in 1..curV : HasMeta(j) /\ ver[j].m.kind = "block" /\ ver[j].m.blk = i}
    IN  IF J = {} THEN NONE ELSE ver[Max(J)].m
CommittedMatches(i, B) ==
    LET m == BlockMetaOf(i) IN m # NONE /\ m.tasks \cup m.skipped = B

\* The protocol's acceptance rule: same identity, and the full task list of stream.json
\* (membership is taken from stream.json, never re-derived), or --append.
SpecAccepts(r) ==
    IF D = NONE THEN ~r.append
    ELSE /\ r.id = D.id
         /\ (r.append \/ r.tasks = DTasks)
\* The acceptance rule of the variant under test.
ImplAccepts(r) ==
    CASE ResumeMode = "membership" -> SpecAccepts(r)
      [] ResumeMode = "rechunk" ->      \* _define(): _blocks_of(requested) == stream.json blocks
           IF D = NONE THEN ~r.append
           ELSE r.id = D.id /\ (r.append \/ Blocks(r.tasks) = D.blocks)
      [] OTHER -> TRUE                  \* position-only: nothing is checked
\* append: tasks not yet defined become new blocks after the existing ones.
NewD(r) ==
    IF D = NONE THEN [id |-> r.id, blocks |-> Blocks(r.tasks)]
    ELSE IF r.append /\ r.tasks \ DTasks # {}
         THEN [D EXCEPT !.blocks = @ \o Blocks(r.tasks \ DTasks)]
         ELSE D

MetaFor(w, k) == [from |-> k, kind |-> w.kind,
                  bc |-> IF w.kind = "block" THEN w.blk + 1 ELSE BCof(k),
                  blk |-> w.blk, op |-> w.op, tasks |-> w.tasks, skipped |-> w.skipped]

ItemKey(x) == [b |-> what.blk, t |-> x, base |-> cbase]
Journaled(k) == {e \in journal : e.k = k}

-----------------------------------------------------------------------------
Init ==
    /\ D = NONE
    /\ ver = [j \in VerIdx |-> IF j = 0 THEN V0 ELSE NONE]
    /\ durVer = {0}
    /\ curV = 0
    /\ curD = 0
    /\ tmp = NONE
    /\ snap = [i \in BlkIdx |-> NONE]
    /\ stg = [i \in BlkIdx |-> NoStg]
    /\ journal = {}
    /\ torn = {}
    /\ wpc = "idle" /\ job = NONE /\ req = NONE /\ rdef = <<>> /\ bi = 0
    /\ what = NONE /\ cbase = 0 /\ left = {} /\ inflight = NONE
    /\ crashes = 0 /\ powers = 0 /\ tfaults = 0 /\ envJobs = 0 /\ opsUsed = {}
    /\ slack = [k \in Keys |-> 1]
    /\ refAns = [k \in Keys |-> NONE]

\* Writer job ends (normally, by refusal, by error, or by crash): lock released, memory gone.
Finish ==
    /\ wpc' = "idle" /\ job' = NONE /\ req' = NONE /\ rdef' = <<>> /\ bi' = 0
    /\ what' = NONE /\ cbase' = 0 /\ left' = {} /\ inflight' = NONE

\* After a successful commit (or a no-op commit): a run continues with the next block.
Continue ==
    IF job = "run"
    THEN /\ wpc' = "loop" /\ bi' = bi + 1 /\ what' = NONE /\ cbase' = 0 /\ left' = {}
         /\ UNCHANGED <<job, req, rdef, inflight>>
    ELSE Finish

-----------------------------------------------------------------------------
(* Environment: start a writer job (only when the lock is free). The runner  *)
(* object's constructor ran recover() ("rec") if it got the lock then; if it *)
(* was constructed while another writer held the lock, it skipped recovery   *)
(* (__init__, StreamLockedError) and goes straight to the job's own steps.   *)
-----------------------------------------------------------------------------
AfterCtor(j) == CASE j = "run" -> "define" [] j = "op" -> "crec" [] OTHER -> "cprep"

StartRun(r) ==
    /\ wpc = "idle"
    /\ \/ r = ExactReq
       \/ /\ D # NONE /\ r \in EnvReqs /\ r # ExactReq
          /\ envJobs < MaxEnvJobs
    /\ envJobs' = IF r = ExactReq THEN envJobs ELSE envJobs + 1
    /\ wpc' \in {"rec", AfterCtor("run")} /\ job' = "run" /\ req' = r
    /\ UNCHANGED <<diskVars, rdef, bi, what, cbase, left, inflight>>
    /\ UNCHANGED <<crashes, powers, tfaults, opsUsed, histVars>>

StartOp(o) ==
    /\ wpc = "idle" /\ o \in Ops \ opsUsed
    /\ opsUsed' = opsUsed \cup {o}
    /\ wpc' \in {"rec", AfterCtor("op")} /\ job' = "op"
    /\ what' = [kind |-> "operator", blk |-> -1, tasks |-> {}, skipped |-> {}, op |-> o]
    /\ UNCHANGED <<diskVars, req, rdef, bi, cbase, left, inflight>>
    /\ UNCHANGED <<crashes, powers, tfaults, envJobs, histVars>>

StartClose(i) ==
    /\ wpc = "idle" /\ D # NONE /\ i \in 0..(Len(D.blocks) - 1)
    /\ envJobs < MaxEnvJobs
    /\ envJobs' = envJobs + 1
    /\ wpc' \in {"rec", AfterCtor("close")} /\ job' = "close" /\ bi' = i
    /\ UNCHANGED <<diskVars, req, rdef, what, cbase, left, inflight>>
    /\ UNCHANGED <<crashes, powers, tfaults, opsUsed, histVars>>

\* A runner constructed only to read that did get the lock: __init__ runs recover().
StartRecover ==
    /\ wpc = "idle" /\ envJobs < MaxEnvJobs
    /\ envJobs' = envJobs + 1
    /\ wpc' = "rec" /\ job' = "recover"
    /\ UNCHANGED <<diskVars, req, rdef, bi, what, cbase, left, inflight>>
    /\ UNCHANGED <<crashes, powers, tfaults, opsUsed, histVars>>

-----------------------------------------------------------------------------
(* Writer: recovery (_recover). Called by the constructor ("rec"), by        *)
(* _run_stream after _define ("rrec"), and by _commit_block /                *)
(* operator_action before the copy ("crec"). Each call deletes every         *)
(* state/*.tmp* (not fsynced) and rolls CURRENT forward with                 *)
(* atomic_write_text, which fsyncs state/ (so every entry of state/ becomes  *)
(* durable): by at most ONE version per call as implemented, or as far as    *)
(* possible with the F1 fix. Delete and roll-forward are one step: a crash   *)
(* or power loss between them leaves a disk state that is reachable anyway. *)
-----------------------------------------------------------------------------
RecoverEffect ==
    /\ tmp' = NONE
    /\ IF RollForwardable
         THEN LET to == IF RecoverLoops THEN RecoveredCur ELSE curV + 1
              IN  /\ curV' = to /\ curD' = to /\ durVer' = Present
         ELSE UNCHANGED <<curV, curD, durVer>>

\* BlockFrozenStreamRunner.__init__ -> recover()
RecCtor ==
    /\ wpc = "rec"
    /\ RecoverEffect
    /\ IF job = "recover"
         THEN Finish
         ELSE /\ wpc' = AfterCtor(job)
              /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight>>
    /\ UNCHANGED <<D, ver, snap, stg, journal, torn, budgetVars, histVars>>

\* _run_stream: self._recover() after self._define()
RecRun ==
    /\ wpc = "rrec"
    /\ RecoverEffect
    /\ wpc' = "loop"
    /\ UNCHANGED <<D, ver, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight, budgetVars, histVars>>

\* _commit_block / operator_action: self._recover() before reading CURRENT and copying
RecCommit ==
    /\ wpc = "crec"
    /\ RecoverEffect
    /\ wpc' = "begin"
    /\ UNCHANGED <<D, ver, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight, budgetVars, histVars>>

-----------------------------------------------------------------------------
(* Writer: run_stream                                                        *)
-----------------------------------------------------------------------------
Define ==
    /\ wpc = "define"
    /\ IF ImplAccepts(req)
         THEN /\ D' = IF ResumeMode = "position" /\ D # NONE THEN D ELSE NewD(req)
              /\ rdef' = IF ResumeMode = "position" THEN Blocks(req.tasks) ELSE NewD(req).blocks
              /\ wpc' = "rrec" /\ bi' = 0
         ELSE /\ UNCHANGED <<D, rdef, bi>>    \* StreamDefinitionError: nothing runs
              /\ wpc' = "refused"
    /\ UNCHANGED <<ver, durVer, curV, curD, tmp, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, what, cbase, left, inflight, budgetVars, histVars>>

Refused ==
    /\ wpc = "refused"
    /\ Finish
    /\ UNCHANGED <<diskVars, budgetVars, histVars>>

Loop ==
    /\ wpc = "loop"
    /\ CASE bi >= Len(rdef) ->                        \* report: stream complete
              /\ Finish /\ UNCHANGED snap
         [] bi < Len(rdef) /\ bi < BCcur ->           \* committed: verify membership
              /\ IF ResumeMode = "position" \/ CommittedMatches(bi, rdef[bi + 1])
                   THEN wpc' = "loop" /\ bi' = bi + 1
                   ELSE wpc' = "corrupt" /\ bi' = bi
              /\ UNCHANGED <<snap, job, req, rdef, what, cbase, left, inflight>>
         [] bi < Len(rdef) /\ bi = BCcur ->           \* take_block_snapshot
              /\ IF snap[bi] = NONE
                   THEN /\ snap' = [snap EXCEPT ![bi] = curV]
                        /\ wpc' = "block"
                   ELSE /\ UNCHANGED snap
                        /\ wpc' = IF BCof(snap[bi]) = bi THEN "block" ELSE "corrupt"
              /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight>>
         [] OTHER ->
              /\ wpc' = "corrupt"
              /\ UNCHANGED <<snap, job, req, rdef, bi, what, cbase, left, inflight>>
    /\ UNCHANGED <<D, ver, durVer, curV, curD, tmp, stg, journal, torn, budgetVars, histVars>>

CurBlock == rdef[bi + 1]

\* A task reads only the block snapshot and stages its artifacts once, atomically.
RunTaskOK(t) ==
    /\ wpc = "block" /\ t \in CurBlock /\ stg[bi][t] = NONE /\ t \in req.tasks
    /\ snap[bi] # NONE /\ ver[snap[bi]] # NONE
    /\ stg' = [stg EXCEPT ![bi][t] = [st |-> "ok", rv |-> snap[bi],
                                      rc |-> ItemsIn(ver[snap[bi]].c)]]
    /\ UNCHANGED <<D, ver, durVer, curV, curD, tmp, snap, journal, torn>>
    /\ UNCHANGED <<memVars, budgetVars, histVars>>

\* A task that hit the spend cap stages a capped artifact; the run stops (partial).
TaskCapped(t) ==
    /\ wpc = "block" /\ t \in CurBlock /\ stg[bi][t] = NONE /\ t \in req.tasks
    /\ snap[bi] # NONE /\ ver[snap[bi]] # NONE
    /\ tfaults < MaxTaskFault
    /\ tfaults' = tfaults + 1
    /\ stg' = [stg EXCEPT ![bi][t] = [st |-> "capped", rv |-> snap[bi],
                                      rc |-> ItemsIn(ver[snap[bi]].c)]]
    /\ Finish
    /\ UNCHANGED <<D, ver, durVer, curV, curD, tmp, snap, journal, torn>>
    /\ UNCHANGED <<crashes, powers, envJobs, opsUsed, histVars>>

\* A task fails or the spend cap is reached: the run stops (partial), nothing committed.
StopPartial ==
    /\ wpc = "block" /\ tfaults < MaxTaskFault
    /\ tfaults' = tfaults + 1
    /\ Finish
    /\ UNCHANGED <<diskVars, crashes, powers, envJobs, opsUsed, histVars>>

\* With budget, a capped artifact is renamed away (durable_rename) and the task re-runs.
RenameCapped(t) ==
    /\ wpc = "block" /\ t \in CurBlock /\ stg[bi][t] # NONE /\ stg[bi][t].st = "capped"
    /\ stg' = [stg EXCEPT ![bi][t] = NONE]
    /\ UNCHANGED <<D, ver, durVer, curV, curD, tmp, snap, journal, torn>>
    /\ UNCHANGED <<memVars, budgetVars, histVars>>

\* "<task> of <block> was not supplied with this run" (StreamDefinitionError).
NotSupplied(t) ==
    /\ wpc = "block" /\ t \in CurBlock /\ stg[bi][t] = NONE /\ t \notin req.tasks
    /\ Finish
    /\ UNCHANGED <<diskVars, budgetVars, histVars>>

\* All tasks staged (none capped): commit_block_atomic(bi, ...).
BlockStaged ==
    /\ wpc = "block"
    /\ \A t \in CurBlock : stg[bi][t] # NONE /\ stg[bi][t].st = "ok"
    /\ what' = [kind |-> "block", blk |-> bi, tasks |-> CurBlock, skipped |-> {}, op |-> NONE]
    /\ wpc' = "crec"
    /\ UNCHANGED <<diskVars, job, req, rdef, bi, cbase, left, inflight, budgetVars, histVars>>

-----------------------------------------------------------------------------
(* Writer: close_partial(i)                                                  *)
-----------------------------------------------------------------------------
ClosePrep ==
    /\ wpc = "cprep"
    /\ LET B == D.blocks[bi + 1]
           S == {t \in B : stg[bi][t] # NONE}     \* capped artifacts count as staged
       IN  IF S = {}
           THEN Finish                             \* "has no staged task to commit"
           ELSE /\ what' = [kind |-> "block", blk |-> bi, tasks |-> S,
                            skipped |-> B \ S, op |-> NONE]
                /\ wpc' = "crec"
                /\ UNCHANGED <<job, req, rdef, bi, cbase, left, inflight>>
    /\ UNCHANGED <<diskVars, budgetVars, histVars>>

-----------------------------------------------------------------------------
(* Writer: publish protocol (_commit_block / operator_action / _publish)     *)
-----------------------------------------------------------------------------
Ready == HasMeta(curV) /\ (what.kind = "operator" \/ BCcur = what.blk)
IsNoop == what.kind = "block" /\ BCcur > what.blk

\* Checks, then copy_tree(v_k, v(k+1).tmp) (tmp is absent: just recovered under the lock).
Begin ==
    /\ wpc = "begin"
    /\ CASE IsNoop ->
              \* blocks_committed > b: return the earlier summary
              /\ IF BlockMetaOf(what.blk) # NONE /\ BlockMetaOf(what.blk).bc = what.blk + 1
                   THEN Continue
                   ELSE /\ wpc' = "corrupt"
                        /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight>>
              /\ UNCHANGED tmp
         [] ~IsNoop /\ ~Ready ->
              /\ wpc' = "corrupt"
              /\ UNCHANGED <<tmp, job, req, rdef, bi, what, cbase, left, inflight>>
         [] Ready /\ curV + 1 \notin VerIdx ->
              /\ wpc' = "overflow"
              /\ UNCHANGED <<tmp, job, req, rdef, bi, what, cbase, left, inflight>>
         [] OTHER ->
              /\ cbase' = curV
              /\ left' = DeltaM(what)
              /\ wpc' = "apply"
              /\ IF InPlaceApply
                   THEN UNCHANGED tmp
                   ELSE tmp' = [c |-> ver[curV].c, a |-> ver[curV].a, m |-> NONE, sync |-> FALSE]
              /\ UNCHANGED <<job, req, rdef, bi, what, inflight>>
    /\ UNCHANGED <<D, ver, durVer, curV, curD, snap, stg, journal, torn, budgetVars, histVars>>

\* Write evidence item x with decision answer ans into the target: the tmp copy, or (NC2)
\* the published CURRENT version itself. If the tmp dir was deleted under the writer (NC4),
\* the stores recreate their directories, so the tmp holds only the remaining items.
WriteItem(x, ans) ==
    /\ left' = left \ {x}
    /\ IF InPlaceApply
         THEN /\ ver' = [ver EXCEPT ![cbase].c[x] = @ + 1, ![cbase].a[x] = ans]
              /\ UNCHANGED tmp
              /\ wpc' = IF left \ {x} = {} THEN "copy" ELSE "apply"
         ELSE /\ tmp' = IF tmp # NONE
                        THEN [tmp EXCEPT !.c[x] = @ + 1, !.a[x] = ans]
                        ELSE [c |-> Plus(Zero, {x}), a |-> [NoAns EXCEPT ![x] = ans],
                              m |-> NONE, sync |-> FALSE]
              /\ UNCHANGED ver
              /\ wpc' = IF left \ {x} = {} THEN "meta" ELSE "apply"

\* Operator actions need no model call.
ApplyOp ==
    /\ wpc = "apply" /\ what.kind = "operator" /\ left # {}
    /\ WriteItem(Min(left), NONE)
    /\ UNCHANGED <<D, durVer, curV, curD, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, inflight, budgetVars, histVars>>

\* Block evidence that needs no model call.
ApplyDirect ==
    /\ wpc = "apply" /\ what.kind = "block" /\ left # {} /\ Min(left) \notin ModelTasks
    /\ WriteItem(Min(left), NONE)
    /\ UNCHANGED <<D, durVer, curV, curD, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, inflight, budgetVars, histVars>>

\* Block evidence: the key is in the journal -> replay the recorded answer.
ApplyReplay ==
    /\ wpc = "apply" /\ what.kind = "block" /\ left # {} /\ inflight = NONE
    /\ Min(left) \in ModelTasks
    /\ \E e \in Journaled(ItemKey(Min(left))) : WriteItem(Min(left), e.ans)
    /\ UNCHANGED <<D, durVer, curV, curD, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, inflight, budgetVars, histVars>>

\* Not journaled -> call (and pay for) the model; the answer is in flight.
ApplyCall ==
    /\ wpc = "apply" /\ what.kind = "block" /\ left # {} /\ inflight = NONE
    /\ Min(left) \in ModelTasks
    /\ Journaled(ItemKey(Min(left))) = {}
    /\ LET k == ItemKey(Min(left)) IN
         \E ans \in Answers :
            /\ inflight' = [k |-> k, ans |-> ans]
            /\ slack' = [slack EXCEPT ![k] = @ - 1]
    /\ UNCHANGED <<diskVars, wpc, job, req, rdef, bi, what, cbase, left, budgetVars, refAns>>

\* Append + fsync the answer to the journal (outside the tmp version), then apply it.
\* (NC5: no external journal; the answer lives only in the tmp version.)
\* F3: if the file ends with a torn line, DecisionJournal.call appends right after the
\* fragment, so the new line cannot be parsed on the next load (it is used in memory only).
ApplyRecord ==
    /\ wpc = "apply" /\ inflight # NONE
    /\ LET b == inflight.k.b
           readable == TornTailFix \/ b \notin torn
       IN  /\ journal' = IF ExternalJournal /\ readable
                         THEN journal \cup {[k |-> inflight.k, ans |-> inflight.ans]}
                         ELSE journal
           /\ torn' = IF ExternalJournal THEN torn \ {b} ELSE torn
    /\ refAns' = IF refAns[inflight.k] = NONE
                 THEN [refAns EXCEPT ![inflight.k] = inflight.ans] ELSE refAns
    /\ inflight' = NONE
    /\ WriteItem(Min(left), inflight.ans)
    /\ UNCHANGED <<D, durVer, curV, curD, snap, stg>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, budgetVars, slack>>

\* NC4 only: the tmp dir was deleted under the writer and a write into it fails.
ApplyFails ==
    /\ wpc = "apply" /\ ~InPlaceApply /\ tmp = NONE
    /\ Finish
    /\ UNCHANGED <<diskVars, budgetVars, histVars>>

\* An operator action is refused while applying: rmtree(tmp), nothing is published.
OpRefused ==
    /\ wpc = "apply" /\ what.kind = "operator"
    /\ tmp' = NONE
    /\ Finish
    /\ UNCHANGED <<D, ver, durVer, curV, curD, snap, stg, journal, torn, budgetVars, histVars>>

\* NC2 only: record completion by publishing a marker version (copy of the mutated version).
Copy ==
    /\ wpc = "copy"
    /\ tmp' = [c |-> ver[cbase].c, a |-> ver[cbase].a, m |-> NONE, sync |-> FALSE]
    /\ wpc' = "meta"
    /\ UNCHANGED <<D, ver, durVer, curV, curD, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight, budgetVars, histVars>>

\* (tmp / "commit.json").write_text(...)
WriteMeta ==
    /\ wpc = "meta"
    /\ IF tmp = NONE
         THEN Finish /\ UNCHANGED tmp          \* FileNotFoundError (NC4 only)
         ELSE /\ tmp' = [tmp EXCEPT !.m = MetaFor(what, cbase)]
              /\ wpc' = IF FsyncTree THEN "fsync" ELSE "rename"
              /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight>>
    /\ UNCHANGED <<D, ver, durVer, curV, curD, snap, stg, journal, torn, budgetVars, histVars>>

\* fsync_tree(tmp): every file and directory of the tree is durable.
FsyncTreeStep ==
    /\ wpc = "fsync"
    /\ tmp' = IF tmp = NONE THEN NONE ELSE [tmp EXCEPT !.sync = TRUE]  \* os.walk of a missing dir: no-op
    /\ wpc' = "rename"
    /\ UNCHANGED <<D, ver, durVer, curV, curD, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight, budgetVars, histVars>>

\* durable_rename, part 1: os.replace(tmp, v(k+1)) (atomic, not yet durable).
Rename ==
    /\ wpc = "rename"
    /\ CASE tmp = NONE ->
              Finish /\ UNCHANGED <<ver, tmp>>                        \* FileNotFoundError (NC4 only)
         [] tmp # NONE /\ ver[cbase + 1] # NONE ->
              /\ wpc' = "clash"                                       \* target exists
              /\ UNCHANGED <<ver, tmp, job, req, rdef, bi, what, cbase, left, inflight>>
         [] OTHER ->
              /\ ver' = [ver EXCEPT ![cbase + 1] =
                           [c |-> tmp.c, a |-> tmp.a, m |-> tmp.m, sync |-> tmp.sync, ok |-> TRUE]]
              /\ tmp' = NONE
              /\ wpc' = IF FsyncAfterRename THEN "dsync1" ELSE "cur"
              /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight>>
    /\ UNCHANGED <<D, durVer, curV, curD, snap, stg, journal, torn, budgetVars, histVars>>

\* durable_rename, part 2: fsync(state/) -- every entry of state/ becomes durable.
DirSync1 ==
    /\ wpc = "dsync1"
    /\ durVer' = Present /\ curD' = curV
    /\ wpc' = "cur"
    /\ UNCHANGED <<D, ver, curV, tmp, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight, budgetVars, histVars>>

\* atomic_write_text(CURRENT): temp file written and fsynced, then os.replace (commit point).
SwitchCurrent ==
    /\ wpc = "cur"
    /\ curV' = cbase + 1
    /\ wpc' = "dsync2"
    /\ UNCHANGED <<D, ver, durVer, curD, tmp, snap, stg, journal, torn>>
    /\ UNCHANGED <<job, req, rdef, bi, what, cbase, left, inflight, budgetVars, histVars>>

\* atomic_write_text, last part: fsync(state/).
DirSync2 ==
    /\ wpc = "dsync2"
    /\ durVer' = Present /\ curD' = curV
    /\ Continue
    /\ UNCHANGED <<D, ver, curV, tmp, snap, stg, journal, torn, budgetVars, histVars>>

ErrorExit ==
    /\ wpc \in {"corrupt", "clash", "overflow"}
    /\ Finish
    /\ UNCHANGED <<diskVars, budgetVars, histVars>>

-----------------------------------------------------------------------------
(* Faults                                                                    *)
-----------------------------------------------------------------------------
LoseInflight ==
    slack' = IF inflight # NONE THEN [slack EXCEPT ![inflight.k] = @ + 1] ELSE slack

\* Process crash: the page cache survives, so every write so far persists.
Crash ==
    /\ wpc # "idle" /\ crashes < MaxCrash
    /\ crashes' = crashes + 1
    /\ LoseInflight
    /\ Finish
    /\ UNCHANGED <<diskVars, powers, tfaults, envJobs, opsUsed, refAns>>

\* Process crash in the middle of a journal append (a long answer line is written with
\* several write(2) calls): the call is lost in flight and the file ends with a torn line.
TornAppendCrash ==
    /\ wpc = "apply" /\ inflight # NONE /\ ExternalJournal /\ crashes < MaxCrash
    /\ crashes' = crashes + 1
    /\ torn' = torn \cup {inflight.k.b}
    /\ LoseInflight
    /\ Finish
    /\ UNCHANGED <<D, ver, durVer, curV, curD, tmp, snap, stg, journal>>
    /\ UNCHANGED <<powers, tfaults, envJobs, opsUsed, refAns>>

\* Power loss: whatever was not made durable by an fsync may independently be lost.
\* - a version entry not yet durable in state/ may disappear;
\* - a version whose data was not fsynced may be torn (data partly lost; commit.json kept or lost);
\* - CURRENT may revert to its durable value;
\* - the tmp dir is dropped (it is never durable; every writer deletes it before use anyway);
\* - per block: blocks/<i>/ and blocks/<i>/staging/ are never fsynced in their parents, so a
\*   block may lose its staging dir, or its whole dir (snapshot and staging);
\* - if the journal's directory entries are not fsynced (JournalDurable = FALSE, as implemented:
\*   F2), a block may also lose decisions.jsonl (with its whole dir, or the file entry alone);
\*   the fsynced lines of a surviving file survive.
Settle(v) == IF v.sync THEN {v}
             ELSE {[v EXCEPT !.sync = TRUE],
                   [v EXCEPT !.sync = TRUE, !.ok = FALSE],
                   [v EXCEPT !.sync = TRUE, !.ok = FALSE, !.m = NONE]}
VerChoices(j) == IF j \in durVer THEN Settle(ver[j]) ELSE Settle(ver[j]) \cup {NONE}
Unsure == {j \in VerIdx : ver[j] # NONE /\ (j \notin durVer \/ ~ver[j].sync)}

JournalLossChoices == IF JournalDurable THEN {{}} ELSE SUBSET BlkIdx
\* An append in flight whose fsync did not complete may leave a torn line.
TearChoices == IF inflight # NONE /\ ExternalJournal THEN {{}, {inflight.k.b}} ELSE {{}}

PowerLoss ==
    /\ powers < MaxPower
    /\ powers' = powers + 1
    /\ \E f \in [Unsure -> UNION {VerChoices(j) : j \in Unsure}] :
         /\ \A j \in Unsure : f[j] \in VerChoices(j)
         /\ ver' = [j \in VerIdx |-> IF j \in Unsure THEN f[j] ELSE ver[j]]
    /\ \E c \in {curV, curD} : curV' = c /\ curD' = c
    /\ durVer' = {j \in VerIdx : ver'[j] # NONE}
    /\ tmp' = NONE
    /\ \E g \in [BlkIdx -> {"keep", "staging", "all"}] :
         /\ snap' = [i \in BlkIdx |-> IF g[i] = "all" THEN NONE ELSE snap[i]]
         /\ stg' = [i \in BlkIdx |-> IF g[i] = "keep" THEN stg[i] ELSE NoStg]
    /\ \E gone \in JournalLossChoices, tear \in TearChoices :
         /\ journal' = {e \in journal : e.k.b \notin gone}
         /\ torn' = (torn \cup tear) \ gone
    /\ LoseInflight
    /\ Finish
    /\ UNCHANGED <<D, crashes, tfaults, envJobs, opsUsed, refAns>>

-----------------------------------------------------------------------------
(* NC4: a process without the lock runs recovery anyway                       *)
-----------------------------------------------------------------------------
ReaderDeleteTmp ==
    /\ ReaderRecovers /\ wpc # "idle" /\ tmp # NONE
    /\ tmp' = NONE
    /\ UNCHANGED <<D, ver, durVer, curV, curD, snap, stg, journal, torn>>
    /\ UNCHANGED <<memVars, budgetVars, histVars>>

ReaderRollForward ==
    /\ ReaderRecovers /\ wpc # "idle" /\ RollForwardable
    /\ curV' = curV + 1 /\ curD' = curV + 1 /\ durVer' = Present
    /\ UNCHANGED <<D, ver, tmp, snap, stg, journal, torn, memVars, budgetVars, histVars>>

-----------------------------------------------------------------------------
WriterStep ==
    \/ RecCtor \/ RecRun \/ RecCommit \/ Define \/ Refused \/ Loop
    \/ \E t \in Tasks : RunTaskOK(t) \/ RenameCapped(t) \/ NotSupplied(t)
    \/ BlockStaged \/ ClosePrep
    \/ Begin \/ ApplyOp \/ ApplyDirect \/ ApplyReplay \/ ApplyCall \/ ApplyRecord \/ Copy
    \/ WriteMeta \/ FsyncTreeStep \/ Rename \/ DirSync1 \/ SwitchCurrent \/ DirSync2
    \/ ErrorExit

Faults ==
    \/ Crash \/ TornAppendCrash \/ PowerLoss \/ StopPartial \/ OpRefused \/ ApplyFails
    \/ \E t \in Tasks : TaskCapped(t)

Env ==
    \/ \E r \in EnvReqs \cup {ExactReq} : StartRun(r)
    \/ \E o \in Ops : StartOp(o)
    \/ \E i \in BlkIdx : StartClose(i)
    \/ StartRecover

Reader == ReaderDeleteTmp \/ ReaderRollForward

Next == WriterStep \/ Faults \/ Env \/ Reader

Spec == Init /\ [][Next]_vars

\* Liveness assumptions: (1) the writer keeps taking steps while it holds the lock (WF);
\* (2) environment assumption: the operator keeps resuming with the stream's full task list
\* (WF on StartExact). Faults, other-list and append runs, close_partial, recover-only jobs and
\* operator actions are bounded by the constants, so they eventually stop.
StartExact == StartRun(ExactReq)
FairSpec == Spec /\ WF_vars(WriterStep) /\ WF_vars(StartExact)

-----------------------------------------------------------------------------
(* Invariants                                                                *)
-----------------------------------------------------------------------------
TypeOK ==
    /\ D = NONE \/ /\ D.id \in {"A", "B"}
                   /\ DOMAIN D.blocks = 1..Len(D.blocks)
                   /\ \A i \in DOMAIN D.blocks : D.blocks[i] \subseteq Tasks
    /\ \A j \in VerIdx : ver[j] = NONE \/ ver[j] \in VRec
    /\ durVer \subseteq VerIdx
    /\ curV \in VerIdx /\ curD \in VerIdx
    /\ tmp = NONE \/ tmp \in TmpRec
    /\ snap \in [BlkIdx -> VerIdx \cup {NONE}]
    /\ \A i \in BlkIdx, t \in Tasks :
          stg[i][t] = NONE \/ stg[i][t] \in [st : {"ok", "capped"}, rv : VerIdx, rc : SUBSET Items]
    /\ journal \subseteq JEntry
    /\ torn \subseteq BlkIdx
    /\ wpc \in PCs
    /\ job \in {NONE, "run", "op", "close", "recover"}
    /\ bi \in 0..MaxBlocks
    /\ cbase \in VerIdx
    /\ left \subseteq Items
    /\ inflight = NONE \/ inflight \in JEntry
    /\ crashes \in 0..MaxCrash /\ powers \in 0..MaxPower
    /\ tfaults \in 0..MaxTaskFault /\ envJobs \in 0..MaxEnvJobs /\ opsUsed \subseteq Ops
    /\ slack \in [Keys -> -9..9]
    /\ refAns \in [Keys -> Answers \cup {NONE}]

\* CURRENT (volatile and durable view) names a renamed version whose content and
\* commit.json are intact and durable.
CurrentComplete == DurablyComplete(curV) /\ DurablyComplete(curD)
\* Weaker: CURRENT names an intact version with commit.json (durability not required).
CurrentIntact == Complete(curV)

BlockVers == {j \in 1..curV : HasMeta(j) /\ ver[j].m.kind = "block"}
OpVers == {j \in 1..curV : HasMeta(j) /\ ver[j].m.kind = "operator"}
CommittedTasks == UNION {ver[j].m.tasks : j \in BlockVers}
CommittedOps == {ver[j].m.op : j \in OpVers}
Covered == UNION {ver[j].m.tasks \cup ver[j].m.skipped : j \in BlockVers}

\* Every version with commit.json is intact, names its parent, and is exactly its parent
\* plus its own delta; block numbering follows blocks_committed. v0 never changes.
ChainOK ==
    /\ ver[0] = V0
    /\ \A j \in 1..MaxVer : HasMeta(j) =>
          /\ ver[j].ok
          /\ ver[j].m.from = j - 1
          /\ ver[j].m.kind # "init"
          /\ Complete(j - 1)
          /\ ver[j].c = Plus(ver[j - 1].c, DeltaM(ver[j].m))
          /\ \A x \in Items \ DeltaM(ver[j].m) : ver[j].a[x] = ver[j - 1].a[x]
          /\ ver[j].m.kind = "block" =>
                /\ ver[j].m.blk = ver[j - 1].m.bc
                /\ ver[j].m.bc = ver[j - 1].m.bc + 1
          /\ ver[j].m.kind = "operator" => ver[j].m.bc = ver[j - 1].m.bc

\* The block-kind versions in the CURRENT chain are blocks 0..n-1, in order, each once.
BlocksExactlyOnce ==
    /\ {ver[j].m.blk : j \in BlockVers} = 0..(BCcur - 1)
    /\ Cardinality(BlockVers) = BCcur
    /\ \A j1, j2 \in BlockVers : j1 < j2 => ver[j1].m.blk < ver[j2].m.blk

\* CURRENT holds every committed task's and operator action's evidence exactly once.
EvidenceExactlyOnce ==
    ver[curV] # NONE =>
       \A x \in Items : ver[curV].c[x] = IF x \in CommittedTasks \cup CommittedOps THEN 1 ELSE 0

\* No version anywhere holds any evidence item twice.
NoDoubleApply == \A j \in VerIdx : ver[j] # NONE => \A x \in Items : ver[j].c[x] <= 1

\* An operator invocation is published in at most one version.
OpAtMostOnce == \A o \in Ops : Cardinality({j \in VerIdx : HasMeta(j) /\ ver[j].m.op = o}) <= 1

\* Decision replay: every published block version used, for each of its evidence items, the
\* first answer ever recorded for that key (journaled, or in NC5 written into a tmp version):
\* the published state is a function of the recorded decisions. The journal holds exactly
\* those answers, one entry per key.
DecisionReplay ==
    /\ \A j \in 1..MaxVer :
          (HasMeta(j) /\ ver[j].m.kind = "block") =>
             \A x \in ver[j].m.tasks \cap ModelTasks :
                ver[j].a[x] = refAns[[b |-> ver[j].m.blk, t |-> x, base |-> ver[j].m.from]]
    /\ \A e \in journal : e.ans = refAns[e.k]
    /\ \A e1, e2 \in journal : e1.k = e2.k => e1 = e2

\* Each decision is bought at most once, plus once more per call lost in flight by a crash
\* (paid calls <= 1 + calls lost in flight, i.e. slack >= 0).
DecisionsBoughtOnce == \A k \in Keys : slack[k] >= 0

\* Block-frozen reads: every staged task of block i read the block's snapshot, a version
\* with exactly i committed blocks, and saw only evidence of tasks defined in blocks 0..i-1.
EarlierDefined(i) == IF D = NONE \/ i > Len(D.blocks) THEN {} ELSE TasksOf(SubSeq(D.blocks, 1, i))
BlockFrozen ==
    \A i \in BlkIdx, t \in Tasks : stg[i][t] # NONE =>
        /\ snap[i] # NONE
        /\ stg[i][t].rv = snap[i]
        /\ BCof(snap[i]) = i
        /\ stg[i][t].rc \cap Tasks \subseteq EarlierDefined(i)

SnapshotOK == \A i \in BlkIdx : snap[i] # NONE => DurablyComplete(snap[i]) /\ BCof(snap[i]) = i

\* No silent skip: every block a run has passed (reported) is committed or explicitly skipped.
NoSilentSkip ==
    (job = "run" /\ wpc = "loop") =>
        \A i \in 1..bi : i <= Len(rdef) => rdef[i] \subseteq Covered

\* The defensive corruption / rename-clash / overflow paths are unreachable.
NoErrorPath == wpc \notin {"corrupt", "clash", "overflow"}

\* A run executes or commits only after its request matched stream.json, and it runs
\* stream.json's blocks.
RunsOnlyWhenAccepted ==
    (job = "run" /\ wpc \in {"rrec", "loop", "block"} \cup CommitPCs) =>
        /\ D # NONE /\ req.id = D.id /\ req.tasks \subseteq DTasks
        /\ rdef = D.blocks
        /\ (req.append \/ req.tasks = DTasks)

\* A run is refused only if the protocol says so; in particular a resume with the stream's
\* full task list (after any append, including a short last block) is accepted.
RefusedOnlyIfMismatched == wpc = "refused" => ~SpecAccepts(req)

\* A committed block's tasks + skipped are exactly its defined membership.
MembershipOK ==
    \A j \in VerIdx : (HasMeta(j) /\ ver[j].m.kind = "block") =>
        /\ D # NONE /\ ver[j].m.blk < Len(D.blocks)
        /\ ver[j].m.tasks \cup ver[j].m.skipped = D.blocks[ver[j].m.blk + 1]
        /\ ver[j].m.tasks \cap ver[j].m.skipped = {}
        /\ ver[j].m.tasks # {}

DefinitionOK ==
    D # NONE => \A i, i2 \in DOMAIN D.blocks :
                   /\ D.blocks[i] # {}
                   /\ i # i2 => D.blocks[i] \cap D.blocks[i2] = {}

\* Abstraction guard: state/ is never fsynced while a tmp dir exists, so tmp entries are never
\* durable (justifies dropping tmp on power loss). Writer-side recovery deletes tmp first.
TmpNeverDurable == wpc \in {"dsync1", "dsync2"} => tmp = NONE

-----------------------------------------------------------------------------
(* Action properties                                                         *)
-----------------------------------------------------------------------------
Visible(v) == IF v = NONE THEN NONE ELSE [c |-> v.c, a |-> v.a, m |-> v.m, ok |-> v.ok]

\* A renamed version is never modified. It may disappear only through a power loss before
\* its rename was durable, and only if CURRENT does not name it afterwards.
PublishedImmutable ==
    [][\A j \in VerIdx : ver[j] # NONE =>
          \/ Visible(ver'[j]) = Visible(ver[j])
          \/ (ver'[j] = NONE /\ j \notin durVer /\ j # curV')]_vars

\* Once CURRENT names a version, the state that recovery reaches is never older.
NoLostCommit == [][RecoveredCur' >= curV]_vars

\* Once CURRENT holds an item (block evidence or an operator action), recovery never loses it.
HasCur(x) == ver[curV] # NONE /\ ver[curV].c[x] >= 1
HasRec(x) == ver[RecoveredCur] # NONE /\ ver[RecoveredCur].c[x] >= 1
ItemsNeverLost == [][\A x \in Items : HasCur(x) => HasRec(x)']_vars

\* Append only adds blocks after the existing ones; identity and membership never change.
AppendOnly ==
    [][D # NONE => /\ D' # NONE /\ D'.id = D.id
                   /\ Len(D'.blocks) >= Len(D.blocks)
                   /\ \A i \in 1..Len(D.blocks) : D'.blocks[i] = D.blocks[i]]_D

\* Recovery steps never change the logical state.
LogicalView == <<D, snap, stg, journal, RecoveredCur,
                 [j \in VerIdx |-> IF j <= RecoveredCur THEN Visible(ver[j]) ELSE NONE]>>
RecoveryNoOp ==
    [][(wpc \in {"rec", "rrec", "crec"} /\ crashes' = crashes /\ powers' = powers)
         => LogicalView' = LogicalView]_vars

\* A refused run ends without touching the disk.
RefusedRunNoEffect ==
    [][(\/ wpc = "define" /\ wpc' = "refused"
        \/ wpc = "refused" /\ crashes' = crashes /\ powers' = powers)
         => UNCHANGED diskVars]_vars

-----------------------------------------------------------------------------
(* Liveness                                                                  *)
-----------------------------------------------------------------------------
EveryBlockCommitted ==
    \A i \in BlkIdx : (D # NONE /\ i < Len(D.blocks)) ~> (BCcur > i)
AllCommittedEventually == <>[](D # NONE /\ BCcur = Len(D.blocks))

-----------------------------------------------------------------------------
(* Vacuity probes: each must be VIOLATED in the main model (run one at a time) *)
-----------------------------------------------------------------------------
VacNoAllCommitted == ~(D # NONE /\ Len(D.blocks) = MaxBlocks /\ BCcur = MaxBlocks)
VacNoOpBeforeBlock == ~\E j \in 2..MaxVer :
                         HasMeta(j) /\ ver[j].m.kind = "block" /\ HasMeta(j - 1)
                         /\ ver[j - 1].m.kind = "operator"
VacNoOpBetweenSnapshotAndCommit ==
    ~\E j \in 1..MaxVer : HasMeta(j) /\ ver[j].m.kind = "block" /\ snap[ver[j].m.blk] # NONE
                          /\ ver[j].m.from # snap[ver[j].m.blk]
VacNoClosePartial == ~\E j \in VerIdx : HasMeta(j) /\ ver[j].m.skipped # {}
VacNoRollForward == ~(wpc \in {"rec", "rrec", "crec"} /\ RollForwardable)
VacNoTwoPending == ~(RollForwardable /\ HasMeta(curV + 2) /\ ver[curV + 2].m.from = curV + 1)
VacNoCurrentRevertable == curV = curD
VacNoPowerLoss == powers = 0
VacNoRefusal == wpc # "refused"
VacNoResumeAfterShortAppend ==
    ~(job = "run" /\ wpc = "loop" /\ ~req.append /\ D # NONE
      /\ Len(D.blocks) > Len(Blocks(InitTasks)) /\ req.tasks = DTasks
      /\ \E i \in DOMAIN D.blocks : i < Len(D.blocks) /\ Cardinality(D.blocks[i]) < BlockSize)
VacNoCappedRerun == ~(wpc = "block" /\ \E t \in Tasks : stg[bi][t] # NONE /\ stg[bi][t].st = "capped")
VacNoNoopCommit == ~(wpc = "begin" /\ IsNoop)
VacNoSnapshotReuse == ~(wpc = "loop" /\ bi < Len(rdef) /\ bi = BCcur /\ snap[bi] # NONE)
VacNoVolatileRenamedVersion == ~\E j \in VerIdx : ver[j] # NONE /\ j \notin durVer
VacNoOpRefusable == ~(wpc = "apply" /\ what.kind = "operator")
VacNoReplay == ~(wpc = "apply" /\ what.kind = "block" /\ inflight = NONE /\ left # {}
                 /\ Min(left) \in ModelTasks /\ Journaled(ItemKey(Min(left))) # {})
\* (action probe, check as PROPERTY) a crash or power loss hits a model call in flight
VacActNoInflightLoss == [][~(inflight # NONE /\ wpc' = "idle")]_vars
VacNoSecondAnswer == \A k \in Keys : refAns[k] # "b"
VacNoTornTail == torn = {}
VacNoUnrecoveredStart ==   \* a job starts on a stale CURRENT (constructor skipped recovery)
    ~(wpc \in {"define", "crec", "cprep"} /\ RollForwardable)

=============================================================================
