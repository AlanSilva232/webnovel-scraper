from __future__ import annotations

from bs4 import BeautifulSoup

from scraper.adapters.base import BaseAdapter
from scraper.adapters.generic import GenericAdapter
from scraper.adapters.lightnovelpub import LightNovelPubAdapter
from scraper.adapters.madara import MadaraAdapter
from scraper.adapters.novelfull import NovelFullAdapter
from scraper.adapters.novelmania import NovelManiaAdapter
from scraper.adapters.novelphoenix import NovelPhoenixAdapter
from scraper.adapters.royalroad import RoyalRoadAdapter
from scraper.adapters.scribblehub import ScribbleHubAdapter

ADAPTERS: list[BaseAdapter] = [
    RoyalRoadAdapter(),
    ScribbleHubAdapter(),
    NovelManiaAdapter(),
    NovelPhoenixAdapter(),
    LightNovelPubAdapter(),
    NovelFullAdapter(),
    MadaraAdapter(),
    GenericAdapter(),  # Always last as universal fallback
]


def detect_adapter(url: str, soup: BeautifulSoup) -> BaseAdapter:
    for adapter in ADAPTERS:
        if adapter.can_handle(url, soup):
            return adapter
    return GenericAdapter()
