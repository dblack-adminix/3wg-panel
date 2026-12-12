"""Aggregate account statistics and persist only changed peer samples."""
from threading import Lock


def users_with_totals(conn, limited=False):
    where = 'WHERE u.enabled = 1 AND u.traffic_limit_bytes > 0' if limited else ''
    return conn.execute(f"""
        SELECT u.id, u.username, u.role, u.peer_limit, u.traffic_limit_bytes,
               u.expires_at, u.enabled, u.created_at, COUNT(c.id) AS peers_used,
               COALESCE(SUM(t.rx_total), 0) AS rx_total,
               COALESCE(SUM(t.tx_total), 0) AS tx_total
        FROM panel_users u
        LEFT JOIN clients c ON c.owner_id = u.id AND COALESCE(c.deleted_at, 0) = 0
        LEFT JOIN peer_traffic_counters t ON t.client_id = c.id
        {where}
        GROUP BY u.id ORDER BY u.id DESC
    """).fetchall()


# Serialize read/compare/write across dashboard and background polling threads.
_sample_lock = Lock()


def record_samples(db, live, now):
    with _sample_lock, db() as conn:
        samples = []
        rows = conn.execute("""
            SELECT c.id, c.protocol, c.public_key, t.last_rx, t.last_tx,
                   t.public_key AS recorded_key, t.protocol AS recorded_protocol
            FROM clients c LEFT JOIN peer_traffic_counters t ON t.client_id=c.id
            WHERE COALESCE(c.deleted_at, 0)=0
        """)
        for row in rows:
            key, protocol = row['public_key'], row['protocol']
            peer = (live.get(protocol) or {}).get(key)
            if not peer:
                continue
            rx, tx = int(peer.get('rx') or 0), int(peer.get('tx') or 0)
            if (rx, tx, key, protocol) == (row['last_rx'], row['last_tx'], row['recorded_key'], row['recorded_protocol']):
                continue
            samples.append((row['id'], protocol, key, rx, tx, rx, tx, now))
        if samples:
            # Kernel counters restart at zero when the interface is recreated.
            conn.executemany("""
                INSERT INTO peer_traffic_counters
                  (client_id,protocol,public_key,rx_total,tx_total,last_rx,last_tx,updated_at)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(client_id) DO UPDATE SET
                  protocol=excluded.protocol, public_key=excluded.public_key,
                  rx_total=rx_total+excluded.last_rx-CASE WHEN excluded.last_rx>=last_rx THEN last_rx ELSE 0 END,
                  tx_total=tx_total+excluded.last_tx-CASE WHEN excluded.last_tx>=last_tx THEN last_tx ELSE 0 END,
                  last_rx=excluded.last_rx, last_tx=excluded.last_tx, updated_at=excluded.updated_at
            """, samples)
        return {row['client_id']: dict(row) for row in conn.execute(
            'SELECT client_id,protocol,public_key,rx_total,tx_total,last_rx,last_tx,updated_at FROM peer_traffic_counters'
        )}
