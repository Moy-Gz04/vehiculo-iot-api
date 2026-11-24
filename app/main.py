"""API del vehículo IoT (Práctica 2.5): FastAPI + POO + Amazon RDS + WebSocket.

Ejecutar:  uvicorn app.main:app --reload --port 8000
Swagger:   http://localhost:8000/docs
"""
import asyncio
import logging
from pathlib import Path

import pymysql
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.db.conexion import ErrorBaseDatos
from app.documentacion import DESCRIPCION, TAGS, pagina_docs
from app.errores import ErrorNegocio
from app.rutas.admin import admin
from app.rutas.auth import auth
from app.rutas.demos import demos
from app.rutas.estado import estado, historial
from app.rutas.portal import portal_api
from app.rutas.publico import mis, publico
from app.rutas.salud import salud
from app.rutas.vehiculos import comandos, vehiculos
from app.rutas.voz import voz
from app.rutas.ws import ws_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("api")

app = FastAPI(
    title="API Vehículo IoT",
    version="4.3.0",
    description=DESCRIPCION,
    openapi_tags=TAGS,
    docs_url=None,
)


@app.get("/docs", include_in_schema=False)
def documentacion():
    return pagina_docs(app.openapi_url, app.title)

for r in (auth, admin, publico, mis, vehiculos, comandos, estado, historial, demos, voz, ws_router, portal_api, salud):
    app.include_router(r)

# CORS: solo el frontend de CONTROL publicado en GitHub Pages (y los que se agreguen en CORS_ORIGENES).
# CORS no es autenticación: cada operación exige token (Authorization: Bearer) y permiso sobre la unidad.
ORIGENES = [o.strip() for o in os.getenv("CORS_ORIGENES", "https://moy-gz04.github.io").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGENES,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key"],
)

# Portal del proyecto (API, simulador, control y guía del examen) y control remoto web, mismo origen que la API
app.mount("/portal", StaticFiles(directory=Path(__file__).parent / "web" / "portal", html=True), name="portal")
app.mount("/control", StaticFiles(directory=Path(__file__).parent / "web", html=True), name="control")

# Plataforma CONTROL + MONITOREO (práctica 4.2): el mismo repositorio que se publica en GitHub Pages
# (github.com/Moy-Gz04/vehiculo-iot-control), clonado en el EC2. Solo archivos estáticos: no agrega servicios.
PLATAFORMA = Path(os.getenv("PLATAFORMA_DIR", r"C:\vehiculo_iot_control"))
if PLATAFORMA.is_dir():
    app.mount("/plataforma", StaticFiles(directory=PLATAFORMA, html=True), name="plataforma")
else:
    log.info("Plataforma no encontrada en %s (opcional): /plataforma no se publica", PLATAFORMA)


@app.middleware("http")
async def sin_cache_web(request: Request, call_next):
    """El portal, el control y el simulador se revisan en cada visita: así una versión nueva
    aparece al recargar, sin que el navegador siga mostrando la copia que guardó."""
    respuesta = await call_next(request)
    if request.url.path.startswith(("/control", "/portal", "/plataforma")) and not request.url.path.startswith("/portal/api"):
        respuesta.headers["Cache-Control"] = "no-cache"
    return respuesta


@app.get("/control", include_in_schema=False)
def control():
    return RedirectResponse("/control/")


@app.get("/plataforma", include_in_schema=False)
def plataforma():
    return RedirectResponse("/plataforma/")


@app.get("/portal", include_in_schema=False)
def portal():
    return RedirectResponse("/portal/")


@app.get("/", tags=["Sistema"], summary="Comprobar que la API responde")
def raiz():
    return {"api": "Vehículo IoT", "estado": "en línea", "docs": "http://localhost:8000/docs", "control": "http://localhost:8000/control/"}


@app.exception_handler(ErrorNegocio)
async def _negocio(_: Request, e: ErrorNegocio):
    return JSONResponse(status_code=e.codigo_http, content={"detail": e.mensaje})


@app.exception_handler(pymysql.IntegrityError)
async def _integridad(_: Request, e: pymysql.IntegrityError):
    # 1062 = duplicado, 1451/1452 = relación con otros registros
    msg = {1062: "Ya existe un registro con ese nombre, código u orden",
           1451: "No se puede eliminar: otros registros lo utilizan (p. ej. una DEMO usa este comando)"}
    return JSONResponse(status_code=409, content={"detail": msg.get(e.args[0], "Conflicto con datos existentes")})


@app.exception_handler(ErrorBaseDatos)
@app.exception_handler(pymysql.OperationalError)
async def _rds(_: Request, e: Exception):
    log.error("Fallo de base de datos: %s", type(e).__name__)
    return JSONResponse(status_code=503, content={"detail": "Amazon RDS no está disponible en este momento"})


@app.exception_handler(pymysql.MySQLError)
async def _mysql(_: Request, e: pymysql.MySQLError):
    log.error("Error MySQL %s", e.args[0] if e.args else "")
    return JSONResponse(status_code=500, content={"detail": "Error interno al ejecutar el procedimiento"})


@app.on_event("startup")
async def _vigilar_invitados():
    """4.3: cierra solas las pruebas de invitado vencidas o sin señal (y detiene la unidad)."""
    from app.dependencias import app_ctx
    app.state.vigilante = asyncio.create_task(app_ctx.invitados.vigilar())
