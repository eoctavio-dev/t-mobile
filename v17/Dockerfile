FROM python:3.12-slim
WORKDIR /workspace
COPY v17/requirements.txt /workspace/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY app/__init__.py app/traffic_shapes.py /workspace/app/
COPY v16/__init__.py /workspace/v16/
COPY v16/chaos /workspace/v16/chaos
COPY v17 /workspace/v17
CMD ["uvicorn", "v17.app:app", "--host", "0.0.0.0", "--port", "8080"]
