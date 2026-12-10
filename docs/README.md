# Documentación de ByteIN Hosting 2.0

## Propósito

Servicio de alojamiento para bots Node.js y Python. El portal propio gestiona clientes, planes, contratos, pagos y soporte; Pterodactyl y Wings ejecutan los servidores. Es la versión destinada a producción.

**Plataforma:** Linux para el nodo de ejecución (Wings solo funciona en Linux). El Panel y el portal pueden levantarse en Windows con Docker Desktop, pero solo para desarrollo y exploración. Estado: pendiente de pruebas en un nodo Linux real.

## Documentos

| Documento | Contenido |
|---|---|
| [ARQUITECTURA.md](ARQUITECTURA.md) | Componentes, flujo de aprovisionamiento, modelo de datos, red y almacenamiento |
| [SEGURIDAD.md](SEGURIDAD.md) | Controles existentes, hallazgos abiertos y checklist antes de producción |
| [../ops/README.md](../ops/README.md) | Operación: instalación de nodos, Wings, pruebas de aceptación, actualizaciones |
| [../ROADMAP.md](../ROADMAP.md) | Plan de trabajo por fases y estado actual |
| [../README.md](../README.md) | Puesta en marcha local y flujo comercial |

Para empezar en local, sigue la sección "Desarrollo local" del [README principal](../README.md).
