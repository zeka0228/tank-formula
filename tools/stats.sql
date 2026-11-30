-- 보고서용 통계 쿼리 (10 데이터베이스 · 백업과 통계). 담당: 에이전트 F.
-- 실행: sqlite3 data/tank.db < tools/stats.sql
--   또는 python -X utf8 -I -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); [print(r) for r in c.execute(sys.argv[2])]" data/tank.db "<쿼리>"
-- 각 쿼리는 세미콜론으로 끝나는 독립 문장이다. 테스트(tests/test_db.py)가 이 파일의 문장을 하나씩 실행해 본다.
-- 명중률은 승인된 발사 중 탱크에 맞은(impact_kind = 'tank') 비율이다.

-- 1. 레벨별 발사 수, 평균 비용, 명중률
SELECT m.level_id AS level,
       COUNT(*) AS shots,
       ROUND(AVG(s.cost), 2) AS avg_cost,
       ROUND(AVG(s.impact_kind = 'tank'), 3) AS hit_rate
FROM shots s JOIN matches m ON m.id = s.match_id
WHERE s.accepted = 1
GROUP BY m.level_id
ORDER BY m.level_id;

-- 2. 자주 쓴 함수: 그 함수를 쓴 승인된 발사 수 (같은 발사 안에서 여러 번 써도 1번)
--    함수 이름 앞에 글자가 아닌 문자를 요구해서 sin이 asin 같은 이름 안에서 세지지 않게 한다.
WITH funcs(name) AS (VALUES ('abs'), ('cos'), ('exp'), ('log'), ('sin'), ('sqrt'), ('tan'))
SELECT f.name AS func, COUNT(*) AS shots
FROM funcs f JOIN shots s
  ON s.accepted = 1 AND s.canonical GLOB '*[^a-z]' || f.name || '(*'
GROUP BY f.name
ORDER BY shots DESC, f.name;

-- 3. 거부된 발사의 오류 코드별 횟수 (어떤 실수가 많은지)
SELECT j.value AS error_code, COUNT(*) AS times
FROM shots s, json_each(s.error_codes) j
WHERE s.accepted = 0
GROUP BY j.value
ORDER BY times DESC, error_code;

-- 4. 착탄 종류별 비율 (승인된 발사)
SELECT s.impact_kind AS kind, COUNT(*) AS shots,
       ROUND(COUNT(*) * 1.0 / (SELECT COUNT(*) FROM shots WHERE accepted = 1), 3) AS ratio
FROM shots s
WHERE s.accepted = 1
GROUP BY s.impact_kind
ORDER BY shots DESC;

-- 5. 플레이어별 전적과 명중률
SELECT p.nickname,
       (SELECT COALESCE(SUM(wins), 0) FROM level_progress WHERE player_id = p.id) AS wins,
       (SELECT COALESCE(SUM(losses), 0) FROM level_progress WHERE player_id = p.id) AS losses,
       (SELECT COUNT(*) FROM shots WHERE player_id = p.id AND accepted = 1) AS shots,
       (SELECT ROUND(AVG(impact_kind = 'tank'), 3) FROM shots WHERE player_id = p.id AND accepted = 1) AS hit_rate
FROM players p
ORDER BY wins DESC, p.nickname;

-- 6. 판별 요약: 턴 수, 발사 수, 걸린 시간(초), 종료 이유
SELECT m.id AS match_id, m.level_id AS level,
       (SELECT MAX(turn_no) FROM shots WHERE match_id = m.id) AS turns,
       (SELECT COUNT(*) FROM shots WHERE match_id = m.id) AS shots,
       CAST(ROUND((julianday(m.ended_at) - julianday(m.started_at)) * 86400) AS INTEGER) AS seconds,
       m.end_reason
FROM matches m
WHERE m.ended_at IS NOT NULL
ORDER BY m.id;
