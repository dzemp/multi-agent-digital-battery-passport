import json
import re
import tempfile
import unittest
from unittest.mock import patch

import helpers
from fastapi.testclient import TestClient

from passport import domain, exec_views
from passport.blobs import LocalBlobs
from passport.config import Settings
from passport.perf import ReadTiming, read_timing
from passport.service import PassportService
from passport.store import MemoryStore, MemoryTx, StoreError
from passport.web import create_app

OPERATOR = {"x-local-user": "operator", "x-local-roles": "Passport.Operator"}


class ReadPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.service = PassportService(MemoryStore(), LocalBlobs(self.enterContext(tempfile.TemporaryDirectory())))
        self.client = self.enterContext(TestClient(create_app(Settings(auth_mode="local", worker=False), self.service)))

    def add_series(self, label, count, sequence):
        series, build, lot = f"SERIES-{label}", f"BUILD-{sequence}", f"LOT-{label}"
        rows = [dict(helpers.battery(f"{label}-{i:03d}", lot), series_id=series) for i in range(count)]
        files = helpers.make_package(build, sequence, rows)
        manifest = json.loads(files["manifest.json"])
        manifest["series_id"] = series
        files["manifest.json"] = helpers.dumps(manifest)
        helpers.put_package(self.service.blobs, build, files)
        self.assertEqual(self.service.import_package(build, helpers.OPERATOR, f"import-{label}")[0], 200)
        self.service.drain_outbox(limit=count + 1)

    def test_listing_query_budget_and_series_scope_at_150_batteries(self):
        self.add_series("MAIN", 5, 1)
        paths = ("/exec?series=all", "/exec?series=SERIES-MAIN", "/?series=all", "/?series=SERIES-MAIN", "/passports")

        def request_pages():
            return {p: self.client.get(p, headers=OPERATOR) for p in paths}

        def count(response):
            self.assertEqual(response.status_code, 200)
            return int(re.search(r'desc="(\d+) queries"', response.headers["server-timing"])[1])

        small = {p: count(r) for p, r in request_pages().items()}
        self.add_series("BETA", 70, 2)
        self.add_series("GAMMA", 75, 3)
        reads = []
        original = MemoryTx.select

        def trace(tx, table, **filters):
            if table in ("PassportState", "PackageComposition"):
                reads.append((table, filters.get("battery_id")))
            return original(tx, table, **filters)

        with patch.object(MemoryTx, "select", trace):
            for path, response in request_pages().items():
                with self.subTest(path=path):
                    self.assertLessEqual(count(response), 40)
                    self.assertLessEqual(count(response), small[path] + 3)
        self.assertEqual(len(self.client.get("/passports").json()["passports"]), 150)
        reads.clear()
        with patch.object(MemoryTx, "select", trace):
            response = self.client.get("/exec?series=SERIES-MAIN", headers=OPERATOR)
        self.assertIn("MAIN-000", response.text)
        self.assertNotIn("BETA-000", response.text)
        self.assertNotIn("GAMMA-000", response.text)
        self.assertEqual(set(reads[0][1]), {f"MAIN-{i:03d}" for i in range(5)})
        self.assertTrue(all(set(ids) == set(reads[0][1]) for _, ids in reads))

    def test_batch_keeps_receipts_links_and_report_values(self):
        self.add_series("MAIN", 2, 1)
        with self.service.store.transaction() as tx:
            original = tx.get("PassportState", "MAIN-000")
            tx.insert("PassportState", {**original, "battery_id": "MAIN-SL1"})
            tx.insert("PassportVersions", {**tx.get("PassportVersions", "MAIN-000", 1), "battery_id": "MAIN-SL1"})
            tx.insert("PassportLinks", {"battery_id": "MAIN-000", "linked_id": "MAIN-SL1", "link_type": "successor"})
            tx.insert("PassportLinks", {"battery_id": "MAIN-SL1", "linked_id": "MAIN-000", "link_type": "predecessor"})
            tx.insert("SecondLifeRequests", {"request_id": "SL-1", "battery_id": "MAIN-000", "status": "approved",
                                             "illustrative_value_eur": 25})
        ids = ["MAIN-000", "MAIN-001", "MAIN-SL1"]
        rows, board = self.service.passport_listing(ids)
        self.assertEqual(rows, [self.service.public_passport(b) for b in ids])
        self.assertEqual(board, {"committed": 2, "total": 2, "successors": 1,
                                 "text": "2 of 2 passports committed; 1 successor passport"})
        expected = []
        with self.service.store.read() as tx:
            for battery in ids:
                state = tx.get("PassportState", battery)
                inputs = self.service.inputs(tx, self.service.package_row(tx, state))
                shares = domain.recycled_shares(inputs["composition"], inputs["lots"])
                value = 25 if battery == ids[0] else None
                expected.append(domain.report_row(state, *self.service._views(tx, state), shares,
                                                  self.service.successor(tx, battery), value,
                                                  series_id="SERIES-MAIN"))
        self.assertEqual(self.service.report_rows(ids), expected)
        self.assertEqual([r["snapshot_state"] for r in rows], ["written", "written", "pending"])
        self.service.agent_mode = True
        with patch.object(self.service, "_enqueue_supplier_trigger") as enqueue:
            with self.service.store.transaction() as tx:
                self.service._enqueue_lot_triggers(tx, "LOT-MAIN")
            self.assertEqual([call.args[-1] for call in enqueue.call_args_list], ids)

    def test_snapshot_load_is_batched_across_series(self):
        for sequence, label in enumerate(("MAIN", "BETA", "GAMMA"), 1):
            self.add_series(label, sequence, sequence)
        timing = ReadTiming()
        token = read_timing.set(timing)
        try:
            snapshots = exec_views.series_snapshots(self.service, limit=5)
        finally:
            read_timing.reset(token)
        self.assertEqual([(s["series_id"], s["total_batteries"]) for s in snapshots],
                         [("SERIES-GAMMA", 3), ("SERIES-BETA", 2), ("SERIES-MAIN", 1)])
        self.assertEqual(timing.reads, 1)
        self.assertLessEqual(timing.queries, 25)

    def test_weekly_watch_does_not_take_a_write_lock_again(self):
        self.service.agent_mode = True
        with patch.object(self.service.store, "transaction", wraps=self.service.store.transaction) as writes:
            self.assertTrue(self.service.schedule_due_watch())
            self.assertFalse(self.service.schedule_due_watch())
            writes.assert_called_once()

    def test_memory_snapshot_stays_stable_during_queue_updates(self):
        self.add_series("MAIN", 1, 1)
        store = self.service.store
        with store.transaction() as tx:
            tx.insert("Outbox", {"kind": "snapshot", "status": "pending", "attempts": 0})
        with store.read() as snapshot:
            claimed = store.claim_outbox()
            with self.assertRaises(StoreError):
                snapshot.insert("Outbox", {"kind": "snapshot"})
            store.finish_outbox(claimed["outbox_id"])
            self.assertEqual(snapshot.get("Outbox", claimed["outbox_id"])["status"], "pending")
        with store.read() as snapshot:
            self.assertEqual(snapshot.get("Outbox", claimed["outbox_id"])["status"], "done")

    def test_css_can_be_cached_without_caching_the_page(self):
        page = self.client.get("/", headers={**OPERATOR, "Accept-Encoding": "gzip"})
        self.assertEqual(page.headers["content-encoding"], "gzip")
        self.assertEqual(page.headers["cache-control"], "no-store")
        path = re.search(r'href="(/static/passport\.css\?v=\w+)"', page.text)[1]
        asset = self.client.get(path)
        self.assertEqual(asset.status_code, 200)
        self.assertIn("immutable", asset.headers["cache-control"])
        self.assertIn("--ink:", asset.text)
