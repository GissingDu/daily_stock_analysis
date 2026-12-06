#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日选股：调用 DSA 内置选股引擎，把候选推送到手机。"""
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


def log(msg):
    print("[screen] " + str(msg), flush=True)


def push(text):
    import requests
    text = text[:900]
    feishu = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    wechat = os.getenv("WECHAT_WEBHOOK_URL", "").strip()
    if feishu:
        try:
            r = requests.post(feishu, json={"msg_type": "text", "content": {"text": text}}, timeout=15)
            log("飞书推送 HTTP %s" % r.status_code)
        except Exception as exc:
            log("飞书推送失败: %s" % exc)
    if wechat:
        try:
            r = requests.post(wechat, json={"msgtype": "text", "text": {"content": text}}, timeout=15)
            log("企微推送 HTTP %s" % r.status_code)
        except Exception as exc:
            log("企微推送失败: %s" % exc)
    if not feishu and not wechat:
        log("未配置推送渠道，结果只打印在日志里")


def build_text(result, elapsed):
    lines = []
    ts = datetime.now(BJT).strftime("%Y-%m-%d %H:%M")
    lines.append("选股 %s | %s" % (result.strategy, ts))
    lines.append("快照 %s -> 过滤后 %s -> 选出 %s" % (
        result.snapshot_count, result.after_filter_count, len(result.picks)))
    for note in list(result.degradation)[:2]:
        lines.append("警告 " + str(note))
    for err in list(result.source_errors)[:2]:
        lines.append("数据源 " + str(err))
    if not result.picks:
        lines.append("本轮无候选")
    for i, p in enumerate(result.picks, 1):
        lines.append("")
        head = "%d. %s %s" % (i, p.code, p.name)
        if p.price:
            head += " %.2f" % p.price
        if p.change_pct:
            head += " (%+.2f%%)" % p.change_pct
        lines.append(head)
        bits = []
        if p.final_score:
            bits.append("分 %.1f" % p.final_score)
        if p.signal_score:
            bits.append("信号 %.0f" % p.signal_score)
        if p.volume_ratio:
            bits.append("量比 %.2f" % p.volume_ratio)
        if p.turnover_rate:
            bits.append("换手 %.2f%%" % p.turnover_rate)
        if bits:
            lines.append("   " + " | ".join(bits))
        bits2 = []
        if p.breakout_20d_pct is not None:
            bits2.append("20日突破 %+.2f%%" % p.breakout_20d_pct)
        if p.industry:
            bits2.append(p.industry)
        if p.risk_level:
            bits2.append("风险 " + p.risk_level)
        if bits2:
            lines.append("   " + " | ".join(bits2))
        reason = (p.ranking_reason or "").strip()
        if reason:
            lines.append("   " + reason[:90])
    lines.append("")
    lines.append("用时 %.1f 分钟" % (elapsed / 60))
    return "\n".join(lines)


def main():
    strategy = os.getenv("SCREEN_STRATEGY", "volume_breakout").strip() or "volume_breakout"
    max_output = int(os.getenv("SCREEN_MAX_OUTPUT", "5") or 5)
    use_llm = os.getenv("SCREEN_USE_LLM", "false").strip().lower() in {"1", "true", "yes", "on"}

    from src.services.screening.config import Config
    from src.services.screening.pipeline import screen

    config = Config(post_analyzers=[], risk_enabled=True, portfolio_diversity_enabled=True)
    sources = os.getenv("SCREEN_SNAPSHOT_SOURCES", "").strip()
    if sources:
        config.snapshot_source_priority = [s.strip() for s in sources.split(",") if s.strip()]
    if use_llm:
        config.llm_model = os.getenv("SCREEN_LLM_MODEL", "")
        config.llm_api_key = os.getenv("OPENAI_API_KEY", "")
        config.llm_base_url = os.getenv("OPENAI_BASE_URL", "")

    log("策略=%s 数量=%s LLM=%s 源=%s" % (
        strategy, max_output, use_llm, config.snapshot_source_priority))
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
                "rank": p.rank, "code": p.code, "name": p.name, "price": p.price,
                "change_pct": p.change_pct, "final_score": p.final_score,
                "screen_score": p.screen_score, "signal_score": p.signal_score,
                "volume_ratio": p.volume_ratio, "turnover_rate": p.turnover_rate,
                "breakout_20d_pct": p.breakout_20d_pct, "industry": p.industry,
                "risk_level": p.risk_level, "ranking_reason": p.ranking_reason,
            }
            for p in result.picks
        ],
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    text = build_text(result, elapsed)
    print(text, flush=True)
    push(text)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        detail = traceback.format_exc()
        print(detail, flush=True)
        push("选股脚本失败\n" + detail[-700:])
        sys.exit(1)
