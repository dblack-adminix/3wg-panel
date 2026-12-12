"""One private Unix socket per installation. Never accept Docker API requests."""
import base64
import functools
import inspect
import ipaddress
import json
import os
import socket
import socketserver
from pathlib import Path

SOCKET = '/broker/runtime.sock'
OPERATIONS = frozenset("""
    genkey genpsk pubkey server_pubkey read_server_config live_peers
    interface_listen_port docker_published_udp_port api_protocol_state
    protocol_check v10_protocol_health api_node_diagnostics_payload
    add_peer_live append_peer remove_peer change_protocol_port
    p2p_guard_status_for p2p_guard_apply_all _container_system_metric
    docker_container_metric _tool_run_in_protocol
""".split())
MUTATIONS = {'add_peer_live','append_peer','remove_peer','change_protocol_port','p2p_guard_apply_all'}


def validate(panel, name, args):
    if name not in OPERATIONS or not isinstance(args, dict):
        raise ValueError
    inspect.signature(getattr(panel, name)).bind(**args)
    if 'protocol' in args:
        cfg = panel.PROTOCOLS[args['protocol']]
    if name in ('_container_system_metric', 'docker_container_metric'):
        allowed = {p['container'] for p in panel.PROTOCOLS.values()}
        if args['name'] not in allowed | {panel.PANEL_CONTAINER, 'caddy-panel'}:
            raise ValueError
    for field in ('public_key', 'private_key', 'psk'):
        if field in args:
            key = args[field]
            decoded = base64.b64decode(key, validate=True)
            if len(decoded) != 32 or base64.b64encode(decoded).decode() != key:
                raise ValueError
    if name in ('add_peer_live', 'append_peer'):
        addr = ipaddress.ip_interface(args['ip_cidr'])
        if str(addr) != args['ip_cidr'] or addr.network.prefixlen != 32 or addr.ip not in ipaddress.ip_network(cfg['network'], strict=False):
            raise ValueError
        if name == 'append_peer':
            label = args['name']
            if not isinstance(label, str) or len(label) > 512 or any(ord(c)<32 for c in label):
                raise ValueError
    if name == 'change_protocol_port':
        if type(args['port']) is not int or not 1 <= args['port'] <= 65535:
            raise ValueError
    if name == 'p2p_guard_apply_all':
        settings = args['settings']
        if type(settings.get('enabled')) is not bool or settings.get('mode') not in ('soft','strict'):
            raise ValueError
        panel.p2p_guard_normalize_ports(settings.get('allow_udp_ports') or '53,123,443')
    if name == '_tool_run_in_protocol':
        cmd = args['command']
        target = panel._tool_target(cmd[-1])
        if cmd[:3] == ['ping','-n','-c']:
            expected = ['ping','-n','-c',str(max(1,min(10,int(cmd[3])))),'-W','2',target]
        else:
            expected = ['traceroute','-n','-w','2','-q','1','-m',str(max(3,min(30,int(cmd[7])))),target]
        if cmd != expected:
            raise ValueError


def dispatch(panel, name, args):
    validate(panel, name, args)
    try:
        return getattr(panel, name)(**args)
    finally:
        if name in MUTATIONS:
            panel.runtime_cache_clear()


def request(name, args):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(120)
        client.connect(SOCKET)
        client.sendall(json.dumps([name,args]).encode() + b'\n')
        with client.makefile('rb') as stream:
            response = json.loads(stream.readline(16 * 1024 * 1024))
    if not response['ok']:
        raise RuntimeError('Операция VPN не выполнена: ' + name)
    return response['result']


def remote(fn, panel):
    name = fn.__name__
    signature = inspect.signature(fn)

    @functools.wraps(fn)
    def call(*args, **kwargs):
        params = dict(signature.bind(*args, **kwargs).arguments)
        if name == '_tool_run_in_protocol' and not params['protocol']:
            return fn(*args, **kwargs)
        if name in ('remove_peer', 'change_protocol_port'):
            panel.backup_config(params['protocol'])
        if name == 'docker_published_udp_port':
            return panel.cache_value(('published_udp_port',params['protocol']), panel.PORT_CACHE_TTL_SECONDS,
                                     lambda: request(name, params))
        try:
            return request(name, params)
        finally:
            if name in MUTATIONS:
                panel.runtime_cache_clear()
    return call


def install(panel):
    for name in OPERATIONS:
        setattr(panel, name, remote(getattr(panel, name), panel))


def serve():
    import app as panel
    if os.getenv('PANEL_RUNTIME_BROKER') == '1':
        raise RuntimeError('Broker cannot run in client mode')
    for cfg in panel.PROTOCOLS.values():
        cfg['backup_dir'].mkdir(parents=True, exist_ok=True)
    path = Path(SOCKET)
    path.unlink(missing_ok=True)
    os.umask(0o077)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(5)
            try:
                line = self.rfile.readline(16384)
                if not line.endswith(b'\n'):
                    raise ValueError
                name, args = json.loads(line)
                result = dispatch(panel, name, args)
                reply = json.dumps({'ok': True, 'result': result})
            except Exception as exc:
                print('Rejected or failed runtime operation:', type(exc).__name__, flush=True)
                reply = '{"ok":false}'
            self.wfile.write(reply.encode() + b'\n')

    # Serialize changes to the protocol files and temporary key material.
    with socketserver.UnixStreamServer(SOCKET, Handler) as server:
        server.serve_forever()


if __name__ == '__main__':
    serve()
