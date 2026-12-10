FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN groupadd --system --gid 10001 bookview \
    && useradd --system --uid 10001 --gid bookview --home-dir /app \
        --no-create-home --shell /usr/sbin/nologin bookview

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=10001:10001 src ./src
COPY --chown=10001:10001 BOOK_IMPORT_PROMPT.md ./
RUN install -d -o bookview -g bookview -m 0750 /app/data

USER 10001:10001

EXPOSE 8766
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8766/health', timeout=2).read()"]

CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8766", "--no-access-log"]
