from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi.responses import PlainTextResponse
from pathlib import Path
import time


def register(app, core):
    @app.get('/api/traffic/history')
    def api_traffic_history(protocol: str = 'amneziawg', days: int = 30, user=Depends(core.api_require_auth)):
        return core.api_traffic_history_payload(protocol, days)


    @app.post('/api/peers')
    async def api_create_peers(request: Request, user=Depends(core.api_require_auth)):
        data = await core.api_read_payload(request)
        name = str(data.get('name', '')).strip()
        category_id = None
        if user.get('is_admin'):
            try:
                category_id = core.api_category_id(data.get('category_id'))
                expires_at = core.api_parse_expires_at(data.get('expires_at'))
                traffic_limit_bytes = core.api_parse_traffic_limit(data.get('traffic_limit_bytes'))
            except HTTPException as e:
                return core.api_error(str(e.detail), status_code=e.status_code)
        else:
            expires_at = None
            traffic_limit_bytes = 0
        protocols = data.get('protocols', data.get('protocol', []))
        if isinstance(protocols, str):
            protocols = [protocols]
        if not isinstance(protocols, list):
            return core.api_error('Некорректный список протоколов', status_code=400)
        protocols = list(dict.fromkeys(p for p in protocols if isinstance(p, str) and p in core.PROTOCOLS))
        if len(name) > 512 or any(ord(ch) < 32 for ch in name):
            return core.api_error('Некорректное имя клиента', status_code=400)

        if not name:
            return core.api_error('Пустое имя клиента', status_code=400)
        if not protocols:
            return core.api_error('Не выбран протокол', status_code=400)
        quota = core.api_user_quota(user)
        if quota.get('limited') and len(protocols) > int(quota.get('remaining') or 0):
            return core.api_error(f"Лимит peer'ов исчерпан: доступно {quota.get('remaining')}", status_code=403, quota=quota)

        created_ids = []
        try:
            for protocol in protocols:
                created_ids.append(core.create_client(name, protocol, category_id=category_id, owner_id=user.get('id'), expires_at=expires_at, traffic_limit_bytes=traffic_limit_bytes))
        except Exception as e:
            return core.api_error(str(e), status_code=500, created_ids=created_ids)

        for created_id in created_ids:
            core.api_audit_log(
                request,
                user,
                'peer.create',
                'peer',
                created_id,
                name,
                {'protocols': protocols, 'category_id': category_id, 'expires_at': expires_at, 'traffic_limit_bytes': traffic_limit_bytes},
            )
        core.telegram_notify(
            "создан peer",
            [
                f"Имя: {name}",
                f"Протоколы: {', '.join(protocols)}",
                f"Кто: {user.get('username')}",
            ],
        )

        live, _ = core.api_live_maps()
        counters = core.api_record_peer_traffic_counters(live)
        with core.db() as conn:
            qmarks = ','.join('?' for _ in created_ids)
            rows = conn.execute(f"""
                SELECT c.*, cat.name AS category_name, u.username AS owner_username
                FROM clients c
                LEFT JOIN categories cat ON cat.id = c.category_id
                LEFT JOIN panel_users u ON u.id = c.owner_id
                WHERE c.id IN ({qmarks})
                ORDER BY c.id DESC
            """, created_ids).fetchall()
        return {'ok': True, 'created_ids': created_ids, 'peers': [core.api_peer_payload(c, live=live, counters=counters) for c in rows]}


    @app.patch('/api/peers/{client_id}')
    async def api_peer_update(client_id: int, request: Request, user=Depends(core.api_require_auth)):
        if not user.get('is_admin'):
            return core.api_error('Недостаточно прав', status_code=403)
        data = await core.api_read_payload(request)
        try:
            category_id = core.api_category_id(data.get('category_id')) if 'category_id' in data else None
            expires_at = core.api_parse_expires_at(data.get('expires_at')) if 'expires_at' in data else None
            traffic_limit_bytes = core.api_parse_traffic_limit(data.get('traffic_limit_bytes')) if 'traffic_limit_bytes' in data else None
        except HTTPException as e:
            return core.api_error(str(e.detail), status_code=e.status_code)
        note = str(data.get('note', '')).replace('\x00', '').strip()[:500] if 'note' in data else None
        if 'category_id' not in data and 'expires_at' not in data and 'traffic_limit_bytes' not in data and 'note' not in data:
            return core.api_error('Нет изменений', status_code=400)
        with core.db() as conn:
            before = conn.execute(
                'SELECT id, name, protocol, category_id, expires_at, traffic_limit_bytes, note FROM clients WHERE id = ? AND COALESCE(deleted_at, 0) = 0',
                (client_id,),
            ).fetchone()
            if not before:
                return core.api_error('Клиент не найден', status_code=404)
            fields = []
            values = []
            if 'category_id' in data:
                fields.append('category_id = ?')
                values.append(category_id)
            if 'expires_at' in data:
                fields.append('expires_at = ?')
                values.append(expires_at)
            if 'traffic_limit_bytes' in data:
                fields.append('traffic_limit_bytes = ?')
                values.append(traffic_limit_bytes)
            if 'note' in data:
                fields.append('note = ?')
                values.append(note)
            values.append(client_id)
            cur = conn.execute(
                f"UPDATE clients SET {', '.join(fields)} WHERE id = ? AND COALESCE(deleted_at, 0) = 0",
                values,
            )
            if cur.rowcount == 0:
                return core.api_error('Клиент не найден', status_code=404)
            conn.commit()
        core.api_audit_log(
            request,
            user,
            'peer.update',
            'peer',
            client_id,
            before['name'],
            {
                'protocol': before['protocol'],
                'before_category_id': before['category_id'],
                'category_id': category_id if 'category_id' in data else before['category_id'],
                'before_expires_at': before['expires_at'],
                'expires_at': expires_at if 'expires_at' in data else before['expires_at'],
                'before_traffic_limit_bytes': before['traffic_limit_bytes'],
                'traffic_limit_bytes': traffic_limit_bytes if 'traffic_limit_bytes' in data else before['traffic_limit_bytes'],
                'before_note': before['note'],
                'note': note if 'note' in data else before['note'],
            },
        )
        live, _ = core.api_live_maps()
        counters = core.api_record_peer_traffic_counters(live)
        with core.db() as conn:
            c = conn.execute("""
            SELECT c.*, cat.name AS category_name, u.username AS owner_username
            FROM clients c
            LEFT JOIN categories cat ON cat.id = c.category_id
            LEFT JOIN panel_users u ON u.id = c.owner_id
            WHERE c.id = ?
        """, (client_id,)).fetchone()
        return {'ok': True, 'peer': core.api_peer_payload(c, live=live, counters=counters), 'categories': core.api_categories_payload()}


    @app.get('/api/peers/{client_id}')
    def api_peer_get(client_id: int, user=Depends(core.api_require_auth)):
        core.api_disable_expired_peers()
        live, _ = core.api_live_maps()
        counters = core.api_record_peer_traffic_counters(live)
        if core.api_disable_traffic_limited_peers(live, counters):
            live, _ = core.api_live_maps()
            counters = core.api_record_peer_traffic_counters(live)
        c = core.load_client(client_id)
        if not user.get('is_admin') and c['owner_id'] != user.get('id'):
            raise HTTPException(status_code=404, detail='Client not found')
        return {'ok': True, 'peer': core.api_peer_payload(c, live=live, include_config=True, counters=counters)}


    @app.get('/api/peers/{client_id}/diagnostics')
    def api_peer_diagnostics(client_id: int, user=Depends(core.api_require_auth)):
        core.api_disable_expired_peers()
        c = core.load_client(client_id)
        if not user.get('is_admin') and c['owner_id'] != user.get('id'):
            raise HTTPException(status_code=404, detail='Client not found')
        return core.api_peer_diagnostics_payload(c)


    @app.get('/api/peers/{client_id}/config')
    def api_peer_config(client_id: int, user=Depends(core.api_require_auth)):
        c = core.load_client(client_id)
        if not user.get('is_admin') and c['owner_id'] != user.get('id'):
            raise HTTPException(status_code=404, detail='Client not found')
        return PlainTextResponse(core.read_conf(c))


    @app.post('/api/peers/{client_id}/enable')
    def api_peer_enable(client_id: int, request: Request, user=Depends(core.api_require_auth)):
        c = core.load_client(client_id)
        if not user.get('is_admin') and c['owner_id'] != user.get('id'):
            raise HTTPException(status_code=404, detail='Client not found')
        if c['expires_at'] and int(c['expires_at']) <= int(time.time()):
            return core.api_error('Срок действия peer истек. Продлите срок перед включением.', status_code=409)
        live, _ = core.api_live_maps()
        lp = (live.get(c['protocol']) or {}).get(c['public_key'])
        counters = core.api_record_peer_traffic_counters(live)
        if c['traffic_limit_bytes'] and core.api_traffic_limit_payload(int(c['traffic_limit_bytes']), lp, counters.get(int(c['id'])))['exceeded']:
            return core.api_error('Лимит трафика peer исчерпан. Увеличьте или снимите лимит перед включением.', status_code=409)
        try:
            core.enable_peer(c)
        except Exception as e:
            return core.api_error(str(e), status_code=500)
        core.api_audit_log(request, user, 'peer.enable', 'peer', client_id, c['name'], {'protocol': c['protocol'], 'ip_cidr': c['ip_cidr']})
        core.telegram_notify(
            "peer включён",
            [f"{c['name']} / {c['protocol']}", f"IP: {c['ip_cidr']}", f"Кто: {user.get('username')}"],
        )
        live, _ = core.api_live_maps()
        counters = core.api_record_peer_traffic_counters(live)
        c = core.load_client(client_id)
        return {'ok': True, 'peer': core.api_peer_payload(c, live=live, counters=counters)}


    @app.post('/api/peers/{client_id}/disable')
    def api_peer_disable(client_id: int, request: Request, user=Depends(core.api_require_auth)):
        c = core.load_client(client_id)
        if not user.get('is_admin') and c['owner_id'] != user.get('id'):
            raise HTTPException(status_code=404, detail='Client not found')
        try:
            core.disable_peer(c)
        except Exception as e:
            return core.api_error(str(e), status_code=500)
        core.api_audit_log(request, user, 'peer.disable', 'peer', client_id, c['name'], {'protocol': c['protocol'], 'ip_cidr': c['ip_cidr']})
        core.telegram_notify(
            "peer отключён",
            [f"{c['name']} / {c['protocol']}", f"IP: {c['ip_cidr']}", f"Кто: {user.get('username')}"],
        )
        live, _ = core.api_live_maps()
        counters = core.api_record_peer_traffic_counters(live)
        c = core.load_client(client_id)
        return {'ok': True, 'peer': core.api_peer_payload(c, live=live, counters=counters)}


    @app.post('/api/peers/{client_id}/traffic-reset')
    def api_peer_traffic_reset(client_id: int, request: Request, user=Depends(core.api_require_auth)):
        if not user.get('is_admin'):
            return core.api_error('Недостаточно прав', status_code=403)
        c = core.load_client(client_id)
        live, _ = core.api_live_maps()
        lp = (live.get(c['protocol']) or {}).get(c['public_key']) or {}
        last_rx = int(lp.get('rx') or 0)
        last_tx = int(lp.get('tx') or 0)
        now = int(time.time())
        with core.db() as conn:
            before = conn.execute('SELECT * FROM peer_traffic_counters WHERE client_id = ?', (client_id,)).fetchone()
            conn.execute(
                """
            INSERT INTO peer_traffic_counters(client_id, protocol, public_key, rx_total, tx_total, last_rx, last_tx, updated_at)
            VALUES (?, ?, ?, 0, 0, ?, ?, ?)
            ON CONFLICT(client_id) DO UPDATE SET
                protocol = excluded.protocol,
                public_key = excluded.public_key,
                rx_total = 0,
                tx_total = 0,
                last_rx = excluded.last_rx,
                last_tx = excluded.last_tx,
                updated_at = excluded.updated_at
            """,
                (client_id, c['protocol'], c['public_key'], last_rx, last_tx, now),
            )
            conn.commit()
        core.api_audit_log(
            request,
            user,
            'peer.traffic_reset',
            'peer',
            client_id,
            c['name'],
            {
                'protocol': c['protocol'],
                'ip_cidr': c['ip_cidr'],
                'before_rx_total': int(before['rx_total']) if before else 0,
                'before_tx_total': int(before['tx_total']) if before else 0,
                'last_rx': last_rx,
                'last_tx': last_tx,
            },
        )
        counters = core.api_record_peer_traffic_counters(live)
        c = core.load_client(client_id)
        return {'ok': True, 'peer': core.api_peer_payload(c, live=live, counters=counters)}


    @app.delete('/api/peers/{client_id}')
    def api_peer_delete(client_id: int, request: Request, user=Depends(core.api_require_auth)):
        c = core.load_client(client_id)
        if not user.get('is_admin') and c['owner_id'] != user.get('id'):
            raise HTTPException(status_code=404, detail='Client not found')
        try:
            core.remove_peer(c['protocol'], c['public_key'])
            with core.db() as conn:
                conn.execute('UPDATE clients SET enabled = 0, deleted_at = ? WHERE id = ?', (int(time.time()), client_id))
                conn.commit()
            conf_path = Path(c['config_path'])
            if conf_path.exists():
                conf_path.rename(conf_path.with_suffix(conf_path.suffix + f'.deleted.{int(time.time())}'))
        except Exception as e:
            return core.api_error(str(e), status_code=500)
        core.api_audit_log(request, user, 'peer.delete', 'peer', client_id, c['name'], {'protocol': c['protocol'], 'ip_cidr': c['ip_cidr']})
        core.telegram_notify(
            "peer удалён",
            [f"{c['name']} / {c['protocol']}", f"IP: {c['ip_cidr']}", f"Кто: {user.get('username')}"],
        )
        return {'ok': True, 'deleted_id': client_id}
