"""prompt 缓存探针：拿真实库里最近几轮重放一遍，看未命中点在哪、末尾动态块有多大。

用法（在仓库根目录跑，别在 tools/ 里跑）：
    PY tools/cache_probe.py                 # 默认主群、最近 3 轮
    PY tools/cache_probe.py --turns 5
    PY tools/cache_probe.py --group 群名

它干的事：按 `brain._compose_dialog` + `reply` 的顺序原样拼出「上一轮 prompt」和
「这一轮 prompt」，求两者的公共前缀 —— DeepSeek 前缀缓存能命中的上限就是这段前缀。
顺便打印 system（人格卡）/ L3 / 末尾动态块的字数与估算 token，方便判断哪一块在花钱。

只读：不写库、不发消息、不调模型（L1 召回若走 embed 会发一次小请求，介意就 set RECALL_INJECT_ON=0）。
"""
import argparse
import json
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(BASE)

import brain  # noqa: E402
import pet_engine  # noqa: E402

# 字→token 的折算系数。用 2026-12-13 20:23 那次实调校准：94897 字 / 69279 tk = 1.37 字/tk。
# memory.estimate_tokens 对中文标点估得太乐观（按 3 字/tk 算），拿它报「能省多少钱」会低估三成。
CHARS_PER_TOKEN = 1.37


def _tk(text: str) -> int:
    return round(len(text) / CHARS_PER_TOKEN)


def _flat(msgs: list[dict]) -> list[str]:
    return [
        m["content"] if isinstance(m.get("content"), str) else json.dumps(m["content"], ensure_ascii=False)
        for m in msgs
    ]


def _common_prefix(a: str, b: str) -> int:
    n, i = min(len(a), len(b)), 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--group", default="橸䒜鎵㘣", help="群名，默认主群")
    ap.add_argument("--turns", type=int, default=3, help="回放最近几轮（默认 3）")
    args = ap.parse_args()

    pe = pet_engine.pet_engine
    hist = pe.list_history(args.group)
    if len(hist) < 4:
        print(f"群里只有 {len(hist)} 条历史，没法对比两轮")
        return 1
    status = pe.get_status()
    stub = brain.DaFeiYuBrain.__new__(brain.DaFeiYuBrain)

    users = [i for i, m in enumerate(hist) if m["role"] == "user"]
    picks = users[-args.turns:]
    print(f"群「{args.group}」历史 {len(hist)} 条，回放最近 {len(picks)} 轮\n")

    prev_prompt = ""
    prev_tag = ""
    for idx in picks:
        sender, text = hist[idx]["sender"], hist[idx]["content"]
        ctx = brain.DaFeiYuBrain._compose_dialog(
            stub,
            sender=sender,
            text=text,
            status=status,
            user_affinity={},
            recent_history=hist[:idx],
            group_id=args.group,
        )
        msgs = [dict(m) for m in ctx["messages"]]
        msgs.append({"role": "user", "content": f"[{sender}]: {text}"})
        brain.DaFeiYuBrain._attach_turn_context(msgs, ctx["turn_context"])

        flat = _flat(msgs)
        prompt = "".join(flat)
        tag = f"#{idx} {sender}: {text[:16]}"
        print(f"--- 第 {tag} ---")
        print(f"  system（人格卡）  {len(flat[0]):>7} 字  约 {_tk(flat[0]):>6} tk")
        print(f"  L3 会话层         {sum(len(x) for x in flat[1:-1]):>7} 字  约 {_tk(''.join(flat[1:-1])):>6} tk  ({len(flat) - 2} 条)")
        print(f"  末尾动态块        {len(ctx['turn_context']):>7} 字  约 {_tk(ctx['turn_context']):>6} tk")
        print(f"  合计              {len(prompt):>7} 字  约 {_tk(prompt):>6} tk")
        if prev_prompt:
            cp = _common_prefix(prev_prompt, prompt)
            miss_chars = len(prompt) - cp
            print(
                f"  对比上一轮：公共前缀 {cp} 字（{100.0 * cp / len(prompt):.1f}%），"
                f"未命中 {miss_chars} 字 约 {_tk(prompt[cp:])} tk"
            )
            # 正常情况：未命中 = 上一轮那条消息（动态块 + 原话）+ 这一轮那条消息
            expected = len(ctx["turn_context"]) + len(text) + len(sender) + 90
            if miss_chars <= expected:
                print("  → 未命中点就在最后一条消息上（正常：上一轮那条消息没带动态块，历史里存的是原话）")
            else:
                print("  ⚠️ 未命中点比「最后一条消息 + 动态块」还靠前，L3 中段有内容被改过，缓存会白掉一截")
        prev_prompt, prev_tag = prompt, tag
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
