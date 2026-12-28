#!/usr/bin/env python3
"""Lumoney HTTP application with verified-TLS DeepSeek extraction and secure account APIs."""
import base64
import json
import math
import mimetypes
import os
import re
import ssl
import uuid
from datetime import date
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, unquote, parse_qs
from urllib.request import Request, urlopen
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

import auth_service
import database
import email_delivery
import currency_service
from document_ingestion import DocumentInputError, validate_document_batch, document_images, mark_duplicate_candidates
from auth_security import SESSION_COOKIE, SESSION_TTL_SECONDS, csrf_valid, rate_limited
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "4317"))
APP_ENV = os.environ.get("APP_ENV", "development").lower()
AI_API_URL = os.environ.get("AI_API_URL", "https://api.deepseek.com/chat/completions")
AI_API_KEY = os.environ.get("AI_API_KEY", "")
AI_MODEL = os.environ.get("AI_MODEL", "deepseek-flash")
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_JSON_BYTES = 42 * 1024 * 1024

try:
    import certifi as _certifi
except ImportError:
    _certifi = None


def create_api_ssl_context():
    """Create a certificate-verifying TLS context using certifi when available."""
    if _certifi is not None:
        return ssl.create_default_context(cafile=_certifi.where())
    return ssl.create_default_context()


CATEGORIES = {"餐饮", "交通", "购物", "账单", "娱乐", "住房", "医疗", "教育", "其他"}
TYPES = {"expense", "income", "refund", "transfer", "unknown"}
REGION_CURRENCIES = {
    "CA": "CAD", "US": "USD", "CN": "CNY", "GB": "GBP", "FR": "EUR", "DE": "EUR",
    "JP": "JPY", "KR": "KRW", "AU": "AUD", "NZ": "NZD", "SG": "SGD", "HK": "HKD",
    "TW": "TWD", "IN": "INR", "MX": "MXN", "BR": "BRL"
}
SYSTEM_PROMPT = """你是 Lumoney Expense Vision Agent。你只负责读取用户上传的收据、发票、订单、银行/信用卡账单和扫描件，并提取已发生的独立交易。
只返回严格 JSON 对象：{"document_type":"receipt|invoice|bank_statement|card_statement|order|transfer_record|other","detected_language":"语言名称或 mixed","transactions":[...]}。不得返回 Markdown、解释或额外字段。transactions 必须是数组。
每笔交易字段必须为 type (expense/income/refund/transfer/unknown), reason (简短描述), amount (正数数字或 null), date (YYYY-MM-DD 或空字符串), merchant (商家/对方/账单描述), category (餐饮/交通/购物/账单/娱乐/住房/医疗/教育/其他), confidence (0到1), needs_review (布尔值), review_reason (字符串)。不要输出 currency/currency_code/币种；币种由用户地区设置指定。
覆盖文档所有页和所有语言，自动识别语言；同一文件混合语言时 detected_language 写 mixed。每个独立且已完成的交易单独输出，不要合并不同交易。
防止重复和误提取：商品行、数量、单价、小计、税额、手续费、折扣、余额、可用余额、期初/期末余额、账单总额、还款建议、最低还款额、总计、分类汇总、页脚合计都不是独立交易，除非它们本身明确对应一笔实际完成的交易。收据通常只提取最终实际支付金额，不要同时提取小计、税、总额。银行/信用卡账单逐行提取交易明细，不要将 opening balance、closing balance、statement balance、payment due 或 category summary 作为交易。
只提取明确已完成/已入账交易。pending/failed/declined/void/未完成标记 unknown 并 needs_review=true。收入用 income，退款用 refund，账户间移动用 transfer，不要当作普通 expense。金额/日期/商户不清晰时置空或低置信度并 needs_review=true。confidence 低于0.75时必须 needs_review=true。不要猜测，不得编造。若没有可确认交易，返回空数组。""";

def currency_for_region(region):
    if not isinstance(region, str) or region not in REGION_CURRENCIES:
        raise ValueError("不支持的地区设置，请在设置中重新选择地区")
    return REGION_CURRENCIES[region]


def validate_transaction(item, currency="CAD"):
    if not isinstance(item, dict):
        raise ValueError("交易项目必须是 JSON 对象")
    required = {"type", "reason", "amount", "date", "merchant", "category", "confidence", "needs_review", "review_reason"}
    if set(item) not in (required, required | {"currency"}):
        raise ValueError("交易项目字段不符合严格 JSON schema")
    if not isinstance(item["needs_review"], bool):
        raise ValueError("needs_review 字段必须是布尔值")
    tx_type = item["type"] if item["type"] in TYPES else "unknown"
    amount = item["amount"]
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount <= 0:
        amount = None
    tx_date = item["date"] if isinstance(item["date"], str) else ""
    if tx_date:
        try:
            date.fromisoformat(tx_date)
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", tx_date):
                raise ValueError()
        except ValueError:
            tx_date = ""
    for name in ("reason", "merchant", "review_reason"):
        if not isinstance(item[name], str) or len(item[name]) > (500 if name == "reason" else 200):
            raise ValueError(name + " 字段无效")
    reason = item["reason"].strip()
    merchant = item["merchant"].strip()
    category = item["category"] if item["category"] in CATEGORIES else "其他"
    review_reason = item["review_reason"].strip()
    confidence_value = item["confidence"]
    confidence = float(confidence_value) if isinstance(confidence_value, (int, float)) and not isinstance(confidence_value, bool) and 0 <= confidence_value <= 1 else 0.0
    needs_review = item["needs_review"]
    reasons = []
    if tx_type != "expense":
        needs_review = True
        reasons.append({"income": "这是收入，不应记入支出", "refund": "这是退款，请确认如何冲减支出", "transfer": "这是账户转账，不应默认计为消费", "unknown": "交易类型或状态无法确认"}.get(tx_type, "交易类型需要确认"))
    if amount is None:
        needs_review = True
        reasons.append("金额缺失或无效")
    if not tx_date:
        needs_review = True
        reasons.append("日期缺失或无效")
    if not reason:
        needs_review = True
        reasons.append("消费原因未能识别")
    if confidence < 0.75:
        needs_review = True
        reasons.append("模型置信度较低")
    review_reason = "; ".join([review_reason] + reasons).strip("; ")
    return {"type": tx_type, "reason": reason, "amount": amount, "currency": currency,
            "date": tx_date, "merchant": merchant, "category": category,
            "confidence": confidence, "needs_review": needs_review, "review_reason": review_reason}





def validate_agent_payload(payload, currency="CAD"):
    if not isinstance(payload, dict) or set(payload) != {"transactions"} or not isinstance(payload["transactions"], list):
        raise ValueError("Agent 返回格式错误：必须只包含 transactions 数组")
    if len(payload["transactions"]) > 100:
        raise ValueError("单份文档交易数量超过安全上限")
    return [validate_transaction(item, currency=currency) for item in payload["transactions"]]

class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, data, extra_headers=None):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Vary", "Cookie")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def read_json(self, max_bytes=MAX_JSON_BYTES):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid Content-Length.")
        if length <= 0 or length > max_bytes:
            raise ValueError("Request body is empty or too large.")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Incomplete request body.")
        try:
            return json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("Request body must be valid JSON.") from None

    def origin_allowed(self):
        origin = self.headers.get("Origin")
        fetch_site = self.headers.get("Sec-Fetch-Site", "")
        if fetch_site == "cross-site":
            return False
        if not origin:
            return True
        parsed = urlparse(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.path not in {"", "/"}:
            return False
        configured = [x.strip().rstrip("/") for x in os.environ.get("APP_ORIGINS", "").split(",") if x.strip()]
        if configured:
            return origin.rstrip("/") in configured
        return parsed.netloc.lower() == self.headers.get("Host", "").lower()

    def raw_session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            return cookie[SESSION_COOKIE].value if SESSION_COOKIE in cookie else ""
        except Exception:
            return ""

    def auth_context(self):
        return auth_service.current_session(self.raw_session_token())

    def require_auth(self, allow_unverified=False):
        context = self.auth_context()
        if not context:
            self.send_json(401, {"error": "Authentication required."})
            return None
        if not context["email_verified"] and not allow_unverified:
            self.send_json(403, {"error": "Verify your email address before accessing financial data."})
            return None
        return context

    def require_csrf(self, context):
        if not self.origin_allowed() or not csrf_valid(context["csrf_token"], self.headers.get("X-CSRF-Token")):
            self.send_json(403, {"error": "Request security check failed. Refresh and try again."})
            return False
        return True

    def session_cookie(self, token, clear=False):
        secure = APP_ENV == "production" or os.getenv("COOKIE_SECURE", "").lower() in {"1", "true", "yes"}
        value = "" if clear else token
        age = 0 if clear else SESSION_TTL_SECONDS
        cookie = f"{SESSION_COOKIE}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}"
        if secure:
            cookie += "; Secure"
        return cookie

    def do_GET(self):
        parsed_request = urlparse(self.path)
        if parsed_request.path == "/api/auth/verify":
            token = parse_qs(parsed_request.query).get("token", [""])[0]
            try:
                verified = auth_service.consume_email_action_token(token, "verify_email")
            except Exception:
                verified = False
            self.send_response(303)
            self.send_header("Location", "/?verified=" + ("1" if verified else "0"))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        if parsed_request.path == "/api/currency/currencies":
            if rate_limited(self.client_address[0] + ":currency-catalogue", limit=30, window=3600):
                return self.send_json(429, {"error":"Currency catalogue rate limit reached."}, {"Retry-After":"3600"})
            try:
                return self.send_json(200, {"currencies":currency_service.available_currencies(),
                                            "provider":currency_service.PROVIDER})
            except RuntimeError as exc:
                return self.send_json(503, {"error":str(exc)})
        if parsed_request.path == "/api/currency/rates":
            if rate_limited(self.client_address[0] + ":currency-rate", limit=60, window=3600):
                return self.send_json(429, {"error":"Exchange-rate lookup limit reached."}, {"Retry-After":"3600"})
            params = parse_qs(parsed_request.query)
            base = params.get("base", ["EUR"])[0].upper()
            quote = params.get("quote", ["USD"])[0].upper()
            day = params.get("date", [None])[0]
            try:
                result = currency_service.convert_amount(1, base, quote, day)
                return self.send_json(200, {"base":base,"quote":quote,**result,"provider":currency_service.PROVIDER})
            except (ValueError, LookupError) as exc:
                return self.send_json(400, {"error":str(exc)})
            except RuntimeError as exc:
                return self.send_json(503, {"error":str(exc)})
        if self.path == "/api/status":
            parsed = urlparse(AI_API_URL)
            configured = bool(AI_API_KEY and AI_MODEL and parsed.scheme == "https" and parsed.netloc)
            return self.send_json(200, {"configured": configured, "provider": "DeepSeek" if parsed.netloc == "api.deepseek.com" else "custom", "model": AI_MODEL if configured else None})
        if self.path == "/api/auth/session":
            context = self.auth_context()
            if not context:
                return self.send_json(200, {"authenticated": False})
            if not context["email_verified"]:
                return self.send_json(200, {"authenticated": False, "email_verification": "pending"})
            return self.send_json(200, {"authenticated": True, "user": {"id": context["user_id"], "email": context["email"], "email_verified": True}, "csrf_token": context["csrf_token"]})
        if self.path == "/api/transactions":
            context = self.require_auth()
            if not context:
                return
            try:
                return self.send_json(200, {"transactions": auth_service.list_transactions(context["user_id"])})
            except Exception:
                return self.send_json(500, {"error": "Unable to load account transactions."})
        if self.path == "/api/settings":
            context = self.require_auth()
            if not context:
                return
            return self.send_json(200, {"settings": auth_service.get_settings(context["user_id"])})
        request_path = urlparse(self.path).path
        path = "/index.html" if request_path == "/" else request_path
        target = (ROOT / path.lstrip("/")).resolve()
        allowed_static = {ROOT / "index.html", ROOT / "app.js", ROOT / "styles.css"}
        if target not in allowed_static or not target.is_file():
            return self.send_error(404)
        content = target.read_bytes()
        kind = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if kind.startswith("text/") or kind == "application/javascript":
            kind += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self):
        if self.path == "/api/currency/convert":
            if not self.origin_allowed():
                return self.send_json(403, {"error":"Request origin is not allowed."})
            if rate_limited(self.client_address[0] + ":currency-convert", limit=60, window=3600):
                return self.send_json(429, {"error":"Currency conversion rate limit reached."}, {"Retry-After":"3600"})
            try:
                body=self.read_json(2*1024*1024)
                if not isinstance(body,dict): raise ValueError("Invalid conversion request.")
                return self.send_json(200,currency_service.convert_transactions(body.get("transactions"),body.get("target")))
            except ValueError as exc:
                return self.send_json(400,{"error":str(exc)})
            except Exception:
                return self.send_json(503,{"error":"Currency conversion is temporarily unavailable."})

        if self.path in {"/api/auth/register", "/api/auth/login"}:
            if not self.origin_allowed():
                return self.send_json(403, {"error": "Request origin is not allowed."})
            key = self.client_address[0] + ":" + self.path
            if rate_limited(key, limit=8, window=900):
                return self.send_json(429, {"error": "Too many attempts. Please wait and try again."}, {"Retry-After": "900"})
            try:
                body = self.read_json(16 * 1024)
                if not isinstance(body, dict):
                    raise ValueError("Invalid request.")
                if self.path.endswith("/register"):
                    user = auth_service.create_user(body.get("email"), body.get("password"))
                    email_status = "not_configured"
                    if email_delivery.is_configured():
                        try:
                            verify_token = auth_service.create_email_action_token(user.id, "verify_email", 86400)
                            email_delivery.send_action_email(user.email, "verify_email", verify_token)
                            email_status = "sent"
                        except Exception:
                            email_status = "delivery_failed"
                    return self.send_json(201, {"authenticated": False, "user": {"id": user.id, "email": user.email, "email_verified": False}, "email_verification": email_status})
                try:
                    user_data = auth_service.authenticate(body.get("email"), body.get("password"))
                except auth_service.EmailVerificationRequired as exc:
                    return self.send_json(403, {"error": str(exc), "code": "email_not_verified"})
                if not user_data:
                    return self.send_json(401, {"error": "Email or password is incorrect."})
                token, csrf = auth_service.issue_session(user_data["id"], self.headers.get("User-Agent", ""))
                return self.send_json(200, {"authenticated": True, "user": user_data, "csrf_token": csrf}, {"Set-Cookie": self.session_cookie(token)})
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except Exception:
                return self.send_json(500, {"error": "Unable to create or access this account."})

        if self.path == "/api/auth/verification/request":
            if not self.origin_allowed():
                return self.send_json(403, {"error": "Request origin is not allowed."})
            key = self.client_address[0] + ":verify-email"
            if rate_limited(key, limit=5, window=3600):
                return self.send_json(429, {"error": "Please wait before requesting another verification email."}, {"Retry-After": "3600"})
            if not email_delivery.is_configured():
                return self.send_json(503,{"error":"Email delivery is not configured. Add SMTP settings and an HTTPS public URL to the server environment."})
            try:
                body=self.read_json(16 * 1024)
                email=body.get("email") if isinstance(body,dict) else None
                user=auth_service.find_user_by_email(email)
                if user and not user["email_verified"]:
                    token=auth_service.create_email_action_token(user["id"],"verify_email",86400)
                    email_delivery.send_action_email(user["email"],"verify_email",token)
            except ValueError as exc:
                return self.send_json(400,{"error":str(exc)})
            except Exception:
                return self.send_json(503,{"error":"Unable to deliver verification email. Check SMTP configuration and try again."})
            return self.send_json(200,{"message":"If the account exists and is not yet verified, a verification email will be sent."})

        if self.path == "/api/auth/password-reset/request":
            if not self.origin_allowed():
                return self.send_json(403, {"error": "Request origin is not allowed."})
            key = self.client_address[0] + ":password-reset"
            if rate_limited(key, limit=5, window=900):
                return self.send_json(200, {"message": "If the account exists and email delivery is configured, a password reset email will be sent."})
            try:
                body = self.read_json(16 * 1024)
                user = auth_service.find_user_by_email(body.get("email") if isinstance(body, dict) else None)
                if user and email_delivery.is_configured():
                    token = auth_service.create_email_action_token(user["id"], "password_reset", 1800)
                    email_delivery.send_action_email(user["email"], "password_reset", token)
            except Exception:
                pass
            return self.send_json(200, {"message": "If the account exists and email delivery is configured, a password reset email will be sent."})

        if self.path == "/api/auth/password-reset/complete":
            if not self.origin_allowed():
                return self.send_json(403, {"error": "Request origin is not allowed."})
            try:
                body = self.read_json(16 * 1024)
                ok = auth_service.consume_email_action_token(body.get("token"), "password_reset", body.get("password")) if isinstance(body, dict) else False
                if not ok:
                    return self.send_json(400, {"error": "Reset link is invalid or expired."}, {"Set-Cookie": self.session_cookie("", clear=True)})
                return self.send_json(200, {"message": "Password updated. Please sign in again."}, {"Set-Cookie": self.session_cookie("", clear=True)})
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except Exception:
                return self.send_json(500, {"error": "Unable to reset password."})

        if self.path == "/api/auth/logout":
            context = self.require_auth(allow_unverified=True)
            if not context or not self.require_csrf(context):
                return
            auth_service.revoke_session(self.raw_session_token())
            return self.send_json(200, {"authenticated": False}, {"Set-Cookie": self.session_cookie("", clear=True)})

        if self.path in {"/api/transactions/import-local", "/api/transactions/sync"}:
            context = self.require_auth()
            if not context or not self.require_csrf(context):
                return
            try:
                body = self.read_json(2 * 1024 * 1024)
                if not isinstance(body, dict):
                    raise ValueError("Invalid transaction import.")
                result = auth_service.upsert_transactions(context["user_id"], body.get("transactions"), source="local")
                return self.send_json(200, result)
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except Exception:
                return self.send_json(500, {"error": "Unable to save account transactions."})

        if self.path == "/api/settings":
            context = self.require_auth()
            if not context or not self.require_csrf(context):
                return
            try:
                body = self.read_json(16 * 1024)
                return self.send_json(200, {"settings": auth_service.update_settings(context["user_id"], body)})
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except Exception:
                return self.send_json(500, {"error": "Unable to update account settings."})

        if self.path != "/api/extract":
            return self.send_json(404, {"error": "Not found"})
        context = self.require_auth()
        if not context or not self.require_csrf(context):
            return
        user_key = context["user_id"] + ":ai-extract"
        ip_key = self.client_address[0] + ":ai-extract"
        if rate_limited(user_key, limit=30, window=3600) or rate_limited(ip_key, limit=20, window=3600):
            return self.send_json(429, {"error": "Recognition rate limit reached. Please try again later."}, {"Retry-After": "3600"})
        parsed = urlparse(AI_API_URL)
        if not (AI_API_KEY and AI_MODEL and parsed.scheme == "https" and parsed.netloc):
            return self.send_json(503, {"error": "DeepSeek Agent 尚未配置。请在服务器环境变量中设置 AI_API_KEY。"})
        try:
            body = self.read_json(45 * 1024 * 1024)
            if not isinstance(body, dict):
                raise DocumentInputError("Invalid document request.")
            if isinstance(body.get("documents"), list):
                inputs = body["documents"]
            elif body.get("image"):
                inputs = [{"filename": body.get("filename", "image"), "data": body["image"]}]
            else:
                raise DocumentInputError("Upload at least one document.")
            documents = validate_document_batch(inputs)
            currency = currency_for_region(body.get("region", "CA"))
            output_documents = []
            all_transactions = []
            for document in documents:
                image_parts, page_count = document_images(document)
                user_content = [{"type": "text", "text": "Read every page of this document. Return all completed, distinct transactions using the exact JSON schema. Identify document type and language. Do not infer currency."}] + image_parts
                payload = {"model": AI_MODEL, "temperature": 0.1, "response_format": {"type": "json_object"},
                           "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user_content}]}
                req = Request(AI_API_URL, data=json.dumps(payload).encode("utf-8"),
                              headers={"Content-Type": "application/json", "Authorization": "Bearer " + AI_API_KEY}, method="POST")
                with urlopen(req, timeout=120, context=create_api_ssl_context()) as response:
                    raw_result = response.read(2 * 1024 * 1024 + 1)
                if len(raw_result) > 2 * 1024 * 1024:
                    raise ValueError("Agent response exceeded the 2 MB safety limit.")
                result = json.loads(raw_result)
                content = result["choices"][0]["message"]["content"]
                if isinstance(content, list):
                    content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
                parsed_result = json.loads(content) if isinstance(content, str) else content
                if not isinstance(parsed_result, dict) or set(parsed_result) - {"document_type", "detected_language", "transactions"}:
                    raise ValueError("Agent returned an unexpected document schema.")
                document_type = parsed_result.get("document_type", "other")
                detected_language = parsed_result.get("detected_language", "unknown")
                if document_type not in {"receipt", "invoice", "bank_statement", "card_statement", "order", "transfer_record", "other"}:
                    raise ValueError("Agent returned an invalid document type.")
                if not isinstance(detected_language, str) or len(detected_language) > 80:
                    raise ValueError("Agent returned an invalid detected language.")
                if not isinstance(parsed_result.get("transactions"), list) or len(parsed_result["transactions"]) > 100:
                    raise ValueError("Agent response must contain a bounded transactions array.")
                transactions = validate_agent_payload({"transactions": parsed_result["transactions"]}, currency=currency)
                start = len(all_transactions)
                for tx in transactions:
                    tx["source_document"] = document["filename"]
                    tx["document_type"] = document_type
                    tx["detected_language"] = detected_language
                all_transactions.extend(transactions)
                output_documents.append({"filename": document["filename"], "mime": document["mime"], "page_count": page_count,
                                         "document_type": document_type,
                                         "detected_language": detected_language,
                                         "transaction_count": len(transactions), "transaction_range": [start, len(all_transactions)]})
            all_transactions = mark_duplicate_candidates(all_transactions)
            return self.send_json(200, {"transactions": all_transactions, "documents": output_documents,
                                        "agent": "Expense Vision Agent", "saved": False})
        except DocumentInputError as exc:
            return self.send_json(400, {"error": str(exc)})
        except HTTPError as exc:
            detail = exc.read(500).decode("utf-8", "replace")
            detail = detail.replace(AI_API_KEY, "[REDACTED]") if AI_API_KEY else detail
            return self.send_json(502, {"error": "DeepSeek API 返回 HTTP " + str(exc.code), "detail": detail})
        except (URLError, TimeoutError) as exc:
            return self.send_json(502, {"error": "无法连接 DeepSeek API：" + str(exc)})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            return self.send_json(502, {"error": "Agent 返回数据无法通过 JSON 验证：" + str(exc)})
        except Exception:
            return self.send_json(502, {"error": "文档识别失败，请稍后重试。"})
    def do_DELETE(self):
        if not self.path.startswith("/api/transactions/"):
            return self.send_json(404, {"error": "Not found"})
        context = self.require_auth()
        if not context or not self.require_csrf(context):
            return
        external_id = unquote(self.path.removeprefix("/api/transactions/"))
        if not external_id or len(external_id) > 128 or "/" in external_id:
            return self.send_json(400, {"error": "Invalid transaction ID."})
        try:
            deleted = auth_service.delete_transaction(context["user_id"], external_id)
            return self.send_json(200, {"deleted": deleted})
        except Exception:
            return self.send_json(500, {"error": "Unable to delete transaction."})

    def log_message(self, fmt, *args):
        # Never log query strings: verification and reset links carry one-time secrets.
        safe_path = urlparse(self.path).path
        print("[%s] %s %s" % (self.log_date_time_string(), self.command, safe_path))


if __name__ == "__main__":
    auth_service.validate_production_config()
    if APP_ENV != "production":
        database.init_development_database()
    print("Lumoney server running at http://%s:%s (%s)" % (HOST, PORT, APP_ENV))
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
