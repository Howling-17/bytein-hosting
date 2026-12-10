import asyncio
import unittest

from sqlalchemy import create_engine, text
from starlette.requests import Request
from starlette.responses import Response

from app.main import protect_mutating_requests_origin
from app.migrations import add_cpu_limits


class OriginProtectionTests(unittest.TestCase):
    def request(self, method: str, headers: list[tuple[bytes, bytes]]) -> Request:
        return Request({
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": "/api/auth/login",
            "raw_path": b"/api/auth/login",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("portal.example.test", 443),
        })

    def run_middleware(self, request: Request) -> Response:
        async def call_next(_: Request) -> Response:
            return Response("ok", status_code=200)

        return asyncio.run(protect_mutating_requests_origin(request, call_next))

    def test_allows_same_origin_login_without_existing_session_cookie(self) -> None:
        request = self.request("POST", [
            (b"host", b"portal.example.test"),
            (b"origin", b"https://portal.example.test"),
        ])
        self.assertEqual(self.run_middleware(request).status_code, 200)

    def test_rejects_cross_origin_mutation(self) -> None:
        request = self.request("POST", [
            (b"host", b"portal.example.test"),
            (b"origin", b"https://attacker.example"),
        ])
        self.assertEqual(self.run_middleware(request).status_code, 403)

    def test_rejects_cross_scheme_origin_even_when_host_matches(self) -> None:
        request = self.request("POST", [
            (b"host", b"portal.example.test"),
            (b"origin", b"http://portal.example.test"),
        ])
        self.assertEqual(self.run_middleware(request).status_code, 403)

    def test_rejects_mutation_without_origin_or_referer(self) -> None:
        request = self.request("POST", [(b"host", b"portal.example.test")])
        self.assertEqual(self.run_middleware(request).status_code, 403)

    def test_safe_get_does_not_require_origin(self) -> None:
        request = self.request("GET", [(b"host", b"portal.example.test")])
        self.assertEqual(self.run_middleware(request).status_code, 200)


class CpuLimitMigrationTests(unittest.TestCase):
    def test_adds_cpu_limits_to_existing_tables_and_is_idempotent(self) -> None:
        engine = create_engine("sqlite://")
        with engine.begin() as connection:
            for table in ("portal_plans", "portal_contracts", "portal_services"):
                connection.execute(text(f"CREATE TABLE {table} (id TEXT PRIMARY KEY)"))
                connection.execute(text(f"INSERT INTO {table} (id) VALUES ('existing-row')"))

            add_cpu_limits(connection)
            add_cpu_limits(connection)

            for table in ("portal_plans", "portal_contracts", "portal_services"):
                value = connection.execute(
                    text(f"SELECT cpu_limit_percent FROM {table} WHERE id = 'existing-row'")
                ).scalar_one()
                self.assertEqual(value, 100)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
