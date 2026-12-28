import json, sys, tempfile, threading, unittest
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen
from http.server import ThreadingHTTPServer
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import database, server, auth_security
from unittest.mock import patch

class AuthenticationApiTests(unittest.TestCase):
    def setUp(self):
        with auth_security._rate_lock:
            auth_security._rate_buckets.clear()
        self.tmp=tempfile.TemporaryDirectory()
        database.configure_database("sqlite:///"+str(Path(self.tmp.name)/"api.db"), create_schema=True)
        self.httpd=ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
        self.base="http://127.0.0.1:%d"%self.httpd.server_address[1]
        self.thread=threading.Thread(target=self.httpd.serve_forever,daemon=True); self.thread.start()
        self.a=build_opener(HTTPCookieProcessor(CookieJar()))
        self.b=build_opener(HTTPCookieProcessor(CookieJar()))
    def tearDown(self):
        self.httpd.shutdown(); self.httpd.server_close(); database.engine.dispose(); self.tmp.cleanup()
    def call(self,opener,path,method="GET",data=None,csrf=None,expect=200):
        headers={}
        if data is not None:
            headers["Content-Type"]="application/json"
            headers["Origin"]=self.base
        if csrf: headers["X-CSRF-Token"]=csrf
        req=Request(self.base+path,data=json.dumps(data).encode() if data is not None else None,headers=headers,method=method)
        try:
            response=opener.open(req)
            status=response.status; payload=json.loads(response.read())
        except HTTPError as exc:
            status=exc.code; payload=json.loads(exc.read())
        self.assertEqual(status,expect,payload)
        return payload
    def register(self,opener,email):
        created=self.call(opener,"/api/auth/register","POST",{"email":email,"password":"a secure password phrase"},expect=201)
        self.assertFalse(created["authenticated"])
        db=database.db_session()
        try:
            user=db.query(database.User).filter_by(email=email).one()
            user.email_verified=True
            db.commit()
        finally: db.close()
        return self.call(opener,"/api/auth/login","POST",{"email":email,"password":"a secure password phrase"})
    def test_protected_api_and_csrf(self):
        self.call(self.a,"/api/transactions",expect=401)
        state=self.register(self.a,"one@example.com")
        self.assertTrue(state["authenticated"])
        self.call(self.a,"/api/transactions/sync","POST",{"transactions":[]},expect=403)
        self.call(self.a,"/api/transactions/sync","POST",{"transactions":[]},csrf=state["csrf_token"])
        session=self.call(self.a,"/api/auth/session")
        self.assertTrue(session["authenticated"])
    def test_currency_read_only_endpoints(self):
        with patch.object(server.currency_service, "convert_transactions", return_value={"display_currency":"CAD","conversions":[]}):
            result=self.call(self.a,"/api/currency/convert","POST",{"target":"CAD","transactions":[]})
        self.assertEqual(result["display_currency"],"CAD")
        with patch.object(server.currency_service, "convert_amount", return_value={"amount":1.35,"rate":1.35,"rate_date":"2026-12-24","provider":"test"}):
            rate=self.call(self.a,"/api/currency/rates?base=USD&quote=CAD")
        self.assertEqual(rate["rate"],1.35)
        with patch.object(server.currency_service, "available_currencies", return_value=[{"code":"CAD","name":"Canadian Dollar","symbol":"$"}]):
            catalogue=self.call(self.a,"/api/currency/currencies")
        self.assertEqual(catalogue["currencies"][0]["code"],"CAD")

    def test_manual_income_and_refund_types_round_trip(self):
        state=self.register(self.a,"manual-types@example.com")
        records=[
            {"id":"salary-1","type":"income","reason":"Salary","amount":2500,"currency":"CAD","date":"2026-12-01","merchant":"Employer","category":"其他","status":"confirmed"},
            {"id":"refund-1","type":"refund","reason":"Returned item","amount":25,"currency":"CAD","date":"2026-12-02","merchant":"Store","category":"购物","status":"confirmed"},
        ]
        self.call(self.a,"/api/transactions/sync","POST",{"transactions":records},csrf=state["csrf_token"])
        remote=self.call(self.a,"/api/transactions")["transactions"]
        by_id={x["id"]:x for x in remote}
        self.assertEqual(by_id["salary-1"]["type"],"income")
        self.assertEqual(by_id["refund-1"]["type"],"refund")
        self.assertEqual(by_id["salary-1"]["amount"],2500.0)

    def test_tax_profile_settings_are_validated_and_persisted(self):
        state=self.register(self.a,"tax-profile@example.com")
        profile={"province":"BC","components":[{"name":"GST","rate":5},{"name":"PST","rate":7}],"income_rate":24}
        saved=self.call(self.a,"/api/settings","POST",{"tax_profile":json.dumps(profile)},csrf=state["csrf_token"])
        self.assertEqual(saved["settings"]["tax_profile"]["income_rate"],24)
        self.assertEqual(saved["settings"]["tax_profile"]["components"][1]["rate"],7)
        db=database.db_session(); stored=db.get(database.UserSettings,server.auth_service.find_user_by_email("tax-profile@example.com")["id"]); self.assertEqual(stored.tax_profile,"{}"); self.assertTrue(stored.encrypted_tax_profile); db.close()
        self.call(self.a,"/api/settings","POST",{"tax_profile":json.dumps({"province":"BC","components":[{"name":"GST","rate":105}],"income_rate":24})},csrf=state["csrf_token"],expect=400)

    def test_budgets_are_encrypted_in_account_settings(self):
        state=self.register(self.a,"budget-encryption@example.com")
        budgets=[{"id":"budget-food","category":"Food","limit":500,"currency":"CAD"}]
        saved=self.call(self.a,"/api/settings","POST",{"budgets":json.dumps(budgets)},csrf=state["csrf_token"])
        self.assertEqual(saved["settings"]["budgets"],budgets)
        db=database.db_session(); row=db.get(database.UserSettings,server.auth_service.find_user_by_email("budget-encryption@example.com")["id"])
        self.assertTrue(row.encrypted_budgets); self.assertNotIn("Food",row.encrypted_budgets); db.close()
        self.call(self.a,"/api/settings","POST",{"budgets":json.dumps([{"id":"x","category":"Food","limit":-1,"currency":"CAD"}])},csrf=state["csrf_token"],expect=400)
    def test_transaction_sales_tax_details_round_trip(self):
        state=self.register(self.a,"tax-details@example.com")
        details={"mode":"exclusive","components":[{"name":"GST","rate":5.0},{"name":"PST","rate":7.0}],
                 "subtotal":100.0,"tax":12.0,"total":112.0,"effective_rate":12.0}
        record={"id":"taxed-purchase","type":"expense","reason":"Taxed purchase","amount":112,
                "currency":"CAD","date":"2026-12-26","merchant":"Store","category":"购物",
                "taxAmount":12,"taxDetails":details,"status":"confirmed"}
        self.call(self.a,"/api/transactions/sync","POST",{"transactions":[record]},csrf=state["csrf_token"])
        saved=self.call(self.a,"/api/transactions")["transactions"][0]
        self.assertEqual(saved["taxAmount"],12.0)
        self.assertEqual(saved["taxDetails"]["components"][0]["name"],"GST")
        record["taxAmount"]=99
        self.call(self.a,"/api/transactions/sync","POST",{"transactions":[record]},csrf=state["csrf_token"],expect=400)
        record["taxAmount"]=12
        record["taxDetails"]["tax"]=99
        self.call(self.a,"/api/transactions/sync","POST",{"transactions":[record]},csrf=state["csrf_token"],expect=400)

    def test_extract_requires_authentication_and_csrf(self):
        self.call(self.a, "/api/extract", "POST", {"documents": []}, expect=401)
        state = self.register(self.a, "scanner-auth@example.com")
        self.call(self.a, "/api/extract", "POST", {"documents": []}, expect=403)

    def test_cross_account_isolation_and_delete_scope(self):
        a=self.register(self.a,"one@example.com")
        self.register(self.b,"two@example.com")
        item={"id":"legacy-1","reason":"Lunch","amount":12.5,"currency":"CAD","date":"2026-12-26","merchant":"Cafe","category":"Food"}
        self.call(self.a,"/api/transactions/import-local","POST",{"transactions":[item]},csrf=a["csrf_token"])
        self.assertEqual(len(self.call(self.a,"/api/transactions")["transactions"]),1)
        self.assertEqual(self.call(self.b,"/api/transactions")["transactions"],[])
        deleted=self.call(self.b,"/api/transactions/legacy-1","DELETE",{},csrf=self.call(self.b,"/api/auth/session")["csrf_token"])
        self.assertFalse(deleted["deleted"])
        self.assertEqual(len(self.call(self.a,"/api/transactions")["transactions"]),1)
    def test_logout_revokes_session(self):
        state=self.register(self.a,"one@example.com")
        self.call(self.a,"/api/auth/logout","POST",{},csrf=state["csrf_token"])
        self.call(self.a,"/api/transactions",expect=401)

    def test_password_reset_api_revokes_session_and_allows_new_login(self):
        state=self.register(self.a,"reset-api@example.com")
        user=server.auth_service.find_user_by_email("reset-api@example.com")
        token=server.auth_service.create_email_action_token(user["id"],"password_reset",3600)
        result=self.call(self.a,"/api/auth/password-reset/complete","POST",{"token":token,"password":"a completely different secure password"})
        self.assertIn("updated",result["message"].lower())
        self.call(self.a,"/api/transactions",expect=401)
        login=self.call(self.a,"/api/auth/login","POST",{"email":"reset-api@example.com","password":"a completely different secure password"})
        self.assertTrue(login["authenticated"])
    def test_password_reset_request_does_not_disclose_account_existence(self):
        unknown=self.call(self.a,"/api/auth/password-reset/request","POST",{"email":"missing@example.com"})
        self.register(self.a,"exists@example.com")
        known=self.call(self.a,"/api/auth/password-reset/request","POST",{"email":"exists@example.com"})
        self.assertEqual(unknown,known)
    def test_email_verification_is_required_before_login_in_all_environments(self):
        created=self.call(self.a,"/api/auth/register","POST",{"email":"verify-api@example.com","password":"a secure password phrase"},expect=201)
        self.assertFalse(created["authenticated"])
        self.call(self.a,"/api/auth/login","POST",{"email":"verify-api@example.com","password":"a secure password phrase"},expect=403)
        self.call(self.a,"/api/transactions",expect=401)
        user=server.auth_service.find_user_by_email("verify-api@example.com")
        token=server.auth_service.create_email_action_token(user["id"],"verify_email",3600)
        response=self.a.open(self.base+"/api/auth/verify?token="+token)
        self.assertTrue(response.geturl().endswith("?verified=1"))
        self.assertTrue(server.auth_service.find_user_by_email("verify-api@example.com")["email_verified"])
        login=self.call(self.a,"/api/auth/login","POST",{"email":"verify-api@example.com","password":"a secure password phrase"})
        self.assertTrue(login["authenticated"])
        self.call(self.a,"/api/transactions")
    def test_email_delivery_requires_tls_and_only_allows_http_loopback_in_development(self):
        env={"SMTP_HOST":"smtp.example.com","SMTP_FROM":"noreply@example.com","SMTP_STARTTLS":"true","PUBLIC_APP_URL":"http://127.0.0.1:4317","APP_ENV":"development"}
        with patch.dict("os.environ",env,clear=False): self.assertTrue(server.email_delivery.is_configured())
        env["APP_ENV"]="production"
        with patch.dict("os.environ",env,clear=False): self.assertFalse(server.email_delivery.is_configured())
        env["PUBLIC_APP_URL"]="https://lumoney.example"
        with patch.dict("os.environ",env,clear=False): self.assertTrue(server.email_delivery.is_configured())
    def test_verification_resend_does_not_disclose_account_existence(self):
        with patch.object(server.email_delivery,"is_configured",return_value=True), patch.object(server.email_delivery,"send_action_email"):
            unknown=self.call(self.a,"/api/auth/verification/request","POST",{"email":"missing@example.com"})
            self.call(self.a,"/api/auth/register","POST",{"email":"verify-resend@example.com","password":"a secure password phrase"},expect=201)
            known=self.call(self.a,"/api/auth/verification/request","POST",{"email":"verify-resend@example.com"})
        self.assertEqual(unknown,known)
    def test_server_never_serves_environment_or_python_source_files(self):
        for path in ("/.env","/.env.example","/server.py","/database.py","/alembic.ini","/requirements.txt"):
            with self.subTest(path=path):
                try:
                    self.a.open(self.base+path)
                    self.fail("Sensitive project file was served: "+path)
                except HTTPError as exc:
                    self.assertEqual(exc.code,404)
if __name__ == "__main__": unittest.main()
