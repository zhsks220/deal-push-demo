"""게릴라딜 발송 흐름: 대상 선정(DB) → 푸시 발송 → 잘못된 토큰 정리."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime

from .push import PushMessage, send_all


def send_guerrilla_deal(conn, sender, deal_id, now: datetime | None = None, concurrency: int = 200) -> dict:
    t0 = time.perf_counter()
    with conn.transaction():
        if now is None:
            rows = conn.execute("select user_id, reason, token from app.select_push_targets(%s)", (deal_id,)).fetchall()
        else:
            rows = conn.execute("select user_id, reason, token from app.select_push_targets(%s, %s)", (deal_id, now)).fetchall()
        deal = conn.execute(
            "select d.title, d.sale_price, s.name from deals d join stores s on s.id = d.store_id where d.id = %s",
            (deal_id,)).fetchone()
    t_select = time.perf_counter() - t0
    if not rows:
        return {"targets": 0, "sent": 0, "failed": 0, "select_s": t_select, "send_s": 0.0}

    title, sale_price, store_name = deal
    messages = [PushMessage(token=r[2], title=f"{store_name} 게릴라딜",
                            body=f"{title} {sale_price:,}원", data={"deal_id": str(deal_id), "reason": r[1]})
                for r in rows]
    t1 = time.perf_counter()
    sent, failed = asyncio.run(send_all(sender, messages, concurrency=concurrency))
    t_send = time.perf_counter() - t1
    if failed:
        conn.execute("delete from devices where token = any(%s)", (failed,))
    return {"targets": len({r[0] for r in rows}), "sent": sent, "failed": len(failed),
            "select_s": t_select, "send_s": t_send}
