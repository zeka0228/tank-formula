"""SQLite 저장소 (10 데이터베이스). 담당: 에이전트 F.

호스트만 읽고 쓴다. 쓰기는 전용 스레드 하나 + 큐로 처리해 게임 루프를 막지 않는다.
stub: 에이전트 F가 구현한다. ShotRecord의 필드도 F가 정한다 (계약 밖, db.py 안에서만 쓰임).
"""

from __future__ import annotations

from dataclasses import dataclass

from core.types import ShotSpec


@dataclass(frozen=True)
class ShotRecord:
    """shots 테이블 한 줄에 들어갈 발사 결과. stub: 에이전트 F가 필드를 채운다."""


class Store:
    """플레이어, 판, 발사 기록 저장소."""

    def __init__(self, path: str):
        # 파일이 없으면 만들고 마이그레이션을 적용한다
        self.path = path

    def upsert_player(self, nickname: str, token: str) -> int:
        raise NotImplementedError("에이전트 F가 구현할 예정")

    def verify_token(self, nickname: str, token: str) -> int | None:
        raise NotImplementedError("에이전트 F가 구현할 예정")

    def start_match(self, seed: int, level_id: int, players: list[int], host_version: str) -> int:
        raise NotImplementedError("에이전트 F가 구현할 예정")

    def record_shot(self, match_id: int, turn_no: int, player_id: int, spec: ShotSpec,
                    result: ShotRecord) -> None:
        raise NotImplementedError("에이전트 F가 구현할 예정")

    def end_match(self, match_id: int, winner_id: int | None, reason: str, final_hp: dict[int, int]) -> None:
        raise NotImplementedError("에이전트 F가 구현할 예정")

    def progress(self, player_id: int) -> list[tuple[int, int, int]]:
        """(level, wins, losses) 목록."""
        raise NotImplementedError("에이전트 F가 구현할 예정")
