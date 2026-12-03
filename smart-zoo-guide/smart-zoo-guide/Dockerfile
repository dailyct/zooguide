FROM python:3.12-slim

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY . .

# 不用 root 執行；會寫入 backend/data、vector_db、storage、user_records
RUN useradd --create-home app \
    && mkdir -p /app/vector_db /app/storage /app/user_records \
    && chown -R app:app /app
USER app

ENV PORT=8080
EXPOSE 8080

CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT}"]
