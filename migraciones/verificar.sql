-- Verificación de integridad después de migrar (todas deben devolver 0 en "problemas")
SELECT 'vehiculos sin unidad'               AS prueba, COUNT(*) AS problemas FROM vehiculos v LEFT JOIN unidades u ON u.id_vehiculo = v.id_vehiculo WHERE u.id_vehiculo IS NULL
UNION ALL SELECT 'demos sin propiedad',              COUNT(*) FROM demos d LEFT JOIN demo_propiedad p ON p.id_demo = d.id_demo WHERE p.id_demo IS NULL
UNION ALL SELECT 'VENDIDA sin propietario',          COUNT(*) FROM unidades WHERE estado_comercial = 'VENDIDA' AND id_propietario IS NULL
UNION ALL SELECT 'propietario en unidad no vendida', COUNT(*) FROM unidades WHERE estado_comercial <> 'VENDIDA' AND id_propietario IS NOT NULL
UNION ALL SELECT 'asignaciones abiertas duplicadas', COUNT(*) FROM (SELECT id_vehiculo FROM asignaciones WHERE fin IS NULL GROUP BY id_vehiculo HAVING COUNT(*) > 1) x
UNION ALL SELECT 'reservas activas duplicadas',      COUNT(*) FROM (SELECT id_vehiculo FROM reservas_invitado WHERE fin IS NULL GROUP BY id_vehiculo HAVING COUNT(*) > 1) x
UNION ALL SELECT 'historial huérfano',               COUNT(*) FROM historial_comandos h LEFT JOIN vehiculos v ON v.id_vehiculo = h.id_vehiculo WHERE v.id_vehiculo IS NULL;
