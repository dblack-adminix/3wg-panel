from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from starlette.concurrency import run_in_threadpool
import re
import sqlite3
import time


def register(app, core):
    @app.post('/api/users')
    async def api_user_create(request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        username = re.sub(r'\s+', '', str(data.get('username', '')).strip())[:64]
        password = str(data.get('password', '')).strip()
        role = str(data.get('role', 'user')).strip()
        if role not in ('user', 'admin'):
            role = 'user'
        try:
            peer_limit = max(0, int(data.get('peer_limit', 1)))
        except (TypeError, ValueError):
            return core.api_error('Некорректный лимит peerов', status_code=400)
        try:
            traffic_limit_bytes = core.api_parse_traffic_limit(data.get('traffic_limit_bytes'))
            expires_at = core.api_parse_user_expires_at(data.get('expires_at'))
        except HTTPException as e:
            return core.api_error(str(e.detail), status_code=e.status_code)
        if not username:
            return core.api_error('Пустой логин', status_code=400)
        if username == core.PANEL_USER:
            return core.api_error('Этот логин занят системным администратором', status_code=409)
        if len(password) < 6:
            return core.api_error('Пароль должен быть не короче 6 символов', status_code=400)
        hashed = await run_in_threadpool(core.password_hash, password)
        try:
            with core.db() as conn:
                conn.execute(
                    'INSERT INTO panel_users(username, password_hash, role, peer_limit, traffic_limit_bytes, expires_at, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)',
                    (username, hashed, role, peer_limit, traffic_limit_bytes, expires_at, int(time.time())),
                )
                conn.commit()
                created_id = int(conn.execute('SELECT last_insert_rowid() AS id').fetchone()['id'])
        except sqlite3.IntegrityError:
            return core.api_error('Такой пользователь уже есть', status_code=409)
        core.api_audit_log(
            request,
            user,
            'user.create',
            'panel_user',
            created_id,
            username,
            {'role': role, 'peer_limit': peer_limit, 'traffic_limit_bytes': traffic_limit_bytes, 'expires_at': expires_at},
        )
        return {'ok': True, 'users': core.api_panel_users_payload()}


    @app.patch('/api/users/{user_id}')
    async def api_user_update(user_id: int, request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        fields = []
        values = []
        if 'peer_limit' in data:
            try:
                fields.append('peer_limit = ?')
                values.append(max(0, int(data.get('peer_limit'))))
            except (TypeError, ValueError):
                return core.api_error('Некорректный лимит peerов', status_code=400)
        if 'traffic_limit_bytes' in data:
            try:
                fields.append('traffic_limit_bytes = ?')
                values.append(core.api_parse_traffic_limit(data.get('traffic_limit_bytes')))
            except HTTPException as e:
                return core.api_error(str(e.detail), status_code=e.status_code)
        if 'expires_at' in data:
            try:
                fields.append('expires_at = ?')
                values.append(core.api_parse_user_expires_at(data.get('expires_at')))
            except HTTPException as e:
                return core.api_error(str(e.detail), status_code=e.status_code)
        if 'enabled' in data:
            fields.append('enabled = ?')
            values.append(1 if bool(data.get('enabled')) else 0)
        if 'role' in data:
            role = str(data.get('role', 'user')).strip()
            if role not in ('user', 'admin'):
                return core.api_error('Некорректная роль', status_code=400)
            fields.append('role = ?')
            values.append(role)
        if str(data.get('password', '')).strip():
            password = str(data.get('password')).strip()
            if len(password) < 6:
                return core.api_error('Пароль должен быть не короче 6 символов', status_code=400)
            fields.append('password_hash = ?')
            values.append(await run_in_threadpool(core.password_hash, password))
        if not fields:
            return {'ok': True, 'users': core.api_panel_users_payload()}
        with core.db() as conn:
            before = conn.execute('SELECT id, username, role, peer_limit, traffic_limit_bytes, expires_at, enabled FROM panel_users WHERE id = ?', (user_id,)).fetchone()
        if not before:
            return core.api_error('Пользователь не найден', status_code=404)
        values.append(user_id)
        with core.db() as conn:
            cur = conn.execute(f"UPDATE panel_users SET {', '.join(fields)} WHERE id = ?", values)
            if cur.rowcount == 0:
                return core.api_error('Пользователь не найден', status_code=404)
            conn.commit()
        changed = [f.split(' = ', 1)[0] for f in fields]
        core.api_audit_log(
            request,
            user,
            'user.update',
            'panel_user',
            user_id,
            before['username'],
            {'changed': changed, 'before': dict(before)},
        )
        return {'ok': True, 'users': core.api_panel_users_payload()}


    @app.delete('/api/users/{user_id}')
    def api_user_delete(user_id: int, request: Request, user=Depends(core.api_require_admin)):
        with core.db() as conn:
            row = conn.execute('SELECT id, username, role, peer_limit, traffic_limit_bytes, enabled FROM panel_users WHERE id = ?', (user_id,)).fetchone()
            if not row:
                return core.api_error('Пользователь не найден', status_code=404)
            conn.execute('UPDATE clients SET owner_id = NULL WHERE owner_id = ?', (user_id,))
            conn.execute('DELETE FROM panel_users WHERE id = ?', (user_id,))
            conn.commit()
        core.api_audit_log(request, user, 'user.delete', 'panel_user', user_id, row['username'], {'deleted': dict(row)})
        return {'ok': True, 'users': core.api_panel_users_payload()}


    @app.post('/api/categories')
    async def api_category_create(request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        name = core.api_clean_category_name(data.get('name', ''))
        if not name:
            return core.api_error('Пустое имя категории', status_code=400)
        try:
            with core.db() as conn:
                cur = conn.execute(
                    'INSERT INTO categories(name, created_at) VALUES (?, ?)',
                    (name, int(time.time())),
                )
                conn.commit()
                category_id = int(cur.lastrowid)
        except sqlite3.IntegrityError:
            return core.api_error('Такая категория уже есть', status_code=409)
        core.api_audit_log(request, user, 'category.create', 'category', category_id, name)
        return {'ok': True, 'category': next((c for c in core.api_categories_payload() if c['id'] == category_id), None)}


    @app.patch('/api/categories/{category_id}')
    async def api_category_update(category_id: int, request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        name = core.api_clean_category_name(data.get('name', ''))
        if not name:
            return core.api_error('Пустое имя категории', status_code=400)
        with core.db() as conn:
            before = conn.execute('SELECT id, name FROM categories WHERE id = ?', (category_id,)).fetchone()
        if not before:
            return core.api_error('Категория не найдена', status_code=404)
        try:
            with core.db() as conn:
                cur = conn.execute('UPDATE categories SET name = ? WHERE id = ?', (name, category_id))
                if cur.rowcount == 0:
                    return core.api_error('Категория не найдена', status_code=404)
                conn.commit()
        except sqlite3.IntegrityError:
            return core.api_error('Такая категория уже есть', status_code=409)
        core.api_audit_log(request, user, 'category.update', 'category', category_id, name, {'before': dict(before), 'name': name})
        return {'ok': True, 'categories': core.api_categories_payload()}


    @app.delete('/api/categories/{category_id}')
    def api_category_delete(category_id: int, request: Request, user=Depends(core.api_require_admin)):
        with core.db() as conn:
            row = conn.execute('SELECT id, name FROM categories WHERE id = ?', (category_id,)).fetchone()
            if not row:
                return core.api_error('Категория не найдена', status_code=404)
            affected = conn.execute('SELECT COUNT(*) AS n FROM clients WHERE category_id = ?', (category_id,)).fetchone()['n']
            conn.execute('UPDATE clients SET category_id = NULL WHERE category_id = ?', (category_id,))
            conn.execute('DELETE FROM categories WHERE id = ?', (category_id,))
            conn.commit()
        core.api_audit_log(request, user, 'category.delete', 'category', category_id, row['name'], {'affected_peers': affected})
        return {'ok': True, 'categories': core.api_categories_payload()}
