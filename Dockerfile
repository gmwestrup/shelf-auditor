FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir flask requests
COPY abs_metadata_cleaner.py .
ENV HOST=0.0.0.0
ENV PORT=8710
EXPOSE 8710
CMD ["python", "abs_metadata_cleaner.py"]
