FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY libs/openhis_sdk /openhis_sdk
RUN pip install --no-cache-dir -c /openhis_sdk/constraints.txt -e /openhis_sdk
COPY services/admin/requirements.txt .
RUN pip install --no-cache-dir -c /openhis_sdk/constraints.txt -r requirements.txt
COPY services/admin .
# The description of each profile, for /api/platform/profiles
COPY compose/profiles /compose/profiles
RUN mkdir -p data static
EXPOSE 8011
HEALTHCHECK --interval=20s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -f http://localhost:8011/api/health || exit 1
ENTRYPOINT ["/openhis_sdk/without-root.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8011"]
