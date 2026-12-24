# -*- coding: utf-8 -*-
"""AstrBot 插件：考研复试分数线查询工具。

把 manual.db 里的复试分数线暴露为一个 LLM 工具。工具定义和参数处理在 tool.py，查询逻辑在 query.py，
这个文件只负责把工具挂到 AstrBot 上。
"""
import asyncio

from astrbot.api import logger, llm_tool
from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Context, Star, register

from . import tool


@register("astrbot-plugin-score-query", "daozi", "考研复试分数线查询（读取 manual.db）", "v1.0")
class ScoreQueryPlugin(Star):
    def __init__(self, context: Context) -> None:
        super().__init__(context)
        self.context = context

    @llm_tool(name=tool.NAME)
    @tool.defined            # 工具描述和参数说明来自 tool.py；这一行要写在 @llm_tool 的下面
    async def query_score_line(self, event: AstrMessageEvent, school: str = "", year: int = 0,
                               major: str = "", **_):
        logger.info(f"[score_query] school={school!r} year={year!r} major={major!r}")
        # 查库是同步的磁盘读写，放到工作线程里做，不占着 AstrBot 的事件循环
        return await asyncio.to_thread(tool.call, {"school": school, "year": year, "major": major})
