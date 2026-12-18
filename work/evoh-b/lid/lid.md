# LID telemetry (D-7 diagnostics)

Both conditions are reported separately; LID needs both. (a) trajectory transfer: mean weighted-Jaccard similarity of the 3 nearest successful same-epoch DEV runs (other tasks) >= 0.25, and the run's reward within 0.5 of its 3 nearest neighbours' mean reward of the same kind. (b) sub-call success: deterministic-oracle pass rate >= 0.8. Second-model judgments are agreement, not correctness. `unavailable` means the inputs of a check are missing (no reward, too few neighbours, no oracle-checked sub-calls); it is not a failure.

Thresholds are UNCALIBRATED. LID is never evidence of compositional generalization.

## Recorded validation

- n_runs: 273
- n_tasks: 21
- success_rate: 0.5311
- AUC of `sim_success_knn` for success: 0.4869 (95% task-bootstrap [0.3435, 0.6307])
- AUC of `neighbor_reward` for success: 0.6394 (95% task-bootstrap [0.5533, 0.7193])
- AUC of `sim_success_minus_failed` for success: 0.6555 (95% task-bootstrap [0.5582, 0.7422])

## Runs

| run | epoch | (a) sim | (a) reward gap | (a) | (b) oracle rate (n) | (b) | agreement | LID |
|---|---|---|---|---|---|---|---|---|
| `experience/gson-fault-b16a9bedb5-views-r0` | p-track-phase4:luna-medium | 0.548 | +0.00 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-b16a9bedb5-views-r1` | p-track-phase4:luna-medium | 0.657 | +0.00 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-b16a9bedb5-views_exp-r0` | p-track-phase4:luna-medium | 0.538 | -1.00 | False | n/a (0) | unavailable | n/a | False |
| `experience/gson-fault-b16a9bedb5-views_exp-r1` | p-track-phase4:luna-medium | 0.602 | +1.00 | False | n/a (0) | unavailable | n/a | False |
| `experience/gson-fault-f617c58f90-memory_exp-r0` | p-track-phase4:luna-medium | 0.676 | +1.00 | False | n/a (0) | unavailable | n/a | False |
| `experience/gson-fault-f617c58f90-memory_exp-r1` | p-track-phase4:luna-medium | 0.585 | +0.67 | False | n/a (0) | unavailable | n/a | False |
| `experience/gson-fault-f617c58f90-stock-r0` | p-track-phase4:luna-medium | 0.719 | +0.00 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-f617c58f90-stock-r1` | p-track-phase4:luna-medium | 0.591 | +0.00 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-f617c58f90-views-r0` | p-track-phase4:luna-medium | 0.608 | +0.33 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-f617c58f90-views-r1` | p-track-phase4:luna-medium | 0.632 | +0.33 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-f617c58f90-views_exp-r0` | p-track-phase4:luna-medium | 0.571 | +0.33 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-f617c58f90-views_exp-r1` | p-track-phase4:luna-medium | 0.563 | +1.00 | False | n/a (0) | unavailable | n/a | False |
| `experience/gson-fault-fc6c9f1d1e-memory_exp-r0` | p-track-phase4:luna-medium | 0.686 | +0.33 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-fc6c9f1d1e-memory_exp-r1` | p-track-phase4:luna-medium | 0.625 | +0.33 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-fc6c9f1d1e-stock-r0` | p-track-phase4:luna-medium | 0.712 | +0.33 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-fc6c9f1d1e-stock-r1` | p-track-phase4:luna-medium | 0.647 | +0.33 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-fc6c9f1d1e-views-r0` | p-track-phase4:luna-medium | 0.625 | +0.33 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-fc6c9f1d1e-views-r1` | p-track-phase4:luna-medium | 0.626 | +0.00 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-fc6c9f1d1e-views_exp-r0` | p-track-phase4:luna-medium | 0.629 | +0.00 | True | n/a (0) | unavailable | n/a | unavailable |
| `experience/gson-fault-fc6c9f1d1e-views_exp-r1` | p-track-phase4:luna-medium | 0.617 | +0.00 | True | n/a (0) | unavailable | n/a | unavailable |

### Unavailable inputs

- `experience/gson-fault-b16a9bedb5-views-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-b16a9bedb5-views-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-b16a9bedb5-views_exp-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-b16a9bedb5-views_exp-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-f617c58f90-memory_exp-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-f617c58f90-memory_exp-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-f617c58f90-stock-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-f617c58f90-stock-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-f617c58f90-views-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-f617c58f90-views-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-f617c58f90-views_exp-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-f617c58f90-views_exp-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-fc6c9f1d1e-memory_exp-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-fc6c9f1d1e-memory_exp-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-fc6c9f1d1e-stock-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-fc6c9f1d1e-stock-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-fc6c9f1d1e-views-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-fc6c9f1d1e-views-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-fc6c9f1d1e-views_exp-r0`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
- `experience/gson-fault-fc6c9f1d1e-views_exp-r1`: (b) sub-calls: 0 oracle-checked sub-call(s), 1 required
