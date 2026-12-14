"""Local demo only. Point BKAI_CHAT_RESOURCE_MANAGER_FACTORY to LocalUIManager."""

import json
from pathlib import Path

from aidev_bkplugin.services.agent_builder import LLMOverrideResourceManager

CONTRACT = json.loads(Path(__file__).with_name("followup.json").read_text(encoding="utf-8"))


class LocalUIManager(LLMOverrideResourceManager):
    def get_agent_config(self, *args, **kwargs):
        config = super().get_agent_config(*args, **kwargs)
        config.agent_info = {**(config.agent_info or {}), "generative_ui": CONTRACT}
        return config
