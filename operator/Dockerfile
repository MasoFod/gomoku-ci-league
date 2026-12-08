FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

COPY server/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY server ./server

EXPOSE 8000
CMD ["uvicorn", "server.app:build_from_env", "--factory", "--host", "0.0.0.0", "--port", "8000"]
