# モデルとステージの環境は、イメージに入れない。`dub setup` で volume に置く
FROM ubuntu:24.04

COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /usr/local/bin/

# git は、エンジンと、ステージの環境の依存の取得に使う。libgomp1 は llama.cpp が、
# C コンパイラは PyTorch の triton が、変換中に使う
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates ffmpeg gcc git libc6-dev libgomp1 tzdata \
    && rm -rf /var/lib/apt/lists/*

# Python はイメージに置き、サーバーとステージの環境で共用する
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_LINK_MODE=copy
RUN uv python install 3.12

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE.md ./
RUN uv sync --frozen --no-dev --no-cache --python 3.12 --no-install-project
COPY src src
RUN uv sync --frozen --no-dev --no-cache --python 3.12 --no-editable

# volume は、最初に使うときに、ここで作った置き場所の持ち主を引き継ぐ
RUN userdel -r ubuntu \
    && useradd --uid 1000 --create-home app \
    && install -d -o app -g app /home/app/.local /home/app/.local/share \
        /home/app/.local/share/podcast-dub-server
USER app

# ステージの環境はキャッシュと同じ volume にあるので、ハードリンクで容量を節約する
ENV PATH=/app/.venv/bin:$PATH UV_LINK_MODE=hardlink PYTHONUNBUFFERED=1
EXPOSE 8710
CMD ["podcast-dub-server"]
