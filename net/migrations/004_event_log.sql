-- 004: 디버깅용 이벤트 로그 (명세 변경 기록 참고). 담당: 에이전트 F.
-- 호스트에서 일어난 일을 시간순으로 모두 남긴다: 접속, 회원가입, 로그인, 매칭 대기, 매칭 성사,
-- 판 시작, 턴, 발사, 판 종료, 경험치와 MMR 변화 등. 게임 자료(shots, matches)와 따로 두어
-- 형식을 자유롭게 늘릴 수 있게 하고, 세부 내용은 data(JSON)에 넣는다.
-- 비밀번호, 세션, 재접속 토큰 원문은 절대 넣지 않는다 (Store.log_event가 이름으로 걸러 낸다).

CREATE TABLE event_log (
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,                       -- ISO 8601 UTC, 밀리초까지 (2026-11-30T12:00:00.123Z)
  kind TEXT NOT NULL,                     -- 이벤트 종류 (signup, login, queue_join, match_found, shot ...)
  level TEXT NOT NULL DEFAULT 'info',     -- 'debug', 'info', 'warn', 'error'
  player_id INTEGER,                      -- 관련 플레이어 (없으면 NULL). 지운 플레이어도 남게 외래 키는 걸지 않는다
  nickname TEXT,                          -- 그때의 닉네임 (나중에 닉네임을 바꿔도 로그는 그대로)
  match_id INTEGER,                       -- 관련 판
  peer TEXT,                              -- 접속 주소 (ip:port)
  data TEXT NOT NULL DEFAULT '{}'         -- 나머지 세부 내용, JSON 객체
);
CREATE INDEX idx_event_log_at ON event_log(at);
CREATE INDEX idx_event_log_kind ON event_log(kind, at);
CREATE INDEX idx_event_log_match ON event_log(match_id, id);
CREATE INDEX idx_event_log_nick ON event_log(nickname, at);
