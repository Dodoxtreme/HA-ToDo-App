FROM ghcr.io/home-assistant/base:3.23

RUN apk add --no-cache python3

COPY server.py icons.json /app/
COPY web /app/web

CMD ["python3", "-u", "/app/server.py"]
