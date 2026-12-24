#!/usr/bin/env python3
"""Budget ledger & live cost-quote guard for paid Modal jobs (stdlib only; talks to Modal only via `modal` CLI).

Pattern (references/budget-guard.md): quote from live `modal billing rates --json` (including additive CPU + RAM
under Modal's max(request, actual) billing), reserve worst-case BEFORE dispatch, hold until the completed-hour
per-app bill, then release against that bill. A refusal costs $0. Nothing clears a reservation on elapsed time alone.

  python3 scripts/ledger.py quote      --gpu H100 --cpu 2 --memory-gib 24 --work-s 600 --timeout-s 900
  python3 scripts/ledger.py init       --ledger runs/ledger_s1.json --cap 10 --workspace-left 25 [--previous L0]
  python3 scripts/ledger.py reserve    --ledger L --job train_01 --gpu H100 --cpu 2 --memory-gib 24 --timeout-s 900
  python3 scripts/ledger.py reserve    --ledger L --job train_01 --usd 1.90          # manual fallback (no hw guard)
  python3 scripts/ledger.py dispatched --ledger L --job train_01 --app-id ap-XXXX
  python3 scripts/ledger.py complete   --ledger L --job train_01 [--failed "why"]
  python3 scripts/ledger.py reconcile  --ledger L --job train_01                     # after last touched hour (~HH:04)
  python3 scripts/ledger.py status     --ledger L
  python3 scripts/ledger.py close      --ledger L --reason "why"

Checks at reserve (all must hold):
  hardware:  when --gpu/--cpu/--memory-gib/--timeout-s are passed, manual --usd must be >= computed worst-case reserve
  session:   spent + held + R <= cap                      spent = max(compute_delta, sum(reconciled bills))
  workspace: meter_high + carried + held + R + buffer <= workspace_cap
Env: MODAL (CLI path, default "modal").
"""
import argparse
import contextlib
import fcntl
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

MODAL = os.environ.get('MODAL', 'modal')
HOUR = timedelta(hours=1)

# Canonical fallback snapshot from `modal billing rates --json` (verified 2026-12-23, client 1.7.1).
# Used ONLY if --offline is passed; live `quote` / `reserve` always calls `modal billing rates --json`.
FALLBACK_RATES = {
    'cpu_hour_cost': 0.04730,
    'cpu_hour_cost_sandbox': 0.14190,
    'mem_gib_hour_cost': 0.00800,
    'mem_gib_hour_cost_sandbox': 0.02400,
    'gpu_hour_cost_t4': 0.54000,
    'gpu_hour_cost_l4': 0.74000,
    'gpu_hour_cost_a10g': 0.99000,
    'gpu_hour_cost_l40s': 1.99000,
    'gpu_hour_cost_a100_40gb': 2.19000,
    'gpu_hour_cost_a100_80gb': 2.69000,
    'gpu_hour_cost_rtx6000': 3.39000,
    'gpu_hour_cost_h100': 4.29000,
    'gpu_hour_cost_h200': 4.99000,
    'gpu_hour_cost_b200': 7.49000,
    'gpu_hour_cost_b300': 8.99000,
}

GPU_ALIASES = {
    't4': 'gpu_hour_cost_t4',
    'l4': 'gpu_hour_cost_l4',
    'a10g': 'gpu_hour_cost_a10g',
    'l40s': 'gpu_hour_cost_l40s',
    'a100': 'gpu_hour_cost_a100_40gb',
    'a100-40gb': 'gpu_hour_cost_a100_40gb',
    'a100_40gb': 'gpu_hour_cost_a100_40gb',
    'a100-80gb': 'gpu_hour_cost_a100_80gb',
    'a100_80gb': 'gpu_hour_cost_a100_80gb',
    'rtx6000': 'gpu_hour_cost_rtx6000',
    'rtx-pro-6000': 'gpu_hour_cost_rtx6000',
    'h100': 'gpu_hour_cost_h100',
    'h100!': 'gpu_hour_cost_h100',
    'h200': 'gpu_hour_cost_h200',
    'b200': 'gpu_hour_cost_b200',
    'b300': 'gpu_hour_cost_b300',
}


def now():
    return datetime.now(timezone.utc)


def modal_json(*args):
    return json.loads(subprocess.check_output([MODAL, *args], text=True, timeout=120))


def billing_snapshot():
    """Return (metered_gross, compute_ephemeral_or_None, billed_or_None) from `modal billing summary --json`."""
    raw = modal_json('billing', 'summary', '--json')
    gross = float(raw['metered_cost'])
    brk = raw.get('metered_cost_breakdown') or {}
    ephem = float(brk['ephemeral_apps']) if 'ephemeral_apps' in brk else None
    billed = float(raw['billed_cost']) if 'billed_cost' in raw else None
    return gross, ephem, billed


def fetch_rates(offline=False):
    if offline:
        return dict(FALLBACK_RATES), 'fallback-2026-12-23'
    raw = modal_json('billing', 'rates', '--json')
    parsed = {}
    for k, v in raw.items():
        try:
            parsed[k] = float(v)
        except (TypeError, ValueError):
            pass
    if 'cpu_hour_cost' not in parsed or 'mem_gib_hour_cost' not in parsed:
        sys.exit('modal billing rates --json missing cpu_hour_cost / mem_gib_hour_cost')
    return parsed, 'live'


def parse_gpu_spec(spec):
    """Parse GPU spec like 'H100', 'H100:2', 'A100-80GB:4', 'none', '' -> (rate_key_or_None, count)."""
    if not spec:
        return None, 0
    s = spec.strip().lower()
    if s in ('none', 'cpu', '0'):
        return None, 0
    count = 1
    if ':' in s:
        base, cnt_s = s.rsplit(':', 1)
        try:
            count = int(cnt_s)
        except ValueError:
            sys.exit(f'invalid GPU count in spec {spec!r} (expected e.g. H100:2)')
        if count <= 0:
            sys.exit(f'GPU count must be >= 1 in spec {spec!r}')
        s = base
    key = GPU_ALIASES.get(s)
    if not key:
        norm = re.sub(r'[^a-z0-9]+', '_', s).strip('_')
        key = f'gpu_hour_cost_{norm}'
    return key, count


def compute_quote(rates, rate_source, gpu, cpu, memory_gib, timeout_s, work_s=None, cpu_burst=None,
                  startup_s=90.0, overhead_s=152.0, containers=1, sandbox=False, safety_factor=1.10):
    """Exact additive Modal cost model under max(request, actual) CPU/RAM billing.

    overhead_s default = 120s schedule allowance + 30s kill overshoot + 2s scaledown_window = 152s.
    """
    if cpu < 0 or memory_gib < 0 or timeout_s <= 0 or containers <= 0 or safety_factor < 1.0:
        sys.exit('invalid quote parameters (require cpu>=0, memory_gib>=0, timeout_s>0, containers>=1, safety>=1.0)')
    gpu_key, gpu_count = parse_gpu_spec(gpu)
    gpu_hr = 0.0
    if gpu_key:
        if gpu_key not in rates:
            sys.exit(f'unknown GPU class {gpu!r} (key {gpu_key!r} not in modal billing rates)')
        gpu_hr = gpu_count * rates[gpu_key]

    eff_cpu = max(float(cpu), float(cpu_burst) if cpu_burst is not None else 0.0, 0.125)
    eff_mem = max(float(memory_gib), 0.125)
    cpu_rate = rates['cpu_hour_cost_sandbox' if sandbox else 'cpu_hour_cost']
    mem_rate = rates['mem_gib_hour_cost_sandbox' if sandbox else 'mem_gib_hour_cost']

    cpu_hr = eff_cpu * cpu_rate
    mem_hr = eff_mem * mem_rate
    total_hr = gpu_hr + cpu_hr + mem_hr
    rate_s = total_hr / 3600.0

    worst_s = float(timeout_s) + float(startup_s) + float(overhead_s)
    raw_reserve = containers * worst_s * rate_s * float(safety_factor)
    reserve_usd = math.ceil(raw_reserve * 100.0) / 100.0  # round UP to nearest cent

    exp_work = float(work_s) if work_s is not None else float(timeout_s) * 0.75
    expected_usd = round(containers * (exp_work + float(startup_s)) * rate_s, 4)
    surcharge_pct = round(100.0 * (cpu_hr + mem_hr) / gpu_hr, 1) if gpu_hr > 0 else 100.0

    return {
        'rate_source': rate_source,
        'gpu': gpu or 'none',
        'gpu_count': gpu_count,
        'cpu_billable': eff_cpu,
        'memory_gib': eff_mem,
        'sandbox': bool(sandbox),
        'containers': int(containers),
        'gpu_hour_usd': round(gpu_hr, 5),
        'cpu_hour_usd': round(cpu_hr, 5),
        'mem_hour_usd': round(mem_hr, 5),
        'total_hour_usd': round(total_hr, 5),
        'cpu_ram_surcharge_over_gpu_pct': surcharge_pct,
        'rate_per_s': round(rate_s, 8),
        'work_s': exp_work,
        'timeout_s': float(timeout_s),
        'worst_case_s': worst_s,
        'safety_factor': float(safety_factor),
        'expected_usd': expected_usd,
        'reserve_usd': reserve_usd,
    }


def floor_hour(t):
    return t.replace(minute=0, second=0, microsecond=0)


@contextlib.contextmanager
def locked(path):
    path = Path(path)
    with open(f'{path}.lock', 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        state = json.loads(path.read_text())
        yield state
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
        os.replace(tmp, path)


def held(state, statuses=None):
    return sum(
        j['held_usd'] for j in state['jobs'].values()
        if statuses is None or j['status'] in statuses
    )


def cmd_quote(a):
    rates, src = fetch_rates(offline=a.offline)
    mem_gib = a.memory_gib if a.memory_gib is not None else (a.memory_mb / 1024.0 if a.memory_mb is not None else 1.0)
    q = compute_quote(
        rates, src, gpu=a.gpu, cpu=a.cpu, memory_gib=mem_gib, timeout_s=a.timeout_s,
        work_s=a.work_s, cpu_burst=a.cpu_burst, startup_s=a.startup_s, overhead_s=a.overhead_s,
        containers=a.containers, sandbox=a.sandbox, safety_factor=a.safety_factor,
    )
    print(json.dumps(q, indent=2))


def cmd_init(a):
    p = Path(a.ledger)
    if p.exists():
        sys.exit(f'{p} exists: a ledger is never re-created or reused')
    if a.previous and not json.loads(Path(a.previous).read_text()).get('closed'):
        sys.exit('close the previous ledger first (ledgers are strictly sequential)')
    base, ephem, billed = billing_snapshot()
    t = now()
    if a.workspace_left <= a.margin:
        sys.exit('no workspace headroom: ask the owner')
    p.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        'cap_usd': a.cap, 'baseline_metered_usd': base, 'baseline_at': t.isoformat(),
        'baseline_month': t.strftime('%Y-%m'), 'meter_high_usd': base,
        'workspace_cap_usd': base + a.workspace_left - a.margin, 'buffer_usd': a.buffer,
        'workspace_basis': f'owner-stated dashboard left ${a.workspace_left} - margin ${a.margin} at {t.isoformat()}',
        'authorization': a.authorization, 'max_in_flight': a.max_in_flight, 'previous': a.previous,
        'closed': False, 'jobs': {},
    }
    if ephem is not None:
        rec['baseline_ephemeral_usd'] = ephem
        rec['ephemeral_high_usd'] = ephem
    if billed is not None:
        rec['baseline_billed_usd'] = billed
    p.write_text(json.dumps(rec, indent=1, sort_keys=True))
    extra = f', compute ${ephem:.2f}, billed ${billed:.2f}' if ephem is not None and billed is not None else ''
    print(f'ledger {p}: cap ${a.cap:.2f}, baseline ${base:.2f}{extra}, workspace cap ${base + a.workspace_left - a.margin:.2f}')


def cmd_reserve(a):
    hw_quote = None
    has_hw = any(x is not None for x in (a.gpu, a.cpu, a.memory_gib, a.memory_mb, a.timeout_s))
    if has_hw:
        if a.timeout_s is None:
            sys.exit('hardware-backed reserve requires --timeout-s (function timeout in seconds)')
        if a.cpu is None or (a.memory_gib is None and a.memory_mb is None):
            sys.exit('hardware-backed reserve requires explicit --cpu and --memory-gib (or --memory-mb)')
        rates, src = fetch_rates(offline=a.offline)
        mem_gib = a.memory_gib if a.memory_gib is not None else a.memory_mb / 1024.0
        hw_quote = compute_quote(
            rates, src, gpu=a.gpu or 'none', cpu=a.cpu, memory_gib=mem_gib, timeout_s=a.timeout_s,
            work_s=a.work_s, cpu_burst=a.cpu_burst, startup_s=a.startup_s, overhead_s=a.overhead_s,
            containers=a.containers, sandbox=a.sandbox, safety_factor=a.safety_factor,
        )
        if a.usd is None:
            r = hw_quote['reserve_usd']
        elif a.usd + 1e-9 < hw_quote['reserve_usd']:
            sys.exit(
                f"REFUSED under-reservation: --usd ${a.usd:.2f} < computed worst-case ${hw_quote['reserve_usd']:.2f} "
                f"for {hw_quote['gpu']} + {hw_quote['cpu_billable']}c + {hw_quote['memory_gib']:.1f} GiB "
                f"(${hw_quote['total_hour_usd']:.2f}/h, {hw_quote['worst_case_s']:.0f}s × {hw_quote['safety_factor']}x)"
            )
        else:
            r = float(a.usd)
    else:
        if a.usd is None:
            sys.exit('provide either --usd or hardware flags (--gpu, --cpu, --memory-gib, --timeout-s)')
        r = float(a.usd)

    meter, ephem, billed = billing_snapshot()
    t = now()
    carried = 0.0
    with locked(a.ledger) as s:
        if s['closed'] or a.job in s['jobs']:
            sys.exit('closed ledger or job id reuse: use a fresh id')
        if t.strftime('%Y-%m') != s['baseline_month']:
            sys.exit('the month-to-date meter reset since the baseline: close this ledger and init a new one')
        if any(j['status'] == 'failed' for j in s['jobs'].values()):
            sys.exit('a failed job blocks dispatch until it is reconciled against its bill')
        if sum(j['status'] in ('reserved', 'dispatched') for j in s['jobs'].values()) >= s['max_in_flight']:
            sys.exit('concurrency limit reached')
        if s.get('previous'):
            carried = held(json.loads(Path(s['previous']).read_text()))
        rec = sum(j.get('bill_usd', 0.0) for j in s['jobs'].values())
        high = max(s['meter_high_usd'], meter, s['baseline_metered_usd'] + rec)
        # Prefer compute-only `ephemeral_apps` delta for session cap when available so free_storage ticks don't skew compute spend
        h_all = held(s)
        h_running = held(s, ('reserved', 'dispatched'))
        h_complete = held(s, ('complete',))
        h_failed = held(s, ('failed',))
        # Exact anti-double-count upper bound:
        #   - `meter_delta` already reflects completed jobs' real spend once Modal's meter ticks (2-5 min)
        #     plus any other workspace projects' spend.
        #   - `rec + h_complete` strictly upper-bounds our own reconciled + completed-unreconciled jobs even
        #     when Modal's meter lags.
        #   - Taking `max(meter_delta, rec + h_complete) + h_running + h_failed` eliminates hourly double-counting
        #     of finished jobs while preserving full safety against meter lag, burst overspend, and other projects.
        if ephem is not None and 'baseline_ephemeral_usd' in s:
            ephem_high = max(s.get('ephemeral_high_usd', s['baseline_ephemeral_usd']), ephem,
                             s['baseline_ephemeral_usd'] + rec)
            meter_delta = ephem_high - s['baseline_ephemeral_usd']
        else:
            ephem_high = None
            meter_delta = high - s['baseline_metered_usd']
        committed = max(meter_delta, rec + h_complete) + h_running + h_failed
        if committed + r > s['cap_usd'] + 1e-9:
            sys.exit(
                f'REFUSED session: committed {committed:.2f} '
                f'(meter {meter_delta:.2f}, rec+done_held {rec + h_complete:.2f}, active_held {h_running + h_failed:.2f}) '
                f'+ {r:.2f} > cap {s["cap_usd"]:.2f}'
            )
        ws_committed = max(high, s['baseline_metered_usd'] + rec + h_complete) + carried + h_running + h_failed
        if ws_committed + r + s['buffer_usd'] > s['workspace_cap_usd'] + 1e-9:
            sys.exit(f'REFUSED workspace: {ws_committed:.2f} (meter {high:.2f}, carried {carried:.2f}) '
                     f'+ {r:.2f} + buffer > {s["workspace_cap_usd"]:.2f}')
        s['meter_high_usd'] = high
        if ephem_high is not None:
            s['ephemeral_high_usd'] = ephem_high
        if billed is not None:
            s['last_billed_usd'] = billed
        entry = {'status': 'reserved', 'held_usd': r, 'reserved_usd': r, 'reserved_at': t.isoformat()}
        if hw_quote is not None:
            entry['hardware'] = hw_quote
        s['jobs'][a.job] = entry
    if hw_quote is not None:
        print(f"reserved {a.job} ${r:.2f} (rate ${hw_quote['total_hour_usd']:.2f}/h, expected ${hw_quote['expected_usd']:.2f}, "
              f"CPU+RAM +{hw_quote['cpu_ram_surcharge_over_gpu_pct']:.1f}% over GPU)")
    else:
        print(f'reserved {a.job} ${r:.2f}')


def cmd_dispatched(a):
    with locked(a.ledger) as s:
        s['jobs'][a.job].update(status='dispatched', app_id=a.app_id, dispatched_at=now().isoformat())


def cmd_complete(a):
    t_now = now()
    tightened_msg = None
    # For non-failed jobs with hardware specs & app_id, check Modal server-side state:
    # if confirmed `stopped` with `tasks == 0`, tighten held_usd from timeout worst-case down to
    # conservative actual-duration upper bound `(actual_s + 60s) * rate_per_s * 1.15` (never exceeding reserved_usd).
    s_snap = json.loads(Path(a.ledger).read_text())
    j_snap = s_snap['jobs'][a.job]
    app_info = None
    if not a.failed and j_snap.get('app_id') and j_snap.get('hardware'):
        try:
            app_info = {x['app_id']: x for x in modal_json('app', 'list', '--json')}.get(j_snap['app_id'])
        except BaseException:
            app_info = None

    with locked(a.ledger) as s:
        j = s['jobs'][a.job]
        j.update(status='failed' if a.failed else 'complete', reason=a.failed, finished_at=t_now.isoformat())
        if (
            not a.failed
            and j.get('hardware')
            and app_info is not None
            and app_info.get('state') == 'stopped'
            and str(app_info.get('tasks')) == '0'
            and app_info.get('stopped_at')
        ):
            t_stop = datetime.fromisoformat(app_info['stopped_at']).astimezone(timezone.utc)
            start_iso = app_info.get('created_at') or j.get('dispatched_at') or j['reserved_at']
            t_start = datetime.fromisoformat(start_iso).astimezone(timezone.utc)
            actual_s = max(1.0, (t_stop - t_start).total_seconds())
            if a.wall_s is not None:
                actual_s = max(actual_s, float(a.wall_s))
            hw = j['hardware']
            tight = math.ceil(hw['containers'] * (actual_s + 60.0) * hw['rate_per_s'] * 1.15 * 100.0) / 100.0
            old_h = float(j['held_usd'])
            new_h = min(old_h, tight)
            if new_h < old_h:
                j['held_usd'] = new_h
                j['tightened_from_usd'] = old_h
                j['actual_s'] = round(actual_s, 1)
                j['stopped_verified_at'] = t_now.isoformat()
                tightened_msg = f'completed {a.job}: verified stopped (tasks=0, {actual_s:.0f}s) -> tightened hold ${old_h:.2f} -> ${new_h:.2f}'
    if tightened_msg:
        print(tightened_msg)


def cmd_reconcile(a):
    s = json.loads(Path(a.ledger).read_text())
    j = s['jobs'][a.job]
    if j['status'] not in ('complete', 'failed') or 'bill_usd' in j or not j.get('app_id'):
        sys.exit(f'{a.job}: status {j["status"]}, app {j.get("app_id")}: nothing to reconcile')
    app = {x['app_id']: x for x in modal_json('app', 'list', '--json')}.get(j['app_id'])
    if app and (app['state'] != 'stopped' or str(app['tasks']) != '0'):
        sys.exit(f'{a.job}: app is listed and not stopped/tasks 0: {app}')
    start = floor_hour(datetime.fromisoformat(j['reserved_at']))
    if app and app.get('stopped_at'):
        end = floor_hour(datetime.fromisoformat(app['stopped_at']).astimezone(timezone.utc)) + HOUR
    elif j['status'] == 'complete':     # aged out of `modal app list` (~2 h): bound the lifetime by the ledger
        end = floor_hour(datetime.fromisoformat(j['finished_at'])) + 2 * HOUR
    else:
        sys.exit(f'{a.job}: failed job whose app is not listed: resolve by hand with evidence')
    if end > now():
        sys.exit(f'{a.job}: [{start}, {end}) is not all completed hours yet; retry after {end} + ~5 min')
    rows = modal_json('billing', 'report', '--start', start.strftime('%Y-%m-%dT%H:%M:%S'),
                      '--end', end.strftime('%Y-%m-%dT%H:%M:%S'), '-r', 'h', '--json')
    bill = sum(float(r['cost']) for r in rows if r['object_id'] == j['app_id'])
    if bill <= 0:
        sys.exit(f'{a.job}: no positive bill row for {j["app_id"]} in [{start}, {end}) yet')
    ratio = bill / j['reserved_usd'] if j['reserved_usd'] > 0 else 0.0
    with locked(a.ledger) as s:
        s['jobs'][a.job].update(held_usd=0.0, bill_usd=bill, bill_to_reserve_ratio=round(ratio, 3),
                                reconciled_at=now().isoformat(), bill_interval=[start.isoformat(), end.isoformat()])
    warn = '  [WARNING: bill exceeded reservation! Check CPU/RAM burst & rates]' if bill > j['reserved_usd'] else ''
    print(f'reconciled {a.job}: bill ${bill:.4f} (reserved ${j["reserved_usd"]:.2f}, ratio {ratio:.2f}x){warn}')


def cmd_status(a):
    s = json.loads(Path(a.ledger).read_text())
    rec = sum(j.get('bill_usd', 0.0) for j in s['jobs'].values())
    out = {
        'cap': s['cap_usd'],
        'reconciled_bills': round(rec, 4),
        'held': round(held(s), 4),
        'jobs': {k: (v['status'], v['held_usd'], v.get('bill_usd')) for k, v in s['jobs'].items()},
        'closed': s['closed'],
    }
    if 'baseline_ephemeral_usd' in s:
        out['compute_delta_usd'] = round(s.get('ephemeral_high_usd', s['baseline_ephemeral_usd']) - s['baseline_ephemeral_usd'], 4)
    if 'baseline_billed_usd' in s and 'last_billed_usd' in s:
        out['billed_delta_usd'] = round(s['last_billed_usd'] - s['baseline_billed_usd'], 4)
    print(json.dumps(out, indent=1))


def cmd_close(a):
    with locked(a.ledger) as s:
        s.update(closed=True, closed_reason=a.reason, closed_at=now().isoformat())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['quote', 'init', 'reserve', 'dispatched', 'complete', 'reconcile', 'status', 'close'])
    ap.add_argument('--ledger')
    ap.add_argument('--job')
    ap.add_argument('--usd', type=float)
    ap.add_argument('--app-id')
    ap.add_argument('--failed')
    ap.add_argument('--reason')
    ap.add_argument('--cap', type=float)
    ap.add_argument('--workspace-left', type=float)
    ap.add_argument('--margin', type=float, default=1.0)
    ap.add_argument('--buffer', type=float, default=0.25)
    ap.add_argument('--max-in-flight', type=int, default=1)
    ap.add_argument('--previous')
    ap.add_argument('--authorization', default='')
    # Live cost-quote / hardware-backed reservation flags
    ap.add_argument('--gpu', default=None, help='GPU class e.g. H100, H100:2, L40S, L4, A100-80GB, none')
    ap.add_argument('--cpu', type=float, default=None, help='Requested CPU physical cores (billed as max(request, actual))')
    ap.add_argument('--cpu-burst', type=float, default=None, help='Expected peak burst CPU cores if workload bursts above --cpu')
    ap.add_argument('--memory-gib', type=float, default=None, help='Requested RAM in GiB (billed as max(request, actual))')
    ap.add_argument('--memory-mb', type=float, default=None, help='Requested RAM in MiB (convenience alias for Modal memory=...)')
    ap.add_argument('--work-s', type=float, default=None, help='Expected active work seconds (for expected_usd estimate)')
    ap.add_argument('--wall-s', type=float, default=None, help='Actual observed wall seconds from compute.json (used as floor when tightening hold on complete)')
    ap.add_argument('--timeout-s', type=float, default=None, help='Server-side function timeout in seconds (for worst-case reserve)')
    ap.add_argument('--startup-s', type=float, default=90.0, help='Container startup/cold-pull allowance in seconds')
    ap.add_argument('--overhead-s', type=float, default=152.0, help='Queue + scaledown + overshoot seconds (default 152s)')
    ap.add_argument('--containers', type=int, default=1, help='Number of containers covered by this reservation')
    ap.add_argument('--sandbox', action='store_true', help='Apply 3x Modal Sandbox CPU/RAM rates')
    ap.add_argument('--safety-factor', type=float, default=1.10, help='Worst-case safety multiplier (default 1.10)')
    ap.add_argument('--offline', action='store_true', help='Use built-in 2026-12-23 fallback rates instead of modal billing rates')
    a = ap.parse_args(argv)
    if a.cmd != 'quote' and not a.ledger:
        sys.exit(f'{a.cmd} requires --ledger')
    if a.cmd == 'quote':
        if a.timeout_s is None:
            a.timeout_s = a.work_s or 900.0
        if a.cpu is None:
            a.cpu = 1.0
    globals()[f'cmd_{a.cmd}'](a)


if __name__ == '__main__':
    main()
