from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi.responses import FileResponse
from pathlib import Path
from starlette.concurrency import run_in_threadpool
import shutil
import tempfile


def register(app, core):
    @app.get('/api/backups')
    def api_backups_list(user=Depends(core.api_require_admin)):
        core.api_maybe_run_auto_backup()
        return {'ok': True, 'backups': core.api_list_backups(), 'auto': core.api_auto_backup_settings()}


    @app.post('/api/backups')
    def api_backups_create(request: Request, user=Depends(core.api_require_admin)):
        path = core.api_create_backup_archive('manual')
        payload = core.api_backup_payload(path)
        core.api_audit_log(request, user, 'backup.create', 'backup', path.name, path.name, {'size': payload['size']})
        core.telegram_notify(
            "backup создан",
            [f"Файл: {path.name}", f"Размер: {core.human_bytes(payload['size'])}", f"Кто: {user.get('username')}"],
        )
        return {'ok': True, 'backup': payload, 'backups': core.api_list_backups(), 'auto': core.api_auto_backup_settings()}


    @app.post('/api/backups/auto')
    async def api_backups_auto_update(request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        try:
            settings = core.api_auto_backup_settings()
            settings.update({
                'enabled': bool(data.get('enabled')),
                'interval_hours': int(data.get('interval_hours', settings['interval_hours'])),
                'keep_last': int(data.get('keep_last', settings['keep_last'])),
            })
            saved = core.api_save_auto_backup_settings(settings)
        except (TypeError, ValueError):
            return core.api_error('Некорректные настройки auto backup', status_code=400)
        deleted = core.api_prune_auto_backups(saved['keep_last'])
        result = await run_in_threadpool(core.api_maybe_run_auto_backup, force=bool(data.get('run_now')))
        if result:
            saved = result['auto']
            deleted.extend(result.get('deleted') or [])
        core.api_audit_log(
            request,
            user,
            'backup.auto.update',
            'backup',
            'auto',
            'auto backup',
            {'settings': saved, 'pruned': deleted},
        )
        return {'ok': True, 'auto': saved, 'deleted': deleted, 'backups': core.api_list_backups()}


    @app.get('/api/backups/{name}/download')
    def api_backups_download(name: str, user=Depends(core.api_require_admin)):
        path = core.api_backup_path(name)
        return FileResponse(path, filename=path.name, media_type='application/gzip')


    @app.delete('/api/backups/{name}')
    async def api_backups_delete(name: str, request: Request, user=Depends(core.api_require_admin)):
        path = core.api_backup_path(name)
        payload = core.api_backup_payload(path)
        path.unlink()
        core.api_audit_log(request, user, 'backup.delete', 'backup', payload['name'], payload['name'], {'size': payload['size']})
        core.telegram_notify(
            "backup удалён",
            [f"Файл: {payload['name']}", f"Размер: {core.human_bytes(payload['size'])}", f"Кто: {user.get('username')}"],
        )
        return {'ok': True, 'deleted': payload['name'], 'backups': core.api_list_backups(), 'auto': core.api_auto_backup_settings()}


    @app.post('/api/backups/{name}/restore')
    async def api_backups_restore(name: str, request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        if str(data.get('confirm', '')).strip() != 'RESTORE':
            return core.api_error('Для restore нужно подтверждение RESTORE', status_code=400)
        path = core.api_backup_path(name)
        tmp_dir = Path(tempfile.mkdtemp(prefix='3wg-restore-', dir=str(core.BACKUPS_DIR)))
        try:
            await run_in_threadpool(core.api_extract_backup_archive, path, tmp_dir)
            pre_restore = await run_in_threadpool(core.api_create_backup_archive, 'pre-restore')
            data_src = tmp_dir / 'data'
            clients_src = tmp_dir / 'clients'
            if data_src.exists():
                core.api_clear_directory(core.DATA_DIR)
                core.api_copy_directory_contents(data_src, core.DATA_DIR)
            if clients_src.exists():
                core.api_clear_directory(core.CLIENTS_DIR)
                core.api_copy_directory_contents(clients_src, core.CLIENTS_DIR)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        core.init_db()
        core.api_audit_log(
            request,
            user,
            'backup.restore',
            'backup',
            path.name,
            path.name,
            {'pre_restore_backup': pre_restore.name, 'restored': ['data', 'clients']},
        )
        return {
            'ok': True,
            'restored': path.name,
            'pre_restore_backup': core.api_backup_payload(pre_restore),
            'backups': core.api_list_backups(),
            'auto': core.api_auto_backup_settings(),
        }


    @app.get('/api/migration')
    def api_migration_list(user=Depends(core.api_require_admin)):
        return {'ok': True, 'bundles': core.api_list_migration_bundles()}


    @app.post('/api/migration/export')
    async def api_migration_export(request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        include_backups = bool(data.get('include_backups'))
        path = await run_in_threadpool(core.api_create_migration_bundle, include_backups=include_backups)
        payload = core.api_migration_payload(path)
        core.api_audit_log(request, user, 'migration.export', 'migration', path.name, path.name, {'size': payload['size'], 'include_backups': include_backups})
        core.telegram_notify(
            "migration bundle создан",
            [f"Файл: {path.name}", f"Размер: {core.human_bytes(payload['size'])}", f"Кто: {user.get('username')}"],
        )
        return {'ok': True, 'bundle': payload, 'bundles': core.api_list_migration_bundles()}


    @app.get('/api/migration/push')
    def api_migration_push_status(user=Depends(core.api_require_admin)):
        return {'ok': True, 'runner': core.migration_runner_payload(), 'job': core.migration_job_payload()}


    @app.post('/api/migration/push')
    async def api_migration_push(request: Request, user=Depends(core.api_require_admin)):
        data = await core.api_read_payload(request)
        archive = core.api_migration_path(str(data.get('archive') or ''))
        if str(data.get('confirm') or '').strip() != 'MIGRATE':
            raise HTTPException(status_code=400, detail='Для запуска введите MIGRATE')
        auth_method = str(data.get('auth_method') or 'password').strip()
        if auth_method not in ('password', 'key'):
            raise HTTPException(status_code=400, detail='Некорректный SSH auth method')
        payload = {
            'host': str(data.get('host') or '').strip(),
            'user': str(data.get('user') or 'root').strip() or 'root',
            'port': data.get('port') or 22,
            'auth_method': auth_method,
            'password': str(data.get('password') or ''),
            'private_key': str(data.get('private_key') or ''),
            'archive': archive.name,
            'install_dir': str(data.get('install_dir') or '/opt/3wg-panel').strip() or '/opt/3wg-panel',
            'repo_url': str(data.get('repo_url') or 'https://github.com/dblack-adminix/3wg-panel.git').strip(),
            'branch': str(data.get('branch') or 'dev').strip() or 'dev',
        }
        try:
            response = core.migration_runner_request('push', **payload)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        core.api_audit_log(
            request,
            user,
            'migration.push',
            'migration',
            archive.name,
            archive.name,
            {
                'host': payload['host'],
                'user': payload['user'],
                'port': payload['port'],
                'auth_method': auth_method,
                'archive': archive.name,
                'install_dir': payload['install_dir'],
                'repo_url': payload['repo_url'],
                'branch': payload['branch'],
            },
        )
        core.telegram_notify(
            "migration push запущен",
            [f"Target: {payload['user']}@{payload['host']}:{payload['port']}", f"Файл: {archive.name}", f"Кто: {user.get('username')}"],
        )
        return {'ok': True, 'runner': core.migration_runner_payload(), 'job': response.get('job') or core.migration_job_payload()}


    @app.get('/api/migration/{name}/download')
    def api_migration_download(name: str, user=Depends(core.api_require_admin)):
        path = core.api_migration_path(name)
        return FileResponse(path, filename=path.name, media_type='application/gzip')


    @app.delete('/api/migration/{name}')
    async def api_migration_delete(name: str, request: Request, user=Depends(core.api_require_admin)):
        path = core.api_migration_path(name)
        payload = core.api_migration_payload(path)
        path.unlink()
        core.api_audit_log(request, user, 'migration.delete', 'migration', payload['name'], payload['name'], {'size': payload['size']})
        return {'ok': True, 'deleted': payload['name'], 'bundles': core.api_list_migration_bundles()}
