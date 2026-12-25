# The Studio as plain files. The API serves them on its own address. The build needs a second context:
#   docker build --build-context frontend=./frontend ./backend
# The files are the same for every processor. Building them on an emulated one took minutes, or never ended.
FROM --platform=$BUILDPLATFORM node:24-alpine AS studio
WORKDIR /studio
COPY --from=frontend package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY --from=frontend next.config.mjs tsconfig.json postcss.config.js tailwind.config.ts ./
COPY --from=frontend src ./src
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build:static

FROM python:3.13-slim-bookworm

WORKDIR /app

# Runtime libs for pdfplumber + python-docx (PIL/Pillow transitively wants
# libxcb1; libgl1 / libglib2.0-0 keep us safe against opencv-shaped libs
# pulled in by trafilatura / future parsers).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libxcb1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# uv reads the lock. It comes from PyPI, because the image of uv on ghcr.io has been limiting the rate of builds.
RUN pip install --no-cache-dir --root-user-action=ignore --timeout 600 --retries 5 "uv==0.13.17"

# Exactly the versions in uv.lock, with their checksums, and from PyPI alone: that is what the tests ran with. They
# are a layer of their own, so that a change of the code does not install them again.
COPY pyproject.toml uv.lock ./
RUN uv export --quiet --frozen --no-dev --no-emit-project --output-file /tmp/locked.txt \
    && uv pip install --system --no-cache --require-hashes --only-binary :all: --requirement /tmp/locked.txt

COPY . .
RUN uv pip install --system --no-cache --no-deps .

COPY --from=studio /studio/out ./app/studio

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin spaider \
    && mkdir -p /data /app/data && chown -R 10001:10001 /data /app/data
USER 10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
