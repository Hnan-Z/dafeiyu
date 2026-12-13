"""心情只由「生活线 + 聊天内容」决定，饥饿与时间不再参与（2026-12-13）。

用户要求：
> 饥饿值所造成的心情值降低，是否影响了大肥鱼的正常发言以及日记？如果有的话，
> 将这部分心情影响去掉。心情判定仅由生活线和聊天内容影响。

改动前的两条暗线：
1. `_infer_mood_tag(hunger, mood)` 里 `hunger <= 25` 直接返回 "hungry"，优先级高于心情。
   她只要没被投喂，模型没标情绪时默认就是「饿」→ 贴纸选饿 → 情绪状态机记一笔
   「饿 = 心情 -0.1」→ 下一轮语气描述带上来路不明的烦躁。
2. 自然衰减每 30 分钟 `mood -1`，一天没人理就掉到 15（=犯困）。时间跟心情没关系。

这组测试钉住：饿扁了心情标签也不变「饿」；时间只把过高的心情带回基线、不再往下掉；
生活线可以通过 `nudge_mood` 真正改变心情。
"""

import time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pet_engine import PetEngine


class MoodSourceTests(unittest.TestCase):
    def setUp(self):
        workspace = self.enterContext(TemporaryDirectory())
        self.engine = PetEngine(Path(workspace) / "test.db")
        self.addCleanup(self.engine._conn.close)

    def _set(self, *, hunger: int, mood: int, last_decay_ts: float | None = None) -> None:
        self.engine._conn.execute(
            "UPDATE pet_state SET hunger = ?, mood = ?, last_decay_ts = ? WHERE id = 1",
            (hunger, mood, last_decay_ts if last_decay_ts is not None else time.time()),
        )
        self.engine._conn.commit()

    def test_low_hunger_does_not_make_her_hungry(self):
        self._set(hunger=5, mood=80)
        status = self.engine.get_status()
        self.assertEqual(status.mood_tag, "happy")
        self.assertEqual(status.hunger, 5)

    def test_low_mood_still_reads_sleepy(self):
        self._set(hunger=90, mood=30)
        self.assertEqual(self.engine.get_status().mood_tag, "sleepy")

    def test_time_only_pulls_mood_down_to_baseline(self):
        # 一整天没人说话：48 个衰减步，80 一路减到 32，但停在基线 60，不会掉到「犯困」。
        self._set(hunger=90, mood=80, last_decay_ts=time.time() - 24 * 3600)
        status = self.engine.get_status()
        self.assertEqual(status.mood, 60)

    def test_time_does_not_lower_mood_below_baseline(self):
        self._set(hunger=90, mood=45, last_decay_ts=time.time() - 6 * 3600)
        self.assertEqual(self.engine.get_status().mood, 45)

    def test_life_share_can_move_the_mood(self):
        self._set(hunger=90, mood=60)
        self.assertEqual(self.engine.nudge_mood(6), 66)
        self.assertEqual(self.engine.nudge_mood(-8), 58)


if __name__ == "__main__":
    unittest.main()
