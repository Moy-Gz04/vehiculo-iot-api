"""Endpoints de estado, historial y movimiento individual.

4.3: cada ruta valida identidad + autorización sobre la unidad; los movimientos además piden el
turno de control (una sola persona a la vez) salvo DETENER, que siempre tiene prioridad.
"""
import asyncio

from fastapi import APIRouter, Depends, HTTPException

from app.dependencias import app_ctx, lector_vehiculo, operador_vehiculo
from app.errores import Conflicto, Prohibido
from app.modelos import esquemas as e
from app.rutas.vehiculos import AUT, ERR, IdV
from app.seguridad.permisos import PARADA
from app.seguridad.sesiones import Actor

estado = APIRouter(prefix="/vehiculos/{id_vehiculo}", tags=["Estado"])
historial = APIRouter(prefix="/vehiculos/{id_vehiculo}", tags=["Historial"])
CONFLICTO = {409: {"description": "Otra persona controla la unidad en este momento"}}


@estado.get("/estado", response_model=e.Estado, responses={**ERR, **AUT},
            summary="Último estado del vehículo", description="**SP:** `sp_obtener_estado`")
def obtener_estado(id_vehiculo: int = IdV, actor: Actor = Depends(lector_vehiculo)):
    est = app_ctx.estado.obtener(id_vehiculo)
    if est is None:
        raise HTTPException(404, "El vehículo existe pero aún no tiene estado registrado")
    return est


@estado.post("/movimientos", response_model=e.ResultadoMovimiento, responses={**ERR, **AUT, **CONFLICTO},
             summary="Ejecutar un movimiento individual",
             description=("Valida identidad, permiso sobre la unidad, comando del catálogo de ESTE vehículo (y apto para "
                          "invitado si aplica) y el turno de control. En **una transacción** llama a "
                          "`sp_actualizar_estado` + `sp_registrar_historial` y luego notifica por WebSocket (evento "
                          "`movimiento`). Un 200 es el ACUSE del backend, no la confirmación física del vehículo.\n\n"
                          "**SP:** `sp_obtener_vehiculo`, `sp_obtener_comandos_vehiculo`, `sp_obtener_estado`, "
                          "`sp_actualizar_estado`, `sp_registrar_historial`"))
async def ejecutar_movimiento(datos: e.MovimientoIndividual, id_vehiculo: int = IdV,
                              actor: Actor = Depends(operador_vehiculo)):
    c, notificados = await mover_y_notificar(id_vehiculo, datos.id_comando, datos.origen, datos.modo, actor)
    estado_nuevo = await asyncio.to_thread(app_ctx.repo.obtener_estado, id_vehiculo)
    return {"mensaje": "Movimiento registrado", "id_vehiculo": id_vehiculo, "id_comando": c["id_comando"],
            "comando": c["nombre"], "codigo": c["codigo"], "origen": datos.origen,
            "estado": estado_nuevo, "clientes_notificados": notificados}


async def mover_y_notificar(id_vehiculo: int, id_comando: int, origen: str, modo: str,
                            actor: Actor) -> tuple[dict, int]:
    """Valida (catálogo en memoria + permisos), guarda estado + historial en una transacción y, en cuanto
    hace commit, avisa por WebSocket. Lo usan el POST y el WebSocket del control."""
    c = await asyncio.to_thread(app_ctx.movimientos.validar, id_vehiculo, id_comando)
    parada = c["nombre"] in PARADA
    if not app_ctx.permisos.comando_permitido(actor, id_vehiculo, c["nombre"]):
        raise Prohibido(f"El comando {c['nombre']} no está habilitado para tu sesión")
    if actor.rol == "INVITADO" and modo == "continuo":
        modo = "toque"                       # invitado: pulsos cortos, nunca movimiento indefinido
    if parada:
        if app_ctx.ejecutor.en_curso(id_vehiculo):     # DETENER también corta la DEMO en curso
            await app_ctx.ejecutor.cancelar(id_vehiculo)
    else:
        if app_ctx.ejecutor.en_curso(id_vehiculo):
            raise Conflicto("Hay una DEMO en ejecución: cancélala o usa DETENER")
        if actor.rol != "INVITADO":
            u = app_ctx.permisos.unidad(id_vehiculo)
            if u and u["estado_comercial"] == "EXHIBICION" and \
                    await asyncio.to_thread(app_ctx.comercial_repo.reserva_activa_vehiculo, id_vehiculo):
                raise Conflicto("La unidad está reservada para una prueba de invitado")
        app_ctx.pilotos.tomar(actor, id_vehiculo)
    if actor.rol == "INVITADO":
        origen = "INVITADO"
    await asyncio.to_thread(app_ctx.movimientos.registrar, id_vehiculo, id_comando, origen[:30])
    notificados = await app_ctx.ws.publicar(id_vehiculo, app_ctx.ws.evento(
        "movimiento", id_vehiculo, id_comando=c["id_comando"], comando=c["nombre"], codigo=c["codigo"],
        origen=origen, modo=modo))
    return c, notificados


@estado.post("/mantener", response_model=e.Mensaje, responses={**AUT, **CONFLICTO},
             summary="Aviso: el botón sigue presionado",
             description=("Para el modo **mantener**: el control lo envía cada ~0.4 s mientras el botón está presionado. "
                          "Solo se transmite por WebSocket (evento `mantener`); **no** toca la base de datos ni el historial."))
async def mantener(id_vehiculo: int = IdV, actor: Actor = Depends(operador_vehiculo)):
    app_ctx.pilotos.tomar(actor, id_vehiculo)
    await app_ctx.ws.publicar(id_vehiculo, app_ctx.ws.evento("mantener", id_vehiculo))
    return {"mensaje": "ok"}


@estado.post("/soltar", response_model=e.Mensaje, responses={**AUT},
             summary="Aviso: se soltó el botón (detener)",
             description=("Detiene de inmediato el movimiento en curso (evento WebSocket `soltar`) sin registrar nada en el "
                          "historial. Tiene prioridad: no requiere el turno de control."))
async def soltar(id_vehiculo: int = IdV, actor: Actor = Depends(lector_vehiculo)):
    await app_ctx.ws.publicar(id_vehiculo, app_ctx.ws.evento("soltar", id_vehiculo))
    return {"mensaje": "ok"}


@historial.get("/historial", response_model=e.Historial, responses={**ERR, **AUT},
               summary="Últimos 10 movimientos individuales",
               description=("Devuelve **como máximo 10** movimientos individuales, del más reciente al más antiguo. "
                            "Los movimientos de DEMO nunca aparecen aquí.\n\n**SP:** `sp_obtener_historial`"))
def obtener_historial(id_vehiculo: int = IdV, actor: Actor = Depends(lector_vehiculo)):
    return app_ctx.historial.ultimos(id_vehiculo)
