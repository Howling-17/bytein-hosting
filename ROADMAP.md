# Roadmap de ByteIN Hosting 2.0

Este roadmap guía la evolución de ByteIN Hosting como servicio de alojamiento independiente. El objetivo es ofrecer un portal comercial claro y seguro, conectado a Pterodactyl/Wings para ejecutar y administrar los servidores de los clientes.

## Estado actual

- Portal propio con cuentas verificadas, roles, contratos/ciclos, planes, comprobantes, recibos, servicios, soporte y auditoría.
- Aprovisionamiento de servidores Node.js y Python mediante la Application API de Pterodactyl.
- Herramientas integradas de servicio mediante la Client API: energía, consola, recursos, archivos, carga y extracción de ZIP, variables de inicio y backups.
- La Client API key está configurada en `.env`; el portal fue recreado y la autenticación a Client API respondió HTTP 200.
- El acceso de cliente a las herramientas se limita a sus servicios; la clave privilegiada permanece en el backend.
- La carga contra un Wings real, el arranque de un bot real y las pruebas con un nodo Linux aún requieren validación práctica.

## Prioridades

- **P0 — Antes de abrir a clientes:** seguridad, funcionamiento de extremo a extremo y operación real de Wings.
- **P1 — Calidad del servicio:** experiencia de cliente, recuperación, soporte y fiabilidad.
- **P2 — Escala y evolución:** modularidad, automatización comercial y crecimiento de la plataforma.

## Fase 1 — Validar el ciclo real del cliente · P0

- [x] Crear y aprovisionar un servicio desde un contrato activo.
- [x] Conectar controles de servidor del portal con Pterodactyl Client API.
- [x] Añadir carga de varios archivos, destino por carpeta y extracción de archivos ZIP compatibles.
- [x] Mantener la Client API key en el backend y comprobar autorización por propietario.
- [ ] Probar en un servicio de prueba real la carga de un bot Node.js y uno Python.
- [ ] Comprobar extracción, instalación de dependencias, variables de inicio y primer arranque desde el portal.
- [ ] Validar consola, estados, métricas, límites de recursos, reinicio y persistencia de archivos después de reiniciar Wings.
- [ ] Comprobar errores claros cuando el servidor está apagado, el disco está lleno o Wings no responde.

**Criterio de cierre:** un cliente puede contratar/activar su plaza, crear el servicio, subir un proyecto, configurarlo, iniciarlo y revisar sus logs sin intervención manual del administrador.

## Fase 2 — Preparación del nodo y catálogo de runtimes · P0

- [x] Crear el Nest `ByteIN Bots` e importar los Eggs ByteIN Node.js/Python al Panel local.
- [ ] Registrar un nodo Linux de prueba y confirmar conectividad, allocaciones, TLS y almacenamiento persistente.
- [ ] Validar los Eggs ByteIN de Node.js 22 y Python 3.12 en ese nodo, incluyendo instalación, comando de inicio y reinicio automático.
- [ ] Confirmar que RAM, CPU, disco, backups y plazas del contrato se aplican realmente en Pterodactyl.
- [ ] Definir el proceso para actualizar versiones de Wings, Panel, Eggs e imágenes runtime sin interrumpir servidores.
- [ ] Documentar los puertos, DNS, certificados y firewall necesarios para un entorno público.

**Criterio de cierre:** ambos runtimes funcionan en un nodo Linux reproducible y sus límites se verifican desde el nodo, no solo desde la interfaz.

## Fase 3 — Gestión de archivos, consola y backups · P1

- [ ] Mejorar la navegación del explorador: abrir carpetas y seleccionar archivos desde la lista.
- [ ] Añadir acciones de archivos necesarias para operar bots: crear carpeta, renombrar, descargar y eliminar con confirmación.
- [ ] Mostrar progreso de carga, tamaño permitido y resultado por archivo; comprobar límites del portal, proxy y Wings.
- [ ] Añadir gestión de backups: descargar, restaurar y eliminar, respetando permisos y límites del plan.
- [ ] Mejorar la sesión de consola: reconexión al caducar el token, estado de conexión y salida legible en móvil.
- [ ] Guiar el primer inicio del bot con pasos para subir, extraer, editar variables y arrancar.

**Criterio de cierre:** el cliente puede completar las tareas habituales de despliegue y recuperación desde el portal; las operaciones destructivas requieren confirmación.

## Fase 4 — Seguridad, acceso y protección de datos · P0

- [ ] Revisar permisos y alcance de la Client API key; mantenerla fuera del frontend, logs y repositorio.
- [ ] Probar autorización negativa entre dos clientes en todas las rutas de servicios, archivos, consola y backups.
- [ ] Configurar TLS, cookies seguras, dominios y proxy inverso antes de aceptar tráfico externo.
- [ ] Revisar límites de carga, tamaños totales, peticiones prolongadas, rate limiting y tratamiento de errores.
- [ ] Establecer rotación de secretos, copias de seguridad y restauración de prueba para ambas bases de datos y datos de Wings.
- [ ] Definir retención de auditoría y comprobantes, y evitar guardar datos sensibles innecesarios.

**Criterio de cierre:** despliegue público con secretos protegidos, aislamiento probado entre clientes y recuperación documentada.

## Fase 5 — Operación comercial y soporte · P1

- [ ] Probar el recorrido completo de registro, verificación, solicitud, pago manual, activación y vencimiento.
- [ ] Configurar SMTP real y comprobar verificación, restablecimiento de contraseña y mensajes del Panel.
- [ ] Definir política de renovación, cancelación, reembolsos y retención de datos.
- [ ] Evaluar automatización de pagos solo después de definir proveedor, moneda, comisiones y requisitos fiscales.
- [ ] Añadir notificaciones operativas para fallos de provisión, pagos pendientes y vencimientos próximos.
- [ ] Ensayar soporte al cliente: tickets, asignación, respuestas y escalamiento.

**Criterio de cierre:** los estados comerciales reflejan las operaciones reales y el cliente recibe instrucciones y avisos oportunos.

## Fase 6 — Mantenibilidad y crecimiento · P2

- [ ] Separar `portal/app/main.py` en routers y servicios por dominio: autenticación, contratos/pagos, servicios Pterodactyl y soporte.
- [ ] Dividir `portal/app/static/portal.js` en módulos por pantalla o dominio y reducir plantillas HTML construidas en JavaScript.
- [ ] Añadir comprobaciones automatizadas de formato, pruebas y configuración en CI.
- [ ] Documentar qué cambios locales tiene el Panel respecto a upstream y cómo revisar/aplicar actualizaciones.
- [ ] Mantener versiones fijadas de Panel, Wings, Eggs e imágenes; probar actualizaciones en staging primero.
- [ ] Añadir observabilidad de salud, logs útiles y alertas sin registrar claves, contraseñas ni tokens.
- [ ] Revisar y registrar una línea base del repositorio; mantener `.env` ignorado y compartir únicamente `.env.example`.

**Criterio de cierre:** cambios aislados por dominio, actualizaciones reproducibles y señales suficientes para diagnosticar fallos de producción.

## Forma de trabajo

1. Completar primero las tareas P0 de la fase activa.
2. Mantener las casillas sincronizadas con el código y marcar una tarea como terminada solo después de probarla.
3. Para cambios de interfaz/API, cubrir permisos y casos de error además del camino exitoso.
4. Validar en staging con un nodo Wings real antes de abrir la función a clientes.
5. No colocar secretos en este documento, en logs o en commits; usar `.env` local o el gestor de secretos del despliegue.
