"""Quién ve y quién edita cada DEMO (4.3). Se apoya en demo_propiedad (FÁBRICA / PRIVADA + dueño).

  FÁBRICA: la crea y edita la empresa (ADMIN/SERVICIO); la ven todos los que tienen acceso a la unidad.
  PRIVADA: solo su dueño (comprador) la ve, edita y ejecuta.
Una DEMO sin fila en demo_propiedad (creada con la X-API-Key de servicio) se trata como FÁBRICA.
"""
from app.errores import NoEncontrado, Prohibido
from app.seguridad.sesiones import Actor


def anotar(actor: Actor, demos: list[dict], propiedad: dict[int, dict]) -> list[dict]:
    salida = []
    for d in demos:
        p = propiedad.get(d["id_demo"]) or {"tipo": "FABRICA", "id_propietario": None}
        if p["tipo"] == "PRIVADA" and actor.rol != "SERVICIO" and p["id_propietario"] != actor.id_usuario:
            continue
        editable = actor.rol == "SERVICIO" or (p["tipo"] == "FABRICA" and actor.rol == "ADMIN") or \
            (p["tipo"] == "PRIVADA" and p["id_propietario"] == actor.id_usuario)
        salida.append({**d, "tipo": p["tipo"], "editable": editable})
    return salida


def exigir_visible(actor: Actor, id_demo: int, propiedad: dict[int, dict]) -> dict:
    p = propiedad.get(id_demo) or {"tipo": "FABRICA", "id_propietario": None}
    if p["tipo"] == "PRIVADA" and actor.rol != "SERVICIO" and p["id_propietario"] != actor.id_usuario:
        raise NoEncontrado(f"La DEMO {id_demo} no existe")   # 404: no revela DEMO privadas ajenas
    return p


def exigir_edicion(actor: Actor, id_demo: int, propiedad: dict[int, dict]) -> None:
    p = exigir_visible(actor, id_demo, propiedad)
    if actor.rol == "SERVICIO":
        return
    if p["tipo"] == "FABRICA" and actor.rol != "ADMIN":
        raise Prohibido("Las DEMO de fábrica solo las edita la empresa")
    if p["tipo"] == "PRIVADA" and p["id_propietario"] != actor.id_usuario:
        raise Prohibido("Solo el dueño edita esta DEMO")


def tipo_para(actor: Actor) -> tuple[str, int | None]:
    if actor.rol in ("ADMIN", "SERVICIO"):
        return "FABRICA", None
    if actor.rol == "USUARIO":
        return "PRIVADA", actor.id_usuario
    raise Prohibido("Un invitado no puede crear DEMO")
