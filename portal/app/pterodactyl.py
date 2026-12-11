from __future__ import annotations

import os
import re
import secrets
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import quote, urlparse

import httpx


class PterodactylError(RuntimeError):
    def __init__(self, status_code: int, message: str, kind: str = "http"):
        super().__init__(message)
        self.status_code = status_code
        # Origen del fallo para auditoria: http (respuesta de Wings),
        # timeout o communication. No altera los codigos HTTP existentes.
        self.kind = kind


def _normalizar_host_confiable(entry: str) -> str:
    """Normaliza una entrada de host confiable a 'host' o 'host:puerto'.

    Acepta hosts desnudos, 'host:puerto', URLs completas y la forma IPv6 con
    corchetes ('[::1]:8080' -> '::1:8080', igual que urlparse.hostname).
    Quita un punto final del hostname. Devuelve '' si no hay host usable.
    """
    texto = entry.strip().lower()
    if not texto:
        return ""

    if "://" in texto:
        parsed_entry = urlparse(texto)
        host = (parsed_entry.hostname or "").lower()
        if host.endswith("."):
            host = host[:-1]
        return f"{host}:{parsed_entry.port}" if parsed_entry.port else host

    if texto.startswith("["):
        cierre = texto.find("]")
        if cierre != -1:
            host = texto[1:cierre]
            if host.endswith("."):
                host = host[:-1]
            return f"{host}{texto[cierre + 1:]}"

    if ".:" in texto:
        return texto.replace(".:", ":", 1)
    if texto.endswith("."):
        return texto[:-1]
    return texto


@dataclass(frozen=True)
class PterodactylSettings:
    internal_url: str
    public_url: str
    application_api_key: str
    location_id: int
    nest_id: int
    nodejs_egg_id: int
    python_egg_id: int
    cpu_percent: int = 100
    io_weight: int = 500

    @classmethod
    def from_env(cls) -> PterodactylSettings | None:
        api_key = os.getenv("BYTEIN_PTERODACTYL_APPLICATION_API_KEY", "").strip()
        ids = [
            os.getenv("BYTEIN_PTERODACTYL_LOCATION_ID", "").strip(),
            os.getenv("BYTEIN_PTERODACTYL_NEST_ID", "").strip(),
            os.getenv("BYTEIN_PTERODACTYL_NODEJS_EGG_ID", "").strip(),
            os.getenv("BYTEIN_PTERODACTYL_PYTHON_EGG_ID", "").strip(),
        ]
        if not api_key or not all(ids):
            return None
        try:
            location_id, nest_id, nodejs_egg_id, python_egg_id = (int(value) for value in ids)
            cpu_percent = int(os.getenv("BYTEIN_PTERODACTYL_CPU_PERCENT", "100"))
            io_weight = int(os.getenv("BYTEIN_PTERODACTYL_IO_WEIGHT", "500"))
        except ValueError as error:
            raise RuntimeError("Los IDs y límites de Pterodactyl deben ser números enteros.") from error
        if min(location_id, nest_id, nodejs_egg_id, python_egg_id) < 1:
            raise RuntimeError("Los IDs de Pterodactyl deben ser mayores que cero.")
        if not 1 <= cpu_percent <= 6400 or not 10 <= io_weight <= 1000:
            raise RuntimeError("Los límites de CPU o IO de Pterodactyl están fuera de rango.")
        return cls(
            internal_url=os.getenv("BYTEIN_PTERODACTYL_INTERNAL_URL", "http://panel").rstrip("/"),
            public_url=os.getenv("BYTEIN_PTERODACTYL_PUBLIC_URL", "http://localhost:8081").rstrip("/"),
            application_api_key=api_key,
            location_id=location_id,
            nest_id=nest_id,
            nodejs_egg_id=nodejs_egg_id,
            python_egg_id=python_egg_id,
            cpu_percent=cpu_percent,
            io_weight=io_weight,
        )


class PterodactylClient:
    def __init__(self, settings: PterodactylSettings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.client = httpx.Client(
            base_url=settings.internal_url,
            headers={
                "Authorization": f"Bearer {settings.application_api_key}",
                "Accept": "application/vnd.pterodactyl.v1+json",
                "Content-Type": "application/json",
            },
            timeout=httpx.Timeout(30, connect=5),
            transport=transport,
        )

    def close(self) -> None:
        self.client.close()

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        try:
            response = self.client.request(method, f"/api/application/{path.lstrip('/')}", json=payload)
        except httpx.TimeoutException as error:
            raise PterodactylError(504, "Pterodactyl tardó demasiado en responder.") from error
        except httpx.HTTPError as error:
            raise PterodactylError(502, "No se pudo conectar con Pterodactyl.") from error
        if response.status_code == 204:
            return {}
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.is_error:
            errors = body.get("errors") or []
            detail = errors[0].get("detail") if errors and isinstance(errors[0], dict) else None
            raise PterodactylError(response.status_code, detail or "Pterodactyl rechazó la operación.")
        return body

    def ensure_user(self, external_id: str, email: str, display_name: str) -> int:
        try:
            data = self._request("GET", f"/users/external/{quote(external_id, safe='')}")
            return int(data["attributes"]["id"])
        except PterodactylError as error:
            if error.status_code != 404:
                raise

        name_parts = display_name.strip().split(None, 1)
        first_name = name_parts[0][:191] if name_parts else "ByteIN"
        last_name = name_parts[1][:191] if len(name_parts) > 1 else "Customer"
        username_base = re.sub(r"[^a-z0-9_.-]", "", email.split("@", 1)[0].lower())[:24] or "customer"
        payload = {
            "external_id": external_id,
            "email": email,
            "username": f"{username_base}-{uuid.uuid4().hex[:8]}",
            "first_name": first_name,
            "last_name": last_name,
            "password": secrets.token_urlsafe(32),
            "root_admin": False,
            "language": "en",
        }
        created = self._request("POST", "/users", payload)
        return int(created["attributes"]["id"])

    def _egg_configuration(self, runtime: str) -> tuple[int, str, str, dict[str, str]]:
        if runtime == "node":
            egg_id = self.settings.nodejs_egg_id
        elif runtime == "python":
            egg_id = self.settings.python_egg_id
        else:
            raise PterodactylError(422, "El runtime solicitado no está disponible.")
        response = self._request("GET", f"/nests/{self.settings.nest_id}/eggs/{egg_id}?include=variables")
        egg = response.get("attributes", {})
        images = egg.get("docker_images") or {}
        if not images:
            raise PterodactylError(409, "El Egg seleccionado no tiene una imagen Docker.")
        image = next(iter(images.values()))
        environment: dict[str, str] = {}
        variables = egg.get("relationships", {}).get("variables", {}).get("data", [])
        for variable in variables:
            attributes = variable.get("attributes", {})
            key = attributes.get("env_variable")
            default = attributes.get("default_value")
            rules = attributes.get("rules", "")
            if key:
                if default is None and "required" in rules:
                    raise PterodactylError(409, f"El Egg requiere configurar la variable {key} antes de aprovisionar.")
                environment[key] = "" if default is None else str(default)
        return egg_id, str(image), str(egg.get("startup", "")), environment

    def ensure_server(
        self,
        external_id: str,
        user_id: int,
        name: str,
        runtime: str,
        memory_mib: int,
        disk_gib: int,
        backup_slots: int,
        cpu_percent: int | None = None,
    ) -> dict:
        try:
            existing = self._request("GET", f"/servers/external/{quote(external_id, safe='')}")["attributes"]
            if int(existing.get("user", 0)) != user_id:
                raise PterodactylError(409, "El servidor ya está vinculado a otra cuenta Pterodactyl.")
            return self._serialize_server(existing)
        except PterodactylError as error:
            if error.status_code != 404:
                raise

        egg_id, image, startup, environment = self._egg_configuration(runtime)
        payload = {
            "external_id": external_id,
            "name": name,
            "user": user_id,
            "egg": egg_id,
            "docker_image": image,
            "startup": startup,
            "environment": environment,
            "limits": {
                "memory": memory_mib,
                "swap": 0,
                "disk": disk_gib * 1024,
                "io": self.settings.io_weight,
                "cpu": cpu_percent if cpu_percent is not None else self.settings.cpu_percent,
                "threads": None,
            },
            "feature_limits": {"databases": 0, "allocations": 1, "backups": backup_slots},
            "deploy": {"locations": [self.settings.location_id], "dedicated_ip": False, "port_range": []},
            "start_on_completion": False,
        }
        created = self._request("POST", "/servers", payload)
        return self._serialize_server(created.get("attributes", {}))

    def set_server_suspended(self, server_id: int, suspended: bool) -> None:
        action = "suspend" if suspended else "unsuspend"
        self._request("POST", f"/servers/{server_id}/{action}")

    def delete_server_by_external_id(self, external_id: str) -> bool:
        try:
            response = self._request("GET", f"/servers/external/{quote(external_id, safe='')}")
        except PterodactylError as error:
            if error.status_code == 404:
                return False
            raise
        server_id = int(response["attributes"]["id"])
        try:
            self._request("DELETE", f"/servers/{server_id}")
        except PterodactylError as error:
            if error.status_code != 404:
                raise
        return True

    def _serialize_server(self, server: dict) -> dict:
        identifier = str(server.get("identifier", ""))
        return {
            "server_id": int(server["id"]),
            "identifier": identifier,
            "url": f"{self.settings.public_url}/server/{identifier}",
        }


# Operaciones exactas (metodo, endpoint) que el portal puede delegar en la
# Client API. Cualquier otra combinacion se rechaza antes de llamar al panel:
# la clave privilegiada nunca debe poder usarse para endpoints arbitrarios.
CLIENT_API_ALLOWED_OPERATIONS = frozenset({
    ("GET", "resources"),
    ("GET", "startup"),
    ("GET", "websocket"),
    ("POST", "power"),
    ("GET", "files"),
    ("GET", "files/contents"),
    ("GET", "files/upload"),
    ("POST", "files/write"),
    ("POST", "files/create-folder"),
    ("POST", "files/delete"),
    ("POST", "files/decompress"),
    ("GET", "backups"),
    ("POST", "backups"),
    ("PUT", "startup/variable"),
})


class PterodactylClientApi:
    """Server-side proxy for customer server operations; its privileged key never leaves this process."""

    def __init__(
        self,
        internal_url: str,
        api_key: str,
        transport: httpx.BaseTransport | None = None,
        trusted_upload_hosts: Iterable[str] | None = None,
    ):
        self.client = httpx.Client(
            base_url=f"{internal_url.rstrip('/')}/api/client",
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/vnd.pterodactyl.v1+json"},
            timeout=httpx.Timeout(30, connect=5),
            transport=transport,
        )
        self.upload_client = httpx.Client(
            timeout=httpx.Timeout(300, connect=10),
            follow_redirects=False,
            transport=transport,
        )
        # Destinos confiables para las URLs firmadas de subida (SSRF): el host
        # del propio panel mas los Wings declarados explicitamente.
        self._trusted_upload_hosts: set[str] = set()
        candidates: list[str] = [urlparse(internal_url).hostname or ""]
        candidates.extend(trusted_upload_hosts or [])
        candidates.extend(os.getenv("BYTEIN_TRUSTED_UPLOAD_HOSTS", "").split(","))
        for candidate in candidates:
            try:
                entry = _normalizar_host_confiable(candidate)
            except ValueError:
                continue  # Entrada invalida en la allowlist: se ignora (fail-closed).
            if entry:
                self._trusted_upload_hosts.add(entry)

    @classmethod
    def from_env(cls) -> PterodactylClientApi | None:
        api_key = os.getenv("BYTEIN_PTERODACTYL_CLIENT_API_KEY", "").strip()
        if not api_key:
            return None
        return cls(os.getenv("BYTEIN_PTERODACTYL_INTERNAL_URL", "http://panel"), api_key)

    def close(self) -> None:
        self.client.close()
        self.upload_client.close()

    def request(self, method: str, identifier: str, endpoint: str, *, params: dict | None = None, payload: dict | None = None, content: str | None = None):
        normalized_method = method.upper()
        normalized_endpoint = endpoint.strip().lstrip("/")
        if (normalized_method, normalized_endpoint) not in CLIENT_API_ALLOWED_OPERATIONS:
            raise PterodactylError(403, "Operacion de Pterodactyl no permitida por el portal.")
        try:
            response = self.client.request(normalized_method, f"servers/{quote(identifier, safe='')}/{normalized_endpoint}", params=params, json=payload, content=content)
        except httpx.TimeoutException as error:
            raise PterodactylError(504, "Pterodactyl tardó demasiado en responder.", kind="timeout") from error
        except httpx.HTTPError as error:
            raise PterodactylError(502, "No se pudo conectar con Pterodactyl.", kind="communication") from error
        if response.status_code == 204:
            return {}
        if response.is_error:
            try:
                errors = response.json().get("errors") or []
                detail = errors[0].get("detail") if errors and isinstance(errors[0], dict) else None
            except (ValueError, AttributeError):
                detail = None
            raise PterodactylError(response.status_code, detail or "Pterodactyl rechazó la operación.")
        content_type = response.headers.get("content-type", "")
        return response.json() if "json" in content_type else response.text

    def upload_file(self, identifier: str, filename: str, file_obj, directory: str, content_type: str | None = None) -> None:
        signed = self.request("GET", identifier, "files/upload")
        try:
            upload_url = signed["attributes"]["url"]
            try:
                parsed = urlparse(upload_url)
                hostname = (parsed.hostname or "").lower()
                port = parsed.port
            except ValueError:
                raise PterodactylError(502, "Pterodactyl devolvió una dirección de subida inválida.")
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise PterodactylError(502, "Pterodactyl devolvió una dirección de subida inválida.")
            if parsed.username or parsed.password:
                raise PterodactylError(502, "Pterodactyl devolvió una dirección de subida con credenciales incrustadas.")
            if hostname.endswith("."):
                hostname = hostname[:-1]
            host_with_port = f"{hostname}:{port}" if port else hostname
            if not hostname or (hostname not in self._trusted_upload_hosts and host_with_port not in self._trusted_upload_hosts):
                raise PterodactylError(502, "Pterodactyl devolvió una dirección de subida no confiable.")
            # Do not forward the privileged Client API Authorization header to Wings.
            response = self.upload_client.post(
                upload_url,
                params={"directory": directory},
                files={"files": (filename, file_obj, content_type or "application/octet-stream")},
            )
        except KeyError as error:
            raise PterodactylError(502, "Pterodactyl no devolvió la dirección de subida.") from error
        except httpx.TimeoutException as error:
            raise PterodactylError(504, "La carga de archivos tardó demasiado en responder.", kind="timeout") from error
        except httpx.HTTPError as error:
            raise PterodactylError(502, "No se pudo conectar con Wings para subir el archivo.", kind="communication") from error
        if not 200 <= response.status_code < 300:
            try:
                detail = response.json().get("error")
            except (ValueError, AttributeError):
                detail = None
            raise PterodactylError(
                response.status_code if response.status_code >= 400 else 502,
                detail or "Wings rechazó la subida del archivo.",
            )


def make_pterodactyl_client_api() -> PterodactylClientApi | None:
    return PterodactylClientApi.from_env()


def make_pterodactyl_client() -> PterodactylClient | None:
    settings = PterodactylSettings.from_env()
    return PterodactylClient(settings) if settings is not None else None
