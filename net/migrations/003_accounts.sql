-- 003: 계정과 프로필 (명세 변경 S-030).
-- 비밀번호는 소금을 친 scrypt 해시만 저장한다 (net/db.hash_password). NULL이면 비밀번호 없는 예전(손님) 닉네임이다.
-- 로그인 세션은 sha256 해시만 저장한다. 새로 로그인하면 바뀌어 예전 세션은 끊긴다.

ALTER TABLE players ADD COLUMN password_hash TEXT;
ALTER TABLE players ADD COLUMN session_hash TEXT;
ALTER TABLE players ADD COLUMN intro TEXT NOT NULL DEFAULT '';   -- 한 줄 소개 (40자까지)
ALTER TABLE players ADD COLUMN color INTEGER NOT NULL DEFAULT 0; -- 프로필 색 번호 (client/theme.PROFILE_COLORS)
