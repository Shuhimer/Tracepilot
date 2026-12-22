# syntax=docker/dockerfile:1
ARG WEB_BASE_IMAGE=python:3.12-slim
ARG WORKER_BASE_IMAGE=node:22-bookworm-slim
FROM ${WEB_BASE_IMAGE} AS web
ARG WITH_GIT_MIRRORS=false
RUN if [ "$WITH_GIT_MIRRORS" = true ]; then apt-get update && apt-get install -y --no-install-recommends git openssh-client && rm -rf /var/lib/apt/lists/*; fi
# SSH refuses to run for a user without an account.
RUN getent passwd 10001 >/dev/null || echo "tracepilot:x:10001:10001::/tmp:/usr/sbin/nologin" >> /etc/passwd
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN --mount=type=secret,id=pip_config,target=/etc/pip.conf pip install --no-cache-dir -r requirements.txt
COPY service service
COPY db db
RUN chmod -R a+rX /app/service /app/db
USER 10001
CMD ["gunicorn","--bind","0.0.0.0:8080","--workers","2","--threads","8","--timeout","240","--graceful-timeout","60","--no-control-socket","service.app:app"]

FROM ${WORKER_BASE_IMAGE} AS worker
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pandas python3-venv python3-openpyxl python3-pil python3-lxml python3-yaml python3-pypdf2 python3-docx file bash git ca-certificates && rm -rf /var/lib/apt/lists/*
ENV PATH="/opt/analysis-python/bin:${PATH}"
RUN --mount=type=secret,id=pip_config,target=/etc/pip.conf /usr/bin/python3 -m venv --system-site-packages /opt/analysis-python \
    && python -m pip install --no-cache-dir "setuptools>=78.1.1" xlrd==2.0.2 pyarrow==23.0.1 python-pptx==1.0.2 \
    && python -c 'from pandas.compat._optional import import_optional_dependency as check; check("xlrd"); check("openpyxl"); check("pyarrow")'
RUN python -c 'import PIL, lxml, yaml, PyPDF2, docx, pptx, sqlite3'
# The base image ships an npm release whose bundled packages have known vulnerabilities.
RUN --mount=type=secret,id=npm_config,target=/root/.npmrc npm install -g --ignore-scripts npm@11.21.3
ARG PI_VERSION=1.10.0
ARG PI_CACHE_BUST=static
COPY licenses/pi.txt /usr/share/licenses/pi/LICENSE
COPY scripts/install-pi.sh /usr/local/share/tracepilot/install-pi.sh
RUN --mount=type=secret,id=npm_config,target=/root/.npmrc echo "pi build cache key: ${PI_CACHE_BUST}" && sh /usr/local/share/tracepilot/install-pi.sh
ARG PI_NPM_PACKAGES=[]
RUN --mount=type=secret,id=npm_config,target=/root/.npmrc python3 -c 'import json,os,subprocess; packages=json.loads(os.environ["PI_NPM_PACKAGES"]); assert isinstance(packages,list) and all(isinstance(p,str) and not p.startswith("-") for p in packages); packages and subprocess.run(["npm","install","--ignore-scripts","--prefix","/opt/tracepilot","--",*packages],check=True)'
WORKDIR /app
COPY service/i18n.py service/input_store.py service/file_limits.py service/git_runtime.py service/worker.py service/pi_rpc.py service/user_skills.py service/excel_layout.py service/html_report.py service/report_schema.py service/a2a.js service/agent_call.py service/calculator.py service/mcp_guard.js service/mcp_probe.py service/runtime_diagnostics.py service/runtime_registries.py service/restore_dependencies.py service/package_policy.py service/sse_bridge.py service/
COPY service/skills service/skills
COPY service/static/html-report.css service/static/
COPY service/static/locales/ service/static/locales/
RUN chmod -R a+rX /app/service
USER 10001
CMD ["python","-m","service.worker"]
