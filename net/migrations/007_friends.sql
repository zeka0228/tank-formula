-- 007: 친구 (19 친구와 초대, 명세 변경 S-071).
-- 두 사람 사이의 관계는 한 줄이다. player_id가 요청한 사람, friend_id가 요청받은 사람이다.
-- status가 'pending'이면 요청만 보낸 상태, 'accepted'면 서로 친구다. 거절하거나 끊으면 줄을 지운다.
-- 같은 두 사람의 줄이 방향만 바꿔 두 개 생기지 않게 하는 것은 net/db.py의 _friend_request가 맡는다
-- (상대가 먼저 보낸 요청이 있으면 새 줄을 만들지 않고 그 줄을 'accepted'로 바꾼다).

CREATE TABLE friends (
  player_id INTEGER NOT NULL REFERENCES players(id),   -- 요청한 사람
  friend_id INTEGER NOT NULL REFERENCES players(id),   -- 요청받은 사람
  status TEXT NOT NULL CHECK (status IN ('pending', 'accepted')),
  created_at TEXT NOT NULL,                             -- 요청한 시각
  accepted_at TEXT,                                     -- 친구가 된 시각 (pending이면 NULL)
  PRIMARY KEY (player_id, friend_id),
  CHECK (player_id <> friend_id)
);

-- 받은 요청과 친구 목록을 friend_id 쪽에서도 빨리 찾는다
CREATE INDEX idx_friends_friend ON friends(friend_id);
