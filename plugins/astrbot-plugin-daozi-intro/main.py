# -*- coding: utf-8 -*-
"""AstrBot 插件：/introduction 指令，详细介绍刀子能做什么、怎么问、边界在哪。

这个部署关掉了内置指令（disable_builtin_commands），QQ 指令菜单里的 /introduction 得有人接。
文案在插件配置里（WebUI 可改），不经过模型，回复是即时的。
"""
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.api.star import Context, Star, register
from astrbot.core.config.astrbot_config import AstrBotConfig


@register("astrbot-plugin-daozi-intro", "daozi", "刀子的 /introduction 指令：介绍功能和边界", "v1.0")
class IntroductionPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.context = context
        self.config = config

    @filter.command("introduction", alias={"intro", "介绍"})
    async def introduction(self, event: AstrMessageEvent) -> None:
        """介绍刀子能做什么、怎么问、边界在哪"""
        text = (self.config.get("intro_text") or "").strip()
        if not text:
            logger.warning("[daozi-intro] intro_text 为空，/introduction 没有内容可发")
            return
        event.set_result(MessageEventResult().message(text).use_t2i(False))
