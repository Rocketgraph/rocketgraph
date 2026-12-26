# Build from ml/ so the sibling folders (patterns/sources.py, regex/ masker and
# matchers, connectors/) are in the image:
#   docker build -f newcheck/Dockerfile -t rg-newcheck .
FROM python:3.11-slim
WORKDIR /app
COPY newcheck/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY connectors/ ./connectors/
COPY patterns/sources.py patterns/settings.py ./patterns/
COPY regex/matchers.py regex/sre_mask.py ./regex/
COPY newcheck/*.py ./newcheck/
WORKDIR /app/newcheck
EXPOSE 7822
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7822"]
