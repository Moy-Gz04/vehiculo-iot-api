"""Reglas de negocio de ADMINISTRACIÓN: modelos, unidades, clientes, asignaciones y auditoría."""
import logging
import secrets
from typing import Optional

import pymysql

from app.errores import Conflicto, NoEncontrado, SolicitudInvalida
from app.repositorios.comercial import RepositorioComercial
from app.repositorios.procedimientos import RepositorioSP
from app.seguridad.contrasenas import generar_hash
from app.seguridad.permisos import Permisos
from app.seguridad.sesiones import Actor, ServicioSesiones
from app.servicios.vehiculos import ServicioVehiculos

log = logging.getLogger("comercial")


class Auditoria:
    def __init__(self, repo: RepositorioComercial) -> None:
        self.repo = repo

    def registrar(self, actor: Optional[Actor], accion: str, recurso: str = "", resultado: str = "OK",
                  detalle: str = "") -> None:
        """Nunca rompe la operación principal: si la bitácora falla, solo se anota en el log."""
        try:
            self.repo.auditar(actor.id_auditoria if actor else None, actor.rol if actor else "ANONIMO",
                              accion, recurso[:60] or None, resultado, detalle)
        except Exception:  # noqa: BLE001
            log.exception("No se pudo registrar la auditoría %s", accion)

    def listar(self, accion, id_actor, limite, desde):
        filas, total = self.repo.listar_auditoria(accion, id_actor, limite, desde)
        return {"total": total, "limite": limite, "desde": desde, "registros": filas}


class ServicioComercial:
    def __init__(self, repo: RepositorioComercial, sp: RepositorioSP, vehiculos: ServicioVehiculos,
                 permisos: Permisos, sesiones: ServicioSesiones, auditoria: Auditoria) -> None:
        self.repo, self.sp, self.vehiculos = repo, sp, vehiculos
        self.permisos, self.sesiones, self.aud = permisos, sesiones, auditoria

    # ---------------- Modelos ----------------
    def modelo(self, id_modelo: int) -> dict:
        m = self.repo.modelo(id_modelo)
        if not m:
            raise NoEncontrado(f"El modelo {id_modelo} no existe")
        m["capacidades"] = self.repo.capacidades(id_modelo)
        return m

    def crear_modelo(self, actor: Actor, d) -> int:
        nuevo = self.repo.crear_modelo(d.nombre, d.descripcion, d.imagen_url, d.publico)
        if d.capacidades:
            self.repo.reemplazar_capacidades(nuevo, [c.model_dump() for c in d.capacidades])
        self.aud.registrar(actor, "MODELO_ALTA", f"modelo:{nuevo}", detalle=d.nombre)
        return nuevo

    def actualizar_modelo(self, actor: Actor, id_modelo: int, d) -> None:
        self.modelo(id_modelo)
        self.repo.actualizar_modelo(id_modelo, d.nombre, d.descripcion, d.imagen_url, d.publico, d.activo)
        self.aud.registrar(actor, "MODELO_CAMBIO", f"modelo:{id_modelo}", detalle=f"{d.nombre} activo={d.activo}")

    def fijar_capacidades(self, actor: Actor, id_modelo: int, caps: list) -> None:
        self.modelo(id_modelo)
        nombres = [c.nombre_comando for c in caps]
        codigos = [c.codigo for c in caps]
        if len(set(nombres)) != len(nombres) or len(set(codigos)) != len(codigos):
            raise SolicitudInvalida("Hay comandos o códigos repetidos en las capacidades")
        self.repo.reemplazar_capacidades(id_modelo, [c.model_dump() for c in caps])
        self.permisos.invalidar()
        self.aud.registrar(actor, "CAPACIDADES", f"modelo:{id_modelo}", detalle=", ".join(nombres)[:250])

    # ---------------- Unidades ----------------
    def unidad(self, id_vehiculo: int) -> dict:
        u = self.repo.unidad(id_vehiculo)
        if not u:
            raise NoEncontrado(f"La unidad {id_vehiculo} no está en el inventario")
        u["asignaciones"] = self.repo.historial_asignaciones(id_vehiculo)
        return u

    def crear_unidad(self, actor: Actor, d) -> int:
        """Vehículo (sp_crear_vehiculo) + sus comandos según las capacidades del modelo (sp_crear_comando)
        + fila de unidades, todo en UNA transacción: o queda completa o no queda nada."""
        m = self.modelo(d.id_modelo)
        if not m["activo"]:
            raise SolicitudInvalida("El modelo está inactivo")
        if not m["capacidades"]:
            raise SolicitudInvalida("El modelo no tiene capacidades (comandos) definidas")
        if d.estado_comercial == "VENDIDA":
            raise SolicitudInvalida("Para vender una unidad usa la asignación a un cliente")
        try:
            with self.sp.db.transaccion() as s:
                id_v = s.llamar("sp_crear_vehiculo", d.nombre, m["nombre"][:80], d.descripcion, d.microcontrolador)[0]["id_vehiculo"]
                for c in m["capacidades"]:
                    s.llamar("sp_crear_comando", id_v, c["nombre_comando"], c["codigo"], c["descripcion"])
                self.repo.crear_unidad(s, id_v, d.id_modelo, d.numero_serie, d.estado_comercial)
        except pymysql.IntegrityError as e:
            if e.args[0] == 1062:
                raise Conflicto(f"Ya existe una unidad con el número de serie {d.numero_serie}") from e
            raise
        self.vehiculos.catalogo.invalidar(id_v)
        self.aud.registrar(actor, "UNIDAD_ALTA", f"unidad:{id_v}", detalle=f"{d.numero_serie} · {m['nombre']}")
        return id_v

    def actualizar_unidad(self, actor: Actor, id_vehiculo: int, d) -> dict:
        u = self.unidad(id_vehiculo)
        if d.estado_comercial == "VENDIDA" and u["estado_comercial"] != "VENDIDA":
            raise SolicitudInvalida("Para vender una unidad usa la asignación a un cliente")
        if u["estado_comercial"] == "VENDIDA" and d.estado_comercial != "VENDIDA":
            raise SolicitudInvalida("La unidad está vendida: primero libérala (DELETE …/asignacion)")
        self.modelo(d.id_modelo)
        try:
            self.repo.actualizar_unidad(id_vehiculo, d.id_modelo, d.numero_serie, d.estado_comercial)
        except pymysql.IntegrityError as e:
            if e.args[0] == 1062:
                raise Conflicto(f"Ya existe una unidad con el número de serie {d.numero_serie}") from e
            raise
        activo = d.estado_comercial != "INACTIVA"
        self.sp.actualizar_vehiculo(id_vehiculo, d.nombre, u["modelo"][:80], d.descripcion, d.microcontrolador, activo)
        self.vehiculos.catalogo.invalidar(id_vehiculo)
        self.permisos.invalidar(id_vehiculo)
        self.aud.registrar(actor, "UNIDAD_CAMBIO", f"unidad:{id_vehiculo}",
                           detalle=f"{u['estado_comercial']}→{d.estado_comercial} · {d.numero_serie}")
        return {"antes": u["estado_comercial"], "despues": d.estado_comercial}

    def baja_unidad(self, actor: Actor, id_vehiculo: int) -> None:
        """Baja LÓGICA: estado INACTIVA y vehiculos.activo = 0. El historial se conserva completo."""
        u = self.unidad(id_vehiculo)
        if u["id_propietario"]:
            self.repo.asignar(id_vehiculo, None, actor.id_usuario)
        self.repo.actualizar_unidad(id_vehiculo, u["id_modelo"], u["numero_serie"], "INACTIVA")
        self.sp.actualizar_vehiculo(id_vehiculo, u["nombre"], u["modelo"][:80], u["descripcion"], u["microcontrolador"], False)
        self.vehiculos.catalogo.invalidar(id_vehiculo)
        self.permisos.invalidar(id_vehiculo)
        self.aud.registrar(actor, "UNIDAD_BAJA", f"unidad:{id_vehiculo}", detalle=f"baja lógica de {u['numero_serie']}")

    def asignar(self, actor: Actor, id_vehiculo: int, id_usuario: Optional[int]) -> Optional[int]:
        """Asigna (o libera con None). Devuelve el propietario anterior para revocarle el canal WSS."""
        u = self.unidad(id_vehiculo)
        if u["estado_comercial"] == "INACTIVA":
            raise SolicitudInvalida("La unidad está inactiva: reactívala antes de asignarla")
        if id_usuario:
            c = self.repo.usuario(id_usuario)
            if not c or c["rol"] != "USUARIO":
                raise NoEncontrado(f"El cliente {id_usuario} no existe")
            if not c["activo"]:
                raise SolicitudInvalida("El cliente está dado de baja")
            if u["id_propietario"] == id_usuario:
                raise Conflicto("La unidad ya pertenece a ese cliente")
        elif not u["id_propietario"]:
            raise SolicitudInvalida("La unidad no tiene propietario")
        self.repo.asignar(id_vehiculo, id_usuario, actor.id_usuario)
        self.permisos.invalidar(id_vehiculo)
        self.aud.registrar(actor, "ASIGNACION" if id_usuario else "LIBERACION", f"unidad:{id_vehiculo}",
                           detalle=f"propietario {u['id_propietario'] or '—'} → {id_usuario or '—'}")
        return u["id_propietario"]

    def autorizar_soporte(self, actor: Actor, id_vehiculo: int, horas: int) -> None:
        """El COMPRADOR da (o retira con 0) consentimiento para que la empresa opere su unidad."""
        u = self.unidad(id_vehiculo)
        if u["id_propietario"] != actor.id_usuario:
            raise NoEncontrado(f"La unidad {id_vehiculo} no está en tus vehículos")
        self.repo.fijar_soporte(id_vehiculo, horas)
        self.permisos.invalidar(id_vehiculo)
        self.aud.registrar(actor, "SOPORTE", f"unidad:{id_vehiculo}", detalle=f"{horas} h" if horas else "retirado")

    # ---------------- Clientes ----------------
    def crear_cliente(self, actor: Actor, d) -> dict:
        pw = d.password or secrets.token_urlsafe(9)
        try:
            nuevo = self.repo.crear_usuario(d.correo.lower(), d.nombre, d.rol, generar_hash(pw))
        except pymysql.IntegrityError as e:
            raise Conflicto("Ya existe una cuenta con ese correo") from e
        self.aud.registrar(actor, "CLIENTE_ALTA", f"usuario:{nuevo}", detalle=f"rol={d.rol}")
        return {"id": nuevo, "password_temporal": None if d.password else pw}

    def actualizar_cliente(self, actor: Actor, id_usuario: int, d) -> bool:
        """Devuelve True si se dio de baja (para cerrar sus sesiones y canales)."""
        c = self.repo.usuario(id_usuario)
        if not c:
            raise NoEncontrado(f"La cuenta {id_usuario} no existe")
        if id_usuario == actor.id_usuario and not d.activo:
            raise SolicitudInvalida("No puedes darte de baja a ti mismo")
        try:
            self.repo.actualizar_usuario(id_usuario, d.correo.lower(), d.nombre, d.activo)
        except pymysql.IntegrityError as e:
            raise Conflicto("Ya existe una cuenta con ese correo") from e
        baja = bool(c["activo"]) and not d.activo
        if baja:
            self.sesiones.revocar_usuario(id_usuario)
        self.aud.registrar(actor, "CLIENTE_BAJA" if baja else "CLIENTE_CAMBIO", f"usuario:{id_usuario}",
                           detalle=f"activo={d.activo}")
        return baja

    def restablecer_password(self, actor: Actor, id_usuario: int) -> str:
        if not self.repo.usuario(id_usuario):
            raise NoEncontrado(f"La cuenta {id_usuario} no existe")
        pw = secrets.token_urlsafe(9)
        self.repo.cambiar_password(id_usuario, generar_hash(pw))
        self.sesiones.revocar_usuario(id_usuario)
        self.aud.registrar(actor, "PASSWORD_RESET", f"usuario:{id_usuario}")
        return pw
