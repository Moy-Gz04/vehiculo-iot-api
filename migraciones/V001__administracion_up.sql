-- =====================================================================================
-- V001 · Práctica 4.3 ADMINISTRACIÓN · UP (solo CREATE TABLE IF NOT EXISTS)
-- Base: vehiculo_iot (MySQL 8.4 en Amazon RDS)
--
-- Inventario ANTES (verificado con GET /portal/api/rds el 2026-11-23):
--   vehiculos(15) · comandos(82) · estado_vehiculo(14) · historial_comandos(3905)
--   demos(15) · demo_movimientos(102) · 21 procedimientos almacenados
--
-- Reglas de esta migración:
--   * NO altera, vacía ni borra ninguna tabla existente; NO cambia ningún SP.
--   * Las tablas nuevas EXTIENDEN a las existentes con relaciones 1:1 (unidades -> vehiculos,
--     demo_propiedad -> demos), así los IDs que usan CONTROL y MONITOREO no cambian.
--   * {TIPO_ID_VEHICULO} y {TIPO_ID_DEMO} los sustituye migrar.py con el COLUMN_TYPE real
--     (las FK exigen el mismo tipo exacto que la PK original).
--   * El DDL de MySQL hace COMMIT implícito: si un paso falla, los anteriores YA quedaron.
--     Por eso cada sentencia es idempotente (IF NOT EXISTS) y se puede volver a ejecutar.
-- =====================================================================================

-- Control de versiones de las migraciones aplicadas
CREATE TABLE IF NOT EXISTS schema_migraciones (
  version      VARCHAR(20)  NOT NULL,
  descripcion  VARCHAR(120) NOT NULL,
  aplicada_en  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  resultado    VARCHAR(20)  NOT NULL,
  PRIMARY KEY (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Cuentas con credenciales permanentes: Administrador (empresa) y Usuario (comprador).
-- El Invitado NO tiene cuenta: usa una sesión temporal (tabla sesiones, tipo INVITADO).
CREATE TABLE IF NOT EXISTS usuarios (
  id_usuario     INT          NOT NULL AUTO_INCREMENT,
  correo         VARCHAR(120) NOT NULL,
  nombre         VARCHAR(100) NOT NULL,
  rol            ENUM('ADMIN','USUARIO') NOT NULL DEFAULT 'USUARIO',
  hash_password  VARCHAR(200) NOT NULL,
  activo         TINYINT(1)   NOT NULL DEFAULT 1,
  fecha_alta     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  fecha_baja     DATETIME     NULL,
  PRIMARY KEY (id_usuario),
  UNIQUE KEY uq_usuarios_correo (correo),
  KEY ix_usuarios_rol (rol, activo)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Sesiones (token opaco; en BD solo se guarda su SHA-256, nunca el token)
CREATE TABLE IF NOT EXISTS sesiones (
  id_sesion    INT        NOT NULL AUTO_INCREMENT,
  token_hash   CHAR(64)   NOT NULL,
  id_usuario   INT        NULL,
  tipo         ENUM('USUARIO','INVITADO') NOT NULL,
  creada       DATETIME   NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expira       DATETIME   NOT NULL,
  revocada_en  DATETIME   NULL,
  PRIMARY KEY (id_sesion),
  UNIQUE KEY uq_sesiones_token (token_hash),
  KEY ix_sesiones_usuario (id_usuario, revocada_en),
  KEY ix_sesiones_expira (expira),
  CONSTRAINT fk_sesiones_usuario FOREIGN KEY (id_usuario) REFERENCES usuarios (id_usuario)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- MODELO comercial (p. ej. Excavadora IoT). Distinto de la UNIDAD física.
CREATE TABLE IF NOT EXISTS modelos (
  id_modelo    INT          NOT NULL AUTO_INCREMENT,
  nombre       VARCHAR(80)  NOT NULL,
  descripcion  VARCHAR(255) NULL,
  imagen_url   VARCHAR(255) NULL,
  publico      TINYINT(1)   NOT NULL DEFAULT 1,
  activo       TINYINT(1)   NOT NULL DEFAULT 1,
  fecha_alta   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id_modelo),
  UNIQUE KEY uq_modelos_nombre (nombre)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Capacidades reales del hardware de cada modelo (qué comandos tiene y cuáles puede usar un Invitado)
CREATE TABLE IF NOT EXISTS modelo_capacidades (
  id_modelo        INT          NOT NULL,
  nombre_comando   VARCHAR(60)  NOT NULL,
  codigo           INT          NOT NULL,
  descripcion      VARCHAR(255) NULL,
  apto_invitado    TINYINT(1)   NOT NULL DEFAULT 0,
  duracion_max_ms  INT          NOT NULL DEFAULT 5000,
  PRIMARY KEY (id_modelo, nombre_comando),
  UNIQUE KEY uq_capacidad_codigo (id_modelo, codigo),
  CONSTRAINT fk_capacidades_modelo FOREIGN KEY (id_modelo) REFERENCES modelos (id_modelo),
  CONSTRAINT ck_capacidad_duracion CHECK (duracion_max_ms BETWEEN 100 AND 60000)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- UNIDAD física: 1:1 con vehiculos (el id_vehiculo de CONTROL/MONITOREO no cambia).
-- numero_serie es el identificador comercial único; nunca se mezcla con id_modelo.
CREATE TABLE IF NOT EXISTS unidades (
  id_vehiculo       {TIPO_ID_VEHICULO} NOT NULL,
  id_modelo         INT          NOT NULL,
  numero_serie      VARCHAR(40)  NOT NULL,
  estado_comercial  ENUM('DISPONIBLE','VENDIDA','EXHIBICION','INACTIVA') NOT NULL DEFAULT 'DISPONIBLE',
  id_propietario    INT          NULL,
  soporte_hasta     DATETIME     NULL,
  fecha_alta        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id_vehiculo),
  UNIQUE KEY uq_unidades_serie (numero_serie),
  KEY ix_unidades_propietario (id_propietario),
  KEY ix_unidades_estado (estado_comercial),
  CONSTRAINT fk_unidades_vehiculo FOREIGN KEY (id_vehiculo) REFERENCES vehiculos (id_vehiculo),
  CONSTRAINT fk_unidades_modelo FOREIGN KEY (id_modelo) REFERENCES modelos (id_modelo),
  CONSTRAINT fk_unidades_propietario FOREIGN KEY (id_propietario) REFERENCES usuarios (id_usuario)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Historial de propiedad: al reasignar se cierra la fila anterior (fin) y se abre otra.
CREATE TABLE IF NOT EXISTS asignaciones (
  id_asignacion  INT        NOT NULL AUTO_INCREMENT,
  id_vehiculo    {TIPO_ID_VEHICULO} NOT NULL,
  id_usuario     INT        NOT NULL,
  id_admin       INT        NULL,
  inicio         DATETIME   NOT NULL DEFAULT CURRENT_TIMESTAMP,
  fin            DATETIME   NULL,
  PRIMARY KEY (id_asignacion),
  KEY ix_asignaciones_vehiculo (id_vehiculo, fin),
  KEY ix_asignaciones_usuario (id_usuario),
  CONSTRAINT fk_asignaciones_vehiculo FOREIGN KEY (id_vehiculo) REFERENCES vehiculos (id_vehiculo),
  CONSTRAINT fk_asignaciones_usuario FOREIGN KEY (id_usuario) REFERENCES usuarios (id_usuario),
  CONSTRAINT fk_asignaciones_admin FOREIGN KEY (id_admin) REFERENCES usuarios (id_usuario)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Dueño/tipo de cada DEMO (1:1 con demos). CASCADE porque sp_eliminar_demo borra la DEMO.
CREATE TABLE IF NOT EXISTS demo_propiedad (
  id_demo         {TIPO_ID_DEMO} NOT NULL,
  tipo            ENUM('FABRICA','PRIVADA') NOT NULL DEFAULT 'FABRICA',
  id_propietario  INT  NULL,
  PRIMARY KEY (id_demo),
  KEY ix_demo_propietario (id_propietario),
  CONSTRAINT fk_demo_propiedad_demo FOREIGN KEY (id_demo) REFERENCES demos (id_demo) ON DELETE CASCADE,
  CONSTRAINT fk_demo_propiedad_usuario FOREIGN KEY (id_propietario) REFERENCES usuarios (id_usuario)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Reserva exclusiva de una unidad de exhibición para una sesión de Invitado
CREATE TABLE IF NOT EXISTS reservas_invitado (
  id_reserva   INT        NOT NULL AUTO_INCREMENT,
  id_vehiculo  {TIPO_ID_VEHICULO} NOT NULL,
  id_sesion    INT        NOT NULL,
  inicio       DATETIME   NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expira       DATETIME   NOT NULL,
  fin          DATETIME   NULL,
  motivo_fin   VARCHAR(30) NULL,
  PRIMARY KEY (id_reserva),
  KEY ix_reservas_vehiculo (id_vehiculo, fin),
  KEY ix_reservas_sesion (id_sesion),
  CONSTRAINT fk_reservas_vehiculo FOREIGN KEY (id_vehiculo) REFERENCES vehiculos (id_vehiculo),
  CONSTRAINT fk_reservas_sesion FOREIGN KEY (id_sesion) REFERENCES sesiones (id_sesion)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Bitácora de acciones sensibles (sin contraseñas ni tokens)
CREATE TABLE IF NOT EXISTS auditoria (
  id_auditoria  BIGINT       NOT NULL AUTO_INCREMENT,
  fecha         DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  id_actor      INT          NULL,
  rol           VARCHAR(10)  NOT NULL,
  accion        VARCHAR(40)  NOT NULL,
  recurso       VARCHAR(60)  NULL,
  resultado     VARCHAR(12)  NOT NULL,
  detalle       VARCHAR(255) NULL,
  PRIMARY KEY (id_auditoria),
  KEY ix_auditoria_fecha (fecha),
  KEY ix_auditoria_accion (accion),
  KEY ix_auditoria_actor (id_actor)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
