"""Construye una sola vez los objetos de la API y resuelve QUIÉN hace cada petición.

Identidad (4.3):
  Authorization: Bearer <token>  -> cuenta (ADMIN/USUARIO) o invitado, leída de RDS (tabla sesiones).
  X-API-Key: <clave del servidor> -> SERVICIO (ESP32, Thunder Client, panel 4.1). Nunca va en el frontend público.
El rol y el propietario NUNCA se toman del cuerpo de la petición.
"""
import hmac
from typing import Optional

from fastapi import Depends, Path, Request, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.config import configuracion
from app.db.conexion import BaseDatos
from app.errores import Prohibido
from app.repositorios.comercial import RepositorioComercial
from app.repositorios.procedimientos import RepositorioSP
from app.seguridad.permisos import Permisos, Pilotos
from app.seguridad.sesiones import SERVICIO, Actor, NoAutenticado, ServicioSesiones
from app.servicios.comercial import Auditoria, ServicioComercial
from app.servicios.demos import EjecutorDemos, ServicioDemos
from app.servicios.invitados import ServicioInvitados
from app.servicios.movimientos import ServicioEstado, ServicioHistorial, ServicioMovimientos
from app.servicios.vehiculos import ServicioComandos, ServicioVehiculos
from app.tiempo_real.gestor import gestor_ws


class Contenedor:
    def __init__(self) -> None:
        db = BaseDatos(configuracion)
        self.repo = RepositorioSP(db)
        self.comercial_repo = RepositorioComercial(db)
        self.vehiculos = ServicioVehiculos(self.repo)
        self.comandos = ServicioComandos(self.repo, self.vehiculos)
        self.estado = ServicioEstado(self.repo, self.vehiculos)
        self.historial = ServicioHistorial(self.repo, self.vehiculos)
        self.movimientos = ServicioMovimientos(self.repo, self.vehiculos, self.comandos)
        self.demos = ServicioDemos(self.repo, self.vehiculos, self.comandos)
        self.ejecutor = EjecutorDemos(self.repo, self.demos, gestor_ws)
        self.ws = gestor_ws
        # 4.3
        self.sesiones = ServicioSesiones(self.comercial_repo)
        self.permisos = Permisos(self.comercial_repo)
        self.pilotos = Pilotos()
        self.auditoria = Auditoria(self.comercial_repo)
        self.comercial = ServicioComercial(self.comercial_repo, self.repo, self.vehiculos, self.permisos,
                                           self.sesiones, self.auditoria)
        self.invitados = ServicioInvitados(self.comercial_repo, self.permisos, self.pilotos, self.sesiones,
                                           self.auditoria, gestor_ws, self.ejecutor, self.comandos)


app_ctx = Contenedor()

esquema_clave = APIKeyHeader(name="X-API-Key", auto_error=False,
                             description="Clave de SERVICIO del servidor (ESP32/pruebas). No se usa en el navegador.")
esquema_token = HTTPBearer(auto_error=False, description="Token de POST /auth/login o POST /publico/prueba")


def clave_servicio_valida(clave: Optional[str]) -> bool:
    return bool(clave) and hmac.compare_digest(clave, configuracion.api_key)


def resolver_actor(token: Optional[str], clave: Optional[str]) -> Optional[Actor]:
    """Usado por REST y por WebSocket. None = anónimo."""
    if token:
        a = app_ctx.sesiones.actor(token)
        if a is None:
            raise NoAutenticado("La sesión expiró o fue cerrada. Inicia sesión de nuevo.")
        app_ctx.invitados.senal(a)
        return a
    if clave:
        if not clave_servicio_valida(clave):
            raise Prohibido("La X-API-Key no es válida")
        return SERVICIO
    return None


def actor_opcional(cred: Optional[HTTPAuthorizationCredentials] = Security(esquema_token),
                   clave: Optional[str] = Security(esquema_clave)) -> Optional[Actor]:
    return resolver_actor(cred.credentials if cred else None, clave)


def requiere_actor(actor: Optional[Actor] = Depends(actor_opcional)) -> Actor:
    if actor is None:
        raise NoAutenticado("Inicia sesión: falta el encabezado Authorization: Bearer <token>")
    return actor


def requiere_admin(actor: Actor = Depends(requiere_actor)) -> Actor:
    if actor.rol not in ("ADMIN", "SERVICIO"):
        raise Prohibido("Solo el Administrador puede usar esta operación")
    return actor


def requiere_usuario(actor: Actor = Depends(requiere_actor)) -> Actor:
    if actor.rol != "USUARIO":
        raise Prohibido("Operación exclusiva del comprador")
    return actor


def requiere_api_key(actor: Actor = Depends(requiere_actor)) -> Actor:
    """Compatibilidad con el nombre de 4.1/4.2: ahora exige identidad (token o clave de servicio)."""
    return actor


IdVeh = Path(gt=0, description="Identificador del vehículo (unidad)")


def lector_vehiculo(id_vehiculo: int = IdVeh, actor: Actor = Depends(requiere_actor)) -> Actor:
    """Rol + RECURSO: el actor debe poder consultar ESA unidad (propietario, inventario, reserva o soporte)."""
    app_ctx.permisos.exigir(actor, id_vehiculo)
    return actor


def operador_vehiculo(id_vehiculo: int = IdVeh, actor: Actor = Depends(requiere_actor)) -> Actor:
    app_ctx.permisos.exigir(actor, id_vehiculo, operar=True)
    return actor


def ip_cliente(request: Request) -> str:
    return request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0].strip()
