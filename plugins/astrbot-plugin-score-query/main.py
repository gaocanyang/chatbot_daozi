# -*- coding: utf-8 -*-
"""AstrBot 插件：考研复试分数线查询工具。

把 manual.db（165 所高校 2025/2026 复试线）暴露为一个 LLM 工具 query_score_line。
纯查询逻辑在 query.py（可脱离 AstrBot 独立测试）。
"""
from astrbot.api import logger, llm_tool
from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Context, Star, register

from .query import query_score_line as _query


@register("astrbot-plugin-score-query", "daozi",
          "考研复试分数线查询（manual.db，165 所高校 2025/2026）", "v1.0")
class ScoreQueryPlugin(Star):
    def __init__(self, context: Context) -> None:
        super().__init__(context)
        self.context = context

    @llm_tool(name="query_score_line")
    async def query_score_line(self, event: AstrMessageEvent,
                               school: str, year: int, major: str):
        '''查询某高校考研复试分数线（总分与各科最低要求），覆盖 165 所高校 2025/2026 年；校名、专业名带错别字时会按最接近的写法查询并注明。

        Args:
            school(string): 学校名，全称或常见简称均可，如 上海交通大学、上交、复旦、深大
            year(number): 年份，2025 或 2026；用户未说明年份时用 2026
            major(string): 专业名关键词，如 计算机、金融、电子信息；不确定具体专业时传空字符串，返回该校的校级线和概况
        '''
        logger.info(f"[score_query] school={school!r} year={year!r} major={major!r}")
        return _query(school, year, major)
