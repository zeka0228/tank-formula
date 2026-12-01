-- 006: 계정 역할 (명세 변경 S-061).
-- 'player'는 보통 플레이어, 'dev'는 개발자 계정이다. 개발자 계정은 로그인한 상태에서 자기 레벨을 1~5로 정할 수 있고,
-- 개발자 계정이 낀 판은 MMR을 바꾸지 않는다. 개발자 계정 자체는 net/db.py의 DEV_ACCOUNTS가 DB를 열 때마다 심는다.

ALTER TABLE players ADD COLUMN role TEXT NOT NULL DEFAULT 'player';   -- 'player' 또는 'dev' (개발자 계정, S-061)
