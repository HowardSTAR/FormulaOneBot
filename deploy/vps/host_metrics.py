"""Five-minute VPS sample. No URLs, request bodies, raw errors or client IPs persist."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import time

DESTINATION = Path('/opt/f1hub/data/host-metrics.json')
ACCESS = re.compile(r'" (\d{3}) \d+ rt=([\d.]+) uht=([-\d.]+) urt=([-\d.]+)')


def command(*args):
    try:
        return subprocess.check_output(args, timeout=15, stderr=subprocess.DEVNULL, text=True, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ''


def percentile(values):
    if values:
        return round(sorted(values)[math.ceil(len(values)*.95)-1] * 1000)


def http_sample(lines):
    times, headers, upstream = [], [], []
    cancelled = errors = 0
    for line in lines.splitlines():
        match = ACCESS.search(line)
        if not match:
            continue
        status, rt, uht, urt = match.groups()
        if status == '499':
            cancelled += 1
            continue
        errors += status.startswith('5')
        times.append(float(rt))
        if uht != '-':
            headers.append(float(uht))
        if urt != '-':
            upstream.append(float(urt))
    return dict(requests=len(times)+cancelled, cancelled=cancelled, server_errors=errors,
                p95_ms=percentile(times), upstream_header_p95_ms=percentile(headers),
                upstream_p95_ms=percentile(upstream))


def redis_sample(info, previous):
    stats = dict(line.split(':', 1) for line in info.splitlines() if ':' in line)
    if 'total_error_replies' not in stats:
        return dict(redis_total=None, redis_errors=None, redis_commands={})
    same = stats.get('run_id') == previous.get('redis_instance')
    total = int(stats['total_error_replies'])
    prior = previous.get('redis_total')
    counts, increased = {}, {}
    for key, value in stats.items():
        if not re.fullmatch(r'cmdstat_[a-z0-9_|-]+', key):
            continue
        failed = sum(map(int, re.findall(r'(?:rejected|failed)_calls=(\d+)', value)))
        if failed:
            name = key[8:]
            counts[name] = failed
            delta = failed - previous.get('redis_commands', {}).get(name, 0)
            if same and delta > 0:
                increased[name] = delta
    return dict(redis_instance=stats.get('run_id'), redis_total=total,
                redis_errors=max(0, total-prior) if same and prior is not None else None,
                redis_commands=counts, redis_increase=increased,
                evicted_keys=int(stats.get('evicted_keys', 0)),
                rejected_connections=int(stats.get('rejected_connections', 0)),
                persistence_ok=all(stats.get(key) == 'ok' for key in ('aof_last_write_status', 'rdb_last_bgsave_status')))


def certificate_days(now):
    # Check the certificate Nginx is actually serving after renewals and reloads.
    try:
        with socket.create_connection(('127.0.0.1', 443), timeout=5) as conn:
            with ssl.create_default_context().wrap_socket(conn, server_hostname='f1hub.ru') as tls:
                return (ssl.cert_time_to_seconds(tls.getpeercert()['notAfter']) - now) // 86400
    except (OSError, KeyError, ValueError):
        return None


def sample(previous):
    now = int(time.time())
    memory = dict(re.findall(r'^(\w+):\s+(\d+)', Path('/proc/meminfo').read_text(), re.M))
    swap = dict(re.findall(r'^(pswpin|pswpout) (\d+)', Path('/proc/vmstat').read_text(), re.M))
    free = shutil.disk_usage('/').free
    status = dict(
        checked=now, disk_free=free, disk_delta=free-previous.get('disk_free', free),
        disk_level='critical' if free <= 3*2**30 else 'warning' if free <= 5*2**30 else 'ok',
        available_mb=int(memory['MemAvailable'])//1024,
        swap_used_mb=(int(memory['SwapTotal'])-int(memory['SwapFree']))//1024,
        certificate_days=certificate_days(now), certbot_active=command('systemctl', 'is-active', 'certbot.timer').strip() == 'active',
        http=http_sample(command('docker', 'logs', '--since', '5m', '--tail', '20000', 'formulaonebot-nginx-1')),
        **redis_sample(command('docker', 'exec', 'formulaonebot-redis-1', 'redis-cli', '--raw', 'INFO', 'all'), previous),
    )
    for k, v in swap.items():
        status[k] = int(v)
        status[k+'_delta'] = max(0, int(v)-previous.get(k, int(v)))
    return status


def main():
    try:
        previous = json.loads(DESTINATION.read_text())
    except (OSError, ValueError):
        previous = {}
    status = sample(previous)
    with tempfile.NamedTemporaryFile('w', dir=DESTINATION.parent, delete=False) as out:
        json.dump(status, out)
    os.chmod(out.name, 0o644)
    os.replace(out.name, DESTINATION)
    warn = (status['disk_level'] != 'ok' or (status['certificate_days'] or 0) <= 14
            or not status['certbot_active'] or not status.get('persistence_ok') or status['redis_errors']
            or status['http']['server_errors'])
    public = {k: v for k,v in status.items() if k not in ('redis_instance', 'redis_commands')}
    print(('<4>' if warn else '<6>') + json.dumps(public, separators=(',', ':')))


if __name__ == '__main__':
    main()
