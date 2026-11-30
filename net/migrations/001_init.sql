-- 001: 첫 스키마 (10 데이터베이스 · 스키마). 담당: 에이전트 F.
-- 시각은 모두 ISO 8601 UTC 문자열이다 (예: 2026-11-30T09:00:00Z).

-- 플레이어: 닉네임과 재접속 토큰. 계정 비밀번호는 없다.
CREATE TABLE players (
  id INTEGER PRIMARY KEY,
  nickname TEXT NOT NULL UNIQUE,          -- 2~16자
  token_hash TEXT NOT NULL,               -- 재접속 토큰의 sha256, 원문 저장 금지
  created_at TEXT NOT NULL
);

-- 레벨 진행: 해금된 레벨마다 한 줄, 그 레벨의 승패를 센다.
CREATE TABLE level_progress (
  player_id INTEGER NOT NULL REFERENCES players(id),
  level_id INTEGER NOT NULL,
  wins INTEGER NOT NULL DEFAULT 0,
  losses INTEGER NOT NULL DEFAULT 0,
  unlocked_at TEXT NOT NULL,
  PRIMARY KEY (player_id, level_id)
);

-- 판 정보. ended_at이 NULL이면 아직 진행 중이거나 호스트가 비정상 종료된 판이다.
CREATE TABLE matches (
  id INTEGER PRIMARY KEY,
  seed INTEGER NOT NULL,
  level_id INTEGER NOT NULL,
  host_version TEXT NOT NULL,             -- 코드 버전 (git 커밋 앞 7자리)
  started_at TEXT NOT NULL,
  ended_at TEXT,
  winner_id INTEGER REFERENCES players(id),
  end_reason TEXT                         -- 'hp', 'forfeit', 'disconnect'
);

-- 판에 참가한 플레이어. slot은 탱크 id (rules.new_match의 names 순서)와 같다.
CREATE TABLE match_players (
  match_id INTEGER NOT NULL REFERENCES matches(id),
  player_id INTEGER NOT NULL REFERENCES players(id),
  slot INTEGER NOT NULL,
  final_hp INTEGER,
  PRIMARY KEY (match_id, player_id),
  UNIQUE (match_id, slot)
);

-- 모든 발사 (거부된 발사 포함). 보고서 통계의 핵심 자료.
CREATE TABLE shots (
  id INTEGER PRIMARY KEY,
  match_id INTEGER NOT NULL REFERENCES matches(id),
  turn_no INTEGER NOT NULL,
  player_id INTEGER NOT NULL REFERENCES players(id),
  x_src TEXT NOT NULL, y_src TEXT NOT NULL, z_src TEXT NOT NULL,
  canonical TEXT NOT NULL,                -- JSON 배열 [x, y, z], 거부된 발사는 []
  cost INTEGER NOT NULL,                  -- 거부된 발사는 0
  accepted INTEGER NOT NULL,              -- 0이면 거부된 발사 (오류 코드는 error_codes)
  error_codes TEXT,                       -- JSON 배열, 승인된 발사는 NULL
  impact_kind TEXT, impact_t REAL,
  impact_x REAL, impact_y REAL, impact_z REAL,
  hit_player_id INTEGER REFERENCES players(id),
  damage_total INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_shots_match ON shots(match_id, turn_no);

-- 마이그레이션 번호. 한 줄만 둔다.
CREATE TABLE schema_version (version INTEGER NOT NULL);
