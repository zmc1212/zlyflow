from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.app.provider_limits import ProviderLimitManager, ProviderLimitPolicy
from backend.app.provider_video_capacity import ProviderVideoCapacity, ProviderVideoTaskConflict
from backend.app.storage import JobStore


class ProviderVideoCapacityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = JobStore(Path(self.temp_dir.name) / "video-capacity.db")
        self.manager = ProviderLimitManager(self.store)
        self.manager.save(
            ProviderLimitPolicy(
                pool="kling", kind="video", model="kling-v1-6",
                enabled=True, max_inflight=1, submit_rpm=10, poll_rps=2,
            )
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_known_task_survives_tracker_reconstruction_and_finishes_once(self) -> None:
        capacity = ProviderVideoCapacity(self.store, self.manager)
        lease = capacity.acquire_submit("kling", "kling-v1-6", "generation-1")
        capacity.mark_known(lease, "kling", "kling-v1-6", "remote-1")
        self.assertEqual(self.manager.snapshot()[1][0]["inflight"], 1)

        capacity.shutdown()
        restored = ProviderVideoCapacity(self.store, self.manager)
        self.assertEqual(restored.restore_active(), 1)
        self.assertEqual(self.manager.snapshot()[1][0]["inflight"], 1)

        reused = restored.acquire_submit("kling", "kling-v1-6", "generation-1")
        self.assertEqual(reused.existing_remote_task_id, "remote-1")
        self.assertEqual(self.manager.snapshot()[1][0]["inflight"], 1)

        self.assertTrue(restored.finish("kling", "kling-v1-6", "remote-1", state="completed"))
        self.assertFalse(restored.finish("kling", "kling-v1-6", "remote-1", state="completed"))
        self.assertEqual(self.manager.snapshot()[1][0]["inflight"], 0)

    def test_uncertain_submit_blocks_automatic_resubmit(self) -> None:
        capacity = ProviderVideoCapacity(self.store, self.manager)
        lease = capacity.acquire_submit("kling", "kling-v1-6", "generation-2")
        capacity.mark_uncertain(lease, error="read timeout")
        with self.assertRaises(ProviderVideoTaskConflict):
            capacity.acquire_submit("kling", "kling-v1-6", "generation-2")

        capacity.shutdown()
        restored = ProviderVideoCapacity(self.store, self.manager)
        self.assertEqual(restored.restore_active(), 1)
        self.assertEqual(self.manager.snapshot()[1][0]["inflight"], 1)

    def test_expiry_uses_compare_and_set_before_releasing_permit(self) -> None:
        capacity = ProviderVideoCapacity(self.store, self.manager)
        lease = capacity.acquire_submit("kling", "kling-v1-6", "generation-3")
        capacity.mark_known(lease, "kling", "kling-v1-6", "remote-3")
        with self.store.connection() as connection:
            connection.execute(
                "UPDATE provider_video_capacity_tasks SET expires_at = ? WHERE task_id = ?",
                ("2000-01-01T00:00:00+00:00", lease.task_id),
            )
        self.assertEqual(capacity.expire_stale(), 1)
        self.assertEqual(self.manager.snapshot()[1][0]["inflight"], 0)
        record = capacity.record_for_remote("kling", "remote-3", model="kling-v1-6")
        self.assertEqual(record["state"], "expired")


if __name__ == "__main__":
    unittest.main()
