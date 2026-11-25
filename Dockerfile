FROM python:3.12-slim AS web
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY service service
COPY db db
USER 10001
CMD ["gunicorn","--bind","0.0.0.0:8080","--workers","2","--threads","8","--timeout","240","service.app:app"]

FROM node:22-bookworm-slim AS worker
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pandas bash ca-certificates && rm -rf /var/lib/apt/lists/* && npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.6.1 && ln -s /usr/bin/python3 /usr/local/bin/python
WORKDIR /app
COPY service/worker.py service/worker.py
COPY licenses/pi.txt /usr/share/licenses/pi/LICENSE
USER 10001
CMD ["python","-m","service.worker"]
