"""Isolated router registry foundation; not yet wired to the HTTP application."""
import ipaddress
import re
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path


class RouterRegistry:
    """Stable router IDs and disjoint source networks; no REST credentials here."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'routers.sqlite3'
        with self._db() as cx:
            cx.execute('''CREATE TABLE IF NOT EXISTS routers (
                id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL, networks TEXT NOT NULL)''')
            cx.execute("INSERT OR IGNORE INTO routers VALUES ('legacy','default','Default','')")

    @contextmanager
    def _db(self):
        cx = sqlite3.connect(self.path, timeout=10)
        cx.row_factory = sqlite3.Row
        try:
            with cx:
                yield cx
        finally:
            cx.close()

    @staticmethod
    def _networks(values):
        if isinstance(values, str):
            raise ValueError('Supply individual source CIDRs')
        result = []
        for value in values:
            net = ipaddress.ip_network(value, strict=True)
            if net.prefixlen == 0 or net.is_loopback or net.is_multicast or net.is_link_local:
                raise ValueError('Invalid client network')
            result.append(net)
        return sorted(set(result), key=lambda n: (n.version, int(n.network_address), n.prefixlen))

    def _check_networks(self, cx, networks, excluding=None):
        for row in cx.execute('SELECT id,networks FROM routers'):
            if row['id'] == excluding:
                continue
            for existing in self._networks(row['networks'].split()):
                if any(n.version == existing.version and n.overlaps(existing) for n in networks):
                    raise ValueError('Overlapping source networks require isolated ingress')

    def add(self, slug, name, networks=()):
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,47}', slug) or slug == 'default':
            raise ValueError('Invalid or reserved router slug')
        name = name.strip()
        if not name or len(name) > 100:
            raise ValueError('Invalid router name')
        nets = self._networks(networks)
        router_id = uuid.uuid4().hex
        with self._db() as cx:
            cx.execute('BEGIN IMMEDIATE')
            self._check_networks(cx, nets)
            if cx.execute('SELECT 1 FROM routers WHERE slug=?', (slug,)).fetchone():
                raise ValueError('Router slug already exists')
            cx.execute('INSERT INTO routers VALUES (?,?,?,?)',
                       (router_id, slug, name, ' '.join(map(str, nets))))
        return router_id

    def set_networks(self, router_id, networks):
        nets = self._networks(networks)
        with self._db() as cx:
            cx.execute('BEGIN IMMEDIATE')
            self._check_networks(cx, nets, router_id)
            if not cx.execute('UPDATE routers SET networks=? WHERE id=?',
                              (' '.join(map(str, nets)), router_id)).rowcount:
                raise KeyError('Unknown router')

    def list(self):
        with self._db() as cx:
            return [dict(r) for r in cx.execute('SELECT * FROM routers ORDER BY slug')]

    def data_path(self, router_id):
        with self._db() as cx:
            if not cx.execute('SELECT 1 FROM routers WHERE id=?', (router_id,)).fetchone():
                raise KeyError('Unknown router')
        if router_id == 'legacy':
            return self.directory / 'route-manager.sqlite3'
        if not re.fullmatch(r'[a-f0-9]{32}', router_id):
            raise ValueError('Invalid router ID')
        return self.directory / ('router-' + router_id + '.sqlite3')

    def resolve(self, slug, source_ip):
        """Select a candidate by verified source IP; caller must verify live router session too."""
        ip = ipaddress.ip_address(source_ip)
        matches = [r for r in self.list() if any(ip.version == n.version and ip in n
                   for n in self._networks(r['networks'].split()))]
        if len(matches) != 1 or matches[0]['slug'] != slug:
            raise PermissionError('Router/source identity is missing or ambiguous')
        return matches[0]['id']
