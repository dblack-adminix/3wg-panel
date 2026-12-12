import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from panel_stats import record_samples, users_with_totals
from runtime_broker import validate


class Stats(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE panel_users(id PRIMARY KEY, username, role, peer_limit,
                traffic_limit_bytes, expires_at, enabled, created_at);
            CREATE TABLE clients(id PRIMARY KEY, protocol, public_key, owner_id, deleted_at);
            CREATE TABLE peer_traffic_counters(client_id PRIMARY KEY, protocol, public_key,
                rx_total, tx_total, last_rx, last_tx, updated_at);
            INSERT INTO panel_users VALUES (1,'a','user',10,100,NULL,1,1),(2,'b','user',1,0,NULL,1,2);
            INSERT INTO clients VALUES (1,'wg','a',1,0),(2,'wg','b',1,NULL),(3,'wg','c',2,1);
        """)

    def test_idle_reset_and_isolation(self):
        def sample(rx, tx, now):
            return record_samples(lambda:self.conn, {'wg':{'a':{'rx':rx,'tx':tx}, 'c':{'rx':200}}}, now)
        sample(10,20,1)
        changes = self.conn.total_changes
        self.assertEqual(sample(10,20,2)[1]['updated_at'],1)
        self.assertEqual(changes,self.conn.total_changes)
        self.assertEqual(sample(3,25,3)[1]['rx_total'],13)
        users = users_with_totals(self.conn)
        self.assertEqual([(r['peers_used'],r['rx_total'],r['tx_total']) for r in users],[(0,0,0),(2,13,25)])
        self.assertEqual([r['id'] for r in users_with_totals(self.conn,True)],[1])


class BrokerPolicy(unittest.TestCase):
    def test_deny_unlisted_operations_and_foreign_containers(self):
        class Panel:
            PROTOCOLS = {'wg':{'container':'wg-a','network':'10.8.0.0/24'}}
            PANEL_CONTAINER = 'panel-a'
            def docker_container_metric(self,name,role): pass
            def change_protocol_port(self,protocol,port): pass
            def add_peer_live(self,protocol,public_key,psk,ip_cidr): pass
        panel = Panel()
        validate(panel,'change_protocol_port',dict(protocol='wg',port=4000))
        for name,args in [
            ('exec_c',{}), ('write_server_config',{}), ('dc',{}),
            ('docker_container_metric',dict(name='wg-b',role='wg')),
            ('change_protocol_port',dict(protocol='wg',port=0)),
            ('change_protocol_port',dict(protocol='wg',port='4000')),
            ('add_peer_live',dict(protocol='wg',public_key='A'*43+'=',psk='A'*43+'=',ip_cidr='10.9.0.2/32')),
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate(panel,name,args)
