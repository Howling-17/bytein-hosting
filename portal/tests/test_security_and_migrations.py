import asyncio
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, text
from starlette.requests import Request
from starlette.responses import Response

from app.main import (
    LimitUploadBodyMiddleware,
    _auditar_subida,
    _ParserSubida,
    _upload_limits,
    pterodactyl_error_status,
    app as portal_app,
    get_operable_service,
    lifespan,
    protect_mutating_requests_origin,
    validate_startup_config,
    validar_nombre_segmento,
    validar_ruta_archivo,
)
from app.migrations import add_cpu_limits
from app.models import HostedService, User
from app.pterodactyl import PterodactylError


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


class StartupSecretValidationTests(unittest.TestCase):
    def test_detecta_password_por_defecto_sin_bloquear(self) -> None:
        with patch.dict(os.environ, {
            "BYTEIN_RUNTIME_ENV": "development",
            "BYTEIN_PORTAL_DB_PASSWORD": "local-only-change-this-portal-db-password",
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD": "una-clave-larga-y-distinta-123",
            "BYTEIN_PORTAL_BASE_URL": "http://localhost:8090",
            "BYTEIN_COOKIE_SECURE": "true",
        }):
            warnings = validate_startup_config()

        self.assertIn("BYTEIN_PORTAL_DB_PASSWORD", warnings)
        self.assertNotIn("BYTEIN_BOOTSTRAP_ADMIN_PASSWORD", warnings)

    def test_avisa_cookie_insegura_con_base_url_https(self) -> None:
        with patch.dict(os.environ, {
            "BYTEIN_RUNTIME_ENV": "development",
            "BYTEIN_PORTAL_DB_PASSWORD": "una-clave-larga-y-distinta-123",
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD": "una-clave-larga-y-distinta-456",
            "BYTEIN_PORTAL_BASE_URL": "https://portal.example.test",
            "BYTEIN_COOKIE_SECURE": "false",
        }):
            warnings = validate_startup_config()

        self.assertIn("BYTEIN_COOKIE_SECURE", warnings)

    def test_configuracion_limpia_no_genera_avisos(self) -> None:
        with patch.dict(os.environ, {
            "BYTEIN_RUNTIME_ENV": "production",
            "BYTEIN_PORTAL_DB_PASSWORD": "una-clave-larga-y-distinta-123",
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD": "una-clave-larga-y-distinta-456",
            "BYTEIN_PORTAL_BASE_URL": "https://portal.example.test",
            "BYTEIN_COOKIE_SECURE": "true",
        }):
            self.assertEqual(validate_startup_config(), [])

    def test_produccion_bloquea_credencial_por_defecto(self) -> None:
        with patch.dict(os.environ, {
            "BYTEIN_RUNTIME_ENV": "production",
            "BYTEIN_PORTAL_DB_PASSWORD": "local-only-change-this-portal-db-password",
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD": "una-clave-larga-y-distinta-456",
            "BYTEIN_PORTAL_BASE_URL": "https://portal.example.test",
            "BYTEIN_COOKIE_SECURE": "true",
        }):
            with self.assertRaises(RuntimeError) as ctx:
                validate_startup_config()

        self.assertIn("BYTEIN_PORTAL_DB_PASSWORD", str(ctx.exception))
        self.assertNotIn("local-only-change-this-portal-db-password", str(ctx.exception))

    def test_produccion_bloquea_https_sin_cookie_segura(self) -> None:
        with patch.dict(os.environ, {
            "BYTEIN_RUNTIME_ENV": "production",
            "BYTEIN_PORTAL_DB_PASSWORD": "una-clave-larga-y-distinta-123",
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD": "una-clave-larga-y-distinta-456",
            "BYTEIN_PORTAL_BASE_URL": "https://portal.example.test",
            "BYTEIN_COOKIE_SECURE": "false",
        }):
            with self.assertRaises(RuntimeError) as ctx:
                validate_startup_config()

        self.assertIn("BYTEIN_COOKIE_SECURE", str(ctx.exception))

    def test_modo_invalido_falla_cerrado_como_produccion(self) -> None:
        with patch.dict(os.environ, {
            "BYTEIN_RUNTIME_ENV": "staging",
            "BYTEIN_PORTAL_DB_PASSWORD": "local-only-change-this-portal-db-password",
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD": "una-clave-larga-y-distinta-456",
            "BYTEIN_PORTAL_BASE_URL": "http://localhost:8090",
            "BYTEIN_COOKIE_SECURE": "true",
        }):
            with self.assertRaises(RuntimeError):
                validate_startup_config()

    def test_produccion_bloquea_clave_corta_y_desarrollo_solo_avisa(self) -> None:
        base_env = {
            "BYTEIN_PORTAL_DB_PASSWORD": "corta123",
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD": "una-clave-larga-y-distinta-456",
            "BYTEIN_PORTAL_BASE_URL": "http://localhost:8090",
            "BYTEIN_COOKIE_SECURE": "true",
        }

        with patch.dict(os.environ, {**base_env, "BYTEIN_RUNTIME_ENV": "production"}):
            with self.assertRaises(RuntimeError) as ctx:
                validate_startup_config()
        self.assertIn("BYTEIN_PORTAL_DB_PASSWORD", str(ctx.exception))
        self.assertNotIn("corta123", str(ctx.exception))

        with patch.dict(os.environ, {**base_env, "BYTEIN_RUNTIME_ENV": "development"}):
            warnings = validate_startup_config()
        self.assertIn("BYTEIN_PORTAL_DB_PASSWORD", warnings)

    def test_lifespan_no_migra_si_la_configuracion_es_insegura(self) -> None:
        async def _run() -> None:
            async with lifespan(portal_app):
                pass

        with patch("app.main.validate_startup_config", side_effect=RuntimeError("inseguro")), \
                patch("app.main.upgrade_schema") as upgrade:
            with self.assertRaises(RuntimeError):
                asyncio.run(_run())

        upgrade.assert_not_called()


class PathValidationTests(unittest.TestCase):
    def test_acepta_rutas_y_nombres_normales(self) -> None:
        self.assertEqual(validar_ruta_archivo("/config/app.py", "archivo"), "/config/app.py")
        self.assertEqual(validar_ruta_archivo("plugins/a.jar", "archivo"), "plugins/a.jar")
        self.assertEqual(validar_ruta_archivo("/", "directorio"), "/")
        self.assertEqual(validar_nombre_segmento("bot.zip", "nombre de archivo"), "bot.zip")

    def test_rechaza_traversal_nulos_y_separadores_peligrosos(self) -> None:
        for bad in ("../fuera.txt", "a/../../b", "..\\fuera", "", "a\x00b", "x" * 2000):
            with self.assertRaises(HTTPException) as ctx:
                validar_ruta_archivo(bad, "archivo")
            self.assertEqual(ctx.exception.status_code, 422, bad)

    def test_rechaza_nombres_con_separadores(self) -> None:
        for bad_name in ("..", ".", "a/b", "a\\b", "", "x" * 300):
            with self.assertRaises(HTTPException) as ctx:
                validar_nombre_segmento(bad_name, "nombre")
            self.assertEqual(ctx.exception.status_code, 422, bad_name)

    def test_extract_rechaza_zip_slip_en_origen_y_destino(self) -> None:
        with self.assertRaises(HTTPException):
            validar_ruta_archivo("../../etc/passwd", "archivo")
        with self.assertRaises(HTTPException):
            validar_ruta_archivo("salida/../../fuera", "raíz")


class UploadLimitTests(unittest.TestCase):
    def test_limites_malformados_devuelven_503_controlado(self) -> None:
        with patch.dict(os.environ, {"BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES": "abc"}):
            with self.assertRaises(HTTPException) as ctx:
                _upload_limits()
        self.assertEqual(ctx.exception.status_code, 503)

    def test_total_menor_que_por_archivo_es_invalido(self) -> None:
        with patch.dict(os.environ, {
            "BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES": "100",
            "BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES": "50",
        }):
            with self.assertRaises(HTTPException) as ctx:
                _upload_limits()
        self.assertEqual(ctx.exception.status_code, 503)

    def test_limites_por_defecto_si_no_se_definen(self) -> None:
        with patch.dict(os.environ, {
            "BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES": "",
            "BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES": "",
        }):
            per_file, total = _upload_limits()
        self.assertEqual(per_file, 100 * 1024 * 1024)
        self.assertEqual(total, 200 * 1024 * 1024)


class UploadBodyMiddlewareTests(unittest.TestCase):
    def _ejecutar(self, messages, headers):
        inner_body: list[bytes] = []
        sent: list[dict] = []

        async def _inner(scope, receive, send) -> None:
            body = b""
            while True:
                message = await receive()
                body += message.get("body", b"")
                if not message.get("more_body", False):
                    break
            inner_body.append(body)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        pending = list(messages)

        async def _receive():
            return pending.pop(0)

        async def _send(message) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/services/svc-1/upload",
            "headers": headers,
            "query_string": b"",
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 12345),
            "http_version": "1.1",
        }

        with patch.dict(os.environ, {"BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES": "1024"}):
            asyncio.run(LimitUploadBodyMiddleware(_inner)(scope, _receive, _send))

        status = next((m["status"] for m in sent if m["type"] == "http.response.start"), None)
        return status, inner_body

    def test_content_length_excesivo_rechaza_antes_del_handler(self) -> None:
        status, inner_body = self._ejecutar(
            [{"type": "http.request", "body": b"", "more_body": False}],
            [(b"host", b"testserver"), (b"content-length", str(20 * 1024 * 1024).encode())],
        )

        self.assertEqual(status, 413)
        self.assertEqual(inner_body, [])

    def test_chunked_excesivo_aborta_sin_completar_el_cuerpo(self) -> None:
        status, inner_body = self._ejecutar(
            [
                {"type": "http.request", "body": b"x" * (17 * 1024 * 1024), "more_body": True},
                {"type": "http.request", "body": b"", "more_body": False},
            ],
            [(b"host", b"testserver")],  # sin Content-Length (chunked)
        )

        self.assertEqual(status, 413)
        self.assertEqual(inner_body, [])

    def test_cuerpo_bajo_el_limite_pasa_al_handler(self) -> None:
        status, inner_body = self._ejecutar(
            [{"type": "http.request", "body": b"hola", "more_body": False}],
            [(b"host", b"testserver"), (b"content-length", b"4")],
        )

        self.assertEqual(status, 200)
        self.assertEqual(inner_body, [b"hola"])


class UploadAuditHelperTests(unittest.TestCase):
    def test_fallo_al_escribir_auditoria_no_lanza_ni_enmascara(self) -> None:
        class _DbFalloCommit:
            def __init__(self) -> None:
                self.added: list = []
                self.rollback_called = False

            def add(self, obj) -> None:  # noqa: ANN001
                self.added.append(obj)

            def commit(self) -> None:
                raise RuntimeError("db caida")

            def rollback(self) -> None:
                self.rollback_called = True

        db = _DbFalloCommit()
        # No debe lanzar: el llamador conserva su error original.
        _auditar_subida(db, "u-1", "service.file.upload.failed", "svc-1", {"error_status": 502})

        self.assertTrue(db.rollback_called)
        self.assertEqual(len(db.added), 1)

    def test_fallo_commit_y_rollback_no_enmascara_el_original(self) -> None:
        class _DbAmbosFallos:
            def add(self, obj) -> None:  # noqa: ANN001
                pass

            def commit(self) -> None:
                raise RuntimeError("commit caido")

            def rollback(self) -> None:
                raise RuntimeError("rollback caido")

        with self.assertLogs("app.main", level="ERROR") as logs:
            # No debe lanzar: manda el error original de auditoria.
            _auditar_subida(_DbAmbosFallos(), "u-1", "service.file.upload.failed", "svc-1", {"error_status": 502})

        self.assertGreaterEqual(len(logs.records), 2)
        self.assertIn("commit caido", str(logs.records[0].exc_info[1]))
        self.assertIn("rollback caido", str(logs.records[1].exc_info[1]))
        self.assertIn("No se pudo registrar la auditoria", logs.records[0].getMessage())
        self.assertIn("Tampoco se pudo revertir", logs.records[1].getMessage())

    def test_fallo_escritura_y_rollback_no_enmascara_el_original(self) -> None:
        class _DbEscrituraFallida:
            def add(self, obj) -> None:  # noqa: ANN001
                raise RuntimeError("escritura caida")

            def commit(self) -> None:
                raise AssertionError("no debio llegar al commit")

            def rollback(self) -> None:
                raise RuntimeError("rollback caido")

        with self.assertLogs("app.main", level="ERROR") as logs:
            _auditar_subida(_DbEscrituraFallida(), "u-1", "service.file.upload.failed", "svc-1", {"error_status": 502})

        self.assertGreaterEqual(len(logs.records), 2)
        self.assertIn("escritura caida", str(logs.records[0].exc_info[1]))
        self.assertIn("rollback caido", str(logs.records[1].exc_info[1]))


class HeaderLimitTests(unittest.TestCase):
    """Limites de cabecera del parser propio (python-multipart 0.0.20 no los expone)."""

    def _alimentar(self, handler, chunks):
        from python_multipart.multipart import MultipartParser

        callbacks = {
            "on_part_begin": handler.on_part_begin,
            "on_part_data": handler.on_part_data,
            "on_part_end": handler.on_part_end,
            "on_header_field": handler.on_header_field,
            "on_header_value": handler.on_header_value,
            "on_header_end": handler.on_header_end,
            "on_headers_finished": handler.on_headers_finished,
            "on_end": handler.on_end,
        }
        parser = MultipartParser(b"TESTBOUNDARY", callbacks)
        for chunk in chunks:
            parser.write(chunk)
        parser.finalize()
        return handler

    def _parte(self, cabeceras_extra: bytes = b"", data: bytes = b"data") -> bytes:
        return (
            b"--TESTBOUNDARY\r\n"
            b'Content-Disposition: form-data; name="files"; filename="ok.txt"\r\n'
            b"Content-Type: application/octet-stream\r\n"
            + cabeceras_extra
            + b"\r\n" + data + b"\r\n--TESTBOUNDARY--\r\n"
        )

    def test_cabecera_normal_aceptada(self) -> None:
        handler = _ParserSubida(1000, 10000)
        self._alimentar(handler, [self._parte()])

        self.assertTrue(handler.finalizado)
        self.assertEqual([a[0] for a in handler.archivos], ["ok.txt"])
        handler.cerrar_todo()
        self.assertEqual(handler.archivos, [])

    def test_cabecera_excesiva_rechazada_400(self) -> None:
        handler = _ParserSubida(1000, 10000)
        body = self._parte(cabeceras_extra=b"X-Largo: " + b"a" * 9000 + b"\r\n")

        with self.assertRaises(HTTPException) as ctx:
            self._alimentar(handler, [body])

        self.assertEqual(ctx.exception.status_code, 400)
        handler.cerrar_todo()
        self.assertEqual(handler.archivos, [])

    def test_demasiadas_cabeceras_rechazadas_400(self) -> None:
        handler = _ParserSubida(1000, 10000)
        extra = b"".join(b"X-H%d: v\r\n" % i for i in range(33))

        with self.assertRaises(HTTPException) as ctx:
            self._alimentar(handler, [self._parte(cabeceras_extra=extra)])

        self.assertEqual(ctx.exception.status_code, 400)

    def test_cabecera_exactamente_en_el_limite_aceptada(self) -> None:
        # Campo "X-Largo" (7 bytes) + valor de 8185 = 8192 exactos.
        handler = _ParserSubida(1000, 100000)
        body = self._parte(cabeceras_extra=b"X-Largo: " + b"a" * 8185 + b"\r\n")

        self._alimentar(handler, [body])

        self.assertTrue(handler.finalizado)
        self.assertEqual([a[0] for a in handler.archivos], ["ok.txt"])
        handler.cerrar_todo()

    def test_cabecera_un_byte_sobre_el_limite_rechazada_sin_crecer_buffer(self) -> None:
        handler = _ParserSubida(1000, 100000)
        body = self._parte(cabeceras_extra=b"X-Largo: " + b"a" * 8186 + b"\r\n")

        with self.assertRaises(HTTPException) as ctx:
            self._alimentar(handler, [body])

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertLessEqual(len(handler._header_field) + len(handler._header_value), 8192)

    def test_fragmento_unico_mayor_que_el_limite_no_crece_el_buffer(self) -> None:
        handler = _ParserSubida(1000, 10000)
        handler.on_header_field(b"X-Largo", 0, 7)

        with self.assertRaises(HTTPException) as ctx:
            handler.on_header_value(b"a" * 9000, 0, 9000)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(handler._header_value, b"")
        self.assertEqual(len(handler._header_field), 7)

    def test_fragmentacion_muchos_callbacks_hasta_el_limite_exacto(self) -> None:
        handler = _ParserSubida(1000, 10000)
        handler.on_header_field(b"X-", 0, 2)
        handler.on_header_field(b"Largo", 0, 5)

        valor = b"a" * 8185
        for i in range(0, len(valor), 100):
            fragmento = valor[i:i + 100]
            handler.on_header_value(fragmento, 0, len(fragmento))

        self.assertEqual(len(handler._header_field) + len(handler._header_value), 8192)

        with self.assertRaises(HTTPException) as ctx:
            handler.on_header_value(b"b", 0, 1)

        self.assertEqual(ctx.exception.status_code, 400)
        # El fragmento rechazado nunca se concateno: el buffer no crecio.
        self.assertEqual(len(handler._header_field) + len(handler._header_value), 8192)

    def test_filename_con_backslash_escapado_rechazado(self) -> None:
        # En el cable, el backslash va escapado como \\ dentro de comillas;
        # el parser lo entrega como un solo '\' y el validador lo rechaza.
        handler = _ParserSubida(1000, 10000)
        body = (
            b"--TESTBOUNDARY\r\n"
            b'Content-Disposition: form-data; name="files"; filename="a\\\\b.txt"\r\n'
            b"\r\ndata\r\n--TESTBOUNDARY--\r\n"
        )

        with self.assertRaises(HTTPException) as ctx:
            self._alimentar(handler, [body])

        self.assertEqual(ctx.exception.status_code, 422)


class PterodactylErrorStatusTests(unittest.TestCase):
    def test_conserva_413_y_otros_codigos_esperados(self) -> None:
        self.assertEqual(pterodactyl_error_status(PterodactylError(413, "demasiadas entradas")), 413)
        self.assertEqual(pterodactyl_error_status(PterodactylError(400, "solicitud invalida")), 400)
        self.assertEqual(pterodactyl_error_status(PterodactylError(418, "imprevisto")), 502)


class _DbStub:
    """Devuelve siempre el servicio de prueba, sin tocar una base real."""

    def __init__(self, service: HostedService) -> None:
        self._service = service

    def get(self, model, key):  # noqa: ANN001 - firma minima para la prueba
        return self._service


def _servicio_de_prueba() -> HostedService:
    return HostedService(
        id="svc-1",
        user_id="owner-1",
        contract_id="ct-1",
        name="Bot de prueba",
        runtime="node",
        memory_limit_mib=512,
        disk_limit_gib=1,
        backup_slots=1,
        cpu_limit_percent=100,
        status="ready",
        pterodactyl_identifier="ident1",
    )


def _usuario(role: str, user_id: str = "u-1") -> User:
    return User(
        id=user_id,
        email=f"{role}@example.test",
        display_name=role,
        password_hash="x",
        role=role,
    )


class SupportPermissionMatrixTests(unittest.TestCase):
    def test_support_no_puede_operar_servicios_de_clientes(self) -> None:
        service = _servicio_de_prueba()

        with self.assertRaises(HTTPException) as ctx:
            get_operable_service(service.id, _DbStub(service), _usuario("support"))

        self.assertEqual(ctx.exception.status_code, 403)

    def test_admin_si_puede_operar_cualquier_servicio(self) -> None:
        service = _servicio_de_prueba()

        result = get_operable_service(service.id, _DbStub(service), _usuario("admin"))

        self.assertIs(result, service)

    def test_cliente_dueno_si_puede_operar_su_servicio(self) -> None:
        service = _servicio_de_prueba()

        result = get_operable_service(service.id, _DbStub(service), _usuario("customer", user_id="owner-1"))

        self.assertIs(result, service)

    def test_cliente_ajeno_recibe_404(self) -> None:
        service = _servicio_de_prueba()

        with self.assertRaises(HTTPException) as ctx:
            get_operable_service(service.id, _DbStub(service), _usuario("customer", user_id="otro"))

        self.assertEqual(ctx.exception.status_code, 404)


def _bash_exe() -> str:
    """Git Bash si existe (entiende rutas Windows); si no, el bash del PATH."""
    candidato = r"C:\Program Files\Git\bin\bash.exe"
    return candidato if os.path.exists(candidato) else "bash"


def _bash_funcional() -> bool:
    """True solo si `bash -c true` funciona (evita stubs de WSL sin distro)."""
    try:
        result = subprocess.run([_bash_exe(), "-c", "true"], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


@unittest.skipUnless(_bash_funcional(), "bash funcional no disponible en este entorno")
class PreflightScriptTests(unittest.TestCase):
    """El preflight nunca debe imprimir los valores de las claves."""

    def _run(self, content: str) -> subprocess.CompletedProcess:
        script = Path(__file__).resolve().parents[2] / "ops" / "verificar-secretos.sh"
        with tempfile.NamedTemporaryFile("wb", delete=False, suffix=".env") as handle:
            handle.write(content.encode("utf-8"))
            env_path = handle.name
        try:
            return subprocess.run(
                [_bash_exe(), str(script).replace("\\", "/"), env_path.replace("\\", "/")],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        finally:
            os.unlink(env_path)

    def test_defaults_conocidos_fallan_sin_revelar_valores(self) -> None:
        result = self._run(
            "PTERODACTYL_DB_PASSWORD=local-only-change-this-db-password\n"
            "PTERODACTYL_DB_ROOT_PASSWORD=local-only-change-this-root-password\n"
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("PTERODACTYL_DB_PASSWORD: REVISAR", result.stdout)
        self.assertIn("PTERODACTYL_DB_ROOT_PASSWORD: REVISAR", result.stdout)
        self.assertNotIn("local-only", result.stdout + result.stderr)

    def test_claves_largas_correctas_pasan_sin_revelar_valores(self) -> None:
        db_value = "una-clave-mariadb-bien-larga-123"
        root_value = "otra-clave-root-bien-larga-456"
        result = self._run(
            f"PTERODACTYL_DB_PASSWORD={db_value}\n"
            f"PTERODACTYL_DB_ROOT_PASSWORD={root_value}\n"
            "BYTEIN_PORTAL_DB_PASSWORD=una-clave-portal-bien-larga-789\n"
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD=otra-clave-admin-bien-larga-000\n"
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PTERODACTYL_DB_PASSWORD: OK", result.stdout)
        self.assertIn("PTERODACTYL_DB_ROOT_PASSWORD: OK", result.stdout)
        self.assertNotIn(db_value, result.stdout + result.stderr)
        self.assertNotIn(root_value, result.stdout + result.stderr)

    def test_corta_y_ausente_fallan(self) -> None:
        result = self._run("PTERODACTYL_DB_PASSWORD=abc123\n")

        self.assertEqual(result.returncode, 1)
        self.assertIn("PTERODACTYL_DB_PASSWORD: REVISAR", result.stdout)
        self.assertIn("PTERODACTYL_DB_ROOT_PASSWORD: REVISAR", result.stdout)
        self.assertNotIn("abc123", result.stdout + result.stderr)

    def test_crlf_y_comentario_final_no_ocultan_el_default(self) -> None:
        result = self._run(
            "PTERODACTYL_DB_PASSWORD=local-only-change-this-db-password # temporal\r\n"
            "PTERODACTYL_DB_ROOT_PASSWORD=otra-clave-root-bien-larga-456\r\n"
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("PTERODACTYL_DB_PASSWORD: REVISAR", result.stdout)
        self.assertIn("PTERODACTYL_DB_ROOT_PASSWORD: OK", result.stdout)
        self.assertNotIn("local-only", result.stdout + result.stderr)

    def test_variables_duplicadas_gana_la_ultima_definicion(self) -> None:
        bad_last = self._run(
            "PTERODACTYL_DB_PASSWORD=una-clave-mariadb-bien-larga-123\n"
            "PTERODACTYL_DB_PASSWORD=local-only-change-this-db-password\n"
            "PTERODACTYL_DB_ROOT_PASSWORD=otra-clave-root-bien-larga-456\n"
        )
        self.assertEqual(bad_last.returncode, 1)
        self.assertIn("PTERODACTYL_DB_PASSWORD: REVISAR", bad_last.stdout)

        good_last = self._run(
            "PTERODACTYL_DB_PASSWORD=local-only-change-this-db-password\n"
            "PTERODACTYL_DB_PASSWORD=una-clave-mariadb-bien-larga-123\n"
            "PTERODACTYL_DB_ROOT_PASSWORD=otra-clave-root-bien-larga-456\n"
            "BYTEIN_PORTAL_DB_PASSWORD=una-clave-portal-bien-larga-789\n"
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD=otra-clave-admin-bien-larga-000\n"
        )
        self.assertEqual(good_last.returncode, 0, good_last.stdout + good_last.stderr)
        self.assertIn("PTERODACTYL_DB_PASSWORD: OK", good_last.stdout)

    def test_defaults_del_portal_fallan_sin_revelar_valores(self) -> None:
        result = self._run(
            "PTERODACTYL_DB_PASSWORD=una-clave-mariadb-bien-larga-123\n"
            "PTERODACTYL_DB_ROOT_PASSWORD=otra-clave-root-bien-larga-456\n"
            "BYTEIN_PORTAL_DB_PASSWORD=local-only-change-this-portal-db-password\n"
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD=local-only-change-this-admin-password\n"
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("PTERODACTYL_DB_PASSWORD: OK", result.stdout)
        self.assertIn("BYTEIN_PORTAL_DB_PASSWORD: REVISAR", result.stdout)
        self.assertIn("BYTEIN_BOOTSTRAP_ADMIN_PASSWORD: REVISAR", result.stdout)
        self.assertNotIn("local-only", result.stdout + result.stderr)

    def test_todas_fuertes_y_modo_development_informado(self) -> None:
        result = self._run(
            "PTERODACTYL_DB_PASSWORD=una-clave-mariadb-bien-larga-123\n"
            "PTERODACTYL_DB_ROOT_PASSWORD=otra-clave-root-bien-larga-456\n"
            "BYTEIN_PORTAL_DB_PASSWORD=una-clave-portal-bien-larga-789\n"
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD=otra-clave-admin-bien-larga-000\n"
            "BYTEIN_RUNTIME_ENV=development\n"
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("BYTEIN_PORTAL_DB_PASSWORD: OK", result.stdout)
        self.assertIn("BYTEIN_RUNTIME_ENV: development", result.stdout)
        self.assertNotIn("una-clave-portal", result.stdout + result.stderr)

    def test_modo_invalido_es_revisar(self) -> None:
        result = self._run(
            "PTERODACTYL_DB_PASSWORD=una-clave-mariadb-bien-larga-123\n"
            "PTERODACTYL_DB_ROOT_PASSWORD=otra-clave-root-bien-larga-456\n"
            "BYTEIN_PORTAL_DB_PASSWORD=una-clave-portal-bien-larga-789\n"
            "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD=otra-clave-admin-bien-larga-000\n"
            "BYTEIN_RUNTIME_ENV=staging\n"
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("BYTEIN_RUNTIME_ENV: REVISAR", result.stdout)


@unittest.skipUnless(_bash_funcional(), "bash funcional no disponible en este entorno")
class MariaDBEntrypointTests(unittest.TestCase):
    """El wrapper debe bloquear defaults/cortas en produccion sin revelar valores."""

    def _run_wrapper(self, env_overrides: dict, args: list) -> subprocess.CompletedProcess:
        wrapper = Path(__file__).resolve().parents[2] / "ops" / "mariadb-entrypoint.sh"
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "official-stub.sh"
            stub.write_text('#!/bin/bash\necho "DELEGADO:$*"\n', encoding="utf-8")
            env = dict(os.environ)
            for clave in (
                "MARIADB_PASSWORD", "MYSQL_PASSWORD", "MARIADB_ROOT_PASSWORD",
                "MYSQL_ROOT_PASSWORD", "MARIADB_PASSWORD_FILE", "MYSQL_PASSWORD_FILE",
                "MARIADB_ROOT_PASSWORD_FILE", "MYSQL_ROOT_PASSWORD_FILE",
                "MARIADB_RANDOM_ROOT_PASSWORD", "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD",
                "BYTEIN_RUNTIME_ENV",
            ):
                env.pop(clave, None)
            env["BYTEIN_OFFICIAL_ENTRYPOINT"] = str(stub).replace("\\", "/")
            env.update(env_overrides)
            git_bin = os.path.dirname(_bash_exe())
            if os.path.exists(os.path.join(git_bin, "bash.exe")):
                env["PATH"] = git_bin + os.pathsep + env.get("PATH", "")
            return subprocess.run(
                [_bash_exe(), str(wrapper).replace("\\", "/"), *args],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
                env=env,
            )

    def test_produccion_bloquea_default_sin_delegar(self) -> None:
        result = self._run_wrapper(
            {
                "MARIADB_PASSWORD": "local-only-change-this-db-password",
                "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
            },
            ["--default-authentication-plugin=mysql_native_password"],
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("MARIADB_PASSWORD", result.stderr)
        self.assertNotIn("DELEGADO", result.stdout)
        self.assertNotIn("local-only-change-this-db-password", result.stdout + result.stderr)

    def test_produccion_bloquea_clave_corta_y_ausente(self) -> None:
        corta = self._run_wrapper(
            {
                "MARIADB_PASSWORD": "una-clave-mariadb-bien-larga-123",
                "MARIADB_ROOT_PASSWORD": "corta123",
            },
            ["mariadbd"],
        )
        self.assertEqual(corta.returncode, 1)
        self.assertIn("MARIADB_ROOT_PASSWORD", corta.stderr)
        self.assertNotIn("corta123", corta.stdout + corta.stderr)

        ausente = self._run_wrapper(
            {"MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456"},
            ["mariadbd"],
        )
        self.assertEqual(ausente.returncode, 1)
        self.assertIn("MARIADB_PASSWORD", ausente.stderr)

    def test_produccion_delega_con_argumentos_intactos(self) -> None:
        result = self._run_wrapper(
            {
                "MARIADB_PASSWORD": "una-clave-mariadb-bien-larga-123",
                "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
            },
            ["--default-authentication-plugin=mysql_native_password"],
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DELEGADO:--default-authentication-plugin=mysql_native_password", result.stdout)

    def test_desarrollo_avisa_y_delega(self) -> None:
        result = self._run_wrapper(
            {
                "BYTEIN_RUNTIME_ENV": "development",
                "MARIADB_PASSWORD": "local-only-change-this-db-password",
                "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
            },
            ["mariadbd"],
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DELEGADO", result.stdout)
        self.assertIn("MARIADB_PASSWORD", result.stderr)
        self.assertNotIn("local-only-change-this-db-password", result.stdout + result.stderr)

    def test_ayuda_delega_sin_chequear(self) -> None:
        result = self._run_wrapper(
            {"MARIADB_PASSWORD": "local-only-change-this-db-password"},
            ["--help"],
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DELEGADO:--help", result.stdout)

    def test_alias_mysql_y_archivo_file(self) -> None:
        alias = self._run_wrapper(
            {
                "MYSQL_PASSWORD": "local-only-change-this-db-password",
                "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
            },
            ["mariadbd"],
        )
        self.assertEqual(alias.returncode, 1)
        self.assertIn("MARIADB_PASSWORD", alias.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "db-password.txt"
            secret.write_text("una-clave-desde-archivo-bien-larga\n", encoding="utf-8")
            desde_archivo = self._run_wrapper(
                {
                    "MARIADB_PASSWORD_FILE": str(secret).replace("\\", "/"),
                    "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
                },
                ["mariadbd"],
            )
        self.assertEqual(desde_archivo.returncode, 0, desde_archivo.stdout + desde_archivo.stderr)
        self.assertIn("DELEGADO", desde_archivo.stdout)

    def test_precedencia_mariadb_file_sobre_mysql_directo(self) -> None:
        # Precedencia oficial: MARIADB_PASSWORD_FILE gana a MYSQL_PASSWORD
        # directo, aunque este ultimo contenga el default conocido.
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "db-password.txt"
            secret.write_text("una-clave-desde-archivo-bien-larga\n", encoding="utf-8")
            result = self._run_wrapper(
                {
                    "MYSQL_PASSWORD": "local-only-change-this-db-password",
                    "MARIADB_PASSWORD_FILE": str(secret).replace("\\", "/"),
                    "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
                },
                ["mariadbd"],
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DELEGADO", result.stdout)
        self.assertNotIn("local-only-change-this-db-password", result.stdout + result.stderr)
        self.assertNotIn("una-clave-desde-archivo", result.stdout + result.stderr)

    def test_archivo_file_con_defecto_bloquea(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "db-password.txt"
            secret.write_text("local-only-change-this-db-password\n", encoding="utf-8")
            result = self._run_wrapper(
                {
                    "MARIADB_PASSWORD_FILE": str(secret).replace("\\", "/"),
                    "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
                },
                ["mariadbd"],
            )

        self.assertEqual(result.returncode, 1)
        self.assertIn("MARIADB_PASSWORD", result.stderr)
        self.assertNotIn("DELEGADO", result.stdout)
        self.assertNotIn("local-only-change-this-db-password", result.stdout + result.stderr)

    def test_runtime_con_espacios_es_development(self) -> None:
        result = self._run_wrapper(
            {
                "BYTEIN_RUNTIME_ENV": "  Development  ",
                "MARIADB_PASSWORD": "local-only-change-this-db-password",
                "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
            },
            ["mariadbd"],
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DELEGADO", result.stdout)
        self.assertIn("MARIADB_PASSWORD", result.stderr)
        self.assertNotIn("local-only-change-this-db-password", result.stdout + result.stderr)

    def test_runtime_invalido_es_production_con_aviso(self) -> None:
        fuerte = self._run_wrapper(
            {
                "BYTEIN_RUNTIME_ENV": "staging",
                "MARIADB_PASSWORD": "una-clave-mariadb-bien-larga-123",
                "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
            },
            ["mariadbd"],
        )
        self.assertEqual(fuerte.returncode, 0, fuerte.stdout + fuerte.stderr)
        self.assertIn("BYTEIN_RUNTIME_ENV no valido", fuerte.stderr)
        self.assertIn("DELEGADO", fuerte.stdout)
        self.assertNotIn("una-clave-mariadb", fuerte.stdout + fuerte.stderr)

        defecto = self._run_wrapper(
            {
                "BYTEIN_RUNTIME_ENV": "staging",
                "MARIADB_PASSWORD": "local-only-change-this-db-password",
                "MARIADB_ROOT_PASSWORD": "otra-clave-root-bien-larga-456",
            },
            ["mariadbd"],
        )
        self.assertEqual(defecto.returncode, 1)
        self.assertIn("BYTEIN_RUNTIME_ENV no valido", defecto.stderr)
        self.assertNotIn("DELEGADO", defecto.stdout)
        self.assertNotIn("local-only-change-this-db-password", defecto.stdout + defecto.stderr)


if __name__ == "__main__":
    unittest.main()
