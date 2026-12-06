# Image of travel-mcp-http, the MCP server over HTTP (README, "Using it from ChatGPT").
# Build it with: docker build --platform linux/amd64 -t travel-mcp .
FROM python:3.14-slim
# Rebuild regularly to pick up OS CA trust-store and Python security fixes.
COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first, in their own layer, so a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src/ src/
RUN uv sync --locked --no-dev --no-editable

RUN useradd --create-home app
USER app
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
# TRAVEL_MCP_PATH, TRAVEL_MCP_HOST, SERPAPI_API_KEY and NAP_API_KEY come from the platform.
CMD ["travel-mcp-http"]
