import sys, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import currency_service

class CurrencyServiceTests(unittest.TestCase):
    def setUp(self):
        currency_service._CACHE.clear()
    def test_cross_rate_conversion_uses_eur_reference(self):
        data={"date":"2026-12-24","rates":{"EUR":1.0,"CAD":1.5,"USD":1.2},"provider":currency_service.PROVIDER}
        with patch.object(currency_service,"rates_for_date",return_value=data):
            result=currency_service.convert_amount(15,"CAD","USD","2026-12-24")
        self.assertAlmostEqual(result["rate"],0.8)
        self.assertEqual(result["amount"],12.0)
        self.assertEqual(result["rate_date"],"2026-12-24")
    def test_same_currency_does_not_need_network(self):
        with patch.object(currency_service,"rates_for_date",side_effect=AssertionError("network must not be used")):
            result=currency_service.convert_amount(123.456,"CAD","CAD","2026-12-26")
        self.assertEqual(result["amount"],123.46)
        self.assertEqual(result["rate"],1.0)
    def test_missing_currency_is_not_guessed(self):
        data={"date":"2026-12-24","rates":{"EUR":1.0,"CAD":1.5},"provider":currency_service.PROVIDER}
        with patch.object(currency_service,"rates_for_date",return_value=data):
            with self.assertRaises(LookupError):
                currency_service.convert_amount(10,"CAD","XTS","2026-12-24")
    def test_batch_returns_unavailable_instead_of_fake_amount(self):
        data={"date":"2026-12-24","rates":{"EUR":1.0,"CAD":1.5},"provider":currency_service.PROVIDER}
        items=[{"id":"one","amount":10,"currency":"CAD","date":"2026-12-24"}]
        with patch.object(currency_service,"rates_for_date",return_value=data):
            result=currency_service.convert_transactions(items,"XTS")
        self.assertFalse(result["conversions"][0]["available"])
        self.assertIsNone(result["conversions"][0]["converted_amount"])
        self.assertEqual(items[0]["amount"],10)
    def test_batch_uses_one_time_series_request_and_previous_available_date(self):
        rows=[
            {"date":"2026-12-24","base":"EUR","quote":"CAD","rate":1.5},
            {"date":"2026-12-24","base":"EUR","quote":"USD","rate":1.2},
        ]
        with patch.object(currency_service,"rates_for_range",return_value={"2026-12-24":{"EUR":1.0,"CAD":1.5,"USD":1.2}}) as fetch:
            result=currency_service.convert_transactions([
                {"id":"a","amount":15,"currency":"CAD","date":"2026-12-24"},
                {"id":"b","amount":30,"currency":"CAD","date":"2026-12-25"},
            ],"USD")
        self.assertEqual(fetch.call_count,1)
        self.assertEqual(result["conversions"][0]["converted_amount"],12.0)
        self.assertEqual(result["conversions"][1]["rate_date"],"2026-12-24")
    def test_batch_requires_transaction_date(self):
        with self.assertRaises(ValueError):
            currency_service.convert_transactions([{"id":"a","amount":1,"currency":"CAD"}],"USD")
    def test_time_series_cache_reuses_same_range_and_currency_set(self):
        data={"2026-12-24":{"EUR":1.0,"CAD":1.5,"USD":1.2}}
        with patch.object(currency_service,"urlopen") as fetch:
            class Response:
                def __enter__(self): return self
                def __exit__(self,*args): pass
                def read(self,n): return b'[{"date":"2026-12-24","base":"EUR","quote":"CAD","rate":1.5},{"date":"2026-12-24","base":"EUR","quote":"USD","rate":1.2}]'
            fetch.return_value=Response()
            one=currency_service.rates_for_range("2026-12-17","2026-12-24",["CAD","USD"])
            two=currency_service.rates_for_range("2026-12-17","2026-12-24",["USD","CAD"])
        self.assertEqual(one,two)
        self.assertEqual(fetch.call_count,1)
    def test_batch_rejects_excessive_date_span(self):
        with self.assertRaises(ValueError):
            currency_service.convert_transactions([
                {"id":"a","amount":1,"currency":"CAD","date":"2026-01-01"},
                {"id":"b","amount":1,"currency":"CAD","date":"2026-12-01"},
            ],"USD")

    def test_invalid_date_and_currency_rejected(self):
        with self.assertRaises(ValueError): currency_service.convert_amount(10,"CAD","USD","2026-02-30")
        with self.assertRaises(ValueError): currency_service.convert_amount(10,"CA","USD")
    def test_rate_cache_parses_provider_rows(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def read(self,n): return b'[{"date":"2026-12-24","base":"EUR","quote":"CAD","rate":1.5}]'
        with patch.object(currency_service,"urlopen",return_value=Response()):
            one=currency_service.rates_for_date("2026-12-24")
            two=currency_service.rates_for_date("2026-12-24")
        self.assertEqual(one,two)
        self.assertEqual(one["rates"]["CAD"],1.5)

if __name__ == "__main__": unittest.main()
