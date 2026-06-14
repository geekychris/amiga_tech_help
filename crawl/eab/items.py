"""Scrapy items for the EAB crawler.

We don't need much structure — the pipeline writes raw HTML files for
the extractor to parse later. Items just carry the metadata + body for
the pipeline.
"""
from __future__ import annotations
import scrapy


class ThreadPageItem(scrapy.Item):
    """One captured page of one EAB thread."""
    thread_id   = scrapy.Field()
    subforum    = scrapy.Field()
    forum_id    = scrapy.Field()
    title       = scrapy.Field()
    url         = scrapy.Field()
    page_n      = scrapy.Field()    # 1-based pagination within the thread
    captured_at = scrapy.Field()    # unix seconds
    html        = scrapy.Field()    # full page body as text
