"""Esquemas Pydantic de la práctica 4.3 (autenticación, administración, demos e invitados)."""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

Rol = Literal["ADMIN", "USUARIO"]
EstadoComercial = Literal["DISPONIBLE", "VENDIDA", "EXHIBICION", "INACTIVA"]
CORREO = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


# ---------------- Autenticación ----------------
class Login(BaseModel):
    correo: str = Field(pattern=CORREO, max_length=120, examples=["admin@excavadora.iot"])
    password: str = Field(min_length=1, max_length=128)


class UsuarioSesion(BaseModel):
    id_usuario: Optional[int] = None
    nombre: str
    correo: Optional[str] = None
    rol: Literal["ADMIN", "USUARIO", "INVITADO", "SERVICIO"]


class SesionIniciada(BaseModel):
    token: str = Field(description="Enviar como Authorization: Bearer <token>. No se guarda en RDS (solo su hash).")
    expira_en_s: int
    usuario: UsuarioSesion


# ---------------- Modelos ----------------
class Capacidad(BaseModel):
    nombre_comando: str = Field(min_length=1, max_length=60, pattern=r"^[A-Z0-9_]+$", examples=["AVANZAR"])
    codigo: int = Field(ge=0, le=9999)
    descripcion: Optional[str] = Field(None, max_length=255)
    apto_invitado: bool = False
    duracion_max_ms: int = Field(5000, ge=100, le=60000)


class ModeloEntrada(BaseModel):
    nombre: str = Field(min_length=2, max_length=80, examples=["Excavadora IoT"])
    descripcion: Optional[str] = Field(None, max_length=255)
    imagen_url: Optional[str] = Field(None, max_length=255, pattern=r"^(https://|/|assets/).*")
    publico: bool = True
    capacidades: list[Capacidad] = Field(default_factory=list, max_length=40)


class ModeloActualizar(BaseModel):
    nombre: str = Field(min_length=2, max_length=80)
    descripcion: Optional[str] = Field(None, max_length=255)
    imagen_url: Optional[str] = Field(None, max_length=255, pattern=r"^(https://|/|assets/).*")
    publico: bool = True
    activo: bool = True


# ---------------- Unidades ----------------
class UnidadEntrada(BaseModel):
    id_modelo: int = Field(gt=0)
    numero_serie: str = Field(min_length=3, max_length=40, pattern=r"^[A-Z0-9-]+$", examples=["EXC-2026-002"])
    nombre: str = Field(min_length=1, max_length=80, examples=["Excavadora 2"])
    descripcion: Optional[str] = Field(None, max_length=255)
    microcontrolador: Optional[str] = Field("ESP32", max_length=50)
    estado_comercial: EstadoComercial = "DISPONIBLE"


class UnidadActualizar(UnidadEntrada):
    pass


class Asignacion(BaseModel):
    id_usuario: int = Field(gt=0, description="Comprador (rol USUARIO) que recibe la unidad")


class Soporte(BaseModel):
    horas: int = Field(ge=0, le=72, description="0 retira el permiso de soporte")


class Pagina(BaseModel):
    total: int
    limite: int
    desde: int


class UnidadesPagina(Pagina):
    unidades: list[dict]


# ---------------- Clientes ----------------
class ClienteEntrada(BaseModel):
    correo: str = Field(pattern=CORREO, max_length=120, examples=["comprador2@correo.com"])
    nombre: str = Field(min_length=2, max_length=100)
    rol: Rol = "USUARIO"
    password: Optional[str] = Field(None, min_length=8, max_length=128,
                                    description="Si se omite se genera una temporal y se devuelve una sola vez")


class ClienteActualizar(BaseModel):
    correo: str = Field(pattern=CORREO, max_length=120)
    nombre: str = Field(min_length=2, max_length=100)
    activo: bool = True


class ClienteCreado(BaseModel):
    id: int
    mensaje: str
    password_temporal: Optional[str] = None


class ClientesPagina(Pagina):
    clientes: list[dict]


class AuditoriaPagina(Pagina):
    registros: list[dict]


# ---------------- Demos (editor) ----------------
class PasoDemo(BaseModel):
    id_comando: int = Field(gt=0)
    duracion_ms: int = Field(gt=0, le=60000)
    pausa_ms: int = Field(0, ge=0, le=60000)


class PasosDemo(BaseModel):
    pasos: list[PasoDemo] = Field(min_length=1, max_length=50, description="En el orden en que se ejecutan")


# ---------------- Invitados ----------------
class SolicitudPrueba(BaseModel):
    id_modelo: int = Field(gt=0)


class PruebaIniciada(BaseModel):
    token: str
    id_vehiculo: int
    vehiculo: str
    modelo: str
    expira_en_s: int
    comandos: list[str]


class EstadoPrueba(BaseModel):
    activa: bool
    restantes_s: int
    id_vehiculo: Optional[int] = None
    comandos: list[str] = []


class Resumen(BaseModel):
    modelos: int
    unidades: int
    disponibles: int
    vendidas: int
    exhibicion: int
    inactivas: int
    clientes: int
    demos_fabrica: int
    demos_privadas: int
    pruebas_activas: int
    movimientos_historicos: int
    canales_wss_abiertos: int
    generado: datetime
