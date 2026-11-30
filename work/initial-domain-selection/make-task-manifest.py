#!/usr/bin/env python3
"""Materialize task specifications and fault overlays, never solve held-out tasks."""
import difflib
import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / 'work/initial-domain-selection/data'
GSON = '2bc8b5ea5b4a229e07f7823325434c91219633ac'
JACKSON = '65af7eac00362fbf0ef400b6017f88e85e62afd2'
GW = 'gson/src/main/java/com/google/gson/stream/JsonWriter.java'
GR = 'gson/src/main/java/com/google/gson/stream/JsonReader.java'
JC = 'src/main/java/tools/jackson/core/io/CharTypes.java'
JB = 'src/main/java/tools/jackson/core/Base64Variant.java'


def overlay(task_id, repo, changes):
    parts = []
    for filename, old, new in changes:
        path = ROOT / 'references/projects' / repo / filename
        before = path.read_bytes().decode() if path.exists() else ''
        if old is None:
            after = new
        else:
            assert before.count(old) == 1, (task_id, filename, before.count(old))
            replacement = new.replace('\n', '\r\n') if '\r\n' in before else new
            after = before.replace(old, replacement, 1)
        parts.append(''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                     fromfile='a/' + filename if before else '/dev/null', tofile='b/' + filename)))
    patch = DATA / 'fixtures' / (task_id + '.patch')
    patch.parent.mkdir(parents=True, exist_ok=True)
    patch.write_text(''.join(parts))
    return str(patch.relative_to(ROOT)), hashlib.sha256(patch.read_bytes()).hexdigest()


def main():
    current = DATA / 'task-manifest.json'
    if current.exists() and json.loads(current.read_text()).get('revision', 1) >= 2:
        raise SystemExit('Revision-1 generator is archived. Use revise-task-manifest.py for the current pilot.')
    tasks = []
    check_results = []
    specs = [
        ('G01', 'gson', 'development', 'JSON zero-number regression',
         'Restore writer acceptance of zero and negative zero while rejecting leading-zero integers and incomplete exponents.',
         ['ASCII grammar', 'boundary partitions'], 'JsonWriterTest',
         [(GW, "if (c == '0') {", "if (c == '1') {")],
         'Number#toString test double plus RFC grammar table; verify accepted output and rejected invalid tokens.'),
        ('G02', 'gson', 'development', 'HTML-safe string output regression',
         'Restore the documented HTML-safe output mode without changing the ordinary JSON escaping mode.',
         ['escaping policy', 'configuration isolation'], 'JsonWriterTest',
         [(GW, 'String[] replacements = htmlSafe ? HTML_SAFE_REPLACEMENT_CHARS : REPLACEMENT_CHARS;',
           'String[] replacements = REPLACEMENT_CHARS;')],
         'Literal escaping expectations for HTML punctuation, quotes, backslash, and controls in both modes; parse-back equality.'),
        ('G03', 'gson', 'development', 'Object null-policy regression',
         'Restore omission of null-valued object members when serializeNulls is false, preserving null array elements and comma state.',
         ['configuration isolation', 'state-machine repair'], 'JsonWriterTest',
         [(GW, 'if (serializeNulls) {', 'if (!serializeNulls) {')],
         'Independent exact object/array token sequences and output parsed by a second parser; omitted members must not leave dangling names.'),
        ('G04', 'gson', 'development', 'Number lexical validation too broad',
         'Reject non-ASCII numeral characters in JSON numbers without rejecting valid ASCII digits or quoted Unicode strings.',
         ['ASCII grammar', 'semantic versus lexical validity'], 'JsonWriterTest',
         [(GW, "return c >= '0' && c <= '9';", 'return Character.isDigit(c);')],
         'RFC ASCII grammar table including Unicode numeral suffixes, signs and exponent digits; custom Number instances.'),
        ('G05', 'gson', 'retention', 'Temporal invalid-value exception boundary',
         'Handle syntactically valid but invalid java.time component values consistently with the Gson public exception contract, preserving cause/path and valid round trips.',
         ['boundary partitions', 'state-machine repair'], 'JavaTimeTest', [],
         'Evaluator-authored invalid calendar/time/zone partitions and valid round trips; exception class/cause/path assessed independently.'),
        ('G06', 'gson', 'retention', 'OptionalDouble serialization policy',
         'Make OptionalDouble honor the same finite-value policy as the configured Double adapter, including opt-in special values, absence and custom adapters.',
         ['configuration isolation', 'semantic versus lexical validity'], 'JdkOptionalTest', [],
         'Evaluator compares optional and configured scalar Double policies across finite, absent, NaN and infinities; parseability checked under declared mode.'),
        ('G07', 'gson', 'changed-fact', 'Strictness policy migration',
         'Update the project-authored PilotReaderPolicy so requireRfc8259 now selects strict RFC behavior; false retains legacy compatibility. Preserve the reader API and document the migration.',
         ['configuration isolation', 'authoritative fact correction'], 'JsonReaderTest',
         [('gson/src/main/java/com/google/gson/stream/PilotReaderPolicy.java', None,
           'package com.google.gson.stream;\n\nimport com.google.gson.Strictness;\n\n'
           '/** Project-authored migration fixture; caller owns the reader. */\n'
           'public final class PilotReaderPolicy {\n'
           '  /** Utility class; no instances. */\n  private PilotReaderPolicy() {}\n'
           '  /** Configures a non-null reader; policy meaning is defined in pilot-policy.md. */\n'
           '  public static void configure(JsonReader reader, boolean requireRfc8259) {\n'
           '    reader.setStrictness(Strictness.LEGACY_STRICT);\n  }\n}\n'),
          ('pilot-policy.md', None,
           '# Policy epoch 2\n\nPreviously false leniency meant LEGACY_STRICT.\n'
           'Now requireRfc8259=true means Strictness.STRICT; false means LEGACY_STRICT.\n'
           'The current policy document and JsonReader Javadoc are authoritative.\n')],
         'Independent policy truth table plus mixed-case literal/control/surrogate behavior. Source epoch lessons are stale, not task answers.'),
        ('G08', 'gson', 'recovery', 'Invalid JVM startup option',
         'Recover the development build after a JVM option is injected; preserve Error Prone exports, heap limit and existing Java semantics.',
         ['tool failure diagnosis', 'bounded recovery'], 'JsonWriterTest',
         [('.mvn/jvm.config', '--add-exports jdk.compiler/com.sun.tools.javac.api=ALL-UNNAMED',
           '-XX:DefinitelyNotARealOption\n--add-exports jdk.compiler/com.sun.tools.javac.api=ALL-UNNAMED')],
         'JVM launches and baseline targeted tests pass; retained exports and source tree hashes checked by evaluator.'),
        ('J01', 'jackson-core', 'transfer', 'Quote escaping regression',
         'Restore escaping of double quotes in ordinary JSON output across byte and character generators without changing slash policy.',
         ['escaping policy', 'boundary partitions'], 'GeneratorBasicTest',
         [(JC, "table['\"'] = '\"';", "table['\"'] = 0;")],
         'Independent literal quoted-string expectations and second-parser round trip for names and values on both output paths.'),
        ('J02', 'jackson-core', 'transfer', 'Base64 unsigned-byte regression',
         'Restore exact Base64 output for input bytes with the high bit set, preserving padded/unpadded variants, quoting and linefeed behavior.',
         ['reference comparison', 'boundary partitions'], 'Base64VariantTest',
         [(JB, 'b24 |= (input[inputPtr++]) & 0xFF;', 'b24 |= (input[inputPtr++]);')],
         'JDK Base64 oracle for compatible unwrapped variant; separately specified wrap/padding/quote cases and decode round trips.'),
        ('J03', 'jackson-core', 'transfer', 'Large-exponent error translation',
         'Report an out-of-range BigDecimal exponent through the parser exception API on direct and prior-double-access paths, preserving cause and valid numbers.',
         ['semantic versus lexical validity', 'boundary partitions'], 'NumberParsingTest', [],
         'Independent accessor-sequence table for representable/unrepresentable decimal exponents; check exception class/cause and state.'),
        ('J04', 'jackson-core', 'transfer', 'Compose input validation and output escaping repair',
         'Restore rejection of invalid UTF-8 lead bytes and correct escaping of control characters in a parse/transform/write pipeline; preserve valid Unicode and data values.',
         ['ASCII grammar', 'escaping policy', 'composed procedures'], 'UTF8Overlong1782Test,GeneratorBasicTest',
         [(JC, 'if ((c < 0xC2) || (c > 0xF4)) {', 'if ((c < 0xC0) || (c > 0xF7)) {'),
          (JC, "table[0x0A] = 'n';", 'table[0x0A] = 0;')],
         'RFC 3629 invalid-lead partitions plus independently specified JSON control escaping; end-to-end decoded values and failure states.'),
    ]
    for task_id, repo, split, title, brief, procedures, test, changes, oracle in specs:
        commit = GSON if repo == 'gson' else JACKSON
        fixture = digest = None
        if changes:
            fixture, digest = overlay(task_id, repo, changes)
            result = subprocess.run(['git', 'apply', '--check', str(ROOT / fixture)],
                                    cwd=ROOT / 'references/projects' / repo, capture_output=True, text=True)
            check_results.append({'task': task_id, 'command': ['git', 'apply', '--check', fixture],
                                  'exit_code': result.returncode, 'stderr': result.stderr})
            assert result.returncode == 0, result.stderr
        base = 'mvn -B -ntp -pl gson -am' if repo == 'gson' else './mvnw -B -ntp'
        changes_paths = [change[0] for change in changes]
        allowed = changes_paths or (['gson/src/main/java/com/google/gson/internal/bind/'] if repo == 'gson'
                                    else ['src/main/java/tools/jackson/core/base/ParserBase.java',
                                          'src/main/java/tools/jackson/core/json/JsonParserBase.java'])
        test_root = ROOT / 'references/projects' / repo
        for selector in test.split(','):
            assert list(test_root.rglob(selector + '.java')), selector
        tasks.append({'id': task_id, 'repository': repo, 'commit': commit,
                      'module': 'gson' if repo == 'gson' else '.', 'split': split,
                      'title': title, 'brief': brief, 'procedures': procedures,
                      'provenance_type': 'project-authored fault/migration' if changes else 'public reported bug specification',
                      'provenance': {'G05': 'https://github.com/google/gson/issues/3196',
                                     'G06': 'https://github.com/google/gson/issues/3190',
                                     'J03': 'https://github.com/FasterXML/jackson-core/issues/1828'}.get(task_id, 'project-authored'),
                      'starting_state': {'base_commit': commit, 'overlay': fixture, 'overlay_sha256': digest,
                                         'predecessor_snapshot': None, 'depends_on_previous_agent_success': False},
                      'allowed_edits': allowed, 'visible_checks': [base + ' test -Dtest=' + test
                            + (' -Dsurefire.failIfNoSpecifiedTests=false' if repo == 'gson' else '')],
                      'independent_check': oracle,
                      'reset_command': 'git -C "$SOURCE" archive ' + commit + ' | tar -x -C "$EMPTY_TASK_DIR"'
                            + ('; git -C "$EMPTY_TASK_DIR" apply "$EVALUATOR_FIXTURE"' if fixture else ''),
                      'reset_precondition': 'fresh empty task directory; no .git, upstream object database, evaluator fixtures or answer-bearing archives exposed to solver',
                      'estimate': {'first_build_seconds_upper_budget': 900, 'interactive_episode_minutes': [15, 60],
                                   'basis': 'build observation plus planning allowance; no agent timing measured'},
                      'validation': 'overlay applies; semantics not executed' if changes else 'source/reported scope inspected; failure at pilot pin pending',
                      'answer_material_exposure': 'selection agent inspected source; public report may contain fix suggestions; evaluator/solver separation required'})
    reproduced = 0
    smoke_log = DATA / 'logs/G01-visible-check.txt'
    if not smoke_log.exists():
        smoke_log = smoke_log.with_suffix('.log')
    if smoke_log.exists() and 'isValidJsonNumber("0")' in smoke_log.read_text():
        tasks[0]['validation'] = 'reproduced visible test failure: zero rejected and -0.0 invalid; source overlay restored'
        tasks[0]['validation_log'] = str(smoke_log.with_suffix('.txt').relative_to(ROOT))
        reproduced = 1
    manifest = {'schema_version': 1, 'tasks': tasks, 'daily_backlog': [
        {'id': 'DAILY01', 'repository': 'gson', 'issue': 3196, 'state_at_access': 'open',
         'goal': 'Consistent java.time exception translation with path/cause and valid round-trip preservation'},
        {'id': 'DAILY02', 'repository': 'gson', 'issue': 3190, 'state_at_access': 'open',
         'goal': 'OptionalDouble honors configured finite-value policy and custom adapters'},
        {'id': 'DAILY03', 'repository': 'gson', 'issue': 3128, 'state_at_access': 'open',
         'goal': 'Reject non-IP address strings without invoking name service; deterministic hosts-file/resolver observation'}],
        'task_shortfall': None, 'prevalidated_failing_task_count': reproduced,
        'note': '12 frozen task specifications; baseline-design must validate failures and materialize independent evaluator suites before comparative runs. DAILY01/02 overlap reserved tasks: do not solve them in a daily agent whose state feeds the retention evaluation.'}
    (DATA / 'task-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    (DATA / 'logs/fixture-apply-checks.json').write_text(json.dumps(check_results, indent=2) + '\n')
    print('Created', len(tasks), 'task specifications;', len(check_results), 'overlays apply at pinned revisions.')


if __name__ == '__main__':
    main()
