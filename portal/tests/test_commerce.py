import gc
import shutil
import os
import re
import tempfile
import unittest
import warnings
from datetime import timedelta
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock, patch

os.environ["PORTAL_DATABASE_URL"] = "sqlite://"
os.environ["BYTEIN_BOOTSTRAP_ADMIN_EMAIL"] = "admin@test.bytein"
os.environ["BYTEIN_BOOTSTRAP_ADMIN_PASSWORD"] = "test-admin-password-123"
os.environ["BYTEIN_COOKIE_SECURE"] = "false"
TEST_DATA_DIR = tempfile.mkdtemp(prefix="bytein-portal-tests-")
os.environ["BYTEIN_PORTAL_DATA_DIR"] = TEST_DATA_DIR

from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine
from app.main import app
from app.models import Contract, SchemaVersion, utc_now
from app.pterodactyl import PterodactylError


class _FakeWingsCaptura:
    """Fake de Wings que lee realmente el spool recibido (integridad)."""

    def __init__(self) -> None:
        self.recibidos: list[dict] = []

    def upload_file(self, identifier, filename, file_obj, directory, content_type=None) -> None:
        file_obj.seek(0)
        data = file_obj.read()
        self.recibidos.append({
            "identifier": identifier,
            "filename": filename,
            "data": data,
            "directory": directory,
        })

    def close(self) -> None:
        pass


class CommercePortalTests(unittest.TestCase):
    def setUp(self) -> None:
        Base.metadata.drop_all(bind=engine)
        self.client = TestClient(app, headers={"Origin": "http://testserver"})
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        Base.metadata.drop_all(bind=engine)
        shutil.rmtree(TEST_DATA_DIR, ignore_errors=True)

    def login_admin(self) -> None:
        response = self.client.post(
            "/api/auth/login",
            json={"email": "admin@test.bytein", "password": "test-admin-password-123"},
        )
        self.assertEqual(response.status_code, 200)

    def create_plan(self) -> dict:
        response = self.client.post("/api/admin/plans", json={
            "name": "Bots Inicial",
            "description": "Plan de prueba",
            "service_slots": 2,
            "memory_limit_mib": 1024,
            "disk_limit_gib": 5,
            "backup_slots": 2,
            "cpu_limit_percent": 350,
            "monthly_price_cents": 1250,
            "currency": "USD",
            "duration_months": 3,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_non_numeric_pterodactyl_ids_do_not_enable_provisioning(self) -> None:
        values = {
            "BYTEIN_PTERODACTYL_APPLICATION_API_KEY": "ptla_test-key",
            "BYTEIN_PTERODACTYL_LOCATION_ID": "ptla_test-key",
            "BYTEIN_PTERODACTYL_NEST_ID": "ptla_test-key",
            "BYTEIN_PTERODACTYL_NODEJS_EGG_ID": "ptla_test-key",
            "BYTEIN_PTERODACTYL_PYTHON_EGG_ID": "ptla_test-key",
        }
        with patch.dict(os.environ, values):
            settings = self.client.get("/api/settings")
        self.assertEqual(settings.status_code, 200)
        self.assertFalse(settings.json()["provisioning_enabled"])

    def register_customer(self, email: str, name: str, password: str) -> None:
        with patch("app.main.send_portal_email") as send_email:
            registration = self.client.post("/api/auth/register", json={
                "email": email,
                "display_name": name,
                "password": password,
            })
        self.assertEqual(registration.status_code, 201, registration.text)
        self.assertTrue(registration.json()["verification_required"])
        body = send_email.call_args.args[2]
        link = re.search(r"https?://[^\s]+/#verify_token=[^\s]+", body)
        self.assertIsNotNone(link)
        token = parse_qs(urlparse(link.group(0)).fragment)["verify_token"][0]
        verified = self.client.post("/api/auth/verify", json={"token": token})
        self.assertEqual(verified.status_code, 200, verified.text)
        logged_in = self.client.post("/api/auth/login", json={"email": email, "password": password})
        self.assertEqual(logged_in.status_code, 200, logged_in.text)

    def test_manual_payment_contract_cycle(self) -> None:
        self.login_admin()
        plan = self.create_plan()
        self.client.post("/api/auth/logout")

        self.register_customer("cliente@example.com", "Cliente de prueba", "customer-password-123")

        request = self.client.post("/api/contracts", json={"plan_id": plan["id"]})
        self.assertEqual(request.status_code, 201, request.text)
        contract = request.json()
        self.assertEqual(contract["status"], "pending")
        self.assertEqual(contract["payment_status"], "pending")
        self.assertEqual(contract["amount_cents"], 3750)

        forbidden = self.client.get("/api/admin/contracts")
        self.assertEqual(forbidden.status_code, 403)
        self.client.post("/api/auth/logout")
        self.login_admin()

        approval = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "active"})
        self.assertEqual(approval.status_code, 200, approval.text)
        self.assertEqual(approval.json()["payment_status"], "paid")
        self.assertEqual(approval.json()["cpu_limit_percent"], 350)
        self.assertIsNotNone(approval.json()["starts_at"])
        self.assertIsNotNone(approval.json()["expires_at"])
        original_start = approval.json()["starts_at"]
        original_expiry = approval.json()["expires_at"]
        suspended = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "suspended"})
        self.assertEqual(suspended.status_code, 200, suspended.text)
        reactivated = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "active"})
        self.assertEqual(reactivated.status_code, 200, reactivated.text)
        self.assertEqual(reactivated.json()["starts_at"], original_start)
        self.assertEqual(reactivated.json()["expires_at"], original_expiry)

        audit = self.client.get("/api/admin/audit")
        self.assertEqual(audit.status_code, 200)
        self.assertTrue(any(event["action"] == "contract.status" for event in audit.json()))

    def test_expired_suspended_contract_cannot_be_reactivated(self) -> None:
        self.login_admin()
        plan = self.create_plan()
        self.client.post("/api/auth/logout")
        self.register_customer("expired-contract@example.com", "Expired Contract", "expired-contract-password")
        contract = self.client.post("/api/contracts", json={"plan_id": plan["id"]}).json()
        self.client.post("/api/auth/logout")
        self.login_admin()
        activated = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "active"})
        self.assertEqual(activated.status_code, 200, activated.text)
        suspended = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "suspended"})
        self.assertEqual(suspended.status_code, 200, suspended.text)

        with SessionLocal() as db:
            stored = db.get(Contract, contract["id"])
            stored.expires_at = utc_now() - timedelta(days=1)
            db.commit()

        reactivated = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "active"})
        self.assertEqual(reactivated.status_code, 409, reactivated.text)

    def test_customers_cannot_manage_plans_and_pending_payment_does_not_activate(self) -> None:
        self.login_admin()
        plan = self.create_plan()
        self.client.post("/api/auth/logout")
        self.register_customer("otra@example.com", "Otra cliente", "customer-password-456")

        self.assertEqual(self.client.get("/api/admin/plans").status_code, 403)
        pending = self.client.post("/api/contracts", json={"plan_id": plan["id"]}).json()
        contracts = self.client.get("/api/contracts").json()
        self.assertEqual(contracts[0]["id"], pending["id"])
        self.assertEqual(contracts[0]["status"], "pending")
        self.assertEqual(contracts[0]["payment_status"], "pending")

    def test_contract_requests_require_login(self) -> None:
        self.assertEqual(self.client.post("/api/contracts", json={"plan_id": "missing"}).status_code, 401)

    def test_schema_baseline_is_versioned(self) -> None:
        with SessionLocal() as db:
            version = db.query(SchemaVersion.version).order_by(SchemaVersion.version.desc()).limit(1).scalar()
        self.assertEqual(version, 4)

    def test_unverified_customers_cannot_login_and_can_resend_verification(self) -> None:
        with patch("app.main.send_portal_email") as send_email:
            registered = self.client.post("/api/auth/register", json={
                "email": "verify@example.com",
                "display_name": "Verify Customer",
                "password": "verification-password-12",
            })
            self.assertEqual(registered.status_code, 201, registered.text)
            initial_body = send_email.call_args.args[2]
            initial_link = re.search(r"https?://[^\s]+/#verify_token=[^\s]+", initial_body).group(0)
            initial_token = parse_qs(urlparse(initial_link).fragment)["verify_token"][0]

            blocked_login = self.client.post("/api/auth/login", json={
                "email": "verify@example.com",
                "password": "verification-password-12",
            })
            self.assertEqual(blocked_login.status_code, 403)

            resent = self.client.post("/api/auth/resend-verification", json={"email": "verify@example.com"})
            self.assertEqual(resent.status_code, 200)
            resent_body = send_email.call_args.args[2]
            resent_link = re.search(r"https?://[^\s]+/#verify_token=[^\s]+", resent_body).group(0)
            resent_token = parse_qs(urlparse(resent_link).fragment)["verify_token"][0]

        self.assertEqual(self.client.post("/api/auth/verify", json={"token": initial_token}).status_code, 400)
        self.assertEqual(self.client.post("/api/auth/verify", json={"token": resent_token}).status_code, 200)
        login = self.client.post("/api/auth/login", json={
            "email": "verify@example.com",
            "password": "verification-password-12",
        })
        self.assertEqual(login.status_code, 200, login.text)

    def test_password_reset_invalidates_the_old_password(self) -> None:
        self.register_customer("reset@example.com", "Reset Customer", "before-reset-password")
        self.client.post("/api/auth/logout")
        with patch("app.main.send_portal_email") as send_email:
            requested = self.client.post("/api/auth/password/request", json={"email": "reset@example.com"})
            self.assertEqual(requested.status_code, 200)
            body = send_email.call_args.args[2]
            link = re.search(r"https?://[^\s]+/#reset_token=[^\s]+", body).group(0)
            token = parse_qs(urlparse(link).fragment)["reset_token"][0]

        reset = self.client.post("/api/auth/password/reset", json={"token": token, "password": "after-reset-password"})
        self.assertEqual(reset.status_code, 200, reset.text)
        old_password = self.client.post("/api/auth/login", json={"email": "reset@example.com", "password": "before-reset-password"})
        self.assertEqual(old_password.status_code, 401)
        new_password = self.client.post("/api/auth/login", json={"email": "reset@example.com", "password": "after-reset-password"})
        self.assertEqual(new_password.status_code, 200, new_password.text)

    def test_authenticated_user_can_change_password(self) -> None:
        self.register_customer("change-password@example.com", "Change Password", "before-change-password")
        changed = self.client.post("/api/auth/password/change", json={
            "current_password": "before-change-password",
            "new_password": "after-change-password",
        })
        self.assertEqual(changed.status_code, 200, changed.text)
        self.client.post("/api/auth/logout")
        old_password = self.client.post("/api/auth/login", json={"email": "change-password@example.com", "password": "before-change-password"})
        self.assertEqual(old_password.status_code, 401)
        new_password = self.client.post("/api/auth/login", json={"email": "change-password@example.com", "password": "after-change-password"})
        self.assertEqual(new_password.status_code, 200, new_password.text)

    def test_repeated_bad_logins_are_rate_limited(self) -> None:
        for _ in range(7):
            response = self.client.post("/api/auth/login", json={
                "email": "admin@test.bytein",
                "password": "incorrect-password",
            })
            self.assertEqual(response.status_code, 401)
        blocked = self.client.post("/api/auth/login", json={
            "email": "admin@test.bytein",
            "password": "incorrect-password",
        })
        self.assertEqual(blocked.status_code, 429)
        correct = self.client.post("/api/auth/login", json={
            "email": "admin@test.bytein",
            "password": "test-admin-password-123",
        })
        self.assertEqual(correct.status_code, 429)

    def test_customer_support_ticket_round_trip(self) -> None:
        self.register_customer("support-customer@example.com", "Support Customer", "support-password-123")
        created = self.client.post("/api/support/tickets", json={
            "subject": "No puedo iniciar mi servicio",
            "body": "El servidor no inicia después de subir los archivos.",
        })
        self.assertEqual(created.status_code, 201, created.text)
        ticket = created.json()
        self.assertEqual(ticket["status"], "open")
        self.assertEqual(len(ticket["messages"]), 1)
        self.client.post("/api/auth/logout")
        self.login_admin()

        staff_view = self.client.get("/api/support/tickets")
        self.assertEqual(staff_view.status_code, 200)
        self.assertEqual(staff_view.json()[0]["user_email"], "support-customer@example.com")
        reply = self.client.post(f"/api/support/tickets/{ticket['id']}/messages", json={"body": "Estamos revisando el registro de inicio."})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["status"], "waiting_customer")
        self.assertEqual(len(reply.json()["messages"]), 2)

    def test_admin_can_suspend_a_customer_account(self) -> None:
        self.register_customer("account-customer@example.com", "Account Customer", "account-password-123")
        users = self.client.get("/api/admin/users")
        self.assertEqual(users.status_code, 403)
        self.client.post("/api/auth/logout")
        self.login_admin()
        users = self.client.get("/api/admin/users")
        customer = next(user for user in users.json() if user["email"] == "account-customer@example.com")
        updated = self.client.patch(f"/api/admin/users/{customer['id']}/active", json={"is_active": False})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertFalse(updated.json()["is_active"])
        self.client.post("/api/auth/logout")
        login = self.client.post("/api/auth/login", json={"email": "account-customer@example.com", "password": "account-password-123"})
        self.assertEqual(login.status_code, 401)

    def test_support_tickets_can_be_created_and_replied_to_by_staff(self) -> None:
        self.register_customer("ticket-customer@example.com", "Ticket Customer", "ticket-customer-password")
        ticket_response = self.client.post("/api/support/tickets", json={
            "subject": "Ayuda con mi servidor",
            "body": "No inicia después de subir el proyecto.",
        })
        self.assertEqual(ticket_response.status_code, 201, ticket_response.text)
        ticket = ticket_response.json()
        self.assertEqual(ticket["status"], "open")
        self.assertEqual(len(ticket["messages"]), 1)
        self.client.post("/api/auth/logout")
        self.login_admin()

        tickets = self.client.get("/api/support/tickets")
        self.assertEqual(tickets.status_code, 200)
        self.assertEqual(tickets.json()[0]["user_email"], "ticket-customer@example.com")
        reply = self.client.post(f"/api/support/tickets/{ticket['id']}/messages", json={"body": "Estamos revisando el servidor."})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["status"], "waiting_customer")
        self.assertEqual(len(reply.json()["messages"]), 2)

    def test_admin_can_invite_a_support_agent(self) -> None:
        self.login_admin()
        with patch("app.main.send_portal_email") as send_email:
            invited = self.client.post("/api/admin/staff", json={
                "email": "support-agent@example.com",
                "display_name": "Support Agent",
                "role": "support",
            })
        self.assertEqual(invited.status_code, 201, invited.text)
        self.assertEqual(invited.json()["role"], "support")
        self.assertIn("reset_token=", send_email.call_args.args[2])

    def test_payment_proof_review_and_paid_receipt(self) -> None:
        self.login_admin()
        plan = self.create_plan()
        self.client.post("/api/auth/logout")
        self.register_customer("receipt-customer@example.com", "Receipt Customer", "customer-password-proof")
        contract = self.client.post("/api/contracts", json={"plan_id": plan["id"]}).json()
        upload = self.client.post(
            f"/api/contracts/{contract['id']}/proof",
            files={"file": ("proof.pdf", b"%PDF-1.7\nByteIN test proof", "application/pdf")},
        )
        self.assertEqual(upload.status_code, 201, upload.text)
        proof = upload.json()
        self.assertEqual(proof["status"], "pending")

        download = self.client.get(f"/api/payment-proofs/{proof['id']}/download")
        self.assertEqual(download.status_code, 200)
        self.assertTrue(download.content.startswith(b"%PDF-"))
        self.client.post("/api/auth/logout")
        self.login_admin()

        reviewed = self.client.patch(f"/api/admin/payment-proofs/{proof['id']}", json={"status": "accepted", "note": "Verificado"})
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        activated = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "active"})
        self.assertEqual(activated.status_code, 200, activated.text)
        receipt = self.client.get(f"/api/contracts/{contract['id']}/receipt")
        self.assertEqual(receipt.status_code, 200)
        self.assertIn("Recibo de pago confirmado", receipt.text)

    def test_active_contract_provisions_an_idempotent_hosted_service(self) -> None:
        self.login_admin()
        plan = self.create_plan()
        self.client.post("/api/auth/logout")
        self.register_customer("hosting-customer@example.com", "Hosting Customer", "customer-password-789")
        contract = self.client.post("/api/contracts", json={"plan_id": plan["id"]}).json()
        self.client.post("/api/auth/logout")
        self.login_admin()
        approved = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "active"})
        self.assertEqual(approved.status_code, 200)
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "hosting-customer@example.com", "password": "customer-password-789"})

        pterodactyl = Mock()
        pterodactyl.ensure_user.return_value = 17
        pterodactyl.ensure_server.return_value = {
            "server_id": 91,
            "identifier": "node91",
            "url": "http://localhost:8081/server/node91",
        }
        payload = {"contract_id": contract["id"], "name": "Bot de prueba", "runtime": "node"}
        with patch("app.main.pterodactyl_client_or_503", return_value=pterodactyl):
            created = self.client.post("/api/services", json=payload)

        self.assertEqual(created.status_code, 201, created.text)
        service = created.json()
        self.assertEqual(service["status"], "ready")
        self.assertEqual(service["pterodactyl_url"], "http://localhost:8081/server/node91")
        pterodactyl.ensure_user.assert_called_once()
        pterodactyl.ensure_server.assert_called_once_with(
            external_id=service["id"],
            user_id=17,
            name="Bot de prueba",
            runtime="node",
            memory_mib=1024,
            disk_gib=5,
            backup_slots=2,
            cpu_percent=350,
        )
        customer_contract = self.client.get("/api/contracts").json()[0]
        self.assertEqual(customer_contract["used_services"], 1)
        self.assertEqual(customer_contract["available_services"], 1)
        client_api = Mock()
        client_api.request.side_effect = [
            {"attributes": {"current_state": "running", "resources": {"memory_bytes": 1024}}},
            {"attributes": {"startup_command": "npm start"}},
        ]
        with patch("app.main.make_pterodactyl_client_api", return_value=client_api):
            control = self.client.get(f"/api/services/{service['id']}/control")
        self.assertEqual(control.status_code, 200, control.text)
        self.assertEqual(control.json()["resources"]["attributes"]["current_state"], "running")
        self.assertEqual(client_api.request.call_count, 2)
        self.assertEqual(client_api.close.call_count, 2)
        upload_api = Mock()
        with patch("app.main.make_pterodactyl_client_api", return_value=upload_api):
            uploaded = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("bot.zip", b"zip-content", "application/zip"))],
            )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        self.assertEqual(uploaded.json()["uploaded"][0]["filename"], "bot.zip")
        upload_api.upload_file.assert_called_once()
        upload_api.close.assert_called_once()
        archive_api = Mock()
        archive_api.request.return_value = {}
        with patch("app.main.make_pterodactyl_client_api", return_value=archive_api):
            extracted = self.client.post(f"/api/services/{service['id']}/extract", json={"root": "/", "file": "bot.zip"})
        self.assertEqual(extracted.status_code, 200, extracted.text)
        archive_api.request.assert_called_once_with(
            "POST", "node91", "files/decompress", params=None, payload={"root": "/", "file": "bot.zip"}, content=None,
        )
        archive_api.close.assert_called_once()
        self.client.post("/api/auth/logout")
        self.register_customer("other-customer@example.com", "Other Customer", "other-customer-password")
        with patch("app.main.make_pterodactyl_client_api") as unused_client_api:
            denied = self.client.get(f"/api/services/{service['id']}/control")
        self.assertEqual(denied.status_code, 404)
        unused_client_api.assert_not_called()
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "hosting-customer@example.com", "password": "customer-password-789"})
        self.client.post("/api/auth/logout")
        self.login_admin()
        capacity = self.client.patch(
            f"/api/admin/contracts/{contract['id']}/capacity",
            json={"extra_service_slots": 1},
        )
        self.assertEqual(capacity.status_code, 200, capacity.text)
        self.assertEqual(capacity.json()["available_services"], 2)
        with patch("app.main.pterodactyl_client_or_503", return_value=pterodactyl):
            suspended = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "suspended"})
            reactivated = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "active"})
        self.assertEqual(suspended.status_code, 200, suspended.text)
        self.assertEqual(reactivated.status_code, 200, reactivated.text)
        pterodactyl.set_server_suspended.assert_any_call(91, True)
        pterodactyl.set_server_suspended.assert_any_call(91, False)
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "hosting-customer@example.com", "password": "customer-password-789"})
        with patch("app.main.pterodactyl_client_or_503", return_value=pterodactyl):
            deleted = self.client.delete(f"/api/services/{service['id']}")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        pterodactyl.delete_server_by_external_id.assert_called_once_with(service["id"])
        remaining_contract = self.client.get("/api/contracts").json()[0]
        self.assertEqual(remaining_contract["used_services"], 0)
        self.assertEqual(remaining_contract["available_services"], 3)

    def _crear_servicio_listo_para_subida(self) -> dict:
        self.login_admin()
        plan = self.create_plan()
        self.client.post("/api/auth/logout")
        self.register_customer("upload-customer@example.com", "Upload Customer", "customer-password-123")
        contract = self.client.post("/api/contracts", json={"plan_id": plan["id"]}).json()
        self.client.post("/api/auth/logout")
        self.login_admin()
        approved = self.client.patch(f"/api/admin/contracts/{contract['id']}", json={"status": "active"})
        self.assertEqual(approved.status_code, 200, approved.text)
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "upload-customer@example.com", "password": "customer-password-123"})

        pterodactyl = Mock()
        pterodactyl.ensure_user.return_value = 17
        pterodactyl.ensure_server.return_value = {
            "server_id": 91,
            "identifier": "node91",
            "url": "http://localhost:8081/server/node91",
        }
        payload = {"contract_id": contract["id"], "name": "Bot de subida", "runtime": "node"}
        with patch("app.main.pterodactyl_client_or_503", return_value=pterodactyl):
            created = self.client.post("/api/services", json=payload)
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["status"], "ready")
        return created.json()

    def test_upload_acumulado_rechaza_sin_subir_ninguno_y_luego_acepta(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        env_limits = {
            "BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES": "100",
            "BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES": "150",
        }

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client), \
                patch.dict(os.environ, env_limits):
            rejected = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a.txt", b"x" * 100)), ("files", ("b.txt", b"y" * 100))],
            )
        self.assertEqual(rejected.status_code, 413, rejected.text)
        fake_client.upload_file.assert_not_called()

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client), \
                patch.dict(os.environ, env_limits):
            accepted = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a.txt", b"x" * 60)), ("files", ("b.txt", b"y" * 60))],
            )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(fake_client.upload_file.call_count, 2)

    def test_upload_env_malformado_devuelve_503_sin_subir(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client), \
                patch.dict(os.environ, {"BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES": "abc"}):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a.txt", b"contenido"))],
            )

        self.assertEqual(response.status_code, 503, response.text)
        fake_client.upload_file.assert_not_called()

    def _sin_warnings_spool(self, accion):
        """Ejecuta una accion y exige que no queden spools sin cerrar (GC)."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = accion()
            gc.collect()
        spools = [
            warning for warning in caught
            if issubclass(warning.category, ResourceWarning) and "SpooledTemporaryFile" in str(warning.message)
        ]
        self.assertEqual(spools, [], [str(warning.message) for warning in spools])
        return result

    def test_upload_chunked_excesivo_devuelve_413_sin_subir(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()

        def _chunks():
            yield b"--XBYTEIN\r\nContent-Disposition: form-data; name=\"directory\"\r\n\r\n/\r\n"
            yield b"--XBYTEIN\r\nContent-Disposition: form-data; name=\"files\"; filename=\"big.bin\"\r\nContent-Type: application/octet-stream\r\n\r\n"
            for _ in range(18):
                yield b"x" * (1024 * 1024)
            yield b"\r\n--XBYTEIN--\r\n"

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client), \
                patch.dict(os.environ, {
                    "BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES": "1024",
                    "BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES": "1024",
                }):
            response = self._sin_warnings_spool(lambda: self.client.post(
                f"/api/services/{service['id']}/upload",
                content=_chunks(),
                headers={"Content-Type": "multipart/form-data; boundary=XBYTEIN"},
            ))

        self.assertEqual(response.status_code, 413, response.text)
        fake_client.upload_file.assert_not_called()

    def test_upload_cuerpo_truncado_no_subir_nada(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()

        def _chunks():
            yield b"--XBYTEIN\r\nContent-Disposition: form-data; name=\"directory\"\r\n\r\n/\r\n"
            yield b"--XBYTEIN\r\nContent-Disposition: form-data; name=\"files\"; filename=\"big.bin\"\r\nContent-Type: application/octet-stream\r\n\r\n"
            yield b"contenido-parcial-sin-cierre"

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client):
            response = self._sin_warnings_spool(lambda: self.client.post(
                f"/api/services/{service['id']}/upload",
                content=_chunks(),
                headers={"Content-Type": "multipart/form-data; boundary=XBYTEIN"},
            ))

        self.assertIn(response.status_code, (400, 422), response.text)
        fake_client.upload_file.assert_not_called()

    def _acciones_auditoria(self) -> dict:
        self.client.post("/api/auth/logout")
        self.login_admin()
        events = self.client.get("/api/admin/audit").json()
        return {event["action"]: event["details"] for event in events}

    def test_upload_limite_individual_queda_auditado(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client), \
                patch.dict(os.environ, {
                    "BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES": "10",
                    "BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES": "1000",
                }):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a.txt", b"x" * 20))],
            )

        self.assertEqual(response.status_code, 413, response.text)
        fake_client.upload_file.assert_not_called()
        actions = self._acciones_auditoria()
        self.assertEqual(actions["service.file.upload.rejected"]["reason"], "per_file_limit")

    def test_upload_error_lectura_queda_auditado(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()

        class _SpoolFallo:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def write(self, data) -> None:
                raise OSError("disco lleno")

            def seek(self, *args) -> None:
                pass

            def read(self, *args) -> bytes:
                return b""

            def close(self) -> None:
                pass

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client), \
                patch("app.main.tempfile.SpooledTemporaryFile", _SpoolFallo):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a.txt", b"contenido"))],
            )

        self.assertEqual(response.status_code, 502, response.text)
        fake_client.upload_file.assert_not_called()
        actions = self._acciones_auditoria()
        self.assertEqual(actions["service.file.upload.rejected"]["reason"], "read_error")

    def test_upload_fallo_wings_en_primer_archivo_queda_auditado(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        fake_client.upload_file.side_effect = PterodactylError(502, "wings caido")

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a.txt", b"contenido"))],
            )

        self.assertEqual(response.status_code, 502, response.text)
        actions = self._acciones_auditoria()
        self.assertEqual(actions["service.file.upload.failed"]["error_status"], 502)

    def test_upload_fallo_wings_en_segundo_archivo_audita_parcial(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        fake_client.upload_file.side_effect = [None, PterodactylError(503, "wings caido")]

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a.txt", b"uno")), ("files", ("b.txt", b"dos"))],
            )

        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(fake_client.upload_file.call_count, 2)
        actions = self._acciones_auditoria()
        partial = actions["service.file.upload.partial"]
        self.assertEqual(len(partial["files"]), 1)
        self.assertEqual(partial["files"][0]["filename"], "a.txt")

    def test_upload_excepcion_inesperada_audita_parcial_y_propaga(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        fake_client.upload_file.side_effect = [None, RuntimeError("boom inesperado")]

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client):
            with self.assertRaises(RuntimeError):
                self.client.post(
                    f"/api/services/{service['id']}/upload",
                    data={"directory": "/"},
                    files=[("files", ("a.txt", b"uno")), ("files", ("b.txt", b"dos"))],
                )

        actions = self._acciones_auditoria()
        partial = actions["service.file.upload.partial"]
        self.assertEqual(partial["error_type"], "RuntimeError")
        self.assertEqual(len(partial["files"]), 1)

    def test_upload_integridad_contenido_multichunk_y_vacio(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake = _FakeWingsCaptura()
        grande = bytes(range(256)) * 40

        with patch("app.main.make_pterodactyl_client_api", return_value=fake):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("grande.bin", grande)), ("files", ("vacio.bin", b""))],
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([r["filename"] for r in fake.recibidos], ["grande.bin", "vacio.bin"])
        self.assertEqual(fake.recibidos[0]["data"], grande)
        self.assertEqual(fake.recibidos[1]["data"], b"")
        sizes = [item["size_bytes"] for item in response.json()["uploaded"]]
        self.assertEqual(sizes, [len(grande), 0])

        # La subida correcta queda registrada en auditoria.
        actions = self._acciones_auditoria()
        self.assertIn("service.file.upload", actions)

    def test_upload_exitoso_con_fallo_de_auditoria_sigue_200(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake = _FakeWingsCaptura()

        with patch("app.main.make_pterodactyl_client_api", return_value=fake), \
                patch("app.main.write_audit", side_effect=RuntimeError("audit caida")):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a.txt", b"contenido"))],
            )

        # El fallo de auditoria no convierte la subida buena en error.
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(fake.recibidos), 1)
        self.assertEqual(fake.recibidos[0]["data"], b"contenido")

    def test_upload_exactamente_en_el_limite_y_uno_mas_rechaza(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        env_limits = {
            "BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES": "1024",
            "BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES": "1024",
        }
        exacto = bytes(range(256)) * 4

        fake_ok = _FakeWingsCaptura()
        with patch("app.main.make_pterodactyl_client_api", return_value=fake_ok), \
                patch.dict(os.environ, env_limits):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("exacto.bin", exacto))],
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(fake_ok.recibidos[0]["data"], exacto)

        fake_over = _FakeWingsCaptura()
        with patch("app.main.make_pterodactyl_client_api", return_value=fake_over), \
                patch.dict(os.environ, env_limits):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("grande.bin", exacto + b"x"))],
            )
        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(fake_over.recibidos, [])

    def test_upload_filename_con_slash_rechazado(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake = _FakeWingsCaptura()

        with patch("app.main.make_pterodactyl_client_api", return_value=fake):
            response = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("a/b.txt", b"contenido"))],
            )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(fake.recibidos, [])

    def test_upload_nombres_utf8_y_latin1_preservados(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake = _FakeWingsCaptura()

        with patch("app.main.make_pterodactyl_client_api", return_value=fake):
            utf8 = self.client.post(
                f"/api/services/{service['id']}/upload",
                data={"directory": "/"},
                files=[("files", ("niño-€.txt", "hola".encode()))],
            )
        self.assertEqual(utf8.status_code, 200, utf8.text)
        self.assertEqual(fake.recibidos[-1]["filename"], "niño-€.txt")
        self.assertEqual(fake.recibidos[-1]["data"], b"hola")

        fake2 = _FakeWingsCaptura()
        raw = (
            b"--XBYTEIN\r\n"
            b'Content-Disposition: form-data; name="files"; filename="ni\xf1o.txt"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n"
            b"latin1-content\r\n"
            b"--XBYTEIN--\r\n"
        )
        with patch("app.main.make_pterodactyl_client_api", return_value=fake2):
            latin1 = self.client.post(
                f"/api/services/{service['id']}/upload",
                content=raw,
                headers={"Content-Type": "multipart/form-data; boundary=XBYTEIN"},
            )
        self.assertEqual(latin1.status_code, 200, latin1.text)
        self.assertEqual(fake2.recibidos[-1]["filename"], "niño.txt")
        self.assertEqual(fake2.recibidos[-1]["data"], b"latin1-content")

    def test_extract_exitosa_queda_auditada(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        fake_client.request.return_value = {}

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client):
            response = self.client.post(
                f"/api/services/{service['id']}/extract",
                json={"root": "/", "file": "bot.zip"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        actions = self._acciones_auditoria()
        self.assertEqual(actions["service.file.extract"], {"file": "bot.zip", "root": "/"})

    def test_extract_wings_4xx_audita_fallido_y_conserva_respuesta(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        fake_client.request.side_effect = PterodactylError(400, "unknown archive", kind="http")

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client):
            response = self.client.post(
                f"/api/services/{service['id']}/extract",
                json={"root": "/", "file": "bot.zip"},
            )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("unknown archive", response.text)
        actions = self._acciones_auditoria()
        details = actions["service.file.extract.failed"]
        self.assertEqual(details["error_status"], 400)
        self.assertEqual(details["category"], "http")
        self.assertEqual(details["phase"], "unknown")
        self.assertEqual(set(details), {"file", "root", "phase", "category", "error_status"})
        self.assertNotIn("unknown archive", str(details))
        self.assertNotIn("service.file.extract", actions)

    def test_extract_wings_5xx_mapea_502_y_audita_status_crudo(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        fake_client.request.side_effect = PterodactylError(500, "boom wings")

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client):
            response = self.client.post(
                f"/api/services/{service['id']}/extract",
                json={"root": "/", "file": "bot.zip"},
            )

        self.assertEqual(response.status_code, 502, response.text)
        actions = self._acciones_auditoria()
        details = actions["service.file.extract.failed"]
        self.assertEqual(details["error_status"], 500)
        self.assertEqual(details["category"], "http")

    def test_extract_timeout_y_comunicacion_quedan_auditados(self) -> None:
        service = self._crear_servicio_listo_para_subida()

        fake_timeout = Mock()
        fake_timeout.request.side_effect = PterodactylError(504, "tardo", kind="timeout")
        with patch("app.main.make_pterodactyl_client_api", return_value=fake_timeout):
            response = self.client.post(
                f"/api/services/{service['id']}/extract",
                json={"root": "/", "file": "bot.zip"},
            )
        self.assertEqual(response.status_code, 504, response.text)

        fake_comm = Mock()
        fake_comm.request.side_effect = PterodactylError(502, "sin conexion", kind="communication")
        with patch("app.main.make_pterodactyl_client_api", return_value=fake_comm):
            response = self.client.post(
                f"/api/services/{service['id']}/extract",
                json={"root": "/", "file": "bot.zip"},
            )
        self.assertEqual(response.status_code, 502, response.text)

        self.client.post("/api/auth/logout")
        self.login_admin()
        events = self.client.get("/api/admin/audit").json()
        categories = {
            event["details"].get("category")
            for event in events
            if event["action"] == "service.file.extract.failed"
        }
        self.assertEqual(categories, {"timeout", "communication"})

    def test_extract_excepcion_inesperada_audita_y_propaga(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        fake_client.request.side_effect = RuntimeError("boom inesperado")

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client):
            with self.assertRaises(RuntimeError):
                self.client.post(
                    f"/api/services/{service['id']}/extract",
                    json={"root": "/", "file": "bot.zip"},
                )

        actions = self._acciones_auditoria()
        self.assertEqual(actions["service.file.extract.failed"]["error_type"], "RuntimeError")
        self.assertEqual(actions["service.file.extract.failed"]["phase"], "unknown")

    def test_extract_fallo_de_auditoria_no_cambia_el_resultado(self) -> None:
        service = self._crear_servicio_listo_para_subida()
        fake_client = Mock()
        fake_client.request.return_value = {}

        with patch("app.main.make_pterodactyl_client_api", return_value=fake_client), \
                patch("app.main.write_audit", side_effect=RuntimeError("audit caida")):
            response = self.client.post(
                f"/api/services/{service['id']}/extract",
                json={"root": "/", "file": "bot.zip"},
            )

        self.assertEqual(response.status_code, 200, response.text)

    def test_extract_fallo_al_cerrar_no_enmascara_resultados(self) -> None:
        service = self._crear_servicio_listo_para_subida()

        fake_ok = Mock()
        fake_ok.request.return_value = {}
        fake_ok.close.side_effect = RuntimeError("close caido")
        with patch("app.main.make_pterodactyl_client_api", return_value=fake_ok):
            response = self.client.post(
                f"/api/services/{service['id']}/extract",
                json={"root": "/", "file": "bot.zip"},
            )
        self.assertEqual(response.status_code, 200, response.text)

        fake_bad = Mock()
        fake_bad.request.side_effect = PterodactylError(400, "unknown archive", kind="http")
        fake_bad.close.side_effect = RuntimeError("close caido")
        with patch("app.main.make_pterodactyl_client_api", return_value=fake_bad):
            response = self.client.post(
                f"/api/services/{service['id']}/extract",
                json={"root": "/", "file": "bot.zip"},
            )
        self.assertEqual(response.status_code, 400, response.text)


if __name__ == "__main__":
    unittest.main()
