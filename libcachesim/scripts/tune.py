#!/usr/bin/env python3
"""
tune.py - hyperparameter tuning for the forgive policies, in three steps.

  python tune.py plan RESULTS.csv... --list TRACES.tsv     (your machine)
      Choose the studies, their training traces and the held-out test traces,
      and split the studies across nodes. Writes tune_plan/.
  orchestrate.py --launch --run tune --plan tune_plan      (runs `tune.py run` on every node)
  python tune.py params "results_tune/trials_*.jsonl"      (your machine)
      Turn the logged trials into tuned_params.json for the tuned sweep.

One STUDY = one (workload, forgive policy), tuned at ONE cache size (plan --pct):
1%, except 10% for Tencent Block and Alibaba Block, whose traces are mostly too
small to simulate at 1%. The chosen setting is used at every cache size: a live
system does not know what percentage of the workload its cache holds. Workloads
are common.GROUPS (a dataset outside the list is its own workload).

SEARCH. Optuna (TPE) searches the ranges in SPACE below. The defaults and one
setting that almost never forgives are always tried first.

OBJECTIVE. No training trace may lose to the policy's own baseline. Example with
three training traces: A changes by +20, +5, -1 (mean +8) and B by +4, +2, 0
(mean +2). B wins, because A makes one trace worse. A setting with a loss scores
its worst loss, so the search still knows which of two losing settings is closer
to safe; a setting without one scores its mean relative miss-ratio reduction. If
no setting is safe, forgiveness is turned off (exactly the baseline).

TRAINING TRACES. Per workload, a third of its traces, at most TRAIN_MAX; the rest
are held out. The candidates are sorted by footprint and cut into as many equal
slices as there are training traces, and one trace is drawn at random from each,
so small and large traces are trained on in proportion. A trace that appears in
several datasets of one workload (Twitter samples, block volumes in several
subfolders) counts once, as the copy with the most requests (same rule as the
analysis); the other copies are "variant" and neither train nor test.

SMALL WORKLOADS. With fewer than SMALL usable traces a split says little, so the
study trains on all of them. Those results are IN-SAMPLE: the setting was chosen
on the same traces. insample_traces.tsv lists them; report them separately and
never as held out. For an estimate on an unseen trace, use the "left out" columns
of `tune.py params`.

NEAR COPIES. Some block workloads hold many near-identical volumes. A held-out
trace in the same family (common.families) as a training trace is marked
near_copy; test_far_traces.tsv leaves those out, so held-out results can be
reported with and without them.

Plan outputs (tune_plan/):
  shard_NN.txt         one JSON study per line, one file per node
  tune_split.tsv       workload, dataset, trace, family, role (train / test /
                       variant / untuned), near_copy (1 = held-out copy of a training trace)
  apply_traces.tsv     traces to rerun with tuned parameters (every trace of a tuned workload)
  test_traces.tsv      held-out traces (judge tuning on these)
  test_far_traces.tsv  held-out traces that are not near copies
  train_traces.tsv     training traces
  insample_traces.tsv  the training traces of small workloads (tuned on all their traces)
"""
import argparse, concurrent.futures, csv, glob, json, os, random, subprocess, sys, threading, time
from collections import defaultdict

from common import (BASELINE, FORGIVE_RATE_RE, LINE_RE, POLICIES, WSS_RE,
                    families, group_of, load_trace_stats, needs_conversion, read_list)

# ---- planning choices
TRAIN_MAX = 64               # training traces per workload (a third below 192 traces)
SMALL = 8                    # fewer usable traces than this: train on all of them
MIN_TRAIN = 1                # per study
SEED = 1
PCT = "1,Tencent Block=10,Alibaba Block=10"     # cache size (%) to tune at: default, then exceptions
TRIALS = "125,Meta KV=60,Tencent Photo=40"      # settings tried per study (these two have billions of requests)

# ---- search: name -> (--eviction-params key, low, high, log scale). Integer bounds = integer search.
SPACE = {
    "lr":           ("lr",           0.01, 0.5,  True),
    "ctx_speed":    ("ctx-speed",    1e-7, 1e-2, True),    # the default 1e-3 used to be the ceiling
    "threshold":    ("threshold",    0.3,  0.95, False),
    "max_forgives": ("max-forgives", 1,    10,   False),   # objects one eviction may skip over
    "min_access":   ("min-access",   2,    8,    False),   # requests before an object can be forgiven
}
DEFAULTS = {"lr": 0.2, "ctx_speed": 0.001, "threshold": 0.4, "max_forgives": 5, "min_access": 2}
NEAR_OFF = {"lr": 0.2, "ctx_speed": 1e-2, "threshold": 0.95, "max_forgives": 1, "min_access": 8}
OFF = "threshold=2"          # similarity is at most 1: never forgives, exactly the baseline
MAX_LOSS = 0.0               # largest loss (%) allowed on any training trace
COLUMNS = ["study_id", "dataset", "datasets", "cache_pct", "policy", "baseline", "n_train",
           "n_trials", "n_complete", "default_mean", "default_worst", "best_mean", "best_worst",
           "best_params", "default_forgive_rate", "best_forgive_rate", "train_traces",
           "status", "seconds"]


def score(per, max_loss=MAX_LOSS):
    """Objective for one setting: per = change (%) on each training trace. Any
    setting within max_loss beats any setting that is not."""
    return sum(per) / len(per) if min(per) >= -max_loss else min(per)


def with_exceptions(text):
    """'1,Tencent Block=10' -> a function of the workload: '10' for Tencent Block, else '1'."""
    default, *rest = text.split(",")
    table = dict(e.rsplit("=", 1) for e in rest)
    return (lambda wl: table.get(wl, default)), set(table)


# ============================================================================ plan

def plan(args):
    rng = random.Random(SEED)
    policies = args.policies.split(",")
    if not set(policies) <= set(POLICIES):
        sys.exit(f"--policies must be from {', '.join(POLICIES)}")
    only = {w.strip() for w in args.workloads.split(",")} if args.workloads else None
    pct_of, named = with_exceptions(args.pct)
    trials_of, named_trials = with_exceptions(args.trials)
    ok = set()                 # (ds, trace, policy, cache_pct) with a real forgive result
    requests, stats = {}, {}
    for path in args.csv:
        stats.update(load_trace_stats(path))
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                m = r.get("miss") or ""
                if not m or m.startswith("NA") or r.get("dataset") == "dataset":
                    continue
                key = (r["dataset"], r["trace"])
                try:
                    requests[key] = int(r["requests"])
                except (TypeError, ValueError):
                    pass
                if r["policy"] in policies:
                    ok.add((r["dataset"], r["trace"], r["policy"], r["cache_pct"]))

    # workload -> trace name -> (dataset, url): one copy per name (most requests)
    by_wl, variants, datasets = defaultdict(dict), defaultdict(list), defaultdict(set)
    for ds, name, url in read_list(args.list):
        wl = group_of(ds, name) or ds
        datasets[wl].add(ds)
        cur = by_wl[wl].get(name)
        if cur is not None and requests.get((ds, name), 0) <= requests.get((cur[0], name), 0):
            variants[wl].append((ds, name, url))
            continue
        if cur is not None:
            variants[wl].append((cur[0], name, cur[1]))
        by_wl[wl][name] = (ds, url)

    # families within each workload, for the near-copy check
    fam = families({(wl, f"{ds}/{n}"): stats[(ds, n)]
                    for wl, tr in by_wl.items() for n, (ds, _) in tr.items() if (ds, n) in stats})

    unknown = ((only or set()) | named | named_trials) - set(by_wl)
    if unknown:
        sys.exit(f"unknown workloads {sorted(unknown)}; choose from {sorted(by_wl)}")

    studies, split_rows = [], []
    apply_rows, test_rows, far_rows, train_rows, insample_rows = [], [], [], [], []
    print(f"{'workload':>24} | {'size':>5} | {'traces':>6} {'train':>5} {'test':>5} {'near':>5} | training footprint min / median / max")

    for wl in sorted(by_wl, key=lambda w: -len(by_wl[w])):
        traces = sorted(by_wl[wl].items())
        pct = pct_of(wl)
        fam_of = {n: fam.get((wl, f"{ds}/{n}"), f"{wl}#solo:{ds}/{n}") for n, (ds, _) in traces}

        def footprint(n):
            return stats.get((by_wl[wl][n][0], n), {}).get("footprint", 0)

        def write_untuned(why):
            for n, (ds, _) in traces:
                split_rows.append((wl, ds, n, fam_of[n], "untuned", ""))
            for ds, n, _ in variants[wl]:
                split_rows.append((wl, ds, n, "", "untuned", ""))
            print(f"{wl:>24} | {'-':>5} | {len(traces):>6} {'-':>5} {'-':>5} {'-':>5} | not tuned ({why})")

        if only and wl not in only:
            write_untuned("not in --workloads")
            continue
        pool = [n for n, (ds, _) in traces if all((ds, n, p, pct) in ok for p in policies)]
        small = len(pool) < SMALL
        k = len(pool) if small else min(TRAIN_MAX, round(len(pool) / 3))
        if k < MIN_TRAIN:
            write_untuned(f"{len(pool)} traces with results at {pct}%")
            continue
        pool.sort(key=lambda n: (footprint(n), n))
        cuts = [i * len(pool) // k for i in range(k + 1)]
        train = {rng.choice(pool[a:b]) for a, b in zip(cuts, cuts[1:])}     # one per footprint slice
        train_fams = {fam_of[n] for n in train}
        role = {n: "train" if n in train else "test" for n, _ in traces}
        near = {n: role[n] == "test" and fam_of[n] in train_fams for n, _ in traces}

        for p in policies:
            studies.append({
                "id": f"{wl}|{pct}|{p}", "dataset": wl, "datasets": sorted(datasets[wl]),
                "pct": pct, "frac": float(pct) / 100.0,
                "policy": p, "baseline": BASELINE[p], "trials": int(trials_of(wl)),
                "seed": rng.randrange(1 << 30), "n_test": len(pool) - k,
                "train": [{"name": n, "dataset": by_wl[wl][n][0], "url": by_wl[wl][n][1],
                           "requests": requests.get((by_wl[wl][n][0], n), 0)} for n in sorted(train)],
            })

        n_test = sum(1 for v in role.values() if v == "test")
        n_near = sum(near.values())
        fps = sorted(footprint(n) for n in train)
        print(f"{wl:>24} | {pct + '%':>5} | {len(traces):>6} {len(train):>5} {n_test:>5} {n_near:>5} | "
              + " / ".join(f"{x:,.0f}" for x in (fps[0], fps[len(fps) // 2], fps[-1]))
              + ("  (in-sample: tuned on all usable traces)" if small else ""))
        for n, (ds, u) in traces:
            split_rows.append((wl, ds, n, fam_of[n], role[n], "1" if near[n] else ""))
            apply_rows.append((ds, u))
            if role[n] == "test":
                test_rows.append((ds, u))
                if not near[n]:
                    far_rows.append((ds, u))
            else:
                train_rows.append((ds, u))
                if small:
                    insample_rows.append((ds, u))
        for ds, n, u in variants[wl]:
            split_rows.append((wl, ds, n, "", "variant", ""))
            apply_rows.append((ds, u))

    if not studies:
        sys.exit("no studies could be planned (does the CSV have results at --pct?)")

    # balance studies across nodes by estimated cost (longest first)
    for s in studies:
        s["cost"] = s["trials"] * sum(t["requests"] for t in s["train"])
    studies.sort(key=lambda s: -s["cost"])
    bins, load = [[] for _ in range(args.nodes)], [0] * args.nodes
    for s in studies:
        i = load.index(min(load))
        bins[i].append(s)
        load[i] += s["cost"]

    os.makedirs(args.outdir, exist_ok=True)
    for i, b in enumerate(bins):
        with open(os.path.join(args.outdir, f"shard_{i:02d}.txt"), "w", encoding="utf-8", newline="\n") as f:
            for s in b:
                f.write(json.dumps(s) + "\n")
    for name, rows in (("tune_split.tsv", split_rows), ("apply_traces.tsv", apply_rows),
                       ("test_traces.tsv", test_rows), ("test_far_traces.tsv", far_rows),
                       ("train_traces.tsv", train_rows), ("insample_traces.tsv", insample_rows)):
        with open(os.path.join(args.outdir, name), "w", encoding="utf-8", newline="\n") as f:
            for r in rows:
                f.write("\t".join(r) + "\n")

    print(f"\n{len(studies)} studies over {args.nodes} nodes; est. cost per node "
          f"(trials x training requests): " + ", ".join(f"{l / 1e9:.1f}G" for l in load))
    print(f"tuned rerun: {len(apply_rows)} traces  |  held-out test: {len(test_rows)} "
          f"({len(far_rows)} not near copies)  |  train: {len(train_rows)} "
          f"({len(insample_rows)} in-sample)")
    print(f"wrote {args.outdir}/")


# ============================================================================ run (on a node)

def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def params_str(p):
    return ",".join(f"{SPACE[k][0]}={p[k]:.6g}" for k in SPACE)


# MEMORY. A trial runs up to TUNE_PAR_TRIALS x TUNE_PAR_TRACES simulations at
# once, and with no request cap some training traces are huge (a 10% sketch
# table for a 500M-object trace is ~130 GB). Each forgive run reserves its
# estimated memory from a node-wide budget (TUNE_MEM_FRACTION of RAM, 0.8;
# use about 0.6 when a sweep runs on the same node) and waits until it fits;
# a run larger than the whole budget runs alone.
EMB_ENTRY_BYTES = 520        # per sketch-table entry
OBJ_BYTES = 100              # per unique object: the access counter (never freed) + cache metadata


def mem_total():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 1 << 50


class MemBudget:
    """Bytes reserved first come, first served (a big run is never starved)."""
    def __init__(self, total):
        self.total = self.free = total
        self.cv = threading.Condition()
        self.next_ticket = self.serving = 0

    def acquire(self, n):
        n = min(n, self.total)
        with self.cv:
            me = self.next_ticket
            self.next_ticket += 1
            self.cv.wait_for(lambda: self.serving == me and self.free >= n)
            self.free -= n
            self.serving += 1
            self.cv.notify_all()
        return n

    def release(self, n):
        with self.cv:
            self.free += n
            self.cv.notify_all()


class Runner:
    def __init__(self, cachesim, work, timeout, ignore_size=False):
        self.cachesim, self.work, self.timeout = cachesim, work, timeout
        self.ignore_size = ignore_size      # IGNORE_OBJ_SIZE=1: sizes are in objects
        self.budget = MemBudget(int(float(os.environ.get("TUNE_MEM_FRACTION", 0.8)) * mem_total()))
        self._n = 0
        self._lock = threading.Lock()

    def _tmp(self):
        with self._lock:
            self._n += 1
            return os.path.join(self.work, f".tune_out.{os.getpid()}.{self._n}")

    def run(self, trace, algo, size, eparams=None, mem=0):
        """(miss, forgive_rate or None, wss (obj, byte) or None) for one cell.
        mem: estimated bytes this run needs (waits for room in the budget)."""
        held = self.budget.acquire(mem)
        try:
            return self._run(trace, algo, size, eparams)
        finally:
            self.budget.release(held)

    def _run(self, trace, algo, size, eparams):
        out = self._tmp()
        cmd = [self.cachesim, trace, "oracleGeneral", algo, str(size), "--num-thread", "1", "--output", out]
        if eparams:
            cmd += ["--eviction-params", eparams]
        if self.ignore_size:
            cmd += ["--ignore-obj-size", "1"]
        try:
            pr = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout, errors="replace")
        finally:
            try:
                os.remove(out)
            except OSError:
                pass
        miss = None
        for line in pr.stdout.splitlines():
            m = LINE_RE.match(line.strip())
            if m:
                miss = float(m.group("miss"))
        if miss is None:
            tail = " | ".join(pr.stderr.strip().splitlines()[-2:])
            raise RuntimeError(f"cachesim rc={pr.returncode} no result for {os.path.basename(trace)} "
                               f"{algo}: {tail}")
        fr = [float(x) for x in FORGIVE_RATE_RE.findall(pr.stderr)]
        wss = None
        for w in WSS_RE.finditer(pr.stderr):
            wss = (int(w.group(3)), int(w.group(4)))
        return miss, (fr[-1] if fr else None), wss


def local_name(dataset, t):
    """oracleGeneral traces stay .zst (cachesim reads them directly); Wikimedia
    TSVs are converted once and kept as plain oracleGeneral."""
    if needs_conversion(t["url"]):
        return f"{dataset}__{t['name']}.oracleGeneral"
    return f"{dataset}__{t['name']}.oracleGeneral.zst"


def download(url, dest):
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest
    tmp = dest + ".part"
    try:
        r = subprocess.run(["wget", "-q", "-O", tmp, url])
        if r.returncode != 0 or not os.path.getsize(tmp):
            raise RuntimeError(f"download failed: {url}")
        if needs_conversion(url):
            worker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "node_worker.sh")
            c = subprocess.run(["bash", worker, "--convert", tmp, dest], capture_output=True, text=True)
            if c.returncode != 0 or not os.path.exists(dest):
                raise RuntimeError(f"conversion failed: {url}: {c.stderr.strip()[-200:]}")
        else:
            os.replace(tmp, dest)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return dest


def run_study(st, runner, cache_dir, base_cache, cfg, trials_log):
    t0 = time.time()
    frac, algo, base = st["frac"], st["policy"], st["baseline"]
    datasets = ";".join(st.get("datasets") or [st["dataset"]])
    row = {"study_id": st["id"], "dataset": st["dataset"], "datasets": datasets, "cache_pct": st["pct"],
           "policy": algo, "baseline": base, "n_trials": 0, "n_complete": 0,
           "default_mean": "", "default_worst": "", "best_mean": "", "best_worst": "", "best_params": "",
           "default_forgive_rate": "", "best_forgive_rate": "", "status": "", "seconds": ""}

    # training traces: download + baseline (+ working set) once each
    train = []
    for t in st["train"]:
        ds = t.get("dataset", st["dataset"])
        path = os.path.join(cache_dir, local_name(ds, t))
        try:
            download(t["url"], path)
            key = f"{ds}|{t['name']}|{frac}|{base}|{'obj' if runner.ignore_size else 'byte'}"
            if key not in base_cache:
                # fractional size (needs a '.', or cachesim reads it as bytes)
                bm, _, wss = runner.run(path, base, f"{frac:.10f}".rstrip("0"))
                if not wss:
                    raise RuntimeError("no working-set line")
                base_cache[key] = {"miss": bm, "wss_obj": wss[0], "wss_byte": wss[1]}
            b = base_cache[key]
        except Exception as e:
            log(f"  [{st['id']}] drop {t['name']}: {e}")
            continue
        cap_objs = int(frac * b["wss_obj"])
        if cap_objs < cfg["min_cache_objs"]:
            log(f"  [{st['id']}] drop {t['name']}: cache holds ~{cap_objs} objects < {cfg['min_cache_objs']}")
            continue
        cap = max(1, int(cfg["emb_mult"] * frac * b["wss_obj"]))
        train.append({"name": t["name"], "path": path, "base": b["miss"],
                      "size": max(1, int(b["wss_byte"] * frac)), "cap": cap,
                      "mem": cap * EMB_ENTRY_BYTES + b["wss_obj"] * OBJ_BYTES})
    row["n_train"] = len(train)
    row["train_traces"] = ";".join(t["name"] for t in train)
    if len(train) < MIN_TRAIN:
        row["status"] = "SKIPPED_TOO_FEW_TRACES"
        row["seconds"] = f"{time.time() - t0:.0f}"
        return row
    log(f"[{st['id']}] {len(train)} training traces, {st['trials']} trials, "
        f"{cfg['par_trials']}x{cfg['par_traces']} parallel")

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=cfg["par_trials"] * cfg["par_traces"])

    def evaluate(p):
        ep = params_str(p)
        futs = [pool.submit(runner.run, t["path"], algo, t["size"],
                            f"{ep},max-emb-entries={t['cap']}", t["mem"]) for t in train]
        per, rates = [], []
        for t, f in zip(train, futs):
            miss, fr, _ = f.result()
            per.append((t["base"] - miss) / t["base"] * 100 if t["base"] > 0 else 0.0)
            if fr is not None:
                rates.append(fr)
        return per, (sum(rates) / len(rates) if rates else None)

    import optuna

    def objective(trial):
        p = {k: (trial.suggest_int(k, lo, hi) if isinstance(lo, int)
                 else trial.suggest_float(k, lo, hi, log=lg))
             for k, (_, lo, hi, lg) in SPACE.items()}
        per, fr = evaluate(p)
        trial.set_user_attr("per_trace", per)
        trial.set_user_attr("forgive_rate", fr)
        return score(per)

    optuna.logging.set_verbosity(optuna.logging.WARNING)
    study = optuna.create_study(direction="maximize",
                                sampler=optuna.samplers.TPESampler(seed=st.get("seed", 1)))
    study.enqueue_trial(DEFAULTS)
    study.enqueue_trial(NEAR_OFF)
    study.optimize(objective, n_trials=st["trials"], n_jobs=cfg["par_trials"],
                   catch=(RuntimeError, subprocess.TimeoutExpired))
    pool.shutdown(wait=True)

    complete = [t for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE]
    row["n_trials"], row["n_complete"] = len(study.trials), len(complete)
    with open(trials_log, "a", encoding="utf-8") as f:
        for t in study.trials:
            f.write(json.dumps({"study_id": st["id"], "datasets": datasets.split(";"), "policy": algo,
                                "train": [x["name"] for x in train], "number": t.number, "state": t.state.name,
                                "params": t.params, "value": t.value,
                                "forgive_rate": t.user_attrs.get("forgive_rate"),
                                "per_trace": t.user_attrs.get("per_trace")}) + "\n")
    if not complete:
        row["status"] = "FAILED_ALL_TRIALS"
        row["seconds"] = f"{time.time() - t0:.0f}"
        return row

    dflt = next((t for t in complete if t.params == DEFAULTS), None)
    best = study.best_trial
    for name, t in (("default", dflt), ("best", best)):
        if t is not None:
            per, fr = t.user_attrs["per_trace"], t.user_attrs["forgive_rate"]
            row[f"{name}_mean"], row[f"{name}_worst"] = f"{sum(per) / len(per):.6f}", f"{min(per):.6f}"
            row[f"{name}_forgive_rate"] = "" if fr is None else f"{fr:.4f}"
    row["best_params"] = params_str(best.params).replace(",", ";")
    row["status"] = "OK" if float(row["best_worst"]) >= -MAX_LOSS else "NO_SAFE_TRIAL"
    row["seconds"] = f"{time.time() - t0:.0f}"
    log(f"[{st['id']}] {row['status']}: default mean {row['default_mean'] or '?'} worst {row['default_worst'] or '?'}, "
        f"best mean {row['best_mean']} worst {row['best_worst']} ({row['best_params']})  {row['seconds']}s")
    return row


def run(args):
    cfg = {"emb_mult": float(os.environ.get("EMB_MULT", 5)),
           "min_cache_objs": int(os.environ.get("MIN_CACHE_OBJS", 1000)),
           "par_trials": int(os.environ.get("TUNE_PAR_TRIALS", 4)),
           "par_traces": int(os.environ.get("TUNE_PAR_TRACES", 4))}
    timeout = int(os.environ.get("CELL_TIMEOUT", 7200))
    log(f"parallel: {cfg['par_trials']} trials x {cfg['par_traces']} traces")

    os.makedirs(args.work, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    cache_dir = os.path.join(args.work, "traces")
    os.makedirs(cache_dir, exist_ok=True)
    trials_log = args.out + ".trials.jsonl"
    base_path = os.path.join(args.work, "baseline_cache.json")
    base_cache = {}
    if os.path.exists(base_path):
        with open(base_path) as f:
            base_cache = json.load(f)

    with open(args.shard, encoding="utf-8") as f:
        studies = [json.loads(l) for l in f if l.strip()]
    finished = set()
    if os.path.exists(args.out):
        with open(args.out, encoding="utf-8", newline="") as f:
            finished = {r["study_id"] for r in csv.DictReader(f)}
    ignore = os.environ.get("IGNORE_OBJ_SIZE", "0") == "1"
    runner = Runner(args.cachesim, args.work, timeout, ignore)
    log("object sizes " + ("ignored: sizes are fractions of unique objects" if ignore
                           else "kept: sizes are fractions of the working set in bytes"))
    log(f"{len(studies)} studies in shard, {len(finished & {s['id'] for s in studies})} already done")

    for i, st in enumerate(studies):
        if st["id"] in finished:
            log(f"SKIP {st['id']} (done)")
            continue
        try:
            row = run_study(st, runner, cache_dir, base_cache, cfg, trials_log)
        except Exception as e:                      # never let one study kill the shard
            log(f"[{st['id']}] ERROR {e}")
            row = {"study_id": st["id"], "dataset": st["dataset"],
                   "datasets": ";".join(st.get("datasets") or [st["dataset"]]), "cache_pct": st["pct"],
                   "policy": st["policy"], "baseline": st["baseline"], "status": f"ERROR {e}"[:200]}
        new = not os.path.exists(args.out)
        with open(args.out, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            if new:
                w.writeheader()
            w.writerow(row)
        with open(base_path, "w") as f:
            json.dump(base_cache, f)
        # free disk: drop traces no later study in this shard needs
        needed = {local_name(t.get("dataset", s["dataset"]), t) for s in studies[i + 1:] for t in s["train"]}
        for fn in os.listdir(cache_dir):
            if fn not in needed:
                try:
                    os.remove(os.path.join(cache_dir, fn))
                except OSError:
                    pass
    log(f"ALL DONE -> {args.out}")


# ============================================================================ params

def choose(trials, max_loss, skip=None):
    """The trial with the highest mean among those within max_loss on every trace,
    or None (forgiveness off) if none of them gains anything. skip: leave this
    training trace out of the choice."""
    best, best_score = None, 0.0
    for t in trials:
        per = [x for i, x in enumerate(t["per_trace"]) if i != skip]
        if min(per) >= -max_loss and score(per, max_loss) > best_score:
            best, best_score = t, score(per, max_loss)
    return best


def params(args):
    """One setting per (workload, policy), chosen from the logged trials, and a
    readable summary. --ctx-min, --ctx-max and --max-loss choose again under other
    limits without simulating anything. "left out" chooses without one training
    trace and scores that trace, for each in turn: a preview of held-out traces.
    A wider range always looks at least as good on the training mean, so compare
    ranges on the left-out columns."""
    studies = defaultdict(list)
    files = sorted(f for a in args.trials for f in glob.glob(a))
    if not files:
        sys.exit(f"no files match {args.trials}")
    for path in files:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                t = json.loads(line)
                if "datasets" not in t:
                    sys.exit(f"{path} is from an older tune.py (no dataset names); see the git history")
                if t["state"] == "COMPLETE" and args.ctx_min <= t["params"]["ctx_speed"] <= args.ctx_max:
                    studies[t["study_id"]].append(t)

    table = {}
    print(f"{'study':>36} | {'train':>5} | {'default':>7} {'worst':>7} | {'chosen':>7} {'worst':>7} {'forgive':>7} | "
          f"{'left out: mean':>14} {'worst':>7} {'losing':>6} | params")
    for sid, trials in sorted(studies.items()):
        n = len(trials[0]["per_trace"])
        best = choose(trials, args.max_loss)
        ep = params_str(best["params"]) if best else OFF
        for ds in trials[0]["datasets"]:        # the setting applies to every dataset and cache size
            key = f"{ds}|*|{trials[0]['policy']}"
            if key in table:
                print(f"note: {ds} is in two workloads; its traces get the setting of {sid}")
            table[key] = ep
        mw = lambda per: f"{sum(per) / len(per):>+7.2f} {min(per):>+7.2f}"
        dflt = next((t for t in trials if t["params"] == DEFAULTS), None)
        left = ""
        if n > 1:
            picks = [choose(trials, args.max_loss, skip=i) for i in range(n)]
            out = [t["per_trace"][i] if t else 0.0 for i, t in enumerate(picks)]
            left = f"{sum(out) / n:>+14.2f} {min(out):>+7.2f} {sum(x < 0 for x in out):>6}"
        fr = best["forgive_rate"] if best else 0.0
        print(f"{sid:>36} | {n:>5} | {mw(dflt['per_trace']) if dflt else '':>15} | "
              f"{mw(best['per_trace']) if best else mw([0.0])} {'' if fr is None else f'{fr:.1f}%':>7} | {left:>29} | "
              f"{ep}{'' if best else '  <- no safe setting gains: forgiveness off'}")

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(table, fh, indent=1, sort_keys=True)
    print(f"\n{len(table)} entries (dataset|*|policy, used at every cache size) -> {args.out}")
    print("values are relative miss-ratio reductions (%) on TRAINING traces; "
          "judge tuning on held-out traces with analyze.py --tuned ... --only test_traces.tsv")


# ============================================================================ main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="choose studies and split them across nodes")
    p.add_argument("csv", nargs="+", help="sweep results (default parameters)")
    p.add_argument("--list", required=True, help="trace list the sweep ran on")
    p.add_argument("--nodes", type=int, default=8)
    p.add_argument("--trials", default=TRIALS,
                   help=f"settings tried per study, then workload exceptions (default '{TRIALS}')")
    p.add_argument("--outdir", default="tune_plan")
    p.add_argument("--pct", default=PCT, help=f"cache size to tune at, %% of the working set, then "
                   f"workload exceptions (default '{PCT}')")
    p.add_argument("--policies", default="lruforgiveembcache", help="comma-separated (default LRUForgive only)")
    p.add_argument("--workloads", help='tune only these, comma-separated, e.g. "Tencent Block,Alibaba Block"')

    r = sub.add_parser("run", help="run a shard of studies (on a node; started by node_worker.sh)")
    r.add_argument("--shard", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--work", default=os.environ.get("WORK", "/mydata/tune_work"))
    r.add_argument("--cachesim", required=True)

    q = sub.add_parser("params", help="logged trials -> tuned_params.json")
    q.add_argument("trials", nargs="+", help="trials_*.jsonl files (quoted wildcards work)")
    q.add_argument("--out", default="tuned_params.json")
    q.add_argument("--ctx-min", type=float, default=0.0, help="ignore trials with a slower context")
    q.add_argument("--ctx-max", type=float, default=1.0, help="ignore trials with a faster context")
    q.add_argument("--max-loss", type=float, default=MAX_LOSS,
                   help="largest loss (%%) allowed on any training trace (default 0)")

    args = ap.parse_args()
    {"plan": plan, "run": run, "params": params}[args.cmd](args)


if __name__ == "__main__":
    main()
