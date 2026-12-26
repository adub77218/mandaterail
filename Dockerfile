FROM node:22-bookworm AS console
WORKDIR /app/console
COPY console/package.json console/package-lock.json ./
RUN npm ci
COPY console/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt
COPY server/ server/
COPY cursor/ cursor/
COPY --from=console /app/console/dist console/dist
ENV PYTHONPATH=server
ENV MANDATERAIL_HOST=0.0.0.0
ENV MANDATERAIL_PORT=8787
EXPOSE 8787
CMD ["python3", "server/run.py"]
