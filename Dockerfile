# Build stage: install the locked dependencies and the package.
FROM python:3.13-slim-trixie AS build
RUN pip install --no-cache-dir --disable-pip-version-check uv==0.11.32
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# Final stage: no build tools, no source tree and no root user.
FROM python:3.13-slim-trixie
RUN useradd --uid 10001 --no-create-home terrascope \
    && install --directory --owner terrascope /data
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 TERRASCOPE_STORAGE_DIR=/data
USER terrascope
VOLUME /data
ENTRYPOINT ["terrascope"]
CMD ["--help"]
