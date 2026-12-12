from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi.responses import FileResponse
from fastapi.responses import HTMLResponse
from fastapi.responses import PlainTextResponse
from fastapi.responses import RedirectResponse
from pathlib import Path
import html
import io
import os
import qrcode
import re
import time


def register(app, core):
    def admin(user=Depends(core.auth)):
        if not user.get('is_admin'):
            raise HTTPException(403, 'Требуются права администратора')
        return user

    def owned_client(client_id, user):
        row = core.load_client(client_id)
        if not user.get('is_admin') and (not user.get('id') or row['owner_id'] != user['id']):
            raise HTTPException(404, 'Client not found')
        return row

    @app.get("/client/{client_id}", response_class=HTMLResponse)
    def client_view(client_id: int, user=Depends(core.auth)):
        c = owned_client(client_id, user)
        p = core.PROTOCOLS[c["protocol"]]
        conf = core.read_conf(c)

        qr_block = ""

        if c["protocol"] == "amneziawg":
            qr_block = f"""
    <div class="qrgrid">
      <div class="qrbox">
        <h2>QR для AmneziaWG app</h2>
        <p class="muted">Native .conf. Если QR не примется — скачай .conf и импортируй файлом.</p>
        <img src="/client/{client_id}/qr/native">
        <p>
          <a class="btn" href="/client/{client_id}/download">Скачать .conf</a>
          <a class="btn btn2" href="/client/{client_id}/qr/native">Открыть QR</a>
        </p>
      </div>

      <div class="qrbox">
        <h2>QR для AmneziaVPN app</h2>
        <p class="muted">Специальный payload для AmneziaVPN. Дополнительно можно скачать .vpn ключ.</p>
        <img src="/client/{client_id}/qr/amnezia-vpn">
        <p>
          <a class="btn" href="/client/{client_id}/download-vpn">Скачать .vpn</a>
          <a class="btn btn2" href="/client/{client_id}/qr/amnezia-vpn">Открыть QR</a>
        </p>
      </div>
    </div>
    """
        else:
            qr_block = f"""
    <div class="qrgrid">
      <div class="qrbox">
        <h2>QR для WireGuard app</h2>
        <p>Native .conf для WireGuard.</p>
        <img src="/client/{client_id}/qr/native">
        <p>
          <a class="btn" href="/client/{client_id}/download">Скачать .conf</a>
          <a class="btn btn2" href="/client/{client_id}/qr/native">Открыть QR</a>
        </p>
      </div>
    </div>
    """

        body = f"""
    <h1>{html.escape(c["name"])} — {html.escape(p["title"])}</h1>

    <div class="card">
    <p>IP: <code>{html.escape(c["ip_cidr"])}</code></p>
    <p>Endpoint: <code>{html.escape(core.VPN_ENDPOINT_HOST)}:{html.escape(p["port"])}</code></p>
    <p>
    <a class="btn btn2" href="/">Назад</a>
    <a class="btn btn2" href="/raw/{c["protocol"]}">Статус протокола</a>
    </p>
    </div>

    {qr_block}

    <div class="card">
    <h2>Конфиг</h2>
    <pre>{html.escape(conf)}</pre>
    </div>
    """
        return HTMLResponse(page(f"{c['name']} {p['title']}", body))


    @app.post("/client/{client_id}/delete")
    def delete_client_route(client_id: int, user=Depends(core.auth)):
        c = owned_client(client_id, user)

        try:
            core.remove_peer(c["protocol"], c["public_key"])

            with core.db() as conn:
                conn.execute(
                    "UPDATE clients SET enabled = 0, deleted_at = ? WHERE id = ?",
                    (int(time.time()), client_id),
                )
                conn.commit()

            conf_path = Path(c["config_path"])
            if conf_path.exists():
                conf_path.rename(conf_path.with_suffix(conf_path.suffix + f".deleted.{int(time.time())}"))

        except Exception as e:
            return HTMLResponse(
                page("Ошибка удаления", f"<h1>Ошибка удаления</h1><pre>{html.escape(str(e))}</pre><a class='btn' href='/'>Назад</a>"),
                status_code=500,
            )

        return RedirectResponse("/", status_code=303)


    @app.post("/peer/delete")
    async def delete_existing_peer_route(request: Request, user=Depends(admin)):
        form = await request.form()
        protocol = str(form.get("protocol", ""))
        public_key = str(form.get("public_key", ""))

        if protocol not in core.PROTOCOLS or not public_key:
            return HTMLResponse(
                page("Ошибка", "<h1>Неверные данные</h1><a class='btn' href='/'>Назад</a>"),
                status_code=400,
            )

        try:
            core.remove_peer(protocol, public_key)

            with core.db() as conn:
                conn.execute(
                    "UPDATE clients SET enabled = 0, deleted_at = ? WHERE protocol = ? AND public_key = ?",
                    (int(time.time()), protocol, public_key),
                )
                conn.commit()

        except Exception as e:
            return HTMLResponse(
                page("Ошибка удаления", f"<h1>Ошибка удаления</h1><pre>{html.escape(str(e))}</pre><a class='btn' href='/'>Назад</a>"),
                status_code=500,
            )

        return RedirectResponse("/", status_code=303)


    @app.get("/client/{client_id}/download")
    def download(client_id: int, user=Depends(core.auth)):
        c = owned_client(client_id, user)
        filename = f"{core.slugify(c['name'])}_{c['protocol']}.conf"
        disposition = FileResponse(c["config_path"], filename=filename, media_type="application/octet-stream").headers['content-disposition']
        return Response(core.read_conf(c), media_type="application/octet-stream", headers={"Content-Disposition": disposition})


    @app.get("/client/{client_id}/download-vpn")
    def download_vpn(client_id: int, user=Depends(core.auth)):
        c = owned_client(client_id, user)
        payload = core.build_amnezia_vpn_payload(c)
        content = "vpn://" + payload + "\n"
        filename = f"{core.slugify(c['name'])}_amnezia_config.vpn"
        return Response(
            content=content.encode("utf-8"),
            media_type="text/plain",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )


    @app.get("/client/{client_id}/qr/native")
    def qr_native(client_id: int, user=Depends(core.auth)):
        c = owned_client(client_id, user)
        return core.png_qr(core.read_conf(c))


    @app.get("/client/{client_id}/qr/amnezia-vpn")
    def qr_amnezia_vpn(client_id: int, user=Depends(core.auth)):
        c = owned_client(client_id, user)
        payload = core.build_amnezia_vpn_payload(c)
        return core.png_qr(payload)


    # 3WG V7 QR PNG DOWNLOAD ROUTES

    def png_qr_download(payload: str, filename: str):
        try:
            img = qrcode.make(payload)
        except (qrcode.exceptions.DataOverflowError, ValueError):
            raise HTTPException(413, 'Конфигурация слишком велика для QR. Скачайте и импортируйте .conf файлом.')
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return Response(
            content=buf.getvalue(),
            media_type="image/png",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )


    @app.get("/client/{client_id}/qr/native/download")
    def qr_native_download(client_id: int, user=Depends(core.auth)):
        c = owned_client(client_id, user)
        filename = f"{core.slugify(c['name'])}_{c['protocol']}_qr.png"
        return png_qr_download(core.read_conf(c), filename)


    @app.get("/client/{client_id}/qr/amnezia-vpn/download")
    def qr_amnezia_vpn_download(client_id: int, user=Depends(core.auth)):
        c = owned_client(client_id, user)
        payload = core.build_amnezia_vpn_payload(c)
        filename = f"{core.slugify(c['name'])}_amnezia_vpn_qr.png"
        return png_qr_download(payload, filename)


    @app.get("/health")
    def health():
        return {"status": "ok"}


    # =========================
    # 3WG PATCH: Pretty status modal
    # =========================



    def parse_show_output(raw: str):
        iface = {
            "name": "-",
            "public_key": "-",
            "listening_port": "-",
            "params": {},
        }
        peers = []
        current = None

        for line in raw.splitlines():
            s = line.strip()
            if not s:
                continue

            if s.startswith("interface:"):
                iface["name"] = s.split(":", 1)[1].strip()
                current = None
                continue

            if s.startswith("peer:"):
                current = {
                    "public_key": s.split(":", 1)[1].strip(),
                    "endpoint": "-",
                    "allowed_ips": "-",
                    "latest_handshake": "-",
                    "transfer": "-",
                }
                peers.append(current)
                continue

            if current is None:
                if s.startswith("public key:"):
                    iface["public_key"] = s.split(":", 1)[1].strip()
                elif s.startswith("listening port:"):
                    iface["listening_port"] = s.split(":", 1)[1].strip()
                elif ":" in s:
                    k, v = s.split(":", 1)
                    k = k.strip()
                    v = v.strip()
                    if k in ["jc", "jmin", "jmax", "s1", "s2", "s3", "s4", "h1", "h2", "h3", "h4"]:
                        iface["params"][k] = v
            else:
                if s.startswith("endpoint:"):
                    current["endpoint"] = s.split(":", 1)[1].strip()
                elif s.startswith("allowed ips:"):
                    current["allowed_ips"] = s.split(":", 1)[1].strip()
                elif s.startswith("latest handshake:"):
                    current["latest_handshake"] = s.split(":", 1)[1].strip()
                elif s.startswith("transfer:"):
                    current["transfer"] = s.split(":", 1)[1].strip()

        return iface, peers


    def render_pretty_status(protocol: str) -> str:
        p = core.proto(protocol)
        title = p["title"]
        raw = core.exec_c(p["container"], [p["tool"], "show", p["interface"]])
        iface, peers = parse_show_output(raw)

        param_html = ""
        if iface["params"]:
            for k, v in iface["params"].items():
                param_html += f"""
                <div class="st-mini">
                  <span>{html.escape(k)}</span>
                  <b>{html.escape(v)}</b>
                </div>
                """

        peer_rows = ""
        for peer in peers:
            active = peer["endpoint"] != "-"
            dot_class = "dot-green" if active else ""
            status_text = "ACTIVE" if active else "не подключался"

            peer_rows += f"""
            <tr>
              <td>
                <span class="dot {dot_class}"></span>
                <b>{status_text}</b>
              </td>
              <td><code>{html.escape(core.short_key(peer["public_key"]))}</code></td>
              <td><code>{html.escape(peer["allowed_ips"])}</code></td>
              <td>{html.escape(peer["endpoint"])}</td>
              <td>{html.escape(peer["latest_handshake"])}</td>
              <td>{html.escape(peer["transfer"])}</td>
            </tr>
            """

        if not peer_rows:
            peer_rows = '<tr><td colspan="6" class="muted">Peer-ов нет</td></tr>'

        return f"""
        <div class="modal-title-row">
          <div>
            <h2>{html.escape(title)} status</h2>
            <p class="muted">Команда: <code>{html.escape(p["tool"])} show {html.escape(p["interface"])}</code></p>
          </div>
          <div>
            <a class="btn btn2" target="_blank" href="/raw/{html.escape(protocol)}">Открыть raw</a>
          </div>
        </div>

        <div class="status-grid">
          <div class="st-card">
            <div class="st-label">Interface</div>
            <div class="st-value">{html.escape(iface["name"])}</div>
          </div>
          <div class="st-card">
            <div class="st-label">Port</div>
            <div class="st-value">{html.escape(iface["listening_port"])}</div>
          </div>
          <div class="st-card">
            <div class="st-label">Container</div>
            <div class="st-value">{html.escape(p["container"])}</div>
          </div>
          <div class="st-card">
            <div class="st-label">Public key</div>
            <div class="st-value"><code>{html.escape(core.short_key(iface["public_key"]))}</code></div>
          </div>
        </div>

        {"<div class='mask-grid'>" + param_html + "</div>" if param_html else ""}

        <h3>Peer'ы</h3>
        <div class="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Статус</th>
                <th>Public key</th>
                <th>Allowed IP</th>
                <th>Endpoint</th>
                <th>Handshake</th>
                <th>Transfer</th>
              </tr>
            </thead>
            <tbody>
              {peer_rows}
            </tbody>
          </table>
        </div>

        <details class="raw-box">
          <summary>Показать raw вывод</summary>
          <pre>{html.escape(raw)}</pre>
        </details>
        """


    # =========================
    # 3WG UI THEME V3
    # =========================

    @app.get("/theme.css")
    def theme_css():
        return PlainTextResponse(r"""
:root {
  --neo-bg: #000000;
  --neo-bg2: #0a0a0a;
  --neo-sidebar: #070707;
  --neo-card: #0d0d0d;
  --neo-card2: #111111;
  --neo-border: #262626;
  --neo-border2: #333333;
  --neo-text: #ffffff;
  --neo-muted: #999999;
  --neo-muted2: #666666;
  --neo-green: #c8ff00;
  --neo-green2: #a3d100;
  --neo-cyan: #ff8c00;
  --neo-blue: #ff8c00;
  --neo-red: #ff5b73;
  --neo-red2: #4a121d;
  --neo-yellow: #ff8c00;
  --neo-orange: #ff8c00;
  --neo-shadow: 0 18px 70px rgba(0,0,0,.38);
}

html {
  background: var(--neo-bg);
}

body {
  background:
    radial-gradient(circle at 20% -10%, rgba(255,140,0,.08), transparent 32%),
    radial-gradient(circle at 100% 0%, rgba(200,255,0,.06), transparent 28%),
    linear-gradient(180deg, #000000 0%, #0a0a0a 100%) !important;
  color: var(--neo-text) !important;
  min-height: 100vh;
}

.wrap {
  max-width: none !important;
  margin-left: 250px !important;
  padding: 22px 26px 42px !important;
}

.neo-sidebar {
  position: fixed;
  inset: 0 auto 0 0;
  width: 230px;
  background:
    linear-gradient(180deg, rgba(7,7,7,.98), rgba(5,5,5,.98)),
    radial-gradient(circle at top, rgba(255,140,0,.08), transparent 38%);
  border-right: 1px solid rgba(51,51,51,.75);
  z-index: 1000;
  padding: 18px 14px;
  box-shadow: 18px 0 60px rgba(0,0,0,.25);
}

.neo-brand {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 6px 8px 22px;
  border-bottom: 1px dashed rgba(255,140,0,.18);
  margin-bottom: 18px;
}

.neo-brand-mark {
  width: 34px;
  height: 34px;
  border-radius: 11px;
  display: grid;
  place-items: center;
  background: rgba(200,255,0,.1);
  color: var(--neo-green);
  border: 1px solid rgba(200,255,0,.35);
  font-weight: 900;
  box-shadow: 0 0 22px rgba(200,255,0,.12);
}

.neo-brand-title {
  font-size: 20px;
  font-weight: 900;
  letter-spacing: .04em;
}

.neo-brand-sub {
  font-size: 11px;
  color: var(--neo-muted);
  margin-top: 1px;
}

.neo-section {
  margin: 18px 8px 8px;
  color: var(--neo-muted2);
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: .16em;
  font-weight: 900;
}

.neo-nav a {
  display: flex;
  align-items: center;
  gap: 11px;
  min-height: 39px;
  padding: 0 12px;
  border-radius: 11px;
  color: #cccccc;
  text-decoration: none;
  font-weight: 700;
  font-size: 14px;
  margin-bottom: 4px;
  border: 1px solid transparent;
}

.neo-nav a:hover,
.neo-nav a.active {
  background: rgba(200,255,0,.08);
  border-color: rgba(200,255,0,.22);
  color: #f5ffe0;
}

.neo-nav .ico {
  width: 20px;
  color: var(--neo-cyan);
  text-align: center;
}

.neo-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
}

.neo-title {
  display: flex;
  align-items: center;
  gap: 13px;
}

.neo-title-badge {
  display: grid;
  place-items: center;
  width: 42px;
  height: 42px;
  border-radius: 14px;
  background: rgba(255,140,0,.08);
  border: 1px solid rgba(255,140,0,.25);
  color: var(--neo-cyan);
  font-weight: 900;
}

.neo-top-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.neo-round {
  width: 39px;
  height: 39px;
  border-radius: 13px;
  display: grid;
  place-items: center;
  background: rgba(17,26,38,.86);
  border: 1px solid rgba(51,51,51,.9);
  color: var(--neo-text);
  box-shadow: 0 10px 30px rgba(0,0,0,.18);
}

h1 {
  font-size: 25px !important;
  margin: 0 0 2px !important;
  letter-spacing: .04em;
}

h2 {
  font-size: 20px !important;
  letter-spacing: .02em;
}

.card,
.stat,
.qrbox,
.st-card {
  background:
    linear-gradient(180deg, rgba(18,27,40,.94), rgba(12,19,29,.94)) !important;
  border: 1px solid rgba(51,51,51,.75) !important;
  box-shadow: var(--neo-shadow) !important;
}

.card {
  border-radius: 18px !important;
  padding: 18px !important;
}

.grid {
  gap: 12px !important;
  margin-bottom: 16px !important;
}

.stat {
  min-height: 78px;
  border-radius: 15px !important;
  position: relative;
  overflow: hidden;
}

.stat::after {
  content: "";
  position: absolute;
  inset: auto 14px 10px auto;
  width: 40px;
  height: 40px;
  border-radius: 14px;
  background: rgba(200,255,0,.08);
  border: 1px solid rgba(200,255,0,.18);
}

.stat .n {
  color: var(--neo-green) !important;
  font-size: 24px !important;
  text-shadow: 0 0 18px rgba(200,255,0,.22);
}

.stat .l {
  color: var(--neo-muted) !important;
  font-size: 12px !important;
}

input[type=text],
input[type=password],
input {
  background: #09111c !important;
  border: 1px solid rgba(70,88,110,.8) !important;
  color: var(--neo-text) !important;
  border-radius: 12px !important;
  transition: .18s ease;
}

input:focus {
  border-color: rgba(255,140,0,.65) !important;
  box-shadow: 0 0 0 4px rgba(255,140,0,.08) !important;
}

button,
.btn {
  border-radius: 12px !important;
  font-weight: 900 !important;
  transition: .16s ease;
}

button:hover,
.btn:hover {
  transform: translateY(-1px);
  filter: brightness(1.06);
}

table {
  border-collapse: separate !important;
  border-spacing: 0 8px !important;
}

thead th {
  border-bottom: 0 !important;
  color: #94a6bb !important;
  font-size: 12px !important;
  text-transform: uppercase;
  letter-spacing: .04em;
}

tbody tr {
  background: rgba(7,7,7,.66);
  border: 1px solid rgba(51,51,51,.55);
}

tbody tr:hover {
  background: rgba(14,26,39,.96) !important;
}

tbody td {
  border-bottom: 1px solid rgba(51,51,51,.45) !important;
  padding: 13px 10px !important;
}

tbody td:first-child {
  border-left: 1px solid rgba(51,51,51,.45);
  border-radius: 12px 0 0 12px;
}

tbody td:last-child {
  border-right: 1px solid rgba(51,51,51,.45);
  border-radius: 0 12px 12px 0;
}

code {
  background: #070d15 !important;
  border: 1px solid rgba(51,51,51,.72) !important;
  color: #e8f3ff !important;
  border-radius: 9px !important;
}

.proto {
  border-radius: 999px !important;
  font-size: 12px;
  letter-spacing: .03em;
}

.proto-awg {
  background: rgba(255,140,0,.11) !important;
  color: #42e4ff !important;
  border: 1px solid rgba(255,140,0,.22);
}

.proto-wg {
  background: rgba(200,255,0,.11) !important;
  color: #55ffb5 !important;
  border: 1px solid rgba(200,255,0,.22);
}

.ok {
  color: var(--neo-green) !important;
}

.dot {
  width: 10px !important;
  height: 10px !important;
  vertical-align: middle;
}

.dot-green {
  background: var(--neo-green) !important;
  box-shadow: 0 0 18px rgba(200,255,0,.62) !important;
}

.btn.icon-btn,
button.icon-btn {
  width: 38px !important;
  height: 38px !important;
  padding: 0 !important;
  margin: 0 4px !important;
  display: inline-grid !important;
  place-items: center !important;
  border-radius: 13px !important;
  font-size: 17px !important;
  line-height: 1 !important;
  color: var(--neo-text) !important;
  background: rgba(26,38,54,.95) !important;
  border: 1px solid rgba(70,88,110,.82) !important;
  box-shadow: 0 8px 22px rgba(0,0,0,.22);
}

.btn.icon-open {
  color: #121820 !important;
  background: var(--neo-orange) !important;
  border-color: rgba(244,163,64,.75) !important;
}

.btn.icon-delete,
button.icon-delete {
  background: rgba(74,18,29,.95) !important;
  color: #ffd2d8 !important;
  border-color: rgba(255,91,115,.42) !important;
}

.btn.icon-status {
  background: rgba(255,140,0,.10) !important;
  color: #54e8ff !important;
  border-color: rgba(255,140,0,.28) !important;
}

form[method="post"] {
  margin: 0;
}

.card:has(table) {
  overflow-x: auto;
}

.qrgrid {
  gap: 16px !important;
}

.qrbox img {
  border-radius: 16px !important;
  box-shadow: 0 18px 60px rgba(0,0,0,.25);
}

.modal-window {
  border-radius: 20px !important;
  border: 1px solid rgba(51,51,51,.9) !important;
  background: #0a111b !important;
}

.modal-head {
  background: #111b29 !important;
}

.raw-box {
  background: rgba(7,13,21,.86) !important;
}

::-webkit-scrollbar {
  width: 9px;
  height: 9px;
}

::-webkit-scrollbar-thumb {
  background: #26364a;
  border-radius: 999px;
}

::-webkit-scrollbar-track {
  background: #08101a;
}

.neo-pulse {
  animation: neoPulse 2.2s infinite;
}

@keyframes neoPulse {
  0% { box-shadow: 0 0 0 0 rgba(200,255,0,.26); }
  70% { box-shadow: 0 0 0 9px rgba(200,255,0,0); }
  100% { box-shadow: 0 0 0 0 rgba(200,255,0,0); }
}

@media (max-width: 1000px) {
  .neo-sidebar {
    display: none;
  }

  .wrap {
    margin-left: 0 !important;
    padding: 16px !important;
  }

  .neo-topbar {
    align-items: flex-start;
    flex-direction: column;
  }

  table {
    font-size: 12px !important;
  }
}
""", media_type="text/css")


    @app.get("/theme.js")
    def theme_js():
        return PlainTextResponse(r"""
(function () {
  function ready(fn) {
    if (document.readyState !== 'loading') fn();
    else document.addEventListener('DOMContentLoaded', fn);
  }

  ready(function () {
    if (!document.querySelector('.neo-sidebar')) {
      const sidebar = document.createElement('aside');
      sidebar.className = 'neo-sidebar';
      sidebar.innerHTML = `
        <div class="neo-brand">
          <div class="neo-brand-mark">3</div>
          <div>
            <div class="neo-brand-title">3WG</div>
            <div class="neo-brand-sub">CORE PLATFORM</div>
          </div>
        </div>

        <div class="neo-section">Обзор</div>
        <nav class="neo-nav">
          <a class="active" href="/"><span class="ico">⌂</span><span>Главная</span></a>
          <a href="/"><span class="ico">◉</span><span>Клиенты</span></a>
          <a href="#" data-status="wireguard"><span class="ico">≋</span><span>WG status</span></a>
          <a href="#" data-status="amneziawg"><span class="ico">✦</span><span>AWG status</span></a>
        </nav>

        <div class="neo-section">Управление</div>
        <nav class="neo-nav">
          <a href="/logout"><span class="ico">⇢</span><span>Выход</span></a>
        </nav>
      `;
      document.body.prepend(sidebar);
    }

    const wrap = document.querySelector('.wrap');
    if (wrap && !document.querySelector('.neo-topbar')) {
      const oldH1 = wrap.querySelector('h1');
      const title = oldH1 ? oldH1.textContent.trim() : '3WG Core';
      if (oldH1) oldH1.remove();

      const top = document.createElement('div');
      top.className = 'neo-topbar';
      top.innerHTML = `
        <div class="neo-title">
          <div class="neo-title-badge neo-pulse">3WG</div>
          <div>
            <h1>${title}</h1>
            <div class="muted">WireGuard & AmneziaWG Management Platform</div>
          </div>
        </div>
        <div class="neo-top-actions">
          <button class="neo-round" title="WG status" data-status="wireguard">WG</button>
          <button class="neo-round" title="AWG status" data-status="amneziawg">AWG</button>
          <a class="neo-round" title="Logout" href="/logout">⇢</a>
        </div>
      `;
      wrap.prepend(top);
    }

    function iconize() {
      document.querySelectorAll('a.btn, button.btn').forEach(function (el) {
        const text = (el.textContent || '').trim().toLowerCase();

        if (text.includes('открыть')) {
          el.classList.add('icon-btn', 'icon-open');
          el.setAttribute('title', 'Открыть');
          el.innerHTML = '↗';
        }

        if (text.includes('удалить')) {
          el.classList.add('icon-btn', 'icon-delete');
          el.setAttribute('title', 'Удалить');
          el.innerHTML = '🗑';
        }

        if (text.includes('wg show')) {
          el.classList.add('icon-btn', 'icon-status');
          el.setAttribute('title', 'WG status');
          el.innerHTML = 'WG';
        }

        if (text.includes('awg show')) {
          el.classList.add('icon-btn', 'icon-status');
          el.setAttribute('title', 'AWG status');
          el.innerHTML = 'AWG';
        }
      });

      document.querySelectorAll('button[type="submit"]').forEach(function (el) {
        const text = (el.textContent || '').trim().toLowerCase();
        if (text.includes('создать peer')) {
          el.innerHTML = '＋ Создать клиента';
        }
      });
    }

    iconize();

    document.addEventListener('click', function (e) {
      const statusBtn = e.target.closest('[data-status]');
      if (!statusBtn) return;

      e.preventDefault();
      const protocol = statusBtn.getAttribute('data-status');

      if (typeof openStatusModal === 'function') {
        openStatusModal(protocol);
      } else {
        window.location.href = '/raw/' + protocol;
      }
    });
  });
})();
""", media_type="application/javascript")


    # =========================
    # 3WG UI V5 CLEAN OVERRIDE
    # =========================

    def page(title: str, body: str) -> str:
        title_esc = html.escape(title)

        try:
            clean_body = re.sub(r'^\s*<h1>.*?</h1>\s*', '', body, count=1, flags=re.S)
        except Exception:
            clean_body = body

        template = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<meta name="viewport" content="width=device-width, initial-scale=1">

<style>
:root {
  --bg: #000000;
  --bg-2: #0b111a;
  --side: #070b11;
  --panel: #101821;
  --panel-2: #0c131c;
  --row: #09111a;
  --row-hover: #0e1925;
  --border: #243140;
  --border-2: #333333;
  --text: #ffffff;
  --muted: #8493a8;
  --muted-2: #5f6f82;
  --green: #19e99a;
  --cyan: #20d7ff;
  --orange: #f5a33b;
  --red: #f35e74;
  --red-bg: #35111a;
  --blue-bg: #101f32;
  --radius: 7px;
  --radius-sm: 5px;
}

* {
  box-sizing: border-box;
}

html,
body {
  margin: 0;
  min-height: 100vh;
  background:
    radial-gradient(circle at 26% -12%, rgba(32, 215, 255, .07), transparent 30%),
    radial-gradient(circle at 100% 0%, rgba(25, 233, 154, .045), transparent 28%),
    linear-gradient(180deg, #070707, #091018);
  color: var(--text);
  font-family: Inter, "Segoe UI", Arial, sans-serif;
  font-size: 14px;
  line-height: 1.35;
}

a {
  color: inherit;
}

.neo-sidebar {
  position: fixed;
  left: 0;
  top: 0;
  bottom: 0;
  width: 218px;
  background: linear-gradient(180deg, rgba(8,13,20,.98), rgba(5,8,13,.98));
  border-right: 1px solid rgba(51,51,51,.65);
  z-index: 1000;
  padding: 14px 10px;
}

.neo-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 6px 16px;
  margin-bottom: 12px;
  border-bottom: 1px dashed rgba(32,215,255,.14);
}

.neo-logo {
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border-radius: 6px;
  background: rgba(25,233,154,.09);
  color: var(--green);
  border: 1px solid rgba(25,233,154,.25);
  font-size: 13px;
  font-weight: 900;
}

.neo-brand-title {
  font-size: 20px;
  line-height: 1;
  font-weight: 900;
  letter-spacing: .03em;
}

.neo-brand-sub {
  font-size: 10px;
  color: var(--muted);
  margin-top: 3px;
  letter-spacing: .06em;
}

.neo-section {
  margin: 16px 7px 7px;
  color: var(--muted-2);
  font-size: 10px;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: .14em;
}

.neo-nav a {
  min-height: 34px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 10px;
  margin-bottom: 4px;
  border-radius: 6px;
  text-decoration: none;
  color: #b9c7d9;
  font-size: 13px;
  font-weight: 700;
  border: 1px solid transparent;
}

.neo-nav a:hover,
.neo-nav a.active {
  background: rgba(25,233,154,.065);
  border-color: rgba(25,233,154,.18);
  color: #f0fff9;
}

.neo-nav .ico {
  width: 18px;
  height: 18px;
  display: inline-grid;
  place-items: center;
  color: var(--cyan);
}

.neo-nav svg,
.neo-round svg,
.icon-btn svg {
  width: 16px;
  height: 16px;
  display: block;
  stroke: currentColor;
  stroke-width: 2;
  fill: none;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.wrap {
  max-width: none !important;
  margin-left: 218px !important;
  padding: 16px 22px 36px !important;
}

.neo-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  margin-bottom: 14px;
}

.neo-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

.neo-title-icon {
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  border-radius: 6px;
  background: rgba(32,215,255,.07);
  color: var(--cyan);
  border: 1px solid rgba(32,215,255,.22);
  font-size: 11px;
  font-weight: 900;
}

.neo-title h1 {
  margin: 0;
  font-size: 22px;
  letter-spacing: .03em;
  line-height: 1;
}

.neo-sub {
  color: var(--muted);
  font-size: 12px;
  margin-top: 4px;
}

.neo-actions {
  display: flex;
  align-items: center;
  gap: 7px;
}

.neo-round {
  height: 32px;
  min-width: 32px;
  padding: 0 9px;
  display: inline-grid;
  place-items: center;
  border-radius: 6px;
  background: rgba(16,24,33,.92);
  color: var(--text);
  border: 1px solid rgba(51,51,51,.85);
  text-decoration: none;
  font-weight: 900;
  font-size: 11px;
  cursor: pointer;
}

.neo-round:hover {
  background: rgba(32,215,255,.09);
  color: #67eaff;
}

h1 {
  font-size: 22px;
}

h2 {
  font-size: 18px !important;
  margin: 0 0 14px !important;
  letter-spacing: .01em;
}

.card,
.stat,
.qrbox,
.st-card {
  background: linear-gradient(180deg, rgba(16,24,33,.96), rgba(12,19,28,.96)) !important;
  border: 1px solid rgba(51,51,51,.72) !important;
  box-shadow: none !important;
}

.card {
  border-radius: var(--radius) !important;
  padding: 16px !important;
  margin-bottom: 14px !important;
}

.grid {
  display: grid !important;
  grid-template-columns: repeat(4, minmax(170px, 1fr)) !important;
  gap: 10px !important;
  margin-bottom: 14px !important;
}

.stat {
  min-height: 66px;
  border-radius: var(--radius) !important;
  position: relative;
  overflow: hidden;
  padding: 13px 14px !important;
}

.stat::after {
  content: "";
  position: absolute;
  right: 13px;
  top: 50%;
  transform: translateY(-50%);
  width: 26px;
  height: 26px;
  border-radius: 6px;
  background: rgba(25,233,154,.055);
  border: 1px solid rgba(25,233,154,.14);
}

.stat .n {
  color: var(--green) !important;
  font-size: 21px !important;
  line-height: 1 !important;
  text-shadow: none !important;
}

.stat .l {
  color: var(--muted) !important;
  font-size: 11px !important;
  margin-top: 8px !important;
}

input[type=text],
input[type=password],
input {
  height: 34px;
  background: #080f17 !important;
  border: 1px solid rgba(70,88,110,.76) !important;
  color: var(--text) !important;
  border-radius: 5px !important;
  outline: none !important;
  padding: 0 10px !important;
  font-size: 13px !important;
}

input[type=checkbox] {
  width: 14px;
  height: 14px;
  vertical-align: -2px;
}

input:focus {
  border-color: rgba(32,215,255,.62) !important;
  box-shadow: 0 0 0 2px rgba(32,215,255,.07) !important;
}

button,
.btn {
  border-radius: 6px !important;
  font-weight: 800 !important;
  transition: .12s ease;
  border: 1px solid transparent;
}

button:hover,
.btn:hover {
  transform: none !important;
  filter: brightness(1.06);
}

table {
  width: 100%;
  border-collapse: collapse !important;
  border-spacing: 0 !important;
  table-layout: fixed;
  font-size: 13px;
}

thead th {
  color: #94a6bb !important;
  font-size: 11px !important;
  text-transform: uppercase;
  letter-spacing: .045em;
  padding: 9px 9px !important;
  border-bottom: 1px solid rgba(51,51,51,.72) !important;
  white-space: nowrap;
}

tbody tr {
  background: transparent !important;
}

tbody tr:hover {
  background: rgba(14,25,37,.62) !important;
}

tbody td {
  border-bottom: 1px solid rgba(51,51,51,.48) !important;
  padding: 10px 9px !important;
  vertical-align: middle;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

tbody td:first-child {
  width: 54px;
}

tbody td:nth-child(2) {
  width: 210px;
  white-space: normal;
  overflow: visible;
}

tbody td:nth-child(3) {
  width: 120px;
}

tbody td:nth-child(4) {
  width: 120px;
}

tbody td:nth-child(5) {
  width: 115px;
}

tbody td:nth-child(6) {
  width: 190px;
}

tbody td:nth-child(7) {
  width: 165px;
}

tbody td:nth-last-child(1) {
  width: 96px;
  text-align: right;
  overflow: visible;
}

tbody td:nth-last-child(2),
tbody td:nth-last-child(3) {
  width: 105px;
}

code {
  background: #070d15 !important;
  border: 1px solid rgba(51,51,51,.72) !important;
  color: #e8f3ff !important;
  border-radius: 5px !important;
  padding: 2px 6px !important;
  font-size: 12px;
}

pre {
  background: #070d15 !important;
  border: 1px solid rgba(51,51,51,.72) !important;
  border-radius: 6px !important;
  padding: 12px !important;
  line-height: 1.45;
}

.muted {
  color: var(--muted) !important;
  font-size: 12px;
}

.ok {
  color: var(--green) !important;
  font-weight: 900 !important;
}

.bad {
  color: var(--red) !important;
}

.proto {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 82px;
  border-radius: 5px !important;
  font-size: 11px;
  letter-spacing: .02em;
  padding: 4px 8px !important;
  font-weight: 900;
}

.proto-awg {
  background: rgba(32,215,255,.10) !important;
  color: #42e4ff !important;
  border: 1px solid rgba(32,215,255,.20);
}

.proto-wg {
  background: rgba(25,233,154,.10) !important;
  color: #55ffb5 !important;
  border: 1px solid rgba(25,233,154,.20);
}

.dot {
  width: 8px !important;
  height: 8px !important;
  margin-right: 7px !important;
  vertical-align: 1px;
}

.dot-green {
  background: var(--green) !important;
  box-shadow: 0 0 10px rgba(25,233,154,.52) !important;
}

form[method="post"] {
  display: inline-block;
  margin: 0;
}

.btn.icon-btn,
button.icon-btn {
  width: 30px !important;
  height: 30px !important;
  padding: 0 !important;
  margin: 0 0 0 5px !important;
  display: inline-grid !important;
  place-items: center !important;
  border-radius: 6px !important;
  color: var(--text) !important;
  background: rgba(20,30,42,.95) !important;
  border: 1px solid rgba(70,88,110,.76) !important;
  text-decoration: none !important;
  vertical-align: middle;
}

.btn.icon-open {
  color: #111820 !important;
  background: var(--orange) !important;
  border-color: rgba(244,163,64,.65) !important;
}

.btn.icon-delete,
button.icon-delete {
  background: rgba(53,17,26,.95) !important;
  color: #ffd2d8 !important;
  border-color: rgba(243,94,116,.38) !important;
}

.btn.icon-status {
  background: rgba(32,215,255,.08) !important;
  color: #54e8ff !important;
  border-color: rgba(32,215,255,.25) !important;
  width: auto !important;
  min-width: 42px !important;
  padding: 0 8px !important;
  font-size: 11px !important;
}

.qrgrid {
  gap: 12px !important;
}

.qrbox {
  border-radius: 7px !important;
}

.qrbox img {
  border-radius: 6px !important;
  box-shadow: none !important;
}

.modal-bg {
  display: none;
  position: fixed;
  inset: 0;
  background: rgba(0,0,0,.72);
  z-index: 2000;
  padding: 22px;
  overflow: auto;
}

.modal-bg.open {
  display: block;
}

.modal-window {
  max-width: 1280px;
  margin: 18px auto;
  background: #0a111a;
  border: 1px solid rgba(51,51,51,.9);
  border-radius: 8px;
  box-shadow: 0 20px 70px rgba(0,0,0,.56);
  overflow: hidden;
}

.modal-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  background: #111a25;
  border-bottom: 1px solid var(--border);
}

.modal-head b {
  font-size: 16px;
}

.modal-body {
  padding: 16px;
}

.modal-close {
  background: #202d40;
  color: #fff;
  border: 1px solid #3b465f;
  border-radius: 5px;
  padding: 7px 10px;
  cursor: pointer;
  font-weight: 800;
}

.modal-title-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  margin-bottom: 14px;
}

.modal-title-row h2 {
  margin-bottom: 6px !important;
}

.status-grid {
  display: grid !important;
  grid-template-columns: repeat(4, minmax(180px, 1fr)) !important;
  gap: 10px !important;
  margin-bottom: 14px !important;
}

.st-card {
  border-radius: 6px !important;
  padding: 12px !important;
}

.st-label {
  font-size: 10px !important;
  color: var(--muted) !important;
  text-transform: uppercase;
  letter-spacing: .08em;
}

.st-value {
  font-size: 14px !important;
  margin-top: 6px !important;
  word-break: break-all;
}

.mask-grid {
  display: grid !important;
  grid-template-columns: repeat(6, minmax(110px, 1fr)) !important;
  gap: 8px !important;
  margin-bottom: 14px !important;
}

.st-mini {
  border-radius: 5px !important;
  padding: 8px !important;
  background: #08111a !important;
  border: 1px solid rgba(51,51,51,.65) !important;
}

.st-mini span {
  color: var(--muted) !important;
  font-size: 10px !important;
}

.st-mini b {
  color: var(--cyan) !important;
  font-size: 12px !important;
}

.table-scroll {
  overflow-x: auto;
}

.raw-box {
  margin-top: 12px;
  background: #08111a !important;
  border: 1px solid rgba(51,51,51,.65) !important;
  border-radius: 6px !important;
  padding: 10px !important;
}

.raw-box summary {
  cursor: pointer;
  color: var(--cyan);
  font-weight: 800;
}

::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}

::-webkit-scrollbar-thumb {
  background: #26364a;
  border-radius: 4px;
}

::-webkit-scrollbar-track {
  background: #08101a;
}

@media(max-width: 1050px) {
  .neo-sidebar {
    display: none;
  }

  .wrap {
    margin-left: 0 !important;
    padding: 12px !important;
  }

  .grid,
  .status-grid,
  .mask-grid {
    grid-template-columns: 1fr !important;
  }

  table {
    min-width: 1120px;
  }

  .card {
    overflow-x: auto;
  }
}

/* 3WG UI V6 QR DOWNLOAD FIX */

.qrgrid {
  display: grid !important;
  grid-template-columns: repeat(auto-fit, minmax(300px, 390px)) !important;
  gap: 14px !important;
  align-items: start !important;
}

.qrbox {
  width: 100% !important;
  max-width: 420px !important;
  border-radius: 6px !important;
  padding: 14px !important;
}

.qrbox h2 {
  font-size: 16px !important;
  margin-bottom: 5px !important;
}

.qrbox p {
  margin: 8px 0 !important;
}

.qrbox img {
  width: 320px !important;
  max-width: 100% !important;
  height: auto !important;
  display: block !important;
  padding: 8px !important;
  border-radius: 4px !important;
  background: #fff !important;
  box-shadow: none !important;
}

.qrbox a[href*="/qr/"] {
  display: none !important;
}

.qrbox a[href*="/download"] {
  min-height: 32px !important;
  display: inline-flex !important;
  align-items: center !important;
  gap: 8px !important;
  padding: 0 11px !important;
  border-radius: 5px !important;
  background: var(--orange) !important;
  color: #101720 !important;
  border: 1px solid rgba(244,163,64,.65) !important;
  font-size: 12px !important;
  font-weight: 900 !important;
  text-decoration: none !important;
}

.qrbox a[href*="/download"] svg {
  width: 15px !important;
  height: 15px !important;
  stroke: currentColor !important;
  stroke-width: 2 !important;
  fill: none !important;
  stroke-linecap: round !important;
  stroke-linejoin: round !important;
}

.card:has(.qrgrid) {
  overflow: visible !important;
}

pre {
  max-height: 460px !important;
  overflow: auto !important;
}


/* 3WG UI V7 QR PNG DOWNLOAD */

.qrbox a.qr-download-png,
.qrbox a[href*="/qr/"].qr-download-png {
  min-height: 32px !important;
  display: inline-flex !important;
  align-items: center !important;
  gap: 8px !important;
  padding: 0 11px !important;
  margin-left: 6px !important;
  border-radius: 5px !important;
  background: rgba(32,215,255,.10) !important;
  color: #54e8ff !important;
  border: 1px solid rgba(32,215,255,.28) !important;
  font-size: 12px !important;
  font-weight: 900 !important;
  text-decoration: none !important;
}

.qrbox a.qr-download-png svg {
  width: 15px !important;
  height: 15px !important;
  stroke: currentColor !important;
  stroke-width: 2 !important;
  fill: none !important;
  stroke-linecap: round !important;
  stroke-linejoin: round !important;
}

</style>
</head>

<body>

<aside class="neo-sidebar">
  <div class="neo-brand">
    <div class="neo-logo">3</div>
    <div>
      <div class="neo-brand-title">3WG</div>
      <div class="neo-brand-sub">CORE PLATFORM</div>
    </div>
  </div>

  <div class="neo-section">Обзор</div>
  <nav class="neo-nav">
    <a class="active" href="/">
      <span class="ico"><svg viewBox="0 0 24 24"><path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/><path d="M9 20v-6h6v6"/></svg></span>
      <span>Главная</span>
    </a>
    <a href="/">
      <span class="ico"><svg viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg></span>
      <span>Клиенты</span>
    </a>
    <a href="#" data-status="wireguard">
      <span class="ico"><svg viewBox="0 0 24 24"><path d="M4 7h16"/><path d="M4 12h16"/><path d="M4 17h16"/></svg></span>
      <span>WG status</span>
    </a>
    <a href="#" data-status="amneziawg">
      <span class="ico"><svg viewBox="0 0 24 24"><path d="M12 2v20"/><path d="M2 12h20"/><path d="M5 5l14 14"/><path d="M19 5L5 19"/></svg></span>
      <span>AWG status</span>
    </a>
  </nav>

  <div class="neo-section">Управление</div>
  <nav class="neo-nav">
    <a href="/logout">
      <span class="ico"><svg viewBox="0 0 24 24"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="M16 17l5-5-5-5"/><path d="M21 12H9"/></svg></span>
      <span>Выход</span>
    </a>
  </nav>
</aside>

<div class="wrap">
  <div class="neo-topbar">
    <div class="neo-title">
      <div class="neo-title-icon">3WG</div>
      <div>
        <h1>__TITLE__</h1>
        <div class="neo-sub">WireGuard & AmneziaWG Management Platform</div>
      </div>
    </div>

    <div class="neo-actions">
      <button class="neo-round" title="WG status" data-status="wireguard">WG</button>
      <button class="neo-round" title="AWG status" data-status="amneziawg">AWG</button>
      <a class="neo-round" title="Logout" href="/logout">
        <svg viewBox="0 0 24 24"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="M16 17l5-5-5-5"/><path d="M21 12H9"/></svg>
      </a>
    </div>
  </div>

  __BODY__
</div>

<div id="statusModal" class="modal-bg">
  <div class="modal-window">
    <div class="modal-head">
      <b id="statusModalTitle">Статус</b>
      <button class="modal-close" onclick="closeStatusModal()">Закрыть</button>
    </div>
    <div id="statusModalBody" class="modal-body">Загрузка...</div>
  </div>
</div>

<script>
const SVG_OPEN = '<svg viewBox="0 0 24 24"><path d="M7 17L17 7"/><path d="M8 7h9v9"/></svg>';
const SVG_TRASH = '<svg viewBox="0 0 24 24"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>';

function closeStatusModal() {
  const modal = document.getElementById('statusModal');
  if (modal) modal.classList.remove('open');
}

async function openStatusModal(protocol) {
  const modal = document.getElementById('statusModal');
  const body = document.getElementById('statusModalBody');
  const title = document.getElementById('statusModalTitle');

  if (!modal || !body || !title) {
    window.location.href = '/raw/' + protocol;
    return;
  }

  title.textContent = protocol === 'amneziawg' ? 'AWG status' : 'WG status';
  body.innerHTML = '<p class="muted">Загрузка статуса...</p>';
  modal.classList.add('open');

  try {
    const r = await fetch('/status/' + protocol, {cache: 'no-store'});
    if (!r.ok) throw new Error('status endpoint failed');
    body.innerHTML = await r.text();
  } catch (e) {
    const r2 = await fetch('/raw/' + protocol, {cache: 'no-store'});
    const txt = await r2.text();
    body.innerHTML = '<pre>' + txt.replace(/[&<>"']/g, function(m) {
      return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[m]);
    }) + '</pre>';
  }
}

function iconizeButtons() {
  document.querySelectorAll('a.btn, button.btn').forEach(function(el) {
    const text = (el.textContent || '').trim().toLowerCase();

    if (text.includes('открыть')) {
      el.classList.add('icon-btn', 'icon-open');
      el.setAttribute('title', 'Открыть');
      el.innerHTML = SVG_OPEN;
    }

    if (text.includes('удалить')) {
      el.classList.add('icon-btn', 'icon-delete');
      el.setAttribute('title', 'Удалить');
      el.innerHTML = SVG_TRASH;
    }

    if (text.includes('wg show')) {
      el.classList.add('icon-btn', 'icon-status');
      el.setAttribute('title', 'WG status');
      el.innerHTML = 'WG';
    }

    if (text.includes('awg show')) {
      el.classList.add('icon-btn', 'icon-status');
      el.setAttribute('title', 'AWG status');
      el.innerHTML = 'AWG';
    }
  });

  document.querySelectorAll('button[type="submit"]').forEach(function(el) {
    const text = (el.textContent || '').trim().toLowerCase();
    if (text.includes('создать peer')) {
      el.innerHTML = '＋ Создать клиента';
    }
  });
}

document.addEventListener('DOMContentLoaded', iconizeButtons);

document.addEventListener('click', function(e) {
  const statusBtn = e.target.closest('[data-status]');
  if (statusBtn) {
    e.preventDefault();
    openStatusModal(statusBtn.getAttribute('data-status'));
    return;
  }

  const rawLink = e.target.closest('a[href^="/raw/"]');
  if (rawLink) {
    e.preventDefault();
    const protocol = rawLink.getAttribute('href').split('/raw/')[1];
    openStatusModal(protocol);
  }
});

document.addEventListener('keydown', function(e) {
  if (e.key === 'Escape') closeStatusModal();
});

const modal = document.getElementById('statusModal');
if (modal) {
  modal.addEventListener('click', function(e) {
    if (e.target.id === 'statusModal') closeStatusModal();
  });
}
</script>


<script>
// 3WG UI V6 QR DOWNLOAD FIX
(function () {
  const SVG_DOWNLOAD = '<svg viewBox="0 0 24 24"><path d="M12 3v12"/><path d="M7 10l5 5 5-5"/><path d="M5 21h14"/></svg>';

  function fixQrDownloadButtons() {
    document.querySelectorAll('.qrbox a[href*="/qr/"]').forEach(function (a) {
      a.remove();
    });

    document.querySelectorAll('.qrbox a[href*="/download"]').forEach(function (a) {
      const href = a.getAttribute('href') || '';
      let label = 'Скачать';

      if (href.includes('download-vpn')) {
        label = 'Скачать .vpn';
      } else if (href.includes('download')) {
        label = 'Скачать .conf';
      }

      a.setAttribute('download', '');
      a.innerHTML = SVG_DOWNLOAD + '<span>' + label + '</span>';
    });
  }

  document.addEventListener('DOMContentLoaded', fixQrDownloadButtons);
  setTimeout(fixQrDownloadButtons, 300);
})();
</script>


<script>
// 3WG UI V7 QR PNG DOWNLOAD
(function () {
  const SVG_QR_DOWNLOAD = '<svg viewBox="0 0 24 24"><path d="M3 3h7v7H3z"/><path d="M14 3h7v7h-7z"/><path d="M3 14h7v7H3z"/><path d="M14 14h2"/><path d="M20 14h1"/><path d="M14 18h7"/><path d="M18 14v7"/></svg>';

  function addQrDownloadButtons() {
    document.querySelectorAll('.qrbox').forEach(function (box) {
      const img = box.querySelector('img[src*="/client/"][src*="/qr/"]');
      if (!img) return;

      const src = (img.getAttribute('src') || '').split('?')[0];
      if (!src) return;

      const href = src + '/download';

      if (box.querySelector('a.qr-download-png[href="' + href + '"]')) {
        return;
      }

      const btn = document.createElement('a');
      btn.className = 'qr-download-png';
      btn.href = href;
      btn.setAttribute('download', '');
      btn.innerHTML = SVG_QR_DOWNLOAD + '<span>Скачать QR</span>';

      let place = box.querySelector('p:last-of-type');
      if (!place) {
        place = document.createElement('p');
        box.appendChild(place);
      }

      place.appendChild(btn);
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    addQrDownloadButtons();

    // Старый фикс мог удалить QR-ссылки через setTimeout,
    // поэтому повторяем добавление после него.
    setTimeout(addQrDownloadButtons, 500);
    setTimeout(addQrDownloadButtons, 1000);
  });
})();
</script>

</body>
</html>"""

        return template.replace("__TITLE__", title_esc).replace("__BODY__", clean_body)


    # =========================
    # 3WG PROTOCOL GUARD V8
    # =========================



    def protocol_error_html(protocol: str, msg: str):
        title = core.PROTOCOLS.get(protocol, {}).get("title", protocol)

        return f"""
    <div class="card">
      <h2>{html.escape(title)} недоступен</h2>
      <p class="muted">Этот протокол не установлен или контейнер не запущен на текущей ноде.</p>
      <pre>{html.escape(msg)}</pre>
      <p>
        <a class="btn btn2" href="/">Назад</a>
      </p>
    </div>
    """



    @app.get("/protocol-health")
    def protocol_health(user=Depends(core.auth)):
        return core.available_protocols()


    @app.get("/protocol-guard.js")
    def protocol_guard_js():
        return PlainTextResponse(r"""
(function () {
  const STYLE_ID = 'protocol-guard-v8-style';

  function injectStyle() {
    if (document.getElementById(STYLE_ID)) return;

    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
      .protocol-disabled {
        opacity: .42 !important;
        cursor: not-allowed !important;
      }

      .protocol-disabled input {
        cursor: not-allowed !important;
      }

      .protocol-badge-off {
        display: inline-flex;
        align-items: center;
        margin-left: 7px;
        padding: 2px 6px;
        border-radius: 4px;
        background: rgba(243,94,116,.10);
        border: 1px solid rgba(243,94,116,.28);
        color: #ff9cac;
        font-size: 10px;
        font-weight: 900;
        text-transform: uppercase;
        letter-spacing: .04em;
      }

      .protocol-warning {
        margin: 10px 0 0;
        padding: 9px 10px;
        border-radius: 5px;
        background: rgba(245,163,59,.08);
        border: 1px solid rgba(245,163,59,.22);
        color: #ffc980;
        font-size: 12px;
        max-width: 760px;
      }

      [data-protocol-unavailable="1"] {
        opacity: .45 !important;
        pointer-events: none !important;
      }
    `;
    document.head.appendChild(style);
  }

  async function loadHealth() {
    const r = await fetch('/protocol-health', {cache: 'no-store'});
    if (!r.ok) throw new Error('protocol-health failed');
    return await r.json();
  }

  function findProtocolCheckbox(protocol) {
    return document.querySelector('input[name="protocol"][value="' + protocol + '"]');
  }

  function disableProtocol(protocol, info) {
    const cb = findProtocolCheckbox(protocol);
    if (!cb) return;

    cb.checked = false;
    cb.disabled = true;

    const label = cb.closest('label') || cb.parentElement;
    if (label) {
      label.classList.add('protocol-disabled');
      label.title = info.message || 'protocol unavailable';

      if (!label.querySelector('.protocol-badge-off')) {
        const badge = document.createElement('span');
        badge.className = 'protocol-badge-off';
        badge.textContent = 'не установлен';
        label.appendChild(badge);
      }
    }
  }

  function enableProtocol(protocol) {
    const cb = findProtocolCheckbox(protocol);
    if (!cb) return;

    cb.disabled = false;

    const label = cb.closest('label') || cb.parentElement;
    if (label) {
      label.classList.remove('protocol-disabled');
      label.title = '';

      const badge = label.querySelector('.protocol-badge-off');
      if (badge) badge.remove();
    }
  }

  function addWarning(health) {
    const form = document.querySelector('form[action="/clients"]');
    if (!form) return;

    const old = form.querySelector('.protocol-warning');
    if (old) old.remove();

    const unavailable = [];

    Object.keys(health).forEach(function (protocol) {
      if (!health[protocol].available) {
        unavailable.push(health[protocol].title + ': ' + health[protocol].message);
      }
    });

    if (!unavailable.length) return;

    const div = document.createElement('div');
    div.className = 'protocol-warning';
    div.innerHTML = '<b>Внимание:</b> на этой ноде доступны не все протоколы.<br>' +
      unavailable.map(function (x) {
        return '• ' + x;
      }).join('<br>');

    form.appendChild(div);
  }

  function guardStatusButtons(health) {
    Object.keys(health).forEach(function (protocol) {
      const available = health[protocol].available;

      document.querySelectorAll('[data-status="' + protocol + '"]').forEach(function (el) {
        if (!available) {
          el.setAttribute('data-protocol-unavailable', '1');
          el.title = health[protocol].message || 'protocol unavailable';
        } else {
          el.removeAttribute('data-protocol-unavailable');
          el.title = '';
        }
      });
    });
  }

  async function applyProtocolGuard() {
    injectStyle();

    try {
      const health = await loadHealth();

      Object.keys(health).forEach(function (protocol) {
        if (health[protocol].available) {
          enableProtocol(protocol);
        } else {
          disableProtocol(protocol, health[protocol]);
        }
      });

      addWarning(health);
      guardStatusButtons(health);

      const createBtn = document.querySelector('form[action="/clients"] button[type="submit"]');
      const anyAvailable = Object.keys(health).some(function (p) {
        return health[p].available;
      });

      if (createBtn) {
        createBtn.disabled = !anyAvailable;
        if (!anyAvailable) {
          createBtn.textContent = 'Нет доступных протоколов';
        }
      }

    } catch (e) {
      console.warn('protocol guard failed', e);
    }
  }

  document.addEventListener('DOMContentLoaded', applyProtocolGuard);
  setTimeout(applyProtocolGuard, 500);
})();
""", media_type="application/javascript")


    # Оборачиваем page(), чтобы подключить protocol guard JS ко всем страницам.
    try:
        _page_before_protocol_guard_v8 = page

        def page(title: str, body: str) -> str:
            doc = _page_before_protocol_guard_v8(title, body)

            if "/protocol-guard.js" not in doc:
                doc = doc.replace("</body>", '<script src="/protocol-guard.js?v=8"></script>\n</body>')

            return doc

    except NameError:
        pass


    @app.post("/clients")
    async def create_clients_guarded(request: Request, user=Depends(admin)):
        form = await request.form()
        name = str(form.get("name", "")).strip()
        selected_protocols = form.getlist("protocol")

        if not name:
            return HTMLResponse(
                page("Ошибка", "<h1>Пустое имя</h1><a class='btn' href='/'>Назад</a>"),
                status_code=400,
            )

        if not selected_protocols:
            return HTMLResponse(
                page("Ошибка", "<h1>Не выбран протокол</h1><p class='muted'>На этой ноде может быть установлен только один протокол.</p><a class='btn' href='/'>Назад</a>"),
                status_code=400,
            )

        health = core.available_protocols()

        available_selected = []
        unavailable_selected = []

        for protocol in selected_protocols:
            if protocol not in core.PROTOCOLS:
                continue

            if health.get(protocol, {}).get("available"):
                available_selected.append(protocol)
            else:
                unavailable_selected.append((protocol, health.get(protocol, {}).get("message", "unavailable")))

        if not available_selected:
            msg = "\n".join([f"{p}: {m}" for p, m in unavailable_selected]) or "Нет доступных протоколов"
            return HTMLResponse(
                page("Протокол недоступен", f"<h1>Протокол недоступен</h1><pre>{html.escape(msg)}</pre><a class='btn' href='/'>Назад</a>"),
                status_code=400,
            )

        created = []

        try:
            for protocol in available_selected:
                created.append(core.create_client(name, protocol))

        except Exception as e:
            return HTMLResponse(
                page("Ошибка создания", f"<h1>Ошибка создания</h1><pre>{html.escape(str(e))}</pre><a class='btn' href='/'>Назад</a>"),
                status_code=500,
            )

        if created:
            return RedirectResponse(f"/client/{created[-1]}", status_code=303)

        return RedirectResponse("/", status_code=303)


    @app.get("/raw/{protocol}")
    def raw_guarded(protocol: str, user=Depends(admin)):
        if protocol not in core.PROTOCOLS:
            return PlainTextResponse("Unknown protocol", status_code=404)

        ok, msg = core.protocol_check(protocol)

        if not ok:
            return PlainTextResponse(f"{core.PROTOCOLS[protocol]['title']} unavailable:\n{msg}", status_code=404)

        p = core.proto(protocol)
        out = core.exec_c(p["container"], [p["tool"], "show", p["interface"]])
        return PlainTextResponse(out)


    @app.get("/status/{protocol}", response_class=HTMLResponse)
    def pretty_status_guarded(protocol: str, user=Depends(admin)):
        if protocol not in core.PROTOCOLS:
            return HTMLResponse("<h2>Unknown protocol</h2>", status_code=404)

        ok, msg = core.protocol_check(protocol)

        if not ok:
            return HTMLResponse(protocol_error_html(protocol, msg), status_code=200)

        try:
            return HTMLResponse(render_pretty_status(protocol))
        except Exception as e:
            return HTMLResponse(protocol_error_html(protocol, str(e)), status_code=200)


    # =========================
    # 3WG PROTOCOL UI CLEANUP V9
    # =========================

    try:
        _page_before_protocol_ui_cleanup_v9 = page

        def page(title: str, body: str) -> str:
            doc = _page_before_protocol_ui_cleanup_v9(title, body)

            # Убираем страшные backend-ошибки из формы создания.
            doc = re.sub(
                r"<p\s+class=['\"]bad['\"]>\s*(wireguard|amneziawg):.*?</p>",
                "",
                doc,
                flags=re.S | re.I,
            )

            css = r"""
<style id="protocol-ui-cleanup-v9">
form[action="/clients"] {
  max-width: 760px;
}

form[action="/clients"] p {
  margin: 10px 0 !important;
}

form[action="/clients"] label {
  display: inline-flex !important;
  align-items: center !important;
  gap: 7px !important;
  min-height: 28px !important;
  margin-right: 14px !important;
  color: #d8e5f5 !important;
  font-size: 13px !important;
  line-height: 1 !important;
}

form[action="/clients"] input[type="checkbox"] {
  margin: 0 !important;
}

form[action="/clients"] button[type="submit"] {
  min-height: 34px !important;
  padding: 0 14px !important;
  background: #f5a33b !important;
  color: #101720 !important;
  border: 1px solid rgba(245,163,59,.65) !important;
  border-radius: 5px !important;
  font-size: 13px !important;
  font-weight: 900 !important;
}

.protocol-disabled {
  opacity: .58 !important;
}

.protocol-disabled input {
  opacity: .55 !important;
}

.protocol-badge-off {
  display: inline-flex !important;
  align-items: center !important;
  height: 18px !important;
  padding: 0 6px !important;
  margin-left: 2px !important;
  border-radius: 4px !important;
  background: rgba(243,94,116,.10) !important;
  border: 1px solid rgba(243,94,116,.25) !important;
  color: #ff9cac !important;
  font-size: 10px !important;
  font-weight: 900 !important;
  letter-spacing: .03em !important;
  white-space: nowrap !important;
}

.protocol-warning {
  max-width: 760px !important;
  margin: 12px 0 0 !important;
  padding: 10px 12px !important;
  border-radius: 5px !important;
  background: rgba(245,163,59,.075) !important;
  border: 1px solid rgba(245,163,59,.24) !important;
  color: #ffc980 !important;
  font-size: 12px !important;
  line-height: 1.45 !important;
}

.protocol-warning b {
  color: #ffd79b !important;
}

.protocol-unavailable-hidden {
  display: none !important;
}

[data-protocol-unavailable="1"] {
  display: none !important;
}

.card .bad {
  display: none !important;
}

.neo-actions [data-protocol-unavailable="1"] {
  display: none !important;
}

.neo-nav [data-protocol-unavailable="1"] {
  display: none !important;
}

.card a[href="/raw/wireguard"].protocol-unavailable-hidden,
.card a[href="/raw/amneziawg"].protocol-unavailable-hidden {
  display: none !important;
}

tbody tr.protocol-row-unavailable {
  opacity: .52;
}

tbody tr.protocol-row-unavailable .ok {
  color: #8493a8 !important;
}

tbody tr.protocol-row-unavailable::after {
  content: "";
}
</style>
"""

            js = r"""
<script id="protocol-ui-cleanup-v9-js">
(function () {
  function protocolSelector(protocol) {
    return protocol === 'wireguard' ? '.proto-wg' : '.proto-awg';
  }

  function titleByProtocol(protocol) {
    return protocol === 'wireguard' ? 'WireGuard' : 'AmneziaWG';
  }

  function rawHref(protocol) {
    return '/raw/' + protocol;
  }

  async function getProtocolHealth() {
    const r = await fetch('/protocol-health', {cache: 'no-store'});
    if (!r.ok) throw new Error('protocol-health failed');
    return await r.json();
  }

  function cleanOldBackendErrors() {
    document.querySelectorAll('.bad').forEach(function (el) {
      const text = (el.textContent || '').toLowerCase();
      if (
        text.includes('no such container') ||
        text.includes('404 client error') ||
        text.includes('not found') && (text.includes('wireguard') || text.includes('amnezia'))
      ) {
        el.remove();
      }
    });
  }

  function updateWarning(health) {
    const form = document.querySelector('form[action="/clients"]');
    if (!form) return;

    const unavailable = [];
    const available = [];

    Object.keys(health).forEach(function (protocol) {
      if (health[protocol].available) {
        available.push(health[protocol].title || titleByProtocol(protocol));
      } else {
        unavailable.push(health[protocol].title || titleByProtocol(protocol));
      }
    });

    let warning = form.querySelector('.protocol-warning');

    if (!unavailable.length) {
      if (warning) warning.remove();
      return;
    }

    if (!warning) {
      warning = document.createElement('div');
      warning.className = 'protocol-warning';
      form.appendChild(warning);
    }

    if (available.length) {
      warning.innerHTML =
        '<b>На этой ноде доступен не весь набор протоколов.</b><br>' +
        'Доступно: <b>' + available.join(', ') + '</b><br>' +
        'Не установлено: ' + unavailable.join(', ');
    } else {
      warning.innerHTML =
        '<b>На этой ноде нет доступных VPN-протоколов.</b><br>' +
        'Проверь контейнеры Amnezia.';
    }
  }

  function updateCheckboxes(health) {
    Object.keys(health).forEach(function (protocol) {
      const cb = document.querySelector('input[name="protocol"][value="' + protocol + '"]');
      if (!cb) return;

      const label = cb.closest('label') || cb.parentElement;

      if (!health[protocol].available) {
        cb.checked = false;
        cb.disabled = true;

        if (label) {
          label.classList.add('protocol-disabled');
          label.title = health[protocol].message || 'protocol unavailable';

          if (!label.querySelector('.protocol-badge-off')) {
            const badge = document.createElement('span');
            badge.className = 'protocol-badge-off';
            badge.textContent = 'не установлен';
            label.appendChild(badge);
          }
        }
      } else {
        cb.disabled = false;

        if (label) {
          label.classList.remove('protocol-disabled');
          label.title = '';

          const badge = label.querySelector('.protocol-badge-off');
          if (badge) badge.remove();
        }
      }
    });
  }

  function hideUnavailableStatusButtons(health) {
    Object.keys(health).forEach(function (protocol) {
      const available = !!health[protocol].available;

      document.querySelectorAll('[data-status="' + protocol + '"]').forEach(function (el) {
        if (!available) {
          el.classList.add('protocol-unavailable-hidden');
          el.setAttribute('data-protocol-unavailable', '1');
        } else {
          el.classList.remove('protocol-unavailable-hidden');
          el.removeAttribute('data-protocol-unavailable');
        }
      });

      document.querySelectorAll('a[href="' + rawHref(protocol) + '"]').forEach(function (el) {
        if (!available) {
          el.classList.add('protocol-unavailable-hidden');
        } else {
          el.classList.remove('protocol-unavailable-hidden');
        }
      });
    });
  }

  function markUnavailableRows(health) {
    Object.keys(health).forEach(function (protocol) {
      const available = !!health[protocol].available;
      const selector = protocolSelector(protocol);

      document.querySelectorAll(selector).forEach(function (badge) {
        const tr = badge.closest('tr');
        if (!tr) return;

        if (!available) {
          tr.classList.add('protocol-row-unavailable');

          const statusCell = tr.querySelector('td:nth-child(5)');
          if (statusCell && !statusCell.dataset.protocolMarked) {
            statusCell.dataset.protocolMarked = '1';
            statusCell.innerHTML = '<span class="muted">протокол не установлен</span>';
          }
        } else {
          tr.classList.remove('protocol-row-unavailable');
        }
      });
    });
  }

  function updateCreateButton(health) {
    const btn = document.querySelector('form[action="/clients"] button[type="submit"]');
    if (!btn) return;

    const anyAvailable = Object.keys(health).some(function (p) {
      return health[p].available;
    });

    btn.disabled = !anyAvailable;

    if (!anyAvailable) {
      btn.textContent = 'Нет доступных протоколов';
    } else {
      btn.textContent = '＋ Создать клиента';
    }
  }

  async function applyCleanup() {
    try {
      cleanOldBackendErrors();

      const health = await getProtocolHealth();

      updateCheckboxes(health);
      updateWarning(health);
      hideUnavailableStatusButtons(health);
      markUnavailableRows(health);
      updateCreateButton(health);
      cleanOldBackendErrors();
    } catch (e) {
      console.warn('protocol cleanup failed', e);
      cleanOldBackendErrors();
    }
  }

  document.addEventListener('DOMContentLoaded', applyCleanup);
  setTimeout(applyCleanup, 300);
  setTimeout(applyCleanup, 900);
})();
</script>
"""

            if "protocol-ui-cleanup-v9" not in doc:
                doc = doc.replace("</head>", css + "\n</head>")

            if "protocol-ui-cleanup-v9-js" not in doc:
                doc = doc.replace("</body>", js + "\n</body>")

            return doc

    except NameError:
        pass


    # =========================
    # 3WG NO-FLICKER SERVER SIDE UI V10
    # =========================


    def v10_is_available(protocol: str, health=None) -> bool:
        health = health or core.v10_protocol_health()
        return bool(health.get(protocol, {}).get("available"))


    def v10_proto_badge(protocol: str) -> str:
        p = core.PROTOCOLS[protocol]
        cls = "proto-awg" if protocol == "amneziawg" else "proto-wg"
        return f'<span class="proto {cls}">{html.escape(p["title"])}</span>'


    def v10_action_buttons(c, available: bool) -> str:
        cid = c["id"]

        if available:
            delete_action = f"/client/{cid}/delete"
        else:
            delete_action = f"/client/{cid}/delete-local"

        return f"""
    <a class="btn icon-btn icon-open" href="/client/{cid}" title="Открыть">
      <svg viewBox="0 0 24 24"><path d="M7 17L17 7"/><path d="M8 7h9v9"/></svg>
    </a>
    <form style="display:inline" method="post" action="{delete_action}" onsubmit="return confirm('Удалить клиента?')">
      <button class="btn icon-btn icon-delete" type="submit" title="Удалить">
        <svg viewBox="0 0 24 24"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>
      </button>
    </form>
    """


    def v10_existing_peer_delete(protocol: str, pub: str) -> str:
        return f"""
    <form style="display:inline" method="post" action="/peer/delete" onsubmit="return confirm('Удалить existing peer?')">
      <input type="hidden" name="protocol" value="{html.escape(protocol)}">
      <input type="hidden" name="public_key" value="{html.escape(pub)}">
      <button class="btn icon-btn icon-delete" type="submit" title="Удалить">
        <svg viewBox="0 0 24 24"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>
      </button>
    </form>
    """


    def v10_checkbox(protocol: str, health: dict) -> str:
        p = core.PROTOCOLS[protocol]
        available = v10_is_available(protocol, health)

        if available:
            return f"""
    <label>
      <input type="checkbox" name="protocol" value="{html.escape(protocol)}" checked>
      {html.escape(p["title"])}
    </label>
    """

        return f"""
    <label class="protocol-disabled" title="Протокол не установлен">
      <input type="checkbox" name="protocol" value="{html.escape(protocol)}" disabled>
      {html.escape(p["title"])}
      <span class="protocol-badge-off">не установлен</span>
    </label>
    """


    def v10_warning(health: dict) -> str:
        available = []
        unavailable = []

        for protocol, item in health.items():
            if item.get("available"):
                available.append(item.get("title", protocol))
            else:
                unavailable.append(item.get("title", protocol))

        if not unavailable:
            return ""

        if available:
            return f"""
    <div class="protocol-warning">
      <b>На этой ноде доступен не весь набор протоколов.</b><br>
      Доступно: <b>{html.escape(", ".join(available))}</b><br>
      Не установлено: {html.escape(", ".join(unavailable))}
    </div>
    """

        return """
<div class="protocol-warning">
  <b>На этой ноде нет доступных VPN-протоколов.</b><br>
  Проверь контейнеры Amnezia.
</div>
"""


    try:
        v10_page_base = page

        def page(title: str, body: str) -> str:
            doc = v10_page_base(title, body)

            # Полностью убираем старые client-side guard'ы, которые вызывали мерцание.
            doc = re.sub(r'<script src="/protocol-guard\.js[^"]*"></script>\s*', '', doc, flags=re.S)
            doc = re.sub(r'<script id="protocol-ui-cleanup-v9-js">.*?</script>', '', doc, flags=re.S)
            doc = re.sub(r'<style id="protocol-ui-cleanup-v9">.*?</style>', '', doc, flags=re.S)
            doc = re.sub(r'<p\s+class=["\']bad["\']>.*?</p>', '', doc, flags=re.S | re.I)

            health = core.v10_protocol_health()

            hide_css = """
<style id="v10-no-flicker-css">
.bad {
  display: none !important;
}

.protocol-disabled {
  opacity: .58 !important;
}

.protocol-badge-off {
  display: inline-flex !important;
  align-items: center !important;
  height: 18px !important;
  padding: 0 6px !important;
  margin-left: 4px !important;
  border-radius: 4px !important;
  background: rgba(243,94,116,.10) !important;
  border: 1px solid rgba(243,94,116,.25) !important;
  color: #ff9cac !important;
  font-size: 10px !important;
  font-weight: 900 !important;
  white-space: nowrap !important;
}

.protocol-warning {
  max-width: 760px !important;
  margin: 12px 0 0 !important;
  padding: 10px 12px !important;
  border-radius: 5px !important;
  background: rgba(245,163,59,.075) !important;
  border: 1px solid rgba(245,163,59,.24) !important;
  color: #ffc980 !important;
  font-size: 12px !important;
  line-height: 1.45 !important;
}

.protocol-warning b {
  color: #ffd79b !important;
}
"""

            for protocol in core.PROTOCOLS:
                if not v10_is_available(protocol, health):
                    hide_css += f"""
    [data-status="{protocol}"],
    a[href="/raw/{protocol}"] {{
      display: none !important;
    }}
    """

            hide_css += "\n</style>\n"

            if "v10-no-flicker-css" not in doc:
                doc = doc.replace("</head>", hide_css + "\n</head>")

            return doc

    except NameError:
        pass


    @app.post("/client/{client_id}/delete-local")
    def delete_client_local_route(client_id: int, user=Depends(admin)):
        c = core.load_client(client_id)

        try:
            with core.db() as conn:
                conn.execute(
                    "UPDATE clients SET enabled = 0, deleted_at = ? WHERE id = ?",
                    (int(time.time()), client_id),
                )
                conn.commit()

            conf_path = Path(c["config_path"])
            if conf_path.exists():
                conf_path.rename(conf_path.with_suffix(conf_path.suffix + f".deleted.{int(time.time())}"))

        except Exception as e:
            return HTMLResponse(
                page("Ошибка удаления", f"<h1>Ошибка удаления</h1><pre>{html.escape(str(e))}</pre><a class='btn' href='/'>Назад</a>"),
                status_code=500,
            )

        return RedirectResponse("/", status_code=303)



    @app.get("/", response_class=HTMLResponse)
    def index_v10(user=Depends(admin)):
        health = core.v10_protocol_health()

        with core.db() as conn:
            try:
                rows_db = conn.execute(
                    "SELECT * FROM clients WHERE COALESCE(deleted_at, 0) = 0 ORDER BY id DESC"
                ).fetchall()
            except Exception:
                rows_db = conn.execute(
                    "SELECT * FROM clients ORDER BY id DESC"
                ).fetchall()

        live = {}

        for protocol in core.PROTOCOLS:
            if not v10_is_available(protocol, health):
                live[protocol] = {}
                continue

            try:
                live[protocol] = {x["public_key"]: x for x in core.live_peers(protocol)}
            except Exception:
                live[protocol] = {}

        rows = ""
        known = set()

        for c in rows_db:
            protocol = c["protocol"]

            if protocol not in core.PROTOCOLS:
                continue

            known.add((protocol, c["public_key"]))

            available = v10_is_available(protocol, health)
            lp = live.get(protocol, {}).get(c["public_key"]) if available else None

            if not available:
                status = '<span class="muted">протокол не установлен</span>'
                endpoint = "-"
                handshake = "-"
                rx = "0 B"
                tx = "0 B"
            elif lp:
                status = '<span class="dot dot-green"></span><span class="ok">ACTIVE</span>'
                endpoint = html.escape(lp["endpoint"])
                handshake = core.human_time(lp["latest_handshake"])
                rx = core.human_bytes(lp["rx"])
                tx = core.human_bytes(lp["tx"])
            else:
                status = '<span class="dot"></span><span class="muted">не подключался</span>'
                endpoint = "-"
                handshake = "-"
                rx = "0 B"
                tx = "0 B"

            rows += f"""
    <tr>
    <td>{c["id"]}</td>
    <td><b>{html.escape(c["name"])}</b><br><span class="muted">создан панелью</span></td>
    <td>{v10_proto_badge(protocol)}</td>
    <td><code>{html.escape(c["ip_cidr"])}</code></td>
    <td>{status}</td>
    <td>{endpoint}</td>
    <td>{handshake}</td>
    <td>{rx}</td>
    <td>{tx}</td>
    <td>{v10_action_buttons(c, available)}</td>
    </tr>
    """

        for protocol, peer_map in live.items():
            if not v10_is_available(protocol, health):
                continue

            for pub, lp in peer_map.items():
                if (protocol, pub) in known:
                    continue

                pub_short = html.escape(pub[:12] + "..." + pub[-8:])
                endpoint = html.escape(lp["endpoint"])
                handshake = core.human_time(lp["latest_handshake"])
                rx = core.human_bytes(lp["rx"])
                tx = core.human_bytes(lp["tx"])

                if lp["endpoint"] != "(none)":
                    status = '<span class="dot dot-green"></span><span class="ok">ACTIVE</span>'
                else:
                    status = '<span class="dot"></span><span class="muted">не подключался</span>'

                rows += f"""
    <tr>
    <td>-</td>
    <td><b>existing peer</b><br><code>{pub_short}</code></td>
    <td>{v10_proto_badge(protocol)}</td>
    <td><code>{html.escape(lp["allowed_ips"])}</code></td>
    <td>{status}</td>
    <td>{endpoint}</td>
    <td>{handshake}</td>
    <td>{rx}</td>
    <td>{tx}</td>
    <td>{v10_existing_peer_delete(protocol, pub)}</td>
    </tr>
    """

        total = len(rows_db)
        live_count = sum(
            1
            for pm in live.values()
            for x in pm.values()
            if x.get("endpoint") != "(none)"
        )
        existing_count = sum(len(pm) for pm in live.values())

        body = f"""
    <h1>3WG Core</h1>

    <div class="grid">
      <div class="stat"><div class="n">{total}</div><div class="l">клиентов в панели</div></div>
      <div class="stat"><div class="n">{existing_count}</div><div class="l">peer'ов в контейнерах</div></div>
      <div class="stat"><div class="n">{live_count}</div><div class="l">сейчас в сети</div></div>
      <div class="stat"><div class="n">{sum(1 for p in health.values() if p.get("available"))}</div><div class="l">доступных протокола</div></div>
    </div>

    <div class="card">
    <h2>Создать клиента</h2>
    <form method="post" action="/clients">
    <p><input type="text" name="name" placeholder="Например: Ivan iPhone" required></p>
    <p>
    {v10_checkbox("wireguard", health)}
    {v10_checkbox("amneziawg", health)}
    </p>
    <button type="submit">＋ Создать клиента</button>
    {v10_warning(health)}
    </form>
    <p class="muted">Endpoint host: <code>{html.escape(core.VPN_ENDPOINT_HOST)}</code></p>
    </div>

    <div class="card">
    <h2>Клиенты</h2>
    <table>
    <thead>
    <tr>
    <th>ID</th>
    <th>Имя пользователя</th>
    <th>Протокол</th>
    <th>Внутренний IP</th>
    <th>Статус</th>
    <th>Endpoint клиента</th>
    <th>Последнее подключение</th>
    <th>RX</th>
    <th>TX</th>
    <th></th>
    </tr>
    </thead>
    <tbody>{rows if rows else '<tr><td colspan="10" class="muted">Пока нет клиентов</td></tr>'}</tbody>
    </table>
    </div>

    <div class="card">
    <h2>Статус</h2>
    {('<a class="btn btn2" href="/raw/wireguard">WG</a>' if v10_is_available("wireguard", health) else '')}
    {('<a class="btn btn2" href="/raw/amneziawg">AWG</a>' if v10_is_available("amneziawg", health) else '')}
    </div>
    """

        return HTMLResponse(page("3WG Core", body))


    # =========================
    # 3WG ORANGE CREATE BUTTON V11
    # =========================

    try:
        _page_before_orange_button_v11 = page

        def page(title: str, body: str) -> str:
            doc = _page_before_orange_button_v11(title, body)

            css = """
<style id="orange-create-button-v11">
form[action="/clients"] button[type="submit"]:not(:disabled) {
  min-height: 34px !important;
  padding: 0 15px !important;
  background: #f5a33b !important;
  color: #101720 !important;
  border: 1px solid rgba(245,163,59,.75) !important;
  border-radius: 5px !important;
  font-size: 13px !important;
  font-weight: 900 !important;
  box-shadow: none !important;
  cursor: pointer !important;
}

form[action="/clients"] button[type="submit"]:not(:disabled):hover {
  background: #ffb24a !important;
  border-color: rgba(255,178,74,.9) !important;
  color: #0b111a !important;
}

form[action="/clients"] button[type="submit"]:disabled {
  min-height: 34px !important;
  padding: 0 15px !important;
  background: #202a36 !important;
  color: #7f8fa5 !important;
  border: 1px solid #344154 !important;
  border-radius: 5px !important;
  cursor: not-allowed !important;
}
</style>
"""

            if "orange-create-button-v11" not in doc:
                doc = doc.replace("</head>", css + "\n</head>")

            return doc

    except NameError:
        pass


    # =========================
    # 3WG HIDE EXISTING PEERS V12
    # =========================

    HIDE_EXISTING_PEERS = os.getenv("HIDE_EXISTING_PEERS", "1").strip() not in ["0", "false", "False", "no", "NO"]


    try:
        _page_before_hide_existing_peers_v12 = page

        def page(title: str, body: str) -> str:
            doc = _page_before_hide_existing_peers_v12(title, body)

            if HIDE_EXISTING_PEERS:
                # Убираем из основной таблицы строки технических peer'ов,
                # которые не были созданы панелью.
                doc = re.sub(
                    r"\n?<tr>\s*<td>-</td>\s*<td><b>existing peer</b>.*?</tr>\s*",
                    "\n",
                    doc,
                    flags=re.S | re.I,
                )

                # Если где-то остались строки с existing peer после предыдущих патчей.
                doc = re.sub(
                    r"\n?<tr>.*?<b>existing peer</b>.*?</tr>\s*",
                    "\n",
                    doc,
                    flags=re.S | re.I,
                )

            return doc

    except NameError:
        pass
