"""Endpoints de DEMO, sus movimientos y su ejecución.

4.3: DEMO de FÁBRICA (empresa) y PRIVADAS (comprador). Cada ruta valida el permiso sobre la unidad y
la propiedad de la DEMO; los pasos se validan contra el catálogo del vehículo y los límites del modelo.
"""
import asyncio

from fastapi import APIRouter, Depends, Path, Request

from app.dependencias import app_ctx, lector_vehiculo, operador_vehiculo
from app.errores import Conflicto, Prohibido, SolicitudInvalida
from app.modelos import admin as a
from app.modelos import esquemas as e
from app.rutas.vehiculos import AUT, ERR, IdV
from app.seguridad.permisos import PARADA
from app.seguridad.sesiones import Actor
from app.servicios import demos_acceso as acc

demos = APIRouter(prefix="/vehiculos/{id_vehiculo}/demos", tags=["DEMO"])
IdD = Path(gt=0, description="Identificador de la DEMO")
IdM = Path(gt=0, description="Identificador del movimiento de DEMO")
DURACION_TOTAL_MAX_MS = 180_000


def _prop(id_demo: int) -> dict:
    return app_ctx.comercial_repo.propiedad_demos([id_demo])


def _puede_editar(actor: Actor, id_vehiculo: int, id_demo: int) -> None:
    app_ctx.demos.obtener(id_vehiculo, id_demo)          # 404 si la DEMO no es de este vehículo
    acc.exigir_edicion(actor, id_demo, _prop(id_demo))


def _validar_paso(id_vehiculo: int, id_comando: int, duracion_ms: int) -> dict:
    c = app_ctx.comandos.obtener_activo(id_vehiculo, id_comando)
    maximo = app_ctx.permisos.duracion_max(id_vehiculo, c["nombre"])
    if duracion_ms > maximo:
        raise SolicitudInvalida(f"{c['nombre']}: la duración máxima segura para este modelo es {maximo} ms")
    return c


@demos.get("", response_model=list[e.Demo], responses={**ERR, **AUT},
           summary="DEMO del vehículo visibles para quien consulta", description="**SP:** `sp_obtener_demos`")
def listar_demos(id_vehiculo: int = IdV, actor: Actor = Depends(lector_vehiculo)):
    lista = app_ctx.demos.listar(id_vehiculo)
    return acc.anotar(actor, lista, app_ctx.comercial_repo.propiedad_demos([d["id_demo"] for d in lista]))


@demos.post("", status_code=201, response_model=e.Creado, responses={**ERR, **AUT},
            summary="Crear una DEMO (FÁBRICA si la crea la empresa, PRIVADA si la crea el comprador)",
            description="**SP:** `sp_crear_demo` + fila en `demo_propiedad`")
def crear_demo(datos: e.DemoEntrada, id_vehiculo: int = IdV, actor: Actor = Depends(operador_vehiculo)):
    tipo, dueno = acc.tipo_para(actor)
    nuevo = app_ctx.demos.crear(id_vehiculo, datos)
    app_ctx.comercial_repo.fijar_propiedad_demo(nuevo, tipo, dueno)
    app_ctx.auditoria.registrar(actor, "DEMO_ALTA", f"demo:{nuevo}", detalle=f"{tipo} · {datos.nombre}")
    return {"id": nuevo, "mensaje": f"DEMO {tipo.lower()} creada"}


@demos.post("/{id_demo}/actualizar", response_model=e.Mensaje, responses={**ERR, **AUT},
            summary="Actualizar una DEMO", description="**SP:** `sp_obtener_demos`, `sp_actualizar_demo`")
def actualizar_demo(datos: e.DemoActualizar, id_vehiculo: int = IdV, id_demo: int = IdD,
                    actor: Actor = Depends(operador_vehiculo)):
    _puede_editar(actor, id_vehiculo, id_demo)
    app_ctx.demos.actualizar(id_vehiculo, id_demo, datos)
    app_ctx.auditoria.registrar(actor, "DEMO_CAMBIO", f"demo:{id_demo}", detalle=datos.nombre)
    return {"mensaje": "DEMO actualizada"}


@demos.post("/{id_demo}/eliminar", response_model=e.Mensaje, responses={**ERR, **AUT},
            summary="Eliminar una DEMO (y sus movimientos)", description="**SP:** `sp_obtener_demos`, `sp_eliminar_demo`")
def eliminar_demo(id_vehiculo: int = IdV, id_demo: int = IdD, actor: Actor = Depends(operador_vehiculo)):
    _puede_editar(actor, id_vehiculo, id_demo)
    if app_ctx.ejecutor.en_curso(id_vehiculo):
        raise Conflicto("No se puede eliminar mientras hay una DEMO en ejecución")
    app_ctx.demos.eliminar(id_vehiculo, id_demo)
    app_ctx.auditoria.registrar(actor, "DEMO_BAJA", f"demo:{id_demo}")
    return {"mensaje": "DEMO eliminada"}


# ---------- Movimientos de la DEMO ----------
@demos.get("/{id_demo}/movimientos", response_model=list[e.MovimientoDemo], responses={**ERR, **AUT},
           tags=["Movimientos DEMO"], summary="Movimientos ordenados de la DEMO",
           description="**SP:** `sp_obtener_demos`, `sp_obtener_movimientos_demo`")
def listar_movimientos(id_vehiculo: int = IdV, id_demo: int = IdD, actor: Actor = Depends(lector_vehiculo)):
    acc.exigir_visible(actor, id_demo, _prop(id_demo))
    return app_ctx.demos.movimientos(id_vehiculo, id_demo)


@demos.put("/{id_demo}/pasos", response_model=e.Mensaje, responses={**ERR, **AUT}, tags=["Movimientos DEMO"],
           summary="Guardar la secuencia completa (editor visual)",
           description=("Reemplaza TODOS los pasos en el orden recibido, en **una sola transacción**: si un paso es "
                        "inválido no cambia nada. Valida comando del vehículo, duración máxima por modelo y duración "
                        f"total ≤ {DURACION_TOTAL_MAX_MS // 1000} s.\n\n**SP:** `sp_eliminar_movimiento_demo`, "
                        "`sp_agregar_movimiento_demo`"))
def guardar_pasos(datos: a.PasosDemo, id_vehiculo: int = IdV, id_demo: int = IdD,
                  actor: Actor = Depends(operador_vehiculo)):
    _puede_editar(actor, id_vehiculo, id_demo)
    if app_ctx.ejecutor.en_curso(id_vehiculo):
        raise Conflicto("No se puede editar mientras hay una DEMO en ejecución")
    total = sum(p.duracion_ms + p.pausa_ms for p in datos.pasos)
    if total > DURACION_TOTAL_MAX_MS:
        raise SolicitudInvalida(f"La DEMO dura {total / 1000:.1f} s; el máximo es {DURACION_TOTAL_MAX_MS // 1000} s")
    for p in datos.pasos:
        _validar_paso(id_vehiculo, p.id_comando, p.duracion_ms)
    actuales = app_ctx.repo.obtener_movimientos_demo(id_demo)
    with app_ctx.repo.db.transaccion() as s:
        for m in actuales:
            s.llamar("sp_eliminar_movimiento_demo", m["id_demo_movimiento"])
        for i, p in enumerate(datos.pasos, start=1):
            s.llamar("sp_agregar_movimiento_demo", id_demo, p.id_comando, i, p.duracion_ms, p.pausa_ms)
    app_ctx.auditoria.registrar(actor, "DEMO_PASOS", f"demo:{id_demo}", detalle=f"{len(datos.pasos)} pasos · {total} ms")
    return {"mensaje": f"Secuencia guardada: {len(datos.pasos)} pasos ({total / 1000:.1f} s)"}


@demos.post("/{id_demo}/movimientos", status_code=201, response_model=e.Mensaje, responses={**ERR, **AUT},
            tags=["Movimientos DEMO"], summary="Agregar un movimiento a la DEMO",
            description="El comando debe ser de este vehículo. Un orden repetido responde 409.\n\n**SP:** `sp_agregar_movimiento_demo`")
def agregar_movimiento(datos: e.MovimientoDemoEntrada, id_vehiculo: int = IdV, id_demo: int = IdD,
                       actor: Actor = Depends(operador_vehiculo)):
    _puede_editar(actor, id_vehiculo, id_demo)
    _validar_paso(id_vehiculo, datos.id_comando, datos.duracion_ms)
    app_ctx.demos.agregar_movimiento(id_vehiculo, id_demo, datos)
    app_ctx.auditoria.registrar(actor, "DEMO_PASOS", f"demo:{id_demo}", detalle=f"agrega orden {datos.orden}")
    return {"mensaje": "Movimiento agregado a la DEMO"}


@demos.post("/{id_demo}/movimientos/{id_mov}/actualizar", response_model=e.Mensaje, responses={**ERR, **AUT},
            tags=["Movimientos DEMO"], summary="Actualizar un movimiento de la DEMO",
            description="**SP:** `sp_obtener_movimientos_demo`, `sp_actualizar_movimiento_demo`")
def actualizar_movimiento(datos: e.MovimientoDemoEntrada, id_vehiculo: int = IdV, id_demo: int = IdD, id_mov: int = IdM,
                          actor: Actor = Depends(operador_vehiculo)):
    _puede_editar(actor, id_vehiculo, id_demo)
    _validar_paso(id_vehiculo, datos.id_comando, datos.duracion_ms)
    app_ctx.demos.actualizar_movimiento(id_vehiculo, id_demo, id_mov, datos)
    app_ctx.auditoria.registrar(actor, "DEMO_PASOS", f"demo:{id_demo}", detalle=f"edita movimiento {id_mov}")
    return {"mensaje": "Movimiento de la DEMO actualizado"}


@demos.post("/{id_demo}/movimientos/{id_mov}/eliminar", response_model=e.Mensaje, responses={**ERR, **AUT},
            tags=["Movimientos DEMO"], summary="Eliminar un movimiento de la DEMO",
            description="**SP:** `sp_obtener_movimientos_demo`, `sp_eliminar_movimiento_demo`")
def eliminar_movimiento(id_vehiculo: int = IdV, id_demo: int = IdD, id_mov: int = IdM,
                        actor: Actor = Depends(operador_vehiculo)):
    _puede_editar(actor, id_vehiculo, id_demo)
    app_ctx.demos.eliminar_movimiento(id_vehiculo, id_demo, id_mov)
    app_ctx.auditoria.registrar(actor, "DEMO_PASOS", f"demo:{id_demo}", detalle=f"quita movimiento {id_mov}")
    return {"mensaje": "Movimiento de la DEMO eliminado"}


# ---------- Ejecución ----------
@demos.post("/{id_demo}/iniciar", status_code=202, response_model=e.DemoIniciada,
            responses={**ERR, **AUT, 409: {"description": "Otra DEMO en curso, otra persona controla la unidad o reservada"}},
            tags=["Ejecución DEMO"], summary="Iniciar una DEMO (se transmite por WebSocket)",
            description=("Responde 202 (ACEPTADA, no ejecutada físicamente) y transmite `demo_inicio`, un `demo_movimiento` "
                         "por paso y `demo_fin`. Actualiza el estado con `sp_actualizar_estado` pero **NO** llama a "
                         "`sp_registrar_historial`. DETENER la cancela con prioridad. Un invitado solo ejecuta DEMO de "
                         "fábrica con comandos aptos y que quepan en su tiempo restante."))
async def iniciar_demo(request: Request, id_vehiculo: int = IdV, id_demo: int = IdD,
                       actor: Actor = Depends(operador_vehiculo)):
    p = acc.exigir_visible(actor, id_demo, await asyncio.to_thread(_prop, id_demo))
    pasos = await asyncio.to_thread(app_ctx.repo.obtener_movimientos_demo, id_demo)
    if actor.rol == "INVITADO":
        if p["tipo"] != "FABRICA":
            raise Prohibido("Un invitado solo puede ejecutar DEMO de fábrica")
        malos = [m["comando"] for m in pasos if not app_ctx.permisos.comando_permitido(actor, id_vehiculo, m["comando"])]
        if malos:
            raise Prohibido(f"Esta DEMO usa comandos no habilitados para invitados: {', '.join(sorted(set(malos)))}")
        r = await asyncio.to_thread(app_ctx.comercial_repo.reserva_activa_sesion, actor.id_sesion)
        total = sum(m["duracion_ms"] + m["pausa_ms"] for m in pasos) / 1000
        if r and total > r["restantes_s"]:
            raise SolicitudInvalida(f"La DEMO dura {total:.0f} s y a tu prueba le quedan {r['restantes_s']} s")
    else:
        u = app_ctx.permisos.unidad(id_vehiculo)
        if u and u["estado_comercial"] == "EXHIBICION" and \
                await asyncio.to_thread(app_ctx.comercial_repo.reserva_activa_vehiculo, id_vehiculo):
            raise Conflicto("La unidad está reservada para una prueba de invitado")
    for m in pasos:
        if m["comando"] not in PARADA and m["duracion_ms"] > app_ctx.permisos.duracion_max(id_vehiculo, m["comando"]):
            raise SolicitudInvalida(f"El paso {m['orden']} excede la duración segura del modelo")
    app_ctx.pilotos.tomar(actor, id_vehiculo)
    r = await app_ctx.ejecutor.iniciar(id_vehiculo, id_demo)
    await asyncio.to_thread(app_ctx.auditoria.registrar, actor, "DEMO_EJECUCION", f"demo:{id_demo}",
                            "OK", f"unidad {id_vehiculo} · {r['movimientos']} pasos")
    return {"mensaje": "DEMO iniciada", "id_vehiculo": id_vehiculo, "id_demo": id_demo,
            "movimientos": r["movimientos"], "websocket": str(request.base_url).replace("http", "ws", 1) + f"ws/vehiculos/{id_vehiculo}"}


@demos.post("/cancelar", response_model=e.Mensaje, responses={**ERR, **AUT},
            tags=["Ejecución DEMO"], summary="Cancelar la DEMO en curso",
            description="Detiene de inmediato la emisión de pasos y publica `demo_cancelada` y `soltar` por WebSocket.")
async def cancelar_demo(id_vehiculo: int = IdV, actor: Actor = Depends(lector_vehiculo)):
    await app_ctx.ejecutor.cancelar(id_vehiculo)
    await app_ctx.ws.publicar(id_vehiculo, app_ctx.ws.evento("soltar", id_vehiculo))
    return {"mensaje": "DEMO cancelada"}
