"""WebSocket de monitoreo por vehículo: wss://<servidor>/ws/vehiculos/{id_vehiculo}?token=<token>

4.3 · Autenticación y autorización del CANAL (CORS no protege WebSockets):
  ?token=<Bearer>   cuenta o invitado; debe tener permiso sobre ESA unidad (mismas reglas que REST).
  ?clave=<X-API-Key> servicio (pruebas con cliente WSS independiente).
  sin credencial    solo el DISPOSITIVO físico (ESP32), si WS_DISPOSITIVO_SIN_CLAVE=1: recibe órdenes pero
                    no puede enviar movimientos. Poner 0 cuando el firmware use ?clave=.
Códigos de cierre: 4401 sin sesión/sesión vencida · 4403 sin permiso o permiso revocado · 4404 no existe.
"""
import asyncio
import json
import os

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.dependencias import app_ctx, resolver_actor
from app.errores import ErrorNegocio
from app.rutas.estado import mover_y_notificar
from app.seguridad.sesiones import NoAutenticado

ws_router = APIRouter()
DISPOSITIVO_SIN_CLAVE = os.getenv("WS_DISPOSITIVO_SIN_CLAVE", "1") == "1"


async def _rechazar(ws: WebSocket, id_vehiculo: int, codigo: int, detalle: str) -> None:
    await ws.accept()
    await ws.send_json(app_ctx.ws.evento("error", id_vehiculo, detalle=detalle, codigo=codigo))
    await ws.close(code=codigo)


@ws_router.websocket("/ws/vehiculos/{id_vehiculo}")
async def monitorear(ws: WebSocket, id_vehiculo: int):
    gestor = app_ctx.ws
    token, clave = ws.query_params.get("token"), ws.query_params.get("clave")
    try:
        actor = await asyncio.to_thread(resolver_actor, token, clave)
    except NoAutenticado as e:
        return await _rechazar(ws, id_vehiculo, 4401, e.mensaje)
    except ErrorNegocio as e:
        return await _rechazar(ws, id_vehiculo, 4403, e.mensaje)
    if actor is None and not DISPOSITIVO_SIN_CLAVE:
        return await _rechazar(ws, id_vehiculo, 4401, "Falta ?token= (inicia sesión)")
    try:
        await asyncio.to_thread(app_ctx.vehiculos.obtener, id_vehiculo)
        if actor is not None:
            await asyncio.to_thread(app_ctx.permisos.exigir, actor, id_vehiculo)
    except ErrorNegocio as e:
        return await _rechazar(ws, id_vehiculo, 4404 if e.codigo_http == 404 else 4403, e.mensaje)

    await gestor.conectar(id_vehiculo, ws, actor)
    try:
        est = await asyncio.to_thread(app_ctx.repo.obtener_estado, id_vehiculo)
        await ws.send_json(gestor.evento(
            "estado_actual", id_vehiculo, id_comando=est and est["id_comando"], comando=est and est["comando"],
            codigo=est and est["codigo"], conectado=bool(est and est["conectado"]),
            fecha_actualizacion=est and est["fecha_actualizacion"].isoformat(),
            demo_en_curso=app_ctx.ejecutor.en_curso(id_vehiculo), clientes=gestor.clientes(id_vehiculo),
            rol=actor.rol if actor else "DISPOSITIVO"))
        while True:
            texto = await ws.receive_text()
            app_ctx.invitados.senal(actor)
            if texto.strip().lower() == "ping":
                await ws.send_json(gestor.evento("pong", id_vehiculo))
                continue
            try:
                msg = json.loads(texto)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            quien = actor
            if msg.get("clave"):                                  # panel 4.1: clave de servicio en el mensaje
                try:
                    quien = await asyncio.to_thread(resolver_actor, None, msg["clave"])
                except ErrorNegocio:
                    continue
            if quien is None:
                continue                                          # el dispositivo solo escucha
            try:
                if msg.get("accion") in ("mantener", "soltar"):
                    await asyncio.to_thread(app_ctx.permisos.exigir, quien, id_vehiculo, msg["accion"] == "mantener")
                    if msg["accion"] == "mantener":
                        app_ctx.pilotos.tomar(quien, id_vehiculo)
                    await gestor.publicar(id_vehiculo, gestor.evento(msg["accion"], id_vehiculo))
                elif msg.get("accion") == "mover":
                    await asyncio.to_thread(app_ctx.permisos.exigir, quien, id_vehiculo, True)
                    id_comando = int(msg.get("id_comando"))
                    origen = str(msg.get("origen") or "WEB-CONTROL")[:30]
                    modo = msg.get("modo") if msg.get("modo") in ("toque", "continuo", "mantener") else "toque"
                    await mover_y_notificar(id_vehiculo, id_comando, origen, modo, quien)
            except ErrorNegocio as e:
                await ws.send_json(gestor.evento("error", id_vehiculo, detalle=e.mensaje, codigo=e.codigo_http))
            except (TypeError, ValueError):
                await ws.send_json(gestor.evento("error", id_vehiculo, detalle="id_comando no válido"))
            except Exception:
                await ws.send_json(gestor.evento("error", id_vehiculo, detalle="No se pudo guardar el movimiento en RDS"))
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await ws.send_json(gestor.evento("error", id_vehiculo, detalle="No se pudo consultar el estado en RDS"))
        except Exception:
            pass
    finally:
        await gestor.desconectar(id_vehiculo, ws)
