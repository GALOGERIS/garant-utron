import tempfile
import unittest
from pathlib import Path

from bot.storage import Storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.temp.name) / "test.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_users_and_deal(self):
        self.storage.register_user({"id": 1, "username": "buyer", "first_name": "Buyer"})
        self.storage.register_user({"id": 2, "username": "seller", "first_name": "Seller"})
        self.assertEqual(self.storage.find_user_by_username("BUYER")["user_id"], 1)
        deal = self.storage.create_deal(1, 1, 2)
        self.assertEqual(deal["status"], "awaiting_role")
        self.assertEqual(deal["fee_percent"], "5")
        self.assertTrue(self.storage.has_open_pair(2, 1))
        self.assertEqual(self.storage.pending_count_for(1), 1)

    def test_open_pair_returns_diagnostic_details_and_cancelled_pair_unblocks(self):
        self.storage.register_user({"id": 10, "username": "one", "first_name": "One"})
        self.storage.register_user({"id": 20, "username": "two", "first_name": "Two"})
        deal = self.storage.create_deal(10, 10, 20)
        blocking = self.storage.find_open_pair(20, 10)
        self.assertEqual(blocking["id"], deal["id"])
        self.assertEqual(blocking["status"], "awaiting_role")
        self.assertTrue(blocking["created_at"])
        self.assertEqual(self.storage.list_deals_for_user(20)[0]["id"], deal["id"])
        self.storage.update_deal(deal["id"], status="cancelled")
        self.assertIsNone(self.storage.find_open_pair(10, 20))

    def test_settings(self):
        self.storage.set_setting("default_fee", "7.5")
        self.assertEqual(self.storage.get_setting("default_fee"), "7.5")
        self.storage.ensure_setting("default_fee", "10")
        self.assertEqual(self.storage.get_setting("default_fee"), "7.5")


    def test_guarantor_settings_are_private_and_isolated(self):
        self.storage.grant_guarantor(100, 999)
        self.storage.grant_guarantor(200, 999)
        self.storage.set_guarantor_setting(100, "belarusbank_card", "1111 2222 3333 4444")
        self.storage.set_guarantor_setting(100, "ton_wallet", "OWNER_WALLET")
        self.storage.set_guarantor_setting(200, "belarusbank_card", "5555 6666 7777 8888")

        self.assertEqual(self.storage.get_guarantor_setting(100, "belarusbank_card"), "1111 2222 3333 4444")
        self.assertEqual(self.storage.get_guarantor_setting(200, "belarusbank_card"), "5555 6666 7777 8888")
        self.assertIsNone(self.storage.get_guarantor_setting(200, "ton_wallet"))
        self.assertEqual(self.storage.all_guarantor_settings(200).get("ton_wallet"), None)
        self.assertEqual(self.storage.all_guarantor_settings(200)["default_fee"], "5")

    def test_legacy_settings_migrate_only_to_owner_profile(self):
        self.storage.set_setting("belarusbank_card", "LEGACY_OWNER_CARD")
        self.storage.set_setting("review_url", "https://t.me/owner_reviews")
        self.storage.grant_guarantor(100, 999)
        self.storage.migrate_legacy_settings_to_guarantor(100)
        self.storage.grant_guarantor(200, 100)

        self.assertEqual(self.storage.get_guarantor_setting(100, "belarusbank_card"), "LEGACY_OWNER_CARD")
        self.assertEqual(self.storage.get_guarantor_setting(200, "belarusbank_card"), None)
        self.assertEqual(self.storage.get_guarantor_setting(200, "review_url"), None)

    def test_claim_applies_assigned_guarantor_default_fee(self):
        self.storage.grant_guarantor(111, 999)
        self.storage.bind_guarantor_chat(111, -100111)
        self.storage.set_guarantor_setting(111, "default_fee", "7.5")
        deal = self.storage.create_deal(10, 10, 20)
        self.storage.update_deal(deal["id"], status="pending")
        self.storage.claim_deal(deal["id"], 111, -100111)
        self.assertEqual(self.storage.get_deal(deal["id"])["fee_percent"], "7.5")

    def test_guarantor_grant_revoke_and_restore(self):
        record = self.storage.grant_guarantor(123456, 999)
        self.assertEqual(record["user_id"], 123456)
        self.assertTrue(self.storage.is_guarantor(123456))
        self.assertTrue(self.storage.revoke_guarantor(123456))
        self.assertFalse(self.storage.is_guarantor(123456))
        self.assertFalse(self.storage.revoke_guarantor(123456))
        self.storage.grant_guarantor(123456, 999)
        self.assertTrue(self.storage.is_guarantor(123456))

    def test_guarantor_chat_binding_is_unique(self):
        self.storage.grant_guarantor(111, 999)
        self.storage.grant_guarantor(222, 999)
        self.storage.bind_guarantor_chat(111, -100123)
        self.assertEqual(self.storage.get_guarantor(111)["group_chat_id"], -100123)
        self.assertEqual(self.storage.get_guarantor_by_chat(-100123)["user_id"], 111)
        with self.assertRaises(ValueError):
            self.storage.bind_guarantor_chat(222, -100123)
        self.assertTrue(self.storage.unbind_guarantor_chat(111))
        self.assertIsNone(self.storage.get_guarantor_by_chat(-100123))

    def test_inactive_guarantor_cannot_bind_group(self):
        self.storage.grant_guarantor(333, 999)
        self.storage.revoke_guarantor(333)
        with self.assertRaises(ValueError):
            self.storage.bind_guarantor_chat(333, -100333)


    def test_claim_is_atomic_and_scoped_to_guarantor(self):
        self.storage.grant_guarantor(111, 999)
        self.storage.grant_guarantor(222, 999)
        self.storage.bind_guarantor_chat(111, -100111)
        self.storage.bind_guarantor_chat(222, -100222)
        deal = self.storage.create_deal(10, 10, 20)
        self.storage.update_deal(deal["id"], status="pending")

        self.assertTrue(self.storage.claim_deal(deal["id"], 111, -100111))
        with self.assertRaises(ValueError):
            self.storage.claim_deal(deal["id"], 222, -100222)

        claimed = self.storage.get_deal(deal["id"])
        self.assertEqual(claimed["assigned_guarantor_id"], 111)
        self.assertEqual(claimed["working_chat_id"], -100111)

    def test_two_guarantors_can_have_separate_active_deals(self):
        self.storage.grant_guarantor(111, 999)
        self.storage.grant_guarantor(222, 999)
        self.storage.bind_guarantor_chat(111, -100111)
        self.storage.bind_guarantor_chat(222, -100222)
        first = self.storage.create_deal(10, 10, 20)
        second = self.storage.create_deal(30, 30, 40)
        for deal, guarantor, chat in ((first, 111, -100111), (second, 222, -100222)):
            self.storage.update_deal(deal["id"], status="pending")
            self.storage.claim_deal(deal["id"], guarantor, chat)
            self.storage.update_deal(deal["id"], status="active")

        self.assertEqual(self.storage.get_active_deal_for_guarantor(111)["id"], first["id"])
        self.assertEqual(self.storage.get_active_deal_for_guarantor(222)["id"], second["id"])

    def test_same_guarantor_cannot_claim_while_another_deal_is_active(self):
        self.storage.grant_guarantor(111, 999)
        self.storage.bind_guarantor_chat(111, -100111)
        first = self.storage.create_deal(10, 10, 20)
        second = self.storage.create_deal(30, 30, 40)
        self.storage.update_deal(first["id"], status="pending")
        self.storage.claim_deal(first["id"], 111, -100111)
        self.storage.update_deal(first["id"], status="active")
        self.storage.update_deal(second["id"], status="pending")
        with self.assertRaisesRegex(ValueError, "завершите свою сделку"):
            self.storage.claim_deal(second["id"], 111, -100111)

    def test_legacy_global_active_index_is_removed_during_migration(self):
        with self.storage.connect() as conn:
            conn.execute(
                "CREATE UNIQUE INDEX deals_one_active_idx ON deals(status) "
                "WHERE status IN ('active', 'dispute')"
            )
        Storage(self.storage.path)
        with self.storage.connect() as conn:
            names = {row["name"] for row in conn.execute("PRAGMA index_list(deals)")}
        self.assertNotIn("deals_one_active_idx", names)
        self.assertIn("deals_one_active_per_guarantor_idx", names)

    def test_claim_requires_active_guarantor_and_own_bound_group(self):
        self.storage.grant_guarantor(111, 999)
        self.storage.grant_guarantor(222, 999)
        self.storage.bind_guarantor_chat(111, -100111)
        deal = self.storage.create_deal(10, 10, 20)
        self.storage.update_deal(deal["id"], status="pending")
        with self.assertRaises(ValueError):
            self.storage.claim_deal(deal["id"], 222, -100222)
        with self.assertRaises(ValueError):
            self.storage.claim_deal(deal["id"], 111, -100999)


if __name__ == "__main__":
    unittest.main()
