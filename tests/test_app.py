"""Automated unit and HTTP integration tests for FinAI."""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ai_service
import auth as auth_mod
import config as cfg_mod
import server as srv_mod
import storage as st_mod


class TestConfigAndAI(unittest.TestCase):
    def test_config_save_and_keep_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            saved = cfg_mod.save_config(
                {"ai_provider": "gemini", "gemini_api_key": "AIzaSecret12345678"},
                config_path=p,
            )
            self.assertEqual(saved["gemini_api_key"], "AIzaSecret12345678")

            pub = cfg_mod.get_public_config(saved)
            self.assertTrue(pub["gemini_api_key_set"])
            self.assertEqual(pub["gemini_api_key"], "")
            self.assertEqual(pub["gemini_api_key_masked"], "AIza...5678")

            # Updating model with __KEEP__ preserves original API key
            saved2 = cfg_mod.save_config(
                {"gemini_model": "gemini-4-argon", "gemini_api_key": "__KEEP__"},
                config_path=p,
            )
            self.assertEqual(saved2["gemini_api_key"], "AIzaSecret12345678")
            self.assertEqual(saved2["gemini_model"], "gemini-4-argon")

            # Deprecated 2.0/2.5 model auto-upgrades to gemini-4-hydrogen on load
            cfg_mod.save_config({"gemini_model": "gemini-2.0-flash"}, config_path=p)
            reloaded = cfg_mod.load_config(config_path=p)
            self.assertEqual(reloaded["gemini_model"], "gemini-4-hydrogen")

    def test_extract_json_and_sanitize(self) -> None:
        raw = """```json
        {
          "transcript": "Ăn phở 55k và nhận thưởng 2 triệu",
          "summary": "2 giao dịch",
          "transactions": [
            {"date": "2026-11-28", "type": "expense", "amount": "55000", "category": "Ăn uống", "description": "Phở bò"},
            {"date": "invalid-date", "type": "income", "amount": 2000000, "category": "Thưởng", "description": "Thưởng nóng"}
          ]
        }
        ```"""
        parsed = ai_service.extract_json_object(raw)
        clean = ai_service.sanitize_ai_result(parsed, source="voice", provider="gemini:gemini-4-hydrogen", today_str="2026-11-28")
        self.assertEqual(len(clean["transactions"]), 2)
        self.assertEqual(clean["transactions"][0]["amount"], 55000.0)
        self.assertEqual(clean["transactions"][1]["category"], "Thưởng & Hoa hồng")
        self.assertEqual(clean["transactions"][1]["date"], "2026-11-28")

    @mock.patch("ai_service._http_json")
    def test_gemini_multimodal_payloads(self, mock_http: mock.MagicMock) -> None:
        mock_http.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "transcript": "Hóa đơn cafe 49k",
                                        "summary": "1 khoản ăn uống",
                                        "transactions": [
                                            {
                                                "date": "2026-11-28",
                                                "type": "expense",
                                                "amount": 49000,
                                                "category": "Ăn uống",
                                                "description": "Cafe sữa",
                                                "merchant": "Highlands",
                                            }
                                        ],
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }
        c = {"ai_provider": "gemini", "gemini_api_key": "test-key", "gemini_model": "gemini-4-hydrogen"}
        b64 = base64.b64encode(b"fake-bytes").decode("ascii")

        for mode, mime in [("text", ""), ("image", "image/jpeg"), ("voice", "audio/webm;codecs=opus")]:
            res = ai_service.parse_expense_with_ai(
                c,
                input_type=mode,
                text="Cafe 49k",
                media_base64=f"data:{mime};base64,{b64}" if mime else "",
                media_mime=mime,
            )
            self.assertEqual(res["transactions"][0]["amount"], 49000.0)
            self.assertEqual(res["source"], mode)

    @mock.patch("ai_service._http_json")
    @mock.patch("ai_service._transcribe_openai_whisper")
    def test_openai_voice_pipeline(self, mock_whisper: mock.MagicMock, mock_http: mock.MagicMock) -> None:
        mock_whisper.return_value = "Đổ xăng 100k ở Petrolimex"
        mock_http.return_value = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "summary": "1 khoản di chuyển",
                                "transactions": [
                                    {
                                        "date": "2026-11-28",
                                        "type": "expense",
                                        "amount": 100000,
                                        "category": "Di chuyển",
                                        "description": "Đổ xăng",
                                        "merchant": "Petrolimex",
                                    }
                                ],
                            }
                        )
                    }
                }
            ]
        }
        c = {"ai_provider": "openai", "openai_api_key": "sk-test", "openai_model": "gpt-4o-mini"}
        b64 = base64.b64encode(b"fake-audio").decode("ascii")
        res = ai_service.parse_expense_with_ai(c, input_type="voice", media_base64=b64, media_mime="audio/webm")
        self.assertEqual(res["transcript"], "Đổ xăng 100k ở Petrolimex")
        self.assertEqual(res["transactions"][0]["category"], "Di chuyển")


class TestHTTPServerIntegration(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["FINAI_QUIET"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory()
        tmp = Path(self.tmpdir.name)

        class TestHandler(srv_mod.FinanceRequestHandler):
            config_path = tmp / "config.json"
            sqlite_path = tmp / "finance.db"

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmpdir.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, cookie: str = ""):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def test_full_end_to_end_api_and_static(self) -> None:
        # Static HTML/JS/CSS served
        status, html, _ = self._req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"FinAI", html)

        # HEAD health check returns 200 (for Render & UptimeRobot keep-alive)
        status, _, _ = self._req("HEAD", "/api/health")
        self.assertEqual(status, 200)

        # Single-call bootstrap endpoint
        status, raw, _ = self._req("GET", "/api/bootstrap?month=2026-12")
        self.assertEqual(status, 200)
        boot = json.loads(raw)
        self.assertIn("config", boot)
        self.assertIn("categories", boot)
        self.assertIn("dashboard", boot)

        # Google Sheets UTC+7 Date-shifted month parses back to exact Vietnam month
        self.assertEqual(st_mod._parse_date_or_month("2026-11-30T17:00:00.000Z", want_month=True), "2026-12")
        self.assertEqual(st_mod._parse_date_or_month("'2026-12-02", want_month=False), "2026-12-02")

        # Empty cloud URL gracefully falls back to SQLite unless strict=True
        fb = st_mod.get_storage({"storage_provider": "google_sheets", "google_sheets_url": ""})
        self.assertEqual(fb.provider_name, "sqlite")

        # Integrations endpoint
        status, raw, _ = self._req("GET", "/api/integrations")
        self.assertEqual(status, 200)
        integ = json.loads(raw)
        self.assertIn("doPost", integ["google_apps_script"])
        self.assertIn("CREATE TABLE", integ["supabase_schema"])

        # Seed demo data & inspect dashboard + budget alerts
        status, raw, _ = self._req("POST", "/api/demo/seed", {"month": "2026-11"})
        self.assertEqual(status, 200)

        status, raw, _ = self._req("GET", "/api/dashboard?month=2026-11")
        dash = json.loads(raw)
        self.assertGreater(dash["summary"]["total_income"], 0)
        self.assertGreater(dash["summary"]["total_expense"], 0)
        self.assertGreaterEqual(len(dash["alerts"]), 2)  # Ăn uống exceeded + Mua sắm warning
        self.assertEqual(len(dash["monthly_series"]), 6)

        # Create, Update, Delete transaction
        status, raw, _ = self._req(
            "POST",
            "/api/transactions",
            {
                "date": "2026-11-28",
                "type": "expense",
                "amount": 75000,
                "category": "Ăn uống",
                "description": "Cơm tấm sườn bì",
                "source": "text",
            },
        )
        self.assertEqual(status, 201)
        tx_id = json.loads(raw)["transactions"][0]["id"]

        status, raw, _ = self._req("PUT", f"/api/transactions/{tx_id}", {"amount": 85000})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["transaction"]["amount"], 85000.0)

        # Copy previous month budgets to next month
        status, raw, _ = self._req("POST", "/api/budgets/copy-prev", {"month": "2026-12"})
        self.assertEqual(status, 200)
        self.assertGreater(json.loads(raw)["copied"], 0)

        # Export CSV
        status, csv_bytes, headers = self._req("GET", "/api/export/csv?month=2026-11")
        self.assertEqual(status, 200)
        self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertIn("Cơm tấm sườn bì".encode("utf-8"), csv_bytes)

        # Delete transaction
        status, raw, _ = self._req("DELETE", f"/api/transactions/{tx_id}")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["deleted"])

    def test_pin_lock_auth_and_rate_limit(self) -> None:
        auth_mod.reset_rate_limits()
        old_env_pin = os.environ.pop("FINAI_PIN", None)
        try:
            # Initially unlocked & PIN disabled
            status, raw, _ = self._req("GET", "/api/auth/status")
            self.assertEqual(status, 200)
            st = json.loads(raw)
            self.assertFalse(st["pin_enabled"])
            self.assertTrue(st["unlocked"])

            # Enable 6-digit PIN
            status, raw, headers = self._req(
                "POST",
                "/api/auth/pin",
                {"action": "set", "new_pin": "258099"},
            )
            self.assertEqual(status, 200)
            cookie_hdr = headers.get("Set-Cookie", "")
            self.assertIn("finai_session=", cookie_hdr)
            session_cookie = cookie_hdr.split(";")[0]

            # Without cookie, protected API must return 401 locked
            status, raw, _ = self._req("GET", "/api/transactions")
            self.assertEqual(status, 401)
            self.assertTrue(json.loads(raw).get("locked"))

            # Health & static PWA manifest remain accessible while locked
            status, _, _ = self._req("GET", "/api/health")
            self.assertEqual(status, 200)
            status, mraw, _ = self._req("GET", "/manifest.json")
            self.assertEqual(status, 200)
            self.assertIn(b"FinAI", mraw)

            # With session cookie, protected API works
            status, _, _ = self._req("GET", "/api/transactions", cookie=session_cookie)
            self.assertEqual(status, 200)

            # Wrong PIN fails and triggers lockout on 5th attempt
            for i in range(4):
                status, _, _ = self._req("POST", "/api/auth/unlock", {"pin": "000000"})
                self.assertEqual(status, 401)
            status, _, _ = self._req("POST", "/api/auth/unlock", {"pin": "000000"})
            self.assertEqual(status, 401)
            status, _, _ = self._req("POST", "/api/auth/unlock", {"pin": "258099"})
            self.assertEqual(status, 429)

            # Reset rate limit -> correct PIN unlocks and issues valid cookie
            auth_mod.reset_rate_limits()
            status, raw, headers = self._req("POST", "/api/auth/unlock", {"pin": "258099"})
            self.assertEqual(status, 200)
            new_cookie = headers.get("Set-Cookie", "").split(";")[0]
            status, _, _ = self._req("GET", "/api/dashboard?month=2026-11", cookie=new_cookie)
            self.assertEqual(status, 200)

            # Disable PIN requires current PIN
            status, _, _ = self._req(
                "POST",
                "/api/auth/pin",
                {"action": "disable", "current_pin": "111111"},
                cookie=new_cookie,
            )
            self.assertEqual(status, 400)
            status, _, _ = self._req(
                "POST",
                "/api/auth/pin",
                {"action": "disable", "current_pin": "258099"},
                cookie=new_cookie,
            )
            self.assertEqual(status, 200)

            # Unlocked again without cookie
            status, _, _ = self._req("GET", "/api/transactions")
            self.assertEqual(status, 200)
        finally:
            if old_env_pin is not None:
                os.environ["FINAI_PIN"] = old_env_pin

    def test_webauthn_biometric_register_and_unlock(self) -> None:
        import hashlib
        import struct

        auth_mod.reset_rate_limits()
        old_env_pin = os.environ.pop("FINAI_PIN", None)
        try:
            # 1. Enable PIN first
            status, _, headers = self._req("POST", "/api/auth/pin", {"action": "set", "new_pin": "135790"})
            self.assertEqual(status, 200)
            session_cookie = headers.get("Set-Cookie", "").split(";")[0]

            # 2. Build a real NIST P-256 keypair for testing
            priv_d = 0x123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF
            pub_pt = auth_mod._p256_mul(priv_d, (auth_mod._P256_GX, auth_mod._P256_GY))
            assert pub_pt is not None
            pub_x, pub_y = pub_pt
            # Minimal DER SPKI ending with 0x04 || x(32) || y(32)
            spki_bytes = bytes(26) + b"\x04" + pub_x.to_bytes(32, "big") + pub_y.to_bytes(32, "big")
            cred_id = auth_mod.b64url_encode(b"test-phone-cred-01")

            def der_int(v: int) -> bytes:
                b = v.to_bytes((v.bit_length() + 7) // 8 or 1, "big")
                if b[0] & 0x80:
                    b = b"\x00" + b
                return b"\x02" + bytes([len(b)]) + b

            def ecdsa_sign(msg: bytes) -> bytes:
                k = 0x2468ACE013579BDF2468ACE013579BDF2468ACE013579BDF2468ACE013579BDF
                r_pt = auth_mod._p256_mul(k, (auth_mod._P256_GX, auth_mod._P256_GY))
                assert r_pt is not None
                r = r_pt[0] % auth_mod._P256_N
                z = int.from_bytes(hashlib.sha256(msg).digest(), "big")
                s = (pow(k, -1, auth_mod._P256_N) * (z + r * priv_d)) % auth_mod._P256_N
                body = der_int(r) + der_int(s)
                return b"\x30" + bytes([len(body)]) + body

            # 3. Register biometric credential
            status, raw, _ = self._req("POST", "/api/auth/webauthn/register-options", {}, cookie=session_cookie)
            self.assertEqual(status, 200)
            reg_opts = json.loads(raw)
            origin = f"http://127.0.0.1:{self.port}"
            reg_client_data = json.dumps(
                {"type": "webauthn.create", "challenge": reg_opts["challenge"], "origin": origin}
            ).encode("utf-8")

            status, raw, _ = self._req(
                "POST",
                "/api/auth/webauthn/register-verify",
                {
                    "credential_id": cred_id,
                    "client_data": auth_mod.b64url_encode(reg_client_data),
                    "public_key_spki": auth_mod.b64url_encode(spki_bytes),
                    "device_label": "iPhone Test",
                },
                cookie=session_cookie,
            )
            self.assertEqual(status, 200)
            cert = json.loads(raw)["cert"]

            # 4. Request biometric login challenge while locked (no cookie)
            status, raw, _ = self._req("POST", "/api/auth/webauthn/login-options", {"cert": cert})
            self.assertEqual(status, 200)
            login_opts = json.loads(raw)

            login_client_data = json.dumps(
                {"type": "webauthn.get", "challenge": login_opts["challenge"], "origin": origin}
            ).encode("utf-8")
            rp_hash = hashlib.sha256(login_opts["rp_id"].encode("utf-8")).digest()
            auth_data = rp_hash + bytes([0x05]) + struct.pack(">I", 1)  # UP=1, UV=1
            sig_der = ecdsa_sign(auth_data + hashlib.sha256(login_client_data).digest())

            # 5. Verify valid biometric signature unlocks & issues cookie
            status, raw, headers = self._req(
                "POST",
                "/api/auth/webauthn/login-verify",
                {
                    "cert": cert,
                    "credential_id": cred_id,
                    "client_data": auth_mod.b64url_encode(login_client_data),
                    "auth_data": auth_mod.b64url_encode(auth_data),
                    "signature": auth_mod.b64url_encode(sig_der),
                },
            )
            self.assertEqual(status, 200)
            bio_cookie = headers.get("Set-Cookie", "").split(";")[0]
            self.assertIn("finai_session=", bio_cookie)

            status, _, _ = self._req("GET", "/api/transactions", cookie=bio_cookie)
            self.assertEqual(status, 200)

            # 6. Changing PIN automatically invalidates old biometric cert
            status, _, _ = self._req(
                "POST",
                "/api/auth/pin",
                {"action": "set", "current_pin": "135790", "new_pin": "246810"},
                cookie=bio_cookie,
            )
            self.assertEqual(status, 200)
            status, _, _ = self._req("POST", "/api/auth/webauthn/login-options", {"cert": cert})
            self.assertEqual(status, 400)
        finally:
            if old_env_pin is not None:
                os.environ["FINAI_PIN"] = old_env_pin

    def test_multi_wallet_crud_transfer_and_filtering(self) -> None:
        # 1. Default starter wallets exist
        status, raw, _ = self._req("GET", "/api/wallets")
        self.assertEqual(status, 200)
        wallets = json.loads(raw)["wallets"]
        names = [w["name"] for w in wallets]
        self.assertIn("Ví cá nhân", names)
        self.assertIn("Ví gia đình", names)

        # 2. Create a new wallet ("Quỹ du lịch" with 5,000,000 initial balance)
        status, raw, _ = self._req(
            "POST",
            "/api/wallets",
            {
                "name": "Quỹ du lịch",
                "icon": "✈️",
                "color": "#06b6d4",
                "initial_balance": 5000000,
                "note": "Quỹ đi chơi cuối năm",
            },
        )
        self.assertEqual(status, 200)
        new_w = json.loads(raw)["wallet"]
        self.assertEqual(new_w["name"], "Quỹ du lịch")

        # 3. Transfer 2,000,000 from Ví cá nhân -> Ví gia đình
        status, raw, _ = self._req(
            "POST",
            "/api/wallets/transfer",
            {
                "from_wallet": "Ví cá nhân",
                "to_wallet": "Ví gia đình",
                "amount": 2000000,
                "date": "2026-12-02",
                "note": "Đóng quỹ nhà",
            },
        )
        self.assertEqual(status, 200)

        # 4. Add expense in Ví gia đình & verify wallet-filtered dashboard + balances
        status, _, _ = self._req(
            "POST",
            "/api/transactions",
            {
                "date": "2026-12-02",
                "type": "expense",
                "amount": 500000,
                "category": "Ăn uống",
                "wallet": "Ví gia đình",
                "description": "Đi siêu thị cho gia đình",
            },
        )
        self.assertEqual(status, 201)

        # Per-wallet budget in Ví gia đình
        status, _, _ = self._req(
            "POST",
            "/api/budgets",
            {"month": "2026-12", "wallet": "Ví gia đình", "category": "Ăn uống", "amount": 2000000},
        )
        self.assertEqual(status, 200)

        enc_w = urllib.parse.quote("Ví gia đình")
        status, raw, _ = self._req("GET", f"/api/dashboard?month=2026-12&wallet={enc_w}")
        self.assertEqual(status, 200)
        dash = json.loads(raw)
        self.assertEqual(dash["summary"]["total_income"], 2000000.0)
        self.assertEqual(dash["summary"]["total_expense"], 500000.0)
        self.assertEqual(len(dash["budgets"]), 1)
        fam = next(w for w in dash["wallets"] if w["name"] == "Ví gia đình")
        self.assertEqual(fam["balance"], 1500000.0)
        trip = next(w for w in dash["wallets"] if w["name"] == "Quỹ du lịch")
        self.assertEqual(trip["balance"], 5000000.0)

        # 5. AI wallet classification helper
        clean = ai_service.sanitize_ai_result(
            {"transactions": [{"type": "expense", "amount": 300000, "category": "Mua sắm", "wallet": "ví gia đình", "description": "Mua sữa"}]},
            source="text",
            provider="gemini:gemini-4-hydrogen",
            wallet_names=["Ví cá nhân", "Ví gia đình", "Quỹ du lịch"],
            default_wallet="Ví cá nhân",
        )
        self.assertEqual(clean["transactions"][0]["wallet"], "Ví gia đình")

        # 6. Delete custom wallet cleanly
        status, raw, _ = self._req("DELETE", f"/api/wallets/{new_w['id']}")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["deleted"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
