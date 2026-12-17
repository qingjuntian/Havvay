FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements-docker.txt ./
RUN pip install --no-cache-dir -r requirements-docker.txt

COPY server.py baoview_logging.py auth_store.py policy_store.py cash_value_store.py member_store.py document_store.py rag_index.py pdf_extract_linux.py ./
COPY index.html app.js styles.css ./
RUN mkdir -p /app/data

EXPOSE 8765
CMD ["python", "server.py"]