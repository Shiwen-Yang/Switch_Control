# Linux only: Bluetooth hardware can't be passed into Docker Desktop VMs.
#   docker run --rm --network host --cap-add NET_ADMIN nxbt --transport hci-socket:0
#   docker run --rm --network host --device /dev/bus/usb nxbt --transport usb:0
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY nxbt ./nxbt
RUN pip install --no-cache-dir .
ENV NXBT_HOME=/data
VOLUME /data
ENTRYPOINT ["nxbt", "serve", "--host", "0.0.0.0"]
