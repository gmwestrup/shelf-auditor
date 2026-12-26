FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir flask requests waitress

COPY shelf_auditor.py ./

EXPOSE 8710

# Saved connection, online sources and undo history
VOLUME /config

ENV HOST=0.0.0.0 PORT=8710 DATA_DIR=/config PYTHONUNBUFFERED=1
CMD ["python", "shelf_auditor.py"]
