"""Frankfurter reference FX rates and historical conversions for Lumoney."""
from __future__ import annotations
import json, ssl, time
from collections import OrderedDict
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
API_BASE = "https://api.frankfurter.dev/v2/rates"
PROVIDER = "Frankfurter (blended reference rates)"
_CACHE = OrderedDict()
_RANGE_CACHE = OrderedDict()
_CACHE_MAX = 512
_LATEST_TTL = 21600
_HISTORICAL_TTL = 2592000
_CURRENCY_LIST_CACHE = {"expires":0,"items":[]}
try:
    import certifi
except ImportError:
    certifi = None
def _ssl_context():
    return ssl.create_default_context(cafile=certifi.where()) if certifi else ssl.create_default_context()
def _valid_code(value):
    if not isinstance(value, str) or len(value) != 3 or not value.isalpha():
        raise ValueError("Currency must be a three-letter ISO code.")
    code = value.upper()
    try:
        import pycountry
        if not pycountry.currencies.get(alpha_3=code):
            raise ValueError("Unsupported ISO 4217 currency code.")
    except ImportError:
        pass
    return code

def available_currencies():
    now = time.time()
    if _CURRENCY_LIST_CACHE["expires"] > now and _CURRENCY_LIST_CACHE["items"]:
        return _CURRENCY_LIST_CACHE["items"]
    req = Request("https://api.frankfurter.dev/v2/currencies", headers={"Accept":"application/json","User-Agent":"Lumoney/1.0"})
    try:
        with urlopen(req, timeout=10, context=_ssl_context()) as response:
            raw = response.read(512 * 1024 + 1)
    except (HTTPError, URLError, TimeoutError, ssl.SSLError) as exc:
        raise RuntimeError("Currency list provider is temporarily unavailable.") from exc
    if len(raw) > 512 * 1024:
        raise RuntimeError("Currency list exceeded the safety limit.")
    try:
        rows = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("Currency list provider returned invalid data.") from None
    if not isinstance(rows, list) or len(rows) > 500:
        raise RuntimeError("Currency list provider returned an unexpected response.")
    items = []
    for row in rows:
        if not isinstance(row, dict): continue
        code, name = row.get("iso_code"), row.get("name")
        if isinstance(code, str) and len(code) == 3 and isinstance(name, str) and len(name) <= 100:
            try: code = _valid_code(code)
            except ValueError: continue
            items.append({"code":code,"name":name,"symbol":str(row.get("symbol") or "")[:12]})
    if not items:
        raise RuntimeError("No currencies are currently available.")
    items.sort(key=lambda item:(item["code"] != "CAD", item["code"]))
    _CURRENCY_LIST_CACHE.update({"expires":now+86400,"items":items})
    return items
def _valid_date(value):
    if value in (None, ""): return None
    if not isinstance(value, str): raise ValueError("Date must use YYYY-MM-DD.")
    try: parsed = date.fromisoformat(value)
    except ValueError: raise ValueError("Date must use YYYY-MM-DD.") from None
    if parsed.isoformat() != value: raise ValueError("Date must use YYYY-MM-DD.")
    return value
def rates_for_date(day=None):
    day = _valid_date(day)
    key = day or "latest"
    now = time.time()
    cached = _CACHE.get(key)
    if cached and cached[0] > now:
        _CACHE.move_to_end(key)
        return cached[1]
    query = ("?"+urlencode({"date":day})) if day else ""
    req = Request(API_BASE+query, headers={"Accept":"application/json","User-Agent":"Lumoney/1.0"})
    try:
        with urlopen(req, timeout=10, context=_ssl_context()) as response: raw=response.read(2*1024*1024+1)
    except (HTTPError, URLError, TimeoutError, ssl.SSLError) as exc:
        raise RuntimeError("Exchange-rate provider is temporarily unavailable.") from exc
    if len(raw)>2*1024*1024: raise RuntimeError("Exchange-rate response exceeded the safety limit.")
    try: rows=json.loads(raw)
    except (UnicodeDecodeError,json.JSONDecodeError): raise RuntimeError("Exchange-rate provider returned invalid data.") from None
    if not isinstance(rows,list) or len(rows)>1000: raise RuntimeError("Exchange-rate provider returned an unexpected response.")
    rate_map={}; observed_dates=set()
    for row in rows:
        if not isinstance(row,dict) or row.get("base")!="EUR": continue
        quote=row.get("quote"); rate=row.get("rate"); observed=row.get("date")
        if isinstance(quote,str) and len(quote)==3 and isinstance(rate,(int,float)) and not isinstance(rate,bool) and 0<rate<1e12:
            rate_map[quote]=float(rate)
            if isinstance(observed,str): observed_dates.add(observed)
    rate_map.setdefault("EUR",1.0)
    if not rate_map: raise RuntimeError("No reference rates are available for the requested date.")
    result={"base":"EUR","date":max(observed_dates) if observed_dates else day,"rates":rate_map,"provider":PROVIDER}
    _CACHE[key]=(now+(_LATEST_TTL if day is None else _HISTORICAL_TTL),result)
    _CACHE.move_to_end(key)
    while len(_CACHE)>_CACHE_MAX: _CACHE.popitem(last=False)
    return result
def convert_amount(amount,source,target,day=None):
    source=_valid_code(source); target=_valid_code(target)
    try: value=float(amount)
    except (TypeError,ValueError): raise ValueError("Amount must be numeric.") from None
    if isinstance(amount,bool) or not (0<=value<1e15): raise ValueError("Amount is outside the supported range.")
    if source==target: return {"amount":round(value,2),"rate":1.0,"rate_date":_valid_date(day),"provider":"Same currency"}
    data=rates_for_date(day); source_rate=data["rates"].get(source); target_rate=data["rates"].get(target)
    if not source_rate or not target_rate: raise LookupError("No reference rate is available for this currency pair.")
    rate=target_rate/source_rate
    return {"amount":round(value*rate,2),"rate":rate,"rate_date":data["date"],"provider":data["provider"]}
def rates_for_range(start_day, end_day, quotes):
    start_day = _valid_date(start_day)
    end_day = _valid_date(end_day)
    if not start_day or not end_day or start_day > end_day:
        raise ValueError("Invalid exchange-rate date range.")
    quote_codes = sorted({_valid_code(code) for code in quotes if code != "EUR"})
    if not quote_codes:
        return {}
    cache_key = (start_day,end_day,tuple(quote_codes))
    cached = _RANGE_CACHE.get(cache_key)
    if cached and cached[0] > time.time():
        _RANGE_CACHE.move_to_end(cache_key)
        return cached[1]
    params = urlencode({"from":start_day,"to":end_day,"base":"EUR","quotes":",".join(quote_codes)})
    req = Request(API_BASE+"?"+params, headers={"Accept":"application/json","User-Agent":"Lumoney/1.0"})
    try:
        with urlopen(req, timeout=15, context=_ssl_context()) as response:
            raw = response.read(2*1024*1024+1)
    except (HTTPError,URLError,TimeoutError,ssl.SSLError) as exc:
        raise RuntimeError("Exchange-rate provider is temporarily unavailable.") from exc
    if len(raw)>2*1024*1024:
        raise RuntimeError("Exchange-rate response exceeded the safety limit.")
    try: rows=json.loads(raw)
    except (UnicodeDecodeError,json.JSONDecodeError):
        raise RuntimeError("Exchange-rate provider returned invalid data.") from None
    if not isinstance(rows,list) or len(rows)>10000:
        raise RuntimeError("Exchange-rate provider returned an unexpected time series.")
    by_day={}
    for row in rows:
        if not isinstance(row,dict) or row.get("base")!="EUR": continue
        observed=row.get("date"); quote=row.get("quote"); rate=row.get("rate")
        if not isinstance(observed,str) or not isinstance(quote,str): continue
        if isinstance(rate,(int,float)) and not isinstance(rate,bool) and 0<rate<1e12:
            by_day.setdefault(observed,{"EUR":1.0})[quote]=float(rate)
    _RANGE_CACHE[cache_key] = (time.time()+_HISTORICAL_TTL,by_day)
    _RANGE_CACHE.move_to_end(cache_key)
    while len(_RANGE_CACHE)>128:
        _RANGE_CACHE.popitem(last=False)
    return by_day

def convert_transactions(items,target):
    target=_valid_code(target)
    if not isinstance(items,list) or len(items)>5000:
        raise ValueError("Provide at most 5,000 transactions.")
    clean=[]
    for item in items:
        if not isinstance(item,dict): raise ValueError("Each transaction must be an object.")
        transaction_day = _valid_date(item.get("date"))
        if not transaction_day:
            raise ValueError("Transaction date is required for historical conversion.")
        clean.append((item,_valid_code(item.get("currency")),transaction_day))
    dated=[day for _,_,day in clean if day]
    if len(set(dated))>90:
        raise ValueError("A conversion batch may contain at most 90 distinct transaction dates.")
    by_day={}
    if dated:
        from datetime import timedelta
        earliest=(date.fromisoformat(min(dated))-timedelta(days=7)).isoformat()
        latest=max(dated)
        if (date.fromisoformat(latest)-date.fromisoformat(earliest)).days>45:
            raise ValueError("A conversion batch may span at most 45 calendar days.")
        needed={currency for _,currency,_ in clean if currency!=target}
        if needed:
            needed.add(target)
            by_day=rates_for_range(earliest,latest,needed)
    available_days=sorted(by_day)
    output=[]
    for item,currency,day in clean:
        identifier=str(item.get("id",""))[:128]
        try:
            try: amount=float(item.get("amount"))
            except (TypeError,ValueError): raise ValueError("Amount must be numeric.") from None
            if isinstance(item.get("amount"),bool) or not (0<=amount<1e15):
                raise ValueError("Amount is outside the supported range.")
            if currency==target:
                converted={"amount":round(amount,2),"rate":1.0,"rate_date":day,"provider":"Same currency"}
            else:
                candidates=[observed for observed in available_days if observed<=day and (date.fromisoformat(day)-date.fromisoformat(observed)).days<=7]
                observed=max(candidates) if candidates else None
                rates=by_day.get(observed,{})
                source_rate=rates.get(currency); target_rate=rates.get(target)
                if not source_rate or not target_rate:
                    raise LookupError("No reference rate is available for this currency pair and date.")
                rate=target_rate/source_rate
                converted={"amount":round(amount*rate,2),"rate":rate,"rate_date":observed,"provider":PROVIDER}
            output.append({"id":identifier,"original_currency":currency,"display_currency":target,
                "converted_amount":converted["amount"],"rate":converted["rate"],"rate_date":converted["rate_date"],
                "provider":converted["provider"],"available":True})
        except (LookupError,RuntimeError,ValueError) as exc:
            output.append({"id":identifier,"original_currency":currency,"display_currency":target,
                "converted_amount":None,"rate":None,"rate_date":None,"provider":PROVIDER,"available":False,"reason":str(exc)})
    return {"display_currency":target,"provider":PROVIDER,"conversions":output}
