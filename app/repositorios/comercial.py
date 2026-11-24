"""Acceso a las tablas de ADMINISTRACIÓN (4.3) con SQL parametrizado. Sin reglas de negocio.

Las 6 tablas originales se siguen usando SOLO a través de sus 21 SP (repositorios/procedimientos.py);
aquí únicamente se LEEN con JOIN para armar listados (nunca se escriben con SQL directo).
Los métodos que reciben `s` trabajan dentro de una transacción abierta.
"""
from typing import Optional

from app.db.conexion import BaseDatos, Sesion

_UNIDAD = """
SELECT u.id_vehiculo, u.numero_serie, u.estado_comercial, u.id_modelo, m.nombre AS modelo,
       u.id_propietario, p.nombre AS propietario, p.correo AS correo_propietario,
       u.soporte_hasta, u.fecha_alta, v.nombre, v.descripcion, v.microcontrolador, v.activo
FROM unidades u
JOIN vehiculos v ON v.id_vehiculo = u.id_vehiculo
JOIN modelos m   ON m.id_modelo = u.id_modelo
LEFT JOIN usuarios p ON p.id_usuario = u.id_propietario
"""


class RepositorioComercial:
    def __init__(self, db: BaseDatos) -> None:
        self.db = db

    # ---------------- Usuarios / clientes ----------------
    def usuario_por_correo(self, correo: str) -> Optional[dict]:
        f = self.db.consultar("SELECT * FROM usuarios WHERE correo = %s", correo)
        return f[0] if f else None

    def usuario(self, id_usuario: int) -> Optional[dict]:
        f = self.db.consultar("SELECT id_usuario, correo, nombre, rol, activo, fecha_alta, fecha_baja "
                              "FROM usuarios WHERE id_usuario = %s", id_usuario)
        return f[0] if f else None

    def listar_usuarios(self, rol: Optional[str], texto: Optional[str], activos: Optional[bool],
                        limite: int, desde: int) -> tuple[list[dict], int]:
        where, args = ["1=1"], []
        if rol:
            where.append("u.rol = %s"); args.append(rol)
        if texto:
            where.append("(u.nombre LIKE %s OR u.correo LIKE %s)"); args += [f"%{texto}%"] * 2
        if activos is not None:
            where.append("u.activo = %s"); args.append(int(activos))
        w = " AND ".join(where)
        total = self.db.consultar(f"SELECT COUNT(*) AS n FROM usuarios u WHERE {w}", *args)[0]["n"]
        filas = self.db.consultar(
            f"SELECT u.id_usuario, u.correo, u.nombre, u.rol, u.activo, u.fecha_alta, u.fecha_baja, "
            f"(SELECT COUNT(*) FROM unidades x WHERE x.id_propietario = u.id_usuario) AS unidades "
            f"FROM usuarios u WHERE {w} ORDER BY u.id_usuario DESC LIMIT %s OFFSET %s", *args, limite, desde)
        return filas, total

    def crear_usuario(self, correo, nombre, rol, hash_password) -> int:
        return self.db.ejecutar("INSERT INTO usuarios (correo, nombre, rol, hash_password) VALUES (%s, %s, %s, %s)",
                                correo, nombre, rol, hash_password)

    def actualizar_usuario(self, id_usuario, correo, nombre, activo: bool) -> None:
        self.db.ejecutar("UPDATE usuarios SET correo = %s, nombre = %s, activo = %s, "
                         "fecha_baja = IF(%s = 0, COALESCE(fecha_baja, NOW()), NULL) WHERE id_usuario = %s",
                         correo, nombre, int(activo), int(activo), id_usuario)

    def cambiar_password(self, id_usuario, hash_password) -> None:
        self.db.ejecutar("UPDATE usuarios SET hash_password = %s WHERE id_usuario = %s", hash_password, id_usuario)

    # ---------------- Sesiones ----------------
    def crear_sesion(self, token_hash, id_usuario, tipo, minutos: int, s: Optional[Sesion] = None) -> int:
        sql = ("INSERT INTO sesiones (token_hash, id_usuario, tipo, expira) "
               "VALUES (%s, %s, %s, UTC_TIMESTAMP() + INTERVAL %s MINUTE)")
        return (s or self.db).ejecutar(sql, token_hash, id_usuario, tipo, minutos)

    def sesion_por_token(self, token_hash) -> Optional[dict]:
        f = self.db.consultar(
            "SELECT s.id_sesion, s.tipo, s.expira, s.id_usuario, u.nombre, u.rol, u.correo, u.activo "
            "FROM sesiones s LEFT JOIN usuarios u ON u.id_usuario = s.id_usuario "
            "WHERE s.token_hash = %s AND s.revocada_en IS NULL AND s.expira > UTC_TIMESTAMP()", token_hash)
        return f[0] if f else None

    def revocar_sesion(self, id_sesion) -> None:
        self.db.ejecutar("UPDATE sesiones SET revocada_en = UTC_TIMESTAMP() WHERE id_sesion = %s AND revocada_en IS NULL",
                         id_sesion)

    def revocar_sesiones_usuario(self, id_usuario) -> list[int]:
        ids = [r["id_sesion"] for r in self.db.consultar(
            "SELECT id_sesion FROM sesiones WHERE id_usuario = %s AND revocada_en IS NULL", id_usuario)]
        self.db.ejecutar("UPDATE sesiones SET revocada_en = UTC_TIMESTAMP() WHERE id_usuario = %s AND revocada_en IS NULL",
                         id_usuario)
        return ids

    # ---------------- Modelos y capacidades ----------------
    def listar_modelos(self, solo_publicos: bool = False) -> list[dict]:
        w = "WHERE m.publico = 1 AND m.activo = 1" if solo_publicos else ""
        return self.db.consultar(
            "SELECT m.*, (SELECT COUNT(*) FROM unidades u WHERE u.id_modelo = m.id_modelo) AS unidades, "
            "(SELECT COUNT(*) FROM unidades u WHERE u.id_modelo = m.id_modelo AND u.estado_comercial = 'EXHIBICION') "
            f"AS en_exhibicion FROM modelos m {w} ORDER BY m.nombre")

    def modelo(self, id_modelo) -> Optional[dict]:
        f = self.db.consultar("SELECT * FROM modelos WHERE id_modelo = %s", id_modelo)
        return f[0] if f else None

    def crear_modelo(self, nombre, descripcion, imagen_url, publico) -> int:
        return self.db.ejecutar("INSERT INTO modelos (nombre, descripcion, imagen_url, publico) VALUES (%s, %s, %s, %s)",
                                nombre, descripcion, imagen_url, int(publico))

    def actualizar_modelo(self, id_modelo, nombre, descripcion, imagen_url, publico, activo) -> None:
        self.db.ejecutar("UPDATE modelos SET nombre = %s, descripcion = %s, imagen_url = %s, publico = %s, activo = %s "
                         "WHERE id_modelo = %s", nombre, descripcion, imagen_url, int(publico), int(activo), id_modelo)

    def capacidades(self, id_modelo) -> list[dict]:
        return self.db.consultar("SELECT nombre_comando, codigo, descripcion, apto_invitado, duracion_max_ms "
                                 "FROM modelo_capacidades WHERE id_modelo = %s ORDER BY codigo", id_modelo)

    def reemplazar_capacidades(self, id_modelo, lista: list[dict]) -> None:
        with self.db.transaccion() as s:
            s.ejecutar("DELETE FROM modelo_capacidades WHERE id_modelo = %s", id_modelo)
            for c in lista:
                s.ejecutar("INSERT INTO modelo_capacidades (id_modelo, nombre_comando, codigo, descripcion, apto_invitado, "
                           "duracion_max_ms) VALUES (%s, %s, %s, %s, %s, %s)", id_modelo, c["nombre_comando"], c["codigo"],
                           c.get("descripcion"), int(c["apto_invitado"]), c["duracion_max_ms"])

    # ---------------- Unidades ----------------
    def unidad(self, id_vehiculo) -> Optional[dict]:
        f = self.db.consultar(_UNIDAD + "WHERE u.id_vehiculo = %s", id_vehiculo)
        return f[0] if f else None

    def unidades_de(self, id_vehiculos: list[int]) -> dict[int, dict]:
        if not id_vehiculos:
            return {}
        marcas = ", ".join(["%s"] * len(id_vehiculos))
        return {u["id_vehiculo"]: u for u in self.db.consultar(_UNIDAD + f"WHERE u.id_vehiculo IN ({marcas})", *id_vehiculos)}

    def listar_unidades(self, estado, id_modelo, id_propietario, texto, limite, desde) -> tuple[list[dict], int]:
        where, args = ["1=1"], []
        if estado:
            where.append("u.estado_comercial = %s"); args.append(estado)
        if id_modelo:
            where.append("u.id_modelo = %s"); args.append(id_modelo)
        if id_propietario:
            where.append("u.id_propietario = %s"); args.append(id_propietario)
        if texto:
            where.append("(v.nombre LIKE %s OR u.numero_serie LIKE %s OR p.nombre LIKE %s)"); args += [f"%{texto}%"] * 3
        w = " AND ".join(where)
        total = self.db.consultar(
            "SELECT COUNT(*) AS n FROM unidades u JOIN vehiculos v ON v.id_vehiculo = u.id_vehiculo "
            f"LEFT JOIN usuarios p ON p.id_usuario = u.id_propietario WHERE {w}", *args)[0]["n"]
        filas = self.db.consultar(_UNIDAD + f"WHERE {w} ORDER BY u.id_vehiculo LIMIT %s OFFSET %s", *args, limite, desde)
        return filas, total

    def ids_propios(self, id_usuario) -> list[int]:
        return [r["id_vehiculo"] for r in self.db.consultar(
            "SELECT id_vehiculo FROM unidades WHERE id_propietario = %s AND estado_comercial = 'VENDIDA'", id_usuario)]

    def ids_no_vendidos(self) -> list[int]:
        return [r["id_vehiculo"] for r in self.db.consultar(
            "SELECT id_vehiculo FROM unidades WHERE estado_comercial <> 'VENDIDA' "
            "OR (soporte_hasta IS NOT NULL AND soporte_hasta > UTC_TIMESTAMP())")]

    def ids_con_unidad(self) -> set[int]:
        return {r["id_vehiculo"] for r in self.db.consultar("SELECT id_vehiculo FROM unidades")}

    def crear_unidad(self, s: Sesion, id_vehiculo, id_modelo, serie, estado) -> None:
        s.ejecutar("INSERT INTO unidades (id_vehiculo, id_modelo, numero_serie, estado_comercial) VALUES (%s, %s, %s, %s)",
                   id_vehiculo, id_modelo, serie, estado)

    def actualizar_unidad(self, id_vehiculo, id_modelo, serie, estado) -> None:
        self.db.ejecutar("UPDATE unidades SET id_modelo = %s, numero_serie = %s, estado_comercial = %s WHERE id_vehiculo = %s",
                         id_modelo, serie, estado, id_vehiculo)

    def fijar_soporte(self, id_vehiculo, horas: int) -> None:
        if horas <= 0:
            self.db.ejecutar("UPDATE unidades SET soporte_hasta = NULL WHERE id_vehiculo = %s", id_vehiculo)
        else:
            self.db.ejecutar("UPDATE unidades SET soporte_hasta = UTC_TIMESTAMP() + INTERVAL %s HOUR WHERE id_vehiculo = %s",
                             horas, id_vehiculo)

    def asignar(self, id_vehiculo, id_usuario: Optional[int], id_admin) -> None:
        """Cierra la asignación vigente y abre otra (o deja la unidad DISPONIBLE). Todo en una transacción."""
        with self.db.transaccion() as s:
            s.ejecutar("UPDATE asignaciones SET fin = UTC_TIMESTAMP() WHERE id_vehiculo = %s AND fin IS NULL", id_vehiculo)
            if id_usuario:
                s.ejecutar("INSERT INTO asignaciones (id_vehiculo, id_usuario, id_admin, inicio) VALUES (%s, %s, %s, UTC_TIMESTAMP())",
                           id_vehiculo, id_usuario, id_admin)
                s.ejecutar("UPDATE unidades SET id_propietario = %s, estado_comercial = 'VENDIDA', soporte_hasta = NULL "
                           "WHERE id_vehiculo = %s", id_usuario, id_vehiculo)
            else:
                s.ejecutar("UPDATE unidades SET id_propietario = NULL, estado_comercial = 'DISPONIBLE', soporte_hasta = NULL "
                           "WHERE id_vehiculo = %s", id_vehiculo)

    def historial_asignaciones(self, id_vehiculo) -> list[dict]:
        return self.db.consultar(
            "SELECT a.id_asignacion, a.id_usuario, u.nombre AS cliente, a.id_admin, a.inicio, a.fin "
            "FROM asignaciones a JOIN usuarios u ON u.id_usuario = a.id_usuario WHERE a.id_vehiculo = %s "
            "ORDER BY a.id_asignacion DESC", id_vehiculo)

    # ---------------- Demos (propiedad) ----------------
    def propiedad_demos(self, ids: list[int]) -> dict[int, dict]:
        if not ids:
            return {}
        marcas = ", ".join(["%s"] * len(ids))
        return {r["id_demo"]: r for r in self.db.consultar(
            f"SELECT id_demo, tipo, id_propietario FROM demo_propiedad WHERE id_demo IN ({marcas})", *ids)}

    def fijar_propiedad_demo(self, id_demo, tipo, id_propietario) -> None:
        self.db.ejecutar("INSERT INTO demo_propiedad (id_demo, tipo, id_propietario) VALUES (%s, %s, %s) "
                         "ON DUPLICATE KEY UPDATE tipo = VALUES(tipo), id_propietario = VALUES(id_propietario)",
                         id_demo, tipo, id_propietario)

    # ---------------- Reservas de invitado ----------------
    def reserva_activa_vehiculo(self, id_vehiculo) -> Optional[dict]:
        f = self.db.consultar("SELECT * FROM reservas_invitado WHERE id_vehiculo = %s AND fin IS NULL "
                              "AND expira > UTC_TIMESTAMP() ORDER BY id_reserva DESC LIMIT 1", id_vehiculo)
        return f[0] if f else None

    def reserva_activa_sesion(self, id_sesion) -> Optional[dict]:
        f = self.db.consultar("SELECT r.*, TIMESTAMPDIFF(SECOND, UTC_TIMESTAMP(), r.expira) AS restantes_s "
                              "FROM reservas_invitado r WHERE r.id_sesion = %s AND r.fin IS NULL "
                              "AND r.expira > UTC_TIMESTAMP() ORDER BY r.id_reserva DESC LIMIT 1", id_sesion)
        return f[0] if f else None

    def crear_reserva(self, id_vehiculo, token_hash, minutos) -> Optional[tuple[int, int]]:
        """Sesión de invitado + reserva en UNA transacción. Bloquea la fila de la unidad (FOR UPDATE)
        para que dos invitados no reserven la misma a la vez. None si ya está ocupada."""
        with self.db.transaccion() as s:
            s.consultar("SELECT id_vehiculo FROM unidades WHERE id_vehiculo = %s FOR UPDATE", id_vehiculo)
            if s.consultar("SELECT 1 FROM reservas_invitado WHERE id_vehiculo = %s AND fin IS NULL "
                           "AND expira > UTC_TIMESTAMP()", id_vehiculo):
                return None
            id_sesion = self.crear_sesion(token_hash, None, "INVITADO", minutos, s=s)
            id_reserva = s.ejecutar("INSERT INTO reservas_invitado (id_vehiculo, id_sesion, inicio, expira) VALUES "
                                    "(%s, %s, UTC_TIMESTAMP(), UTC_TIMESTAMP() + INTERVAL %s MINUTE)",
                                    id_vehiculo, id_sesion, minutos)
            return id_sesion, id_reserva

    def cerrar_reserva(self, id_reserva, motivo) -> bool:
        return bool(self.db.ejecutar("UPDATE reservas_invitado SET fin = UTC_TIMESTAMP(), motivo_fin = %s "
                                     "WHERE id_reserva = %s AND fin IS NULL", motivo, id_reserva))

    def reservas_vencidas(self) -> list[dict]:
        return self.db.consultar("SELECT id_reserva, id_vehiculo, id_sesion FROM reservas_invitado "
                                 "WHERE fin IS NULL AND expira <= UTC_TIMESTAMP()")

    def reservas_abiertas(self) -> list[dict]:
        return self.db.consultar("SELECT id_reserva, id_vehiculo, id_sesion FROM reservas_invitado WHERE fin IS NULL")

    def unidades_exhibicion(self, id_modelo: Optional[int] = None) -> list[dict]:
        w, args = "", []
        if id_modelo:
            w, args = "AND u.id_modelo = %s", [id_modelo]
        return self.db.consultar(
            "SELECT u.id_vehiculo, u.id_modelo, v.nombre, "
            "EXISTS(SELECT 1 FROM reservas_invitado r WHERE r.id_vehiculo = u.id_vehiculo AND r.fin IS NULL "
            "AND r.expira > UTC_TIMESTAMP()) AS ocupada "
            "FROM unidades u JOIN vehiculos v ON v.id_vehiculo = u.id_vehiculo "
            f"WHERE u.estado_comercial = 'EXHIBICION' AND v.activo = 1 {w} ORDER BY u.id_vehiculo", *args)

    # ---------------- Auditoría ----------------
    def auditar(self, id_actor, rol, accion, recurso, resultado, detalle) -> None:
        self.db.ejecutar("INSERT INTO auditoria (id_actor, rol, accion, recurso, resultado, detalle) "
                         "VALUES (%s, %s, %s, %s, %s, %s)", id_actor, rol, accion, recurso, resultado,
                         (detalle or "")[:255] or None)

    def listar_auditoria(self, accion, id_actor, limite, desde) -> tuple[list[dict], int]:
        where, args = ["1=1"], []
        if accion:
            where.append("a.accion = %s"); args.append(accion)
        if id_actor:
            where.append("a.id_actor = %s"); args.append(id_actor)
        w = " AND ".join(where)
        total = self.db.consultar(f"SELECT COUNT(*) AS n FROM auditoria a WHERE {w}", *args)[0]["n"]
        filas = self.db.consultar(
            f"SELECT a.*, u.nombre AS actor FROM auditoria a LEFT JOIN usuarios u ON u.id_usuario = a.id_actor "
            f"WHERE {w} ORDER BY a.id_auditoria DESC LIMIT %s OFFSET %s", *args, limite, desde)
        return filas, total

    # ---------------- Dashboard ----------------
    def resumen(self) -> dict:
        r = self.db.consultar(
            "SELECT (SELECT COUNT(*) FROM modelos WHERE activo = 1) AS modelos, "
            "(SELECT COUNT(*) FROM unidades) AS unidades, "
            "(SELECT COUNT(*) FROM unidades WHERE estado_comercial = 'DISPONIBLE') AS disponibles, "
            "(SELECT COUNT(*) FROM unidades WHERE estado_comercial = 'VENDIDA') AS vendidas, "
            "(SELECT COUNT(*) FROM unidades WHERE estado_comercial = 'EXHIBICION') AS exhibicion, "
            "(SELECT COUNT(*) FROM unidades WHERE estado_comercial = 'INACTIVA') AS inactivas, "
            "(SELECT COUNT(*) FROM usuarios WHERE rol = 'USUARIO' AND activo = 1) AS clientes, "
            "(SELECT COUNT(*) FROM demo_propiedad WHERE tipo = 'FABRICA') AS demos_fabrica, "
            "(SELECT COUNT(*) FROM demo_propiedad WHERE tipo = 'PRIVADA') AS demos_privadas, "
            "(SELECT COUNT(*) FROM reservas_invitado WHERE fin IS NULL AND expira > UTC_TIMESTAMP()) AS pruebas_activas, "
            "(SELECT COUNT(*) FROM historial_comandos) AS movimientos_historicos")
        return r[0]
