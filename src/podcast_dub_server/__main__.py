from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import uvicorn

from .app import create_app
from .config import load_config


def _not_polling(record: logging.LogRecord) -> bool:
    """画面が自動で送る要求で、アクセスログを埋めない。"""
    message = record.getMessage()
    return "GET /status" not in message and "/info?state=" not in message


def main() -> None:
    ap = argparse.ArgumentParser(prog="podcast-dub-server")
    ap.add_argument("--config", type=Path, default=Path("config.toml"), help="設定ファイル")
    args = ap.parse_args()
    try:
        config = load_config(args.config)
    except (OSError, ValueError) as e:
        sys.exit(
            f"設定を読めません: {args.config}\n{e}\n(config.example.toml を参考に作ってください)"
        )
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("uvicorn.access").addFilter(_not_polling)
    uvicorn.run(
        create_app(config),
        host="0.0.0.0",
        port=config.port,
        timeout_graceful_shutdown=5,  # 再生中の接続で、終了処理を待たせない
    )


if __name__ == "__main__":
    main()
