"""Autorización por RECURSO (unidad) además del rol, y exclusividad de control.

Reglas (las mismas para REST y WebSocket):
  SERVICIO  X-API-Key del servidor (ESP32/Thunder/panel 4.1) -> todo.
  ADMIN     inventario NO vendido (disponible, exhibición, inactiva) y vehículos sin unidad registrada.
            Unidad VENDIDA: solo si el comprador autorizó soporte (unidades.soporte_hasta vigente).
  USUARIO   solo unidades VENDIDAS cuyo propietario es él.
  INVITADO  solo la unidad de su reserva vigente, con comandos aptos para invitado.
Una unidad INACTIVA se puede consultar (si corresponde) pero no operar.
"""
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from app.errores import Conflicto, NoEncontrado, Prohibido, SolicitudInvalida
from app.repositorios.comercial import RepositorioComercial
from app.seguridad.sesiones import Actor

PARADA = {"DETENER", "ALTO", "PARAR", "STOP"}


class Permisos:
    CACHE_S = 3

    def __init__(self, repo: RepositorioComercial) -> None:
        self.repo = repo
        self._unidades: dict[int, tuple[float, Optional[dict]]] = {}
        self._caps: dict[int, tuple[float, dict[str, dict]]] = {}
        self._candado = threading.Lock()

    # ---------- caché corta (se invalida al cambiar la unidad) ----------
    def unidad(self, id_vehiculo: int) -> Optional[dict]:
        with self._candado:
            c = self._unidades.get(id_vehiculo)
        if c and time.monotonic() - c[0] < self.CACHE_S:
            return c[1]
        u = self.repo.unidad(id_vehiculo)
        with self._candado:
            self._unidades[id_vehiculo] = (time.monotonic(), u)
        return u

    def capacidades(self, id_modelo: int) -> dict[str, dict]:
        with self._candado:
            c = self._caps.get(id_modelo)
        if c and time.monotonic() - c[0] < 30:
            return c[1]
        caps = {x["nombre_comando"]: x for x in self.repo.capacidades(id_modelo)}
        with self._candado:
            self._caps[id_modelo] = (time.monotonic(), caps)
        return caps

    def invalidar(self, id_vehiculo: Optional[int] = None) -> None:
        with self._candado:
            if id_vehiculo is None:
                self._unidades.clear(); self._caps.clear()
            else:
                self._unidades.pop(id_vehiculo, None)

    # ---------- reglas ----------
    @staticmethod
    def _soporte_vigente(u: dict) -> bool:
        s = u.get("soporte_hasta")
        return bool(s and s.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc))

    def nivel(self, actor: Actor, id_vehiculo: int) -> Optional[str]:
        """None = sin acceso · 'lectura' · 'operacion'."""
        if actor.rol == "SERVICIO":
            return "operacion"
        u = self.unidad(id_vehiculo)
        if u is None:
            return "operacion" if actor.rol == "ADMIN" else None
        inactiva = u["estado_comercial"] == "INACTIVA" or not u["activo"]
        if actor.rol == "ADMIN":
            if u["estado_comercial"] == "VENDIDA" and not self._soporte_vigente(u):
                return None
            return "lectura" if inactiva else "operacion"
        if actor.rol == "USUARIO":
            if u["estado_comercial"] == "VENDIDA" and u["id_propietario"] == actor.id_usuario:
                return "operacion"
            return None
        if actor.rol == "INVITADO":
            r = self.repo.reserva_activa_sesion(actor.id_sesion)
            return "operacion" if r and r["id_vehiculo"] == id_vehiculo and not inactiva else None
        return None

    def exigir(self, actor: Actor, id_vehiculo: int, operar: bool = False) -> None:
        n = self.nivel(actor, id_vehiculo)
        if n is None:
            raise Prohibido(f"No tienes permiso sobre la unidad {id_vehiculo}")
        if operar and n != "operacion":
            raise SolicitudInvalida(f"La unidad {id_vehiculo} está inactiva: solo se puede consultar")

    def ids_visibles(self, actor: Actor, todos: list[int]) -> list[int]:
        if actor.rol == "SERVICIO":
            return todos
        if actor.rol == "USUARIO":
            propios = set(self.repo.ids_propios(actor.id_usuario))
            return [i for i in todos if i in propios]
        if actor.rol == "ADMIN":
            con_unidad = self.repo.ids_con_unidad()
            permitidos = set(self.repo.ids_no_vendidos())
            return [i for i in todos if i in permitidos or i not in con_unidad]
        if actor.rol == "INVITADO":
            r = self.repo.reserva_activa_sesion(actor.id_sesion)
            return [r["id_vehiculo"]] if r else []
        return []

    def comando_permitido(self, actor: Actor, id_vehiculo: int, nombre: str) -> bool:
        """Los invitados solo usan comandos marcados como aptos en las capacidades del modelo."""
        if actor.rol != "INVITADO" or nombre in PARADA:
            return True
        u = self.unidad(id_vehiculo)
        cap = self.capacidades(u["id_modelo"]).get(nombre) if u else None
        return bool(cap and cap["apto_invitado"])

    def duracion_max(self, id_vehiculo: int, nombre: str) -> int:
        u = self.unidad(id_vehiculo)
        cap = self.capacidades(u["id_modelo"]).get(nombre) if u else None
        return cap["duracion_max_ms"] if cap else 60000


class Pilotos:
    """Exclusividad: una sola persona mueve una unidad a la vez. El turno dura VIGENCIA_S desde su
    última orden; DETENER no requiere turno (cualquiera con permiso puede parar)."""

    VIGENCIA_S = 12

    def __init__(self) -> None:
        self._turnos: dict[int, tuple[str, str, float]] = {}
        self._candado = threading.Lock()

    def tomar(self, actor: Actor, id_vehiculo: int) -> None:
        ahora = time.monotonic()
        with self._candado:
            t = self._turnos.get(id_vehiculo)
            if t and t[0] != actor.clave and ahora - t[2] < self.VIGENCIA_S:
                raise Conflicto(f"Otra persona ({t[1]}) está controlando esta unidad. Intenta en unos segundos.")
            self._turnos[id_vehiculo] = (actor.clave, actor.nombre or actor.rol, ahora)

    def liberar(self, id_vehiculo: int, actor: Optional[Actor] = None) -> None:
        with self._candado:
            t = self._turnos.get(id_vehiculo)
            if t and (actor is None or t[0] == actor.clave):
                del self._turnos[id_vehiculo]

    def ocupante(self, id_vehiculo: int) -> Optional[str]:
        with self._candado:
            t = self._turnos.get(id_vehiculo)
        return t[1] if t and time.monotonic() - t[2] < self.VIGENCIA_S else None


def exigir_existente(u: Optional[dict], id_vehiculo: int) -> dict:
    if not u:
        raise NoEncontrado(f"La unidad {id_vehiculo} no está registrada en el inventario")
    return u
