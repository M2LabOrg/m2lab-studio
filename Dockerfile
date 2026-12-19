# Pinned by digest so every build starts from the same base; Dependabot proposes updates.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

LABEL org.opencontainers.image.source="https://github.com/M2LabOrg/m2lab-studio" \
      org.opencontainers.image.description="M2Lab Studio: drop files in, get cited extractions, reviews and forecasts back." \
      org.opencontainers.image.licenses="Apache-2.0"

# System dependencies for OpenCV (easyocr), PDF rendering (with a font, so previews don't warn), and build tools
RUN apt-get update && apt-get install -y \
    curl \
    git \
    build-essential \
    libgl1 \
    libglib2.0-0 \
    libgomp1 \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# Install uv (fast Python package manager used by MCP servers)
# Use pip install uv for reliable Docker builds (curl|sh exits 0 even on failure)
# uv is also available at /root/.local/bin when installed via the astral script on host
RUN pip install --no-cache-dir uv
ENV PATH="/root/.local/bin:/usr/local/bin:$PATH"

WORKDIR /app

# Copy dependency files first so Docker can cache the install layer.
# The expensive pip install and uv sync steps only re-run when these files change,
# not on every code edit.
COPY client/requirements.txt client/requirements.txt
RUN pip install --no-cache-dir -r client/requirements.txt

# Copy MCP server manifests for uv sync
COPY servers/ servers/
RUN for dir in servers/document; do \
    [ -d "/app/$dir/mcp_project" ] || continue; \
    echo "==> Syncing $dir/mcp_project ..." && \
    cd /app/$dir/mcp_project && uv sync --no-dev 2>&1 && cd /app; \
    done

# M2Lab Studio agent runtime (inbox agent, policy gateway, knowledge graph)
COPY studio/ studio/
RUN pip install --no-cache-dir -e "./studio[demo,preview,scan,swarm]"

# Copy the rest of the project (code changes land here — no reinstall needed)
COPY . .

# Entrypoint
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Inside the container the app listens on all interfaces; docker-compose publishes
# the port on 127.0.0.1 only, so it is still reachable from this computer alone.
ENV HOST=0.0.0.0 \
    M2LAB_INBOX=/data/inbox \
    M2LAB_OUTBOX=/data/outbox \
    M2LAB_GRAPH_DB=/app/client/kb_data/graph.db \
    M2LAB_POLICY=/data/outbox/m2lab-policy.yaml \
    M2LAB_INBOX_LABEL="the inbox folder next to docker-compose.yml"

EXPOSE 5001

ENTRYPOINT ["/entrypoint.sh"]
