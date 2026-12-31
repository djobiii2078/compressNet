FROM python:3.12-slim-trixie

# Install FFmpeg, Ghostscript, OCRmyPDF, JBIG2 encoder, and pngquant for MRC PDF compression
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ghostscript \
    ocrmypdf \
    jbig2 \
    pngquant \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY templates ./templates
RUN mkdir -p /data/raw /data/compressed

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]

