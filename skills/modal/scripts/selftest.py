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
if a[:2] == ["billing", "summary"]: print(json.dumps({"metered_cost": str(d["meter"])}))
elif a[:2] == ["billing", "report"]: print(json.dumps(d["rows"]))
elif a[:2] == ["app", "list"]: print(json.dumps(d["apps"]))
else: sys.exit(2)
'''


def run(tmp, *args):
    env = {**os.environ, 'MODAL': str(tmp / 'modal'), 'FAKE_STATE': str(tmp / 'fake.json')}
    return subprocess.run([sys.executable, str(HERE / 'ledger.py'), *args, '--ledger', str(tmp / 'l.json')],
                          env=env, capture_output=True, text=True)


def fake(tmp, **kw):
    (tmp / 'fake.json').write_text(json.dumps({'meter': 100.0, 'rows': [], 'apps': [], **kw}))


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
    # move the job 3 h into the past; app aged out of the list; bill present -> released
    led = json.loads((tmp / 'l.json').read_text())
    for k in ('reserved_at', 'finished_at'):
        led['jobs']['a'][k] = (t - timedelta(hours=3)).isoformat()
    (tmp / 'l.json').write_text(json.dumps(led))
    fake(tmp, rows=[{'object_id': 'ap-1', 'cost': '0.61'}, {'object_id': 'ap-other', 'cost': '5'}])
    r = run(tmp, 'reconcile', '--job', 'a')
    assert r.returncode == 0, r.stderr
    led = json.loads((tmp / 'l.json').read_text())
    assert led['jobs']['a']['held_usd'] == 0 and abs(led['jobs']['a']['bill_usd'] - 0.61) < 1e-9
    # a failed job blocks every reserve
    assert run(tmp, 'reserve', '--job', 'c', '--usd', '1').returncode == 0
    assert run(tmp, 'complete', '--job', 'c', '--failed', 'oom').returncode == 0
    assert 'failed' in run(tmp, 'reserve', '--job', 'd', '--usd', '1').stderr


if __name__ == '__main__':
    test_flow()
    print('ok')
