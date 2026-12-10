FROM python:3.12-slim-bookworm

ENV USER=container \
    HOME=/home/container \
    LANG=C.UTF-8

RUN apt-get update \
    && apt-get install -y --no-install-recommends bash ca-certificates curl git iproute2 build-essential libffi-dev libssl-dev \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --home-dir /home/container --shell /bin/bash --uid 1000 container

WORKDIR /home/container
COPY entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod 0555 /entrypoint.sh && chown container:container /home/container
USER container
ENTRYPOINT ["/bin/bash", "/entrypoint.sh"]
