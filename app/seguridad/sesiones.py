"""Autenticación: login/logout con token opaco, sesiones de invitado y límite de intentos.

- El token (256 bits aleatorios) solo lo conoce el navegador; en RDS se guarda su SHA-256.
- Expiración: 8 h para cuentas, minutos para invitados. Logout y baja de cuenta revocan al instante.
- El rol NUNCA viene del navegador: se lee de RDS a partir del token.
"""
import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Optional

from app.errores import ErrorNegocio
from app.repositorios.comercial import RepositorioComercial
from app.seguridad.contrasenas import HASH_SENUELO, verificar

HORAS_SESION = 8


class NoAutenticado(ErrorNegocio):
    codigo_http = 401


class DemasiadosIntentos(ErrorNegocio):
    codigo_http = 429


@dataclass(frozen=True)
class Actor:
    rol: str                      # ADMIN · USUARIO · INVITADO · SERVICIO
    id_usuario: Optional[int] = None
    id_sesion: Optional[int] = None
    nombre: str = ""

    @property
    def clave(self) -> str:
        """Identidad para la exclusividad de control (una persona = una clave)."""
        return f"{self.rol}:{self.id_usuario or self.id_sesion or 0}"

    @property
    def id_auditoria(self) -> Optional[int]:
        return self.id_usuario


SERVICIO = Actor(rol="SERVICIO", nombre="Servicio (X-API-Key)")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LimiteIntentos:
    """Ventana deslizante en memoria: N intentos por clave en S segundos."""

    def __init__(self, maximo: int, segundos: int) -> None:
        self.maximo, self.segundos = maximo, segundos
        self._marcas: dict[str, deque] = defaultdict(deque)
        self._candado = threading.Lock()

    def registrar(self, clave: str) -> bool:
        """True si todavía se permite; False si ya excedió el límite."""
        ahora = time.monotonic()
        with self._candado:
            q = self._marcas[clave]
            while q and ahora - q[0] > self.segundos:
                q.popleft()
            if len(q) >= self.maximo:
                return False
            q.append(ahora)
            return True

    def limpiar(self, clave: str) -> None:
        with self._candado:
            self._marcas.pop(clave, None)


class ServicioSesiones:
    CACHE_S = 15   # el token validado se recuerda 15 s para no consultar RDS en cada movimiento

    def __init__(self, repo: RepositorioComercial) -> None:
        self.repo = repo
        self.fallos = LimiteIntentos(5, 300)
        self._cache: dict[str, tuple[float, Actor]] = {}
        self._candado = threading.Lock()

    def login(self, correo: str, password: str, ip: str) -> dict:
        llave = f"{ip}|{correo.lower()}"
        if not self.fallos.registrar(llave):
            raise DemasiadosIntentos("Demasiados intentos fallidos. Espera 5 minutos.")
        u = self.repo.usuario_por_correo(correo.lower())
        ok = verificar(password, u["hash_password"] if u else HASH_SENUELO)
        if not u or not ok or not u["activo"]:
            raise NoAutenticado("Correo o contraseña incorrectos")   # mismo mensaje: no revela si existe
        self.fallos.limpiar(llave)
        token = secrets.token_urlsafe(32)
        id_sesion = self.repo.crear_sesion(hash_token(token), u["id_usuario"], "USUARIO", HORAS_SESION * 60)
        return {"token": token, "expira_en_s": HORAS_SESION * 3600, "id_sesion": id_sesion,
                "usuario": {"id_usuario": u["id_usuario"], "nombre": u["nombre"], "correo": u["correo"], "rol": u["rol"]}}

    def actor(self, token: str) -> Optional[Actor]:
        h = hash_token(token)
        with self._candado:
            c = self._cache.get(h)
        if c and time.monotonic() - c[0] < self.CACHE_S:
            return c[1]
        s = self.repo.sesion_por_token(h)
        if not s:
            with self._candado:
                self._cache.pop(h, None)
            return None
        if s["tipo"] == "INVITADO":
            a = Actor(rol="INVITADO", id_sesion=s["id_sesion"], nombre="Invitado")
        else:
            if not s["activo"]:
                return None
            a = Actor(rol=s["rol"], id_usuario=s["id_usuario"], id_sesion=s["id_sesion"], nombre=s["nombre"])
        with self._candado:
            self._cache[h] = (time.monotonic(), a)
        return a

    def olvidar(self, id_sesion: Optional[int] = None, id_usuario: Optional[int] = None) -> None:
        """Quita de la caché las sesiones revocadas: el siguiente uso ya responde 401."""
        with self._candado:
            for h, (_, a) in list(self._cache.items()):
                if (id_sesion and a.id_sesion == id_sesion) or (id_usuario and a.id_usuario == id_usuario):
                    del self._cache[h]

    def logout(self, actor: Actor) -> None:
        if actor.id_sesion:
            self.repo.revocar_sesion(actor.id_sesion)
            self.olvidar(id_sesion=actor.id_sesion)

    def revocar_usuario(self, id_usuario: int) -> list[int]:
        ids = self.repo.revocar_sesiones_usuario(id_usuario)
        self.olvidar(id_usuario=id_usuario)
        return ids
