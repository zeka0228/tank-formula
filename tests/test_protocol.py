"""protocol 테스트: 모든 메시지 encode → decode 왕복, 깨진 줄은 ProtocolError (08 테스트 계획).

계약 에이전트가 만들었다. 메시지를 추가하면 SAMPLES에도 반드시 하나 추가한다
(test_samples_cover_all_types가 빠진 것을 잡아낸다).
"""

import json

import pytest

from core import protocol as p
from core.types import FormulaError, Impact, ShotSpec, TankState
from core.items import ItemDrop, ItemPickup
from core.match_settings import MatchSettings

TANK_A = TankState(id=0, name="A", pos=(-30.0, 2.5, 0.0), yaw=0.0, hp=100, fuel=15.0)
TANK_B = TankState(id=1, name="탱크B", pos=(30.0, 1.25, -4.0), yaw=180.0, hp=70, fuel=0.0)

# type마다 하나씩 대표 메시지
SAMPLES = [
    p.Hello(name="A", version="abc1234"),
    p.Hello(name="한글이름", version="abc1234", token="tok-123"),
    p.Ready(player_id=0),
    p.Drive(player_id=1, throttle=1.0, steer=-0.5, dt=0.05, seq=42),
    p.Aim(player_id=0, yaw=-37.5),
    p.Fire(player_id=0, shot=ShotSpec("20*t", "5*t"), turn_no=3),
    p.FlightDone(player_id=1, turn_no=3),
    p.Ping(client_time=1234.5),
    p.StatsRequest(),
    p.Welcome(player_id=1, token="tok-xyz"),
    p.MatchStart(seed=42, level_id=1, tanks=(TANK_A, TANK_B), turn_player=0),
    p.TankStateUpdate(id=0, pos=(1.0, 2.0, 3.0), yaw=90.0, fuel=7.5, ack_seq=41),
    p.Turn(player=1, turn_no=4, deadline=60.0),
    p.ShotRejected(errors=(
        FormulaError("x", "locked_function", "sin은 레벨 3부터 쓸 수 있습니다", col=0),
        FormulaError("y", "cost_over", "비용 27 / 한도 22"),
    )),
    p.ShotFired(
        shooter=0, shot=ShotSpec("20*t", "5*t", "0"), yaw=0.0, muzzle=(-28.0, 4.0, 0.0), cost=9,
        impact=Impact(kind="tank", t=2.9, pos=(30.0, 2.2, -4.0), tank_id=1),
        damages=(p.Damage(id=1, amount=70, hp=0),),
    ),
    p.ShotFired(
        shooter=1, shot=ShotSpec("log(t-5)", "t"), yaw=180.0, muzzle=(0.0, 0.0, 0.0), cost=12,
        impact=Impact(kind="fizzle", t=0.0, pos=(0.0, 0.0, 0.0)), damages=(),
    ),
    p.MatchOver(winner=0),
    p.MatchOver(winner=None),
    p.Pong(client_time=1234.5, host_time=99.25),
    p.ErrorMsg(code="version", message="프로토콜 버전이 다릅니다"),
    p.Profile(nickname="A", progress=(p.LevelProgress(level=1, wins=2, losses=1),)),
    p.Stats(
        recent=(p.MatchSummary(match_id=7, level_id=2, won=True, ended_at="2026-11-30T08:00:00Z"),),
        top_funcs=(p.FuncCount(name="sin", count=12), p.FuncCount(name="t", count=40)),
    ),
    p.Profile(nickname="B", progress=(), level=3, xp=420),
    p.QueueStatus(waiting=3, level=2, gap=1),
    p.Reward(xp_gain=100, xp=160, level=2, prev_level=1),
    p.RoomInfo(code="AB12", mode="team", members=("가나", "bob"), capacity=4, owner="가나", friendly_fire=False),
    p.RoomInfo(code="CD34", mode="duel", members=("a", "b"), capacity=2, owner="a", ready=(True, False),
               settings=MatchSettings(level=2, turn_time=30, cost_cap=60, fuel=5, hp=200), auto_level=1, max_level=3),
    p.RoomReady(True),
    p.RoomSettings(MatchSettings(turn_time=90, hp=150)),
    p.RoomMode("team", False),
    p.RoomStart(),
    p.PlayerLeft(id=3),
    p.ItemsUpdate(items=(ItemDrop(id=0, kind="heal", pos=(1.0, 2.0, 3.0)),), boosts=(0, 2), dropped=(0,),
                  picked=ItemPickup(tank_id=1, item_id=4, kind="boost", pos=(0.5, 1.0, -2.0), hp=60, boost=3)),
    p.HistoryRequest(nickname="alpha", limit=10),
    p.History(
        nickname="alpha", found=True, level=2, xp=200, wins=1, losses=1, draws=0, shots=6, hits=2,
        created_at="2026-11-30T08:00:00Z", top_funcs=(p.FuncCount(name="sin", count=2),),
        matches=(p.MatchRecord(match_id=3, ended_at="2026-11-30T09:00:00Z", level_id=1, result="win",
                               reason="hp", opponents=("bravo",), xp_gain=100, shots=3, hits=2, damage=70),),
        intro="포물선 장인", color=2, has_account=True,
    ),
    p.Hello(name="alpha", version="abc1234", session="s" * 32),
    p.Signup(nickname="alpha", password="비밀번호123"),
    p.Login(nickname="alpha", password="pw1234"),
    p.ProfileUpdate(nickname="alpha", session="s", new_nickname="alpha2", intro="안녕", color=3, new_password=""),
    p.DevSetLevel(nickname="bravo", session="s", level=3),
    p.Account(action="login", ok=True, nickname="alpha", session="abc"),
    p.Account(action="signup", ok=False, code="name_taken", message="이미 있는 닉네임입니다"),
    p.DebugRequest(nickname="UNICUS", session="s", what="events", query="kind=fire&limit=200"),
    p.DebugData(what="db", ok=True, part=0, parts=2, chunk="eJxLTEpOSU1JTQEAD8ID9Q=="),
    p.DebugData(what="net", ok=False, code="not_dev", message="개발자 계정만 쓸 수 있습니다"),
    # 친구와 초대 (S-071)
    p.Hello(name="A", version="abc1234", mode="team", party="t0ken"),
    p.SocialLogin(nickname="A", session="s"),
    p.PlayerSearch(query="ab"),
    p.FriendRequest(nickname="B"),
    p.FriendReply(nickname="B", accept=True),
    p.FriendRemove(nickname="B"),
    p.InviteSend(nickname="B", kind="room", room="ABCD"),
    p.InviteReply(invite_id=3, accept=False),
    p.PartyLeave(),
    p.PartyQueue(same_level=True),
    p.PartyKick("bob"),
    p.PartyPromote("bob"),
    p.SocialNotice(action="friend_request", ok=False, code="already", message="이미 친구입니다"),
    p.PlayerList(query="ab", players=(p.SocialPlayer("Abc", 2, 1510, 3, "안녕", "friend", "online"),
                                      p.SocialPlayer("abd", 1, 1500, 0, ""))),
    p.FriendList(friends=(p.SocialPlayer("B", 3, 1600, 1, "", "received"),)),
    p.InviteReceived(id=3, sender="A", kind="party"),
    p.PartyInfo(members=("A", "B"), leader="A"),
    p.PartyInfo(members=()),
    p.PartyGo(ticket="t0ken", mode="team", same_level=False),
    p.DevPlayersRequest(nickname="UNICUS", session="s", query="al", offset=20, limit=20),
    p.DevPlayerSet(nickname="UNICUS", session="s", target="alpha", level=3, mmr=1800),
    p.DevPlayerList(action="dev_players", ok=True, total=41, offset=20, rows=(
        p.DevPlayerRow(nickname="alpha", level=3, xp=400, mmr=1800, mmr_sigma=420, dev=False, has_account=True,
                       matches=7, created_at="2026-12-01T00:00:00Z"),)),
    p.DevPlayerList(action="dev_player_set", ok=False, code="not_dev", message="개발자 계정만 쓸 수 있습니다"),
    p.Turret(player_id=0, turret=-30.0, elev=12.5),
    p.Repair(player_id=1),
    p.ModuleState(id=1, broken=("tracks", "turret"), changed=("turret",), reason="hit", kits=2),
    p.Leave(),   # 스스로 나가기 (B-024)
]


def _env(type_, data, v=1, seq=0) -> bytes:
    """테스트용 봉투 한 줄을 직접 만든다."""
    return json.dumps({"v": v, "type": type_, "seq": seq, "data": data}).encode() + b"\n"


# --- 왕복 ---------------------------------------------------------------------


@pytest.mark.parametrize("msg", SAMPLES, ids=lambda m: m.type)
def test_roundtrip(msg):
    """encode → decode 결과가 원래 메시지와 같다 (tuple, 중첩 데이터클래스 포함)."""
    line = p.encode(msg, seq=5)
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    seq, back = p.decode_envelope(line)
    assert seq == 5
    assert back == msg
    assert type(back) is type(msg)


def test_samples_cover_all_types():
    """등록된 모든 type에 왕복 샘플이 있다."""
    assert {m.type for m in SAMPLES} == set(p.MESSAGE_TYPES)


def test_direction_sets():
    """클라이언트/호스트 방향 type이 겹치지 않고 합치면 전체다."""
    assert not (p.CLIENT_TYPES & p.HOST_TYPES)
    assert p.CLIENT_TYPES | p.HOST_TYPES == set(p.MESSAGE_TYPES)
    assert "fire" in p.CLIENT_TYPES and "shot_fired" in p.HOST_TYPES


def test_envelope_shape():
    """봉투는 명세의 예와 같은 모양이다."""
    msg = p.Fire(player_id=0, shot=ShotSpec("20*t", "5*t"), turn_no=3)
    env = json.loads(p.encode(msg, seq=17))
    assert env == {"v": 1, "type": "fire", "seq": 17,
                   "data": {"player_id": 0, "shot": {"x": "20*t", "y": "5*t", "z": "0"}, "turn_no": 3}}


def test_event_type_attribute():
    """rules에서 ev.type == "shot_fired"처럼 쓸 수 있다."""
    assert SAMPLES[14].type == "shot_fired"
    assert p.TankStateUpdate.type == "tank_state" and p.ErrorMsg.type == "error"


def test_korean_is_utf8_not_escaped():
    """한글은 \\u 이스케이프 없이 UTF-8로 나간다."""
    line = p.encode(p.Hello(name="한글", version="v"))
    assert "한글".encode() in line


def test_decode_accepts_str_and_crlf():
    """str 입력과 \\r\\n 줄 끝도 받는다."""
    line = p.encode(p.Ready(player_id=1)).decode().rstrip("\n") + "\r\n"
    assert p.decode(line) == p.Ready(player_id=1)


def test_int_promoted_to_float():
    """float 자리에 JSON 정수가 와도 float로 받는다."""
    msg = p.decode(_env("aim", {"player_id": 0, "yaw": 90}))
    assert msg == p.Aim(player_id=0, yaw=90.0) and isinstance(msg.yaw, float)


def test_optional_default_may_be_omitted():
    """기본값이 있는 필드(hello.token)는 빠져도 된다."""
    assert p.decode(_env("hello", {"name": "A", "version": "v"})) == p.Hello("A", "v", None)


# --- 깨진 줄 ------------------------------------------------------------------


@pytest.mark.parametrize("line, code", [
    (b"not json\n", "json"),
    (b"\xff\xfe\n", "json"),
    (b"[1, 2]\n", "envelope"),
    (b'{"v": 1, "type": "ready", "data": {"player_id": 0}}\n', "envelope"),           # seq 없음
    (b'{"v": 1, "type": "ready", "seq": 0, "data": {}, "x": 1}\n', "envelope"),      # 봉투 필드 추가
    (_env("ready", {"player_id": 0}, seq=-1), "envelope"),
    (_env("ready", {"player_id": 0}, seq=True), "envelope"),
    (_env("ready", [0]), "envelope"),
    (_env("ready", {"player_id": 0}, v=2), "version"),
    (_env("ready", {"player_id": 0}, v=True), "version"),
    (_env("launch_nukes", {}), "unknown_type"),
    (_env("ready", {}), "missing_field"),
    (_env("fire", {"player_id": 0, "shot": {"y": "t"}, "turn_no": 1}), "missing_field"),
    (_env("ready", {"player_id": 0, "admin": True}), "unknown_field"),
    (_env("ready", {"player_id": "0"}), "bad_value"),
    (_env("ready", {"player_id": True}), "bad_value"),
    (_env("ready", {"player_id": 1.5}), "bad_value"),
    (_env("aim", {"player_id": 0, "yaw": None}), "bad_value"),
    (_env("tank_state", {"id": 0, "pos": [1, 2], "yaw": 0, "fuel": 0, "ack_seq": 0}), "bad_value"),
    (_env("tank_state", {"id": 0, "pos": "1,2,3", "yaw": 0, "fuel": 0, "ack_seq": 0}), "bad_value"),
    (_env("shot_fired", {"shooter": 0, "shot": {"x": "t", "y": "t", "z": "0"}, "yaw": 0,
                         "muzzle": [0, 0, 0], "cost": 1, "damages": [],
                         "impact": {"kind": "boom", "t": 0, "pos": [0, 0, 0]}}), "bad_value"),
    (b'{"v": 1, "type": "aim", "seq": 0, "data": {"player_id": 0, "yaw": NaN}}\n', "bad_value"),
    (b'{"v": 1, "type": "aim", "seq": 0, "data": {"player_id": 0, "yaw": Infinity}}\n', "bad_value"),
    (_env("aim", {"player_id": 0, "yaw": 1e999}), "bad_value"),
])
def test_broken_lines_rejected(line, code):
    """형식이 틀린 줄은 정해진 code의 ProtocolError가 된다."""
    with pytest.raises(p.ProtocolError) as exc:
        p.decode(line)
    assert exc.value.code == code


def test_too_long_line_rejected():
    """16 KB를 넘는 줄은 JSON을 읽기 전에 거부한다."""
    line = _env("hello", {"name": "A" * p.MAX_LINE_BYTES, "version": "v"})
    with pytest.raises(p.ProtocolError) as exc:
        p.decode(line)
    assert exc.value.code == "too_long"


def test_encode_rejects_too_long():
    """보내는 쪽에서도 16 KB를 넘는 메시지는 만들지 않는다."""
    with pytest.raises(p.ProtocolError) as exc:
        p.encode(p.Hello(name="A" * p.MAX_LINE_BYTES, version="v"))
    assert exc.value.code == "too_long"


def test_encode_rejects_nan_and_wrong_types():
    """nan이나 타입이 틀린 값은 encode 단계에서 막는다."""
    with pytest.raises(p.ProtocolError):
        p.encode(p.Aim(player_id=0, yaw=float("nan")))
    with pytest.raises(p.ProtocolError):
        p.encode(p.Ready(player_id="0"))  # type: ignore[arg-type]
    with pytest.raises(p.ProtocolError):
        p.encode(p.Ready(player_id=0), seq=-1)


def test_encode_rejects_unregistered_class():
    """등록되지 않은 객체는 encode하지 않는다."""
    with pytest.raises(p.ProtocolError) as exc:
        p.encode(ShotSpec("t", "t"))  # type: ignore[arg-type]
    assert exc.value.code == "unknown_type"


def test_profile_without_level_fields_decodes_with_defaults():
    """옛 호스트가 level, xp 없이 보낸 profile도 읽히고 레벨 1, 경험치 0으로 본다."""
    line = b'{"v": 1, "type": "profile", "seq": 1, "data": {"nickname": "A", "progress": []}}'
    msg = p.decode(line)
    assert (msg.level, msg.xp) == (1, 0)
