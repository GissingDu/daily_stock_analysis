#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日选股 -> 推送 -> 输出候选代码供后续分析。"""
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

    CODES_PATH.parent.mkdir(parents=True, exist_ok=True)
    CODES_PATH.write_text(",".join(p.code for p in result.picks), encoding="utf-8")
    log("候选代码: " + (CODES_PATH.read_text(encoding="utf-8") or "(空)"))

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
