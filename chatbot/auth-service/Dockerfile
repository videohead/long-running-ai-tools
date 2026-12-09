FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .

# Environment variables
ENV PYTHONUNBUFFERED=1

# Expose the port
EXPOSE 8002

# Run the service
CMD ["python", "main.py"]