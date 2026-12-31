import os
import json
import time
import hmac
import base64
import hashlib
import logging
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException, Request

logging.basicConfig(
    level=logging.INFO,
    format='{"ts":"%(asctime)s","level":"%(levelname)s","msg":%(message)s}'
)
logger = logging.getLogger("central_delivery")

JWT_SECRET = os.getenv("JWT_SECRET", "").strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()

_intentos_login: dict[str, list[float]] = {}

def verificar_rate_limit(request: Request, limite: int = 10, ventana_seg: int = 60):
    ip = request.client.host if request.client else "unknown"
    ahora = time.time()
    historial = [t for t in _intentos_login.get(ip, []) if ahora - t < ventana_seg]
    if len(historial) >= limite:
        logger.warning(json.dumps({"evento": "rate_limit_exceeded", "ip": ip}))
        raise HTTPException(status_code=429, detail="Demasiados intentos. Esperá 1 minuto.")
    historial.append(ahora)
    _intentos_login[ip] = historial

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("utf-8")

def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)

def crear_jwt(rol: str, actor: str, horas_validez: int = 12) -> str:
    if not JWT_SECRET:
        raise HTTPException(status_code=500, detail="Falta configurar JWT_SECRET en Render")
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
    exp = int(time.time()) + (horas_validez * 3600)
    payload = _b64url_encode(json.dumps({"rol": rol, "actor": actor, "exp": exp}).encode("utf-8"))
    firma = hmac.new(JWT_SECRET.encode("utf-8"), f"{header}.{payload}".encode("utf-8"), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url_encode(firma)}"

def verificar_jwt(token: str, roles_permitidos: tuple[str, ...]) -> dict:
    if not JWT_SECRET:
        raise HTTPException(status_code=500, detail="Falta configurar JWT_SECRET en Render")
    try:
        partes = token.split(".")
        if len(partes) != 3:
            raise ValueError("Formato inválido")
        header_b64, payload_b64, firma_b64 = partes
        firma_esperada = hmac.new(
            JWT_SECRET.encode("utf-8"), f"{header_b64}.{payload_b64}".encode("utf-8"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(_b64url_encode(firma_esperada), firma_b64):
            raise ValueError("Firma inválida")
        datos = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if datos.get("exp", 0) < time.time():
            raise ValueError("Token expirado")
        if datos.get("rol") not in roles_permitidos:
            raise ValueError("Rol sin permisos")
        return datos
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Sesión inválida o expirada: {e}")

def validar_firma_webhook(raw_body: bytes, firma_header: str, clave_header: str) -> bool:
    if not WEBHOOK_SECRET:
        return False
    if firma_header:
        firma_limpia = firma_header.replace("sha256=", "").strip()
        esperada = hmac.new(WEBHOOK_SECRET.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(esperada, firma_limpia)
    if clave_header:
        return hmac.compare_digest(WEBHOOK_SECRET, clave_header.strip())
    return False

def ahora_ar_iso() -> str:
    tz_ar = timezone(timedelta(hours=-3))
    return datetime.now(tz_ar).strftime("%Y-%m-%d %H:%M:%S")
