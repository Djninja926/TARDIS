# Negative traces: state as of Dec 19, 2026

Last work: Dec 8 to 9 (diagnostics, four-trace study, 184-cell sampled run). This file is the handoff from
the claude.ai chat to Claude Code. The same findings, with fuller tables, are in the "Top priority: negative
traces" section of `doc/TARDIS_for_Prefetching.md`.

## Summary

- Every loss comes from forgiveness decisions. With forgiveness off, both wrappers reproduce LRU and S3-FIFO
  exactly.
- Held-out run (tuned params): 6,964 of 21,940 results negative (31.7%); 3,086 (14.1%) lose 1% or more.
- Main cause: tuning picked a very slow context (61 of 76 studies below 1e-4), so similarity stops filtering
  and forgiveness becomes "keep anything reused". The sign then depends on whether the trace favors recency
  (LRU) or frequency (S3-FIFO).
- A faster fixed context removes nearly all LRUForgive negatives but also its gains. No fixed context speed
  makes S3FIFOForgive safe; it needs the Design 1 redesign.

## Mechanics refresher

- Sketch: K=8 subvectors x D=8 = 64 doubles (512 B) per object, created as random noise at the 2nd access.
- Context: every 10 requests `C = sqrt(1 - 10*ctx)*C + sqrt(10*ctx)*noise`, so correlation after n requests is
  about e^(-ctx*n/2). Half-change after about 1.4/ctx requests: 1e-4 -> 14K, 1e-3 -> 1.4K, 1e-2 -> 140.
  Hard maximum ctx = 0.1.
- Sketch update on access: `E = sqrt(1 - lr)*E + sqrt(lr)*C`.
- Forgiveness: candidate's average top-3 cosine similarity to a 16-entry recent buffer >= threshold;
  at most 5 forgives per eviction. Sketches persist after eviction.
- LRUForgive: forgiven object moves to the head; can be forgiven repeatedly; needs access_count >= 2.
- S3FIFOForgive: small queue, freq 0 and forgiven -> promoted to main. Main queue, freq 0 and forgiven ->
  reinserted with freq 0. Ghost = 0.9 of cache, only small evictions enter it.
- Defaults: lr 0.2, ctx-speed 1e-3, threshold 0.4. Tuning range (tune.py): lr 0.01 to 0.5, ctx-speed 1e-7 to
  1e-3 (log), threshold 0.3 to 0.95. Objective: mean relative gain over the study's training traces (1 to 16 in the run behind the held-out params).

Sweep setup: `--ignore-obj-size 1`, cache = f x working-set objects (f = 0.1, 0.01, 0.001), sketch cap
`max-emb-entries` = 5 x cache objects, forgive cells skipped below 1,000 cache objects.

## ForgiveDiag (diagnostic code)

In the fork since 3b03032, off unless `diag=1` (the Dec 9 version in `libcachesim/diag/` was always on). They only observe; miss ratios are unchanged (checked on the sample trace:
LRUF tuned 0.7775, S3FF default 0.7561, S3FF main-only 0.7542; forgiveness off gives LRU 0.8049 and
S3-FIFO 0.7553 exactly).

New `--eviction-params` keys:

- `diag=1`: print the summary lines. Needs memory per unique object, so leave it off for sweeps and tuning.
- `diag-log=PATH`: also write a per-object CSV at `PATH.<cache size>`, columns
  `type,vtime,obj_id,access_count,age,similarity,forgiven,streak,wait`. C = sampled check, U = forgiven object
  hit while cached, W = forgiven object evicted anyway, R = W object came back.
- `diag-every=N`: sample every Nth check into C rows (default 100).
- `no-forgive-small=1`, `no-forgive-main=1` (S3FIFOForgive only).

Each run prints four `[ForgiveDiag <name>]` lines on stderr. Metrics and how to read them:

| Metric | Better is |
| --- | --- |
| Change vs base | Higher; must be >= 0 |
| Forgive rate (forgiven / checked) | Lower is safer. Near 100% = similarity not filtering. Near 0% = about the base policy |
| Hit before eviction (useful %) | Higher, but not sufficient |
| Came back later (returned % of wasted) | Diagnostic only |
| net (useful - displaced) | Do not use; off by ~480K misses on tencentBlock_10011 |

## Four-trace study (Dec 8)

| Trace (cache) | LRU | S3-FIFO | LRUF tuned | LRUF forgive all | S3FF tuned | S3FF small only | S3FF main only |
| --- | --- | --- | --- | --- | --- | --- | --- |
| tencentBlock_10011 (10%) | 0.4929 | 0.7297 | -22.6% (99.3% forgiven) | -23.8% | +15.7% | +22.3% | +11.5% |
| tencentBlock_7262 (10%) | 0.5986 | 0.4367 | -11.4% (99.8%) | -11.5% | -51.7% | -40.5% | -6.9% |
| tencentBlock_3521 (10%) | 0.6350 | 0.2843 | +47.4% (98.2%) | +42.0% | -2.0% | -29.8% | -1.3% |
| cluster26 sample10 (0.1%) | 0.0959 | 0.1497 | see note | -75.5% | 0.0% | 0.0% | 0.0% |

Note: these runs used `libcachesim/result/tuning/tuned_params.json`. For cluster26 that file does not match the
held-out run's params (it gave -0.1%); with the held-out params the sampled run reproduces -226.6%.
Wasted forgives return 96 to 99.8% of the time on the tencent traces, but usually 16K to 33K requests later,
past the 11K to 19K request residence time.

## Sampled run (Dec 9, 184 cells)

Per (dataset, cache size): 4 worst negatives, 2 random negatives, 2 random positives (seed 0), so counts lean
toward the worst cells. Results: `libcachesim/result/negative_study/results_dec9_sample.csv`.
Tuned cells reproduce the sweep (176/180 LRUF, 180/182 S3FF within 0.5 points). 8 runs empty (5 tuned runs
likely hit the 1-hour timeout; 3 LRUF runs on cluster6 at 0.1%).

"Gains kept" = config's summed change / tuned's, over cells where tuned gained (94 LRUF, 54 S3FF).

| LRUForgive config | Negative | Worse than -1% | Worst | Gains kept | Median forgive rate |
| --- | --- | --- | --- | --- | --- |
| tuned | 74 | 52 | -226.6% | 100% | 85% |
| default | 13 | 6 | -33.1% | 29% | 0.6% |
| tuned lr/threshold, ctx 1e-4 | 27 | 13 | -41.3% | 41% | 4.7% |
| tuned lr/threshold, ctx 1e-3 | 9 | 1 | -2.3% | 9% | 0.1% |
| tuned lr/threshold, ctx 1e-2 | 11 | 0 | -0.4% | 1% | 0.0% |

| S3FIFOForgive config | Negative | Worse than -1% | Worst | Gains kept |
| --- | --- | --- | --- | --- |
| tuned | 93 | 59 | -58.7% | 100% |
| default | 72 | 43 | -50.7% | 1% |
| main only | 85 | 34 | -51.2% | 45% |
| ctx 1e-4 | 62 | 37 | -54.2% | 50% |
| ctx 1e-3 | 38 | 17 | -38.9% | 19% |
| ctx 1e-2 | 16 | 3 | -8.2% | 7% |

At a fixed speed, small caches forgive far more (LRUF at 1e-4: median 52.8% under 2K objects, 0% over 100K).

## Tuning or design problem? (Dec 19, offline analysis)

**Decision (Apia):** a context speed derived from cache capacity breaks the trace-independent rule. The k sweep is cancelled.

**Correction: which tuning run produced the held-out results.** 21,927 of 21,940 held-out results use params from `libcachesim/scripts/results_objtune` and `results_objtune2` (71 studies, 1 to 16 training traces), not from the 76 studies in `result/tuning/` (2 to 8 training traces). Earlier text saying "3 training traces" is wrong. The slow-context finding holds in both: 60 of the 71 studies picked a speed below 1e-4.

**1. The training traces do not look like the held-out ones.** `tune.py plan` prefers traces with results at every cache size, including 0.1%, which needs at least 1,000 cache objects. So every training trace has at least 1M objects. For Tencent Block 92% of held-out traces are smaller than the smallest training trace (median 200K objects); for Alibaba Block, 77%. These two workloads are 5,719 of the 5,875 held-out traces.

Example: the Tencent LRUForgive params at 10% are negative on 0 of 16 training traces, and on 13% of held-out traces with 1M+ objects and 32% of smaller ones. A worst-training-trace objective would not have rejected them. Size is not the whole story: Alibaba LRUForgive is as bad on large held-out traces (30%) as on small ones (23%).

**2. Defaults are much safer than tuned** (same held-out results, all sizes; changes are limited by 4-digit miss ratios):

| Policy | Params | Negative | Worse than -1% | Worst | Mean change |
| --- | --- | --- | --- | --- | --- |
| LRUForgive | tuned | 21.4% | 1,629 | -226.6% | +2.26% |
| LRUForgive | default | 5.8% | 92 | -38.6% | +0.42% |
| S3FIFOForgive | tuned | 42.1% | 1,457 | -58.6% | -0.34% |
| S3FIFOForgive | default | 21.4% | 596 | -50.7% | +0.04% |

230 of the 631 LRUForgive default negatives, and 600 of the 2,343 for S3FIFOForgive, are one unit in the last printed digit.

**3. Replayed objectives on the logged trials** (choose params without one training trace, score on it; 258 left-out results per policy; training traces only, so optimistic for small traces):

| Policy | Rule | Mean change | Negative | Worse than -1% | Worst |
| --- | --- | --- | --- | --- | --- |
| LRUForgive | mean (current) | +3.28% | 21 | 8 | -15.9% |
| LRUForgive | mean, speed at least 1e-4 | +0.53% | 4 | 1 | -1.4% |
| LRUForgive | no training trace negative | +2.94% | 12 | 3 | -15.9% |
| LRUForgive | both | +0.44% | 3 | 0 | -0.1% |
| S3FIFOForgive | mean (current) | +0.11% | 35 | 4 | -12.6% |
| S3FIFOForgive | no training trace negative | +0.07% | 19 | 4 | -12.6% |

The old search stopped at 1e-3, so 1e-3 to 1e-2 is not covered here.

**4. Forgive rate explains most of the result.** Across the 29 LRUForgive studies where settings mattered (over 1 point of spread), forgive rate alone explains a median 95% of the variation in mean gain (S3FIFOForgive: 76%). At a matched 10 to 30% forgive rate, speeds of 1e-4 and up were negative as often as speeds below 1e-5 (5% each). So speed, threshold and lr mostly act as one volume knob. This is a warning sign that similarity may not be choosing well, not proof: it needs a random-forgive control at the same forgive rate.

**5. LRUForgive loses mostly where LRU already beats S3-FIFO.** At 10%: 75% of those 1,112 cells are negative (mean -3.4%), against 19% of the 4,793 cells where S3-FIFO wins (mean +3.3%).

**Working position:** treat LRUForgive as a tuning problem until the two tests below say otherwise. S3FIFOForgive already leans toward a design problem: its defaults are negative on 21% of results and safer objectives leave almost no gain.

## `tune.py` rewritten for the retune (Dec 19)

**Decisions (Apia):** tune each workload at one cache size only (10% for Tencent Block and Alibaba Block, 1% for the rest); no separate params per cache percentage; fork changes approved and pushed (below). The fork is cloned at `LDOS\libCacheSim`. This repo's changes are not committed yet.

| | Before | Now |
| --- | --- | --- |
| Studies | one per workload, size, policy (71 in the last runs) | one per workload, at 10% (Tencent, Alibaba) or 1%; LRUForgive only (13) |
| Params used at | the size they were tuned at | every size (`dataset\|*\|policy` keys) |
| Training traces | a third, at most 16, all with 1M+ objects | a third, at most 64, one drawn from each footprint slice |
| Objective | best mean | best mean among settings where no training trace loses; otherwise forgiveness off (`threshold=2`) |
| Context speed | 1e-7 to 1e-3 | 1e-7 to 1e-2 |
| max-forgives, min-access | fixed at 5 and 2 | searched, 1 to 10 and 2 to 8 |

`tune.py params` now reads the trial logs (`trials_*.jsonl`) instead of the CSV. `--ctx-min`, `--ctx-max` and `--max-loss` pick again without new simulations, and its "left out" columns score each training trace with params chosen without it.

Dry run: `plan` on the default results gives 13 studies, 209 training and 6,035 held-out traces, about 1,890G simulated requests (the old full plan was 12,777G). Twitter is 751G of that and one study cannot be split, so more than 3 nodes do not help. Tencent and Alibaba together are 137G and hold 5,867 of the 6,035 held-out traces. `run` and `params` were tested against a fake simulator only, not a real cachesim.

**Why 10% for Tencent and Alibaba.** At 1% a trace needs 100K objects to be simulated at all, so 1,392 of 4,931 Tencent and 399 of 936 Alibaba held-out traces are smaller than every training trace. At 10% that falls to 209 and 60. 10% also holds 1,721 of the 2,348 tuned LRUForgive negatives; 1% holds 590. Risk: smaller caches forgive more at the same speed, so a setting tuned at 10% may be too aggressive at 1%; check held-out results at all three sizes. `--pct` changes the sizes.

**Weak spot:** Meta KV, Meta CDN and Tencent Photo have one training trace each, and FIU, SYSTOR and Meta Storage have two, so "no training trace loses" says little there.

**Fork commit 3b03032** (Djninja926/libCacheSim, `embeddings`):

- ForgiveDiag in both policies, now off unless `diag=1` or `diag-log` is set. The Dec 9 version was always on and kept an entry per unique object, very roughly 15 to 20 GB for the largest Twitter trace. `libcachesim/diag/` still holds the Dec 9 version; the fork replaces it.
- `random-forgive=P` (LRUForgive): forgive eligible objects with probability P instead of checking similarity. Use the "% of checks" rate that ForgiveDiag prints for the tuned run as P.
- `no-forgive-small=1`, `no-forgive-main=1` (S3FIFOForgive), as before.

Tested on the laptop with the real policy, cache and hash table code in a small test driver (114K-request sample trace): old and new match on every hit and miss for 16 policy, size and parameter combinations, with and without `diag=1`; P=0 equals LRU; P=1 equals always forgiving. Not yet built on Linux, and GitHub Actions do not run on the fork.

First look at the control, on that one sample trace only, speed 1e-5 (miss ratio):

| Cache (objects) | LRU | Similarity | Random, same forgive rate | Forgive rate |
| --- | --- | --- | --- | --- |
| 500 | 0.8378 | 0.8338 | 0.8369 | 78.8% |
| 5,000 | 0.8038 | 0.7853 | 0.7975 | 59.1% |

Similarity beats chance here. The 184 cells decide whether that holds in general.

`node_setup.sh` cloned Aryan470/libCacheSim; it now uses Djninja926/libCacheSim. Known leftover: the `wiki` dataset is in both Wiki Upload and Wiki Text, so `wiki_2019t` (one held-out trace) gets Wiki Upload's setting, as in the old run.

## Capacity-scaled context speed (CANCELLED Dec 19, never run)

Apia ruled that a capacity-derived speed is trace-dependent. The "Fresh node" steps below are still valid; skip the
run and analysis blocks.

Question: does `ctx-speed = k / cache objects` remove LRUForgive's negatives and keep more of the gains than a
fixed speed? Example: at k=1 a 1,019-object cache gets ctx 9.8e-4 and a 2.9M-object cache gets 3.4e-7. The
context half-changes after about 1.4 x cache objects / k requests, so k=1 is roughly one cache turnover.

Configs, on the same 184 cells: `lruf_tuned`, `lruf_default`, `lruf_k0.3`, `lruf_k1`, `lruf_k3`, `lruf_k10`.
The k runs keep the tuned lr and threshold.

Why these k: Dec 9's fixed-speed LRUF runs, regrouped by effective k = ctx x cache objects. The groups mix
different caches and traces, so this only picks the range; it is not a result.

| Effective k | Runs | Negative | Worse than -1% | Worst | Gains kept | Median forgive rate |
| --- | --- | --- | --- | --- | --- | --- |
| up to 0.3 | 41 | 7 | 5 | -41.3% | 82.5% | 31.8% |
| 0.3 to 1 | 48 | 11 | 3 | -11.5% | 90.4% | 25.6% |
| 1 to 3 | 82 | 8 | 6 | -2.9% | 18.9% | 3.1% |
| 3 to 10 | 71 | 3 | 0 | -0.1% | 25.8% | 0.3% |
| 10 to 30 | 100 | 5 | 0 | -0.4% | 0.4% | 0.0% |

### Fresh node

Order: node step 1, laptop copy, node step 2. Needs a writable `/mydata`.

Node step 1 (Linux bash):

```bash
sudo chown -R $USER:$(id -gn) /mydata
sudo apt-get update && sudo apt-get install -y build-essential cmake ninja-build libglib2.0-dev libzstd-dev zstd wget python3 tmux git
git clone -b embeddings https://github.com/Djninja926/libCacheSim.git /mydata/libCacheSim
git -C /mydata/libCacheSim log -1 --oneline   # expect 3b03032 or later
mkdir -p /mydata/study
```

Laptop (Windows cmd; put the new hostname in the first line):

```bat
set NODE=ApiaO@NEW_HOST
cd /d "C:\Users\djnin\Coding Projects\LDOS\tardis\libcachesim"
scp scripts\heldout_gaps.csv result\tuning\test_traces.tsv result\tuning\train_traces.tsv result\negative_study\results_dec9_sample.csv %NODE%:/mydata/study/
```

Node step 2, build and smoke test:

```bash
cd /mydata/libCacheSim
bash scripts/install_libcachesim.sh 2>&1 | tail -3
CS=/mydata/libCacheSim/_build/bin/cachesim; T=/mydata/libCacheSim/data/cloudPhysicsIO.oracleGeneral.bin; cd /tmp
$CS $T oracleGeneral lru,s3fifo 0.1 --ignore-obj-size 1 2>/dev/null | grep -o 'miss ratio.*'                        # 0.8049, 0.7553
$CS $T oracleGeneral lruforgiveembcache 0.1 --ignore-obj-size 1 -e "threshold=2,diag=1" 2>&1 | grep -aE 'miss ratio|ForgiveDiag'   # 0.8049
$CS $T oracleGeneral lruforgiveembcache 0.1 --ignore-obj-size 1 -e "random-forgive=0" 2>/dev/null | grep -o 'miss ratio.*'   # 0.8049
$CS $T oracleGeneral s3fifoforgive-embcache 0.1 --ignore-obj-size 1 -e "no-forgive-small=1,no-forgive-main=1,diag=1" 2>&1 | grep -aE 'miss ratio|ForgiveDiag'   # 0.7553
```

Then paste the `jobs.txt` block from the runbook below (expect "184 cells picked (129 negative, 55 positive
controls)") and check the cells against Dec 9:

```bash
cd /mydata/study && diff <(awk '{print $1","$2","$4}' jobs.txt | sort) <(tail -n +2 results_dec9_sample.csv | cut -d, -f1-3 | sort -u) && echo same 184 cells
```

### Run block

Paste inside tmux. Writes `results_ksweep.csv`. To resume, stop it and paste it again; finished cells are skipped.
Differences from the Dec 9 block: LRUForgive configs only, 2-hour timeout instead of 1 (two tencent tuned runs
likely timed out), and downloads go to a `.part` file first so an interrupted download is never used.

```bash
cd /mydata/study && mkdir -p out traces
export TMO=7200 CS=/mydata/libCacheSim/_build/bin/cachesim RES=results_ksweep.csv KS="0.3 1 3 10"
one() {  # tag policy params
  local p="$3${3:+,}max-emb-entries=$CAP,diag=1" o=out/$N.$F.$1 m d
  timeout $TMO $CS $T oracleGeneral $2 $C --ignore-obj-size 1 -e "$p" > $o.txt 2> $o.err
  m=$(grep -o 'miss ratio [0-9.]*' $o.txt | head -1 | cut -d' ' -f3)
  d=$(grep -m1 '^\[ForgiveDiag' $o.err | grep -o 'forgives=.*' | sed -E 's/forgives=([0-9]+)\(([0-9.]+)% of checks\) episodes=[0-9]+ useful=[0-9]+\(([0-9.]+)%\) wasted=([0-9]+) open_at_end=[0-9]+ returned=[0-9]+\(([0-9.]+)%.*/\1,\2,\3,\4,\5/')
  echo "$DS,$TR,$F,$C,$BL,$BS,$1,$m,${d:-,,,,},$RL,$RS" >> $RES
}
job() {  # dataset trace url frac lruf_params s3ff_params sweep_rel_lruf sweep_rel_s3ff
  DS=$1 TR=$2 U=$3 F=$4 LT=$5 RL=$7 RS=$8; [ "$LT" = - ] && LT=
  mkdir -p traces/$DS; T=traces/$DS/${U##*/}; N=$DS.$TR
  [ -f out/$N.$F.done ] && return
  exec {lk}>$T.lk; flock -s $lk   # shared while this cell uses the trace
  flock traces/$DS/.lock bash -c '[ -s "$1" ] || { wget -q -O "$1.part" "$2" && mv "$1.part" "$1"; }' _ "$T" "$U" || { echo "DLFAIL $N f=$F"; return; }
  timeout $TMO $CS $T oracleGeneral lru,s3fifo $F --ignore-obj-size 1 > out/$N.$F.base.txt 2> out/$N.$F.base.err
  W=$(grep -aoP 'working set size[^:]*:\s*\K\d+' out/$N.$F.base.err | head -1)
  C=$(python3 -c "print(int($F*$W))"); CAP=$(python3 -c "print(int(5*$F*$W))")
  BL=$(sed -nE 's/.* LRU .*miss ratio ([0-9.]+),.*/\1/p' out/$N.$F.base.txt)
  BS=$(sed -nE 's/.* S3FIFO[^ ]* .*miss ratio ([0-9.]+),.*/\1/p' out/$N.$F.base.txt)
  one lruf_tuned   lruforgiveembcache "$LT"
  one lruf_default lruforgiveembcache ""
  for k in $KS; do
    one lruf_k$k   lruforgiveembcache "$LT${LT:+,}ctx-speed=$(python3 -c "print(min(0.1, $k/$C))")"
  done
  touch out/$N.$F.done; echo "done $N f=$F"
  flock -xn $lk && rm -f $T   # delete the trace unless another cell is using it
}
export -f one job
[ -f $RES ] || echo "dataset,trace,frac,cache_objs,lru,s3fifo,config,miss,forgives,forgive_pct,useful_pct,wasted,returned_pct,sweep_rel_lruf,sweep_rel_s3ff" > $RES
xargs -P 18 -L 1 bash -c 'job "$@"' _ < jobs.txt; echo ALL DONE
```

### Analysis block

Run on the Dec 9 file it reproduces the Dec 9 LRUForgive table above. Works on partial results.

```bash
cd /mydata/study && python3 - results_ksweep.csv results_dec9_sample.csv <<'EOF'
import csv, sys, statistics as st
def load(path):                       # a resumed cell can repeat a row: keep the last
    out = {}
    for r in csv.DictReader(open(path)):
        if r["config"] and r["config"].startswith("lruf") and r["miss"] and r["lru"]:
            out.setdefault(r["config"], {})[(r["dataset"], r["trace"], float(r["frac"]))] = r
    return out
def chg(r): return (float(r["lru"]) - float(r["miss"])) / float(r["lru"]) * 100
new, old = load(sys.argv[1]), load(sys.argv[2])
print("Reproduction vs Dec 9 (miss ratio within 0.0001)")
for c in ("lruf_tuned", "lruf_default"):
    both = new.get(c, {}).keys() & old.get(c, {}).keys()
    bad = [k for k in both if abs(float(new[c][k]["miss"]) - float(old[c][k]["miss"])) > 1.5e-4]
    print(f"  {c}: {len(both) - len(bad)}/{len(both)} match", *bad[:5])
tuned = {k: chg(r) for k, r in new["lruf_tuned"].items()}
gain = {k for k, v in tuned.items() if v > 0}
def table(title, keep):
    print(f"\n{title}\n{'config':13}{'cells':>6}{'neg':>5}{'<-1%':>6}{'worst':>9}{'kept%':>7}{'forgive%':>10}")
    for c, rows in new.items():
        v = {k: chg(r) for k, r in rows.items() if keep(int(r["cache_objs"]))}
        if not v: continue
        g = gain & v.keys(); t = sum(tuned[k] for k in g)
        f = st.median(float(rows[k]["forgive_pct"] or 0) for k in v)
        print(f"{c:13}{len(v):6}{sum(x < 0 for x in v.values()):5}{sum(x < -1 for x in v.values()):6}{min(v.values()):9.1f}"
              f"{100 * sum(v[k] for k in g) / t if t else float('nan'):7.1f}{f:10.1f}")
table("All cells", lambda n: True)
for lo, hi in ((0, 2e3), (2e3, 5e3), (5e3, 2e4), (2e4, 1e5), (1e5, 1e12)):
    table(f"Cache {lo:g} to {hi:g} objects", lambda n: lo <= n < hi)
print("\nCells losing more than 1%")
for c, rows in new.items():
    if "_k" in c:
        for k, r in sorted(rows.items(), key=lambda x: chg(x[1])):
            if chg(r) < -1: print(f"  {c} {k[0]} {k[1]} f={k[2]:g} objs={r['cache_objs']} {chg(r):.1f}% forgiven={r['forgive_pct']}%")
EOF
```

## Takeaways

Why negatives happen:

1. Similarity stops choosing; forgiveness becomes "keep anything reused", and the sign follows the trace.
2. The tuner caused it: mean-only objective, training traces all far larger than most held-out ones, and a ctx range whose ceiling is the default.
3. Forgive rate depends on cache size at a fixed speed and threshold; the 0.4 default threshold is too low for
   tiny caches (cluster26: 77% forgiven at default, 3.2% with the tuned threshold at the same 1e-3 speed).
4. S3FIFOForgive overrides the decisions that make S3-FIFO good; even 11% forgiven loses 8.2%
   (alibabaBlock_21, 10%). Its upside is small: 48.7 summed points vs 521.7 for LRUForgive.
5. Forgiven objects return, but too late for the extra time forgiveness buys.

How to reduce them:

1. LRUForgive is already safe at a fast context (1e-2: worst -0.4%), at the cost of the gains. The open problem
   is recovering gains.
2. (Ruled out Dec 19) Context speed from cache capacity: trace-dependent.
3. Retune: worst-training-trace objective (or reject any trial with a negative training trace), more training
   traces, bounded ctx range (for example 1e-4 to 1e-2).
4. Redesign S3FIFOForgive as Design 1: among the k coldest (freq 0) objects at main's tail, evict the least
   related; the would-be victim stays in place for a few evictions. k=1 is exactly S3-FIFO; no threshold.
   Drop small-queue forgiveness. LRU analogue: among the k LRU-tail objects evict the least related, k=1 = LRU.
5. Design 2 (ghost-tail forgiveness) skips S3-FIFO's filter like small-queue promotion; test after Design 1.

No fixed policy that ever evicts differently from LRU is non-negative on every possible trace. The goal is zero
negatives on our dataset via bounded deviation from the base policy.

## Hypotheses

| | Hypothesis | Status |
| --- | --- | --- |
| H1 | Policy blend: forgiveness pushes each base toward the other | Supported (10011, 3521); exception 7262 for LRUF |
| H2 | Slow context makes similarity track access count | Supported |
| H3 | Bad parameter transfer | Supported for S3FF (tuned worse than default on 3 tencent traces) |
| H4 | Over-forgiving / pollution | Supported (98 to 99.8% forgiven; 18% hit before eviction on 7262) |
| H5 | S3FF small-to-main promotion | Supported where S3-FIFO is strong; main-only also negative |
| H6 | Noise (seed spread) | Not tested |
| H7 | Measurement artifacts | Wrappers exact; low base miss inflates relative % (cluster1 10%, base 0.001) |

Ruled out by the design constraint: shadow-cache gating, the Nov 24 per-object guard, ctx from trace miss ratio.

## Node runbook (Linux bash on the CloudLab node)

One-time setup:

```bash
sudo chown -R $USER:$(id -gn) /mydata
sudo apt-get update && sudo apt-get install -y build-essential cmake ninja-build libglib2.0-dev libzstd-dev zstd wget python3 tmux
git clone -b embeddings https://github.com/Djninja926/libCacheSim.git /mydata/libCacheSim
cd /mydata/libCacheSim && bash scripts/install_libcachesim.sh 2>&1 | tail -3
# later rebuilds: ninja -C /mydata/libCacheSim/_build cachesim
```

From the laptop (Windows cmd), copy files with `scp FILE NODE:/path` or drag them into VS Code Remote's
Explorer. `/mydata/study` needs `heldout_gaps.csv`, plus `test_traces.tsv` and `train_traces.tsv` from
`libcachesim/result/tuning/`.

Build `jobs.txt` (samples negative cells plus positive controls; prints the negative histogram):

```bash
cd /mydata/study && python3 - <<'EOF'
import csv, collections, random
random.seed(0)
url = {}
for f in ("test_traces.tsv", "train_traces.tsv"):
    for line in open(f):
        p = line.rstrip("\r\n").split("\t")
        if len(p) >= 2 and p[1].startswith("http"):
            url[(p[0], p[1].rsplit("/", 1)[1].split(".oracleGeneral")[0])] = p[1]
cells = collections.defaultdict(dict)
for r in csv.DictReader(open("heldout_gaps.csv")):
    cells[(r["dataset"], r["trace"], r["cache_pct"])][r["pair"]] = r
def rel(d, k):
    v = d.get(k, {}).get("rel", "")
    return float(v) if v not in ("", None) else None
def prm(d, k):
    v = d.get(k, {}).get("params", "")
    return "-" if v in ("", "default") else v.replace(";", ",")
hist, groups = collections.Counter(), collections.defaultdict(lambda: ([], []))
for key, d in cells.items():
    for k in ("LRUF", "S3FF"):
        r = rel(d, k)
        if r is not None:
            hist[(k, key[2], "pos/0" if r >= 0 else "0..-1" if r >= -1 else "-1..-5" if r >= -5 else "-5..-20" if r >= -20 else "<-20")] += 1
    rs = [r for r in (rel(d, "LRUF"), rel(d, "S3FF")) if r is not None]
    if rs and key[:2] in url:
        groups[(key[0], key[2])][0 if min(rs) < 0 else 1].append((min(rs), key))
bins = ["pos/0", "0..-1", "-1..-5", "-5..-20", "<-20"]
print("pair  cache%  " + "  ".join(f"{b:>7}" for b in bins))
for k in ("LRUF", "S3FF"):
    for pct in sorted({c[2] for c in cells}, key=float):
        print(f"{k:5} {pct:>6}  " + "  ".join(f"{hist[(k, pct, b)]:7d}" for b in bins))
pick = []
for g, (neg, pos) in sorted(groups.items()):
    neg.sort(); rest = neg[4:]
    pick += neg[:4] + random.sample(rest, min(2, len(rest))) + random.sample(pos, min(2, len(pos)))
with open("jobs.txt", "w") as out:
    for _, (ds, tr, pct) in pick:
        d = cells[(ds, tr, pct)]
        r = lambda k: d[k]["rel"] if k in d and d[k]["rel"] else "-"
        out.write(" ".join([ds, tr, url[(ds, tr)], "%g" % (float(pct) / 100), prm(d, "LRUF"), prm(d, "S3FF"), r("LRUF"), r("S3FF")]) + "\n")
print(f"{len(pick)} cells picked ({sum(1 for m, _ in pick if m < 0)} negative, {sum(1 for m, _ in pick if m >= 0)} positive controls)")
EOF
```

Run (inside tmux; resumable, 18 parallel, 1-hour timeout per run, traces deleted when unused). To test a new
config, edit the `one ...` lines in `job()`; use a new `results.csv` name or remove the `out/*.done` markers.

```bash
cd /mydata/study && mkdir -p out traces
export TMO=3600 CS=/mydata/libCacheSim/_build/bin/cachesim
one() {  # tag policy params
  local p="$3${3:+,}max-emb-entries=$CAP,diag=1" o=out/$N.$F.$1 m d
  timeout $TMO $CS $T oracleGeneral $2 $C --ignore-obj-size 1 -e "$p" > $o.txt 2> $o.err
  m=$(grep -o 'miss ratio [0-9.]*' $o.txt | head -1 | cut -d' ' -f3)
  d=$(grep -m1 '^\[ForgiveDiag' $o.err | grep -o 'forgives=.*' | sed -E 's/forgives=([0-9]+)\(([0-9.]+)% of checks\) episodes=[0-9]+ useful=[0-9]+\(([0-9.]+)%\) wasted=([0-9]+) open_at_end=[0-9]+ returned=[0-9]+\(([0-9.]+)%.*/\1,\2,\3,\4,\5/')
  echo "$DS,$TR,$F,$C,$BL,$BS,$1,$m,${d:-,,,,},$RL,$RS" >> results.csv
}
job() {  # dataset trace url frac lruf_params s3ff_params sweep_rel_lruf sweep_rel_s3ff
  DS=$1 TR=$2 U=$3 F=$4 LT=$5 ST=$6 RL=$7 RS=$8; [ "$LT" = - ] && LT=; [ "$ST" = - ] && ST=
  mkdir -p traces/$DS; T=traces/$DS/${U##*/}; N=$DS.$TR
  [ -f out/$N.$F.done ] && return
  exec {lk}>$T.lk; flock -s $lk   # shared while this cell uses the trace
  flock traces/$DS/.lock wget -q -nc -P traces/$DS "$U" || { echo "$DS,$TR,$F,DLFAIL" >> results.csv; return; }
  timeout $TMO $CS $T oracleGeneral lru,s3fifo $F --ignore-obj-size 1 > out/$N.$F.base.txt 2> out/$N.$F.base.err
  W=$(grep -aoP 'working set size[^:]*:\s*\K\d+' out/$N.$F.base.err | head -1)
  C=$(python3 -c "print(int($F*$W))"); CAP=$(python3 -c "print(int(5*$F*$W))")
  BL=$(sed -nE 's/.* LRU .*miss ratio ([0-9.]+),.*/\1/p' out/$N.$F.base.txt)
  BS=$(sed -nE 's/.* S3FIFO[^ ]* .*miss ratio ([0-9.]+),.*/\1/p' out/$N.$F.base.txt)
  one lruf_tuned      lruforgiveembcache     "$LT"
  one lruf_default    lruforgiveembcache     ""
  one lruf_ctx1e-4    lruforgiveembcache     "$LT${LT:+,}ctx-speed=0.0001"
  one lruf_ctx1e-3    lruforgiveembcache     "$LT${LT:+,}ctx-speed=0.001"
  one lruf_ctx1e-2    lruforgiveembcache     "$LT${LT:+,}ctx-speed=0.01"
  one s3ff_tuned      s3fifoforgive-embcache "$ST"
  one s3ff_default    s3fifoforgive-embcache ""
  one s3ff_mainonly   s3fifoforgive-embcache "$ST${ST:+,}no-forgive-small=1"
  one s3ff_ctx1e-4    s3fifoforgive-embcache "$ST${ST:+,}ctx-speed=0.0001"
  one s3ff_ctx1e-3    s3fifoforgive-embcache "$ST${ST:+,}ctx-speed=0.001"
  one s3ff_ctx1e-2    s3fifoforgive-embcache "$ST${ST:+,}ctx-speed=0.01"
  touch out/$N.$F.done; echo "done $N f=$F"
  flock -xn $lk && rm -f $T   # delete the trace unless another cell is using it
}
export -f one job
[ -f results.csv ] || echo "dataset,trace,frac,cache_objs,lru,s3fifo,config,miss,forgives,forgive_pct,useful_pct,wasted,returned_pct,sweep_rel_lruf,sweep_rel_s3ff" > results.csv
xargs -P 18 -L 1 bash -c 'job "$@"' _ < jobs.txt; echo ALL DONE
```

Inside `job()`, `$C` is the cache size in objects, so a capacity-scaled speed for the next experiment is, for
example, `one lruf_k4 lruforgiveembcache "$LT${LT:+,}ctx-speed=$(python3 -c "print(min(0.1, 4/$C))")"`.

Analysis: per config, change = (base - miss) / base x 100 with base = `lru` for `lruf_*` and `s3fifo` for
`s3ff_*`; compare against `sweep_rel_*` to check reproduction.

## Next steps

- [x] Decide whether a capacity-derived context speed is allowed: no (Dec 19); k sweep cancelled
- [x] `tune.py`: training traces drawn across trace sizes, no training trace may lose, speeds 1e-7 to 1e-2, max-forgives and min-access searched, one setting for all cache sizes (edited and dry-run Dec 19, not committed)
- [x] Tuning size (Apia, Dec 19): 10% for Tencent Block and Alibaba Block, 1% for the other workloads
- [x] Fork changes pushed to Djninja926/libCacheSim `embeddings` (3b03032): ForgiveDiag (opt-in), random-forgive control
- [ ] Commit and push this repo: `orchestrate.py --setup` clones it from GitHub, so nodes need the new `tune.py` and `node_setup.sh`
- [ ] Random-forgive control: forgive reused objects at random at the tuned forgive rate, on the same 184 cells
- [ ] Retune LRUForgive, rerun held-out, compare with defaults
- [ ] Only if the evidence points to design: Design 1 for S3FIFOForgive and the k-tail ranking for LRUForgive
- [ ] Test H6 (seed spread) on a few negative cells
- [ ] Next results-only update to Jane

## Last update sent to Jane (Dec 9)

> Hi Jane, no meeting today. Here's where the negative traces stand. With forgiveness turned off, both forgive
> policies match LRU and S3-FIFO exactly, so every loss comes from forgiveness decisions. In the held-out run,
> 6,964 of 21,940 results (31.7%) are negative, and 14.1% lose more than 1%. The main cause is that tuning
> picked a very slow context in 61 of 76 studies, so similarity stops filtering anything. On
> tencentBlock_10011, tuned LRUForgive forgives 99.3% of candidates and lands close to forgiving everything
> (-22.6% vs -23.8%), and whether that helps or hurts depends on whether the trace favors LRU or S3-FIFO. I
> reran 184 cells, mostly the worst negatives plus some positive controls, with fixed context speeds.
> LRUForgive at 1e-2 had no cell worse than -0.4%, and at 1e-3 only one cell lost more than 1% (-2.3%), but
> those settings keep just 1% and 9% of the tuned gains. S3FIFOForgive still loses at every speed (-8.2%
> worst at 1e-2), and its total gain is small to begin with (48.7 points against 521.7 for LRUForgive). At a
> fixed speed, forgive rate also depends heavily on cache size: a median of 52.8% under 2K objects versus 0%
> over 100K. Next I'm going to test an LRUForgive context speed set from cache capacity, retune with an
> objective that scores each trial by its worst training trace, and implement the ranking redesign for
> S3FIFOForgive, which with k=1 behaves exactly like S3-FIFO.
