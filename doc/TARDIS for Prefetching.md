# TARDIS for Prefetching

Dec 9, 2026 · @Apia Okorafor

**Status (Nov 16, 2026):** design stage. The Mithril paper and libCacheSim's prefetching code are read, Aryan's fork is built locally, and the built-in prefetchers are run on the trace bundled with the repo. Five code problems were found (Section 5). The TARDIS prefetcher is not written yet.

**Reading guide.** This is a lab notebook in date order, like MultithreadedLRUForgive.md. Later sections correct earlier ones; look for "Corrected" banners.

## Top priority: negative traces (Dec 8 to 9)

The negatives come from forgiveness decisions, not from the implementation. Tuned params forgive nearly every reused object, which helps or hurts depending on the trace. On the held-out run, 6,964 of 21,940 results (31.7%) are negative. In the Dec 9 sampled run, a faster fixed context removed nearly all LRUForgive negatives but also its gains, and no fixed speed fixed S3FIFOForgive.

### Design constraint

The deployed policy must be fixed and trace-independent: no online checks and no trace statistics (Apia, Dec 8). A real system sees one stream, and performance can never get worse than the base policy. This rules out shadow caches that compare the base and forgiving policies live, the per-object guard from Nov 24, and any setting computed from the trace's miss ratio.

What stays allowed: anything decided offline (the tuning range, the tuning objective, the training set) and structural changes to the policy. Any policy that ever evicts differently from LRU loses on some constructed trace, so the goal is zero negatives on our dataset, reached by small, bounded changes from the base policy.

### ForgiveDiag instrumentation

`ForgiveDiag` is a diagnostic struct added to `LRUForgiveEmbCache.cpp` and `S3FIFOForgiveEmbCache.cpp`. It only observes and changes no eviction decision. It replaces the Nov 24 `ForgiveTracker`, guard and streak cap, which are dropped. The base is commit 3f459ff, the same on Djninja926/libCacheSim and Aryan470/libCacheSim (branch `embeddings`). It was delivered as two full files plus paste-in snippets, and built on the node at `/mydata/libCacheSim`. **Update Dec 19:** it is now in the fork (3b03032) and only runs with `diag=1`.

New `--eviction-params` keys:

- `diag-log=PATH` writes a per-object CSV to `PATH.<cache size>` with columns `type,vtime,obj_id,access_count,age,similarity,forgiven,streak,wait`. Row types: C = a sampled forgiveness check, U = a forgiven object got a hit while cached, W = a forgiven object was evicted anyway, R = a W object came back.
- `diag-every=N` samples every Nth check into C rows (default 100).
- `no-forgive-small=1` and `no-forgive-main=1` (S3FIFOForgive only) turn off forgiveness in one queue.

On free, each run prints four `[ForgiveDiag <cache name>]` lines to stderr: counts, streak histograms, and log2 histograms of the wait until a hit and the wait until a return.

**How to read the metrics**

| Metric | Meaning | Better is |
| --- | --- | --- |
| Change | Change in misses vs the base policy (LRU or S3-FIFO) | Higher; must be 0 or above |
| Forgive rate | Share of eviction candidates checked that were forgiven | Neither; lower is safer. Near 100% means similarity is not filtering. Near 0% means about the base policy |
| Hit before eviction | Share of forgiven objects that got a hit before being evicted | Higher, but not sufficient: each kept object pushes another out |
| Came back later | Share of forgiven-then-evicted objects requested again later | Diagnostic. With a low hit rate, high means right object, wrong timing; low means pure clutter |
| net (hits gained minus misses caused) | An estimate printed on the counts line | Do not use: on 10011 it estimated +97K misses saved against about −383K measured |

**Checks that it changes nothing** (cloudPhysicsIO sample trace, 10% cache): LRUForgive tuned 0.7775, S3FIFOForgive default 0.7561 and S3FIFOForgive main-only 0.7542, all identical to the clean build. With forgiveness off (`threshold=2` for LRUForgive, both no-forgive switches for S3FIFOForgive) the wrappers reproduce LRU (0.8049) and S3-FIFO (0.7553) exactly. The same held on all four study traces, so every loss is caused by forgiveness decisions, not by the wrapper.

### Four-trace study

Tuned params forgave 98 to 99.8% of candidates on the three tencent traces, and each result landed close to forgive-everything. Setup: one Clemson c8220 node, `/mydata/study`, `--ignore-obj-size 1`, cache = f × working set, sketch cap = 5 × cache. Tuned params come from `libcachesim/result/tuning/tuned_params.json`. The three tencent cells reproduced the sweep within about 2 points (10011 LRUForgive −22.6% vs the sweep's −22.3%).

| Trace (cache) | Requests | Objects | Cache (objects) | LRU | S3-FIFO | Better base | Residence (requests) | Requests per object |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| cluster26 sample10 (0.1%) | 15.5M | 1.22M | 1,223 | 0.0959 | 0.1497 | LRU | \~13K | 12.7 |
| tencentBlock\_10011 (10%) | 3.27M | 93K | 9,308 | 0.4929 | 0.7297 | LRU | \~19K | 35 |
| tencentBlock\_7262 (10%) | 7.41M | 67K | 6,658 | 0.5986 | 0.4367 | S3-FIFO | \~11K | 111 |
| tencentBlock\_3521 (10%) | 4.56M | 107K | 10,725 | 0.6350 | 0.2843 | S3-FIFO | \~17K | 43 |

Residence = cache size ÷ miss ratio, about how long an object stays before eviction. Change is vs LRU for LRUF and vs S3-FIFO for S3FF; "forgive all" is `threshold=-1`.

| Trace | Config | Change | Forgive rate | Hit before eviction | Came back later |
| --- | --- | --- | --- | --- | --- |
| cluster26 | LRUF tuned | −0.1% | 0.1% | 35% | 47% |
| cluster26 | LRUF default | −33.1% | 77% | 46% | 15% |
| cluster26 | LRUF forgive all | −75.5% | 100% | 79% | 18% |
| cluster26 | S3FF tuned | 0.0% | 0.2% | 44% | 45% |
| cluster26 | S3FF default | −9.1% | 70% | 22% | 14% |
| 10011 | LRUF tuned | −22.6% | 99.3% | 37% | 98.6% |
| 10011 | LRUF default | +0.1% | 1.0% | 36% | 98% |
| 10011 | LRUF forgive all | −23.8% | 100% | 35% | 98% |
| 10011 | S3FF tuned | +15.7% | 97% | 37% | 99% |
| 10011 | S3FF default | +21.0% | 36% | 83% | 96% |
| 10011 | S3FF small only | +22.3% | 83% | 77% | 97% |
| 10011 | S3FF main only | +11.5% | 98% | 50% | 99% |
| 7262 | LRUF tuned | −11.4% | 99.8% | 18% | 99.4% |
| 7262 | LRUF default | −0.5% | 4.4% | 80% | 99.8% |
| 7262 | LRUF forgive all | −11.5% | 100% | 18% | 99.4% |
| 7262 | S3FF tuned | −51.7% | 99.2% | 18% | 99.6% |
| 7262 | S3FF default | −42.2% | 43% | 33% | 99.5% |
| 7262 | S3FF small only | −40.5% | 95% | 31% | 99.5% |
| 7262 | S3FF main only | −6.9% | 98% | 96% | 91% |
| 3521 | LRUF tuned | +47.4% | 98.2% | 69% | 97% |
| 3521 | LRUF default | +3.9% | 4.5% | 95% | 86% |
| 3521 | LRUF forgive all | +42.0% | 100% | 58% | 97% |
| 3521 | S3FF tuned | −2.0% | 91% | 80% | 98% |
| 3521 | S3FF default | +4.4% | 23% | 93% | 95% |
| 3521 | S3FF small only | −29.8% | 73% | 58% | 99% |
| 3521 | S3FF main only | −1.3% | 99% | 94% | 95% |

**Findings**

1. **A forgive rate above about 70% means similarity is not selecting.** The result matches forgive-everything, and its sign follows which base policy suits the trace. Every large loss has a forgive rate of 43% or more; configs forgiving under 5% never lost more than 0.5%.
2. **Forgiving every reused object pushes each base policy toward the other** (H1). On 10011, where LRU wins, LRUF loses 22.6% and S3FF gains 15.7%. On 3521, where S3-FIFO wins, LRUF gains 47.4% and S3FF loses 2.0%. Exception: on 7262 S3-FIFO wins, yet LRUF still loses 11.4%.
3. **The slow tuned context causes it** (H2). Tuned context speed is 1.04e-7 for tencentBlock\_v2\_100K, so the context barely moves over the trace and every sketch looks similar. Even the positive control's +47.4% is mostly forgive-everything (+42.0% alone).
4. **Wasted forgives come back, but too late.** On the tencent traces 96 to 99.8% return, usually 16K to 33K requests later, past the 11K to 19K residence. Forgiveness hits land at 4K to 8K requests on 10011 and 7262, and at 8K to 16K on 3521. Forgiveness seems to help when the next use falls just past one residence; this is a pattern from 4 traces, not a rule.
5. **Small-queue forgiveness is the S3FF damage where S3-FIFO is strong** (H5): small-only −40.5% vs main-only −6.9% on 7262, and −29.8% vs −1.3% on 3521. On 10011 small-queue forgiveness is the best arm.
6. **Tuned S3FF transfers badly** (H3): tuned is worse than default on all three tencent traces (+15.7 vs +21.0, −51.7 vs −42.2, −2.0 vs +4.4).
7. **cluster26 used different params here.** With params from tuned\_params.json, tuned LRUF is −0.1% with 1,564 forgives. The Dec 9 sampled run, using the held-out run's own params, reproduces the sweep's −226.6%, so tuned\_params.json does not match the held-out params for this cell. It is also a training trace for `twitter_sample10`, not a held-out one. At this tiny cache the default (1e-3 context) forgave 77% and lost 33%, and the sampled run traces this to the default threshold (0.4): the tuned threshold at the same 1e-3 speed forgives 3.2%.

### How negative the held-out run is

A third of held-out results are negative, but most S3FF negatives are under 1%. Counted from `heldout_gaps.csv` (tuned params, one result per trace, cache size and policy): 5,364 cells have at least one negative policy, on 4,191 traces; 33 cells had no URL in the trace lists.

| Policy | No worse | Negative | Lost under 1% | Lost 1% or more | Total |
| --- | --- | --- | --- | --- | --- |
| LRUForgive | 8,622 | 2,348 (21.4%) | 719 | 1,629 (14.8%) | 10,970 |
| S3FIFOForgive | 6,354 | 4,616 (42.1%) | 3,159 | 1,457 (13.3%) | 10,970 |
| Both | 14,976 | 6,964 (31.7%) | 3,878 | 3,086 (14.1%) | 21,940 |

By cache size, where pos/0 means no worse than the base policy:

| Policy | Cache | pos/0 | 0 to −1% | −1 to −5% | −5 to −20% | below −20% |
| --- | --- | --- | --- | --- | --- | --- |
| LRUF | 0.1% | 666 | 25 | 10 | 1 | 1 |
| LRUF | 1% | 3,772 | 297 | 213 | 64 | 16 |
| LRUF | 10% | 4,184 | 397 | 850 | 464 | 10 |
| S3FF | 0.1% | 660 | 34 | 6 | 2 | 1 |
| S3FF | 1% | 3,161 | 698 | 374 | 118 | 11 |
| S3FF | 10% | 2,533 | 2,427 | 732 | 179 | 34 |

The 10% cache holds most of the damage. LRUF's losses are fewer but deeper (474 worse than −5% at 10%, against 213 for S3FF). The 0.1% cache has few results because most traces' 0.1% caches fall under the 1,000-object minimum.

### Tuned context speed

**Corrected Dec 19:** this section describes the 76 studies in `result/tuning/`, which did not produce the held-out params, and "3 training traces" is wrong. See "Dec 19: tuning or design problem?".

The tuner chose a context speed below 1e-4 in 61 of 76 studies, because forgiving almost every reused object scored best on its 3 training traces. The search range in `tune.py` is 1e-7 to 1e-3, so the 1e-3 default is the ceiling and the tuner could never pick a faster context. The objective is the mean relative gain over 3 training traces per study, with no penalty when one trace goes negative.

| Tuned context speed | Studies |
| --- | --- |
| 1e-7 to 1e-6 | 26 |
| 1e-6 to 1e-5 | 20 |
| 1e-5 to 1e-4 | 15 |
| 1e-4 to 1e-3 | 14 |
| 1e-3 | 1 |

On training traces at the 10% cache, LRUF's forgive rate was mostly under 1% with defaults (7.3% at most) and mostly 28 to 81% tuned (exceptions: metaStorage 0.1%, twitter\_sample100 17.8%). Example: `wikimedia_2019_upload` at 10% gains 0.00% at a 0.0% forgive rate with defaults, and 17.56% at 77.3% tuned. Not every study went slow; tuned cloudphysics at 1% forgives 9.9%.

How far the context drifts: correlation falls as e^(−speed × requests / 2), so it drops by half after about 1.4 ÷ speed requests.

| Context speed | Half-change after |
| --- | --- |
| 1e-7 | \~14M requests (never, in practice) |
| 1e-4 | \~14K requests |
| 1e-3 (default) | \~1.4K requests |
| 1e-2 | \~140 requests |
| 0.1 | hard maximum of the update formula |

**Apia's hypothesis (Dec 8), assessed.** "Tuning slows the context so far that nearly everything is forgiven, which helps or hurts depending on each trace's reuse, so training gains turn into large held-out negatives." Mostly supported: the studies above, the four-trace study and the held-out counts all fit. Two corrections: "inevitably" is too strong, and the tuner was not stuck in a local minimum. Optuna's TPE sampler uses no gradients; the slow region was the best answer to an objective that ignores losses, on 3 traces. That is overfitting to a small training set.

**Proposed offline changes** (all keep the deployed policy fixed):

1. Narrow the context-speed range to 1e-4 to 1e-2 (`tune.py`, the `ctx_speed` line of the search space).
2. Score each trial by its worst training trace, or reject any trial that makes a training trace negative. Without this the tuner will likely sit at the new 1e-4 floor.
3. Use more than 3 training traces per study.
4. Optional: define context speed relative to cache capacity (k ÷ cache objects). Cache size is a configuration value, not a trace statistic; ruled out by Apia on Dec 19 as trace-dependent.

Expected effect: negatives shrink toward 0, and the big wins likely shrink too, since 3521's +47.4% is mostly forgive-everything. At the 1e-3 default, 10% training caches mostly forgave under 1%, for gains near 0.

### Paths to zero

The best candidate is a ranking design that changes the base policy by a bounded amount: Design 1 for S3-FIFO and its LRU analogue. Small-queue forgiveness is not simply worse; it is the riskiest part.

- **Small vs main queue.** Small-queue forgiveness was the best S3FF arm on 10011 (+22.3% vs +11.5% main-only) and the worst on 7262 (−40.5%) and 3521 (−29.8%). It helps when S3-FIFO is the wrong policy for the trace and does serious damage when S3-FIFO is right. Main-only is milder but still negative on 7262 (−6.9%) and 3521 (−1.3%).
- **Design 1 (S3-FIFO with a tie-breaker)** has no small-queue forgiveness, keeps the would-be victim in place for a few evictions instead of a full pass, and ranks instead of thresholding. k=1 is exactly S3-FIFO, and a slow context cannot make everything pass. It targets both failures above; not tested yet.
- **LRU analogue:** among the k objects at the LRU tail, evict the least related, without moving anyone to the head. k=1 is exactly LRU, which bounds how far it can stray.
- **Design 2 (ghost-tail forgiveness)** sends a returning object straight to main, skipping S3-FIFO's filter like small-queue promotion. Expect the same risk on fewer objects; test it after Design 1.
- **Ruled out by the design constraint:** shadow-cache gating, the per-object guard, and context speed from the trace's miss ratio.

**Open questions**

- Whether a context speed set from cache size (k ÷ cache objects) removes the negatives while keeping the gains.
- Whether the residence-vs-return-time pattern from finding 4 holds across the sampled run.

### Sampled run setup

A sample of 184 cells (129 negative, 55 positive controls) ran on the c8220 node (finished Dec 9); all 5,364 negative cells would take days. For each (dataset, cache size) it takes the 4 worst negatives, 2 random negatives (seed 0) and 2 random positives. The positives show whether a change removes negatives only by removing the gains.

Each cell runs LRU and S3-FIFO, then 11 forgive configs:

| Policy | Configs |
| --- | --- |
| LRUForgive | tuned · default · tuned lr and threshold at context speed 1e-4, 1e-3, 1e-2 |
| S3FIFOForgive | tuned · default · main only · tuned lr and threshold at context speed 1e-4, 1e-3, 1e-2 |

The fixed-speed runs keep the tuned lr and threshold, so they preview a retune rather than reproduce one.

Files in `/mydata/study`:

- Inputs: `heldout_gaps.csv`, `test_traces.tsv`, `train_traces.tsv` (from `libcachesim/result/tuning/`), and `jobs.txt` from the sampling step.
- Output: `results.csv`, one row per run, with columns `dataset,trace,frac,cache_objs,lru,s3fifo,config,miss,forgives,forgive_pct,useful_pct,wasted,returned_pct,sweep_rel_lruf,sweep_rel_s3ff`. The last two hold the sweep's original change, for a reproduction check.
- Per-run stdout and stderr in `out/`; a `.done` marker per finished cell.

Runs go 18 at a time through `xargs`. Each run has a 1-hour timeout, and each trace is deleted once no cell is using it. Re-pasting the run block skips finished cells. The earlier four-trace run's outputs and its per-object CSV logs are in `diag_results.tgz`.

### Sampled run results (Dec 9)

A faster fixed context removes nearly all LRUForgive negatives but also its gains; no fixed speed fixes S3FIFOForgive. 2,023 of 2,024 runs were recorded. Tuned cells reproduce the sweep: 176 of 180 LRUF and 180 of 182 S3FF within 0.5 points. The sample leans toward the worst cells (4 worst negatives per dataset and cache size), so counts are not dataset-wide rates.

"Gains kept" is each config's summed change as a share of tuned's, over the cells where tuned gained (94 for LRUF, 54 for S3FF).

**LRUForgive** (change vs LRU)

| Config | Negative cells | Worse than −1% | Worst | Gains kept | Median forgive rate |
| --- | --- | --- | --- | --- | --- |
| tuned | 74 | 52 | −226.6% | 100% | 85% |
| default | 13 | 6 | −33.1% | 29% | 0.6% |
| tuned at 1e-4 | 27 | 13 | −41.3% | 41% | 4.7% |
| tuned at 1e-3 | 9 | 1 | −2.3% | 9% | 0.1% |
| tuned at 1e-2 | 11 | 0 | −0.4% | 1% | 0.0% |

**S3FIFOForgive** (change vs S3-FIFO)

| Config | Negative cells | Worse than −1% | Worst | Gains kept | Median forgive rate |
| --- | --- | --- | --- | --- | --- |
| tuned | 93 | 59 | −58.7% | 100% | 12.7% |
| default | 72 | 43 | −50.7% | 1% | 1.6% |
| main only | 85 | 34 | −51.2% | 45% | 5.6% |
| tuned at 1e-4 | 62 | 37 | −54.2% | 50% | 1.7% |
| tuned at 1e-3 | 38 | 17 | −38.9% | 19% | 0.1% |
| tuned at 1e-2 | 16 | 3 | −8.2% | 7% | 0.0% |

**At a fixed speed, smaller caches forgive far more** (tuned LRUF lr and threshold at 1e-4):

| Cache size (objects) | Cells | Worse than −1% | Median forgive rate |
| --- | --- | --- | --- |
| under 2K | 30 | 5 | 52.8% |
| 2K to 5K | 24 | 1 | 15.4% |
| 5K to 20K | 60 | 7 | 13.3% |
| 20K to 100K | 38 | 0 | 0.3% |
| over 100K | 31 | 0 | 0.0% |

**Findings**

1. **For LRUF, speed trades gains for safety.** At 1e-2 LRUF is essentially LRU (worst −0.4%). At 1e-3 one cell loses more than 1%: msr\_prxy\_0 at 1%, −2.3% with 97% forgiven. Example of the lost gain: tencentBlock\_20944 at 10% gains 22.6% tuned, 10.6% at 1e-4 and 0.2% at 1e-3.
2. **No fixed speed makes S3FF safe.** At 1e-2, alibabaBlock\_21 at 10% still loses 8.2% with 11% forgiven; S3-FIFO (0.393) beats LRU (0.529) there and forgiveness pulls toward LRU. Main-only loses 51.2% on tencentBlock\_20944 at 10% with 95% forgiven.
3. **S3FF's upside is small:** summed tuned gain 48.7 points, against 521.7 for LRUF. A redesign (Design 1), not a speed setting, is the S3FF fix.
4. **One speed cannot fit every cache size:** too slow for small caches, too fast for large ones. This supports setting the speed from cache capacity (k ÷ cache objects), a configuration value rather than a trace statistic.
5. **cluster26's 77% default forgive rate comes from the threshold.** At 1e-3, the default threshold (0.4) forgives 77% and loses 33.1%; the tuned threshold forgives 3.2% and loses 0.5%.
6. **Caveats.** 8 runs have no result. 5 are tuned runs that likely hit the 1-hour timeout: tencentBlock\_1360 and 1548 at 10% (both policies) and alibabaBlock\_206 at 0.1% (LRUF). The other 3 are LRUF runs on cluster6 at 0.1%. cluster1 at 10% has a base miss ratio of 0.001, so its −16.7% is a tiny absolute change.

### Dec 19: node rebuild and k sweep setup

**Cancelled Dec 19, never run:** Apia ruled that a capacity-derived speed is trace-dependent. The node rebuild steps are still valid.

The LRUForgive k sweep is ready to paste but has not run; there are no new results yet. The CloudLab node expired, so the libCacheSim build and `/mydata/study` are gone. The commands for the rebuild, the run and the analysis are in `doc/negative_traces.md`, section "Capacity-scaled context speed".

- **Experiment:** LRUForgive with ctx-speed = k ÷ cache objects for k = 0.3, 1, 3, 10, keeping the tuned lr and threshold, plus tuned and default as controls, on the same 184 cells. Output goes to `results_ksweep.csv`.
- **Why these k:** regrouping the Dec 9 fixed-speed runs by ctx × cache objects, no run above 3 lost more than 1% (worst −0.4%), and runs between 0.3 and 1 kept 90% of tuned's gains but lost up to 11.5%. Above 10, under 6% of gains were left in each group. The groups mix different traces and caches, so this only picks the range.
- **Checked on the laptop:** the sampling step picks the same 184 cells as Dec 9; the fork's `embeddings` branch is still at 3f459ff; the analysis block reproduces the Dec 9 LRUF table; the run block passed a dry run with a stub simulator, including resume. The real build has not been tested on a new node.
- **Changed from the Dec 9 run block:** 2-hour timeout instead of 1 hour, and downloads are written to a temporary name first so an interrupted one is never used.

### Dec 19: tuning or design problem? (offline analysis, no new runs)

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

### Dec 19: `tune.py` rewritten for the retune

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

### Next

- [x] Analyze `results.csv`: which fixed context speed removes negatives, what it costs the positive controls, and whether the sampled cells reproduce the sweep
- [x] Explain cluster26's 77% forgive rate at the 0.1% cache with default params
- [x] Decide whether a capacity-derived context speed is allowed: no (Dec 19); k sweep cancelled
- [x] `tune.py`: training traces drawn across trace sizes, no training trace may lose, speeds 1e-7 to 1e-2, max-forgives and min-access searched, one setting for all cache sizes (edited and dry-run Dec 19, not committed)
- [x] Tuning size (Apia, Dec 19): 10% for Tencent Block and Alibaba Block, 1% for the other workloads
- [x] Fork changes pushed to Djninja926/libCacheSim `embeddings` (3b03032): ForgiveDiag (opt-in), random-forgive control
- [ ] Commit and push this repo: `orchestrate.py --setup` clones it from GitHub, so nodes need the new `tune.py` and `node_setup.sh`
- [ ] Random-forgive control: forgive reused objects at random at the tuned forgive rate, on the same 184 cells
- [ ] Retune LRUForgive, rerun held-out, compare with defaults
- [ ] Only if the evidence points to design: Design 1 for S3FIFOForgive and the k-tail ranking for LRUForgive
- [x] Results-only update to Jane on the Dec 9 results (drafted Dec 9; text in `doc/negative_traces.md`)
- [ ] Results-only update to Jane on the retune, once it has run

## 1. Purpose and scope

The goal is to use TARDIS sketches to predict which evicted objects will be requested soon, prefetch them, and beat Mithril, the history-based prefetcher already in libCacheSim.

**Example.** Each time a certain file opens, blocks 100, 5000 and 77 are read, spread over about 60 requests because other tenants' I/O is interleaved. The pattern repeats every few thousand requests, and the cache cannot hold the three blocks in between. LRU misses all three every time. Mithril only links blocks within 20 requests of each other, so it never links these. If the three sketches end up close together, TARDIS can prefetch 5000 and 77 when 100 misses, turning 3 misses into 1.

**Order of work (decided Nov 16):**

1. TARDIS prefetching over LRU, against Mithril over LRU.
2. TARDIS prefetching over S3-FIFO, against Mithril over S3-FIFO (needs the hook fix in Section 5).

After this project: the S3FIFOForgive redesign, coded directly in our own fork, then the CacheLib results. LRUForgive work is closed: on held-out traces, tuned LRUForgive beats LRU on most workloads.

**Why this also tests the sketches.** Protecting objects seen twice cannot make a prefetcher work; only learned relationships can. So if TARDIS prefetching beats Mithril, that is direct evidence the sketches carry relationship information. This replaces the LRUForgive negative control (threshold=-1).

## 2. How prefetching works in libCacheSim

A prefetcher is a predictor plugged into the cache: on each request it may name objects to load early, and the cache inserts them like normal objects. Mithril's predictor is a lookup table, PG's is a graph, OBL's is "the next block number," and ours will be a similarity search over sketches.

**One request, step by step** (`cache_get_base` in `cache/cache.c`). Block 100 arrives at an LRU cache with Mithril attached:

1. `find` looks 100 up. `cache_find_base` calls `prefetcher->handle_find(cache, req, hit)`, so the prefetcher sees every real request and whether it hit.
2. On a miss, the cache evicts until there is room and inserts 100 (fetched from the backend: disk, SSD or origin). Every eviction goes through `cache_evict_base`, which calls `prefetcher->handle_evict`.
3. `prefetcher->prefetch(cache, req)` runs **on every request, hit or miss**. Mithril looks up 100 in its prefetch table; if it holds `100 -> [5000, 77]`, each one not already cached is inserted, evicting other objects to make room.

The interface (`include/libCacheSim/prefetchAlgo.h`) is those three hooks plus `free` and `clone`. It is turned on with `cachesim trace oracleGeneral lru 0.01 --prefetch Mithril --prefetch-params "..."`.

**Two simulator rules every comparison must account for:**

- **Prefetches are free.** The miss ratio counts only real requests. A prefetch costs nothing except the cache space it takes, so a prefetcher that fetches too much can still look good. Report precision (prefetched objects later used / objects prefetched) and prefetches per request next to every miss ratio.
- **Metadata is free.** A prefetcher's own tables need memory, and in a real system that memory comes out of the cache. The Mithril paper charges it: if Mithril's tables take 100 MB of a 1 GB cache, only 900 MB holds data. libCacheSim does not: the code that would shrink the cache is commented out, so the cache keeps the full 1 GB and the tables come on top. TARDIS sketches get the same free ride. That is fair only if both use about the same amount of metadata (Section 4).

## 3. Mithril

Mithril ([arXiv 1705.07400](https://arxiv.org/pdf/1705.07400)) links two blocks when their cache misses repeatedly happen close together in time, then prefetches the later block when the earlier one is requested. It aims at mid-frequency blocks: hot blocks stay cached anyway, and rare blocks are not worth the space.

**Worked example (libCacheSim defaults: lookahead Δ=20, min support R=2, max support S=8).** The clock `ts` counts every request; only misses are recorded. Over a trace, the file-open pattern from Section 1 produces these misses:

| Block | 1st recorded miss | 2nd recorded miss |
| --- | --- | --- |
| 100 | t=1,000 | t=4,000 |
| 5000 | t=1,007 | t=4,006 |
| 77 | t=1,060 | t=4,055 |

1. **Recording table.** 100's first miss creates a row `[1000]`. Rows with fewer than R timestamps live here. The table is circular and sized at 2% of the cache, so a block that never misses again is eventually overwritten.
2. **Mining table.** At 100's second miss its row reaches R=2 and moves to the mining table as `[1000, 4000]`, where it can grow to S=8 timestamps. A block reaching 8 recorded misses before mining is dropped as "too frequent."
3. **Mining** runs once 2,560 blocks (mining threshold 5,120 / R) sit in the mining table. Rows are sorted by first timestamp; each block is compared only with later-starting blocks whose first timestamp is within Δ.
   - 100 vs 5000: first timestamps 7 apart, same count, second pair 6 apart. 5000 is 100's first candidate in the window, so it is linked (a "weak" association).
   - 100 vs 77 (60 apart) and 5000 vs 77 (53 apart): outside Δ, the scan stops. Not linked.
4. **Prefetch table** now holds `100 -> [5000]`. Every later request for 100, hit or miss, prefetches 5000 if it is not cached. 77 still misses. The mining table is cleared and recording continues.

**Rules in the libCacheSim code** (`_Mithril_mining`, `_Mithril_add_to_prefetch_table`):

- Learning and acting use different triggers: Mithril records (learns) only on misses, but prefetches (acts) on every request for a block with a table row, hit or miss (Mithril\_prefetch runs from cache\_get\_base after every request). Links are one-way, from the block that started earlier to the later one.
- A block's first candidate inside Δ is linked if its timestamps line up. Later candidates are linked only if some pair of timestamps is exactly 1 apart (back to back, a "strong" association).
- `confidence=1` relaxes the paper: the two blocks' miss counts may differ by 1, and one pair of timestamps may be more than Δ apart. (Corrected Nov 16: an earlier chat message said the counts had to match exactly, which is the paper's rule, not the code's.)
- Each source block keeps at most 2 targets (`pf_list_size`), replaced oldest first. The prefetch table is capped at 10% of the cache, and when it is full the oldest rows are replaced.
- A prefetched block that is evicted unused gets reinserted once (`cycle_time=2`).

**Where Mithril is weak, and TARDIS might not be:**

1. **Fixed window.** Δ is counted in requests and capped at 100. Blocks spread wider by interleaving are never linked.
2. **Learns only from misses.** Anything that turns misses into hits (a better eviction policy, forgiveness) hides pairs from Mithril. The paper reports this for Mithril on top of AMP. TARDIS updates sketches on every request.
3. **Batch learning.** Links appear only after a mining round, and stale links stay until FIFO replacement pushes them out.
4. **Pairwise and short lists.** At most 2 targets per block, so a group of 3 or more related blocks needs a chain of links.

Shared limit: neither can prefetch a block it has never seen. Sequential prefetchers (OBL, AMP) can, which is why they win on strongly sequential traces.

The libCacheSim implementation also has two timestamp bugs that change the baseline; see Section 5.

## 4. TARDIS prefetcher design (v0)

On every request, score recently evicted objects by how close their sketch is to the requesting object's sketch, and prefetch the best k that clear a similarity floor.

### How the sketches learn (the existing code)

From `LRUForgiveEmbCache.cpp` in Aryan's fork:

- **Context:** every 10 requests, `C = sqrt(1 - 10β) C + sqrt(10β) noise`, with β = ctx-speed. After n requests, the context's correlation with its old self is about e^(-βn/2). At β=0.001 that halves every \~1,400 requests; at the tuned β=1e-7 it halves every \~14M requests.
- **Sketch:** created as random noise at an object's 2nd access. Each later access does `E = sqrt(1 - lr) E + sqrt(lr) C`, so a sketch is a weighted average of the contexts at the times the object was accessed.

The context is a clock, and ctx-speed sets the time scale of "related." Objects accessed within about 1/β requests of each other are pulled toward similar points.

### Design choices

| Choice | v0 | Variant to test | Why |
| --- | --- | --- | --- |
| Query | The requesting object's sketch, read **before** this access updates it | Max directional score over the last w=20 requests (Mithril's Δ; the paper's prediction set, Appendix B.4); also top-3 average against the recent buffer, as forgiveness does | Group members were last updated together, so their sketches still sit together even after the context moves on |
| Candidate pool | Ghost list of the last G evicted ids; sweep G = 20, 256, and the number of objects the cache holds | LSH index over ghost sketches (scales to large G) | Only objects not in the cache are worth prefetching; G sets how far back a prefetch can reach |
| Selection | Top k (k=2) **and** score ≥ floor τ | k=1, 4 | k caps how much gets fetched, τ caps how weak a link can be |
| Trigger | Every request (Mithril's rule) | Misses only (cheaper than Mithril's rule) | Same trigger as Mithril, so the comparison isolates the predictor |
| Sketch state | Its own manager | Shared with LRUForgive | Keeps the first experiments clean |

**Corrected Nov 16: query by the object's sketch, not the current context.** An earlier chat message proposed ranking by the current context as well. That is wrong for prefetching. When the file opens again, the context has moved since the group was last accessed, so 5000 and 77 sit far from the current context. Objects close to the current context are the ones just accessed, which are still cached. The pre-update sketch of 100 still sits next to 5000 and 77.

**The TARDIS paper already has the theory (Section 3.2, Appendix B).** It proves that a small candidate set ranked by TARDIS similarity covers nearly as much next-request probability as an oracle that knows the hidden workload state. Two details carry over. First, it ranks by a directional score, similarity corrected by the two objects' access frequencies, σ(u,v) = ρ(u,v) × (μ(u)+μ(v)) / 2μ(u), because similarity is symmetric while "what comes after u" is not. Second, when many workloads interleave, it anchors on the last w requests and gives each candidate its max score over that window. v0 is the paper's bursty case (query by the requesting object alone); the directional, windowed version is the first variant. Access counts in the sketch manager stand in for μ.

**Two buffers, two jobs (Nov 16).** The design has two lists that are easy to mix up:

| Buffer | Holds | Job | Mithril's counterpart |
| --- | --- | --- | --- |
| Recent window (w) | The last w requested ids | Query side: what is happening now | Lookahead Δ=20, how far apart two blocks can be and still count as related. So w=20 |
| Ghost list (G) | The last G evicted ids | Candidate side: what can be prefetched | The prefetch table, which keeps links from all mined history up to its 10% cap |

G is not a time window, so it should not copy Δ. **Example:** the file pattern from Section 1 recurs every 3,000 requests at an 80% miss ratio, so about 2,400 evictions happen between recurrences. When 100 misses again, 5000 and 77 left the cache about 2,400 evictions ago. A 20-entry ghost list dropped them long before, and even 256 entries is too short. G has to cover the gap between recurrences, in evictions.

A large G makes a linear scan too slow (a cache of 10,000 objects is 640,000 multiply-adds per request). The fix is cheap because **an evicted object's sketch is frozen**: sketches change only on access, and the next access to a ghost removes it from the list. So each ghost can be filed once, at eviction, under a locality-sensitive hash of its sketch (random-hyperplane signs, which preserve cosine similarity), and a query scores only its own bucket. v0 uses the linear scan and sweeps G = 20 / 256 / cache objects on the sample trace; the run also logs how many evictions ago each useful prefetch left the cache, which says how large G must be.

**Why no heap.** Scores depend on the query, and the query changes on every trigger, so a heap kept across requests would need every key recomputed anyway. One pass over the G ghosts that keeps the best k scores in k variables is O(G) per trigger, with O(1) push and overwrite in the ring. A per-query heap would be O(G log k), which for k=2 is just those k variables.

### Cost

A sketch is 8 subvectors × 8 numbers = 64 numbers. Comparing two sketches is one 8-term dot product per subvector, so 64 multiply-adds (norms are cached). Scoring 256 ghosts is 256 × 64 = 16,384 multiply-adds per trigger, roughly 10 to 20 µs in scalar code. Plain LRU in cachesim takes about 1 µs per request (0.96 MQPS on the sample trace), and v0 scans on every request, so the scan dominates and simulation slows by roughly 10 to 20x. (Corrected Nov 16: an earlier message called this "cheap.") Levers: smaller G, floats with SIMD, triggering on misses only.

### Metadata budget

**Plan (decided Nov 16): three stages.**

1. **Paper setting.** Sketch table = 5× the objects the cache holds, as in the TARDIS paper (Section 6.1: "up to 5× the cache capacity in objects"; Table 8 and Section 6.3 say the same). Metadata free for both, as libCacheSim does by default. Answers: does TARDIS prefetching work at all?
2. **Matched budget.** Sketch table capped at Mithril's 10% of the cache (0.1 × cache bytes / 512 sketches). Still free.
3. **Charged.** Both lose their metadata from the cache, as the Mithril paper does.

Plus one uncapped run on the sample trace, to see what the 5× cap costs.

How far stage 1 sits from Mithril's budget depends on object size: sketch memory as a share of the cache = 5 × 512 bytes / mean object size.

| Trace type | Mean object | 5× sketches as % of cache |
| --- | --- | --- |
| Sample CloudPhysics trace | 38 KB | 6.7% |
| 4 KB block traces | 4 KB | 62% |
| Meta KV | 1 KB | 245% |

Mithril's cap is 10%, so stage 1 is roughly fair on large-object traces and far from it on block and KV traces. With real sizes, "5× the objects the cache holds" needs the trace's mean object size: entries = 5 × cache bytes / mean object size = 5 × cache fraction × unique objects (1% cache, 1M unique objects: 50,000 sketches), passed explicitly (the sweep pipeline already does this with EMB\_MULT=5). The paper's own TARDIS vs Mithril comparison (relationship recovery, Section 3.4 and Appendix B.5) used a matched 6 MB budget, so stage 2 is the comparison reviewers will expect.

### ctx-speed for prefetching

The eviction-tuned ctx-speeds (around 1e-7) are likely wrong here. With a context that barely moves, every frequently accessed sketch converges toward the same point, so similarity tracks how often an object was accessed rather than when (Section 6). In the Section 1 example, a context half-life of a few hundred to a few thousand requests separates one recurrence of the file pattern from unrelated traffic. Prefetching gets its own tuning.

### Implementation layout (v0, Nov 16)

One new prefetcher, `TARDIS`, plugged into the same three hooks Mithril uses. It learns on every request, prefetches on every request (misses-only is a variant), and starts with the paper's 5× sketch table (see the metadata plan above).

**One request, worked through.** Block 100 is requested and misses.

1. `handle_find(100, hit=false)`: copy 100's current sketch into the query `q` (before learning), then `on_access(100)` updates the context and 100's sketch. Remember `last_hit=false`.
2. LRU evicts Z to make room. `handle_evict(Z)` pushes `(Z, size)` into the ghost ring. 100 is inserted.
3. `prefetch(100)`: score every ghost against `q`. Say 5000 = 0.82, 77 = 0.79, Z = 0.12. Skip ghosts that are cached, have no sketch, or are 100 itself. Keep the top k=2 with score ≥ τ=0.5: 5000 and 77.
4. Insert 5000 and 77 the way `Mithril_prefetch` does (evict until there is room, then `cache->insert`). Their evictions also go to the ghost ring. Add both to `pending`.
5. Next request is 5000: a hit, and 5000 is in `pending`, so it counts as a useful prefetch and leaves `pending`. If 77 is evicted before anyone asks for it, it counts as wasted.

**Pieces:**

| Piece | What it is | Size |
| --- | --- | --- |
| Sketch manager | `LRUForgiveEmbCacheEmbeddingManager`, moved out of `LRUForgiveEmbCache.cpp` into a shared header, plus two methods: copy an object's sketch, and similarity of a given sketch to an object | Stage 1: 5× the objects the cache holds. Stage 2: 0.1 × cache bytes / 512 |
| Ghost ring | Last G evicted `(id, size)` pairs, overwritten oldest first | G × 16 bytes |
| Query `q` | The requesting object's sketch before this access | 512 bytes |
| `pending` | Ids prefetched and not yet requested or evicted | Stats only |

**Params** (`--prefetch TARDIS --prefetch-params "..."`), v0 values: `k=2, floor=0.5, ghost=256 (swept: 20, 256, cache objects), window=20, trigger=all, query=self, lr=0.2, ctx-speed=0.001, emb-entries=5× cached objects`. Variants: `trigger=miss`, `query=recent` (top-3 against the 16 most recent sketches, as forgiveness does). ctx-speed starts at the default, not the eviction-tuned 1e-7 (Section 6).

**Output** at exit, one line like LRUForgive's: requests, triggers, ghosts scored, prefetches, useful prefetches, wasted prefetches, precision (useful / prefetches), prefetches per request, and for each useful prefetch how many evictions ago it left the cache.

**Files in our fork:** `cache/prefetch/TARDIS.cpp` (new, C++ with an `extern "C"` create function), `include/libCacheSim/prefetchAlgo.h` (declare it, add a `TARDIS` branch to `create_prefetcher`), `cache/CMakeLists.txt` (add the file), the shared sketch header, and `Mithril.c` (print its stats).

**Known v0 risk.** A wasted prefetch goes back into the ghost ring when evicted, so the same wrong object can be fetched again and again. v0 counts it; the fix, if it shows up, is to keep wasted prefetches out of the ring.

**Checks before any comparison:**

1. `k=0` must reproduce plain LRU's miss ratio exactly.
2. With a fixed seed, two runs must match exactly.
3. Then the sample trace against Mithril as shipped and Mithril with `rec-trigger=each_req`, at 1% and 10%, reporting miss ratio, precision and prefetches per request.

## 5. Code findings and first baselines (Nov 16)

The fork's prefetchers work over LRU, but libCacheSim's Mithril has timestamp bugs, never reports precision, does nothing over S3-FIFO, and crashes when object size is ignored. Everything below was run on Aryan's fork (`embeddings`, commit 3f459ff) with the bundled trace `data/cloudPhysicsIO.oracleGeneral.bin` (113,872 requests, object size kept).

**Baselines on the sample trace (miss ratio):**

| Policy | Cache | No prefetch | + OBL | + PG | + Mithril |
| --- | --- | --- | --- | --- | --- |
| LRU | 1% (19 MiB) | 0.834 | 0.823 | 0.833 | 0.721 |
| LRU | 10% (193 MiB) | 0.810 | 0.799 | 0.805 | 0.697 |
| LRUForgive (defaults) | 10% | 0.808 |  |  | 0.697 |
| S3-FIFO | 10% | 0.754 |  |  | 0.754 (no effect, item 2) |

**Findings:**

1. **The fork already has prefetching.** `cache/prefetch/` (Mithril, OBL, PG) differs from upstream `develop` only in small parameter-parsing memory fixes. No merge needed.
2. **Prefetchers never see requests under S3-FIFO.** `S3FIFO_find` looks objects up in its small and main FIFO sub-caches, which have no prefetcher, so `handle_find` never fires and Mithril never records. Evictions also go through the sub-caches, so `handle_evict` is skipped. Same in `S3FIFOForgiveEmbCache.cpp`. Needs a few lines in each before the S3-FIFO phase.
3. **Object size ignored + Mithril = segfault.** Mithril sizes its tables as `block_size × cache_size × 0.1` bytes. With `--ignore-obj-size` the cache size counts objects, the budget rounds to zero shards, and the run dies with exit 139. Passing `block-size=` avoids the crash, but at 1% `block-size=4096` gives 0.838 (no gain) and `65536` gives 0.723. Decision (confirmed Nov 16): run the prefetching study with real object sizes, as the Mithril paper did.
4. **Precision is counted but never printed.** Mithril tracks prefetches and prefetch hits; `free_Mithril_prefetcher` frees them without output. One `printf` fixes it.
5. **Object ids are cut to 32 bits.** Mithril keys its hash tables with `GINT_TO_POINTER(obj_id)`, so ids above 2^31 alias. The sample trace is safe (max id 65.6M). Check each dataset's max id before running.
6. **Mithril timestamp bugs** (confirmed with a standalone test of the macros in `prefetchAlgo/Mithril.h`):
   - `GET_NTH_TS(row, n)` indexes the word with `n/5` but the slot with `n%4`, so the 4th and 8th timestamps read back as the timestamp count (4) instead of the stored value.
   - The mining loop runs `for (k = 1; k < shorter_length; k++)`, so it never checks the last pair. With R=2 and two timestamps per block, only the first pair is compared.
   - Timestamps keep 15 bits (as in the paper), so they wrap every 32,768 requests. Sorting by first timestamp uses the wrapped values, so blocks that first missed about 32,768 requests apart can be compared as neighbors.

   Net effect: with defaults, libCacheSim's Mithril links a block to roughly the next block whose first recorded miss fell within 20 requests (mod 32,768), which is looser than the paper. Open decision: report Mithril as shipped, fixed, or both.

## 6. Does a slow context make everything look similar?

Partly. On the sample trace, a slow context (ctx-speed 1e-7) lets 65% of eligible eviction candidates clear the 0.4 threshold, against 9% at the default 1e-3. (Corrected Nov 16: an earlier chat message said "almost everything" clears it, which overstated an untested inference.)

*Chart: With a slow context, 65% of eligible candidates clear the 0.4 threshold (measured Nov 16 · cachesim on Aryan's fork, data/cloudPhysicsIO.oracleGeneral.bin (113,872 requests))*

- ctx-speed 1e-5 lands within 2.1 points of 1e-7 at every threshold. On a 114K-request trace both contexts are nearly frozen (half-lives of about 140K and 14M requests).
- Bringing the slow context down to the default's 9% takes a threshold near 0.8. Tuning on real traces settled at 0.4 to 0.49.
- The miss ratio barely moves on this trace (0.831 to 0.834, LRU 0.834), so this shows how often forgiveness fires, not whether firing helps. Rates are per candidate check, and a forgiven object can be checked again at a later eviction.

**Mechanism (hypothesis).** With a frozen context, every update pulls a sketch toward the same point, so similarity to the recent buffer mostly tracks how many times an object was updated, not when. A sketch created at the 2nd access is pure noise until its 3rd. Test: split similarity by access count, then repeat on msr\_proj\_0 and a Wiki trace when the nodes are free.

**For prefetching.** A ranked top-k with a floor τ (Section 4) separates related from unrelated objects only if the context moves on the time scale of the pattern, so prefetch tuning should search faster ctx-speeds.

## 7. Forgiveness plus prefetching: expected interactions

Expectation (untested): the two mostly cover different moments and should add up, with one feedback loop that can hurt and needs a guard. They act at different times:

- **Forgiveness** keeps X at eviction time if X relates to what is happening now.
- **Prefetching** brings X back later, when activity returns to X.

**Example.** A RAG service reuses chunk D with chunks E and F every few minutes. A burst of unrelated chat requests pushes D to the LRU tail while the context is far from D, so forgiveness cannot save it. When E is requested later, the prefetcher finds D in the ghost ring next to E's sketch and brings it back. If forgiveness had kept D, the prefetcher finds it cached and skips it, so the two never fetch the same object twice.

| Interaction | Effect | Guard |
| --- | --- | --- |
| Different moments (above) | Helps: each catches misses the other cannot | None needed |
| Wrong prefetches get forgiven | Hurts: a prefetched object is related to now by construction, so at eviction forgiveness is likely to keep it even if it was never used. Bad prefetches get two passes through the cache | Make prefetched objects ineligible for forgiveness until they are actually requested |
| Competition for space | Hurts under high pressure: both add speculative objects, and each pushes the other's out | Cap prefetches per trigger (k) and forgives per eviction (5) |
| Learning from hits | Helps relative to Mithril: forgiveness turns misses into hits, which hides pairs from Mithril (it records misses), but sketches update on every request | None needed |
| Shared sketches | Cheaper and consistent, but eviction and prefetching likely want different ctx-speeds (Section 4) | Tune jointly, or keep two managers |

Test as a 2×2 once both work: {LRU, LRUForgive} × {no prefetch, TARDIS prefetch}, with and without the guard. Not urgent while LRUForgive work is closed.

## 8. Open questions and next steps

Next: send Jane the plan and her questions, create our fork, then build the LRU version of the prefetcher and test it on the sample trace while the nodes finish the CacheLib sweep.

**Questions for Jane:**

- Mithril baseline: as shipped in libCacheSim, with the timestamp bugs fixed, or both?
- Metadata plan: the paper's 5× sketch table first, then a matched 10% budget, then both charged against the cache (Section 4). Does that order work?
- Which traces: block storage only (MSR, CloudPhysics, Alibaba, Tencent Block, FIU, SYSTOR, as in the Mithril paper), or all workloads?
- Decided Nov 16, tell Jane rather than ask: real object sizes for this study (Section 5 item 3).

**Steps:**

- [ ] Create `Djninja926/libCacheSim` from `Aryan470/libCacheSim` (branch `embeddings`); point `node_setup.sh` at it
- [ ] Print Mithril's precision and prefetch counts in `free_Mithril_prefetcher`
- [ ] Write `TARDIS.cpp` as a `prefetcher_t` (Section 4, v0); register it in `create_prefetcher` and CMake
- [ ] Test on the sample trace against Mithril: miss ratio, precision, prefetches per request. Run both triggers: every request (v0) and misses only
- [ ] Add `PREFETCH` and `PREFETCH_PARAMS` settings to `node_worker.sh`
- [ ] Check max object id per block dataset (32-bit issue)
- [ ] Baselines on block traces when the nodes free up (about Nov 18): LRU × {none, OBL, PG, Mithril} at 10/1/0.1%
- [ ] Tune TARDIS prefetch (lr, ctx-speed, k, τ, G), held-out traces as before
- [ ] Later: S3-FIFO hook fix (Section 5 item 2), then the same study over S3-FIFO

## Reference

- **libCacheSim fork:** [Aryan470/libCacheSim](https://github.com/Aryan470/libCacheSim), branch `embeddings` (commit 3f459ff). Upstream: [1a1a11a/libCacheSim](https://github.com/1a1a11a/libCacheSim).
- **Prefetch code:** `libCacheSim/cache/prefetch/{Mithril,OBL,PG}.c`; interface `libCacheSim/include/libCacheSim/prefetchAlgo.h`; Mithril constants `include/libCacheSim/prefetchAlgo/Mithril.h`; hooks in `libCacheSim/cache/cache.c` (`cache_find_base`, `cache_get_base`, `cache_evict_base`).
- **Sketch code:** `LRUForgiveEmbCacheEmbeddingManager` in `libCacheSim/cache/eviction/LRUForgiveEmbCache.cpp` (K=8, D=8, defaults lr=0.2, ctx-speed=0.001, threshold=0.4, min-access=2, max-forgives=5, window=16).
- **Mithril defaults:** `lookahead-range=20, max-support=8, min-support=2, confidence=1, pf-list-size=2, rec-trigger=miss, block-size=1, max-metadata-size=0.1, cycle-time=2, mining-threshold=5120`.
- **Build (Linux):** needs `libglib2.0-dev` and `libzstd-dev`; `mkdir _build && cd _build && cmake -DCMAKE_BUILD_TYPE=Release .. && make -j cachesim`.
- **Run:** `cachesim TRACE oracleGeneral lru 0.01,0.1 --prefetch Mithril --prefetch-params "pf-list-size=2"`. Policy params with `-e "lr=0.117,ctx-speed=1e-7,threshold=0.4"`. LRUForgive prints `qualified=` and `forgives=` to stderr at exit.
- **Paper:** [Mithril, arXiv 1705.07400](https://arxiv.org/pdf/1705.07400) (also in the TARDIS project files).
