# Operación de ByteIN Hosting 2.1.0

Esta guía describe el despliegue autónomo del Panel y un nodo Wings. No requiere servicios del ByteIN Panel.

## 1. Panel local

Desde la raíz del proyecto:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up -d --build
docker compose exec panel php artisan p:user:make
docker compose ps
```

El portal comercial se publica solo en `127.0.0.1:8090`, el Panel en `127.0.0.1:8081` y Mailpit en `127.0.0.1:8026`. El primer administrador del portal se crea con `BYTEIN_BOOTSTRAP_ADMIN_EMAIL` y `BYTEIN_BOOTSTRAP_ADMIN_PASSWORD` durante su primer arranque. Cambiar esos valores después no cambia la contraseña de una cuenta ya creada. Los registros requieren verificación de correo; recuperación y reenvío usan SMTP. En desarrollo, abre `http://localhost:8026`, localiza el mensaje para tu correo y pulsa el enlace de verificación. Mailpit captura mensajes y no los reenvía a Internet. Las bases de datos del portal y de Pterodactyl son independientes.

Los comprobantes aceptan PDF, PNG o JPEG de hasta 5 MiB y se guardan bajo `BYTEIN_PORTAL_HOST_DATA_PATH`; el recibo descargable es una confirmación HTML del pago registrado, no una factura fiscal. La autenticación usa contraseñas Argon2, sesiones HTTP-only de 12 horas, verificación de correo y bloqueo temporal tras 8 contraseñas fallidas. Mantén las solicitudes autenticadas detrás de TLS en cualquier despliegue público. Configura `BYTEIN_COOKIE_SECURE=true` en el `.env` de producción para que el navegador solo envíe la cookie de sesión por HTTPS; conserva `false` únicamente para desarrollo local por HTTP. Compose y la aplicación usan `true` como valor predeterminado. La aplicación valida el origen completo de todas las solicitudes mutables (incluido el inicio de sesión): esquema y host deben coincidir, y se rechazan `Origin`/`Referer` ausentes. Si hay un proxy inverso TLS, debe sobrescribir `Host` y `X-Forwarded-Proto` con los valores públicos reales.

## Almacenamiento en otro disco

### Portal en Windows/Docker Desktop

Los comprobantes del portal se guardan en la ruta del host indicada por `BYTEIN_PORTAL_HOST_DATA_PATH`. Para colocarlos en el segundo disco, define en `.env` una ruta absoluta de esa unidad, por ejemplo:

```dotenv
BYTEIN_PORTAL_HOST_DATA_PATH=E:/ByteIN Hosting Data/portal-data
```

Usa la letra y ruta reales de tu equipo y recrea el servicio con `docker compose up -d --force-recreate portal`. Docker monta esa carpeta como `/data` dentro del portal. Si ya hay comprobantes, detén el portal y copia primero el contenido de `portal-data/` a la nueva ubicación; no cambies el origen antes de copiarlo.

MariaDB y PostgreSQL viven en volúmenes nombrados dentro del disco virtual de Docker Desktop. Para trasladar el conjunto de esos volúmenes al segundo disco, cambia **Disk image location** desde Docker Desktop Settings → Resources → Advanced y deja que Docker Desktop realice la migración. No muevas ni borres manualmente el VHDX y no ejecutes `docker compose down -v` para liberar espacio.

### Datos de Wings en Linux

En el host Linux del nodo, monta el disco secundario de forma persistente (por UUID en `/etc/fstab`) antes de arrancar Wings. Por ejemplo, monta ext4 en `/mnt/bytein-hosting` y, en `/etc/pterodactyl/config.yml`, configura las rutas de Wings:

```yaml
system:
  data: /mnt/bytein-hosting/volumes
  archive_directory: /mnt/bytein-hosting/archives
  backup_directory: /mnt/bytein-hosting/backups
```

Conserva el resto de la configuración que generó el Panel. Crea las carpetas y verifica que el disco esté montado antes de iniciar Wings; nunca montes un disco vacío encima de directorios que ya contienen servidores sin haber migrado los datos.

## 2. Nest y Eggs de bots

1. Inicia sesión como administrador y crea un Nest llamado `ByteIN Bots`.
2. Importa `eggs/nodejs/bytein-nodejs.json` y `eggs/python/bytein-python.json` en ese Nest.
3. Comprueba que las imágenes de cada Egg sean `bytein/yolks:nodejs_22` y `bytein/yolks:python_3.12`.
4. Mantén los Eggs en un entorno de prueba mientras completas el registro del nodo; no publiques una oferta de cliente antes de validar el arranque y los límites.

## 3. Habilitar el aprovisionamiento del portal

El portal puede administrar los contratos sin conexión a Pterodactyl. Para que los clientes creen servicios desde contratos activos:

1. Crea en el Panel una Application API key con permisos mínimos de lectura/escritura para usuarios y servidores, y lectura de Eggs.
2. Obtén el ID de la Location, el Nest y los Eggs Node.js/Python desde la administración del Panel.
3. Configura en `.env`:

   ```dotenv
   BYTEIN_PTERODACTYL_APPLICATION_API_KEY=ptla_...
   BYTEIN_PTERODACTYL_INTERNAL_URL=http://panel
   BYTEIN_PTERODACTYL_PUBLIC_URL=http://localhost:8081
   BYTEIN_PTERODACTYL_LOCATION_ID=1
   BYTEIN_PTERODACTYL_NEST_ID=1
   BYTEIN_PTERODACTYL_NODEJS_EGG_ID=1
   BYTEIN_PTERODACTYL_PYTHON_EGG_ID=2
   ```

   Sustituye los IDs por los de tu Panel. `INTERNAL_URL` es la dirección del servicio Panel dentro del Compose; `PUBLIC_URL` es la dirección a la que navegará el usuario. La API key solo se entrega al contenedor `portal`.
4. Reconstruye el portal: `docker compose up -d --build portal`. La sección de creación de servicios se habilita cuando API key e IDs están configurados.

Al crear el primer servicio de un cliente, el portal crea su cuenta Pterodactyl con contraseña aleatoria y aprovisiona el servidor con los límites del contrato (RAM, disco, backups y CPU por servicio) y un `external_id` idempotente. El porcentaje de CPU se configura en cada plan comercial y queda copiado en el contrato al solicitarlo. El cliente establece la contraseña de Pterodactyl mediante el correo de restablecimiento; en desarrollo, comprueba Mailpit. Suspender, cancelar o vencer el contrato suspende los servidores asociados; reactivar el contrato los reactiva.

### Administración de servicios desde el portal

Para habilitar las acciones integradas (energía, recursos, archivos, variables de inicio y backups), crea una Client API key desde una cuenta administradora Pterodactyl y configúrala en `.env` como `BYTEIN_PTERODACTYL_CLIENT_API_KEY`. La clave solo se inyecta en el backend del portal; nunca se entrega al navegador. Mantén `.env` fuera del repositorio y limita el acceso al host/servicio del portal, ya que la clave administrativa tiene acceso amplio al Panel. El portal comprueba que el servicio solicitado pertenece al cliente autenticado antes de reenviar una acción. Luego aplica `docker compose up -d --build portal`; sin esta variable, la interfaz integrada permanece oculta y el enlace al Panel sigue disponible.

La carga acepta hasta 20 archivos por operación y limita cada archivo a `BYTEIN_PORTAL_FILE_UPLOAD_MAX_BYTES` (100 MiB por defecto). Wings aplica además su propio límite de carga. El portal transmite cada archivo al endpoint firmado de Wings sin enviarle la Client API key. Para subir un bot completo, el cliente puede cargar un ZIP y aceptar extraerlo en el slot; después configura las variables y el comando de arranque que requiera el runtime/Egg.

## 4. Preparar el nodo Linux

Wings no se ejecuta en Windows. Usa un host Linux compatible con Docker; la documentación oficial lista Ubuntu 22.04/24.04, Debian 11–13 y RHEL/Rocky/AlmaLinux 8–9. Verifica que el proveedor permita Docker (KVM recomendado) y que el kernel soporte sus límites.

En el host Linux:

1. Instala Docker Engine desde la documentación oficial y habilítalo al arrancar:

   ```bash
   sudo systemctl enable --now docker
   docker info
   ```

2. Copia el directorio `yolks/` de este proyecto al host del nodo y construye las dos imágenes **en el Docker Engine que usará Wings**:

   ```bash
   docker build -t bytein/yolks:nodejs_22 -f yolks/nodejs-22/Dockerfile yolks
   docker build -t bytein/yolks:python_3.12 -f yolks/python-3.12/Dockerfile yolks
   docker image inspect bytein/yolks:nodejs_22 bytein/yolks:python_3.12
   ```

   Si se usa un registro de imágenes en producción, publícalas en ese registro y actualiza la imagen de los Eggs para que el nodo pueda descargarlas.

3. En el Panel, crea una Location y un Node. Usa el FQDN del nodo, activa TLS cuando el Panel use HTTPS, define los puertos del daemon y SFTP y crea allocaciones con la IP alcanzable por los clientes. **No uses `127.0.0.1` para las allocaciones.**
4. En la pestaña de configuración del Node, copia el `config.yml` generado por el Panel y colócalo en `/etc/pterodactyl/config.yml` en el nodo.
5. Configura firewall y NAT para permitir el puerto de daemon, el de SFTP y únicamente el rango TCP/UDP de allocaciones que vayas a asignar. Los puertos exactos dependen de la configuración del Node y de los servicios ofrecidos.

## 5. Instalar y arrancar Wings

Consulta las instrucciones oficiales vigentes antes de actualizar la versión fijada de este proyecto:

- [Instalación de Wings](https://docs.pterodactyl.io/wings/installing)
- [Instalación del Panel](https://docs.pterodactyl.io/panel/getting-started)
- [Release fijado de Wings](https://github.com/pterodactyl/wings/releases/tag/v1.13.3)

La secuencia oficial es: crear `/etc/pterodactyl`, instalar el binario Wings, generar/copiar la configuración desde el Panel, probar `sudo wings --debug` y, cuando no haya errores, instalar el servicio systemd indicado en la documentación oficial. Guarda el `config.yml` como secreto: contiene credenciales del nodo. No lo subas al repositorio ni lo compartas en logs.

En el Panel, confirma que el Node aparezca conectado antes de crear servidores. Si no conecta, revisa el FQDN/TLS, el reloj del sistema, el firewall, el `config.yml` y `journalctl -u wings`.

## 6. Prueba de aceptación

En un entorno de prueba, crea manualmente un servidor de cada Egg y comprueba:

- asignación de Location, Egg y allocation;
- descarga de la imagen y ejecución de la instalación;
- carga de un proyecto de prueba, consola, start/stop/restart;
- límites de RAM, disco y CPU observables desde el nodo;
- SFTP, logs, backup y eliminación del servidor;
- reinicio de Wings y del host sin perder datos del servidor.

No uses bots reales ni datos de clientes hasta completar estas verificaciones. El portal ya puede provisionar desde contratos activos cuando Application API, Eggs, Location y Wings estén configurados.

## 7. Dominio, TLS y copias de seguridad

El Compose de desarrollo solo publica el Panel y el portal en loopback. Para un despliegue público, configura dominios HTTPS y un proxy inverso con TLS hacia `127.0.0.1:8081` y `127.0.0.1:8090`; define `PTERODACTYL_APP_URL`, `BYTEIN_PORTAL_BASE_URL` y activa `BYTEIN_COOKIE_SECURE=true` en `.env`.

El Portal y el Panel Pterodactyl usan SMTP por separado. Reemplaza Mailpit por el servidor SMTP del proveedor; no pegues contraseñas reales en el repositorio:

```dotenv
BYTEIN_SMTP_HOST=smtp.proveedor.example
BYTEIN_SMTP_PORT=587
BYTEIN_SMTP_FROM=no-reply@tu-dominio.example
BYTEIN_SMTP_USERNAME=usuario-smtp
BYTEIN_SMTP_PASSWORD=secreto-smtp
BYTEIN_SMTP_STARTTLS=true

PTERODACTYL_SMTP_HOST=smtp.proveedor.example
PTERODACTYL_SMTP_PORT=587
PTERODACTYL_SMTP_USERNAME=usuario-smtp
PTERODACTYL_SMTP_PASSWORD=secreto-smtp
PTERODACTYL_SMTP_ENCRYPTION=tls
```

Usa la dirección del remitente autorizada por tu proveedor y configura SPF/DKIM para el dominio. Recrea los servicios para aplicar cambios: `docker compose up -d --force-recreate portal panel`. Para probar el flujo local, deja el host `mailpit` y revisa su interfaz en `http://localhost:8026`.

### Gmail

Para Gmail usa `smtp.gmail.com`, puerto `587` y STARTTLS. Activa primero la verificación en dos pasos y genera una contraseña de aplicación desde [Google App Passwords](https://myaccount.google.com/apppasswords); no uses la contraseña normal de la cuenta. Coloca el correo y esa contraseña de aplicación en las variables SMTP de `.env` indicadas arriba. El remitente debe ser esa misma cuenta Gmail o un alias autorizado. Si Google no muestra App Passwords, la política de la cuenta puede no permitirlo.

### Usar Mailpit como intermediario

Mailpit puede seguir capturando los mensajes y, opcionalmente, reenviarlos usando otro servidor SMTP:

- **Copia de desarrollo a un único buzón:** define `MAILPIT_FORWARD_TO`, `MAILPIT_FORWARD_HOST`, `MAILPIT_FORWARD_USERNAME` y `MAILPIT_FORWARD_PASSWORD`. `MAILPIT_FORWARD_TO=byteinrd@gmail.com` enviaría copias de todos los correos a esa bandeja. Úsalo solo para pruebas internas: también recibirías enlaces de verificación y recuperación de otros destinatarios.
- **Entrega real al destinatario original:** define `MAILPIT_RELAY_HOST`, `MAILPIT_RELAY_USERNAME`, `MAILPIT_RELAY_PASSWORD`, `MAILPIT_RELAY_OVERRIDE_FROM` con un remitente validado y `MAILPIT_SMTP_RELAY_ALL=true`. Mailpit conserva el mensaje local y lo retransmite al destinatario original.

Ambos modos requieren credenciales de un SMTP externo. Si Gmail no permite App Passwords, puedes usar el SMTP de Brevo como relay; configura los valores SMTP de Brevo en las variables `MAILPIT_RELAY_*`. No habilites `FORWARD_TO` en producción para todo el correo, porque copiaría a una sola bandeja mensajes privados de clientes. Tras editar `.env`, aplica la configuración con `docker compose up -d --force-recreate mailpit portal panel`.

Define y prueba un plan de copias que incluya:

- dump coherente de MariaDB;
- dump de PostgreSQL del portal comercial;
- volúmenes del Panel, incluyendo su clave de cifrado y configuración;
- el directorio configurado por `BYTEIN_PORTAL_HOST_DATA_PATH` con los comprobantes;
- la ruta de montaje del segundo disco y sus opciones de `/etc/fstab`;
- `/etc/pterodactyl/config.yml` de cada nodo, guardado cifrado;
- datos de servidores, backups y configuración de Wings en cada nodo.

Mantén las copias fuera del host que las origina y realiza una restauración de ensayo. No uses `docker compose down -v` para tareas rutinarias: elimina los volúmenes de datos.

En un host Linux, puedes exportar la base de datos a un archivo local con:

```bash
mkdir -p backups
docker compose exec -T database sh -lc 'mariadb-dump -u"$MARIADB_USER" -p"$MARIADB_PASSWORD" "$MARIADB_DATABASE"' > backups/panel.sql
```

Para una restauración de ensayo sobre un entorno aislado, detén el Panel e importa el dump:

```bash
docker compose stop panel
docker compose exec -T database sh -lc 'mariadb -u"$MARIADB_USER" -p"$MARIADB_PASSWORD" "$MARIADB_DATABASE"' < backups/panel.sql
docker compose start panel
```

El portal comercial tiene su propia copia lógica de PostgreSQL:

```bash
docker compose exec -T portal-database sh -lc 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > backups/portal.sql
```

Restaura ese dump en un entorno aislado con el portal detenido:

```bash
docker compose stop portal
docker compose exec -T portal-database sh -lc 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backups/portal.sql
docker compose start portal
```

Los dumps por sí solos no incluyen los volúmenes ni los datos de los nodos. Guarda también los volúmenes `bytein-hosting_pterodactyl_var`, `bytein-hosting_pterodactyl_nginx`, `bytein-hosting_pterodactyl_certs` y `bytein-hosting_pterodactyl_logs`, además del directorio de comprobantes, `/etc/pterodactyl/` y los datos de servidores/backups de cada nodo. Mantén las copias cifradas fuera del repositorio.

## 8. Actualizaciones

Antes de actualizar Panel, Wings, Eggs o imágenes runtime, revisa los cambios upstream y compatibilidad entre versiones. Haz primero una copia de seguridad, prueba en un entorno de staging y conserva el `APP_KEY` del Panel. No actualices usando `latest` en producción sin fijar y validar la versión.

El portal conserva una versión de esquema en `portal_schema_versions`. Las nuevas versiones que cambien tablas o columnas deben añadir una migración hacia delante en `portal/app/migrations.py`; no modifiques datos de producción con `create_all` ni borres el volumen para “reiniciar” el esquema.

## Secretos

No guardar `.env`, claves API, credenciales SMTP, `APP_KEY` ni `config.yml` dentro del repositorio. `.env.example` contiene valores locales de desarrollo, no credenciales válidas para producción.
