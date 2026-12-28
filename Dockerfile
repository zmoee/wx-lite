FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY wx_lite ./wx_lite

RUN pip install --no-cache-dir . \
    && python -c "import pathlib, wx_lite; p = pathlib.Path(wx_lite.__file__).parent / 'static' / 'index.html'; assert p.is_file(), p"

ENTRYPOINT ["wx-lite"]
CMD ["--help"]
