# Historial de cambios

Los cambios funcionales y de infraestructura se registran por versión. Las versiones publicadas se mantienen en orden cronológico inverso.

## [2.1.0] - 2026-12-10

### Seguridad
- Se valida el origen de todas las solicitudes mutables, incluido el inicio de sesión. Se comparan esquema y host de Origin/Referer con la solicitud; se rechazan orígenes ausentes o diferentes. El proxy inverso debe reenviar el Host público y X-Forwarded-Proto correcto.
- La cookie de sesión usa `Secure` por defecto; `BYTEIN_COOKIE_SECURE=false` queda reservado para desarrollo local por HTTP.

### Contratos y cobros
- Confirmar un contrato pendiente inicia su primer ciclo y registra la fecha de vencimiento.
- Reactivar un contrato suspendido conserva las fechas del ciclo pagado; no regala un nuevo período.
- Un contrato suspendido sin fecha de vencimiento o cuyo período ya venció no puede reactivarse; debe crearse un nuevo ciclo.

### Recursos y aprovisionamiento
- Se incorpora el límite de CPU por servicio en los planes comerciales.
- El límite de CPU se copia al contrato al solicitar el plan y queda congelado para respetar las condiciones contratadas.
- Pterodactyl recibe el límite de CPU específico del servicio al aprovisionarlo.
- La administración permite configurar CPU por servicio al crear o editar planes.

### Base de datos y pruebas
- La migración de esquema v4 agrega `cpu_limit_percent` a planes, contratos y servicios existentes con valor inicial de 100%.
- Se amplía la prueba de aprovisionamiento para verificar que el límite de CPU configurado llega a Pterodactyl.

### Validación automatizada
- GitHub Actions Portal CI aprobó las 28 pruebas unitarias con Python 3.12.
- Se validó la sintaxis de `portal/app/static/portal.js` con `node --check`.
- Las pruebas cubren origen, migración v4, ciclo y expiración de contratos, y aplicación del límite de CPU.

### Pendiente antes de producción
- Probar login, pagos, suspensión/reactivación y aprovisionamiento contra un Panel/Wings de pruebas.
- Validar la migración sobre una copia de la base de datos real.
- Configurar `BYTEIN_COOKIE_SECURE=true` y verificar que el proxy TLS sobrescriba `Host` y `X-Forwarded-Proto`.
