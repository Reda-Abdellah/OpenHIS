# Build context is the REPO ROOT (not this directory) so the shared SDK can
# be copied in — same pattern as services/ai-controller/Dockerfile:
#   docker build -f services/simulator/Dockerfile .
# compose/profiles/imaging.yml must use:
#   build: { context: ${PWD}, dockerfile: services/simulator/Dockerfile }
FROM python:3.11-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY libs/openhis_sdk /openhis_sdk
RUN pip install --no-cache-dir -c /openhis_sdk/constraints.txt -e /openhis_sdk

COPY services/simulator/requirements.txt .
RUN pip install --no-cache-dir -c /openhis_sdk/constraints.txt -r requirements.txt

COPY services/simulator/ .

EXPOSE 8001

HEALTHCHECK --interval=20s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -f http://localhost:8001/api/health || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001"]
