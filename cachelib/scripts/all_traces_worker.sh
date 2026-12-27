#!/usr/bin/env bash
# all_traces_worker.sh LIST OUT.csv - the CacheLib all-traces sweep on one node
# (results: ../result/all_traces/: all_traces_t1.csv, and the 2026-11 rerun, all_traces_default.csv).
#
# LIST is a trace list ("<dataset>\t<url>" or bare URLs, as libcachesim/traces.tsv).
# orchestrate.py splits a list across the nodes and starts one worker per node
# in tmux:
#   python orchestrate.py --launch --run NAME --list T.tsv \
#       --worker cachelib/scripts/all_traces_worker.sh --env SIZES=10,1,0.1 ...
#
# Per trace: download, decompress (Wikimedia TSVs are converted with
# libcachesim/scripts/node_worker.sh --convert), footprint (traceAnalyzer), then
# every policy at 1 thread, REPS times, at each size in SIZES (percent of the
# footprint in bytes), then delete the trace. One trace on disk at a time.
# Restartable: a trace (dataset + name) already in OUT is skipped unless its
# only rows are download/convert failures.
#   - a size is NA_SMALL when the cache would hold fewer than MIN_CACHE_OBJS
#     objects (pct of the trace's unique objects), for every policy
#   - a cell whose cache exceeds 80% of RAM is recorded NA_TOOBIG
#   - a run killed by CELL_TIMEOUT is NA_TIMEOUT; any other crash is NA_CRASH
#   - hashpower = round(log2(MB)) + 16, between 16 and 27 (above 27 the table alone OOMs)
#
# Settings (environment; orchestrate.py --env NAME=VALUE):
#   SIZES           cache sizes, percent of the footprint in bytes (10,0.1)
#   POLICIES        mybench binaries to run (lru,lruforgive,s3fifo,s3fifoforgive)
#   REPS            runs per cell (3; runs are close to deterministic at 1 thread)
#   CELL_TIMEOUT    seconds per run (2400)
#   MIN_CACHE_OBJS  sizes below this many cached objects are skipped (1000)
#   EMB_MULT        forgive sketch table = EMB_MULT x objects the cache holds,
#                   estimated as pct x unique objects (empty = the binary's own
#                   34 KB-per-object estimate)
#   PARAMS_FILE     tuned parameters (JSON from libcachesim tune.py params); looked
#                   up per dataset, size and policy, passed as TARDIS_LR,
#                   TARDIS_CTX_SPEED, TARDIS_THRESHOLD (needs the fork patched by
#                   node_setup.sh). Unset = defaults.
#
# Output columns: node,dataset,trace,policy,cache_pct,size_mb,hp,threads,rep,
#   requests,miss,tp,footprint_mb,n_objects,params
# (libcachesim/scripts/analyze.py reads this file directly.)
set -uo pipefail
LIST="${1:?trace list}"
OUT="${2:?output csv}"
ROOT="${ROOT:-/mydata/tardis}"
BUILD="$ROOT/sosp23-s3fifo/cachelib-sosp23/mybench/_build"
ANALYZER="$ROOT/sosp23-s3fifo/libCacheSim/_build/bin/traceAnalyzer"
LCS="$ROOT/scripts-repo/libcachesim/scripts"
WORK="${WORK:-/mydata/trace_work}"
SIZES="${SIZES:-10,0.1}"
POLICIES="${POLICIES:-lru,lruforgive,s3fifo,s3fifoforgive}"
REPS="${REPS:-3}"
CELL_TIMEOUT="${CELL_TIMEOUT:-2400}"
MIN_CACHE_OBJS="${MIN_CACHE_OBJS:-1000}"
EMB_MULT="${EMB_MULT:-}"
PARAMS_FILE="${PARAMS_FILE:-}"
NODE=$(hostname)
mkdir -p "$WORK" "$(dirname "$OUT")"

for f in "$ANALYZER" "$LCS/common.py" "$LCS/node_worker.sh"; do
  [ -e "$f" ] || { echo "ERROR: missing $f (run cachelib/scripts/node_setup.sh)"; exit 1; }
done
for pol in ${POLICIES//,/ }; do
  [ -x "$BUILD/$pol" ] || { echo "ERROR: missing $BUILD/$pol"; exit 1; }
done
if [ -n "$PARAMS_FILE" ]; then
  [ -f "$PARAMS_FILE" ] || { echo "ERROR: PARAMS_FILE $PARAMS_FILE not found"; exit 1; }
  grep -q "TARDIS_LR" "$ROOT/sosp23-s3fifo/cachelib-sosp23/mybench/cache.cpp" \
    || { echo "ERROR: the fork is not patched for TARDIS_LR (rerun node_setup.sh)"; exit 1; }
fi

NUMA=""; command -v numactl >/dev/null && numactl --membind=0 true 2>/dev/null && NUMA="numactl --membind=0"
[ "$(cat /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null)" = "1" ] || echo "WARN: turbo on ($NODE)"
[ -f "$OUT" ] || echo "node,dataset,trace,policy,cache_pct,size_mb,hp,threads,rep,requests,miss,tp,footprint_mb,n_objects,params" > "$OUT"
RAM_CAP_MB=$(awk '/MemTotal/{print int($2 / 1024 * 0.8)}' /proc/meminfo)
echo "[$NODE] sizes=$SIZES% policies=$POLICIES reps=$REPS timeout=${CELL_TIMEOUT}s emb_mult=${EMB_MULT:-binary default} params=${PARAMS_FILE:-defaults}"

# libCacheSim policy names, for the PARAMS_FILE keys
lcs_policy() {
  case "$1" in
    lruforgive) echo lruforgiveembcache ;;
    s3fifoforgive) echo s3fifoforgive-embcache ;;
    *) echo "$1" ;;
  esac
}

na_row() {  # dataset name pol pct reason fp nobj
  echo "$NODE,$1,$2,$3,$4,NA,NA,1,1,NA,$5,NA,$6,$7,default" >> "$OUT"
}

run_cell() {  # dataset name path pol pct size_mb n_obj footprint_mb
  local ds=$1 name=$2 path=$3 pol=$4 pct=$5 nobj=$7 fp=$8 sz hp rep out rc line mr tp rq prm env_args
  sz=$(python3 -c "print(max(1, int(round($6))))")
  hp=$(python3 -c "import math; print(min(27, max(16, int(round(math.log2(max(1.0, $6)))) + 16)))")
  prm=""; env_args=()
  case "$pol" in
    *forgive)
      [ -n "$EMB_MULT" ] && env_args+=("TARDIS_EMB_ENTRIES=$(python3 -c "print(max(1, int($EMB_MULT * $nobj * $pct / 100)))")")
      if [ -n "$PARAMS_FILE" ]; then
        prm=$(python3 "$LCS/common.py" lookup "$PARAMS_FILE" "$ds" "$pct" "$(lcs_policy "$pol")")
        local kv
        for kv in ${prm//,/ }; do
          case "${kv%%=*}" in
            lr) env_args+=("TARDIS_LR=${kv#*=}") ;;
            ctx-speed) env_args+=("TARDIS_CTX_SPEED=${kv#*=}") ;;
            threshold) env_args+=("TARDIS_THRESHOLD=${kv#*=}") ;;
          esac
        done
      fi ;;
  esac
  for rep in $(seq 1 "$REPS"); do
    if [ "$sz" -gt "$RAM_CAP_MB" ]; then
      local p="${prm:-default}"
      echo "$NODE,$ds,$name,$pol,$pct,$sz,$hp,1,$rep,NA,NA_TOOBIG,NA,$fp,$nobj,${p//,/;}" >> "$OUT"; continue
    fi
    out=$(env "${env_args[@]}" timeout "$CELL_TIMEOUT" $NUMA "$BUILD/$pol" "$path" "$sz" "$hp" 1 0 2>/dev/null); rc=$?
    line=$(tail -1 <<< "$out")
    mr=$(grep -oE 'miss ratio [0-9.]+' <<< "$line" | awk '{print $3}')
    tp=$(grep -oE 'throughput [0-9.]+' <<< "$line" | awk '{print $2}')
    rq=$(grep -oE '[0-9]+ requests' <<< "$line" | awk '{print $1}')
    # a crashed or killed run ends on a checkpoint, not the result
    if [ "$rc" -eq 124 ]; then mr=NA_TIMEOUT; elif [ "$rc" -ne 0 ] || [ -z "$mr" ]; then mr=NA_CRASH; fi
    local p="${prm:-default}"
    echo "$NODE,$ds,$name,$pol,$pct,$sz,$hp,1,$rep,${rq:-NA},$mr,${tp:-NA},$fp,$nobj,${p//,/;}" >> "$OUT"
  done
}

while IFS= read -r line; do
  line="${line%$'\r'}"; [ -z "$line" ] && continue; case "$line" in \#*) continue ;; esac
  url="${line##*$'\t'}"
  read -r ds name <<< "$(python3 -c "import sys; sys.path.insert(0, '$LCS'); from common import dataset_of, trace_name; print(dataset_of('$url'), trace_name('$url'))")"
  if grep "^[^,]*,$ds,$name," "$OUT" 2>/dev/null | grep -qvE ',NA_(DLFAIL|UNZIP|CONVERT|FOOTPRINT),'; then
    echo "[$NODE] SKIP $ds/$name"; continue
  fi
  echo "[$NODE] === $ds/$name"
  remote=$(basename "$url"); dl="$WORK/$remote"; trace="$WORK/$name.oracleGeneral"
  if ! wget -q -O "$dl" "$url"; then
    echo "[$NODE] DL FAIL $name"; rm -f "$dl"; na_row "$ds" "$name" all all NA_DLFAIL NA NA; continue
  fi
  if [[ "$remote" == *.oracleGeneral* ]]; then
    zstd -d -q --rm "$dl" -o "$trace" || { echo "[$NODE] UNZIP FAIL $name"; rm -f "$dl" "$trace"; na_row "$ds" "$name" all all NA_UNZIP NA NA; continue; }
  else
    bash "$LCS/node_worker.sh" --convert "$dl" "$trace" || { echo "[$NODE] CONVERT FAIL $name"; rm -f "$dl" "$trace"; na_row "$ds" "$name" all all NA_CONVERT NA NA; continue; }
    rm -f "$dl"
  fi
  stats=$("$ANALYZER" "$trace" oracleGeneral 2>/dev/null | head -5)
  nobj=$(grep -oE 'number of objects: [0-9]+' <<< "$stats" | grep -oE '[0-9]+' | head -1)
  gib=$(grep -oE 'number of obj GiB: [0-9.]+' <<< "$stats" | grep -oE '[0-9.]+' | head -1)
  if [ -z "$nobj" ] || [ -z "$gib" ]; then
    echo "[$NODE] FOOTPRINT FAIL $name"; rm -f "$trace"; na_row "$ds" "$name" all all NA_FOOTPRINT NA NA; continue
  fi
  fp=$(python3 -c "print($gib * 1024)")
  for pct in ${SIZES//,/ }; do
    if ! python3 -c "import sys; sys.exit(0 if $nobj * $pct / 100 >= $MIN_CACHE_OBJS else 1)"; then
      for pol in ${POLICIES//,/ }; do na_row "$ds" "$name" "$pol" "$pct" NA_SMALL "$fp" "$nobj"; done
      continue
    fi
    for pol in ${POLICIES//,/ }; do
      run_cell "$ds" "$name" "$trace" "$pol" "$pct" "$(python3 -c "print($fp * $pct / 100)")" "$nobj" "$fp"
    done
  done
  rm -f "$trace"
  echo "[$NODE] DONE $ds/$name"
done < "$LIST"
echo "[$NODE] ALL DONE -> $OUT"
