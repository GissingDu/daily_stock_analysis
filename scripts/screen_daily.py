#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多策略选股 -> 合并去重 -> 精选 -> 推送 -> 输出候选代码。"""
from __future__ import annotations

import json
import os
import smtplib
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from email.header import Header
from email.mime.text import MIMEText
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BJT = timezone(timedelta(hours=8))
OUT_PATH = ROOT / "data" / "screening_result.json"
CODES_PATH = ROOT / "data" / "picks_codes.txt"

DEFAULT_STRATEGIES = "volume_breakout,capital_heat,shrink_pullback"
SHORT_NAME = {
    "volume_breakout": "突破",
    "capital_heat": "资金",
    "shrink_pullback": "回踩",
    "momentum_quality": "趋势",
    "oversold_reversal": "超跌",
    "quality_value": "价值",
    "balanced_alpha": "均衡",
    "low_volatility_quality": "低波",
    "blue_chip_income": "蓝筹",
    "dual_low": "双低",
}


def log(msg):
    print("[screen] " + str(msg), flush=True)


def send_email(text):
    sender = os.getenv("EMAIL_SENDER", "").strip()
    password = os.getenv("EMAIL_PASSWORD", "").strip()
    if not sender or not password:
        return False
    to_addr = os.getenv("EMAIL_TO", "").strip() or sender
    host = os.getenv("EMAIL_SMTP_HOST", "smtp.qq.com").strip() or "smtp.qq.com"
    port = int(os.getenv("EMAIL_SMTP_PORT", "465") or 465)
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"] = Header("选股 " + datetime.now(BJT).strftime("%m-%d %H:%M"), "utf-8")
    msg["From"] = sender
    msg["To"] = to_addr
    server = smtplib.SMTP_SSL(host, port, timeout=25)
    server.login(sender, password)
    server.sendmail(sender, [to_addr], msg.as_string())
    server.quit()
    log("邮件已发送 -> %s" % to_addr)
    return True


def send_webhook(text):
    import requests
    sent = False
    targets = [
        ("FEISHU_WEBHOOK_URL", {"msg_type": "text", "content": {"text": text}}),
        ("WECHAT_WEBHOOK_URL", {"msgtype": "text", "text": {"content": text}}),
    ]
    for key, payload in targets:
        url = os.getenv(key, "").strip()
        if not url:
            continue
        try:
            resp = requests.post(url, json=payload, timeout=15)
            log(key + " HTTP " + str(resp.status_code))
            sent = True
        except Exception as exc:
            log(key + " 失败: " + str(exc))
    return sent


def push(text):
    done = False
    try:
        done = send_email(text) or done
    except Exception as exc:
        log("邮件发送失败: " + str(exc))
    try:
        done = send_webhook(text) or done
    except Exception as exc:
        log("webhook 发送失败: " + str(exc))
    if not done:
        log("未配置任何推送渠道，结果只打印在日志里")


def build_text(entries, strategy_stats, snapshot_count, elapsed):
    lines = []
    ts = datetime.now(BJT).strftime("%Y-%m-%d %H:%M")
    lines.append("选股 多策略 | %s" % ts)
    detail = " / ".join("%s%d" % (SHORT_NAME.get(n, n), c) for n, c in strategy_stats)
    lines.append("快照 %s | %s -> 合并精选 %s" % (snapshot_count, detail, len(entries)))
    if not entries:
        lines.append("本轮无候选")
    for i, entry in enumerate(entries, 1):
        p = entry["pick"]
        hits = entry["hits"]
        star = "★" * min(len(hits), 3)
        head = "%d. %s %s %s" % (i, star, p.code, p.name)
        if p.price:
            head += " %.2f" % p.price
        if p.change_pct:
            head += " (%+.2f%%)" % p.change_pct
        lines.append("")
        lines.append(head)
        names = "+".join(SHORT_NAME.get(h, h) for h in hits)
        bits = ["命中 " + names]
        if p.final_score:
            bits.append("分 %.1f" % p.final_score)
        if p.signal_score:
            bits.append("信号 %.0f" % p.signal_score)
        if p.volume_ratio:
            bits.append("量比 %.2f" % p.volume_ratio)
        if p.turnover_rate:
            bits.append("换手 %.2f%%" % p.turnover_rate)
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
    raw = os.getenv("SCREEN_STRATEGIES", "") or os.getenv("SCREEN_STRATEGY", "") or DEFAULT_STRATEGIES
    strategies = [s.strip() for s in raw.split(",") if s.strip()]
    per_strategy = int(os.getenv("SCREEN_PER_STRATEGY", "5") or 5)
    final_n = int(os.getenv("SCREEN_FINAL_N", "5") or 5)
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

    log("策略=%s 每个%s只 精选%s LLM=%s 源=%s" % (
        strategies, per_strategy, final_n, use_llm, config.snapshot_source_priority))

    started = time.time()
    merged = {}
    strategy_stats = []
    snapshot_count = 0

    for name in strategies:
        try:
            log("开始策略 " + name)
            result = screen(name, market="cn", max_output=per_strategy, use_llm=use_llm, config=config)
        except Exception as exc:
            log("策略 %s 失败: %s" % (name, exc))
            continue
        snapshot_count = max(snapshot_count, result.snapshot_count)
        log("策略 %s: 快照 %s 过滤后 %s 选出 %s" % (
            name, result.snapshot_count, result.after_filter_count, len(result.picks)))
        strategy_stats.append((name, len(result.picks)))
        for p in result.picks:
            entry = merged.get(p.code)
            if entry is None:
                merged[p.code] = {"pick": p, "hits": [name]}
            else:
                entry["hits"].append(name)
                if (p.final_score or 0) > (entry["pick"].final_score or 0):
                    entry["pick"] = p

    ranked = sorted(merged.values(), key=lambda e: (-len(e["hits"]), -(e["pick"].final_score or 0)))
    top = ranked[:final_n]
    elapsed = time.time() - started

    payload = {
        "generated_at": datetime.now(BJT).isoformat(),
        "strategies": strategies,
        "snapshot_count": snapshot_count,
        "strategy_stats": [{"strategy": n, "count": c} for n, c in strategy_stats],
        "merged_count": len(merged),
        "picks": [
            {
                "code": e["pick"].code,
                "name": e["pick"].name,
                "hits": e["hits"],
                "hit_count": len(e["hits"]),
                "price": e["pick"].price,
                "change_pct": e["pick"].change_pct,
                "final_score": e["pick"].final_score,
                "signal_score": e["pick"].signal_score,
                "volume_ratio": e["pick"].volume_ratio,
                "turnover_rate": e["pick"].turnover_rate,
                "breakout_20d_pct": e["pick"].breakout_20d_pct,
                "industry": e["pick"].industry,
                "risk_level": e["pick"].risk_level,
                "ranking_reason": e["pick"].ranking_reason,
            }
            for e in top
        ],
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    CODES_PATH.parent.mkdir(parents=True, exist_ok=True)
    CODES_PATH.write_text(",".join(e["pick"].code for e in top), encoding="utf-8")
    log("候选代码: " + (CODES_PATH.read_text(encoding="utf-8") or "(空)"))

    text = build_text(top, strategy_stats, snapshot_count, elapsed)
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
