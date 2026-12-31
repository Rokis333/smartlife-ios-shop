FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

RUN pip install --no-cache-dir "aiohttp>=3.9,<4"

COPY www_redirect.py ./

EXPOSE 3000

CMD ["python", "www_redirect.py"]
