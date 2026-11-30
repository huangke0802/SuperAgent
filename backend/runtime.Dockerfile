# Optional CLI runtime image. The backend API image deliberately contains no
# CLI programs; build this image only when RUNTIME_ENVIRONMENT=docker and a
# real CLI run has been authorised.
FROM node:22-bookworm-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NPM_CONFIG_UPDATE_NOTIFIER=false

# Node 22 satisfies Kimi Code (>=22.19), Qwen Code (>=22) and Qoder CN
# (>=20.18.1). Qoder CN can also be installed with its official script:
#   curl -fsSL https://static.qoder.com.cn/qoder-cli-cn/install.sh | bash
# The npm package is used here so the image has one reproducible install path.
RUN npm install -g @anthropic-ai/claude-code@latest --no-fund --no-audit \
 && npm install -g @moonshot-ai/kimi-code --no-fund --no-audit \
 && npm install -g @clid/zcode --no-fund --no-audit \
 && npm install -g @qwen-code/qwen-code@latest --no-fund --no-audit \
 && npm install -g @qodercn-ai/qoderclicn --no-fund --no-audit \
 && npm cache clean --force

# Fail the build if a program cannot report its version. This is a version
# check only; no model call or account authorisation happens at build time.
RUN claude --version \
 && kimi --version \
 && zcode --version \
 && qwen --version \
 && qodercn --version

RUN useradd --uid 10001 --gid 10001 --create-home --shell /bin/sh cliuser \
 && mkdir -p /home/cliuser/.config \
 && chown -R 10001:10001 /home/cliuser

USER 10001:10001
WORKDIR /workspace

# The API passes the goal on stdin and the model configuration in a 0600
# --env-file plus a session-owned config home under /workspace.
ENTRYPOINT []
CMD ["claude", "--version"]
