"""Materialize pilot-v1 design contracts and synthetic examples; never run solver episodes."""
import hashlib
import json
from pathlib import Path

from memory_contract import STOP_WORDS, TEXT_BUDGETS, rank_records
from pilot_policy import PROTOCOL, SCHEMA_VERSION, CONTINUATION_PROMPT, sandbox_config
from schema_contracts import build_schemas

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PREFIX = 'work/experimental-baseline-design/'
MANIFEST = 'work/initial-domain-selection/data/task-manifest.json'
RUNTIME = 'work/pilot-runtime-qualification/data/'
STUDY = 'work/pilot-experience-reuse/data/'


def write(name, value):
    # Keep one explicit active protocol across materialized artifacts and examples.
    def version(item):
        if isinstance(item, dict):
            return {k: (PROTOCOL if k == 'protocol_id' and isinstance(v, str) else
                        SCHEMA_VERSION if k == 'schema_version' and isinstance(v, int) else version(v))
                    for k, v in item.items()}
        if isinstance(item, list):
            return [version(v) for v in item]
        return item
    value = version(value)
    path = HERE/name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2)+'\n')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    register = HERE/'data/pilot-input-register.json'
    if not register.exists():
        write('data/pilot-input-register.json', {'schema_version': 2, 'protocol_id': 'pilot-v1',
            'scope': 'user-approved review revision; project state remains a mutable closeout document',
            'inputs': [{'path': 'baseline-review.md', 'sha256': sha(ROOT/'baseline-review.md')}],
            'operator_decisions': ['prototype first on stock OpenCode', 'log memory cost without amortized-match criterion',
                'operator-confirmed held-out finals', 'container/bwrap path boundary', 'smoke-first calibration',
                 'pilot evidence sizes later in-depth study']})
    second_register = HERE/'data/review-b-input-register.json'
    if not second_register.exists():
        write('data/review-b-input-register.json', {'schema_version': 3, 'protocol_id': PROTOCOL,
            'inputs': [{'path': 'baseline_review_b.md', 'sha256': sha(ROOT/'baseline_review_b.md')}],
            'scope': 'user-approved B10-B19 and analysis corrections within the current work item'})
    original = json.loads((ROOT/MANIFEST).read_text())
    roles = {**{f'G{i:02}': 'source' for i in range(1, 5)}, 'G05': 'near-transfer',
        'G06': 'near-transfer', 'G07': 'diagnostic', 'G08': 'recovery',
        'J01': 'cross-repo-transfer', 'J02': 'cross-repo-transfer', 'J03': 'excluded', 'J04': 'cross-repo-transfer'}
    tasks = []
    for task in original['tasks']+original['hard_variants']:
        family = task['id'].removesuffix('-hard')
        tasks.append({'id': task['id'], 'family': family, 'role': roles[family],
            'repository': task['repository'], 'commit': task['commit'],
            'presentation': task.get('tier', 'easy'), 'manifest': MANIFEST, 'manifest_sha256': sha(ROOT/MANIFEST),
            'overlay': task['starting_state'].get('overlay'), 'overlay_sha256': task['starting_state'].get('overlay_sha256'),
            'recipe': task.get('source_recipe'), 'visible_checks': task['visible_checks'],
            'allowed_edits': task['allowed_edits'], 'difficulty': 'unmeasured', 'runnable': False,
            'gate': 'J03' if family == 'J03' else 'PACKAGE', 'start_state': 'canonical, independent of prior success'})
    for id_, role, definition in [
        ('VEK-T01-core-v1', 'vek-calibration', 'dispatch implementation under frozen declaration contracts'),
        ('VEK-T02-order-v1', 'vek-calibration', 'calibrated minimum-order repair'),
        ('OPT01', 'fixture', 'integer top-k evaluator fixture only'), ('OPT02', 'fixture', 'interval union fixture only'),
        ('OPT03', 'optimization-qualification', 'Gson number scanner'),
        ('OPT04', 'optimization-qualification', 'Jackson Base64'),
        ('OPT05', 'deferred', 'vector UTF-8 needs hardware/profile calibration')]:
        tasks.append({'id': id_, 'family': id_, 'role': role, 'definition': definition, 'runnable': False,
                      'gate': 'VEK' if id_.startswith('VEK') else 'OPT'})
    future = [t['id'] for t in tasks if t['role'] in ['near-transfer', 'cross-repo-transfer'] and t.get('presentation') == 'easy']
    source = [t['id'] for t in tasks if t['role'] == 'source' and t['presentation'] == 'easy']
    write('data/task-roster.json', {'schema_version': 2, 'protocol_id': 'pilot-v1', 'tasks': tasks,
        'source_roles': source, 'future_roles': future, 'excluded': ['J03'],
        'final_policy': 'new sibling instances; operator seals/attests before future calibration; fresh final seeds'})
    arms = []
    for id_, memory, factor in [('N', 'none', 1), ('R', 'episodic', 1), ('D', 'procedural-document', 1), ('S', 'none', 2)]:
        arms.append({'id': id_, 'memory': memory, 'allowance_multiplier': factor, 'attempts': 1,
            'request_cap': None, 'step_cap': None, 'wall_minutes': None, 'cap_source': 'LIMITS receipt from 27 N calibration runs',
            'fresh_session': True, 'fresh_workspace': True, 'fresh_state': True,
            'probe_writes': False, 'private_feedback_during_probes': False,
            'parameter_updates': False, 'native_state': False, 'learned_values': False, 'writes': [],
            'memory_byte_cap': 8192 if id_ in ['R', 'D'] else 0,
            'selection': 'S uses final continuation candidate, never best of first/final; other arms use submitted/cap candidate',
            'continuation_prompt': CONTINUATION_PROMPT if id_ == 'S' else None,
            'continuation_count': 1 if id_ == 'S' else 0,
            'inference_scaling': id_ == 'S'})
    write('data/arm-contracts.json', {'schema_version': 2, 'protocol_id': 'pilot-v1',
        'baseline': 'sandboxed stock OpenCode; daily workflow differences recorded', 'arms': arms,
        'recipient': {'provider': 'github-copilot', 'model': 'gpt-6.1-sol', 'variant': None, 'agent': 'build',
                      'availability': 'confirm before launch'},
        'ecological_track': {'arm': 'P', 'phase': 'ecological', 'pool_with_task_results': False,
            'schedule': 'one already-planned real daily task after smoke; three opt-in memory-assisted daily episodes after development comparison'},
        'bank': {'mode': 'fixed', 'source_count': len(source), 'bank_count': 3,
            'source_acquisition': 'all predesignated N source-calibration episodes; including failures; no recollection',
            'source_requests': None, 'construction_requests': None, 'horizon': len(future),
            'same_source_selection_R_D': True, 'frozen': True,
            'retrieval': 'brief-bm25-k1=1.2-b=0.75-stopwords-v1', 'zero_score': 'no-match; no injection',
            'source_envelope': '45 wall minutes / 256 primary steps; distinct from comparative limits',
            'construction': {'maximum_invocations_per_record': 2, 'maximum_minutes_per_record': 5,
                             'fallback': 'No procedural document available for this source episode.'}},
        'cost_policy': 'log observed acquisition/construction/evaluation; no amortized-match decision criterion',
        'matching': {'dimensions': 'primary steps-and-wall preferred; wall-only fallback; exact requests deferred',
            'unmatched': ['acquisition', 'construction', 'realized cost', 'tokens', 'FLOPs', 'energy', 'dollars']},
        'adaptation_feedback': ['visible_checks', 'agent_tests', 'development_outcome_category']})
    blocks = []
    for i in range(3):
        blocks.append({'replicate': i+1, 'source': source if i % 2 == 0 else list(reversed(source)),
            'future': future if i % 2 == 0 else list(reversed(future)), 'intervening': [],
            'freeze_after_source': True, 'arm_order': ['N', 'R', 'D', 'S'][i:]+['N', 'R', 'D', 'S'][:i],
            'probe_writes': False, 'feedback_to_adaptation': [], 'code_start_depends_on_prior_success': False})
    write('data/schedule-template.json', {'schema_version': 2, 'protocol_id': 'pilot-v1',
        'minimum_delay_episodes': 0, 'selected_stratum': None, 'stratum_gate': 'SMOKE',
        'candidate_strata': ['easy', 'hard'], 'hard_rule': 'append -hard to source/future IDs only',
        'replications': {'fixed': 3, 'automatic_extension': False}, 'expansion': 'task-major, one stratum, one replicate at a time',
        'rotation_limit': 'three blocks are not a complete Latin square; drift guard only',
        'blocks': blocks, 'smoke': {'tasks': ['G01', 'G08', 'G04-hard'], 'maximum_minutes': 45,
            'primary_step_guard': 256, 'exact_request_enforcement_required': False,
            'fallback': 'external wall watchdog; steps observed/soft, requests unknown; no request-matched claim',
            'checkpoints': 'after completed edit/tool boundaries; record observed request/step/time coordinate',
            'candidate_step_milestones': [20, 40, 80, 128, 256]},
        'calibration': {'replicates_per_task': 3, 'roles': ['source', 'near-transfer', 'cross-repo-transfer'],
            'acquisition_wall_minutes': 45, 'acquisition_primary_step_guard': 256,
            'candidate_wall_minutes': [15, 30, 45], 'candidate_primary_steps': [20, 40, 80, 128, 256],
            'cap_rule': 'select lexicographically by wall then steps, preserving all full-envelope solved episodes at policy-selected cap checkpoints; failures remain in denominator',
            'checkpoint_rule': 'latest completed-tool checkpoint at cap or earlier submission, never earliest hidden-correct checkpoint',
            'hard_rule': 'smoke chooses provisional stratum; all 27 selected-stratum N runs set limits; no automatic stratum switch or recollection for smaller comparative budgets',
            'maximum_episodes': 3*(len(source)+len(future)), 'reuse_source_as_banks': True},
        'diagnostics': ['oracle-only-when-frozen-mapping-differs', 'mismatch-G03-to-G05',
                        'G07-absent', 'G07-stale', 'G07-corrected', 'empty-bank-reset'],
        'diagnostic_max_episodes': 12, 'final_batch_replicates': 3, 'cost_matching': False})
    write('data/memory-policy.json', {'schema_version': 1, 'format': 'pilot-memory-v1',
        'attachment_bytes': 8192, 'text_budgets_encoded_json_string': TEXT_BUDGETS,
        'mandatory': ['record_id', 'task_id', 'pin', 'presentation', 'raw_trace_id', 'outcome', 'source_sha256'],
        'overflow': 'shrink observations/actions/brief/verification; never truncate whole JSON; reject unfit metadata',
        'patch': 'whole patch or complete-hunk excerpt explicitly not applicable; otherwise omitted-oversize',
        'same_R_D_input': True, 'retrieval_fields': ['brief'], 'stop_words': sorted(STOP_WORDS),
        'k1': 1.2, 'b': 0.75, 'empty_query': 'no-match', 'zero_overlap': 'no-match',
        'tie': 'lexicographic record_id', 'ranking_scope': 'source briefs only; no tool outputs/outcomes/final labels',
        'budgets_redistributed': False, 'model_view': 'canonical envelope including provenance metadata; matched R/D construction input',
        'stop_words_development_tuned': True, 'patch_exporter': 'git diff --no-ext-diff --no-textconv --binary; non-git multi-file excerpts rejected'})
    mappings = {}
    for stratum, suffix in [('easy', ''), ('hard', '-hard')]:
        entries = {t['id']: t for t in original['tasks']+original['hard_variants']}
        records = [{'record_id': id_, 'brief': entries[id_+suffix]['brief']} for id_ in source]
        rows = []
        for id_ in future:
            ranking = rank_records(entries[id_+suffix]['brief'], records)
            oracle = {'G05': 'G01', 'G06': 'G03'}.get(id_)
            rows.append({'task_id': id_+suffix, **ranking, 'oracle': oracle,
                         'run_oracle_diagnostic': oracle is not None and oracle != ranking['selected_record_id'],
                         'match_note': 'weak generic-word match; report separately, no post-hoc exclusion' if id_ == 'J02' else 'development pairing, not relevance proof'})
        mappings[stratum] = rows
    write('data/retrieval-mapping.json', {'schema_version': 3, 'protocol_id': PROTOCOL, 'strata': mappings,
        'final_policy': 'compute privately from final briefs after retrieval is frozen, bind manifest mapping receipt; no tuning',
        'construction_policy': 'construct all four documents for frozen final/daily pool; log unused development records'})
    write('data/sandbox-acquisition-config.json', sandbox_config())
    routes = ['/api/agent/{agentID}', '/api/model/default', '/api/skill', '/api/plugin', '/api/mcp',
              '/api/reference', '/api/debug/location', '/api/config/shell', '/api/experimental/session/stats',
              '/api/experimental/session/{sessionID}/instructions/entries']
    write('data/configuration-contract.json', {'schema_version': 2, 'protocol_id': 'pilot-v1',
        'installation': 'unmodified stock binary; pin actual CLI and running-server versions',
        'historical_observation': PREFIX+'data/configuration-observation.json',
        'pilot_observation': PREFIX+'data/pilot-runtime-observation-attempt3.json',
        'stats_query_observation': PREFIX+'data/pilot-stats-query-observation.json', 'resolved_routes': routes,
        'resolved_effective_capture': {'status': 'open', 'gate': 'F1a',
            'required': ['explicit location/session', 'agent/model/permissions', 'prompt identities and coverage limits',
                         'tools/plugins/skills/MCP/references', 'all ancestor/global/system/managed sources', 'compaction/transport settings'],
            'limits': ['agent defaults are not final session request', 'instruction entries are API-managed only',
                       'stats are time-range aggregates, not complete request ledger']},
        'drift_gate': 'T1', 'drift_action': 'new configuration ID; requalify affected controls; do not pool',
        'transport': 'existing Copilot provider; no custom broker required for pilot',
        'subagents': 'deny in build agent permissions',
        'helper_models': 'pin default/build/title/summary/compaction/general/explore to C1; verify actual per-model usage, do not infer fallback from absent overrides',
        'noninteractive': 'no question/ask approvals; residual request => reject/interrupt and interaction_blocked, human response => assisted',
        'stats': 'default host capture omits values; dedicated fresh database and private service may use unfiltered stats only after isolation and helper coverage validation',
        'secrets': 'redact request headers/body/credentials before archive; read-only credential mount is not concealment'})
    surfaces = ['built-in-files', 'shell-and-children', 'MCP-browser-search', 'references-and-instructions',
                'Git-source-cache-archives', 'host-service-and-session-API', 'prior-database-state', 'provider-egress']
    write('data/boundary-contract.json', {'schema_version': 2, 'protocol_id': 'pilot-v1',
        'status': 'designed-unqualified', 'gate': 'F1b', 'outside_research_repository': True,
        'tool_network': 'mode chosen and verified in smoke; not assumed offline',
        'network_modes': {'detective-only': 'network-audited development evidence, never enforced-offline',
                          'shell-net-off': 'shell/child isolation only; verify other surfaces',
                          'egress-allowlist': 'verify actual provider routing and denied upstream retrieval'},
        'detective_only_claims_offline_enforcement': False,
        'temporary_filesystem': 'fresh tmpfs /tmp including /tmp/opencode; host /tmp/opencode canary must be unreadable by all tools',
        'default_progression': ['detective-only smoke', 'prefer shell-net-off or egress-allowlist for comparison if feasible; record accepted mode'],
        'surfaces': [{'id': s, 'owner': 'sandbox implementer', 'status': 'unexecuted',
                      'control': 'path canaries, permitted operations and explicit network evidence'} for s in surfaces],
        'private': ['research repository', 'answers', 'grader/reference code', 'final instances', 'prior sessions', 'Git objects'],
        'allowed_feedback': {'source': ['visible_checks', 'agent_tests', 'development_outcome_category'],
                             'probe': ['visible_checks', 'agent_tests'], 'final': ['visible_checks', 'agent_tests']},
        'grade_closure': ['candidate bytes', 'frozen evaluator/specs', 'actual compile/sourcepath/classpath inventory']})
    specs = [
        ('F1a', [], 'before smoke prompt', RUNTIME+'resolved-state.json', 'location-bound runtime receipt, declarations/unknowns and fresh session identity'),
        ('F1b', [], 'solver task execution', RUNTIME+'boundary-controls.json', 'path canaries fail, permitted source/build work, network mode/evidence recorded'),
        ('T1', ['F1a'], 'every episode', RUNTIME+'constellation.json', 'binary/server/settings/task/evaluator IDs and drift disposition'),
        ('PACKAGE', [], 'task execution', RUNTIME+'task-bundles.json', 'canonical task/visible-check/agent-test whitelists; no fillers'),
        ('EVALUATOR', ['PACKAGE'], 'grading claims', RUNTIME+'evaluator-controls.json', 'correct/preserving pass, intended fault fails by assertion, exact candidate closure'),
        ('BUDGET', [], 'paid workload', RUNTIME+'budget-attestation.json', 'daily provider allowance and separate AWS account'),
        ('SMOKE', ['F1a', 'F1b', 'T1', 'PACKAGE', 'EVALUATOR', 'BUDGET'], 'calibration start', RUNTIME+'smoke.json', 'three source/recovery smokes, permissions/questions/helper routing/private stats and provisional stratum; no comparative cap yet'),
        ('TRACE', ['SMOKE'], 'comparative measurement claims', RUNTIME+'trace-reconciliation.json', 'known tools/retries/compaction; exact requests or explicit wall/step-only limitation'),
        ('HOLDOUT', ['F1b'], 'future calibration/development reuse', STUDY+'holdout-confirmation.json', 'sealed sibling IDs/hashes and dated operator no-exposure confirmation'),
        ('DIFFICULTY', ['SMOKE', 'TRACE', 'HOLDOUT'], 'development treatment runs', STUDY+'calibration.json', 'three N runs per source/future task in one frozen stratum'),
        ('LIMITS', ['DIFFICULTY'], 'comparative execution', STUDY+'protocol-freeze.json', '27-run checkpoint projections, censoring and selected wall/primary-step limits; fresh comparative N retained'),
        ('BANK', ['LIMITS'], 'R/D reuse', STUDY+'bank-manifest.json', 'all predesignated long-envelope source calibration attempts; equal bounded inputs and construction receipts'),
        ('FINAL-EVALUATOR', ['HOLDOUT', 'EVALUATOR'], 'final confirmation batch', STUDY+'final-grader-controls.json', 'each private sibling grader: correct/preserving pass, intended fault semantic rejection; sealed hashes'),
        ('FINAL', ['BANK', 'HOLDOUT', 'FINAL-EVALUATOR'], 'held-out confirmation claim', STUDY+'final-confirmation.json', 'renewed operator confirmation binds private grader controls and retrieval mapping; fixed batch'),
        ('PROTOTYPE', ['SMOKE'], 'ecological memory integration', 'work/pilot-daily-prototype/data/acceptance.json', 'capture-normalize-distill-store-retrieve-prepare tool, reversal, installed-interface smoke and ecological logs'),
        ('VEK', ['F1b', 'PACKAGE', 'EVALUATOR'], 'VEK calibration', RUNTIME+'vek-controls.json', 'canonical frozen-contract T01/T02 starts, actual ESC/feasibility/behavior'),
        ('OPT', ['PACKAGE', 'EVALUATOR'], 'optimization gains', RUNTIME+'optimization-controls.json', 'oracle controls and JVM/JMH/profile calibration'),
        ('J03', [], 'J03 inclusion only', STUDY+'j03-curation.json', 'semantic/fault/fixed/preserving/difficulty checks'),
        ('PIT', [], 'task-supply expansion only', STUDY+'task-curation.json', 'nontrivial semantic task review and calibration'),
        ('F2', [], 'schema-conformance acceptance', PREFIX+'data/design-validation.json', 'v2 meta-schema, positive/negative instance and helper checks'),
        ('F1-later', [], 'later in-depth controlled isolation claims only', 'work/in-depth-study/data/isolation.json', 'protocol-only broker/full egress enforcement if selected; independent qualification')]
    write('data/readiness-gates.json', {'schema_version': 2, 'protocol_id': 'pilot-v1', 'gates': [
        {'id': id_, 'depends_on': deps, 'status': 'deferred' if id_ == 'F1-later' else 'open',
         'blocks': blocked, 'owner': 'operator' if id_ in ['HOLDOUT', 'FINAL', 'BUDGET'] else 'milestone implementer',
         'closure_artifact': path, 'closure_evidence': evidence}
        for id_, deps, blocked, path, evidence in specs]})
    reasons = {
        'H1': ('selected', 'Future-task N/R/D versus doubled task-local S; no equal-total-compute or durable online-learning claim.'),
        'H2': ('selected', 'Explicit episodic/procedural comparators and recipient-specific harm; adaptive-model memory deferred.'),
        'H3': ('enabling', 'Outcome provenance supports later recall/withhold policy comparisons; no RL update here.'),
        'H4': ('deferred', 'Requires transition targets and measured planning value against direct/reference execution.'),
        'H5': ('deferred', 'One recipient only; local serving and fixed/supervised/bandit routing baselines precede orchestration.'),
        'H6': ('enabling', 'OPT03/04 correctness/timing handoff enables later search; no background discovery tested.'),
        'H7': ('enabling', 'Frozen procedural artifacts are a precursor; no harness evolution or recursion comparison.'),
        'H8': ('deferred', 'Component-alone/both/neither and independently composed tasks required; J04 is not composition evidence.'),
        'H9': ('enabling', 'G08 smoke measures a recovery endpoint only, not learned autonomic control.'),
        'A1': ('selected', 'Compare inexpensive explicit episode versus procedural representation; hybrid/model capacity deferred.'),
        'A2': ('enabling', 'Mismatch/stale/absent diagnostics motivate future contextual utility decisions.'),
        'A3': ('deferred', 'Selective prediction/execution needs resettable transitions and calibrated decision costs.'),
        'A4': ('deferred', 'No background study; resource contention needs a separate arrival-stream comparison.'),
        'A5': ('enabling', 'Candidate-bound independent grading supplies future evaluator-grounded recursion inputs.'),
        'A6': ('enabling', 'Recovery/scoped VEK properties enable later learned-option controls, not efficacy here.'),
        'A7': ('deferred', 'Predictor composition follows useful single-predictor lookahead and interface calibration.'),
        'E1': ('deferred', 'Seed diversity/archive search requires an implemented optimization loop.'),
        'E2': ('deferred', 'Role/model allocation needs a measured pool and fixed-weight/bandit alternatives.'),
        'E3': ('deferred', 'Proxy rank fidelity needs candidate distributions and independent outcome calibration.'),
        'E4': ('enabling', 'Source-matched document generation tests representation, preceding lineage/reflection search.'),
        'E5': ('enabling', 'OPT03/04 profiling/whole-driver prerequisites; no target-selection effect measured.'),
        'E6': ('enabling', 'Versioned frozen documents precede structured versus executable self-modification.'),
        'E7': ('deferred', 'Always-on versus selective support needs a learned/heuristic decision comparison.'),
        'E8': ('enabling', 'Frozen grader/specification and preserving/negative controls precede persistent admission studies.')}
    destinations = ['inputs-and-decisions.md', 'opencode-baseline.md', 'comparisons.md', 'isolation-and-evaluation.md',
        'task-and-probe-protocol.md', 'analysis-and-gates.md', 'task-and-probe-protocol.md', 'task-and-probe-protocol.md',
        'analysis-and-gates.md', 'analysis-and-gates.md', 'notebook-and-costs.md', 'evidence-adapters.md',
        'comparisons.md', 'next-milestone.md', 'validate-artifacts.py']
    old_requirements = json.loads((HERE/'history/catalog.json').read_text())  # archive presence is intentional
    assert old_requirements['archives']
    sections = ['source-authority-S66', 'practical-controlled-baselines', 'fixed-bank-representation',
        'feedback-state-reset', 'diagnostics-order', 'recipient-difficulty-repetitions', 'J03-PIT-task-readiness',
        'VEK-proof-behavior-lane', 'optimization-correctness-timing', 'held-out-exposure-uncertainty',
        'notebook-observed-costs', 'evidence-migration', 'later-comparisons', 'acceptance-stop-handoff', 'validation-controls']
    write('data/requirements.json', {'schema_version': 2, 'protocol_id': 'pilot-v1',
        'coverage': {id_: {'role': role, 'reason': reason, 'deliverable': PREFIX+'comparisons.md'}
                     for id_, (role, reason) in reasons.items()},
        'requirements': [{'id': id_, 'deliverable': PREFIX+path} for id_, path in zip(sections, destinations)]})
    write('data/selector-cases.json', {'schema_version': 2, 'protocol_id': 'pilot-v1',
        'synthetic': True, 'scope': 'allowance-factor illustrations, not selected empirical caps',
        'rule': 'S sends exactly one fixed continuation when first submission leaves budget; choose final not best; no hidden grader feedback',
        'best_of_k': 'deferred diagnostic; cross-tests require separate development validation and cost budget',
        'cases': [
            {'id': 'S-is-longer-search', 'N_units': 20, 'S_units': 40, 'attempts': 1},
            {'id': 'S-wall-limited', 'N_units': 30, 'S_units': 60, 'attempts': 1}]})
    build_schemas(write)


if __name__ == '__main__':
    main()
