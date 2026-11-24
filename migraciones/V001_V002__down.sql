-- =====================================================================================
-- REVERSIÓN de V002 + V001 (SOLO para la copia de prueba o una emergencia autorizada).
-- Quita ÚNICAMENTE las tablas que agregó 4.3; las 6 tablas originales y los 21 SP no se tocan,
-- así CONTROL y MONITOREO (4.1/4.2) siguen funcionando igual que antes de migrar.
-- Se pierden los usuarios, asignaciones, sesiones y auditoría creados después: respaldar antes.
-- El orden respeta las llaves foráneas (hijas primero).
-- =====================================================================================
DROP TABLE IF EXISTS reservas_invitado;
DROP TABLE IF EXISTS auditoria;
DROP TABLE IF EXISTS demo_propiedad;
DROP TABLE IF EXISTS asignaciones;
DROP TABLE IF EXISTS unidades;
DROP TABLE IF EXISTS modelo_capacidades;
DROP TABLE IF EXISTS modelos;
DROP TABLE IF EXISTS sesiones;
DROP TABLE IF EXISTS usuarios;
DELETE FROM schema_migraciones WHERE version IN ('V001', 'V002');
