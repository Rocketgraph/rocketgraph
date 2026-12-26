# Build from ml/ so the existing connectors/ folder is in the image:
#   docker build -f patterns/Dockerfile -t rg-patterns .
FROM python:3.11-slim
WORKDIR /app
COPY patterns/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Bake the model in, so the service never downloads at run time.
ENV MODEL_DIR=/models
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/models')"
COPY connectors/ ./connectors/
COPY patterns/*.py ./patterns/
WORKDIR /app/patterns
EXPOSE 7820
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7820"]
