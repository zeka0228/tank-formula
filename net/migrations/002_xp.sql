-- 002: 경험치와 레벨 (10 데이터베이스 · 경험치와 레벨, 명세 변경 S-025).
-- 레벨은 players.xp에서 계산한다 (core/progression.LEVEL_XP). level_progress는 레벨별 승패 기록과
-- 해금 시각으로 계속 쓴다.

ALTER TABLE players ADD COLUMN xp INTEGER NOT NULL DEFAULT 0;

-- 판마다 각 참가자가 얻은 경험치와 판 시작 때 레벨 (보고서 통계와 결과 화면용)
ALTER TABLE match_players ADD COLUMN xp_gain INTEGER;
ALTER TABLE match_players ADD COLUMN level_before INTEGER;

-- 이전 규칙(이기면 다음 레벨 해금)으로 이미 열린 레벨을 잃지 않도록,
-- 가장 높은 해금 레벨의 시작 경험치로 맞춘다. 수치는 core/progression.LEVEL_XP와 같다.
UPDATE players SET xp = CASE
  (SELECT MAX(level_id) FROM level_progress lp WHERE lp.player_id = players.id)
  WHEN 2 THEN 150 WHEN 3 THEN 400 WHEN 4 THEN 750 WHEN 5 THEN 1200 ELSE 0 END;
