from api_keys_store import create_api_key
from api_keys_store import delete_api_key
from api_keys_store import list_api_keys
from fastapi import Depends
from fastapi import Request
import json
import secrets
import time


def register(app, core):
    @app.get('/api/apikeys')
    def api_apikeys_list(user=Depends(core._apikey_session_only)):
        return {'ok': True, 'keys': list_api_keys(core.DB_PATH)}


    @app.post('/api/apikeys')
    async def api_apikeys_create(request: Request, user=Depends(core._apikey_session_only)):
        data = await core.api_read_payload(request)
        name = data.get('name', '')
        created = create_api_key(core.DB_PATH, name)
        token = str(created.get('token') or '')
        core.api_audit_log(
            request,
            user,
            'apikey.create',
            'api_key',
            created.get('id'),
            created.get('name') or name,
            {'token_masked': f"{token[:6]}...{token[-4:]}" if token else ''},
        )
        return {'ok': True, **created}


    @app.delete('/api/apikeys/{key_id}')
    def api_apikeys_delete(key_id: int, request: Request, user=Depends(core._apikey_session_only)):
        before = next((k for k in list_api_keys(core.DB_PATH) if int(k.get('id') or 0) == int(key_id)), None)
        if not delete_api_key(core.DB_PATH, key_id):
            return core.api_error('Ключ не найден', status_code=404)
        core.api_audit_log(request, user, 'apikey.delete', 'api_key', key_id, before.get('name') if before else None, {'key': before or {}})
        return {'ok': True, 'deleted_id': key_id}


    # === 3WG API KEYS END ===


    # === 3WG MONITORING SETTINGS API START ===
    def monitoring_enabled() -> bool:
        value = core.panel_setting_get("metrics_enabled")
        if value is None:
            return core.METRICS_ENABLED
        return value == "1"


    def monitoring_token_hash() -> str:
        return core.panel_setting_get("metrics_token_hash", "") or ""


    def monitoring_token_suffix() -> str:
        return core.panel_setting_get("metrics_token_suffix", "") or ""


    def monitoring_token_configured() -> bool:
        return bool(monitoring_tokens() or core.METRICS_TOKEN)


    def monitoring_tokens() -> list[dict]:
        raw = core.panel_setting_get("metrics_tokens", "") or ""
        if raw:
            try:
                tokens = json.loads(raw)
                if isinstance(tokens, list):
                    return [item for item in tokens if isinstance(item, dict) and item.get("id") and item.get("hash")]
            except (TypeError, ValueError):
                pass
        legacy_hash = monitoring_token_hash()
        if not legacy_hash:
            return []
        return [{
            "id": "legacy",
            "hash": legacy_hash,
            "suffix": monitoring_token_suffix(),
            "created_at": 0,
        }]


    def save_monitoring_tokens(tokens: list[dict]) -> None:
        core.panel_setting_set("metrics_tokens", json.dumps(tokens, separators=(",", ":")))
        core.panel_setting_set("metrics_token_hash", "")
        core.panel_setting_set("metrics_token_suffix", "")


    def monitoring_status_payload() -> dict:
        stored_tokens = monitoring_tokens()
        public_tokens = [{
            "id": item["id"],
            "suffix": item.get("suffix", ""),
            "created_at": int(item.get("created_at") or 0),
            "source": "database",
            "deletable": True,
        } for item in stored_tokens]
        if core.METRICS_TOKEN:
            public_tokens.insert(0, {
                "id": "env",
                "suffix": core.METRICS_TOKEN[-6:],
                "created_at": 0,
                "source": "environment",
                "deletable": False,
            })
        return {
            "ok": True,
            "enabled": monitoring_enabled(),
            "require_token": core.METRICS_REQUIRE_TOKEN,
            "token_configured": monitoring_token_configured(),
            "token_suffix": public_tokens[0]["suffix"] if public_tokens else "",
            "token_count": len(public_tokens),
            "tokens": public_tokens,
            "metrics_path": "/metrics",
            "auth_header": "Authorization: Bearer <token>",
            "env_token_present": bool(core.METRICS_TOKEN),
            "db_token_present": bool(stored_tokens),
        }


    @app.get('/api/monitoring')
    def api_monitoring_get(user=Depends(core.api_require_admin)):
        return monitoring_status_payload()


    @app.patch('/api/monitoring')
    async def api_monitoring_update(request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        before = monitoring_status_payload()
        if "enabled" in data:
            core.panel_setting_set("metrics_enabled", "1" if bool(data.get("enabled")) else "0")
        after = monitoring_status_payload()
        if before != after:
            core.api_audit_log(request, user, 'monitoring.update', 'monitoring', 'settings', 'metrics', {'before': before, 'after': after})
        return after


    @app.post('/api/monitoring/token')
    def api_monitoring_token_create(request: Request, user=Depends(core.api_require_admin)):
        token = secrets.token_urlsafe(32)
        token_id = secrets.token_hex(8)
        stored_tokens = monitoring_tokens()
        stored_tokens.append({
            "id": token_id,
            "hash": core.password_hash(token),
            "suffix": token[-6:],
            "created_at": int(time.time()),
        })
        save_monitoring_tokens(stored_tokens)
        core.panel_setting_set("metrics_enabled", "1")
        payload = monitoring_status_payload()
        payload["token"] = token
        payload["token_id"] = token_id
        core.api_audit_log(request, user, 'monitoring.token.create', 'monitoring', token_id, 'metrics', {'suffix': token[-6:]})
        return payload


    @app.delete('/api/monitoring/token')
    def api_monitoring_token_delete(request: Request, user=Depends(core.api_require_admin)):
        save_monitoring_tokens([])
        core.api_audit_log(request, user, 'monitoring.token.delete_all', 'monitoring', 'tokens', 'metrics')
        return monitoring_status_payload()


    @app.delete('/api/monitoring/token/{token_id}')
    def api_monitoring_token_delete_one(token_id: str, request: Request, user=Depends(core.api_require_admin)):
        stored_tokens = monitoring_tokens()
        remaining = [item for item in stored_tokens if item.get("id") != token_id]
        if len(remaining) == len(stored_tokens):
            return core.api_error('Токен не найден', status_code=404)
        save_monitoring_tokens(remaining)
        core.api_audit_log(request, user, 'monitoring.token.delete', 'monitoring', token_id, 'metrics')
        return monitoring_status_payload()
    # === 3WG MONITORING SETTINGS API END ===


    # === 3WG TELEGRAM SETTINGS API START ===
    @app.get('/api/telegram')
    def api_telegram_get(user=Depends(core.api_require_admin)):
        return core.telegram_status_payload()


    @app.patch('/api/telegram')
    async def api_telegram_update(request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        before = core.telegram_status_payload()
        if "enabled" in data:
            core.panel_setting_set("telegram_enabled", "1" if bool(data.get("enabled")) else "0")
        if "bot_token" in data:
            token = str(data.get("bot_token", "")).strip()
            if token:
                core.panel_setting_set("telegram_bot_token", token)
            elif data.get("clear_token"):
                core.panel_setting_set("telegram_bot_token", "")
        if "chat_id" in data:
            core.panel_setting_set("telegram_chat_id", str(data.get("chat_id", "")).strip())
        after = core.telegram_status_payload()
        if before != after:
            core.api_audit_log(request, user, 'telegram.update', 'telegram', 'settings', 'notifications', {'before': before, 'after': after})
        return after


    @app.post('/api/telegram/test')
    def api_telegram_test(request: Request, user=Depends(core.api_require_admin)):
        if not core.telegram_configured():
            return core.api_error('Telegram bot token и chat id не настроены', status_code=400)
        ok = core.telegram_notify(
            "тестовое уведомление",
            [f"Сервер: {core.PANEL_HOST}", f"VPN endpoint: {core.VPN_ENDPOINT_HOST}", f"Пользователь: {user.get('username')}"],
            wait=True,
        )
        core.api_audit_log(request, user, 'telegram.test', 'telegram', 'settings', 'notifications', {'sent': ok})
        if not ok:
            return core.api_error('Telegram не принял сообщение. Проверьте token/chat id.', status_code=502)
        return core.telegram_status_payload()
    # === 3WG TELEGRAM SETTINGS API END ===

    return monitoring_tokens, monitoring_enabled
