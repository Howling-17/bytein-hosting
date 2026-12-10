# ByteIN Hosting 2.1.0

Segunda versión de ByteIN Hosting, basada en Pterodactyl/Wings. Tiene su propio repositorio, Compose, configuración y datos; no depende en ejecución de ByteIN Hosting 1.0.

## Versionado y cambios

La versión actual está en `VERSION`. El historial de cambios de cada versión se mantiene en [`CHANGELOG.md`](CHANGELOG.md). La versión 2.1.0 está integrada en `main`. Consulta `CHANGELOG.md` para ver los cambios y las validaciones antes de desplegarla.

## Componentes

- Panel upstream de Pterodactyl `v1.15.1`, personalizado con marca ByteIN.
- Wings `v1.13.3` como daemon de nodos; se instala en un host Linux separado.
- Eggs ByteIN para Node.js 22 y Python 3.12 e imágenes runtime propias.
- MariaDB, Redis y Mailpit para el entorno local.
- Portal propio con cuentas verificadas, planes editables, contratos, pagos/comprobantes, recibos, gestión de clientes/equipo y tickets de soporte.

Revisar las notas de upstream antes de actualizar estas versiones. El portal comercial y el Panel Pterodactyl tienen bases de datos y sesiones independientes; las credenciales del portal no sirven para entrar al Panel de servidores. Cuando el aprovisionamiento está configurado, crear un servicio crea también la cuenta Pterodactyl correspondiente usando el correo del cliente.

## Desarrollo local

Desde la raíz de este proyecto:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up -d --build
docker compose exec panel php artisan p:user:make
```

El comando `p:user:make` crea el administrador de Pterodactyl de forma interactiva. El portal comercial queda en `http://localhost:8090`, el Panel de servidores en `http://localhost:8081` y Mailpit en `http://localhost:8026`. El primer usuario administrador del portal se crea con `BYTEIN_BOOTSTRAP_ADMIN_EMAIL` y `BYTEIN_BOOTSTRAP_ADMIN_PASSWORD` de `.env`. Las bases de datos tienen volúmenes separados; los comprobantes se guardan bajo `BYTEIN_PORTAL_HOST_DATA_PATH`.

El archivo `.env.example` contiene valores solo para desarrollo local. Cambia las contraseñas y define la URL pública, correo y TLS antes de cualquier despliegue accesible desde Internet.

Para guardar los comprobantes subidos en otro disco, configura `BYTEIN_PORTAL_HOST_DATA_PATH` en `.env` con una ruta absoluta del host, por ejemplo `E:/ByteIN Hosting Data/portal-data`, y vuelve a crear el servicio `portal`. La carpeta `portal-data/` local se ignora en Git. Los volúmenes de bases de datos de Docker Desktop están dentro de su disco virtual; consulta [`ops/README.md`](ops/README.md#almacenamiento-en-otro-disco) para mover ese disco y configurar el nodo Linux.

## Flujo comercial disponible

1. La administración crea y publica planes con plazas, RAM, disco, CPU por servicio, backups, precio y duración.
2. El cliente crea una cuenta, verifica su correo desde el enlace enviado y solicita un plan; el portal congela los detalles y el total del ciclo en un contrato independiente.
3. La solicitud queda pendiente. El cliente sube un comprobante PDF/PNG/JPEG y el equipo puede revisarlo en el portal; `BYTEIN_PAYMENT_INSTRUCTIONS` muestra cómo pagar.
4. La administración confirma el pago desde el portal; el contrato pasa a activo, obtiene fechas y queda auditado. El cliente puede descargar su recibo HTML.
5. El cliente crea servicios dentro de las plazas activas; ByteIN Hosting aprovisiona usuarios y servidores Node.js/Python en su propio Panel Pterodactyl con los recursos del contrato, incluido el límite de CPU.

La aprobación del contrato no crea servidores por sí sola: el cliente los crea desde el portal, hasta el límite de plazas. El aprovisionamiento necesita `BYTEIN_PTERODACTYL_APPLICATION_API_KEY`, `BYTEIN_PTERODACTYL_LOCATION_ID`, `BYTEIN_PTERODACTYL_NEST_ID` y los IDs de Eggs. Sin esos valores, el comercio funciona y la creación de servidores permanece deshabilitada. Las cuentas del portal y Pterodactyl son independientes; el Panel envía un correo de restablecimiento para definir la contraseña de Pterodactyl. Al eliminar un servicio se borran el servidor y sus datos en Pterodactyl y se libera la plaza del contrato. Los recibos HTML confirman el pago registrado; no son una factura fiscal.

## Opciones del portal

- **Cliente:** resumen de contratos y cupos, ofertas, solicitudes de pago, comprobantes, recibos, creación/eliminación de servicios, tickets de soporte y gestión integrada de servidores.
- **Administración:** resumen, edición de planes, contratos y pagos, revisión de comprobantes, clientes/roles/activación, servicios alojados, tickets/asignación de soporte, invitaciones de equipo y auditoría.

Cuando se configura `BYTEIN_PTERODACTYL_CLIENT_API_KEY`, el portal ofrece controles de energía y consola, estado/recursos, listado y edición de archivos, carga de proyectos (incluida extracción de ZIP), variables de inicio y creación/listado de backups. El enlace al Panel Pterodactyl sigue disponible para las funciones avanzadas. El portal comercial conserva sus propias cuentas y datos.

## Preparar los Eggs de bots

1. Inicia sesión en el Panel y crea un Nest `ByteIN Bots`.
2. Importa `eggs/nodejs/bytein-nodejs.json` y `eggs/python/bytein-python.json`.
3. En el Docker Engine del nodo, construye `bytein/yolks:nodejs_22` y `bytein/yolks:python_3.12` con los Dockerfiles de `yolks/`.
4. Instala Wings en un host Linux, registra el nodo en el Panel y configura una Location y allocaciones.
5. Prueba carga de archivos, instalación, consola, reinicios, límites, backups y eliminación antes de abrir el servicio a clientes.

Wings necesita controlar Docker en Linux. Windows con Docker Desktop/WSL2 sirve para explorar el Panel, pero la validación de los nodos y sus límites debe hacerse en Linux.

El procedimiento completo de instalación de Wings, puertos, pruebas de aceptación y operación está en [`ops/README.md`](ops/README.md).

## Estructura

- `panel/`: código upstream de Pterodactyl con la personalización de marca.
- `wings/`: código upstream de Pterodactyl Wings.
- `eggs/`: definiciones de Node.js y Python.
- `yolks/`: Dockerfiles y entrypoint de las imágenes runtime.
- `ops/`: procedimientos de operación, despliegue y recuperación.

La `BYTEIN_PTERODACTYL_APPLICATION_API_KEY` habilita la creación de cuentas y servidores; la `BYTEIN_PTERODACTYL_CLIENT_API_KEY` habilita las herramientas para administrar servicios ya aprovisionados. Ambas se configuran únicamente en el `.env` de este proyecto y nunca llegan al navegador. No existe conexión con otros proyectos.
