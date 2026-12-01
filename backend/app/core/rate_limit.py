"""Límite de intentos de login (defensa contra fuerza bruta).

Sin dependencias nuevas: contadores en memoria del proceso, con
ventana deslizante de 15 minutos. Fail-open: si algo falla al
evaluar el límite, la petición se permite (nunca bloquea el login
por un error del propio limitador).

La app corre detrás del proxy de Railway, así que la IP real viene
en X-Forwarded-For (primer valor); request.client.host sería la IP
del proxy y compartiría el contador entre todos los usuarios.

Límites:
- 5 intentos fallidos por (IP, correo) en 15 minutos.
- 30 intentos fallidos por IP en 15 minutos (tope agregado).
"""
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

from fastapi import Request
from fastapi.responses import JSONResponse

MAX_FAILED_ATTEMPTS_PER_ACCOUNT = 5
MAX_FAILED_ATTEMPTS_PER_IP = 30
WINDOW_SECONDS = 15 * 60

_failed_by_account: dict = defaultdict(list)
_failed_by_ip: dict = defaultdict(list)


def _real_ip(request: Request) -> str:
    # Railway añade la IP real del cliente AL FINAL de X-Forwarded-For.
    # Si el cliente manda un XFF falsificado, queda a la izquierda y la IP
    # real sigue siendo la última: tomar la última evita que un atacante
    # rote el encabezado para evadir el límite.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1]
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _prune(bucket: list, now: float) -> list:
    return [t for t in bucket if now - t < WINDOW_SECONDS]


def _too_many_response(request: Request, retry_after: int) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "success": False,
            "error": {
                "code": "TOO_MANY_REQUESTS",
                "message": "Demasiados intentos fallidos de inicio de sesión. Inténtalo de nuevo en unos minutos.",
                "details": {},
                "request_id": str(uuid.uuid4()),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "path": request.url.path,
            },
        },
        headers={"Retry-After": str(retry_after)},
    )


def check_login_allowed(request: Request, email: str) -> Optional[JSONResponse]:
    """Devuelve una respuesta 429 si el límite ya se alcanzó, o None si puede seguir."""
    try:
        now = time.time()
        ip = _real_ip(request)
        key = f"{ip}|{(email or '').strip().lower()}"
        _failed_by_account[key] = _prune(_failed_by_account[key], now)
        _failed_by_ip[ip] = _prune(_failed_by_ip[ip], now)
        if (
            len(_failed_by_account[key]) >= MAX_FAILED_ATTEMPTS_PER_ACCOUNT
            or len(_failed_by_ip[ip]) >= MAX_FAILED_ATTEMPTS_PER_IP
        ):
            oldest = min(
                _failed_by_account[key][0] if _failed_by_account[key] else now,
                _failed_by_ip[ip][0] if _failed_by_ip[ip] else now,
            )
            retry_after = max(1, int(WINDOW_SECONDS - (now - oldest)))
            return _too_many_response(request, retry_after)
        return None
    except Exception:
        return None


def record_failed_login(request: Request, email: str) -> None:
    """Registra un intento fallido de login (solo se llama con credenciales inválidas)."""
    try:
        now = time.time()
        ip = _real_ip(request)
        key = f"{ip}|{(email or '').strip().lower()}"
        _failed_by_account[key].append(now)
        _failed_by_ip[ip].append(now)
    except Exception:
        pass
