import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import database, auth_service
from auth_security import hash_password, verify_password, csrf_valid, token_digest

class AuthAndIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        database.configure_database("sqlite:///"+str(Path(self.tmp.name)/"test.db"), create_schema=True)
    def tearDown(self):
        database.engine.dispose()
        self.tmp.cleanup()
    def test_argon2_password_hash_and_rejects_wrong_password(self):
        encoded=hash_password("correct horse battery staple")
        self.assertIn("$argon2id$",encoded)
        self.assertTrue(verify_password(encoded,"correct horse battery staple"))
        self.assertFalse(verify_password(encoded,"incorrect password"))
        with self.assertRaises(ValueError): hash_password("short")
    def test_registration_normalizes_email_and_rejects_duplicate(self):
        user=auth_service.create_user("  Person@Example.com ","correct horse battery staple")
        self.assertEqual(user.email,"person@example.com")
        self.assertFalse(user.email_verified)
        with self.assertRaises(ValueError): auth_service.create_user("person@example.com","another secure password")
    def test_authentication_and_bad_password(self):
        user=auth_service.create_user("a@example.com","correct horse battery staple")
        db=database.db_session(); db.get(database.User,user.id).email_verified=True; db.commit(); db.close()
        self.assertIsNotNone(auth_service.authenticate("A@example.com","correct horse battery staple"))
        self.assertIsNone(auth_service.authenticate("a@example.com","wrong password"))
    def test_session_token_digest_and_expiry_resolution(self):
        user=auth_service.create_user("a@example.com","correct horse battery staple")
        token,csrf=auth_service.issue_session(user.id)
        self.assertIsNotNone(auth_service.current_session(token))
        self.assertEqual(auth_service.current_session(token)["csrf_token"],csrf)
        auth_service.revoke_session(token)
        self.assertIsNone(auth_service.current_session(token))
    def test_csrf_comparison(self):
        self.assertTrue(csrf_valid("secret","secret"))
        self.assertFalse(csrf_valid("secret","other"))
        self.assertEqual(len(token_digest("x")),64)
    def test_transactions_are_isolated_by_user(self):
        a=auth_service.create_user("a@example.com","correct horse battery staple")
        b=auth_service.create_user("b@example.com","correct horse battery staple")
        tx={"id":"legacy-1","reason":"Lunch","amount":12.5,"currency":"CAD","date":"2026-12-26","merchant":"Cafe","category":"Food"}
        self.assertEqual(auth_service.upsert_transactions(a.id,[tx])["inserted"],1)
        self.assertEqual(len(auth_service.list_transactions(a.id)),1)
        db=database.db_session(); stored=db.query(database.Transaction).filter_by(user_id=a.id).one(); self.assertEqual(stored.description,"[encrypted]"); self.assertEqual(stored.currency,"XXX"); self.assertTrue(stored.encrypted_payload); db.close()
        self.assertEqual(auth_service.list_transactions(b.id),[])
    def test_legacy_plaintext_transactions_are_encrypted_and_remain_readable(self):
        from datetime import date
        from decimal import Decimal
        from database import Transaction
        user=auth_service.create_user("legacy-encryption@example.com","correct horse battery staple")
        db=database.db_session()
        db.add(Transaction(id="legacy-row",user_id=user.id,external_id="legacy-private-1",kind="expense",description="Secret purchase",merchant="Private Shop",amount=Decimal("19.99"),currency="CAD",transaction_date=date(2026,12,1),category="Shopping",tax_amount=Decimal("0"),status="confirmed",source="manual"))
        db.commit();db.close()
        original=database.DATABASE_URL
        try:
            database.DATABASE_URL="sqlite:///"+str(Path(self.tmp.name)/"test.db")
            database.init_development_database()
            db=database.db_session();stored=db.get(Transaction,"legacy-row")
            self.assertEqual(stored.description,"[encrypted]");self.assertEqual(stored.merchant,"");self.assertEqual(stored.currency,"XXX");self.assertTrue(stored.encrypted_payload);db.close()
            restored=auth_service.list_transactions(user.id)[0]
            self.assertEqual(restored["reason"],"Secret purchase");self.assertEqual(restored["merchant"],"Private Shop");self.assertEqual(restored["amount"],19.99)
        finally: database.DATABASE_URL=original

    def test_import_is_idempotent(self):
        user=auth_service.create_user("a@example.com","correct horse battery staple")
        tx={"id":"legacy-1","reason":"Lunch","amount":12.5,"currency":"CAD","date":"2026-12-26","merchant":"Cafe","category":"Food"}
        self.assertEqual(auth_service.upsert_transactions(user.id,[tx])["inserted"],1)
        self.assertEqual(auth_service.upsert_transactions(user.id,[tx])["updated"],1)
        self.assertEqual(len(auth_service.list_transactions(user.id)),1)
    def test_invalid_financial_payload_rejected(self):
        user=auth_service.create_user("a@example.com","correct horse battery staple")
        for patch in ({"amount":-1},{"currency":"ZZZ"},{"date":"2026-02-31"},{"amount":True}):
            tx={"id":"bad","reason":"Lunch","amount":10,"currency":"CAD","date":"2026-12-26"}
            tx.update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                auth_service.upsert_transactions(user.id,[tx])
    def test_iso_currency_list_accepts_less_common_currencies(self):
        user=auth_service.create_user("currency@example.com","correct horse battery staple")
        tx={"id":"huf-1","reason":"Lunch","amount":1000,"currency":"HUF","date":"2026-12-26","merchant":"Cafe"}
        self.assertEqual(auth_service.upsert_transactions(user.id,[tx])["inserted"],1)
    def test_import_rejects_duplicate_ids_in_one_batch(self):
        user=auth_service.create_user("dupes@example.com","correct horse battery staple")
        tx={"id":"same-id","reason":"Lunch","amount":10,"currency":"CAD","date":"2026-12-26"}
        with self.assertRaises(ValueError):
            auth_service.upsert_transactions(user.id,[tx,tx])
        self.assertEqual(auth_service.list_transactions(user.id),[])
    def test_settings_are_per_user(self):
        a=auth_service.create_user("a@example.com","correct horse battery staple")
        b=auth_service.create_user("b@example.com","correct horse battery staple")
        auth_service.update_settings(a.id,{"language":"zh-CN","currency":"JPY"})
        self.assertEqual(auth_service.get_settings(a.id)["currency"],"JPY")
        self.assertEqual(auth_service.get_settings(b.id)["currency"],"CAD")

    def test_email_verification_token_is_single_use(self):
        user=auth_service.create_user("verify@example.com","correct horse battery staple")
        token=auth_service.create_email_action_token(user.id,"verify_email",3600)
        self.assertTrue(auth_service.consume_email_action_token(token,"verify_email"))
        self.assertFalse(auth_service.consume_email_action_token(token,"verify_email"))
        db=database.db_session()
        try:
            from database import User
            self.assertTrue(db.get(User,user.id).email_verified)
        finally: db.close()
    def test_password_reset_changes_password_and_revokes_sessions(self):
        user=auth_service.create_user("reset@example.com","correct horse battery staple")
        db=database.db_session(); db.get(database.User,user.id).email_verified=True; db.commit(); db.close()
        session,_=auth_service.issue_session(user.id)
        token=auth_service.create_email_action_token(user.id,"password_reset",3600)
        self.assertTrue(auth_service.consume_email_action_token(token,"password_reset","a completely new secure password"))
        self.assertIsNone(auth_service.current_session(session))
        self.assertIsNotNone(auth_service.authenticate("reset@example.com","a completely new secure password"))
        self.assertFalse(auth_service.consume_email_action_token(token,"password_reset","another new secure password"))
if __name__ == "__main__": unittest.main()
