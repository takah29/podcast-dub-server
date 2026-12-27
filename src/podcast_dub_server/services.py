"""起動してから終わるまで使い続けるもの。"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from dataclasses import dataclass

import httpx

from .config import Config
from .converter import Converter
from .db import Database
from .refresher import Refresher
from .storage import Storage
from .translator import Translator


@dataclass(frozen=True)
class Services:
    config: Config
    db: Database
    http: httpx.AsyncClient
    converter: Converter
    refresher: Refresher
    storage: Storage


@contextlib.asynccontextmanager
async def run_services(config: Config) -> AsyncGenerator[Services]:
    """前回の続きから始められる状態にし、新着の取得と翻訳を裏で動かす。"""
    db = Database(config.data_dir / "app.db")
    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as http:
        translator = Translator(config, db, asyncio.Lock())
        converter = Converter(config, db, http, translator)
        converter.recover()
        refresher = Refresher(config, db, http)
        # 取得を待たずに、画面とフィードの配信を始める
        background = [
            asyncio.create_task(refresher.run()),
            asyncio.create_task(translator.run()),
        ]
        yield Services(config, db, http, converter, refresher, Storage(config, db))
        for task in background:
            task.cancel()
        await asyncio.wait(background)
        await refresher.close()
        await converter.shutdown()
    db.close()
