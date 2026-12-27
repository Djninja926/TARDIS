# TARDIS (LDOS lab, UT Austin)

Research on TARDIS, a temporal relationship sketch for online systems control, applied to cache eviction
(LRUForgive, S3FIFOForgive) and next to prefetching. Owner: Apia Okorafor. Collaborator: Jane Chen (PhD student).

## Start here

`doc/` is local to Apia's laptop: it is in `.gitignore` and never pushed.

1. Read `doc/negative_traces.md`: current state of the top-priority work, results, node runbook, next steps.
2. Read `doc/TARDIS for Prefetching.md` (export of the working Claude Doc; the "Top priority: negative traces"
   section at its top is the same story with full tables).
3. `doc/MultithreadedLRUForgive.md` and `doc/reproduce.md` are older background.

## Current priority

Eliminate negative traces: cells where LRUForgive or S3FIFOForgive has more misses than plain LRU or S3-FIFO.
"We would rather have some traces show zero but we CANNOT have things being negative."

Design constraint (Dec 8): the deployed policy must be fixed and trace-independent. No online checks, no shadow
caches, no per-object guard, no setting computed from trace statistics (for example miss ratio). Offline choices
(tuning range, tuning objective, training set) and structural policy changes are allowed. Settings derived
from cache capacity (for example context speed = k / cache objects) are also ruled out (Apia, Dec 19),
and so are separate params per cache percentage: one setting per workload for every cache size.

Prefetching vs Mithril, the S3FIFOForgive redesign and CacheLib results are deferred behind this.

## Repos and machines

- This repo (Djninja926/tardis): sweep, tuning and analysis scripts in `libcachesim/scripts/`
  (`node_worker.sh`, `node_setup.sh`, `orchestrate.py`, `tune.py`, `analyze.py`, `common.py`),
  results in `libcachesim/result/` (`by_objects/` is current, `by_bytes/` is October), work in progress in
  `libcachesim/runs/` (not in git; `orchestrate.py --collect` writes there), CacheLib scripts in `cachelib/`.
- libCacheSim fork: Djninja926/libCacheSim (and Aryan470/libCacheSim), branch `embeddings`, commit 3b03032
  (Djninja926 only; Aryan470 is at 3f459ff).
  Policies live in `libCacheSim/cache/eviction/LRUForgiveEmbCache.cpp` and `S3FIFOForgiveEmbCache.cpp`.
  Cloned on the laptop next to this repo (`LDOS\libCacheSim`); nodes pull it from git.
  ForgiveDiag is in the fork (`diag=1`).
- Experiments run on CloudLab (8 nodes reserved from Dec 21, 2026), driven by `orchestrate.py`, which clones this
  repo to `/mydata/tardis/scripts-repo` and builds the fork in `/mydata/cachesim` (binary
  `/mydata/cachesim/_build/bin/cachesim`). Only pushed changes reach the nodes. Study dir:
  `/mydata/study`. Run long jobs inside tmux.
- CacheLib is Meta's production caching engine, not a simulator.

## How Apia wants to work

- Never use em dashes, in anything.
- Lead explanations with concrete worked examples.
- Report null and negative results plainly.
- Local shell commands are Windows cmd. Node commands are Linux bash.
- Research code: no new script files. Use one-liners, pasteable shell blocks, or edit existing files.
- Code changes: give the full modified file plus pasteable snippets (find this, add after). Not patches.
- Do not commit or push unless asked.
- Updates to Jane are results only, one readable paragraph, run through the humanizer skill if available.
