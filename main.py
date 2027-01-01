import os
import json
import math
import zlib
import struct
import requests
from security_core import (
    logger, verificar_rate_limit, crear_jwt, verificar_jwt,
    validar_firma_webhook, ahora_ar_iso
)

from datetime import datetime
from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Optional

app = FastAPI(title="Central Operativa McDelivery")

ORIGENES_PERMITIDOS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "https://central-delivery-s5z0.onrender.com").split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGENES_PERMITIDOS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")


CLAVE_SUPER_ADMIN = os.getenv("ADMIN_PASSWORD", "").strip()
CLAVE_WEBHOOK = os.getenv("WEBHOOK_SECRET", "").strip()
CLAVE_LOCAL = os.getenv("CLAVE_LOCAL", "").strip()
TURSO_URL = os.getenv("TURSO_URL", "").replace("libsql://", "https://")
TURSO_TOKEN = os.getenv("TURSO_TOKEN", "")
sesion_http = requests.Session()

class FilaDict(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)

class TursoCursor:
    def __init__(self):
        self.rows = []
    def execute(self, sql, params=()):
        args = []
        for p in params:
            if p is None: args.append({"type": "null"})
            elif isinstance(p, int): args.append({"type": "integer", "value": str(p)})
            elif isinstance(p, float): args.append({"type": "float", "value": p})
            else: args.append({"type": "text", "value": str(p)})
        res = sesion_http.post(
            f"{TURSO_URL}/v2/pipeline",
            headers={"Authorization": f"Bearer {TURSO_TOKEN}", "Content-Type": "application/json"},
            json={"requests": [{"type": "execute", "stmt": {"sql": sql, "args": args}}, {"type": "close"}]}
        )
        data = res.json()
        result = data["results"][0]
        if result["type"] == "error":
            raise Exception(result["error"]["message"])
        resp = result["response"]["result"]
        cols = [c["name"] for c in resp["cols"]]
        self.rows = [FilaDict(zip(cols, [v.get("value") for v in r])) for r in resp["rows"]]
        for r in self.rows:
            for k, v in r.items():
                if k in ("id", "disponible", "repartidor_id", "cantidad") and v is not None: r[k] = int(v)
                elif k in ("tarifa_envio", "propina", "lat", "lon", "sucursal_lat", "sucursal_lon", "total_tarifas", "total_propinas") and v is not None: r[k] = float(v)
        return self
    def fetchone(self):
        return self.rows[0] if self.rows else None
    def fetchall(self):
        return self.rows

class TursoConn:
    def cursor(self): return TursoCursor()
    def commit(self): pass
    def close(self): pass

def get_db():
    return TursoConn()

def init_db():
    cursor = get_db().cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS administradores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre TEXT NOT NULL,
            clave TEXT UNIQUE NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS repartidores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre TEXT NOT NULL,
            usuario TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            vehiculo TEXT NOT NULL,
            telefono TEXT DEFAULT '',
            dni TEXT DEFAULT '',
            patente TEXT DEFAULT '',
            disponible INTEGER DEFAULT 1,
            lat REAL DEFAULT -34.5885,
            lon REAL DEFAULT -58.3974
        )
    """)
    for col in ["telefono", "dni", "patente"]:
        try: cursor.execute(f"ALTER TABLE repartidores ADD COLUMN {col} TEXT DEFAULT ''")
        except Exception: pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS webhook_eventos (
            event_id TEXT PRIMARY KEY,
            recibido_en TEXT NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS order_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pedido_id TEXT NOT NULL,
            estado_anterior TEXT,
            estado_nuevo TEXT NOT NULL,
            actor TEXT NOT NULL,
            detalle TEXT DEFAULT '',
            creado_en TEXT NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS pedidos (
            orden_id TEXT PRIMARY KEY,
            sucursal TEXT NOT NULL,
            sucursal_lat REAL DEFAULT -34.5885,
            sucursal_lon REAL DEFAULT -58.3974,
            direccion_cliente TEXT NOT NULL,
            productos TEXT NOT NULL,
            tarifa_envio REAL NOT NULL,
            propina REAL DEFAULT 0,
            estado TEXT NOT NULL,
            repartidor_id INTEGER,
            repartidor_nombre TEXT,
            hora_creacion TEXT,
            hora_entrega TEXT,
            fecha_creacion TEXT
        )
    """)
    try: cursor.execute("ALTER TABLE pedidos ADD COLUMN fecha_creacion TEXT")
    except Exception: pass
    for col in ["piso_depto", "telefono_cliente"]:
        try: cursor.execute(f"ALTER TABLE pedidos ADD COLUMN {col} TEXT DEFAULT ''")
        except Exception: pass


    cursor.execute("""
        CREATE TABLE IF NOT EXISTS mensajes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repartidor_id INTEGER NOT NULL,
            emisor TEXT NOT NULL,
            texto TEXT NOT NULL,
            hora TEXT NOT NULL
        )
    """)

init_db()
def verificar_cualquier_admin(clave: Optional[str]):
    if not clave:
        raise HTTPException(status_code=401, detail="No autorizado")
    if clave == CLAVE_SUPER_ADMIN:
        return "SUPER_ADMIN"
    cursor = get_db().cursor()
    cursor.execute("SELECT id, nombre FROM administradores WHERE clave = ?", (clave,))
    adm = cursor.fetchone()
    if adm:
        return "ADMIN"
    raise HTTPException(status_code=401, detail="Clave incorrecta")

def verificar_super_admin(clave: Optional[str]):
    if clave != CLAVE_SUPER_ADMIN:
        raise HTTPException(status_code=403, detail="Solo el Super Administrador puede hacer esto")

def calcular_distancia_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    return R * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))

class LoginAdmin(BaseModel):
    clave: str

class NuevoSubAdmin(BaseModel):
    nombre: str
    clave: str

class LoginRepartidor(BaseModel):
    usuario: str
    password: str

class NuevoRepartidor(BaseModel):
    clave_admin: str
    nombre: str
    usuario: str
    password: str
    vehiculo: str
    telefono: str = ""
    dni: str = ""
    patente: str = ""

class PedidoEntrante(BaseModel):
    orden_id: str
    sucursal: str
    sucursal_lat: float = -34.5945
    sucursal_lon: float = -58.4024
    direccion_cliente: str
    piso_depto: str = ""
    telefono_cliente: str = ""
    productos: List[str]
    tarifa_envio: float
    propina: float = 0.0

class UbicacionGPS(BaseModel):
    lat: float
    lon: float

class NuevoMensaje(BaseModel):
    repartidor_id: int
    emisor: str
    texto: str

@app.post("/login/admin")
def login_admin(datos: LoginAdmin, request: Request):
    verificar_rate_limit(request)
    rol = verificar_cualquier_admin(datos.clave)
    token = crear_jwt(rol=rol, actor=rol, horas_validez=12)
    return {"acceso": True, "rol": rol, "token": token}

@app.get("/health")
def healthcheck():
    return {"status": "ok", "ts": ahora_ar_iso()}

@app.post("/administradores")
def crear_sub_admin(datos: NuevoSubAdmin, x_admin_key: Optional[str] = Header(None)):
    verificar_super_admin(x_admin_key)
    if datos.clave.strip() == CLAVE_SUPER_ADMIN:
        raise HTTPException(status_code=400, detail="Esa clave ya está en uso")
    cursor = get_db().cursor()
    try:
        cursor.execute("INSERT INTO administradores (nombre, clave) VALUES (?, ?)", (datos.nombre.strip(), datos.clave.strip()))
    except Exception:
        raise HTTPException(status_code=400, detail="Esa clave de administrador ya existe")
    return {"mensaje": "Administrador creado"}

@app.get("/administradores")
def listar_sub_admins(x_admin_key: Optional[str] = Header(None)):
    verificar_super_admin(x_admin_key)
    cursor = get_db().cursor()
    cursor.execute("SELECT id, nombre, clave FROM administradores")
    return [dict(r) for r in cursor.fetchall()]

@app.delete("/administradores/{adm_id}")
def borrar_sub_admin(adm_id: int, x_admin_key: Optional[str] = Header(None)):
    verificar_super_admin(x_admin_key)
    cursor = get_db().cursor()
    cursor.execute("DELETE FROM administradores WHERE id = ?", (adm_id,))
    return {"ok": True}

@app.post("/login/repartidor")
def login_repartidor(datos: LoginRepartidor):
    cursor = get_db().cursor()
    cursor.execute("SELECT id, nombre, usuario, vehiculo FROM repartidores WHERE usuario = ? AND password = ?", (datos.usuario.lower().strip(), datos.password.strip()))
    rep = cursor.fetchone()
    if rep: return dict(rep)
    raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos")

@app.post("/repartidores")
def crear_repartidor(rep: NuevoRepartidor):
    verificar_cualquier_admin(rep.clave_admin)
    cursor = get_db().cursor()
    try:
        cursor.execute(
            "INSERT INTO repartidores (nombre, usuario, password, vehiculo, telefono, dni, patente, disponible) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
            (rep.nombre.strip(), rep.usuario.lower().strip(), rep.password.strip(), rep.vehiculo, rep.telefono.strip(), rep.dni.strip(), rep.patente.upper().strip())
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Ese nombre de usuario ya existe")
    return {"mensaje": f"Usuario {rep.usuario} creado"}

@app.get("/repartidores")
def listar_repartidores(x_admin_key: Optional[str] = Header(None)):
    verificar_cualquier_admin(x_admin_key)
    cursor = get_db().cursor()
    cursor.execute("SELECT id, nombre, usuario, vehiculo, telefono, dni, patente, disponible, lat, lon FROM repartidores")
    return [dict(row) for row in cursor.fetchall()]

@app.delete("/repartidores/{rep_id}")
def eliminar_repartidor(rep_id: int, x_admin_key: Optional[str] = Header(None)):
    verificar_cualquier_admin(x_admin_key)
    cursor = get_db().cursor()
    cursor.execute("DELETE FROM repartidores WHERE id = ?", (rep_id,))
    return {"mensaje": "Repartidor eliminado"}

@app.put("/repartidores/{rep_id}/ubicacion")
def actualizar_ubicacion(rep_id: int, gps: UbicacionGPS):
    cursor = get_db().cursor()
    cursor.execute("UPDATE repartidores SET lat = ?, lon = ? WHERE id = ?", (gps.lat, gps.lon, rep_id))
    return {"ok": True}

@app.put("/repartidores/{rep_id}/disponibilidad/{estado}")
def cambiar_disponibilidad(rep_id: int, estado: int):
    cursor = get_db().cursor()
    cursor.execute("UPDATE repartidores SET disponible = ? WHERE id = ?", (estado, rep_id))
    return {"ok": True, "disponible": estado}

@app.get("/repartidores/{rep_id}/resumen")
def resumen_repartidor(rep_id: int):
    cursor = get_db().cursor()
    cursor.execute("""
        SELECT COUNT(*) as cantidad, COALESCE(SUM(tarifa_envio), 0) as total_tarifas, COALESCE(SUM(propina), 0) as total_propinas
        FROM pedidos WHERE repartidor_id = ? AND estado = 'ENTREGADO'
    """, (rep_id,))
    res = dict(cursor.fetchone())
    res["total_general"] = res["total_tarifas"] + res["total_propinas"]
    return res

@app.post("/webhook/mcdonalds")
async def recibir_pedido(request: Request, token: Optional[str] = None, x_admin_key: Optional[str] = Header(None), x_webhook_signature: Optional[str] = Header(None), x_event_id: Optional[str] = Header(None)):
    raw_body = await request.body()
    if not validar_firma_webhook(raw_body, x_webhook_signature or "", token or x_admin_key or ""):
        try:
            verificar_cualquier_admin(x_admin_key)
        except Exception:
            raise HTTPException(status_code=401, detail="Firma HMAC o clave de webhook inválida")

    datos = json.loads(raw_body.decode("utf-8"))
    event_id = (x_event_id or str(datos.get("event_id") or "")).strip()
    if event_id:
        c_chk = get_db().cursor()
        try:
            c_chk.execute("INSERT INTO webhook_eventos (event_id, recibido_en) VALUES (?, ?)", (event_id, ahora_ar_iso()))
        except Exception:
            return {"mensaje": "Evento ya procesado (idempotente)", "event_id": event_id}

    orden_id = str(datos.get("orden_id") or datos.get("order_id") or datos.get("id") or f"AUTO-{int(datetime.now().timestamp())}")
    sucursal = str(datos.get("sucursal") or datos.get("store") or "McDonald's Av. Santa Fe 2468")
    sucursal_lat = float(datos.get("sucursal_lat") or -34.5945)
    sucursal_lon = float(datos.get("sucursal_lon") or -58.4024)
    direccion_cliente = str(datos.get("direccion_cliente") or datos.get("address") or datos.get("direccion") or "").strip()
    if not direccion_cliente:
        raise HTTPException(status_code=400, detail="Falta la dirección de entrega")

    piso_depto = str(datos.get("piso_depto") or datos.get("floor") or datos.get("depto") or "").strip()
    telefono_cliente = str(datos.get("telefono_cliente") or datos.get("phone") or datos.get("telefono") or "").strip()
    productos_raw = datos.get("productos") or datos.get("items") or ["Pedido McDelivery"]
    productos = productos_raw if isinstance(productos_raw, list) else [str(productos_raw)]
    tarifa_envio = float(datos.get("tarifa_envio") or datos.get("fee") or 2500)
    propina = float(datos.get("propina") or datos.get("tip") or 0)

    cursor = get_db().cursor()
    cursor.execute("SELECT * FROM repartidores WHERE disponible = 1")
    libres = cursor.fetchall()

    rep_id = None
    rep_nombre = None
    estado = "PENDIENTE"

    if libres:
        def dist_segura(r):
            try:
                if not r["lat"] or not r["lon"] or not sucursal_lat or not sucursal_lon:
                    return 999999
                return calcular_distancia(float(sucursal_lat), float(sucursal_lon), float(r["lat"]), float(r["lon"]))
            except Exception:
                return 999999
        mejor_rep = min(libres, key=dist_segura)

        rep_id = mejor_rep["id"]
        rep_nombre = f"{mejor_rep['nombre']} ({mejor_rep['vehiculo']})"
        estado = "ASIGNADO"
        cursor.execute("UPDATE repartidores SET disponible = 0 WHERE id = ?", (rep_id,))

    ahora = datetime.now()
    try:
        cursor.execute("""
            INSERT INTO pedidos (orden_id, sucursal, sucursal_lat, sucursal_lon, direccion_cliente, piso_depto, telefono_cliente, productos, tarifa_envio, propina, estado, repartidor_id, repartidor_nombre, hora_creacion, fecha_creacion)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (orden_id, sucursal, sucursal_lat, sucursal_lon, direccion_cliente, piso_depto, telefono_cliente, json.dumps(productos), tarifa_envio, propina, estado, rep_id, rep_nombre, ahora.strftime("%H:%M"), ahora.strftime("%Y-%m-%d")))
    except Exception:
        raise HTTPException(status_code=400, detail="Ese N° de orden ya está registrado")
    cursor.execute(
        "INSERT INTO order_events (pedido_id, estado_anterior, estado_nuevo, actor, detalle, creado_en) VALUES (?, ?, ?, ?, ?, ?)",
        (orden_id, None, estado, "webhook_local", f"Asignado a {rep_nombre}" if rep_id else "En cola", ahora_ar_iso())
    )

    return {"mensaje": "Pedido registrado", "orden_id": orden_id, "estado": estado, "repartidor": rep_nombre}

@app.get("/pedidos")
def listar_pedidos():
    cursor = get_db().cursor()
    cursor.execute("SELECT * FROM pedidos ORDER BY rowid DESC")
    filas = [dict(row) for row in cursor.fetchall()]
    for f in filas:
        f["productos"] = json.loads(f["productos"])
    return filas

@app.put("/pedidos/{orden_id}/asignar/{repartidor_id}")
def asignar_manual(orden_id: str, repartidor_id: int, x_admin_key: Optional[str] = Header(None)):
    rol = verificar_cualquier_admin(x_admin_key)
    cursor = get_db().cursor()
    cursor.execute("SELECT estado, repartidor_id FROM pedidos WHERE orden_id = ?", (orden_id,))
    ped_actual = cursor.fetchone()
    if not ped_actual:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    cursor.execute("SELECT * FROM repartidores WHERE id = ?", (repartidor_id,))
    rep = cursor.fetchone()
    if not rep:
        raise HTTPException(status_code=404, detail="Repartidor no encontrado")

    rep_nombre = f"{rep['nombre']} ({rep['vehiculo']})"
    cursor.execute(
        "UPDATE pedidos SET estado = 'ASIGNADO', repartidor_id = ?, repartidor_nombre = ? WHERE orden_id = ? AND estado = ?",
        (repartidor_id, rep_nombre, orden_id, ped_actual["estado"])
    )
    if cursor.rowcount == 0:
        raise HTTPException(status_code=409, detail="El pedido ya fue tomado por otro despachador")

    cursor.execute("UPDATE repartidores SET disponible = 0 WHERE id = ?", (repartidor_id,))
    if ped_actual["repartidor_id"] and ped_actual["repartidor_id"] != repartidor_id:
        cursor.execute("SELECT COUNT(*) as c FROM pedidos WHERE repartidor_id = ? AND estado = 'ASIGNADO'", (ped_actual["repartidor_id"],))
        if cursor.fetchone()["c"] == 0:
            cursor.execute("UPDATE repartidores SET disponible = 1 WHERE id = ?", (ped_actual["repartidor_id"],))

    cursor.execute(
        "INSERT INTO order_events (pedido_id, estado_anterior, estado_nuevo, actor, detalle, creado_en) VALUES (?, ?, ?, ?, ?, ?)",
        (orden_id, ped_actual["estado"], "ASIGNADO", rol, f"Reasignado a {rep_nombre}", ahora_ar_iso())
    )
    return {"mensaje": "Pedido asignado"}


@app.put("/pedidos/{orden_id}/quitar")
def quitar_pedido(orden_id: str, x_admin_key: Optional[str] = Header(None)):
    verificar_cualquier_admin(x_admin_key)
    cursor = get_db().cursor()
    cursor.execute("SELECT repartidor_id FROM pedidos WHERE orden_id = ?", (orden_id,))
    ped = cursor.fetchone()
    if ped and ped["repartidor_id"]:
        cursor.execute("UPDATE repartidores SET disponible = 1 WHERE id = ?", (ped["repartidor_id"],))
    cursor.execute("UPDATE pedidos SET estado = 'PENDIENTE', repartidor_id = NULL, repartidor_nombre = NULL WHERE orden_id = ?", (orden_id,))
    return {"mensaje": "Pedido quitado"}

@app.put("/pedidos/{orden_id}/estado/{nuevo_estado}")
def cambiar_estado_pedido(orden_id: str, nuevo_estado: str):
    cursor = get_db().cursor()
    cursor.execute("SELECT estado, repartidor_id FROM pedidos WHERE orden_id = ?", (orden_id,))
    ped = cursor.fetchone()
    if not ped:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    if nuevo_estado == "ENTREGADO":
        cursor.execute("UPDATE pedidos SET estado = 'ENTREGADO', hora_entrega = ? WHERE orden_id = ?", (datetime.now().strftime("%H:%M"), orden_id))
        rep_id = ped["repartidor_id"]
        if rep_id:
            cursor.execute("SELECT COUNT(*) as c FROM pedidos WHERE repartidor_id = ? AND estado != 'ENTREGADO'", (rep_id,))
            if cursor.fetchone()["c"] == 0:
                cursor.execute("SELECT orden_id FROM pedidos WHERE estado = 'PENDIENTE' ORDER BY rowid ASC LIMIT 1")
                siguiente_en_fila = cursor.fetchone()
                if siguiente_en_fila:
                    cursor.execute("SELECT nombre, vehiculo FROM repartidores WHERE id = ?", (rep_id,))
                    rep = cursor.fetchone()
                    rep_nombre = f"{rep['nombre']} ({rep['vehiculo']}) - De fila"
                    cursor.execute("UPDATE pedidos SET estado = 'ASIGNADO', repartidor_id = ?, repartidor_nombre = ? WHERE orden_id = ?", (rep_id, rep_nombre, siguiente_en_fila["orden_id"]))
                else:
                    cursor.execute("UPDATE repartidores SET disponible = 1 WHERE id = ?", (rep_id,))
    else:
        cursor.execute("UPDATE pedidos SET estado = ? WHERE orden_id = ?", (nuevo_estado, orden_id))
    cursor.execute(
        "INSERT INTO order_events (pedido_id, estado_anterior, estado_nuevo, actor, detalle, creado_en) VALUES (?, ?, ?, ?, ?, ?)",
        (orden_id, ped["estado"], nuevo_estado, "repartidor_o_central", f"Cambio a {nuevo_estado}", ahora_ar_iso())
    )

    return {"mensaje": f"Estado actualizado a {nuevo_estado}"}


@app.post("/mensajes")
def enviar_mensaje(msg: NuevoMensaje):
    if not msg.texto.strip():
        raise HTTPException(status_code=400, detail="Mensaje vacío")
    cursor = get_db().cursor()
    cursor.execute("INSERT INTO mensajes (repartidor_id, emisor, texto, hora) VALUES (?, ?, ?, ?)", (msg.repartidor_id, msg.emisor, msg.texto.strip(), datetime.now().strftime("%H:%M")))
    return {"ok": True}

@app.get("/mensajes/{rep_id}")
def leer_mensajes(rep_id: int):
    cursor = get_db().cursor()
    cursor.execute("SELECT * FROM mensajes WHERE repartidor_id = ? ORDER BY id ASC LIMIT 30", (rep_id,))
    return [dict(r) for r in cursor.fetchall()]

@app.get("/")
def abrir_app_repartidor():
    return FileResponse("repartidor.html")

@app.get("/admin")
def abrir_panel_admin():
    return FileResponse("panel.html")
@app.get("/local")
def ver_portal_local():
    return FileResponse("local.html")

@app.post("/auth/local")
def login_local(datos: LoginAdmin):
    if datos.clave == CLAVE_LOCAL or datos.clave == CLAVE_SUPER_ADMIN:
        return {"ok": True}
    raise HTTPException(status_code=401, detail="Clave de local incorrecta")


@app.get("/manifest.json")
def obtener_manifest():
    return FileResponse("manifest.json")

@app.get("/sw.js")
def obtener_sw():
    return FileResponse("sw.js", media_type="application/javascript")

@app.get("/icon.png")
def obtener_icono():
    w, h = 512, 512
    raw = b"".join(b"\x00" + b"\xff\xbc\x0d\xff" * w for _ in range(h))
    def chunk(tag, data):
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    return Response(content=png, media_type="image/png")
@app.get("/pedidos/{orden_id}/eventos")
def obtener_eventos_pedido(orden_id: str, x_admin_key: Optional[str] = Header(None)):
    verificar_cualquier_admin(x_admin_key)
    cursor = get_db().cursor()
    cursor.execute(
        "SELECT estado_anterior, estado_nuevo, actor, detalle, creado_en FROM order_events WHERE pedido_id = ? ORDER BY id ASC",
        (orden_id,)
    )
    return {"orden_id": orden_id, "eventos": cursor.fetchall()}
    
