import tempfile
import unittest
from pathlib import Path
from router_registry import RouterRegistry


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.registry = RouterRegistry(self.tmp.name)

    def test_existing_database_preserved(self):
        old = Path(self.tmp.name) / 'route-manager.sqlite3'
        old.write_bytes(b'legacy fixture')
        self.assertEqual(RouterRegistry(self.tmp.name).data_path('legacy'), old)
        self.assertEqual(old.read_bytes(), b'legacy fixture')
        self.assertEqual(len(self.registry.list()), 1)

    def test_independent_paths_and_persistence(self):
        a = self.registry.add('a', 'Router A', ['10.1.0.0/24'])
        b = self.registry.add('b', 'Router B', ['10.2.0.0/24'])
        self.assertNotEqual(self.registry.data_path(a), self.registry.data_path(b))
        self.assertEqual(RouterRegistry(self.tmp.name).resolve('a', '10.1.0.4'), a)
        self.assertEqual(self.registry.resolve('b', '10.2.0.4'), b)
        with self.assertRaises(PermissionError):
            self.registry.resolve('b', '10.1.0.4')
        with self.assertRaises(PermissionError):
            self.registry.resolve('a', '10.9.0.4')

    def test_overlap_rejected(self):
        self.registry.set_networks('legacy', ['10.1.0.0/24'])
        with self.assertRaises(ValueError):
            self.registry.add('a', 'A', ['10.1.0.128/25'])
        b = self.registry.add('b', 'B', ['10.2.0.0/24'])
        with self.assertRaises(ValueError):
            self.registry.set_networks(b, ['10.1.0.0/16'])
        self.assertEqual(self.registry.resolve('b', '10.2.0.4'), b)

    def test_invalid_and_unconfigured(self):
        a = self.registry.add('a', 'A')
        with self.assertRaises(PermissionError):
            self.registry.resolve('a', '10.1.0.4')
        with self.assertRaises(ValueError):
            self.registry.add('a', 'duplicate')
        with self.assertRaises(ValueError):
            self.registry.add('../bad', 'Bad')
        with self.assertRaises(ValueError):
            self.registry.set_networks(a, ['0.0.0.0/0'])
        with self.assertRaises(KeyError):
            self.registry.data_path('../bad')


if __name__ == '__main__':
    unittest.main()
