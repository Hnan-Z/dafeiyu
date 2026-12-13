"""L2 日记层的注入面与回写（2026-12-13）。

第 4 条方案的落地测试，钉住四件事：

1. `render_diary_context(purpose=)` 只换措辞不换数据：`chat` 说「别复述」，
   `life` 说「写过了就换个角度」，传错值按 `chat` 兜底（不能因为拼错就静默丢日记）；
2. 生活线分享（`compose_life_share`）把日记带进 prompt，且明确是 `purpose="life"`；
3. 生活线挑素材时，日记正文也在去重池里——昨天日记写过的事今天不能再当新鲜事讲；
4. 日记写完按心情词回写心情，单次幅度 ≤4 且 clamp 在 [40, 85]：
   一篇「白等一场」的日记不该把她第二天一整天压成「犯困」。
"""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import brain
import daily_life
import memory
import pet_engine


def _resp(content: str, finish: str = "stop"):
    return SimpleNamespace(
        usage=SimpleNamespace(total_tokens=100, prompt_tokens=90, prompt_cache_hit_tokens=80),
        choices=[
            SimpleNamespace(
                finish_reason=finish,
                message=SimpleNamespace(tool_calls=None, reasoning_content="", content=content),
            )
        ],
    )


DIARY_HEADER_CHAT = "只作心情底色"
DIARY_HEADER_LIFE = "换个角度"


class RenderDiaryPurposeTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(
            memory.tuning,
            "get_int",
            side_effect=lambda key, default=None: default,
        ).start()
        patch.object(
            memory.memory_store,
            "read_recent_diaries",
            return_value=[{"时间": "2026-12-12 00:46", "心情": "嘴硬", "内容": "喊到九点多也没开成局"}],
        ).start()

    def test_chat_purpose_tells_it_not_to_paraphrase(self):
        out = memory.memory_store.render_diary_context("群甲")
        self.assertIn(DIARY_HEADER_CHAT, out)
        self.assertIn("没开成局", out)

    def test_life_purpose_asks_for_another_angle(self):
        out = memory.memory_store.render_diary_context("群甲", purpose="life")
        self.assertIn(DIARY_HEADER_LIFE, out)
        self.assertIn("没开成局", out)
        self.assertNotIn(DIARY_HEADER_CHAT, out)

    def test_unknown_purpose_falls_back_to_chat(self):
        out = memory.memory_store.render_diary_context("群甲", purpose="murmur")
        self.assertIn(DIARY_HEADER_CHAT, out)

    def test_no_diary_returns_empty(self):
        with patch.object(memory.memory_store, "read_recent_diaries", return_value=[]):
            self.assertEqual(memory.memory_store.render_diary_context("群甲"), "")


class LifeShareDiaryTests(unittest.TestCase):
    def setUp(self):
        self.brain = brain.DaFeiYuBrain()
        self.calls: list[dict] = []
        self.addCleanup(patch.stopall)
        patch.multiple(
            brain.settings,
            DEEPSEEK_API_KEY="sk-unit-test",
            MEMORY_DIARY_INJECT=True,
        ).start()
        patch.object(brain, "load_card", return_value="CARD_MARK").start()
        patch.object(brain.tuning, "judge_extra", return_value="").start()
        patch.object(self.brain, "_create", side_effect=self._create).start()
        self.diary_purposes: list[str] = []

    def _create(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        return _resp('{"text": "中午煮了顿饺子，一锅全破了", "topic": "煮饺子", "mood": "happy"}')

    def _patch_diary(self, text: str) -> None:
        def _render(group_id="", **kwargs):
            self.diary_purposes.append(kwargs.get("purpose", "chat"))
            return text

        patch.object(brain.memory_store, "render_diary_context", side_effect=_render).start()

    def test_diary_goes_into_life_share_prompt(self):
        self._patch_diary("DIARY_MARK")
        out = self.brain.compose_life_share(
            {"kind": "吃", "title": "煮饺子", "detail": "冷水下锅，捞出来全是破的"},
            "中午",
            ["[小王]: 吃了吗"],
            group_id="群甲",
        )
        self.assertTrue(out)
        self.assertEqual(self.diary_purposes, ["life"])
        prompt = self.calls[0]["messages"][-1]["content"]
        self.assertIn("DIARY_MARK", prompt)
        self.assertIn("CARD_MARK", prompt)

    def test_diary_can_be_switched_off_globally(self):
        self._patch_diary("DIARY_MARK")
        with patch.multiple(brain.settings, MEMORY_DIARY_INJECT=False):
            self.brain.compose_life_share(
                {"kind": "吃", "title": "煮饺子", "detail": "冷水下锅"},
                "中午",
                [],
                group_id="群甲",
            )
        self.assertEqual(self.diary_purposes, [])
        self.assertNotIn("DIARY_MARK", self.calls[0]["messages"][-1]["content"])


class LifePoolDiaryTests(unittest.TestCase):
    """昨天日记写过的事，今天不能当新鲜事再讲一遍。"""

    DETAIL = "照着视频冷水下锅，捞起来全是破的，最后连汤一起喝了"

    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.multiple(
            daily_life.settings,
            DEEPSEEK_API_KEY="sk-unit-test",
        ).start()
        patch.object(daily_life.tuning, "get_int", side_effect=lambda key, default=None: default).start()
        at = (datetime.now() - timedelta(minutes=40)).strftime("%H:%M")
        self.state = {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "slots": [
                {
                    "at": at,
                    "kind": "吃",
                    "title": "煮饺子",
                    "detail": self.DETAIL,
                    "interest": 6,
                    "shared_at": 0,
                }
            ],
            "recent": [],
        }
        patch.object(daily_life, "ensure_today", return_value=self.state).start()
        patch.object(daily_life, "mark_shared").start()

    def _compose(self):
        fake_brain = SimpleNamespace(
            compose_life_share=Mock(return_value={"text": "中午煮饺子全破了，汤都没剩", "topic": "煮饺子", "mood": "happy"})
        )
        return daily_life.compose(fake_brain, "群甲", ["[小王]: 吃了吗"])

    def test_same_event_in_yesterday_diary_is_skipped(self):
        with patch.object(
            memory.memory_store,
            "read_recent_diaries",
            return_value=[{"内容": self.DETAIL + "，撑得我半天没缓过来"}],
        ):
            self.assertIsNone(self._compose())

    def test_unrelated_diary_does_not_block(self):
        with patch.object(
            memory.memory_store,
            "read_recent_diaries",
            return_value=[{"内容": "排位撞上一对情侣，报点只对着彼此"}],
        ):
            out = self._compose()
        self.assertIsNotNone(out)
        self.assertEqual(out["topic"], "煮饺子")

    def test_diary_read_failure_does_not_stop_the_line(self):
        with patch.object(
            memory.memory_store,
            "read_recent_diaries",
            side_effect=RuntimeError("db locked"),
        ):
            out = self._compose()
        self.assertIsNotNone(out)


class LifeShareTextCleanTests(unittest.TestCase):
    def test_double_pipe_becomes_comma(self):
        out = daily_life._clean_share_text("早上摸耳机，摸到凉的||一激灵才想起来看手机", 80)
        self.assertNotIn("|", out)
        self.assertIn("一激灵", out)

    def test_full_width_pipe_too(self):
        out = daily_life._clean_share_text("橘子烤糊了｜满屋子糊味", 80)
        self.assertNotIn("｜", out)


class DiaryMoodClassifyTests(unittest.TestCase):
    """判定与 clamp 抽在 `pet_engine`，因为它有两条写入路径（机器人写 / 0:45 脚本写）。"""

    def test_negative_word_wins_over_positive(self):
        self.assertEqual(pet_engine.diary_mood_delta("嘴硬心虚", "其实挺开心的"), -4)

    def test_positive_only(self):
        self.assertEqual(pet_engine.diary_mood_delta("撑到了", "连投五碗"), 4)

    def test_unknown_word_is_zero(self):
        self.assertEqual(pet_engine.diary_mood_delta("摸鱼", "啥也没干"), 0)

    def test_apply_respects_floor_and_ceiling(self):
        class _Fake:
            def __init__(self, mood):
                self.mood = mood
                self.calls = []

            def get_status(self):
                return SimpleNamespace(mood=self.mood)

            def nudge_mood(self, delta):
                self.calls.append(delta)
                self.mood += delta
                return self.mood

        low = _Fake(41)
        self.assertEqual(pet_engine.apply_diary_mood("憋屈", "", low), (41, 40))
        high = _Fake(84)
        self.assertEqual(pet_engine.apply_diary_mood("开心", "", high), (84, 85))
        same = _Fake(40)
        self.assertIsNone(pet_engine.apply_diary_mood("憋屈", "", same))
        self.assertEqual(same.calls, [])


class DiaryMoodWritebackTests(unittest.TestCase):
    def setUp(self):
        self.brain = brain.DaFeiYuBrain()
        self.addCleanup(patch.stopall)
        self.calls: list[int] = []

    def _fake_engine(self, mood: int):
        calls = self.calls

        class _Fake:
            def get_status(self):
                return SimpleNamespace(mood=mood)

            def nudge_mood(self, delta: int):
                calls.append(delta)
                return mood + delta

        return _Fake()

    def _nudge(self, mood: str, body: str = "", current: int = 70):
        with patch.object(brain, "pet_engine", self._fake_engine(current)):
            self.brain._nudge_mood_from_diary(mood, body)
        return self.calls

    def test_negative_mood_pulls_down(self):
        self.assertEqual(self._nudge("白等一场", current=70), [-4])

    def test_positive_mood_pushes_up(self):
        self.assertEqual(self._nudge("撑到了", current=70), [4])

    def test_floor_is_forty(self):
        # 42 再 -4 会掉到 38（<40 就判 sleepy），所以只走 -2
        self.assertEqual(self._nudge("憋屈", current=42), [-2])

    def test_ceiling_is_eighty_five(self):
        self.assertEqual(self._nudge("开心", current=83), [2])

    def test_neutral_mood_writes_nothing(self):
        self.assertEqual(self._nudge("摸鱼", current=70), [])

    def test_already_at_floor_writes_nothing(self):
        self.assertEqual(self._nudge("没劲", current=40), [])


class DiaryWriteCallsWritebackTests(unittest.TestCase):
    """真走一遍 write_daily_diary，确认写完顺手回写心情。"""

    def setUp(self):
        self.brain = brain.DaFeiYuBrain()
        self.addCleanup(patch.stopall)
        patch.multiple(brain.settings, DEEPSEEK_API_KEY="sk-unit-test").start()
        patch.object(brain, "_persona_voice_profile", return_value=("大肥鱼", "短句", "喵")).start()
        patch.object(self.brain, "_create", return_value=_resp("白等一场|八点等到快十一点也没开成局")).start()
        patch.object(brain.memory_store, "read_recent_diaries", return_value=[]).start()

    def test_diary_writeback_happens_after_successful_write(self):
        with patch.object(brain.memory_store, "write_diary", return_value=True) as write, patch.object(
            self.brain, "_nudge_mood_from_diary"
        ) as nudge:
            ok = self.brain.write_daily_diary(
                [{"sender": "小王", "role": "user", "content": "人齐了上号", "created_ts": 1.0}],
                pet_engine.PetStatus(80, 62, 0, 1, "", None, 0, 0, 0, "happy"),
                group_id="群甲",
            )
        self.assertTrue(ok)
        write.assert_called_once()
        nudge.assert_called_once()
        self.assertEqual(nudge.call_args.args[0].strip(), "白等一场")

    def test_no_writeback_when_diary_is_rejected(self):
        with patch.object(brain.memory_store, "write_diary", return_value=False), patch.object(
            self.brain, "_nudge_mood_from_diary"
        ) as nudge:
            self.brain.write_daily_diary(
                [{"sender": "小王", "role": "user", "content": "人齐了上号", "created_ts": 1.0}],
                pet_engine.PetStatus(80, 62, 0, 1, "", None, 0, 0, 0, "happy"),
                group_id="群甲",
            )
        nudge.assert_not_called()


if __name__ == "__main__":
    unittest.main()
