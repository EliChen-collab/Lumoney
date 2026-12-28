"""Account and per-user data services. HTTP concerns stay in server.Handler."""
from __future__ import annotations
import os, re, uuid, secrets, json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
import database
import tax_service
import data_encryption
import pycountry
from database import User, UserSettings, Category, Transaction, AuthSession, LegacyImport, EmailActionToken
from auth_security import hash_password, verify_password, new_session_material, session_expiry, token_digest

class EmailVerificationRequired(ValueError):
    pass

DEFAULT_CATEGORIES = ["餐饮", "交通", "购物", "账单", "娱乐", "住房", "医疗", "教育", "其他"]
CURRENCIES = {item.alpha_3 for item in pycountry.currencies}
def validate_production_config():
    if os.getenv("APP_ENV", "development").lower() != "production":
        return
    url = os.getenv("DATABASE_URL", "")
    secret = os.getenv("SESSION_SECRET", "")
    origins = [x.strip() for x in os.getenv("APP_ORIGINS", "").split(",") if x.strip()]
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError("Production requires PostgreSQL using postgresql+psycopg://")
    if len(secret.encode()) < 32 or secret.startswith("replace-"):
        raise RuntimeError("Production requires SESSION_SECRET with at least 32 bytes.")
    if not origins or any(not x.startswith("https://") for x in origins):
        raise RuntimeError("Production requires exact HTTPS APP_ORIGINS.")
    if os.getenv("COOKIE_SECURE", "true").lower() not in {"1","true","yes"}:
        raise RuntimeError("Production requires Secure session cookies.")
    if not os.getenv("SMTP_HOST") or not os.getenv("SMTP_FROM") or not os.getenv("PUBLIC_APP_URL", "").startswith("https://") or os.getenv("SMTP_STARTTLS", "true").lower() not in {"1","true","yes"}:
        raise RuntimeError("Production requires an HTTPS public URL and configured SMTP delivery for account verification and password recovery.")
    from data_encryption import _key
    _key()

def normalize_email(value):
    if not isinstance(value, str):
        raise ValueError("Enter a valid email address.")
    email = value.strip().lower()
    if len(email) > 320 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError("Enter a valid email address.")
    return email
def create_user(email, password):
    email = normalize_email(email)
    encoded = hash_password(password)
    db = database.db_session()
    try:
        if db.scalar(select(User).where(User.email == email)):
            raise ValueError("An account with these details could not be created.")
        user = User(id=str(uuid.uuid4()), email=email, password_hash=encoded, email_verified=False, is_active=True)
        user.settings = UserSettings(user_id=user.id)
        for name in DEFAULT_CATEGORIES:
            user.categories.append(Category(id=str(uuid.uuid4()), name=name, kind="expense"))
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    except IntegrityError:
        db.rollback()
        raise ValueError("An account with these details could not be created.") from None
    finally:
        db.close()
def authenticate(email, password):
    try:
        email = normalize_email(email)
    except ValueError:
        email = ""
    db = database.db_session()
    try:
        user = db.scalar(select(User).where(User.email == email)) if email else None
        if not user or not user.is_active or not verify_password(user.password_hash, password if isinstance(password,str) else ""):
            return None
        if not user.email_verified:
            raise EmailVerificationRequired("Verify your email address before signing in. Use the resend verification link below.")
        return {"id": user.id, "email": user.email, "email_verified": True}
    finally:
        db.close()
def find_user_by_email(email):
    try:
        email = normalize_email(email)
    except ValueError:
        return None
    db = database.db_session()
    try:
        user = db.scalar(select(User).where(User.email == email))
        return {"id": user.id, "email": user.email, "email_verified": user.email_verified} if user else None
    finally:
        db.close()
def create_email_action_token(user_id, purpose, ttl_seconds):
    if purpose not in {"verify_email", "password_reset"}:
        raise ValueError("Unsupported email action.")
    raw = secrets.token_urlsafe(40)
    db = database.db_session()
    try:
        now = datetime.now(timezone.utc)
        old = db.scalars(select(EmailActionToken).where(EmailActionToken.user_id == user_id, EmailActionToken.purpose == purpose, EmailActionToken.used_at.is_(None))).all()
        for item in old:
            item.used_at = now
        db.add(EmailActionToken(id=str(uuid.uuid4()), user_id=user_id, token_hash=token_digest(raw), purpose=purpose,
                                expires_at=now + timedelta(seconds=ttl_seconds)))
        db.commit()
        return raw
    finally:
        db.close()
def consume_email_action_token(raw_token, purpose, new_password=None):
    if not isinstance(raw_token, str) or not raw_token or len(raw_token) > 256:
        return False
    password_hash = None
    db = database.db_session()
    try:
        now = datetime.now(timezone.utc)
        row = db.scalar(select(EmailActionToken).where(EmailActionToken.token_hash == token_digest(raw_token),
                                                       EmailActionToken.purpose == purpose, EmailActionToken.used_at.is_(None)).with_for_update())
        if not row:
            return False
        expires = row.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= now:
            row.used_at = now
            db.commit()
            return False
        user = db.get(User, row.user_id)
        if not user or not user.is_active:
            return False
        if purpose == "verify_email":
            user.email_verified = True
        elif purpose == "password_reset":
            password_hash = hash_password(new_password)
            user.password_hash = password_hash
            sessions = db.scalars(select(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))).all()
            for session in sessions:
                session.revoked_at = now
        else:
            return False
        row.used_at = now
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
def issue_session(user_id, user_agent=""):
    import hashlib
    token, digest, csrf = new_session_material()
    db = database.db_session()
    try:
        db.add(AuthSession(id=str(uuid.uuid4()), user_id=user_id, token_hash=digest, csrf_token=csrf,
                           expires_at=session_expiry(), user_agent_hash=hashlib.sha256(user_agent.encode()).hexdigest()))
        db.commit()
    finally:
        db.close()
    return token, csrf
def current_session(raw_token):
    if not raw_token:
        return None
    db = database.db_session()
    try:
        row = db.scalar(select(AuthSession).where(AuthSession.token_hash == token_digest(raw_token), AuthSession.revoked_at.is_(None)))
        if not row:
            return None
        expires = row.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            row.revoked_at = datetime.now(timezone.utc)
            db.commit()
            return None
        user = db.get(User, row.user_id)
        if not user or not user.is_active:
            return None
        return {"session_id": row.id, "user_id": user.id, "email": user.email,
                "email_verified": user.email_verified, "csrf_token": row.csrf_token}
    finally:
        db.close()
def revoke_session(raw_token):
    if not raw_token:
        return
    db = database.db_session()
    try:
        row = db.scalar(select(AuthSession).where(AuthSession.token_hash == token_digest(raw_token), AuthSession.revoked_at.is_(None)))
        if row:
            row.revoked_at = datetime.now(timezone.utc)
            db.commit()
    finally:
        db.close()
def transaction_payload(row):
    if row.encrypted_payload:
        payload=data_encryption.decrypt_json(row.encrypted_payload,f"transaction:{row.id}:{row.user_id}")
        return {"id":row.external_id,**payload}
    try:
        tax_details=json.loads(row.tax_details) if row.tax_details else None
    except (TypeError, ValueError):
        tax_details=None
    return {"id": row.external_id, "type": row.kind, "reason": row.description, "amount": float(row.amount),
            "currency": row.currency, "date": row.transaction_date.isoformat(), "merchant": row.merchant,
            "category": row.category, "taxAmount": float(row.tax_amount or 0), "taxDetails": tax_details,
            "status": row.status, "createdAt": row.created_at.isoformat()}
def _validated_transaction(item):
    if not isinstance(item, dict):
        raise ValueError("Every transaction must be an object.")
    external_id = str(item.get("id") or "").strip()
    if not external_id or len(external_id) > 128:
        raise ValueError("A transaction is missing a valid record ID.")
    amount_raw = item.get("amount")
    if isinstance(amount_raw, bool):
        raise ValueError("Transaction amount is invalid.")
    try:
        amount = Decimal(str(amount_raw))
    except (InvalidOperation, ValueError):
        raise ValueError("Transaction amount is invalid.") from None
    if not amount.is_finite() or amount <= 0 or amount > Decimal("999999999999"):
        raise ValueError("Transaction amount is outside the supported range.")
    currency = str(item.get("currency") or "").upper()
    if currency not in CURRENCIES:
        raise ValueError("Transaction currency is not supported.")
    raw_date = str(item.get("date") or "")
    try:
        tx_date = date.fromisoformat(raw_date)
    except ValueError:
        raise ValueError("Transaction date must use YYYY-MM-DD.") from None
    if tx_date.isoformat() != raw_date:
        raise ValueError("Transaction date must use YYYY-MM-DD.")
    description = str(item.get("reason") or item.get("description") or item.get("merchant") or "").strip()
    merchant = str(item.get("merchant") or "").strip()
    category = str(item.get("category") or "Other").strip()[:80]
    kind = str(item.get("type") or "expense")
    if kind not in {"expense","income","refund","transfer","unknown"}:
        kind = "unknown"
    status = str(item.get("status") or "confirmed")
    if status not in {"confirmed","pending"}:
        status = "pending"
    if not description or len(description) > 500 or len(merchant) > 200:
        raise ValueError("Transaction description or merchant is invalid.")
    tax_amount=Decimal("0")
    tax_details=item.get("taxDetails")
    tax_json=None
    if tax_details is not None:
        if not isinstance(tax_details,dict) or set(tax_details)!={"mode","components","subtotal","tax","total","effective_rate"}:
            raise ValueError("Transaction tax details are invalid.")
        calculation=tax_service.calculate_sales_tax(
            tax_details.get("total") if tax_details.get("mode")=="inclusive" else tax_details.get("subtotal"),
            tax_details.get("components"), tax_details.get("mode"))
        if abs(Decimal(str(calculation["total"]))-amount)>Decimal("0.011"):
            raise ValueError("Transaction total does not match its tax calculation.")
        try:
            supplied_tax=Decimal(str(tax_details.get("tax")))
            supplied_amount=Decimal(str(item.get("taxAmount"))) if item.get("taxAmount") not in (None,"") else None
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("Transaction tax amount is invalid.") from None
        if not supplied_tax.is_finite() or abs(Decimal(str(calculation["tax"]))-supplied_tax)>Decimal("0.011"):
            raise ValueError("Transaction tax amount does not match its tax calculation.")
        tax_amount=Decimal(str(calculation["tax"]))
        if supplied_amount is not None and (not supplied_amount.is_finite() or abs(supplied_amount-tax_amount)>Decimal("0.011")):
            raise ValueError("Transaction tax amount does not match its tax details.")
        tax_json=json.dumps(calculation,ensure_ascii=False,separators=(",",":"))
    elif item.get("taxAmount") not in (None,0,0.0,"0",""):
        raise ValueError("A tax amount requires validated tax details.")
    return {"external_id":external_id,"kind":kind,"description":description,"merchant":merchant,
            "amount":amount,"currency":currency,"transaction_date":tx_date,"category":category,
            "tax_amount":tax_amount,"tax_details":tax_json,"status":status,"source":"local_import"}
def upsert_transactions(user_id, items, source="local"):
    if not isinstance(items,list) or len(items)>5000:
        raise ValueError("Transactions must be a list containing at most 5,000 records.")
    clean = [_validated_transaction(item) for item in items]
    identifiers = [item["external_id"] for item in clean]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("The import contains duplicate transaction IDs.")
    db = database.db_session()
    inserted = updated = 0
    try:
        for item in clean:
            if source == "local":
                marker = db.scalar(select(LegacyImport).where(LegacyImport.user_id == user_id, LegacyImport.source == "local", LegacyImport.source_record_id == item["external_id"]))
                if not marker:
                    db.add(LegacyImport(id=str(uuid.uuid4()), user_id=user_id, source="local", source_record_id=item["external_id"]))

            row = db.scalar(select(Transaction).where(Transaction.user_id==user_id, Transaction.external_id==item["external_id"]))
            row_id=row.id if row else str(uuid.uuid4())
            private={"type":item["kind"],"reason":item["description"],"merchant":item["merchant"],"amount":float(item["amount"]),"currency":item["currency"],"date":item["transaction_date"].isoformat(),"category":item["category"],"taxAmount":float(item["tax_amount"]),"taxDetails":json.loads(item["tax_details"]) if item["tax_details"] else None,"status":item["status"],"createdAt":row.created_at.isoformat() if row else datetime.now(timezone.utc).isoformat()}
            stored={"kind":"encrypted","description":"[encrypted]","merchant":"","amount":Decimal("0"),"currency":"XXX","transaction_date":date(1970,1,1),"category":"Encrypted","tax_amount":Decimal("0"),"tax_details":None,"status":"encrypted","source":item["source"],"encrypted_payload":data_encryption.encrypt_json(private,f"transaction:{row_id}:{user_id}")}
            if row:
                for key,value in stored.items(): setattr(row,key,value)
                updated += 1
            else:
                db.add(Transaction(id=row_id,user_id=user_id,external_id=item["external_id"],**stored))
                inserted += 1
        db.commit()
        return {"inserted":inserted,"updated":updated,"total":len(clean)}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
def list_transactions(user_id):
    db=database.db_session()
    try:
        rows=db.scalars(select(Transaction).where(Transaction.user_id==user_id).order_by(Transaction.created_at.desc())).all()
        payloads=[transaction_payload(x) for x in rows]
        return sorted(payloads,key=lambda x:(x.get("date", ""),x.get("createdAt", "")),reverse=True)
    finally:
        db.close()
def delete_transaction(user_id, external_id):
    db=database.db_session()
    try:
        row=db.scalar(select(Transaction).where(Transaction.user_id==user_id, Transaction.external_id==external_id))
        if not row:
            return False
        db.delete(row); db.commit(); return True
    finally:
        db.close()

def get_settings(user_id):
    db=database.db_session()
    try:
        row=db.get(UserSettings,user_id)
        if not row:
            return {"language":"en","region":"CA","currency":"CAD","date_format":"YYYY-MM-DD","number_format":"1,234.56","timezone":"America/Vancouver","theme":"system","tax_profile":{},"budgets":[]}
        result={k:getattr(row,k) for k in ("language","region","currency","date_format","number_format","timezone","theme")}
        try:
            result["tax_profile"]=data_encryption.decrypt_json(row.encrypted_tax_profile,f"settings:{user_id}:tax_profile") if row.encrypted_tax_profile else json.loads(row.tax_profile or "{}")
        except (TypeError,ValueError): result["tax_profile"]={}
        try:
            result["budgets"]=data_encryption.decrypt_json(row.encrypted_budgets,f"settings:{user_id}:budgets") if row.encrypted_budgets else []
        except (TypeError,ValueError): result["budgets"]=[]
        return result
    finally:
        db.close()
def update_settings(user_id, payload):
    if not isinstance(payload,dict):
        raise ValueError("Settings must be an object.")
    allowed={"language","region","currency","date_format","number_format","timezone","theme","tax_profile","budgets"}
    if set(payload)-allowed:
        raise ValueError("Unsupported settings field.")
    limits={"language":16,"region":2,"currency":3,"date_format":24,"number_format":24,"timezone":64,"theme":16,"tax_profile":8192,"budgets":16384}
    values={}
    for key,value in payload.items():
        if key=="tax_profile":
            if not isinstance(value,str) or len(value)>limits[key]:
                raise ValueError("Invalid setting: "+key)
            try:
                profile=json.loads(value)
                if not isinstance(profile,dict) or set(profile)-{"province","components","income_rate","annual_income","deductions","city"}:
                    raise ValueError()
                tax_service.normalize_components(profile.get("components",[]))
                if not isinstance(profile.get("province"),str) or len(profile.get("province"))>16:
                    raise ValueError()
                rate=profile.get("income_rate",20)
                if isinstance(rate,bool) or not 0<=float(rate)<=60: raise ValueError()
            except (ValueError,TypeError,KeyError):
                raise ValueError("Tax profile is invalid.") from None
            values[key]=value
            continue
        if key=="budgets":
            if not isinstance(value,str) or len(value)>limits[key]: raise ValueError("Invalid setting: budgets")
            try:
                budgets=json.loads(value)
                if not isinstance(budgets,list) or len(budgets)>100: raise ValueError()
                seen=set()
                for budget in budgets:
                    if not isinstance(budget,dict) or set(budget)!={"id","category","limit","currency"}: raise ValueError()
                    bid=budget["id"]; category=budget["category"]; currency=str(budget["currency"]).upper()
                    amount=Decimal(str(budget["limit"]))
                    if not isinstance(bid,str) or not bid or len(bid)>128 or bid in seen: raise ValueError()
                    if not isinstance(category,str) or not category.strip() or len(category)>80: raise ValueError()
                    if currency not in CURRENCIES or not amount.is_finite() or amount<=0 or amount>Decimal("999999999999"): raise ValueError()
                    seen.add(bid)
            except (ValueError,TypeError,InvalidOperation):
                raise ValueError("Budget data is invalid.") from None
            values[key]=value
            continue
        if not isinstance(value,str) or not value or len(value)>limits[key]:
            raise ValueError("Invalid setting: "+key)
        values[key]=value
    if "currency" in values and values["currency"].upper() not in CURRENCIES:
        raise ValueError("Unsupported currency.")
    if "theme" in values and values["theme"] not in {"light","dark","system"}:
        raise ValueError("Unsupported theme.")
    db=database.db_session()
    try:
        row=db.get(UserSettings,user_id)
        if not row:
            row=UserSettings(user_id=user_id); db.add(row)
        for key,value in values.items():
            if key=="tax_profile":
                row.encrypted_tax_profile=data_encryption.encrypt_json(json.loads(value),f"settings:{user_id}:tax_profile")
                row.tax_profile="{}"
            elif key=="budgets":
                row.encrypted_budgets=data_encryption.encrypt_json(json.loads(value),f"settings:{user_id}:budgets")
            else:
                setattr(row,key,value.upper() if key in {"currency","region"} else value)
        db.commit()
        return get_settings(user_id)
    except Exception:
        db.rollback(); raise
    finally:
        db.close()
