# 方案：把 L2 日记层注入到「她开口的每一条回复」（2026-12-13）

> 状态：**待用户拍板**。第 1～3 条（补刀上下文 / 问题修复 / 心情来源）已实现，本文只讲第 4 条。

## 1. 现状：日记只在一条路径上

`memory.render_diary_context()` 取本群最近 **2 条**日记（`DIARY_MAX_ITEMS`）、
最多 3 天（`DIARY_DAYS`）、每条截 52 字、总长 ≤120 字（`DIARY_MAX_CHARS`），
明确写着「只作心情底色，别主动复述细节」。它现在被挂在 `brain._compose_dialog` 的
`turn_context` 里，拼到最后一条 user 消息前面。

各条开口路径的实际覆盖：

| 路径 | 入口 | 有人格卡 | 有日记 | 备注 |
|---|---|---|---|---|
| 正常回复（@ / 追问 / 兴趣接话 / 任务播报 / 纯图） | `brain.reply` → `_compose_dialog` | ✅ 整张 | ✅ 有 | 主链路 |
| 氛围补刀 | `brain.chime_in` → `_compose_dialog` | ✅ 整张 | ✅ 有（今天接上） | 12-13 改 |
| 20:00 晚间冒泡 | `brain.generate_autonomous_bubble` | ❌ 只有一句「当前人设：xxx」 | ❌ 没有 | 同一类空壳 |
| 生活线分享 | `brain.compose_life_share` | ⚠️ 只有 `load_card()[:900]` | ❌ 没有 | 后台线程，独立 prompt |
| 判定类（L2 追认 / 工具路由 / 兴趣判定 / 补刀判定 / 识图摘要） | 各自 prompt | ❌ 故意不给 | ❌ 不该给 | 见第 4 节 |
| `/命令` 模板话术 | `bot_core.handle_message` | — | — | 不是她说的 |

结论：主链路已经够用，**真正缺的是「她自己发起的两条路」**——20:00 冒泡和生活线分享。
它们恰好是最需要「今天心情怎么样」的两处：晚上那会儿群里没人说话，她冒一句「在吃薯片」，
如果跟晚饭日记里写的「在喝粥」对不上，第二天被追问就露馅。

## 2. 目标

1. 「她自己开口」的每一条路径都有日记底色，且**措辞按场景换**，不是同一句贴三遍；
2. 判定类一律不注入（注入会让 YES/NO、JSON 解析不稳，且判定不需要人格）；
3. 日记从「只读素材」升级为**心情的一个来源**：写完日记顺手把心情往日记的情绪上推一点；
4. 总预算不涨：日记块 ≤120 字，且只进最后一条 user 消息（不进 system，保前缀缓存）。

## 3. 三处改动

### 3.1 `render_diary_context` 加 `purpose`（按场景换措辞）

`memory.py:743`：

```python
def render_diary_context(self, group_id="", days=3, max_chars=120, purpose="chat"):
    ...
    header = {
        "chat": "【你前两天写的日记（只作心情底色，别主动复述细节）】",
        "murmur": "【你这两天的日记（别念，只用来决定你现在是什么心情）】",
        "life": "【你这两天的日记（这件事要是写过了，就换个角度）】",
    }[purpose]
```

同一份数据，三种用法：

- `chat`：现状，正常回复；
- `murmur`：自己嘀咕（20:00 冒泡），要的是「心情/状态」，不是「今天发生了啥」；
- `life`：生活线分享，要的是「别和日记里讲过的重复」。

### 3.2 20:00 晚间冒泡：补人格卡 + 日记

`brain.generate_autonomous_bubble`（`brain.py` 约 2740）现在只有一句
「你是微信群里的『大肥鱼』（当前人设：xxx，口吻：xxx）」。
改成：

```python
messages = [
    {"role": "system", "content": _build_system_prompt(status, "", {})},
    {"role": "user", "content": turn_context + instruction},
]
```

其中 `turn_context` 复用 `_build_turn_context(...)`，只传 `diary_note`、`emotion_desc`、
`life_note`（**不传** `l3_notes` / `file_excerpt` / `user_profile`——冒泡时没人问她，
塞这些只会让它开始汇报）。`max_tokens` 从 140 提到 200，防思考吃掉正文。

### 3.3 生活线分享：加日记，并把日记内容并入去重池

`brain.compose_life_share`（`brain.py:3006`）已有 `load_card()[:900]`，加一块：

```python
diary = memory_store.render_diary_context(group_id, purpose="life")
...
+ (f"{diary}\n" if diary else "")
```

同时 `daily_life.compose`（`daily_life.py:595`）里，把最近 2 条日记的正文并进
`said_pool`——现在只比对「今天群里的原话」，不比对日记，所以「昨天日记里写过的饺子」
今天还能再讲一遍。

```python
import memory  # 或从 brain 传进来，避免循环导入
diary_lines = [d.get("内容", "") for d in memory.memory_store.read_recent_diaries(limit=2, group_id=group_id)]
said_pool = list(own_lines or []) + list(recent_lines or []) + diary_lines
```

### 3.4 日记 → 心情：写完就往日记的情绪上推一点

`brain.write_daily_diary` 写完 `memory_store.write_diary(...)` 之后：

```python
_MOOD_FROM_DIARY = {"开心": +5, "得意": +4, "平静": +1, "摸鱼": 0,
                    "烦": -4, "累": -3, "难过": -5}
pet_engine.nudge_mood(_MOOD_FROM_DIARY.get(mood.strip()[:4], 0))
```

（心情词的取值以实际 `read_recent_diaries` 里的分布为准，实施前先统计一次。）
这样「心情由生活线和聊天内容决定」才有闭环：日记是生活线的沉淀，日记写完 → 心情跟着走。
**注意**：这条要与第 3 条改动一起验，别让 0:45 写完日记就把心情压到 40 以下变成「犯困」，
建议单次幅度 ≤5、且 `nudge_mood` 后 clamp 到 [40, 85]。

## 4. 不加的地方（写进代码注释，防以后被误加）

| 调用 | 为什么不能加日记 |
|---|---|
| `is_talking_to_or_about_me`（L2 追认） | 只输出 YES/NO。喂 120 字日记会把它从判定带成扮演，实测直接吐不出 YES/NO |
| `judge_tool_need`（工具路由） | 只输出一行 JSON，靠「这句话要不要动手」判断；日记会诱导它把「昨天做过的事」当成本轮任务 |
| `judge_interest`（兴趣判定） | 判定依据是「## 我的兴趣区」，日记不改变她对什么来劲 |
| `_rewrite_life_echo`（生活线改写） | 只需要「这一条 + 备忘录原文」，加日记会改写跑偏 |
| `summarize_image` / `_inspect_image_with_zhipu` | 识图只描述图，不掺人格与旧事 |

一句话原则：**「说话」的路径加，「判断」的路径一律不加**。

## 5. 预算与缓存

- 日记块 ≤120 字（约 90 tk），三条路径各一次，日增可忽略；
- 只拼在最后一条 user 消息（`_build_turn_context`），system 仍是纯人格卡 → 前缀缓存不受影响；
- 生活线分享是独立 prompt，本来就不吃聊天缓存，加 120 字无副作用；
- 20:00 冒泡从「4 行 prompt」变成「人格卡 + 少量动态块」，单次输入从约 300 tk 涨到约 5k tk
  （人格卡 5850 字 ≈ 4k tk），但它每天最多 1 次，成本可接受；换来的是「同一个人」。

## 6. 验收

1. **一致性**：`logs/bot.log` 搜 `🌙 20:00` 之后她冒泡说的东西，与当天
   `state/daily_life.md` 里同时间段的 detail 是否矛盾（说在吃面，日记写的是喝粥 = 失败）；
2. **不复读**：20:00 冒泡与生活线分享里，直接出现日记原句（≥8 字重合）的比例应 <10%；
   用 `daily_life.verbatim_source` 对日记正文跑一遍即可统计；
3. **生活线不撞日记**：`🗓️ 今日生活：N 条今天群里已经讲过` 这行之后，
   是否还出现「和昨天日记同一件事」；
4. **判定不变差**：L2 追认 YES 率、工具路由派活率在改动前后各取 3 天对比，
   波动应在噪声内（如果变差，说明有人把日记加进了判定路径）；
5. **回滚**：`MEMORY_DIARY_INJECT=0` 一键关掉全部注入；`DIARY_INJECT_ON=0` 只关聊天侧。

## 7. 实施顺序（建议）

1. `render_diary_context(purpose=)` + 三处调用（纯增量，无行为变化）；
2. 20:00 冒泡补人格卡 + 日记（改动小、肉眼可验）；
3. 生活线分享加日记 + 去重池并入日记；
4. 日记 → 心情回写（放最后，需要先统计心情词分布）；
5. 每晚 0:45 作业书补一句：日记写完可以微调心情，但幅度 ≤5。

工作量：1～3 约 40 行改动，4 需要一次心情词统计。全部有对应测试，可分批提交。
