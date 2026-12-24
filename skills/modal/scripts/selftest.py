"""Selftest for ledger.py with a fake `modal` CLI: CPU only, no network, no spend, no Modal account needed.

  python3 selftest.py            # prints "ok"; doubles as the install check on every platform
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAKE = '''#!/usr/bin/env python3
import json, os, sys
d = json.load(open(os.environ["FAKE_STATE"]))
a = sys.argv[1:]
if a[:2] == ["billing", "summary"]:
    out = {"metered_cost": str(d["meter"])}
    if "ephemeral" in d:
        out["metered_cost_breakdown"] = {"ephemeral_apps": str(d["ephemeral"]), "volumes": str(d.get("volumes", 40.0))}
    if "billed" in d:
        out["billed_cost"] = str(d["billed"])
    print(json.dumps(out))
elif a[:2] == ["billing", "rates"]:
    print(json.dumps(d.get("rates", {
        "cpu_hour_cost": "0.04730",
        "cpu_hour_cost_sandbox": "0.141900",
        "mem_gib_hour_cost": "0.00800",
        "mem_gib_hour_cost_sandbox": "0.024000",
        "gpu_hour_cost_l4": "0.74000",
        "gpu_hour_cost_l40s": "1.99000",
        "gpu_hour_cost_h100": "4.29000",
        "gpu_hour_cost_h200": "4.99000",
    })))
elif a[:2] == ["billing", "report"]:
    print(json.dumps(d["rows"]))
elif a[:2] == ["app", "list"]:
    print(json.dumps(d["apps"]))
else:
    sys.exit(2)
'''


def run(tmp, *args, with_ledger=True):
    env = {**os.environ, 'MODAL': str(tmp / 'modal'), 'FAKE_STATE': str(tmp / 'fake.json')}
    cmd = [sys.executable, str(HERE / 'ledger.py'), *args]
    if with_ledger:
        cmd += ['--ledger', str(tmp / 'l.json')]
    return subprocess.run(cmd, env=env, capture_output=True, text=True)


def fake(tmp, **kw):
    (tmp / 'fake.json').write_text(json.dumps({'meter': 100.0, 'rows': [], 'apps': [], **kw}))


def test_quote_and_hardware_reserve():
    tmp = Path(tempfile.mkdtemp())
    (tmp / 'modal').write_text(FAKE)
    (tmp / 'modal').chmod(0o755)
    fake(tmp)

    # 1. Exact additive rate check against real observed Modal bill: H100 ($4.29) + 16c ($0.7568) + 96 GiB ($0.768) = $5.8148/hr
    r = run(tmp, 'quote', '--gpu', 'H100', '--cpu', '16', '--memory-gib', '96', '--work-s', '863', '--timeout-s', '1420',
            '--startup-s', '0', with_ledger=False)
    assert r.returncode == 0, r.stderr
    q = json.loads(r.stdout)
    assert abs(q['total_hour_usd'] - 5.8148) < 1e-4, q
    assert abs(q['expected_usd'] - 1.3939) < 0.002, q  # matched real $1.3940 Modal bill to 0.01%!
    assert q['cpu_ram_surcharge_over_gpu_pct'] > 35.0, q

    # 2. Multi-GPU + Sandbox 3x CPU/RAM multiplier
    r2 = run(tmp, 'quote', '--gpu', 'H100:2', '--cpu', '4', '--memory-gib', '32', '--timeout-s', '600', '--sandbox',
             with_ledger=False)
    assert r2.returncode == 0, r2.stderr
    q2 = json.loads(r2.stdout)
    expected_hr = 2 * 4.29 + 4 * 0.1419 + 32 * 0.024
    assert abs(q2['total_hour_usd'] - expected_hr) < 1e-4, q2

    # 3. Pure CPU container
    r3 = run(tmp, 'quote', '--gpu', 'none', '--cpu', '32', '--memory-gib', '96', '--timeout-s', '900', with_ledger=False)
    assert r3.returncode == 0, r3.stderr
    q3 = json.loads(r3.stdout)
    assert q3['gpu_hour_usd'] == 0.0 and abs(q3['total_hour_usd'] - (32 * 0.0473 + 96 * 0.008)) < 1e-4, q3

    # 4. Hardware-backed reserve refuses hand-guessed under-reservation at $0
    assert run(tmp, 'init', '--cap', '10', '--workspace-left', '20').returncode == 0
    bad = run(tmp, 'reserve', '--job', 'under', '--gpu', 'H100', '--cpu', '16', '--memory-gib', '96',
              '--timeout-s', '1420', '--usd', '1.48')
    assert bad.returncode != 0 and 'under-reservation' in bad.stderr, bad.stderr
    # Auto-computed reserve succeeds and stores hardware audit metadata
    ok = run(tmp, 'reserve', '--job', 'exact_hw', '--gpu', 'H100', '--cpu', '2', '--memory-gib', '24',
             '--work-s', '600', '--timeout-s', '900')
    assert ok.returncode == 0, ok.stderr
    led = json.loads((tmp / 'l.json').read_text())
    assert led['jobs']['exact_hw']['hardware']['total_hour_usd'] == round(4.29 + 2 * 0.0473 + 24 * 0.008, 5)
    assert led['jobs']['exact_hw']['reserved_usd'] == led['jobs']['exact_hw']['hardware']['reserve_usd']


def test_ephemeral_compute_vs_volume_storage():
    """Volume free_storage ticks must not inflate session compute spend when ephemeral_apps is reported."""
    tmp = Path(tempfile.mkdtemp())
    (tmp / 'modal').write_text(FAKE)
    (tmp / 'modal').chmod(0o755)
    fake(tmp, meter=100.0, ephemeral=30.0, volumes=70.0, billed=0.0)
    assert run(tmp, 'init', '--cap', '3.0', '--workspace-left', '20').returncode == 0
    # Volume storage ticks up +$4 (covered by free_storage), ephemeral_apps stays flat at $30.0
    fake(tmp, meter=104.0, ephemeral=30.0, volumes=74.0, billed=0.0)
    ok = run(tmp, 'reserve', '--job', 'j1', '--usd', '2.50')
    assert ok.returncode == 0, ok.stderr


def test_flow():
    tmp = Path(tempfile.mkdtemp())
    (tmp / 'modal').write_text(FAKE)
    (tmp / 'modal').chmod(0o755)
    fake(tmp)
    assert run(tmp, 'init', '--cap', '5', '--workspace-left', '10', '--max-in-flight', '2').returncode == 0
    assert run(tmp, 'init', '--cap', '5', '--workspace-left', '10').returncode != 0          # never re-created
    assert run(tmp, 'reserve', '--job', 'a', '--usd', '1.9').returncode == 0
    assert run(tmp, 'reserve', '--job', 'a', '--usd', '1.9').returncode != 0                  # id reuse
    fake(tmp, meter=101.5)                                                                    # other projects spend
    r = run(tmp, 'reserve', '--job', 'b', '--usd', '1.9')
    assert r.returncode != 0 and 'session' in r.stderr                                      # 1.5 + 1.9 + 1.9 > 5
    fake(tmp, meter=100.0)
    assert run(tmp, 'dispatched', '--job', 'a', '--app-id', 'ap-1').returncode == 0
    assert run(tmp, 'complete', '--job', 'a').returncode == 0
    # still running per app list -> refuse
    fake(tmp, apps=[{'app_id': 'ap-1', 'state': 'deployed', 'tasks': '1', 'stopped_at': None}])
    assert run(tmp, 'reconcile', '--job', 'a').returncode != 0
    # stopped this hour -> the hour is not complete yet
    t = datetime.now(timezone.utc)
    fake(tmp, apps=[{'app_id': 'ap-1', 'state': 'stopped', 'tasks': '0', 'stopped_at': t.isoformat()}])
    assert 'completed hours' in run(tmp, 'reconcile', '--job', 'a').stderr
    # move the job 3 h into the past; app aged out of the list; bill present -> released + ratio audited
    led = json.loads((tmp / 'l.json').read_text())
    for k in ('reserved_at', 'finished_at'):
        led['jobs']['a'][k] = (t - timedelta(hours=3)).isoformat()
    (tmp / 'l.json').write_text(json.dumps(led))
    fake(tmp, rows=[{'object_id': 'ap-1', 'cost': '2.10'}, {'object_id': 'ap-other', 'cost': '5'}])
    r = run(tmp, 'reconcile', '--job', 'a')
    assert r.returncode == 0, r.stderr
    assert 'WARNING: bill exceeded reservation' in r.stdout, r.stdout
    led = json.loads((tmp / 'l.json').read_text())
    assert led['jobs']['a']['held_usd'] == 0 and abs(led['jobs']['a']['bill_usd'] - 2.10) < 1e-9
    assert abs(led['jobs']['a']['bill_to_reserve_ratio'] - round(2.10 / 1.90, 3)) < 1e-6
    # a failed job blocks every reserve
    assert run(tmp, 'reserve', '--job', 'c', '--usd', '1').returncode == 0
    assert run(tmp, 'complete', '--job', 'c', '--failed', 'oom').returncode == 0
    assert 'failed' in run(tmp, 'reserve', '--job', 'd', '--usd', '1').stderr


def test_tighten_hold_and_no_double_count():
    """Stopped verified complete jobs tighten timeout hold to actual-duration upper bound & never double-count with meter."""
    tmp = Path(tempfile.mkdtemp())
    (tmp / 'modal').write_text(FAKE)
    (tmp / 'modal').chmod(0o755)
    fake(tmp, meter=100.0, ephemeral=50.0, volumes=50.0, billed=20.0)
    assert run(tmp, 'init', '--cap', '5.0', '--workspace-left', '10.0').returncode == 0
    # Reserve H200 4c-48G with 34m timeout -> $3.94 worst-case hold
    r = run(tmp, 'reserve', '--job', 'stage3', '--gpu', 'H200', '--cpu', '4', '--memory-gib', '48',
            '--work-s', '1920', '--timeout-s', '2040', '--startup-s', '120')
    assert r.returncode == 0, r.stderr
    assert run(tmp, 'dispatched', '--job', 'stage3', '--app-id', 'ap-s3').returncode == 0
    # Server verifies app stopped after 840s (14 min) with tasks=0
    t_stop = datetime.now(timezone.utc)
    t_start = t_stop - timedelta(seconds=840)
    fake(tmp, meter=101.32, ephemeral=51.32, volumes=50.0, billed=21.32,
         apps=[{'app_id': 'ap-s3', 'state': 'stopped', 'tasks': '0',
                'created_at': t_start.isoformat(), 'stopped_at': t_stop.isoformat()}])
    rc = run(tmp, 'complete', '--job', 'stage3')
    assert rc.returncode == 0 and 'tightened hold' in rc.stdout, rc.stdout + rc.stderr
    led = json.loads((tmp / 'l.json').read_text())
    # Hold tightened from $3.94 down to ~$1.60 ((840+60)*0.00154533*1.15 = $1.60)
    assert 1.50 <= led['jobs']['stage3']['held_usd'] <= 1.70, led['jobs']['stage3']
    # Now reserve Stage 4 ($1.96) IMMEDIATELY with zero hourly wait!
    # Old double-count code had 1.32 + 3.94 + 1.96 = 7.22 > 5.00 (REFUSED!);
    # New exact bound has max(1.32, 1.60) + 1.96 = 3.56 <= 5.00 (ALLOWED!).
    r4 = run(tmp, 'reserve', '--job', 'stage4', '--gpu', 'H200', '--cpu', '4', '--memory-gib', '48',
             '--work-s', '860', '--timeout-s', '940', '--startup-s', '60')
    assert r4.returncode == 0, r4.stderr
    # Safety check: if meter ALSO shows $2.50 burst/other spend (total > cap), reserve MUST still refuse!
    assert run(tmp, 'dispatched', '--job', 'stage4', '--app-id', 'ap-s4').returncode == 0
    t_stop4 = datetime.now(timezone.utc)
    fake(tmp, meter=103.50, ephemeral=53.50, volumes=50.0, billed=23.50,
         apps=[{'app_id': 'ap-s4', 'state': 'stopped', 'tasks': '0',
                'created_at': (t_stop4 - timedelta(seconds=720)).isoformat(), 'stopped_at': t_stop4.isoformat()}])
    assert run(tmp, 'complete', '--job', 'stage4').returncode == 0
    # meter_delta = 3.50, next reserve = 2.28 -> 3.50 + 2.28 = 5.78 > 5.00 -> MUST REFUSE!
    bad = run(tmp, 'reserve', '--job', 'stage5', '--gpu', 'H200', '--cpu', '4', '--memory-gib', '32',
              '--work-s', '1110', '--timeout-s', '1160', '--startup-s', '60')
    assert bad.returncode != 0 and 'REFUSED session' in bad.stderr, bad.stderr
    # Failed job must NEVER tighten hold!
    fake(tmp, meter=100.0, ephemeral=50.0, volumes=50.0,
         apps=[{'app_id': 'ap-f', 'state': 'stopped', 'tasks': '0',
                'created_at': t_start.isoformat(), 'stopped_at': t_stop.isoformat()}])
    tmp2 = Path(tempfile.mkdtemp())
    (tmp2 / 'modal').write_text(FAKE)
    (tmp2 / 'modal').chmod(0o755)
    fake(tmp2, meter=100.0, ephemeral=50.0, volumes=50.0,
         apps=[{'app_id': 'ap-f', 'state': 'stopped', 'tasks': '0',
                'created_at': t_start.isoformat(), 'stopped_at': t_stop.isoformat()}])
    assert run(tmp2, 'init', '--cap', '5.0', '--workspace-left', '10.0').returncode == 0
    assert run(tmp2, 'reserve', '--job', 'f1', '--gpu', 'H200', '--cpu', '4', '--memory-gib', '48',
               '--work-s', '1920', '--timeout-s', '2040', '--startup-s', '120').returncode == 0
    assert run(tmp2, 'dispatched', '--job', 'f1', '--app-id', 'ap-f').returncode == 0
    assert run(tmp2, 'complete', '--job', 'f1', '--failed', 'oom').returncode == 0
    led2 = json.loads((tmp2 / 'l.json').read_text())
    assert led2['jobs']['f1']['held_usd'] == led2['jobs']['f1']['reserved_usd']


if __name__ == '__main__':
    test_quote_and_hardware_reserve()
    test_ephemeral_compute_vs_volume_storage()
    test_flow()
    test_tighten_hold_and_no_double_count()
    print('ok')
