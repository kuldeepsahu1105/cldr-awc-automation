import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "collections/ansible_collections/cldr/automation/plugins/module_utils/awc_credentials.py"
SPEC = importlib.util.spec_from_file_location("awc_credentials", PATH)
STORE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STORE)


class AwcCredentialStoreTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(os.path.realpath(self.temporary.name))
        self.env = mock.patch.dict(os.environ, {"AWC_CREDENTIAL_HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temporary.cleanup()

    def store(self, origin="https://Console.EXAMPLE:443/", user="admin"):
        return STORE.AwcCredentialStore(origin, user)

    def test_scoped_persistence_permissions_and_canonical_origins(self):
        with self.store() as store:
            self.assertIsNone(store.load())
            store.reserve()
            store.save("client", "secret")
        with self.store("https://console.example", "admin") as store:
            self.assertEqual(store.load(), ("client", "secret"))
        with self.store("https://console.example:444", "admin") as store:
            self.assertIsNone(store.load())
            store.reserve()
            store.save("other-client", "other-secret")
        with self.store("https://console.example", "another-admin") as store:
            self.assertIsNone(store.load())
            store.reserve()
            store.save("third-client", "third-secret")
        directory = self.home / ".cldr-awc-automation" / "access-keys"
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(len(list(directory.glob("*.json"))), 3)
        for path in directory.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("admin", " ".join(path.name for path in directory.iterdir()))

    def test_pending_marker_prevents_recreation_and_mismatches_fail_closed(self):
        with self.store() as store:
            store.reserve()
        with self.store() as store:
            with self.assertRaisesRegex(STORE.AwcCredentialError, "uncertain"):
                store.load()
        marker = next((self.home / ".cldr-awc-automation" / "access-keys").glob("*.pending"))
        marker.write_text(json.dumps({"identity": {"origin": "https://another", "admin_username": "admin"}}))
        with self.store() as store:
            with self.assertRaisesRegex(STORE.AwcCredentialError, "does not match"):
                store.load()

    def test_invalid_or_partial_storage_does_not_trigger_recreation(self):
        with self.store() as store:
            store.reserve()
            directory = self.home / ".cldr-awc-automation" / "access-keys"
            marker = directory / store.pending
            credentials = directory / store.filename
            marker.write_text(json.dumps({"identity": store.identity, "state": "unexpected"}))
            with self.assertRaisesRegex(STORE.AwcCredentialError, "reservation is invalid"):
                store.load()
            marker.write_text(json.dumps({"identity": store.identity, "state": "creation-pending"}))
            credentials.write_text('{"identity":')
            credentials.chmod(0o600)
            with self.assertRaisesRegex(STORE.AwcCredentialError, "invalid"):
                store.load()

    def test_saved_key_with_pending_marker_is_reused_and_marker_removed(self):
        with self.store() as store:
            store.reserve()
            store.save("client", "secret")
            store.reserve()
            marker = self.home / ".cldr-awc-automation" / "access-keys" / store.pending
            self.assertEqual(store.load(), ("client", "secret"))
            self.assertFalse(marker.exists())

    def test_refuses_symlinks_hardlinks_and_unsafe_permissions(self):
        target = self.home / "other"
        target.mkdir()
        (self.home / ".cldr-awc-automation").symlink_to(target, target_is_directory=True)
        with self.assertRaises(STORE.AwcCredentialError):
            with self.store():
                pass
        (self.home / ".cldr-awc-automation").unlink()
        with self.store() as store:
            directory = self.home / ".cldr-awc-automation" / "access-keys"
            outside = self.home / "outside"
            outside.write_text("unchanged")
            (directory / store.filename).symlink_to(outside)
            with self.assertRaises(STORE.AwcCredentialError):
                store.load()
            self.assertEqual(outside.read_text(), "unchanged")
            (directory / store.filename).unlink()
            outside.chmod(0o600)
            os.link(outside, directory / store.filename)
            with self.assertRaisesRegex(STORE.AwcCredentialError, "hard links"):
                store.load()
            (directory / store.filename).unlink()
            store.reserve()
            store.save("client", "secret")
            (directory / store.filename).chmod(0o644)
            with self.assertRaisesRegex(STORE.AwcCredentialError, "private"):
                store.load()

    def test_concurrent_callers_create_only_one_pair(self):
        creations = []

        def run():
            with self.store() as store:
                cached = store.load()
                if cached:
                    return cached
                store.reserve()
                creations.append("created")
                time.sleep(0.1)
                store.save("client", "secret")
                return "client", "secret"

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
            results = list(executor.map(lambda _: run(), range(5)))
        self.assertEqual(creations, ["created"])
        self.assertEqual(results, [("client", "secret")] * 5)


if __name__ == "__main__":
    unittest.main()
