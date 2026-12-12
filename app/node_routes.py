from edition import IS_EASY
from edition import PRODUCT_NAME
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
import docker
import json
import login_guard


def register(app, core):
    @app.post('/api/auth/login')
    async def api_auth_login(request: Request):
        data = await core.api_read_payload(request)
        username = str(data.get('username', ''))
        password = str(data.get('password', ''))
        ticket = login_guard.reserve(request)
        login_user = await run_in_threadpool(core.authenticate_user, username, password)
        if not login_user:
            return core.api_error('Неверный логин или пароль', status_code=401)
        login_guard.success(ticket)
        resp = JSONResponse({'ok': True, 'authenticated': True, 'user': login_user})
        resp.set_cookie(
            core.SESSION_COOKIE,
            core.make_user_session(login_user['username'], login_user['role']),
            max_age=core.SESSION_TTL,
            secure=core.COOKIE_SECURE,
            httponly=True,
            samesite='lax',
        )
        return resp


    @app.post('/api/auth/logout')
    def api_auth_logout(user=Depends(core.api_require_auth)):
        resp = JSONResponse({'ok': True})
        resp.delete_cookie(core.SESSION_COOKIE)
        return resp


    @app.get('/api/auth/me')
    def api_auth_me(request: Request):
        current = core.api_current_user(request)
        if not current:
            return JSONResponse({'ok': False, 'authenticated': False}, status_code=401)
        return {'ok': True, 'authenticated': True, 'user': current, 'quota': core.api_user_quota(current)}


    @app.get('/api/version')
    def api_version(user=Depends(core.api_require_auth)):
        payload = core.cached_version_status()
        return {**payload, 'edition': 'easy' if IS_EASY else 'core', 'product_name': PRODUCT_NAME}


    @app.get('/api/update/status')
    def api_update_status(user=Depends(core.api_require_admin)):
        return core.update_status_payload()


    @app.post('/api/update/run')
    async def api_update_run(request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        runner = core.update_runner_payload()
        if not runner['can_run']:
            return core.api_error(runner['reason'], status_code=409, runner=runner)
        job = core.update_job_payload()
        if job.get("running"):
            return core.api_error('Update уже выполняется', status_code=409, job=core.update_job_payload())
        if str(data.get('confirm', '')).strip() != runner['confirm_text']:
            return core.api_error(f"Для запуска нужно подтверждение {runner['confirm_text']}", status_code=400)
        backup = await run_in_threadpool(core.api_create_backup_archive, 'pre-ui-update')
        core.api_audit_log(request, user, 'update.start', 'update', 'runner', 'host', {'backup': backup.name, 'runner': runner})
        try:
            core.update_runner_request('run', actor=user.get('username'), backup=backup.name)
        except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as e:
            core.api_audit_log(request, user, 'update.error', 'update', 'runner', 'host', {'error': str(e), 'backup': backup.name})
            return core.api_error(f'Не удалось запустить updater: {e}', status_code=502, runner=runner)
        return core.update_status_payload()


    @app.get('/api/node/protocols')
    def api_node_protocols(user=Depends(core.api_require_auth)):
        return {
            'ok': True,
            'panel_host': core.PANEL_HOST,
            'endpoint_host': core.VPN_ENDPOINT_HOST,
            'legacy_endpoint_host': core.ENDPOINT_HOST,
            'vpn_egress_ip': core.VPN_EGRESS_IP,
            'fornex_vpn_ports': core.FORNEX_VPN_PORTS,
            'protocols': {protocol: core.api_protocol_state(protocol) for protocol in core.PROTOCOLS},
        }


    @app.get('/api/node/protocols/ports')
    def api_node_protocol_ports(user=Depends(core.api_require_admin)):
        return {
            'ok': True,
            'fornex_vpn_ports': core.FORNEX_VPN_PORTS,
            'recommendations': {
                'wireguard': 'Для Fornex используйте порт из разрешенного списка, например 1144/udp, если он свободен.',
                'amneziawg': 'Для AmneziaWG обычно лучше 443/udp, если на сервере он не занят другим UDP-сервисом.',
            },
        }


    @app.patch('/api/node/protocols/{protocol}/port')
    async def api_node_protocol_port_update(protocol: str, request: Request, user=Depends(core.api_require_admin)):
        core.proto(protocol)
        data = await core.api_read_payload(request)
        port = core.valid_udp_port(data.get('port'))
        if str(data.get('confirm', '')).strip().upper() != 'PORT':
            return core.api_error('Для смены порта введите подтверждение PORT', status_code=400)
        before = core.api_protocol_state(protocol)
        try:
            result = await run_in_threadpool(core.change_protocol_port, protocol, port)
        except HTTPException:
            raise
        except (docker.errors.APIError, docker.errors.NotFound, RuntimeError, OSError, ValueError) as e:
            core.api_audit_log(request, user, 'protocol.port.error', 'protocol', protocol, 'host', {'port': port, 'error': str(e)})
            return core.api_error(f'Не удалось сменить UDP порт: {e}', status_code=502)
        after = core.api_protocol_state(protocol)
        core.api_audit_log(
            request,
            user,
            'protocol.port.update',
            'protocol',
            protocol,
            'host',
            {'from': before.get('port'), 'to': port, 'changed': bool(result.get('changed'))},
        )
        core.telegram_notify(
            f"3WG Core: {user.get('username')} изменил UDP порт {after.get('title')}: "
            f"{before.get('port')} -> {after.get('port')}"
        )
        return {
            'ok': True,
            'result': result,
            'panel_host': core.PANEL_HOST,
            'endpoint_host': core.VPN_ENDPOINT_HOST,
            'legacy_endpoint_host': core.ENDPOINT_HOST,
            'vpn_egress_ip': core.VPN_EGRESS_IP,
            'fornex_vpn_ports': core.FORNEX_VPN_PORTS,
            'protocols': {key: core.api_protocol_state(key) for key in core.PROTOCOLS},
        }


    @app.get('/api/node/status')
    def api_node_status(user=Depends(core.api_require_auth)):
        live, errors = core.api_live_maps()
        with core.db() as conn:
            total = conn.execute('SELECT COUNT(*) AS n FROM clients WHERE COALESCE(deleted_at, 0) = 0').fetchone()['n']
        return {
            'ok': True,
            'panel_host': core.PANEL_HOST,
            'endpoint_host': core.VPN_ENDPOINT_HOST,
            'legacy_endpoint_host': core.ENDPOINT_HOST,
            'vpn_egress_ip': core.VPN_EGRESS_IP,
            'fornex_vpn_ports': core.FORNEX_VPN_PORTS,
            'dns_servers': core.DNS_SERVERS,
            'clients_total': int(total),
            'peers_total': sum(len(pm) for pm in live.values()),
            'peers_online': sum(1 for pm in live.values() for x in pm.values() if x.get('endpoint') != '(none)'),
            'protocols': {protocol: core.api_protocol_state(protocol, include_raw=True) for protocol in core.PROTOCOLS},
            'errors': errors,
        }


    @app.get('/api/node/diagnostics')
    def api_node_diagnostics(user=Depends(core.api_require_admin)):
        return core.api_node_diagnostics_payload()


    @app.get('/api/peers')
    def api_peers(user=Depends(core.api_require_auth)):
        expired_disabled = core.api_disable_expired_peers()
        live, errors = core.api_live_maps()
        counters = core.api_record_peer_traffic_counters(live)
        traffic_limited_disabled = core.api_disable_traffic_limited_peers(live, counters)
        user_traffic_limited_disabled = core.api_disable_user_traffic_limited_peers()
        if traffic_limited_disabled or user_traffic_limited_disabled:
            live, errors = core.api_live_maps()
            counters = core.api_record_peer_traffic_counters(live)
        core.api_record_traffic_snapshot(live)
        where, params = core.api_user_where(user, 'c')
        with core.db() as conn:
            rows = conn.execute(f"""
                SELECT c.*, cat.name AS category_name, u.username AS owner_username
                FROM clients c
                LEFT JOIN categories cat ON cat.id = c.category_id
                LEFT JOIN panel_users u ON u.id = c.owner_id
                WHERE COALESCE(c.deleted_at, 0) = 0
                {where}
                ORDER BY c.id DESC
            """, params).fetchall()
        return {
            'ok': True,
            'peers': [core.api_peer_payload(c, live=live, counters=counters) for c in rows],
            'categories': core.api_categories_payload() if user.get('is_admin') else [],
            'quota': core.api_user_quota(user),
            'errors': errors,
            'expired_disabled': expired_disabled,
            'traffic_limited_disabled': traffic_limited_disabled,
            'user_traffic_limited_disabled': user_traffic_limited_disabled,
        }


    @app.get('/api/categories')
    def api_categories(user=Depends(core.api_require_auth)):
        if not user.get('is_admin'):
            return {'ok': True, 'categories': []}
        return {'ok': True, 'categories': core.api_categories_payload()}


    @app.get('/api/users')
    def api_users(user=Depends(core.api_require_admin)):
        live, _errors = core.api_live_maps()
        core.api_record_peer_traffic_counters(live)
        core.api_disable_user_traffic_limited_peers()
        return {'ok': True, 'users': core.api_panel_users_payload()}


    @app.get('/api/audit')
    def api_audit_events(
        request: Request,
        limit: int = 100,
        action: str | None = None,
        actor: str | None = None,
        object_type: str | None = None,
        user=Depends(core.api_require_admin),
    ):
        limit = max(1, min(int(limit or 100), 500))
        clauses = []
        values = []
        if action:
            clauses.append('action = ?')
            values.append(action.strip())
        if actor:
            clauses.append('actor_username = ?')
            values.append(actor.strip())
        if object_type:
            clauses.append('object_type = ?')
            values.append(object_type.strip())
        where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
        with core.db() as conn:
            rows = conn.execute(
                f"""
                SELECT *
                FROM audit_events
                {where}
                ORDER BY ts DESC, id DESC
                LIMIT ?
                """,
                [*values, limit],
            ).fetchall()
        return {'ok': True, 'events': [core.api_audit_event_payload(r) for r in rows]}
