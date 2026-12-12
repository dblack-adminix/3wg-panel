from fastapi import Depends
from pathlib import Path
import os
import time


def register(app, core):
    # === 3WG SYSTEM STATUS API START ===
    import shutil as _shutil

    def _read_proc_stat():
        with open('/proc/stat') as f:
            parts = f.readline().split()
        vals = [int(x) for x in parts[1:11]]
        idle = vals[3] + vals[4]
        total = sum(vals)
        return idle, total


    def _read_proc_net_dev() -> list[dict]:
        interfaces = []
        try:
            with open('/proc/net/dev') as f:
                lines = f.read().splitlines()[2:]
            for line in lines:
                name, values = line.split(':', 1)
                parts = values.split()
                iface = name.strip()
                if iface == 'lo' or len(parts) < 16:
                    continue
                interfaces.append({
                    'name': iface,
                    'rx': int(parts[0]),
                    'rx_packets': int(parts[1]),
                    'tx': int(parts[8]),
                    'tx_packets': int(parts[9]),
                })
        except Exception:
            pass
        return interfaces


    def _read_disk_mounts() -> list[dict]:
        mounts = []
        seen = set()
        allowed = {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'overlay'}
        try:
            with open('/proc/mounts') as f:
                rows = f.read().splitlines()
            for row in rows:
                parts = row.split()
                if len(parts) < 3:
                    continue
                device, mountpoint, fstype = parts[:3]
                if fstype not in allowed or mountpoint in seen:
                    continue
                if mountpoint.startswith(('/proc', '/sys', '/dev', '/run')):
                    continue
                seen.add(mountpoint)
                try:
                    usage = _shutil.disk_usage(mountpoint)
                except OSError:
                    continue
                total = int(usage.total)
                used = int(usage.used)
                mounts.append({
                    'device': device,
                    'mountpoint': mountpoint,
                    'fstype': fstype,
                    'total': total,
                    'used': used,
                    'free': int(usage.free),
                    'percent': round(used / total * 100, 1) if total else 0.0,
                })
        except Exception:
            pass
        mounts.sort(key=lambda item: (item['mountpoint'] != '/', item['mountpoint']))
        return mounts[:8]


    def _read_top_processes(limit: int = 8) -> list[dict]:
        processes = []
        page_size = os.sysconf('SC_PAGE_SIZE') if hasattr(os, 'sysconf') else 4096
        for entry in Path('/proc').iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                statm = (entry / 'statm').read_text(encoding='utf-8').split()
                rss = int(statm[1]) * page_size if len(statm) > 1 else 0
                cmdline = (entry / 'cmdline').read_bytes().replace(b'\x00', b' ').decode('utf-8', errors='replace').strip()
                name = cmdline or (entry / 'comm').read_text(encoding='utf-8', errors='replace').strip()
                if not name:
                    continue
                processes.append({'pid': pid, 'name': name[:140], 'rss': int(rss)})
            except (OSError, ValueError):
                continue
        processes.sort(key=lambda item: item['rss'], reverse=True)
        return processes[:limit]


    def _system_alerts(payload: dict, protocols: dict) -> list[dict]:
        alerts = []
        cpu = float(payload.get('cpu_percent') or 0)
        memory = float(payload.get('memory', {}).get('percent') or 0)
        disk = float(payload.get('disk', {}).get('percent') or 0)
        swap = float(payload.get('swap', {}).get('percent') or 0)
        if cpu >= 90:
            alerts.append({'level': 'fail', 'title': 'Высокая загрузка CPU', 'message': f'CPU сейчас {cpu}%'})
        elif cpu >= 75:
            alerts.append({'level': 'warn', 'title': 'CPU под нагрузкой', 'message': f'CPU сейчас {cpu}%'})
        if memory >= 90:
            alerts.append({'level': 'fail', 'title': 'Почти закончилась RAM', 'message': f'Используется {memory}%'})
        elif memory >= 80:
            alerts.append({'level': 'warn', 'title': 'Высокое использование RAM', 'message': f'Используется {memory}%'})
        if disk >= 90:
            alerts.append({'level': 'fail', 'title': 'Почти закончился диск', 'message': f'Занято {disk}%'})
        elif disk >= 80:
            alerts.append({'level': 'warn', 'title': 'Диск быстро заполняется', 'message': f'Занято {disk}%'})
        if swap >= 25:
            alerts.append({'level': 'warn', 'title': 'Используется swap', 'message': f'Swap занят на {swap}%'})
        for item in payload.get('containers') or []:
            if not item.get('running'):
                alerts.append({'level': 'fail', 'title': 'Контейнер не работает', 'message': f"{item.get('name')} status: {item.get('status')}"})
        for key, protocol in protocols.items():
            if not protocol.get('available'):
                alerts.append({'level': 'warn', 'title': 'VPN протокол недоступен', 'message': f"{protocol.get('title') or key}: {protocol.get('container')} / {protocol.get('interface')}"})
        if not alerts:
            alerts.append({'level': 'ok', 'title': 'Система в норме', 'message': 'Критичных предупреждений сейчас нет'})
        return alerts


    def _system_network_totals(interfaces: list[dict]) -> dict:
        return {
            'rx': sum(int(item.get('rx') or 0) for item in interfaces),
            'tx': sum(int(item.get('tx') or 0) for item in interfaces),
        }


    def _recent_cpu_average(current_cpu: float, minutes: int = 5) -> float:
        current = float(current_cpu or 0)
        since = int(time.time()) - max(1, int(minutes or 5)) * 60
        recent = []
        try:
            with core.db() as conn:
                rows = conn.execute(
                    """
                SELECT cpu_percent
                FROM system_snapshots
                WHERE ts >= ?
                ORDER BY ts DESC
                LIMIT 8
                """,
                    (since,),
                ).fetchall()
            recent = [float(row['cpu_percent'] or 0) for row in rows]
        except Exception:
            pass
        if not recent:
            return round(current, 1)
        recent_avg = sum(recent) / len(recent)
        return round(current * 0.7 + recent_avg * 0.3, 1)


    def _record_system_snapshot(payload: dict, min_interval: int = 60) -> None:
        ts = int(payload.get('ts') or time.time())
        network_totals = _system_network_totals(payload.get('network', {}).get('interfaces') or [])
        containers = payload.get('containers') or []
        running = sum(1 for item in containers if item.get('running'))
        with core.db() as conn:
            last = conn.execute('SELECT ts FROM system_snapshots ORDER BY ts DESC LIMIT 1').fetchone()
            if last and ts - int(last['ts']) < min_interval:
                return
            conn.execute(
                """
            INSERT INTO system_snapshots(
                ts, cpu_percent, memory_percent, disk_percent, load_one,
                rx, tx, containers_running, containers_total
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    ts,
                    float(payload.get('cpu_percent') or payload.get('cpu', {}).get('percent') or 0),
                    float(payload.get('memory', {}).get('percent') or 0),
                    float(payload.get('disk', {}).get('percent') or 0),
                    float(payload.get('load_average', {}).get('one') or 0),
                    int(network_totals['rx']),
                    int(network_totals['tx']),
                    int(running),
                    int(len(containers)),
                ),
            )
            cutoff = ts - 60 * 60 * 24 * 14
            conn.execute('DELETE FROM system_snapshots WHERE ts < ?', (cutoff,))
            conn.commit()


    def _system_history_payload(hours: int = 24) -> dict:
        hours = max(1, min(int(hours or 24), 24 * 14))
        since = int(time.time()) - hours * 3600
        with core.db() as conn:
            rows = conn.execute(
                """
            SELECT ts, cpu_percent, memory_percent, disk_percent, load_one, rx, tx, containers_running, containers_total
            FROM system_snapshots
            WHERE ts >= ?
            ORDER BY ts ASC
            """,
                (since,),
            ).fetchall()
        points = []
        prev = None
        for row in rows:
            ts = int(row['ts'])
            rx_rate = 0.0
            tx_rate = 0.0
            if prev:
                dt = max(1, ts - int(prev['ts']))
                rx_rate = max(0.0, (int(row['rx']) - int(prev['rx'])) / dt)
                tx_rate = max(0.0, (int(row['tx']) - int(prev['tx'])) / dt)
            points.append({
                'ts': ts,
                'cpu': round(float(row['cpu_percent']), 2),
                'memory': round(float(row['memory_percent']), 2),
                'disk': round(float(row['disk_percent']), 2),
                'load': round(float(row['load_one']), 2),
                'rx': int(row['rx']),
                'tx': int(row['tx']),
                'rx_rate': round(rx_rate, 2),
                'tx_rate': round(tx_rate, 2),
                'containers_running': int(row['containers_running']),
                'containers_total': int(row['containers_total']),
            })
            prev = row
        return {'ok': True, 'hours': hours, 'points': points}


    @app.get('/api/node/system')
    def api_node_system(user=Depends(core.api_require_auth)):
        # CPU: два замера /proc/stat с паузой
        idle1, total1 = _read_proc_stat()
        time.sleep(1.0)
        idle2, total2 = _read_proc_stat()
        dt = total2 - total1
        cpu_percent = round((1 - (idle2 - idle1) / dt) * 100, 1) if dt > 0 else 0.0

        # Память: /proc/meminfo (в контейнере отражает хост)
        mem = {}
        with open('/proc/meminfo') as f:
            for line in f:
                k, v = line.split(':', 1)
                mem[k] = int(v.strip().split()[0]) * 1024
        mem_total = mem.get('MemTotal', 0)
        mem_available = mem.get('MemAvailable', 0)
        mem_used = mem_total - mem_available
        mem_percent = round(mem_used / mem_total * 100, 1) if mem_total else 0.0
        swap_total = mem.get('SwapTotal', 0)
        swap_free = mem.get('SwapFree', 0)
        swap_used = swap_total - swap_free
        swap_percent = round(swap_used / swap_total * 100, 1) if swap_total else 0.0

        # Диск: корень контейнера (overlay поверх корня хоста)
        du = _shutil.disk_usage('/')
        mounts = _read_disk_mounts()
        disk_percent = round(du.used / du.total * 100, 1) if du.total else 0.0
        load = os.getloadavg()
        uptime_seconds = 0
        try:
            with open('/proc/uptime') as f:
                uptime_seconds = int(float(f.read().split()[0]))
        except Exception:
            pass
        cpu_count = os.cpu_count() or 1
        containers = [core._container_system_metric(core.PANEL_CONTAINER)]
        for p in core.PROTOCOLS.values():
            containers.append(core._container_system_metric(p['container']))
        protocols = {protocol: core.api_protocol_state(protocol) for protocol in core.PROTOCOLS}
        cpu_sustained = _recent_cpu_average(cpu_percent)

        payload = {
            'ok': True,
            'ts': int(time.time()),
            'hostname': os.uname().nodename,
            'uptime_seconds': uptime_seconds,
            'load_average': {'one': round(load[0], 2), 'five': round(load[1], 2), 'fifteen': round(load[2], 2)},
            'cpu': {'percent': cpu_sustained, 'current_percent': cpu_percent, 'cores': cpu_count},
            'cpu_percent': cpu_sustained,
            'cpu_percent_current': cpu_percent,
            'memory': {'total': mem_total, 'available': mem_available, 'used': mem_used, 'percent': mem_percent},
            'swap': {'total': swap_total, 'used': swap_used, 'free': swap_free, 'percent': swap_percent},
            'disk': {'total': du.total, 'used': du.used, 'free': du.free, 'percent': disk_percent, 'mounts': mounts},
            'network': {'interfaces': _read_proc_net_dev()},
            'containers': containers,
            'processes': _read_top_processes(),
        }
        payload['alerts'] = _system_alerts(payload, protocols)
        _record_system_snapshot(payload)
        return payload


    @app.get('/api/node/system/history')
    def api_node_system_history(hours: int = 24, user=Depends(core.api_require_auth)):
        return _system_history_payload(hours)
    # === 3WG SYSTEM STATUS API END ===
