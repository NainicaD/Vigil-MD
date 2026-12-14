# The website's API (api/app.py) in one container. Build from the repository root:
#
#   docker build -f Model-Development/chatbot/Dockerfile --build-arg DATASET=vigil_md_dev -t vigil-md-api .
#
# The model stage trains the query router with the pinned versions of requirements.txt, as CI
# does (a fresh retrain reproduces champion_metrics.json), or takes the published one (below);
# either way it was built with the same scikit-learn as the server. The last stage is the slim
# server: serving libraries only, the trained model, the search
# index of DATASET (built beforehand with python -m device_search.build_index --dataset ...),
# and the website, built by the "web" stage from Web-App/frontend/ (Node 22, npm ci).
# No credentials are baked in: on Cloud Run the service account is used; locally, mount
# your gcloud application-default credentials (README, "API").
#
# The router comes from one of two stages (Docker builds only the one chosen):
#   MODEL=train      (default) retrain it from this commit, as CI does
#   MODEL=published  use the approved model from Artifact Registry, downloaded beforehand:
#       python -m query_router.publish --download <version> --out models/published
#       docker build ... --build-arg MODEL=published ...
#     The build checks the SHA-256 of every file against its manifest; /api/health then
#     reports the version.
ARG MODEL=train

# Router B (query_router/recipe.json) trains with torch (CPU-only build) and exports its
# encoder to ONNX; publish.py --bundle keeps only what a published version holds (model.onnx,
# no torch weights). torch stays in this stage: the server stage never installs it.
FROM python:3.12-slim AS model-train
WORKDIR /build
COPY Model-Development/chatbot/requirements.txt Model-Development/chatbot/requirements-tf.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements-tf.txt
COPY Model-Development/chatbot/query_router query_router
ENV MLFLOW_TRACKING_URI=sqlite:////tmp/mlflow.db \
    VIGIL_MLFLOW_ARTIFACTS=/tmp/mlflow-artifacts \
    VIGIL_AUTHOR=docker-build \
    MLFLOW_DISABLE_AGENT_HINT=1
RUN python -m query_router.generate && python -m query_router.train \
    && python -m query_router.seeds && python -m query_router.ensemble \
    && python -m query_router.publish --model-dir models/baseline --bundle /model

FROM python:3.12-slim AS model-published
COPY Model-Development/chatbot/models/published/ /model/
RUN python -c "import hashlib, json, pathlib, sys; d = pathlib.Path('/model'); \
m = json.loads((d / 'manifest.json').read_text()); \
bad = [n for n, h in m['sha256'].items() if hashlib.sha256((d / n).read_bytes()).hexdigest() != h]; \
sys.exit(f'checksum mismatch: {bad}') if bad else print('published model', m['version'], 'checksums match')"

FROM model-${MODEL} AS model

FROM node:22-slim AS web
WORKDIR /web
COPY Web-App/frontend/package.json Web-App/frontend/package-lock.json ./
RUN npm ci
COPY Web-App/frontend/ ./
# Read at build time by Vite: call the real API on the same origin, no example data.
ENV VITE_USE_MOCKS=false VITE_API_BASE_URL=/api
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /app
COPY Model-Development/chatbot/requirements-serve.txt .
RUN pip install --no-cache-dir -r requirements-serve.txt
COPY Model-Development/chatbot/answer answer
COPY Model-Development/chatbot/api api
COPY Model-Development/chatbot/device_search device_search
COPY Model-Development/chatbot/export export
COPY Model-Development/chatbot/query_layer query_layer
COPY Model-Development/chatbot/query_router query_router
COPY --from=model /model models/baseline
ARG DATASET=vigil_md_dev
COPY Model-Development/chatbot/data/search/${DATASET}.sqlite data/search/${DATASET}.sqlite
ENV VIGIL_BQ_DATASET=${DATASET}
COPY --from=web /web/dist web
ENV VIGIL_WEB_DIST=/app/web
RUN useradd --create-home app
USER app
EXPOSE 8080
# No --forwarded-allow-ips: uvicorn would take the first X-Forwarded-For entry, which the visitor
# writes. The app reads the last entry, the one Cloud Run adds (api.auth.client_address).
CMD ["sh", "-c", "exec uvicorn api.app:app --host 0.0.0.0 --port ${PORT}"]
