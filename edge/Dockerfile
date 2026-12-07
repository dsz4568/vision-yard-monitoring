FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY . .
# The simulator and outbox are stdlib-only; the CV pipeline needs requirements-cv.txt
ENTRYPOINT ["python", "-m"]
CMD ["vision_edge.benchmark"]
