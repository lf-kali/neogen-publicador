# Imagem única dos quatro jobs do Cloud Run (publicar, véspera, verificar token, analytics).
FROM python:3.12-slim
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
RUN useradd --create-home publicador
USER publicador
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "rodar.py"]
CMD ["publicar.py", "--agenda"]
