FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY libs/openhis_sdk /openhis_sdk
RUN pip install --no-cache-dir -c /openhis_sdk/constraints.txt -e /openhis_sdk
COPY services/patient-portal/requirements.txt .
RUN pip install --no-cache-dir -c /openhis_sdk/constraints.txt -r requirements.txt
COPY services/patient-portal .
RUN mkdir -p data static
EXPOSE 8010
HEALTHCHECK --interval=20s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -f http://localhost:8010/api/health || exit 1
ENTRYPOINT ["/openhis_sdk/without-root.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8010"]
