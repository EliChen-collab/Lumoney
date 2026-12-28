import base64
import json
import sys
import threading
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
import database
from auth_security import SESSION_COOKIE


class ExpenseVisionValidationTests(unittest.TestCase):
    def valid(self, **overrides):
        item = {
            "type": "expense", "reason": "购买午餐", "amount": 12.5,
            "currency": "cad", "date": "2026-12-26", "merchant": "Cafe",
            "category": "餐饮", "confidence": 0.98, "needs_review": False,
            "review_reason": ""
        }
        item.update(overrides)
        return item

    def test_accepts_multiple_expenses_and_normalizes_currency(self):
        result = server.validate_agent_payload({"transactions": [
            self.valid(), self.valid(reason="乘坐公交", amount=3.25, category="交通")
        ]})
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["currency"], "CAD")
        self.assertFalse(result[0]["needs_review"])

    def test_currency_is_assigned_from_region_not_model_output(self):
        for region, expected in (("CA", "CAD"), ("US", "USD"), ("CN", "CNY"), ("JP", "JPY"), ("DE", "EUR")):
            with self.subTest(region=region):
                currency = server.currency_for_region(region)
                tx = server.validate_transaction(self.valid(currency="ZZZ"), currency=currency)
                self.assertEqual(tx["currency"], expected)
                self.assertFalse(tx["needs_review"])

    def test_rejects_unsupported_region(self):
        with self.assertRaises(ValueError):
            server.currency_for_region("XX")

    def test_income_refund_and_transfer_are_forced_to_review(self):
        for tx_type in ("income", "refund", "transfer"):
            with self.subTest(tx_type=tx_type):
                tx = server.validate_transaction(self.valid(type=tx_type))
                self.assertTrue(tx["needs_review"])
                self.assertTrue(tx["review_reason"])

    def test_missing_or_invalid_amount_is_null_and_requires_review(self):
        for amount in (None, 0, -3, "12.00", True):
            with self.subTest(amount=amount):
                tx = server.validate_transaction(self.valid(amount=amount))
                self.assertIsNone(tx["amount"])
                self.assertTrue(tx["needs_review"])

    def test_invalid_currency_and_date_are_cleared_and_reviewed(self):
        tx = server.validate_transaction(self.valid(currency="US dollars", date="2026-02-31"))
        self.assertEqual(tx["currency"], "CAD")
        self.assertEqual(tx["date"], "")
        self.assertTrue(tx["needs_review"])

    def test_low_confidence_requires_review(self):
        tx = server.validate_transaction(self.valid(confidence=0.4))
        self.assertTrue(tx["needs_review"])

    def test_rejects_unexpected_transaction_schema_fields(self):
        item = self.valid()
        item["unexpected"] = "not allowed"
        with self.assertRaises(ValueError):
            server.validate_transaction(item)

    def test_rejects_missing_transactions_array(self):
        with self.assertRaises(ValueError):
            server.validate_agent_payload({"expense": self.valid()})

    def test_rejects_non_object_transaction(self):
        with self.assertRaises(ValueError):
            server.validate_agent_payload({"transactions": ["not an object"]})

    def test_rejects_more_than_100_transactions(self):
        with self.assertRaises(ValueError):
            server.validate_agent_payload({"transactions": [self.valid()] * 101})

    def test_unknown_type_is_safe_and_reviewed(self):
        tx = server.validate_transaction(self.valid(type="unexpected"))
        self.assertEqual(tx["type"], "unknown")
        self.assertTrue(tx["needs_review"])

    def test_extract_endpoint_sends_deepseek_vision_and_returns_multiple_items(self):
        class FakeResponse:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, size=-1):
                payload = {"choices": [{"message": {"content": json.dumps({"transactions": [
                    self_item, dict(self_item, reason="地铁车费", amount=3.0, category="交通")
                ]})}}]}
                return json.dumps(payload).encode("utf-8")

        self_item = self.valid()
        old = (server.AI_API_URL, server.AI_API_KEY, server.AI_MODEL)
        server.AI_API_URL = "https://api.deepseek.com/chat/completions"
        server.AI_API_KEY = "test-only-key"
        server.AI_MODEL = "deepseek-flash"
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        seen = {}
        def fake_urlopen(req, timeout, context):
            seen["context"] = context
            seen["auth"] = req.get_header("Authorization")
            seen["payload"] = json.loads(req.data.decode("utf-8"))
            return FakeResponse()
        try:
            image = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes").decode("ascii")
            tmp = tempfile.TemporaryDirectory()
            database.configure_database("sqlite:///" + str(Path(tmp.name) / "api.db"), create_schema=True)
            user = server.auth_service.create_user("vision@example.com", "a secure password phrase")
            db=database.db_session(); db.get(database.User,user.id).email_verified=True; db.commit(); db.close()
            session_token, csrf = server.auth_service.issue_session(user.id)
            req = Request("http://127.0.0.1:%d/api/extract" % httpd.server_address[1],
                          data=json.dumps({"image": image, "region": "US"}).encode("utf-8"),
                          headers={"Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % httpd.server_address[1],
                                   "Cookie": SESSION_COOKIE + "=" + session_token, "X-CSRF-Token": csrf}, method="POST")
            with patch.object(server, "urlopen", side_effect=fake_urlopen):
                response = json.load(urlopen(req))
            self.assertIsNotNone(seen["context"])
            self.assertEqual(seen["auth"], "Bearer test-only-key")
            self.assertEqual(seen["payload"]["model"], "deepseek-flash")
            self.assertEqual(seen["payload"]["response_format"], {"type": "json_object"})
            self.assertEqual(len(response["transactions"]), 2)
            self.assertEqual(response["transactions"][0]["currency"], "USD")
            self.assertEqual(response["transactions"][1]["reason"], "地铁车费")
            self.assertFalse(response["saved"])
            self.assertEqual(server.auth_service.list_transactions(user.id), [])
            batch_req = Request("http://127.0.0.1:%d/api/extract" % httpd.server_address[1],
                                data=json.dumps({"documents": [{"filename": "first.png", "data": image},
                                                               {"filename": "second.png", "data": image}], "region": "US"}).encode("utf-8"),
                                headers={"Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % httpd.server_address[1],
                                         "Cookie": SESSION_COOKIE + "=" + session_token, "X-CSRF-Token": csrf}, method="POST")
            with patch.object(server, "urlopen", side_effect=fake_urlopen):
                batch_response = json.load(urlopen(batch_req))
            self.assertEqual(len(batch_response["documents"]), 2)
            self.assertEqual(len(batch_response["transactions"]), 4)
            self.assertFalse(batch_response["saved"])
            self.assertEqual(server.auth_service.list_transactions(user.id), [])
        finally:
            httpd.shutdown()
            httpd.server_close()
            database.engine.dispose()
            tmp.cleanup()
            server.AI_API_URL, server.AI_API_KEY, server.AI_MODEL = old


class ApiTLSContextTests(unittest.TestCase):
    def test_uses_certifi_bundle_when_available(self):
        class FakeCertifi:
            @staticmethod
            def where():
                return "/test/ca-bundle.pem"

        sentinel = object()
        with patch.object(server, "_certifi", FakeCertifi), patch.object(
            server.ssl, "create_default_context", return_value=sentinel
        ) as create_context:
            self.assertIs(server.create_api_ssl_context(), sentinel)
        create_context.assert_called_once_with(cafile="/test/ca-bundle.pem")

    def test_falls_back_to_system_trust_store_without_certifi(self):
        sentinel = object()
        with patch.object(server, "_certifi", None), patch.object(
            server.ssl, "create_default_context", return_value=sentinel
        ) as create_context:
            self.assertIs(server.create_api_ssl_context(), sentinel)
        create_context.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
