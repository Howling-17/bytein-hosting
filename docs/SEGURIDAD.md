# Seguridad y checklist de producción

Este documento resume los controles de seguridad de ByteIN Hosting 2.0 y lo que debe cumplirse antes de aceptar tráfico público. No contiene secretos; los valores reales van solo en el `.env` local o en el gestor de secretos del despliegue.

## 1. Controles existentes

- Los servicios locales se publican solo en `127.0.0.1`.
- Las claves de la API de Pterodactyl (`BYTEIN_PTERODACTYL_APPLICATION_API_KEY` y `BYTEIN_PTERODACTYL_CLIENT_API_KEY`) se usan únicamente en el backend y nunca llegan al navegador.
- Cada ruta de servicios comprueba que el servicio pertenezca al usuario autenticado.
- Las cuentas del portal y del Panel son independientes.
- Los comprobantes se guardan fuera de la base de datos, en una carpeta con ruta configurable.
- El `.env` está en `.gitignore`; solo se comparte `.env.example`.
- Las versiones de Panel y Wings están fijadas.

## 2. Hallazgos abiertos

| Prioridad | Hallazgo | Acción recomendada |
|---|---|---|
| Alta | Los valores por defecto de `docker-compose.yml` (contraseñas de base de datos, de administrador y de SMTP) son de desarrollo. | Sustituirlos en el `.env` de producción por valores generados. |
| Alta | El repositorio no tiene commits todavía (`master` sin historial). | Crear un commit base tras revisar que el `.env` no esté incluido. |
| Alta | La clave de la Client API se configuró durante el desarrollo. | Rotarla antes de producción y limitar sus permisos. |
| Media | No hay copias de seguridad automáticas de las bases de datos ni de los comprobantes. | Definir política, programar copias y probar una restauración. |
| Media | El portal sirve la sesión con `BYTEIN_COOKIE_SECURE=false` por defecto. | Activar `true` detrás de HTTPS. |
| Media | Sin límites de tasa (rate limiting) documentados para login y registro. | Añadir límites en el proxy inverso o en la aplicación. |
| Baja | Retención de auditoría y comprobantes sin definir. | Documentar la política de retención. |

## 3. Checklist antes de producción

### Secretos
- [ ] Todas las contraseñas de `.env` son únicas y generadas (base de datos del portal, base de datos del Panel, administrador, SMTP).
- [ ] Las claves de la API de Pterodactyl son nuevas y no se usaron en pruebas públicas.
- [ ] El `.env` no está en el control de versiones (`git ls-files` no debe listarlo).

### Acceso y sesiones
- [ ] `BYTEIN_COOKIE_SECURE=true` y HTTPS en el portal y en el Panel.
- [ ] Proxy inverso con TLS delante de `8090` y `8081`; ningún puerto de administración expuesto a Internet.
- [ ] Verificación de correo funcionando con SMTP real (no Mailpit).

### Aislamiento entre clientes
- [ ] Prueba negativa: un cliente no puede leer ni modificar servicios, archivos, consola ni backups de otro.
- [ ] Un cliente no puede acceder al Panel directamente con las credenciales del portal.

### Datos y recuperación
- [ ] Copia de seguridad programada de `portal_database` y `pterodactyl_database`.
- [ ] Copia de seguridad de los comprobantes y de los datos de Wings.
- [ ] Restauración de prueba documentada y ejecutada en un entorno separado.

### Nodo y red
- [ ] Wings en un host Linux dedicado con firewall que solo abra los puertos necesarios.
- [ ] Certificados y DNS definidos para el panel y el portal.
- [ ] Límites de CPU, RAM y disco verificados desde el nodo, no solo desde la interfaz.

## 4. Respuesta ante incidentes

1. Revocar la clave afectada en el Panel y generar una nueva.
2. Cambiar la contraseña del usuario afectado y cerrar sus sesiones.
3. Revisar la auditoría del portal (`/api/admin/audit`) y los registros del Panel.
4. Documentar el incidente y las acciones tomadas.

## 5. Referencias

- Operación y procedimientos: [`ops/README.md`](../ops/README.md)
- Arquitectura: [`ARQUITECTURA.md`](ARQUITECTURA.md)
- Plan de trabajo: [`ROADMAP.md`](../ROADMAP.md)
