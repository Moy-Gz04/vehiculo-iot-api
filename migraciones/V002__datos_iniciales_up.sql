-- =====================================================================================
-- V002 · Migración CONTROLADA de datos existentes a las tablas nuevas (solo INSERT IGNORE)
-- No modifica vehiculos, comandos, estado_vehiculo, historial_comandos, demos ni demo_movimientos.
-- Re-ejecutable: INSERT IGNORE respeta las PK/UNIQUE y no duplica.
-- =====================================================================================

-- 1) Un MODELO comercial por cada valor distinto de vehiculos.modelo (texto libre de 4.1/4.2)
INSERT IGNORE INTO modelos (nombre, descripcion, publico)
SELECT DISTINCT
  CASE COALESCE(v.modelo, '') WHEN 'Modelo X' THEN 'Excavadora IoT'
                              WHEN 'Simulador' THEN 'Vehículo simulado'
                              WHEN '' THEN 'Sin modelo'
                              ELSE v.modelo END,
  CASE COALESCE(v.modelo, '') WHEN 'Modelo X' THEN 'Excavadora a escala con brazo, pala y cabina giratoria controlada por ESP32 vía Wi-Fi.'
                              WHEN 'Simulador' THEN 'Unidades virtuales creadas por el simulador de DEMO (sin hardware).'
                              ELSE 'Modelo migrado desde vehiculos.modelo' END,
  CASE COALESCE(v.modelo, '') WHEN 'Modelo X' THEN 1 ELSE 0 END
FROM vehiculos v;

-- 2) UNIDAD por cada vehículo existente (id_vehiculo intacto). Serie UNI-00001…
--    El vehículo 1 es la excavadora física (ESP32 suscrito a /ws/vehiculos/1): queda en EXHIBICIÓN.
INSERT IGNORE INTO unidades (id_vehiculo, id_modelo, numero_serie, estado_comercial)
SELECT v.id_vehiculo, m.id_modelo, CONCAT('UNI-', LPAD(v.id_vehiculo, 5, '0')),
       CASE WHEN v.activo = 0 THEN 'INACTIVA'
            WHEN v.id_vehiculo = 1 THEN 'EXHIBICION'
            ELSE 'DISPONIBLE' END
FROM vehiculos v
JOIN modelos m ON m.nombre = CASE COALESCE(v.modelo, '') WHEN 'Modelo X' THEN 'Excavadora IoT'
                                                         WHEN 'Simulador' THEN 'Vehículo simulado'
                                                         WHEN '' THEN 'Sin modelo'
                                                         ELSE v.modelo END;

-- 3) CAPACIDADES del modelo = comandos activos que ya tienen sus unidades (hardware real)
INSERT IGNORE INTO modelo_capacidades (id_modelo, nombre_comando, codigo, descripcion, apto_invitado, duracion_max_ms)
SELECT u.id_modelo, c.nombre, c.codigo, MAX(c.descripcion),
       c.nombre IN ('AVANZAR','RETROCEDER','GIRAR_IZQUIERDA','GIRAR_DERECHA','SUBIR_BRAZO','BAJAR_BRAZO',
                    'ABRIR_PALA','CERRAR_PALA','ROTAR_IZQUIERDA','ROTAR_DERECHA','DETENER','LUCES','SONIDO'),
       5000
FROM comandos c
JOIN unidades u ON u.id_vehiculo = c.id_vehiculo
WHERE c.activo = 1
GROUP BY u.id_modelo, c.nombre, c.codigo;

-- 4) Las DEMO que ya existían pasan a ser DEMO de FÁBRICA (de la empresa)
INSERT IGNORE INTO demo_propiedad (id_demo, tipo, id_propietario)
SELECT d.id_demo, 'FABRICA', NULL FROM demos d;
