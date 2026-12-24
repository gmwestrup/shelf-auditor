FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shelf_auditor.py .
ENV HOST=0.0.0.0 PORT=8710 PYTHONUNBUFFERED=1
EXPOSE 8710
CMD ["python", "shelf_auditor.py"]
