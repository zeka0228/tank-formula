-- 005: MMR과 게임 모드 (명세 변경 S-031, S-033, 13 MMR과 매칭 알고리즘).
-- MMR은 TrueSkill의 mu(실력)와 sigma(불확실도). 수치는 core/rating.MU0, SIGMA0와 같다.
-- rated_at은 마지막으로 MMR이 바뀐 시각 (쉬는 기간 불확실도 증가용), 없으면 NULL.

ALTER TABLE players ADD COLUMN mu REAL NOT NULL DEFAULT 1500.0;
ALTER TABLE players ADD COLUMN sigma REAL NOT NULL DEFAULT 500.0;
ALTER TABLE players ADD COLUMN rated_at TEXT;

-- 판의 모드('duel', 'ffa', 'team')와 MMR 반영 여부 (커스텀 방은 0)
ALTER TABLE matches ADD COLUMN mode TEXT NOT NULL DEFAULT 'duel';
ALTER TABLE matches ADD COLUMN ranked INTEGER NOT NULL DEFAULT 1;

-- 참가자별 팀, 순위(1이 가장 좋음), MMR 변화. 예전 판은 NULL
ALTER TABLE match_players ADD COLUMN team INTEGER;
ALTER TABLE match_players ADD COLUMN place INTEGER;
ALTER TABLE match_players ADD COLUMN mu_before REAL;
ALTER TABLE match_players ADD COLUMN mu_after REAL;
ALTER TABLE match_players ADD COLUMN sigma_after REAL;
