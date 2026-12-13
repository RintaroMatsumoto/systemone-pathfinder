# Minimal image for the MCP stdio server and the sys1-* CLIs.
# The decider runs offline by default (mock); set DECIDER_PROVIDER and the
# matching endpoint/key environment variables to use a real model.
FROM python:3.12-slim

RUN pip install --no-cache-dir systemone-pathfinder

ENV DECIDER_PROVIDER=mock

ENTRYPOINT ["sys1-find"]
CMD ["mcp"]
