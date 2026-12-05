# syntax=docker/dockerfile:1.7
#
# Multi-target image:
#   docker build -f docker/Dockerfile --target api    -t bsk-cloud-api .
#   docker build -f docker/Dockerfile --target worker -t bsk-cloud-worker .
#
# The API image does not contain Basilisk (it only validates scenarios);
# the worker image has Basilisk preinstalled.
#
# Behind a TLS-intercepting corporate proxy, pass its CA as a build secret
# (it is not stored in the image):
#   docker build --secret id=pip_cert,src=/path/to/ca.crt --build-arg HTTPS_PROXY=... .

ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/home/bsk/.cache/matplotlib
WORKDIR /app
RUN useradd --create-home --uid 10001 bsk
COPY pyproject.toml /app/
# Install dependencies from pyproject.toml before copying the source, so code
# changes do not invalidate the (large) dependency layers.
RUN python - <<'EOF' > /tmp/base-reqs.txt
import tomllib
p = tomllib.load(open("/app/pyproject.toml", "rb"))["project"]
print("\n".join(["setuptools>=69", "wheel", *p["dependencies"]]))
EOF
RUN --mount=type=secret,id=pip_cert,required=false \
    if [ -f /run/secrets/pip_cert ]; then export PIP_CERT=/run/secrets/pip_cert; fi && pip install -r /tmp/base-reqs.txt

FROM base AS api-deps
RUN python - <<'EOF' > /tmp/api-reqs.txt
import tomllib
p = tomllib.load(open("/app/pyproject.toml", "rb"))["project"]
print("\n".join(p["optional-dependencies"]["api"]))
EOF
RUN --mount=type=secret,id=pip_cert,required=false \
    if [ -f /run/secrets/pip_cert ]; then export PIP_CERT=/run/secrets/pip_cert; fi && pip install -r /tmp/api-reqs.txt

# The web UI's Plotly bundle, served from the API image so the UI needs no CDN
# (private clusters, restricted egress); see docker/vendor_plotly.py.
FROM base AS web-assets
ARG PLOTLY_PY_VERSION=5.24.1
COPY docker/vendor_plotly.py /tmp/vendor_plotly.py
RUN --mount=type=secret,id=pip_cert,required=false \
    if [ -f /run/secrets/pip_cert ]; then export PIP_CERT=/run/secrets/pip_cert; fi \
 && python /tmp/vendor_plotly.py /out/vendor "${PLOTLY_PY_VERSION}"

FROM api-deps AS api
COPY README.md /app/
COPY bskcloud /app/bskcloud
RUN pip install --no-deps --no-build-isolation /app
COPY web /app/web
COPY --from=web-assets /out/vendor /app/web/vendor
ENV BSK_WEB_DIR=/app/web API_WORKERS=2
USER bsk
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"
CMD ["sh", "-c", "exec uvicorn --factory bskcloud.api.main:app_factory --host 0.0.0.0 --port 8000 --workers ${API_WORKERS} --no-access-log --proxy-headers --forwarded-allow-ips='*'"]

FROM api-deps AS worker
RUN python - <<'EOF' > /tmp/worker-reqs.txt
import tomllib
p = tomllib.load(open("/app/pyproject.toml", "rb"))["project"]
print("\n".join(r for r in p["optional-dependencies"]["worker"] if not r.startswith("bskcloud")))
EOF
RUN --mount=type=secret,id=pip_cert,required=false \
    if [ -f /run/secrets/pip_cert ]; then export PIP_CERT=/run/secrets/pip_cert; fi && pip install -r /tmp/worker-reqs.txt \
 && python -c "from Basilisk.simulation import spacecraft, vizInterface; print('Basilisk OK')"
COPY README.md /app/
COPY bskcloud /app/bskcloud
# The import check also warms matplotlib's font cache; hand it to the runtime user.
RUN pip install --no-deps --no-build-isolation /app \
 && python -c "import bskcloud.sim.attitude, bskcloud.sim.orbit, matplotlib.pyplot" \
 && chown -R bsk:bsk /home/bsk
ENV BSK_SCRATCH_DIR=/tmp
USER bsk
CMD ["bskcloud-worker"]
