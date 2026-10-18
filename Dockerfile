# The provider emulator. It imports neither graflo nor the server, so the image
# carries only the emulator's own dependencies.
#
#   docker build -t graflo-sources-emulator .
#   docker run -p 8790:8790 graflo-sources-emulator
#   docker run -p 8790:8790 -v $PWD/world.yaml:/world.yaml graflo-sources-emulator \
#       python -m graflo_sources.emulator.cli --host 0.0.0.0 --port 8790 --world /world.yaml
#   docker run -p 8790:8790 graflo-sources-emulator \
#       python -m graflo_sources.emulator.cli --host 0.0.0.0 --port 8790 --world-name support
FROM python:3.12-slim

WORKDIR /srv

RUN pip install --no-cache-dir \
    "fastapi>=0.134.0,<1" "uvicorn>=0.30.0,<1" "pydantic>=2.12.5" \
    "pyyaml>=6.0" "click>=8.2.0,<9" "cryptography>=42.0.0"

COPY graflo_sources/__init__.py /srv/graflo_sources/__init__.py
COPY graflo_sources/emulator/ /srv/graflo_sources/emulator/

EXPOSE 8790

CMD ["python", "-m", "graflo_sources.emulator.cli", "--host", "0.0.0.0", "--port", "8790"]
