import shutil
import os
import re
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
