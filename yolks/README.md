# ByteIN runtime images (Yolks)

These small Pterodactyl-compatible images use the official Node and Python base images while providing the `container` user, working directory, network tools, and Egg startup entrypoint expected by Wings.

Build them in the same Docker engine that Wings will use:

```powershell
docker build -t bytein/yolks:nodejs_22 -f "yolks/nodejs-22/Dockerfile" "yolks"
docker build -t bytein/yolks:python_3.12 -f "yolks/python-3.12/Dockerfile" "yolks"
```

Run these commands from the root of the `ByteIN Hosting` project.

The Egg definitions select these local image names. For a production node, publish the images to a private or public registry and update the Egg image names to the registry paths. Do not point a production Wings node at images that only exist in a developer's local Docker engine.
