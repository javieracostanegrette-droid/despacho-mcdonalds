import os
import json
import math
import requests
from datetime import datetime
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List

app = FastAPI(title="Central Operativa McDelivery")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

CLAVE_ADMIN = "admin1234"
TURSO_URL = os.getenv("TURSO_URL", "").replace("libsql://", "https://")
TURSO_TOKEN = os.getenv("TURSO_TOKEN", "")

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
        res = requests.post(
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
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS repartidores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre TEXT NOT NULL,
            usuario TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            vehiculo TEXT NOT NULL,
            disponible INTEGER DEFAULT 1,
            lat REAL DEFAULT -34.5885,
            lon REAL DEFAULT -58.3974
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
    try:
        cursor.execute("ALTER TABLE pedidos ADD COLUMN fecha_creacion TEXT")
    except Exception:
        pass
    conn.commit()
    conn.close()
init_db()

def calcular_distancia_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c

class LoginAdmin(BaseModel):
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

class PedidoEntrante(BaseModel):
    orden_id: str
    sucursal: str
    sucursal_lat: float = -34.5885
    sucursal_lon: float = -58.3974
    direccion_cliente: str
    productos: List[str]
    tarifa_envio: float
    propina: float = 0.0

class UbicacionGPS(BaseModel):
    lat: float
    lon: float

@app.post("/login/admin")
def login_admin(datos: LoginAdmin):
    if datos.clave == CLAVE_ADMIN:
        return {"acceso": True}
    raise HTTPException(status_code=401, detail="Clave de administrador incorrecta")

@app.post("/login/repartidor")
def login_repartidor(datos: LoginRepartidor):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, nombre, usuario, vehiculo FROM repartidores WHERE usuario = ? AND password = ?", (datos.usuario.lower().strip(), datos.password.strip()))
    rep = cursor.fetchone()
    conn.close()
    if rep:
        return dict(rep)
    raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos")

@app.post("/repartidores")
def crear_repartidor(rep: NuevoRepartidor):
    if rep.clave_admin != CLAVE_ADMIN:
        raise HTTPException(status_code=401, detail="No autorizado")
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO repartidores (nombre, usuario, password, vehiculo, disponible) VALUES (?, ?, ?, ?, 1)",
            (rep.nombre, rep.usuario.lower().strip(), rep.password, rep.vehiculo)
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="Ese nombre de usuario ya existe")
    conn.close()
    return {"mensaje": f"Usuario {rep.usuario} creado correctamente"}

@app.get("/repartidores")
def listar_repartidores():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, nombre, usuario, vehiculo, disponible, lat, lon FROM repartidores")
    filas = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return filas

@app.put("/repartidores/{rep_id}/ubicacion")
def actualizar_ubicacion(rep_id: int, gps: UbicacionGPS):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE repartidores SET lat = ?, lon = ? WHERE id = ?", (gps.lat, gps.lon, rep_id))
    conn.commit()
    conn.close()
    return {"ok": True}

@app.get("/repartidores/{rep_id}/resumen")
def resumen_repartidor(rep_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT COUNT(*) as cantidad, 
               COALESCE(SUM(tarifa_envio), 0) as total_tarifas, 
               COALESCE(SUM(propina), 0) as total_propinas
        FROM pedidos 
        WHERE repartidor_id = ? AND estado = 'ENTREGADO'
    """, (rep_id,))
    res = dict(cursor.fetchone())
    conn.close()
    res["total_general"] = res["total_tarifas"] + res["total_propinas"]
    return res

@app.post("/webhook/mcdonalds")
def recibir_pedido(pedido: PedidoEntrante):
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute("SELECT * FROM repartidores WHERE disponible = 1")
    libres = [dict(r) for r in cursor.fetchall()]
    
    estado = "PENDIENTE"
    rep_id = None
    rep_nombre = None
    
    if libres:
        libres.sort(key=lambda r: calcular_distancia_km(r["lat"], r["lon"], pedido.sucursal_lat, pedido.sucursal_lon))
        mas_cercano = libres[0]
        dist = round(calcular_distancia_km(mas_cercano["lat"], mas_cercano["lon"], pedido.sucursal_lat, pedido.sucursal_lon), 2)
        
        estado = "ASIGNADO"
        rep_id = mas_cercano["id"]
        rep_nombre = f"{mas_cercano['nombre']} ({mas_cercano['vehiculo']}) - a {dist} km"
        cursor.execute("UPDATE repartidores SET disponible = 0 WHERE id = ?", (rep_id,))
        
        ahora = datetime.now()
    hora_actual = ahora.strftime("%H:%M")
    fecha_actual = ahora.strftime("%Y-%m-%d")
    try:
        cursor.execute("""
            INSERT INTO pedidos (orden_id, sucursal, sucursal_lat, sucursal_lon, direccion_cliente, productos, tarifa_envio, propina, estado, repartidor_id, repartidor_nombre, hora_creacion, fecha_creacion)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (pedido.orden_id, pedido.sucursal, pedido.sucursal_lat, pedido.sucursal_lon, pedido.direccion_cliente, json.dumps(pedido.productos), pedido.tarifa_envio, pedido.propina, estado, rep_id, rep_nombre, hora_actual, fecha_actual))
        conn.commit()
    except Exception:
        conn.close()
        raise HTTPException(status_code=400, detail="Ese N° de orden ya está registrado")
        
    conn.close()
    return {"mensaje": "Pedido registrado", "estado": estado, "repartidor": rep_nombre}

@app.get("/pedidos")
def listar_pedidos():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM pedidos ORDER BY rowid DESC")
    filas = [dict(row) for row in cursor.fetchall()]
    for f in filas:
        f["productos"] = json.loads(f["productos"])
    conn.close()
    return filas

@app.put("/pedidos/{orden_id}/asignar/{repartidor_id}")
def asignar_manual(orden_id: str, repartidor_id: int):
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute("SELECT repartidor_id FROM pedidos WHERE orden_id = ?", (orden_id,))
    ped_actual = cursor.fetchone()
    if ped_actual and ped_actual["repartidor_id"]:
        cursor.execute("UPDATE repartidores SET disponible = 1 WHERE id = ?", (ped_actual["repartidor_id"],))
        
    cursor.execute("SELECT * FROM repartidores WHERE id = ?", (repartidor_id,))
    rep = cursor.fetchone()
    if not rep:
        conn.close()
        raise HTTPException(status_code=404, detail="Repartidor no encontrado")
        
    rep_nombre = f"{rep['nombre']} ({rep['vehiculo']})"
    cursor.execute("UPDATE pedidos SET estado = 'ASIGNADO', repartidor_id = ?, repartidor_nombre = ? WHERE orden_id = ?", (repartidor_id, rep_nombre, orden_id))
    cursor.execute("UPDATE repartidores SET disponible = 0 WHERE id = ?", (repartidor_id,))
    conn.commit()
    conn.close()
    return {"mensaje": "Pedido asignado"}

@app.put("/pedidos/{orden_id}/quitar")
def quitar_pedido(orden_id: str):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT repartidor_id FROM pedidos WHERE orden_id = ?", (orden_id,))
    ped = cursor.fetchone()
    if ped and ped["repartidor_id"]:
        cursor.execute("UPDATE repartidores SET disponible = 1 WHERE id = ?", (ped["repartidor_id"],))
    cursor.execute("UPDATE pedidos SET estado = 'PENDIENTE', repartidor_id = NULL, repartidor_nombre = NULL WHERE orden_id = ?", (orden_id,))
    conn.commit()
    conn.close()
    return {"mensaje": "Pedido quitado del repartidor"}

@app.put("/pedidos/{orden_id}/estado/{nuevo_estado}")
def cambiar_estado_pedido(orden_id: str, nuevo_estado: str):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT repartidor_id FROM pedidos WHERE orden_id = ?", (orden_id,))
    ped = cursor.fetchone()
    if not ped:
        conn.close()
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
        
    if nuevo_estado == "ENTREGADO":
        hora_fin = datetime.now().strftime("%H:%M")
        cursor.execute("UPDATE pedidos SET estado = 'ENTREGADO', hora_entrega = ? WHERE orden_id = ?", (hora_fin, orden_id))
        if ped["repartidor_id"]:
            cursor.execute("UPDATE repartidores SET disponible = 1 WHERE id = ?", (ped["repartidor_id"],))
    else:
        cursor.execute("UPDATE pedidos SET estado = ? WHERE orden_id = ?", (nuevo_estado, orden_id))
        
    conn.commit()
    conn.close()
    return {"mensaje": f"Estado actualizado a {nuevo_estado}"}

@app.get("/")
def abrir_app_repartidor():
    return FileResponse("repartidor.html")

@app.get("/admin")
def abrir_panel_admin():
    return FileResponse("panel.html")
@app.get("/manifest.json")
def obtener_manifest():
    return FileResponse("manifest.json")
@app.get("/sw.js")
def obtener_sw():
    return FileResponse("sw.js", media_type="application/javascript")
    import zlib, struct
@app.get("/icon.png")
def obtener_icono():
    w, h = 512, 512
    raw = b"".join(b"\x00" + b"\xff\xbc\x0d\xff" * w for _ in range(h))
    def chunk(tag, data):
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    return Response(content=png, media_type="image/png")

