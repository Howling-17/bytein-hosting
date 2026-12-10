# Arquitectura de ByteIN Hosting 2.0

Documento técnico de referencia para ByteIN Hosting 2.0: el servicio de alojamiento de bots y servidores Node.js y Python, basado en Pterodactyl Panel y Wings.

## 1. Visión general

ByteIN Hosting separa el **negocio** (planes, contratos, pagos, soporte) del **plano de ejecución** (servidores que corren los bots).

```
           Cliente (navegador)
                  │
                  ▼
   ┌──────────────────────────────┐        ┌─────────────────────────┐
   │ Portal comercial (FastAPI)   │ HTTP   │ Panel Pterodactyl       │
   │ 127.0.0.1:8090               │ ─────► │ (Laravel) 127.0.0.1:8081│
   │ · cuentas, planes, contratos │ Appl.  └────────────┬────────────┘
   │ · pagos y comprobantes       │ + Client API        │ API remota
   │ · tickets y auditoría        │                     ▼
   └───────┬───────────────┬──────┘          ┌─────────────────────────┐
           ▼               ▼                 │ Nodo Linux + Wings      │
   ┌──────────────┐ ┌──────────────┐        │ · contenedores Docker   │
   │ PostgreSQL   │ │ Disco de     │        │   (Node 22, Python 3.12)│
   │ (portal)     │ │ comprobantes │        └─────────────────────────┘
   └──────────────┘ └──────────────┘
           Panel: MariaDB + Redis (base y caché independientes)
```

Principio clave: **el portal es la única puerta comercial**. Los clientes no reciben credenciales del Panel; el portal llama al Panel con claves que nunca salen del backend.

## 2. Componentes

| Componente | Tecnología | Ruta | Responsabilidad |
|---|---|---|---|
| Portal comercial | Python, FastAPI, SQLAlchemy, PostgreSQL 16 | `portal/` | Cuentas verificadas, roles, planes, contratos, pagos, recibos, servicios, soporte, auditoría |
| Panel de servidores | Pterodactyl Panel v1.15.1 (PHP/Laravel), MariaDB, Redis | `panel/` | Gestión de servidores, usuarios y nodos; API de aplicación y de cliente |
| Daemon de nodo | Pterodactyl Wings v1.13.3 (Go) | `wings/` | Ejecuta los contenedores en el nodo Linux |
| Eggs | JSON de Pterodactyl | `eggs/` | Definen cómo se instala y arranca un bot Node.js o Python |
| Imágenes runtime | Dockerfiles | `yolks/` | Imágenes `bytein/yolks:nodejs_22` y `bytein/yolks:python_3.12` |
| Operación | Documentos | `ops/` | Instalación de nodos, pruebas de aceptación, copias de seguridad, actualizaciones |
| Correo de desarrollo | Mailpit | compose | Captura de correos en local; `:8026` |

## 3. Orden de dependencias

Un servicio se crea siguiendo esta secuencia:

1. **Contrato activo.** El cliente solicita un plan; el portal congela precio y plazas en un contrato. La aprobación del pago es manual.
2. **Creación del servicio.** El cliente crea un servicio dentro de las plazas activas.
3. **Aprovisionamiento.** El portal crea (o reutiliza) el usuario en el Panel con el correo del cliente y el servidor con el Egg y los recursos del contrato.
4. **Ejecución.** Wings instala y arranca el contenedor en el nodo.
5. **Gestión.** El portal usa la Client API para energía, consola, archivos, variables y backups.

La aprobación de un contrato **no crea servidores por sí sola**: el cliente los crea desde el portal.

## 4. Modelo de datos del portal

Entidades principales (definidas en `portal/app/models.py`):

- **Usuario:** rol (cliente, soporte, administrador, etc.), estado de activación y verificación de correo.
- **Plan:** plazas, RAM, disco, backups, precio y duración.
- **Contrato:** copia congelada del plan al momento de solicitarlo, con inicio, vencimiento y estado de pago.
- **Comprobante de pago:** archivo PDF, PNG o JPEG subido por el cliente y revisado por administración.
- **Servicio:** servidor en el Panel asociado a un contrato y a una plaza.
- **Ticket de soporte:** hilo de mensajes con estado y asignación.
- **Auditoría:** registro de acciones administrativas.

Los contratos son independientes: una compra nueva no modifica el vencimiento de las anteriores.

## 5. Flujos de seguridad entre componentes

| Flujo | Mecanismo | Nota |
|---|---|---|
| Navegador → Portal | Sesión con cookie | `BYTEIN_COOKIE_SECURE=true` en producción |
| Portal → Panel (aprovisionamiento) | Application API key | Solo en el backend; variable `BYTEIN_PTERODACTYL_APPLICATION_API_KEY` |
| Portal → Panel (herramientas de servicio) | Client API key | Solo en el backend; variable `BYTEIN_PTERODACTYL_CLIENT_API_KEY` |
| Cliente → servicio | Autorización por propietario en el portal | Cada ruta de servicio valida que el servicio pertenezca al usuario |
| Panel → Wings | Token del nodo | Gestionado por el Panel |

## 6. Topología de red

- Servicios locales publicados solo en `127.0.0.1`: portal `8090`, Panel `8081`, Mailpit `8026`.
- Red interna de Docker entre el portal y el Panel (`http://panel`).
- Wings se instala en un **host Linux separado**. En Windows con Docker Desktop sirve para explorar el Panel, pero las pruebas de límites y arranque de bots deben hacerse en Linux.
- Para producción: proxy inverso con TLS delante del portal y del Panel; puertos de Wings y allocaciones según `ops/README.md`.

## 7. Almacenamiento

| Dato | Ubicación | Respaldo |
|---|---|---|
| Base de datos del portal | Volumen `portal_database` | Pendiente de procedimiento automatizado |
| Base de datos del Panel | Volumen `pterodactyl_database` | Pendiente |
| Comprobantes de pago | `BYTEIN_PORTAL_HOST_DATA_PATH` (bind mount) | Pendiente |
| Archivos de servidores | Nodo Linux, datos de Wings | Pendiente |

Las dos bases de datos son independientes a propósito: las credenciales del portal no sirven para entrar al Panel.

## 8. Decisiones de diseño

- **Portal propio + Panel de terceros.** Se reutiliza Pterodactyl para la ejecución, que ya está probado, y se mantiene la lógica comercial fuera del Panel.
- **Versiones fijadas.** Panel y Wings están en versiones concretas; las actualizaciones se prueban antes en staging (ver `ops/README.md`, sección 8).
- **Sin pasarela de pago.** Los pagos se confirman manualmente desde el portal. La automatización queda pendiente de definir proveedor, comisiones y requisitos fiscales.

## 9. Pendientes técnicos

Ver `ROADMAP.md`. Los puntos críticos antes de abrir a clientes son:

1. Probar la carga y arranque de un bot Node.js y uno Python en un nodo Linux real.
2. Verificar que RAM, CPU, disco y plazas se aplican realmente en Wings.
3. Probar autorización negativa entre dos clientes en todas las rutas de servicios.
4. Configurar TLS, cookies seguras y proxy inverso.
5. Definir y probar copias de seguridad y restauración de ambas bases de datos.
