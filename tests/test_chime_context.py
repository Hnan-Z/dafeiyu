"""热力补刀（chime_in）必须和平常回复共用同一套上下文的回归测试（2026-12-13）。

背景：此前 `judge_and_chime_in` 自己拼了 4 行 prompt —— 身份一句 + 最近 8 条裸文本 +
语言约束 + 生成指令。没有人格卡、没有 L1、没有日记、没有生活线、没有兴趣区，
连她自己的话都标成 `[大肥鱼]:`（L2 判定里用的是 `[我]:`）。
同一天 20:21「正经 pve」、20:30「我吃完饭可以」两次补刀，都是「约玩法/报进度」，
本该 PASS；20:21 那条发出去 25 秒后群友回了「你闭嘴」。

这里钉住五件事：
1. system 是人格卡（load_card），不是一句「你是潜伏在群里的机器人」；
2. L3 按 role 进 messages，窗口转录里她自己的话标 `[我]`；
3. L1 / 日记 / 生活线这些动态块确实进来了；
4. 饱食度不再进补刀 prompt（心情与开口都不该由饥饿决定）；
5. PASS 返回 None，思考链被出口整条拦掉。
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import brain
from pet_engine import PetStatus


def _resp(content: str, finish: str = "stop"):
    return SimpleNamespace(
        usage=SimpleNamespace(total_tokens=120, prompt_tokens=110, prompt_cache_hit_tokens=100),
        choices=[
            SimpleNamespace(
                finish_reason=finish,
                message=SimpleNamespace(tool_calls=None, reasoning_content="", content=content),
            )
        ],
    )


class ChimeContextTests(unittest.TestCase):
    def setUp(self):
        self.brain = brain.DaFeiYuBrain()
        self.calls: list[dict] = []
        self.replies: list[str] = []
        self.status = PetStatus(80, 62, 0, 1, "", None, 0, 0, 0, "happy")
        self.history = [
            {"sender": "小王", "role": "user", "content": "这也太抽象了", "created_ts": 1.0},
            {"sender": "大肥鱼", "role": "assistant", "content": "我刚说完一句", "created_ts": 2.0},
            {"sender": "小李", "role": "user", "content": "笑死", "created_ts": 3.0},
            {"sender": "小王", "role": "user", "content": "真的假的", "created_ts": 4.0},
        ]
        self.addCleanup(patch.stopall)
        patch.multiple(
            brain.settings,
            DEEPSEEK_API_KEY="sk-unit-test",
            MEMORY_DIARY_INJECT=True,
            ENABLE_USER_PROFILES=True,
            ENABLE_GROUP_FILE_READER=True,
            L3_INJECT_ALL=True,
        ).start()
        patch.object(
            brain.tuning,
            "get_int",
            side_effect=lambda key, default=None: {
                "LIFE_INJECT_ON": 1,
                "L3_INJECT_ON": 1,
                "RECALL_INJECT_ON": 1,
            }.get(key, default),
        ).start()
        patch.object(brain, "load_card", return_value="CARD_MARK").start()
        patch.object(brain.metrics, "record").start()
        patch.object(brain.memory_store, "render_context", return_value="RECALL_MARK").start()
        patch.object(brain.memory_store, "render_diary_context", return_value="DIARY_MARK").start()
        patch.object(brain.l3_inject, "load_notes", return_value=[]).start()
        patch.object(brain.l3_inject, "load_file_excerpt", return_value="").start()
        patch.object(brain, "get_user_profile", return_value="").start()
        patch.object(brain.slang_book, "render_matched", return_value="").start()
        patch("daily_life.context_line", return_value="LIFE_MARK").start()
        patch("daily_life.question_hint", return_value="").start()
        patch.object(self.brain, "_create", side_effect=self._create).start()
        patch.object(self.brain, "_get_chat_client", return_value=None).start()

    def _create(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        content = self.replies.pop(0) if self.replies else ""
        return _resp(content)

    def _chime(self):
        return self.brain.chime_in(
            status=self.status,
            recent_history=self.history,
            group_id="群甲",
            sender="小王",
            text="真的假的",
            user_affinity={"user_name": "小王", "affinity": 10},
        )

    def _flat(self) -> str:
        parts = []
        for m in self.calls[0]["messages"]:
            c = m.get("content")
            if isinstance(c, str):
                parts.append(c)
        return "\n".join(parts)

    def test_system_is_the_persona_card(self):
        self.replies = ["真的，我看傻了"]
        self._chime()
        self.assertEqual(self.calls[0]["messages"][0]["role"], "system")
        self.assertIn("CARD_MARK", self.calls[0]["messages"][0]["content"])

    def test_l3_rows_keep_their_roles(self):
        self.replies = ["真的，我看傻了"]
        self._chime()
        roles = [m["role"] for m in self.calls[0]["messages"]]
        self.assertEqual(roles.count("assistant"), 1, "L3 里她自己那条必须还是 assistant")
        self.assertGreaterEqual(roles.count("user"), 2)

    def test_own_line_in_window_is_marked_as_me(self):
        self.replies = ["真的，我看傻了"]
        self._chime()
        self.assertIn("[我]: 我刚说完一句", self._flat())

    def test_life_memory_and_diary_are_injected(self):
        self.replies = ["真的，我看傻了"]
        self._chime()
        flat = self._flat()
        self.assertIn("LIFE_MARK", flat)
        self.assertIn("RECALL_MARK", flat)
        self.assertIn("DIARY_MARK", flat)

    def test_hunger_is_not_in_the_prompt(self):
        self.status = PetStatus(5, 62, 0, 1, "", None, 0, 0, 0, "happy")  # 饿扁也不该被提
        self.replies = ["真的，我看傻了"]
        self._chime()
        flat = self._flat()
        self.assertNotIn("饱食度", flat)
        self.assertNotIn("hungry", flat)

    def test_pass_returns_none(self):
        self.replies = ["[PASS] 两人在约时间"]
        self.assertIsNone(self._chime())

    def test_reasoning_bubble_is_dropped_at_the_exit(self):
        self.replies = ["I need to reply to this message and keep it short"]
        self.assertIsNone(self._chime())

    def test_strip_leak_keeps_the_human_part(self):
        self.replies = ["笑死，这也太抽象了||I need to reply to the user"]
        out = self._chime()
        self.assertIsNotNone(out)
        self.assertEqual(out.bubbles, ["笑死，这也太抽象了"])


if __name__ == "__main__":
    unittest.main()
