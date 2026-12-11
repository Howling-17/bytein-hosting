from __future__ import annotations

import calendar
import asyncio
import hashlib
import html
import json
import logging
import os
import re
import secrets
import tempfile
import uuid
from urllib.parse import urlsplit
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

try:
    # python-multipart fijado expone el paquete como python_multipart.
    from python_multipart.multipart import MultipartParseError, MultipartParser, parse_options_header
except ImportError:  # Nombre antiguo del paquete.
    from multipart.multipart import MultipartParseError, MultipartParser, parse_options_header

from app.database import SessionLocal
from app.migrations import upgrade_schema
from app.models import (
    AuditEvent,
    AuthThrottle,
    Contract,
    EmailVerificationToken,
    HostedService,
    PasswordResetToken,
    PaymentProof,
    Plan,
    SupportMessage,
    SupportTicket,
    User,
    UserSession,
    VerifiedEmail,
    utc_now,
)
from app.mailer import send_portal_email
from app.pterodactyl import PterodactylClient, PterodactylError, PterodactylSettings, make_pterodactyl_client, make_pterodactyl_client_api


logger = logging.getLogger(__name__)
password_hasher = PasswordHasher()
SESSION_COOKIE = "bytein_hosting_session"
SESSION_TTL = timedelta(hours=12)
STATIC_DIR = Path(__file__).parent / "static"


class RegisterRequest(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=2, max_length=80)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("display_name")
    @classmethod
    def clean_display_name(cls, value: str) -> str:
        name = value.strip()
        if len(name) < 2:
            raise ValueError("El nombre debe tener al menos 2 caracteres.")
        return name


class LoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class ServicePowerRequest(BaseModel):
    signal: Literal["start", "stop", "restart", "kill"]


class ServiceFileWriteRequest(BaseModel):
    file: str = Field(min_length=1, max_length=1024)
    content: str = Field(max_length=2_000_000)


class ServiceFolderRequest(BaseModel):
    root: str = Field(default="/", max_length=1024)
    name: str = Field(min_length=1, max_length=255)


class ServiceFileDeleteRequest(BaseModel):
    root: str = Field(default="/", max_length=1024)
    files: list[str] = Field(min_length=1, max_length=100)


class ServiceExtractArchiveRequest(BaseModel):
    root: str = Field(default="/", max_length=1024)
    file: str = Field(min_length=1, max_length=1024)


class ServiceStartupVariableRequest(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    value: str = Field(max_length=4096)


class EmailRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class PasswordResetComplete(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=12, max_length=128)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class StaffInviteRequest(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=2, max_length=80)
    role: Literal["support", "admin"] = "support"

    @field_validator("email")
    @classmethod
    def normalize_invite_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("display_name")
    @classmethod
    def trim_staff_name(cls, value: str) -> str:
        return value.strip()


class UserActiveUpdate(BaseModel):
    is_active: bool


class UserRoleUpdate(BaseModel):
    role: Literal["customer", "support", "admin"]


class SupportTicketCreate(BaseModel):
    subject: str = Field(min_length=3, max_length=120)
    body: str = Field(min_length=1, max_length=8000)


class SupportMessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=8000)


class SupportTicketStatusUpdate(BaseModel):
    status: Literal["open", "waiting_customer", "waiting_support", "resolved", "closed"]


class SupportTicketAssign(BaseModel):
    assigned_to: str | None = Field(default=None, max_length=36)


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class PlanCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    service_slots: int = Field(ge=1, le=100)
    memory_limit_mib: int = Field(ge=128, le=65_536)
    disk_limit_gib: int = Field(ge=1, le=1_000)
    backup_slots: int = Field(ge=0, le=100)
    cpu_limit_percent: int = Field(default=100, ge=1, le=6400)
    monthly_price_cents: int = Field(ge=0, le=100_000_000)
    currency: str = Field(default="USD", min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    duration_months: int = Field(default=1, ge=1, le=24)

    @field_validator("name", "description")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    service_slots: int | None = Field(default=None, ge=1, le=100)
    memory_limit_mib: int | None = Field(default=None, ge=128, le=65_536)
    disk_limit_gib: int | None = Field(default=None, ge=1, le=1_000)
    backup_slots: int | None = Field(default=None, ge=0, le=100)
    cpu_limit_percent: int | None = Field(default=None, ge=1, le=6400)
    monthly_price_cents: int | None = Field(default=None, ge=0, le=100_000_000)
    currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    duration_months: int | None = Field(default=None, ge=1, le=24)
    is_active: bool | None = None


class ContractStatusUpdate(BaseModel):
    status: Literal["active", "suspended", "cancelled", "expired"]


class ContractCapacityUpdate(BaseModel):
    extra_service_slots: int = Field(ge=0, le=100)


class ContractRequest(BaseModel):
    plan_id: str = Field(min_length=1, max_length=36)


class HostedServiceCreate(BaseModel):
    contract_id: str = Field(min_length=1, max_length=36)
    name: str = Field(min_length=2, max_length=80)
    runtime: Literal["node", "python"]

    @field_validator("name")
    @classmethod
    def trim_name(cls, value: str) -> str:
        name = value.strip()
        if len(name) < 2:
            raise ValueError("El nombre debe tener al menos 2 caracteres.")
        return name


class PaymentProofReview(BaseModel):
    status: Literal["accepted", "rejected"]
    note: str = Field(default="", max_length=500)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def request_throttle_key(scope: str, request: Request, identity: str = "") -> str:
    address = request.client.host if request.client else "unknown"
    return hash_token(f"{scope}:{address}:{identity.strip().lower()}")


def check_throttle(db: Session, key: str) -> None:
    row = db.get(AuthThrottle, key)
    if row and row.blocked_until and as_utc(row.blocked_until) > utc_now():
        raise HTTPException(status_code=429, detail="Demasiados intentos. Espera unos minutos antes de volver a probar.")


def record_throttled_attempt(db: Session, key: str, *, limit: int, window: timedelta) -> None:
    now = utc_now()
    row = db.get(AuthThrottle, key)
    if row is None:
        row = AuthThrottle(key=key, failures=0, window_started_at=now)
        db.add(row)
    elif as_utc(row.window_started_at) + window <= now:
        row.failures = 0
        row.window_started_at = now
        row.blocked_until = None
    row.failures += 1
    if row.failures >= limit:
        row.blocked_until = now + window
    db.commit()
    if row.blocked_until and as_utc(row.blocked_until) > now:
        raise HTTPException(status_code=429, detail="Demasiados intentos. Espera unos minutos antes de volver a probar.")


def clear_throttle(db: Session, key: str) -> None:
    row = db.get(AuthThrottle, key)
    if row:
        db.delete(row)
        db.commit()


def issue_one_time_token(db: Session, model, user_id: str, lifetime: timedelta) -> str:
    db.execute(model.__table__.delete().where(model.user_id == user_id))
    token = secrets.token_urlsafe(36)
    db.add(model(token_hash=hash_token(token), user_id=user_id, expires_at=utc_now() + lifetime))
    return token


def email_link(fragment_key: str, token: str) -> str:
    base_url = os.getenv("BYTEIN_PORTAL_BASE_URL", "http://localhost:8090").rstrip("/")
    return f"{base_url}/#{fragment_key}={token}"


def add_calendar_months(value: datetime, months: int) -> datetime:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def money_amount(amount_cents: int, currency: str) -> str:
    return f"{amount_cents / 100:.2f} {currency}"


def write_audit(db: Session, actor_id: str | None, action: str, target_id: str, details: dict) -> None:
    db.add(AuditEvent(actor_id=actor_id, action=action, target_id=target_id, details=json.dumps(details, sort_keys=True)))


# Valores por defecto que estuvieron publicados en .env.example/docker-compose.
# Nunca deben usarse en produccion: son conocidos por cualquiera que lea el repo.
KNOWN_DEFAULT_PASSWORDS = frozenset({
    "local-only-change-this-db-password",
    "local-only-change-this-root-password",
    "local-only-change-this-portal-db-password",
    "local-only-change-this-admin-password",
})


def _runtime_env() -> str:
    """Entorno de ejecucion: production por defecto (fail-closed)."""
    mode = os.getenv("BYTEIN_RUNTIME_ENV", "production").strip().lower()
    return mode if mode in {"production", "development"} else "production"


def validate_startup_config() -> list[str]:
    """Valida la configuracion de arranque segun el entorno.

    production (por defecto, tambien ante valores invalidos): bloquea el
    arranque con RuntimeError si hay credenciales por defecto conocidas o
    HTTPS sin cookie Secure. development (explicito, solo local): solo
    registra avisos, para no romper el desarrollo con Mailpit/HTTP.
    Devuelve los nombres de las variables con problema (nunca sus valores).
    """
    strict = _runtime_env() == "production"
    warnings: list[str] = []

    raw_mode = os.getenv("BYTEIN_RUNTIME_ENV", "").strip().lower()
    if raw_mode and raw_mode not in {"production", "development"}:
        warnings.append("BYTEIN_RUNTIME_ENV")
        logger.error("BYTEIN_RUNTIME_ENV no es valido; se aplica el modo production (fail-closed).")

    for name in ("BYTEIN_PORTAL_DB_PASSWORD", "BYTEIN_BOOTSTRAP_ADMIN_PASSWORD"):
        value = os.getenv(name, "")
        if value in KNOWN_DEFAULT_PASSWORDS:
            warnings.append(name)
            logger.error(
                "Configuracion insegura: %s usa un valor por defecto conocido del repo. "
                "Rotalo por una clave segura antes de desplegar en produccion.",
                name,
            )
        elif value and len(value) < 16:
            # Longitud minima en produccion (16). Sin valor se omite: el
            # arranque ya falla por conexion/ausencia donde corresponda.
            warnings.append(name)
            logger.error(
                "Configuracion insegura: %s es demasiado corta (minimo 16 caracteres en produccion).",
                name,
            )

    base_url = os.getenv("BYTEIN_PORTAL_BASE_URL", "").strip().lower()
    cookie_secure = os.getenv("BYTEIN_COOKIE_SECURE", "true").strip().lower() == "true"
    if base_url.startswith("https://") and not cookie_secure:
        warnings.append("BYTEIN_COOKIE_SECURE")
        logger.error(
            "Configuracion insegura: BYTEIN_PORTAL_BASE_URL es HTTPS pero "
            "BYTEIN_COOKIE_SECURE no es true. Las cookies de sesion viajarian sin Secure."
        )

    if strict and warnings:
        raise RuntimeError(
            "Configuracion insegura en produccion: "
            + ", ".join(sorted(set(warnings)))
            + ". Corrige el entorno (o usa BYTEIN_RUNTIME_ENV=development solo en local) antes de arrancar."
        )

    return warnings


def bootstrap_admin(db: Session) -> None:
    email = os.getenv("BYTEIN_BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
    password = os.getenv("BYTEIN_BOOTSTRAP_ADMIN_PASSWORD", "")
    if not email or len(password) < 12:
        raise RuntimeError("Define BYTEIN_BOOTSTRAP_ADMIN_EMAIL y una BYTEIN_BOOTSTRAP_ADMIN_PASSWORD de al menos 12 caracteres.")
    existing = db.scalar(select(User).where(User.email == email))
    if existing:
        if existing.role != "admin":
            raise RuntimeError("El correo configurado para el administrador ya pertenece a una cuenta de cliente.")
        if db.get(VerifiedEmail, existing.id) is None:
            db.add(VerifiedEmail(user_id=existing.id))
            db.commit()
        return
    if password in KNOWN_DEFAULT_PASSWORDS:
        raise RuntimeError(
            "La contrasena inicial del administrador usa un valor por defecto conocido del repo. "
            "Define una clave segura en BYTEIN_BOOTSTRAP_ADMIN_PASSWORD."
        )
    user = User(email=email, display_name="Administración ByteIN", password_hash=password_hasher.hash(password), role="admin")
    db.add(user)
    db.flush()
    db.add(VerifiedEmail(user_id=user.id))
    db.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Validar ANTES de cualquier efecto secundario (migraciones/bootstrap):
    # en produccion, una configuracion insegura debe abortar sin tocar la BD.
    validate_startup_config()
    upgrade_schema()
    with SessionLocal() as db:
        bootstrap_admin(db)
    expiry_task = asyncio.create_task(contract_expiry_worker())
    try:
        yield
    finally:
        expiry_task.cancel()
        try:
            await expiry_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="ByteIN Hosting Portal", version="2.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def protect_mutating_requests_origin(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS", "TRACE"}:
        origin = request.headers.get("origin")
        if origin:
            source = urlsplit(origin)
        else:
            referer = request.headers.get("referer")
            source = urlsplit(referer) if referer else None
        request_host = request.headers.get("host", "").lower()
        forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        request_scheme = forwarded_proto or request.url.scheme.lower()
        if (
            source is None
            or source.scheme.lower() != request_scheme
            or source.scheme not in {"http", "https"}
            or not source.netloc
            or source.netloc.lower() != request_host
        ):
            return Response("Solicitud rechazada: origen no válido.", status_code=403)
    return await call_next(request)


class _UploadBodyTooLarge(Exception):
    """El cuerpo streaming supero el limite antes de llegar al handler."""


def _parse_env_int(name: str, default: int | None) -> int | None:
    """Entero desde env: default si falta/vacio, None si es invalido."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return None


_UPLOAD_BODY_OVERHEAD_BYTES = 16 * 1024 * 1024


def _upload_body_cap() -> int:
    """Tope de cuerpo HTTP para /upload: total configurado + overhead multipart."""
    total = _parse_env_int("BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES", None)
    if total is None or total < 1:
        total = 200 * 1024 * 1024
    return total + _UPLOAD_BODY_OVERHEAD_BYTES


class LimitUploadBodyMiddleware:
    """Limita el cuerpo de las subidas antes del handler, tambien en chunked.

    Cuenta los bytes mientras el cuerpo baja (receive), asi no depende de
    Content-Length: al superar el tope aborta el parseo y responde 413 sin
    que el handler llegue a copiar/subir nada a Wings.
    """

    def __init__(self, app) -> None:
        self._app = app

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "")
        if (
            scope.get("type") != "http"
            or scope.get("method") != "POST"
            or not path.startswith("/api/services/")
            or not path.endswith("/upload")
        ):
            await self._app(scope, receive, send)
            return

        cap = _upload_body_cap()
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw_length = headers.get(b"content-length", b"").decode("latin-1").strip()
        if raw_length:
            try:
                declared = int(raw_length)
            except ValueError:
                declared = None
            if declared is not None and declared > cap:
                await self._send_413(send)
                return

        received = 0
        exceeded = False
        started = False
        replaced = False

        async def _send(message) -> None:
            nonlocal started, replaced
            if replaced:
                return
            if exceeded and message["type"] == "http.response.start":
                # El parser convirtio el corte en un 400: se reescribe a 413.
                replaced = True
                await self._send_413(send)
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        async def _receive():
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > cap:
                    exceeded = True
                    raise _UploadBodyTooLarge()
            return message

        try:
            await self._app(scope, _receive, _send)
        except _UploadBodyTooLarge:
            if not started and not replaced:
                await self._send_413(send)
        except BaseExceptionGroup as group:
            # BaseHTTPMiddleware puede envolver la excepcion en un grupo.
            if any(isinstance(item, _UploadBodyTooLarge) for item in group.exceptions):
                if not started and not replaced:
                    await self._send_413(send)
            else:
                raise

    @staticmethod
    async def _send_413(send) -> None:
        body = b'{"detail":"El cuerpo de la subida supera el limite permitido."}'
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})


app.add_middleware(LimitUploadBodyMiddleware)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


Database = Annotated[Session, Depends(get_db)]


def get_current_user(request: Request, db: Database) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=401, detail="Inicia sesión para continuar.")
    user_session = db.get(UserSession, hash_token(token))
    if user_session is None or as_utc(user_session.expires_at) <= utc_now():
        if user_session is not None:
            db.delete(user_session)
            db.commit()
        raise HTTPException(status_code=401, detail="La sesión venció. Inicia sesión de nuevo.")
    user = db.get(User, user_session.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="La cuenta no está disponible.")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_admin(user: CurrentUser) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Esta acción requiere una cuenta administradora.")
    return user


AdminUser = Annotated[User, Depends(require_admin)]


def require_support_user(user: CurrentUser) -> User:
    if user.role not in {"admin", "support"}:
        raise HTTPException(status_code=403, detail="Esta acción requiere una cuenta de soporte.")
    return user


SupportUser = Annotated[User, Depends(require_support_user)]


def create_session(db: Session, user: User, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    expires_at = utc_now() + SESSION_TTL
    db.add(UserSession(token_hash=hash_token(token), user_id=user.id, expires_at=expires_at))
    db.commit()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        secure=os.getenv("BYTEIN_COOKIE_SECURE", "true").lower() == "true",
        samesite="lax",
        path="/",
    )


def expire_due_contracts(db: Session) -> None:
    now = utc_now()
    contracts = db.scalars(select(Contract).where(Contract.status == "active", Contract.expires_at.is_not(None))).all()
    changed = False
    for contract in contracts:
        if contract.expires_at and as_utc(contract.expires_at) <= now:
            sync_contract_servers(db, contract, suspended=True)
            contract.status = "expired"
            write_audit(db, None, "contract.expired", contract.id, {"user_id": contract.user_id})
            changed = True
    if changed:
        db.commit()


def expire_contracts_job() -> None:
    with SessionLocal() as db:
        expire_due_contracts(db)


async def contract_expiry_worker() -> None:
    while True:
        try:
            await asyncio.to_thread(expire_contracts_job)
        except Exception:
            logger.exception("No se pudieron vencer contratos y suspender sus servicios")
        await asyncio.sleep(60)


def serialize_user(user: User) -> dict:
    return {"id": user.id, "email": user.email, "display_name": user.display_name, "role": user.role}


def serialize_plan(plan: Plan) -> dict:
    return {
        "id": plan.id,
        "name": plan.name,
        "description": plan.description,
        "service_slots": plan.service_slots,
        "memory_limit_mib": plan.memory_limit_mib,
        "disk_limit_gib": plan.disk_limit_gib,
        "backup_slots": plan.backup_slots,
        "cpu_limit_percent": plan.cpu_limit_percent,
        "monthly_price_cents": plan.monthly_price_cents,
        "currency": plan.currency,
        "duration_months": plan.duration_months,
        "is_active": plan.is_active,
    }


def serialize_contract(db: Session, contract: Contract) -> dict:
    owner = db.get(User, contract.user_id)
    used_services = db.scalar(select(func.count(HostedService.id)).where(HostedService.contract_id == contract.id)) or 0
    latest_proof = db.scalar(select(PaymentProof).where(PaymentProof.contract_id == contract.id).order_by(PaymentProof.created_at.desc()))
    return {
        "id": contract.id,
        "user_id": contract.user_id,
        "user_email": owner.email if owner else "",
        "plan_id": contract.plan_id,
        "plan_name": contract.plan_name,
        "service_slots": contract.service_slots,
        "extra_service_slots": contract.extra_service_slots,
        "memory_limit_mib": contract.memory_limit_mib,
        "disk_limit_gib": contract.disk_limit_gib,
        "backup_slots": contract.backup_slots,
        "cpu_limit_percent": contract.cpu_limit_percent,
        "used_services": used_services,
        "available_services": max(0, contract.service_slots + contract.extra_service_slots - used_services),
        "payment_proof": serialize_payment_proof(latest_proof) if latest_proof else None,
        "status": contract.status,
        "payment_status": contract.payment_status,
        "amount_cents": contract.amount_cents,
        "currency": contract.currency,
        "duration_months": contract.duration_months,
        "starts_at": contract.starts_at,
        "expires_at": contract.expires_at,
        "created_at": contract.created_at,
    }


def serialize_payment_proof(proof: PaymentProof) -> dict:
    return {
        "id": proof.id,
        "contract_id": proof.contract_id,
        "original_name": proof.original_name,
        "media_type": proof.media_type,
        "size_bytes": proof.size_bytes,
        "status": proof.status,
        "review_note": proof.review_note,
        "reviewed_at": proof.reviewed_at,
        "created_at": proof.created_at,
    }


def payment_proof_directory() -> Path:
    return Path(os.getenv("BYTEIN_PORTAL_DATA_DIR", ".portal-data")) / "payment-proofs"


def identify_payment_proof(data: bytes) -> tuple[str, str]:
    if data.startswith(b"%PDF-"):
        return ".pdf", "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    raise HTTPException(status_code=415, detail="El comprobante debe ser PDF, PNG o JPEG válido.")


def serialize_hosted_service(db: Session, service: HostedService) -> dict:
    owner = db.get(User, service.user_id)
    return {
        "id": service.id,
        "user_id": service.user_id,
        "user_email": owner.email if owner else "",
        "contract_id": service.contract_id,
        "name": service.name,
        "runtime": service.runtime,
        "memory_limit_mib": service.memory_limit_mib,
        "disk_limit_gib": service.disk_limit_gib,
        "backup_slots": service.backup_slots,
        "cpu_limit_percent": service.cpu_limit_percent,
        "status": service.status,
        "provisioning_error": service.provisioning_error,
        "pterodactyl_url": service.pterodactyl_url,
        "created_at": service.created_at,
    }


def serialize_support_ticket(db: Session, ticket: SupportTicket) -> dict:
    owner = db.get(User, ticket.user_id)
    assigned = db.get(User, ticket.assigned_to) if ticket.assigned_to else None
    messages = db.scalars(
        select(SupportMessage).where(SupportMessage.ticket_id == ticket.id).order_by(SupportMessage.created_at)
    ).all()
    return {
        "id": ticket.id,
        "user_id": ticket.user_id,
        "user_email": owner.email if owner else "",
        "subject": ticket.subject,
        "status": ticket.status,
        "assigned_to": ticket.assigned_to,
        "assigned_to_name": assigned.display_name if assigned else None,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "messages": [
            {
                "id": message.id,
                "sender_id": message.sender_id,
                "sender_name": sender.display_name if (sender := db.get(User, message.sender_id)) else "Cuenta eliminada",
                "sender_role": sender.role if sender else "customer",
                "body": message.body,
                "created_at": message.created_at,
            }
            for message in messages
        ],
    }


def support_ticket_or_404(db: Session, ticket_id: str, user: User) -> SupportTicket:
    ticket = db.get(SupportTicket, ticket_id)
    if ticket is None or (user.role == "customer" and ticket.user_id != user.id):
        raise HTTPException(status_code=404, detail="No se encontró el ticket.")
    if user.role not in {"customer", "support", "admin"}:
        raise HTTPException(status_code=403, detail="No tienes acceso a soporte.")
    return ticket


def serialize_support_ticket(db: Session, ticket: SupportTicket) -> dict:
    owner = db.get(User, ticket.user_id)
    assigned = db.get(User, ticket.assigned_to) if ticket.assigned_to else None
    messages = db.scalars(
        select(SupportMessage).where(SupportMessage.ticket_id == ticket.id).order_by(SupportMessage.created_at)
    ).all()
    return {
        "id": ticket.id,
        "user_id": ticket.user_id,
        "user_email": owner.email if owner else "",
        "subject": ticket.subject,
        "status": ticket.status,
        "assigned_to": ticket.assigned_to,
        "assigned_to_name": assigned.display_name if assigned else None,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "messages": [
            {
                "id": message.id,
                "sender_id": message.sender_id,
                "sender_name": sender.display_name if (sender := db.get(User, message.sender_id)) else "Cuenta eliminada",
                "sender_role": sender.role if sender else "customer",
                "body": message.body,
                "created_at": message.created_at,
            }
            for message in messages
        ],
    }


def pterodactyl_client_or_503() -> PterodactylClient:
    try:
        client = make_pterodactyl_client()
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if client is None:
        raise HTTPException(status_code=503, detail="El aprovisionamiento todavía no está configurado en ByteIN Hosting.")
    return client


def pterodactyl_error_status(error: PterodactylError) -> int:
    return error.status_code if error.status_code in {400, 404, 409, 413, 422, 504} else 502


def sync_contract_servers(db: Session, contract: Contract, *, suspended: bool) -> None:
    services = db.scalars(
        select(HostedService).where(
            HostedService.contract_id == contract.id,
            HostedService.pterodactyl_server_id.is_not(None),
        )
    ).all()
    if not services:
        return
    client = pterodactyl_client_or_503()
    try:
        for service in services:
            client.set_server_suspended(service.pterodactyl_server_id, suspended)
            service.status = "suspended" if suspended else "ready"
    except PterodactylError as error:
        raise HTTPException(status_code=pterodactyl_error_status(error), detail=str(error)) from error
    finally:
        client.close()


def sync_user_services(db: Session, user: User, *, suspended: bool) -> None:
    services = db.scalars(
        select(HostedService).where(
            HostedService.user_id == user.id,
            HostedService.pterodactyl_server_id.is_not(None),
        )
    ).all()
    if not services:
        return
    client = pterodactyl_client_or_503()
    try:
        for service in services:
            contract = db.get(Contract, service.contract_id)
            should_suspend = suspended or contract is None or contract.status != "active"
            client.set_server_suspended(service.pterodactyl_server_id, should_suspend)
            service.status = "suspended" if should_suspend else "ready"
    except PterodactylError as error:
        raise HTTPException(status_code=pterodactyl_error_status(error), detail=str(error)) from error
    finally:
        client.close()


def provision_hosted_service(db: Session, user: User, service: HostedService) -> HostedService:
    contract = db.get(Contract, service.contract_id)
    if contract is None or contract.status != "active" or (contract.expires_at and as_utc(contract.expires_at) <= utc_now()):
        raise HTTPException(status_code=409, detail="El contrato ya no está activo para aprovisionar servicios.")
    client = pterodactyl_client_or_503()
    try:
        pterodactyl_user_id = client.ensure_user(
            external_id=f"bytein-user-{user.id}",
            email=user.email,
            display_name=user.display_name,
        )
        server = client.ensure_server(
            external_id=service.id,
            user_id=pterodactyl_user_id,
            name=service.name,
            runtime=service.runtime,
            memory_mib=service.memory_limit_mib,
            disk_gib=service.disk_limit_gib,
            backup_slots=service.backup_slots,
            cpu_percent=service.cpu_limit_percent,
        )
    except PterodactylError as error:
        service.status = "provisioning_failed"
        service.provisioning_error = str(error)[:1000]
        write_audit(db, user.id, "service.provision.failed", service.id, {"status_code": error.status_code})
        db.commit()
        raise HTTPException(status_code=pterodactyl_error_status(error), detail=str(error)) from error
    finally:
        client.close()
    service.pterodactyl_server_id = server["server_id"]
    service.pterodactyl_identifier = server["identifier"]
    service.pterodactyl_url = server["url"]
    service.status = "ready"
    service.provisioning_error = None
    write_audit(db, user.id, "service.provision", service.id, {"runtime": service.runtime, "server_id": service.pterodactyl_server_id})
    db.commit()
    db.refresh(service)
    return service


@app.get("/", include_in_schema=False)
def portal_home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/settings")
def public_settings() -> dict[str, str | bool]:
    try:
        provisioning_enabled = PterodactylSettings.from_env() is not None
    except RuntimeError:
        logger.warning("Pterodactyl provisioning configuration is invalid.")
        provisioning_enabled = False
    return {
        "payment_instructions": os.getenv("BYTEIN_PAYMENT_INSTRUCTIONS", "").strip(),
        "provisioning_enabled": provisioning_enabled,
        "client_management_enabled": bool(os.getenv("BYTEIN_PTERODACTYL_CLIENT_API_KEY", "").strip()),
    }


@app.post("/api/auth/register", status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, request: Request, db: Database) -> dict:
    registration_key = request_throttle_key("register", request)
    record_throttled_attempt(db, registration_key, limit=8, window=timedelta(hours=1))
    user = User(
        email=payload.email,
        display_name=payload.display_name,
        password_hash=password_hasher.hash(payload.password),
        role="customer",
    )
    db.add(user)
    try:
        db.flush()
        token = issue_one_time_token(db, EmailVerificationToken, user.id, timedelta(hours=24))
        write_audit(db, user.id, "account.register", user.id, {})
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese correo.") from error
    try:
        send_portal_email(
            user.email,
            "Verifica tu cuenta de ByteIN Hosting",
            f"Hola {user.display_name},\n\nVerifica tu correo para activar tu cuenta de ByteIN Hosting:\n{email_link('verify_token', token)}\n\nEl enlace vence en 24 horas.",
        )
    except Exception as error:
        logger.exception("No se pudo enviar el correo de verificación")
        raise HTTPException(status_code=503, detail="La cuenta se creó, pero no se pudo enviar el correo. Usa la opción de reenvío.") from error
    return {"verification_required": True}


@app.post("/api/auth/resend-verification")
def resend_verification(payload: EmailRequest, request: Request, db: Database) -> dict[str, bool]:
    key = request_throttle_key("verify-email", request, str(payload.email))
    record_throttled_attempt(db, key, limit=5, window=timedelta(minutes=15))
    user = db.scalar(select(User).where(User.email == str(payload.email)))
    if user and user.is_active and user.role == "customer" and db.get(VerifiedEmail, user.id) is None:
        token = issue_one_time_token(db, EmailVerificationToken, user.id, timedelta(hours=24))
        db.commit()
        try:
            send_portal_email(
                user.email,
                "Verifica tu cuenta de ByteIN Hosting",
                f"Hola {user.display_name},\n\nVerifica tu correo para activar tu cuenta de ByteIN Hosting:\n{email_link('verify_token', token)}\n\nEl enlace vence en 24 horas.",
            )
        except Exception:
            logger.exception("No se pudo reenviar el correo de verificación")
    return {"ok": True}


@app.post("/api/auth/verify")
def verify_email(payload: VerifyEmailRequest, db: Database) -> dict[str, bool]:
    token = payload.token
    token_hash = hash_token(token)
    verification = db.get(EmailVerificationToken, token_hash)
    if verification is None or as_utc(verification.expires_at) <= utc_now():
        if verification:
            db.delete(verification)
            db.commit()
        raise HTTPException(status_code=400, detail="El enlace de verificación venció. Solicita que te enviemos otro.")
    user = db.get(User, verification.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=404, detail="No se encontró la cuenta.")
    if db.get(VerifiedEmail, user.id) is None:
        db.add(VerifiedEmail(user_id=user.id))
    db.execute(EmailVerificationToken.__table__.delete().where(EmailVerificationToken.user_id == user.id))
    write_audit(db, user.id, "account.email.verify", user.id, {})
    db.commit()
    return {"verified": True}


@app.post("/api/auth/password/request")
def request_password_reset(payload: EmailRequest, request: Request, db: Database) -> dict[str, bool]:
    key = request_throttle_key("password-reset", request, str(payload.email))
    record_throttled_attempt(db, key, limit=5, window=timedelta(minutes=15))
    user = db.scalar(select(User).where(User.email == str(payload.email)))
    if user and user.is_active and db.get(VerifiedEmail, user.id):
        token = issue_one_time_token(db, PasswordResetToken, user.id, timedelta(hours=1))
        db.commit()
        try:
            reset_url = email_link("reset_token", token)
            send_portal_email(
                user.email,
                "Restablece tu contraseña de ByteIN Hosting",
                f"Hola {user.display_name},\n\nRestablece tu contraseña desde este enlace:\n{reset_url}\n\nEl enlace vence en una hora. Si no solicitaste el cambio, ignora este correo.",
            )
        except Exception:
            logger.exception("No se pudo enviar el correo de restablecimiento")
    return {"ok": True}


@app.post("/api/auth/password/reset")
def reset_password(payload: PasswordResetComplete, db: Database) -> dict[str, bool]:
    token_hash = hash_token(payload.token)
    reset = db.get(PasswordResetToken, token_hash)
    if reset is None or as_utc(reset.expires_at) <= utc_now():
        if reset:
            db.delete(reset)
            db.commit()
        raise HTTPException(status_code=400, detail="El enlace de restablecimiento venció o ya fue usado.")
    user = db.get(User, reset.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=404, detail="No se encontró la cuenta.")
    user.password_hash = password_hasher.hash(payload.password)
    db.execute(PasswordResetToken.__table__.delete().where(PasswordResetToken.user_id == user.id))
    db.execute(UserSession.__table__.delete().where(UserSession.user_id == user.id))
    write_audit(db, user.id, "account.password.reset", user.id, {})
    db.commit()
    return {"ok": True}


@app.post("/api/auth/password/change")
def change_password(payload: PasswordChangeRequest, response: Response, db: Database, user: CurrentUser) -> dict:
    try:
        current_password_valid = password_hasher.verify(user.password_hash, payload.current_password)
    except (InvalidHashError, VerifyMismatchError):
        current_password_valid = False
    if not current_password_valid:
        raise HTTPException(status_code=401, detail="La contraseña actual es incorrecta.")
    user.password_hash = password_hasher.hash(payload.new_password)
    db.execute(UserSession.__table__.delete().where(UserSession.user_id == user.id))
    write_audit(db, user.id, "account.password.change", user.id, {})
    db.commit()
    create_session(db, user, response)
    return serialize_user(user)


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request, response: Response, db: Database) -> dict:
    email = payload.email.strip().lower()
    throttle_key = request_throttle_key("login", request, email)
    check_throttle(db, throttle_key)
    user = db.scalar(select(User).where(User.email == email))
    valid = False
    if user and user.is_active:
        try:
            valid = password_hasher.verify(user.password_hash, payload.password)
        except (InvalidHashError, VerifyMismatchError):
            valid = False
    if not valid or user is None:
        record_throttled_attempt(db, throttle_key, limit=8, window=timedelta(minutes=15))
        raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")
    if user.role == "customer" and db.get(VerifiedEmail, user.id) is None:
        raise HTTPException(status_code=403, detail="Verifica tu correo antes de iniciar sesión. Puedes solicitar reenviar el enlace.")
        raise HTTPException(status_code=403, detail="Verifica tu correo antes de iniciar sesión. Puedes solicitar reenviar el enlace.")
    clear_throttle(db, throttle_key)
    db.execute(UserSession.__table__.delete().where(UserSession.expires_at <= utc_now()))
    create_session(db, user, response)
    return serialize_user(user)


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, db: Database) -> dict[str, bool]:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        user_session = db.get(UserSession, hash_token(token))
        if user_session:
            db.delete(user_session)
            db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: CurrentUser) -> dict:
    return serialize_user(user)


@app.get("/api/plans")
def list_plans(db: Database) -> list[dict]:
    return [serialize_plan(plan) for plan in db.scalars(select(Plan).where(Plan.is_active.is_(True)).order_by(Plan.created_at)).all()]


@app.post("/api/contracts", status_code=status.HTTP_201_CREATED)
def request_contract(payload: ContractRequest, db: Database, user: CurrentUser) -> dict:
    if user.role != "customer":
        raise HTTPException(status_code=403, detail="Solo las cuentas de cliente pueden solicitar planes.")
    plan = db.scalar(select(Plan).where(Plan.id == payload.plan_id, Plan.is_active.is_(True)))
    if plan is None:
        raise HTTPException(status_code=404, detail="El plan no existe o ya no está disponible.")
    contract = Contract(
        user_id=user.id,
        plan_id=plan.id,
        plan_name=plan.name,
        service_slots=plan.service_slots,
        memory_limit_mib=plan.memory_limit_mib,
        disk_limit_gib=plan.disk_limit_gib,
        backup_slots=plan.backup_slots,
        cpu_limit_percent=plan.cpu_limit_percent,
        status="pending",
        payment_status="pending",
        amount_cents=plan.monthly_price_cents * plan.duration_months,
        currency=plan.currency,
        duration_months=plan.duration_months,
    )
    db.add(contract)
    db.flush()
    write_audit(db, user.id, "contract.request", contract.id, {"plan_id": plan.id, "amount_cents": contract.amount_cents})
    db.commit()
    db.refresh(contract)
    return serialize_contract(db, contract)


@app.post("/api/contracts/{contract_id}/proof", status_code=status.HTTP_201_CREATED)
def upload_payment_proof(
    contract_id: str,
    db: Database,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> dict:
    contract = db.get(Contract, contract_id)
    if contract is None or (user.role == "customer" and contract.user_id != user.id):
        raise HTTPException(status_code=404, detail="No se encontró el contrato.")
    if user.role != "customer":
        raise HTTPException(status_code=403, detail="Los comprobantes se suben desde la cuenta del cliente.")
    if contract.status != "pending" or contract.payment_status != "pending":
        raise HTTPException(status_code=409, detail="Solo se pueden adjuntar comprobantes a contratos pendientes.")
    current_proof = db.scalar(
        select(PaymentProof).where(
            PaymentProof.contract_id == contract.id,
            PaymentProof.status.in_(("pending", "accepted")),
        )
    )
    if current_proof:
        raise HTTPException(status_code=409, detail="Ya hay un comprobante pendiente de revisión para este contrato.")

    maximum_size = _parse_env_int("BYTEIN_PAYMENT_PROOF_MAX_BYTES", 5 * 1024 * 1024)
    if maximum_size is None or maximum_size < 1:
        raise HTTPException(status_code=503, detail="La configuración de comprobantes no es válida.")
    data = file.file.read(maximum_size + 1)
    if len(data) > maximum_size:
        raise HTTPException(status_code=413, detail="El comprobante supera el límite de 5 MiB.")
    extension, media_type = identify_payment_proof(data)
    supplied_name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    original_name = re.sub(r"[\x00-\x1f\x7f]", "", supplied_name).strip()[:180] or f"comprobante{extension}"

    proof = PaymentProof(
        contract_id=contract.id,
        uploaded_by=user.id,
        stored_name=f"{uuid.uuid4().hex}{extension}",
        original_name=original_name,
        media_type=media_type,
        size_bytes=len(data),
    )
    directory = payment_proof_directory() / contract.id
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / proof.stored_name
    try:
        with destination.open("xb") as stream:
            stream.write(data)
        db.add(proof)
        db.flush()
        write_audit(db, user.id, "payment.proof.upload", proof.id, {"contract_id": contract.id, "size_bytes": proof.size_bytes})
        db.commit()
        db.refresh(proof)
    except Exception:
        db.rollback()
        destination.unlink(missing_ok=True)
        raise
    finally:
        file.file.close()
    return serialize_payment_proof(proof)


@app.get("/api/payment-proofs/{proof_id}/download")
def download_payment_proof(proof_id: str, db: Database, user: CurrentUser) -> FileResponse:
    proof = db.get(PaymentProof, proof_id)
    if proof is None:
        raise HTTPException(status_code=404, detail="No se encontró el comprobante.")
    contract = db.get(Contract, proof.contract_id)
    if contract is None or (user.role == "customer" and contract.user_id != user.id):
        raise HTTPException(status_code=404, detail="No se encontró el comprobante.")
    if user.role not in {"customer", "admin"}:
        raise HTTPException(status_code=403, detail="No tienes permiso para ver este comprobante.")
    file_path = payment_proof_directory() / contract.id / proof.stored_name
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="El archivo del comprobante ya no está disponible.")
    return FileResponse(file_path, media_type=proof.media_type, filename=proof.original_name)


@app.get("/api/admin/payment-proofs")
def list_payment_proofs(db: Database, _: AdminUser) -> list[dict]:
    proofs = db.scalars(select(PaymentProof).order_by(PaymentProof.created_at.desc()).limit(200)).all()
    result = []
    for proof in proofs:
        contract = db.get(Contract, proof.contract_id)
        owner = db.get(User, contract.user_id) if contract else None
        result.append({
            **serialize_payment_proof(proof),
            "user_email": owner.email if owner else "",
            "plan_name": contract.plan_name if contract else "",
        })
    return result


@app.patch("/api/admin/payment-proofs/{proof_id}")
def review_payment_proof(proof_id: str, payload: PaymentProofReview, db: Database, admin: AdminUser) -> dict:
    proof = db.get(PaymentProof, proof_id)
    if proof is None:
        raise HTTPException(status_code=404, detail="No se encontró el comprobante.")
    if proof.status != "pending":
        raise HTTPException(status_code=409, detail="Este comprobante ya fue revisado.")
    proof.status = payload.status
    proof.review_note = payload.note.strip() or None
    proof.reviewed_by = admin.id
    proof.reviewed_at = utc_now()
    write_audit(db, admin.id, "payment.proof.review", proof.id, {"status": proof.status})
    db.commit()
    db.refresh(proof)
    return serialize_payment_proof(proof)


@app.get("/api/contracts/{contract_id}/receipt", response_class=HTMLResponse)
def download_contract_receipt(contract_id: str, db: Database, user: CurrentUser) -> HTMLResponse:
    contract = db.get(Contract, contract_id)
    if contract is None or (user.role == "customer" and contract.user_id != user.id):
        raise HTTPException(status_code=404, detail="No se encontró el contrato.")
    if user.role not in {"customer", "admin"}:
        raise HTTPException(status_code=403, detail="No tienes permiso para descargar el recibo.")
    if contract.payment_status != "paid":
        raise HTTPException(status_code=409, detail="El recibo estará disponible cuando se confirme el pago.")
    owner = db.get(User, contract.user_id)
    if owner is None:
        raise HTTPException(status_code=409, detail="No se encontró la cuenta del cliente.")
    receipt_id = f"BYTEIN-{contract.id[:8].upper()}"
    values = {
        "receipt": html.escape(receipt_id),
        "name": html.escape(owner.display_name),
        "email": html.escape(owner.email),
        "plan": html.escape(contract.plan_name),
        "amount": html.escape(money_amount(contract.amount_cents, contract.currency)),
        "capacity": str(contract.service_slots),
        "duration": str(contract.duration_months),
        "paid_at": html.escape((contract.starts_at or contract.updated_at).strftime("%d/%m/%Y")),
        "starts_at": html.escape(contract.starts_at.strftime("%d/%m/%Y") if contract.starts_at else "—"),
        "expires_at": html.escape(contract.expires_at.strftime("%d/%m/%Y") if contract.expires_at else "—"),
    }
    content = f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Recibo {values['receipt']}</title><style>body{{margin:0;padding:38px;background:#eef2f7;color:#172033;font:15px/1.5 Arial,sans-serif}}main{{max-width:720px;margin:auto;padding:38px;background:#fff;border:1px solid #d8e0eb;border-radius:14px}}header{{display:flex;justify-content:space-between;gap:20px;border-bottom:2px solid #57bfc2;padding-bottom:20px}}h1{{margin:0;font-size:24px}}p{{margin:4px 0;color:#59677c}}section{{padding:18px 0;border-bottom:1px solid #e4e9f0}}.row{{display:flex;justify-content:space-between;gap:20px;padding:7px 0}}.total{{font-size:20px;color:#226d82;font-weight:bold}}footer{{padding-top:18px;color:#69778c;font-size:12px}}@media print{{body{{padding:0;background:#fff}}main{{border:0}}}}</style></head><body><main><header><div><h1>ByteIN Hosting</h1><p>Recibo de pago confirmado</p></div><div><strong>{values['receipt']}</strong><p>Confirmado el {values['paid_at']}</p></div></header><section><h2>Cliente</h2><div class="row"><span>Nombre</span><strong>{values['name']}</strong></div><div class="row"><span>Correo</span><strong>{values['email']}</strong></div></section><section><h2>Contrato</h2><div class="row"><span>Plan</span><strong>{values['plan']}</strong></div><div class="row"><span>Servicios incluidos</span><strong>{values['capacity']}</strong></div><div class="row"><span>Duración</span><strong>{values['duration']} meses</strong></div><div class="row"><span>Inicio</span><strong>{values['starts_at']}</strong></div><div class="row"><span>Vencimiento</span><strong>{values['expires_at']}</strong></div><div class="row total"><span>Total pagado</span><strong>{values['amount']}</strong></div></section><footer>Recibo generado por ByteIN Hosting.</footer></main></body></html>"""
    return HTMLResponse(content=content, headers={"Content-Disposition": f'attachment; filename="{receipt_id.lower()}.html"'})


@app.get("/api/contracts")
def list_my_contracts(db: Database, user: CurrentUser) -> list[dict]:
    expire_due_contracts(db)
    contracts = db.scalars(select(Contract).where(Contract.user_id == user.id).order_by(Contract.created_at.desc())).all()
    return [serialize_contract(db, contract) for contract in contracts]


@app.get("/api/services")
def list_my_services(db: Database, user: CurrentUser) -> list[dict]:
    expire_due_contracts(db)
    services = db.scalars(select(HostedService).where(HostedService.user_id == user.id).order_by(HostedService.created_at.desc())).all()
    return [serialize_hosted_service(db, service) for service in services]


@app.post("/api/services", status_code=status.HTTP_201_CREATED)
def create_hosted_service(payload: HostedServiceCreate, db: Database, user: CurrentUser) -> dict:
    if user.role != "customer":
        raise HTTPException(status_code=403, detail="Solo las cuentas de cliente pueden crear servicios.")
    probe = pterodactyl_client_or_503()
    probe.close()
    contract = db.scalar(
        select(Contract).where(Contract.id == payload.contract_id, Contract.user_id == user.id).with_for_update()
    )
    if contract is None:
        raise HTTPException(status_code=404, detail="No se encontró el contrato.")
    if contract.status != "active" or (contract.expires_at and as_utc(contract.expires_at) <= utc_now()):
        raise HTTPException(status_code=409, detail="Necesitas un contrato activo para crear servicios.")
    used = db.scalar(select(func.count(HostedService.id)).where(HostedService.contract_id == contract.id)) or 0
    if used >= contract.service_slots + contract.extra_service_slots:
        raise HTTPException(status_code=409, detail="Este contrato ya no tiene plazas disponibles.")
    service = HostedService(
        user_id=user.id,
        contract_id=contract.id,
        name=payload.name,
        runtime=payload.runtime,
        memory_limit_mib=contract.memory_limit_mib,
        disk_limit_gib=contract.disk_limit_gib,
        backup_slots=contract.backup_slots,
        cpu_limit_percent=contract.cpu_limit_percent,
    )
    db.add(service)
    db.flush()
    write_audit(db, user.id, "service.provision.request", service.id, {"contract_id": contract.id, "runtime": service.runtime})
    db.commit()
    db.refresh(service)
    return serialize_hosted_service(db, provision_hosted_service(db, user, service))


@app.post("/api/services/{service_id}/retry")
def retry_hosted_service(service_id: str, db: Database, user: CurrentUser) -> dict:
    service = db.get(HostedService, service_id)
    if service is None or (user.role == "customer" and service.user_id != user.id):
        raise HTTPException(status_code=404, detail="No se encontró el servicio.")
    if user.role not in {"customer", "admin"}:
        raise HTTPException(status_code=403, detail="No tienes permiso para aprovisionar este servicio.")
    if service.status not in {"provisioning", "provisioning_failed"}:
        raise HTTPException(status_code=409, detail="Este servicio ya está aprovisionado.")
    owner = db.get(User, service.user_id)
    if owner is None:
        raise HTTPException(status_code=409, detail="No se encontró la cuenta propietaria del servicio.")
    return serialize_hosted_service(db, provision_hosted_service(db, owner, service))


@app.delete("/api/services/{service_id}")
def delete_hosted_service(service_id: str, db: Database, user: CurrentUser) -> dict[str, bool]:
    service = db.get(HostedService, service_id)
    if service is None or (user.role == "customer" and service.user_id != user.id):
        raise HTTPException(status_code=404, detail="No se encontró el servicio.")
    if user.role not in {"customer", "admin"}:
        raise HTTPException(status_code=403, detail="No tienes permiso para eliminar este servicio.")
    if service.pterodactyl_server_id is not None or service.status in {"provisioning", "provisioning_failed"}:
        client = pterodactyl_client_or_503()
        try:
            client.delete_server_by_external_id(service.id)
        except PterodactylError as error:
            raise HTTPException(status_code=pterodactyl_error_status(error), detail=str(error)) from error
        finally:
            client.close()
    write_audit(db, user.id, "service.delete", service.id, {"contract_id": service.contract_id, "name": service.name})
    db.delete(service)
    db.commit()
    return {"deleted": True}


def service_client_or_503() -> object:
    client = make_pterodactyl_client_api()
    if client is None:
        raise HTTPException(status_code=503, detail="La administración integrada de servidores no está configurada.")
    return client


def get_operable_service(service_id: str, db: Session, user: User) -> HostedService:
    service = db.get(HostedService, service_id)
    if service is None or (user.role == "customer" and service.user_id != user.id):
        raise HTTPException(status_code=404, detail="No se encontró el servicio.")
    # Matriz de permisos (Etapa A): Support atiende tickets, pero no opera
    # servidores de clientes (power, archivos, consola, backups, variables).
    if user.role not in {"customer", "admin"}:
        raise HTTPException(status_code=403, detail="El rol de soporte no puede operar servidores de clientes.")
    if service.status != "ready" or not service.pterodactyl_identifier:
        raise HTTPException(status_code=409, detail="El servicio todavía no está disponible.")
    return service


def run_service_client_request(service: HostedService, method: str, endpoint: str, *, params: dict | None = None, payload: dict | None = None, content: str | None = None):
    client = service_client_or_503()
    try:
        return client.request(method, service.pterodactyl_identifier, endpoint, params=params, payload=payload, content=content)
    except PterodactylError as error:
        raise HTTPException(status_code=pterodactyl_error_status(error), detail=str(error)) from error
    finally:
        client.close()


@app.get("/api/services/{service_id}/control")
def service_control(service_id: str, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    return {
        "resources": run_service_client_request(service, "GET", "resources"),
        "startup": run_service_client_request(service, "GET", "startup"),
    }


@app.get("/api/services/{service_id}/websocket")
def service_websocket(service_id: str, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    return run_service_client_request(service, "GET", "websocket")


@app.post("/api/services/{service_id}/power")
def service_power(service_id: str, payload: ServicePowerRequest, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    result = run_service_client_request(service, "POST", "power", payload={"signal": payload.signal})
    write_audit(db, user.id, "service.power", service.id, {"signal": payload.signal})
    db.commit()
    return result


def _upload_limits() -> tuple[int, int]:
    """Limites (por archivo, total por peticion) desde env, con error controlado.

    Valores malformados o incoherentes (total < por archivo) devuelven 503
    de configuracion, nunca un 500 por ValueError.
    """
    per_file = _parse_env_int("BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES", 100 * 1024 * 1024)
    total = _parse_env_int(
        "BYTEIN_PORTAL_FILE_UPLOAD_TOTAL_MAX_BYTES",
        per_file * 2 if per_file is not None else None,
    )
    if per_file is None or total is None or per_file < 1 or total < per_file:
        raise HTTPException(
            status_code=503,
            detail="La configuración de límites de subida no es válida.",
        )
    return per_file, total


def validar_ruta_archivo(valor: str, campo: str) -> str:
    """Valida una ruta dentro del servidor del cliente (separador '/')."""
    if not isinstance(valor, str):
        raise HTTPException(status_code=422, detail=f"La ruta de {campo} no es válida.")
    ruta = valor.strip()
    if not ruta or len(ruta) > 1024 or "\x00" in ruta or "\\" in ruta:
        raise HTTPException(status_code=422, detail=f"La ruta de {campo} no es válida.")
    if ".." in ruta.split("/"):
        raise HTTPException(status_code=422, detail=f"La ruta de {campo} no es válida.")
    return ruta


def validar_nombre_segmento(valor: str, campo: str) -> str:
    """Valida un unico segmento de nombre (sin separadores ni traversal)."""
    nombre = valor.strip() if isinstance(valor, str) else ""
    if (
        not nombre
        or nombre in {".", ".."}
        or len(nombre) > 255
        or "/" in nombre
        or "\\" in nombre
        or "\x00" in nombre
    ):
        raise HTTPException(status_code=422, detail=f"El {campo} no es válido.")
    return nombre


class _RechazoSubida(Exception):
    """Rechazo detectado durante el parseo multipart (limites o lectura)."""

    def __init__(
        self,
        reason: str,
        filename: str | None = None,
        attempted_total: int | None = None,
        error_type: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.filename = filename
        self.attempted_total = attempted_total
        self.error_type = error_type


# python-multipart 0.0.20 (fijada) no expone limites de cabecera en su
# constructor (max_header_* llegaron en versiones posteriores): el tope
# vive en nuestros callbacks y corta antes de acumular sin control.
_MAX_BYTES_CABECERA = 8192
_MAX_CABECERAS_POR_PARTE = 32


def _decodificar_campo(raw: bytes) -> str:
    """Decodifica un campo/nombre: UTF-8 estricto, Latin-1 como respaldo."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


class _ParserSubida:
    """Callbacks del parser multipart: duenio unico de los spools temporales.

    Cada spool se cierra explicitamente: al terminar una parte pasa a
    `archivos` (propiedad del handler, que lo cierra tras subir) y, si el
    parseo aborta, `cerrar_todo()` cierra el actual y los ya registrados.
    Asi el cierre no depende del GC ni de la limpieza del parser de
    Starlette (que en la version fijada solo cierra ante MultiPartException).
    """

    def __init__(self, per_file_max: int, total_max: int) -> None:
        self._per_file_max = per_file_max
        self._total_max = total_max
        self._total = 0
        self._conteo = 0
        self.directory_value = "/"
        self.archivos: list[tuple[str, tempfile.SpooledTemporaryFile, int, str | None]] = []
        self.finalizado = False
        self._reiniciar_parte()

    def _reiniciar_parte(self) -> None:
        self._headers: dict[bytes, bytes] = {}
        self._header_field = b""
        self._header_value = b""
        self._campo = ""
        self._es_archivo = False
        self._nombre: str | None = None
        self._content_type: str | None = None
        self._spool: tempfile.SpooledTemporaryFile | None = None
        self._size = 0
        self._buffer_dir = bytearray()
        self._conteo_cabeceras = 0

    def cerrar_todo(self) -> None:
        if self._spool is not None:
            self._spool.close()
            self._spool = None
        for _, spool, _, _ in self.archivos:
            spool.close()
        self.archivos.clear()

    def on_part_begin(self) -> None:
        self._reiniciar_parte()

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        fragmento = data[start:end]
        self._comprobar_tamano_cabecera(extra_campo=len(fragmento))
        self._header_field += fragmento

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        fragmento = data[start:end]
        self._comprobar_tamano_cabecera(extra_valor=len(fragmento))
        self._header_value += fragmento

    def _comprobar_tamano_cabecera(self, extra_campo: int = 0, extra_valor: int = 0) -> None:
        # Chequeo prospectivo: se rechaza ANTES de concatenar el fragmento,
        # asi los buffers nunca superan _MAX_BYTES_CABECERA ni por un slice.
        if len(self._header_field) + extra_campo + len(self._header_value) + extra_valor > _MAX_BYTES_CABECERA:
            raise HTTPException(status_code=400, detail="There was an error parsing the body")

    def on_header_end(self) -> None:
        self._conteo_cabeceras += 1
        if self._conteo_cabeceras > _MAX_CABECERAS_POR_PARTE:
            raise HTTPException(status_code=400, detail="There was an error parsing the body")
        self._headers[self._header_field.lower()] = self._header_value
        self._header_field = b""
        self._header_value = b""

    def on_headers_finished(self) -> None:
        disposition = self._headers.get(b"content-disposition", b"")
        _, params = parse_options_header(disposition)
        self._campo = _decodificar_campo(params.get(b"name", b""))

        if b"filename" in params and self._campo == "files":
            self._conteo += 1
            if self._conteo > 20:
                raise HTTPException(status_code=422, detail="Selecciona entre 1 y 20 archivos por carga.")
            filename = validar_nombre_segmento(
                _decodificar_campo(params[b"filename"]),
                "nombre de archivo",
            )
            self._nombre = filename
            self._es_archivo = True
            content_type = self._headers.get(b"content-type", b"").decode("latin-1").strip()
            self._content_type = content_type or None
            self._spool = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
            self._size = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        chunk = data[start:end]
        if self._es_archivo:
            self._size += len(chunk)
            self._total += len(chunk)
            if self._size > self._per_file_max:
                raise _RechazoSubida("per_file_limit", filename=self._nombre)
            if self._total > self._total_max:
                raise _RechazoSubida("total_limit", attempted_total=self._total)
            try:
                self._spool.write(chunk)
            except OSError as error:
                raise _RechazoSubida(
                    "read_error",
                    filename=self._nombre,
                    error_type=type(error).__name__,
                ) from error
        elif self._campo == "directory":
            self._buffer_dir += chunk
            if len(self._buffer_dir) > 8192:
                raise _RechazoSubida("invalid_directory")
        # Otros campos se descartan sin acumular.

    def on_part_end(self) -> None:
        if self._es_archivo:
            self._spool.seek(0)
            self.archivos.append((self._nombre, self._spool, self._size, self._content_type))
            self._spool = None
        elif self._campo == "directory":
            self.directory_value = _decodificar_campo(bytes(self._buffer_dir)) or "/"

    def on_end(self) -> None:
        self.finalizado = True


async def _parsear_subida(
    request: Request,
    per_file_max: int,
    total_max: int,
) -> tuple[str, list[tuple[str, tempfile.SpooledTemporaryFile, int, str | None]]]:
    """Parsea el multipart contando bytes reales y cerrando todo al fallar.

    Devuelve (directorio validado, archivos) solo si el cuerpo completo y
    bien formado llego; ante cualquier error cierra explicitamente todos
    los spools creados (actual y ya registrados) antes de propagar.
    """
    try:
        _, params = parse_options_header(request.headers.get("content-type", ""))
        boundary = params[b"boundary"]
    except (KeyError, ValueError, TypeError):
        raise HTTPException(status_code=400, detail="There was an error parsing the body")

    handler = _ParserSubida(per_file_max, total_max)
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
    parser = MultipartParser(boundary, callbacks)

    completed = False
    try:
        async for chunk in request.stream():
            parser.write(chunk)
        parser.finalize()
        if not handler.finalizado:
            raise HTTPException(status_code=400, detail="There was an error parsing the body")
        if not handler.archivos:
            raise HTTPException(status_code=422, detail="Selecciona entre 1 y 20 archivos por carga.")
        directory = validar_ruta_archivo(handler.directory_value or "/", "directorio")
        completed = True
        return directory, handler.archivos
    except (MultipartParseError, ValueError) as error:
        raise HTTPException(status_code=400, detail="There was an error parsing the body") from error
    finally:
        if not completed:
            handler.cerrar_todo()


@app.get("/api/services/{service_id}/files")
def service_files(service_id: str, db: Database, user: CurrentUser, directory: str = "/") -> dict:
    service = get_operable_service(service_id, db, user)
    directory = validar_ruta_archivo(directory, "directorio")
    return run_service_client_request(service, "GET", "files", params={"directory": directory})


@app.get("/api/services/{service_id}/file")
def service_file_contents(service_id: str, file: str, db: Database, user: CurrentUser):
    service = get_operable_service(service_id, db, user)
    ruta = validar_ruta_archivo(file, "archivo")
    return {"content": run_service_client_request(service, "GET", "files/contents", params={"file": ruta})}


@app.put("/api/services/{service_id}/file")
def service_file_write(service_id: str, payload: ServiceFileWriteRequest, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    ruta = validar_ruta_archivo(payload.file, "archivo")
    result = run_service_client_request(service, "POST", "files/write", params={"file": ruta}, content=payload.content)
    write_audit(db, user.id, "service.file.write", service.id, {"file": ruta})
    db.commit()
    return result


def _auditar_subida(db: Session, user_id: str, action: str, service_id: str, details: dict) -> None:
    """Audita una subida sin enmascarar nunca el error original.

    Si la escritura de auditoria falla, se revierte la sesion y se registra
    el fallo de auditoria; el error que motivo el evento se propaga intacto.
    """
    try:
        write_audit(db, user_id, action, service_id, details)
        db.commit()
    except Exception:
        # Se registra primero el error original con su traceback. Si el
        # rollback tambien falla, ese segundo error se registra aparte y
        # nunca sustituye al primero ni se propaga al llamador.
        logger.exception("No se pudo registrar la auditoria de subida (%s)", action)
        try:
            db.rollback()
        except Exception:
            logger.exception("Tampoco se pudo revertir la sesion al auditar la subida (%s)", action)


@app.post("/api/services/{service_id}/upload")
async def service_file_upload(
    request: Request,
    service_id: str,
    db: Database,
    user: CurrentUser,
) -> dict[str, object]:
    service = get_operable_service(service_id, db, user)
    per_file_max, total_max = _upload_limits()
    client = service_client_or_503()
    uploaded: list[dict[str, str | int]] = []
    preparados: list[tuple[str, tempfile.SpooledTemporaryFile, int, str | None]] = []
    directory = "/"
    try:
        # Fase 1: parsear y contar TODO el cuerpo (por archivo y acumulado)
        # con spools propios antes de subir el primero a Wings. Si el parseo
        # aborta (limite, truncado, desconexion), _parsear_subida ya cerro
        # explicitamente todos sus temporales.
        directory, preparados = await _parsear_subida(request, per_file_max, total_max)

        # Fase 2: subir solo cuando todo el lote cabe en los limites.
        for filename, limitado, size_bytes, content_type in preparados:
            client.upload_file(service.pterodactyl_identifier, filename, limitado, directory, content_type)
            uploaded.append({"filename": filename, "size_bytes": size_bytes})
    except _RechazoSubida as rechazo:
        if rechazo.reason == "invalid_directory":
            raise HTTPException(status_code=422, detail="La ruta de directorio no es válida.")
        details: dict = {"reason": rechazo.reason}
        if rechazo.filename:
            details["filename"] = rechazo.filename
        if rechazo.reason == "per_file_limit":
            details["limit_bytes"] = per_file_max
            _auditar_subida(db, user.id, "service.file.upload.rejected", service.id, details)
            raise HTTPException(
                status_code=413,
                detail=f"{rechazo.filename} supera el límite de {per_file_max // (1024 * 1024)} MiB.",
            )
        if rechazo.reason == "total_limit":
            details["attempted_total_bytes"] = rechazo.attempted_total
            details["limit_bytes"] = total_max
            _auditar_subida(db, user.id, "service.file.upload.rejected", service.id, details)
            raise HTTPException(
                status_code=413,
                detail=f"La carga supera el límite total de {total_max // (1024 * 1024)} MiB.",
            )
        details["error_type"] = rechazo.error_type or "OSError"
        _auditar_subida(db, user.id, "service.file.upload.rejected", service.id, details)
        raise HTTPException(status_code=502, detail="No se pudo leer el archivo subido.")
    except (HTTPException, ClientDisconnect):
        raise
    except PterodactylError as error:
        if uploaded:
            # Subida parcial: queda auditada antes de propagar el error.
            _auditar_subida(db, user.id, "service.file.upload.partial", service.id, {"files": uploaded, "error_status": error.status_code})
        else:
            _auditar_subida(db, user.id, "service.file.upload.failed", service.id, {"error_status": error.status_code})
        raise HTTPException(status_code=pterodactyl_error_status(error), detail=str(error)) from error
    except Exception as error:
        if uploaded:
            _auditar_subida(db, user.id, "service.file.upload.partial", service.id, {"files": uploaded, "error_type": type(error).__name__})
        else:
            _auditar_subida(db, user.id, "service.file.upload.failed", service.id, {"error_type": type(error).__name__})
        raise
    finally:
        for _, limitado, _, _ in preparados:
            limitado.close()
        client.close()
    _auditar_subida(db, user.id, "service.file.upload", service.id, {"directory": directory, "files": uploaded})
    return {"uploaded": uploaded, "directory": directory}


@app.post("/api/services/{service_id}/folders")
def service_folder_create(service_id: str, payload: ServiceFolderRequest, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    data = payload.model_dump()
    data["root"] = validar_ruta_archivo(payload.root, "raíz")
    data["name"] = validar_nombre_segmento(payload.name, "nombre")
    result = run_service_client_request(service, "POST", "files/create-folder", payload=data)
    write_audit(db, user.id, "service.file.mkdir", service.id, {"root": data["root"], "name": data["name"]})
    db.commit()
    return result


@app.post("/api/services/{service_id}/files/delete")
def service_files_delete(service_id: str, payload: ServiceFileDeleteRequest, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    data = payload.model_dump()
    data["root"] = validar_ruta_archivo(payload.root, "raíz")
    data["files"] = [validar_ruta_archivo(item, "archivo") for item in payload.files]
    result = run_service_client_request(service, "POST", "files/delete", payload=data)
    write_audit(db, user.id, "service.file.delete", service.id, {"root": data["root"], "files": data["files"]})
    db.commit()
    return result


@app.post("/api/services/{service_id}/extract")
def service_archive_extract(service_id: str, payload: ServiceExtractArchiveRequest, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    data = payload.model_dump()
    data["file"] = validar_ruta_archivo(payload.file, "archivo")
    data["root"] = validar_ruta_archivo(payload.root, "raíz")
    client = service_client_or_503()
    try:
        result = client.request(
            "POST",
            service.pterodactyl_identifier,
            "files/decompress",
            params=None,
            payload=data,
            content=None,
        )
    except PterodactylError as error:
        # phase "unknown": el portal no puede saber si Wings ya escribio
        # archivos parciales antes de responder con error.
        _auditar_subida(db, user.id, "service.file.extract.failed", service.id, {
            "file": data["file"],
            "root": data["root"],
            "phase": "unknown",
            "category": error.kind,
            "error_status": error.status_code,
        })
        raise HTTPException(status_code=pterodactyl_error_status(error), detail=str(error)) from error
    except Exception as error:
        _auditar_subida(db, user.id, "service.file.extract.failed", service.id, {
            "file": data["file"],
            "root": data["root"],
            "phase": "unknown",
            "error_type": type(error).__name__,
        })
        raise
    finally:
        try:
            client.close()
        except Exception:
            logger.exception("No se pudo cerrar el cliente de Pterodactyl tras la extraccion")
    _auditar_subida(db, user.id, "service.file.extract", service.id, {"file": data["file"], "root": data["root"]})
    return result


@app.get("/api/services/{service_id}/backups")
def service_backups(service_id: str, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    return run_service_client_request(service, "GET", "backups")


@app.post("/api/services/{service_id}/backups")
def service_backup_create(service_id: str, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    result = run_service_client_request(service, "POST", "backups", payload={})
    write_audit(db, user.id, "service.backup.create", service.id, {})
    db.commit()
    return result


@app.patch("/api/services/{service_id}/startup")
def service_startup_variable(service_id: str, payload: ServiceStartupVariableRequest, db: Database, user: CurrentUser) -> dict:
    service = get_operable_service(service_id, db, user)
    result = run_service_client_request(service, "PUT", "startup/variable", payload=payload.model_dump())
    write_audit(db, user.id, "service.startup.update", service.id, {"key": payload.key})
    db.commit()
    return result


@app.post("/api/admin/plans", status_code=status.HTTP_201_CREATED)
def create_plan(payload: PlanCreate, db: Database, admin: AdminUser) -> dict:
    plan = Plan(**payload.model_dump())
    db.add(plan)
    db.flush()
    write_audit(db, admin.id, "plan.create", plan.id, {"name": plan.name})
    db.commit()
    db.refresh(plan)
    return serialize_plan(plan)


@app.patch("/api/admin/plans/{plan_id}")
def update_plan(plan_id: str, payload: PlanUpdate, db: Database, admin: AdminUser) -> dict:
    plan = db.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="No se encontró el plan.")
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    for field, value in changes.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(plan, field, value)
    write_audit(db, admin.id, "plan.update", plan.id, changes)
    db.commit()
    db.refresh(plan)
    return serialize_plan(plan)


@app.get("/api/admin/plans")
def admin_list_plans(db: Database, _: AdminUser) -> list[dict]:
    return [serialize_plan(plan) for plan in db.scalars(select(Plan).order_by(Plan.created_at)).all()]


@app.get("/api/admin/contracts")
def admin_list_contracts(db: Database, _: AdminUser) -> list[dict]:
    expire_due_contracts(db)
    contracts = db.scalars(select(Contract).order_by(Contract.created_at.desc())).all()
    return [serialize_contract(db, contract) for contract in contracts]


@app.patch("/api/admin/contracts/{contract_id}/capacity")
def update_contract_capacity(
    contract_id: str,
    payload: ContractCapacityUpdate,
    db: Database,
    admin: AdminUser,
) -> dict:
    contract = db.get(Contract, contract_id)
    if contract is None:
        raise HTTPException(status_code=404, detail="No se encontró el contrato.")
    used_services = db.scalar(select(func.count(HostedService.id)).where(HostedService.contract_id == contract.id)) or 0
    new_capacity = contract.service_slots + payload.extra_service_slots
    if new_capacity < used_services:
        raise HTTPException(status_code=409, detail=f"El contrato ya tiene {used_services} servicio(s) asignados.")
    contract.extra_service_slots = payload.extra_service_slots
    write_audit(db, admin.id, "contract.capacity", contract.id, {"extra_service_slots": contract.extra_service_slots})
    db.commit()
    db.refresh(contract)
    return serialize_contract(db, contract)


@app.get("/api/admin/services")
def admin_list_services(db: Database, _: AdminUser) -> list[dict]:
    expire_due_contracts(db)
    services = db.scalars(select(HostedService).order_by(HostedService.created_at.desc())).all()
    return [serialize_hosted_service(db, service) for service in services]


@app.get("/api/admin/users")
def admin_list_users(db: Database, _: AdminUser, search: str = "") -> list[dict]:
    query = select(User).order_by(User.created_at.desc())
    if search.strip():
        query = query.where(User.email.ilike(f"%{search.strip()}%"))
    users = db.scalars(query).all()
    return [
        {
            "id": user.id,
            "email": user.email,
            "display_name": user.display_name,
            "role": user.role,
            "is_active": user.is_active,
            "email_verified": db.get(VerifiedEmail, user.id) is not None,
            "contract_count": db.scalar(select(func.count(Contract.id)).where(Contract.user_id == user.id)) or 0,
            "service_count": db.scalar(select(func.count(HostedService.id)).where(HostedService.user_id == user.id)) or 0,
            "created_at": user.created_at,
        }
        for user in users
    ]


@app.post("/api/admin/staff", status_code=status.HTTP_201_CREATED)
def invite_staff(payload: StaffInviteRequest, db: Database, admin: AdminUser) -> dict:
    email = str(payload.email).strip().lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese correo.")
    user = User(
        email=email,
        display_name=payload.display_name,
        password_hash=password_hasher.hash(secrets.token_urlsafe(32)),
        role=payload.role,
    )
    db.add(user)
    db.flush()
    db.add(VerifiedEmail(user_id=user.id))
    reset_token = issue_one_time_token(db, PasswordResetToken, user.id, timedelta(hours=24))
    write_audit(db, admin.id, "staff.invite", user.id, {"email": email, "role": user.role})
    db.commit()
    try:
        send_portal_email(
            user.email,
            "Invitación a ByteIN Hosting",
            f"Hola {user.display_name},\n\nSe creó una cuenta de {user.role} para ByteIN Hosting. Define tu contraseña desde este enlace:\n{email_link('reset_token', reset_token)}\n\nEl enlace vence en 24 horas.",
        )
    except Exception as error:
        logger.exception("No se pudo enviar el correo de invitación al personal")
        raise HTTPException(status_code=503, detail="La cuenta se creó, pero no se pudo enviar el correo de invitación.") from error
    return serialize_user(user)


@app.patch("/api/admin/users/{user_id}/active")
def update_user_active(user_id: str, payload: UserActiveUpdate, db: Database, admin: AdminUser) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No se encontró la cuenta.")
    if user.id == admin.id and not payload.is_active:
        raise HTTPException(status_code=409, detail="No puedes desactivar tu propia cuenta.")
    if user.role == "admin" and user.is_active and not payload.is_active:
        active_admins = db.scalar(select(func.count(User.id)).where(User.role == "admin", User.is_active.is_(True))) or 0
        if active_admins <= 1:
            raise HTTPException(status_code=409, detail="No puedes desactivar el último administrador activo.")
    if user.is_active and not payload.is_active:
        sync_user_services(db, user, suspended=True)
        db.execute(UserSession.__table__.delete().where(UserSession.user_id == user.id))
    elif not user.is_active and payload.is_active:
        sync_user_services(db, user, suspended=False)
    user.is_active = payload.is_active
    write_audit(db, admin.id, "account.active", user.id, {"is_active": user.is_active})
    db.commit()
    return {**serialize_user(user), "is_active": user.is_active}


@app.patch("/api/admin/users/{user_id}/role")
def update_user_role(user_id: str, payload: UserRoleUpdate, db: Database, admin: AdminUser) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No se encontró la cuenta.")
    if user.id == admin.id:
        raise HTTPException(status_code=409, detail="No puedes cambiar tu propio rol.")
    if user.role == "admin" and payload.role != "admin":
        active_admins = db.scalar(select(func.count(User.id)).where(User.role == "admin", User.is_active.is_(True))) or 0
        if user.is_active and active_admins <= 1:
            raise HTTPException(status_code=409, detail="No puedes quitar el rol al último administrador activo.")
    if payload.role in {"admin", "support"} and user.role == "customer":
        contracts = db.scalar(select(func.count(Contract.id)).where(Contract.user_id == user.id)) or 0
        services = db.scalar(select(func.count(HostedService.id)).where(HostedService.user_id == user.id)) or 0
        if contracts or services:
            raise HTTPException(status_code=409, detail="No se puede convertir una cuenta de cliente con contratos o servicios en personal.")
    user.role = payload.role
    db.execute(UserSession.__table__.delete().where(UserSession.user_id == user.id))
    write_audit(db, admin.id, "account.role", user.id, {"role": user.role})
    db.commit()
    return {**serialize_user(user), "is_active": user.is_active}


@app.patch("/api/admin/contracts/{contract_id}")
def update_contract_status(contract_id: str, payload: ContractStatusUpdate, db: Database, admin: AdminUser) -> dict:
    contract = db.get(Contract, contract_id)
    if contract is None:
        raise HTTPException(status_code=404, detail="No se encontró el contrato.")
    next_status = payload.status
    if contract.status in {"cancelled", "expired"} and next_status != contract.status:
        raise HTTPException(status_code=409, detail="Los contratos cancelados o vencidos son históricos; crea un ciclo nuevo.")
    previous_status = contract.status
    if next_status == "active" and previous_status == "pending":
        now = utc_now()
        contract.starts_at = now
        contract.expires_at = add_calendar_months(now, contract.duration_months)
        contract.payment_status = "paid"
        proof = db.scalar(
            select(PaymentProof).where(PaymentProof.contract_id == contract.id, PaymentProof.status == "pending")
        )
        if proof:
            proof.status = "accepted"
            proof.reviewed_by = admin.id
            proof.reviewed_at = now
            proof.review_note = "Pago confirmado desde la administración de contratos."
    elif next_status == "active" and previous_status == "suspended":
        if contract.expires_at is None or as_utc(contract.expires_at) <= utc_now():
            raise HTTPException(status_code=409, detail="El período contratado ya venció. Debe registrarse un nuevo ciclo antes de reactivar.")
        # Reactivation resumes the paid period; it does not grant a fresh billing cycle.
    if next_status in {"suspended", "cancelled", "expired"} and previous_status != next_status:
        sync_contract_servers(db, contract, suspended=True)
    elif next_status == "active" and previous_status == "suspended":
        sync_contract_servers(db, contract, suspended=False)
    contract.status = next_status
    contract.reviewed_by = admin.id
    write_audit(db, admin.id, "contract.status", contract.id, {"status": next_status, "payment_status": contract.payment_status})
    db.commit()
    db.refresh(contract)
    return serialize_contract(db, contract)


@app.get("/api/admin/audit")
def list_audit_events(db: Database, _: AdminUser) -> list[dict]:
    events = db.scalars(select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(100)).all()
    return [
        {
            "id": event.id,
            "actor_id": event.actor_id,
            "action": event.action,
            "target_id": event.target_id,
            "details": json.loads(event.details),
            "created_at": event.created_at,
        }
        for event in events
    ]


@app.get("/api/support/tickets")
def list_support_tickets(
    db: Database,
    user: CurrentUser,
    ticket_status: Literal["open", "waiting_customer", "waiting_support", "resolved", "closed"] | None = None,
) -> list[dict]:
    query = select(SupportTicket).order_by(SupportTicket.updated_at.desc())
    if user.role == "customer":
        query = query.where(SupportTicket.user_id == user.id)
    elif user.role not in {"support", "admin"}:
        raise HTTPException(status_code=403, detail="No tienes acceso a soporte.")
    if ticket_status:
        query = query.where(SupportTicket.status == ticket_status)
    return [serialize_support_ticket(db, ticket) for ticket in db.scalars(query).all()]


@app.post("/api/support/tickets", status_code=status.HTTP_201_CREATED)
def create_support_ticket(payload: SupportTicketCreate, db: Database, user: CurrentUser) -> dict:
    if user.role != "customer":
        raise HTTPException(status_code=403, detail="Solo los clientes pueden crear tickets.")
    subject = payload.subject.strip()
    body = payload.body.strip()
    if not subject or not body:
        raise HTTPException(status_code=422, detail="Asunto y mensaje no pueden quedar vacíos.")
    ticket = SupportTicket(user_id=user.id, subject=subject, status="open")
    db.add(ticket)
    db.flush()
    db.add(SupportMessage(ticket_id=ticket.id, sender_id=user.id, body=body))
    write_audit(db, user.id, "support.ticket.create", ticket.id, {"subject": ticket.subject})
    db.commit()
    db.refresh(ticket)
    return serialize_support_ticket(db, ticket)


@app.get("/api/support/tickets/{ticket_id}")
def get_support_ticket(ticket_id: str, db: Database, user: CurrentUser) -> dict:
    ticket = support_ticket_or_404(db, ticket_id, user)
    return serialize_support_ticket(db, ticket)


@app.post("/api/support/tickets/{ticket_id}/messages")
def reply_support_ticket(ticket_id: str, payload: SupportMessageCreate, db: Database, user: CurrentUser) -> dict:
    ticket = support_ticket_or_404(db, ticket_id, user)
    if ticket.status == "closed":
        raise HTTPException(status_code=409, detail="El ticket está cerrado.")
    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=422, detail="El mensaje no puede estar vacío.")
    db.add(SupportMessage(ticket_id=ticket.id, sender_id=user.id, body=body))
    ticket.status = "waiting_support" if user.role == "customer" else "waiting_customer"
    ticket.updated_at = utc_now()
    write_audit(db, user.id, "support.ticket.reply", ticket.id, {"role": user.role})
    db.commit()
    db.refresh(ticket)
    return serialize_support_ticket(db, ticket)


@app.patch("/api/support/tickets/{ticket_id}/status")
def update_support_ticket_status(ticket_id: str, payload: SupportTicketStatusUpdate, db: Database, user: SupportUser) -> dict:
    ticket = support_ticket_or_404(db, ticket_id, user)
    if user.role == "support" and payload.status == "closed":
        raise HTTPException(status_code=403, detail="Solo un administrador puede cerrar definitivamente un ticket.")
    ticket.status = payload.status
    ticket.updated_at = utc_now()
    write_audit(db, user.id, "support.ticket.status", ticket.id, {"status": ticket.status})
    db.commit()
    db.refresh(ticket)
    return serialize_support_ticket(db, ticket)


@app.patch("/api/support/tickets/{ticket_id}/assignment")
def assign_support_ticket(ticket_id: str, payload: SupportTicketAssign, db: Database, admin: AdminUser) -> dict:
    ticket = db.get(SupportTicket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="No se encontró el ticket.")
    if payload.assigned_to:
        agent = db.get(User, payload.assigned_to)
        if agent is None or not agent.is_active or agent.role != "support":
            raise HTTPException(status_code=400, detail="El responsable debe ser un agente de soporte activo.")
    ticket.assigned_to = payload.assigned_to
    ticket.updated_at = utc_now()
    write_audit(db, admin.id, "support.ticket.assign", ticket.id, {"assigned_to": ticket.assigned_to})
    db.commit()
    db.refresh(ticket)
    return serialize_support_ticket(db, ticket)
