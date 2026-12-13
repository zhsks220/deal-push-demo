"""푸시 발송.

FCM HTTP v1은 요청 1건에 기기 1대씩 보내므로, 토큰을 묶음으로 나눠 동시에 보냅니다.
실제 FCM 호출은 FcmSender에, 테스트·부하 측정은 FakeSender를 씁니다.
서비스 계정 키는 서버 환경변수로만 받고 앱 코드에는 두지 않습니다.
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field


@dataclass
class PushMessage:
    token: str
    title: str
    body: str
    data: dict = field(default_factory=dict)


class FakeSender:
    """네트워크 없이 발송을 흉내 냅니다. latency_s로 FCM 응답 시간을 가정합니다."""

    def __init__(self, latency_s: float = 0.0, invalid_tokens: set[str] | None = None):
        self.latency_s = latency_s
        self.invalid_tokens = invalid_tokens or set()
        self.sent: list[PushMessage] = []

    async def send(self, msg: PushMessage) -> bool:
        if self.latency_s:
            await asyncio.sleep(self.latency_s)
        if msg.token in self.invalid_tokens:
            return False
        self.sent.append(msg)
        return True


class FcmSender:
    """FCM HTTP v1 발송기. 실제 운영에서만 씁니다(이 데모의 테스트는 호출하지 않음)."""

    def __init__(self, access_token_provider, project_id: str | None = None):
        import httpx  # 운영 의존성

        self._client = httpx.AsyncClient(timeout=10)
        self._token = access_token_provider
        self._project = project_id or os.environ["FCM_PROJECT_ID"]

    async def send(self, msg: PushMessage) -> bool:
        url = f"https://fcm.googleapis.com/v1/projects/{self._project}/messages:send"
        payload = {"message": {"token": msg.token,
                               "notification": {"title": msg.title, "body": msg.body},
                               "data": {k: str(v) for k, v in msg.data.items()}}}
        r = await self._client.post(url, json=payload,
                                    headers={"Authorization": f"Bearer {self._token()}"})
        return r.status_code == 200


async def send_all(sender, messages: list[PushMessage], concurrency: int = 200) -> tuple[int, list[str]]:
    """동시 발송. (성공 수, 실패 토큰 목록)을 돌려줍니다. 실패 토큰은 기기 테이블에서 지웁니다."""
    sem = asyncio.Semaphore(concurrency)
    failed: list[str] = []

    async def one(m: PushMessage):
        async with sem:
            ok = await sender.send(m)
            if not ok:
                failed.append(m.token)
            return ok

    results = await asyncio.gather(*(one(m) for m in messages))
    return sum(results), failed
