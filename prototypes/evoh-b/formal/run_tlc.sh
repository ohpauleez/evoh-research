#!/usr/bin/env bash
# Model-check StreamCommit.tla with TLC.
#
#   ./run_tlc.sh                    run every configuration (safety, liveness, negative
#                                   controls) and print a summary table
#   ./run_tlc.sh <file.cfg> [args]  run one configuration and show the full TLC output
#   ./run_tlc.sh vacuity            run the vacuity probes on the main model's constants
#                                   (every probe must be violated)
#
# Each .cfg states its expected outcome on its first line ("\* EXPECT: pass" or
# "\* EXPECT: violation <Property>"); the summary compares it with TLC's result.
#
# Env: TLA2TOOLS (path to tla2tools.jar), WORKERS (default 8),
#      TLC_TMP (scratch root, default /tmp/opencode). TLC metadata, traces and logs go to a
#      fresh scratch directory, never into this directory.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
jar="${TLA2TOOLS:-$here/../../../.opencode/opt/tla2tools_v1.8.0.jar}"
scratch_root="${TLC_TMP:-/tmp/opencode}"
workers="${WORKERS:-8}"

CONFIGS=(
  StreamCommit.cfg
  StreamCommit_Liveness.cfg
  F1_OneStepRecovery.cfg
  F1_OneStepRecovery_Safety.cfg
  F2_JournalNotDurable.cfg
  F3_TornJournalTail.cfg
  NC1a_RechunkResume.cfg
  NC1a_RechunkResume_Liveness.cfg
  NC1b_PositionResume.cfg
  NC2_InPlaceApply.cfg
  NC3_NoFsyncTree.cfg
  NC4_ReaderRecovers.cfg
  NC5_JournalInTmp.cfg
  NC5b_JournalInTmpRebuy.cfg
  NC7_NoDirFsyncAfterRename.cfg
)

INVARIANT_PROBES=(
  VacNoAllCommitted VacNoOpBeforeBlock VacNoOpBetweenSnapshotAndCommit VacNoClosePartial
  VacNoRollForward VacNoTwoPending VacNoCurrentRevertable VacNoPowerLoss VacNoRefusal
  VacNoResumeAfterShortAppend VacNoCappedRerun VacNoNoopCommit VacNoSnapshotReuse
  VacNoVolatileRenamedVersion VacNoOpRefusable VacNoReplay VacNoSecondAnswer VacNoTornTail
  VacNoUnrecoveredStart
)
PROPERTY_PROBES=(VacActNoInflightLoss)

[[ -f "$jar" ]] || { echo "tla2tools.jar not found at $jar (set TLA2TOOLS)" >&2; exit 2; }
mkdir -p "$scratch_root"
session="$(mktemp -d "$scratch_root/streamcommit.XXXXXX")"

# run_tlc <cfg-path> <log> [extra TLC args]: TLC in its own scratch dir; output to <log>.
run_tlc() {
  local cfg_path="$1" log="$2"
  shift 2
  local work
  work="$(mktemp -d "$session/run.XXXXXX")"
  cp "$here/StreamCommit.tla" "$work/"
  cp "$cfg_path" "$work/run.cfg"
  (cd "$work" && java -XX:+UseParallelGC -cp "$jar" tlc2.TLC -workers "$workers" \
      -metadir "$work/meta" -noGenerateSpecTE -config run.cfg "$@" StreamCommit.tla) \
    >"$log" 2>&1 || true
}

# result_of <log> <cfg-path>: "pass", "violation <Name>", or "error".
result_of() {
  local log="$1" cfg="$2" name
  if grep -q "Model checking completed. No error has been found." "$log"; then
    echo "pass"
  elif name="$(grep -oE '^Error: (Invariant|Action property|Temporal property) [A-Za-z0-9_]+ (is|was) violated' "$log" | head -1)" \
       && [[ -n "$name" ]]; then
    echo "violation $(awk '{print $(NF-2)}' <<<"$name")"
  elif grep -q "Temporal properties were violated" "$log"; then
    # Older TLC versions do not name the temporal property: list the cfg's PROPERTY names.
    echo "violation $(awk '/^PROPERTY/{f=1;next} /^[A-Z_]+( |$)/{f=0} f&&NF{print $1}' "$cfg" | paste -sd/ -)"
  elif grep -q "Deadlock reached" "$log"; then
    echo "violation Deadlock"
  else
    echo "error"
  fi
}

stats_of() {  # states distinct depth trace-length
  local log="$1" gen dist depth trace
  gen="$(grep -oE '^[0-9]+ states generated' "$log" | tail -1 | awk '{print $1}')"
  dist="$(grep -oE '[0-9]+ distinct states found' "$log" | tail -1 | awk '{print $1}')"
  depth="$(grep -oE 'depth of the complete state graph search is [0-9]+' "$log" | tail -1 | awk '{print $NF}')"
  trace="$(grep -cE '^State [0-9]+:' "$log" || true)"
  echo "${gen:--} ${dist:--} ${depth:--} ${trace:-0}"
}

run_all() {
  local failures=0
  printf '%-36s %-40s %-40s %12s %10s %6s %6s %s\n' \
    config expected result generated distinct depth trace verdict
  for cfg in "${CONFIGS[@]}"; do
    local log="$session/${cfg%.cfg}.log" expect result verdict
    run_tlc "$here/$cfg" "$log"
    expect="$(head -1 "$here/$cfg" | sed -n 's/^\\\* EXPECT: //p')"
    result="$(result_of "$log" "$here/$cfg")"
    if [[ "$result" == "$expect" ]]; then verdict=OK; else verdict=UNEXPECTED; failures=$((failures + 1)); fi
    # shellcheck disable=SC2046
    printf '%-36s %-40s %-40s %12s %10s %6s %6s %s\n' "$cfg" "$expect" "$result" $(stats_of "$log") "$verdict"
  done
  echo "logs: $session"
  return "$failures"
}

run_vacuity() {
  local failures=0 consts
  consts="$(awk '/^CONSTANTS/{f=1} /^(INVARIANT|PROPERTY)/{f=0} f' "$here/StreamCommit.cfg")"
  printf '%-36s %-28s %12s %10s %6s %s\n' probe result generated distinct trace verdict
  for probe in "${INVARIANT_PROBES[@]}" "${PROPERTY_PROBES[@]}"; do
    local cfg="$session/$probe.cfg" log="$session/$probe.log" kind=INVARIANT result verdict
    [[ " ${PROPERTY_PROBES[*]} " == *" $probe "* ]] && kind=PROPERTY
    printf 'SPECIFICATION Spec\n%s\n%s\n    %s\nCHECK_DEADLOCK FALSE\n' "$consts" "$kind" "$probe" >"$cfg"
    run_tlc "$cfg" "$log"
    result="$(result_of "$log" "$cfg")"
    if [[ "$result" == "violation $probe" ]]; then verdict=OK; else verdict=VACUOUS; failures=$((failures + 1)); fi
    read -r gen dist _depth trace <<<"$(stats_of "$log")"
    printf '%-36s %-28s %12s %10s %6s %s\n' "$probe" "$result" "$gen" "$dist" "$trace" "$verdict"
  done
  echo "logs: $session"
  return "$failures"
}

case "${1:-all}" in
  all) run_all ;;
  vacuity) run_vacuity ;;
  *.cfg)
    cfg="$1"
    shift
    log="$session/${cfg%.cfg}.log"
    run_tlc "$here/$cfg" "$log" "$@"
    cat "$log"
    echo "result: $(result_of "$log" "$here/$cfg") (states generated / distinct / depth / trace: $(stats_of "$log"))"
    ;;
  *) echo "usage: $0 [all | vacuity | <file.cfg> [TLC args]]" >&2; exit 2 ;;
esac
