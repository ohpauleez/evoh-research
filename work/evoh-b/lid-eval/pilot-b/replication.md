# Pilot B replication: does `h0p` lose on the attractor faults? (2026-12-19)

**Status:** pre-registered before launch. Part of the pre-Stage-B decisions ([../pre-stage-b-decisions.md](../pre-stage-b-decisions.md),
decision 1).

## Hypothesis

H-rep: on the two DEV faults where `h0p` lost repeatedly (`gson-fault-672a05c613`, `gson-fault-ae5bfb19ff`; pooled
over Stage A, Stage A′ and pilot B: `h0` 5 of 5 and 5 of 5, `h0p` 1 of 8 and 2 of 8), the current `h0p` arm (programs
and hooks) passes less often than `h0`. `gson-fault-6294a2d4a6` (sign flipped between stages) is a control task.

The two faults were selected after seeing the losses, so this run is the test; the earlier runs are not counted.

## Design

- Code: the current stream epoch `epoch:1b355298b11393c0` (before any pre-Stage-B fix).
- Tasks: the three DEV singles above. Arms: `h0`, `h0p` (programs and hooks), `h0p-nohooks`; r = 6 each; 54 runs.
- Purpose `reference` (DEV), parallel 6, cap $2.50. Evaluation id `pilotb-rep-attractors`.

## Decision rule (fixed before launch)

- **Replicated** if, on **both** attractor faults, `h0` passes at least 5 of 6 and `h0p` at most 2 of 6. Then the next
  step tests the program listing text (an `h0` arm with the listing text but no tool), and the listing rewording
  (decision 2, fix e) is adopted.
- **Not replicated** otherwise: the gap is treated as chance, and the listing is left unchanged.
- `h0p-nohooks` and the control task are descriptive: they show whether a replicated gap needs the hooks.

## Result (2026-12-19 16:03; 54 runs completed, $1.27, 0 infrastructure errors)

| Task | `h0` | `h0p` | `h0p-nohooks` |
|---|---:|---:|---:|
| `gson-fault-672a05c613` | 2/6 | 1/6 | 0/6 |
| `gson-fault-ae5bfb19ff` | 3/6 | 4/6 | 5/6 |
| `gson-fault-6294a2d4a6` (control) | 3/6 | 2/6 | 2/6 |
| Pooled | 8/18 | 7/18 | 7/18 |

**Not replicated.** `h0` passed 2 of 6 and 3 of 6 on the attractor faults, not ≥ 5 of 6; on `ae5bfb19ff` `h0p` passed
4 of 6. The earlier `h0` record on these faults (5 of 5 each) was regression-prone selection after the fact. All three
arms pass these hard faults about 40% of the time, so a 2-run difference per arm is mostly noise, and pilot B's
`h0p − h0` of −0.125 is consistent with chance. Per the rule: the program listing is left unchanged (decision 2,
fix e, not adopted), and no listing-only arm is run.

The first attempt stopped at its spend cap after 22 runs (the cap was below the reservation headroom for parallel 6);
the run resumed with cap $4.50 and the schedule was completed unchanged.
