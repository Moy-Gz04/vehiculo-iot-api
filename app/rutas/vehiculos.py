"""Endpoints de vehículos y de su catálogo de comandos.

4.3: mismas rutas y respuestas que 4.1/4.2, pero cada una exige identidad y autorización sobre la
unidad concreta (no basta el rol). GET /vehiculos devuelve SOLO las unidades que el actor puede ver.
"""
from fastapi import APIRouter, Depends, Path

from app.dependencias import app_ctx, lector_vehiculo, requiere_actor, requiere_admin
from app.errores import Conflicto, Prohibido
from app.modelos import esquemas as e
from app.seguridad.sesiones import Actor
from app.servicios.demos_acceso import anotar

ERR = {400: {"description": "Datos inválidos"}, 404: {"description": "No existe"},
       409: {"description": "Duplicado o en conflicto"}, 503: {"description": "Amazon RDS no disponible"}}
AUT = {401: {"description": "Sin sesión (falta Authorization: Bearer) o sesión vencida"},
       403: {"description": "Sin permiso para esta operación o esta unidad"}}
IdV = Path(gt=0, description="Identificador del vehículo")
IdC = Path(gt=0, description="Identificador del comando")

vehiculos = APIRouter(prefix="/vehiculos", tags=["Vehículos"])
comandos = APIRouter(prefix="/vehiculos/{id_vehiculo}/comandos", tags=["Comandos"])


def _anotar_unidades(actor: Actor, lista: list[dict]) -> list[dict]:
    unidades = app_ctx.comercial_repo.unidades_de([v["id_vehiculo"] for v in lista])
    salida = []
    for v in lista:
        u = unidades.get(v["id_vehiculo"])
        salida.append({**v, "unidad": None if not u else {
            "numero_serie": u["numero_serie"], "estado_comercial": u["estado_comercial"],
            "id_modelo": u["id_modelo"], "modelo": u["modelo"],
            "propio": actor.rol == "USUARIO" and u["id_propietario"] == actor.id_usuario}})
    return salida


@vehiculos.get("", response_model=list[e.Vehiculo], responses={**ERR, **AUT},
               summary="Listar los vehículos que el usuario puede ver",
               description=("Comprador: solo sus unidades. Administrador: inventario no vendido (o con soporte autorizado). "
                            "Invitado: la unidad de su prueba.\n\n**SP:** `sp_obtener_vehiculos`"))
def listar_vehiculos(actor: Actor = Depends(requiere_actor)):
    todos = app_ctx.vehiculos.listar()
    visibles = set(app_ctx.permisos.ids_visibles(actor, [v["id_vehiculo"] for v in todos]))
    return _anotar_unidades(actor, [v for v in todos if v["id_vehiculo"] in visibles])


@vehiculos.get("/{id_vehiculo}", response_model=e.Vehiculo, responses={**ERR, **AUT},
               summary="Consultar un vehículo", description="**SP:** `sp_obtener_vehiculo`")
def obtener_vehiculo(id_vehiculo: int = IdV, actor: Actor = Depends(lector_vehiculo)):
    return _anotar_unidades(actor, [app_ctx.vehiculos.obtener(id_vehiculo)])[0]


@vehiculos.get("/{id_vehiculo}/detalle", response_model=e.VehiculoDetalle, responses={**ERR, **AUT},
               summary="Vehículo con comandos, último estado y DEMO (filtrados por permiso)",
               description=("Los comandos se limitan a los aptos para invitado cuando la sesión es de Invitado; las DEMO "
                            "privadas solo las ve su dueño.\n\n**SP:** `sp_obtener_vehiculo`, `sp_obtener_comandos_vehiculo`, "
                            "`sp_obtener_estado`, `sp_obtener_demos`"))
def detalle_vehiculo(id_vehiculo: int = IdV, actor: Actor = Depends(lector_vehiculo)):
    d = app_ctx.vehiculos.detalle(id_vehiculo)
    d["vehiculo"] = _anotar_unidades(actor, [d["vehiculo"]])[0]
    d["comandos"] = [c for c in d["comandos"] if app_ctx.permisos.comando_permitido(actor, id_vehiculo, c["nombre"])]
    if actor.rol == "INVITADO":
        d["comandos"] = [c for c in d["comandos"] if c["nombre"] != "RESET_WIFI"]
    prop = app_ctx.comercial_repo.propiedad_demos([x["id_demo"] for x in d["demos"]])
    d["demos"] = anotar(actor, d["demos"], prop)
    return d


@vehiculos.post("", status_code=201, response_model=e.Creado, responses={**ERR, **AUT},
                summary="Registrar un vehículo (sin unidad comercial)",
                description=("Ruta de 4.1 conservada para el simulador. Para el inventario comercial usa "
                             "`POST /admin/unidades`.\n\n**SP:** `sp_crear_vehiculo`"))
def crear_vehiculo(datos: e.VehiculoEntrada, actor: Actor = Depends(requiere_admin)):
    nuevo = app_ctx.vehiculos.crear(datos)
    app_ctx.auditoria.registrar(actor, "VEHICULO_ALTA", f"vehiculo:{nuevo}", detalle=datos.nombre)
    return {"id": nuevo, "mensaje": "Vehículo registrado"}


@vehiculos.post("/{id_vehiculo}/actualizar", response_model=e.Mensaje, responses={**ERR, **AUT},
                summary="Actualizar un vehículo", description="**SP:** `sp_obtener_vehiculo`, `sp_actualizar_vehiculo`")
def actualizar_vehiculo(datos: e.VehiculoActualizar, id_vehiculo: int = IdV, actor: Actor = Depends(requiere_admin)):
    app_ctx.permisos.exigir(actor, id_vehiculo)
    app_ctx.vehiculos.actualizar(id_vehiculo, datos)
    app_ctx.permisos.invalidar(id_vehiculo)
    app_ctx.auditoria.registrar(actor, "VEHICULO_CAMBIO", f"vehiculo:{id_vehiculo}", detalle=f"activo={datos.activo}")
    return {"mensaje": "Vehículo actualizado"}


@vehiculos.post("/{id_vehiculo}/eliminar", response_model=e.Mensaje, responses={**ERR, **AUT},
                summary="Eliminar un vehículo SIN unidad comercial (solo clave de servicio)",
                description=("Operación destructiva de 4.1. Las unidades del inventario NO se eliminan: se dan de baja "
                             "lógica con `DELETE /admin/unidades/{id}` para conservar su historial (409).\n\n"
                             "**SP:** `sp_obtener_vehiculo`, `sp_eliminar_vehiculo`"))
def eliminar_vehiculo(id_vehiculo: int = IdV, actor: Actor = Depends(requiere_admin)):
    if actor.rol != "SERVICIO":
        raise Prohibido("La eliminación física solo se permite con la clave de servicio; usa la baja lógica")
    if app_ctx.comercial_repo.unidad(id_vehiculo):
        raise Conflicto("Es una unidad del inventario: usa la baja lógica para conservar su historial")
    app_ctx.vehiculos.eliminar(id_vehiculo)
    app_ctx.auditoria.registrar(actor, "VEHICULO_ELIMINADO", f"vehiculo:{id_vehiculo}")
    return {"mensaje": "Vehículo eliminado"}


@comandos.get("", response_model=list[e.Comando], responses={**ERR, **AUT},
              summary="Catálogo de comandos del vehículo", description="**SP:** `sp_obtener_comandos_vehiculo`")
def listar_comandos(id_vehiculo: int = IdV, actor: Actor = Depends(lector_vehiculo)):
    return [c for c in app_ctx.comandos.listar(id_vehiculo)
            if app_ctx.permisos.comando_permitido(actor, id_vehiculo, c["nombre"])]


@comandos.post("", status_code=201, response_model=e.Creado, responses={**ERR, **AUT},
               summary="Agregar un comando al catálogo",
               description="**SP:** `sp_crear_comando`. Crea un comando nuevo; NO ejecuta un movimiento.")
def crear_comando(datos: e.ComandoEntrada, id_vehiculo: int = IdV, actor: Actor = Depends(requiere_admin)):
    app_ctx.permisos.exigir(actor, id_vehiculo, operar=True)
    nuevo = app_ctx.comandos.crear(id_vehiculo, datos)
    app_ctx.auditoria.registrar(actor, "COMANDO_ALTA", f"vehiculo:{id_vehiculo}", detalle=datos.nombre)
    return {"id": nuevo, "mensaje": "Comando agregado al catálogo"}


@comandos.post("/{id_comando}/actualizar", response_model=e.Mensaje, responses={**ERR, **AUT},
               summary="Actualizar un comando", description="**SP:** `sp_obtener_comandos_vehiculo`, `sp_actualizar_comando`")
def actualizar_comando(datos: e.ComandoActualizar, id_vehiculo: int = IdV, id_comando: int = IdC,
                       actor: Actor = Depends(requiere_admin)):
    app_ctx.permisos.exigir(actor, id_vehiculo, operar=True)
    app_ctx.comandos.actualizar(id_vehiculo, id_comando, datos)
    app_ctx.auditoria.registrar(actor, "COMANDO_CAMBIO", f"vehiculo:{id_vehiculo}", detalle=datos.nombre)
    return {"mensaje": "Comando actualizado"}


@comandos.post("/{id_comando}/eliminar", response_model=e.Mensaje, responses={**ERR, **AUT},
               summary="Eliminar un comando",
               description="**SP:** `sp_obtener_comandos_vehiculo`, `sp_eliminar_comando`. Si una DEMO lo usa, responde 409.")
def eliminar_comando(id_vehiculo: int = IdV, id_comando: int = IdC, actor: Actor = Depends(requiere_admin)):
    app_ctx.permisos.exigir(actor, id_vehiculo, operar=True)
    app_ctx.comandos.eliminar(id_vehiculo, id_comando)
    app_ctx.auditoria.registrar(actor, "COMANDO_BAJA", f"vehiculo:{id_vehiculo}", detalle=str(id_comando))
    return {"mensaje": "Comando eliminado"}
