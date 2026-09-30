#!/usr/bin/env python3
"""Minimal budget ledger for paid Modal jobs (stdlib only; talks to Modal only through the `modal` CLI).

Pattern (references/budget-guard.md): reserve the worst case BEFORE dispatch, hold it until the completed-hour per-app bill, then
release it against that bill. A refusal costs $0. Nothing here ever clears a reservation on elapsed time alone.

  python scripts/ledger.py init       --ledger runs/ledger_s1.json --cap 10 --workspace-left 25 [--previous runs/ledger_s0.json]
  python scripts/ledger.py reserve    --ledger L --job train_01 --usd 1.90
  python scripts/ledger.py dispatched --ledger L --job train_01 --app-id ap-XXXX
  python scripts/ledger.py complete   --ledger L --job train_01 [--failed "why"]
  python scripts/ledger.py reconcile  --ledger L --job train_01      # after the bill for its last hour (~HH:04)
  python scripts/ledger.py status     --ledger L
  python scripts/ledger.py close      --ledger L --reason "why"

Checks at reserve (both must hold):
  session:   spent + held + R <= cap                      spent = max(meter_high - baseline, sum(reconciled bills))
  workspace: meter_high + carried + held + R + buffer <= workspace_cap
where the meter is the WHOLE workspace's month-to-date metered cost (other projects count too), held = reservations
not yet reconciled, carried = reservations still held in the previous ledger, and
workspace_cap = baseline + the owner-stated dashboard "left" - margin.
Env: MODAL (CLI path, default "modal").
"""
import argparse
import contextlib
import fcntl
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

MODAL = os.environ.get('MODAL', 'modal')
HOUR = timedelta(hours=1)


def now():
    return datetime.now(timezone.utc)


def modal_json(*args):
    return json.loads(subprocess.check_output([MODAL, *args], text=True, timeout=120))


def metered():
    return float(modal_json('billing', 'summary', '--json')['metered_cost'])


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


def held(state):
    return sum(j['held_usd'] for j in state['jobs'].values())


def cmd_init(a):
    p = Path(a.ledger)
    if p.exists():
        sys.exit(f'{p} exists: a ledger is never re-created or reused')
    if a.previous and not json.loads(Path(a.previous).read_text()).get('closed'):
        sys.exit('close the previous ledger first (ledgers are strictly sequential)')
    base, t = metered(), now()
    if a.workspace_left <= a.margin:
        sys.exit('no workspace headroom: ask the owner')
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        'cap_usd': a.cap, 'baseline_metered_usd': base, 'baseline_at': t.isoformat(), 'baseline_month': t.strftime('%Y-%m'),
        'meter_high_usd': base, 'workspace_cap_usd': base + a.workspace_left - a.margin, 'buffer_usd': a.buffer,
        'workspace_basis': f'owner-stated dashboard left ${a.workspace_left} - margin ${a.margin} at {t.isoformat()}',
        'authorization': a.authorization, 'max_in_flight': a.max_in_flight, 'previous': a.previous,
        'closed': False, 'jobs': {}}, indent=1, sort_keys=True))
    print(f'ledger {p}: cap ${a.cap:.2f}, baseline ${base:.2f}, workspace cap ${base + a.workspace_left - a.margin:.2f}')


def cmd_reserve(a):
    meter, t = metered(), now()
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
        spent = max(high - s['baseline_metered_usd'], rec)
        h, r = held(s), a.usd
        if spent + h + r > s['cap_usd']:
            sys.exit(f'REFUSED session: spent {spent:.2f} + held {h:.2f} + {r:.2f} > cap {s["cap_usd"]:.2f}')
        if high + carried + h + r + s['buffer_usd'] > s['workspace_cap_usd']:
            sys.exit(f'REFUSED workspace: {high:.2f} + carried {carried:.2f} + held {h:.2f} + {r:.2f} + buffer > '
                     f'{s["workspace_cap_usd"]:.2f}')
        s['meter_high_usd'] = high
        s['jobs'][a.job] = {'status': 'reserved', 'held_usd': r, 'reserved_usd': r, 'reserved_at': t.isoformat()}
    print(f'reserved {a.job} ${r:.2f}')


def cmd_dispatched(a):
    with locked(a.ledger) as s:
        s['jobs'][a.job].update(status='dispatched', app_id=a.app_id, dispatched_at=now().isoformat())


def cmd_complete(a):
    with locked(a.ledger) as s:
        s['jobs'][a.job].update(status='failed' if a.failed else 'complete', reason=a.failed,
                                finished_at=now().isoformat())   # the reservation stays held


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
    with locked(a.ledger) as s:
        s['jobs'][a.job].update(held_usd=0.0, bill_usd=bill, reconciled_at=now().isoformat(),
                                bill_interval=[start.isoformat(), end.isoformat()])
    print(f'reconciled {a.job}: bill ${bill:.4f} (reserved ${j["reserved_usd"]:.2f})')


def cmd_status(a):
    s = json.loads(Path(a.ledger).read_text())
    rec = sum(j.get('bill_usd', 0.0) for j in s['jobs'].values())
    print(json.dumps({'cap': s['cap_usd'], 'reconciled_bills': round(rec, 4), 'held': round(held(s), 4),
                      'jobs': {k: (v['status'], v['held_usd'], v.get('bill_usd')) for k, v in s['jobs'].items()},
                      'closed': s['closed']}, indent=1))


def cmd_close(a):
    with locked(a.ledger) as s:
        s.update(closed=True, closed_reason=a.reason, closed_at=now().isoformat())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['init', 'reserve', 'dispatched', 'complete', 'reconcile', 'status', 'close'])
    ap.add_argument('--ledger', required=True)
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
    a = ap.parse_args(argv)
    globals()[f'cmd_{a.cmd}'](a)


if __name__ == '__main__':
    main()
