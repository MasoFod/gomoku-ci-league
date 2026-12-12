FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

COPY server/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY server ./server

# The API never needs root.  /data is created here so that the named volume,
# which Docker initialises from this path the first time it is created, inherits
# an owner the container can write to.  A numeric uid is used rather than a
# passwd entry so the image needs no extra package.
RUN mkdir -p /data && chown -R 10001:10001 /app /data
USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"

# --proxy-headers makes request.client the real caller behind the tunnel or the
# reverse proxy; without it every log line and rate-limit bucket is the proxy's
# address.  It is only safe because the published port is bound to loopback in
# docker-compose.yml: a directly exposed uvicorn would believe any client.
CMD ["uvicorn", "server.app:build_from_env", "--factory", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips=*"]
