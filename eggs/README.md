# Eggs iniciales

Primera selección: Node.js 22 y Python 3.12 en imágenes ByteIN compatibles con Wings, definidas en `../yolks/`. Las definiciones `bytein-nodejs.json` y `bytein-python.json` esperan que el cliente suba los archivos después de aprovisionar el servidor.

El Egg Node instala dependencias cuando cambia `package.json`/`package-lock.json` y usa `npm start`. El Egg Python instala `requirements.txt` en un entorno virtual cuando cambia el archivo y ejecuta `main.py` o `bot.py`.

Importa ambos JSON en un Nest de pruebas, inspecciona el comando y los logs y valida la carga de ZIP, reinicios, variables de entorno, límites y permisos antes de ofrecerlos a clientes.

Los Eggs de Minecraft y otros juegos quedan para una etapa posterior.
