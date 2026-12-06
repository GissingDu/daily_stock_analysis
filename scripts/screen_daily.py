#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日选股：调用 DSA 内置选股引擎，把候选推送到手机。

环境变量：
  SCREEN_STRATEGY    策略名，默认 volume_breakout
  SCREEN_MAX_OUTPUT  候选数量，默认 5
  SCREEN_USE_LLM     是否用 LLM 重排，默认 false
  FEISHU_WEBHOOK_URL / WECHAT_WEBHOOK_URL  推送渠道
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BJT = timezone(timedelta(hours=8))
OUT_PATH = ROOT / "data" / "screening_result.json"
MAX_PUSH_CHARS = 900


def log(msg: str) -> None:
    print(f"[screen] {msg}", flush=True)


def push(text: str) -> None:
    import requests

    feishu = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    wechat = os.getenv("WECHAT_WEBHOOK_URL", "").strip()
    body = text[:MAX_PUSH_CHARS]
    if feishu:
        try:
            r = requests.post(
                feishu,
                json={"msg_type": "text", "content": {"text": body}},
                timeout=15,
            )
            log(f"飞书推送 HTTP {r.status_code}")
        except Exception as exc:  # noqa: BLE001
            log(f"飞书推送失败: {exc}")
    if wechat:
        try:
            r = requests.post(
                wechat,
                json={"msgtype": "text", "text": {"content": body}},
                timeout=15,
            )
            log(f"企微推送 HTTP {r.status_code}")
        except Exception as exc:  # noqa: BLE001
            log(f"企微推送失败: {exc}")
    if not feishu and not wechat:
        log("未配置推送渠道，结果只打印在日志里")


def format_result(result, elapsed: float) -> str:
    lines: list[str] = []
    ts = datetime.now(BJT).strftime("%Y-%m-%d %H:%M")
    lines.append(f"🎯 选股 · {result.strategy} · {ts}")
    lines.append(
        f"快照 {result.snapshot_count} → 过滤后 {result.after_filter_count} → 选出 {len(result.picks)}"
    )
    for note in list(result.degradation)[:2]:
        lines.append(f"⚠ {note}")
    for err in list(result.source_errors)[:2]:
        lines.append(f"⚠ 数据源 {err}")
    if not result.picks:
        lines.append("本轮无候选：可能快照抓取失败，或当日没有票满足条件。")

    for i, p in enumerate(result.picks, 1):
        lines.append("")
        head = f"{i}. {p.code} {p.name}"
        if p.price:
            head += f"  {p.price:.2f}"
        if p.change_pct:
            head += f" ({p.change_pct:+.2f}%)"
        lines.append(head)

        bits = []
        if p.final_score:
            bits.append(f"分 {p.final_score:.1f}")
        if p.signal_score:
            bits.append(f"信号 {p.signal_score:.0f}")
        if p.volume_ratio:
            bits.append(f"量比 {p.volume_ratio:.2f}")
        if p.turnover_rate:
            bits.append(f"换手 {p.turnover_rate:.2f}%")
        if bits:
            lines.append("   " + " | ".join(bits))

        bits2 = []
        if p.breakout_20d_pct is not None:
            bits2.append(f"20日突破 {p.breakout_20d_pct:+.2f}%")
        if p.industry:
            bits2.append(p.industry)
        if p.risk_level:
            bits2.append(f"风险 {p.risk_level}")
        if bits2:
            lines.append("   " + " | ".join(bits2))

        reason = (p.ranking_reason or "").strip()
        if reason:
            lines.append("   " + reason[:90])

    lines.append("")
    lines.append(f"用时 {elapsed / 60:.1f} 分钟")
    return "\n".join(lines)


def main() -> int:
    strategy = os.getenv("SCREEN_STRATEGY", "volume_breakout").strip() or "volume_breakout"
    max_output = int(os.getenv("SCREEN_MAX_OUTPUT", "5") or 5)
    use_llm = os.getenv("SCREEN_USE_LLM", "false").strip().lower() in {"1", "true", "yes", "on"}

    from src.services.screening.config import Config
    from src.services.screening.pipeline import screen

    config = Config(
        post_analyzers=[],
        risk_enabled=True,
        portfolio_diversity_enabled=True,
    )
        sources = os.getenv("SCREEN_SNAPSHOT_SOURCES", "").strip()
    if sources:
        config.snapshot_source_priority = [s.strip() for s in sources.split(",") if s.strip()]

    if use_llm:
        config.llm_model = os.getenv("SCREEN_LLM_MODEL", "")
        config.llm_api_key = os.getenv("OPENAI_API_KEY", "")
        config.llm_base_url = os.getenv("OPENAI_BASE_URL", "")

    log(f"策略={strategy} 数量={max_output} LLM={use_llm}")
    started = time.time()
    result = screen(strategy, market="cn", max_output=max_output, use_llm=use_llm, config=config)
    elapsed = time.time() - started

    payload = {
        "generated_at": datetime.now(BJT).isoformat(),
        "strategy": result.strategy,
        "snapshot_count": result.snapshot_count,
        "after_filter_count": result.after_filter_count,
        "degradation": list(result.degradation),
        "source_errors": list(result.source_errors),
        "picks": [
            {
                "rank": p.rank,
                "code": p.code,
                "name": p.name,
                "price": p.price,
                "change_pct": p.change_pct,
                "final_score": p.final_score,
                "screen_score": p.screen_score,
                "signal_score": p.signal_score,
                "volume_ratio": p.volume_ratio,
                "turnover_rate": p.turnover_rate,
                "breakout_20d_pct": p.breakout_20d_pct,
                "industry": p.industry,
                "risk_level": p.risk_level,
                "ranking_reason": p.ranking_reason,
            }
            for p in result.picks
        ],
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    text = format_result(result, elapsed)
    print(text, flush=True)
    push(text)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        detail = traceback.format_exc()
        print(detail, flush=True)
        push("❌ 选股脚本失败\n" + detail[-700:])
        sys.exit(1)
