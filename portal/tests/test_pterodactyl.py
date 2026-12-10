import io
import json
import unittest

import httpx

from app.pterodactyl import PterodactylClient, PterodactylClientApi, PterodactylSettings


def settings() -> PterodactylSettings:
    return PterodactylSettings(
        internal_url="http://pterodactyl.test",
        public_url="https://panel.bytein.test",
        application_api_key="test-key",
        location_id=4,
        nest_id=2,
        nodejs_egg_id=8,
        python_egg_id=9,
        cpu_percent=200,
        io_weight=500,
    )


class PterodactylProvisioningTests(unittest.TestCase):
    def test_creates_customer_account_once_using_external_identity(self) -> None:
        requests: list[tuple[str, str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else {}
            requests.append((request.method, request.url.path, body))
            if request.method == "GET" and request.url.path.endswith("/users/external/bytein-user-1"):
                return httpx.Response(404, json={"errors": [{"detail": "Not found"}]})
            if request.method == "POST" and request.url.path.endswith("/users"):
                return httpx.Response(201, json={"attributes": {"id": 17}})
            raise AssertionError(f"Unexpected API request: {request.method} {request.url}")

        client = PterodactylClient(settings(), transport=httpx.MockTransport(handler))
        user_id = client.ensure_user("bytein-user-1", "client@example.com", "Ada Lovelace")
        client.close()

        self.assertEqual(user_id, 17)
        payload = requests[-1][2]
        self.assertEqual(payload["external_id"], "bytein-user-1")
        self.assertEqual(payload["email"], "client@example.com")
        self.assertFalse(payload["root_admin"])
        self.assertTrue(payload["password"])

    def test_server_creation_uses_contract_limits_and_is_repeatable(self) -> None:
        requests: list[tuple[str, str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else {}
            requests.append((request.method, request.url.path, body))
            if request.method == "GET" and request.url.path.endswith("/servers/external/service-1"):
                return httpx.Response(404, json={"errors": [{"detail": "Not found"}]})
            if request.method == "GET" and request.url.path.endswith("/nests/2/eggs/8"):
                return httpx.Response(200, json={"attributes": {
                    "startup": "npm start",
                    "docker_images": {"Node 22": "bytein/yolks:nodejs_22"},
                    "relationships": {"variables": {"data": []}},
                }})
            if request.method == "POST" and request.url.path.endswith("/servers"):
                return httpx.Response(201, json={"attributes": {"id": 91, "identifier": "node91"}})
            raise AssertionError(f"Unexpected API request: {request.method} {request.url}")

        client = PterodactylClient(settings(), transport=httpx.MockTransport(handler))
        result = client.ensure_server(
            external_id="service-1",
            user_id=17,
            name="Bot de cliente",
            runtime="node",
            memory_mib=1024,
            disk_gib=3,
            backup_slots=2,
            cpu_percent=350,
        )
        client.close()

        self.assertEqual(result, {
            "server_id": 91,
            "identifier": "node91",
            "url": "https://panel.bytein.test/server/node91",
        })
        server_payload = requests[-1][2]
        self.assertEqual(server_payload["external_id"], "service-1")
        self.assertEqual(server_payload["user"], 17)
        self.assertEqual(server_payload["limits"]["memory"], 1024)
        self.assertEqual(server_payload["limits"]["disk"], 3072)
        self.assertEqual(server_payload["limits"]["cpu"], 350)
        self.assertEqual(server_payload["feature_limits"]["backups"], 2)
        self.assertEqual(server_payload["deploy"]["locations"], [4])
        self.assertFalse(server_payload["start_on_completion"])

    def test_existing_server_is_reused_without_duplicate_creation(self) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            return httpx.Response(200, json={"attributes": {
                "id": 73,
                "identifier": "existing73",
                "user": 17,
                "external_id": "service-1",
            }})

        client = PterodactylClient(settings(), transport=httpx.MockTransport(handler))
        server = client.ensure_server("service-1", 17, "Bot", "python", 512, 1, 1)
        client.close()

        self.assertEqual(server["server_id"], 73)
        self.assertEqual(len(calls), 1)

    def test_server_delete_looks_up_external_identity_before_removing(self) -> None:
        requests: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(f"{request.method} {request.url.path}")
            if request.method == "GET":
                return httpx.Response(200, json={"attributes": {"id": 73, "identifier": "node73"}})
            return httpx.Response(204)

        client = PterodactylClient(settings(), transport=httpx.MockTransport(handler))
        deleted = client.delete_server_by_external_id("service-123")
        client.close()

        self.assertTrue(deleted)
        self.assertEqual(requests, [
            "GET /api/application/servers/external/service-123",
            "DELETE /api/application/servers/73",
        ])

    def test_client_api_proxy_uses_client_route_and_passes_power_action(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/api/client/servers/node91/power")
            self.assertEqual(request.headers["authorization"], "Bearer client-api-secret")
            self.assertEqual(json.loads(request.content), {"signal": "restart"})
            return httpx.Response(204)

        client = PterodactylClientApi("http://pterodactyl.test", "client-api-secret", httpx.MockTransport(handler))
        result = client.request("POST", "node91", "power", payload={"signal": "restart"})
        client.close()
        self.assertEqual(result, {})

    def test_upload_uses_signed_wings_url_without_forwarding_api_key(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.url.path == "/api/client/servers/node91/files/upload":
                self.assertEqual(request.headers["authorization"], "Bearer client-api-secret")
                return httpx.Response(200, json={"attributes": {"url": "https://wings.test/upload/file?token=signed"}})
            self.assertEqual(request.url.path, "/upload/file")
            self.assertEqual(request.url.params.get("directory"), "/")
            self.assertNotIn("authorization", request.headers)
            self.assertIn(b"bot.zip", request.content)
            self.assertIn(b"zip-data", request.content)
            return httpx.Response(204)

        client = PterodactylClientApi("http://pterodactyl.test", "client-api-secret", httpx.MockTransport(handler))
        client.upload_file("node91", "bot.zip", io.BytesIO(b"zip-data"), "/", "application/zip")
        client.close()
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
