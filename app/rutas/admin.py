"""ADMINISTRACIÓN comercial (4.3): solo rol ADMIN (o clave de servicio). Todo cambio queda en auditoría."""
import asyncio
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Path, Query

from app.dependencias import app_ctx, requiere_admin
from app.modelos import admin as a
from app.modelos import esquemas as e
from app.seguridad.sesiones import Actor

admin = APIRouter(prefix="/admin", tags=["Administración"], dependencies=[Depends(requiere_admin)])
RESP = {401: {"description": "Sin sesión"}, 403: {"description": "No es Administrador"},
        404: {"description": "No existe"}, 409: {"description": "Duplicado o en conflicto"},
        422: {"description": "Datos inválidos"}}
IdM = Path(gt=0, description="Identificador del modelo comercial")
IdU = Path(gt=0, description="Identificador de la unidad (= id_vehiculo de Control/Monitoreo)")
IdC = Path(gt=0, description="Identificador del cliente")
Limite = Query(20, ge=1, le=100)
Desde = Query(0, ge=0)


# ---------------- Dashboard ----------------
@admin.get("/resumen", response_model=a.Resumen, responses=RESP, summary="Métricas reales del Dashboard (desde RDS)")
def resumen():
    r = app_ctx.comercial_repo.resumen()
    return {**r, "canales_wss_abiertos": sum(len(g) for g in app_ctx.ws._clientes.values()),
            "generado": datetime.now(timezone.utc)}


# ---------------- Modelos ----------------
@admin.get("/modelos", responses=RESP, summary="Modelos comerciales con número de unidades")
def listar_modelos():
    return app_ctx.comercial_repo.listar_modelos()


@admin.get("/modelos/{id_modelo}", responses=RESP, summary="Modelo con sus capacidades")
def obtener_modelo(id_modelo: int = IdM):
    return app_ctx.comercial.modelo(id_modelo)


@admin.post("/modelos", status_code=201, response_model=e.Creado, responses=RESP, summary="Registrar modelo comercial")
def crear_modelo(datos: a.ModeloEntrada, actor: Actor = Depends(requiere_admin)):
    return {"id": app_ctx.comercial.crear_modelo(actor, datos), "mensaje": "Modelo registrado"}


@admin.put("/modelos/{id_modelo}", response_model=e.Mensaje, responses=RESP, summary="Editar o desactivar modelo")
def actualizar_modelo(datos: a.ModeloActualizar, id_modelo: int = IdM, actor: Actor = Depends(requiere_admin)):
    app_ctx.comercial.actualizar_modelo(actor, id_modelo, datos)
    return {"mensaje": "Modelo actualizado"}


@admin.put("/modelos/{id_modelo}/capacidades", response_model=e.Mensaje, responses=RESP,
           summary="Definir capacidades (comandos reales del hardware, aptos para invitado y duración máxima)",
           description="Las unidades nuevas de este modelo se crean con estos comandos.")
def fijar_capacidades(datos: list[a.Capacidad], id_modelo: int = IdM, actor: Actor = Depends(requiere_admin)):
    app_ctx.comercial.fijar_capacidades(actor, id_modelo, datos)
    return {"mensaje": f"{len(datos)} capacidades guardadas"}


# ---------------- Unidades ----------------
@admin.get("/unidades", response_model=a.UnidadesPagina, responses=RESP, summary="Inventario con filtros y paginación")
def listar_unidades(estado: Optional[Literal["DISPONIBLE", "VENDIDA", "EXHIBICION", "INACTIVA"]] = None,
                    id_modelo: Optional[int] = Query(None, gt=0), id_propietario: Optional[int] = Query(None, gt=0),
                    q: Optional[str] = Query(None, max_length=40), limite: int = Limite, desde: int = Desde):
    filas, total = app_ctx.comercial_repo.listar_unidades(estado, id_modelo, id_propietario, q, limite, desde)
    for f in filas:
        f["wss_clientes"] = app_ctx.ws.clientes(f["id_vehiculo"])
        f["controlando"] = app_ctx.pilotos.ocupante(f["id_vehiculo"])
    return {"total": total, "limite": limite, "desde": desde, "unidades": filas}


@admin.get("/unidades/{id_vehiculo}", responses=RESP, summary="Unidad con su historial de asignaciones")
def obtener_unidad(id_vehiculo: int = IdU):
    return app_ctx.comercial.unidad(id_vehiculo)


@admin.post("/unidades", status_code=201, response_model=e.Creado, responses=RESP,
            summary="Alta de unidad física",
            description=("Crea el vehículo (`sp_crear_vehiculo`), sus comandos según las capacidades del modelo "
                         "(`sp_crear_comando`) y la fila de inventario, en una sola transacción. "
                         "El número de serie es único (409 si se repite)."))
def crear_unidad(datos: a.UnidadEntrada, actor: Actor = Depends(requiere_admin)):
    return {"id": app_ctx.comercial.crear_unidad(actor, datos), "mensaje": "Unidad registrada"}


@admin.put("/unidades/{id_vehiculo}", response_model=e.Mensaje, responses=RESP, summary="Editar unidad / cambiar estado comercial")
async def actualizar_unidad(datos: a.UnidadActualizar, id_vehiculo: int = IdU, actor: Actor = Depends(requiere_admin)):
    r = await asyncio.to_thread(app_ctx.comercial.actualizar_unidad, actor, id_vehiculo, datos)
    if r["antes"] == "EXHIBICION" and r["despues"] != "EXHIBICION":
        await app_ctx.invitados.finalizar_vehiculo(id_vehiculo, "RETIRADA_EXHIBICION")
    return {"mensaje": "Unidad actualizada"}


@admin.delete("/unidades/{id_vehiculo}", response_model=e.Mensaje, responses=RESP,
              summary="Baja LÓGICA de unidad (conserva historial)",
              description="Estado INACTIVA y `vehiculos.activo = 0`; libera al propietario y cierra sus canales WSS.")
async def baja_unidad(id_vehiculo: int = IdU, actor: Actor = Depends(requiere_admin)):
    await asyncio.to_thread(app_ctx.comercial.baja_unidad, actor, id_vehiculo)
    await app_ctx.invitados.finalizar_vehiculo(id_vehiculo, "UNIDAD_INACTIVA")
    await app_ctx.ws.publicar(id_vehiculo, app_ctx.ws.evento("soltar", id_vehiculo))
    await app_ctx.ws.expulsar(lambda v, x: v == id_vehiculo and x.rol != "SERVICIO" and x.rol != "ADMIN",
                              "La unidad fue dada de baja")
    return {"mensaje": "Unidad dada de baja (historial conservado)"}


@admin.put("/unidades/{id_vehiculo}/asignacion", response_model=e.Mensaje, responses=RESP,
           summary="Asignar (o reasignar) unidad a un comprador",
           description=("Cierra la asignación anterior, abre la nueva, marca la unidad VENDIDA, audita y REVOCA de "
                        "inmediato el canal WSS del propietario anterior."))
async def asignar(datos: a.Asignacion, id_vehiculo: int = IdU, actor: Actor = Depends(requiere_admin)):
    anterior = await asyncio.to_thread(app_ctx.comercial.asignar, actor, id_vehiculo, datos.id_usuario)
    await _revocar_anterior(id_vehiculo, anterior)
    return {"mensaje": "Unidad asignada al cliente"}


@admin.delete("/unidades/{id_vehiculo}/asignacion", response_model=e.Mensaje, responses=RESP,
              summary="Liberar unidad (vuelve a DISPONIBLE)")
async def liberar(id_vehiculo: int = IdU, actor: Actor = Depends(requiere_admin)):
    anterior = await asyncio.to_thread(app_ctx.comercial.asignar, actor, id_vehiculo, None)
    await _revocar_anterior(id_vehiculo, anterior)
    return {"mensaje": "Unidad liberada"}


async def _revocar_anterior(id_vehiculo: int, anterior: Optional[int]) -> None:
    app_ctx.pilotos.liberar(id_vehiculo)
    if anterior:
        await app_ctx.ws.expulsar(lambda v, x: v == id_vehiculo and x.id_usuario == anterior,
                                  "La unidad ya no está asignada a tu cuenta")


# ---------------- Clientes ----------------
@admin.get("/clientes", response_model=a.ClientesPagina, responses=RESP, summary="Cuentas con filtros y paginación")
def listar_clientes(rol: Optional[Literal["ADMIN", "USUARIO"]] = None, q: Optional[str] = Query(None, max_length=40),
                    activos: Optional[bool] = None, limite: int = Limite, desde: int = Desde):
    filas, total = app_ctx.comercial_repo.listar_usuarios(rol, q, activos, limite, desde)
    return {"total": total, "limite": limite, "desde": desde, "clientes": filas}


@admin.post("/clientes", status_code=201, response_model=a.ClienteCreado, responses=RESP,
            summary="Alta de cliente (comprador) o administrador",
            description="Si no se envía contraseña se genera una temporal y se devuelve UNA sola vez.")
def crear_cliente(datos: a.ClienteEntrada, actor: Actor = Depends(requiere_admin)):
    r = app_ctx.comercial.crear_cliente(actor, datos)
    return {"id": r["id"], "mensaje": "Cuenta creada", "password_temporal": r["password_temporal"]}


@admin.put("/clientes/{id_usuario}", response_model=e.Mensaje, responses=RESP,
           summary="Editar cliente o darlo de baja (activo=false revoca sus sesiones y canales WSS)")
async def actualizar_cliente(datos: a.ClienteActualizar, id_usuario: int = IdC, actor: Actor = Depends(requiere_admin)):
    baja = await asyncio.to_thread(app_ctx.comercial.actualizar_cliente, actor, id_usuario, datos)
    if baja:
        await app_ctx.ws.expulsar(lambda v, x: x.id_usuario == id_usuario, "Tu cuenta fue desactivada")
    return {"mensaje": "Cuenta dada de baja" if baja else "Cuenta actualizada"}


@admin.post("/clientes/{id_usuario}/password", response_model=a.ClienteCreado, responses=RESP,
            summary="Restablecer contraseña (genera una temporal y cierra sus sesiones)")
async def restablecer(id_usuario: int = IdC, actor: Actor = Depends(requiere_admin)):
    pw = await asyncio.to_thread(app_ctx.comercial.restablecer_password, actor, id_usuario)
    await app_ctx.ws.expulsar(lambda v, x: x.id_usuario == id_usuario, "Tu contraseña fue restablecida")
    return {"id": id_usuario, "mensaje": "Contraseña restablecida", "password_temporal": pw}


# ---------------- Auditoría ----------------
@admin.get("/auditoria", response_model=a.AuditoriaPagina, responses=RESP, summary="Bitácora de acciones sensibles")
def auditoria(accion: Optional[str] = Query(None, max_length=40), id_actor: Optional[int] = Query(None, gt=0),
              limite: int = Limite, desde: int = Desde):
    return app_ctx.auditoria.listar(accion, id_actor, limite, desde)
